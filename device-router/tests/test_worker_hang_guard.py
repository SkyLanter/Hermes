"""No live worker, process termination, or network access required."""
import importlib.util
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROUTER = Path(__file__).resolve().parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROUTER / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


guard = load("worker_hang_guard")
dispatcher = load("dispatcher")
INTERRUPT = "Interrupted: Your request was not processed. Try again."


class PolicyTests(unittest.TestCase):
    def decision(self, **changes):
        facts = dict(now=101, last_activity=10, flag_s=45, kill_s=90,
                     alive=True, cpu_percent=0.1, reply="")
        return guard.decide(**dict(facts, **changes))

    def test_healthy_or_unconfirmed(self):
        for change in (dict(now=55), dict(cpu_percent=15), dict(alive=False),
                       dict(cpu_percent=None), dict(reply="Working on it")):
            with self.subTest(change=change):
                self.assertEqual(self.decision(**change), "continue")

    def test_flag_then_kill(self):
        self.assertEqual(self.decision(now=56), "flag")
        self.assertEqual(self.decision(now=100), "flag")
        self.assertEqual(self.decision(), "kill_and_requeue")

    def test_interrupt_is_not_a_reply(self):
        self.assertEqual(self.decision(reply=INTERRUPT), "kill_and_requeue")

    def test_bounded_cycles(self):
        for cycles, expected in enumerate(("kill_and_requeue", "kill_and_requeue", "park", "park")):
            self.assertEqual(self.decision(hold_cycles=cycles), expected)

    def test_writer_overrides_even_park(self):
        for cycles in (0, 2):
            self.assertEqual(self.decision(child_writing=True, hold_cycles=cycles), "continue")


class DispatcherTests(unittest.TestCase):
    def setUp(self):
        self.kill = Mock()
        paused = Mock()
        paused.exists.return_value = False
        shared = Mock()
        shared.__truediv__ = Mock(return_value=shared)
        shared.exists.return_value = False
        patches = patch.multiple(dispatcher, kill_pid=self.kill, PAUSED=paused, SHARED=shared,
                                 log=Mock(), notify_thread=Mock(), slack=Mock())
        patches.start()
        self.addCleanup(patches.stop)
        self.d = object.__new__(dispatcher.D)
        self.d.jstatus = self.d.mark_attempt = self.d.save = Mock()
        self.d.last_launch = {}
        self.c = dict(devices={"nuc2": {}}, slack={}, job_timeout_min=240, max_attempts=2)
        self.job = dict(id="job", title="job", difficulty="easy", state="running", key="k",
                        started=1, device="nuc2", stall_sec=10, counted_attempts=1,
                        history=[{"event": "adopted-orphan"}])
        self.report = dict(state="running", pid=42, cpu_percent=0, last_activity=1)
        self.d.jobs = {"job": self.job}
        self.d.reports = {"nuc2": {"jobs": {"k": self.report}}}

    def collect(self, now):
        with patch.object(dispatcher.time, "time", return_value=now):
            self.d.collect(self.c)

    def test_adopted_job_requeues_then_parks_across_real_launch(self):
        self.collect(15)
        self.assertTrue(self.job["stall_flagged"])
        self.kill.assert_not_called()
        self.collect(22)
        self.kill.assert_called_once_with({}, 42)
        self.assertEqual(self.job["state"], "queued")
        with patch.object(dispatcher.time, "time", return_value=23):
            self.d._commit_launch(self.c, self.job, "nuc2",
                                  dict(key="next", attempt=2, old_counted=1, review_launch=False))
        self.assertEqual(self.job["hold_cycles"], 1)
        self.d.reports["nuc2"]["jobs"]["next"] = dict(self.report, output=INTERRUPT)
        self.collect(45)
        self.collect(50)
        self.assertEqual(self.job["state"], "parked")
        self.assertIn("STALL-PARK", self.job["reason"])
        self.assertEqual(self.job["retries"], 1)
        self.assertEqual(self.kill.call_count, 2)

    def test_reply_latched_when_later_report_omits_text(self):
        self.report["model_reply"] = "Started"
        self.collect(5)
        del self.report["model_reply"]
        self.collect(60)
        self.kill.assert_not_called()

    def test_writer_protected_even_at_timeout(self):
        self.report["child_writing"] = True
        self.collect(20000)
        self.kill.assert_not_called()

    def test_legacy_activity_only(self):
        del self.report["cpu_percent"]
        self.collect(22)
        self.assertEqual(self.job["state"], "queued")


if __name__ == "__main__":
    unittest.main()
