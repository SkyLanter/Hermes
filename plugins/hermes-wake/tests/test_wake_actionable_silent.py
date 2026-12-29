"""Wake decision for actionable items vs unchanged noise.

A 2-minute wake with a real actionable item (blocked/failed job, queued work, due todo, broken
device) must fire, list the item in meta["actionable"], and tell the agent to ACT instead of
replying [SILENT]. A wake where nothing changed (including a limit file timestamp-only rewrite)
stays suppressed with zero prompts.
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import wake_engine as E  # noqa: E402
import wake_note as WN  # noqa: E402
from test_wake_engine import make_env, pt_ts, Sink  # noqa: E402

PST = timezone(timedelta(hours=-8))


class ActionableWakeTest(unittest.TestCase):
    def setUp(self):
        self.tmpd = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmpd.name)
        self.cfg, self.note_path = make_env(self.dir)
        self.cfg["interval_seconds"] = 120
        # start from an empty wake note so only the item under test is actionable
        WN.save_note(self.note_path, WN.new_note(datetime(2026, 12, 25, 20, 0, tzinfo=PST)),
                     now=datetime(2026, 12, 25, 20, 0, tzinfo=PST))
        (self.dir / "device-router-status.json").write_text(
            '{"running": true, "queued": 0, "devices": {"nuc": "70% RAM", "nuc2": "on"}}',
            encoding="utf-8")
        self.sink = Sink()
        self.now = [pt_ts(20, 0)]

    def tearDown(self):
        self.tmpd.cleanup()

    def engine(self):
        # builtin snapshot over the temp files, the same path the live timer wake uses
        return E.WakeEngine(self.sink, cfg=self.cfg, clock=lambda: self.now[0], note_module=WN,
                            state_path=str(self.dir / "state" / "wake-state.json"))

    def test_actionable_wake_asks_for_action_and_forbids_silent(self):
        e = self.engine()
        e.poll()
        Path(self.cfg["results"]).write_text("## W-9 job\n- state: blocked\n", encoding="utf-8")
        self.now[0] += 120
        out = e.poll()
        self.assertTrue(out["fired"])
        self.assertTrue(out.get("actionable"), "blocked job was not marked actionable")
        self.assertTrue(any("blocked" in a.lower() for a in out["actionable"]), out["actionable"])
        prompt = self.sink.calls[0][0]
        self.assertIn("ACTIONABLE ITEMS", prompt)
        self.assertIn("Do NOT reply [SILENT]", prompt)
        self.assertIn("Act on the actionable items", prompt)

    def test_due_todo_and_offline_device_are_actionable(self):
        note = WN.load_note(self.note_path).note
        WN.add_todo(note, WN.Todo(id="t-7", title="ship the fix", due="2026-12-25", status="open"),
                    WN.TaskDetail(id="t-7", goal="ship",
                                  updated=WN.fmt_stamp(datetime(2026, 12, 25, 20, 0, tzinfo=PST))))
        WN.save_note(self.note_path, note, now=datetime(2026, 12, 25, 20, 0, tzinfo=PST))
        e = self.engine()
        e.poll()
        (self.dir / "device-router-status.json").write_text(
            '{"running": true, "queued": 0, "devices": {"nuc": "70% RAM", "nuc2": "offline", "nuc3": "on"}}',
            encoding="utf-8")
        self.now[0] += 120
        out = e.poll()
        self.assertTrue(out["fired"])
        self.assertTrue(any("todo due" in a.lower() for a in out["actionable"]), out["actionable"])
        self.assertTrue(any("device down" in a.lower() for a in out["actionable"]), out["actionable"])
        self.assertIn("Do NOT reply [SILENT]", self.sink.calls[0][0])

    def test_unchanged_wake_stays_silent(self):
        e = self.engine()
        e.poll()
        self.now[0] += 120
        out = e.poll()
        self.assertFalse(out["fired"])
        self.assertEqual(out["suppressed"], "no_change")
        self.assertEqual(e.sink_calls, 0)
        self.assertEqual(self.sink.calls, [])

    def test_limit_timestamp_only_rewrite_is_not_a_wake(self):
        lim = Path(self.cfg["limits_claude"])
        lim.write_text("nuc1_claude_limit_v1\nread_at_pt=2026-12-25T20:00:00-08:00\n"
                       "five_hour_used=22.4\nfive_hour_resets_at_pt=2026-12-25T22:30:00-08:00\n",
                       encoding="utf-8")
        e = self.engine()
        e.poll()
        lim.write_text("nuc1_claude_limit_v1\nread_at_pt=2026-12-25T20:02:00-08:00\n"
                       "five_hour_used=22.4\nfive_hour_resets_at_pt=2026-12-25T22:30:00-08:00\n",
                       encoding="utf-8")
        self.now[0] += 120
        out = e.poll()
        self.assertFalse(out["fired"], "timestamp-only limit rewrite fired a wake: %r" % (out.get("changes"),))
        self.assertEqual(out["suppressed"], "no_change")
        self.assertEqual(e.sink_calls, 0)

    def test_limit_value_change_is_a_wake_but_not_actionable(self):
        lim = Path(self.cfg["limits_claude"])
        lim.write_text("read_at_pt=2026-12-25T20:00:00-08:00\nfive_hour_used=22.4\n", encoding="utf-8")
        e = self.engine()
        e.poll()
        lim.write_text("read_at_pt=2026-12-25T20:02:00-08:00\nfive_hour_used=97.0\n", encoding="utf-8")
        self.now[0] += 120
        out = e.poll()
        self.assertTrue(out["fired"])
        self.assertEqual(out["actionable"], [])
        prompt = self.sink.calls[0][0]
        self.assertNotIn("ACTIONABLE ITEMS", prompt)
        self.assertIn("reply exactly [SILENT]", prompt)

    def test_actionable_with_no_boss_event_line_never_says_reply_exactly_silent(self):
        e = self.engine()
        e.poll()
        self.now[0] += 120
        snap = e._ensure_fields(e._collect_snapshot())
        out = e._fire("timer", self.now[0], True, snapshot=snap,
                      changes=["nudge:handoff:handoff-7.json"])
        self.assertTrue(out["fired"])
        self.assertEqual(out["boss_line"], "")
        self.assertTrue(out["actionable"])
        prompt = self.sink.calls[0][0]
        self.assertIn("ACTIONABLE ITEMS", prompt)
        self.assertIn("Do NOT reply [SILENT]", prompt)
        self.assertNotIn("reply exactly [SILENT]", prompt)

    def test_no_actionable_with_no_boss_event_line_still_replies_exactly_silent(self):
        e = self.engine()
        e.poll()
        self.now[0] += 120
        snap = e._ensure_fields(e._collect_snapshot())
        out = e._fire("timer", self.now[0], True, snapshot=snap,
                      changes=["fleet: line added: ok"])
        self.assertTrue(out["fired"])
        self.assertEqual(out["boss_line"], "")
        self.assertEqual(out["actionable"], [])
        prompt = self.sink.calls[0][0]
        self.assertNotIn("ACTIONABLE ITEMS", prompt)
        self.assertIn("reply exactly [SILENT]", prompt)

    def test_actionable_without_event_line_is_not_repeat_suppressed(self):
        e = self.engine()
        e.poll()
        snap = e._ensure_fields(e._collect_snapshot())
        self.now[0] += 120
        first = e._fire("timer", self.now[0], True, snapshot=snap,
                        changes=["nudge:handoff:handoff-7.json"])
        self.now[0] += 120
        second = e._fire("timer", self.now[0], True, snapshot=snap,
                         changes=["nudge:handoff:handoff-7.json"])
        self.assertTrue(first["fired"])
        self.assertTrue(second["fired"])
        self.assertTrue(second["actionable"])

    def test_new_actionable_change_fires_after_repeat_marker(self):
        e = self.engine()
        e.poll()
        snap = e._ensure_fields(e._collect_snapshot())
        self.now[0] += 120
        first = e._fire("timer", self.now[0], True, snapshot=snap,
                        changes=["prs.items.58.state: open -> merged"])
        self.assertTrue(first["fired"])
        self.now[0] += 120
        repeat = e._fire("timer", self.now[0], True, snapshot=snap,
                         changes=["prs.items.58.state: open -> merged"])
        self.assertFalse(repeat["fired"])
        self.assertEqual(repeat["suppressed"], "repeat_state")
        self.now[0] += 120
        fresh = e._fire("timer", self.now[0], True, snapshot=snap,
                        changes=["prs.items.58.state: open -> merged",
                                 "nudge:handoff:handoff-8.json"])
        self.assertTrue(fresh["fired"])
        self.assertTrue(fresh["actionable"])

    def test_classifier(self):
        self.assertEqual(E.actionable_items(["devices.devices.nuc2: on -> offline"]),
                         ["devices.devices.nuc2: on -> offline"])
        self.assertEqual(E.actionable_items(["nudge:handoff:handoff-7.json"]),
                         ["new work waiting in the inbox: handoff:handoff-7.json"])
        self.assertTrue(E.actionable_items(["fleet: line added: nothing"], {"router": {"queued": 2}}))
        self.assertEqual(E.actionable_items(["fleet: line added: ok"]), [])


if __name__ == "__main__":
    unittest.main()
