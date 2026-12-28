#!/usr/bin/env python3
"""Focused unit + integration tests for dispatcher routing (W-20261227-074804-40c320).

What is proven against the real device-router/dispatcher.py (stubs only for SSH, push and RAM):
  * every fitting queued piece launches in ONE dispatcher pass across BOTH workers;
  * the 92% gate is enforced on the measured live RAM reading only (91.99 launches, 92.0 refuses),
    ignoring config gates/reserves and never using an estimate, a reserve or pending projection;
  * no avoid mark (attribute, brief header or legacy state) blocks or diverts routing;
  * failed launches retry automatically (bounded launch_retries) and still launch in the same pass
    when a retry succeeds; a piece whose push keeps failing stays queued on ONE worker only, never
    counts an attempt, and gets a launch_cooldown_s cooldown (worker push_cooldown + piece retry_after)
    so it is not pushed again (not even to the other worker) until that cooldown expires;
  * launch is idempotent per key: if a failed push actually reached the worker (brief already
    present), the retry treats it as success and never pushes a second copy, so a piece never runs
    twice;
  * an ordinary failed run is requeued automatically and relaunched as the next attempt.

Run from the repo root:
    python device-router/tests/test_dispatcher_one_pass_retry.py
Or against another copy:
    STAGED_DIR=<dir with device-router/dispatcher.py> python device-router/tests/test_dispatcher_one_pass_retry.py
Stdlib unittest only. Every filesystem root is a temp dir; no network, no SSH.
"""
import copy
import importlib.util
import inspect
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
CANDIDATES = [
    os.environ.get("STAGED_DIR", ""),
    str(HERE.parents[1]) if len(HERE.parents) > 1 else "",
]


def find_staged():
    for c in CANDIDATES:
        if c and (Path(c) / "device-router" / "dispatcher.py").exists():
            return Path(c)
    raise RuntimeError("dispatcher copy not found; checked: %r" % (CANDIDATES,))


STAGED = find_staged()


def load_mod(name, path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


disp = load_mod("staged_dispatcher_one_pass_retry", STAGED / "device-router" / "dispatcher.py")

REMOTE_WORKERS = {
    "nuc2": {"ssh": "nuc2", "ram_gate_pct": 92, "max_jobs": None},
    "nuc3": {"ssh": "nuc3", "ram_gate_pct": 92, "max_jobs": None},
}


def make_cfg(devices=None, **kw):
    c = copy.deepcopy(disp.DEFAULT_CFG)
    c["devices"] = copy.deepcopy(devices or REMOTE_WORKERS)
    names = list(c["devices"])
    c["primary"] = names[0]
    c["balance_devices"] = names
    c["difficulty_map"] = {"hard": names, "easy": names}
    c["slack"] = dict(c["slack"], enabled=False)
    c["review"] = dict(c["review"], enabled=False)
    c["dispatch_wait_s"] = 0
    c["dispatch_wait_max_s"] = 0
    c["launch_retry_delay_s"] = 0
    c.update(kw)
    return c


def mkjob(jid, diff="hard", queued_at=None):
    return {"id": jid, "title": jid, "difficulty": diff, "review": False, "notify": False,
            "state": "queued", "attempt": 0, "counted_attempts": 0, "retries": 0, "review_loops": 0,
            "stage": "game", "queued_at": queued_at if queued_at is not None else 1000,
            "game": jid, "history": [], "attempts": []}


class Env:
    """One dispatcher under temp roots with push/report/run/slack stubbed and recorded."""

    def __init__(self, rams=None):
        self.tmp = Path(tempfile.mkdtemp(prefix="opr_disp_"))
        for sub in ("queue", "dropped", "shared", "base", "jobs-local", "home"):
            (self.tmp / sub).mkdir(parents=True, exist_ok=True)
        self.orig = {}
        self.rams = dict(rams or {})
        self.pushes = []      # (device, key)
        self.ram_reads = []   # (device, ram)
        self.logs = []
        self.push_fn = None   # optional override push_brief(name, dev, key, src) -> bool
        self.d = None

    def patch(self, name, value):
        if name not in self.orig:
            self.orig[name] = getattr(disp, name)
        setattr(disp, name, value)

    def install(self, cfg, jobs):
        self.patch("BASE", self.tmp / "base")
        self.patch("SHARED", self.tmp / "shared")
        self.patch("QUEUE", self.tmp / "queue")
        self.patch("DROPPED", self.tmp / "dropped")
        self.patch("JOBS_LOCAL", self.tmp / "jobs-local")
        self.patch("HERMES_HOME", self.tmp / "home")
        self.patch("STATEF", self.tmp / "base" / "dispatcher-state.json")
        self.patch("LOG", self.tmp / "base" / "dispatcher.log")
        self.patch("cfg", lambda: copy.deepcopy(cfg))
        self.patch("slack", lambda c, text, job=None: None)
        self.patch("notify_thread", lambda c, text, job=None: None)

        def fake_run(cmd, timeout=40, inp=None):
            return -1, "", "stubbed: no real ssh in tests"

        def fake_report(name, dev):
            v = self.rams.get(name, 50)
            ram = v.pop(0) if isinstance(v, list) and len(v) > 1 else (v[0] if isinstance(v, list) else v)
            self.ram_reads.append((name, ram))
            return {"at": time.time(), "ram": ram, "worker_alive": True,
                    "jobs": {}, "pending": [], "hostname": name}

        def default_push(name, dev, key, src):
            self.pushes.append((name, key))
            return True

        def fake_push(name, dev, key, src):
            if self.push_fn is not None:
                return self.push_fn(name, dev, key, src)
            return default_push(name, dev, key, src)

        self.patch("run", fake_run)
        self.patch("report", fake_report)
        self.patch("push_brief", fake_push)

        d = disp.D()
        d.jobs = {j["id"]: j for j in jobs}
        d.last_launch = {}
        d.reports = {}
        d.down_since = {}
        d.last_status_post = 0
        d.review = lambda c: None
        self.d = d
        # Give every job a brief file so a real local push would also have a source.
        for j in jobs:
            jd = self.tmp / "shared" / j["id"]
            jd.mkdir(parents=True, exist_ok=True)
            if not (jd / "brief.md").exists():
                (jd / "brief.md").write_text("difficulty: %s\ntitle: %s\n" % (j.get("difficulty", "hard"), j["title"]),
                                             encoding="utf-8")
        return d

    def restore(self):
        for k, v in self.orig.items():
            setattr(disp, k, v)
        self.orig.clear()
        shutil.rmtree(self.tmp, ignore_errors=True)


class TestDispatcherRoutingUnit(unittest.TestCase):
    def make(self, cfg, jobs, rams):
        env = Env(rams)
        self.addCleanup(env.restore)
        d = env.install(cfg, jobs)
        return env, d

    def test_01_can_take_uses_measured_ram_only_with_exact_92_boundary(self):
        cfg = make_cfg({"nuc2": {"ssh": "nuc2", "ram_gate_pct": 99, "max_jobs": None, "ram_reserve_gb": 8}})
        env, d = self.make(cfg, [], {})
        now = time.time() + 5
        for ram, expected in ((50.0, True), (91.99, True), (92.0, False), (92.01, False), (99.0, False)):
            d.reports["nuc2"] = {"at": now, "ram": ram, "worker_alive": True, "jobs": {},
                                 "pending": ["p%d" % i for i in range(12)]}
            ok, why = d.can_take(cfg, "nuc2")
            self.assertEqual(ok, expected, "ram=%s expected %s, got %r (%s)" % (ram, expected, ok, why))
            if not expected:
                self.assertIn("92", why, "the refusal names the single 92%% gate")

    def test_02_lower_config_gate_reserve_estimate_and_avoid_marks_do_not_block(self):
        cfg = make_cfg({"nuc2": {"ssh": "nuc2", "ram_gate_pct": 80, "max_jobs": None, "ram_reserve_gb": 16}})
        env, d = self.make(cfg, [], {})
        d.avoided = {"nuc2": time.time() + 300}
        d.avoid = {"nuc2": time.time() + 300}
        d.reports["nuc2"] = {"at": time.time() + 5, "ram": 85.0, "worker_alive": True, "jobs": {},
                             "pending": ["a", "b", "c"], "ram_estimate": 99.0, "reserved": 20}
        ok, why = d.can_take(cfg, "nuc2")
        self.assertTrue(ok, "85%% measured RAM must not be blocked by an 80 gate, reserve, estimate or avoid mark: %s" % why)
        src = inspect.getsource(disp.D.pick)
        self.assertNotIn("avoid", src.lower(), "pick() must not consult any avoid mark")
        self.assertNotIn("avoid", inspect.getsource(disp.D.can_take).lower(),
                         "can_take() must not consult any avoid mark")

    def test_03_avoid_device_header_never_reaches_routing(self):
        cfg = make_cfg()
        text = "avoid_device: nuc3\ndifficulty: hard\nreview: yes\ntitle: t\nbody\n"
        diff, review, notify, title = disp.parse_brief(text, cfg)
        self.assertEqual(diff, "hard")
        self.assertTrue(review)
        self.assertTrue(notify)
        self.assertEqual(title, "t")
        # parse_brief only returns those fields; there is no avoid field in the job metadata
        self.assertNotIn("avoid", " ".join(str(x) for x in (diff, review, notify, title)).lower())

    def test_04_pick_in_batch_balances_both_workers_and_respects_cap_and_gate(self):
        cfg = make_cfg({"nuc2": {"ssh": "nuc2", "ram_gate_pct": 92, "max_jobs": None},
                        "nuc3": {"ssh": "nuc3", "ram_gate_pct": 92, "max_jobs": None}})
        env, d = self.make(cfg, [], {})
        now = time.time() + 5
        d.reports = {
            "nuc2": {"at": now, "ram": 50, "worker_alive": True, "jobs": {}, "pending": []},
            "nuc3": {"at": now, "ram": 50, "worker_alive": True, "jobs": {}, "pending": []},
        }
        extra = {}
        picked = []
        for _ in range(28):
            n = d._pick_in_batch(cfg, mkjob("x"), extra)
            picked.append(n)
            extra[n] = extra.get(n, 0) + 1
        self.assertEqual(extra, {"nuc2": 14, "nuc3": 14}, "both workers fill to the hard 14 cap, 14 each")
        self.assertIsNone(d._pick_in_batch(cfg, mkjob("x"), extra), "cap full -> None")
        self.assertEqual(picked[:4], ["nuc2", "nuc3", "nuc2", "nuc3"], "balanced least-loaded first")
        # a worker at/over the 92% gate is skipped; the other still takes pieces
        d.reports["nuc2"]["ram"] = 92.0
        self.assertEqual([d._pick_in_batch(cfg, mkjob("x"), {})], ["nuc3"])

    def test_05_push_with_retry_unit_succeeds_after_failures_and_is_bounded(self):
        cfg = make_cfg(launch_retries=2)
        env, d = self.make(cfg, [mkjob("j0")], {})
        calls = {"n": 0}

        def flaky(name, dev, key, src):
            calls["n"] += 1
            env.pushes.append((name, key))
            return calls["n"] >= 3

        env.push_fn = flaky
        j = d.jobs["j0"]
        ok = d._push_with_retry(cfg, j, "nuc2", cfg["devices"]["nuc2"], "j0__a1")
        self.assertTrue(ok, "third try succeeds")
        self.assertEqual(calls["n"], 3, "2 failed tries + 1 success")
        self.assertEqual(j["launch_tries"], 2)
        self.assertEqual(j["attempt"], 0, "push never counts an attempt")
        self.assertTrue(any(h.get("event") == "launch-retry-ok" and h.get("try") == 3 for h in j["history"]))

        # all tries fail: exactly 1 + launch_retries calls, returns False, no tight loop
        calls["n"] = 0
        env.push_fn = lambda name, dev, key, src: (calls.__setitem__("n", calls["n"] + 1) or False)
        j2 = mkjob("j1")
        ok = d._push_with_retry(cfg, j2, "nuc2", cfg["devices"]["nuc2"], "j1__a1")
        self.assertFalse(ok)
        self.assertEqual(calls["n"], 3, "bounded to 1 + launch_retries tries")
        self.assertEqual(j2["launch_tries"], 3)
        self.assertEqual(j2["attempt"], 0)
        # launch_retries 0 means one try only
        calls["n"] = 0
        cfg0 = make_cfg(launch_retries=0)
        self.assertFalse(d._push_with_retry(cfg0, mkjob("j2"), "nuc2", cfg["devices"]["nuc2"], "j2__a1"))
        self.assertEqual(calls["n"], 1)

    def test_20_nonzero_retry_delay_is_honored_between_bounded_tries(self):
        cfg = make_cfg(launch_retries=2, launch_retry_delay_s=0.05, launch_cooldown_s=60)
        env, d = self.make(cfg, [mkjob("j0")], {})
        calls = {"n": 0}

        def always_fail(name, dev, key, src):
            calls["n"] += 1
            env.pushes.append((name, key))
            return False

        env.push_fn = always_fail
        t0 = time.monotonic()
        ok = d._push_with_retry(cfg, d.jobs["j0"], "nuc2", cfg["devices"]["nuc2"], "j0__a1")
        elapsed = time.monotonic() - t0
        self.assertFalse(ok)
        self.assertEqual(calls["n"], 3, "bounded to 1 + launch_retries tries")
        self.assertGreaterEqual(elapsed, 0.09, "two 0.05s delays between three tries must be slept (%.3fs)" % elapsed)
        self.assertLess(elapsed, 1.0, "delays are bounded, not a tight loop (%.3fs)" % elapsed)
        self.assertIn("nuc2", d.push_cooldown, "non-zero cooldown recorded on the worker")
        self.assertGreater(float(d.jobs["j0"].get("retry_after") or 0), time.time(), "non-zero retry_after on the piece")


class TestDispatcherOnePassIntegration(unittest.TestCase):
    def make(self, cfg, jobs, rams):
        env = Env(rams)
        self.addCleanup(env.restore)
        d = env.install(cfg, jobs)
        return env, d

    def test_10_six_pieces_route_in_one_pass_across_both_workers(self):
        cfg = make_cfg()
        jobs = [mkjob("j%d" % i, queued_at=1000 + i) for i in range(6)]
        env, d = self.make(cfg, jobs, {"nuc2": 50, "nuc3": 48})
        d.tick()
        running = [j for j in d.jobs.values() if j["state"] == "running"]
        self.assertEqual(len(running), 6, "all 6 fitting pieces leave in ONE dispatcher pass")
        self.assertEqual(len([j for j in d.jobs.values() if j["state"] == "queued"]), 0)
        self.assertEqual(len([j for j in d.jobs.values() if j["device"] == "nuc2"]), 3)
        self.assertEqual(len([j for j in d.jobs.values() if j["device"] == "nuc3"]), 3)
        self.assertEqual(len(env.pushes), 6)
        for j in running:
            self.assertEqual(j["attempt"], 1)
            self.assertEqual(j["counted_attempts"], 1)

    def test_11_failed_launch_retries_automatically_and_launches_in_same_pass(self):
        cfg = make_cfg(launch_retries=2)
        jobs = [mkjob("j%d" % i, queued_at=1000 + i) for i in range(3)]
        env, d = self.make(cfg, jobs, {"nuc2": 40, "nuc3": 40})
        tries = {"j1": 0}

        def flaky(name, dev, key, src):
            env.pushes.append((name, key))
            if key.startswith("j1__"):
                tries["j1"] += 1
                return tries["j1"] >= 3
            return True

        env.push_fn = flaky
        d.tick()
        self.assertEqual(len([j for j in d.jobs.values() if j["state"] == "running"]), 3,
                         "the piece whose push failed twice still launches in the same pass")
        self.assertEqual(tries["j1"], 3, "automatic retries: 2 failures then success")
        j1 = d.jobs["j1"]
        self.assertEqual(j1["state"], "running")
        self.assertEqual(j1["attempt"], 1, "the retry succeeded as attempt 1, not attempt 3")
        self.assertEqual(j1["counted_attempts"], 1)
        self.assertTrue(any(h.get("event") == "launch-retry-ok" for h in j1["history"]))
        self.assertEqual(len(env.pushes), 3 + 2, "j1 pushed 3 times, the other two once each")

    def test_12_persistent_launch_failure_single_worker_attempt_then_queued_with_cooldown(self):
        cfg = make_cfg(launch_retries=2, launch_cooldown_s=60)
        jobs = [mkjob("j0", queued_at=1000), mkjob("j1", queued_at=1001)]
        env, d = self.make(cfg, jobs, {"nuc2": 40, "nuc3": 40})
        fail = {"on": True}

        def maybe_fail(name, dev, key, src):
            env.pushes.append((name, key))
            if key.startswith("j0__") and fail["on"]:
                return False
            return True

        env.push_fn = maybe_fail
        d.tick()
        j0 = d.jobs["j0"]
        self.assertEqual(j0["state"], "queued", "failed push leaves the piece queued")
        self.assertEqual(j0["attempt"], 0, "a failed push never counts an attempt")
        j0_pushes = [(n, k) for n, k in env.pushes if k.startswith("j0__")]
        self.assertEqual(len(j0_pushes), 3 * 1,
                         "bounded automatic retries on ONE worker only (1 + launch_retries), never 3 tries on each of 2 workers in one pass")
        self.assertEqual({n for n, _k in j0_pushes}, {"nuc2"},
                         "the piece is not re-pushed to the second worker while the first failure is unconfirmed")
        self.assertEqual(j0.get("push_unconfirmed"), {"nuc2": "j0__a1"},
                         "ambiguous failure recorded so a later retry checks presence before pushing again")
        self.assertGreater(float(j0.get("retry_after") or 0), time.time() + 30,
                           "piece gets a retry_after cooldown instead of retrying on the next 0.05 s tick")
        self.assertGreater(float(d.push_cooldown.get("nuc2", 0)), time.time() + 30,
                           "failed worker gets a push_cooldown")
        self.assertEqual(d.jobs["j1"]["state"], "running",
                         "the healthy worker still launches the next piece in the same pass")

        # Immediate next tick: both the piece cooldown and the worker cooldown suppress any re-push.
        d.tick()
        self.assertEqual(len([1 for n, k in env.pushes if k.startswith("j0__")]), 3,
                         "no push on the next tick while the cooldown is active")

        # Simulate the cooldown expiring and the worker probe confirming the brief never landed
        # (ssh Test-Path returns ABSENT), then the piece launches automatically with one push.
        fail["on"] = False
        before = len(env.pushes)
        d.push_cooldown.clear()
        j0["retry_after"] = 0
        env.patch("run", lambda cmd, timeout=40, inp=None: (0, "ABSENT", ""))
        d.tick()
        self.assertEqual(d.jobs["j0"]["state"], "running", "the tick after cooldown expiry relaunches automatically")
        self.assertEqual(d.jobs["j0"]["attempt"], 1)
        self.assertEqual(len(env.pushes), before + 1, "relaunch pushes the brief once")
        self.assertIsNone(d.jobs["j0"].get("push_unconfirmed"))

    def test_17_idempotent_retry_after_ambiguous_failure_does_not_duplicate_run(self):
        cfg = make_cfg(launch_retries=2, launch_cooldown_s=60)
        jobs = [mkjob("j0", queued_at=1000)]
        env, d = self.make(cfg, jobs, {"nuc2": 40, "nuc3": 40})
        calls = {"n": 0}

        def ambiguous(name, dev, key, src):
            calls["n"] += 1
            env.pushes.append((name, key))
            if calls["n"] == 1:
                # ssh died AFTER the brief landed: the worker's live report already shows the key running.
                d.reports[name]["jobs"][key] = {"state": "running"}
                return False
            return True

        env.push_fn = ambiguous
        d.tick()
        j0 = d.jobs["j0"]
        self.assertEqual(calls["n"], 1, "already-present key counts as success; no second push is sent")
        self.assertEqual(len(env.pushes), 1, "exactly one brief push for the piece")
        self.assertEqual(j0["state"], "running", "the piece launches once, not twice")
        self.assertEqual(j0["attempt"], 1, "one attempt only, no duplicate run")
        self.assertEqual(j0["counted_attempts"], 1)
        self.assertEqual(j0["key"], "j0__a1")
        events = [h.get("event") for h in j0["history"]]
        self.assertIn("launch-already-present", events,
                      "retry resolved the ambiguous failure as already present")
        self.assertNotIn("launch-retry-ok", events, "no retry push was made")
        self.assertIsNone(j0.get("push_unconfirmed"))
        self.assertLess(float(d.push_cooldown.get("nuc2", 0)), time.time(),
                        "no cooldown on an ambiguous push that actually landed")

        # A later tick must not re-push or re-run the same key.
        before = len(env.pushes)
        d.tick()
        self.assertEqual(len(env.pushes), before, "no duplicate push on a later tick")
        self.assertEqual(d.jobs["j0"]["attempt"], 1)

    def test_18_cooldown_skips_failed_worker_and_routes_to_healthy_worker(self):
        cfg = make_cfg(launch_retries=2, launch_cooldown_s=60)
        jobs = [mkjob("j0", queued_at=1000)]
        env, d = self.make(cfg, jobs, {"nuc2": 40, "nuc3": 40})
        fail = {"on": True}

        def maybe_fail(name, dev, key, src):
            env.pushes.append((name, key))
            if fail["on"]:
                return False
            return True

        env.push_fn = maybe_fail
        d.tick()
        j0 = d.jobs["j0"]
        self.assertEqual(j0["state"], "queued")
        self.assertEqual(len(env.pushes), 3, "3 bounded tries on nuc2 in the first pass")
        self.assertEqual({n for n, _k in env.pushes}, {"nuc2"})
        self.assertGreater(float(d.push_cooldown.get("nuc2", 0)), time.time() + 30)
        self.assertGreater(float(j0.get("retry_after") or 0), time.time() + 30)

        # Cooldowns active: no pushes at all.
        d.tick()
        self.assertEqual(len(env.pushes), 3, "cooldown blocks any push on the next tick")

        # Expire only the piece cooldown: the probe now confirms the brief never landed on nuc2,
        # but nuc2's worker cooldown is still active, so healthy nuc3 takes the piece.
        fail["on"] = False
        j0["retry_after"] = 0
        env.patch("run", lambda cmd, timeout=40, inp=None: (0, "ABSENT", ""))
        d.tick()
        self.assertEqual(len(env.pushes), 4, "one fresh push after the piece cooldown expires")
        self.assertEqual(env.pushes[-1][0], "nuc3",
                         "nuc2 is skipped while its push_cooldown is active; the healthy worker takes the piece")
        self.assertEqual(d.jobs["j0"]["state"], "running")
        self.assertEqual(d.jobs["j0"]["device"], "nuc3")
        self.assertEqual(d.jobs["j0"]["attempt"], 1)

    def test_19_failed_worker_returns_after_cooldown_expires(self):
        cfg = make_cfg(launch_retries=2, launch_cooldown_s=60)
        jobs = [mkjob("j0", queued_at=1000)]
        env, d = self.make(cfg, jobs, {"nuc2": 40, "nuc3": 40})
        fail = {"on": True}

        def maybe_fail(name, dev, key, src):
            env.pushes.append((name, key))
            if fail["on"]:
                return False
            return True

        env.push_fn = maybe_fail
        d.tick()
        j0 = d.jobs["j0"]
        self.assertEqual(len(env.pushes), 3)
        self.assertIn("nuc2", d.push_cooldown)

        fail["on"] = False
        d.push_cooldown["nuc2"] = time.time() - 1  # cooldown expired
        j0["retry_after"] = 0
        env.patch("run", lambda cmd, timeout=40, inp=None: (0, "ABSENT", ""))
        d.tick()
        self.assertEqual(len(env.pushes), 4, "one push after the cooldown expires")
        self.assertEqual(env.pushes[-1][0], "nuc2", "expired cooldown lets the worker be used again")
        self.assertEqual(d.jobs["j0"]["state"], "running")
        self.assertEqual(d.jobs["j0"]["device"], "nuc2")
        self.assertEqual(d.jobs["j0"]["attempt"], 1)

    def test_13_ram_gate_boundary_uses_measured_reading_per_worker(self):
        cfg = make_cfg({"nuc2": {"ssh": "nuc2", "ram_gate_pct": 99, "max_jobs": None, "ram_reserve_gb": 8},
                        "nuc3": {"ssh": "nuc3", "ram_gate_pct": 92, "max_jobs": None}})
        jobs = [mkjob("j%d" % i, queued_at=1000 + i) for i in range(4)]
        env, d = self.make(cfg, jobs, {"nuc2": 92.0, "nuc3": 91.99})
        d.tick()
        self.assertEqual(len([j for j in d.jobs.values() if j["device"] == "nuc2"]), 0,
                         "92.00% measured RAM refuses even with config gate 99 and a reserve set")
        self.assertEqual(len([j for j in d.jobs.values() if j["device"] == "nuc3"]), 4,
                         "91.99% measured RAM is under the 92% gate and takes every fitting piece in one pass")

    def test_14_post_launch_reading_at_92_stops_that_worker_other_keeps_going(self):
        cfg = make_cfg()
        jobs = [mkjob("j%d" % i, queued_at=1000 + i) for i in range(4)]
        # nuc2: first reading 91.0 (launch allowed), then real reading after the launch is 92.0 -> stop
        env, d = self.make(cfg, jobs, {"nuc2": [91.0, 92.0, 92.0], "nuc3": 50.0})
        d.tick()
        self.assertEqual(len([j for j in d.jobs.values() if j["device"] == "nuc2"]), 1,
                         "only the launch gated on the 91.0% reading; the 92.0% post-launch reading stops nuc2")
        self.assertEqual(len([j for j in d.jobs.values() if j["device"] == "nuc3"]), 3,
                         "the other worker keeps taking pieces in the same pass")
        self.assertEqual(len([j for j in d.jobs.values() if j["state"] == "running"]), 4)

    def test_15_avoid_marks_never_block_or_divert_routing(self):
        cfg = make_cfg()
        jobs = [mkjob("j%d" % i, queued_at=1000 + i) for i in range(4)]
        env, d = self.make(cfg, jobs, {"nuc2": 50, "nuc3": 50})
        d.avoided = {"nuc2": time.time() + 600, "nuc3": time.time() + 600}
        d.avoid = {"nuc2": time.time() + 600, "nuc3": time.time() + 600}
        for jid in ("j0", "j2"):
            (env.tmp / "shared" / jid / "brief.md").write_text(
                "avoid_device: nuc2\ndifficulty: hard\ntitle: %s\n" % jid, encoding="utf-8")
        d.tick()
        running = [j for j in d.jobs.values() if j["state"] == "running"]
        self.assertEqual(len(running), 4, "avoid marks must never block routing")
        self.assertEqual({j["device"] for j in running}, {"nuc2", "nuc3"},
                         "both workers are used even when marked avoided and briefs carry avoid_device")

    def test_16_failed_run_requeues_automatically_and_relaunches(self):
        cfg = make_cfg(max_attempts=2)
        j = mkjob("j0", queued_at=1000)
        j.update({"state": "running", "device": "nuc2", "key": "j0__a1", "attempt": 1,
                  "counted_attempts": 1, "started": time.time() - 5, "last_progress": time.time() - 5})
        env, d = self.make(cfg, [j], {})
        env.patch("pull_results", lambda name, dev, key, dest: None)
        (env.tmp / "shared" / "j0" / "output.txt").write_text("partial work done", encoding="utf-8")
        d.reports["nuc2"] = {"at": time.time() + 5, "ram": 50, "worker_alive": True,
                             "jobs": {"j0__a1": {"state": "failed", "exit": 1}}, "pending": []}
        d.reports["nuc3"] = {"at": time.time() + 5, "ram": 50, "worker_alive": True,
                             "jobs": {}, "pending": []}
        d.collect(cfg)
        self.assertEqual(d.jobs["j0"]["state"], "queued", "an ordinary failed run is requeued automatically")
        self.assertEqual(d.jobs["j0"]["retries"], 1)
        d.tick()
        self.assertEqual(d.jobs["j0"]["state"], "running", "the retry relaunches in the next pass")
        self.assertEqual(d.jobs["j0"]["attempt"], 2)
        self.assertEqual(d.jobs["j0"]["key"], "j0__a2")
        self.assertEqual(len(env.pushes), 1, "the relaunch pushes the new attempt brief once")


if __name__ == "__main__":
    print("dispatcher copy:", STAGED)
    print("dispatcher.py bytes:", (STAGED / "device-router" / "dispatcher.py").stat().st_size)
    unittest.main(verbosity=2)
