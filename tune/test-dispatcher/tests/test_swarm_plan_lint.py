#!/usr/bin/env python
"""B7c tests: swarm plan lint (swarm-plan-lint.py + swarm-plan-example.json) and the appended
"Swarm by default" brief template rule (template-lint.py).

Plain python, no test framework, no live paths:
  python tune\\test-dispatcher\\tests\\test_swarm_plan_lint.py
"""
import json
import re
import shutil
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
DISP_DIR = HERE.parent
TUNE = DISP_DIR.parent
TOOLS = TUNE / "tools"
TEMPLATES = TUNE / "templates"
EXAMPLE = TEMPLATES / "swarm-plan-example.json"
LINT = TOOLS / "swarm-plan-lint.py"
TEMPLATE_LINT = TOOLS / "template-lint.py"
PROFILE_SKILLS = Path(r"C:\hermes\home\profiles\hermes-tune\skills")
SWARM_RULE = ("If this job has 2+ independent parts, write swarm.json per the swarm-planner skill "
              "before working; otherwise work as one job.")
TEMPLATE_NAMES = ("coding.md", "game-build.md", "game-design.md", "game-packaging.md",
                  "game-polish.md", "research.md", "review.md", "writing.md")


def run(cmd):
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    return p.returncode, (p.stdout or "") + (p.stderr or "")


def base_plan():
    return json.loads(EXAMPLE.read_text(encoding="utf-8"))


def lint_plan_file(data_or_text):
    """Write a plan to a temp file, run swarm-plan-lint.py, return (exit, output)."""
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "swarm.json"
        if isinstance(data_or_text, str):
            p.write_text(data_or_text, encoding="utf-8")
        else:
            p.write_text(json.dumps(data_or_text, indent=2), encoding="utf-8")
        return run([sys.executable, str(LINT), str(p)])


def test_example_is_valid_and_passes_lint():
    assert EXAMPLE.is_file(), f"missing {EXAMPLE}"
    dat = base_plan()
    assert dat["schema"] == "hermes-swarm/1"
    rc, out = run([sys.executable, str(LINT), str(EXAMPLE)])
    assert rc == 0 and "SWARM-PLAN-LINT PASS" in out, out
    assert len(dat["subjobs"]) == 4, dat["subjobs"]


def test_overlap_same_output_fails():
    dat = base_plan()
    dat["subjobs"][1]["outputs"] = [dat["subjobs"][0]["outputs"][0]]
    rc, out = lint_plan_file(dat)
    assert rc == 1, f"expected exit 1, got {rc}: {out}"
    assert "overlap" in out.lower(), out
    assert "SWARM-PLAN-LINT FAILED" in out, out


def test_overlap_path_prefix_fails():
    dat = base_plan()
    dat["subjobs"][0]["outputs"] = ["src"]
    dat["subjobs"][1]["outputs"] = ["src/ui.js"]
    rc, out = lint_plan_file(dat)
    assert rc == 1 and "overlap" in out.lower(), out


def test_overlap_case_and_slash_normalized_fails():
    dat = base_plan()
    dat["subjobs"][0]["outputs"] = ["./Src/Game.js"]
    dat["subjobs"][1]["outputs"] = ["src\\game.js"]
    rc, out = lint_plan_file(dat)
    assert rc == 1 and "overlap" in out.lower(), out


def test_cycle_fails():
    dat = base_plan()
    dat["subjobs"][0]["depends_on"] = ["fix-pause"]
    dat["subjobs"][1]["depends_on"] = ["fix-scroll"]
    rc, out = lint_plan_file(dat)
    assert rc == 1, f"expected exit 1, got {rc}: {out}"
    assert "cycle" in out.lower(), out
    assert "fix-scroll" in out and "fix-pause" in out, out


def test_self_dependency_fails():
    dat = base_plan()
    dat["subjobs"][0]["depends_on"] = ["fix-scroll"]
    rc, out = lint_plan_file(dat)
    assert rc == 1 and "itself" in out.lower(), out


def test_missing_reassemble_fails():
    dat = base_plan()
    del dat["reassemble"]
    rc, out = lint_plan_file(dat)
    assert rc == 1, f"expected exit 1, got {rc}: {out}"
    assert "reassemble" in out.lower(), out


def test_reassemble_without_checks_fails():
    dat = base_plan()
    dat["reassemble"]["checks"] = []
    rc, out = lint_plan_file(dat)
    assert rc == 1 and "checks" in out.lower(), out


def test_bad_difficulty_fails():
    for bad in ("medium", "Hard", "", None, 3):
        dat = base_plan()
        dat["subjobs"][0]["difficulty"] = bad
        rc, out = lint_plan_file(dat)
        assert rc == 1, f"difficulty {bad!r}: expected exit 1, got {rc}: {out}"
        assert "difficulty" in out.lower(), f"difficulty {bad!r}: {out}"


def test_duplicate_id_fails():
    dat = base_plan()
    dat["subjobs"][1]["id"] = dat["subjobs"][0]["id"]
    rc, out = lint_plan_file(dat)
    assert rc == 1 and "duplicate id" in out.lower(), out
    dat = base_plan()
    dat["subjobs"][1]["id"] = dat["subjobs"][0]["id"].upper()
    rc, out = lint_plan_file(dat)
    assert rc == 1 and "duplicate id" in out.lower(), out


def test_absolute_and_parent_outputs_fail():
    for bad in ("C:/tmp/out.js", "C:\\tmp\\out.js", "/etc/x", "../outside.txt", "src/../../x.js"):
        dat = base_plan()
        dat["subjobs"][0]["outputs"] = [bad]
        rc, out = lint_plan_file(dat)
        assert rc == 1, f"output {bad!r}: expected exit 1, got {rc}: {out}"
        assert "output" in out.lower(), f"output {bad!r}: {out}"


def test_unknown_keys_and_typos_fail():
    dat = base_plan()
    dat["subjobs"][0]["depend_on"] = ["fix-pause"]
    rc, out = lint_plan_file(dat)
    assert rc == 1 and "unknown key" in out.lower() and "depend_on" in out, out
    dat = base_plan()
    dat["subjob"] = dat["subjobs"]
    rc, out = lint_plan_file(dat)
    assert rc == 1 and "unknown key" in out.lower(), out
    dat = base_plan()
    dat["reassemble"]["check"] = ["typo"]
    rc, out = lint_plan_file(dat)
    assert rc == 1 and "unknown key" in out.lower(), out


def test_unknown_depends_on_fails():
    dat = base_plan()
    dat["subjobs"][0]["depends_on"] = ["nope"]
    rc, out = lint_plan_file(dat)
    assert rc == 1 and "unknown id" in out.lower(), out


def test_bad_schema_and_bad_json_fail():
    dat = base_plan()
    dat["schema"] = "hermes-swarm/2"
    rc, out = lint_plan_file(dat)
    assert rc == 1 and "schema" in out.lower(), out
    rc, out = lint_plan_file("{not json")
    assert rc == 1 and "json" in out.lower(), out
    rc, out = run([sys.executable, str(LINT), str(TEMPLATES / "does-not-exist.json")])
    assert rc == 1 and "not found" in out.lower(), out


def test_single_subjob_and_empty_outputs_fail():
    dat = base_plan()
    dat["subjobs"] = dat["subjobs"][:1]
    rc, out = lint_plan_file(dat)
    assert rc == 1 and "at least 2" in out.lower(), out
    dat = base_plan()
    dat["subjobs"][0]["outputs"] = []
    rc, out = lint_plan_file(dat)
    assert rc == 1 and "outputs" in out.lower(), out


def test_brief_as_file_object_and_unreal_label_accepted():
    dat = base_plan()
    dat["subjobs"][0]["brief"] = {"file": "briefs/fix-scroll.md"}
    dat["subjobs"][1]["unreal"] = True
    dat["subjobs"][1]["kind"] = "unreal-coding"
    rc, out = lint_plan_file(dat)
    assert rc == 0 and "SWARM-PLAN-LINT PASS" in out, out
    dat["subjobs"][1]["unreal"] = "yes"
    rc, out = lint_plan_file(dat)
    assert rc == 1 and "unreal" in out.lower(), out


def test_all_templates_have_swarm_rule_at_end():
    targets = [TEMPLATES / n for n in TEMPLATE_NAMES] + [TEMPLATES / "examples" / "game-build-example.md"]
    for p in targets:
        assert p.is_file(), f"missing template {p}"
        text = p.read_text(encoding="utf-8")
        assert SWARM_RULE in text, f"{p.name}: swarm rule sentence missing"
        lines = text.splitlines()
        assert lines[-5].strip() == "## Swarm by default", f"{p.name}: last section is not '## Swarm by default': {lines[-5]!r}"
        assert len(lines) <= 78, f"{p.name}: {len(lines)} lines > 78"
        data = p.read_bytes()
        assert data.count(b"\n") == data.count(b"\r\n"), f"{p.name}: mixed line endings (lone LF found)"
    blocks = [p.read_bytes().split(b"\r\n## Swarm by default", 1)[1] for p in targets]
    assert all(b == blocks[0] for b in blocks), "templates have different appended Swarm by default text"


def test_template_lint_passes_on_all_templates():
    rc, out = run([sys.executable, str(TEMPLATE_LINT)])
    assert rc == 0 and "TEMPLATE-LINT PASS" in out, out


def test_template_lint_catches_missing_swarm_heading():
    if not PROFILE_SKILLS.is_dir():
        print("skip  - profile skills dir missing, negative template test skipped")
        return
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td) / "templates"
        shutil.copytree(TEMPLATES, tmp)
        p = tmp / "coding.md"
        text = p.read_text(encoding="utf-8")
        idx = text.index("## Swarm by default")
        p.write_text(text[:idx].rstrip() + "\n", encoding="utf-8")
        rc, out = run([sys.executable, str(TEMPLATE_LINT), "--dir", str(tmp)])
        assert rc == 1, f"expected template-lint to fail without swarm section: {out}"
        assert "Swarm by default" in out and "coding.md" in out, out
        # heading kept, rule sentence removed -> still fails
        shutil.copy2(TEMPLATES / "coding.md", p)
        p.write_bytes(p.read_bytes().replace(SWARM_RULE.encode(), b"Generic sentence."))
        rc, out = run([sys.executable, str(TEMPLATE_LINT), "--dir", str(tmp)])
        assert rc == 1 and "rule sentence" in out.lower(), out


def test_skill_has_three_worked_examples_and_unreal_rule():
    skill = TUNE / "skills" / "swarm-planner" / "SKILL.md"
    assert skill.is_file(), f"missing {skill}"
    text = skill.read_text(encoding="utf-8")
    assert text.startswith("---\nname: swarm-planner\n"), "frontmatter name must be swarm-planner"
    flat = " ".join(text.split()).lower()
    for needed in ("hermes-swarm/1", "depends_on", "reassemble", "difficulty",
                   "Worked example 1", "Worked example 2", "Worked example 3",
                   "unreal", "Acer ONLY as a last resort", "Never Nebius",
                   "OpenKodo", "OpenCode Go", "GOAT", "DeepSeek V4.1 Flash 1214",
                   "otherwise work as one job"):
        assert needed.lower() in flat, f"skill missing: {needed}"
    assert text.count("## Worked example") == 3, text.count("## Worked example")


def test_skill_worked_examples_are_valid_plans():
    skill = TUNE / "skills" / "swarm-planner" / "SKILL.md"
    text = skill.read_text(encoding="utf-8")
    blocks = re.findall(r"```json\s*\n(.*?)\n```", text, re.S)
    assert len(blocks) == 4, f"expected 1 schema block + 3 worked example blocks, got {len(blocks)}"
    for i, block in enumerate(blocks[1:], 1):
        try:
            data = json.loads(block)
        except ValueError as e:
            raise AssertionError(f"worked example {i} is not valid JSON: {e}")
        rc, out = lint_plan_file(data)
        assert rc == 0 and "SWARM-PLAN-LINT PASS" in out, f"worked example {i} fails lint:\n{out}"
    # example 2 must not expect QA to test a build it cannot see: a merge sub-job comes first
    ex2 = json.loads(blocks[2])
    subs = {s["id"]: s for s in ex2["subjobs"]}
    assert subs["qa"]["depends_on"] == ["merge"], subs["qa"]
    assert sorted(subs["merge"]["depends_on"]) == ["art", "audio", "ui"], subs["merge"]
    assert "merge" in ex2["reassemble"]["brief"].lower(), ex2["reassemble"]


TESTS = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]


def main():
    passed = failed = 0
    for fn in TESTS:
        try:
            fn()
            passed += 1
            print(f"ok   - {fn.__name__}")
        except Exception:
            failed += 1
            print(f"FAIL - {fn.__name__}")
            traceback.print_exc()
    print(f"\n{passed}/{passed + failed} tests passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
