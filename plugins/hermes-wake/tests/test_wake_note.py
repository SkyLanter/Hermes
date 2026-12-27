"""Tests for the staged hermes-wake Obsidian note module (wake_note.py).

Run from the job folder:
    python -m unittest discover -s tests -p "test_wake_note.py" -v
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import time
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import wake_note as wn  # noqa: E402

PACIFIC = timezone(timedelta(hours=-8))
T0 = datetime(2026, 12, 25, 20, 15, 0, tzinfo=PACIFIC)
TODAY = date(2026, 12, 25)


def sample_note() -> wn.WakeNote:
    note = wn.new_note(T0)
    note.session_id = "s-123"
    wn.add_todo(
        note,
        wn.Todo(id="t-001", title="Ship wake plugin staged", priority="P1", boss_set=True,
                 boss_priority_raw="today", due="2026-12-25", status="open"),
        wn.TaskDetail(id="t-001", goal="finish staged wake plugin note module",
                      where="C:/AI/jobs-local/job/", steps=["review contract", "run tests"],
                      done_when="result.md with Verdict PASS", links=["WAKE-PLUGIN-CONTRACT.md"],
                      guardrails=["do not edit SOUL.md"], updated=wn.fmt_stamp(T0)),
    )
    wn.add_todo(
        note,
        wn.Todo(id="t-002", title="Tidy router notes", priority="none", boss_set=False,
                 due="none", status="open"),
        wn.TaskDetail(id="t-002", goal="tidy router notes next week", where="vault 06-SYSTEM",
                      steps=["read Router.md"], done_when="notes match live router",
                      links=["Router.md"], guardrails=["no router config edits"],
                      updated=wn.fmt_stamp(T0)),
    )
    wn.add_background_item(
        note,
        wn.BackgroundItem(id="bg-001", date="2026-12-25", kind="fyi",
                          text="watcher cron healthy", source="JOBS.md", expires="2026-12-28"),
    )
    wn.append_session_note(
        note, "2026-12-25 19:40 PT (session s-123)",
        ["- did: read api", "- open: tests", "- next: write contract"],
    )
    return note


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="wake-note-test-"))
        self.note_path = self.tmp / "HERMES-WAKE.md"
        self.lock_path = self.tmp / "note.lock"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def save_sample(self, **kw):
        res = wn.save_note(self.note_path, sample_note(), now=T0, lock_path=self.lock_path,
                           today=TODAY, **kw)
        self.assertTrue(res.ok)
        return res


class TestRoundTrip(Base):
    def test_round_trip_all_four_sections(self):
        res = self.save_sample()
        self.assertEqual(res.updated, "2026-12-25T20:15:00-08:00")
        text = self.note_path.read_text(encoding="utf-8")
        for title in wn.SECTION_TITLES:
            self.assertIn(f"## {title}", text)
        order = [text.index(f"## {t}") for t in wn.SECTION_TITLES]
        self.assertEqual(order, sorted(order))
        self.assertIn("schema: hermes-wake/1", text)

        got = wn.load_note(self.note_path, now=T0, today=TODAY)
        self.assertEqual(got.status, "ok")
        note = got.note
        self.assertEqual([t.id for t in note.todos], ["t-001", "t-002"])
        self.assertEqual(note.todos[0].priority, "P1")
        self.assertTrue(note.todos[0].boss_set)
        self.assertEqual(note.todos[0].boss_priority_raw, "today")
        self.assertEqual(note.todos[0].title, "Ship wake plugin staged")
        self.assertEqual(note.todos[1].priority, "none")
        self.assertFalse(note.todos[1].boss_set)
        self.assertEqual([d.id for d in note.details], ["t-001", "t-002"])
        self.assertEqual(note.details[0].steps, ["review contract", "run tests"])
        self.assertEqual(note.details[0].guardrails, ["do not edit SOUL.md"])
        self.assertEqual(note.background[0].kind, "fyi")
        self.assertEqual(note.background[0].text, "watcher cron healthy")
        self.assertEqual(note.background[0].expires, "2026-12-28")
        self.assertEqual(note.session_notes[0].heading, "2026-12-25 19:40 PT (session s-123)")
        self.assertEqual(note.session_notes[0].body[0], "- did: read api")
        self.assertEqual(note.session_id, "s-123")
        # render -> parse -> render is stable
        self.assertEqual(wn.render_note(wn.parse_note(wn.render_note(note), today=TODAY)),
                         wn.render_note(note))

    def test_pipe_in_value_is_sanitized_and_round_trips(self):
        note = wn.new_note(T0)
        t = wn.Todo(id="t-009", title="a | due: 2030-01-01 merged", priority="none")
        wn.add_todo(note, t, wn.TaskDetail(id="t-009", goal="g", updated=wn.fmt_stamp(T0)))
        wn.save_note(self.note_path, note, now=T0, today=TODAY)
        got = wn.load_note(self.note_path, now=T0, today=TODAY)
        self.assertEqual(got.status, "ok")
        self.assertEqual(got.note.todos[0].due, "none")
        self.assertEqual(got.note.todos[0].title, "a / due: 2030-01-01 merged")

    def test_crlf_and_bom_accepted(self):
        self.save_sample()
        raw = self.note_path.read_bytes()
        crlf = b"\xef\xbb\xbf" + raw.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
        self.note_path.write_bytes(crlf)
        got = wn.load_note(self.note_path, now=T0, today=TODAY)
        self.assertEqual(got.status, "ok")
        self.assertEqual(len(got.note.todos), 2)

    def test_alias_headings_accepted(self):
        text = wn.render_note(sample_note())
        for old, new in (("Priority Todos", "Priorities"), ("Task Details", "Tasks"),
                         ("Background Info", "Background and quality of life"),
                         ("Last Session Notes", "Notes from last session")):
            text = text.replace(f"## {old}", f"## {new}")
        note = wn.parse_note(text, today=TODAY)
        self.assertEqual(len(note.todos), 2)

    def test_hash_ignores_stamp_and_order(self):
        a = sample_note()
        b = sample_note()
        b.updated = "2026-12-26T00:00:00-08:00"
        b.todos.reverse()
        self.assertEqual(wn.note_hash(a), wn.note_hash(b))
        b.todos[0].title = "changed title"
        self.assertNotEqual(wn.note_hash(a), wn.note_hash(b))


class TestRecoveryMissing(Base):
    def test_missing_note_rebuilt_clean(self):
        got = wn.load_note(self.note_path, now=T0, today=TODAY)
        self.assertEqual(got.status, "rebuilt_missing")
        self.assertTrue(self.note_path.exists())
        text = self.note_path.read_text(encoding="utf-8")
        for title in wn.SECTION_TITLES:
            self.assertIn(f"## {title}", text)
        self.assertEqual(got.note.todos, [])
        again = wn.load_note(self.note_path, now=T0, today=TODAY)
        self.assertEqual(again.status, "ok")

    def test_missing_strict_raises(self):
        with self.assertRaises(wn.NoteSchemaError):
            wn.load_note(self.note_path, now=T0, today=TODAY, recover=False)


class TestRecoveryCorrupt(Base):
    def _assert_corrupt_rebuilt(self, payload: bytes, expect_backup: bool = True):
        self.note_path.write_bytes(payload)
        got = wn.load_note(self.note_path, now=T0, today=TODAY)
        self.assertEqual(got.status, "rebuilt_corrupt")
        if expect_backup:
            self.assertIsNotNone(got.backup_path)
            self.assertTrue(Path(got.backup_path).exists())
            self.assertEqual(Path(got.backup_path).read_bytes(), payload)
        text = self.note_path.read_text(encoding="utf-8")
        for title in wn.SECTION_TITLES:
            self.assertIn(f"## {title}", text)
        again = wn.load_note(self.note_path, now=T0, today=TODAY)
        self.assertEqual(again.status, "ok")
        return got

    def test_garbage_text(self):
        got = self._assert_corrupt_rebuilt(b"totally not a note {{{ garbage\n")
        self.assertTrue(any("rebuilt corrupt note" in w for w in got.warnings))

    def test_empty_file(self):
        self._assert_corrupt_rebuilt(b"")

    def test_invalid_utf8_binary(self):
        self._assert_corrupt_rebuilt(b"\xff\xfe\x00\x81\x00 not utf8")

    def test_missing_frontmatter(self):
        text = wn.render_note(sample_note())
        self._assert_corrupt_rebuilt(text.split("---\n", 2)[2].encode("utf-8"))

    def test_wrong_schema_version(self):
        text = wn.render_note(sample_note()).replace("hermes-wake/1", "hermes-wake/99")
        self._assert_corrupt_rebuilt(text.encode("utf-8"))

    def test_missing_each_section(self):
        base = wn.render_note(sample_note())
        cut_points = {
            "Priority Todos": ("## Priority Todos", "## Task Details"),
            "Task Details": ("## Task Details", "## Background Info"),
            "Background Info": ("## Background Info", "## Last Session Notes"),
            "Last Session Notes": ("## Last Session Notes", None),
        }
        for name, (start, end) in cut_points.items():
            if end:
                s = base.index(start)
                e = base.index(end)
                broken = base[:s] + base[e:]
            else:
                broken = base[:base.index(start)]
            with self.subTest(section=name):
                with self.assertRaises(wn.NoteSchemaError) as cm:
                    wn.parse_note(broken, today=TODAY)
                self.assertIn(name, str(cm.exception))
                self._assert_corrupt_rebuilt(broken.encode("utf-8"))

    def test_todo_without_details(self):
        text = wn.render_note(sample_note())
        # drop the t-002 detail block
        s = text.index("### t-002")
        e = text.index("## Background Info")
        broken = text[:s] + text[e:]
        with self.assertRaises(wn.NoteSchemaError) as cm:
            wn.parse_note(broken, today=TODAY)
        self.assertIn("no Task Details block", str(cm.exception))
        self._assert_corrupt_rebuilt(broken.encode("utf-8"))

    def test_bad_priority_value(self):
        text = wn.render_note(sample_note()).replace("priority: P1", "priority: P9")
        with self.assertRaises(wn.NoteSchemaError):
            wn.parse_note(text, today=TODAY)
        self._assert_corrupt_rebuilt(text.encode("utf-8"))

    def test_priority_without_boss_set(self):
        text = wn.render_note(sample_note()).replace("boss_set: true", "boss_set: false")
        with self.assertRaises(wn.NoteSchemaError) as cm:
            wn.parse_note(text, today=TODAY)
        self.assertIn("boss_set is false", str(cm.exception))
        self._assert_corrupt_rebuilt(text.encode("utf-8"))

    def test_boss_set_without_raw_word(self):
        text = wn.render_note(sample_note()).replace(" | boss_priority_raw: today", "")
        with self.assertRaises(wn.NoteSchemaError):
            wn.parse_note(text, today=TODAY)

    def test_checkbox_status_disagree(self):
        text = wn.render_note(sample_note()).replace("- [ ] id: t-001", "- [x] id: t-001")
        with self.assertRaises(wn.NoteSchemaError):
            wn.parse_note(text, today=TODAY)

    def test_stray_body_text(self):
        broken = wn.render_note(sample_note()).replace("## Priority Todos", "junk line\n## Priority Todos")
        with self.assertRaises(wn.NoteSchemaError):
            wn.parse_note(broken, today=TODAY)

    def test_archived_detail_without_todo(self):
        note = sample_note()
        det = wn.TaskDetail(id="t-900", goal="", archived=True, updated=wn.fmt_stamp(T0))
        note.details.append(det)
        text = wn.render_note(note)
        parsed = wn.parse_note(text, today=TODAY)
        self.assertTrue(any(d.id == "t-900" and d.archived for d in parsed.details))
        # same detail without archived flag is invalid
        note.details[-1] = wn.TaskDetail(id="t-900", goal="x", archived=False,
                                         updated=wn.fmt_stamp(T0))
        with self.assertRaises(wn.NoteSchemaError):
            wn.parse_note(wn.render_note(note), today=TODAY)


class TestOrderAndPrune(Base):
    def test_sort_order(self):
        note = wn.new_note(T0)
        specs = [
            ("t-001", "P1", True, "open", "2026-12-30"),
            ("t-002", "P0", True, "open", "2026-12-30"),
            ("t-003", "none", False, "open", "none"),
            ("t-004", "P1", True, "done", "2026-12-25"),
            ("t-005", "P1", True, "open", "2026-12-26"),
            ("t-006", "P1", True, "open", "2026-12-26"),
        ]
        for tid, prio, boss, status, due in specs:
            wn.add_todo(
                note,
                wn.Todo(id=tid, title=tid, priority=prio, boss_set=boss,
                        boss_priority_raw="today" if boss else "", due=due, status=status,
                        done_at="2026-12-24" if status == "done" else ""),
                wn.TaskDetail(id=tid, goal="g", updated=wn.fmt_stamp(T0)),
            )
        res = wn.save_note(self.note_path, note, now=T0, today=TODAY)
        self.assertTrue(res.ok)
        got = wn.load_note(self.note_path, now=T0, today=TODAY).note
        self.assertEqual([t.id for t in got.todos],
                         ["t-002", "t-005", "t-006", "t-001", "t-004", "t-003"])

    def test_prune_done_expired_bg_and_old_sessions(self):
        note = wn.new_note(T0)
        old_done = wn.Todo(id="t-001", title="old done", status="done", done_at="2026-12-10")
        recent_done = wn.Todo(id="t-002", title="recent done", status="done", done_at="2026-12-24")
        for t in (old_done, recent_done):
            wn.add_todo(note, t, wn.TaskDetail(id=t.id, goal="g", updated=wn.fmt_stamp(T0)))
        wn.add_background_item(note, wn.BackgroundItem(id="bg-001", date="2026-12-01", kind="fact",
                                                       text="expired", expires="2026-12-24"))
        wn.add_background_item(note, wn.BackgroundItem(id="bg-002", date="2026-12-01", kind="fact",
                                                       text="expires today", expires="2026-12-25"))
        wn.add_background_item(note, wn.BackgroundItem(id="bg-003", date="2026-12-01", kind="fact",
                                                       text="no expiry", expires="none"))
        for i in range(1, 5):
            wn.append_session_note(note, f"2026-12-2{i} 10:00 PT (session s-{i})", [f"- next: n{i}"],
                                   keep=10)
        res = wn.save_note(self.note_path, note, now=T0, today=TODAY)
        self.assertTrue(res.ok)
        self.assertEqual(res.pruned_todos, 1)
        self.assertEqual(res.pruned_background, 1)
        self.assertEqual(res.pruned_sessions, 1)
        got = wn.load_note(self.note_path, now=T0, today=TODAY).note
        self.assertEqual([t.id for t in got.todos], ["t-002"])
        self.assertEqual([d.id for d in got.details], ["t-002"])
        self.assertEqual([b.id for b in got.background], ["bg-002", "bg-003"])
        self.assertEqual([s.heading for s in got.session_notes],
                         ["2026-12-22 10:00 PT (session s-2)",
                          "2026-12-23 10:00 PT (session s-3)",
                          "2026-12-24 10:00 PT (session s-4)"])

    def test_secret_background_item_dropped_on_write(self):
        note = sample_note()
        note.background.append(wn.BackgroundItem(id="bg-777", date="2026-12-25", kind="fact",
                                                 text="api_key=ABCDEFGH12345678", expires="none"))
        res = wn.save_note(self.note_path, note, now=T0, today=TODAY)
        self.assertTrue(res.ok)
        self.assertTrue(any("secret" in w for w in res.warnings))
        got = wn.load_note(self.note_path, now=T0, today=TODAY).note
        self.assertNotIn("bg-777", [b.id for b in got.background])


class TestHelpers(Base):
    def test_record_boss_priority_and_set_priority_rule(self):
        t = wn.Todo(id="t-050", title="x")
        with self.assertRaises(ValueError):
            wn.set_priority(t, "P1")
        wn.set_priority(t, "none")
        wn.record_boss_priority(t, "today", "P1")
        self.assertTrue(t.boss_set)
        self.assertEqual(t.boss_priority_raw, "today")
        self.assertEqual(t.priority, "P1")
        with self.assertRaises(ValueError):
            wn.record_boss_priority(t, "", "P1")
        with self.assertRaises(ValueError):
            wn.record_boss_priority(t, "soon", "P7")

    def test_mark_done_and_append_wake_note(self):
        note = sample_note()
        t = wn.find_todo(note, "t-001")
        wn.mark_done(t, TODAY)
        self.assertEqual(t.status, "done")
        self.assertEqual(t.done_at, "2026-12-25")
        wn.append_wake_note(note, T0, did=["checked results"], open_items=["tests"],
                            next_step="write result.md")
        last = note.session_notes[-1]
        self.assertEqual(last.heading, "2026-12-25 20:15 PT (wake)")
        self.assertEqual(last.body[0], "- did: checked results")
        self.assertEqual(last.body[-1], "- next: write result.md")
        wn.save_note(self.note_path, note, now=T0, today=TODAY)
        got = wn.load_note(self.note_path, now=T0, today=TODAY).note
        self.assertEqual(got.todos[0].status, "done")
        self.assertTrue(wn.render_note(got).split("## Priority Todos")[1].lstrip().startswith("- [x]"))

    def test_add_background_rejects_secret(self):
        note = sample_note()
        with self.assertRaises(ValueError):
            wn.add_background_item(note, wn.BackgroundItem(id="bg-900", date="2026-12-25",
                                                           kind="fact", text="" + "sk-" + "abcdefghijklmnopqrstuvwx"))
        with self.assertRaises(ValueError):
            wn.add_background_item(note, wn.BackgroundItem(id="bg-901", date="2026-12-25",
                                                           kind="bogus", text="ok"))

    def test_add_todo_requires_matching_detail(self):
        note = wn.new_note(T0)
        with self.assertRaises(ValueError):
            wn.add_todo(note, wn.Todo(id="t-001", title="x"), wn.TaskDetail(id="t-002", goal="g"))
        with self.assertRaises(ValueError):
            wn.add_todo(note, wn.Todo(id="t-001", title="x"), wn.TaskDetail(id="t-001", goal=""))


class TestWriteSafety(Base):
    def test_lock_held_skips_write(self):
        self.save_sample()
        before = self.note_path.read_bytes()
        changed = sample_note()
        changed.todos[0].title = "SHOULD NOT LAND"
        self.lock_path.write_text("pid=999 at=now\n")
        res = wn.save_note(self.note_path, changed, now=T0, lock_path=self.lock_path, today=TODAY)
        self.assertFalse(res.ok)
        self.assertEqual(res.reason, "locked")
        self.assertEqual(self.note_path.read_bytes(), before)

    def test_stale_lock_is_recovered(self):
        self.save_sample()
        self.lock_path.write_text("pid=999\n")
        old = time.time() - 1000
        os.utime(self.lock_path, (old, old))
        res = wn.save_note(self.note_path, sample_note(), now=T0, lock_path=self.lock_path,
                           today=TODAY)
        self.assertTrue(res.ok)
        self.assertFalse(self.lock_path.exists())

    def test_no_tmp_files_left(self):
        self.save_sample()
        names = [p.name for p in self.tmp.iterdir()]
        self.assertFalse([n for n in names if ".tmp-" in n], names)
        self.assertFalse(self.lock_path.exists())

    def test_locked_paths_refused(self):
        for name in ("SOUL.md", "orchestrator_brain.py"):
            target = self.tmp / name
            with self.assertRaises(wn.NoteSchemaError):
                wn.save_note(target, sample_note(), now=T0, today=TODAY)
            self.assertFalse(target.exists())
            with self.assertRaises(wn.NoteSchemaError):
                wn.load_note(target, now=T0, today=TODAY)


class TestEdgeCases(Base):
    def test_naive_now_is_read_in_given_tz(self):
        note = wn.new_note(datetime(2026, 12, 25, 20, 15, 0))
        self.assertEqual(note.updated, "2026-12-25T20:15:00-08:00")

    def test_other_tz_is_supported(self):
        utc = timezone.utc
        note = wn.new_note(datetime(2026, 12, 26, 4, 15, 0, tzinfo=utc), tz=utc)
        self.assertEqual(note.updated, "2026-12-26T04:15:00+00:00")

    def test_backup_collision_keeps_both_originals(self):
        self.note_path.write_bytes(b"first garbage")
        r1 = wn.load_note(self.note_path, now=T0, today=TODAY)
        self.note_path.write_bytes(b"second garbage")
        r2 = wn.load_note(self.note_path, now=T0, today=TODAY)
        self.assertNotEqual(r1.backup_path, r2.backup_path)
        self.assertEqual(Path(r1.backup_path).read_bytes(), b"first garbage")
        self.assertEqual(Path(r2.backup_path).read_bytes(), b"second garbage")

    def test_strict_corrupt_raises_without_rewrite(self):
        payload = b"garbage not a note"
        self.note_path.write_bytes(payload)
        with self.assertRaises(wn.NoteSchemaError):
            wn.load_note(self.note_path, now=T0, today=TODAY, recover=False)
        self.assertEqual(self.note_path.read_bytes(), payload)
        self.assertFalse([p for p in self.tmp.iterdir() if ".bak" in p.name])

    def test_write_heals_todo_without_detail_with_warning(self):
        note = wn.new_note(T0)
        note.todos.append(wn.Todo(id="t-700", title="bare todo", priority="none"))
        res = wn.save_note(self.note_path, note, now=T0, today=TODAY)
        self.assertTrue(res.ok)
        self.assertTrue(any("missing detail" in w for w in res.warnings))
        got = wn.load_note(self.note_path, now=T0, today=TODAY)
        self.assertEqual(got.status, "ok")
        self.assertEqual(got.note.details[0].goal, "bare todo")

    def test_contract_aliases_exist(self):
        self.assertIs(wn.read_note, wn.load_note)
        self.assertIs(wn.write_note, wn.save_note)

    def test_section_headings_case_insensitive(self):
        text = wn.render_note(sample_note()).replace("## Task Details", "## task details")
        note = wn.parse_note(text, today=TODAY)
        self.assertEqual(len(note.details), 2)

    def test_invalid_programmatic_note_raises_clear_error(self):
        note = wn.new_note(T0)
        note.todos.append(wn.Todo(id="bad id!", title="x", priority="none"))
        note.details.append(wn.TaskDetail(id="bad id!", goal="g", updated=wn.fmt_stamp(T0)))
        with self.assertRaises(wn.NoteSchemaError) as cm:
            wn.save_note(self.note_path, note, now=T0, today=TODAY)
        self.assertIn("failed validation before write", str(cm.exception))
        self.assertFalse(self.note_path.exists())

    def test_empty_session_heading_is_healed(self):
        note = sample_note()
        note.session_notes.append(wn.SessionNote(heading="", body=["- next: x"]))
        res = wn.save_note(self.note_path, note, now=T0, today=TODAY)
        self.assertTrue(res.ok)
        got = wn.load_note(self.note_path, now=T0, today=TODAY).note
        self.assertEqual(got.session_notes[-1].heading, "(session note)")

    def test_session_body_with_heading_markers_round_trips(self):
        note = sample_note()
        note.session_notes.append(wn.SessionNote(
            heading="2026-12-25 20:00 PT (session s-9)",
            body=["## sneaky heading", "### sneaky h3", "normal line", "", ""]))
        res = wn.save_note(self.note_path, note, now=T0, today=TODAY)
        self.assertTrue(res.ok)
        got = wn.load_note(self.note_path, now=T0, today=TODAY)
        self.assertEqual(got.status, "ok")
        last = got.note.session_notes[-1]
        self.assertEqual(last.heading, "2026-12-25 20:00 PT (session s-9)")
        self.assertEqual(last.body, [" ## sneaky heading", " ### sneaky h3", "normal line"])
        self.assertEqual(len(got.note.session_notes), 2)

    def test_no_host_paths_in_module(self):
        source = (ROOT / "wake_note.py").read_text(encoding="utf-8")
        for bad in ("C:/", "C:\\", "Users/", "NUC", "skyla"):
            self.assertNotIn(bad, source)


    def test_repeated_merge_corrupt_load_reuses_one_backup(self):
        # Opus 5.6 review: repeated loads of the same corrupt bytes leave one backup, not one per load.
        self.note_path.write_bytes(b"not a valid note {{{ \xff\xfe")
        r1 = wn.load_note(self.note_path, now=T0, merge=True)
        r2 = wn.load_note(self.note_path, now=T0, merge=True)
        self.assertEqual(r1.status, "corrupt")
        self.assertEqual(r1.backup_path, r2.backup_path)
        self.assertEqual(len(list(self.note_path.parent.glob(self.note_path.name + ".corrupt-*.bak"))), 1)

    def test_merge_notes_never_overwrites_newer_schema_disk_text_with_old_raw(self):
        # Opus 5.6 review: a free-text note loaded earlier must not replace schema-valid disk edits.
        base = sample_note()
        wn.add_todo(
            base,
            wn.Todo(id="t-900", title="new disk todo", priority="P1", boss_set=True,
                    boss_priority_raw="today", due="2026-12-25", status="open"),
            wn.TaskDetail(id="t-900", goal="keep the newer disk edit", updated=wn.fmt_stamp(T0)),
        )
        base = wn.parse_note(wn.render_note(base), today=TODAY)
        old_free_text = """## Priority Todos
- [ ] t-001 old free text todo

## Task Details
### t-001 old free text

## Background Info
- bg-1 old free text bg

## Last Session Notes
"""
        add, merged = wn.merge_parse(old_free_text, updated=wn.fmt_stamp(T0), today=TODAY)
        self.assertTrue(merged)
        out = wn.merge_notes(base, add)
        rendered = wn.render_sections(out)
        self.assertIn("t-900", rendered)
        self.assertIn("keep the newer disk edit", rendered)
        self.assertNotIn("old free text", rendered)


class TestQuietTimerMerge(Base):
    def test_quiet_timer_ticks_do_not_duplicate_last_session_note(self):
        # DeepSeek 1214 review on rebased head: two quiet timer ticks in a row must coalesce into
        # one trailing "(timer)" session note, not append a fresh duplicate on every tick.
        self.save_sample()
        import wake_engine as we
        adapter = we.WakeNoteAdapter(wn, str(self.note_path), -8)
        ts = T0.timestamp()
        note, status, raw, warnings = adapter.read(ts)
        self.assertIsNotNone(note)
        ok, why = adapter.record_wake(note, ts + 60, "timer", [], checked=1, quiet=True)
        self.assertTrue(ok, why)
        note2, _, _, _ = adapter.read(ts + 60)
        timers = [x for x in note2.session_notes if str(x.heading).strip().endswith("(timer)")]
        self.assertEqual(len(timers), 1)
        ok, why = adapter.record_wake(note2, ts + 120, "timer", [], checked=2, quiet=True)
        self.assertTrue(ok, why)
        note3, _, _, _ = adapter.read(ts + 120)
        timers = [x for x in note3.session_notes if str(x.heading).strip().endswith("(timer)")]
        self.assertEqual(len(timers), 1, "quiet ticks must keep exactly one timer note")
        self.assertEqual(sum(1 for line in timers[0].body if "checked 1 signals" in line), 1)
        self.assertEqual(sum(1 for line in timers[0].body if "checked 2 signals" in line), 1)

if __name__ == "__main__":
    unittest.main(verbosity=2)
