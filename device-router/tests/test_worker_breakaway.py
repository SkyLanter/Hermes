#!/usr/bin/env python3
"""Worker start breakaway tests (Windows job object reproduction + launcher checks).

Run from the repo root:
    python device-router/tests/test_worker_breakaway.py

On Windows the job-object tests create a real job object that does not allow
breakaway (what a Task Scheduler Limited task gives the worker), then prove:
  A. the legacy raw Popen with CREATE_BREAKAWAY_FROM_JOB fails with WinError 5
     (the windows_breakaway_unavailable cause), and
  B. worker_launch.spawn_worker_child() falls back to a same-job spawn and the
     child process runs to completion.
On non-Windows hosts the real job-object tests skip; the flag/fallback unit tests
and the launcher file checks still run.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path.insert(0, str(REPO / "device-router"))

import worker_launch  # noqa: E402

WIN = sys.platform == "win32"

PROBE = r"""
import ctypes, json, subprocess, sys
sys.path.insert(0, sys.argv[1])
import worker_launch
k = ctypes.WinDLL("kernel32", use_last_error=True)
k.GetCurrentProcess.restype = ctypes.c_void_p
k.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
k.CreateJobObjectW.restype = ctypes.c_void_p
k.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
k.AssignProcessToJobObject.restype = ctypes.c_int
job = k.CreateJobObjectW(None, None)
assigned = k.AssignProcessToJobObject(job, k.GetCurrentProcess())
if not assigned:
    raise SystemExit("AssignProcessToJobObject failed: %d" % ctypes.get_last_error())
mode = sys.argv[2]
out = {"job_assigned": bool(assigned), "in_job": worker_launch.is_in_job()}
if mode == "legacy":
    try:
        subprocess.Popen([sys.executable, "-c", "print(1)"], stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, creationflags=0x08000000 | 0x200 | 0x01000000)
        out["legacy"] = "spawned"
    except OSError as exc:
        out["legacy"] = "error"
        out["winerror"] = getattr(exc, "winerror", None)
elif mode == "fixed":
    proc, spawn_mode = worker_launch.spawn_worker_child(
        [sys.executable, "-c", "print('child-ok')"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    so, se = proc.communicate(timeout=30)
    out["spawn_mode"] = spawn_mode
    out["returncode"] = proc.returncode
    out["stdout"] = so.decode("utf-8", "replace").strip()
    out["stderr"] = se.decode("utf-8", "replace").strip()
print(json.dumps(out))
"""


def run_probe(mode):
    res = subprocess.run([sys.executable, "-c", PROBE, str(REPO / "device-router"), mode],
                         capture_output=True, text=True, timeout=60)
    if res.returncode != 0:
        raise AssertionError("probe failed: rc=%s stderr=%s" % (res.returncode, res.stderr[-800:]))
    return json.loads(res.stdout.strip().splitlines()[-1])


class LegacyBreakawayFailure(unittest.TestCase):
    @unittest.skipUnless(WIN, "Windows job objects only")
    def test_legacy_popen_with_breakaway_fails_inside_task_job(self):
        out = run_probe("legacy")
        self.assertTrue(out["job_assigned"])
        self.assertTrue(out["in_job"], "is_in_job() must be True inside the assigned job")
        self.assertEqual(out["legacy"], "error")
        self.assertEqual(out["winerror"], 5)


class FixedSpawnInsideTaskJob(unittest.TestCase):
    @unittest.skipUnless(WIN, "Windows job objects only")
    def test_spawn_worker_child_falls_back_and_child_runs(self):
        out = run_probe("fixed")
        self.assertTrue(out["job_assigned"])
        self.assertTrue(out["in_job"], "is_in_job() must be True inside the assigned job")
        self.assertEqual(out["spawn_mode"], "in_job")
        self.assertEqual(out["returncode"], 0)
        self.assertEqual(out["stdout"], "child-ok")


class SpawnFlagLogic(unittest.TestCase):
    def test_prefers_breakaway_when_allowed(self):
        calls = []

        def fake(argv, **kwargs):
            calls.append(kwargs)
            return "PROC"

        proc, mode = worker_launch.spawn_worker_child(
            ["hermes"], popen=fake, platform="win32", cwd="work")
        self.assertEqual((proc, mode), ("PROC", "breakaway"))
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["creationflags"], worker_launch.WORKER_SPAWN_FLAGS)
        self.assertEqual(calls[0]["cwd"], "work")

    def test_retries_without_breakaway_on_winerror_5(self):
        calls = []

        def fake(argv, **kwargs):
            calls.append(kwargs)
            if len(calls) == 1:
                err = OSError(13, "Access is denied")
                err.winerror = 5
                raise err
            return "PROC"

        proc, mode = worker_launch.spawn_worker_child(
            ["hermes"], popen=fake, platform="win32", cwd="work")
        self.assertEqual((proc, mode), ("PROC", "in_job"))
        self.assertEqual(calls[0]["creationflags"], worker_launch.WORKER_SPAWN_FLAGS)
        self.assertEqual(calls[1]["creationflags"], worker_launch.WORKER_SPAWN_FLAGS_NO_BREAKAWAY)
        self.assertEqual(calls[1]["cwd"], "work")

    def test_other_spawn_errors_are_not_retried(self):
        calls = []

        def fake(argv, **kwargs):
            calls.append(kwargs)
            err = OSError(13, "not found")
            err.winerror = 2
            raise err

        with self.assertRaises(OSError):
            worker_launch.spawn_worker_child(["hermes"], popen=fake, platform="win32")
        self.assertEqual(len(calls), 1)

    def test_non_windows_spawn_has_no_creationflags(self):
        calls = []

        def fake(argv, **kwargs):
            calls.append(kwargs)
            return "PROC"

        proc, mode = worker_launch.spawn_worker_child(["hermes"], popen=fake, platform="linux")
        self.assertEqual((proc, mode), ("PROC", "breakaway"))
        self.assertNotIn("creationflags", calls[0])


class IsInJob(unittest.TestCase):
    def test_is_in_job_false_off_windows(self):
        orig = worker_launch.sys.platform
        worker_launch.sys.platform = "linux"
        try:
            self.assertFalse(worker_launch.is_in_job())
        finally:
            worker_launch.sys.platform = orig

    @unittest.skipUnless(WIN, "Windows job objects only")
    def test_is_in_job_returns_bool_on_windows(self):
        self.assertIsInstance(worker_launch.is_in_job(), bool)


class ClaimAccuracy(unittest.TestCase):
    """Reviewer note 4: the PR must not claim spawn_worker_child() is active in worker.py."""

    def _worker_wired(self):
        worker = REPO / "device-router" / "worker.py"
        if not worker.exists():
            return False
        return "spawn_worker_child" in worker.read_text(encoding="utf-8")

    def test_doc_states_spawn_helper_not_wired_into_worker(self):
        doc = (REPO / "docs" / "WORKER-START-BREAKAWAY.md").read_text(encoding="utf-8")
        if self._worker_wired():
            # Once worker.py calls the helper, the doc must stop saying it is inactive.
            self.assertNotIn("in-job retry fallback is inactive", doc)
            self.assertNotIn("not wired into `worker.py` yet", doc)
        else:
            self.assertIn("not wired into `worker.py` yet", doc)
            self.assertIn("in-job retry fallback is inactive", doc)
            self.assertIn("does not fix the", doc)

    def test_worker_py_wires_spawn_worker_child_when_present(self):
        worker = REPO / "device-router" / "worker.py"
        doc = (REPO / "docs" / "WORKER-START-BREAKAWAY.md").read_text(encoding="utf-8")
        if worker.exists():
            text = worker.read_text(encoding="utf-8")
            self.assertIn("spawn_worker_child", text,
                          "worker.py exists on this branch but does not call spawn_worker_child()")
            self.assertIn("worker_launch", text)
        else:
            self.assertIn("not wired into `worker.py` yet", doc,
                          "worker.py is absent, so the doc must say the helper is not wired yet")


VBS = REPO / "scripts" / "admin" / "startup-vbs" / "AI-device-router-worker.vbs"


def _vbs_code(text):
    """VBS source with comment lines (leading apostrophe) removed."""
    return "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("'"))


def _ps1_code(text):
    """PowerShell source with comment lines (leading #) removed."""
    return "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#"))


class StartPathFiles(unittest.TestCase):
    def test_startup_vbs_is_non_elevated_interactive_launch(self):
        text = _vbs_code(VBS.read_text(encoding="utf-8"))
        low = text.lower()
        self.assertNotIn("runas", low)
        self.assertIn("shellexecute", low)
        self.assertIn('"open"', low)
        self.assertIn("pythonw.exe", text)
        self.assertIn("worker.py", text)

    def test_startup_vbs_launches_worker_py_directly(self):
        # The launcher must not point at a worker-startup.ps1 that is not in this repo.
        text = _vbs_code(VBS.read_text(encoding="utf-8"))
        low = text.lower()
        self.assertNotIn("worker-startup", low)
        self.assertNotIn(".ps1", low)
        self.assertNotIn("powershell", low)
        self.assertIn("sh.shellexecute py,", low)
        self.assertEqual(low.count("sh.shellexecute"), 1)

    @unittest.skipUnless(WIN, "needs Windows cscript and ShellExecute")
    def test_startup_vbs_actually_launches_worker_py(self):
        # Run the real launcher with cscript against a stub pythonw stand-in and a stub
        # worker.py, so the single ShellExecute branch is exercised, not just token-checked.
        import shutil
        import tempfile
        import time

        cscript = shutil.which("cscript")
        if not cscript:
            self.skipTest("cscript.exe not found")
        tmp = Path(tempfile.mkdtemp(prefix="vbs-launch-"))
        try:
            record = tmp / "record.jsonl"
            rec = tmp / "rec.py"
            rec.write_text(
                "import json, os, sys\n"
                "with open(r'" + str(record) + "', 'a', encoding='utf-8') as f:\n"
                "    f.write(json.dumps({'argv': sys.argv[1:], 'cwd': os.getcwd()}) + '\\n')\n",
                encoding="utf-8",
            )
            stub = tmp / "stub_pythonw.bat"
            stub.write_text('@echo off\r\n"' + sys.executable + '" "' + str(rec) + '" %*\r\n',
                            encoding="ascii")
            worker = tmp / "worker.py"
            worker.write_text("print('stub worker')\r\n", encoding="ascii")
            src = VBS.read_text(encoding="utf-8")
            # Swap the production paths for the temp stubs, keeping the code around them.
            self.assertIn('"C:\\AI\\device-router\\worker.py"', src)
            self.assertIn('"C:\\AI\\device-router"', src)
            self.assertIn(
                '"C:\\Users\\skyla\\AppData\\Local\\Programs\\Python\\Python314\\pythonw.exe"', src)
            src = src.replace('"C:\\AI\\device-router\\worker.py"', '"' + str(worker) + '"')
            src = src.replace('"C:\\Users\\skyla\\AppData\\Local\\Programs\\Python\\Python314\\pythonw.exe"',
                              '"' + str(stub) + '"')
            src = src.replace('"C:\\AI\\device-router"', '"' + str(tmp) + '"')
            launcher = tmp / "launcher.vbs"
            launcher.write_text(src, encoding="utf-8")

            res = subprocess.run([cscript, "//nologo", "//B", str(launcher)],
                                 capture_output=True, text=True, timeout=60)
            self.assertEqual(res.returncode, 0, res.stderr)
            deadline = time.time() + 20
            while time.time() < deadline and not (record.exists() and record.stat().st_size > 0):
                time.sleep(0.2)
            self.assertTrue(record.exists(), "launcher did not start worker.py")
            time.sleep(1.5)  # catch a second launch if the launcher fires more than once
            # rec.py appends one JSON line per launch: exactly one line means one launch.
            lines = [l for l in record.read_text(encoding="utf-8").splitlines() if l.strip()]
            self.assertEqual(len(lines), 1, "launcher fired more than once: %r" % lines)
            data = json.loads(lines[0])
            self.assertEqual(data["argv"], [str(worker)], "unexpected launch arguments")
            self.assertEqual(Path(data["cwd"]).resolve(), tmp.resolve(), "unexpected working directory")

            # Without worker.py the launcher must do nothing at all.
            record.unlink()
            worker.unlink()
            res = subprocess.run([cscript, "//nologo", "//B", str(launcher)],
                                 capture_output=True, text=True, timeout=60)
            self.assertEqual(res.returncode, 0, res.stderr)
            time.sleep(1.5)
            self.assertFalse(record.exists(), "launcher fired with no worker.py present")
        finally:
            # A stub process may still hold the record file for a moment on Windows.
            for _ in range(10):
                try:
                    shutil.rmtree(tmp)
                    break
                except OSError:
                    time.sleep(0.3)

    def test_installer_installs_startup_launcher_and_never_auto_unregisters(self):
        text = _ps1_code((REPO / "scripts" / "admin" / "worker-start" / "install-worker-start.ps1").read_text(encoding="utf-8"))
        self.assertIn("HermesWorkerLimited", text)
        self.assertIn("HermesWorkerDesk", text)
        self.assertIn("AI-device-router-worker.vbs", text)
        self.assertNotIn("New-ScheduledTaskAction", text)
        self.assertNotIn("Register-ScheduledTask", text)
        # The only Unregister-ScheduledTask call must sit behind both the explicit
        # Boss-approved switch and a non-empty approvals row guard.
        self.assertEqual(text.count("Unregister-ScheduledTask"), 1)
        unreg = text.index("Unregister-ScheduledTask")
        switch_guard = text.index("if (-not $BossApprovedRemoveTasks)")
        row_guard = text.index("IsNullOrWhiteSpace($ApprovalRow)")
        self.assertLess(switch_guard, unreg)
        self.assertLess(row_guard, unreg)
        self.assertIn("LEFT IN PLACE (default)", text)
        self.assertIn("WARNING: legacy scheduled tasks still registered", text)
        # The installer must verify the launcher paths exist and warn when they do not.
        self.assertIn("Test-Path", text)
        self.assertIn("WARNING: launcher path missing", text)

    def _run_installer(self, *script_args, env_extra=None, script_path=None):
        """Run the installer with mocked scheduled-task cmdlets in PowerShell."""
        if not WIN:
            self.skipTest("installer execution tests need Windows PowerShell and Startup folder")
        ps = shutil.which("powershell") or shutil.which("pwsh")
        if not ps:
            self.skipTest("PowerShell not available on this host")
        target = script_path or (REPO / "scripts" / "admin" / "worker-start" / "install-worker-start.ps1")
        with tempfile.TemporaryDirectory() as tmp:
            harness = Path(tmp) / "harness.ps1"
            arg_line = " ".join(script_args)
            harness.write_text(
                "function Copy-Item { param([string]$LiteralPath, [string]$Destination, [switch]$Force) }\n"
                "function Get-ScheduledTask { [CmdletBinding()] param([string]$TaskName) "
                "if ($env:MOCK_MISSING_TASKS -and (($env:MOCK_MISSING_TASKS -split ',') -contains $TaskName)) { return $null } "
                "[pscustomobject]@{ TaskName = $TaskName } }\n"
                "function Unregister-ScheduledTask { [CmdletBinding()] param([string]$TaskName, [switch]$Confirm) "
                "Write-Output (\"MOCK-UNREGISTER \" + $TaskName) }\n"
                "$ErrorActionPreference = 'Stop'\n"
                "$global:LASTEXITCODE = 0\n"
                "& '" + str(target) + "' " + arg_line + "\n"
                "Write-Output (\"EXITCODE=\" + $LASTEXITCODE)\n",
                encoding="utf-8",
            )
            env = os.environ.copy()
            if env_extra:
                env.update(env_extra)
            proc = subprocess.run(
                [ps, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(harness)],
                capture_output=True, text=True, timeout=120, env=env,
            )
        return proc.returncode, proc.stdout + proc.stderr

    def test_installer_default_path_lists_tasks_without_unregistering(self):
        code, out = self._run_installer()
        self.assertEqual(code, 0)
        self.assertIn("found legacy scheduled task HermesWorkerLimited", out)
        self.assertIn("found legacy scheduled task HermesWorkerDesk", out)
        self.assertIn("WARNING: legacy scheduled tasks still registered (HermesWorkerLimited, HermesWorkerDesk)", out)
        self.assertIn("can start a second, task-based worker alongside the Startup launcher", out)
        self.assertIn("LEFT IN PLACE (default): HermesWorkerLimited, HermesWorkerDesk", out)
        self.assertNotIn("MOCK-UNREGISTER", out)

    def test_installer_reports_missing_task_branch(self):
        code, out = self._run_installer(env_extra={"MOCK_MISSING_TASKS": "HermesWorkerDesk"})
        self.assertEqual(code, 0)
        self.assertIn("legacy scheduled task not present HermesWorkerDesk", out)
        self.assertIn("LEFT IN PLACE (default): HermesWorkerLimited", out)
        self.assertNotIn("MOCK-UNREGISTER", out)

    def test_installer_reports_no_tasks_when_all_missing(self):
        code, out = self._run_installer(
            env_extra={"MOCK_MISSING_TASKS": "HermesWorkerLimited,HermesWorkerDesk"})
        self.assertEqual(code, 0)
        self.assertIn("legacy scheduled task not present HermesWorkerLimited", out)
        self.assertIn("legacy scheduled task not present HermesWorkerDesk", out)
        self.assertIn("No legacy scheduled tasks found. Nothing was unregistered.", out)
        self.assertNotIn("MOCK-UNREGISTER", out)

    def test_installer_warns_when_launcher_paths_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "scripts" / "admin" / "worker-start").mkdir(parents=True)
            (root / "scripts" / "admin" / "startup-vbs").mkdir(parents=True)
            script = root / "scripts" / "admin" / "worker-start" / "install-worker-start.ps1"
            shutil.copyfile(REPO / "scripts" / "admin" / "worker-start" / "install-worker-start.ps1", script)
            (root / "scripts" / "admin" / "startup-vbs" / "AI-device-router-worker.vbs").write_text(
                'py = "C:\\nonexistent-dir\\pythonw.exe"\r\n'
                'worker = "C:\\nonexistent-dir\\worker.py"\r\n',
                encoding="utf-8",
            )
            code, out = self._run_installer(script_path=script)
        self.assertEqual(code, 0)
        self.assertIn("WARNING: launcher path missing C:\\nonexistent-dir\\pythonw.exe", out)
        self.assertIn("WARNING: launcher path missing C:\\nonexistent-dir\\worker.py", out)

    def test_installer_refuses_switch_without_approval_row(self):
        code, out = self._run_installer("-BossApprovedRemoveTasks")
        self.assertIn("REFUSED", out)
        self.assertIn("EXITCODE=2", out)
        self.assertNotIn("MOCK-UNREGISTER", out)

    def test_installer_unregisters_only_with_switch_and_approval_row(self):
        code, out = self._run_installer("-BossApprovedRemoveTasks", "-ApprovalRow 'Hermes\\APPROVALS.md row 99'")
        self.assertIn("MOCK-UNREGISTER HermesWorkerLimited", out)
        self.assertIn("MOCK-UNREGISTER HermesWorkerDesk", out)


if __name__ == "__main__":
    unittest.main(verbosity=2)
