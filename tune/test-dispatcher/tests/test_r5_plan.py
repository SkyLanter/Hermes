"""Linux-safe round 5 plan regressions. Run directly with python3."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

from test_r3_plan import TEXT, S2, S6, S8, S9, S12, S13, in_order


class RoundFive(unittest.TestCase):
    def test_x1_runtime_verification(self):
        x1 = S6.split("### 6.2 ")[1].split("### 6.3 ")[0]
        values = {k: float(v) for k, v in re.findall(r"^  (\w+): ([0-9.]+)$", x1, re.M)}
        trigger, tail = re.findall(r"`(min\([^`]+\))`", x1)[:2]
        for ctx, expected in [(512000, 102400), (640000, 128000), (1000000, 128000)]:
            scope = dict(values, context_length=ctx, min=min, int=int, __builtins__={})
            self.assertEqual(eval(trigger, scope), 256000)
            self.assertEqual(eval(tail, scope), expected)
        self.assertEqual(values["proactive_prune_tokens"], 0)
        self.assertIn("ctx >= 640000", x1)
        self.assertIn("HOLDS acceptance", x1)

    def test_delayed_publication_blocks_rollback(self):
        check = re.search(r'python -c "(import json,sys; jobs=.*?)"', S9)[1]
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "state"
            job = dict(state="publish-unknown", device="scar", key="test__a1")
            worker = re.search(r'-c "(import json,sys; r=json.load\(sys.stdin\).*?)"', S9)[1]
            in_order(S9, "while ($true)", "\n  Assert-PublicationDrain", "ROLLBACK-DRAINED",
                     "\nAssert-PublicationDrain", "state-at-rollback.json")
            for pending in ([], [], ["test__a1"]):
                remote = subprocess.run([sys.executable, "-c", worker], text=True, capture_output=True,
                                        input=json.dumps(dict(pending=pending, jobs={}, running=0)))
                self.assertEqual(remote.returncode == 0, not pending)
                path.write_text(json.dumps(dict(jobs=dict(test=job))))
                result = subprocess.run([sys.executable, "-c", check, str(path)], capture_output=True)
                self.assertEqual(result.returncode, 1, pending)
                self.assertIn(b"test__a1", result.stdout)
            job["state"] = "done"
            path.write_text(json.dumps(dict(jobs=dict(test=job))))
            subprocess.run([sys.executable, "-c", check, str(path)], check=True)

    def test_intake_contract_without_watcher(self):
        stems = json.loads(re.search(r'^c\["smoke_only_allowlist"\] = (.*)$', S6, re.M)[1])
        self.assertEqual(stems, ["smoke-merge-stub", "smoke-laptop-acer", "smoke-laptop-scar"])
        self.assertIn("exact listed filename stems", S6)
        self.assertIn("watcher stopped", S8)
        in_order(S8, "#### 8.5b D step 9", "#### 8.5c", "Stop-Process -Id $dp",
                 "del c['smoke_only_allowlist']", "Start-Process -FilePath $pyw")
        # Simulate the documented intake filter without launching any watcher.
        with tempfile.TemporaryDirectory() as td:
            q = Path(td) / "queue"
            q.mkdir()
            for stem in ("ordinary", "smoke-laptop-acer-extra", "smoke-laptop-acer"):
                f = Path(td) / (stem + ".md")
                f.write_text("tiny")
                os.utime(f, (1, 1))
                f.rename(q / f.name)
            self.assertEqual([f.stem for f in q.glob("*.md") if f.stem in stems], ["smoke-laptop-acer"])

    def test_drain(self):
        checks = re.findall(r'-c "(import json,sys; r=json.load\(sys.stdin\).*?)"', S9)
        self.assertEqual(len(checks), 2)
        self.assertEqual(checks[0], checks[1])
        in_order(S9, '$busy += "$m unresolved"', '$busy += "$m busy or unresolved"', "ROLLBACK-DRAINED",
                 "9.6 Laptop rollback", "unresolved laptop drain", "Disable-ScheduledTask")
        idle = dict(jobs={}, pending=[], running=0)
        for report in [idle, None, {}, dict(idle, running=False), dict(idle, running=1),
                       dict(idle, pending=["x"]), dict(idle, jobs={"x": {"state": "running"}})]:
            result = subprocess.run([sys.executable, "-c", checks[0]], text=True,
                                    input=json.dumps(report) if report is not None else "",
                                    capture_output=True)
            self.assertEqual(result.returncode == 0, report is idle, report)

    def test_scar(self):
        in_order(S9, 'Copy-Item "$bk\\config.json"', "['disabled']=True", "9.7 Start",
                 "['scar']['disabled'] is True", "Start-Process -FilePath $pyw")
        self.assertIn("until a working guard is deployed", S9)

    def test_tools_with_unrelated_preexisting_file(self):
        loop = "foreach ($file in 'jobtypes.py','job-types.json')"
        for section in (S12, S9):
            self.assertEqual(section.count(loop), 2)
        self.assertEqual(S12.count("Test-Path $toolsDir -PathType Container"), 2)
        for block in S9.split("$backupTools = ")[1:]:
            restore = block.split("[IO.Directory]::Delete($toolsDir)")[0]
            in_order(restore, loop, r'Remove-Item "$toolsDir\$file"', "EXISTED", "Get-ChildItem $toolsDir -Force")
            self.assertNotIn("-Recurse", restore)
            managed = re.findall("'([^']+)'", restore[restore.index(loop):].splitlines()[0])
            self.assertEqual({"local.py", *managed} - set(managed), {"local.py"})

    def test_scp_before_move(self):
        for section in (S2, S13):
            in_order(section, "SCP staging 12.1c", "NUC install 12.2")
        in_order(S12, "### 12.1c", "scp C:/AI/device-router/worker.py.new",
                 "scp C:/AI/device-router/worker-live-hash.txt", "### 12.2",
                 r"Move-Item -Force C:\AI\device-router\worker.py.new")

    def test_notes(self):
        self.assertEqual(S8.count('config-reconcile.json" -Raw | ConvertFrom-Json).sha256_after'), 3)
        self.assertIn("name==before_version", S6)
        self.assertNotIn("CompareOrdinal", S9)
        self.assertIn("setup-laptop-slave-profile.ps1", TEXT.split("## 16. Source hashes")[1])


if __name__ == "__main__":
    unittest.main()
