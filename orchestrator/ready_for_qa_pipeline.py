#!/usr/bin/env python3
"""Ready-for-qa automatic review-to-merge pipeline.

When a work piece reaches ready-for-qa its PR moves automatically through both reviews, then stops for Boss's merge approval:

    ready-for-qa
        -> DeepSeek 1214 review on the head SHA
        -> Sonnet 5.6 review on the SAME head SHA (only after DeepSeek PASS)
        -> ready-for-approval when BOTH reviews PASS with a valid signature on that head SHA
        -> merge only after Boss's explicit merge approval (boss_ok + boss_ok_sha) on that SHA

Rules enforced here:
- DeepSeek 1214 runs first, Sonnet 5.6 second; the recorded Pacific times must be
  in that order and both signatures must name the same head SHA.
- A signature is valid only when every field is filled (no placeholders), the
  reviewer and model match the slot, the verdict is PASS, and the commit is the
  current head SHA. A missing, incomplete, stale, wrong-model or out-of-order
  signature never merges.
- A PR in conflict (mergeable false / DIRTY / CONFLICTING / conflict flag) is
  sent back to fix and then re-reviewed, never merged while conflicting, even
  when both reviews passed.
- A FAIL verdict sends the piece back to the fix stage; the chain re-enters at
  DeepSeek on the new head SHA.
- A dual PASS is never merged automatically: it becomes ready-for-approval, saves one
  approval row per (PR, head SHA) in the approval store (ApprovalStore, a JSON file when a
  path is given), reports approval_needed once per row, and merges only after Boss's
  explicit merge approval naming the reviewed head SHA. Boss's approval is read from the
  approval store in evaluate and again from the fresh PR re-fetch right before merging.
  GitHub comments and PR bodies never grant approval: the agents run gh as the same
  GitHub account (SkyLanter), so a comment route would let any agent approve its own
  merge. Boss's approval reaches the store only through ApprovalStore.record_boss_approval,
  called by Boss's own approval step or the module CLI (python ready_for_qa_pipeline.py
  approve --store <path> --pr <n> --sha <full head sha>).
- baseRefName must be exactly "main"; a missing or different base is held and reported.
- mergeable must be exactly "MERGEABLE" and mergeStateStatus must be a known non-conflict
  value; anything else (FALSE, CONFLICTING, UNKNOWN, missing, unexpected) never reaches
  approval or merge. The PR is re-fetched right before merging and the merge is refused
  when the head SHA no longer equals the reviewed SHA.
- Reviewer and model must not carry banned tokens (uncensored, abliterated, heretic,
  nebius, omh-heretic).
- Signature dates need an explicit PT marker or a parseable timezone; they are validated
  and normalized to Pacific time before any order comparison.

Python is a deliberate exception to the Rust default: this is git/gh JSON and
review-signature text glue beside workflow_auto.py, with no service or speed need.
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

try:
    import workflow_auto as wf
except ImportError:  # package import
    from . import workflow_auto as wf

REVIEWER_ORDER = ("deepseek", "sonnet")
SLOT_LABELS = {"deepseek": "DeepSeek 1214", "sonnet": "Sonnet 5.6"}
REQUIRED_FIELDS = ("reviewer", "model", "date", "verdict", "signed_off", "commit")

# Model identity per slot. Sonnet must be Sonnet 5.6 (never Opus, never another version).
_DEEPSEEK_MODEL = re.compile(r"deepseek.*1214|1214.*deepseek", re.I)
_SONNET_MODEL = re.compile(r"sonnet.*5[.-]?6|5[.-]?6.*sonnet", re.I)
_OPUS = re.compile(r"opus", re.I)
_BANNED = re.compile(r"uncensored|abliterated|heretic|nebius|omh-heretic", re.I)
_DATE_RE = re.compile(
    r"(?P<y>\d{4})-(?P<mo>\d{1,2})-(?P<d>\d{1,2})[ T](?P<h>\d{1,2}):(?P<mi>\d{2})(?::(?P<s>\d{2}))?"
    r"\s*(?:(?P<zone>PT|PST|PDT|UTC|GMT|Z)|(?P<sign>[+-])(?P<oh>\d{2}):?(?P<om>\d{2}))", re.I)


def _pt_zone():
    """Pacific timezone; falls back to PST (UTC-8) when tzdata is unavailable."""
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo("America/Los_Angeles")
    except Exception:
        from datetime import timedelta, timezone
        return timezone(timedelta(hours=-8))


def parse_pt_time(value):
    """Parse a signature date with an explicit PT marker or timezone into Pacific time.

    Returns an aware datetime normalized to Pacific time, or None when the text is
    malformed, has no timezone marker, or names an impossible calendar date/time.
    """
    import datetime as _dt
    text = str(value or "").strip()
    if not text:
        return None
    m = _DATE_RE.fullmatch(text)
    if not m:
        return None
    try:
        base = _dt.datetime(int(m.group("y")), int(m.group("mo")), int(m.group("d")),
                            int(m.group("h")), int(m.group("mi")), int(m.group("s") or 0))
    except ValueError:
        return None
    zone = (m.group("zone") or "").upper()
    if zone == "PT":
        tz = _pt_zone()
    elif zone == "PST":
        tz = _dt.timezone(_dt.timedelta(hours=-8))
    elif zone == "PDT":
        tz = _dt.timezone(_dt.timedelta(hours=-7))
    elif zone in ("UTC", "GMT", "Z"):
        tz = _dt.timezone.utc
    else:
        try:
            oh, om = int(m.group("oh")), int(m.group("om"))
        except (TypeError, ValueError):
            return None
        if oh > 14 or om > 59:
            return None
        offset = _dt.timedelta(hours=oh, minutes=om)
        if m.group("sign") == "-":
            offset = -offset
        tz = _dt.timezone(offset)
    try:
        return base.replace(tzinfo=tz).astimezone(_pt_zone())
    except Exception:
        return None


def banned_token(sig):
    """Reason when the reviewer or model carries a banned variant token, else None."""
    if not isinstance(sig, dict):
        return None
    for field in ("reviewer", "model"):
        text = str(sig.get(field) or "")
        m = _BANNED.search(text)
        if m:
            return f"banned token {m.group(0).lower()} in {field}"
    return None


def is_ready_for_qa(piece):
    """True when a piece/job has reached ready-for-qa (or carries the explicit flag)."""
    if not isinstance(piece, dict):
        return False
    if piece.get("ready_for_qa") is True:
        return True
    state = str(piece.get("piece_state") or piece.get("job_state") or piece.get("state") or "").strip().lower()
    if state == "ready-for-qa":
        return True
    labels = piece.get("labels")
    if isinstance(labels, str):
        labels = [x.strip().lower() for x in labels.split(",")]
    if isinstance(labels, list) and "ready-for-qa" in [str(x).strip().lower() for x in labels]:
        return True
    return False


def _as_sig(value):
    """Normalize a signature dict or text into workflow_auto's parsed fields."""
    if value is None:
        return None
    if isinstance(value, str):
        parsed = wf.parse_signature(value)
        return parsed or None
    if isinstance(value, dict):
        if any(k in value for k in REQUIRED_FIELDS):
            return value
        # a nested dict (for example {"deepseek": {...}}) is not one signature
        for k in REQUIRED_FIELDS:
            if k in value:
                return value
    return None


def signatures_for(signatures, number):
    """Return {"deepseek": sig, "sonnet": sig} for a PR from a state mapping.

    Accepts:
      {"12": {"deepseek": {...}|text, "sonnet": {...}|text}}
      {"12": [sig, sig]}
      {"12": sig_or_text}   (single signature: assigned by reviewer identity)
    """
    if not isinstance(signatures, dict):
        return {}
    raw = signatures.get(str(number))
    if raw is None:
        raw = signatures.get(number)
    if raw is None:
        return {}
    out = {}
    if isinstance(raw, dict) and ("deepseek" in raw or "sonnet" in raw):
        for rv in REVIEWER_ORDER:
            if raw.get(rv) is not None:
                out[rv] = raw.get(rv)
        return out
    if isinstance(raw, list):
        values = raw
    else:
        values = [raw]
    for val in values:
        sig = _as_sig(val)
        if not isinstance(sig, dict):
            continue
        rv = _which_slot(sig)
        if rv and rv not in out:
            out[rv] = sig
    return out


def _which_slot(sig):
    """Reviewer slot a signature claims by reviewer/model text, or None."""
    if not isinstance(sig, dict):
        return None
    who = f"{sig.get('reviewer', '')} {sig.get('model', '')} {sig.get('signed_off', '')}".lower()
    if "deepseek" in who or "1214" in who:
        return "deepseek"
    if "sonnet" in who:
        return "sonnet"
    return None


def signature_problem(sig, sha, reviewer):
    """None when this signature is a valid PASS for the slot on this head SHA, else the reason."""
    sig = _as_sig(sig)
    if not isinstance(sig, dict) or not any(wf._ok(sig.get(k)) for k in REQUIRED_FIELDS):
        return "missing signature"
    for k in REQUIRED_FIELDS:
        if not wf._ok(sig.get(k)):
            return "incomplete signature"
    banned = banned_token(sig)
    if banned:
        return banned
    who = str(sig.get("reviewer") or "")
    model = str(sig.get("model") or "")
    label = SLOT_LABELS.get(reviewer, reviewer)
    if reviewer == "deepseek":
        if "deepseek" not in who.lower() or not _DEEPSEEK_MODEL.search(model):
            return f"wrong reviewer for {label} slot"
    elif reviewer == "sonnet":
        if _OPUS.search(who) or _OPUS.search(model):
            return f"wrong reviewer for {label} slot"
        if "sonnet" not in who.lower() or not _SONNET_MODEL.search(model) or _OPUS.search(model):
            return f"wrong reviewer for {label} slot"
    else:
        return "unknown reviewer slot"
    if parse_pt_time(sig.get("date")) is None:
        return "signature has no valid Pacific date/time"
    head = str(sha or "").strip().lower()
    commit = str(sig.get("commit") or "").strip().lower()
    if len(commit) < 7 or not (head.startswith(commit) or commit.startswith(head)):
        return "stale signature: commit does not match head sha"
    verdict = str(sig.get("verdict") or "").strip().upper()
    if verdict != "PASS":
        return f"verdict {verdict or 'missing'} is not PASS"
    return None


def verdict_at_head(sig, sha, reviewer):
    """'pass' or 'fail' for a valid signature at this head SHA, else None."""
    sig = _as_sig(sig)
    if not isinstance(sig, dict):
        return None
    if not all(wf._ok(sig.get(k)) for k in REQUIRED_FIELDS):
        return None
    if banned_token(sig):
        return None
    if parse_pt_time(sig.get("date")) is None:
        return None
    head = str(sha or "").strip().lower()
    commit = str(sig.get("commit") or "").strip().lower()
    if len(commit) < 7 or not (head.startswith(commit) or commit.startswith(head)):
        return None
    if reviewer == "deepseek":
        who = f"{sig.get('reviewer', '')} {sig.get('model', '')}".lower()
        if "deepseek" not in who or not _DEEPSEEK_MODEL.search(str(sig.get("model") or "")):
            return None
    elif reviewer == "sonnet":
        who = f"{sig.get('reviewer', '')} {sig.get('model', '')}"
        if _OPUS.search(who) or "sonnet" not in who.lower() or not _SONNET_MODEL.search(str(sig.get("model") or "")):
            return None
    verdict = str(sig.get("verdict") or "").strip().upper()
    if verdict == "PASS":
        return "pass"
    if verdict.startswith("FAIL"):
        return "fail"
    return None


def _sig_time(sig):
    return parse_pt_time((_as_sig(sig) or {}).get("date"))


def order_problem(ds_sig, sn_sig):
    """None when DeepSeek reviewed before (or at the same time as) Sonnet, else the reason."""
    dt, st = _sig_time(ds_sig), _sig_time(sn_sig)
    if dt is None or st is None:
        return "signature has no Pacific date/time"
    if st < dt:
        return "review order violation: Sonnet 5.6 is earlier than DeepSeek 1214"
    return None


def merge_conflict(pr):
    """True when the PR conflicts with main (mergeable false/string FALSE, DIRTY/CONFLICTING, conflict flag)."""
    if not isinstance(pr, dict):
        return False
    for key in ("has_conflicts", "hasConflicts", "conflict", "conflicting"):
        if pr.get(key) is True:
            return True
    mergeable = pr.get("mergeable")
    if mergeable is False or str(mergeable if mergeable is not None else "").strip().upper() in ("CONFLICTING", "FALSE"):
        return True
    for key in ("mergeStateStatus", "merge_state_status", "merge_state", "mergeStatus"):
        if str(pr.get(key) or "").strip().upper() in ("DIRTY", "CONFLICTING"):
            return True
    return False


KNOWN_MERGE_STATES = ("CLEAN", "HAS_HOOKS", "UNSTABLE", "BEHIND", "BLOCKED")


def merge_state_problem(pr):
    """Reason to wait when mergeability is not exactly MERGEABLE with a known mergeStateStatus.

    mergeable must be the exact string "MERGEABLE" (no case fold: "mergeable", FALSE,
    CONFLICTING, UNKNOWN, True, missing and anything unexpected all wait) and
    mergeStateStatus must be one of the known non-conflict GitHub states; every other
    value (DIRTY, CONFLICTING, DRAFT, UNKNOWN, missing, unexpected) waits. Conflicts
    are routed first by merge_conflict.
    """
    if not isinstance(pr, dict):
        return "merge state unknown"
    raw_mergeable = pr.get("mergeable")
    mergeable = raw_mergeable.strip() if isinstance(raw_mergeable, str) else ""
    if mergeable != "MERGEABLE":
        return "mergeable is %s" % (mergeable or "unknown")
    state = None
    for key in ("mergeStateStatus", "merge_state_status", "merge_state", "mergeStatus"):
        if pr.get(key) is not None:
            raw_state = pr.get(key)
            state = raw_state.strip() if isinstance(raw_state, str) else str(raw_state)
            break
    if not state or state == "UNKNOWN":
        return "merge state unknown"
    if state not in KNOWN_MERGE_STATES:
        return "merge state is %s" % state
    return None


APPROVAL_SCHEMA = "hermes-merge-approvals/1"


class ApprovalStore:
    """Approval row store for merge approvals (one row per kind + PR + head SHA).

    File backed JSON when given a path, in memory otherwise. record_pending adds a row
    only once and returns (row, created). record_boss_approval marks that row approved.
    is_approved(pr, sha) is True only for an approved row naming that PR and head SHA.
    """

    def __init__(self, path=None):
        self.path = Path(path) if path else None
        self.rows = []
        self._load()

    def _load(self):
        if self.path is None or not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if isinstance(data, dict) and isinstance(data.get("rows"), list):
            self.rows = [r for r in data["rows"] if isinstance(r, dict)]

    def save(self):
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"schema": APPROVAL_SCHEMA, "rows": self.rows}
        fd, tmp = tempfile.mkstemp(dir=str(self.path.parent), prefix=self.path.name + ".", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, indent=2, sort_keys=False)
            os.replace(tmp, self.path)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    @staticmethod
    def _key(pr_number, sha):
        return str(pr_number), str(sha or "").strip().lower()

    def find(self, pr_number, sha, kind="merge_approval"):
        num, head = self._key(pr_number, sha)
        for row in self.rows:
            if (row.get("kind") == kind and str(row.get("pr")) == num
                    and str(row.get("head_sha") or "").strip().lower() == head):
                return row
        return None

    def record_pending(self, row):
        """Save one pending approval row per (kind, pr, head_sha); return (row, created)."""
        row = dict(row or {})
        existing = self.find(row.get("pr"), row.get("head_sha"), row.get("kind") or "merge_approval")
        if existing is not None:
            return existing, False
        new_row = {
            "kind": row.get("kind") or "merge_approval",
            "status": row.get("status") or "pending_boss_approval",
            "pr": row.get("pr"),
            "head_sha": row.get("head_sha"),
            "reason": row.get("reason") or "both reviews PASS; waiting for Boss merge approval",
            "boss_ok": False,
            "reported": False,
            "at": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
        }
        self.rows.append(new_row)
        self.save()
        return new_row, True

    def mark_reported(self, row):
        if isinstance(row, dict):
            row["reported"] = True
            self.save()

    def record_boss_approval(self, pr_number, sha, source="boss_approval"):
        """Mark (or create) the approval row for this PR and head SHA as Boss approved."""
        row = self.find(pr_number, sha)
        if row is not None and row.get("boss_ok") is True and row.get("status") == "boss_approved":
            return row  # already approved: keep the first approval source
        if row is None:
            row, _created = self.record_pending({
                "kind": "merge_approval", "pr": pr_number, "head_sha": str(sha or "").strip(),
                "reason": "Boss merge approval on head sha"})
        row["status"] = "boss_approved"
        row["boss_ok"] = True
        row["approval_source"] = str(source or "boss_approval")
        row["approved_at"] = _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")
        self.save()
        return row

    def is_approved(self, pr_number, sha):
        row = self.find(pr_number, sha)
        return bool(row and row.get("boss_ok") is True and row.get("status") == "boss_approved")


def _approval_store(cfg=None, ops=None):
    """ApprovalStore from cfg['approval_store'] or ops.approval_store (object or path), else None."""
    for source in (cfg or {}, ops):
        val = None
        if isinstance(source, dict):
            val = source.get("approval_store")
        else:
            val = getattr(source, "approval_store", None)
        if val is None:
            continue
        if isinstance(val, ApprovalStore):
            return val
        if isinstance(val, (str, Path)):
            return ApprovalStore(val)
    return None


def boss_approved(pr, sha, store=None):
    """True only when Boss explicitly approved merging this exact head SHA.

    Reads boss_ok/boss_ok_sha on the PR and, when an ApprovalStore is given, an approved
    row for this PR number and head SHA in that store.
    """
    if not isinstance(pr, dict):
        return False
    head = str(sha or "").strip().lower()
    if not head:
        return False
    if (pr.get("boss_ok") is True
            and str(pr.get("boss_ok_sha") or "").strip().lower() == head):
        return True
    if store is not None:
        number = pr.get("number")
        if number is not None and store.is_approved(number, head):
            return True
    return False


def approval_row(piece, pr, decision=None):
    """Approval row recorded when both reviews PASS and Boss approval is pending."""
    decision = decision or {}
    return {
        "kind": "merge_approval",
        "status": "pending_boss_approval",
        "pr": (pr or {}).get("number", (piece or {}).get("pr_number")),
        "head_sha": decision.get("head_sha") or str((pr or {}).get("headRefOid") or "").strip(),
        "reason": "both reviews PASS; waiting for Boss merge approval",
        "boss_ok": False,
    }


def _premerge_problem(ops, number, pr, sha, store=None):
    """Re-fetch the PR right before merging; return a hold reason or None when safe."""
    getter = getattr(ops, "get_pr", None)
    if not callable(getter):
        return "cannot re-fetch PR before merge"
    try:
        fresh = getter(number) or {}
    except Exception as exc:
        return "pre-merge PR fetch failed: %s: %s" % (type(exc).__name__, exc)
    if not isinstance(fresh, dict):
        return "pre-merge PR fetch returned no PR"
    view = dict(pr or {})
    # The fresh read is the only authority for safety fields; never inherit a stale
    # boss_ok, base, sha or merge state from the pre-merge PR record.
    for key in ("headRefOid", "baseRefName", "mergeable", "mergeStateStatus", "state",
                "isDraft", "merged", "mergedAt", "boss_ok", "boss_ok_sha"):
        if key not in fresh:
            view.pop(key, None)
    view.update(fresh)
    if str(view.get("state") or "OPEN").upper() == "MERGED" or view.get("merged"):
        return "PR already merged"
    fresh_sha = str(view.get("headRefOid") or "").strip().lower()
    if not fresh_sha or fresh_sha != str(sha or "").strip().lower():
        return "head sha changed before merge"
    if str(view.get("baseRefName") or "") != "main":
        return "PR base is not main"
    if merge_conflict(view):
        return "merge conflict"
    state = merge_state_problem(view)
    if state:
        return state
    if not boss_approved(view, sha, store):
        return "Boss merge approval missing"
    if store is not None:
        store.record_boss_approval(number, sha, source="premerge_boss_ok")
    return None


def _checks_green(checks):
    if not checks:
        return False
    for c in checks:
        if not isinstance(c, dict):
            return False
        if str(c.get("conclusion") or "").upper() not in ("SUCCESS", "SKIPPED", "NEUTRAL"):
            return False
    return True


def _gh(args, timeout=90):
    """Run the gh CLI and return stdout; raise RuntimeError on any failure."""
    try:
        proc = subprocess.run(["gh", *args], capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError("gh %s failed: %s" % (" ".join(args[:3]), exc)) from exc
    if proc.returncode != 0:
        raise RuntimeError("gh %s failed (%d): %s" % (" ".join(args[:3]), proc.returncode,
                                                      (proc.stderr or "").strip()[:300]))
    return proc.stdout or ""


def normalize_github_pr(raw):
    """Turn raw gh pr view JSON into the PR record the pipeline uses.

    GitHub never returns boss_ok fields, and no GitHub comment or PR body can grant
    approval: the agents run gh as the same account (SkyLanter), so a comment route
    would let any agent approve its own merge. boss_ok is always False here; Boss's
    approval is read only from the approval store (ApprovalStore) or an explicit
    boss_ok record passed in by the caller.
    """
    raw = raw if isinstance(raw, dict) else {}
    merge_commit = raw.get("mergeCommit")
    merge_sha = str(merge_commit.get("oid") or "") if isinstance(merge_commit, dict) else ""
    return {
        "number": raw.get("number"),
        "state": raw.get("state") or "OPEN",
        "isDraft": bool(raw.get("isDraft")),
        "headRefOid": raw.get("headRefOid") or "",
        "baseRefName": raw.get("baseRefName"),
        "mergeable": raw.get("mergeable"),
        "mergeStateStatus": raw.get("mergeStateStatus"),
        "merged": bool(raw.get("mergedAt")),
        "mergedAt": raw.get("mergedAt"),
        "mergeCommit": merge_sha,
        "body": str(raw.get("body") or "")[:4000],
        "boss_ok": False,
        "boss_ok_sha": "",
        "boss_source": "",
    }


GH_PR_FIELDS = ("number,state,isDraft,headRefOid,baseRefName,mergeable,mergeStateStatus,"
                "mergedAt,mergeCommit,body,author,comments")


class GitHubOps:
    """Real gh CLI adapter for the ready-for-qa pipeline.

    get_pr asks gh for baseRefName, mergeable, mergeStateStatus and headRefOid along with
    the body, author and comments; comments and body never grant approval (see
    normalize_github_pr), so Boss's approval comes only from approval_store. merge passes
    --match-head-commit so GitHub refuses the merge when the head moved, then re-reads
    the PR to confirm it is MERGED.
    """

    def __init__(self, repo, approval_store=None):
        self.repo = str(repo or "")
        self.approval_store = approval_store

    def get_pr(self, number):
        out = _gh(["pr", "view", str(number), "--repo", self.repo, "--json", GH_PR_FIELDS])
        try:
            raw = json.loads(out)
        except ValueError as exc:
            raise RuntimeError("gh pr view returned invalid JSON") from exc
        return normalize_github_pr(raw)

    def merge(self, number, sha):
        _gh(["pr", "merge", str(number), "--repo", self.repo, "--squash",
             "--match-head-commit", str(sha)])
        after = self.get_pr(number)
        return {"merged": bool(after.get("merged")),
                "merged_sha": after.get("mergeCommit") or ""}


def evaluate(piece, pr, signatures, checks=None, cfg=None):
    """Decide the next automatic step for one ready-for-qa piece and its PR.

    Returns a dict with at least: action, merge (bool), reason, head_sha, report (bool).
    Actions: "wait", "run_review" (reviewer deepseek|sonnet), "send_back",
    "hold_conflict", "hold_invalid_signature", "ready_for_approval", "merge", "done".
    """
    cfg = cfg or {}
    piece = piece if isinstance(piece, dict) else {}
    pr = pr if isinstance(pr, dict) else {}
    result = {"action": "wait", "merge": False, "reason": None, "head_sha": str(pr.get("headRefOid") or "").strip(),
              "report": False, "reviewer": None}
    if not is_ready_for_qa(piece):
        result["reason"] = "piece not ready-for-qa"
        return result
    number = pr.get("number", piece.get("pr_number") or piece.get("number"))
    state = str(pr.get("state") or "OPEN").upper()
    if state == "MERGED" or pr.get("merged") or pr.get("mergedAt"):
        result["action"] = "done"
        result["reason"] = "already merged"
        return result
    if state != "OPEN":
        result["action"] = "wait"
        result["reason"] = "PR not open"
        return result
    if pr.get("isDraft"):
        result["action"] = "wait"
        result["reason"] = "draft"
        return result
    base = pr.get("baseRefName")
    if str(base if base is not None else "") != "main":
        result["action"] = "hold_invalid_signature"
        result["reason"] = "PR base is not main"
        result["report"] = True
        return result
    sha = result["head_sha"]
    if not sha:
        result["action"] = "wait"
        result["reason"] = "head sha missing"
        return result
    if merge_conflict(pr):
        # A merge conflict routes the piece back to fix, then re-review, with no human step.
        result["action"] = "send_back"
        result["reason"] = "merge conflict"
        result["report"] = True
        return result
    state_problem = merge_state_problem(pr)
    if state_problem:
        # Mergeability not computed yet: wait instead of assuming no conflict.
        result["action"] = "wait"
        result["reason"] = state_problem
        return result
    sigs = signatures_for(signatures or {}, number)

    # 1. DeepSeek 1214 first, on the head SHA.
    ds_problem = signature_problem(sigs.get("deepseek"), sha, "deepseek")
    ds_verdict = verdict_at_head(sigs.get("deepseek"), sha, "deepseek")
    if ds_verdict == "fail":
        result["action"] = "send_back"
        result["reviewer"] = "deepseek"
        result["reason"] = "deepseek fail on head sha"
        result["report"] = True
        return result
    if ds_problem:
        result["action"] = "run_review"
        result["reviewer"] = "deepseek"
        result["reason"] = f"deepseek: {ds_problem}"
        return result

    # 2. Sonnet 5.6 second, only after a valid DeepSeek PASS on the same SHA.
    sn_problem = signature_problem(sigs.get("sonnet"), sha, "sonnet")
    sn_verdict = verdict_at_head(sigs.get("sonnet"), sha, "sonnet")
    if sn_verdict == "fail":
        result["action"] = "send_back"
        result["reviewer"] = "sonnet"
        result["reason"] = "sonnet fail on head sha"
        result["report"] = True
        return result
    if sn_problem:
        result["action"] = "run_review"
        result["reviewer"] = "sonnet"
        result["reason"] = f"sonnet: {sn_problem}"
        return result
    order = order_problem(sigs.get("deepseek"), sigs.get("sonnet"))
    if order:
        result["action"] = "hold_invalid_signature"
        result["reason"] = order
        result["report"] = True
        return result

    # 3. Both valid PASS signatures on the same head SHA: checks then Boss approval.
    if cfg.get("require_checks", True) and not _checks_green(checks):
        result["action"] = "wait"
        result["reason"] = "checks not green"
        return result
    store = _approval_store(cfg)
    if not boss_approved(pr, sha, store):
        # Dual PASS is ready-for-approval only; merge waits for Boss's explicit OK.
        result["action"] = "ready_for_approval"
        result["merge"] = False
        result["reason"] = "awaiting Boss merge approval"
        result["report"] = True
        result["approval"] = approval_row(piece, pr, result)
        if store is not None:
            result["approval"], result["approval_new"] = store.record_pending(result["approval"])
        return result
    if store is not None:
        store.record_boss_approval(number, sha, source="boss_approval")
    result["action"] = "merge"
    result["merge"] = True
    result["reason"] = None
    return result


def merge_check(pr, signatures, checks=None, cfg=None):
    """(allowed, reason) for the merge gate alone (no piece state needed)."""
    piece = {"ready_for_qa": True}
    res = evaluate(piece, pr, signatures, checks, cfg)
    return bool(res["merge"]), res["reason"]


def report_payload(piece, pr, decision):
    """Plain JSON payload for a held, failed or merged piece report."""
    return {
        "event": {"send_back": "review_failed", "hold_conflict": "conflict_hold",
                  "hold_invalid_signature": "signature_hold", "merge": "merged",
                  "ready_for_approval": "approval_needed",
                  "error": "pipeline_error"}.get(decision.get("action"), "wait"),
        "pr": (pr or {}).get("number", (piece or {}).get("pr_number")),
        "head_sha": decision.get("head_sha"),
        "action": decision.get("action"),
        "reviewer": decision.get("reviewer"),
        "reason": decision.get("reason"),
    }


def run_tick(items, signatures, ops, checks_for=None, cfg=None, report=None):
    """Advance ready-for-qa pieces: review gate decision, auto merge, hold report. Never raises."""
    out = {"merged": [], "review": [], "sent_back": [], "held": [], "approvals": []}
    for item in items or []:
        if not isinstance(item, dict):
            continue
        piece, pr = item.get("piece") or {}, item.get("pr") or {}
        number = pr.get("number", piece.get("pr_number"))
        sha = str(pr.get("headRefOid") or "").strip()
        try:
            checks = None
            if checks_for and number is not None:
                checks = checks_for(number, sha)
            store = _approval_store(cfg, ops)
            eval_cfg = cfg
            if store is not None:
                eval_cfg = dict(cfg or {}, approval_store=store)
            decision = evaluate(piece, pr, signatures, checks, eval_cfg)
            action = decision["action"]
            if action == "merge":
                premerge = _premerge_problem(ops, number, pr, sha, store)
                if premerge:
                    decision = dict(decision, action="wait", merge=False, reason=premerge)
                    out["held"].append(report_payload(piece, pr, decision))
                    if report:
                        report(report_payload(piece, pr, decision))
                    continue
                try:
                    res = ops.merge(number, sha) or {}
                except Exception as exc:
                    res = {"merged": False, "error": f"{type(exc).__name__}: {exc}"}
                confirmed = bool(res.get("merged"))
                if confirmed and hasattr(ops, "get_pr"):
                    after = ops.get_pr(number) or {}
                    confirmed = bool(after.get("merged") or str(after.get("state") or "").upper() == "MERGED")
                if confirmed:
                    out["merged"].append(number)
                    if report:
                        report(report_payload(piece, pr, decision))
                else:
                    decision = dict(decision, action="wait", reason="merge not confirmed")
                    out["held"].append(report_payload(piece, pr, decision))
                    if report:
                        report(report_payload(piece, pr, decision))
            elif action == "ready_for_approval":
                row = decision.get("approval") or approval_row(piece, pr, decision)
                created = bool(decision.get("approval_new", True))
                if store is not None:
                    row, created_again = store.record_pending(row)
                    created = created or created_again
                if created:
                    out["approvals"].append(row)
                out["held"].append(report_payload(piece, pr, decision))
                if report and not row.get("reported"):
                    report(report_payload(piece, pr, decision))
                    if store is not None:
                        store.mark_reported(row)
            elif action == "run_review":
                out["review"].append({"pr": number, "reviewer": decision.get("reviewer"),
                                      "reason": decision.get("reason"), "head_sha": sha})
            elif action == "send_back":
                out["sent_back"].append(report_payload(piece, pr, decision))
                if report:
                    report(report_payload(piece, pr, decision))
            elif action in ("hold_conflict", "hold_invalid_signature"):
                out["held"].append(report_payload(piece, pr, decision))
                if report:
                    report(report_payload(piece, pr, decision))
        except Exception as exc:
            err = {"event": "pipeline_error", "pr": number, "head_sha": sha,
                   "action": "error", "reviewer": None,
                   "reason": f"{type(exc).__name__}: {exc}"}
            out["held"].append({"pr": number, "action": "error", "reason": err["reason"]})
            if report:
                report(err)
    return out

def drive(piece, pr, signatures, ops, checks_for=None, cfg=None, log=None, max_steps=20):
    """Run the automatic ready-for-qa chain with real ops until merge, hold or awaiting approval.

    DeepSeek 1214 review, then Sonnet 5.6 review on the same head SHA, then the merge gate.
    A dual PASS stops at ready-for-approval until Boss's approval is present. A FAIL verdict
    or a merge conflict calls ops.fix, takes the
    new head SHA and re-enters at DeepSeek. Review launches return the new signature
    (dict or signature text) or None when the review has not finished yet.

    ops: .review(number, sha, reviewer), .fix(number, sha, findings), .merge(number, sha),
         optional .get_pr(number), optional .conflict_reason(number, sha).
    Returns {"status": ..., "steps": [...], "history": [...], "head_sha": ..., "merged": bool}.
    """
    cfg = dict(cfg or {})
    store = _approval_store(cfg, ops)
    if store is not None:
        cfg["approval_store"] = store
    pr = dict(pr) if isinstance(pr, dict) else {}
    number = pr.get("number", piece.get("pr_number"))
    history = []
    steps = []
    merged_sha = None

    def emit(entry):
        steps.append(entry)
        line = "step %d: %s%s%s" % (
            len(steps), entry.get("action"),
            (" " + entry["reviewer"]) if entry.get("reviewer") else "",
            (" - " + str(entry["reason"])) if entry.get("reason") else "")
        history.append(line)
        if log:
            try:
                log(line)
            except Exception:
                pass

    for _ in range(max_steps):
        decision = evaluate(piece, pr, signatures, checks_for(number, str(pr.get("headRefOid") or ""))
                            if checks_for and number is not None else None, cfg)
        action = decision["action"]
        sha = decision.get("head_sha") or str(pr.get("headRefOid") or "")
        if action == "done":
            emit({"action": "done", "reason": decision.get("reason")})
            return {"status": "merged", "merged": True, "steps": steps, "history": history,
                    "head_sha": sha, "merged_sha": pr.get("mergeCommit") or pr.get("mergedAt")}
        if action == "wait":
            emit({"action": "wait", "reason": decision.get("reason"), "head_sha": sha})
            return {"status": "wait", "merged": False, "steps": steps, "history": history, "head_sha": sha}
        if action == "run_review":
            reviewer = decision.get("reviewer")
            emit({"action": "review", "reviewer": reviewer, "head_sha": sha, "reason": decision.get("reason")})
            sig = ops.review(number, sha, reviewer)
            if sig is None:
                return {"status": "wait", "merged": False, "steps": steps, "history": history, "head_sha": sha}
            sigs = signatures.setdefault(str(number), {}) if isinstance(signatures, dict) else {}
            if isinstance(signatures, dict) and str(number) in signatures and not isinstance(signatures[str(number)], dict):
                signatures[str(number)] = sigs = {}
            sigs[reviewer] = sig
            continue
        if action == "send_back":
            reason = decision.get("reason") or "review failed"
            emit({"action": "send_back", "reviewer": decision.get("reviewer"), "head_sha": sha, "reason": reason})
            new_sha = (ops.fix(number, sha, [reason]) or "").strip()
            if not new_sha or new_sha == sha:
                return {"status": "error", "merged": False, "steps": steps, "history": history,
                        "head_sha": sha, "reason": "fix produced no new head sha"}
            pr["headRefOid"] = new_sha
            signatures.pop(str(number), None)
            if hasattr(ops, "get_pr"):
                try:
                    fresh = ops.get_pr(number) or {}
                    if isinstance(fresh, dict):
                        pr.update(fresh)
                except Exception:
                    pass
            pr["headRefOid"] = new_sha
            pr["state"] = "OPEN"
            pr["merged"] = False
            emit({"action": "fix", "head_sha": new_sha, "reason": "new head %s" % new_sha[:12]})
            continue
        if action == "ready_for_approval":
            emit({"action": "ready_for_approval", "head_sha": sha, "reason": decision.get("reason")})
            row = decision.get("approval") or approval_row(piece, pr, decision)
            store = _approval_store(cfg)
            if store is not None:
                row, _created = store.record_pending(row)
            return {"status": "awaiting_approval", "merged": False, "steps": steps, "history": history,
                    "head_sha": sha, "reason": decision.get("reason"), "approval": row}
        if action == "merge":
            premerge = _premerge_problem(ops, number, pr, sha, _approval_store(cfg))
            if premerge:
                emit({"action": "hold", "head_sha": sha, "reason": premerge})
                return {"status": "held", "merged": False, "steps": steps, "history": history,
                        "head_sha": sha, "reason": premerge}
            emit({"action": "merge", "head_sha": sha})
            try:
                res = ops.merge(number, sha) or {}
            except Exception as exc:
                res = {"merged": False, "reason": "%s: %s" % (type(exc).__name__, exc)}
            confirmed = bool(res.get("merged"))
            if confirmed and hasattr(ops, "get_pr"):
                after = ops.get_pr(number) or {}
                confirmed = bool(after.get("merged") or str(after.get("state") or "").upper() == "MERGED")
            if confirmed:
                emit({"action": "merged", "head_sha": sha})
                return {"status": "merged", "merged": True, "steps": steps, "history": history,
                        "head_sha": sha, "merged_sha": res.get("merged_sha") or res.get("sha")}
            reason = str(res.get("reason") or "merge not confirmed")
            if "conflict" in reason.lower():
                emit({"action": "send_back", "head_sha": sha, "reason": reason})
                new_sha = (ops.fix(number, sha, [reason]) or "").strip()
                if not new_sha or new_sha == sha:
                    return {"status": "error", "merged": False, "steps": steps, "history": history,
                            "head_sha": sha, "reason": "conflict fix produced no new head sha"}
                pr["headRefOid"] = new_sha
                signatures.pop(str(number), None)
                if hasattr(ops, "get_pr"):
                    try:
                        fresh = ops.get_pr(number) or {}
                        if isinstance(fresh, dict):
                            pr.update(fresh)
                    except Exception:
                        pass
                pr["headRefOid"] = new_sha
                pr["state"] = "OPEN"
                pr["merged"] = False
                emit({"action": "fix", "head_sha": new_sha, "reason": "conflict fix new head %s" % new_sha[:12]})
                continue
            return {"status": "held", "merged": False, "steps": steps, "history": history,
                    "head_sha": sha, "reason": reason}
        if action in ("hold_conflict", "hold_invalid_signature"):
            emit({"action": action, "head_sha": sha, "reason": decision.get("reason")})
            return {"status": "held", "merged": False, "steps": steps, "history": history,
                    "head_sha": sha, "reason": decision.get("reason")}
        emit({"action": action, "head_sha": sha, "reason": decision.get("reason")})
        return {"status": "held", "merged": False, "steps": steps, "history": history,
                "head_sha": sha, "reason": decision.get("reason")}
    return {"status": "held", "merged": False, "steps": steps, "history": history,
            "head_sha": str(pr.get("headRefOid") or ""), "reason": "max steps reached"}


def approve_merge(store_path, pr_number, sha, source="boss_approval"):
    """Record Boss's explicit merge approval for one PR and full head SHA in the store.

    This is the only live path into the approval store: Boss's own approval step (or the
    CLI below) calls it after Boss names the exact head SHA. Agents and GitHub comments
    never call it and cannot approve a merge.
    """
    store = ApprovalStore(store_path)
    return store.record_boss_approval(pr_number, sha, source=source)


def main(argv=None):
    """CLI: python ready_for_qa_pipeline.py approve --store PATH --pr N --sha SHA."""
    import argparse
    parser = argparse.ArgumentParser(description="Ready-for-qa pipeline approval store")
    sub = parser.add_subparsers(dest="cmd", required=True)
    ap = sub.add_parser("approve", help="record Boss's merge approval for a PR head SHA")
    ap.add_argument("--store", required=True, help="path to the approval store JSON file")
    ap.add_argument("--pr", required=True, type=int, help="PR number")
    ap.add_argument("--sha", required=True, help="full 40 hex head SHA Boss approved")
    ap.add_argument("--source", default="boss_approval", help="approval source label")
    args = parser.parse_args(argv)
    if args.cmd == "approve":
        sha = str(args.sha or "").strip().lower()
        if not re.fullmatch(r"[0-9a-f]{40}", sha):
            parser.error("--sha must be a full 40 hex head SHA")
        row = approve_merge(args.store, args.pr, sha, source=args.source)
        print(json.dumps(row, sort_keys=True))
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
