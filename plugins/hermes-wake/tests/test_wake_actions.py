"""Wake actions: six sources read, real actions taken, Boss told only about fixes and breakage."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import wake_actions as WA  # noqa: E402
import wake_engine as E  # noqa: E402
import wake_note as WN  # noqa: E402

PACIFIC = timezone(timedelta(hours=-8))


def pt(hour, minute=0):
    return datetime(2026, 12, 27, hour, minute, tzinfo=PACIFIC)


NOW = pt(12).timestamp()
HEALTHY = {"queued": 0, "waiting_long": 0,
           "devices": {"nuc2": "54.8% RAM, 15 jobs", "nuc3": "20% RAM, 0 jobs"}}


class Act:
    def __init__(self, ok=True):
        self.ok, self.calls = ok, []

    def __call__(self, kind, target, view):
        self.calls.append((kind, target))
        return self.ok


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.jobs = self.dir / "jobs"
        self.jobs.mkdir()
        (self.dir / "playbook.md").write_text("# Proactive\n## Always\n- act\n", encoding="utf-8")
        (self.dir / "dispatcher.log").write_text("12:00 started\n", encoding="utf-8")
        self.cfg = {
            "proactive_playbook": str(self.dir / "playbook.md"),
            "wake_playbook": str(self.dir / "missing-playbook.md"),
            "device_status": str(self.dir / "status.json"),
            "dispatcher_log": str(self.dir / "dispatcher.log"),
            "results_dir": str(self.jobs),
            "wake_action_outbox": str(self.dir / "outbox"),
        }
        self.status(HEALTHY)

    def status(self, data):
        (self.dir / "status.json").write_text(json.dumps(data), encoding="utf-8")

    def piece(self, pid, state):
        folder = self.jobs / pid
        folder.mkdir(exist_ok=True)
        (folder / "status.json").write_text(json.dumps({"id": pid, "state": state}), encoding="utf-8")

    def run_wake(self, act=None, state=None, note=None, snapshot=None):
        return WA.scan_and_act(self.cfg, snapshot or {}, note, NOW, act=act, state=state)


def todo_note(status="open"):
    note = WN.new_note(pt(11))
    WN.add_todo(note, WN.Todo(id="t-001", title="next thing", status=status),
                WN.TaskDetail(id="t-001", goal="do it"))
    return note


class CollectTest(Base):
    def test_reads_all_six_sources(self):
        self.status({"queued": 1, "queued_jobs": [{"id": "W-2", "hold_reason": "ram", "waiting_min": 9}],
                     "devices": {"nuc2": "54.8% RAM, 15 jobs"}})
        self.piece("W-7", "blocked")
        with open(self.dir / "dispatcher.log", "a", encoding="utf-8") as fh:
            fh.write("12:01 PUSH-REFUSED branch\n12:02 ok\n")
        snapshot = {"devices": {"devices": {"nuc3": "off"}}, "prs": {"count": 2, "items": ["#1", "#2"]},
                    "resultwatch": {"jobdir:W-8:state": "needs-fix"}}
        view = WA.collect_view(self.cfg, snapshot, NOW)
        self.assertEqual(view["checked"], ["playbook", "queue", "gateways", "failed_blocked",
                                           "open_prs", "dispatcher_log"])
        self.assertTrue(view["playbook"]["present"])
        self.assertEqual(view["playbook"]["headings"], ["Proactive", "Always"])
        self.assertEqual(view["queue"]["queued_jobs"][0],
                         {"id": "W-2", "hold_reason": "ram", "waiting_min": 9})
        nuc2, nuc3 = view["gateways"]["nuc2"], view["gateways"]["nuc3"]
        self.assertEqual((nuc2["ok"], nuc2["ram_pct"], nuc2["jobs"]), (True, 54.8, 15))
        self.assertFalse(nuc3["ok"])
        self.assertEqual(view["failed_blocked"], [{"id": "W-7", "state": "blocked"},
                                                  {"id": "W-8", "state": "needs-fix"}])
        self.assertEqual(view["open_prs"]["count"], 2)
        self.assertEqual(view["dispatcher_log"]["error_count"], 1)
        self.assertIn("PUSH-REFUSED", view["dispatcher_log"]["last_error"])

    def test_wake_playbook_fallback(self):
        (self.dir / "missing-playbook.md").write_text("# Wake\n", encoding="utf-8")
        (self.dir / "playbook.md").unlink()
        view = WA.collect_view(self.cfg, {}, NOW)
        self.assertTrue(view["playbook"]["present"])
        self.assertEqual(view["playbook"]["headings"], ["Wake"])

    def test_bad_inputs_are_reported_not_raised(self):
        (self.dir / "status.json").write_text("{broken", encoding="utf-8")
        (self.dir / "playbook.md").unlink()
        self.cfg["dispatcher_log"] = str(self.dir / "nope.log")
        act = Act()
        res = self.run_wake(act=act, snapshot={"prs": 5, "devices": "junk", "resultwatch": []})
        self.assertIn(("restore_playbook", str(self.dir / "playbook.md")), act.calls)
        details = [i["detail"] for i in res["issues"] if i["kind"] == "fix_gateway"]
        self.assertEqual(len(details), 2)
        self.assertIn("JSONDecodeError", details[0])


class ActionTest(Base):
    def test_gateway_down_and_blocked_piece_use_injected_act(self):
        self.status(dict(HEALTHY, devices={"nuc2": "offline", "nuc3": "20% RAM, 1 jobs"}))
        self.piece("W-7", "failed")
        act = Act()
        res = self.run_wake(act=act)
        self.assertEqual(act.calls, [("fix_gateway", "nuc2"), ("relaunch_piece", "W-7")])
        self.assertTrue(res["acted"])
        self.assertFalse(res["broke"])
        self.assertIn("relaunch_piece W-7 (ok)", res["log_line"])
        self.assertTrue(res["boss_line"])

    def test_default_executor_writes_request_file(self):
        self.piece("W-7", "stuck")
        res = self.run_wake()
        self.assertTrue(res["actions"][0]["ok"])
        files = list((self.dir / "outbox").iterdir())
        self.assertEqual([f.name for f in files], [f"{int(NOW)}-relaunch_piece-W-7.json"])
        data = json.loads(files[0].read_text(encoding="utf-8"))
        self.assertEqual((data["kind"], data["target"], data["issue_key"]),
                         ("relaunch_piece", "W-7", "piece:W-7"))
        self.assertTrue(data["at_pt"].endswith("PT"))
        self.assertIn("stuck", data["detail"])

    def test_default_executor_reports_unwritable_outbox(self):
        (self.dir / "outbox").write_text("a file, not a folder", encoding="utf-8")
        self.piece("W-7", "stuck")
        res = self.run_wake()
        self.assertFalse(res["actions"][0]["ok"])
        self.assertTrue(res["broke"])
        self.assertEqual(res["state"], {})

    def test_clean_wake_is_silent(self):
        res = self.run_wake(note=todo_note("done"))
        self.assertEqual(res["actions"], [])
        self.assertFalse(res["acted"])
        self.assertFalse(res["broke"])
        self.assertEqual(res["boss_line"], "")
        self.assertTrue(res["log_line"].startswith("checked "))
        self.assertIn("; acted: none", res["log_line"])
        self.assertNotIn("spoke", res["log_line"])
        self.assertFalse((self.dir / "outbox").exists())

    def test_failed_action_is_broken_with_plain_boss_line_and_retries(self):
        self.piece("W-7", "blocked")

        def boom(kind, target, view):
            raise RuntimeError("no route")

        first = self.run_wake(act=boom)
        self.assertTrue(first["broke"])
        self.assertIn("; broke: relaunch_piece W-7 (failed)", first["log_line"])
        line = first["boss_line"]
        self.assertTrue(line)
        for bad in ("W-7", "/", "\\", "$", "\n"):
            self.assertNotIn(bad, line)
        act = Act()
        self.run_wake(act=act, state=first["state"])
        self.assertEqual(act.calls, [("relaunch_piece", "W-7")])

    def test_dedupe_until_issue_clears(self):
        self.piece("W-7", "blocked")
        act = Act()
        first = self.run_wake(act=act)
        again = self.run_wake(act=act, state=first["state"])
        self.assertEqual(len(act.calls), 1)
        self.assertEqual((again["acted"], again["broke"], again["boss_line"]), (False, False, ""))
        self.assertEqual(len(again["issues"]), 1)
        self.assertIn("W-7", again["log_line"])
        self.piece("W-7", "done")
        cleared = self.run_wake(act=act, state=again["state"])
        self.assertEqual(cleared["state"], {})
        self.piece("W-7", "blocked")
        self.run_wake(act=act, state=cleared["state"])
        self.assertEqual(len(act.calls), 2)

    def test_queue_stall_dispatches_first_queued(self):
        self.status({"queued": 2, "queued_jobs": [{"id": "W-2"}, {"id": "W-3"}],
                     "devices": {"nuc2": "10% RAM, 0 jobs", "nuc3": "10% RAM, 0 jobs"}})
        act = Act()
        self.run_wake(act=act, note=todo_note())
        self.assertEqual(act.calls, [("dispatch_piece", "W-2")])

    def test_waiting_long_and_dispatcher_errors(self):
        self.status(dict(HEALTHY, waiting_long=1))
        (self.dir / "dispatcher.log").write_text("x STALL y\n", encoding="utf-8")
        act = Act()
        self.run_wake(act=act)
        self.assertEqual(act.calls, [("dispatch_piece", "queue"),
                                     ("investigate_dispatcher", "dispatcher.log")])

    def test_open_todo_starts_when_no_issues(self):
        act = Act()
        res = self.run_wake(act=act, note=todo_note())
        self.assertEqual(act.calls, [("start_next_todo", "t-001")])
        self.assertTrue(res["acted"])
        self.assertEqual(res["boss_line"], "")  # routine work: nothing fixed or broken
        self.run_wake(act=act, note=todo_note(), state=res["state"])
        self.assertEqual(len(act.calls), 1)


class EngineTest(Base):
    def setUp(self):
        super().setUp()
        self.note_path = self.dir / "HERMES-WAKE-NOTE.md"
        self.assertTrue(WN.save_note(self.note_path, WN.new_note(pt(11)), now=pt(11)).ok)
        self.cfg.update({
            "interval_seconds": 120, "nudge_poll_seconds": 3600, "wake_note": str(self.note_path),
            "orch_report": "", "results": str(self.dir / "results.md"), "inbox_dir": str(self.dir / "inbox"),
            "hyper_proactive": True, "collector_bin": "",
        })
        self.act = Act()
        self.cfg["wake_act"] = self.act
        self.snap = {"devices": {"devices": {}}, "prs": {"count": 0, "items": []}}
        self.prompts = []

    def engine(self, start=None):
        self.now = [start or NOW]

        def sink(prompt, meta):
            self.prompts.append(prompt)
            return True

        engine = E.WakeEngine(sink, cfg=self.cfg, clock=lambda: self.now[0], note_module=WN,
                              snapshot_provider=lambda c: dict(self.snap),
                              state_path=str(self.dir / "state" / "wake.json"))
        engine.prime()
        return engine

    def tick(self, engine):
        self.now[0] += 120
        return engine.poll()

    def session_notes(self):
        return self.note_path.read_text(encoding="utf-8").split("## Last Session Notes", 1)[1]

    def test_clean_tick_logs_action_line_and_stays_silent(self):
        engine = self.engine()
        out = self.tick(engine)
        self.assertEqual(out["suppressed"], "no_change")
        self.assertEqual(out["wake_actions"]["boss_line"], "")
        self.assertEqual(self.prompts, [])
        self.assertIn("acted: none", self.session_notes())
        self.assertNotIn("spoke:", self.session_notes())
        self.assertEqual(engine.history[-1]["wake_actions"]["acted"], False)

    def test_offline_gateway_blocked_piece_and_dispatcher_error_are_logged_as_actions(self):
        engine = self.engine()
        self.status(dict(HEALTHY, devices={"nuc2": "offline", "nuc3": "1% RAM, 1 jobs"}))
        self.piece("W-7", "blocked")
        (self.dir / "dispatcher.log").write_text("12:01 ERROR dispatch\n", encoding="utf-8")
        self.assertTrue(self.tick(engine)["fired"])
        notes = self.session_notes()
        for done in ("acted: fix_gateway nuc2 (ok)", "relaunch_piece W-7 (ok)",
                     "investigate_dispatcher dispatcher.log (ok)"):
            self.assertIn(done, notes)
        self.assertNotIn("spoke:", notes)
        self.assertIn("boss_line: I requested", self.prompts[0])

    def test_wake_log_never_records_speech_even_from_change_names(self):
        adapter = E.WakeNoteAdapter(WN, str(self.note_path))
        note = adapter.read(NOW)[0]
        self.assertTrue(adapter.record_wake(note, NOW, "timer", ["spoke: no"])[0])
        self.assertNotIn("spoke", self.session_notes())

    def test_broken_gateway_surfaces_boss_line_once(self):
        engine = self.engine()
        self.status(dict(HEALTHY, devices={"nuc2": "offline", "nuc3": "1% RAM, 1 jobs"}))
        out = self.tick(engine)
        self.assertTrue(out["fired"])
        self.assertEqual(sum(c.startswith("wake_action: ") for c in out["changes"]), 1)
        self.assertFalse(any(c.startswith("Hyper: ") for c in out["changes"]))
        self.assertIn("ACTED", self.prompts[0])
        self.assertIn("ONLY if this wake fixed something or something broke", self.prompts[0])
        self.assertIn("acted: fix_gateway nuc2 (ok)", self.session_notes())
        self.assertNotIn("spoke:", self.session_notes())
        again = self.tick(engine)
        self.assertFalse(again["fired"])
        self.assertEqual(self.act.calls, [("fix_gateway", "nuc2")])
        self.assertEqual(self.engine(self.now[0]).wake_actions_state, {"gateway:nuc2": True})

    def test_persisting_failure_is_told_once_but_retried(self):
        self.act.ok = False
        self.piece("W-7", "blocked")
        engine = self.engine()
        self.assertTrue(self.tick(engine)["fired"])
        self.assertFalse(self.tick(engine)["fired"])
        self.assertEqual(len(self.act.calls), 2)
        self.assertEqual(len(self.prompts), 1)

    def test_quiet_hours_tick_still_acts(self):
        engine = self.engine(pt(23).timestamp())
        self.assertEqual(self.tick(engine)["suppressed"], "quiet_hours")
        self.piece("W-7", "blocked")
        out = self.tick(engine)
        self.assertTrue(out["fired"])
        self.assertEqual(self.act.calls, [("relaunch_piece", "W-7")])

    def test_guard_blocked_tick_acts_and_delivers_boss_line_later(self):
        engine = self.engine()
        engine.nudge("boss_message:a", "hi")
        self.now[0] += 100
        self.assertTrue(engine.poll()["fired"])
        self.piece("W-7", "blocked")
        self.now[0] += 20
        out = engine.poll()
        self.assertEqual(out["suppressed"], "already_woke_this_window")
        self.assertIn("relaunch_piece W-7 (ok)", self.session_notes())
        later = self.tick(engine)
        self.assertTrue(later["fired"])
        self.assertTrue(any(c.startswith("wake_action: ") for c in later["changes"]))

    def test_default_outbox_executor_through_engine(self):
        self.cfg["wake_act"] = None
        self.piece("W-7", "blocked")
        out = self.tick(self.engine())
        self.assertTrue(out["fired"])
        self.assertEqual(len(list((self.dir / "outbox").glob("*-relaunch_piece-W-7.json"))), 1)

    def test_engine_without_executor_or_outbox_never_acts(self):
        engine = E.WakeEngine(lambda p, m: True, cfg={}, note_module=WN)
        self.assertFalse(engine.wake_actions_enabled)


if __name__ == "__main__":
    unittest.main()
