"""Post-merge review fixes for device-router/dispatcher.py (PR #6 d0561eb content)."""
import importlib.util
import json
import shutil
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]


def load_mod(name, path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


disp = load_mod("postmerge_dispatcher", REPO / "device-router" / "dispatcher.py")


def mkjob(jid):
    return {"id": jid, "title": jid, "difficulty": "hard", "review": False, "notify": False,
            "state": "queued", "attempt": 0, "counted_attempts": 0, "retries": 0, "review_loops": 0,
            "stage": "game", "queued_at": time.time(), "game": jid, "history": [], "attempts": []}


class Env:
    def __init__(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pm_disp_"))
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
        j = mkjob("j1")
        d = self.env.d([j])
        status = self.env.tmp / "shared" / "j1" / "status.json"
        status.write_text(json.dumps({"self_score": 9.5, "self_loops": 5, "loops": 5}), encoding="utf-8")
        d.jstatus(j)
        data = json.loads(status.read_text(encoding="utf-8"))
        self.assertEqual(data["self_score"], 9.5)
        self.assertEqual(data["self_loops"], 5)


if __name__ == "__main__":
    unittest.main()
