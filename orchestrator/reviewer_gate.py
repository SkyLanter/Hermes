#!/usr/bin/env python3
"""Reviewer gate (reviewer-slot-spec.md sections 1-3 and 6). Never waits for a model; never passes by default."""
import json, math, re, time
from pathlib import Path

import reviewer_slot
import second_review_fallback

MAX_FIX_ROUNDS = 3
MAX_ERRORS = 2
RUN_TIMEOUT_S = 30 * 60
RUN_TIMEOUT_PER_REVIEWER_S = 1500
PASSED = ("pass", "skipped-off", "skipped-scope")
TUNING_RE = re.compile(r"(?i)\b(tuning|tune|config|rules?|playbook)\b")


def parse_verdict(text: str) -> str:
    """'pass', 'fix' or 'error'. Only an exact last line counts; anything else is never a PASS."""
    lines = [l.strip() for l in str(text or "").splitlines() if l.strip()]
    if not lines:
        return "error"
    if lines[-1] == "REVIEW: FIX":
        return "fix"
    if lines[-1] == "REVIEW: PASS" and "REVIEW: FIX" not in lines:
        return "pass"
    return "error"


def in_scope(plan: dict) -> bool:
    briefs = plan.get("briefs") or []
    small = (len(briefs) == 1 and briefs[0].get("kind") in ("research", "writing") and not plan.get("opened_prs"))
    words = " ".join(str(plan.get(k) or "") for k in ("goal", "context", "done_means"))
    return not (small and not TUNING_RE.search(words))


def config_path(root: Path) -> Path:
    return Path(root) / "orchestrator" / "reviewer.json"


def verdict_path(root: Path, plan: dict) -> Path:
    r = plan["reviewer"]
    return Path(root) / "orchestrator" / "reviews" / f"{plan['work_id']}-r{r['round']}-a{r['errors']}.json"


def _settings(root):
    p = config_path(root)
    if not p.exists():
        return None
    try:
        return reviewer_slot.load(p)
    except (OSError, ValueError):
        return None


def _exhaust(plan, why):
    plan["reviewer"]["status"] = "exhausted"
    plan["hold"] = why  # advance() keeps a held plan blocked on every later tick
    return "blocked"


def _signal(plan, kind, text, ident):
    notes = plan.setdefault("signals", [])
    if not any(n["id"] == ident for n in notes):
        notes.append({"kind": kind, "text": text, "id": ident})


def gate(root: Path, plan: dict, start, log, make_fix, now=None) -> str:
    """Called once all pieces passed. Returns 'done', 'running' or 'blocked'.

    Precondition: call only when every brief in plan['briefs'] has passed, including the fix briefs
    added by make_fix. While reviewer status is 'fix' and those fix pieces are still running, do not
    call gate; calling early would start the next review round on the old results. advance() enforces
    this by calling gate only inside its all-passed branch.
    start(root, plan, settings, out_path) launches a detached review; make_fix(plan, notes, round) appends fix briefs.
    """
    now = time.time() if now is None else now
    r = plan.setdefault("reviewer", {"status": "pending", "round": 1, "fix_rounds": 0, "errors": 0})
    if r["status"] in PASSED:
        return "done"
    if r["status"] == "exhausted":
        return "blocked"
    if r["status"] == "fix":  # every fix piece passed, otherwise we would not be here
        r.update(status="pending", round=r["round"] + 1, errors=0)

    cfg = _settings(root)
    if r["status"] in ("pending", "waiting-limit"):
        if r["status"] == "waiting-limit" and now < r.get("reset_at", 0):
            return "running"  # always queue until the limit resets, before any config re-check
        if cfg is None:
            _signal(plan, "blocker", "review settings file is missing or unreadable, review is waiting", "revcfg")
            return "running"
        if not cfg["enabled"]:
            r["status"] = "skipped-off"
            return "done"
        if r["round"] == 1 and cfg.get("auto_review_scope", "code-pr-tuning") != "all" and not in_scope(plan):
            r["status"] = "skipped-scope"
            return "done"
        # Second-review fallback: when the Sonnet 5.6 second review is unavailable or failed
        # to start on an earlier attempt, run Sol 6.2 instead and record which reviewer ran.
        fb_why = second_review_fallback.second_review_unavailable(cfg) or r.get("second_review_failed")
        r.pop("second_review_fallback", None)
        if fb_why and second_review_fallback.is_second_reviewer(second_review_fallback.second_reviewer(cfg)):
            try:
                cfg = second_review_fallback.apply_fallback(cfg, fb_why, now)
                r["second_review_fallback"] = cfg.get("second_review_fallback")
            except (ValueError, TypeError) as e:
                _signal(plan, "blocker", "second-review fallback failed: " + str(e)[:120], "revfb:" + str(e)[:60])
                return "running"
        bad = [why for why in (reviewer_slot.unsupported(rv) for rv in reviewer_slot.reviewers_of(cfg)) if why]
        if bad:
            _signal(plan, "blocker", "reviewer cannot run: " + bad[0], "revunsup:" + bad[0])
            return "running"
        r.pop("signature", None)
        r.pop("verdicts", None)
        r["settings"], r["started_at"], r["status"] = dict(cfg), now, "running"
        try:
            start(root, plan, cfg, verdict_path(root, plan))
        except Exception as e:
            log(f"REVIEW start failed {plan['work_id']}: {type(e).__name__}")
            return _error(plan, r)
        return "running"

    # running
    try:
        v = json.loads(verdict_path(root, plan).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        try:
            count = len(reviewer_slot.reviewers_of(r.get("settings") or {}))
        except (KeyError, ValueError, TypeError):
            count = 1
        wait_s = max(RUN_TIMEOUT_S, RUN_TIMEOUT_PER_REVIEWER_S * count + 300)
        if now - r.get("started_at", now) > wait_s:
            return _error(plan, r)
        return "running"
    if not isinstance(v, dict):
        return _error(plan, r)
    if isinstance(v.get("verdicts"), dict):
        r["verdicts"] = {str(k): (x.get("verdict") if isinstance(x, dict) else None)
                         for k, x in v["verdicts"].items()}
        rv = second_review_fallback.second_reviewer(r["settings"])
        if second_review_fallback.is_second_reviewer(rv):
            fail_why = second_review_fallback.failed_to_start(v["verdicts"], rv["name"])
            if fail_why:
                r["second_review_failed"] = fail_why
                if v.get("status") != "limit":
                    # Give Sol a distinct verdict file even on the last allowed attempt.
                    r.update(status="pending", errors=r["errors"] + 1)
                    return "running"
    if v.get("status") == "limit":
        raw = v.get("reset_at")
        reset_at = float(raw) if (isinstance(raw, (int, float)) and not isinstance(raw, bool)
                                  and math.isfinite(raw) and raw > 0) else now + 5 * 3600
        r.update(status="waiting-limit", reset_at=reset_at, errors=r["errors"] + 1)
        _signal(plan, "plan_change", "review is waiting for the usage limit to reset", f"revlimit{r['round']}")
        return "running"
    verdict = parse_verdict(v.get("text")) if v.get("status") == "ok" else "error"
    if verdict == "pass":
        names = [rv["name"] for rv in reviewer_slot.reviewers_of(r["settings"])]
        vd = v.get("verdicts") if isinstance(v.get("verdicts"), dict) else {}
        got = {str(k): (x.get("verdict") if isinstance(x, dict) else None) for k, x in vd.items()}
        require_all = bool(r["settings"].get("require_all", True))
        ok = (all(val == "pass" for val in got.values()) if require_all
              else any(val == "pass" for val in got.values()))
        if set(got) != set(names) or not ok:
            verdict = "error"  # PASS text without the recorded verdicts backing it is never a pass
    if verdict == "pass":
        r["status"] = "pass"
        _sign(plan, r, now, log)
        return "done"
    if verdict == "fix":
        _sign(plan, r, now, log)
        if not r["settings"].get("loop_on_no", r["settings"].get("require_all", True)):
            return _exhaust(plan, "review said no and loop on no is off")
        if r["fix_rounds"] >= int(r["settings"].get("max_fix_rounds", MAX_FIX_ROUNDS)):
            return _exhaust(plan, f"review still failing after {r['fix_rounds']} fix rounds")
        r.update(status="fix", fix_rounds=r["fix_rounds"] + 1)
        make_fix(plan, str(v.get("text"))[:6000], r["fix_rounds"])
        return "running"
    if v.get("status") == "error" and v.get("why"):
        why = str(v["why"])[:300]
        _signal(plan, "blocker", "review failed: " + why, "reverr:" + why[:60])
    return _error(plan, r)


def _error(plan, r):
    r["errors"] += 1
    if r["errors"] > MAX_ERRORS:
        return _exhaust(plan, "review could not run")
    r["status"] = "pending"
    return "running"


def _sign(plan, r, now, log):
    """Record which reviewer actually ran (name, model, Pacific time) in the review signature."""
    rv = second_review_fallback.second_reviewer(r["settings"])
    if not rv:
        return
    verdict = r.get("verdicts", {}).get(rv["name"])
    if verdict not in ("pass", "fix"):
        return
    try:
        sha = plan.get("head_sha") or plan.get("commit_sha") or ""
        ledger = plan.get("review_ledger") or second_review_fallback._review_sig().LEDGER_PATH
        rec = second_review_fallback.record_signature(plan, r.get("settings") or {}, verdict, sha,
                                                      now=now, ledger_path=ledger)
        if rec:
            r["signature"] = rec
    except Exception as exc:
        log(f"REVIEW signature failed {plan['work_id']}: {type(exc).__name__}")
