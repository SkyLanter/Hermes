"""Hyper tick wiring in the 2-minute wake engine: each tick checks open work, acts, no spam."""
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


def cfg_for(d, **extra):
    cfg = {"interval_seconds": 120, "nudge_poll_seconds": 3600, "quiet_start_hour": 23,
           "quiet_end_hour": 6, "note_tz_offset": -8, "wake_note": str(d / "missing.md"),
           "results": str(d / "missing.txt"), "inbox_dir": str(d / "inbox"),
           "watcher_state": str(d / "watch.json"), "to_hermes": str(d / "to.md"),
           "goals": str(d / "goals.md"), "device_status": str(d / "devices.json"),
           "router_heartbeat": str(d / "hb.json"), "cron_jobs": str(d / "cron.json"),
           "jobs_md": str(d / "jobs.md"), "fleet_md": str(d / "fleet.md"),
           "results_dir": str(d), "jobs_dir": str(d), "limits_claude": str(d / "c.md"),
           "limits_opencode": str(d / "o.md"), "collector_bin": "",
           "hyper_proactive": True, "hyper_handoff": True, "orchestrator_dir": str(d / "none")}
    cfg.update(extra)
    return cfg


OPEN_SNAP = {"devices": {"devices": {"nuc2": "60% RAM, 3 jobs", "nuc3": "down"}},
             "resultwatch": {"jobdir:W-20261227-000001-abcdef:state": "blocked"},
             "prs": {"items": []}, "router": {"queued": 0}}


class HyperTickTest(unittest.TestCase):
    def test_handoff_act_writes_valid_orchestrator_instruction(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            act = E.hyper_handoff_act({"inbox_dir": str(d / "inbox")})
            self.assertTrue(act("relaunch", "W-20261227-000001-abcdef"))
            files = list((d / "inbox").glob("*.json"))
            self.assertEqual(len(files), 1)
            ins = json.loads(files[0].read_text(encoding="utf-8"))
            self.assertEqual(ins["to"], "orchestrator")
            self.assertEqual(files[0].stem, "hyper-" + ins["id"])  # prefix keeps it out of the nudge source
            self.assertTrue(ins["id"].startswith("W-"))
            self.assertIn("W-20261227-000001-abcdef", ins["goal"])
            self.assertIn("relaunch", ins["goal"].lower())
            self.assertFalse(act("bogus", "x"))
            self.assertIsNone(E.hyper_handoff_act({}))

    def test_two_ticks_act_then_suppress_and_survive_restart(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            now = [1000.0]
            snap = json.loads(json.dumps(OPEN_SNAP))
            sink = Sink()
            cfg = cfg_for(d)
            e = E.WakeEngine(sink, cfg=cfg, clock=lambda: now[0],
                             snapshot_provider=lambda c: json.loads(json.dumps(snap)),
                             state_path=str(d / "state" / "wake.json"))
            e.prime(now[0])
            now[0] += 120
            out1 = e.poll(now[0])
            self.assertTrue(out1["fired"])
            changes1 = json.dumps(out1["changes"])
            self.assertIn("handed relaunch to the orchestrator for W-20261227-000001-abcdef", changes1)
            self.assertIn("handed gateway fix to the orchestrator for nuc3", changes1)
            inbox = list((d / "inbox").glob("*.json"))
            self.assertEqual(len(inbox), 2)
            ids = sorted(json.loads(p.read_text(encoding="utf-8"))["id"] for p in inbox)
            self.assertEqual(len(set(ids)), 2)
            # tick 2, same open state: no new action, no new handoff, no hyper line
            now[0] += 120
            out2 = e.poll(now[0])
            self.assertFalse(any(str(c).startswith("Hyper:") for c in (out2.get("changes") or [])))
            self.assertEqual(len(list((d / "inbox").glob("*.json"))), 2)
            self.assertEqual(sink.calls, sink.calls[:1])  # no second wake fired for the same state
            # restart: handled keys persist, so the same incident never re-acts or re-reports
            e2 = E.WakeEngine(Sink(), cfg=cfg, clock=lambda: now[0],
                              snapshot_provider=lambda c: json.loads(json.dumps(snap)),
                              state_path=str(d / "state" / "wake.json"))
            now[0] += 120
            hres = e2._hyper_tick(e2._ensure_fields(dict(snap)), None, now[0])
            self.assertFalse(hres and hres.get("report"))

    def test_nudge_inside_window_does_not_skip_next_tick(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            now = [1000.0]
            snap = {"devices": {"devices": {"nuc2": "60% RAM"}}, "prs": {"items": []},
                    "router": {"queued": 0}}
            sink = Sink()
            cfg = cfg_for(d, hyper_proactive=False)
            e = E.WakeEngine(sink, cfg=cfg, clock=lambda: now[0],
                             snapshot_provider=lambda c: json.loads(json.dumps(snap)),
                             state_path=str(d / "s.json"))
            e.prime(1000.0)
            e.nudge("boss:hi", "boss message")
            self.assertTrue(e.poll(1100.0)["fired"])
            snap["jobs"] = 5  # a real change lands before the 2-minute timer is due
            blocked = e.poll(1120.0)  # timer due but the nudge window still holds
            self.assertFalse(blocked["fired"])
            self.assertEqual(blocked["suppressed"], "already_woke_this_window")
            self.assertAlmostEqual(blocked["retry_in_s"], 100.0, places=1)
            # The window frees at 1220: the timer must fire then, not a full interval later at 1240.
            early = e.poll(1220.0)
            self.assertTrue(early["fired"], "timer skipped its first free slot after a nudge")

    def test_prompt_asks_every_wake_to_check_and_act_without_spam(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            now = [1000.0]
            snap = {"devices": {"devices": {"nuc2": "60% RAM"}}, "prs": {"items": []},
                    "router": {"queued": 0}}
            sink = Sink()
            cfg = cfg_for(d, hyper_proactive=False)
            e = E.WakeEngine(sink, cfg=cfg, clock=lambda: now[0],
                             snapshot_provider=lambda c: json.loads(json.dumps(snap)),
                             state_path=str(d / "s.json"))
            e.prime(1000.0)
            snap["jobs"] = 1
            self.assertTrue(e.poll(1120.0)["fired"])
            prompt = sink.calls[-1][0]
            for word in ("queue", "both workers", "open PRs", "failed or blocked",
                         "relaunch", "re-route", "dispatch the next item", "No spam"):
                self.assertIn(word, prompt)
            self.assertEqual(prompt.count("[SILENT]"), 1)
            self.assertNotIn("do not reply [SILENT]", prompt)

    def test_interval_default_is_two_minutes(self):
        self.assertEqual(E.DEFAULTS["interval_seconds"], 120)


if __name__ == "__main__":
    unittest.main()
