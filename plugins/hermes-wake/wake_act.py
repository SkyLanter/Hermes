"""wake_act: act on every 2-minute wake instead of only reading.

Every timer tick calls WakeActor.tick(snapshot, note, now):
  1. reads the wake playbook (cfg wake_playbook, then the default vault playbooks) and returns
     a short excerpt for the hidden wake prompt;
  2. checks the results (RESULTS-FOR-HERMES.md section states), the job board (JOBS.md rows)
     and the queue (router queued count, waiting inbox handoffs, job dir states);
  3. picks the ONE next real action by priority: fix, relaunch, retry, dispatch, fix a
     blocked board row, or start_next_todo when nothing is busy;
  4. runs the wired executor (cfg wake_act, falling back to cfg hyper_act) or returns the
     action as an ACT NOW instruction for the hidden wake turn to perform.

Silence rule: no candidate, or a candidate already handled in this session, gives acted False
and an empty report, so the wake stays suppressed and Boss gets no message. A candidate that
was handled is forgotten once its condition clears, so the next real problem acts again.
A failing executor is retried with backoff and, after MAX_ACT_ATTEMPTS tries, reported once
and skipped so lower-priority work still runs. A no-executor action is marked handled only
after the wake is delivered (confirm_delivered). Board rows that need Boss are never acted on.
"""
from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

log = logging.getLogger(__name__)

PLAYBOOK_CANDIDATES = (
    "C:/Users/skyla/Documents/HermesVault/03-NOTES/HERMES-WAKE-PLAYBOOK.md",
    "C:/Users/skyla/Documents/HermesVault/01-RULES/PROACTIVE-PLAYBOOK.md",
)
PLAYBOOK_MAX_CHARS = 2500
BROKEN_WORDS = ("off", "down", "fail", "block", "stuck", "error", "broken", "dead", "unreachable")
BLOCKED_WORDS = ("block", "stuck", "dead")
FAILED_WORDS = ("fail", "error")
ACTIVE_WORDS = ("run", "work", "activ", "busy", "queue", "pend", "start")
BLOCKED_RE = re.compile(r"\b(?:block|blocked|blocking|stuck|dead)\b", re.I)
FAILED_RE = re.compile(r"\b(?:fail|failed|failing|failure|error|errored)\b", re.I)
ACTIVE_RE = re.compile(r"\b(?:run|running|work|working|active|busy|queue|queued|pending|start|started)\b", re.I)
MAX_ACT_ATTEMPTS = 3
ACT_RETRY_BASE = 120.0
ACT_RETRY_CAP = 900.0
VERB = {"fix": "fixed", "relaunch": "relaunched", "retry": "retried", "dispatch": "dispatched",
        "start_next_todo": "started next todo"}


def txt(v):
    return " ".join(str(v or "").split())


def _bad(value):
    low = txt(value).lower()
    return low in ("off", "false", "no") or any(w in low for w in BROKEN_WORDS)


def _needs_boss(value):
    v = txt(value).lower()
    return v not in ("", "no", "n", "none", "-", "false", "0", "n/a", "na")


def _read_text(path, limit=None):
    if not path:
        return ""
    try:
        text = Path(str(path)).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    if limit and len(text) > limit:
        return text[:limit]
    return text


def job_states(text):
    """Per '## ' section state fields: {job_id: {title, state, verdict}} (same shape as wake_signals)."""
    out = {}
    for block in str(text or "").split("\n## "):
        lines = block.splitlines()
        if not lines:
            continue
        hdr = lines[0][3:] if lines[0].startswith("## ") else lines[0]
        m = re.match(r"^([A-Za-z0-9][A-Za-z0-9_.-]{0,79})(.*)$", hdr.strip())
        if not m:
            continue
        jid, rest = m.group(1), m.group(2).strip()
        state = ""
        parts = rest.split(None, 1)
        first = parts[0].rstrip(":").lower() if parts else ""
        if first in ("running", "done", "complete", "completed", "blocked", "stuck",
                     "failed", "fail", "queued", "pending", "error", "working"):
            state = first
        body = "\n".join(lines[1:])
        sm = re.search(r"\b(?:state|status)\s*[:=]\s*([a-z_][a-z_-]{0,23})", body, re.I)
        out[jid[:80]] = {"title": rest[:60], "state": state or (sm.group(1).lower() if sm else "")}
    return out


def board_rows(text):
    """JOBS.md table rows: [{id, status, needs_boss, next_step}] (header and separator rows skipped)."""
    rows = []
    idx = {"id": 0, "status": 3, "needs_boss": 7, "next_step": 8}
    for ln in str(text or "").splitlines():
        if not ln.strip().startswith("|"):
            continue
        cells = [c.strip() for c in ln.strip().strip("|").split("|")]
        if len(cells) < 2 or set("".join(cells)) <= set("-: "):
            continue
        low = [c.lower() for c in cells]
        if "id" in low and any("status" in c for c in low):
            for i, c in enumerate(low):
                if c == "id":
                    idx["id"] = i
                elif c == "status":
                    idx["status"] = i
                elif "needs boss" in c:
                    idx["needs_boss"] = i
                elif "next step" in c:
                    idx["next_step"] = i
            continue
        rid = cells[idx["id"]] if idx["id"] < len(cells) else ""
        if not rid or rid.lower() == "id":
            continue
        rows.append({
            "id": rid[:80],
            "status": cells[idx["status"]].lower() if idx["status"] < len(cells) else "",
            "needs_boss": cells[idx["needs_boss"]].lower() if idx["needs_boss"] < len(cells) else "",
            "next_step": cells[idx["next_step"]] if idx["next_step"] < len(cells) else "",
        })
    return rows


class WakeActor:
    """Read the wake playbook, check results/board/queue, take the next real action."""

    def __init__(self, act=None, playbook_paths=None, playbook_text="", results_path="",
                 board_path="", inbox_dir="", clock=None, tz_offset=-8):
        self.act = act
        if isinstance(playbook_paths, (list, tuple)):
            cands = [str(p) for p in playbook_paths if str(p)]
        elif playbook_paths:
            cands = [str(playbook_paths)]
        else:
            cands = []
        for p in PLAYBOOK_CANDIDATES:
            if p not in cands:
                cands.append(p)
        self.playbook_paths = cands or list(PLAYBOOK_CANDIDATES)
        self.playbook_text = str(playbook_text or "")
        self.results_path = str(results_path or "")
        self.board_path = str(board_path or "")
        self.inbox_dir = str(inbox_dir or "")
        self.clock = clock
        self.tz = timezone(timedelta(hours=float(tz_offset or -8)))
        self.handled = set()
        self.failures = {}
        self.reads = 0

    # ---- 1. read the wake playbook ---- #
    def read_playbook(self):
        if self.playbook_text:
            body = self.playbook_text
            return {"ok": True, "path": "inline", "excerpt": body[-PLAYBOOK_MAX_CHARS:]}
        for path in self.playbook_paths:
            body = _read_text(path)
            if body.strip():
                return {"ok": True, "path": path, "excerpt": body[:PLAYBOOK_MAX_CHARS]}
        return {"ok": False, "path": (self.playbook_paths or [""])[0], "excerpt": ""}

    # ---- 2. check results / board / queue ---- #
    def check(self, snapshot, note=None):
        state = snapshot if isinstance(snapshot, dict) else {}
        rw = state.get("resultwatch") if isinstance(state.get("resultwatch"), dict) else {}
        results_text = _read_text(self.results_path)
        board_text = _read_text(self.board_path)
        results = job_states(results_text)
        board = board_rows(board_text)
        jobs = {}
        for k, v in rw.items():
            if isinstance(k, str) and k.startswith("jobdir:") and k.endswith(":state"):
                jobs[k[7:-6]] = txt(v).lower()
        inbox = []
        if self.inbox_dir:
            try:
                inbox = sorted(p.name for p in Path(self.inbox_dir).glob("*.json"))
            except OSError:
                inbox = []
        todos = [t for t in (getattr(note, "todos", None) or [])
                 if str(getattr(t, "status", "open")).lower() not in ("done", "completed", "closed")]
        return {"results": results, "board": board, "jobs": jobs, "inbox": inbox, "todos": todos,
                "checked": {"results_sections": len(results), "board_rows": len(board),
                            "queue_items": len(jobs) + len(inbox) + len(todos)}}

    # ---- 3. pick the next real action ---- #
    def candidates(self, snapshot, info):
        """All current candidates in priority order: [(kind, target, why), ...]."""
        state = snapshot if isinstance(snapshot, dict) else {}
        out = []
        devs = (state.get("devices") or {}).get("devices") or {}
        for name, val in sorted(devs.items()):
            if _bad(val):
                out.append(("fix", str(name), "gateway %s is down (%s)" % (name, txt(val)[:40])))
        jobs = info.get("jobs") or {}
        for jid in sorted(jobs):
            st = jobs[jid]
            if BLOCKED_RE.search(st):
                out.append(("relaunch", jid, "job %s is %s" % (jid, st)))
        for jid in sorted(jobs):
            st = jobs[jid]
            if FAILED_RE.search(st):
                out.append(("retry", jid, "job %s is %s" % (jid, st)))
        results = info.get("results") or {}
        for jid in sorted(results):
            st = str(results[jid].get("state") or "")
            if BLOCKED_RE.search(st):
                out.append(("relaunch", jid, "results job %s is %s" % (jid, st)))
        for jid in sorted(results):
            st = str(results[jid].get("state") or "")
            if FAILED_RE.search(st):
                out.append(("retry", jid, "results job %s is %s" % (jid, st)))
        for row in info.get("board") or []:
            if _needs_boss(row.get("needs_boss")):
                continue
            st = row.get("status", "")
            if BLOCKED_RE.search(st) or FAILED_RE.search(st):
                out.append(("fix", row["id"], "board row %s is %s" % (row["id"], st[:40])))
        for jid in sorted(jobs):
            st = jobs[jid]
            if st in ("queued", "pending", "waiting"):
                out.append(("dispatch", jid, "job %s is queued" % jid))
        inbox = info.get("inbox") or []
        for name in inbox:
            out.append(("dispatch", name[:-5] if name.endswith(".json") else name,
                        "inbox handoff waiting"))
        queued = 0
        try:
            queued = int((state.get("router") or {}).get("queued", 0) or 0)
        except (TypeError, ValueError):
            queued = 0
        if queued > 0:
            out.append(("dispatch", "router-queue", "%d queued for dispatch" % queued))
        busy = (queued > 0 or bool(inbox)
                or any(ACTIVE_RE.search(str(st)) for st in jobs.values())
                or any(ACTIVE_RE.search(str(r.get("status") or "")) for r in (info.get("board") or []))
                or any(ACTIVE_RE.search(str(v.get("state") or "")) for v in (info.get("results") or {}).values()
                       if isinstance(v, dict)))
        todos = info.get("todos") or []
        if todos and not busy:
            for t in todos:
                out.append(("start_next_todo", str(getattr(t, "id", "todo")), "open todo, nothing is busy"))
        return out

    def pick(self, snapshot, info, now=None):
        """First candidate whose condition is not already handled and not in failure backoff."""
        for candidate in self.candidates(snapshot, info):
            key = candidate[0] + ":" + candidate[1]
            if key in self.handled:
                continue
            f = self.failures.get(key)
            if f and now is not None and now < float(f.get("next") or 0):
                continue
            return candidate
        return None

    # ---- 4. act (or hand the action to the hidden wake turn) ---- #
    def tick(self, snapshot, note=None, now=None):
        now = (self.clock() if self.clock else time.time()) if now is None else float(now)
        playbook = self.read_playbook()
        self.reads += 1
        info = self.check(snapshot, note)
        active = {c[0] + ":" + c[1] for c in self.candidates(snapshot, info)}
        # forget handled keys and failure counts whose condition cleared; keep every condition still present
        self.handled &= active
        self.failures = {k: v for k, v in self.failures.items() if k in active}
        todo = self.pick(snapshot, info, now=now)
        action, key = None, ""
        if todo:
            kind, target, why = todo
            key = kind + ":" + target
            if key not in self.handled:
                executed = self.act is not None
                ok = False
                if executed:
                    try:
                        ok = bool(self.act(kind, target))
                    except Exception:
                        log.exception("wake act executor failed for %s %s", kind, target)
                        ok = False
                action = {"kind": kind, "target": target, "why": why, "ok": ok, "executed": executed}
        clock = datetime.fromtimestamp(now, self.tz).strftime("%H:%M:%S PT")
        report, instruction, pending_key = "", "", ""
        acted = False
        if action is not None:
            kind, target, why = action["kind"], action["target"], action["why"]
            if not action["executed"]:
                instruction = "ACT NOW: %s %s (%s)" % (kind, target, why)
            if action["executed"]:
                if action["ok"]:
                    acted = True
                    self.handled.add(key)
                    self.failures.pop(key, None)
                    report = "Wake act: %s %s (%s) [%s]" % (VERB.get(kind, kind), target, why, clock)
                else:
                    # executor said no: back off, and after MAX_ACT_ATTEMPTS report once and skip it
                    f = self.failures.get(key) or {"count": 0, "next": 0.0, "reported": False}
                    f["count"] += 1
                    f["next"] = now + min(ACT_RETRY_BASE * (2 ** min(f["count"] - 1, 6)), ACT_RETRY_CAP)
                    self.failures[key] = f
                    log.warning("wake act executor failed for %s %s (%s), attempt %d/%d",
                                kind, target, why, f["count"], MAX_ACT_ATTEMPTS)
                    if f["count"] >= MAX_ACT_ATTEMPTS and not f["reported"]:
                        f["reported"] = True
                        self.handled.add(key)
                        action["failed"] = True
                        report = "Wake act failed after %d tries: %s %s (%s) [%s]" % (
                            f["count"], kind, target, why, clock)
            else:
                # no executor wired: the hidden wake turn performs it; never claim it was done.
                # Mark handled only after the wake is delivered (confirm_delivered).
                pending_key = key
                report = "Wake act needed: %s %s (%s) [%s]" % (kind, target, why, clock)
        return {"acted": acted, "action": action, "act_needed": bool(action and not action["executed"]),
                "report": report, "instruction": instruction, "playbook": playbook,
                "pending_key": pending_key, "checked": info["checked"], "at": clock}

    def confirm_delivered(self, key):
        """Mark a no-executor action handled once its wake was actually delivered."""
        if key:
            self.handled.add(str(key))
