#!/usr/bin/env python3
"""Repo lint gate for SkyLanter/Hermes.

Checks that need no third party linter:
  * every tracked .py file compiles (syntax errors fail the gate)
  * every tracked .yml / .yaml file parses as YAML (needs PyYAML)
  * no tracked text file has a CRLF line break

Prints one summary line and exits 0 when clean, 1 with details otherwise.
Usage: python .github/scripts/ci_lint.py [repo_root]
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

BINARY_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".ico", ".zip", ".exe", ".dll", ".so", ".a", ".rlib"}
TEXT_SUFFIXES = {
    ".py", ".yml", ".yaml", ".js", ".mjs", ".cjs", ".md", ".txt", ".json",
    ".toml", ".rs", ".sh", ".ps1", ".cfg", ".ini", ".csv",
}


def tracked_files(root: Path) -> list[Path]:
    try:
        out = subprocess.run(
            ["git", "ls-files", "-z"],
            cwd=root,
            capture_output=True,
            check=True,
        ).stdout
        names = [n for n in out.decode("utf-8", "replace").split("\0") if n]
        return [root / n for n in names]
    except Exception:
        skip = {".git", "node_modules", "__pycache__"}
        return sorted(
            p for p in root.rglob("*") if p.is_file() and not (skip & set(p.relative_to(root).parts))
        )


def lint_python(rel: str, path: Path, errors: list[str]) -> None:
    try:
        compile(path.read_bytes(), rel, "exec")
    except SyntaxError as exc:
        errors.append(f"python syntax: {rel}:{exc.lineno}: {exc.msg}")
    except UnicodeDecodeError as exc:
        errors.append(f"python encoding: {rel}: {exc}")
    except ValueError as exc:
        errors.append(f"python source: {rel}: {exc}")


def lint_yaml(rel: str, path: Path, errors: list[str]) -> None:
    try:
        import yaml
    except ImportError:
        errors.append("yaml: PyYAML is not installed (pip install pyyaml)")
        return
    try:
        list(yaml.safe_load_all(path.read_text(encoding="utf-8")))
    except Exception as exc:  # yaml.YAMLError and decode errors
        errors.append(f"yaml parse: {rel}: {exc}")


def main() -> int:
    root = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(__file__).resolve().parents[2]
    files = [p for p in tracked_files(root) if p.is_file()]
    errors: list[str] = []
    py_count = 0
    yaml_count = 0

    for path in files:
        rel = path.relative_to(root).as_posix()
        suffix = path.suffix.lower()
        if suffix in BINARY_SUFFIXES:
            continue
        raw = path.read_bytes()
        if b"\x00" in raw[:8192]:
            if suffix in TEXT_SUFFIXES:
                errors.append(f"binary content in text file (NUL bytes, save as UTF-8): {rel}")
            continue  # binary file without a known suffix
        if suffix == ".py":
            py_count += 1
            lint_python(rel, path, errors)
        elif suffix in (".yml", ".yaml"):
            yaml_count += 1
            lint_yaml(rel, path, errors)
        if b"\r\n" in raw:
            errors.append(f"crlf line ending: {rel}")

    if errors:
        for line in errors:
            print("LINT FAIL:", line)
        print(f"lint failed: {len(errors)} problem(s) in {len(files)} tracked files")
        return 1
    print(f"lint ok: {py_count} python files compiled, {yaml_count} yaml files parsed, {len(files)} tracked files checked")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
