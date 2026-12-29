"""Tests for model-routed jobs in device-router/dispatcher.py.

Run from the repo root:
    python -m unittest discover -s device-router/tests -p "test_model_route_dispatch.py" -v
"""
import copy
import importlib.util
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
TMP = tempfile.mkdtemp(prefix="dr-model-route-")
os.environ["DEVICE_ROUTER_BASE"] = str(Path(TMP) / "base")
os.environ["DEVICE_ROUTER_SHARED"] = str(Path(TMP) / "shared")
os.environ["DEVICE_ROUTER_JOBS_LOCAL"] = str(Path(TMP) / "jobs-local")
os.environ["DEVICE_ROUTER_HERMES_HOME"] = str(Path(TMP) / "hermes-home")


def load_mod(name, path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


disp = load_mod("staged_dispatcher_model_route", REPO / "device-router" / "dispatcher.py")
mr = load_mod("staged_model_route", REPO / "orchestrator" / "model_route.py")


def make_cfg():
    c = copy.deepcopy(disp.DEFAULT_CFG)
    c["devices"] = {"nuc2": {"host": "nuc2", "enabled": True}}
    c["primary"] = "nuc2"
    c["balance_devices"] = ["nuc2"]
    c["difficulty_map"] = {"hard": ["nuc2"], "easy": ["nuc2"]}
    c["slack"] = dict(c["slack"], enabled=False)
    c["review"] = dict(c["review"], enabled=False)
    c["enabled"] = True
    return c


def make_job(jid, brief):
    d = disp.SHARED / jid
    d.mkdir(parents=True, exist_ok=True)
    (d / "brief.md").write_text(brief, encoding="utf-8")
    return {"id": jid, "title": jid, "difficulty": "hard", "review": False, "notify": False,
            "state": "queued", "attempt": 0, "counted_attempts": 0, "retries": 0,
            "review_loops": 0, "stage": "", "queued_at": time.time(), "game": "",
            "history": [], "attempts": []}


CLAUDE_BRIEF = "title: t\nmodel_route: claude-cli\nmodel_route_model: opus\n\nGOAL: do it\n"


class RoutedDispatchTests(unittest.TestCase):
    def setUp(self):
        self.c = make_cfg()
        self.d = disp.D()
        self.d.jobs = {}
        self.calls = []

        def fake_run(route, prompt, workdir=None, runner=None, cli=None, timeout=1800, mode="work"):
            self.calls.append({"route": route, "prompt": prompt, "workdir": workdir})
            return {"requested_provider": route["provider"], "requested_model": route["model"],
                    "command": ["claude", "-p", "--model", "opus", "--permission-mode", "acceptEdits"],
                    "cli_path": "C:/fake/claude.exe", "ran_provider": route["provider"],
                    "exit_code": 0, "stdout": "CLAUDE_OK", "stderr": "",
                    "started_at": 0, "ended_at": 0}

        self._orig_run = mr.run_routed_job
        mr.run_routed_job = fake_run
        self._orig_loader = disp._load_model_route
        disp._load_model_route = lambda: mr

    def tearDown(self):
        mr.run_routed_job = self._orig_run
        disp._load_model_route = self._orig_loader

    def test_routed_job_runs_via_named_cli_and_records_evidence(self):
        j = make_job("20261228-000001-claude", CLAUDE_BRIEF)
        self.d.jobs[j["id"]] = j
        ran = self.d.run_routed_jobs(self.c)
        self.assertEqual(ran, 1)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.calls[0]["route"]["provider"], "claude-cli")
        self.assertEqual(j["state"], "done")
        st = json.loads((disp.SHARED / j["id"] / "status.json").read_text(encoding="utf-8"))
        ev = st["model_route_evidence"]
        self.assertEqual(ev["ran_provider"], "claude-cli")
        self.assertEqual(ev["exit_code"], 0)
        self.assertTrue((disp.SHARED / j["id"] / "model-route-evidence.json").exists())
        self.assertTrue((disp.SHARED / j["id"] / "output.txt").exists())
        res = (disp.SHARED / j["id"] / "result.md").read_text(encoding="utf-8")
        self.assertIn("MODEL ROUTE EVIDENCE:", res)
        self.assertIn("ran=claude-cli", res)

    def test_codex_route_runs_codex(self):
        j = make_job("20261228-000002-codex", "title: t\nmodel_route: codex-cli\nmodel_route_model: gpt-5\n")
        self.d.jobs[j["id"]] = j
        self.d.run_routed_jobs(self.c)
        self.assertEqual(self.calls[0]["route"]["provider"], "codex-cli")
        self.assertEqual(self.calls[0]["route"]["model"], "gpt-5")
        self.assertEqual(j["state"], "done")

    def test_missing_cli_fails_loudly_no_worker_fallback(self):
        def bad_run(route, prompt, **kw):
            return {"requested_provider": route["provider"], "requested_model": route["model"],
                    "command": ["claude"], "cli_path": None, "ran_provider": None,
                    "exit_code": None, "error": "claude-cli CLI not found: 'claude'",
                    "stdout": "", "stderr": ""}
        mr.run_routed_job = bad_run
        j = make_job("20261228-000003-missing", CLAUDE_BRIEF)
        self.d.jobs[j["id"]] = j
        self.d.run_routed_jobs(self.c)
        self.assertEqual(j["state"], "failed")
        self.assertIn("did not run", j["reason"])
        self.assertNotIn(j.get("device"), ("nuc2", "nuc3"))

    def test_unknown_route_header_fails_loudly(self):
        j = make_job("20261228-000004-bogus", "title: t\nmodel_route: bogus-cli\n")
        self.d.jobs[j["id"]] = j
        self.d.run_routed_jobs(self.c)
        self.assertEqual(j["state"], "failed")
        self.assertIn("unknown model_route", j["reason"])

    def test_prepare_launch_refuses_routed_job(self):
        j = make_job("20261228-000005-guard", CLAUDE_BRIEF)
        self.d.jobs[j["id"]] = j
        prep = self.d._prepare_launch(self.c, j, "nuc2")
        self.assertIsNone(prep)
        self.assertEqual(j["state"], "failed")
        self.assertIn("model route", j["reason"])

    def test_plain_brief_is_not_routed(self):
        j = make_job("20261228-000006-plain", "title: t\nkind: coding\n")
        self.d.jobs[j["id"]] = j
        ran = self.d.run_routed_jobs(self.c)
        self.assertEqual(ran, 0)
        self.assertEqual(j["state"], "queued")
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
