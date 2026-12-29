#!/usr/bin/env python3
"""Handover mode (OMH 7.0.0 steal) for the Hermes orchestrator handoff.

The main chat stays free: the head replies with one fixed acknowledgement line and hands
the goal to the orchestrator. The orchestrator writes a done-when contract into the
worker brief, and the result gate accepts a PASS only when the contract lines are in
result.md and the check really moved from fail before work to pass after.

Standard library only. Imported by orchestrator.py beside this file, and by the repo
tests. Nothing here touches a live machine, a network or a config file.
"""
import os
import re
import shlex
import subprocess

# One fixed acknowledgement line owned by the hand-over (report w1-nuc2-omh-13, F3 / Patch 5).
ONE_ACK = "Slaves will be on it."

# Marker that tells workers and the result gate that a brief carries the contract.
CONTRACT_MARKER = "DONE WHEN CONTRACT:"
# A brief really carries the contract only when the block starts a line with its own instruction.
# A prose mention of the marker inside a piece, a design note or a quoted earlier result is not a contract.
CONTRACT_BLOCK_RE = re.compile(r"(?m)^\s*DONE WHEN CONTRACT:(?:\s|$)")
# A goal that must stay true carries this line in the brief; only then is kept-PASS accepted.
KEEP_TRUE_RE = re.compile(r"(?im)^\s*(?:[-*]\s*)?\*{0,2}keep\*{0,2}\s*(?::\s*\*{0,2}\s*|\*{0,2}\s*:\s*)yes\b")

CONTRACT_LABELS = ("Goal", "Constraints", "Done when", "Evidence", "Known facts")
GATE_LABELS = CONTRACT_LABELS + ("Check run",)

# Any labelled contract line in result.md. The result gate skips these in the generic
# failure scan, because "Done when: the test fails today" is a contract, not a failure.
# Bold labels such as "**Check run:** cmd" are accepted and the value is read clean.
_LABEL_HEAD = r"(?i)^\s*(?:[-*]\s*)?\*{0,2}(goal|constraints|done when|evidence|known facts|check run|check result)\*{0,2}\s*"
_LABEL_SEP = r"(?::\s*\*{0,2}\s*|\*{0,2}\s*:\s*)"
CONTRACT_LINE_RE = re.compile(_LABEL_HEAD + _LABEL_SEP)
LABEL_LINE_RE = re.compile(_LABEL_HEAD + _LABEL_SEP + r"(.*?)\s*$", re.M)

CHECK_RESULT_OK_RE = re.compile(
    r"(?i)^(?:FAIL before, PASS after|PASS before, kept PASS after)\b"
)

# Commands that only print something and cannot fail for the right reason.
PRINT_ONLY = {"echo", "printf", "cat", "true", "false", ":", "yes", "pwd", "ls", "dir"}
# Programs a Done-when check must never be: they delete or move data, change the machine,
# install software or reach the network. A check is read-only proof, nothing else.
DENY_PROGRAMS = {
    "rm", "rmdir", "del", "erase", "unlink", "mv", "move", "ren", "rename", "chmod", "chown", "chgrp",
    "dd", "mkfs", "format", "shutdown", "reboot", "restart", "halt", "poweroff", "taskkill", "kill",
    "pkill", "killall", "curl", "wget", "invoke-webrequest", "iwr", "irm", "remove-item", "ri",
    "copy", "cp", "xcopy", "robocopy", "scp", "rsync", "ssh", "pip", "pip3", "npx", "yarn",
    "pnpm", "apt", "apt-get", "choco", "winget", "msiexec", "reg", "setx", "crontab", "schtasks", "at",
}
# The only programs a Done-when check may run. An allowlist closes the wrapper and alias
# bypasses a denylist cannot (env, bash, powershell, timeout, python3.12, npm.cmd, ...).
ALLOW_PROGRAMS = {
    "pytest", "py.test", "python", "python3", "py", "cargo", "node", "go", "npm", "git", "test", "[",
}
# git subcommands that write: a Done-when check may read git state, never change it.
GIT_DENY = {
    "push", "reset", "clean", "rebase", "commit", "checkout", "switch", "restore", "merge", "tag",
    "cherry-pick", "am", "apply", "stash", "gc", "prune", "filter-branch", "update-ref", "branch", "rm", "mv",
    "pull", "fetch", "add", "worktree", "clone", "init", "submodule", "notes", "replace", "bisect", "reflog",
}
# The example command inside the brief's own Done when template line. It is not a real check.
TEMPLATE_EXAMPLE_CMD = "pytest tests/test_name.py::test_it"
# Shell chains, redirection, pipes and command substitution.
SHELL_META = ("&&", "||", ";", "|", ">", "<", "`", "$(", "\n", "\r")
# Interpreters that take inline code flags.
INLINE_CODE_FLAGS = {
    "python": ("-c",), "python3": ("-c",), "py": ("-c",),
    "node": ("-e", "-p", "--eval", "--print"),
    "bash": ("-c",), "sh": ("-c",), "zsh": ("-c",), "dash": ("-c",),
    "powershell": ("-command", "-c", "-encodedcommand", "-enc", "-e", "-ec", "-encoded"),
    "pwsh": ("-command", "-c", "-encodedcommand", "-enc", "-e", "-ec", "-encoded"),
    "cmd": ("/c", "/k"),
}
# git subcommands that only print, unless asked for an exit status.
GIT_PRINT = {"log", "show", "diff", "status", "rev-parse", "ls-files", "grep", "describe", "remote", "config"}
# Python modules that can change the machine or reach the network when run with -m.
DENY_MODULES = {"pip", "ensurepip", "venv", "http.server", "webbrowser", "site", "runpy"}
# Python modules a check may run with -m.
PY_MODULES_ALLOWED = {"unittest", "pytest", "py_compile", "doctest"}
PYTHON_PROGS = {"python", "python3", "py"}
SAFE_PY_FLAGS = {"-u", "-B", "-O", "-OO", "-W", "-X", "-q", "-v"}
CARGO_ALLOWED = {"test", "check", "build", "clippy", "bench", "fmt"}
GO_ALLOWED = {"test", "vet", "build"}
NODE_FLAGS_DENY = {"-e", "-p", "--eval", "--print"}
# File test operators for test / [.
FILE_TEST_FLAGS = {"-e", "-f", "-d", "-s", "-r", "-w", "-x", "-L", "-h", "-p", "-S", "-b", "-c", "-u", "-g", "-k"}

DONE_WHEN_BLOCK = """DONE WHEN CONTRACT: put these five labelled lines near the top of result.md:
Goal: what has to be true for the person
Constraints: what must stay as it is, and what you decided
Done when: one plain command in code marks that fails in the project as it is today and passes once the work is right (a test by its name, such as `pytest tests/test_name.py::test_it`, or a committed script; never echo, printf, cat, shell chains or inline scripts)
Evidence: how each point is shown
Known facts: the request's own words, plus what you found and in which file
Before you change anything, run the Done when command as the project stands. If it already passes, change nothing: write "Verdict: FAIL: Done when already passes before work, no failing check" unless the goal is to keep something true, then the brief carries the line `Keep: yes` (the manager sets it, not the worker) and say what is already true.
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

DONE_MEANS_RE = re.compile(r"(?im)^\s*(?:[-*]\s*)?\*{0,2}done means\*{0,2}\s*" + _LABEL_SEP + r"(.*?)\s*$")
CHECK_CMD_LINE_RE = re.compile(r"(?im)^\s*(?:[-*]\s*)?\*{0,2}check command\*{0,2}\s*" + _LABEL_SEP + r"(.*?)\s*$")
CHECKOUT_LINE_RE = re.compile(r"(?im)^\s*(?:[-*]\s*)?\*{0,2}checkout\*{0,2}\s*" + _LABEL_SEP + r"(.+?)\s*$")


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


def split_command(cmd):
    """Split one command line into argv. POSIX quoting rules everywhere, but on Windows a
    backslash is a path separator, not an escape: backslashes are kept as they are."""
    text = str(cmd or "")
    if os.name == "nt" and "\\" in text:
        sentinel = "\x00"
        return [p.replace(sentinel, "\\") for p in shlex.split(text.replace("\\", sentinel))]
    return shlex.split(text)


def check_command(cmd):
    """Judge a Done-when command the way OMH refuses checks that cannot fail.

    Returns (ok, reason). Allowlist based: only plain read-only check runners are accepted
    (pytest, python running a .py file or an allowed -m module, cargo test/check/build,
    node running a .js file, go test/vet/build, npm test, git diff --exit-code, test with
    a file operand). Wrappers (env, bash, powershell, timeout, ...), aliases with an
    extension (npm.cmd), inline code flags, shell chains, print-only programs, destructive
    or network programs and writing git subcommands are all refused.
    """
    if not cmd or not str(cmd).strip():
        return False, "Done when has no command in code marks"
    cmd = str(cmd).strip()
    for meta in SHELL_META:
        if meta in cmd:
            return False, "Done when command is not one plain command (shell chain, pipe or redirect)"
    try:
        args = split_command(cmd)
    except ValueError:
        return False, "Done when command has unbalanced quotes"
    if not args:
        return False, "Done when has no command in code marks"
    prog = args[0].replace("\\", "/").rsplit("/", 1)[-1].lower()
    if prog.endswith(".exe"):
        prog = prog[:-4]
    rest = args[1:]
    if prog in PRINT_ONLY:
        return False, f"Done when command only prints ({prog})"
    if prog in DENY_PROGRAMS:
        return False, f"Done when command can change or delete data or reach the network ({prog})"
    if prog not in ALLOW_PROGRAMS:
        return False, f"Done when command is not on the read-only check allowlist ({prog})"
    if prog in PYTHON_PROGS:
        i, used_m = 0, False
        while i < len(rest) and rest[i].startswith("-"):
            a = rest[i]
            if a == "-m":
                if i + 1 >= len(rest):
                    return False, "Done when command runs python -m with no module"
                mod = rest[i + 1].lower()
                if mod in DENY_MODULES or mod.startswith("pip."):
                    return False, f"Done when command runs a module that can change the machine (python -m {rest[i + 1]})"
                if mod not in PY_MODULES_ALLOWED:
                    return False, f"Done when command runs a module not on the check allowlist (python -m {rest[i + 1]})"
                used_m = True
                i += 2
                break
            if a in ("-X", "-W"):
                if i + 1 >= len(rest):
                    return False, f"Done when command uses {a} with no value"
                i += 2
                continue
            if a in SAFE_PY_FLAGS:
                i += 1
                continue
            return False, f"Done when command uses an inline script or unsupported python flag ({a})"
        if not used_m:
            if i >= len(rest):
                return False, "Done when python command has no script"
            if not rest[i].lower().endswith(".py"):
                return False, "Done when python command does not run a .py file"
    elif prog == "cargo":
        if not rest or rest[0].lower() not in CARGO_ALLOWED:
            return False, "Done when cargo command is not a read-only check (cargo test, check, build, clippy, bench or fmt)"
        if rest[0].lower() == "fmt" and "--check" not in rest:
            return False, "Done when cargo fmt rewrites files (use cargo fmt --check)"
    elif prog == "go":
        if not rest or rest[0].lower() not in GO_ALLOWED:
            return False, "Done when go command is not a read-only check (go test, vet or build)"
    elif prog == "node":
        for a in rest:
            if a.lower().split("=")[0] in NODE_FLAGS_DENY:
                return False, f"Done when command is an inline script (node {a})"
        files = [a for a in rest if not a.startswith("-")]
        if not files or not files[0].lower().endswith((".js", ".mjs", ".cjs")):
            return False, "Done when node command does not run a .js file"
    elif prog == "npm":
        if not rest or rest[0].lower() != "test":
            return False, "Done when npm command is not npm test"
    elif prog == "git":
        if rest and rest[0].startswith("-"):
            return False, f"Done when command uses a git global option (git {rest[0]})"
        sub = rest[0].lower() if rest else ""
        if not sub:
            return False, "Done when command is a bare git call"
        if sub in GIT_DENY:
            return False, f"Done when command writes with git (git {sub})"
        if sub not in GIT_PRINT:
            return False, f"Done when git command is not on the read-only allowlist (git {sub})"
        if any(a.lower().startswith("--output") for a in rest):
            return False, "Done when git command writes a file (--output)"
        if "--exit-code" not in rest and "--verify" not in rest:
            return False, f"Done when command only prints git output (git {sub})"
    elif prog == "test" or prog == "[":
        operand = False
        for i, a in enumerate(rest):
            if a in FILE_TEST_FLAGS and i + 1 < len(rest):
                nxt = rest[i + 1]
                if nxt != "]" and not nxt.startswith("-"):
                    operand = True
        if not operand:
            return False, "Done when command uses test without a file operand"
    return True, "ok"


def _norm(s):
    return " ".join(str(s or "").split())


def brief_commands(brief_text: str) -> list:
    """Every real check command named in the brief's own contract.

    Sources: each "Done when:" line, a "Check command:" line, and backticked commands in the
    "DONE MEANS:" line that pass the check allowlist. The template example is skipped.
    """
    text = strip_quoted_results(brief_text or "")
    cmds = []

    def add(c):
        c = _norm(c)
        if c and c != TEMPLATE_EXAMPLE_CMD and c not in cmds:
            cmds.append(c)

    for m in LABEL_LINE_RE.finditer(text):
        if m.group(1).lower() == "done when":
            c = extract_command(m.group(2))
            if c:
                add(c)
    for m in CHECK_CMD_LINE_RE.finditer(text):
        c = extract_command(m.group(1))
        if c:
            add(c)
    for m in DONE_MEANS_RE.finditer(text):
        for tok in re.findall(r"`([^`]+)`", m.group(1)):
            tok = tok.strip()
            if tok and _norm(tok) != TEMPLATE_EXAMPLE_CMD and check_command(tok)[0]:
                add(tok)
    return cmds


def checkout_from_brief(brief_text: str) -> str:
    """Return the project checkout path named by a "Checkout:" line in the brief, or ''."""
    m = CHECKOUT_LINE_RE.search(strip_quoted_results(brief_text or ""))
    return m.group(1).strip().strip("`").strip() if m else ""


def has_contract(brief_text: str) -> bool:
    """True only when the brief itself carries the DONE WHEN CONTRACT block (not a quoted mention)."""
    return bool(CONTRACT_BLOCK_RE.search(strip_quoted_results(brief_text or "")))


def strip_quoted_results(text):
    """Drop earlier results quoted inside a brief (they are information, never the brief's own contract)."""
    out, inside = [], False
    for line in (text or "").splitlines(keepends=True):
        s = line.lstrip()
        if s.startswith("--- BEGIN earlier result"):
            inside = True
            continue
        if inside and s.startswith("--- END earlier result"):
            inside = False
            continue
        if not inside:
            out.append(line)
    return "".join(out)


def run_check_command(cmd, folder, timeout_s=180):
    """Re-run a Done-when command in the given folder. Returns (exit_code or None, detail)."""
    try:
        argv = split_command(cmd)
        proc = subprocess.run(argv, cwd=str(folder), capture_output=True, text=True,
                              timeout=timeout_s, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return None, f"Done when command did not finish in {timeout_s}s"
    except (OSError, ValueError) as exc:
        return None, f"Done when command could not run: {type(exc).__name__}"
    return proc.returncode, ""


def enforce_contract(result_text: str, brief_text: str, runner=None):
    """Gate result.md on the done-when contract when the brief carries the marker.

    Briefs without DONE WHEN CONTRACT: keep the old behavior (returns True, 'no contract in brief').
    The gate checks the labels, that Check run is the same command as Done when, that the
    command is the one the brief's own contract names (a brief with a contract but no
    command fails closed), that the command is a plain read-only check, that Evidence does
    not report a failed check, and, when runner is given, that the command really passes
    when run again in the configured checkout.
    Returns (ok, reason).
    """
    if not has_contract(brief_text):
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
    check_run = vals["Check run"].strip().strip("`").strip()
    if _norm(check_run) != _norm(cmd):
        return False, "result.md Check run is not the same command as Done when"
    brief_cmds = brief_commands(brief_text)
    if not brief_cmds:
        return False, "brief carries a contract but names no Done when command"
    if _norm(cmd) not in brief_cmds:
        return False, "result.md Done when command is not the command in the brief's contract"
    ev = vals["Evidence"]
    if re.search(r"(?i)\bFAILED\b", ev) or re.search(r"(?i)\b[1-9]\d*\s+(?:tests?\s+)?failed\b", ev):
        return False, "result.md Evidence reports a failed check"
    check_result = label_value(result_text, "Check result")
    if not check_result or not CHECK_RESULT_OK_RE.match(check_result):
        return False, "result.md is missing 'Check result: FAIL before, PASS after' (or 'PASS before, kept PASS after')"
    if check_result.lower().startswith("pass before, kept pass after"):
        if not KEEP_TRUE_RE.search(strip_quoted_results(brief_text)):
            return False, "result.md says kept PASS after, but the brief does not mark a keep-true goal (Keep: yes)"
    if runner is not None:
        rc, detail = runner(cmd)
        if rc != 0:
            return False, detail or f"Done when command did not pass when run again (exit {rc})"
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
    c = sub.add_parser("contract", help="gate a job folder's result.md against its brief.md and re-run the check command")
    c.add_argument("folder")
    c.add_argument("--no-run", action="store_true", help="text checks only; do not re-run the Done when command")
    c.add_argument("--checkout", default="", help="run the check in this project checkout instead of the job folder")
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
        if a.no_run:
            runner = None
        else:
            co = a.checkout or checkout_from_brief(btxt)
            if not co or not Path(co).is_dir():
                print(_json.dumps({"ok": False, "reason": "no existing Checkout folder; pass --checkout or add a Checkout: line (or use --no-run)"}))
                return 1
            runner = lambda cmd: run_check_command(cmd, Path(co))
        ok, why = enforce_contract(rtxt, btxt, runner=runner)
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