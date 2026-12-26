#!/usr/bin/env python3
"""Pre-push secret scan for SkyLanter/Hermes (README rule: zero hits required).

Scans every tracked text file for credential shapes: key prefixes, bearer
tokens, password/secret/token/api_key assignments, and private key headers.
Exits 1 on any hit. Run with --self-test to verify the detector still fires on
fake tokens and stays quiet on ordinary text.

Usage: python .github/scripts/secret_scan.py [--self-test] [repo_root]
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

# Patterns are written as regex text, never as full literal keys, so this file
# does not trip its own scan.
RULES: list[tuple[str, re.Pattern[str]]] = [
    ("openai_or_anthropic_key", re.compile(r"(?<![A-Za-z0-9])sk-(?:ant-)?[A-Za-z0-9_-]{20,}")),
    ("github_token", re.compile(r"(?<![A-Za-z0-9])gh[pousr]_[A-Za-z0-9]{20,}")),
    ("github_fine_grained_pat", re.compile(r"(?<![A-Za-z0-9])github_pat_[A-Za-z0-9_]{20,}")),
    ("slack_token", re.compile(r"(?<![A-Za-z0-9])xox[baprs]-[A-Za-z0-9-]{10,}")),
    ("google_api_key", re.compile(r"(?<![A-Za-z0-9])AIza[0-9A-Za-z_-]{30,}")),
    ("aws_access_key", re.compile(r"(?<![A-Za-z0-9])AKIA[0-9A-Z]{16}(?![0-9A-Z])")),
    ("huggingface_token", re.compile(r"(?<![A-Za-z0-9])hf_[A-Za-z0-9]{20,}")),
    ("private_key_header", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("bearer_token", re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/-]{20,}")),
    (
        "secret_assignment",
        re.compile(
            r"(?i)\b(?:password|passwd|secret(?:_key)?|access_token|refresh_token|api[_-]?key)\b"
            r"\s*[:=]\s*[\"']?([A-Za-z0-9_\-./+]{16,})"
        ),
    ),
]

# The loose assignment rule also matches placeholder test fixtures such as
# api_key=ABCDEFGH12345678. A match from that rule is skipped when it carries
# one of these obvious filler markers.
ASSIGNMENT_RULE = "secret_assignment"
PLACEHOLDER_MARKERS = ("abcdefgh", "12345678", "01234567", "xxxxxx", "your_", "example", "placeholder")

BINARY_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".ico", ".zip", ".exe", ".dll", ".so", ".a", ".rlib"}


def tracked_files(root: Path) -> list[Path]:
    try:
        out = subprocess.run(
            ["git", "ls-files", "-z"], cwd=root, capture_output=True, check=True
        ).stdout
        return [root / n for n in out.decode("utf-8", "replace").split("\0") if n]
    except Exception:
        skip = {".git", "node_modules", "__pycache__"}
        return sorted(
            p
            for p in root.rglob("*")
            if p.is_file() and not (skip & set(p.relative_to(root).parts))
        )


def scan_text(rel: str, text: str) -> list[str]:
    hits: list[str] = []
    for lineno, line in enumerate(text.splitlines(), 1):
        for name, rx in RULES:
            m = rx.search(line)
            if not m:
                continue
            if name == ASSIGNMENT_RULE and any(mk in m.group(1).lower() for mk in PLACEHOLDER_MARKERS):
                continue
            hits.append(f"{rel}:{lineno}: {name}")
    return hits


def scan(root: Path) -> tuple[int, int, list[str]]:
    files = tracked_files(root)
    scanned = 0
    hits: list[str] = []
    for path in files:
        if not path.is_file() or path.suffix.lower() in BINARY_SUFFIXES:
            continue
        raw = path.read_bytes()
        if b"\x00" in raw[:8192]:
            continue
        rel = path.relative_to(root).as_posix()
        scanned += 1
        hits.extend(scan_text(rel, raw.decode("utf-8", "replace")))
    return len(files), scanned, hits


def self_test() -> int:
    fake = {
        "openai_or_anthropic_key": "sk-" + "A1b2C3d4E5f6G7h8I9j0K1l2",
        "github_token": "gh" + "p_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5",
        "github_fine_grained_pat": "github" + "_pat_" + "11ABCDEFG0123456789_abcdef",
        "slack_token": "xox" + "b-1234567890-abcdefghijkl",
        "google_api_key": "AI" + "za" + "SyA1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p",
        "aws_access_key": "AK" + "IA" + "IOSFODNN7EXAMPLE",
        "huggingface_token": "hf" + "_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4",
        "private_key_header": "-----BEGIN " + "RSA PRIVATE KEY-----",
        "bearer_token": "Authorization: Bearer " + "AbCdEfGhIjKlMnOpQrStUvWxYz012345",
        "secret_assignment": "api_key = " + "aB3dE5fG7hI9jK1m",
    }
    ok = True
    for name, sample in fake.items():
        found = [h for h in scan_text("selftest", sample) if h.endswith(": " + name)]
        if not found:
            print(f"SELFTEST FAIL: {name} not detected")
            ok = False
    benign = [
        "api_key_env: OPENKODO_API_KEY",
        "Reviewer: DeepSeek V4.1 Flash 1214",
        "token budget is 400 calls",
        "the secret scan greps for key prefixes",
        "task-1234567890123456789012",
        "text=\"api_key=ABCDEFGH12345678\", expires=\"none\")",
    ]
    for line in benign:
        hits = scan_text("selftest", line)
        if hits:
            print(f"SELFTEST FAIL: benign line flagged: {line} -> {hits}")
            ok = False
    print(
        "secret scan self-test: "
        + ("ok" if ok else "FAILED")
        + f" ({len(fake)} fake tokens detected, {len(benign)} benign lines clean)"
    )
    return 0 if ok else 1


def main() -> int:
    args = [a for a in sys.argv[1:]]
    if "--self-test" in args:
        return self_test()
    root = Path(args[0]).resolve() if args else Path(__file__).resolve().parents[2]
    total, scanned, hits = scan(root)
    if hits:
        for line in hits:
            print("SECRET SCAN HIT:", line)
        print(f"secret scan failed: {len(hits)} hit(s) in {scanned} text files")
        return 1
    print(f"secret scan ok: {total} tracked files, {scanned} text files scanned, 0 hits")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
