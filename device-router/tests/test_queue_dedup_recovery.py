#!/usr/bin/env python3
"""Duplicate-dispatch guard tests for Syncthing temp recovery in device-router/dispatcher.py (PR #46 note 5)."""
import importlib.util
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("disp_dedup", str(ROOT / "device-router" / "dispatcher.py"))
disp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(disp)

BRIEF = "title: stuck queue brief\ndifficulty: easy\n\n# Test brief\nThis brief was already dispatched.\n"


class TestQueueDedup(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.mkdtemp(prefix="qd_")
        self.q = Path(self.t) / "queue"
        self.shared = Path(self.t) / "shared"
        self.q.mkdir()
        self.shared.mkdir()
        self._orig = (disp.QUEUE, disp.SHARED)
        disp.QUEUE, disp.SHARED = self.q, self.shared

    def tearDown(self):
        disp.QUEUE, disp.SHARED = self._orig

    def drop_tmp(self, name, text=BRIEF, age_s=120):
        p = self.q / name
        p.write_bytes(text.encode("utf-8"))
        t = time.time() - age_s
        os.utime(p, (t, t))
        return p

    def job_dir(self, name, brief=BRIEF):
        d = self.shared / name
        d.mkdir()
        (d / "brief.md").write_text(brief, encoding="utf-8")
        return d

    def test_same_stem_job_skips_recovery(self):
        self.job_dir("20261226-120000-stuck-brief", brief="other text")
        p = self.drop_tmp("~syncthing~stuck-brief.md.tmp")
        self.assertFalse(disp.syncthing_tmp_recoverable(p))
        self.assertIsNone(disp.finalize_syncthing_tmp(p))
        self.assertTrue(p.exists(), "the temp must be left untouched, never deleted")

    def test_identical_content_different_stem_skips_recovery(self):
        self.job_dir("20261226-120000-old-name", brief=BRIEF)
        p = self.drop_tmp("~syncthing~new-name.md.tmp")
        self.assertFalse(disp.syncthing_tmp_recoverable(p))

    def test_suffix_share_does_not_block_unrelated_brief(self):
        self.job_dir("20261226-120000-snake-login-fix", brief="title: other\n")
        p = self.drop_tmp("~syncthing~login-fix.md.tmp")
        self.assertTrue(disp.syncthing_tmp_recoverable(p),
                        "a job whose name merely ends with the same words must not strand this brief")

    def test_identical_content_with_proto_header_skips_recovery(self):
        proto_text = "title: proto demo\ndifficulty: easy\n\n# Brief\nBuild it.\n"
        saved = disp.ensure_proto_header(proto_text, "proto-demo")
        self.job_dir("20261226-120000-some-other-name", brief=saved)
        p = self.drop_tmp("~syncthing~proto-demo.md.tmp", text=proto_text)
        self.assertFalse(disp.syncthing_tmp_recoverable(p),
                         "intake adds stage: prototype, so the saved brief must still match")

    def test_truncated_shared_40_char_prefix_does_not_strand_other_brief(self):
        stem1 = "long-brief-name-that-exceeds-forty-chars-aa-v1"
        stem2 = "long-brief-name-that-exceeds-forty-chars-aa-v2"
        safe1 = "".join(ch if ch.isalnum() or ch in "_-" else "-" for ch in stem1)[:40]
        self.assertEqual(safe1, "".join(ch if ch.isalnum() or ch in "_-" else "-" for ch in stem2)[:40])
        self.job_dir("20261226-120000-" + safe1, brief="title: v1 different\n")
        p = self.drop_tmp("~syncthing~" + stem2 + ".md.tmp", text="title: v2 different\n")
        self.assertTrue(disp.syncthing_tmp_recoverable(p),
                        "a truncated 40-char stem match alone must not block a different brief")

    def test_identical_content_with_proto_header_from_title_skips_recovery(self):
        text = "title: Snake prototype\ndifficulty: easy\n\n# Brief\nBuild it.\n"
        saved = disp.ensure_proto_header(text, "snake")
        self.job_dir("20261226-120000-snake", brief=saved)
        p = self.drop_tmp("~syncthing~snake-copy.md.tmp", text=text)
        self.assertFalse(disp.syncthing_tmp_recoverable(p),
                         "identical brief whose saved copy differs only by stage: prototype must match")

    def test_lookup_error_defers_recovery_until_verification_succeeds(self):
        p = self.drop_tmp("~syncthing~fresh-brief.md.tmp")
        with mock.patch.object(Path, "iterdir", side_effect=PermissionError("sharing violation")):
            self.assertFalse(disp.syncthing_tmp_recoverable(p),
                             "a SHARED lookup error must defer recovery, not treat the brief as new")
            self.assertIsNone(disp.finalize_syncthing_tmp(p))
            self.assertTrue(p.exists(), "the temp brief must stay untouched while verification fails")
            self.assertFalse(disp.has_queued_work([]),
                             "an unverifiable temp brief must not fast-poll as queued work")
        self.assertTrue(disp.syncthing_tmp_recoverable(p),
                        "once dispatch history is readable again the brief recovers")
        self.assertEqual(disp.finalize_syncthing_tmp(p), self.q / "fresh-brief.md")
        self.assertFalse(p.exists())

    def test_brief_read_error_defers_recovery(self):
        self.job_dir("20261226-120000-old-name", brief="title: other\n")
        p = self.drop_tmp("~syncthing~fresh-brief.md.tmp")
        orig_read = Path.read_bytes

        def flaky_read(self_path):
            if self_path.name == "brief.md":
                raise PermissionError("sharing violation")
            return orig_read(self_path)

        with mock.patch.object(Path, "read_bytes", flaky_read):
            self.assertFalse(disp.syncthing_tmp_recoverable(p),
                             "an unreadable SHARED brief.md must defer recovery")
            self.assertIsNone(disp.finalize_syncthing_tmp(p))
            self.assertTrue(p.exists(), "the temp brief must stay untouched while verification fails")
        self.assertTrue(disp.syncthing_tmp_recoverable(p))
        self.assertEqual(disp.finalize_syncthing_tmp(p), self.q / "fresh-brief.md")

    def test_brief_already_dispatched_raises_on_lookup_error(self):
        p = self.drop_tmp("~syncthing~fresh-brief.md.tmp")
        with mock.patch.object(Path, "iterdir", side_effect=PermissionError("sharing violation")):
            with self.assertRaises(disp._DispatchHistoryUnavailable):
                disp._brief_already_dispatched(p, BRIEF)

    def test_dispatch_path_queued_brief_files_defers_on_lookup_error(self):
        p = self.drop_tmp("~syncthing~fresh-brief.md.tmp")
        with mock.patch.object(Path, "iterdir", side_effect=PermissionError("sharing violation")):
            self.assertEqual(disp.queued_brief_files(), [],
                             "the dispatch path must not raise or recover while SHARED is unreadable")
            self.assertTrue(p.exists(), "the temp brief must stay untouched while verification fails")
        self.assertEqual(disp.queued_brief_files(), [self.q / "fresh-brief.md"],
                         "once dispatch history is readable again the dispatch path recovers the brief")
        self.assertFalse(p.exists())

    def test_unrelated_job_still_recovers(self):
        self.job_dir("20261226-120000-other-job", brief="title: other\n")
        p = self.drop_tmp("~syncthing~fresh-brief.md.tmp")
        self.assertTrue(disp.syncthing_tmp_recoverable(p))
        self.assertEqual(disp.finalize_syncthing_tmp(p), self.q / "fresh-brief.md")


if __name__ == "__main__":
    unittest.main(verbosity=2)
