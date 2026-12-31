"""hermes-wake note module (Phase 1, host-agnostic, staged only).

Reads, validates, renders, and atomically writes the dedicated Obsidian wake note
used by the hermes-wake plugin. The module is host-agnostic: no machine paths,
hostnames, or live locations are hardcoded. The caller passes the note path and
the display timezone.

Note format (schema hermes-wake/1): YAML frontmatter plus four mandatory H2
sections in this order:
    ## Priority Todos
    ## Task Details
    ## Background Info
    ## Last Session Notes

Recovery contract:
- parse_note(text) is strict and never rewrites input.
- load_note(path) reads once. When the file is missing or the text is corrupt or
  malformed it backs up the raw bytes (for corrupt input) to a sibling
  .corrupt-<stamp>.bak file and rebuilds a clean valid note instead of crashing.
  Pass recover=False to get strict behaviour (raises NoteSchemaError instead).
- save_note() validates its own render by re-parsing before the atomic replace,
  so a half or invalid note is never written.

Python is used because Hermes plugins load through Python register(ctx) and
this module is part of that plugin (technically necessary under the Rust rule).
Standard library only.
"""
from __future__ import annotations

import hashlib
import os
import re
import time
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable, Optional

PLUGIN_ID = "hermes-wake"
SCHEMA = "hermes-wake/1"
SECTION_TITLES = ("Priority Todos", "Task Details", "Background Info", "Last Session Notes")

_SECTION_ALIASES = {
    "priority todos": "Priority Todos",
    "priority to-dos": "Priority Todos",
    "priorities": "Priority Todos",
    "task details": "Task Details",
    "tasks": "Task Details",
    "background info": "Background Info",
    "background and quality of life": "Background Info",
    "background and qol": "Background Info",
    "background / qol": "Background Info",
    "last session notes": "Last Session Notes",
    "notes from last session": "Last Session Notes",
    "session notes": "Last Session Notes",
}

PRIORITIES = ("P0", "P1", "P2", "P3", "none")
PRIORITY_RANK = {"P0": 0, "P1": 1, "P2": 2, "P3": 3, "none": 4}
STATUSES = ("open", "blocked", "done")
STATUS_RANK = {"open": 0, "blocked": 1, "done": 2}
BG_KINDS = ("fact", "reminder", "fyi", "blocked-resource", "preference")
UPDATED_BY_VALUES = ("wake-plugin", "session-end")

DONE_RETENTION_DAYS = 7
MAX_SESSION_NOTES = 3
LOCK_STALE_SECONDS = 300

# Display timezone defaults to Pacific (fixed offset) but is overridable, so the
# module carries no host timezone assumption.
DEFAULT_TZ = timezone(timedelta(hours=-8))
DEFAULT_TZ_LABEL = "PT"
DEFAULT_UPDATED_BY = "wake-plugin"

LOCKED_BASENAMES = {"soul.md", "orchestrator_brain.py"}

_SECRET_PATTERNS = (
    re.compile(r"sk-[A-Za-z0-9_-]{16,}"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"Bearer\s+[A-Za-z0-9._-]{16,}"),
    re.compile(r"\b(?:api[_-]?key|password|passwd|secret|token)\s*[:=]\s*\S{8,}", re.I),
)

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_STAMP_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:Z|[+-]\d{2}:\d{2})?$")
_CHECKBOX_RE = re.compile(r"^\s*-\s*\[([ xX])\]\s*(.+?)\s*$")
_FM_LINE_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*):\s*(.*)$")
_H3_RE = re.compile(r"^###\s+(\S+)(?:\s*\|\s*(.*?))?\s*$")
_FIELD_RE = re.compile(r"^([a-z_]+):\s*(.*)$")
_STEP_RE = re.compile(r"^\s+\d+\.\s*(.+?)\s*$")


class NoteError(Exception):
    """Base error for the wake note module."""


class NoteSchemaError(NoteError):
    """The note text is missing, corrupt, or malformed."""


class NoteLocked(NoteError):
    """The write lock is held by another writer."""


@dataclass
class Todo:
    id: str
    title: str
    priority: str = "none"
    boss_set: bool = False
    boss_priority_raw: str = ""
    due: str = "none"
    status: str = "open"
    done_at: str = ""


@dataclass
class TaskDetail:
    id: str
    goal: str = ""
    where: str = ""
    steps: list[str] = field(default_factory=list)
    done_when: str = ""
    links: list[str] = field(default_factory=list)
    guardrails: list[str] = field(default_factory=list)
    updated: str = ""
    archived: bool = False


@dataclass
class BackgroundItem:
    id: str
    date: str
    kind: str
    text: str
    source: str = ""
    expires: str = "none"


@dataclass
class SessionNote:
    heading: str
    body: list[str] = field(default_factory=list)


@dataclass
class WakeNote:
    schema: str = SCHEMA
    updated: str = ""
    updated_by: str = DEFAULT_UPDATED_BY
    session_id: Optional[str] = None
    todos: list[Todo] = field(default_factory=list)
    details: list[TaskDetail] = field(default_factory=list)
    background: list[BackgroundItem] = field(default_factory=list)
    session_notes: list[SessionNote] = field(default_factory=list)
    raw_sections: dict = field(default_factory=dict)
    extra_blocks: list[list[str]] = field(default_factory=list)


@dataclass
class NoteReadResult:
    path: str
    status: str  # ok | rebuilt_missing | rebuilt_corrupt
    note: WakeNote
    warnings: list[str] = field(default_factory=list)
    backup_path: Optional[str] = None


@dataclass
class WriteResult:
    ok: bool
    path: str
    updated: str = ""
    bytes_written: int = 0
    warnings: list[str] = field(default_factory=list)
    pruned_todos: int = 0
    pruned_background: int = 0
    pruned_sessions: int = 0
    reason: str = ""
    note: Optional[WakeNote] = None


# --------------------------------------------------------------------------- #
# time helpers (host-agnostic: timezone and label are parameters)
# --------------------------------------------------------------------------- #

def now_local(tz: timezone = DEFAULT_TZ) -> datetime:
    return datetime.now(tz).replace(microsecond=0)


def localize(now: Optional[datetime], tz: timezone = DEFAULT_TZ) -> datetime:
    """Naive datetimes are taken as already in tz, never in the host OS zone."""
    if now is None:
        return now_local(tz)
    if now.tzinfo is None:
        return now.replace(tzinfo=tz)
    return now.astimezone(tz)


def fmt_stamp(dt: datetime) -> str:
    return dt.replace(microsecond=0).isoformat(timespec="seconds")


def fmt_pt_heading(dt: datetime, tz_label: str = DEFAULT_TZ_LABEL) -> str:
    return dt.strftime("%Y-%m-%d %H:%M ") + tz_label


def _today(tz: timezone = DEFAULT_TZ, now: Optional[datetime] = None) -> date:
    if now is not None:
        return now.astimezone(tz).date()
    return date.today()


def _parse_date(value: str, what: str) -> date:
    if not _DATE_RE.match(value):
        raise NoteSchemaError(f"{what} is not YYYY-MM-DD: {value!r}")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise NoteSchemaError(f"{what} is not a valid date: {value!r}") from exc


# --------------------------------------------------------------------------- #
# value helpers
# --------------------------------------------------------------------------- #

def _one_line(value: object) -> str:
    text = "" if value is None else str(value)
    text = text.replace("\r\n", " ").replace("\n", " ").replace("\r", " ")
    text = re.sub(r"\s+", " ", text).strip()
    # A pipe is the field separator in this schema; never let a value smuggle one.
    return text.replace("|", "/")


def _looks_secret(text: str) -> bool:
    return any(p.search(text or "") for p in _SECRET_PATTERNS)


def _parse_list(value: str) -> list[str]:
    raw = value.strip()
    if raw in ("", "[]"):
        return []
    if raw.startswith("[") and raw.endswith("]"):
        raw = raw[1:-1]
    return [part.strip() for part in raw.split(",") if part.strip()]


def _render_list(items: Iterable[str]) -> str:
    clean = [_one_line(x) for x in items if _one_line(x)]
    return "[" + ", ".join(clean) + "]"


def _parse_kv(payload: str, allowed: tuple[str, ...], what: str) -> dict[str, str]:
    """Split 'key: value | key: value' on the schema keys only."""
    keys = "|".join(re.escape(k) for k in allowed)
    pattern = re.compile(r"(?:^|\s\|\s)(" + keys + r"):\s*")
    matches = list(pattern.finditer(payload))
    if not matches:
        raise NoteSchemaError(f"{what}: no fields found")
    if payload[: matches[0].start()].strip():
        raise NoteSchemaError(f"{what}: unexpected text before first field")
    out: dict[str, str] = {}
    for idx, m in enumerate(matches):
        key = m.group(1)
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(payload)
        value = payload[m.end():end].strip()
        if key in out:
            raise NoteSchemaError(f"{what}: duplicate field {key}")
        out[key] = value
    return out


def _bool_text(value: bool) -> str:
    return "true" if value else "false"


def _parse_bool(value: str, what: str) -> bool:
    lowered = value.strip().lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    raise NoteSchemaError(f"{what} must be true or false: {value!r}")


def _check_id(value: str, what: str) -> str:
    if not _ID_RE.match(value):
        raise NoteSchemaError(f"{what} has invalid id: {value!r}")
    return value


# --------------------------------------------------------------------------- #
# parse
# --------------------------------------------------------------------------- #

def _split_frontmatter(text: str) -> tuple[dict[str, str], str]:
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    if not lines or lines[0].strip() != "---":
        raise NoteSchemaError("missing YAML frontmatter opening ---")
    end = None
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            end = i
            break
    if end is None:
        raise NoteSchemaError("missing YAML frontmatter closing ---")
    fm: dict[str, str] = {}
    for line in lines[1:end]:
        if not line.strip():
            continue
        m = _FM_LINE_RE.match(line.strip())
        if not m:
            raise NoteSchemaError(f"bad frontmatter line: {line!r}")
        fm[m.group(1)] = m.group(2).strip()
    body = "\n".join(lines[end + 1:])
    return fm, body


def _split_sections(body: str) -> dict[str, list[str]]:
    sections: dict[str, list[str]] = {}
    current: Optional[str] = None
    stray: list[str] = []
    for line in body.split("\n"):
        if line.startswith("## "):
            raw_title = line[3:].strip()
            canonical = _SECTION_ALIASES.get(raw_title.lower())
            if not canonical:
                raise NoteSchemaError(f"unknown section heading: {raw_title!r}")
            if canonical in sections:
                raise NoteSchemaError(f"duplicate section: {canonical}")
            sections[canonical] = []
            current = canonical
            continue
        if current is None:
            if line.strip():
                stray.append(line)
            continue
        sections[current].append(line)
    if stray:
        raise NoteSchemaError("text found before the first section heading")
    missing = [t for t in SECTION_TITLES if t not in sections]
    if missing:
        raise NoteSchemaError("missing sections: " + ", ".join(missing))
    return sections


def _parse_frontmatter(fm: dict[str, str]) -> tuple[str, str, Optional[str]]:
    schema = fm.get("schema", "")
    if schema != SCHEMA:
        raise NoteSchemaError(f"unsupported schema: {schema!r}")
    updated = fm.get("updated", "")
    if not _STAMP_RE.match(updated):
        raise NoteSchemaError(f"bad updated stamp: {updated!r}")
    updated_by = fm.get("updated_by", "")
    if updated_by not in UPDATED_BY_VALUES:
        raise NoteSchemaError(f"bad updated_by: {updated_by!r}")
    sid_raw = fm.get("session_id", "null")
    sid: Optional[str]
    if sid_raw in ("null", "none", "", "~"):
        sid = None
    else:
        sid = sid_raw.strip().strip('"').strip("'")
    return updated, updated_by, sid


def _parse_todos(lines: list[str]) -> list[Todo]:
    todos: list[Todo] = []
    seen: set[str] = set()
    keys = ("id", "priority", "boss_set", "boss_priority_raw", "title", "due", "status", "done_at")
    for line in lines:
        if not line.strip():
            continue
        m = _CHECKBOX_RE.match(line)
        if not m:
            raise NoteSchemaError(f"bad todo line: {line!r}")
        checked = m.group(1).lower() == "x"
        f = _parse_kv(m.group(2), keys, "todo")
        if "id" not in f or "title" not in f:
            raise NoteSchemaError("todo needs id and title")
        tid = _check_id(f["id"], "todo")
        if tid in seen:
            raise NoteSchemaError(f"duplicate todo id: {tid}")
        seen.add(tid)
        title = f.get("title", "").strip()
        if not title:
            raise NoteSchemaError(f"todo {tid} has empty title")
        priority = f.get("priority", "none")
        if priority not in PRIORITIES:
            raise NoteSchemaError(f"todo {tid} bad priority: {priority!r}")
        boss_set = _parse_bool(f.get("boss_set", "false"), f"todo {tid} boss_set")
        raw_priority = f.get("boss_priority_raw", "")
        if boss_set:
            if not raw_priority:
                raise NoteSchemaError(f"todo {tid} boss_set without boss_priority_raw")
        else:
            if priority != "none":
                raise NoteSchemaError(
                    f"todo {tid} has priority {priority} but boss_set is false")
            if raw_priority:
                raise NoteSchemaError(f"todo {tid} has boss_priority_raw but boss_set is false")
        due = f.get("due", "none")
        if due != "none":
            _parse_date(due, f"todo {tid} due")
        status = f.get("status")
        if status is None:
            status = "done" if checked else "open"
        if status not in STATUSES:
            raise NoteSchemaError(f"todo {tid} bad status: {status!r}")
        if checked != (status == "done"):
            raise NoteSchemaError(f"todo {tid} checkbox and status disagree")
        done_at = f.get("done_at", "")
        if done_at:
            if status != "done":
                raise NoteSchemaError(f"todo {tid} done_at set but status is {status}")
            _parse_date(done_at, f"todo {tid} done_at")
        todos.append(Todo(id=tid, title=_one_line(title), priority=priority,
                          boss_set=boss_set, boss_priority_raw=_one_line(raw_priority),
                          due=due, status=status, done_at=done_at))
    return todos


def _parse_details(lines: list[str]) -> list[TaskDetail]:
    blocks: list[tuple[str, bool, list[str]]] = []
    for line in lines:
        if not line.strip():
            continue
        h = _H3_RE.match(line)
        if h:
            did = _check_id(h.group(1), "task detail")
            archived = False
            attrs = (h.group(2) or "").strip()
            if attrs:
                if re.match(r"^status\s*:\s*archived$", attrs, re.I):
                    archived = True
                else:
                    raise NoteSchemaError(f"detail {did}: bad heading attrs {attrs!r}")
            blocks.append((did, archived, []))
            continue
        if not blocks:
            raise NoteSchemaError(f"text before first detail heading: {line!r}")
        blocks[-1][2].append(line)

    details: list[TaskDetail] = []
    seen: set[str] = set()
    allowed = ("goal", "where", "done_when", "links", "guardrails", "updated", "status", "steps")
    for did, archived, body in blocks:
        if did in seen:
            raise NoteSchemaError(f"duplicate detail id: {did}")
        seen.add(did)
        det = TaskDetail(id=did, archived=archived)
        current: Optional[str] = None
        steps: list[str] = []
        for line in body:
            if not line.strip():
                continue
            step_m = _STEP_RE.match(line)
            if step_m and current == "steps":
                steps.append(_one_line(step_m.group(1)))
                continue
            if line.startswith((" ", "\t")):
                if current == "steps":
                    raise NoteSchemaError(f"detail {did}: bad step line {line!r}")
                raise NoteSchemaError(f"detail {did}: indented line outside steps {line!r}")
            fm = _FIELD_RE.match(line)
            if not fm:
                raise NoteSchemaError(f"detail {did}: bad line {line!r}")
            key, value = fm.group(1), fm.group(2).strip()
            if key not in allowed:
                raise NoteSchemaError(f"detail {did}: unknown field {key}")
            current = key
            if key == "goal":
                det.goal = _one_line(value)
            elif key == "where":
                det.where = _one_line(value)
            elif key == "done_when":
                det.done_when = _one_line(value)
            elif key == "updated":
                if value and not _STAMP_RE.match(value):
                    raise NoteSchemaError(f"detail {did}: bad updated stamp {value!r}")
                det.updated = value
            elif key == "status":
                if value.lower() == "archived":
                    det.archived = True
                else:
                    raise NoteSchemaError(f"detail {did}: bad status {value!r}")
            elif key == "links":
                det.links = [_one_line(x) for x in _parse_list(value)]
            elif key == "guardrails":
                det.guardrails = [_one_line(x) for x in _parse_list(value)]
            elif key == "steps":
                if value:
                    raise NoteSchemaError(f"detail {did}: steps must be a numbered list")
        det.steps = steps
        if not det.goal and not det.archived:
            raise NoteSchemaError(f"detail {did}: missing goal")
        details.append(det)
    return details


def _parse_background(lines: list[str]) -> list[BackgroundItem]:
    keys = ("kind", "text", "source", "expires")
    items: list[BackgroundItem] = []
    seen: set[str] = set()
    for line in lines:
        if not line.strip():
            continue
        if not line.lstrip().startswith("-"):
            raise NoteSchemaError(f"bad background line: {line!r}")
        payload = line.lstrip()[1:].strip()
        if not payload.startswith("["):
            raise NoteSchemaError(f"background item needs [id]: {line!r}")
        close = payload.find("]")
        if close <= 0:
            raise NoteSchemaError(f"background item needs [id]: {line!r}")
        bid = _check_id(payload[1:close], "background")
        if bid in seen:
            raise NoteSchemaError(f"duplicate background id: {bid}")
        seen.add(bid)
        rest = payload[close + 1:].strip()
        parts = rest.split("|", 1)
        if len(parts) != 2:
            raise NoteSchemaError(f"background {bid}: missing date separator")
        on_date = parts[0].strip()
        _parse_date(on_date, f"background {bid} date")
        kv_payload = parts[1].strip()
        if kv_payload.startswith("|"):
            kv_payload = kv_payload[1:].strip()
        f = _parse_kv(kv_payload, keys, f"background {bid}")
        kind = f.get("kind", "")
        if kind not in BG_KINDS:
            raise NoteSchemaError(f"background {bid} bad kind: {kind!r}")
        text = f.get("text", "").strip()
        if not text:
            raise NoteSchemaError(f"background {bid} has empty text")
        expires = f.get("expires", "none")
        if expires != "none":
            _parse_date(expires, f"background {bid} expires")
        items.append(BackgroundItem(id=bid, date=on_date, kind=kind, text=_one_line(text),
                                    source=_one_line(f.get("source", "")), expires=expires))
    return items


def _clean_session_body(lines: Iterable[str]) -> list[str]:
    """Keep free markdown lines from starting a new H2/H3 block when rendered."""
    out: list[str] = []
    for raw in lines:
        text = str(raw).rstrip()
        if text.startswith("## ") or text.startswith("### "):
            text = " " + text
        out.append(text)
    while out and not out[-1].strip():
        out.pop()
    return out


def _parse_session_notes(lines: list[str]) -> list[SessionNote]:
    notes: list[SessionNote] = []
    for line in lines:
        if not line.strip():
            if notes:
                notes[-1].body.append("")
            continue
        if line.startswith("### "):
            notes.append(SessionNote(heading=_one_line(line[4:])))
            continue
        if not notes:
            raise NoteSchemaError(f"session notes text before first ### block: {line!r}")
        notes[-1].body.append(line.rstrip())
    for n in notes:
        while n.body and not n.body[-1].strip():
            n.body.pop()
        if not n.heading:
            raise NoteSchemaError("session note block has empty heading")
    return notes


def parse_note(text: str, *, today: Optional[date] = None) -> WakeNote:
    """Strictly parse and validate note text. Never modifies input or disk."""
    if not isinstance(text, str) or not text.strip():
        raise NoteSchemaError("note is empty")
    text = text.lstrip("\ufeff")
    fm, body = _split_frontmatter(text)
    updated, updated_by, sid = _parse_frontmatter(fm)
    sections = _split_sections(body)
    todos = _parse_todos(sections["Priority Todos"])
    details = _parse_details(sections["Task Details"])
    background = _parse_background(sections["Background Info"])
    session_notes = _parse_session_notes(sections["Last Session Notes"])

    todo_ids = {t.id for t in todos}
    detail_ids = {d.id for d in details}
    for tid in todo_ids:
        if tid not in detail_ids:
            raise NoteSchemaError(f"todo {tid} has no Task Details block")
    for d in details:
        if d.id not in todo_ids and not d.archived:
            raise NoteSchemaError(
                f"Task Details block {d.id} has no todo and is not status: archived")

    return WakeNote(schema=SCHEMA, updated=updated, updated_by=updated_by, session_id=sid,
                    todos=todos, details=details, background=background,
                    session_notes=session_notes)


_RAW_PARSERS = tuple(zip(SECTION_TITLES, (_parse_todos, _parse_details, _parse_background, _parse_session_notes),
                         ("todos", "details", "background", "session_notes")))


def _trim_raw(lines):
    kept = [ln.rstrip() for ln in lines]
    while kept and not kept[-1].strip():
        kept.pop()
    return kept if any(x.strip() for x in kept) else []


_LEGACY_ID_PRI_RE = re.compile(r"^(?P<id>[A-Za-z0-9][A-Za-z0-9_-]{0,39})\s+(?:\[(?P<pri>P[0-3])\])?\s*(?:\[boss:(?P<raw>[^\]]*)\])?\s*(?P<title>.*)$")
_LEGACY_DUE_RE = re.compile(r"^(?P<title>.*?)\s*\(due\s+(?P<due>\d{4}-\d{2}-\d{2})\)\s*$")
_LEGACY_PRI_RE = re.compile(r"^(?P<pri>P[0-3])\s*[:\-]?\s+(?P<title>.+)$")
_LEGACY_DETAIL_H3 = re.compile(r"^###\s+(\S+)(?:\s+(.*))?$")
_LEGACY_DETAIL_LINE = re.compile(r"^\s*[-*]?\s*(goal|steps|done_when|where|steps?)\s*:\s*(.+)$", re.I)


def _legacy_todos(lines: list[str], detail_lines: Optional[list[str]] = None) -> tuple[list[Todo], list[TaskDetail]]:
    """Read hand written / legacy todo lines into structured Todos (read-only view).

    The original section text stays the source of truth on disk (raw_sections renders it
    verbatim); these Todo/Detail objects only let the wake engine see Boss priorities, dues and
    open items that were written in a plain form instead of the canonical 'id: ... | title: ...'
    line. Canonical lines never reach this parser (strict parse_note accepts them first).
    """
    todos: list[Todo] = []
    used: set[str] = set()
    next_n = 101

    def new_id() -> str:
        nonlocal next_n
        while f"t-{next_n}" in used:
            next_n += 1
        tid = f"t-{next_n}"  # deterministic, never collides with an id written in the note
        next_n += 1
        return tid

    for raw in lines:
        line = str(raw).strip()
        if not line.startswith(("- ", "* ")):
            continue
        body = line[2:].strip()
        status = "open"
        if body.startswith("["):
            close = body.find("]")
            box = body[1:close] if close > 0 else ""
            if box.strip().lower() in ("", "x"):
                status = "done" if box.strip().lower() == "x" else "open"
                body = body[close + 1:].strip()
        if not body:
            continue
        priority, boss_set, raw_priority, tid, due = "none", False, "", "", "none"
        due_m = _LEGACY_DUE_RE.match(body)
        if due_m:
            body, due = due_m.group("title").strip(), due_m.group("due")
        id_m = _LEGACY_ID_PRI_RE.match(body)
        if id_m and id_m.group("id").lower().startswith("t-") and (id_m.group("title") or id_m.group("pri")):
            tid = id_m.group("id")
            if id_m.group("pri"):
                priority, boss_set, raw_priority = id_m.group("pri"), True, id_m.group("raw") or id_m.group("pri")
            title = id_m.group("title").strip()
        else:
            pri_m = _LEGACY_PRI_RE.match(body)
            if pri_m:
                priority, boss_set, raw_priority = pri_m.group("pri"), True, pri_m.group("pri")
                title = pri_m.group("title").strip()
            else:
                title = body
        if not title and not tid:
            continue
        if not tid:
            tid = new_id()
        if tid in used:
            continue
        used.add(tid)
        todos.append(Todo(id=tid, title=_one_line(title) or "(untitled)", priority=priority,
                          boss_set=boss_set, boss_priority_raw=raw_priority, due=due, status=status))
    details: list[TaskDetail] = []
    cur: Optional[TaskDetail] = None
    for raw in (detail_lines or []):
        line = str(raw).rstrip()
        h = _LEGACY_DETAIL_H3.match(line.strip())
        if h and h.group(1) in used:
            cur = TaskDetail(id=h.group(1), goal=_one_line((h.group(2) or "").strip()))
            details.append(cur)
            continue
        if cur is None:
            continue
        m = _LEGACY_DETAIL_LINE.match(line)
        if not m:
            continue
        key, value = m.group(1).lower(), _one_line(m.group(2))
        if key == "goal":
            cur.goal = value or cur.goal
        elif key == "where":
            cur.where = value
        elif key == "done_when":
            cur.done_when = value
        elif key.startswith("step"):
            cur.steps.append(value)
    have = {d.id for d in details}
    for t in todos:
        if t.id not in have:
            details.append(TaskDetail(id=t.id, goal=t.title))
    return todos, details


def merge_parse(text: str, updated: str = "", today: Optional[date] = None):
    """Lenient plugin parse: valid sections structured, free text kept verbatim."""
    try:
        return parse_note(text, today=today), False
    except NoteSchemaError:
        pass
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    if lines and lines[0].strip() == "---":
        end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), 0)
        lines = lines[end + 1:]
    sections, cur = {}, None
    pre, extra, cur_extra = [], [], None
    for ln in lines:
        if ln.startswith("## "):
            title = _SECTION_ALIASES.get(ln[3:].strip().lower())
            if title in SECTION_TITLES:
                cur = sections.setdefault(title, [])
                cur_extra = None
            else:
                cur = None
                cur_extra = [ln]
                extra.append(cur_extra)
        elif cur is not None:
            cur.append(ln)
        elif cur_extra is not None:
            cur_extra.append(ln)
        else:
            pre.append(ln)
    if not sections and _trim_raw(lines):  # no known section at all: keep the whole text
        sections["Last Session Notes"] = lines
        pre, extra = [], []
    note = WakeNote(schema=SCHEMA, updated=updated or fmt_stamp(localize(None)))
    if _trim_raw(pre):
        note.raw_sections["__preamble__"] = _trim_raw(pre)
    note.extra_blocks = [_trim_raw(b) for b in extra if _trim_raw(b)]
    for title, fn, attr in _RAW_PARSERS:
        raw = sections.get(title) or []
        try:
            if title == "Last Session Notes":
                cut = next((i for i, ln in enumerate(raw) if ln.startswith("### ")), len(raw))
                if 0 < cut < len(raw):
                    try:
                        note.session_notes = _parse_session_notes(raw[cut:])
                        if _trim_raw(raw[:cut]):
                            note.raw_sections[title] = _trim_raw(raw[:cut])
                        continue
                    except NoteSchemaError:
                        pass
            setattr(note, attr, fn(raw))
        except NoteSchemaError:
            if _trim_raw(raw):
                note.raw_sections[title] = _trim_raw(raw)
    ids = {t.id for t in note.todos}
    for d in note.details:
        d.archived = d.archived or d.id not in ids
    if not note.todos and note.raw_sections.get("Priority Todos"):
        legacy_todos, legacy_details = _legacy_todos(note.raw_sections["Priority Todos"],
                                                     note.raw_sections.get("Task Details") or [])
        if legacy_todos:
            note.todos = legacy_todos
            if not note.details:
                note.details = legacy_details
    return note, True


# --------------------------------------------------------------------------- #
# render
# --------------------------------------------------------------------------- #

def sort_todos(todos: Iterable[Todo]) -> list[Todo]:
    def key(t: Todo):
        due_ord = 99999999
        if t.due != "none":
            try:
                due_ord = date.fromisoformat(t.due).toordinal()
            except ValueError:
                due_ord = 99999999
        return (
            PRIORITY_RANK.get(t.priority, 4),
            0 if t.boss_set else 1,
            STATUS_RANK.get(t.status, 2),
            due_ord,
            t.id,
        )
    return sorted(todos, key=key)


def _render_todo(t: Todo) -> str:
    box = "x" if t.status == "done" else " "
    parts = [
        f"id: {_one_line(t.id)}",
        f"priority: {t.priority}",
        f"boss_set: {_bool_text(t.boss_set)}",
    ]
    if t.boss_priority_raw:
        parts.append(f"boss_priority_raw: {_one_line(t.boss_priority_raw)}")
    parts.append(f"title: {_one_line(t.title)}")
    parts.append(f"due: {t.due}")
    parts.append(f"status: {t.status}")
    if t.done_at:
        parts.append(f"done_at: {t.done_at}")
    return f"- [{box}] " + " | ".join(parts)


def _render_detail(d: TaskDetail) -> list[str]:
    head = f"### {d.id}"
    if d.archived:
        head += " | status: archived"
    out = [head]
    if d.goal:
        out.append(f"goal: {_one_line(d.goal)}")
    if d.where:
        out.append(f"where: {_one_line(d.where)}")
    if d.steps:
        out.append("steps:")
        for i, s in enumerate(d.steps, 1):
            out.append(f"  {i}. {_one_line(s)}")
    if d.done_when:
        out.append(f"done_when: {_one_line(d.done_when)}")
    out.append(f"links: {_render_list(d.links)}")
    out.append(f"guardrails: {_render_list(d.guardrails)}")
    out.append(f"updated: {d.updated}")
    return out


def _render_background(b: BackgroundItem) -> str:
    parts = [f"kind: {b.kind}", f"text: {_one_line(b.text)}"]
    if b.source:
        parts.append(f"source: {_one_line(b.source)}")
    parts.append(f"expires: {b.expires}")
    return f"- [{b.id}] {b.date} | " + " | ".join(parts)


def render_sections(note: WakeNote) -> str:
    """Body sections only, canonical order, todos sorted. No frontmatter."""
    out: list[str] = []
    raw = note.raw_sections
    if raw.get("__preamble__"):
        out.extend(raw["__preamble__"])
        out.append("")
    out.append("## Priority Todos")
    out.extend(raw["Priority Todos"] if raw.get("Priority Todos")
               else (_render_todo(t) for t in sort_todos(note.todos)))
    out.append("")
    out.append("## Task Details")
    out.extend(raw["Task Details"] if raw.get("Task Details")
               else (ln for d in note.details for ln in _render_detail(d)))
    out.append("")
    out.append("## Background Info")
    out.extend(raw["Background Info"] if raw.get("Background Info")
               else (_render_background(b) for b in note.background))
    out.append("")
    out.append("## Last Session Notes")
    out.extend(raw.get("Last Session Notes") or [])
    for s in note.session_notes:
        out.append(f"### {_one_line(s.heading)}")
        out.extend(s.body)
    for block in note.extra_blocks or []:
        out.append("")
        out.extend(block)
    return "\n".join(out).rstrip() + "\n"


def render_note(note: WakeNote) -> str:
    sid = "null" if note.session_id is None else _one_line(note.session_id)
    head = [
        "---",
        f"schema: {SCHEMA}",
        f"updated: {note.updated}",
        f"updated_by: {note.updated_by}",
        f"session_id: {sid}",
        "---",
        "",
    ]
    return "\n".join(head) + render_sections(note)


def note_hash(note: WakeNote) -> str:
    """sha256 of the canonical body sections (frontmatter stamps excluded)."""
    return hashlib.sha256(render_sections(note).encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------- #
# defaults and write preparation
# --------------------------------------------------------------------------- #

def new_note(now: Optional[datetime] = None, tz: timezone = DEFAULT_TZ,
             updated_by: str = DEFAULT_UPDATED_BY, session_id: Optional[str] = None) -> WakeNote:
    dt = localize(now, tz)
    return WakeNote(schema=SCHEMA, updated=fmt_stamp(dt), updated_by=updated_by,
                    session_id=session_id)


def prepare_for_write(note: WakeNote, *, today: date, warnings: list[str]) -> tuple[WakeNote, int, int, int]:
    """Return a copy with pruning/sorting/sanitising applied for a write."""
    pruned_todos = 0
    pruned_bg = 0
    pruned_sessions = 0

    kept_todos: list[Todo] = []
    dropped_ids: set[str] = set()
    for t in note.todos:
        if t.status == "done" and t.done_at:
            age = today - date.fromisoformat(t.done_at)
            if age.days > DONE_RETENTION_DAYS:
                pruned_todos += 1
                dropped_ids.add(t.id)
                continue
        kept_todos.append(replace(t, title=_one_line(t.title) or "(untitled)"))

    kept_details: list[TaskDetail] = []
    seen_detail_ids: set[str] = set()
    note_ids = {t.id for t in kept_todos}
    for d in note.details:
        if d.id in dropped_ids:
            continue
        if d.id in seen_detail_ids:
            warnings.append(f"dropped duplicate detail {d.id}")
            continue
        seen_detail_ids.add(d.id)
        kept_details.append(replace(d, steps=list(d.steps), links=list(d.links),
                                    guardrails=list(d.guardrails)))
    # Every remaining todo needs a detail block.
    for t in kept_todos:
        if t.id not in seen_detail_ids:
            kept_details.append(TaskDetail(id=t.id, goal=t.title, updated=""))
            seen_detail_ids.add(t.id)
            warnings.append(f"created missing detail block for {t.id}")
    kept_details = [d for d in kept_details if d.id in note_ids or d.archived]

    kept_bg: list[BackgroundItem] = []
    for b in note.background:
        if b.expires != "none" and date.fromisoformat(b.expires) < today:
            pruned_bg += 1
            continue
        if _looks_secret(b.text) or _looks_secret(b.source):
            pruned_bg += 1
            warnings.append(f"dropped background item {b.id} that looks like a secret")
            continue
        kept_bg.append(replace(b))

    sessions = []
    for s in note.session_notes:
        body = _clean_session_body(s.body)
        heading = _one_line(s.heading) or "(session note)"
        sessions.append(SessionNote(heading=heading, body=body))
    if len(sessions) > MAX_SESSION_NOTES:
        pruned_sessions = len(sessions) - MAX_SESSION_NOTES
        sessions = sessions[-MAX_SESSION_NOTES:]

    prepared = WakeNote(schema=SCHEMA, updated=note.updated, updated_by=note.updated_by,
                        session_id=note.session_id, todos=sort_todos(kept_todos),
                        details=kept_details, background=kept_bg, session_notes=sessions,
                        raw_sections=dict(note.raw_sections),
                        extra_blocks=[list(b) for b in note.extra_blocks or []])
    return prepared, pruned_todos, pruned_bg, pruned_sessions


# --------------------------------------------------------------------------- #
# path safety, locking, atomic write
# --------------------------------------------------------------------------- #

def assert_safe_note_path(path: str | os.PathLike) -> Path:
    p = Path(path)
    if p.name.lower() in LOCKED_BASENAMES:
        raise NoteSchemaError(f"refusing locked path: {p}")
    if p.exists() and p.is_dir():
        raise NoteSchemaError(f"note path is a directory: {p}")
    return p


def _acquire_lock(lock_path: Path) -> bool:
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    for attempt in range(2):
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            try:
                os.write(fd, f"pid={os.getpid()} at={int(time.time())}\n".encode("ascii"))
            finally:
                os.close(fd)
            return True
        except FileExistsError:
            try:
                age = time.time() - lock_path.stat().st_mtime
            except OSError:
                continue
            if age > LOCK_STALE_SECONDS and attempt == 0:
                try:
                    lock_path.unlink()
                except OSError:
                    return False
                continue
            return False
    return False


def _release_lock(lock_path: Path) -> None:
    try:
        lock_path.unlink()
    except OSError:
        pass


def _atomic_write(path: Path, text: str) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = text.encode("utf-8")
    tmp = path.parent / f".{path.name}.tmp-{os.getpid()}-{int(time.time() * 1000) % 100000}"
    with open(tmp, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    return len(data)


def _existing_backup_matching(path: Path, raw: bytes):
    """Return an existing sibling corrupt-backup with identical bytes, else None (no duplicate backups)."""
    try:
        for cand in sorted(path.parent.glob(path.name + ".corrupt-*.bak")):
            try:
                if cand.is_file() and cand.read_bytes() == raw:
                    return cand
            except OSError:
                continue
    except OSError:
        pass
    return None


def _backup_path_for(path: Path, tz: timezone, now: datetime) -> Path:
    stamp = now.astimezone(tz).strftime("%Y%m%d-%H%M%S")
    base = path.with_name(f"{path.name}.corrupt-{stamp}")
    candidate = base.with_name(base.name + ".bak")
    n = 1
    while candidate.exists():
        candidate = base.with_name(f"{base.name}-{n}.bak")
        n += 1
    return candidate


# --------------------------------------------------------------------------- #
# public read / write entry points
# --------------------------------------------------------------------------- #

def save_note(path: str | os.PathLike, note: WakeNote, *, now: Optional[datetime] = None,
              tz: timezone = DEFAULT_TZ, updated_by: Optional[str] = None,
              lock_path: Optional[str | os.PathLike] = None,
              today: Optional[date] = None) -> WriteResult:
    """Validate, prune, sort and atomically write the note. Never leaves a partial file."""
    p = assert_safe_note_path(path)
    dt = localize(now, tz)
    use_today = today or dt.date()
    warnings: list[str] = []
    prepared, pt, pb, ps = prepare_for_write(note, today=use_today, warnings=warnings)
    prepared.updated = fmt_stamp(dt)
    if updated_by is not None:
        if updated_by not in UPDATED_BY_VALUES:
            raise NoteSchemaError(f"bad updated_by: {updated_by!r}")
        prepared.updated_by = updated_by
    if prepared.updated_by not in UPDATED_BY_VALUES:
        prepared.updated_by = DEFAULT_UPDATED_BY
    text = render_note(prepared)
    # Self check: the writer must never emit a note its own parser rejects.
    try:
        reparsed = parse_note(text, today=use_today)
    except NoteSchemaError as exc:
        if not prepared.raw_sections:
            raise NoteSchemaError(f"note failed validation before write: {exc}") from exc
        reparsed, merged = merge_parse(text, prepared.updated, use_today)
        if not merged:
            raise NoteSchemaError(f"note failed validation before write: {exc}") from exc
    if render_note(reparsed) != text:
        raise NoteSchemaError("rendered note is not round-trip stable")

    lock = Path(lock_path) if lock_path is not None else None
    acquired = False
    if lock is not None:
        acquired = _acquire_lock(lock)
        if not acquired:
            return WriteResult(ok=False, path=str(p), updated=prepared.updated, warnings=warnings,
                               pruned_todos=pt, pruned_background=pb, pruned_sessions=ps,
                               reason="locked", note=prepared)
    try:
        nbytes = _atomic_write(p, text)
    finally:
        if lock is not None and acquired:
            _release_lock(lock)
    return WriteResult(ok=True, path=str(p), updated=prepared.updated, bytes_written=nbytes,
                       warnings=warnings, pruned_todos=pt, pruned_background=pb,
                       pruned_sessions=ps, note=prepared)


def load_note(path: str | os.PathLike, *, now: Optional[datetime] = None,
              tz: timezone = DEFAULT_TZ, recover: bool = True,
              lock_path: Optional[str | os.PathLike] = None,
              today: Optional[date] = None, merge: bool = False) -> NoteReadResult:
    """Read the note once. Missing or corrupt/malformed input is rebuilt clean when
    recover=True (default); the corrupt bytes are kept in a sibling .bak file.
    With recover=False a bad note raises NoteSchemaError instead."""
    p = assert_safe_note_path(path)
    dt = localize(now, tz)
    use_today = today or dt.date()
    warnings: list[str] = []

    backup_path: Optional[str] = None
    if not p.exists():
        if not recover:
            raise NoteSchemaError(f"note missing: {p}")
        clean = new_note(dt, tz=tz)
        res = save_note(p, clean, now=dt, tz=tz, updated_by=DEFAULT_UPDATED_BY,
                        lock_path=lock_path, today=use_today)
        if not res.ok:
            raise NoteLocked(f"could not rebuild missing note, lock held: {p}")
        return NoteReadResult(path=str(p), status="rebuilt_missing", note=res.note or clean,
                              warnings=["note was missing; rebuilt clean note"])

    raw = p.read_bytes()
    try:
        text = raw.decode("utf-8-sig")
        decode_error = None
    except UnicodeDecodeError as exc:
        text = raw.decode("utf-8", errors="replace")
        decode_error = f"invalid utf-8: {exc}"

    reason = decode_error
    note: Optional[WakeNote] = None
    if reason is None:
        try:
            note = parse_note(text, today=use_today)
        except NoteSchemaError as exc:
            reason = str(exc)
    if note is None and merge and decode_error is None and text.strip():
        merged_note, merged = merge_parse(text, updated=fmt_stamp(dt), today=use_today)
        if merged:
            return NoteReadResult(path=str(p), status="ok", note=merged_note,
                                  warnings=["merged note: free text kept as-is"])
    if note is not None:
        return NoteReadResult(path=str(p), status="ok", note=note)
    if merge and note is None:
        # Merge-mode readers (the wake plugin) never rebuild over existing bytes:
        # the corrupt bytes are backed up, the note is left untouched so no section
        # text is lost, and the caller sees note=None (nothing is written over it).
        backup_path = None
        existing_bp = _existing_backup_matching(p, raw)
        if existing_bp is not None:
            backup_path = str(existing_bp)
        else:
            try:
                bp = _backup_path_for(p, tz, dt)
                bp.write_bytes(raw)
                backup_path = str(bp)
            except OSError as exc:
                warnings.append(f"backup failed: {exc}")
        warnings.append(f"kept existing note untouched: {reason or 'unreadable'}")
        return NoteReadResult(path=str(p), status="corrupt", note=None, warnings=warnings,
                              backup_path=backup_path)

    if not recover:
        raise NoteSchemaError(f"invalid note {p}: {reason}")

    backup_path = None
    try:
        bp = _backup_path_for(p, tz, dt)
        bp.write_bytes(raw)
        backup_path = str(bp)
    except OSError as exc:
        warnings.append(f"backup failed: {exc}")
    warnings.append(f"rebuilt corrupt note: {reason}")
    clean = new_note(dt, tz=tz)
    res = save_note(p, clean, now=dt, tz=tz, updated_by=DEFAULT_UPDATED_BY,
                    lock_path=lock_path, today=use_today)
    if not res.ok:
        raise NoteLocked(f"could not rebuild corrupt note, lock held: {p}")
    return NoteReadResult(path=str(p), status="rebuilt_corrupt", note=res.note or clean,
                          warnings=warnings, backup_path=backup_path)


def _sn_key(x):
    return (str(x.heading).strip(), tuple(str(y) for y in x.body))


def _is_timer_note(x):
    return str(x.heading).strip().endswith("(timer)")


def _is_quiet_timer_update(base_body, add_body):
    """True when add_body is the base timer body plus one appended line, capped at 12 lines
    (the quiet-tick rewrite done in WakeNoteAdapter.record_wake)."""
    b = [str(y) for y in base_body]
    a = [str(y) for y in add_body]
    if not a:
        return False
    if a == b:
        return True
    if len(a) <= 1:
        return False
    return a[:-1] == b[-(len(a) - 1):]


def merge_notes(base: WakeNote, add: WakeNote) -> WakeNote:
    """Union two notes: base (from disk) wins, structured items from add are added by id.

    The disk copy is authoritative for existing ids: an in-memory change to an existing todo,
    detail or background item (for example checking a todo off) is not written, only new ids
    and new session notes are appended. That fits the wake plugin's append-only session notes.
    """
    out = WakeNote(
        schema=base.schema, updated=base.updated, updated_by=base.updated_by,
        session_id=base.session_id,
        todos=[replace(t) for t in base.todos],
        details=[replace(d, steps=list(d.steps), links=list(d.links),
                         guardrails=list(d.guardrails)) for d in base.details],
        background=[replace(b) for b in base.background],
        session_notes=[SessionNote(x.heading, list(x.body)) for x in base.session_notes],
        raw_sections={k: list(v) for k, v in (base.raw_sections or {}).items()},
        extra_blocks=[list(b) for b in (base.extra_blocks or [])],
    )
    for attr in ("todos", "details", "background"):
        seen = {x.id for x in getattr(out, attr)}
        for x in getattr(add, attr):
            if x.id not in seen:
                copy = replace(x)
                if hasattr(copy, "steps"):
                    copy = replace(copy, steps=list(copy.steps), links=list(copy.links),
                                   guardrails=list(copy.guardrails))
                getattr(out, attr).append(copy)
                seen.add(x.id)
    # A quiet timer tick rewrites the trailing "(timer)" session note in memory (same entry, one more
    # line). Replace the disk copy instead of appending a duplicate timer heading on every tick.
    if out.session_notes and add.session_notes:
        b_last, a_last = out.session_notes[-1], add.session_notes[-1]
        if (_is_timer_note(b_last) and _is_timer_note(a_last)
                and _is_quiet_timer_update(b_last.body, a_last.body)):
            out.session_notes[-1] = SessionNote(a_last.heading, list(a_last.body))
    seen_sn = {_sn_key(x) for x in out.session_notes}
    for x in add.session_notes:
        if _sn_key(x) not in seen_sn:
            out.session_notes.append(SessionNote(x.heading, list(x.body)))
            seen_sn.add(_sn_key(x))
    known_raw = set(out.raw_sections)
    # The canonical sections always exist on the disk note as structured fields: never import an
    # add raw copy over them, or older free-text bytes would overwrite newer schema-valid disk edits.
    structured_sections = {"Priority Todos", "Task Details", "Background Info", "Last Session Notes"}
    for k, v in (add.raw_sections or {}).items():
        if k not in known_raw and k not in structured_sections and v:
            out.raw_sections[k] = list(v)
    if not out.extra_blocks and add.extra_blocks:
        out.extra_blocks = [list(b) for b in add.extra_blocks]
    return out


def save_note_merging(path: str | os.PathLike, note: WakeNote, *, now: Optional[datetime] = None,
                      tz: timezone = DEFAULT_TZ, updated_by: Optional[str] = None,
                      lock_path: Optional[str | os.PathLike] = None,
                      today: Optional[date] = None) -> WriteResult:
    """Merge-safe save: re-read the note on disk, merge, then write once atomically.

    Existing section text on disk is never replaced by the in-memory copy. An existing file that
    cannot be decoded is left byte-for-byte untouched and the write is refused.
    """
    p = assert_safe_note_path(path)
    dt = localize(now, tz)
    use_today = today or dt.date()
    existing = b""
    if p.exists():
        try:
            existing = p.read_bytes()
        except OSError as exc:
            return WriteResult(ok=False, path=str(p), updated=fmt_stamp(dt),
                               reason=f"existing_unreadable: {exc}")
    if not existing.strip():
        base = None
    else:
        try:
            text = existing.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            return WriteResult(ok=False, path=str(p), updated=fmt_stamp(dt),
                               reason=f"existing_unreadable: {exc}")
        try:
            base = parse_note(text, today=use_today)
        except NoteSchemaError:
            base, _merged = merge_parse(text, updated=fmt_stamp(dt), today=use_today)
    if base is None:
        return save_note(p, note, now=dt, tz=tz, updated_by=updated_by,
                         lock_path=lock_path, today=use_today)
    return save_note(p, merge_notes(base, note), now=dt, tz=tz, updated_by=updated_by,
                     lock_path=lock_path, today=use_today)


# --------------------------------------------------------------------------- #
# small mutation helpers (keep the boss-priority rule in one place)
# --------------------------------------------------------------------------- #

def record_boss_priority(todo: Todo, raw_word: str, priority: str) -> Todo:
    """Record a priority Boss himself set. Only this path may set P0..P3."""
    if priority not in PRIORITIES:
        raise ValueError(f"priority must be one of {PRIORITIES}: {priority!r}")
    word = _one_line(raw_word)
    if not word:
        raise ValueError("boss_priority_raw must hold the exact word Boss used")
    todo.priority = priority
    todo.boss_set = True
    todo.boss_priority_raw = word
    return todo


def set_priority(todo: Todo, priority: str) -> Todo:
    """Plugin-side priority change. Refuses to invent or upgrade a priority Boss did not set."""
    if priority not in PRIORITIES:
        raise ValueError(f"priority must be one of {PRIORITIES}: {priority!r}")
    if priority != "none" and not todo.boss_set:
        raise ValueError("refusing to set a priority on a task boss_set=false")
    todo.priority = priority
    return todo


def mark_done(todo: Todo, on_date: date) -> Todo:
    todo.status = "done"
    todo.done_at = on_date.isoformat()
    return todo


def add_todo(note: WakeNote, todo: Todo, detail: TaskDetail) -> None:
    if any(t.id == todo.id for t in note.todos):
        raise ValueError(f"todo id already exists: {todo.id}")
    if any(d.id == detail.id for d in note.details):
        raise ValueError(f"detail id already exists: {detail.id}")
    if detail.id != todo.id:
        raise ValueError("detail id must equal todo id")
    if not detail.goal:
        raise ValueError("detail needs a goal")
    note.todos.append(todo)
    note.todos = sort_todos(note.todos)
    note.details.append(detail)


def add_background_item(note: WakeNote, item: BackgroundItem) -> None:
    if item.kind not in BG_KINDS:
        raise ValueError(f"bad background kind: {item.kind!r}")
    if any(b.id == item.id for b in note.background):
        raise ValueError(f"background id already exists: {item.id}")
    if _looks_secret(item.text) or _looks_secret(item.source):
        raise ValueError("background item looks like a secret; refusing to store it")
    _parse_date(item.date, "background date")
    if item.expires != "none":
        _parse_date(item.expires, "background expires")
    note.background.append(item)


def append_session_note(note: WakeNote, heading: str, lines: Iterable[str],
                        keep: int = MAX_SESSION_NOTES) -> None:
    note.session_notes.append(SessionNote(heading=_one_line(heading),
                                          body=_clean_session_body(lines)))
    if len(note.session_notes) > keep:
        note.session_notes = note.session_notes[-keep:]


def append_wake_note(note: WakeNote, at: datetime, tz_label: str = DEFAULT_TZ_LABEL,
                     did: Iterable[str] = (), open_items: Iterable[str] = (),
                     next_step: str = "") -> None:
    """Append '### <time> PT (wake)' under Last Session Notes when the wake acted."""
    lines = [f"- did: {_one_line(x)}" for x in did if _one_line(x)]
    lines += [f"- open: {_one_line(x)}" for x in open_items if _one_line(x)]
    if next_step:
        lines.append(f"- next: {_one_line(next_step)}")
    if not lines:
        lines.append("- did: wake checked, nothing new")
    append_session_note(note, f"{fmt_pt_heading(at, tz_label)} (wake)", lines)


def find_todo(note: WakeNote, todo_id: str) -> Optional[Todo]:
    for t in note.todos:
        if t.id == todo_id:
            return t
    return None


# Contract wording aliases for sibling pieces: reads and writes the note.
read_note = load_note
write_note = save_note
