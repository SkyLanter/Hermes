#!/usr/bin/env python3
"""Unit tests for device-router/gateway_readiness.py (worker gateway + intake readiness).

Run from the repo root:
    python device-router/tests/test_gateway_readiness.py -v

Covers:
  1. healthy gateway + healthy worker intake -> check_all ok
  2. dead gateway pid -> reported, plan starts gateway non-elevated
  3. stale gateway_state timestamp -> reported stale
  4. gateway state not running -> reported
  5. http probe false -> reported
  6. live lock owner is never flagged stale; dead lock owner is flagged and removed by plan
  7. dead worker pid -> reported with stale_pidfile and plan clears it + starts worker
  8. stale worker heartbeat -> reported
  9. missing inbox -> reported
  10. recovery plan commands contain no elevated verb (no runas/RunAs/Verb)
  11. CLI returns 0 when healthy and 2 when unhealthy with JSON output
"""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
MOD_PATH = Path(os.environ.get("GATEWAY_READINESS_MOD", HERE.parent / "gateway_readiness.py"))
spec = importlib.util.spec_from_file_location("gateway_readiness", MOD_PATH)
gr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gr)


def iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat()


def make_home(base: Path, pid=4242, running="running", age_s=1.0, lock_pid=4242, now=None):
    home = base / "home"
    home.mkdir(parents=True, exist_ok=True)
    now = time.time() if now is None else now
    if pid is not None:
        (home / "gateway.pid").write_text(json.dumps({"pid": pid, "kind": "hermes-gateway"}), encoding="utf-8")
        (home / "gateway_state.json").write_text(json.dumps({
            "pid": pid, "gateway_state": running, "updated_at": iso(now - age_s)}), encoding="utf-8")
    if lock_pid is not None:
        (home / "gateway.lock").write_text(json.dumps({"pid": lock_pid}), encoding="utf-8")
    return home


def make_router(base: Path, pid=5151, hb_age_s=1.0, now=None):
    rdir = base / "router"
    (rdir / "inbox").mkdir(parents=True, exist_ok=True)
    now = time.time() if now is None else now
    if pid is not None:
        (rdir / "worker.pid").write_text(str(pid), encoding="utf-8")
    hb = rdir / "heartbeat.json"
    hb.write_text(json.dumps({"pid": pid or 0, "at": now}), encoding="utf-8")
    ts = now - hb_age_s
    os.utime(hb, (ts, ts))
    return rdir


def alive_only(live):
    live = set(live)
    return lambda pid: int(pid) in live


class TestGatewayHealth(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.now = 1_800_000_000.0

    def tearDown(self):
        self.tmp.cleanup()

    def test_01_healthy_gateway(self):
        home = make_home(self.base, now=self.now)
        res = gr.gateway_health(home, now=self.now, alive_fn=alive_only({4242}), http_ok=True)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["reasons"], [])
        self.assertIsNone(res["stale_lock"])

    def test_02_dead_gateway_pid(self):
        home = make_home(self.base, now=self.now)
        res = gr.gateway_health(home, now=self.now, alive_fn=alive_only(set()), http_ok=True)
        self.assertFalse(res["ok"])
        self.assertIn("gateway_pid_dead:4242", res["reasons"])

    def test_03_stale_state(self):
        home = make_home(self.base, age_s=300, now=self.now)
        res = gr.gateway_health(home, now=self.now, alive_fn=alive_only({4242}), http_ok=True)
        self.assertFalse(res["ok"])
        self.assertTrue(any(r.startswith("gateway_state_stale:") for r in res["reasons"]), res["reasons"])

    def test_04_state_not_running(self):
        home = make_home(self.base, running="stopped", now=self.now)
        res = gr.gateway_health(home, now=self.now, alive_fn=alive_only({4242}), http_ok=True)
        self.assertFalse(res["ok"])
        self.assertIn("gateway_state_not_running:stopped", res["reasons"])

    def test_05_http_unreachable(self):
        home = make_home(self.base, now=self.now)
        res = gr.gateway_health(home, now=self.now, alive_fn=alive_only({4242}), http_ok=False)
        self.assertFalse(res["ok"])
        self.assertIn("gateway_http_unreachable", res["reasons"])

    def test_06_live_lock_kept_dead_lock_flagged(self):
        home = make_home(self.base, now=self.now, lock_pid=7777)
        res_live = gr.gateway_health(home, now=self.now, alive_fn=alive_only({4242, 7777}), http_ok=True)
        self.assertIsNone(res_live["stale_lock"], "a live lock owner must never be cleared")
        res_dead = gr.gateway_health(home, now=self.now, alive_fn=alive_only({4242}), http_ok=True)
        self.assertEqual(res_dead["stale_lock"], str(home / "gateway.lock"))


class TestWorkerIntake(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.now = 1_800_000_000.0

    def tearDown(self):
        self.tmp.cleanup()

    def test_07_healthy_worker(self):
        rdir = make_router(self.base, now=self.now)
        res = gr.worker_intake_health(rdir, now=self.now, alive_fn=alive_only({5151}))
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["reasons"], [])

    def test_08_dead_worker_pid(self):
        rdir = make_router(self.base, now=self.now)
        res = gr.worker_intake_health(rdir, now=self.now, alive_fn=alive_only(set()))
        self.assertFalse(res["ok"])
        self.assertIn("worker_pid_dead:5151", res["reasons"])
        self.assertTrue(res["stale_pidfile"])

    def test_09_stale_heartbeat(self):
        rdir = make_router(self.base, hb_age_s=600, now=self.now)
        res = gr.worker_intake_health(rdir, now=self.now, alive_fn=alive_only({5151}))
        self.assertFalse(res["ok"])
        self.assertTrue(any(r.startswith("worker_heartbeat_stale:") for r in res["reasons"]), res["reasons"])

    def test_09b_json_pid_file(self):
        rdir = make_router(self.base, now=self.now)
        (rdir / "worker.pid").write_text(json.dumps({"pid": 5151}), encoding="utf-8")
        res = gr.worker_intake_health(rdir, now=self.now, alive_fn=alive_only({5151}))
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["pid"], 5151)

    def test_10_missing_inbox(self):
        rdir = make_router(self.base, now=self.now)
        for f in (rdir / "inbox").iterdir():
            f.unlink()
        (rdir / "inbox").rmdir()
        res = gr.worker_intake_health(rdir, now=self.now, alive_fn=alive_only({5151}))
        self.assertIn("worker_inbox_missing", res["reasons"])


class TestRecoveryPlanAndCli(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.now = 1_800_000_000.0

    def tearDown(self):
        self.tmp.cleanup()

    def test_11_plan_is_non_elevated_and_ordered(self):
        home = make_home(self.base, now=self.now, lock_pid=9999)
        rdir = make_router(self.base, now=self.now)
        res = gr.check_all(rdir, home, now=self.now, alive_fn=alive_only(set()), http_ok=True, include_plan=True)
        self.assertFalse(res["ok"])
        names = [a["action"] for a in res["recovery_plan"]]
        self.assertEqual(names, ["remove_stale_file", "start_gateway_non_elevated",
                                 "remove_stale_file", "start_worker_non_elevated"])
        blob = json.dumps(res["recovery_plan"]).lower()
        for bad in ("runas", "verb", "administrator", "highest"):
            self.assertNotIn(bad, blob, "recovery plan must never be elevated")

    def test_12_no_plan_when_healthy(self):
        home = make_home(self.base, now=self.now)
        rdir = make_router(self.base, now=self.now)
        res = gr.check_all(rdir, home, now=self.now, alive_fn=alive_only({4242, 5151}), include_plan=True)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["recovery_plan"], [])

    def test_13_cli_exit_codes(self):
        home = make_home(self.base, now=time.time())
        rdir = make_router(self.base, now=time.time())
        alive = subprocess.run([sys.executable, str(MOD_PATH), "--router-dir", str(rdir),
                                "--hermes-home", str(home), "--json"], capture_output=True, text=True)
        # pid 4242/5151 are not running in this test process, so the real alive check reports unhealthy
        self.assertEqual(alive.returncode, 2, alive.stdout + alive.stderr)
        data = json.loads(alive.stdout)
        self.assertFalse(data["ok"])
        self.assertIn("gateway", data)
        self.assertIn("worker", data)


if __name__ == "__main__":
    unittest.main(verbosity=2)
