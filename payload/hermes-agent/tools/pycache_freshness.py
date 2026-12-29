"""Find and drop stale *unchecked-hash* .pyc files that shadow newer .py sources.

``py_compile.compile(..., invalidation_mode=PycInvalidationMode.UNCHECKED_HASH)`` (and
some installers) write a .pyc whose header says "trust me, do not check the source".
CPython then loads that bytecode even after the .py file is edited, so a deployed source
fix silently never runs. Timestamp-based .pyc files recompile by themselves and are
never reported here.

A .pyc written by a different Python version carries a different header magic number.
Its source hash was computed under that interpreter's magic key, so comparing it with
the running interpreter's ``source_hash`` is meaningless. Such caches are reported as
incompatible and are never flagged as stale or deleted.

Usage:
    python pycache_freshness.py <root> [--delete]

Exit code 0 when every trusted .pyc matches its source (or after --delete removed the
stale ones), 1 when stale trusted .pyc files remain or the scan was incomplete (missing
root, directory traversal failure, unreadable file). Stdlib only.
"""
from __future__ import annotations

import argparse
import importlib.util
import os
import struct
import sys
from dataclasses import dataclass, field
from pathlib import Path

# CPython writes the SipHash of the source under the interpreter's magic key for
# hash-based .pyc files; importlib.util.source_hash wraps that same call.
from importlib.util import source_hash


@dataclass
class ScanResult:
    """Outcome of one scan: stale caches, incompatible caches, and scan failures."""

    stale: list = field(default_factory=list)
    incompatible: list = field(default_factory=list)
    failures: list = field(default_factory=list)


def scan(root: Path) -> ScanResult:
    """Scan *root* for stale trusted .pyc files and report scan problems.

    Incompatible-version caches (header magic != running interpreter's magic) are
    collected in ``incompatible`` and never treated as stale. Missing roots, directory
    traversal errors and unreadable files are collected in ``failures`` so callers can
    return a nonzero exit code instead of reporting a clean scan.
    """
    result = ScanResult()
    root = Path(root)
    if not root.exists():
        result.failures.append((root, "scan root does not exist"))
        return result
    if not root.is_dir():
        result.failures.append((root, "scan root is not a directory"))
        return result

    def _on_walk_error(exc: OSError) -> None:
        result.failures.append((getattr(exc, "filename", root), f"directory traversal failed: {exc}"))

    for dirpath, _dirnames, filenames in os.walk(root, onerror=_on_walk_error):
        if os.path.basename(dirpath) != "__pycache__":
            continue
        for name in filenames:
            if not name.endswith(".pyc"):
                continue
            pyc = Path(dirpath) / name
            src = Path(dirpath).parent / (name.split(".")[0] + ".py")
            if not src.is_file():
                continue
            try:
                header = pyc.read_bytes()[:16]
            except OSError as exc:
                result.failures.append((pyc, f"unreadable pyc: {exc}"))
                continue
            if len(header) < 16:
                result.failures.append((pyc, "truncated pyc header"))
                continue
            if header[:4] != importlib.util.MAGIC_NUMBER:
                result.incompatible.append(pyc)
                continue
            flags = struct.unpack("<I", header[4:8])[0]
            if not (flags & 0x1):  # timestamp-based: CPython recompiles these itself
                continue
            if flags & 0x2:  # check_source=1: CPython validates the hash at import
                continue
            try:
                src_hash = source_hash(src.read_bytes())
            except OSError as exc:
                result.failures.append((src, f"unreadable source: {exc}"))
                continue
            if header[8:16] != src_hash:
                result.stale.append((src, pyc))
    return result


def stale_trusted_pycs(root: Path):
    """Return [(source_path, pyc_path)] for trusted .pyc files whose source no longer matches."""
    return scan(root).stale


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("root", nargs="?", default=".")
    ap.add_argument("--delete", action="store_true", help="remove the stale trusted .pyc files")
    args = ap.parse_args(argv)
    root = Path(args.root)
    result = scan(root)
    for src, pyc in result.stale:
        if args.delete:
            try:
                pyc.unlink()
                print(f"deleted {pyc}")
            except OSError as exc:
                result.failures.append((pyc, f"could not delete: {exc}"))
                print(f"could not delete {pyc}: {exc}")
        else:
            print(f"stale trusted pyc: {pyc} shadows {src}")
    for pyc in result.incompatible:
        print(f"incompatible pyc (different Python version): {pyc}")
    for path, msg in result.failures:
        print(f"scan failure: {path}: {msg}", file=sys.stderr)
    if args.delete:
        rescan = scan(root)
        return 0 if not rescan.stale and not rescan.failures and not result.failures else 1
    return 1 if (result.stale or result.failures) else 0


if __name__ == "__main__":
    sys.exit(main())
