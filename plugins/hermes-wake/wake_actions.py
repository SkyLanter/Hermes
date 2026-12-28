"""Wake actions: every wake reads six sources, takes a real action and logs it.

Host-agnostic, standard library only. Paths come from the caller's config; the DEF_*
values are used only when a key is absent. A key that is present but empty means the
source is not configured and is skipped. Nothing here raises to the caller.

Sources: proactive playbook, job queue, worker gateways, failed/blocked pieces, open
PRs and the dispatcher log. Actions run through `act(kind, target, view)` when given,
else they are written as durable JSON request files into the action outbox.
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

DEF_PLAYBOOK = "C:/Users/skyla/Documents/HermesVault/01-RULES/PROACTIVE-PLAYBOOK.md"
DEF_WAKE_PLAYBOOK = "C:/Users/skyla/Documents/HermesVault/03-NOTES/HERMES-WAKE-PLAYBOOK.md"
DEF_DEVICE_STATUS = "C:/AI/shared/jobs/device-router-status.json"
DEF_DISPATCHER_LOG = "C:/AI/device-router/dispatcher.log"
DEF_OUTBOX = "C:/AI/shared/jobs/wake-actions"

SIGNALS = ("playbook", "queue", "gateways", "failed_blocked", "open_prs", "dispatcher_log")
WORKERS = ("nuc2", "nuc3")
BAD_STATES = frozenset({"blocked", "failed", "fail", "stuck", "error",
                        "needs-fix", "needs_fix", "needs fix"})

_PT = timezone(timedelta(hours=-8))
_GATEWAY_BAD = re.compile(
    r"\boff(?:line)?\b|\bdown\b|\bfail|\berror|\bdead\b|\bbroken\b|\bmissing\b|\babsent\b", re.I)
_LOG_BAD = re.compile(r"PUSH-REFUSED|KILL-REFUSED|ERROR|FAIL|STALL|malformed|denied|refused", re.I)
_RAM = re.compile(r"(\d+(?:\.\d+)?)\s*%\s*RAM", re.I)
_JOBS = re.compile(r"(\d+)\s*jobs?\b", re.I)
_LOG_TAIL_LINES = 200
_LOG_TAIL_BYTES = 256 * 1024
_LIST_MAX = 8


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #

def _one_line(value, limit=200):
    return " ".join(str("" if value is None else value).split())[:limit]


def _err(exc):
    return _one_line(f"{type(exc).__name__}: {exc}")


def _dict(value):
    return value if isinstance(value, dict) else {}


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return 0


def _path(cfg, key, default=""):
    value = cfg.get(key)
    if value is None:
        return default
    return str(value)


def _load_json(path):
    """Return (data, error). utf-8-sig so BOM files written by Windows tools parse."""
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig", errors="replace")), ""
    except (OSError, ValueError) as exc:
        return None, _err(exc)


# --------------------------------------------------------------------------- #
# the six sources
# --------------------------------------------------------------------------- #

def _playbook(cfg):
    paths = [p for p in (_path(cfg, "proactive_playbook", DEF_PLAYBOOK),
                         _path(cfg, "wake_playbook", DEF_WAKE_PLAYBOOK)) if p]
    out = {"present": False, "path": paths[0] if paths else "", "bytes": 0,
           "headings": [], "configured": bool(paths), "error": ""}
    for path in paths:
        try:
            raw = Path(path).read_bytes()
        except OSError as exc:
            out["error"] = _err(exc)
            continue
        text = raw.decode("utf-8-sig", "replace")
        out.update(present=True, path=path, bytes=len(raw), error="",
                   headings=[ln.lstrip("#").strip() for ln in text.splitlines()
                             if ln.startswith("#")][:40])
        break
    return out


def _status(cfg):
    path = _path(cfg, "device_status", DEF_DEVICE_STATUS)
    if not path:
        return {}, ""
    data, error = _load_json(path)
    if not error and not isinstance(data, dict):
        error = "device status is not a JSON object"
    return _dict(data), error


def _queue(status, error):
    jobs = []
    raw = status.get("queued_jobs")
    for job in raw if isinstance(raw, list) else []:
        if not isinstance(job, dict):
            job = {"id": job}
        jobs.append({"id": _one_line(job.get("id"), 80),
                     "hold_reason": _one_line(job.get("hold_reason")),
                     "waiting_min": job.get("waiting_min")})
    queued = status.get("queued")
    long_raw = status.get("waiting_long")
    return {
        "queued": len(queued) if isinstance(queued, list) else (_int(queued) or len(jobs)),
        "waiting_long": len(long_raw) if isinstance(long_raw, list) else _int(long_raw),
        "queued_jobs": jobs,
        "devices": _dict(status.get("devices")),
        "error": error,
    }


def _gateway(raw, error):
    if isinstance(raw, dict):
        raw = json.dumps(raw, sort_keys=True) if raw else None
    text = "absent" if raw is None or raw == "" else _one_line(raw)
    ram, jobs = _RAM.search(text), _JOBS.search(text)
    return {"ok": raw is not None and raw != "" and raw is not False and not _GATEWAY_BAD.search(text),
            "raw": text, "ram_pct": float(ram.group(1)) if ram else None,
            "jobs": int(jobs.group(1)) if jobs else None, "error": error}


def _gateways(status, snapshot, error):
    primary = _dict(status.get("devices"))
    fallback = _dict(_dict(snapshot.get("devices")).get("devices"))
    return {name: _gateway(primary[name] if name in primary else fallback.get(name), error)
            for name in WORKERS}


def _failed_blocked(cfg, snapshot):
    states, errors = {}, []
    for key, value in _dict(snapshot.get("resultwatch")).items():
        key = str(key)
        if key.startswith("jobdir:") and key.endswith(":state"):
            states[key[len("jobdir:"):-len(":state")]] = str(value or "").strip().lower()
    results_dir = _path(cfg, "results_dir")
    if results_dir:
        try:
            with os.scandir(results_dir) as entries:
                folders = sorted((e.name, e.path) for e in entries if e.is_dir())
        except OSError as exc:
            folders = []
            errors.append(_err(exc))
        for name, folder in folders:
            status_file = os.path.join(folder, "status.json")
            if not os.path.exists(status_file):
                continue
            data, error = _load_json(status_file)
            if not isinstance(data, dict):
                errors.append(f"{name}: {error or 'status.json is not an object'}")
                continue
            state = str(data.get("state") or data.get("status") or "").strip().lower()
            if state:  # the file on disk is fresher than the snapshot copy
                states[_one_line(data.get("id") or name, 80)] = state
    pieces = [{"id": pid, "state": state} for pid, state in sorted(states.items())
              if state in BAD_STATES]
    return pieces, _one_line("; ".join(errors[:3]), 300)


def _open_prs(snapshot):
    raw = snapshot.get("prs")
    items = raw.get("items") if isinstance(raw, dict) else raw
    items = [_one_line(x.get("number") if isinstance(x, dict) else x, 40)
             for x in (items if isinstance(items, list) else [])]
    count = _int(raw.get("count")) if isinstance(raw, dict) else 0
    return {"count": count or len(items), "items": items}


def _dispatcher_log(cfg):
    path = _path(cfg, "dispatcher_log", DEF_DISPATCHER_LOG)
    out = {"path": path, "present": False, "error_count": 0, "errors": [],
           "last_error": "", "error": ""}
    if not path:
        return out
    try:
        with open(path, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            start = max(0, handle.tell() - _LOG_TAIL_BYTES)
            handle.seek(start)
            lines = handle.read().decode("utf-8", "replace").splitlines()
    except OSError as exc:
        out["error"] = _err(exc)
        return out
    if start and lines:
        lines = lines[1:]  # first line is partial
    errors = [_one_line(ln, 300) for ln in lines[-_LOG_TAIL_LINES:] if _LOG_BAD.search(ln)]
    out.update(present=True, error_count=len(errors), errors=errors[-20:],
               last_error=errors[-1] if errors else "")
    return out


def collect_view(cfg, snapshot, now):
    """Read all six sources. A failed read is reported inside its section."""
    cfg, snapshot = _dict(cfg), _dict(snapshot)
    view = {"at": now, "checked": list(SIGNALS)}

    def section(name, read, fallback):
        try:
            view[name] = read()
        except Exception as exc:  # never raise out of a wake
            view[name] = dict(fallback, error=_err(exc))

    status, status_error = {}, ""
    try:
        status, status_error = _status(cfg)
    except Exception as exc:
        status_error = _err(exc)
    section("playbook", lambda: _playbook(cfg),
            {"present": False, "path": "", "bytes": 0, "headings": [], "configured": False})
    section("queue", lambda: _queue(status, status_error),
            {"queued": 0, "waiting_long": 0, "queued_jobs": [], "devices": {}})
    section("gateways", lambda: _gateways(status, snapshot, status_error), {})

    def pieces():
        found, error = _failed_blocked(cfg, snapshot)
        view["failed_blocked_error"] = error
        return found

    try:
        view["failed_blocked"] = pieces()
    except Exception as exc:
        view["failed_blocked"], view["failed_blocked_error"] = [], _err(exc)
    section("open_prs", lambda: _open_prs(snapshot), {"count": 0, "items": []})
    section("dispatcher_log", lambda: _dispatcher_log(cfg),
            {"present": False, "error_count": 0, "errors": [], "last_error": ""})
    return view


# --------------------------------------------------------------------------- #
# planning
# --------------------------------------------------------------------------- #

def _open_todo_ids(note):
    return [str(t.id) for t in (getattr(note, "todos", None) or [])
            if str(getattr(t, "status", "open")).lower() == "open"]


def plan_actions(view, note):
    """Return {"issues": [...], "actions": [...]} for a collected view."""
    issues = []

    def issue(key, kind, target, detail):
        issues.append({"key": key, "kind": kind, "target": target, "detail": _one_line(detail, 300)})

    gateways = _dict(view.get("gateways"))
    for name, gate in sorted(gateways.items()):
        if not gate.get("ok"):
            extra = f" ({gate['error']})" if gate.get("error") else ""
            issue(f"gateway:{name}", "fix_gateway", name,
                  f"gateway {name}: {gate.get('raw', 'absent')}{extra}")
    for piece in view.get("failed_blocked") or []:
        issue(f"piece:{piece['id']}", "relaunch_piece", piece["id"], f"state {piece['state']}")

    queue = _dict(view.get("queue"))
    # A down or unreadable worker must not hold the queue while another one sits idle.
    loads = [_dict(gateways.get(name)).get("jobs") for name in WORKERS
             if _dict(gateways.get(name)).get("ok")]
    idle = 0 in loads and not any((jobs or 0) > 0 for jobs in loads)
    waiting_long = _int(queue.get("waiting_long"))
    if (_int(queue.get("queued")) > 0 and idle) or waiting_long > 0:
        jobs = queue.get("queued_jobs") or []
        first = (jobs[0] if jobs else {})
        target = first.get("id") or "queue"
        issue(f"queue:{target}", "dispatch_piece", target,
              f"queued {queue.get('queued')}, waiting long {waiting_long}"
              + (f", hold: {first['hold_reason']}" if first.get("hold_reason") else ""))

    log = _dict(view.get("dispatcher_log"))
    if log.get("error_count"):
        issue("dispatcher:errors", "investigate_dispatcher", "dispatcher.log",
              f"{log['error_count']} error lines, last: {log.get('last_error', '')}")

    playbook = _dict(view.get("playbook"))
    if playbook.get("configured") and not playbook.get("present"):
        issue("playbook:missing", "restore_playbook", playbook.get("path") or "playbook",
              f"playbook missing: {playbook.get('error', '')}")

    actions = [{"issue_key": i["key"], "kind": i["kind"], "target": i["target"],
                "detail": i["detail"]} for i in issues]
    if not issues:
        todos = _open_todo_ids(note)
        if todos:
            actions.append({"issue_key": f"todo:{todos[0]}", "kind": "start_next_todo",
                            "target": todos[0], "detail": "next open todo"})
    return {"issues": issues, "actions": actions}


# --------------------------------------------------------------------------- #
# execution
# --------------------------------------------------------------------------- #

def _write_request(cfg, action, now):
    """Default executor: atomically write a durable action request. Returns (ok, detail)."""
    outbox = _path(cfg, "wake_action_outbox", DEF_OUTBOX) or DEF_OUTBOX
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", str(action["target"])).strip("._")[-80:] or "target"
    final = Path(outbox) / f"{int(now)}-{action['kind']}-{safe}.json"
    tmp = final.with_name(f".{final.name}.tmp-{os.getpid()}")
    payload = {"kind": action["kind"], "target": action["target"],
               "issue_key": action["issue_key"], "detail": action["detail"],
               "at_pt": datetime.fromtimestamp(now, _PT).strftime("%Y-%m-%d %H:%M:%S PT")}
    try:
        final.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")
        os.replace(tmp, final)
    except (OSError, ValueError) as exc:
        try:
            tmp.unlink()
        except OSError:
            pass
        return False, f"request not written: {_err(exc)}"
    return True, "request written"


def _execute(cfg, action, view, now, act):
    try:
        if callable(act):
            ok = bool(act(action["kind"], action["target"], view))
            return ok, "executor ok" if ok else "executor reported failure"
        return _write_request(cfg, action, now)
    except Exception as exc:
        return False, _err(exc)


# --------------------------------------------------------------------------- #
# reporting
# --------------------------------------------------------------------------- #

def _listing(items, suffix):
    shown = [f"{i['kind']} {_one_line(i['target'], 80)}{suffix}" for i in items[:_LIST_MAX]]
    if len(items) > _LIST_MAX:
        shown.append(f"+{len(items) - _LIST_MAX} more")
    return ", ".join(shown)


def _log_line(actions, waiting):
    done = [a for a in actions if a["ok"]]
    failed = [a for a in actions if not a["ok"]]
    line = f"checked {', '.join(SIGNALS)}; acted: {_listing(done, ' (ok)') or 'none'}"
    if failed:
        line += f"; broke: {_listing(failed, ' (failed)')}"
    if waiting:
        line += f"; already requested: {_listing(waiting, '')}"
    return line


_DONE_TEXT = {
    "fix_gateway": ("a fix for a worker gateway", "fixes for {n} worker gateways"),
    "relaunch_piece": ("a relaunch of a stuck piece of work", "relaunches of {n} stuck pieces of work"),
    "dispatch_piece": ("a dispatch for the stalled queue", "{n} dispatches for the stalled queue"),
    "investigate_dispatcher": ("a check of dispatcher errors", "{n} checks of dispatcher errors"),
    "restore_playbook": ("a restore of the missing playbook", "{n} playbook restores"),
}
_BROKEN_TEXT = {
    "fix_gateway": "a worker gateway",
    "relaunch_piece": "a stuck piece of work",
    "dispatch_piece": "the job queue",
    "investigate_dispatcher": "the dispatcher",
    "restore_playbook": "the playbook",
    "start_next_todo": "the next to-do",
}


def _boss_line(actions):
    """Plain words only: no ids, paths or costs. Empty when nothing was done or broke."""
    done, broken = {}, []
    for action in actions:
        if action["ok"]:
            if action["kind"] != "start_next_todo":  # routine work, neither a fix nor a break
                done[action["kind"]] = done.get(action["kind"], 0) + 1
        elif action["kind"] not in broken:
            broken.append(action["kind"])
    parts = []
    if done:
        texts = [_DONE_TEXT[k][0] if n == 1 else _DONE_TEXT[k][1].format(n=n)
                 for k, n in done.items()]
        parts.append("I requested " + ", ".join(texts) + ".")
    if broken:
        parts.append("Something is broken and my action failed for "
                     + ", ".join(_BROKEN_TEXT[k] for k in broken) + ".")
    return " ".join(parts)


def scan_and_act(cfg, snapshot, note, now, act=None, state=None):
    """Read the sources, act on new problems, and describe what happened.

    `state` maps issue_key -> True for issues already handled. A handled issue is not
    repeated while it persists; it is forgotten once it clears, so a relapse acts again.
    """
    handled = {k: True for k, v in _dict(state).items() if v}
    try:
        cfg = _dict(cfg)
        view = collect_view(cfg, snapshot, now)
        plan = plan_actions(view, note)
        current = {a["issue_key"] for a in plan["actions"]}
        # A still-open todo stays handled while other issues are being dealt with.
        current |= {f"todo:{tid}" for tid in _open_todo_ids(note)}
        handled = {k: v for k, v in handled.items() if k in current}
        actions, waiting = [], []
        for planned in plan["actions"]:
            if planned["issue_key"] in handled:
                waiting.append(planned)
                continue
            ok, detail = _execute(cfg, planned, view, now, act)
            if ok:
                handled[planned["issue_key"]] = True
            actions.append({"issue_key": planned["issue_key"], "kind": planned["kind"],
                            "target": planned["target"], "ok": ok, "detail": detail})
        return {
            "checked": view["checked"],
            "issues": plan["issues"],
            "actions": actions,
            "acted": any(a["ok"] for a in actions),
            "broke": (any(not a["ok"] for a in actions)
                      or any(i["key"] not in handled for i in plan["issues"])),
            "log_line": _log_line(actions, waiting),
            "boss_line": _boss_line(actions),
            "state": handled,
        }
    except Exception as exc:
        return failure_result(exc, handled)


def failure_result(exc, state=None):
    """Result used when the wake action pass itself fails: broken, never raised."""
    return {
        "checked": [],
        "issues": [{"key": "wake_actions:error", "kind": "wake_error", "target": "wake",
                    "detail": _err(exc)}],
        "actions": [], "acted": False, "broke": True,
        "log_line": f"checked nothing; acted: none; broke: {_err(exc)}",
        "boss_line": "Something is broken: my wake check could not run.",
        "state": _dict(state),
    }


__all__ = ["SIGNALS", "WORKERS", "collect_view", "plan_actions", "scan_and_act", "failure_result"]
