"""Dump the installed Hermes plugin + skill inventory for reports.

Usage:
    python "C:/hermes/home/skills/marketplace-plugins-playbook/scripts/inventory.py"

HERMES_HOME env var is honoured; defaults to C:\\hermes\\home.
Plugins print source + pin (version/enabled state come from
`hermes plugins list --plain`). Skills print installed_at, version,
platforms and path.
"""
import json
import os
import re
import glob

HOME = os.environ.get("HERMES_HOME") or r"C:\hermes\home"
SKILLS = os.path.join(HOME, "skills")


def frontmatter(path):
    txt = open(path, encoding="utf-8", errors="replace").read()
    head = txt.split("\n---", 1)[0]

    def field(key):
        m = re.search(r"^%s:\s*(.+)$" % key, head, re.M)
        return m.group(1).strip().strip("\"'") if m else ""

    return field("version"), field("platforms"), field("name")


def main():
    print("== plugins (source) ==")
    meta_path = os.path.join(HOME, "plugins", ".install-metadata.json")
    try:
        meta = json.load(open(meta_path, encoding="utf-8"))
    except OSError:
        meta = {}
    for name, info in sorted(meta.items()):
        src = info.get("source", "")
        rev = (info.get("revision") or "")[:8]
        tier = (info.get("catalog") or {}).get("tier", "git")
        print("%-45s %-10s %-8s %s" % (name, tier, rev, src))
    print("\n== skills on disk ==")
    lock_path = os.path.join(SKILLS, ".hub", "lock.json")
    try:
        lock = json.load(open(lock_path, encoding="utf-8"))["installed"]
    except (OSError, KeyError):
        lock = {}

    rows = []
    for path in glob.glob(os.path.join(SKILLS, "**", "SKILL.md"), recursive=True):
        rel = os.path.relpath(os.path.dirname(path), SKILLS).replace(os.sep, "/")
        name = rel.split("/")[-1]
        ver, platforms, _ = frontmatter(path)
        entry = lock.get(name, {})
        rows.append((
            entry.get("installed_at", "")[:19] or "local",
            name,
            ver,
            entry.get("source", "local"),
            "linux/macos-only" if platforms and "windows" not in platforms else "windows-ok",
            rel,
        ))
    for row in sorted(rows):
        print("%-19s %-34s %-8s %-9s %-15s %s" % row)

    hub = [r for r in rows if r[3] != "local"]
    print("\n%d hub skills, %d local skills, %d hidden on Windows"
          % (len(hub), len(rows) - len(hub), sum(1 for r in rows if r[4] != "windows-ok")))


if __name__ == "__main__":
    main()
