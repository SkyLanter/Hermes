"""Regression tests for the 2-minute wake event reporting path.

Covers the reported defects: events lost while a chat turn is active or during
the nudge cooldown, burst events dropped when several arrive in one poll,
quiet-hours exemptions waking on every tick forever from a stale note item,
and identical Boss messages deduped forever by content hash.
"""
from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import wake_engine as E  # noqa: E402
import wake_note as WN  # noqa: E402

PACIFIC = timezone(timedelta(hours=-8))


def pt_ts(hour, minute=0, day=25):
    return datetime(2026, 12, day, hour, minute, 0, tzinfo=PACIFIC).timestamp()


class Sink:
    def __init__(self):
        self.calls = []

    def __call__(self, prompt, meta):
        self.calls.append((prompt, meta))
        return True


def make_note(path, todos=(), background=()):
    now = datetime(2026, 12, 25, 20, 0, tzinfo=PACIFIC)
    note = WN.new_note(now)
    for t in todos:
        WN.add_todo(note, t, WN.TaskDetail(id=t.id, goal="g", updated=WN.fmt_stamp(now)))
    for b in background:
        WN.add_background_item(note, b)
    res = WN.save_note(path, note, now=now)
    assert res.ok, res.reason


def make_env(tmp):
    (tmp / "inbox").mkdir()
    (tmp / "inbox" / "old.json").write_text("{}", encoding="utf-8")
    note_path = tmp / "03-NOTES" / "HERMES-WAKE-NOTE.md"
    note_path.parent.mkdir()
    make_note(note_path)
    results = tmp / "RESULTS-FOR-HERMES.md"
    results.write_text("## W-1 done\n- ok\n", encoding="utf-8")
    cfg = {
        "interval_seconds": 300, "nudge_poll_seconds": 3600,
        "quiet_start_hour": 22, "quiet_end_hour": 7, "note_tz_offset": -8,
        "wake_note": str(note_path), "results": str(results), "inbox_dir": str(tmp / "inbox"),
        "results_dir": str(tmp), "collector_bin": "", "collector_config": "",
        "collector_timeout_s": 5,
    }
    return cfg


class EventBase(unittest.TestCase):
    def setUp(self):
        self.tmpd = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmpd.name)
        self.cfg = make_env(self.dir)
        self.note_path = Path(self.cfg["wake_note"])
        self.sink = Sink()
        self.snap = {"prs": {"count": 1}, "devices": {"devices": {"nuc": "on"}}}

    def tearDown(self):
        self.tmpd.cleanup()

    def engine(self, ts, snapshot=None):
        fn = lambda cfg: dict(snapshot if snapshot is not None else self.snap)  # noqa: E731
        return E.WakeEngine(self.sink, cfg=self.cfg, clock=lambda: ts, note_module=WN,
                            snapshot_provider=fn, state_path=str(self.dir / "s.json"))


class DeferredEventTest(EventBase):
    def test_event_blocked_by_active_turn_is_delivered_after_turn(self):
        now = [pt_ts(20, 0)]
        e = E.WakeEngine(self.sink, cfg=self.cfg, clock=lambda: now[0], note_module=WN,
                         snapshot_provider=lambda c: dict(self.snap), state_path=str(self.dir / "s.json"))
        e.poll()
        e.set_turn_active(True, now[0])
        e.nudge("handoff:late.json", "late.json")
        e.pending[-1]["kind"] = "handoff"
        now[0] += 1
        out = e.poll()
        self.assertFalse(out["fired"])
        self.assertEqual(out["suppressed"], "turn_active")
        e.set_turn_active(False)
        now[0] += 60
        out2 = e.poll()
        self.assertTrue(out2["fired"], "deferred event must fire once the turn is idle")
        self.assertIn("nudge:handoff:late.json", out2["reason"])
        self.assertEqual(len(self.sink.calls), 1)

    def test_event_blocked_by_cooldown_is_delivered_after_cooldown(self):
        self.cfg["nudge_cooldown_seconds"] = 30
        now = [pt_ts(20, 0)]
        e = E.WakeEngine(self.sink, cfg=self.cfg, clock=lambda: now[0], note_module=WN,
                         snapshot_provider=lambda c: dict(self.snap), state_path=str(self.dir / "s.json"))
        e.poll()
        e.nudge("boss_message:first", "first")
        now[0] += 1
        self.assertTrue(e.poll()["fired"])
        e.nudge("boss_message:second", "second")
        now[0] += 1
        mid = e.poll()
        self.assertFalse(mid["fired"])
        self.assertEqual(mid["suppressed"], "nudge_cooldown")
        now[0] += 40
        out = e.poll()
        self.assertTrue(out["fired"], "event blocked by cooldown must fire later")
        self.assertIn("nudge:boss_message:second", out["reason"])
        self.assertEqual(len(self.sink.calls), 2)


class BurstEventTest(EventBase):
    def test_two_handoffs_in_one_poll_are_not_dropped(self):
        now = [pt_ts(20, 0)]
        e = E.WakeEngine(self.sink, cfg=self.cfg, clock=lambda: now[0], note_module=WN,
                         snapshot_provider=lambda c: dict(self.snap), state_path=str(self.dir / "s.json"))
        e.poll()
        (self.dir / "inbox" / "a.json").write_text('{"goal": "a"}', encoding="utf-8")
        (self.dir / "inbox" / "b.json").write_text('{"goal": "b"}', encoding="utf-8")
        now[0] += 1
        first = e.poll()
        self.assertTrue(first["fired"])
        now[0] += 1
        second = e.poll()
        self.assertTrue(second["fired"], "second event of a burst must not be lost")
        reasons = [first["reason"], second["reason"]]
        self.assertTrue(any("a.json" in r for r in reasons))
        self.assertTrue(any("b.json" in r for r in reasons))
        self.assertEqual(len(self.sink.calls), 2)


class QuietExemptionRepeatTest(EventBase):
    def test_overdue_todo_exempts_quiet_hours_once_not_every_tick(self):
        tod = date(2026, 12, 25)
        make_note(self.note_path, todos=[
            WN.Todo(id="t-old", title="old overdue", priority="P1", boss_set=True,
                    boss_priority_raw="today", due="2026-12-01", status="open"),
        ])
        now = [pt_ts(23, 30)]
        e = E.WakeEngine(self.sink, cfg=self.cfg, clock=lambda: now[0], note_module=WN,
                         snapshot_provider=lambda c: dict(self.snap), state_path=str(self.dir / "s.json"))
        e.poll()
        now[0] += 300
        first = e.poll()
        self.assertTrue(first["fired"])
        self.assertIn("quiet_exemption:due_item", first["changes"])
        now[0] += 300
        second = e.poll()
        self.assertFalse(second["fired"], "unchanged overdue todo must not wake every quiet tick")
        self.assertEqual(second["suppressed"], "quiet_hours")
        self.assertEqual(len(self.sink.calls), 1)

    def test_finished_report_background_item_exempts_once_not_every_tick(self):
        make_note(self.note_path, background=[
            WN.BackgroundItem(id="bg-fin", date="2026-12-25", kind="reminder",
                              text="Finished report ready for Boss"),
        ])
        now = [pt_ts(23, 30)]
        e = E.WakeEngine(self.sink, cfg=self.cfg, clock=lambda: now[0], note_module=WN,
                         snapshot_provider=lambda c: dict(self.snap), state_path=str(self.dir / "s.json"))
        e.poll()
        now[0] += 300
        first = e.poll()
        self.assertTrue(first["fired"])
        self.assertIn("quiet_exemption:finished_report", first["changes"])
        now[0] += 300
        second = e.poll()
        self.assertFalse(second["fired"])
        self.assertEqual(second["suppressed"], "quiet_hours")
        self.assertEqual(len(self.sink.calls), 1)

    def test_quiet_exemption_dedupe_survives_restart(self):
        make_note(self.note_path, todos=[
            WN.Todo(id="t-old", title="old overdue", priority="P1", boss_set=True,
                    boss_priority_raw="today", due="2026-12-01", status="open"),
        ])
        now = [pt_ts(23, 30)]
        state = str(self.dir / "s.json")
        e = E.WakeEngine(self.sink, cfg=self.cfg, clock=lambda: now[0], note_module=WN,
                         snapshot_provider=lambda c: dict(self.snap), state_path=state)
        e.poll()
        now[0] += 300
        self.assertTrue(e.poll()["fired"])
        now[0] += 300
        e2 = E.WakeEngine(self.sink, cfg=self.cfg, clock=lambda: now[0], note_module=WN,
                          snapshot_provider=lambda c: dict(self.snap), state_path=state)
        out = e2.poll()
        self.assertFalse(out["fired"], "already reported quiet exemption must stay reported after restart")
        self.assertEqual(out["suppressed"], "quiet_hours")
        self.assertEqual(len(self.sink.calls), 1)

    def test_a_new_quiet_exemption_still_wakes(self):
        make_note(self.note_path, todos=[
            WN.Todo(id="t-old", title="old overdue", priority="P1", boss_set=True,
                    boss_priority_raw="today", due="2026-12-01", status="open"),
        ])
        now = [pt_ts(23, 30)]
        e = E.WakeEngine(self.sink, cfg=self.cfg, clock=lambda: now[0], note_module=WN,
                         snapshot_provider=lambda c: dict(self.snap), state_path=str(self.dir / "s.json"))
        e.poll()
        now[0] += 300
        self.assertTrue(e.poll()["fired"])
        now[0] += 300
        self.assertFalse(e.poll()["fired"])
        # a different due item appears: it gets its own single exempt wake
        note = WN.load_note(self.note_path, now=datetime(2026, 12, 25, 23, 40, tzinfo=PACIFIC)).note
        WN.add_todo(note, WN.Todo(id="t-new", title="new overdue", priority="P1", boss_set=True,
                                  boss_priority_raw="today", due="2026-12-20", status="open"),
                    WN.TaskDetail(id="t-new", goal="g", updated=WN.fmt_stamp(datetime(2026, 12, 25, 23, 40, tzinfo=PACIFIC))))
        WN.save_note(self.note_path, note, now=datetime(2026, 12, 25, 23, 40, tzinfo=PACIFIC))
        e.last_note_hash = e.notes.note_hash(e.notes.read(now[0])[0])
        now[0] += 300
        third = e.poll()
        self.assertTrue(third["fired"])
        self.assertIn("quiet_exemption:due_item", third["changes"])
        self.assertEqual(len(self.sink.calls), 2)


class BossMessageEventIdTest(unittest.TestCase):
    def load_plugin(self):
        spec = importlib.util.spec_from_file_location("hermes_wake_pkg_evt", ROOT / "__init__.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def test_same_text_within_window_dedupes(self):
        W = self.load_plugin()
        recent = {}
        a = W._msg_event_id("todo", now=1000.0, recent=recent)
        b = W._msg_event_id("todo", now=1002.0, recent=recent)
        self.assertEqual(a, b, "both hooks for one message must share the event id")

    def test_same_text_later_is_a_new_event(self):
        W = self.load_plugin()
        recent = {}
        a = W._msg_event_id("todo", now=1000.0, recent=recent)
        b = W._msg_event_id("todo", now=1100.0, recent=recent)
        self.assertNotEqual(a, b, "repeating the same word later is a new Boss message")
        c = W._msg_event_id("subs", now=1101.0, recent=recent)
        self.assertNotEqual(b, c)


if __name__ == "__main__":
    unittest.main()