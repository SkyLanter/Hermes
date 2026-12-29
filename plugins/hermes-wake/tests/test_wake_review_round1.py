"""Tests for fix round 1: raw+structured render, lock across read+write, blank refusal,
duplicate job ids, last-match progress.md, new blocked jobdir wake."""
import json, sys, tempfile, unittest
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import wake_note as WN
import wake_signals as WS
import wake_engine as E


class TestRenderRawAndStructured(unittest.TestCase):
    def test_raw_and_structured_both_render(self):
        note = WN.WakeNote(updated="2026-12-28 12:00 PT")
        note.raw_sections["Priority Todos"] = ["free text todo line"]
        note.todos.append(WN.Todo(id="T-1", title="structured todo"))
        body = WN.render_sections(note)
        self.assertIn("free text todo line", body)
        self.assertIn("T-1", body)
        self.assertIn("structured todo", body)


class TestSaveNoteMergingLockAndBlank(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.d = Path(self.t.name)
        self.note_path = self.d / "WAKE.md"
        self.lock_path = self.d / "WAKE.lock"

    def tearDown(self):
        self.t.cleanup()

    def test_blank_existing_file_refused_untouched(self):
        self.note_path.write_bytes(b"   \n")
        note = WN.WakeNote(updated="2026-12-28 12:00 PT")
        res = WN.save_note_merging(self.note_path, note, lock_path=self.lock_path)
        self.assertFalse(res.ok)
        self.assertIn("blank", res.reason)
        self.assertEqual(self.note_path.read_bytes(), b"   \n")

    def test_lock_held_blocks_write(self):
        self.note_path.write_text("## Priority Todos\nkeep me\n", encoding="utf-8")
        before = self.note_path.read_bytes()
        self.lock_path.write_text("other", encoding="utf-8")
        note = WN.WakeNote(updated="2026-12-28 12:00 PT")
        res = WN.save_note_merging(self.note_path, note, lock_path=self.lock_path)
        self.assertFalse(res.ok)
        self.assertEqual(res.reason, "locked")
        self.assertEqual(self.note_path.read_bytes(), before)


class TestDuplicateJobIds(unittest.TestCase):
    def test_duplicate_ids_separate_keys(self):
        text = "## W-9: first\nstate: running\n\n## W-9: second\nstate: blocked\n"
        st = WS.job_states(text)
        self.assertIn("W-9", st)
        self.assertIn("W-9#2", st)
        self.assertEqual(st["W-9"]["state"], "running")
        self.assertEqual(st["W-9#2"]["state"], "blocked")


class TestLastMatchProgress(unittest.TestCase):
    def test_snapshot_last_match(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            jd = d / "jobs" / "W-1"
            jd.mkdir(parents=True)
            (jd / "status.json").write_text(json.dumps({"id": "W-1"}), encoding="utf-8")
            (jd / "progress.md").write_text(
                "state: running\nLoops: 1/4\nstate: blocked\nLoops: 2/4\n", encoding="utf-8")
            cfg = {"jobs_dir": str(d / "jobs"), "results": str(d / "none.md"),
                   "jobs_md": str(d / "none2.md"), "fleet_md": str(d / "none3.md")}
            snap = E.builtin_snapshot(cfg)
            rw = snap.get("resultwatch", {})
            self.assertEqual(rw.get("jobdir:W-1:state_md"), "blocked")
            self.assertEqual(rw.get("jobdir:W-1:progress_md"), "2/4")


class TestNewBlockedJobdirWakes(unittest.TestCase):
    def test_new_blocked_jobdir_wakes(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            jd = d / "jobs"
            jd.mkdir()
            src = E.FileNudgeSource(str(d / "inbox"), str(d / "results.md"), str(jd))
            src.prime()
            self.assertEqual(src.poll(), [])
            j = jd / "W-new"
            j.mkdir()
            (j / "status.json").write_text(json.dumps({"id": "W-new", "state": "blocked"}), encoding="utf-8")
            ev = src.poll()
            self.assertTrue(any(e["kind"] == "jobdir_state" and "blocked" in e["detail"] for e in ev), ev)

    def test_jobdir_progress_md_last_match_change_wakes(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            jd = d / "jobs"
            j = jd / "W-1"
            j.mkdir(parents=True)
            (j / "status.json").write_text(json.dumps({"id": "W-1"}), encoding="utf-8")
            (j / "progress.md").write_text("state: running\nLoops: 1/4\n", encoding="utf-8")
            src = E.FileNudgeSource(str(d / "inbox"), str(d / "results.md"), str(jd))
            src.prime()
            (j / "progress.md").write_text("state: running\nLoops: 1/4\nstate: blocked\nLoops: 2/4\n", encoding="utf-8")
            ev = src.poll()
            self.assertTrue(any(e["kind"] == "jobdir_state" for e in ev), ev)


if __name__ == "__main__":
    unittest.main()
