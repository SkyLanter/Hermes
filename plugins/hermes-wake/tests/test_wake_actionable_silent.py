"""Wake decision for actionable items vs standing checks vs unchanged noise.

A 2-minute wake with a NEW or CHANGED actionable item (a job that just became blocked/failed,
new inbox handoff, a device that just went offline) must fire, list the item in
meta["actionable"], and tell the agent to ACT instead of replying [SILENT]. Standing snapshot
conditions (a device already down, queued work, a due todo) are listed under check_items and
the agent is told to check whether work is already in progress and may say "no action needed".
Result/state/hyper changes are classified by structured state values, never prose words.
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
        prompt, meta = self.sink.calls[0]
        self.assertIn("ACTIONABLE ITEMS", prompt)
        self.assertIn("Act on the actionable items", prompt)
        self.assertIn("Do NOT reply [SILENT]", prompt)
        self.assertTrue(meta.get("actionable"), meta)

    def test_device_offline_change_is_actionable_and_due_todo_is_only_a_check(self):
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
        self.assertTrue(any("devices.devices.nuc2" in a for a in out["actionable"]), out["actionable"])
        # a standing due todo is a check, not mandatory repeated action
        self.assertFalse(any("todo due" in a.lower() for a in out["actionable"]), out["actionable"])
        self.assertTrue(any("todo due" in a.lower() for a in out.get("check_items", [])), out)
        self.assertTrue(any("device down: nuc2" in a.lower() for a in out.get("check_items", [])), out)
        prompt = self.sink.calls[0][0]
        self.assertIn("ACTIONABLE ITEMS", prompt)
        self.assertIn("CHECK FIRST", prompt)
        self.assertIn("no action needed", prompt)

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

    def test_limit_value_change_with_standing_offline_device_is_not_actionable(self):
        # standing conditions set at baseline: nuc2 already offline, queued work already waiting
        (self.dir / "device-router-status.json").write_text(
            '{"running": true, "queued": 3, "devices": {"nuc": "70% RAM", "nuc2": "offline", "nuc3": "on"}}',
            encoding="utf-8")
        lim = Path(self.cfg["limits_claude"])
        lim.write_text("read_at_pt=2026-12-25T20:00:00-08:00\nfive_hour_used=22.4\n", encoding="utf-8")
        e = self.engine()
        e.poll()
        lim.write_text("read_at_pt=2026-12-25T20:02:00-08:00\nfive_hour_used=97.0\n", encoding="utf-8")
        self.now[0] += 120
        out = e.poll()
        self.assertTrue(out["fired"])
        self.assertEqual(out["actionable"], [], "standing conditions forced an action on a limit change")
        checks = out.get("check_items", [])
        self.assertTrue(any("device down: nuc2" in a.lower() for a in checks), checks)
        self.assertTrue(any("queued work waiting" in a.lower() for a in checks), checks)
        prompt = self.sink.calls[0][0]
        self.assertNotIn("ACTIONABLE ITEMS", prompt)
        self.assertIn("CHECK FIRST", prompt)
        self.assertIn("no action needed", prompt)
        self.assertIn("Never reply [SILENT]", prompt)

    def test_queued_rise_from_status_file_is_actionable(self):
        e = self.engine()
        e.poll()
        (self.dir / "device-router-status.json").write_text(
            '{"running": true, "queued": 2, "devices": {"nuc": "70% RAM", "nuc2": "on"}}',
            encoding="utf-8")
        self.now[0] += 120
        out = e.poll()
        self.assertTrue(out["fired"])
        self.assertTrue(any("queued work waiting for a worker (2)" in a for a in out["actionable"]),
                        out["actionable"])

    def test_malformed_devices_value_does_not_crash_the_wake(self):
        (self.dir / "device-router-status.json").write_text(
            '{"running": true, "queued": 0, "devices": ["nuc2", "offline"]}', encoding="utf-8")
        lim = Path(self.cfg["limits_claude"])
        lim.write_text("read_at_pt=2026-12-25T20:00:00-08:00\nfive_hour_used=22.4\n", encoding="utf-8")
        e = self.engine()
        e.poll()
        lim.write_text("read_at_pt=2026-12-25T20:02:00-08:00\nfive_hour_used=97.0\n", encoding="utf-8")
        self.now[0] += 120
        out = e.poll()
        self.assertTrue(out["fired"])
        self.assertEqual(E.actionable_items(["fleet: x"], {"devices": {"devices": ["nuc2"]}}), [])
        self.assertEqual(E.check_items({"devices": {"devices": ["nuc2"]}}, None), [])
        self.assertEqual(E.check_items({"devices": {"devices": "offline"}}, None), [])

    def test_claude_limit_values_shape_and_legacy_5h_fallback_strips_timestamps(self):
        keyfile = self.dir / "claude-kv.txt"
        keyfile.write_text("read_at_pt=2026-12-25T20:00:00-08:00\nfive_hour_used=22.4\n"
                           "seven_day_used=10.1\n", encoding="utf-8")
        got = E._claude_limit(str(keyfile))
        self.assertEqual(got, {"values": {"five_hour_used": "22.4", "seven_day_used": "10.1"}})
        self.assertNotIn("text", got)
        # builtin_snapshot carries the values shape under limits.claude
        self.cfg["limits_claude"] = str(keyfile)
        snap = E.builtin_snapshot(self.cfg)
        self.assertEqual(snap["limits"]["claude"]["values"]["five_hour_used"], "22.4")
        self.assertNotIn("text", snap["limits"]["claude"])
        # legacy plain-text 5h fallback strips timestamps so a poll rewrite is identical
        legacy = self.dir / "claude-legacy.txt"
        legacy.write_text("Claude 5 hour limit 22% read at 2026-12-25T20:00:00-08:00\n", encoding="utf-8")
        first = E._claude_limit(str(legacy))
        self.assertIn("5 hour", first["text"])
        self.assertNotIn("2026-12-25T20:00:00", first["text"])
        self.assertIn("<t>", first["text"])
        legacy.write_text("Claude 5 hour limit 22% read at 2026-12-25T20:02:00-08:00\n", encoding="utf-8")
        self.assertEqual(E._claude_limit(str(legacy)), first)

    def test_legacy_5h_timestamp_only_rewrite_is_not_a_wake(self):
        lim = Path(self.cfg["limits_claude"])
        lim.write_text("Claude 5 hour limit 22% read at 2026-12-25T20:00:00-08:00\n", encoding="utf-8")
        e = self.engine()
        e.poll()
        lim.write_text("Claude 5 hour limit 22% read at 2026-12-25T20:02:00-08:00\n", encoding="utf-8")
        self.now[0] += 120
        out = e.poll()
        self.assertFalse(out["fired"], out.get("changes"))
        self.assertEqual(out["suppressed"], "no_change")

    def test_classifier_structured_states_and_negative_cases(self):
        # device change TO offline is new work
        self.assertEqual(E.actionable_items(["devices.devices.nuc2: on -> offline"]),
                         ["devices.devices.nuc2: on -> offline"])
        # new inbox handoff is new work
        self.assertEqual(E.actionable_items(["nudge:handoff:handoff-7.json"]),
                         ["new work waiting in the inbox: handoff-7.json"])
        # standing snapshot conditions are checks, not mandatory action
        self.assertEqual(E.actionable_items(["fleet: line added: nothing"], {"router": {"queued": 2}}), [])
        self.assertTrue(any("queued work waiting" in a
                            for a in E.check_items({"router": {"queued": 2}}, None)))
        # harmless prose (including words like off/error/failed/blocked) is never actionable
        self.assertEqual(E.actionable_items(["fleet: line added: ok"]), [])
        self.assertEqual(E.actionable_items(["fleet: line added: signed off, no error"]), [])
        self.assertEqual(E.actionable_items(["fleet: line added: 0 failed, 0 blocked"]), [])
        self.assertEqual(E.actionable_items(["fleet: line removed: device offline -> (absent)"]), [])
        # removed values mean the problem cleared
        self.assertEqual(E.actionable_items(["devices.devices.nuc2: offline -> (absent)"]), [])
        # state transitions: to a good state is NOT actionable, to a bad state IS
        self.assertEqual(E.actionable_items(["nudge:jobdir_state:job job-a state blocked->done"]), [])
        self.assertEqual(E.actionable_items(["nudge:jobdir_state:job job-a state queued->running"]), [])
        self.assertEqual(E.actionable_items(["nudge:result_state:result W-2 state running->done"]), [])
        self.assertTrue(E.actionable_items(["nudge:jobdir_state:job job-a state queued->blocked"]))
        # bare structured state-key lines (no arrow) are still classified by their state token
        self.assertEqual(E.actionable_items(["nudge:result_state:result W-2 done"]), [])
        self.assertEqual(E.actionable_items(["nudge:result_state:result W-2 passed"]), [])
        self.assertEqual(E.actionable_items(["nudge:jobdir_state:job job-a finished"]), [])
        self.assertTrue(E.actionable_items(["nudge:result_state:result W-2 failed"]))
        self.assertTrue(E.actionable_items(["nudge:jobdir_state:job job-a blocked"]))
        self.assertTrue(E.actionable_items(["resultwatch.job:W-9 job:state: (absent) -> blocked"]))
        # successful result is informational, failing verdict is actionable
        self.assertEqual(E.actionable_items(["result:W-2 done"]), [])
        self.assertEqual(E.actionable_items(["nudge:result:W-2 done"]), [])
        self.assertEqual(E.actionable_items(["result:W-2 verdict: pass"]), [])
        self.assertTrue(E.actionable_items(["result:W-2 verdict: fail"]))
        # hyper lines: done/fixed work is informational, "needs" work is actionable
        self.assertEqual(E.actionable_items(["Hyper: fixed nuc2 (12:00:00 PT)"]), [])
        self.assertEqual(E.actionable_items(["Hyper: started next todo t-2 (12:00:00 PT)"]), [])
        self.assertEqual(E.actionable_items(["Hyper change: jobs"]), [])
        self.assertTrue(E.actionable_items(["Hyper: needs fix nuc2 (12:00:00 PT)"]))

    def test_completed_result_with_descriptive_heading_is_informational(self):
        # An ordinary completed result whose heading has no recognized terminal suffix must
        # stay informational, never mandatory live action.
        self.assertEqual(E._result_heading_item("result:W-9 nightly cleanup report"), None)
        self.assertEqual(E.actionable_items(["result:W-9 nightly cleanup report"]), [])
        self.assertEqual(E.actionable_items(["nudge:result:W-9 weekly digest summary"]), [])
        # End-to-end polling: a new descriptive result heading must not become actionable.
        e = self.engine()
        e.poll()
        Path(self.cfg["results"]).write_text(
            "## W-1 done\n- something finished\n## W-9 nightly cleanup report\n- all clear\n",
            encoding="utf-8")
        self.now[0] += 120
        out = e.poll()
        self.assertTrue(out["fired"], out)
        self.assertEqual(out["actionable"], [], out["actionable"])
        # A recognized actionable state token in the heading is still actionable.
        self.assertTrue(E.actionable_items(["result:W-9 job blocked"]))
        self.assertTrue(E.actionable_items(["result:W-9 job failed"]))

    def test_unknown_nudge_event_is_informational(self):
        # Unknown nudge: event types are informational, never mandatory action.
        self.assertEqual(E.actionable_items(["nudge:mystery:something happened"]), [])
        self.assertEqual(E.actionable_items(["nudge:weird_event:payload"]), [])
        # Recognized actionable nudge kinds still work.
        self.assertTrue(E.actionable_items(["nudge:handoff:handoff-7.json"]))
        self.assertTrue(E.actionable_items(["nudge:jobdir_state:job job-a blocked"]))

    def test_device_on_to_down_transition_is_actionable_end_to_end(self):
        # End-to-end polling: a device that goes from "on" to "down" through the actual
        # snapshot file must be detected as an actionable change (not normalized to "on").
        (self.dir / "device-router-status.json").write_text(
            '{"running": true, "queued": 0, "devices": {"nuc": "70% RAM", "nuc2": "on"}}',
            encoding="utf-8")
        e = self.engine()
        e.poll()
        (self.dir / "device-router-status.json").write_text(
            '{"running": true, "queued": 0, "devices": {"nuc": "70% RAM", "nuc2": "down"}}',
            encoding="utf-8")
        self.now[0] += 120
        out = e.poll()
        self.assertTrue(out["fired"], out)
        self.assertTrue(any("devices.devices.nuc2" in a for a in out["actionable"]), out["actionable"])
        self.assertTrue(any("device down: nuc2" in a.lower() for a in out.get("check_items", [])), out)
        self.assertEqual(E._devices_from({"devices": {"nuc2": "down"}}), {"nuc2": "off"})
        self.assertEqual(E._devices_from({"devices": {"nuc2": "on"}}), {"nuc2": "on"})

    def test_device_normalization_recognizes_inactive_tokens(self):
        # Token matching covers offline/down/off without matching words that merely contain them.
        self.assertEqual(E._devices_from({"devices": {"a": "offline", "b": "down", "c": "off"}}),
                         {"a": "off", "b": "off", "c": "off"})
        self.assertEqual(E._devices_from({"devices": {"a": "on", "b": "70% RAM", "c": "downstream"}}),
                         {"a": "on", "b": "on", "c": "on"})


if __name__ == "__main__":
    unittest.main()
