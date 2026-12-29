#!/usr/bin/env python3
"""Automatic review chain for pieces that reach ready-for-qa.

Routing for one pull request, with no human step:

    1. Reviewer 1: deepseek-1214 (DeepSeek V4.1 Flash 1214) reviews the head SHA.
    2. On FAIL: send the PR back for a fix; the new head SHA restarts at step 1.
    3. On PASS: Reviewer 2: sonnet-5.6 (Sonnet 5.6) reviews the same head SHA.
    4. On FAIL: send the PR back; the new head SHA restarts at step 1.
    5. Both PASS on the same head SHA: check the review signature gate
       (reviewer, model+version, time PT, sha, verdict) and the conflict state,
       then merge with the head SHA pinned.

A conflicting PR is never merged: it goes back to be fixed. An unknown or
unreadable mergeable state also blocks the merge (fail closed).

Language note: Python on purpose (not Rust), because this module sits beside
the Python orchestrator (review_loop.py, review_loop_hook.py, workflow_auto.py)
and reuses their state and gh CLI calls. No new service is added.

Pure functions (parse_signature, signature_problems, conflict_reason, next_step)
take plain dicts so tests can drive every transition without GitHub.
"""
from __future__ import annotations

import datetime
import re
import time

# The fixed review chain: DeepSeek 1214 first, then Sonnet 5.6, same head SHA.
REVIEWERS = ("deepseek-1214", "sonnet-5.6")
REVIEWER_MODELS = {
    "deepseek-1214": "deepseek-v4.1-flash-1214",
    "sonnet-5.6": "claude-sonnet-5-6",
}
# Normalized model tokens (lowercase alnum) accepted as naming each model+version.
MODEL_ALIASES = {
    "deepseek-1214": frozenset({"deepseekv41flash1214", "deepseek1214",
                                "deepseekv4.1flash1214"}),
    "sonnet-5.6": frozenset({"claudesonnet56", "sonnet56", "claudesonnet5-6", "claudesonnet5.6"}),
}
FIELD_KEYS = ("reviewer", "model", "commit", "date", "verdict", "signed_off")
FIELD_LABELS = (
    ("reviewer", r"reviewer"),
    ("model", r"model"),
    ("commit", r"commit reviewed|commit"),
    ("date", r"date\s*\(pt\)|time\s*\(pt\)|date/time\s*\(pt\)"),
    ("verdict", r"verdict"),
    ("signed_off", r"signed[- ]?off(?:[- ]by)?|signed off by"),
)
PLACEHOLDERS = frozenset({"", "tbd", "todo", "n/a", "na", "none", "yyyy-mm-dd"})
_PT_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})(?::\d{2})?\s*PT$")
_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.S)

CONFLICT_STATES = frozenset({"DIRTY", "CONFLICTING"})


def _norm(value) -> str:
    return "".join(ch for ch in str(value or "").lower() if ch.isalnum())


def _filled(value) -> bool:
    text = str(value or "").strip()
    if not text:
        return False
    low = text.lower()
    if low in PLACEHOLDERS:
        return False
    if low.startswith("<") and low.endswith(">"):
        return False
    return True


def _pt_offset_hours(moment: datetime.datetime) -> int:
    """US Pacific offset for a naive UTC datetime: -7 during DST, else -8."""
    year = moment.year
    # DST starts second Sunday of March 02:00 PST (10:00 UTC) and ends first
    # Sunday of November 02:00 PDT (09:00 UTC).
    march = datetime.datetime(year, 3, 1, 10, 0)
    days = (6 - march.weekday()) % 7
    start = march + datetime.timedelta(days=days + 7)
    nov = datetime.datetime(year, 11, 1, 9, 0)
    end = nov + datetime.timedelta(days=(6 - nov.weekday()) % 7)
    return -7 if start <= moment < end else -8


def pt_now(now=None) -> str:
    """Current Pacific time as 'YYYY-MM-DD HH:MM PT'."""
    ts = time.time() if now is None else float(now)
    utc = datetime.datetime.fromtimestamp(ts, tz=datetime.timezone.utc).replace(tzinfo=None)
    offset = _pt_offset_hours(utc)
    local = utc + datetime.timedelta(hours=offset)
    return local.strftime("%Y-%m-%d %H:%M") + " PT"


def parse_signature(text) -> dict:
    """Read the review signature fields from a PR body, comment or signature block.

    Missing or placeholder fields are dropped, so a half-filled block never passes.
    """
    clean = _HTML_COMMENT_RE.sub("", str(text or ""))
    out = {}
    for line in clean.splitlines():
        line = line.replace("**", "").replace("__", "").strip()
        if line.startswith(("- ", "* ")):
            line = line[2:].strip()
        for key, label in FIELD_LABELS:
            m = re.match(rf"(?i)^(?:{label})\s*:\s*(.+)$", line)
            if m and _filled(m.group(1)):
                out[key] = m.group(1).strip()
    return out


def model_matches(model, reviewer) -> bool:
    token = _norm(model)
    if not token:
        return False
    aliases = MODEL_ALIASES.get(reviewer) or frozenset({_norm(REVIEWER_MODELS.get(reviewer, ""))})
    return token in aliases


def _has_version(model) -> bool:
    """A model value must carry a version token (a digit), not just a family name."""
    text = str(model or "").strip()
    return bool(re.search(r"\d", text))


def _date_ok(value) -> bool:
    m = _PT_DATE_RE.match(str(value or "").strip())
    if not m:
        return False
    y, mo, d, hh, mm = (int(m.group(i)) for i in range(1, 6))
    try:
        datetime.datetime(y, mo, d, hh, mm)
    except ValueError:
        return False
    return True


def _commit_matches(commit, sha) -> bool:
    c = str(commit or "").strip().lower()
    h = str(sha or "").strip().lower()
    if len(c) < 7 or len(c) > 40 or not h:
        return False
    return h.startswith(c)


def signature_problems(sig, sha, reviewer=None, model=None, require_pass=True) -> list:
    """Every reason this signature block does not count for this head SHA (empty means valid).

    The gate requires the fields reviewer, model+version, time PT, sha and verdict
    (plus signed-off, the repo's matching sign-off field), all filled and matching.
    """
    if not isinstance(sig, dict):
        return ["no signature"]
    problems = []
    for key in FIELD_KEYS:
        if not _filled(sig.get(key)):
            problems.append(f"missing {key}")
    if problems:
        return problems
    if not _date_ok(sig.get("date")):
        problems.append("date (PT) must look like 2026-12-26 02:10 PT")
    if not _has_version(sig.get("model")):
        problems.append("model must name a version (for example Sonnet 5.6)")
    if not _commit_matches(sig.get("commit"), sha):
        problems.append("commit reviewed is not this head sha")
    verdict = str(sig.get("verdict") or "").strip().upper()
    if require_pass and not (verdict == "PASS" or re.match(r"^PASS\s*[:(]", verdict)):
        problems.append("verdict is not PASS")
    if reviewer is not None:
        if _norm(sig.get("reviewer")) != _norm(reviewer) and not model_matches(sig.get("reviewer"), reviewer):
            problems.append("reviewer is not " + str(reviewer))
        expected_model = model or REVIEWER_MODELS.get(reviewer)
        if expected_model and not model_matches(sig.get("model"), reviewer):
            problems.append("model is not " + str(expected_model))
    return problems


def signature_ok(sig, sha, reviewer=None, model=None) -> bool:
    return not signature_problems(sig, sha, reviewer, model, require_pass=True)


def make_signature(reviewer, sha, verdict, now=None, model=None) -> str:
    """Canonical signature block for one reviewer on one head SHA."""
    name = str(reviewer)
    mdl = model or REVIEWER_MODELS.get(name, name)
    return "\n".join([
        f"Reviewer: {name}",
        f"Model: {mdl}",
        f"Commit reviewed: {sha}",
        f"Date (PT): {pt_now(now)}",
        f"Verdict: {verdict}",
        f"Signed-off: {name}",
    ])


def _signature_list(sigs):
    if isinstance(sigs, dict):
        return [v for v in sigs.values() if isinstance(v, dict)]
    if isinstance(sigs, (list, tuple)):
        return [v for v in sigs if isinstance(v, dict)]
    return []


def find_signature(sigs, reviewer, sha):
    """The newest signature block from this reviewer for this head SHA, or None."""
    found = None
    for sig in _signature_list(sigs):
        if not _commit_matches(sig.get("commit"), sha):
            continue
        if _norm(sig.get("reviewer")) == _norm(reviewer) or model_matches(sig.get("reviewer"), reviewer):
            found = sig
    return found


def verdict_for(sigs, reviewer, sha):
    """(verdict, signature_problems) for this reviewer at this head SHA.

    verdict is 'PASS', 'FAIL' or None. PASS only when the full signature gate holds.
    """
    sig = find_signature(sigs, reviewer, sha)
    if sig is None:
        return None, ["no signature at head sha"]
    text = str(sig.get("verdict") or "").strip().upper()
    if re.match(r"^(FAIL|FIX)\b", text):
        return "FAIL", []
    problems = signature_problems(sig, sha, reviewer, require_pass=True)
    if problems:
        return None, problems
    return "PASS", []


def all_reviews_pass(sigs, sha) -> list:
    """Problems with the full two-reviewer chain at this head SHA (empty means ready to merge)."""
    problems = []
    for reviewer in REVIEWERS:
        verdict, why = verdict_for(sigs, reviewer, sha)
        if verdict != "PASS":
            problems.append(f"{reviewer}: " + ("; ".join(why) or "verdict " + str(verdict)))
    return problems


def conflict_reason(pr):
    """'conflict' for a conflicting PR, another block reason when mergeable is unknown, else None.

    Fail closed: a PR is only mergeable when GitHub says mergeable MERGEABLE.
    """
    if not isinstance(pr, dict):
        return "bad pr"
    mergeable = str(pr.get("mergeable") or "").strip().upper()
    state = str(pr.get("mergeStateStatus") or "").strip().upper()
    if mergeable == "CONFLICTING" or state in CONFLICT_STATES:
        return "conflict"
    if "mergeable" not in pr or mergeable in ("", "UNKNOWN") or state == "UNKNOWN":
        return "mergeable unknown"
    if mergeable != "MERGEABLE":
        return "not mergeable"
    return None


def checks_green(checks) -> bool:
    if checks is None:
        return True
    if not isinstance(checks, (list, tuple)) or not checks:
        return False
    for item in checks:
        if not isinstance(item, dict):
            return False
        if str(item.get("conclusion") or "").upper() not in ("SUCCESS", "SKIPPED", "NEUTRAL"):
            return False
    return True


def next_step(pr, sigs, checks=None, now=None) -> dict:
    """The one next transition for a ready piece, from plain dicts. No side effects.

    Returns a dict with "action":
      skip      - not an open, non-draft PR against main with a head sha
      wait      - merge state unknown or checks not green; try again next tick
      review    - dispatch this reviewer on this head sha
      send_back - fix conflict or failed review, never merge
      merge     - both reviewers passed on this head sha with valid signatures and
                  boss_ok names this exact head sha
    """
    if not isinstance(pr, dict):
        return {"action": "skip", "reason": "bad piece"}
    number = pr.get("number") if pr.get("number") is not None else pr.get("num")
    if number is None:
        return {"action": "skip", "reason": "no pr number"}
    if str(pr.get("state") or "OPEN").upper() != "OPEN":
        return {"action": "skip", "reason": "not open"}
    if pr.get("merged") or pr.get("mergedAt") or str(pr.get("state") or "").upper() == "MERGED":
        return {"action": "skip", "reason": "already merged"}
    if pr.get("isDraft"):
        return {"action": "skip", "reason": "draft"}
    base = str(pr.get("baseRefName") or "main").strip().lower()
    if base and base != "main":
        return {"action": "skip", "reason": "not main"}
    sha = str(pr.get("headRefOid") or pr.get("sha") or "").strip().lower()
    if not _SHA_RE.fullmatch(sha):
        return {"action": "skip", "reason": "no head sha"}

    conflict = conflict_reason(pr)
    if conflict == "conflict":
        return {"action": "send_back", "reason": "conflict", "sha": sha, "pr": number}
    if conflict:
        return {"action": "wait", "reason": conflict, "sha": sha, "pr": number}

    for reviewer in REVIEWERS:
        verdict, why = verdict_for(sigs, reviewer, sha)
        if verdict == "FAIL":
            return {"action": "send_back", "reason": "review_failed", "reviewer": reviewer,
                    "sha": sha, "pr": number}
        if verdict is None:
            return {"action": "review", "reviewer": reviewer, "sha": sha, "pr": number,
                    "reason": "; ".join(why) or "no pass signature at head sha"}
    if checks is None:
        checks = pr.get("checks")
    if checks is None or not checks_green(checks):
        return {"action": "wait", "reason": "checks not green", "sha": sha, "pr": number}
    # Boss's approval gate: two passing review signatures never authorize a merge to main.
    # The merge needs an explicit boss_ok that names this exact head sha.
    if pr.get("boss_ok") is not True or str(pr.get("boss_ok_sha") or "").strip().lower() != sha:
        return {"action": "wait", "reason": "no boss_ok", "sha": sha, "pr": number}
    policy = pr.get("merge_policy", "boss_ok")
    if policy != "boss_ok":
        return {"action": "wait", "reason": "unknown merge policy %s" % policy, "sha": sha, "pr": number}
    return {"action": "merge", "sha": sha, "pr": number,
            "reviewers": list(REVIEWERS)}


def state_key(repo, number, sha) -> str:
    return f"{str(repo or '').lower()}#{int(number)}@{str(sha or '').lower()}"


def route_piece(pr, sigs, st, ops, checks=None, now=None, repo=None) -> dict:
    """Run one transition for a ready piece through injected ops.

    ops: callables review(reviewer, number, sha), send_back(number, sha, reason),
    merge(number, sha) -> truthy merged or dict {merged, sha, reason}. State is
    recorded per repo/pr/sha so repeated ticks are idempotent. A review that was
    dispatched and is still in flight (status reviewing for the same reviewer on
    the same head sha) is not dispatched again and does not add to attempts. It is
    re-dispatched only once the review finishes (a PASS moves to the next reviewer,
    a FAIL sends back) or the head sha changes (a new state key).
    """
    now = time.time() if now is None else now
    step = next_step(pr, sigs, checks=checks, now=now)
    number = step.get("pr")
    sha = step.get("sha", "")
    if step["action"] in ("skip", "wait") or number is None:
        return step
    chain = st.setdefault("chain", {})
    key = state_key(repo or pr.get("repo"), number, sha)
    rec = chain.setdefault(key, {"pr": number, "repo": repo or pr.get("repo"), "sha": sha,
                                 "attempts": 0, "history": []})
    if rec.get("status") in ("merged", "sent_back") and rec.get("action") == step["action"]:
        return dict(step, done=False, reason="already " + rec["status"])
    if (step["action"] == "review" and rec.get("status") == "reviewing"
            and rec.get("reviewer") == step.get("reviewer")):
        # A signature from this reviewer at this head sha that failed validation means the
        # review finished without a valid PASS: send it back instead of waiting forever.
        if find_signature(sigs, step.get("reviewer"), sha) is not None:
            rec["attempts"] = int(rec.get("attempts") or 0) + 1
            rec["at"] = now
            rec["action"] = "send_back"
            try:
                ops.send_back(number, sha, "invalid_signature")
            except Exception as exc:
                rec["status"] = "error"
                rec["reason"] = f"{type(exc).__name__}: {exc}"
                return dict(step, done=False, reason=rec["reason"])
            rec["status"] = "sent_back"
            rec["reason"] = "invalid_signature"
            rec["history"].append({"at": now, "action": "send_back", "status": "sent_back"})
            return dict(step, action="send_back", reason="invalid_signature", done=True)
        # Review already dispatched for this reviewer on this head sha: in flight.
        return dict(step, done=False, reason="review in flight")
    rec["attempts"] = int(rec.get("attempts") or 0) + 1
    rec["at"] = now
    rec["action"] = step["action"]
    try:
        if step["action"] == "review":
            ops.review(step["reviewer"], number, sha)
            rec["status"] = "reviewing"
            rec["reviewer"] = step["reviewer"]
        elif step["action"] == "send_back":
            ops.send_back(number, sha, step.get("reason", "review_failed"))
            rec["status"] = "sent_back"
            rec["reason"] = step.get("reason", "review_failed")
        elif step["action"] == "merge":
            result = ops.merge(number, sha)
            merged = bool(result.get("merged")) if isinstance(result, dict) else bool(result)
            if not merged:
                rec["status"] = "merge_error"
                rec["reason"] = (result.get("reason") if isinstance(result, dict) else "") or "merge not confirmed"
                return dict(step, done=False, reason=rec["reason"])
            rec["status"] = "merged"
            rec["merged_sha"] = result.get("sha") if isinstance(result, dict) else None
        else:
            rec["status"] = "noop"
    except Exception as exc:  # an adapter failure is recorded, never raised out of a tick
        rec["status"] = "error"
        rec["reason"] = f"{type(exc).__name__}: {exc}"
        return dict(step, done=False, reason=rec["reason"])
    rec["history"].append({"at": now, "action": step["action"], "status": rec["status"]})
    return dict(step, done=True)


def on_piece_ready(root, pr, *, repo_dir=None, state_root=None, roster=None, config=None,
                   log=None, **kw) -> dict:
    """Dispatch the automatic review chain for any PR from a piece that reached ready-for-qa.

    Unlike review_loop_hook.on_job_done (priority roster only), this widens the roster
    to include this PR number, so a ready piece is never left waiting for a human.
    """
    try:
        import review_loop_hook
    except ImportError:  # package import fallback
        from . import review_loop_hook  # type: ignore
    try:
        cfg = config if isinstance(config, dict) and "loop_cli" in config else review_loop_hook.load_config()
        ros = roster if isinstance(roster, dict) and "priority_prs" in roster else review_loop_hook.load_roster()
    except Exception as exc:
        return {"triggered": False, "ok": False, "reason": f"config error: {exc}"}
    number = pr.get("number") if isinstance(pr, dict) else None
    if number is None and isinstance(pr, dict):
        number = pr.get("num")  # plan opened_prs entries use {"num": N, "repo": ...}
    try:
        number = int(number)
    except (TypeError, ValueError):
        return {"triggered": False, "ok": False, "reason": "no pr number"}
    wide = dict(ros)
    wide["priority_prs"] = sorted(set(int(n) for n in ros.get("priority_prs") or []) | {number})
    return review_loop_hook.trigger_review_loop(
        pr, state_root=state_root if state_root is not None else root, repo_dir=repo_dir,
        roster=wide, config=cfg, event="job_done", log=log, **kw)
