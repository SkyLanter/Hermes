#!/usr/bin/env python3
"""Workflow hook: start the automatic PR review-fix loop for priority PRs.

Owns the wiring only. The loop runner and reviewers live in other files
(orchestrator/review_loop.py or orchestrator/pr_review_loop_cli.py); this module
decides whether a PR is priority, calls that CLI once per PR head, and records
what it called. It never merges anything; the merge policy lives in the loop
engine (engine contract: exit 0 progressing/ok, 2 blocked, 3 deferred).

Called by the orchestrator's PR-opened path, post-job (job done) path and on
every advance() tick:

    review_loop_hook.on_pr_opened(root, pr)
    review_loop_hook.on_job_done(root, plan)
    review_loop_hook.tick(root)                      # retries, per tick, with backoff

Roster: orchestrator/priority_review_roster.json
Config: orchestrator/priority_review_workflow.json

The loop CLI is launched detached (Popen of a small wrapper, output to a log
file per repo/PR/sha/attempt beside the state file) so advance() never waits on
a review loop. The wrapper enforces timeout_s, kills the child on timeout and
writes the exit code to <log>.result.json. A claim is written to the state file
before launch. A head is skipped while its process is alive and once its exit
code is final (0 or 2); a launch error, a stale claim (process gone), a
non-final exit code or a failed head-sha lookup is retried on later tick() calls
with exponential backoff, up to MAX_LAUNCH_ATTEMPTS per head.

A real orchestrator entry from collect_signals is {num, repo, title, detail}: it
has no head sha, branch or labels. The head sha is looked up with gh; for a PR
in the roster repo that is not matched by number, headRefName and labels are
looked up too so the named stream can match. A failed lookup is logged, kept as
a pending record and retried on later tick() calls with exponential backoff; a
missing loop CLI is kept and retried the same way once the CLI appears. Pending
retries count every attempt in lookup_attempts (shared by lookup and CLI waits)
and stop at MAX_LAUNCH_ATTEMPTS; malformed gh output counts as a failed lookup
and is therefore bounded by the same cap.

CLI:
    python orchestrator/review_loop_hook.py --event pr_opened --pr 26 --sha <sha> --title "..." --branch "..."
    python orchestrator/review_loop_hook.py --event job_done --plan-file plan.json
Exit 0 when the event was handled (triggered or skipped by rule), 1 on bad input or IO error.
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROSTER_PATH = HERE / "priority_review_roster.json"
CONFIG_PATH = HERE / "priority_review_workflow.json"
STATE_SCHEMA = "hermes-review-hook-state/1"
ROSTER_SCHEMA = "hermes-priority-review-roster/1"
CONFIG_SCHEMA = "hermes-priority-review-workflow/1"
FINAL_RC = (0, 2)      # engine CLI: 0 progressing/ok, 2 blocked; both final for this head
DEFERRED_RC = 3        # engine CLI: 3 deferred; retried on a later tick
MAX_LAUNCH_ATTEMPTS = 3
DEFAULT_RETRY_BACKOFF_S = 60
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
LOOKUP_TIMEOUT_S = 30


def _read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _save_state(path: Path, state: dict) -> None:
    _atomic_write(path, json.dumps(state, indent=2, sort_keys=True) + "\n")


def load_roster(path=None) -> dict:
    doc = _read_json(path or ROSTER_PATH)
    if not isinstance(doc, dict) or doc.get("schema") != ROSTER_SCHEMA:
        raise ValueError("priority review roster missing or wrong schema")
    prs = doc.get("priority_prs")
    names = doc.get("named_streams")
    if not isinstance(prs, list) or not isinstance(names, list):
        raise ValueError("priority review roster needs priority_prs and named_streams lists")
    return {
        "repo": str(doc.get("repo") or "SkyLanter/Hermes").strip().lower(),
        "priority_prs": [int(n) for n in prs],
        "named_streams": [str(s).strip().lower() for s in names if str(s).strip()],
        "path": str(path or ROSTER_PATH),
    }


def load_config(path=None) -> dict:
    p = Path(path or CONFIG_PATH)
    doc = _read_json(p)
    if not isinstance(doc, dict) or doc.get("schema") != CONFIG_SCHEMA:
        raise ValueError("priority review workflow config missing or wrong schema")
    if not isinstance(doc.get("loop_cli"), list):
        raise ValueError("priority review workflow config needs a loop_cli list")
    doc.setdefault("enabled", True)
    doc.setdefault("state_file", "orchestrator/review_loop_hook_state.json")
    doc.setdefault("timeout_s", 1800)
    doc.setdefault("retry_backoff_s", DEFAULT_RETRY_BACKOFF_S)
    doc.setdefault("loop_state", "")
    base = p.parent
    doc["roster_path"] = str((base / doc["roster"]).resolve()) if doc.get("roster") else None
    return doc


def roster_readback(roster=None) -> list:
    """Human list of the roster entries, in order: '#12', ... then named streams."""
    r = roster if isinstance(roster, dict) and "priority_prs" in roster else load_roster()
    return [f"#{n}" for n in r["priority_prs"]] + list(r["named_streams"])


def _labels(pr) -> list:
    out = []
    for key in ("labels", "label"):
        val = pr.get(key)
        if isinstance(val, str):
            out.extend(x.strip().lower() for x in val.split(",") if x.strip())
        elif isinstance(val, list):
            for item in val:
                if isinstance(item, dict):
                    item = item.get("name", "")
                out.append(str(item).strip().lower())
    return [x for x in out if x]


def is_ready_for_qa_pr(pr) -> bool:
    """True when the PR belongs to a piece that reached ready-for-qa.

    Accepts the ready-for-qa label, a ready_for_qa flag or a piece_state/state
    field on the PR record (state OPEN/CLOSED still describes the PR itself, so
    only the explicit piece fields count there).
    """
    if not isinstance(pr, dict):
        return False
    if pr.get("ready_for_qa") is True:
        return True
    if "ready-for-qa" in _labels(pr):
        return True
    for key in ("piece_state", "job_state"):
        if str(pr.get(key) or "").strip().lower() == "ready-for-qa":
            return True
    return False


def _merge_conflict(pr) -> bool:
    try:
        import ready_for_qa_pipeline as rq
        return rq.merge_conflict(pr)
    except Exception:
        return bool(pr.get("has_conflicts") or pr.get("hasConflicts") or pr.get("conflict")
                    or pr.get("mergeable") is False
                    or str(pr.get("mergeable") or "").upper() == "CONFLICTING"
                    or str(pr.get("mergeStateStatus") or "").upper() in ("DIRTY", "CONFLICTING"))


def pr_number(pr):
    try:
        return int(pr.get("number") if pr.get("number") is not None else pr.get("num"))
    except (TypeError, ValueError, AttributeError):
        return None


def pr_sha(pr) -> str:
    for key in ("headRefOid", "head_sha", "sha", "headSha"):
        val = pr.get(key) if isinstance(pr, dict) else None
        if val:
            return str(val).strip().lower()
    return ""


def pr_repo(pr) -> str:
    """Normalized 'owner/repo' from a PR dict, or '' when it names no repo."""
    if not isinstance(pr, dict):
        return ""
    val = pr.get("repo") or pr.get("repo_full_name") or pr.get("repository") or ""
    if isinstance(val, dict):
        val = val.get("nameWithOwner") or val.get("full_name") or ""
    text = str(val).strip().strip("/").lower()
    return text if re.fullmatch(r"[^/\s]+/[^/\s]+", text) else ""


def _has_branch_or_labels(pr) -> bool:
    return bool(pr.get("headRefName") or pr.get("branch") or _labels(pr))


def is_priority_pr(pr, roster=None) -> bool:
    """True when the PR is in the roster repo and its number is listed or it
    belongs to a named priority stream (exact branch, branch prefix or label)."""
    if not isinstance(pr, dict):
        return False
    r = roster if isinstance(roster, dict) and "priority_prs" in roster else load_roster()
    repo = pr_repo(pr)
    if repo and r.get("repo") and repo != str(r["repo"]).lower():
        return False
    number = pr_number(pr)
    if number is not None and number in r["priority_prs"]:
        return True
    branch = str(pr.get("headRefName") or pr.get("branch") or "").strip().lower()
    labels = _labels(pr)
    for name in r.get("named_streams") or []:
        if branch == name or branch.startswith(name + "/") or name in labels:
            return True
    if is_ready_for_qa_pr(pr):
        return True
    return False


def _gh_pr_view(repo: str, number: int, fields: str, jq: str):
    try:
        proc = subprocess.run(
            ["gh", "pr", "view", str(int(number)), "-R", str(repo), "--json", fields, "--jq", jq],
            capture_output=True, text=True, timeout=LOOKUP_TIMEOUT_S)
    except Exception:
        return None
    if getattr(proc, "returncode", 1) != 0:
        return None
    out = (getattr(proc, "stdout", "") or "").strip()
    return out or None


def lookup_head_sha(repo: str, number: int) -> str:
    """Head SHA of a PR via gh, or '' when it cannot be read or is malformed."""
    out = _gh_pr_view(repo, number, "headRefOid", ".headRefOid")
    sha = (out or "").strip().lower()
    return sha if SHA_RE.fullmatch(sha) else ""


def _parse_json_text(text, default=None):
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return default


def lookup_pr_info_checked(repo: str, number: int):
    """{sha, branch, labels} for a PR via gh; None when the lookup failed or output was malformed."""
    out = _gh_pr_view(repo, number,
                      "headRefOid,headRefName,labels,state,isDraft,mergeable,mergeStateStatus,baseRefName",
                      "{sha: .headRefOid, branch: .headRefName, labels: [.labels[].name], "
                      "state: .state, draft: .isDraft, mergeable: .mergeable, "
                      "merge_state: .mergeStateStatus, base: .baseRefName}")
    if out is None:
        return None
    doc = _parse_json_text(out)
    if not isinstance(doc, dict):
        return None
    sha = str(doc.get("sha") or "").strip().lower()
    labels = doc.get("labels") if isinstance(doc.get("labels"), list) else []
    info = {"sha": sha if SHA_RE.fullmatch(sha) else "",
            "branch": str(doc.get("branch") or "").strip(),
            "labels": [str(x) for x in labels]}
    # Extra PR facts are added only when gh returned them, so a sha/branch/labels
    # lookup stays the exact shape older callers and fixtures expect.
    if doc.get("state"):
        info["state"] = str(doc["state"]).strip().upper()
    if doc.get("draft") is not None:
        info["isDraft"] = bool(doc["draft"])
    if doc.get("mergeable") is not None:
        info["mergeable"] = doc["mergeable"]
    if doc.get("merge_state"):
        info["mergeStateStatus"] = str(doc["merge_state"]).strip().upper()
    if doc.get("base"):
        info["baseRefName"] = str(doc["base"]).strip()
    return info


def lookup_pr_info(repo: str, number: int) -> dict:
    """{sha, branch, labels} for a PR via gh; {} when it cannot be read.

    An empty dict from an info lookup is treated by trigger_review_loop as a
    failed lookup (retried as pending); a successful lookup always carries the
    sha/branch/labels keys, so non-priority results are a non-empty dict.
    """
    return lookup_pr_info_checked(repo, number) or {}


def state_key(repo: str, number: int, sha: str) -> str:
    return f"{str(repo).lower()}#{number}@{str(sha).lower()}"


def pending_key(repo: str, number: int) -> str:
    return f"{str(repo).lower()}#{number}"


def _pending_context(pr_view) -> dict:
    """Fields about the PR known right now, saved with a pending record for the retry.

    The head sha is never saved: a pending retry must re-resolve the current head.
    """
    ctx = {}
    if isinstance(pr_view, dict):
        if pr_view.get("title"):
            ctx["title"] = str(pr_view["title"])
        branch = pr_view.get("headRefName") or pr_view.get("branch")
        if branch:
            ctx["headRefName"] = str(branch)
        labels = _labels(pr_view)
        if labels:
            ctx["labels"] = labels
    return ctx


def _record_pending(state, repo: str, number: int, event, at, reason: str, extra=None) -> None:
    """Increment the pending retry record for this PR, keeping existing and known fields."""
    pk = pending_key(repo, number)
    prev_p = state["pending"].get(pk) if isinstance(state["pending"].get(pk), dict) else {}
    rec = dict(prev_p)
    rec.pop("sha", None)  # a pending retry always re-resolves the current head
    if isinstance(extra, dict):
        rec.update({k: v for k, v in extra.items() if v and k != "sha"})
    rec.update({"pr": number, "repo": repo, "event": event,
                "lookup_attempts": int(prev_p.get("lookup_attempts") or 0) + 1,
                "at": at, "reason": reason})
    state["pending"][pk] = rec


def resolve_loop_command(config, repo_dir: Path, pr: int, repo: str, python: str = None):
    """First configured loop CLI whose script exists under repo_dir, as an argv list."""
    python = python or sys.executable
    for item in config.get("loop_cli") or []:
        if not isinstance(item, dict):
            continue
        script = item.get("script") or ""
        command = item.get("command")
        if not isinstance(command, list) or not command:
            continue
        if script and not (Path(repo_dir) / script).is_file():
            continue
        argv = []
        for part in command:
            argv.append(str(part).format(
                python=python, pr=str(pr), repo=repo, loop_state=config.get("loop_state", ""),
                state_root=str(repo_dir),
            ))
        return argv, str(item.get("engine") or script or "loop")
    return None, None


def _state_path(state_root, config) -> Path:
    p = Path(config.get("state_file") or "orchestrator/review_loop_hook_state.json")
    if p.is_absolute():
        return p
    return (Path(state_root) / p) if state_root else (HERE.parent / p)


def _load_state(path: Path):
    """(state dict, None) or (None, reason) when the file exists but cannot be trusted."""
    p = Path(path)
    if not p.exists():
        return {"schema": STATE_SCHEMA, "triggered": {}, "pending": {}}, None
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return None, f"{type(exc).__name__}: {exc}"
    if not isinstance(doc, dict) or doc.get("schema") != STATE_SCHEMA or not isinstance(doc.get("triggered"), dict):
        return None, "wrong state schema"
    if not isinstance(doc.get("pending"), dict):
        doc["pending"] = {}
    if not isinstance(doc.get("holds"), dict):
        doc["holds"] = {}
    return doc, None


def _pid_alive(pid) -> bool:
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if os.name == "nt":
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        try:
            k32 = ctypes.windll.kernel32
            handle = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if not handle:
                return False
            try:
                code = ctypes.c_ulong()
                ok = k32.GetExitCodeProcess(handle, ctypes.byref(code))
                return bool(ok) and code.value == STILL_ACTIVE
            finally:
                k32.CloseHandle(handle)
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


# Runs the loop CLI as a child, enforces the timeout, kills the child on
# timeout and records the exit code beside the log, so a detached launch can
# still tell a good exit from a failed or timed-out one on a later tick.
_LAUNCH_WRAPPER = (
    "import json, os, subprocess, sys, time\n"
    "res, argv, timeout = sys.argv[1], json.loads(sys.argv[2]), float(sys.argv[3])\n"
    "rc, timed_out = 97, False\n"
    "try:\n"
    "    proc = subprocess.Popen(argv)\n"
    "    try:\n"
    "        rc = proc.wait(timeout=timeout)\n"
    "    except subprocess.TimeoutExpired:\n"
    "        timed_out = True\n"
    "        rc = 124\n"
    "        try:\n"
    "            if os.name == 'nt':\n"
    "                subprocess.run(['taskkill', '/PID', str(proc.pid), '/T', '/F'],\n"
    "                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)\n"
    "            else:\n"
    "                proc.kill()\n"
    "        except Exception:\n"
    "            pass\n"
    "        try:\n"
    "            proc.wait(timeout=10)\n"
    "        except Exception:\n"
    "            pass\n"
    "except Exception:\n"
    "    rc = 97\n"
    "try:\n"
    "    open(res, 'w', encoding='utf-8').write(json.dumps("
    "{'rc': rc, 'timed_out': timed_out, 'ended_at': time.time()}))\n"
    "except OSError:\n"
    "    pass\n"
    "sys.exit(0)\n"
)


def launch_result_path(log_path: str) -> str:
    return str(log_path) + ".result.json"


def _launch_detached(argv, cwd: str, log_path: str, timeout_s=None) -> dict:
    """Start argv detached through the exit-code wrapper, output to log_path, return at once."""
    lp = Path(log_path)
    lp.parent.mkdir(parents=True, exist_ok=True)
    res_path = launch_result_path(log_path)
    try:
        os.unlink(res_path)
    except OSError:
        pass
    kw = dict(cwd=cwd, stdin=subprocess.DEVNULL, stdout=None, stderr=subprocess.STDOUT, close_fds=True)
    if os.name == "nt":
        flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        kw["creationflags"] = flags
    else:
        kw["start_new_session"] = True
    timeout = float(timeout_s if timeout_s is not None else 1800)
    with open(lp, "a", encoding="utf-8") as fh:
        fh.write(f"\n--- {time.strftime('%Y-%m-%d %H:%M:%S')} launch: {argv} timeout={timeout}\n")
        fh.flush()
        kw["stdout"] = fh
        proc = subprocess.Popen(
            [sys.executable, "-c", _LAUNCH_WRAPPER, res_path, json.dumps(list(argv)), str(timeout)], **kw)
    return {"pid": proc.pid, "rc": None, "log": str(lp)}


def _read_launch_result(log_path) -> dict | None:
    if not log_path:
        return None
    try:
        doc = json.loads(Path(launch_result_path(str(log_path))).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if isinstance(doc, dict) and isinstance(doc.get("rc"), int):
        return doc
    return None


def _result_path_for(spath: Path, repo: str, number: int, sha: str, attempts: int) -> Path:
    slug = re.sub(r"[^a-z0-9]+", "_", str(repo).lower()).strip("_") or "repo"
    return spath.parent / "review_loop_logs" / f"{slug}-pr{number}-{sha[:12]}-a{attempts}.log"


def trigger_review_loop(pr, *, repo_dir=None, state_root=None, roster=None, config=None,
                        event="pr_opened", launcher=None, sha_lookup=None, info_lookup=None,
                        now=None, log=None, repo_full_name="", python=None,
                        max_attempts=MAX_LAUNCH_ATTEMPTS) -> dict:
    """Call the loop CLI for this PR when it is priority and this head was not seen.

    Returns {pr, repo, sha, triggered, ok, reason, engine, argv, rc, pid, log}. A
    launch is claimed in the state file before the process starts. A head is
    skipped while its process is alive and once its exit code is final (0 or 2);
    a launch error, a stale claim, a non-final exit code or a failed head-sha
    lookup is retried on later calls or tick() calls, up to max_attempts.
    """
    roster = roster if isinstance(roster, dict) and "priority_prs" in roster else load_roster()
    config = config if isinstance(config, dict) and "loop_cli" in config else load_config()
    repo_dir = Path(repo_dir) if repo_dir else HERE.parent
    number = pr_number(pr)
    repo = (repo_full_name or pr_repo(pr) or roster.get("repo") or "SkyLanter/Hermes").strip().lower()
    base = {"pr": number, "repo": repo, "sha": "", "triggered": False, "ok": False, "reason": "",
            "engine": None, "argv": None, "rc": None, "pid": None, "log": None}
    if not config.get("enabled", True):
        base["reason"] = "disabled"
        return base
    if not roster.get("repo") or repo != str(roster["repo"]).lower():
        base["reason"] = "not priority"
        return base
    if event and event not in (config.get("events") or []):
        base["reason"] = f"event ignored: {event}"
        return base
    pr_view = pr if isinstance(pr, dict) else {}
    priority = is_priority_pr(pr_view, roster)
    info = None
    lookup_failed = False
    if not priority and number is not None and not _has_branch_or_labels(pr_view):
        try:
            info = (info_lookup or lookup_pr_info_checked)(repo, number)
        except Exception:  # noqa: BLE001 - a failed lookup is retried, never a verdict
            info = None
        if not info or not isinstance(info, dict):
            lookup_failed = True
        else:
            pr_view = dict(pr_view)
            if info.get("sha"):
                pr_view["headRefOid"] = info["sha"]
            if info.get("branch"):
                pr_view["headRefName"] = info["branch"]
            if info.get("labels"):
                pr_view["labels"] = info["labels"]
            if info.get("mergeable") is not None:
                pr_view["mergeable"] = info["mergeable"]
            if info.get("mergeStateStatus"):
                pr_view["mergeStateStatus"] = info["mergeStateStatus"]
            priority = is_priority_pr(pr_view, roster)
    if lookup_failed and number is not None:
        at = time.time() if now is None else now
        spath = _state_path(state_root, config)
        state, err = _load_state(spath)
        if state is not None:
            _record_pending(state, repo, number, event, at, "priority lookup failed",
                            extra=_pending_context(pr_view))
            _save_state(spath, state)
        if log:
            log(f"REVIEW-HOOK pr #{number} {event}: priority info lookup failed for {repo}; retrying on a later tick")
        base["reason"] = "priority lookup failed"
        return base
    if not priority:
        if number is not None:
            spath = _state_path(state_root, config)
            state, err = _load_state(spath)
            if state is not None and pending_key(repo, number) in state["pending"]:
                state["pending"].pop(pending_key(repo, number), None)
                _save_state(spath, state)
        base["reason"] = "not priority"
        return base
    if _merge_conflict(pr_view):
        # A merge conflict routes the piece back to fix and re-review (no human step):
        # record the conflict in state and launch the auto chain, whose fixer resolves it.
        at = time.time() if now is None else now
        spath = _state_path(state_root, config)
        state, err = _load_state(spath)
        if state is not None and number is not None:
            state.setdefault("holds", {})[pending_key(repo, number)] = {
                "pr": number, "repo": repo, "event": event, "reason": "merge conflict; fix and re-review",
                "at": at, "mergeable": pr_view.get("mergeable"),
                "mergeStateStatus": pr_view.get("mergeStateStatus")}
            _save_state(spath, state)
        if log:
            log(f"REVIEW-HOOK pr #{number} {event}: merge conflict; launching fix and re-review")
    at = time.time() if now is None else now
    spath = _state_path(state_root, config)
    sha = pr_sha(pr_view) or ((info or {}).get("sha") or "") or (sha_lookup or lookup_head_sha)(repo, number)
    sha = str(sha or "").strip().lower()
    if not SHA_RE.fullmatch(sha):
        base["reason"] = "no head sha"
        state, err = _load_state(spath)
        if state is not None and number is not None:
            _record_pending(state, repo, number, event, at, "no head sha",
                            extra=_pending_context(pr_view))
            _save_state(spath, state)
        if log:
            log(f"REVIEW-HOOK pr #{number} {event}: no head sha for {repo}; skipping")
        return base
    base["sha"] = sha
    argv, engine = resolve_loop_command(config, repo_dir, number, repo, python=python)
    if not argv:
        base["reason"] = "no loop cli available"
        state, err = _load_state(spath)
        if state is not None and number is not None:
            _record_pending(state, repo, number, event, at, "no loop cli available",
                            extra=_pending_context(pr_view))
            _save_state(spath, state)
        if log:
            log(f"REVIEW-HOOK pr #{number} {event} sha={sha[:12]}: no loop cli available in {repo_dir}; retrying on a later tick")
        return base
    base["engine"], base["argv"] = engine, argv
    state, err = _load_state(spath)
    if state is None:
        base["reason"] = f"state unreadable: {err}"
        if log:
            log(f"REVIEW-HOOK pr #{number} {event}: state file {spath} unreadable ({err}); not launching")
        return base
    if number is not None:
        state["pending"].pop(pending_key(repo, number), None)
    key = state_key(repo, number, sha)
    prev = state["triggered"].get(key) if isinstance(state["triggered"].get(key), dict) else None
    attempts = int(prev.get("attempts") or 0) if prev else 0
    if prev:
        outcome = _read_launch_result(prev.get("log"))
        if outcome is not None:
            rc = outcome["rc"]
            prev.update(status="finished", rc=rc)
            if rc in FINAL_RC:
                _save_state(spath, state)
                base["rc"] = rc
                base["reason"] = "already triggered"
                base.update(ok=True, pid=prev.get("pid"), log=prev.get("log"))
                return base
            if attempts >= int(max_attempts):
                _save_state(spath, state)
                base["rc"] = rc
                base["reason"] = f"retries exhausted (last rc {rc})"
                return base
        elif prev.get("status") == "started" and _pid_alive(prev.get("pid")):
            base["reason"] = "already triggered"
            base.update(ok=True, rc=0, pid=prev.get("pid"), log=prev.get("log"))
            return base
        elif attempts >= int(max_attempts):
            base["reason"] = "retries exhausted"
            return base
    attempts += 1
    log_path = str(_result_path_for(spath, repo, number, sha, attempts))
    Path(log_path).parent.mkdir(parents=True, exist_ok=True)
    rec = {"pr": number, "repo": repo, "sha": sha, "event": event, "engine": engine, "argv": argv,
           "status": "claim", "attempts": attempts, "at": at, "log": log_path}
    state["triggered"][key] = rec
    _save_state(spath, state)
    try:
        res = (launcher or _launch_detached)(argv, cwd=str(repo_dir), log_path=log_path,
                                             timeout_s=int(config.get("timeout_s") or 1800)) or {}
        pid = int(res.get("pid")) if res.get("pid") else None
        rc = res.get("rc")
        rec.update(status="started", pid=pid, rc=rc, log=res.get("log") or log_path, started_at=at)
        base.update(triggered=True, ok=True, pid=pid, rc=rc, log=rec["log"],
                    reason="launched" if attempts == 1 else f"relaunched (attempt {attempts})")
    except Exception as exc:
        rec.update(status="launch_error", error=f"{type(exc).__name__}: {exc}", log=log_path)
        base.update(triggered=False, ok=False, reason=f"error: {type(exc).__name__}: {exc}", log=log_path)
    state["triggered"][key] = rec
    _save_state(spath, state)
    if log:
        log(f"REVIEW-HOOK pr #{number} {event} sha={sha[:12]} engine={engine} "
            f"status={rec['status']} attempts={attempts} reason={base['reason']}")
    return base


def tick(root, *, repo_dir=None, roster=None, config=None, launcher=None, info_lookup=None,
         sha_lookup=None, now=None, log=None, max_attempts=MAX_LAUNCH_ATTEMPTS,
         retry_backoff_s=None) -> dict:
    """Per-tick sweep: retry failed/stale/non-final heads and pending sha lookups.

    Backoff after attempt N is retry_backoff_s * 2^(N-1); a record is retried on
    the first tick at or after its last attempt plus that wait, up to max_attempts.
    """
    roster = roster if isinstance(roster, dict) and "priority_prs" in roster else load_roster()
    config = config if isinstance(config, dict) and "loop_cli" in config else load_config()
    now = time.time() if now is None else now
    cfg_backoff = config.get("retry_backoff_s")
    backoff = float(retry_backoff_s if retry_backoff_s is not None
                    else (DEFAULT_RETRY_BACKOFF_S if cfg_backoff is None else cfg_backoff))
    spath = _state_path(root, config)
    state, err = _load_state(spath)
    out = {"retried": [], "pending": []}
    if state is None:
        if log:
            log(f"REVIEW-HOOK tick: state file {spath} unreadable ({err}); not retrying")
        return out
    for rec in list(state["triggered"].values()):
        if not isinstance(rec, dict) or not rec.get("sha"):
            continue
        outcome = _read_launch_result(rec.get("log"))
        if outcome is not None and outcome["rc"] in FINAL_RC:
            continue
        if outcome is None and rec.get("status") == "started" and _pid_alive(rec.get("pid")):
            continue
        attempts = int(rec.get("attempts") or 1)
        if attempts >= int(max_attempts):
            continue
        last = rec.get("started_at") or rec.get("at") or 0
        if (now - float(last)) < backoff * (2 ** (attempts - 1)):
            continue
        pr = {"number": rec.get("pr"), "repo": rec.get("repo"), "headRefOid": rec.get("sha")}
        res = trigger_review_loop(pr, state_root=root, repo_dir=repo_dir, roster=roster, config=config,
                                  event=rec.get("event") or "job_done", launcher=launcher,
                                  sha_lookup=sha_lookup, now=now, log=log, max_attempts=max_attempts)
        if res.get("triggered") or "relaunch" in str(res.get("reason")):
            out["retried"].append(res)
    for pk, prec in list(state["pending"].items()):
        if not isinstance(prec, dict) or prec.get("pr") is None:
            continue
        lookups = int(prec.get("lookup_attempts") or 1)
        if lookups >= int(max_attempts):
            continue
        if (now - float(prec.get("at") or 0)) < backoff * (2 ** (lookups - 1)):
            continue
        # No saved sha, branch or labels carry over: the retry re-resolves the
        # current head and fresh branch/labels so a stale sha or removed label
        # can never launch the loop for the wrong head or the wrong priority.
        pr = {"number": prec.get("pr"), "repo": prec.get("repo")}
        if prec.get("title"):
            pr["title"] = prec["title"]
        res = trigger_review_loop(pr, state_root=root, repo_dir=repo_dir, roster=roster, config=config,
                                  event=prec.get("event") or "job_done", launcher=launcher,
                                  info_lookup=info_lookup, sha_lookup=sha_lookup, now=now, log=log,
                                  max_attempts=max_attempts)
        if res.get("triggered"):
            out["pending"].append(res)
    return out


def on_pr_opened(root, pr, *, repo_dir=None, **kw) -> dict:
    """PR-opened path: trigger the loop for a priority PR once per head."""
    return trigger_review_loop(pr, state_root=root, repo_dir=repo_dir, event="pr_opened", **kw)


def on_ready_for_qa(root, pr, *, repo_dir=None, **kw) -> dict:
    """Ready-for-qa path: any piece PR from the roster repo enters the review chain.

    Marks the PR record as ready-for-qa so the stale priority roster cannot skip
    it, then triggers the loop once per head. A conflicting PR is held and
    reported by trigger_review_loop instead of being launched.
    """
    marked = dict(pr) if isinstance(pr, dict) else {}
    marked["piece_state"] = "ready-for-qa"
    return trigger_review_loop(marked, state_root=root, repo_dir=repo_dir, event="pr_opened", **kw)


def on_job_done(root, plan, *, repo_dir=None, **kw) -> list:
    """Post-job path: trigger the loop for every priority PR the finished job opened."""
    out = []
    for pr in (plan or {}).get("opened_prs") or []:
        if isinstance(pr, dict):
            out.append(trigger_review_loop(pr, state_root=root, repo_dir=repo_dir, event="job_done", **kw))
    return out


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Priority PR automatic review-loop hook")
    p.add_argument("--event", choices=("pr_opened", "job_done"), default="")
    p.add_argument("--pr", type=int, default=0)
    p.add_argument("--sha", default="")
    p.add_argument("--title", default="")
    p.add_argument("--branch", default="")
    p.add_argument("--repo-full-name", default="")
    p.add_argument("--plan-file", default="")
    p.add_argument("--repo-dir", default="", help="checkout holding the loop CLI (default: this repo)")
    p.add_argument("--state-root", default="", help="root holding orchestrator state (default: repo dir)")
    p.add_argument("--roster", default="")
    p.add_argument("--config", default="")
    p.add_argument("--tick", action="store_true", help="run the retry sweep instead of an event")
    return p


def main(argv=None) -> int:
    a = build_parser().parse_args(argv)
    try:
        config = load_config(a.config or None)
        roster = load_roster(a.roster or config.get("roster_path") or None)
    except ValueError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 1
    repo_dir = Path(a.repo_dir).resolve() if a.repo_dir else HERE.parent
    root = Path(a.state_root).resolve() if a.state_root else repo_dir
    if a.tick:
        print(json.dumps({"ok": True, "result": tick(root, repo_dir=repo_dir, roster=roster, config=config)}))
        return 0
    if a.event not in ("pr_opened", "job_done"):
        print(json.dumps({"ok": False, "error": "--event pr_opened or job_done is required"}))
        return 1
    if a.event == "job_done":
        try:
            plan = json.loads(Path(a.plan_file).read_text(encoding="utf-8")) if a.plan_file else {"opened_prs": []}
        except (OSError, ValueError) as exc:
            print(json.dumps({"ok": False, "error": f"plan file: {exc}"}))
            return 1
        results = on_job_done(root, plan, repo_dir=repo_dir, roster=roster, config=config,
                              repo_full_name=a.repo_full_name)
        print(json.dumps({"ok": True, "results": results}))
        return 0
    if not a.pr:
        print(json.dumps({"ok": False, "error": "--pr is required for pr_opened"}))
        return 1
    pr = {"number": a.pr, "headRefOid": a.sha, "title": a.title, "headRefName": a.branch,
          "repo": a.repo_full_name}
    res = on_pr_opened(root, pr, repo_dir=repo_dir, roster=roster, config=config)
    print(json.dumps({"ok": True, "result": res}))
    return 0


if __name__ == "__main__":
    sys.exit(main())