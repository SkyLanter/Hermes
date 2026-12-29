"""Repo-side tests for the lazy-loaded skills tool (PR #3).

Runs against the files in this repo (no live machine, no network). The real-tree
end-to-end test runs only when a live skills tree exists on this host, and always
on a temp copy, never on the live tree.

Usage: python tests/test_lazy_skills.py   (or python -m unittest -v test_lazy_skills.py)
"""
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
TOOL = ROOT / "scripts" / "lazy_skills.py"
ROUTER = ROOT / "skills" / "skill-router" / "SKILL.md"
LIVE = Path("C:/hermes/home/skills")
KEYLINE = "fallback_for_tools: [skill_view]"

PLAIN = "---\nname: plain\ndescription: Plain skill without metadata.\n---\n\n# Plain\n"
HERMED_CRLF = ("---\r\nname: hermed\r\ndescription: Has hermes metadata.\r\nmetadata:\r\n"
               "  hermes:\r\n    tags: [a, b]\r\n---\r\n\r\n# Hermed\r\n")
OTHERMETA = ("---\nname: othermeta\ndescription: Has metadata with author only.\nmetadata:\n"
             "  author: Someone\n  version: \"1.0\"\n---\n\n# Other\n")
HYGIENE = ("---\nname: skill-index-hygiene\ndescription: Keep the skill list lean.\nmetadata:\n"
           "  hermes:\n    tags: [hygiene]\n---\n\n# Hygiene\n")


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def run(*args):
    r = subprocess.run([sys.executable, str(TOOL), *map(str, args)],
                       capture_output=True, text=True)
    return r.returncode, r.stdout, r.stderr


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))


def fm_of(path):
    raw = Path(path).read_bytes().decode("utf-8")
    lines = raw.splitlines()
    end = lines.index("---", 1)
    return lines[1:end], raw


class LazySkillsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="lazy-skills-test-"))
        self.root = self.tmp / "skills"
        w = lambda rel, txt: write(self.root / rel, txt)
        w("alpha/plain/SKILL.md", PLAIN)
        w("beta/hermed/SKILL.md", HERMED_CRLF)
        w("gamma/othermeta/SKILL.md", OTHERMETA)
        w("skill-index-hygiene/SKILL.md", HYGIENE)
        write(self.root / "skill-router/SKILL.md", ROUTER.read_text(encoding="utf-8"))
        self.manifest = self.tmp / "manifest.json"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def apply(self, *extra):
        rc, out, err = run("apply", "--root", self.root, "--manifest", self.manifest, *extra)
        self.assertEqual(rc, 0, err + out)
        return json.loads(out)

    def tree_hashes(self):
        return {p: sha(p) for p in self.root.rglob("SKILL.md")}

    def test_01_apply_three_shapes_then_check_passes(self):
        before = {p: sha(p) for p in self.root.rglob("*") if p.is_file()}
        rep = self.apply()
        self.assertEqual(rep["changed"], 3)
        self.assertEqual(rep["visible"], 2)
        self.assertEqual(rep["skipped"], [])
        self.assertEqual(rep["by_action"], {"added_metadata_block": 1,
                                            "added_hermes_line": 1,
                                            "added_hermes_block": 1})
        for rel in ("alpha/plain/SKILL.md", "beta/hermed/SKILL.md", "gamma/othermeta/SKILL.md"):
            fm, raw = fm_of(self.root / rel)
            self.assertIn("    " + KEYLINE, fm, rel)
            self.assertEqual(raw.count("\nname:"), 1, "frontmatter duplicated in " + rel)
        self.assertEqual(fm_of(self.root / "alpha/plain/SKILL.md")[1].count("metadata:"), 1)
        self.assertIn("\r\n", fm_of(self.root / "beta/hermed/SKILL.md")[1], "CRLF lost")
        for rel in ("skill-index-hygiene/SKILL.md", "skill-router/SKILL.md"):
            self.assertEqual(before[self.root / rel], sha(self.root / rel), "visible file changed")
        rc, out, err = run("check", "--root", self.root)
        self.assertEqual(rc, 0, out + err)
        res = json.loads(out)
        self.assertEqual((res["total"], res["visible"], res["missing_gate"]), (5, 2, []))

    def test_02_second_apply_is_idempotent(self):
        self.apply()
        after_first = self.tree_hashes()
        rep = self.apply()
        self.assertEqual(rep["changed"], 0)
        self.assertEqual(rep["already"], 3)
        self.assertEqual(after_first, self.tree_hashes())

    def test_03_rollback_is_byte_exact_and_manifest_records_roots(self):
        before = self.tree_hashes()
        self.apply()
        man = json.loads(self.manifest.read_text("utf-8"))
        self.assertEqual(man["schema"], "lazy-skills-manifest/2")
        self.assertIn(str(self.root.resolve()), man["roots"])
        rc, out, err = run("rollback", "--manifest", self.manifest)
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(json.loads(out), {"restored": 3, "conflicts": []})
        self.assertEqual(before, self.tree_hashes())

    def test_04_check_fails_before_and_after_rollback(self):
        rc, out, _ = run("check", "--root", self.root)
        self.assertEqual(rc, 1)
        self.assertEqual(len(json.loads(out)["missing_gate"]), 3)
        self.apply()
        rc, out, _ = run("check", "--root", self.root)
        self.assertEqual(rc, 0, out)

    def test_05_inline_metadata_is_skipped_not_clobbered(self):
        f = self.root / "delta/inline/SKILL.md"
        write(f, "---\nname: inline\ndescription: x.\nmetadata: {author: A}\n---\n\n# I\n")
        before = sha(f)
        rep = self.apply()
        self.assertEqual([s["reason"] for s in rep["skipped"]], ["skipped_metadata_inline"])
        self.assertEqual(sha(f), before)
        self.assertEqual(f.read_text(encoding="utf-8").count("metadata"), 1)

    def test_06_no_frontmatter_is_reported(self):
        f = self.root / "eps/nofm/SKILL.md"
        write(f, "# No frontmatter here\n")
        before = sha(f)
        rep = self.apply()
        self.assertEqual([s["reason"] for s in rep["skipped"]], ["skipped_no_frontmatter"])
        self.assertEqual(sha(f), before)
        rc, out, _ = run("check", "--root", self.root)
        self.assertEqual(rc, 1)
        self.assertTrue(json.loads(out)["no_frontmatter"])

    def test_07_duplicate_names_fail_check(self):
        write(self.root / "one/dup/SKILL.md", "---\nname: dup\ndescription: a.\n---\n\n# A\n")
        write(self.root / "two/dup/SKILL.md", "---\nname: dup\ndescription: a.\n---\n\n# A\n")
        self.apply()
        rc, out, _ = run("check", "--root", self.root)
        self.assertEqual(rc, 1)
        self.assertIn("dup", json.loads(out)["duplicates"])

    def test_08_gate_on_visible_skill_fails_check(self):
        write(self.root / "skill-index-hygiene/SKILL.md",
              HYGIENE.replace("    tags: [hygiene]\n",
                              "    tags: [hygiene]\n    " + KEYLINE + "\n"))
        rc, out, _ = run("check", "--root", self.root)
        self.assertEqual(rc, 1)
        self.assertTrue(json.loads(out)["gate_on_visible"])

    def test_09_catalog_keeps_full_descriptions_and_freshness(self):
        long_desc = ("Use when testing a very long description that would be clipped by the "
                     "sixty character index window and must stay whole in the catalog.")
        write(self.root / "alpha/longone/SKILL.md",
              '---\nname: longone\ndescription: "' + long_desc + '"\n---\n\n# L\n')
        self.apply()
        rc, out, err = run("catalog", "--root", self.root, "--router", self.root / "skill-router")
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(json.loads(out)["skills"], 4)
        cat = self.root / "skill-router" / "references" / "catalog-index.md"
        text = cat.read_text(encoding="utf-8")
        self.assertIn(long_desc, text)
        self.assertIn("# 4 skills. Load one by its bare name: skill_view(name).", text)
        self.assertNotIn("- skill-router:", text)
        self.assertNotIn("- skill-index-hygiene:", text)
        rc, out, _ = run("check", "--root", self.root, "--catalog", cat)
        self.assertEqual(rc, 0, out)
        cat.write_text(text.replace("long description", "stale description"), encoding="utf-8")
        rc, out, _ = run("check", "--root", self.root, "--catalog", cat)
        self.assertEqual(rc, 1)
        self.assertIn("catalog stale", json.loads(out)["issues"])

    def test_10_soul_md_is_never_touched(self):
        soul = self.root / "alpha/SOUL.md"
        brain = self.root / "alpha/orchestrator_brain.py"
        write(soul, "---\nname: soul\n---\n")
        write(brain, "# off limits\n")
        h, hb = sha(soul), sha(brain)
        rep = self.apply()
        self.assertEqual(sha(soul), h)
        self.assertEqual(sha(brain), hb)
        self.assertNotIn(str(soul), self.manifest.read_text("utf-8"))
        self.assertNotIn(str(brain), self.manifest.read_text("utf-8"))
        man = json.loads(self.manifest.read_text("utf-8"))
        paths = [e["path"].replace("\\", "/") for e in man["entries"]]
        self.assertEqual(len(paths), rep["changed"])
        self.assertTrue(paths)
        self.assertTrue(all(p.endswith("/SKILL.md") for p in paths), paths)

    def test_11_inline_hermes_mapping_is_skipped_and_data_kept(self):
        # OPUS review point 1: an inline hermes: {...} under metadata would get a second
        # hermes: block inserted and YAML would silently keep only the last key.
        f = self.root / "delta/hermes_inline/SKILL.md"
        write(f, "---\nname: hermes-inline\ndescription: x.\nmetadata:\n"
                 "  hermes: {tags: [a, b], author: someone}\n---\n\n# I\n")
        before = sha(f)
        rep = self.apply()
        self.assertEqual([s["reason"] for s in rep["skipped"]], ["skipped_hermes_inline"])
        self.assertEqual(sha(f), before)
        text = f.read_text(encoding="utf-8")
        self.assertEqual(text.count("hermes:"), 1, "second hermes key inserted")
        self.assertIn("tags: [a, b], author: someone", text)
        rc, out, _ = run("check", "--root", self.root)
        self.assertEqual(rc, 1)
        self.assertEqual(json.loads(out)["missing_gate"], [str(f)])

    def test_12_apply_requires_manifest_unless_dry_run(self):
        # OPUS review point 2: apply without --manifest wrote live files with no backup.
        before = self.tree_hashes()
        rc, out, _ = run("apply", "--root", self.root)
        self.assertEqual(rc, 2, out)
        self.assertIn("--manifest", json.loads(out)["error"])
        self.assertEqual(self.tree_hashes(), before)
        self.assertFalse((self.tmp / "manifest.json").exists())
        rc, out, _ = run("apply", "--root", self.root, "--dry-run")
        self.assertEqual(rc, 0, out)
        self.assertEqual(json.loads(out)["changed"], 3)
        self.assertEqual(self.tree_hashes(), before)
        self.assertFalse(self.tmp.joinpath("manifest.json").exists())

    def test_13_missing_root_is_a_usage_error(self):
        # OPUS review point 3: empty --root silently passed.
        for cmd in ("apply", "check", "catalog"):
            args = [cmd]
            if cmd == "apply":
                args += ["--manifest", self.manifest]
            if cmd == "catalog":
                args += ["--router", self.root / "skill-router"]
            rc, out, _ = run(*args)
            self.assertEqual(rc, 2, cmd + " " + out)
            self.assertIn("--root", json.loads(out)["error"])
        rc, out, _ = run("check", "--root", self.tmp / "no-such-root")
        self.assertEqual(rc, 2, out)
        rc, out, _ = run("catalog", "--root", self.root)
        self.assertEqual(rc, 2, out)
        self.assertIn("--router", json.loads(out)["error"])

    def test_14_rollback_refuses_paths_outside_roots(self):
        # OPUS review point 4: rollback trusted manifest paths outside any root.
        outside = self.tmp / "elsewhere" / "SKILL.md"
        write(outside, "---\nname: outside\ndescription: x.\n---\n")
        applied = outside.read_bytes() + b"\n# gated\n"
        outside.write_bytes(applied)
        backup = self.tmp / "backup.bak"
        backup.write_bytes(b"---\nname: outside\ndescription: x.\n---\n")
        bad_man = {"schema": "lazy-skills-manifest/2", "roots": [str(self.root.resolve())],
                   "entries": [{"path": str(outside), "action": "added_hermes_line",
                                "sha_before": sha(backup), "sha_after": sha(outside),
                                "backup": str(backup)}]}
        self.manifest.write_text(json.dumps(bad_man), "utf-8")
        rc, out, _ = run("rollback", "--manifest", self.manifest)
        self.assertEqual(rc, 1, out)
        res = json.loads(out)
        self.assertEqual(res["restored"], 0)
        self.assertEqual(res["conflicts"], [[str(outside), "outside_roots"]])
        self.assertEqual(outside.read_bytes(), applied)

    def test_15_rollback_refuses_old_manifest_and_refused_names(self):
        # OPUS review point 4: manifest with no roots and a refused basename are both refused.
        soul = self.root / "alpha/SOUL.md"
        write(soul, "---\nname: soul\n---\n")
        b = self.tmp / "soul.bak"
        b.write_bytes(b"orig\n")
        entries = [{"path": str(self.root / "alpha/plain/SKILL.md"), "sha_before": "x",
                    "sha_after": "y", "backup": str(b)},
                   {"path": str(soul), "sha_before": sha(b), "sha_after": sha(soul),
                    "backup": str(b)}]
        self.manifest.write_text(json.dumps({"schema": "lazy-skills-manifest/1",
                                             "entries": entries}), "utf-8")
        rc, out, _ = run("rollback", "--manifest", self.manifest)
        self.assertEqual(rc, 1, out)
        res = json.loads(out)
        self.assertEqual(res["restored"], 0)
        self.assertEqual([c[1] for c in res["conflicts"]], ["manifest_no_roots", "manifest_no_roots"])
        self.assertEqual(soul.read_text(encoding="utf-8"), "---\nname: soul\n---\n")
        # With roots recorded, a SOUL.md entry is still refused.
        with_roots = {"schema": "lazy-skills-manifest/2", "roots": [str(self.root.resolve())],
                      "entries": entries}
        self.manifest.write_text(json.dumps(with_roots), "utf-8")
        rc, out, _ = run("rollback", "--manifest", self.manifest)
        self.assertEqual(rc, 1, out)
        res = json.loads(out)
        self.assertEqual(res["conflicts"][1], [str(soul), "refused_name"])
        self.assertEqual(soul.read_text(encoding="utf-8"), "---\nname: soul\n---\n")

    def test_16_rollback_refuses_non_skill_basename_inside_root(self):
        other = self.root / "alpha/notes.md"
        write(other, "x\n")
        bak = self.tmp / "notes.bak"
        bak.write_bytes(b"orig\n")
        man = {"schema": "lazy-skills-manifest/2", "roots": [str(self.root.resolve())],
               "entries": [{"path": str(other), "sha_before": sha(bak),
                            "sha_after": sha(other), "backup": str(bak)}]}
        self.manifest.write_text(json.dumps(man), "utf-8")
        rc, out, _ = run("rollback", "--manifest", self.manifest)
        self.assertEqual(rc, 1, out)
        self.assertEqual(json.loads(out)["conflicts"], [[str(other), "refused_name"]])
        self.assertEqual(other.read_text(encoding="utf-8"), "x\n")


    def test_18_reapply_after_rollback_and_external_edit_records_fresh_baseline(self):
        # apply, rollback, a sync rewrites one file, apply again: rollback must restore the
        # edited bytes, not the stale first-apply backup.
        self.apply()
        rc, out, _ = run("rollback", "--manifest", self.manifest)
        self.assertEqual(rc, 0, out)
        target = self.root / "alpha/plain/SKILL.md"
        edited = PLAIN.replace("Plain skill without metadata.", "Edited by a sync.")
        write(target, edited)
        edited_sha = sha(target)
        rep = self.apply()
        self.assertEqual(rep["changed"], 3)
        rc, out, _ = run("rollback", "--manifest", self.manifest)
        self.assertEqual(rc, 0, out)
        self.assertEqual(json.loads(out), {"restored": 3, "conflicts": []})
        self.assertEqual(sha(target), edited_sha)
        self.assertEqual(target.read_text(encoding="utf-8"), edited)

    def test_19_bom_is_preserved(self):
        f = self.root / "delta/bom/SKILL.md"
        raw = ("\ufeff---\nname: bom\ndescription: x.\n---\n\n# B\n").encode("utf-8")
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(raw)
        rep = self.apply()
        self.assertEqual(rep["changed"], 4)
        after = f.read_bytes()
        self.assertTrue(after.startswith(b"\xef\xbb\xbf"), "BOM lost")
        self.assertIn(KEYLINE.encode("utf-8"), after)
        rc, out, _ = run("rollback", "--manifest", self.manifest)
        self.assertEqual(rc, 0, out)
        self.assertEqual(f.read_bytes(), raw)

    def test_20_usage_errors_and_rollback_dry_run(self):
        rc, out, _ = run()
        self.assertEqual(rc, 2)
        rc, out, _ = run("frobnicate")
        self.assertEqual(rc, 2)
        self.apply()
        before = self.tree_hashes()
        rc, out, _ = run("rollback", "--manifest", self.manifest, "--dry-run")
        self.assertEqual(rc, 0, out)
        self.assertEqual(json.loads(out), {"restored": 3, "conflicts": []})
        self.assertEqual(before, self.tree_hashes())
        rc, out, _ = run("rollback", "--manifest", self.tmp / "nope.json")
        self.assertEqual(rc, 2, out)

    def test_21_corrupt_manifest_is_a_usage_error(self):
        self.manifest.write_text("{not json", encoding="utf-8")
        before = self.tree_hashes()
        rc, out, _ = run("apply", "--root", self.root, "--manifest", self.manifest)
        self.assertEqual(rc, 2, out)
        self.assertIn("not valid JSON", json.loads(out)["error"])
        self.assertEqual(self.tree_hashes(), before)
        rc, out, _ = run("rollback", "--manifest", self.manifest)
        self.assertEqual(rc, 2, out)
        self.assertEqual(self.tree_hashes(), before)
        self.manifest.write_text(json.dumps([1, 2]), encoding="utf-8")
        rc, out, _ = run("rollback", "--manifest", self.manifest)
        self.assertEqual(rc, 2, out)

    def test_22_multiple_roots(self):
        other_root = self.tmp / "more"
        write(other_root / "extra/one/SKILL.md", "---\nname: one\ndescription: x.\n---\n\n# 1\n")
        before = sha(other_root / "extra/one/SKILL.md")
        rc, out, err = run("apply", "--root", self.root, "--root", other_root,
                           "--manifest", self.manifest)
        self.assertEqual(rc, 0, out + err)
        rep = json.loads(out)
        self.assertEqual((rep["changed"], rep["visible"]), (4, 2))
        man = json.loads(self.manifest.read_text("utf-8"))
        self.assertEqual(set(man["roots"]), {str(self.root.resolve()), str(other_root.resolve())})
        rc, out, _ = run("rollback", "--manifest", self.manifest)
        self.assertEqual(rc, 0, out)
        self.assertEqual(json.loads(out)["restored"], 4)
        self.assertEqual(sha(other_root / "extra/one/SKILL.md"), before)


    def test_23_manifest_entry_without_path_is_a_usage_error(self):
        # Review P2: a manifest entry with no "path" crashed apply and rollback with KeyError (exit 1)
        # instead of the documented exit 2 refusal.
        self.apply()
        man = json.loads(self.manifest.read_text("utf-8"))
        good_entries = list(man["entries"])
        bad_cases = [{"action": "added_hermes_line"}, {"path": ""}, {"path": None},
                     {"path": 7}, ["not-a-dict"]]
        for bad_entry in bad_cases:
            man["entries"] = good_entries + [bad_entry]
            self.manifest.write_text(json.dumps(man), encoding="utf-8")
            before = self.tree_hashes()
            rc, out, _ = run("apply", "--root", self.root, "--manifest", self.manifest)
            self.assertEqual(rc, 2, f"{bad_entry!r} -> {out}")
            self.assertIn("no path", json.loads(out)["error"])
            rc, out, _ = run("rollback", "--manifest", self.manifest)
            self.assertEqual(rc, 2, f"{bad_entry!r} -> {out}")
            self.assertIn("no path", json.loads(out)["error"])
            self.assertEqual(self.tree_hashes(), before)
        man["entries"] = good_entries
        man["roots"] = "not-a-list"
        self.manifest.write_text(json.dumps(man), encoding="utf-8")
        rc, out, _ = run("rollback", "--manifest", self.manifest)
        self.assertEqual(rc, 2, out)
        self.assertIn("roots is not a list", json.loads(out)["error"])

    def test_24_check_refuses_non_list_entries(self):
        self.manifest.write_text(json.dumps({"schema": "lazy-skills-manifest/2", "roots": [str(self.root)],
                                             "entries": {"x": 1}}), encoding="utf-8")
        rc, out, _ = run("apply", "--root", self.root, "--manifest", self.manifest)
        self.assertEqual(rc, 2, out)
        rc, out, _ = run("rollback", "--manifest", self.manifest)
        self.assertEqual(rc, 2, out)


    def test_26_gate_value_must_be_non_empty_and_nested(self):
        write(self.root / "skill-index-hygiene/SKILL.md",
              HYGIENE.replace("    tags: [hygiene]\n",
                              "    tags: [hygiene]\n    fallback_for_tools: []\n"))
        rc, out, _ = run("check", "--root", self.root)
        self.assertEqual(json.loads(out)["gate_on_visible"], [], out)
        write(self.root / "skill-index-hygiene/SKILL.md",
              HYGIENE.replace("    tags: [hygiene]\n",
                              "    tags: [hygiene]\n    fallback_for_tools: [skill_view]\n"))
        rc, out, _ = run("check", "--root", self.root)
        self.assertEqual(rc, 1, out)
        self.assertTrue(json.loads(out)["gate_on_visible"])
        # a top-level fallback_for_tools key is not the Hermes metadata gate
        write(self.root / "skill-index-hygiene/SKILL.md",
              HYGIENE.replace("metadata:\n", "fallback_for_tools: [skill_view]\nmetadata:\n"))
        rc, out, _ = run("check", "--root", self.root)
        self.assertEqual(json.loads(out)["gate_on_visible"], [], out)

    def test_25_folded_description_and_manifest_saved_per_file(self):
        # folded (>) description is joined in the catalog, not shown as ">"
        write(self.root / "delta/folded/SKILL.md",
              "---\nname: folded\ndescription: >\n  First line\n  second line.\n---\n\n# Folded\n")
        self.apply()
        rc, out, err = run("catalog", "--root", self.root, "--router", self.tmp / "router")
        self.assertEqual(rc, 0, out + err)
        cat = (self.tmp / "router" / "references" / "catalog-index.md").read_text(encoding="utf-8")
        self.assertIn("- folded: First line second line.", cat)
        self.assertNotIn("- folded: >", cat)
        # no temp files are left beside the manifest
        self.assertEqual([x.name for x in self.tmp.glob("manifest.json.*")], [])
        # a crash mid-loop still leaves the manifest on disk for every file already rewritten
        root2 = self.tmp / "crashroot"
        write(root2 / "a_good/SKILL.md", PLAIN)
        (root2 / "z_bad").mkdir(parents=True, exist_ok=True)
        (root2 / "z_bad/SKILL.md").write_bytes(b"---\nname: bad\n---\n\xff\xfe\n")
        man2 = self.tmp / "man2.json"
        rc, out, err = run("apply", "--root", root2, "--manifest", man2)
        self.assertNotEqual(rc, 0, out)
        self.assertTrue(man2.is_file())
        saved = json.loads(man2.read_text("utf-8"))
        by_path = {e["path"].lower(): e for e in saved["entries"]}
        good = root2 / "a_good/SKILL.md"
        if "fallback_for_tools" in good.read_text("utf-8"):
            e = by_path[str(good).lower()]
            self.assertEqual(e["sha_after"], sha(good))


@unittest.skipUnless(LIVE.exists(), "live skills tree not present on this host")
class RealTreeStagedCopyTests(unittest.TestCase):
    def test_17_real_tree_end_to_end_on_staged_copy(self):
        tmp = Path(tempfile.mkdtemp(prefix="lazy-skills-real-"))
        try:
            tree = tmp / "skills"
            live_hashes = {}
            for p in sorted(LIVE.rglob("SKILL.md")):
                rel = p.relative_to(LIVE)
                dst = tree / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(p, dst)
                live_hashes[rel.as_posix()] = sha(p)
            write(tree / "skill-router/SKILL.md", ROUTER.read_text(encoding="utf-8"))
            n_total = len(list(tree.rglob("SKILL.md")))
            manifest = tmp / "manifest.json"

            def rows(root, skip_gated):
                out_rows = []
                for p in sorted(root.rglob("SKILL.md")):
                    lines = p.read_text(encoding="utf-8-sig").replace("\r\n", "\n").splitlines()
                    if not lines or lines[0].strip() != "---":
                        continue
                    end = next(i for i in range(1, len(lines)) if lines[i].strip() == "---")
                    fm = lines[1:end]
                    if skip_gated and any("fallback_for_tools" in ln for ln in fm):
                        continue
                    out_rows.append(p)
                return out_rows

            # copy snapshot equals live at copy time; avoid re-reading the live tree later
            # because other sessions on a shared host add and edit live skills while this
            # test runs, which made the old live-versus-live check flaky (2026-12-28).
            rows_before = len(rows(tree, False))
            rc, out, err = run("apply", "--root", tree, "--manifest", manifest)
            self.assertEqual(rc, 0, out + err)
            rep = json.loads(out)
            self.assertEqual(rep["visible"], 2)
            self.assertEqual(rep["changed"] + len(rep["skipped"]), n_total - 2)
            man_after = json.loads(manifest.read_text(encoding="utf-8"))
            self.assertEqual(man_after["roots"], [str(tree.resolve())])
            tmp_prefix = str(tmp.resolve()).lower() + "\\"
            for e in man_after["entries"]:
                self.assertTrue(str(Path(e["path"]).resolve()).lower().startswith(tmp_prefix),
                                "manifest entry outside the temp copy: " + e["path"])
                if e.get("backup"):
                    self.assertTrue(str(Path(e["backup"]).resolve()).lower().startswith(tmp_prefix),
                                    "backup outside the temp copy: " + e["backup"])
            rc, out, err = run("catalog", "--root", tree, "--router", tree / "skill-router")
            self.assertEqual(rc, 0, out + err)
            cat = tree / "skill-router/references/catalog-index.md"
            rc, out, err = run("check", "--root", tree, "--catalog", cat)
            chk = json.loads(out)
            self.assertEqual((chk["total"], chk["visible"]), (n_total, 2))
            # skipped files are exactly the pre-existing unparseable shapes, if any
            self.assertTrue(all(s["reason"].startswith("skipped_") for s in rep["skipped"]))
            # index shrink: Hermes renders only rows without the gate
            rows_after = len(rows(tree, True))
            self.assertEqual(rows_after, 2)
            self.assertGreater(rows_before, 100)
            # rollback restores every original byte
            rc, out, err = run("rollback", "--manifest", manifest)
            self.assertEqual(rc, 0, out + err)
            self.assertEqual(json.loads(out)["conflicts"], [])
            for rel, h in live_hashes.items():
                self.assertEqual(sha(tree / rel), h, rel)
            # rollback must not have touched the live tree: manifest stays under tmp
            man_final = json.loads(manifest.read_text(encoding="utf-8"))
            self.assertEqual(man_final["roots"], [str(tree.resolve())])
            for e in man_final["entries"]:
                self.assertTrue(str(Path(e["path"]).resolve()).lower().startswith(tmp_prefix))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)