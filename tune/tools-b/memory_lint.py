#!/usr/bin/env python3
"""memory_lint.py - lint Hermes profile memories (MEMORY.md, USER.md) before deploy.

Usage:
    python memory_lint.py <memories dir> [--json]

Checks:
  * MEMORY.md <= 1500 chars, USER.md <= 900 chars (characters, not bytes)
  * entries are separated by a line containing only the section sign separator
    (the `\\n§\\n` the profile uses); broken encodings (such as a double-encoded
    section sign) are reported
  * every Windows/vault path named in either file exists on this NUC
  * no stale terms: Nebius as an option (mention without a negation), round-robin,
    "laptops have no gateway", uncensored / abliterated
  * no secret-looking strings (keys, tokens, passwords)
Exit 0 = clean, 1 = problems.
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

CAPS = {"MEMORY.md": 1500, "USER.md": 900}
SEP = "\u00a7"  # section sign the profile uses between entries

WIN_PATH_RE = re.compile(r"(?<![A-Za-z0-9])([A-Za-z]:[\\/][^\s`'\"|()\[\],;]*\.(?:md|json|yaml|yml|py|ps1|txt|exe|js))")
SECRETS = [
    ("private key block", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("OpenAI-style key", re.compile(r"\bsk-[A-Za-z0-9_-]{16,}")),
    ("GitHub token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})")),
    ("Slack token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    ("AWS access key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_-]{20,}")),
    ("Bearer token", re.compile(r"\bBearer\s+[A-Za-z0-9._~+/-]{20,}")),
    ("assigned secret", re.compile(
        r"(?i)\b(?:api[_-]?key|apikey|secret|password|passwd|token)\b\s*[:=]\s*['\"]?"
        r"[A-Za-z0-9._~+/-]{12,}")),
]
STALE = [
    ("laptops have no gateway", re.compile(r"\blaptops?\b[^\n.]{0,30}\b(?:have|has|do|does)\s+no\s+gateway", re.I)),
    ("laptops have no gateway", re.compile(r"\bno\s+gateway\b[^\n.]{0,30}\blaptops?\b", re.I)),
]
# terms that are stale ONLY when the line does not negate them (e.g. "Never Nebius" is fine)
STALE_IF_NOT_NEGATED = [
    ("Nebius listed as an option", re.compile(r"nebius", re.I)),
    ("round-robin routing", re.compile(r"round[\s-]*robin", re.I)),
    ("uncensored model", re.compile(r"uncensored", re.I)),
    ("abliterated model", re.compile(r"abliterated", re.I)),
]
NEGATION_RE = re.compile(r"\b(?:never|no|not|zero|removed|without|banned|none)\b", re.I)
BROKEN_SEP_RE = re.compile(r"\u00c2\u00a7|\u00ef\u00bf\u00bd|\?\?")


def _norm(p: str) -> str:
    return p.replace("/", "\\").rstrip("\\")


def lint_file(path: Path, cap: int) -> tuple[list[str], dict]:
    problems: list[str] = []
    data = path.read_bytes()
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        problems.append("not valid UTF-8")
        text = data.decode("utf-8", errors="replace")
    chars = len(text)
    if chars > cap:
        problems.append(f"{chars} chars > {cap} char cap")
    if "\r\n" in text:
        problems.append("CRLF line endings (use LF)")
    if BROKEN_SEP_RE.search(text):
        problems.append("broken separator encoding (double-encoded section sign found)")
    stripped = text.strip("\n")
    if stripped:
        for entry in stripped.split("\n" + SEP + "\n"):
            if not entry.strip():
                problems.append("empty entry between separators")
            if SEP in entry:
                problems.append("entry contains an inline section sign (separator must be on its own line)")
        # any line with only whitespace + section sign is fine, anything else with the sign is broken
        for line in text.splitlines():
            if SEP in line and line.strip() != SEP:
                problems.append("section sign not alone on its line (broken separator)")
                break
    else:
        problems.append("file is empty")
    paths = []
    for m in WIN_PATH_RE.finditer(text):
        raw = m.group(1).rstrip(".,:;!")
        if raw.endswith("\\"):
            raw = raw.rstrip("\\")
        paths.append(raw)
        if not os.path.exists(_norm(raw)):
            problems.append(f"vault path does not exist: {raw}")
    for label, rx in SECRETS:
        if rx.search(text):
            problems.append(f"secret-looking string: {label}")
    for line in text.splitlines():
        negated = NEGATION_RE.search(line) is not None
        for label, rx in STALE_IF_NOT_NEGATED:
            if not negated and rx.search(line):
                problems.append(f"stale term: {label}")
        for label, rx in STALE:
            if rx.search(line):
                problems.append(f"stale term: {label}")
    # one report per label per file
    problems[:] = list(dict.fromkeys(problems))
    return problems, {"chars": chars, "cap": cap, "paths": paths}


def lint_dir(d: Path) -> dict:
    report = {"dir": str(d), "ok": True, "files": {}, "problems": []}
    for name, cap in CAPS.items():
        f = d / name
        fproblems = []
        info = {}
        if not f.is_file():
            fproblems.append("file missing")
        else:
            fproblems, info = lint_file(f, cap)
        report["files"][name] = {"ok": not fproblems, "problems": fproblems, **info}
        for p in fproblems:
            report["problems"].append(f"{name}: {p}")
    report["ok"] = not report["problems"]
    return report


def main(argv: list[str]) -> int:
    as_json = "--json" in argv
    args = [a for a in argv if a != "--json"]
    if len(args) != 1 or args[0] in ("-h", "--help"):
        print(__doc__.strip())
        return 0 if args and args[0] in ("-h", "--help") else 1
    d = Path(args[0])
    if not d.exists():
        print(f"memory_lint: path not found: {d}")
        return 1
    report = lint_dir(d if d.is_dir() else d.parent)
    if as_json:
        print(json.dumps(report, indent=2))
    else:
        for name, info in report["files"].items():
            status = "OK  " if info["ok"] else "FAIL"
            print(f"[{status}] {name}: {info.get('chars', 0)}/{info.get('cap', 0)} chars, "
                  f"{len(info.get('paths', []))} path(s)")
            for p in info.get("problems", []):
                print(f"       - {p}")
        print("memory_lint: " + ("clean" if report["ok"] else f"{len(report['problems'])} problem(s)"))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
