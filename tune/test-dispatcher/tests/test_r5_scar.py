import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dispatcher as d
import worker as w


class Scar(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = self.root = Path(tmp.name)
        self.cfg = dict(d.DEFAULT_CFG, devices={"scar": {"ssh": "scar"}})
        self.router = object.__new__(d.D)
        self.router.jobs = {}
        self.router.reports = {"scar": {"pending": [], "jobs": {}}}
        self.router.last_launch = {}
        self.router.save = Mock()
        self.router.mark_attempt = Mock()
        self.router.jstatus = Mock()
        for p in (patch.multiple(d, log=Mock(), slack=Mock(), QUEUE=root, SHARED=root, PAUSED=root / "paused"),
                  patch.multiple(w, INBOX=root, JOBS=root, STATE=root, CFG=root / "worker.json",
                                 ram_pct=Mock(return_value=10), log=Mock())):
            p.start()
            self.addCleanup(p.stop)

    def test_unknown_reserves_capacity(self):
        for name, gate in (("nuc", 80), ("scar", 85), ("acer", 85)):
            self.cfg["devices"] = {name: dict(ram_gate_pct=gate)}
            job = dict(state="publish-unknown", device=name, difficulty="easy", started=1)
            self.router.jobs = {"a": job}
            cost = d.ram_cost_pct(job, self.cfg)
            self.router.reports[name] = dict(worker_alive=True, busy_app=False, ram=gate-cost-0.1, ram_gb=64)
            st = self.router.device_states(self.cfg, now=500)[name]
            self.assertEqual((st["running"], st["pending_pct"]), (1, cost))
            self.assertTrue(d.device_check(self.cfg, job, name, dict(st, pending_pct=0), 500)[0])
            self.assertFalse(d.device_check(self.cfg, job, name, st, 500)[0])
            self.cfg["devices"][name]["max_jobs"] = 1
            self.assertIn("max_jobs", d.device_check(self.cfg, job, name, dict(st, ram=10), 500)[1])

    def test_cancel_unknown_after_restart(self):
        import swarm
        key = "child__a1"
        for positive in (True, False):
            parent = dict(id="parent", state="swarming", swarm=dict(children=["child", "sibling"]))
            child = dict(id="child", state="publish-unknown", swarm_parent="parent", device="scar",
                         key=key, publication=dict(previous=dict(state="queued"), stage="a"*32+".tmp"))
            with patch.multiple(d, STATEF=self.root / "saved", cfg=lambda: self.cfg, notify_thread=Mock(),
                                kill_pid=Mock(return_value=True), fence_stage=Mock(return_value=True),
                                report=Mock(return_value=dict(pending=[], jobs={}))):
                router = d.D()
                router.jstatus = Mock()
                router.jobs = dict(parent=parent, child=child, sibling=dict(state="failed"))
                swarm.tick(router, self.cfg, d)
                restarted = d.D()
                restarted.jstatus = Mock()
                held = restarted.jobs["child"]
                self.assertTrue(held["cancel_requested"])
                restarted.reports["scar"] = dict(pending=[], jobs={key: dict(state="running", pid=3)} if positive else {})
                restarted.collect(self.cfg)
                self.assertEqual(held["state"], "cancelled")
                self.assertEqual(d.kill_pid.called, positive)
                self.assertFalse(restarted.launch(self.cfg, held, "scar"))

    def test_cancel_pending_retries_lost_fence_ack(self):
        key = "child__a1"
        child = dict(id="child", state="publish-unknown", device="scar", key=key,
                     swarm_parent="parent", publication=dict(stage="a"*32+".tmp"))
        self.router.jobs = dict(child=child, parent=dict(state="needs-retard", swarm=dict(closed=True)))
        self.router.reports["scar"]["pending"] = [key]
        with patch.object(d, "run", side_effect=[(1, "", ""), (0, "fenced", "")]) as run, \
                patch.object(d, "report", return_value=dict(pending=[], jobs={})):
            self.router.collect(self.cfg)
            self.assertEqual(child["state"], "publish-unknown")
            self.router.reports["scar"]["pending"] = []
            self.router.collect(self.cfg)
            self.assertEqual(child["state"], "cancelled")
            self.assertEqual(run.call_count, 2)

    def test_minimum(self):
        self.cfg["scar_guard_processes"] = ["bLeNDer.EXE", "Other.eXe"]
        self.assertEqual(d.validate_scar_guard(self.cfg), (*w.SCAR_MINIMUM, "Other"))
        self.assertEqual(len(w.SCAR_MINIMUM), 8)

    def test_lost_ack(self):
        job = dict(id="test", state="queued", difficulty="hard", title="test", history=[])
        self.router.jobs["test"] = job
        rep = self.router.reports["scar"]
        replies = iter(["clear", ""])

        def transport(*args):
            reply = next(replies, None)
            if reply is None:
                (self.root / "test__a1.md").write_text("published")
                raise TimeoutError()
            return 0, reply, ""

        with patch.object(d, "run", side_effect=transport):
            self.assertFalse(self.router.launch(self.cfg, job, "scar"))
        self.assertEqual(job["state"], "publish-unknown")
        self.assertFalse(self.router.launch(self.cfg, job, "nuc"))
        rep["jobs"]["test__a2"] = {"state": "running"}
        with patch.object(d, "run", return_value=(0, "", "")):
            self.router.collect(self.cfg)
        self.assertEqual(job["state"], "publish-unknown")
        self.router.reports["scar"] = w.report()
        self.router.collect(self.cfg)
        self.assertEqual((job["state"], job["key"], job["attempt"]), ("running", "test__a1", 1))

    def test_restart_after_publication(self):
        job = dict(id="test", state="queued", difficulty="hard", title="test", history=[])
        self.router.jobs["test"] = job
        del self.router.save

        def publish(*args):
            (self.root / "test__a1.md").write_text("published")
            raise SystemExit()

        with patch.multiple(d, STATEF=self.root / "saved", cfg=lambda: self.cfg,
                            scar_busy=Mock(return_value=False), push_brief=publish):
            with self.assertRaises(SystemExit):
                self.router.launch(self.cfg, job, "scar")
            router = d.D()
            router.jstatus = router.mark_attempt = Mock()
            held = router.jobs["test"]
            self.assertEqual((held["state"], held["device"], held["key"]),
                             ("publish-unknown", "scar", "test__a1"))
            self.assertFalse(router.launch(self.cfg, held, "scar"))
            router.reports["scar"] = w.report()
            router.collect(self.cfg)
            self.assertEqual((held["state"], held["attempt"]), ("running", 1))

    def test_cancel_before_delayed_rename(self):
        job = dict(id="test", state="queued", difficulty="hard", title="test", history=[])
        self.router.jobs["test"] = job
        with patch.object(d, "run", side_effect=[(0, "clear", ""), (0, "", ""), (1, "", "")]):
            self.router.launch(self.cfg, job, "scar")
        stage = self.root / job["publication"]["stage"]
        stage.write_text("brief")

        def cancel(cmd, timeout):
            import base64
            script = base64.b64decode(cmd[-1].split()[-1]).decode("utf-16le")
            self.assertIn(stage.name + ".cancelled", script)
            self.assertIn("test__a1.md", script)
            stage.rename(self.root / (stage.name + ".cancelled"))
            return 0, "fenced", ""

        with patch.object(d, "run", side_effect=cancel), patch.object(d, "report", return_value=w.report()):
            self.router.collect(self.cfg)
        self.assertEqual(job["state"], "queued")
        with self.assertRaises(FileNotFoundError):
            stage.rename(self.root / "test__a1.md")
        with patch.object(d, "scar_busy", return_value=False), patch.object(d, "push_brief", return_value=True):
            self.router.launch(self.cfg, job, "scar")
        self.assertEqual(job["key"], "test__a1")

    def test_pickup(self):
        cfg = dict(job_profile="hermes-tune", hermes_cmd=["fake"],
                   tools_dir=str(Path(__file__).resolve().parents[2] / "tools-b"))
        (self.root / "scar-processes.txt").write_text("blender")
        brief = self.root / "test__a1.md"
        brief.write_text("test")
        with patch.object(w.subprocess, "run") as probe, patch.object(w.subprocess, "Popen") as start:
            probe.return_value.stdout = "UnRealEditor.EXE\n"
            self.assertFalse(w.start_job(brief.stem, brief, cfg))
            self.assertTrue(w.report()["unreal_or_blender_running"])
            probe.side_effect = TimeoutError()
            self.assertFalse(w.start_job(brief.stem, brief, cfg))
            self.assertIsNone(w.report()["busy_app"])
            self.assertIn("probe failed", d.busy_reason(w.report()))
            start.assert_not_called()
            self.assertEqual(brief.read_text(), "test")

            probe.side_effect = None
            probe.return_value.stdout = "explorer\n"
            start.return_value.pid = 123
            with patch.dict(w.RUNNING), patch.object(w, "schedule_job_title"), patch.object(w, "init_heartbeat"):
                self.assertTrue(w.start_job(brief.stem, brief, cfg))
                self.assertFalse(brief.exists())
                start.assert_called_once()
                self.assertEqual(start.call_args.kwargs["env"]["HERMES_DEVICE_ROUTER_JOB"], "test__a1")

    def test_smoke(self):
        self.cfg["smoke_only_allowlist"] = ["smoke-one", "other-", "other*"]
        self.assertFalse(d.smoke_allowed(self.cfg, "other-two"))
        for name in ("proto.md", "smoke-one.md", "smoke-one-extra.md"):
            f = self.root / name
            f.write_text("test")
            os.utime(f, (1, 1))
        self.router.normalize_proto_briefs(self.cfg)
        self.router.intake(self.cfg)
        self.assertEqual((self.root / "proto.md").read_text(), "test")
        self.assertTrue((self.root / "smoke-one-extra.md").exists())
        self.assertFalse((self.root / "smoke-one.md").exists())
        self.assertEqual(len(self.router.jobs), 1)


if __name__ == "__main__":
    unittest.main()
