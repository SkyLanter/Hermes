#!/usr/bin/env python3
"""vault_note_from_job.py - write a vault job-result note (and lesson note) from a finished job folder.

Usage:
    python vault_note_from_job.py <shared job folder> [--vault-root <dir>] [--source hermes]

Reads result.md / done.json / status.json (and brief.md if present) READ-ONLY and writes:
  * one type=job-result note with job id, status, self-score, commits, summary, open items
  * one type=lesson note when result.md has a "Lessons" section or "Lesson:" bullets
Notes go through vault_note.py (keywords, secret stripping, size cap, dedupe, index).
Never writes inside the job folder.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import vault_note  # noqa: E402

# [R1-B B5/B6b] AUTOMATIC job notes only use these approved, sanitized fields. Free prose from
# result.md / brief.md is NOT copied into persistent notes unless the caller opts in explicitly
# (include_summary / include_lessons, still fully redacted).
AUTO_FIELDS = ("job_id", "title", "state", "self_score", "loops", "commits", "open_items",
               "result_path")
PROSE_FIELDS = ("summary", "lessons")  # opt-in only
MAX_TITLE, MAX_FIELD, MAX_COMMIT = 120, 140, 160

STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "into", "are", "was", "were",
    "has", "have", "had", "not", "but", "all", "any", "can", "will", "only", "then",
    "than", "when", "what", "who", "how", "why", "its", "it's", "our", "your", "their",
    "they", "them", "there", "here", "also", "more", "most", "some", "such", "each",
    "per", "via", "use", "used", "using", "one", "two", "three", "new", "now", "job",
    "jobs", "test", "copy", "true", "false", "null", "none", "result", "result.md",
    "done", "json", "brief", "progress", "work", "folder", "file", "files", "path",
}


def read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _redact_text(text: str) -> str:
    return vault_note.redact_secrets(text or "")[0]


def _redact_value(value):
    if isinstance(value, str):
        return _redact_text(value)
    if isinstance(value, list):
        return [_redact_value(v) for v in value]
    if isinstance(value, dict):
        return {k: _redact_value(v) for k, v in value.items()}
    return value


def _clean_field(value, limit=MAX_FIELD) -> str:
    """Sanitize one structured field: redact secrets, strip control chars, collapse whitespace."""
    text = _redact_text(str(value if value is not None else ""))
    text = re.sub(r"[\x00-\x1f\x7f]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit]


def _clean_job_id(value) -> str:
    text = _clean_field(value, 120)
    text = re.sub(r"[^A-Za-z0-9._-]+", "-", text).strip("-.")
    return text[:120]


def _number(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return value
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None


def load_job(job_dir: Path) -> dict:
    result = read_text(job_dir / "result.md")
    done_raw = read_text(job_dir / "done.json")
    status_raw = read_text(job_dir / "status.json")
    brief = read_text(job_dir / "brief.md")
    if not (result or done_raw or status_raw):
        raise ValueError(
            f"no result.md / done.json / status.json in {job_dir} - not a finished job folder")
    try:
        done = json.loads(done_raw) if done_raw else {}
    except Exception:
        done = {}
    try:
        status = json.loads(status_raw) if status_raw else {}
    except Exception:
        status = {}
    if not isinstance(done, dict):
        done = {}
    if not isinstance(status, dict):
        status = {}
    # Redact at the source so summaries, lessons and derived keywords never see a raw secret.
    result = _redact_text(result)
    brief = _redact_text(brief)
    done = _redact_value(done)
    status = _redact_value(status)

    title = ""
    m = re.search(r"^title:\s*(.+)$", brief, re.M)
    if m:
        title = m.group(1).strip()
    if not title:
        m = re.search(r"^#\s+(.+)$", result, re.M)
        if m:
            title = re.sub(r"\s+", " ", m.group(1)).strip()
    if not title:
        title = job_dir.name

    state = (done.get("status") or status.get("state") or status.get("status")
             or "finished")
    return {
        "job_id": job_dir.name,
        "job_dir": job_dir,
        "title": title,
        "result": result,
        "done": done,
        "status": status,
        "state": str(state),
    }


def summarize_result(result: str, limit: int = 320) -> str:
    result = _redact_text(result)
    para = []
    for line in (result or "").splitlines():
        s = line.strip()
        if not s:
            if para:
                break
            continue
        if s.startswith("#") or s.startswith("|") or s.startswith("```"):
            if para:
                break
            continue
        if s.startswith("- ") or s.startswith("* ") or re.match(r"^\d+[.)]\s", s):
            if para:
                break
            continue
        para.append(s)
    text = re.sub(r"\s+", " ", " ".join(para)).strip()
    if not text:
        for line in (result or "").splitlines():
            s = line.strip().strip("#").strip()
            if s:
                text = s
                break
    if len(text) > limit:
        text = text[:limit - 3].rstrip() + "..."
    return text


def derive_keywords(weighted_texts, extra, minimum=5, maximum=10):
    counts = {}
    for weight, text in weighted_texts:
        text = _redact_text(text)
        for tok in re.findall(r"[a-z0-9][a-z0-9._-]{2,}", (text or "").lower()):
            tok = tok.strip("._-")
            if len(tok) < 3 or tok in STOPWORDS:
                continue
            counts[tok] = counts.get(tok, 0) + weight
    out = []
    for item in extra:
        ck = vault_note.clean_keyword(item)
        if ck and ck not in out:
            out.append(ck)
    ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    for tok, _score in ranked:
        if len(out) >= maximum:
            break
        if tok not in out:
            out.append(tok)
    for filler in ("hermes", "vault", "note", "event"):
        if len(out) >= minimum:
            break
        if filler not in out:
            out.append(filler)
    return out[:maximum]


def extract_lessons(result_text: str):
    result_text = _redact_text(result_text)
    lessons = []
    lines = (result_text or "").splitlines()
    heading_re = re.compile(r"^(#{1,6})\s+(.*\blessons?\b.*)$", re.I)
    bullet_re = re.compile(r"^\s*[-*]\s*(?:lesson|lessons|pitfall|rule)\s*[:=-]\s*(.+)$", re.I)
    i = 0
    while i < len(lines):
        raw = lines[i].strip()
        hm = heading_re.match(raw)
        if hm:
            level = len(hm.group(1))
            i += 1
            while i < len(lines):
                s = lines[i].strip()
                nh = re.match(r"^(#{1,6})\s+", s)
                if nh and len(nh.group(1)) <= level:
                    break
                if s and not s.startswith("|"):
                    cleaned = re.sub(r"^(?:[-*]|\d+[.)])\s+", "", s).strip()
                    if cleaned:
                        lessons.append(cleaned)
                i += 1
            continue
        bm = bullet_re.match(lines[i])
        if bm:
            lessons.append(bm.group(1).strip())
        i += 1
    out = []
    for item in lessons:
        item = re.sub(r"\s+", " ", item).strip()
        if len(item) > 3 and item not in out:
            out.append(item)
    return out[:8]


def build_job_note(info: dict, include_summary: bool = False):
    """[R1-B B5/B6b] Automatic job note = approved sanitized fields only:
    job_id, title, status, self_score, loops, commits (count + short sanitized lines),
    open_items, result_path. result.md prose is dropped unless include_summary=True."""
    done = info["done"]
    status = info["status"]
    job_id = _clean_job_id(info["job_id"])
    title = _clean_field(info["title"], MAX_TITLE) or job_id
    state = _clean_field(info["state"], 40) or "finished"
    score = _number(done.get("self_score", status.get("self_score")))
    loops = _number(done.get("loops", status.get("loops")))
    if loops is not None and float(loops).is_integer():
        loops = int(loops)
    commits = done.get("commits") or status.get("commits") or []
    if not isinstance(commits, list):
        commits = [str(commits)]
    commits = [_clean_field(c, MAX_COMMIT) for c in commits][:5]
    commits = [c for c in commits if c]
    open_items = done.get("open_items") or status.get("open_items") or []
    if not isinstance(open_items, list):
        open_items = [str(open_items)]
    open_items = [_clean_field(x, MAX_FIELD) for x in open_items][:3]
    open_items = [x for x in open_items if x]
    summary = _clean_field(summarize_result(info["result"]), 320) if include_summary else ""

    lines = [f"# {title}", "", f"- Job: {job_id}", f"- Status: {state}"]
    if score is not None:
        lines.append(f"- Self-score: {score}/10")
    if loops is not None:
        lines.append(f"- Completed loops: {loops}")
    if commits:
        lines.append(f"- Commits: {len(commits)}")
        for c in commits[:2]:
            lines.append(f"  - {c}")
    if summary:
        lines.append(f"- Summary: {summary}")
    if open_items:
        lines.append(f"- Open items: {'; '.join(open_items)}")
    lines.append(f"- Result file: {_clean_field(info['job_dir'] / 'result.md', 260)}")
    lines.append(f"- Auto fields: {', '.join(AUTO_FIELDS)}")
    body = "\n".join(lines)

    keywords = derive_keywords(
        [(3, title), (2, job_id), (1, summary),
         (1, " ".join(commits[:5]))],
        ["job-result", "hermes"],
    )
    return {
        "type": "job-result", "title": title, "body": body,
        "keywords": keywords, "tags": ["job-result", state],
        "job_id": job_id,
    }


def build_lesson_note(info: dict, lessons):
    title = _clean_field(info["title"], MAX_TITLE) or _clean_job_id(info["job_id"])
    short = title[:80]
    clean_lessons = [_clean_field(x, 240) for x in lessons]
    clean_lessons = [x for x in clean_lessons if x]
    lines = [f"# Lessons from {short}", ""]
    for item in clean_lessons:
        lines.append(f"- {item}")
    lines.extend(["", f"- Job: {_clean_job_id(info['job_id'])}",
                  f"- Result file: {_clean_field(info['job_dir'] / 'result.md', 260)}"])
    body = "\n".join(lines)
    keywords = derive_keywords(
        [(3, short), (2, " ".join(clean_lessons)), (1, _clean_job_id(info["job_id"]))],
        ["lesson", "hermes"],
    )
    return {
        "type": "lesson", "title": f"Lessons from {short}", "body": body,
        "keywords": keywords, "tags": ["lesson", "job-result"],
        "job_id": _clean_job_id(info["job_id"]),
    }


def write_from_job(job_dir, vault_root=None, source="hermes",
                   index_cap=vault_note.DEFAULT_INDEX_CAP, update=False,
                   include_summary: bool = False, include_lessons: bool = False):
    """Automatic (default) notes contain approved sanitized fields only. result.md prose
    (summary/lessons) is included ONLY when the caller explicitly opts in; even then it is
    redacted + sanitized."""
    job_dir = Path(job_dir)
    if not job_dir.is_dir():
        raise ValueError(f"job folder not found: {job_dir}")
    info = load_job(job_dir)
    results = {"job_id": info["job_id"], "job_result": None, "lesson": None,
               "lessons_found": [], "auto_fields": list(AUTO_FIELDS),
               "prose_included": bool(include_summary or include_lessons)}
    jn = build_job_note(info, include_summary=include_summary)
    res = vault_note.write_note(
        source=source, type=jn["type"], title=jn["title"], body=jn["body"],
        keywords=jn["keywords"], tags=jn["tags"], job_id=jn["job_id"],
        vault_root=vault_root, index_cap=index_cap, update=update,
    )
    results["job_result"] = res
    if include_lessons:
        lessons = extract_lessons(info["result"])
        results["lessons_found"] = lessons
        if lessons:
            ln = build_lesson_note(info, lessons)
            results["lesson"] = vault_note.write_note(
                source=source, type=ln["type"], title=ln["title"], body=ln["body"],
                keywords=ln["keywords"], tags=ln["tags"], job_id=ln["job_id"],
                vault_root=vault_root, index_cap=index_cap, update=update,
            )
    return results


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Write a vault job-result note (and lesson note) from a finished job folder")
    ap.add_argument("job_folder")
    ap.add_argument("--vault-root", default=None)
    ap.add_argument("--source", default="hermes", choices=vault_note.SOURCES)
    ap.add_argument("--index-cap", type=int, default=vault_note.DEFAULT_INDEX_CAP)
    ap.add_argument("--update", action="store_true")
    ap.add_argument("--include-summary", action="store_true",
                    help="opt-in: add the sanitized first result.md paragraph (off by default)")
    ap.add_argument("--include-lessons", action="store_true",
                    help="opt-in: also write a redacted lesson note from result.md Lessons (off by default)")
    args = ap.parse_args(argv)
    try:
        res = write_from_job(
            args.job_folder, vault_root=args.vault_root, source=args.source,
            index_cap=args.index_cap, update=args.update,
            include_summary=args.include_summary, include_lessons=args.include_lessons,
        )
    except (ValueError, TimeoutError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    vault_note._report_result("vault_note_from_job job-result", res["job_result"])
    if res["lesson"] is not None:
        vault_note._report_result("vault_note_from_job lesson", res["lesson"])
    elif args.include_lessons:
        print("vault_note_from_job lesson: none found in result.md")
    else:
        print("vault_note_from_job lesson: skipped (auto notes use approved fields only; --include-lessons to opt in)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
