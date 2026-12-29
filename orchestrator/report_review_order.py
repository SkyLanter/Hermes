#!/usr/bin/env python3
"""Report review order gate: predone report, then DeepSeek 1214, then Sonnet 5.6.

On one head SHA the only accepted sequence is:

  1. report predone   a non-empty report is recorded with its content hash
  2. deepseek-1214    model deepseek-v4.1-flash-1214 reviews that SHA
  3. sonnet-5.6       model claude-sonnet-5-6 reviews the same SHA

Anything else raises OrderError and changes nothing. A FAIL verdict starts a new
round: the report must be predone again, then DeepSeek, then Sonnet. A new head
SHA clears the report and every review.

State file (JSON) schema: hermes-report-review-order/1. See
docs/REPORT-REVIEW-ORDER.md for the CLI and the state layout.

Stdlib only: no imports from other orchestrator modules. The gate is enforced inside the
PR review loop engine (orchestrator/pr_review_loop.py) before each review dispatch and
before any merge; this module stays a pure, injectable state machine.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import re
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCHEMA = "hermes-report-review-order/1"
PT = timezone(timedelta(hours=-8))  # fixed UTC-8 offset, no tz database needed
SHA_RE = re.compile(r"[0-9a-f]{40}")
HASH_RE = re.compile(r"[0-9a-f]{64}")

DEEPSEEK = "deepseek-1214"
SONNET = "sonnet-5.6"
REVIEW_ORDER = (DEEPSEEK, SONNET)
MODELS = {DEEPSEEK: "deepseek-v4.1-flash-1214", SONNET: "claude-sonnet-5-6"}
ALIASES = {
    "deepseek": DEEPSEEK,
    "deepseek-1214": DEEPSEEK,
    "deepseek-v4.1-flash-1214": DEEPSEEK,
    "sonnet": SONNET,
    "sonnet-5.6": SONNET,
    "sonnet-5-6": SONNET,
    "claude-sonnet-5-6": SONNET,
}

AWAIT_REPORT = "await_report"
AWAIT_DEEPSEEK = "await_deepseek"
AWAIT_SONNET = "await_sonnet"
DONE = "done"


class OrderError(ValueError):
    """A call broke the report, DeepSeek, Sonnet order, or the state is invalid."""


def now_pt() -> str:
    return datetime.now(PT).isoformat(timespec="seconds")


def _sha(value) -> str:
    """Return the lowercase form of a full 40 hex character SHA, or raise."""
    text = value.strip().lower() if isinstance(value, str) else ""
    if not SHA_RE.fullmatch(text):
        raise OrderError(f"head SHA must be 40 hex characters, got {value!r}")
    return text


def reviewer_key(reviewer) -> str:
    """Map a reviewer alias to its canonical name. Only exact aliases count."""
    key = ALIASES.get(reviewer.strip().lower()) if isinstance(reviewer, str) else None
    if key is None:
        raise OrderError(f"unknown reviewer {reviewer!r}; expected {DEEPSEEK} or {SONNET}")
    return key


def _empty_report() -> dict:
    return {"predone": False, "sha": None, "path": None, "sha256": None, "at": None, "round": None}


def new_state(head_sha: str) -> dict:
    return {
        "schema": SCHEMA,
        "head_sha": _sha(head_sha),
        "stage": AWAIT_REPORT,
        "round": 1,
        "report": _empty_report(),
        "reviews": [],
        "history": [],
        "updated_at": now_pt(),
    }


def validate_state(state) -> dict:
    """Return the state if it is one this gate could have produced, else raise.

    The stored stage must agree with the report and the current round's reviews,
    so an edited or damaged state file cannot skip a step.
    """
    if not isinstance(state, dict) or state.get("schema") != SCHEMA:
        raise OrderError(f"state must be a JSON object with schema {SCHEMA!r}")
    head = state.get("head_sha")
    if _sha(head) != head:
        raise OrderError("state head_sha must be lowercase with no padding")
    round_no = state.get("round")
    report = state.get("report")
    reviews = state.get("reviews")
    if not (
        type(round_no) is int
        and round_no >= 1
        and isinstance(report, dict)
        and isinstance(reviews, list)
        and all(isinstance(r, dict) for r in reviews)
        and isinstance(state.get("history"), list)
    ):
        raise OrderError("state is missing or has malformed round, report, reviews or history")

    predone = report.get("predone") is True
    digest = report.get("sha256")
    if predone and not (
        report.get("sha") == head
        and report.get("round") == round_no
        and isinstance(digest, str)
        and HASH_RE.fullmatch(digest)
    ):
        raise OrderError("predone report does not match the head SHA, round or hash format")

    current = [r for r in reviews if r.get("round") == round_no]
    if current and not predone:
        raise OrderError("state has reviews without a predone report")
    if len(current) > len(REVIEW_ORDER):
        raise OrderError("state has too many reviews in this round")
    for name, review in zip(REVIEW_ORDER, current):
        expected = {
            "reviewer": name,
            "model": MODELS[name],
            "sha": head,
            "report_sha256": digest,
            "verdict": "PASS",
        }
        wrong = [field for field, value in expected.items() if review.get(field) != value]
        if wrong:
            raise OrderError(f"state review for {name} has wrong {', '.join(wrong)}")

    stage = (AWAIT_DEEPSEEK, AWAIT_SONNET, DONE)[len(current)] if predone else AWAIT_REPORT
    if state.get("stage") != stage:
        raise OrderError(f"state stage {state.get('stage')!r} disagrees with its records ({stage})")
    return state


def submit_report(state: dict, report_text: str, *, sha: str | None = None,
                  path: str | None = None) -> dict:
    """Record the report as predone for the head SHA. Returns a new state."""
    st = copy.deepcopy(validate_state(state))
    head = st["head_sha"]
    if sha is not None and _sha(sha) != head:
        raise OrderError(f"report rejected: SHA {sha} is not head SHA {head}")
    if not isinstance(report_text, str) or not report_text.strip():
        raise OrderError("report rejected: report is empty")
    if st["stage"] != AWAIT_REPORT:
        raise OrderError(
            f"report rejected: already predone (stage {st['stage']}); "
            "it can be redone only after a FAIL or a new head SHA"
        )
    at = now_pt()
    digest = hashlib.sha256(report_text.encode("utf-8")).hexdigest()
    st["report"] = {"predone": True, "sha": head, "path": path, "sha256": digest,
                    "at": at, "round": st["round"]}
    st["stage"] = AWAIT_DEEPSEEK
    st["history"].append({"event": "report_predone", "round": st["round"],
                          "sha": head, "sha256": digest, "at": at})
    st["updated_at"] = at
    return st


def record_review(state: dict, review: dict) -> dict:
    """Record one verdict in strict order. Returns a new state.

    Required keys: reviewer, verdict (PASS or FAIL), sha, model (must be the
    reviewer's pinned model), and either report_sha256 (the sha256 of the predone
    report the reviewer read) or round (the round the verdict answers). A verdict
    with neither, or with a report_sha256 or round that does not match the current
    predone report, is stale and rejected. Optional: findings, valid (anything but
    True rejects). A round key, when given next to report_sha256, must also match.
    """
    st = copy.deepcopy(validate_state(state))
    if not isinstance(review, dict):
        raise OrderError("review rejected: review must be an object")
    key = reviewer_key(review.get("reviewer"))
    head = st["head_sha"]

    if review.get("sha") is None:
        raise OrderError("review rejected: missing reviewed SHA")
    if _sha(review["sha"]) != head:
        raise OrderError(f"review rejected: {key} reviewed {review['sha']}, not head SHA {head}")

    raw_verdict = review.get("verdict")
    verdict = raw_verdict.strip().upper() if isinstance(raw_verdict, str) else ""
    if verdict not in ("PASS", "FAIL"):
        raise OrderError(f"review rejected: verdict must be PASS or FAIL, got {raw_verdict!r}")
    if review.get("valid", True) is not True:
        raise OrderError(f"review rejected: {key} verdict is marked invalid")

    model = review.get("model")
    if not isinstance(model, str) or not model.strip():
        raise OrderError(f"review rejected: missing model for {key}; expected {MODELS[key]}")
    if model.strip().lower() != MODELS[key]:
        raise OrderError(
            f"review rejected: model {model!r} does not match {key}; expected {MODELS[key]}"
        )

    if st["stage"] == AWAIT_REPORT:
        raise OrderError(f"review rejected: report is not predone for {head}")
    round_no = st["round"]
    digest = st["report"]["sha256"]
    raw_digest = review.get("report_sha256")
    has_digest = raw_digest is not None and not (isinstance(raw_digest, str) and not raw_digest.strip())
    has_round = review.get("round") is not None
    if not has_digest and not has_round:
        raise OrderError(
            "review rejected: missing report sha256 or round; a verdict must name "
            "the predone report it reviewed"
        )
    if has_digest:
        given = raw_digest
        given = given.strip().lower() if isinstance(given, str) else ""
        if not HASH_RE.fullmatch(given):
            raise OrderError(
                f"review rejected: report sha256 must be 64 hex characters, got {review.get('report_sha256')!r}"
            )
        if given != digest:
            raise OrderError(
                f"review rejected: stale verdict for report {given}, current report is {digest}"
            )
    if has_round:
        given_round = review.get("round")
        if type(given_round) is not int or given_round != round_no:
            raise OrderError(
                f"review rejected: stale verdict for round {given_round!r}, current round is {round_no}"
            )
    if any(r.get("round") == round_no and r.get("reviewer") == key for r in st["reviews"]):
        raise OrderError(f"review rejected: {key} already answered in round {round_no}")
    if st["stage"] == AWAIT_DEEPSEEK and key != DEEPSEEK:
        raise OrderError(f"review rejected out of order: {DEEPSEEK} must pass before {key}")

    at = now_pt()
    entry = {
        "reviewer": key,
        "model": MODELS[key],
        "sha": head,
        "report_sha256": st["report"]["sha256"],
        "verdict": verdict,
        "findings": str(review.get("findings") or ""),
        "round": round_no,
        "seq": len(st["reviews"]) + 1,
        "at": at,
    }
    st["reviews"].append(entry)
    st["history"].append({"event": "review", **entry})
    if verdict == "FAIL":
        st["round"] = round_no + 1
        st["report"] = _empty_report()
        st["stage"] = AWAIT_REPORT
        st["history"].append({"event": "fix_round", "reviewer": key, "round": st["round"],
                              "sha": head, "at": at})
    else:
        st["stage"] = AWAIT_SONNET if key == DEEPSEEK else DONE
    st["updated_at"] = at
    return st


def reset_for_sha(state: dict, new_sha: str) -> dict:
    """Return the state for a head SHA; a changed SHA clears report and reviews."""
    st = copy.deepcopy(validate_state(state))
    sha = _sha(new_sha)
    if sha == st["head_sha"]:
        return st
    out = new_state(sha)
    out["round"] = st["round"] + 1
    out["history"] = st["history"] + [{"event": "head_sha_changed", "from": st["head_sha"],
                                       "to": sha, "at": out["updated_at"]}]
    return out


def check_merge_ready(state: dict, head_sha: str | None = None) -> tuple[bool, list[str]]:
    """Return (ready, reasons). Pass head_sha to compare with the live branch head."""
    try:
        validate_state(state)
        if head_sha is not None and _sha(head_sha) != state["head_sha"]:
            return False, [f"state is for {state['head_sha']}, not current head {head_sha}"]
    except OrderError as exc:
        return False, [str(exc)]
    if state["stage"] != DONE:
        return False, [f"order not complete (stage {state['stage']})"]
    return True, []


def load_state(path) -> dict:
    return validate_state(json.loads(Path(path).read_text(encoding="utf-8")))


def save_state(path, state: dict) -> None:
    """Write the state atomically: temp file in the same folder, then replace."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="rro-", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(state, handle, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, target)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Enforce predone report, then DeepSeek 1214, then Sonnet 5.6."
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    commands = {name: sub.add_parser(name) for name in ("new", "report", "review", "status", "check")}
    for command in commands.values():
        command.add_argument("--state", required=True)
    commands["new"].add_argument("--sha", required=True)
    commands["report"].add_argument("--file", required=True)
    commands["report"].add_argument("--sha")
    commands["review"].add_argument("--reviewer", required=True)
    commands["review"].add_argument("--verdict", required=True)
    commands["review"].add_argument("--sha", required=True)
    commands["review"].add_argument("--findings", default="")
    commands["review"].add_argument("--model", required=True,
                                    help="exact reviewer model; must match the pinned model")
    commands["review"].add_argument("--report-sha256", dest="report_sha256",
                                    help="sha256 of the predone report the verdict reviewed")
    commands["review"].add_argument("--round", type=int, help="round the verdict answers")
    commands["status"].add_argument("--sha", help="current branch head")
    commands["check"].add_argument("--sha", required=True, help="current branch head")
    return parser


def _run(args) -> int:
    if args.cmd == "new":
        if os.path.exists(args.state):
            old = load_state(args.state)
            st = reset_for_sha(old, args.sha)
            changed = st != old
        else:
            st, changed = new_state(args.sha), True
        if changed:
            save_state(args.state, st)
    else:
        st = load_state(args.state)

    if args.cmd == "report":
        # Decode the raw bytes so line endings are hashed as written; drop a BOM.
        text = Path(args.file).read_bytes().decode("utf-8-sig")
        st = submit_report(st, text, sha=args.sha, path=args.file)
        save_state(args.state, st)
    elif args.cmd == "review":
        review = {"reviewer": args.reviewer, "verdict": args.verdict, "sha": args.sha,
                  "findings": args.findings, "model": args.model}
        if args.report_sha256 is not None:
            review["report_sha256"] = args.report_sha256
        if args.round is not None:
            review["round"] = args.round
        st = record_review(st, review)
        save_state(args.state, st)

    out = {"ok": True, "stage": st["stage"], "round": st["round"], "head_sha": st["head_sha"]}
    if args.cmd == "report":
        out["sha256"] = st["report"]["sha256"]
    if args.cmd in ("status", "check"):
        ready, reasons = check_merge_ready(st, args.sha)
        out.update(merge_ready=ready, reasons=reasons,
                   report_predone=st["report"].get("predone") is True,
                   reviews=[[r.get("reviewer"), r.get("verdict")] for r in st["reviews"]])
    print(json.dumps(out, indent=2))
    return 1 if args.cmd == "check" and not out["merge_ready"] else 0


def main(argv=None) -> int:
    args = _parser().parse_args(argv)
    try:
        return _run(args)
    except (OSError, ValueError) as exc:  # OrderError is a ValueError
        print(json.dumps({"ok": False, "error": str(exc)}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
