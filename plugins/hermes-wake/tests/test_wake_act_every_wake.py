"""2-minute wake acts on every wake: reads the playbook, checks results/board/queue, takes the
next real action, and stays silent (no sink call, no Boss message) when nothing changed."""
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import wake_act as A  # noqa: E402
import wake_engine as E  # noqa: E402
import wake_note as WN  # noqa: E402
import __init__ as PLUGIN  # noqa: E402

PACIFIC = timezone(timedelta(hours=-8))
PT1400 = datetime(2026, 12, 27, 14, 0, 0, tzinfo=PACIFIC).timestamp()
PLAYBOOK_MARKER = "PLAYBOOK-MARKER: check results, board and queue; act first"


class Sink:
    def __init__(self):
        self.calls = []

    def __call__(self, prompt, meta):
        self.calls.append((prompt, meta))
        return True


def base_files(d):
    playbook = d / "WAKE-PLAYBOOK.md"
    playbook.write_text("# Wake playbook\n" + PLAYBOOK_MARKER + "\n", encoding="utf-8")
    results = d / "RESULTS-FOR-HERMES.md"
    results.write_text("## W-idle done\n- all clear\n", encoding="utf-8")
    board = d / "JOBS.md"
    board.write_text("| ID | Goal | Owner | Status | Updated | Due | Next check | Needs Boss? | Next step | Proof |\n"
                     "|---|---|---|---|---|---|---|---|---|---|\n"
                     "| J-1 | demo | Hermes | DONE | 2026-12-27 | closed | closed | no | none | ok |\n",
                     encoding="utf-8")
    inbox = d / "inbox"
    inbox.mkdir(exist_ok=True)
    return playbook, results, board, inbox


def make_cfg(d, playbook, results, board, inbox, act=None):
    return {
        "interval_seconds": 120, "nudge_poll_seconds": 3600, "quiet_start_hour": 22,
        "quiet_end_hour": 7, "note_tz_offset": -8, "wake_note": str(d / "note.md"),
        "results": str(results), "inbox_dir": str(inbox), "watcher_state": str(d / "watch.json"),
        "to_hermes": str(d / "to.md"), "goals": str(d / "goals.md"),
        "device_status": str(d / "devices.json"), "router_heartbeat": str(d / "hb.json"),
        "cron_jobs": str(d / "cron.json"), "jobs_md": str(board), "fleet_md": str(d / "fleet.md"),
        "results_dir": str(d), "limits_claude": str(d / "c.md"), "limits_opencode": str(d / "o.md"),
        "collector_bin": "", "collector_config": "", "collector_timeout_s": 5,
        "hyper_proactive": False, "wake_act_every_wake": True, "wake_playbook": str(playbook),
        "wake_act": act,
    }


def clean_snap():
    return {"devices": {"devices": {"nuc": "on", "nuc2": "80% RAM"}}, "resultwatch": {},
            "router": {"queued": 0}, "prs": {"count": 0, "items": []}, "wake_note": {"present": True}}


class WakeActorUnitTest(unittest.TestCase):
    def test_reads_playbook_checks_all_three_and_takes_one_action(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            playbook, results, board, inbox = base_files(d)
            (results).write_text("## W-1 blocked\n- state: blocked\n", encoding="utf-8")
            calls = []
            actor = A.WakeActor(act=lambda k, t: calls.append((k, t)) or True,
                                playbook_paths=str(playbook), results_path=str(results),
                                board_path=str(board), inbox_dir=str(inbox))
            out = actor.tick(clean_snap(), None, now=PT1400)
            self.assertTrue(out["playbook"]["ok"])
            self.assertIn(PLAYBOOK_MARKER, out["playbook"]["excerpt"])
            self.assertGreaterEqual(out["checked"]["results_sections"], 1)
            self.assertGreaterEqual(out["checked"]["board_rows"], 1)
            self.assertTrue(out["acted"])
            self.assertEqual(out["action"]["kind"], "relaunch")  # resultwatch job wins after gateways
            self.assertEqual(len(calls), 1)
            self.assertIn("Wake act: relaunched", out["report"])
            # same state again: handled, silent
            out2 = actor.tick(clean_snap(), None, now=PT1400 + 120)
            self.assertFalse(out2["acted"])
            self.assertEqual(out2["report"], "")
            self.assertEqual(len(calls), 1)

    def test_priority_covers_fix_relaunch_retry_dispatch_and_todo(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            playbook, results, board, inbox = base_files(d)
            actor = A.WakeActor(act=lambda k, t: True, playbook_paths=str(playbook),
                                results_path=str(results), board_path=str(board), inbox_dir=str(inbox))
            down = clean_snap()
            down["devices"]["devices"]["nuc2"] = "offline"
            self.assertEqual(actor.tick(down, None, now=PT1400)["action"]["kind"], "fix")

            actor = A.WakeActor(act=lambda k, t: True, playbook_paths=str(playbook),
                                results_path=str(results), board_path=str(board), inbox_dir=str(inbox))
            blocked = clean_snap()
            blocked["resultwatch"] = {"jobdir:job-7:state": "stuck"}
            self.assertEqual(actor.tick(blocked, None, now=PT1400)["action"]["kind"], "relaunch")

            actor = A.WakeActor(act=lambda k, t: True, playbook_paths=str(playbook),
                                results_path=str(results), board_path=str(board), inbox_dir=str(inbox))
            failed = clean_snap()
            failed["resultwatch"] = {"jobdir:job-8:state": "failed"}
            self.assertEqual(actor.tick(failed, None, now=PT1400)["action"]["kind"], "retry")

            actor = A.WakeActor(act=lambda k, t: True, playbook_paths=str(playbook),
                                results_path=str(results), board_path=str(board), inbox_dir=str(inbox))
            (inbox / "handoff-1.json").write_text("{}", encoding="utf-8")
            self.assertEqual(actor.tick(clean_snap(), None, now=PT1400)["action"]["kind"], "dispatch")

            empty_inbox = d / "inbox-empty"
            empty_inbox.mkdir(exist_ok=True)
            actor = A.WakeActor(act=lambda k, t: True, playbook_paths=str(playbook),
                                results_path=str(results), board_path=str(board), inbox_dir=str(empty_inbox))
            todo = type("Todo", (), {"id": "t-9", "status": "open"})()
            note = type("Note", (), {"todos": [todo]})()
            out = actor.tick(clean_snap(), note, now=PT1400)
            self.assertEqual(out["action"]["kind"], "start_next_todo")

    def test_board_blocked_row_is_acted_with_fix(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            playbook, results, board, inbox = base_files(d)
            board.write_text("| ID | Goal | Owner | Status | Updated | Due | Next check | Needs Boss? | Next step | Proof |\n"
                             "|---|---|---|---|---|---|---|---|---|---|\n"
                             "| J-2 | blocked item | worker | BLOCKED | 2026-12-27 | due | now | no | fix | none |\n",
                             encoding="utf-8")
            actor = A.WakeActor(act=lambda k, t: True, playbook_paths=str(playbook),
                                results_path=str(results), board_path=str(board), inbox_dir=str(inbox))
            out = actor.tick(clean_snap(), None, now=PT1400)
            self.assertEqual((out["action"]["kind"], out["action"]["target"]), ("fix", "J-2"))

    def test_single_missing_playbook_path_falls_back_to_default_candidates(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            fallback = d / "PROACTIVE-PLAYBOOK.md"
            fallback.write_text("# fallback playbook\nFALLBACK-MARKER\n", encoding="utf-8")
            missing = d / "MISSING-PLAYBOOK.md"
            old = A.PLAYBOOK_CANDIDATES
            A.PLAYBOOK_CANDIDATES = (str(fallback),)
            try:
                actor = A.WakeActor(playbook_paths=str(missing))
                out = actor.read_playbook()
            finally:
                A.PLAYBOOK_CANDIDATES = old
            self.assertTrue(out["ok"])
            self.assertEqual(out["path"], str(fallback))
            self.assertIn("FALLBACK-MARKER", out["excerpt"])

    def test_active_board_row_blocks_start_next_todo(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            playbook, results, board, inbox = base_files(d)
            board.write_text("| ID | Goal | Owner | Status | Updated | Due | Next check | Needs Boss? | Next step | Proof |\n"
                             "|---|---|---|---|---|---|---|---|---|---|\n"
                             "| J-3 | live item | worker | RUNNING | 2026-12-27 | due | now | no | wait | none |\n",
                             encoding="utf-8")
            actor = A.WakeActor(act=lambda k, t: True, playbook_paths=str(playbook),
                                results_path=str(results), board_path=str(board), inbox_dir=str(inbox))
            todo = type("Todo", (), {"id": "t-9", "status": "open"})()
            note = type("Note", (), {"todos": [todo]})()
            out = actor.tick(clean_snap(), note, now=PT1400)
            self.assertIsNone(out["action"])
            self.assertFalse(out["acted"])


class WakeActEngineTest(unittest.TestCase):
    def _engine(self, d, playbook, results, board, inbox, act=None, snap=None):
        cfg = make_cfg(d, playbook, results, board, inbox, act=act)
        s = Sink()
        holder = {"snap": snap or clean_snap()}
        e = E.WakeEngine(s, cfg=cfg, clock=lambda: 0, note_module=WN,
                         snapshot_provider=lambda c: dict(holder["snap"]),
                         state_path=str(d / "state" / "wake.json"))
        return e, s, holder

    def test_acts_on_wake_then_silent_when_nothing_changed(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            playbook, results, board, inbox = base_files(d)
            calls = []
            e, s, holder = self._engine(d, playbook, results, board, inbox,
                                        act=lambda k, t: calls.append((k, t)) or True)
            now = [PT1400]
            e.clock = lambda: now[0]
            e.guard.clock = e.clock
            e.poll()  # prime
            # 1. unchanged tick: playbook read and state checked, but silent (no wake, no message)
            now[0] += 120
            out = e.poll()
            self.assertFalse(out["fired"])
            self.assertEqual(out["suppressed"], "no_change")
            self.assertEqual(e.sink_calls, 0)
            self.assertEqual(calls, [])
            self.assertTrue(e.last_act["playbook"]["ok"])
            self.assertIn(PLAYBOOK_MARKER, e.last_act["playbook"]["excerpt"])
            self.assertFalse(e.last_act["acted"])
            self.assertEqual(e.last_act["report"], "")

            # 2. a blocked job appears: the wake acts (relaunch) and messages once
            holder["snap"] = clean_snap()
            holder["snap"]["resultwatch"] = {"jobdir:job-9:state": "blocked"}
            now[0] += 120
            out = e.poll()
            self.assertTrue(out["fired"])
            self.assertEqual(e.sink_calls, 1)
            self.assertEqual(calls, [("relaunch", "job-9")])
            self.assertTrue(any("Wake act: relaunched job-9" in str(c) for c in out["changes"]))
            prompt = s.calls[0][0]
            # executor already ran the action: report only, never tell the wake turn to re-run it
            self.assertNotIn("ACT FIRST ON THIS WAKE", prompt)
            self.assertNotIn("ACT NOW:", prompt)
            self.assertIn("Wake act: relaunched job-9", prompt)
            self.assertIn(PLAYBOOK_MARKER, prompt)
            self.assertIn("[SILENT]", prompt)

            # 3. next tick, same blocked state already handled: silent, no second message
            now[0] += 120
            out = e.poll()
            self.assertFalse(out["fired"])
            self.assertEqual(e.sink_calls, 1)
            self.assertEqual(len(calls), 1)

            # 4. condition clears (a real change: reports once) then a new blocked job acts again
            holder["snap"] = clean_snap()
            now[0] += 120
            out = e.poll()
            self.assertTrue(out["fired"])
            self.assertEqual(e.sink_calls, 2)
            holder["snap"]["resultwatch"] = {"jobdir:job-10:state": "blocked"}
            now[0] += 120
            out = e.poll()
            self.assertTrue(out["fired"])
            self.assertEqual(calls[-1], ("relaunch", "job-10"))
            self.assertEqual(e.sink_calls, 3)

    def test_without_executor_wake_turn_gets_the_action_instruction(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            playbook, results, board, inbox = base_files(d)
            e, s, holder = self._engine(d, playbook, results, board, inbox, act=None)
            now = [PT1400]
            e.clock = lambda: now[0]
            e.guard.clock = e.clock
            e.poll()
            holder["snap"]["resultwatch"] = {"jobdir:job-3:state": "failed"}
            now[0] += 120
            out = e.poll()
            self.assertTrue(out["fired"])
            self.assertEqual(e.sink_calls, 1)
            self.assertIn("ACT NOW: retry job-3", s.calls[0][0])
            self.assertTrue(any("Wake act needed: retry job-3" in str(c) for c in out["changes"]))
            # already handed to the wake turn: next tick stays silent
            now[0] += 120
            out = e.poll()
            self.assertFalse(out["fired"])
            self.assertEqual(e.sink_calls, 1)

    def test_no_executor_action_retried_until_delivered_then_handled(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            playbook, results, board, inbox = base_files(d)
            cfg = make_cfg(d, playbook, results, board, inbox, act=None)
            state = {"ok": False, "calls": []}

            def sink(prompt, meta):
                state["calls"].append(prompt)
                return state["ok"]

            holder = {"snap": clean_snap()}
            now = [PT1400]
            e = E.WakeEngine(sink, cfg=cfg, clock=lambda: now[0], note_module=WN,
                             snapshot_provider=lambda c: dict(holder["snap"]),
                             state_path=str(d / "state" / "wake.json"))
            e.guard.clock = e.clock
            e.poll()
            holder["snap"]["resultwatch"] = {"jobdir:job-3:state": "failed"}
            now[0] += 120
            out = e.poll()  # sink refuses: not delivered, key must stay unhandled
            self.assertFalse(out["fired"])
            self.assertTrue(out.get("delivery_failed"))
            self.assertNotIn("retry:job-3", e.wake_actor.handled)
            state["ok"] = True
            now[0] += 120  # past the 60 s delivery backoff
            out = e.poll()
            self.assertTrue(out["fired"])
            self.assertIn("retry:job-3", e.wake_actor.handled)
            # instruction consumed after delivery so a later nudge cannot reuse a stale ACT NOW
            self.assertEqual(e.last_act.get("instruction"), "")
            self.assertFalse(e.last_act.get("act_needed"))
            now[0] += 120
            out = e.poll()
            self.assertFalse(out["fired"])
            self.assertEqual(len(state["calls"]), 2)

    def test_failed_action_executor_stays_silent(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            playbook, results, board, inbox = base_files(d)
            e, s, holder = self._engine(d, playbook, results, board, inbox, act=lambda k, t: False)
            now = [PT1400]
            e.clock = lambda: now[0]
            e.guard.clock = e.clock
            e.poll()
            holder["snap"]["resultwatch"] = {"jobdir:job-4:state": "blocked"}
            now[0] += 120
            out = e.poll()
            self.assertFalse(out["fired"])
            self.assertEqual(e.sink_calls, 0)

    def test_hyper_proactive_does_not_double_report_when_wake_act_is_on(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            playbook, results, board, inbox = base_files(d)
            cfg = make_cfg(d, playbook, results, board, inbox, act=lambda k, t: True)
            cfg["hyper_proactive"] = True
            s = Sink()
            snap = clean_snap()
            now = [PT1400]
            e = E.WakeEngine(s, cfg=cfg, clock=lambda: now[0], note_module=WN,
                             snapshot_provider=lambda c: dict(snap), state_path=str(d / "s.json"))
            e.guard.clock = e.clock
            e.prime()
            snap["resultwatch"] = {"jobdir:job-5:state": "blocked"}
            now[0] += 120
            out = e.poll()
            self.assertTrue(out["fired"])
            lines = [str(c) for c in out["changes"] if "relaunch" in str(c)]
            self.assertEqual(len(lines), 1)
            self.assertIn("Wake act: relaunched job-5", lines[0])
            self.assertNotIn("needs relaunch", s.calls[0][0])

    def test_plugin_defaults_enable_act_every_wake_on_2_minute_timer(self):
        self.assertEqual(PLUGIN.DEFAULTS["interval_seconds"], 120)
        self.assertTrue(PLUGIN.DEFAULTS["wake_act_every_wake"])
        self.assertIn("HERMES-WAKE-PLAYBOOK.md", PLUGIN.DEFAULTS["wake_playbook"])


if __name__ == "__main__":
    unittest.main()
