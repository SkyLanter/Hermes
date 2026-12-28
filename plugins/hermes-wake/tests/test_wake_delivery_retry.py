"""A refused timer wake delivery must be retried even when wake_signals was the only trigger.

wake_signals.scan persists its snapshot before the engine delivers the wake. When the sink
refuses that delivery, the engine keeps the filter baseline uncommitted and retries after the
backoff. Restoring the pre-scan state keeps the scan milestone visible on the retry, so a
scan-only change (progress or orchestrator report) is not silently dropped as no_change.
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import wake_engine as E  # noqa: E402
import test_wake_signals as S  # noqa: E402


class Sink:
    def __init__(self, ok=False):
        self.ok = ok
        self.calls = []

    def __call__(self, prompt, meta):
        self.calls.append((prompt, meta))
        return self.ok


class DeliveryRetryScanTest(S.Base):
    def make_engine(self, sink):
        d = Path(self.t.name)
        cfg = dict(self.cfg)
        cfg.update({"interval_seconds": 120, "nudge_poll_seconds": 0.05,
                    "quiet_start_hour": 22, "quiet_end_hour": 7})
        return E.WakeEngine(sink, cfg=cfg, note_module=None, state_path=str(d / "eng-state.json"))

    def test_progress_only_change_delivery_refused_is_retried_not_dropped(self):
        sink = Sink(ok=False)
        eng = self.make_engine(sink)
        eng.prime(S.NOON)
        # Progress only: no heading, state or verdict change, so no nudge event fires and the
        # timer wake is triggered only by the wake_signals scan result.
        self.edit(self.results, "4/9", "5/9")
        first = eng.poll(S.NOON + 300)
        self.assertFalse(first["fired"])
        self.assertEqual(first.get("reason"), "timer")
        self.assertEqual(first.get("suppressed"), "delivery_failed")
        self.assertTrue(first.get("delivery_failed"))
        self.assertEqual(len(sink.calls), 1)
        sink.ok = True
        second = eng.poll(S.NOON + 300 + 61)  # after the 60 s retry backoff
        self.assertTrue(second["fired"], second)
        self.assertEqual(second.get("reason"), "timer")
        self.assertTrue(second["injected"])
        self.assertEqual(len(sink.calls), 2)
        self.assertTrue(any("5/9" in str(c) for c in second.get("changes", [])),
                        second.get("changes"))

    def test_quiet_hours_finished_report_delivery_refused_retries_with_exemption(self):
        d = Path(self.t.name)
        orch = d / "ORCH.md"
        orch.write_text("W-1 | goal | running\n", encoding="utf-8")
        self.cfg["orch_report"] = str(orch)
        S.WS.scan(self.cfg, now=S.NIGHT)
        sink = Sink(ok=False)
        eng = self.make_engine(sink)
        eng.prime(S.NIGHT)
        orch.write_text("W-1 | goal | finished\n", encoding="utf-8")
        first = eng.poll(S.NIGHT + 300)
        self.assertFalse(first["fired"])
        self.assertEqual(first.get("reason"), "timer")
        self.assertEqual(first.get("suppressed"), "delivery_failed")
        sink.ok = True
        second = eng.poll(S.NIGHT + 300 + 61)
        self.assertTrue(second["fired"], second)
        self.assertIn("quiet_exemption:finished_report", second.get("changes", []))
        self.assertEqual(len(sink.calls), 2)

    def test_suppressed_no_change_poll_keeps_scan_state(self):
        # Only a refused delivery restores the scan state; a normal quiet poll keeps its baseline.
        sink = Sink(ok=True)
        eng = self.make_engine(sink)
        eng.prime(S.NOON)
        out = eng.poll(S.NOON + 300)
        self.assertFalse(out["fired"])
        self.assertEqual(out.get("suppressed"), "no_change")
        before = Path(self.state).read_bytes()
        eng.poll(S.NOON + 301)
        self.assertEqual(Path(self.state).read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
