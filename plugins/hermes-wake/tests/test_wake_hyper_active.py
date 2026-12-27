"""Hyper active wake wiring in the live wake engine: every real snapshot change surfaces at once."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import wake_engine as E  # noqa: E402


class Sink:
    def __init__(self):
        self.calls = []

    def __call__(self, prompt, meta):
        self.calls.append((prompt, meta))
        return True


class HyperActiveWakeTest(unittest.TestCase):
    def test_real_change_reported_at_once_and_state_persists(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            state_path = d / "state" / "wake.json"
            snap = {"devices": {"nuc2": "70% RAM"}, "jobs": 1}
            now = [1000.0]
            cfg = {"interval_seconds": 60, "nudge_poll_seconds": 3600, "quiet_start_hour": 23,
                   "quiet_end_hour": 6, "note_tz_offset": -8, "wake_note": str(d / "missing.md"),
                   "results": str(d / "missing.txt"), "inbox_dir": str(d / "inbox"),
                   "watcher_state": str(d / "watch.json"), "to_hermes": str(d / "to.md"),
                   "goals": str(d / "goals.md"), "device_status": str(d / "devices.json"),
                   "router_heartbeat": str(d / "hb.json"), "cron_jobs": str(d / "cron.json"),
                   "jobs_md": str(d / "jobs.md"), "fleet_md": str(d / "fleet.md"),
                   "results_dir": str(d), "limits_claude": str(d / "c.md"),
                   "limits_opencode": str(d / "o.md"), "collector_bin": "", "hyper_proactive": False}
            sink = Sink()
            e = E.WakeEngine(sink, cfg=cfg, clock=lambda: now[0], snapshot_provider=lambda c: dict(snap),
                             state_path=str(state_path))
            e.prime(now[0])
            now[0] += 60
            e.poll(now[0])  # timer tick: hyper_wake records its baseline, stays silent
            self.assertFalse(any("Hyper change" in c[0] for c in sink.calls))
            snap["jobs"] = 2
            now[0] += 60
            out = e.poll(now[0])
            self.assertTrue(any("Hyper change: jobs" in str(ch) for ch in out["changes"]))
            saved = json.loads(state_path.read_text())
            self.assertIn("sig", saved["hyper_active"])
            # A reloaded engine keeps the state: unchanged snapshot stays silent, next change reports.
            full = e._ensure_fields(dict(snap))
            e2 = E.WakeEngine(Sink(), cfg=cfg, clock=lambda: now[0], snapshot_provider=lambda c: dict(snap),
                              state_path=str(state_path))
            self.assertIsNone(e2._hyper_tick(full, None, now[0] + 60))
            snap["jobs"] = 1
            full2 = e._ensure_fields(dict(snap))
            self.assertEqual(e2._hyper_tick(full2, None, now[0] + 120)["report"], "Hyper change: jobs")


if __name__ == "__main__":
    unittest.main()
