#!/usr/bin/env python3
"""Tests for memory_lint.py: one pass fixture and 4 fail fixtures.

Run:  python -m unittest discover -s tune/tools-b/tests -p "test_memory_lint.py" -v
 (or) python tune/tools-b/tests/test_memory_lint.py
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOOLS = HERE.parent
LINT = TOOLS / "memory_lint.py"
sys.path.insert(0, str(TOOLS))
import memory_lint  # noqa: E402

EXISTING = r"C:\AI\shared\hermes-tuning\repo-B\tune\vault-test\04-RESOURCES\GAME-RULES.md"


def make(tmp: Path, memory: str, user: str):
    (tmp / "MEMORY.md").write_text(memory, encoding="utf-8", newline="\n")
    (tmp / "USER.md").write_text(user, encoding="utf-8", newline="\n")
    return memory_lint.lint_dir(tmp)


GOOD_MEMORY = (
    f"Details live in the vault {EXISTING} - read the matching note.\n"
    "\u00a7\n"
    "Models: DeepSeek V4.1 Flash 1214 only. OpenKodo first, then OpenCode Go / GOAT. Never Nebius.\n"
)
GOOD_USER = (
    f"More about Boss: notes in {EXISTING}.\n"
    "\u00a7\n"
    "Short plain replies; Pacific time. No round-robin routing.\n"
)


class MemoryLintTests(unittest.TestCase):
    def test_pass(self):
        with tempfile.TemporaryDirectory() as d:
            r = make(Path(d), GOOD_MEMORY, GOOD_USER)
            self.assertTrue(r["ok"], r["problems"])
            self.assertLessEqual(r["files"]["MEMORY.md"]["chars"], 1500)
            self.assertLessEqual(r["files"]["USER.md"]["chars"], 900)

    def test_fail_fixture_too_large(self):
        with tempfile.TemporaryDirectory() as d:
            big = "x" * 1600 + "\n"
            r = make(Path(d), big, GOOD_USER)
            self.assertFalse(r["ok"])
            self.assertTrue(any("cap" in p for p in r["problems"]), r["problems"])

    def test_fail_fixture_missing_vault_path(self):
        with tempfile.TemporaryDirectory() as d:
            mem = "Details: C:\\Users\\skyla\\Documents\\HermesVault\\99-TUNE-TEST\\no-such-note.md\n\u00a7\nRule.\n"
            r = make(Path(d), mem, GOOD_USER)
            self.assertFalse(r["ok"])
            self.assertTrue(any("does not exist" in p for p in r["problems"]), r["problems"])

    def test_fail_fixture_stale_terms(self):
        for bad in ("Nebius is our fallback option.", "Routing is round-robin across providers.",
                    "The laptops have no gateway.", "Use an uncensored model."):
            with self.subTest(bad=bad), tempfile.TemporaryDirectory() as d:
                r = make(Path(d), "Rule.\n\u00a7\n" + bad + "\n", GOOD_USER)
                self.assertFalse(r["ok"], bad)
                self.assertTrue(any("stale" in p for p in r["problems"]), r["problems"])

    def test_fail_fixture_broken_separator_and_secret(self):
        with tempfile.TemporaryDirectory() as d:
            mem = "Rule one.\n\u00c2\u00a7\nRule two: api_key = abcdef1234567890abcd\n"
            r = make(Path(d), mem, GOOD_USER)
            self.assertFalse(r["ok"])
            joined = " | ".join(r["problems"])
            self.assertIn("broken separator", joined)
            self.assertIn("secret-looking", joined)

    def test_cli_exit_codes(self):
        with tempfile.TemporaryDirectory() as d:
            make(Path(d), GOOD_MEMORY, GOOD_USER)
            p = subprocess.run([sys.executable, str(LINT), d, "--json"], capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertTrue(json.loads(p.stdout)["ok"])
            (Path(d) / "USER.md").write_text("x" * 1000 + "\n", encoding="utf-8")
            p2 = subprocess.run([sys.executable, str(LINT), d], capture_output=True, text=True)
            self.assertEqual(p2.returncode, 1)
            self.assertIn("FAIL", p2.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
