"""Offline routing and SSH guard regression tests."""
import base64
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dispatcher as d


class ScarGuard(unittest.TestCase):
    def setUp(self):
        self.cfg = dict(d.DEFAULT_CFG, provider_health_enabled=False,
                        devices={n: {"ssh": n} for n in ("nuc", "scar", "acer")})
        self.router = object.__new__(d.D)
        self.router.jobs = {}
        self.router.last_launch = {}
        self.router.reports = {n: dict(worker_alive=True, ram=90 if n == "nuc" else 20)
                               for n in self.cfg["devices"]}

    def pick(self, difficulty, title):
        return self.router.pick(self.cfg, dict(id="test", title=title, difficulty=difficulty))

    def test_busy(self):
        for field in ("busy_app", "unreal_or_blender_running"):
            self.router.reports["scar"] = dict(worker_alive=True, ram=10, **{field: True})
            for title in ("ordinary", "Unreal Engine", "Blender", "swarm child", "reassemble"):
                self.assertEqual(self.pick("easy", title), "acer")
                self.assertIsNone(self.pick("hard", title))
            self.router.reports["acer"]["ram"] = 95
            self.assertIsNone(self.pick("easy", "ordinary"))
            self.router.reports["acer"]["ram"] = 20
        self.router.reports["nuc"]["ram"] = 20
        self.assertEqual(self.pick("hard", "Unreal Engine"), "nuc")

    @patch.object(d, "log")
    @patch.object(d, "run")
    def test_probe(self, run, log):
        dev = self.cfg["devices"]["scar"]
        for result in [(1, "", ""), (0, "unknown", ""), (0, "busy", ""), TimeoutError()]:
            run.side_effect = [result]
            with patch.object(d, "report", return_value=dict(worker_alive=True, ram=20)):
                self.router.reports["scar"] = d.guarded_report(self.cfg, "scar", dev)
            self.assertIsNone(self.pick("hard", "ordinary"))
        self.assertEqual(log.call_count, 4)
        run.side_effect = [(0, "clear", "")]
        with patch.object(d, "report", return_value=dict(worker_alive=True, ram=20)):
            self.router.reports["scar"] = d.guarded_report(self.cfg, "scar", dev)
        script = base64.b64decode(run.call_args.args[0][-1].split()[-1]).decode("utf-16le")
        for name in ("UnrealEditor", "UnrealEditor-Cmd", "UE4Editor", "UE5Editor",
                     "UnrealBuildTool", "ShaderCompileWorker", "CrashReportClientEditor", "blender"):
            self.assertIn("'" + name + "'", script)
        self.assertEqual(self.pick("hard", "ordinary"), "scar")
        self.assertEqual(self.pick("easy", "Unreal Engine"), "scar")
        self.router.reports["acer"]["ram"] = 90
        self.assertEqual(self.pick("easy", "ordinary"), "scar")
        run.side_effect = [(0, "busy", "")]
        with patch.object(d, "push_brief") as push:
            self.assertFalse(self.router.launch(self.cfg, dict(id="test", difficulty="hard"), "scar"))
            push.assert_not_called()
        run.side_effect = [(0, "", ""), (0, "busy", "")]
        self.assertFalse(d.push_brief("scar", dev, "test", "brief.md", self.cfg))
        script = base64.b64decode(run.call_args.args[0][-1].split()[-1]).decode("utf-16le")
        self.assertIn("Remove-Item -LiteralPath", script)
        self.assertIn("Move-Item -LiteralPath", script)


if __name__ == "__main__":
    unittest.main()
