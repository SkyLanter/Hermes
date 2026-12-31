"""Tests for fleet line removal and offline worker Boss event (bug pass 2026-12-28)."""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import wake_signals as S
import wake_engine as E


class FleetClassifyTests(unittest.TestCase):
    def test_removed_worker_line_is_broken_and_says_removed(self):
        c = S.classify("fleet", "nuc2: ok 2 jobs\nnuc3: ok 0 jobs", "nuc3: ok 0 jobs")
        self.assertTrue(c["broken"])
        self.assertIn("removed", c["text"])
        self.assertIn("nuc2", c["text"])

    def test_fleet_file_gone_is_broken(self):
        c = S.classify("fleet", "nuc2: ok\nnuc3: ok", None)
        self.assertTrue(c["broken"])
        self.assertIn("removed", c["text"])

    def test_added_offline_line_is_broken(self):
        c = S.classify("fleet", "nuc2: ok", "nuc2: ok\nnuc3: offline")
        self.assertTrue(c["broken"])
        self.assertIn("added", c["text"])

    def test_added_ok_line_is_not_broken(self):
        c = S.classify("fleet", "nuc2: ok", "nuc2: ok\nnuc3: ok")
        self.assertFalse(c["broken"])
        self.assertIn("added", c["text"])

    def test_add_and_remove_says_changed(self):
        c = S.classify("fleet", "nuc2: ok", "nuc3: ok")
        self.assertIn("changed", c["text"])


class OfflineBossEventTests(unittest.TestCase):
    def test_change_broken_offline_without_arrow(self):
        self.assertTrue(E._change_broken("fleet: line added nuc3: offline"))
        self.assertFalse(E._change_broken("fleet: line added nuc2: ok 2 jobs"))
        self.assertTrue(E._change_broken("devices.nuc3: ok -> offline"))

    def test_offline_fleet_line_tells_boss(self):
        self.assertEqual(E.boss_event_line(["fleet: line added nuc3: offline"]), "something went wrong")
        self.assertEqual(E.boss_event_line(["fleet: nuc3: ok -> nuc3: offline"]), "something went wrong")
        self.assertEqual(E.boss_event_line(["devices.nuc3: ok -> offline"]), "something went wrong")

    def test_normal_fleet_line_stays_silent(self):
        self.assertEqual(E.boss_event_line(["fleet: line added nuc2: ok 2 jobs"]), "")

    def test_recovery_direction_reads_as_fixed(self):
        for raw in ("devices.nuc3: offline -> ok",
                    "devices.nuc3: offline->ok",
                    "devices.nuc3: down -> ok",
                    "devices.nuc3: unreachable -> ok",
                    "fleet: nuc3: offline -> nuc3: ok",
                    "fleet: nuc3: offline->nuc3: ok"):
            self.assertEqual(E.boss_event_line([raw]), "it is fixed", raw)

    def test_recovery_does_not_mask_a_new_failure(self):
        self.assertEqual(E.boss_event_line(["devices.nuc3: ok -> offline"]), "something went wrong")
        self.assertEqual(E.boss_event_line(["devices.nuc3: offline -> down"]), "something went wrong")
        self.assertEqual(E.boss_event_line(["devices.nuc3: offline -> not ok"]), "")

    def test_change_broken_fleet_removed_and_changed(self):
        self.assertTrue(E._change_broken("fleet: line removed nuc3: ok"))
        self.assertTrue(E._change_broken("fleet: line changed nuc3: ok"))
        self.assertFalse(E._change_broken("fleet: line added nuc2: ok 2 jobs"))

    def test_down_to_is_not_a_failure(self):
        self.assertEqual(E.boss_event_line(["jobs down to 2"]), "")
        self.assertFalse(E._change_broken("jobs down to 2"))
        self.assertEqual(E.boss_event_line(["devices.nuc3: down"]), "something went wrong")


if __name__ == "__main__":
    unittest.main()
