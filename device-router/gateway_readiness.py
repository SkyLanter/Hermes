r"""Worker gateway and intake readiness checks (portable, stdlib only).

A worker host (NUC 2 / NUC 3) accepts dispatched work only when two things are healthy:
  1. the Hermes gateway (gateway_state.json fresh, pid alive, state "running", optional HTTP probe), and
  2. the device-router worker intake (worker.pid alive and heartbeat.json fresh, inbox present).

This module reads those on-disk signals, reports reasons in plain words, and builds the
non-elevated recovery plan. It never spawns anything elevated: every launch command it
returns is a plain current-user command (no RunAs / runas verb).

CLI:
    python device-router/gateway_readiness.py --router-dir C:\AI\device-router \
        --hermes-home C:\hermes\home --json [--plan] [--max-age 90]
Exit code 0 when both are healthy, 2 when something is unhealthy (details in JSON).
"""
import argparse
import ctypes
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_MAX_AGE_S = 90.0


def _default_alive(pid: int) -> bool:
    try:
        pid = int(pid)
    except Exception:
        return False
    if pid <= 0:
        return False
    if os.name == "nt":
        h = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
        if not h:
            return False
        code = ctypes.c_ulong()
        ok = ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
        ctypes.windll.kernel32.CloseHandle(h)
        return bool(ok) and code.value == 259
    try:
        os.kill(pid, 0)
        return True
    except (OSError, ProcessLookupError):
        return False


def _read_json(path: Path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except Exception:
        return None


def _parse_ts(value):
    """ISO-8601 string (with Z or offset), epoch int/float, or None."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    s = str(value).strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except Exception:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def _pid_from_pidfile(path: Path):
    """pid file may be JSON {"pid": N} (worker.py / gateway.pid) or a plain integer."""
    data = _read_json(path)
    if isinstance(data, dict) and "pid" in data:
        try:
            return int(data["pid"])
        except Exception:
            return None
    if isinstance(data, int):
        return data
    try:
        text = Path(path).read_text(encoding="utf-8-sig").strip()
        if text.startswith("{"):
            d = json.loads(text)
            return int(d["pid"]) if isinstance(d, dict) and "pid" in d else None
        return int(text)
    except Exception:
        return None


def gateway_health(hermes_home, now=None, max_age_s=DEFAULT_MAX_AGE_S, alive_fn=None, http_ok=None):
    """Inspect the Hermes gateway signals under hermes_home.

    http_ok: optional bool already probed by the caller (None = not probed).
    Returns {"ok", "reasons", "pid", "stale_lock", "state_age_s"}.
    """
    home = Path(hermes_home)
    alive = alive_fn or _default_alive
    now = time.time() if now is None else float(now)
    reasons = []
    state = _read_json(home / "gateway_state.json") or {}
    pid_file_pid = _pid_from_pidfile(home / "gateway.pid") if (home / "gateway.pid").exists() else None
    state_pid = None
    try:
        if state.get("pid") is not None:
            state_pid = int(state["pid"])
    except Exception:
        state_pid = None
    pid = state_pid or pid_file_pid

    age_s = None
    updated = _parse_ts(state.get("updated_at") if isinstance(state, dict) else None)
    if updated is not None:
        age_s = round(now - updated, 1)
    if pid is None:
        reasons.append("gateway_no_pid")
    elif not alive(pid):
        reasons.append("gateway_pid_dead:%s" % pid)
    if not state:
        reasons.append("gateway_state_missing")
    else:
        gstate = str(state.get("gateway_state") or "").lower()
        if gstate != "running":
            reasons.append("gateway_state_not_running:%s" % (gstate or "unknown"))
        if updated is None:
            reasons.append("gateway_state_no_timestamp")
        elif age_s is not None and age_s > max_age_s:
            reasons.append("gateway_state_stale:%ss" % age_s)
    if http_ok is False:
        reasons.append("gateway_http_unreachable")

    stale_lock = None
    lock_path = home / "gateway.lock"
    if lock_path.exists():
        lock_pid = None
        lock_data = _read_json(lock_path)
        if isinstance(lock_data, dict) and lock_data.get("pid") is not None:
            try:
                lock_pid = int(lock_data["pid"])
            except Exception:
                lock_pid = None
        else:
            try:
                lock_pid = int(lock_path.read_text(encoding="utf-8").strip())
            except Exception:
                lock_pid = None
        if lock_pid is None or not alive(lock_pid):
            stale_lock = str(lock_path)
    return {
        "ok": not reasons,
        "reasons": reasons,
        "pid": pid,
        "pid_alive": bool(pid and alive(pid)),
        "stale_lock": stale_lock,
        "state_age_s": age_s,
    }


def worker_intake_health(router_dir, now=None, max_age_s=DEFAULT_MAX_AGE_S, alive_fn=None):
    """Inspect the device-router worker intake signals under router_dir.

    Returns {"ok", "reasons", "pid", "pid_alive", "heartbeat_age_s", "stale_pidfile"}.
    """
    rdir = Path(router_dir)
    alive = alive_fn or _default_alive
    now = time.time() if now is None else float(now)
    reasons = []
    pid = None
    pid_path = rdir / "worker.pid"
    if not pid_path.exists():
        reasons.append("worker_no_pid")
    else:
        pid = _pid_from_pidfile(pid_path)
        if pid is None:
            reasons.append("worker_pid_unreadable")
        elif not alive(pid):
            reasons.append("worker_pid_dead:%s" % pid)
    stale_pidfile = bool(pid_path.exists() and (pid is None or not alive(pid)))
    hb_age = None
    hb_path = rdir / "heartbeat.json"
    if not hb_path.exists():
        reasons.append("worker_heartbeat_missing")
    else:
        hb_age = round(now - hb_path.stat().st_mtime, 1)
        if hb_age > max_age_s:
            reasons.append("worker_heartbeat_stale:%ss" % hb_age)
    inbox = rdir / "inbox"
    if not inbox.is_dir():
        reasons.append("worker_inbox_missing")
    return {
        "ok": not reasons,
        "reasons": reasons,
        "pid": pid,
        "pid_alive": bool(pid and alive(pid)),
        "heartbeat_age_s": hb_age,
        "stale_pidfile": stale_pidfile,
    }


def non_elevated_launch_commands(router_dir, hermes_home, python_exe=None):
    """Plain current-user commands to (re)start gateway and worker. Never elevated."""
    rdir = str(router_dir)
    home = str(hermes_home)
    py = python_exe or "pythonw.exe"
    return {
        "gateway": ["python", "-m", "hermes_cli.main", "gateway", "run"],
        "worker": [py, os.path.join(rdir, "worker.py")],
        "worker_cwd": rdir,
        "gateway_cwd": home,
    }


def recovery_plan(gateway, worker, router_dir, hermes_home, python_exe=None):
    """Ordered, safe, non-elevated recovery actions for unhealthy statuses."""
    actions = []
    if gateway.get("stale_lock"):
        actions.append({"action": "remove_stale_file", "path": gateway["stale_lock"],
                        "why": "gateway lock owner is not alive"})
    if not gateway.get("ok"):
        actions.append({"action": "start_gateway_non_elevated",
                        "command": non_elevated_launch_commands(router_dir, hermes_home, python_exe)["gateway"],
                        "cwd": str(hermes_home),
                        "why": "gateway not ready: " + ", ".join(gateway.get("reasons") or ["unknown"])})
    if worker.get("stale_pidfile"):
        actions.append({"action": "remove_stale_file", "path": str(Path(router_dir) / "worker.pid"),
                        "why": "worker.pid owner is not alive"})
    if not worker.get("ok"):
        cmd = non_elevated_launch_commands(router_dir, hermes_home, python_exe)["worker"]
        actions.append({"action": "start_worker_non_elevated", "command": cmd, "cwd": str(router_dir),
                        "why": "worker intake not ready: " + ", ".join(worker.get("reasons") or ["unknown"])})
    return actions


def check_all(router_dir, hermes_home, now=None, max_age_s=DEFAULT_MAX_AGE_S, alive_fn=None,
              http_ok=None, python_exe=None, include_plan=False):
    gw = gateway_health(hermes_home, now=now, max_age_s=max_age_s, alive_fn=alive_fn, http_ok=http_ok)
    wk = worker_intake_health(router_dir, now=now, max_age_s=max_age_s, alive_fn=alive_fn)
    out = {"ok": gw["ok"] and wk["ok"], "gateway": gw, "worker": wk}
    if include_plan:
        out["recovery_plan"] = recovery_plan(gw, wk, router_dir, hermes_home, python_exe)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description="Worker gateway + intake readiness check")
    ap.add_argument("--router-dir", default=r"C:\AI\device-router")
    ap.add_argument("--hermes-home", default=r"C:\hermes\home")
    ap.add_argument("--max-age", type=float, default=DEFAULT_MAX_AGE_S)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--plan", action="store_true")
    args = ap.parse_args(argv)
    result = check_all(args.router_dir, args.hermes_home, max_age_s=args.max_age, include_plan=args.plan)
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print(("READY" if result["ok"] else "UNHEALTHY") + " gateway=" +
              ("ok" if result["gateway"]["ok"] else ",".join(result["gateway"]["reasons"])) +
              " worker=" + ("ok" if result["worker"]["ok"] else ",".join(result["worker"]["reasons"])))
    return 0 if result["ok"] else 2


if __name__ == "__main__":
    sys.exit(main())
