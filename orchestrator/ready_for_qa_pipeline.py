#!/usr/bin/env python3
"""Ready-for-qa automatic review-to-merge pipeline.

When a work piece reaches ready-for-qa its PR must move with no human step:

    ready-for-qa
        -> DeepSeek 1214 review on the head SHA
        -> Sonnet 5.6 review on the SAME head SHA (only after DeepSeek PASS)
        -> merge when BOTH reviews PASS with a valid signature on that head SHA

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
- Merge needs no Boss OK: the two valid PASS signatures are the gate.

Python is a deliberate exception to the Rust default: this is git/gh JSON and
review-signature text glue beside workflow_auto.py, with no service or speed need.
"""
from __future__ import annotations

import re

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
_TIME = re.compile(r"(\d{4})-(\d{1,2})-(\d{1,2})[ T](\d{1,2}):(\d{2})")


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
    if not _TIME.search(str(sig.get("date") or "")):
        return "signature has no Pacific date/time"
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
    m = _TIME.search(str((_as_sig(sig) or {}).get("date") or ""))
    if not m:
        return None
    return tuple(int(x) for x in m.groups())


def order_problem(ds_sig, sn_sig):
    """None when DeepSeek reviewed before (or at the same time as) Sonnet, else the reason."""
    dt, st = _sig_time(ds_sig), _sig_time(sn_sig)
    if dt is None or st is None:
        return "signature has no Pacific date/time"
    if st < dt:
        return "review order violation: Sonnet 5.6 is earlier than DeepSeek 1214"
    return None


def merge_conflict(pr):
    """True when the PR conflicts with main (mergeable false, DIRTY/CONFLICTING, conflict flag)."""
    if not isinstance(pr, dict):
        return False
    for key in ("has_conflicts", "hasConflicts", "conflict", "conflicting"):
        if pr.get(key) is True:
            return True
    mergeable = pr.get("mergeable")
    if mergeable is False or str(mergeable).strip().upper() == "CONFLICTING":
        return True
    for key in ("mergeStateStatus", "merge_state_status", "merge_state", "mergeStatus"):
        if str(pr.get(key) or "").strip().upper() in ("DIRTY", "CONFLICTING"):
            return True
    return False


def _checks_green(checks):
    if not checks:
        return False
    for c in checks:
        if not isinstance(c, dict):
            return False
        if str(c.get("conclusion") or "").upper() not in ("SUCCESS", "SKIPPED", "NEUTRAL"):
            return False
    return True


def evaluate(piece, pr, signatures, checks=None, cfg=None):
    """Decide the next automatic step for one ready-for-qa piece and its PR.

    Returns a dict with at least: action, merge (bool), reason, head_sha, report (bool).
    Actions: "wait", "run_review" (reviewer deepseek|sonnet), "send_back",
    "hold_conflict", "hold_invalid_signature", "merge", "done".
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
    if base and str(base).lower() != "main":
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

    # 3. Both valid PASS signatures on the same head SHA: checks then merge.
    if cfg.get("require_checks", True) and not _checks_green(checks):
        result["action"] = "wait"
        result["reason"] = "checks not green"
        return result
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
                  "hold_invalid_signature": "signature_hold", "merge": "merged"}.get(decision.get("action"), "wait"),
        "pr": (pr or {}).get("number", (piece or {}).get("pr_number")),
        "head_sha": decision.get("head_sha"),
        "action": decision.get("action"),
        "reviewer": decision.get("reviewer"),
        "reason": decision.get("reason"),
    }


def run_tick(items, signatures, ops, checks_for=None, cfg=None, report=None):
    """Advance ready-for-qa pieces: review gate decision, auto merge, hold report. Never raises."""
    out = {"merged": [], "review": [], "sent_back": [], "held": []}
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
            decision = evaluate(piece, pr, signatures, checks, cfg)
            action = decision["action"]
            if action == "merge":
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
            out["held"].append({"pr": number, "action": "error", "reason": f"{type(exc).__name__}: {exc}"})
    return out

def drive(piece, pr, signatures, ops, checks_for=None, cfg=None, log=None, max_steps=20):
    """Run the automatic ready-for-qa chain with real ops until merge or hold.

    No human step: DeepSeek 1214 review, then Sonnet 5.6 review on the same head SHA,
    then the merge gate. A FAIL verdict or a merge conflict calls ops.fix, takes the
    new head SHA and re-enters at DeepSeek. Review launches return the new signature
    (dict or signature text) or None when the review has not finished yet.

    ops: .review(number, sha, reviewer), .fix(number, sha, findings), .merge(number, sha),
         optional .get_pr(number), optional .conflict_reason(number, sha).
    Returns {"status": ..., "steps": [...], "history": [...], "head_sha": ..., "merged": bool}.
    """
    cfg = cfg or {}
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
        if action == "merge":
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
