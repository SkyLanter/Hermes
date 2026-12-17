"""Refresh the read-only vault memory mirror.

Usage: python refresh_memory_mirror.py
Copies C:/hermes/home/memories/{MEMORY.md,USER.md} verbatim into
C:/Users/skyla/Documents/HermesVault/06-SYSTEM/memory-mirror.md and drops
write permission (chmod 444). Run this whenever built-in memory changes.
"""
import os
import stat
import subprocess
from pathlib import Path

MEM_DIR = Path(r"C:\hermes\home\memories")
VAULT = Path(r"C:\Users\skyla\Documents\HermesVault")
TARGET = VAULT / "06-SYSTEM" / "memory-mirror.md"


def chmod(path: Path, mode: str) -> None:
    """Best-effort permission change that works without a POSIX chmod on PATH.

    Windows has no `chmod` executable in this environment (subprocess raises
    WinError 5); os.chmod maps to the read-only file attribute, which is what
    "444" is meant to express here.
    """
    try:
        if mode == "444":
            os.chmod(path, stat.S_IREAD)
        else:
            os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
    except OSError:
        pass
    except FileNotFoundError:
        pass


def stamp() -> str:
    out = subprocess.run(
        ["powershell", "-NoProfile", "-Command",
         "(Get-Date).ToUniversalTime().AddHours(-8).ToString('yyyy-MM-dd HH:mm')"],
        capture_output=True, text=True,
    )
    return out.stdout.strip() + " PT"


def main() -> None:
    mem = (MEM_DIR / "MEMORY.md").read_text(encoding="utf-8").rstrip("\n")
    usr = (MEM_DIR / "USER.md").read_text(encoding="utf-8").rstrip("\n")
    body = (
        "---\ntype: memory-mirror\nread_only: true\n"
        "source: C:/hermes/home/memories/MEMORY.md, C:/hermes/home/memories/USER.md\n"
        f"refreshed: {stamp()}\n---\n\n"
        "# Memory mirror (read-only)\n\n"
        "Generated export. The live files under `C:\\hermes\\home\\memories\\` are the\n"
        "source of truth; do not edit this note, and do not load it in place of memory.\n\n"
        f"## MEMORY.md\n\n{mem}\n\n## USER.md\n\n{usr}\n"
    )
    chmod(TARGET, "644")
    TARGET.write_text(body, encoding="utf-8")
    chmod(TARGET, "444")
    print(f"wrote {TARGET} ({os.path.getsize(TARGET)} bytes)")


if __name__ == "__main__":
    main()
