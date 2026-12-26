"""Tests for the additive smarter-wake layer (wake_triage.py).

Run from the package folder:
    python -m unittest discover -s tests -p "test_wake_triage.py" -v

Covers: trivia suppression, real changes wake, coalescing into one wake, 24h
dedupe with escalation, quiet hours (held, then one wake at quiet end; urgent
override on/off), state persistence across restart, engine wrapper end to end
with the real WakeEngine, and the change-line adapter.

24h dedupe is owned by the job report gate (helpers/job_report_gate.py) and this
layer only delegates to it. The dedupe tests use the real gate and skip when that
file is not on the branch yet; TestDedupeOwnership runs either way.
"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import wake_engine as E  # noqa: E402
import wake_note as WN  # noqa: E402
import wake_triage as T  # noqa: E402

PACIFIC = timezone(timedelta(hours=-8))
GATE_PATH = Path(__file__).resolve().parents[3] / "helpers" / "job_report_gate.py"
HAS_GATE = GATE_PATH.is_file()
NEEDS_GATE = unittest.skipUnless(HAS_GATE, "needs helpers/job_report_gate.py from the job report gate PR")


def pt_ts(hour, minute=0, day=25):
    return datetime(2026, 12, day, hour, minute, 0, tzinfo=PACIFIC).timestamp()


class Clock:
    def __init__(self, start):
        self.now = float(start)

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += float(seconds)
        return self.now


class Sink:
    def __init__(self, ok=True):
        self.calls = []
        self.ok = ok

    def __call__(self, prompt, meta):
        self.calls.append((prompt, meta))
        return self.ok


def make_note(path):
    note = WN.new_note(datetime(2026, 12, 25, 20, 0, tzinfo=PACIFIC))
    WN.add_todo(
        note,
        WN.Todo(id="t-001", title="check wake triage", priority="P1", boss_set=True,
                boss_priority_raw="this week", due="2026-12-28", status="open"),
        WN.TaskDetail(id="t-001", goal="stage the layer", steps=["run tests"],
                      done_when="tests pass",
                      updated=WN.fmt_stamp(datetime(2026, 12, 25, 20, 0, tzinfo=PACIFIC))),
    )
    WN.add_background_item(note, WN.BackgroundItem(
        id="bg-001", date="2026-12-25", kind="fyi", text="watcher healthy"))
    res = WN.save_note(path, note, now=datetime(2026, 12, 25, 20, 0, tzinfo=PACIFIC))
    assert res.ok, res.reason


def base_snapshot():
    return {
        "schema": "hermes-wake-snapshot/1",
        "prs": {"count": 1, "items": ["#1d"]},
        "to": {"bytes": 10, "sha256": "a" * 64},
        "devices": {"count": 2, "devices": {"nuc2": "on", "nuc3": "on"}},
        "router": {"queued": 0, "waiting_long": 0, "router_running": True},
        "router_freshness": {"heartbeat_at": "t0"},
        "cron": {"items": [{"id": "c1", "enabled": True, "last_status": "ok"}]},
        "job_board": {"bytes": 50, "rows": 3, "sha256": "b" * 64, "flags": []},
        "goals": {"bytes": 20, "items": ["- goal a"]},
        "manager_results": [{"title": "W-1 done"}],
        "fleet_refresh": {"updated": "x", "lines": 5, "sha256": "c" * 64},
        "wake_note": {"present": True},
        "latest_results": [{"job": "j1", "verdict": "PASS"}],
        "limits": {"claude": {"text": "used 20%"}, "opencode": {"text": "used 5%"}},
        "nudges": {"inbox_dir": "", "results_head": ""},
        "sources": [],
        "fetched_at": 1,
    }


class EngineEnv:
    """Real WakeEngine in a temp dir with a mutable snapshot provider."""

    def __init__(self, tmp, start, sleep_quiet_note=False, **triage_cfg):
        self.tmp = Path(tmp)
        (self.tmp / "inbox").mkdir(exist_ok=True)
        self.note_path = self.tmp / "03-NOTES" / "HERMES-WAKE-NOTE.md"
        self.note_path.parent.mkdir(exist_ok=True)
        if not self.note_path.exists():
            make_note(self.note_path)
        results = self.tmp / "RESULTS-FOR-HERMES.md"
        results.write_text("## W-1 done\n- finished\n", encoding="utf-8")
        self.snap = base_snapshot()
        self.clock = Clock(start)
        self.sink = Sink()
        cfg = {
            "interval_seconds": 300, "nudge_poll_seconds": 3600,
            "quiet_start_hour": 22, "quiet_end_hour": 7, "note_tz_offset": -8,
            "wake_note": str(self.note_path), "results": str(results),
            "inbox_dir": str(self.tmp / "inbox"), "watcher_state": "",
            "to_hermes": "", "goals": "", "device_status": "", "router_heartbeat": "",
            "cron_jobs": "", "jobs_md": "", "fleet_md": "", "results_dir": "",
            "limits_claude": "", "limits_opencode": "", "collector_bin": "",
            "turn_active_seconds": 0, "nudge_cooldown_seconds": 0,
            "restart_announce": False,
        }
        self.engine = E.WakeEngine(
            self.sink, cfg=cfg, clock=self.clock, note_module=WN,
            snapshot_provider=lambda _cfg: json.loads(json.dumps(self.snap)),
            state_path=str(self.tmp / "engine-state.json"),
        )
        self.layer = T.wrap_engine(self.engine, **triage_cfg)


# --------------------------------------------------------------------------- #
# classification
# --------------------------------------------------------------------------- #

class TestClassify(unittest.TestCase):
    def test_transitions_are_meaningful(self):
        c = T.classify({"kind": "job_state", "key": "W-1", "from": "running", "to": "done"})
        self.assertTrue(c["meaningful"])
        self.assertEqual(c["category"], "transition")
        self.assertEqual(c["severity"], 2)

    def test_same_state_is_trivia(self):
        c = T.classify({"kind": "job_state", "key": "W-1", "from": "running", "to": "running"})
        self.assertFalse(c["meaningful"])
        self.assertEqual(c["reason"], "unchanged_state")

    def test_failures_are_urgent(self):
        for kind in ("failure", "job_failed", "device_offline", "blocked"):
            c = T.classify({"kind": kind, "key": "x"})
            self.assertTrue(c["meaningful"], kind)
            self.assertEqual(c["category"], "failure", kind)
            self.assertEqual(c["severity"], 3, kind)
        c = T.classify({"kind": "job_state", "key": "W-2", "from": "running", "to": "failed"})
        self.assertEqual((c["category"], c["severity"]), ("failure", 3))

    def test_milestone_vs_jitter(self):
        c = T.classify({"kind": "progress", "key": "W-1", "progress": "5/10"})
        self.assertTrue(c["meaningful"])
        self.assertEqual(c["category"], "milestone")
        c = T.classify({"kind": "progress", "key": "W-1", "progress": "31/100"})
        self.assertFalse(c["meaningful"])
        self.assertEqual(c["reason"], "progress_jitter")
        c = T.classify({"kind": "progress", "key": "W-1", "progress": "10/10"})
        self.assertTrue(c["meaningful"])
        c = T.classify({"kind": "progress", "key": "W-1", "progress": 52})
        self.assertFalse(c["meaningful"])

    def test_deadline_urgency(self):
        now = pt_ts(12)
        c = T.classify({"kind": "deadline", "key": "t1", "due_at": now + 1800}, now=now)
        self.assertEqual((c["meaningful"], c["category"], c["severity"]), (True, "deadline", 3))
        c = T.classify({"kind": "due_item", "key": "t1", "due_at": now + 86400}, now=now)
        self.assertEqual((c["meaningful"], c["category"], c["severity"]), (True, "deadline", 2))

    def test_low_quota(self):
        c = T.classify({"kind": "low_quota", "key": "claude", "percent": 4})
        self.assertTrue(c["meaningful"])
        c = T.classify({"kind": "low_quota", "key": "claude", "percent": 42})
        self.assertFalse(c["meaningful"])
        c = T.classify({"kind": "low_quota", "key": "claude", "detail": "no number"})
        self.assertFalse(c["meaningful"])
        self.assertEqual(c["reason"], "quota_unknown")

    def test_trivia_kinds_never_wake(self):
        for kind in ("heartbeat", "timestamp", "refresh", "poll", "unchanged",
                     "sha_churn", "counter_jitter", "info", "anything_unknown"):
            c = T.classify({"kind": kind, "key": "x", "detail": "noise"})
            self.assertFalse(c["meaningful"], kind)
            self.assertEqual(c["severity"], 0, kind)

    def test_force_lifts_unknown_kind(self):
        c = T.classify({"kind": "anything_unknown", "key": "x", "force": True})
        self.assertTrue(c["meaningful"])
        self.assertEqual(c["category"], "forced")


# --------------------------------------------------------------------------- #
# trivia suppression
# --------------------------------------------------------------------------- #

class TestTriviaSuppressed(unittest.TestCase):
    def test_500_trivia_events_zero_wakes(self):
        clock = Clock(pt_ts(14))
        layer = T.WakeTriage(clock=clock)
        noise_kinds = ["heartbeat", "timestamp", "sha_churn", "counter_jitter", "info",
                       "poll", "refresh", "mystery_kind"]
        for i in range(500):
            now = clock.advance(7)
            ev = {"kind": noise_kinds[i % len(noise_kinds)], "key": f"field-{i % 9}",
                  "detail": f"tick {i}"}
            res = layer.submit(ev, now=now)
            self.assertFalse(res["accepted"], ev)
            self.assertFalse(res["wake_due"], ev)
            self.assertIsNone(layer.poll(now), ev)
        self.assertEqual(layer.stats["trivia"], 500)
        self.assertEqual(layer.stats["accepted"], 0)
        self.assertEqual(layer.stats["wakes"], 0)
        self.assertIsNone(layer.flush(clock.now))

    def test_progress_jitter_never_wakes(self):
        clock = Clock(pt_ts(14))
        layer = T.WakeTriage(clock=clock)
        for pct in (11, 12, 13, 14, 15, 16, 17, 18, 19, 21, 22, 23):
            now = clock.advance(60)
            res = layer.submit({"kind": "progress", "key": "job-9", "progress": f"{pct}/100"}, now=now)
            self.assertFalse(res["accepted"])
        self.assertEqual(layer.stats["wakes"], 0)


# --------------------------------------------------------------------------- #
# real change wakes
# --------------------------------------------------------------------------- #

class TestRealChangeWakes(unittest.TestCase):
    def test_single_transition_wakes_after_coalesce_window(self):
        clock = Clock(pt_ts(14))
        layer = T.WakeTriage(clock=clock, coalesce_seconds=90)
        res = layer.submit({"kind": "job_state", "key": "W-7", "from": "running", "to": "done",
                            "text": "job_state:W-7 running -> done"}, now=clock.now)
        self.assertTrue(res["accepted"])
        self.assertEqual(res["reason"], "buffered")
        self.assertFalse(res["wake_due"])
        self.assertIsNone(layer.poll(clock.advance(60)))
        payload = layer.poll(clock.advance(31))
        self.assertIsNotNone(payload)
        self.assertEqual(payload["count"], 1)
        self.assertFalse(payload["coalesced"])
        self.assertEqual(payload["reason"], "coalesced")
        self.assertEqual(payload["categories"], ["transition"])
        self.assertEqual(payload["changes"], ["job_state:W-7 running -> done"])
        self.assertEqual(layer.poll(clock.advance(10)), None)

    def test_failure_wakes_immediately(self):
        clock = Clock(pt_ts(14))
        layer = T.WakeTriage(clock=clock)
        res = layer.submit({"kind": "failure", "key": "job-W8", "detail": "job W8 failed"}, now=clock.now)
        self.assertTrue(res["accepted"])
        self.assertTrue(res["wake_due"])
        self.assertEqual(res["severity"], 3)
        payload = layer.poll(clock.now)
        self.assertIsNotNone(payload)
        self.assertEqual(payload["reason"], "urgent")
        self.assertEqual(payload["max_severity"], 3)


# --------------------------------------------------------------------------- #
# coalescing
# --------------------------------------------------------------------------- #

class TestCoalescing(unittest.TestCase):
    def test_six_changes_become_one_wake(self):
        clock = Clock(pt_ts(14))
        layer = T.WakeTriage(clock=clock, coalesce_seconds=90)
        events = [
            {"kind": "job_state", "key": "W-1", "from": "queued", "to": "running"},
            {"kind": "job_state", "key": "W-2", "from": "running", "to": "done"},
            {"kind": "milestone", "key": "W-3", "progress": "5/10"},
            {"kind": "handoff", "key": "handoff-1", "detail": "new handoff"},
            {"kind": "deadline", "key": "todo-7", "due_at": clock.now + 7200},
            {"kind": "result", "key": "W-4", "detail": "W-4 result posted"},
        ]
        for i, ev in enumerate(events):
            clock.advance(5)
            res = layer.submit(ev, now=clock.now)
            self.assertTrue(res["accepted"], ev)
            self.assertIsNone(layer.poll(clock.now), ev)
        self.assertEqual(layer.pending(), 6)
        payload = layer.poll(clock.advance(30))  # 25 + 30 = 55s after first event
        self.assertIsNone(payload)  # still inside the 90s window
        payload = layer.poll(clock.advance(40))
        self.assertIsNotNone(payload)
        self.assertEqual(payload["count"], 6)
        self.assertTrue(payload["coalesced"])
        self.assertEqual(len(payload["changes"]), 6)
        self.assertEqual(layer.stats["wakes"], 1)
        self.assertEqual(
            payload["categories"],
            ["deadline", "handoff", "milestone", "result", "transition"])

    def test_same_signature_twice_in_buffer_counts_once(self):
        clock = Clock(pt_ts(14))
        layer = T.WakeTriage(clock=clock, coalesce_seconds=30)
        ev = {"kind": "job_state", "key": "W-1", "from": "running", "to": "done", "detail": "first"}
        layer.submit(ev, now=clock.now)
        clock.advance(10)
        second = layer.submit(dict(ev, detail="second"), now=clock.now)
        self.assertTrue(second["accepted"])
        self.assertEqual(layer.pending(), 1)
        payload = layer.poll(clock.advance(30))
        self.assertEqual(payload["count"], 1)
        self.assertEqual(payload["events"][0]["detail"], "second")

    def test_buffer_cap_keeps_highest_severity(self):
        clock = Clock(pt_ts(14))
        layer = T.WakeTriage(clock=clock, coalesce_seconds=3600, max_buffer=3)
        layer.submit({"kind": "job_state", "key": "W-1", "from": "queued", "to": "running"}, now=clock.now)
        layer.submit({"kind": "milestone", "key": "W-2", "progress": "5/10"}, now=clock.advance(1))
        layer.submit({"kind": "handoff", "key": "h-1"}, now=clock.advance(1))
        layer.submit({"kind": "result", "key": "W-3"}, now=clock.advance(1))
        layer.submit({"kind": "failure", "key": "W-4", "detail": "W-4 failed"}, now=clock.advance(1))
        self.assertEqual(layer.pending(), 3)
        payload = layer.poll(clock.now)
        self.assertEqual(payload["count"], 3)
        self.assertEqual(payload["max_severity"], 3)
        self.assertIn("failure", payload["categories"])
        self.assertIn("W-4 failed", " ".join(payload["changes"]))

    def test_urgent_flushes_buffer_as_one_merged_wake(self):
        clock = Clock(pt_ts(14))
        layer = T.WakeTriage(clock=clock, coalesce_seconds=120)
        layer.submit({"kind": "job_state", "key": "W-1", "from": "queued", "to": "running"}, now=clock.now)
        layer.submit({"kind": "handoff", "key": "h-1"}, now=clock.advance(10))
        self.assertIsNone(layer.poll(clock.now))
        self.assertEqual(layer.pending(), 2)
        res = layer.submit({"kind": "job_failed", "key": "W-2", "detail": "W-2 failed"},
                           now=clock.advance(10))
        self.assertTrue(res["wake_due"])
        payload = layer.poll(clock.now)
        self.assertEqual(payload["count"], 3)
        self.assertTrue(payload["coalesced"])
        self.assertEqual(payload["reason"], "urgent")
        self.assertEqual(payload["max_severity"], 3)
        self.assertEqual(layer.pending(), 0)


# --------------------------------------------------------------------------- #
# 24h dedupe
# --------------------------------------------------------------------------- #

@NEEDS_GATE
class TestDedupe24h(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.state = str(self.tmp / "triage-state.json")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_repeat_within_24h_suppressed_then_wakes_after(self):
        clock = Clock(pt_ts(14, day=25))
        layer = T.WakeTriage(clock=clock, state_path=self.state, coalesce_seconds=30)
        ev = {"kind": "job_state", "key": "W-5", "from": "running", "to": "done"}
        self.assertTrue(layer.submit(ev, now=clock.now)["accepted"])
        self.assertEqual(layer.poll(clock.advance(30))["count"], 1)

        # 11 hours later: same signature -> deduped, no wake even after the window
        t0 = clock.now
        clock.now = pt_ts(1, day=26)
        res = layer.submit(dict(ev), now=clock.now)
        self.assertFalse(res["accepted"])
        self.assertEqual(res["reason"], "dedupe_24h")
        self.assertIsNone(layer.poll(clock.advance(600)))
        self.assertEqual(layer.stats["wakes"], 1)

        # 23h59m after the first wake: still deduped
        clock.now = t0 + 86340
        res = layer.submit(dict(ev), now=clock.now)
        self.assertEqual(res["reason"], "dedupe_24h")

        # past 24h: accepted again and wakes once
        clock.now = t0 + 86401
        res = layer.submit(dict(ev), now=clock.now)
        self.assertTrue(res["accepted"], res)
        payload = layer.poll(clock.advance(30))
        self.assertIsNotNone(payload)
        self.assertEqual(payload["count"], 1)
        self.assertEqual(layer.stats["wakes"], 2)

    def test_different_target_is_not_deduped(self):
        clock = Clock(pt_ts(14))
        layer = T.WakeTriage(clock=clock, state_path=self.state, coalesce_seconds=30)
        layer.submit({"kind": "job_state", "key": "W-5", "from": "running", "to": "done"}, now=clock.now)
        layer.poll(clock.advance(30))
        res = layer.submit({"kind": "job_state", "key": "W-5", "from": "done", "to": "failed"},
                           now=clock.advance(60))
        self.assertTrue(res["accepted"])
        self.assertEqual(res["severity"], 3)

    def test_escalation_beats_dedupe(self):
        clock = Clock(pt_ts(14))
        layer = T.WakeTriage(clock=clock, state_path=self.state, coalesce_seconds=30)
        # a deadline two days out: meaningful, severity 2
        far = {"kind": "deadline", "key": "todo-9", "due_at": clock.now + 2 * 86400}
        self.assertEqual(layer.submit(far, now=clock.now)["severity"], 2)
        self.assertEqual(layer.poll(clock.advance(30))["count"], 1)
        clock.advance(60)
        # same signature, same severity -> deduped
        self.assertEqual(layer.submit(dict(far), now=clock.now)["reason"], "dedupe_24h")
        # same signature, now urgent (due within an hour) -> escalation accepted
        near = {"kind": "deadline", "key": "todo-9", "due_at": clock.now + 600}
        res = layer.submit(near, now=clock.now)
        self.assertTrue(res["accepted"], res)
        self.assertEqual(res["severity"], 3)
        self.assertEqual(res["reason"], "wake_due")
        self.assertEqual(layer.stats["escalated"], 1)

    def test_buffered_event_does_not_poison_dedupe(self):
        clock = Clock(pt_ts(14))
        ev = {"kind": "job_state", "key": "W-8", "from": "running", "to": "done"}
        a = T.WakeTriage(clock=clock, state_path=self.state, coalesce_seconds=600)
        self.assertTrue(a.submit(ev, now=clock.now)["accepted"])
        self.assertEqual(a.pending(), 1)
        # never delivered: a fresh layer on the same gate state must accept the same event
        b = T.WakeTriage(clock=clock, state_path=self.state, coalesce_seconds=600)
        res = b.submit(dict(ev), now=clock.advance(10))
        self.assertTrue(res["accepted"], res)

    def test_deduped_noise_does_not_extend_window(self):
        clock = Clock(pt_ts(14, day=25))
        layer = T.WakeTriage(clock=clock, state_path=self.state, coalesce_seconds=30,
                             dedupe_seconds=3600)
        ev = {"kind": "result", "key": "W-9", "detail": "W-9 posted"}
        layer.submit(ev, now=clock.now)
        layer.poll(clock.advance(30))
        first = clock.now - 30
        for minutes in (10, 20, 30, 40, 50):
            clock.now = first + minutes * 60
            self.assertEqual(layer.submit(dict(ev), now=clock.now)["reason"], "dedupe_24h")
        # the window starts at the delivered wake (first + 30s), not at submit
        clock.now = first + 3631
        self.assertTrue(layer.submit(dict(ev), now=clock.now)["accepted"])


class StubGate:
    """Minimal gate test double: records keys, answers check/record calls."""

    def __init__(self, state_path, dedupe_hours=24.0):
        self.state_path = state_path
        self.dedupe_hours = dedupe_hours
        self.sent = {}
        self.checks = 0
        self.records = 0

    def check_alert(self, key, message, now=None):
        self.checks += 1
        class D:
            send = key.lower() not in self.sent and message.lower() not in self.sent.values()
        return D()

    def record_alert(self, key, message, now=None):
        self.records += 1
        self.sent[key.lower()] = message.lower()
        return {"send": True}


class TestDedupeOwnership(unittest.TestCase):
    def test_layer_state_has_no_dedupe_memory(self):
        state = T.WakeTriage(clock=Clock(pt_ts(14)))
        self.assertNotIn("seen", state.export_state())
        self.assertNotIn("seen", T.DEFAULTS)
        self.assertNotIn("max_seen", T.DEFAULTS)

    def test_layer_delegates_to_gate_and_keeps_nothing(self):
        clock = Clock(pt_ts(14))
        gate = StubGate("unused.json")
        layer = T.WakeTriage(clock=clock, coalesce_seconds=30, dedupe=gate)
        ev = {"kind": "job_state", "key": "W-5", "from": "running", "to": "done"}
        self.assertTrue(layer.submit(ev, now=clock.now)["accepted"])
        self.assertEqual(gate.records, 0, "submit must not record in the gate")
        self.assertEqual(layer.poll(clock.advance(30))["count"], 1)
        self.assertGreaterEqual(gate.records, 1, "delivery must be recorded in the gate")
        res = layer.submit(dict(ev), now=clock.advance(60))
        self.assertFalse(res["accepted"])
        self.assertEqual(res["reason"], "dedupe_24h")
        self.assertGreaterEqual(gate.checks, 2)
        self.assertNotIn("seen", layer.export_state())

    @unittest.skipIf(HAS_GATE, "gate module present, real gate tests run in TestDedupe24h")
    def test_without_gate_module_dedupe_is_off(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            clock = Clock(pt_ts(14))
            layer = T.WakeTriage(clock=clock, state_path=str(tmp / "s.json"), coalesce_seconds=30)
            self.assertIsNone(layer.dedupe)
            ev = {"kind": "job_state", "key": "W-5", "from": "running", "to": "done"}
            layer.submit(ev, now=clock.now)
            layer.poll(clock.advance(30))
            res = layer.submit(dict(ev), now=clock.advance(60))
            self.assertTrue(res["accepted"], res)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


# --------------------------------------------------------------------------- #
# quiet hours
# --------------------------------------------------------------------------- #

class TestQuietHours(unittest.TestCase):
    def test_quiet_window_boundaries(self):
        self.assertTrue(T.in_quiet_hours(pt_ts(22, 0), 22, 7))
        self.assertTrue(T.in_quiet_hours(pt_ts(23, 30), 22, 7))
        self.assertTrue(T.in_quiet_hours(pt_ts(6, 59), 22, 7))
        self.assertFalse(T.in_quiet_hours(pt_ts(7, 0), 22, 7))
        self.assertFalse(T.in_quiet_hours(pt_ts(21, 59), 22, 7))

    def test_changes_held_in_quiet_then_one_wake_after(self):
        clock = Clock(pt_ts(23, 0))
        layer = T.WakeTriage(clock=clock, coalesce_seconds=30)
        res = layer.submit({"kind": "job_state", "key": "W-1", "from": "running", "to": "done"},
                           now=clock.now)
        self.assertTrue(res["accepted"])
        self.assertFalse(res["wake_due"])
        self.assertEqual(res["reason"], "quiet_hours_held")
        clock.now = pt_ts(23, 40)
        layer.submit({"kind": "milestone", "key": "W-2", "progress": "5/10"}, now=clock.now)
        self.assertIsNone(layer.poll(pt_ts(23, 50)))
        self.assertIsNone(layer.poll(pt_ts(6, 59, day=26)))
        self.assertEqual(layer.stats["wakes"], 0)
        payload = layer.poll(pt_ts(7, 0, day=26))
        self.assertIsNotNone(payload)
        self.assertEqual(payload["reason"], "after_quiet_hours")
        self.assertTrue(payload["deferred_quiet"])
        self.assertEqual(payload["count"], 2)
        self.assertTrue(payload["coalesced"])
        self.assertEqual(layer.stats["wakes"], 1)
        self.assertEqual(layer.stats["quiet_held"], 2)

    def test_urgent_during_quiet_default_override(self):
        clock = Clock(pt_ts(23, 15))
        layer = T.WakeTriage(clock=clock)
        res = layer.submit({"kind": "failure", "key": "W-3", "detail": "W-3 failed"}, now=clock.now)
        self.assertTrue(res["wake_due"])
        payload = layer.poll(clock.now)
        self.assertIsNotNone(payload)
        self.assertEqual(payload["reason"], "urgent_quiet_override")

    def test_urgent_during_quiet_can_be_disabled(self):
        clock = Clock(pt_ts(23, 15))
        layer = T.WakeTriage(clock=clock, quiet_allow_urgent=False)
        res = layer.submit({"kind": "failure", "key": "W-3", "detail": "W-3 failed"}, now=clock.now)
        self.assertFalse(res["wake_due"])
        self.assertIsNone(layer.poll(clock.advance(600)))
        payload = layer.poll(pt_ts(7, 1, day=26))
        self.assertIsNotNone(payload)
        self.assertEqual(payload["reason"], "after_quiet_hours")
        self.assertEqual(payload["count"], 1)

    def test_urgent_inside_quiet_buffer_flushes_held_events_too(self):
        clock = Clock(pt_ts(23, 0))
        layer = T.WakeTriage(clock=clock, coalesce_seconds=60)
        layer.submit({"kind": "job_state", "key": "W-1", "from": "queued", "to": "running"}, now=clock.now)
        self.assertIsNone(layer.poll(clock.advance(5)))
        layer.submit({"kind": "device_offline", "key": "nuc2"}, now=clock.now)
        payload = layer.poll(clock.now)
        self.assertEqual(payload["count"], 2)
        self.assertEqual(payload["reason"], "urgent_quiet_override")


# --------------------------------------------------------------------------- #
# state persistence
# --------------------------------------------------------------------------- #

class TestStatePersistence(unittest.TestCase):
    @NEEDS_GATE
    def test_buffer_and_dedupe_survive_restart(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            state = tmp / "triage-state.json"
            clock = Clock(pt_ts(14))
            a = T.WakeTriage(clock=clock, state_path=str(state), coalesce_seconds=60)
            a.submit({"kind": "job_state", "key": "W-1", "from": "running", "to": "done"}, now=clock.now)
            self.assertEqual(a.pending(), 1)
            self.assertTrue(state.exists())
            b = T.WakeTriage(clock=clock, state_path=str(state), coalesce_seconds=60)
            self.assertEqual(b.pending(), 1)
            self.assertEqual(b.buffer_since, clock.now)
            payload = b.poll(clock.advance(61))
            self.assertIsNotNone(payload)
            self.assertEqual(payload["count"], 1)
            # dedupe memory survives another restart
            c = T.WakeTriage(clock=clock, state_path=str(state), coalesce_seconds=60)
            res = c.submit({"kind": "job_state", "key": "W-1", "from": "running", "to": "done"},
                           now=clock.advance(60))
            self.assertEqual(res["reason"], "dedupe_24h")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_corrupt_state_file_is_ignored(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            state = tmp / "triage-state.json"
            state.write_text("{not json", encoding="utf-8")
            layer = T.WakeTriage(state_path=str(state))
            self.assertEqual(layer.pending(), 0)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


# --------------------------------------------------------------------------- #
# change-line adapter
# --------------------------------------------------------------------------- #

class TestEventsFromChanges(unittest.TestCase):
    def test_engine_change_lines(self):
        now = pt_ts(14)
        cases = [
            ("devices.devices.nuc2: on -> off", True, "failure"),
            ("cron.items: ok -> failed", True, "failure"),
            ("devices.devices.nuc2: off -> on", False, "trivia"),
            ("router_freshness.heartbeat_at: a -> b", False, "trivia"),
            ("fleet_refresh.sha256: " + "a" * 8 + " -> " + "b" * 8, False, "trivia"),
            ("job_board.bytes: 50 -> 51", False, "trivia"),
            ("router.queued: 0 -> 3", False, "trivia"),
            ("to.sha256: aaa -> bbb", False, "trivia"),
            ("prs.items: [\"#1d\"] -> [\"#1d\", \"#2\"]", True, "transition"),
            ("manager_results: [] -> [{\"title\": \"W-5 done\"}]", True, "transition"),
            ("latest_results: [j1] -> [j1, j2]", True, "transition"),
            ("job_board.flags: [] -> [\"blocked\"]", True, "failure"),
            ("job_board.flags: [] -> [\"overdue\"]", True, "deadline"),
            ("limits.claude.text: used 20% -> used 4%", True, "deadline"),
            ("limits.claude.text: used 20% -> used 18%", False, "trivia"),
            ("wake_note", True, "note"),
            ("nudge:handoff:h-1.json", True, "message"),
            ("quiet_exemption:finished_report", True, "result"),
            ("quiet_exemption:due_item", True, "deadline"),
            ("quiet_exemption:broken", True, "failure"),
            ("something.mystery: 1 -> 2", False, "trivia"),
            ("job: open -> merged at: 12:00", True, "transition"),
            ("job.snow: 1 -> 2", False, "trivia"),
        ]
        for line, meaningful, category in cases:
            evs = T.events_from_changes([line], now=now)
            self.assertEqual(len(evs), 1, line)
            cls = T.classify(evs[0], now=now)
            self.assertEqual(cls["meaningful"], meaningful, (line, cls))
            self.assertEqual(cls["category"], category, (line, cls))


# --------------------------------------------------------------------------- #
# engine wrapper end to end (real WakeEngine, wake_engine.py untouched)
# --------------------------------------------------------------------------- #

class TestEngineWrapper(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_trivia_noise_silent_through_engine(self):
        env = EngineEnv(self.tmp, pt_ts(14))
        env.engine.prime(env.clock.now)
        self.assertEqual(env.sink.calls, [])
        for i in range(12):
            env.snap["fetched_at"] = 100 + i
            env.snap["router_freshness"] = {"heartbeat_at": f"t{i}"}
            env.snap["router"] = {"queued": i % 3, "waiting_long": 0, "router_running": True}
            env.snap["fleet_refresh"] = {"updated": f"u{i}", "lines": 5, "sha256": f"{i:064d}"}
            env.snap["job_board"] = {"bytes": 50 + i, "rows": 3, "sha256": "b" * 64, "flags": []}
            res = env.engine.poll(env.clock.advance(300))
            self.assertEqual(env.sink.calls, [], (i, res))
            self.assertTrue(res is None or res.get("fired") is False, (i, res))
        self.assertEqual(env.layer.stats["wakes"], 0)
        self.assertGreater(env.layer.stats["trivia"], 0)

    def test_real_failure_wakes_once_hidden(self):
        env = EngineEnv(self.tmp, pt_ts(14))
        env.engine.prime(env.clock.now)
        env.snap["devices"]["devices"]["nuc2"] = "off"
        res = env.engine.poll(env.clock.advance(300))
        self.assertTrue(res["fired"], res)
        self.assertEqual(len(env.sink.calls), 1)
        prompt, meta = env.sink.calls[0]
        self.assertTrue(meta["hidden"])
        self.assertEqual(meta["hidden"], True)
        self.assertTrue(any("devices.devices.nuc2" in c for c in meta["changes"]), meta["changes"])
        self.assertEqual(res["triage"]["count"], 1)

    def test_two_changes_coalesce_into_one_wake(self):
        env = EngineEnv(self.tmp, pt_ts(14), coalesce_seconds=90)
        env.engine.prime(env.clock.now)
        # two non-urgent changes in the same tick: a PR state change plus a new result
        env.snap["prs"]["items"] = ["#1d", "#2"]
        env.snap["latest_results"] = [{"job": "j1", "verdict": "PASS"}, {"job": "j2", "verdict": "PASS"}]
        res = env.engine.poll(env.clock.advance(300))
        self.assertFalse(res["fired"], res)
        self.assertEqual(res["suppressed"], "buffered")
        self.assertEqual(env.sink.calls, [])
        self.assertEqual(env.layer.pending(), 2)
        # a nudge inside the coalesce window merges into the same wake
        env.engine.nudge("handoff:h-2.json", "new handoff")
        res = env.engine.poll(env.clock.advance(20))
        self.assertTrue(res is None or not res["fired"], res)
        self.assertEqual(env.sink.calls, [])
        self.assertEqual(env.layer.pending(), 3)
        # window elapses: one wake carries all three changes
        res = env.engine.poll(env.clock.advance(70))
        self.assertTrue(res["fired"], res)
        self.assertEqual(len(env.sink.calls), 1)
        meta = env.sink.calls[0][1]
        self.assertTrue(meta["hidden"])
        self.assertEqual(res["triage"]["count"], 3)
        self.assertTrue(res["triage"]["coalesced"])
        self.assertEqual(len(meta["changes"]), 3)

    def test_quiet_hours_hold_then_one_wake_at_seven(self):
        env = EngineEnv(self.tmp, pt_ts(21, 0))
        env.engine.prime(env.clock.now)
        self.assertEqual(env.sink.calls, [])
        # 23:00 PT: PR change during quiet hours
        env.snap["prs"]["items"] = ["#1d", "#2"]
        res = env.engine.poll(pt_ts(23, 0))
        self.assertFalse(res["fired"], res)
        self.assertEqual(res["suppressed"], "quiet_hours")
        self.assertEqual(env.layer.pending(), 1)
        # 23:30 PT: second held change
        env.snap["latest_results"] = [{"job": "j1", "verdict": "PASS"}, {"job": "j2", "verdict": "PASS"}]
        res = env.engine.poll(pt_ts(23, 30))
        self.assertFalse(res["fired"], res)
        self.assertEqual(env.layer.pending(), 2)
        # 06:50 PT: still quiet, still nothing delivered
        env.engine.poll(pt_ts(6, 50, day=26))
        self.assertEqual(env.sink.calls, [])
        # 07:01 PT: one coalesced wake for both held changes
        res = env.engine.poll(pt_ts(7, 1, day=26))
        self.assertTrue(res["fired"], res)
        self.assertEqual(len(env.sink.calls), 1)
        self.assertEqual(res["triage"]["count"], 2)
        self.assertEqual(res["triage"]["reason"], "after_quiet_hours")
        self.assertTrue(res["triage"]["coalesced"])

    def test_quiet_hours_urgent_failure_wakes(self):
        env = EngineEnv(self.tmp, pt_ts(21, 0))
        env.engine.prime(env.clock.now)
        env.snap["devices"]["devices"]["nuc3"] = "off"
        res = env.engine.poll(pt_ts(23, 15))
        self.assertTrue(res["fired"], res)
        self.assertEqual(len(env.sink.calls), 1)
        self.assertEqual(res["triage"]["reason"], "urgent_quiet_override")

    def test_quiet_hours_urgent_off_holds_failure(self):
        env = EngineEnv(self.tmp, pt_ts(21, 0), quiet_allow_urgent=False)
        env.engine.prime(env.clock.now)
        env.snap["devices"]["devices"]["nuc3"] = "off"
        res = env.engine.poll(pt_ts(23, 15))
        self.assertFalse(res["fired"], res)
        self.assertEqual(env.sink.calls, [])
        res = env.engine.poll(pt_ts(7, 1, day=26))
        self.assertTrue(res["fired"], res)
        self.assertEqual(len(env.sink.calls), 1)

    @NEEDS_GATE
    def test_dedupe_24h_through_engine(self):
        env = EngineEnv(self.tmp, pt_ts(14, day=25), coalesce_seconds=30)
        env.engine.prime(env.clock.now)
        env.snap["devices"]["devices"]["nuc2"] = "off"
        res = env.engine.poll(pt_ts(14, 5, day=25))
        self.assertTrue(res["fired"], res)
        self.assertEqual(len(env.sink.calls), 1)
        # device recovers (trivia), then fails again 10 minutes later
        env.snap["devices"]["devices"]["nuc2"] = "on"
        env.engine.poll(pt_ts(14, 10, day=25))
        env.snap["devices"]["devices"]["nuc2"] = "off"
        res = env.engine.poll(pt_ts(14, 15, day=25))
        self.assertFalse(res["fired"], res)
        self.assertEqual(res["suppressed"], "dedupe_24h")
        self.assertEqual(len(env.sink.calls), 1)
        # next day past 24h: device recovers, then fails again -> accepted and wakes
        env.snap["devices"]["devices"]["nuc2"] = "on"
        env.engine.poll(pt_ts(14, 6, day=26))
        env.snap["devices"]["devices"]["nuc2"] = "off"
        res = env.engine.poll(pt_ts(14, 11, day=26))
        self.assertTrue(res["fired"], res)
        self.assertEqual(len(env.sink.calls), 2)

    def test_nudge_respects_quiet_hours(self):
        env = EngineEnv(self.tmp, pt_ts(23, 0))
        env.engine.prime(env.clock.now)
        env.engine.nudge("handoff:h-9.json", "new handoff")
        res = env.engine.poll(env.clock.advance(4))
        self.assertFalse(res["fired"], res)
        self.assertEqual(env.sink.calls, [])
        res = env.engine.poll(pt_ts(7, 1, day=26))
        self.assertTrue(res["fired"], res)
        self.assertEqual(len(env.sink.calls), 1)

    def test_quiet_exemption_still_wakes(self):
        env = EngineEnv(self.tmp, pt_ts(20, 0), coalesce_seconds=30)
        env.engine.prime(env.clock.now)
        # make the note carry a due-today open todo so quiet hours have an exemption
        res_load = WN.load_note(str(env.note_path),
                                now=datetime(2026, 12, 25, 20, 0, tzinfo=PACIFIC), tz=PACIFIC)
        note = res_load.note
        note.todos[0].due = "2026-12-25"
        saved = WN.save_note(str(env.note_path), note,
                             now=datetime(2026, 12, 25, 20, 0, tzinfo=PACIFIC), tz=PACIFIC)
        self.assertTrue(saved.ok, saved.reason)
        env.engine.last_note_hash = env.engine.notes.note_hash(env.engine.notes.read(env.clock.now)[0])
        env.snap["prs"]["items"] = ["#1d", "#2"]
        res = env.engine.poll(pt_ts(23, 0))
        self.assertTrue(res["fired"], res)
        self.assertEqual(len(env.sink.calls), 1)
        changes = env.sink.calls[0][1]["changes"]
        self.assertTrue(any("quiet_exemption:due_item" in c for c in changes), changes)

    def test_layer_state_file_lives_next_to_engine_state(self):
        env = EngineEnv(self.tmp, pt_ts(14), coalesce_seconds=30)
        env.engine.prime(env.clock.now)
        triage_state = self.tmp / "wake-triage-state.json"
        env.snap["prs"]["items"] = ["#1d", "#2"]
        env.engine.poll(env.clock.advance(300))
        self.assertEqual(env.layer.pending(), 1)
        self.assertTrue(triage_state.exists())
        # a fresh wrapper on the same engine state path loads the buffered event
        env2 = EngineEnv(self.tmp, pt_ts(14, 5), coalesce_seconds=30)
        self.assertEqual(env2.engine.triage.pending(), 1)
        payload = env2.engine.triage.poll(pt_ts(14, 6, 30))
        self.assertIsNotNone(payload)
        self.assertEqual(payload["count"], 1)

    def test_wrapper_leaves_other_engine_instances_alone(self):
        env = EngineEnv(self.tmp, pt_ts(14))
        env.engine.prime(env.clock.now)
        other = E.WakeEngine(env.sink, cfg={"interval_seconds": 300}, clock=env.clock)
        self.assertFalse(hasattr(other, "triage"))
        env.snap["devices"]["devices"]["nuc2"] = "off"
        res = env.engine.poll(env.clock.advance(300))
        self.assertTrue(res["fired"], res)


if __name__ == "__main__":
    unittest.main(verbosity=2)