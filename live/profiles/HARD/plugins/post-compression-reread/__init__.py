"""post-compression-reread: after every committed context compaction, make the agent reread state.

Armed by the ``post_compaction`` hook (fires once per committed compaction). For device-router
jobs (HERMES_DEVICE_ROUTER_JOB set by worker.py), ``pre_tool_call`` blocks any tool call until
the agent has attempted to read a job-state file (progress.md / brief.md / result.md) AND a
lessons file (GAME-QUALITY-LESSONS.md or any *lessons* file). For normal chat, ``pre_llm_call``
injects the same reread instruction into the next turn instead of blocking.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from pathlib import Path

logger = logging.getLogger(__name__)

_LOCK = threading.RLock()
_PENDING: dict = {}
_MAX_AGE = 6 * 3600

MSG = (
    "[post-compression reread] Your context was just compressed. Before continuing, reread your "
    "job state: progress.md in your job/work folder (or the job root's brief.md and result.md "
    "if there is no progress.md), AND the lessons file "
    "(C:\\hermes\\home\\jobs\\games\\GAME-QUALITY-LESSONS.md for games jobs, or the lessons file "
    "named in your brief). Read both with read_file now, then continue the task."
)


def _log(line: str) -> None:
    try:
        home = Path(os.environ.get("HERMES_HOME") or r"C:\hermes\home")
        p = home / "logs" / "post-compression-reread.log"
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + line + "\n")
    except Exception:
        pass


def _job_cwd(sid: str) -> str:
    """cwd of a gateway session from state.db (any profile), '' when unknown."""
    import sqlite3
    try:
        home = Path(os.environ.get("HERMES_HOME") or r"C:\hermes\home")
        candidates = [home / "state.db", home.parent / "state.db"]
        for base in (home, home.parent):
            try:
                candidates.extend(sorted(base.glob("profiles/*/state.db"))[:8])
            except Exception:
                pass
        candidates.append(Path(r"C:\hermes\home\profiles\hard\state.db"))
        seen = set()
        for db in candidates:
            try:
                key = str(db).lower()
                if key in seen or not db.exists():
                    continue
                seen.add(key)
                con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=1)
                try:
                    row = con.execute(
                        "select cwd from sessions where id=? or session_key=? limit 1", (sid, sid)
                    ).fetchone()
                    if not row and sid:
                        row = con.execute(
                            "select cwd from sessions where id like ? or session_key like ? limit 1",
                            (sid + "%", "%" + sid + "%"),
                        ).fetchone()
                    if row and row[0]:
                        return str(row[0])
                finally:
                    con.close()
            except Exception:
                continue
        return ""
    except Exception:
        return ""


def _is_job(sid: str = "") -> bool:
    if os.environ.get("HERMES_DEVICE_ROUTER_JOB"):
        return True
    if sid:
        cwd = _job_cwd(sid).replace("/", "\\").lower()
        if "\\ai\\shared\\jobs\\" in cwd or "\\ai\\jobs-local\\" in cwd:
            return True
    return False


def _arm(sid: str) -> None:
    with _LOCK:
        _PENDING[sid] = {"ts": time.time(), "blocked": 0, "state_read": False, "lessons_read": False}


def post_compaction(session_id="", old_session_id="", kind="", reason="", **_kw):
    try:
        ids = [str(x) for x in (session_id, old_session_id) if x]
        if not ids:
            ids = ["_default"]
        for sid in ids:
            _arm(sid)
        sid0 = str(session_id or old_session_id or "")
        logger.info(
            "post-compression-reread: armed session=%s old=%s kind=%s reason=%s job=%s",
            session_id, old_session_id, kind, reason, _is_job(sid0),
        )
        _log(f"ARMED session={session_id} old={old_session_id} kind={kind} reason={reason} job={_is_job(sid0)}")
    except Exception:
        logger.debug("post-compression-reread: arm failed", exc_info=True)
    return None


def _args_text(args) -> str:
    try:
        if isinstance(args, dict):
            return " ".join(str(v) for v in args.values()).lower()
        return str(args).lower()
    except Exception:
        return ""


def pre_tool_call(tool_name="", args=None, session_id="", task_id="", **_kw):
    try:
        if not _is_job(session_id or task_id):
            return None  # chat sessions: pre_llm_call injects the reminder, tools are never blocked
        sid = str(session_id or task_id or "")
        with _LOCK:
            st = _PENDING.get(sid)
            if not st:
                return None
            if time.time() - st["ts"] > _MAX_AGE:
                _PENDING.pop(sid, None)
                return None
            text = (_args_text(args) + " " + str(tool_name or "")).lower()
            hit = False
            if any(k in text for k in ("progress.md", "brief.md", "result.md")):
                if not st["state_read"]:
                    _log(f"READ-STATE session={sid} tool={tool_name}")
                st["state_read"] = True
                hit = True
            if "lessons" in text or "game-quality-lessons" in text:
                if not st["lessons_read"]:
                    _log(f"READ-LESSONS session={sid} tool={tool_name}")
                st["lessons_read"] = True
                hit = True
            if st["state_read"] and st["lessons_read"]:
                _PENDING.pop(sid, None)
                _log(f"REREAD-COMPLETE session={sid} tool={tool_name}")
                logger.info("post-compression-reread: reread complete session=%s tool=%s", sid, tool_name)
                return None
            if hit:
                return None  # let the read through; still waiting for the other file
            st["blocked"] += 1
            _log(
                f"BLOCK session={sid} tool={tool_name} state_read={st['state_read']} "
                f"lessons_read={st['lessons_read']} n={st['blocked']}"
            )
            logger.info("post-compression-reread: blocking %s until reread session=%s", tool_name, sid)
            return {"action": "block", "message": MSG}
    except Exception:
        logger.debug("post-compression-reread: pre_tool_call failed (allowing)", exc_info=True)
    return None


def pre_llm_call(session_id="", task_id="", **_kw):
    try:
        if _is_job(session_id or task_id):
            return None  # job reminders ride pre_tool_call mid-turn; a new user turn needs no block
        sid = str(session_id or task_id or "")
        with _LOCK:
            st = _PENDING.pop(sid, None) if sid else None
            if st is None:
                st = _PENDING.pop("_default", None)
        if st:
            _log(f"INJECT session={sid}")
            logger.info("post-compression-reread: injected reminder into turn session=%s", sid)
            return {"context": MSG}
    except Exception:
        logger.debug("post-compression-reread: pre_llm_call failed", exc_info=True)
    return None


def on_session_end(session_id="", task_id="", **_kw):
    try:
        sid = str(session_id or task_id or "")
        with _LOCK:
            _PENDING.pop(sid, None)
    except Exception:
        pass
    return None


def register(ctx) -> None:
    ctx.register_hook("post_compaction", post_compaction)
    ctx.register_hook("pre_tool_call", pre_tool_call)
    ctx.register_hook("pre_llm_call", pre_llm_call)
    ctx.register_hook("on_session_end", on_session_end)
