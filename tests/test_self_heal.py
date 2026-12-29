"""Tests for the self-healing orchestrator tick (orchestrator/self_heal.py).

Simulated failures cover every surface the tick must inspect and the repairs it must make:
queue stall, stale lock, blocked piece, missing review trigger, stale gateway, dispatcher
log error, goals, plus a real orchestrator.advance() integration run.

Run: python -m unittest tests.test_self_heal -v
"""
import json
import os
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ORCH = ROOT / "orchestrator"
if str(ORCH) not in sys.path:
    sys.path.insert(0, str(ORCH))
import self_heal as sh  # noqa: E402


def _load_orchestrator():
    added = []
    if "review_gate" not in sys.modules:
        g = types.ModuleType("review_gate")
        g.load_settings = lambda p: {}
        g.collect = lambda *a, **k: None
        g.sticky = lambda plan: False
        g.reason = lambda plan: ""
        g.tick = lambda plan, cfg, slot_busy=False, refuse=None, start_review=None: "done"
        g.filter_reports = lambda plan, reports, cfg, name: reports
        g.result_tag = lambda plan, cfg: "result"
        g.status_line = lambda plan: ""
        sys.modules["review_gate"] = g
        added.append("review_gate")
    if "review_runner" not in sys.modules:
        r = types.ModuleType("review_runner")
        r.busy = lambda d: False
        r.unsupported = lambda rv: ""
        r.launch = lambda od, pl, folders: None
        sys.modules["review_runner"] = r
        added.append("review_runner")
    was = sys.modules.pop("orchestrator", None)
    import orchestrator
    for name in added:
        sys.modules.pop(name, None)
    if was is None:
        sys.modules.pop("orchestrator", None)
    else:
        sys.modules["orchestrator"] = was
    return orchestrator


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.od = self.root / "orchestrator"
        self.od.mkdir()
        self.q = self.root / "test-queue"
        self.q.mkdir()
        self.res = self.root / "test-results"
        self.res.mkdir()
        self.now = 10_000.0
        self.logs = []
        # Healthy default surface: goals present. Missing-goals tests remove it explicitly.
        self.write_goals()

    def tearDown(self):
        self._tmp.cleanup()

    def tick(self, **kw):
        kw.setdefault("now", self.now)
        kw.setdefault("log", self.logs.append)
        return sh.tick(self.root, self.q, self.res, **kw)

    def make_gateways(self, old_nuc3=False):
        gw = {}
        for name in ("nuc2", "nuc3"):
            d = self.root / "gateways" / name
            d.mkdir(parents=True, exist_ok=True)
            beat = self.now - (1000 if (name == "nuc3" and old_nuc3) else 10)
            (d / "heartbeat.json").write_text(json.dumps({"updated": beat, "pid": 4242}), encoding="utf-8")
            gw[name] = {"heartbeat": str(d / "heartbeat.json"), "lock": str(d / "gateway.lock"),
                        "pid": str(d / "gateway.pid")}
        return gw

    def write_goals(self, text="Goals:\n- keep the workflow smooth\n- [ ] finish PR reviews\n"):
        (self.root / "GOALS.md").write_text(text, encoding="utf-8")

    def write_prs(self, prs):
        (self.od / "prs.json").write_text(json.dumps(prs), encoding="utf-8")


class InspectAllTest(Base):
    def test_healthy_snapshot_reports_every_surface(self):
        self.write_goals()
        self.make_gateways()
        self.tick()  # seed review signatures-free PR list is empty
        self.write_prs([{"number": 20, "state": "OPEN", "isDraft": False, "headRefOid": "a" * 40}])
        # A passing signature for that head makes the PR reviewed.
        (self.od / "review-signatures.json").write_text(json.dumps({
            "20": {"reviewer": "DeepSeek", "model": "deepseek-v4.1-flash-1214", "date": "2026-12-27 10:00 PT",
                   "verdict": "PASS", "signed_off": "DeepSeek", "commit": "a" * 40}}), encoding="utf-8")
        rep = self.tick()
        self.assertTrue(rep["healthy"], rep["findings"])
        self.assertTrue(rep["smooth"])
        self.assertEqual(rep["findings"], [])
        for key in ("locks", "gateways", "queue", "pieces", "prs", "dispatcher_log", "goals"):
            self.assertIn(key, rep["checks"])
        self.assertEqual(sorted(w["name"] for w in rep["checks"]["gateways"]["workers"]), ["nuc2", "nuc3"])
        self.assertTrue(all(w["status"] == "ok" for w in rep["checks"]["gateways"]["workers"]))
        self.assertTrue(rep["checks"]["goals"]["ok"])
        state = json.loads((self.od / "self-heal.json").read_text(encoding="utf-8"))
        self.assertEqual(state["last"]["healthy"], True)
        self.assertGreaterEqual(state["runs"], 1)

    def test_tick_never_raises_on_bad_input(self):
        bad = self.root / "not-a-dir"
        bad.write_text("x", encoding="utf-8")
        rep = sh.tick(bad, None, None, now=self.now, log=self.logs.append)
        self.assertIn("smooth", rep)
        self.assertIsNone(rep.get("error"))
        # an ops object that raises is recorded as a failed repair, not an exception
        self.write_prs([{"number": 7, "state": "OPEN", "isDraft": False, "headRefOid": "c" * 40}])

        class BadOps:
            def review(self, number, sha):
                raise RuntimeError("gh down")
        rep2 = self.tick(ops=BadOps())
        self.assertIsNone(rep2["error"])
        self.assertTrue(any(r["action"] == "launch_review" and not r["ok"] for r in rep2["repairs"]))


class QueueStallTest(Base):
    def test_queue_stall_repaired_by_retouch_and_resume(self):
        stale = self.q / "o-bbbbbbbbbbbb-p1s1.md"
        stale.write_text("title: piece\n", encoding="utf-8")
        old = self.now - 3600
        os.utime(stale, (old, old))
        resumed = []
        rep = self.tick(resume=lambda reason: resumed.append(reason) or 1)
        self.assertTrue(any(f["kind"] == "queue_stall" for f in rep["findings"]))
        fix = [r for r in rep["repairs"] if r["surface"] == "queue" and r["action"] == "retry_intake"]
        self.assertEqual(len(fix), 1, rep["repairs"])
        self.assertTrue(fix[0]["ok"])
        self.assertAlmostEqual(stale.stat().st_mtime, self.now, delta=1.0)
        self.assertEqual(len(resumed), 1)
        self.assertTrue(any("SELF-HEAL queue retry_intake ok=True" in ln for ln in self.logs), self.logs)
        # Second tick: the brief was re-touched, so it is no longer stalled.
        self.now += 5
        rep2 = self.tick(resume=lambda reason: resumed.append(reason) or 1)
        self.assertTrue(rep2["healthy"], rep2["findings"])
        self.assertEqual(rep2["repairs"], [])

    def test_stuck_inbox_retry_marker_reset(self):
        inbox = self.od / "inbox"
        inbox.mkdir()
        m = inbox / "handoff.json.retry"
        m.write_text(json.dumps({"tries": 2, "next_at": self.now + 99999}), encoding="utf-8")
        rep = self.tick()
        self.assertTrue(any(f["kind"] == "intake_retry_stuck" for f in rep["findings"]))
        self.assertTrue(any(r["action"] == "retry_intake" and r["ok"] for r in rep["repairs"]))
        info = json.loads(m.read_text(encoding="utf-8"))
        self.assertEqual(info["next_at"], self.now)
        self.assertEqual(info["tries"], 2)


class StaleLockTest(Base):
    def test_stale_lock_cleared_live_holder_kept(self):
        stale = self.od / "dispatch.lock"
        stale.write_text(json.dumps({"pid": 999001}), encoding="utf-8")
        live = self.q / "router.lock"
        live.write_text(json.dumps({"pid": 4242}), encoding="utf-8")
        claim = self.od / "inbox" / "handoff.json.claim"
        claim.parent.mkdir()
        claim.write_text("999002 12345", encoding="utf-8")
        alive = lambda pid: pid == 4242
        rep = self.tick(alive=alive)
        kinds = [f for f in rep["findings"] if f["kind"] == "stale_lock"]
        self.assertEqual(len(kinds), 2, kinds)
        self.assertFalse(stale.exists())
        self.assertFalse(claim.exists())
        self.assertTrue(live.exists())  # live holder is never cleared
        ok = [r for r in rep["repairs"] if r["action"] == "clear_lock" and r["ok"]]
        self.assertEqual(len(ok), 2, rep["repairs"])
        self.assertTrue(any("SELF-HEAL locks clear_lock ok=True" in ln for ln in self.logs))
        # Check no repair touched the live lock.
        self.assertFalse(any(r["path"] == str(live) for r in rep["repairs"]))

    def test_gateway_stale_lock_heartbeat_and_pid(self):
        gw = self.make_gateways(old_nuc3=True)
        d3 = self.root / "gateways" / "nuc3"
        (d3 / "gateway.lock").write_text(json.dumps({"pid": 999003}), encoding="utf-8")
        (d3 / "gateway.pid").write_text("999004", encoding="utf-8")
        alive = lambda pid: pid in (4242,)
        rep = self.tick(config={"gateways": gw}, alive=alive)
        g_find = [f for f in rep["findings"] if f["surface"] == "gateways"]
        got = {f["kind"] for f in g_find}
        self.assertEqual(got, {"gateway_stale", "gateway_stale_lock", "gateway_pid_dead"}, rep["findings"])
        self.assertFalse((d3 / "gateway.lock").exists())
        marker = self.od / "intake-requests" / "nuc3.json"
        self.assertTrue(marker.exists())
        self.assertEqual(json.loads(marker.read_text(encoding="utf-8"))["gateway"], "nuc3")
        self.assertFalse((self.od / "intake-requests" / "nuc2.json").exists())
        self.assertTrue(any("SELF-HEAL gateways:nuc3 clear_lock ok=True" in ln for ln in self.logs))
        self.assertTrue(any("SELF-HEAL gateways:nuc3 retry_intake ok=True" in ln for ln in self.logs))
        rows = {w["name"]: w for w in rep["checks"]["gateways"]["workers"]}
        self.assertEqual(rows["nuc2"]["status"], "ok")
        self.assertNotEqual(rows["nuc3"]["status"], "ok")


class BlockedPieceTest(Base):
    def write_plan(self, wid, note, state="blocked"):
        plan = {"work_id": wid, "goal": "test", "state": state, "note": note, "count": 1,
                "briefs": [{"stem": wid.lower() + "-p1s1", "phase": 1, "queued": True}]}
        p = self.od / "plans" / f"{wid}.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(plan), encoding="utf-8")
        return p

    def test_transient_block_resumed_sticky_kept(self):
        good = self.write_plan("W-TRANSIENT", "worker timed out on piece 1")
        sticky = self.write_plan("W-STICKY", "syntax error in build")
        rep = self.tick()
        self.assertEqual(json.loads(good.read_text(encoding="utf-8"))["state"], "running")
        self.assertEqual(json.loads(good.read_text(encoding="utf-8"))["note"], "")
        self.assertEqual(json.loads(sticky.read_text(encoding="utf-8"))["state"], "blocked")
        self.assertEqual([f["kind"] for f in rep["findings"]], ["blocked_piece"])
        self.assertTrue(any(r["surface"] == "pieces" and r["action"] == "resume_piece" and r["ok"]
                            for r in rep["repairs"]))
        self.assertTrue(any("SELF-HEAL pieces resume_piece ok=True" in ln for ln in self.logs))
        # shared relaunch cap with workflow_auto was recorded and honored on the next block
        hst = json.loads((self.od / "hyper-state.json").read_text(encoding="utf-8"))
        self.assertEqual(hst["workflow"]["relaunches"]["W-TRANSIENT"]["count"], 1)
        # next tick: W-TRANSIENT is running now, so only the sticky plan is reported as inspected
        rep2 = self.tick()
        self.assertEqual([f for f in rep2["findings"] if f["kind"] == "blocked_piece"], [])

    def test_relaunch_limit_blocks_resume(self):
        p = self.write_plan("W-LIMITED", "worker timed out")
        (self.od / "hyper-state.json").write_text(json.dumps(
            {"workflow": {"relaunches": {"W-LIMITED": {"count": 2, "at": self.now - 1000}}}}), encoding="utf-8")
        rep = self.tick()
        self.assertEqual(json.loads(p.read_text(encoding="utf-8"))["state"], "blocked")
        self.assertFalse(any(f["kind"] == "blocked_piece" for f in rep["findings"]))


class MissingReviewTest(Base):
    def test_missing_review_trigger_launched_once(self):
        self.write_prs([
            {"number": 99, "state": "OPEN", "isDraft": False, "headRefOid": "b" * 40},
            {"number": 98, "state": "OPEN", "isDraft": True, "headRefOid": "d" * 40},
            {"number": 97, "state": "MERGED", "isDraft": False, "headRefOid": "e" * 40},
        ])
        calls = []
        qdir = self.q

        class Ops:
            def review(self, number, sha):
                calls.append((number, sha))
                sh._review_brief(qdir, number, sha, lambda m: None)
        rep = self.tick(ops=Ops())
        self.assertEqual(calls, [(99, "b" * 40)])
        self.assertTrue((self.q / "pr-review-99-bbbbbbbb.md").exists())
        self.assertTrue(any(f["kind"] == "missing_review" for f in rep["findings"]))
        self.assertTrue(any(r["action"] == "launch_review" and r["ok"] for r in rep["repairs"]))
        self.assertTrue(any("SELF-HEAL prs launch_review ok=True" in ln for ln in self.logs))
        # second tick: the queued brief counts as active, no duplicate launch
        rep2 = self.tick(ops=Ops())
        self.assertEqual(calls, [(99, "b" * 40)])
        self.assertTrue(rep2["healthy"], rep2["findings"])

    def test_review_cooldown_after_failed_launch(self):
        self.write_prs([{"number": 55, "state": "OPEN", "isDraft": False, "headRefOid": "f" * 40}])
        rep = self.tick(ops=type("Ops", (), {"review": lambda self, n, s: (_ for _ in ()).throw(RuntimeError("gh down"))})())
        self.assertFalse(rep["smooth"])
        self.assertTrue(rep["repairs"][0]["ok"] is False)
        # cooldown recorded: a second immediate tick does not hammer the failing launch again
        rep2 = self.tick(ops=type("Ops", (), {"review": lambda self, n, s: (_ for _ in ()).throw(RuntimeError("gh down"))})())
        self.assertEqual([r for r in rep2["repairs"] if r["action"] == "launch_review"], [])


class DispatcherAndGoalsTest(Base):
    def test_dispatcher_log_error_resumes_routing(self):
        brief = self.q / "piece.md"
        brief.write_text("title: piece\n", encoding="utf-8")
        old = self.now - 5
        os.utime(brief, (old, old))
        dlog = self.root / "dispatcher.log"
        dlog.write_text("2026-12-27 10:00:00 INFO dispatch ok\n2026-12-27 10:00:05 ERROR no worker accepted queued piece\n",
                        encoding="utf-8")
        resumed = []
        rep = self.tick(resume=lambda reason: resumed.append(reason) or 2)
        dfind = [f for f in rep["findings"] if f["surface"] == "dispatcher_log"]
        self.assertEqual([f["kind"] for f in dfind], ["dispatcher_error_stall"])
        self.assertTrue(any(r["surface"] == "dispatcher_log" and r["action"] == "resume_routing" and r["ok"]
                            for r in rep["repairs"]))
        self.assertEqual(len(resumed), 1)
        self.assertIn("no worker accepted", resumed[0])
        self.assertTrue(any("SELF-HEAL dispatcher_log resume_routing ok=True" in ln for ln in self.logs))
        # same error line again inside cooldown: not repaired again and the check is not left red
        self.now += 30
        os.utime(brief, (self.now - 5, self.now - 5))
        rep2 = self.tick(resume=lambda reason: resumed.append(reason) or 2)
        self.assertEqual(len(resumed), 1)
        self.assertTrue(rep2["checks"]["dispatcher_log"]["cooldown"])
        self.assertTrue(rep2["checks"]["dispatcher_log"]["ok"], rep2["checks"]["dispatcher_log"])
        self.assertEqual([f for f in rep2["findings"] if f["surface"] == "dispatcher_log"], [])
        # clean log: no finding
        self.now += 1000
        dlog.write_text("2026-12-27 10:10:00 INFO dispatch ok\n", encoding="utf-8")
        rep3 = self.tick(resume=lambda reason: resumed.append(reason) or 2)
        self.assertTrue(rep3["checks"]["dispatcher_log"]["ok"])

    def test_dispatcher_resume_without_callback_is_not_reported_ok(self):
        brief = self.q / "piece.md"
        brief.write_text("title: piece\n", encoding="utf-8")
        dlog = self.root / "dispatcher.log"
        dlog.write_text("2026-12-27 10:00:05 ERROR no worker accepted queued piece\n", encoding="utf-8")
        rep = self.tick()  # no resume hook wired
        fix = [r for r in rep["repairs"] if r["action"] == "resume_routing"]
        self.assertEqual(len(fix), 1, rep["repairs"])
        self.assertFalse(fix[0]["ok"])
        self.assertFalse(rep["smooth"])
        self.assertTrue(any("no callback wired" in ln for ln in self.logs), self.logs)

    def test_goals_present_empty_and_missing_configured(self):
        self.write_goals()
        rep = self.tick()
        self.assertTrue(rep["checks"]["goals"]["ok"])
        self.assertEqual(rep["checks"]["goals"]["open_items"], 1)
        (self.root / "GOALS.md").write_text("", encoding="utf-8")
        rep2 = self.tick()
        self.assertTrue(any(f["kind"] == "goals_empty" and not f["fixable"] for f in rep2["findings"]))
        self.assertFalse(rep2["smooth"])
        rep3 = self.tick(config={"goals": str(self.root / "NOPE.md")})
        self.assertTrue(any(f["kind"] == "goals_missing" and not f["fixable"] for f in rep3["findings"]))

    def test_missing_default_goals_is_unfixable_finding(self):
        (self.root / "GOALS.md").unlink()
        rep = self.tick()
        self.assertTrue(any(f["kind"] == "goals_missing" and not f["fixable"] for f in rep["findings"]),
                        rep["findings"])
        self.assertFalse(rep["healthy"])
        self.assertFalse(rep["smooth"])


class ReviewBriefTextTest(Base):
    def test_review_brief_uses_sonnet_and_matches_hyper_wire(self):
        import hyper_wire
        sha = "a" * 40
        brief = sh._review_brief(self.q, 69, sha, lambda m: None)
        text = brief.read_text(encoding="utf-8")
        self.assertEqual(text, hyper_wire.review_brief_text(69, sha))
        self.assertIn("DeepSeek 1214 review first", text)
        self.assertIn("Sonnet 5.6", text)
        self.assertIn("claude-sonnet-5-6", text)
        self.assertNotIn("Opus", text)
        host = self.root / "hostq"
        logs = []
        hyper_wire.HostOps(self.od, host, {}, logs.append).review(69, sha)
        htext = (host / f"pr-review-69-{sha[:8]}.md").read_text(encoding="utf-8")
        self.assertEqual(htext, text)
        self.assertIn("Sonnet 5.6", htext)


class ParsePidTest(Base):
    def test_parse_pid_accepts_only_documented_forms(self):
        self.assertEqual(sh.parse_pid(json.dumps({"pid": 123})), 123)
        self.assertIsNone(sh.parse_pid(json.dumps({"at": 1766000000.5})))
        self.assertIsNone(sh.parse_pid(json.dumps({"pid": "abc"})))
        self.assertIsNone(sh.parse_pid(json.dumps([1, 2])))
        self.assertEqual(sh.parse_pid("999004"), 999004)
        self.assertEqual(sh.parse_pid("999002 1766000000.5"), 999002)
        self.assertIsNone(sh.parse_pid("2026-12-27T10:00:00"))
        self.assertIsNone(sh.parse_pid("version = 3"))
        # bare integer timestamps (epoch seconds, epoch milliseconds) are never pids
        self.assertIsNone(sh.parse_pid("1766000000"))
        self.assertIsNone(sh.parse_pid("1766000000000"))
        self.assertIsNone(sh.parse_pid(json.dumps({"pid": 1766000000})))

    def test_dependency_lockfiles_survive_a_tick(self):
        for name, body in (("uv.lock", 'version = 1\nname = "x"\n'),
                           ("Cargo.lock", 'version = 3\n[[package]]\nname = "x"\n'),
                           ("poetry.lock", '[[package]]\nname = "x"\n')):
            f = self.root / name
            f.write_text(body, encoding="utf-8")
            old = self.now - 5000
            os.utime(f, (old, old))
        rep = self.tick(alive=lambda pid: False)
        for name in ("uv.lock", "Cargo.lock", "poetry.lock"):
            self.assertTrue((self.root / name).exists(), name)
        self.assertFalse(any(f["kind"] == "stale_lock" for f in rep["findings"]), rep["findings"])


class AgeLocksConfigTest(Base):
    def test_age_locks_string_matches_path(self):
        f = self.root / "custom.lock"
        f.write_text("no pid here", encoding="utf-8")
        old = self.now - 5000
        os.utime(f, (old, old))
        keep = self.tick(config={"locks": ["custom.lock"], "lock_stale_s": 100})
        self.assertTrue(f.exists())  # not configured in age_locks: pid-less file is not aged out
        self.assertFalse(any(r["action"] == "clear_lock" for r in keep["repairs"]))
        rep = self.tick(config={"locks": ["custom.lock"], "age_locks": ["custom.lock"], "lock_stale_s": 100})
        self.assertFalse(f.exists())
        self.assertTrue(any(x["kind"] == "stale_lock" and x["path"] == str(f) for x in rep["findings"]))
        self.assertTrue(any(r["action"] == "clear_lock" and r["ok"] for r in rep["repairs"]))


class AdvanceIntegrationTest(Base):
    def test_advance_runs_self_heal_and_repairs_queue_stall(self):
        M = _load_orchestrator()
        brief = self.q / "o-cccccccccccc-p1s1.md"
        brief.write_text("title: stalled piece\n", encoding="utf-8")
        old = time.time() - 3600
        os.utime(brief, (old, old))
        logs = []
        M.advance(self.root, self.q, self.res, logs.append, None)
        self.assertTrue((self.od / "self-heal.json").exists())
        state = json.loads((self.od / "self-heal.json").read_text(encoding="utf-8"))
        self.assertEqual(state["last"]["repaired"], 1)
        self.assertEqual(state["last"]["repairs"][0]["action"], "retry_intake")
        self.assertGreater(brief.stat().st_mtime, old + 60)
        self.assertTrue(any("SELF-HEAL queue retry_intake ok=True" in ln for ln in logs), logs)

    def test_advance_clears_stale_lock(self):
        M = _load_orchestrator()
        stale = self.od / "router.lock"
        stale.write_text(json.dumps({"pid": 999777}), encoding="utf-8")
        logs = []
        M.advance(self.root, self.q, self.res, logs.append, None)
        self.assertFalse(stale.exists())
        self.assertTrue(any("SELF-HEAL locks clear_lock ok=True" in ln for ln in logs), logs)

    def test_advance_wires_real_resume_callback_and_it_fires(self):
        M = _load_orchestrator()
        brief = self.q / "piece.md"
        brief.write_text("title: piece\n", encoding="utf-8")
        dlog = self.root / "dispatcher.log"
        dlog.write_text("2026-12-27 10:00:05 ERROR no worker accepted queued piece\n", encoding="utf-8")
        calls = []
        real = M.resume_route

        def spy(root, queue, snapshots, log, reason="", ctx=None):
            calls.append(reason)
            return real(root, queue, snapshots, log, reason, ctx=ctx)

        M.resume_route = spy
        logs = []
        try:
            M.advance(self.root, self.q, self.res, logs.append, None)
        finally:
            M.resume_route = real
        self.assertEqual(len(calls), 1, calls)
        self.assertIn("dispatcher log error", calls[0])
        self.assertTrue(any("ROUTING resumed (dispatcher log error" in ln for ln in logs), logs)
        state = json.loads((self.od / "self-heal.json").read_text(encoding="utf-8"))
        fix = [r for r in state["last"]["repairs"] if r["action"] == "resume_routing"]
        self.assertEqual(len(fix), 1, state["last"]["repairs"])
        self.assertTrue(fix[0]["ok"])
        self.assertTrue(state["last"]["smooth"], state["last"])

    def test_advance_resume_retriggers_dispatch_and_retouches_brief(self):
        M = _load_orchestrator()
        brief = self.q / "piece.md"
        brief.write_text("title: piece\n", encoding="utf-8")
        old = time.time() - 3600
        os.utime(brief, (old, old))
        dlog = self.root / "dispatcher.log"
        dlog.write_text("2026-12-27 10:00:05 ERROR no worker accepted queued piece\n", encoding="utf-8")
        logs = []
        M.advance(self.root, self.q, self.res, logs.append, None)
        self.assertTrue(any("ROUTING resumed" in ln for ln in logs), logs)
        self.assertGreater(brief.stat().st_mtime, old + 60)
        state = json.loads((self.od / "self-heal.json").read_text(encoding="utf-8"))
        queue_fix = [r for r in state["last"]["repairs"] if r["surface"] == "queue"]
        self.assertTrue(queue_fix, state["last"]["repairs"])
        self.assertIn("resume=True", queue_fix[0]["detail"])


class ResumeRouteGuardTest(Base):
    def _plan(self):
        return {
            "work_id": "o-rrrr",
            "state": "running",
            "briefs": [
                {"stem": f"o-rrrr-p1s{i}", "phase": 1, "queued": False} for i in (1, 2, 3)
            ],
        }

    def _writer(self):
        def write_brief(b, target):
            target.write_text("title: %s\n" % b["stem"], encoding="utf-8")
        return write_brief

    def _status(self, devices, age=0.0):
        st = self.q.parent / "device-router-status.json"
        st.write_text(json.dumps({"devices": devices}), encoding="utf-8")
        if age:
            t = time.time() - age
            os.utime(st, (t, t))
        return st

    def test_resume_respects_shared_slot_cap_and_budget(self):
        M = _load_orchestrator()
        self._status({"nuc2": "60% ram free", "nuc3": "60% ram free"})
        plan = self._plan()
        stale_ok = {"ok": True, "workers": ["nuc2", "nuc3"], "why": "ok"}
        ctx = {"budget": 1}
        logs = []
        ok = M.resume_route(self.root, self.q, [(plan, {}, self._writer(), stale_ok)],
                            logs.append, "cap test", ctx=ctx)
        self.assertTrue(ok)
        self.assertEqual(ctx["budget"], 0)
        self.assertEqual(len(list(self.q.glob("*.md"))), 1, logs)
        # a second resume with the budget spent must not dispatch anything more
        M.resume_route(self.root, self.q, [(plan, {}, self._writer(), stale_ok)],
                       logs.append, "cap test 2", ctx=ctx)
        self.assertEqual(len(list(self.q.glob("*.md"))), 1, logs)
        self.assertEqual(sum(1 for b in plan["briefs"] if b.get("queued")), 1)

    def test_resume_uses_fresh_health_not_stale_snapshot(self):
        M = _load_orchestrator()
        # status file on disk is old: fresh preflight must hold dispatch even though the
        # snapshot health captured earlier in the tick still said ok
        self._status({"nuc2": "60% ram free", "nuc3": "60% ram free"}, age=600.0)
        plan = self._plan()
        stale_ok = {"ok": True, "workers": ["nuc2", "nuc3"], "why": "ok"}
        ctx = {"budget": 5}
        logs = []
        M.resume_route(self.root, self.q, [(plan, {}, self._writer(), stale_ok)],
                       logs.append, "stale health", ctx=ctx)
        self.assertEqual(list(self.q.glob("*.md")), [], logs)
        self.assertEqual(ctx["budget"], 5)
        self.assertFalse(any(b.get("queued") for b in plan["briefs"]))

    def test_resume_persists_queued_flag_so_next_advance_does_not_redispatch(self):
        M = _load_orchestrator()
        plan = self._plan()
        plan["briefs"] = [plan["briefs"][0]]
        plans_dir = self.od / "plans"
        plans_dir.mkdir(parents=True, exist_ok=True)
        plan_file = plans_dir / f"{plan['work_id']}.json"
        plan_file.write_text(json.dumps(plan), encoding="utf-8")
        logs = []
        ok = M.resume_route(
            self.root, self.q,
            [(plan, {}, self._writer(), {"ok": True, "workers": ["nuc2"]}, plan_file)],
            logs.append, "persist test", ctx={"budget": 5})
        self.assertTrue(ok)
        brief = self.q / "o-rrrr-p1s1.md"
        self.assertTrue(brief.exists(), logs)
        saved = json.loads(plan_file.read_text(encoding="utf-8"))
        self.assertTrue(saved["briefs"][0].get("queued"), saved)
        mtime_before = brief.stat().st_mtime
        logs2 = []
        M.advance(self.root, self.q, self.res, logs2.append, None)
        self.assertFalse(any("QUEUED o-rrrr-p1s1" in ln for ln in logs2), logs2)
        self.assertEqual(brief.stat().st_mtime, mtime_before)
        saved2 = json.loads(plan_file.read_text(encoding="utf-8"))
        self.assertTrue(saved2["briefs"][0].get("queued"), saved2)


class ReviewDoneSignatureTest(Base):
    def test_done_json_without_passing_signature_is_relaunched(self):
        sha = "a" * 40
        d = self.res / f"o-old-pr-review-69-{sha[:8]}"
        d.mkdir(parents=True, exist_ok=True)
        (d / "done.json").write_text(json.dumps({"status": "complete"}), encoding="utf-8")
        self.write_prs([{"number": 69, "state": "OPEN", "isDraft": False, "headRefOid": sha}])
        calls = []
        qdir = self.q

        class Ops:
            def review(self, number, sha_):
                calls.append((number, sha_))
                sh._review_brief(qdir, number, sha_, lambda m: None)
        rep = self.tick(ops=Ops())
        self.assertEqual(calls, [(69, sha)])
        self.assertTrue(any(f["kind"] == "missing_review" for f in rep["findings"]))
        (self.q / f"pr-review-69-{sha[:8]}.md").unlink()  # review ran and failed (done.json, no passing sig)
        rep2 = self.tick(ops=Ops())  # cooldown: no relaunch yet
        self.assertEqual(len(calls), 1)
        self.assertTrue(rep2["checks"]["prs"]["items"][0]["cooling"])
        self.now += sh.REVIEW_COOLDOWN_S + 1
        rep3 = self.tick(ops=Ops())  # cooldown over: the failed review is relaunched
        self.assertEqual(len(calls), 2)
        self.assertTrue(any(f["kind"] == "missing_review" for f in rep3["findings"]))


class BadConfigTest(Base):
    def test_malformed_config_never_raises(self):
        (self.od / "self-heal-config.json").write_text(json.dumps({
            "lock_stale_s": "abc", "queue_stall_s": None, "gateway_stale_s": [],
            "review_cooldown_s": {"x": 1}, "retry_marker_max_wait_s": "nan?",
            "age_locks": "not-a-list", "gateways": {"nuc2": 123}, "locks": "x",
        }), encoding="utf-8")
        rep = self.tick()
        self.assertIsNone(rep.get("error"), rep)
        self.assertTrue(rep["checks"]["goals"]["ok"])
        (self.od / "self-heal-config.json").write_text(
            json.dumps({"age_locks": [123, {"a": 1}, None]}), encoding="utf-8")
        rep2 = self.tick()
        self.assertIsNone(rep2.get("error"), rep2)


class LockRecheckTest(Base):
    def test_lock_reacquired_during_scan_survives(self):
        stale = self.od / "dispatch.lock"
        stale.write_text(json.dumps({"pid": 999001}), encoding="utf-8")

        def alive(pid):
            if pid == 999001:
                # another process reacquired the lock between scan and repair
                stale.write_text(json.dumps({"pid": 4242}), encoding="utf-8")
                return False
            return True

        rep = self.tick(alive=alive)
        self.assertTrue(stale.exists())
        self.assertEqual([r for r in rep["repairs"] if r["action"] == "clear_lock"], [])


class BlockedRecheckTest(Base):
    def test_blocked_piece_guard_recheck_skips_resume(self):
        p = self.od / "plans" / "W-X.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"work_id": "W-X", "state": "blocked", "note": "worker timed out",
                                 "count": 1, "briefs": []}), encoding="utf-8")
        orig = sh._wf.relaunch_block_reason
        calls = []

        def fake(plan, rec, now):
            calls.append(1)
            return None if len(calls) == 1 else "limit reached"

        sh._wf.relaunch_block_reason = fake
        try:
            rep = self.tick()
        finally:
            sh._wf.relaunch_block_reason = orig
        self.assertEqual(json.loads(p.read_text(encoding="utf-8"))["state"], "blocked")
        self.assertEqual([r for r in rep["repairs"] if r["action"] == "resume_piece"], [])
        self.assertFalse((self.od / "hyper-state.json").exists())


if __name__ == "__main__":
    unittest.main()
