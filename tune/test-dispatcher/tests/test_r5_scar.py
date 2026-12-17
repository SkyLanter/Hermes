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
        self.router.collect(self.cfg)
        self.assertEqual(job["state"], "publish-unknown")
        self.router.reports["scar"] = w.report()
        self.router.collect(self.cfg)
        self.assertEqual((job["state"], job["key"], job["attempt"]), ("running", "test__a1", 1))

    def test_pickup(self):
        cfg = dict(job_profile="hermes-tune", hermes_cmd=["fake"])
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

    def test_smoke(self):
        self.cfg["smoke_only_allowlist"] = ["smoke-one", "other-"]
        self.assertTrue(d.smoke_allowed(self.cfg, "other-two"))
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
