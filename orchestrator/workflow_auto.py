"""Workflow automation (PR #20 piece 4): auto review, safe auto merge, blocked relaunch (Python, like the orchestrator; adapters injected for tests)."""
import re, time

PRIORITY_PRS = frozenset({6, 12, 13, 15, 17, 18, 20})
RELAUNCH_LIMIT, RELAUNCH_COOLDOWN_S, MERGE_RETRY_COOLDOWN_S = 2, 300, 900
PLACEHOLDER = ("<", "tbd", "todo", "n/a", "yyyy-mm-dd")
STICKY_RE = re.compile(r"(?i)exhausted|dropped|cancel|soul\.md|merge conflict|review (still failing|could not run|said no)")
TRANSIENT_RE = re.compile(r"(?i)timed? ?out|worker (failed|lost|unreachable)|no result|failed|error|killed|empty result|unreachable")
FIELDS = (("reviewer", "reviewer"), ("model", "model"), ("date", r"(?:date|time|date/time)\s*\(pt\)"),
          ("verdict", "verdict"), ("signed_off", r"signed[- ]off(?:-by)?"), ("commit", "commit reviewed"))

def _filled(v):
    s = str(v or "").strip()
    return bool(s) and not any(p in s.lower() for p in PLACEHOLDER) and "YYYY-MM-DD" not in s.upper()

def parse_signature(text):
    out = {}
    for line in str(text or "").splitlines():
        for k, rx in FIELDS:
            m = re.match(rf"(?i)^{rx}\s*:\s*(.+)$", line.replace("**", "").strip())
            if m and _filled(m.group(1)): out[k] = m.group(1).strip()
    return out

def review_passed(sig, head_sha):
    if not isinstance(sig, dict) or not head_sha: return False
    return (all(_filled(sig.get(k)) for k, _ in FIELDS) and str(sig["verdict"]).strip().upper() == "PASS"
            and str(sig["commit"]).strip().lower() == str(head_sha).lower())

def auto_review(prs, state, trigger, log=lambda m: None):
    reviews, queued = state.setdefault("reviews", {}), []
    for pr in prs:
        num, sha, rec = pr.get("number"), pr.get("headRefOid") or "", reviews.get(str(pr.get("number"))) or {}
        if pr.get("state") != "OPEN" or pr.get("isDraft") or not sha: continue
        if rec.get("sha") == sha and rec.get("status") in ("running", "done", "pass", "fix"): continue
        try:
            trigger(num, sha)
            reviews[str(num)] = {"sha": sha, "status": "running"}
            queued.append(num); log(f"REVIEW START #{num}@{sha[:8]}")
        except Exception as e:
            reviews[str(num)] = {"sha": sha, "status": "error"}; log(f"REVIEW FAIL #{num}: {type(e).__name__}")
    return queued

def merge_block_reason(pr, rec, sig, checks=None, now=None):
    now = time.time() if now is None else now; rec = rec or {}
    if pr.get("number") not in PRIORITY_PRS: return "not in priority set"
    if pr.get("state") != "OPEN" or pr.get("isDraft") or pr.get("merged"): return "not open and ready"
    if not review_passed(sig or {}, pr.get("headRefOid")): return "no passing review at head"
    if checks is not None and (not checks or any(c.get("conclusion") != "SUCCESS" for c in checks)):
        return "checks not green"
    if rec.get("sha") == pr.get("headRefOid") and rec.get("status") == "error" and now - float(rec.get("at", 0)) < MERGE_RETRY_COOLDOWN_S:
        return "merge error cooldown"
    return None

def auto_merge(prs, sigs, state, gh, checks_for=None, now=None, log=lambda m: None):
    now = time.time() if now is None else now
    merges, merged = state.setdefault("merges", {}), []
    for pr in prs:
        num, sha = pr.get("number"), pr.get("headRefOid") or ""
        rec = merges.setdefault(str(num), {})
        why = merge_block_reason(pr, rec, (sigs or {}).get(str(num)), checks_for(num, sha) if checks_for else None, now)
        if why: log(f"MERGE WAIT #{num}: {why}"); continue
        try:
            gh.merge(num, sha)
            back = gh.get_pr(num) or {}
            if back.get("state") != "MERGED" and not back.get("merged"): raise RuntimeError("not merged on read back")
            rec.update(sha=sha, status="merged", at=now); merged.append(num); log(f"MERGED #{num}@{sha[:8]}")
        except Exception as e:
            rec.update(sha=sha, status="error", at=now); log(f"MERGE FAIL #{num}: {type(e).__name__}")
    return merged

def blocker_kind(note):
    s = str(note or "")
    if STICKY_RE.search(s): return "sticky"
    return "transient" if TRANSIENT_RE.search(s) else "unknown"

def relaunch_block_reason(plan, rec, now=None):
    now = time.time() if now is None else now; rec = rec or {}
    if plan.get("state") != "blocked": return "not blocked"
    if (plan.get("reviewer") or {}).get("status") == "exhausted" or "review" in str(plan.get("hold") or "").lower():
        return "review exhausted"
    if blocker_kind(plan.get("note") or plan.get("blocked_reason")) != "transient": return "blocker not transient"
    if int(rec.get("count", 0)) >= RELAUNCH_LIMIT: return "relaunch limit reached"
    if rec.get("at") and now - float(rec["at"]) < RELAUNCH_COOLDOWN_S: return "relaunch cooldown"
    return None

def relaunch_blocked(plans, state, launch, get_plan, now=None, log=lambda m: None):
    now = time.time() if now is None else now
    rel, done = state.setdefault("relaunches", {}), []
    for plan in plans:
        wid = plan.get("work_id") or plan.get("id")
        if not wid: continue
        rec = rel.setdefault(str(wid), {})
        why = relaunch_block_reason(plan, rec, now)
        if why: log(f"RELAUNCH WAIT {wid}: {why}"); continue
        try:
            launch(wid, plan)
            if (get_plan(wid) or {}).get("state") != "running": raise RuntimeError("still blocked on read back")
            rec.update(count=int(rec.get("count", 0)) + 1, at=now); done.append(wid); log(f"RELAUNCH {wid} #{rec['count']}")
        except Exception as e:
            rec.update(at=now, last_error=type(e).__name__); log(f"RELAUNCH FAIL {wid}: {type(e).__name__}")
    return done

def run_tick(prs, plans, sigs, state, ops, checks_for=None, now=None, log=lambda m: None):
    return {"reviewed": auto_review(prs, state, ops.review, log),
            "merged": auto_merge(prs, sigs, state, ops, checks_for, now, log),
            "relaunched": relaunch_blocked(plans, state, ops.relaunch, ops.get_plan, now, log)}