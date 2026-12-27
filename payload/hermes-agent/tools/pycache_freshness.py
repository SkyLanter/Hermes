"""Find and drop stale *unchecked-hash* .pyc files that shadow newer .py sources.

``py_compile.compile(..., invalidation_mode=PycInvalidationMode.UNCHECKED_HASH)`` (and
some installers) write a .pyc whose header says "trust me, do not check the source".
CPython then loads that bytecode even after the .py file is edited, so a deployed source
fix silently never runs. Timestamp-based .pyc files recompile by themselves and are
never reported here.

Usage:
    python pycache_freshness.py <root> [--delete]

Exit code 0 when every trusted .pyc matches its source (or after --delete removed the
stale ones), 1 when stale trusted .pyc files remain. Stdlib only.
"""
from __future__ import annotations

import argparse
import os
import struct
import sys
from pathlib import Path

# CPython writes the SipHash of the source under the interpreter's magic key for
# hash-based .pyc files; importlib.util.source_hash wraps that same call.
from importlib.util import source_hash


def stale_trusted_pycs(root: Path):
    """Yield (source_path, pyc_path) for trusted .pyc files whose source no longer matches."""
    found = []
    for dirpath, _dirnames, filenames in os.walk(root):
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
            except OSError:
                continue
            if len(header) < 16:
                continue
            flags = struct.unpack("<I", header[4:8])[0]
            if not (flags & 0x1):  # timestamp-based: CPython recompiles these itself
                continue
            if flags & 0x2:  # check_source=1: CPython validates the hash at import
                continue
            try:
                src_hash = source_hash(src.read_bytes())
            except OSError:
                continue
            if header[8:16] != src_hash:
                found.append((src, pyc))
    return found


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("root", nargs="?", default=".")
    ap.add_argument("--delete", action="store_true", help="remove the stale trusted .pyc files")
    args = ap.parse_args(argv)
    root = Path(args.root)
    stale = stale_trusted_pycs(root)
    for src, pyc in stale:
        if args.delete:
            try:
                pyc.unlink()
                print(f"deleted {pyc}")
            except OSError as exc:
                print(f"could not delete {pyc}: {exc}")
        else:
            print(f"stale trusted pyc: {pyc} shadows {src}")
    if args.delete:
        return 0 if not stale_trusted_pycs(root) else 1
    return 1 if stale else 0


if __name__ == "__main__":
    sys.exit(main())
