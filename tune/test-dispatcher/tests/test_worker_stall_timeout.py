#!/usr/bin/env python
"""Worker stall-timeout + kill + relaunch test harness (deterministic, host-agnostic).

Simulates a hung FIRST model call in the device-router worker: the worker is pointed at a fake
job command (stub model endpoint) that accepts the job and then never replies (it sleeps forever,
like a job stuck in the provider-wait loop with zero CPU). The harness then asserts that the
worker, running its real loop() against temp directories:

  TEST 1 (stall -> kill -> relaunch -> success)
    - detects the stall within the stall timeout (default contract: env HERMES_WORKER_STALL_S),
    - kills the stuck child process (PID is gone),
    - relaunches the job (the stub is invoked a second time),
    - records stall_retry and logs STALL-RETRY,
    - the relaunched job finishes and the job state becomes done/exit 0.

  TEST 2 (bounded retries -> hold, not an endless retry loop)
    - after STALL_MAX_RETRIES relaunches (default 2) the job is HELD, state held, the brief is
      put back in the inbox, and no further launch happens (attempts == 1 + max retries).

Contract the fix must expose (from the diagnosis design in the swarm brief):
  - env HERMES_WORKER_STALL_S shortens the stall timeout (seconds, float). Read at import or
    per check (the harness sets the env BEFORE importing the worker module, and also puts
    stall_timeout_s / stall_max_retries / stall_backoff_s in worker.json for config readers).
  - state/<key>.json gets "stall_retry" (retry count) and, when retries run out, state "held"
    with "hold_reason" and "retry_after".
  - worker log lines contain "STALL-RETRY" and "STALL-HOLD".

Against the CURRENT live worker.py (no stall timer) TEST 1 and TEST 2 FAIL: the stuck child
stays alive, only one launch happens and the loop idles. Once the fix lands they PASS.

No live paths are touched: the worker source is read, its hardcoded C:\\ paths are rewritten to
a temp sandbox, and it is imported/run from a copy inside that sandbox.
Plain python, no test framework, no third-party packages.
Run:  python test_worker_stall_timeout.py [path/to/worker.py]
"""
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent

STALL_TIMEOUT_S = 2.0      # worker stall timeout used for the test (via HERMES_WORKER_STALL_S)
MAX_RETRIES = 2            # STALL_MAX_RETRIES expected from the fix
LOOP_STEP_S = 0.1          # fake sleep for the worker loop so the test is fast


def find_worker_path():
    """CLI arg > env HERMES_WORKER_PY > live worker > repo sibling worker."""
    if len(sys.argv) > 1 and sys.argv[1].strip():
        return Path(sys.argv[1]).resolve()
    env = (os.environ.get("HERMES_WORKER_PY") or "").strip()
    if env:
        return Path(env).resolve()
    sib = HERE.parent / "worker.py"
    if sib.is_file():
        return sib
    live = Path(r"C:\AI\device-router\worker.py")
    if live.is_file():
        return live
    raise SystemExit("cannot find worker.py (pass its path as argv[1] or set HERMES_WORKER_PY)")


def find_tools_dir(worker_path: Path):
    """A folder with jobtypes.py + job-types.json for the worker's job-type classification."""
    cands = []
    env = (os.environ.get("HERMES_JOBTYPES_DIR") or "").strip()
    if env:
        cands.append(Path(env))
    cands += [worker_path.parent / "tools", Path(r"C:\AI\device-router\tools")]
    try:
        cands += sorted(worker_path.parent.glob("tools*"))
    except OSError:
        pass
    for c in cands:
        try:
            if (c / "jobtypes.py").is_file() and (c / "job-types.json").is_file():
                return c
        except OSError:
            pass
    raise SystemExit("cannot find tools dir with jobtypes.py + job-types.json (set HERMES_JOBTYPES_DIR)")


def pid_alive(pid):
    pid = int(pid or 0)
    if not pid:
        return False
    if os.name == "nt":
        try:
            import ctypes
            h = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
            if not h:
                return False
            code = ctypes.c_ulong()
            ok = ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
            ctypes.windll.kernel32.CloseHandle(h)
            return bool(ok) and code.value == 259
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def wait_dead(pid, timeout_s):
    end = time.time() + timeout_s
    while time.time() < end:
        if not pid_alive(pid):
            return True
        time.sleep(0.05)
    return not pid_alive(pid)


def kill_pid(pid):
    try:
        if os.name == "nt":
            import subprocess
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(int(pid))],
                           capture_output=True, timeout=20)
        else:
            os.kill(int(pid), 9)
    except Exception:
        pass


STUB_SRC = r'''import json, os, sys, time
from pathlib import Path
cfg = json.loads(Path(os.environ["STALL_STUB_CFG"]).read_text(encoding="utf-8"))
logp = Path(cfg["attempts"])
lines = logp.read_text(encoding="utf-8").splitlines() if logp.exists() else []
n = len([x for x in lines if x.strip()]) + 1
with open(logp, "a", encoding="utf-8") as f:
    f.write(json.dumps({"attempt": n, "pid": os.getpid(), "at": time.time()}) + "\n")
    f.flush()
    os.fsync(f.fileno())
if n <= int(cfg.get("hang_attempts", 1)):
    while True:
        time.sleep(1)
Path(cfg["ok_marker"]).write_text(str(n), encoding="utf-8")
sys.exit(int(cfg.get("ok_rc", 0)))
'''


class _SubprocessProxy:
    """Delegates to the real subprocess module but drops CREATE_BREAKAWAY_FROM_JOB.
    The harness itself runs inside a Windows job object that refuses breakaway, so the live
    worker's Popen flags (0x01000000) raise PermissionError here; the job logic under test does
    not depend on that flag."""

    def __init__(self, real):
        self._real = real

    def __getattr__(self, name):
        return getattr(self._real, name)

    def Popen(self, *args, **kwargs):
        cf = kwargs.get("creationflags")
        if cf:
            kwargs["creationflags"] = int(cf) & ~0x01000000
        return self._real.Popen(*args, **kwargs)


class StopLoop(Exception):
    pass


class TimeProxy:
    """Delegates to the real time module except sleep, which drives the loop and can stop it."""

    def __init__(self, sleeper):
        self._sleeper = sleeper

    def __getattr__(self, name):
        return getattr(time, name)

    def sleep(self, seconds):
        return self._sleeper(seconds)


class Sandbox:
    def __init__(self, worker_path: Path, tools_src: Path, name: str):
        self.root = Path(tempfile.mkdtemp(prefix="worker-stall-%s-" % name))
        self.base = self.root / "router"
        self.inbox = self.base / "inbox"
        self.state = self.base / "state"
        self.writer = self.base / "writer"
        self.jobs = self.root / "jobs-local"
        self.shared = self.root / "shared-jobs"
        self.hh = self.root / "hermes-home"
        self.tools = self.root / "tools"
        self.cfg_path = self.base / "worker.json"
        self.log_path = self.base / "worker.log"
        self.attempts = self.root / "attempts.jsonl"
        self.stub_cfg = self.root / "stub_cfg.json"
        self.ok_marker = self.root / "ok.txt"
        self.stub = self.root / "stub_model.py"
        for p in (self.base, self.inbox, self.state, self.writer, self.jobs, self.shared, self.hh, self.tools):
            p.mkdir(parents=True, exist_ok=True)
        for fn in ("jobtypes.py", "job-types.json"):
            shutil.copyfile(tools_src / fn, self.tools / fn)
        self.stub.write_text(STUB_SRC, encoding="utf-8")
        self.worker_path = worker_path

    def write_stub_cfg(self, hang_attempts, ok_rc=0):
        self.stub_cfg.write_text(json.dumps({
            "attempts": self.attempts.as_posix(),
            "hang_attempts": hang_attempts,
            "ok_marker": self.ok_marker.as_posix(),
            "ok_rc": ok_rc,
        }), encoding="utf-8")

    def write_worker_cfg(self, backoff=600, max_holds=2):
        cfg = {
            "hermes_cmd": [sys.executable, self.stub.as_posix()],
            "hermes_home": self.hh.as_posix(),
            "job_profile": "hermes-slave",
            "tools_dir": self.tools.as_posix(),
            "env": {"STALL_STUB_CFG": self.stub_cfg.as_posix()},
            # config-style settings too, for a fix that reads them from worker.json
            "stall_timeout_s": STALL_TIMEOUT_S,
            "stall_max_retries": MAX_RETRIES,
            "stall_backoff_s": backoff,
            "stall_max_holds": max_holds,
        }
        self.cfg_path.write_text(json.dumps(cfg), encoding="utf-8")

    def add_brief(self, key):
        b = self.inbox / (key + ".md")
        b.write_text("title: stall harness test\ndifficulty: easy\n# stall test\n"
                     "Fake brief used by the worker stall-timeout harness.\n", encoding="utf-8")
        return b

    def attempts_list(self):
        if not self.attempts.exists():
            return []
        out = []
        for line in self.attempts.read_text(encoding="utf-8").splitlines():
            if line.strip():
                try:
                    out.append(json.loads(line))
                except Exception:
                    pass
        return out

    def state_of(self, key):
        p = self.state / (key + ".json")
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            return {}

    def seed_session(self, key, assistant=False):
        """Minimal Hermes state.db for this job: a session row, optionally with an assistant reply."""
        import sqlite3
        prof = self.hh / "profiles" / "hermes-slave"
        prof.mkdir(parents=True, exist_ok=True)
        db = prof / "state.db"
        con = sqlite3.connect(str(db))
        try:
            con.execute("CREATE TABLE IF NOT EXISTS sessions (id TEXT PRIMARY KEY, cwd TEXT, started_at REAL, last_activity_at REAL, title TEXT, source TEXT)")
            con.execute("CREATE TABLE IF NOT EXISTS messages (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, role TEXT, timestamp REAL)")
            sid = "local-test-" + key
            con.execute("INSERT OR REPLACE INTO sessions (id, cwd, started_at, last_activity_at) VALUES (?,?,?,?)",
                        (sid, str(self.jobs / key), time.time() - 5, time.time() - 5))
            if assistant:
                con.execute("INSERT INTO messages (session_id, role, timestamp) VALUES (?,?,?)",
                            (sid, "assistant", time.time() - 4))
            con.commit()
        finally:
            con.close()

    def load_worker(self):
        """Copy worker.py into the sandbox with its hardcoded paths rewritten, then import it."""
        src = self.worker_path.read_text(encoding="utf-8")
        for old, new in (
            (r"C:\AI\shared\hermes-tuning\test-dispatcher", self.base.as_posix()),
            (r"C:\AI\shared\jobs-tune\jobs-local", self.jobs.as_posix()),
            (r"C:\AI\shared\jobs-tune", self.shared.as_posix()),
            (r"C:\AI\device-router", self.base.as_posix()),
            (r"C:\AI\jobs-local", self.jobs.as_posix()),
            (r"C:\AI\shared\jobs", self.shared.as_posix()),
            (r"C:\hermes\home", self.hh.as_posix()),
        ):
            src = src.replace(old, new)
        mod_path = self.root / "worker_under_test.py"
        mod_path.write_text(src, encoding="utf-8")
        # sibling modules the worker imports (process-tree Job Object helper)
        for extra in ("proc_tree.py",):
            src_extra = self.worker_path.parent / extra
            if src_extra.is_file():
                shutil.copyfile(src_extra, self.root / extra)
        # env must be set BEFORE import: the fix reads HERMES_WORKER_STALL_S at module import
        os.environ["HERMES_WORKER_STALL_S"] = str(STALL_TIMEOUT_S)
        os.environ["HERMES_JOBTYPES_DIR"] = self.tools.as_posix()
        name = "worker_under_test_%d" % int(time.time() * 1000 % 1000000000)
        spec = importlib.util.spec_from_file_location(name, str(mod_path))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        mod.RUNNING = {}
        mod.RUNNING_META = {}
        mod.ADOPTED = {}
        if os.name == "nt":
            mod.subprocess = _SubprocessProxy(mod.subprocess)
        for d in ("HEARTBEAT_ACTIVITY", "HEARTBEAT_SCAN_AT", "_ACT_CACHE"):
            if isinstance(getattr(mod, d, None), dict):
                getattr(mod, d).clear()
        return mod

    def cleanup_stubs(self):
        for a in self.attempts_list():
            pid = a.get("pid")
            if pid and pid_alive(pid):
                kill_pid(pid)


def make_sleeper(cond, deadline):
    def sleeper(seconds):
        if threading.current_thread() is not threading.main_thread():
            time.sleep(min(float(seconds or 0), 0.2))
            return
        end = time.time() + min(float(seconds or 0), LOOP_STEP_S)
        while time.time() < end:
            if cond():
                raise StopLoop("condition")
            if time.time() > deadline:
                raise StopLoop("deadline")
            time.sleep(0.02)
        if cond():
            raise StopLoop("condition")
        if time.time() > deadline:
            raise StopLoop("deadline")
    return sleeper


def drive_loop(W, cond, timeout_s):
    """Run the worker's real loop() until cond() is true or timeout_s elapses."""
    deadline = time.time() + timeout_s
    old_time = W.time
    W.time = TimeProxy(make_sleeper(cond, deadline))
    try:
        W.loop()
    except StopLoop as e:
        return str(e)
    finally:
        W.time = old_time
    return "returned"


def logs_text(sb):
    try:
        return sb.log_path.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return ""


def test_kill_and_relaunch_to_success(worker_path, tools_src):
    sb = Sandbox(worker_path, tools_src, "t1")
    key = "20261227-999991-stalltest-t1__a1"
    sb.write_stub_cfg(hang_attempts=1, ok_rc=0)
    sb.write_worker_cfg()
    sb.add_brief(key)
    sb.seed_session(key)
    W = sb.load_worker()
    try:
        def cond():
            return sb.state_of(key).get("state") in ("done", "failed", "held") or len(sb.attempts_list()) >= 4

        stop_reason = drive_loop(W, cond, timeout_s=STALL_TIMEOUT_S * 2 + 10.0)
        atts = sb.attempts_list()
        st = sb.state_of(key)
        log = logs_text(sb)
        if len(atts) < 2:
            alive = pid_alive(atts[0]["pid"]) if atts else False
            raise AssertionError(
                "worker did not detect/kill/relaunch the hung first model call: launches=%d, "
                "state=%r, hung_child_pid_alive=%s, stop=%s, timeout=%.1f s (log tail: %r)"
                % (len(atts), st.get("state"), alive, stop_reason, STALL_TIMEOUT_S, log[-400:]))
        p1, p2 = atts[0]["pid"], atts[1]["pid"]
        if not wait_dead(p1, 1.0):
            raise AssertionError("first hung child pid %s still alive after relaunch" % p1)
        if p2 == p1:
            raise AssertionError("relaunch reused the dead pid %s" % p1)
        gap = float(atts[1]["at"]) - float(atts[0]["at"])
        if gap > STALL_TIMEOUT_S + 4.0:
            raise AssertionError(
                "stall was detected too late: %.2f s between launches, timeout %.1f s" % (gap, STALL_TIMEOUT_S))
        if gap < STALL_TIMEOUT_S * 0.5:
            raise AssertionError(
                "worker killed a healthy job too early: relaunch after %.2f s, timeout %.1f s" % (gap, STALL_TIMEOUT_S))
        if st.get("state") != "done" or st.get("exit") != 0:
            raise AssertionError("relaunched job did not finish cleanly: state=%r exit=%r stop=%s"
                                 % (st.get("state"), st.get("exit"), stop_reason))
        if int(st.get("stall_retry") or 0) < 1:
            raise AssertionError("state does not record stall_retry >= 1: %r" % st)
        if "STALL-RETRY" not in log:
            raise AssertionError("worker log has no STALL-RETRY line (log tail: %r)" % log[-400:])
        return ("PASS kill+relaunch: launches=%d gap=%.2fs first_pid_dead=True state=%s stall_retry=%s"
                % (len(atts), gap, st.get("state"), st.get("stall_retry")))
    finally:
        sb.cleanup_stubs()
        shutil.rmtree(sb.root, ignore_errors=True)


def test_bounded_retries_then_hold(worker_path, tools_src):
    sb = Sandbox(worker_path, tools_src, "t2")
    key = "20261227-999992-stalltest-t2__a1"
    sb.write_stub_cfg(hang_attempts=99, ok_rc=0)
    sb.write_worker_cfg()
    sb.add_brief(key)
    sb.seed_session(key)
    W = sb.load_worker()
    try:
        def cond():
            return sb.state_of(key).get("state") in ("held", "failed") or len(sb.attempts_list()) > 1 + MAX_RETRIES + 1

        stop_reason = drive_loop(W, cond, timeout_s=STALL_TIMEOUT_S * (MAX_RETRIES + 1) + 14.0)
        atts = sb.attempts_list()
        st = sb.state_of(key)
        log = logs_text(sb)
        if st.get("state") != "held":
            raise AssertionError(
                "after %d launches the job is not held: state=%r launches=%d stop=%s (log tail: %r)"
                % (MAX_RETRIES + 1, st.get("state"), len(atts), stop_reason, log[-400:]))
        if len(atts) != 1 + MAX_RETRIES:
            raise AssertionError("expected %d launches (1 + %d retries), got %d"
                                 % (1 + MAX_RETRIES, MAX_RETRIES, len(atts)))
        for a in atts:
            if pid_alive(a["pid"]):
                raise AssertionError("stuck child pid %s still alive after hold" % a["pid"])
        inbox_brief = sb.inbox / (key + ".md")
        if not inbox_brief.is_file():
            raise AssertionError("brief was not put back in the inbox on hold")
        if "STALL-HOLD" not in log:
            raise AssertionError("worker log has no STALL-HOLD line (log tail: %r)" % log[-400:])
        # no endless relaunch after the hold
        time.sleep(1.5)
        if len(sb.attempts_list()) != 1 + MAX_RETRIES:
            raise AssertionError("worker kept relaunching after hold: launches=%d" % len(sb.attempts_list()))
        return ("PASS hold: launches=%d state=%s retry_after_set=%s brief_requeued=True"
                % (len(atts), st.get("state"), bool(st.get("retry_after"))))
    finally:
        sb.cleanup_stubs()
        shutil.rmtree(sb.root, ignore_errors=True)


def test_first_reply_not_killed(worker_path, tools_src):
    """A quiet job that already had a model reply (long tool call) is NOT killed even past the timeout."""
    sb = Sandbox(worker_path, tools_src, "t3")
    key = "20261227-999993-stalltest-t3__a1"
    sb.write_stub_cfg(hang_attempts=99, ok_rc=0)
    sb.write_worker_cfg()
    sb.add_brief(key)
    sb.seed_session(key, assistant=True)
    W = sb.load_worker()
    try:
        def cond():
            return len(sb.attempts_list()) > 1 or sb.state_of(key).get("state") in ("held", "parked", "failed")

        stop_reason = drive_loop(W, cond, timeout_s=STALL_TIMEOUT_S * 2.2 + 2.0)
        atts = sb.attempts_list()
        st = sb.state_of(key)
        log = logs_text(sb)
        if len(atts) != 1:
            raise AssertionError("quiet job with a reply was killed/relaunched: launches=%d stop=%s" % (len(atts), stop_reason))
        if not pid_alive(atts[0]["pid"]):
            raise AssertionError("quiet job with a reply was killed")
        if st.get("state") != "running":
            raise AssertionError("state changed for quiet job with reply: %r" % st.get("state"))
        if "STALL-RETRY" in log or "STALL-ADOPTED" in log:
            raise AssertionError("stall action logged for a job with a model reply: %r" % log[-300:])
        return "PASS first-reply gate: launches=1 state=running quiet job not killed"
    finally:
        sb.cleanup_stubs()
        shutil.rmtree(sb.root, ignore_errors=True)


def test_hold_cycles_then_park(worker_path, tools_src):
    """More than one hold cycle: cycle 1 = held + brief requeued, cycle 2 = parked for good (no requeue)."""
    sb = Sandbox(worker_path, tools_src, "t4")
    key = "20261227-999994-stalltest-t4__a1"
    sb.write_stub_cfg(hang_attempts=99, ok_rc=0)
    sb.write_worker_cfg(backoff=1.0, max_holds=2)
    sb.add_brief(key)
    sb.seed_session(key)
    W = sb.load_worker()
    try:
        def cond():
            return sb.state_of(key).get("state") == "parked" or len(sb.attempts_list()) > 2 * (1 + MAX_RETRIES) + 1

        stop_reason = drive_loop(W, cond, timeout_s=STALL_TIMEOUT_S * 2 * (MAX_RETRIES + 1) + 40.0)
        atts = sb.attempts_list()
        st = sb.state_of(key)
        log = logs_text(sb)
        want = 2 * (1 + MAX_RETRIES)
        if st.get("state") != "parked":
            raise AssertionError("job did not reach terminal parked after 2 hold cycles: state=%r launches=%d stop=%s (log tail: %r)"
                                 % (st.get("state"), len(atts), stop_reason, log[-500:]))
        if len(atts) != want:
            raise AssertionError("expected %d launches across 2 hold cycles, got %d" % (want, len(atts)))
        for a in atts:
            if pid_alive(a["pid"]):
                raise AssertionError("stuck child pid %s still alive after park" % a["pid"])
        if (sb.inbox / (key + ".md")).exists():
            raise AssertionError("brief was requeued after terminal park")
        if "STALL-PARK" not in log:
            raise AssertionError("worker log has no STALL-PARK line (log tail: %r)" % log[-400:])
        if int(st.get("stall_cycles") or 0) != 2:
            raise AssertionError("state stall_cycles != 2: %r" % st.get("stall_cycles"))
        time.sleep(1.5)
        if len(sb.attempts_list()) != want:
            raise AssertionError("worker relaunched after park: launches=%d" % len(sb.attempts_list()))
        return "PASS hold cycles: launches=%d state=parked stall_cycles=2 brief_requeued=False" % len(atts)
    finally:
        sb.cleanup_stubs()
        shutil.rmtree(sb.root, ignore_errors=True)


def test_adopted_stall_killed_requeued(worker_path, tools_src):
    """A stalled job inherited after a worker restart gets killed and its brief is put back in the inbox."""
    import subprocess as _sp
    sb = Sandbox(worker_path, tools_src, "t5")
    key = "20261227-999995-stalltest-t5__a1"
    sb.write_stub_cfg(hang_attempts=99, ok_rc=0)
    sb.write_worker_cfg(backoff=600)
    jobs_dir = sb.jobs / key
    (jobs_dir / "work").mkdir(parents=True, exist_ok=True)
    brief = jobs_dir / "brief.md"
    brief.write_text("title: adopted stall test\ndifficulty: easy\n# adopted\n", encoding="utf-8")
    old_ts = time.time() - 500
    os.utime(brief, (old_ts, old_ts))
    sb.seed_session(key)
    env = dict(os.environ)
    env["STALL_STUB_CFG"] = sb.stub_cfg.as_posix()
    p = _sp.Popen([sys.executable, sb.stub.as_posix()], stdout=_sp.DEVNULL, stderr=_sp.DEVNULL, env=env)
    try:
        time.sleep(0.6)
        (sb.state / (key + ".json")).write_text(json.dumps({
            "state": "running", "pid": p.pid, "started": old_ts, "profile": "hermes-slave",
            "cmd": [], "cwd": str(jobs_dir / "work")}), encoding="utf-8")
        W = sb.load_worker()
        def cond():
            return sb.state_of(key).get("state") in ("held", "parked") and not pid_alive(p.pid)

        stop_reason = drive_loop(W, cond, timeout_s=STALL_TIMEOUT_S + 8.0)
        st = sb.state_of(key)
        log = logs_text(sb)
        if pid_alive(p.pid):
            raise AssertionError("adopted stalled pid %s still alive after guard (stop=%s, log tail: %r)" % (p.pid, stop_reason, log[-400:]))
        if "STALL-ADOPTED" not in log:
            raise AssertionError("no STALL-ADOPTED log line (log tail: %r)" % log[-400:])
        if st.get("state") not in ("held", "parked"):
            raise AssertionError("adopted job state not held/parked: %r" % st.get("state"))
        if not (sb.inbox / (key + ".md")).exists():
            raise AssertionError("adopted stalled job brief not requeued to inbox")
        return "PASS adopted stall: pid_killed=True state=%s brief_requeued=True" % st.get("state")
    finally:
        if pid_alive(p.pid):
            kill_pid(p.pid)
        shutil.rmtree(sb.root, ignore_errors=True)


def main():
    worker_path = find_worker_path()
    tools_src = find_tools_dir(worker_path)
    print("host=%s python=%s worker=%s tools=%s stall_timeout=%.1fs max_retries=%d"
          % (os.environ.get("COMPUTERNAME") or os.uname().nodename, sys.version.split()[0],
             worker_path, tools_src, STALL_TIMEOUT_S, MAX_RETRIES))
    tests = [("test_kill_and_relaunch_to_success", test_kill_and_relaunch_to_success),
             ("test_bounded_retries_then_hold", test_bounded_retries_then_hold),
             ("test_first_reply_not_killed", test_first_reply_not_killed),
             ("test_hold_cycles_then_park", test_hold_cycles_then_park),
             ("test_adopted_stall_killed_requeued", test_adopted_stall_killed_requeued)]
    results = []
    for name, fn in tests:
        t0 = time.time()
        try:
            msg = fn(worker_path, tools_src)
            ok = True
        except Exception as e:
            msg = "FAIL %s: %s" % (name, e)
            ok = False
            traceback.print_exc()
        dt = time.time() - t0
        print("%s [%s] (%.1fs) %s" % ("PASS" if ok else "FAIL", name, dt, msg if ok else msg))
        results.append({"test": name, "ok": ok, "seconds": round(dt, 2), "detail": msg})
    passed = sum(1 for r in results if r["ok"])
    print("SUMMARY: %d/%d passed on %s" % (passed, len(results), worker_path))
    print(json.dumps({"worker": str(worker_path), "results": results}, indent=1))
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
