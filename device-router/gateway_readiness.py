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
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_MAX_AGE_S = 90.0
DEFAULT_GATEWAY_PORT = 9120
DEFAULT_GATEWAY_STATUS_URL = "http://127.0.0.1:%d/api/status" % DEFAULT_GATEWAY_PORT


_WIN_KERNEL32 = None


def _win_kernel32():
    """Load kernel32 with 64-bit-safe handle types (set once).

    OpenProcess, GetExitCodeProcess and CloseHandle must use HANDLE restype and
    explicit argtypes; ctypes defaults to c_int, which truncates a 64-bit HANDLE
    and gives a wrong alive/dead answer.
    """
    global _WIN_KERNEL32
    if _WIN_KERNEL32 is not None:
        return _WIN_KERNEL32
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.GetExitCodeProcess.restype = wintypes.BOOL
    k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    k32.CloseHandle.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    _WIN_KERNEL32 = (k32, wintypes)
    return _WIN_KERNEL32


def _default_alive(pid: int) -> bool:
    try:
        pid = int(pid)
    except Exception:
        return False
    if pid <= 0:
        return False
    if os.name == "nt":
        k32, wintypes = _win_kernel32()
        h = k32.OpenProcess(0x1000, False, pid)
        if not h:
            # ERROR_ACCESS_DENIED (5): the process exists but we cannot open it.
            # Treat as alive/unknown so a live gateway is never reported dead.
            return ctypes.get_last_error() == 5
        try:
            code = wintypes.DWORD()
            ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
            return bool(ok) and code.value == 259
        finally:
            k32.CloseHandle(h)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except OSError:
        # PermissionError (EPERM) and other errors mean the pid exists but is
        # not ours to signal; only ProcessLookupError proves it is gone.
        return True


def _read_json(path: Path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except Exception:
        return None


def _parse_ts(value):
    """ISO-8601 string (with Z or offset), epoch int/float, or None.

    The gateway writes updated_at in UTC (aware, e.g. +00:00). A naive ISO
    timestamp is treated as UTC to match that producer timezone.
    """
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


def _read_lock_pid(lock_path: Path):
    """Read the owner pid from gateway.lock: JSON {"pid": N} or a plain integer.

    Returns None when the file exists but no positive pid can be parsed.
    """
    lock_data = _read_json(lock_path)
    if isinstance(lock_data, dict) and lock_data.get("pid") is not None:
        try:
            pid = int(lock_data["pid"])
            return pid if pid > 0 else None
        except Exception:
            return None
    try:
        pid = int(Path(lock_path).read_text(encoding="utf-8-sig").strip())
        return pid if pid > 0 else None
    except Exception:
        return None


def probe_gateway_http(url=None, timeout=2.0):
    """GET the gateway /api/status endpoint (stdlib only). True only on HTTP 200."""
    url = url or DEFAULT_GATEWAY_STATUS_URL
    try:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            code = getattr(resp, "status", None)
            if code is None:
                code = resp.getcode()
            return int(code) == 200
    except Exception:
        return False


def gateway_health(hermes_home, now=None, max_age_s=DEFAULT_MAX_AGE_S, alive_fn=None, http_ok=None,
                   lock_retry_attempts=3, lock_retry_delay=0.05):
    """Inspect the Hermes gateway signals under hermes_home.

    http_ok: optional bool already probed by the caller (None = not probed).
    An existing gateway.lock whose owner pid cannot be parsed (for example a partial
    write by a just-started gateway) is retried briefly, then treated as unknown /
    possibly live (reason gateway_lock_pid_unreadable) and never reported as stale.
    Returns {"ok", "reasons", "pid", "stale_lock", "state_age_s"}.
    """
    home = Path(hermes_home)
    alive = alive_fn or _default_alive
    now = time.time() if now is None else float(now)
    reasons = []
    state = _read_json(home / "gateway_state.json")
    if not isinstance(state, dict):
        state = {}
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
        lock_pid = _read_lock_pid(lock_path)
        attempts = max(1, int(lock_retry_attempts))
        for _ in range(attempts - 1):
            if lock_pid is not None or not lock_path.exists():
                break
            if lock_retry_delay and lock_retry_delay > 0:
                time.sleep(lock_retry_delay)
            lock_pid = _read_lock_pid(lock_path)
        if lock_pid is None:
            if lock_path.exists():
                # Owner pid unreadable (empty or partial write by a live gateway):
                # unknown / possibly live, never schedule the lock for removal.
                reasons.append("gateway_lock_pid_unreadable")
        elif not alive(lock_pid):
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


def gateway_launcher_command(hermes_home):
    """Match scripts/admin/worker-runtime/Start-WorkerRuntime.ps1 Get-GatewayLaunch.

    Order: wscript.exe on the Hermes_Gateway.vbs in LOCALAPPDATA, then the one in
    hermes_home, then hermes.exe gateway run. Returns (command_list, launcher_kind).
    """
    home = Path(hermes_home)
    candidates = []
    local_appdata = os.environ.get("LOCALAPPDATA")
    if local_appdata:
        candidates.append(Path(local_appdata) / "hermes" / "gateway-service" / "Hermes_Gateway.vbs")
    candidates.append(home / "gateway-service" / "Hermes_Gateway.vbs")
    for vbs in candidates:
        if vbs.is_file():
            return ["wscript.exe", "//B", "//Nologo", str(vbs)], "wscript_vbs"
    hermes_exe = Path(r"C:\hermes\payload\bin\hermes.exe")
    if hermes_exe.is_file():
        return [str(hermes_exe), "gateway", "run"], "hermes_exe"
    # No launcher found on this host; still name the real fallback executable.
    return ["hermes.exe", "gateway", "run"], "hermes_exe_fallback"


def non_elevated_launch_commands(router_dir, hermes_home, python_exe=None):
    """Plain current-user commands to (re)start gateway and worker. Never elevated."""
    rdir = str(router_dir)
    home = str(hermes_home)
    py = python_exe or "pythonw.exe"
    gw_cmd, gw_kind = gateway_launcher_command(hermes_home)
    return {
        "gateway": gw_cmd,
        "gateway_launcher": gw_kind,
        "worker": [py, os.path.join(rdir, "worker.py")],
        "worker_cwd": rdir,
        "gateway_cwd": home,
    }


def recovery_plan(gateway, worker, router_dir, hermes_home, python_exe=None):
    """Ordered, safe, non-elevated recovery actions for unhealthy statuses.

    Advisory only: the live repair path is Start-WorkerRuntime.ps1 (-Mode Repair/Start),
    which stops a live-but-unhealthy pid before starting it and uses the real gateway
    launcher. This plan mirrors that order and those commands.
    """
    actions = []
    cmds = non_elevated_launch_commands(router_dir, hermes_home, python_exe)
    if gateway.get("stale_lock"):
        actions.append({"action": "remove_stale_file", "path": gateway["stale_lock"],
                        "why": "gateway lock owner is not alive"})
    if not gateway.get("ok"):
        if gateway.get("pid_alive") and gateway.get("pid"):
            actions.append({"action": "stop_unhealthy_gateway", "pid": gateway["pid"],
                            "why": "gateway pid is alive but unhealthy; stop it before restarting"})
        actions.append({"action": "start_gateway_non_elevated",
                        "command": cmds["gateway"],
                        "launcher": cmds["gateway_launcher"],
                        "cwd": str(hermes_home),
                        "advisory": True,
                        "why": "gateway not ready: " + ", ".join(gateway.get("reasons") or ["unknown"])})
    if worker.get("stale_pidfile"):
        actions.append({"action": "remove_stale_file", "path": str(Path(router_dir) / "worker.pid"),
                        "why": "worker.pid owner is not alive"})
    if not worker.get("ok"):
        if worker.get("pid_alive") and worker.get("pid"):
            actions.append({"action": "stop_unhealthy_worker", "pid": worker["pid"],
                            "why": "worker pid is alive but unhealthy (for example stale heartbeat); stop it before restarting"})
        actions.append({"action": "start_worker_non_elevated", "command": cmds["worker"], "cwd": str(router_dir),
                        "advisory": True,
                        "why": "worker intake not ready: " + ", ".join(worker.get("reasons") or ["unknown"])})
    return actions


def check_all(router_dir, hermes_home, now=None, max_age_s=DEFAULT_MAX_AGE_S, alive_fn=None,
              http_ok=None, python_exe=None, include_plan=False,
              lock_retry_attempts=3, lock_retry_delay=0.05):
    gw = gateway_health(hermes_home, now=now, max_age_s=max_age_s, alive_fn=alive_fn, http_ok=http_ok,
                        lock_retry_attempts=lock_retry_attempts, lock_retry_delay=lock_retry_delay)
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
    ap.add_argument("--gateway-status-url", default=DEFAULT_GATEWAY_STATUS_URL,
                    help="gateway HTTP readiness endpoint (GET /api/status, must return 200)")
    ap.add_argument("--http-timeout", type=float, default=2.0)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--plan", action="store_true")
    args = ap.parse_args(argv)
    http_ok = probe_gateway_http(args.gateway_status_url, timeout=args.http_timeout)
    result = check_all(args.router_dir, args.hermes_home, max_age_s=args.max_age,
                       http_ok=http_ok, include_plan=args.plan)
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print(("READY" if result["ok"] else "UNHEALTHY") + " gateway=" +
              ("ok" if result["gateway"]["ok"] else ",".join(result["gateway"]["reasons"])) +
              " worker=" + ("ok" if result["worker"]["ok"] else ",".join(result["worker"]["reasons"])))
    return 0 if result["ok"] else 2


if __name__ == "__main__":
    sys.exit(main())
