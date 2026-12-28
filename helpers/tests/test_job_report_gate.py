"""Tests for helpers/job_report_gate.py (plain job reports once, 24h alert dedupe, promise rows).

Run from the repo root:
    python -m unittest discover -s helpers/tests -p "test_job_report_gate.py" -v
"""
from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "helpers"))

import job_report_gate as gate  # noqa: E402

T0 = datetime(2026, 12, 26, 2, 15, 0, tzinfo=gate.PT)


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def make_job(root: Path, name: str, *, done: dict | None, result: str, brief: str = "") -> Path:
    d = root / name
    d.mkdir(parents=True, exist_ok=True)
    if done is not None:
        write(d / "done.json", json.dumps(done, indent=2))
    write(d / "result.md", result)
    if brief:
        write(d / "brief.md", brief)
    return d


BRIEF = "title: demo job\n\n# W-20261226-000000-abcdef\n\nGOAL (overall): make the watcher say things once\n"

PIECE_BRIEF = (
    "title: o-5fdd75094c25-p1s5r1\n\n# W-20261226-000000-abcdef: o-5fdd75094c25-p1s5r1\n\n"
    "GOAL (overall): swarm: do many things at once\n\n"
    "YOUR PIECE: Workflow improvement PR: plain job reports once with dedupe\n"
)


def finished_result(promises_section: str = "") -> str:
    return (
        "# Result: demo\n\nWorker host: NUC2\nVerdict: PASS\n\n"
        "The watcher now sends one plain message per job and stores what it sent in a small state file. "
        "All checks passed.\n\n"
        "Files: C:\\AI\\shared\\jobs\\demo\\result.md and helpers/job_report_gate.py\n\n"
        "## Promises\n"
        + (promises_section or "- none\n")
    )


FAILED_RESULT = (
    "# Result: demo\n\nVerdict: FAIL: the test run broke on import\n\n"
    "The helper crashed before it wrote anything.\n"
)

BLOCKED_RESULT = (
    "# Result: demo\n\nVerdict: FAIL: blocked on missing token\n\n"
    "BLOCKER: the GitHub login is missing on this worker\n"
)


class PlainWordsTest(unittest.TestCase):
    def test_clean_strips_dashes_paths_and_job_ids(self):
        raw = "Job \u2014 finished in C:\\AI\\shared\\jobs\\20261226-022130-o-5fdd75094c25-p1s5r1__a2\\work"
        out = gate.clean_plain(raw)
        self.assertNotIn("\u2014", out)
        self.assertNotIn("C:\\AI", out)
        self.assertNotIn("5fdd75094c25", out)
        self.assertTrue(gate.is_plain(out))

    def test_spaced_hyphen_becomes_comma(self):
        self.assertEqual(gate.clean_plain("one thing - the other thing"), "one thing, the other thing")
        self.assertTrue(gate.is_plain("one thing - the other thing") is False)

    def test_is_plain_rejects_path_and_dash(self):
        self.assertFalse(gate.is_plain("see /c/AI/foo/bar"))
        self.assertFalse(gate.is_plain("done \u2013 ok"))
        self.assertTrue(gate.is_plain("done, ok"))


class ClassifyTest(unittest.TestCase):
    def test_complete_done_is_finished(self):
        self.assertEqual(gate.classify_job({"status": "complete"}, "Verdict: PASS"), gate.STATUS_FINISHED)

    def test_pass_verdict_without_done_is_finished(self):
        self.assertEqual(gate.classify_job(None, "Verdict: PASS\n"), gate.STATUS_FINISHED)

    def test_fail_verdict_is_failed(self):
        self.assertEqual(gate.classify_job({"status": "complete"}, FAILED_RESULT), gate.STATUS_FAILED)

    def test_blocker_line_is_blocked(self):
        self.assertEqual(gate.classify_job({"status": "blocked"}, FAILED_RESULT), gate.STATUS_BLOCKED)
        self.assertEqual(gate.classify_job({"status": "incomplete"}, "nothing"), gate.STATUS_BLOCKED)
        self.assertEqual(gate.classify_job(None, BLOCKED_RESULT), gate.STATUS_BLOCKED)


class SummarizeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_finished_message_is_plain_and_single_line(self):
        job = make_job(self.root, "job-finished", done={"job_id": "job-finished", "status": "complete"},
                       result=finished_result(), brief=BRIEF)
        s = gate.summarize_job(job, now=T0)
        self.assertEqual(s.status, gate.STATUS_FINISHED)
        self.assertIn("Job finished", s.message)
        self.assertIn("make the watcher say things once", s.message)
        self.assertIn("one plain message per job", s.message)
        self.assertTrue(gate.is_plain(s.message), s.message)
        self.assertNotIn("\n", s.message)
        self.assertNotIn("5fdd75094c25", s.message)

    def test_failed_message_names_reason(self):
        job = make_job(self.root, "job-failed", done={"job_id": "job-failed", "status": "complete"},
                       result=FAILED_RESULT, brief=BRIEF)
        s = gate.summarize_job(job, now=T0)
        self.assertEqual(s.status, gate.STATUS_FAILED)
        self.assertIn("Job failed", s.message)
        self.assertIn("broke on import", s.message)
        self.assertTrue(gate.is_plain(s.message), s.message)

    def test_piece_line_wins_over_overall_goal(self):
        job = make_job(self.root, "job-piece", done={"job_id": "job-piece", "status": "complete"},
                       result=finished_result(), brief=PIECE_BRIEF)
        s = gate.summarize_job(job, now=T0)
        self.assertIn("Workflow improvement PR", s.goal)
        self.assertIn("Job finished: Workflow improvement PR", s.message)
        self.assertNotIn("do many things at once", s.message)

    def test_missing_done_json_uses_folder_name_as_job_id(self):
        job = make_job(self.root, "job-nodone", done=None, result=finished_result(), brief=BRIEF)
        s = gate.summarize_job(job, now=T0)
        self.assertEqual(s.job_id, "job-nodone")

    def test_blocked_message_names_blocker_and_boss_need(self):
        job = make_job(self.root, "job-blocked", done={"job_id": "job-blocked", "status": "blocked"},
                       result=BLOCKED_RESULT, brief=BRIEF)
        s = gate.summarize_job(job, now=T0)
        self.assertEqual(s.status, gate.STATUS_BLOCKED)
        self.assertIn("Job blocked", s.message)
        self.assertIn("GitHub login is missing", s.message)
        self.assertTrue(s.needs_boss)
        self.assertTrue(gate.is_plain(s.message), s.message)


class ReportOnceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.state = self.root / "state" / "report-gate.json"
        self.job = make_job(self.root, "job-a", done={"job_id": "job-a", "status": "complete"},
                            result=finished_result(), brief=BRIEF)

    def tearDown(self):
        self.tmp.cleanup()

    def test_first_report_sends_second_is_suppressed(self):
        g = gate.ReportGate(self.state)
        s1, d1 = g.report_job_dir(self.job, now=T0)
        s2, d2 = g.report_job_dir(self.job, now=T0 + timedelta(minutes=5))
        self.assertTrue(d1.send)
        self.assertFalse(d2.send)
        self.assertEqual(d2.reason, "already reported")
        self.assertEqual(s1.message, s2.message)

    def test_report_once_survives_restart(self):
        gate.ReportGate(self.state).report_job_dir(self.job, now=T0)
        g2 = gate.ReportGate(self.state)  # fresh process reads the same file
        _, d = g2.report_job_dir(self.job, now=T0 + timedelta(hours=30))
        self.assertFalse(d.send, "a job is reported once even after the 24h alert window")

    def test_different_jobs_each_send(self):
        job_b = make_job(self.root, "job-b", done={"job_id": "job-b", "status": "complete"},
                         result=finished_result(), brief=BRIEF)
        g = gate.ReportGate(self.state)
        d1 = g.report_job_dir(self.job, now=T0)[1]
        d2 = g.report_job_dir(job_b, now=T0)[1]
        self.assertTrue(d1.send)
        self.assertTrue(d2.send)

    def test_state_file_has_schema_and_job_key(self):
        gate.ReportGate(self.state).report_job_dir(self.job, now=T0)
        raw = json.loads(self.state.read_text(encoding="utf-8"))
        self.assertEqual(raw["schema"], gate.STATE_SCHEMA)
        self.assertIn("job-a", raw["reports"])

    def test_empty_message_and_empty_id_raise(self):
        g = gate.ReportGate(self.state)
        with self.assertRaises(ValueError):
            g.send_job_report("", "finished", "hello", now=T0)
        with self.assertRaises(ValueError):
            g.send_job_report("x", "finished", "   ", now=T0)


class AlertDedupeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name) / "gate.json"

    def tearDown(self):
        self.tmp.cleanup()

    def test_same_key_inside_24h_is_suppressed(self):
        g = gate.ReportGate(self.state)
        d1 = g.send_alert("watcher:overdue-row", "Row J-1 is overdue", now=T0)
        d2 = g.send_alert("watcher:overdue-row", "Row J-1 is overdue", now=T0 + timedelta(hours=23, minutes=59))
        self.assertTrue(d1.send)
        self.assertFalse(d2.send)
        self.assertEqual(d2.reason, "duplicate alert inside 24h")
        self.assertTrue(gate.is_plain(d2.next_allowed) or d2.next_allowed.endswith("-08:00"))

    def test_same_key_after_24h_sends_again(self):
        g = gate.ReportGate(self.state)
        g.send_alert("watcher:overdue-row", "Row J-1 is overdue", now=T0)
        d2 = g.send_alert("watcher:overdue-row", "Row J-1 is overdue", now=T0 + timedelta(hours=24, minutes=1))
        self.assertTrue(d2.send)

    def test_different_key_sends(self):
        g = gate.ReportGate(self.state)
        d1 = g.send_alert("watcher:row-a", "first thing", now=T0)
        d2 = g.send_alert("watcher:row-b", "second thing", now=T0 + timedelta(minutes=1))
        self.assertTrue(d1.send)
        self.assertTrue(d2.send)

    def test_same_words_under_new_key_inside_24h_suppressed(self):
        g = gate.ReportGate(self.state)
        g.send_alert("first-key", "Printer paper is low", now=T0)
        d2 = g.send_alert("second-key", "printer paper is low", now=T0 + timedelta(hours=2))
        self.assertFalse(d2.send)
        self.assertEqual(d2.reason, "same words inside 24h")

    def test_dedupe_survives_restart(self):
        gate.ReportGate(self.state).send_alert("k1", "disk is low", now=T0)
        d = gate.ReportGate(self.state).send_alert("k1", "disk is low", now=T0 + timedelta(hours=1))
        self.assertFalse(d.send)

    def test_check_alert_is_read_only_and_record_alert_marks_sent(self):
        g = gate.ReportGate(self.state)
        first = g.check_alert("wake:k1", "wake message", now=T0)
        self.assertTrue(first.send)
        self.assertFalse(self.state.exists())
        # asking twice changes nothing, still allowed
        self.assertTrue(g.check_alert("wake:k1", "wake message", now=T0 + timedelta(hours=1)).send)
        self.assertFalse(self.state.exists())
        rec = g.record_alert("wake:k1", "wake message", now=T0 + timedelta(hours=2))
        self.assertTrue(rec.send)
        self.assertTrue(self.state.exists())
        # recorded at delivery time (T0+2h): 23h59m from then is suppressed, 24h01m is allowed
        later = T0 + timedelta(hours=25, minutes=59)
        self.assertFalse(g.check_alert("wake:k1", "wake message", now=later).send)
        after = T0 + timedelta(hours=26, minutes=1)
        self.assertTrue(g.check_alert("wake:k1", "wake message", now=after).send)

    def test_check_alert_rejects_empty_key_or_message(self):
        g = gate.ReportGate(self.state)
        with self.assertRaises(ValueError):
            g.check_alert("", "hello", now=T0)
        with self.assertRaises(ValueError):
            g.check_alert("k", "   ", now=T0)
        with self.assertRaises(ValueError):
            g.record_alert("", "hello", now=T0)
        with self.assertRaises(ValueError):
            g.record_alert("k", "   ", now=T0)

    def test_record_alert_does_not_apply_dedupe_itself(self):
        # record_alert is the mark-sent step; the caller decides and may stamp a later time
        g = gate.ReportGate(self.state)
        g.record_alert("wake:k2", "second", now=T0)
        raw = json.loads(self.state.read_text(encoding="utf-8"))
        self.assertIn("wake:k2", raw["alerts"])
        self.assertFalse(g.check_alert("wake:k2", "second", now=T0 + timedelta(hours=1)).send)

    def test_state_prunes_old_alerts(self):
        g = gate.ReportGate(self.state)
        g.send_alert("old-key", "old thing", now=T0)
        g.send_alert("new-key", "new thing", now=T0 + timedelta(hours=25))
        raw = json.loads(self.state.read_text(encoding="utf-8"))
        self.assertNotIn("old-key", raw["alerts"])
        self.assertIn("new-key", raw["alerts"])

    def test_alert_cleans_dashes_and_paths(self):
        g = gate.ReportGate(self.state)
        d = g.send_alert("k2", "Backup \u2014 failed at C:\\AI\\backup\\run.ps1", now=T0)
        self.assertTrue(d.send)
        self.assertTrue(gate.is_plain(d.message), d.message)


class PromiseTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_finds_promises_section_bullets(self):
        text = (
            "# Result\n\nWe fixed the watcher.\n\n"
            "## Promises\n"
            "- Follow up with Boss about the alert wording\n"
            "- Hermes will test the nightly run next week\n"
            "\n## Other\n"
            "- this bullet is not a promise\n"
        )
        ps = gate.find_promises(text)
        self.assertEqual([p.text for p in ps], [
            "Follow up with Boss about the alert wording",
            "Hermes will test the nightly run next week",
        ])

    def test_finds_inline_markers_and_will_sentences(self):
        text = (
            "# Result\n\n"
            "Promise: add the board row for the docs task\n"
            "Next step: re-run the tests after the rename\n"
            "I will check the watcher output tomorrow.\n"
            "The sky is blue today.\n"
        )
        texts = [p.text for p in gate.find_promises(text)]
        self.assertEqual(texts, [
            "add the board row for the docs task",
            "re-run the tests after the rename",
            "I will check the watcher output tomorrow.",
        ])

    def test_will_sentence_is_cut_out_of_a_paragraph(self):
        text = "The sky is blue today. I will check the watcher output tomorrow. Not a promise here.\n"
        ps = gate.find_promises(text)
        self.assertEqual([p.text for p in ps], ["I will check the watcher output tomorrow."])

    def test_section_dedupe_and_empty_markers(self):
        text = (
            "## Promises\n"
            "- none\n"
            "- add a test for the gate\n"
            "Promise: add a test for the gate\n"
        )
        ps = gate.find_promises(text)
        self.assertEqual(len(ps), 1)
        self.assertEqual(ps[0].text, "add a test for the gate")

    def test_owner_due_next_check_hints_are_picked_up(self):
        p = gate.find_promises("Promise: tidy the notes owner: Hermes due: 2026-12-28 next check: 2026-12-27\n")[0]
        self.assertEqual(p.owner, "Hermes")
        self.assertEqual(p.due, "2026-12-28")
        self.assertEqual(p.next_check, "2026-12-27")
        self.assertNotIn("owner:", p.text)
        self.assertNotIn("due:", p.text)


class BoardTest(unittest.TestCase):
    HEADER = gate.BOARD_HEADER
    SEP = "|---|---|---|---|---|---|---|---|---|---|"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.board = self.root / "JOBS.md"
        write(self.board, "\n".join([
            "# JOBS board",
            "",
            self.HEADER,
            self.SEP,
            "| J-2026-12-26-1 | existing goal | Hermes | done | 2026-12-26 | closed | closed | no | none | proof |",
            "",
            "- a loose bullet line that is not part of the table",
            "",
        ]))

    def tearDown(self):
        self.tmp.cleanup()

    def test_promise_gets_row_with_owner_due_next_check(self):
        promises = [gate.Promise("send the weekly summary to Boss")]
        added = gate.add_promises_to_board(self.board, promises, owner="orchestrator",
                                           due="2026-12-27", next_check="2026-12-28", now=T0)
        self.assertEqual(added, ["J-2026-12-26-2"])
        text = self.board.read_text(encoding="utf-8")
        self.assertIn(
            "| J-2026-12-26-2 | send the weekly summary to Boss | orchestrator | open | 2026-12-26 "
            "| 2026-12-27 | 2026-12-28 | no | do the promised step | promise in job result |",
            text,
        )
        # Row lands inside the table, before the loose bullet line.
        lines = text.splitlines()
        row_idx = next(i for i, l in enumerate(lines) if l.startswith("| J-2026-12-26-2 "))
        bullet_idx = next(i for i, l in enumerate(lines) if l.startswith("- a loose bullet"))
        self.assertLess(row_idx, bullet_idx)

    def test_rerun_is_idempotent(self):
        promises = gate.find_promises("## Promises\n- write the setup docs\n")
        a1 = gate.add_promises_to_board(self.board, promises, now=T0)
        a2 = gate.add_promises_to_board(self.board, promises, now=T0)
        self.assertEqual(a1, ["J-2026-12-26-2"])
        self.assertEqual(a2, [])
        self.assertEqual(self.board.read_text(encoding="utf-8").count("write the setup docs"), 1)

    def test_existing_row_goal_is_not_duplicated(self):
        promises = [gate.Promise("existing goal"), gate.Promise("brand new follow up")]
        added = gate.add_promises_to_board(self.board, promises, now=T0)
        self.assertEqual(added, ["J-2026-12-26-2"])
        text = self.board.read_text(encoding="utf-8")
        self.assertEqual(text.count("existing goal"), 1)
        self.assertEqual(text.count("brand new follow up"), 1)

    def test_defaults_fill_due_and_next_check(self):
        added = gate.add_promises_to_board(self.board, [gate.Promise("call the bank")], now=T0)
        self.assertEqual(added, ["J-2026-12-26-2"])
        self.assertIn("| 2026-12-27 | 2026-12-27 |", self.board.read_text(encoding="utf-8"))

    def test_pipes_dashes_and_paths_never_reach_the_row(self):
        p = gate.Promise("fix A \\| B \u2014 see C:\\AI\\x\\y and /c/AI/z/file.py")
        gate.add_promises_to_board(self.board, [p], now=T0)
        row = [l for l in self.board.read_text(encoding="utf-8").splitlines() if l.startswith("| J-2026-12-26-2 ")][0]
        cells = [c.strip() for c in row.strip("|").split("|")]
        self.assertEqual(len(cells), 10)
        self.assertNotIn("\u2014", row)
        self.assertNotIn("C:\\AI", row)
        self.assertNotIn("/c/AI", row)

    def test_new_board_file_is_created_with_header(self):
        fresh = self.root / "NEW-BOARD.md"
        added = gate.add_promises_to_board(fresh, [gate.Promise("first promise on a new board")],
                                           owner="Hermes", due="2026-12-30", next_check="2026-12-29", now=T0)
        self.assertEqual(added, ["J-2026-12-26-1"])
        text = fresh.read_text(encoding="utf-8")
        self.assertIn(self.HEADER, text)
        self.assertIn("| Hermes | open | 2026-12-26 | 2026-12-30 | 2026-12-29 |", text)

    def test_unrelated_table_above_is_ignored(self):
        write(self.board, "\n".join([
            "# JOBS", "",
            "| Name | Value |",
            "|---|---|",
            "| alpha | 1 |",
            "",
            self.HEADER, self.SEP,
            "| J-2026-12-26-1 | existing goal | Hermes | done | 2026-12-26 | closed | closed | no | none | proof |",
            "",
        ]))
        added = gate.add_promises_to_board(self.board, [gate.Promise("new promise after two tables")], now=T0)
        self.assertEqual(added, ["J-2026-12-26-2"])
        lines = self.board.read_text(encoding="utf-8").splitlines()
        row_idx = next(i for i, l in enumerate(lines) if l.startswith("| J-2026-12-26-2 "))
        self.assertTrue(lines[row_idx - 1].startswith("| J-2026-12-26-1 "), "row must sit right under the last board row")
        self.assertIn("| J-2026-12-26-2 | new promise after two tables |", self.board.read_text(encoding="utf-8"))

    def test_ids_increment_with_existing_rows_same_day(self):
        write(self.board, "\n".join([
            self.HEADER, self.SEP,
            "| J-2026-12-26-1 | a | o | open | 2026-12-26 | d | c | no | n | p |",
            "| J-2026-12-26-4 | b | o | open | 2026-12-26 | d | c | no | n | p |",
            "",
        ]))
        added = gate.add_promises_to_board(self.board, [gate.Promise("third"), gate.Promise("fourth")], now=T0)
        self.assertEqual(added, ["J-2026-12-26-5", "J-2026-12-26-6"])


class IntegrationTest(unittest.TestCase):
    """Result with promises -> one plain report, board rows for promises, duplicate alert held."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.state = self.root / "gate.json"
        self.board = self.root / "JOBS.md"
        write(self.board, gate.BOARD_HEADER + "\n" + "|---|---|---|---|---|---|---|---|---|---|\n")
        self.job = make_job(
            self.root, "job-int", done={"job_id": "job-int", "status": "complete"},
            result=finished_result(
                "- write a test for the alert dedupe\n"
                "- follow up with Boss about the board wording\n"
            ),
            brief=BRIEF,
        )

    def tearDown(self):
        self.tmp.cleanup()

    def test_end_to_end(self):
        g = gate.ReportGate(self.state)
        summary, d1 = g.report_job_dir(self.job, now=T0)
        _, d2 = g.report_job_dir(self.job, now=T0 + timedelta(hours=1))
        self.assertTrue(d1.send)
        self.assertFalse(d2.send)
        self.assertIn("Job finished", d1.message)
        self.assertTrue(gate.is_plain(d1.message))

        text = (self.job / "result.md").read_text(encoding="utf-8")
        ps = gate.find_promises(text)
        self.assertEqual(len(ps), 2)
        added = gate.add_promises_to_board(self.board, ps, owner="Hermes", due="2026-12-27",
                                           next_check="2026-12-28", now=T0)
        self.assertEqual(added, ["J-2026-12-26-1", "J-2026-12-26-2"])
        board_text = self.board.read_text(encoding="utf-8")
        self.assertIn("write a test for the alert dedupe", board_text)
        self.assertIn("| Hermes | open | 2026-12-26 | 2026-12-27 | 2026-12-28 |", board_text)

        a1 = g.send_alert("watcher:job-int", "job-int board rows still open", now=T0)
        a2 = g.send_alert("watcher:job-int", "job-int board rows still open", now=T0 + timedelta(hours=12))
        self.assertTrue(a1.send)
        self.assertFalse(a2.send)

        self.assertTrue(summary.message)


class CliTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, argv: list[str]) -> dict:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = gate.main(argv)
        self.assertEqual(rc, 0)
        return json.loads(buf.getvalue())

    def test_report_cli_twice(self):
        job = make_job(self.root, "job-cli", done={"job_id": "job-cli", "status": "complete"},
                       result=finished_result(), brief=BRIEF)
        state = self.root / "state.json"
        out1 = self.run_cli(["report", "--job-dir", str(job), "--state", str(state),
                             "--now", "2026-12-26T02:15:00-08:00"])
        out2 = self.run_cli(["report", "--job-dir", str(job), "--state", str(state),
                             "--now", "2026-12-26T03:15:00-08:00"])
        self.assertTrue(out1["decision"]["send"])
        self.assertTrue(out1["plain_ok"])
        self.assertFalse(out2["decision"]["send"])

    def test_alert_cli_dedupe(self):
        state = self.root / "state.json"
        out1 = self.run_cli(["alert", "--key", "k", "--message", "disk is almost full",
                             "--state", str(state), "--now", "2026-12-26T02:15:00-08:00"])
        out2 = self.run_cli(["alert", "--key", "k", "--message", "disk is almost full",
                             "--state", str(state), "--now", "2026-12-26T10:15:00-08:00"])
        self.assertTrue(out1["decision"]["send"])
        self.assertFalse(out2["decision"]["send"])

    def test_bad_alert_args_exit_2_with_json_error(self):
        state = self.root / "state.json"
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = gate.main(["alert", "--key", " ", "--message", "hello", "--state", str(state)])
        self.assertEqual(rc, 2)
        self.assertIn("error", json.loads(buf.getvalue()))

    def test_promises_cli_adds_rows(self):
        res = write(self.root / "result.md", finished_result("- build the nightly check\n"))
        board = self.root / "JOBS.md"
        write(board, gate.BOARD_HEADER + "\n" + "|---|---|---|---|---|---|---|---|---|---|\n")
        out = self.run_cli(["promises", "--result-file", str(res), "--jobs", str(board),
                            "--owner", "orchestrator", "--due", "2026-12-27",
                            "--next-check", "2026-12-28", "--now", "2026-12-26T02:15:00-08:00"])
        self.assertEqual(out["added"], ["J-2026-12-26-1"])
        self.assertEqual(out["promises"], ["build the nightly check"])


class ReviewerFixRound2Test(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.state = self.root / "state.json"

    def tearDown(self):
        self.tmp.cleanup()

    def test_unfinished_job_is_not_classified_failed_or_reported(self):
        self.assertEqual(gate.classify_job(None, ""), gate.STATUS_UNFINISHED)
        self.assertEqual(gate.classify_job({}, "still running"), gate.STATUS_UNFINISHED)
        self.assertEqual(gate.classify_job({"status": "running"}, ""), gate.STATUS_UNFINISHED)
        d = self.root / "job"
        d.mkdir()
        (d / "result.md").write_text("work in progress\n", encoding="utf-8")
        g = gate.ReportGate(self.state)
        summary, dec = g.report_job_dir(d, now=T0)
        self.assertEqual(summary.status, gate.STATUS_UNFINISHED)
        self.assertFalse(dec.send)
        self.assertNotIn(summary.job_id, g.state["reports"])
        (d / "result.md").write_text("Verdict: PASS\n\nAll done.\n", encoding="utf-8")
        summary2, dec2 = g.report_job_dir(d, now=T0)
        self.assertEqual(summary2.status, gate.STATUS_FINISHED)
        self.assertTrue(dec2.send)

    def test_bulleted_promise_marker_outside_section(self):
        found = gate.find_promises("- Promise: ship the nightly check tomorrow\n")
        self.assertEqual([p.text for p in found], ["ship the nightly check tomorrow"])

    def test_alert_hash_does_not_collide_on_stripped_paths(self):
        g = gate.ReportGate(self.state)
        d1 = g.send_alert("k1", "Backup failed at C:\\AI\\a\\run.ps1", now=T0)
        d2 = g.send_alert("k2", "Backup failed at C:\\AI\\b\\run.ps1", now=T0 + timedelta(minutes=1))
        self.assertTrue(d1.send)
        self.assertTrue(d2.send)


if __name__ == "__main__":
    unittest.main()
