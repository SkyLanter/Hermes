#!/usr/bin/env python3
"""Tests for tools-b/skill_lint.py.

Run either way (plain python needs no third-party packages; pytest is optional):
    python -m pytest tune/tools-b/tests/test_skill_lint.py   # only when pytest is installed
    python tune/tools-b/tests/test_skill_lint.py
Uses only stdlib (unittest + subprocess on the CLI), fixtures are temp folders.
"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
LINT = HERE.parent / "skill_lint.py"
PY = sys.executable

GOOD_FRONT = "---\nname: {name}\ndescription: One line about this skill.\n---\n\n"


class SkillLintTests(unittest.TestCase):
    def run_lint(self, target: Path, json_out: bool = False):
        cmd = [PY, str(LINT), str(target)] + (["--json"] if json_out else [])
        p = subprocess.run(cmd, capture_output=True, text=True)
        return p.returncode, p.stdout + p.stderr

    def make_skill(self, root: Path, name: str, body: str, refs: dict | None = None) -> Path:
        d = root / name
        d.mkdir(parents=True, exist_ok=True)
        (d / "SKILL.md").write_text(GOOD_FRONT.format(name=name) + body, encoding="utf-8")
        for rel, content in (refs or {}).items():
            p = d / "references" / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding="utf-8")
        return d

    # 1. passing fixture
    def test_clean_skill_passes(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self.make_skill(
                root, "clean-skill",
                "Read `C:\\hermes\\home\\jobs\\games\\GAME-QUALITY-LESSONS.md` and run "
                "`skill_lint.py` and `selfreview.js`. Placeholder path `C:\\jobs\\<slug>\\brief.md` is skipped.\n",
                refs={"notes.md": "# Notes\nSee `C:\\Windows` and `index.html` (generated).\n"},
            )
            code, out = self.run_lint(root)
            self.assertEqual(code, 0, out)
            self.assertIn("clean", out)
            code, out = self.run_lint(root, json_out=True)
            self.assertEqual(code, 0, out)
            data = json.loads(out)
            self.assertTrue(data["ok"])
            self.assertEqual(len(data["skills"]), 1)

    # 2. failing: bad/missing frontmatter (no name, wrong name, no description)
    def test_bad_frontmatter_fails(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            d = root / "no-front"
            d.mkdir()
            (d / "SKILL.md").write_text("# No frontmatter here\n", encoding="utf-8")
            d2 = root / "wrong-name"
            d2.mkdir()
            (d2 / "SKILL.md").write_text(
                "---\nname: other-name\ndescription: x\n---\nbody\n", encoding="utf-8")
            code, out = self.run_lint(root)
            self.assertEqual(code, 1, out)
            self.assertIn("frontmatter", out)
            self.assertIn("!= folder", out)

    # 3. failing: size cap on SKILL.md and references file
    def test_size_cap_fails(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self.make_skill(root, "too-big", "x" * 8001 + "\n")
            self.make_skill(root, "ref-too-big", "ok\n",
                            refs={"big.md": "y" * 8005 + "\n"})
            code, out = self.run_lint(root)
            self.assertEqual(code, 1, out)
            self.assertIn("too-big", out)
            self.assertIn("bytes > 8000", out)
            self.assertIn("references/big.md", out)

    # 4. failing: nonexistent Windows path (placeholders still skipped)
    def test_missing_windows_path_fails(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self.make_skill(root, "bad-path",
                            "See `C:\\AI\\shared\\hermes-tuning\\does-not-exist\\file.md`.\n"
                            "Placeholder `C:\\jobs\\<slug>\\brief.md` is fine.\n")
            code, out = self.run_lint(root)
            self.assertEqual(code, 1, out)
            self.assertIn("Windows path does not exist", out)
            self.assertNotIn("<slug>", out)

    # 5. failing: named tool/script does not exist
    def test_missing_named_tool_fails(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self.make_skill(root, "bad-tool",
                            "Run `no_such_tool.py` before you start.\n"
                            "Also `src/main.js` and `ads.js` are build outputs (skipped).\n")
            code, out = self.run_lint(root)
            self.assertEqual(code, 1, out)
            self.assertIn("no_such_tool.py", out)
            self.assertNotIn("ads.js", out)

    # 6. failing: forbidden terms
    def test_forbidden_terms_fail(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for term, name in [("Nebius", "t-nebius"), ("uncensored", "t-unc"),
                               ("abliterated", "t-abl"), ("local-qwen", "t-lq"),
                               ("Opus review gate", "t-opus"),
                               ("Claude is a required step", "t-claude")]:
                self.make_skill(root, name, f"Use {term} for this job.\n")
            code, out = self.run_lint(root)
            self.assertEqual(code, 1, out)
            for name in ["t-nebius", "t-unc", "t-abl", "t-lq", "t-opus", "t-claude"]:
                self.assertIn(name, out)
            self.assertIn("forbidden term", out)

    # 7. failing: secret-looking strings
    def test_secret_strings_fail(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self.make_skill(root, "bad-secret",
                            "Set OPENAI env sk-abcdefghijklmnopqrstuvwxyz123456\n"
                            "api_key = abcdefghijklmnop1234\n")
            code, out = self.run_lint(root)
            self.assertEqual(code, 1, out)
            self.assertIn("secret-looking string", out)

    # 8. json report + exit codes on CLI edge cases
    def test_json_and_cli_edges(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self.make_skill(root, "one-bad", "Path `C:\\nope\\missing.md`.\n")
            code, out = self.run_lint(root, json_out=True)
            self.assertEqual(code, 1, out)
            data = json.loads(out)
            self.assertFalse(data["ok"])
            self.assertEqual(data["skills"][0]["name"], "one-bad")
            self.assertTrue(any("missing.md" in p for p in data["problems"]))
            # empty dir -> no SKILL.md found -> exit 1
            empty = Path(td) / "empty"
            empty.mkdir()
            code, out = self.run_lint(empty, json_out=True)
            self.assertEqual(code, 1, out)
            self.assertIn("no SKILL.md found", out)


if __name__ == "__main__":
    unittest.main(verbosity=2)
