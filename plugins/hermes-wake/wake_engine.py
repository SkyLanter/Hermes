"""hermes-wake engine (host-agnostic, standard library only).

Phase 2 integration of the staged wake plugin pieces:
- core wake loop (5 minute timer + instant nudges),
- smart filter (speaks only on real state change; volatile keys ignored),
- quiet hours 22:00-07:00 with finished-report and due-item exemptions,
- double-wake guard (one wake per window, duplicate event ids dropped forever,
  a distinct new nudge still fires inside the same window),
- wake note adapter (uses the strict hermes-wake/1 note module),
- snapshot adapter (full watcher field set; collector binary or builtin fallback),
- prompt builder and the ONLY delivery path: sink(prompt, meta) with meta["hidden"] True.

The engine is host-agnostic: no machine paths, hostnames or user names live here.
Paths and hosts come from the caller's config. The engine has NO chat API and never
posts a visible line: only the hidden wake sink is called, and only with hidden meta.
"""
from __future__ import annotations

import hashlib
import heapq
import json
import os
import re
import time
from collections import OrderedDict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

PLUGIN_ID = "hermes-wake"
WAKE_PREFIX = "[WAKE "
SILENT = "[SILENT]"
PACIFIC = timezone(timedelta(hours=-8))
PT_LABEL = "PT"
DELIVERY_RETRY_SECONDS = 60
HYPER_HANDLED_TTL_S = 24 * 3600   # handled keys older than this are forgotten
HYPER_HANDLED_MAX = 200           # hard cap so wake.json cannot grow forever
BOARD_HEADER = "| ID | Goal | Owner / where | Status | Updated | Due | Next check | Needs Boss? | Next step | Proof |"
BOARD_SEP = "|---|---|---|---|---|---|---|---|---|---|"

# Human-readable wake-change keys that are safe to name in the line to Boss.
# Anything else (ids, cost tokens, paths, free text) maps to a generic phrase.
SAFE_CHANGE_KEYS = frozenset({
    "queued", "router", "cron", "limits", "prs", "jobs", "goals", "nudges",
    "sources", "manager results", "latest results", "wake note", "fleet refresh",
})


def _is_negative_value(v):
    """True for values that report absence/failure rather than a positive outcome."""
    t = str(v or "").strip().lower()
    if not t:
        return True
    tok = t.split()[0]
    if tok in ("0", "0.0", "false", "none", "no", "not", "off", "null", "never",
               "isn't", "aren't", "wasn't", "weren't", "unmerged", "unblocked") or tok.startswith("-"):
        return True
    return bool(re.search(r"\b(?:not|never|without|cannot|can't|unable)\b", t))


def _change_phrase(raw):
    """Plain words for one wake change, no ids, paths or costs."""
    c = str(raw or "").strip()
    low = c.lower()
    if not c:
        return ""
    # Structured prefixes first: ids and message text never reach the keyword matches.
    if low.startswith("restart"):
        return "I am back online"
    if low.startswith("nudge:"):
        kind = (low.split(":", 2)[1] if low.count(":") >= 1 else "").replace(" ", "_")
        if kind == "handoff":
            return "new work in the queue"
        if kind == "result":
            return "a job result came in"
        if kind in ("boss_message", "direct", "timer"):
            return "new activity"
        return "something new came in"
    if low.startswith("quiet_exemption:"):
        tag = low.split(":", 1)[1]
        return {"finished_report": "a finished job report", "due_item": "a due item",
                "broken": "something looks broken"}.get(tag, "something needs attention")
    if low.startswith("wake_note"):
        return "wake note updated"
    if low.startswith("devices.") or low.startswith("devices:"):
        return "a device changed"
    # For "key: old -> new" changes, judge only the new value, never the key or old value.
    if " -> " in c:
        new_val = c.rsplit(" -> ", 1)[1]
    elif ":" in c:
        new_val = c.split(":", 1)[1]
    else:
        new_val = c
    vlow = new_val.strip().lower()
    if not _is_negative_value(vlow):
        for pattern, phrase in ((r"\bverdict\b", "a verdict came in"),
                                (r"\bblocked\b", "something is blocked"),
                                (r"\bconflict(?:s|ed|ing)?\b", "something is blocked"),
                                (r"\bfail(?:s|ed|ure|ing)?\b", "something failed"),
                                (r"\bmerged\b", "a pull request went through"),
                                (r"\bboard\b", "queue movement")):
            if re.search(pattern, vlow):
                return phrase
    if low.startswith("result:"):
        return "a job result came in"
    key = c.split(":", 1)[0].rsplit(".", 1)[-1].strip().lower()
    key = key.replace("_", " ").replace("-", " ").strip()
    if key in SAFE_CHANGE_KEYS:
        return key + " changed"
    return "something changed"


def boss_progress_line(changes):
    """One short plain progress point for Boss from this wake's changes."""
    seen = []
    for raw in changes or []:
        phrase = _change_phrase(raw)
        if phrase and phrase not in seen:
            seen.append(phrase)
    if not seen:
        return "a routine check, with no changes"
    return "; ".join(seen[:3])


def _event_phrase(raw):
    """Safe plain line for one event: problem, fix started, fixed, PR state, or change.

    Every branch returns a fixed phrase from a small table, never raw report text,
    so ids, costs, tokens, paths and job names can never reach Boss.
    """
    c = str(raw or "").strip()
    low = c.lower()
    if not c:
        return ""
    if low.startswith("restart"):
        return "I am back online"
    if low.startswith("nudge:"):
        kind = (low.split(":", 2)[1] if low.count(":") >= 1 else "").replace(" ", "_")
        if kind in ("boss_message", "direct"):
            return "new activity"
        # Job handoff, result and timer nudges are not problem, fix or PR progress: no Boss line.
        return ""
    if low.startswith("quiet_exemption:broken"):
        return "something went wrong"
    if " -> " in c:
        new_val = c.rsplit(" -> ", 1)[1]
    elif ":" in c:
        new_val = c.split(":", 1)[1]
    else:
        new_val = c
    vlow = new_val.strip().lower()
    key = c.split(":", 1)[0].strip().lower()
    pr_field = key in ("pr", "prs") or key.startswith("pr.") or key.startswith("prs.")
    if _is_negative_value(vlow):
        return ""
    # Judge each clause on its own, so a finished failure or block in one clause is still
    # reported even when another clause is still tentative ("failed, needs a rerun").
    found = []
    for clause in re.split(r"[,;]|\bbut\b|\band\b", vlow):
        phrase = _clause_event(clause.strip(), pr_field)
        if phrase and phrase not in found:
            found.append(phrase)
    if found:
        found.sort(key=lambda p: EVENT_PRIORITY.index(p) if p in EVENT_PRIORITY else len(EVENT_PRIORITY))
        return found[0]
    if re.search(r"\b(?:needs?|need|pending|requested|ready for|awaiting|will be|to be|going to)\b", vlow):
        return ""
    phrase = _change_phrase(c)
    if phrase in ("something changed", "something failed"):
        return ""
    if not pr_field and phrase.startswith("a pull request"):
        return ""
    return phrase


def _clause_event(vlow, pr_field):
    """Event phrase for one clause of a change value, or empty string."""
    if not vlow or _is_negative_value(vlow):
        return ""
    # Only finished outcomes count: skip "needs", "pending", "requested", "will be".
    if re.search(r"\b(?:needs?|need|pending|requested|ready for|awaiting|will be|to be|going to)\b", vlow):
        return ""
    # A finished resolution of a problem, error or conflict reads as fixed, not as a new failure.
    if re.search(r"\b(?:fixed|resolved|cleared)\b", vlow) and \
            re.search(r"\bproblem\b|\berror\b|\bissue\b|\bfail|\bbroken\b|\bconflict", vlow):
        rest = re.sub(r"\b(?:fixed|resolved|cleared|problem|error|issue|broken|conflict(?:s|ed)?)\b", " ", vlow)
        if not re.search(r"\bfail(?:s|ed|ure|ing)?\b|\berror\b|\bbroken\b|\bproblem\b|\bemergency\b", rest):
            return "it is fixed"
    # Report failures first so "fixing failed" is never read as "I am fixing it".
    if re.search(r"\bproblem\b|\bfail(?:s|ed|ure|ing)?\b|\bbroken\b|\berror\b|\bemergency\b", vlow):
        return "something went wrong"
    if pr_field and re.search(r"\bblocked\b|\bconflict(?:s|ed|ing)?\b", vlow):
        return "a pull request is blocked"
    if pr_field and re.search(r"\bmerged\b", vlow):
        return "a pull request went through"
    if re.search(r"\bfix(?:ing|ed)\b|\bfix started\b|\bstart(?:ed|ing)? (?:the )?fix(?:ing)?\b", vlow):
        if re.search(r"\bstart(?:ed|ing)?\b", vlow) or re.search(r"\bfixing\b", vlow):
            return "I am fixing it"
        if re.search(r"\bfixed\b", vlow):
            return "it is fixed"
    if pr_field and re.search(r"\breviewed\b|\bverdict\b", vlow):
        return "a pull request was reviewed"
    return ""


EVENT_PRIORITY = ("something went wrong", "I am fixing it", "it is fixed",
                  "a pull request is blocked", "something is blocked",
                  "a pull request was reviewed", "a pull request went through")


def boss_event_line(changes):
    """One short plain event line for Boss, or empty string when nothing changed."""
    seen = []
    for raw in changes or []:
        phrase = _event_phrase(raw)
        if phrase and phrase not in seen:
            seen.append(phrase)
    seen.sort(key=lambda p: EVENT_PRIORITY.index(p) if p in EVENT_PRIORITY else len(EVENT_PRIORITY))
    return "; ".join(seen[:3])


def report_marker(changes, event_id="", state=""):
    """Stable persisted marker for the reported state so repeats stay silent."""
    return stable_hash({"changes": [str(c) for c in (changes or [])], "event_id": str(event_id or ""),
                        "state": str(state or "")})


# Keys that tick for noise reasons and must never count as a real change.
VOLATILE_KEYS = frozenset({
    "fetched_at", "checked_at", "updated_at", "now", "at", "timestamp", "ts",
    "polled_at", "age_s", "collected_at_pt", "collected_at_unix", "last_wake",
    "read_at_pt", "today_pt", "heartbeat_at", "status_at", "age_source",
})

# Watcher fields the snapshot must carry (checked by tests and CHECKLIST.md).
WATCHER_FIELDS = (
    "prs", "to", "devices", "router", "router_freshness", "cron", "job_board",
    "goals", "manager_results", "fleet_refresh", "wake_note", "latest_results",
    "limits", "nudges", "sources",
)

DEFAULTS = {
    "interval_seconds": 120,
    "nudge_poll_seconds": 2.0,
    "quiet_start_hour": 22,
    "quiet_end_hour": 7,
    "note_tz_offset": -8,
    "max_note_chars": 6000,
    "max_results_chars": 3000,
    "session_key": "",
    "wake_note": "",
    "orch_report": "C:/Users/skyla/Documents/HermesVault/03-NOTES/HERMES-ORCH-REPORT.md",
    "results": "",
    "inbox_dir": "",
    "watcher_state": "",
    "to_hermes": "",
    "goals": "",
    "device_status": "",
    "router_heartbeat": "",
    "cron_jobs": "",
    "jobs_md": "",
    "fleet_md": "",
    "results_dir": "",
    "jobs_dir": "",
    "limits_claude": "",
    "limits_opencode": "",
    "collector_bin": "",
    "collector_config": "",
    "collector_timeout_s": 15,
    "orchestrator_dir": "",
    "hyper_handoff": True,
    "hyper_handled_ttl_seconds": HYPER_HANDLED_TTL_S,
    "hyper_handled_max": HYPER_HANDLED_MAX,
    "nudge_cooldown_seconds": 0, "turn_active_seconds": 30,
}


# --------------------------------------------------------------------------- #
# time and small helpers
# --------------------------------------------------------------------------- #

def _tz(offset_hours=-8):
    return timezone(timedelta(hours=float(offset_hours)))


def pt_now(ts):
    return datetime.fromtimestamp(ts, PACIFIC)


def fmt_pt(ts):
    return pt_now(ts).strftime("%Y-%m-%d %H:%M:%S " + PT_LABEL)


def in_quiet_hours(when, start_hour=22, end_hour=7):
    """True inside the night quiet window [start_hour, 24) U [0, end_hour)."""
    if isinstance(when, (int, float)):
        hour = pt_now(when).hour
    elif isinstance(when, datetime):
        hour = when.hour
    else:
        hour = int(str(when).split(":")[0])
    start = int(start_hour) % 24
    end = int(end_hour) % 24
    if start == end:
        return False
    if start < end:
        return start <= hour < end
    return hour >= start or hour < end


def _read_text(path, limit=None):
    if not path:
        return ""
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return text[-limit:] if limit and len(text) > limit else text


def _read_tail(path, limit):
    """Last `limit` characters of a text file without loading the whole file.

    Same result as _read_text(path, limit). Reads at most limit*4 bytes (the UTF-8
    worst case) from the end of the file, so big result.md files stay cheap.
    """
    if not path:
        return ""
    if not limit or limit <= 0:
        return _read_text(path)
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - int(limit) * 4))
            raw = fh.read()
    except OSError:
        return ""
    text = raw.decode("utf-8", "replace")
    if "\r" in text:  # Path.read_text uses universal newlines
        text = text.replace("\r\n", "\n").replace("\r", "\n")
    return text[-limit:] if len(text) > limit else text


def _read_json(path):
    if not path:
        return {}
    try:
        return json.loads(Path(path).read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return {}


def _size(path):
    if not path:
        return -1
    try:
        return Path(path).stat().st_size
    except OSError:
        return -1


def _sha(text, n=16):
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:n]


def normalize(obj):
    """Drop volatile keys recursively so noise never trips the smart filter."""
    if isinstance(obj, dict):
        out = {}
        for key in sorted(obj):
            if str(key) in VOLATILE_KEYS:
                continue
            out[key] = normalize(obj[key])
        return out
    if isinstance(obj, list):
        return [normalize(x) for x in obj]
    return obj


def stable_hash(snapshot):
    return hashlib.sha256(
        json.dumps(normalize(snapshot), sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _short(value, n=90):
    text = json.dumps(value, sort_keys=True) if not isinstance(value, str) else value
    return text if len(text) <= n else text[: n - 1] + "~"


def diff_snapshots(old, new, prefix=""):
    """List of 'path: old -> new' strings for real changes only."""
    old_n = normalize(old) if isinstance(old, dict) else {}
    new_n = normalize(new) if isinstance(new, dict) else {}
    out = []

    def walk(a, b, path):
        if isinstance(a, dict) and isinstance(b, dict):
            for key in sorted(set(a) | set(b)):
                sub = f"{path}.{key}" if path else str(key)
                if key not in a:
                    out.append(f"{sub}: (absent) -> {_short(b[key])}")
                elif key not in b:
                    out.append(f"{sub}: {_short(a[key])} -> (absent)")
                else:
                    walk(a[key], b[key], sub)
            return
        if a != b:
            out.append(f"{path}: {_short(a)} -> {_short(b)}")

    walk(old_n, new_n, prefix)
    return out


# --------------------------------------------------------------------------- #
# smart filter
# --------------------------------------------------------------------------- #

class SmartFilter:
    """Keeps a normalized baseline and reports only real changes."""

    def __init__(self, baseline=None):
        self.baseline = normalize(baseline) if isinstance(baseline, dict) else None
        self.baseline_hash = stable_hash(self.baseline) if self.baseline is not None else ""

    def set_baseline(self, snapshot):
        self.baseline = normalize(snapshot)
        self.baseline_hash = stable_hash(self.baseline)
        return self.baseline_hash

    def diff(self, snapshot):
        """Return (changed, changes, hash). First look (no baseline) is not a change."""
        norm = normalize(snapshot)
        h = stable_hash(norm)
        if self.baseline is None:
            self.set_baseline(norm)
            return False, [], h
        changes = diff_snapshots(self.baseline, norm)
        return bool(changes), changes, h

    def commit(self, snapshot=None):
        if snapshot is not None:
            self.set_baseline(snapshot)
        return self.baseline_hash

    def export_state(self):
        return {"baseline": self.baseline, "baseline_hash": self.baseline_hash}

    def import_state(self, state):
        if isinstance(state, dict) and isinstance(state.get("baseline"), dict):
            self.baseline = state["baseline"]
            self.baseline_hash = state.get("baseline_hash") or stable_hash(self.baseline)


# --------------------------------------------------------------------------- #
# double-wake guard
# --------------------------------------------------------------------------- #

class WakeGuard:
    """One wake per window; duplicate event ids dropped; distinct nudges still fire."""

    MAX_SEEN = 512

    def __init__(self, window_seconds=300, clock=time.time):
        self.window_seconds = float(window_seconds)
        self.clock = clock
        self.last_wake_at = None
        self.seen_events = OrderedDict()

    def nudge_check(self, event_id):
        """(allowed, reason). Same event id is dropped forever; a new id is allowed."""
        if not event_id:
            return False, "empty_event"
        if event_id in self.seen_events:
            return False, "duplicate_event"
        self.seen_events[event_id] = True
        while len(self.seen_events) > self.MAX_SEEN:
            self.seen_events.popitem(last=False)
        return True, "new_event"

    def timer_block(self, now):
        if self.last_wake_at is not None and (now - self.last_wake_at) < self.window_seconds:
            return "already_woke_this_window"
        return None

    def retry_in(self, now):
        """Seconds until the timer path is allowed again (0 when it is allowed now)."""
        if self.last_wake_at is None:
            return 0.0
        return max(0.0, self.window_seconds - (float(now) - float(self.last_wake_at)))

    def record_wake(self, now):
        self.last_wake_at = float(now)

    def export_state(self):
        return {"last_wake_at": self.last_wake_at, "seen_events": list(self.seen_events.keys())}

    def import_state(self, state):
        if not isinstance(state, dict):
            return
        self.last_wake_at = state.get("last_wake_at")
        for event_id in state.get("seen_events") or []:
            self.seen_events[event_id] = True
        while len(self.seen_events) > self.MAX_SEEN:
            self.seen_events.popitem(last=False)


# --------------------------------------------------------------------------- #
# snapshot provider (builtin fallback; collector binary overrides it)
# --------------------------------------------------------------------------- #

def _devices_from(data):
    out = {}
    raw = data.get("devices") if isinstance(data, dict) else None
    for name, desc in sorted((raw or {}).items()):
        text = str(desc).lower()
        out[str(name)] = "off" if ("offline" in text or text.startswith("off")) else "on"
    return out


def _devices(cfg):
    return _devices_from(_read_json(cfg.get("device_status")))


def _headings_of(text):
    return [ln[3:].strip() for ln in text.splitlines() if ln.startswith("## ")]


def _results_head_from(text):
    for line in text.splitlines():
        if line.startswith("## "):
            return line.strip()[:120]
    return ""


def _results_head(path):
    return _results_head_from(_read_text(path))


def _cron_list(path):
    data = _read_json(path)
    items = data.get("jobs") if isinstance(data, dict) else data
    out = []
    for job in items if isinstance(items, list) else []:
        if not isinstance(job, dict):
            continue
        out.append({
            "id": job.get("id", ""), "name": job.get("name", ""),
            "schedule": job.get("schedule", ""), "enabled": bool(job.get("enabled", True)),
            "paused": bool(job.get("paused", False)), "deliver": job.get("deliver", ""),
            "last_status": job.get("last_status", ""),
        })
    return sorted(out, key=lambda x: str(x["id"]))


def _job_board(path):
    text = _read_text(path)
    rows = [ln for ln in text.splitlines() if ln.strip().startswith("|")]
    data_rows = [ln for ln in rows if not set(ln.replace("|", "").strip()) <= set("-: ")]
    flags = []
    for ln in data_rows:
        low = ln.lower()
        for token, flag in (("stale", "stale"), ("overdue", "overdue"),
                            ("check", "check_due"), ("blocked", "blocked_without_next_step")):
            if token in low:
                flags.append(f"{flag}")
    return {
        "bytes": len(text.encode("utf-8")), "rows": max(0, len(data_rows) - 1),
        "sha256": _sha(text, 64), "flags": sorted(set(flags)),
    }


def _items(text):
    return [ln.strip() for ln in text.splitlines() if ln.strip().startswith(("#", "-", "*"))]


def _mgr_results(path):
    entries = []
    for line in _read_text(path).splitlines():
        if line.startswith("## "):
            entries.append({"title": line[3:].strip()})
    return entries[-10:]


def _fleet(path):
    """Fleet status snapshot. The Updated timestamp and volatile counters are ignored
    so an auto refresh with no real change never looks like a change."""
    text = _read_text(path)
    lines = []
    for line in text.splitlines():
        low = line.strip().lower()
        if low.startswith("updated") or low.startswith("- updated"):
            continue
        line = re.sub(r"\b\d{4}-\d{2}-\d{2}\b", "<d>", line)
        line = re.sub(r"\bqueued\s+\d+\b", "queued <n>", line, flags=re.I)
        line = re.sub(r"\b\d{1,2}:\d{2}(?::\d{2})?\s*(?:PT)?\b", "<t>", line)
        line = re.sub(r"\b\d+(?:\.\d+)?\s*%\s*RAM\b", "<ram>", line, flags=re.I)
        line = re.sub(r"\b\d+\s*(?:s|sec|min|minutes?)\s*ago\b", "<age>", line, flags=re.I)
        line = re.sub(r"\b\d+\s*jobs?\b", "<jobs>", line, flags=re.I)
        lines.append(re.sub(r"\s+", " ", line.strip()))
    kept = "\n".join(lines)
    return {"lines": len(lines), "sha256": _sha(kept, 64)}


def _latest_results(results_dir, limit=5):
    """Latest job results: one scandir pass, top `limit` names, tail-only result reads."""
    out = []
    if not results_dir:
        return out
    try:
        with os.scandir(results_dir) as it:
            names = [e.name for e in it if e.is_dir()]
    except OSError:
        return out
    for name in heapq.nlargest(int(limit), names):
        rf = os.path.join(results_dir, name, "result.md")
        if not os.path.exists(rf):
            continue
        verdict = ""
        for line in _read_tail(rf, 4000).splitlines():
            if line.strip().lower().startswith("verdict:"):
                verdict = line.strip()[:120]
                break
        out.append({"job": name, "verdict": verdict})
    return out


def _claude_limit(path):
    text = _read_text(path)
    for line in text.splitlines():
        if "5h" in line.lower() or "5 hour" in line.lower():
            return {"text": line.strip()[:120]}
    return {"text": text.strip()[:120]} if text.strip() else {"text": ""}


def builtin_snapshot(cfg):
    """Fallback snapshot with the full watcher field set. Never raises on missing files.

    Each shared file is read once (device status feeds devices and router, the RESULTS
    file feeds manager_results and results_head) and folder listings use a single
    scandir pass. The snapshot sits on the startup and timer wake path, so the
    per-source cost adds up in the main chat process. A thread pool was measured
    slower here (about 11.3 ms vs 7.7 ms on Windows) because thread setup costs more
    than the small local reads it overlaps.
    """
    watch = _read_json(cfg.get("watcher_state"))
    prs = watch.get("prs") or watch.get("open_prs") or []
    prs_norm = []
    for pr in prs if isinstance(prs, list) else []:
        if isinstance(pr, dict):
            prs_norm.append(f"#{pr.get('number')}{'d' if pr.get('isDraft') or pr.get('draft') else ''}")
        else:
            prs_norm.append(str(pr))
    status = _read_json(cfg.get("device_status"))
    devices = _devices_from(status)
    router = {
        "queued": status.get("queued", 0) if isinstance(status, dict) else 0,
        "waiting_long": status.get("waiting_long", 0) if isinstance(status, dict) else 0,
        "router_running": bool(status.get("running", False)) if isinstance(status, dict) else False,
    }
    hb = _read_json(cfg.get("router_heartbeat"))
    router_freshness = {"heartbeat_at": hb.get("at", "") if isinstance(hb, dict) else ""}
    results_text = _read_text(cfg.get("results"))
    manager_results = [{"title": line[3:].strip()} for line in results_text.splitlines()
                       if line.startswith("## ")]
    out = {
        "schema": "hermes-wake-snapshot/1",
        "prs": {"count": len(prs_norm), "items": sorted(prs_norm)},
        "to": {"bytes": _size(cfg.get("to_hermes")), "sha256": _sha(_read_text(cfg.get("to_hermes")), 64)},
        "devices": {"count": len(devices), "devices": devices},
        "router": router,
        "router_freshness": router_freshness,
        "cron": {"items": _cron_list(cfg.get("cron_jobs"))},
        "job_board": _job_board(cfg.get("jobs_md")),
        "goals": {"bytes": _size(cfg.get("goals")), "items": _items(_read_text(cfg.get("goals")))},
        "manager_results": manager_results[-10:],
        "fleet_refresh": _fleet(cfg.get("fleet_md")),
        "wake_note": {"present": bool(cfg.get("wake_note") and Path(cfg["wake_note"]).exists())},
        "latest_results": _latest_results(cfg.get("results_dir")),
        "limits": {"claude": _claude_limit(cfg.get("limits_claude")),
                   "opencode": _claude_limit(cfg.get("limits_opencode"))},
        "nudges": {"inbox_dir": cfg.get("inbox_dir", ""), "results_head": _results_head_from(results_text)},
        "sources": [],
    }
    try:
        import wake_signals as _WS
        out["resultwatch"] = _WS.snapshot(cfg)
    except Exception:
        out["resultwatch"] = {"present": False}
    return out


def collector_snapshot(cfg, runner=None):
    """Run the staged collector binary when configured. Returns None when unavailable."""
    binary = cfg.get("collector_bin")
    if not binary or not Path(binary).exists():
        return None
    import subprocess
    args = [str(binary), "--out", "-"]
    if cfg.get("collector_config"):
        args += ["--config", str(cfg["collector_config"])]
    run = runner or subprocess.run
    try:
        proc = run(args, capture_output=True, text=True, timeout=float(cfg.get("collector_timeout_s", 15)))
    except Exception:
        return None
    if getattr(proc, "returncode", 1) != 0:
        return None
    try:
        data = json.loads(proc.stdout)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


# --------------------------------------------------------------------------- #
# wake note adapter (uses wake_note module; never crashes on missing/corrupt)
# --------------------------------------------------------------------------- #

class WakeNoteAdapter:
    def __init__(self, module, path, tz_offset=-8):
        self.module = module
        self.path = path
        self.tz = _tz(tz_offset)

    def _now_dt(self, ts):
        return datetime.fromtimestamp(ts, self.tz).replace(microsecond=0)

    def read(self, ts):
        """Return (note, status, raw_status, warnings). Never raises."""
        if not self.path or self.module is None:
            return None, "absent", "absent", []
        try:
            res = self.module.load_note(self.path, now=self._now_dt(ts), tz=self.tz, recover=True, merge=True)
            raw = getattr(res, "status", "ok")
            status = {"ok": "ok", "rebuilt_missing": "missing", "rebuilt_corrupt": "corrupt"}.get(raw, raw)
            return res.note, status, raw, list(getattr(res, "warnings", []) or [])
        except Exception as exc:
            return None, "error", "error", [f"note read failed: {exc}"]

    def note_hash(self, note):
        if note is None or self.module is None:
            return ""
        try:
            return self.module.note_hash(note)
        except Exception:
            return ""

    def _put(self, note, dt):  # re-read disk first so edits made during a wake survive
        try:
            fn = getattr(self.module, "save_note_merging", None) or self.module.save_note
            res = fn(self.path, note, now=dt, tz=self.tz)
            return bool(getattr(res, "ok", False)), getattr(res, "reason", "") or "ok"
        except Exception as exc:
            return False, f"write_failed: {exc}"

    def record_wake(self, note, ts, reason, changes, checked=0, spoke=False, quiet=False, entry=False):
        if note is None or self.module is None or not self.path:
            return False, "no_note"
        try:
            dt = self._now_dt(ts)
            names = [n for n in dict.fromkeys(
                str(c).split("nudge:", 1)[-1].split(":", 1)[0].strip()[:40] for c in changes or []) if n]
            did = self.module._one_line(f"checked {checked} signals; changed: {', '.join(names[:5]) or 'none'}; spoke: {'yes' if spoke else 'no'}")
            head = self.module.fmt_pt_heading(dt) + (" (timer)" if quiet else " (wake)")
            if entry:
                self.module.append_session_note(note, head.replace("wake", "restart"),
                    ["- did: restarted, I'm back", "- needs: one-line message to Boss"])
                return self._put(note, dt)
            line = "- did: " + did
            last = note.session_notes[-1] if note.session_notes else None
            if quiet and last is not None and str(last.heading).endswith("(timer)"):
                last.heading, last.body = head, (list(last.body) + [line])[-12:]
            else:
                self.module.append_session_note(note, head, [line])
            return self._put(note, dt)
        except Exception as exc:
            return False, f"write_failed: {exc}"


# --------------------------------------------------------------------------- #
# file nudge source (orchestrator handoff inbox + RESULTS-FOR-HERMES.md)
# --------------------------------------------------------------------------- #

class FileNudgeSource:
    """Scan the handoff inbox, RESULTS-FOR-HERMES.md and job status files for changes.

    Events fire for a new inbox file, a new '## ' results heading, a job state change
    inside an existing results section (state/verdict) and a jobdir status state or loops
    change, so a state-only change is acted on instead of missed. First sight of a job or
    jobdir only records its baseline and does not fire.

    The poll loop runs every nudge_poll_seconds (2 s) inside the main chat process.
    The RESULTS file headings are cached against (mtime_ns, size) so an unchanged
    file costs one stat and a changed one is read once instead of twice. The inbox
    listing is a light scandir and is not cached: Windows updates directory mtimes
    lazily, and a new handoff must fire on the next poll, not a second late.
    Cache caveat: a same-length rewrite that lands in the same filesystem timestamp
    tick can share (mtime_ns, size) and be missed; inbox is never cached for that reason.
    """

    def __init__(self, inbox_dir="", results_path="", jobs_dir=""):
        self.inbox_dir = inbox_dir
        self.results_path = results_path
        self.jobs_dir = jobs_dir
        self.inbox_seen = set()
        self.results_seen = set()
        self.results_sig = {}
        self.jobdir_sig = {}
        self.result_seq = 0
        self.sig_primed = False
        self.primed = False
        self._head_sig = None
        self._head_cache = None

    def _inbox_names(self):
        if not self.inbox_dir:
            return []
        try:
            with os.scandir(self.inbox_dir) as it:
                # Files written by this plugin's own hyper handoff never count as a new handoff
                # nudge: acting must not wake the chat a second time for our own instruction.
                return sorted(e.name for e in it if e.is_file()
                              and not e.name.startswith("hyper-") and not e.name.endswith(".tmp"))
        except OSError:
            return []

    def _results_text(self):
        """RESULTS-FOR-HERMES.md text cached against (mtime_ns, size); one read per change."""
        if not self.results_path:
            return ""
        try:
            st = os.stat(self.results_path)
            sig = (st.st_mtime_ns, st.st_size)
        except OSError:
            self._head_sig, self._head_cache = None, None
            return ""
        if sig == self._head_sig and self._head_cache is not None:
            return self._head_cache
        text = _read_text(self.results_path)
        self._head_sig, self._head_cache = sig, text
        return text

    def _headings(self):
        return [ln[3:].strip() for ln in self._results_text().splitlines() if ln.startswith("## ")]

    def _states(self):
        try:
            import wake_signals as _WS
            return _WS.job_states(self._results_text())
        except Exception:
            return {}

    def _jobdirs(self):
        jd = self.jobs_dir
        if not jd or not Path(jd).is_dir():
            return {}
        try:
            dirs = sorted(p for p in Path(jd).iterdir() if p.is_dir())
        except OSError:
            return {}
        cache = getattr(self, "_jobdir_cache", None)
        if not isinstance(cache, dict):
            cache = {}
            self._jobdir_cache = cache
        UNREAD = object()

        def sig_of(path):
            try:
                st = os.stat(path)
                return (st.st_mtime_ns, st.st_size)
            except OSError:
                return None

        def read_status(sp):
            try:
                txt = Path(sp).read_text(encoding="utf-8-sig")
            except OSError:
                return UNREAD
            if not txt.strip():
                return {}
            try:
                data = json.loads(txt)
            except Exception:
                return UNREAD
            return data if isinstance(data, dict) else {}

        def read_progress(pm):
            try:
                return Path(pm).read_text(encoding="utf-8", errors="replace")
            except OSError:
                return UNREAD

        out, seen = {}, set()
        for d in dirs:
            key = str(d)
            seen.add(key)
            sp = d / "status.json"
            pm = d / "progress.md"
            sig = (sig_of(sp), sig_of(pm))
            hit = cache.get(key)
            if hit is not None and hit[0] == sig:
                jid, entry = hit[1], hit[2]
            else:
                data = read_status(sp) if sig[0] is not None else {}
                pmtext = read_progress(pm) if sig[1] is not None else ""
                if data is UNREAD or pmtext is UNREAD:
                    # An existing file could not be read or parsed right now (for example a Windows
                    # sharing violation): keep the previous entry as the baseline and do not cache the
                    # failed read, so the next poll re-reads with the same signature.
                    if hit is not None:
                        out[hit[1]] = dict(hit[2]) if hit[2] else {}
                    continue
                if not data and not pmtext:
                    cache[key] = (sig, "", None)
                    continue
                jid = str(data.get("id") or d.name)[:80]
                state = str(data.get("state") or data.get("status") or "").strip().lower()[:24]
                if not state and pmtext:
                    m = re.search(r"\b(?:state|status)\s*[:=]\s*([a-z_][a-z_-]{0,23})", pmtext, re.I)
                    state = m.group(1).lower() if m else ""
                loops = ""
                if data.get("loops") is not None:
                    loops = "%s/%s" % (data.get("loops"), data.get("loops_total", data.get("loops")))
                entry = {"state": state, "loops": loops}
                cache[key] = (sig, jid, entry)
            if entry is None:
                continue
            out[jid] = dict(entry)
        for stale in [k for k in list(cache) if k not in seen]:
            cache.pop(stale, None)
        return out

    def prime(self):
        self.inbox_seen = set(self._inbox_names())
        self.results_seen = set(self._headings())
        self.results_sig = self._states()
        self.jobdir_sig = self._jobdirs()
        self.sig_primed = True
        self.primed = True

    def _state_changes(self, kind, prev, cur, fields, label):
        events = []
        if not self.sig_primed:
            return events  # migrated old state: baseline silently, no burst
        for key in sorted(cur):
            if key not in prev:
                continue  # first sight is a new job (heading/new-job event), not a state change
            old, new = prev.get(key) or {}, cur[key]
            parts = []
            for f in fields:
                a, b = old.get(f) or "", new.get(f) or ""
                if a != b:
                    parts.append("%s %s->%s" % (f, a or "(none)", b or "(none)"))
            if not parts:
                continue
            chip = "; ".join(parts)
            self.result_seq += 1
            tag = "%s:%s:%s" % (kind, key[:60], chip.replace(" ", "")[:50])
            events.append({"id": "%s#%d" % (tag, self.result_seq),
                           "detail": "%s %s %s" % (label, key[:60], chip), "kind": kind})
        return events

    def poll(self):
        """New files/headings or job state changes become events; unchanged rescan is silent."""
        if not self.primed:
            self.prime()
            return []
        events = []
        names = self._inbox_names()
        for name in names:
            if name not in self.inbox_seen:
                events.append({"id": f"handoff:{name}", "detail": name, "kind": "handoff"})
        self.inbox_seen = set(names)
        heads = self._headings()
        for heading in heads:
            if heading and heading not in self.results_seen:
                events.append({"id": f"result:{heading[:80]}", "detail": heading[:120], "kind": "result"})
        self.results_seen = set(heads)
        states = self._states()
        events += self._state_changes("result_state", self.results_sig, states,
                                      ("state", "verdict"), "result")
        self.results_sig = states
        jdirs = self._jobdirs()
        events += self._state_changes("jobdir_state", self.jobdir_sig, jdirs,
                                      ("state", "loops"), "job")
        self.jobdir_sig = jdirs
        self.sig_primed = True
        return events


# --------------------------------------------------------------------------- #
# quiet hour exemptions
# --------------------------------------------------------------------------- #

_BROKEN_RE = re.compile(r"\b(?:failed|fail|blocked|block|stuck|offline|off|down|broken|error)\b", re.I)


def _change_broken(change):
    """True when a change line's new value looks broken (failed job, offline device)."""
    text = str(change or "")
    if "->" not in text:
        return False
    new = text.rsplit("->", 1)[1]
    if "(absent)" in new and ("jobdir:" in text or "fleet" in text):
        return True
    return bool(_BROKEN_RE.search(new))


_RAW_TEXT_PREFIXES = ("resultwatch.", "manager_results", "nudges.results_head")


def _raw_text_line(change):
    """Diff line that carries raw report or result text instead of a status field."""
    path = str(change or "").split(":", 1)[0]
    return path.startswith(_RAW_TEXT_PREFIXES)


def _resultwatch_broken(old_snapshot, new_snapshot):
    """Use wake_signals.classify flags for broken job/device/limit changes."""
    try:
        import wake_signals as _WS
    except Exception:
        return False
    old = (old_snapshot or {}).get("resultwatch") if isinstance(old_snapshot, dict) else None
    new = (new_snapshot or {}).get("resultwatch") if isinstance(new_snapshot, dict) else None
    if not isinstance(old, dict) or not isinstance(new, dict):
        return False
    for key in sorted(set(old) | set(new)):
        if old.get(key) == new.get(key):
            continue
        try:
            if _WS.classify(key, old.get(key), new.get(key)).get("broken"):
                return True
        except Exception:
            pass
    return False


def quiet_exemptions(note, snapshot, nudge_detail="", today=None):
    """Return tags like ['quiet_exemption:finished_report', 'quiet_exemption:due_item']."""
    tags = []
    today = today or date.today()
    snap = snapshot if isinstance(snapshot, dict) else {}
    exempt = snap.get("quiet_exempt") or snap.get("exemptions") or {}
    if isinstance(exempt, dict):
        if exempt.get("finished_report"):
            tags.append("quiet_exemption:finished_report")
        if exempt.get("due_item"):
            tags.append("quiet_exemption:due_item")
    blob = str(nudge_detail or "").lower()
    if "finished report" in blob and "quiet_exemption:finished_report" not in tags:
        tags.append("quiet_exemption:finished_report")
    if "due item" in blob and "quiet_exemption:due_item" not in tags:
        tags.append("quiet_exemption:due_item")
    if note is not None:
        bg = getattr(note, "background", []) or []
        if any("finished report" in str(getattr(b, "text", "")).lower() for b in bg):
            if "quiet_exemption:finished_report" not in tags:
                tags.append("quiet_exemption:finished_report")
        for sn in getattr(note, "session_notes", []) or []:
            text = " ".join(str(x) for x in getattr(sn, "body", []))
            if "finished report" in text.lower():
                if "quiet_exemption:finished_report" not in tags:
                    tags.append("quiet_exemption:finished_report")
        for todo in getattr(note, "todos", []) or []:
            due = str(getattr(todo, "due", "none"))
            status = str(getattr(todo, "status", "open"))
            if status != "done" and due not in ("", "none"):
                try:
                    if date.fromisoformat(due) <= today:
                        if "quiet_exemption:due_item" not in tags:
                            tags.append("quiet_exemption:due_item")
                except ValueError:
                    pass
    return tags


# --------------------------------------------------------------------------- #
# engine
# --------------------------------------------------------------------------- #

def _load_hyper_module():
    """The plugin's own hyper_proactive module. The orchestrator folder has a different
    module with the same name on its path, so never trust a bare import that may pick it up."""
    try:
        import hyper_proactive as HP
        if hasattr(HP, "HyperProactive"):
            return HP
    except ImportError:
        pass
    import importlib.util
    path = Path(__file__).with_name("hyper_proactive.py")
    spec = importlib.util.spec_from_file_location("hermes_wake_hyper_proactive", str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _append_board_row(path, wid, idem_key, goal, now, tz):
    """Append one row to the job board table (JOBS.md). Never adds a second row for the
    same idem_key. Returns True when the row is present (written or already there)."""
    p = str(path or "").strip()
    if not p:
        return False
    bp = Path(p)
    text = _read_text(p)
    lines = text.splitlines()
    marker = str(idem_key)
    for ln in lines:
        if ln.strip().startswith("|") and marker and marker in ln:
            return True  # one board row per handed-off incident
    today = datetime.fromtimestamp(float(now), tz).date()
    due = (today + timedelta(days=1)).isoformat()
    cells = [str(wid), " ".join(str(goal or "").split()).replace("|", "/"),
             "orchestrator (2-min wake handoff)", "queued (hyper handoff)",
             today.isoformat(), due, due, "no",
             "orchestrator plans and dispatches it from the inbox",
             f"inbox file hyper-{wid}.json; idem {marker}"]
    row = "| " + " | ".join(cells) + " |"
    header_idx = last_idx = -1
    for i, ln in enumerate(lines):
        if ln.lstrip().startswith("|"):
            low = ln.lower()
            if header_idx == -1 and "id" in low and "next check" in low:
                header_idx = i
                last_idx = i
            elif header_idx != -1 and i == last_idx + 1:
                last_idx = i
    if header_idx == -1:
        while lines and not lines[-1].strip():
            lines.pop()
        lines.extend(["", BOARD_HEADER, BOARD_SEP, row, ""])
    else:
        lines.insert(last_idx + 1, row)
    try:
        bp.parent.mkdir(parents=True, exist_ok=True)
        tmp = bp.with_name(bp.name + ".tmp")
        tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
        os.replace(tmp, bp)
        return True
    except OSError:
        return False


def _handoff_seen(inbox_dir, idem_key, fp, max_age_s):
    """True when the same incident (stable idem_key or fingerprint) already has a handoff
    waiting in the inbox, or one the orchestrator finished recently. Never keyed on the
    timestamped file name, so re-acting in a later second cannot write a second instruction."""
    d = Path(inbox_dir)
    now = time.time()
    for folder, pattern, check_age in ((d, "hyper-*.json", False),
                                       (d.parent / "processed", "hyper-*.json", True)):
        if not folder.is_dir():
            continue
        for f in sorted(folder.glob(pattern)):
            if check_age:
                try:
                    if now - f.stat().st_mtime > max_age_s:
                        continue
                except OSError:
                    continue
            try:
                old = json.loads(f.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                continue
            if not isinstance(old, dict):
                continue
            if old.get("idem_key") == idem_key or (fp and old.get("fingerprint") == fp):
                if validate_work_instruction(old):
                    return True
                continue  # an incomplete old handoff never counts as accepted
    return False


def validate_work_instruction(ins):
    """Match the orchestrator inbox acceptance checks (to=orchestrator, id, goal) plus the
    fields the orchestrator plan needs from an instruction: the hermes-work-instruction/1
    schema and non-empty done_means and boss_words."""
    if not isinstance(ins, dict):
        return False
    if ins.get("schema") != "hermes-work-instruction/1":
        return False
    if ins.get("from") != "hermes-wake-hyper" or ins.get("to") != "orchestrator":
        return False
    if not re.match(r"^[A-Za-z0-9_-]{1,80}$", str(ins.get("id") or "")):
        return False
    for key in ("goal", "done_means", "boss_words"):
        v = ins.get(key)
        if not isinstance(v, str) or not v.strip():
            return False
    return True


def hyper_handoff_act(cfg):
    """Default hyper action: hand one plain instruction to the orchestrator inbox.

    The wake plugin never restarts a machine and never edits the live queue itself. Writing a
    hermes-work-instruction/1 handoff into the orchestrator inbox is the supported action: the
    orchestrator tick picks it up within seconds and relaunches, re-routes or dispatches.
    Returns None when no inbox path is configured (the wake turn then states what is needed).
    """
    inbox = str((cfg or {}).get("inbox_dir") or "").strip()
    if not inbox:
        return None
    goals = {
        "fix": "Worker gateway {t} looks down or broken. Check it and bring it back without restarting any machine.",
        "relaunch": "Job {t} looks blocked or failed. Check why and relaunch or re-route it now.",
        "start_next_todo": "Nothing is running and work is waiting. Start the next open todo {t} now.",
    }
    done_means = {
        "fix": "Worker gateway {t} reads healthy again in the next status check and result.md shows the check output.",
        "relaunch": "Job {t} is running again or a fresh attempt is queued; result.md names the new job folder and the plan shows it queued or running.",
        "start_next_todo": "The next open todo {t} has a job folder and a plan showing it queued or running.",
    }
    boss_words = {
        "fix": "Automatic 2-minute wake found worker gateway {t} looks down or broken. Fix it now, without restarting any machine.",
        "relaunch": "Automatic 2-minute wake found job {t} looks blocked or failed. Check why and get it running again now.",
        "start_next_todo": "Automatic 2-minute wake found nothing running and work waiting. Start the next open todo {t} now.",
    }
    ttl = float((cfg or {}).get("hyper_handled_ttl_seconds") or HYPER_HANDLED_TTL_S)

    def act(kind, target):
        kind = str(kind)
        template = goals.get(kind)
        if not template:
            return False
        d = Path(inbox)
        d.mkdir(parents=True, exist_ok=True)
        fp = hashlib.sha1((kind + ":" + str(target)).encode("utf-8")).hexdigest()
        idem_key = f"hyper-{kind}-{target}"
        if _handoff_seen(inbox, idem_key, fp, ttl):
            return True  # the same incident already has a handoff: never write it twice
        now = datetime.now(timezone.utc)
        tz = _tz((cfg or {}).get("note_tz_offset", -8))
        base_wid = f"W-{now.astimezone(tz):%Y%m%d-%H%M%S}-{fp[:6]}"
        wid, n = base_wid, 2
        path = d / ("hyper-" + wid + ".json")  # prefix: the wake nudge source skips our own files
        while path.exists():  # a different incident claimed this id in the same second
            wid = f"{base_wid}-{n}"
            path = d / ("hyper-" + wid + ".json")
            n += 1
        goal = template.format(t=str(target))
        ins = {"schema": "hermes-work-instruction/1", "id": wid, "from": "hermes-wake-hyper",
               "to": "orchestrator", "created": now.isoformat(timespec="seconds"), "fingerprint": fp,
               "idem_key": idem_key, "boss_words": boss_words[kind].format(t=str(target)), "goal": goal,
               "parts": [], "context": "sent by the 2-minute wake", "done_means": done_means[kind].format(t=str(target)),
               "priority": "high"}
        if not validate_work_instruction(ins):
            return False
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(ins, indent=2), encoding="utf-8")
        os.replace(tmp, path)
        # Only mark handled and report success after the written file reads back complete.
        try:
            written = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        if not validate_work_instruction(written):
            return False
        _append_board_row((cfg or {}).get("jobs_md"), wid, idem_key, goal, time.time(), tz)
        return True

    return act


class WakeEngine:
    """One wake cycle. sink(prompt, meta) is the ONLY output path, hidden meta only."""

    def __init__(self, sink, cfg=None, clock=time.time, note_module=None,
                 snapshot_provider=None, state_path=None, runner=None):
        self.cfg = dict(DEFAULTS, **(cfg or {}))
        self.sink = sink
        self.clock = clock
        self.note_module = note_module
        self.snapshot_provider = snapshot_provider
        self.runner = runner
        self.state_path = Path(state_path) if state_path else None
        self.interval = float(self.cfg["interval_seconds"])
        self.tz = _tz(self.cfg.get("note_tz_offset", -8))
        self.filter = SmartFilter()
        self.guard = WakeGuard(window_seconds=self.interval, clock=clock)
        self.nudges = FileNudgeSource(self.cfg.get("inbox_dir", ""), self.cfg.get("results", ""),
                                      self.cfg.get("jobs_dir") or self.cfg.get("results_dir") or "")
        self.notes = WakeNoteAdapter(note_module, self.cfg.get("wake_note", ""),
                                     self.cfg.get("note_tz_offset", -8))
        self.pending = []
        self.last_timer_check = None
        self.last_note_hash = ""
        self.baseline_done = False
        self._primed_once = False
        self._nudges_preprimed = False
        self.nudge_prime_error = ""
        self.sink_calls = 0
        self.chat_calls = []  # stays empty: the engine has no chat path
        self.history = []
        self.had_state, self.had_baseline_done, self.restart_pending = False, False, False
        self.turn_active, self.turn_active_since = False, None
        self.delivery_retry_at = 0.0
        self.delivery_failures = 0
        self._deferred_logged = set()
        self.hyper_state = {}
        self.last_report_marker = ""
        self.hyper_handled = {}       # key -> handled_at epoch (bounded: TTL + cap)
        self.hyper_error = ""
        self.hyper_errors = []
        self._load_state()

    def set_turn_active(self, active, now=None):
        self.turn_active = bool(active)
        self.turn_active_since = (self.clock() if now is None else float(now)) if active else None

    def _turn_busy(self, now):
        win = float(self.cfg.get("turn_active_seconds") or 0)
        busy = self.turn_active and (now - (self.turn_active_since or now)) < win
        self.turn_active = busy
        return busy

    # ---- state ---- #
    def _load_state(self):
        if not self.state_path:
            return
        st = _read_json(str(self.state_path))
        if not isinstance(st, dict) or not st:
            return
        self.had_state = True
        self.restart_pending = bool(st.get("restart_pending"))
        self.filter.import_state(st.get("filter") or {})
        self.guard.import_state(st.get("guard") or {})
        self.last_note_hash = st.get("last_note_hash") or ""
        self.had_baseline_done = bool(st.get("baseline_done"))
        self.baseline_done = False  # a new process always re-primes; had_baseline_done drives restart announce
        if isinstance(st.get("nudges"), dict):
            nd = st["nudges"]
            self.nudges.inbox_seen = set(nd.get("inbox_seen") or [])
            self.nudges.results_seen = set(nd.get("results_seen") or [])
            self.nudges.results_sig = dict(nd.get("results_sig") or {})
            self.nudges.jobdir_sig = dict(nd.get("jobdir_sig") or {})
            self.nudges.result_seq = int(nd.get("result_seq") or 0)
            self.nudges.sig_primed = bool(nd.get("sig_primed"))
            self.nudges.primed = bool(nd.get("primed"))
        if st.get("last_timer_check") is not None:
            self.last_timer_check = st["last_timer_check"]
        if isinstance(st.get("hyper_active"), dict):
            self.hyper_state = st["hyper_active"]
        self.last_report_marker = str(st.get("last_report_marker") or "")
        hh = st.get("hyper_handled")
        ttl = float(self.cfg.get("hyper_handled_ttl_seconds") or HYPER_HANDLED_TTL_S)
        cutoff = self.clock() - ttl
        if isinstance(hh, dict):
            self.hyper_handled = {str(k): float(v) for k, v in hh.items()
                                  if isinstance(v, (int, float)) and float(v) >= cutoff}
        elif isinstance(hh, list):
            # legacy list form: keep the keys, stamped now so they still expire later
            self.hyper_handled = {str(x): self.clock() for x in hh if str(x)}

    def _save_state(self):
        if not self.state_path:
            return
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "filter": self.filter.export_state(),
                "guard": self.guard.export_state(),
                "last_note_hash": self.last_note_hash,
                "baseline_done": self.baseline_done,
                "last_timer_check": self.last_timer_check,
                "nudges": {
                    "inbox_seen": sorted(self.nudges.inbox_seen),
                    "results_seen": sorted(self.nudges.results_seen),
                    "results_sig": self.nudges.results_sig,
                    "jobdir_sig": self.nudges.jobdir_sig,
                    "result_seq": self.nudges.result_seq,
                    "sig_primed": self.nudges.sig_primed,
                    "primed": self.nudges.primed,
                },
                "sink_calls": self.sink_calls,
                "restart_pending": self.restart_pending,
                "hyper_active": self.hyper_state,
                "last_report_marker": self.last_report_marker,
                "hyper_handled": self.hyper_handled,
            }
            self.state_path.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")
        except OSError:
            pass

    # ---- inputs ---- #
    def nudge(self, event_id, detail=""):
        """Queue a direct nudge (e.g. Boss message). Deduped by event id."""
        if not event_id:
            return False
        for ev in self.pending:
            if ev["id"] == event_id:
                return False
        self.pending.append({"id": str(event_id), "detail": str(detail or ""), "kind": "direct"})
        return True

    def _collect_snapshot(self):
        cfg = self.cfg
        if self.snapshot_provider is not None:
            try:
                snap = self.snapshot_provider(cfg)
                if isinstance(snap, dict):
                    return snap
            except Exception:
                pass
        snap = collector_snapshot(cfg, runner=self.runner)
        if isinstance(snap, dict):
            return snap
        try:
            return builtin_snapshot(cfg)
        except Exception as exc:
            return {"schema": "hermes-wake-snapshot/1", "error": f"snapshot failed: {exc}",
                    "sources": []}

    def _save_scan(self, dec):
        """Persist the snapshot the nudge wake scanned, instead of re-reading sources (a change
        landing between the two scans would be marked seen without ever reaching a prompt)."""
        try:
            import wake_signals as _WS
        except Exception:
            return
        cfg = dict(self.cfg)
        if self.state_path and not cfg.get("scan_state"):
            cfg["scan_state"] = str(self.state_path.with_name(self.state_path.stem + "-scan.json"))
        try:
            _WS.save_scan_state(cfg, dec)
        except Exception:
            pass

    def _scan(self, now, save=True):
        """Run wake_signals.scan for this tick (persists its own state beside engine state)."""
        try:
            import wake_signals as _WS
        except Exception:
            return None
        cfg = dict(self.cfg)
        if self.state_path and not cfg.get("scan_state"):
            cfg["scan_state"] = str(self.state_path.with_name(self.state_path.stem + "-scan.json"))
        try:
            return _WS.scan(cfg, now=float(now), save=save)
        except Exception:
            return None

    def _ensure_fields(self, snap):
        """Guarantee every watcher field key exists (missing sources are not fatal)."""
        out = dict(snap or {})
        for key in WATCHER_FIELDS:
            out.setdefault(key, {"present": False} if key not in ("sources",) else [])
        return out

    # ---- baseline ---- #
    def prime_nudges(self):
        """Cheap nudge baseline only: inbox listing and RESULTS headings, no note, collector or snapshot.

        The plugin calls this from register() so a handoff or new RESULTS heading that arrives
        while the slow prime runs in the background thread is still detected on a later poll.
        """
        self.nudges.prime()
        self._nudges_preprimed = bool(self.nudges.primed)

    def prime(self, now=None):
        """First look: establish baselines without waking or posting anything."""
        now = self.clock() if now is None else float(now)
        fallback_nudge_prime = False
        if not (self._nudges_preprimed or self.nudges.primed):
            # prime_nudges() did not run or failed in register(): prime here and report it.
            self.nudges.prime()
            fallback_nudge_prime = True
        self._nudges_preprimed = False
        note, status, raw, _warn = self.notes.read(now)
        rst = self.had_state and self.had_baseline_done and self.cfg.get("restart_announce", True)
        if rst:  # after a restart
            self.restart_pending = bool(self.notes.record_wake(note, now, "restart", [], entry=True)[0])
        self.last_note_hash = self.notes.note_hash(note)
        snap = self._ensure_fields(self._collect_snapshot())
        self.filter.set_baseline(snap)
        self._scan(now)
        self.last_timer_check = now
        self.baseline_done = True
        self._primed_once = True
        self._save_state()
        out = {"fired": False, "reason": "prime", "suppressed": "baseline", "restarted": rst,
               "note_status": status, "at": fmt_pt(now), "sink_calls": self.sink_calls}
        if fallback_nudge_prime:
            out["nudge_prime_fallback"] = True
            if self.nudge_prime_error:
                out["nudge_prime_error"] = self.nudge_prime_error
        return out

    # ---- poll ---- #
    def poll(self, now=None):
        """Poll nudges and the timer. Returns a result dict, or None when idle."""
        now = self.clock() if now is None else float(now)
        # Prime once per process even when a persisted state already has
        # baseline_done=true: that is exactly the restart case, where prime()
        # announces the restart and re-baselines the snapshot, note and scan.
        if not self._primed_once or not self.baseline_done:
            return self.prime(now)

        if now < self.delivery_retry_at:  # back off after a refused wake delivery
            return None

        if self.restart_pending:  # restart announce
            self.restart_pending = False
            return self._fire("restart", now, False, changes=["restart: came back online"])

        # nudges: duplicate, turn, cooldown
        events = self.nudges.poll() + self.pending
        self.pending = []
        cd = float(self.cfg.get("nudge_cooldown_seconds") or 0)
        blocked = None
        for idx, ev in enumerate(events):
            ok, why = self.guard.nudge_check(ev["id"])
            if ok:
                busy = self._turn_busy(now)
                if not busy and not (cd and self.guard.last_wake_at and now - self.guard.last_wake_at < cd):
                    # Keep any events not yet examined for the next poll so one firing nudge
                    # never drops the other nudges collected in the same poll.
                    if idx + 1 < len(events):
                        self.pending.extend(events[idx + 1:])
                    self._deferred_logged = {k for k in self._deferred_logged if k[0] != ev["id"]}
                    return self._fire(f"nudge:{ev['id']}", now, False,
                                      nudge_detail=ev.get("detail", ""), event_id=ev["id"],
                                      event_kind=ev.get("kind", "direct"))
                why = "turn_active" if busy else "nudge_cooldown"
                kind = ev.get("kind", "direct")
                if why == "turn_active" and kind in ("boss_message", "direct", "timer"):
                    # The active turn already handles Boss's message/direct nudge: consume it
                    # so no extra wake fires after the turn has answered.
                    self._deferred_logged = {k for k in self._deferred_logged if k[0] != ev["id"]}
                else:
                    # Not fired yet: keep the event pending and let a later poll try it again,
                    # so cooldown or a busy turn never consumes a handoff or result nudge.
                    self.guard.seen_events.pop(ev["id"], None)
                    if not any(str(p.get("id")) == str(ev["id"]) for p in self.pending):
                        self.pending.append({"id": ev["id"], "detail": ev.get("detail", ""),
                                             "kind": kind})
            blocked = {"fired": False, "reason": f"nudge:{ev['id']}", "suppressed": why, "changes": [],
                       "at": fmt_pt(now), "injected": False, "hidden": True, "sink_calls": self.sink_calls}
            # Log a deferral once per (event, reason), not on every poll while it stays blocked.
            dkey = (ev["id"], why)
            if dkey not in self._deferred_logged:
                self._deferred_logged.add(dkey)
                self.history.append(dict(blocked))
        if blocked is not None:
            self._save_state()
            return blocked

        # 2) timer path every interval_seconds.
        if self.last_timer_check is None:
            self.last_timer_check = now
        if (now - self.last_timer_check) < self.interval:
            return None
        self.last_timer_check = now
        block = self.guard.timer_block(now)
        if block:
            # Keep filter and scan state uncommitted so the change fires once the guard frees up.
            # Retry right when the window frees instead of a whole interval later: a nudge wake
            # that landed inside the window must not skip the next 2-minute check.
            wait = self.guard.retry_in(now)
            self.last_timer_check = now - self.interval + min(self.interval, wait)
            self._save_state()
            return {"fired": False, "reason": "timer", "suppressed": block, "changes": [],
                    "retry_in_s": round(wait, 3),
                    "at": fmt_pt(now), "injected": False, "hidden": True, "sink_calls": self.sink_calls}

        snap = self._ensure_fields(self._collect_snapshot())
        note, note_status, _raw, _warn = self.notes.read(now)
        note_hash = self.notes.note_hash(note)
        note_changed = bool(self.last_note_hash) and note_hash != self.last_note_hash

        # wake_signals decision for this tick (persists its own snapshot state)
        dec = self._scan(now)
        scan_wake = bool(dec and dec.get("wake"))
        scan_exempt = (dec or {}).get("exempt") if scan_wake else None
        scan_summary = str((dec or {}).get("summary") or "")
        hres = self._hyper_tick(snap, note, now)  # 2-minute hyper wake: act first, then report
        hyper_line = str((hres or {}).get("report") or "")

        # quiet hours: timer suppressed unless exempt (finished report / due item / broken)
        if in_quiet_hours(now, self.cfg["quiet_start_hour"], self.cfg["quiet_end_hour"]):
            tags = quiet_exemptions(note, snap, today=pt_now(now).date())
            _changed, qchanges, _qh = self.filter.diff(snap)
            other = [c for c in qchanges if not str(c).startswith("resultwatch")]
            broken = (scan_exempt == "broken"
                      or any(_change_broken(c) for c in qchanges if not _raw_text_line(c))
                      or _resultwatch_broken(self.filter.baseline, snap))
            if broken and "quiet_exemption:broken" not in tags:
                tags.append("quiet_exemption:broken")
            if scan_exempt == "finished_report" and "quiet_exemption:finished_report" not in tags:
                tags.append("quiet_exemption:finished_report")
            if scan_exempt == "due" and "quiet_exemption:due_item" not in tags:
                tags.append("quiet_exemption:due_item")
            if hyper_line and "quiet_exemption:hyper_action" not in tags:
                tags.append("quiet_exemption:hyper_action")
            if not tags:
                return self._suppressed("quiet_hours", now, snap, note_status, note)
            changes = other + ([scan_summary] if scan_wake and scan_summary else []) + ([hyper_line] if hyper_line else []) + tags
            if note_changed:
                changes.append("wake_note")
            return self._fire("timer", now, is_timer=True, snapshot=snap, changes=changes,
                              note=note, note_status=note_status, nudge_detail=",".join(tags))

        changed, changes, _h = self.filter.diff(snap)
        if dec is not None:
            # Wake on any real change: wake_signals milestones plus non-resultwatch fields.
            other = [c for c in changes if not str(c).startswith("resultwatch")]
            if scan_wake:
                other.append(scan_summary or "resultwatch change")
            changes = other
            changed = bool(changes)
        if note_changed:
            changes.append("wake_note")
            changed = True
        if hyper_line:
            changes.append(hyper_line)
            changed = True
        if not changed:
            return self._suppressed("no_change", now, snap, note_status, note)

        return self._fire("timer", now, is_timer=True, snapshot=snap, changes=changes,
                          note=note, note_status=note_status)

    def _suppressed(self, why, now, snap, note_status, note=None):
        self.filter.commit(snap)
        wrote, _wr = self.notes.record_wake(note, now, "timer", [], checked=self._checked(snap), quiet=True)
        if wrote:
            self.last_note_hash = self.notes.note_hash(note)
        res = {"fired": False, "reason": "timer", "suppressed": why, "changes": [], "at": fmt_pt(now),
               "note_status": note_status, "injected": False, "hidden": True, "note_written": wrote,
               "sink_calls": self.sink_calls}
        self.history.append(dict(res))
        self._save_state()
        return res

    def _checked(self, snap):
        return sum(k in (snap or {}) for k in WATCHER_FIELDS) or len(snap or {})

    def _orchestrator_dir(self):
        """Folder holding hyper_active.py. Host-agnostic: config first, then the results parent."""
        cfg = self.cfg
        cands = [str(cfg.get("orchestrator_dir") or "").strip()]
        results = str(cfg.get("results") or "").strip()
        if results:
            cands.append(str(Path(results).parent))
        cands.append(str(Path(__file__).resolve().parents[2] / "orchestrator"))
        for cand in cands:
            if cand and (Path(cand) / "hyper_active.py").exists():
                return Path(cand)
        return None

    def _sync_hyper_handled(self, now):
        """Persist handled keys with timestamps, expiring old ones and capping the total
        so wake.json cannot grow forever. Keys the incident no longer reports are dropped."""
        if getattr(self, "hyper", None) is None:
            return
        live = {str(k) for k in self.hyper.handled}
        ttl = float(self.cfg.get("hyper_handled_ttl_seconds") or HYPER_HANDLED_TTL_S)
        cap = int(self.cfg.get("hyper_handled_max") or HYPER_HANDLED_MAX)
        cur = {str(k): float(v) for k, v in (self.hyper_handled or {}).items()}
        cutoff = float(now) - ttl
        out = {}
        for k in live:
            ts = cur.get(k, float(now))
            if ts >= cutoff:
                out[k] = ts
        if len(out) > cap:
            out = dict(sorted(out.items(), key=lambda kv: kv[1], reverse=True)[:cap])
        self.hyper_handled = out
        self.hyper.handled = set(out)
        self._save_state()

    def _hyper_module(self):
        return _load_hyper_module()

    def _hyper_error_result(self, err, now, res=None):
        """Record a hyper failure and add a short, visible error line to the wake result."""
        self.hyper_error = err
        self.hyper_errors = (list(getattr(self, "hyper_errors", []) or [])
                             + [{"at": fmt_pt(now), "error": err}])[-20:]
        base = dict(res) if isinstance(res, dict) else {}
        prev = str(base.get("report") or "")
        line = "Hyper tick error: " + err
        base["report"] = (prev + "; " + line) if prev else line
        base["error"] = err
        return base

    def _hyper_tick(self, snap, note, now):
        res = None
        before_handled = set(self.hyper.handled) if getattr(self, "hyper", None) is not None else None
        try:
            HP = _load_hyper_module()
            if not hasattr(self, "hyper"):
                act = self.cfg.get("hyper_act")
                verbs = None
                if act is None and self.cfg.get("hyper_handoff", True):
                    act = hyper_handoff_act(self.cfg)
                    if act is not None:
                        verbs = {"fix": "handed gateway fix to the orchestrator for",
                                 "relaunch": "handed relaunch to the orchestrator for",
                                 "start_next_todo": "handed next todo to the orchestrator for"}
                self.hyper = HP.HyperProactive(act, self.cfg.get("hyper_report"), clock=self.clock,
                                               tz_offset=self.cfg.get("note_tz_offset", -8), verbs=verbs) if self.cfg.get("hyper_proactive") else None
                if self.hyper is not None and self.hyper_handled:
                    self.hyper.handled = set(self.hyper_handled)
            try:
                res = self.hyper.tick(snap, note, now=now) if self.hyper else None
            except Exception:
                # The action did not finish: leave it unhandled so the next tick retries,
                # even if tick added a key before it raised.
                if getattr(self, "hyper", None) is not None and before_handled is not None:
                    self.hyper.handled = before_handled
                raise
            else:
                # HyperProactive keeps act exceptions as failed (unhandled) actions; surface them
                # here so a broken handoff is never swallowed as "nothing to report".
                act_errs = [str(e) for e in (getattr(self.hyper, "last_errors", None) or []) if str(e)]
                if act_errs:
                    res = self._hyper_error_result("; ".join(act_errs), now, res)
            finally:
                # Persist the handled set whatever tick returned (None, dict or a raise),
                # so a restart never re-acts or loses track of an incident already handled.
                if getattr(self, "hyper", None) is not None:
                    self._sync_hyper_handled(now)
        except Exception as exc:
            # Never swallow a hyper failure as "nothing to do": record it and surface it
            # in the wake report so a failed handoff is visible and retried, not hidden.
            res = self._hyper_error_result(f"{type(exc).__name__}: {exc}", now, res)
        # Hyper active wake: report every real snapshot change at once (state survives restarts).
        try:
            root = self._orchestrator_dir()
            if root is not None:
                import sys
                if str(root) not in sys.path:
                    sys.path.append(str(root))
            import hyper_active as HA
            changed = HA.hyper_wake(snap or {}, self.hyper_state, now)
            if changed:
                res = dict(res) if isinstance(res, dict) else {}
                line = "Hyper change: " + ", ".join(changed)
                prev = str(res.get("report") or "")
                res["report"] = (prev + "; " + line) if prev else line
        except Exception as exc:
            self.hyper_error = f"hyper_active: {type(exc).__name__}: {exc}"
        return res

    # ---- one wake ---- #
    def _fire(self, reason, now, is_timer, snapshot=None, changes=None,
              note=None, note_status="", nudge_detail="", event_id="", event_kind="direct"):
        block = self.guard.timer_block(now) if is_timer else None
        if block:
            return {"fired": False, "reason": reason, "suppressed": block, "changes": [],
                    "at": fmt_pt(now), "injected": False, "hidden": True,
                    "sink_calls": self.sink_calls}
        if snapshot is None:
            snapshot = self._ensure_fields(self._collect_snapshot())
        if note is None:
            note, note_status, _raw, _warn = self.notes.read(now)
        if changes is None:
            _ch, snap_changes, _h = self.filter.diff(snapshot)
            changes = list(snap_changes)
            if is_timer and not changes:
                changes = [f"nudge:{nudge_detail or event_id or 'direct'}"]
            elif not is_timer:
                changes = [f"nudge:{nudge_detail or event_id or 'direct'}"] + changes
            note_hash = self.notes.note_hash(note)
            if bool(self.last_note_hash) and note_hash != self.last_note_hash:
                changes.append("wake_note")

        changes = list(changes) or [f"nudge:{event_id or 'direct'}"]
        nudge_scan = None
        if not is_timer:
            # A nudge wake also runs the wake_signals scan; fold its milestone summary into this
            # wake's changes before the prompt is built. The scan state is saved only after the
            # prompt is delivered, so a refused delivery is retried with the same milestone.
            nudge_scan = self._scan(now, save=False)
            scan_summary = str((nudge_scan or {}).get("summary") or "")
            sigs = (nudge_scan or {}).get("signals") or []
            if scan_summary and any(isinstance(x, dict) and x.get("milestone") for x in sigs):
                changes.append(scan_summary)
        if not is_timer and in_quiet_hours(now, self.cfg["quiet_start_hour"], self.cfg["quiet_end_hour"]):
            # Disclosed for review F1-1: direct nudge path adds the same quiet_exemption:broken
            # label the timer path already adds, so a broken change is never hidden by quiet hours.
            if any(_change_broken(c) for c in changes if not _raw_text_line(c)):
                if "quiet_exemption:broken" not in changes:
                    changes.append("quiet_exemption:broken")
        results = _read_text(self.cfg.get("results"), int(self.cfg["max_results_chars"]))
        progress = boss_progress_line(changes)
        boss_line = boss_event_line(changes)
        state_key = stable_hash(normalize(snapshot)) if snapshot else ""
        marker = report_marker(changes, event_id, state=state_key)
        if is_timer and boss_line and marker and marker == self.last_report_marker:
            # Event-driven: the timer state did not change since the last delivered line.
            # Nudge and restart wakes are keyed by their own event id and never suppressed here.
            self.filter.commit(snapshot)
            res = {"fired": False, "reason": reason, "suppressed": "repeat_state",
                   "changes": list(changes), "at": fmt_pt(now), "note_status": note_status,
                   "injected": False, "hidden": True, "progress_line": progress,
                   "boss_line": boss_line, "sink_calls": self.sink_calls}
            self.history.append(dict(res))
            self._save_state()
            return res
        prompt = self._build_prompt(reason, now, note, note_status, snapshot, changes, results)
        meta = {"hidden": True, "reason": reason, "changes": list(changes),
                "progress_line": progress, "boss_line": boss_line,
                "at": datetime.fromtimestamp(now, self.tz).isoformat(timespec="seconds")}
        ok = False
        if meta.get("hidden") is True:
            try:
                ok = bool(self.sink(prompt, meta))
            except Exception:
                ok = False
            self.sink_calls += 1
        if not ok:
            # Sink refused or the host dropped the wake: keep the change pending so the next
            # poll retries it. Never mark a lost wake as delivered. Each repeat failure backs
            # off further (60 s, 120 s, 240 s, ... capped at 900 s) so a permanently refusing
            # core never retries every minute forever.
            base = float(self.cfg.get("delivery_retry_seconds") or DELIVERY_RETRY_SECONDS)
            self.delivery_failures += 1
            retry = min(base * (2 ** min(self.delivery_failures - 1, 20)), 900.0)
            self.delivery_retry_at = now + retry
            err = ""
            try:
                host = getattr(self.sink, "host", None)
                err = str(getattr(host, "last_error", "") or "")
            except Exception:
                err = ""
            if reason == "restart":
                self.restart_pending = True
            if is_timer:
                # Make the timer due as soon as the delivery backoff ends so the failed
                # timer wake is retried, not skipped for a whole interval.
                self.last_timer_check = now - self.interval
            if event_id and not is_timer:
                self.guard.seen_events.pop(event_id, None)
                # Retry the failed event first, ahead of siblings kept for the next poll,
                # with its original kind kept so a handoff stays a handoff.
                self.pending.insert(0, {"id": event_id, "detail": nudge_detail, "kind": event_kind})
            res = {"fired": False, "reason": reason, "suppressed": "delivery_failed",
                   "changes": list(changes), "at": fmt_pt(now), "note_status": note_status,
                   "injected": False, "hidden": True, "delivery_failed": True,
                   "delivery_error": err, "retry_in": retry, "delivery_failures": self.delivery_failures,
                   "progress_line": progress, "boss_line": boss_line, "note_written": False,
                   "sink_calls": self.sink_calls}
            self.history.append(dict(res))
            self._save_state()
            return res
        self.delivery_failures = 0
        # merge-safe wake log write
        note_write, write_reason = self.notes.record_wake(
            note, now, reason, changes, checked=self._checked(snapshot), spoke=ok)
        # refresh baselines so our own write is not seen as a change next tick
        self.filter.commit(snapshot)
        if nudge_scan is not None:
            self._save_scan(nudge_scan)  # persist the snapshot this wake delivered, no re-read
        self.guard.record_wake(now)
        self.last_note_hash = self.notes.note_hash(note)
        self.last_report_marker = marker
        res = {"fired": True, "reason": reason, "suppressed": None, "changes": changes,
               "at": fmt_pt(now), "note_status": note_status, "injected": ok,
               "hidden": True, "note_written": note_write, "progress_line": progress,
               "boss_line": boss_line, "sink_calls": self.sink_calls}
        self.history.append(dict(res))
        self._save_state()
        return res

    # ---- prompt ---- #
    def _note_text(self, note, note_status):
        if note is None:
            return f"(no wake note available: status={note_status or 'missing'})"
        try:
            body = self.note_module.render_sections(note)
        except Exception:
            body = str(note)
        limit = int(self.cfg["max_note_chars"])
        return body[-limit:] if len(body) > limit else body

    def _build_prompt(self, reason, now, note, note_status, snapshot, changes, results):
        progress = boss_progress_line(changes)
        boss_line = boss_event_line(changes)
        change_text = "\n".join("- " + str(c) for c in changes) if changes else "NO CHANGE since the last wake."
        hype = next((str(c) for c in changes if str(c).startswith("Hyper: ")), "")
        if hype:
            change_text += ("\nHYPER REPORT LINE (after you confirm the action was taken, post this one "
                            f"short plain line to Boss): {hype}")
        note_text = self._note_text(note, note_status)
        snap_text = json.dumps(snapshot, sort_keys=True)[:6000]
        return (
            f"{WAKE_PREFIX}hidden {reason} {fmt_pt(now)}]\n"
            "You are waking inside your main chat session. This wake is hidden: no user or system "
            "line was posted and nobody is waiting on you.\n\n"
            f"1) YOUR WAKE NOTE ({self.cfg.get('wake_note') or 'not configured'}):\n{note_text}\n\n"
            "2) WATCHER SNAPSHOT (15-min watcher fields plus wake fields):\n"
            f"{snap_text}\n\n"
            "3) WHAT CHANGED:\n"
            f"{change_text}\n\n"
            f"4) LATEST JOB RESULTS ({self.cfg.get('results') or 'not configured'}):\n{results or '(none)'}\n\n"
            "Do now, on EVERY wake, even if nothing changed. Reading the snapshot above is NOT enough.\n"
            "a) Read 01-RULES/PROACTIVE-PLAYBOOK.md.\n"
            "b) Check all of these yourself, live: the queue, both workers (nuc2 and nuc3), open PRs and "
            "failed or blocked pieces. Also check the todo list and goal progress.\n"
            "c) If something is waiting, stuck or failed, ACT in this wake by handing it to the orchestrator "
            "(the hyper handoff already does this when it fires). Never relaunch, re-route, dispatch the next item "
            "or start a review inline yourself: the main chat only hands work off. Reading or checking alone does not count.\n"
            "d) Keep the Priority Todos, Task Details, Background Info and Last Session Notes sections of "
            "the wake note up to date (keep Boss's priorities and all task details).\n"
            "e) No spam: do not add extra lines. Follow step 5 below for the one required plain line to Boss.\n"
            "5) TELL BOSS NOW (required, do not wait to be asked):\n"
            f"- This wake fired because: {progress}.\n"
            + (f"- Open your reply with ONE short plain line to Boss about what changed or what you did "
               "(a merge, a verdict, a block, queue movement), in your own words. Plain words only: no ids, "
               "no file paths, no costs, no lists. When a required plain line is given below, use it exactly.\n"
               f"- Never reply {SILENT}, never end with {SILENT}, and never stay silent on this wake.\n"
               f"- Required plain line (no ids, no paths, no costs, no token counts, no raw report text): "
               f"{boss_line}\n" if boss_line else
               f"- No Boss event line this wake: send Boss no line; reply exactly {SILENT}. "
               f"Any required work can still be done before that reply.\n")

        )


__all__ = [
    "DEFAULTS", "WATCHER_FIELDS", "VOLATILE_KEYS", "PLUGIN_ID", "WAKE_PREFIX", "SILENT",
    "SmartFilter", "WakeGuard", "WakeNoteAdapter", "FileNudgeSource", "WakeEngine",
    "in_quiet_hours", "quiet_exemptions", "normalize", "stable_hash", "diff_snapshots",
    "builtin_snapshot", "collector_snapshot", "boss_progress_line", "boss_event_line",
    "report_marker", "_read_tail",]
