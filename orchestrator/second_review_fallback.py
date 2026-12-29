#!/usr/bin/env python3
"""Second-review fallback for the review chain.

The second review is Sonnet 5.6 (claude-cli, claude-sonnet-5-6). When that reviewer is
unavailable (Claude CLI missing, ssh host missing, unsupported route) or fails to start
(spawn error, timeout, non-zero exit with no verdict), the chain falls back to Sol 6.2
(codex-cli, gpt-6.2-sol) automatically and records which reviewer actually ran in the
review signature.

Python is a deliberate exception to the Rust default: it sits beside the Python
orchestrator and reuses reviewer_slot and review_sig.
"""
import copy
import os
import re
import shutil
import socket
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import reviewer_slot

SECOND_NAME = "sonnet-5.6"
SECOND_MODEL = "claude-sonnet-5-6"
SECOND_DISPLAY = "Sonnet 5.6"
FALLBACK_NAME = "sol-6.2"
FALLBACK_MODEL = "gpt-6.2-sol"
FALLBACK_PROVIDER = "codex-cli"
FALLBACK_CLI = "codex"
FALLBACK_DISPLAY = "Sol 6.2"
FALLBACK_REVIEWER = {
    "name": FALLBACK_NAME,
    "provider": FALLBACK_PROVIDER,
    "model": FALLBACK_MODEL,
    "cli": FALLBACK_CLI,
}
SONNET_RE = re.compile(r"(?i)^(?:claude-)?sonnet-?5[.-]?6$")
START_FAIL_RE = re.compile(r"(?i)reviewer call failed|failed to start|could not start|"
                           r"Claude CLI failed|not found|timed out|timeout")


def _pt_now(now=None):
    """Aware US Pacific timestamp for the signature (UTC-8 in winter, UTC-7 in summer)."""
    ts = datetime.now(timezone.utc) if now is None else (
        now if isinstance(now, datetime) else datetime.fromtimestamp(float(now), timezone.utc))
    d = ts.astimezone(timezone.utc)
    f = datetime(d.year, 3, 1, tzinfo=timezone.utc)
    mar = f + timedelta(days=(6 - f.weekday()) % 7 + 7) + timedelta(hours=10)
    f = datetime(d.year, 11, 1, tzinfo=timezone.utc)
    nov = f + timedelta(days=(6 - f.weekday()) % 7) + timedelta(hours=9)
    return d.astimezone(timezone(timedelta(hours=-7 if mar <= d < nov else -8)))


def is_second_reviewer(rv):
    """True when this reviewer entry is the Sonnet 5.6 second review."""
    if not isinstance(rv, dict):
        return False
    model = str(rv.get("model") or "")
    return bool(SONNET_RE.fullmatch(model))


def fallback_reviewer():
    """The Sol 6.2 reviewer entry used when the Sonnet 5.6 second review cannot run."""
    return dict(FALLBACK_REVIEWER)


def _reviewers(settings):
    try:
        return reviewer_slot.reviewers_of(settings)
    except (KeyError, ValueError, TypeError):
        return []


def second_reviewer(settings):
    """The second reviewer entry (index 1), or None when the settings have fewer than two."""
    rs = _reviewers(settings)
    return rs[1] if len(rs) > 1 else None


def second_review_unavailable(settings, exists=os.path.isfile, which=shutil.which):
    """Why the Sonnet 5.6 second review cannot start, or None when it can (or is not Sonnet).

    A settings file that already uses Sol 6.2 as its second reviewer returns None: the
    fallback is already in place.
    """
    rv = second_reviewer(settings)
    if rv is None or not is_second_reviewer(rv):
        return None
    why = reviewer_slot.unsupported(rv)
    if why:
        return why
    host = rv.get("ssh_host")
    if host:
        if not which("ssh"):
            return "SSH client not found on this worker to reach %r for reviewer %s" % (host, rv.get("name"))
        return None
    cli = rv.get("cli") or ""
    if not cli or not exists(cli):
        return "Claude CLI not found at %r for reviewer %s" % (cli, rv.get("name"))
    return None


def failed_to_start(verdicts, name=SECOND_NAME):
    """Why the second reviewer failed to start in a runner verdict map, or None.

    The runner records a spawn error, timeout or non-zero exit with no verdict as
    verdict "error" with the failure text. A real review verdict ("pass", "fix", "limit")
    is not a start failure.
    """
    if not isinstance(verdicts, dict):
        return None
    for key, val in verdicts.items():
        if str(key).lower() != str(name).lower():
            continue
        if not isinstance(val, dict):
            continue
        if val.get("verdict") != "error":
            return None
        text = str(val.get("text") or "")
        match = START_FAIL_RE.search(text)
        if match or not text.strip():
            # Runner diagnostics can contain stderr or the full command line.
            return match.group() if match else "second reviewer returned no output"
        return None
    return None


def apply_fallback(settings, reason, now=None):
    """Return a copy of settings with the Sonnet 5.6 second reviewer replaced by Sol 6.2.

    Records the swap under settings["second_review_fallback"] so the signature and the
    gate can name the reviewer that actually ran.
    """
    new = copy.deepcopy(settings)
    rs = _reviewers(new)
    if len(rs) < 2:
        raise ValueError("settings need two reviewers to fall back the second review")
    idx = 1
    old = rs[idx]
    if not is_second_reviewer(old):
        return new
    rs[idx] = fallback_reviewer()
    new["reviewers"] = reviewer_slot.check_reviewers(rs)
    new["second_review_fallback"] = {
        "from": {"name": old.get("name"), "provider": old.get("provider"), "model": old.get("model")},
        "to": {"name": FALLBACK_NAME, "provider": FALLBACK_PROVIDER, "model": FALLBACK_MODEL},
        "reason": str(reason)[:300],
        "at": _pt_now(now).isoformat(timespec="seconds"),
    }
    return new


def _review_sig():
    sig_dir = Path(__file__).resolve().parent.parent / "review-signature"
    if str(sig_dir) not in sys.path:
        sys.path.insert(0, str(sig_dir))
    import review_sig
    return review_sig


def _plan_pr(plan):
    prs = (plan or {}).get("opened_prs") or []
    if prs and isinstance(prs[0], dict):
        return str(prs[0].get("repo") or ""), prs[0].get("num")
    return str((plan or {}).get("repo") or ""), (plan or {}).get("pr_number")


def signature(plan, settings, verdict, commit_sha, now=None, source=None, notes=None):
    """Build the review-sig/1 record for the reviewer that actually ran.

    verdict is "pass"/"OK" for OK, anything else is FAIL. The reviewer name, model and
    reviewed_at (Pacific) come from the settings that ran, so a Sol 6.2 fallback is
    recorded as Sol 6.2 / gpt-6.2-sol, never as Sonnet.
    """
    rv = second_reviewer(settings)
    if not rv:
        raise ValueError("settings have no second reviewer to sign")
    model = rv["model"]
    name = SECOND_DISPLAY if is_second_reviewer(rv) else rv["name"]
    fb_note = None
    fb = settings.get("second_review_fallback") if isinstance(settings, dict) else None
    if model == FALLBACK_MODEL and rv["name"] == FALLBACK_NAME:
        name = FALLBACK_DISPLAY
        if isinstance(fb, dict):
            fb_note = "second-review fallback from %s" % SECOND_NAME
    repo, pr_number = _plan_pr(plan)
    ok = str(verdict).lower() in ("pass", "ok")
    note = "; ".join(x for x in (fb_note, notes) if x) or None
    sig = _review_sig()
    return sig.record(
        reviewer_name=name,
        reviewer_model=model,
        verdict="OK" if ok else "FAIL",
        repo=repo,
        pr_number=pr_number,
        commit_sha=commit_sha,
        reviewed_at=_pt_now(now).isoformat(timespec="seconds"),
        source=source or socket.gethostname(),
        notes=note,
    )


def record_signature(plan, settings, verdict, commit_sha, now=None, source=None,
                     notes=None, ledger_path=None):
    """Build and append the review signature; returns the record or None when it cannot be signed.

    A missing or malformed commit SHA is skipped (the signature schema requires 40 lowercase
    hex) rather than writing an invalid ledger row.
    """
    sha = str(commit_sha or "").lower()
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        return None
    rec = signature(plan, settings, verdict, sha, now=now, source=source, notes=notes)
    sig = _review_sig()
    if ledger_path:
        sig.append_ledger(rec, ledger_path)
    return rec
