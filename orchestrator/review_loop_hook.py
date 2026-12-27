#!/usr/bin/env python3
"""Workflow hook: start the automatic PR review-fix loop for priority PRs.

Owns the wiring only. The loop runner and reviewers live in other files
(orchestrator/review_loop.py or orchestrator/pr_review_loop_cli.py); this module
decides whether a PR is priority, calls that CLI once per PR head, and records
what it called.

Called by the orchestrator's PR-opened path and post-job (job done) path, with no
human ask:

    review_loop_hook.on_pr_opened(root, pr)
    review_loop_hook.on_job_done(root, plan)

Roster: orchestrator/priority_review_roster.json
Config: orchestrator/priority_review_workflow.json

The loop CLI is launched detached (Popen, output to a log file beside the state
file) so advance() never waits on a review loop. A claim is written to the state
file before launch, so a crash between claim and launch never runs the loop twice
for the same head, and the same head is skipped while its process is alive. A PR
entry from the orchestrator has no head sha, so the head sha is looked up with gh
when missing; if the lookup fails the event is logged and nothing is triggered.
A launch error or a stale claim (process gone) is retried on later events, up to
MAX_LAUNCH_ATTEMPTS per head.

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
OK_RC = (0, 2, 3)  # runner: 0 merged, 2 blocked; engine CLI: 3 deferred
MAX_LAUNCH_ATTEMPTS = 3
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
SHA_LOOKUP_TIMEOUT_S = 30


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
    return False


def lookup_head_sha(repo: str, number: int) -> str:
    """Head SHA of a PR via gh, or '' when it cannot be read or is malformed."""
    try:
        proc = subprocess.run(
            ["gh", "pr", "view", str(int(number)), "-R", str(repo), "--json", "headRefOid",
             "--jq", ".headRefOid"],
            capture_output=True, text=True, timeout=SHA_LOOKUP_TIMEOUT_S)
    except Exception:
        return ""
    if getattr(proc, "returncode", 1) != 0:
        return ""
    sha = (getattr(proc, "stdout", "") or "").strip().lower()
    return sha if SHA_RE.fullmatch(sha) else ""


def state_key(repo: str, number: int, sha: str) -> str:
    return f"{str(repo).lower()}#{number}@{str(sha).lower()}"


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
        return {"schema": STATE_SCHEMA, "triggered": {}}, None
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return None, f"{type(exc).__name__}: {exc}"
    if not isinstance(doc, dict) or doc.get("schema") != STATE_SCHEMA or not isinstance(doc.get("triggered"), dict):
        return None, "wrong state schema"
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


# Runs the loop CLI as a child and records its exit code beside the log, so a
# detached launch can still tell a good exit from a failed one on a later tick.
_LAUNCH_WRAPPER = (
    "import json, subprocess, sys, time\n"
    "res, argv = sys.argv[1], json.loads(sys.argv[2])\n"
    "try:\n"
    "    rc = subprocess.run(argv).returncode\n"
    "except Exception:\n"
    "    rc = 97\n"
    "try:\n"
    "    open(res, 'w', encoding='utf-8').write(json.dumps({'rc': rc, 'ended_at': time.time()}))\n"
    "except OSError:\n"
    "    pass\n"
    "sys.exit(0)\n"
)


def launch_result_path(log_path: str) -> str:
    return str(log_path) + ".result.json"


def _launch_detached(argv, cwd: str, log_path: str) -> dict:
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
    with open(lp, "a", encoding="utf-8") as fh:
        fh.write(f"\n--- {time.strftime('%Y-%m-%d %H:%M:%S')} launch: {argv}\n")
        fh.flush()
        kw["stdout"] = fh
        proc = subprocess.Popen([sys.executable, "-c", _LAUNCH_WRAPPER, res_path, json.dumps(list(argv))], **kw)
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


def trigger_review_loop(pr, *, repo_dir=None, state_root=None, roster=None, config=None,
                        event="pr_opened", launcher=None, sha_lookup=None, now=None, log=None,
                        repo_full_name="", python=None, max_attempts=MAX_LAUNCH_ATTEMPTS) -> dict:
    """Call the loop CLI for this PR when it is priority and this head was not seen.

    Returns {pr, repo, sha, triggered, ok, reason, engine, argv, rc, pid, log}. A
    launch is claimed in the state file before the process starts; a second call
    for the same repo, PR and head is skipped while its process is alive or after
    max_attempts. A failed launch or a claim whose process is gone is retried on a
    later event (bounded by max_attempts).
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
    if not is_priority_pr(pr, roster):
        base["reason"] = "not priority"
        return base
    if event and event not in (config.get("events") or []):
        base["reason"] = f"event ignored: {event}"
        return base
    sha = pr_sha(pr) or (sha_lookup or lookup_head_sha)(repo, number)
    sha = str(sha or "").strip().lower()
    if not SHA_RE.fullmatch(sha):
        base["reason"] = "no head sha"
        if log:
            log(f"REVIEW-HOOK pr #{number} {event}: no head sha for {repo}; skipping")
        return base
    base["sha"] = sha
    argv, engine = resolve_loop_command(config, repo_dir, number, repo, python=python)
    if not argv:
        base["reason"] = "no loop cli available"
        if log:
            log(f"REVIEW-HOOK pr #{number} {event} sha={sha[:12]}: no loop cli available in {repo_dir}")
        return base
    base["engine"], base["argv"] = engine, argv
    spath = _state_path(state_root, config)
    state, err = _load_state(spath)
    if state is None:
        base["reason"] = f"state unreadable: {err}"
        if log:
            log(f"REVIEW-HOOK pr #{number} {event}: state file {spath} unreadable ({err}); not launching")
        return base
    key = state_key(repo, number, sha)
    prev = state["triggered"].get(key) if isinstance(state["triggered"].get(key), dict) else None
    attempts = int(prev.get("attempts") or 0) if prev else 0
    if prev:
        status = prev.get("status")
        outcome = _read_launch_result(prev.get("log"))
        if outcome is not None:
            rc = outcome["rc"]
            prev.update(status="finished", rc=rc)
            state["triggered"][key] = prev
            _atomic_write(spath, json.dumps(state, indent=2, sort_keys=True) + "\n")
            base["rc"] = rc
            if rc in OK_RC:
                base["reason"] = "already triggered"
                base.update(ok=True, pid=prev.get("pid"), log=prev.get("log"))
                return base
            if attempts >= int(max_attempts):
                base["reason"] = f"retries exhausted (last rc {rc})"
                return base
        elif status == "started" and _pid_alive(prev.get("pid")):
            base["reason"] = "already triggered"
            base.update(ok=True, rc=0, pid=prev.get("pid"), log=prev.get("log"))
            return base
        elif attempts >= int(max_attempts):
            base["reason"] = "retries exhausted"
            return base
    attempts += 1
    at = time.time() if now is None else now
    log_path = str(spath.parent / "review_loop_hook.log")
    rec = {"pr": number, "repo": repo, "sha": sha, "event": event, "engine": engine, "argv": argv,
           "status": "claim", "attempts": attempts, "at": at}
    state["triggered"][key] = rec
    _atomic_write(spath, json.dumps(state, indent=2, sort_keys=True) + "\n")
    try:
        res = (launcher or _launch_detached)(argv, cwd=str(repo_dir), log_path=log_path)
        pid = int(res.get("pid")) if res.get("pid") else None
        rc = res.get("rc")
        rec.update(status="started", pid=pid, rc=rc, log=res.get("log") or log_path, started_at=at)
        base.update(triggered=True, ok=True, pid=pid, rc=rc, log=rec["log"],
                    reason="launched" if attempts == 1 else f"relaunched (attempt {attempts})")
    except Exception as exc:
        rec.update(status="launch_error", error=f"{type(exc).__name__}: {exc}", log=log_path)
        base.update(triggered=False, ok=False, reason=f"error: {type(exc).__name__}: {exc}", log=log_path)
    state["triggered"][key] = rec
    _atomic_write(spath, json.dumps(state, indent=2, sort_keys=True) + "\n")
    if log:
        log(f"REVIEW-HOOK pr #{number} {event} sha={sha[:12]} engine={engine} "
            f"status={rec['status']} attempts={attempts} reason={base['reason']}")
    return base


def on_pr_opened(root, pr, *, repo_dir=None, **kw) -> dict:
    """PR-opened path: trigger the loop for a priority PR once per head."""
    return trigger_review_loop(pr, state_root=root, repo_dir=repo_dir, event="pr_opened", **kw)


def on_job_done(root, plan, *, repo_dir=None, **kw) -> list:
    """Post-job path: trigger the loop for every priority PR the finished job opened."""
    out = []
    for pr in (plan or {}).get("opened_prs") or []:
        if isinstance(pr, dict):
            out.append(trigger_review_loop(pr, state_root=root, repo_dir=repo_dir, event="job_done", **kw))
    return out


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Priority PR automatic review-loop hook")
    p.add_argument("--event", choices=("pr_opened", "job_done"), required=True)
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
    pr = {"number": a.pr, "headRefOid": a.sha, "title": a.title, "headRefName": a.branch}
    res = on_pr_opened(root, pr, repo_dir=repo_dir, roster=roster, config=config,
                       repo_full_name=a.repo_full_name)
    print(json.dumps({"ok": True, "result": res}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
