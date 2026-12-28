"""Workflow automation for the orchestrator (PR #20).

Three safe, opt-in helpers:
- auto_review: start a review for open, non-draft priority-ready PRs.
- auto_merge: squash-merge only priority PRs with a matching review signature and green checks.
- relaunch_blocked: relaunch work plans blocked by transient worker failures only.

Plus the ready-for-qa drain (ReadyForQaDrain, zero human step):
- ready-for-qa PR -> DeepSeek 1214 review -> Sonnet 5.6 review on the same head SHA
  -> merge only after both PASS; FAIL or merge conflict -> fix -> new SHA -> re-review.

Every action is guarded and no helper raises out of a tick. State is plain JSON-able dicts.
"""
import json
import os
import re
import time
from pathlib import Path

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
        "relaunched": safe(lambda: relaunch_blocked(plans, st, ops.relaunch, ops.get_plan, now), "relaunch"),
    }
    if not result["merged"] and merged_out:
        result["merged"] = list(merged_out)  # keep confirmed merges from a stage that raised later
    return result



# ---------------------------------------------------------------------------
# Ready-for-qa drain (one Boss OK before every merge)
#
# A ready-for-qa item (PR carrying the ready-for-qa label) is driven through
# DeepSeek 1214 review -> Sonnet 5.6 review on the SAME head SHA -> stage
# "ready_to_merge". The drain NEVER merges on its own: a merge needs an
# explicit Boss approval row in APPROVALS.md that names this PR number and
# this exact head SHA (or an adapter approval_text hook). A FAIL from either
# reviewer, or a merge conflict, sends the item to the fixer; the fixer pushes
# a new head SHA, which invalidates every earlier signature, so the item
# re-enters at DeepSeek. After a merge conflict fix the approval row must also
# confirm the conflict again (HARD RULE: a conflicting PR is never merged live
# until Boss confirms again). Held PRs #9-#15 never merge here: Boss call only.
# A PASS is accepted only when the signature parses with parse_signature and
# passes review_passed for the exact head SHA and names the reviewer's own
# model.
# ---------------------------------------------------------------------------

READY_QA_SCHEMA = "hermes-ready-for-qa-drain/1"
READY_QA_LABEL = "ready-for-qa"
REVIEW_CHAIN = ("deepseek", "sonnet")
REVIEWER_META = {
    "deepseek": {
        "reviewer": "DeepSeek 1214",
        "model": "deepseek-v4.1-flash-1214",
        "signed_off": "deepseek-1214",
    },
    "sonnet": {
        "reviewer": "Sonnet 5.6",
        "model": "claude-sonnet-5-6",
        "signed_off": "sonnet-5.6",
    },
}
DRAIN_CONFIG = {
    "repo": "",
    "label": READY_QA_LABEL,
    "max_review_attempts": 3,
    "max_fix_rounds": 3,
    "max_fix_attempts": 3,
    "max_merge_attempts": 3,
    "max_transient_errors": 5,
    "require_checks": True,
    "lock_stale_s": 7200,
    "max_steps_per_tick": 40,
    "approvals_file": "",
}
# PRs #9-#15 are a Boss call only: the drain never merges them, even with the
# ready-for-qa label and a Boss approval row.
HELD_PRS = frozenset(range(9, 16))
DRAIN_STAGES = (
    "deepseek_review", "deepseek_fix", "sonnet_review", "sonnet_fix",
    "ready_to_merge", "merge", "merge_fix", "done", "blocked",
)
CHECKS_OK = ("SUCCESS", "SKIPPED", "NEUTRAL")


class DrainStateError(ValueError):
    """The drain state file exists but cannot be trusted; it is never overwritten."""


class DrainLockBusy(RuntimeError):
    """Another live tick holds the drain state lock."""


class _DrainLock:
    """Exclusive lock file beside the state file, held for one tick."""

    def __init__(self, state_path, stale_s, clock):
        self.path = Path(str(state_path) + ".lock")
        self.stale_s = float(stale_s)
        self._clock = clock
        self.held = False

    def _payload(self):
        return json.dumps({"pid": os.getpid(), "at": float(self._clock())})

    def _age(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return float(self._clock()) - float(data.get("at") or 0)
        except (OSError, ValueError, TypeError):
            try:
                return time.time() - self.path.stat().st_mtime
            except OSError:
                return self.stale_s + 1

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        for _ in range(2):
            try:
                fd = os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                if self._age() < self.stale_s:
                    raise DrainLockBusy(f"drain state lock {self.path.name} is held by another live tick")
                try:
                    self.path.unlink()
                except OSError as exc:
                    raise DrainLockBusy(f"stale drain lock could not be cleared: {exc}") from exc
                continue
            try:
                os.write(fd, self._payload().encode("utf-8"))
            finally:
                os.close(fd)
            self.held = True
            return self
        raise DrainLockBusy("could not acquire drain state lock")

    def refresh(self):
        if self.held:
            try:
                with open(self.path, "w", encoding="utf-8", newline="\n") as fh:
                    fh.write(self._payload())
            except OSError:
                pass

    def __exit__(self, exc_type, exc, tb):
        if self.held:
            try:
                self.path.unlink()
            except OSError:
                pass
            self.held = False
        return False


def _drain_iso(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(float(ts)))


def make_review_signature(reviewer, verdict, sha, date_pt=None):
    """Build the exact signature text the merge gate parses for one reviewer."""
    meta = REVIEWER_META[reviewer]
    if date_pt is None:
        date_pt = time.strftime("%Y-%m-%d %H:%M PT", time.gmtime(time.time() - 8 * 3600))
    return "\n".join([
        f"Reviewer: {meta['reviewer']}",
        f"Model: {meta['model']}",
        f"Date (PT): {date_pt}",
        f"Verdict: {str(verdict).strip().upper()}",
        f"Signed-off-by: {meta['signed_off']}",
        f"Commit reviewed: {sha}",
    ]) + "\n"


def reviewer_pass(signature, reviewer, sha):
    """True only when the text is a real PASS signature from this reviewer's model for this SHA."""
    meta = REVIEWER_META.get(reviewer)
    if not meta or not signature or not sha:
        return False
    parsed = parse_signature(signature)
    if not review_passed(parsed, sha):
        return False
    if str(parsed.get("model") or "").strip().lower() != meta["model"].lower():
        return False
    name = str(parsed.get("reviewer") or "").strip().lower()
    return name.startswith(meta["reviewer"].split()[0].lower())


def _approval_rows(text):
    """Rows of the APPROVALS.md table: | # | Action | Why | Cost | Expires | Status |."""
    rows = []
    for line in str(text or "").splitlines():
        s = line.strip()
        if not s.startswith("|"):
            continue
        cells = [c.strip() for c in s.strip("|").split("|")]
        if len(cells) < 6 or not re.match(r"^\d+$", cells[0]):
            continue
        rows.append({
            "id": cells[0],
            "action": cells[1],
            "details": " | ".join(cells[2:5]),
            "expires": cells[4],
            "status": " | ".join(cells[5:]),
        })
    return rows


_PT_TZ = None


def _pt_tz():
    """America/Los_Angeles zone (DST-aware), with a fixed UTC-8 fallback if tzdata is absent."""
    global _PT_TZ
    if _PT_TZ is None:
        try:
            from zoneinfo import ZoneInfo
            _PT_TZ = ZoneInfo("America/Los_Angeles")
        except Exception:
            from datetime import timedelta, timezone
            _PT_TZ = timezone(timedelta(hours=-8))
    return _PT_TZ


def _approval_expired(expires, now):
    """True when the row's Expires cell is past. Unparseable expiry counts as expired."""
    cell = str(expires or "").strip()
    if not cell:
        return True
    low = cell.lower()
    if low in ("never", "none", "no expiry"):
        return False
    m = re.search(r"(\d{4}-\d{2}-\d{2})(?:[ T](\d{2}:\d{2}))?", cell)
    if not m:
        return True
    try:
        from datetime import datetime
        wall = datetime.strptime(m.group(1) + " " + (m.group(2) or "23:59"), "%Y-%m-%d %H:%M")
    except ValueError:
        return True
    # Times are PT wall clock: resolve them in America/Los_Angeles so PDT (UTC-7)
    # and PST (UTC-8) are both honored. Never use the host's own local timezone.
    deadline = wall.replace(tzinfo=_pt_tz()).timestamp()
    return float(now) > deadline


# Boss approval Status forms. ONLY these count; everything else is rejected.
#   normal merge:   "yes <row id>" + optional date suffix ("on 2026-12-28 14:00 PT")
#   after conflict: "yes <row id> conflict <head sha prefix 7+" + optional date suffix
# The row id in Status must equal the row's own number ("yes 12" in row 12 only).
# Words like "approved", "boss ok", "not approved", "awaiting Boss OK" and
# "reply yes 12 to approve" never count: they are not Boss's own yes answer.
_YES_STATUS_RE = re.compile(
    r"^yes\s+(?P<id>\d+)(?:\s+on)?"
    r"(?:\s+(?:pt\s+)?(?P<date>\d{4}-\d{2}-\d{2})(?:[ t]\d{2}:\d{2})?(?:\s*pt)?)?$"
)
_CONFLICT_STATUS_RE = re.compile(
    r"^yes\s+(?P<id>\d+)\s+conflict\s+(?P<sha>[0-9a-f]{7,40})(?:\s+on)?"
    r"(?:\s+(?:pt\s+)?(?P<date>\d{4}-\d{2}-\d{2})(?:[ t]\d{2}:\d{2})?(?:\s*pt)?)?$"
)


# An approval row counts only when its Action cell IS an explicit merge request:
#   "merge PR #<number> at <head sha>" (full 40-char sha or 7+ char prefix).
# Nothing else is searched: the Why, Cost, Expires and Status cells can never
# supply the PR number or SHA, and non-merge actions (close, run live test, ...)
# never approve a merge.
_MERGE_ACTION_RE = re.compile(
    r"^merge\s+(?:the\s+)?(?:pr\s*)?#?(?P<num>\d+)\s+at\s+"
    r"(?:commit\s+)?(?P<sha>[0-9a-f]{7,40})\s*\.?$",
    re.IGNORECASE,
)


def approve_row_ok(row, number, sha, now=None, need_conflict=False):
    """(ok, why) for one APPROVALS.md row against this PR number and head SHA.

    The Action cell must be an explicit merge form naming this PR and head SHA
    ("merge PR #<number> at <sha>"). The approval itself must sit in the Status
    cell as Boss's exact "yes <row id>" answer (plus at most a date suffix), or,
    after a merge conflict, as "yes <row id> conflict <head sha>" so the
    confirmation is tied to the new head.
    """
    now = _nw(now)
    rid = str(row.get("id") or "")
    action = " ".join(str(row.get("action") or "").split())
    m_act = _MERGE_ACTION_RE.match(action)
    if not m_act:
        return False, (f"row {rid} action is not an explicit merge request "
                       f"('merge PR #N at <sha>'): {action[:60]}")
    if int(m_act.group("num")) != int(number):
        return False, f"row {rid} does not name PR #{int(number)}"
    # Names this exact head SHA (full or 7+ char prefix) in the Action cell only.
    head = str(sha or "").strip().lower()
    token = m_act.group("sha").lower()
    if len(head) < 7 or not (head.startswith(token) or token.startswith(head)):
        return False, f"row {rid} does not name head {head[:12]}"
    status = " ".join(str(row.get("status") or "").split()).strip().lower()
    if need_conflict:
        m = _CONFLICT_STATUS_RE.match(status)
        if not m:
            return False, (f"row {rid} status must be 'yes {rid} conflict <head sha>' "
                           f"(Boss HARD RULE after a conflict fix): {status[:60]}")
        if m.group("id") != rid:
            return False, f"row {rid} status names row {m.group('id')}, not {rid}"
        tok = m.group("sha")
        if not head.startswith(tok):
            return False, f"row {rid} conflict confirmation names another head, not {head[:12]}"
    else:
        m = _YES_STATUS_RE.match(status)
        if not m:
            return False, f"row {rid} status is not an approval ('yes {rid}'): {status[:60]}"
        if m.group("id") != rid:
            return False, f"row {rid} status names row {m.group('id')}, not {rid}"
    if _approval_expired(row.get("expires"), now):
        return False, f"row {rid} is expired"
    return True, "ok"


def approve_rows_decision(text, number, sha, now=None, need_conflict=False):
    """(ok, why) for a whole APPROVALS.md text: True only when one row approves this merge."""
    rows = _approval_rows(text)
    if not rows:
        return False, "no approval rows"
    why = "no matching approval row"
    for row in rows:
        ok, msg = approve_row_ok(row, number, sha, now=now, need_conflict=need_conflict)
        if ok:
            return True, f"row {row['id']}"
        if "does not name" not in msg:
            why = msg
    return False, why


def _new_drain_record(repo, number, title="", sha=""):
    return {
        "repo": repo,
        "number": int(number),
        "title": title or "",
        "stage": "deepseek_review",
        "status": "pending",
        "head_sha": sha or "",
        "sigs": {},
        "verdicts": {"deepseek": None, "sonnet": None},
        "notes": {},
        "review_attempts": {"deepseek": 0, "sonnet": 0},
        "fix_rounds": {"deepseek": 0, "sonnet": 0, "merge": 0},
        "fix_attempts": {"deepseek": 0, "sonnet": 0, "merge": 0},
        "merge_attempts": 0,
        "transient_errors": 0,
        "blocked_reason": None,
        "merged_sha": None,
        "conflict_confirm": False,
        "history": [],
        "created_at": None,
        "updated_at": None,
    }


class ReadyForQaDrain:
    """Durable drain engine: ready-for-qa PRs to DeepSeek 1214, Sonnet 5.6, merge.

    Adapters (all injected, so tests need no network or real reviewers):
      ready_prs() -> list of PR dicts (number, title, state, isDraft, labels, headRefOid, ...)
      get_pr(number) -> PR dict
      review(reviewer, number, sha, pr) -> {"verdict": "PASS"|"FAIL"|"error", "sha": sha, "signature": text, "detail": ...}
      fix(reviewer, number, sha, notes, pr) -> {"pushed": bool, "new_sha": ..., "error": ...}
      merge(number, sha, pr) -> {"merged": bool, "merge_sha": ..., "error": ..., "conflict": bool?}
      checks(number, sha) -> list of {"conclusion": ...} (optional; falls back to pr["checks"])
      claimed(number) -> True when another running job owns this PR (optional)
      report(payload) -> None (optional)
    """

    def __init__(self, state_path, adapters=None, config=None, now=None):
        self.state_path = Path(state_path)
        self.adapters = adapters
        cfg = dict(DRAIN_CONFIG)
        if config:
            cfg.update(config)
        self.cfg = cfg
        self._clock = now
        self._lock = None
        self.state = self._load()

    # -- helpers ---------------------------------------------------------
    def _t(self):
        c = self._clock
        return float(c() if callable(c) else (c if c is not None else time.time()))

    def _load(self):
        p = self.state_path
        if not p.exists():
            return {"schema": READY_QA_SCHEMA, "prs": {}, "updated_at": None}
        try:
            raw = p.read_text(encoding="utf-8")
            data = json.loads(raw) if raw.strip() else None
        except (OSError, ValueError) as exc:
            raise DrainStateError(f"drain state {p} is unreadable: {exc}") from exc
        if not isinstance(data, dict) or data.get("schema") != READY_QA_SCHEMA or not isinstance(data.get("prs"), dict):
            raise DrainStateError(f"drain state {p} does not match schema {READY_QA_SCHEMA}")
        return data

    def _save(self):
        self.state["updated_at"] = _drain_iso(self._t())
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_name(self.state_path.name + ".tmp")
        with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(self.state, indent=2))
        os.replace(tmp, self.state_path)

    def _history(self, rec, event, detail=""):
        rec["history"].append({
            "at": _drain_iso(self._t()),
            "stage": rec["stage"],
            "event": event,
            "detail": str(detail)[:400],
        })
        rec["history"] = rec["history"][-200:]
        rec["updated_at"] = _drain_iso(self._t())

    def _report(self, rec, event):
        fn = getattr(self.adapters, "report", None)
        if not fn:
            return
        payload = {
            "repo": rec.get("repo") or self.cfg.get("repo") or "",
            "number": rec["number"],
            "event": event,
            "stage": rec["stage"],
            "status": rec["status"],
            "head_sha": rec.get("head_sha"),
            "merged_sha": rec.get("merged_sha"),
            "blocked_reason": rec.get("blocked_reason"),
        }
        try:
            fn(payload)
        except Exception as exc:
            self._history(rec, "report_error", f"{type(exc).__name__}: {exc}")

    def _block(self, rec, reason, number=None):
        rec["stage"] = "blocked"
        rec["status"] = "blocked"
        rec["blocked_reason"] = str(reason)[:300]
        self._history(rec, "blocked", rec["blocked_reason"])
        self._report(rec, "blocked")
        return {"event": "blocked", "detail": rec["blocked_reason"]}

    def _reset_for_head(self, rec, sha):
        """A new head SHA invalidates every earlier review result and its counters."""
        rec["head_sha"] = sha
        rec["sigs"] = {}
        rec["verdicts"] = {"deepseek": None, "sonnet": None}
        rec["notes"] = {}
        rec["review_attempts"] = {"deepseek": 0, "sonnet": 0}
        rec["fix_attempts"] = {"deepseek": 0, "sonnet": 0, "merge": 0}
        rec["merge_attempts"] = 0
        rec["blocked_reason"] = None
        rec["status"] = "pending"
        # fix_rounds stays: it bounds total fix pushes over the PR's life.

    def _summary(self, rec, steps=None):
        return {
            "number": rec["number"],
            "repo": rec.get("repo") or self.cfg.get("repo") or "",
            "stage": rec["stage"],
            "status": rec["status"],
            "head_sha": rec.get("head_sha"),
            "merged_sha": rec.get("merged_sha"),
            "blocked_reason": rec.get("blocked_reason"),
            "deepseek": {"verdict": rec["verdicts"].get("deepseek"), "sha": rec["sigs"].get("deepseek") and rec.get("head_sha")},
            "sonnet": {"verdict": rec["verdicts"].get("sonnet"), "sha": rec["sigs"].get("sonnet") and rec.get("head_sha")},
            "events": [e.get("event") for e in (steps or [])],
        }

    # -- selection -------------------------------------------------------
    def _ensure_record(self, num, pr=None):
        rec = self.state["prs"].get(str(num))
        if rec is not None:
            return rec
        if pr is None and self.adapters is not None:
            try:
                pr = self.adapters.get_pr(num)
            except Exception:
                pr = None
        pr = pr if isinstance(pr, dict) else {}
        rec = _new_drain_record(self.cfg.get("repo") or "", num, pr.get("title") or "",
                                str(pr.get("headRefOid") or ""))
        rec["created_at"] = _drain_iso(self._t())
        rec["updated_at"] = rec["created_at"]
        self.state["prs"][str(num)] = rec
        self._history(rec, "ready_for_qa", rec["head_sha"])
        return rec

    def _select(self, numbers):
        if numbers is not None:
            out, skipped = [], []
            claim = getattr(self.adapters, "claimed", None) if self.adapters is not None else None
            for raw in numbers:
                num = int(raw)
                if claim is not None:
                    try:
                        if claim(num):
                            skipped.append({"number": num, "why": "claimed"})
                            continue
                    except Exception:
                        pass
                rec = self.state["prs"].get(str(num))
                if rec and rec.get("stage") == "done":
                    skipped.append({"number": num, "why": "already done"})
                    continue
                self._ensure_record(num)
                out.append(num)
            return out, skipped
        skipped = []
        if self.adapters is None:
            return [], [{"event": "no_adapters", "detail": "adapters not available"}]
        try:
            rows = self.adapters.ready_prs() or []
        except Exception as exc:
            return [], [{"event": "ready_prs_error", "detail": f"{type(exc).__name__}: {exc}"}]
        label = str(self.cfg.get("label") or READY_QA_LABEL)
        claim = getattr(self.adapters, "claimed", None)
        out = []
        for pr in rows:
            if not isinstance(pr, dict) or pr.get("number") is None:
                continue
            num = int(pr["number"])
            labels = [str(l.get("name") if isinstance(l, dict) else l) for l in (pr.get("labels") or [])]
            if (label not in labels and not pr.get("ready_for_qa")
                    and str(pr.get("label") or "") != label):
                continue
            if str(pr.get("state") or "OPEN").upper() != "OPEN" or pr.get("isDraft") or pr.get("merged"):
                skipped.append({"number": num, "why": "not open"})
                continue
            if claim is not None:
                try:
                    if claim(num):
                        skipped.append({"number": num, "why": "claimed"})
                        continue
                except Exception:
                    pass
            rec = self.state["prs"].get(str(num))
            if rec and rec.get("stage") == "done":
                skipped.append({"number": num, "why": "already done"})
                continue
            if rec is None:
                rec = _new_drain_record(
                    self.cfg.get("repo") or "", num, pr.get("title") or "", str(pr.get("headRefOid") or ""),
                )
                rec["created_at"] = _drain_iso(self._t())
                rec["updated_at"] = rec["created_at"]
                self.state["prs"][str(num)] = rec
                self._history(rec, "ready_for_qa", rec["head_sha"])
            out.append(num)
        return out, skipped

    # -- state machine ---------------------------------------------------
    def _is_conflict(self, pr):
        if pr.get("conflict") is True:
            return True
        return str(pr.get("mergeable") or "").strip().upper() == "CONFLICTING"

    def _route_conflict(self, rec, number, pr, sha, reason):
        # HARD RULE: after a conflict fix the PR is never merged live until Boss confirms again.
        rec["conflict_confirm"] = True
        self._history(rec, "merge_conflict", reason)
        # Boss's hard rule: tell him a conflict exists before anything merges.
        self._report(rec, "merge_conflict")
        if _int(rec["fix_rounds"].get("merge"), 0) >= int(self.cfg["max_fix_rounds"]):
            return self._block(rec, f"merge conflict fix rounds cap ({self.cfg['max_fix_rounds']})", number)
        rec["fix_rounds"]["merge"] = _int(rec["fix_rounds"].get("merge"), 0) + 1
        rec["fix_attempts"]["merge"] = 0
        rec["notes"]["merge"] = str(reason)[:500]
        rec["stage"] = "merge_fix"
        rec["status"] = "pending"
        return {"event": "merge_conflict", "detail": str(reason)[:200]}

    def _review(self, rec, number, pr, sha, reviewer):
        if reviewer == "sonnet":
            if not reviewer_pass(rec["sigs"].get("deepseek") or "", "deepseek", sha):
                rec["sigs"].pop("deepseek", None)
                rec["verdicts"]["deepseek"] = None
                rec["stage"] = "deepseek_review"
                rec["status"] = "pending"
                self._history(rec, "deepseek_pass_required", sha)
                return {"event": "reroute", "detail": "no deepseek pass on this sha"}
        attempts = _int(rec["review_attempts"].get(reviewer), 0)
        if attempts >= int(self.cfg["max_review_attempts"]):
            return self._block(rec, f"{reviewer} review attempts cap ({self.cfg['max_review_attempts']})", number)
        rec["lease"] = {"stage": rec["stage"], "sha": sha}
        rec["status"] = "running"
        self._save()
        try:
            res = self.adapters.review(reviewer, number, sha, pr) or {}
        except Exception as exc:
            res = {"verdict": "error", "sha": sha, "why": f"{type(exc).__name__}: {exc}"}
        rec["lease"] = None
        rec["review_attempts"][reviewer] = attempts + 1
        if not isinstance(res, dict):
            res = {"verdict": "error", "why": "review adapter returned no dict"}
        verdict = str(res.get("verdict") or "error").strip().upper()
        if verdict == "FIX":
            verdict = "FAIL"
        got_sha = str(res.get("sha") or "").strip()
        if verdict in ("PASS", "FAIL") and got_sha.lower() != sha.lower():
            rec["sigs"].pop(reviewer, None)
            rec["verdicts"][reviewer] = None
            self._history(rec, "stale_review", f"{reviewer} {verdict} names {got_sha or '?'} asked {sha}")
            if rec["review_attempts"][reviewer] >= int(self.cfg["max_review_attempts"]):
                return self._block(rec, f"{reviewer} stale review cap ({self.cfg['max_review_attempts']})", number)
            rec["status"] = "pending"
            self._save()
            return {"event": "stale_review", "detail": got_sha, "wait": True}
        if verdict == "PASS":
            sig = str(res.get("signature") or "")
            if not reviewer_pass(sig, reviewer, sha):
                rec["sigs"].pop(reviewer, None)
                rec["verdicts"][reviewer] = None
                msg = f"{reviewer} PASS rejected: signature missing, placeholder, wrong model or wrong sha"
                self._history(rec, "signature_rejected", msg)
                if rec["review_attempts"][reviewer] >= int(self.cfg["max_review_attempts"]):
                    return self._block(rec, f"{reviewer} unwitnessed pass cap ({self.cfg['max_review_attempts']})", number)
                rec["status"] = "pending"
                self._save()
                return {"event": "signature_rejected", "detail": msg, "wait": True}
            rec["sigs"][reviewer] = sig
            rec["verdicts"][reviewer] = "pass"
            rec["notes"].pop(reviewer, None)
            self._history(rec, f"{reviewer}_pass", sha)
            if reviewer == "deepseek":
                rec["stage"] = "sonnet_review"
                rec["status"] = "pending"
            else:
                if not reviewer_pass(rec["sigs"].get("deepseek") or "", "deepseek", sha):
                    rec["stage"] = "deepseek_review"
                    rec["status"] = "pending"
                    return {"event": "reroute", "detail": "deepseek pass missing on this sha"}
                rec["stage"] = "merge"
                rec["status"] = "pending"
            self._save()
            return {"event": f"{reviewer}_pass", "detail": sha}
        if verdict == "FAIL":
            rec["sigs"].pop(reviewer, None)
            rec["verdicts"][reviewer] = "fail"
            rec["notes"][reviewer] = str(res.get("detail") or res.get("notes") or "")[:8000]
            self._history(rec, f"{reviewer}_fail", sha)
            if _int(rec["fix_rounds"].get(reviewer), 0) >= int(self.cfg["max_fix_rounds"]):
                return self._block(rec, f"{reviewer} fix rounds cap ({self.cfg['max_fix_rounds']})", number)
            rec["fix_rounds"][reviewer] = _int(rec["fix_rounds"].get(reviewer), 0) + 1
            rec["fix_attempts"][reviewer] = 0
            rec["stage"] = f"{reviewer}_fix"
            rec["status"] = "pending"
            self._save()
            return {"event": f"{reviewer}_fail", "detail": sha}
        why = str(res.get("why") or res.get("error") or res.get("detail") or "review error")[:300]
        rec["history"].append({"at": _drain_iso(self._t()), "stage": rec["stage"],
                               "event": f"{reviewer}_review_error", "detail": why})
        if rec["review_attempts"][reviewer] >= int(self.cfg["max_review_attempts"]):
            return self._block(rec, f"{reviewer} review attempts cap ({self.cfg['max_review_attempts']})", number)
        rec["status"] = "pending"
        self._save()
        return {"event": f"{reviewer}_review_error", "detail": why, "wait": True}

    def _fix(self, rec, number, pr, sha, reviewer):
        if _int(rec["fix_attempts"].get(reviewer), 0) >= int(self.cfg["max_fix_attempts"]):
            return self._block(rec, f"{reviewer} fix attempts cap ({self.cfg['max_fix_attempts']})", number)
        if reviewer == "merge":
            note = rec["notes"].get("merge") or "merge conflict: rebase on main and push"
        else:
            note = rec["notes"].get(reviewer) or ""
        rec["lease"] = {"stage": rec["stage"], "sha": sha}
        rec["status"] = "running"
        self._save()
        try:
            res = self.adapters.fix(reviewer, number, sha, note, pr) or {}
        except Exception as exc:
            res = {"pushed": False, "error": f"{type(exc).__name__}: {exc}"}
        rec["lease"] = None
        if not isinstance(res, dict):
            res = {"pushed": False, "error": "fix adapter returned no dict"}
        rec["fix_attempts"][reviewer] = _int(rec["fix_attempts"].get(reviewer), 0) + 1
        new_sha = str(res.get("new_sha") or "").strip()
        if res.get("pushed") and new_sha and new_sha.lower() != sha.lower():
            self._reset_for_head(rec, new_sha)
            rec["stage"] = "deepseek_review"
            rec["status"] = "pending"
            self._history(rec, f"{reviewer}_fix_pushed", f"{sha} -> {new_sha}")
            self._save()
            return {"event": f"{reviewer}_fix_pushed", "detail": new_sha}
        err = str(res.get("error") or "fixer made no new commit")[:300]
        self._history(rec, f"{reviewer}_fix_error", err)
        rec["status"] = "pending"
        if rec["fix_attempts"][reviewer] >= int(self.cfg["max_fix_attempts"]):
            return self._block(rec, f"{reviewer} fix attempts cap ({self.cfg['max_fix_attempts']})", number)
        self._save()
        return {"event": f"{reviewer}_fix_error", "detail": err, "wait": True}

    def _approval_text(self, number, sha, pr):
        """Raw approval source text: adapter approval_text hook first, else approvals_file."""
        fn = getattr(self.adapters, "approval_text", None) if self.adapters is not None else None
        if fn is not None:
            try:
                return str(fn(number, sha, pr) or "")
            except Exception:
                return ""
        path = str(self.cfg.get("approvals_file") or "")
        if path:
            try:
                return Path(path).read_text(encoding="utf-8", errors="replace")
            except OSError:
                return ""
        return ""

    def _merge(self, rec, number, pr, sha):
        if int(number) in HELD_PRS:
            return self._block(rec, f"held PR #{int(number)}: Boss call only", number)
        if str(pr.get("baseRefName") or "main") != "main":
            return self._block(rec, "base branch is not main", number)
        if pr.get("isDraft"):
            return {"event": "draft", "detail": "draft PR waits", "wait": True}
        if str(pr.get("headRefOid") or "") != sha:
            self._reset_for_head(rec, str(pr.get("headRefOid") or ""))
            rec["stage"] = "deepseek_review"
            rec["status"] = "pending"
            self._history(rec, "head_changed_merge", sha)
            return {"event": "reroute", "detail": "head sha mismatch", "wait": True}
        if not reviewer_pass(rec["sigs"].get("deepseek") or "", "deepseek", sha):
            rec["stage"] = "deepseek_review"
            rec["status"] = "pending"
            self._history(rec, "deepseek_pass_required", sha)
            return {"event": "reroute", "detail": "no deepseek 1214 pass on head sha"}
        if not reviewer_pass(rec["sigs"].get("sonnet") or "", "sonnet", sha):
            rec["stage"] = "sonnet_review"
            rec["status"] = "pending"
            self._history(rec, "sonnet_pass_required", sha)
            return {"event": "reroute", "detail": "no sonnet 5.6 pass on head sha"}
        if self._is_conflict(pr):
            return self._route_conflict(rec, number, pr, sha, "PR is not mergeable (merge conflict)")
        if rec["stage"] == "merge":
            rec["stage"] = "ready_to_merge"
            rec["status"] = "ready"
            self._history(rec, "ready_to_merge", sha)
            self._report(rec, "ready_to_merge")
            self._save()
            return {"event": "ready_to_merge", "detail": "both reviewers passed, ready to merge"}
        need_conflict = bool(rec.get("conflict_confirm"))
        approval_text = self._approval_text(number, sha, pr)
        if not approval_text:
            rec["status"] = "ready"
            self._history(rec, "awaiting_boss_approval", "no approval source configured")
            self._save()
            return {"event": "awaiting_boss_approval", "detail": "no Boss approval source configured", "wait": True}
        ok, why = approve_rows_decision(approval_text, number, sha, now=self._t(), need_conflict=need_conflict)
        if not ok:
            rec["status"] = "ready"
            self._history(rec, "awaiting_boss_approval", why)
            self._save()
            return {"event": "awaiting_boss_approval", "detail": why, "wait": True}
        if str(pr.get("mergeable") or "").strip().upper() == "UNKNOWN":
            return {"event": "mergeable_wait", "detail": "GitHub is still computing mergeability", "wait": True}
        if self.cfg.get("require_checks", True):
            checks = None
            cf = getattr(self.adapters, "checks", None)
            if cf:
                try:
                    checks = cf(number, sha)
                except Exception:
                    checks = None
            if checks is None:
                checks = pr.get("checks")
            if (not isinstance(checks, list) or not checks
                    or any(not isinstance(c, dict) or str(c.get("conclusion") or "").upper() not in CHECKS_OK
                           for c in checks)):
                return {"event": "checks_wait", "detail": "checks not green", "wait": True}
        if _int(rec.get("merge_attempts"), 0) >= int(self.cfg["max_merge_attempts"]):
            return self._block(rec, f"merge attempts cap ({self.cfg['max_merge_attempts']})", number)
        rec["merge_attempts"] = _int(rec.get("merge_attempts"), 0) + 1
        rec["status"] = "running"
        self._save()
        try:
            res = self.adapters.merge(number, sha, pr) or {}
        except Exception as exc:
            res = {"merged": False, "error": f"{type(exc).__name__}: {exc}"}
        rec["status"] = "pending"
        if not isinstance(res, dict):
            res = {"merged": False, "error": "merge adapter returned no dict"}
        if res.get("merged"):
            try:
                after = self.adapters.get_pr(number) or {}
            except Exception:
                after = {}
            if after.get("merged") or str(after.get("state") or "").upper() == "MERGED":
                rec["stage"] = "done"
                rec["status"] = "merged"
                rec["conflict_confirm"] = False
                rec["merged_sha"] = str(res.get("merge_sha") or after.get("merge_commit") or sha)
                self._history(rec, "merged", f"{sha} -> {rec['merged_sha']}")
                self._report(rec, "merged")
                self._save()
                return {"event": "merged", "detail": rec["merged_sha"]}
            res = {"merged": False, "error": "merge not confirmed on the PR"}
        err = str(res.get("error") or "merge failed")
        low = err.lower()
        if res.get("conflict") or "conflict" in low or "not mergeable" in low or "base branch was modified" in low:
            rec["conflict_detail"] = err[:300]
            return self._route_conflict(rec, number, pr, sha, err)
        self._history(rec, "merge_error", err[:300])
        if rec["merge_attempts"] >= int(self.cfg["max_merge_attempts"]):
            return self._block(rec, f"merge attempts cap ({self.cfg['max_merge_attempts']}): {err[:120]}", number)
        self._save()
        return {"event": "merge_error", "detail": err[:300], "wait": True}

    def _advance(self, rec, number):
        if rec["stage"] in ("done", "blocked"):
            return {"event": rec["stage"], "detail": rec.get("blocked_reason") or rec.get("merged_sha")}
        try:
            pr = self.adapters.get_pr(number)
        except Exception as exc:
            rec["transient_errors"] = _int(rec.get("transient_errors"), 0) + 1
            msg = f"{type(exc).__name__}: {exc}"
            if rec["transient_errors"] >= int(self.cfg["max_transient_errors"]):
                return self._block(rec, f"get_pr failed {rec['transient_errors']} times: {msg}", number)
            self._history(rec, "get_pr_error", msg)
            return {"event": "get_pr_error", "detail": msg, "wait": True}
        if not isinstance(pr, dict):
            return self._block(rec, "PR not found", number)
        rec["transient_errors"] = 0
        state = str(pr.get("state") or "OPEN").upper()
        merged = bool(pr.get("merged") or pr.get("mergedAt") or state == "MERGED")
        if merged:
            rec["stage"] = "done"
            rec["status"] = "merged"
            rec["merged_sha"] = (rec.get("merged_sha") or str(pr.get("merge_commit") or pr.get("mergeCommit") or "")
                                 or rec.get("head_sha"))
            if not any(h.get("event") in ("merged", "already_merged") for h in rec["history"]):
                self._history(rec, "already_merged", rec["merged_sha"])
            self._report(rec, "merged")
            return {"event": "merged", "detail": rec["merged_sha"]}
        if state != "OPEN":
            rec["stage"] = "done"
            rec["status"] = "closed"
            self._history(rec, "closed", state)
            return {"event": "closed", "detail": state}
        sha = str(pr.get("headRefOid") or "").strip()
        if not sha:
            return self._block(rec, "PR head sha missing", number)
        old_sha = str(rec.get("head_sha") or "")
        if old_sha and old_sha != sha:
            # Any new head SHA invalidates both reviewers: start again at DeepSeek.
            self._reset_for_head(rec, sha)
            rec["stage"] = "deepseek_review"
            self._history(rec, "head_changed", f"{old_sha} -> {sha}")
        rec["head_sha"] = sha
        stage = rec["stage"]
        if stage in ("deepseek_review", "sonnet_review"):
            return self._review(rec, number, pr, sha, stage.split("_", 1)[0])
        if stage in ("deepseek_fix", "sonnet_fix", "merge_fix"):
            return self._fix(rec, number, pr, sha, stage.split("_", 1)[0])
        if stage in ("merge", "ready_to_merge"):
            return self._merge(rec, number, pr, sha)
        return self._block(rec, f"unknown stage {stage}", number)

    # -- public API ------------------------------------------------------
    def tick(self, numbers=None, max_steps=None):
        """Select ready-for-qa PRs (or the given numbers) and drive each until merged, blocked or waiting."""
        try:
            with _DrainLock(self.state_path, float(self.cfg.get("lock_stale_s") or 7200), self._t) as lock:
                self._lock = lock
                self.state = self._load()
                selected, skipped = self._select(numbers)
                limit = int(max_steps if max_steps is not None else (self.cfg.get("max_steps_per_tick") or 40))
                results = []
                for num in selected:
                    rec = self.state["prs"].get(str(num))
                    if rec is None:
                        continue
                    steps = []
                    for _ in range(max(1, limit)):
                        if rec["stage"] in ("done", "blocked"):
                            break
                        self._lock.refresh()
                        try:
                            ev = self._advance(rec, num)
                        except Exception as exc:
                            ev = self._block(rec, f"engine error: {type(exc).__name__}: {exc}", num)
                        steps.append(ev)
                        self._save()
                        if ev.get("event") in ("merged", "blocked", "closed") or ev.get("wait"):
                            break
                    results.append(self._summary(rec, steps))
                return {"ok": True, "updated_at": _drain_iso(self._t()), "prs": results, "skipped": skipped}
        except DrainLockBusy as exc:
            return {"ok": True, "busy": True, "detail": str(exc), "updated_at": _drain_iso(self._t()),
                    "prs": [], "skipped": []}
        finally:
            self._lock = None

    def drain(self, number, max_steps=60):
        """Drive one PR through the whole chain; returns its record."""
        res = self.tick(numbers=[int(number)], max_steps=max_steps)
        rec = self.state["prs"].get(str(int(number)))
        return rec, res

    def status(self):
        state = self._load()
        return {
            "ok": True,
            "updated_at": state.get("updated_at"),
            "prs": [self._summary(rec) for _, rec in sorted(state["prs"].items(), key=lambda kv: int(kv[0]))],
        }

    def reset(self, number):
        key = str(int(number))
        try:
            lock = _DrainLock(self.state_path, float(self.cfg.get("lock_stale_s") or 7200), self._t)
            with lock:
                state = self._load()
                rec = state["prs"].get(key)
                if rec is None:
                    raise DrainStateError(f"PR {key} is not in drain state")
                rec["stage"] = "deepseek_review"
                rec["status"] = "pending"
                rec["blocked_reason"] = None
                rec["sigs"] = {}
                rec["verdicts"] = {"deepseek": None, "sonnet": None}
                rec["notes"] = {}
                rec["review_attempts"] = {"deepseek": 0, "sonnet": 0}
                rec["fix_rounds"] = {"deepseek": 0, "sonnet": 0, "merge": 0}
                rec["fix_attempts"] = {"deepseek": 0, "sonnet": 0, "merge": 0}
                rec["merge_attempts"] = 0
                rec["transient_errors"] = 0
                # HARD RULE: a PR that once had a merge conflict keeps conflict_confirm
                # through reset(). Only a confirmed merge clears it, so reset() can
                # never turn a conflict PR into an ordinary "yes N" merge.
                self.state = state
                self._history(rec, "manual_reset", rec.get("head_sha") or "")
                self._save()
                return {"ok": True, "pr": self._summary(rec)}
        except DrainLockBusy as exc:
            # A busy lock is a normal condition, not a crash: report it as JSON.
            return {"ok": False, "busy": True, "pr": key, "error": str(exc)}


def drain_ready_for_qa(state_path, adapters, config=None, numbers=None, now=None, max_steps=None):
    """One call entry point for the workflow: tick the ready-for-qa drain."""
    engine = ReadyForQaDrain(state_path, adapters, config, now=now)
    return engine.tick(numbers=numbers, max_steps=max_steps)
