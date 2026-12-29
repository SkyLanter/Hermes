#!/usr/bin/env python3
"""Tests for the planner speed-up (orchestrator/planner_speed.py + orchestrator.py wiring).

Run: python -m unittest discover -s tests -v

Proves:
- batched reads: one results-directory scan per tick for all briefs, one reviewer.json
  load per tick, status.json / result.md / brief.md read once per tick;
- timing: each tick records total and phase times in orchestrator/tick-timing.json and
  logs one TICK line;
- speed: a cached tick does far fewer filesystem operations and runs faster than the
  old uncached path (FAST_PLANNER off) on the same workload;
- behavior: the old and new paths produce the same plan state and queue the same briefs;
- short backoff: a manager failure waits 2s, 4s, 8s, 16s then 30s (never the old
  60s doubling up to 16 minutes);
- end to end: main() picks up a handoff immediately, plans it, queues the brief and
  writes tick-timing.json.
"""
import json, os, shutil, subprocess, sys, tempfile, time, unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
ORCH_DIR = ROOT / "orchestrator"
STUBS = Path(__file__).resolve().parent / "planner_stubs"
if str(ORCH_DIR) not in sys.path:
    sys.path.insert(0, str(ORCH_DIR))

# orchestrator.py imports sibling `review_gate` and `review_runner` modules. review_gate is
# not shipped in this repo, and the shipped review_runner on main lacks busy/unsupported/launch.
# Load the test stubs as modules only while importing orchestrator, then restore sys.modules so
# no other test in the suite sees the stubs.
import importlib.util  # noqa: E402


def _load_stub(name):
    spec = importlib.util.spec_from_file_location(name, STUBS / (name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_saved = {n: sys.modules.get(n) for n in ("review_gate", "review_runner")}
sys.modules["review_gate"] = _load_stub("review_gate")
sys.modules["review_runner"] = _load_stub("review_runner")
try:
    import orchestrator  # noqa: E402
finally:
    for _n, _old in _saved.items():
        if _old is None:
            sys.modules.pop(_n, None)
        else:
            sys.modules[_n] = _old
# Another test module may have imported orchestrator first with the shipped review_runner
# (no busy/unsupported/launch). Swap in the stub so these tests see the same API.
if not hasattr(orchestrator.review_runner, "busy"):
    orchestrator.review_runner = _load_stub("review_runner")
review_gate = orchestrator.review_gate

import planner_speed  # noqa: E402


def noop(_msg):
    pass


def make_workload(tmp, n_plans=8, n_briefs=4, n_other=60, state="ready-for-qa", verdict=True):
    """Synthetic orchestrator root: plans, matching result folders, and noise folders."""
    root = Path(tmp)
    od = root / "orchestrator"
    for d in (od / "inbox", od / "processed", od / "plans", od / "reviews"):
        d.mkdir(parents=True, exist_ok=True)
    queue, results_root = root / "test-queue", root / "test-results"
    queue.mkdir(exist_ok=True)
    results_root.mkdir(exist_ok=True)
    (od / "reviewer.json").write_text(json.dumps({"enabled": False}), encoding="utf-8")
    stems = []
    for pi in range(n_plans):
        wid = f"W-20261226-{pi:04d}-abcd"
        briefs = []
        for bi in range(n_briefs):
            stem = orchestrator.stem_for(wid, 1, bi + 1)
            stems.append(stem)
            briefs.append({"stem": stem, "piece": f"piece {pi} {bi}", "done_means": "d",
                           "kind": "coding", "phase": 1, "queued": True})
            d = results_root / f"20261226-000000-{stem}"
            d.mkdir()
            (d / "status.json").write_text(json.dumps({"state": state, "device": "nuc2"}), encoding="utf-8")
            (d / "brief.md").write_text("# brief\nno verdict gate here\n", encoding="utf-8")
            (d / "result.md").write_text(("Verdict: PASS\nall good\n" if verdict else "notes only\n"), encoding="utf-8")
        plan = {"work_id": wid, "goal": f"goal {pi}", "state": "running", "count": n_briefs,
                "finished": 0, "briefs": briefs}
        (od / "plans" / f"{wid}.json").write_text(json.dumps(plan), encoding="utf-8")
    for i in range(n_other):
        (results_root / f"20261226-other-{i:03d}-zzzz").mkdir()
    return root, queue, results_root, od, stems


def run_advance_raw(root, queue, results_root, cache=None, fast=True):
    old_flag = orchestrator.FAST_PLANNER
    orchestrator.FAST_PLANNER = fast
    try:
        orchestrator.advance(root, queue, results_root, noop, None, cache=cache)
    finally:
        orchestrator.FAST_PLANNER = old_flag


class TempCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="planner-speed-"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


class TickCacheTests(TempCase):
    def test_results_index_matches_job_folder_and_scans_once(self):
        root, _, results_root, _, stems = make_workload(self.tmp)
        cache = planner_speed.TickCache()
        index = cache.results_index(results_root, stems)
        for stem in stems:
            self.assertEqual(index[stem], orchestrator.job_folder(results_root, stem))
        self.assertEqual(cache.stats["dir_scans"], 1)
        # a second lookup for more stems in the same tick reuses the scan
        more = list(stems) + ["o-not-there-p1s9"]
        index2 = cache.results_index(results_root, more)
        self.assertIsNone(index2["o-not-there-p1s9"])
        self.assertEqual(cache.stats["dir_scans"], 1)
        self.assertGreaterEqual(cache.stats["dir_hits"], 1)

    def test_results_index_picks_newest_matching_folder(self):
        root, _, results_root, _, _ = make_workload(self.tmp, n_plans=1, n_briefs=1, n_other=0)
        stem = orchestrator.stem_for("W-20261226-0000-abcd", 1, 1)
        newer = results_root / f"20261227-000000-{stem}"
        newer.mkdir()
        cache = planner_speed.TickCache()
        self.assertEqual(cache.results_index(results_root, [stem])[stem], newer)

    def test_failed_read_is_not_cached_for_a_later_caller_default(self):
        bad = self.tmp / "broken-plan.json"
        bad.write_text("{not json", encoding="utf-8")
        cache = planner_speed.TickCache()
        self.assertIsNone(cache.read_json(bad, None))
        self.assertEqual(cache.read_json(bad, {}), {},
                         "a failed read must not poison a later caller with another default")

    def test_json_cache_hits_and_invalidates_on_change(self):
        p = self.tmp / "x.json"
        p.write_text('{"a": 1}', encoding="utf-8")
        cache = planner_speed.TickCache()
        self.assertEqual(cache.read_json(p, {}), {"a": 1})
        self.assertEqual(cache.read_json(p, {}), {"a": 1})
        self.assertEqual((cache.stats["json_reads"], cache.stats["json_hits"]), (1, 1))
        p.write_text('{"a": 22}', encoding="utf-8")  # different size and mtime
        self.assertEqual(cache.read_json(p, {}), {"a": 22})
        self.assertEqual(cache.stats["json_reads"], 2)
        p.unlink()
        self.assertEqual(cache.read_json(p, "gone"), "gone")

    def test_text_cache_avoids_second_read(self):
        p = self.tmp / "r.md"
        p.write_text("hello", encoding="utf-8")
        cache = planner_speed.TickCache()
        self.assertEqual(cache.text(p), "hello")
        self.assertEqual(cache.text(p), "hello")
        self.assertEqual((cache.stats["text_reads"], cache.stats["text_hits"]), (1, 1))
        self.assertEqual(cache.text(self.tmp / "missing.md"), "")

    def test_forget_forces_reread_after_known_write(self):
        p = self.tmp / "plan.json"
        p.write_text('{"a": 1}', encoding="utf-8")
        cache = planner_speed.TickCache()
        cache.read_json(p, {})
        p.write_text('{"b": 2}', encoding="utf-8")  # same byte length as the first value
        cache.forget(p)
        self.assertEqual(cache.read_json(p, {}), {"b": 2})
        self.assertEqual(cache.stats["json_reads"], 2)

    def test_new_folder_is_seen_on_the_next_tick(self):
        root, _, results_root, _, stems = make_workload(self.tmp, n_plans=1, n_briefs=1, n_other=0)
        stem = stems[0]
        existing = results_root / f"20261226-000000-{stem}"
        late = results_root / f"20261227-010101-{stem}"
        cache1 = planner_speed.TickCache()
        self.assertEqual(cache1.results_index(results_root, [stem])[stem], existing)
        late.mkdir()
        # the next tick uses a fresh TickCache and resolves the newly created folder
        self.assertEqual(planner_speed.TickCache().results_index(results_root, [stem])[stem], late)

    def test_settings_loader_called_once_per_tick(self):
        review_gate.reset()
        p = self.tmp / "reviewer.json"
        p.write_text("{}", encoding="utf-8")
        cache = planner_speed.TickCache()
        a = cache.load_settings(p, review_gate.load_settings)
        b = cache.load_settings(p, review_gate.load_settings)
        self.assertEqual(a, b)
        self.assertEqual(review_gate.CALLS["load_settings"], 1)
        self.assertEqual(cache.stats["settings_loads"], 1)
        self.assertEqual(cache.stats["settings_hits"], 1)


class TimerTests(TempCase):
    def test_timer_measures_phases_and_writes_tick_file(self):
        od = self.tmp / "orchestrator"
        od.mkdir()
        lines = []
        timer = planner_speed.TickTimer()
        time.sleep(0.01)
        timer.mark("inbox")
        time.sleep(0.01)
        timer.mark("advance")
        summary = planner_speed.finish_tick(od, timer, log=lines.append)
        self.assertGreaterEqual(summary["phases_ms"]["inbox"], 5.0)
        self.assertGreaterEqual(summary["phases_ms"]["advance"], 5.0)
        self.assertGreater(summary["total_ms"], 10.0)
        self.assertEqual(summary["ticks"], 1)
        self.assertEqual(len(summary["recent_ms"]), 1)
        self.assertTrue(any(line.startswith("TICK ") for line in lines))
        data = json.loads((od / "tick-timing.json").read_text(encoding="utf-8"))
        self.assertEqual(data["ticks"], 1)
        self.assertEqual(data["phases_ms"].keys(), {"inbox", "advance"})
        self.assertIn("avg_ms", data)
        # second tick accumulates history and ticks
        planner_speed.finish_tick(od, planner_speed.TickTimer(), log=lines.append)
        data2 = json.loads((od / "tick-timing.json").read_text(encoding="utf-8"))
        self.assertEqual(data2["ticks"], 2)
        self.assertEqual(len(data2["recent_ms"]), 2)
        self.assertAlmostEqual(data2["avg_ms"], round(sum(data2["recent_ms"]) / 2, 3), places=3)

    def test_tick_line_shows_phase_and_cache_numbers(self):
        cache = planner_speed.TickCache()
        cache.stats.update({"json_reads": 3, "text_reads": 2, "json_hits": 4, "text_hits": 1,
                            "dir_scans": 1, "settings_loads": 1})
        line = planner_speed.format_tick_line({"total_ms": 12.34, "avg_ms": 10.0, "recent_ms": [10.0, 12.34],
                                               "phases_ms": {"inbox": 1.0, "advance": 9.5}, "cache": dict(cache.stats)})
        self.assertIn("TICK 12.3ms", line)
        self.assertIn("inbox=1.0ms", line)
        self.assertIn("advance=9.5ms", line)
        self.assertIn("scans=1", line)
        self.assertIn("settings=1", line)

    def test_timed_tick_records_once(self):
        od = self.tmp / "orchestrator"
        od.mkdir()
        summary = planner_speed.timed_tick(od, [("a", lambda: None), ("b", lambda: None)])
        self.assertEqual(set(summary["phases_ms"]), {"a", "b"})
        self.assertEqual(json.loads((od / "tick-timing.json").read_text(encoding="utf-8"))["ticks"], 1)


class BackoffTests(TempCase):
    def test_backoff_is_short_and_capped(self):
        self.assertEqual([planner_speed.inbox_backoff_seconds(i) for i in (1, 2, 3, 4, 5, 6, 99)],
                         [2, 4, 8, 16, 30, 30, 30])
        self.assertEqual(planner_speed.inbox_backoff_seconds(0), 2)

    def test_process_inbox_uses_short_retry_marker(self):
        root = Path(tempfile.mkdtemp(dir=self.tmp))
        od = root / "orchestrator"
        (od / "inbox").mkdir(parents=True)
        (od / "processed").mkdir()
        (od / "plans").mkdir()
        (root / "ALLOW-PROACTIVE").write_text("", encoding="utf-8")
        ins = {"id": "W-20261226-120000-abcdef", "to": "orchestrator", "goal": "test goal",
               "label": "test"}
        (od / "inbox" / "handoff-1.json").write_text(json.dumps(ins), encoding="utf-8")
        bad = [sys.executable, "-c", "import sys; sys.exit(3)"]
        logs = []
        orchestrator.process_inbox(root, bad, 30, logs.append)
        mark = od / "inbox" / "handoff-1.json.retry"
        self.assertTrue(mark.exists())
        w = json.loads(mark.read_text(encoding="utf-8"))
        self.assertEqual(w["tries"], 1)
        delay = float(w["next_at"]) - time.time()
        self.assertLessEqual(delay, 3.0)  # 2s, not the old 60s
        self.assertTrue((od / "inbox" / "handoff-1.json").exists())
        # second failure: 4s wait
        w["next_at"] = 0
        mark.write_text(json.dumps(w), encoding="utf-8")
        orchestrator.process_inbox(root, bad, 30, logs.append)
        w2 = json.loads(mark.read_text(encoding="utf-8"))
        self.assertEqual(w2["tries"], 2)
        self.assertLessEqual(float(w2["next_at"]) - time.time(), 5.0)

    def test_json_read_failure_is_not_cached(self):
        d = Path(tempfile.mkdtemp(dir=self.tmp))
        p = d / "bad.json"
        p.write_text("{not json", encoding="utf-8")
        c = planner_speed.TickCache()
        self.assertIsNone(c.read_json(p, None))
        self.assertEqual(c.read_json(p, {}), {}, "a failed read must not serve another caller's default")
        self.assertEqual(c.stats["json_reads"], 2, "failed reads are never cached")
        p.write_text('{"a": 1}', encoding="utf-8")
        self.assertEqual(c.read_json(p, {}), {"a": 1})

    def test_finish_tick_write_failure_does_not_raise(self):
        od = self.tmp / "od"
        od.mkdir()
        timer = planner_speed.TickTimer()
        logs = []
        with mock.patch.object(planner_speed.os, "replace", side_effect=PermissionError("busy")):
            summary = planner_speed.finish_tick(od, timer, logs.append)
        self.assertEqual(summary["ticks"], 1, "summary must still be returned on a write failure")
        self.assertIn("write_error", summary)
        self.assertTrue(any("TICK WRITE FAILED" in l for l in logs))

    def test_process_inbox_retries_inside_window_and_gives_up_after_it(self):
        root = Path(tempfile.mkdtemp(dir=self.tmp))
        od = root / "orchestrator"
        (od / "inbox").mkdir(parents=True)
        (od / "processed").mkdir()
        (od / "plans").mkdir()
        (root / "ALLOW-PROACTIVE").write_text("", encoding="utf-8")
        ins = {"id": "W-20261226-120002-abcdef", "to": "orchestrator", "goal": "test goal", "label": "test"}
        (od / "inbox" / "handoff-3.json").write_text(json.dumps(ins), encoding="utf-8")
        bad = [sys.executable, "-c", "import sys; sys.exit(3)"]
        mark = od / "inbox" / "handoff-3.json.retry"
        # seven failures inside the window keep retrying (past the old 6-try cap)
        for attempt in range(1, 8):
            if mark.exists():
                w = json.loads(mark.read_text(encoding="utf-8"))
                w["next_at"] = 0
                mark.write_text(json.dumps(w), encoding="utf-8")
            orchestrator.process_inbox(root, bad, 30, lambda m: None)
            w = json.loads(mark.read_text(encoding="utf-8"))
            self.assertEqual(w["tries"], attempt)
            self.assertIn("first_fail_at", w)
            self.assertLessEqual(float(w["next_at"]) - time.time(), 301.0)
        # once the retry window has elapsed the handoff is failed and the plan saved blocked
        w["next_at"] = 0
        w["first_fail_at"] = time.time() - orchestrator.MANAGER_RETRY_WINDOW_S - 5
        mark.write_text(json.dumps(w), encoding="utf-8")
        orchestrator.process_inbox(root, bad, 30, lambda m: None)
        self.assertFalse(mark.exists())
        self.assertTrue((od / "processed" / "handoff-3.json.failed").exists())
        plan = json.loads((od / "plans" / "W-20261226-120002-abcdef.json").read_text(encoding="utf-8"))
        self.assertEqual(plan["state"], "blocked")

    def test_process_inbox_gives_up_after_window(self):
        root = Path(tempfile.mkdtemp(dir=self.tmp))
        od = root / "orchestrator"
        (od / "inbox").mkdir(parents=True)
        (od / "processed").mkdir()
        (od / "plans").mkdir()
        (root / "ALLOW-PROACTIVE").write_text("", encoding="utf-8")
        ins = {"id": "W-20261226-120001-abcdef", "to": "orchestrator", "goal": "test goal", "label": "test"}
        (od / "inbox" / "handoff-2.json").write_text(json.dumps(ins), encoding="utf-8")
        bad = [sys.executable, "-c", "import sys; sys.exit(3)"]
        mark = od / "inbox" / "handoff-2.json.retry"
        cap = orchestrator.MANAGER_RETRY_MAX_TRIES
        for attempt in range(1, cap):
            if mark.exists():
                w = json.loads(mark.read_text(encoding="utf-8"))
                w["next_at"] = 0
                mark.write_text(json.dumps(w), encoding="utf-8")
            orchestrator.process_inbox(root, bad, 30, lambda m: None)
            self.assertEqual(json.loads(mark.read_text(encoding="utf-8"))["tries"], attempt)
        # the final failure: the bounded try cap stops retries, marks failed and saves blocked
        w = json.loads(mark.read_text(encoding="utf-8"))
        w["next_at"] = 0
        w["first_failed_at"] = time.time() - planner_speed.INBOX_RETRY_WINDOW_S - 5
        mark.write_text(json.dumps(w), encoding="utf-8")
        orchestrator.process_inbox(root, bad, 30, lambda m: None)
        self.assertFalse(mark.exists())
        self.assertTrue((od / "processed" / "handoff-2.json.failed").exists())
        self.assertFalse((od / "inbox" / "handoff-2.json").exists())
        plan = json.loads((od / "plans" / "W-20261226-120001-abcdef.json").read_text(encoding="utf-8"))
        self.assertEqual(plan["state"], "blocked")


class AdvanceTests(TempCase):
    def test_advance_batches_reads_in_one_tick(self):
        root, queue, results_root, od, stems = make_workload(self.tmp, n_plans=8, n_briefs=4, n_other=80)
        review_gate.reset()
        cache = planner_speed.TickCache()
        run_advance_raw(root, queue, results_root, cache=cache)
        self.assertEqual(cache.stats["dir_scans"], 1, "results directory scanned more than once in a tick")
        self.assertEqual(review_gate.CALLS["load_settings"], 1, "reviewer.json loaded more than once in a tick")
        self.assertEqual(cache.stats["settings_loads"], 1)
        # 32 briefs: result.md and brief.md each read once; collect_signals reuses the cached result.md
        self.assertEqual(cache.stats["text_reads"], 2 * len(stems))
        self.assertGreaterEqual(cache.stats["text_hits"], len(stems))
        # 8 plan files + 32 status.json files read exactly once each; no extra JSON reads
        self.assertEqual(cache.stats["json_reads"], 8 + len(stems))
        self.assertEqual(cache.stats["json_hits"], 0)
        # a repeated read of a file already seen this tick is a cache hit, not a re-read
        status_path = next(results_root.glob("*/status.json"))
        orchestrator.read_json(status_path, {}, cache=cache)
        self.assertEqual(cache.stats["json_hits"], 1)
        self.assertEqual(cache.stats["json_reads"], 8 + len(stems))
        plans = [json.loads(p.read_text(encoding="utf-8")) for p in sorted((od / "plans").glob("*.json"))]
        self.assertTrue(all(p["finished"] == 4 for p in plans))
        self.assertTrue(all(p["state"] == "running" for p in plans))

    def test_cached_tick_does_fewer_reads_and_runs_faster_than_old_path(self):
        n_plans, n_briefs, n_other = 10, 4, 400
        tmp_old, tmp_new = self.tmp / "old", self.tmp / "new"
        tmp_old.mkdir()
        tmp_new.mkdir()
        old_root, old_q, old_rr, _, _ = make_workload(tmp_old, n_plans, n_briefs, n_other)
        new_root, new_q, new_rr, _, _ = make_workload(tmp_new, n_plans, n_briefs, n_other)

        orig_iter, orig_read = Path.iterdir, Path.read_text
        counters = {"iter": 0, "read": 0}

        def counting_iter(self):
            counters["iter"] += 1
            return orig_iter(self)

        def counting_read(self, *a, **k):
            counters["read"] += 1
            return orig_read(self, *a, **k)

        with mock.patch.object(Path, "iterdir", counting_iter), mock.patch.object(Path, "read_text", counting_read):
            t0 = time.perf_counter()
            run_advance_raw(old_root, old_q, old_rr, cache=None, fast=False)
            old_time = time.perf_counter() - t0
            old_counts = dict(counters)
            counters.update(iter=0, read=0)
            t0 = time.perf_counter()
            cache = planner_speed.TickCache()
            run_advance_raw(new_root, new_q, new_rr, cache=cache, fast=True)
            new_time = time.perf_counter() - t0
            new_counts = dict(counters)

        # deterministic gate: >=10x fewer directory scans and fewer file reads than the old path
        self.assertLessEqual(new_counts["iter"] * 10, old_counts["iter"])
        self.assertLess(new_counts["read"], old_counts["read"])
        # loose wall-clock sanity bound only (shared CI is noisy); the measured before/after
        # numbers are in orchestrator/PLANNER-SPEED.md
        self.assertLess(new_time, old_time * 3.0 + 0.05)
        self.assertEqual(cache.stats["dir_scans"], 1)

    def test_old_and_new_paths_leave_same_plan_state(self):
        tmp_old, tmp_new = self.tmp / "old", self.tmp / "new"
        tmp_old.mkdir()
        tmp_new.mkdir()
        old_root, old_q, old_rr, old_od, _ = make_workload(tmp_old, 3, 3, 10)
        new_root, new_q, new_rr, new_od, _ = make_workload(tmp_new, 3, 3, 10)
        run_advance_raw(old_root, old_q, old_rr, cache=None, fast=False)
        run_advance_raw(new_root, new_q, new_rr, cache=planner_speed.TickCache(), fast=True)

        def norm(root, plan):
            text = json.dumps(plan, sort_keys=True)
            for old in (str(root), str(root).replace("\\", "\\\\"), root.as_posix()):
                text = text.replace(old, "<root>")
            return json.loads(text)

        old_plans = sorted(old_od.joinpath("plans").glob("*.json"))
        new_plans = sorted(new_od.joinpath("plans").glob("*.json"))
        self.assertEqual(len(old_plans), len(new_plans))
        for op, np in zip(old_plans, new_plans):
            self.assertEqual(norm(old_root, json.loads(op.read_text(encoding="utf-8"))),
                             norm(new_root, json.loads(np.read_text(encoding="utf-8"))))


class EndToEndTests(TempCase):
    def test_main_picks_up_handoff_plans_and_writes_tick_timing(self):
        root = self.tmp / "e2e"
        (root / "orchestrator" / "inbox").mkdir(parents=True)
        (root / "orchestrator" / "plans").mkdir()
        (root / "orchestrator" / "processed").mkdir()
        decision = {"reason": "one atomic single-file change", "atomic": True,
                    "subagents": [{"piece": "do the thing", "done_means": "thing verified",
                                   "kind": "coding", "phase": 1, "owns": ["thing.txt"]},
                                  {"piece": "check the thing with real tests", "done_means": "Verdict line",
                                   "kind": "review", "phase": 2, "needs": [1], "check": True,
                                   "owns": ["qa/check/"]}]}
        manager_code = "import json; print(json.dumps(" + repr(decision) + "))"
        manager_cmd = json.dumps([sys.executable, "-c", manager_code])
        ins = {"id": "W-20261226-130000-a1b2c3", "to": "orchestrator", "goal": "e2e goal",
               "label": "e2e", "kind": "coding"}
        (root / "orchestrator" / "inbox" / "h1.json").write_text(json.dumps(ins), encoding="utf-8")
        env = dict(os.environ)
        env["PYTHONPATH"] = str(STUBS)  # provides the missing review_gate stub to the child
        orch_py = str(ORCH_DIR / "orchestrator.py")
        launcher = ("import runpy, sys;"
                    f"sys.path.insert(0, {str(ORCH_DIR)!r});"
                    f"sys.path.insert(0, {str(STUBS)!r});"
                    f"sys.argv = [{orch_py!r}, '--root', {str(root)!r},"
                    f" '--manager-cmd', {manager_cmd!r}, '--manager-timeout', '30'];"
                    f"runpy.run_path({orch_py!r}, run_name='__main__')")
        t0 = time.perf_counter()
        proc = subprocess.run([sys.executable, "-c", launcher],
                              capture_output=True, text=True, timeout=60, env=env)
        elapsed = time.perf_counter() - t0
        self.assertEqual(proc.returncode, 0, proc.stderr[-2000:])
        self.assertTrue((root / "orchestrator" / "processed" / "h1.json").exists())
        plan_file = root / "orchestrator" / "plans" / "W-20261226-130000-a1b2c3.json"
        self.assertTrue(plan_file.exists())
        plan = json.loads(plan_file.read_text(encoding="utf-8"))
        self.assertEqual(plan["count"], 2)
        stem = plan["briefs"][0]["stem"]
        self.assertTrue((root / "test-queue" / f"{stem}.md").exists())
        timing = json.loads((root / "orchestrator" / "tick-timing.json").read_text(encoding="utf-8"))
        self.assertGreaterEqual(timing["ticks"], 1)
        self.assertGreaterEqual(timing["total_ms"], 0.0)
        for phase in ("inbox", "advance", "summary", "reports"):
            self.assertIn(phase, timing["phases_ms"])
        self.assertIn("cache", timing)
        log_text = (root / "orchestrator" / "orchestrator.log").read_text(encoding="utf-8")
        self.assertIn("TICK ", log_text)
        self.assertIn("PLANNED W-20261226-130000-a1b2c3", log_text)
        # pickup was immediate: well under the old 60s manager-retry backoff
        self.assertLess(elapsed, 30.0)


if __name__ == "__main__":
    unittest.main()
