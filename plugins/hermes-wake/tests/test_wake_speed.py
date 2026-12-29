"""Speed tests for the main chat turn path: startup prime, snapshot reads, nudge poll, results lookup."""
from __future__ import annotations

import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
import sys
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))  # sibling test modules for direct runs

import test_wake_engine as base  # fixture helpers (make_env, make_clean_note)
import test_wake_integration as integ
import wake_engine as E


def old_latest_results(results_dir, limit=5):
    """Reference: the pre-change _latest_results body, kept here as the parity oracle."""
    out = []
    b = Path(results_dir) if results_dir else None
    if not b or not b.exists():
        return out
    dirs = sorted((p for p in b.iterdir() if p.is_dir()), key=lambda p: p.name, reverse=True)[:limit]
    for d in dirs:
        rf = d / "result.md"
        if not rf.exists():
            continue
        verdict = ""
        for line in E._read_text(str(rf), 4000).splitlines():
            if line.strip().lower().startswith("verdict:"):
                verdict = line.strip()[:120]
                break
        out.append({"job": d.name, "verdict": verdict})
    return out


def old_builtin_snapshot(cfg):
    """Reference: the pre-change builtin_snapshot body, kept here as the parity oracle."""
    watch = E._read_json(cfg.get("watcher_state"))
    prs = watch.get("prs") or watch.get("open_prs") or []
    prs_norm = []
    for pr in prs if isinstance(prs, list) else []:
        if isinstance(pr, dict):
            prs_norm.append(f"#{pr.get('number')}{'d' if pr.get('isDraft') or pr.get('draft') else ''}")
        else:
            prs_norm.append(str(pr))
    status = E._read_json(cfg.get("device_status"))
    router = {
        "queued": status.get("queued", 0) if isinstance(status, dict) else 0,
        "waiting_long": status.get("waiting_long", 0) if isinstance(status, dict) else 0,
        "router_running": bool(status.get("running", False)) if isinstance(status, dict) else False,
    }
    hb = E._read_json(cfg.get("router_heartbeat"))
    router_freshness = {"heartbeat_at": hb.get("at", "") if isinstance(hb, dict) else ""}
    out = {
        "schema": "hermes-wake-snapshot/1",
        "prs": {"count": len(prs_norm), "items": sorted(prs_norm)},
        "to": {"bytes": E._size(cfg.get("to_hermes")), "sha256": E._sha(E._read_text(cfg.get("to_hermes")), 64)},
        "devices": {"count": len(E._devices(cfg)), "devices": E._devices(cfg)},
        "router": router,
        "router_freshness": router_freshness,
        "cron": {"items": E._cron_list(cfg.get("cron_jobs"))},
        "job_board": E._job_board(cfg.get("jobs_md")),
        "goals": {"bytes": E._size(cfg.get("goals")), "items": E._items(E._read_text(cfg.get("goals")))},
        "manager_results": E._mgr_results(cfg.get("results")),
        "fleet_refresh": E._fleet(cfg.get("fleet_md")),
        "wake_note": {"present": bool(cfg.get("wake_note") and Path(cfg["wake_note"]).exists())},
        "latest_results": old_latest_results(cfg.get("results_dir")),
        "limits": {"claude": E._claude_limit(cfg.get("limits_claude")),
                   "opencode": E._claude_limit(cfg.get("limits_opencode"))},
        "nudges": {"inbox_dir": cfg.get("inbox_dir", ""), "results_head": E._results_head(cfg.get("results"))},
        "sources": [],
    }
    try:
        import wake_signals as _WS
        out["resultwatch"] = _WS.snapshot(cfg)
    except Exception:
        out["resultwatch"] = {"present": False}
    out["_oracle"] = True
    return out


class SpeedFixture(unittest.TestCase):
    def setUp(self):
        self.tmpd = base.tempfile.TemporaryDirectory()
        self.dir = Path(self.tmpd.name)
        self.cfg, self.note_path = base.make_env(self.dir)
        self.results = Path(self.cfg["results"])
        self.inbox = Path(self.cfg["inbox_dir"])
        # a few job folders in results_dir for the latest-results lookup
        self.jobs = Path(self.cfg["results_dir"]) / "jobs"
        self.jobs.mkdir()
        for i in range(8):
            d = self.jobs / f"20261225-{i:06d}-job-{i}"
            d.mkdir()
            if i % 3:
                (d / "result.md").write_text(("- did: work\n" * 60) + "Verdict: PASS\n", encoding="utf-8")
        (self.jobs / "20261225-000099-afile").write_text("not a dir", encoding="utf-8")
        self.cfg["results_dir"] = str(self.jobs)

    def tearDown(self):
        self.tmpd.cleanup()


class StartupSpeedTest(SpeedFixture):
    def test_register_returns_before_slow_prime(self):
        """Startup must not block on prime: hooks register at once, baseline lands in the background."""
        W = integ.load_plugin()
        ctx = integ.FakeCtx(str(self.dir / "state"), self.cfg)
        orig = E.WakeEngine.prime

        def slow_prime(engine_self, now=None):
            time.sleep(0.8)
            return orig(engine_self, now)

        with mock.patch.object(E.WakeEngine, "prime", slow_prime):
            t0 = time.perf_counter()
            res = W.register(ctx)
            elapsed = time.perf_counter() - t0
            try:
                self.assertLess(elapsed, 0.35, f"register blocked {elapsed:.2f}s on prime")
                for hook in ("pre_llm_call", "pre_gateway_dispatch", "on_session_start", "on_session_end"):
                    self.assertIn(hook, ctx.hooks, f"hook {hook} not registered at startup")
                self.assertFalse(res["engine"].baseline_done, "baseline should still be pending")
                deadline = time.time() + 5.0
                while not res["engine"].baseline_done and time.time() < deadline:
                    time.sleep(0.02)
                self.assertTrue(res["engine"].baseline_done, "background prime never finished")
            finally:
                res["stop"].set()
                res["thread"].join(timeout=3)

    def test_handoff_during_background_prime_is_not_lost(self):
        """Register captures the nudge baseline at once, so a handoff that lands while the
        slow prime runs in the background thread is still detected after the baseline completes."""
        W = integ.load_plugin()
        ctx = integ.FakeCtx(str(self.dir / "state"), self.cfg)
        orig = E.WakeEngine.prime

        def slow_prime(engine_self, now=None):
            (Path(self.cfg["inbox_dir"]) / "handoff-late.json").write_text("{}", encoding="utf-8")
            time.sleep(0.2)
            return orig(engine_self, now)

        with mock.patch.object(E.WakeEngine, "prime", slow_prime):
            res = W.register(ctx)
            eng = res["engine"]
            try:
                self.assertTrue(eng.nudges.primed, "nudge baseline must be captured in register")
                deadline = time.time() + 5.0
                while not eng.baseline_done and time.time() < deadline:
                    time.sleep(0.02)
                self.assertTrue(eng.baseline_done, "background prime never finished")
            finally:
                res["stop"].set()
                res["thread"].join(timeout=3)
        self.assertNotIn("handoff-late.json", eng.nudges.inbox_seen)
        self.assertEqual([e["id"] for e in eng.nudges.poll()], ["handoff:handoff-late.json"])

    def test_prime_does_not_reprime_nudges_after_register_baseline(self):
        """prime() in the background thread must keep the nudge baseline captured in register()."""
        W = integ.load_plugin()
        ctx = integ.FakeCtx(str(self.dir / "state"), self.cfg)
        orig = E.WakeEngine.prime

        def slow_prime(engine_self, now=None):
            time.sleep(0.2)
            return orig(engine_self, now)

        with mock.patch.object(E.WakeEngine, "prime", slow_prime):
            res = W.register(ctx)
            eng = res["engine"]
            try:
                self.assertTrue(eng.nudges.primed, "nudge baseline must be captured in register")
                with mock.patch.object(eng.nudges, "prime", wraps=eng.nudges.prime) as spy:
                    (self.inbox / "handoff-mid.json").write_text("{}", encoding="utf-8")
                    deadline = time.time() + 5.0
                    while not eng.baseline_done and time.time() < deadline:
                        time.sleep(0.02)
                    self.assertTrue(eng.baseline_done, "background prime never finished")
                    self.assertEqual(spy.call_count, 0, "prime() re-primed the nudge baseline")
            finally:
                res["stop"].set()
                res["thread"].join(timeout=3)
        self.assertEqual([e["id"] for e in eng.nudges.poll()], ["handoff:handoff-mid.json"])

    def test_restart_with_saved_state_primes_again_and_announces(self):
        """After a restart with saved state (baseline_done True), the first poll still runs prime()."""
        state = self.dir / "restart-state.json"
        sink = []
        e1 = E.WakeEngine(lambda p, m: sink.append((p, m)) or True, cfg=self.cfg, note_module=base.WN,
                          state_path=str(state))
        e1.nudges.prime()
        e1._nudges_preprimed = True
        e1.prime()
        self.assertTrue(state.exists(), "state must be saved by prime()")
        e2 = E.WakeEngine(lambda p, m: sink.append((p, m)) or True, cfg=self.cfg, note_module=base.WN,
                          state_path=str(state))
        self.assertTrue(e2.had_state and e2.had_baseline_done, "saved state must restore had_baseline_done")
        out = e2.poll()
        self.assertEqual(out.get("reason"), "prime", "first poll after restart must run prime()")
        self.assertTrue(out.get("restarted"), "prime() must detect the restart")
        self.assertTrue(e2.restart_pending, "restart announcement must be queued")
        out2 = e2.poll()
        self.assertTrue(out2 and out2.get("reason") == "restart",
                        "second poll must fire the restart announcement")

    def test_prime_nudges_failure_is_reported_not_silent(self):
        """A prime_nudges() failure is recorded on the engine and prime() reports the fallback."""
        W = integ.load_plugin()
        ctx = integ.FakeCtx(str(self.dir / "state"), self.cfg)
        with mock.patch.object(E.WakeEngine, "prime_nudges", side_effect=RuntimeError("boom")):
            res = W.register(ctx)
            eng = res["engine"]
            try:
                self.assertEqual(eng.nudge_prime_error, "RuntimeError: boom")
                deadline = time.time() + 5.0
                while not eng.baseline_done and time.time() < deadline:
                    time.sleep(0.02)
                self.assertTrue(eng.baseline_done, "background prime never finished")
            finally:
                res["stop"].set()
                res["thread"].join(timeout=3)
        e2 = E.WakeEngine(lambda p, m: True, cfg=self.cfg, note_module=base.WN,
                          state_path=str(self.dir / "s2.json"))
        e2.nudge_prime_error = "RuntimeError: boom"
        out = e2.prime()
        self.assertTrue(out.get("nudge_prime_fallback"), "prime() fallback must not be silent")
        self.assertEqual(out.get("nudge_prime_error"), "RuntimeError: boom")


class RestartPrimeTest(SpeedFixture):
    def test_restart_with_persisted_state_primes_and_fires_restart(self):
        """A new engine loaded from saved baseline_done=true state must still run prime()
        once on its first poll, and a saved restart must announce itself."""
        state = str(self.dir / "state" / "wake-state.json")
        snap = lambda c: {"prs": {"count": 1, "items": ["#12d"]}, "devices": {"devices": {"nuc": "on"}}}
        t1 = base.pt_ts(20, 0)
        e1 = E.WakeEngine(base.Sink(), cfg=self.cfg, clock=lambda: t1, note_module=base.WN,
                          snapshot_provider=snap, state_path=state)
        p1 = e1.poll()
        self.assertEqual(p1["reason"], "prime")
        self.assertFalse(p1.get("restarted"))
        self.assertTrue(Path(state).exists(), "prime must persist state")

        # Simulate a host restart: fresh process, same state directory.
        t2 = t1 + 60
        sink2 = base.Sink()
        e2 = E.WakeEngine(sink2, cfg=self.cfg, clock=lambda: t2, note_module=base.WN,
                          snapshot_provider=snap, state_path=state)
        self.assertTrue(e2.had_baseline_done, "persisted baseline_done should be loaded as had_baseline_done")
        self.assertFalse(e2.baseline_done, "a new process must re-prime, so baseline_done starts false")
        p2 = e2.poll()
        self.assertEqual(p2["reason"], "prime", "first poll after restart must re-prime")
        self.assertTrue(p2.get("restarted"), "restart must be detected on the first poll")
        self.assertTrue(e2.restart_pending, "restart must be queued for announcement")
        p3 = e2.poll()
        self.assertTrue(p3 and p3.get("fired"), f"restart announce should fire, got {p3}")
        self.assertTrue(any("restart" in str(c) for c in p3.get("changes", [])), p3)


class ReadCostTest(SpeedFixture):
    def test_nudge_poll_caches_results_and_inbox(self):
        src = E.FileNudgeSource(str(self.inbox), str(self.results))
        calls = []
        orig = E._read_text

        def counting(path, limit=None):
            calls.append(str(path))
            return orig(path, limit)

        E._read_text = counting
        try:
            src.prime()
            self.assertEqual(calls.count(str(self.results)), 1, "prime reads RESULTS once")
            self.assertEqual(src.poll(), [])
            self.assertEqual(src.poll(), [])
            self.assertEqual(calls.count(str(self.results)), 1, "unchanged poll must not re-read RESULTS")
            with open(self.results, "a", encoding="utf-8") as fh:
                fh.write("## W-9 done\n")
            events = src.poll()
            self.assertEqual([e["id"] for e in events], ["result:W-9 done"])
            self.assertEqual(calls.count(str(self.results)), 2, "one read per changed poll, not two")
            self.assertEqual(src.poll(), [])
            self.assertEqual(calls.count(str(self.results)), 2)
        finally:
            E._read_text = orig

    def test_inbox_detects_add_and_remove(self):
        src = E.FileNudgeSource(str(self.inbox), str(self.results))
        src.prime()
        self.assertEqual(src.poll(), [])
        extra = self.inbox / "handoff-7.json"
        extra.write_text("{}", encoding="utf-8")
        events = src.poll()
        self.assertEqual([e["id"] for e in events], ["handoff:handoff-7.json"])
        self.assertEqual(src.poll(), [])
        extra.unlink()
        self.assertEqual(src.poll(), [])
        extra.write_text("{}", encoding="utf-8")
        self.assertEqual([e["id"] for e in src.poll()], ["handoff:handoff-7.json"])

    def test_read_tail_matches_read_text(self):
        cases = {
            "ascii": ("line of text\n" * 3000),
            "multi": ("\u4e2d\u6587\u884c \U0001f600 emoji\n" * 2500),
            "small": "tiny file\n",
        }
        for name, text in cases.items():
            p = self.dir / f"{name}.md"
            p.write_text(text, encoding="utf-8")
            self.assertEqual(E._read_tail(str(p), 4000), E._read_text(str(p), 4000), name)
            self.assertEqual(E._read_tail(str(p), 17), E._read_text(str(p), 17), name)
        self.assertEqual(E._read_tail(str(self.dir / "missing.md"), 4000), "")
        p = self.dir / "ascii.md"
        self.assertEqual(E._read_tail(str(p), 0), E._read_text(str(p)))

    def test_read_tail_does_not_load_the_whole_file(self):
        p = self.dir / "big.md"
        p.write_text("x" * 500000 + "\nVerdict: PASS\n", encoding="utf-8")
        reads = []
        real_open = open

        class Spy:
            def __init__(self, fh):
                self._fh = fh

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return self._fh.__exit__(*a)

            def read(self, n=-1):
                data = self._fh.read(n)
                reads.append(len(data))
                return data

            def __getattr__(self, item):
                return getattr(self._fh, item)

        def spy_open(path, *a, **kw):
            fh = real_open(path, *a, **kw)
            return Spy(fh) if str(path) == str(p) else fh

        import builtins
        with mock.patch.object(builtins, "open", spy_open):
            out = E._read_tail(str(p), 4000)
        self.assertIn("Verdict: PASS", out)
        self.assertEqual(sum(reads), 4000 * 4, "tail read must stay inside the limit*4 byte window")

    def test_latest_results_matches_reference(self):
        new = E._latest_results(str(self.jobs))
        old = old_latest_results(str(self.jobs))
        self.assertEqual(new, old)
        self.assertEqual(len(new), 3)  # top 5 names by sort, 3 of them have a result.md
        self.assertEqual(E._latest_results(str(self.dir / "nope")), [])

    def test_builtin_snapshot_matches_reference(self):
        new = E.builtin_snapshot(self.cfg)
        old = old_builtin_snapshot(self.cfg)
        old.pop("_oracle", None)
        self.assertEqual(new, old)
        for field in E.WATCHER_FIELDS:
            self.assertIn(field, new)

    def test_builtin_snapshot_reads_shared_files_once(self):
        calls = []
        orig = E._read_text

        def counting(path, limit=None):
            calls.append(str(path))
            return orig(path, limit)

        E._read_text = counting
        try:
            E.builtin_snapshot(self.cfg)
        finally:
            E._read_text = orig
        self.assertEqual(calls.count(str(self.results)), 1, "RESULTS file read once per snapshot")
        j = E._read_json
        jcalls = []
        ojson = E._read_json

        def counting_json(path):
            jcalls.append(str(path))
            return ojson(path)

        E._read_json = counting_json
        try:
            E.builtin_snapshot(self.cfg)
        finally:
            E._read_json = ojson
        self.assertEqual(jcalls.count(str(self.cfg["device_status"])), 1, "device status read once")


class RestartPrimeFixTest(unittest.TestCase):
    def test_saved_baseline_still_primes_and_announces_restart(self):
        with base.tempfile.TemporaryDirectory() as td:
            d = Path(td)
            cfg, _ = base.make_env(d)
            sink = base.Sink()
            snap = {"prs": {"count": 1, "items": ["#12d"]},
                    "devices": {"devices": {"nuc": "on"}}, "wake_note": {"present": True}}
            sp = str(d / "state" / "wake-state.json")
            now = [base.pt_ts(20, 0)]
            e1 = E.WakeEngine(sink, cfg=cfg, clock=lambda: now[0], note_module=base.WN,
                              snapshot_provider=lambda c: dict(snap), state_path=sp)
            first = e1.poll()
            self.assertEqual(first["suppressed"], "baseline")
            self.assertTrue(e1.baseline_done)
            now[0] += 60
            e2 = E.WakeEngine(sink, cfg=cfg, clock=lambda: now[0], note_module=base.WN,
                              snapshot_provider=lambda c: dict(snap), state_path=sp)
            self.assertFalse(e2.baseline_done,
                             "a new process must prime even when saved state has baseline_done")
            out = e2.poll()
            self.assertEqual(out["reason"], "prime")
            self.assertTrue(e2.baseline_done)
            self.assertTrue(out.get("restarted"), "restart announce must be detected from the saved baseline")


if __name__ == "__main__":
    unittest.main()
