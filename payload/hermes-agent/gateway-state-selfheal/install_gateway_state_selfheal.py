#!/usr/bin/env python3
"""One-step installer for the gateway_state_selfheal fix.

Applies gateway_state_selfheal.patch to a hermes-agent gateway tree and installs
gateway/gateway_state_selfheal.py next to the patched modules, then verifies the result.
Run with --check first (read-only, no Boss OK needed). The real apply refuses to run until
Boss has ticked the "Boss OK" checkbox on the PR, which is how the publish gate is enforced:

    python install_gateway_state_selfheal.py --check
    python install_gateway_state_selfheal.py --i-have-boss-ok

The target tree defaults to HERMES_AGENT_ROOT or C:\\hermes\\payload\\hermes-agent.
Nothing is restarted; a running gateway picks the change up on its next normal start.
Written in Python (stdlib only) because it drives the Python patch and py_compile checks;
a compiled language would add a build step for a deployment helper.
"""

from __future__ import annotations

import argparse
import ast
import os
import py_compile
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_PATCH = HERE / "gateway_state_selfheal.patch"
DEFAULT_MODULE = HERE.parent / "gateway" / "gateway_state_selfheal.py"
PATCHED_FILES = ("gateway/status.py", "gateway/control_socket.py", "gateway/run_startup.py")
PATCH_MARKERS = {
    "gateway/status.py": "in_memory_runtime_status",
    "gateway/control_socket.py": "served_profiles_for_identify",
    "gateway/run_startup.py": "ensure_startup_state",
}
INSTALLED_MODULE = "gateway/gateway_state_selfheal.py"


def _syntax_check(path: Path) -> None:
    """Parse a Python file in memory. Never writes bytecode into the source tree."""
    ast.parse(path.read_bytes(), filename=str(path))


def _compile_verified(path: Path) -> None:
    """Compile to a throwaway cfile in a temp dir, so the live tree gets no .pyc."""
    with tempfile.TemporaryDirectory() as cdir:
        cfile = os.path.join(cdir, Path(path).name + "c")
        py_compile.compile(str(path), cfile=cfile, doraise=True)


def _bytecode_files(target: Path, rels) -> set[Path]:
    """Existing .pyc files a compile of these modules could have created."""
    found: set[Path] = set()
    for rel in rels:
        source = target / rel
        cache = source.parent / "__pycache__"
        if cache.is_dir():
            found.update(cache.glob(source.stem + ".*.pyc"))
            found.update(cache.glob(source.stem + ".*.pyo"))
        legacy = source.parent / (source.stem + ".pyc")
        if legacy.is_file():
            found.add(legacy)
    return found


def _remove_new_bytecode(target: Path, rels, before: set[Path]) -> list[Path]:
    """Delete any bytecode generated for these modules since the before snapshot."""
    removed: list[Path] = []
    for pyc in sorted(_bytecode_files(target, rels) - before):
        try:
            pyc.unlink()
            removed.append(pyc)
        except OSError:
            pass
    for rel in rels:
        cache = (target / rel).parent / "__pycache__"
        if cache.is_dir():
            try:
                if not any(cache.iterdir()):
                    cache.rmdir()
            except OSError:
                pass
    return removed


def _patch_cmd(target: Path, patch: Path, *, reverse: bool = False, dry_run: bool = False,
               forward: bool = False) -> list[str]:
    patch_tool = shutil.which("patch")
    if patch_tool:
        cmd = [patch_tool, "-p1", "--batch", "--no-backup-if-mismatch", "-i", str(patch)]
        if forward:
            # Without --forward, GNU patch --batch silently reverse-applies an already-applied
            # patch and reports success, which would strip the fix.
            cmd.append("--forward")
        if reverse:
            cmd.append("-R")
        if dry_run:
            cmd.append("--dry-run")
        return cmd
    cmd = ["git", "apply", "-p1", str(patch)]
    if reverse:
        cmd.append("-R")
    if dry_run:
        cmd.append("--check")
    return cmd


def _run(cmd: list[str], cwd: Path) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    # Stop git apply from walking up into an outer work tree, where it silently skips paths
    # outside the current subdirectory and still exits 0.
    env["GIT_CEILING_DIRECTORIES"] = str(cwd.resolve().parent)
    try:
        return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, env=env)
    except OSError as exc:
        # Neither patch nor git on PATH: report a clean failure instead of a traceback.
        return subprocess.CompletedProcess(cmd, 127, "", f"cannot run {cmd[0]}: {exc}")


def check(target: Path, patch: Path, module: Path) -> tuple[bool, list[str]]:
    problems: list[str] = []
    for rel in PATCHED_FILES:
        if not (target / rel).is_file():
            problems.append(f"missing {target / rel}")
    if not patch.is_file():
        problems.append(f"missing patch {patch}")
    if not module.is_file():
        problems.append(f"missing module {module}")
    if problems:
        return False, problems
    try:
        _syntax_check(module)
    except (SyntaxError, ValueError) as exc:
        problems.append(f"module does not compile: {exc}")
        return False, problems
    dry = _run(_patch_cmd(target, patch, dry_run=True, forward=True), target)
    if dry.returncode != 0:
        problems.append(f"patch does not apply cleanly: {dry.stdout}{dry.stderr}")
    return not problems, problems


def apply(target: Path, patch: Path, module: Path) -> tuple[bool, list[str]]:
    ok, problems = check(target, patch, module)
    if not ok:
        return False, problems
    messages: list[str] = []
    touched = PATCHED_FILES + (INSTALLED_MODULE,)
    before_bytecode = _bytecode_files(target, touched)
    before_rej = {target / (rel + ".rej") for rel in touched if (target / (rel + ".rej")).exists()}
    before_orig = {target / (rel + ".orig") for rel in touched if (target / (rel + ".orig")).exists()}
    with tempfile.TemporaryDirectory() as backup_dir:
        backups: list[tuple[Path, Path]] = []
        backup_root = Path(backup_dir)
        try:
            for rel in touched:
                dst = target / rel
                if dst.is_file():
                    saved = backup_root / rel
                    saved.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(dst, saved)
                    backups.append((dst, saved))
                else:
                    backups.append((dst, backup_root / (rel + ".absent")))
        except OSError as exc:
            return False, [f"backup failed, nothing changed: {exc}"]
        try:
            (target / INSTALLED_MODULE).parent.mkdir(parents=True, exist_ok=True)
            dest_module = target / INSTALLED_MODULE
            # Running the installer from inside the deployed tree means source == destination;
            # shutil.copy2 raises SameFileError there, so skip the copy.
            if module.resolve() != dest_module.resolve():
                shutil.copy2(module, dest_module)
            result = _run(_patch_cmd(target, patch, forward=True), target)
            if result.returncode != 0:
                raise RuntimeError(f"patch failed: {result.stdout}{result.stderr}")
            for rel, marker in PATCH_MARKERS.items():
                if marker not in (target / rel).read_text(encoding="utf-8"):
                    raise RuntimeError(f"patch did not change {rel} (missing {marker})")
            for rel in touched:
                _compile_verified(target / rel)
            reverse = _run(_patch_cmd(target, patch, reverse=True, dry_run=True, forward=True), target)
            if reverse.returncode != 0:
                raise RuntimeError(f"patched files do not match the patch: {reverse.stdout}{reverse.stderr}")
            messages.append(f"installed {INSTALLED_MODULE} and patched {len(PATCHED_FILES)} gateway files in {target}")
        except Exception as exc:  # roll back every touched file on any failure
            try:
                for dst, saved in backups:
                    if saved.name.endswith(".absent") and not saved.exists():
                        if dst.exists():
                            dst.unlink()
                    elif saved.exists():
                        shutil.copy2(saved, dst)
                _remove_new_bytecode(target, touched, before_bytecode)
                for rel in touched:
                    for suffix, before in ((".rej", before_rej), (".orig", before_orig)):
                        extra = target / (rel + suffix)
                        if extra.exists() and extra not in before:
                            extra.unlink()
            except Exception as rb_exc:
                return False, [f"apply failed: {exc}; rollback also failed: {rb_exc}"]
            return False, [f"apply failed, rolled back: {exc}"]
    return True, messages


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--hermes-agent",
        default=os.environ.get("HERMES_AGENT_ROOT", r"C:\hermes\payload\hermes-agent"),
        help="hermes-agent tree whose gateway/ directory is patched",
    )
    parser.add_argument("--patch", default=str(DEFAULT_PATCH))
    parser.add_argument("--module", default=str(DEFAULT_MODULE))
    parser.add_argument("--check", action="store_true", help="read-only verification, changes nothing")
    parser.add_argument(
        "--i-have-boss-ok",
        action="store_true",
        help="required for the real apply: Boss ticked the Boss OK checkbox on the PR",
    )
    args = parser.parse_args(argv)
    # Resolve before any subprocess runs with cwd=target, so a relative --patch/--module
    # path is not re-interpreted against the target tree.
    target = Path(args.hermes_agent).resolve()
    patch = Path(args.patch).resolve()
    module = Path(args.module).resolve()

    if args.check:
        ok, problems = check(target, patch, module)
        print("check ok" if ok else "check failed: " + "; ".join(problems))
        return 0 if ok else 1
    if not args.i_have_boss_ok:
        print(
            "refused: Boss has not given the OK to publish this change. "
            "Do not run the apply step until Boss ticks the Boss OK checkbox on the PR, "
            "then pass --i-have-boss-ok.",
            file=sys.stderr,
        )
        return 2
    ok, messages = apply(target, patch, module)
    for msg in messages:
        print(msg)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
