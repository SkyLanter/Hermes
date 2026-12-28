"""A refused timer wake delivery must not consume the hyper proactive or hyper active state.

The hyper tick runs before sink delivery: HyperProactive marks the candidate handled and
hyper_active advances its snapshot signatures. When the sink refuses the delivery, the
engine retries after the backoff; the hyper state must be restored so the retry still
carries the hyper line instead of being suppressed as no_change.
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
