#!/usr/bin/env python
"""Batch C2 tests: laptop overflow simulation tool + merge-time laptop-runner package (read-only, no live paths).

Plain python, no test framework, no dispatcher loop, no laptop or live-file writes.
Run with the same python.exe as start-test-dispatcher.ps1:
  C:\\Users\\skyla\\AppData\\Local\\Programs\\Python\\Python314\\python.exe C:\\AI\\shared\\hermes-tuning\\repo\\tune\\test-dispatcher\\tests\\test_batch_c2.py
"""
import importlib.util
import json
import subprocess
import sys
import time
import traceback
import types
from pathlib import Path

HERE = Path(__file__).resolve().parent
DISP_DIR = HERE.parent
REPO_TUNE = DISP_DIR.parent
SIM_PATH = REPO_TUNE / "tools" / "overflow-sim.py"
PACKAGE = REPO_TUNE / "proposed-live" / "laptop-runners"

_spec = importlib.util.spec_from_file_location("overflow_sim_under_test", str(SIM_PATH))
assert _spec is not None and _spec.loader is not None, f"cannot load {SIM_PATH}"
OV = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(OV)


def test_overflow_sim_scenarios_against_test_dispatcher():
    out = OV.run_sim(str(DISP_DIR / "dispatcher.py"), None)
    assert out["all_pass"], json.dumps(out, indent=1)
    got = {r["scenario"]: r["got"] for r in out["scenarios"]}
    assert got == {"nuc83-hard": "scar", "nuc83-easy": "acer", "scar-offline-hard": "queue (none)",
                   "scar-offline-easy": "acer", "scar-full-hard": "queue (none)",
                   "both-offline": "queue (none)"}, got
    for r in out["scenarios"]:
        assert "nuc ram 83%" in " | ".join(r["parts"]), r
    # R1-C C4: hard scenarios (scar offline / scar full / both offline) never mention the Acer at all
    for r in out["scenarios"]:
        if r["scenario"].endswith("-hard"):
            assert "acer" not in r["line"].lower(), r["line"]
    assert out["routing_function"] == "route()", out["routing_function"]


def test_overflow_sim_cli_json_exit_zero():
    p = subprocess.run([sys.executable, str(SIM_PATH), "--dispatcher", str(DISP_DIR / "dispatcher.py"), "--json"],
                       capture_output=True, text=True, timeout=60)
    assert p.returncode == 0, p.stdout[-400:] + p.stderr[-400:]
    data = json.loads(p.stdout)
    assert data["all_pass"] is True and len(data["scenarios"]) == 6
    # all six scenarios are recorded as PASS with a ROUTE line
    assert all(r["line"].startswith("ROUTE ") for r in data["scenarios"])


def test_legacy_pick_fallback_shape():
    fake = types.SimpleNamespace()

    class FakeD:
        reports: dict

        def pick(self, c, j):
            for name, rep in self.reports.items():
                if rep.get("worker_alive") and rep.get("ram", 100) < 80:
                    return name
            return None

    fake.D = FakeD
    states = {"scar": OV.dev_state(False), "acer": OV.dev_state(True, 42.0)}
    res = OV.call_pick(fake, {"devices": {}}, OV.job("hard"), states, time.time())
    assert res["device"] == "acer" and res["held"] is False and res["via"] == "D.pick()", res
    assert "acer" in res["line"]
    none_res = OV.call_pick(fake, {"devices": {}}, OV.job("hard"),
                            {"scar": OV.dev_state(False), "acer": OV.dev_state(False)}, time.time())
    assert none_res["device"] is None and none_res["held"] is True, none_res


def test_patch_is_opt_in_and_targets_remote_only():
    text = (PACKAGE / "restart-dead-worker.patch").read_text(encoding="utf-8")
    assert '"auto_restart_worker": False' in text
    assert '"restart_cooldown_s": 300' in text
    assert '"restart_task_name": "HermesMerge-DeviceRouterWorker"' in text
    assert "E-9-laptop-autostart" in text            # the one installer that registers that task name
    assert "def maybe_restart_worker" in text
    assert "dev.get(\"local\")" in text
    assert "schtasks /Run /TN {task}" in text
    assert "PAUSED.exists()" in text
    assert "--- a/dispatcher.py" in text and "+++ b/dispatcher.py" in text
    assert "maybe_restart_worker(name, dev, c)" in text


def test_package_files_present_and_documented():
    """R1-C C3: ONE task name, ONE installer. E-9-laptop-autostart (repo-D) registers the task; this package no
    longer ships a competing installer - only the read-only check, the opt-in restart patch and the README."""
    for name in ("check-laptop-runners.ps1", "restart-dead-worker.patch", "README.md"):
        p = PACKAGE / name
        assert p.is_file() and p.stat().st_size > 500, name
    # the old competing installer is gone (single owner = E-9), not even as a backup copy in the repo
    for gone in ("install-laptop-runner-task.ps1", "uninstall-laptop-runner-task.ps1"):
        assert not (PACKAGE / gone).exists(), gone
    chk = (PACKAGE / "check-laptop-runners.ps1").read_text(encoding="utf-8")
    assert "-EncodedCommand" in chk and "BatchMode=yes" in chk
    assert "Stop-Process" not in chk and "Start-ScheduledTask" not in chk and "Unregister-" not in chk
    assert "HermesMerge-DeviceRouterWorker" in chk
    readme = (PACKAGE / "README.md").read_text(encoding="utf-8")
    assert "Post-reboot check steps" in readme and "Rollback" in readme and "Backups" in readme
    assert "HermesMerge-DeviceRouterWorker" in readme
    assert "E-9-laptop-autostart" in readme and "hermes-slave" in readme and "laptop-profile" in readme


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
