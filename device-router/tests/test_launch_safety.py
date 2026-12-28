"""Launch safety tests for device-router/dispatcher.py (reviewer-notes round 1, PR #6 findings)."""
import copy
import importlib.util
import json
import os
import shutil
import tempfile
import time
import unittest
from unittest import mock
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]


def load_mod(name, path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


disp = load_mod("safety_dispatcher", REPO / "device-router" / "dispatcher.py")


def mkjob(jid, state="queued", queued_at=None, **kw):
    j = {"id": jid, "title": jid, "difficulty": "hard", "review": False, "notify": False,
         "state": state, "attempt": 0, "counted_attempts": 0, "retries": 0, "review_loops": 0,
         "stage": "game", "queued_at": queued_at if queued_at is not None else time.time(),
         "game": jid, "history": [], "attempts": []}
    j.update(kw)
    return j


class Env:
    def __init__(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ls_disp_"))
        for sub in ("queue", "dropped", "shared", "base", "base/inbox"):
            (self.tmp / sub).mkdir(parents=True, exist_ok=True)
        self.orig = {}
        self.patch("BASE", self.tmp / "base")
        self.patch("SHARED", self.tmp / "shared")
        self.patch("QUEUE", self.tmp / "queue")
        self.patch("DROPPED", self.tmp / "dropped")
        self.patch("STATEF", self.tmp / "base" / "dispatcher-state.json")
        self.patch("LOG", self.tmp / "base" / "dispatcher.log")
        self.patch("PAUSED", self.tmp / "base" / "PAUSED")
        self.patch("slack", lambda c, text, job=None: None)
        self.patch("notify_thread", lambda *a, **k: None)
        self.patch("report", lambda name, dev: {"at": time.time(), "ram": 50, "pending": [], "jobs": {}})

    def patch(self, name, value):
        if name not in self.orig:
            self.orig[name] = getattr(disp, name)
        setattr(disp, name, value)

    def restore(self):
        for k, v in self.orig.items():
            setattr(disp, k, v)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def d(self, jobs):
        d = disp.D.__new__(disp.D)
        d.jobs = {j["id"]: j for j in jobs}
        d.last_launch = {}
        d.reports = {}
        d.down_since = {}
        d.last_status_post = 0
        for j in jobs:
            (self.tmp / "shared" / j["id"]).mkdir(parents=True, exist_ok=True)
        return d


class HeadGuardTests(unittest.TestCase):
    def setUp(self):
        self.env = Env()
        self.addCleanup(self.env.restore)
        self.d = self.env.d([])

    def test_aliases_and_user_prefix(self):
        self.assertTrue(self.d.is_head("nuc.lan"))
        self.assertTrue(self.d.is_head("skyla@nuc1"))
        self.assertTrue(self.d.is_head("nuc1.lan"))
        self.assertFalse(self.d.is_head("nuc2"))
        self.assertFalse(self.d.is_head("skyla@nuc2"))
        self.assertFalse(self.d.is_head("nuc10"))

    def test_local_on_the_head_host_is_refused(self):
        with mock.patch.dict(os.environ, {"COMPUTERNAME": "NUC1"}):
            self.assertTrue(self.d.is_head("nuc2", {"local": True}))
            self.assertTrue(self.d.is_head("worker", {"local": True}))
        with mock.patch.dict(os.environ, {"COMPUTERNAME": "NUC2"}):
            self.assertFalse(self.d.is_head("nuc2", {"local": True}))


class SupersedeTests(unittest.TestCase):
    def setUp(self):
        self.env = Env()
        self.addCleanup(self.env.restore)

    def test_supersede_only_cancels_older_jobs(self):
        old = mkjob("old", queued_at=100)
        new = mkjob("new", queued_at=200, game="old")
        newer = mkjob("newer", queued_at=300, game="old")
        d = self.env.d([old, new, newer])
        d.supersede_older({"devices": {}}, new)
        self.assertEqual(old["state"], "superseded")
        self.assertEqual(new["state"], "queued")
        self.assertEqual(newer["state"], "queued")

    def test_reconcile_retries_cancels_only_the_older_retry(self):
        r1 = mkjob("retry-1", queued_at=100, game="g")
        r2 = mkjob("retry-2", queued_at=200, game="g")
        d = self.env.d([r1, r2])
        d.reconcile_retries({"devices": {}})
        self.assertEqual(r1["state"], "superseded")
        self.assertEqual(r2["state"], "queued")


class PauseResumeTests(unittest.TestCase):
    def setUp(self):
        self.env = Env()
        self.addCleanup(self.env.restore)

    def test_paused_job_resumes_when_paused_file_clears(self):
        j = mkjob("p1", state="paused")
        d = self.env.d([j])
        d.resume_paused({"devices": {}})
        self.assertEqual(j["state"], "queued")


class PullResultsTests(unittest.TestCase):
    def setUp(self):
        self.env = Env()
        self.addCleanup(self.env.restore)

    def test_destination_is_cleared_before_pull(self):
        dest = self.env.tmp / "shared" / "j1"
        dest.mkdir(parents=True)
        (dest / "output.txt").write_text("STALE ATTEMPT 1 OUTPUT", encoding="utf-8")
        errors = disp.pull_results("nuc2", {"local": True}, "missing-key", dest)
        self.assertFalse((dest / "output.txt").exists(), "stale output must never survive a failed pull")
        self.assertIn("output.txt", errors)


class LaunchingTests(unittest.TestCase):
    def setUp(self):
        self.env = Env()
        self.addCleanup(self.env.restore)

    def test_uncertain_push_without_brief_returns_to_queue(self):
        j = mkjob("j1", queued_at=100)
        d = self.env.d([j])
        d._mark_launching({"devices": {}}, j, "nuc2", {"key": "j1__a1", "attempt": 1})
        self.assertEqual(j["state"], "launching")
        saved = json.loads(Path(self.env.tmp / "base" / "dispatcher-state.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["jobs"]["j1"]["state"], "launching")
        ok = d._reconcile_launching_job({"devices": {"nuc2": {"local": True}}}, j)
        self.assertFalse(ok)
        self.assertEqual(j["state"], "queued")

    def test_uncertain_push_with_brief_present_marks_running(self):
        j = mkjob("j2", queued_at=100)
        d = self.env.d([j])
        d._mark_launching({"devices": {}}, j, "nuc2", {"key": "j2__a1", "attempt": 1})
        (self.env.tmp / "base" / "inbox" / "j2__a1.md").write_text("brief", encoding="utf-8")
        ok = d._reconcile_launching_job({"devices": {"nuc2": {"local": True}}}, j)
        self.assertTrue(ok)
        self.assertEqual(j["state"], "running")
        self.assertEqual(j["key"], "j2__a1")


class IntakeUnlinkOrderTests(unittest.TestCase):
    def test_intake_writes_status_before_unlinking_queue_file(self):
        src = (REPO / "device-router" / "dispatcher.py").read_text(encoding="utf-8")
        block = src[src.index("    def intake(self, c):"):src.index("    # ---- device eligibility")]
        i_job = block.index("self.jobs[jid] = j")
        i_status = block.index("self.jstatus(j)", i_job)
        i_unlink = block.index("f.unlink(missing_ok=True)", i_job)
        self.assertLess(i_status, i_unlink, "queue file is unlinked only after status.json is written")


class Round2Tests(unittest.TestCase):
    def setUp(self):
        self.env = Env()
        self.addCleanup(self.env.restore)

    def test_resume_keeps_queued_at_and_undoes_counted_attempt(self):
        j = mkjob("r", state="paused", queued_at=100, counted_attempts=2)
        d = self.env.d([j])
        d.resume_paused({"devices": {}})
        self.assertEqual(j["state"], "queued")
        self.assertEqual(j["queued_at"], 100)
        self.assertEqual(j["counted_attempts"], 1)

    def test_unknown_probe_keeps_launching_state(self):
        j = mkjob("j3", queued_at=100)
        d = self.env.d([j])
        d._mark_launching({"devices": {}}, j, "nuc2", {"key": "j3__a1", "attempt": 1})
        ok = d._reconcile_launching_job({"devices": {"nuc2": {"ssh": None}}}, j)
        self.assertFalse(ok)
        self.assertEqual(j["state"], "launching")


class PostMergeFixTests(unittest.TestCase):
    def setUp(self):
        self.env = Env()
        self.addCleanup(self.env.restore)

    def test_forbidden_word_forms(self):
        self.assertTrue(disp.is_forbidden("my-scar"))
        self.assertTrue(disp.is_forbidden("scar2"))
        self.assertTrue(disp.is_forbidden("scar.lan"))
        self.assertFalse(disp.is_forbidden("scarlet"))

    def test_head1_is_head(self):
        d = self.env.d([])
        self.assertTrue(d.is_head("head1"))
        self.assertTrue(d.is_head("skyla@head1"))

    def test_clamp_floor_only_raises(self):
        self.assertEqual(disp._clamp_floor("pass", 9, 10, 9), 9)
        self.assertEqual(disp._clamp_floor(3, 9, 10, 9), 9)
        self.assertEqual(disp._clamp_floor(10, 9, 10, 9), 10)
        self.assertEqual(disp._clamp_floor(float("nan"), 5, 10, 5), 5)

    def test_max_jobs_zero_drains(self):
        d = self.env.d([])
        c = {"devices": {"nuc2": {"max_jobs": 0}}}
        self.assertEqual(d._job_cap(c, "nuc2"), 0)
        c = {"devices": {"nuc2": {"max_jobs": -3}}}
        self.assertEqual(d._job_cap(c, "nuc2"), 0)

    def test_jstatus_keeps_worker_self_review_fields(self):
        j = mkjob("j1", state="needs-review")
        d = self.env.d([j])
        status = self.env.tmp / "shared" / "j1" / "status.json"
        status.write_text(json.dumps({"self_score": 9.5, "self_loops": 5, "loops": 5}), encoding="utf-8")
        d.jstatus(j)
        data = json.loads(status.read_text(encoding="utf-8"))
        self.assertEqual(data["self_score"], 9.5)
        self.assertEqual(data["self_loops"], 5)


if __name__ == "__main__":
    unittest.main()
