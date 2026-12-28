"""Wake progress reporting tests.

The wake used to end with a silence reply unless something felt "worth telling". These tests
pin the fix: every fired wake prompt requires one short plain progress line to Boss and forbids
the silence token, a refused sink is retried instead of being recorded as delivered, and a
simulated wake turn emits the progress message.
"""
from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import wake_engine as E  # noqa: E402
import test_wake_engine as B  # noqa: E402

SILENCE_MARKERS = {"[SILENT]", "SILENT", "NO_REPLY", "NO REPLY"}


def simulated_wake_turn(prompt, meta=None):
    """Model one hidden wake turn: obey the prompt's report rule.

    A permissive prompt lets the turn end silent; the fixed prompt names the progress point
    and requires one short plain line, which the gateway delivers.
    """
    if "If nothing is worth telling, reply exactly [SILENT]" in prompt:
        return ""
    m = re.search(r"This wake fired because: (.+?)\.\n", prompt)
    point = m.group(1).strip() if m else ""
    if not point:
        return ""
    line = "Progress: " + point
    return "" if line.strip().upper() in SILENCE_MARKERS else line


class WakeProgressTest(B.EngineBase):
    def engine_for(self, sink, now):
        return E.WakeEngine(sink, cfg=self.cfg, clock=lambda: now[0], note_module=B.WN,
                            snapshot_provider=lambda c: dict(self.snap),
                            state_path=str(self.dir / "wake-progress-state.json"))

    def test_1_prompt_requires_progress_line_and_forbids_silence(self):
        now = [B.pt_ts(20, 0)]
        e = self.engine_for(self.sink, now)
        e.poll()
        now[0] += 300
        self.snap["devices"] = {"devices": {"nuc": "on", "nuc2": "on"}}
        out = e.poll()
        self.assertTrue(out["fired"])
        prompt, meta = self.sink.calls[0]
        self.assertNotIn("If nothing is worth telling", prompt)
        self.assertNotIn("reply exactly [SILENT]", prompt)
        self.assertIn("TELL BOSS NOW (required, do not wait to be asked)", prompt)
        self.assertIn("Never reply [SILENT]", prompt)
        self.assertIn("a merge, a verdict, a block, queue movement", prompt)
        self.assertEqual(meta["progress_line"], "a device changed")
        self.assertEqual(out["progress_line"], "a device changed")
        self.assertIn("This wake fired because: a device changed.", prompt)

    def test_2_simulated_wake_turn_emits_progress_message(self):
        emitted = []
        orig = self.sink

        def wake_sink(prompt, meta):
            orig(prompt, meta)
            reply = simulated_wake_turn(prompt, meta)
            if reply:
                emitted.append(reply)
            return True

        now = [B.pt_ts(20, 0)]
        e = self.engine_for(wake_sink, now)
        e.poll()
        now[0] += 300
        self.snap["router"] = {"queued": 2}
        out = e.poll()
        self.assertTrue(out["fired"])
        self.assertEqual(len(emitted), 1)
        self.assertTrue(emitted[0].startswith("Progress: "))
        self.assertIn("queued changed", emitted[0])
        self.assertNotIn("[SILENT]", emitted[0])

    def test_3_simulator_shows_old_silence_contract_dropped_the_message(self):
        self.assertEqual(simulated_wake_turn("If nothing is worth telling, reply exactly [SILENT] and nothing else."), "")
        self.assertEqual(simulated_wake_turn("This wake fired because: a verdict came in.\n"), "Progress: a verdict came in")

    def test_4_progress_line_covers_merge_verdict_block_and_queue(self):
        cases = [
            ("pr 12 merged", "a pull request went through"),
            ("result:W-9 verdict: pass", "a verdict came in"),
            ("job W-3 state blocked", "something is blocked"),
            ("nudge:handoff:handoff-9.json", "new work in the queue"),
            ("nudge:handoff:failed-job-3", "new work in the queue"),
        ]
        for raw, want in cases:
            self.assertIn(want, E.boss_progress_line([raw]), raw)

    def test_5_failed_delivery_is_not_lost_and_retries(self):
        sink = B.Sink(ok=False)
        now = [B.pt_ts(20, 0)]
        e = self.engine_for(sink, now)
        e.poll()
        now[0] += 300
        self.snap["devices"] = {"devices": {"nuc": "on", "nuc2": "on"}}
        first = e.poll()
        self.assertFalse(first["fired"])
        self.assertEqual(first["suppressed"], "delivery_failed")
        self.assertTrue(first["delivery_failed"])
        self.assertFalse(first["injected"])
        self.assertEqual(len(sink.calls), 1)
        sink.ok = True
        now[0] += 301
        second = e.poll()
        self.assertTrue(second["fired"])
        self.assertTrue(second["injected"])
        self.assertEqual(len(sink.calls), 2)
        self.assertIn("This wake fired because: a device changed.", sink.calls[1][0])

    def test_6_failed_nudge_delivery_retries_after_backoff(self):
        sink = B.Sink(ok=False)
        now = [B.pt_ts(20, 0)]
        e = self.engine_for(sink, now)
        e.poll()
        e.nudge("boss_message:hello", "boss message")
        now[0] += 1
        first = e.poll()
        self.assertFalse(first["fired"])
        self.assertEqual(first["suppressed"], "delivery_failed")
        sink.ok = True
        now[0] += 30  # inside the retry backoff
        self.assertIsNone(e.poll())
        now[0] += 31
        second = e.poll()
        self.assertTrue(second["fired"])
        self.assertTrue(second["injected"])
        self.assertEqual(len(sink.calls), 2)

    def test_7_progress_line_handles_failed_or_blocked_merge_and_ids(self):
        self.assertEqual(E.boss_progress_line(["pr 12 merged"]), "a pull request went through")
        self.assertEqual(E.boss_progress_line(["merge failed"]), "something failed")
        self.assertEqual(E.boss_progress_line(["merge blocked"]), "something is blocked")
        self.assertEqual(E.boss_progress_line(["emergency"]), "something changed")
        self.assertEqual(E.boss_progress_line(["jobs.W-3: state"]), "something changed")
        self.assertEqual(E.boss_progress_line(["jobs.W9: state"]), "something changed")
        self.assertEqual(E.boss_progress_line(["cost:$50 used"]), "something changed")
        self.assertEqual(E.boss_progress_line(["C:/secret/path.log"]), "something changed")
        self.assertEqual(E.boss_progress_line(["no colon at all here"]), "something changed")
        self.assertEqual(E.boss_progress_line(["router.queued: 1 -> 2"]), "queued changed")
        self.assertEqual(E.boss_progress_line([]), "a routine check, with no changes")

    def test_8_timer_failed_delivery_retries_after_backoff(self):
        sink = B.Sink(ok=False)
        now = [B.pt_ts(20, 0)]
        e = self.engine_for(sink, now)
        e.poll()
        now[0] += 300
        self.snap["devices"] = {"devices": {"nuc": "on", "nuc2": "on"}}
        first = e.poll()
        self.assertFalse(first["fired"])
        self.assertEqual(first["suppressed"], "delivery_failed")
        sink.ok = True
        now[0] += 61
        second = e.poll()
        self.assertTrue(second["fired"])
        self.assertTrue(second["injected"])

    def test_9_nudge_event_keeps_siblings_pending_after_one_fires(self):
        sink = B.Sink(ok=True)
        now = [B.pt_ts(20, 0)]
        e = self.engine_for(sink, now)
        e.poll()
        e.nudge("boss_message:one", "boss message")
        e.nudge("boss_message:two", "boss message")
        now[0] += 1
        first = e.poll()
        self.assertTrue(first["fired"])
        self.assertEqual(len(sink.calls), 1)
        self.assertEqual(len(e.pending), 1)

    def test_10_failed_nudge_retries_before_sibling_with_cooldown(self):
        sink = B.Sink(ok=False)
        now = [B.pt_ts(20, 0)]
        e = self.engine_for(sink, now)
        e.cfg["nudge_cooldown_seconds"] = 120
        e.poll()
        e.nudge("boss_message:one", "boss message")
        e.nudge("boss_message:two", "boss message")
        now[0] += 1
        first = e.poll()
        self.assertEqual(first["suppressed"], "delivery_failed")
        self.assertEqual([p["id"] for p in e.pending], ["boss_message:one", "boss_message:two"])
        sink.ok = True
        now[0] += 61
        second = e.poll()
        self.assertTrue(second["fired"])
        self.assertIn("boss_message:one", second["reason"])
        self.assertEqual([p["id"] for p in e.pending], ["boss_message:two"])

    def test_11_structured_prefixes_and_negative_values_never_fake_outcomes(self):
        self.assertEqual(E.boss_progress_line(["nudge:handoff:handoff-merge-pr12.json"]), "new work in the queue")
        self.assertEqual(E.boss_progress_line(["nudge:boss_message:why did it fail?"]), "new activity")
        self.assertEqual(E.boss_progress_line(["jobs.blocked: 1 -> 0"]), "something changed")
        self.assertEqual(E.boss_progress_line(["prs.merged: false"]), "something changed")
        self.assertEqual(E.boss_progress_line(["prs.merged: false -> true"]), "something changed")
        self.assertEqual(E.boss_progress_line(["prs.state: open -> merged"]), "a pull request went through")
        self.assertEqual(E.boss_progress_line(["quiet_exemption:broken"]), "something looks broken")
        self.assertEqual(E.boss_progress_line(["devices.nuc2: offline -> on"]), "a device changed")
        self.assertEqual(E.boss_progress_line(["not merged"]), "something changed")
        self.assertEqual(E.boss_progress_line(["pr 12: merge conflict"]), "something is blocked")
        self.assertEqual(E.boss_progress_line(["prs.state: open -> merge conflict"]), "something is blocked")
        self.assertEqual(E.boss_progress_line(["prs.state: open -> never merged"]), "something changed")
        self.assertEqual(E.boss_progress_line(["prs.state: open -> cannot merge"]), "something changed")
        self.assertEqual(E.boss_progress_line(["prs.state: open -> unmerged"]), "something changed")
        self.assertEqual(E.boss_progress_line(["jobs.state: -> not blocked"]), "something changed")

    def test_13_repeated_delivery_failure_backs_off_and_reports_error(self):
        sink = B.Sink(ok=False)
        now = [B.pt_ts(20, 0)]
        e = self.engine_for(sink, now)
        e.poll()
        e.pending.append({"id": "handoff:h1.json", "detail": "handoff", "kind": "handoff"})
        now[0] += 1
        first = e.poll()
        self.assertEqual(first["suppressed"], "delivery_failed")
        self.assertEqual(first["delivery_failures"], 1)
        self.assertEqual(first["retry_in"], 60.0)
        self.assertEqual(e.pending[0]["kind"], "handoff")
        now[0] += 61
        second = e.poll()
        self.assertEqual(second["suppressed"], "delivery_failed")
        self.assertEqual(second["delivery_failures"], 2)
        self.assertEqual(second["retry_in"], 120.0)
        now[0] += 61  # still inside the doubled backoff
        self.assertIsNone(e.poll())
        now[0] += 60
        sink.ok = True
        third = e.poll()
        self.assertTrue(third["fired"])
        self.assertEqual(e.delivery_failures, 0)

    def test_12_failed_restart_announcement_retries_after_backoff(self):
        sink = B.Sink(ok=False)
        now = [B.pt_ts(20, 0)]
        e = self.engine_for(sink, now)
        e.poll()
        e.restart_pending = True
        first = e.poll()
        self.assertFalse(first["fired"])
        self.assertEqual(first["suppressed"], "delivery_failed")
        self.assertTrue(e.restart_pending)
        sink.ok = True
        now[0] += 30
        self.assertIsNone(e.poll())
        now[0] += 31
        second = e.poll()
        self.assertTrue(second["fired"])
        self.assertEqual(second["reason"], "restart")
        self.assertFalse(e.restart_pending)

    def test_14_many_delivery_failures_cap_backoff_without_overflow(self):
        sink = B.Sink(ok=False)
        now = [B.pt_ts(20, 0)]
        e = self.engine_for(sink, now)
        e.poll()
        e.delivery_failures = 2000
        e.nudge("boss_message:many", "boss message")
        now[0] += 1
        out = e.poll()
        self.assertEqual(out["suppressed"], "delivery_failed")
        self.assertEqual(out["retry_in"], 900.0)

    def test_15_boss_message_during_active_turn_is_consumed_handoff_kept(self):
        sink = B.Sink(ok=True)
        now = [B.pt_ts(20, 0)]
        e = self.engine_for(sink, now)
        e.poll()
        before = len(e.history)
        e.set_turn_active(True, now[0])
        e.nudge("boss_message:hi", "boss message")
        e.nudge("handoff:h1.json", "handoff")
        e.pending[-1]["kind"] = "handoff"
        now[0] += 1
        out = e.poll()
        self.assertFalse(out["fired"])
        self.assertEqual([p["id"] for p in e.pending], ["handoff:h1.json"])
        e.set_turn_active(False)
        now[0] += 2
        out2 = e.poll()
        self.assertTrue(out2["fired"])
        self.assertIn("handoff:h1.json", out2["reason"])
        self.assertEqual(len(sink.calls), 1)
        self.assertGreater(len(e.history), before)

    def test_16_repeated_blocked_polls_record_deferral_once(self):
        sink = B.Sink(ok=True)
        now = [B.pt_ts(20, 0)]
        e = self.engine_for(sink, now)
        e.poll()
        e.set_turn_active(True, now[0])
        e.nudge("handoff:h2.json", "handoff")
        e.pending[-1]["kind"] = "handoff"
        before = len(e.history)
        for i in range(3):
            now[0] += 1
            r = e.poll()
            self.assertEqual(r["suppressed"], "turn_active")
        self.assertEqual(len(e.history), before + 1)


if __name__ == "__main__":
    unittest.main()
