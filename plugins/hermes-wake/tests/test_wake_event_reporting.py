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

    def eng(self, now, snap=None, sink=None, state=None):
        sn = self.snap if snap is None else snap
        return E.WakeEngine(sink or self.sink, cfg=self.cfg, clock=lambda: now[0], note_module=WN,
                            snapshot_provider=lambda c: dict(sn),
                            state_path=state or str(self.dir / "s.json"))


class DeferredEventTest(EventBase):
    def test_event_blocked_by_active_turn_is_delivered_after_turn(self):
        now = [pt_ts(20, 0)]
        e = self.eng(now)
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
        self.assertTrue(out2["fired"])
        self.assertIn("nudge:handoff:late.json", out2["reason"])
        self.assertEqual(len(self.sink.calls), 1)

    def test_direct_and_boss_message_nudges_during_active_turn_are_consumed(self):
        now = [pt_ts(20, 0)]
        e = self.eng(now)
        e.poll()
        e.set_turn_active(True, now[0])
        e.nudge("direct:x", "x")
        self.assertEqual(e.pending[-1]["kind"], "direct")
        e.nudge("boss_message:x", "x")
        e.pending[-1]["kind"] = "boss_message"
        e.nudge("timer:1", "1")
        e.pending[-1]["kind"] = "timer"
        now[0] += 1
        out = e.poll()
        self.assertFalse(out["fired"])
        self.assertEqual(out["suppressed"], "turn_active")
        self.assertEqual(e.pending, [])
        e.set_turn_active(False)
        now[0] += 60
        again = e.poll()
        self.assertFalse(again is not None and again.get("fired"),
                         "consumed direct/boss_message/timer nudge must not fire after the turn")
        self.assertEqual(len(self.sink.calls), 0)

    def test_failed_nudge_delivery_is_retried_and_not_marked_seen(self):
        good = Sink()
        state = {"fail": True}

        def flaky_sink(prompt, meta):
            if state["fail"]:
                return False
            return good(prompt, meta)

        now = [pt_ts(20, 0)]
        e = self.eng(now, sink=flaky_sink)
        e.poll()
        e.nudge("handoff:fail.json", "fail.json")
        e.pending[-1]["kind"] = "handoff"
        now[0] += 1
        failed = e.poll()
        self.assertFalse(failed["fired"])
        self.assertEqual(failed.get("suppressed"), "delivery_failed")
        self.assertFalse(e.guard.is_seen("handoff:fail.json"),
                         "failed delivery must not mark the event seen")
        self.assertEqual(e.pending[0]["id"], "handoff:fail.json")
        state["fail"] = False
        now[0] += 900
        retry = e.poll()
        self.assertTrue(retry["fired"])
        self.assertIn("handoff:fail.json", retry["reason"])
        self.assertEqual(len(good.calls), 1)

    def test_deferred_log_stays_bounded(self):
        now = [pt_ts(20, 0)]
        e = self.eng(now)
        e.poll()
        e.nudge("handoff:dup2.json", "dup2.json")
        now[0] += 1
        self.assertTrue(e.poll()["fired"])
        e._deferred_logged = {("old:%d" % i, "duplicate_event") for i in range(512)}
        e.nudge("handoff:dup2.json", "dup2.json")
        now[0] += 1
        e.poll()
        self.assertLessEqual(len(e._deferred_logged), 512)
        self.assertIn(("handoff:dup2.json", "duplicate_event"), e._deferred_logged)

    def test_reemitted_duplicate_event_logs_history_once(self):
        now = [pt_ts(20, 0)]
        e = self.eng(now)
        e.poll()
        e.nudge("handoff:dup.json", "dup.json")
        now[0] += 1
        self.assertTrue(e.poll()["fired"])
        for _ in range(3):
            e.nudge("handoff:dup.json", "dup.json")
            now[0] += 1
            e.poll()
        dups = [h for h in e.history if h.get("suppressed") == "duplicate_event"]
        self.assertEqual(len(dups), 1)

    def test_event_blocked_by_cooldown_is_delivered_after_cooldown(self):
        self.cfg["nudge_cooldown_seconds"] = 30
        now = [pt_ts(20, 0)]
        e = self.eng(now)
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
        self.assertTrue(out["fired"])
        self.assertIn("nudge:boss_message:second", out["reason"])
        self.assertEqual(len(self.sink.calls), 2)


class BurstEventTest(EventBase):
    def test_two_handoffs_in_one_poll_are_not_dropped(self):
        now = [pt_ts(20, 0)]
        e = self.eng(now)
        e.poll()
        (self.dir / "inbox" / "a.json").write_text('{"goal": "a"}', encoding="utf-8")
        (self.dir / "inbox" / "b.json").write_text('{"goal": "b"}', encoding="utf-8")
        now[0] += 1
        first = e.poll()
        self.assertTrue(first["fired"])
        now[0] += 1
        second = e.poll()
        self.assertTrue(second["fired"])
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
        e = self.eng(now)
        e.poll()
        now[0] += 300
        first = e.poll()
        self.assertTrue(first["fired"])
        self.assertIn("quiet_exemption:due_item", first["changes"])
        now[0] += 300
        second = e.poll()
        self.assertFalse(second["fired"])
        self.assertEqual(second["suppressed"], "quiet_hours")
        self.assertEqual(len(self.sink.calls), 1)

    def test_finished_report_background_item_exempts_once_not_every_tick(self):
        make_note(self.note_path, background=[
            WN.BackgroundItem(id="bg-fin", date="2026-12-25", kind="reminder",
                              text="Finished report ready for Boss"),
        ])
        now = [pt_ts(23, 30)]
        e = self.eng(now)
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
        # Main re-primes every new process (first poll is baseline), so disable restart
        # announce here and poll through the baseline to isolate the exemption key.
        cfg2 = dict(self.cfg, restart_announce=False)
        e2 = E.WakeEngine(self.sink, cfg=cfg2, clock=lambda: now[0], note_module=WN,
                          snapshot_provider=lambda c: dict(self.snap), state_path=state)
        baseline = e2.poll()
        self.assertFalse(baseline["fired"])
        self.assertEqual(baseline["suppressed"], "baseline")
        now[0] += 300
        out = e2.poll()
        self.assertFalse(out["fired"])
        self.assertEqual(out["suppressed"], "quiet_hours")
        self.assertEqual(len(self.sink.calls), 1)

    def test_a_new_quiet_exemption_still_wakes(self):
        make_note(self.note_path, todos=[
            WN.Todo(id="t-old", title="old overdue", priority="P1", boss_set=True,
                    boss_priority_raw="today", due="2026-12-01", status="open"),
        ])
        now = [pt_ts(23, 30)]
        e = self.eng(now)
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

    def test_changed_finished_report_item_wakes_once_then_quiet(self):
        make_note(self.note_path, background=[
            WN.BackgroundItem(id="bg-fin", date="2026-12-25", kind="reminder",
                              text="Finished report ready for Boss"),
        ])
        now = [pt_ts(23, 30)]
        e = self.eng(now)
        e.poll()
        now[0] += 300
        self.assertTrue(e.poll()["fired"])
        now[0] += 300
        self.assertFalse(e.poll()["fired"])
        note = WN.load_note(self.note_path, now=datetime(2026, 12, 25, 23, 40, tzinfo=PACIFIC)).note
        for b in note.background:
            if b.id == "bg-fin":
                b.text = "Finished report v2 ready for Boss"
        WN.save_note(self.note_path, note, now=datetime(2026, 12, 25, 23, 40, tzinfo=PACIFIC))
        e.last_note_hash = e.notes.note_hash(e.notes.read(now[0])[0])
        now[0] += 300
        changed = e.poll()
        self.assertTrue(changed["fired"])
        now[0] += 300
        quiet = e.poll()
        self.assertFalse(quiet["fired"])
        self.assertEqual(quiet["suppressed"], "quiet_hours")
        self.assertEqual(len(self.sink.calls), 2)

    def test_snapshot_flag_true_false_true_wakes_again(self):
        snap = dict(self.snap, quiet_exempt={"finished_report": True})
        now = [pt_ts(23, 30)]
        e = E.WakeEngine(self.sink, cfg=self.cfg, clock=lambda: now[0], note_module=WN,
                         snapshot_provider=lambda c: dict(snap), state_path=str(self.dir / "s.json"))
        e.poll()
        now[0] += 300
        self.assertTrue(e.poll()["fired"])
        now[0] += 300
        self.assertFalse(e.poll()["fired"])
        # flag goes false: the key is forgotten (reset hyper baseline so the flag toggle
        # itself is not what wakes; only the quiet-exemption key is under test)
        snap["quiet_exempt"] = {}  # explicit flag-off snapshot
        e.hyper_state = {}
        now[0] += 300
        self.assertFalse(e.poll()["fired"])
        # flag comes back true: wakes again
        snap["quiet_exempt"] = {"finished_report": True}
        e.hyper_state = {}
        now[0] += 300
        again = e.poll()
        self.assertTrue(again["fired"])
        self.assertEqual(len(self.sink.calls), 2)

    def test_missing_or_failed_snapshot_does_not_rearm_flag_same_night(self):
        snap = dict(self.snap, quiet_exempt={"finished_report": True})
        now = [pt_ts(23, 30)]
        e = self.eng(now, snap=snap)
        e.poll()
        now[0] += 300
        first = e.poll()
        self.assertTrue(first["fired"])
        self.assertEqual(len(self.sink.calls), 1)
        # A missing quiet_exempt field (failed or partial collection) must not look like
        # an explicit flag-off: the flag key stays, so the still-true flag stays quiet.
        snap.pop("quiet_exempt")
        e.hyper_state = {}
        now[0] += 300
        self.assertFalse(e.poll()["fired"])
        snap["quiet_exempt"] = {"finished_report": True}
        e.hyper_state = {}
        now[0] += 300
        self.assertFalse(e.poll()["fired"],
                         "still-true flag after a failed snapshot must not wake again same night")
        # A successful snapshot that explicitly reports the flag off clears the keys.
        snap["quiet_exempt"] = {}
        e.hyper_state = {}
        now[0] += 300
        self.assertFalse(e.poll()["fired"])
        snap["quiet_exempt"] = {"finished_report": True}
        e.hyper_state = {}
        now[0] += 300
        again = e.poll()
        self.assertTrue(again["fired"])
        self.assertEqual(len(self.sink.calls), 2)

    def test_failed_or_partial_snapshot_with_explicit_flag_off_keeps_keys(self):
        snap = dict(self.snap, quiet_exempt={"finished_report": True})
        now = [pt_ts(23, 30)]
        e = self.eng(now, snap=snap)
        e.poll()
        now[0] += 300
        self.assertTrue(e.poll()["fired"])
        self.assertTrue(any(str(k).startswith("flag:finished_report")
                            for k in e.quiet_exempt_seen))
        for bad_key, bad_val in (("error", "collector timeout"), ("partial", True)):
            snap["quiet_exempt"] = {}  # explicit flag-off, but snapshot was not good
            snap[bad_key] = bad_val
            e.hyper_state = {}
            now[0] += 300
            self.assertFalse(e.poll()["fired"])
            self.assertTrue(any(str(k).startswith("flag:finished_report")
                                for k in e.quiet_exempt_seen),
                            "%s snapshot must keep the flag key" % bad_key)
            snap.pop(bad_key)
            snap["quiet_exempt"] = {"finished_report": True}
            e.hyper_state = {}
            now[0] += 300
            self.assertFalse(e.poll()["fired"])
        self.assertEqual(len(self.sink.calls), 1)

    def test_failed_delivery_does_not_mark_exemption_seen(self):
        make_note(self.note_path, todos=[
            WN.Todo(id="t-old", title="old overdue", priority="P1", boss_set=True,
                    boss_priority_raw="today", due="2026-12-01", status="open"),
        ])
        good = Sink()
        state = {"fail": True}

        def flaky_sink(prompt, meta):
            if state["fail"]:
                return False
            return good(prompt, meta)

        now = [pt_ts(23, 30)]
        e = self.eng(now, sink=flaky_sink)
        e.poll()
        now[0] += 300
        failed = e.poll()
        self.assertFalse(failed["fired"])
        self.assertEqual(failed.get("suppressed"), "delivery_failed")
        state["fail"] = False
        now[0] += 900
        retry = e.poll()
        self.assertTrue(retry["fired"])
        self.assertIn("quiet_exemption:due_item", retry["changes"])
        self.assertEqual(len(good.calls), 1)

    def test_session_note_finished_report_stays_quiet_after_wake_writeback(self):
        note = WN.load_note(self.note_path, now=datetime(2026, 12, 25, 22, 0, tzinfo=PACIFIC)).note
        WN.append_session_note(note, "2026-12-25 21:00 PT (wake)", ["- did: finished report sent"])
        WN.save_note(self.note_path, note, now=datetime(2026, 12, 25, 22, 0, tzinfo=PACIFIC))
        now = [pt_ts(23, 30)]
        e = self.eng(now)
        e.poll()
        now[0] += 300
        first = e.poll()
        self.assertTrue(first["fired"])
        self.assertIn("quiet_exemption:finished_report", first["changes"])
        for _ in range(3):
            now[0] += 300
            out = e.poll()
            self.assertFalse(out["fired"])
        self.assertEqual(len(self.sink.calls), 1)

    def test_same_session_line_in_a_new_session_note_wakes_once(self):
        note = WN.load_note(self.note_path, now=datetime(2026, 12, 25, 22, 0, tzinfo=PACIFIC)).note
        WN.append_session_note(note, "2026-12-25 21:00 PT (wake)", ["- did: finished report sent"])
        WN.save_note(self.note_path, note, now=datetime(2026, 12, 25, 22, 0, tzinfo=PACIFIC))
        now = [pt_ts(23, 30)]
        e = self.eng(now)
        e.poll()
        now[0] += 300
        self.assertTrue(e.poll()["fired"])
        now[0] += 300
        self.assertFalse(e.poll()["fired"])
        now[0] = pt_ts(23, 45, day=26)  # next PT night: the same line wakes once again
        note = WN.load_note(self.note_path, now=datetime(2026, 12, 26, 23, 40, tzinfo=PACIFIC)).note
        WN.append_session_note(note, "2026-12-26 21:00 PT", ["- did: finished report sent"])
        WN.save_note(self.note_path, note, now=datetime(2026, 12, 26, 23, 40, tzinfo=PACIFIC))
        e.last_note_hash = e.notes.note_hash(e.notes.read(now[0])[0])
        second = e.poll()
        self.assertTrue(second["fired"])
        self.assertIn("quiet_exemption:finished_report", second["changes"])
        self.assertEqual(len(self.sink.calls), 2)

    def test_wake_writeback_repeat_line_new_heading_same_night_stays_quiet(self):
        note = WN.load_note(self.note_path, now=datetime(2026, 12, 25, 22, 0, tzinfo=PACIFIC)).note
        WN.append_session_note(note, "2026-12-25 21:00 PT", ["- did: finished report sent"])
        WN.save_note(self.note_path, note, now=datetime(2026, 12, 25, 22, 0, tzinfo=PACIFIC))
        now = [pt_ts(23, 30)]
        e = self.eng(now)
        e.poll()
        now[0] += 300
        self.assertTrue(e.poll()["fired"])
        for i in range(3):
            note = WN.load_note(self.note_path, now=datetime(2026, 12, 25, 23, 35, tzinfo=PACIFIC)).note
            WN.append_session_note(note, "2026-12-25 23:%02d PT (wake)" % (35 + i),
                                   ["- did: finished report sent"])
            WN.save_note(self.note_path, note, now=datetime(2026, 12, 25, 23, 35, tzinfo=PACIFIC))
            now[0] += 300
            out = e.poll()
            self.assertFalse(out["fired"])
        self.assertEqual(len(self.sink.calls), 1)

    def test_overdue_todo_wakes_again_on_the_next_night(self):
        make_note(self.note_path, todos=[
            WN.Todo(id="t-old", title="old overdue", priority="P1", boss_set=True,
                    boss_priority_raw="today", due="2026-12-01", status="open"),
        ])
        now = [pt_ts(23, 30)]
        e = self.eng(now)
        e.poll()
        now[0] += 300
        first = e.poll()
        self.assertTrue(first["fired"])
        self.assertIn("quiet_exemption:due_item", first["changes"])
        now[0] += 300
        self.assertFalse(e.poll()["fired"])
        # Next night (Dec 26 PT): the still-open overdue todo gets one wake again.
        now[0] = pt_ts(23, 30, day=26)
        second_night = e.poll()
        self.assertTrue(second_night["fired"])
        self.assertIn("quiet_exemption:due_item", second_night["changes"])
        now[0] += 300
        self.assertFalse(e.poll()["fired"])
        self.assertEqual(len(self.sink.calls), 2)

    def test_quiet_night_anchor_groups_after_midnight_with_prior_evening(self):
        eve = datetime(2026, 12, 25, 23, 30, tzinfo=PACIFIC)
        after = datetime(2026, 12, 26, 0, 30, tzinfo=PACIFIC)
        dawn = datetime(2026, 12, 26, 6, 59, tzinfo=PACIFIC)
        self.assertEqual(E.quiet_night_anchor(eve).isoformat(), "2026-12-25")
        self.assertEqual(E.quiet_night_anchor(after).isoformat(), "2026-12-25")
        self.assertEqual(E.quiet_night_anchor(dawn).isoformat(), "2026-12-25")
        self.assertEqual(E.quiet_night_anchor(datetime(2026, 12, 26, 22, 0, tzinfo=PACIFIC)).isoformat(),
                         "2026-12-26")
        # A date is returned unchanged, and a non-wrapping quiet window stays on its own date.
        self.assertEqual(E.quiet_night_anchor(date(2026, 12, 26)).isoformat(), "2026-12-26")
        self.assertEqual(E.quiet_night_anchor(after, 2, 5).isoformat(), "2026-12-26")

    def test_overdue_todo_does_not_wake_twice_across_midnight(self):
        make_note(self.note_path, todos=[
            WN.Todo(id="t-old", title="old overdue", priority="P1", boss_set=True,
                    boss_priority_raw="today", due="2026-12-01", status="open"),
        ])
        now = [pt_ts(23, 30)]
        e = self.eng(now)
        e.poll()
        now[0] += 300
        first = e.poll()
        self.assertTrue(first["fired"])
        self.assertIn("quiet_exemption:due_item", first["changes"])
        # Same quiet night, after midnight: still suppressed (the night began Dec 25).
        now[0] = pt_ts(0, 5, day=26)
        after_midnight = e.poll()
        self.assertFalse(after_midnight["fired"])
        self.assertEqual(after_midnight["suppressed"], "quiet_hours")
        now[0] = pt_ts(0, 30, day=26)
        self.assertFalse(e.poll()["fired"])
        now[0] = pt_ts(1, 0, day=26)
        self.assertFalse(e.poll()["fired"])
        now[0] = pt_ts(6, 30, day=26)
        self.assertFalse(e.poll()["fired"])
        # Next PT night (Dec 26 evening) wakes once again.
        now[0] = pt_ts(23, 30, day=26)
        second_night = e.poll()
        self.assertTrue(second_night["fired"])
        self.assertIn("quiet_exemption:due_item", second_night["changes"])
        now[0] = pt_ts(0, 10, day=27)
        self.assertFalse(e.poll()["fired"])
        self.assertEqual(len(self.sink.calls), 2)

    def test_finished_report_line_does_not_wake_twice_across_midnight(self):
        now = [pt_ts(23, 30)]
        note = WN.load_note(self.note_path, now=datetime(2026, 12, 25, 23, 30, tzinfo=PACIFIC)).note
        WN.append_session_note(note, "2026-12-25 21:00 PT", ["- did: finished report sent"])
        WN.save_note(self.note_path, note, now=datetime(2026, 12, 25, 23, 30, tzinfo=PACIFIC))
        e = self.eng(now)
        e.poll()
        now[0] += 300
        first = e.poll()
        self.assertTrue(first["fired"])
        self.assertIn("quiet_exemption:finished_report", first["changes"])
        now[0] = pt_ts(0, 20, day=26)
        self.assertFalse(e.poll()["fired"])
        self.assertEqual(len(self.sink.calls), 1)
        # Next night the same line wakes once again.
        now[0] = pt_ts(23, 10, day=26)
        second = e.poll()
        self.assertTrue(second["fired"])
        self.assertIn("quiet_exemption:finished_report", second["changes"])
        self.assertEqual(len(self.sink.calls), 2)

    def test_snapshot_flag_wakes_once_per_night_across_midnight(self):
        snap = dict(self.snap, quiet_exempt={"finished_report": True})
        now = [pt_ts(23, 30)]
        e = self.eng(now, snap=snap)
        e.poll()
        now[0] += 300
        first = e.poll()
        self.assertTrue(first["fired"])
        self.assertIn("quiet_exemption:finished_report", first["changes"])
        # Same quiet night after midnight: the flag is still true but the night key is used.
        now[0] = pt_ts(0, 30, day=26)
        after_midnight = e.poll()
        self.assertFalse(after_midnight["fired"])
        self.assertEqual(after_midnight["suppressed"], "quiet_hours")
        # Next PT night: the still-true flag wakes once again, then stays quiet.
        now[0] = pt_ts(23, 30, day=26)
        second_night = e.poll()
        self.assertTrue(second_night["fired"])
        self.assertIn("quiet_exemption:finished_report", second_night["changes"])
        now[0] += 300
        self.assertFalse(e.poll()["fired"])
        now[0] = pt_ts(0, 30, day=27)
        self.assertFalse(e.poll()["fired"])
        self.assertEqual(len(self.sink.calls), 2)

    def test_popped_snapshot_flag_persists_across_reload(self):
        class PopOnlyEngine(E.WakeEngine):
            def _suppressed(self, *args, **kwargs):
                # Isolate the pop save: no later quiet-hours save can mask a missing one.
                return {"fired": False, "suppressed": "quiet_hours", "changes": [],
                        "reason": "timer", "at": "", "injected": False, "hidden": True,
                        "sink_calls": self.sink_calls}

        snap = dict(self.snap, quiet_exempt={"finished_report": True})
        state = str(self.dir / "s.json")
        now = [pt_ts(23, 30)]
        e = PopOnlyEngine(self.sink, cfg=self.cfg, clock=lambda: now[0], note_module=WN,
                          snapshot_provider=lambda c: dict(snap), state_path=state)
        e.poll()
        now[0] += 300
        self.assertTrue(e.poll()["fired"])
        # Flag turns off: the key is popped and saved right away (reset the hyper
        # baseline so the flag toggle itself is not what wakes).
        snap["quiet_exempt"] = {}  # explicit flag-off snapshot
        e.hyper_state = {}
        now[0] += 300
        self.assertFalse(e.poll()["fired"])
        saved = json.loads(Path(state).read_text(encoding="utf-8"))["quiet_exempt_seen"]
        self.assertFalse([k for k in saved if str(k).startswith("flag:finished_report")],
                         "flag key for every night must be cleared when the flag turns off")
        # Reload with the flag true again: true -> false -> true must wake again.
        snap["quiet_exempt"] = {"finished_report": True}
        now[0] += 300
        # Main re-primes every new process (first poll is baseline); disable restart
        # announce and poll through the baseline so only the flag toggle is tested.
        cfg2 = dict(self.cfg, restart_announce=False)
        e2 = E.WakeEngine(self.sink, cfg=cfg2, clock=lambda: now[0], note_module=WN,
                          snapshot_provider=lambda c: dict(snap), state_path=state)
        e2.hyper_state = {}
        baseline = e2.poll()
        self.assertFalse(baseline["fired"])
        self.assertEqual(baseline["suppressed"], "baseline")
        now[0] += 300
        again = e2.poll()
        self.assertTrue(again["fired"])
        self.assertIn("quiet_exemption:finished_report", again["changes"])
        self.assertEqual(len(self.sink.calls), 2)

    def test_trim_evicts_oldest_key_not_alphabetical_first(self):
        make_note(self.note_path, background=[
            WN.BackgroundItem(id="bg-fin", date="2026-12-25", kind="reminder",
                              text="Finished report ready for Boss"),
        ])
        now = [pt_ts(23, 30)]
        e = self.eng(now)
        # 512 old keys that sort AFTER the new "bg:" key; alphabetical trim would evict the new one.
        e.quiet_exempt_seen = {"z:%03d" % i: True for i in range(512)}
        e.poll()
        now[0] += 300
        self.assertTrue(e.poll()["fired"])
        saved = json.loads((self.dir / "s.json").read_text(encoding="utf-8"))["quiet_exempt_seen"]
        self.assertEqual(len(saved), 512)
        self.assertTrue(any(k.startswith("bg:bg-fin:") for k in saved))
        self.assertNotIn("z:000", saved)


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
        self.assertEqual(a, b)

    def test_same_text_later_is_a_new_event(self):
        W = self.load_plugin()
        recent = {}
        a = W._msg_event_id("todo", now=1000.0, recent=recent)
        b = W._msg_event_id("todo", now=1100.0, recent=recent)
        self.assertNotEqual(a, b)
        c = W._msg_event_id("subs", now=1101.0, recent=recent)
        self.assertNotEqual(b, c)

    def test_one_argument_call_still_dedupes(self):
        W = self.load_plugin()
        text = "todo-default-cache-check"
        a = W._msg_event_id(text, now=5000.0)
        b = W._msg_event_id(text, now=5004.0)
        self.assertEqual(a, b)
        c = W._msg_event_id(text, now=5020.0)
        self.assertNotEqual(a, c)

    def test_window_boundary_is_exclusive(self):
        W = self.load_plugin()
        recent = {}
        a = W._msg_event_id("subs", now=1000.0, recent=recent)
        same = W._msg_event_id("subs", now=1000.0 + W.MSG_DEDUPE_SECONDS - 0.01, recent=recent)
        self.assertEqual(a, same)
        edge = W._msg_event_id("subs", now=1000.0 + W.MSG_DEDUPE_SECONDS, recent=recent)
        self.assertNotEqual(a, edge)

    def test_llm_hook_reuses_gateway_id_after_long_delay_and_repeat_is_new(self):
        W = self.load_plugin()
        recent = {}
        g = W._msg_event_id("todo", now=1000.0, recent=recent, role="gateway")
        l = W._msg_event_id("todo", now=1030.0, recent=recent, role="llm")
        self.assertEqual(g, l)
        g2 = W._msg_event_id("todo", now=1040.0, recent=recent, role="gateway")
        l2 = W._msg_event_id("todo", now=1042.0, recent=recent, role="llm")
        self.assertNotEqual(g, g2)
        self.assertEqual(g2, l2)

    def test_llm_hook_repeated_call_reuses_same_id(self):
        W = self.load_plugin()
        recent = {}
        g = W._msg_event_id("subs", now=2000.0, recent=recent, role="gateway")
        first = W._msg_event_id("subs", now=2001.0, recent=recent, role="llm")
        second = W._msg_event_id("subs", now=2003.0, recent=recent, role="llm")
        self.assertEqual(g, first)
        self.assertEqual(first, second)

    def test_fresh_ids_at_same_millisecond_are_unique(self):
        W = self.load_plugin()
        recent = {}
        g1 = W._msg_event_id("todo", now=1000.0, recent=recent, role="gateway")
        l1 = W._msg_event_id("todo", now=1000.0, recent=recent, role="llm")
        self.assertEqual(g1, l1)
        # A new fresh id minted in the same millisecond (post-claim gateway receipt)
        # must not collide with the earlier id, or the guard would drop the new message.
        g2 = W._msg_event_id("todo", now=1000.0, recent=recent, role="gateway")
        l2 = W._msg_event_id("todo", now=1000.0, recent=recent, role="llm")
        g3 = W._msg_event_id("todo", now=1000.0, recent=recent, role="gateway")
        self.assertEqual(g2, l2)
        self.assertEqual(len({g1, g2, g3}), 3)

    def test_llm_only_repeat_after_window_is_new_event(self):
        W = self.load_plugin()
        recent = {}
        a = W._msg_event_id("subs", now=3000.0, recent=recent, role="llm")
        c = W._msg_event_id("subs", now=3005.0, recent=recent, role="llm")
        self.assertEqual(a, c)
        b = W._msg_event_id("subs", now=3060.0, recent=recent, role="llm")
        self.assertNotEqual(a, b)

    def test_cache_prunes_to_64_entries(self):
        W = self.load_plugin()
        recent = {}
        for i in range(66):
            W._msg_event_id("prune-%d" % i, now=1000.0 + i, recent=recent)
        self.assertEqual(len(recent), 64)
        oldest_hash = __import__("hashlib").sha256(b"prune-0").hexdigest()[:12]
        self.assertNotIn(oldest_hash, recent)
        latest_hash = __import__("hashlib").sha256(b"prune-65").hexdigest()[:12]
        self.assertIn(latest_hash, recent)


class _FakeEngine:
    nudges = []

    def __init__(self, sink, cfg=None, clock=None, note_module=None, state_path=None):
        self.config = cfg or {}
        self.nudges = []

    def prime_nudges(self):
        return None

    def set_turn_active(self, active, now=None):
        return None

    def nudge(self, event_id, detail=""):
        self.nudges.append((event_id, detail))
        return True

    def poll(self, now=None):
        return None


class _DummyThread:
    def __init__(self, *a, **kw):
        pass

    def start(self):
        return None

    def join(self, timeout=None):
        return None


class _HookCtx:
    def __init__(self, data_dir):
        self.config = {"session_key": ""}
        self._cfg = {
            "interval_seconds": 300, "nudge_poll_seconds": 3600,
            "wake_note": str(data_dir / "03-NOTES" / "HERMES-WAKE-NOTE.md"),
            "results": str(data_dir / "RESULTS.md"),
            "inbox_dir": str(data_dir / "inbox"),
        }
        self.state = type("S", (), {"data_dir": str(data_dir)})()
        self.hooks = {}

    def get_config(self, key, default=None):
        return self._cfg.get(key, default)

    def register_hook(self, name, cb):
        self.hooks.setdefault(name, []).append(cb)

    def on_unload(self, cb):
        return None


class _HookEvent:
    def __init__(self, text):
        self.text = text


class LlmHookRepeatTest(unittest.TestCase):
    """Second "todo"/"subs" inside MSG_PAIR_SECONDS through the LLM hook alone."""

    def setUp(self):
        self.tmpd = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmpd.name)
        self.W = BossMessageEventIdTest("test_same_text_within_window_dedupes").load_plugin()
        self._engine_cls = self.W.E.WakeEngine
        self._thread_cls = self.W.threading.Thread
        self.W.E.WakeEngine = _FakeEngine
        self.W.threading.Thread = _DummyThread
        self.ctx = _HookCtx(self.dir)
        self.res = self.W.register(self.ctx)
        self.engine = self.res["engine"]
        self.llm = self.ctx.hooks["pre_llm_call"][0]
        self.gw = self.ctx.hooks["pre_gateway_dispatch"][0]
        self.now = [1000.0]
        self._real_time = self.W.time.time
        self.W.time.time = lambda: self.now[0]

    def tearDown(self):
        self.W.time.time = self._real_time
        self.W.E.WakeEngine = self._engine_cls
        self.W.threading.Thread = self._thread_cls
        self.tmpd.cleanup()

    def ids(self):
        return [n[0] for n in self.engine.nudges]

    def test_second_todo_within_300s_llm_hook_only_mints_new_id(self):
        self.llm(user_message="todo")
        self.now[0] = 1120.0
        self.llm(user_message="todo")
        ids = self.ids()
        self.assertEqual(len(ids), 2)
        self.assertNotEqual(ids[0], ids[1],
                            "a second todo 120 s later via the LLM hook alone must nudge again")

    def test_second_subs_within_300s_llm_hook_only_mints_new_id(self):
        self.llm(user_message="subs")
        self.now[0] = 1085.0
        self.llm(user_message="subs")
        ids = self.ids()
        self.assertEqual(len(ids), 2)
        self.assertNotEqual(ids[0], ids[1])

    def test_delivered_gateway_id_not_reused_by_new_llm_only_message(self):
        seen = set()

        class _Guard:
            def is_seen(self, ev):
                return ev in seen

        self.engine.guard = _Guard()
        self.gw(event=_HookEvent("todo"))
        first = self.ids()[0]
        seen.add(first)  # gateway nudge for the first message was already delivered
        self.now[0] = 1100.0
        self.llm(user_message="todo", platform="cli")  # new local CLI message, no gateway hook
        ids = self.ids()
        self.assertEqual(len(ids), 2)
        self.assertNotEqual(ids[0], ids[1],
                            "an already delivered gateway id must not swallow a new LLM-only message")

    def test_same_message_llm_hook_before_delivery_reuses_gateway_id(self):
        class _Guard:
            def is_seen(self, ev):
                return False

        self.engine.guard = _Guard()
        self.gw(event=_HookEvent("todo"))
        self.now[0] = 1020.0
        self.llm(user_message="todo")  # LLM hook for the same message before delivery
        ids = self.ids()
        self.assertEqual(len(ids), 2)
        self.assertEqual(ids[0], ids[1],
                         "same message before delivery must keep one id so the guard dedupes it")

    def test_gateway_platform_late_llm_hook_reuses_delivered_id(self):
        class _Guard:
            def is_seen(self, ev):
                return True

        self.engine.guard = _Guard()
        self.gw(event=_HookEvent("todo"))
        self.now[0] = 1100.0
        # A gateway LLM hook (host passes the adapter name) is the same message as the
        # gateway receipt, even when the engine already delivered it; reusing the id keeps
        # the second nudge dropped.
        self.llm(user_message="todo", platform="telegram")
        ids = self.ids()
        self.assertEqual(len(ids), 2)
        self.assertEqual(ids[0], ids[1],
                         "gateway LLM hook must reuse the delivered gateway id, not mint a second wake")

    def test_llm_hook_retry_inside_10s_reuses_id(self):
        self.llm(user_message="todo")
        self.now[0] = 1004.0
        self.llm(user_message="todo")
        ids = self.ids()
        self.assertEqual(len(ids), 2)
        self.assertEqual(ids[0], ids[1])

    def test_claimed_gateway_id_not_reused_by_second_llm_only_message(self):
        self.gw(event=_HookEvent("subs"))
        self.now[0] = 1020.0
        self.llm(user_message="subs")
        self.now[0] = 1150.0
        self.llm(user_message="subs")  # 150 s after the gateway receipt, still < 300 s
        ids = self.ids()
        self.assertEqual(len(ids), 3)
        self.assertEqual(ids[0], ids[1])
        self.assertNotEqual(ids[1], ids[2],
                            "claimed gateway id must not be reused for another message")

    def test_claimed_gateway_id_reused_for_retry_after_claim(self):
        self.gw(event=_HookEvent("todo"))
        self.now[0] = 1030.0
        self.llm(user_message="todo")
        self.now[0] = 1035.0
        self.llm(user_message="todo")
        self.now[0] = 1160.0
        self.llm(user_message="todo")
        ids = self.ids()
        self.assertEqual(len(ids), 4)
        self.assertEqual(ids[0], ids[1])
        self.assertEqual(ids[1], ids[2])
        self.assertNotEqual(ids[2], ids[3])


if __name__ == "__main__":
    unittest.main()