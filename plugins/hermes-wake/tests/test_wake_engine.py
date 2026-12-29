"""Integration and edge-case tests for the staged hermes-wake package.

Run from the package folder:
    python -m unittest discover -s tests -p "test_wake_*.py" -v

Covers the full edge-case list: missing files, corrupt note, quiet hours, double wake,
no chat line on wake, 5-minute tick, instant nudges, smart filter, watcher field coverage.
"""
from __future__ import annotations

import ast
import json
import shutil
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
    def __init__(self, ok=True):
        self.calls = []
        self.ok = ok

    def __call__(self, prompt, meta):
        self.calls.append((prompt, meta))
        return self.ok


def make_clean_note(path):
    note = WN.new_note(datetime(2026, 12, 25, 20, 0, tzinfo=PACIFIC))
    WN.add_todo(
        note,
        WN.Todo(id="t-001", title="check wake plugin", priority="P1", boss_set=True,
                boss_priority_raw="today", due="2026-12-25", status="open"),
        WN.TaskDetail(id="t-001", goal="stage the plugin", steps=["run tests"],
                      done_when="tests pass", updated=WN.fmt_stamp(datetime(2026, 12, 25, 20, 0, tzinfo=PACIFIC))),
    )
    WN.add_background_item(note, WN.BackgroundItem(
        id="bg-001", date="2026-12-25", kind="fyi", text="watcher cron healthy"))
    WN.append_session_note(note, "2026-12-25 19:40 PT (session s-1)", ["- did: read contract"])
    res = WN.save_note(path, note, now=datetime(2026, 12, 25, 20, 0, tzinfo=PACIFIC))
    assert res.ok, res.reason


def make_env(tmp, note=True):
    (tmp / "inbox").mkdir()
    (tmp / "inbox" / "old.json").write_text("{}", encoding="utf-8")
    note_path = tmp / "03-NOTES" / "HERMES-WAKE-NOTE.md"
    note_path.parent.mkdir()
    if note:
        make_clean_note(note_path)
    results = tmp / "RESULTS-FOR-HERMES.md"
    results.write_text("## W-1 done\n- something finished\n", encoding="utf-8")
    watch = tmp / "WATCH-STATE.json"
    watch.write_text(json.dumps({"prs": [{"number": 12, "isDraft": True}]}), encoding="utf-8")
    (tmp / "TO-HERMES.md").write_text("- one line\n", encoding="utf-8")
    (tmp / "GOALS.md").write_text("- goal a\n", encoding="utf-8")
    (tmp / "device-router-status.json").write_text(
        json.dumps({"running": True, "queued": 0, "devices": {"nuc": "70% RAM", "nuc2": "offline"}}),
        encoding="utf-8")
    (tmp / "heartbeat.json").write_text(json.dumps({"at": 1}), encoding="utf-8")
    (tmp / "jobs.json").write_text(json.dumps({"jobs": [{"id": "c1", "name": "watch", "schedule": "*/15"}]}),
                                   encoding="utf-8")
    (tmp / "JOBS.md").write_text("| id | status |\n|---|---|\n| J-1 | overdue |\n", encoding="utf-8")
    (tmp / "FLEET.md").write_text("Updated: 2026-12-25 19:00 PT\n", encoding="utf-8")
    (tmp / "claude-limit.txt").write_text("Claude 5h used 8.8%\n", encoding="utf-8")
    cfg = {
        "interval_seconds": 300, "nudge_poll_seconds": 3600,
        "quiet_start_hour": 22, "quiet_end_hour": 7, "note_tz_offset": -8,
        "wake_note": str(note_path), "results": str(results), "inbox_dir": str(tmp / "inbox"),
        "watcher_state": str(watch), "to_hermes": str(tmp / "TO-HERMES.md"),
        "goals": str(tmp / "GOALS.md"), "device_status": str(tmp / "device-router-status.json"),
        "router_heartbeat": str(tmp / "heartbeat.json"), "cron_jobs": str(tmp / "jobs.json"),
        "jobs_md": str(tmp / "JOBS.md"), "fleet_md": str(tmp / "FLEET.md"),
        "results_dir": str(tmp), "limits_claude": str(tmp / "claude-limit.txt"),
        "limits_opencode": str(tmp / "missing.txt"), "collector_bin": "",
        "collector_config": "", "collector_timeout_s": 5,
    }
    return cfg, note_path


class EngineBase(unittest.TestCase):
    def setUp(self):
        self.tmpd = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmpd.name)
        self.cfg, self.note_path = make_env(self.dir)
        self.sink = Sink()
        self.snap = {"prs": {"count": 1, "items": ["#12d"]}, "devices": {"devices": {"nuc": "on"}},
                     "wake_note": {"present": True}}

    def tearDown(self):
        self.tmpd.cleanup()

    def engine(self, snapfn=None, ts=pt_ts(20, 0)):
        fn = snapfn or (lambda cfg: dict(self.snap))
        e = E.WakeEngine(self.sink, cfg=self.cfg, clock=lambda: ts, note_module=WN,
                         snapshot_provider=fn, state_path=str(self.dir / "state" / "wake-state.json"))
        return e


class CadenceTest(EngineBase):
    def test_1_timer_fires_at_300_only(self):
        now = [pt_ts(20, 0)]
        e = E.WakeEngine(self.sink, cfg=self.cfg, clock=lambda: now[0], note_module=WN,
                         snapshot_provider=lambda c: dict(self.snap),
                         state_path=str(self.dir / "state" / "wake-state.json"))
        prime = e.poll()
        self.assertFalse(prime["fired"])
        self.assertEqual(prime["suppressed"], "baseline")
        self.assertEqual(e.sink_calls, 0)
        self.snap["devices"] = {"devices": {"nuc": "on", "nuc2": "on"}}  # real change
        now[0] += 299
        self.assertIsNone(e.poll())
        now[0] += 1
        out = e.poll()
        self.assertTrue(out["fired"])
        self.assertEqual(out["reason"], "timer")
        self.assertEqual(out["injected"], True)
        self.assertEqual(e.sink_calls, 1)
        self.assertEqual(len(self.sink.calls), 1)
        self.assertTrue(self.sink.calls[0][0].startswith("[WAKE hidden timer "))
        now[0] += 10
        self.assertIsNone(e.poll())
        print("5-minute tick: t+0 baseline suppressed, t+299 None, t+300 fired, sink_calls=1")

    def test_2_no_change_is_suppressed(self):
        now = [pt_ts(20, 0)]
        e = E.WakeEngine(self.sink, cfg=self.cfg, clock=lambda: now[0], note_module=WN,
                         snapshot_provider=lambda c: dict(self.snap), state_path=str(self.dir / "s.json"))
        e.poll()
        now[0] += 300
        out = e.poll()
        self.assertFalse(out["fired"])
        self.assertEqual(out["suppressed"], "no_change")
        self.assertEqual(e.sink_calls, 0)

    def test_3_volatile_keys_are_ignored(self):
        now = [pt_ts(20, 0)]
        current = dict(self.snap)
        e = E.WakeEngine(self.sink, cfg=self.cfg, clock=lambda: now[0], note_module=WN,
                         snapshot_provider=lambda c: dict(current), state_path=str(self.dir / "s.json"))
        e.poll()
        current.update({"collected_at_pt": "later", "fetched_at": 999, "ts": 5})
        now[0] += 300
        out = e.poll()
        self.assertFalse(out["fired"])
        self.assertEqual(out["suppressed"], "no_change")
        self.assertEqual(e.sink_calls, 0)


class NudgeTest(EngineBase):
    def test_handoff_nudge_fires_instantly(self):
        now = [pt_ts(20, 0)]
        e = E.WakeEngine(self.sink, cfg=self.cfg, clock=lambda: now[0], note_module=WN,
                         snapshot_provider=lambda c: dict(self.snap), state_path=str(self.dir / "s.json"))
        e.poll()
        (self.dir / "inbox" / "handoff-99.json").write_text('{"goal": "x"}', encoding="utf-8")
        now[0] += 1
        out = e.poll()
        self.assertTrue(out["fired"])
        self.assertIn("nudge:handoff:handoff-99.json", out["reason"])
        self.assertEqual(e.sink_calls, 1)
        # unchanged rescan is silent
        self.assertIsNone(e.poll())

    def test_nudge_wake_carries_scan_change_and_saves_after_delivery(self):
        import wake_signals as WS
        now = [pt_ts(20, 0)]
        calls = []
        state = {"wake": False}
        real_scan = WS.scan
        real_save = WS.save_scan_state
        import inspect
        self.assertIn("save", inspect.signature(real_scan).parameters,
                      "real wake_signals.scan must accept save= for peek scans")
        self.assertTrue(callable(real_save), "real wake_signals.save_scan_state must exist")
        self.assertGreaterEqual(len(inspect.signature(real_save).parameters), 2,
                                "real save_scan_state must take (cfg, decision)")
        saved = []
        def fake_scan(cfg, now=None, save=True):
            calls.append(save)
            if state["wake"]:
                return {"wake": True, "summary": "job_state: W-9 failed", "exempt": "broken",
                        "signals": [{"type": "job_state", "milestone": True,
                                     "text": "job_state: W-9 failed"}],
                        "_state": {"results": "W-9 failed"}}
            return {"wake": False, "summary": "", "signals": [], "_state": {}}
        def fake_save(cfg, dec):
            saved.append(dec)
            return True
        WS.scan = fake_scan
        WS.save_scan_state = fake_save
        try:
            e = E.WakeEngine(self.sink, cfg=self.cfg, clock=lambda: now[0], note_module=WN,
                             snapshot_provider=lambda c: dict(self.snap), state_path=str(self.dir / "s.json"))
            e.poll()
            state["wake"] = True
            e.nudge("boss_message:scan1", "hi")
            now[0] += 1
            out = e.poll()
            self.assertTrue(out["fired"])
            self.assertIn("job_state: W-9 failed", out["changes"])
            self.assertIn("job_state: W-9 failed", self.sink.calls[-1][0])
            self.assertEqual(calls[-1], False, "delivery must persist the scanned snapshot, not re-scan")
            self.assertEqual(len(saved), 1, "scan state saved after delivery")
            # failed delivery must not consume the scan milestone
            state["wake"] = True
            self.sink.ok = False
            e.nudge("boss_message:scan2", "hi2")
            now[0] += 1
            fail = e.poll()
            self.assertFalse(fail["fired"])
            self.assertEqual(len(saved), 1, "failed delivery must not save scan state")
        finally:
            WS.scan = real_scan
            WS.save_scan_state = real_save
            self.sink.ok = True

    def test_result_nudge_fires(self):
        now = [pt_ts(20, 0)]
        e = E.WakeEngine(self.sink, cfg=self.cfg, clock=lambda: now[0], note_module=WN,
                         snapshot_provider=lambda c: dict(self.snap), state_path=str(self.dir / "s.json"))
        e.poll()
        res = Path(self.cfg["results"])
        res.write_text("## W-2 done\n" + res.read_text(encoding="utf-8"), encoding="utf-8")
        now[0] += 1
        out = e.poll()
        self.assertTrue(out["fired"])
        self.assertIn("result:W-2 done", out["reason"])

    def test_direct_boss_nudge_and_duplicate_drop(self):
        now = [pt_ts(20, 0)]
        e = E.WakeEngine(self.sink, cfg=self.cfg, clock=lambda: now[0], note_module=WN,
                         snapshot_provider=lambda c: dict(self.snap), state_path=str(self.dir / "s.json"))
        e.poll()
        e.nudge("boss_message:abc", "hi")
        now[0] += 1
        out = e.poll()
        self.assertTrue(out["fired"])
        e.nudge("boss_message:abc", "hi")
        now[0] += 1
        dup = e.poll()
        self.assertFalse(dup["fired"])
        self.assertEqual(dup["suppressed"], "duplicate_event")
        self.assertEqual(e.sink_calls, 1)

    def test_nudge_blocks_timer_double_wake_same_window(self):
        now = [pt_ts(20, 0)]
        e = E.WakeEngine(self.sink, cfg=self.cfg, clock=lambda: now[0], note_module=WN,
                         snapshot_provider=lambda c: dict(self.snap), state_path=str(self.dir / "s.json"))
        e.poll()
        e.nudge("boss_message:z", "hi")
        now[0] += 1
        self.assertTrue(e.poll()["fired"])
        now[0] += 299  # t+300, 299s after the nudge
        self.snap["devices"] = {"devices": {"nuc": "on", "nuc2": "on"}}
        out = e.poll()
        self.assertFalse(out["fired"])
        self.assertEqual(out["suppressed"], "already_woke_this_window")
        self.assertEqual(e.sink_calls, 1)
        now[0] += 300
        out2 = e.poll()
        self.assertTrue(out2["fired"])
        self.assertEqual(out2["reason"], "timer")
        self.assertEqual(e.sink_calls, 2)

    def test_distinct_new_event_fires_same_window(self):
        now = [pt_ts(20, 0)]
        e = E.WakeEngine(self.sink, cfg=self.cfg, clock=lambda: now[0], note_module=WN,
                         snapshot_provider=lambda c: dict(self.snap), state_path=str(self.dir / "s.json"))
        e.poll()
        e.nudge("boss_message:a", "a")
        now[0] += 1
        self.assertTrue(e.poll()["fired"])
        e.nudge("boss_message:b", "b")
        now[0] += 1
        self.assertTrue(e.poll()["fired"])
        self.assertEqual(e.sink_calls, 2)


class QuietHoursTest(EngineBase):
    def test_boundaries(self):
        self.assertFalse(E.in_quiet_hours(pt_ts(21, 59)))
        self.assertTrue(E.in_quiet_hours(pt_ts(22, 0)))
        self.assertTrue(E.in_quiet_hours(pt_ts(6, 59)))
        self.assertFalse(E.in_quiet_hours(pt_ts(7, 0)))

    def test_quiet_suppresses_timer(self):
        # no due todos and no finished report: nothing exempts the quiet window
        WN.save_note(self.note_path, WN.new_note(datetime(2026, 12, 25, 23, 30, tzinfo=PACIFIC)),
                     now=datetime(2026, 12, 25, 23, 30, tzinfo=PACIFIC))
        now = [pt_ts(23, 30)]
        e = E.WakeEngine(self.sink, cfg=self.cfg, clock=lambda: now[0], note_module=WN,
                         snapshot_provider=lambda c: dict(self.snap), state_path=str(self.dir / "s.json"))
        e.poll()
        now[0] += 300
        out = e.poll()
        self.assertFalse(out["fired"])
        self.assertEqual(out["suppressed"], "quiet_hours")
        self.assertEqual(e.sink_calls, 0)

    def test_quiet_exempt_finished_report(self):
        note = WN.load_note(self.note_path, now=datetime(2026, 12, 25, 23, 30, tzinfo=PACIFIC)).note
        WN.add_background_item(note, WN.BackgroundItem(
            id="bg-002", date="2026-12-25", kind="reminder", text="Finished report ready for Boss"))
        WN.save_note(self.note_path, note, now=datetime(2026, 12, 25, 23, 30, tzinfo=PACIFIC))
        now = [pt_ts(23, 30)]
        e = E.WakeEngine(self.sink, cfg=self.cfg, clock=lambda: now[0], note_module=WN,
                         snapshot_provider=lambda c: dict(self.snap), state_path=str(self.dir / "s.json"))
        e.poll()
        now[0] += 300
        out = e.poll()
        self.assertTrue(out["fired"])
        self.assertIn("quiet_exemption:finished_report", out["changes"])
        self.assertEqual(e.sink_calls, 1)

    def test_quiet_exempt_due_item(self):
        today = datetime(2026, 12, 25, 23, 30, tzinfo=PACIFIC).date()
        note = WN.new_note(datetime(2026, 12, 25, 23, 30, tzinfo=PACIFIC))
        WN.add_todo(note,
                    WN.Todo(id="t-9", title="due now", due="2026-12-25", status="open"),
                    WN.TaskDetail(id="t-9", goal="finish", updated=WN.fmt_stamp(datetime(2026, 12, 25, 23, 30, tzinfo=PACIFIC))))
        WN.save_note(self.note_path, note, now=datetime(2026, 12, 25, 23, 30, tzinfo=PACIFIC), today=today)
        now = [pt_ts(23, 30)]
        e = E.WakeEngine(self.sink, cfg=self.cfg, clock=lambda: now[0], note_module=WN,
                         snapshot_provider=lambda c: dict(self.snap), state_path=str(self.dir / "s.json"))
        e.poll()
        now[0] += 300
        out = e.poll()
        self.assertTrue(out["fired"])
        self.assertIn("quiet_exemption:due_item", out["changes"])

    def test_quiet_exempt_from_snapshot_flag(self):
        snap = dict(self.snap, quiet_exempt={"finished_report": True})
        now = [pt_ts(23, 0)]
        e = E.WakeEngine(self.sink, cfg=self.cfg, clock=lambda: now[0], note_module=WN,
                         snapshot_provider=lambda c: dict(snap), state_path=str(self.dir / "s.json"))
        e.poll()
        now[0] += 300
        out = e.poll()
        self.assertTrue(out["fired"])
        self.assertIn("quiet_exemption:finished_report", out["changes"])


class EdgeCaseTest(EngineBase):
    def test_missing_note_file(self):
        self.note_path.unlink()
        now = [pt_ts(20, 0)]
        e = E.WakeEngine(self.sink, cfg=self.cfg, clock=lambda: now[0], note_module=WN,
                         snapshot_provider=lambda c: dict(self.snap), state_path=str(self.dir / "s.json"))
        prime = e.poll()
        self.assertEqual(prime["note_status"], "missing")
        self.assertTrue(self.note_path.exists())
        now[0] += 300
        self.snap["devices"] = {"devices": {"nuc": "on", "nuc2": "on"}}
        out = e.poll()
        self.assertTrue(out["fired"])
        self.assertTrue(self.note_path.exists())

    def test_corrupt_note_file(self):
        self.note_path.write_bytes(b"\x00\xff\xfe garbage {{{ no frontmatter")
        now = [pt_ts(20, 0)]
        e = E.WakeEngine(self.sink, cfg=self.cfg, clock=lambda: now[0], note_module=WN,
                         snapshot_provider=lambda c: dict(self.snap), state_path=str(self.dir / "s.json"))
        prime = e.poll()
        self.assertEqual(prime["note_status"], "corrupt")
        backups = list(self.note_path.parent.glob("*.corrupt-*.bak"))
        self.assertTrue(backups, "corrupt bytes must be kept in a .bak file")
        now[0] += 300
        self.snap["devices"] = {"devices": {"nuc": "on", "nuc2": "on"}}
        out = e.poll()
        self.assertTrue(out["fired"])
        self.assertTrue(WN.load_note(self.note_path).note is not None)

    def test_missing_all_files_still_runs(self):
        for path in list(self.dir.glob("*.md")) + list(self.dir.glob("*.json")):
            if path.name != "old.json":
                path.unlink()
        shutil.rmtree(self.dir / "inbox")
        cfg = dict(self.cfg, watcher_state=str(self.dir / "nope.json"),
                   device_status=str(self.dir / "nope2.json"),
                   wake_note=str(self.dir / "no-such" / "note.md"))
        now = [pt_ts(20, 0)]
        e = E.WakeEngine(self.sink, cfg=cfg, clock=lambda: now[0], note_module=WN,
                         state_path=str(self.dir / "s.json"))
        self.assertFalse(e.poll()["fired"])
        now[0] += 300
        out = e.poll()
        self.assertFalse(out["fired"])
        self.assertEqual(out["suppressed"], "no_change")
        self.assertTrue(out["hidden"])

    def test_no_chat_line_on_wake(self):
        now = [pt_ts(20, 0)]
        e = E.WakeEngine(self.sink, cfg=self.cfg, clock=lambda: now[0], note_module=WN,
                         snapshot_provider=lambda c: dict(self.snap), state_path=str(self.dir / "s.json"))
        e.poll()
        now[0] += 300
        self.snap["devices"] = {"devices": {"nuc": "on", "nuc2": "on"}}
        out = e.poll()
        self.assertTrue(out["fired"])
        self.assertTrue(all(meta.get("hidden") is True for _p, meta in self.sink.calls))
        self.assertEqual(e.chat_calls, [])
        for path in (ROOT / "wake_engine.py", ROOT / "__init__.py"):
            src = path.read_text(encoding="utf-8")
            tree = ast.parse(src)
            names = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
            self.assertNotIn("post_message", names, f"visible post in {path.name}")
            if path.name == "wake_engine.py":
                self.assertNotIn("inject_message", names)

    def test_note_write_back_does_not_self_trigger(self):
        now = [pt_ts(20, 0)]
        e = E.WakeEngine(self.sink, cfg=self.cfg, clock=lambda: now[0], note_module=WN,
                         snapshot_provider=lambda c: dict(self.snap), state_path=str(self.dir / "s.json"))
        e.poll()
        now[0] += 300
        self.snap["devices"] = {"devices": {"nuc": "on", "nuc2": "on"}}
        out = e.poll()
        self.assertTrue(out["fired"])
        self.assertTrue(out["note_written"])
        text = self.note_path.read_text(encoding="utf-8")
        self.assertIn("(wake)", text)
        now[0] += 300
        out2 = e.poll()
        self.assertFalse(out2["fired"])
        self.assertEqual(out2["suppressed"], "no_change")

    def test_watcher_fields_in_builtin_snapshot(self):
        snap = E.builtin_snapshot(self.cfg)
        for field in E.WATCHER_FIELDS:
            self.assertIn(field, snap, f"watcher field missing: {field}")

    def test_guard_state_roundtrip(self):
        g = E.WakeGuard(window_seconds=300)
        g.nudge_check("ev1")
        g.record_wake(1000.0)
        st = g.export_state()
        g2 = E.WakeGuard(window_seconds=300)
        g2.import_state(st)
        self.assertEqual(g2.nudge_check("ev1"), (False, "duplicate_event"))
        self.assertEqual(g2.timer_block(1100.0), "already_woke_this_window")
        self.assertIsNone(g2.timer_block(1400.0))

    def test_filter_state_roundtrip(self):
        f = E.SmartFilter()
        f.set_baseline({"a": 1})
        f2 = E.SmartFilter()
        f2.import_state(f.export_state())
        changed, changes, _ = f2.diff({"a": 1})
        self.assertFalse(changed)


if __name__ == "__main__":
    unittest.main()
