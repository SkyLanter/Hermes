"""Tests for the orchestrator report note (HERMES-ORCH-REPORT.md) scan and wake surface."""
from __future__ import annotations
import sys, tempfile, unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import wake_engine as E, wake_note as WN, wake_signals as WS  # noqa: E402
PT = timezone(timedelta(hours=-8))
NOON = datetime(2026, 12, 26, 12, 0, tzinfo=PT).timestamp()
NIGHT = datetime(2026, 12, 26, 23, 0, tzinfo=PT).timestamp()
BLOCKED = "2026-12-26 11:40 PT | W-1 | blocked | waiting on Boss approval"
FINISHED = "2026-12-26 23:05 PT | W-2 | finished | PR opened"

class Sink:
    def __init__(self): self.calls = []
    def __call__(self, prompt, meta): self.calls.append((prompt, meta)); return True

def make_clean_note(path):
    t = datetime(2026, 12, 25, 20, 0, tzinfo=PT)
    note = WN.new_note(t)
    WN.add_todo(note, WN.Todo(id="t-001", title="keep sections", priority="P1", boss_set=True,
                              boss_priority_raw="today", due="2026-12-25", status="open"),
                WN.TaskDetail(id="t-001", goal="g", steps=["s"], done_when="d", updated=WN.fmt_stamp(t)))
    WN.add_background_item(note, WN.BackgroundItem(id="bg-001", date="2026-12-25", kind="fyi", text="bg"))
    WN.append_session_note(note, "2026-12-25 19:40 PT (session s-1)", ["- did: t"])
    assert WN.save_note(path, note, now=t).ok

class TestOrchReportScan(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory(); self.d = Path(self.t.name)
        self.report = self.d / "HERMES-ORCH-REPORT.md"
        self.cfg = {"orch_report": str(self.report), "scan_state": str(self.d / "scan.json")}
    def tearDown(self): self.t.cleanup()
    def test_missing_file_no_crash(self):
        self.assertEqual(WS.scan(self.cfg, now=NOON)["reason"], "baseline")
        r2 = WS.scan(self.cfg, now=NOON)
        self.assertFalse(r2["wake"]); self.assertEqual(r2["reason"], "no_change")
    def test_new_blocked_line_wakes(self):
        self.report.write_text("# Orchestrator reports\n\n" + BLOCKED + "\n", encoding="utf-8")
        WS.scan(self.cfg, now=NOON)  # baseline: existing line does not wake
        self.assertFalse(WS.scan(self.cfg, now=NOON)["wake"])
        self.report.write_text(self.report.read_text(encoding="utf-8") + FINISHED + "\n", encoding="utf-8")
        r2 = WS.scan(self.cfg, now=NOON)
        self.assertTrue(r2["wake"]); self.assertEqual(r2["signal_type"], "orch_report")
        self.assertEqual(len(r2["signals"]), 1)
        sig = r2["signals"][0]
        self.assertEqual(sig["type"], "orch_report"); self.assertFalse(sig["broken"])
        self.assertIn("W-2", r2["summary"]); self.assertIn("finished", r2["summary"])
        self.assertNotIn("W-1", r2["summary"])
        self.assertFalse(WS.scan(self.cfg, now=NOON)["wake"])  # no duplicate
    def test_blocked_line_marks_broken(self):
        WS.scan(self.cfg, now=NOON)
        self.report.write_text(BLOCKED + "\n", encoding="utf-8")
        r = WS.scan(self.cfg, now=NOON)
        self.assertTrue(r["wake"]); self.assertTrue(r["signals"][0]["broken"])
    def test_finished_line_exempt_at_night(self):
        WS.scan(self.cfg, now=NIGHT)
        self.report.write_text(FINISHED + "\n", encoding="utf-8")
        r = WS.scan(self.cfg, now=NIGHT)
        self.assertTrue(r["wake"]); self.assertEqual(r["exempt"], "finished_report")
        self.assertFalse(r["signals"][0]["broken"])
    def test_finished_reason_mentioning_blocked_is_not_broken(self):
        WS.scan(self.cfg, now=NIGHT)
        self.report.write_text("2026-12-26 23:06 PT | W-3 | finished | earlier blocked item cleared\n", encoding="utf-8")
        r = WS.scan(self.cfg, now=NIGHT)
        self.assertTrue(r["wake"]); self.assertEqual(r["exempt"], "finished_report")
        self.assertFalse(r["signals"][0]["broken"])

class TestOrchReportEngine(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory(); d = self.d = Path(self.t.name)
        self.note_path = d / "HERMES-WAKE-NOTE.md"; make_clean_note(self.note_path)
        self.report = d / "HERMES-ORCH-REPORT.md"
        self.report.write_text("# Orchestrator reports\n", encoding="utf-8")
        self.cfg = {"interval_seconds": 300, "nudge_poll_seconds": 3600, "quiet_start_hour": 22,
                    "quiet_end_hour": 7, "note_tz_offset": -8, "wake_note": str(self.note_path),
                    "orch_report": str(self.report), "results": str(d / "none.md"), "inbox_dir": str(d / "inbox")}
        (d / "inbox").mkdir(); self.sink = Sink()
        self.now = [datetime(2026, 12, 25, 20, 0, tzinfo=PT).timestamp()]
    def tearDown(self): self.t.cleanup()
    def test_new_report_line_surfaces_hidden_and_keeps_wake_note_sections(self):
        e = E.WakeEngine(self.sink, cfg=self.cfg, clock=lambda: self.now[0], note_module=WN,
                         snapshot_provider=lambda c: {"prs": {"count": 0}, "wake_note": {"present": True}},
                         state_path=str(self.d / "state" / "wake-state.json"))
        e.prime(self.now[0])
        self.report.write_text(self.report.read_text(encoding="utf-8") + BLOCKED + "\n", encoding="utf-8")
        self.now[0] += 300
        res = e.poll(self.now[0])
        self.assertTrue(res["fired"]); self.assertEqual(len(self.sink.calls), 1)
        prompt, meta = self.sink.calls[0]
        self.assertIs(meta["hidden"], True)
        self.assertIn("orchestrator report", prompt); self.assertIn("W-1", prompt)
        self.assertEqual(e.chat_calls, [])
        text = self.note_path.read_text(encoding="utf-8")
        for title in WN.SECTION_TITLES: self.assertIn(title, text)
        self.assertIn("keep sections", text)

if __name__ == "__main__": unittest.main()
