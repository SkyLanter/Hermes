#!/usr/bin/env python3
"""add_lesson.py - append 1-3 validated lesson lines to the curator inbox.

Usage:
  python add_lesson.py --job-id JOB --kind KIND --source job|review|boss \
      --lesson "text" [--lesson "text" ...] [--skill-hint NAME]
      [--inbox DIR] [--ts ISO] [--dry-run]

Each line is one JSON object:
  {"ts","job_id","kind","source","lesson","skill_hint"}
written to <inbox>\\<job_id>.jsonl (default inbox C:\\AI\\shared\\hermes-tuning\\b\\lessons-inbox).
Rules enforced here (exit 2 on the first bad line, nothing written):
  * 1 to 3 --lesson values per call
  * lesson: non-empty, <= 300 chars, single line
  * source: job | review | boss
  * job_id, kind: non-empty; skill_hint: optional (may be "")
  * ts: ISO 8601 (default now, local timezone)
Exit 0 on write, 2 on validation error.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path

DEFAULT_INBOX = Path(r"C:\AI\shared\hermes-tuning\b\lessons-inbox")
MAX_LESSON_CHARS = 300
SOURCES = {"job", "review", "boss"}
JOB_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$")


def validate(job_id: str, kind: str, source: str, lessons: list[str], skill_hint: str, ts: str) -> list[str]:
    errs: list[str] = []
    if not job_id or not JOB_ID_RE.match(job_id):
        errs.append("job_id must be 1-81 chars of letters, digits, . _ -")
    if not kind or not kind.strip():
        errs.append("kind is required (e.g. game-build, review, guard-test, job)")
    if source not in SOURCES:
        errs.append(f"source must be one of {sorted(SOURCES)}")
    if not lessons:
        errs.append("at least one --lesson is required")
    if len(lessons) > 3:
        errs.append(f"at most 3 lessons per call (got {len(lessons)})")
    for i, l in enumerate(lessons, 1):
        s = l.strip()
        if not s:
            errs.append(f"lesson {i} is empty")
            continue
        if len(s) > MAX_LESSON_CHARS:
            errs.append(f"lesson {i} is {len(s)} chars > {MAX_LESSON_CHARS}")
        if "\n" in s or "\r" in s:
            errs.append(f"lesson {i} must be one line")
    if skill_hint and ("\n" in skill_hint or "\r" in skill_hint or len(skill_hint) > 80):
        errs.append("skill_hint must be a short single-line name (<= 80 chars) or empty")
    try:
        datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        errs.append("ts must be ISO 8601")
    return errs


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Append 1-3 lesson lines for a job to the curator inbox.")
    ap.add_argument("--job-id", required=True)
    ap.add_argument("--kind", required=True)
    ap.add_argument("--source", required=True, help="job | review | boss")
    ap.add_argument("--lesson", action="append", default=[], help="lesson text (repeat up to 3 times)")
    ap.add_argument("--skill-hint", default="", help="owning skill name or topic hint (optional)")
    ap.add_argument("--inbox", default=str(DEFAULT_INBOX))
    ap.add_argument("--ts", default="")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    ts = a.ts or datetime.now().astimezone().isoformat(timespec="seconds")
    lessons = [l.strip() for l in a.lesson]
    errs = validate(a.job_id, a.kind, a.source, lessons, a.skill_hint.strip(), ts)
    if errs:
        for e in errs:
            print(f"add_lesson: {e}")
        return 2
    lines = []
    for l in lessons:
        obj = {"ts": ts, "job_id": a.job_id, "kind": a.kind.strip(), "source": a.source,
               "lesson": l, "skill_hint": a.skill_hint.strip()}
        lines.append(json.dumps(obj, ensure_ascii=False))
    if a.dry_run:
        print("\n".join(lines))
        return 0
    inbox = Path(a.inbox)
    inbox.mkdir(parents=True, exist_ok=True)
    f = inbox / f"{a.job_id}.jsonl"
    with open(f, "a", encoding="utf-8", newline="\n") as fh:
        for l in lines:
            fh.write(l + "\n")
    print(f"add_lesson: appended {len(lines)} lesson(s) to {f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
