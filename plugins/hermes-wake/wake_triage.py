"""wake_triage: additive smarter-wake layer for the staged hermes-wake plugin.

This module sits in front of the wake decision and makes the wake smarter so it
saves tokens: it wakes only for meaningful changes, merges several changes into
one wake, drops repeats for 24 hours, respects quiet hours, and stays silent on
trivia.

What counts as meaningful (see classify):
- failures: job failed, device offline, blocked or broken (severity 3, urgent)
- job state transitions: queued -> running, running -> done, open -> merged
- milestones: progress crossing 25/50/75/100 percent
- deadlines: a due item or a low quota (severity 3 when due within an hour)
- direct messages: handoff, result, restart, Boss message
Trivia (never wakes): heartbeats, timestamp/sha churn, unchanged polls,
progress jitter, router queue jitter, unknown kinds unless force=True.

Behaviors:
- coalesce: accepted events are buffered for coalesce_seconds (default 90); one
  wake carries all of them. An urgent event (severity >= 3) flushes the buffer at
  once, still as a single merged wake.
- dedupe_24h: a signature (category + key + target) delivered in a wake within the
  last 24 hours is suppressed, unless its severity went up (escalation) or
  force=True. The window is stamped when the wake is delivered, never at submit.
  This layer keeps NO dedupe memory of its own: the 24h dedupe is owned by the job
  report gate (helpers/job_report_gate.py, ReportGate.check_alert and
  record_alert), and GateDedupe below only asks that gate and tells it when a wake
  is delivered. Without the gate module (this branch on its own) dedupe is off.
- quiet hours: non-urgent events are held during quiet hours and delivered as one
  coalesced wake at the first poll after quiet hours end. An urgent failure can
  still wake during quiet hours when quiet_allow_urgent is on (default).

Additive only: no line of wake_engine.py is edited. Attach this layer to a live
WakeEngine instance with wrap_engine(engine, layer); the wrapper is installed on
the instance and never touches another engine. It is safe to run next to the
in-flight wake plugin edits in PR #1 (wake_signals.py) because it adds a new file
with its own tests.

Host-agnostic: no machine paths, hostnames or user names. Standard library only.
Python is technically necessary: Hermes plugins load through a Python
register(ctx) and this layer runs inside the Python wake_engine.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCHEMA = "hermes-wake-triage/1"
PACIFIC = timezone(timedelta(hours=-8))
GATE_STATE_NAME = "report-gate-state.json"
GATE_RELATIVE_PATH = Path("helpers") / "job_report_gate.py"
MAX_SEVERITY = 5

DEFAULTS = {
    "coalesce_seconds": 90,
    "dedupe_seconds": 86400,
    "quiet_start_hour": 22,
    "quiet_end_hour": 7,
    "quiet_allow_urgent": True,
    "urgent_severity": 3,
    "deadline_urgent_seconds": 3600,
    "max_buffer": 64,
    "low_quota_percent": 10.0,
}

# Event kinds that are always trivia: they tick for noise reasons only.
TRIVIA_KINDS = frozenset({
    "heartbeat", "timestamp", "refresh", "poll", "unchanged", "sha_churn",
    "counter_jitter", "progress_jitter", "info", "noise", "trivia",
})

# Event kinds that carry a fixed meaning; value is (category, severity).
# Kinds handled by their own branch in classify(): job_state, transition,
# state_change, pr_state, progress, job_progress, deadline, due_item,
# deadline_due, deadline_expired, low_quota.
KIND_TABLE = {
    "failure": ("failure", 3),
    "job_failed": ("failure", 3),
    "job_error": ("failure", 3),
    "error": ("failure", 3),
    "device_offline": ("failure", 3),
    "offline": ("failure", 3),
    "blocked": ("failure", 3),
    "milestone": ("milestone", 2),
    "boss_message": ("message", 3),
    "handoff": ("handoff", 2),
    "result": ("result", 2),
    "restart": ("restart", 2),
    "direct": ("message", 2),
    "goal_change": ("goal", 1),
    "note_change": ("note", 1),
}

BAD_STATES = frozenset({"failed", "fail", "error", "offline", "blocked", "broken", "stuck", "down", "crash"})
GOOD_STATES = frozenset({"done", "finished", "completed", "merged", "closed", "deployed", "ready", "paused"})
MILESTONE_PERCENTS = frozenset({25, 50, 75, 100})


# --------------------------------------------------------------------------- #
# small helpers
# --------------------------------------------------------------------------- #

def _tz(offset_hours=-8):
    return timezone(timedelta(hours=float(offset_hours)))


def _fmt_pt(ts, offset_hours=-8):
    return datetime.fromtimestamp(ts, _tz(offset_hours)).strftime("%Y-%m-%d %H:%M:%S PT")


def in_quiet_hours(ts, start_hour=22, end_hour=7, offset_hours=-8):
    """True inside the quiet window [start_hour, 24) U [0, end_hour)."""
    hour = datetime.fromtimestamp(float(ts), _tz(offset_hours)).hour
    start = int(start_hour) % 24
    end = int(end_hour) % 24
    if start == end:
        return False
    if start < end:
        return start <= hour < end
    return hour >= start or hour < end


def _clean(text, limit=120):
    return re.sub(r"\s+", " ", str(text or "")).strip()[:limit]


def _sig_token(text, limit=60):
    return re.sub(r"[^a-z0-9_.:/-]+", "-", _clean(text, 200).lower()).strip("-")[:limit]


def _short(text, limit=90):
    text = str(text or "")
    return text if len(text) <= limit else text[: limit - 1] + "~"


# --------------------------------------------------------------------------- #
# classification
# --------------------------------------------------------------------------- #

def _parse_progress(value):
    """'5/10' or 50 or '50%' -> percent in 0..100, else None."""
    if isinstance(value, (int, float)):
        pct = float(value)
        return pct if 0 <= pct <= 100 else None
    m = re.search(r"(\d{1,3})\s*/\s*(\d{1,3})", str(value or ""))
    if m:
        num, den = int(m.group(1)), int(m.group(2))
        if den > 0:
            return max(0.0, min(100.0, 100.0 * num / den))
    m = re.search(r"(\d{1,3}(?:\.\d+)?)\s*%", str(value or ""))
    if m:
        return max(0.0, min(100.0, float(m.group(1))))
    return None


def _state_of(value):
    word = str(value or "").strip().lower()
    if word in BAD_STATES or word in GOOD_STATES:
        return word
    return word[:24]


def classify(event, now=None, cfg=None):
    """Return {'meaningful', 'category', 'severity', 'reason'} for one event."""
    cfg = dict(DEFAULTS, **(cfg or {}))
    now = time.time() if now is None else float(now)
    ev = event if isinstance(event, dict) else {}
    kind = str(ev.get("kind") or "").strip().lower()
    if ev.get("force"):
        return {"meaningful": True, "category": "forced", "severity": 2, "reason": "forced"}
    if not kind:
        return {"meaningful": False, "category": "trivia", "severity": 0, "reason": "no_kind"}
    if kind in TRIVIA_KINDS:
        return {"meaningful": False, "category": "trivia", "severity": 0, "reason": kind}
    if kind in ("progress", "job_progress"):
        pct = _parse_progress(ev.get("progress", ev.get("detail", ev.get("to", ""))))
        if pct is None:
            return {"meaningful": False, "category": "trivia", "severity": 0, "reason": "no_progress"}
        if ev.get("milestone") or (pct >= 100) or any(abs(pct - m) < 0.5 for m in MILESTONE_PERCENTS):
            return {"meaningful": True, "category": "milestone", "severity": 2,
                    "reason": f"milestone_{int(round(pct))}"}
        return {"meaningful": False, "category": "trivia", "severity": 0, "reason": "progress_jitter"}
    if kind in ("job_state", "transition", "state_change", "pr_state"):
        src = _state_of(ev.get("from", ev.get("old", "")))
        dst = _state_of(ev.get("to", ev.get("state", ev.get("new", ""))))
        if dst in BAD_STATES:
            return {"meaningful": True, "category": "failure", "severity": 3, "reason": "bad_state"}
        if not dst:
            return {"meaningful": True, "category": "transition", "severity": 2, "reason": "state_change"}
        if src and src == dst:
            return {"meaningful": False, "category": "trivia", "severity": 0, "reason": "unchanged_state"}
        return {"meaningful": True, "category": "transition", "severity": 2, "reason": f"to_{dst}"}
    if kind in ("deadline", "due_item", "deadline_due", "deadline_expired", "low_quota"):
        sev = 3 if kind in ("deadline_due", "deadline_expired") else 2
        due_at = ev.get("due_at")
        if due_at is not None:
            try:
                left = float(due_at) - now
            except (TypeError, ValueError):
                left = None
            if left is not None:
                if left <= 0 or left <= float(cfg["deadline_urgent_seconds"]):
                    sev = 3
                else:
                    sev = max(sev, 2)
        if kind == "low_quota":
            pct = _parse_progress(ev.get("percent", ev.get("detail", "")))
            if pct is None:
                return {"meaningful": False, "category": "trivia", "severity": 0, "reason": "quota_unknown"}
            if pct > float(cfg["low_quota_percent"]):
                return {"meaningful": False, "category": "trivia", "severity": 0, "reason": "quota_ok"}
            sev = max(sev, 2)
        return {"meaningful": True, "category": "deadline", "severity": sev, "reason": kind}
    if kind in KIND_TABLE:
        category, sev = KIND_TABLE[kind]
        return {"meaningful": True, "category": category, "severity": sev, "reason": kind}
    return {"meaningful": False, "category": "trivia", "severity": 0, "reason": f"unknown_kind:{kind}"}


# --------------------------------------------------------------------------- #
# change-line adapter (engine diff strings -> events)
# --------------------------------------------------------------------------- #

_FAIL_RE = re.compile(r"\b(?:failed|failure|error|offline|blocked|broken|stuck|down|crash)\b", re.I)
_STATE_RE = re.compile(r"\b(done|finished|completed|merged|opened|closed|ready|running|queued|paused|deployed|failed|blocked)\b", re.I)
_PROGRESS_RE = re.compile(r"\b\d{1,3}\s*/\s*\d{1,3}\b")
_TRIVIA_PATH_HINTS = (
    "heartbeat", "fetched", "checked_at", "updated", "timestamp", "polled", "age_s",
    "sha256", "bytes", "lines", "last_wake", "collected", "unix", "today_pt", "read_at",
    "status_at", "router_freshness", "fleet_refresh", "sources",
)
_TRIVIA_FIELD_HINTS = (
    "heartbeat_at", "fetched_at", "checked_at", "updated_at", "age_s",
    "sha256", "bytes", "lines", "timestamp", "count", "queued", "router_running",
    "router.queued", "router.waiting_long",
)
_MEANINGFUL_PATH_PREFIXES = ("manager_results", "latest_results", "prs", "goals", "to", "wake_note", "nudges")


def _new_side(text):
    return text.rsplit("->", 1)[-1].strip() if "->" in text else text


def _path_of(text):
    return text.split(":", 1)[0].strip() if ":" in text else text


def _event_from_change(line, now=None):
    """Map one engine change string ('path: old -> new') to a triage event."""
    text = _clean(line, 240)
    if not text:
        return None
    low = text.lower()
    if low.startswith("quiet_exemption:"):
        tag = low.split(":", 1)[1]
        kind = "failure" if tag == "broken" else ("deadline_due" if "due" in tag else "result")
        return {"kind": kind, "key": "quiet_exemption:" + tag, "detail": text, "text": text}
    if low.startswith("nudge:"):
        return {"kind": "direct", "key": _sig_token(text[6:40]), "detail": text, "text": text}
    if low in ("wake_note",) or low.startswith("wake_note"):
        return {"kind": "note_change", "key": "wake_note", "detail": text, "text": text}
    path = _path_of(text)
    plow = path.lower()
    new = _new_side(text)
    new_low = new.lower()
    if plow.endswith((".sha256", ".bytes", ".lines")) or any(
            h in plow for h in ("heartbeat", "fetched", "checked_at", "timestamp", "polled")):
        return {"kind": "counter_jitter", "key": path, "detail": text, "text": text}
    if plow.startswith("devices") and ("off" in new_low or "offline" in new_low):
        return {"kind": "device_offline", "key": path, "detail": text, "text": text}
    if _FAIL_RE.search(new) and "->" in text:
        return {"kind": "failure", "key": path, "to": _sig_token(new), "detail": text, "text": text}
    if plow.startswith("job_board.flags"):
        if "blocked" in new_low:
            return {"kind": "blocked", "key": path, "detail": text, "text": text}
        if "overdue" in new_low:
            return {"kind": "deadline", "key": path, "detail": text, "text": text}
        if "stale" in new_low:
            return {"kind": "deadline", "key": path, "detail": text, "text": text}
        return {"kind": "info", "key": path, "detail": text, "text": text}
    if plow.startswith("limits"):
        pct = _parse_progress(new)
        if pct is not None and pct <= 10.0:
            return {"kind": "low_quota", "key": path, "percent": pct, "detail": text, "text": text}
        return {"kind": "info", "key": path, "detail": text, "text": text}
    if plow.startswith(("manager_results", "latest_results", "prs", "to", "nudges", "goals")):
        m = _STATE_RE.search(new)
        state = m.group(1).lower() if m else ""
        if state in BAD_STATES:
            return {"kind": "failure", "key": path, "to": _sig_token(new), "detail": text, "text": text}
        kind = "handoff" if plow.startswith("to") else ("goal_change" if plow.startswith("goals") else "transition")
        return {"kind": kind, "key": path, "from": "prev", "to": state or _sig_token(new),
                "detail": text, "text": text}
    if _PROGRESS_RE.search(new) or _PROGRESS_RE.search(text):
        pct = _parse_progress(new) or _parse_progress(text)
        return {"kind": "progress", "key": path, "progress": pct, "detail": text, "text": text}
    if any(h in plow for h in _TRIVIA_PATH_HINTS) or any(h in low for h in _TRIVIA_FIELD_HINTS):
        return {"kind": "sha_churn" if "sha" in low else "counter_jitter", "key": path,
                "detail": text, "text": text}
    if _STATE_RE.search(new) and "->" in text:
        m = _STATE_RE.search(new)
        return {"kind": "transition", "key": path, "from": "prev", "to": m.group(1).lower(),
                "detail": text, "text": text}
    if "due" in low:
        return {"kind": "due_item", "key": path, "detail": text, "text": text}
    return {"kind": "info", "key": path, "detail": text, "text": text}


def events_from_changes(changes, now=None):
    """Convert engine change strings into triage events. Trivia strings stay tagged."""
    out = []
    for line in changes or []:
        ev = _event_from_change(line, now=now)
        if ev:
            out.append(ev)
    return out


# --------------------------------------------------------------------------- #
# 24h dedupe: delegated to the job report gate (single owner of dedupe state)
# --------------------------------------------------------------------------- #

def load_report_gate(repo_root=None):
    """Load ReportGate from helpers/job_report_gate.py, or None when that file is absent.

    The job report gate (PR #10) owns the 24h dedupe rules and state. This module
    never keeps a copy of them; it only calls the gate.
    """
    root = Path(repo_root) if repo_root else Path(__file__).resolve().parents[2]
    path = root / GATE_RELATIVE_PATH
    if not path.is_file():
        return None
    spec = importlib.util.spec_from_file_location("hermes_job_report_gate", str(path))
    if spec is None or spec.loader is None:
        return None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    try:
        spec.loader.exec_module(mod)
    except Exception:
        sys.modules.pop(spec.name, None)
        return None
    return getattr(mod, "ReportGate", None)


class GateDedupe:
    """Thin bridge from wake triage to the job report gate's 24h dedupe.

    No dedupe rule or store lives here. The gate's ReportGate keeps the recorded
    send times and decides whether a key is still inside its 24h window.
    Escalation (a higher severity for the same signature) is allowed because each
    severity has its own gate key under the same signature.
    """

    def __init__(self, gate):
        self.gate = gate

    @classmethod
    def from_path(cls, state_path, dedupe_hours=24.0, repo_root=None):
        gate_cls = load_report_gate(repo_root)
        if gate_cls is None:
            return None
        return cls(gate_cls(state_path, dedupe_hours=dedupe_hours))

    @staticmethod
    def _dt(now):
        return datetime.fromtimestamp(float(now), timezone.utc)

    @staticmethod
    def _key(sig, severity):
        return f"wake:{sig}#sev{int(severity)}"

    def _recorded(self, sig, severity, now):
        key = self._key(sig, severity)
        try:
            decision = self.gate.check_alert(key, key, now=self._dt(now))
        except ValueError:
            return False
        return not decision.send

    def allows(self, sig, severity, now):
        """Return (allowed, escalated) for one signature at one severity."""
        sev = int(severity)
        for higher in range(sev, MAX_SEVERITY + 1):
            if self._recorded(sig, higher, now):
                return False, False
        escalated = any(self._recorded(sig, lower, now) for lower in range(0, sev))
        return True, escalated

    def record(self, sig, severity, now):
        """Tell the gate this signature was delivered in a wake at ``now``."""
        key = self._key(sig, severity)
        try:
            self.gate.record_alert(key, key, now=self._dt(now))
        except ValueError:
            pass


# --------------------------------------------------------------------------- #
# the triage layer
# --------------------------------------------------------------------------- #

class WakeTriage:
    """Decides whether accepted changes deserve a wake, and when."""

    def __init__(self, clock=time.time, state_path=None, dedupe=None, repo_root=None, **cfg):
        self.cfg = dict(DEFAULTS)
        known = {k: v for k, v in cfg.items() if v is not None}
        self.cfg.update(known)
        self.clock = clock
        self.state_path = Path(state_path) if state_path else None
        self.buffer = []
        self.buffer_since = None
        self.deferred_quiet = False
        if dedupe is not None and not isinstance(dedupe, GateDedupe):
            dedupe = GateDedupe(dedupe)
        if dedupe is None and self.state_path is not None:
            dedupe = GateDedupe.from_path(
                self.state_path.with_name(GATE_STATE_NAME),
                dedupe_hours=float(self.cfg["dedupe_seconds"]) / 3600.0,
                repo_root=repo_root,
            )
        self.dedupe = dedupe
        self.last_wake_at = None
        self.last_reason = ""
        self.stats = {
            "submitted": 0, "trivia": 0, "deduped": 0, "accepted": 0, "merged": 0,
            "wakes": 0, "quiet_held": 0, "escalated": 0,
        }
        self._load_state()

    # ---- helpers ---- #
    def _quiet(self, now):
        return in_quiet_hours(now, self.cfg["quiet_start_hour"], self.cfg["quiet_end_hour"],
                              int(self.cfg.get("note_tz_offset", -8)))

    def _urgent(self, sev):
        return int(sev) >= int(self.cfg["urgent_severity"])

    def _payload(self, ev, cls):
        key = _sig_token(ev.get("key") or ev.get("detail") or ev.get("kind") or "event", 60)
        target = _sig_token(ev.get("to") or "", 40)
        sig = f"{cls['category']}|{key}|{target}" if target else f"{cls['category']}|{key}"
        detail = _clean(ev.get("detail") or "", 240)
        if ev.get("text"):
            text = _clean(ev.get("text"), 240)
        else:
            text = f"{cls['category']}:{key}" + (f" -> {target}" if target else "")
            if detail:
                text += " " + detail
        return {
            "sig": sig, "kind": str(ev.get("kind") or ""), "key": key, "to": target,
            "category": cls["category"], "severity": int(cls["severity"]),
            "detail": _clean(ev.get("detail") or "", 240), "text": text, "at": None,
        }

    def _buffer_put(self, payload, now):
        payload = dict(payload, at=now)
        for i, old in enumerate(self.buffer):
            if old["sig"] == payload["sig"]:
                self.buffer[i] = payload
                return
        self.buffer.append(payload)
        self.stats["merged"] += 1
        cap = int(self.cfg["max_buffer"])
        if len(self.buffer) > cap:
            # keep the highest severity, then the newest, before dropping the rest
            self.buffer.sort(key=lambda e: (-e["severity"], -(e["at"] or 0)))
            self.buffer = self.buffer[:cap]
            self.buffer.sort(key=lambda e: e["at"] or 0)
        if self.buffer_since is None:
            self.buffer_since = now

    # ---- public API ---- #
    def submit(self, event, now=None):
        """Classify and record one event. Returns a decision dict."""
        now = self.clock() if now is None else float(now)
        self.stats["submitted"] += 1
        ev = dict(event) if isinstance(event, dict) else {}
        cls = classify(ev, now=now, cfg=self.cfg)
        if not cls["meaningful"]:
            self.stats["trivia"] += 1
            self.last_reason = "trivia:" + cls["reason"]
            return {"accepted": False, "reason": self.last_reason, "category": "trivia",
                    "severity": 0, "wake_due": False}
        payload = self._payload(ev, cls)
        if self.dedupe is not None:
            allowed, escalated = self.dedupe.allows(payload["sig"], payload["severity"], now)
            if not allowed:
                self.stats["deduped"] += 1
                self.last_reason = "dedupe_24h"
                return {"accepted": False, "reason": "dedupe_24h", "category": payload["category"],
                        "severity": payload["severity"], "wake_due": False, "sig": payload["sig"]}
            if escalated:
                self.stats["escalated"] += 1
        # the gate is told about the delivery in _take(), never at submit, so a
        # buffered or dropped event never poisons the 24h window
        self.stats["accepted"] += 1
        self._buffer_put(payload, now)
        quiet = self._quiet(now)
        allow_now = (not quiet) or (self.cfg["quiet_allow_urgent"] and self._urgent(payload["severity"]))
        if not allow_now:
            self.stats["quiet_held"] += 1
            self.last_reason = "quiet_hours_held"
            self._save_state()
            return {"accepted": True, "reason": "quiet_hours_held", "category": payload["category"],
                    "severity": payload["severity"], "wake_due": False, "sig": payload["sig"]}
        due = self._urgent(payload["severity"]) or self._coalesce_elapsed(now)
        self.last_reason = "buffered" if not due else "wake_due"
        self._save_state()
        return {"accepted": True, "reason": self.last_reason, "category": payload["category"],
                "severity": payload["severity"], "wake_due": due, "sig": payload["sig"]}

    def submit_many(self, events, now=None):
        """Submit several events at one timestamp; returns a summary dict."""
        now = self.clock() if now is None else float(now)
        summary = {"submitted": 0, "accepted": 0, "trivia": 0, "deduped": 0, "wake_due": False,
                   "reasons": [], "now": now}
        for ev in events or []:
            res = self.submit(ev, now=now)
            summary["submitted"] += 1
            if res["accepted"]:
                summary["accepted"] += 1
            elif res["reason"].startswith("trivia:"):
                summary["trivia"] += 1
            elif res["reason"] == "dedupe_24h":
                summary["deduped"] += 1
            summary["wake_due"] = summary["wake_due"] or bool(res["wake_due"])
            if res["reason"] not in summary["reasons"]:
                summary["reasons"].append(res["reason"])
        return summary

    def _coalesce_elapsed(self, now):
        if self.buffer_since is None:
            return False
        return (now - float(self.buffer_since)) >= float(self.cfg["coalesce_seconds"])

    def poll(self, now=None):
        """Return a wake payload when the buffer is due, else None."""
        now = self.clock() if now is None else float(now)
        if not self.buffer:
            return None
        quiet = self._quiet(now)
        urgent_ready = any(self._urgent(e["severity"]) for e in self.buffer)
        if quiet:
            if urgent_ready and self.cfg["quiet_allow_urgent"]:
                return self._take(now, "urgent_quiet_override")
            self.deferred_quiet = True
            return None
        if self.deferred_quiet:
            return self._take(now, "after_quiet_hours")
        if urgent_ready:
            return self._take(now, "urgent")
        if self._coalesce_elapsed(now):
            return self._take(now, "coalesced")
        return None

    def flush(self, now=None):
        """Deliver whatever is buffered right now, ignoring the coalesce window."""
        now = self.clock() if now is None else float(now)
        if not self.buffer:
            return None
        return self._take(now, "flush")

    def _take(self, now, reason):
        events = sorted(self.buffer, key=lambda e: e["at"] or 0)
        deferred = self.deferred_quiet
        self.buffer = []
        self.buffer_since = None
        self.deferred_quiet = False
        if self.dedupe is not None:
            for e in events:
                self.dedupe.record(e["sig"], e["severity"], now)
        self.stats["wakes"] += 1
        self.last_wake_at = now
        self._save_state()
        changes = [e["text"] for e in events]
        return {
            "schema": SCHEMA,
            "reason": reason,
            "at": _fmt_pt(now, int(self.cfg.get("note_tz_offset", -8))),
            "count": len(events),
            "coalesced": len(events) > 1,
            "max_severity": max(e["severity"] for e in events),
            "categories": sorted({e["category"] for e in events}),
            "deferred_quiet": deferred,
            "changes": changes,
            "events": [dict(e) for e in events],
        }

    def pending(self):
        return len(self.buffer)

    # ---- state ---- #
    def export_state(self):
        return {
            "schema": SCHEMA,
            "buffer": [dict(e) for e in self.buffer],
            "buffer_since": self.buffer_since,
            "deferred_quiet": self.deferred_quiet,
            "last_wake_at": self.last_wake_at,
            "stats": dict(self.stats),
        }

    def import_state(self, state):
        if not isinstance(state, dict):
            return False
        if isinstance(state.get("buffer"), list):
            self.buffer = [dict(e) for e in state["buffer"] if isinstance(e, dict)]
        self.buffer_since = state.get("buffer_since")
        self.deferred_quiet = bool(state.get("deferred_quiet"))
        self.last_wake_at = state.get("last_wake_at")
        if isinstance(state.get("stats"), dict):
            for key in self.stats:
                if key in state["stats"]:
                    self.stats[key] = state["stats"][key]
        return True

    def _load_state(self):
        if not self.state_path:
            return
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8", errors="replace"))
        except (OSError, ValueError):
            return
        self.import_state(data)

    def _save_state(self):
        if not self.state_path:
            return
        tmp = None
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.state_path.with_name(self.state_path.name + ".tmp")
            tmp.write_text(json.dumps(self.export_state(), sort_keys=True), encoding="utf-8")
            os.replace(tmp, self.state_path)
        except OSError:
            if tmp is not None:
                try:
                    tmp.unlink()
                except OSError:
                    pass


# --------------------------------------------------------------------------- #
# additive engine wrapper (no edits to wake_engine.py)
# --------------------------------------------------------------------------- #

def _events_for_fire(reason, changes, nudge_detail, now):
    events = events_from_changes(changes or [], now=now)
    if str(reason or "").startswith("nudge:"):
        tail = str(reason).split(":", 1)[1]
        has_direct = any(str(e.get("kind")) == "direct" for e in events)
        if not has_direct:
            events.insert(0, {"kind": "direct", "key": _sig_token(tail, 40) or "nudge",
                              "detail": _clean(nudge_detail or tail, 120)})
    if reason == "restart" and not any(e.get("kind") == "restart" for e in events):
        events.append({"kind": "restart", "key": "restart", "detail": "restart"})
    return events


def wrap_engine(engine, layer=None, **cfg):
    """Attach a WakeTriage layer to one WakeEngine instance (additive, instance only).

    Returns the layer. The engine's _fire, _suppressed and poll are wrapped on the
    instance; wake_engine.py itself is untouched.
    """
    if layer is None:
        if "state_path" not in cfg and getattr(engine, "state_path", None):
            cfg["state_path"] = str(Path(engine.state_path).with_name("wake-triage-state.json"))
        layer = WakeTriage(clock=getattr(engine, "clock", time.time), **cfg)
    original_fire = engine._fire
    original_suppressed = engine._suppressed
    original_poll = engine.poll

    def _flag(res, payload):
        if isinstance(res, dict) and payload:
            res["triage"] = {"count": payload["count"], "coalesced": payload["coalesced"],
                             "categories": payload["categories"], "reason": payload["reason"]}
        return res

    def _suppressed(reason, now, why, snapshot=None):
        if snapshot is not None:
            try:
                engine.filter.commit(snapshot)
            except Exception:
                pass
        tz_off = int((getattr(engine, "cfg", None) or {}).get("note_tz_offset", -8))
        res = {"fired": False, "reason": reason, "suppressed": why, "changes": [],
               "at": _fmt_pt(now, tz_off),
               "injected": False, "hidden": True, "sink_calls": getattr(engine, "sink_calls", 0)}
        try:
            engine.history.append(dict(res))
            engine._save_state()
        except Exception:
            pass
        return res

    def gated_fire(reason, now, is_timer, snapshot=None, changes=None, note=None,
                   note_status="", nudge_detail="", event_id=""):
        events = _events_for_fire(reason, changes, nudge_detail, now)
        summary = layer.submit_many(events, now=now)
        payload = layer.poll(now)
        if payload is None:
            reasons = summary.get("reasons") or []
            if "quiet_hours_held" in reasons:
                why = "quiet_hours_held"
            elif summary.get("accepted"):
                why = "buffered"
            elif summary.get("deduped"):
                why = "dedupe_24h"
            elif events:
                why = "trivia"
            else:
                why = "no_change"
            return _suppressed(reason, now, why, snapshot=snapshot)
        res = original_fire(reason, now, is_timer, snapshot=snapshot, changes=payload["changes"],
                            note=note, note_status=note_status, nudge_detail=nudge_detail,
                            event_id=event_id)
        return _flag(res, payload)

    def gated_suppressed(why, now, snap, note_status, note=None):
        if why == "quiet_hours" and snap is not None:
            try:
                quiet_changes = engine.filter.diff(snap)[1]
            except Exception:
                quiet_changes = []
            if quiet_changes:
                layer.submit_many(events_from_changes(quiet_changes, now=now), now=now)
        return original_suppressed(why, now, snap, note_status, note)

    def gated_poll(now=None):
        now = engine.clock() if now is None else float(now)
        res = original_poll(now)
        if isinstance(res, dict) and res.get("fired"):
            return res
        payload = layer.poll(now)
        if payload is not None:
            try:
                snap = engine._ensure_fields(engine._collect_snapshot())
            except Exception:
                snap = None
            fired = original_fire("triage", now, True, snapshot=snap, changes=payload["changes"])
            res = _flag(fired, payload)
        return res

    engine._fire = gated_fire
    engine._suppressed = gated_suppressed
    engine.poll = gated_poll
    engine.triage = layer
    return layer


__all__ = [
    "SCHEMA", "DEFAULTS", "TRIVIA_KINDS", "KIND_TABLE", "WakeTriage", "wrap_engine",
    "GateDedupe", "load_report_gate", "classify", "events_from_changes", "in_quiet_hours",
]
