#!/usr/bin/env python3
"""Repo-side tests for handover mode (OMH 7.0.0 steal, PR #3).

Runs against the files in this repo (no live machine, no network, no secrets).
Usage: python tests/test_handover_mode.py
"""
import ast
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ORCH_DIR = ROOT / "orchestrator"
HANDOFF = ORCH_DIR / "handoff.py"
ORCH = ORCH_DIR / "orchestrator.py"
HM = ORCH_DIR / "handover_mode.py"
PLAYBOOK = ROOT / "playbooks" / "PROACTIVE-PLAYBOOK.md"
DESIGN = ROOT / "design" / "handover-mode.md"
MANIFEST = ROOT / "MANIFEST.txt"
SCRATCH = Path(tempfile.mkdtemp(prefix="handovermode_"))
RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), detail))
    print(("PASS " if ok else "FAIL ") + name + (" :: " + str(detail) if detail else ""))


def load_hm():
    spec = importlib.util.spec_from_file_location("handover_mode", str(HM))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def load_orch():
    # orchestrator imports the reviewer slot modules beside it (not in this repo); stub them.
    for name in ("review_gate", "review_runner"):
        if name not in sys.modules:
            sys.modules[name] = types.ModuleType(name)
    if str(ORCH_DIR) not in sys.path:
        sys.path.insert(0, str(ORCH_DIR))
    spec = importlib.util.spec_from_file_location("orchestrator_repo_test", str(ORCH))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


GOOD_RESULT = """Goal: handover mode works in the repo
Constraints: staged only, no live change
Done when: `python check.py` fails today and passes after
Evidence: test output shown
Known facts: brief carries the contract marker
Check run: python check.py
Check result: FAIL before, PASS after

Verdict: PASS
"""


try:
    hm = load_hm()
    orch = load_orch()
    # A brief that carries the contract block AND names its own check command (the gate fails
    # closed when a brief has the block but no command).
    BRIEF = hm.DONE_WHEN_BLOCK + "\nDone when: `python check.py` fails today and passes after\n"

    # T0 files present and no placeholder
    check("T0a_files_present", all(p.exists() for p in (HM, HANDOFF, ORCH, PLAYBOOK, DESIGN, MANIFEST)),
          str([p.name for p in (HM, HANDOFF, ORCH, PLAYBOOK, DESIGN, MANIFEST) if not p.exists()]))
    check("T0b_no_todo_placeholder", not (ROOT / ".todo").exists())

    # T1 syntax
    ok = True
    for p in (HM, HANDOFF, ORCH):
        try:
            ast.parse(p.read_text(encoding="utf-8"))
        except SyntaxError as e:
            ok = False
            print("syntax error:", p.name, e)
    check("T1a_ast_parse_ok", ok)

    # T2 brief text and manager prompt carry the contract
    prompt = orch.PROMPT.format(max=orch.MAX_SUBAGENTS, kinds=",".join(orch.KINDS),
                                instruction="{}", recent="(none)", error="")
    check("T2a_prompt_has_contract_rule",
          "CONTRACT: every done_means names one plain command" in prompt
          and "never echo, printf, cat, shell chains or inline scripts" in prompt)
    brief = orch.brief_text({"work_id": "W-test", "goal": "do x", "done_means": "y", "priority": "normal",
                             "context": "", "boss_words": ""},
                            {"stem": "test_piece", "piece": "do x", "kind": "coding", "done_means": "y"}, [])
    need = [hm.CONTRACT_MARKER, "Goal: what has to be true for the person", "Constraints: what must stay",
            "Done when: one plain command in code marks", "Evidence: how each point is shown",
            "Known facts: the request's own words", "Check run: <the command>",
            "Check result: FAIL before, PASS after", "Before you change anything"]
    missing = [x for x in need if x not in brief]
    check("T2b_brief_text_has_contract_block", not missing, "missing: " + "; ".join(missing))
    check("T2c_brief_verdict_requires_check_result",
          "AND \"Check result: FAIL before, PASS after\" (or \"PASS before, kept PASS after\") stands in the same file"
          in brief)

    review_brief = orch.brief_text({"work_id": "W-test", "goal": "do x", "done_means": "y", "priority": "normal",
                                    "context": "", "boss_words": ""},
                                   {"stem": "test_piece", "piece": "do x", "kind": "review", "done_means": "y"}, [])
    coding_brief = orch.brief_text({"work_id": "W-test", "goal": "do x", "done_means": "y", "priority": "normal",
                                    "context": "", "boss_words": ""},
                                   {"stem": "test_piece", "piece": "do x", "kind": "coding", "done_means": "y",
                                    "check_command": "python check.py", "keep_true": True,
                                    "checkout": "C:/proj"}, [])
    check("T2d_contract_block_only_for_check_kinds",
          hm.CONTRACT_MARKER not in review_brief and "VERDICT LINE:" in review_brief
          and hm.CONTRACT_MARKER in coding_brief and "Check command: `python check.py`" in coding_brief
          and "Keep: yes" in coding_brief and "Checkout: C:/proj" in coding_brief)

    # T3 command check accepts real checks and refuses print-only, chains and inline scripts
    good = ["pytest tests/test_handover_mode.py", "python tests/test_handover_mode.py", "python check.py",
            "cargo test", "python -m unittest tests.test_x", "git diff --exit-code HEAD"]
    bad = ["echo ok", "printf ok", "cat result.md", "true", "echo ok && pytest x", "pytest x | tee y",
           "pytest x > out.txt", "python -c \"print(1)\"", "node -e \"process.exit(0)\"", "bash -c pytest",
           "git log", "git", "test -z \"\"", "", "rm -rf tmp", "del result.md", "git push origin HEAD",
           "git reset --hard", "git checkout main", "curl https://example.com",
           "git -C . push --force", "git --git-dir=.git push", "git -C . reset --hard HEAD",
           "git -c core.pager=cat status", "powershell -enc abc", "pwsh -e abc", "env rm -rf /tmp/x"]
    gbad = [(c, hm.check_command(c)) for c in good if not hm.check_command(c)[0]]
    bbad = [(c, hm.check_command(c)) for c in bad if hm.check_command(c)[0]]
    check("T3a_command_accepts_real_checks", not gbad, str(gbad))
    more_good = ["cargo fmt --check", "python -X utf8 check.py", "python -W ignore check.py", "npm test"]
    mg = [(c, hm.check_command(c)) for c in more_good if not hm.check_command(c)[0]]
    more_bad2 = ["python -X a.py -c \"print(1)\"", "python -W ignore -c \"print(1)\"", "node --eval=1 x.js",
                 "node -e=1 x.js", "git diff --exit-code --output=out.txt", "cargo fmt", "cargo fmt --"]
    mb2 = [(c, hm.check_command(c)) for c in more_bad2 if hm.check_command(c)[0]]
    check("T3e_guard_closes_value_flags_eval_equals_output_and_cargo_fmt", not mg and not mb2, str(mg + mb2))
    check("T2e_manager_prompt_documents_check_fields",
          all(x in orch.PROMPT for x in ("check_command", "checkout", "keep_true")))
    good_plan = {"subagents": [{"piece": "do x", "done_means": "`python check.py` passes", "kind": "coding",
                                "phase": 1, "check_command": "python check.py", "checkout": "C:/proj"}]}
    vp = orch.validate(good_plan)
    check("T2f_validate_accepts_coding_piece_with_command_and_checkout",
          vp["subagents"][0]["check_command"] == "python check.py" and vp["subagents"][0]["checkout"] == "C:/proj", vp)
    for label, bad_plan in (("no_command", {"subagents": [{"piece": "do x", "done_means": "proof", "kind": "coding",
                                                            "phase": 1, "checkout": "C:/proj"}]}),
                            ("no_checkout", {"subagents": [{"piece": "do x", "done_means": "`python check.py` passes",
                                                             "kind": "coding", "phase": 1,
                                                             "check_command": "python check.py"}]})):
        try:
            orch.validate(bad_plan)
            check("T2g_validate_refuses_coding_piece_" + label, False, "accepted")
        except ValueError as exc:
            check("T2g_validate_refuses_coding_piece_" + label, "needs" in str(exc), str(exc))
    check("T3b_command_refuses_print_only_chains_inline", not bbad, str(bbad))
    more_bad = ["test -f", "[ -f ]", "python -m pip install requests", "py -m pip --version",
                "python -m venv .v"]
    mbad = [(c, hm.check_command(c)) for c in more_bad if hm.check_command(c)[0]]
    check("T3c_command_refuses_empty_test_operand_and_python_m_bypass", not mbad, str(mbad))
    bypass = ["powershell Remove-Item -Recurse x", "powershell -encod abc", "env -u FOO rm -rf x",
              "bash -lc \"rm x\"", "python -Bc \"print(1)\"", "python3.12 -c \"print(1)\"",
              "npm.cmd install x", "timeout 5 rm x", "git pull", "git add x", "git worktree remove x",
              "python -m http.server 80", "test -e", "sh -c pytest", "cmd /c del x", "node --eval 1"]
    bbad2 = [(c, hm.check_command(c)) for c in bypass if hm.check_command(c)[0]]
    check("T3e_allowlist_refuses_wrappers_aliases_and_writes", not bbad2, str(bbad2))
    check("T3d_git_branch_is_denied_not_print_only",
          "branch" not in hm.GIT_PRINT and hm.check_command("git branch")[0] is False)

    # T4 enforce_contract positive and negative
    check("T4a_good_contract_passes", hm.enforce_contract(GOOD_RESULT, "x\n" + BRIEF + "\ny") == (True, "ok"))
    check("T4b_brief_without_marker_is_old_behavior",
          hm.enforce_contract("Verdict: PASS\n", "plain old brief") == (True, "no contract in brief"))
    r = hm.enforce_contract(GOOD_RESULT.replace("Goal: handover mode works in the repo\n", ""), BRIEF)
    check("T4c_missing_goal_refused", r[0] is False and "Goal:" in r[1], r)
    r = hm.enforce_contract(GOOD_RESULT.replace("Check run: python check.py\n", ""), BRIEF)
    check("T4d_missing_check_run_refused", r[0] is False and "Check run:" in r[1], r)
    r = hm.enforce_contract(GOOD_RESULT.replace("FAIL before, PASS after", "FAIL before, FAIL after"), BRIEF)
    check("T4e_bad_check_result_refused", r[0] is False and "Check result" in r[1], r)
    r = hm.enforce_contract(GOOD_RESULT.replace("`python check.py`", "`echo done`"), BRIEF)
    check("T4f_print_only_done_when_refused", r[0] is False and "only prints" in r[1], r)
    r = hm.enforce_contract(GOOD_RESULT.replace("`python check.py`", "no command here"), BRIEF)
    check("T4g_done_when_without_code_marks_refused", r[0] is False and "code marks" in r[1], r)
    kept = GOOD_RESULT.replace("FAIL before, PASS after", "PASS before, kept PASS after")
    check("T4h_kept_pass_after_allowed_with_keep_yes",
          hm.enforce_contract(kept, BRIEF + "\nKeep: yes\n") == (True, "ok"))
    r = hm.enforce_contract(kept, BRIEF)
    check("T4p_kept_pass_refused_without_keep_yes",
          r[0] is False and "keep-true" in r[1], r)
    r = hm.enforce_contract("Verdict: PASS\n", "YOUR PIECE: x\nDONE WHEN CONTRACT: put these 5 labelled lines\n")
    check("T4q_contract_marker_detected_regardless_of_wording",
          r[0] is False and "Goal:" in r[1], r)
    r = hm.enforce_contract(GOOD_RESULT.replace("Check run: python check.py", "Check run: python other.py"),
                            BRIEF)
    check("T4i_check_run_must_be_the_done_when_command", r[0] is False and "Check run" in r[1], r)
    r = hm.enforce_contract(GOOD_RESULT, hm.DONE_WHEN_BLOCK + "\nDone when: `python tests/real_check.py` fails today")
    check("T4j_brief_command_must_match_when_brief_names_one",
          r[0] is False and "brief's contract" in r[1], r)
    r = hm.enforce_contract(GOOD_RESULT, BRIEF + "\nDone when: see the template `pytest tests/test_name.py::test_it`")
    check("T4k_brief_template_example_is_not_a_command", r == (True, "ok"), r)
    r = hm.enforce_contract(GOOD_RESULT, BRIEF, runner=lambda cmd: (0, ""))
    check("T4l_runner_pass_ok", r == (True, "ok"), r)
    r = hm.enforce_contract(GOOD_RESULT, BRIEF, runner=lambda cmd: (1, ""))
    check("T4m_runner_fail_refused", r[0] is False and "did not pass when run again" in r[1], r)
    r = hm.enforce_contract(GOOD_RESULT.replace("`python check.py`", "`rm -rf tmp`")
                            .replace("Check run: python check.py", "Check run: rm -rf tmp"), BRIEF)
    check("T4n_destructive_command_refused", r[0] is False and "change or delete" in r[1], r)
    r = hm.enforce_contract(GOOD_RESULT.replace("`python check.py`", "`git push origin HEAD`")
                            .replace("Check run: python check.py", "Check run: git push origin HEAD"), BRIEF)
    check("T4o_git_push_refused", r[0] is False and "writes with git" in r[1], r)

    r = hm.enforce_contract(GOOD_RESULT, hm.DONE_WHEN_BLOCK)
    check("T4r_contract_brief_without_command_fails_closed",
          r[0] is False and "names no Done when command" in r[1], r)
    r = hm.enforce_contract(GOOD_RESULT, hm.DONE_WHEN_BLOCK + "\nCheck command: `python check.py`\n")
    check("T4s_check_command_line_counts_as_the_brief_command", r == (True, "ok"), r)

    # T5 check_result_content end to end on temp job folders
    def job(name, brief, result, check_exit=0):
        d = SCRATCH / name
        d.mkdir(parents=True, exist_ok=True)
        (d / "brief.md").write_text(brief.replace("{dir}", str(d)), encoding="utf-8")
        (d / "result.md").write_text(result, encoding="utf-8")
        if check_exit is not None:
            (d / "check.py").write_text(f"import sys\nsys.exit({int(check_exit)})\n", encoding="utf-8")
        return d

    contract_brief = "YOUR PIECE: do x\n" + BRIEF + "\nCheckout: {dir}\nVERDICT LINE: Verdict: PASS\n"
    checkout_brief = contract_brief
    old_brief = "YOUR PIECE: do x\nVERDICT LINE: Verdict: PASS\n"
    check("T5a_gate_accepts_full_contract", orch.check_result_content(job("j1", contract_brief, GOOD_RESULT)) == (True, "ok"),
          orch.check_result_content(job("j1", contract_brief, GOOD_RESULT)))
    d2 = job("j2", contract_brief, GOOD_RESULT.replace("Check run: python check.py\n", ""))
    r = orch.check_result_content(d2)
    check("T5b_gate_refuses_missing_check_run", r == (False, "result.md is missing the contract line 'Check run:'"), r)
    d3 = job("j3", contract_brief, "Verdict: PASS\nGoal: x\n")
    r = orch.check_result_content(d3)
    check("T5c_gate_refuses_bare_pass_in_contract_brief", r[0] is False and "contract line" in r[1], r)
    d4 = job("j4", old_brief, "Goal: x\nVerdict: PASS\n")
    check("T5d_old_brief_without_marker_still_passes", orch.check_result_content(d4) == (True, "ok"),
          orch.check_result_content(d4))
    contract_words = GOOD_RESULT.replace("Evidence: test output shown",
                                         "Evidence: Done when: the test fails today and Check result is verified")
    check("T5e_contract_lines_do_not_trip_failure_scan",
          orch.check_result_content(job("j5", contract_brief, contract_words)) == (True, "ok"))
    d6 = job("j6", old_brief, "Goal: x\nStatus: tests failed\nVerdict: PASS\n")
    r = orch.check_result_content(d6)
    check("T5f_real_failure_still_refused", r[0] is False and "failed check" in r[1], r)

    chain_brief_bad = GOOD_RESULT.replace("`python check.py`", "`python check.py && echo ok`")
    r = orch.check_result_content(job("j7", contract_brief, chain_brief_bad))
    check("T5g_gate_refuses_chain_in_done_when", r[0] is False and "one plain command" in r[1], r)
    r = orch.check_result_content(job("j8", checkout_brief, GOOD_RESULT, check_exit=1))
    check("T5h_gate_re_runs_the_check_and_refuses_a_failing_one",
          r[0] is False and "did not pass when run again" in r[1], r)
    r = orch.check_result_content(job("j9", checkout_brief, GOOD_RESULT, check_exit=None))
    check("T5i_gate_refuses_a_check_that_cannot_run",
          r[0] is False and ("could not run" in r[1] or "did not pass when run again" in r[1]), r)
    # No Checkout line: the gate fails closed, it never runs a worker-chosen command on the orchestrator host.
    r = orch.check_result_content(job("j9b", contract_brief.replace("Checkout: {dir}\n", ""), GOOD_RESULT, check_exit=1))
    check("T5n_no_checkout_line_fails_closed", r[0] is False and "Checkout" in r[1], r)
    # A Checkout line naming a folder that does not exist also fails closed.
    r = orch.check_result_content(job("j9d", contract_brief.replace("{dir}", str(SCRATCH / "no_such_dir")), GOOD_RESULT, check_exit=0))
    check("T5p_missing_checkout_folder_fails_closed", r[0] is False and "Checkout" in r[1], r)
    # No cache file is written in the job folder, so a forged cache cannot skip the re-run.
    d9c = job("j9c", checkout_brief, GOOD_RESULT, check_exit=0)
    r1 = orch.check_result_content(d9c)
    r2 = orch.check_result_content(d9c)
    check("T5o_no_cache_file_and_rerun_each_time", r1 == (True, "ok") and r2 == (True, "ok")
          and not (d9c / ".contract_cache.json").exists(), (r1, r2))
    # The contract comes from the saved plan, not from a brief.md file in the job folder.
    d9e = job("j9e", "YOUR PIECE: do x\nVERDICT LINE: Verdict: PASS\n", GOOD_RESULT, check_exit=0)
    plan_b = {"stem": "j9e", "piece": "do x", "kind": "coding", "done_means": "`python check.py` passes",
              "check_command": "python check.py", "keep_true": False, "checkout": str(d9e)}
    r = orch.check_result_content(d9e, brief_text=orch.plan_brief_text(plan_b))
    check("T5q_contract_rebuilt_from_plan_not_from_brief_file", r == (True, "ok"), r)

    # T5 review result content: zero-fail counts and marker mentions are not contract failures
    zero = GOOD_RESULT.replace("Verdict: PASS\n", "- `python tests/test_handover_mode.py` -> exit 0, \"TOTAL 38 PASSED 38 FAILED 0\"\n\nVerdict: PASS\n")
    check("T5j_zero_failed_count_is_not_a_failure",
          orch.check_result_content(job("j10", contract_brief, zero)) == (True, "ok"),
          orch.check_result_content(job("j10", contract_brief, zero)))
    prose_brief = "YOUR PIECE: PR #3 mentions `DONE WHEN CONTRACT:` in its design note.\nVERDICT LINE: Verdict: PASS\n"
    check("T5k_marker_mention_in_prose_is_not_a_contract",
          orch.check_result_content(job("j11", prose_brief, "Verdict: PASS\n")) == (True, "ok"))
    quoted = ("YOUR PIECE: review the earlier work\n--- BEGIN earlier result x (ran on nuc2) ---\n"
              + hm.DONE_WHEN_BLOCK + "\n--- END earlier result ---\nVERDICT LINE: Verdict: PASS\n")
    check("T5l_quoted_earlier_contract_block_is_not_the_brief_contract",
          orch.check_result_content(job("j12", quoted, "Verdict: PASS\n")) == (True, "ok"))
    check("T5m_real_failed_count_still_refused",
          orch.check_result_content(job("j13", contract_brief,
                                        GOOD_RESULT.replace("Verdict: PASS\n", "TOTAL 35 PASSED 32 FAILED 3\n\nVerdict: PASS\n")))[0] is False)

    # T6 review line
    check("T6a_independent_line", hm.review_line("DeepSeek writer", "Opus reviewer", True)
          == "Written by DeepSeek writer, reviewed by Opus reviewer \u00b7 independent")
    check("T6b_same_maker_not_independent",
          hm.review_line("DeepSeek writer", "DeepSeek reviewer", True, "deepseek", "DeepSeek")
          == "Written by DeepSeek writer, reviewed by DeepSeek reviewer \u00b7 not independent")
    check("T6c_flagged_unclean_not_independent",
          hm.review_line("A", "B", False) == "Written by A, reviewed by B \u00b7 not independent")

    # T6d CLI for manual checks
    cli_job = job("cli_job", contract_brief, GOOD_RESULT)
    c1 = subprocess.run([sys.executable, str(HM), "contract", str(cli_job)], capture_output=True, text=True)
    c2 = subprocess.run([sys.executable, str(HM), "contract", str(job("cli_bad", contract_brief, "Verdict: PASS\n"))],
                        capture_output=True, text=True)
    c3 = subprocess.run([sys.executable, str(HM), "command", "echo ok"], capture_output=True, text=True)
    c4 = subprocess.run([sys.executable, str(HM), "command", "python tests/test_handover_mode.py"], capture_output=True, text=True)
    c5 = subprocess.run([sys.executable, str(HM), "review", "--writer", "W", "--reviewer", "R",
                         "--writer-maker", "deepseek", "--reviewer-maker", "deepseek"], capture_output=True, text=True)
    check("T6d_cli_contract_and_command", c1.returncode == 0 and '"ok": true' in c1.stdout
          and c2.returncode == 1 and '"ok": false' in c2.stdout
          and c3.returncode == 1 and c4.returncode == 0, f"{c1.stdout} {c2.stdout} {c3.stdout} {c4.stdout}")
    check("T6e_cli_review_line", c5.returncode == 0
          and c5.stdout.strip() == "Written by W, reviewed by R \u00b7 not independent", c5.stdout + c5.stderr)

    # T7 handoff acknowledgement line is the one fixed line
    root = SCRATCH / "handoff_root"
    for sub in ("inbox", "plans", "processed"):
        (root / "orchestrator" / sub).mkdir(parents=True, exist_ok=True)
    proc = subprocess.run([sys.executable, str(HANDOFF), "--root", str(root), "--no-kick",
                           "--goal", "ack line check"], capture_output=True, text=True)
    try:
        out = json.loads(proc.stdout)
    except Exception:
        out = {"raw": proc.stdout + proc.stderr}
    check("T7a_handoff_ack_is_one_fixed_line",
          proc.returncode == 0 and out.get("say_to_boss") == "Slaves will be on it." == hm.ONE_ACK, str(out))
    rc, o2 = proc.returncode, out
    dup = subprocess.run([sys.executable, str(HANDOFF), "--root", str(root), "--no-kick",
                          "--goal", "ack line check"], capture_output=True, text=True)
    try:
        o3 = json.loads(dup.stdout)
    except Exception:
        o3 = {"raw": dup.stdout + dup.stderr}
    check("T7b_duplicate_ack_unchanged", dup.returncode == 0 and o3.get("duplicate") is True
          and o3.get("say_to_boss") == "That is already being worked on.", str(o3))
    check("T7c_handoff_source_has_no_old_ack", '"say_to_boss": "On it."' not in HANDOFF.read_text(encoding="utf-8"))

    # T8 playbook bullets and repo docs
    pb = PLAYBOOK.read_text(encoding="utf-8")
    check("T8a_playbook_done_when_bullet",
          pb.count("Every Done means names one executable Done-when command") == 1)
    check("T8b_playbook_review_line_bullet",
          pb.count("Written by <writer>, reviewed by <reviewer> \u00b7 independent") == 1)
    check("T8c_readme_lists_handover_mode",
          "orchestrator/handover_mode.py" in (ROOT / "README.md").read_text(encoding="utf-8"))
    check("T8d_design_doc_staged_only",
          all(x in DESIGN.read_text(encoding="utf-8") for x in
              ("DONE WHEN CONTRACT", "Slaves will be on it.", "Never touch `SOUL.md`", "staged")))

    # T9 manifest hashes match the committed files
    bad = []
    for ln in MANIFEST.read_text(encoding="utf-8").splitlines():
        if not ln or ln.startswith("#") or ln.startswith("Total"):
            continue
        parts = ln.split("|", 1)[0].split()
        if len(parts) < 3:
            continue
        sha, size, rel = parts[0], int(parts[1]), parts[2]
        fp = ROOT / rel
        if not fp.exists():
            bad.append(rel + " missing")
            continue
        data = fp.read_bytes()
        if len(data) != size or hashlib.sha256(data).hexdigest() != sha:
            bad.append(rel)
    check("T9a_manifest_hashes_match", not bad, str(bad[:5]))
    check("T9b_manifest_lists_new_files",
          all(f"orchestrator/{n}" in MANIFEST.read_text(encoding="utf-8")
              for n in ("handover_mode.py",)) and "tests/test_handover_mode.py" in MANIFEST.read_text(encoding="utf-8")
          and "design/handover-mode.md" in MANIFEST.read_text(encoding="utf-8"))
    mb = MANIFEST.read_text(encoding="utf-8").splitlines()
    total = [ln for ln in mb if ln.startswith("Total files:")]
    entries = [ln for ln in mb if ln and not ln.startswith("#") and not ln.startswith("Total")]
    check("T9c_manifest_total_matches_lines",
          bool(total) and int(total[-1].split(":")[1].strip()) == len(entries),
          f"{total[-1] if total else 'none'} vs {len(entries)}")
except Exception as e:
    import traceback
    traceback.print_exc()
    check("UNCAUGHT", False, repr(e))
finally:
    shutil.rmtree(SCRATCH, ignore_errors=True)

passed = sum(1 for _, ok, _ in RESULTS if ok)
print(f"TOTAL {len(RESULTS)} PASSED {passed} FAILED {len(RESULTS) - passed}")
sys.exit(0 if passed == len(RESULTS) else 1)