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
import time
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
    "kw_unreal_cpp": (brief("", "Unreal C++ enemy AI fix", "fix the enemy AI in unreal engine 5 with c++ code"), "coding"),
    "kw_ue5_cpp": (brief("", "UE5 boss fight", "add an unreal engine 5 ue5 c++ boss fight component"), "coding"),
    "kw_blender": (brief("", "Blender dragon model", "model a dragon in blender with a bpy script"), "coding"),
    "kw_debug": (brief("", "Debug the crash", "debug the traceback and fix the crash in the repository script"), "coding"),
    "kw_fix_no_header": (brief("", "Fix the parser", "fix the broken parser"), "coding"),
    "kw_marketing_brief": (brief("", "Spring marketing brief", "write a blog article and newsletter campaign copy for the launch; fix the funnel messaging and update the draft"), "writing"),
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


class TestB1ToolCoverage(unittest.TestCase):
    """[R1-B B1] effective toolset per job kind: game kinds keep vision + browser + file/terminal,
    and every kind keeps the toolsets the done.json gate depends on (file + terminal)."""

    def test_gate_toolsets_every_kind(self):
        for t in jobtypes.load_types()["types"]:
            with self.subTest(type=t):
                self.assertEqual(jobtypes.gate_toolsets(), ("file", "terminal"))
                self.assertEqual(jobtypes.missing_gate_toolsets(t), [], f"{t} lacks gate toolsets")
                for need in ("file", "terminal"):
                    self.assertIn(need, jobtypes.toolsets_for(t), f"{t} lacks {need}")

    def test_game_kinds_keep_vision_browser_playwright(self):
        for t in jobtypes.GAME_KINDS:
            with self.subTest(type=t):
                ts = jobtypes.toolsets_for(t)
                for need in ("vision", "browser", "mcp-playwright", "file", "terminal",
                             "code_execution"):
                    self.assertIn(need, ts, f"{t} missing {need}")
        self.assertIn("vision", jobtypes.toolsets_for("review"))

    def test_effective_toolset_listing(self):
        lines = []
        for t in ("game-build", "game-polish", "writing", "coding"):
            args = jobtypes.build_args(t)
            self.assertEqual(args[0], "-t")
            effective = args[1].split(",")
            lines.append(f"{t}: {args[1]}")
            self.assertIn("file", effective, t)
            self.assertIn("terminal", effective, t)
            if t in jobtypes.GAME_KINDS:
                for need in ("vision", "browser", "mcp-playwright", "file", "terminal"):
                    self.assertIn(need, effective, f"{t} effective list missing {need}")
            else:
                self.assertNotIn("browser", effective, t)
        print("  B1 effective toolsets:\n    " + "\n    ".join(lines))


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


class TestReasoning(unittest.TestCase):
    MAX = {"game-build", "game-polish", "coding", "review"}
    NORMAL = {"game-design", "game-packaging", "writing", "research", "default"}

    def test_reasoning_per_type(self):
        self.assertEqual(set(jobtypes.load_types()["types"]), self.MAX | self.NORMAL)
        for t in self.MAX:
            with self.subTest(type=t):
                self.assertEqual(jobtypes.reasoning_for(t), "max")
                self.assertEqual(jobtypes.load_types()["types"][t]["reasoning"], "max")
        for t in self.NORMAL:
            with self.subTest(type=t):
                self.assertEqual(jobtypes.reasoning_for(t), "normal")
                self.assertEqual(jobtypes.load_types()["types"][t]["reasoning"], "normal")

    def test_reasoning_args_per_type(self):
        samples = {
            "game-build": brief("game-build", "Build", "phaser game"),
            "game-polish": brief("game-polish", "Polish", "polish pass"),
            "coding": brief("coding", "Code", "commit", difficulty="hard"),
            "review": brief("review", "Review", "audit"),
            "game-design": brief("game-design", "Design", "design doc"),
            "game-packaging": brief("game-packaging", "Pack", "upload kit"),
            "writing": brief("writing", "Blog", "write an article"),
            "research": brief("research", "Research", "cite your sources"),
            "default": "zzzz qqqq 12345",
        }
        for t, text in samples.items():
            with self.subTest(type=t):
                self.assertEqual(jobtypes.classify(text), t)
                self.assertEqual(jobtypes.reasoning_args(text), ["--reasoning", "max"] if t in self.MAX else [])

    def test_hard_dev_keywords_max(self):
        cases = {
            "unreal": "title: Unreal C++ enemy AI\n\nfix enemy AI in unreal engine 5 with c++ code",
            "ue5": "title: UE5 level script\n\nadd an unreal engine 5 ue5 c++ component and a script",
            "blender": "title: Blender dragon model\n\nmodel a dragon in blender with a bpy script",
            "debug": "title: Debug the crash\n\ndebug the traceback and fix the crash in the repo",
            "bug": "title: Bug report triage\n\nreproduce the bug in the python script and fix it",
            "fix": "title: Fix the parser\n\nfix the broken parser",
        }
        for name, text in cases.items():
            with self.subTest(case=name):
                self.assertEqual(jobtypes.classify(text), "coding")
                self.assertEqual(jobtypes.reasoning_args(text), ["--reasoning", "max"])

    def test_writing_marketing_stays_normal(self):
        cases = [
            brief("writing", "Blog post", "write an article"),
            "title: Spring marketing brief\n\nwrite a blog article and newsletter campaign copy for the launch; fix the funnel messaging and update the draft",
            "title: Ad copy refresh\n\nrewrite the landing page copy, fix the funnel and update the brochure draft",
        ]
        for text in cases:
            with self.subTest(text=text[:40]):
                self.assertEqual(jobtypes.classify(text), "writing")
                self.assertEqual(jobtypes.reasoning_args(text), [])
                self.assertEqual(jobtypes.reasoning_for("writing"), "normal")

    def test_easy_coding_normal_unless_hard_criteria(self):
        easy = brief("coding", "Rename a variable", "Rename the local variable and update its docstring.", difficulty="easy")
        self.assertEqual(jobtypes.classify(easy), "coding")
        self.assertEqual(jobtypes.reasoning_for_brief(easy), "normal")
        self.assertEqual(jobtypes.reasoning_args(easy), [])
        self.assertEqual(jobtypes.reasoning_for("coding"), "max", "the coding TYPE itself stays max")
        # hard-job criteria still force max even with difficulty: easy
        hard_crit = brief("coding", "Debug the crash", "debug the traceback and fix the crash in the repo", difficulty="easy")
        self.assertEqual(jobtypes.reasoning_args(hard_crit), ["--reasoning", "max"])
        # no difficulty header -> ordinary coding stays max (conservative default)
        no_hdr = "title: Rename a variable\nkind: coding\n\nRename the local variable and update its docstring.\n"
        self.assertEqual(jobtypes.classify(no_hdr), "coding")
        self.assertEqual(jobtypes.reasoning_args(no_hdr), ["--reasoning", "max"])

    def test_bad_reasoning_value_raises(self):
        # Same resolution as load_types(): env override, DEPLOY_PATH, then repo config-b copy,
        # so this works from both tune\tools-b\tests and the deployed hermes-tuning\tools-B\tests.
        src = jobtypes.config_path()
        self.assertTrue(src.is_file(), f"job-types.json not found at {src}")
        data = json.loads(src.read_text(encoding="utf-8"))
        self.assertIn("coding", data["types"])
        data["types"]["coding"]["reasoning"] = "turbo"
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "job-types.json"
            p.write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaises(jobtypes.JobTypesError):
                jobtypes.load_types(str(p))


class TestVerifyGuardEffort(unittest.TestCase):
    # Repo layout: tune/tools-b/tests -> tune/profile-plugins/verify-guard/__init__.py.
    # Deployed layout: hermes-tuning/tools-B/tests -> hermes-tuning/repo-B/tune/profile-plugins/...
    # Fallback: the deployed TEST profile plugin C:\hermes\home\profiles\hermes-tune\plugins\verify-guard.
    _VG_CANDIDATES = [
        REPO_TUNE / "profile-plugins" / "verify-guard" / "__init__.py",
        TOOLS_DIR.parent.parent / "repo-B" / "tune" / "profile-plugins" / "verify-guard" / "__init__.py",
        TOOLS_DIR.parent / "repo-B" / "tune" / "profile-plugins" / "verify-guard" / "__init__.py",
        Path(r"C:\hermes\home\profiles\hermes-tune\plugins\verify-guard\__init__.py"),
    ]
    VG_PY = next((c for c in _VG_CANDIDATES
                  if c.is_file() and "_job_prompt_effort" in c.read_text(encoding="utf-8", errors="replace")),
                 next((c for c in _VG_CANDIDATES if c.is_file()), _VG_CANDIDATES[0]))

    @classmethod
    def setUpClass(cls):
        if not cls.VG_PY.is_file():
            raise unittest.SkipTest(f"{cls.VG_PY} missing")
        spec = importlib.util.spec_from_file_location("verify_guard_b5_copy", str(cls.VG_PY))
        cls.vg = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.vg)
        cls.tmp = tempfile.TemporaryDirectory()
        cls.orig_home = os.environ.get("HERMES_HOME")
        cls.orig_job = os.environ.get("HERMES_DEVICE_ROUTER_JOB")
        cls.orig_dir = cls.vg.PLUGIN_DIR
        os.environ["HERMES_HOME"] = cls.tmp.name
        os.environ.pop("HERMES_DEVICE_ROUTER_JOB", None)
        cls.vg.PLUGIN_DIR = Path(cls.tmp.name)
        cls.vg._STATE.clear()
        cls.write_settings("max")

    @classmethod
    def tearDownClass(cls):
        cls.vg.PLUGIN_DIR = cls.orig_dir
        for k, v in (("HERMES_HOME", cls.orig_home), ("HERMES_DEVICE_ROUTER_JOB", cls.orig_job)):
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        cls.tmp.cleanup()

    @classmethod
    def write_settings(cls, effort):
        (Path(cls.tmp.name) / "settings.yaml").write_text(
            f"enabled: true\nthinking: true\nthinking_effort: {effort}\nlessons: false\n", encoding="utf-8")
        cls.vg._CFG["mtime"] = None  # hot-reload cache

    def _req(self, effort):
        return {"model": "deepseek-v4.1-flash-1214", "reasoning_effort": effort,
                "messages": [{"role": "user", "content": "x" * 500}]}

    def test_pick_effort_keeps_higher(self):
        pe = self.vg._pick_effort
        self.assertEqual(pe("max", "high"), "max")
        self.assertEqual(pe("xhigh", "high"), "xhigh")
        self.assertEqual(pe("ultra", "max"), "ultra")
        self.assertEqual(pe("medium", "max"), "max")
        self.assertEqual(pe("max", "max"), "max")
        self.assertEqual(pe("medium", "max", job=True), "medium")
        self.assertEqual(pe("max", "high", job=True), "max")
        self.assertEqual(pe(None, "max", job=True), "max")
        self.assertEqual(pe("medium", "max", job_effort="normal"), "medium")
        self.assertEqual(pe(None, "max", job_effort="normal"), "medium")
        self.assertEqual(pe("medium", "max", job_effort="max"), "max")
        self.assertEqual(pe("ultra", "max", job_effort="max"), "ultra")
        self.assertEqual(pe("max", "high", job_effort="max"), "max")

    def test_job_prompt_effort(self):
        head = "You are running a headless job dispatched by the NUC device-router.\n===== JOB BRIEF =====\n"
        tail = "\n===== END JOB BRIEF =====\n"
        hard = head + "title: X\nkind: coding\n\ncommit the repo\n" + tail
        easy = head + "title: Y\nkind: writing\n\nwrite a blog article draft\n" + tail
        easy_code = head + "title: Z\nkind: coding\ndifficulty: easy\n\nRename a local variable and its docstring.\n" + tail
        self.assertEqual(self.vg._job_prompt_effort(hard), "max")
        self.assertEqual(self.vg._job_prompt_effort(easy), "normal")
        self.assertEqual(self.vg._job_prompt_effort(easy_code), "normal")
        self.assertIsNone(self.vg._job_prompt_effort("normal chat with Boss"))

    def test_self_review_nudge_in_easy_job_gets_max(self):
        self.vg._STATE.clear()
        self.write_settings("max")
        job = ("You are running a headless job dispatched by the NUC device-router.\n===== JOB BRIEF =====\n"
               "title: Notes\nkind: writing\n\nwrite a blog article draft\n===== END JOB BRIEF =====")
        self.vg.pre_llm_call(session_id="vg-sr1", turn_id="t1", user_message=job)
        self.assertEqual(self.vg._STATE["vg-sr1"]["job_effort"], "normal")
        res = self.vg.llm_request_middleware(request=self._req("medium"), session_id="vg-sr1", api_call_count=1)
        self.assertEqual(res["request"]["reasoning_effort"], "medium", "easy job stays normal")
        # verify-guard self-review nudge arrives inside the job session -> max effort, thinking on
        nudge = dict(self._req("medium"))
        nudge["messages"] = [{"role": "user", "content": self.vg.VERIFY_MSG}]
        res = self.vg.llm_request_middleware(request=nudge, session_id="vg-sr1", api_call_count=2)
        self.assertIsNotNone(res)
        self.assertEqual(res["request"]["reasoning_effort"], "max", "self-review inside easy job must run at max")
        self.assertEqual(res["request"]["extra_body"]["thinking"], {"type": "enabled"})
        # the nudge as a fresh pre_llm_call turn keeps the job context and forces max
        self.vg.pre_llm_call(session_id="vg-sr1", turn_id="t2", user_message=self.vg.VERIFY_MSG)
        st = self.vg._STATE["vg-sr1"]
        self.assertTrue(st.get("self_review"))
        self.assertTrue(st.get("job"))
        self.assertEqual(st.get("job_effort"), "max")
        res = self.vg.llm_request_middleware(request=nudge, session_id="vg-sr1", api_call_count=1)
        self.assertEqual(res["request"]["reasoning_effort"], "max")
        # a plain chat session is not treated as a job self-review
        self.vg.pre_llm_call(session_id="vg-chat1", turn_id="t1", user_message="hello there")
        self.assertFalse(self.vg._STATE["vg-chat1"].get("job"))

    def test_middleware_job_brief_effort(self):
        self.vg._STATE.clear()
        self.write_settings("max")
        st = self.vg._st("vg-t5")
        st.update({"hard": True, "job_effort": "normal"})
        res = self.vg.llm_request_middleware(request=self._req("medium"), session_id="vg-t5", api_call_count=1)
        self.assertEqual(res["request"]["reasoning_effort"], "medium", "easy job brief stays normal (medium)")
        st = self.vg._st("vg-t6")
        st.update({"hard": True, "job_effort": "max"})
        res = self.vg.llm_request_middleware(request=self._req("medium"), session_id="vg-t6", api_call_count=1)
        self.assertEqual(res["request"]["reasoning_effort"], "max", "hard job brief gets max")

    def test_middleware_keeps_hermes_max(self):
        self.vg._STATE.clear()
        self.write_settings("high")
        res = self.vg.llm_request_middleware(request=self._req("max"), session_id="vg-t1", api_call_count=1)
        self.assertIsNotNone(res)
        self.assertEqual(res["request"]["reasoning_effort"], "max", "override must never lower max to high")
        self.write_settings("max")
        res = self.vg.llm_request_middleware(request=self._req("medium"), session_id="vg-t2", api_call_count=1)
        self.assertEqual(res["request"]["reasoning_effort"], "max", "hard chat turn gets thinking_effort max")

    def test_middleware_job_keeps_worker_effort(self):
        self.vg._STATE.clear()
        self.write_settings("max")
        os.environ["HERMES_DEVICE_ROUTER_JOB"] = "b5-unit"
        try:
            res = self.vg.llm_request_middleware(request=self._req("medium"), session_id="vg-t3", api_call_count=1)
            self.assertEqual(res["request"]["reasoning_effort"], "medium", "easy job must stay normal")
            res = self.vg.llm_request_middleware(request=self._req("max"), session_id="vg-t4", api_call_count=1)
            self.assertEqual(res["request"]["reasoning_effort"], "max", "hard job keeps max")
        finally:
            os.environ.pop("HERMES_DEVICE_ROUTER_JOB", None)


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
        # [R1-B B2] hook tools dir is configurable; point the unit test at the repo tools-b copy
        cls._old_jobtypes_dir = os.environ.get("HERMES_JOBTYPES_DIR")
        os.environ["HERMES_JOBTYPES_DIR"] = str(TOOLS_DIR)

    @classmethod
    def tearDownClass(cls):
        if cls._old_jobtypes_dir is None:
            os.environ.pop("HERMES_JOBTYPES_DIR", None)
        else:
            os.environ["HERMES_JOBTYPES_DIR"] = cls._old_jobtypes_dir
        cls.tmp.cleanup()

    def test_b2_tools_dir_default_is_live_and_configurable(self):
        old = os.environ.pop("HERMES_JOBTYPES_DIR", None)
        try:
            self.assertEqual(self.worker.LIVE_TOOLS_DIR, r"C:\AI\device-router\tools")
            self.assertEqual(self.worker._b4_tools_dir(), r"C:\AI\device-router\tools")
            self.assertEqual(self.worker._b4_tools_dir({}), r"C:\AI\device-router\tools")
            self.assertNotIn("tools-B", self.worker._b4_tools_dir())
            self.assertEqual(self.worker._b4_tools_dir({"tools_dir": str(TOOLS_DIR)}), str(TOOLS_DIR))
            os.environ["HERMES_JOBTYPES_DIR"] = str(TOOLS_DIR)
            self.assertEqual(self.worker._b4_tools_dir({"tools_dir": r"C:\elsewhere"}), str(TOOLS_DIR))
            os.environ.pop("HERMES_JOBTYPES_DIR")
            cfg = {"hermes_cmd": ["hermes"], "job_profile": "hermes-tune", "tools_dir": str(TOOLS_DIR)}
            cmd = self.worker.build_hermes_cmd(cfg, brief("writing", "Blog post", "write an article"), Path("jobs") / "jobkey")
            self.assertIn("-t", cmd)
            self.assertEqual(cmd[cmd.index("-t") + 1], ",".join(jobtypes.toolsets_for("writing")))
        finally:
            if old is None:
                os.environ.pop("HERMES_JOBTYPES_DIR", None)
            else:
                os.environ["HERMES_JOBTYPES_DIR"] = old

    def test_b2_worker_has_no_hardcoded_test_tools_dir(self):
        src = WORKER_PY.read_text(encoding="utf-8", errors="replace")
        code = "\n".join(l for l in src.splitlines() if not l.lstrip().startswith("#"))
        self.assertIn("LIVE_TOOLS_DIR", src)
        self.assertNotIn("tools-B", code, "worker code must not hardcode the test tools-B path")

    def test_c5_profile_allowlist(self):
        rp = self.worker.resolve_job_profile
        self.assertEqual(self.worker.ALLOWED_JOB_PROFILES, ("hermes-slave", "hermes-tune"))
        for ok in ("hermes-slave", "hermes-tune"):
            self.assertEqual(rp({"job_profile": ok}), ok)
        self.assertEqual(rp({"job_profile": " hermes-tune "}), "hermes-tune")
        for bad in ("hermes-other", "hard", "default", "", "   ", None, "../hermes-slave",
                    "hermes-slave/../x", "hermes_slave", "HERMES-SLAVE", "hermes-slave\\..\\x",
                    "profiles/hermes-tune", "hermes-slave.exe"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    rp({"job_profile": bad})
        cfg = {"hermes_cmd": ["hermes"], "job_profile": "hermes-slave"}
        cmd = self.worker.build_hermes_cmd(cfg, brief("writing", "Blog post", "write an article"), Path("jobs") / "jobkey")
        self.assertEqual(cmd[1:3], ["-p", "hermes-slave"])
        cfg2 = {"hermes_cmd": ["hermes"], "job_profile": "wiki-bot"}
        with self.assertRaises(ValueError):
            self.worker.build_hermes_cmd(cfg2, brief("writing", "Blog post", "write an article"), Path("jobs") / "jobkey")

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
            self.assertEqual(args, [], "tool trim still falls back to [] on broken job-types.json")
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

    def test_build_hermes_cmd_broken_json_holds_job(self):
        # [R1-B B4] classification error must NOT produce the old no-reasoning command: build fails closed.
        cfg = {"hermes_cmd": ["hermes"], "job_profile": "hermes-tune"}
        text = brief("writing", "Blog post", "write an article")
        d = Path("jobs") / "jobkey"
        with tempfile.TemporaryDirectory() as td:
            bad = Path(td) / "broken-job-types.json"
            bad.write_text("{ not json", encoding="utf-8")
            old = os.environ.get("HERMES_JOB_TYPES")
            os.environ["HERMES_JOB_TYPES"] = str(bad)
            try:
                with self.assertRaises(self.worker.HoldJob):
                    self.worker.build_hermes_cmd(cfg, text, d)
            finally:
                if old is None:
                    os.environ.pop("HERMES_JOB_TYPES", None)
                else:
                    os.environ["HERMES_JOB_TYPES"] = old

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

    def test_b5_hook_reasoning_hard_and_easy(self):
        hard = brief("coding", "BATCH X - coding", "edit repo, commit, unit tests pass", difficulty="hard")
        self.assertEqual(self.worker._b5_reasoning_args(hard, "jobkey"), ["--reasoning", "max"])
        easy = brief("writing", "Blog post", "write an article")
        self.assertEqual(self.worker._b5_reasoning_args(easy, "jobkey2"), [])
        easy_code = brief("coding", "Rename a variable", "Rename the local variable and update its docstring.", difficulty="easy")
        self.assertEqual(self.worker._b5_reasoning_args(easy_code, "jobkey3"), [])
        logtxt = self.worker.LOG.read_text(encoding="utf-8")
        self.assertIn("REASONING jobkey type=coding effort=max", logtxt)
        self.assertIn("REASONING jobkey2 type=writing effort=normal", logtxt)
        self.assertIn("REASONING jobkey3 type=coding effort=normal", logtxt)

    def test_b5_build_hermes_cmd_reasoning(self):
        cfg = {"hermes_cmd": ["hermes"], "job_profile": "hermes-tune"}
        hard = self.worker.build_hermes_cmd(cfg, brief("coding", "BATCH X", "edit repo, commit", difficulty="hard"), Path("jobs") / "jobkey")
        self.assertEqual(hard[-2:], ["--reasoning", "max"])
        self.assertEqual(len([a for a in hard if a == "--reasoning"]), 1)
        easy = self.worker.build_hermes_cmd(cfg, brief("writing", "Blog", "write an article"), Path("jobs") / "jobkey")
        self.assertNotIn("--reasoning", easy)
        easy_code = self.worker.build_hermes_cmd(cfg, brief("coding", "Rename", "Rename the variable and docstring.", difficulty="easy"), Path("jobs") / "jobkey")
        self.assertNotIn("--reasoning", easy_code, "explicitly easy coding keeps normal effort")

    def test_b5_hook_broken_json_holds_never_falls_back(self):
        # [R1-B B4] classification error -> HoldJob (job stays queued), never the old no-reasoning command
        with tempfile.TemporaryDirectory() as td:
            bad = Path(td) / "broken-job-types.json"
            bad.write_text("{ not json", encoding="utf-8")
            old = os.environ.get("HERMES_JOB_TYPES")
            os.environ["HERMES_JOB_TYPES"] = str(bad)
            try:
                with self.assertRaises(self.worker.HoldJob):
                    self.worker._b5_reasoning_args(brief("coding", "x", "commit", difficulty="hard"), "jobkey")
                with self.assertRaises(self.worker.HoldJob):
                    self.worker.build_hermes_cmd({"hermes_cmd": ["hermes"], "job_profile": "hermes-tune"},
                                                 brief("coding", "x", "commit", difficulty="hard"), Path("jobs") / "jobkey")
            finally:
                if old is None:
                    os.environ.pop("HERMES_JOB_TYPES", None)
                else:
                    os.environ["HERMES_JOB_TYPES"] = old
        self.assertIn("REASONING-HOLD jobkey", self.worker.LOG.read_text(encoding="utf-8"))

    def test_b5_assert_hard_max_refuses_command_without_max(self):
        hard = brief("coding", "BATCH X", "edit repo, commit", difficulty="hard")
        with self.assertRaises(self.worker.HoldJob):
            self.worker._b5_assert_hard_max("jobkey", hard, ["hermes", "-p", "hermes-tune", "-z", "PROMPT"])
        with self.assertRaises(self.worker.HoldJob):
            self.worker._b5_assert_hard_max("jobkey", hard, ["hermes", "--reasoning", "high"])
        self.worker._b5_assert_hard_max("jobkey", hard, ["hermes", "--reasoning", "max"])  # ok

    def test_b5_retry_helpers(self):
        cmd = ["hermes", "-p", "hermes-tune", "-z", "PROMPT", "-t", "file", "--reasoning", "max"]
        self.assertTrue(self.worker._b5_cmd_is_max(cmd))
        self.assertFalse(self.worker._b5_cmd_is_max(cmd[:-2]))
        self.assertFalse(self.worker._b5_cmd_is_max(["hermes", "--reasoning", "high"]))
        self.assertTrue(self.worker._b5_reasoning_rejected(cmd, "HTTP 400: invalid reasoning_effort value"))
        self.assertFalse(self.worker._b5_reasoning_rejected(cmd, "HTTP 500: upstream timeout"))
        self.assertFalse(self.worker._b5_reasoning_rejected(cmd[:-2], "HTTP 400 reasoning_effort"))
        self.assertFalse(hasattr(self.worker, "_b5_strip_reasoning"), "the strip-max fallback helper must be gone")

    def test_start_job_hold_leaves_brief_queued(self):
        w = self.worker
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        root = Path(td.name)
        old = (w.INBOX, w.STATE, w.JOBS, w.LOG)
        w.INBOX, w.STATE, w.JOBS = root / "inbox", root / "state", root / "jobs"
        for x in (w.INBOX, w.STATE, w.JOBS):
            x.mkdir()
        w.LOG = root / "worker.log"
        brief_path = w.INBOX / "jobkey.md"
        brief_path.write_text(brief("coding", "Hard", "commit the repo", difficulty="hard"), encoding="utf-8")
        bad = root / "broken-job-types.json"; bad.write_text("{ not json", encoding="utf-8")
        env_old = os.environ.get("HERMES_JOB_TYPES")
        os.environ["HERMES_JOB_TYPES"] = str(bad)
        try:
            with self.assertRaises(w.HoldJob):
                w.start_job("jobkey", brief_path, {"hermes_cmd": ["hermes"], "job_profile": "hermes-tune"})
        finally:
            if env_old is None:
                os.environ.pop("HERMES_JOB_TYPES", None)
            else:
                os.environ["HERMES_JOB_TYPES"] = env_old
        try:
            self.assertTrue(brief_path.is_file(), "brief must stay queued in the inbox after a HoldJob")
            self.assertFalse((w.JOBS / "jobkey").exists(), "no job dir/process for a held job")
            self.assertFalse((w.STATE / "jobkey.json").exists(), "held job is not marked failed")
        finally:
            w.INBOX, w.STATE, w.JOBS, w.LOG = old

    def test_hold_after_reject_keeps_max_then_holds(self):
        w = self.worker
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        root = Path(td.name)
        d = root / "jobkey"; d.mkdir()
        (d / "brief.md").write_text(brief("coding", "Hard", "commit the repo", difficulty="hard"), encoding="utf-8")
        script = root / "fake_hermes.py"
        script.write_text("import os, sys\nopen(os.environ['ARGV_LOG'], 'a').write(' '.join(sys.argv[1:]) + '\\n')\n", encoding="utf-8")
        argvlog = root / "argv.log"
        cmd = [sys.executable, str(script), "-p", "hermes-tune", "--reasoning", "max"]
        old = (w.INBOX, w.STATE, w.JOBS, w.LOG, dict(os.environ))
        w.INBOX, w.STATE, w.JOBS = root / "inbox", root / "state", root / "jobs"
        for x in (w.INBOX, w.STATE, w.JOBS):
            x.mkdir()
        w.LOG = root / "worker.log"
        os.environ["ARGV_LOG"] = str(argvlog)
        os.environ["HERMES_B5_HOLD_BACKOFF_S"] = "120"
        meta = {"cmd": cmd, "cwd": str(root), "env": dict(os.environ), "d": d}
        try:
            for attempt in (1, 2):
                (d / "err.log").write_text("HTTP 400: invalid reasoning_effort value\n", encoding="utf-8")
                w.RUNNING_META["jobkey"] = meta
                s = {"state": "running", "reasoning_retry": attempt - 1}
                self.assertTrue(w._b5_hold_after_reject("jobkey", s), f"retry {attempt} must relaunch WITH --reasoning max")
                p = w.RUNNING.pop("jobkey")
                self.assertEqual(p.wait(timeout=30), 0)
                self.assertEqual(s.get("reasoning_retry"), attempt)
                self.assertEqual(argvlog.read_text(encoding="utf-8").splitlines()[-1], "-p hermes-tune --reasoning max")
            # retries exhausted -> HOLD, brief requeued, state held with backoff; no non-max launch happened
            w.RUNNING_META["jobkey"] = meta
            s = {"state": "running", "reasoning_retry": w.B5_MAX_REASONING_RETRIES}
            self.assertFalse(w._b5_hold_after_reject("jobkey", s))
            self.assertEqual(s.get("state"), "held")
            self.assertGreater(s.get("retry_after", 0), time.time() + 60)
            saved = json.loads((w.STATE / "jobkey.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["state"], "held")
            self.assertIn("reasoning_effort", saved["hold_reason"])
            self.assertTrue((w.INBOX / "jobkey.md").is_file(), "held brief is requeued for a later max retry")
            self.assertEqual(argvlog.read_text(encoding="utf-8").splitlines(), ["-p hermes-tune --reasoning max"] * 2)
            self.assertIn("REASONING jobkey provider rejected reasoning_effort -> retry 1/2 WITH --reasoning max", w.LOG.read_text(encoding="utf-8"))
            self.assertIn("REASONING-HOLD jobkey", w.LOG.read_text(encoding="utf-8"))
            # a normal-effort job (no --reasoning in argv) is never held by this path
            w.RUNNING_META["jobkey"] = dict(meta, cmd=[sys.executable, str(script), "-p", "hermes-tune"])
            s2 = {"state": "running"}
            self.assertFalse(w._b5_hold_after_reject("jobkey", s2))
            self.assertNotEqual(s2.get("state"), "held")
        finally:
            w.RUNNING_META.pop("jobkey", None)
            w.RUNNING.pop("jobkey", None)
            w.INBOX, w.STATE, w.JOBS, w.LOG = old[:4]
            os.environ.clear(); os.environ.update(old[4])


if __name__ == "__main__":
    unittest.main(verbosity=2)
