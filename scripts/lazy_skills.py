#!/usr/bin/env python3
"""Lazy skill index tool (OMH 7.0.0 steal, redesigned): adds
metadata.hermes.fallback_for_tools: [skill_view] so Hermes hides a skill from the
<available_skills> prompt index; skill_view(name) and skills_list still work.

Stdlib only. Commands:
  apply    --root DIR [--root DIR] --manifest FILE [--dry-run]
  rollback --manifest FILE [--dry-run]
  catalog  --root DIR [--root DIR] --router DIR
  check    --root DIR [--root DIR] [--catalog FILE]

Exit codes: 0 ok, 1 check/conflict failure, 2 usage or unsafe invocation.
"""
import hashlib
import json
import os
import re
import sys
from pathlib import Path

VISIBLE = ("skill-router", "skill-index-hygiene")
KEY = "fallback_for_tools"
KEY_LINE = f"{KEY}: [skill_view]"
REFUSE = {"soul.md", "orchestrator_brain.py"}
CATA = Path("references") / "catalog-index.md"
NL = "\n"
MANIFEST_SCHEMA = "lazy-skills-manifest/2"


def sha(b):
    return hashlib.sha256(b).hexdigest()


def rd(p):
    raw = p.read_bytes()
    bom = raw.startswith(b"\xef\xbb\xbf")
    return raw.decode("utf-8-sig" if bom else "utf-8"), bom


def wr(p, text, bom):
    d = text.encode("utf-8")
    p.write_bytes((b"\xef\xbb\xbf" + d) if bom else d)


def write_atomic(p, data):
    """Write bytes via a sibling temp file and os.replace, so a crash never leaves a half file."""
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + f".tmp.{os.getpid()}")
    tmp.write_bytes(data)
    os.replace(str(tmp), str(p))


def write_manifest(mp, man):
    write_atomic(mp, json.dumps(man, indent=1).encode("utf-8"))


def eol_of(ln):
    return "\r\n" if ln.endswith("\r\n") else NL if ln.endswith(NL) else ""


def split_fm(text):
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        return None
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            return lines[:i], lines[i:]
    return None


def skill_name(fm, path):
    for ln in fm:
        m = re.match(r"^name:\s*(.+?)\s*$", ln.rstrip("\r\n"))
        if m:
            v = m.group(1).strip()
            return v[1:-1] if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'" else v
    return path.parent.name


def ind(ln):
    return ln[: len(ln) - len(ln.lstrip(" \t"))]


def blank(ln):
    return not ln.strip() or ln.lstrip().startswith("#")


def gate_in_hermes(fm_body):
    """True only when KEY sits under metadata -> hermes (the place Hermes reads it from)."""
    mi = None
    for i, ln in enumerate(fm_body):
        if re.match(r"^metadata:\s*(#.*)?$", ln.rstrip("\r\n")):
            mi = i
            break
    if mi is None:
        return False
    mend = len(fm_body)
    for j in range(mi + 1, len(fm_body)):
        if not (blank(fm_body[j]) or fm_body[j].startswith((" ", "\t"))):
            mend = j
            break
    hi, hind = None, 0
    for k in range(mi + 1, mend):
        if re.match(r"^(\s+)hermes:\s*(#.*)?$", fm_body[k].rstrip("\r\n")):
            hi, hind = k, ind(fm_body[k])
            break
    if hi is None:
        return False
    hend = mend
    for k in range(hi + 1, mend):
        if not blank(fm_body[k]) and len(ind(fm_body[k])) <= len(hind):
            hend = k
            break
    for k in range(hi + 1, hend):
        if blank(fm_body[k]):
            continue
        m = re.match(rf"^\s+{KEY}\s*:\s*(.*?)\s*(?:#.*)?$", fm_body[k].rstrip("\r\n"))
        if m:
            val = m.group(1).strip()
            if val.startswith("[") and val.endswith("]"):
                return bool(val[1:-1].strip())  # an empty list gates nothing
            return bool(val)
    return False


def ensure_gate(text):
    sp = split_fm(text)
    if sp is None:
        return text, "skipped_no_frontmatter"
    fm, tail = sp
    if gate_in_hermes(fm[1:]):
        return text, "already"
    if any(re.search(rf"^\s*{KEY}\s*:", ln) for ln in fm[1:]):
        return text, "skipped_gate_outside_hermes"
    body = fm[1:]
    if any(re.match(r"^metadata:\s*\S", ln) for ln in body):
        return text, "skipped_metadata_inline"
    mi = next((i for i, ln in enumerate(body) if re.match(r"^metadata:\s*(#.*)?$", ln.rstrip("\r\n"))), None)
    if mi is not None:
        mend = len(body)
        for j in range(mi + 1, len(body)):
            if not (blank(body[j]) or body[j].startswith((" ", "\t"))):
                mend = j
                break
        kids = [body[k] for k in range(mi + 1, mend) if not blank(body[k])]
        cind = ind(kids[0]) if kids else "  "
        # An inline hermes value (hermes: {tags: [a]} or hermes: something) is a flow
        # mapping or scalar; adding a second hermes: block would make YAML keep only the
        # last key and silently drop the original data. Refuse and report it instead.
        for k in range(mi + 1, mend):
            if re.match(r"^(\s+)hermes:\s*\S", body[k]) and not re.match(r"^(\s+)hermes:\s*(#.*)?$", body[k]):
                return text, "skipped_hermes_inline"
        hi = next((k for k in range(mi + 1, mend)
                   if re.match(r"^(\s+)hermes:\s*(#.*)?$", body[k].rstrip("\r\n"))), None)
        if hi is not None:
            hind = ind(body[hi])
            hend = mend
            for k in range(hi + 1, mend):
                if not blank(body[k]) and len(ind(body[k])) <= len(hind):
                    hend = k
                    break
            hk = [body[k] for k in range(hi + 1, hend) if not blank(body[k])]
            kind = ind(hk[0]) if hk else hind + "  "
            if len(kind) <= len(hind):
                return text, "skipped_metadata_not_mapping"
            at, act = hend, "added_hermes_line"
        else:
            kind, at, act = cind + "  ", mend, "added_hermes_block"
            if not eol_of(body[at - 1]):
                body[at - 1] += NL
            body[at:at] = [f"{cind}hermes:{NL}"]
            at += 1
        last = at - 1
        e = eol_of(body[last]) or NL
        if not eol_of(body[last]):
            body[last] += e
        body.insert(at, f"{kind}{KEY_LINE}{e}")
        return "".join([fm[0], *body, *tail]), act
    e = (eol_of(body[-1]) if body else NL) or NL
    if body and not eol_of(body[-1]):
        body[-1] += e
    body.extend([f"metadata:{e}", f"  hermes:{e}", f"    {KEY_LINE}{e}"])
    return "".join([fm[0], *body, *tail]), "added_metadata_block"


def refused_name(p):
    """True when p is, or resolves to, a refused basename (SOUL.md, orchestrator_brain.py)."""
    try:
        names = {p.name.lower(), p.resolve().name.lower()}
    except OSError:
        names = {p.name.lower()}
    return bool(names & REFUSE)


def files(root):
    return [p for p in sorted(root.rglob("SKILL.md")) if not refused_name(p)]


def under_roots(path, roots):
    np = os.path.normcase(os.path.realpath(str(path)))
    for r in roots:
        nr = os.path.normcase(os.path.realpath(str(r)))
        if not nr:
            continue
        if np == nr or np.startswith(nr.rstrip("\\/") + os.sep):
            return True
    return False


def manifest_entries(man):
    """Return the manifest's entry list. Raises ValueError on any entry with no usable path."""
    ents = man.get("entries", [])
    if not isinstance(ents, list):
        raise ValueError("manifest entries is not a list")
    for e in ents:
        if not isinstance(e, dict) or not isinstance(e.get("path"), str) or not e["path"].strip():
            raise ValueError("manifest entry has no path")
    roots = man.get("roots", [])
    if roots is not None and not isinstance(roots, list):
        raise ValueError("manifest roots is not a list")
    return ents


def cmd_apply(a):
    roots = [Path(r).resolve() for r in a["root"]]
    for r in roots:
        if not r.is_dir():
            print(json.dumps({"error": "root is not a directory", "root": str(r)}))
            return 2
    if not a["manifest"] and not a["dry_run"]:
        print(json.dumps({"error": "apply needs --manifest FILE (or --dry-run); refusing to edit files with no backup and no rollback path"}))
        return 2
    mp = Path(a["manifest"]) if a["manifest"] else None
    if mp and mp.exists():
        try:
            man = json.loads(mp.read_text("utf-8"))
        except ValueError as exc:
            print(json.dumps({"error": "manifest is not valid JSON", "detail": str(exc)}))
            return 2
        if not isinstance(man, dict) or not isinstance(man.get("entries", []), list):
            print(json.dumps({"error": "manifest has an unexpected shape"}))
            return 2
        try:
            manifest_entries(man)
        except ValueError as exc:
            print(json.dumps({"error": str(exc)}))
            return 2
    else:
        man = {"schema": MANIFEST_SCHEMA, "roots": [], "entries": []}
    old_roots = [str(x) for x in man.get("roots") or []]
    man["roots"] = sorted(set(old_roots) | {str(r) for r in roots})
    man["schema"] = MANIFEST_SCHEMA
    man.setdefault("entries", [])
    known = {e["path"].lower(): e for e in man["entries"]}
    bdir = (mp.parent / (mp.stem + ".backup")) if mp else None
    rep = {"changed": 0, "already": 0, "visible": 0, "skipped": [], "by_action": {}}
    for root in roots:
        for p in files(root):
            text, bom = rd(p)
            sp = split_fm(text)
            if sp and skill_name(sp[0], p) in VISIBLE:
                rep["visible"] += 1
                continue
            new, act = ensure_gate(text)
            rep["by_action"][act] = rep["by_action"].get(act, 0) + 1
            if act == "already":
                rep["already"] += 1
                continue
            if act.startswith("skipped_"):
                rep["skipped"].append({"path": str(p), "reason": act})
                continue
            rep["changed"] += 1
            if a["dry_run"]:
                continue
            cur_bytes = p.read_bytes()
            cur_sha = sha(cur_bytes)
            e = known.get(str(p).lower())
            reusable = (e is not None and e.get("sha_before") == cur_sha
                        and (bdir is None or Path(e.get("backup", "")).exists()))
            if not reusable:
                # first sight of this file, or the file changed since the last apply
                # (for example a sync rewrote it): record a fresh sha_before and backup
                # so rollback restores the bytes as they were just before this apply.
                if e is not None:
                    man["entries"].remove(e)
                e = {"path": str(p), "action": act, "sha_before": cur_sha}
                if bdir:
                    bdir.mkdir(parents=True, exist_ok=True)
                    bp = bdir / (sha(f"{cur_sha}:{p}".encode())[:12] + ".bak")
                    bp.write_bytes(cur_bytes)
                    e["backup"] = str(bp)
                man["entries"].append(e)
                known[str(p).lower()] = e
            if mp:
                # save the entry BEFORE the rewrite so a crash between the two never leaves a
                # rewritten skill with no manifest record on disk
                write_manifest(mp, man)
            wr(p, new, bom)
            e["sha_after"] = sha(p.read_bytes())
            if mp:
                write_manifest(mp, man)
    if mp and not a["dry_run"]:
        write_manifest(mp, man)
    print(json.dumps(rep))
    return 0


def cmd_rollback(a):
    mp = Path(a["manifest"])
    if not mp.is_file():
        print(json.dumps({"error": "manifest not found", "manifest": str(mp)}))
        return 2
    try:
        man = json.loads(mp.read_text("utf-8"))
    except ValueError as exc:
        print(json.dumps({"error": "manifest is not valid JSON", "detail": str(exc)}))
        return 2
    if not isinstance(man, dict) or not isinstance(man.get("entries", []), list):
        print(json.dumps({"error": "manifest has an unexpected shape"}))
        return 2
    try:
        entries = manifest_entries(man)
    except ValueError as exc:
        print(json.dumps({"error": str(exc)}))
        return 2
    roots = man.get("roots") or []
    ok, bad = 0, []
    for e in entries:
        p = Path(e["path"])
        if not roots:
            bad.append([str(p), "manifest_no_roots"])
            continue
        if p.name != "SKILL.md" or refused_name(p):
            bad.append([str(p), "refused_name"])
            continue
        if not under_roots(p, roots):
            bad.append([str(p), "outside_roots"])
            continue
        if not p.exists():
            bad.append([str(p), "missing"])
            continue
        cur = sha(p.read_bytes())
        if cur == e.get("sha_before"):
            continue
        if e.get("sha_after") is not None and cur != e.get("sha_after"):
            bad.append([str(p), "changed_since_apply"])
            continue
        if not Path(e.get("backup", "")).exists():
            bad.append([str(p), "no_backup"])
            continue
        if not a["dry_run"]:
            p.write_bytes(Path(e["backup"]).read_bytes())
            if sha(p.read_bytes()) != e["sha_before"]:
                bad.append([str(p), "restore_mismatch"])
                continue
        ok += 1
    print(json.dumps({"restored": ok, "conflicts": bad}))
    return 1 if bad else 0


def fm_desc(fm):
    lines = [ln.rstrip("\r\n") for ln in fm[1:]]
    for i, ln in enumerate(lines):
        m = re.match(r"^description:\s*(.*)$", ln)
        if not m:
            continue
        v = m.group(1).strip()
        if v[:1] in (">", "|"):
            # folded (>) or literal (|) block description: join the indented lines under it
            parts = []
            for nxt in lines[i + 1:]:
                if not nxt.strip():
                    continue
                if not nxt.startswith((" ", "\t")):
                    break
                parts.append(nxt.strip())
            return (" " if v[0] == ">" else "\n").join(parts)
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            if v[0] == '"':
                try:
                    return json.loads(v)
                except ValueError:
                    pass
            return v[1:-1]
        return v
    return ""


def collect(root):
    rows = []
    for p in files(root):
        text, _ = rd(p)
        sp = split_fm(text)
        if not sp:
            continue
        name = skill_name(sp[0], p)
        if name in VISIBLE:
            continue
        rel = p.parent.relative_to(root).as_posix()
        cat = rel.split("/")[0] if rel not in (".", "") else "root"
        rows.append((cat, name, " ".join(fm_desc(sp[0]).split())))
    return rows


def render_catalog(roots):
    rows = sorted((r for root in roots for r in collect(root)), key=lambda r: (r[0], r[1]))
    out = ["# Skill catalog (generated by scripts/lazy_skills.py; edit source skills, not this file)",
           f"# {len(rows)} skills. Load one by its bare name: skill_view(name). No category prefix.", ""]
    cur = None
    for cat, name, desc in rows:
        if cat != cur:
            cur = cat
            out.append(f"## {cat}")
        out.append(f"- {name}: {desc}" if desc else f"- {name}")
    return NL.join(out) + NL, len(rows)


def cmd_catalog(a):
    if not a["router"]:
        print(json.dumps({"error": "catalog needs --router DIR"}))
        return 2
    roots = [Path(r) for r in a["root"]]
    for r in roots:
        if not r.is_dir():
            print(json.dumps({"error": "root is not a directory", "root": str(r)}))
            return 2
    text, n = render_catalog(roots)
    t = Path(a["router"]) / CATA
    t.parent.mkdir(parents=True, exist_ok=True)
    t.write_text(text, encoding="utf-8", newline=NL)
    print(json.dumps({"written": str(t), "skills": n}))
    return 0


def cmd_check(a):
    roots = [Path(r) for r in a["root"]]
    for r in roots:
        if not r.is_dir():
            print(json.dumps({"error": "root is not a directory", "root": str(r)}))
            return 2
    c = {"total": 0, "visible": 0, "missing_gate": [], "gate_on_visible": [], "no_frontmatter": [], "duplicates": {}}
    names = {}
    for root in roots:
        for p in files(root):
            c["total"] += 1
            text, _ = rd(p)
            sp = split_fm(text)
            if not sp:
                c["no_frontmatter"].append(str(p))
                continue
            name = skill_name(sp[0], p)
            names.setdefault(name, []).append(str(p))
            gated = gate_in_hermes(sp[0][1:])
            if name in VISIBLE:
                c["visible"] += 1
                if gated:
                    c["gate_on_visible"].append(str(p))
            elif not gated:
                c["missing_gate"].append(str(p))
    c["duplicates"] = {n: ps for n, ps in names.items() if len(ps) > 1}
    iss = []
    if c["missing_gate"]:
        iss.append(f"{len(c['missing_gate'])} skills lack gate")
    if c["gate_on_visible"]:
        iss.append(f"{len(c['gate_on_visible'])} visible skills carry gate")
    if c["no_frontmatter"]:
        iss.append(f"{len(c['no_frontmatter'])} without frontmatter")
    if c["duplicates"]:
        iss.append(f"{len(c['duplicates'])} duplicate names")
    if a["catalog"]:
        cat = Path(a["catalog"])
        if not cat.exists():
            iss.append("catalog missing")
        elif cat.read_text("utf-8") != render_catalog(roots)[0]:
            iss.append("catalog stale")
    c["issues"] = iss
    print(json.dumps(c))
    return 1 if iss else 0


def main(argv=None):
    a = list(sys.argv[1:] if argv is None else argv)
    cmd, rest = (a[0] if a else ""), a[1:]
    o = {"root": [], "manifest": None, "router": None, "catalog": None, "dry_run": False}
    i = 0
    while i < len(rest):
        k = rest[i]
        if k == "--root":
            if i + 1 >= len(rest):
                print(json.dumps({"error": "--root needs a value"}))
                return 2
            o["root"].append(rest[i + 1]); i += 2
        elif k in ("--manifest", "--router", "--catalog"):
            if i + 1 >= len(rest):
                print(json.dumps({"error": k + " needs a value"}))
                return 2
            o[k[2:]] = rest[i + 1]; i += 2
        elif k == "--dry-run":
            o["dry_run"] = True; i += 1
        else:
            print(json.dumps({"error": "bad arg " + k}))
            return 2
    if cmd not in ("apply", "rollback", "catalog", "check"):
        print(__doc__)
        return 2
    if cmd in ("apply", "catalog", "check") and not o["root"]:
        print(json.dumps({"error": cmd + " needs at least one --root DIR"}))
        return 2
    return globals()["cmd_" + cmd](o)


if __name__ == "__main__":
    sys.exit(main())