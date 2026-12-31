"""Hyper tick wiring in the 2-minute wake engine: each tick checks open work, acts, no spam."""
import json
import os
import subprocess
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
           "jobs_md": str(d / "JOBS.md"), "fleet_md": str(d / "fleet.md"),
           "results_dir": str(d), "jobs_dir": str(d), "limits_claude": str(d / "c.md"),
           "limits_opencode": str(d / "o.md"), "collector_bin": "",
           "hyper_proactive": True, "hyper_handoff": True, "orchestrator_dir": str(d / "none")}
    cfg.update(extra)
    return cfg


OPEN_SNAP = {"devices": {"devices": {"nuc2": "60% RAM, 3 jobs", "nuc3": "down"}},
             "resultwatch": {"jobdir:W-20261227-000001-abcdef:state": "blocked"},
             "prs": {"items": []}, "router": {"queued": 0}}


def board_rows(path):
    return [ln for ln in Path(path).read_text(encoding="utf-8").splitlines()
            if ln.strip().startswith("|") and "idem " in ln]


class HyperTickTest(unittest.TestCase):
    def test_handoff_act_writes_valid_orchestrator_instruction(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            board = d / "JOBS.md"
            act = E.hyper_handoff_act({"inbox_dir": str(d / "inbox"), "jobs_md": str(board)})
            self.assertTrue(act("relaunch", "W-20261227-000001-abcdef"))
            files = list((d / "inbox").glob("*.json"))
            self.assertEqual(len(files), 1)
            ins = json.loads(files[0].read_text(encoding="utf-8"))
            self.assertEqual(ins["to"], "orchestrator")
            self.assertEqual(files[0].stem, "hyper-" + ins["id"])  # prefix keeps it out of the nudge source
            self.assertTrue(ins["id"].startswith("W-"))
            self.assertIn("W-20261227-000001-abcdef", ins["goal"])
            self.assertIn("relaunch", ins["goal"].lower())
            # real finish/verify bar and real boss words, never empty
            self.assertTrue(ins["done_means"].strip())
            self.assertIn("W-20261227-000001-abcdef", ins["done_means"])
            self.assertTrue(ins["boss_words"].strip())
            self.assertEqual(ins["idem_key"], "hyper-relaunch-W-20261227-000001-abcdef")
            # a job board row exists for the handoff
            rows = board_rows(board)
            self.assertEqual(len(rows), 1)
            self.assertIn(ins["id"], rows[0])
            self.assertIn(ins["idem_key"], rows[0])
            self.assertIn("W-20261227-000001-abcdef", rows[0])
            self.assertFalse(act("bogus", "x"))
            self.assertIsNone(E.hyper_handoff_act({}))

    def test_handoff_validates_instruction_schema_before_success(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            inbox = d / "inbox"
            inbox.mkdir()
            act = E.hyper_handoff_act({"inbox_dir": str(inbox)})
            # an incomplete old handoff for the same incident is never accepted as done
            old = {"schema": "hermes-work-instruction/1", "id": "W-19990101-000000-abcdef",
                   "from": "hermes-wake-hyper", "to": "orchestrator", "goal": "old goal",
                   "done_means": "", "boss_words": "", "fingerprint": __import__("hashlib").sha1(
                       b"fix:nuc3").hexdigest(), "idem_key": "hyper-fix-nuc3"}
            (inbox / "hyper-W-19990101-000000-abcdef.json").write_text(json.dumps(old), encoding="utf-8")
            self.assertTrue(act("fix", "nuc3"))
            good = [json.loads(p.read_text(encoding="utf-8")) for p in inbox.glob("hyper-*.json")]
            done = [x for x in good if x["idem_key"] == "hyper-fix-nuc3" and E.validate_work_instruction(x)]
            self.assertEqual(len(done), 1)
            self.assertTrue(done[0]["done_means"].strip())
            self.assertTrue(done[0]["boss_words"].strip())
            # the validator rejects every incomplete shape the orchestrator would reject or run blind
            base = {"schema": "hermes-work-instruction/1", "id": "W-1", "from": "hermes-wake-hyper",
                    "to": "orchestrator", "goal": "g", "done_means": "d", "boss_words": "b"}
            self.assertTrue(E.validate_work_instruction(base))
            for key in ("done_means", "boss_words", "goal"):
                self.assertFalse(E.validate_work_instruction(dict(base, **{key: ""})), key)
            self.assertFalse(E.validate_work_instruction(dict(base, schema="hermes-work-instruction/2")))
            self.assertFalse(E.validate_work_instruction(dict(base, to="someone")))
            self.assertFalse(E.validate_work_instruction(dict(base, id="bad id!")))
            self.assertFalse(E.validate_work_instruction(None))

    def test_handoff_dedupes_on_stable_key_not_timestamped_path(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            board = d / "JOBS.md"
            board.write_text("# JOBS\n\n" + E.BOARD_HEADER + "\n" + E.BOARD_SEP + "\n", encoding="utf-8")
            act = E.hyper_handoff_act({"inbox_dir": str(d / "inbox"), "jobs_md": str(board)})
            self.assertTrue(act("relaunch", "W-20261227-000001-abcdef"))
            files = list((d / "inbox").glob("hyper-*.json"))
            self.assertEqual(len(files), 1)
            first = json.loads(files[0].read_text(encoding="utf-8"))
            # Move the file to a name from another second: a path-based dedupe would now
            # write a second instruction for the same incident.
            moved = files[0].with_name("hyper-W-20200101-000000-deadbe.json")
            files[0].rename(moved)
            before = moved.read_text(encoding="utf-8")
            self.assertTrue(act("relaunch", "W-20261227-000001-abcdef"))
            files2 = list((d / "inbox").glob("hyper-*.json"))
            self.assertEqual(len(files2), 1)
            self.assertEqual(files2[0].read_text(encoding="utf-8"), before)
            self.assertEqual(len(board_rows(board)), 1)  # no duplicate board row either
            # a different incident still gets its own instruction
            self.assertTrue(act("fix", "nuc3"))
            self.assertEqual(len(list((d / "inbox").glob("hyper-*.json"))), 2)
            self.assertEqual(len(board_rows(board)), 2)
            self.assertEqual(first["fingerprint"],
                             json.loads(before)["fingerprint"])

    def test_handoff_dedupes_against_recent_processed_handoff(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            board = d / "JOBS.md"
            act = E.hyper_handoff_act({"inbox_dir": str(d / "inbox"), "jobs_md": str(board)})
            self.assertTrue(act("fix", "nuc3"))
            f = list((d / "inbox").glob("hyper-*.json"))[0]
            proc = d / "processed"
            proc.mkdir()
            shutil_move(f, proc / f.name)  # orchestrator finished it
            self.assertTrue(act("fix", "nuc3"))
            self.assertEqual(list((d / "inbox").glob("hyper-*.json")), [])
            self.assertEqual(len(list(proc.glob("hyper-*.json"))), 1)
            self.assertEqual(len(board_rows(board)), 1)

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
            self.assertEqual(len(sink.calls), 1)
            changes1 = json.dumps(out1["changes"])
            self.assertIn("handed relaunch to the orchestrator for W-20261227-000001-abcdef", changes1)
            self.assertIn("handed gateway fix to the orchestrator for nuc3", changes1)
            inbox = sorted((d / "inbox").glob("*.json"))
            self.assertEqual(len(inbox), 2)
            for p in inbox:
                ins = json.loads(p.read_text(encoding="utf-8"))
                self.assertTrue(ins["done_means"].strip())
                self.assertTrue(ins["boss_words"].strip())
                self.assertTrue(ins["idem_key"].startswith("hyper-"))
            ids = sorted(json.loads(p.read_text(encoding="utf-8"))["id"] for p in inbox)
            self.assertEqual(len(set(ids)), 2)
            self.assertEqual(len(board_rows(d / "JOBS.md")), 2)
            # tick 2, same open state: no new action, no new handoff, no hyper line
            now[0] += 120
            out2 = e.poll(now[0])
            self.assertFalse(any(str(c).startswith("Hyper:") for c in (out2.get("changes") or [])))
            self.assertFalse(any("handed " in str(c) for c in (out2.get("changes") or [])))
            self.assertTrue(all("job board" in str(c) for c in (out2.get("changes") or [])),
                            "tick 2 may only report the job board rows the handoff added")
            self.assertEqual(len(list((d / "inbox").glob("*.json"))), 2)
            self.assertEqual(len(board_rows(d / "JOBS.md")), 2)
            # exact call counts: tick 1 fired once, tick 2 once for the board rows, tick 3 silent
            self.assertEqual(len(sink.calls), 2)
            self.assertEqual(e.sink_calls, 2)
            now[0] += 120
            out3 = e.poll(now[0])
            self.assertFalse(out3["fired"])
            self.assertEqual(len(sink.calls), 2)
            self.assertEqual(e.sink_calls, 2)
            # restart: handled keys persist, so the same incident never re-acts or re-reports
            e2 = E.WakeEngine(Sink(), cfg=cfg, clock=lambda: now[0],
                              snapshot_provider=lambda c: json.loads(json.dumps(snap)),
                              state_path=str(d / "state" / "wake.json"))
            now[0] += 120
            hres = e2._hyper_tick(e2._ensure_fields(dict(snap)), None, now[0])
            self.assertFalse(hres and hres.get("report"))
            self.assertEqual(len(list((d / "inbox").glob("*.json"))), 2)

    def test_hyper_tick_surfaces_exceptions_and_persists_handled(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            state = d / "state" / "wake.json"
            class BrokenHyper:
                handled = {"gateway:nuc3"}
                def tick(self, snap, note, now=None):
                    raise OSError("inbox write failed")
            cfg = cfg_for(d)
            e = E.WakeEngine(Sink(), cfg=cfg, clock=lambda: 1000.0,
                             snapshot_provider=lambda c: json.loads(json.dumps(OPEN_SNAP)),
                             state_path=str(state))
            e.hyper = BrokenHyper()
            e.prime(1000.0)
            out = e.poll(1120.0)
            # the failure is surfaced in the wake changes, never swallowed as "nothing to do"
            blob = json.dumps(out)
            self.assertIn("Hyper tick error", blob)
            self.assertIn("inbox write failed", blob)
            self.assertIn("inbox write failed", e.hyper_error)
            self.assertTrue(e.hyper_errors)
            # and the handled set was persisted even though the tick raised
            saved = json.loads(state.read_text(encoding="utf-8"))
            self.assertIn("gateway:nuc3", saved["hyper_handled"])

    def test_hyper_tick_act_exception_surfaces_and_retries(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            state = d / "state" / "wake.json"
            calls = []
            failed = set()
            def act(kind, target):
                calls.append((kind, target))
                if (kind, target) == ("fix", "nuc3") and not failed:
                    failed.add("nuc3")
                    raise OSError("disk full writing inbox")
                return True
            cfg = cfg_for(d, hyper_act=act)
            e = E.WakeEngine(Sink(), cfg=cfg, clock=lambda: 1000.0,
                             snapshot_provider=lambda c: json.loads(json.dumps(OPEN_SNAP)),
                             state_path=str(state))
            snap = e._ensure_fields(dict(OPEN_SNAP))
            # tick 1: the fix act raises, the failure is recorded and shown on the wake
            res1 = e._hyper_tick(snap, None, 1000.0)
            self.assertIn("Hyper tick error", res1["report"])
            self.assertIn("OSError: disk full writing inbox", res1["report"])
            self.assertIn("disk full writing inbox", e.hyper_error)
            self.assertTrue(e.hyper_errors)
            self.assertNotIn("gateway:nuc3", e.hyper.handled)
            self.assertEqual(len(calls), 2)  # failed fix, then the relaunch still went through
            # the failed action stayed unhandled across the state save, so tick 2 retries it
            saved = json.loads(state.read_text(encoding="utf-8"))
            self.assertNotIn("gateway:nuc3", saved["hyper_handled"])
            res2 = e._hyper_tick(snap, None, 1120.0)
            self.assertEqual(len(calls), 3)
            self.assertIn("gateway:nuc3", e.hyper.handled)
            self.assertIn("Hyper:", res2["report"])
            self.assertNotIn("Hyper tick error", res2["report"])
            self.assertIn("gateway:nuc3", json.loads(state.read_text(encoding="utf-8"))["hyper_handled"])
            # a clean third tick does not repeat the handled action
            res3 = e._hyper_tick(snap, None, 1240.0)
            self.assertFalse(res3.get("report"))
            self.assertEqual(len(calls), 3)

    def test_real_handoff_write_error_surfaces_and_retries(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            inbox = d / "inbox"
            inbox.write_text("not a directory", encoding="utf-8")
            e = E.WakeEngine(Sink(), cfg=cfg_for(d), clock=lambda: 1000.0,
                             snapshot_provider=lambda c: json.loads(json.dumps(OPEN_SNAP)),
                             state_path=str(d / "state" / "wake.json"))
            snap = e._ensure_fields(dict(OPEN_SNAP))
            res1 = e._hyper_tick(snap, None, 1000.0)
            self.assertIn("Hyper tick error", res1["report"])
            self.assertIn("FileExistsError", res1["report"])
            self.assertFalse(any(k.startswith("gateway:") or k.startswith("job:") for k in e.hyper.handled))
            # fix the broken inbox path: the next tick retries the same handoff and succeeds
            inbox.unlink()
            inbox.mkdir()
            res2 = e._hyper_tick(snap, None, 1120.0)
            self.assertNotIn("Hyper tick error", res2["report"])
            files = list(inbox.glob("hyper-*.json"))
            self.assertEqual(len(files), 2)
            self.assertIn("gateway:nuc3", e.hyper.handled)
            self.assertEqual(len(board_rows(d / "JOBS.md")), 2)

    def test_hyper_tick_failed_action_not_reported_as_success(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            cfg = cfg_for(d, hyper_act=lambda kind, target: False)
            e = E.WakeEngine(Sink(), cfg=cfg, clock=lambda: 1000.0,
                             snapshot_provider=lambda c: json.loads(json.dumps(OPEN_SNAP)),
                             state_path=str(d / "state" / "wake.json"))
            res = e._hyper_tick(e._ensure_fields(dict(OPEN_SNAP)), None, 1000.0)
            self.assertIn("relaunch failed for W-20261227-000001-abcdef", res["report"])
            self.assertIn("fix failed for nuc3", res["report"])
            self.assertNotIn("handed ", res["report"])
            self.assertEqual(e.hyper.handled, set())

    def test_hyper_tick_persists_handled_even_when_tick_raises_or_returns_none(self):
        HP = E._load_hyper_module()
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            state = d / "state" / "wake.json"
            e = E.WakeEngine(Sink(), cfg=cfg_for(d), clock=lambda: 1000.0,
                             snapshot_provider=lambda c: json.loads(json.dumps(OPEN_SNAP)),
                             state_path=str(state))
            e.hyper = HP.HyperProactive(None)
            e.hyper.handled = {"gateway:nuc3"}
            def bad_tick(*a, **k):
                raise RuntimeError("tick blew up")
            e.hyper.tick = bad_tick
            res = e._hyper_tick(e._ensure_fields(dict(OPEN_SNAP)), None, 1000.0)
            self.assertIn("RuntimeError: tick blew up", res["error"])
            self.assertIn("Hyper tick error", res["report"])
            saved = json.loads(state.read_text(encoding="utf-8"))
            self.assertIn("gateway:nuc3", saved["hyper_handled"])
            # tick returning None (not a dict) still persists the handled set
            with tempfile.TemporaryDirectory() as td2:
                d2 = Path(td2)
                state2 = d2 / "state" / "wake.json"
                e2 = E.WakeEngine(Sink(), cfg=cfg_for(d2), clock=lambda: 1000.0,
                                  snapshot_provider=lambda c: dict(OPEN_SNAP),
                                  state_path=str(state2))
                e2.hyper = HP.HyperProactive(None)
                e2.hyper.handled = {"job:W-1"}
                e2.hyper.tick = lambda *a, **k: None
                self.assertIsNone(e2._hyper_tick(e2._ensure_fields(dict(OPEN_SNAP)), None, 1000.0))
                saved2 = json.loads(state2.read_text(encoding="utf-8"))
                self.assertIn("job:W-1", saved2["hyper_handled"])

    def test_hyper_handled_expires_and_caps(self):
        HP = E._load_hyper_module()
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            state = d / "state" / "wake.json"
            cfg = cfg_for(d, hyper_handled_ttl_seconds=3600, hyper_handled_max=2)
            e = E.WakeEngine(Sink(), cfg=cfg, clock=lambda: 10000.0,
                             snapshot_provider=lambda c: dict(OPEN_SNAP), state_path=str(state))
            e.hyper = HP.HyperProactive(None)
            # old key is past the TTL and must be forgotten; fresh keys survive, capped to 2 newest
            e.hyper.handled = {"old:1", "fresh:1", "fresh:2", "fresh:3"}
            e.hyper_handled = {"old:1": 10000.0 - 3601, "fresh:1": 9000.0, "fresh:2": 9900.0, "fresh:3": 9999.0}
            e._sync_hyper_handled(10000.0)
            self.assertEqual(set(e.hyper_handled.keys()), {"fresh:2", "fresh:3"})
            self.assertEqual(e.hyper.handled, {"fresh:2", "fresh:3"})
            saved = json.loads(state.read_text(encoding="utf-8"))
            self.assertEqual(saved["hyper_handled"], {"fresh:2": 9900.0, "fresh:3": 9999.0})
            # reload drops keys older than the TTL: wake.json stays bounded
            state.write_text(json.dumps({"hyper_handled": {"veryold:1": 1.0, "fresh:3": 9999.0}}), encoding="utf-8")
            e2 = E.WakeEngine(Sink(), cfg=cfg, clock=lambda: 10000.0,
                              snapshot_provider=lambda c: dict(OPEN_SNAP), state_path=str(state))
            self.assertEqual(set(e2.hyper_handled.keys()), {"fresh:3"})
            # legacy list form still loads
            state.write_text(json.dumps({"hyper_handled": ["a:1", "b:2"]}), encoding="utf-8")
            e3 = E.WakeEngine(Sink(), cfg=cfg, clock=lambda: 10000.0,
                              snapshot_provider=lambda c: dict(OPEN_SNAP), state_path=str(state))
            self.assertEqual(set(e3.hyper_handled.keys()), {"a:1", "b:2"})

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

    def test_prompt_hands_work_to_orchestrator_not_inline(self):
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
                         "handing it to the orchestrator", "No spam"):
                self.assertIn(word, prompt)
            # the old inline job-control instruction must be gone
            self.assertNotIn("ACT in this wake: relaunch", prompt)
            self.assertNotIn("dispatch the next item, or start the review", prompt)
            # Exactly two [SILENT] mentions, both from main's wording (never reply/end with it,
            # and reply exactly [SILENT] only when there is no Boss line).
            self.assertEqual(prompt.count("[SILENT]"), 2)
            self.assertIn("never stay silent", prompt)
            self.assertNotIn("do not reply [SILENT]", prompt)

    def test_interval_default_is_two_minutes(self):
        self.assertEqual(E.DEFAULTS["interval_seconds"], 120)

    def test_orchestrator_picks_up_and_removes_hyper_handoff(self):
        """Read-back proof: a hyper-* file written by the wake action is planned by the
        real orchestrator process_inbox, moved out of the inbox, and the plan keeps the
        done_means, boss_words and idem_key from the instruction."""
        ORCH = ROOT.parents[1] / "orchestrator"
        STUBS = ROOT.parents[1] / "tests" / "stubs"
        if str(ORCH) not in sys.path:
            sys.path.insert(0, str(ORCH))
        if "orchestrator" not in sys.modules:
            import importlib.util
            saved = {n: sys.modules.get(n) for n in ("review_gate", "review_runner")}
            try:
                for n in saved:
                    if saved[n] is None:  # use the test-only stubs when the real modules are absent
                        spec = importlib.util.spec_from_file_location(n, STUBS / (n + ".py"))
                        mod = importlib.util.module_from_spec(spec)
                        spec.loader.exec_module(mod)
                        sys.modules[n] = mod
                import orchestrator  # noqa: E402
            finally:
                for n, old in saved.items():
                    if old is None:
                        sys.modules.pop(n, None)
                    else:
                        sys.modules[n] = old
        import orchestrator  # noqa: E402
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for sub in ("orchestrator/inbox", "orchestrator/plans", "orchestrator/processed",
                        "test-queue", "test-results"):
                (root / sub).mkdir(parents=True, exist_ok=True)
            board = root / "JOBS.md"
            inbox = root / "orchestrator" / "inbox"
            act = E.hyper_handoff_act({"inbox_dir": str(inbox), "jobs_md": str(board)})
            self.assertTrue(act("relaunch", "W-20261227-000001-abcdef"))
            files = list(inbox.glob("hyper-*.json"))
            self.assertEqual(len(files), 1)
            ins = json.loads(files[0].read_text(encoding="utf-8"))
            counter = root / "manager-calls.txt"
            script = root / "fake_manager.py"
            script.write_text(
                "import json, sys\n"
                "open(sys.argv[1], 'a', encoding='utf-8').write('call\\n')\n"
                "print(json.dumps({'already_done': False, 'atomic': True, 'reason': 'fake plan', 'subagents': [\n"
                "    {'piece': 'do the thing', 'done_means': 'proof', 'kind': 'coding', 'phase': 1, 'owns': ['out/']},\n"
                "    {'piece': 'check it', 'done_means': 'proof', 'kind': 'review', 'phase': 2, 'needs': [1],\n"
                "     'check': True, 'owns': ['qa/check/']}]}))\n",
                encoding="utf-8")
            cmd = [sys.executable, str(script), str(counter)]
            orchestrator.process_inbox(root, cmd, 20, lambda m: None)
            # removed from the inbox and moved to processed
            self.assertEqual(list(inbox.glob("hyper-*.json")), [])
            done = root / "orchestrator" / "processed" / files[0].name
            self.assertTrue(done.exists(), "hyper handoff was not moved to processed")
            self.assertEqual(counter.read_text(encoding="utf-8").splitlines(), ["call"])
            plan_path = root / "orchestrator" / "plans" / (ins["id"] + ".json")
            self.assertTrue(plan_path.exists(), "orchestrator did not plan the hyper handoff")
            plan = json.loads(plan_path.read_text(encoding="utf-8"))
            self.assertEqual(plan["done_means"], ins["done_means"])
            self.assertEqual(plan["boss_words"], ins["boss_words"])
            self.assertEqual(plan["idem_key"], ins["idem_key"])
            self.assertTrue(plan["done_means"].strip())
            self.assertTrue(plan["boss_words"].strip())


def shutil_move(src, dst):
    os.replace(str(src), str(dst))


if __name__ == "__main__":
    unittest.main()
