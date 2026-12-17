#!/usr/bin/env python3
"""jobtypes.py - E-4/E-5: per job-type toolset trim + call budgets for headless Hermes jobs.

Data: job-types.json (deployed to C:\\AI\\shared\\hermes-tuning\\b\\config\\job-types.json).

Public API (stdlib only, no third-party packages):
    load_types(path=None) -> dict            the parsed job-types.json ("types" dict is inside)
    classify(brief_text) -> str              job type name (one of the keys in job-types.json)
    get_type(job_type) -> dict               the settings dict for one type (falls back to "default")
    toolsets_for(job_type) -> list[str]      toolsets + mcp-<server> names, or "no_mcp" when mcp is empty
    skills_for(job_type) -> list[str]        skills to preload
    build_args(job_type) -> list[str]        extra hermes args for the `hermes -p <profile> -z PROMPT ...` form
    max_turns(job_type) -> int               == call_budget (hard 400, easy 150)
    call_budget(job_type) -> int
    run_budget_s(job_type) -> int
    build_chat_args(job_type) -> list[str]   --max-turns / --run-budget flags (only valid on `hermes chat -q`)
    reasoning_for(job_type) -> str           "max" | "normal" (per-type reasoning effort, B5)
    reasoning_args(brief_text) -> list[str]  ["--reasoning", "max"] for max types, [] for normal
    gate_toolsets() -> tuple[str, ...]       toolsets the done.json gate depends on (every type keeps them)
    missing_gate_toolsets(job_type) -> list[str]  gate toolsets absent from this type's effective list

[R1-B B1] GATE_TOOLSETS = ("file", "terminal") are present in EVERY job type, and the game kinds
(game-build, game-polish, game-packaging) keep the vision toolset (vision_analyze) + browser +
mcp-playwright + code_execution so screenshot checks, the harness QA gate (vision_checked >= 5),
qa files, done.json and the upload kit all work. Review also carries vision to judge screenshots.

Reasoning effort (B5, Boss approved 2026-12-17): MAX for hard jobs (game-build, game-polish,
coding, review - includes Unreal C++ / Blender / debug-fix briefs via keyword rules) and NORMAL
(no --reasoning flag; hermes default) for easy jobs (game-design, game-packaging, writing,
research, default). Model and provider order are unchanged.

Why build_args has no --max-turns (measured 2026-12-16, hermes 1.0.4):
  `hermes -p hermes-tune -z PROMPT --max-turns 3` exits 2 ("'3' is not a `hermes` command").
  --max-turns and --run-budget exist only on the `chat` subcommand parser; -z, -t, -s and
  --usage-file exist on the top-level parser. `hermes chat -q PROMPT --max-turns 3` stopped a
  10-file chain after 3 reads, but the chat form ignores --usage-file (tested), and the
  HERMES_MAX_ITERATIONS env var is NOT honoured on the -z path with -p (tested: 11 calls with
  env=3, because the gateway re-reads agent.max_turns from the profile config). So on the -z
  command line the per-run knobs are only -t and -s; per-type max_turns is enforced once the
  worker switches to the chat form (build_chat_args) or the profile sets agent.max_turns.
  Details and measurements: tune/proposed-live/budget-enforcement.md.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

DEPLOY_PATH = Path(r"C:\AI\shared\hermes-tuning\b\config\job-types.json")
ENV_PATH = "HERMES_JOB_TYPES"
MCP_PREFIX = "mcp-"          # mcp-<server> selects one MCP server; "no_mcp" disables all MCP
NO_MCP = "no_mcp"

_CACHE: dict = {}


class JobTypesError(Exception):
    pass


def _candidate_paths(path=None):
    if path:
        return [Path(path)]
    out = []
    if os.environ.get(ENV_PATH):
        out.append(Path(os.environ[ENV_PATH]))
    out.append(DEPLOY_PATH)
    # repo layout: tune/tools-b/jobtypes.py + tune/config-b/job-types.json
    out.append(Path(__file__).resolve().parent.parent / "config-b" / "job-types.json")
    return out


def config_path() -> Path:
    """Return the job-types.json path load_types() resolves to (env override, DEPLOY_PATH, repo copy)."""
    cands = _candidate_paths()
    for p in cands:
        if p.is_file():
            return p
    raise JobTypesError(f"job-types.json not found ({', '.join(str(p) for p in cands)})")


def load_types(path=None) -> dict:
    """Load and validate job-types.json. Raises JobTypesError on a missing/invalid file."""
    last = None
    for p in _candidate_paths(path):
        try:
            if p.is_file():
                data = json.loads(p.read_text(encoding="utf-8"))
                _validate(data, p)
                _CACHE["path"], _CACHE["data"] = str(p), data
                return data
            last = f"not found: {p}"
        except JobTypesError:
            raise
        except Exception as e:  # bad json etc.
            raise JobTypesError(f"bad job-types.json at {p}: {e}") from e
    raise JobTypesError(f"job-types.json not found ({last})")


def _validate(data: dict, p) -> None:
    if not isinstance(data, dict) or not isinstance(data.get("types"), dict):
        raise JobTypesError(f"{p}: missing 'types' object")
    types = data["types"]
    for required in ("default",):
        if required not in types:
            raise JobTypesError(f"{p}: missing type '{required}'")
    for name, t in types.items():
        if not isinstance(t, dict):
            raise JobTypesError(f"{p}: type '{name}' is not an object")
        for k in ("toolsets", "skills", "mcp"):
            if not isinstance(t.get(k), list) or not all(isinstance(x, str) and x for x in t[k]):
                raise JobTypesError(f"{p}: type '{name}' field '{k}' must be a list of names")
        for k in ("max_turns", "call_budget", "run_budget_s"):
            v = t.get(k)
            if isinstance(v, bool) or not isinstance(v, (int, float)) or v <= 0:
                raise JobTypesError(f"{p}: type '{name}' field '{k}' must be a positive number")
        if t.get("difficulty") not in ("easy", "hard"):
            raise JobTypesError(f"{p}: type '{name}' difficulty must be easy|hard")
        if t.get("reasoning") not in ("max", "normal"):
            raise JobTypesError(f"{p}: type '{name}' field 'reasoning' must be max|normal")


def _types() -> dict:
    # No swallowing here: a broken/missing job-types.json must raise so callers (worker hook)
    # can fall back to the old command instead of silently using an empty type table.
    return load_types()["types"]


def get_type(job_type) -> dict:
    types = _types()
    if job_type in types:
        return types[job_type]
    return types.get("default") or {
        "toolsets": ["file", "terminal", "skills", "todo"], "skills": ["job-runbook"], "mcp": [],
        "max_turns": 150, "call_budget": 150, "run_budget_s": 3600, "difficulty": "easy",
        "reasoning": "normal"}


# ---- classification -------------------------------------------------------------------------------
# Header lines are read only from the top of the brief (the dispatcher's parse_headers reads 12 lines).
HEADER_LINES = 12
_TYPE_NAMES = ("game-design", "game-build", "game-polish", "game-packaging",
               "coding", "writing", "research", "review", "default")
_KIND_ALIASES = {
    "game-design": "game-design", "gamedesign": "game-design", "game design": "game-design",
    "game-build": "game-build", "gamebuild": "game-build", "game build": "game-build",
    "game-polish": "game-polish", "gamepolish": "game-polish", "game polish": "game-polish",
    "game-packaging": "game-packaging", "gamepackaging": "game-packaging",
    "game packaging": "game-packaging", "game-package": "game-packaging", "packaging": "game-packaging",
    "coding": "coding", "code": "coding", "dev": "coding", "bugfix": "coding", "fix": "coding",
    "writing": "writing", "write": "writing", "docs": "writing", "content": "writing",
    "research": "research", "review": "review", "audit": "review", "qa-review": "review",
}
# Values allowed in a `game:` header. In the Batch A templates `game:` holds the game slug, so only
# stage words are honoured here; an unknown value falls through to the keyword scorer.
_GAME_STAGE = {
    "design": "game-design", "build": "game-build", "polish": "game-polish",
    "packaging": "game-packaging", "package": "game-packaging", "portal": "game-packaging",
}

# Weighted keyword fallback (used only when the headers do not settle the type). A keyword scores
# once per brief (presence), not per occurrence, so a long brief cannot win on repetition.
_KEYWORDS = {
    "game-build": [("phaser", 3), ("playable", 3), ("html5 game", 3), ("one long build", 4),
                   ("build a game", 4), ("core loop", 2), ("index.html", 2), ("gameplay", 2),
                   ("sprite", 2), ("levels", 1), ("arcade", 2), ("game", 1), ("build", 1)],
    "game-polish": [("polish pass", 4), ("polish", 3), ("defect", 3), ("existing game", 3),
                    ("fix listed", 3), ("regression", 2), ("game", 1)],
    "game-packaging": [("upload kit", 4), ("portal-ready", 4), ("portal ready", 4), ("packaging", 3),
                       ("crazygames", 3), ("itch.io", 2), ("game.zip", 3), ("store listing", 2),
                       ("covers", 1), ("game", 1)],
    "game-design": [("design doc", 4), ("design.md", 3), ("pitch", 2), ("gdd", 4),
                    ("game", 1)],
    "coding": [("commit", 3), ("git", 2), ("repo", 2), ("unit test", 3), ("tests pass", 3),
               ("py_compile", 3), ("python", 2), ("refactor", 3), ("script", 2),
               ("deploy", 2), ("bug", 1), ("code", 1), ("test", 1)],
    "writing": [("article", 3), ("blog", 3), ("newsletter", 3), ("draft", 2), ("copy", 1),
                ("essay", 3), ("outline", 1), ("pitch", 1), ("template", 1)],
    "research": [("research", 3), ("cited", 2), ("citations", 3), ("cite your", 2), ("sources", 2),
                 ("survey", 2), ("investigate", 2), ("compare", 1), ("market", 1)],
    "review": [("read-only review", 5), ("read-only check", 4), ("review", 3), ("audit", 3),
               ("critique", 3), ("find problems", 2), ("inspect", 1)],
}


def _header_value(text: str, key: str):
    pat = re.compile(r"^\s*" + re.escape(key) + r"\s*:\s*(.+?)\s*$", re.I)
    for line in (text or "").splitlines()[:HEADER_LINES]:
        m = pat.match(line)
        if m:
            return m.group(1).strip()
    return None


def classify(brief_text: str) -> str:
    """Brief text -> job type. Order: kind: header, game: header, keyword score, default."""
    text = brief_text or ""
    known = set(_types()) or set(_TYPE_NAMES)

    kind = _header_value(text, "kind")
    if kind:
        k = kind.strip().strip('"').strip("'").lower()
        norm = re.sub(r"[\s_]+", "-", k)
        mapped = (_KIND_ALIASES.get(k) or _KIND_ALIASES.get(norm)
                  or (k if k in known else None) or (norm if norm in known else None))
        if mapped and mapped in known:
            return mapped

    game = _header_value(text, "game")
    if game:
        g = game.strip().strip('"').strip("'").lower()
        if g in _GAME_STAGE and _GAME_STAGE[g] in known:
            return _GAME_STAGE[g]

    title = (_header_value(text, "title") or "").lower()
    # Keyword scoring ignores the header block: `review: no` / `kind:` lines must not count as keywords.
    body_text = "\n".join(l for l in text.splitlines()
                          if not re.match(r"^\s*(difficulty|review|notify|title|stage|kind|game|type|priority|urgent)\s*:", l, re.I))
    low = " " + re.sub(r"\s+", " ", body_text.lower()) + " " + title + " "
    # Game types only compete when the brief really is about a game: a game: header, "game" in the
    # title, or a strong game term. Otherwise "game.zip" in a template list would make a docs job
    # look like game-packaging.
    game_signal = bool(game) or "game" in title or any(
        k in low for k in ("phaser", "playable", "html5 game"))
    best, best_score = None, 0
    for jt, kws in _KEYWORDS.items():
        if jt not in known:
            continue
        if jt.startswith("game-") and not game_signal:
            continue
        score = 0
        for kw, w in kws:
            if kw in low:
                score += w + (w if kw in title else 0)  # a keyword in the title counts double
        if score > best_score:
            best, best_score = jt, score
    if best in (None, "default", "coding") and _hard_dev_hit(text):
        return "coding"
    return best or "default"


# B5 hard-dev keyword rules: Unreal/UE, C++ and Blender jobs, and debug/bug/fix jobs, with no type
# header, classify as coding (hard -> --reasoning max). A plain writing/marketing brief (article,
# blog, newsletter, campaign, seo, ...) never gets promoted by a stray "fix".
_HARD_DEV_STRONG = re.compile(r"\b(unreal(?:\s+engine)?|ue5|ue4|c\+\+|cpp|blender|bpy)\b", re.I)
_HARD_DEV_DEBUG = re.compile(r"\b(debug(?:ging)?|traceback|stack\s+trace|crash(?:es)?|bug(?:s|fix)?|broken|fix(?:es|ing|ed)?)\b", re.I)
_EASY_WRITING = re.compile(r"\b(article|blog|newsletter|marketing|campaign|social\s+media|seo|press\s+release|"
                           r"copywriting|ad\s+copy|brochure|flyer|tagline|slogan|landing\s+page|funnel|draft|essay|outline)\b", re.I)


def _hard_dev_hit(text: str) -> bool:
    text = text or ""
    if _HARD_DEV_STRONG.search(text):
        return True
    if _HARD_DEV_DEBUG.search(text):
        return not _EASY_WRITING.search(text)
    return False


# ---- args / env -----------------------------------------------------------------------------------
def _merge_mcp(names) -> list:
    mcp = [str(m).strip() for m in (names or []) if str(m).strip()]
    if not mcp:
        return [NO_MCP]
    out = []
    for m in mcp:
        out.append(m if m.startswith(MCP_PREFIX) else MCP_PREFIX + m)
    return out


def toolsets_for(job_type) -> list:
    """Toolsets to pass to -t: the type's toolsets plus mcp-<server> names, or no_mcp."""
    t = get_type(job_type)
    out = []
    for ts in list(t.get("toolsets") or []):
        if ts not in out:
            out.append(ts)
    for m in _merge_mcp(t.get("mcp")):
        if m not in out:
            out.append(m)
    return out


# [R1-B B1] Done.json gate dependencies: the agent writes result.md/done.json/qa files with the
# file toolset and runs its verification commands with terminal. Kept in every job kind.
GATE_TOOLSETS = ("file", "terminal")
GAME_KINDS = ("game-build", "game-polish", "game-packaging")


def gate_toolsets() -> tuple:
    return GATE_TOOLSETS


def missing_gate_toolsets(job_type) -> list:
    ts = toolsets_for(job_type)
    return [g for g in GATE_TOOLSETS if g not in ts]


def skills_for(job_type) -> list:
    return [str(s).strip() for s in (get_type(job_type).get("skills") or []) if str(s).strip()]


def build_args(job_type) -> list:
    """Extra args safe to append to the headless form `hermes -p <profile> -z PROMPT --usage-file F`."""
    args = ["-t", ",".join(toolsets_for(job_type))]
    skills = skills_for(job_type)
    if skills:
        args += ["-s", ",".join(skills)]
    return args


def max_turns(job_type) -> int:
    t = get_type(job_type)
    return int(t.get("call_budget") or t.get("max_turns") or 150)


def call_budget(job_type) -> int:
    return max_turns(job_type)


def run_budget_s(job_type) -> int:
    return int(get_type(job_type).get("run_budget_s") or 3600)


def build_chat_args(job_type) -> list:
    """Budget flags for `hermes chat -q PROMPT --max-turns N --run-budget S` (NOT valid with -z)."""
    return ["--max-turns", str(max_turns(job_type)), "--run-budget", str(run_budget_s(job_type))]


def reasoning_for(job_type) -> str:
    """Per-type reasoning effort: "max" for hard types, "normal" for easy ones. Raises on bad config."""
    return str(get_type(job_type).get("reasoning") or "normal")


def _explicit_difficulty(text: str) -> str:
    """`difficulty: hard|easy` from the brief header (first 12 lines, as the dispatcher parses it)."""
    for line in (text or "").splitlines()[:HEADER_LINES]:
        m = re.match(r"^\s*difficulty\s*:\s*(\S+)", line, re.I)
        if m:
            v = m.group(1).strip().strip('"').strip("'").lower()
            return v if v in ("hard", "easy") else ""
    return ""


def reasoning_for_brief(brief_text: str) -> str:
    """Reasoning effort for a BRIEF (not just the type): per-type effort, with one exception -
    an explicitly easy coding brief (`kind: coding` + `difficulty: easy`) keeps normal effort
    unless hard-job criteria apply (Unreal/UE, C++/Blender, debug/bug/crash/fix per _hard_dev_hit).
    Every other max type (game-build, game-polish, coding not marked easy) is always max."""
    jt = classify(brief_text)
    effort = reasoning_for(jt)
    if effort == "max" and jt == "coding" and _explicit_difficulty(brief_text) == "easy" \
            and not _hard_dev_hit(brief_text or ""):
        return "normal"
    return effort


def reasoning_args(brief_text: str) -> list:
    """["--reasoning", "max"] when the brief requires max effort, else [] (normal, no flag)."""
    return ["--reasoning", "max"] if reasoning_for_brief(brief_text) == "max" else []


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "--toolsets":  # effective toolset per job kind (B1)
        for name in load_types()["types"]:
            args = build_args(name)
            print(f"{name}: {args[1]} | {args[2] + ' ' + args[3] if len(args) > 3 else '-s -'}"
                  f" | gate_gaps={missing_gate_toolsets(name)}")
    elif len(sys.argv) > 1:  # classify a brief file
        print(classify(Path(sys.argv[1]).read_text(encoding="utf-8", errors="replace")))
    else:
        for name in load_types()["types"]:
            print(f"{name}: {build_args(name)} | chat: {build_chat_args(name)} | reasoning: {reasoning_for(name)}")
