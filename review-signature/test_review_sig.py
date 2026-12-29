"""Tests for review_sig: record, ledger, signatures, re-review queue, publish_review."""
import hashlib, json, os, socket, tempfile, unittest
from pathlib import Path
from types import SimpleNamespace

import review_sig as rs

SHA = "3f9a1c0d2b7e4f5a6b8c9d0e1f2a3b4c5d6e7f80"
SHA2 = "0123456789abcdef0123456789abcdef01234567"
TS = "2026-12-26T01:20:13-08:00"
REAL = rs.LEDGER_PATH


def rec(**kw):
    base = dict(reviewer_name="Opus", reviewer_model="claude-opus-5-6", verdict="OK",
                repo="SkyLanter/Hermes", pr_number=4, commit_sha=SHA, reviewed_at=TS, source="NUC3")
    base.update(kw)
    return rs.record(**base)


class Fake:
    def __init__(self, branch="branch", msg="subject\n", comments=None, head=SHA):
        self.calls, self.branch, self.msg, self.comments, self.fail_api = [], branch, msg, comments, False
        self.head, self.staged, self.not_ancestor = head, False, False

    def __call__(self, argv, **kw):
        self.calls.append(list(argv))
        out = b""
        if argv[0] == "git":
            if "--cached" in argv and self.staged:
                return SimpleNamespace(returncode=1, stdout=b"", stderr=b"staged")
            if "merge-base" in argv and self.not_ancestor:
                return SimpleNamespace(returncode=1, stdout=b"", stderr=b"no ancestor")
            if "--abbrev-ref" in argv:
                out = (self.branch + "\n").encode()
            elif "rev-parse" in argv:
                out = (self.head + "\n").encode()
            elif "log" in argv:
                out = self.msg.encode()
            elif "commit" in argv:
                self.newmsg = Path(argv[argv.index("-F") + 1]).read_text(encoding="utf-8")
                self.msg = self.newmsg
        elif argv[0] == "gh" and "api" in argv:
            if self.fail_api:
                return SimpleNamespace(returncode=1, stdout=b"", stderr=b"api down")
            out = json.dumps([self.comments or []] if "--slurp" in argv else (self.comments or [])).encode()
        elif argv[:3] == ["gh", "pr", "comment"]:
            body = Path(argv[argv.index("--body-file") + 1]).read_text(encoding="utf-8")
            self.comments = list(self.comments or []) + [{"body": body}]
        return SimpleNamespace(returncode=0, stdout=out, stderr=b"")


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.real_before = None
        if os.path.exists(REAL):
            cls.real_before = hashlib.sha256(Path(REAL).read_bytes()).hexdigest()

    @classmethod
    def tearDownClass(cls):
        after = hashlib.sha256(Path(REAL).read_bytes()).hexdigest() if os.path.exists(REAL) else None
        if after != cls.real_before:
            raise AssertionError("real ledger changed during tests")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.led = os.path.join(self.tmp.name, "ledger.jsonl")

    def tearDown(self):
        self.tmp.cleanup()


class RecordTests(Base):
    def test_valid_and_derived(self):
        r = rec()
        self.assertEqual(r["sha12"], SHA[:12])
        self.assertEqual(r["schema"], "review-sig/1")
        self.assertEqual(r["dedupe_key"], "SkyLanter/Hermes|%s|Opus|claude-opus-5-6|OK|%s" % (SHA[:12], r["reviewed_at"]))
        self.assertEqual(r["reviewed_at"], TS)
        self.assertEqual(r["source"], "NUC3")

    def test_timestamp_shapes_normalized(self):
        cases = (("2026-12-26T01:20-08:00", "2026-12-26T01:20:00-08:00"),
                 ("2026-12-26T01:20:13.500-08:00", "2026-12-26T01:20:13-08:00"),
                 ("2026-12-26 01:20:13-08:00", "2026-12-26T01:20:13-08:00"),
                 ("2026-12-26T09:20:13Z", "2026-12-26T09:20:13+00:00"))
        for t, want in cases:
            r = rec(reviewed_at=t)
            self.assertTrue(rs._TRAILER.match(rs.trailer_line(r)), t)
            self.assertEqual(r["reviewed_at"], want)

    def test_missing_required_rejected(self):
        full = rec()
        for k in rs.REQ:
            bad = dict(full)
            bad.pop(k)
            with self.assertRaises(ValueError, msg=k):
                rs.validate(bad)

    def test_bad_values_rejected(self):
        for kw in ({"verdict": "ok"}, {"commit_sha": "abc"}, {"reviewed_at": "2026-12-26T01:20:13"},
                   {"reviewer_model": "claude opus 5"}, {"reviewer_name": "Opus  X"},
                   {"notes": {"a": 1}}, {"pr_number": 0}, {"pr_number": True},
                   {"source": "NUC3\nx"}):
            with self.assertRaises(ValueError, msg=str(kw)):
                rec(**kw)
        with self.assertRaises(ValueError):
            rs.validate(dict(rec(), sha12="000000000000"))
        with self.assertRaises(ValueError):
            rs.validate(dict(rec(), schema="review-sig/2"))
        for kw in ({"repo": "a|b"}, {"reviewer_model": "m|n"}, {"reviewer_name": "A|B"}):
            with self.assertRaises(ValueError, msg=str(kw)):
                rec(**kw)


class LedgerTests(Base):
    def test_append_dedupe_and_cross_repo(self):
        r = rec()
        a = rs.append_ledger(r, self.led)
        self.assertTrue(a["appended"])
        b = rs.append_ledger(r, self.led)
        self.assertFalse(b["appended"])
        self.assertEqual(b["record"], a["record"])
        self.assertTrue(rs.append_ledger(rec(verdict="FAIL"), self.led)["appended"])
        self.assertTrue(rs.append_ledger(rec(reviewer_name="DeepSeek"), self.led)["appended"])
        self.assertTrue(rs.append_ledger(rec(reviewer_model="claude-opus-5-5"), self.led)["appended"])
        other = rec(repo="other/repo", pr_number=1)
        self.assertTrue(rs.append_ledger(other, self.led)["appended"])
        lines = Path(self.led).read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 5)
        raw = Path(self.led).read_bytes()
        self.assertTrue(raw.endswith(b"\n"))
        self.assertNotIn(b"\r", raw)
        for line in lines:
            self.assertIsInstance(json.loads(line), dict)

    def test_append_repairs_missing_final_newline(self):
        Path(self.led).write_text(json.dumps(rec(), separators=(",", ":")), encoding="utf-8")
        self.assertTrue(rs.append_ledger(rec(verdict="FAIL"), self.led)["appended"])
        self.assertEqual(len(rs.read_ledger(self.led)), 2)

    def test_malformed_and_bom(self):
        text = "\ufeff" + json.dumps(rec(), separators=(",", ":")) + "\nnot json\n\n[]\n" + json.dumps(
            {"schema": "review-sig/1"}) + "\n"
        Path(self.led).write_text(text, encoding="utf-8")
        rows = rs.read_ledger(self.led)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["sha12"], SHA[:12])
        self.assertEqual(rs.read_ledger(os.path.join(self.tmp.name, "none.jsonl")), [])

    def test_same_host_dead_pid_lock_broken(self):
        lock = self.led + ".lock"
        Path(lock).write_text("%s 99999999 0" % socket.gethostname())
        self.assertTrue(rs.append_ledger(rec(), self.led)["appended"])

    def test_stale_lock_broken_and_fresh_lock_blocks(self):
        lock = self.led + ".lock"
        Path(lock).write_text("1 0")
        os.utime(lock, (0, 0))
        self.assertTrue(rs.append_ledger(rec(), self.led)["appended"])
        Path(lock).write_text("1 now")
        with self.assertRaises(RuntimeError):
            rs._lock(self.led, timeout=0.1)
        os.unlink(lock)


class FormatTests(Base):
    def test_trailer_regex_roundtrip(self):
        for v in ("OK", "FAIL"):
            r = rec(verdict=v)
            m = rs._TRAILER.match(rs.trailer_line(r))
            self.assertIsNotNone(m)
            self.assertEqual((m["reviewer"], m["model"], m["at"], m["sha12"], m["verdict"]),
                             ("Opus", "claude-opus-5-6", TS, SHA[:12], v))

    def test_comment_block(self):
        r = rec(notes="ok to publish")
        c = rs.pr_comment_block(r)
        self.assertEqual(c, rs.pr_comment_block(r))
        for s in ("### Review signature", "Opus (claude-opus-5-6)", "- Verdict: OK",
                  SHA[:12], SHA, TS, "NUC3", "- PR: #4", "- Notes: ok to publish"):
            self.assertIn(s, c)
        self.assertNotIn("<one-line", c)
        self.assertNotIn("Summary:", c)
        esc = rs.pr_comment_block(rec(notes="@org/team <b>", source="NUC3@x<y>"))
        self.assertNotIn("@org/team", esc)
        self.assertNotIn("<b>", esc)
        self.assertNotIn("@x", esc)
        self.assertNotIn("<y>", esc)

    def test_append_trailer(self):
        line = rs.trailer_line(rec())
        self.assertEqual(rs.append_trailer("subject\n\nbody\n", line), "subject\n\nbody\n\n" + line + "\n")
        self.assertEqual(rs.append_trailer("s\n\nSigned-off-by: A <a@b>\n", line),
                         "s\n\nSigned-off-by: A <a@b>\n" + line + "\n")
        once = rs.append_trailer("s\n\nbody\n", line)
        self.assertEqual(rs.append_trailer(once, line), once)
        crlf = rs.append_trailer("s\r\n\r\nbody\r\n", line)
        self.assertEqual(crlf, "s\r\n\r\nbody\r\n\r\n" + line + "\r\n")
        with self.assertRaises(ValueError):
            rs.append_trailer("s", "Fixes: #1")
        with self.assertRaises(ValueError):
            rs.append_trailer("s", line + "\n")

    def test_jobs_line_and_pt(self):
        j = rs.jobs_activity_line(rec())
        self.assertTrue(j.startswith("- 2026-12-26 01:20 PT | review signature: reviewer=Opus "))
        self.assertIn("sha=%s pr=SkyLanter/Hermes#4 | owner: review_sig" % SHA[:12], j)
        self.assertEqual(rs.format_pacific("2026-03-08T09:59:59Z"), "2026-03-08 01:59:59 PT")
        self.assertEqual(rs.format_pacific("2026-03-08T10:00:00Z"), "2026-03-08 03:00:00 PT")
        self.assertEqual(rs.format_pacific("2026-11-01T08:59:59Z"), "2026-11-01 01:59:59 PT")
        self.assertEqual(rs.format_pacific("2026-11-01T09:00:00Z"), "2026-11-01 01:00:00 PT")
        self.assertIn("pr=none", rs.jobs_activity_line(rec(pr_number=None)))


class QueueTests(Base):
    def test_order_stale_and_stale_flag(self):
        changes = [
            {"repo": "r/a", "sha12": SHA[:12], "pr_number": 2, "title": "reviewed", "committed_at": "2026-12-20T00:00:00-08:00"},
            {"repo": "r/b", "sha12": SHA2[:12], "pr_number": 3, "title": "unreviewed", "committed_at": "2026-12-19T00:00:00-08:00"},
            {"repo": "r/a", "sha12": "aaaaaaaaaaaa", "pr_number": 9, "title": "new sha", "committed_at": "2026-12-18T00:00:00-08:00"},
        ]
        rows = [rec(verdict="OK", repo="r/a", pr_number=2, reviewed_at="2026-12-22T10:00:00-08:00"),
                rec(verdict="OK", reviewed_at="2026-12-20T09:00:00+02:00", repo="r/a", pr_number=9,
                    commit_sha="b" * 12 + "0" * 28)]
        out = rs.rereview_order(changes, rows)
        self.assertEqual([r["tier"] for r in out], ["UNREVIEWED", "UNREVIEWED", "OK"])
        self.assertEqual([r["rank"] for r in out], [1, 2, 3])
        self.assertTrue(out[0]["stale"])          # current sha never reviewed; PR 9 reviewed at older sha
        self.assertFalse(out[1]["stale"])
        self.assertEqual(out[2]["reviewed_at"], "2026-12-22T10:00:00-08:00")

    def test_equal_timestamps_last_row_wins(self):
        rows = [rec(verdict="OK", reviewed_at=TS), rec(verdict="FAIL", reviewed_at=TS)]
        out = rs.rereview_order([{"repo": "SkyLanter/Hermes", "sha12": SHA[:12], "pr_number": 4}], rows)
        self.assertEqual((out[0]["tier"], out[0]["verdict"]), ("FAIL", "FAIL"))

    def test_corrected_ok_after_fail_takes_effect(self):
        """Same reviewer: DeepSeek FAIL then DeepSeek OK clears the tier."""
        b = rec(reviewer_name="DeepSeek", reviewer_model="deepseek-v4.1-flash-1214", verdict="FAIL",
                reviewed_at="2026-12-26T01:00:00-08:00")
        a = rec(reviewer_name="DeepSeek", reviewer_model="deepseek-v4.1-flash-1214", verdict="OK",
                reviewed_at="2026-12-26T01:20:13-08:00")
        out = rs.rereview_order([{"repo": "SkyLanter/Hermes", "sha12": SHA[:12], "pr_number": 4}], [b, a])
        self.assertEqual((out[0]["tier"], out[0]["verdict"]), ("OK", "OK"))
        out2 = rs.rereview_order([{"sha12": SHA[:12], "pr_number": 4}], [a])
        self.assertEqual(out2[0]["tier"], "UNREVIEWED")

    def test_deepseek_fail_then_sonnet_ok_stays_fail(self):
        """A later OK from a different reviewer never clears another reviewer's newest FAIL."""
        d = rec(reviewer_name="DeepSeek", reviewer_model="deepseek-v4.1-flash-1214", verdict="FAIL",
                reviewed_at="2026-12-26T01:00:00-08:00")
        s = rec(reviewer_name="Sonnet", reviewer_model="claude-sonnet-5-6", verdict="OK",
                reviewed_at="2026-12-26T01:20:00-08:00")
        out = rs.rereview_order([{"repo": "SkyLanter/Hermes", "sha12": SHA[:12], "pr_number": 4}], [d, s])
        self.assertEqual(out[0]["tier"], "FAIL")
        self.assertEqual(out[0]["verdict"], "FAIL")
        # Same reviewer corrected OK plus the other reviewer OK clears the tier.
        d_ok = rec(reviewer_name="DeepSeek", reviewer_model="deepseek-v4.1-flash-1214", verdict="OK",
                   reviewed_at="2026-12-26T01:30:00-08:00")
        out2 = rs.rereview_order([{"repo": "SkyLanter/Hermes", "sha12": SHA[:12], "pr_number": 4}], [d, s, d_ok])
        self.assertEqual(out2[0]["tier"], "OK")

    def test_repeat_verdict_at_later_time_appends_and_decides_tier(self):
        """FAIL -> OK -> FAIL for one reviewer keeps all rows; the last row wins."""
        import tempfile
        sql = os.path.join(tempfile.mkdtemp(), "ledger.jsonl")
        for verdict, when in (("FAIL", "2026-12-26T01:00:00-08:00"), ("OK", "2026-12-26T01:10:00-08:00"),
                              ("FAIL", "2026-12-26T01:20:00-08:00")):
            res = rs.append_ledger(rec(verdict=verdict, reviewed_at=when), sql)
            self.assertTrue(res["appended"], "a later verdict at a new time must append")
        out = rs.rereview_order([{"repo": "SkyLanter/Hermes", "sha12": SHA[:12], "pr_number": 4}],
                                rs.read_ledger(sql))
        self.assertEqual((out[0]["tier"], out[0]["verdict"]), ("FAIL", "FAIL"))

    def test_repeat_ok_after_fail_at_new_time_appends_and_clears(self):
        import tempfile
        sql = os.path.join(tempfile.mkdtemp(), "ledger.jsonl")
        for verdict, when in (("OK", "2026-12-26T01:00:00-08:00"), ("FAIL", "2026-12-26T01:10:00-08:00"),
                              ("OK", "2026-12-26T01:20:00-08:00")):
            self.assertTrue(rs.append_ledger(rec(verdict=verdict, reviewed_at=when), sql)["appended"])
        out = rs.rereview_order([{"repo": "SkyLanter/Hermes", "sha12": SHA[:12], "pr_number": 4}],
                                rs.read_ledger(sql))
        self.assertEqual((out[0]["tier"], out[0]["verdict"]), ("OK", "OK"))

    def test_newest_fail_after_ok_stays_fail(self):
        a = rec(reviewer_name="Opus", verdict="OK", reviewed_at="2026-12-26T01:00:00-08:00")
        b = rec(reviewer_name="DeepSeek", verdict="FAIL", reviewed_at="2026-12-26T01:20:13-08:00")
        out = rs.rereview_order([{"repo": "SkyLanter/Hermes", "sha12": SHA[:12], "pr_number": 4}], [a, b])
        self.assertEqual((out[0]["tier"], out[0]["verdict"]), ("FAIL", "FAIL"))

    def test_current_sha_reviewed_is_not_stale(self):
        rows = [rec(reviewed_at="2026-12-20T10:00:00-08:00", commit_sha=SHA2),
                rec(reviewed_at="2026-12-21T10:00:00-08:00")]
        out = rs.rereview_order([{"repo": "SkyLanter/Hermes", "sha12": SHA[:12], "pr_number": 4}], rows)
        self.assertEqual((out[0]["tier"], out[0]["stale"]), ("OK", False))

    def test_fail_before_ok_and_oldest_first(self):
        ch = [{"repo": "r/a", "sha12": SHA[:12], "pr_number": 1},
              {"repo": "r/a", "sha12": SHA2[:12], "pr_number": 2}]
        rows = [rec(verdict="OK", repo="r/a", commit_sha=SHA, reviewed_at="2026-12-21T00:00:00-08:00"),
                rec(verdict="FAIL", repo="r/a", commit_sha=SHA2, pr_number=2, reviewed_at="2026-12-22T00:00:00-08:00")]
        self.assertEqual([r["tier"] for r in rs.rereview_order(ch, rows)], ["FAIL", "OK"])

    def test_bad_change_entries_skipped(self):
        rows = rs.rereview_order(["junk", 7, {"repo": "r/a", "sha12": SHA[:12], "pr_number": 1}, None], [])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["tier"], "UNREVIEWED")

    def test_render_queue(self):
        ch = [{"repo": "very-long-organization-name/very-long-repo-name", "sha12": SHA[:12], "pr_number": None},
              {"repo": "r/b", "sha12": SHA2[:12], "pr_number": 7}]
        q = rs.render_queue(rs.rereview_order(ch, [rec(repo="r/b", commit_sha=SHA2, pr_number=7)]), "2026-12-26T01:25:00-08:00")
        lines = q.splitlines()
        self.assertIn("as of 2026-12-26T01:25:00-08:00 PT", lines[0])
        self.assertIn("Total: 2   Unreviewed: 1   Failed: 0   Signed OK: 1", q)
        self.assertNotIn("\u2013", q)
        self.assertNotIn("\u2014", q)
        self.assertIn("very-long-organization-name/..", q)
        self.assertTrue(lines[2].startswith("1 "))
        self.assertIn("UNREVIEWED", lines[2])
        self.assertIn("OK", lines[3])
        self.assertEqual(len(lines), 5)


class PublishTests(Base):
    def test_dry_run_writes_nothing(self):
        r = rec()
        self.assertTrue(rs.publish_review.__kwdefaults__["dry_run"])
        out = rs.publish_review({k: r[k] for k in rs.REQ + ("pr_number",)}, ledger_path=self.led)
        self.assertFalse(out["applied"])
        self.assertFalse(out["ledger"]["appended"])
        self.assertFalse(os.path.exists(self.led))
        self.assertIn("### Review signature", out["comment"])
        self.assertTrue(out["trailer"].startswith("Reviewed-by: Opus "))
        rs.append_ledger(r, self.led)
        dup = rs.publish_review({k: r[k] for k in rs.REQ + ("pr_number",)}, ledger_path=self.led)
        self.assertTrue(dup["duplicate"])
        fake = Fake()
        rs.publish_review({k: r[k] for k in rs.REQ + ("pr_number",)}, ledger_path=self.led, run=fake)
        self.assertEqual(fake.calls, [])

    def test_live_publish_all_writers(self):
        fake = Fake(branch="pr-4-review-signatures", msg="subject\n\nbody\n")
        jobs = os.path.join(self.tmp.name, "JOBS.md")
        payload = dict(reviewer_name="Opus", reviewer_model="claude-opus-5-6", verdict="OK",
                       repo="SkyLanter/Hermes", pr_number=4, commit_sha=SHA, reviewed_at=TS, source="NUC3")
        out = rs.publish_review(payload, dry_run=False, post_comment=True, amend_trailer=True,
                                jobs_md=jobs, ledger_path=self.led, repo_dir="repo", run=fake)
        self.assertTrue(out["applied"])
        self.assertEqual(out["errors"], [])
        self.assertEqual(len(rs.read_ledger(self.led)), 1)
        self.assertIn(out["trailer"], fake.newmsg)
        self.assertIn("review signature for the reviewed commit", fake.newmsg)
        commits = [c for c in fake.calls if "commit" in c]
        self.assertTrue(commits and all("--amend" not in c and "--allow-empty" in c and "--no-verify" not in c for c in commits))
        self.assertFalse(any("push" in c for c in fake.calls))
        self.assertTrue(any("comment" in c for c in fake.calls))
        self.assertEqual(Path(jobs).read_text(encoding="utf-8").strip(), out["jobs_line"])
        again = rs.publish_review(payload, dry_run=False, post_comment=True, amend_trailer=True,
                                  jobs_md=jobs, ledger_path=self.led, repo_dir="repo", run=fake)
        self.assertTrue(again["duplicate"])
        self.assertEqual(len(rs.read_ledger(self.led)), 1)
        self.assertEqual(Path(jobs).read_text(encoding="utf-8").splitlines(), [out["jobs_line"]])
        self.assertEqual(sum(1 for c in fake.calls if len(c) > 1 and c[:2] == ["gh", "pr"] and "comment" in c), 1)
        self.assertEqual(sum(1 for c in fake.calls if "commit" in c), 1)

    def test_comment_precheck_failure_blocks_post(self):
        fake = Fake(branch="branch")
        fake.fail_api = True
        out = rs.publish_review(dict(reviewer_name="Opus", reviewer_model="m", verdict="OK", repo="r/x",
                                     pr_number=1, commit_sha=SHA), dry_run=False, post_comment=True,
                                ledger_path=self.led, run=fake)
        self.assertTrue(any("pre-check" in e for e in out["errors"]))
        self.assertFalse(any(c[:3] == ["gh", "pr", "comment"] for c in fake.calls))

    def test_amend_refusals(self):
        payload = dict(reviewer_name="Opus", reviewer_model="m", verdict="OK", repo="r/x",
                       pr_number=1, commit_sha=SHA)
        detached = Fake(branch="HEAD")
        out = rs.publish_review(payload, dry_run=False, amend_trailer=True, repo_dir="r",
                                ledger_path=self.led, run=detached)
        self.assertTrue(any("HEAD" in e for e in out["errors"]))
        staged = Fake(branch="br")
        staged.staged = True
        out = rs.publish_review(payload, dry_run=False, amend_trailer=True, repo_dir="r",
                                ledger_path=self.led, run=staged)
        self.assertTrue(any("staged changes present" in e for e in out["errors"]))
        old = Fake(branch="br")
        old.not_ancestor = True
        out = rs.publish_review(dict(payload, commit_sha=SHA2), dry_run=False, amend_trailer=True,
                                repo_dir="r", ledger_path=self.led, run=old)
        self.assertTrue(any("ancestor" in e for e in out["errors"]))
        self.assertFalse(any("commit" in c for c in detached.calls + staged.calls + old.calls))

    def test_live_writers_off_only_appends_ledger(self):
        fake = Fake()
        out = rs.publish_review(dict(reviewer_name="Opus", reviewer_model="m", verdict="OK", repo="r/x",
                                     pr_number=1, commit_sha=SHA), dry_run=False, ledger_path=self.led, run=fake)
        self.assertTrue(out["applied"])
        self.assertTrue(out["ledger"]["appended"])
        self.assertEqual(fake.calls, [])
        self.assertEqual(len(rs.read_ledger(self.led)), 1)

    def test_dry_run_all_flags_no_writes_no_calls(self):
        fake = Fake()
        jobs = os.path.join(self.tmp.name, "JOBS.md")
        out = rs.publish_review(dict(reviewer_name="Opus", reviewer_model="m", verdict="OK", repo="r/x",
                                     pr_number=1, commit_sha=SHA), dry_run=True, post_comment=True,
                                amend_trailer=True, jobs_md=jobs, repo_dir="r", ledger_path=self.led, run=fake)
        self.assertFalse(out["applied"])
        self.assertEqual(fake.calls, [])
        self.assertFalse(os.path.exists(self.led))
        self.assertFalse(os.path.exists(jobs))

    def test_amend_refused_on_master_and_bad_payload(self):
        fake = Fake(branch="master")
        out = rs.publish_review(dict(reviewer_name="Opus", reviewer_model="m", verdict="OK", repo="r/x",
                                     pr_number=1, commit_sha=SHA), dry_run=False, amend_trailer=True,
                                repo_dir="repo", ledger_path=self.led, run=fake)
        self.assertTrue(any("master" in e for e in out["errors"]))
        self.assertFalse(any("commit" in c for c in fake.calls))
        with self.assertRaises(ValueError):
            rs.publish_review({"x": 1}, ledger_path=self.led)

    def test_cli_add_requires_ledger(self):
        with self.assertRaises(SystemExit):
            rs.main(["add", "--reviewer-name", "Opus", "--reviewer-model", "m", "--verdict", "OK",
                     "--repo", "r/x", "--commit-sha", SHA])

    def test_cli_add_and_queue(self):
        ch = os.path.join(self.tmp.name, "changes.json")
        Path(ch).write_text(json.dumps([{"repo": "SkyLanter/Hermes", "sha12": SHA[:12], "pr_number": 4}]), encoding="utf-8")
        self.assertEqual(rs.main(["add", "--reviewer-name", "Opus", "--reviewer-model", "claude-opus-5-6",
                                  "--verdict", "OK", "--repo", "SkyLanter/Hermes", "--pr-number", "4",
                                  "--commit-sha", SHA, "--reviewed-at", TS, "--ledger", self.led]), 0)
        self.assertEqual(len(rs.read_ledger(self.led)), 1)
        self.assertEqual(rs.main(["queue", "--changes", ch, "--ledger", self.led]), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
