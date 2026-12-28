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
  actionable file even when the watch snapshot did not change, and it also ticks on the
  sweep cadence while a plan is running or blocked or a report is due (orchestrator.pending_work),
  so running plans advance and report retries fire even with an empty inbox;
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
BLOCKED_TICK_INTERVAL_S = 30.0  # slow cadence for plans that are blocked (never every second)
WATCH_POLL_S = 0.2              # filesystem poll for new inbox files (sub-second)
TICK_TIMEOUT_S = 900.0
MAX_TICK_HISTORY = 200          # retained tick records (self.ticks) in a long-lived watcher
_INFLIGHT = {}                  # root key -> thread of an in-process tick not returned yet
_TICK_GUARD = threading.Lock()  # one in-process tick at a time per process (os.environ is global)
PIPELINE_BUSY_RC = 124          # tick timeout / previous in-process tick still running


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
    """(due_now, soonest_retry_at) for inbox *.json files, honouring the existing .retry backoff.

    A handoff held by a live claim is not actionable (same shared predicate as the claim
    owner: holder PID alive and claim younger than CLAIM_STALE_S, or an empty claim that
    was just created). This keeps the 1 s sweep from ticking on a held handoff.
    """
    now = time.time()
    due_now, soonest = False, None
    try:
        files = list((od / "inbox").glob("*.json"))
    except OSError:
        files = []
    try:
        from orchestrator import claim_held as _claim_held
    except Exception:  # pragma: no cover - orchestrator import must not break the watcher
        _claim_held = None
    for f in files:
        if not f.exists():
            continue
        claim = f.with_name(f.name + ".claim")
        if _claim_held is not None and claim.exists() and _claim_held(claim):
            continue
        wait = read_json(f.with_name(f.name + ".retry"))
        try:
            next_at = float((wait or {}).get("next_at", 0) or 0) if isinstance(wait, dict) else 0.0
        except (TypeError, ValueError):
            next_at = 0.0  # malformed .retry payload means due now, never crash the watcher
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


_ENV_LOCK = threading.Lock()


def _restore_env(saved):
    """Restore os.environ keys overridden for an in-process tick (idempotent)."""
    with _ENV_LOCK:
        for k, v in list(saved.items()):
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        saved.clear()


def run_tick(root: Path, *, manager_cmd=None, manager_timeout=None, live_queue=False,
             timeout: float = TICK_TIMEOUT_S, env=None, log=None, in_process=True,
             plan_concurrency=None):
    """Run one orchestrator tick. In-process by default (fast); subprocess fallback available.

    In-process runs are serialized process-wide: only one in-process tick may run in this
    process at a time (os.environ is process-global), so a second run_tick for any root while
    one is alive returns 124 and does not start another tick_once. `env` is applied to
    os.environ for the duration of the in-process tick and restored when the tick thread
    exits, including after a timeout, so the running tick keeps its env until it ends. If the
    in-process path raises (import or runtime error), the tick falls back to the killable
    subprocess path.
    """
    root = Path(root).resolve()
    key = str(root)
    if in_process:
        prev = _INFLIGHT.get(key)
        if prev is not None and prev.is_alive():
            return PIPELINE_BUSY_RC, "previous in-process tick still running; not starting another"
        if not _TICK_GUARD.acquire(blocking=False):
            return PIPELINE_BUSY_RC, "another in-process tick is running; not starting another"
        result = {}
        saved_env = {}

        def work():
            try:
                with _ENV_LOCK:
                    for k, v in (env or {}).items():
                        ks = str(k)
                        if ks not in saved_env:
                            saved_env[ks] = os.environ.get(ks)
                        if v is None:
                            os.environ.pop(ks, None)  # None unsets, matching _restore_env
                        else:
                            os.environ[ks] = str(v)
                import orchestrator as orch
                result["code"] = orch.tick_once(root, live_queue=live_queue, manager_cmd=manager_cmd,
                                                manager_timeout=int(manager_timeout or 300), log=log,
                                                plan_concurrency=plan_concurrency)
            except BaseException as e:  # never leave result empty: a dead thread is not success
                if isinstance(e, (KeyboardInterrupt, SystemExit)):
                    result["fatal"] = e  # re-raised in the caller; never falls back to a subprocess
                    raise
                result["err"] = f"in-process tick failed: {type(e).__name__}: {e}"
            finally:
                try:
                    _restore_env(saved_env)
                finally:
                    _TICK_GUARD.release()  # always released: a leaked guard would block all ticks

        t = threading.Thread(target=work, name="inbox-tick", daemon=True)
        _INFLIGHT[key] = t
        try:
            t.start()
        except BaseException:
            _TICK_GUARD.release()
            _INFLIGHT.pop(key, None)
            raise
        t.join(timeout)
        if t.is_alive():
            # The tick keeps its env until its thread exits; _TICK_GUARD stays held so no other
            # in-process tick can start while it runs.
            return PIPELINE_BUSY_RC, f"in-process tick timed out after {timeout}s (still running; next tick refused)"
        if _INFLIGHT.get(key) is t:
            _INFLIGHT.pop(key, None)
        if "fatal" in result:
            raise result["fatal"]  # interrupt/exit from the tick: propagate, no subprocess fallback
        if "err" not in result and "code" in result:
            return int(result.get("code") or 0), "in-process tick"
        if "err" not in result:
            result["err"] = "in-process tick failed: thread ended without a result"
        # In-process failed to start or raised: use the subprocess path rather than retrying blindly.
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
    if plan_concurrency is not None:
        cmd += ["--plan-concurrency", str(int(plan_concurrency))]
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
    """Poll the inbox on a sub-second watch and reconcile on DEFAULT_TICK_INTERVAL_S.

    `clock` (injectable for tests) drives scheduling and max_seconds; `_wait` sleeps on real
    time so a real process still blocks for watch_poll between polls. `ticks` retains only
    the last MAX_TICK_HISTORY records.
    """

    def __init__(self, root, *, tick_interval=None, watch_poll=None, sweep_interval=None,
                 manager_cmd=None, manager_timeout=None, live_queue=False,
                 snapshot_fn=snapshot, tick_fn=None, env=None, log=None, clock=time.monotonic,
                 stop_file=None, plan_concurrency=None, pending_fn=None, blocked_interval=None):
        self.root = Path(root)
        self.od = self.root / "orchestrator"
        # Headless graceful stop: creating this file ends the loop after the current tick.
        self.stop_file = Path(stop_file) if stop_file is not None else self.od / "inbox_watch.stop"
        self.tick_interval = DEFAULT_TICK_INTERVAL_S if tick_interval is None else max(0.01, float(tick_interval))
        self.watch_poll = WATCH_POLL_S if watch_poll is None else max(0.01, float(watch_poll))
        # The reconciliation sweep defaults to the shortened tick interval (1 s).
        self.sweep_interval = (self.tick_interval if sweep_interval is None
                               else max(0.01, float(sweep_interval)))
        self.manager_cmd = manager_cmd
        self.manager_timeout = manager_timeout
        self.live_queue = live_queue
        self.plan_concurrency = plan_concurrency
        self.snapshot_fn = snapshot_fn
        self.tick_fn = tick_fn
        self.pending_fn = pending_fn  # None -> orchestrator.pending_work (resolved on first use)
        # Blocked plans are revisited at a slow cadence, never every tick (one blocked plan would
        # otherwise write a full tick and log line every second, about 86k lines a day).
        self.blocked_interval = (BLOCKED_TICK_INTERVAL_S if blocked_interval is None
                                 else max(0.01, float(blocked_interval)))
        self.next_blocked = 0.0  # set on run start: first blocked revisit after blocked_interval
        self.env = env
        self.log = log or (lambda msg: print(f"{now_iso()} {msg}", flush=True))
        self.clock = clock
        self.ticks = []
        self.total_ticks = 0  # monotonically increasing; self.ticks keeps only the retained history
        self._stop = threading.Event()
        self.last_snapshot = {}
        self._partial_cache = {}  # (name, mtime_ns, size) -> parsed-ok; skips re-reading unchanged files
        self.busy_backoff = 0.0   # grows after a busy (124) tick so a hung tick cannot flood the log
        self._busy_until = 0.0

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
                                live_queue=self.live_queue, env=self.env, log=self.log,
                                plan_concurrency=self.plan_concurrency)
        rec = {"reason": reason, "seconds": round(self.clock() - t0, 3), "rc": rc, "tail": tail}
        self.total_ticks += 1
        self.ticks.append(rec)
        if len(self.ticks) > MAX_TICK_HISTORY:
            del self.ticks[:-MAX_TICK_HISTORY]
        if rc == PIPELINE_BUSY_RC:
            # Previous in-process tick still running: back off (1, 2, 4 ... 60 s) and log once
            # per busy episode instead of a TICK rc=124 line on every sweep.
            self.busy_backoff = min(60.0, max(1.0, 2.0 * self.busy_backoff))
            self._busy_until = self.clock() + self.busy_backoff
            self.log(f"TICK {self.total_ticks} ({reason}) rc={rc} busy; next try in {self.busy_backoff:g}s "
                     f"{str(tail).strip()}"[:300])
            return rec
        self.busy_backoff = 0.0
        detail = f" {str(tail).strip()}" if rc else ""
        self.log(f"TICK {self.total_ticks} ({reason}) rc={rc} {rec['seconds']}s{detail}")
        return rec

    def _has_pending(self) -> bool:
        """True when a tick would still have work: a running/blocked plan or a due report."""
        fn = self.pending_fn
        if fn is None:
            try:
                import orchestrator as orch
                fn = getattr(orch, "pending_work", None)
            except Exception:
                fn = None
            self.pending_fn = fn
        if fn is None:
            return False
        try:
            return bool(fn(self.root))
        except Exception:
            return False

    def _has_blocked(self) -> bool:
        try:
            import orchestrator as orch
            fn = getattr(orch, "blocked_plans", None)
            return bool(fn(self.root)) if fn else False
        except Exception:
            return False

    def _partial_inbox(self, now_wall=None) -> bool:
        """True when an inbox *.json does not parse and is 0..1 s old (still being written).
        A negative age (file mtime in the future, fast clock on another machine) is not partial:
        waiting for local time to catch up would stall every tick."""
        now_wall = time.time() if now_wall is None else now_wall
        try:
            files = list((self.od / "inbox").glob("*.json"))
        except OSError:
            return False
        seen = set()
        for f in files:
            try:
                st = f.stat()
            except OSError:
                continue
            key = (f.name, st.st_mtime_ns, st.st_size)
            seen.add(key)
            ok = self._partial_cache.get(key)
            if ok is None:
                try:
                    raw = f.read_text(encoding="utf-8-sig")
                except (OSError, UnicodeError):
                    continue  # unreadable/undecodable: not "still being written", the tick rejects it
                try:
                    json.loads(raw)  # valid JSON (including null) is not "still being written"
                    ok = True
                except ValueError:
                    ok = False
                self._partial_cache[key] = ok
            if ok:
                continue
            part_age = now_wall - st.st_mtime
            if 0 <= part_age < 1.0:
                return True
        for k in list(self._partial_cache):
            if k not in seen:
                del self._partial_cache[k]
        return False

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
        self.next_blocked = started + self.blocked_interval
        while not self.stopping(stop_event):
            now = self.clock()
            if max_seconds is not None and now - started >= max_seconds:
                break
            if max_ticks is not None and self.total_ticks >= max_ticks:
                break
            snap = self.snapshot_fn(self.od / "inbox")
            changed = snap != self.last_snapshot
            if changed:
                # Let a file finish being written: only tick when the snapshot is still the
                # same after one short poll, so a half-written handoff JSON is never processed.
                self._wait(min(self.watch_poll, 0.2), stop_event)
                snap2 = self.snapshot_fn(self.od / "inbox")
                if snap2 != snap:
                    # Changed while settling: keep the OLD last_snapshot so the next poll still
                    # sees changed=True and does not lose the event until the next sweep.
                    continue
                snap = snap2
            # A file that does not parse yet and is younger than 1 s is still being written:
            # wait for it on EVERY path (watch, sweep and startup ticks). After 1 s an invalid
            # handoff is processed and rejected. last_snapshot is NOT updated before this check,
            # so the change stays visible (changed=True) and ticks as soon as the file is old.
            if self._partial_inbox(time.time()):
                self._wait(self.watch_poll, stop_event)
                continue
            if changed:
                # Snapshot is stable: remember it, so a settled non-actionable file (held claim,
                # future retry, waiting duplicate) leaves changed False and the loop idles to sweep.
                self.last_snapshot = snap
            if self.stopping(stop_event):
                break  # stop requested during a settle/partial wait: never start another tick
            due_now, soonest = actionable_state(self.od)
            sweep_due = now >= next_sweep
            # Only ask about pending work when a tick could actually follow: never on every 0.2 s poll.
            pending = self._has_pending() if (changed or sweep_due) else False
            busy_ok = now >= self._busy_until
            blocked_due = False
            if now >= self.next_blocked:
                blocked_due = self._has_blocked()
                if not blocked_due:
                    # Nothing blocked: recheck on the slow cadence, never on every 0.2 s poll.
                    self.next_blocked = now + self.blocked_interval
            if (due_now or pending or blocked_due) and (changed or sweep_due or blocked_due) and busy_ok:
                reason = "watch" if changed else ("blocked" if blocked_due and not sweep_due else "sweep")
                self._tick(reason)
                self.last_snapshot = self.snapshot_fn(self.od / "inbox")
                next_sweep = self.clock() + self.sweep_interval
                if blocked_due:
                    self.next_blocked = self.clock() + self.blocked_interval
                continue
            if sweep_due:
                next_sweep = self.clock() + self.sweep_interval
            timeout = self.watch_poll
            timeout = min(timeout, max(0.0, next_sweep - self.clock()))
            if not busy_ok:
                timeout = min(timeout, max(0.0, self._busy_until - now))
            if soonest is not None:
                timeout = min(timeout, max(0.0, soonest - time.time()))
            self._wait(timeout, stop_event)
        return self.ticks


def run_watch(root, *, tick_interval=None, watch_poll=None, sweep_interval=None,
              manager_cmd=None, manager_timeout=None, live_queue=False,
              env=None, log=None, max_seconds=None, max_ticks=None, stop_event=None,
              plan_concurrency=None):
    """Production entry: singleton watcher lock, signal-safe shutdown, returns exit code.

    Exit codes: 0 = ran and stopped cleanly (stop file, signal or max_seconds), 2 = refused
    (ALLOW-PROACTIVE on), 0 also when another watcher already holds the lock (nothing to do;
    the log line names the lock contention).
    """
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
    if (root / "ALLOW-PROACTIVE").exists():
        # Same refusal as orchestrator.py --watch: the proactive brain needs its own tick loop.
        log("REFUSED watch mode: ALLOW-PROACTIVE is on; the proactive brain needs its own tick loop")
        return 2
    # Construct the watcher before taking the lock: a bad option value raises here and no
    # lock file handle is left open.
    watcher = InboxWatcher(root, tick_interval=tick_interval, watch_poll=watch_poll,
                           sweep_interval=sweep_interval, manager_cmd=manager_cmd,
                           manager_timeout=manager_timeout, live_queue=live_queue,
                           env=env, log=log, plan_concurrency=plan_concurrency)
    lock = acquire_instance_lock(od / "inbox_watch.lock")
    if lock is None:
        log("another inbox watcher holds the lock; exiting")
        return 0
    stale_stop = od / "inbox_watch.stop"
    if stale_stop.exists():
        # A leftover stop file from an earlier watcher would end this run before its first tick.
        try:
            stale_stop.unlink(missing_ok=True)
            log("cleared stale inbox_watch.stop from a previous watcher")
        except OSError as e:
            log(f"could not clear stale inbox_watch.stop: {type(e).__name__}: {e}")
            lock.close()
            return 2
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
    log("watcher ready")  # readiness signal only after the stale-stop cleanup, lock and handlers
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
    log(f"watcher stopped after {watcher.total_ticks} tick(s)")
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
