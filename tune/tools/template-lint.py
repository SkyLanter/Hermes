#!/usr/bin/env python3
"""Lint job brief templates against BATCH-A-CONTRACT.md rules.

Checks every template in tune/templates (README.md excluded, examples/*.md included):
- 8 expected templates exist, 78-line limit (70 contract lines + up to 8-line Swarm by default section)
- header lines (title, difficulty, review, notify, kind, game) inside the first 12 lines
- the 9 numbered sections in order, plus the trailing '## Swarm by default' heading with the swarm rule
- valid kind for the file name, game header only on game kinds
- every skill bullet in section 4 names a real skill in the profile skills dir
- every absolute path referenced exists on disk (placeholders <...> are skipped)
- done.json block parses as JSON and carries the contract fields for the kind
- required content: self-check rules, result.md ending, stop conditions, game portal-ads block,
  harness command + vision rule, upload kit for game-build/game-packaging

Exit 0 when clean, 1 with a list of problems otherwise.
"""
import argparse
import json
import re
import sys
from pathlib import Path

EXPECTED = {
    "game-design.md": "game-design",
    "game-build.md": "game-build",
    "game-polish.md": "game-polish",
    "game-packaging.md": "game-packaging",
    "writing.md": "writing",
    "research.md": "research",
    "coding.md": "coding",
    "review.md": "review",
}
GAME_KINDS = {"game-design", "game-build", "game-polish", "game-packaging"}
HARNESS_KINDS = {"game-build", "game-polish", "game-packaging"}
UPLOAD_KINDS = {"game-build", "game-packaging"}
ALL_KINDS = set(EXPECTED.values())
SECTIONS = [
    (1, "Header"),
    (2, "Goal"),
    (3, "Inputs"),
    (4, "Required skills"),
    (5, "Acceptance tests"),
    (6, "Self-check"),
    (7, "done.json"),
    (8, "Output locations"),
    (9, "Stop conditions"),
]
MAX_LINES = 78  # 70 contract lines + appended "## Swarm by default" section (B7c)
SWARM_HEADING = "## Swarm by default"
SWARM_RULE = ("If this job has 2+ independent parts, write swarm.json per the swarm-planner skill "
              "before working; otherwise work as one job.")
HEADER_RE = re.compile(r"^\s*(difficulty|review|notify|title|stage|kind|game)\s*:\s*(.+?)\s*$", re.I)
H2_RE = re.compile(r"^##\s+(\d+)\.\s+(.+?)\s*$")
WIN_PATH_RE = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]:[\\/][^\s`\"'|<>*?]*")
MSYS_PATH_RE = re.compile(r"(?<![\w=:/])/(?:c|mnt)/[A-Za-z][^\s`\"'|<>*?]*")
HEADER_LINE_RE = re.compile(r"^[A-Za-z_]+\s*:")


def default_templates_dir(script_dir: Path) -> Path:
    if (script_dir / "templates").is_dir():
        return script_dir / "templates"
    return script_dir.parent / "templates"


def load_skill_names(skills_dir: Path):
    names = set()
    if not skills_dir.is_dir():
        return names
    for p in skills_dir.rglob("SKILL.md"):
        try:
            for line in p.read_text(encoding="utf-8", errors="replace").splitlines()[:20]:
                m = re.match(r"^name\s*:\s*(\S+)", line)
                if m:
                    names.add(m.group(1).strip().strip("'\""))
                    break
            else:
                names.add(p.parent.name)
        except OSError:
            continue
    return names


def expected_kind(filename: str):
    if filename in EXPECTED:
        return EXPECTED[filename]
    m = re.match(r"^(.+)-example\.md$", filename)
    if m and m.group(1) + ".md" in EXPECTED:
        return EXPECTED[m.group(1) + ".md"]
    return None


def split_sections(lines):
    """Return list of (num, title, start_line_index) for H2 headings."""
    out = []
    for i, line in enumerate(lines):
        m = H2_RE.match(line)
        if m:
            out.append((int(m.group(1)), m.group(2), i))
    return out


def section_text(lines, heads, num):
    for idx, (n, _title, start) in enumerate(heads):
        if n == num:
            end = heads[idx + 1][2] if idx + 1 < len(heads) else len(lines)
            return "\n".join(lines[start + 1:end])
    return ""


def is_placeholder(v: str) -> bool:
    return "<" in v and ">" in v


def check_paths(text, problems):
    raws = [m.group(0) for m in WIN_PATH_RE.finditer(text)]
    raws += [m.group(0) for m in MSYS_PATH_RE.finditer(text)]
    seen = set()
    for raw in raws:
        tok = raw.rstrip(".,;:)]}")
        if not tok or tok in seen:
            continue
        seen.add(tok)
        if any(c in tok for c in "<>*?${}"):
            continue
        if tok.startswith("/c/"):
            check = "C:/" + tok[3:]
        elif tok.startswith("/mnt/c/"):
            check = "C:/" + tok[7:]
        else:
            check = tok
        if not Path(check).exists():
            problems.append(f"path does not exist: {tok}")


def check_done_json(text, kind, problems):
    start = text.find("{")
    if start < 0:
        problems.append("done.json block not found")
        return
    end = text.rfind("}")
    if end <= start:
        problems.append("done.json block has no closing brace")
        return
    try:
        data = json.loads(text[start:end + 1])
    except ValueError as e:
        problems.append(f"done.json block is not valid JSON: {e}")
        return
    required = ["schema", "job_id", "kind", "status", "result_md", "self_score", "loops",
                "loop_scores", "ledger_ok", "processes_stopped", "build_dir", "upload_zip", "qa",
                "files", "commits", "open_items"]
    for key in required:
        if key not in data:
            problems.append(f"done.json missing field: {key}")
    if data.get("schema") != "hermes-done/1":
        problems.append("done.json schema must be hermes-done/1")
    if data.get("kind") != kind:
        problems.append(f"done.json kind is {data.get('kind')!r}, expected {kind!r}")
    if data.get("status") not in ("complete", "incomplete", "blocked"):
        problems.append("done.json status must be complete|incomplete|blocked")
    if not isinstance(data.get("files"), list) or not data.get("files"):
        problems.append("done.json files must be a non-empty list")
    loops = data.get("loops")
    if not isinstance(loops, int) or isinstance(loops, bool) or loops < 5:
        problems.append("done.json loops must be an integer >= 5")
    score = data.get("self_score")
    if not isinstance(score, (int, float)) or isinstance(score, bool) or not (0 <= score <= 10):
        problems.append("done.json self_score must be a number 0..10")
    ls = data.get("loop_scores")
    if not isinstance(ls, list) or not ls:
        problems.append("done.json loop_scores must be a non-empty list")
    elif isinstance(loops, int) and len(ls) != loops:
        problems.append(f"done.json loop_scores has {len(ls)} entries, loops is {loops}")
    if kind in HARNESS_KINDS:
        if not data.get("build_dir"):
            problems.append("done.json build_dir is required for game kinds")
        qa = data.get("qa")
        if not isinstance(qa, dict):
            problems.append("done.json qa block is required for game kinds")
        else:
            for k in ("selfreview_json", "viewports_passed", "console_errors", "ad_break_ok",
                      "ad_fail_ok", "vision_checked", "vision_fail"):
                if k not in qa:
                    problems.append(f"done.json qa missing: {k}")
            if isinstance(qa.get("viewports_passed"), (int, float)) and qa["viewports_passed"] < 5:
                problems.append("done.json qa.viewports_passed must be >= 5")
            if qa.get("console_errors") != 0:
                problems.append("done.json qa.console_errors must be 0")
            if qa.get("ad_break_ok") is not True or qa.get("ad_fail_ok") is not True:
                problems.append("done.json qa ad_break_ok and ad_fail_ok must be true")
            if isinstance(qa.get("vision_checked"), (int, float)) and qa["vision_checked"] < 5:
                problems.append("done.json qa.vision_checked must be >= 5")
            if qa.get("vision_fail") != 0:
                problems.append("done.json qa.vision_fail must be 0")
    else:
        for k in ("build_dir", "upload_zip", "qa"):
            if data.get(k) not in (None,):
                problems.append(f"done.json {k} must be null for {kind}")
    if kind in UPLOAD_KINDS and not data.get("upload_zip"):
        problems.append("done.json upload_zip is required for game-build/game-packaging")
    if kind in ("game-polish", "game-design") and data.get("upload_zip") is not None:
        problems.append(f"done.json upload_zip must be null for {kind}")


def lint_file(path: Path, expected_kind_for_file, skill_names):
    problems = []
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    if len(lines) > MAX_LINES:
        problems.append(f"too long: {len(lines)} lines (max {MAX_LINES})")

    heads = split_sections(lines)
    found = [(n, t) for n, t, _ in heads]
    if len(found) != len(SECTIONS):
        problems.append(f"expected {len(SECTIONS)} sections, found {len(found)}: {found}")
    for i, (num, title) in enumerate(SECTIONS):
        if i >= len(found):
            problems.append(f"missing section {num}. {title}")
            continue
        fn, ft = found[i]
        if fn != num or not ft.lower().startswith(title.lower()):
            problems.append(f"section {i + 1} must be '## {num}. {title}', found '## {fn}. {ft}'")

    # appended Swarm by default section: last level-2 heading, exact rule sentence
    raw_h2 = [ln.strip() for ln in lines if ln.startswith("## ")]
    if len(raw_h2) != len(SECTIONS) + 1 or raw_h2[-1] != SWARM_HEADING:
        problems.append(f"last level-2 heading must be '{SWARM_HEADING}' after the {len(SECTIONS)} numbered sections, found {raw_h2[-1:] if raw_h2 else []}")
    if SWARM_RULE not in text:
        problems.append(f"Swarm by default section missing rule sentence: {SWARM_RULE}")

    # header lines, same regex and 12-line window as dispatcher.parse_headers
    header = {}
    for line in lines[:12]:
        m = HEADER_RE.match(line)
        if m:
            header[m.group(1).lower()] = m.group(2).strip()

    kind = expected_kind_for_file
    if kind is None:
        problems.append("cannot derive expected kind from file name")
        kind = header.get("kind", "")

    for field in ("title", "difficulty", "review", "notify", "kind"):
        if field not in header:
            problems.append(f"header line missing in first 12 lines: {field}")
    if "difficulty" in header:
        v = header["difficulty"].lower()
        if v not in ("hard", "easy") and not is_placeholder(v):
            problems.append(f"difficulty must be hard|easy, got {header['difficulty']!r}")
    for field in ("review", "notify"):
        if field in header:
            v = header[field].lower()
            if v not in ("yes", "no") and not is_placeholder(v):
                problems.append(f"{field} must be yes|no, got {header[field]!r}")
    if "kind" in header:
        if header["kind"] not in ALL_KINDS:
            problems.append(f"invalid kind: {header['kind']!r}")
        elif expected_kind_for_file and header["kind"] != expected_kind_for_file:
            problems.append(f"kind {header['kind']!r} does not match file name (expected {expected_kind_for_file})")
    if kind in GAME_KINDS:
        if "game" not in header:
            problems.append("game header line is required for game kinds")
        elif not is_placeholder(header["game"]) and not re.match(r"^[a-z0-9][a-z0-9-]*$", header["game"]):
            problems.append(f"game must be a lowercase slug, got {header['game']!r}")
    elif "game" in header:
        problems.append("game header line is only for game kinds")

    # section 4: real skills
    sec4 = section_text(lines, heads, 4)
    skill_bullets = []
    for line in sec4.splitlines():
        s = line.strip()
        if not s:
            continue
        m = re.match(r"^-\s+`([^`]+)`", s)
        if not m:
            problems.append(f"skill bullet must start with a backticked name: {s[:60]}")
            continue
        skill_bullets.append(m.group(1).strip())
    if not skill_bullets:
        problems.append("section 4 lists no skills")
    for name in skill_bullets:
        if name not in skill_names:
            problems.append(f"unknown skill: {name}")

    # absolute paths
    check_paths(text, problems)

    # section content rules
    sec6 = section_text(lines, heads, 6).lower()
    for needed in ("numbers ledger", "re-read", "5 loops", "self-score"):
        if needed not in sec6:
            problems.append(f"self-check missing: {needed}")
    sec7 = section_text(lines, heads, 7)
    if '"hermes-done/1"' not in sec7 and "hermes-done/1" not in sec7:
        problems.append("done.json section missing schema hermes-done/1")
    check_done_json(sec7, kind, problems)
    sec8 = section_text(lines, heads, 8)
    for needed in ("Self-score: X/10", "Completed N loops", "result.md", "progress.md", "done.json"):
        if needed not in sec8:
            problems.append(f"output locations section missing: {needed}")
    sec9 = section_text(lines, heads, 9).lower()
    for needed in ("blocked", "nebius", "secrets"):
        if needed not in sec9:
            problems.append(f"stop conditions missing: {needed}")

    low = text.lower()
    if kind in GAME_KINDS:
        if "playtest" not in sec6:
            problems.append("game self-check missing: real playtest")
        for needed in ("crazygames sdk v3", "poki", "natural pauses", "rewarded ads optional",
                       "muted", "ads fail"):
            if needed not in low:
                problems.append(f"portal-ads block missing: {needed}")
    if kind in HARNESS_KINDS:
        for needed in ("C:/AI/shared/hermes-tuning/tools/game-selfreview/selfreview.js",
                       "5 viewports", "console errors", "vision_analyze",
                       "deepseek v4.1 flash 1214"):
            if needed not in text and needed.lower() not in low:
                problems.append(f"acceptance tests missing: {needed}")
    if kind in UPLOAD_KINDS:
        for needed in ("game.zip", "covers", "gameplay", "descriptions", "submission checklist"):
            if needed not in low:
                problems.append(f"upload kit missing: {needed}")
    if kind in GAME_KINDS and not re.search(r"^###\s+Portal ads", text, re.M):
        problems.append("missing '### Portal ads' subsection")
    if kind in UPLOAD_KINDS and not re.search(r"^###\s+Upload kit", text, re.M):
        problems.append("missing '### Upload kit' subsection")
    if kind in HARNESS_KINDS:
        if not re.search(r"selfreview\.js\s+--build\s+\S+.*--out\s+qa\b.*--seconds\s+\d+", text):
            problems.append("harness command must run selfreview.js --build <dir> --out qa ... --seconds N")
        if "vision-merge.js --qa qa" not in text or "done-qa.js --qa qa" not in text:
            problems.append("vision merge / done-qa commands missing")
        if "SELFREVIEW PASS" not in text:
            problems.append("harness pass line missing")
    for needed in ("portal uploads", "slack", "unless the brief says so", "login", "payment",
                   "upload needed", "provider limits"):
        if needed not in low:
            problems.append(f"stop conditions missing: {needed}")

    return problems


def check_readme(tdir: Path, problems):
    rp = tdir / "README.md"
    if not rp.is_file():
        problems.append("README.md: missing index")
        return
    text = rp.read_text(encoding="utf-8", errors="replace")
    low = text.lower()
    for name in sorted(EXPECTED):
        if name not in text:
            problems.append(f"README.md: does not list {name}")
    for needed in ("placeholder", "template-lint.py", "parse_headers", "examples/game-build-example.md"):
        if needed.lower() not in low:
            problems.append(f"README.md: missing {needed}")


def main():
    script_dir = Path(__file__).resolve().parent
    ap = argparse.ArgumentParser(description="Lint job brief templates")
    ap.add_argument("--dir", default=None, help="templates folder (default: repo/deployed tune templates)")
    ap.add_argument("--skills", default=r"C:\hermes\home\profiles\hermes-tune\skills",
                    help="Hermes profile skills folder used to verify skill names")
    args = ap.parse_args()
    tdir = Path(args.dir).resolve() if args.dir else default_templates_dir(script_dir)
    skills_dir = Path(args.skills)
    skill_names = load_skill_names(skills_dir)

    if not tdir.is_dir():
        print(f"FAIL templates folder not found: {tdir}")
        return 1
    if not skill_names:
        print(f"FAIL skills folder has no SKILL.md files: {skills_dir}")
        return 1

    targets = []
    problems_all = []
    for name in sorted(EXPECTED):
        p = tdir / name
        if not p.is_file():
            problems_all.append(f"{name}: missing template")
        else:
            targets.append(p)
    check_readme(tdir, problems_all)
    ex_dir = tdir / "examples"
    if ex_dir.is_dir():
        targets.extend(sorted(ex_dir.glob("*.md")))

    for p in targets:
        kind = expected_kind(p.name)
        problems = lint_file(p, kind, skill_names)
        if kind is None:
            problems.append("file name is not a contract template")
        if problems:
            for pr in problems:
                problems_all.append(f"{p.name}: {pr}")
        else:
            print(f"OK   {p.name} ({kind})")

    print(f"--- {len(targets)} templates checked, {len(problems_all)} problems, skills={len(skill_names)}, dir={tdir}")
    if problems_all:
        for pr in problems_all:
            print(f"FAIL {pr}")
        return 1
    print("TEMPLATE-LINT PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
