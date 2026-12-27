#!/usr/bin/env python3
"""Real end-to-end tests for non-elevated worker gateway + intake startup and recovery.

Windows only. Run from anywhere:
    python scripts/admin/worker-runtime/test_startup_harness.py -v

What it proves with real processes (sandbox stubs that speak the same files/HTTP as the real
Hermes gateway and device-router worker):
  1. Start-WorkerRuntime.ps1 -Mode Start launches gateway + intake from a non-elevated host and
     both children report a non-elevated token; readiness check passes (exit 0).
  2. Check is read-only and passes on a healthy sandbox.
  3. A killed gateway is detected as unhealthy (exit 1, gateway_pid_dead) and Repair restores it
     non-elevated with a new pid; readiness passes again.
  4. A killed intake with missing heartbeat is detected and Repair restores pid + fresh heartbeat.
  5. A dropped brief in inbox/ is accepted automatically (state/<name>.json accepted=true) with
     no manual step.
  6. Register-WorkerStartupTasks.ps1 plans only Limited (non-elevated) tasks and the startup VBS
     contains no runas / Verb RunAs.
  7. Live host check (NUC 2 / NUC 3 only, skipped elsewhere): the real gateway and worker on this
     machine are ready and non-elevated.
"""
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
PS1 = HERE / "Start-WorkerRuntime.ps1"
REG = HERE / "Register-WorkerStartupTasks.ps1"
VBS = HERE.parent / "startup-vbs" / "AI-device-router-worker.vbs"
IS_WIN = sys.platform == "win32"


def ps_quote(s):
    return "'" + str(s).replace("'", "''") + "'"


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def kill_pid(pid):
    subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True)


def alive(pid):
    if not pid:
        return False
    r = subprocess.run(["tasklist", "/FI", "PID eq %d" % int(pid), "/NH"], capture_output=True, text=True)
    return str(pid) in (r.stdout or "")


class Sandbox:
    def __init__(self):
        scratch = os.environ.get("TMPDIR") or None
        self.root = Path(tempfile.mkdtemp(prefix="wstart-", dir=scratch))
        self.router = self.root / "router"
        self.home = self.root / "home"
        (self.router / "inbox").mkdir(parents=True)
        (self.router / "state").mkdir(parents=True)
        self.home.mkdir(parents=True)
        self.port = free_port()
        self.pids = []

    def ps(self, mode, extra=""):
        gw_args = "@(%s)" % ",".join(ps_quote(a) for a in [
            str(HERE / "stub_gateway.py"), "--home", str(self.home), "--port", str(self.port)])
        wk_args = "@(%s)" % ",".join(ps_quote(a) for a in ["--dir", str(self.router)])
        cmd = ("& %s -Mode %s -RouterDir %s -HermesHome %s -PythonExe %s -WorkerScript %s "
               "-WorkerScriptArgs %s -GatewayLauncher %s -GatewayLauncherArgs %s "
               "-GatewayUrl %s -TimeoutSec 20 -StaleSec 60 -Json %s; exit $LASTEXITCODE") % (
            ps_quote(PS1), mode, ps_quote(self.router), ps_quote(self.home), ps_quote(sys.executable),
            ps_quote(HERE / "stub_worker.py"), wk_args, ps_quote(sys.executable), gw_args,
            ps_quote("http://127.0.0.1:%d/api/status" % self.port), extra)
        r = subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", cmd],
                           capture_output=True, text=True, timeout=120)
        out = r.stdout or ""
        m = re.search(r"\{.*\}", out, re.S)
        data = json.loads(m.group(0)) if m else None
        return r.returncode, data, out + (r.stderr or "")

    def cleanup(self):
        for f in (self.router / "worker.pid",):
            try:
                kill_pid(int(f.read_text().strip()))
            except Exception:
                pass
        for f in (self.home / "gateway.pid",):
            try:
                d = json.loads(f.read_text())
                kill_pid(int(d["pid"]))
            except Exception:
                pass
        time.sleep(0.3)
        shutil.rmtree(self.root, ignore_errors=True)


@unittest.skipUnless(IS_WIN, "Windows-only startup harness (PowerShell WScript/TokenElevation)")
class TestWorkerStartupHarness(unittest.TestCase):
    def setUp(self):
        self.sb = Sandbox()

    def tearDown(self):
        self.sb.cleanup()

    def test_01_start_non_elevated_and_ready(self):
        rc, data, log = self.sb.ps("Start")
        self.assertEqual(rc, 0, log)
        self.assertTrue(data["ok"], data)
        self.assertFalse(data["elevated"], "test host itself must be non-elevated")
        self.assertFalse(data["gateway"]["elevated"], data["gateway"])
        self.assertFalse(data["worker"]["elevated"], data["worker"])
        self.assertTrue(data["gateway"]["http"]["ok"], data["gateway"])
        self.assertTrue(any(a.startswith("started_gateway_non_elevated") for a in data["actions"]), data["actions"])
        self.assertTrue(any(a.startswith("started_worker_non_elevated") for a in data["actions"]), data["actions"])
        gw_launch = json.loads((self.sb.home / "gateway_started.json").read_text())
        wk_launch = json.loads((self.sb.router / "worker_started.json").read_text())
        self.assertIs(gw_launch["elevated"], False, "spawned gateway token must be non-elevated")
        self.assertIs(wk_launch["elevated"], False, "spawned worker token must be non-elevated")

    def test_02_check_is_readonly_and_passes(self):
        rc, data, log = self.sb.ps("Start")
        self.assertEqual(rc, 0, log)
        pid_before = data["gateway"]["pid"]
        rc, data, log = self.sb.ps("Check")
        self.assertEqual(rc, 0, log)
        self.assertTrue(data["ok"], data)
        self.assertEqual(data["actions"], [])
        self.assertEqual(data["gateway"]["pid"], pid_before, "Check must not restart anything")

    def test_03_dead_gateway_detected_and_repaired_non_elevated(self):
        rc, data, log = self.sb.ps("Start")
        self.assertEqual(rc, 0, log)
        old = data["gateway"]["pid"]
        kill_pid(old)
        time.sleep(0.8)
        rc, data, log = self.sb.ps("Check")
        self.assertEqual(rc, 1, log)
        self.assertFalse(data["gateway"]["ok"], data["gateway"])
        self.assertTrue(any(r.startswith("gateway_pid_dead") for r in data["gateway"]["reasons"]), data["gateway"])
        rc, data, log = self.sb.ps("Repair")
        self.assertEqual(rc, 0, log)
        self.assertTrue(data["ok"], data)
        self.assertNotEqual(data["gateway"]["pid"], old, "gateway must be a fresh process")
        self.assertFalse(data["gateway"]["elevated"], data["gateway"])
        self.assertTrue(any(a.startswith("started_gateway_non_elevated") for a in data["actions"]), data["actions"])
        gw_launch = json.loads((self.sb.home / "gateway_started.json").read_text())
        self.assertIs(gw_launch["elevated"], False)

    def test_04_dead_intake_detected_and_repaired(self):
        rc, data, log = self.sb.ps("Start")
        self.assertEqual(rc, 0, log)
        old = data["worker"]["pid"]
        kill_pid(old)
        (self.sb.router / "heartbeat.json").unlink(missing_ok=True)
        time.sleep(0.8)
        rc, data, log = self.sb.ps("Check")
        self.assertEqual(rc, 1, log)
        self.assertFalse(data["worker"]["ok"], data["worker"])
        reasons = " ".join(data["worker"]["reasons"])
        self.assertIn("worker_pid_dead", reasons, data["worker"])
        self.assertIn("worker_heartbeat_missing", reasons, data["worker"])
        rc, data, log = self.sb.ps("Repair")
        self.assertEqual(rc, 0, log)
        self.assertTrue(data["ok"], data)
        self.assertNotEqual(data["worker"]["pid"], old)
        self.assertFalse(data["worker"]["elevated"])
        self.assertTrue(any(a.startswith("started_worker_non_elevated") for a in data["actions"]), data["actions"])
        self.assertTrue((self.sb.router / "heartbeat.json").exists())

    def test_05_dispatched_piece_accepted_without_manual_step(self):
        rc, data, log = self.sb.ps("Start")
        self.assertEqual(rc, 0, log)
        piece = self.sb.router / "inbox" / "20261227-test-piece.md"
        piece.write_text("title: test piece\nkind: coding\n", encoding="utf-8")
        accepted = self.sb.router / "state" / "20261227-test-piece.json"
        deadline = time.time() + 12
        while time.time() < deadline and not accepted.exists():
            time.sleep(0.4)
        self.assertTrue(accepted.exists(), "the running intake must accept the dispatched piece by itself")
        payload = json.loads(accepted.read_text())
        self.assertTrue(payload["accepted"])
        self.assertFalse(piece.exists(), "accepted brief is removed from inbox")
        rc, data, log = self.sb.ps("Check")
        self.assertEqual(rc, 0, log)
        self.assertTrue(data["ok"], data)

    def test_06_register_plan_is_limited_and_vbs_is_not_elevated(self):
        cmd = "& %s -Json; exit $LASTEXITCODE" % ps_quote(REG)
        r = subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", cmd],
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        plan = json.loads(r.stdout[r.stdout.index("{"):r.stdout.rindex("}") + 1])
        self.assertEqual(len(plan["tasks"]), 2, plan)
        for t in plan["tasks"]:
            self.assertEqual(t["principal"]["runLevel"], "Limited", t)
            self.assertEqual(t["principal"]["logonType"], "Interactive", t)
            self.assertNotRegex((t["exe"] + " " + t["args"]).lower(), r"runas|verb")
        vbs_text = VBS.read_text(encoding="utf-8", errors="replace").lower()
        self.assertNotIn("runas", vbs_text)
        self.assertNotIn("verb runas", vbs_text)
        self.assertIn("worker-startup.ps1", vbs_text)
        self.assertIsInstance(plan["legacyElevatedTasks"], list)


@unittest.skipUnless(IS_WIN, "Windows-only live host check")
class TestLiveHostReadiness(unittest.TestCase):
    def test_07_live_worker_and_gateway_ready_non_elevated(self):
        router = Path(r"C:\AI\device-router")
        home = Path(r"C:\hermes\home")
        if not (router / "worker.pid").exists() or not (home / "gateway_state.json").exists():
            self.skipTest("not a live device-router worker host")
        cmd = "& %s -Mode Check -RouterDir %s -HermesHome %s -Json; exit $LASTEXITCODE" % (
            ps_quote(PS1), ps_quote(router), ps_quote(home))
        r = subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", cmd],
                           capture_output=True, text=True, timeout=60)
        m = re.search(r"\{.*\}", r.stdout or "", re.S)
        self.assertTrue(m, r.stdout + r.stderr)
        data = json.loads(m.group(0))
        self.assertEqual(r.returncode, 0, data)
        self.assertTrue(data["gateway"]["ok"], data["gateway"])
        self.assertTrue(data["worker"]["ok"], data["worker"])
        self.assertIs(data["gateway"]["elevated"], False, "live gateway must be non-elevated")
        self.assertIs(data["worker"]["elevated"], False, "live worker must be non-elevated")


if __name__ == "__main__":
    unittest.main(verbosity=2)
