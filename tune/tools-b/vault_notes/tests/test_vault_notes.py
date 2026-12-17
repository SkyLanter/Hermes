#!/usr/bin/env python3
"""test_vault_notes.py - plain-python tests for vault_note.py / vault_note_from_job.py.

Run:
    "C:\\Users\\skyla\\AppData\\Local\\Programs\\Python\\Python314\\python.exe" test_vault_notes.py

Uses temp vault folders; the one real-folder test reads a finished jobs-tune job READ-ONLY.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOOLS_DIR = HERE.parent
sys.path.insert(0, str(TOOLS_DIR))
import vault_note  # noqa: E402
import vault_note_from_job  # noqa: E402

SCRIPT = TOOLS_DIR / "vault_note.py"
JOB_SCRIPT = TOOLS_DIR / "vault_note_from_job.py"
REAL_B1_JOB = Path(
    r"C:\AI\shared\jobs-tune\jobs-local\20261216-213200-batchB-1-skills-pack-rules-card__a1")


def snapshot_tree(folder: Path):
    out = {}
    for p in sorted(folder.rglob("*")):
        rel = str(p.relative_to(folder)).replace("\\", "/")
        if p.is_file():
            st = p.stat()
            out[rel] = ("f", st.st_size, st.st_mtime_ns,
                        hashlib.sha256(p.read_bytes()).hexdigest())
        elif p.is_dir():
            out[rel] = ("d",)
    return out


class VaultNoteTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="vault-notes-test-")
        self.tmp = Path(self._tmp.name)
        self.vault = self.tmp / "vault"

    def tearDown(self):
        self._tmp.cleanup()

    def cli(self, *args):
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            capture_output=True, text=True, encoding="utf-8", errors="replace")

    # 1 ---------------------------------------------------------------
    def test_frontmatter_fields_and_filename(self):
        res = vault_note.write_note(
            source="hermes", type="lesson", title="Phaser arcade first minute",
            body="Keep the first minute fun.", tags="game, skill",
            keywords="phaser, arcade, first-minute, hud, difficulty, viewport",
            job_id="job-123", date="2026-12-17T01:05-08:00", vault_root=self.vault)
        self.assertEqual(res["action"], "written")
        p = Path(res["path"])
        self.assertEqual(p.name, "20261217-0105-hermes-lesson-phaser-arcade-first-minute.md")
        self.assertEqual(p.parent, self.vault / "Hermes" / "notes")
        text = p.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("---\n"))
        meta = vault_note.parse_note_file(p)
        self.assertEqual(meta["date"], "2026-12-17T01:05-08:00")
        self.assertEqual(meta["source"], "hermes")
        self.assertEqual(meta["type"], "lesson")
        self.assertEqual(meta["tags"], ["game", "skill"])
        self.assertEqual(len(meta["keywords"]), 6)
        self.assertIn("phaser", meta["keywords"])
        self.assertEqual(meta["job_id"], "job-123")
        self.assertIn("Keep the first minute fun.", meta["body"])
        self.assertLessEqual(len(meta["body"]), 2500)

        idx = self.vault / "Hermes" / "00-INDEX.md"
        self.assertTrue(idx.exists())
        rows = vault_note.parse_index_rows(idx)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["date"], "2026-12-17T01:05-08:00")
        self.assertEqual(rows[0]["source"], "hermes")
        self.assertEqual(rows[0]["type"], "lesson")
        self.assertEqual(rows[0]["link"], f"notes/{p.name}")
        self.assertIn("phaser, arcade", rows[0]["keywords"])
        self.assertIn("| date | source | type | keywords | link |", idx.read_text(encoding="utf-8"))

    # 2 ---------------------------------------------------------------
    def test_frontmatter_allowed_values(self):
        with self.assertRaises(ValueError):
            vault_note.write_note(source="boss", type="fact", body="x",
                                  keywords="a1, a2, a3, a4, a5", vault_root=self.vault)
        with self.assertRaises(ValueError):
            vault_note.write_note(source="hermes", type="memo", body="x",
                                  keywords="a1, a2, a3, a4, a5", vault_root=self.vault)
        r = self.cli("write", "--vault-root", str(self.vault), "--source", "boss",
                     "--type", "fact", "--title", "bad source", "--body", "x",
                     "--keywords", "a1, a2, a3, a4, a5")
        self.assertEqual(r.returncode, 2)
        self.assertIn("ERROR", r.stderr)

        minute = 0
        for src in vault_note.SOURCES:
            for typ in vault_note.TYPES:
                minute += 1
                res = vault_note.write_note(
                    source=src, type=typ, title=f"{src} {typ} note",
                    body=f"Body for source {src} and type {typ} unique-{src}-{typ}.",
                    keywords=f"{src}, {typ}, alpha{minute}, beta{minute}, gamma{minute}",
                    job_id=f"job-{minute}",
                    date=f"2026-12-17T02:{minute:02d}-08:00", vault_root=self.vault)
                self.assertEqual(res["action"], "written")
                meta = vault_note.parse_note_file(Path(res["path"]))
                self.assertEqual(meta["source"], src)
                self.assertEqual(meta["type"], typ)
                self.assertIn(src, vault_note.SOURCES)
                self.assertIn(typ, vault_note.TYPES)
        # same source/type but different content must not be deduped
        self.assertEqual(len(list((self.vault / "Hermes" / "notes").glob("*.md"))), 20)

    # 3 ---------------------------------------------------------------
    def test_cli_body_file_and_root_option_before_subcommand(self):
        src = self.tmp / "body.txt"
        src.write_text("Body loaded from a text file for the CLI test.", encoding="utf-8")
        r = subprocess.run(
            [sys.executable, str(SCRIPT), "--vault-root", str(self.vault), "write",
             "--source", "hermes", "--type", "procedure", "--title", "Body file note",
             "--body-file", str(src), "--date", "2026-12-17T03:20-08:00",
             "--keywords", "body-file, cli, procedure, vault, note"],
            capture_output=True, text=True, encoding="utf-8", errors="replace")
        self.assertEqual(r.returncode, 0, r.stderr)
        rows = vault_note.parse_index_rows(self.vault / "Hermes" / "00-INDEX.md")
        self.assertEqual(len(rows), 1)
        meta = vault_note.parse_note_file(self.vault / "Hermes" / Path(rows[0]["link"]))
        self.assertIn("Body loaded from a text file", meta["body"])
        r2 = self.cli("write", "--vault-root", str(self.vault), "--source", "hermes",
                      "--type", "fact", "--body", "both", "--body-file", str(src),
                      "--keywords", "a, b, c, d, e")
        self.assertEqual(r2.returncode, 2)
        self.assertIn("not both", r2.stderr)

    def test_keywords_five_to_ten(self):
        with self.assertRaises(ValueError):
            vault_note.write_note(source="hermes", type="fact", body="x",
                                  keywords="one, two, three, four", vault_root=self.vault)
        r = self.cli("write", "--vault-root", str(self.vault), "--source", "hermes",
                     "--type", "fact", "--body", "x", "--keywords", "one, two, three, four")
        self.assertEqual(r.returncode, 2)
        r = self.cli("write", "--vault-root", str(self.vault), "--source", "hermes",
                     "--type", "fact", "--body", "five keywords body",
                     "--title", "five keywords", "--date", "2026-12-17T03:00-08:00",
                     "--keywords", "k1, k2, k3, k4, k5")
        self.assertEqual(r.returncode, 0, r.stderr)
        res = vault_note.write_note(
            source="hermes", type="fact", title="too many keywords", body="cap at ten",
            keywords="w1, w2, w3, w4, w5, w6, w7, w8, w9, w10, w11, w12",
            date="2026-12-17T03:05-08:00", vault_root=self.vault)
        self.assertTrue(res["keywords_truncated"])
        self.assertEqual(len(res["keywords"]), 10)
        meta = vault_note.parse_note_file(Path(res["path"]))
        self.assertEqual(len(meta["keywords"]), 10)

    # 4 ---------------------------------------------------------------
    def test_body_size_cap(self):
        big = ("word " * 1000).strip()  # ~4999 chars
        res = vault_note.write_note(
            source="acer", type="procedure", title="Big note", body=big,
            keywords="size, cap, truncate, body, limit",
            date="2026-12-17T04:00-08:00", vault_root=self.vault)
        self.assertTrue(res["body_truncated"])
        meta = vault_note.parse_note_file(Path(res["path"]))
        self.assertLessEqual(len(meta["body"]), 2500)
        self.assertTrue(meta["body"].endswith("..."))
        self.assertIn("Big note", meta["body"])

    # 5 ---------------------------------------------------------------
    def test_secret_refusal_strip(self):
        secrets = [
            "sk-abcdefghijklmnopqrstuvwxyz123456",
            "supersecretpassword123",
            "abcdefghijklmnopqrstuvwxyz012345",
            "abcdef1234567890abcd",
            "ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789",
        ]
        body = ("key " + secrets[0] + " and password: " + secrets[1] +
                " and Authorization: Bearer " + secrets[2] +
                " and token=" + secrets[3] + " and github " + secrets[4] +
                " end of note.")
        res = vault_note.write_note(
            source="hermes", type="fact",
            title="Leak test sk-abcdefghijklmnopqrstuvwxyz123456",
            body=body,
            keywords="secret-test, api_key=abcdefghijklmnop1234, alpha, beta, gamma",
            date="2026-12-17T04:30-08:00", vault_root=self.vault)
        self.assertEqual(res["action"], "written")
        self.assertGreaterEqual(res["redacted"], 5)
        note_text = Path(res["path"]).read_text(encoding="utf-8")
        index_text = (self.vault / "Hermes" / "00-INDEX.md").read_text(encoding="utf-8")
        log_text = (self.vault / "Hermes" / "notes" / ".vault-notes.log").read_text(
            encoding="utf-8")
        for secret in secrets + ["abcdefghijklmnop1234"]:
            self.assertNotIn(secret, note_text, f"secret leaked into note: {secret}")
            self.assertNotIn(secret, index_text, f"secret leaked into index: {secret}")
            self.assertNotIn(secret, log_text, f"secret leaked into log: {secret}")
        self.assertNotIn(secret, Path(res["path"]).name)
        self.assertIn("[REDACTED]", note_text)
        self.assertNotIn("sk-abcdef", note_text)

    # 6 ---------------------------------------------------------------
    def test_dedupe_skip_update_and_window(self):
        kw = "dedupe, alpha, beta, gamma, delta"
        body = "Alpha lesson body about phaser viewport sizing and the first minute."
        first = vault_note.write_note(
            source="hermes", type="lesson", title="Dedupe target", body=body,
            keywords=kw, date="2026-12-17T05:00-08:00", vault_root=self.vault)
        self.assertEqual(first["action"], "written")
        second = vault_note.write_note(
            source="hermes", type="lesson", title="Dedupe target", body=body,
            keywords=kw, date="2026-12-17T05:10-08:00", vault_root=self.vault)
        self.assertEqual(second["action"], "duplicate-skipped")
        self.assertEqual(second["path"], first["path"])
        self.assertGreaterEqual(second["similarity"], 0.8)
        notes = list((self.vault / "Hermes" / "notes").glob("*.md"))
        self.assertEqual(len(notes), 1)
        log_text = (self.vault / "Hermes" / "notes" / ".vault-notes.log").read_text(
            encoding="utf-8")
        self.assertIn("DUP skip", log_text)

        other_src = vault_note.write_note(
            source="acer", type="lesson", title="Dedupe target", body=body,
            keywords=kw, date="2026-12-17T05:11-08:00", vault_root=self.vault)
        self.assertEqual(other_src["action"], "written")
        other_type = vault_note.write_note(
            source="hermes", type="fact", title="Dedupe target", body=body,
            keywords=kw, date="2026-12-17T05:12-08:00", vault_root=self.vault)
        self.assertEqual(other_type["action"], "written")
        different = vault_note.write_note(
            source="hermes", type="lesson", title="Different note",
            body="Totally unrelated content about nightly curator backups and rollback files.",
            keywords="curator, backup, rollback, nightly, scheduler",
            date="2026-12-17T05:13-08:00", vault_root=self.vault)
        self.assertEqual(different["action"], "written")
        self.assertEqual(len(list((self.vault / "Hermes" / "notes").glob("*.md"))), 4)

        updated = vault_note.write_note(
            source="hermes", type="lesson", title="Dedupe target",
            body=body + " Updated: added the viewport check result.",
            keywords=kw, date="2026-12-17T05:20-08:00", vault_root=self.vault, update=True)
        self.assertEqual(updated["action"], "duplicate-updated")
        self.assertEqual(updated["path"], first["path"])
        meta = vault_note.parse_note_file(Path(first["path"]))
        self.assertIn("Updated: added the viewport check result.", meta["body"])
        self.assertEqual(len(list((self.vault / "Hermes" / "notes").glob("*.md"))), 4)
        self.assertIn("DUP update", (self.vault / "Hermes" / "notes" / ".vault-notes.log")
                      .read_text(encoding="utf-8"))

        old = vault_note.write_note(
            source="hermes", type="lesson", title="Old baseline", body=body,
            keywords=kw, date="2026-12-01T05:00-08:00", vault_root=self.vault)
        self.assertEqual(old["action"], "written")
        after_window = vault_note.write_note(
            source="hermes", type="lesson", title="Dedupe target", body=body,
            keywords=kw, date="2026-12-17T06:00-08:00", vault_root=self.vault)
        # the 05:00 note is within 7 days so it still dedupes; the 12-01 note is ignored
        self.assertEqual(after_window["action"], "duplicate-skipped")
        self.assertEqual(Path(after_window["path"]).name.startswith("20261217-0500"), True)
        self.assertNotEqual(old["path"], first["path"])

    # 7 ---------------------------------------------------------------
    def test_index_newest_first_cap_and_archive(self):
        dates = [
            "2026-11-30T10:00-08:00",
            "2026-12-01T10:00-08:00",
            "2026-12-02T10:00-08:00",
            "2026-12-03T10:00-08:00",
            "2026-12-04T10:00-08:00",
        ]
        for i, d in enumerate(dates):
            res = vault_note.write_note(
                source="hermes", type="fact", title=f"Index note {i}",
                body=f"Unique body number {i} for index ordering test.",
                keywords=f"indexnote{i}, alpha{i}, beta{i}, gamma{i}, delta{i}",
                date=d, vault_root=self.vault, index_cap=3)
            self.assertEqual(res["action"], "written")
        hermes = self.vault / "Hermes"
        idx = hermes / "00-INDEX.md"
        rows = vault_note.parse_index_rows(idx)
        self.assertEqual(len(rows), 3)
        self.assertEqual([r["date"] for r in rows], [
            "2026-12-04T10:00-08:00", "2026-12-03T10:00-08:00", "2026-12-02T10:00-08:00"])
        arch_nov = hermes / "00-INDEX-archive-202611.md"
        arch_dec = hermes / "00-INDEX-archive-202612.md"
        self.assertTrue(arch_nov.exists())
        self.assertTrue(arch_dec.exists())
        nov_rows = vault_note.parse_index_rows(arch_nov)
        dec_rows = vault_note.parse_index_rows(arch_dec)
        self.assertEqual([r["date"] for r in nov_rows], ["2026-11-30T10:00-08:00"])
        self.assertEqual([r["date"] for r in dec_rows], ["2026-12-01T10:00-08:00"])
        all_links = [r["link"] for r in rows + nov_rows + dec_rows]
        self.assertEqual(len(all_links), 5)
        self.assertEqual(len(set(all_links)), 5)
        self.assertEqual(list(hermes.glob("*.tmp")), [])
        self.assertFalse((hermes / "00-INDEX.lock").exists())

        # one newer note pushes 12-02 into the existing December archive
        vault_note.write_note(
            source="hermes", type="fact", title="Index note 5",
            body="Unique body number 5 for index ordering test.",
            keywords="indexnote5, alpha5, beta5, gamma5, delta5",
            date="2026-12-05T10:00-08:00", vault_root=self.vault, index_cap=3)
        rows = vault_note.parse_index_rows(idx)
        self.assertEqual([r["date"] for r in rows], [
            "2026-12-05T10:00-08:00", "2026-12-04T10:00-08:00", "2026-12-03T10:00-08:00"])
        dec_rows = vault_note.parse_index_rows(arch_dec)
        self.assertEqual([r["date"] for r in dec_rows], [
            "2026-12-02T10:00-08:00", "2026-12-01T10:00-08:00"])
        all_links = [r["link"] for r in rows + vault_note.parse_index_rows(arch_nov) + dec_rows]
        self.assertEqual(len(all_links), 6)
        self.assertEqual(len(set(all_links)), 6)

    # 8 ---------------------------------------------------------------
    def test_atomic_replace_retries_transient_permission_error(self):
        real_replace = vault_note.os.replace
        calls = {"n": 0}

        def flaky_replace(src, dst):
            calls["n"] += 1
            if calls["n"] <= 2:
                raise PermissionError(13, "simulated sharing violation", str(dst))
            return real_replace(src, dst)

        vault_note.os.replace = flaky_replace
        try:
            res = vault_note.write_note(
                source="hermes", type="fact", title="Retry note",
                body="Transient replace failure is retried.", keywords="retry, atomic, replace, windows, lock",
                date="2026-12-17T07:30-08:00", vault_root=self.vault)
        finally:
            vault_note.os.replace = real_replace
        self.assertEqual(res["action"], "written")
        self.assertGreaterEqual(calls["n"], 3)
        rows = vault_note.parse_index_rows(self.vault / "Hermes" / "00-INDEX.md")
        self.assertEqual(len(rows), 1)
        self.assertEqual(list((self.vault / "Hermes").glob("*.tmp")), [])

    def test_lock_timeout_and_concurrent_writers(self):
        paths = vault_note.vault_paths(self.vault)
        paths["hermes"].mkdir(parents=True, exist_ok=True)
        paths["lock"].write_text("held\n", encoding="utf-8")
        with self.assertRaises(TimeoutError):
            vault_note.write_note(
                source="hermes", type="fact", title="Locked", body="Should time out.",
                keywords="lock, timeout, writer, index, test",
                date="2026-12-17T07:00-08:00", vault_root=self.vault, lock_timeout=0.3)
        paths["lock"].unlink()

        errors = []

        def worker(prefix):
            try:
                for i in range(8):
                    body = " ".join(f"{prefix}{i}tok{j:02d}" for j in range(80))
                    kws = ", ".join(f"{prefix}{i}kw{chr(97 + j)}" for j in range(5))
                    vault_note.write_note(
                        source="scar", type="fact", title=f"{prefix} note {i}",
                        body=body, keywords=kws,
                        date=f"2026-12-17T08:{i:02d}-08:00", vault_root=self.vault)
            except Exception as exc:  # pragma: no cover - reported below
                errors.append(repr(exc))

        threads = [threading.Thread(target=worker, args=(p,)) for p in ("aa", "bb")]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        rows = vault_note.parse_index_rows(paths["index"])
        self.assertEqual(len(rows), 16)
        self.assertEqual(len({r["link"] for r in rows}), 16)
        self.assertEqual(len(list(paths["notes"].glob("*.md"))), 16)
        self.assertFalse(paths["lock"].exists())

    # 9 ---------------------------------------------------------------
    def test_search_finds_keywords_in_both_indexes(self):
        a = vault_note.write_note(
            source="hermes", type="lesson", title="Phaser arcade first-minute polish",
            body="Keep the first minute fun and the HUD readable.",
            keywords="phaser, arcade, viewport, hud, first-minute",
            date="2026-12-17T09:00-08:00", vault_root=self.vault)
        b = vault_note.write_note(
            source="hermes", type="procedure", title="Vault note keyword index",
            body="Run the writer after every job and search before starting.",
            keywords="vault, notes, keywords, index, dedupe",
            date="2026-12-17T09:05-08:00", vault_root=self.vault)
        vault_note.write_note(
            source="hermes", type="decision", title="Nightly curator backup rollback",
            body="Curator keeps backups and rolls back on failure.",
            keywords="backup, rollback, curator, windows, task",
            date="2026-12-17T09:10-08:00", vault_root=self.vault)
        retard_dir = self.vault / "Retard-Notes"
        (retard_dir / "notes").mkdir(parents=True)
        (retard_dir / "notes" / "retard-phaser.md").write_text("# retard phaser\n", encoding="utf-8")
        (retard_dir / "00-INDEX.md").write_text(
            "# Retard notes index\n\n"
            "| date | source | type | keywords | link |\n"
            "|---|---|---|---|---|\n"
            "| 2026-12-16T20:00-08:00 | retard | fact | phaser, ads, portal, crazygames, upload | [retard-phaser.md](notes/retard-phaser.md) |\n"
            "| 2026-12-16T21:00-08:00 | retard | decision | pricing, offer, launch, email, waitlist | [retard-launch.md](notes/retard-launch.md) |\n",
            encoding="utf-8")

        r = self.cli("search", "phaser", "--limit", "5", "--vault-root", str(self.vault))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(Path(a["path"]).resolve().as_posix().replace("/", "\\").lower(),
                      r.stdout.replace("/", "\\").lower())
        self.assertIn("Retard-Notes/00-INDEX.md", r.stdout)
        self.assertIn("retard-phaser.md", r.stdout)

        r1 = self.cli("search", "phaser", "--limit", "1", "--vault-root", str(self.vault))
        lines = [ln for ln in r1.stdout.splitlines() if ln.strip()]
        self.assertEqual(len(lines), 1)
        self.assertIn(Path(a["path"]).name, lines[0])

        rb = self.cli("search", "vault dedupe", "--vault-root", str(self.vault))
        self.assertEqual(rb.returncode, 0)
        self.assertIn(Path(b["path"]).name, rb.stdout.splitlines()[0])

        none = self.cli("search", "zzz-nothing-here", "--vault-root", str(self.vault))
        self.assertEqual(none.returncode, 0)
        self.assertIn("no matches", none.stdout)

    # 10 --------------------------------------------------------------
    def test_recent(self):
        vault_note.write_note(source="hermes", type="fact", title="Recent one",
                              body="old note body", keywords="recent, one, alpha, beta, gamma",
                              date="2026-12-15T10:00-08:00", vault_root=self.vault)
        vault_note.write_note(source="hermes", type="fact", title="Recent two",
                              body="middle note body", keywords="recent, two, alpha, beta, gamma",
                              date="2026-12-16T10:00-08:00", vault_root=self.vault)
        newest = vault_note.write_note(
            source="acer", type="fact", title="Recent three",
            body="newest note body", keywords="recent, three, alpha, beta, gamma",
            date="2026-12-17T10:00-08:00", vault_root=self.vault)
        r = self.cli("recent", "--limit", "2", "--vault-root", str(self.vault))
        self.assertEqual(r.returncode, 0, r.stderr)
        lines = [ln for ln in r.stdout.splitlines() if ln.strip()]
        self.assertEqual(len(lines), 2)
        self.assertIn("2026-12-17", lines[0])
        self.assertIn("2026-12-16", lines[1])
        self.assertIn(Path(newest["path"]).name, lines[0])
        rf = self.cli("recent", "--limit", "5", "--source", "acer", "--vault-root", str(self.vault))
        lines = [ln for ln in rf.stdout.splitlines() if ln.strip()]
        self.assertEqual(len(lines), 1)
        self.assertIn("acer", lines[0])

    # 11 --------------------------------------------------------------
    def test_job_note_from_real_finished_job_readonly(self):
        if not REAL_B1_JOB.is_dir():
            self.skipTest(f"real job folder missing: {REAL_B1_JOB}")
        before = snapshot_tree(REAL_B1_JOB)
        r = subprocess.run(
            [sys.executable, str(JOB_SCRIPT), str(REAL_B1_JOB),
             "--vault-root", str(self.vault)],
            capture_output=True, text=True, encoding="utf-8", errors="replace")
        after = snapshot_tree(REAL_B1_JOB)
        self.assertEqual(before, after, "job folder was modified (must stay read-only)")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("job-result: written", r.stdout)

        rows = vault_note.parse_index_rows(self.vault / "Hermes" / "00-INDEX.md")
        job_rows = [x for x in rows if x["type"] == "job-result"]
        self.assertEqual(len(job_rows), 1)
        note_path = self.vault / "Hermes" / job_rows[0]["link"]
        self.assertTrue(note_path.exists())
        meta = vault_note.parse_note_file(note_path)
        self.assertEqual(meta["type"], "job-result")
        self.assertEqual(meta["source"], "hermes")
        self.assertEqual(meta["job_id"], REAL_B1_JOB.name)
        self.assertTrue(5 <= len(meta["keywords"]) <= 10)
        self.assertIn(REAL_B1_JOB.name, meta["body"])
        self.assertIn("complete", meta["body"])
        done = json.loads((REAL_B1_JOB / "done.json").read_text(encoding="utf-8"))
        self.assertIn(str(done["self_score"]), meta["body"])

        # second run dedupes the job-result note instead of adding a duplicate
        r2 = subprocess.run(
            [sys.executable, str(JOB_SCRIPT), str(REAL_B1_JOB),
             "--vault-root", str(self.vault)],
            capture_output=True, text=True, encoding="utf-8", errors="replace")
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertIn("duplicate skipped", r2.stdout)
        rows2 = vault_note.parse_index_rows(self.vault / "Hermes" / "00-INDEX.md")
        self.assertEqual(len([x for x in rows2 if x["type"] == "job-result"]), 1)

    # 12 --------------------------------------------------------------
    def test_job_note_lesson_section(self):
        job = self.tmp / "20261217-010000-demo-lesson__a1"
        job.mkdir()
        (job / "brief.md").write_text(
            "title: Demo lesson job\nkind: coding\n", encoding="utf-8")
        (job / "result.md").write_text(
            "# Demo result\n\n"
            "Did the work and verified it with real output.\n\n"
            "## Lessons\n"
            "- Always rerun the linter after deploy.\n"
            "- Lock the index before replacing it.\n\n"
            "- Lesson: read the vault index before starting.\n\n"
            "## Notes\nnot a lesson\n", encoding="utf-8")
        (job / "done.json").write_text(json.dumps({
            "schema": "hermes-done/1", "job_id": job.name, "kind": "coding",
            "status": "complete", "self_score": 9.0, "loops": 5,
            "commits": ["abc1234 [B6] demo commit"], "open_items": ["nothing open"],
        }), encoding="utf-8")
        before = snapshot_tree(job)
        # [R1-B B5] AUTOMATIC job note = approved sanitized fields only; no result.md prose, no lessons
        res = vault_note_from_job.write_from_job(job, vault_root=self.vault)
        self.assertEqual(snapshot_tree(job), before)
        self.assertEqual(res["lessons_found"], [])
        self.assertIsNone(res["lesson"], "automatic note must not extract arbitrary result.md prose")
        self.assertFalse(res["prose_included"])
        self.assertEqual(res["auto_fields"], list(vault_note_from_job.AUTO_FIELDS))
        self.assertEqual(res["job_result"]["action"], "written")

        job_meta = vault_note.parse_note_file(Path(res["job_result"]["path"]))
        self.assertEqual(job_meta["type"], "job-result")
        self.assertEqual(job_meta["job_id"], job.name)
        self.assertTrue(5 <= len(job_meta["keywords"]) <= 10)
        self.assertIn("9.0/10", job_meta["body"])
        self.assertNotIn("verified it with real output", job_meta["body"],
                         "unrestricted result.md prose must not be copied automatically")
        self.assertNotIn("Always rerun the linter", job_meta["body"])
        self.assertIn("Auto fields:", job_meta["body"])
        rows = vault_note.parse_index_rows(self.vault / "Hermes" / "00-INDEX.md")
        self.assertEqual(len(rows), 1)

        # manual opt-in (explicit --include-summary / --include-lessons) adds redacted prose + lesson note
        res2 = vault_note_from_job.write_from_job(
            job, vault_root=self.vault, include_summary=True, include_lessons=True, update=True)
        self.assertEqual(snapshot_tree(job), before)
        self.assertTrue(res2["prose_included"])
        self.assertEqual(len(res2["lessons_found"]), 3)
        self.assertEqual(res2["lesson"]["action"], "written")
        job_meta2 = vault_note.parse_note_file(Path(res2["job_result"]["path"]))
        self.assertIn("verified it with real output", job_meta2["body"])
        lesson_meta = vault_note.parse_note_file(Path(res2["lesson"]["path"]))
        self.assertEqual(lesson_meta["type"], "lesson")
        self.assertEqual(lesson_meta["job_id"], job.name)
        self.assertTrue(5 <= len(lesson_meta["keywords"]) <= 10)
        self.assertIn("Always rerun the linter after deploy.", lesson_meta["body"])
        self.assertIn("read the vault index before starting.", lesson_meta["body"])
        self.assertNotIn("not a lesson", lesson_meta["body"])

        rows = vault_note.parse_index_rows(self.vault / "Hermes" / "00-INDEX.md")
        self.assertEqual(len(rows), 2)
        self.assertEqual({r["type"] for r in rows}, {"job-result", "lesson"})

    # 12b -------------------------------------------------------------
    def test_job_note_status_json_only_and_missing_folder(self):
        job = self.tmp / "20261217-020000-status-only__a1"
        job.mkdir()
        (job / "status.json").write_text(json.dumps({
            "state": "complete", "self_score": 8.5, "loops": 3}), encoding="utf-8")
        before = snapshot_tree(job)
        res = vault_note_from_job.write_from_job(job, vault_root=self.vault)
        self.assertEqual(snapshot_tree(job), before)
        self.assertEqual(res["job_result"]["action"], "written")
        meta = vault_note.parse_note_file(Path(res["job_result"]["path"]))
        self.assertEqual(meta["job_id"], job.name)
        self.assertIn("complete", meta["body"])
        self.assertIn("8.5/10", meta["body"])
        self.assertTrue(5 <= len(meta["keywords"]) <= 10)
        with self.assertRaises(ValueError):
            vault_note_from_job.write_from_job(self.tmp / "no-such-job",
                                               vault_root=self.vault)
        empty = self.tmp / "empty-job"
        empty.mkdir()
        with self.assertRaises(ValueError):
            vault_note_from_job.write_from_job(empty, vault_root=self.vault)

    # 13 --------------------------------------------------------------
    def test_roundup(self):
        today = vault_note.dt.date.today().isoformat()
        vault_note.write_note(
            source="hermes", type="lesson", title="Roundup lesson one",
            body="Lesson one about viewport sizes.", keywords="roundup-a, viewport, sizes, hud, layout",
            tags="lesson", date=f"{today}T01:00:00", vault_root=self.vault)
        vault_note.write_note(
            source="hermes", type="decision", title="Roundup decision two",
            body="Decision two about backup policy.", keywords="roundup-b, backup, policy, curator, vault",
            tags="decision", date=f"{today}T02:00:00", vault_root=self.vault)
        vault_note.write_note(
            source="acer", type="fact", title="Acer note not in hermes roundup",
            body="Acer only body.", keywords="roundup-c, acer, machine, ram, jobs",
            tags="fact", date=f"{today}T03:00:00", vault_root=self.vault)

        r = self.cli("roundup", "--source", "hermes", "--vault-root", str(self.vault))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("roundup: written", r.stdout)
        rows = vault_note.parse_index_rows(self.vault / "Hermes" / "00-INDEX.md")
        roundups = [x for x in rows
                    if "roundup" in [k.strip() for k in x["keywords"].split(",")]]
        self.assertEqual(len(roundups), 1)
        note = vault_note.parse_note_file(self.vault / "Hermes" / roundups[0]["link"])
        self.assertEqual(note["type"], "fact")
        self.assertEqual(note["source"], "hermes")
        self.assertTrue(5 <= len(note["keywords"]) <= 10)
        self.assertIn("roundup", note["keywords"])
        self.assertIn("Roundup lesson one", note["body"])
        self.assertIn("Roundup decision two", note["body"])
        self.assertNotIn("Acer note not in hermes roundup", note["body"])
        self.assertIn("2 note(s)", note["body"])

        before_count = len(list((self.vault / "Hermes" / "notes").glob("*.md")))
        r2 = self.cli("roundup", "--source", "hermes", "--vault-root", str(self.vault))
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertIn("duplicate skipped", r2.stdout)
        self.assertEqual(len(list((self.vault / "Hermes" / "notes").glob("*.md"))), before_count)

        r3 = self.cli("roundup", "--source", "scar", "--vault-root", str(self.vault))
        self.assertEqual(r3.returncode, 0, r3.stderr)
        self.assertIn("nothing to round up", r3.stdout)

    # 14 --------------------------------------------------------------
    def test_b6b_short_assigned_secrets_quoted_and_bearer(self):
        defect_body = ("token sk-FAKEFAKEFAKEFAKEFAKE1234 and password=hunter2fake "
                       "and Bearer abcdef123456xyz plus api_key: ZZZZ9999fake")
        body = (defect_body +
                " with pwd: ab12 and password=\"my secret pass\" and pass: 9876. "
                "Normal prose: password rules and token count stay readable.")
        res = vault_note.write_note(
            source="hermes", type="lesson", title="secret test", body=body,
            keywords="alpha, bravo, charlie, delta, echo, foxtrot",
            date="2026-12-17T10:00-08:00", vault_root=self.vault)
        self.assertEqual(res["action"], "written")
        self.assertGreaterEqual(res["redacted"], 6)
        note_text = Path(res["path"]).read_text(encoding="utf-8")
        index_text = (self.vault / "Hermes" / "00-INDEX.md").read_text(encoding="utf-8")
        log_text = (self.vault / "Hermes" / "notes" / ".vault-notes.log").read_text(
            encoding="utf-8")
        for secret in ("hunter2fake", "abcdef123456xyz", "ZZZZ9999fake",
                       "ab12", "my secret pass", "9876", "FAKE"):
            self.assertNotIn(secret, note_text, f"secret leaked into note: {secret}")
            self.assertNotIn(secret, index_text, f"secret leaked into index: {secret}")
            self.assertNotIn(secret, log_text, f"secret leaked into log: {secret}")
        self.assertIn("[REDACTED]", note_text)
        self.assertIn("password rules", note_text)
        self.assertIn("token count", note_text)

    # 15 --------------------------------------------------------------
    def test_b6b_secret_in_title_keywords_tags_and_job_id(self):
        res = vault_note.write_note(
            source="hermes", type="lesson",
            title="Leak password=hunter2fake and Bearer abcdef123456xyz",
            body="Body without secrets.",
            keywords="api_key=ZZZZ9999fake, pwd: ab12, alpha, beta, charlie, delta",
            tags="secret=topsecret99, lesson",
            job_id="job-password=hunter2fake",
            date="2026-12-17T10:05-08:00", vault_root=self.vault)
        self.assertEqual(res["action"], "written")
        meta = vault_note.parse_note_file(Path(res["path"]))
        self.assertTrue(5 <= len(meta["keywords"]) <= 10)
        note_text = Path(res["path"]).read_text(encoding="utf-8")
        index_text = (self.vault / "Hermes" / "00-INDEX.md").read_text(encoding="utf-8")
        log_text = (self.vault / "Hermes" / "notes" / ".vault-notes.log").read_text(
            encoding="utf-8")
        name = Path(res["path"]).name
        for secret in ("hunter2fake", "abcdef123456xyz", "ZZZZ9999fake",
                       "ab12", "topsecret99"):
            self.assertNotIn(secret, note_text, f"secret leaked into note: {secret}")
            self.assertNotIn(secret, index_text, f"secret leaked into index: {secret}")
            self.assertNotIn(secret, log_text, f"secret leaked into log: {secret}")
            self.assertNotIn(secret, name, f"secret leaked into filename: {secret}")
            for kw in meta["keywords"]:
                self.assertNotIn(secret, kw)
            for tag in meta["tags"]:
                self.assertNotIn(secret, tag)

    # 16 --------------------------------------------------------------
    def test_b6b_roundup_redacts_secret_in_old_note_and_index(self):
        today = vault_note.dt.date.today().isoformat()
        hermes = self.vault / "Hermes"
        notes = hermes / "notes"
        notes.mkdir(parents=True, exist_ok=True)
        old = notes / f"{today.replace('-', '')}-0100-hermes-lesson-legacy.md"
        old.write_text(
            "---\n"
            f"date: {today}T01:00:00\n"
            "source: hermes\n"
            "type: lesson\n"
            "tags: [\"lesson\"]\n"
            "keywords: [\"legacy\", \"alpha\", \"bravo\", \"charlie\", \"password=hunter2fake\"]\n"
            "job_id: \n"
            "---\n\n"
            "# Legacy password=hunter2fake\n\n"
            "Old note copied password=hunter2fake and Bearer abcdef123456xyz and pwd: ab12.\n",
            encoding="utf-8")
        (hermes / "00-INDEX.md").write_text(
            "# Hermes vault notes index\n\n"
            "| date | source | type | keywords | link |\n"
            "|---|---|---|---|---|\n"
            f"| {today}T01:00:00 | hermes | lesson | legacy, password=hunter2fake | "
            f"[{old.name}](notes/{old.name}) |\n",
            encoding="utf-8")

        res = vault_note.roundup(source="hermes", date=today, vault_root=self.vault)
        self.assertEqual(res["action"], "written")
        roundup_path = Path(res["path"])
        roundup_text = roundup_path.read_text(encoding="utf-8")
        index_text = (hermes / "00-INDEX.md").read_text(encoding="utf-8")
        log_text = (notes / ".vault-notes.log").read_text(encoding="utf-8")
        for secret in ("hunter2fake", "abcdef123456xyz", "ab12"):
            self.assertNotIn(secret, roundup_text, f"secret leaked into roundup: {secret}")
            self.assertNotIn(secret, index_text, f"secret leaked into index: {secret}")
            self.assertNotIn(secret, log_text, f"secret leaked into log: {secret}")
            self.assertNotIn(secret, roundup_path.name)
        meta = vault_note.parse_note_file(roundup_path)
        self.assertIn("roundup", meta["keywords"])
        self.assertGreaterEqual(res["redacted"], 3)

    # 17 --------------------------------------------------------------
    def test_b6b_job_note_redacts_secrets_in_result_and_done(self):
        job = self.tmp / "20261217-030000-secret-job__a1"
        job.mkdir()
        (job / "brief.md").write_text(
            "title: Secret job password=hunter2fake\nkind: coding\n", encoding="utf-8")
        (job / "result.md").write_text(
            "# Secret job result\n\n"
            "Did work with token sk-FAKEFAKEFAKEFAKEFAKE1234 and password=hunter2fake "
            "and Bearer abcdef123456xyz and api_key: ZZZZ9999fake.\n\n"
            "## Lessons\n"
            "- Never log password=hunter2fake or Bearer abcdef123456xyz.\n",
            encoding="utf-8")
        (job / "done.json").write_text(json.dumps({
            "schema": "hermes-done/1", "job_id": job.name, "kind": "coding",
            "status": "complete", "self_score": 9.0, "loops": 5,
            "commits": ["abc1234 [B6] fix password=hunter2fake and pwd: q7"],
            "open_items": ["rotate Bearer abcdef123456xyz", "password=Zx and token: k3"],
        }), encoding="utf-8")
        before = snapshot_tree(job)
        # automatic note: structured fields only (result.md prose is NOT auto-copied)
        res = vault_note_from_job.write_from_job(job, vault_root=self.vault)
        self.assertEqual(snapshot_tree(job), before)
        self.assertEqual(res["job_result"]["action"], "written")
        self.assertIsNone(res["lesson"], "automatic note must not copy result.md prose")
        body = vault_note.parse_note_file(Path(res["job_result"]["path"]))["body"]
        self.assertNotIn("hunter2fake", body)
        self.assertIn("[REDACTED]", body)
        # explicit opt-in still redacts result.md prose + lessons (short secrets included)
        res2 = vault_note_from_job.write_from_job(
            job, vault_root=self.vault, include_summary=True, include_lessons=True, update=True)
        self.assertEqual(snapshot_tree(job), before)
        self.assertIsNotNone(res2["lesson"])
        self.assertEqual(res2["lesson"]["action"], "written")
        all_secrets = ("hunter2fake", "abcdef123456xyz", "ZZZZ9999fake", "FAKE",
                       "q7", "Zx", "k3")
        paths = [
            Path(res["job_result"]["path"]), Path(res2["lesson"]["path"]),
            self.vault / "Hermes" / "00-INDEX.md",
            self.vault / "Hermes" / "notes" / ".vault-notes.log",
        ]
        for p in paths:
            text = p.read_text(encoding="utf-8")
            for secret in all_secrets:
                self.assertNotIn(secret, text, f"secret leaked into {p.name}: {secret}")
                self.assertNotIn(secret, p.name)
        for key in ("job_result", "lesson"):
            for kw in res2[key]["keywords"]:
                for secret in all_secrets:
                    self.assertNotIn(secret, kw)
        for lesson in res2["lessons_found"]:
            for secret in all_secrets:
                self.assertNotIn(secret, lesson)


    # 18 --------------------------------------------------------------
    def test_b5_short_assigned_secrets_any_nonempty_value(self):
        body = ("Assignments: password=ab pwd: q7 pass: z9 token: k3 secret: m5 "
                "api_key=w2 Bearer abc. Prose: password rules and token count and "
                "Bearer tokens stay readable.")
        res = vault_note.write_note(
            source="hermes", type="lesson", title="short secrets", body=body,
            keywords="alpha, bravo, charlie, delta, echo, foxtrot",
            date="2026-12-17T11:00-08:00", vault_root=self.vault)
        self.assertEqual(res["action"], "written")
        self.assertGreaterEqual(res["redacted"], 7, "all 7 short assigned/Bearer secrets redacted")
        note_text = Path(res["path"]).read_text(encoding="utf-8")
        index_text = (self.vault / "Hermes" / "00-INDEX.md").read_text(encoding="utf-8")
        assign_line = next(ln for ln in note_text.splitlines() if ln.startswith("Assignments"))
        self.assertEqual(assign_line.count("[REDACTED]"), 7,
                         f"expected 7 redactions in the assignments line: {assign_line}")
        for secret in ("=ab", "pwd: q7", "pass: z9", "token: k3", "secret: m5",
                       "api_key=w2", "Bearer abc"):
            self.assertNotIn(secret, note_text)
            self.assertNotIn(secret, index_text)
        self.assertIn("password rules", note_text)
        self.assertIn("token count", note_text)
        self.assertIn("Bearer tokens", note_text)
        self.assertIn("[REDACTED]", note_text)

    # 19 --------------------------------------------------------------
    def test_b5_real_retard_brain_index_temp_copy_readonly(self):
        real = Path(r"C:\Users\skyla\Documents\HermesVault\00-RETARD-BRAIN\00-INDEX.md")
        if not real.is_file():
            self.skipTest(f"real index missing: {real}")
        live_hash = hashlib.sha256(real.read_bytes()).hexdigest()
        brain = self.vault / "00-RETARD-BRAIN"
        brain.mkdir(parents=True)
        copy = brain / "00-INDEX.md"
        shutil.copyfile(real, copy)  # %TEMP% copy only; the live file is only read
        copy_hash = hashlib.sha256(copy.read_bytes()).hexdigest()
        self.assertEqual(live_hash, copy_hash)

        rows = vault_note.parse_wikilink_index(copy, self.vault)
        self.assertGreaterEqual(len(rows), 11, "table files 01-10 + appended bullet notes parsed")
        links = {r["link"] for r in rows}
        self.assertIn("00-RETARD-BRAIN/01-BOSS-PROFILE-AND-LIFE", links)
        self.assertIn("11-HERMES-ROUTER-AND-BUDGET", links)
        self.assertIn("2026-12-17-no-admin-prompts-all-machines", links)
        row = next(r for r in rows if r["link"] == "2026-12-17-no-admin-prompts-all-machines")
        self.assertIn("admin", row["tags"])
        self.assertIn("uac", row["keywords"])
        self.assertIn("no admin/uac", row["description"].lower())

        r = self.cli("search", "calcpad", "--limit", "5", "--vault-root", str(self.vault))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("04-PROJECT-CALCPAD", r.stdout)
        self.assertIn("00-RETARD-BRAIN/00-INDEX.md", r.stdout)
        r = self.cli("search", "admin uac installs", "--limit", "5", "--vault-root", str(self.vault))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("2026-12-17-no-admin-prompts-all-machines", r.stdout)
        r = self.cli("search", "hermes router budget", "--limit", "5", "--vault-root", str(self.vault))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("11-HERMES-ROUTER-AND-BUDGET", r.stdout)
        self.assertEqual(hashlib.sha256(copy.read_bytes()).hexdigest(), copy_hash,
                         "searching must never modify the index file")
        self.assertEqual(hashlib.sha256(real.read_bytes()).hexdigest(), live_hash,
                         "live index must stay untouched")

    # 20 --------------------------------------------------------------
    def test_b5_representative_wikilink_fixture_and_write_isolation(self):
        brain = self.vault / "00-RETARD-BRAIN"
        (brain).mkdir(parents=True)
        (brain / "04-PROJECT-CALCPAD.md").write_text("# calcpad\n", encoding="utf-8")
        (self.vault / "03-NOTES").mkdir()
        (self.vault / "03-NOTES" / "11-HERMES-ROUTER-AND-BUDGET.md").write_text(
            "# router\n", encoding="utf-8")
        fixture = (
            "---\r\nupdated: 2026-12-13\r\ntags: [index, retard-brain]\r\n---\r\n\r\n"
            "# Retard Brain - Master Index\r\n\r\n"
            "| # | File | What's inside |\r\n|---|---|---|\r\n"
            "| 04 | [[00-RETARD-BRAIN/04-PROJECT-CALCPAD]] | CalcPad spec, storage and R2 media |\r\n\r\n"
            "- [[11-HERMES-ROUTER-AND-BUDGET]] - Hermes router and budget guard (2026-12-14)\r\n"
            "- [[2026-12-17-no-admin-prompts-all-machines]]: no admin/UAC prompts on machines "
            "(tags: admin, uac, installs)\r\n")
        idx = brain / "00-INDEX.md"
        idx.write_bytes(fixture.encode("utf-8"))
        before = idx.read_bytes()

        rows = vault_note.parse_wikilink_index(idx, self.vault)
        self.assertEqual([r["link"] for r in rows], [
            "00-RETARD-BRAIN/04-PROJECT-CALCPAD", "11-HERMES-ROUTER-AND-BUDGET",
            "2026-12-17-no-admin-prompts-all-machines"])
        self.assertEqual(rows[0]["date"], "2026-12-13")
        self.assertEqual(rows[0]["source"], "retard-brain")
        self.assertTrue(rows[0]["abs_path"].lower().endswith("04-project-calcpad.md"))
        self.assertTrue(Path(rows[0]["abs_path"]).is_file())
        self.assertTrue(Path(rows[1]["abs_path"]).is_file(), "shortest-path wikilink resolves")
        self.assertEqual(rows[2]["tags"], ["admin", "uac", "installs"])
        hits = vault_note.search_notes("admin uac", vault_root=self.vault)
        self.assertEqual(hits[0][1]["link"], "2026-12-17-no-admin-prompts-all-machines")
        hits = vault_note.search_notes("calcpad r2", vault_root=self.vault)
        self.assertEqual(hits[0][1]["link"], "00-RETARD-BRAIN/04-PROJECT-CALCPAD")

        # writing notes goes to Hermes/00-INDEX.md only; the Retard-Brain index stays byte-identical
        res = vault_note.write_note(
            source="hermes", type="fact", title="Isolation note", body="Body.",
            keywords="isolation, alpha, beta, gamma, delta",
            date="2026-12-17T12:00-08:00", vault_root=self.vault)
        self.assertEqual(res["action"], "written")
        self.assertEqual(idx.read_bytes(), before)
        self.assertTrue((self.vault / "Hermes" / "00-INDEX.md").is_file())
        with self.assertRaises(ValueError):
            vault_note._apply_index_update(
                {"index": idx, "hermes": self.vault / "Hermes"}, {"link": "x", "date": ""}, 10)


if __name__ == "__main__":
    unittest.main(verbosity=2)
