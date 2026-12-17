#!/usr/bin/env python3
"""test_jobtypes.py - tests for tune/tools-b/jobtypes.py and the B4 worker hook.

Run (python used by start-test-dispatcher.ps1):
  C:\\Users\\skyla\\AppData\\Local\\Programs\\Python\\Python314\\python.exe C:\\AI\\shared\\hermes-tuning\\repo-B\\tune\\tools-b\\tests\\test_jobtypes.py
or, from the deployed copy:
  python C:\\AI\\shared\\hermes-tuning\\tools-B\\tests\\test_jobtypes.py
Plain python (unittest), no third-party packages, read-only on live config/briefs.
"""
import importlib.util
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOOLS_DIR = HERE.parent
REPO_TUNE = TOOLS_DIR.parent
CONFIG_YAML = Path(r"C:\hermes\home\profiles\hermes-tune\config.yaml")
REAL_BRIEFS = Path(r"C:\AI\shared\jobs-tune")
# Repo layout: tune/tools-b/tests -> tune/test-dispatcher/worker.py.
# Deployed layout: hermes-tuning/tools-B/tests -> hermes-tuning/repo-B/tune/test-dispatcher/worker.py.
# The live test-dispatcher copy has no hook, so it is never used here.
_CANDIDATES = [
    REPO_TUNE / "test-dispatcher" / "worker.py",
    TOOLS_DIR.parent.parent / "repo-B" / "tune" / "test-dispatcher" / "worker.py",
    TOOLS_DIR.parent / "repo-B" / "tune" / "test-dispatcher" / "worker.py",
]
WORKER_PY = next((c for c in _CANDIDATES if c.is_file() and "_b4_tooltrim_args" in c.read_text(encoding="utf-8", errors="replace")), _CANDIDATES[0])

sys.path.insert(0, str(TOOLS_DIR))
import jobtypes  # noqa: E402


def _yaml_block(text, key):
    """Very small YAML reader: lines under `key:` until the indent drops back."""
    lines = text.splitlines()
    out, indent = [], None
    for i, l in enumerate(lines):
        m = re.match(r"^(\s*)" + re.escape(key) + r":\s*$", l)
        if m:
            indent = len(m.group(1))
            for x in lines[i + 1:]:
                if x.strip() and (len(x) - len(x.lstrip())) <= indent:
                    break
                out.append(x)
            break
    return out


def live_config_names():
    text = CONFIG_YAML.read_text(encoding="utf-8", errors="replace")
    def uniq(seq):
        r = []
        for x in seq:
            x = x.strip()
            if x and x not in r:
                r.append(x)
        return r
    kb = uniq(re.findall(r"^\s*-\s*([a-z0-9_]+)\s*$", "\n".join(_yaml_block(text, "known_builtin_toolsets")), re.M))
    kp = uniq(re.findall(r"^\s*-\s*([a-z0-9_]+)\s*$", "\n".join(_yaml_block(text, "known_plugin_toolsets")), re.M))
    mc = []
    for l in _yaml_block(text, "mcp_servers"):
        m = re.match(r"^  ([A-Za-z0-9_-]+):\s*$", l)
        if m:
            mc.append(m.group(1))
    return kb, kp, mc


FRONT = "title: {t}\ndifficulty: {d}\nreview: no\nnotify: no\nkind: {k}\n\n# {t}\n{body}\n"


def brief(kind="", title="JOB", body="", difficulty="easy"):
    return FRONT.format(t=title, d=difficulty, k=kind, body=body)


S = {
    "kind_coding": (brief("coding", "BATCH X - do a coding job", "edit repo, commit"), "coding"),
    "kind_game_build": (brief("game-build", "Lantern Drift build", "phaser game"), "game-build"),
    "kind_writing": (brief("writing", "Blog post", "write an article"), "writing"),
    "kind_review": (brief("review", "Check it", "audit the changes"), "review"),
    "game_header": (brief("", "Something", "game: polish\nfix the shooter", "hard"), "game-polish"),
    "kw_game_build": (brief("", "BUILD 11/10 - LANTERN DRIFT (Phaser 3)", "build a playable HTML5 game with a core loop, sprites and levels", "hard"), "game-build"),
    "kw_game_polish": (brief("", "Polish pass on the game", "fix listed defects in the existing game, polish pass, no new features", "hard"), "game-polish"),
    "kw_game_design": (brief("", "Design doc for the puzzle game", "write the design doc and pitch, no code"), "game-design"),
    "kw_game_packaging": (brief("", "Portal packaging for the game", "build the upload kit, portal-ready game.zip, covers and store listing for crazygames"), "game-packaging"),
    "kw_coding": (brief("", "Fix the parser", "refactor the python script, unit tests pass, then commit to git"), "coding"),
    "kw_writing": (brief("", "Newsletter", "write a blog article draft for the newsletter"), "writing"),
    "kw_research": (brief("", "Research note", "research the market and cite your sources with citations"), "research"),
    "kw_review": (brief("", "Read-only review", "read-only review of the cleanup fixes; audit the code, critique it"), "review"),
    "kw_garbage": ("zzzz qqqq 12345", "default"),
    "kw_empty": ("", "default"),
    "game_slug_header_falls_to_kw": (brief("", "Lantern Drift", "game: lantern-drift\nbuild a playable phaser game", "hard"), "game-build"),
    "kind_underscore": (brief("game_build", "Lantern Drift", "phaser"), "game-build"),
    "kind_alias_docs": (brief("docs", "Release notes", "write it"), "writing"),
    "kind_explicit_default": (brief("default", "Misc", "commit the fix"), "default"),
    "kind_quoted": (brief('"review"', "Read-only review", "audit"), "review"),
}


class TestClassify(unittest.TestCase):
    def test_samples(self):
        for name, (text, expected) in S.items():
            with self.subTest(sample=name):
                self.assertEqual(jobtypes.classify(text), expected)

    def test_eight_plus_samples(self):
        self.assertGreaterEqual(len(S), 8)

    def test_real_briefs_readonly(self):
        if not REAL_BRIEFS.is_dir():
            self.skipTest("no real briefs dir")
        briefs = sorted(REAL_BRIEFS.glob("*/brief.md"))
        self.assertGreater(len(briefs), 0, "expected real briefs under C:\\AI\\shared\\jobs-tune\\*\\brief.md")
        types = jobtypes.load_types()["types"]
        seen = {}
        for f in briefs:
            text = f.read_text(encoding="utf-8", errors="replace")
            t = jobtypes.classify(text)
            seen[f.parent.name] = t
            self.assertIn(t, types, f"{f}: classified as unknown type {t!r}")
        print("\nreal briefs classified:")
        for k, v in seen.items():
            print(f"  {v:<14} {k[:70]}")
        # stable expectations on the reference briefs (when those folders are still on disk)
        for key, want in seen.items():
            low = key.lower()
            if "baseline-game" in low:
                self.assertEqual(seen[key], "game-build", key)
            if "batcha-4" in low:
                self.assertEqual(seen[key], "review", key)
            if "batchb-4" in low:
                self.assertEqual(seen[key], "coding", key)


class TestBuildArgs(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.types = jobtypes.load_types()["types"]
        kb, kp, mc = live_config_names()
        cls.kb, cls.kp, cls.mc = kb, kp, mc
        cls.allowed = set(kb) | set(kp) | {"no_mcp"} | {"mcp-" + m for m in mc}

    def test_all_types_present(self):
        want = {"game-design", "game-build", "game-polish", "game-packaging", "coding", "writing", "research", "review", "default"}
        self.assertEqual(set(self.types), want)

    def test_known_toolsets_only(self):
        self.assertTrue(self.kb, "known_builtin_toolsets not parsed from config.yaml")
        for t in self.types:
            with self.subTest(type=t):
                args = jobtypes.build_args(t)
                self.assertEqual(args[0], "-t")
                names = args[1].split(",")
                self.assertTrue(names)
                for n in names:
                    self.assertIn(n, self.allowed, f"{t}: unknown toolset {n!r}")
                self.assertEqual(len(names), len(set(names)), f"{t}: duplicate toolset names")

    def test_args_shape(self):
        for t in self.types:
            with self.subTest(type=t):
                args = jobtypes.build_args(t)
                self.assertEqual(args[:2], ["-t", ",".join(jobtypes.toolsets_for(t))])
                # budgets are never appended as CLI flags on the -z form (CLI rejects them there)
                self.assertNotIn("--max-turns", args)
                self.assertNotIn("--run-budget", args)
                self.assertNotIn("--turn-budget", args)
                if jobtypes.skills_for(t):
                    self.assertEqual(args[2], "-s")
                    self.assertEqual(args[3], ",".join(jobtypes.skills_for(t)))
                # every arg pair is complete
                self.assertEqual(len(args), 4 if jobtypes.skills_for(t) else 2)

    def test_trim_rules(self):
        writing = jobtypes.toolsets_for("writing")
        for banned in ("browser", "computer_use", "cronjob", "mobile_device", "delegation", "code_execution"):
            self.assertNotIn(banned, writing)
        for t in self.types:
            ts = jobtypes.toolsets_for(t)
            self.assertIn("file", ts, t)
            self.assertIn("skills", ts, t)
            self.assertIn("todo", ts, t)
            for heavy in ("computer_use", "cronjob", "mobile_device"):
                self.assertNotIn(heavy, ts, f"{t} should not load {heavy}")
        for t in ("game-build", "game-polish", "game-packaging"):
            self.assertIn("mcp-playwright", jobtypes.toolsets_for(t))
        for t in ("game-design", "coding", "writing", "research", "review", "default"):
            self.assertIn("no_mcp", jobtypes.toolsets_for(t))

    def test_budgets(self):
        easy = ("game-design", "game-packaging", "writing", "research", "review", "default")
        hard = ("game-build", "game-polish", "coding")
        for t in easy:
            with self.subTest(type=t):
                self.assertEqual(jobtypes.call_budget(t), 150)
                self.assertEqual(jobtypes.max_turns(t), 150)
                self.assertEqual(self.types[t]["difficulty"], "easy")
        for t in hard:
            with self.subTest(type=t):
                self.assertEqual(jobtypes.call_budget(t), 400)
                self.assertEqual(jobtypes.max_turns(t), 400)
                self.assertEqual(self.types[t]["difficulty"], "hard")
        for t in self.types:
            self.assertEqual(self.types[t]["call_budget"], self.types[t]["max_turns"])
            self.assertGreater(jobtypes.run_budget_s(t), 600)
            ch = jobtypes.build_chat_args(t)
            self.assertEqual(ch[0], "--max-turns")
            self.assertEqual(ch[1], str(jobtypes.call_budget(t)))
            self.assertEqual(ch[2], "--run-budget")
            self.assertEqual(ch[3], str(jobtypes.run_budget_s(t)))
        # hard run budget is larger than easy
        self.assertGreater(jobtypes.run_budget_s("game-build"), jobtypes.run_budget_s("writing"))

    def test_unknown_type_falls_back_to_default(self):
        self.assertEqual(jobtypes.build_args("no-such-type"), jobtypes.build_args("default"))

    def test_bad_json_raises(self):
        with tempfile.TemporaryDirectory() as td:
            bad = Path(td) / "job-types.json"
            bad.write_text("{not json", encoding="utf-8")
            with self.assertRaises(jobtypes.JobTypesError):
                jobtypes.load_types(str(bad))
            bad.write_text(json.dumps({"types": {"default": {"toolsets": ["file"]}}}), encoding="utf-8")
            with self.assertRaises(jobtypes.JobTypesError):
                jobtypes.load_types(str(bad))  # missing skills/mcp/budgets


class TestWorkerHook(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not WORKER_PY.is_file():
            raise unittest.SkipTest(f"{WORKER_PY} missing")
        spec = importlib.util.spec_from_file_location("worker_b4_copy", str(WORKER_PY))
        cls.worker = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.worker)
        cls.tmp = tempfile.TemporaryDirectory()
        cls.worker.LOG = Path(cls.tmp.name) / "worker.log"  # never write into test-dispatcher

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_hook_adds_args_for_real_brief(self):
        text = brief("coding", "BATCH X - coding", "edit repo, commit, unit tests pass")
        args = self.worker._b4_tooltrim_args(text, "jobkey")
        self.assertEqual(args, jobtypes.build_args("coding"))
        self.assertEqual(args[0], "-t")
        self.assertIn("no_mcp", args[1])

    def test_hook_returns_empty_on_broken_job_types_json(self):
        with tempfile.TemporaryDirectory() as td:
            bad = Path(td) / "broken-job-types.json"
            bad.write_text("{ this is not json", encoding="utf-8")
            old = os.environ.get("HERMES_JOB_TYPES")
            os.environ["HERMES_JOB_TYPES"] = str(bad)
            try:
                args = self.worker._b4_tooltrim_args(brief("coding", "x", "commit"), "jobkey")
            finally:
                if old is None:
                    os.environ.pop("HERMES_JOB_TYPES", None)
                else:
                    os.environ["HERMES_JOB_TYPES"] = old
            self.assertEqual(args, [], "broken job-types.json must give [] so the worker keeps the old cmd")
        self.assertIn("fallback to old cmd", self.worker.LOG.read_text(encoding="utf-8"))

    def test_b4b_budget_line_easy_writing(self):
        d = Path("jobs") / "jobkey"
        text = brief("writing", "Blog post", "write an article")
        prompt = self.worker.build_job_prompt(d, text)
        want = "[Call budget: 150 calls for this writing job. At 120 calls, checkpoint and wrap up: progress.md, result.md, done.json.]"
        self.assertTrue(prompt.endswith("\n" + want), prompt[-300:])
        self.assertEqual(prompt.splitlines()[-1], want)
        self.assertEqual(prompt.count("[Call budget:"), 1)
        self.assertIn("===== END JOB BRIEF =====", prompt)

    def test_b4b_budget_line_hard_coding(self):
        prompt = self.worker.build_job_prompt(Path("jobs") / "jobkey", brief("coding", "BATCH X", "edit repo, commit"))
        self.assertTrue(prompt.splitlines()[-1] ==
                        "[Call budget: 400 calls for this coding job. At 320 calls, checkpoint and wrap up: progress.md, result.md, done.json.]")

    def test_b4b_budget_line_fallback_on_broken_json(self):
        with tempfile.TemporaryDirectory() as td:
            bad = Path(td) / "broken-job-types.json"
            bad.write_text("{ this is not json", encoding="utf-8")
            old = os.environ.get("HERMES_JOB_TYPES")
            os.environ["HERMES_JOB_TYPES"] = str(bad)
            try:
                self.assertEqual(self.worker._b4b_budget_line(brief("writing", "x", "article"), "jobkey"), "")
                prompt = self.worker.build_job_prompt(Path("jobs") / "jobkey", brief("writing", "x", "article"))
            finally:
                if old is None:
                    os.environ.pop("HERMES_JOB_TYPES", None)
                else:
                    os.environ["HERMES_JOB_TYPES"] = old
            self.assertTrue(prompt.endswith("===== END JOB BRIEF ====="), "prompt must be unchanged when jobtypes fails")
        self.assertIn("BUDGET jobkey fallback to prompt without budget line", self.worker.LOG.read_text(encoding="utf-8"))

    def test_build_hermes_cmd_has_trim_and_budget_line(self):
        cfg = {"hermes_cmd": ["hermes"], "job_profile": "hermes-tune"}
        text = brief("writing", "Blog post", "write an article")
        cmd = self.worker.build_hermes_cmd(cfg, text, Path("jobs") / "jobkey")
        self.assertEqual(cmd[0], "hermes")
        self.assertEqual(cmd[1:3], ["-p", "hermes-tune"])
        i = cmd.index("-z")
        self.assertIn("[Call budget: 150 calls for this writing job.", cmd[i + 1])
        self.assertIn("-t", cmd)
        self.assertIn("no_mcp", cmd[cmd.index("-t") + 1])
        self.assertNotIn("--max-turns", cmd)
        self.assertNotIn("--run-budget", cmd)

    def test_build_hermes_cmd_fallback_on_broken_json(self):
        cfg = {"hermes_cmd": ["hermes"], "job_profile": "hermes-tune"}
        text = brief("writing", "Blog post", "write an article")
        d = Path("jobs") / "jobkey"
        with tempfile.TemporaryDirectory() as td:
            bad = Path(td) / "broken-job-types.json"
            bad.write_text("{ not json", encoding="utf-8")
            old = os.environ.get("HERMES_JOB_TYPES")
            os.environ["HERMES_JOB_TYPES"] = str(bad)
            try:
                cmd = self.worker.build_hermes_cmd(cfg, text, d)
            finally:
                if old is None:
                    os.environ.pop("HERMES_JOB_TYPES", None)
                else:
                    os.environ["HERMES_JOB_TYPES"] = old
        self.assertEqual(cmd[:4], ["hermes", "-p", "hermes-tune", "-z"])
        self.assertEqual(cmd[-2:], ["--usage-file", str(d / "usage.json")])
        self.assertNotIn("-t", cmd)
        self.assertNotIn("-s", cmd)
        prompt = cmd[4]
        self.assertNotIn("[Call budget:", prompt)
        self.assertTrue(prompt.endswith("===== END JOB BRIEF ====="))

    def test_hook_survives_missing_config(self):
        old = os.environ.get("HERMES_JOB_TYPES")
        os.environ["HERMES_JOB_TYPES"] = r"C:\AI\shared\hermes-tuning\b\config\no-such-file.json"
        try:
            args = self.worker._b4_tooltrim_args("title: x\nkind: coding\ncommit", "jobkey")
        finally:
            if old is None:
                os.environ.pop("HERMES_JOB_TYPES", None)
            else:
                os.environ["HERMES_JOB_TYPES"] = old
        # env path missing -> load_types falls through to the deployed/repo copy; must not crash
        self.assertIsInstance(args, list)


if __name__ == "__main__":
    unittest.main(verbosity=2)
