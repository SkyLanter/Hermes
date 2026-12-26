#!/usr/bin/env python3
"""Reviewer gate (reviewer-slot-spec.md sections 1-3 and 6). Never waits for a model; never passes by default."""
import json, re, time
from pathlib import Path

import reviewer_slot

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
        if cfg is None:
            _signal(plan, "blocker", "review settings file is missing or unreadable, review is waiting", "revcfg")
            return "running"
        if not cfg["enabled"]:
            r["status"] = "skipped-off"
            return "done"
        if r["round"] == 1 and cfg.get("auto_review_scope", "code-pr-tuning") != "all" and not in_scope(plan):
            r["status"] = "skipped-scope"
            return "done"
        bad = [why for why in (reviewer_slot.unsupported(rv) for rv in reviewer_slot.reviewers_of(cfg)) if why]
        if bad:
            _signal(plan, "blocker", "reviewer cannot run: " + bad[0], "revunsup:" + bad[0])
            return "running"
        if r["status"] == "waiting-limit":
            same = (reviewer_slot.reviewers_of(cfg) == reviewer_slot.reviewers_of(r["settings"])
                    and cfg.get("require_all", True) == r["settings"].get("require_all", True)
                    and cfg.get("loop_on_no", cfg.get("require_all", True)) == r["settings"].get("loop_on_no", r["settings"].get("require_all", True)))
            if same and now < r.get("reset_at", 0):
                return "running"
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
    if v.get("status") == "limit":
        try:
            reset_at = float(v.get("reset_at") or now + 5 * 3600)
        except (TypeError, ValueError):
            reset_at = now + 5 * 3600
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
        return "done"
    if verdict == "fix":
        if not r["settings"].get("loop_on_no", r["settings"].get("require_all", True)):
            return _exhaust(plan, "review said no and loop on no is off")
        if r["fix_rounds"] >= int(r["settings"].get("max_fix_rounds", MAX_FIX_ROUNDS)):
            return _exhaust(plan, f"review still failing after {r['fix_rounds']} fix rounds")
        r.update(status="fix", fix_rounds=r["fix_rounds"] + 1)
        make_fix(plan, str(v.get("text"))[:6000], r["fix_rounds"])
        return "running"
    return _error(plan, r)


def _error(plan, r):
    r["errors"] += 1
    if r["errors"] > MAX_ERRORS:
        return _exhaust(plan, "review could not run")
    r["status"] = "pending"
    return "running"
