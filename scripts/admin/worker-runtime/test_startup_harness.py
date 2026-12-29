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
  6. Register-WorkerStartupTasks.ps1 plans only Limited (non-elevated) tasks, HermesWorkerStartup
     passes -SkipGatewayStart, and the startup VBS contains no runas / Verb RunAs and passes
     -SkipGatewayStart too.
  7. Live host check (NUC 2 / NUC 3 only, skipped elsewhere): the real gateway and worker on this
     machine are ready and non-elevated.
  8. The exact registered HermesWorkerStartup command line, run through an installed copy named
     worker-startup.ps1 with -SkipGatewayStart: worker starts, gateway is not launched, and
     gateway_repair_skipped_external_owner is recorded.
  9. With -SkipGatewayStart an externally owned gateway that comes up a few seconds late: the
     script waits for it (no launch) and still exits 0 with ok=true.
"""
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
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



def quote_arg_reference(value):
    """CommandLineToArgvW quoting reference: 2n+1 backslashes before a quote, 2n before closing quote."""
    if value is None or len(value) == 0:
        return '""'
    if not re.search(r'[\s"]', value):
        return value
    out = ['"']
    bs = 0
    for ch in value:
        if ch == "\\":
            bs += 1
        elif ch == '"':
            out.append("\\" * (2 * bs + 1) + '"')
            bs = 0
        else:
            out.append("\\" * bs + ch)
            bs = 0
    out.append("\\" * (2 * bs) + '"')
    return "".join(out)


def ps_functions_file(sandbox, ps1_path=None):
    """Write the function prelude of Start-WorkerRuntime.ps1 (everything before main) to a file
    so tests can call its functions directly without running the main body."""
    text = (ps1_path or PS1).read_text(encoding="utf-8")
    idx = text.index("$isElevated = Get-IsElevated")
    out = sandbox.root / "psfuncs.ps1"
    out.write_text(text[:idx], encoding="utf-8")
    return out


def run_ps(cmd, timeout=120):
    r = subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", cmd],
                       capture_output=True, text=True, timeout=timeout)
    return r.returncode, (r.stdout or ""), (r.stderr or "")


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
        self.procs = []

    def sandbox_args(self, timeout_sec=20):
        gw_args = "@(%s)" % ",".join(ps_quote(a) for a in [
            str(HERE / "stub_gateway.py"), "--home", str(self.home), "--port", str(self.port)])
        wk_args = "@(%s)" % ",".join(ps_quote(a) for a in ["--dir", str(self.router)])
        return ("-RouterDir %s -HermesHome %s -PythonExe %s -WorkerScript %s "
                "-WorkerScriptArgs %s -GatewayLauncher %s -GatewayLauncherArgs %s "
                "-GatewayUrl %s -TimeoutSec %d -StaleSec 60") % (
            ps_quote(self.router), ps_quote(self.home), ps_quote(sys.executable),
            ps_quote(HERE / "stub_worker.py"), wk_args, ps_quote(sys.executable), gw_args,
            ps_quote("http://127.0.0.1:%d/api/status" % self.port), timeout_sec)

    def ps(self, mode, extra=""):
        cmd = ("& %s -Mode %s %s -Json %s; exit $LASTEXITCODE") % (
            ps_quote(PS1), mode, self.sandbox_args(), extra)
        r = subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", cmd],
                           capture_output=True, text=True, timeout=120)
        out = r.stdout or ""
        m = re.search(r"\{.*\}", out, re.S)
        data = json.loads(m.group(0)) if m else None
        return r.returncode, data, out + (r.stderr or "")

    def cleanup(self):
        for p in self.procs:
            try:
                p.terminate()
                p.wait(timeout=5)
            except Exception:
                pass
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

    def register_plan(self):
        cmd = "& %s -Json; exit $LASTEXITCODE" % ps_quote(REG)
        r = subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", cmd],
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return json.loads(r.stdout[r.stdout.index("{"):r.stdout.rindex("}") + 1])

    def test_06_register_plan_is_limited_and_vbs_is_not_elevated(self):
        plan = self.register_plan()
        self.assertEqual(len(plan["tasks"]), 2, plan)
        for t in plan["tasks"]:
            self.assertEqual(t["principal"]["runLevel"], "Limited", t)
            self.assertEqual(t["principal"]["logonType"], "Interactive", t)
            self.assertNotRegex((t["exe"] + " " + t["args"]).lower(), r"runas|verb")
        worker_task = [t for t in plan["tasks"] if t["name"].endswith("WorkerStartup")][0]
        self.assertIn("-Mode Start", worker_task["args"])
        self.assertIn("-SkipGatewayStart", worker_task["args"])
        self.assertIn("-Json", worker_task["args"])
        self.assertEqual(plan["gatewayOwner"], "HermesGateway")
        vbs_text = VBS.read_text(encoding="utf-8", errors="replace").lower()
        self.assertNotIn("runas", vbs_text)
        self.assertNotIn("verb runas", vbs_text)
        self.assertIn("worker-startup.ps1", vbs_text)
        self.assertIn("-skipgatewaystart", vbs_text)
        self.assertIsInstance(plan["legacyElevatedTasks"], list)

    def test_08_registered_worker_startup_command_via_worker_startup_ps1(self):
        # Install Start-WorkerRuntime.ps1 under the name the logon task runs, then run the
        # registered HermesWorkerStartup command line (with sandbox paths appended).
        plan = self.register_plan()
        task = [t for t in plan["tasks"] if t["name"].endswith("WorkerStartup")][0]
        self.assertIn("-SkipGatewayStart", task["args"], task)
        installed = self.sb.root / "worker-startup.ps1"
        shutil.copyfile(PS1, installed)
        # The task runs worker-startup.ps1 with its default worker path (RouterDir\worker.py),
        # so point a sandbox worker.py wrapper at the stub. Scalar overrides only (no arrays).
        (self.sb.router / "worker.py").write_text(
            "import runpy, sys\n"
            "sys.argv = [sys.argv[0], '--dir', %r]\n"
            "runpy.run_path(%r, run_name='__main__')\n" % (str(self.sb.router), str(HERE / "stub_worker.py")),
            encoding="utf-8")
        args = task["args"].replace('"' + plan["runtimeTarget"] + '"', '"' + str(installed) + '"')
        self.assertIn(str(installed), args)
        self.assertIn("-Mode Start -SkipGatewayStart -Json", args)
        overrides = ("-RouterDir %s -HermesHome %s -PythonExe %s -GatewayUrl %s -TimeoutSec 4 -StaleSec 60") % (
            ps_quote(self.sb.router), ps_quote(self.sb.home), ps_quote(sys.executable),
            ps_quote("http://127.0.0.1:%d/api/status" % self.sb.port))
        cmd = "& %s %s %s; exit $LASTEXITCODE" % (ps_quote(task["exe"]), args, overrides)
        r = subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", cmd],
                           capture_output=True, text=True, timeout=120)
        m = re.search(r"\{.*\}", r.stdout or "", re.S)
        self.assertTrue(m, "no JSON from the installed worker-startup.ps1: " + (r.stdout or "") + (r.stderr or ""))
        data = json.loads(m.group(0))
        self.assertEqual(r.returncode, 0, data)
        self.assertTrue(data["skip_gateway_start"], data)
        self.assertTrue(data["ok"], data)
        self.assertTrue(data["worker_ready"], data)
        self.assertFalse(data["gateway_ready"], data["gateway"])
        actions = data["actions"]
        self.assertIn("gateway_repair_skipped_external_owner", actions, actions)
        self.assertTrue(any(a.startswith("started_worker_non_elevated") for a in actions), actions)
        self.assertFalse(any(a.startswith("started_gateway") for a in actions), actions)
        self.assertFalse(any(a.startswith("stopped_unhealthy_gateway") for a in actions), actions)
        self.assertFalse((self.sb.home / "gateway_started.json").exists(), "gateway must not be launched")
        self.assertFalse((self.sb.home / "gateway.pid").exists(), "gateway must not be launched")
        wk_launch = json.loads((self.sb.router / "worker_started.json").read_text())
        self.assertIs(wk_launch["elevated"], False)

    def test_09_skip_gateway_start_waits_for_external_gateway(self):
        def bring_up():
            time.sleep(4)
            self.sb.procs.append(subprocess.Popen(
                [sys.executable, str(HERE / "stub_gateway.py"),
                 "--home", str(self.sb.home), "--port", str(self.sb.port)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        threading.Thread(target=bring_up, daemon=True).start()
        t0 = time.time()
        rc, data, log = self.sb.ps("Start", extra="-SkipGatewayStart")
        elapsed = time.time() - t0
        self.assertEqual(rc, 0, log)
        self.assertTrue(data["ok"], data)
        self.assertTrue(data["skip_gateway_start"], data)
        self.assertTrue(data["gateway_ready"], data["gateway"])
        self.assertTrue(data["worker_ready"], data)
        self.assertFalse(any(a.startswith("started_gateway") for a in data["actions"]), data["actions"])
        self.assertTrue(any(a.startswith("started_worker_non_elevated") for a in data["actions"]), data["actions"])
        self.assertGreaterEqual(elapsed, 3.5, "script must wait for the externally owned gateway")
        if self.sb.procs:
            self.assertEqual(data["gateway"]["pid"], self.sb.procs[0].pid, "gateway came from the external launcher")


    def test_10_quote_argument_edge_cases(self):
        fn = ps_functions_file(self.sb)
        cases = [
            "plain",
            "has space",
            'a"b',
            'a\\"b',
            'two\\\\"x',
            "tab\there",
            "ab c\\",
            "ab c\\\\",
            'x y\\"z q',
            "C:\\Program Files\\Tool\\",
            'q"uote \\" mid',
            "end\\",
            'one \\" and two \\\\" end',
        ]
        lines = [". %s" % ps_quote(fn), "$out = @{}"]
        for i, v in enumerate(cases):
            lines.append("$out['c%d'] = ConvertTo-QuotedArgument %s" % (i, ps_quote(v)))
        lines.append("$out | ConvertTo-Json -Compress")
        rc, out, err = run_ps("; ".join(lines))
        self.assertEqual(rc, 0, out + err)
        m = re.search(r"\{.*\}", out, re.S)
        self.assertTrue(m, out + err)
        got = json.loads(m.group(0))
        for i, v in enumerate(cases):
            self.assertEqual(got["c%d" % i], quote_arg_reference(v),
                             "input %r quoted wrongly" % v)

    def test_11_skip_gateway_start_never_touches_gateway_lock(self):
        lock = self.sb.home / "gateway.lock"
        content = json.dumps({"pid": 999999})
        lock.write_text(content, encoding="utf-8")
        rc, data, log = self.sb.ps("Start", extra="-SkipGatewayStart")
        self.assertEqual(rc, 0, log)
        self.assertTrue(data["ok"], data)
        self.assertTrue(lock.exists(), "with -SkipGatewayStart the lock must never be deleted")
        self.assertEqual(lock.read_text(encoding="utf-8"), content, "gateway.lock must not be modified")
        self.assertFalse(any(a.startswith("removed_stale_lock") for a in data["actions"]), data["actions"])

    def test_12_unreadable_gateway_lock_is_unknown_not_stale(self):
        lock = self.sb.home / "gateway.lock"
        # Partial write / garbage while a live gateway may be writing it.
        raw = '{"pid": '
        lock.write_text(raw, encoding="utf-8")
        rc, data, log = self.sb.ps("Check")
        gw = data["gateway"]
        self.assertIsNone(gw["stale_lock"], "unreadable lock must not be marked stale: %s" % gw)
        self.assertIn("gateway_lock_pid_unreadable", gw["reasons"], gw)
        # SkipGatewayStart must leave even an unreadable lock untouched.
        rc, data, log = self.sb.ps("Start", extra="-SkipGatewayStart")
        self.assertEqual(rc, 0, log)
        self.assertTrue(lock.exists(), "unreadable lock must not be removed")
        self.assertEqual(lock.read_text(encoding="utf-8"), raw, "unreadable lock must not be modified")

    def test_13_elevated_process_emits_stop_failed_elevated_blocker(self):
        fn = ps_functions_file(self.sb)
        alive_pid = os.getpid()
        lock = self.sb.root / "plan-lock.lock"
        lock.write_text('{"pid": 999999}', encoding="utf-8")
        script = "\n".join([
            ". %s" % ps_quote(fn),
            "$script:starts = 0; $script:stops = 0",
            "$sa = { $script:starts++; return @{ started = $true; pid = 4321 } }",
            "$sw = { $script:starts++; return @{ started = $true; pid = 4322 } }",
            "$sp = { param($p) $script:stops++; return $true }",
            "$spfail = { param($p) $script:stops++; return $false }",
            # elevated gateway
            "$gw = [pscustomobject]@{ ok = $false; pid = %d; pid_alive = $true; elevated = $true; reasons = @('gateway_elevated'); stale_lock = $null }" % alive_pid,
            "$wk = [pscustomobject]@{ ok = $true; pid = 0; pid_alive = $false; elevated = $null; reasons = @(); stale_pidfile = $false }",
            "$a1 = @(Invoke-RuntimeRepair -Gateway $gw -Worker $wk -SkipGatewayStart $false -RouterDir %s -HermesHome %s -StartGateway $sa -StartWorker $sw -StopProcess $sp)" % (ps_quote(self.sb.router), ps_quote(self.sb.home)),
            "$starts1 = $script:starts; $stops1 = $script:stops; $script:starts = 0; $script:stops = 0",
            # elevated worker
            "$gw2 = [pscustomobject]@{ ok = $true; pid = 0; pid_alive = $false; elevated = $null; reasons = @(); stale_lock = $null }",
            "$wk2 = [pscustomobject]@{ ok = $false; pid = %d; pid_alive = $true; elevated = $true; reasons = @('worker_elevated'); stale_pidfile = $false }" % alive_pid,
            "$a2 = @(Invoke-RuntimeRepair -Gateway $gw2 -Worker $wk2 -SkipGatewayStart $false -RouterDir %s -HermesHome %s -StartGateway $sa -StartWorker $sw -StopProcess $sp)" % (ps_quote(self.sb.router), ps_quote(self.sb.home)),
            "$starts2 = $script:starts; $stops2 = $script:stops; $script:starts = 0; $script:stops = 0",
            # non-elevated stop that fails to kill: no false stopped_ log and no relaunch
            "$gw3 = [pscustomobject]@{ ok = $false; pid = %d; pid_alive = $true; elevated = $false; reasons = @('gateway_state_stale'); stale_lock = $null }" % alive_pid,
            "$a3 = @(Invoke-RuntimeRepair -Gateway $gw3 -Worker $wk -SkipGatewayStart $false -RouterDir %s -HermesHome %s -StartGateway $sa -StartWorker $sw -StopProcess $spfail)" % (ps_quote(self.sb.router), ps_quote(self.sb.home)),
            "$starts3 = $script:starts; $stops3 = $script:stops; $script:starts = 0; $script:stops = 0",
            # SkipGatewayStart must not remove a stale lock in the repair plan
            "$gw4 = [pscustomobject]@{ ok = $false; pid = 0; pid_alive = $false; elevated = $null; reasons = @('gateway_no_pid','gateway_state_missing'); stale_lock = %s }" % ps_quote(str(lock)),
            "$a4 = @(Invoke-RuntimeRepair -Gateway $gw4 -Worker $wk -SkipGatewayStart $true -RouterDir %s -HermesHome %s -StartGateway $sa -StartWorker $sw -StopProcess $sp)" % (ps_quote(self.sb.router), ps_quote(self.sb.home)),
            "$obj = @{ a1 = $a1; a2 = $a2; a3 = $a3; a4 = $a4; starts1 = $starts1; stops1 = $stops1; starts2 = $starts2; stops2 = $stops2; starts3 = $starts3; stops3 = $stops3; lock_exists = (Test-Path -LiteralPath %s) }" % ps_quote(str(lock)),
            "$obj | ConvertTo-Json -Depth 5 -Compress",
        ])
        rc, out, err = run_ps(script)
        self.assertEqual(rc, 0, out + err)
        m = re.search(r"\{.*\}", out, re.S)
        self.assertTrue(m, out + err)
        d = json.loads(m.group(0))
        a1 = d["a1"] if isinstance(d["a1"], list) else [d["a1"]]
        self.assertIn("stop_failed_elevated:gateway:%d" % alive_pid, a1)
        self.assertFalse(any(a.startswith("stopped_unhealthy_gateway") for a in a1), a1)
        self.assertFalse(any(a.startswith("started_gateway") for a in a1), a1)
        self.assertEqual(d["starts1"], 0, a1)
        self.assertEqual(d["stops1"], 0, a1)
        a2 = d["a2"] if isinstance(d["a2"], list) else [d["a2"]]
        self.assertIn("stop_failed_elevated:worker:%d" % alive_pid, a2)
        self.assertFalse(any(a.startswith("stopped_unhealthy_worker") for a in a2), a2)
        self.assertFalse(any(a.startswith("started_worker") for a in a2), a2)
        self.assertEqual(d["starts2"], 0, a2)
        self.assertEqual(d["stops2"], 0, a2)
        a3 = d["a3"] if isinstance(d["a3"], list) else [d["a3"]]
        self.assertFalse(any(a.startswith("stopped_unhealthy_gateway") for a in a3), a3)
        self.assertFalse(any(a.startswith("started_gateway") for a in a3), a3)
        self.assertTrue(any(a.startswith("stop_failed:gateway:%d" % alive_pid) for a in a3), a3)
        self.assertEqual(d["starts3"], 0, a3)
        a4 = d["a4"] if isinstance(d["a4"], list) else [d["a4"]]
        self.assertFalse(any(a.startswith("removed_stale_lock") for a in a4), a4)
        self.assertIn("gateway_repair_skipped_external_owner", a4)
        self.assertTrue(d["lock_exists"], "SkipGatewayStart plan must not remove gateway.lock")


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
        # A live service running in session 0 (Services) cannot have its token read from a
        # non-elevated user shell: Get-ProcessElevated returns None (unknown), and the script
        # treats only True as elevated. Accept False or None here, never True.
        for role in ("gateway", "worker"):
            elev = data[role]["elevated"]
            self.assertIn(elev, (False, None), "%s elevated must be False or None (unreadable token), got %r" % (role, elev))
            self.assertFalse(any(str(x).startswith(role + "_elevated") for x in data[role].get("reasons", [])),
                             data[role])


if __name__ == "__main__":
    unittest.main(verbosity=2)
