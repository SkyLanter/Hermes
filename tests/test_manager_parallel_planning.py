#!/usr/bin/env python3
"""Tests for faster manager planning: trimmed prompt + bounded parallel planning.

Run: PYTHONPATH=tests/stubs python -m unittest tests.test_manager_parallel_planning -v
"""
import json, os, shutil, subprocess, sys, tempfile, time, unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
ORCH_DIR = ROOT / "orchestrator"
STUBS = Path(__file__).resolve().parent / "stubs"
for p in (str(ORCH_DIR), str(STUBS)):
    if p not in sys.path:
        sys.path.insert(0, p)

import orchestrator  # noqa: E402
import inbox_tick  # noqa: E402

HERE = Path(__file__).resolve().parent
FAKE = HERE / "fake_manager.py"

# The pre-change manager prompt (current main before this PR, 5679 chars) and its recent-work limits (20 x 160).
BASE_PROMPT_LEN = 5679
BASE_RECENT_PLANS, BASE_RECENT_GOAL = 20, 160


def noop(_msg):
    pass


class Base(unittest.TestCase):
    def setUp(self):
        self.roots = []

    def tearDown(self):
        for r in self.roots:
            shutil.rmtree(r, ignore_errors=True)

    def make_root(self, n_handoffs=0, prefix="W-20261226-150000"):
        base = tempfile.mkdtemp(prefix="planner-test-", dir=os.environ.get("TMPDIR") or None)
        root = Path(base)
        for sub in ("orchestrator/inbox", "orchestrator/processed", "orchestrator/plans",
                    "test-queue", "test-results"):
            (root / sub).mkdir(parents=True, exist_ok=True)
        self.roots.append(root)
        for i in range(n_handoffs):
            self.write_handoff(root, f"{prefix}-{i+1}", f"job number {i+1}")
        return root

    def write_handoff(self, root, wid, goal, fname=None, **extra):
        d = root / "orchestrator" / "inbox"
        ins = {"schema": "hermes-work-instruction/1", "id": wid, "from": "test", "to": "orchestrator",
               "created": "2026-12-26T15:00:00", "fingerprint": "fp-" + wid, "idem_key": "",
               "goal": goal}
        ins.update(extra)
        tmp = d / ((fname or wid) + ".json.tmp")
        tmp.write_text(json.dumps(ins), encoding="utf-8")
        os.replace(tmp, d / ((fname or wid) + ".json"))

    def manager_cmd(self, root, delay=0.0, fail_substr=""):
        calls = root / "calls.tsv"
        cmd = [sys.executable, str(FAKE), "--calls", str(calls), "--delay", str(delay),
               "--prompt", "{prompt_file}"]
        if fail_substr:
            cmd += ["--fail-substr", fail_substr]
        return cmd, calls

    def plan_rows(self, root):
        out = {}
        for p in sorted((root / "orchestrator" / "plans").glob("*.json")):
            d = json.loads(p.read_text(encoding="utf-8"))
            d.pop("decided_at", None)
            out[p.name] = d
        return out

    def call_lines(self, calls):
        return calls.read_text(encoding="utf-8").splitlines() if calls.exists() else []

    def peak_concurrency(self, calls):
        events = []
        for line in self.call_lines(calls):
            parts = line.split("\t")
            if parts[0] == "START":
                events.append((float(parts[2]), 1))
            elif parts[0] == "END":
                events.append((float(parts[2]), -1))
        peak = cur = 0
        for _t, d in sorted(events, key=lambda x: (x[0], x[1])):
            cur += d
            peak = max(peak, cur)
        return peak


class PromptChecks(Base):
    def test_prompt_template_at_least_25_percent_smaller(self):
        new_len = len(orchestrator.PROMPT)
        cut = 1 - new_len / BASE_PROMPT_LEN
        print(f"\nPROMPT_TEMPLATE_CHARS base={BASE_PROMPT_LEN} new={new_len} cut={cut*100:.1f}%")
        self.assertGreaterEqual(cut, 0.25, f"template only cut {cut*100:.1f}%")
        for needle in ("{max}", "{kinds}", "already_done", "NEVER pin", "NUC 1, Scar, or Acer",
                       "Verdict: FAIL: wrong worker", "host-agnostic",
                       "Ready pieces start as soon as THEIR inputs exist",
                       "no two pieces write or edit the same file",
                       "SWARM SPLIT", "INDEPENDENT CHECK PIECE", "FILE OWNERSHIP", "non-overlapping",
                       "1-based positions in this list", "only pieces in an earlier phase"):
            self.assertIn(needle, orchestrator.PROMPT, f"prompt rule missing: {needle}")

    def test_full_prompt_at_least_35_percent_smaller(self):
        root = self.make_root()
        od = root / "orchestrator"
        # Same realistic recent-work data under old limits vs new limits.
        for i in range(20):
            (od / "plans" / f"W-old-{i:02d}.json").write_text(json.dumps(
                {"work_id": f"W-old-{i:02d}", "state": "done", "goal": "g" * 160}), encoding="utf-8")
        ins = {"schema": "hermes-work-instruction/1", "id": "W-new-1", "from": "test",
               "to": "orchestrator", "created": "2026-12-26T15:00:00", "fingerprint": "fp",
               "idem_key": "", "goal": "build the thing", "context": "c", "boss_words": "go",
               "done_means": "proof", "priority": "normal", "label": "job", "report_to_main": False}
        old_recent = "\n".join(f"- W-old-{i:02d} [done] {'g'*160}" for i in range(BASE_RECENT_PLANS))
        old_instruction = json.dumps(ins, indent=1)
        new_instruction = json.dumps(ins, separators=(",", ":"))
        new_full = orchestrator.PROMPT.format(max=orchestrator.MAX_SUBAGENTS, kinds=", ".join(orchestrator.KINDS),
                                             instruction=new_instruction, recent=orchestrator.recent_work(root),
                                             error="")
        # Old formatted size = base template (5679) + indented instruction + old recent (20 x 160)
        # + the same fixed labels in the new formatted prompt.
        fixed = len(new_full) - len(orchestrator.PROMPT) - len(new_instruction) - len(orchestrator.recent_work(root))
        old_full_len = BASE_PROMPT_LEN + len(old_instruction) + len(old_recent) + fixed
        cut = 1 - len(new_full) / old_full_len
        print(f"\nFULL_PROMPT_CHARS base={old_full_len} new={len(new_full)} cut={cut*100:.1f}%")
        self.assertGreaterEqual(cut, 0.35, f"full prompt only cut {cut*100:.1f}%")
        self.assertEqual(len(orchestrator.recent_work(root).splitlines()), 10)

    def test_validate_and_placement_guards_kept(self):
        good = {"already_done": False, "reason": "r", "subagents": [
            {"piece": "do it", "done_means": "proof", "kind": "coding", "phase": 1}]}
        orchestrator.validate(good)
        pinned = json.loads(json.dumps(good))
        pinned["subagents"][0]["piece"] = "Run this on NUC 2 only"
        with self.assertRaises(Exception):
            orchestrator.validate(pinned)
        soul = json.loads(json.dumps(good))
        soul["subagents"][0]["piece"] = "Edit SOUL.md to add the new rule"
        with self.assertRaises(Exception):
            orchestrator.validate(soul)
        badkind = json.loads(json.dumps(good))
        badkind["subagents"][0]["kind"] = "nonsense"
        self.assertEqual(orchestrator.validate(badkind)["subagents"][0]["kind"], "coding")  # base fallback kept


class ParallelPlanning(Base):
    def test_parallel_output_identical_to_sequential(self):
        cmd_builder = lambda r: self.manager_cmd(r, delay=0.05)
        root_a = self.make_root(4, "W-same")
        root_b = self.make_root(4, "W-same")
        cmd_a, calls_a = cmd_builder(root_a)
        cmd_b, calls_b = cmd_builder(root_b)
        orchestrator.process_inbox(root_a, cmd_a, 30, noop, plan_concurrency=1)
        orchestrator.process_inbox(root_b, cmd_b, 30, noop, plan_concurrency=4)
        self.assertEqual(self.plan_rows(root_a), self.plan_rows(root_b))
        self.assertEqual(sorted(p.name for p in (root_a / "orchestrator" / "processed").glob("*")),
                         sorted(p.name for p in (root_b / "orchestrator" / "processed").glob("*")))
        self.assertEqual(len(self.plan_rows(root_b)), 4)
        self.assertEqual(len(self.call_lines(calls_b)), 8)  # 4 START + 4 END
        # parallel calls use their own prompt file; the shared single prompt file is not used,
        # and each per-item prompt file is cleaned up after its call
        self.assertFalse((root_b / "orchestrator" / "manager-prompt.txt").exists())
        left = list((root_b / "orchestrator" / "prompts").glob("*.txt")) if (root_b / "orchestrator" / "prompts").exists() else []
        self.assertEqual(left, [], "per-item prompt files must be cleaned up after planning")

    def test_parallel_is_faster_than_sequential(self):
        root_s = self.make_root(4, "W-s")
        root_p = self.make_root(4, "W-p")
        cmd_s, _ = self.manager_cmd(root_s, delay=2.0)
        cmd_p, _ = self.manager_cmd(root_p, delay=2.0)
        t0 = time.monotonic()
        orchestrator.process_inbox(root_s, cmd_s, 60, noop, plan_concurrency=1)
        seq = time.monotonic() - t0
        t0 = time.monotonic()
        orchestrator.process_inbox(root_p, cmd_p, 60, noop, plan_concurrency=4)
        par = time.monotonic() - t0
        print(f"\nPARALLEL_4_JOB_2S seq={seq:.3f} par={par:.3f} speedup={seq/par:.2f}x")
        self.assertEqual(len(self.plan_rows(root_s)), 4)
        self.assertEqual(len(self.plan_rows(root_p)), 4)
        self.assertGreaterEqual(seq / par, 1.5, f"speedup only {seq/par:.2f}x")

    def test_bounded_concurrency(self):
        root = self.make_root(6, "W-b")
        cmd, calls = self.manager_cmd(root, delay=0.8)
        orchestrator.process_inbox(root, cmd, 60, noop, plan_concurrency=2)
        self.assertEqual(len(self.plan_rows(root)), 6)
        self.assertLessEqual(self.peak_concurrency(calls), 2, "concurrency limit exceeded")
        self.assertEqual(self.peak_concurrency(calls), 2, "expected two calls to overlap")

    def test_duplicate_handoff_gets_owner_retry_mark_so_inbox_not_actionable(self):
        root = self.make_root(0)
        (root / "ALLOW-PROACTIVE").write_text("1", encoding="utf-8")
        self.write_handoff(root, "W-dup", "dup job", fname="a-first")
        self.write_handoff(root, "W-dup", "dup job", fname="b-second")
        inbox = root / "orchestrator" / "inbox"
        (inbox / "a-first.json.retry").write_text(json.dumps({"next_at": time.time() + 600, "tries": 1}),
                                                  encoding="utf-8")
        cmd, calls = self.manager_cmd(root, delay=0.01)
        orchestrator.process_inbox(root, cmd, 30, noop, plan_concurrency=1)
        self.assertEqual(len(self.plan_rows(root)), 0, "owner is waiting on its retry mark")
        self.assertFalse(calls.exists(), "no manager call while the owner waits")
        self.assertTrue((inbox / "b-second.json.retry").exists(),
                        "the duplicate carries the owner's retry mark")
        due, _ = inbox_tick.actionable_state(root / "orchestrator")
        self.assertFalse(due, "a waiting duplicate must not make the inbox look actionable on every poll")

    def test_duplicate_work_id_planned_once(self):
        root = self.make_root(0)
        self.write_handoff(root, "W-dup", "duplicate job", fname="a-first")
        self.write_handoff(root, "W-dup", "duplicate job", fname="b-second")
        cmd, calls = self.manager_cmd(root, delay=0.05)
        orchestrator.process_inbox(root, cmd, 30, noop, plan_concurrency=4)
        starts = [l for l in self.call_lines(calls) if l.startswith("START")]
        self.assertEqual(len(starts), 1, "duplicate work id must be planned exactly once")
        self.assertEqual(len(self.plan_rows(root)), 1)
        self.assertEqual(len(list((root / "orchestrator" / "processed").glob("*.json"))), 2)

    def test_skipped_duplicate_id_keeps_its_plan_and_event_line(self):
        """A handoff skipped as a duplicate work id is not silently lost: the id keeps its plan
        and event line, and the skipped file lands in processed/."""
        root = self.make_root(0)
        self.write_handoff(root, "W-dup", "duplicate job", fname="a-first")
        self.write_handoff(root, "W-dup", "duplicate job", fname="b-second")
        cmd, calls = self.manager_cmd(root, delay=0.02)
        orchestrator.process_inbox(root, cmd, 30, noop, plan_concurrency=4)
        self.assertEqual(len([l for l in self.call_lines(calls) if l.startswith("START")]), 1,
                         "same work id must be planned exactly once")
        self.assertTrue((root / "orchestrator" / "plans" / "W-dup.json").exists(),
                        "the skipped duplicate id still has its plan")
        events_path = root / "orchestrator" / "events.jsonl"
        events = [json.loads(l) for l in events_path.read_text(encoding="utf-8").splitlines() if l.strip()]
        self.assertTrue(any(e.get("work_id") == "W-dup" for e in events),
                        "the skipped duplicate id still has an event line")
        self.assertTrue((root / "orchestrator" / "processed" / "a-first.json").exists())
        self.assertTrue((root / "orchestrator" / "processed" / "b-second.json").exists(),
                        "the skipped duplicate handoff is recorded in processed/, not dropped")

    def test_per_item_failure_matches_sequential_output(self):
        root_s = self.make_root(3, "W-f")
        root_p = self.make_root(3, "W-f")
        for r in (root_s, root_p):
            # make the same job fail in both roots
            for f in (r / "orchestrator" / "inbox").glob("W-f-2.json"):
                ins = json.loads(f.read_text(encoding="utf-8"))
                ins["goal"] = "BAD job"
                f.write_text(json.dumps(ins), encoding="utf-8")
        cmd_s, _ = self.manager_cmd(root_s, delay=0.05, fail_substr="BAD")
        cmd_p, _ = self.manager_cmd(root_p, delay=0.05, fail_substr="BAD")
        orchestrator.process_inbox(root_s, cmd_s, 30, noop, plan_concurrency=1)
        orchestrator.process_inbox(root_p, cmd_p, 30, noop, plan_concurrency=4)
        self.assertEqual(self.plan_rows(root_s), self.plan_rows(root_p))
        self.assertTrue((root_p / "orchestrator" / "processed" / "W-f-2.json.failed").exists())
        self.assertEqual(len(self.plan_rows(root_p)), 3)
        bad = self.plan_rows(root_p)["W-f-2.json"]
        self.assertEqual(bad["state"], "blocked")
        self.assertEqual(bad["count"], 0)

    def test_parallel_item_failures_spend_one_manager_round(self):
        root = self.make_root(2, "W-pf")
        for i, f in enumerate(sorted((root / "orchestrator" / "inbox").glob("W-pf-*.json")), 1):
            ins = json.loads(f.read_text(encoding="utf-8"))
            ins["goal"] = f"BAD job {i}"  # distinct goals so both are real jobs, not duplicates
            f.write_text(json.dumps(ins), encoding="utf-8")
        cmd, calls = self.manager_cmd(root, delay=0.05, fail_substr="BAD")
        orchestrator.process_inbox(root, cmd, 30, noop, plan_concurrency=4)
        self.assertEqual(len(self.plan_rows(root)), 2)
        starts = [l for l in self.call_lines(calls) if l.startswith("START")]
        self.assertEqual(len(starts), 2 * orchestrator.MANAGER_TRIES,
                         "pool item failures must not retry a second manager round")

    def test_parallel_workers_share_one_recent_work_snapshot(self):
        root = self.make_root(0)
        self.write_handoff(root, "W-par-1", "goal one")
        self.write_handoff(root, "W-par-2", "goal two")
        calls = root / "calls.tsv"
        cmd = self._script_manager(root, calls, slow_goal="nomatch", slow_delay=0.4, fast_delay=0.4)
        orchestrator.process_inbox(root, cmd, 30, noop, plan_concurrency=4)
        starts = [l.split("\t") for l in self.call_lines(calls) if l.startswith("START")]
        self.assertEqual(len(starts), 2)
        self.assertEqual([int(x[-1].split("=")[1]) for x in starts], [0, 0],
                         "parallel workers read recent_work before any in-batch plan is saved")

    def test_pool_setup_failure_falls_back_to_sequential(self):
        root = self.make_root(3, "W-fl")
        cmd, calls = self.manager_cmd(root, delay=0.05)
        with mock.patch("concurrent.futures.ThreadPoolExecutor", side_effect=RuntimeError("no pool")):
            orchestrator.process_inbox(root, cmd, 30, noop, plan_concurrency=4)
        self.assertEqual(len(self.plan_rows(root)), 3)
        self.assertGreaterEqual(self.peak_concurrency(calls), 1)
        self.assertTrue((root / "orchestrator" / "manager-prompt.txt").exists())

    def test_atomic_claim_still_blocks_parallel_planning(self):
        root = self.make_root(1, "W-c")
        f = root / "orchestrator" / "inbox" / "W-c-1.json"
        claim = orchestrator.claim_inbox_file(f)
        self.assertIsNotNone(claim)
        cmd, calls = self.manager_cmd(root, delay=0.01)
        orchestrator.process_inbox(root, cmd, 30, noop, plan_concurrency=4)
        self.assertEqual(len(self.plan_rows(root)), 0)
        self.assertFalse(calls.exists())
        old = time.time() - orchestrator.CLAIM_STALE_S - 60
        os.utime(claim, (old, old))
        orchestrator.process_inbox(root, cmd, 30, noop, plan_concurrency=4)
        self.assertEqual(len(self.plan_rows(root)), 1)

    def _script_manager(self, root, calls, slow_goal="SLOW", slow_delay=1.5, fast_delay=0.05):
        """Per-goal delay manager that also records how many plans existed when each call started."""
        script = root / "script_manager.py"
        script.write_text(
            "import json, os, sys, time\n"
            "calls, plans, prompt = sys.argv[1], sys.argv[2], sys.argv[3]\n"
            "text = open(prompt, encoding='utf-8').read()\n"
            "ins = json.loads(text.split('INSTRUCTION:\\n', 1)[1].split('\\n\\nOPEN AND RECENT WORK:', 1)[0])\n"
            "goal, wid = str(ins.get('goal') or ''), str(ins.get('id') or '')\n"
            "n = len([f for f in os.listdir(plans) if f.endswith('.json')])\n"
            "slow = %r in goal\n"
            "with open(calls, 'a', encoding='utf-8') as fh:\n"
            "    fh.write('START\\t%%s\\t%%s\\tplans=%%d\\n' %% (wid, time.time(), n))\n"
            "time.sleep(%r if slow else %r)\n"
            "with open(calls, 'a', encoding='utf-8') as fh:\n"
            "    fh.write('END\\t%%s\\t%%s\\n' %% (wid, time.time()))\n"
            "print(json.dumps({'already_done': False, 'reason': 'script atomic plan', 'atomic': True, 'subagents': [\n"
            "    {'piece': 'do: ' + goal, 'done_means': 'proof', 'kind': 'coding', 'phase': 1, 'owns': ['work.md']},\n"
            "    {'piece': 'check the work', 'done_means': 'Verdict line', 'kind': 'review', 'phase': 2, 'needs': [1], 'check': True, 'owns': ['qa/check/']}]}))\n"
            % (slow_goal, slow_delay, fast_delay), encoding="utf-8")
        return [sys.executable, str(script), str(calls), str(root / "orchestrator" / "plans"), "{prompt_file}"]

    def test_sequential_saves_each_plan_before_next_manager_call(self):
        root = self.make_root(3, "W-seq")
        calls = root / "calls.tsv"
        cmd = self._script_manager(root, calls)
        orchestrator.process_inbox(root, cmd, 30, noop, plan_concurrency=1)
        starts = [l.split("\t") for l in self.call_lines(calls) if l.startswith("START")]
        self.assertEqual(len(starts), 3)
        self.assertEqual([int(x[-1].split("=")[1]) for x in starts], [0, 1, 2],
                         "with concurrency 1 every plan is saved before the next manager call (recent_work sees it)")

    def test_parallel_saves_fast_plan_while_slow_job_still_planning(self):
        root = self.make_root(0)
        self.write_handoff(root, "W-slow-1", "SLOW job")
        self.write_handoff(root, "W-fast-2", "fast job")
        calls = root / "calls.tsv"
        cmd = self._script_manager(root, calls)
        planned = []
        orchestrator.process_inbox(root, cmd, 30, noop, on_plan=lambda: planned.append(time.time()),
                                   plan_concurrency=4)
        ends = {l.split("\t")[1]: float(l.split("\t")[2]) for l in self.call_lines(calls) if l.startswith("END")}
        self.assertEqual(len(planned), 2)
        self.assertLess(planned[0], ends["W-slow-1"],
                        "the fast plan is saved and dispatched while the slow manager call is still running")
        self.assertGreater(ends["W-slow-1"] - ends["W-fast-2"], 0.5,
                           "the slow call really finished later; order of plans is completion order")

    def test_replace_failure_after_save_never_replans_and_keeps_other_items(self):
        root = self.make_root(4, "W-rep")
        cmd, calls = self.manager_cmd(root, delay=0.05)
        target = root / "orchestrator" / "inbox" / "W-rep-2.json"
        real = os.replace
        state = {"failed": 0}

        def flaky(src, dst):
            if str(src).replace("\\", "/").endswith("inbox/W-rep-2.json") and state["failed"] < 2:
                state["failed"] += 1
                raise PermissionError("locked by antivirus")
            return real(src, dst)

        with mock.patch("os.replace", flaky):
            orchestrator.process_inbox(root, cmd, 30, noop, plan_concurrency=4)
        starts = [l for l in self.call_lines(calls) if l.startswith("START")]
        self.assertEqual(len(starts), 4, "one manager round only: a failed move never re-plans")
        self.assertEqual(len(self.plan_rows(root)), 4)
        self.assertEqual(self.plan_rows(root)["W-rep-2.json"]["state"], "running",
                         "the saved plan is untouched")
        self.assertTrue(target.exists(), "the handoff stays in the inbox for the next tick to move")
        self.assertFalse(list((root / "orchestrator" / "inbox").glob("*.failed")))
        self.assertEqual(list((root / "orchestrator" / "inbox").glob("*.retry")), [])
        # next tick: the plan exists, so the file is only moved and the manager is not called again.
        # The move fails a second time: the tick must survive and the handoff stays for the tick after.
        with mock.patch("os.replace", flaky):
            orchestrator.process_inbox(root, cmd, 30, noop, plan_concurrency=4)
        self.assertEqual(len([l for l in self.call_lines(calls) if l.startswith("START")]), 4)
        self.assertTrue(target.exists(), "a second failed move must not crash or re-plan")
        with mock.patch("os.replace", flaky):
            orchestrator.process_inbox(root, cmd, 30, noop, plan_concurrency=4)
        self.assertEqual(len([l for l in self.call_lines(calls) if l.startswith("START")]), 4)
        self.assertFalse(target.exists(), "the third tick moves the leftover handoff")

    def test_replace_failure_in_fallback_path_keeps_saved_plan(self):
        root = self.make_root(3, "W-fb")
        cmd, calls = self.manager_cmd(root, delay=0.02)
        real = os.replace
        state = {"n": 0}

        def flaky(src, dst):
            if str(dst).replace("\\", "/").endswith("processed/W-fb-1.json") and state["n"] == 0:
                state["n"] += 1
                raise PermissionError("locked")
            return real(src, dst)

        with mock.patch("concurrent.futures.ThreadPoolExecutor", side_effect=RuntimeError("no pool")), \
                mock.patch("os.replace", flaky):
            orchestrator.process_inbox(root, cmd, 30, noop, plan_concurrency=4)
        self.assertEqual(len(self.plan_rows(root)), 3)
        self.assertEqual(self.plan_rows(root)["W-fb-1.json"]["state"], "running")
        starts = [l for l in self.call_lines(calls) if l.startswith("START")]
        self.assertEqual(len(starts), 3, "one manager call per job even when the move fails")
        self.assertFalse(list((root / "orchestrator" / "inbox").glob("*.failed")))

    def test_parallel_prompts_share_one_recent_work_snapshot_with_more_jobs_than_workers(self):
        root = self.make_root(0)
        wids = [f"W-sh-{i}" for i in range(4)]
        for wid in wids:
            self.write_handoff(root, wid, "snapshot job " + wid)
        calls = root / "calls.tsv"
        script = root / "recent_manager.py"
        script.write_text(
            "import json, os, sys, time\n"
            "calls, prompt = sys.argv[1], sys.argv[2]\n"
            "text = open(prompt, encoding='utf-8').read()\n"
            "recent = text.split('OPEN AND RECENT WORK:\\n', 1)[1].strip()\n"
            "ins = json.loads(text.split('INSTRUCTION:\\n', 1)[1].split('\\n\\nOPEN AND RECENT WORK:', 1)[0])\n"
            "wid = ins['id']\n"
            "time.sleep(0.1 if wid.endswith('0') else 0.3)\n"
            "with open(calls, 'a', encoding='utf-8') as fh:\n"
            "    fh.write(json.dumps({'wid': wid, 'recent': recent}) + '\\n')\n"
            "print(json.dumps({'already_done': False, 'reason': 'snap atomic plan', 'atomic': True, 'subagents': [\n"
            "    {'piece': 'p', 'done_means': 'd', 'kind': 'coding', 'phase': 1, 'owns': ['work.md']},\n"
            "    {'piece': 'check p', 'done_means': 'Verdict line', 'kind': 'review', 'phase': 2, 'needs': [1], 'check': True, 'owns': ['qa/check/']}]}))\n", encoding="utf-8")
        cmd = [sys.executable, str(script), str(calls), "{prompt_file}"]
        orchestrator.process_inbox(root, cmd, 30, noop, plan_concurrency=2)
        rows = [json.loads(l) for l in self.call_lines(calls)]
        self.assertEqual(len(rows), 4)
        self.assertEqual(len({r["recent"] for r in rows}), 1,
                         "all parallel workers share one recent_work snapshot")
        self.assertNotIn("W-sh-", rows[0]["recent"],
                         "the snapshot is taken before any in-batch plan is saved")

    def test_cli_end_to_end_plans_two_jobs(self):
        root = self.make_root(2, "W-cli")
        cmd, calls = self.manager_cmd(root, delay=0.05)
        env = dict(os.environ, PYTHONPATH=str(STUBS))
        r = subprocess.run([sys.executable, str(ORCH_DIR / "orchestrator.py"), "--root", str(root),
                            "--manager-cmd", json.dumps(cmd), "--manager-timeout", "30",
                            "--plan-concurrency", "2"],
                           capture_output=True, timeout=90, env=env, stdin=subprocess.DEVNULL)
        self.assertEqual(r.returncode, 0, r.stderr.decode("utf-8", "replace")[-400:])
        self.assertEqual(len(self.plan_rows(root)), 2)
        self.assertEqual(len(list((root / "test-queue").glob("*.md"))), 2)  # phase-1 work brief per job


    def test_same_goal_different_ids_in_one_batch_both_planned(self):
        # Dedup is by work id only: two work ids with identical goal text are two real jobs.
        root = self.make_root(0)
        self.write_handoff(root, "W-goal-1", "same goal text")
        self.write_handoff(root, "W-goal-2", "same goal text")
        cmd, calls = self.manager_cmd(root, delay=0.02)
        orchestrator.process_inbox(root, cmd, 30, noop, plan_concurrency=4)
        starts = [l for l in self.call_lines(calls) if l.startswith("START")]
        self.assertEqual(len(starts), 2, "each work id gets its own manager call")
        self.assertEqual(len(self.plan_rows(root)), 2, "both same-goal work ids get a plan")
        self.assertIn("W-goal-1.json", self.plan_rows(root))
        self.assertIn("W-goal-2.json", self.plan_rows(root))
        self.assertFalse((root / "orchestrator" / "inbox" / "W-goal-1.json").exists())
        self.assertFalse((root / "orchestrator" / "inbox" / "W-goal-2.json").exists())

    def test_same_goal_different_context_produces_two_plans(self):
        # Same goal text, different context (different projects): both must be planned.
        root = self.make_root(0)
        self.write_handoff(root, "W-ctx-1", "fix the failing tests", context="project alpha",
                           done_means="suite green in alpha", boss_words="fix alpha")
        self.write_handoff(root, "W-ctx-2", "fix the failing tests", context="project beta",
                           done_means="suite green in beta", boss_words="fix beta")
        cmd, calls = self.manager_cmd(root, delay=0.02)
        orchestrator.process_inbox(root, cmd, 30, noop, plan_concurrency=4)
        starts = [l for l in self.call_lines(calls) if l.startswith("START")]
        self.assertEqual(len(starts), 2, "same goal with different context must call the manager twice")
        plans = self.plan_rows(root)
        self.assertEqual(len(plans), 2, "same goal with different context must produce two plans")
        self.assertIn("W-ctx-1.json", plans)
        self.assertIn("W-ctx-2.json", plans)
        self.assertEqual(len(list((root / "orchestrator" / "processed").glob("*.json"))), 2)

    def test_same_fingerprint_different_work_ids_both_planned(self):
        # A shared fingerprint must not merge two different work ids either.
        root = self.make_root(0)
        self.write_handoff(root, "W-fp-1", "goal one", fingerprint="shared-fp")
        self.write_handoff(root, "W-fp-2", "goal two", fingerprint="shared-fp")
        cmd, calls = self.manager_cmd(root, delay=0.02)
        orchestrator.process_inbox(root, cmd, 30, noop, plan_concurrency=4)
        starts = [l for l in self.call_lines(calls) if l.startswith("START")]
        self.assertEqual(len(starts), 2, "shared fingerprint must not dedup distinct work ids")
        self.assertEqual(len(self.plan_rows(root)), 2)

    def test_failed_plan_save_is_bounded_and_never_reasks_manager(self):
        root = self.make_root(1, "W-sv")
        cmd, calls = self.manager_cmd(root, delay=0.02)
        real = orchestrator.save_plan
        state = {"n": 0}

        def flaky_save(r, plan):
            if state["n"] == 0:
                state["n"] += 1
                raise OSError("disk full")
            return real(r, plan)

        with mock.patch.object(orchestrator, "save_plan", flaky_save):
            orchestrator.process_inbox(root, cmd, 30, noop, plan_concurrency=4)
            self.assertEqual(len([l for l in self.call_lines(calls) if l.startswith("START")]), 1,
                             "a failed save must not call the manager again in the same tick")
            orchestrator.process_inbox(root, cmd, 30, noop, plan_concurrency=4)
        self.assertEqual(len([l for l in self.call_lines(calls) if l.startswith("START")]), 1,
                         "after a failed save the handoff is bounded (blocked), not re-planned")
        self.assertTrue((root / "orchestrator" / "processed" / "W-sv-1.json.failed").exists(),
                        "a non-proactive save failure escalates to a blocked plan and .failed")
        self.assertEqual(self.plan_rows(root)["W-sv-1.json"]["state"], "blocked")


if __name__ == "__main__":
    unittest.main()
