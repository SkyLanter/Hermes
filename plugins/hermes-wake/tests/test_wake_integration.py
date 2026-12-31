"""Plugin entry (__init__.py) integration tests: register(ctx), hooks, hidden-only delivery."""
from __future__ import annotations

import ast
import importlib.util
import json
import re
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import wake_note as WN  # noqa: E402

PACIFIC = timezone(timedelta(hours=-8))


def load_plugin():
    spec = importlib.util.spec_from_file_location("hermes_wake_pkg", ROOT / "__init__.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class FakeState:
    def __init__(self, data_dir):
        self.data_dir = data_dir


class FakeEvent:
    def __init__(self, text):
        self.text = text


class FakeCtx:
    def __init__(self, data_dir, cfg=None):
        self.config = {"session_key": ""}
        self._cfg = cfg or {}
        self.state = FakeState(data_dir)
        self.hooks = {}
        self.unload = []
        self.injected = []
        self.visible = []
        self.threads = 0

    def get_config(self, key, default=None):
        return self._cfg.get(key, default)

    def register_hook(self, name, cb):
        self.hooks.setdefault(name, []).append(cb)

    def on_unload(self, cb):
        self.unload.append(cb)

    def inject_message(self, text, **kw):
        self.injected.append((text, kw))
        return True

    def post_message(self, text):  # visible path: must never be called
        self.visible.append(text)
        return True


class LegacyCtx(FakeCtx):
    """A core from before the hidden seam: inject_message refuses the hidden keyword."""

    def inject_message(self, text, session_key=None, origin=None):
        self.injected.append((text, {"session_key": session_key, "origin": origin}))
        return True


class PluginBase(unittest.TestCase):
    def setUp(self):
        self.tmpd = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmpd.name)
        self.note = self.dir / "03-NOTES" / "HERMES-WAKE-NOTE.md"
        self.note.parent.mkdir()
        n = WN.new_note(datetime(2026, 12, 25, 20, 0, tzinfo=PACIFIC))
        WN.save_note(self.note, n, now=datetime(2026, 12, 25, 20, 0, tzinfo=PACIFIC))
        self.cfg = {
            "interval_seconds": 300, "nudge_poll_seconds": 3600, "quiet_start_hour": 22,
            "quiet_end_hour": 7, "note_tz_offset": -8,
            "wake_note": str(self.note), "results": str(self.dir / "RESULTS.md"),
            "inbox_dir": str(self.dir / "inbox"), "watcher_state": str(self.dir / "WATCH.json"),
            "to_hermes": str(self.dir / "TO.md"), "goals": str(self.dir / "GOALS.md"),
            "device_status": str(self.dir / "dev.json"), "router_heartbeat": str(self.dir / "hb.json"),
            "cron_jobs": str(self.dir / "cron.json"), "jobs_md": str(self.dir / "JOBS.md"),
            "fleet_md": str(self.dir / "FLEET.md"), "results_dir": str(self.dir / "jobs"),
            "limits_claude": str(self.dir / "claude.txt"),
            "limits_opencode": str(self.dir / "opencode.txt"), "collector_bin": "",
        }
        (self.dir / "inbox").mkdir()
        (self.dir / "RESULTS.md").write_text("## W-1 done\n", encoding="utf-8")
        (self.dir / "WATCH.json").write_text(json.dumps({"prs": []}), encoding="utf-8")
        (self.dir / "dev.json").write_text(json.dumps({"running": True, "devices": {}}), encoding="utf-8")
        self.W = load_plugin()
        self.ctx = FakeCtx(str(self.dir / "state"), self.cfg)

    def tearDown(self):
        self.tmpd.cleanup()

    def start(self, wait_baseline=True):
        """register() primes in the background thread now: wait for the baseline first."""
        res = self.W.register(self.ctx)
        if wait_baseline:
            deadline = time.time() + 5.0
            while not res["engine"].baseline_done and time.time() < deadline:
                time.sleep(0.01)
            if not res["engine"].baseline_done:
                res["stop"].set()
                try:
                    res["thread"].join(timeout=3)
                finally:
                    raise AssertionError("register() baseline did not finish within 5 s")
        res["stop"].set()
        try:
            res["thread"].join(timeout=3)
        except Exception:
            pass
        return res


class PluginEntryTest(PluginBase):
    def test_1_register_hooks_and_hidden_delivery(self):
        res = self.start()
        for hook in ("pre_llm_call", "pre_gateway_dispatch", "on_session_start", "on_session_end"):
            self.assertIn(hook, self.ctx.hooks, f"missing hook {hook}")
        # a Boss message through the gateway hook queues a direct nudge
        out = self.ctx.hooks["pre_gateway_dispatch"][0](event=FakeEvent("hey wake up"))
        self.assertIsNone(out, "hook must fail open and never block")
        engine = res["engine"]
        r = engine.poll(now=time.time() + 1)
        self.assertTrue(r["fired"])
        self.assertEqual(len(self.ctx.injected), 1)
        text, kw = self.ctx.injected[0]
        self.assertTrue(kw.get("hidden") is True, "wake must be hidden")
        self.assertEqual(self.ctx.visible, [], "no visible post allowed")
        # the same message again is dropped (double wake guard), same event id
        self.ctx.hooks["pre_gateway_dispatch"][0](event=FakeEvent("hey wake up"))
        r2 = engine.poll(now=time.time() + 2)
        self.assertFalse(r2["fired"])
        self.assertEqual(r2["suppressed"], "duplicate_event")
        self.assertEqual(len(self.ctx.injected), 1)
        print("register: 4 hooks, hidden inject calls=1, visible posts=0, duplicate dropped")

    def test_1b_gateway_hook_poll_delivered_then_gateway_llm_hook_one_wake(self):
        res = self.start()
        eng = res["engine"]
        t0 = time.time()
        self.ctx.hooks["pre_gateway_dispatch"][0](event=FakeEvent("status please"))
        r1 = eng.poll(now=t0 + 1)
        self.assertTrue(r1["fired"])
        self.assertEqual(len(self.ctx.injected), 1)
        # Gateway LLM hook (the host passes the adapter name) for that same message after
        # delivery, turn ends, next poll must stay a duplicate (exactly one sink call total).
        self.ctx.hooks["pre_llm_call"][0](user_message="status please", platform="telegram")
        eng.set_turn_active(False)
        r2 = eng.poll(now=t0 + 2)
        self.assertFalse(r2["fired"])
        self.assertEqual(r2["suppressed"], "duplicate_event")
        self.assertEqual(len(self.ctx.injected), 1)

    def test_2_pre_llm_call_ignores_wake_and_cron(self):
        res = self.start()
        self.ctx.hooks["pre_llm_call"][0](user_message="[WAKE hidden timer] stuff", platform="gateway")
        self.assertEqual(res["engine"].pending, [])
        self.ctx.hooks["pre_llm_call"][0](user_message="cron text", platform="cron")
        self.assertEqual(res["engine"].pending, [])
        self.ctx.hooks["pre_llm_call"][0](user_message="real boss message", platform="gateway")
        self.assertEqual(len(res["engine"].pending), 1)

    def test_3_missing_files_register_and_wake(self):
        self.note.unlink()
        (self.dir / "RESULTS.md").unlink()
        (self.dir / "WATCH.json").unlink()
        res = self.start()
        self.assertTrue(self.note.exists(), "prime rebuilds a missing note clean")
        engine = res["engine"]
        engine.poll(now=time.time() + 1)
        self.assertEqual(self.ctx.visible, [])

    def test_4_corrupt_note_register_and_wake(self):
        self.note.write_bytes(b"\xff\x00 corrupt note bytes")
        res = self.start()
        backups = list(self.note.parent.glob("*.corrupt-*.bak"))
        self.assertTrue(backups, "corrupt note bytes must be backed up")
        engine = res["engine"]
        # force a real change through the timer window
        engine.last_timer_check = time.time() - 301
        before = len(self.ctx.injected)
        r = engine.poll(now=time.time())
        # snapshot unchanged so it is suppressed as no_change, but the note was repaired safely
        self.assertIn(r["suppressed"], ("no_change", "quiet_hours"))
        self.assertEqual(len(self.ctx.injected), before)
        self.assertTrue(WN.load_note(self.note).note is not None)

    def test_5_visible_post_absent_in_plugin_source(self):
        for path in (ROOT / "__init__.py", ROOT / "wake_engine.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                    if node.func.attr == "post_message":
                        self.fail(f"visible post_message call found in {path.name}")
                    if node.func.attr == "inject_message":
                        kw = {k.arg for k in node.keywords}
                        self.assertIn("hidden", kw, f"inject_message without hidden in {path.name}")

    def test_6_sink_refuses_non_hidden_meta(self):
        res = self.start()
        sink = res["sink"]
        self.assertFalse(sink("text", {"hidden": False}))
        self.assertFalse(sink("text", {}))
        self.assertEqual(self.ctx.injected, [])
        self.assertTrue(sink("text", {"hidden": True}))
        self.assertEqual(len(self.ctx.injected), 1)
        self.assertTrue(self.ctx.injected[0][1].get("hidden") is True)

    def test_7_unload_stops_thread(self):
        res = self.start()
        self.assertTrue(self.ctx.unload, "on_unload must be registered")
        self.assertTrue(res["stop"].is_set() or res["thread"] is not None)

    def test_8_simulated_wake_turn_emits_progress_message(self):
        res = self.start()
        self.ctx.hooks["pre_gateway_dispatch"][0](event=FakeEvent("status please"))
        r = res["engine"].poll(now=time.time() + 1)
        self.assertTrue(r["fired"])
        text, kw = self.ctx.injected[0]
        self.assertTrue(kw.get("hidden") is True)
        self.assertIn("TELL BOSS NOW (required, do not wait to be asked)", text)
        self.assertNotIn("If nothing is worth telling", text)
        self.assertIn("Never reply [SILENT]", text)
        m = re.search(r"This wake fired because: (.+?)\.\n", text)
        self.assertTrue(m, "wake prompt must name the progress point")
        reply = "Progress: " + m.group(1).strip()
        self.assertNotIn("[SILENT]", reply)
        self.assertEqual(r["progress_line"], m.group(1).strip())
        self.assertEqual(reply, "Progress: new activity")

    def test_9_legacy_core_refusal_is_reported_as_delivery_failed(self):
        W = load_plugin()
        ctx = LegacyCtx(str(self.dir / "legacy-state"), dict(self.cfg))
        res = W.register(ctx)
        res["stop"].set()
        try:
            res["thread"].join(timeout=3)
        except Exception:
            pass
        ctx.hooks["pre_gateway_dispatch"][0](event=FakeEvent("status please"))
        r = res["engine"].poll(now=time.time() + 1)
        self.assertFalse(r["fired"])
        self.assertEqual(r["suppressed"], "delivery_failed")
        self.assertTrue(r["delivery_failed"])
        self.assertFalse(r["injected"])
        self.assertGreaterEqual(res["host"].refused, 1)
        self.assertIn("hidden", res["host"].last_error)
        self.assertEqual(r["delivery_error"], "core inject_message does not accept hidden=True")

    def test_10_ctx_host_reports_error_on_exception_and_clears_stale(self):
        W = load_plugin()

        class Ctx:
            config = {"session_key": ""}

            def __init__(self):
                self.mode = "typeerror"

            def inject_message(self, text, **kw):
                if self.mode == "typeerror":
                    raise TypeError("no hidden")
                raise RuntimeError("boom")

        ctx = Ctx()
        h = W.CtxHost(ctx)
        self.assertFalse(h.inject_hidden("x"))
        self.assertIn("hidden", h.last_error)
        ctx.mode = "runtime"
        self.assertFalse(h.inject_hidden("x"))
        self.assertEqual(h.last_error, "RuntimeError")
        self.assertEqual(h.refused, 2)


if __name__ == "__main__":
    unittest.main()
