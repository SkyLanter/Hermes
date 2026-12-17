#!/usr/bin/env python3
"""protected_backup.py - B3: secret-safe profile-config backup and rollback (stdlib only).

Why: the B4b backup of the hermes-tune profile config (C:\\AI\\shared\\hermes-tuning\\
b\\backups\\config-20261216-235515\\config.yaml) held the profile's ORIGINAL credentials
and lived inside C:\\AI\\shared, a Syncthing-synced tree. The credential-bearing copy was
moved to a protected, non-synced folder under the user profile
(C:\\Users\\skyla\\HermesProtectedBackups\\) whose ACL is the current user + SYSTEM only.

Rule (B3 + REWORK1 B): tuning backups (C:\\AI\\shared\\...) must never hold secrets.
A profile-config backup therefore has two parts:
  1. PROTECTED: <protected_root>\\<label>\\config.yaml  - the byte-exact original,
     ACL restricted to the current user + SYSTEM (inheritance removed).
  2. TUNING:    <tuning_backups>\\<label>\\config.redacted.yaml - credential values
     replaced by <REDACTED>, plus POINTER.md naming the protected original by path.

Rollback copies ONLY from the protected original (restore_profile_config); the
redacted tuning copy is for review/diff, never for restoring credentials.

CLI (never prints file contents):
    python protected_backup.py backup <profile_config.yaml> <label> [--protected-root D] [--tuning-backups D]
    python protected_backup.py restore <profile_config.yaml> <protected_backup_config.yaml>
    python protected_backup.py check <protected_backup_config.yaml>
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

PROTECTED_ROOT = Path(os.environ.get("HERMES_PROTECTED_BACKUPS",
                                     r"C:\Users\skyla\HermesProtectedBackups"))
TUNING_ROOT = Path(os.environ.get("HERMES_TUNING_BACKUPS",
                                  r"C:\AI\shared\hermes-tuning\b\backups"))
REDACTED = "<REDACTED>"

# Keys whose scalar value is a credential in the Hermes profile config: MCP Authorization
# headers, api_key, dashboard password_hash/secret, GitHub auth.
_CRED_KEY = re.compile(
    r"(?i)^(\s*(?:-\s*)?[\w.-]*(?:api[_-]?key|token|secret|password|passwd|hash|auth|authorization|credential)[\w.-]*\s*:\s*)(\S.*?)(\s*)$")


def sha256_file(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def redact_config_text(text: str) -> str:
    """Replace credential-looking scalar values with <REDACTED>; keep every other byte/line."""
    out = []
    for line in (text or "").splitlines(keepends=True):
        body = line.rstrip("\r\n")
        eol = line[len(body):]
        m = _CRED_KEY.match(body)
        if m and m.group(2).strip() not in ("", REDACTED) and not m.group(2).strip().startswith("#"):
            body = m.group(1) + REDACTED
        out.append(body + eol)
    return "".join(out)


def _current_user() -> str:
    dom = os.environ.get("USERDOMAIN") or ""
    usr = os.environ.get("USERNAME") or os.environ.get("USER") or ""
    return f"{dom}\\{usr}" if dom and usr else usr


def _icacls(args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(["icacls"] + args, capture_output=True, text=True, timeout=60)


def restrict_acl(path: Path) -> list[str]:
    """ACL = current user + SYSTEM only (inheritance removed). Returns icacls output lines."""
    path = Path(path)
    user = _current_user()
    if os.name != "nt" or not user:
        return ["non-windows: ACL step skipped"]
    out: list[str] = []
    if path.is_dir():
        r = _icacls([str(path), "/inheritance:r",
                     "/grant:r", f"{user}:(OI)(CI)F", "NT AUTHORITY\\SYSTEM:(OI)(CI)F", "/T", "/C"])
    else:
        # files take plain F (OI)(CI) is ignored for files and can leave an empty DACL
        r = _icacls([str(path), "/inheritance:r", "/grant:r", f"{user}:F", "NT AUTHORITY\\SYSTEM:F"])
    out.append((r.stdout or "") + (r.stderr or ""))
    if r.returncode != 0:
        raise RuntimeError(f"icacls failed for {path}: {out[-1].strip()}")
    return out


def backup_profile_config(profile_config, label: str, protected_root=None,
                          tuning_backups=None) -> dict:
    """Back up one live profile config without copying secrets into a tuning backup.

    profile_config: the credential-bearing live file (never printed).
    label: backup folder name, e.g. config-20261217-0730.
    Returns a small dict of PATHS + sha256 only.
    """
    src = Path(profile_config)
    if not src.is_file():
        raise FileNotFoundError(f"profile config not found: {src}")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", label or ""):
        raise ValueError(f"bad backup label {label!r}")
    prot_root = Path(protected_root) if protected_root else PROTECTED_ROOT
    tune_root = Path(tuning_backups) if tuning_backups else TUNING_ROOT
    pdir = prot_root / label
    pdir.mkdir(parents=True, exist_ok=True)
    pfile = pdir / "config.yaml"
    shutil.copy2(src, pfile)
    # lock the folder + file first so the secret copy is never broadly readable
    restrict_acl(pdir)
    restrict_acl(pfile)
    digest = sha256_file(pfile)

    tdir = tune_root / label
    tdir.mkdir(parents=True, exist_ok=True)
    redacted = redact_config_text(src.read_text(encoding="utf-8", errors="replace"))
    (tdir / "config.redacted.yaml").write_text(redacted, encoding="utf-8", newline="")
    (tdir / "POINTER.md").write_text(
        "# Backup pointer (B3: no secrets in tuning backups)\n\n"
        f"The credential-bearing original of `{src.name}` was archived outside the synced "
        "tree, ACL = current user + SYSTEM only:\n\n"
        f"`{pfile}`\n\n"
        f"- sha256 of the protected original: `{digest}`\n"
        "- `config.redacted.yaml` in this folder is the redacted copy for review/diff only.\n"
        "- Rollback restores ONLY from the protected path above "
        "(`protected_backup.py restore <profile_config> <protected config.yaml>`).\n",
        encoding="utf-8", newline="\n")
    (tdir / "manifest.json").write_text(json.dumps({
        "schema": "hermes-protected-backup/1", "label": label,
        "source_name": src.name, "protected_path": str(pfile),
        "protected_sha256": digest, "redacted_copy": "config.redacted.yaml",
    }, indent=2) + "\n", encoding="utf-8", newline="\n")
    return {"protected_path": str(pfile), "protected_sha256": digest,
            "tuning_dir": str(tdir), "redacted_path": str(tdir / "config.redacted.yaml"),
            "pointer_path": str(tdir / "POINTER.md")}


def restore_profile_config(profile_config, protected_backup_config) -> dict:
    """Rollback: copy the protected original back. The tuning redacted copy is refused."""
    src = Path(protected_backup_config)
    dst = Path(profile_config)
    if not src.is_file():
        raise FileNotFoundError(f"protected backup not found: {src}")
    if src.name.lower().endswith("redacted.yaml"):
        raise ValueError("refusing to restore from a redacted tuning copy; use the protected original")
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
    ok = sha256_file(src) == sha256_file(dst)
    if not ok:
        raise RuntimeError("restored file sha256 does not match the protected backup")
    return {"restored_to": str(dst), "source": str(src), "sha256_match": True}


def acl_ok(path) -> tuple[bool, list[str]]:
    """True when the path's ACL lists no Everyone/Users/Authenticated Users and is protected."""
    path = Path(path)
    if os.name != "nt":
        return True, ["non-windows"]
    quoted = "'" + str(path).replace("'", "''") + "'"
    script = ("$a = Get-Acl -LiteralPath " + quoted + "; "
              "Write-Output ('PROT=' + $a.AreAccessRulesProtected.ToString()); "
              "$a.Access | ForEach-Object { Write-Output ('ACE=' + $_.IdentityReference.ToString()) }")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command", script],
                           capture_output=True, text=True, timeout=60)
    except Exception as exc:  # pragma: no cover - diagnostic only
        return False, [repr(exc)]
    lines = [ln.strip() for ln in (r.stdout or "").splitlines() if ln.strip()]
    bad = []
    protected = False
    for ln in lines:
        low = ln.lower()
        if low.startswith("prot=true"):
            protected = True
        if "everyone" in low or low.endswith("\\users") or "authenticated users" in low:
            bad.append(ln)
    return (protected and not bad), lines


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] not in ("backup", "restore", "check"):
        print(__doc__)
        return 2
    cmd = argv[0]
    if cmd == "backup" and len(argv) >= 3:
        opts = {"--protected-root": None, "--tuning-backups": None}
        i = 3
        while i < len(argv) - 1:
            if argv[i] in opts:
                opts[argv[i]] = argv[i + 1]
            i += 2
        res = backup_profile_config(argv[1], argv[2], protected_root=opts["--protected-root"],
                                    tuning_backups=opts["--tuning-backups"])
        print(json.dumps(res, indent=1))
        return 0
    if cmd == "restore" and len(argv) >= 3:
        print(json.dumps(restore_profile_config(argv[1], argv[2]), indent=1))
        return 0
    if cmd == "check" and len(argv) >= 2:
        ok, lines = acl_ok(argv[1])
        print(json.dumps({"path": argv[1], "acl_ok": ok, "acl": lines}, indent=1))
        return 0 if ok else 1
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
