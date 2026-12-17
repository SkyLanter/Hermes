#!/usr/bin/env python
"""Batch C3 tests: F3-3 slave jobs (job_profile config, refuse empty/default, --print-cmd dry run)
and F3-5 dispatcher supervision (startup sha line, heartbeat + tick timing, cheap worker report,
<=15 s slow-call cap, async Slack, dispatcher-health.py, supervise-test-dispatcher.ps1 -DryRun).

Plain python, no test framework, no live paths, no job launches, no real Slack sends.
Run:
  C:\\Users\\skyla\\AppData\\Local\\Programs\\Python\\Python314\\python.exe C:\\AI\\shared\\hermes-tuning\\repo\\tune\\test-dispatcher\\tests\\test_batch_c3.py
"""
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
DISP_DIR = HERE.parent
TUNE_DIR = DISP_DIR.parent
TOOLS = TUNE_DIR / "tools"
sys.path.insert(0, str(DISP_DIR))
import dispatcher as D  # noqa: E402
import worker as W  # noqa: E402

LOGS = []
D.log = lambda m: LOGS.append(str(m))
TMP = Path(tempfile.mkdtemp(prefix="c3test-"))
PY = sys.executable


def _no_popen(*a, **k):
    raise AssertionError("Popen must not be called by a dry run / refused start")


# ---- F3-3 worker profile config -----------------------------------------------------------------------------
def test_resolve_job_profile_accepts_named_profiles():
    assert W.resolve_job_profile({"job_profile": "hermes-tune"}) == "hermes-tune"
    assert W.resolve_job_profile({"job_profile": "  hermes-slave  "}) == "hermes-slave"


def test_resolve_job_profile_refuses_empty_or_default():
    bad = [{}, {"job_profile": ""}, {"job_profile": "   "}, {"job_profile": None},
           {"job_profile": "default"}, {"job_profile": "DEFAULT"}, {"job_profile": "bad name"}, {"job_profile": "-p"}]
    for cfg in bad:
        try:
            W.resolve_job_profile(cfg)
        except ValueError:
            continue
        raise AssertionError(f"config accepted: {cfg!r}")


def test_build_hermes_cmd_always_passes_profile():
    cfg = {"hermes_cmd": ["hermes.exe"], "hermes_home": r"C:\hermes\home", "job_profile": "hermes-tune",
           # [B7d] reconciled worker (R1-B B4/B4b) classifies the brief via jobtypes.py from tools_dir
           "tools_dir": str(TUNE_DIR / "tools-b")}
    cmd = W.build_hermes_cmd(cfg, "difficulty: hard\nsome brief", TMP / "job1")
    assert cmd[:4] == ["hermes.exe", "-p", "hermes-tune", "-z"], cmd[:4]
    # [B7d] reconciled worker (R1-B B4) appends -t/-s trim args AFTER --usage-file, so check by value
    assert "--usage-file" in cmd and cmd[cmd.index("--usage-file") + 1].endswith("usage.json"), cmd
    cfg2 = dict(cfg, job_profile="hermes-slave")
    cmd2 = W.build_hermes_cmd(cfg2, "difficulty: easy\nbrief", TMP / "job2")
    assert cmd2[:4] == ["hermes.exe", "-p", "hermes-slave", "-z"], cmd2[:4]


def test_test_worker_config_keeps_hermes_tune():
    cfg = json.loads((DISP_DIR / "worker.json").read_text(encoding="utf-8"))
    assert cfg.get("job_profile") == "hermes-tune", cfg
    assert cfg.get("hermes_cmd") and cfg.get("hermes_home") == r"C:\hermes\home"


def test_proposed_live_config_is_hermes_slave():
    p = TUNE_DIR / "proposed-live" / "slave-jobs" / "worker.json"
    if not p.exists():
        return  # deployed copy without the repo proposal tree
    cfg = json.loads(p.read_text(encoding="utf-8"))
    assert cfg.get("job_profile") == "hermes-slave", cfg
    assert (p.parent / "worker.py.patch").exists()
    readme = (p.parent / "README.md").read_text(encoding="utf-8").lower()
    assert "backup" in readme and "rollback" in readme


def test_print_cmd_dry_run_test_and_live_configs():
    brief = TMP / "20261216-999999-c3-dryrun-key.md"
    brief.write_text("title: c3 dry run\ndifficulty: hard\n# nothing\n", encoding="utf-8")
    key = brief.stem
    before = (W.JOBS / key).exists()
    # [B7d] reconciled worker needs jobtypes.py: point the documented test override at the repo copy
    cenv = dict(os.environ, HERMES_JOBTYPES_DIR=str(TUNE_DIR / "tools-b"))
    p = subprocess.run([PY, str(DISP_DIR / "worker.py"), "--print-cmd", str(brief),
                        "--config", str(DISP_DIR / "worker.json")], capture_output=True, text=True, timeout=30, env=cenv)
    assert p.returncode == 0, p.stderr
    d = json.loads(p.stdout)
    assert d["dry_run"] is True and d["job_profile"] == "hermes-tune"
    assert "-p" in d["argv"] and d["argv"][d["argv"].index("-p") + 1] == "hermes-tune"
    assert d["argv"][0].lower().endswith("hermes.exe")
    assert not (W.JOBS / key).exists() and before is False, "dry run must not create a job folder"
    assert not brief.with_name(brief.name + ".moved").exists()
    live_cfg = TUNE_DIR / "proposed-live" / "slave-jobs" / "worker.json"
    if live_cfg.exists():
        p2 = subprocess.run([PY, str(DISP_DIR / "worker.py"), "--print-cmd", str(brief),
                             "--config", str(live_cfg)], capture_output=True, text=True, timeout=30, env=cenv)
        assert p2.returncode == 0, p2.stderr
        d2 = json.loads(p2.stdout)
        assert d2["job_profile"] == "hermes-slave"
        assert d2["argv"][d2["argv"].index("-p") + 1] == "hermes-slave"
    # empty profile config must be refused (exit 1, no argv)
    badcfg = TMP / "worker-no-profile.json"
    badcfg.write_text(json.dumps({"hermes_cmd": ["hermes.exe"], "hermes_home": r"C:\hermes\home"}), encoding="utf-8")
    p3 = subprocess.run([PY, str(DISP_DIR / "worker.py"), "--print-cmd", str(brief),
                         "--config", str(badcfg)], capture_output=True, text=True, timeout=30)
    assert p3.returncode == 1, (p3.returncode, p3.stdout, p3.stderr)
    d3 = json.loads(p3.stdout)
    assert "job_profile is required" in d3.get("error", "")
    # easy briefs also always get -p <profile> (never the default profile)
    easy = TMP / "20261216-999996-c3-dryrun-easy.md"
    easy.write_text("title: easy c3 dry run\ndifficulty: easy\n# just text\n", encoding="utf-8")
    p4 = subprocess.run([PY, str(DISP_DIR / "worker.py"), "--print-cmd", str(easy),
                         "--config", str(DISP_DIR / "worker.json")], capture_output=True, text=True, timeout=30, env=cenv)
    assert p4.returncode == 0, p4.stderr
    d4 = json.loads(p4.stdout)
    assert d4["difficulty"] == "easy" and d4["job_profile"] == "hermes-tune"
    assert d4["argv"][1:4] == ["-p", "hermes-tune", "-z"], d4["argv"][:4]


def test_worker_loop_refuses_new_starts_without_profile_and_keeps_brief():
    tmp = TMP / "looprefuse"
    for d in ("inbox", "state", "writer"):
        (tmp / d).mkdir(parents=True, exist_ok=True)
    brief = tmp / "inbox" / "20261216-999997-c3-loop-refuse.md"
    brief.write_text("difficulty: easy\nbrief\n", encoding="utf-8")
    (tmp / "worker.json").write_text(json.dumps({"hermes_cmd": ["hermes.exe"], "hermes_home": str(tmp)}), encoding="utf-8")
    old = (W.BASE, W.INBOX, W.STATE, W.WRITER, W.JOBS, W.SHARED, W.LOG, W.CFG, W.log, W.time.sleep)
    logs = []

    def fake_sleep(_s):
        raise SystemExit(0)

    try:
        W.BASE, W.INBOX, W.STATE, W.WRITER = tmp, tmp / "inbox", tmp / "state", tmp / "writer"
        W.JOBS, W.SHARED, W.LOG, W.CFG = tmp / "jobs", tmp / "shared", tmp / "worker.log", tmp / "worker.json"
        W.log = lambda m: logs.append(str(m))
        W.time.sleep = fake_sleep
        try:
            W.loop()
        except SystemExit:
            pass
    finally:
        (W.BASE, W.INBOX, W.STATE, W.WRITER, W.JOBS, W.SHARED, W.LOG, W.CFG, W.log, W.time.sleep) = old
    assert any("CONFIG-FAIL" in m and "job_profile is required" in m for m in logs), logs[:5]
    assert brief.exists(), "brief must stay queued when job_profile is missing"
    assert not list((tmp / "state").glob("*.json")), "no job state may be created"


def test_worker_loop_keeps_brief_when_start_job_refuses_profile():
    tmp = TMP / "looprace"
    for d in ("inbox", "state", "writer"):
        (tmp / d).mkdir(parents=True, exist_ok=True)
    brief = tmp / "inbox" / "20261216-999995-c3-loop-race.md"
    brief.write_text("difficulty: easy\nbrief\n", encoding="utf-8")
    (tmp / "worker.json").write_text(json.dumps({"hermes_cmd": ["hermes.exe"], "job_profile": "hermes-tune", "hermes_home": str(tmp)}), encoding="utf-8")
    old = (W.BASE, W.INBOX, W.STATE, W.WRITER, W.JOBS, W.SHARED, W.LOG, W.CFG, W.log, W.time.sleep, W.start_job)
    logs = []

    def fake_sleep(_s):
        raise SystemExit(0)

    def refuse_start(*a, **k):
        raise ValueError("job_profile is required in worker config; refusing to fall back to the default profile")

    try:
        W.BASE, W.INBOX, W.STATE, W.WRITER = tmp, tmp / "inbox", tmp / "state", tmp / "writer"
        W.JOBS, W.SHARED, W.LOG, W.CFG = tmp / "jobs", tmp / "shared", tmp / "worker.log", tmp / "worker.json"
        W.log = lambda m: logs.append(str(m))
        W.time.sleep = fake_sleep
        W.start_job = refuse_start
        try:
            W.loop()
        except SystemExit:
            pass
    finally:
        (W.BASE, W.INBOX, W.STATE, W.WRITER, W.JOBS, W.SHARED, W.LOG, W.CFG, W.log, W.time.sleep, W.start_job) = old
    assert any("CONFIG-FAIL" in m and "brief stays queued" in m for m in logs), logs[:6]
    assert brief.exists(), "brief must stay queued after a ValueError profile refusal"
    assert not list((tmp / "state").glob("*.json")), "no failed state may be written for a profile refusal"


def test_worker_config_docstring_and_loop_guard():
    src = (DISP_DIR / "worker.py").read_text(encoding="utf-8")
    assert 'cfg_ok and not (BASE / "WORKER-STOP")' in src
    assert "CONFIG-FAIL" in src and "CONFIG-OK job_profile restored" in src
    assert "brief stays queued" in src


def test_start_job_refuses_empty_profile_before_moving_brief():
    tmp = TMP / "startjob"
    (tmp / "inbox").mkdir(parents=True, exist_ok=True)
    (tmp / "state").mkdir(parents=True, exist_ok=True)
    brief = tmp / "inbox" / "20261216-999998-c3-start-refuse.md"
    brief.write_text("difficulty: easy\nbrief body\n", encoding="utf-8")
    old = (W.JOBS, W.STATE, W.INBOX, W.WRITER, W.LOG, W.subprocess.Popen)
    try:
        W.JOBS, W.STATE, W.INBOX, W.WRITER, W.LOG = tmp / "jobs", tmp / "state", tmp / "inbox", tmp / "writer", tmp / "worker.log"
        W.subprocess.Popen = _no_popen
        for cfg in ({"hermes_cmd": ["hermes.exe"], "hermes_home": str(tmp)}, {"hermes_cmd": ["hermes.exe"], "job_profile": "default"}):
            try:
                W.start_job(brief.stem, brief, cfg)
            except ValueError:
                pass
            else:
                raise AssertionError("start_job accepted a bad job_profile")
            assert brief.exists(), "brief must not be moved when profile config is refused"
            assert not (tmp / "jobs" / brief.stem).exists()
            assert not (tmp / "state" / (brief.stem + ".json")).exists()
    finally:
        W.JOBS, W.STATE, W.INBOX, W.WRITER, W.LOG, W.subprocess.Popen = old


# ---- F3-5 cheap worker report -------------------------------------------------------------------------------
def test_session_activity_reads_sessions_only_no_messages_table():
    home = TMP / "home_fake"
    (home / "profiles" / "hermes-tune").mkdir(parents=True, exist_ok=True)
    db = home / "profiles" / "hermes-tune" / "state.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE sessions (id text, cwd text, started_at real, last_activity_at real)")
    con.execute("INSERT INTO sessions VALUES ('s1', ?, 1.0, 1234.5)", (str(TMP / "jobs-local" / "KEY-C3-1" / "work"),))
    con.execute("INSERT INTO sessions VALUES ('s2', ?, 1.0, 999.0)", (str(TMP / "jobs-local" / "OTHER" / "work"),))
    con.commit()
    con.close()
    assert W.session_activity("KEY-C3-1", str(home)) == 1234.5


def test_report_skips_db_and_disk_activity_for_finished_jobs():
    tmp = TMP / "rep"
    (tmp / "state").mkdir(parents=True, exist_ok=True)
    (tmp / "inbox").mkdir(parents=True, exist_ok=True)
    (tmp / "jobs").mkdir(parents=True, exist_ok=True)
    now = time.time()
    (tmp / "state" / "old-done.json").write_text(json.dumps(
        {"state": "done", "exit": 0, "started": now - 100, "ended": now - 10, "pid": 999999, "worker_pid": 1}), encoding="utf-8")
    (tmp / "worker.json").write_text(json.dumps({"hermes_home": str(TMP / "nohome")}), encoding="utf-8")
    old = (W.STATE, W.JOBS, W.INBOX, W.CFG, W.BASE, W.activity_all, W.child_write_state)
    calls = {"act": 0, "cw": 0}
    try:
        W.STATE, W.JOBS, W.INBOX, W.CFG, W.BASE = tmp / "state", tmp / "jobs", tmp / "inbox", tmp / "worker.json", tmp
        def _act(*a, **k):
            calls["act"] += 1
            return time.time()
        def _cw(*a, **k):
            calls["cw"] += 1
            return False, 0.0
        W.activity_all, W.child_write_state = _act, _cw
        t0 = time.time()
        rep = W.report()
        dt = time.time() - t0
    finally:
        W.STATE, W.JOBS, W.INBOX, W.CFG, W.BASE, W.activity_all, W.child_write_state = old
    j = rep["jobs"]["old-done"]
    assert j["state"] == "done" and j["last_activity"] == now - 10, j
    assert calls["act"] == 0 and calls["cw"] == 0, calls
    assert dt < 2.0, dt


def test_worker_report_real_test_copy_is_cheap():
    t0 = time.time()
    p = subprocess.run([PY, str(DISP_DIR / "worker.py"), "--report"], capture_output=True, text=True, timeout=120)
    dt = time.time() - t0
    assert p.returncode == 0, p.stderr[-300:]
    rep = json.loads(p.stdout)
    assert "jobs" in rep and "worker_alive" in rep
    assert dt < 5.0, f"worker report took {dt:.2f}s"


# ---- F3-5 dispatcher supervision ----------------------------------------------------------------------------
def test_sha12_and_startup_log_source():
    f = TMP / "sha.bin"
    f.write_bytes(b"hello c3")
    want = hashlib.sha256(b"hello c3").hexdigest()[:12]
    assert D.sha12(f) == want and len(want) == 12
    assert D.sha12(TMP / "missing.bin") == "missing"
    src = (DISP_DIR / "dispatcher.py").read_text(encoding="utf-8")
    assert "dispatcher_sha=%s config_sha=%s" in src
    assert "dispatcher started pid=%d dispatcher_sha=" in src


def test_write_heartbeat_fields_and_p95():
    old = (D.HEARTBEAT, D.CFGF)
    hb_path = TMP / "dispatcher-heartbeat.json"
    cfg_path = TMP / "cfg.json"
    cfg_path.write_text("{}", encoding="utf-8")
    try:
        D.HEARTBEAT, D.CFGF = hb_path, cfg_path
        D.write_heartbeat(0.1234, 7, [0.1, 0.2, 0.3])
        hb = json.loads(hb_path.read_text(encoding="utf-8"))
        for k in ("at", "last_tick", "tick_s", "ticks", "pid", "dispatcher_sha", "config_sha", "recent_tick_s"):
            assert k in hb, k
        assert hb["tick_s"] == 0.1234 and hb["ticks"] == 7 and hb["pid"] == os.getpid()
        assert hb["recent_tick_s"] == [0.1, 0.2, 0.3]
        assert hb["dispatcher_sha"] == hashlib.sha256((DISP_DIR / "dispatcher.py").read_bytes()).hexdigest()[:12]
        assert hb["config_sha"] == hashlib.sha256(b"{}").hexdigest()[:12]
        assert abs(hb["at"] - hb["last_tick"]) < 0.001
        assert D.tick_p95([1, 2, 3, 4, 5]) == 5
        assert D.tick_p95(list(range(1, 21))) == 19
        assert D.tick_p95([]) == 0
    finally:
        D.HEARTBEAT, D.CFGF = old


def test_run_clamps_timeout_to_15s_cap():
    old = D.CALL_TIMEOUT_MAX
    try:
        assert float(D.CALL_TIMEOUT_MAX) <= 15.0
        D.CALL_TIMEOUT_MAX = 0.3
        t0 = time.time()
        rc, out, err = D.run([PY, "-c", "import time; time.sleep(5)"], 30)
        dt = time.time() - t0
        assert rc == -1 and dt < 2.5, (rc, dt, err[:120])
    finally:
        D.CALL_TIMEOUT_MAX = old


def test_slack_send_is_background_and_does_not_block():
    done = threading.Event()
    calls = []
    orig_run = D.run
    orig_log = D.log

    def fake_slow_run(cmd, timeout=40, inp=None):
        calls.append((list(cmd), timeout))
        time.sleep(0.8)
        done.set()
        return 0, "", ""

    cfg = json.loads(json.dumps(D.DEFAULT_CFG))
    cfg["slack"] = {"enabled": True, "target": "slack:C0CQTK01328", "progress_min": 10, "status_min": 30}
    try:
        D.run = fake_slow_run
        D.log = lambda m: LOGS.append(str(m))
        t0 = time.time()
        D.slack(cfg, "c3 fake slow slack proof")
        dt = time.time() - t0
        assert dt < 0.2, f"slack() blocked the loop for {dt:.2f}s"
        assert done.wait(3.0), "background slack thread never ran"
        assert calls and calls[-1][0][:2] == ["hermes", "send"], calls
        assert calls[-1][1] <= 15.0
    finally:
        D.run = orig_run
        D.log = orig_log
    # disabled slack stays a no-op
    cfg["slack"]["enabled"] = False
    assert D.slack(cfg, "must not send") is None


def test_dispatcher_health_script_exit_codes():
    tool = TOOLS / "dispatcher-health.py"
    assert tool.exists(), tool
    now = time.time()
    fresh = TMP / "hb_fresh.json"
    fresh.write_text(json.dumps({"at": now, "last_tick": now, "tick_s": 0.05, "ticks": 3, "pid": 1,
                                 "recent_tick_s": [0.04, 0.05, 0.06], "dispatcher_sha": "a" * 12, "config_sha": "b" * 12}),
                     encoding="utf-8")
    p = subprocess.run([PY, str(tool), "--heartbeat", str(fresh)], capture_output=True, text=True, timeout=30)
    assert p.returncode == 0, (p.returncode, p.stdout, p.stderr)
    assert "OK" in p.stdout and "p95=" in p.stdout
    stale = TMP / "hb_stale.json"
    stale.write_text(json.dumps({"at": now - 120, "last_tick": now - 120, "tick_s": 0.05, "recent_tick_s": [0.05]}),
                     encoding="utf-8")
    p2 = subprocess.run([PY, str(tool), "--heartbeat", str(stale)], capture_output=True, text=True, timeout=30)
    assert p2.returncode == 1, (p2.returncode, p2.stdout)
    assert "STALE" in p2.stdout
    p3 = subprocess.run([PY, str(tool), "--heartbeat", str(TMP / "nope.json")], capture_output=True, text=True, timeout=30)
    assert p3.returncode == 1
    p4 = subprocess.run([PY, str(tool), "--heartbeat", str(fresh), "--json"], capture_output=True, text=True, timeout=30)
    d = json.loads(p4.stdout)
    assert d["ok"] is True and d["p95_tick_s"] == 0.06 and d["age_s"] < 60
    # malformed / wrong-shape heartbeats exit 1 with a clean STALE line (no traceback)
    for name, body in (("array", "[1,2]"), ("garbage", "{not json"), ("no_at", '{"tick_s": 0.1}')):
        bad = TMP / f"hb_bad_{name}.json"
        bad.write_text(body, encoding="utf-8")
        pb = subprocess.run([PY, str(tool), "--heartbeat", str(bad)], capture_output=True, text=True, timeout=30)
        assert pb.returncode == 1 and "STALE" in pb.stdout and "Traceback" not in pb.stderr, (name, pb.returncode, pb.stdout, pb.stderr)
    # --max-age override: 40 s old is stale at 30, fresh at 60
    mid = TMP / "hb_mid.json"
    mid.write_text(json.dumps({"at": now - 40, "last_tick": now - 40, "tick_s": 0.01, "recent_tick_s": [0.01]}), encoding="utf-8")
    pm1 = subprocess.run([PY, str(tool), "--heartbeat", str(mid), "--max-age", "30"], capture_output=True, text=True, timeout=30)
    pm2 = subprocess.run([PY, str(tool), "--heartbeat", str(mid), "--max-age", "60"], capture_output=True, text=True, timeout=30)
    assert pm1.returncode == 1 and pm2.returncode == 0, (pm1.returncode, pm2.returncode)


def test_supervisor_dry_run_reports_without_acting():
    ps1 = TOOLS / "supervise-test-dispatcher.ps1"
    assert ps1.exists(), ps1
    text = ps1.read_text(encoding="utf-8")
    assert "[switch]$DryRun" in text
    assert "hermes-tuning\\\\test-dispatcher\\\\dispatcher\\.py" in text or "hermes-tuning\\test-dispatcher\\dispatcher\\.py" in text
    assert "schtasks" not in text.lower(), "must not install a scheduled task"
    now = time.time()
    fresh = TMP / "hb_sup_fresh.json"
    fresh.write_text(json.dumps({"at": now, "last_tick": now, "tick_s": 0.01}), encoding="utf-8")
    stale = TMP / "hb_sup_stale.json"
    stale.write_text(json.dumps({"at": now - 200, "last_tick": now - 200, "tick_s": 0.01}), encoding="utf-8")
    p = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps1),
                        "-DryRun", "-Heartbeat", str(fresh)], capture_output=True, text=True, timeout=60)
    assert p.returncode == 0, (p.returncode, p.stderr)
    assert "OK age=" in p.stdout, p.stdout
    p2 = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps1),
                         "-DryRun", "-Heartbeat", str(stale)], capture_output=True, text=True, timeout=60)
    assert p2.returncode == 0, (p2.returncode, p2.stderr)
    assert "DRYRUN" in p2.stdout and "STALE" in p2.stdout and "would" in p2.stdout, p2.stdout
    assert "no process stopped" in p2.stdout.lower()
    # only real python/pythonw dispatcher processes may be selected, never hermes.exe job commands that quote the path
    assert "hermes.exe" not in p2.stdout.lower() and "--usage-file" not in p2.stdout, p2.stdout[:500]


def test_dispatcher_main_loop_logs_startup_sha_and_writes_heartbeat_each_tick():
    tmp = TMP / "mainloop"
    tmp.mkdir(parents=True, exist_ok=True)
    (tmp / "config.json").write_text("{}", encoding="utf-8")
    old = (D.BASE, D.SHARED, D.QUEUE, D.DROPPED, D.PAUSED, D.JOBS_LOCAL, D.CFGF, D.STATEF, D.LOG, D.HEARTBEAT,
           D.D, D.write_heartbeat, D.sha12, D.log, D.time.sleep)
    logs = []

    class FakeD:
        jobs = {}

        def tick(self):
            c = json.loads(json.dumps(D.DEFAULT_CFG))
            c["slack"] = {"enabled": False}
            return c

    def fake_sleep(_s):
        raise SystemExit(0)

    try:
        D.BASE, D.SHARED, D.QUEUE, D.DROPPED = tmp, tmp, tmp / "queue", tmp / "dropped"
        D.PAUSED, D.JOBS_LOCAL = tmp / "PAUSED", tmp / "jobs"
        D.CFGF, D.STATEF, D.LOG, D.HEARTBEAT = tmp / "config.json", tmp / "state.json", tmp / "dispatcher.log", tmp / "dispatcher-heartbeat.json"
        D.D = FakeD
        D.log = lambda m: logs.append(str(m))
        D.time.sleep = fake_sleep
        try:
            D.main()
        except SystemExit:
            pass
    finally:
        (D.BASE, D.SHARED, D.QUEUE, D.DROPPED, D.PAUSED, D.JOBS_LOCAL, D.CFGF, D.STATEF, D.LOG, D.HEARTBEAT,
         D.D, D.write_heartbeat, D.sha12, D.log, D.time.sleep) = old
    start = [m for m in logs if m.startswith("dispatcher started pid=")]
    assert start, logs[:5]
    want_d = hashlib.sha256((DISP_DIR / "dispatcher.py").read_bytes()).hexdigest()[:12]
    want_c = hashlib.sha256(b"{}").hexdigest()[:12]
    assert f"dispatcher_sha={want_d}" in start[0] and f"config_sha={want_c}" in start[0], start[0]
    tick_logs = [m for m in logs if m.startswith("TICK ")]
    assert tick_logs and "p95=" in tick_logs[-1], logs
    hb = json.loads((tmp / "dispatcher-heartbeat.json").read_text(encoding="utf-8"))
    assert hb["ticks"] == 1 and len(hb["recent_tick_s"]) == 1 and hb["tick_s"] >= 0, hb
    assert hb["dispatcher_sha"] == want_d and hb["config_sha"] == want_c, hb
    assert time.time() - hb["at"] < 10 and hb["last_tick"] == hb["at"]


TESTS = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]


def main():
    passed = failed = 0
    for fn in TESTS:
        try:
            fn()
            passed += 1
            print(f"ok   - {fn.__name__}")
        except Exception as e:
            failed += 1
            print(f"FAIL - {fn.__name__}: {e}")
            if not isinstance(e, AssertionError):
                traceback.print_exc()
    print(f"\n{passed}/{passed + failed} tests passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
