#!/usr/bin/env python3
"""Contract tests for the multi-reviewer reviewer slot (swarm piece 2 of 5).

Run: REVIEWER_SRC_DIR=<dir with reviewer_slot.py, reviewer_gate.py, review_runner.py> \
     python -m unittest discover -s tests -v
Default source dir: the repo orchestrator/ folder. Tests only.

Contract pinned by these tests:
- reviewer.json new shape: enabled bool, require_all bool (default true), reviewers list of
  {name, provider, model, cli}. Two entries: opus-5.6 (claude-cli, claude.exe) and codex
  (codex-cli, codex.cmd); exact paths are CLAUDE and CODEX below.
- reviewer_slot.load(path) accepts both shapes and rejects bad entries with a clear error;
  require_all defaults to true when absent (gate and runner apply that default, load keeps the
  file's own keys). Old single-entry files keep loading and line_for() output identical, and
  reviewers_of() normalizes them to one reviewer named after the model.
- review_runner.run() writes {"status":"ok","approved":bool,"text":"...REVIEW: PASS|FIX",
  "verdicts":{"<name>":{"verdict":"pass|fix|error|limit","text":"..."}}}. reviewer_gate.gate()
  reads that file, approves by require_all, records every verdict in
  plan["reviewer"]["verdicts"][<name>], and never starts review when enabled is false. The gate
  tests drive the real review_runner.run with a fake reviewer process.
- review_runner.run(plan_file, settings_file, out_file, runner=...) calls runner once per
  reviewer on the same prompt, diff section capped under 12KB (12288 bytes).
"""
import json, os, sys, tempfile, unittest
from pathlib import Path
from types import SimpleNamespace

SRC = Path(os.environ.get("REVIEWER_SRC_DIR", str(Path(__file__).resolve().parents[1] / "orchestrator")))
sys.path.insert(0, str(SRC))
import reviewer_slot
import reviewer_gate

CLAUDE = "C:/Users/skyla/.local/bin/claude.exe"
CODEX = "C:/hermes/home/tools/node-26.12.1-win32-x64/codex.cmd"
R1 = {"name": "opus-5.6", "provider": "claude-cli", "model": "opus-5.6", "cli": CLAUDE}
R2 = {"name": "codex", "provider": "codex-cli", "model": "codex", "cli": CODEX}
BASE = {"fallback_model": None, "auto_review_scope": "code-pr-tuning",
        "when_limit_hit": "queue-until-reset", "max_fix_rounds": 3,
        "updated_at": "2026-12-26T00:00:00-08:00", "updated_by": "test"}
LEGACY = dict(enabled=False, model="opus", provider="claude-cli", cli=CLAUDE, **BASE)
NEW = dict(enabled=False, require_all=True, reviewers=[dict(R1), dict(R2)], **BASE)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

    def cfgfile(self, obj, name="reviewer.json"):
        p = self.root / "orchestrator" / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(obj), encoding="utf-8")
        return p

    def gate_plan(self, work_id="W-1"):
        piece = self.root / "piece"
        piece.mkdir(exist_ok=True)
        (piece / "brief.md").write_text("brief", encoding="utf-8")
        (piece / "result.md").write_text("done", encoding="utf-8")
        return {"work_id": work_id, "goal": "x", "briefs": [], "results": [str(piece / "result.md")],
                "opened_prs": [], "reviewer": {"status": "pending", "round": 1,
                                               "fix_rounds": 0, "errors": 0}}

    def run_gate_twice(self, cfg, verdicts):
        import review_runner
        self.cfgfile(dict(cfg, enabled=True))
        plan = self.gate_plan()
        started, logs = [], []

        def start(root, plan, settings, out_path):
            started.append(dict(settings))
            out_path.parent.mkdir(parents=True, exist_ok=True)
            pf, sf = self.root / "plan.json", self.root / "settings.json"
            pf.write_text(json.dumps(plan), encoding="utf-8")
            sf.write_text(json.dumps(settings), encoding="utf-8")

            def runner(argv, **kw):
                name = "opus-5.6" if any("claude" in a for a in argv) else "codex"
                return SimpleNamespace(returncode=0, stdout=verdicts[name].encode(), stderr=b"")

            review_runner.run(pf, sf, out_path, runner=runner)

        def make_fix(plan, notes, rnd):
            logs.append(("fix", rnd))

        first = reviewer_gate.gate(self.root, plan, start, logs.append, make_fix)
        second = reviewer_gate.gate(self.root, plan, start, logs.append, make_fix)
        return plan, first, second, started


class Legacy(Base):
    def test_a_legacy_single_entry_loads_identically(self):
        p = self.cfgfile(LEGACY)
        cfg = reviewer_slot.load(p)
        self.assertIs(cfg["enabled"], False)
        self.assertEqual((cfg["model"], cfg["provider"], cfg["cli"]),
                         ("opus", "claude-cli", CLAUDE))
        self.assertEqual(reviewer_slot.line_for(cfg), "Reviewer: OFF.")
        on = dict(LEGACY, enabled=True, cli=r"C:\Users\skyla\.local\bin\claude.exe")
        self.assertEqual(reviewer_slot.line_for(reviewer_slot.load(self.cfgfile(on))),
                         "Reviewer: ON, Opus on Claude CLI.")
        self.assertIs(cfg.get("require_all", True), True)
        one = reviewer_slot.reviewers_of(cfg)[0]
        self.assertEqual((one["name"], one["model"], one["provider"], one["cli"]),
                         ("opus", "opus", "claude-cli", CLAUDE))


class TwoReviewers(Base):
    def test_b_two_entry_list_loads_both_reviewers(self):
        cfg = reviewer_slot.load(self.cfgfile(NEW))
        self.assertIs(cfg["enabled"], False)
        self.assertIs(cfg["require_all"], True)
        self.assertEqual(cfg["reviewers"], [R1, R2])

    def test_b2_require_all_defaults_true(self):
        raw = dict(NEW)
        raw.pop("require_all")
        cfg = reviewer_slot.load(self.cfgfile(raw))
        self.assertIs(cfg.get("require_all", True), True)
        # behavior with the key absent: one FIX verdict still blocks approval
        plan, first, second, _ = self.run_gate_twice(
            raw, {"opus-5.6": "ok\nREVIEW: PASS", "codex": "bad\nREVIEW: FIX"})
        self.assertEqual((first, second), ("running", "running"))
        self.assertEqual(plan["reviewer"]["status"], "fix")
        self.assertEqual(plan["reviewer"].get("verdicts"), {"opus-5.6": "pass", "codex": "fix"})


class Malformed(Base):
    def check_rejected(self, raw):
        p = self.cfgfile(raw)
        with self.assertRaises(ValueError) as cm:
            reviewer_slot.load(p)
        msg = str(cm.exception).strip()
        self.assertTrue(msg, "empty error message")
        self.assertNotEqual(msg.lower(), "bad settings", "generic 'bad settings' is not clear")
        low = msg.lower()
        self.assertTrue(any(w in low for w in ("reviewer", "entry", "name", "duplicate", "index")),
                        f"error does not name the bad entry: {msg!r}")

    def test_f_malformed_entry_missing_name(self):
        raw = dict(NEW, reviewers=[dict(R1), {k: v for k, v in R2.items() if k != "name"}])
        self.check_rejected(raw)

    def test_f_malformed_entry_not_dict(self):
        self.check_rejected(dict(NEW, reviewers=["codex"]))

    def test_f_duplicate_reviewer_names(self):
        self.check_rejected(dict(NEW, reviewers=[dict(R1), dict(R1)]))


class Gate(Base):
    def test_e_enabled_false_keeps_live_review_off(self):
        self.cfgfile(NEW)
        plan = self.gate_plan()
        calls = []
        out = reviewer_gate.gate(self.root, plan,
                                 lambda *a: calls.append(a), lambda m: None, lambda *a: None)
        self.assertEqual(out, "done")
        self.assertEqual(plan["reviewer"]["status"], "skipped-off")
        self.assertEqual(calls, [])

    def test_c_require_all_true_blocks_on_one_fix(self):
        plan, first, second, started = self.run_gate_twice(
            NEW, {"opus-5.6": "ok\nREVIEW: PASS", "codex": "bad\nREVIEW: FIX"})
        self.assertEqual(first, "running")
        self.assertEqual(len(started), 1, "review should have started once")
        self.assertEqual(plan["reviewer"]["status"], "fix")
        self.assertNotEqual(second, "done")

    def test_c2_require_all_true_approves_when_all_pass(self):
        plan, first, second, _ = self.run_gate_twice(
            NEW, {"opus-5.6": "ok\nREVIEW: PASS", "codex": "ok\nREVIEW: PASS"})
        self.assertEqual((first, second), ("running", "done"))
        self.assertEqual(plan["reviewer"]["status"], "pass")

    def test_d_require_all_false_one_ok_records_every_verdict(self):
        cfg = dict(NEW, require_all=False)
        plan, first, second, _ = self.run_gate_twice(
            cfg, {"opus-5.6": "ok\nREVIEW: PASS", "codex": "bad\nREVIEW: FIX"})
        self.assertEqual((first, second), ("running", "done"))
        self.assertEqual(plan["reviewer"]["status"], "pass")
        rec = plan["reviewer"].get("verdicts")
        self.assertIsInstance(rec, dict, "every verdict must be recorded by reviewer name")
        self.assertEqual(set(rec), {"opus-5.6", "codex"})
        flat = {k: json.dumps(v).lower() for k, v in rec.items()}
        self.assertIn("pass", flat["opus-5.6"])
        self.assertIn("fix", flat["codex"])


class Diff(Base):
    def test_g_each_reviewer_gets_same_compact_diff_under_12kb(self):
        import review_runner
        brief = self.root / "brief.md"
        result = self.root / "result.md"
        brief.write_text("brief", encoding="utf-8")
        result.write_text("done", encoding="utf-8")
        plan = {"goal": "g", "boss_words": "b", "done_means": "d", "results": [str(result)],
                "opened_prs": [{"repo": "x/y", "num": 1}]}
        big = ("diff --git a/big b/big\n" + "".join(f"+line {i} xxxxxxxxxxxxxxxxxxxx\n" for i in range(1500))).encode()
        self.assertGreater(len(big), 30000)
        self.cfgfile(NEW)
        settings = self.root / "orchestrator" / "reviewer.json"
        plan_f, out_f = self.root / "plan.json", self.root / "out.json"
        plan_f.write_text(json.dumps(plan), encoding="utf-8")
        calls = []
        real_run = review_runner.subprocess.run

        def fake_gh(argv, **kw):
            self.assertEqual(argv[:3], ["gh", "pr", "diff"])
            return SimpleNamespace(returncode=0, stdout=big, stderr=b"")

        def fake_reviewer(argv, **kw):
            stdin = kw.get("input")
            calls.append((list(argv), stdin if stdin is not None else b""))
            return SimpleNamespace(returncode=0, stdout=b"looks ok\nREVIEW: PASS", stderr=b"")

        review_runner.subprocess.run = fake_gh
        try:
            review_runner.run(plan_f, settings, out_f, runner=fake_reviewer)
        finally:
            review_runner.subprocess.run = real_run
        self.assertEqual(len(calls), 2, f"expected one run per reviewer, got {len(calls)}")
        self.assertNotEqual(tuple(calls[0][0]), tuple(calls[1][0]),
                            "each reviewer must be launched with its own command")
        prompts = [p for _, p in calls]
        self.assertEqual(prompts[0], prompts[1], "reviewers must receive the same compact diff")
        prompt = prompts[0].decode("utf-8", "replace")
        marker = prompt.find("--- PR ")
        self.assertGreaterEqual(marker, 0, "prompt has no PR diff section")
        diff_part = prompt[marker:].encode("utf-8")
        self.assertLessEqual(len(diff_part), 12288,
                             f"diff sent to reviewer is {len(diff_part)} bytes, over 12KB")
        self.assertLess(len(diff_part), len(big), "diff was not compacted")


if __name__ == "__main__":
    unittest.main(verbosity=2)
