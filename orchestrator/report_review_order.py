#!/usr/bin/env python3
"""Report review order gate: predone report, then DeepSeek 1214, then Sonnet 5.6.

Every report goes through this fixed order on one head SHA:

  1. report predone   the report artifact is written and recorded for the head SHA
  2. deepseek review  DeepSeek V4.1 Flash 1214 (deepseek-1214) reviews that SHA
  3. sonnet review    Sonnet 5.6 (sonnet-5.6, claude-sonnet-5-6) reviews the same SHA

A review that arrives before the report is predone, before the earlier reviewer
passed, for another SHA, or from a reviewer that already answered is REJECTED
with OrderError and the state is left untouched. A FAIL verdict sends the item
back to the report predone step (next round): the report must be predone again
before DeepSeek runs on it again, and Sonnet cannot start until DeepSeek passes
the new report on the same head SHA.

State file schema (JSON): hermes-report-review-order/1

CLI:
  python orchestrator/report_review_order.py new    --state S --sha <40hex>
  python orchestrator/report_review_order.py report --state S --file report.md [--sha <40hex>]
  python orchestrator/report_review_order.py review --state S --reviewer deepseek|sonnet \
         --verdict PASS|FAIL --sha <40hex> [--findings TEXT] [--model NAME]
  python orchestrator/report_review_order.py status --state S
  python orchestrator/report_review_order.py check  --state S

Python on purpose (not Rust): this is a stdlib state and ordering check that sits
beside the existing Python orchestrator (reviewers.py, reviewer_gate.py) and its
unittest suite; there is no service or performance need, and the sibling review
modules import nothing outside the Python standard library.

Standalone on purpose: no imports from reviewers.py, reviewer_slot.py,
review_runner.py or pr_review_loop.py so those pieces stay untouched.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCHEMA = "hermes-report-review-order/1"
PT = timezone(timedelta(hours=-8))
SHA_RE = re.compile(r"^[0-9a-fA-F]{40}$")

STAGE_AWAIT_REPORT = "await_report"
STAGE_AWAIT_DEEPSEEK = "await_deepseek"
STAGE_AWAIT_SONNET = "await_sonnet"
STAGE_DONE = "done"

REPORTED_ORDER = ("deepseek-1214", "sonnet-5.6")

REVIEWERS = {
    "deepseek-1214": {
        "name": "deepseek-1214",
        "model": "deepseek-v4.1-flash-1214",
        "aliases": ("deepseek", "deepseek-1214", "deepseek-v4.1-flash-1214"),
    },
    "sonnet-5.6": {
        "name": "sonnet-5.6",
        "model": "claude-sonnet-5-6",
        "aliases": ("sonnet", "sonnet-5.6", "sonnet-5-6", "claude-sonnet-5-6"),
    },
}
ALIAS_TO_NAME = {
    a.lower(): key for key, spec in REVIEWERS.items() for a in spec["aliases"]
}
DEEPSEEK_NAME, SONNET_NAME = REPORTED_ORDER


class OrderError(ValueError):
    """A report or review broke the predone then DeepSeek then Sonnet order."""


def now_pt() -> str:
    return datetime.now(PT).isoformat(timespec="seconds")


def _check_sha(sha) -> str:
    s = str(sha or "").strip()
    if not SHA_RE.match(s):
        raise OrderError(f"head SHA must be 40 hex characters, got {sha!r}")
    return s.lower()


def reviewer_key(reviewer) -> str:
    """Map a reviewer name, alias or model id to its canonical reviewer key."""
    raw = str(reviewer or "").strip()
    if not raw:
        raise OrderError("reviewer name is required")
    key = ALIAS_TO_NAME.get(raw.lower())
    if key:
        return key
    low = raw.lower()
    if "deepseek" in low:
        return DEEPSEEK_NAME
    if "sonnet" in low:
        return SONNET_NAME
    raise OrderError(f"unknown reviewer {reviewer!r}; expected deepseek-1214 or sonnet-5.6")


def new_state(head_sha: str) -> dict:
    sha = _check_sha(head_sha)
    return {
        "schema": SCHEMA,
        "head_sha": sha,
        "stage": STAGE_AWAIT_REPORT,
        "round": 1,
        "report": {
            "predone": False,
            "sha": None,
            "path": None,
            "sha256": None,
            "at": None,
            "round": 0,
        },
        "reviews": [],
        "history": [],
        "updated_at": now_pt(),
    }


def _copy(state: dict) -> dict:
    return json.loads(json.dumps(state))


def validate_state(state) -> dict:
    if not isinstance(state, dict):
        raise OrderError("state must be a JSON object")
    if state.get("schema") != SCHEMA:
        raise OrderError(f"state schema must be {SCHEMA!r}, got {state.get('schema')!r}")
    _check_sha(state.get("head_sha"))
    if state.get("stage") not in (
        STAGE_AWAIT_REPORT, STAGE_AWAIT_DEEPSEEK, STAGE_AWAIT_SONNET, STAGE_DONE
    ):
        raise OrderError(f"unknown stage {state.get('stage')!r}")
    if not isinstance(state.get("reviews"), list):
        raise OrderError("state reviews must be a list")
    if not isinstance(state.get("report"), dict):
        raise OrderError("state report must be an object")
    return state


def _report_sha_ok(state: dict, sha: str | None) -> str:
    head = _check_sha(state["head_sha"])
    if sha is None:
        return head
    given = _check_sha(sha)
    if given != head:
        raise OrderError(
            f"report SHA {given} does not match head SHA {head}; same-SHA rule violated"
        )
    return head


def submit_report(state: dict, report_text: str, *, sha: str | None = None,
                  path: str | None = None, now: str | None = None) -> dict:
    """Record the report as predone for the head SHA. Returns a new state.

    The report must be non-empty text. It can be predone (or re-predone) only
    while the state is waiting for a report, and never after a review of the
    current round has started.
    """
    st = validate_state(_copy(state))
    text = str(report_text or "")
    if not text.strip():
        raise OrderError("report is empty; predone report required before any review")
    head = _report_sha_ok(st, sha)
    if st["stage"] != STAGE_AWAIT_REPORT:
        raise OrderError(
            f"report rejected: review already started on {head} (stage {st['stage']}); "
            "the report can only be predone or redone after a FAIL verdict"
        )
    if any(r.get("round") == st["round"] for r in st["reviews"]):
        raise OrderError(
            "report rejected: a review already ran in this round; wait for a FAIL reset"
        )
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    st["report"] = {
        "predone": True,
        "sha": head,
        "path": path,
        "sha256": digest,
        "at": now or now_pt(),
        "round": st["round"],
    }
    st["stage"] = STAGE_AWAIT_DEEPSEEK
    st["history"].append({"event": "report_predone", "round": st["round"],
                           "sha": head, "sha256": digest, "at": st["report"]["at"]})
    st["updated_at"] = now or now_pt()
    return st


def _field(review: dict, *names):
    for n in names:
        if n in review and review[n] is not None:
            return review[n]
    return None


def record_review(state: dict, review: dict, *, now: str | None = None) -> dict:
    """Record one review verdict in strict order. Returns a new state.

    Required review keys: reviewer (or model), verdict (PASS or FAIL), sha
    (or reviewed_sha). Optional: model, findings, valid.
    Out-of-order or off-SHA reviews raise OrderError and change nothing.
    """
    st = validate_state(_copy(state))
    if not isinstance(review, dict):
        raise OrderError("review must be an object")
    key = reviewer_key(_field(review, "reviewer", "name", "model"))
    sha = _field(review, "sha", "reviewed_sha", "commit_reviewed")
    if sha is None:
        raise OrderError("review rejected: missing reviewed SHA; same-SHA rule requires it")
    given_sha = _check_sha(sha)
    head = _check_sha(st["head_sha"])
    if given_sha != head:
        raise OrderError(
            f"review rejected: {key} reviewed {given_sha}, not head {head}; same-SHA rule violated"
        )
    verdict = str(_field(review, "verdict") or "").strip().upper()
    if verdict not in ("PASS", "FAIL"):
        raise OrderError(
            f"review rejected: verdict must be PASS or FAIL, got {review.get('verdict')!r}"
        )
    if review.get("valid") is False:
        raise OrderError(f"review rejected: {key} verdict is marked invalid")
    model = str(_field(review, "model") or "").strip().lower()
    if model:
        family = "deepseek" if key == DEEPSEEK_NAME else "sonnet"
        other = "sonnet" if family == "deepseek" else "deepseek"
        if family not in model or other in model:
            raise OrderError(
                f"review rejected: {key} reviewer cannot claim model {review.get('model')!r}; "
                f"expected a {family} model"
            )

    # 1. The report must be predone for this head SHA before any review counts.
    rep = st["report"]
    if not rep.get("predone") or rep.get("sha") != head:
        raise OrderError(
            f"review rejected: report is not predone for {head}; predone report must come first"
        )

    # 2. Reviews must arrive in the fixed order deepseek-1214 then sonnet-5.6,
    #    and a reviewer cannot answer twice for the same report round.
    expected = None
    if st["stage"] == STAGE_AWAIT_DEEPSEEK:
        expected = DEEPSEEK_NAME
    elif st["stage"] == STAGE_AWAIT_SONNET:
        expected = SONNET_NAME
    elif st["stage"] == STAGE_DONE:
        raise OrderError(f"review rejected: order already complete for {head}")
    else:
        raise OrderError(f"review rejected: state is {st['stage']}, no review accepted")

    round_answers = [r for r in st["reviews"]
                     if r.get("round") == st["round"] and r.get("sha") == head]
    if any(r.get("reviewer") == key for r in round_answers):
        raise OrderError(f"review rejected: {key} already answered in round {st['round']}")
    if key != expected:
        earlier = DEEPSEEK_NAME if key == SONNET_NAME else SONNET_NAME
        raise OrderError(
            f"review rejected out of order: {key} arrived while waiting for {expected}; "
            f"{earlier} must go first on {head}"
        )

    entry = {
        "reviewer": key,
        "model": _field(review, "model") or REVIEWERS[key]["model"],
        "sha": head,
        "verdict": verdict,
        "findings": str(_field(review, "findings") or ""),
        "round": st["round"],
        "seq": len(st["reviews"]) + 1,
        "at": now or now_pt(),
    }
    st["reviews"].append(entry)
    st["history"].append({"event": "review", **entry})
    st["updated_at"] = now or now_pt()

    if verdict == "PASS":
        st["stage"] = STAGE_AWAIT_SONNET if key == DEEPSEEK_NAME else STAGE_DONE
        if st["stage"] == STAGE_DONE:
            st["history"].append({"event": "order_complete", "round": st["round"],
                                  "sha": head, "at": st["updated_at"]})
    else:
        # FAIL sends it back to the report predone step for the next round.
        old_round = st["round"]
        st["round"] = old_round + 1
        st["report"] = {
            "predone": False,
            "sha": None,
            "path": rep.get("path"),
            "sha256": None,
            "at": None,
            "round": old_round,
        }
        st["stage"] = STAGE_AWAIT_REPORT
        st["history"].append({"event": "fix_round", "reviewer": key, "round": st["round"],
                              "sha": head, "at": st["updated_at"]})
    return st


def check_merge_ready(state: dict) -> tuple[bool, list[str]]:
    """True only when report predone, DeepSeek PASS and Sonnet PASS all name the head SHA."""
    reasons = []
    try:
        validate_state(state)
    except OrderError as exc:
        return False, [str(exc)]
    head = _check_sha(state["head_sha"])
    rep = state.get("report") or {}
    if not rep.get("predone"):
        reasons.append("report is not predone")
    elif rep.get("sha") != head:
        reasons.append(f"predone report SHA {rep.get('sha')} is not head SHA {head}")
    if state.get("stage") != STAGE_DONE:
        reasons.append(f"order not complete (stage {state.get('stage')})")
    passed = {r.get("reviewer"): r for r in state.get("reviews", []) if r.get("verdict") == "PASS"}
    for name in REPORTED_ORDER:
        r = passed.get(name)
        if not r:
            reasons.append(f"{name} PASS missing")
        elif r.get("sha") != head:
            reasons.append(f"{name} PASS SHA {r.get('sha')} is not head SHA {head}")
    # The passing reviews must appear in order and be in one report round.
    passes = [r for r in state.get("reviews", []) if r.get("verdict") == "PASS"]
    if [r.get("reviewer") for r in passes[-2:]] != list(REPORTED_ORDER):
        reasons.append("PASS reviews are not in order deepseek-1214 then sonnet-5.6")
    elif len(passes) >= 2 and passes[-1].get("round") != passes[-2].get("round"):
        reasons.append("DeepSeek and Sonnet PASS are from different report rounds")
    return (not reasons), reasons


def reset_for_sha(state: dict, new_sha: str, *, now: str | None = None) -> dict:
    """A new head SHA invalidates the predone report and every earlier review."""
    st = validate_state(state)
    sha = _check_sha(new_sha)
    out = new_state(sha)
    out["round"] = int(st.get("round") or 1) + 1
    out["history"] = list(st.get("history") or [])
    out["history"].append({"event": "head_sha_changed", "from": st["head_sha"],
                           "to": sha, "at": now or now_pt()})
    return out


def load_state(path) -> dict:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return validate_state(data)


def save_state(path, state: dict) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="rro-", dir=str(p.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=2)
            f.write("\n")
        os.replace(tmp, p)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Enforce predone report then DeepSeek then Sonnet review order.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("new")
    p.add_argument("--state", required=True)
    p.add_argument("--sha", required=True)

    p = sub.add_parser("report")
    p.add_argument("--state", required=True)
    p.add_argument("--file", required=True)
    p.add_argument("--sha", default=None)

    p = sub.add_parser("review")
    p.add_argument("--state", required=True)
    p.add_argument("--reviewer", required=True)
    p.add_argument("--verdict", required=True)
    p.add_argument("--sha", required=True)
    p.add_argument("--findings", default="")
    p.add_argument("--model", default=None)

    p = sub.add_parser("status")
    p.add_argument("--state", required=True)

    p = sub.add_parser("check")
    p.add_argument("--state", required=True)

    args = ap.parse_args(argv)
    try:
        if args.cmd == "new":
            st = new_state(args.sha)
            save_state(args.state, st)
            print(json.dumps({"ok": True, "stage": st["stage"], "head_sha": st["head_sha"]}))
            return 0
        st = load_state(args.state)
        if args.cmd == "report":
            text = Path(args.file).read_text(encoding="utf-8")
            st = submit_report(st, text, sha=args.sha, path=args.file)
            save_state(args.state, st)
            print(json.dumps({"ok": True, "stage": st["stage"], "sha256": st["report"]["sha256"]}))
            return 0
        if args.cmd == "review":
            st = record_review(st, {"reviewer": args.reviewer, "verdict": args.verdict,
                                     "sha": args.sha, "findings": args.findings,
                                     "model": args.model})
            save_state(args.state, st)
            print(json.dumps({"ok": True, "stage": st["stage"], "round": st["round"]}))
            return 0
        if args.cmd == "status":
            ready, reasons = check_merge_ready(st)
            print(json.dumps({"stage": st["stage"], "round": st["round"],
                              "head_sha": st["head_sha"], "report_predone": st["report"].get("predone"),
                              "reviews": [(r["reviewer"], r["verdict"]) for r in st["reviews"]],
                              "merge_ready": ready, "reasons": reasons}, indent=2))
            return 0
        if args.cmd == "check":
            ready, reasons = check_merge_ready(st)
            print(json.dumps({"merge_ready": ready, "reasons": reasons}, indent=2))
            return 0 if ready else 1
    except (OrderError, OSError, ValueError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}), file=sys.stderr)
        return 2
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
