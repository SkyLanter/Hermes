"""Tests for wake note section preservation and wake scan acting on state changes."""
from __future__ import annotations

import sys
import tempfile
import unittest
from unittest import mock
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import wake_engine as E  # noqa: E402
import wake_note as WN  # noqa: E402

PACIFIC = timezone(timedelta(hours=-8))


def pt_ts(hour, minute=0, day=26):
    return datetime(2026, 12, day, hour, minute, 0, tzinfo=PACIFIC).timestamp()


NOTE_TEXT = """---
schema: hermes-wake/1
updated: 2026-12-26 09:00:00 PT
updated_by: hermes
session_id: null
---

## Priority Todos
- [ ] t-001 [P1] [boss:today] check wake plugin (due 2026-12-26)
- [ ] t-002 [P2] keep sections

## Task Details
### t-001 check wake plugin
- goal: stage the plugin
- steps: run tests
- done_when: tests pass

### t-002 keep sections
- goal: never wipe sections
- steps: wake

## Background Info
- bg-001 2026-12-26 fyi watcher cron healthy
- bg-002 2026-12-26 fyi Boss wants plain words

## Last Session Notes
### 2026-12-26 08:40 PT (session s-1)
- did: read contract
"""


def parse_bodies(text):
    out = {}
    cur = None
    for ln in text.replace("\r\n", "\n").splitlines():
        if ln.startswith("## "):
            cur = ln[3:].strip()
            out[cur] = []
        elif cur is not None:
            out[cur].append(ln)
    for k in out:
        while out[k] and not out[k][-1].strip():
            out[k].pop()
    return out


class Sink:
    def __init__(self, on_call=None):
        self.calls = []
        self.on_call = on_call

    def __call__(self, prompt, meta):
        self.calls.append((prompt, meta))
        if self.on_call:
            self.on_call()
        return True


class Base(unittest.TestCase):
    def setUp(self):
        self.tmpd = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmpd.name)
        (self.dir / "inbox").mkdir()
        (self.dir / "inbox" / "old.json").write_text("{}", encoding="utf-8")
        self.note_path = self.dir / "HERMES-WAKE-NOTE.md"
        self.note_path.write_text(NOTE_TEXT, encoding="utf-8")
        self.results = self.dir / "RESULTS-FOR-HERMES.md"
        self.results.write_text("## W-9 job\n- state: running\n", encoding="utf-8")
        self.jobs_dir = self.dir / "jobs"
        self.jobs_dir.mkdir()
        self.job_a = self.jobs_dir / "job-a"
        self.job_a.mkdir()
        (self.job_a / "status.json").write_text('{"id": "job-a", "state": "queued"}', encoding="utf-8")
        self.cfg = {
            "interval_seconds": 300, "nudge_poll_seconds": 3600,
            "quiet_start_hour": 22, "quiet_end_hour": 7, "note_tz_offset": -8,
            "wake_note": str(self.note_path), "results": str(self.results),
            "inbox_dir": str(self.dir / "inbox"), "results_dir": str(self.jobs_dir),
            "jobs_dir": str(self.jobs_dir),
            "watcher_state": "", "to_hermes": "", "goals": "", "device_status": "",
            "router_heartbeat": "", "cron_jobs": "", "jobs_md": "", "fleet_md": "",
            "limits_claude": "", "limits_opencode": "", "collector_bin": "",
            "collector_config": "", "collector_timeout_s": 5,
        }
        self.snap = {"prs": {"count": 1, "items": ["#12d"]}, "devices": {"devices": {"nuc": "on"}},
                     "wake_note": {"present": True}}

    def tearDown(self):
        self.tmpd.cleanup()

    def engine(self, sink, now):
        return E.WakeEngine(sink, cfg=self.cfg, clock=lambda: now[0], note_module=WN,
                            snapshot_provider=lambda c: dict(self.snap),
                            state_path=str(self.dir / "state" / "wake-state.json"))


class SectionPreservationTest(Base):
    def test_all_three_sections_survive_an_update(self):
        # note carries extra preamble text and an extra section: a wake write must keep everything
        before = parse_bodies(self.note_path.read_text(encoding="utf-8"))
        now = pt_ts(20, 0)
        sink = Sink()
        e = self.engine(sink, [now])
        e.poll()  # prime
        (self.dir / "inbox" / "handoff-9.json").write_text('{"goal": "x"}', encoding="utf-8")
        out = e.poll()
        self.assertTrue(out["fired"])
        after = parse_bodies(self.note_path.read_text(encoding="utf-8"))
        for sec in ("Priority Todos", "Task Details", "Background Info"):
            self.assertIn(sec, after)
            self.assertEqual(before[sec], after[sec], sec + " changed on wake write")

    def test_free_text_note_preamble_and_extra_section_survive_wake(self):
        text = ("# My wake note\nOwner notes at the top.\n\n" + NOTE_TEXT.split("---\n\n", 1)[-1]
                + "\n## Scratch Pad\nkeep this unknown section\n")
        self.note_path.write_text(text, encoding="utf-8")
        now = pt_ts(20, 0)
        e = self.engine(Sink(), [now])
        e.poll()
        (self.dir / "inbox" / "handoff-10.json").write_text('{"goal": "x"}', encoding="utf-8")
        self.assertTrue(e.poll()["fired"])
        out = self.note_path.read_text(encoding="utf-8")
        before = parse_bodies(text)
        after = parse_bodies(out)
        for sec in ("Priority Todos", "Task Details", "Background Info", "Scratch Pad"):
            self.assertEqual(before[sec], after.get(sec), sec + " changed on wake write")
        self.assertIn("Owner notes at the top.", out)

    def test_all_three_sections_survive_unreadable_note(self):
        raw = b"\xff\xfe## Priority Todos\n- [ ] t-001 keep me\n## Task Details\n### t-001\n- goal: x\n## Background Info\n- bg-1 fyi keep\n"
        self.note_path.write_bytes(raw)
        now = pt_ts(20, 0)
        e = self.engine(Sink(), [now])
        e.poll()
        (self.dir / "inbox" / "handoff-11.json").write_text('{"goal": "x"}', encoding="utf-8")
        e.poll()
        self.assertEqual(self.note_path.read_bytes(), raw, "existing unreadable note bytes were overwritten")

    def test_mid_wake_disk_edits_to_all_three_sections_are_not_wiped(self):
        now = pt_ts(20, 0)
        edited = {"Priority Todos": "- [ ] t-900 [P1] added during the wake",
                  "Task Details": "### t-900 added during the wake\n- goal: survive",
                  "Background Info": "- bg-900 2026-12-26 fyi added during the wake"}

        def edit_disk():
            bodies = parse_bodies(self.note_path.read_text(encoding="utf-8"))
            for sec, line in edited.items():
                bodies[sec] = bodies[sec] + [line]
            out = []
            for sec in ("Priority Todos", "Task Details", "Background Info", "Last Session Notes"):
                out.append("## " + sec)
                out.extend(bodies.get(sec, []))
                out.append("")
            self.note_path.write_text("\n".join(out), encoding="utf-8")

        sink = Sink(on_call=edit_disk)
        e = self.engine(sink, [now])
        e.poll()
        (self.dir / "inbox" / "handoff-12.json").write_text('{"goal": "x"}', encoding="utf-8")
        self.assertTrue(e.poll()["fired"])
        after = parse_bodies(self.note_path.read_text(encoding="utf-8"))
        for sec, line in edited.items():
            for want in line.split("\n"):
                self.assertIn(want, after[sec], sec + " disk edit was lost on wake write")


class ScanActionTest(Base):
    def test_state_only_change_in_results_section_calls_sink(self):
        now = pt_ts(20, 0)
        sink = Sink()
        e = self.engine(sink, [now])
        e.poll()
        self.assertEqual(e.sink_calls, 0)
        self.results.write_text("## W-9 job\n- state: blocked\n", encoding="utf-8")
        # same-size rewrite in the same timestamp tick: bump mtime so the (mtime_ns, size)
        # results cache sees the change, as it does for any real edit on a later tick
        import os as _os
        st = _os.stat(self.results)
        _os.utime(self.results, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
        now += 1
        out = e.poll()
        self.assertIsNotNone(out)
        self.assertTrue(out["fired"], "state-only change did not fire a wake")
        self.assertEqual(e.sink_calls, 1)
        self.assertEqual(len(sink.calls), 1)
        self.assertTrue(sink.calls[0][0].startswith("[WAKE "))

    def test_jobdir_state_change_calls_sink(self):
        now = pt_ts(20, 0)
        sink = Sink()
        e = self.engine(sink, [now])
        e.poll()
        (self.job_a / "status.json").write_text('{"id": "job-a", "state": "blocked"}', encoding="utf-8")
        now += 1
        out = e.poll()
        self.assertIsNotNone(out)
        self.assertTrue(out["fired"], "jobdir state change did not fire a wake")
        self.assertEqual(e.sink_calls, 1)


    def test_jobdir_loops_change_calls_sink(self):
        # F1-2: the docstring promises state/loops changes; both fields are compared now.
        now = pt_ts(20, 0)
        sink = Sink()
        e = self.engine(sink, [now])
        e.poll()
        (self.job_a / "status.json").write_text('{"id": "job-a", "state": "queued", "loops": 2, "loops_total": 5}', encoding="utf-8")
        now += 1
        out = e.poll()
        self.assertIsNotNone(out)
        self.assertTrue(out["fired"], "jobdir loops change did not fire a wake")
        self.assertEqual(e.sink_calls, 1)
        self.assertIn("loops", sink.calls[0][1]["changes"][0])


    def test_jobdir_failed_read_is_not_cached_and_next_poll_fires(self):
        # Opus 5.6 review: a transient unreadable status.json must not cache an empty entry forever.
        now = pt_ts(20, 0)
        sink = Sink()
        e = self.engine(sink, [now])
        e.poll()
        st = self.job_a / "status.json"
        st.write_text('{"id": "job-a", "state": "failed"}', encoding="utf-8")
        orig = Path.read_text
        fail = {"on": True}

        def flaky(self_path, *a, **k):
            if fail["on"] and self_path == st:
                fail["on"] = False
                raise OSError("sharing violation")
            return orig(self_path, *a, **k)

        with mock.patch.object(Path, "read_text", flaky):
            now += 1
            e.poll()  # read fails; previous baseline kept, nothing cached
        now += 1
        out = e.poll()  # same signature, read now succeeds -> state change fires
        self.assertIsNotNone(out)
        self.assertTrue(out["fired"], "state change after a transient read failure did not fire")
        self.assertEqual(e.sink_calls, 1)

if __name__ == "__main__":
    unittest.main()
