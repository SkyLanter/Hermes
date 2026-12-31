#!/usr/bin/env python3
"""Contract tests for the multi-reviewer reviewer slot (swarm piece 2 of 5).

Run: REVIEWER_SRC_DIR=<dir with reviewer_slot.py, reviewer_gate.py, review_runner.py> \
     python -m unittest discover -s tests -v
Default source dir: the repo orchestrator/ folder. Tests only.

Contract pinned by these tests:
- reviewer.json new shape: enabled bool, require_all bool (default true), reviewers list of
  {name, provider, model, cli}. Generic fixtures below use opus-5.6 (claude-cli, claude.exe) and
  codex (codex-cli, codex.cmd); the shipped orchestrator/reviewer.json (deepseek-1214 first on
  custom:openkodo, then opus-5.6 on claude-cli) is pinned by Shipped tests.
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
import review_runner as rr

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


D1 = {"name": "deepseek-1214", "provider": "custom:openkodo",
      "model": "deepseek-v4.1-flash-1214", "cli": "hermes"}


class Shipped(Base):
    def shipped_cfg(self):
        import reviewer_slot
        path = Path(reviewer_slot.__file__).with_name("reviewer.json")
        return path, reviewer_slot.load(path)

    def test_shipped_config_deepseek_first_opus_second(self):
        import reviewer_slot
        _path, cfg = self.shipped_cfg()
        self.assertIs(cfg["enabled"], False)
        self.assertIs(cfg["require_all"], True)
        self.assertIs(cfg["loop_on_no"], True)
        rs = reviewer_slot.reviewers_of(cfg)
        self.assertEqual([r["name"] for r in rs], ["deepseek-1214", "opus-5.6"])
        self.assertEqual((rs[0]["provider"], rs[0]["model"], rs[0]["cli"]),
                         ("custom:openkodo", "deepseek-v4.1-flash-1214", "hermes"))
        self.assertEqual((rs[1]["provider"], rs[1]["model"]), ("claude-cli", "opus-5.6"))

    def test_hermes_reviewer_uses_query_file(self):
        import review_runner
        prompt = self.root / "p.md"
        prompt.write_text("Review this", encoding="utf-8")
        argv, stdin = review_runner.command(dict(D1), prompt)
        self.assertEqual(argv, ["hermes", "chat", "-Q", "--provider", "custom:openkodo", "-m",
                                "deepseek-v4.1-flash-1214", "--query-file", str(prompt)])
        self.assertIsNone(stdin)
        self.assertEqual(review_runner.MODEL_IDS[("custom:openkodo", "deepseek")], "deepseek-v4.1-flash-1214")

    def test_order_kept_across_fix_round_and_same_prompt(self):
        import review_runner
        self.cfgfile(dict(NEW, reviewers=[dict(D1), dict(R1)], enabled=True))
        plan = self.gate_plan()
        order, prompts = [], []
        rounds = {"n": 0}

        def start(root, plan, settings, out_path):
            rounds["n"] += 1
            out_path.parent.mkdir(parents=True, exist_ok=True)
            pf, sf = self.root / "plan.json", self.root / "settings.json"
            pf.write_text(json.dumps(plan), encoding="utf-8")
            sf.write_text(json.dumps(settings), encoding="utf-8")

            def runner(argv, **kw):
                name = "deepseek-1214" if "custom:openkodo" in argv else "opus-5.6"
                order.append(name)
                if "--query-file" in argv:
                    prompts.append(Path(argv[argv.index("--query-file") + 1]).read_bytes())
                else:
                    prompts.append(kw.get("input") or b"")
                last = "REVIEW: FIX" if (rounds["n"] == 1 and name == "deepseek-1214") else "REVIEW: PASS"
                return SimpleNamespace(returncode=0, stdout=("note\n" + last).encode(), stderr=b"")

            review_runner.run(pf, sf, out_path, runner=runner)

        logs = []
        outs = []
        for _ in range(4):
            outs.append(reviewer_gate.gate(self.root, plan, start, logs.append,
                                           lambda p, n, r: logs.append(("fix", r))))
            if _ == 1:
                self.assertEqual(plan["reviewer"]["status"], "fix")
        self.assertEqual(outs, ["running", "running", "running", "done"])
        self.assertEqual(plan["reviewer"]["status"], "pass")
        self.assertEqual(len(order), 2 + 2)  # fix tick started no extra review
        self.assertEqual(order, ["deepseek-1214", "opus-5.6", "deepseek-1214", "opus-5.6"])
        self.assertEqual(logs, [("fix", 1)])
        self.assertEqual(len(prompts), 4)
        self.assertEqual(prompts[0], prompts[1])
        self.assertEqual(prompts[2], prompts[3])
        self.assertTrue(prompts[0].startswith(b"You are the Reviewer."))

    def test_say_use_opus_switches_provider_and_status_ok(self):
        import reviewer_slot
        _path, cfg = self.shipped_cfg()
        new = reviewer_slot.apply_choice(cfg, "opus", None, None)
        first = new["reviewers"][0]
        self.assertEqual((first["provider"], first["model"], first["cli"]),
                         ("claude-cli", "opus", reviewer_slot.CLAUDE_EXE))
        self.assertEqual(new["reviewers"][1]["name"], "opus-5.6")
        on = reviewer_slot.line_for(dict(cfg, enabled=True))
        self.assertIn("2 reviewers (deepseek-1214, opus-5.6)", on)
        self.assertNotIn("can't review", on)

    def test_off_works_with_malformed_reviewers(self):
        import reviewer_slot
        bad = dict(NEW, reviewers=[{"name": "x", "provider": "claude-cli", "model": "opus", "cli": ""}])
        p = self.cfgfile(bad)
        rc = reviewer_slot.main(["off", "--config", str(p)])
        self.assertEqual(rc, 0)
        self.assertIs(reviewer_slot.load(p)["enabled"], False)

    def test_short_configs_load_with_defaults(self):
        import reviewer_slot
        short = {"enabled": False, "reviewers": [dict(D1), dict(R1)]}
        cfg = reviewer_slot.load(self.cfgfile(short))
        self.assertEqual((cfg["max_fix_rounds"], cfg["auto_review_scope"], cfg["when_limit_hit"]),
                         (3, "code-pr-tuning", "queue-until-reset"))
        old = {"enabled": False, "model": "opus", "provider": "claude-cli", "cli": CLAUDE}
        cfg = reviewer_slot.load(self.cfgfile(old, "old.json"))
        self.assertEqual(cfg["max_fix_rounds"], 3)

    def test_error_messages_name_the_field_and_duplicate(self):
        import reviewer_slot
        with self.assertRaises(ValueError) as cm:
            reviewer_slot.load(self.cfgfile(dict(NEW, reviewers=[{k: v for k, v in R1.items() if k != "cli"}])))
        self.assertIn("field 'cli'", str(cm.exception))
        with self.assertRaises(ValueError) as cm:
            reviewer_slot.load(self.cfgfile(dict(NEW, reviewers=[dict(R1), dict(R1)])))
        self.assertIn("duplicate", str(cm.exception).lower())

    def test_unsupported_runner_message_is_kept(self):
        import review_runner
        result = self.root / "result.md"
        result.write_text("done", encoding="utf-8")
        (self.root / "brief.md").write_text("brief", encoding="utf-8")
        plan = {"goal": "g", "boss_words": "b", "done_means": "d", "results": [str(result)], "opened_prs": []}
        bad = {"enabled": True, "reviewers": [{"name": "x", "provider": "weird", "model": "m", "cli": "c"}]}
        pf, sf = self.root / "p.json", self.root / "s.json"
        pf.write_text(json.dumps(plan), encoding="utf-8")
        sf.write_text(json.dumps(bad), encoding="utf-8")
        body = review_runner.run(pf, sf, self.root / "o.json",
                                 runner=lambda *a, **k: SimpleNamespace(returncode=0, stdout=b"", stderr=b""))
        self.assertEqual(body["status"], "error")
        self.assertIn("reviewer cannot run", body["why"])

    def test_require_all_false_one_pass_one_error_still_approves(self):
        import review_runner
        self.cfgfile(dict(NEW, reviewers=[dict(D1), dict(R1)], require_all=False, loop_on_no=False, enabled=True))
        plan = self.gate_plan()
        outs = []
        def start(root, plan, settings, out_path):
            out_path.parent.mkdir(parents=True, exist_ok=True)
            pf, sf = self.root / "plan.json", self.root / "settings.json"
            pf.write_text(json.dumps(plan), encoding="utf-8")
            sf.write_text(json.dumps(settings), encoding="utf-8")
            def runner(argv, **kw):
                if "custom:openkodo" in argv:
                    return SimpleNamespace(returncode=0, stdout=b"good\nREVIEW: PASS", stderr=b"")
                return SimpleNamespace(returncode=1, stdout=b"", stderr=b"crashed")
            body = review_runner.run(pf, sf, out_path, runner=runner)
            self.assertEqual(body["status"], "ok")
            self.assertIs(body["approved"], True)
            self.assertEqual(body["verdicts"]["opus-5.6"]["verdict"], "error")
        for _ in range(2):
            outs.append(reviewer_gate.gate(self.root, plan, start, lambda m: None, lambda *a: None))
        self.assertEqual(outs, ["running", "done"])
        self.assertEqual(plan["reviewer"]["status"], "pass")

    def test_unsupported_signal_id_names_reason(self):
        self.cfgfile(dict(NEW, reviewers=[{"name": "x", "provider": "weird", "model": "m", "cli": "c"}], enabled=True))
        plan = self.gate_plan()
        out = reviewer_gate.gate(self.root, plan, lambda *a: None, lambda m: None, lambda *a: None)
        self.assertEqual(out, "running")
        ids = [s["id"] for s in plan.get("signals", []) if s["kind"] == "blocker"]
        self.assertTrue(any(i.startswith("revunsup:") for i in ids), ids)

    def test_max_fix_rounds_five_is_honored(self):
        import review_runner
        self.cfgfile(dict(NEW, reviewers=[dict(D1), dict(R1)], max_fix_rounds=5, enabled=True))
        plan = self.gate_plan()
        starts = {"n": 0}

        def start(root, plan, settings, out_path):
            starts["n"] += 1
            out_path.parent.mkdir(parents=True, exist_ok=True)
            pf, sf = self.root / "plan.json", self.root / "settings.json"
            pf.write_text(json.dumps(plan), encoding="utf-8")
            sf.write_text(json.dumps(settings), encoding="utf-8")

            def runner(argv, **kw):
                return SimpleNamespace(returncode=0, stdout=b"bad\nREVIEW: FIX", stderr=b"")

            review_runner.run(pf, sf, out_path, runner=runner)

        out = "running"
        for _ in range(30):
            out = reviewer_gate.gate(self.root, plan, start, lambda m: None, lambda *a: None)
            if out == "blocked":
                break
        self.assertEqual(out, "blocked")
        self.assertEqual(plan["reviewer"]["fix_rounds"], 5)
        self.assertEqual(starts["n"], 6)

    def test_provider_only_switch_on_shipped_list(self):
        import reviewer_slot
        _path, cfg = self.shipped_cfg()
        c = reviewer_slot.apply_choice(cfg, None, "claude-cli", None)
        first = c["reviewers"][0]
        self.assertEqual((first["provider"], first["model"], first["cli"]),
                         ("claude-cli", "opus", reviewer_slot.CLAUDE_EXE))
        x = reviewer_slot.apply_choice(cfg, None, "codex-cli", None)
        first = x["reviewers"][0]
        self.assertEqual((first["provider"], first["model"], first["cli"]), ("codex-cli", "codex", "codex"))
        self.assertEqual(x["reviewers"][1]["name"], "opus-5.6")

    def test_opus_command_uses_canonical_model_id(self):
        import review_runner
        prompt = self.root / "p.md"
        prompt.write_text("Review this", encoding="utf-8")
        argv, stdin = review_runner.command(dict(R1), prompt)
        self.assertEqual(argv[:4], [CLAUDE, "-p", "--model", "claude-opus-5-6"])
        self.assertEqual(stdin, "Review this")

    def test_limit_verdicts_recorded_per_reviewer(self):
        self.cfgfile(dict(NEW, reviewers=[dict(D1), dict(R1)], enabled=True))
        plan = self.gate_plan()
        def start(root, plan, settings, out_path):
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(json.dumps({"status": "limit", "reset_at": 9999999999.0,
                "verdicts": {"deepseek-1214": {"verdict": "limit"}, "opus-5.6": {"verdict": "error"}}}),
                encoding="utf-8")
        out1 = reviewer_gate.gate(self.root, plan, start, lambda m: None, lambda *a: None, now=100.0)
        out2 = reviewer_gate.gate(self.root, plan, start, lambda m: None, lambda *a: None, now=101.0)
        self.assertEqual((out1, out2), ("running", "running"))
        self.assertEqual(plan["reviewer"]["status"], "waiting-limit")
        self.assertEqual(plan["reviewer"]["verdicts"], {"deepseek-1214": "limit", "opus-5.6": "error"})

    def test_cli_bad_settings_file_exits_1(self):
        import io
        from contextlib import redirect_stdout
        import reviewer_slot
        bad = dict(NEW, reviewers=[{k: v for k, v in R1.items() if k != "cli"}])
        p = self.cfgfile(bad)
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = reviewer_slot.main(["status", "--config", str(p)])
        self.assertEqual(rc, 1)
        self.assertIn("field 'cli'", buf.getvalue())
        self.assertEqual(reviewer_slot.main(["on", "--config", str(p)]), 1)

    def test_gate_bad_verdicts_container_and_bad_reset_at(self):
        self.cfgfile(dict(NEW, reviewers=[dict(D1), dict(R1)], enabled=True))
        plan = self.gate_plan()

        def start(root, plan, settings, out_path):
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(json.dumps({"status": "ok", "text": "x\nREVIEW: PASS",
                "verdicts": ["deepseek-1214", "opus-5.6"]}), encoding="utf-8")

        a = reviewer_gate.gate(self.root, plan, start, lambda m: None, lambda *a: None, now=100.0)
        b = reviewer_gate.gate(self.root, plan, start, lambda m: None, lambda *a: None, now=101.0)
        self.assertEqual((a, b), ("running", "running"))
        self.assertEqual(plan["reviewer"]["errors"], 1)
        self.assertNotEqual(plan["reviewer"]["status"], "pass")

        plan2 = self.gate_plan()

        def start2(root, plan, settings, out_path):
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(json.dumps({"status": "limit", "reset_at": "soon",
                "verdicts": {"deepseek-1214": {"verdict": "limit"}, "opus-5.6": {"verdict": "limit"}}}),
                encoding="utf-8")

        a = reviewer_gate.gate(self.root, plan2, start2, lambda m: None, lambda *a: None, now=100.0)
        b = reviewer_gate.gate(self.root, plan2, start2, lambda m: None, lambda *a: None, now=101.0)
        self.assertEqual((a, b), ("running", "running"))
        self.assertEqual(plan2["reviewer"]["status"], "waiting-limit")
        self.assertGreater(plan2["reviewer"]["reset_at"], 101.0 + 4 * 3600)

    def test_auto_review_scope_all_reviews_small_research(self):
        self.cfgfile(dict(NEW, reviewers=[dict(D1), dict(R1)], enabled=True, auto_review_scope="all"))
        piece = self.root / "piece"
        piece.mkdir(exist_ok=True)
        (piece / "brief.md").write_text("brief", encoding="utf-8")
        (piece / "result.md").write_text("done", encoding="utf-8")
        plan = {"work_id": "W-2", "goal": "x", "briefs": [{"kind": "research"}], "results": [str(piece / "result.md")],
                "opened_prs": [], "reviewer": {"status": "pending", "round": 1, "fix_rounds": 0, "errors": 0}}
        calls = []
        out = reviewer_gate.gate(self.root, plan, lambda *a: calls.append(a), lambda m: None, lambda *a: None)
        self.assertEqual(out, "running")
        self.assertEqual(len(calls), 1)
        self.assertEqual(plan["reviewer"]["status"], "running")

    def test_one_reviewer_raising_does_not_stop_the_other(self):
        import review_runner
        result = self.root / "result.md"
        result.write_text("done", encoding="utf-8")
        (self.root / "brief.md").write_text("brief", encoding="utf-8")
        plan = {"goal": "g", "boss_words": "b", "done_means": "d", "results": [str(result)], "opened_prs": []}
        self.cfgfile(NEW)
        pf, out_f = self.root / "plan.json", self.root / "out.json"
        pf.write_text(json.dumps(plan), encoding="utf-8")
        seen = []

        def runner(argv, **kw):
            name = "opus-5.6" if any("claude" in a for a in argv) else "codex"
            seen.append(name)
            if name == "opus-5.6":
                raise FileNotFoundError("claude.exe missing")
            return SimpleNamespace(returncode=0, stdout=b"ok\nREVIEW: PASS", stderr=b"")

        body = review_runner.run(pf, self.root / "orchestrator" / "reviewer.json", out_f, runner=runner)
        self.assertEqual(seen, ["opus-5.6", "codex"])
        self.assertEqual(set(body["verdicts"]), {"opus-5.6", "codex"})
        self.assertEqual(body["verdicts"]["opus-5.6"]["verdict"], "error")
        self.assertEqual(body["verdicts"]["codex"]["verdict"], "pass")
        self.assertEqual(body["status"], "error")

    def test_gate_rejects_pass_text_with_missing_verdict(self):
        self.cfgfile(dict(NEW, reviewers=[dict(D1), dict(R1)], enabled=True))
        plan = self.gate_plan()

        def start(root, plan, settings, out_path):
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(json.dumps({"status": "ok", "approved": True,
                "verdicts": {"opus-5.6": {"verdict": "pass"}},
                "text": "only one reviewer\nREVIEW: PASS"}), encoding="utf-8")

        outs = []
        for _ in range(2):
            outs.append(reviewer_gate.gate(self.root, plan, start, lambda m: None, lambda *a: None))
        self.assertEqual(outs, ["running", "running"])
        self.assertNotEqual(plan["reviewer"]["status"], "pass")
        self.assertEqual(plan["reviewer"]["errors"], 1)

    def test_gate_require_all_false_needs_one_recorded_pass(self):
        self.cfgfile(dict(NEW, reviewers=[dict(D1), dict(R1)], require_all=False, loop_on_no=False, enabled=True))
        plan = self.gate_plan()

        def start(root, plan, settings, out_path):
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(json.dumps({"status": "ok", "approved": True,
                "verdicts": {"deepseek-1214": {"verdict": "error"}, "opus-5.6": {"verdict": "fix"}},
                "text": "forged\nREVIEW: PASS"}), encoding="utf-8")

        outs = []
        for _ in range(2):
            outs.append(reviewer_gate.gate(self.root, plan, start, lambda m: None, lambda *a: None))
        self.assertEqual(outs, ["running", "running"])
        self.assertNotEqual(plan["reviewer"]["status"], "pass")
        self.assertEqual(plan["reviewer"]["errors"], 1)

    def test_gate_handles_non_object_verdict_file_and_bad_entry(self):
        self.cfgfile(dict(NEW, reviewers=[dict(D1), dict(R1)], enabled=True))
        plan = self.gate_plan()

        def start(root, plan, settings, out_path):
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(json.dumps(["not", "an", "object"]), encoding="utf-8")

        out1 = reviewer_gate.gate(self.root, plan, start, lambda m: None, lambda *a: None, now=100.0)
        out2 = reviewer_gate.gate(self.root, plan, start, lambda m: None, lambda *a: None, now=101.0)
        self.assertEqual((out1, out2), ("running", "running"))
        self.assertEqual(plan["reviewer"]["errors"], 1)

        plan2 = self.gate_plan()

        def start2(root, plan, settings, out_path):
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(json.dumps({"status": "ok", "approved": True,
                "verdicts": {"deepseek-1214": "pass", "opus-5.6": {"verdict": "pass"}},
                "text": "bad entry\nREVIEW: PASS"}), encoding="utf-8")

        a = reviewer_gate.gate(self.root, plan2, start2, lambda m: None, lambda *a: None, now=100.0)
        b = reviewer_gate.gate(self.root, plan2, start2, lambda m: None, lambda *a: None, now=101.0)
        self.assertEqual((a, b), ("running", "running"))
        self.assertNotEqual(plan2["reviewer"]["status"], "pass")

    def test_gate_error_with_why_records_blocker_and_limit_does_not(self):
        self.cfgfile(dict(NEW, reviewers=[dict(D1), dict(R1)], enabled=True))
        plan = self.gate_plan()

        def start_err(root, plan, settings, out_path):
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(json.dumps({"status": "error",
                "why": "ValueError: Claude CLI not found at 'C:/x/claude.exe'",
                "verdicts": {"deepseek-1214": {"verdict": "pass"}, "opus-5.6": {"verdict": "error"}}}),
                encoding="utf-8")

        a = reviewer_gate.gate(self.root, plan, start_err, lambda m: None, lambda *a: None, now=100.0)
        b = reviewer_gate.gate(self.root, plan, start_err, lambda m: None, lambda *a: None, now=101.0)
        self.assertEqual((a, b), ("running", "running"))
        block = [s for s in plan.get("signals", []) if s["kind"] == "blocker"]
        self.assertEqual(len(block), 1)
        self.assertIn("review failed:", block[0]["text"])
        self.assertIn("Claude CLI not found", block[0]["text"])
        self.assertTrue(block[0]["id"].startswith("reverr:"))

        plan2 = self.gate_plan()

        def start_limit(root, plan, settings, out_path):
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(json.dumps({"status": "limit", "reset_at": 9000.0,
                "verdicts": {"deepseek-1214": {"verdict": "limit"}, "opus-5.6": {"verdict": "limit"}}}),
                encoding="utf-8")

        c = reviewer_gate.gate(self.root, plan2, start_limit, lambda m: None, lambda *a: None, now=100.0)
        d = reviewer_gate.gate(self.root, plan2, start_limit, lambda m: None, lambda *a: None, now=101.0)
        self.assertEqual((c, d), ("running", "running"))
        self.assertEqual(plan2["reviewer"]["status"], "waiting-limit")
        self.assertEqual([s for s in plan2.get("signals", []) if s["kind"] == "blocker"], [])

    def test_huge_diff_over_material_cap_still_reviewed(self):
        import review_runner
        brief = self.root / "brief.md"
        result = self.root / "result.md"
        brief.write_text("b", encoding="utf-8")
        result.write_text("done", encoding="utf-8")
        plan = {"goal": "g", "boss_words": "b", "done_means": "d", "results": [str(result)],
                "opened_prs": [{"repo": "x/y", "num": 13}]}
        big = b"diff --git a/x b/x\n" + b"".join(f"+line {i} wwwwwwwwwwwwwwwwwwww\n".encode() for i in range(7000))
        self.assertGreater(len(big), 200_000)
        self.cfgfile(NEW)
        pf, out_f = self.root / "plan.json", self.root / "out.json"
        pf.write_text(json.dumps(plan), encoding="utf-8")
        prompts = []
        real_run = review_runner.subprocess.run

        def fake_gh(argv, **kw):
            return SimpleNamespace(returncode=0, stdout=big, stderr=b"")

        def fake_reviewer(argv, **kw):
            prompts.append(kw.get("input") or b"")
            return SimpleNamespace(returncode=0, stdout=b"ok\nREVIEW: PASS", stderr=b"")

        review_runner.subprocess.run = fake_gh
        try:
            body = review_runner.run(pf, self.root / "orchestrator" / "reviewer.json", out_f, runner=fake_reviewer)
        finally:
            review_runner.subprocess.run = real_run
        self.assertEqual(body["status"], "ok")
        self.assertEqual(len(prompts), 2)
        prompt = prompts[0].decode("utf-8", "replace")
        self.assertIn("[compact diff cut at 12KB]", prompt)
        self.assertLessEqual(len(prompt.encode("utf-8")), 12288)

    def test_waiting_limit_queues_even_if_config_changes(self):
        self.cfgfile(dict(NEW, reviewers=[dict(R1), dict(R2)], enabled=True))
        plan = self.gate_plan()
        plan["reviewer"] = {"status": "waiting-limit", "round": 1, "fix_rounds": 0, "errors": 1,
                           "reset_at": 2000.0, "started_at": 100.0,
                           "settings": dict(NEW, reviewers=[dict(D1), dict(R1)])}
        calls = []
        out = reviewer_gate.gate(self.root, plan, lambda *a: calls.append(a), lambda m: None,
                                 lambda *a: None, now=500.0)
        self.assertEqual(out, "running")
        self.assertEqual(calls, [])
        self.assertEqual(plan["reviewer"]["status"], "waiting-limit")
        self.cfgfile(dict(NEW, reviewers=[dict(R1), dict(R2)], enabled=False))
        out2 = reviewer_gate.gate(self.root, plan, lambda *a: calls.append(a), lambda m: None,
                                  lambda *a: None, now=600.0)
        self.assertEqual(out2, "running")
        self.assertEqual(calls, [])
        self.assertEqual(plan["reviewer"]["status"], "waiting-limit")

    def test_reset_at_bool_and_inf_use_default(self):
        self.cfgfile(dict(NEW, reviewers=[dict(D1), dict(R1)], enabled=True))
        for bad in (True, "inf", None):
            plan = self.gate_plan()

            def start(root, plan, settings, out_path, bad=bad):
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_text(json.dumps({"status": "limit", "reset_at": bad,
                    "verdicts": {"deepseek-1214": {"verdict": "limit"}, "opus-5.6": {"verdict": "limit"}}}),
                    encoding="utf-8")

            reviewer_gate.gate(self.root, plan, start, lambda m: None, lambda *a: None, now=100.0)
            reviewer_gate.gate(self.root, plan, start, lambda m: None, lambda *a: None, now=101.0)
            self.assertEqual(plan["reviewer"]["status"], "waiting-limit")
            self.assertAlmostEqual(plan["reviewer"]["reset_at"], 101.0 + 5 * 3600, delta=5.0)


class DiffBig(Base):
    def test_h_results_trimmed_but_pr_diff_always_kept(self):
        import review_runner
        brief = self.root / "brief.md"
        result = self.root / "result.md"
        brief.write_text("brief", encoding="utf-8")
        result.write_text("r" * 25000, encoding="utf-8")
        plan = {"goal": "g", "boss_words": "b", "done_means": "d", "results": [str(result)],
                "opened_prs": [{"repo": "x/y", "num": 7}]}
        big = (b"diff --git a/x b/x\n" + b"".join(f"+line {i} yyyyyyyyyyyyyyyyyy\n".encode() for i in range(2000)))
        self.cfgfile(NEW)
        plan_f, out_f = self.root / "plan.json", self.root / "out.json"
        plan_f.write_text(json.dumps(plan), encoding="utf-8")
        prompts = []
        real_run = review_runner.subprocess.run

        def fake_gh(argv, **kw):
            return SimpleNamespace(returncode=0, stdout=big, stderr=b"")

        def fake_reviewer(argv, **kw):
            prompts.append(kw.get("input") or b"")
            return SimpleNamespace(returncode=0, stdout=b"ok\nREVIEW: PASS", stderr=b"")

        review_runner.subprocess.run = fake_gh
        try:
            review_runner.run(plan_f, self.root / "orchestrator" / "reviewer.json", out_f, runner=fake_reviewer)
        finally:
            review_runner.subprocess.run = real_run
        self.assertEqual(len(prompts), 2)
        self.assertEqual(prompts[0], prompts[1])
        prompt = prompts[0].decode("utf-8", "replace")
        self.assertIn("--- PR x/y#7 diff ---", prompt)
        self.assertIn("+line 0 yyyyyyyyyyyyyyyyyy", prompt)
        self.assertLessEqual(len(prompt.encode("utf-8")), 12288)


    def test_results_kept_and_marked_with_huge_diff(self):
        import review_runner
        brief = self.root / "brief.md"
        result = self.root / "result.md"
        brief.write_text("brief", encoding="utf-8")
        result.write_text("short result", encoding="utf-8")
        plan = {"goal": "g", "boss_words": "b", "done_means": "d", "results": [str(result)],
                "opened_prs": [{"repo": "x/y", "num": 8}]}
        big = (b"diff --git a/x b/x\n" + b"".join(f"+line {i} zzzzzzzzzzzzzzzzzz\n".encode() for i in range(2000)))
        self.cfgfile(NEW)
        pf, out_f = self.root / "plan.json", self.root / "out.json"
        pf.write_text(json.dumps(plan), encoding="utf-8")
        prompts = []
        real_run = review_runner.subprocess.run

        def fake_gh(argv, **kw):
            return SimpleNamespace(returncode=0, stdout=big, stderr=b"")

        def fake_reviewer(argv, **kw):
            prompts.append(kw.get("input") or b"")
            return SimpleNamespace(returncode=0, stdout=b"ok\nREVIEW: PASS", stderr=b"")

        review_runner.subprocess.run = fake_gh
        try:
            review_runner.run(pf, self.root / "orchestrator" / "reviewer.json", out_f, runner=fake_reviewer)
        finally:
            review_runner.subprocess.run = real_run
        prompt = prompts[0].decode("utf-8", "replace")
        self.assertIn("short result", prompt)
        self.assertIn("--- PR x/y#8 diff ---", prompt)
        self.assertIn("[compact diff cut at 12KB]", prompt)
        self.assertLessEqual(len(prompt.encode("utf-8")), 12288)

        result.write_text("r" * 25000, encoding="utf-8")
        prompts.clear()
        review_runner.subprocess.run = fake_gh
        try:
            review_runner.run(pf, self.root / "orchestrator" / "reviewer.json", out_f, runner=fake_reviewer)
        finally:
            review_runner.subprocess.run = real_run
        prompt = prompts[0].decode("utf-8", "replace")
        self.assertIn("[results cut at 12KB]", prompt)
        self.assertIn("--- PR x/y#8 diff ---", prompt)
        self.assertLessEqual(len(prompt.encode("utf-8")), 12288)

    def test_big_head_not_cut_when_it_fits(self):
        import review_runner
        brief = self.root / "brief.md"
        result = self.root / "result.md"
        brief.write_text("brief", encoding="utf-8")
        result.write_text("done", encoding="utf-8")
        goal_text = "G" * 3000
        plan = {"goal": goal_text, "boss_words": "b", "done_means": "d", "results": [str(result)],
                "opened_prs": [{"repo": "x/y", "num": 9}]}
        self.cfgfile(NEW)
        pf, out_f = self.root / "plan.json", self.root / "out.json"
        pf.write_text(json.dumps(plan), encoding="utf-8")
        prompts = []
        real_run = review_runner.subprocess.run

        def fake_gh(argv, **kw):
            return SimpleNamespace(returncode=0, stdout=b"diff --git a/x b/x\n+small\n", stderr=b"")

        def fake_reviewer(argv, **kw):
            prompts.append(kw.get("input") or b"")
            return SimpleNamespace(returncode=0, stdout=b"ok\nREVIEW: PASS", stderr=b"")

        review_runner.subprocess.run = fake_gh
        try:
            review_runner.run(pf, self.root / "orchestrator" / "reviewer.json", out_f, runner=fake_reviewer)
        finally:
            review_runner.subprocess.run = real_run
        prompt = prompts[0].decode("utf-8", "replace")
        self.assertIn(goal_text, prompt)
        self.assertNotIn("[goal cut at 12KB]", prompt)


    def test_near_cap_head_keeps_small_diff_intact(self):
        import review_runner
        brief = self.root / "brief.md"
        result = self.root / "result.md"
        brief.write_text("brief", encoding="utf-8")
        result.write_text("done", encoding="utf-8")
        plan = {"goal": "G" * 11800, "boss_words": "b", "done_means": "d", "results": [str(result)],
                "opened_prs": [{"repo": "x/y", "num": 10}]}
        small = b"diff --git a/small b/small\n+hello world\n"
        self.cfgfile(NEW)
        pf, out_f = self.root / "plan.json", self.root / "out.json"
        pf.write_text(json.dumps(plan), encoding="utf-8")
        prompts = []
        real_run = review_runner.subprocess.run

        def fake_gh(argv, **kw):
            return SimpleNamespace(returncode=0, stdout=small, stderr=b"")

        def fake_reviewer(argv, **kw):
            prompts.append(kw.get("input") or b"")
            return SimpleNamespace(returncode=0, stdout=b"ok\nREVIEW: PASS", stderr=b"")

        review_runner.subprocess.run = fake_gh
        try:
            review_runner.run(pf, self.root / "orchestrator" / "reviewer.json", out_f, runner=fake_reviewer)
        finally:
            review_runner.subprocess.run = real_run
        prompt = prompts[0].decode("utf-8", "replace")
        self.assertIn("--- PR x/y#10 diff ---", prompt)
        self.assertIn("+hello world", prompt)
        self.assertNotIn("[compact diff cut at 12KB]", prompt)
        self.assertLessEqual(len(prompt.encode("utf-8")), 12288)


    def test_long_results_use_leftover_room(self):
        import review_runner
        brief = self.root / "brief.md"
        result = self.root / "result.md"
        brief.write_text("b", encoding="utf-8")
        result.write_text("".join(f"result line {i:04d} abcdefghijklmnopqrstuvwxyz\n" for i in range(400)),
                          encoding="utf-8")
        plan = {"goal": "g", "boss_words": "b", "done_means": "d", "results": [str(result)],
                "opened_prs": [{"repo": "x/y", "num": 11}]}
        self.cfgfile(NEW)
        pf, out_f = self.root / "plan.json", self.root / "out.json"
        pf.write_text(json.dumps(plan), encoding="utf-8")
        prompts = []
        real_run = review_runner.subprocess.run

        def fake_gh(argv, **kw):
            return SimpleNamespace(returncode=0, stdout=b"diff --git a/x b/x\n+small\n", stderr=b"")

        def fake_reviewer(argv, **kw):
            prompts.append(kw.get("input") or b"")
            return SimpleNamespace(returncode=0, stdout=b"ok\nREVIEW: PASS", stderr=b"")

        review_runner.subprocess.run = fake_gh
        try:
            review_runner.run(pf, self.root / "orchestrator" / "reviewer.json", out_f, runner=fake_reviewer)
        finally:
            review_runner.subprocess.run = real_run
        prompt = prompts[0].decode("utf-8", "replace")
        self.assertIn("[results cut at 12KB]", prompt)
        self.assertIn("result line 0200", prompt)
        self.assertIn("--- PR x/y#11 diff ---", prompt)
        self.assertGreater(len(prompt.encode("utf-8")), 10000)
        self.assertLessEqual(len(prompt.encode("utf-8")), 12288)


    def test_large_diff_keeps_half_of_body_budget(self):
        import review_runner
        brief = self.root / "brief.md"
        result = self.root / "result.md"
        brief.write_text("b", encoding="utf-8")
        result.write_text("done", encoding="utf-8")
        plan = {"goal": "g", "boss_words": "b", "done_means": "d", "results": [str(result)],
                "opened_prs": [{"repo": "x/y", "num": 12}]}
        big = b"diff --git a/x b/x\n" + b"".join(f"+line {i} qqqqqqqqqqqqqqqqqq\n".encode() for i in range(2000))
        self.cfgfile(NEW)
        pf, out_f = self.root / "plan.json", self.root / "out.json"
        pf.write_text(json.dumps(plan), encoding="utf-8")
        prompts = []
        real_run = review_runner.subprocess.run

        def fake_gh(argv, **kw):
            return SimpleNamespace(returncode=0, stdout=big, stderr=b"")

        def fake_reviewer(argv, **kw):
            prompts.append(kw.get("input") or b"")
            return SimpleNamespace(returncode=0, stdout=b"ok\nREVIEW: PASS", stderr=b"")

        review_runner.subprocess.run = fake_gh
        try:
            review_runner.run(pf, self.root / "orchestrator" / "reviewer.json", out_f, runner=fake_reviewer)
        finally:
            review_runner.subprocess.run = real_run
        prompt = prompts[0].decode("utf-8", "replace")
        idx = prompt.find("--- PR ")
        self.assertGreaterEqual(idx, 0)
        diff_part = prompt[idx:].encode("utf-8")
        body_cap = 12288 - len(review_runner.PROMPT_HEAD.encode("utf-8"))
        self.assertGreaterEqual(len(diff_part), body_cap // 2 - 8)
        self.assertLessEqual(len(prompt.encode("utf-8")), 12288)


class OpusClaudeCliOnly(Base):
    """Opus 5.6 must run only through the Claude Code CLI subscription (claude-cli), never OpenKodo."""

    def _files(self, settings):
        plan = self.gate_plan()
        pf, sf = self.root / "plan.json", self.root / "settings.json"
        pf.write_text(json.dumps({k: plan[k] for k in ("work_id", "goal", "results", "opened_prs")}),
                      encoding="utf-8")
        sf.write_text(json.dumps(settings), encoding="utf-8")
        return pf, sf, self.root / "out.json"

    def test_opus_rejected_on_every_non_claude_provider(self):
        import reviewer_slot
        for prov, model in (("custom:openkodo", "opus-5.6"), ("custom:openkodo", "claude-opus-5-6"),
                            ("opencode-go", "opus-5.6"), ("commandcode", "claude-opus-5-6"),
                            ("custom:vercel", "opus")):
            self.assertFalse(reviewer_slot.model_fits(model, prov), (model, prov))
            raw = dict(NEW, reviewers=[dict(R1, provider=prov, model=model)])
            with self.assertRaises(ValueError) as cm:
                reviewer_slot.load(self.cfgfile(raw))
            self.assertIn("claude-cli", str(cm.exception))
            self.assertIn("OpenKodo", str(cm.exception))

    def test_deepseek_and_codex_routes_unchanged(self):
        import reviewer_slot
        self.assertTrue(reviewer_slot.model_fits("deepseek-v4.1-flash-1214", "custom:openkodo"))
        self.assertTrue(reviewer_slot.model_fits("deepseek", "opencode-go"))
        self.assertTrue(reviewer_slot.model_fits("gpt-5-codex", "custom:openkodo"))
        self.assertTrue(reviewer_slot.model_fits("codex", "codex-cli"))
        self.assertTrue(reviewer_slot.model_fits("opus-5.6", "claude-cli"))
        self.assertFalse(reviewer_slot.model_fits("codex", "custom:openkodo"))

    def test_legacy_opus_on_openkodo_refused(self):
        import reviewer_slot
        cfg = dict(LEGACY, provider="custom:openkodo", model="opus-5.6")
        with self.assertRaises(ValueError) as cm:
            reviewer_slot.load(self.cfgfile(cfg))
        self.assertIn("claude-cli", str(cm.exception))
        with self.assertRaises(ValueError) as cm:
            reviewer_slot.reviewers_of(cfg)
        self.assertIn("claude-cli", str(cm.exception))
        self.assertIn("OpenKodo", str(cm.exception))
        self.assertIn("claude-cli", reviewer_slot.unsupported(cfg))
        with self.assertRaises(ValueError) as cm:
            reviewer_slot.apply_choice(dict(LEGACY), "opus-5.6", "custom:openkodo", None)
        self.assertIn("claude-cli", str(cm.exception))

    def test_say_switch_never_moves_opus_to_openkodo(self):
        import reviewer_slot
        shipped = reviewer_slot.load(Path(reviewer_slot.__file__).with_name("reviewer.json"))
        for text in ("use openkodo as reviewer", "use opencode-go as reviewer",
                     "use deepseek on opencode-go as reviewer"):
            action, model, provider = reviewer_slot.parse(text)
            rs = reviewer_slot.reviewers_of(reviewer_slot.apply_choice(shipped, model, provider))
            self.assertEqual(rs[1]["name"], "opus-5.6")
            self.assertEqual((rs[1]["provider"], rs[1]["model"], rs[1]["cli"]),
                             ("claude-cli", "opus-5.6", reviewer_slot.CLAUDE_EXE))
            self.assertFalse(any(r["provider"] != "claude-cli" and reviewer_slot.CLAUDE_RE.match(r["model"])
                                 for r in rs))

    def test_missing_claude_cli_fails_loudly_and_calls_no_model(self):
        import review_runner
        rs = [dict(D1), dict(R1, cli="C:/no/such/folder/claude.exe")]
        pf, sf, out = self._files(dict(NEW, reviewers=rs, enabled=True))
        calls = []

        def runner(argv, **kw):
            calls.append(list(argv))
            return SimpleNamespace(returncode=0, stdout=b"REVIEW: PASS", stderr=b"")

        body = review_runner.run(pf, sf, out, runner=runner, check_cli=True)
        self.assertEqual(body["status"], "error")
        self.assertIn("Claude CLI not found", body["why"])
        self.assertIn("never falls back to OpenKodo", body["why"])
        self.assertEqual(calls, [])  # not even the DeepSeek reviewer runs, and OpenKodo is never called

    def test_real_runner_default_checks_claude_cli_before_any_call(self):
        import review_runner
        pf, sf, out = self._files(dict(NEW, reviewers=[dict(R1, cli="C:/no/such/folder/claude.exe")],
                                       enabled=True))
        body = review_runner.run(pf, sf, out)  # default = real subprocess runner; guard fires first
        self.assertEqual(body["status"], "error")
        self.assertIn("Claude CLI not found", body["why"])

    def test_opus_on_openkodo_config_never_invokes_any_provider(self):
        import review_runner
        bad = dict(R1, provider="custom:openkodo", model="claude-opus-5-6", cli="hermes")
        pf, sf, out = self._files(dict(NEW, reviewers=[dict(bad)], enabled=True))
        calls = []

        def runner(argv, **kw):
            calls.append(list(argv))
            return SimpleNamespace(returncode=0, stdout=b"REVIEW: PASS", stderr=b"")

        body = review_runner.run(pf, sf, out, runner=runner)
        self.assertEqual(body["status"], "error")
        self.assertIn("claude-cli", body["why"])
        self.assertIn("OpenKodo", body["why"])
        self.assertEqual(calls, [])

    def test_command_refuses_opus_on_openkodo(self):
        import review_runner
        prompt = self.root / "p.md"
        prompt.write_text("Review this", encoding="utf-8")
        with self.assertRaises(ValueError) as cm:
            review_runner.command({"name": "opus-5.6", "provider": "custom:openkodo",
                                   "model": "opus-5.6", "cli": "hermes"}, prompt)
        self.assertIn("OpenKodo", str(cm.exception))
        argv, stdin = review_runner.command(dict(R1), prompt)
        self.assertEqual(argv[:4], [CLAUDE, "-p", "--model", "claude-opus-5-6"])

    def test_claude_cli_failure_is_loud_error_and_no_fallback(self):
        import review_runner
        pf, sf, out = self._files(dict(NEW, reviewers=[dict(R1)], enabled=True))
        calls = []

        def runner(argv, **kw):
            calls.append(list(argv))
            return SimpleNamespace(returncode=1, stdout=b"", stderr=b"process crashed before answering")

        body = review_runner.run(pf, sf, out, runner=runner, check_cli=False)
        self.assertEqual(body["status"], "error")
        self.assertIn("why", body, "runner error must carry top-level why for the gate blocker signal")
        self.assertIn("process crashed before answering", body["why"])
        self.assertIn("Claude CLI failed", body["why"])
        v = body["verdicts"]["opus-5.6"]
        self.assertEqual(v["verdict"], "error")
        self.assertIn("Claude CLI failed", v["text"])
        self.assertIn("never fall back to OpenKodo", v["text"])
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], CLAUDE)
        self.assertFalse(any("openkodo" in a.lower() for a in calls[0]))

    def test_prefixed_and_alias_claude_ids_stay_locked_to_claude_cli(self):
        import reviewer_slot
        for model in ("anthropic/claude-opus-5.6", "opus-latest", "openkodo/opus-5.6"):
            with self.assertRaises(ValueError, msg=model):
                reviewer_slot.reviewers_of({"reviewers": [
                    {"name": "opus-5.6", "provider": "custom:openkodo", "model": model, "cli": "hermes"}]})
            self.assertFalse(reviewer_slot.model_fits(model, "custom:openkodo"), model)
        rs = reviewer_slot.reviewers_of({"reviewers": [
            {"name": "opus-5.6", "provider": "claude-cli", "model": "anthropic/claude-opus-5.6",
             "cli": reviewer_slot.CLAUDE_EXE}]})
        self.assertEqual(rs[0]["provider"], "claude-cli")

    def test_claude_cli_usage_limit_queues_and_never_falls_back(self):
        import review_runner
        pf, sf, out = self._files(dict(NEW, reviewers=[dict(R1)], enabled=True))
        calls = []

        def runner(argv, **kw):
            calls.append(list(argv))
            return SimpleNamespace(returncode=1, stdout=b"",
                                   stderr=b"You've reached your 5-hour usage limit")

        body = review_runner.run(pf, sf, out, runner=runner, check_cli=False)
        self.assertEqual(body["status"], "limit")
        self.assertIn("reset_at", body)
        self.assertEqual(body["verdicts"]["opus-5.6"]["verdict"], "limit")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], CLAUDE)
        self.assertFalse(any("openkodo" in a.lower() for a in calls[0]))

    def test_prompt_head_carries_claude_cli_route_lock(self):
        import review_runner
        self.assertIn("Claude Code CLI subscription", review_runner.PROMPT_HEAD)
        self.assertIn("never falls back to OpenKodo", review_runner.PROMPT_HEAD)

    def test_gate_surfaces_runner_error_as_blocker_signal(self):
        import reviewer_gate
        self.cfgfile(dict(NEW, reviewers=[dict(R1)], enabled=True))
        plan = self.gate_plan("W-ERR")
        out_path = reviewer_gate.verdict_path(self.root, plan)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps({"status": "error",
                                        "why": "Claude CLI not found at 'C:/no/such/folder/claude.exe'"}),
                            encoding="utf-8")
        plan["reviewer"].update(status="running", settings=dict(NEW, reviewers=[dict(R1)], enabled=True),
                                started_at=0)
        res = reviewer_gate.gate(self.root, plan, lambda *a: None, lambda m: None, lambda *a: None)
        self.assertEqual(res, "running")
        self.assertTrue(any("Claude CLI not found" in s["text"] for s in plan.get("signals", [])))


class OpusFromWorkerWithoutCli(Base):
    """A worker with no claude.exe locally reaches the NUC 1 Claude CLI over SSH (ssh_host)."""

    SSH_R = {"name": "opus-5.6", "provider": "claude-cli", "model": "opus-5.6",
             "cli": r"C:\Users\skyla\.local\bin\claude.exe", "ssh_host": "nuc1"}
    REMOTE = (r'"C:\Users\skyla\.local\bin\claude.exe" -p --model claude-opus-5-6 '
              r'--tools "" --strict-mcp-config --no-session-persistence')

    def _files(self, settings):
        plan = self.gate_plan()
        pf, sf = self.root / "plan.json", self.root / "settings.json"
        pf.write_text(json.dumps({k: plan[k] for k in ("work_id", "goal", "results", "opened_prs")}),
                      encoding="utf-8")
        sf.write_text(json.dumps(settings), encoding="utf-8")
        return pf, sf, self.root / "out.json"

    def test_config_keeps_ssh_host_and_rejects_bad_use(self):
        import reviewer_slot
        cfg = reviewer_slot.load(self.cfgfile(dict(NEW, reviewers=[dict(self.SSH_R)])))
        rs = reviewer_slot.reviewers_of(cfg)
        self.assertEqual(rs[0]["ssh_host"], "nuc1")
        self.assertEqual(rs[0]["cli"], self.SSH_R["cli"])
        self.assertIsNone(reviewer_slot.unsupported(rs[0]))
        bad_priv = dict(self.SSH_R, provider="custom:openkodo", model="deepseek-v4.1-flash-1214", cli="hermes")
        with self.assertRaises(ValueError) as cm:
            reviewer_slot.load(self.cfgfile(dict(NEW, reviewers=[bad_priv])))
        self.assertIn("ssh_host", str(cm.exception))
        bad_host = dict(self.SSH_R, ssh_host="nuc1 two words")
        with self.assertRaises(ValueError) as cm:
            reviewer_slot.load(self.cfgfile(dict(NEW, reviewers=[bad_host])))
        self.assertIn("ssh_host", str(cm.exception))
        # switching the reviewer away from claude-cli never leaves a stale ssh_host behind
        moved = reviewer_slot.apply_choice(cfg, "deepseek-v4.1-flash-1214", "custom:openkodo", "hermes")
        self.assertNotIn("ssh_host", moved["reviewers"][0])

    def test_ssh_host_allow_list_refuses_other_hosts(self):
        import reviewer_slot
        for host in ("scar", "acer", "nuc2", "nuc3", "192.168.1.50", "example.com"):
            bad = dict(self.SSH_R, ssh_host=host)
            for cfg in (dict(NEW, reviewers=[bad]), dict(LEGACY, **bad)):
                with self.assertRaises(ValueError) as cm:
                    reviewer_slot.load(self.cfgfile(cfg))
                self.assertIn("ssh_host", str(cm.exception))
            self.assertIn("not allowed", reviewer_slot.ssh_host_error(bad))
        self.assertIsNone(reviewer_slot.ssh_host_error(dict(self.SSH_R, ssh_host="NUC1")))
        self.assertIsNone(reviewer_slot.ssh_host_error(dict(self.SSH_R, ssh_host="nuc-1")))

    def test_claude_alias_canonical_for_any_case(self):
        import review_runner, reviewer_slot
        self.assertEqual(reviewer_slot.claude_alias("Opus-5.6"), "claude-opus-5-6")
        self.assertEqual(reviewer_slot.claude_alias("OPUS-4.5"), "claude-opus-4-5")
        self.assertEqual(reviewer_slot.claude_alias("claude-opus-5-6"), "claude-opus-5-6")
        prompt = self.root / "p.md"
        prompt.write_text("Review this", encoding="utf-8")
        argv, _ = review_runner.command(dict(R1, model="Opus-5.6"), prompt)
        self.assertEqual(argv[1:4], ["-p", "--model", "claude-opus-5-6"])

    def test_claude_lock_case_insensitive_and_every_provider(self):
        import reviewer_slot
        for model in ("Opus-5.6", "OPUS", "CLAUDE-OPUS-5-6", "Sonnet", "claude-sonnet-4-5-20250929"):
            for prov in ("custom:openkodo", "opencode-go", "commandcode", "custom:vercel",
                         "hermes", "custom:newco", "openrouter"):
                self.assertFalse(reviewer_slot.model_fits(model, prov), (model, prov))
                self.assertIn("claude-cli", reviewer_slot.claude_route_error({"model": model, "provider": prov}))
                with self.assertRaises(ValueError):
                    reviewer_slot.reviewers_of({"model": model, "provider": prov, "cli": "hermes"})
        self.assertTrue(reviewer_slot.model_fits("claude-opus-5-6", "claude-cli"))
        self.assertTrue(reviewer_slot.model_fits("opus-5.6", "claude-cli"))

    def test_ssh_command_exact_and_prompt_on_stdin(self):
        import review_runner
        prompt = self.root / "p.md"
        prompt.write_text("Review this diff", encoding="utf-8")
        argv, stdin = review_runner.command(dict(self.SSH_R), prompt)
        self.assertEqual(argv, ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15",
                                "nuc1", self.REMOTE])
        self.assertEqual(stdin, "Review this diff")
        local_argv, local_stdin = review_runner.command(dict(R1), prompt)
        self.assertEqual(local_argv[0], CLAUDE)
        self.assertEqual(local_argv[1:4], ["-p", "--model", "claude-opus-5-6"])
        self.assertEqual(local_stdin, "Review this diff")

    def test_worker_without_local_claude_runs_opus_over_ssh(self):
        import review_runner
        pf, sf, out = self._files(dict(NEW, reviewers=[dict(self.SSH_R)], enabled=True))
        calls = []

        def runner(argv, **kw):
            calls.append((list(argv), kw.get("input")))
            return SimpleNamespace(returncode=0, stdout=b"looks good\nREVIEW: PASS", stderr=b"")

        body = review_runner.run(pf, sf, out, runner=runner, check_cli=True,
                                 exists=lambda p: False, which=lambda name: "C:/Windows/System32/OpenSSH/ssh.exe")
        self.assertEqual(body["status"], "ok")
        self.assertIs(body["approved"], True)
        self.assertEqual(body["verdicts"]["opus-5.6"]["verdict"], "pass")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15",
                                       "nuc1", self.REMOTE])
        self.assertIsNotNone(calls[0][1])
        self.assertIn(b"You are the Reviewer.", calls[0][1])
        self.assertFalse(any("openkodo" in a.lower() for a in calls[0][0]))

    def test_worker_without_ssh_fails_loudly_and_calls_no_model(self):
        import review_runner
        pf, sf, out = self._files(dict(NEW, reviewers=[dict(self.SSH_R)], enabled=True))
        calls = []

        def runner(argv, **kw):
            calls.append(list(argv))
            return SimpleNamespace(returncode=0, stdout=b"REVIEW: PASS", stderr=b"")

        body = review_runner.run(pf, sf, out, runner=runner, check_cli=True,
                                 exists=lambda p: False, which=lambda name: None)
        self.assertEqual(body["status"], "error")
        self.assertIn("SSH client not found", body["why"])
        self.assertIn("nuc1", body["why"])
        self.assertIn("never falls back to OpenKodo", body["why"])
        self.assertEqual(calls, [])

    def test_claude_cli_error_checks_local_file_only_without_ssh_host(self):
        import review_runner
        self.assertIsNone(review_runner.claude_cli_error(
            dict(self.SSH_R), exists=lambda p: False, which=lambda name: "ssh"))
        why = review_runner.claude_cli_error(dict(R1), exists=lambda p: False, which=lambda name: "ssh")
        self.assertIn("Claude CLI not found", why)
        self.assertIn("never falls back to OpenKodo", why)



class SuffixedAndDotClaudeIds(unittest.TestCase):
    def test_route_lock_blocks_suffixed_and_dot_prefixed_ids_on_openkodo(self):
        for model in ("anthropic/claude-opus-5.6:thinking", "anthropic.claude-opus-5-6",
                      "claude-opus-5.6:thinking"):
            self.assertTrue(reviewer_slot.is_claude_model(model), model)
            self.assertFalse(reviewer_slot.model_fits(model, "custom:openkodo"), model)
            why = reviewer_slot.claude_route_error({"model": model, "provider": "custom:openkodo"})
            self.assertTrue(why, model)
            self.assertTrue(reviewer_slot.unsupported({"provider": "custom:openkodo", "model": model}))

    def test_prefixed_claude_id_runs_on_claude_cli_with_canonical_model(self):
        import tempfile
        from pathlib import Path
        for model in ("anthropic/claude-opus-5.6:thinking", "anthropic.claude-opus-5-6"):
            self.assertTrue(reviewer_slot.model_fits(model, "claude-cli"), model)
            cfg = {"provider": "claude-cli", "model": model, "cli": reviewer_slot.CLAUDE_EXE}
            self.assertIsNone(reviewer_slot.unsupported(cfg), model)
            with tempfile.TemporaryDirectory() as d:
                pf = Path(d) / "prompt.md"
                pf.write_text("hi", encoding="utf-8")
                argv, stdin = rr.command(cfg, pf)
            self.assertEqual(argv[argv.index("--model") + 1], "claude-opus-5-6", model)

    def test_provider_prefixed_decimal_version_keeps_full_version(self):
        import tempfile
        from pathlib import Path
        cases = (
            ("us.anthropic.claude-opus-5.6", "claude-opus-5-6"),
            ("claude-opus-5.6", "claude-opus-5-6"),
            ("anthropic.claude-sonnet-5.6", "claude-sonnet-5-6"),
            ("us.anthropic.claude-opus-5.6:thinking", "claude-opus-5-6"),
            ("anthropic/claude-opus-5.6", "claude-opus-5-6"),
        )
        for model, want in cases:
            self.assertEqual(reviewer_slot.claude_cli_id(model), want, model)
            self.assertTrue(reviewer_slot.model_fits(model, "claude-cli"), model)
            cfg = {"provider": "claude-cli", "model": model, "cli": reviewer_slot.CLAUDE_EXE}
            with tempfile.TemporaryDirectory() as d:
                pf = Path(d) / "prompt.md"
                pf.write_text("hi", encoding="utf-8")
                argv, stdin = rr.command(cfg, pf)
            self.assertEqual(argv[argv.index("--model") + 1], want, model)

    def test_suffixed_ids_keep_suffix_without_trailing_dash(self):
        cases = (
            ("us.anthropic.claude-sonnet-4-5-20250929-v1:0", "claude-sonnet-4-5-20250929-v1"),
            ("claude-opus-4-6-v1", "claude-opus-4-6-v1"),
            ("claude-opus-5.6-fast", "claude-opus-5-6-fast"),
            ("us.anthropic.claude-opus-5.6-fast", "claude-opus-5-6-fast"),
        )
        for model, want in cases:
            got = reviewer_slot.claude_cli_id(model)
            self.assertEqual(got, want, model)
            self.assertFalse(got.endswith("-"), model)
            self.assertTrue(reviewer_slot.model_fits(model, "claude-cli"), model)

if __name__ == "__main__":
    unittest.main(verbosity=2)
