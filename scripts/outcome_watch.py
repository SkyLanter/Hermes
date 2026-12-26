#!/usr/bin/env python3
"""Local no-model outcome watch (approve-once drift-checking goals).

Staged item for PR #3 (repo SkyLanter/Hermes). Adapted from OMH 7.0.0
outcome_card.py / open_goals.py. Staged only: the live target is
C:/hermes/home/scripts/outcome_watch.py when Boss allows it.

A goal is approved once. The approval is bound to a fingerprint of metric,
target, direction (most), keep, folder and budget. If any of those change, the
watch stops and marks needs_approval until Boss says yes again. An approved
goal is checked by running its read-only metric command (no model), and two
consecutive out-of-range looks open one fix row in Boss's vault queue. No chat
output, no worker start, no live change by itself.

Stdlib only. Usage:
  outcome_watch.py                     run one look over the registry (silent)
  outcome_watch.py run                 same
  outcome_watch.py fingerprint FILE|-  print the approve-once fingerprint

Exit codes: 0 ok, 1 registry unreadable, 2 usage error.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import time
from datetime import datetime, timedelta, tzinfo
from pathlib import Path

BOUND_KEYS = ("metric", "target", "most", "keep", "folder", "budget")
NUMBER_RE = re.compile(r"[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?")
DEFAULT_HOME = r"C:\hermes\home"
DEFAULT_VAULT = r"C:\Users\skyla\Documents\HermesVault"


class PacificFallback(tzinfo):
    """US Pacific without tzdata: UTC-8 standard, UTC-7 from 2nd Sunday of March 10:00 UTC
    (02:00 PST) to 1st Sunday of November 09:00 UTC (02:00 PDT). Boundaries are compared in
    UTC, never in naive local time."""

    @staticmethod
    def _dst_utc(utc_naive):
        def nth_sunday(month, n):
            first = datetime(utc_naive.year, month, 1)
            off = (6 - first.weekday()) % 7
            return first.replace(day=1 + off + 7 * (n - 1))
        start = nth_sunday(3, 2).replace(hour=10)
        end = nth_sunday(11, 1).replace(hour=9)
        return start <= utc_naive < end

    def fromutc(self, dt):
        utc_naive = dt.replace(tzinfo=None)
        off = -7 if self._dst_utc(utc_naive) else -8
        return (utc_naive + timedelta(hours=off)).replace(tzinfo=self)

    def utcoffset(self, dt):
        if dt is None:
            return None
        wall = dt.replace(tzinfo=None)
        for off in (-7, -8):
            if (-7 if self._dst_utc(wall - timedelta(hours=off)) else -8) == off:
                return timedelta(hours=off)
        return timedelta(hours=-8)

    def dst(self, dt):
        if dt is None:
            return None
        return timedelta(hours=1) if self.utcoffset(dt) == timedelta(hours=-7) else timedelta(0)

    def tzname(self, dt):
        if dt is not None and self.utcoffset(dt) == timedelta(hours=-7):
            return "PDT"
        return "PST"


try:
    from zoneinfo import ZoneInfo
    PT = ZoneInfo("America/Los_Angeles")
except Exception:  # Windows without the tzdata package: US Pacific DST rules
    PT = PacificFallback()


def now_pt() -> str:
    return datetime.now(PT).strftime("%Y-%m-%d %H:%M PT")


def paths() -> dict:
    """Live paths by default; env overrides exist so tests never touch live files."""
    home = Path(os.environ.get("OUTCOME_WATCH_HOME") or DEFAULT_HOME)
    vault = Path(os.environ.get("OUTCOME_WATCH_VAULT") or DEFAULT_VAULT)
    return {
        "registry": Path(os.environ.get("OUTCOME_WATCH_REGISTRY") or vault / "06-SYSTEM" / "watched-outcomes.json"),
        "queue": Path(os.environ.get("OUTCOME_WATCH_QUEUE") or vault / "Hermes" / "BOSS-QUEUE.md"),
        "daily_dir": Path(os.environ.get("OUTCOME_WATCH_DAILY_DIR") or vault / "01-DAILY"),
        "log": Path(os.environ.get("OUTCOME_WATCH_LOG") or home / "cache" / "scratch" / "outcome-watch.log"),
    }


def _bound(goal: dict) -> dict:
    """The terms the single approve-once yes covers, in canonical form."""
    target = goal.get("target")
    budget = goal.get("budget", 0)
    try:
        target = float(target)
    except (TypeError, ValueError):
        pass
    try:
        budget = float(budget)
    except (TypeError, ValueError):
        pass
    return {
        "metric": str(goal.get("metric") or ""),
        "target": target,
        "most": bool(goal.get("most")),
        "keep": bool(goal.get("keep")),
        "folder": str(goal.get("folder") or ""),
        "budget": budget,
    }


def fingerprint(goal: dict) -> str:
    """16 hex chars over the approved terms; changing any of them breaks the yes."""
    body = json.dumps(_bound(goal), sort_keys=True)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]


def log(log_path: Path, line: str) -> None:
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(f"{now_pt()} {line}\n")
    except OSError:
        pass


def split_command(line: str) -> list:
    """Split one command line into argv. POSIX quoting rules everywhere, but on Windows a
    backslash is a path separator, not an escape: backslashes are kept as they are."""
    text = str(line or "")
    if os.name == "nt" and "\\" in text:
        sentinel = "\x00"
        return [p.replace(sentinel, "\\") for p in shlex.split(text.replace("\\", sentinel))]
    return shlex.split(text)


def one_line(text, limit: int = 200) -> str:
    """One safe queue line: newlines, tabs and control characters become single spaces."""
    s = re.sub(r"[\r\n\t\x00-\x1f\x7f]+", " ", str(text or ""))
    return " ".join(s.split())[:limit]


def measure(goal: dict) -> float:
    """Run the approved read-only check command once; the bare number is the last line."""
    metric = str(goal.get("metric") or "").strip()
    if not metric:
        raise RuntimeError("no metric")
    folder_text = str(goal.get("folder") or "").strip()
    if not folder_text:
        raise RuntimeError("no folder")
    folder = Path(folder_text)
    if not folder.is_dir():
        raise RuntimeError(f"folder missing: {folder_text}")
    argv = split_command(metric)
    if not argv:
        raise RuntimeError("no metric")
    try:
        timeout = int(goal.get("timeout_s", 600))
    except (TypeError, ValueError):
        timeout = 600
    run = subprocess.run(
        argv,
        cwd=str(folder),
        capture_output=True,
        text=True,
        timeout=timeout,
        stdin=subprocess.DEVNULL,
    )
    if run.returncode != 0:
        raise RuntimeError(f"check exit {run.returncode}")
    last = next((ln.strip() for ln in reversed((run.stdout or "").splitlines()) if ln.strip()), "")
    if not last:
        raise RuntimeError("check printed no number")
    if not NUMBER_RE.fullmatch(last):
        raise RuntimeError("check printed not a number")
    return float(last.replace(",", ""))


def is_drift(goal: dict, value: float) -> bool:
    """most=True means at most target (value above target drifts); otherwise at least target."""
    target = float(goal["target"])
    return value > target if goal.get("most") else value < target


def append_row(queue_path: Path, row: str) -> None:
    """Append one row without editing, truncating or gluing onto existing rows."""
    queue_path.parent.mkdir(parents=True, exist_ok=True)
    lead = ""
    if queue_path.exists():
        try:
            old = queue_path.read_bytes()
        except OSError:
            old = b""
        if old and not old.endswith(b"\n"):
            lead = "\n"
    with queue_path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(lead + row)


def open_fix(goal: dict, value: float, queue_path: Path, gid: str = "") -> str:
    gid = gid or str(goal.get("id") or "?")
    ref = f"outcome-watch-{gid}"
    direction = "<=" if goal.get("most") else ">="
    keep = "; keep it there" if goal.get("keep") else ""
    title = one_line(goal.get("goal") or gid)
    row = (
        f"- [ ] {ref}: {title} (check `{one_line(goal['metric'])}` gives {value:g}; approved target "
        f"{direction} {float(goal['target']):g}{keep}; folder `{one_line(goal['folder'])}`). "
        f"Open one fix job through the normal handoff path. Do not change what is measured.\n"
    )
    append_row(queue_path, row)
    return ref


def note_daily(daily_dir: Path, line: str) -> None:
    day = datetime.now(PT).strftime("%Y-%m-%d")
    daily = daily_dir / f"{day}.md"
    daily_dir.mkdir(parents=True, exist_ok=True)
    lead = ""
    if daily.exists():
        try:
            if daily.stat().st_size > 0:
                lead = "\n"
        except OSError:
            pass
    with daily.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(f"{lead}- {line}\n")


def acquire_lock(registry_path: Path, wait_s: float = 30.0, stale_s: float = 600.0):
    """One watcher at a time: an exclusive lock file next to the registry. A lock older than
    stale_s is treated as left by a crashed run and taken over. Returns the lock path or None."""
    lock = registry_path.with_name(registry_path.name + ".lock")
    end = time.monotonic() + wait_s
    while True:
        try:
            fd = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            try:
                os.write(fd, str(os.getpid()).encode("ascii"))
            finally:
                os.close(fd)
            return lock
        except FileExistsError:
            try:
                age = time.time() - lock.stat().st_mtime
            except OSError:
                continue
            if age > stale_s:
                try:
                    lock.unlink()
                except OSError:
                    pass
                continue
            if time.monotonic() >= end:
                return None
            time.sleep(0.2)
        except OSError:
            return None


def run(paths_: dict) -> int:
    registry_path = paths_["registry"]
    if not registry_path.exists():
        log(paths_["log"], "registry missing, nothing to watch")
        return 0
    lock = acquire_lock(registry_path)
    if lock is None:
        log(paths_["log"], "another run holds the lock, skipped")
        return 1
    try:
        return _run_locked(paths_)
    finally:
        try:
            lock.unlink()
        except OSError:
            pass


def _run_locked(paths_: dict) -> int:
    registry_path = paths_["registry"]
    try:
        goals = json.loads(registry_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        log(paths_["log"], f"registry unreadable: {error}")
        return 1
    if not isinstance(goals, list):
        log(paths_["log"], "registry is not a list")
        return 1
    changed = False
    for goal in goals:
        if not isinstance(goal, dict):
            continue
        gid = str(goal.get("id") or "").strip()
        if not gid:
            log(paths_["log"], "skipped entry with no id")
            continue
        before = json.dumps(goal, sort_keys=True)
        if goal.get("approved") is not True or str(goal.get("approval") or "") != fingerprint(goal):
            goal["needs_approval"] = True
            if json.dumps(goal, sort_keys=True) != before:
                changed = True
            log(paths_["log"], f"{gid}: needs approval, skipped")
            continue
        goal["needs_approval"] = False
        try:
            try:
                float(goal.get("target"))
            except (TypeError, ValueError):
                raise RuntimeError("bad target")
            value = measure(goal)
        except Exception as error:
            goal["last_error"] = str(error)
            goal["drift_streak"] = 0
            goal["last_check"] = now_pt()
            changed = True
            log(paths_["log"], f"{gid}: {error}")
            continue
        drift = is_drift(goal, value)
        goal["last_value"] = value
        goal["last_check"] = now_pt()
        goal["last_error"] = ""
        try:
            streak = int(goal.get("drift_streak", 0) or 0)
        except (TypeError, ValueError):
            streak = 0
        goal["drift_streak"] = streak + 1 if drift else 0
        if drift and goal["drift_streak"] >= 2 and not goal.get("fix_ref"):
            ref = open_fix(goal, value, paths_["queue"], gid)
            goal["fix_ref"] = ref
            note_daily(
                paths_["daily_dir"],
                f"Watched outcome {gid} drifted (value {value:g}); fix row {ref} queued locally.",
            )
            log(paths_["log"], f"{gid}: drift confirmed, opened {ref}")
        elif not drift and goal.get("fix_ref"):
            log(paths_["log"], f"{gid}: back in range, existing fix ref kept {goal['fix_ref']}")
        elif not drift:
            log(paths_["log"], f"{gid}: in range value {value:g}")
        else:
            log(paths_["log"], f"{gid}: drift value {value:g} streak {goal['drift_streak']}")
        changed = True
    if changed:
        tmp = registry_path.with_name(registry_path.name + ".tmp")
        tmp.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(goals, indent=2) + "\n", encoding="utf-8", newline="\n")
        os.replace(tmp, registry_path)
    return 0


def main(argv: list) -> int:
    if len(argv) >= 2 and argv[1] == "fingerprint":
        src = argv[2] if len(argv) > 2 else "-"
        try:
            text = sys.stdin.read() if src == "-" else Path(src).read_text(encoding="utf-8")
            goal = json.loads(text)
        except (OSError, ValueError) as error:
            print(f"fingerprint failed: {error}", file=sys.stderr)
            return 2
        if isinstance(goal, list):
            for item in goal:
                if isinstance(item, dict):
                    print(f"{item.get('id', '?')}\t{fingerprint(item)}")
            return 0
        if isinstance(goal, dict):
            print(fingerprint(goal))
            return 0
        print("fingerprint needs a goal object or a list", file=sys.stderr)
        return 2
    if len(argv) >= 2 and argv[1] != "run":
        print("usage: outcome_watch.py [run | fingerprint <file|->]", file=sys.stderr)
        return 2
    return run(paths())


if __name__ == "__main__":
    sys.exit(main(sys.argv))
