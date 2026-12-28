#!/usr/bin/env python3
"""GitHub workflow trigger for the automatic PR review-fix loop.

Turns a pull_request (or workflow_dispatch) event into a trigger record that the
loop engine CLI consumes using the contract in docs/PR-REVIEW-LOOP.md:

  emit  build review-loop-trigger.json from the GitHub event (no network)
  run   advance the loop engine tick for the triggered PR plus the priority list

Contract notes:
  * A new PR is added to the loop's PR list automatically (the event PR number is
    merged into the engine's priority_prs), so a future PR is picked up with nobody
    asking.
  * Review order is DeepSeek 1214 first, then Opus 5.6 on the same head SHA, through
    orchestrator/pr_review_loop_cli.py tick (same-SHA rule, fix and re-review,
    gated merge).
  * On a runner without the reviewer CLIs (for example a GitHub-hosted runner), `run`
    exits 3 (deferred) and the trigger record artifact stays for the orchestrator
    host tick. It never fakes a review.
Exit codes: 0 ok/skipped, 2 engine reported a blocked PR, 3 deferred (runner has no
reviewer CLIs or no engine CLI), 1 usage/IO error.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

TRIGGER_SCHEMA = "hermes-pr-review-loop-trigger/1"
ENGINE_CLI = "orchestrator/pr_review_loop_cli.py"
ENGINE_CONTRACT = "docs/PR-REVIEW-LOOP.md"
STATE_SCHEMA = "hermes-pr-review-loop/1"
REVIEWERS = ["deepseek", "sonnet"]
DEFAULT_PRIORITY = [12, 13, 15, 20, 24, 25, 26, 27, 28]
DEFAULT_STATE = "C:/AI/orchestrator/state/pr-review-loop.json"
TRIGGER_ACTIONS = ("opened", "synchronize", "reopened", "ready_for_review")
BASE_BRANCH = "main"


def repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _iso_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _prs_from(value) -> list[int]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        parts = [str(v) for v in value]
    else:
        parts = str(value).replace(" ", ",").split(",")
    out = []
    for part in parts:
        part = part.strip()
        if part.isdigit():
            out.append(int(part))
    return out


def load_config(config_path: str | None) -> tuple[dict, str]:
    """Read the loop config JSON. Returns (cfg, warning); a missing or unreadable
    path yields ({}, warning) so the caller records why defaults were used."""
    if not config_path:
        return {}, ""
    path = Path(config_path)
    if not path.is_file():
        return {}, f"config_not_found:{config_path}"
    try:
        cfg = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {}, f"config_unreadable:{config_path}:{type(exc).__name__}"
    if not isinstance(cfg, dict):
        return {}, f"config_not_object:{config_path}"
    return cfg, ""


def load_priority(cfg: dict, override: str | None) -> list[int]:
    if override:
        return sorted(set(_prs_from(override)))
    if cfg.get("priority_prs") is not None:
        return sorted(set(_prs_from(cfg.get("priority_prs"))))
    return list(DEFAULT_PRIORITY)


def load_merge_policy(cfg: dict) -> str:
    if cfg.get("merge_policy"):
        return str(cfg["merge_policy"])
    return "boss_ok"


def tick_argv(repo: str, state: str, prs: list[int], config_path: str = "") -> list[str]:
    argv = [
        sys.executable or "python",
        ENGINE_CLI,
        "tick",
        "--repo",
        repo,
        "--state",
        state,
        "--prs",
        ",".join(str(n) for n in sorted(set(prs))),
    ]
    if config_path:
        argv += ["--config", config_path]
    return argv


def build_trigger(event: dict, repo: str, priority: list[int], merge_policy: str) -> dict:
    """Build a trigger record from a GitHub event payload."""
    event_name = os.environ.get("GITHUB_EVENT_NAME") or ("pull_request" if "pull_request" in event else "workflow_dispatch")
    record: dict = {
        "schema": TRIGGER_SCHEMA,
        "repo": repo,
        "event": event_name,
        "action": "",
        "triggered_at": _iso_now(),
        "reviewers": list(REVIEWERS),
        "merge_policy": merge_policy,
        "engine": {
            "cli": ENGINE_CLI,
            "contract": ENGINE_CONTRACT,
            "state_schema": STATE_SCHEMA,
            "state_env": "PR_REVIEW_LOOP_STATE",
            "config_env": "PR_REVIEW_LOOP_CONFIG",
            "default_state": DEFAULT_STATE,
        },
    }

    pr = event.get("pull_request") if isinstance(event, dict) else None
    if isinstance(pr, dict):
        action = str(event.get("action") or "")
        base = ((pr.get("base") or {}).get("ref") or "")
        number = int(pr.get("number") or 0)
        head_sha = str((pr.get("head") or {}).get("sha") or "")
        record["pr"] = {
            "number": number,
            "head_sha": head_sha,
            "base": base,
            "draft": bool(pr.get("draft")),
            "title": str(pr.get("title") or ""),
            "url": str(pr.get("html_url") or ""),
        }
        record["action"] = action
        reason = ""
        if action not in TRIGGER_ACTIONS:
            reason = f"action_not_watched:{action}"
        elif base != BASE_BRANCH:
            reason = f"base_not_main:{base}"
        elif pr.get("draft"):
            reason = "draft"
        elif not number or not head_sha:
            reason = "missing_pr_number_or_sha"
        if reason:
            record["skip"] = True
            record["skip_reason"] = reason
            record["prs"] = []
            return record
        prs = sorted(set(priority) | {number})
    else:
        inputs = (event or {}).get("inputs") or {}
        number = int(str(inputs.get("pr") or "0") or 0) if str(inputs.get("pr") or "").isdigit() else 0
        record["action"] = "workflow_dispatch"
        if not number:
            record["skip"] = True
            record["skip_reason"] = "dispatch_missing_pr"
            record["prs"] = []
            return record
        # The dispatch payload carries only the PR number. base/draft/head are
        # unverified here and are looked up before the tick in cmd_run.
        record["pr"] = {"number": number, "head_sha": "", "base": "", "draft": None,
                        "title": "", "url": "", "verified": False}
        prs = sorted(set(priority) | {number})

    state = os.environ.get("PR_REVIEW_LOOP_STATE") or DEFAULT_STATE
    config_path = os.environ.get("PR_REVIEW_LOOP_CONFIG") or ""
    record["prs"] = prs
    record["tick"] = {
        "argv": tick_argv(repo, state, prs, config_path),
        "prs": prs,
        "state": state,
        "config": config_path,
    }
    return record


def _reviewer_clis_available(config_path: str) -> tuple[bool, str]:
    if not shutil.which("gh"):
        return False, "gh_missing"
    if not shutil.which("hermes"):
        return False, "deepseek_cli_missing:hermes"
    claude_cli = os.environ.get("PR_REVIEW_LOOP_CLAUDE_CLI") or "claude"
    if not Path(claude_cli).is_file() and not shutil.which(claude_cli):
        return False, "sonnet_cli_missing:claude"
    return True, ""


def cmd_emit(args) -> int:
    event_path = Path(args.event or os.environ.get("GITHUB_EVENT_PATH") or "")
    if not event_path.is_file():
        raise ValueError("event payload not found (pass --event or GITHUB_EVENT_PATH)")
    event = json.loads(event_path.read_text(encoding="utf-8"))
    config_path = args.config or os.environ.get("PR_REVIEW_LOOP_CONFIG") or ""
    cfg, warning = load_config(config_path)
    priority = load_priority(cfg, args.priority)
    record = build_trigger(event, args.repo, priority, load_merge_policy(cfg))
    if warning:
        record["config_warning"] = warning
    text = json.dumps(record, indent=2, sort_keys=True) + "\n"
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8", newline="\n")
    print(text, end="")
    return 0


def _gh_pr_view(repo: str, number: int) -> dict | None:
    """Look up a PR with gh (read only). Returns None when the lookup fails."""
    try:
        proc = subprocess.run(
            ["gh", "pr", "view", str(number), "--repo", repo, "--json",
             "number,state,isDraft,baseRefName,headRefOid,title,url"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    try:
        info = json.loads(proc.stdout)
    except ValueError:
        return None
    return info if isinstance(info, dict) else None


def _dispatch_eligibility(trigger: dict, pr: dict) -> str:
    """Reason the dispatch PR is not eligible, or '' when it is (main base, open, not draft)."""
    if pr.get("base") != BASE_BRANCH:
        return f"base_not_main:{pr.get('base')}"
    if pr.get("draft"):
        return "draft"
    state = str(pr.get("state") or "")
    if state and state != "OPEN":
        return f"pr_not_open:{state}"
    if not pr.get("head_sha"):
        return "missing_head_sha"
    return ""


def cmd_run(args) -> int:
    trigger = json.loads(Path(args.trigger).read_text(encoding="utf-8"))
    if trigger.get("schema") != TRIGGER_SCHEMA:
        raise ValueError(f"unexpected trigger schema: {trigger.get('schema')!r}")
    result: dict = {"schema": "hermes-pr-review-loop-trigger-result/1", "repo": trigger.get("repo"),
                    "pr": (trigger.get("pr") or {}).get("number"), "ran": False}
    if trigger.get("skip"):
        result.update(status="skipped", reason=trigger.get("skip_reason"))
        _write_result(args.out, result)
        return 0
    pr = trigger.get("pr") or {}
    if trigger.get("event") == "workflow_dispatch" or pr.get("verified") is False:
        # Dispatch carries only a PR number: verify base, draft and head before ticking.
        info = _gh_pr_view(trigger.get("repo") or "", int(pr.get("number") or 0))
        if not info:
            result.update(status="skipped", reason="pr_lookup_failed")
            _write_result(args.out, result)
            return 0
        pr.update(
            head_sha=str(info.get("headRefOid") or ""),
            base=str(info.get("baseRefName") or ""),
            draft=bool(info.get("isDraft")),
            state=str(info.get("state") or ""),
            title=str(info.get("title") or ""),
            url=str(info.get("url") or ""),
            verified=True,
        )
        trigger["pr"] = pr
        result["pr"] = pr.get("number")
        reason = _dispatch_eligibility(trigger, pr)
        if reason:
            result.update(status="skipped", reason=reason)
            _write_result(args.out, result)
            return 0
    root = Path(args.repo_root).resolve() if args.repo_root else repo_root()
    cli_path = root / ENGINE_CLI
    if not cli_path.is_file():
        result.update(status="deferred", reason="engine_cli_missing", trigger_saved=True)
        _write_result(args.out, result)
        return 3
    state = args.state or os.environ.get("PR_REVIEW_LOOP_STATE") or (trigger.get("tick") or {}).get("state") or DEFAULT_STATE
    if args.state_env_only:
        state = os.environ.get("PR_REVIEW_LOOP_STATE") or DEFAULT_STATE
    config_path = os.environ.get("PR_REVIEW_LOOP_CONFIG") or ((trigger.get("tick") or {}).get("config") or "")
    ok, why = _reviewer_clis_available(config_path)
    if not ok:
        result.update(status="deferred", reason=why, trigger_saved=True)
        _write_result(args.out, result)
        return 3
    # The config on the executing host wins over the priority list snapshot taken
    # at emit time (emit may run on a hosted runner where the config path is unreadable).
    trigger_prs = _prs_from((trigger.get("tick") or {}).get("prs") or trigger.get("prs"))
    event_pr = int((trigger.get("pr") or {}).get("number") or 0)
    prs = list(trigger_prs)
    cfg, warning = load_config(config_path)
    if warning:
        result["config_warning"] = warning
    elif cfg.get("priority_prs") is not None:
        prs = sorted(set(_prs_from(cfg.get("priority_prs"))) | ({event_pr} if event_pr else set()))
    argv = tick_argv(trigger.get("repo") or "", state, prs, config_path)
    argv[1] = str(cli_path)
    proc = subprocess.run(argv, cwd=str(root), capture_output=True, text=True, encoding="utf-8", errors="replace")
    tick_json = None
    try:
        tick_json = json.loads(proc.stdout)
    except ValueError:
        tick_json = None
    result.update(ran=True, status="ran", exit_code=proc.returncode, argv=argv,
                  tick=tick_json, stderr=(proc.stderr or "")[-500:])
    _write_result(args.out, result)
    return proc.returncode if proc.returncode in (0, 2) else 1


def _write_result(out: str | None, result: dict) -> None:
    text = json.dumps(result, indent=2, sort_keys=True) + "\n"
    if out:
        Path(out).write_text(text, encoding="utf-8", newline="\n")
    print(text, end="")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="PR review loop workflow trigger")
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("emit", help="build a trigger record from the GitHub event")
    e.add_argument("--event", default="", help="event payload path (default: GITHUB_EVENT_PATH)")
    e.add_argument("--repo", required=True, help="owner/name")
    e.add_argument("--out", default="", help="write trigger JSON here")
    e.add_argument("--config", default="", help="optional loop engine config JSON")
    e.add_argument("--priority", default="", help="comma list overriding priority_prs")
    r = sub.add_parser("run", help="advance the loop engine for the trigger record")
    r.add_argument("--trigger", required=True, help="trigger record JSON")
    r.add_argument("--out", default="", help="write result JSON here")
    r.add_argument("--repo-root", default="", help="repo root (default: this checkout)")
    r.add_argument("--state", default="", help="override state file path")
    r.add_argument("--state-env-only", action="store_true", help="use only PR_REVIEW_LOOP_STATE / default")
    args = ap.parse_args(argv)
    try:
        if args.cmd == "emit":
            return cmd_emit(args)
        return cmd_run(args)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}))
        return 1


if __name__ == "__main__":
    sys.exit(main())
