"""Spawn the Hermes gateway from a worker, including a non-elevated one.

On Windows the worker may run inside a job object that forbids breakaway. CreateProcess then fails
with access denied when CREATE_BREAKAWAY_FROM_JOB is set, so the spawn is retried without that flag.
A gateway started that way stays inside the worker's job object and can be ended together with it.

CLI:  python device-router/gateway_spawn.py -- <argv...>
"""
import json
import math
import subprocess
import sys

CREATE_NO_WINDOW = 0x08000000
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_BREAKAWAY_FROM_JOB = 0x01000000
ERROR_ACCESS_DENIED = 5
GATEWAY_BREAKAWAY_ERROR = "windows_breakaway_unavailable"


def windows_gateway_flags(breakaway: bool = True) -> int:
    flags = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
    if breakaway:
        flags |= CREATE_BREAKAWAY_FROM_JOB
    return flags


def spawn_gateway(argv, *, env=None, cwd=None, stdout=None, stderr=None, popen=None, platform=None) -> dict:
    """Start the gateway detached. Returns {pid, mode, breakaway, error, argv}.

    mode "no_breakaway" means the gateway IS running; error then records why it could not break away.
    """
    popen = popen or subprocess.Popen
    platform = platform or sys.platform
    argv = list(argv)
    kw = {"env": env, "cwd": cwd, "stdin": subprocess.DEVNULL, "stdout": stdout, "stderr": stderr}

    def result(proc, mode, error=None):
        return {"pid": proc.pid, "mode": mode, "breakaway": mode == "breakaway", "error": error, "argv": argv}

    if platform != "win32":
        return result(popen(argv, start_new_session=True, **kw), "posix_detached")
    try:
        return result(popen(argv, creationflags=windows_gateway_flags(True), **kw), "breakaway")
    except PermissionError as exc:
        if getattr(exc, "winerror", None) not in (ERROR_ACCESS_DENIED, None):
            raise
    proc = popen(argv, creationflags=windows_gateway_flags(False), **kw)
    return result(proc, "no_breakaway", GATEWAY_BREAKAWAY_ERROR)


def gateway_start_argv(hermes_exe, profile=None, home=None) -> list:
    """The `hermes gateway run` command line. The exact flags are a launcher convenience.

    `home` is accepted for callers but is not a command-line flag: pass HERMES_HOME in `env`.
    """
    argv = [hermes_exe, "gateway", "run"]
    if profile and profile != "default":
        argv[1:1] = ["-p", profile]
    return argv


def ram_gate_room(ram_pct, gate=92.0) -> bool:
    """True only for a real measured percent from 0 up to (not including) the gate."""
    if isinstance(ram_pct, bool) or not isinstance(ram_pct, (int, float)):
        return False
    return 0 <= ram_pct < gate and math.isfinite(ram_pct)


def workers_with_room(readings: dict, gate=92.0) -> list:
    """Sorted worker names whose real measured RAM percent is under the gate. No reserve, no estimate."""
    return sorted(name for name, pct in readings.items() if ram_gate_room(pct, gate))


if __name__ == "__main__":
    args = sys.argv[1:]
    if len(args) < 2 or args[0] != "--":
        print("usage: gateway_spawn.py -- <argv...>", file=sys.stderr)
        sys.exit(2)
    # The gateway must not inherit this process's pipes, or a caller capturing output waits on it.
    print(json.dumps(spawn_gateway(args[1:], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)))
