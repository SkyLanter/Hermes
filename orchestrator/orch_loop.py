#!/usr/bin/env python3
"""Self-looping orchestrator tick: replaces the once-a-minute HermesOrchTick task.

Why this exists: the Windows scheduler minimum is one minute, so a handoff could sit in
orchestrator/inbox for up to 60 seconds before it was planned. This process stays alive and:

- watches orchestrator/inbox (a cheap directory watch every 0.4 s, debounced 0.25 s) and
  runs a tick within about a second of a new handoff file landing, including a handoff
  that lands while a tick is running;
- still ticks every --idle-interval seconds (default 8, clamped to 5..10) when nothing
  arrives, so queued work, finished jobs and reports advance even while idle;
- runs each tick as a separate `orchestrator.py` subprocess, so one bad tick can never
  kill the loop, and the existing orchestrator OS lock keeps only one tick active;
- writes orchestrator/orch-loop-heartbeat.json every second (also while a long tick runs);
- holds orchestrator/orch-loop.lock for its lifetime, so a second loop exits at once.

Safe fallback: `orch_loop.py --watchdog` (registered as HermesOrchLoopFallback, every
minute). It exits in milliseconds when the heartbeat is fresh and the pid is alive.
When the loop is dead or its heartbeat is older than 30 s it runs one tick itself and
spawns a fresh loop. If the watchdog task also fails, the old HermesOrchTick task stays
registered (disabled) and can be re-enabled with one command. A hung loop (pid alive,
lock held, stale heartbeat) is never killed: the watchdog runs its fallback tick and the
fresh loop exits on the lock, repeating each minute until Boss clears the hung process.

Language: Python, on purpose. The tick is orchestrator.py itself, a Python program whose
process_inbox/advance functions must run in-process; a Rust wrapper would only shell out
to Python every tick and add a build step to NUC 1 without changing any behavior.
"""
import argparse
import ctypes
import json
import os
import subprocess
import sys
import time
from pathlib import Path

DEFAULT_IDLE_S = 8.0
MIN_IDLE_S = 5.0
MAX_IDLE_S = 10.0
WATCH_POLL_S = 0.4
DEBOUNCE_S = 0.25
TICK_TIMEOUT_S = 900
HEARTBEAT_MAX_AGE_S = 30.0
HEARTBEAT_WRITE_S = 0.8


def atomic_write(path: Path, text: str):
    tmp = Path(str(path) + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def read_json(path: Path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except Exception:
        return default


def pid_alive(pid) -> bool:
    """True when the process id exists and is still running. Never signals the process."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if os.name == "nt":
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        k32 = ctypes.windll.kernel32
        # Explicit types: a 64-bit HANDLE must not be truncated to a default c_int.
        k32.OpenProcess.restype = ctypes.c_void_p
        k32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        k32.GetExitCodeProcess.restype = ctypes.c_int
        k32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
        k32.CloseHandle.restype = ctypes.c_int
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not h:
            return False
        try:
            code = ctypes.c_ulong()
            if not k32.GetExitCodeProcess(h, ctypes.byref(code)):
                return False
            return code.value == STILL_ACTIVE
        finally:
            k32.CloseHandle(h)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def inbox_signature(inbox: Path):
    """Cheap watch key for orchestrator/inbox: (name, mtime_ns, size) of every *.json file."""
    out = []
    try:
        with os.scandir(inbox) as it:
            for e in it:
                if not e.name.endswith(".json"):
                    continue
                try:
                    st = e.stat()
                except OSError:
                    continue
                out.append((e.name, st.st_mtime_ns, st.st_size))
    except OSError:
        return ()
    out.sort()
    return tuple(out)


def inbox_changes(prev, cur):
    """True when cur has an entry that is new or modified compared with prev (name, mtime, size).
    A pure removal does not count: after a tick consumes a handoff, its file is moved out of the
    inbox and that must not trigger a second, empty wake tick."""
    old = set(prev or ())
    return any(e not in old for e in (cur or ()))


def loop_status(hb_path: Path, now=None, max_age_s: float = HEARTBEAT_MAX_AGE_S):
    """(alive, info, age_s). Alive means the heartbeat is fresh AND its pid is still running."""
    info = read_json(hb_path, None)
    now = time.time() if now is None else float(now)
    if not isinstance(info, dict):
        return False, {}, None
    try:
        age = now - float(info.get("updated", 0))
    except (TypeError, ValueError):
        return False, info, None
    alive = age <= max_age_s and pid_alive(info.get("pid"))
    return alive, info, age


class Heartbeat:
    """orch-loop-heartbeat.json writer, throttled so a busy loop does not hammer the disk."""

    def __init__(self, path: Path, pid: int, idle_interval_s: float, data: dict = None):
        self.path = Path(path)
        self.data = {"pid": pid, "started": time.time(), "idle_interval_s": idle_interval_s}
        if data:
            self.data.update(data)
        self._last_write = 0.0
        self._last_state = None

    def write(self, state: str, force: bool = False, **fields):
        now = time.time()
        changed_state = state != self._last_state
        if not force and not changed_state and (time.monotonic() - self._last_write) < HEARTBEAT_WRITE_S:
            return
        self.data.update(fields)
        self.data["state"] = state
        self.data["updated"] = now
        try:
            atomic_write(self.path, json.dumps(self.data))
        except OSError:
            pass
        self._last_state = state
        self._last_write = time.monotonic()


def acquire_loop_lock(path: Path):
    """Exclusive, non-blocking OS lock held for the life of the loop. None when another holds it."""
    fh = open(path, "a+")
    try:
        if os.name == "nt":
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        return None
    try:
        fh.seek(0)
        fh.truncate()
        fh.write(str(os.getpid()))
        fh.flush()
    except OSError:
        pass
    return fh


def tick_command(args, root: Path):
    orch = Path(__file__).with_name("orchestrator.py")
    cmd = [sys.executable, str(orch), "--root", str(root)]
    if args.live_queue or (root / "ALLOW-LIVE-QUEUE").exists():
        cmd.append("--live-queue")  # never let the tick refuse itself on a live root
    if args.manager_cmd:
        cmd += ["--manager-cmd", args.manager_cmd]
    cmd += ["--manager-timeout", str(args.manager_timeout)]
    if args.vault:
        cmd += ["--vault", args.vault]
    return cmd


def _no_window():
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


def run_tick(cmd, log, timeout: float, heartbeat: Heartbeat = None):
    """Run one orchestrator tick subprocess to completion. Keeps the heartbeat fresh while it runs."""
    started = time.time()
    try:
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, creationflags=_no_window(), close_fds=True)
    except OSError as e:
        log(f"TICK-SPAWN-FAIL {type(e).__name__}: {e}")
        return 127
    while proc.poll() is None:
        if heartbeat is not None:
            heartbeat.write("ticking")
        if time.time() - started > timeout:
            try:
                proc.kill()
            except OSError:
                pass
            log(f"TICK-TIMEOUT after {int(timeout)}s; killed pid {proc.pid}")
            return 124
        time.sleep(0.25)
    rc = proc.returncode
    log(f"TICK done rc={rc} in {time.time() - started:.2f}s")
    return rc


def run_loop(root: Path, args, log, stop=None):
    od = Path(root) / "orchestrator"
    inbox = od / "inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    lock = acquire_loop_lock(od / "orch-loop.lock")
    if lock is None:
        log("orch loop: another loop holds orch-loop.lock; exiting")
        return 0
    try:
        hb = Heartbeat(od / "orch-loop-heartbeat.json", os.getpid(), args.idle_interval)
        hb.write("starting", force=True, ticks=0, last_tick_finished=0, last_tick_rc=None, last_trigger="")
        sig = inbox_signature(inbox)
        last_tick = 0.0
        pending_since = None
        ticks = 0
        log(f"orch loop started pid={os.getpid()} root={root} idle_s={args.idle_interval} "
            f"watch_poll_s={args.watch_poll} debounce_s={args.debounce}")
        while not (stop() if callable(stop) else False):
            now = time.time()
            cur = inbox_signature(inbox)
            if inbox_changes(sig, cur):
                sig = cur
                pending_since = now  # every further change restarts the debounce window
            wake = pending_since is not None and (now - pending_since) >= args.debounce
            due = (now - last_tick) >= args.idle_interval
            if wake or due:
                reason = "wake" if wake else ("startup" if ticks == 0 else "idle")
                hb.write("ticking", force=True, last_trigger=reason)
                # Baseline before the tick: a handoff that lands while the tick runs must differ from
                # this signature after the tick, so it wakes right away instead of waiting for idle.
                sig_before = inbox_signature(inbox)
                # Rebuild the tick command each time: the ALLOW-LIVE-QUEUE marker is read at tick
                # time, so creating or removing it takes effect on the next tick with no restart.
                rc = run_tick(tick_command(args, root), log, args.tick_timeout, hb)
                ticks += 1
                last_tick = time.time()
                pending_since = None
                sig = sig_before
                hb.write("watching", force=True, ticks=ticks, last_tick_finished=last_tick,
                         last_tick_rc=rc, last_trigger=reason)
                log(f"LOOP {reason} tick #{ticks} rc={rc} at {time.strftime('%H:%M:%S')}")
                if args.max_ticks and ticks >= args.max_ticks:
                    log(f"orch loop max_ticks {args.max_ticks} reached; exiting")
                    break
                continue
            hb.write("watching")
            time.sleep(args.watch_poll)
        log("orch loop exiting")
        return 0
    finally:
        try:
            lock.close()
        except OSError:
            pass


def spawn_loop(args, root: Path, log):
    """Start a detached replacement loop with the same options (watchdog mode only)."""
    argv = [a for a in sys.argv[1:] if a != "--watchdog"]
    if "--no-respawn" in argv:
        argv.remove("--no-respawn")
    cmd = [sys.executable, str(Path(__file__).resolve())] + argv
    flags = _no_window()
    if os.name == "nt":
        flags |= getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    try:
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, creationflags=flags, close_fds=True)
        log(f"WATCHDOG spawned fresh loop pid={proc.pid}")
        return proc.pid
    except OSError as e:
        log(f"WATCHDOG loop spawn failed: {type(e).__name__}: {e}")
        return None


def run_watchdog(root: Path, args, log):
    od = Path(root) / "orchestrator"
    alive, info, age = loop_status(od / "orch-loop-heartbeat.json")
    if alive:
        log(f"WATCHDOG loop alive pid={info.get('pid')} heartbeat age {age:.1f}s; nothing to do")
        return 0
    why = "no heartbeat" if age is None else f"heartbeat age {age:.1f}s pid={info.get('pid')} alive={pid_alive(info.get('pid'))}"
    log(f"WATCHDOG loop not running ({why}); running one fallback tick")
    rc = run_tick(tick_command(args, root), log, args.tick_timeout)
    if not args.no_respawn:
        spawn_loop(args, root, log)
    log(f"WATCHDOG fallback done rc={rc}")
    return 0


def parse_args(argv=None):
    ap = argparse.ArgumentParser(description="Self-looping orchestrator tick with inbox watch and fallback watchdog")
    ap.add_argument("--root", required=True)
    ap.add_argument("--live-queue", action="store_true")
    ap.add_argument("--manager-cmd", default="")
    ap.add_argument("--manager-timeout", type=int, default=300)
    ap.add_argument("--vault", default="")
    ap.add_argument("--idle-interval", type=float, default=DEFAULT_IDLE_S,
                    help=f"seconds between ticks while idle ({MIN_IDLE_S:g}-{MAX_IDLE_S:g}, default {DEFAULT_IDLE_S:g})")
    ap.add_argument("--watch-poll", type=float, default=WATCH_POLL_S)
    ap.add_argument("--debounce", type=float, default=DEBOUNCE_S)
    ap.add_argument("--tick-timeout", type=float, default=TICK_TIMEOUT_S)
    ap.add_argument("--watchdog", action="store_true", help="one fallback check; tick and respawn only when the loop is dead")
    ap.add_argument("--no-respawn", action="store_true", help="watchdog: do not start a new loop")
    ap.add_argument("--max-ticks", type=int, default=0, help="stop after N ticks (tests / one-off)")
    a = ap.parse_args(argv)
    a.idle_interval = max(MIN_IDLE_S, min(MAX_IDLE_S, float(a.idle_interval)))
    a.watch_poll = max(0.05, float(a.watch_poll))
    a.debounce = max(0.0, float(a.debounce))
    return a


def main(argv=None):
    args = parse_args(argv)
    root = Path(args.root).resolve()
    od = root / "orchestrator"
    od.mkdir(parents=True, exist_ok=True)

    def log(msg):
        line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}"
        try:
            with (od / "orch-loop.log").open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except OSError:
            pass
        print(line, flush=True)

    if args.watchdog:
        return run_watchdog(root, args, log)
    return run_loop(root, args, log)


if __name__ == "__main__":
    sys.exit(main())
