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
            r"(?i)(?:password|passwd|secret(?:_(?:key|access_key))?|token|api[_-]?key)"
            r"[\"']?\s*[:=]\s*[\"'`]?([A-Za-z0-9_.\-/+]{16,})"
        ),
    ),
    (
        "env_call_fallback",
        re.compile(
            r"(?i)(?:password|passwd|secret(?:_(?:key|access_key))?|token|api[_-]?key)"
            r"[\"']?\s*[:=]\s*(?:os\.getenv|os\.environ\.get)\s*\([^)]*,\s*[\"']([^\"']{16,})[\"']"
        ),
    ),
    (
        "env_call_fallback",
        re.compile(
            r"(?i)(?:password|passwd|secret(?:_(?:key|access_key))?|token|api[_-]?key)"
            r"[\"']?\s*[:=]\s*(?:os\.getenv|os\.environ\.get)\s*\([^)]*\)\s+or\s+[\"']([^\"']{16,})[\"']"
        ),
    ),
    (
        "env_call_fallback",
        re.compile(
            r"(?i)(?:password|passwd|secret(?:_(?:key|access_key))?|token|api[_-]?key)"
            r"[\"']?\s*[:=]\s*(?:os\.environ|process\.env|env)(?:\.[A-Za-z_][A-Za-z0-9_]*|\[[^\]]*\])"
            r"\s*(?:\bor\b|\|\||\?\?)\s*[\"'`]([^\"'`]{16,})[\"'`]"
        ),
    ),
]

# The loose assignment rule also matches placeholder test fixtures such as
# api_key=ABCDEFGH12345678. A match from that rule is skipped when it carries
# one of these obvious filler markers.
ASSIGNMENT_RULE = "secret_assignment"
FALLBACK_RULE = "env_call_fallback"
PLACEHOLDER_RULES = (ASSIGNMENT_RULE, FALLBACK_RULE)
PLACEHOLDER_MARKERS = ("abcdefgh", "12345678", "01234567", "xxxxxx", "your_", "example", "placeholder")

# An assignment whose value is a lookup of another variable is not a leaked
# literal: for example `const token = process.env.GITHUB_TOKEN;`. Only a
# hardcoded fallback literal after ||, ?? or `or` is flagged.
ENV_REF_PREFIXES = ("process.env.", "os.environ", "os.getenv", "import.meta.env.", "env.")
FALLBACK_LITERAL = re.compile(r"(?:\|\||\?\?|\bor\b)\s*[\"'`]([^\"'`]{16,})[\"'`]")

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


IDENTIFIER_SEGMENT = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")


def looks_like_code_reference(value: str) -> bool:
    """True for dotted code references such as response.data.access_token.

    Every dot-separated segment must be a plain identifier shorter than 16
    characters. A JWT or SG.x.y secret has long segments and is still flagged.
    """
    stripped = value.rstrip(".")
    if "." not in stripped:
        return False
    segments = stripped.split(".")
    if not all(IDENTIFIER_SEGMENT.fullmatch(seg) for seg in segments):
        return False
    if any(ch.isdigit() for seg in segments for ch in seg):
        return False
    return all(len(seg) < 16 for seg in segments)


def decode_text(raw: bytes) -> str | None:
    """Decode a tracked file, or return None for binary files.

    UTF-16 text (BOM-prefixed, the default for redirects in Windows PowerShell
    5.1) contains NUL bytes but is still text, so decode it instead of
    skipping it.
    """
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16", "replace")
    if b"\x00" in raw[:8192]:
        return None
    return raw.decode("utf-8", "replace")


def scan_text(rel: str, text: str) -> list[str]:
    hits: list[str] = []
    for lineno, line in enumerate(text.splitlines(), 1):
        for name, rx in RULES:
            for m in rx.finditer(line):
                if name == FALLBACK_RULE:
                    if any(mk in m.group(1).lower() for mk in PLACEHOLDER_MARKERS):
                        continue
                elif name == ASSIGNMENT_RULE:
                    value = m.group(1)
                    low = value.lower()
                    before = line[m.start(1) - 1 : m.start(1)]
                    after = line[m.end(1) : m.end(1) + 1]
                    quoted = before in ("'", '"', "`")
                    if low.startswith(ENV_REF_PREFIXES):
                        # An env lookup can still carry a hardcoded fallback
                        # literal after || or ??: flag that literal.
                        rest = line[m.end(1):].split(";")[0]
                        fallback = FALLBACK_LITERAL.search(rest)
                        if not fallback:
                            continue
                        lit = fallback.group(1).lower()
                        if not lit or any(mk in lit for mk in PLACEHOLDER_MARKERS):
                            continue
                    else:
                        if any(mk in low for mk in PLACEHOLDER_MARKERS):
                            continue
                        if not quoted and (after == "(" or looks_like_code_reference(value)):
                            continue  # function call or dotted code reference
                hits.append(f"{rel}:{lineno}: {name}")
                break
    return hits


def scan(root: Path) -> tuple[int, int, list[str]]:
    files = tracked_files(root)
    scanned = 0
    hits: list[str] = []
    for path in files:
        if not path.is_file() or path.suffix.lower() in BINARY_SUFFIXES:
            continue
        raw = path.read_bytes()
        text = decode_text(raw)
        if text is None:
            continue
        rel = path.relative_to(root).as_posix()
        scanned += 1
        hits.extend(scan_text(rel, text))
    return len(files), scanned, hits


def self_test() -> int:
    fake = [
        ("openai_or_anthropic_key", "sk-" + "A1b2C3d4E5f6G7h8I9j0K1l2"),
        ("github_token", "gh" + "p_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5"),
        ("github_fine_grained_pat", "github" + "_pat_" + "11ABCDEFG0123456789_abcdef"),
        ("slack_token", "xox" + "b-1234567890-abcdefghijkl"),
        ("google_api_key", "AI" + "za" + "SyA1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p"),
        ("aws_access_key", "AK" + "IA" + "IOSFODNN7EXAMPLE"),
        ("huggingface_token", "hf" + "_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4"),
        ("private_key_header", "-----BEGIN " + "RSA PRIVATE KEY-----"),
        ("bearer_token", "Authorization: Bearer " + "AbCdEfGhIjKlMnOpQrStUvWxYz012345"),
        ("secret_assignment", "api_key = " + "aB3dE5fG7hI9jK1m"),
        ("secret_assignment", "OPENKODO_API_KEY=" + "Qw3Er5Ty7Ui9Op1As2Df4"),
        ("secret_assignment", '{"api_key": "' + "Zx9Yw8Vu7Ts6Rq5Po4Nm3Lk2" + '"}'),
        ("secret_assignment", "token = " + '"' + "Mn4Bv6Cx8Za1Sd3Fg5Hj7Kl9" + '"'),
        ("secret_assignment", "AWS_SECRET_ACCESS_KEY=" + "Pq7Ws9Ed1Rf3Tg5Yh7Uj9Ik1"),
        ("secret_assignment", "const apiKey = process.env.OPENAI_API_KEY || " + '"' + "Qw3" + "Er5" + "Ty7" + "Ui9" + "Op1" + "As2" + "Df4" + '";'),
        ("secret_assignment", "const apiKey = process.env.OPENAI_API_KEY ?? " + '"' + "Zx9" + "Yw8" + "Vu7" + "Ts6" + "Rq5" + "Po4" + "Nm3" + "Lk2" + '";'),
        ("env_call_fallback", 'api_key = os.getenv("OPENAI_API_KEY", "' + "Qw3" + "Er5" + "Ty7" + "Ui9" + "Op1" + "As2" + "Df4" + '")'),
        ("env_call_fallback", 'api_key = os.environ.get("OPENAI_API_KEY", "' + "Zx9" + "Yw8" + "Vu7" + "Ts6" + "Rq5" + "Po4" + "Nm3" + "Lk2" + '")'),
        ("env_call_fallback", 'api_key = os.getenv("OPENAI_API_KEY") or "' + "Mn4" + "Bv6" + "Cx8" + "Za1" + "Sd3" + "Fg5" + "Hj7" + "Kl9" + '"'),
        ("env_call_fallback", 'api_key = os.environ["KEY"] or "' + "Qw3" + "Er5" + "Ty7" + "Ui9" + "Op1" + "As2" + "Df4" + '"'),
        ("env_call_fallback", 'const apiKey = process.env["KEY"] || "' + "Zx9" + "Yw8" + "Vu7" + "Ts6" + "Rq5" + "Po4" + "Nm3" + "Lk2" + '";'),
        ("secret_assignment", "ACCESS_TOKEN=" + "eyJ" + "hbGciOiJIUzI1NiJ9." + "eyJ" + "zdWIiOiIxMjM0NTY3ODkwIn0." + "sig"),
        ("secret_assignment", "SENDGRID_API_KEY=SG." + "Qw3" + "Er5Ty7Ui9Op1As2Df4" + "." + "Zx9Y" + "w8Vu7Ts6Rq5Po4Nm3Lk2"),
        ("secret_assignment", "api_key=" + "aB3d" + "E5fG7hI9jK1m" + "."),
        ("secret_assignment", "api_key = `" + "Qw3" + "Er5" + "Ty7" + "Ui9" + "Op1" + "As2" + "Df4" + "`"),
        ("secret_assignment", "password=" + "Winter" + "2026." + "Summer" + "2027"),
        ("env_call_fallback", 'const apiKey = env.API_KEY || "' + "Qw3" + "Er5" + "Ty7" + "Ui9" + "Op1" + "As2" + "Df4" + '";'),
        ("env_call_fallback", 'const token = process.env.KEY ?? "' + "Zx9" + "Yw8" + "Vu7" + "Ts6" + "Rq5" + "Po4" + "Nm3" + "Lk2" + '";'),
    ]
    ok = True
    for name, sample in fake:
        found = [h for h in scan_text("selftest", sample) if h.endswith(": " + name)]
        if not found:
            print(f"SELFTEST FAIL: {name} not detected: {sample}")
            ok = False
    benign = [
        "api_key_env: OPENKODO_API_KEY",
        "Reviewer: DeepSeek V4.1 Flash 1214",
        "token budget is 400 calls",
        "the secret scan greps for key prefixes",
        "task-1234567890123456789012",
        "text=\"api_key=ABCDEFGH12345678\", expires=\"none\")",
        '{"token": null}',
        "max_tokens: 400",
        "password = \"placeholder\"",
        "const token = process.env.GITHUB_TOKEN;",
        "const apiKey = process.env.OPENAI_API_KEY || \"\";",
        'const token = process.env.GITHUB_TOKEN; if (!token) throw new Error("GITHUB_TOKEN is not set");',
        'const token = process.env.GITHUB_TOKEN || ""; const repo = "x"',
        "token = response.data.access_token",
        "token = load_token_from_file()",
        'api_key = os.getenv("KEY", "your_example_value_here")',
        'const token = process.env.GITHUB_TOKEN || ""; const msg = "a very long unrelated message";',
    ]
    for line in benign:
        hits = scan_text("selftest", line)
        if hits:
            print(f"SELFTEST FAIL: benign line flagged: {line} -> {hits}")
            ok = False
    for enc, bom in (("utf-16-le", b"\xff\xfe"), ("utf-16-be", b"\xfe\xff")):
        blob = bom + ("api_key=" + "aB3d" + "E5fG" + "7hI9" + "jK1m").encode(enc)
        text = decode_text(blob)
        if not text or not scan_text("selftest", text):
            print(f"SELFTEST FAIL: {enc} text not decoded or not scanned")
            ok = False
    print(
        "secret scan self-test: "
        + ("ok" if ok else "FAILED")
        + f" ({len(fake)} fake cases detected, {len(benign)} benign lines clean)"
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
