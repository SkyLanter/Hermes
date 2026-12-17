#!/usr/bin/env python3
"""vault_note.py - keyword-tagged HermesVault notes, index and search (TEST copy, stdlib only).

Commands (python vault_note.py <command> ...):
  write    write ONE short note (body <= 2500 chars) with YAML frontmatter
  search   search Hermes/00-INDEX.md and Retard-Notes/00-INDEX.md, print best rows + note paths
  recent   print the newest rows from both indexes
  roundup  summarize one day's notes for a source into one note (dedupe applies)

Test vault default: C:\\Users\\skyla\\Documents\\HermesVault\\99-TUNE-TEST
  notes:    <vault>\\Hermes\\notes\\<YYYYMMDD-HHMM>-<source>-<type>-<slug>.md
  index:    <vault>\\Hermes\\00-INDEX.md  (newest first, 400 rows, atomic + lock file)
  archive:  <vault>\\Hermes\\00-INDEX-archive-<YYYYMM>.md
Never writes outside <vault>\\Hermes. Secrets are stripped to [REDACTED].
"""
from __future__ import annotations

import argparse
import datetime as dt
import difflib
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path

DEFAULT_VAULT = Path(os.environ.get(
    "HERMES_VAULT_NOTES_ROOT", r"C:\Users\skyla\Documents\HermesVault\99-TUNE-TEST"))
HERMES_SUBDIR = "Hermes"
NOTES_SUBDIR = "notes"
INDEX_NAME = "00-INDEX.md"
RETARD_BRAIN_SUBDIR = "00-RETARD-BRAIN"  # [R1-B B5/B6] real vault index lives here (read-only)
LOCK_NAME = "00-INDEX.lock"
LOG_NAME = ".vault-notes.log"

SOURCES = ("hermes", "hermes-slave", "scar", "acer")
TYPES = ("lesson", "decision", "procedure", "fact", "job-result")
MIN_KEYWORDS, MAX_KEYWORDS = 5, 10
MAX_BODY = 2500
DEFAULT_INDEX_CAP = 400
DEDUPE_DAYS = 7
DEDUPE_THRESHOLD = 0.80
LOCK_TIMEOUT = 10.0
LOCK_STALE = 120.0
REDACTED = "[REDACTED]"

SECRET_PATTERNS = [
    ("private key block", re.compile(
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S)),
    ("OpenAI-style key", re.compile(r"\bsk-[A-Za-z0-9_-]{16,}")),
    ("GitHub token", re.compile(
        r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})")),
    ("Slack token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    ("AWS access key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_-]{20,}")),
    # [R1-B B5/B6b] NO minimum value length for explicitly identified secrets: any non-empty value
    # after password/pwd/pass/secret/token/api_key=... and any value after Bearer is redacted.
    # Prose without an assignment ("password rules", "token count", "Bearer tokens") is untouched.
    ("Bearer token", re.compile(r"(?i)\bBearer\s+(?!tokens?\b)[^\s'\",;]+")),
    ("assigned secret", re.compile(
        r"(?i)(?<![A-Za-z])(?:api[_\s-]?key|apikey|client[_\s-]?secret|access[_\s-]?key|"
        r"password|passwd|passphrase|pwd|pass|secret|token)\b['\"]?\s*[:=]\s*"
        r"(?:['\"][^'\"\n]+['\"]|[^\s'\",;]+)")),
]


# ---------------------------------------------------------------- helpers

def redact_secrets(text):
    """Strip secret-looking strings. Returns (clean_text, count)."""
    out = text or ""
    count = 0
    for _name, rx in SECRET_PATTERNS:
        out, n = rx.subn(REDACTED, out)
        count += n
    return out, count


def split_list(value):
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        items = [str(x) for x in value]
    else:
        items = str(value).split(",")
    return [x.strip() for x in items if x.strip()]


def clean_keyword(word):
    w, _ = redact_secrets(str(word))
    w = re.sub(r"[|,\[\]{}]", " ", w)
    w = w.replace("REDACTED", "redacted")
    w = re.sub(r"[^A-Za-z0-9 _.+/-]", "", w)
    w = re.sub(r"\s+", " ", w).strip().lower()
    return w


def clean_tag(tag):
    t, _ = redact_secrets(str(tag))
    t = re.sub(r"[|,\[\]{}]", " ", t)
    t = re.sub(r"[^A-Za-z0-9 _.+/-]", "", t)
    return re.sub(r"\s+", " ", t).strip().lower()


def now_iso():
    return dt.datetime.now().astimezone().isoformat(timespec="minutes")


def normalize_date(value):
    if not value:
        return now_iso()
    s = str(value).strip()
    local_tz = dt.datetime.now().astimezone().tzinfo
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        d = dt.date.fromisoformat(s)
        return dt.datetime(d.year, d.month, d.day, 12, 0, tzinfo=local_tz).isoformat(
            timespec="minutes")
    try:
        parsed = dt.datetime.fromisoformat(s)
    except ValueError as exc:
        raise ValueError(f"bad date {value!r}: {exc}") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=local_tz)
    return parsed.isoformat(timespec="minutes")


def parse_datetime(value):
    s = (value or "").strip()
    try:
        parsed = dt.datetime.fromisoformat(s)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.datetime.now().astimezone().tzinfo)
    return parsed


def slugify(text, maxlen=40):
    s = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    s = s[:maxlen].strip("-")
    return s or "note"


def vault_paths(vault_root=None):
    root = Path(vault_root) if vault_root else DEFAULT_VAULT
    hermes = root / HERMES_SUBDIR
    return {
        "root": root,
        "hermes": hermes,
        "notes": hermes / NOTES_SUBDIR,
        "index": hermes / INDEX_NAME,
        "lock": hermes / LOCK_NAME,
        "log": hermes / NOTES_SUBDIR / LOG_NAME,
        "retard_index": root / "Retard-Notes" / INDEX_NAME,
        # [R1-B B5/B6] real Retard-Brain master index - READ ONLY, never a write target
        "retard_brain_index": root / RETARD_BRAIN_SUBDIR / INDEX_NAME,
    }


def append_log(vault_root, line):
    line, _ = redact_secrets(str(line))
    p = vault_paths(vault_root)["log"]
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "a", encoding="utf-8") as fh:
            fh.write(time.strftime("%Y-%m-%d %H:%M:%S ") + line + "\n")
    except OSError:
        pass


def atomic_write(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        # Windows: os.replace can hit a transient PermissionError/WinError 5 or 32 while
        # another process (Obsidian, antivirus, indexer) briefly holds the destination open.
        for attempt in range(20):
            try:
                os.replace(tmp, path)
                break
            except OSError as exc:
                transient = isinstance(exc, PermissionError) or getattr(exc, "winerror", None) in (5, 32, 33)
                if not transient or attempt == 19:
                    raise
                time.sleep(0.05 * (attempt + 1) if attempt < 10 else 0.5)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


class FileLock:
    """Simple O_EXCL lock file with timeout and stale-lock recovery."""

    def __init__(self, path, timeout=LOCK_TIMEOUT, stale=LOCK_STALE):
        self.path = Path(path)
        self.timeout = float(timeout)
        self.stale = float(stale)
        self.held = False

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        deadline = time.time() + self.timeout
        while True:
            try:
                fd = os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                try:
                    os.write(fd, f"{os.getpid()} {time.time():.3f}\n".encode())
                finally:
                    os.close(fd)
                self.held = True
                return self
            except FileExistsError:
                try:
                    if time.time() - self.path.stat().st_mtime > self.stale:
                        self.path.unlink(missing_ok=True)
                        continue
                except FileNotFoundError:
                    continue
                if time.time() >= deadline:
                    raise TimeoutError(
                        f"index lock timeout after {self.timeout:.1f}s: {self.path}")
                time.sleep(0.05)

    def __exit__(self, exc_type, exc, tb):
        if self.held:
            try:
                self.path.unlink()
            except FileNotFoundError:
                pass
            self.held = False
        return False


# ---------------------------------------------------------------- note files

def _yaml_list(items):
    return "[" + ", ".join(json.dumps(str(x), ensure_ascii=False) for x in items) + "]"


def _yaml_scalar(text):
    s = str(text or "")
    if s and re.fullmatch(r"[A-Za-z0-9._/-]+", s):
        return s
    return json.dumps(s, ensure_ascii=False)


def render_note(meta, body):
    lines = [
        "---",
        f"date: {meta['date']}",
        f"source: {meta['source']}",
        f"type: {meta['type']}",
        f"tags: {_yaml_list(meta['tags'])}",
        f"keywords: {_yaml_list(meta['keywords'])}",
        f"job_id: {_yaml_scalar(meta['job_id'])}",
        "---",
        "",
        body,
        "",
    ]
    return "\n".join(lines)


def _parse_yaml_list(value):
    v = (value or "").strip()
    if v.startswith("["):
        try:
            data = json.loads(v)
            if isinstance(data, list):
                return [str(x) for x in data]
        except Exception:
            pass
        v = v.strip("[]")
    return [x.strip().strip("'\"") for x in v.split(",") if x.strip()]


def parse_note_file(path):
    path = Path(path)
    text = path.read_text(encoding="utf-8", errors="replace")
    meta = {"path": path, "date": "", "source": "", "type": "", "tags": [],
            "keywords": [], "job_id": "", "body": text}
    if text.startswith("---"):
        parts = text.split("---", 2)
        if len(parts) >= 3:
            fm = parts[1]
            meta["body"] = parts[2].strip("\n")
            for line in fm.splitlines():
                if ":" not in line:
                    continue
                key, val = line.split(":", 1)
                key = key.strip().lower()
                val = val.strip()
                if key in ("tags", "keywords"):
                    meta[key] = _parse_yaml_list(val)
                elif key == "job_id":
                    meta[key] = val.strip("'\"")
                elif key in ("date", "source", "type"):
                    meta[key] = val.strip("'\"")
    return meta


def _note_title(meta):
    for line in (meta.get("body") or "").splitlines():
        s = line.strip()
        if s.startswith("# "):
            return s[2:].strip()
    for line in (meta.get("body") or "").splitlines():
        if line.strip():
            return line.strip()[:80]
    return meta["path"].stem


# ---------------------------------------------------------------- index

def render_index(title, rows):
    out = [
        f"# {title}",
        "",
        "Newest first. One row per note: date | source | type | keywords | link",
        "",
        "| date | source | type | keywords | link |",
        "|---|---|---|---|---|",
    ]
    for r in rows:
        link = redact_secrets(str(r["link"]))[0]
        file_name = redact_secrets(str(r.get("file") or Path(r["link"]).name))[0]
        date = redact_secrets(str(r.get("date", "")))[0]
        source = redact_secrets(str(r.get("source", "")))[0]
        typ = redact_secrets(str(r.get("type", "")))[0]
        kws = redact_secrets(str(r.get("keywords", "")))[0]
        cell = f"[{file_name}]({link})"
        out.append(f"| {date} | {source} | {typ} | {kws} | {cell} |")
    return "\n".join(out) + "\n"


def parse_index_rows(path):
    path = Path(path)
    rows = []
    if not path.exists():
        return rows
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return rows
    for line in text.splitlines():
        s = line.strip()
        if not s.startswith("|"):
            continue
        cells = [c.strip() for c in s.strip("|").split("|")]
        if len(cells) < 5:
            continue
        if cells[0].lower() == "date" or set(cells[0]) <= set("-: "):
            continue
        date, source, typ, kws, link_cell = cells[:5]
        m = re.search(r"\]\(([^)]+)\)", link_cell)
        link = m.group(1).strip() if m else link_cell
        rows.append({
            "date": date, "source": source, "type": typ, "keywords": kws,
            "link": link.replace("\\", "/"), "file": Path(link.replace("\\", "/")).name,
        })
    return rows


def _row_sort_key(row):
    parsed = parse_datetime(row.get("date", ""))
    return (parsed.timestamp() if parsed else 0.0, row.get("link", ""))


def _index_title():
    return "Hermes vault notes index"


def _apply_index_update(paths, new_row, index_cap):
    """Read-merge-write the index + archives. Caller must hold the index lock."""
    if RETARD_BRAIN_SUBDIR.lower() in [pp.lower() for pp in Path(paths["index"]).parts]:
        raise ValueError("refusing to write the Retard-Brain master index (read-only file list)")
    hermes = paths["hermes"]
    archived = 0
    rows = parse_index_rows(paths["index"])
    rows = [r for r in rows if r.get("link") != new_row["link"]]
    rows.append(new_row)
    rows.sort(key=_row_sort_key, reverse=True)
    overflow = []
    if len(rows) > index_cap:
        overflow = rows[index_cap:]
        rows = rows[:index_cap]
    groups = {}
    for r in overflow:
        ym = re.sub(r"[^0-9]", "", (r.get("date") or "")[:7])[:6] or time.strftime("%Y%m")
        groups.setdefault(ym, []).append(r)
    for ym, extra_rows in groups.items():
        arch_path = hermes / f"00-INDEX-archive-{ym}.md"
        arch_rows = parse_index_rows(arch_path)
        seen = {r["link"] for r in extra_rows}
        arch_rows = [r for r in arch_rows if r.get("link") not in seen]
        arch_rows.extend(extra_rows)
        arch_rows.sort(key=_row_sort_key, reverse=True)
        atomic_write(arch_path, render_index(
            f"Hermes vault notes index archive {ym}", arch_rows))
        archived += len(extra_rows)
    atomic_write(paths["index"], render_index(_index_title(), rows))
    return {"rows": len(rows), "archived": archived}


# ---------------------------------------------------------------- dedupe

def _norm_text(text):
    return re.sub(r"\s+", " ", (text or "").lower()).strip()


def note_similarity(keywords_a, body_a, keywords_b, body_b):
    ka = {str(k).lower() for k in keywords_a}
    kb = {str(k).lower() for k in keywords_b}
    kw_sim = len(ka & kb) / len(ka | kb) if (ka | kb) else 0.0
    body_sim = difflib.SequenceMatcher(None, _norm_text(body_a), _norm_text(body_b)).ratio()
    return round(0.4 * kw_sim + 0.6 * body_sim, 3)


def find_duplicate(vault_root, source, typ, keywords, body, ref_dt):
    notes_dir = vault_paths(vault_root)["notes"]
    if not notes_dir.exists():
        return None
    best = None
    window = DEDUPE_DAYS * 86400.0
    for path in sorted(notes_dir.glob("*.md")):
        meta = parse_note_file(path)
        if meta.get("source") != source or meta.get("type") != typ:
            continue
        note_dt = parse_datetime(meta.get("date", ""))
        if note_dt is None:
            continue
        if abs((ref_dt - note_dt).total_seconds()) > window:
            continue
        sim = note_similarity(keywords, body, meta.get("keywords", []), meta.get("body", ""))
        if sim >= DEDUPE_THRESHOLD and (best is None or sim > best["similarity"]):
            best = {"path": path, "meta": meta, "similarity": sim}
    return best


# ---------------------------------------------------------------- write

def write_note(*, source, type, title="", body="", keywords=None, tags=None,
               job_id="", date=None, vault_root=None, update=False,
               index_cap=DEFAULT_INDEX_CAP, lock_timeout=LOCK_TIMEOUT):
    """Write one keyword-tagged note and update the index. Returns a result dict."""
    vault_root = Path(vault_root) if vault_root else DEFAULT_VAULT
    source = (source or "").strip().lower()
    if source not in SOURCES:
        raise ValueError(f"source must be one of {', '.join(SOURCES)} (got {source!r})")
    typ = (type or "").strip().lower()
    if typ not in TYPES:
        raise ValueError(f"type must be one of {', '.join(TYPES)} (got {typ!r})")
    try:
        index_cap = int(index_cap)
    except (TypeError, ValueError):
        raise ValueError("index_cap must be a positive integer")
    if index_cap < 1:
        raise ValueError("index_cap must be >= 1")

    redacted = 0
    title_c, n = redact_secrets(title or "")
    redacted += n
    body_c, n = redact_secrets(body or "")
    redacted += n
    job_c, n = redact_secrets(str(job_id or ""))
    redacted += n
    job_c = re.sub(r"[^A-Za-z0-9._-]", "", job_c)[:100]

    kws = []
    for k in split_list(keywords):
        kc, n = redact_secrets(str(k))
        redacted += n
        ck = clean_keyword(kc)
        if ck and ck not in kws:
            kws.append(ck)
    if len(kws) < MIN_KEYWORDS:
        raise ValueError(
            f"need {MIN_KEYWORDS}-{MAX_KEYWORDS} keywords, got {len(kws)}: {kws}")
    kw_truncated = False
    if len(kws) > MAX_KEYWORDS:
        kws = kws[:MAX_KEYWORDS]
        kw_truncated = True

    tag_list = []
    for t in split_list(tags) if tags else [typ]:
        tc, n = redact_secrets(str(t))
        redacted += n
        ct = clean_tag(tc)
        if ct and ct not in tag_list:
            tag_list.append(ct)
    if not tag_list:
        tag_list = [typ]

    title_c = re.sub(r"\s+", " ", title_c).strip()
    body_c = body_c.replace("\r\n", "\n").strip()
    if not body_c and not title_c:
        raise ValueError("body or title is required")
    if title_c and not body_c.startswith("# "):
        body_c = (f"# {title_c}\n\n{body_c}").strip() if body_c else f"# {title_c}"
    body_truncated = False
    if len(body_c) > MAX_BODY:
        body_c = body_c[:MAX_BODY - 3].rstrip() + "..."
        body_truncated = True

    date_iso = normalize_date(date)
    ref_dt = parse_datetime(date_iso)

    paths = vault_paths(vault_root)
    notes_dir = paths["notes"]
    paths["hermes"].mkdir(parents=True, exist_ok=True)
    notes_dir.mkdir(parents=True, exist_ok=True)

    with FileLock(paths["lock"], timeout=lock_timeout):
        dup = find_duplicate(vault_root, source, typ, kws, body_c, ref_dt)
        if dup is not None:
            existing = dup["path"]
            sim = dup["similarity"]
            if update:
                meta = dup["meta"]
                new_meta = {
                    "date": meta.get("date") or date_iso,
                    "source": source,
                    "type": typ,
                    "tags": tag_list,
                    "keywords": kws,
                    "job_id": job_c or meta.get("job_id", ""),
                }
                atomic_write(existing, render_note(new_meta, body_c))
                row = {
                    "date": new_meta["date"], "source": source, "type": typ,
                    "keywords": ", ".join(kws),
                    "link": f"notes/{existing.name}", "file": existing.name,
                }
                idx = _apply_index_update(paths, row, index_cap)
                append_log(vault_root,
                           f"INDEX rows={idx['rows']} cap={index_cap} archived={idx['archived']} added={row['link']}")
                append_log(vault_root,
                           f"DUP update source={source} type={typ} sim={sim:.2f} existing={existing.name}")
                return {
                    "action": "duplicate-updated", "path": str(existing),
                    "duplicate_of": str(existing), "similarity": sim,
                    "redacted": redacted, "body_truncated": body_truncated,
                    "keywords_truncated": kw_truncated, "keywords": kws, "index": idx,
                }
            append_log(vault_root,
                       f"DUP skip source={source} type={typ} sim={sim:.2f} existing={existing.name}")
            return {
                "action": "duplicate-skipped", "path": str(existing),
                "duplicate_of": str(existing), "similarity": sim,
                "redacted": redacted, "body_truncated": body_truncated,
                "keywords_truncated": kw_truncated, "keywords": kws,
            }

        slug_src = title_c or body_c.splitlines()[0]
        slug = slugify(slug_src)
        stamp = ref_dt.strftime("%Y%m%d-%H%M")
        base = f"{stamp}-{source}-{typ}-{slug}"
        path = notes_dir / f"{base}.md"
        suffix = 2
        while path.exists():
            path = notes_dir / f"{base}-{suffix}.md"
            suffix += 1

        meta = {
            "date": date_iso, "source": source, "type": typ,
            "tags": tag_list, "keywords": kws, "job_id": job_c,
        }
        atomic_write(path, render_note(meta, body_c))
        row = {
            "date": date_iso, "source": source, "type": typ,
            "keywords": ", ".join(kws), "link": f"notes/{path.name}", "file": path.name,
        }
        try:
            idx = _apply_index_update(paths, row, index_cap)
        except Exception:
            # never leave an orphan note that is missing from the index
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        append_log(vault_root,
                   f"INDEX rows={idx['rows']} cap={index_cap} archived={idx['archived']} added={row['link']}")
        append_log(vault_root,
                   f"WRITE {path.name} source={source} type={typ} redacted={redacted} "
                   f"body_truncated={body_truncated} kw_truncated={kw_truncated}")
        return {
            "action": "written", "path": str(path), "date": date_iso, "keywords": kws,
            "redacted": redacted, "body_truncated": body_truncated,
            "keywords_truncated": kw_truncated, "index": idx,
        }


# ---------------------------------------------------------------- roundup

def roundup(*, source, date=None, vault_root=None, update=False,
            index_cap=DEFAULT_INDEX_CAP, lock_timeout=LOCK_TIMEOUT):
    vault_root = Path(vault_root) if vault_root else DEFAULT_VAULT
    source = (source or "").strip().lower()
    if source not in SOURCES:
        raise ValueError(f"source must be one of {', '.join(SOURCES)} (got {source!r})")
    day = (date or dt.date.today().isoformat()).strip()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
        raise ValueError(f"bad roundup date {day!r}; use YYYY-MM-DD")
    try:
        dt.date.fromisoformat(day)
    except ValueError as exc:
        raise ValueError(f"bad roundup date {day!r}: {exc}") from exc

    notes_dir = vault_paths(vault_root)["notes"]
    day_notes = []
    if notes_dir.exists():
        for path in sorted(notes_dir.glob("*.md")):
            meta = parse_note_file(path)
            if meta.get("source") != source:
                continue
            if not (meta.get("date") or "").startswith(day):
                continue
            if "roundup" in [str(k).lower() for k in meta.get("keywords", [])]:
                continue
            day_notes.append(meta)
    day_notes.sort(key=lambda m: m.get("date", ""))
    if not day_notes:
        return {"action": "empty", "date": day, "source": source, "count": 0}

    lines = [
        f"# Daily roundup {day} ({source})",
        "",
        f"{len(day_notes)} note(s) written on {day} by {source}:",
        "",
    ]
    kw_counts = {}
    copied_redacted = 0
    for m in day_notes:
        # Older notes may still hold a raw secret: redact everything before copying/truncating.
        title, n = redact_secrets(_note_title(m))
        copied_redacted += n
        body_src, n = redact_secrets(m.get("body") or "")
        copied_redacted += n
        note_kws = []
        for k in m.get("keywords", []):
            kc, n = redact_secrets(str(k))
            copied_redacted += n
            if kc and kc not in note_kws:
                note_kws.append(kc)
        for k in note_kws:
            kl = str(k).lower()
            if kl not in ("roundup", "daily"):
                kw_counts[kl] = kw_counts.get(kl, 0) + 1
        snippet = ""
        for ln in body_src.splitlines():
            s = ln.strip()
            if s and not s.startswith("#") and not s.startswith("- "):
                snippet = s[:120]
                break
        stamp = (m.get("date") or "")[11:16]
        kws_short = ", ".join(note_kws[:5])
        entry = f"- {stamp} [{m.get('type')}] {title} (keywords: {kws_short})"
        if snippet:
            entry += f" - {snippet}"
        entry += f" -> {m['path'].name}"
        entry, n = redact_secrets(entry)
        copied_redacted += n
        lines.append(entry[:400])
    body = "\n".join(lines)
    if len(body) > MAX_BODY:
        body = body[:MAX_BODY - 3].rstrip() + "..."

    ranked = sorted(kw_counts.items(), key=lambda kv: (-kv[1], kv[0]))
    kws = []
    for k in ["roundup", "daily", day, source] + [k for k, _ in ranked if len(k) <= 40]:
        ck = clean_keyword(k)
        if ck and ck not in kws:
            kws.append(ck)
        if len(kws) >= MAX_KEYWORDS:
            break
    for filler in ("summary", "notes", "vault", "log"):
        if len(kws) >= MIN_KEYWORDS:
            break
        if filler not in kws:
            kws.append(filler)

    if day == dt.date.today().isoformat():
        note_date = now_iso()
    else:
        note_date = f"{day}T23:59:00"
    res = write_note(
        source=source, type="fact", title=f"Daily roundup {day} ({source})",
        body=body, keywords=kws, tags=["roundup", source], job_id="",
        date=note_date, vault_root=vault_root, update=update,
        index_cap=index_cap, lock_timeout=lock_timeout,
    )
    res["count"] = len(day_notes)
    res["date_summarized"] = day
    res["redacted"] = res.get("redacted", 0) + copied_redacted
    return res


# ---------------------------------------------------------------- search / recent

_WIKILINK_RE = re.compile(r"\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|([^\]]*))?\]\]")


def _resolve_wikilink(root, target):
    """Resolve an Obsidian wikilink target to a file inside the vault (best effort, read-only)."""
    root = Path(root)
    t = str(target or "").strip().replace("\\", "/").lstrip("/")
    if not t:
        return root
    rel = t if t.lower().endswith(".md") else t + ".md"
    for cand in (root / rel, root / RETARD_BRAIN_SUBDIR / rel):
        try:
            if cand.is_file():
                return cand
        except OSError:
            pass
    name = Path(rel).name
    # Obsidian shortest-path links: look for the basename near the top of the vault, then anywhere
    try:
        top = sorted([d for d in root.iterdir() if d.is_dir() and not d.name.startswith(".")],
                     key=lambda d: d.name)
    except OSError:
        top = []
    for d in top:
        for cand in (d / name, d / rel):
            try:
                if cand.is_file():
                    return cand
            except OSError:
                pass
    try:
        hits = sorted(root.rglob(name))
        if hits:
            return hits[0]
    except OSError:
        pass
    return root / rel


def parse_wikilink_index(path, vault_root=None):
    """[R1-B B5/B6] Parse the REAL Retard-Brain master index (`00-RETARD-BRAIN/00-INDEX.md`):
    a markdown table `| # | [[link]] | description |` plus bullet lines `- [[link]] - description`
    / `- [[link]]: description (tags: a, b)`. READ ONLY. Returns rows shaped like parse_index_rows
    plus `description`, `tags`, `abs_path`, `file`."""
    path = Path(path)
    rows = []
    if not path.is_file():
        return rows
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return rows
    root = Path(vault_root) if vault_root else path.parent.parent
    m = re.search(r"^updated:\s*([0-9]{4}-[0-9]{2}-[0-9]{2})", text, re.M)
    updated = m.group(1) if m else ""
    seen = set()
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "[[" not in s:
            continue
        if s.startswith("|"):
            cells = [c.strip() for c in s.strip("|").split("|")]
            if len(cells) < 2 or set(cells[0]) <= set("-: "):
                continue
            link_cell = next((c for c in cells if "[[" in c), "")
            wm = _WIKILINK_RE.search(link_cell)
            if not wm:
                continue
            target = wm.group(1).strip()
            desc = " ".join(c for c in cells
                            if c is not link_cell and "[[" not in c and not re.fullmatch(r"\d+", c))
            section = "table"
        else:
            wm = _WIKILINK_RE.search(s)
            target = wm.group(1).strip()
            desc = s[wm.end():].strip(" -\u2013\u2014:")
            section = "list"
        tkey = target.replace("\\", "/")
        if tkey in seen:
            continue
        seen.add(tkey)
        desc = redact_secrets(desc)[0]
        tags = []
        tm = re.search(r"\(tags?:\s*([^)]+)\)", desc, re.I)
        if tm:
            tags = [t.strip().lower() for t in re.split(r"[,;]", tm.group(1)) if t.strip()]
        slug = re.sub(r"[^a-z0-9]+", " ", tkey.lower()).strip()
        kws = []
        for w in tags + slug.split():
            if w and w not in kws:
                kws.append(w)
        rows.append({
            "date": updated, "source": "retard-brain", "type": "note",
            "keywords": ", ".join(kws[:12]),
            "link": tkey, "file": Path(tkey).name,
            "description": desc, "tags": tags, "section": section,
            "abs_path": str(_resolve_wikilink(root, tkey).resolve()),
        })
    return rows


def collect_index_rows(vault_root=None):
    paths = vault_paths(vault_root)
    out = []
    for rel, p in ((f"Hermes/{INDEX_NAME}", paths["index"]),
                   (f"Retard-Notes/{INDEX_NAME}", paths["retard_index"])):
        for r in parse_index_rows(p):
            r = dict(r)
            r["index"] = rel
            r["abs_path"] = str((p.parent / r["link"]).resolve())
            out.append(r)
    # [R1-B B5/B6] the real Retard-Brain master index (wikilink table + bullets), read-only
    for r in parse_wikilink_index(paths.get("retard_brain_index"), vault_root):
        r = dict(r)
        r["index"] = f"{RETARD_BRAIN_SUBDIR}/{INDEX_NAME}"
        out.append(r)
    return out


def score_row(row, query):
    q = (query or "").lower().strip()
    words = re.findall(r"[a-z0-9_+./-]+", q)
    if not words:
        return 0
    kws = [k.strip().lower() for k in row.get("keywords", "").split(",") if k.strip()]
    kwtext = " ".join(kws)
    score = 0
    all_hit = True
    for w in words:
        s = 0
        if w in kws:
            s += 8
        elif any(w in k for k in kws):
            s += 4
        elif w in kwtext:
            s += 2
        if w in (row.get("source") or "").lower() or w in (row.get("type") or "").lower():
            s += 2
        if w in (row.get("date") or "").lower():
            s += 1
        if w in (row.get("link") or "").lower():
            s += 1
        if w in (row.get("description") or "").lower():
            s += 2
        if s == 0:
            all_hit = False
        score += s
    if all_hit and words:
        score += 3
    if len(words) > 1 and q in kwtext:
        score += 5
    return score


def search_notes(query, limit=5, vault_root=None):
    rows = collect_index_rows(vault_root)
    scored = []
    for r in rows:
        s = score_row(r, query)
        if s > 0:
            scored.append((s, r))
    scored.sort(key=lambda sr: (-sr[0], -_row_sort_key(sr[1])[0], sr[1]["link"]))
    return scored[:max(1, int(limit))]


def recent_notes(limit=10, source=None, vault_root=None):
    rows = collect_index_rows(vault_root)
    if source:
        rows = [r for r in rows if r.get("source", "").lower() == source.lower()]
    rows.sort(key=_row_sort_key, reverse=True)
    return rows[:max(1, int(limit))]


# ---------------------------------------------------------------- CLI

def build_parser():
    ap = argparse.ArgumentParser(
        description="HermesVault keyword notes writer/index/search (TEST copy)")
    ap.add_argument("--vault-root", default=None,
                    help="vault root (default: %s)" % DEFAULT_VAULT)
    sub = ap.add_subparsers(dest="command", required=True)

    w = sub.add_parser("write", help="write one note")
    w.add_argument("--vault-root", default=argparse.SUPPRESS)
    w.add_argument("--source", required=True)
    w.add_argument("--type", required=True, dest="note_type")
    w.add_argument("--title", default="")
    w.add_argument("--body", default="")
    w.add_argument("--body-file", default="")
    w.add_argument("--keywords", default="")
    w.add_argument("--tags", default="")
    w.add_argument("--job-id", default="")
    w.add_argument("--date", default="")
    w.add_argument("--update", action="store_true")
    w.add_argument("--index-cap", type=int, default=DEFAULT_INDEX_CAP)
    w.add_argument("--lock-timeout", type=float, default=LOCK_TIMEOUT)

    s = sub.add_parser("search", help="search Hermes, Retard-Notes and Retard-Brain indexes")
    s.add_argument("--vault-root", default=argparse.SUPPRESS)
    s.add_argument("query")
    s.add_argument("--limit", type=int, default=5)

    r = sub.add_parser("recent", help="newest index rows")
    r.add_argument("--vault-root", default=argparse.SUPPRESS)
    r.add_argument("--limit", type=int, default=10)
    r.add_argument("--source", default="")

    ru = sub.add_parser("roundup", help="daily roundup note for one source")
    ru.add_argument("--vault-root", default=argparse.SUPPRESS)
    ru.add_argument("--source", required=True)
    ru.add_argument("--date", default="")
    ru.add_argument("--update", action="store_true")
    ru.add_argument("--index-cap", type=int, default=DEFAULT_INDEX_CAP)
    ru.add_argument("--lock-timeout", type=float, default=LOCK_TIMEOUT)
    return ap


def _report_result(prefix, res, stream=sys.stdout):
    action = res.get("action")
    path = redact_secrets(str(res.get("path", "")))[0]
    if action == "written":
        extra = []
        if res.get("redacted"):
            extra.append(f"redacted={res['redacted']}")
        if res.get("body_truncated"):
            extra.append("body_truncated")
        if res.get("keywords_truncated"):
            extra.append("keywords_truncated")
        if res.get("count") is not None:
            extra.append(f"notes={res['count']}")
        print(f"{prefix}: written {path}" + (" (" + ", ".join(extra) + ")" if extra else ""),
              file=stream)
    elif action == "duplicate-skipped":
        print(f"{prefix}: duplicate skipped (sim={res.get('similarity')}) -> {path}",
              file=stream)
    elif action == "duplicate-updated":
        print(f"{prefix}: duplicate updated (sim={res.get('similarity')}) -> {path}",
              file=stream)
    elif action == "empty":
        print(f"{prefix}: nothing to round up ({res.get('date')}, source {res.get('source')})",
              file=stream)
    else:
        print(f"{prefix}: {action} {path}", file=stream)


def main(argv=None):
    ap = build_parser()
    args = ap.parse_args(argv)
    vault_root = args.vault_root
    try:
        if args.command == "write":
            body = args.body
            if args.body_file:
                if body:
                    raise ValueError("use --body or --body-file, not both")
                body = Path(args.body_file).read_text(encoding="utf-8")
            res = write_note(
                source=args.source, type=args.note_type, title=args.title,
                body=body, keywords=args.keywords, tags=args.tags,
                job_id=args.job_id, date=args.date or None,
                vault_root=vault_root, update=args.update,
                index_cap=args.index_cap, lock_timeout=args.lock_timeout,
            )
            _report_result("vault_note", res)
            return 0
        if args.command == "search":
            hits = search_notes(args.query, limit=args.limit, vault_root=vault_root)
            if not hits:
                print(f"no matches for {args.query!r}")
                return 0
            for i, (score, r) in enumerate(hits, 1):
                line = (f"{i}. [score={score}] {r['date']} | {r['source']} | {r['type']} | "
                        f"{r['keywords']} | {r['abs_path']} ({r['index']})")
                print(redact_secrets(line)[0])
            return 0
        if args.command == "recent":
            rows = recent_notes(limit=args.limit, source=args.source or None,
                                vault_root=vault_root)
            if not rows:
                print("no notes")
                return 0
            for i, r in enumerate(rows, 1):
                line = (f"{i}. {r['date']} | {r['source']} | {r['type']} | "
                        f"{r['keywords']} | {r['abs_path']} ({r['index']})")
                print(redact_secrets(line)[0])
            return 0
        if args.command == "roundup":
            res = roundup(
                source=args.source, date=args.date or None, vault_root=vault_root,
                update=args.update, index_cap=args.index_cap,
                lock_timeout=args.lock_timeout,
            )
            _report_result("vault_note roundup", res)
            return 0
    except (ValueError, TimeoutError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    return 2


if __name__ == "__main__":
    sys.exit(main())
