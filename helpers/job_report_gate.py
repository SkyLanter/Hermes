#!/usr/bin/env python3
"""Job report gate: plain job reports once, 24h alert dedupe, promise rows on the job board.

Three workflow helpers in one module so the same state file and the same plain-word
rules are used everywhere:

1. send_job_report / summarize_job
   A finished, failed or blocked job becomes ONE short plain-word message for the main
   chat. A second call for the same job is suppressed (report once), even across
   restarts, because the sent jobs are recorded in the state file.

2. send_alert
   Watchers and other alert sources pass a stable key and a message. The same key is
   sent at most once per 24 hours (the window is a parameter so tests can prove it).
   A message that is word-for-word the same inside 24 hours is suppressed too, even
   under a different key.

3. add_promises_to_board
   Every line in a result report that promises future work ("Promise:", "Follow up:",
   "Next step:", or any bullet under a "## Promises" heading, or a sentence that says
   "will ...") gets a row on the job board table (vault/JOBS.md shape) with an owner,
   a due date and a next check date. The same promise is never added twice.

Python on purpose (exception to the Rust default): the callers are the existing Python
Hermes helper scripts beside the orchestrator (job-result summaries, watcher alerts,
vault note writes) and the repo tests run with stdlib unittest. A Rust port would add
a build step and a second state file format for one pure-text helper. No third-party
packages are used.

CLI:
    python helpers/job_report_gate.py report --job-dir DIR --state FILE
    python helpers/job_report_gate.py alert --key KEY --message TEXT --state FILE
    python helpers/job_report_gate.py promises --result-file FILE --jobs JOBS.md
        [--owner NAME] [--due YYYY-MM-DD] [--next-check YYYY-MM-DD]
Every command prints one JSON object and exits 0, or exits 2 on bad arguments.

State file schema (JSON):
    {"schema": "hermes-report-gate/1",
     "reports": {"<job id>": "<iso time PT>"},
     "alerts": {"<alert key>": "<iso time PT>"},
     "alert_hashes": {"<sha256 prefix>": "<iso time PT>"}}
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

PT = timezone(timedelta(hours=-8))
STATE_SCHEMA = "hermes-report-gate/1"
DEFAULT_DEDUPE_HOURS = 24
MAX_REPORT_KEYS = 2000

DASH_RE = re.compile(r"[\u2012\u2013\u2014\u2015\u2212]")
WIN_PATH_RE = re.compile(r"[A-Za-z]:[\\/][^\s,;)\]]*")
UNC_PATH_RE = re.compile(r"\\\\[^\s,;)\]]+")
UNIX_PATH_RE = re.compile(r"(?<![\w.])/(?:[\w.\-]+/)+[\w.\-]+")
JOB_ID_RE = re.compile(r"\b\d{8}-\d{6}-o-[0-9a-f]{6,}(?:-[a-z0-9]+)?\b")
WORK_ID_RE = re.compile(r"\bW-\d{8}-\d{6}-[0-9a-f]{6,}\b")
MARKDOWN_RE = re.compile(r"(\*\*|__|`|~~)")
HEADING_RE = re.compile(r"^#{1,6}\s*")

STATUS_FINISHED = "finished"
STATUS_FAILED = "failed"
STATUS_BLOCKED = "blocked"
STATUS_UNFINISHED = "unfinished"

PROMISE_SECTION_RE = re.compile(r"^#{1,6}\s*promises?\b", re.IGNORECASE)
SECTION_RE = re.compile(r"^#{1,6}\s+")
PROMISE_PREFIX_RE = re.compile(
    r"^(?:promise|promised|follow[\s-]?up|next\s+step|next|will\s+do|todo|commit(?:ted)?)\s*[:\-]\s*(.+)$",
    re.IGNORECASE,
)
PROMISE_WILL_RE = re.compile(r"\b(?:will|promise to|commits? to|going to)\s+[a-z][\w'\-]*", re.IGNORECASE)
OWNER_HINT_RE = re.compile(r"\bowner\s*:\s*([A-Za-z0-9 ._\-]{2,40}?)(?=\s+(?:due|next\s+check)\s*:|\s*$|[.;,])", re.IGNORECASE)
DUE_HINT_RE = re.compile(r"\bdue\s*:\s*(\d{4}-\d{2}-\d{2})", re.IGNORECASE)
CHECK_HINT_RE = re.compile(r"\bnext\s+check\s*:\s*(\d{4}-\d{2}-\d{2})", re.IGNORECASE)

BOARD_HEADER = "| ID | Goal | Owner / where | Status | Updated | Due | Next check | Needs Boss? | Next step | Proof |"


def now_pt(now: datetime | None = None) -> datetime:
    """Return an aware Pacific time. Accepts naive input as Pacific."""
    if now is None:
        return datetime.now(PT)
    if now.tzinfo is None:
        return now.replace(tzinfo=PT)
    return now.astimezone(PT)


def iso(now: datetime | None = None) -> str:
    return now_pt(now).isoformat(timespec="seconds")


def parse_iso(value: str) -> datetime:
    dt = datetime.fromisoformat(value)
    return now_pt(dt)


def clean_plain(text: str) -> str:
    """Turn report text into one line of plain words for Boss: no dashes, paths or ids."""
    s = str(text or "")
    s = MARKDOWN_RE.sub("", s)
    s = DASH_RE.sub(", ", s)
    s = WIN_PATH_RE.sub("", s)
    s = UNC_PATH_RE.sub("", s)
    s = UNIX_PATH_RE.sub("", s)
    s = JOB_ID_RE.sub("", s)
    s = WORK_ID_RE.sub("", s)
    # A spaced hyphen used as punctuation becomes a comma. Hyphens inside words stay.
    s = re.sub(r"\s+-\s+", ", ", s)
    s = re.sub(r"\s+", " ", s)
    s = re.sub(r"\s+([,.;:])", r"\1", s)
    s = re.sub(r",(?:\s*,)+", ",", s)
    s = s.strip(" ,;:")
    return s


def is_plain(text: str) -> bool:
    """True when text has no dash punctuation, file path or job id."""
    if DASH_RE.search(text or ""):
        return False
    if re.search(r"\s+-\s+", text or ""):
        return False
    if WIN_PATH_RE.search(text or "") or UNC_PATH_RE.search(text or "") or UNIX_PATH_RE.search(text or ""):
        return False
    if JOB_ID_RE.search(text or "") or WORK_ID_RE.search(text or ""):
        return False
    return True


def _load_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _one_line(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _trim(text: str, limit: int) -> str:
    text = _one_line(text)
    if len(text) <= limit:
        return text
    cut = text[: limit - 3].rsplit(" ", 1)[0]
    return (cut or text[: limit - 3]) + "..."


def _message_hash(text: str) -> str:
    # Hash the raw words, not the cleaned line: clean_plain strips paths and job ids,
    # so two different alerts that differ only by path or id must not collide.
    norm = re.sub(r"\s+", " ", str(text or "")).strip().lower()
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]


# ---------------------------------------------------------------------------
# Job reports
# ---------------------------------------------------------------------------


@dataclass
class JobSummary:
    job_id: str
    status: str            # finished | failed | blocked
    goal: str
    message: str
    needs_boss: bool = False
    verdict: str = ""
    open_items: list[str] = field(default_factory=list)


def classify_job(done: dict | None, result_text: str, brief_text: str = "") -> str:
    """Map a job result to finished, failed or blocked."""
    done = done or {}
    status = str(done.get("status", "") or "").strip().lower()
    verdict_line = ""
    for line in (result_text or "").splitlines():
        if line.strip().lower().startswith("verdict:"):
            verdict_line = line.strip()
            break
    verdict_lower = verdict_line.lower()
    if status in ("blocked", "incomplete"):
        return STATUS_BLOCKED
    if verdict_lower.startswith("verdict: fail"):
        if "block" in verdict_lower:
            return STATUS_BLOCKED
        return STATUS_FAILED
    if re.search(r"^\s*BLOCKER\s*:", result_text or "", re.MULTILINE | re.IGNORECASE):
        return STATUS_BLOCKED
    if status == "complete":
        return STATUS_FINISHED
    if status in ("failed", "error"):
        return STATUS_FAILED
    if verdict_lower.startswith("verdict: pass"):
        return STATUS_FINISHED
    if not status and not verdict_line:
        return STATUS_UNFINISHED
    if status in ("running", "queued", "pending", "in_progress", "in-progress", "started") and not verdict_line:
        return STATUS_UNFINISHED
    return STATUS_FAILED


def _brief_goal(brief_text: str, fallback: str = "") -> str:
    if brief_text:
        # A swarm piece brief states the overall GOAL and then this worker's YOUR PIECE.
        # The piece line is the honest goal for one worker's report.
        m = re.search(r"^YOUR PIECE\s*:\s*(.+)$", brief_text, re.MULTILINE | re.IGNORECASE)
        if m:
            goal = clean_plain(m.group(1))
            if goal:
                return _trim(goal, 120)
        m = re.search(r"^GOAL\s*(?:\([^)]*\))?\s*:\s*(.+)$", brief_text, re.MULTILINE | re.IGNORECASE)
        if m:
            goal = clean_plain(m.group(1))
            if goal:
                return _trim(goal, 120)
        m = re.search(r"^title\s*:\s*(.+)$", brief_text, re.MULTILINE | re.IGNORECASE)
        if m:
            goal = clean_plain(m.group(1))
            if goal:
                return _trim(goal, 60)
    return clean_plain(fallback) or "job"


def _result_gist(result_text: str, limit: int = 220) -> str:
    """First plain sentence or two of the report, skipping the title and verdict lines."""
    for raw in (result_text or "").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith("|") or line.startswith("```"):
            continue
        low = line.lower()
        if low.startswith(("verdict:", "self-score:", "completed ", "worker host:", "repo:", "time of work:")):
            continue
        if low.startswith(("pr opened:", "decision needed:", "plan change:", "blocker:", "milestone:")):
            continue
        if line.startswith(("-", "*", "•")):
            continue
        cleaned = clean_plain(line)
        if cleaned:
            return _trim(cleaned, limit)
    return ""


def _verdict_text(result_text: str) -> str:
    for raw in (result_text or "").splitlines():
        line = raw.strip()
        if line.lower().startswith("verdict:"):
            return clean_plain(line.split(":", 1)[1])
    return ""


def _blocker_text(result_text: str) -> str:
    for raw in (result_text or "").splitlines():
        line = raw.strip()
        low = line.lower()
        if low.startswith("blocker:"):
            return _trim(clean_plain(line.split(":", 1)[1]), 160)
    for raw in (result_text or "").splitlines():
        line = raw.strip()
        if line.lower().startswith("decision needed:"):
            return _trim(clean_plain(line.split(":", 1)[1]), 160)
    return ""


def summarize_job(job_dir: str | os.PathLike, now: datetime | None = None) -> JobSummary:
    """Build ONE plain-word report for a job folder (result.md, done.json, brief.md)."""
    d = Path(job_dir)
    result_path = d / "result.md"
    done_path = d / "done.json"
    brief_path = d / "brief.md"
    result_text = result_path.read_text(encoding="utf-8", errors="replace") if result_path.exists() else ""
    brief_text = brief_path.read_text(encoding="utf-8", errors="replace") if brief_path.exists() else ""
    done = _load_json(done_path)

    job_id = str(done.get("job_id") or d.resolve().name)
    status = classify_job(done, result_text, brief_text)
    goal = _brief_goal(brief_text)
    verdict = _verdict_text(result_text)

    needs_boss = bool(
        re.search(r"^\s*(?:DECISION NEEDED|BLOCKER)\s*:", result_text or "", re.MULTILINE)
        or "needs boss" in (result_text or "").lower()
    )
    open_items = []
    for raw in (result_text or "").splitlines():
        line = raw.strip()
        if line.lower().startswith("open item"):
            cleaned = clean_plain(re.sub(r"^[-*\s]*open items?\s*:\s*", "", line, flags=re.IGNORECASE))
            if cleaned:
                open_items.append(_trim(cleaned, 120))

    if status == STATUS_FINISHED:
        detail = _result_gist(result_text)
        msg = f"Job finished: {goal}."
        if detail:
            msg += f" {detail}"
        if open_items and not detail:
            msg += f" Open: {open_items[0]}."
    elif status == STATUS_BLOCKED:
        why = _blocker_text(result_text) or (verdict if verdict else "")
        msg = f"Job blocked: {goal}."
        if why:
            msg += f" {why}"
        if needs_boss:
            msg += " Boss input needed."
    else:
        why = verdict if verdict and verdict.lower() != "fail" else ""
        if not why:
            why = _blocker_text(result_text)
        msg = f"Job failed: {goal}."
        if why:
            msg += f" {why}"
    msg = clean_plain(msg)
    return JobSummary(job_id=job_id, status=status, goal=goal, message=msg,
                      needs_boss=needs_boss, verdict=verdict, open_items=open_items)


# ---------------------------------------------------------------------------
# Stateful gate: report once, 24h alert dedupe
# ---------------------------------------------------------------------------


@dataclass
class Decision:
    send: bool
    reason: str
    message: str = ""
    key: str = ""
    next_allowed: str = ""

    def to_dict(self) -> dict:
        out = {"send": self.send, "reason": self.reason}
        if self.message:
            out["message"] = self.message
        if self.key:
            out["key"] = self.key
        if self.next_allowed:
            out["next_allowed"] = self.next_allowed
        return out


class ReportGate:
    """Stateful gate around a JSON file. Safe to reload on every call."""

    def __init__(self, state_path: str | os.PathLike, dedupe_hours: float = DEFAULT_DEDUPE_HOURS):
        self.state_path = Path(state_path)
        self.dedupe_hours = float(dedupe_hours)
        self.state = self._load()

    def _load(self) -> dict:
        raw = _load_json(self.state_path)
        state = {
            "schema": STATE_SCHEMA,
            "reports": dict(raw.get("reports") or {}) if isinstance(raw.get("reports"), dict) else {},
            "alerts": dict(raw.get("alerts") or {}) if isinstance(raw.get("alerts"), dict) else {},
            "alert_hashes": dict(raw.get("alert_hashes") or {}) if isinstance(raw.get("alert_hashes"), dict) else {},
        }
        return state

    def _save(self) -> None:
        _atomic_write(self.state_path, json.dumps(self.state, indent=2, sort_keys=True) + "\n")

    def _prune(self, now: datetime) -> None:
        cutoff = now - timedelta(hours=self.dedupe_hours)
        for bucket in ("alerts", "alert_hashes"):
            table = self.state[bucket]
            for key in list(table):
                try:
                    if parse_iso(table[key]) < cutoff:
                        del table[key]
                except (ValueError, TypeError):
                    del table[key]
        reports = self.state["reports"]
        if len(reports) > MAX_REPORT_KEYS:
            ordered = sorted(reports.items(), key=lambda kv: kv[1])
            self.state["reports"] = dict(ordered[-MAX_REPORT_KEYS:])

    def send_job_report(self, job_id: str, status: str, message: str,
                        now: datetime | None = None) -> Decision:
        """Deliver a job report at most once per job. Returns send False when already sent."""
        now = now_pt(now)
        job_key = str(job_id).strip()
        if not job_key:
            raise ValueError("job_id is required")
        if str(status or "").strip().lower() == STATUS_UNFINISHED:
            return Decision(send=False, reason="unfinished job", key=job_key)
        if job_key in self.state["reports"]:
            return Decision(send=False, reason="already reported", key=job_key)
        plain = clean_plain(message)
        if not plain:
            raise ValueError("message is empty after cleaning")
        self.state["reports"][job_key] = iso(now)
        self._prune(now)
        self._save()
        return Decision(send=True, reason="first report", message=plain, key=job_key)

    def report_job_dir(self, job_dir: str | os.PathLike, now: datetime | None = None) -> tuple[JobSummary, Decision]:
        """Summarize a job folder and send its one plain report if not sent yet."""
        summary = summarize_job(job_dir, now=now)
        if summary.status == STATUS_UNFINISHED:
            return summary, Decision(send=False, reason="unfinished job", key=summary.job_id)
        decision = self.send_job_report(summary.job_id, summary.status, summary.message, now=now)
        return summary, decision

    def check_alert(self, alert_key: str, message: str, now: datetime | None = None) -> Decision:
        """Read-only: would this alert go out now? Same rules as send_alert, no state change.

        Other layers that own their own delivery (for example the wake triage layer)
        call this to ask, then call record_alert when the alert is really delivered.
        """
        now = now_pt(now)
        key = _one_line(str(alert_key or "")).lower()
        plain = clean_plain(message)
        if not key:
            raise ValueError("alert key is required")
        if not plain:
            raise ValueError("message is empty after cleaning")
        window = timedelta(hours=self.dedupe_hours)
        last = None
        try:
            if key in self.state["alerts"]:
                last = parse_iso(self.state["alerts"][key])
        except (ValueError, TypeError):
            last = None
        if last is not None and now - last < window:
            return Decision(send=False, reason="duplicate alert inside 24h", key=key,
                            next_allowed=iso(last + window))
        digest = _message_hash(message)
        hlast = None
        try:
            if digest in self.state["alert_hashes"]:
                hlast = parse_iso(self.state["alert_hashes"][digest])
        except (ValueError, TypeError):
            hlast = None
        if hlast is not None and now - hlast < window:
            return Decision(send=False, reason="same words inside 24h", key=key,
                            next_allowed=iso(hlast + window))
        return Decision(send=True, reason="first alert", message=plain, key=key)

    def record_alert(self, alert_key: str, message: str, now: datetime | None = None) -> Decision:
        """Record an alert as sent right now, so the same key and words stay quiet for 24h."""
        now = now_pt(now)
        key = _one_line(str(alert_key or "")).lower()
        plain = clean_plain(message)
        if not key:
            raise ValueError("alert key is required")
        if not plain:
            raise ValueError("message is empty after cleaning")
        self.state["alerts"][key] = iso(now)
        self.state["alert_hashes"][_message_hash(message)] = iso(now)
        self._prune(now)
        self._save()
        return Decision(send=True, reason="first alert", message=plain, key=key)

    def send_alert(self, alert_key: str, message: str, now: datetime | None = None) -> Decision:
        """Send an alert unless the same key or the same words went out in the last 24h."""
        decision = self.check_alert(alert_key, message, now=now)
        if not decision.send:
            return decision
        return self.record_alert(alert_key, decision.message, now=now)


# ---------------------------------------------------------------------------
# Promises to job board rows
# ---------------------------------------------------------------------------


@dataclass
class Promise:
    text: str
    owner: str = ""
    due: str = ""
    next_check: str = ""
    proof: str = ""


def find_promises(text: str) -> list[Promise]:
    """Collect promise lines from a report.

    Sources, in order: every line under a 'Promises' heading until the next heading,
    plus explicit markers ('Promise:', 'Follow up:', 'Next step:', 'Will do:') anywhere,
    plus single sentences that commit to future work ('will ...').
    """
    found: list[Promise] = []
    seen: set[str] = set()

    def add(raw: str, section: bool = False) -> None:
        line = _one_line(raw)
        if not line:
            return
        line = re.sub(r"^(?:[-*•]+|\d+[.)])\s*", "", line)
        line = MARKDOWN_RE.sub("", line)
        line = line.strip()
        if len(line) < 8:
            return
        low = line.lower()
        if section and low in ("none", "none.", "n/a", "no promises"):
            return
        m = PROMISE_PREFIX_RE.match(line)
        if m:
            line = m.group(1).strip()
        elif not section:
            if not PROMISE_WILL_RE.search(line):
                return
            # A long paragraph with one "will" promise gets trimmed to that sentence.
            parts = re.split(r"(?<=[.!?])\s+", line)
            line = next((p for p in parts if PROMISE_WILL_RE.search(p)), line)
        text_out = clean_plain(line)
        if len(text_out) < 8:
            return
        norm = re.sub(r"[^a-z0-9]+", " ", text_out.lower()).strip()
        if not norm or norm in seen:
            return
        seen.add(norm)
        owner = ""
        m = OWNER_HINT_RE.search(line)
        if m:
            owner = m.group(1).strip(" ._-")
            text_out = clean_plain(OWNER_HINT_RE.sub("", text_out))
            text_out = re.sub(r",\s*,", ",", text_out).strip(" ,;:")
        due = ""
        m = DUE_HINT_RE.search(line)
        if m:
            due = m.group(1)
            text_out = clean_plain(DUE_HINT_RE.sub("", text_out))
        check = ""
        m = CHECK_HINT_RE.search(line)
        if m:
            check = m.group(1)
            text_out = clean_plain(CHECK_HINT_RE.sub("", text_out))
        found.append(Promise(text=_trim(text_out, 160), owner=owner, due=due, next_check=check))

    in_section = False
    for raw in (text or "").splitlines():
        line = raw.strip()
        if PROMISE_SECTION_RE.match(line):
            in_section = True
            continue
        if in_section and SECTION_RE.match(line):
            in_section = False
        if in_section:
            if line and not line.startswith("|"):
                add(line, section=True)
            continue
        bare = re.sub(r"^(?:[-*\u2022]+|\d+[.)])\s*", "", line)
        if PROMISE_PREFIX_RE.match(MARKDOWN_RE.sub("", bare)) or PROMISE_WILL_RE.search(line):
            if line.startswith("|"):
                continue
            add(line)
    return found


def _board_rows(lines: list[str]) -> tuple[int, int, list[list[str]]]:
    """Return (header index, last table index, parsed rows) for the job board table.

    A markdown table counts as the job board table when its header row has both an
    ID column and a Next check column, so an unrelated table higher up is ignored.
    """
    header_idx = -1
    last_idx = -1
    rows: list[list[str]] = []
    for i, line in enumerate(lines):
        if line.lstrip().startswith("|"):
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if header_idx == -1:
                low = [c.lower() for c in cells]
                if "id" in low and any("next check" in c for c in low):
                    header_idx = i
                    last_idx = i
                continue
            last_idx = i
            if cells and cells[0].startswith("J-"):
                rows.append(cells)
        elif header_idx != -1 and line.strip():
            break
    return header_idx, last_idx, rows


def _cell(text: str) -> str:
    s = clean_plain(text).replace("|", "/")
    return s or "none"


def add_promises_to_board(jobs_path: str | os.PathLike, promises: list[Promise],
                          owner: str = "orchestrator", due: str = "",
                          next_check: str = "", now: datetime | None = None,
                          proof: str = "") -> list[str]:
    """Append one row per new promise to the job board table. Returns the new row ids."""
    path = Path(jobs_path)
    text = path.read_text(encoding="utf-8") if path.exists() else (
        "# JOBS, the one job board (only Hermes edits this file)\n\n" + BOARD_HEADER + "\n"
    )
    lines = text.splitlines()
    today = now_pt(now).date()
    due_date = due or (today + timedelta(days=1)).isoformat()
    check_date = next_check or due_date
    header_idx, last_idx, rows = _board_rows(lines)
    if header_idx == -1 or last_idx == -1:
        lines.extend(["", BOARD_HEADER, "|---|---|---|---|---|---|---|---|---|---|"])
        header_idx, last_idx, rows = _board_rows(lines)

    today_iso = today.isoformat()
    existing_norm = set()
    for cells in rows:
        if len(cells) >= 2:
            existing_norm.add(re.sub(r"[^a-z0-9]+", " ", cells[1].lower()).strip())

    added_ids: list[str] = []
    new_rows: list[str] = []
    for p in promises:
        norm = re.sub(r"[^a-z0-9]+", " ", p.text.lower()).strip()
        if not norm or norm in existing_norm:
            continue
        existing_norm.add(norm)
        prefix = f"J-{today_iso}-"
        n = 1
        for cells in rows:
            if cells and cells[0].startswith(prefix):
                try:
                    n = max(n, int(cells[0].rsplit("-", 1)[1]) + 1)
                except ValueError:
                    pass
        for rid in added_ids:
            if rid.startswith(prefix):
                n = max(n, int(rid.rsplit("-", 1)[1]) + 1)
        row_id = f"{prefix}{n}"
        row_owner = _cell(p.owner or owner)
        row_due = _cell(p.due or due_date)
        row_check = _cell(p.next_check or check_date)
        row_proof = _cell(p.proof or proof or "promise in job result")
        cells = [row_id, _cell(p.text), row_owner, "open", today_iso, row_due, row_check,
                 "no", "do the promised step", row_proof]
        new_rows.append("| " + " | ".join(cells) + " |")
        added_ids.append(row_id)

    if new_rows:
        lines[last_idx + 1:last_idx + 1] = new_rows
        _atomic_write(path, "\n".join(lines) + "\n")
    return added_ids


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Hermes job report gate and promise board helper")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_report = sub.add_parser("report", help="send one plain report for a job folder")
    p_report.add_argument("--job-dir", required=True)
    p_report.add_argument("--state", required=True)
    p_report.add_argument("--now", default=None, help="ISO time, default now PT")

    p_alert = sub.add_parser("alert", help="send an alert with 24h duplicate suppression")
    p_alert.add_argument("--key", required=True)
    p_alert.add_argument("--message", required=True)
    p_alert.add_argument("--state", required=True)
    p_alert.add_argument("--now", default=None)

    p_prom = sub.add_parser("promises", help="find promises and add job board rows")
    p_prom.add_argument("--result-file", required=True)
    p_prom.add_argument("--jobs", default=None, help="job board markdown file to update")
    p_prom.add_argument("--owner", default="orchestrator")
    p_prom.add_argument("--due", default="")
    p_prom.add_argument("--next-check", default="")
    p_prom.add_argument("--proof", default="")
    p_prom.add_argument("--now", default=None)

    args = parser.parse_args(argv)
    now = parse_iso(args.now) if getattr(args, "now", None) else None

    if args.cmd == "report":
        gate = ReportGate(args.state)
        try:
            summary, decision = gate.report_job_dir(args.job_dir, now=now)
        except ValueError as exc:
            print(json.dumps({"error": str(exc)}, sort_keys=True))
            return 2
        print(json.dumps({
            "job_id": summary.job_id, "status": summary.status, "goal": summary.goal,
            "plain_ok": is_plain(summary.message), "decision": decision.to_dict(),
        }, sort_keys=True))
        return 0
    if args.cmd == "alert":
        gate = ReportGate(args.state)
        try:
            decision = gate.send_alert(args.key, args.message, now=now)
        except ValueError as exc:
            print(json.dumps({"error": str(exc)}, sort_keys=True))
            return 2
        print(json.dumps({"plain_ok": is_plain(decision.message) if decision.message else True,
                          "decision": decision.to_dict()}, sort_keys=True))
        return 0
    if args.cmd == "promises":
        text = Path(args.result_file).read_text(encoding="utf-8", errors="replace")
        promises = find_promises(text)
        added: list[str] = []
        if args.jobs:
            added = add_promises_to_board(args.jobs, promises, owner=args.owner, due=args.due,
                                          next_check=args.next_check, now=now, proof=args.proof)
        print(json.dumps({"found": len(promises), "added": added,
                          "promises": [p.text for p in promises]}, sort_keys=True))
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
