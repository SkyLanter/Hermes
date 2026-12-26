#!/usr/bin/env python3
"""Handover mode (OMH 7.0.0 steal) for the Hermes orchestrator handoff.

The main chat stays free: the head replies with one fixed acknowledgement line and hands
the goal to the orchestrator. The orchestrator writes a done-when contract into the
worker brief, and the result gate accepts a PASS only when the contract lines are in
result.md and the check really moved from fail before work to pass after.

Standard library only. Imported by orchestrator.py beside this file, and by the repo
tests. Nothing here touches a live machine, a network or a config file.
"""
import re
import shlex

# One fixed acknowledgement line owned by the hand-over (report w1-nuc2-omh-13, F3 / Patch 5).
ONE_ACK = "Slaves will be on it."

# Marker that tells workers and the result gate that a brief carries the contract.
CONTRACT_MARKER = "DONE WHEN CONTRACT:"

CONTRACT_LABELS = ("Goal", "Constraints", "Done when", "Evidence", "Known facts")
GATE_LABELS = CONTRACT_LABELS + ("Check run",)

# Any labelled contract line in result.md. The result gate skips these in the generic
# failure scan, because "Done when: the test fails today" is a contract, not a failure.
CONTRACT_LINE_RE = re.compile(
    r"(?i)^\s*(?:[-*]\s*)?(?:\*\*)?(goal|constraints|done when|evidence|known facts|check run|check result)(?:\*\*)?\s*:"
)

LABEL_LINE_RE = re.compile(
    r"(?im)^\s*(?:[-*]\s*)?(?:\*\*)?(goal|constraints|done when|evidence|known facts|check run|check result)(?:\*\*)?\s*:\s*(.*?)\s*$"
)

CHECK_RESULT_OK_RE = re.compile(
    r"(?i)^(?:FAIL before, PASS after|PASS before, kept PASS after)\b"
)

# Commands that only print something and cannot fail for the right reason.
PRINT_ONLY = {"echo", "printf", "cat", "true", "false", ":", "yes", "pwd", "ls", "dir"}
# Shell chains, redirection, pipes and command substitution.
SHELL_META = ("&&", "||", ";", "|", ">", "<", "`", "$(", "\n", "\r")
# Interpreters that take inline code flags.
INLINE_CODE_FLAGS = {
    "python": ("-c",), "python3": ("-c",), "python.exe": ("-c",), "py": ("-c",),
    "node": ("-e", "-p", "--eval", "--print"),
    "bash": ("-c",), "sh": ("-c",), "zsh": ("-c",), "dash": ("-c",),
    "powershell": ("-command", "-c", "-encodedcommand"), "pwsh": ("-command", "-c", "-encodedcommand"),
    "cmd": ("/c", "/k"), "cmd.exe": ("/c", "/k"),
}
# git subcommands that only print, unless asked for an exit status.
GIT_PRINT = {"log", "show", "diff", "status", "rev-parse", "branch", "ls-files", "grep", "describe", "remote", "config"}
# File test operators for test / [.
FILE_TEST_FLAGS = {"-e", "-f", "-d", "-s", "-r", "-w", "-x", "-L", "-h", "-p", "-S", "-b", "-c", "-u", "-g", "-k"}

DONE_WHEN_BLOCK = """DONE WHEN CONTRACT: put these five labelled lines near the top of result.md:
Goal: what has to be true for the person
Constraints: what must stay as it is, and what you decided
Done when: one plain command in code marks that fails in the project as it is today and passes once the work is right (a test by its name, such as `pytest tests/test_name.py::test_it`, or a committed script; never echo, printf, cat, shell chains or inline scripts)
Evidence: how each point is shown
Known facts: the request's own words, plus what you found and in which file
Before you change anything, run the Done when command as the project stands. If it already passes, change nothing: write "Verdict: FAIL: Done when already passes before work, no failing check" unless the goal is to keep something true, then say so and what is already true.
After the work, run the same command again and write these two lines: "Check run: <the command>" and "Check result: FAIL before, PASS after". Write "Check result: PASS before, kept PASS after" only for a goal that has to stay true."""

VERDICT_LINE = ('VERDICT LINE: include a standalone line "Verdict: PASS" in result.md ONLY if every requirement in DONE MEANS '
                'passed AND "Check result: FAIL before, PASS after" (or "PASS before, kept PASS after") stands in the same file. '
                'If any check or requirement failed, write "Verdict: FAIL: <short reason>" instead.')

CONTRACT_PROMPT_RULE = (
    "CONTRACT: every done_means names one plain command that proves the work, fails on the project as it is today "
    "and passes once the work is right (a test by its name or a committed script; never echo, printf, cat, shell "
    "chains or inline scripts). Keep a piece to the goal, constraints and completion criteria; leave steps and "
    "design to the worker. A recurring goal or a number to move also names the command that prints the number alone."
)


def label_value(text: str, label: str) -> str:
    """Return the value on the first contract line for label, or '' when missing or empty."""
    want = label.strip().lower()
    for m in LABEL_LINE_RE.finditer(text or ""):
        if m.group(1).lower() == want:
            return m.group(2).strip()
    return ""


def extract_command(done_when_value: str):
    """Return the first command written in code marks (backticks), or None."""
    m = re.search(r"`([^`]+)`", done_when_value or "")
    return m.group(1).strip() if m else None


def check_command(cmd):
    """Judge a Done-when command the way OMH refuses checks that cannot fail.

    Returns (ok, reason). Refuses empty commands, print-only programs, shell chains,
    redirects, inline scripts, bare git print commands and test with no file operand.
    """
    if not cmd or not str(cmd).strip():
        return False, "Done when has no command in code marks"
    cmd = str(cmd).strip()
    for meta in SHELL_META:
        if meta in cmd:
            return False, "Done when command is not one plain command (shell chain, pipe or redirect)"
    try:
        args = shlex.split(cmd)
    except ValueError:
        return False, "Done when command has unbalanced quotes"
    if not args:
        return False, "Done when has no command in code marks"
    prog = args[0].replace("\\", "/").rsplit("/", 1)[-1].lower()
    rest = args[1:]
    if prog in PRINT_ONLY:
        return False, f"Done when command only prints ({prog})"
    flags = INLINE_CODE_FLAGS.get(prog, ())
    for a in rest:
        low = a.lower()
        if low in flags:
            return False, f"Done when command is an inline script ({prog} {a})"
    if prog == "git":
        sub = rest[0].lower() if rest else ""
        if not sub:
            return False, "Done when command is a bare git call"
        if sub in GIT_PRINT and "--exit-code" not in rest and "--verify" not in rest:
            return False, f"Done when command only prints git output (git {sub})"
    if prog == "test" or prog == "[":
        if not any(a in FILE_TEST_FLAGS for a in rest):
            return False, "Done when command uses test without a file operand"
    return True, "ok"


def enforce_contract(result_text: str, brief_text: str):
    """Gate result.md on the done-when contract when the brief carries the marker.

    Briefs without DONE WHEN CONTRACT: keep the old behavior (returns True, 'no contract in brief').
    Returns (ok, reason).
    """
    if CONTRACT_MARKER not in (brief_text or ""):
        return True, "no contract in brief"
    vals = {}
    for label in GATE_LABELS:
        v = label_value(result_text, label)
        if not v:
            return False, f"result.md is missing the contract line '{label}:'"
        vals[label] = v
    cmd = extract_command(vals["Done when"])
    ok, why = check_command(cmd)
    if not ok:
        return False, why
    check_result = label_value(result_text, "Check result")
    if not check_result or not CHECK_RESULT_OK_RE.match(check_result):
        return False, "result.md is missing 'Check result: FAIL before, PASS after' (or 'PASS before, kept PASS after')"
    return True, "ok"


def review_line(writer: str, reviewer: str, independent: bool = True,
                writer_maker: str = "", reviewer_maker: str = ""):
    """One line saying who wrote, who reviewed and whether the review was independent.

    Same maker (for example both DeepSeek) is never independent, whatever the caller passed.
    """
    indep = bool(independent)
    wm = (writer_maker or "").strip().lower()
    rm = (reviewer_maker or "").strip().lower()
    if wm and rm and wm == rm:
        indep = False
    tail = "independent" if indep else "not independent"
    return f"Written by {writer}, reviewed by {reviewer} \u00b7 {tail}"


def _cli(argv):
    import argparse
    import json as _json
    ap = argparse.ArgumentParser(prog="handover_mode", description="Handover mode helper: contract gate, command check, review line.")
    sub = ap.add_subparsers(dest="action", required=True)
    c = sub.add_parser("contract", help="gate a job folder's result.md against its brief.md")
    c.add_argument("folder")
    k = sub.add_parser("command", help="judge one Done-when command")
    k.add_argument("cmd")
    r = sub.add_parser("review", help="print the one-line review signature")
    r.add_argument("--writer", required=True)
    r.add_argument("--reviewer", required=True)
    r.add_argument("--not-independent", action="store_true")
    r.add_argument("--writer-maker", default="")
    r.add_argument("--reviewer-maker", default="")
    a = ap.parse_args(argv)
    if a.action == "contract":
        from pathlib import Path
        d = Path(a.folder)
        bf, rf = d / "brief.md", d / "result.md"
        btxt = bf.read_text(encoding="utf-8", errors="replace") if bf.exists() else ""
        rtxt = rf.read_text(encoding="utf-8", errors="replace") if rf.exists() else ""
        ok, why = enforce_contract(rtxt, btxt)
        print(_json.dumps({"ok": ok, "reason": why}))
        return 0 if ok else 1
    if a.action == "command":
        ok, why = check_command(a.cmd)
        print(_json.dumps({"ok": ok, "reason": why}))
        return 0 if ok else 1
    print(review_line(a.writer, a.reviewer, not a.not_independent, a.writer_maker, a.reviewer_maker))
    return 0


if __name__ == "__main__":
    import sys as _sys
    _sys.exit(_cli(_sys.argv[1:]))
