#!/usr/bin/env python3
"""Lint a Hermes swarm plan (swarm.json, schema hermes-swarm/1) written by the swarm-planner skill.

Schema aligned with tune/test-dispatcher/swarm.py (B7x):
- valid JSON object, schema == "hermes-swarm/1", parent_id present
- subjobs is a list with 2..8 entries (more than 8 is rejected; fewer than 2 means run as one job)
- every subjob: id (unique, case-insensitive), optional title (defaults to id), difficulty lowercase
  "easy"|"hard", kind, brief (text or {"file"/"text"}), outputs (non-empty list), depends_on optional
- optional keys match swarm.py exactly: root "unreal"; subjob title, device/target/machine/target_device/host
  hints and unreal; reassemble brief/checks/kind/difficulty/unreal. "unreal" must be a JSON boolean.
- outputs are relative paths or "branch:<name>" (the branch: prefix is REQUIRED; "git:<name>" is only a legacy
  alias). Canonicalization is NOT duplicated here: this linter loads canonical_output_detail() and
  outputs_overlap() from swarm.py (one shared implementation, same rules as dispatcher validation):
  "." segments collapsed, "\\" -> "/", lowercased (Windows), reject "..", wildcards (* ? [ ]), trailing
  dots/spaces, empty segments, absolute paths/drives, ":" in paths, leading/trailing whitespace. Overlap = same
  path, one path is a parent folder of another, same branch name, or a branch name identical to another
  sub-job's path name (cross-namespace same names are rejected).
- depends_on has no cycles
- reassemble is present with a brief and a non-empty checks list

Usage: python swarm-plan-lint.py [path/to/swarm.json]   (default: swarm.json)
Exit 0 when clean (prints SWARM-PLAN-LINT PASS), 1 with FAIL lines otherwise.
"""
import argparse
import importlib.util
import json
import os
import re
import sys
from pathlib import Path

SCHEMA = "hermes-swarm/1"
DIFFICULTIES = ("easy", "hard")
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,40}$")
MAX_SUBJOBS = 8
ROOT_KEYS = ("schema", "parent_id", "subjobs", "reassemble", "unreal")
SUBJOB_KEYS = ("id", "title", "difficulty", "kind", "brief", "outputs", "depends_on", "unreal",
               "device", "target", "machine", "target_device", "host")
REASSEMBLE_KEYS = ("brief", "checks", "kind", "difficulty", "unreal")


def _load_shared_swarm():
    """Load canonical_output_detail()/outputs_overlap() from swarm.py, the single shared output policy.
    Candidates: $HERMES_SWARM_PY, repo-relative tune/test-dispatcher/swarm.py, deployed test-dispatcher, and the
    live device-router copy."""
    existing = sys.modules.get("swarm")
    if existing is not None and callable(getattr(existing, "canonical_output_detail", None)) \
            and callable(getattr(existing, "outputs_overlap", None)):
        return existing
    here = Path(__file__).resolve()
    cands = []
    if os.environ.get("HERMES_SWARM_PY"):
        cands.append(Path(os.environ["HERMES_SWARM_PY"]))
    cands += [
        here.parent.parent / "test-dispatcher" / "swarm.py",
        here.parent / "swarm.py",
        Path(r"C:\AI\shared\hermes-tuning\test-dispatcher\swarm.py"),
        Path(r"C:\AI\device-router\swarm.py"),
    ]
    for cand in cands:
        try:
            if not cand.is_file():
                continue
            load_name = "swarm" if "swarm" not in sys.modules else "_hermes_swarm_policy"
            spec = importlib.util.spec_from_file_location(load_name, str(cand))
            if spec is None or spec.loader is None:
                continue
            mod = importlib.util.module_from_spec(spec)
            if load_name == "swarm":
                sys.modules["swarm"] = mod
            try:
                spec.loader.exec_module(mod)
            except Exception:
                if load_name == "swarm":
                    sys.modules.pop("swarm", None)
                continue
            if callable(getattr(mod, "canonical_output_detail", None)) and callable(getattr(mod, "outputs_overlap", None)):
                return mod
        except Exception:
            continue
    return None


_SHARED = _load_shared_swarm()
canonical_output_detail = getattr(_SHARED, "canonical_output_detail", None)
_shared_overlap = getattr(_SHARED, "outputs_overlap", None)


def _to_canon(v):
    if isinstance(v, tuple) and len(v) == 2 and v[0] in ("branch", "path"):
        return v
    s = str(v or "")
    if s.lower().startswith("branch:"):
        return ("branch", s.split(":", 1)[1].lower())
    if s.lower().startswith("git:"):
        return ("branch", s.split(":", 1)[1].lower())
    return ("path", s.lower())


def outputs_overlap(a, b) -> bool:
    """Collision check via the shared policy. Accepts canonical (kind, name) tuples or canonical strings."""
    if _shared_overlap is None:
        return False
    return bool(_shared_overlap(_to_canon(a), _to_canon(b)))


def norm_output(raw: str):
    """Canonical display form of one output via the shared policy ('' when invalid)."""
    if canonical_output_detail is None or not isinstance(raw, str):
        return ""
    res, _why = canonical_output_detail(raw)
    if res is None:
        return ""
    return ("branch:" + res[1]) if res[0] == "branch" else res[1]


def _check_shared_policy(errs):
    if canonical_output_detail is None or _shared_overlap is None:
        errs.append("shared output policy unavailable: cannot load canonical_output_detail/outputs_overlap from "
                    "swarm.py (set HERMES_SWARM_PY or keep tune/test-dispatcher/swarm.py next to tune/tools)")
        return False
    return True


def unknown_keys(obj, allowed, where):
    return [f"{where}: unknown key {k!r} (allowed: {', '.join(allowed)})" for k in obj if k not in allowed]


def is_text(v) -> bool:
    return isinstance(v, str) and bool(v.strip())


def brief_ok(v) -> bool:
    """brief may be plain text, or {"file": "..."} / {"text": "..."}."""
    if is_text(v):
        return True
    if isinstance(v, dict):
        return any(is_text(v.get(k)) for k in ("text", "file"))
    return False


def lint_plan(data):
    """Return (errors, stats). errors is a list of human-readable strings."""
    errs = []
    stats = {"subjobs": 0, "outputs": 0, "checks": 0}
    if not isinstance(data, dict):
        return ["plan root must be a JSON object"], stats
    _check_shared_policy(errs)

    errs.extend(unknown_keys(data, ROOT_KEYS, "plan root"))
    if data.get("schema") != SCHEMA:
        errs.append(f"schema must be {SCHEMA!r}, got {data.get('schema')!r}")
    if not is_text(data.get("parent_id")):
        errs.append("parent_id must be a non-empty string")
    if "unreal" in data and not isinstance(data["unreal"], bool):
        errs.append(f"plan root: unreal must be true or false when present, got {data['unreal']!r}")

    subjobs = data.get("subjobs")
    if not isinstance(subjobs, list):
        errs.append("subjobs must be a list")
        subjobs = []
    else:
        if len(subjobs) < 2:
            errs.append(f"subjobs must have at least 2 entries (found {len(subjobs)}); a job that cannot be split runs as one job")
        if len(subjobs) > MAX_SUBJOBS:
            errs.append(f"subjobs must have at most {MAX_SUBJOBS} entries (found {len(subjobs)})")
    stats["subjobs"] = len(subjobs)

    ids = []          # ordered unique ids
    ids_lower = set()
    owners = []       # (subjob_label, raw_output, norm_output)
    deps = {}         # id -> list of dependency ids

    for i, sj in enumerate(subjobs):
        where = f"subjobs[{i}]"
        if not isinstance(sj, dict):
            errs.append(f"{where}: must be an object")
            continue
        errs.extend(unknown_keys(sj, SUBJOB_KEYS, where))
        sid_raw = sj.get("id")
        label = where
        if not is_text(sid_raw):
            errs.append(f"{where}: id must be a non-empty string")
            sid = None
        else:
            sid = sid_raw.strip()
            label = f"subjob {sid!r}"
            if not ID_RE.match(sid):
                errs.append(f"{label}: id must be 1-41 chars of letters, digits, . _ -")
            if sid.lower() in ids_lower:
                errs.append(f"{label}: duplicate id (ids must be unique, case-insensitive)")
            else:
                ids.append(sid)
                ids_lower.add(sid.lower())

        if "title" in sj and not is_text(sj.get("title")):
            errs.append(f"{label}: title must be a non-empty string when present")

        diff = sj.get("difficulty")
        if diff not in DIFFICULTIES:
            errs.append(f"{label}: difficulty must be one of {list(DIFFICULTIES)}, got {diff!r}")

        if not is_text(sj.get("kind")):
            errs.append(f"{label}: kind must be a non-empty string")

        if not brief_ok(sj.get("brief")):
            errs.append(f"{label}: brief must be non-empty text or {{\"file\": ...}} / {{\"text\": ...}}")

        if "unreal" in sj and not isinstance(sj["unreal"], bool):
            errs.append(f"{label}: unreal must be true or false when present, got {sj['unreal']!r}")
        for k in ("device", "target", "machine", "target_device", "host"):
            if k in sj and not is_text(sj.get(k)):
                errs.append(f"{label}: {k} must be a non-empty string when present")

        outs = sj.get("outputs")
        if not isinstance(outs, list) or not outs:
            errs.append(f"{label}: outputs must be a non-empty list (relative paths or a branch name)")
        else:
            seen_here = set()
            for raw in outs:
                if not isinstance(raw, str) or not raw:
                    errs.append(f"{label}: outputs entries must be non-empty strings, got {raw!r}")
                    continue
                n, why = canonical_output_detail(raw) if canonical_output_detail else (None, "shared policy unavailable")
                if n is None:
                    errs.append(f"{label}: invalid output {raw!r}: {why}")
                    continue
                if n in seen_here:
                    errs.append(f"{label}: duplicate output {raw!r}")
                    continue
                seen_here.add(n)
                owners.append((label, raw, n))
                stats["outputs"] += 1

        d = sj.get("depends_on", [])
        if d is None:
            d = []
        if not isinstance(d, list):
            errs.append(f"{label}: depends_on must be a list of sub-job ids")
            d = []
        clean_d = []
        for dep in d:
            if not is_text(dep):
                errs.append(f"{label}: depends_on entries must be non-empty strings, got {dep!r}")
                continue
            dep = dep.strip()
            if sid is not None and dep == sid:
                errs.append(f"{label}: depends_on cannot reference itself")
            if dep in clean_d:
                errs.append(f"{label}: depends_on lists {dep!r} twice")
                continue
            clean_d.append(dep)
        if sid is not None:
            deps[sid] = clean_d

    # unknown dependency ids
    known = set(ids)
    for sid, dl in deps.items():
        for dep in dl:
            if dep not in known:
                errs.append(f"subjob {sid!r}: depends_on references unknown id {dep!r}")

    # overlapping outputs (same path, or folder/file nesting across different sub-jobs)
    for i in range(len(owners)):
        la, ra, na = owners[i]
        for j in range(i + 1, len(owners)):
            lb, rb, nb = owners[j]
            if la == lb:
                continue
            if outputs_overlap(na, nb):
                errs.append(f"outputs overlap: {ra!r} ({la}) overlaps {rb!r} ({lb}); every output needs one owner")

    # dependency cycles (DFS on known ids)
    color = {}
    cycle_reported = set()

    def dfs(node, stack):
        color[node] = 1
        stack.append(node)
        for nxt in deps.get(node, []):
            if nxt not in known:
                continue
            if color.get(nxt, 0) == 1:
                cyc = stack[stack.index(nxt):] + [nxt]
                key = tuple(sorted(cyc))
                if key not in cycle_reported:
                    cycle_reported.add(key)
                    errs.append("dependency cycle: " + " -> ".join(cyc))
            elif color.get(nxt, 0) == 0:
                dfs(nxt, stack)
        stack.pop()
        color[node] = 2

    for sid in ids:
        if color.get(sid, 0) == 0:
            dfs(sid, [])

    # reassemble
    ra = data.get("reassemble")
    if not isinstance(ra, dict):
        errs.append("reassemble is required: object with brief and checks")
    else:
        errs.extend(unknown_keys(ra, REASSEMBLE_KEYS, "reassemble"))
        if not brief_ok(ra.get("brief")):
            errs.append("reassemble.brief must be non-empty text or {\"file\": ...} / {\"text\": ...}")
        checks = ra.get("checks")
        if not isinstance(checks, list) or not checks:
            errs.append("reassemble.checks must be a non-empty list of check commands")
        else:
            for c in checks:
                if not is_text(c):
                    errs.append(f"reassemble.checks entries must be non-empty strings, got {c!r}")
            stats["checks"] = len(checks)
        if "unreal" in ra and not isinstance(ra["unreal"], bool):
            errs.append(f"reassemble.unreal must be true or false when present, got {ra['unreal']!r}")
        if "kind" in ra and not is_text(ra.get("kind")):
            errs.append("reassemble.kind must be a non-empty string when present")
        rd = ra.get("difficulty")
        if rd is not None and rd not in DIFFICULTIES:
            errs.append(f"reassemble.difficulty must be one of {list(DIFFICULTIES)}, got {rd!r}")

    return errs, stats


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Lint a Hermes swarm.json plan (schema hermes-swarm/1)")
    ap.add_argument("path", nargs="?", default="swarm.json", help="swarm.json to lint (default: swarm.json)")
    args = ap.parse_args(argv)
    p = Path(args.path)
    if not p.is_file():
        print(f"FAIL file not found: {p}")
        print(f"SWARM-PLAN-LINT FAILED: {p} (1 problem)")
        return 1
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except ValueError as e:
        print(f"FAIL not valid JSON: {e}")
        print(f"SWARM-PLAN-LINT FAILED: {p} (1 problem)")
        return 1
    errs, stats = lint_plan(data)
    if errs:
        for e in errs:
            print(f"FAIL {e}")
        print(f"SWARM-PLAN-LINT FAILED: {p} ({len(errs)} problem{'s' if len(errs) != 1 else ''})")
        return 1
    print(f"OK {p}: schema {SCHEMA}, subjobs={stats['subjobs']}, outputs={stats['outputs']}, checks={stats['checks']}")
    print(f"SWARM-PLAN-LINT PASS: {p}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
