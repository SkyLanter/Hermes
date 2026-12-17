#!/usr/bin/env python3
"""selftest.py - score one skill BEFORE and AFTER a curator patch (0-100).

Score:
  * skill_lint hard checks (frontmatter name/description, 8000-byte cap,
    Windows paths, named tools, forbidden terms, secrets): ANY problem -> 0
  * required phrases that must stay present ............ 50 pts (proportional)
  * forbidden phrases that must not appear ............. 20 pts (proportional)
  * lessons the skill must cover ....................... 30 pts (proportional)
      - case `lessons`: {"id", "groups": [[alt, alt], [alt]]} -> every group hit
      - runtime lesson (the repeat the patch must now cover): at least
        min(2, len(terms)) of the lesson's key terms must appear

Cases live in cases/<skill>.json:
  {"skill": "job-runbook", "required": ["progress.md", ...],
   "forbidden": ["TODO"], "lessons": [{"id": "...", "groups": [["a", "b"]]}]}

CLI:
  python selftest.py <skill_dir> [--cases DIR] [--lesson TEXT ...] [--json]
Exit 0 if hard checks pass, 1 otherwise (score is printed either way).
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOOLS = HERE.parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import skill_lint  # noqa: E402

MAX_BYTES = 8000
DEFAULT_CASES = HERE / "cases"

STOPWORDS = {
    "the", "and", "for", "are", "was", "were", "will", "would", "can", "could",
    "should", "not", "but", "its", "their", "there", "they", "them", "has",
    "have", "had", "been", "being", "because", "while", "where", "which",
    "what", "who", "how", "why", "you", "your", "our", "out", "off", "too",
    "very", "more", "most", "much", "many", "some", "any", "all", "each",
    "other", "one", "two", "three", "first", "second", "next", "last", "this",
    "that", "then", "than", "when", "with", "from", "into", "over", "under",
    "also", "still", "just", "like", "made", "make", "using", "used", "use",
    "rule", "rules", "lesson", "lessons", "note", "notes", "keep", "keeps",
    "gate", "gates", "never", "always", "must", "every", "after", "before",
    "only", "same", "does", "did", "done", "get", "got", "set", "put", "yet",
    "into", "about", "again", "back", "copy", "copied", "write", "written",
    "check", "checked", "run", "runs", "new", "old", "own", "per", "via",
}

_WORD_RE = re.compile(r"[a-z][a-z0-9-]{3,}")
_TOOL_CACHE: set[str] | None = None


def _tool_names() -> set[str]:
    global _TOOL_CACHE
    if _TOOL_CACHE is None:
        _TOOL_CACHE, _ = skill_lint.build_tool_index()
    return _TOOL_CACHE


def key_terms(text: str, limit: int = 3) -> list[str]:
    """Distinctive words of a lesson: longest content words first (most specific first)."""
    cands: list[tuple[int, int, str]] = []
    for pos, tok in enumerate(_WORD_RE.findall(text.lower())):
        tok = tok.strip("-")
        if len(tok) < 4 or tok in STOPWORDS or tok.isdigit():
            continue
        if any(tok in c[2] or c[2] in tok for c in cands):
            continue
        cands.append((pos, len(tok), tok))
    cands.sort(key=lambda c: (-c[1], c[0]))
    return [c[2] for c in cands[:limit]]


def load_case(cases_dir: Path | None, skill_name: str) -> dict:
    if not cases_dir:
        return {}
    p = Path(cases_dir) / f"{skill_name}.json"
    if not p.is_file():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def skill_text(skill_dir: Path) -> str:
    parts: list[str] = []
    sm = skill_dir / "SKILL.md"
    if sm.is_file():
        parts.append(sm.read_text(encoding="utf-8", errors="replace"))
    ref = skill_dir / "references"
    if ref.is_dir():
        for f in sorted(ref.rglob("*.md")):
            parts.append(f.read_text(encoding="utf-8", errors="replace"))
    return "\n".join(parts).lower()


def _lesson_covered(text_lower: str, lesson: dict) -> bool:
    """Case lesson: every group needs one alternative present."""
    for group in lesson.get("groups", []):
        alts = [group] if isinstance(group, str) else list(group)
        if not any(str(a).lower() in text_lower for a in alts):
            return False
    return True


def _runtime_covered(text_lower: str, terms: list[str]) -> tuple[bool, list[str]]:
    hits = [t for t in terms if t.lower() in text_lower]
    need = len(terms)
    return len(hits) >= need, [t for t in terms if t not in hits]


def score_skill(skill_dir, case: dict | None = None, lesson_texts: list[str] | None = None,
                text_override: str | None = None) -> dict:
    """Return {name, score, hard_ok, lint_ok, problems, parts, missing}.

    text_override scores a proposed SKILL.md text without writing it (dry run).
    """
    skill_dir = Path(skill_dir)
    case = case or {}
    lint = skill_lint.lint_skill(skill_dir, _tool_names())
    text = text_override.lower() if text_override is not None else skill_text(skill_dir)
    problems = list(lint.get("problems", []))
    hard_ok = not problems

    required = [str(x) for x in case.get("required", []) if str(x).strip()]
    req_missing = [p for p in required if p.lower() not in text]
    req_frac = 1.0 if not required else (len(required) - len(req_missing)) / len(required)

    forbidden = [str(x) for x in case.get("forbidden", []) if str(x).strip()]
    forb_found = [p for p in forbidden if p.lower() in text]
    forb_frac = 1.0 if not forbidden else (len(forbidden) - len(forb_found)) / len(forbidden)

    lesson_results: list[dict] = []
    for les in case.get("lessons", []):
        ok = _lesson_covered(text, les)
        lesson_results.append({"id": les.get("id", "case-lesson"), "source": "case",
                               "ok": ok, "terms": [], "missing": []})
    for ltext in (lesson_texts or []):
        terms = key_terms(ltext)
        ok, missing = _runtime_covered(text, terms)
        lesson_results.append({"id": "runtime:" + " ".join(terms), "source": "runtime",
                               "ok": ok, "terms": terms, "missing": missing})
    total_lessons = len(lesson_results)
    covered = sum(1 for r in lesson_results if r["ok"])
    les_frac = 1.0 if total_lessons == 0 else covered / total_lessons

    if hard_ok:
        raw = 50.0 * req_frac + 20.0 * forb_frac + 30.0 * les_frac
        score = int(round(raw))
    else:
        score = 0
    return {
        "name": skill_dir.name,
        "score": score,
        "hard_ok": hard_ok,
        "lint_ok": hard_ok,
        "problems": problems,
        "required": {"total": len(required), "missing": req_missing},
        "forbidden": {"total": len(forbidden), "found": forb_found},
        "lessons": lesson_results,
        "missing": req_missing + [f"lesson missing: {r['id']} ({','.join(r['missing'])})"
                                  for r in lesson_results if not r["ok"]],
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Score a Hermes skill 0-100 (lint + eval case + lessons).")
    ap.add_argument("skill_dir")
    ap.add_argument("--cases", default=str(DEFAULT_CASES))
    ap.add_argument("--lesson", action="append", default=[], help="lesson text the skill must now cover")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    sd = Path(a.skill_dir)
    if not (sd / "SKILL.md").is_file():
        print(f"selftest: no SKILL.md in {sd}")
        return 1
    case = load_case(Path(a.cases) if a.cases else None, sd.name)
    res = score_skill(sd, case, a.lesson)
    if a.json:
        print(json.dumps(res, indent=2))
    else:
        print(f"{res['name']}: score={res['score']}/100 hard_ok={res['hard_ok']}")
        for p in res["problems"]:
            print(f"  lint: {p}")
        for m in res["missing"]:
            print(f"  missing: {m}")
    return 0 if res["hard_ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
