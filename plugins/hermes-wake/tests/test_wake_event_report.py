"""Event-driven wake reporting tests.

The wake must tell Boss one short plain line only when the state changed since the last
wake (a new problem, a fix started, something fixed, or an open PR reviewed, merged or
blocked). When nothing changed the wake must stay silent. The old failure was that the
wake prompt allowed the turn to end with the silence token, which the gateway drops.
These tests simulate the wake turn from the real prompt and meta, check the plain line,
and check that the persisted last-state marker suppresses repeats.
"""
from __future__ import annotations

import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import wake_engine as E  # noqa: E402
import test_wake_engine as B  # noqa: E402

FORBIDDEN = re.compile(r"[$]|\bW-\d|\bPR\s*#|\b\d{2,}\b|token\s*\d|cost|C:/", re.I)


def simulated_event_turn(prompt, meta):
    """Model one hidden wake turn: read the required plain line and never use SILENT."""
    required = re.search(r"Required plain line[^:]*: ([^\n]+)", prompt)
    line = required.group(1).strip() if required else str(meta.get("boss_line") or "")
    if not line or line.strip().upper() in ("[SILENT]", "SILENT", "NO_REPLY"):
        return ""
    return line


class EventReportTest(B.EngineBase):
    def engine_for(self, sink, now, state_path=None):
        return E.WakeEngine(sink, cfg=self.cfg, clock=lambda: now[0], note_module=B.WN,
                            snapshot_provider=lambda c: dict(self.snap),
                            state_path=str(state_path or (self.dir / "event-state.json")))

    def test_1_changed_state_emits_right_plain_line(self):
        emitted = []
        orig = self.sink

        def wake_sink(prompt, meta):
            orig(prompt, meta)
            reply = simulated_event_turn(prompt, meta)
            if reply:
                emitted.append(reply)
            return True

        now = [B.pt_ts(20, 0)]
        self.snap["prs"] = {"items": [{"number": 58, "state": "open"}]}
        e = self.engine_for(wake_sink, now)
        e.poll()
        self.snap["prs"] = {"items": [{"number": 58, "state": "merged"}]}
        now[0] += 300
        out = e.poll()
        self.assertTrue(out["fired"])
        self.assertEqual(out["boss_line"], "a pull request went through")
        prompt = self.sink.calls[0][0]
        self.assertIn("Required plain line", prompt)
        self.assertIn("Never reply [SILENT]", prompt)
        self.assertEqual(emitted, ["a pull request went through"])
        self.assertIsNone(FORBIDDEN.search(emitted[0]))

    def test_2_unchanged_state_emits_nothing(self):
        emitted = []
        orig = self.sink

        def wake_sink(prompt, meta):
            orig(prompt, meta)
            reply = simulated_event_turn(prompt, meta)
            if reply:
                emitted.append(reply)
            return True

        now = [B.pt_ts(20, 0)]
        e = self.engine_for(wake_sink, now)
        e.poll()
        for _ in range(3):
            now[0] += 300
            out = e.poll()
            self.assertFalse(out["fired"])
            self.assertEqual(out["suppressed"], "no_change")
        self.assertEqual(emitted, [])
        self.assertEqual(len(self.sink.calls), 0)

    def test_3_event_phrases_cover_problem_fix_and_pr_moves(self):
        cases = [
            ("quiet_exemption:broken", "something went wrong"),
            ("jobs.state: working -> problem", "something went wrong"),
            ("jobs.state: open -> fix started", "I am fixing it"),
            ("jobs.state: open -> fixing", "I am fixing it"),
            ("jobs.state: open -> fixing failed", "something went wrong"),
            ("jobs.state: fixing -> fixed", "it is fixed"),
            ("prs.state: open -> reviewed", "a pull request was reviewed"),
            ("prs.state: open -> merged", "a pull request went through"),
            ("prs.state: open -> blocked", "a pull request is blocked"),
            ("prs.state: open -> merge conflict", "a pull request is blocked"),
            ("prs.state: open -> merge failed", "something went wrong"),
            ("prs.state: open -> ready to merge", ""),
            ("prs.state: open -> needs review", ""),
            ("prs.state: open -> review requested", ""),
            ("prs.state: open -> verdict pending", ""),
            ("prs.state: open -> needs fixing", ""),
            ("prs.state: open -> will be fixed", ""),
            ("prs.state: open -> not fixed", ""),
            ("jobs.state: running -> blocked", "something is blocked"),
            ("prs.state: open -> conflict resolved", "it is fixed"),
            ("prs.state: open -> problem fixed", "it is fixed"),
            ("prs.state: open -> error fixed", "it is fixed"),
            ("jobs.state: open -> problem will be fixed", ""),
            ("jobs.state: open -> error needs to be cleared", ""),
            ("jobs.state: open -> problem fixed but tests failed", "something went wrong"),
            ("jobs.state: open -> tests failed, needs a rerun", "something went wrong"),
            ("prs.state: open -> blocked, awaiting review", "a pull request is blocked"),
            ("prs.state: open -> problem fixed but tests failed, needs rerun", "something went wrong"),
            ("jobs.state: open -> request failed", "something went wrong"),
            ("jobs.state: open -> merged", ""),
            ("jobs.state: open -> reviewed", ""),
            ("jobs.state: blocked -> running", ""),
            ("prs.state: merged -> open", ""),
            ("progress.state: a -> merged", ""),
            ("prs.state: open -> not merged", ""),
            ("nudge:handoff", ""),
            ("nudge:result", ""),
            ("nudge:timer", ""),
        ]
        for raw, want in cases:
            self.assertEqual(E.boss_event_line([raw]), want, raw)
        self.assertEqual(E.boss_event_line([]), "")

    def test_4_line_never_leaks_cost_tokens_ids_or_raw_report(self):
        noisy = [
            "cost:$50 used by W-123 token 9500",
            "result:W-20261227 raw report text says 12 passed, cost $3",
            "C:/secret/path.log 12345",
        ]
        for raw in noisy:
            line = E.boss_event_line([raw])
            if line:
                self.assertIsNone(FORBIDDEN.search(line), line)

    def test_5_persisted_marker_suppresses_repeat_after_reload(self):
        now = [B.pt_ts(20, 0)]
        state_path = self.dir / "marker-state.json"
        self.snap["prs"] = {"items": [{"number": 58, "state": "open"}]}
        e = self.engine_for(self.sink, now, state_path)
        e.poll()
        self.snap["prs"] = {"items": [{"number": 58, "state": "merged"}]}
        now[0] += 300
        first = e.poll()
        self.assertTrue(first["fired"])
        saved = json.loads(state_path.read_text(encoding="utf-8"))
        self.assertTrue(saved.get("last_report_marker"))

        sink2 = B.Sink()
        e2 = E.WakeEngine(sink2, cfg=self.cfg, clock=lambda: now[0], note_module=B.WN,
                          snapshot_provider=lambda c: dict(self.snap), state_path=str(state_path))
        now[0] += 300
        repeat = e2._fire("timer", now[0], True, snapshot=e._ensure_fields(e._collect_snapshot()),
                          changes=list(first["changes"]))
        self.assertFalse(repeat["fired"])
        self.assertEqual(repeat["suppressed"], "repeat_state")
        self.assertEqual(len(sink2.calls), 0)

    def test_6_distinct_nudge_events_with_same_text_both_fire(self):
        now = [B.pt_ts(20, 0)]
        e = self.engine_for(self.sink, now)
        e.poll()  # prime baseline
        first = e._fire("nudge:ev-1", now[0] + 60, False, changes=["nudge:handoff"], event_id="ev-1")
        second = e._fire("nudge:ev-2", now[0] + 120, False, changes=["nudge:handoff"], event_id="ev-2")
        self.assertTrue(first["fired"])
        self.assertTrue(second["fired"])
        self.assertEqual(second["boss_line"], "")
        self.assertEqual(len(self.sink.calls), 2)

    def test_7_prompt_without_event_line_has_no_required_line(self):
        now = [B.pt_ts(20, 0)]
        e = self.engine_for(self.sink, now)
        prompt = e._build_prompt("timer", now[0], None, "", {}, [], "")
        self.assertNotIn("Required plain line", prompt)
        self.assertNotIn("Never reply [SILENT]", prompt)
        self.assertNotIn("worth telling", prompt)
        self.assertIn("send Boss no line; reply exactly [SILENT]", prompt)
        prompt2 = e._build_prompt("timer", now[0], None, "", {}, ["prs.state: open -> merged"], "")
        self.assertIn("Required plain line", prompt2)
        self.assertIn("a pull request went through", prompt2)

    def test_8_same_text_different_state_both_fire(self):
        now = [B.pt_ts(20, 0)]
        e = self.engine_for(self.sink, now)
        e.poll()  # prime baseline
        snap1 = dict(self.snap, prs={"items": [{"number": 58, "state": "merged"}]})
        snap2 = dict(self.snap, prs={"items": [{"number": 59, "state": "merged"}]})
        first = e._fire("timer", now[0] + 900, True, snapshot=snap1,
                        changes=["prs.state: open -> merged"])
        second = e._fire("timer", now[0] + 1800, True, snapshot=snap2,
                         changes=["prs.state: open -> merged"])
        self.assertTrue(first["fired"])
        self.assertTrue(second["fired"])
        self.assertEqual(first["boss_line"], "a pull request went through")

    def test_9_failure_phrase_is_not_cut_by_three_phrase_cap(self):
        line = E.boss_event_line([
            "prs.state: a -> merged",
            "prs.state: b -> reviewed",
            "prs.state: c -> blocked",
            "jobs.state: x -> problem",
        ])
        parts = line.split("; ")
        self.assertEqual(len(parts), 3)
        self.assertEqual(parts[0], "something went wrong")
        line2 = E.boss_event_line([
            "prs.state: a -> merged",
            "prs.state: b -> reviewed",
            "prs.state: c -> blocked",
            "jobs.state: d -> blocked",
        ])
        parts2 = line2.split("; ")
        self.assertEqual(len(parts2), 3)
        self.assertEqual(parts2[0], "a pull request is blocked")
        self.assertEqual(parts2[1], "something is blocked")


GUARD_DIR = ROOT.parents[1] / "patches" / "hermes-agent" / "wake-boss-line-delivery"
if str(GUARD_DIR) not in sys.path:
    sys.path.insert(0, str(GUARD_DIR))
import wake_line_guard as G  # noqa: E402


class DeliveryToChatTest(B.EngineBase):
    """End-to-end from the wake prompt to the chat send through the gateway guard."""

    def engine_for(self, sink, now, state_path=None):
        return E.WakeEngine(sink, cfg=self.cfg, clock=lambda: now[0], note_module=B.WN,
                            snapshot_provider=lambda c: dict(self.snap),
                            state_path=str(state_path or (self.dir / "delivery-state.json")))

    def _deliver_through_guard(self, prompt, model_reply, intentional_silence):
        """Model the gateway delivery seam: the wake prompt is the CURRENT inbound text and
        history holds only earlier turns, so the guard reads it from inbound_text."""
        sends = []
        verdict = G.apply_wake_line_guard(prompt, model_reply, intentional_silence,
                                          is_internal=True)
        response, silent = verdict if verdict is not None else (model_reply, intentional_silence)
        if not silent and response:
            sends.append(response)
        return sends

    def test_10_changed_state_reply_silent_token_still_sends_line_once(self):
        prompts = []
        now = [B.pt_ts(20, 0)]
        self.snap["prs"] = {"items": [{"number": 58, "state": "open"}]}

        def wake_sink(prompt, meta):
            prompts.append(prompt)
            return True

        e = self.engine_for(wake_sink, now)
        e.poll()
        self.snap["prs"] = {"items": [{"number": 58, "state": "merged"}]}
        now[0] += 300
        out = e.poll()
        self.assertTrue(out["fired"])
        self.assertIn("WAKE_BOSS_LINE: a pull request went through", prompts[0])
        # The hidden wake turn ends with the silence token: the line still goes out, once.
        sends = self._deliver_through_guard(prompts[0], "[SILENT]", True)
        self.assertEqual(sends, ["a pull request went through"])
        self.assertEqual(len(sends), 1)

    def test_11_unchanged_state_sends_nothing_even_if_model_writes_a_line(self):
        now = [B.pt_ts(20, 0)]
        e = self.engine_for(self.sink, now)
        e.poll()
        prompt = e._build_prompt("timer", now[0], None, "", {}, [], "")
        self.assertIn("WAKE_BOSS_LINE: NONE", prompt)
        self.assertEqual(self._deliver_through_guard(prompt, "a pull request went through", False), [])
        # and the unchanged timer never even calls the wake sink
        now[0] += 300
        out = e.poll()
        self.assertFalse(out["fired"])
        self.assertEqual(len(self.sink.calls), 0)

    def test_12_non_timer_path_does_not_repeat_unchanged_line(self):
        now = [B.pt_ts(20, 0)]
        e = self.engine_for(self.sink, now)
        e.poll()
        snap = dict(self.snap, prs={"items": [{"number": 58, "state": "merged"}]})
        changes = ["prs.58.state: open -> merged"]
        first = e._fire("nudge:ev-1", now[0] + 60, False, snapshot=snap, changes=changes,
                        event_id="ev-1")
        self.assertTrue(first["fired"])
        self.assertEqual(first["boss_line"], "a pull request went through")
        # A new nudge event with the same unchanged state still wakes for its own work,
        # but Boss is not told the same line again.
        second = e._fire("nudge:ev-2", now[0] + 120, False, snapshot=snap, changes=changes,
                         event_id="ev-2")
        self.assertTrue(second["fired"])
        self.assertEqual(second["boss_line"], "")
        prompt2 = self.sink.calls[1][0]
        self.assertIn("WAKE_BOSS_LINE: NONE", prompt2)

    def test_13_real_snapshot_producer_and_second_different_pr_merge(self):
        """Changes come from the real SmartFilter snapshot diff, not hand-made strings."""
        now = [B.pt_ts(20, 0)]
        self.snap["prs"] = {"items": [{"number": 58, "state": "open", "review_state": "none"}]}
        e = self.engine_for(self.sink, now)
        e.poll()
        # PR 58 merges: real producer diff feeds boss_event_line
        self.snap["prs"] = {"items": [{"number": 58, "state": "merged", "review_state": "approved"}]}
        now[0] += 300
        first = e.poll()
        self.assertTrue(first["fired"])
        self.assertEqual(first["boss_line"], "a pull request went through")
        self.assertIn("prs.items:", " ".join(first["changes"]))
        # A second, different PR merges later: a fresh line is emitted even though the
        # phrase is the same and PR 58 is still merged.
        self.snap["prs"] = {"items": [
            {"number": 58, "state": "merged", "review_state": "approved"},
            {"number": 110, "state": "merged", "review_state": "approved"},
        ]}
        now[0] += 300
        second = e.poll()
        self.assertTrue(second["fired"])
        self.assertEqual(second["boss_line"], "a pull request went through")
        self.assertTrue(any("110" in c for c in second["changes"]), second["changes"])
        self.assertNotEqual(second["changes"], first["changes"])
        self.assertEqual(self.sink.calls[1][0].count("WAKE_BOSS_LINE: a pull request went through"), 1)

    def test_14_silence_token_reply_on_no_line_wake_is_silent(self):
        now = [B.pt_ts(20, 0)]
        e = self.engine_for(self.sink, now)
        prompt = e._build_prompt("timer", now[0], None, "", {}, [], "")
        self.assertEqual(self._deliver_through_guard(prompt, "[SILENT]", True), [])

    def test_15_normal_message_after_a_wake_is_never_replaced_or_blanked(self):
        """Prior wake prompts live in history; a later user turn must pass through untouched."""
        self.assertIsNone(G.apply_wake_line_guard(
            "hey, what is the status?", "all good", False, is_internal=False))
        self.assertIsNone(G.apply_wake_line_guard(
            "hey, what is the status?", "all good", False, is_internal=True))


if __name__ == "__main__":
    unittest.main()
