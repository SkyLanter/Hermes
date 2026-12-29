"""WakeActor handled retention: a persistent handled condition is skipped, lower-priority
work behind it is still acted on, and handled keys are kept per condition until gone."""
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import wake_act as A  # noqa: E402

PT1400 = 1798418400.0


def snap(results=None, router=None):
    return {"devices": {"devices": {"nuc": "on", "nuc2": "80% RAM"}}, "resultwatch": results or {},
            "router": router or {"queued": 0}}


class WakeActorHandledTest(unittest.TestCase):
    def actor(self, calls):
        return A.WakeActor(act=lambda k, t: calls.append((k, t)) or True, playbook_text="# playbook\n")

    def test_persistent_handled_condition_is_skipped_and_lower_priority_acts(self):
        calls = []
        actor = self.actor(calls)
        s = snap({"jobdir:job-1:state": "blocked", "jobdir:job-2:state": "failed"})
        # tick 1: top priority (blocked job-1) acts
        out = actor.tick(s, None, now=PT1400)
        self.assertTrue(out["acted"])
        self.assertEqual(out["action"]["kind"], "relaunch")
        self.assertEqual(out["action"]["target"], "job-1")
        self.assertEqual(calls, [("relaunch", "job-1")])
        # tick 2: job-1 still blocked (handled) -> pick skips it, failed job-2 is picked
        out = actor.tick(s, None, now=PT1400 + 120)
        self.assertTrue(out["acted"])
        self.assertEqual(out["action"]["kind"], "retry")
        self.assertEqual(out["action"]["target"], "job-2")
        self.assertEqual(calls, [("relaunch", "job-1"), ("retry", "job-2")])
        # tick 3: both still present and handled -> silent, no call
        out = actor.tick(s, None, now=PT1400 + 240)
        self.assertFalse(out["acted"])
        self.assertEqual(out["action"], None)
        self.assertEqual(out["report"], "")
        self.assertEqual(len(calls), 2)

    def test_handled_key_kept_while_condition_present_when_other_becomes_top(self):
        calls = []
        actor = self.actor(calls)
        s1 = snap({"jobdir:job-1:state": "blocked"})
        self.assertEqual(actor.tick(s1, None, now=PT1400)["action"]["target"], "job-1")
        # a higher-priority blocked job-0 appears and becomes top
        s2 = snap({"jobdir:job-0:state": "blocked", "jobdir:job-1:state": "blocked"})
        self.assertEqual(actor.tick(s2, None, now=PT1400 + 120)["action"]["target"], "job-0")
        self.assertIn("relaunch:job-1", actor.handled)
        self.assertIn("relaunch:job-0", actor.handled)
        # job-0 clears, job-1 is still blocked and was already handled -> stays silent
        out = actor.tick(s1, None, now=PT1400 + 240)
        self.assertFalse(out["acted"])
        self.assertEqual(out["action"], None)
        self.assertEqual(calls, [("relaunch", "job-1"), ("relaunch", "job-0")])

    def test_handled_condition_acts_again_after_it_clears_and_returns(self):
        calls = []
        actor = self.actor(calls)
        blocked = snap({"jobdir:job-1:state": "blocked"})
        actor.tick(blocked, None, now=PT1400)
        self.assertEqual(actor.tick(snap(), None, now=PT1400 + 120)["action"], None)
        self.assertNotIn("relaunch:job-1", actor.handled)
        out = actor.tick(blocked, None, now=PT1400 + 240)
        self.assertTrue(out["acted"])
        self.assertEqual(out["action"]["target"], "job-1")
        self.assertEqual(len(calls), 2)

    def test_pick_skips_handled_candidates(self):
        actor = self.actor([])
        s = snap({"jobdir:job-1:state": "stuck", "jobdir:job-2:state": "error"})
        info = actor.check(s, None)
        actor.handled = {"relaunch:job-1"}
        todo = actor.pick(s, info)
        self.assertEqual(todo[:2], ("retry", "job-2"))
        actor.handled.add("retry:job-2")
        self.assertIsNone(actor.pick(s, info))

    def test_second_inbox_handoff_picked_after_first_is_handled(self):
        with tempfile.TemporaryDirectory() as d:
            inbox = Path(d)
            (inbox / "handoff-1.json").write_text("{}", encoding="utf-8")
            (inbox / "handoff-2.json").write_text("{}", encoding="utf-8")
            calls = []
            actor = A.WakeActor(act=lambda k, t: calls.append((k, t)) or True,
                                playbook_text="# playbook\n", inbox_dir=str(inbox))
            out = actor.tick(snap(), None, now=PT1400)
            self.assertEqual(out["action"]["target"], "handoff-1")
            out = actor.tick(snap(), None, now=PT1400 + 120)
            self.assertEqual(out["action"]["target"], "handoff-2")
            out = actor.tick(snap(), None, now=PT1400 + 240)
            self.assertFalse(out["acted"])
            self.assertEqual(calls, [("dispatch", "handoff-1"), ("dispatch", "handoff-2")])

    def test_second_todo_picked_after_first_is_handled(self):
        calls = []
        actor = A.WakeActor(act=lambda k, t: calls.append((k, t)) or True, playbook_text="# playbook\n")
        todos = [type("Todo", (), {"id": "t-1", "status": "open"})(),
                 type("Todo", (), {"id": "t-2", "status": "open"})()]
        note = type("Note", (), {"todos": todos})()
        out = actor.tick(snap(), note, now=PT1400)
        self.assertEqual(out["action"]["target"], "t-1")
        out = actor.tick(snap(), note, now=PT1400 + 120)
        self.assertEqual(out["action"]["target"], "t-2")
        out = actor.tick(snap(), note, now=PT1400 + 240)
        self.assertFalse(out["acted"])
        self.assertEqual(calls, [("start_next_todo", "t-1"), ("start_next_todo", "t-2")])

    def test_playbook_fallback_when_configured_file_missing(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            fallback = d / "PROACTIVE-PLAYBOOK.md"
            fallback.write_text("# fallback playbook\n", encoding="utf-8")
            actor = A.WakeActor(playbook_paths=[str(d / "missing.md"), str(fallback)])
            got = actor.read_playbook()
            self.assertTrue(got["ok"])
            self.assertEqual(got["path"], str(fallback))
            self.assertIn("fallback playbook", got["excerpt"])
            # a single configured path still keeps the default vault candidates behind it
            actor2 = A.WakeActor(playbook_paths=str(d / "missing.md"))
            self.assertEqual(actor2.playbook_paths[0], str(d / "missing.md"))
            self.assertIn(A.PLAYBOOK_CANDIDATES[1], actor2.playbook_paths)

    def test_router_queued_dispatch(self):
        calls = []
        actor = self.actor(calls)
        out = actor.tick(snap(router={"queued": 2}), None, now=PT1400)
        self.assertTrue(out["acted"])
        self.assertEqual(out["action"]["kind"], "dispatch")
        self.assertEqual(out["action"]["target"], "router-queue")
        self.assertEqual(calls, [("dispatch", "router-queue")])

    def test_board_needs_boss_row_not_acted_and_unblocked_not_blocked(self):
        with tempfile.TemporaryDirectory() as d:
            board = Path(d) / "JOBS.md"
            board.write_text(
                "| ID | Goal | Owner | Status | Updated | Due | Next check | Needs Boss? | Next step | Proof |\n"
                "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |\n"
                "| BQ-1 | g | o | blocked | t | d | c | yes | ask Boss | p |\n"
                "| BQ-2 | g | o | blocked | t | d | c | no | fix it | p |\n"
                "| BQ-3 | g | o | unblocked | t | d | c | no | none | p |\n",
                encoding="utf-8")
            calls = []
            actor = A.WakeActor(act=lambda k, t: calls.append((k, t)) or True,
                                playbook_text="# playbook\n", board_path=str(board))
            out = actor.tick(snap(), None, now=PT1400)
            self.assertEqual(out["action"]["target"], "BQ-2")
            self.assertEqual(calls, [("fix", "BQ-2")])
            out = actor.tick(snap(), None, now=PT1400 + 120)
            self.assertFalse(out["acted"])
            self.assertEqual(len(calls), 1)

    def test_busy_includes_board_and_results(self):
        with tempfile.TemporaryDirectory() as d:
            board = Path(d) / "JOBS.md"
            board.write_text(
                "| ID | Goal | Owner | Status | Updated | Due | Next check | Needs Boss? | Next step | Proof |\n"
                "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |\n"
                "| BQ-1 | g | o | running | t | d | c | no | wait | p |\n",
                encoding="utf-8")
            results = Path(d) / "RESULTS.md"
            results.write_text("## J-9 running\nstate: running\n", encoding="utf-8")
            todos = [type("Todo", (), {"id": "t-1", "status": "open"})()]
            note = type("Note", (), {"todos": todos})()
            a1 = A.WakeActor(act=lambda k, t: True, playbook_text="# playbook\n", board_path=str(board))
            self.assertIsNone(a1.tick(snap(), note, now=PT1400)["action"])
            a2 = A.WakeActor(act=lambda k, t: True, playbook_text="# playbook\n", results_path=str(results))
            self.assertIsNone(a2.tick(snap(), note, now=PT1400)["action"])

    def test_failing_executor_backs_off_then_reports_once_and_skips(self):
        calls = []
        actor = A.WakeActor(act=lambda k, t: calls.append((k, t)) or False, playbook_text="# playbook\n")
        s = snap({"jobdir:job-1:state": "blocked"})
        out = actor.tick(s, None, now=PT1400)
        self.assertFalse(out["acted"])
        self.assertEqual(out["report"], "")
        out = actor.tick(s, None, now=PT1400 + 60)  # inside backoff: no retry
        self.assertIsNone(out["action"])
        self.assertEqual(len(calls), 1)
        out = actor.tick(s, None, now=PT1400 + 120)  # attempt 2
        self.assertEqual(out["report"], "")
        self.assertEqual(len(calls), 2)
        out = actor.tick(s, None, now=PT1400 + 360)  # attempt 3: report once and skip
        self.assertIn("failed after 3 tries", out["report"])
        self.assertIn("relaunch:job-1", actor.handled)
        self.assertEqual(len(calls), 3)
        out = actor.tick(s, None, now=PT1400 + 480)
        self.assertIsNone(out["action"])
        self.assertEqual(out["report"], "")
        self.assertEqual(len(calls), 3)

    def test_failing_executor_backoff_lets_lower_priority_act(self):
        calls = []
        actor = A.WakeActor(act=lambda k, t: calls.append((k, t)) or (k == "retry"), playbook_text="# playbook\n")
        s = snap({"jobdir:job-1:state": "blocked", "jobdir:job-2:state": "failed"})
        out = actor.tick(s, None, now=PT1400)
        self.assertEqual(out["action"]["target"], "job-1")
        self.assertFalse(out["acted"])
        out = actor.tick(s, None, now=PT1400 + 60)  # job-1 in backoff -> job-2 retried
        self.assertTrue(out["acted"])
        self.assertEqual(out["action"]["target"], "job-2")
        self.assertEqual(calls, [("relaunch", "job-1"), ("retry", "job-2")])

    def test_no_executor_action_handled_only_after_confirm_delivered(self):
        actor = A.WakeActor(act=None, playbook_text="# playbook\n")
        s = snap({"jobdir:job-1:state": "blocked"})
        out = actor.tick(s, None, now=PT1400)
        self.assertFalse(out["acted"])
        self.assertEqual(out["pending_key"], "relaunch:job-1")
        self.assertNotIn("relaunch:job-1", actor.handled)
        self.assertIn("Wake act needed", out["report"])
        out = actor.tick(s, None, now=PT1400 + 120)  # not delivered yet: same action again
        self.assertEqual(out["pending_key"], "relaunch:job-1")
        actor.confirm_delivered(out["pending_key"])
        out = actor.tick(s, None, now=PT1400 + 240)
        self.assertIsNone(out["action"])
        self.assertEqual(out["report"], "")


if __name__ == "__main__":
    unittest.main()
