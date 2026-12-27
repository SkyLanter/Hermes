#!/usr/bin/env python3
"""Fast inbox watch + tick loop for the orchestrator.

The old backstop was a scheduled tick every minute: a handoff that arrived while the
minute timer was asleep waited up to 60 s. This module watches the inbox on a
sub-second poll and runs a reconciliation sweep every DEFAULT_TICK_INTERVAL_S (1 s),
so a new handoff is picked up in about 1-2 s even if a watch event is missed.

Safety properties (all kept):
- single dispatch per handoff: the per-file O_EXCL claim in orchestrator.process_inbox
  plus the existing OS byte lock and plan-file check mean duplicate triggers or a
  duplicate watch event never plan or queue the same handoff twice;
- atomic claim/lock: claim files created with O_CREAT|O_EXCL, orchestrator lock is an
  OS byte lock, watcher holds its own singleton byte lock;
- no job lost: the periodic reconciliation sweep runs a tick whenever the inbox has an
  actionable file even when the watch snapshot did not change;
- safe shutdown: SIGINT/SIGTERM or creating <root>/orchestrator/inbox_watch.stop sets a
  stop flag (works headless with no console), the current tick is allowed to finish,
  then the lock is released and the loop returns 0.

Run in place of the 1-minute scheduled tick:
    python orchestrator.py --root <root> --watch [--live-queue]
A slower scheduled `orchestrator.py --root <root>` run stays a safe backstop.
"""
import argparse, json, os, signal, subprocess, sys, threading, time
from pathlib import Path

DEFAULT_TICK_INTERVAL_S = 1.0   # reconciliation sweep cadence, was the 60 s scheduled tick
WATCH_POLL_S = 0.2              # filesystem poll for new inbox files (sub-second)
TICK_TIMEOUT_S = 900.0
MAX_TICKS = 0                   # 0 = unlimited


def now_iso():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def read_json(p: Path):
    try:
        return json.loads(p.read_text(encoding="utf-8-sig"))
    except Exception:
        return None


def snapshot(inbox: Path) -> dict:
    """name -> (mtime_ns, size) for *.json inbox files. Missing inbox is an empty snapshot."""
    snap = {}
    try:
        with os.scandir(inbox) as it:
            for e in it:
                if e.name.endswith(".json"):
                    try:
                        st = e.stat()
                    except OSError:
                        continue
                    snap[e.name] = (st.st_mtime_ns, st.st_size)
    except OSError:
        pass
    return snap


def actionable_state(od: Path):
    """(due_now, soonest_retry_at) for inbox *.json files, honouring the existing .retry backoff."""
    now = time.time()
    due_now, soonest = False, None
    try:
        files = list((od / "inbox").glob("*.json"))
    except OSError:
        files = []
    for f in files:
        if not f.exists():
            continue
        wait = read_json(f.with_name(f.name + ".retry"))
        next_at = float(wait.get("next_at", 0) or 0) if isinstance(wait, dict) else 0.0
        if now >= next_at:
            due_now = True
        else:
            soonest = next_at if soonest is None else min(soonest, next_at)
    return due_now, soonest


def acquire_instance_lock(path: Path):
    """OS byte lock so only one watcher runs. Released by the OS if the process dies."""
    fh = open(path, "a+")
    try:
        fh.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        return None
    return fh


_IN_PROCESS_BUSY = threading.Lock()


def _in_process_tick(root, live_queue, manager_cmd, manager_timeout, log, env):
    """Run one in-process tick with env applied for the duration, restoring it afterwards."""
    old = {}
    try:
        if env:
            for k, v in env.items():
                k = str(k)
                old[k] = os.environ.get(k)
                os.environ[k] = str(v)
        try:
            import orchestrator as orch
            code = orch.tick_once(root, live_queue=live_queue, manager_cmd=manager_cmd,
                                  manager_timeout=int(manager_timeout or 300), log=log)
            return int(code or 0), "in-process tick"
        except Exception as e:
            return 1, f"in-process tick failed: {type(e).__name__}: {e}"
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def run_tick(root: Path, *, manager_cmd=None, manager_timeout=None, live_queue=False,
             timeout: float = TICK_TIMEOUT_S, env=None, log=None, in_process=True):
    """Run one orchestrator tick. In-process by default (fast); subprocess fallback available.

    timeout bounds both paths: the in-process tick runs on a worker thread and returns 124 if it
    is still running after `timeout` seconds (the thread is left to finish on its own); the
    subprocess fallback is killed at `timeout`. Only one in-process tick runs at a time: while a
    previous (possibly hung) one is still alive, a new call returns 124 at once instead of
    stacking threads. env is applied to os.environ for the in-process tick (restored when it
    exits) and to the child environment for the subprocess fallback.
    """
    root = Path(root).resolve()
    if in_process:
        if not _IN_PROCESS_BUSY.acquire(blocking=False):
            return 124, "in-process tick already running; skipped"
        result = {}
        def work():
            try:
                result["r"] = _in_process_tick(root, live_queue, manager_cmd, manager_timeout, log, env)
            finally:
                _IN_PROCESS_BUSY.release()
        try:
            th = threading.Thread(target=work, name="inbox-tick", daemon=True)
            th.start()
        except Exception as e:
            _IN_PROCESS_BUSY.release()  # never leave the busy lock held if the thread could not start
            return 1, f"in-process tick could not start: {type(e).__name__}: {e}"
        th.join(timeout)
        if th.is_alive():
            return 124, f"in-process tick timed out after {timeout}s"
        return result.get("r", (1, "in-process tick gave no result"))
    od = root / "orchestrator"
    for d in (od / "inbox", od / "processed", od / "plans"):
        d.mkdir(parents=True, exist_ok=True)
    orch = Path(__file__).with_name("orchestrator.py")
    cmd = [sys.executable, str(orch), "--root", str(root)]
    if live_queue:
        cmd.append("--live-queue")
    if manager_timeout:
        cmd += ["--manager-timeout", str(int(manager_timeout))]
    if manager_cmd:
        cmd += ["--manager-cmd", manager_cmd if isinstance(manager_cmd, str) else json.dumps(manager_cmd)]
    run_env = dict(os.environ)
    if env:
        run_env.update({str(k): str(v) for k, v in env.items()})
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    try:
        r = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           timeout=timeout, env=run_env, creationflags=flags)
        out = r.stdout.decode("utf-8", "replace").strip()
        return r.returncode, out[-400:]
    except subprocess.TimeoutExpired:
        return 124, f"tick timed out after {timeout}s"
    except OSError as e:
        return 127, f"{type(e).__name__}: {e}"


class InboxWatcher:
    """Poll the inbox on a sub-second watch and reconcile on DEFAULT_TICK_INTERVAL_S."""

    def __init__(self, root, *, tick_interval=None, watch_poll=None, sweep_interval=None,
                 manager_cmd=None, manager_timeout=None, live_queue=False,
                 snapshot_fn=snapshot, tick_fn=None, env=None, log=None, clock=time.monotonic,
                 stop_file=None):
        self.root = Path(root)
        self.od = self.root / "orchestrator"
        # Headless graceful stop: creating this file ends the loop after the current tick.
        self.stop_file = Path(stop_file) if stop_file is not None else self.od / "inbox_watch.stop"
        self.tick_interval = DEFAULT_TICK_INTERVAL_S if tick_interval is None else max(0.0, float(tick_interval))
        self.watch_poll = WATCH_POLL_S if watch_poll is None else max(0.01, float(watch_poll))
        # The reconciliation sweep defaults to the shortened tick interval (1 s).
        self.sweep_interval = (self.tick_interval if sweep_interval is None
                               else max(0.01, float(sweep_interval)))
        self.manager_cmd = manager_cmd
        self.manager_timeout = manager_timeout
        self.live_queue = live_queue
        self.snapshot_fn = snapshot_fn
        self.tick_fn = tick_fn
        self.env = env
        self.log = log or (lambda msg: print(f"{now_iso()} {msg}", flush=True))
        self.clock = clock
        self.ticks = []
        self._stop = threading.Event()
        self.last_snapshot = {}

    def request_stop(self):
        self._stop.set()

    def stopping(self, stop_event=None):
        if self._stop.is_set() or (stop_event is not None and stop_event.is_set()):
            return True
        try:
            return self.stop_file.exists()
        except OSError:
            return False

    def _tick(self, reason: str):
        t0 = self.clock()
        if self.tick_fn is not None:
            self.tick_fn(self.root)
            rc, tail = 0, "injected"
        else:
            rc, tail = run_tick(self.root, manager_cmd=self.manager_cmd, manager_timeout=self.manager_timeout,
                                live_queue=self.live_queue, env=self.env, log=self.log)
        rec = {"reason": reason, "seconds": round(self.clock() - t0, 3), "rc": rc, "tail": tail}
        self.ticks.append(rec)
        self.log(f"TICK {len(self.ticks)} ({reason}) rc={rc} {rec['seconds']}s")
        return rec

    def _wait(self, timeout: float, stop_event=None):
        end = time.monotonic() + max(0.0, timeout)
        while not self.stopping(stop_event):
            left = end - time.monotonic()
            if left <= 0:
                return
            self._stop.wait(min(left, 0.05))

    def run(self, *, max_seconds=None, max_ticks=None, stop_event=None):
        """Watch + sweep until stopped or a test cap is reached. Returns the tick log."""
        started = self.clock()
        self.last_snapshot = self.snapshot_fn(self.od / "inbox")
        next_sweep = started  # reconcile anything that arrived while we were not running
        while not self.stopping(stop_event):
            now = self.clock()
            if max_seconds is not None and now - started >= max_seconds:
                break
            if max_ticks is not None and len(self.ticks) >= max_ticks:
                break
            snap = self.snapshot_fn(self.od / "inbox")
            changed = snap != self.last_snapshot
            due_now, soonest = actionable_state(self.od)
            sweep_due = now >= next_sweep
            if due_now and (changed or sweep_due):
                self._tick("watch" if changed else "sweep")
                self.last_snapshot = self.snapshot_fn(self.od / "inbox")
                next_sweep = self.clock() + self.sweep_interval
                continue
            if sweep_due:
                next_sweep = now + self.sweep_interval
            timeout = self.watch_poll
            timeout = min(timeout, max(0.0, next_sweep - self.clock()))
            if soonest is not None:
                timeout = min(timeout, max(0.0, soonest - time.time()))
            self._wait(timeout, stop_event)
        return self.ticks


def run_watch(root, *, tick_interval=None, watch_poll=None, sweep_interval=None,
              manager_cmd=None, manager_timeout=None, live_queue=False,
              env=None, log=None, max_seconds=None, max_ticks=None, stop_event=None):
    """Production entry: singleton watcher lock, signal-safe shutdown, returns exit code."""
    root = Path(root)
    od = root / "orchestrator"
    (od / "inbox").mkdir(parents=True, exist_ok=True)

    def default_log(msg):
        line = f"{now_iso()} {msg}"
        try:
            with (od / "orchestrator.log").open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except OSError:
            pass
        print(line, flush=True)

    log = log or default_log
    # Take the singleton lock first, so a second watcher never deletes a live stop request.
    lock = acquire_instance_lock(od / "inbox_watch.lock")
    if lock is None:
        log("another inbox watcher holds the lock; exiting")
        return 0
    # A leftover stop file from a past run would end this watcher at once, so clear it at start.
    stop_path = od / "inbox_watch.stop"
    try:
        if stop_path.exists():
            stop_path.unlink()
            log(f"removed stale stop file {stop_path.name}")
    except OSError:
        pass
    watcher = InboxWatcher(root, tick_interval=tick_interval, watch_poll=watch_poll,
                           sweep_interval=sweep_interval, manager_cmd=manager_cmd,
                           manager_timeout=manager_timeout, live_queue=live_queue,
                           env=env, log=log)

    def on_signal(signum, frame):
        watcher.request_stop()

    old = {}
    for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        sig = getattr(signal, name, None)
        if sig is None:
            continue
        try:
            old[sig] = signal.signal(sig, on_signal)
        except (ValueError, OSError):
            pass
    try:
        watcher.run(max_seconds=max_seconds, max_ticks=max_ticks, stop_event=stop_event)
    except KeyboardInterrupt:
        watcher.request_stop()
    finally:
        for sig, handler in old.items():
            try:
                signal.signal(sig, handler)
            except (ValueError, OSError):
                pass
        lock.close()
    log(f"watcher stopped after {len(watcher.ticks)} tick(s)")
    return 0


def main():
    ap = argparse.ArgumentParser(description="Watch the orchestrator inbox and tick in ~1 s")
    ap.add_argument("--root", required=True)
    ap.add_argument("--live-queue", action="store_true")
    ap.add_argument("--manager-cmd", default="")
    ap.add_argument("--manager-timeout", type=int, default=None)
    ap.add_argument("--tick-interval", type=float, default=None,
                    help=f"reconciliation sweep seconds (default {DEFAULT_TICK_INTERVAL_S})")
    ap.add_argument("--watch-poll", type=float, default=None,
                    help=f"filesystem poll seconds (default {WATCH_POLL_S})")
    ap.add_argument("--sweep-interval", type=float, default=None)
    ap.add_argument("--max-seconds", type=float, default=None)
    ap.add_argument("--max-ticks", type=int, default=None)
    a = ap.parse_args()
    return run_watch(Path(a.root).resolve(), tick_interval=a.tick_interval, watch_poll=a.watch_poll,
                     sweep_interval=a.sweep_interval, manager_cmd=a.manager_cmd or None,
                     manager_timeout=a.manager_timeout, live_queue=a.live_queue,
                     max_seconds=a.max_seconds, max_ticks=a.max_ticks)


if __name__ == "__main__":
    sys.exit(main())
