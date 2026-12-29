"""A refused timer wake delivery must not re-run hyper actions or consume the hyper line.

The hyper tick runs before sink delivery: HyperProactive marks the candidate handled and
hyper_active advances its snapshot signatures. When the sink refuses the delivery, the
execution and dedupe state stays advanced and the undelivered hyper line is saved as
pending, so the retry re-sends that text without running the action again.
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import wake_engine as E  # noqa: E402
import test_wake_engine as T  # noqa: E402


class Sink:
    def __init__(self, ok=False):
        self.ok = ok
        self.calls = []

    def __call__(self, prompt, meta):
        self.calls.append((prompt, meta))
        return self.ok


class HyperDeliveryRetryTest(unittest.TestCase):
    def make_engine(self, d, sink, snap, **extra):
        cfg, _note = T.make_env(d)
        cfg.update({"interval_seconds": 300, "nudge_poll_seconds": 3600,
                    "delivery_retry_seconds": 60})
        cfg.update(extra)
        return E.WakeEngine(sink, cfg=cfg, note_module=T.WN,
                            snapshot_provider=lambda c: json.loads(json.dumps(snap)),
                            state_path=str(d / "state" / "wake-state.json"))

    def test_refused_delivery_retries_with_hyper_proactive_line(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            snap = {"prs": {"count": 1, "items": []},
                    "devices": {"devices": {"nuc": "on", "nuc2": "down"}},
                    "wake_note": {"present": True}}
            sink = Sink(ok=False)
            eng = self.make_engine(d, sink, snap, hyper_proactive=True)
            t0 = T.pt_ts(20, 0)
            eng.prime(t0)
            first = eng.poll(t0 + 300)
            self.assertEqual(first.get("suppressed"), "delivery_failed", first)
            self.assertTrue(any("Hyper: needs fix nuc2" in str(c) for c in first.get("changes", [])),
                            first.get("changes"))
            sink.ok = True
            second = eng.poll(t0 + 300 + 61)
            self.assertTrue(second.get("fired"), second)
            self.assertTrue(any("Hyper: needs fix nuc2" in str(c) for c in second.get("changes", [])),
                            second.get("changes"))
            self.assertEqual(len(sink.calls), 2)

    def test_refused_delivery_retries_with_hyper_active_change(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            snap = {"prs": {"count": 1, "items": []},
                    "devices": {"devices": {"nuc": "on"}},
                    "queue": {"count": 1},
                    "wake_note": {"present": True}}
            sink = Sink(ok=True)
            eng = self.make_engine(d, sink, snap, hyper_proactive=False)
            t0 = T.pt_ts(20, 0)
            eng.prime(t0)
            eng.poll(t0 + 300)  # baseline for hyper_active, no change yet
            snap["queue"] = {"count": 2}
            sink.ok = False
            first = eng.poll(t0 + 600)
            self.assertEqual(first.get("suppressed"), "delivery_failed", first)
            self.assertTrue(any("Hyper change:" in str(c) and "queue" in str(c)
                                for c in first.get("changes", [])), first.get("changes"))
            sink.ok = True
            second = eng.poll(t0 + 600 + 61)
            self.assertTrue(second.get("fired"), second)
            self.assertTrue(any("Hyper change:" in str(c) and "queue" in str(c)
                                for c in second.get("changes", [])), second.get("changes"))

    def test_refused_delivery_runs_action_once_and_resends_pending_line(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            snap = {"prs": {"count": 1, "items": []},
                    "devices": {"devices": {"nuc": "on", "nuc2": "down"}},
                    "wake_note": {"present": True}}
            sink = Sink(ok=False)
            acted = []

            def actor(kind, target):
                acted.append((kind, target))
                return True

            eng = self.make_engine(d, sink, snap, hyper_proactive=True, hyper_act=actor)
            t0 = T.pt_ts(20, 0)
            eng.prime(t0)
            first = eng.poll(t0 + 300)
            self.assertEqual(first.get("suppressed"), "delivery_failed", first)
            expected = [("fix", "nuc2"), ("start_next_todo", "t-001")]
            self.assertEqual(acted, expected)
            line = next(str(c) for c in first.get("changes", []) if "Hyper:" in str(c))
            self.assertIn("fixed nuc2", line)
            self.assertIn("started next todo t-001", line)
            # A poll during the delivery backoff must not reach the tick, re-run the action,
            # or consume the pending hyper line.
            self.assertIsNone(eng.poll(t0 + 300 + 30))
            self.assertEqual(acted, expected)
            sink.ok = True
            second = eng.poll(t0 + 300 + 61)
            self.assertTrue(second.get("fired"), second)
            self.assertIn(line, [str(c) for c in second.get("changes", [])])
            self.assertEqual(acted, expected)
            self.assertEqual(len(sink.calls), 2)
            # The pending line is cleared once delivered: a later tick neither re-sends nor re-acts.
            third = eng.poll(t0 + 600 + 61)
            self.assertFalse(third.get("fired"), third)
            self.assertEqual(acted, expected)
            self.assertEqual(len(sink.calls), 2)

    def test_suppressed_tick_keeps_hyper_line_pending(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            snap = {"prs": {"count": 1, "items": []},
                    "devices": {"devices": {"nuc": "on", "nuc2": "down"}},
                    "wake_note": {"present": True}}
            sink = Sink(ok=True)
            acted = []

            def actor(kind, target):
                acted.append((kind, target))
                return True

            eng = self.make_engine(d, sink, snap, hyper_proactive=True, hyper_act=actor)
            t0 = T.pt_ts(20, 0)
            eng.prime(t0)
            full = eng._ensure_fields(dict(snap))
            hres = eng._hyper_tick(full, None, t0 + 300)
            line = hres["report"]
            self.assertIn("fixed nuc2", line)
            # A tick that returns without delivering (e.g. suppressed) must keep the line pending.
            eng._after_timer_delivery({"fired": False, "suppressed": "quiet_hours"}, line)
            self.assertEqual(eng.hyper_pending_line, line)
            hres2 = eng._hyper_tick(full, None, t0 + 360)
            self.assertEqual(hres2["report"], line)
            self.assertEqual(acted, [("fix", "nuc2")])

    def test_delivered_wake_keeps_hyper_state_advanced(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            snap = {"prs": {"count": 1, "items": []},
                    "devices": {"devices": {"nuc": "on", "nuc2": "down"}},
                    "wake_note": {"present": True}}
            sink = Sink(ok=True)
            eng = self.make_engine(d, sink, snap, hyper_proactive=True)
            t0 = T.pt_ts(20, 0)
            eng.prime(t0)
            first = eng.poll(t0 + 300)
            self.assertTrue(first.get("fired"), first)
            self.assertTrue(any("Hyper: needs fix nuc2" in str(c) for c in first.get("changes", [])),
                            first.get("changes"))
            second = eng.poll(t0 + 600)
            self.assertFalse(second.get("fired"), second)
            self.assertEqual(second.get("suppressed"), "no_change", second)
            self.assertEqual(len(sink.calls), 1)


if __name__ == "__main__":
    unittest.main()
