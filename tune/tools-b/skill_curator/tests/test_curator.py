#!/usr/bin/env python3
"""test_curator.py - plain-python tests for the nightly skill curator (B3).

Runs everything on a %TEMP% copy of the deployed skills pack. Never touches the
real skills, state, backups or reports (each test gets its own temp dirs and
passes --inbox/--state/--backups/--reports/--no-mirror).

Run:  python C:\\AI\\shared\\hermes-tuning\\tools-B\\skill_curator\\tests\\test_curator.py
"""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CURATOR_DIR = Path(__file__).resolve().parent.parent
CURATOR = CURATOR_DIR / "curator.py"
ADD_LESSON = CURATOR_DIR.parent / "add_lesson.py"
SELFTEST = CURATOR_DIR / "selftest.py"
DEPLOYED_SKILLS = Path(r"C:\hermes\home\profiles\hermes-tune\skills\tuning")
PY = sys.executable


def tree_hashes(root: Path) -> dict[str, str]:
    out = {}
    for p in sorted(Path(root).rglob("*")):
        if p.is_file():
            out[p.relative_to(root).as_posix()] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def run_curator(skills_root: Path, tmp: Path, *extra: str, inbox: Path | None = None, config: Path | None = None):
    args = [PY, str(CURATOR), "--skills-root", str(skills_root), "--no-llm", "--no-mirror",
            "--inbox", str(inbox or tmp / "inbox"),
            "--state", str(tmp / "state.json"),
            "--backups", str(tmp / "backups"),
            "--reports", str(tmp / "reports"), "--cases", str(CURATOR_DIR / "cases"),
            "--config", str(config or (CURATOR_DIR / "config.json")), *extra]
    return subprocess.run(args, capture_output=True, text=True)


def write_lesson(inbox: Path, name: str, lesson: str, hint: str = "", ts: str = "2026-12-16T23:00:00-08:00"):
    inbox.mkdir(parents=True, exist_ok=True)
    obj = {"ts": ts, "job_id": name, "kind": "test", "source": "review", "lesson": lesson, "skill_hint": hint}
    with open(inbox / f"{name}.jsonl", "a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(obj) + "\n")


class CuratorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="curator-test-"))
        self.skills = self.tmp / "skills"
        shutil.copytree(DEPLOYED_SKILLS, self.skills)
        self.inbox = self.tmp / "inbox"
        self.inbox.mkdir()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    # 1 ------------------------------------------------------------------
    def test_01_dry_run_changes_nothing(self):
        write_lesson(self.inbox, "dry-a", "staging sandbox widgets must persist under widget ledger when saving a skill", "job-runbook")
        write_lesson(self.inbox, "dry-b", "staging sandbox widgets persist under the widget ledger before saving any skill", "job-runbook")
        before = tree_hashes(self.skills)
        r = run_curator(self.skills, self.tmp, "--dry-run")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("DRY_RUN", r.stdout)
        self.assertEqual(before, tree_hashes(self.skills), "dry run changed skill files")
        self.assertFalse((self.tmp / "state.json").exists(), "dry run wrote state")
        self.assertFalse((self.tmp / "backups").exists(), "dry run wrote backups")
        self.assertFalse((self.tmp / "reports").exists(), "dry run wrote reports")
        print("  ok dry-run changed nothing (hashes identical, no state/backups/reports)")

    # 2 ------------------------------------------------------------------
    def test_02_good_patch_applies_with_backup(self):
        write_lesson(self.inbox, "good-a", "widget ledger counts must be copied into the widget manifest before the nightly export runs", "job-runbook")
        write_lesson(self.inbox, "good-b", "the widget manifest missed widget ledger counts before the nightly export; copy widget ledger counts into the manifest first", "job-runbook")
        before = tree_hashes(self.skills)
        r = run_curator(self.skills, self.tmp)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("[APPLIED] job-runbook", r.stdout, r.stdout)
        text = (self.skills / "job-runbook" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("widget ledger", text.lower())
        self.assertIn("## Curated rules (auto)", text)
        self.assertLessEqual(len(text.encode("utf-8")), 8000)
        # backup exists with a sha256 manifest matching the PRE-patch version
        runs = [d for d in (self.tmp / "backups").iterdir() if d.is_dir()]
        self.assertEqual(len(runs), 1, runs)
        man = json.loads((runs[0] / "job-runbook" / "manifest.json").read_text(encoding="utf-8"))
        self.assertIn("SKILL.md", man["files"])
        self.assertEqual(man["files"]["SKILL.md"], before["job-runbook/SKILL.md"])
        # selftest score did not go down
        st = subprocess.run([PY, str(SELFTEST), str(self.skills / "job-runbook")], capture_output=True, text=True)
        self.assertEqual(st.returncode, 0, st.stdout + st.stderr)
        score = int(st.stdout.split("score=")[1].split("/")[0])
        self.assertEqual(score, 100, st.stdout)
        # a second run with the same inbox does nothing (lessons already processed)
        r2 = run_curator(self.skills, self.tmp)
        self.assertIn("new=0", r2.stdout, r2.stdout)
        print("  ok good patch APPLIED, backup manifest matches pre-patch sha256, score 100")

    # 3 ------------------------------------------------------------------
    def test_03_force_worse_rolls_back(self):
        before = tree_hashes(self.skills)
        r = run_curator(self.skills, self.tmp, "--force-worse")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("[ROLLBACK]", r.stdout, r.stdout)
        self.assertIn("match manifest", r.stdout)
        self.assertEqual(before, tree_hashes(self.skills), "rollback did not restore original hashes")
        runs = [d for d in (self.tmp / "backups").iterdir() if d.is_dir()]
        man = json.loads((runs[0] / "game-design-doc" / "manifest.json").read_text(encoding="utf-8"))
        for rel, sha in man["files"].items():
            self.assertEqual(sha, hashlib.sha256((self.skills / "game-design-doc" / rel).read_bytes()).hexdigest())
        print("  ok --force-worse rolled back; restored hashes match backup manifest")

    # 4 ------------------------------------------------------------------
    def test_04_oversize_patch_rejected_by_cap(self):
        # system-map is 7972 bytes, any bullet pushes it over the 8000-byte cap
        size = (self.skills / "system-map" / "SKILL.md").stat().st_size
        self.assertGreater(size, 7600, f"fixture expectation: system-map near cap, got {size}")
        write_lesson(self.inbox, "cap-a", "zebra quartzing flurbicated widgets must never exceed the physical cap test phrase alpha", "system-map")
        write_lesson(self.inbox, "cap-b", "zebra quartzing flurbicated widgets exceed the physical cap test phrase alpha again", "system-map")
        before = tree_hashes(self.skills)
        r = run_curator(self.skills, self.tmp)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("REJECTED_CAP", r.stdout, r.stdout)
        self.assertEqual(before, tree_hashes(self.skills), "cap rejection still changed files")
        print("  ok oversize patch REJECTED_CAP; system-map unchanged")

    # 5 ------------------------------------------------------------------
    def test_05_staging_bad_meta_and_test_skill_rejected(self):
        st = self.skills / "_staging"
        # (a) invalid meta: missing keys / bad source
        bad = st / "bad-meta-skill"
        bad.mkdir(parents=True)
        (bad / "SKILL.md").write_text("---\nname: bad-meta-skill\ndescription: Bad meta skill.\n---\n# x\n- y\n", encoding="utf-8")
        (bad / "meta.json").write_text(json.dumps({"source": "guess", "calls": "many"}), encoding="utf-8")
        # (b) 1-call guard test skill
        one = st / "one-call-guard"
        one.mkdir(parents=True)
        (one / "SKILL.md").write_text("---\nname: one-call-guard\ndescription: One call guard test skill.\n---\n# x\n- y\n", encoding="utf-8")
        (one / "meta.json").write_text(json.dumps({"source": "job", "job_id": "guard-1", "calls": 1,
                                                   "verified": True, "owner_skill": ""}), encoding="utf-8")
        # (c) no meta.json at all
        nometa = st / "no-meta-skill"
        nometa.mkdir(parents=True)
        (nometa / "SKILL.md").write_text("---\nname: no-meta-skill\ndescription: No meta skill.\n---\n# x\n- y\n", encoding="utf-8")
        r = run_curator(self.skills, self.tmp)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(r.stdout.count("STAGING_REJECTED"), 3, r.stdout)
        self.assertIn("calls 1 < 10", r.stdout)
        for name in ("bad-meta-skill", "one-call-guard", "no-meta-skill"):
            self.assertFalse((self.skills / name).exists(), f"{name} was promoted")
            self.assertFalse((st / name).exists(), f"{name} still in _staging")
        moved = list((self.tmp / "backups").glob("*/_staging_rejected/*"))
        self.assertEqual(len(moved), 3, moved)
        print("  ok staging: bad meta, missing meta and 1-call skill rejected and moved to backups")

    # 6 ------------------------------------------------------------------
    def test_06_staging_valid_promoted_and_duplicate_merged(self):
        st = self.skills / "_staging"
        good = st / "temp-harness-tip"
        good.mkdir(parents=True)
        (good / "SKILL.md").write_text(
            "---\nname: temp-harness-tip\ndescription: Temporary harness tip from a verified job.\n---\n"
            "# Temp harness tip\n\n- Check the harness exit code before reading its report.\n", encoding="utf-8")
        (good / "meta.json").write_text(json.dumps({"source": "job", "job_id": "job-42", "calls": 24,
                                                    "verified": True, "owner_skill": ""}), encoding="utf-8")
        dup = st / "job-runbook-dup"
        dup.mkdir(parents=True)
        (dup / "SKILL.md").write_text(
            "---\nname: job-runbook-dup\ndescription: Duplicate lesson for job-runbook.\n---\n"
            "# dup\n\n- Always verify the job runbook checklist item before closing the job.\n", encoding="utf-8")
        (dup / "meta.json").write_text(json.dumps({"source": "review", "job_id": "job-43", "calls": 12,
                                                   "verified": True, "owner_skill": "job-runbook"}), encoding="utf-8")
        r = run_curator(self.skills, self.tmp)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("STAGING_PROMOTED", r.stdout, r.stdout)
        self.assertTrue((self.skills / "temp-harness-tip" / "SKILL.md").is_file())
        self.assertFalse(good.exists())
        self.assertIn("STAGING_MERGED", r.stdout, r.stdout)
        self.assertIn("verify the job runbook checklist item", (self.skills / "job-runbook" / "SKILL.md").read_text(encoding="utf-8", errors="replace").lower())
        self.assertFalse(dup.exists())
        # backup of job-runbook exists before the merge write
        self.assertTrue(list((self.tmp / "backups").glob("*/job-runbook/manifest.json")))
        print("  ok staging: valid skill promoted, duplicate merged through guards")

    # 7 ------------------------------------------------------------------
    def test_07_root_outside_profile_or_temp_refused(self):
        outside = Path(r"C:\AI\shared\hermes-tuning\repo-B")  # inside repo-B, not profile or %TEMP%
        r = subprocess.run([PY, str(CURATOR), "--skills-root", str(outside), "--dry-run", "--no-llm"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("REFUSED", r.stdout)
        print("  ok skills root outside profile/%TEMP% refused (exit 2)")

    # 8 ------------------------------------------------------------------
    def test_08_add_lesson_validation(self):
        inbox = self.tmp / "al-inbox"
        ok = subprocess.run([PY, str(ADD_LESSON), "--job-id", "job-9", "--kind", "game-build", "--source", "review",
                             "--lesson", "first lesson line", "--lesson", "second lesson line",
                             "--skill-hint", "job-runbook", "--inbox", str(inbox)], capture_output=True, text=True)
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
        lines = (inbox / "job-9.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 2)
        rec = json.loads(lines[0])
        self.assertEqual(set(rec), {"ts", "job_id", "kind", "source", "lesson", "skill_hint"})
        bad_long = subprocess.run([PY, str(ADD_LESSON), "--job-id", "job-10", "--kind", "k", "--source", "review",
                                   "--lesson", "x" * 301, "--inbox", str(inbox)], capture_output=True, text=True)
        self.assertEqual(bad_long.returncode, 2)
        self.assertIn("301 chars", bad_long.stdout)
        bad_src = subprocess.run([PY, str(ADD_LESSON), "--job-id", "job-11", "--kind", "k", "--source", "nope",
                                  "--lesson", "x", "--inbox", str(inbox)], capture_output=True, text=True)
        self.assertEqual(bad_src.returncode, 2)
        too_many = subprocess.run([PY, str(ADD_LESSON), "--job-id", "job-12", "--kind", "k", "--source", "boss",
                                   "--lesson", "a", "--lesson", "b", "--lesson", "c", "--lesson", "d",
                                   "--inbox", str(inbox)], capture_output=True, text=True)
        self.assertEqual(too_many.returncode, 2)
        self.assertFalse((inbox / "job-10.jsonl").exists() or (inbox / "job-11.jsonl").exists())
        print("  ok add_lesson: 2 lines accepted, 301-char / bad-source / 4-lesson calls refused")

    # 10 -----------------------------------------------------------------
    def test_10_two_patches_same_skill_keep_prerun_backup(self):
        # two different clusters targeting the same skill in one run: the backup must keep
        # the pre-run version (first backup wins), and both bullets must land.
        write_lesson(self.inbox, "two-a", "quux pipeline latency probes must log quux milestone timings for every stage", "self-check-before-submit")
        write_lesson(self.inbox, "two-b", "the quux pipeline latency probes missed quux milestone timings; log them for every stage", "self-check-before-submit")
        write_lesson(self.inbox, "two-c", "beveled grommet checks must record the grommet torque value in the checklist json", "self-check-before-submit")
        write_lesson(self.inbox, "two-d", "grommet torque value was missing from the checklist json; record beveled grommet checks every time", "self-check-before-submit")
        before = tree_hashes(self.skills)
        r = run_curator(self.skills, self.tmp)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(r.stdout.count("[APPLIED] self-check-before-submit"), 2, r.stdout)
        text = (self.skills / "self-check-before-submit" / "SKILL.md").read_text(encoding="utf-8").lower()
        self.assertIn("quux", text)
        self.assertIn("grommet", text)
        runs = [d for d in (self.tmp / "backups").iterdir() if d.is_dir()]
        man = json.loads((runs[0] / "self-check-before-submit" / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(man["files"]["SKILL.md"], before["self-check-before-submit/SKILL.md"])
        print("  ok two patches to one skill: both applied, single pre-run backup kept")

    # 11 -----------------------------------------------------------------
    def test_11_rerun_after_state_reset_reports_covered_not_duplicate(self):
        write_lesson(self.inbox, "idem-a", "wombat retry counters must reset after every published upload batch succeeds", "job-runbook")
        write_lesson(self.inbox, "idem-b", "reset wombat retry counters once a published upload batch succeeds, never before", "job-runbook")
        r = run_curator(self.skills, self.tmp)
        self.assertIn("[APPLIED] job-runbook", r.stdout, r.stdout)
        once = (self.skills / "job-runbook" / "SKILL.md").read_text(encoding="utf-8")
        (self.tmp / "state.json").unlink()  # as if state were lost / a second machine ran
        r2 = run_curator(self.skills, self.tmp)
        self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
        self.assertIn("[COVERED] job-runbook", r2.stdout, r2.stdout)
        self.assertNotIn("[APPLIED]", r2.stdout)
        self.assertEqual(once, (self.skills / "job-runbook" / "SKILL.md").read_text(encoding="utf-8"))
        print("  ok state reset: lesson reported COVERED, skill not patched twice")

    # 12 -----------------------------------------------------------------
    def test_12_backup_prune_keeps_last_14(self):
        bdir = self.tmp / "backups"
        for i in range(15):
            (bdir / f"20260101-0000{i:02d}" / "dummy").mkdir(parents=True)
        write_lesson(self.inbox, "pr-a", "narwhal checksum tables must be regenerated after the schema export finishes", "job-runbook")
        write_lesson(self.inbox, "pr-b", "regenerate narwhal checksum tables when the schema export finishes, not before", "job-runbook")
        r = run_curator(self.skills, self.tmp)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        runs = sorted(d.name for d in bdir.iterdir() if d.is_dir() and len(d.name) == 15)
        self.assertEqual(len(runs), 14, runs)
        self.assertNotIn("20260101-000000", runs)
        self.assertNotIn("20260101-000001", runs)
        self.assertIn("20260101-000002", runs)
        print("  ok backup prune: 15 old + 1 new -> 14 kept, oldest 2 removed")

    # 13 -----------------------------------------------------------------
    def test_13_pack_cap_rejects_patch(self):
        cfg = json.loads((CURATOR_DIR / "config.json").read_text(encoding="utf-8"))
        cur_pack = sum(p.stat().st_size for p in self.skills.glob("*/SKILL.md"))
        cfg["max_pack_bytes"] = cur_pack + 10  # room for only a tiny patch
        cfgp = self.tmp / "tiny-config.json"
        cfgp.write_text(json.dumps(cfg), encoding="utf-8")
        write_lesson(self.inbox, "pk-a", "kestrel ledger snapshots must be archived to the winter vault directory nightly", "job-runbook")
        write_lesson(self.inbox, "pk-b", "nightly archive kestrel ledger snapshots into the winter vault directory", "job-runbook")
        before = tree_hashes(self.skills)
        r = run_curator(self.skills, self.tmp, config=cfgp)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("REJECTED_CAP", r.stdout, r.stdout)
        self.assertIn("pack cap", r.stdout, r.stdout)
        self.assertEqual(before, tree_hashes(self.skills))
        print("  ok pack cap: patch REJECTED_CAP (pack cap), skills unchanged")

    # 14 -----------------------------------------------------------------
    def test_14_since_skips_older_lessons(self):
        write_lesson(self.inbox, "old-a", "osprey port reservations must be logged before writing any new brief", "job-runbook", ts="2026-12-16T20:00:00-08:00")
        write_lesson(self.inbox, "old-b", "log osprey port reservations before writing a new brief", "job-runbook", ts="2026-12-16T20:05:00-08:00")
        write_lesson(self.inbox, "new-a", "pelican queue counters must be reset after the nightly drain completes", "game-design-doc", ts="2026-12-16T23:00:00-08:00")
        write_lesson(self.inbox, "new-b", "reset pelican queue counters when the nightly drain completes", "game-design-doc", ts="2026-12-16T23:05:00-08:00")
        r = run_curator(self.skills, self.tmp, "--since", "2026-12-16T22:00:00-08:00")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("new=2", r.stdout, r.stdout)
        self.assertIn("[APPLIED] game-design-doc", r.stdout, r.stdout)
        self.assertNotIn("job-runbook", r.stdout)
        self.assertNotIn("osprey", (self.skills / "job-runbook" / "SKILL.md").read_text(encoding="utf-8"))
        print("  ok --since: only lessons newer than the cutoff are processed")

    # 15 -----------------------------------------------------------------
    def test_15_staging_duplicate_over_cap_rejected_to_backup(self):
        st = self.skills / "_staging" / "system-map-dup"
        st.mkdir(parents=True)
        (st / "SKILL.md").write_text(
            "---\nname: system-map-dup\ndescription: Duplicate system-map lesson.\n---\n"
            "# dup\n\n- Always name the router config file path when describing model routing changes.\n",
            encoding="utf-8")
        (st / "meta.json").write_text(json.dumps({"source": "review", "job_id": "job-7", "calls": 15,
                                                  "verified": True, "owner_skill": "system-map"}), encoding="utf-8")
        before = tree_hashes(self.skills / "system-map")
        r = run_curator(self.skills, self.tmp)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("STAGING_MERGE_REJECTED_CAP", r.stdout, r.stdout)
        self.assertEqual(before, tree_hashes(self.skills / "system-map"), "system-map changed after cap rejection")
        self.assertFalse(st.exists())
        self.assertTrue(list((self.tmp / "backups").glob("*/_staging_rejected/system-map-dup/SKILL.md")))
        print("  ok staging duplicate merge over cap: rejected, owner unchanged, staged moved to backup")

    # 16 -----------------------------------------------------------------
    def test_16_unmatched_cluster_falls_back_to_new_rule_line(self):
        write_lesson(self.inbox, "fb-a", "zqxw vuyt srqp lkji plmn okij uhtg rdca mkjh", "totally-unknown-topic")
        write_lesson(self.inbox, "fb-b", "zqxw vuyt srqp lkji plmn okij uhtg rdca mkjh again", "totally-unknown-topic")
        before = tree_hashes(self.skills / "job-runbook")
        r = run_curator(self.skills, self.tmp)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("[APPLIED] job-runbook", r.stdout, r.stdout)
        rep = json.loads(next((self.tmp / "reports").glob("*.json")).read_text(encoding="utf-8"))
        self.assertEqual(rep["clusters"][0]["target_reason"], "new rule line (fallback)")
        text = (self.skills / "job-runbook" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("zqxw", text)
        self.assertNotEqual(before["SKILL.md"], tree_hashes(self.skills / "job-runbook")["SKILL.md"])
        print("  ok unmatched cluster -> new rule line on fallback skill job-runbook")

    # 17 -----------------------------------------------------------------
    def test_17_bad_inbox_lines_skipped_and_not_counted_as_repeat(self):
        self.inbox.mkdir(parents=True, exist_ok=True)
        good = {"ts": "2026-12-16T23:00:00-08:00", "job_id": "j-dup", "kind": "k", "source": "review",
                "lesson": "condor backfill cursors must be flushed before the warehouse snapshot starts", "skill_hint": "job-runbook"}
        with open(self.inbox / "messy.jsonl", "w", encoding="utf-8", newline="\n") as fh:
            fh.write("{not json\n")
            fh.write(json.dumps({"ts": "x", "job_id": "j1", "kind": "k", "source": "review"}) + "\n")
            fh.write(json.dumps({"ts": "x", "job_id": "j2", "kind": "k", "source": "review", "lesson": "z" * 1500}) + "\n")
            fh.write(json.dumps(good) + "\n")
            fh.write(json.dumps(good) + "\n")  # exact duplicate line
        before = tree_hashes(self.skills)
        r = run_curator(self.skills, self.tmp)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("new=1", r.stdout, r.stdout)
        self.assertNotIn("[APPLIED]", r.stdout)
        rep = json.loads(next((self.tmp / "reports").glob("*.json")).read_text(encoding="utf-8"))
        self.assertEqual(len(rep["inbox"]["malformed"]), 4, rep["inbox"]["malformed"])
        self.assertEqual(rep["clusters"][0]["status"], "waiting")
        self.assertEqual(before, tree_hashes(self.skills))
        print("  ok inbox: bad JSON, missing lesson, 1500-char lesson and duplicate line skipped; single waits")

    # 18 -----------------------------------------------------------------
    def test_18_sibling_staging_folder_also_scanned(self):
        sib = self.tmp / "_staging" / "demo-skill"
        sib.mkdir(parents=True)
        (sib / "SKILL.md").write_text(
            "---\nname: demo-skill\ndescription: Demo staged skill for the sibling staging folder.\n---\n"
            "# Demo\n\n- Keep the demo ledger numbers in demo-ledger.json before writing the summary.\n",
            encoding="utf-8")
        (sib / "meta.json").write_text(json.dumps({"source": "job", "job_id": "job-9", "calls": 12,
                                                   "verified": True, "owner_skill": ""}), encoding="utf-8")
        r = run_curator(self.skills, self.tmp)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("demo-skill", r.stdout, r.stdout)
        self.assertTrue((self.skills / "demo-skill" / "SKILL.md").is_file() or "PROMOTED" in r.stdout or "REJECTED" in r.stdout)
        print("  ok sibling skills/_staging folder is scanned too:", r.stdout.strip().splitlines()[-2][:120])

    # 9 ------------------------------------------------------------------
    def test_09_skill_save_rules_skill_present_and_linted(self):
        rules = DEPLOYED_SKILLS / "skill-save-rules" / "SKILL.md"
        text = rules.read_text(encoding="utf-8")
        for phrase in ("10+ calls", "_staging", "meta.json", "Boss correction", "Auto-rollback"):
            self.assertIn(phrase, text, f"skill-save-rules missing {phrase!r}")
        r = subprocess.run([PY, str(SELFTEST), str(rules.parent)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("score=100", r.stdout, r.stdout)
        print("  ok skill-save-rules deployed, lint clean, score 100")


    # 19 -----------------------------------------------------------------
    def test_19_live_skills_roots_allowlist_default_off(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("curator_mod", CURATOR)
        cm = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cm)
        default_cfg = cm.load_config(CURATOR_DIR / "config.json")
        self.assertIs(default_cfg["live_roots_enabled"], False)
        for root in (Path(r"C:\hermes\home\skills"), Path(r"C:\hermes\home\skills\tuning"),
                     Path(r"C:\hermes\home\profiles\hermes-slave\skills"),
                     Path(r"C:\hermes\home\profiles\hermes-slave\skills\tuning")):
            self.assertFalse(cm.root_allowed(root, default_cfg), f"{root} must be refused by default")
            self.assertFalse(cm.root_allowed(root), f"{root} must be refused with no cfg")
        self.assertTrue(cm.root_allowed(self.skills, default_cfg))
        self.assertTrue(cm.root_allowed(cm.PROFILE_ROOT / "skills" / "tuning", default_cfg))
        on = dict(default_cfg, live_roots_enabled=True)
        self.assertTrue(cm.root_allowed(Path(r"C:\hermes\home\skills"), on))
        self.assertTrue(cm.root_allowed(Path(r"C:\hermes\home\skills\tuning"), on))
        self.assertTrue(cm.root_allowed(Path(r"C:\hermes\home\profiles\hermes-slave\skills"), on))
        self.assertTrue(cm.root_allowed(Path(r"C:\hermes\home\profiles\hermes-slave\skills\tuning"), on))
        for bad in (Path(r"C:\hermes\home\profiles\hermes-tune-evil\skills"),
                    Path(r"C:\hermes\home\skills-evil"),
                    Path(r"C:\AI\shared\hermes-tuning\repo-B"),
                    Path(r"C:\Windows\System32")):
            self.assertFalse(cm.root_allowed(bad, on), f"{bad} must stay refused even when enabled")
        # the config list can only SELECT among the two exact known roots, never widen
        evil = dict(on, live_roots=[r"C:\Windows", r"C:\hermes\home\skills\..\..\Windows"])
        self.assertFalse(cm.root_allowed(Path(r"C:\Windows\System32"), evil))
        self.assertFalse(cm.root_allowed(Path(r"C:\hermes\home\skills"), evil))
        pick = dict(on, live_roots=[r"C:\hermes\home\skills"])
        self.assertTrue(cm.root_allowed(Path(r"C:\hermes\home\skills"), pick))
        self.assertFalse(cm.root_allowed(Path(r"C:\hermes\home\profiles\hermes-slave\skills"), pick))
        print("  ok live skills allowlist: default off, exact roots only when flipped")

    # 20 -----------------------------------------------------------------
    def test_20_cli_refuses_outside_root_even_when_live_roots_enabled(self):
        outside = Path(r"C:\AI\shared\hermes-tuning\repo-B")
        r = subprocess.run([PY, str(CURATOR), "--skills-root", str(outside), "--dry-run", "--no-llm"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)
        self.assertIn("REFUSED", r.stdout)
        cfg = dict(json.loads((CURATOR_DIR / "config.json").read_text(encoding="utf-8")), live_roots_enabled=True)
        cpath = self.tmp / "cfg-on.json"
        cpath.write_text(json.dumps(cfg), encoding="utf-8")
        r = subprocess.run([PY, str(CURATOR), "--skills-root", str(outside), "--dry-run", "--no-llm",
                            "--config", str(cpath)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)
        self.assertIn("REFUSED", r.stdout)
        r = run_curator(self.skills, self.tmp, "--dry-run", config=cpath)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        print("  ok CLI refuses arbitrary root even with live_roots_enabled; temp copy still runs")

    # 21 -----------------------------------------------------------------
    def test_21_production_equivalent_ps1_on_temp_copy_of_live_skills_and_rollback(self):
        # temp COPY of parts of the REAL live default-profile skills folder (read-only source):
        # the live `productivity` category + the tuning pack copied where merge will place it
        live_skills = Path(r"C:\hermes\home\skills")
        live_src = live_skills / "productivity"
        if not live_src.is_dir() or not DEPLOYED_SKILLS.is_dir():
            self.skipTest("live productivity skills or tuning pack not present")
        copy_root = self.tmp / "live-copy" / "skills"
        shutil.copytree(live_src, copy_root / "productivity")
        shutil.copytree(DEPLOYED_SKILLS, copy_root / "tuning")
        before = tree_hashes(copy_root / "tuning")
        live_before = tree_hashes(live_src)
        live_skills_before = sorted(p.name for p in live_skills.iterdir())
        cfg = dict(json.loads((CURATOR_DIR / "config.json").read_text(encoding="utf-8")), live_roots_enabled=True)
        cpath = self.tmp / "cfg-on.json"
        cpath.write_text(json.dumps(cfg), encoding="utf-8")
        ps1 = CURATOR_DIR.parent.parent / "proposed-live" / "nightly-curator.ps1"
        if not ps1.is_file():
            ps1 = Path(r"C:\AI\shared\hermes-tuning\repo-B\tune\proposed-live\nightly-curator.ps1")
        logdir = self.tmp / "logs"

        def ps_run(tag, *flags):
            return subprocess.run(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps1),
                 "-SkillsRoot", str(copy_root / "tuning"), "-Curator", str(CURATOR),
                 "-LogDir", str(logdir), "-Config", str(cpath),
                 "-Inbox", str(self.inbox), "-State", str(self.tmp / f"ps-state-{tag}.json"),
                 "-Backups", str(self.tmp / f"ps-backups-{tag}"),
                 "-Reports", str(self.tmp / f"ps-reports-{tag}"), "-NoMirror", "-NoLlm", *flags],
                capture_output=True, text=True)

        # scheduled shape + --force-worse: APPLIED then selftest worse -> auto ROLLBACK, hashes restored
        write_lesson(self.inbox, "rb-a", "widget ledger counts must be copied into the widget manifest before the nightly export runs", "job-runbook")
        write_lesson(self.inbox, "rb-b", "the widget manifest missed widget ledger counts before the nightly export; copy widget ledger counts into the manifest first", "job-runbook")
        r = ps_run("rb", "-ForceWorse")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        log = (logdir / ("curator-" + __import__("datetime").date.today().isoformat() + ".log")).read_text(encoding="utf-8")
        self.assertIn("start curator skills-root=", log)
        self.assertIn("[ROLLBACK]", log)
        self.assertIn("match manifest", log)
        self.assertIn("exit 0", log)
        self.assertEqual(before, tree_hashes(copy_root / "tuning"), "rollback must restore the temp copy byte-for-byte")
        self.assertTrue(list((self.tmp / "ps-backups-rb").glob("*/*/manifest.json")),
                        "rollback run must leave a backup with sha256 manifest")

        # clean run: good patch applied with a backup manifest (schedule shape, live-roots config on)
        (self.inbox).mkdir(exist_ok=True)
        r = ps_run("ok")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        log2 = (logdir / ("curator-" + __import__("datetime").date.today().isoformat() + ".log")).read_text(encoding="utf-8")
        self.assertIn("[APPLIED] job-runbook", log2)
        self.assertNotEqual(before, tree_hashes(copy_root / "tuning"))
        self.assertEqual(live_before, tree_hashes(live_src), "the REAL live skills folder must be untouched")
        self.assertEqual(live_skills_before, sorted(p.name for p in live_skills.iterdir()))
        self.assertFalse((live_skills / "tuning").exists(), "no tuning pack may be created in the live folder")
        print("  ok production-equivalent ps1 on temp copy of live skills: rollback + applied; live untouched")


if __name__ == "__main__":
    unittest.main(verbosity=2)
