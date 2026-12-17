#!/usr/bin/env python3
"""curator.py - nightly lessons-to-skills curator for the hermes-tune tuning pack.

Reads new lessons from C:\\AI\\shared\\hermes-tuning\\b\\lessons-inbox\\*.jsonl,
groups similar lessons, and turns repeats (2+) into a small rule patch on the
owning skill in skills\\tuning. Singles wait for a later repeat. Patch wording
comes from DeepSeek through the normal router (`hermes -p hermes-tune -z`);
--no-llm uses a deterministic template so tests run offline.

Self-run guards (all enforced in code, no outside reviewer):
  1. size cap      SKILL.md <= 8000 bytes and the whole pack <= max_pack_bytes
  2. backup        previous skill copied to backups/<time>/<skill>/ + sha256 manifest
  3. self-test     selftest.py scores BEFORE and AFTER (lint hard checks + cases + lesson)
  4. auto-rollback any hard failure or after < before restores the backup and proves sha256
Staging: <skills-root>/_staging/<name>/ with meta.json {source, job_id, calls,
verified, owner_skill}; invalid or test-sized (< min_calls) skills are rejected and
moved to backups (never hard-deleted), duplicates/owner_skill merges go through the
same guards, new valid skills are promoted.

Flags:
  --dry-run              plan only, writes nothing anywhere (state, backups, reports, skills)
  --skills-root DIR      default C:\\hermes\\home\\profiles\\hermes-tune\\skills\\tuning
                         (test roots: hermes-tune profile or %TEMP%; LIVE skills roots only when config.json sets live_roots_enabled=true and the root matches the narrow allowlist)
  --force-worse          test hook: apply a deliberately bad patch, prove ROLLBACK
  --no-llm               deterministic template patch text (offline)
  --since ISO            only lessons with ts > ISO (default: state last_run)
  --inbox DIR / --state FILE / --backups DIR / --reports DIR / --mirror DIR / --no-mirror
  --config FILE          default config.json next to this script
  --llm-timeout SEC      default 240

Exit 0 when the run (or a guard) finished as expected, 2 on usage/root refusal.
"""
from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOOLS = HERE.parent
for _p in (str(TOOLS), str(HERE)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import selftest  # noqa: E402
import skill_lint  # noqa: E402

DEFAULT_SKILLS_ROOT = Path(r"C:\hermes\home\profiles\hermes-tune\skills\tuning")
PROFILE_ROOT = Path(r"C:\hermes\home\profiles\hermes-tune")
# [R1-B B3/B6] Narrow explicit allowlist for the two LIVE skills roots used at merge. They stay
# REFUSED by default: config.json must set "live_roots_enabled": true at merge (the config flip).
# A configured live root is accepted only when it equals (or is inside) one of these exact paths.
LIVE_SKILL_ROOTS = (
    Path(r"C:\hermes\home\skills"),                          # default profile
    Path(r"C:\hermes\home\profiles\hermes-slave\skills"),    # hermes-slave profile
)
BASE = Path(r"C:\AI\shared\hermes-tuning\b")
DEFAULT_INBOX = BASE / "lessons-inbox"
DEFAULT_STATE = BASE / "curator" / "state.json"
DEFAULT_BACKUPS = BASE / "curator" / "backups"
DEFAULT_REPORTS = BASE / "curator" / "reports"
DEFAULT_MIRROR = Path(r"C:\AI\shared\hermes-tuning\repo-B\tune\vault-test\05-HERMES-OUTPUTS\curator")
DEFAULT_CONFIG = HERE / "config.json"
DEFAULT_CASES = HERE / "cases"

DEFAULT_CFG = {
    "max_skill_bytes": 8000,
    "max_pack_bytes": 64000,
    "keep_backups": 14,
    "min_calls": 10,
    "repeat_threshold": 2,
    "similarity": 0.30,
    "match_min": 0.50,
    "fallback_skill": "job-runbook",
    "llm_profile": "hermes-tune",
    "bullets_per_cluster": 1,
    "max_bullet_chars": 240,
    # [R1-B B3/B6] production flip: default False = test-only (hermes-tune profile + %TEMP%).
    "live_roots_enabled": False,
    "live_roots": [str(p) for p in LIVE_SKILL_ROOTS],
}
VALID_SOURCES = {"job", "review", "boss", "task"}
SKILL_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,48}$")
RUN_DIR_RE = re.compile(r"^\d{8}-\d{6}(?:-\d+)?$")
RULES_HEADING = "## Curated rules (auto)"


# ---------------------------------------------------------------- helpers
def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def file_hashes(folder: Path, skip_manifest: bool = True) -> dict[str, str]:
    out: dict[str, str] = {}
    for p in sorted(Path(folder).rglob("*")):
        if not p.is_file():
            continue
        if any(part in ("__pycache__", ".git") for part in p.parts):
            continue
        rel = p.relative_to(folder).as_posix()
        if skip_manifest and rel == "manifest.json":
            continue
        out[rel] = sha256_file(p)
    return out


def is_under(path: Path, root: Path) -> bool:
    try:
        Path(path).resolve().relative_to(Path(root).resolve())
        return True
    except ValueError:
        return False


def allowed_roots(cfg: dict | None = None) -> list[Path]:
    """Test roots (hermes-tune profile + temp) always; the two LIVE skills roots only when the
    config explicitly enables them AND the configured entry is one of the exact known paths."""
    roots = [PROFILE_ROOT]
    for cand in {tempfile.gettempdir(), os.environ.get("TMPDIR"), os.environ.get("TEMP"), os.environ.get("TMP")}:
        if cand:
            try:
                roots.append(Path(cand))
            except OSError:
                pass
    if cfg and cfg.get("live_roots_enabled") is True:
        for cand in (cfg.get("live_roots") or []):
            try:
                rp = Path(str(cand)).resolve()
            except (OSError, ValueError):
                continue
            for known in LIVE_SKILL_ROOTS:
                kr = known.resolve()
                if rp == kr or is_under(rp, kr):
                    roots.append(rp)
                    break
    return roots


def root_allowed(root: Path, cfg: dict | None = None) -> bool:
    return any(is_under(root, a) for a in allowed_roots(cfg))


def tokens(text: str) -> set[str]:
    return {t for t in re.findall(r"[a-z][a-z0-9-]{2,}", text.lower())
            if t not in selftest.STOPWORDS and len(t) >= 3}


def similarity(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / min(len(a), len(b))


def list_skills(root: Path) -> list[Path]:
    if not root.is_dir():
        return []
    return sorted(p for p in root.iterdir()
                  if p.is_dir() and not p.name.startswith("_") and (p / "SKILL.md").is_file())


def pack_bytes(root: Path) -> int:
    total = 0
    for p in root.rglob("*"):
        if not p.is_file():
            continue
        rel = p.relative_to(root).parts
        if any(part in ("_staging", "__pycache__", ".git") for part in rel):
            continue
        if p.name == ".gitkeep":
            continue
        total += p.stat().st_size
    return total


def load_config(path: Path | None) -> dict:
    cfg = dict(DEFAULT_CFG)
    if path and Path(path).is_file():
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            if isinstance(data, dict):
                cfg.update({k: v for k, v in data.items() if k in DEFAULT_CFG})
        except ValueError:
            pass
    return cfg


# ---------------------------------------------------------------- inbox
def read_inbox(inbox_dir: Path) -> tuple[list[dict], list[str]]:
    lessons: list[dict] = []
    malformed: list[str] = []
    seen: set[str] = set()
    files = sorted(Path(inbox_dir).glob("*.jsonl")) if Path(inbox_dir).is_dir() else []
    for f in files:
        for ln, line in enumerate(f.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            s = line.strip()
            if not s:
                continue
            try:
                obj = json.loads(s)
            except ValueError:
                malformed.append(f"{f.name}:{ln}: invalid JSON")
                continue
            if not isinstance(obj, dict) or not str(obj.get("lesson", "")).strip():
                malformed.append(f"{f.name}:{ln}: missing lesson")
                continue
            lesson = " ".join(str(obj.get("lesson", "")).split())
            if len(lesson) > 1000:
                malformed.append(f"{f.name}:{ln}: lesson too long ({len(lesson)} chars, max 1000)")
                continue
            lid = hashlib.sha1(
                f"{obj.get('ts', '')}|{obj.get('job_id', '')}|{lesson}".encode("utf-8")
            ).hexdigest()[:12]
            if lid in seen:
                malformed.append(f"{f.name}:{ln}: duplicate lesson ignored")
                continue
            seen.add(lid)
            lessons.append({
                "id": lid, "ts": str(obj.get("ts", "") or ""), "job_id": str(obj.get("job_id", "") or ""),
                "kind": str(obj.get("kind", "") or ""), "source": str(obj.get("source", "") or ""),
                "lesson": lesson, "skill_hint": str(obj.get("skill_hint", "") or ""), "file": f.name,
            })
    return lessons, malformed


def hint_skill(hint: str, names: list[str]) -> str | None:
    h = hint.strip().lower()
    if not h:
        return None
    hn = re.sub(r"[^a-z0-9]+", "-", h).strip("-")
    for n in names:
        if h == n or hn == n or n in h:
            return n
    return None


def cluster_lessons(lessons: list[dict], names: list[str], threshold: float) -> list[list[dict]]:
    buckets: dict[str, list[dict]] = {}
    for l in lessons:
        key = hint_skill(l["skill_hint"], names) or "_nohint"
        buckets.setdefault(key, []).append(l)
    clusters: list[list[dict]] = []
    for key in sorted(buckets):
        local: list[list[dict]] = []
        for l in buckets[key]:
            toks = tokens(l["lesson"])
            placed = False
            for c in local:
                if max(similarity(toks, tokens(m["lesson"])) for m in c) >= threshold:
                    c.append(l)
                    placed = True
                    break
            if not placed:
                local.append([l])
        clusters.extend(local)
    return clusters


def resolve_target(cluster: list[dict], skills: list[Path], cfg: dict, root: Path) -> tuple[Path, str]:
    names = [s.name for s in skills]
    by_name = {s.name: s for s in skills}
    for l in sorted(cluster, key=lambda x: x["ts"]):
        hit = hint_skill(l["skill_hint"], names)
        if hit:
            return by_name[hit], "skill_hint"
    ctoks: set[str] = set()
    for l in cluster:
        ctoks |= tokens(l["lesson"])
    best = None
    for s in skills:
        st = tokens(s.name.replace("-", " ") + " " + selftest.skill_text(s))
        score = len(ctoks & st) / max(1, len(ctoks))
        nt = tokens(s.name.replace("-", " "))
        if ctoks & nt:
            score += 0.15 * len(ctoks & nt) / max(1, len(nt))
        if best is None or score > best[0]:
            best = (score, s)
    if best and best[0] >= cfg["match_min"]:
        return best[1], f"best match {best[0]:.2f}"
    fb = by_name.get(cfg["fallback_skill"]) or skills[0]
    return fb, "new rule line (fallback)"


# ---------------------------------------------------------------- patch text
def sanitize_bullet(text: str, max_chars: int) -> str:
    s = " ".join(str(text).split())
    s = re.sub(r"^(?:[-*\u2022]+|\d+[.)])\s*", "", s)
    s = s.replace("`", "").strip()
    if len(s) > max_chars:
        s = s[: max_chars - 3].rstrip() + "..."
    return s


def bullet_hits_forbidden(text: str) -> str | None:
    for label, rx in skill_lint.FORBIDDEN:
        if rx.search(text):
            return f"forbidden term: {label}"
    for label, rx in skill_lint.SECRETS:
        if rx.search(text):
            return f"secret-looking string: {label}"
    return None


def template_bullets(cluster: list[dict], cfg: dict) -> list[str]:
    rep = sorted(cluster, key=lambda l: (-len(l["lesson"]), l["ts"]))[0]["lesson"]
    return [sanitize_bullet(rep, cfg["max_bullet_chars"])]


def find_hermes() -> str | None:
    env = os.environ.get("HERMES_CLI")
    cands: list[str] = []
    if env:
        cands.append(env)
    w = shutil.which("hermes") or shutil.which("hermes.exe")
    if w:
        cands.append(w)
    cands += [
        r"C:\Users\skyla\AppData\Local\Microsoft\WindowsApps\hermes.exe",
        r"C:\hermes\home\bin\hermes.exe",
    ]
    cands += sorted(glob.glob(
        r"C:\Program Files\WindowsApps\NousResearchInc.HermesAgent_*\app\resources\agent-payload\bin\hermes.exe"))
    for c in cands:
        if c and Path(c).is_file():
            return str(c)
    return None


LLM_NOISE_RE = re.compile(
    r"^(OpenKodo|OpenCode|GOAT|Week|Month|Context|Usage|Session|Model|Tokens|Cost|In|Out|Today|Time|"
    r"Session cost|install out of sync|\u26a0|warning)\b", re.I)


def _llm_noise(s: str) -> bool:
    return bool(LLM_NOISE_RE.match(s) or " of $" in s or "\u00b7" in s or "$" in s
                or "install out of sync" in s.lower())


def parse_llm_bullet(stdout: str, cfg: dict) -> str | None:
    """hermes -z prints a cost/usage footer BEFORE the answer; take the answer bullet."""
    explicit: list[str] = []
    other: list[str] = []
    for raw in stdout.splitlines():
        s = raw.strip()
        if not s or s.startswith("```") or s.startswith("#") or _llm_noise(s):
            continue
        if s.startswith(("- ", "* ", "\u2022 ")):
            b = sanitize_bullet(s, cfg["max_bullet_chars"])
            if len(b) >= 15:
                explicit.append(b)
        else:
            b = sanitize_bullet(s, cfg["max_bullet_chars"])
            if len(b) >= 15 and not b.lower().startswith(("here is", "here's", "sure", "this rule", "rule line")):
                other.append(b)
    if explicit:
        return explicit[-1]
    return other[-1] if other else None


def llm_bullets(cluster: list[dict], target: Path, case: dict, cfg: dict, timeout: int) -> tuple[list[str] | None, str | None]:
    exe = find_hermes()
    if not exe:
        return None, "hermes cli not found"
    lesson = sorted(cluster, key=lambda l: (-len(l["lesson"]), l["ts"]))[0]["lesson"]
    terms = selftest.key_terms(lesson)
    old = (target / "SKILL.md").read_text(encoding="utf-8", errors="replace")
    prompt = (
        "You update one Hermes skill file. Write ONE new rule bullet that makes this repeated "
        "lesson impossible to miss again.\n"
        f"Skill: {target.name}\n"
        f"Repeated lesson ({len(cluster)} times): {lesson}\n"
        f"The bullet MUST contain these exact words: {', '.join(terms)}.\n"
        f"Start with \"- \", max {cfg['max_bullet_chars']} characters, one line, plain text, no markdown "
        "headings, no code fences, no backticks, no secrets. Do not repeat rules already in the skill. "
        "Output only the bullet line.\n"
        f"Current SKILL.md (for context, do not copy it back):\n{old[:3500]}\n"
    )
    try:
        r = subprocess.run([exe, "-p", str(cfg.get("llm_profile", "hermes-tune")), "-z", prompt],
                           capture_output=True, text=True, timeout=timeout,
                           encoding="utf-8", errors="replace")
    except subprocess.TimeoutExpired:
        return None, f"hermes -z timed out after {timeout}s"
    except OSError as e:
        return None, f"hermes launch failed: {e}"
    bullet = parse_llm_bullet(r.stdout or "", cfg)
    if not bullet:
        return None, f"unparseable hermes output (rc={r.returncode})"
    have = [t for t in terms if t in bullet.lower()]
    if len(have) < min(2, len(terms)):
        return None, f"llm bullet missing key terms {terms} (got {bullet[:80]!r})"
    return [bullet], None


def render_patch(old_text: str, bullets: list[str]) -> str:
    lines = old_text.splitlines()
    head_idx = None
    for i, ln in enumerate(lines):
        if ln.strip().lower() == RULES_HEADING.lower():
            head_idx = i
            break
    new_lines = [f"- {b}" for b in bullets]
    if head_idx is None:
        body = old_text.rstrip("\n")
        return body + "\n\n" + RULES_HEADING + "\n\n" + "\n".join(new_lines) + "\n"
    end = len(lines)
    for j in range(head_idx + 1, len(lines)):
        if lines[j].startswith("## "):
            end = j
            break
    # insert before the next section (or EOF), keeping a blank line before it
    insert_at = end
    while insert_at > head_idx + 1 and not lines[insert_at - 1].strip():
        insert_at -= 1
    out = lines[:insert_at] + new_lines + [""]
    if end < len(lines):
        out += lines[end:]
    return "\n".join(out).rstrip("\n") + "\n"


def already_covered_text(skill_dir: Path, cluster: list[dict]) -> bool:
    """Covered when the skill already has a line about this lesson (not just shared words)."""
    text = selftest.skill_text(skill_dir)
    for l in cluster:
        if len(l["lesson"]) >= 40 and l["lesson"][:60].lower() in text:
            return True
        lt = tokens(l["lesson"])
        for line in text.splitlines():
            ln = line.strip()
            if len(ln) < 20 or not lt:
                continue
            if len(lt & tokens(ln)) / len(lt) >= 0.6:
                return True
    return False


# ---------------------------------------------------------------- backups
def make_run_dir(backups_dir: Path) -> Path:
    base = time.strftime("%Y%m%d-%H%M%S")
    d = backups_dir / base
    n = 2
    while d.exists():
        d = backups_dir / f"{base}-{n}"
        n += 1
    d.mkdir(parents=True, exist_ok=False)
    return d


def backup_skill(skill_dir: Path, run_dir: Path) -> Path:
    """Copy the pre-run version of a skill once per run (wins: earliest = clean rollback target)."""
    dst = run_dir / skill_dir.name
    if dst.exists():
        return dst
    shutil.copytree(skill_dir, dst, ignore=shutil.ignore_patterns("__pycache__", ".git"))
    manifest = {"skill": skill_dir.name, "created": now_iso(),
                "files": file_hashes(dst, skip_manifest=True)}
    (dst / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8", newline="\n")
    return dst


def restore_skill(skill_dir: Path, backup_dir: Path) -> tuple[bool, list[str]]:
    manifest = json.loads((backup_dir / "manifest.json").read_text(encoding="utf-8"))
    expected = manifest["files"]
    if skill_dir.exists():
        shutil.rmtree(skill_dir)
    shutil.copytree(backup_dir, skill_dir, ignore=shutil.ignore_patterns("manifest.json", "__pycache__", ".git"))
    actual = file_hashes(skill_dir, skip_manifest=True)
    ok = actual == expected
    diffs = sorted(set(actual) ^ set(expected)) + sorted(k for k in actual if k in expected and actual[k] != expected[k])
    return ok, diffs


def prune_backups(backups_dir: Path, keep: int) -> list[str]:
    if not backups_dir.is_dir():
        return []
    runs = sorted(d for d in backups_dir.iterdir() if d.is_dir() and RUN_DIR_RE.match(d.name))
    removed = []
    while len(runs) > keep:
        old = runs.pop(0)
        shutil.rmtree(old, ignore_errors=True)
        removed.append(old.name)
    return removed


def move_to_backup(src: Path, run_dir: Path, bucket: str) -> Path:
    dst = run_dir / bucket / src.name
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        shutil.rmtree(dst)
    shutil.move(str(src), str(dst))
    return dst


# ---------------------------------------------------------------- staging
def validate_meta(meta, names: list[str], cfg: dict) -> list[str]:
    errs: list[str] = []
    if not isinstance(meta, dict):
        return ["meta.json is not a JSON object"]
    for k in ("source", "job_id", "calls", "verified", "owner_skill"):
        if k not in meta:
            errs.append(f"meta missing key: {k}")
    if errs:
        return errs
    if meta["source"] not in VALID_SOURCES:
        errs.append(f"source {meta['source']!r} not in {sorted(VALID_SOURCES)}")
    if not isinstance(meta["job_id"], str) or not meta["job_id"].strip():
        errs.append("job_id empty")
    calls = meta["calls"]
    if isinstance(calls, bool) or not isinstance(calls, int):
        errs.append("calls is not an integer")
    elif calls < int(cfg["min_calls"]):
        errs.append(f"calls {calls} < {cfg['min_calls']}: tests, guard tests and short runs may not save skills")
    if meta["verified"] is not True:
        errs.append("verified is not true")
    if not isinstance(meta["owner_skill"], str):
        errs.append("owner_skill is not a string")
    elif meta["owner_skill"].strip() and meta["owner_skill"].strip() not in names:
        errs.append(f"owner_skill {meta['owner_skill']!r} does not exist in this pack")
    return errs


def staging_bullets(staged: Path, owner_text: str) -> list[str]:
    raw = (staged / "SKILL.md").read_text(encoding="utf-8", errors="replace")
    body = raw
    if raw.startswith("---"):
        parts = raw.split("---", 2)
        if len(parts) == 3:
            body = parts[2]
    owner_low = owner_text.lower()
    out: list[str] = []
    for ln in body.splitlines():
        s = ln.strip()
        if s.startswith(("- ", "* ")):
            b = sanitize_bullet(s, 240)
            if b and b.lower() not in owner_low:
                out.append(b)
    if not out:
        for ln in body.splitlines():
            s = " ".join(ln.strip().split())
            if s and not s.startswith("#") and len(s) > 15:
                b = sanitize_bullet(s, 240)
                if b.lower() not in owner_low:
                    out.append(b)
            if len(out) >= 3:
                break
    return out[:3]


# ---------------------------------------------------------------- core run
def apply_patch(skill_dir: Path, bullets: list[str], root: Path, cfg: dict,
                run_dir: Path | None, lesson_texts: list[str], cases_dir: Path,
                dry_run: bool, report: dict, reason: str) -> dict:
    """Guard-enforced patch of one skill. Returns an action dict."""
    name = skill_dir.name
    case = selftest.load_case(cases_dir, name)
    before = selftest.score_skill(skill_dir, case, lesson_texts)
    res = {"skill": name, "reason": reason, "bullets": bullets,
           "before": before["score"], "after": None, "status": "planned",
           "backup": None, "sha_ok": None, "detail": ""}
    sm = skill_dir / "SKILL.md"
    old_text = sm.read_text(encoding="utf-8")
    for b in bullets:
        bad = bullet_hits_forbidden(b)
        if bad:
            res.update(status="REJECTED", detail=f"patch text rejected ({bad})")
            return res
    new_text = render_patch(old_text, bullets)
    new_bytes = len(new_text.encode("utf-8"))
    if new_bytes > int(cfg["max_skill_bytes"]):
        res.update(status="REJECTED_CAP", detail=f"SKILL.md would be {new_bytes} bytes > {cfg['max_skill_bytes']} cap")
        return res
    delta = new_bytes - len(old_text.encode("utf-8"))
    if pack_bytes(root) + delta > int(cfg["max_pack_bytes"]):
        res.update(status="REJECTED_CAP",
                   detail=f"pack would be {pack_bytes(root) + delta} bytes > {cfg['max_pack_bytes']} pack cap")
        return res
    if dry_run:
        after = selftest.score_skill(skill_dir, case, lesson_texts, text_override=new_text)
        res.update(status="DRY_RUN", after=after["score"],
                   detail=f"would patch {name} ({len(bullets)} bullet(s), +{delta} bytes, score {before['score']} -> {after['score']})")
        res["projected_bytes"] = new_bytes
        return res
    assert run_dir is not None
    bdir = backup_skill(skill_dir, run_dir)
    res["backup"] = str(bdir)
    sm.write_text(new_text, encoding="utf-8", newline="\n")
    after = selftest.score_skill(skill_dir, case, lesson_texts)
    res["after"] = after["score"]
    if (not after["hard_ok"]) or after["score"] < before["score"]:
        why = ("hard check failed: " + "; ".join(after["problems"][:3])) if not after["hard_ok"] \
            else f"after score {after['score']} < before {before['score']}"
        ok, diffs = restore_skill(skill_dir, bdir)
        res.update(status="ROLLBACK", sha_ok=ok,
                   detail=f"{why}; restored from backup, sha256 {'match manifest' if ok else 'MISMATCH ' + str(diffs)}")
        report["rollbacks"].append({"skill": name, "why": why, "sha_ok": ok, "backup": str(bdir)})
        return res
    res.update(status="APPLIED", detail=f"{before['score']} -> {after['score']}, backup {bdir}")
    return res


def run(args) -> int:
    root = Path(args.skills_root).expanduser()
    if not root.is_dir():
        print(f"curator: skills root not found: {root}")
        return 2
    root = root.resolve()
    cfg = load_config(Path(args.config) if args.config else DEFAULT_CONFIG)
    if not root_allowed(root, cfg):
        print("curator: REFUSED skills root (allowed: hermes-tune profile, %TEMP%, or an "
              "allowlisted live skills root with live_roots_enabled=true): " + str(root))
        return 2
    inbox_dir = Path(args.inbox or DEFAULT_INBOX)
    state_path = Path(args.state or DEFAULT_STATE)
    backups_dir = Path(args.backups or DEFAULT_BACKUPS)
    reports_dir = Path(args.reports or DEFAULT_REPORTS)
    cases_dir = Path(args.cases or DEFAULT_CASES)
    is_default_root = root == DEFAULT_SKILLS_ROOT.resolve()
    mirror_dir = None if args.no_mirror else Path(args.mirror or DEFAULT_MIRROR)

    state = {}
    if state_path.is_file():
        try:
            state = json.loads(state_path.read_text(encoding="utf-8"))
        except ValueError:
            state = {}
    processed = list(state.get("processed", []))
    processed_set = set(processed)
    cutoff = args.since or state.get("last_run") or ""

    all_lessons, malformed = read_inbox(inbox_dir)
    new_lessons = []
    for l in all_lessons:
        if l["id"] in processed_set:
            continue
        if cutoff and l["ts"] and l["ts"] <= cutoff:
            continue
        new_lessons.append(l)
    new_lessons.sort(key=lambda l: (l["ts"], l["id"]))

    skills = list_skills(root)
    names = [s.name for s in skills]
    run_ts = time.strftime("%Y%m%d-%H%M%S")
    date_str = time.strftime("%Y-%m-%d")

    report: dict = {
        "schema": "hermes-curator-report/1", "generated": now_iso(), "date": date_str, "run": run_ts,
        "mode": {"dry_run": bool(args.dry_run), "llm": not args.no_llm, "force_worse": bool(args.force_worse),
                 "skills_root": str(root), "since": args.since},
        "config": cfg, "inbox": {"dir": str(inbox_dir), "files": len(sorted(inbox_dir.glob("*.jsonl")))
                                 if inbox_dir.is_dir() else 0, "lines": len(all_lessons),
                                 "malformed": malformed, "new": len(new_lessons), "pending_singles": []},
        "pack_before_bytes": pack_bytes(root),
        "clusters": [], "staging": [], "actions": [], "rollbacks": [],
        "run_dir": None, "status": "NO_CHANGES",
    }
    print(f"curator: root={root} skills={len(skills)} inbox_lines={len(all_lessons)} new={len(new_lessons)} "
          f"mode={'dry-run' if args.dry_run else ('force-worse' if args.force_worse else 'apply')}/{'no-llm' if args.no_llm else 'llm'}")

    run_dir: Path | None = None

    # ---------------- force-worse test hook
    if args.force_worse:
        target = None
        phrase = None
        bad_text = None
        for s in skills:
            case = selftest.load_case(cases_dir, s.name)
            old = (s / "SKILL.md").read_text(encoding="utf-8")
            base = selftest.score_skill(s, case, [])
            for ph in case.get("required", []):
                cand = re.sub(re.escape(ph), "", old, flags=re.I)
                if cand != old and selftest.score_skill(s, case, [], text_override=cand)["score"] < base["score"]:
                    target, phrase, bad_text = s, ph, cand
                    break
            if target is None:
                cand = old.rstrip("\n") + "\n\n- FIXME placeholder dropped by a bad patch\n"
                if selftest.score_skill(s, case, [], text_override=cand)["score"] < base["score"]:
                    target, phrase, bad_text = s, "FIXME forbidden marker", cand
            if target:
                break
        if target is None:
            print("force-worse: no skill where a bad patch lowers the score")
            report["status"] = "NO_CHANGES"
        else:
            old = (target / "SKILL.md").read_text(encoding="utf-8")
            case = selftest.load_case(cases_dir, target.name)
            before = selftest.score_skill(target, case, [])
            res = {"skill": target.name, "reason": f"FORCE-WORSE: deleting required phrase {phrase!r}",
                   "bullets": [f"(force-worse) removed required fact {phrase!r}"],
                   "before": before["score"], "after": None, "status": "planned", "backup": None,
                   "sha_ok": None, "detail": ""}
            if args.dry_run:
                res.update(status="DRY_RUN", detail=f"would delete {phrase!r} from {target.name} and expect ROLLBACK")
            else:
                backups_dir.mkdir(parents=True, exist_ok=True)
                run_dir = make_run_dir(backups_dir)
                report["run_dir"] = str(run_dir)
                bdir = backup_skill(target, run_dir)
                pre_hashes = file_hashes(target)
                (target / "SKILL.md").write_text(bad_text, encoding="utf-8", newline="\n")
                after = selftest.score_skill(target, case, [])
                res["after"] = after["score"]
                if (not after["hard_ok"]) or after["score"] < before["score"]:
                    ok, diffs = restore_skill(target, bdir)
                    res.update(status="ROLLBACK", backup=str(bdir), sha_ok=ok,
                               detail=f"after {after['score']} < before {before['score']}; restored, sha256 "
                                      f"{'match manifest and pre-run hashes' if ok and file_hashes(target) == pre_hashes else 'MISMATCH ' + str(diffs)}")
                    ok = ok and file_hashes(target) == pre_hashes
                    res["sha_ok"] = ok
                    report["rollbacks"].append({"skill": target.name, "why": "force-worse", "sha_ok": ok,
                                                "backup": str(bdir)})
                else:
                    res.update(status="NOT_ROLLED_BACK", backup=str(bdir),
                               detail=f"after {after['score']} >= before {before['score']} - guard did not trigger")
                prune_backups(backups_dir, int(cfg["keep_backups"]))
            report["clusters"].append({"id": "force-worse", "size": 0, "target": target.name,
                                       "target_reason": "force-worse hook", "status": res["status"],
                                       "lessons": [], "lesson": res["reason"]})
            report["actions"].append(res)
            report["status"] = res["status"]
            print(f"[{res['status']}] {target.name}: {res['detail']}")
            report["pack_after_bytes"] = pack_bytes(root)
            write_reports(report, reports_dir, root, False, mirror_dir, date_str,
                          dry_run=bool(args.dry_run), base_override=f"{date_str}-force-worse")
            return 0 if res["status"] in ("ROLLBACK", "DRY_RUN") else 1

    # ---------------- normal run: clusters
    clusters = cluster_lessons(new_lessons, names, float(cfg["similarity"])) if new_lessons else []
    consumed: list[str] = []
    pending: list[str] = []
    for cl in clusters:
        rep = sorted(cl, key=lambda l: (-len(l["lesson"]), l["ts"]))[0]
        ids = [l["id"] for l in cl]
        entry = {"id": rep["id"], "size": len(cl), "lesson": rep["lesson"], "lessons": ids,
                 "target": None, "target_reason": None, "status": "waiting", "before": None, "after": None,
                 "bullets": []}
        if len(cl) < int(cfg["repeat_threshold"]):
            pending.extend(ids)
            report["clusters"].append(entry)
            print(f"[WAIT] single lesson {rep['id']} ({rep['skill_hint'] or 'no hint'}): {rep['lesson'][:70]}")
            continue
        target, why = resolve_target(cl, skills, cfg, root)
        entry["target"], entry["target_reason"] = target.name, why
        lesson_texts = [rep["lesson"]]
        consumed.extend(ids)
        if already_covered_text(target, cl):
            entry["status"] = "ALREADY_COVERED"
            report["clusters"].append(entry)
            print(f"[COVERED] {target.name}: repeat x{len(cl)} already covered ({rep['lesson'][:60]})")
            continue
        bullets = None
        src = "template"
        if args.no_llm:
            bullets = template_bullets(cl, cfg)
        else:
            bullets, err = llm_bullets(cl, target, selftest.load_case(cases_dir, target.name), cfg, args.llm_timeout)
            if bullets:
                src = "llm"
            else:
                entry["llm_error"] = err
                bullets = template_bullets(cl, cfg)
                src = "template (llm fallback)"
        entry["patch_source"] = src
        entry["bullets"] = bullets
        if run_dir is None and not args.dry_run:
            backups_dir.mkdir(parents=True, exist_ok=True)
            run_dir = make_run_dir(backups_dir)
            report["run_dir"] = str(run_dir)
        res = apply_patch(target, bullets, root, cfg, run_dir, lesson_texts, cases_dir,
                          bool(args.dry_run), report, f"repeat x{len(cl)} via {src}")
        entry.update(status=res["status"], before=res["before"], after=res["after"], detail=res["detail"])
        report["actions"].append(res)
        report["clusters"].append(entry)
        print(f"[{res['status']}] {target.name} x{len(cl)} via {src}: {res['detail']}")

    # ---------------- staging
    staged_paths: list[Path] = []
    for staging_root in (root / "_staging", root.parent / "_staging"):
        if staging_root.is_dir():
            staged_paths.extend(sorted(p for p in staging_root.iterdir() if p.is_dir()))
    if staged_paths:
        for staged in staged_paths:
            sres = {"name": staged.name, "status": "planned", "detail": ""}
            meta_p = staged / "meta.json"
            meta = None
            if not meta_p.is_file():
                errs = ["meta.json missing"]
            else:
                try:
                    meta = json.loads(meta_p.read_text(encoding="utf-8"))
                    errs = validate_meta(meta, names, cfg)
                except ValueError as e:
                    errs = [f"meta.json invalid JSON: {e}"]
            if not (staged / "SKILL.md").is_file():
                errs.append("SKILL.md missing")
            if errs:
                sres.update(status="STAGING_REJECTED", detail="; ".join(errs))
                if not args.dry_run:
                    if run_dir is None:
                        backups_dir.mkdir(parents=True, exist_ok=True)
                        run_dir = make_run_dir(backups_dir)
                        report["run_dir"] = str(run_dir)
                    moved = move_to_backup(staged, run_dir, "_staging_rejected")
                    sres["moved_to"] = str(moved)
                report["staging"].append(sres)
                print(f"[STAGING_REJECTED] {staged.name}: {sres['detail']}")
                continue
            owner = (meta.get("owner_skill") or "").strip()
            if staged.name in names:
                owner = owner or staged.name
            if owner:
                # merge into owning skill through the same guards
                target = root / owner
                bullets = staging_bullets(staged, (target / "SKILL.md").read_text(encoding="utf-8"))
                if not bullets:
                    sres.update(status="STAGING_REJECTED", detail=f"nothing new to merge into {owner}")
                    if not args.dry_run:
                        if run_dir is None:
                            backups_dir.mkdir(parents=True, exist_ok=True)
                            run_dir = make_run_dir(backups_dir)
                            report["run_dir"] = str(run_dir)
                        sres["moved_to"] = str(move_to_backup(staged, run_dir, "_staging_rejected"))
                else:
                    sres["merged_into"] = owner
                    if run_dir is None and not args.dry_run:
                        backups_dir.mkdir(parents=True, exist_ok=True)
                        run_dir = make_run_dir(backups_dir)
                        report["run_dir"] = str(run_dir)
                    res = apply_patch(target, bullets, root, cfg, run_dir, [b for b in bullets], cases_dir,
                                      bool(args.dry_run), report, f"staging merge from _staging/{staged.name}")
                    report["actions"].append(res)
                    sres.update(status=("STAGING_MERGED" if res["status"] == "APPLIED" else
                                        "STAGING_MERGE_" + res["status"]),
                                detail=f"merged into {owner}: {res['detail']}",
                                before=res["before"], after=res["after"], bullets=bullets)
                    if not args.dry_run and run_dir is not None:
                        bucket = "_staging_merged" if res["status"] in ("APPLIED", "ROLLBACK") else "_staging_rejected"
                        sres["moved_to"] = str(move_to_backup(staged, run_dir, bucket))
                report["staging"].append(sres)
                print(f"[{sres['status']}] {staged.name}: {sres['detail']}")
                continue
            # promote a new skill
            if not SKILL_NAME_RE.match(staged.name):
                sres.update(status="STAGING_REJECTED", detail=f"bad skill folder name {staged.name!r}")
            else:
                case = selftest.load_case(cases_dir, staged.name)
                sc = selftest.score_skill(staged, case, [])
                sm_bytes = (staged / "SKILL.md").stat().st_size
                add_bytes = sum(p.stat().st_size for p in staged.rglob("*") if p.is_file())
                errs = []
                if not sc["hard_ok"]:
                    errs.append("lint: " + "; ".join(sc["problems"][:3]))
                if sm_bytes > int(cfg["max_skill_bytes"]):
                    errs.append(f"SKILL.md {sm_bytes} > {cfg['max_skill_bytes']}")
                if pack_bytes(root) + add_bytes > int(cfg["max_pack_bytes"]):
                    errs.append(f"pack would be {pack_bytes(root) + add_bytes} > {cfg['max_pack_bytes']}")
                if sc["score"] < 70:
                    errs.append(f"selftest {sc['score']} < 70")
                if errs:
                    sres.update(status="STAGING_REJECTED", detail="; ".join(errs))
                    if not args.dry_run:
                        if run_dir is None:
                            backups_dir.mkdir(parents=True, exist_ok=True)
                            run_dir = make_run_dir(backups_dir)
                            report["run_dir"] = str(run_dir)
                        sres["moved_to"] = str(move_to_backup(staged, run_dir, "_staging_rejected"))
                elif args.dry_run:
                    sres.update(status="DRY_RUN", detail=f"would promote to {root / staged.name} (score {sc['score']})")
                else:
                    dst = root / staged.name
                    if dst.exists():
                        sres.update(status="STAGING_REJECTED", detail=f"{dst} already exists")
                        sres["moved_to"] = str(move_to_backup(staged, run_dir, "_staging_rejected")) if run_dir else None
                    else:
                        shutil.move(str(staged), str(dst))
                        sres.update(status="STAGING_PROMOTED", detail=f"promoted to {dst} (score {sc['score']})")
                        skills = list_skills(root)
                        names = [s.name for s in skills]
            report["staging"].append(sres)
            print(f"[{sres['status']}] {staged.name}: {sres['detail']}")

    # ---------------- finish
    report["pack_after_bytes"] = pack_bytes(root)
    statuses = [a["status"] for a in report["actions"]]
    st_statuses = [s["status"] for s in report["staging"]]
    if args.dry_run:
        report["status"] = "DRY_RUN"
    elif "ROLLBACK" in statuses or any(s.startswith("STAGING_MERGE_ROLLBACK") for s in st_statuses):
        report["status"] = "ROLLBACK"
    elif any(s in ("APPLIED", "STAGING_PROMOTED", "STAGING_MERGED") for s in statuses + st_statuses):
        report["status"] = "APPLIED"
    else:
        report["status"] = "NO_CHANGES"
    # state: mark applied/rejected clusters as processed; singles stay pending for a later repeat
    if not args.dry_run:
        new_processed = processed + [i for i in consumed if i not in processed_set]
        state_out = {
            "schema": "hermes-curator-state/1",
            "last_run": now_iso(),
            "processed": new_processed[-5000:],
            "pending": pending,
            "last_status": report["status"],
            "last_run_dir": report["run_dir"],
        }
        if run_dir is not None:
            pruned = prune_backups(backups_dir, int(cfg["keep_backups"]))
            if pruned:
                report["pruned_backups"] = pruned
        state_path.parent.mkdir(parents=True, exist_ok=True)
        state_path.write_text(json.dumps(state_out, indent=2) + "\n", encoding="utf-8", newline="\n")
    report["inbox"]["pending_singles"] = pending
    write_reports(report, reports_dir, root, is_default_root and not args.dry_run, mirror_dir, date_str,
                  dry_run=bool(args.dry_run))
    print(f"curator: {report['status']} clusters={len(report['clusters'])} actions={len(report['actions'])} "
          f"staging={len(report['staging'])} pack={report['pack_before_bytes']}->{report['pack_after_bytes']} bytes")
    return 0


def write_reports(report: dict, reports_dir: Path, root: Path, mirror_ok: bool,
                  mirror_dir: Path | None, date_str: str, dry_run: bool,
                  base_override: str | None = None) -> None:
    if dry_run:
        print("curator: DRY-RUN - nothing written (no state, backups, reports or skill files changed)")
        return
    if base_override:
        base = base_override
    elif root == DEFAULT_SKILLS_ROOT.resolve():
        base = date_str
    else:
        base = f"{date_str}-{re.sub(r'[^a-z0-9-]+', '-', root.name.lower())}"
    reports_dir.mkdir(parents=True, exist_ok=True)
    jp = reports_dir / f"{base}.json"
    mp = reports_dir / f"{base}.md"
    jp.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8", newline="\n")
    mp.write_text(render_md(report), encoding="utf-8", newline="\n")
    report["report_json"] = str(jp)
    report["report_md"] = str(mp)
    if mirror_ok and mirror_dir is not None:
        try:
            mirror_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(jp, mirror_dir / jp.name)
            shutil.copy2(mp, mirror_dir / mp.name)
            report["mirrored_to"] = str(mirror_dir)
        except OSError as e:
            print(f"curator: mirror failed: {e}")
    print(f"curator: report {jp}")


def render_md(r: dict) -> str:
    lines = [f"# Skill curator report {r['date']} ({r['run']})", ""]
    m = r["mode"]
    lines.append(f"- Mode: {'dry-run' if m['dry_run'] else 'apply'}, patch writer: "
                 f"{'template (--no-llm)' if not m['llm'] else 'DeepSeek via hermes -p hermes-tune -z'}"
                 f"{', FORCE-WORSE test hook' if m['force_worse'] else ''}")
    lines.append(f"- Skills root: `{m['skills_root']}`")
    lines.append(f"- Result: **{r['status']}**")
    lines.append(f"- Inbox: {r['inbox']['new']} new lesson(s) of {r['inbox']['lines']} line(s); pending singles: {len(r['inbox'].get('pending_singles', []))}")
    lines.append(f"- Pack size: {r['pack_before_bytes']} -> {r['pack_after_bytes']} bytes (cap {r['config']['max_pack_bytes']})")
    if r.get("run_dir"):
        lines.append(f"- Backup: `{r['run_dir']}`")
    lines.append("")
    lines.append("## Clusters / patches")
    if not r["clusters"]:
        lines.append("- none")
    for c in r["clusters"]:
        tgt = c.get("target") or "-"
        src = c.get("patch_source", "")
        if c["status"] == "waiting":
            lines.append(f"- x{c['size']} waiting (single, needs {r['config'].get('repeat_threshold', 2)}+): {c.get('lesson', '')[:120]}")
            continue
        lines.append(f"- x{c['size']} -> `{tgt}` ({c.get('target_reason') or '-'}; {src or '-'}): {c['status']} "
                     f"{c.get('before', '')}->{c.get('after', '')}{(' | ' + c['detail']) if c.get('detail') else ''}")
        if c.get("bullets"):
            for b in c["bullets"]:
                lines.append(f"  - {b}")
        if c.get("llm_error"):
            lines.append(f"  - llm note: {c['llm_error']}")
    if r["staging"]:
        lines.append("")
        lines.append("## Staging")
        for s in r["staging"]:
            lines.append(f"- `{s['name']}`: {s['status']} - {s['detail']}")
    if r["rollbacks"]:
        lines.append("")
        lines.append("## Rollbacks")
        for x in r["rollbacks"]:
            lines.append(f"- `{x['skill']}`: {x['why']}; restored sha256 ok={x['sha_ok']}; backup `{x['backup']}`")
    if r.get("pruned_backups"):
        lines.append("")
        lines.append(f"- Pruned old backups: {', '.join(r['pruned_backups'])}")
    return "\n".join(lines).rstrip("\n") + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Nightly lessons-to-skills curator for the hermes-tune tuning skills pack.")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--skills-root", default=str(DEFAULT_SKILLS_ROOT))
    ap.add_argument("--force-worse", action="store_true")
    ap.add_argument("--no-llm", action="store_true")
    ap.add_argument("--since", default="")
    ap.add_argument("--inbox", default=None)
    ap.add_argument("--state", default=None)
    ap.add_argument("--backups", default=None)
    ap.add_argument("--reports", default=None)
    ap.add_argument("--mirror", default=None)
    ap.add_argument("--no-mirror", action="store_true")
    ap.add_argument("--cases", default=None)
    ap.add_argument("--config", default=None)
    ap.add_argument("--llm-timeout", type=int, default=240)
    args = ap.parse_args(argv)
    return run(args)


if __name__ == "__main__":
    sys.exit(main())
