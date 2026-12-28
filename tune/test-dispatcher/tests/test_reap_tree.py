#!/usr/bin/env python
"""Regression test: a finished job's child (and grandchild) process is gone.

Root cause fixed here: worker.py polled only the job's parent process and never killed the rest of its
process tree, so python children piled up after every job (NUC3 RAM leak). The fix adds proc_tree.py
(per-job Windows Job Object with KILL_ON_JOB_CLOSE + taskkill /T /F + job-folder sweep) and wires it
into worker.py (start_job, job end on every exit path, adopted jobs) and dispatcher.py (DONE path).

Cases:
  1. old behavior reproduces the leak: parent exits 0, child python stays alive (no cleanup);
  2. Job Object: parent exits 0, child alive, tree.terminate() -> child dead;
  3. fallback sweep: orphan python whose command line names the job folder is killed;
  4. worker.start_job attaches a Job Object; worker.job_exit_cleanup kills the child;
  5. dispatcher.cleanup_job_tree (local) kills an orphan by job folder, and collect() calls it.

Plain python, temp dirs only. Run:  python tune/test-dispatcher/tests/test_reap_tree.py
"""
import importlib.util
import inspect
import os
import shutil
import sys
import tempfile
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
DISP_DIR = HERE.parent
sys.path.insert(0, str(DISP_DIR))
import proc_tree  # noqa: E402
import worker as W  # noqa: E402
import dispatcher as D  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="reaptree-"))
CHILD = r"""
import sys, time
time.sleep(float(sys.argv[1]) if len(sys.argv) > 1 else 120)
"""
PARENT = r"""
import json, subprocess, sys, time
from pathlib import Path
child_script, pidfile, jobdir = sys.argv[1], sys.argv[2], sys.argv[3]
p = subprocess.Popen([sys.executable, child_script, "120", jobdir], cwd=jobdir,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     creationflags=0x08000000 | 0x00000200)
Path(pidfile).write_text(str(p.pid), encoding="utf-8")
"""
FAKE_HERMES = r"""
import json, subprocess, sys, time
from pathlib import Path
child_script, pidfile, jobdir = sys.argv[1], sys.argv[2], sys.argv[3]
p = subprocess.Popen([sys.executable, child_script, "120", jobdir], cwd=jobdir,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     creationflags=0x08000000 | 0x00000200)
Path(pidfile).write_text(json.dumps({"child": p.pid}), encoding="utf-8")
time.sleep(0.2)
"""


def wait_until(fn, timeout=10.0, step=0.1):
    end = time.time() + timeout
    while time.time() < end:
        if fn():
            return True
        time.sleep(step)
    return bool(fn())


def wait_file(p, timeout=10.0):
    return wait_until(lambda: Path(p).is_file() and Path(p).read_text(encoding="utf-8").strip(), timeout)


def read_pid(p):
    t = Path(p).read_text(encoding="utf-8").strip()
    try:
        return int(t)
    except ValueError:
        return int(__import__("json").loads(t)["child"])


def mkjob(name):
    d = TMP / name
    if d.exists():
        shutil.rmtree(d, ignore_errors=True)
    d.mkdir(parents=True)
    (d / "child.py").write_text(CHILD, encoding="utf-8")
    (d / "parent.py").write_text(PARENT, encoding="utf-8")
    (d / "fake_hermes.py").write_text(FAKE_HERMES, encoding="utf-8")
    return d


def kill_child(pid):
    try:
        proc_tree.cleanup_job_tree(pid, tree=proc_tree.ProcessTree(pid, None, ""))
    except Exception:
        pass


def test_01_old_behavior_leaks():
    """Without the fix (plain Popen, no Job Object), the child survives its parent exiting 0."""
    d = mkjob("t1")
    pidf = d / "child.pid"
    p = __import__("subprocess").Popen([sys.executable, str(d / "parent.py"), str(d / "child.py"),
                                         str(pidf), str(d)], cwd=str(d),
                                        creationflags=0x08000000 | 0x00000200)
    assert p.wait(timeout=15) == 0, "parent did not exit 0"
    assert wait_file(pidf), "parent did not write the child pid"
    child = read_pid(pidf)
    try:
        time.sleep(0.5)
        assert proc_tree.pid_alive(child), "expected old-behavior leak: child should be alive after parent exit"
    finally:
        kill_child(child)
    assert wait_until(lambda: not proc_tree.pid_alive(child), 5), "cleanup did not kill the leaked child"
    (d / "parent.py").unlink()


def test_02_job_object_kills_child_after_parent_exit():
    """FIX: Job Object terminates the whole tree after the parent has already exited."""
    d = mkjob("t2")
    pidf = d / "child.pid"
    p = __import__("subprocess").Popen([sys.executable, str(d / "parent.py"), str(d / "child.py"),
                                         str(pidf), str(d)], cwd=str(d),
                                        creationflags=proc_tree.prepare_flags(0x08000000 | 0x00000200))
    tree = proc_tree.attach(p, str(d))
    assert tree.has_job_object, "Job Object should be available on Windows"
    assert p.wait(timeout=15) == 0, "parent did not exit 0"
    assert wait_file(pidf), "parent did not write the child pid"
    child = read_pid(pidf)
    try:
        assert proc_tree.pid_alive(child), "child should still be alive before the tree kill"
        res = tree.terminate()
        assert res.get("job_object") is True
    finally:
        kill_child(child)
    assert wait_until(lambda: not proc_tree.pid_alive(child), 5), "Job Object did not kill the child"


def test_03_fallback_sweep_kills_orphan_by_job_dir():
    """FIX fallback: sweep kills an orphan python whose command line names the job folder."""
    d = mkjob("t3")
    orphan = __import__("subprocess").Popen([sys.executable, str(d / "child.py"), "120", str(d)],
                                             cwd=str(d), stdout=__import__("subprocess").DEVNULL,
                                             stderr=__import__("subprocess").DEVNULL,
                                             creationflags=0x08000000 | 0x00000200)
    try:
        time.sleep(0.3)
        assert proc_tree.pid_alive(orphan.pid), "orphan did not start"
        proc_tree.cleanup_job_tree(0, job_dir=str(d))
        assert wait_until(lambda: not proc_tree.pid_alive(orphan.pid), 5), "sweep did not kill the orphan"
    finally:
        try:
            orphan.kill()
        except Exception:
            pass


def test_04_worker_start_job_and_exit_cleanup():
    """FIX wiring: worker.start_job attaches a Job Object and job_exit_cleanup kills the child."""
    d = mkjob("t4")
    # job folder layout expected by the worker: <JOBS>/<key>/{brief.md,work}
    key = "20261228-000000-test-reap"
    job = d / "jobs" / key
    (job / "work").mkdir(parents=True)
    inbox = d / "inbox"; inbox.mkdir()
    state = d / "state"; state.mkdir()
    brief = inbox / (key + ".md")
    brief.write_text("title: reap test\nkind: coding\ndifficulty: easy\n", encoding="utf-8")
    child_script = job / "child.py"
    child_script.write_text(CHILD, encoding="utf-8")
    fake = job / "fake_hermes.py"
    fake.write_text(FAKE_HERMES, encoding="utf-8")
    pidf = job / "child.json"
    saved = {k: getattr(W, k) for k in ("BASE", "INBOX", "STATE", "JOBS", "CFG", "LOG", "JOBS")}
    saved.update({k: getattr(W, k) for k in ("build_hermes_cmd", "resolve_job_profile", "scar_busy",
                                             "schedule_job_title", "init_heartbeat")})
    orig_log = W.log
    logs = []
    try:
        W.BASE = d
        W.INBOX = inbox
        W.STATE = state
        W.JOBS = d / "jobs"
        W.CFG = d / "worker.json"
        W.LOG = d / "worker.log"
        W.log = lambda m: logs.append(str(m))
        W.build_hermes_cmd = lambda cfg, text, jd: [sys.executable, str(fake), str(child_script),
                                                    str(pidf), str(jd)]
        W.resolve_job_profile = lambda cfg: "hermes-tune"
        W.scar_busy = lambda cfg: False
        W.schedule_job_title = lambda *a, **k: None
        W.init_heartbeat = lambda *a, **k: None
        ok = W.start_job(key, brief, {})
        assert ok is True, "start_job returned %r: %s" % (ok, logs[-3:])
        p = W.RUNNING[key]
        tree = W.RUNNING_TREE.get(key)
        assert tree is not None and tree.has_job_object, "start_job did not attach a Job Object"
        assert p.wait(timeout=15) == 0, "fake job parent did not exit 0"
        assert wait_file(pidf), "fake job did not write the child pid"
        child = read_pid(pidf)
        try:
            assert proc_tree.pid_alive(child), "child should be alive when the parent exits"
            W.job_exit_cleanup(key, "exit=0")
        finally:
            kill_child(child)
        assert wait_until(lambda: not proc_tree.pid_alive(child), 5), "worker cleanup left the child alive"
        assert key not in W.RUNNING_TREE
        assert any("TREE-CLEAN" in m for m in logs), "no TREE-CLEAN log line"
    finally:
        W.RUNNING.pop(key, None)
        W.RUNNING_TREE.pop(key, None)
        W.RUNNING_META.pop(key, None)
        W.log = orig_log
        for k, v in saved.items():
            setattr(W, k, v)


def test_05_dispatcher_cleanup_local_and_wiring():
    """FIX dispatcher DONE path: cleanup_job_tree is called and kills a local orphan by job folder."""
    d = mkjob("t5")
    key = "20261228-000000-test-done"
    jd = d / "jobs-local" / key
    (jd / "work").mkdir(parents=True)
    child_script = jd / "child.py"
    child_script.write_text(CHILD, encoding="utf-8")
    orphan = __import__("subprocess").Popen([sys.executable, str(child_script), "120", str(jd)],
                                             cwd=str(jd), stdout=__import__("subprocess").DEVNULL,
                                             stderr=__import__("subprocess").DEVNULL,
                                             creationflags=0x08000000 | 0x00000200)
    orig_jobs, orig_log = D.JOBS_LOCAL, D.log
    logs = []
    try:
        D.JOBS_LOCAL = d / "jobs-local"
        D.log = lambda m: logs.append(str(m))
        time.sleep(0.3)
        assert proc_tree.pid_alive(orphan.pid), "orphan did not start"
        res = D.cleanup_job_tree({"local": True}, 0, key)
        assert res and "error" not in res, "cleanup_job_tree failed: %r" % (res,)
        assert wait_until(lambda: not proc_tree.pid_alive(orphan.pid), 5), "dispatcher cleanup left the orphan alive"
        assert any("TREE-CLEAN" in m for m in logs), "no TREE-CLEAN log line"
    finally:
        D.JOBS_LOCAL, D.log = orig_jobs, orig_log
        try:
            orphan.kill()
        except Exception:
            pass
    src = inspect.getsource(D.D.collect)
    assert "cleanup_job_tree(" in src, "dispatcher DONE path does not call cleanup_job_tree"
    wsrc = inspect.getsource(W.loop)
    assert "job_exit_cleanup(key" in wsrc, "worker loop does not call job_exit_cleanup on exit"


CASES = [
    ("old behavior leaks (fails on old code)", test_01_old_behavior_leaks),
    ("job object kills child after parent exit", test_02_job_object_kills_child_after_parent_exit),
    ("fallback sweep kills orphan by job dir", test_03_fallback_sweep_kills_orphan_by_job_dir),
    ("worker start_job + job_exit_cleanup", test_04_worker_start_job_and_exit_cleanup),
    ("dispatcher DONE cleanup + wiring", test_05_dispatcher_cleanup_local_and_wiring),
]


def main():
    passed = failed = 0
    for name, fn in CASES:
        try:
            fn()
            print("PASS  " + name)
            passed += 1
        except Exception:
            print("FAIL  " + name)
            traceback.print_exc()
            failed += 1
    try:
        shutil.rmtree(TMP, ignore_errors=True)
    except Exception:
        pass
    print("%d/%d passed" % (passed, passed + failed))
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
