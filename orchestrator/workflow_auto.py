"""Workflow automation for the orchestrator (PR #20).

Three safe, opt-in helpers:
- auto_review: start a review for open, non-draft priority-ready PRs.
- auto_merge: squash-merge only priority PRs with a matching review signature and green checks.
- relaunch_blocked: relaunch work plans blocked by transient worker failures only.

Every action is guarded and no helper raises out of a tick. State is plain JSON-able dicts.
"""
import re
import time

# Boss's priority merge set (Dec 26 2026): #12, #13, #20, #24, #25, #26, #27, #28
# and the hyper-proactive orchestration PR #47 (job W-20261226-155754-7719b9).
# Full entries with repo, head SHA and state: orchestrator/priority_merge_list.json.
PRIORITY_MERGE_SET = (12, 13, 20, 24, 25, 26, 27, 28, 47)
PRIORITY_PRS = frozenset(PRIORITY_MERGE_SET)
RELAUNCH_LIMIT = 2
RELAUNCH_COOLDOWN_S = 300
MERGE_RETRY_COOLDOWN_S = 900
REVIEW_RUNNING_TIMEOUT_S = 1800
REVIEW_RETRY_COOLDOWN_S = 300
REVIEW_MAX_ATTEMPTS = 3
MERGE_MAX_ATTEMPTS = 3
RESTRICTED_HOSTS = frozenset({"nuc1", "mainnuc", "main", "scar", "acer", "retard"})
# Plan "name" is a plan title, not a host, so it is not an identity field.
IDENTITY_FIELDS = ("host", "device", "target", "worker", "machine")


def host_key(host):
    return "".join(ch for ch in str(host or "").lower() if ch.isalnum())


def is_restricted_host(host):
    """True for NUC 1, the Scar and the Acer: exact name, a dotted/dashed label, or a form like nuc-1.local."""
    key = host_key(host)
    if key in RESTRICTED_HOSTS:
        return True
    if any(key.startswith(r) and (len(key) == len(r) or not key[len(r)].isdigit())
           for r in ("nuc1", "mainnuc", "scar", "acer")):
        return True
    text = str(host or "").lower()
    parts = [p for p in re.split(r"[^a-z0-9]+", text) if p]
    return any(p in RESTRICTED_HOSTS for p in parts)


_ALLOWED_HOST = re.compile(r"^nuc[23](?:lan|local|home|worker)?$")


def host_allowed(host):  # allowlist: NUC 2 / NUC 3 workers only, optional known suffix
    return bool(_ALLOWED_HOST.match(host_key(host)))


def identity_values(obj):  # present host identity fields on a plan
    return [obj.get(k) for k in IDENTITY_FIELDS if obj.get(k) not in (None, "")]


def code_hosts_ok(obj):  # at least one identity field, every one of them permitted
    ids = identity_values(obj)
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
    r"(?i)timed? ?out|worker (failed|lost|unreachable|disconnect\w*)|no result|"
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
    """A completed verdict (PASS, FAIL or FIX) for this head sha, or None.

    Accepts the full head sha or a 7+ char prefix, the same rule as review_passed, and a
    verdict with detail after it ("FAIL: reason") as the plain verdict tag.
    """
    if not isinstance(sig, dict) or not sha or not all(_ok(sig.get(k)) for k, _ in FIELDS):
        return None
    commit = str(sig.get("commit", "")).strip().lower()
    head = str(sha).strip().lower()
    if len(commit) < 7 or not (head.startswith(commit) or commit.startswith(head)):
        return None
    v = str(sig.get("verdict", "")).strip().upper()
    m = re.match(r"[A-Z]+", v)
    tag = m.group(0) if m else ""
    return tag if tag in ("PASS", "FAIL", "FIX") else None


def review_passed(sig, sha):
    """True only when every signature field is filled, the verdict is PASS and it names this head sha."""
    if not isinstance(sig, dict) or not sha:
        return False
    if not all(_ok(sig.get(k)) for k, _ in FIELDS):
        return False
    if str(sig.get("verdict", "")).strip().upper() != "PASS":
        return False
    # Accept the full head sha or a 7+ char prefix, same rule as the GitHub gate script.
    commit = str(sig.get("commit", "")).strip().lower()
    head = str(sha).strip().lower()
    return len(commit) >= 7 and (head.startswith(commit) or commit.startswith(head))


def auto_review(prs, st, go, now=None, done=None, active=None, sigs=None):
    """Start a review for each open, non-draft priority PR whose head changed since the last review.

    A head that already carries a completed verdict (PASS or FIX) for this sha is skipped.
    done(pr, sha) marks a review finished (signature or done.json present) and active(pr, sha)
    marks one still in flight: neither is queued again. A review stuck in "running" for longer
    than REVIEW_RUNNING_TIMEOUT_S may be queued again when the host has no active/done check.
    "running" is saved before go() so a sync completion is not overwritten.
    """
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
        sig = (sigs or {}).get(str(number))
        if sig is None:
            sig = (sigs or {}).get(number)  # callers key signatures by PR number or its string
        if verdict_at_head(sig or {}, sha):
            continue
        rec = reviews.get(str(number)) or {}
        if not isinstance(rec, dict):
            rec = {}
        same = rec.get("sha") == sha
        attempts = _int(rec.get("attempts"), 0) if same else 0
        try:
            if done and done(number, sha):
                reviews[str(number)] = {"sha": sha, "status": "done", "at": now, "attempts": attempts}
                continue
            if active and active(number, sha):
                reviews[str(number)] = {"sha": sha, "status": "running",
                                        "at": rec.get("at") or now, "attempts": max(attempts, 1)}
                continue
        except Exception:
            pass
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
    changed = pr.get("changedFiles")
    if changed is not None:
        if _int(changed, -1) != len(files):
            return "files incomplete"
    elif len(files) >= 100:
        return "files incomplete"
    for f in files:
        if isinstance(f, dict):
            paths = [f.get("path"), f.get("filename"), f.get("previous_filename"), f.get("previousPath")]
        elif isinstance(f, str):
            paths = [f]
        else:
            return "bad files data"
        paths = [p for p in paths if isinstance(p, str) and p.strip()]
        if not paths:
            return "bad files data"
        if any(p.replace("\\", "/").split("/")[-1].lower() == "soul.md" for p in paths):
            return "protected file"
    if rec.get("status") == "merged" and rec.get("sha") and rec.get("sha") == pr.get("headRefOid"):
        return "already merged"
    if merge_conflict(pr):
        return "merge conflict"
    if mergeability_unknown(pr):
        return "mergeability unknown"
    if not review_passed(sig or {}, pr.get("headRefOid")):
        return "no review"
    # Boss's OK is required before anything goes live (README, docs/PR-FLOW.md section 7).
    # The approval names the exact head sha Boss approved, so new commits need a fresh OK.
    if pr.get("boss_ok") is not True or str(pr.get("boss_ok_sha") or "").lower() != str(pr.get("headRefOid") or "").lower():
        return "no boss ok"
    if rec.get("sha") == pr.get("headRefOid") and rec.get("status") == "error":
        if _int(rec.get("attempts"), 0) >= MERGE_MAX_ATTEMPTS:
            return "merge limit"
        if now - _num(rec.get("at"), 0) < MERGE_RETRY_COOLDOWN_S:
            return "merge cooldown"
    if checks is None or not checks or any(
            not isinstance(c, dict) or str(c.get("conclusion") or "").strip().upper() != "SUCCESS"
            for c in checks):
        return "checks red"
    return None


def merge_conflict(pr):
    """True when the PR data says the branch cannot merge cleanly (never merge a conflict).

    GitHub's `gh pr view --json mergeable` returns the string enum "MERGEABLE",
    "CONFLICTING" or "UNKNOWN". Older callers pass the boolean False, so both
    shapes are treated as a conflict.
    """
    if not isinstance(pr, dict):
        return False
    mergeable = pr.get("mergeable")
    if mergeable is False:
        return True
    if str(mergeable).strip().upper() == "CONFLICTING":
        return True
    for key in ("mergeStateStatus", "mergeable_state", "mergeableStatus"):
        state = str(pr.get(key) or "").strip().upper()
        if state in ("DIRTY", "CONFLICTING", "CONFLICT"):
            return True
    return bool(pr.get("has_conflict") or pr.get("conflict"))


def mergeability_unknown(pr):
    """True when GitHub has not reported a usable mergeability answer yet.

    Fail closed: a missing, null or "UNKNOWN" mergeable with an empty or
    "UNKNOWN" merge state means the gate must wait, never attempt a merge.
    """
    if not isinstance(pr, dict):
        return True
    mergeable = pr.get("mergeable")
    if isinstance(mergeable, bool):
        return False  # True = mergeable, False = conflict (already handled)
    if str(mergeable).strip().upper() in ("MERGEABLE", "CONFLICTING"):
        return False
    # Any other mergeable value (missing, null, "", "UNKNOWN") is not a usable
    # answer: wait even when mergeStateStatus reports CLEAN or BLOCKED.
    return True


def _gate_reason(pr, rec, sig, now):
    """Merge gate without checks, so checks are only fetched for a PR that could merge."""
    return merge_block_reason(pr, rec, sig, [{"conclusion": "SUCCESS"}], now)


def auto_merge(prs, sigs, st, gh, checks_for=None, now=None, merged_out=None):
    """Squash-merge priority PRs that pass review, checks and cooldown, then confirm MERGED.

    merged_out, when given, receives each confirmed merge immediately so a caller can keep
    completed merges visible even if the loop raises later.
    """
    now = _nw(now)
    merges = st.setdefault("merges", {})
    merged = merged_out if merged_out is not None else []
    for pr in prs:
        if not isinstance(pr, dict):
            continue
        number = pr.get("number")
        sha = pr.get("headRefOid") or ""
        rec = merges.setdefault(str(number), {})
        if not isinstance(rec, dict):
            rec = merges[str(number)] = {}
        sig = (sigs or {}).get(str(number))
        if _gate_reason(pr, rec, sig, now):
            continue
        checks = None
        if checks_for:
            try:
                checks = checks_for(number, sha)
            except Exception:
                checks = None  # a failed checks fetch blocks the merge, never raises
        if merge_block_reason(pr, rec, sig, checks, now):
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
            break  # one merge per tick: later PRs get checks re-read on the next pass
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
    # Placement is the device-router's job, so a plan with no identity field is allowed;
    # any identity field present must be a permitted worker (NUC 2 / NUC 3).
    if identity_values(plan) and not code_hosts_ok(plan):
        return "host not permitted"
    note = str(plan.get("note") or plan.get("blocked_reason") or "")
    if STICKY.search(note) or not TRANSIENT.search(note):
        return "not transient"
    if _int(rec.get("count"), 0) >= RELAUNCH_LIMIT:
        return "limit"
    if rec.get("at") and now - _num(rec["at"], 0) < RELAUNCH_COOLDOWN_S:
        return "cooldown"
    return None


def relaunch_blocked(plans, st, launch, get_plan, now=None, save_plan=None, report=None):
    """Relaunch blocked plans whose failure is transient, capped and rate limited.

    When the relaunch limit is reached the plan gets one clear terminal_failure record and is
    saved (through save_plan when the caller supplies one), so the failure stays visible and
    is never retried again. A failed save is logged and flagged on the plan, never swallowed.
    """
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
            if reason == "limit" and not plan.get("terminal_failure"):
                note = str(plan.get("note") or plan.get("blocked_reason") or "").strip()
                rec["status"] = "terminal"
                plan["terminal_failure"] = {
                    "kind": "plan-relaunch",
                    "reason": f"relaunch limit ({RELAUNCH_LIMIT}) reached" + (f": {note}" if note else ""),
                    "attempts": _int(rec.get("count"), 0),
                    "at": now,
                }
                if save_plan:
                    try:
                        save_plan(work_id, plan)
                    except Exception as exc:
                        plan["terminal_failure_persist_failed"] = True
                        plan["terminal_failure_persist_error"] = f"{type(exc).__name__}: {exc}"
                        if report:
                            try:
                                report(f"WORKFLOW relaunch save_plan ERROR {work_id}: "
                                       f"{type(exc).__name__}: {exc}")
                            except Exception:
                                pass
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
    try:
        done_cb = getattr(ops, "review_done", None)
        active_cb = getattr(ops, "review_active", None)
    except Exception:
        done_cb = active_cb = None

    def _done(number, sha):
        # A PASS signature for this head, a finished job, or a done record all count as reviewed.
        if done_cb and done_cb(number, sha):
            return True
        return review_passed((sigs or {}).get(str(number)) or {}, sha)

    def safe(fn, name):
        try:
            return fn()
        except Exception as exc:
            if report:
                try:
                    report(f"WORKFLOW {name} ERROR {type(exc).__name__}")
                except Exception:
                    pass
            return []

    merged_out = []
    result = {
        "reviewed": safe(lambda: auto_review(prs, st, ops.review, now, done=_done, active=active_cb, sigs=sigs), "review"),
        "merged": safe(lambda: auto_merge(prs, sigs, st, ops, checks_for, now, merged_out=merged_out), "merge"),
        "relaunched": safe(lambda: relaunch_blocked(plans, st, ops.relaunch, ops.get_plan, now,
                                                    save_plan=getattr(ops, "save_plan", None),
                                                    report=report), "relaunch"),
    }
    if not result["merged"] and merged_out:
        result["merged"] = list(merged_out)  # keep confirmed merges from a stage that raised later
    return result
