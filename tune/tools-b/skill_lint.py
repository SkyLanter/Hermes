#!/usr/bin/env python3
"""skill_lint.py - lint Hermes skills before deploy.

Usage:
    python skill_lint.py <skill folder or skills root> [--json]

For every SKILL.md found (a skill folder has SKILL.md directly inside; a skills
root has one sub-folder per skill) it checks:
  * YAML frontmatter with `name` (= folder name) and `description`
  * SKILL.md <= 8000 bytes and every references/**/*.md <= 8000 bytes
  * every Windows path (C:\\... or C:/...) exists on this NUC
    (placeholders like <slug>, {name}, *, ... and %VAR% are skipped)
  * every tool/script file it names exists on this NUC: bare tool names
    (foo.py, foo.js, foo.ps1, foo.cmd, foo.exe, ...) must exist in the skill
    folder, a known tools root, or PATH; job-relative paths (src/..., work/...)
    and build artifacts listed in GENERATED_FILES are skipped
  * no forbidden terms (Nebius, uncensored, abliterated, local-qwen,
    "Opus review gate", Claude/Astra as a required step)
  * no secret-looking strings

Exit 0 = clean, 1 = problems (listed). With --json the report is JSON.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sys
from pathlib import Path

MAX_BYTES = 8000

# Names a game job creates in its own folder (build outputs, QA bots) - not
# pre-existing NUC tools, so they are not existence-checked.
GENERATED_FILES = {
    "index.html", "ads.js", "audio.js", "main.js", "game.js", "bot.js",
    "flow.js", "flowgod.js", "trace.js", "adstest.js", "envtest.js",
    "capture.js", "qa-headless.js", "game.zip", "done.json", "status.json",
    "progress.md", "result.md", "brief.md", "store-text.md",
}

TOOL_ROOTS = [
    r"C:\AI\shared\hermes-tuning\tools",
    r"C:\AI\shared\hermes-tuning\tools-B",
    r"C:\AI\shared\hermes-tuning\repo-B\tune\tools-b",
    r"C:\AI\shared\hermes-tuning\test-dispatcher",
    r"C:\hermes\home\tools",
    r"C:\hermes\home\bin",
    r"C:\hermes\home\jobs\games\kit",
    r"C:\hermes\home\profiles\hermes-tune\skills\tuning",
]
TOOL_SCAN_DEPTH = 3
SKIP_DIRS = {"node_modules", "__pycache__", ".git", ".pytest_cache", ".venv", "venv"}

WIN_PATH_RE = re.compile(r"(?<![A-Za-z0-9])([A-Za-z]:[\\/][^\s`'\"|()\[\],;]*)")
TOOL_FILE_RE = re.compile(r"(?<![\w./\\-])([A-Za-z][\w-]*\.(?:py|js|mjs|cjs|ps1|cmd|exe|bat|sh))\b")

FORBIDDEN = [
    ("Nebius", re.compile(r"nebius", re.I)),
    ("uncensored", re.compile(r"uncensored", re.I)),
    ("abliterated", re.compile(r"abliterated", re.I)),
    ("local-qwen", re.compile(r"local[-_ ]qwen", re.I)),
    ("Opus review gate", re.compile(r"opus[\s_-]*review[\s_-]*gate", re.I)),
    ("Claude/Astra as a required step", re.compile(
        r"(?:claude|astra)[^\n]{0,40}\b(?:required|must|requirement|gate)\b"
        r"|\b(?:required|must|requirement|gate)\b[^\n]{0,40}(?:claude|astra)", re.I)),
]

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


def _win_paths(text: str):
    """Yield candidate Windows paths from text (raw match, trailing punctuation stripped)."""
    for m in WIN_PATH_RE.finditer(text):
        raw = m.group(1).rstrip(".,:;!")
        yield raw


def _has_placeholder(p: str) -> bool:
    return any(ch in p for ch in "<>{}*%$") or "..." in p


def _norm(p: str) -> str:
    return p.replace("/", "\\").rstrip("\\")


def build_tool_index() -> tuple[set[str], dict[str, str]]:
    """Basenames of tools that exist under known NUC tool roots."""
    names: set[str] = set()
    full: dict[str, str] = {}
    for root in TOOL_ROOTS:
        rp = Path(root)
        if not rp.is_dir():
            continue
        base_depth = len(rp.parts)
        for dirpath, dirnames, filenames in os.walk(rp):
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
            if len(Path(dirpath).parts) - base_depth >= TOOL_SCAN_DEPTH:
                dirnames[:] = []
            for fn in filenames:
                low = fn.lower()
                names.add(low)
                full.setdefault(low, str(Path(dirpath) / fn))
    return names, full


def parse_frontmatter(text: str):
    """Return (fields: dict, error: str|None). Only top-level `key: value` lines."""
    if not text.startswith("---"):
        return {}, "missing YAML frontmatter (file must start with ---)"
    lines = text.splitlines()
    end = None
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            end = i
            break
    if end is None:
        return {}, "unterminated YAML frontmatter (no closing ---)"
    fields: dict[str, str] = {}
    for line in lines[1:end]:
        if not line.strip() or line[0] in " \t#" or ":" not in line:
            continue
        k, v = line.split(":", 1)
        fields[k.strip()] = v.strip().strip("'\"")
    return fields, None


def lint_skill(skill_dir: Path, tool_names: set[str]) -> dict:
    problems: list[str] = []
    name_expected = skill_dir.name
    skill_md = skill_dir / "SKILL.md"
    if not skill_md.is_file():
        return {"path": str(skill_dir), "name": name_expected, "ok": False,
                "problems": ["SKILL.md missing"]}
    files = [skill_md]
    ref_dir = skill_dir / "references"
    if ref_dir.is_dir():
        files += sorted(p for p in ref_dir.rglob("*.md") if p.is_file())

    local_files = set()
    for p in skill_dir.rglob("*"):
        if p.is_file() and not any(part in SKIP_DIRS for part in p.parts):
            local_files.add(p.name.lower())

    meta = None
    for f in files:
        rel = f.relative_to(skill_dir).as_posix()
        data = f.read_bytes()
        if len(data) > MAX_BYTES:
            problems.append(f"{rel}: {len(data)} bytes > {MAX_BYTES} byte cap")
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            problems.append(f"{rel}: not valid UTF-8")
            continue
        if f == skill_md:
            meta, fm_err = parse_frontmatter(text)
            if fm_err:
                problems.append(f"frontmatter: {fm_err}")
            else:
                nm = meta.get("name", "")
                if not nm:
                    problems.append("frontmatter: `name` missing")
                elif nm != name_expected:
                    problems.append(f"frontmatter: name '{nm}' != folder '{name_expected}'")
                if not meta.get("description", "").strip():
                    problems.append("frontmatter: `description` missing or empty")

        verified_paths: list[str] = []
        # Windows paths
        for raw in _win_paths(text):
            if _has_placeholder(raw):
                continue
            np = _norm(raw)
            if os.path.exists(np):
                verified_paths.append(np)
            else:
                problems.append(f"{rel}: Windows path does not exist: {raw}")

        # Named tool / script files
        for m in TOOL_FILE_RE.finditer(text):
            tok = m.group(1)
            low = tok.lower()
            if low in GENERATED_FILES or low in local_files:
                continue
            # skip tokens that are part of a Windows path already handled
            start = m.start(1)
            prefix = text[max(0, start - 4):start]
            if re.search(r"[A-Za-z]:[\\/]", prefix) or prefix.endswith("\\") or prefix.endswith("/"):
                continue
            if _has_placeholder(tok):
                continue
            if low in tool_names or shutil.which(tok):
                continue
            # tool name basename of a verified Windows path in the same file
            if any(Path(vp).name.lower() == low for vp in verified_paths):
                continue
            problems.append(f"{rel}: named tool/script does not exist on this NUC: {tok}")

        # Forbidden terms
        for label, rx in FORBIDDEN:
            if rx.search(text):
                problems.append(f"{rel}: forbidden term: {label}")
        # Secret-looking strings
        for label, rx in SECRETS:
            if rx.search(text):
                problems.append(f"{rel}: secret-looking string: {label}")

    return {"path": str(skill_dir), "name": name_expected, "ok": not problems,
            "problems": problems, "frontmatter": meta}


def find_skills(target: Path) -> list[Path]:
    if (target / "SKILL.md").is_file():
        return [target]
    if not target.is_dir():
        return []
    out = []
    for child in sorted(target.iterdir()):
        if child.is_dir() and (child / "SKILL.md").is_file():
            out.append(child)
    return out


def main(argv: list[str]) -> int:
    as_json = "--json" in argv
    args = [a for a in argv if a != "--json"]
    if len(args) != 1 or args[0] in ("-h", "--help"):
        print(__doc__.strip())
        return 0 if args and args[0] in ("-h", "--help") else 1
    target = Path(args[0])
    if not target.exists():
        msg = f"skill_lint: path not found: {target}"
        if as_json:
            print(json.dumps({"ok": False, "target": str(target), "skills": [], "problems": [msg]}, indent=2))
        else:
            print(msg)
        return 1
    skills = find_skills(target)
    tool_names, _ = build_tool_index()
    if not skills:
        msg = f"skill_lint: no SKILL.md found under {target}"
        if as_json:
            print(json.dumps({"ok": False, "target": str(target), "skills": [], "problems": [msg]}, indent=2))
        else:
            print(msg)
        return 1
    reports = [lint_skill(s, tool_names) for s in skills]
    all_problems = []
    for r in reports:
        for p in r["problems"]:
            all_problems.append(f"{r['name']}: {p}")
    ok = not all_problems
    if as_json:
        print(json.dumps({"ok": ok, "target": str(target), "skills": reports,
                          "problems": all_problems}, indent=2))
    else:
        for r in reports:
            status = "OK  " if r["ok"] else "FAIL"
            print(f"[{status}] {r['name']} ({r['path']})")
            for p in r["problems"]:
                print(f"       - {p}")
        n_ok = sum(1 for r in reports if r["ok"])
        print(f"skill_lint: {n_ok}/{len(reports)} clean, {len(all_problems)} problem(s)")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
