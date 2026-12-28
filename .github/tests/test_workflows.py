#!/usr/bin/env python3
"""Workflow validation tests for .github/workflows/pr-review-loop-auto.yml and ci.yml.

Runs in CI (lint job, with PyYAML) and locally:
  * every workflow YAML under .github/workflows parses;
  * the auto trigger fires on PR opened, synchronize, reopened and ready_for_review
    against main, and on workflow_dispatch;
  * it is least-privilege (read only), has a concurrency group, and pins actions to
    full commit SHAs;
  * the trigger and advance jobs wire the trigger script (emit record -> artifact ->
    run engine tick), check out trusted main (never the PR head), and run every
    script step with an explicit bash shell;
  * ci.yml runs these workflow tests and the repo lint.
"""
from __future__ import annotations

import re
import subprocess
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
WORKFLOWS = REPO / ".github" / "workflows"
AUTO = WORKFLOWS / "pr-review-loop-auto.yml"
CI = WORKFLOWS / "ci.yml"
PINNED = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+@[0-9a-f]{40}$")


def load_yaml(path: Path):
    try:
        import yaml
    except ImportError as exc:  # pragma: no cover
        raise unittest.SkipTest("PyYAML not installed") from exc
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def triggers(wf: dict):
    val = wf.get("on")
    if val is None:
        val = wf.get(True)  # PyYAML 1.1 parses bare `on` as boolean True
    return val


def jobs(wf: dict):
    return wf.get("jobs") or {}


def steps(job: dict):
    return job.get("steps") or []


class WorkflowValidationTests(unittest.TestCase):
    def test_all_workflow_yaml_parses(self):
        files = sorted(WORKFLOWS.glob("*.yml")) + sorted(WORKFLOWS.glob("*.yaml"))
        self.assertGreaterEqual(len(files), 3)
        for path in files:
            data = load_yaml(path)
            self.assertIsInstance(data, dict, path.name)
            self.assertIn("jobs", data, path.name)
            self.assertIsInstance(data["jobs"], dict, path.name)
            self.assertGreaterEqual(len(data["jobs"]), 1, path.name)

    def test_no_crlf_in_workflows_and_scripts(self):
        targets = list(WORKFLOWS.glob("*.yml")) + [
            REPO / ".github" / "scripts" / "pr_review_loop_trigger.py",
            REPO / ".github" / "tests" / "test_pr_review_loop_trigger.py",
            REPO / ".github" / "tests" / "test_workflows.py",
        ]
        for path in targets:
            self.assertNotIn(b"\r\n", path.read_bytes(), path.name)

    def test_auto_trigger_events(self):
        wf = load_yaml(AUTO)
        on = triggers(wf)
        self.assertIn("pull_request", on)
        pr = on["pull_request"]
        self.assertEqual(pr["branches"], ["main"])
        self.assertEqual(
            sorted(pr["types"]),
            sorted(["opened", "synchronize", "reopened", "ready_for_review"]),
        )
        self.assertIn("workflow_dispatch", on)
        self.assertIn("pr", on["workflow_dispatch"]["inputs"])

    def test_auto_trigger_permissions_and_concurrency(self):
        wf = load_yaml(AUTO)
        perms = wf.get("permissions") or {}
        self.assertEqual(perms.get("contents"), "read")
        self.assertEqual(perms.get("pull-requests"), "read")
        for key, value in perms.items():
            self.assertEqual(value, "read", f"permission {key} must stay read only")
        self.assertIn("concurrency", wf)
        self.assertTrue(wf["concurrency"].get("group"))
        self.assertIn("pull_request.number", str(wf["concurrency"]["group"]))

    def test_actions_are_pinned_to_commit_shas(self):
        for path in (AUTO, CI):
            wf = load_yaml(path)
            for job_name, job in jobs(wf).items():
                for step in steps(job):
                    uses = step.get("uses")
                    if uses:
                        self.assertRegex(uses, PINNED, f"{path.name}:{job_name}:{step.get('name')}")

    def test_trigger_job_emits_record_and_uploads_artifact(self):
        wf = load_yaml(AUTO)
        trig = jobs(wf).get("trigger")
        self.assertIsNotNone(trig)
        joined = "\n".join(str(s.get("run") or "") for s in steps(trig))
        self.assertIn(".github/scripts/pr_review_loop_trigger.py emit", joined)
        self.assertIn("GITHUB_EVENT_PATH", joined)
        self.assertIn("review-loop-trigger.json", joined)
        uploads = [s for s in steps(trig) if str(s.get("uses", "")).startswith("actions/upload-artifact@")]
        self.assertEqual(len(uploads), 1)
        self.assertEqual(uploads[0]["with"]["path"], "review-loop-trigger.json")
        self.assertTrue(str(uploads[0]["with"]["name"]).startswith("review-loop-trigger-"))

    def test_advance_job_runs_engine_tick(self):
        wf = load_yaml(AUTO)
        adv = jobs(wf).get("advance")
        self.assertIsNotNone(adv)
        self.assertEqual(adv.get("needs"), "trigger")
        runs_on = str(adv.get("runs-on"))
        self.assertEqual(runs_on, "ubuntu-latest")
        self.assertNotIn("PR_REVIEW_LOOP_RUNNER", AUTO.read_text(encoding="utf-8"))
        self.assertNotIn("self-hosted", runs_on)
        joined = "\n".join(str(s.get("run") or "") for s in steps(adv))
        self.assertIn(".github/scripts/pr_review_loop_trigger.py run", joined)
        self.assertIn("code", joined)
        self.assertIn('"$code" -eq 3', joined)
        downloads = [s for s in steps(adv) if str(s.get("uses", "")).startswith("actions/download-artifact@")]
        self.assertEqual(len(downloads), 1)

    def test_jobs_run_trusted_main_and_explicit_bash_shell(self):
        wf = load_yaml(AUTO)
        for job_name, job in jobs(wf).items():
            checkouts = [s for s in steps(job) if str(s.get("uses", "")).startswith("actions/checkout@")]
            self.assertEqual(len(checkouts), 1, job_name)
            with_opts = checkouts[0].get("with") or {}
            self.assertEqual(with_opts.get("ref"), "main", f"{job_name} must check out trusted main")
            for step in steps(job):
                if step.get("run"):
                    self.assertEqual(step.get("shell"), "bash", f"{job_name}:{step.get('name')} needs shell: bash")

    def test_ci_runs_workflow_tests_and_lint(self):
        wf = load_yaml(CI)
        all_runs = []
        for job in jobs(wf).values():
            for step in steps(job):
                if step.get("run"):
                    all_runs.append(str(step["run"]))
        joined = "\n".join(all_runs)
        self.assertIn("python .github/scripts/ci_lint.py", joined)
        self.assertIn(".github/tests", joined)
        # pyyaml is installed in the same job before tests run
        lint_job = jobs(wf).get("lint") or {}
        lint_runs = "\n".join(str(s.get("run") or "") for s in steps(lint_job))
        self.assertIn("pyyaml", lint_runs)
        self.assertIn(".github/tests", lint_runs)

    def test_trigger_script_compiles(self):
        script = REPO / ".github" / "scripts" / "pr_review_loop_trigger.py"
        proc = subprocess.run([sys.executable, "-m", "py_compile", str(script)], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)


if __name__ == "__main__":
    unittest.main()
