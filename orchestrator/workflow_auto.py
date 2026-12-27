"""Workflow automation for the orchestrator (PR #20).

Three safe, opt-in helpers:
- auto_review: start a review for open, non-draft priority-ready PRs.
- auto_merge: squash-merge only priority PRs with a matching review signature and green checks.
- relaunch_blocked: relaunch work plans blocked by transient worker failures only.

Every action is guarded and no helper raises out of a tick. State is plain JSON-able dicts.
"""
import re
import time

# Boss's priority merge set (#6, #12, #13, #15, #17, #18, #20). PR 20 is included on Boss's list.
PRIORITY_MERGE_SET = (6, 12, 13, 15, 17, 18, 20)
PRIORITY_PRS = frozenset(PRIORITY_MERGE_SET)
RELAUNCH_LIMIT = 2
RELAUNCH_COOLDOWN_S = 300
MERGE_RETRY_COOLDOWN_S = 900
REVIEW_RUNNING_TIMEOUT_S = 1800
REVIEW_RETRY_COOLDOWN_S = 300
REVIEW_MAX_ATTEMPTS = 3
MERGE_MAX_ATTEMPTS = 3
RESTRICTED_HOSTS = frozenset({"nuc1", "mainnuc", "main", "scar", "acer", "retard"})
IDENTITY_FIELDS = ("host", "name", "device", "target", "worker", "machine")


def host_key(host):
    return "".join(ch for ch in str(host or "").lower() if ch.isalnum())


def is_restricted_host(host):
    return host_key(host) in RESTRICTED_HOSTS


_ALLOWED_HOST = re.compile(r"^nuc[23](?:lan|local|home|worker)?$")


def host_allowed(host):  # allowlist: NUC 2 / NUC 3 workers only, optional known suffix
    return bool(_ALLOWED_HOST.match(host_key(host)))


def code_hosts_ok(obj):  # at least one identity field, every one of them permitted
    ids = [obj.get(k) for k in IDENTITY_FIELDS if obj.get(k) not in (None, "")]
    return bool(ids) and all(host_allowed(x) for x in ids)


def _num(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default

PLACEHOLDERS = ("<", "tbd", "todo", "n/a", "yyyy-mm-dd")
STICKY = re.compile(
    r"(?i)exhausted|dropped|cancel|soul\.md|merge conflict|"
    r"review (failed|error|still failing|could not run|said no|rejected)|"
    r"build (failed|error)|tests? (failed|error)|syntax error|compil(e|ation) (failed|error)")
TRANSIENT = re.compile(
    r"(?i)timed? ?out|worker (failed|lost|unreachable|disconnect\w*)|no result|killed|"
    r"empty result|unreachable|connection (reset|refused)|network error")
FIELDS = (
    ("reviewer", "reviewer"),
    ("model", "model"),
    ("date", r"(?:date|time|date/time)\s*\(pt\)"),
    ("verdict", "verdict"),
    ("signed_off", r"signed[- ]off(?:[- ]by)?"),
    ("commit", "commit reviewed"),
)


def _nw(n):
    return time.time() if n is None else n


def _ok(value):
    text = str(value or "").strip()
    if not text:
        return False
    low = text.lower()
    if low in ("tbd", "todo", "n/a", "na", "none", "yyyy-mm-dd"):
        return False
    if low.startswith("<") and low.endswith(">"):
        return False
    return not any(p in low for p in PLACEHOLDERS if p != "<")


def parse_signature(text):
    """Read the review signature fields from a PR body or comment. Missing/placeholder fields are dropped."""
    out = {}
    for line in str(text or "").splitlines():
        clean = line.replace("**", "").strip()
        for key, rx in FIELDS:
            m = re.match(rf"(?i)^{rx}\s*:\s*(.+)$", clean)
            if m and _ok(m.group(1)):
                out[key] = m.group(1).strip()
    return out


def verdict_at_head(sig, sha):
    """A completed verdict (PASS or FIX) for this head sha, or None."""
    if not isinstance(sig, dict) or not sha or not all(_ok(sig.get(k)) for k, _ in FIELDS):
        return None
    if str(sig.get("commit", "")).strip().lower() != str(sha).lower():
        return None
    v = str(sig.get("verdict", "")).strip().upper()
    return v if v in ("PASS", "FIX") else None


def review_passed(sig, sha):
    """True only when every signature field is filled, the verdict is PASS and it names this head sha."""
    if not isinstance(sig, dict) or not sha:
        return False
    if not all(_ok(sig.get(k)) for k, _ in FIELDS):
        return False
    if str(sig.get("verdict", "")).strip().upper() != "PASS":
        return False
    return str(sig.get("commit", "")).strip().lower() == str(sha).lower()


def auto_review(prs, st, go, now=None, sigs=None):
    """Start a review for each open, non-draft priority PR whose head changed since the last review.
    A signed head is skipped; "running" is saved before go() so sync completion is not overwritten."""
    now = _nw(now)
    reviews = st.setdefault("reviews", {})
    queued = []
    for pr in prs:
        if not isinstance(pr, dict):
            continue
        number = pr.get("number")
        sha = pr.get("headRefOid") or ""
        if number not in PRIORITY_PRS:
            continue
        if pr.get("state") != "OPEN" or pr.get("isDraft") or not sha:
            continue
        if verdict_at_head((sigs or {}).get(str(number)) or {}, sha):
            continue
        rec = reviews.get(str(number)) or {}
        if not isinstance(rec, dict):
            rec = {}
        same = rec.get("sha") == sha
        attempts = _int(rec.get("attempts"), 0) if same else 0
        if same:
            if rec.get("status") in ("done", "pass", "fix", "merged"):
                continue
            if attempts >= REVIEW_MAX_ATTEMPTS:
                continue
            if rec.get("status") == "running" and now - _num(rec.get("at"), now) < REVIEW_RUNNING_TIMEOUT_S:
                continue
            if rec.get("status") == "error" and now - _num(rec.get("at"), now) < REVIEW_RETRY_COOLDOWN_S:
                continue
        attempts += 1
        reviews[str(number)] = {"sha": sha, "status": "running", "at": now, "attempts": attempts}
        try:
            go(number, sha)
        except Exception:
            reviews[str(number)] = {"sha": sha, "status": "error", "at": now, "attempts": attempts}
            continue
        queued.append(number)  # go() may replace the record: keep its result
    return queued


def merge_block_reason(pr, rec, sig, checks=None, now=None):
    """Why this PR must not be auto-merged right now, or None when it is safe to merge."""
    now = _nw(now)
    rec = rec or {}
    if pr.get("number") not in PRIORITY_PRS:
        return "not priority"
    if pr.get("state") != "OPEN" or pr.get("isDraft") or pr.get("merged"):
        return "not ready"
    if pr.get("baseRefName") != "main":
        return "not main"
    files = pr.get("files")
    if not isinstance(files, list) or not files:
        return "no files"
    for f in files:
        if str((f.get("path") if isinstance(f, dict) else f) or "").replace("\\", "/").split("/")[-1].lower() == "soul.md":
            return "soul"
    if rec.get("status") == "merged" and rec.get("sha") and rec.get("sha") == pr.get("headRefOid"):
        return "already merged"
    if not review_passed(sig or {}, pr.get("headRefOid")):
        return "no review"
    # Boss's OK is required before anything goes live (README, docs/PR-FLOW.md section 7).
    # The approval names the exact head sha Boss approved, so new commits need a fresh OK.
    if pr.get("boss_ok") is not True or str(pr.get("boss_ok_sha") or "").lower() != str(pr.get("headRefOid") or "").lower():
        return "no boss ok"
    if checks is None or not checks or any(not isinstance(c, dict) or str(c.get("conclusion") or "").upper() != "SUCCESS" for c in checks):
        return "checks red"
    if rec.get("sha") == pr.get("headRefOid") and rec.get("status") == "error":
        if _int(rec.get("attempts"), 0) >= MERGE_MAX_ATTEMPTS:
            return "merge limit"
        if now - _num(rec.get("at"), 0) < MERGE_RETRY_COOLDOWN_S:
            return "merge cooldown"
    return None


def auto_merge(prs, sigs, st, gh, checks_for=None, now=None):
    """Squash-merge priority PRs that pass review, checks and cooldown, then confirm MERGED."""
    now = _nw(now)
    merges = st.setdefault("merges", {})
    merged = []
    for pr in prs:
        if not isinstance(pr, dict):
            continue
        number = pr.get("number")
        sha = pr.get("headRefOid") or ""
        rec = merges.setdefault(str(number), {})
        if not isinstance(rec, dict):
            rec = merges[str(number)] = {}
        checks = None
        if checks_for:
            try:
                checks = checks_for(number, sha)
            except Exception:
                checks = None  # a failed checks fetch blocks the merge, never raises
        if merge_block_reason(pr, rec, (sigs or {}).get(str(number)), checks, now):
            continue
        attempts = _int(rec.get("attempts"), 0) + 1 if rec.get("sha") == sha else 1
        rec.update(sha=sha, attempts=attempts)
        try:
            gh.merge(number, sha)
            after = gh.get_pr(number) or {}
            if after.get("state") != "MERGED" and not after.get("merged"):
                raise RuntimeError("merge not confirmed")
            rec.update(status="merged", at=now)
            merged.append(number)
        except Exception:
            rec.update(status="error", at=now)
    return merged


def relaunch_block_reason(plan, rec, now=None):
    """Why this blocked plan must not be relaunched, or None when it is safe to relaunch."""
    now = _nw(now)
    rec = rec or {}
    if plan.get("state") != "blocked":
        return "not blocked"
    reviewer = plan.get("reviewer")
    if (isinstance(reviewer, dict) and reviewer.get("status") == "exhausted") or "review" in str(plan.get("hold") or "").lower():
        return "review"
    if not code_hosts_ok(plan):
        return "host not permitted"
    note = str(plan.get("note") or plan.get("blocked_reason") or "")
    if STICKY.search(note) or not TRANSIENT.search(note):
        return "not transient"
    if _int(rec.get("count"), 0) >= RELAUNCH_LIMIT:
        return "limit"
    if rec.get("at") and now - _num(rec["at"], 0) < RELAUNCH_COOLDOWN_S:
        return "cooldown"
    return None


def relaunch_blocked(plans, st, launch, get_plan, now=None):
    """Relaunch blocked plans whose failure is transient, capped and rate limited."""
    now = _nw(now)
    relaunches = st.setdefault("relaunches", {})
    launched = []
    for plan in plans:
        if not isinstance(plan, dict):
            continue
        work_id = plan.get("work_id") or plan.get("id")
        if not work_id:
            continue
        rec = relaunches.setdefault(str(work_id), {})
        try:
            reason = relaunch_block_reason(plan, rec, now)
        except Exception:
            continue
        if reason:
            continue
        # Every attempt counts toward RELAUNCH_LIMIT, even one that fails or never starts.
        rec.update(count=_int(rec.get("count"), 0) + 1, at=now)
        try:
            launch(work_id, plan)
            if (get_plan(work_id) or {}).get("state") != "running":
                raise RuntimeError("relaunch not confirmed")
            launched.append(work_id)
        except Exception as exc:
            rec["last_error"] = type(exc).__name__
    return launched


def run_tick(prs, plans, sigs, st, ops, checks_for=None, now=None, report=None):
    """Run one workflow automation tick: review, then safe merge, then relaunch. Never raises."""
    def safe(fn, name):
        try:
            return fn()
        except Exception as e:
            if report:
                try:
                    report(f"WORKFLOW {name} ERROR {type(e).__name__}")
                except Exception:
                    pass
            return []
    return {
        "reviewed": safe(lambda: auto_review(prs, st, ops.review, now, sigs), "review"),
        "merged": safe(lambda: auto_merge(prs, sigs, st, ops, checks_for, now), "merge"),
        "relaunched": safe(lambda: relaunch_blocked(plans, st, ops.relaunch, ops.get_plan, now), "relaunch"),
    }
