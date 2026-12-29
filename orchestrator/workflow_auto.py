"""Workflow automation for the orchestrator (PR #20).

Three safe, opt-in helpers:
- auto_review: start a review for open, non-draft priority-ready PRs.
- auto_merge: squash-merge only priority PRs with a matching review signature and green checks.
- relaunch_blocked: relaunch work plans blocked by transient worker failures only.

Every action is guarded and no helper raises out of a tick. State is plain JSON-able dicts.
"""
import re
import time

try:
    from . import review_chain
except ImportError:  # imported as a top-level module from orchestrator/
    import review_chain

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


# The two reviewers the merge gate requires, in chain order (DeepSeek 1214 then Sonnet 5.6).
REQUIRED_REVIEWERS = ("deepseek-1214", "sonnet-5.6")


def _norm_token(value):
    return "".join(ch for ch in str(value or "").lower() if ch.isalnum())


def _model_aliases(reviewer):
    """Normalized exact model+version names accepted for this reviewer."""
    aliases = {_norm_token(review_chain.REVIEWER_MODELS.get(reviewer, ""))}
    for alias in review_chain.MODEL_ALIASES.get(reviewer, ()) or ():
        aliases.add(_norm_token(alias))
    return {a for a in aliases if a}


def model_matches_reviewer(model, reviewer):
    """Exact model+version check: the whole model name must be a known alias for the reviewer.

    A model that merely contains a digit (for example "Opus 5.6" or "some-model-2") never matches.
    """
    token = _norm_token(model)
    if not token or not any(ch.isdigit() for ch in token):
        return False
    return token in _model_aliases(reviewer)


def reviewer_matches(reviewer_value, reviewer):
    """True when the reviewer field names this required reviewer (its name or its model alias)."""
    token = _norm_token(reviewer_value)
    if not token:
        return False
    return token == _norm_token(reviewer) or token in _model_aliases(reviewer)


def _sig_list(value):
    """Normalize a PR's signature payload into a list of signature dicts.

    Accepts one signature dict, a list of them, a reviewer-keyed map, a {"signatures": [...]}
    wrapper, or raw signature text. Non-signature values are ignored.
    """
    if value is None:
        return []
    if isinstance(value, str):
        parsed = parse_signature(value)
        return [parsed] if parsed else []
    if isinstance(value, dict):
        if any(k in value for k in ("reviewer", "model", "verdict", "commit", "date", "signed_off")):
            return [value]
        out = []
        for item in value.values():
            out.extend(_sig_list(item))
        return out
    if isinstance(value, (list, tuple)):
        out = []
        for item in value:
            out.extend(_sig_list(item))
        return out
    return []


def signature_problems_for(sig, sha, reviewer):
    """Every reason one signature does not count for this required reviewer at this head sha."""
    if not isinstance(sig, dict):
        return ["no signature"]
    problems = list(review_chain.signature_problems(sig, sha, reviewer, require_pass=True))
    if not reviewer_matches(sig.get("reviewer"), reviewer):
        msg = "reviewer is not " + reviewer
        if msg not in problems:
            problems.append(msg)
    if not model_matches_reviewer(sig.get("model"), reviewer):
        expected = review_chain.REVIEWER_MODELS.get(reviewer, reviewer)
        msg = "model is not " + str(expected)
        if msg not in problems:
            problems.append(msg)
    return problems


def _reviewer_sigs(sig_list, sha, reviewer):
    """Signatures from this reviewer that name this head sha, in list order (newest last)."""
    head = str(sha or "").strip().lower()
    out = []
    for sig in sig_list:
        if not isinstance(sig, dict) or not reviewer_matches(sig.get("reviewer"), reviewer):
            continue
        commit = str(sig.get("commit") or "").strip().lower()
        if len(commit) >= 7 and head and (head.startswith(commit) or commit.startswith(head)):
            out.append(sig)
    return out


def single_review_passed(sig, sha):
    """True when one signature is a valid PASS for one of the two required reviewers at sha."""
    if not isinstance(sig, dict) or not sha:
        return False
    return any(reviewer_matches(sig.get("reviewer"), reviewer)
               and not signature_problems_for(sig, sha, reviewer)
               for reviewer in REQUIRED_REVIEWERS)


def verdict_at_head(sig, sha):
    """A completed verdict (PASS, FAIL or FIX) for this head sha, or None.

    Accepts one signature dict or a list/map of them, the full head sha or a 7+ char prefix,
    and a verdict with detail after it ("FAIL: reason") as the plain verdict tag.
    """
    if not sha:
        return None
    head = str(sha).strip().lower()
    found = None
    for item in _sig_list(sig):
        if not isinstance(item, dict) or not all(_ok(item.get(k)) for k, _ in FIELDS):
            continue
        commit = str(item.get("commit", "")).strip().lower()
        if len(commit) < 7 or not (head.startswith(commit) or commit.startswith(head)):
            continue
        v = str(item.get("verdict", "")).strip().upper()
        m = re.match(r"[A-Z]+", v)
        tag = m.group(0) if m else ""
        if tag in ("PASS", "FAIL", "FIX"):
            found = tag  # newest (last) verdict for this head wins
    return found


def review_passed(sigs, sha):
    """True only when BOTH DeepSeek 1214 and Sonnet 5.6 PASS signatures hold at this head sha.

    One signature, a wrong reviewer, a wrong model, a placeholder field or a signature on a
    different head sha never passes. `sigs` may be one signature dict, a list, or a map.
    """
    if not sha:
        return False
    sig_list = _sig_list(sigs)
    if not sig_list:
        return False
    for reviewer in REQUIRED_REVIEWERS:
        candidates = _reviewer_sigs(sig_list, sha, reviewer)
        if not candidates:
            return False
        if signature_problems_for(candidates[-1], sha, reviewer):
            return False
    return True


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
    # Boss's approval gate: merges to main need an explicit boss_ok that names this exact
    # head sha. Two passing review signatures alone never authorize a merge to main.
    if pr.get("boss_ok") is not True:
        return "no boss_ok"
    if str(pr.get("boss_ok_sha") or "").strip().lower() != str(pr.get("headRefOid") or "").strip().lower():
        return "no boss_ok"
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


def _gate_reason(pr, rec, sig, now, skip_conflict=False):
    """Merge gate without checks, so checks are only fetched for a PR that could merge."""
    probe = dict(pr, mergeable="MERGEABLE") if skip_conflict else pr
    return merge_block_reason(probe, rec, sig, [{"conclusion": "SUCCESS"}], now)


def auto_merge(prs, sigs, st, gh, checks_for=None, now=None, mergeable_for=None, merged_out=None):
    """Squash-merge priority PRs that pass review, checks, conflict and cooldown, then confirm MERGED.

    mergeable_for(number, sha) fetches the live {"mergeable", "mergeStateStatus"} right
    before merge; when absent the PR dict itself must carry them (tests).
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
        if sig is None:
            sig = (sigs or {}).get(number)  # callers key signatures by PR number or its string
        if _gate_reason(pr, rec, sig, now, skip_conflict=True):
            continue
        target = pr
        if mergeable_for is not None:
            try:
                extra = mergeable_for(number, sha)
            except Exception:
                extra = None
            target = dict(pr, **(extra if isinstance(extra, dict) else {"mergeable": None}))
        if _gate_reason(target, rec, sig, now):
            continue
        checks = None
        if checks_for:
            try:
                checks = checks_for(number, sha)
            except Exception:
                checks = None  # a failed checks fetch blocks the merge, never raises
        if merge_block_reason(target, rec, sig, checks, now):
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
    try:
        done_cb = getattr(ops, "review_done", None)
        active_cb = getattr(ops, "review_active", None)
    except Exception:
        done_cb = active_cb = None

    def _done(number, sha):
        # A valid PASS signature from either required reviewer for this head, a finished job,
        # or a done record all count as reviewed (the merge gate still needs both reviewers).
        if done_cb and done_cb(number, sha):
            return True
        payload = (sigs or {}).get(str(number))
        if payload is None:
            payload = (sigs or {}).get(number)
        return any(single_review_passed(s, sha) for s in _sig_list(payload))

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
        "merged": safe(lambda: auto_merge(prs, sigs, st, ops, checks_for, now,
                                          mergeable_for=getattr(ops, "mergeable_for", None),
                                          merged_out=merged_out), "merge"),
        "relaunched": safe(lambda: relaunch_blocked(plans, st, ops.relaunch, ops.get_plan, now), "relaunch"),
    }
    if not result["merged"] and merged_out:
        result["merged"] = list(merged_out)  # keep confirmed merges from a stage that raised later
    return result
