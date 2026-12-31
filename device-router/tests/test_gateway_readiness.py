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
  6b. unparseable/empty lock is retried, then reported unknown/live (never stale/removed)
  7. dead worker pid -> reported with stale_pidfile and plan clears it + starts worker
  8. stale worker heartbeat -> reported
  9. missing inbox -> reported
  10. recovery plan commands contain no elevated verb (no runas/RunAs/Verb)
  11. CLI returns 0 when healthy and 2 when unhealthy with JSON output
  12. CLI probes GET /api/status and reports gateway_http_unreachable on non-200 / down
"""
import ctypes
import http.server
import importlib.util
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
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


def dead_pid():
    """Return a pid the real liveness check reports dead on this host."""
    for candidate in range(4_000_000, 3_999_000, -1):
        if not gr._default_alive(candidate):
            return candidate
    raise RuntimeError("could not find a dead pid")


class StatusServer:
    """Tiny local HTTP server for CLI /api/status probe tests. status 0 = pick free port, no server."""

    def __init__(self, status=200):
        self.status = status
        self.httpd = None

    def __enter__(self):
        server = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                server.last_path = self.path
                self.send_response(server.status)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"ok")

            def log_message(self, fmt, *args):
                pass

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        return self

    @property
    def url(self):
        return "http://127.0.0.1:%d/api/status" % self.httpd.server_address[1]

    def __exit__(self, *exc):
        if self.httpd is not None:
            self.httpd.shutdown()
            self.httpd.server_close()
            self.thread.join(timeout=5)
        return False


def closed_port_url():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return "http://127.0.0.1:%d/api/status" % port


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

    def test_06b_unparseable_lock_unknown_not_stale(self):
        # Partial write / garbage lock content: owner may be alive, never mark stale.
        for content in ('{"pid": 4', "not-a-pid", "", '{"pid": 0}'):
            with self.subTest(content=content):
                home = make_home(self.base / ("c%d" % abs(hash(content))), now=self.now, lock_pid=None)
                (home / "gateway.lock").write_text(content, encoding="utf-8")
                res = gr.gateway_health(home, now=self.now, alive_fn=alive_only({4242}),
                                        http_ok=True, lock_retry_attempts=2, lock_retry_delay=0.01)
                self.assertIsNone(res["stale_lock"], "unreadable lock must not be scheduled for removal")
                self.assertIn("gateway_lock_pid_unreadable", res["reasons"])
                self.assertFalse(res["ok"])

    def test_06c_unreadable_lock_never_in_recovery_plan(self):
        home = make_home(self.base, now=self.now, lock_pid=None)
        (home / "gateway.lock").write_text('{"pid": 4', encoding="utf-8")
        rdir = make_router(self.base, now=self.now)
        res = gr.check_all(rdir, home, now=self.now, alive_fn=alive_only({4242, 5151}),
                           http_ok=True, include_plan=True, lock_retry_attempts=2, lock_retry_delay=0.01)
        plan_blob = json.dumps(res["recovery_plan"])
        self.assertNotIn("gateway.lock", plan_blob)
        self.assertNotIn("remove_stale_file", [a["action"] for a in res["recovery_plan"] if "lock" in str(a.get("path", ""))])

    def test_06d_unparseable_lock_retried_until_valid(self):
        home = make_home(self.base, now=self.now, lock_pid=None)
        lock = home / "gateway.lock"
        lock.write_text("", encoding="utf-8")

        def finish_write():
            time.sleep(0.08)
            lock.write_text(json.dumps({"pid": 4242}), encoding="utf-8")

        t = threading.Thread(target=finish_write)
        t.start()
        try:
            res = gr.gateway_health(home, now=self.now, alive_fn=alive_only({4242}),
                                    http_ok=True, lock_retry_attempts=10, lock_retry_delay=0.03)
        finally:
            t.join(timeout=5)
        self.assertTrue(res["ok"], res)
        self.assertIsNone(res["stale_lock"])
        self.assertNotIn("gateway_lock_pid_unreadable", res["reasons"])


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
        # Drive the real CLI without assuming any pid is free: pick a pid the real
        # liveness check already reports dead, so the unhealthy result is deterministic.
        dead = dead_pid()
        home = make_home(self.base, now=time.time(), pid=dead, lock_pid=dead)
        rdir = make_router(self.base, now=time.time(), pid=dead)
        alive = subprocess.run([sys.executable, str(MOD_PATH), "--router-dir", str(rdir),
                                "--hermes-home", str(home), "--gateway-status-url", closed_port_url(),
                                "--http-timeout", "1", "--json"], capture_output=True, text=True)
        self.assertEqual(alive.returncode, 2, alive.stdout + alive.stderr)
        data = json.loads(alive.stdout)
        self.assertFalse(data["ok"])
        self.assertIn("gateway_pid_dead:%s" % dead, data["gateway"]["reasons"])
        self.assertIn("worker_pid_dead:%s" % dead, data["worker"]["reasons"])

    def test_13b_cli_healthy_exit_zero(self):
        # The current process pid is always alive; a local HTTP 200 stands in for /api/status.
        me = os.getpid()
        home = make_home(self.base, now=time.time(), pid=me, lock_pid=me)
        rdir = make_router(self.base, now=time.time(), pid=me)
        with StatusServer(200) as srv:
            res = subprocess.run([sys.executable, str(MOD_PATH), "--router-dir", str(rdir),
                                  "--hermes-home", str(home), "--gateway-status-url", srv.url,
                                  "--json"], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        data = json.loads(res.stdout)
        self.assertTrue(data["ok"], data)
        self.assertNotIn("gateway_http_unreachable", data["gateway"]["reasons"])

    def test_13c_cli_http_down_reports_unreachable(self):
        me = os.getpid()
        home = make_home(self.base, now=time.time(), pid=me, lock_pid=me)
        rdir = make_router(self.base, now=time.time(), pid=me)
        res = subprocess.run([sys.executable, str(MOD_PATH), "--router-dir", str(rdir),
                              "--hermes-home", str(home), "--gateway-status-url", closed_port_url(),
                              "--http-timeout", "1", "--json"], capture_output=True, text=True)
        self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
        data = json.loads(res.stdout)
        self.assertFalse(data["ok"])
        self.assertTrue(data["gateway"]["ok"] is False)
        self.assertIn("gateway_http_unreachable", data["gateway"]["reasons"])
        self.assertTrue(data["worker"]["ok"], data["worker"])

    def test_13d_cli_http_non_200_reports_unreachable(self):
        me = os.getpid()
        home = make_home(self.base, now=time.time(), pid=me, lock_pid=me)
        rdir = make_router(self.base, now=time.time(), pid=me)
        for status in (500, 503, 404):
            with self.subTest(status=status), StatusServer(status) as srv:
                res = subprocess.run([sys.executable, str(MOD_PATH), "--router-dir", str(rdir),
                                      "--hermes-home", str(home), "--gateway-status-url", srv.url,
                                      "--http-timeout", "1", "--json"], capture_output=True, text=True)
                data = json.loads(res.stdout)
                self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
                self.assertIn("gateway_http_unreachable", data["gateway"]["reasons"])
                self.assertEqual(srv.last_path, "/api/status")

    def test_14_live_but_unhealthy_worker_stops_before_start(self):
        home = make_home(self.base, now=self.now)
        rdir = make_router(self.base, hb_age_s=600, now=self.now)
        res = gr.check_all(rdir, home, now=self.now, alive_fn=alive_only({4242, 5151}),
                           include_plan=True)
        self.assertFalse(res["ok"])
        names = [a["action"] for a in res["recovery_plan"]]
        self.assertTrue(any(r.startswith("worker_heartbeat_stale:") for r in res["worker"]["reasons"]))
        self.assertIn("stop_unhealthy_worker", names)
        self.assertIn("start_worker_non_elevated", names)
        self.assertLess(names.index("stop_unhealthy_worker"), names.index("start_worker_non_elevated"))
        stop = [a for a in res["recovery_plan"] if a["action"] == "stop_unhealthy_worker"][0]
        self.assertEqual(stop["pid"], 5151)
        starts = [a for a in res["recovery_plan"] if a["action"].startswith("start_")]
        self.assertTrue(all(a.get("advisory") is True for a in starts), starts)

    def test_15_gateway_command_matches_real_launcher(self):
        home = make_home(self.base, now=self.now)
        vbs = home / "gateway-service" / "Hermes_Gateway.vbs"
        vbs.parent.mkdir(parents=True, exist_ok=True)
        vbs.write_text("' test launcher", encoding="utf-8")
        rdir = make_router(self.base, now=self.now)
        saved = os.environ.pop("LOCALAPPDATA", None)
        try:
            cmd, kind = gr.gateway_launcher_command(home)
            res = gr.check_all(rdir, home, now=self.now, alive_fn=alive_only(set()),
                               http_ok=True, include_plan=True)
        finally:
            if saved is not None:
                os.environ["LOCALAPPDATA"] = saved
        self.assertEqual(kind, "wscript_vbs")
        self.assertEqual(cmd, ["wscript.exe", "//B", "//Nologo", str(vbs)])
        gw_start = [a for a in res["recovery_plan"] if a["action"] == "start_gateway_non_elevated"][0]
        self.assertEqual(gw_start["command"], ["wscript.exe", "//B", "//Nologo", str(vbs)])
        self.assertEqual(gw_start["launcher"], "wscript_vbs")
        self.assertTrue(gw_start["advisory"])

    def test_15b_gateway_command_fallback_names_hermes_exe(self):
        home = make_home(self.base, now=self.now)
        saved = os.environ.pop("LOCALAPPDATA", None)
        try:
            cmd, kind = gr.gateway_launcher_command(home)
        finally:
            if saved is not None:
                os.environ["LOCALAPPDATA"] = saved
        self.assertEqual(cmd[-2:], ["gateway", "run"])
        self.assertTrue(cmd[0].lower().endswith("hermes.exe"), cmd)
        self.assertTrue(kind.startswith("hermes_exe"), kind)

    @unittest.skipUnless(os.name == "nt", "Windows handle path only")
    def test_16_windows_alive_uses_handle_safe_types(self):
        k32, wintypes = gr._win_kernel32()
        self.assertEqual(k32.OpenProcess.restype, wintypes.HANDLE)
        self.assertEqual(k32.CloseHandle.restype, wintypes.BOOL)
        self.assertEqual(k32.GetExitCodeProcess.restype, wintypes.BOOL)
        self.assertEqual(len(k32.OpenProcess.argtypes), 3)
        self.assertEqual(k32.CloseHandle.argtypes, [wintypes.HANDLE])
        self.assertEqual(k32.GetExitCodeProcess.argtypes, [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)])
        self.assertTrue(gr._default_alive(os.getpid()))
        self.assertFalse(gr._default_alive(dead_pid()))

    def test_17_non_dict_gateway_state_does_not_raise(self):
        with tempfile.TemporaryDirectory() as td:
            home = Path(td) / "home"
            home.mkdir()
            (home / "gateway_state.json").write_text("[]", encoding="utf-8")
            res = gr.gateway_health(home, now=time.time(), alive_fn=alive_only(set()), http_ok=True)
            self.assertIn("gateway_state_missing", res["reasons"])

    def test_18_naive_timestamp_is_utc(self):
        aware = gr._parse_ts("2026-12-29T01:38:57+00:00")
        naive = gr._parse_ts("2026-12-29T01:38:57")
        self.assertEqual(naive, aware)

    @unittest.skipIf(os.name == "nt", "POSIX os.kill path only")
    def test_19_posix_permission_error_is_alive(self):
        from unittest import mock
        with mock.patch.object(gr.os, "kill", side_effect=PermissionError()):
            self.assertTrue(gr._default_alive(os.getpid()))
        with mock.patch.object(gr.os, "kill", side_effect=ProcessLookupError()):
            self.assertFalse(gr._default_alive(os.getpid()))

    @unittest.skipUnless(os.name == "nt", "Windows OpenProcess path only")
    def test_20_windows_access_denied_is_alive(self):
        from unittest import mock

        class FakeK32:
            def OpenProcess(self, *a):
                return 0

        with mock.patch.object(gr, "_win_kernel32", return_value=(FakeK32(), None)), \
                mock.patch.object(gr.ctypes, "get_last_error", return_value=5):
            self.assertTrue(gr._default_alive(os.getpid()))
        with mock.patch.object(gr, "_win_kernel32", return_value=(FakeK32(), None)), \
                mock.patch.object(gr.ctypes, "get_last_error", return_value=87):
            self.assertFalse(gr._default_alive(os.getpid()))


if __name__ == "__main__":
    unittest.main(verbosity=2)
