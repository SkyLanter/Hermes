#!/usr/bin/env python3
"""Hand written and legacy wake note todos are readable by the wake engine.

Bug: a note in the older/hand written form (updated_by: hermes, todo lines like
'- [ ] t-001 [P1] [boss:today] title (due 2026-12-26)' or '- [ ] P1: title', and
'### t-001 title' detail blocks) failed strict parse_note, so merge_parse kept only raw text and
WakeNote.todos was empty. The wake engine therefore never saw Boss priorities, due dates or open
items from those notes (quiet-hour due-item exemptions and next-todo actions missed them).

Strict parse_note behaviour is unchanged; only the lenient merge_parse path gains the view.

Run from the repo root:
    python -m unittest discover -s plugins/hermes-wake/tests -p "test_wake_note_legacy_todos.py" -v
"""
import sys
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import wake_note as WN  # noqa: E402

TODAY = date(2026, 12, 26)
PACIFIC = timezone(timedelta(hours=-8))
T0 = datetime(2026, 12, 26, 9, 0, 0, tzinfo=PACIFIC)

FRONT = "---\nschema: hermes-wake/1\nupdated: 2026-12-26 09:00:00 PT\nupdated_by: hermes\nsession_id: null\n---\n\n"

LEGACY_PLUGIN_NOTE = FRONT + """## Priority Todos
- [ ] t-001 [P1] [boss:today] check wake plugin (due 2026-12-26)
- [ ] t-002 [P2] keep sections

## Task Details
### t-001 check wake plugin
- goal: stage the plugin
- steps: run tests
- done_when: tests pass

### t-002 keep sections
- goal: never wipe sections

## Background Info
- bg-001 2026-12-26 fyi watcher cron healthy

## Last Session Notes
### 2026-12-26 08:40 PT (session s-1)
- did: read contract
"""

HAND_NOTE = FRONT + """## Priority Todos
- [ ] P1: ship the wake fix
- [x] P2: write the report
- [ ] call Boss about the PR

## Task Details
(none)

## Background Info
(none)

## Last Session Notes
(none)
"""


class LegacyTodosTest(unittest.TestCase):
    def test_strict_parse_still_rejects_legacy_form(self):
        with self.assertRaises(WN.NoteSchemaError):
            WN.parse_note(LEGACY_PLUGIN_NOTE, today=TODAY)

    def test_legacy_plugin_form_todos_and_details(self):
        note, merged = WN.merge_parse(LEGACY_PLUGIN_NOTE, updated=WN.fmt_stamp(T0), today=TODAY)
        self.assertTrue(merged)
        todos = {t.id: t for t in note.todos}
        self.assertEqual(sorted(todos), ["t-001", "t-002"])
        a, b = todos["t-001"], todos["t-002"]
        self.assertEqual((a.priority, a.boss_set, a.boss_priority_raw, a.due, a.status),
                         ("P1", True, "today", "2026-12-26", "open"))
        self.assertEqual(a.title, "check wake plugin")
        self.assertEqual((b.priority, b.due), ("P2", "none"))
        det = {d.id: d for d in note.details}
        self.assertEqual(det["t-001"].goal, "stage the plugin")
        self.assertIn("run tests", det["t-001"].steps)
        self.assertEqual(det["t-001"].done_when, "tests pass")
        self.assertEqual(det["t-002"].goal, "never wipe sections")

    def test_hand_written_form_todos(self):
        note, merged = WN.merge_parse(HAND_NOTE, updated=WN.fmt_stamp(T0), today=TODAY)
        self.assertTrue(merged)
        by_title = {t.title: t for t in note.todos}
        self.assertEqual(len(note.todos), 3)
        self.assertEqual((by_title["ship the wake fix"].priority, by_title["ship the wake fix"].status), ("P1", "open"))
        self.assertEqual((by_title["write the report"].priority, by_title["write the report"].status), ("P2", "done"))
        plain = by_title["call Boss about the PR"]
        self.assertEqual((plain.priority, plain.boss_set, plain.status), ("none", False, "open"))
        ids = [t.id for t in note.todos]
        self.assertEqual(len(ids), len(set(ids)))
        for t in note.todos:
            self.assertRegex(t.id, r"^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$")
        # every todo has a detail block so a later canonical write stays valid
        self.assertEqual({d.id for d in note.details}, set(ids))

    def test_generated_ids_do_not_collide_with_written_ids(self):
        text = FRONT + """## Priority Todos
- [ ] t-101 real id already used
- [ ] something without an id

## Task Details
(none)

## Background Info
(none)

## Last Session Notes
(none)
"""
        note, _ = WN.merge_parse(text, updated=WN.fmt_stamp(T0), today=TODAY)
        ids = [t.id for t in note.todos]
        self.assertIn("t-101", ids)
        self.assertEqual(len(ids), 2)
        self.assertEqual(len(set(ids)), 2)

    def test_sections_stay_verbatim_after_a_wake_write(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "HERMES-WAKE-NOTE.md"
            p.write_text(LEGACY_PLUGIN_NOTE, encoding="utf-8")
            res = WN.load_note(str(p), now=T0, recover=True, merge=True, today=TODAY)
            self.assertEqual(res.status, "ok")
            self.assertEqual(len(res.note.todos), 2)
            # the canonical note body keeps the hand written lines untouched
            body = WN.render_sections(res.note)
            self.assertIn("- [ ] t-001 [P1] [boss:today] check wake plugin (due 2026-12-26)", body)
            self.assertIn("- [ ] P1: ship the wake fix", WN.render_sections(WN.merge_parse(HAND_NOTE, today=TODAY)[0]))

    def test_canonical_note_is_unchanged(self):
        canon = WN.render_note(WN.new_note(T0))
        note, merged = WN.merge_parse(canon, updated=WN.fmt_stamp(T0), today=TODAY)
        self.assertFalse(merged)


if __name__ == "__main__":
    unittest.main(verbosity=2)
