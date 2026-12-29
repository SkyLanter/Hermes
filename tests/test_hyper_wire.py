"""Tests for the PR #20 review fixes: live host wiring and the wake change report.

Covers: hyper_proactive.dispatch_ready dispatches through hyper_active.dispatch_open,
orchestrator.advance calls hyper_wire.host_tick (wake changes, workflow relaunch through
real plan files), and restricted host names are refused.
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "orchestrator"))
import hyper_active as h  # noqa: E402
import hyper_proactive as hp  # noqa: E402
import hyper_wire as hw  # noqa: E402


class HostWireTest(unittest.TestCase):
    def test_dispatch_ready_uses_dispatch_open(self):
        with tempfile.TemporaryDirectory() as d:
            q = Path(d)
            plan = {"work_id": "W-1", "briefs": [{"stem": "a-p1", "phase": 1}, {"stem": "b-p1", "phase": 1}]}
            wrote = []

            def writer(b, target):
                wrote.append(b["stem"])
                target.write_text("brief", encoding="utf-8")

            health = {"ok": True, "workers": ["nuc2"], "why": "ok"}
            out = hp.dispatch_ready(plan, {}, q, writer, slots=1, health=health)
            self.assertEqual(out, ["a-p1"])
            self.assertEqual(wrote, ["a-p1"])
            self.assertTrue(plan["briefs"][0]["queued"])
            self.assertFalse(plan["briefs"][1].get("queued"))
            out2 = hp.dispatch_ready(plan, {}, q, writer, slots=2, health=health)
            self.assertEqual(out2, ["b-p1"])
            # A restricted worker host is refused by dispatch_open: nothing is written.
            plan2 = {"work_id": "W-2", "briefs": [{"stem": "c-p1", "phase": 1}]}
            bad = {"ok": True, "workers": ["scar"], "why": "ok"}
            self.assertEqual(hp.dispatch_ready(plan2, {}, q, writer, slots=1, health=bad), [])
            self.assertFalse(plan2["briefs"][0].get("queued"))

    def test_host_tick_wake_and_relaunch(self):
        with tempfile.TemporaryDirectory() as d:
            root, od = Path(d), Path(d) / "orchestrator"
            (od / "plans").mkdir(parents=True)
            q = root / "queue"
            q.mkdir()
            pf = od / "plans" / "W-1.json"
            pf.write_text(json.dumps({"work_id": "W-1", "state": "blocked", "note": "worker timed out",
                                      "briefs": [], "count": 1}), encoding="utf-8")
            log = []
            r1 = hw.host_tick(root, q, log=log.append, now=100)
            self.assertEqual(r1["wake"], [])
            # Workflow adapter flips the blocked transient plan back to running on disk.
            self.assertEqual(json.loads(pf.read_text())["state"], "running")
            self.assertTrue((od / "hyper-state.json").exists())
            # Next tick: a real plan state change is reported at once.
            plan = json.loads(pf.read_text())
            plan["state"] = "done"
            pf.write_text(json.dumps(plan), encoding="utf-8")
            log2 = []
            r2 = hw.host_tick(root, q, log=log2.append, now=200)
            self.assertEqual(r2["wake"], ["plans"])
            self.assertIn("HYPER CHANGE plans", log2)

    def test_host_tick_providers_and_bad_entries(self):
        with tempfile.TemporaryDirectory() as d:
            root, od = Path(d), Path(d) / "orchestrator"
            od.mkdir(parents=True)
            q = root / "queue"
            q.mkdir()
            (od / "providers.json").write_text(json.dumps([
                {"name": "slow", "latency_ms": 900}, {"name": "fast", "latency_ms": 100},
                {"name": "broken", "latency_ms": None}, "junk"]), encoding="utf-8")
            r = hw.host_tick(root, q, now=100)
            self.assertEqual(r["provider_order"], ["fast", "slow"])
            self.assertIsNone(r["route_error"])

    def test_host_tick_review_flow_end_to_end(self):
        with tempfile.TemporaryDirectory() as d:
            root, od, q, res = Path(d), Path(d) / "orchestrator", Path(d) / "queue", Path(d) / "results"
            od.mkdir()
            (od / "plans").mkdir()
            q.mkdir()
            res.mkdir()
            sha, sha2 = "a" * 40, "b" * 40
            prs = od / "prs.json"
            prs.write_text(json.dumps([{"number": 20, "state": "OPEN", "isDraft": False, "headRefOid": sha}]),
                           encoding="utf-8")
            brief = q / "pr-review-20-aaaaaaaa.md"
            # 1. New priority PR, no job folder: exactly one review brief is written.
            hw.host_tick(root, q, results_root=res, now=100)
            self.assertTrue(brief.exists())
            hw.host_tick(root, q, results_root=res, now=200)
            self.assertEqual(sorted(x.name for x in q.glob("*.md")), ["pr-review-20-aaaaaaaa.md"])
            # 2. Router picked the brief up and the job is running: no requeue after 7200s.
            brief.unlink()
            job = res / "20261226-180000-pr-review-20-aaaaaaaa"
            job.mkdir()
            (job / "status.json").write_text(json.dumps({"state": "running"}), encoding="utf-8")
            hw.host_tick(root, q, results_root=res, now=100 + 7200)
            self.assertEqual(list(q.glob("*.md")), [])
            # 3. done.json marks the review done and no brief is written.
            (job / "done.json").write_text("{}", encoding="utf-8")
            hw.host_tick(root, q, results_root=res, now=100 + 7300)
            self.assertEqual(list(q.glob("*.md")), [])
            # 4. A new head sha gets a new brief.
            prs.write_text(json.dumps([{"number": 20, "state": "OPEN", "isDraft": False, "headRefOid": sha2}]),
                           encoding="utf-8")
            hw.host_tick(root, q, results_root=res, now=100 + 7400)
            self.assertEqual(sorted(x.name for x in q.glob("*.md")), ["pr-review-20-bbbbbbbb.md"])

    def test_host_tick_abort_stops_queue_write(self):
        with tempfile.TemporaryDirectory() as d:
            root, od, q, res = Path(d), Path(d) / "orchestrator", Path(d) / "queue", Path(d) / "results"
            od.mkdir()
            (od / "plans").mkdir()
            q.mkdir()
            res.mkdir()
            sha = "a" * 40
            (od / "prs.json").write_text(json.dumps(
                [{"number": 20, "state": "OPEN", "isDraft": False, "headRefOid": sha}]), encoding="utf-8")

            class LeaseLost(RuntimeError):
                _lease_lost = True

            def abort():
                raise LeaseLost("lease lost")

            with self.assertRaises(LeaseLost):
                hw.host_tick(root, q, results_root=res, now=100, abort=abort)
            self.assertEqual(list(q.glob("*.md")), [], "abort must stop the review queue write")

    def test_host_ops_review_checks_abort_before_write(self):
        with tempfile.TemporaryDirectory() as d:
            od, q = Path(d) / "orchestrator", Path(d) / "queue"
            od.mkdir()
            q.mkdir()

            class LeaseLost(RuntimeError):
                _lease_lost = True

            def abort():
                raise LeaseLost("lease lost")

            ops = hw.HostOps(od, q, {}, abort=abort)
            with self.assertRaises(LeaseLost):
                ops.review(20, "a" * 40)
            self.assertEqual(list(q.glob("*.md")), [])

    def test_boss_ok_comes_only_from_boss_ok_file(self):
        prs = [{"number": 20, "headRefOid": "a" * 40, "boss_ok": True, "boss_ok_sha": "a" * 40}]
        hw.apply_boss_ok(prs, {})
        self.assertNotIn("boss_ok", prs[0])
        self.assertNotIn("boss_ok_sha", prs[0])
        hw.apply_boss_ok(prs, {"20": "b" * 40})
        self.assertEqual((prs[0]["boss_ok"], prs[0]["boss_ok_sha"]), (True, "b" * 40))

    def test_host_tick_merges_only_with_boss_ok_file(self):
        with tempfile.TemporaryDirectory() as d:
            root, od, q = Path(d), Path(d) / "orchestrator", Path(d) / "queue"
            od.mkdir()
            (od / "plans").mkdir()
            q.mkdir()
            sha, other = "a" * 40, "b" * 40
            sig = ("Reviewer: r1\nModel: opus\nCommit reviewed: {sha}\nDate (PT): 2026-12-26 03:00\n"
                   "Verdict: PASS\nSigned-off: r1").format(sha=sha)
            prs = od / "prs.json"
            prs.write_text(json.dumps([{
                "number": 20, "state": "OPEN", "isDraft": False, "headRefOid": sha,
                "baseRefName": "main", "files": ["orchestrator/x.py"], "mergeable": True,
                "body": sig, "boss_ok": True, "boss_ok_sha": sha,
            }]), encoding="utf-8")
            (od / "review-signatures.json").write_text(json.dumps({"20": {
                "reviewer": "r1", "model": "opus", "commit": sha,
                "date": "2026-12-26 03:00", "verdict": "PASS", "signed_off": "r1",
            }}), encoding="utf-8")
            merged = []
            orig_merge, orig_checks = hw.HostOps.merge, hw.HostOps.checks_for
            hw.HostOps.merge = lambda self, n, s: merged.append((n, s))
            hw.HostOps.checks_for = lambda self, n, s=None: [{"conclusion": "SUCCESS"}]
            try:
                # prs.json claims Boss OK, but no boss-ok.json: no merge.
                hw.host_tick(root, q, now=100)
                self.assertEqual(merged, [])
                # boss-ok.json bound to another sha: still no merge.
                (od / "boss-ok.json").write_text(json.dumps({"20": other}), encoding="utf-8")
                hw.host_tick(root, q, now=200)
                self.assertEqual(merged, [])
                # boss-ok.json bound to the head sha: merge goes through.
                (od / "boss-ok.json").write_text(json.dumps({"20": sha}), encoding="utf-8")
                hw.host_tick(root, q, now=300)
                self.assertEqual(merged, [(20, sha)])
            finally:
                hw.HostOps.merge, hw.HostOps.checks_for = orig_merge, orig_checks

    def test_wake_restricted_label_and_transient_killed(self):
        self.assertTrue(h.wf.is_restricted_host("scar.local"))
        self.assertTrue(h.wf.is_restricted_host("nuc-1.local"))
        self.assertFalse(h.wf.is_restricted_host("nuc2"))
        self.assertEqual(h.dispatch_open([{"id": "A"}], [{"host": "192.168.1.5", "name": "scar"}],
                                         lambda w: 1, lambda host, i: None), [])
        self.assertEqual(h.dispatch_open([{"id": "A"}], [{"name": "nuc2"}],
                                         lambda w: 1, lambda host, i: None), [("nuc2", "A")])
        self.assertFalse(h.wf.relaunch_block_reason(
            {"work_id": "W-1", "state": "blocked", "note": "killed by Boss"}, {}, 100) is None)

    def test_dispatch_start_error_is_logged(self):
        logs = []
        q = [{"id": "A"}]
        h.dispatch_open(q, [{"host": "nuc2"}], lambda w: 1,
                        lambda host, i: (_ for _ in ()).throw(RuntimeError("spawn")), log=logs.append)
        self.assertEqual(logs, ["DISPATCH ERROR nuc2 RuntimeError"])
        self.assertEqual([i["id"] for i in q], ["A"])
        self.assertEqual(q[0]["retries"], 1)
        self.assertIn("nuc2", q[0]["retry_hosts"])

    def test_manager_route_fastest_then_429_failover(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "orchestrator").mkdir()
            (root / "orchestrator" / "providers.json").write_text(json.dumps([
                {"name": "fast", "flag": "custom:fast", "latency_ms": 50},
                {"name": "slow", "flag": "custom:slow", "latency_ms": 500}]), encoding="utf-8")
            seen = []
            cmd = ["hermes", "chat", "--provider", "custom:orig", "-m", "x"]

            def run(c):
                seen.append(c[c.index("--provider") + 1])
                if c[c.index("--provider") + 1] == "custom:fast":
                    raise hw.RateLimited("429")
                return b"planned"

            used, out = hw.manager_route(root, cmd, run, now=100)
            self.assertEqual((used, out), ("slow", b"planned"))
            self.assertEqual(seen, ["custom:fast", "custom:slow"])
            saved = json.loads((root / "orchestrator" / "hyper-state.json").read_text())
            self.assertEqual(saved["route"]["cooldown"]["fast"], 160)
            # Next call skips the cooling fast provider; cooled provider comes back after 60s.
            used2, _ = hw.manager_route(root, cmd, lambda c: b"ok", now=130)
            self.assertEqual(used2, "slow")
            used3, _ = hw.manager_route(root, cmd, lambda c: b"ok", now=160)
            self.assertEqual(used3, "fast")

    def test_host_ops_review_done_and_active(self):
        with tempfile.TemporaryDirectory() as d:
            root, od, q, res = Path(d), Path(d) / "od", Path(d) / "q", Path(d) / "res"
            for p in (od, q, res):
                p.mkdir()
            ops = hw.HostOps(od, q, {}, results_root=res)
            sha = "a" * 40
            # No job folder and no queued brief: not active (a new review must be requested).
            self.assertFalse(ops.review_active(20, sha))
            self.assertFalse(ops.review_done(20, sha))
            # Brief still in the queue: active.
            (q / "pr-review-20-aaaaaaaa.md").write_text("brief", encoding="utf-8")
            self.assertTrue(ops.review_active(20, sha))
            (q / "pr-review-20-aaaaaaaa.md").unlink()
            # Router-style job folder: timestamp prefix, stem suffix.
            job = res / "20261226-180000-pr-review-20-aaaaaaaa"
            job.mkdir()
            (job / "status.json").write_text(json.dumps({"state": "running"}), encoding="utf-8")
            self.assertTrue(ops.review_active(20, sha))
            self.assertFalse(ops.review_done(20, sha))
            (job / "done.json").write_text("{}", encoding="utf-8")
            self.assertTrue(ops.review_done(20, sha))
            self.assertFalse(ops.review_active(20, sha))
            # A PASS signature for this sha also marks the review done.
            sig = {"reviewer": "r", "model": "opus", "date": "2026-12-26 10:00",
                   "verdict": "PASS", "signed_off": "r", "commit": sha}
            (od / "review-signatures.json").write_text(json.dumps({"21": sig}), encoding="utf-8")
            self.assertTrue(ops.review_done(21, sha))
            self.assertFalse(ops.review_done(21, "b" * 40))

    def test_completed_review_is_not_requested_again(self):
        w = h.wf
        calls = []

        class Ops:
            def review(self, n, s):
                calls.append((n, s))
            def review_done(self, n, s):
                return True

        st = {}
        out = w.auto_review([{"number": 20, "state": "OPEN", "isDraft": False, "headRefOid": "a" * 40}],
                            st, Ops().review, now=100, done=Ops().review_done)
        self.assertEqual(out, [])
        out = w.auto_review([{"number": 20, "state": "OPEN", "isDraft": False, "headRefOid": "a" * 40}],
                            st, Ops().review, now=100 + 7200, done=Ops().review_done)
        self.assertEqual(out, [])
        self.assertEqual(calls, [])
        self.assertEqual(st["reviews"]["20"]["status"], "done")

    def test_advance_calls_host_tick(self):
        import os
        import types
        orch_dir = Path(__file__).resolve().parents[1] / "orchestrator"
        src = Path(os.environ.get("ORCH_SRC_DIR", str(orch_dir)))
        if str(src) not in sys.path:
            sys.path.insert(0, str(src))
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
        with tempfile.TemporaryDirectory() as d:
            root, od, q, res = Path(d), Path(d) / "orchestrator", Path(d) / "queue", Path(d) / "results"
            (od / "plans").mkdir(parents=True)
            od.mkdir(exist_ok=True)
            q.mkdir()
            res.mkdir()
            pf = od / "plans" / "W-9.json"
            pf.write_text(json.dumps({"work_id": "W-9", "state": "blocked", "note": "worker timed out",
                                      "briefs": [], "count": 1}), encoding="utf-8")
            logs = []
            orchestrator.advance(root, q, res, logs.append, None)
            self.assertTrue((od / "hyper-state.json").exists())
            plan = json.loads(pf.read_text())
            self.assertEqual(plan["state"], "running")
            plan["state"] = "done"
            pf.write_text(json.dumps(plan), encoding="utf-8")
            logs2 = []
            orchestrator.advance(root, q, res, logs2.append, None)
            self.assertIn("HYPER CHANGE plans", logs2)


if __name__ == "__main__":
    unittest.main()
