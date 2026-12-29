#!/usr/bin/env python3
"""Queue-intake tests for device-router/dispatcher.py.

Run from the repo root:
    python device-router/tests/test_queue_intake.py
Or override the copy under test:
    STAGED_DIR=<dir with device-router/dispatcher.py> python device-router/tests/test_queue_intake.py

Stdlib unittest only, no network. Proves:
  1. a .md brief dropped in the queue is picked up, removed from the queue, recorded as a job and dispatched
  2. a brief left under a Syncthing temp name (~syncthing~<name>.md.tmp) with real content is recovered to
     <name>.md and dispatched
  3. a zero-filled / empty Syncthing temp file is never dispatched and never deleted
  4. a fresh temp file (sync still running) is left alone
  5. an extensionless zero-byte queue file is ignored and left alone
  6. PAUSED freezes intake
  7. mixed queue recovers real temp briefs and skips placeholders
  8. has_queued_work counts only recoverable temp briefs, never placeholders
  9. a text prefix with a NUL tail (preallocated partial sync) is never recovered
  10. a temp brief whose rename fails does not keep has_queued_work True
  11. a temp brief whose stem matches an existing job folder and whose text is identical is not recovered or dispatched again
  12. a temp brief with identical text to an existing job brief is not recovered or dispatched again
  13. a temp brief that reuses an existing job stem but carries new brief text is recovered and dispatched
"""
import copy
import importlib.util
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
CANDIDATES = [os.environ.get("STAGED_DIR", ""), str(HERE.parents[1])]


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


disp = load_mod("staged_dispatcher_intake", STAGED / "device-router" / "dispatcher.py")

BRIEF = """title: stuck queue brief
difficulty: easy
review: no
notify: no

# Test brief
This brief was dropped in the queue and must be dispatched.
"""
WORKERS = {"nuc2": {"ssh": "simworker", "ram_gate_pct": 92, "max_jobs": None},
           "nuc3": {"ssh": "simworker", "ram_gate_pct": 92, "max_jobs": None}}


def make_cfg():
    c = copy.deepcopy(disp.DEFAULT_CFG)
    c["devices"] = copy.deepcopy(WORKERS)
    names = list(WORKERS)
    c["primary"] = names[0]
    c["balance_devices"] = names
    c["difficulty_map"] = {"hard": names, "easy": names}
    c["slack"] = dict(c["slack"], enabled=False)
    c["review"] = dict(c["review"], enabled=False)
    return c


class IntakeEnv:
    def __init__(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="qi_disp_"))
        for sub in ("queue", "dropped", "shared", "base"):
            (self.tmp / sub).mkdir(parents=True, exist_ok=True)
        self.pushes = []
        self.slacks = []
        self.orig = {}

    def patch(self, name, value):
        if name not in self.orig:
            self.orig[name] = getattr(disp, name)
        setattr(disp, name, value)

    def install(self):
        cfg = make_cfg()
        self.patch("BASE", self.tmp / "base")
        self.patch("SHARED", self.tmp / "shared")
        self.patch("QUEUE", self.tmp / "queue")
        self.patch("DROPPED", self.tmp / "dropped")
        self.patch("PAUSED", self.tmp / "shared" / "PAUSED")
        self.patch("STATEF", self.tmp / "base" / "dispatcher-state.json")
        self.patch("LOG", self.tmp / "base" / "dispatcher.log")
        self.patch("cfg", lambda: copy.deepcopy(cfg))
        self.patch("report", self.fake_report)
        self.patch("slack", lambda c, text, job=None: self.slacks.append(text))

        def fake_push(name, dev, key, src):
            self.pushes.append((name, key))
            return True

        self.patch("push_brief", fake_push)
        d = disp.D.__new__(disp.D)
        d.jobs = {}
        d.last_launch = {}
        d.reports = {}
        d.down_since = {}
        d.last_status_post = 0
        d.avoided = {}
        d.pending_since = {}
        d.device_failures = {}
        d.review = lambda c: None
        self.d = d
        return d

    def fake_report(self, name, dev):
        return {"at": time.time() + 5, "ram": 40, "worker_alive": True,
                "jobs": {}, "pending": [], "hostname": name}

    def drop(self, name, data=BRIEF, age_s=120):
        p = self.tmp / "queue" / name
        if isinstance(data, str):
            data = data.encode("utf-8")
        p.write_bytes(data)
        t = time.time() - age_s
        os.utime(p, (t, t))
        return p

    def queue(self):
        return sorted(os.listdir(str(self.tmp / "queue")))

    def restore(self):
        for k, v in self.orig.items():
            setattr(disp, k, v)
        self.orig.clear()
        disp._TMP_RENAME_FAILS.clear()
        shutil.rmtree(self.tmp, ignore_errors=True)


class TestQueueIntake(unittest.TestCase):
    def make(self):
        env = IntakeEnv()
        self.addCleanup(env.restore)
        d = env.install()
        return env, d

    def test_01_plain_md_brief_is_picked_up_and_dispatched(self):
        env, d = self.make()
        env.drop("plain-brief.md")
        d.tick()
        self.assertEqual(len(d.jobs), 1, "a dropped .md brief must become a job")
        self.assertEqual(env.queue(), [], "the brief file must be removed from the queue on intake")
        j = list(d.jobs.values())[0]
        self.assertEqual(j["state"], "running", "the new job must be dispatched in the same tick")
        self.assertEqual(len(env.pushes), 1, "push_brief must be called once for the new job")
        self.assertTrue((env.tmp / "shared" / j["id"] / "brief.md").exists())

    def test_02_syncthing_tmp_brief_is_recovered_and_dispatched(self):
        env, d = self.make()
        env.drop("~syncthing~stuck-brief.md.tmp")
        d.tick()
        self.assertEqual(len(d.jobs), 1, "a complete brief left under a Syncthing temp name must be recovered")
        self.assertEqual(env.queue(), [], "the recovered temp and its renamed .md must both be gone from the queue")
        j = list(d.jobs.values())[0]
        self.assertEqual(j["title"], "stuck queue brief")
        self.assertEqual(j["state"], "running")
        self.assertEqual(len(env.pushes), 1)

    def test_03_zero_filled_syncthing_tmp_is_never_dispatched_or_deleted(self):
        env, d = self.make()
        env.drop("~syncthing~dead-brief.md.tmp", b"\x00" * 4096)
        d.tick()
        self.assertEqual(len(d.jobs), 0, "a NUL-filled temp file has no brief and must not become a job")
        self.assertEqual(len(env.pushes), 0)
        self.assertEqual(env.queue(), ["~syncthing~dead-brief.md.tmp"], "queue files must never be deleted")

    def test_04_fresh_syncthing_tmp_is_left_for_next_pass(self):
        env, d = self.make()
        env.drop("~syncthing~incoming.md.tmp", age_s=0)
        d.tick()
        self.assertEqual(len(d.jobs), 0, "a temp file still being synced must not be taken yet")
        self.assertEqual(env.queue(), ["~syncthing~incoming.md.tmp"])

    def test_05_extensionless_zero_byte_file_is_ignored(self):
        env, d = self.make()
        env.drop("20261218-000000-old-junk", b"", age_s=3600)
        d.tick()
        self.assertEqual(len(d.jobs), 0)
        self.assertEqual(env.pushes, [])
        self.assertEqual(env.queue(), ["20261218-000000-old-junk"])

    def test_06_paused_freezes_intake(self):
        env, d = self.make()
        (env.tmp / "shared" / "PAUSED").write_text("boss pause", encoding="utf-8")
        env.drop("held-brief.md")
        d.tick()
        self.assertEqual(len(d.jobs), 0)
        self.assertEqual(env.pushes, [])
        self.assertEqual(env.queue(), ["held-brief.md"])

    def test_07_mixed_queue_recovers_real_briefs_and_skips_placeholders(self):
        env, d = self.make()
        env.drop("a.md")
        env.drop("b.md", data=BRIEF.replace("stuck queue brief", "second brief"))
        env.drop("~syncthing~c.md.tmp", data=BRIEF.replace("stuck queue brief", "temp brief"))
        env.drop("~syncthing~d.md.tmp", b"\x00" * 2048)
        d.tick()
        self.assertEqual(len(d.jobs), 3, "2 plain briefs + 1 recovered temp brief must all be dispatched")
        self.assertEqual(len(env.pushes), 3)
        self.assertEqual(env.queue(), ["~syncthing~d.md.tmp"], "only the zero-filled placeholder stays")

    def test_08_has_queued_work_counts_only_recoverable_tmp_briefs(self):
        env, d = self.make()
        env.drop("~syncthing~dead-brief.md.tmp", b"\x00" * 4096)
        env.drop("~syncthing~incoming.md.tmp", age_s=0)
        self.assertFalse(disp.has_queued_work([]), "dead placeholders and fresh temps are not queued work")
        env.drop("~syncthing~real-brief.md.tmp")
        self.assertTrue(disp.has_queued_work([]), "an aged temp brief with real text is queued work")
        # A plain .md brief and a queued job still count as before.
        env.restore()
        env2, d2 = self.make()
        env2.drop("plain.md")
        self.assertTrue(disp.has_queued_work([]))
        env2.restore()
        self.assertTrue(disp.has_queued_work([{"state": "queued"}]))

    def test_09_text_prefix_with_nul_tail_is_never_recovered(self):
        env, d = self.make()
        env.drop("~syncthing~partial.md.tmp", data=BRIEF.encode("utf-8") + b"\x00" * 1024)
        self.assertFalse(disp.has_queued_work([]), "a truncated temp brief is not queued work")
        d.tick()
        self.assertEqual(len(d.jobs), 0, "a brief with a NUL tail must not be dispatched as complete")
        self.assertEqual(env.pushes, [])
        self.assertEqual(env.queue(), ["~syncthing~partial.md.tmp"], "the partial file stays untouched")

    def test_11_tmp_brief_with_existing_job_stem_and_same_text_is_not_dispatched_again(self):
        env, d = self.make()
        job = env.tmp / "shared" / "20261228-000000-stuck-brief"
        job.mkdir(parents=True)
        (job / "brief.md").write_text(BRIEF, encoding="utf-8")
        tmp = env.drop("~syncthing~stuck-brief.md.tmp", data=BRIEF)
        d.tick()
        self.assertEqual(len(d.jobs), 0, "a brief whose stem and text already ran must not run again")
        self.assertTrue(tmp.exists(), "the skipped temp file is left in place, never deleted")
        self.assertFalse((env.tmp / "queue" / "stuck-brief.md").exists())

    def test_13_tmp_brief_with_existing_job_stem_and_new_text_is_recovered_and_dispatched(self):
        env, d = self.make()
        job = env.tmp / "shared" / "20261228-000000-stuck-brief"
        job.mkdir(parents=True)
        (job / "brief.md").write_text("older different text", encoding="utf-8")
        new_text = BRIEF.replace("stuck queue brief", "new brief reusing an old filename")
        tmp = env.drop("~syncthing~stuck-brief.md.tmp", data=new_text)
        d.tick()
        self.assertEqual(len(d.jobs), 1, "a new brief that reuses an old stem must be recovered and dispatched")
        self.assertEqual(len(env.pushes), 1)
        self.assertFalse(tmp.exists(), "the recovered temp file is renamed away")
        self.assertEqual(env.queue(), [], "the recovered brief is taken from the queue on intake")
        j = list(d.jobs.values())[0]
        self.assertEqual(j["state"], "running")
        self.assertIn("new brief reusing an old filename", (env.tmp / "shared" / j["id"] / "brief.md").read_text(encoding="utf-8"))

    def test_12_tmp_brief_with_identical_job_text_is_not_dispatched_again(self):
        env, d = self.make()
        job = env.tmp / "shared" / "20261228-000000-some-other-name"
        job.mkdir(parents=True)
        (job / "brief.md").write_text(BRIEF, encoding="utf-8")
        tmp = env.drop("~syncthing~renamed-copy.md.tmp")
        d.tick()
        self.assertEqual(len(d.jobs), 0, "identical brief text already dispatched must not run again")
        self.assertTrue(tmp.exists())
        self.assertFalse((env.tmp / "queue" / "renamed-copy.md").exists())

    def test_10_failed_rename_does_not_keep_has_queued_work_true(self):
        env, d = self.make()
        env.drop("~syncthing~locked.md.tmp")
        with mock.patch.object(disp.os, "replace", side_effect=PermissionError("locked")):
            self.assertIsNone(disp.finalize_syncthing_tmp(env.tmp / "queue" / "~syncthing~locked.md.tmp"))
            self.assertFalse(disp.has_queued_work([]), "a temp brief that cannot be renamed must not fast-poll")
        self.assertEqual(env.queue(), ["~syncthing~locked.md.tmp"])
        self.assertFalse(disp.has_queued_work([]), "backoff keeps it out of queued work while locked")
        disp._TMP_RENAME_FAILS.clear()
        self.assertTrue(disp.has_queued_work([]), "after backoff clears it is retried")


if __name__ == "__main__":
    unittest.main(verbosity=2)
