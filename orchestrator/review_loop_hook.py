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

CLI:
    python orchestrator/review_loop_hook.py --event pr_opened --pr 26 --sha <sha> --title "..." --branch "..."
    python orchestrator/review_loop_hook.py --event job_done --plan-file plan.json
Exit 0 when the event was handled (triggered or skipped by rule), 1 on bad input or IO error.
"""
from __future__ import annotations

import argparse
import json
import os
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
OK_CODES = (0, 2, 3)  # runner: 0 merged, 2 blocked; engine CLI: 3 deferred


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
        "repo": str(doc.get("repo") or "SkyLanter/Hermes"),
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
        val = pr.get(key)
        if val:
            return str(val).strip()
    return ""


def is_priority_pr(pr, roster=None) -> bool:
    """True when the PR number is listed or it belongs to a named priority stream."""
    if not isinstance(pr, dict):
        return False
    r = roster if isinstance(roster, dict) and "priority_prs" in roster else load_roster()
    number = pr_number(pr)
    if number is not None and number in r["priority_prs"]:
        return True
    branch = str(pr.get("headRefName") or pr.get("branch") or "").strip().lower()
    title = str(pr.get("title") or "").lower()
    labels = _labels(pr)
    for name in r.get("named_streams") or []:
        spaced = name.replace("-", " ")
        if branch == name or name in labels or name in title or spaced in title:
            return True
    return False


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


def _load_state(path: Path) -> dict:
    doc = _read_json(path)
    if not isinstance(doc, dict) or doc.get("schema") != STATE_SCHEMA or not isinstance(doc.get("triggered"), dict):
        return {"schema": STATE_SCHEMA, "triggered": {}}
    return doc


def trigger_review_loop(pr, *, repo_dir=None, state_root=None, roster=None, config=None,
                        event="pr_opened", runner=None, now=None, log=None,
                        repo_full_name="", python=None) -> dict:
    """Call the loop CLI for this PR when it is priority and this head was not seen.

    Returns {pr, triggered, ok, reason, engine, argv, rc}. A second call for the
    same PR and head is skipped with reason "already triggered".
    """
    roster = roster if isinstance(roster, dict) and "priority_prs" in roster else load_roster()
    config = config if isinstance(config, dict) and "loop_cli" in config else load_config()
    repo_dir = Path(repo_dir) if repo_dir else HERE.parent
    number = pr_number(pr)
    base = {"pr": number, "triggered": False, "ok": False, "reason": "", "engine": None, "argv": None, "rc": None}
    if not config.get("enabled", True):
        base["reason"] = "disabled"
        return base
    if not is_priority_pr(pr, roster):
        base["reason"] = "not priority"
        return base
    if event and event not in (config.get("events") or []):
        base["reason"] = f"event ignored: {event}"
        return base
    sha = pr_sha(pr)
    repo = repo_full_name or pr.get("repo") or roster.get("repo") or "SkyLanter/Hermes"
    argv, engine = resolve_loop_command(config, repo_dir, number, repo, python=python)
    if not argv:
        base["reason"] = "no loop cli available"
        return base
    spath = _state_path(state_root, config)
    state = _load_state(spath)
    key = f"{number}:{sha.lower()}" if sha else str(number)
    if key in state["triggered"]:
        base["reason"] = "already triggered"
        return base
    base["engine"], base["argv"] = engine, argv
    run = runner or (lambda cmd, **kw: subprocess.run(cmd, **kw))
    try:
        proc = run(argv, cwd=str(repo_dir), capture_output=True, text=True,
                   timeout=int(config.get("timeout_s") or 1800))
        rc = int(getattr(proc, "returncode", 1))
    except Exception as exc:
        base["reason"] = f"error: {type(exc).__name__}: {exc}"
        if log:
            log(f"REVIEW-HOOK error pr #{number}: {base['reason']}")
        return base
    at = time.time() if now is None else now
    state["triggered"][key] = {"pr": number, "sha": sha, "event": event, "engine": engine,
                               "argv": argv, "rc": rc, "at": at}
    _atomic_write(spath, json.dumps(state, indent=2, sort_keys=True) + "\n")
    base.update(triggered=True, ok=rc in OK_CODES, rc=rc,
                reason="launched" if rc in OK_CODES else f"cli exit {rc}")
    if log:
        log(f"REVIEW-HOOK pr #{number} {event} sha={sha[:12] or '-'} engine={engine} rc={rc}")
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
        roster = load_roster(a.roster or None)
        config = load_config(a.config or None)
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
