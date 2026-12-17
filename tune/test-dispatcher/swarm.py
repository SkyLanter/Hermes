"""B7a: swarm fan-out / fan-in for the device-router dispatcher (TEST copy, hermes-tuning).

A parent job may carry a swarm plan in its job folder: <SHARED>/<parent_id>/swarm.json, written by
Hermes's planner (B7c). Schema "hermes-swarm/1":

  {
    "schema": "hermes-swarm/1",
    "parent_id": "<parent job id>",
    "unreal": false,                                  # optional: true labels every child + reassemble Unreal
    "subjobs": [
      {"id": "alpha",                                 # unique, [A-Za-z0-9][A-Za-z0-9_.-]{0,40}
       "title": "Alpha part",                         # optional (defaults to the id)
       "difficulty": "easy" | "hard",                 # lowercase only (planner lint and dispatcher agree)
       "kind": "coding",                              # any dispatcher kind (coding/writing/research/game-build...)
       "brief": "text..." | {"file": "subjobs/alpha.md"} | {"text": "..."},  # file = relative path inside the parent job folder
       "outputs": ["src/a.py", "branch:feat-alpha"],  # relative path or branch:<name> (prefix required; git: legacy alias)
       "depends_on": ["beta"],                        # optional; sub-job ids that must pass the gate first
       "unreal": false,                               # optional bool (or Unreal markers in kind/title/brief) for the router
       "device": "nuc" | "scar" | "acer"},            # optional hint; hard/Unreal -> acer is rejected
      ...
    ],
    "reassemble": {"brief": "...", "checks": ["..."], "kind": "coding", "difficulty": "hard", "unreal": false}
  }

Keys are strict and identical to tune/tools/swarm-plan-lint.py (B7x alignment): unknown keys are rejected so a
typo such as "depend_on" cannot silently drop a dependency. Both sides allow the same optional fields: root
"unreal"; sub-job "title" (optional, defaults to id), device hints and "unreal"; reassemble "kind",
"difficulty" and "unreal". "unreal" must be a real JSON boolean and difficulty must be lowercase "easy"/"hard".

Rules enforced here (validate_plan):
  * schema + parent_id match, unique sub-job ids, 1..min(max_subjobs, 8 default) sub-jobs, difficulty easy|hard
    (lowercase), kind present, brief text or an existing relative file inside the parent job folder, outputs
    non-empty and non-overlapping.
  * One shared output canonicalization (canonical_output_detail), also loaded by tune/tools/swarm-plan-lint.py:
    collapse every "." segment, normalize "\\" to "/" and lowercase (Windows), reject "..", wildcards (* ? [ ]),
    trailing dots/spaces on any segment, empty segments, absolute paths/drives and ":" in paths. A branch output
    must use the "branch:<name>" prefix ("git:<name>" is accepted as a legacy alias). Overlap = same canonical
    path, one path is a parent folder of another, same branch name, or a branch name identical to another
    sub-job's path name (cross-namespace same names are rejected - the B7a claim that branches and paths are
    separate namespaces is gone).
  * depends_on must name existing sub-jobs and form no cycle.
  * "hard flag rules": a hard sub-job (or any Unreal sub-job) may never carry an Acer device hint; the Acer is
    easy-only except as the router's last resort for Unreal (dispatcher routing, REWORK1 U). Device hints are
    advisory only: the dispatcher routes every child through the EXISTING route() (NUC first under its RAM gate,
    then hard->Scar / easy->Acer; never hard on Acer).
  * A plan with fewer than swarm_min_split sub-jobs is ignored and the parent runs as one normal job.
  * An invalid plan marks the parent needs-retard with a clear reason (never silently complete).

Flow (tick):
  1. A queued parent carrying swarm.json is validated -> parent state "swarming", each sub-job queued as its own
     child job <parent>__s<n> (n = 1-based position in the plan) in its own job folder with its own brief and the
     mandatory hermes-done/1 contract. A re-fan-out of a requeued parent (previous swarm closed, parent queued
     again) uses a fresh generation in every id: <parent>__f<g>__s<n> and <parent>__f<g>__reassemble, archives
     the old parent proof files, and never reuses old child folders (an old done.json can never be accepted).
     Fan-out is atomic: every child dict and folder is built first, then children + parent swarm record + state
     are registered together; any error rolls back registered children and archives created folders and marks
     the parent needs-retard. Children without unmet depends_on start queued; the rest wait as
     "waiting-deps" and become queued when every dependency child is "ready-for-qa" (its done.json gate passed).
  2. Children are ordinary jobs: the existing scheduler launches them in parallel into every free device slot,
     routes them with route(), collects them, and runs the existing done.json gate on each.
  3. When every child passed its gate, a reassemble job <parent>__reassemble (difficulty/kind/brief/checks from
     plan.reassemble) is queued. Only when the reassemble job passes its own done.json gate does the parent
     become "ready-for-qa" (gate fields copied from the reassemble job). Unreal classification uses the shared
     dispatcher detector (dispatcher.is_unreal_job, R2-U): explicit flag, kind/title/brief text (UE5, .uproject,
     "Unreal Engine", ...) and inheritance from an Unreal parent job / plan-level unreal for children AND the
     reassemble job. Build caps (global max_builds and per-game max_builds_per_game) stay on for game-build,
     game-packaging and Unreal cook/package/build sub-jobs; only light/partial kinds are exempt.
  4. Any child or the reassemble job ending in failed/dropped/needs-retard/cancelled/superseded -> the parent
     becomes "needs-retard" with the child's id and reason; remaining queued/running siblings are cancelled.

No plan -> swarm.tick is a no-op and single-job behaviour is unchanged. Config keys (DEFAULT_CFG):
swarm_enabled (true), max_subjobs (8), swarm_min_split (2).
"""
import hashlib
import json
import shutil
import re
import sys
import time
from pathlib import Path

SCHEMA = "hermes-swarm/1"
DONE_STATE = "ready-for-qa"
FAIL_STATES = ("failed", "dropped", "needs-retard", "cancelled", "superseded")
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,40}$")
# Strict key sets shared (identical) with tune/tools/swarm-plan-lint.py: catch typos like "depend_on" that would
# otherwise be silently ignored and run a dependent sub-job too early. Optional fields (B7x alignment):
#   root: "unreal" (whole plan is Unreal); subjob: title (defaults to id), device hints, unreal;
#   reassemble: kind, difficulty, unreal.
ROOT_KEYS = ("schema", "parent_id", "subjobs", "reassemble", "unreal")
SUBJOB_KEYS = ("id", "title", "difficulty", "kind", "brief", "outputs", "depends_on", "unreal",
               "device", "target", "machine", "target_device", "host")
REASSEMBLE_KEYS = ("brief", "checks", "kind", "difficulty", "unreal")
MAX_SUBJOBS = 8
WILDCARD_CHARS = ("*", "?", "[", "]")
BUILD_KINDS = ("game-build", "game-packaging")


def _now():
    return time.time()


def _one_line(s):
    return re.sub(r"\s+", " ", str(s or "")).strip()


def _truthy(v):
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return bool(v)
    return str(v or "").strip().lower() in ("1", "true", "yes", "y", "on")


def is_build_kind(kind):
    """True for kinds that must keep the dispatcher's global and per-game build caps (review A5): game-build,
    game-packaging and Unreal cook/package/build sub-jobs. Light/partial kinds (coding, writing, research,
    review, game-design, game-polish, unreal-coding, ...) stay exempt so sibling sub-jobs of one game are not
    serialised."""
    k = str(kind or "").strip().lower()
    if k in BUILD_KINDS:
        return True
    if "unreal" in k and any(tok in k for tok in ("cook", "package", "packag", "build")):
        return True
    return False


def is_unreal(entry, plan_unreal=False, parent=None, dm=None, brief_text=""):
    """Unreal label via the dispatcher's shared detector (R2-U): delegates to dispatcher.is_unreal_job(), which
    covers an explicit flag, kind/title/brief text (UE5, .uproject/.uplugin, "Unreal Engine", Unreal C++, ...;
    bare prose "unreal" is not enough) and inheritance from an Unreal parent job dict or plan-level unreal.
    Swarm only labels children/reassemble; the routing rule itself (NUC -> Scar, Acer last resort for easy,
    never Acer for hard Unreal) lives in dispatcher.route()."""
    if plan_unreal:
        return True
    if not isinstance(entry, dict):
        return False
    j = dict(entry)
    if brief_text:
        j["brief"] = brief_text
    elif isinstance(j.get("brief"), dict):
        b = j["brief"]
        if isinstance(b.get("text"), str):
            j["brief"] = b["text"]
        else:
            j.pop("brief", None)
    if parent is not None and "parent" not in j:
        j["parent"] = parent
    try:
        dm = dm or _default_dm()
    except Exception:
        dm = None
    fn = getattr(dm, "is_unreal_job", None) if dm is not None else None
    if fn is not None:
        try:
            if parent is not None:
                try:
                    return bool(fn(j, parent))
                except TypeError:
                    pass  # lightweight fake detector accepting only the job dict
            return bool(fn(j))
        except Exception:
            pass
    # Defensive fallback only when the dispatcher module is unavailable (swarm.py is never shipped alone in
    # production); mirrors the shared R2-U detector's explicit flag, parent inheritance and text markers.
    if j.get("unreal") is True or str(j.get("unreal", "")).strip().lower() in ("yes", "true"):
        return True
    if parent is True or (isinstance(parent, str) and parent.strip().lower() in ("yes", "true", "1", "unreal")):
        return True
    if isinstance(parent, dict) and parent.get("unreal") is True:
        return True
    text = " ".join(str(j.get(k) or "") for k in ("kind", "title", "brief"))
    return bool(re.search(r"(?i)(?:\bue[45]\b|\.uproject\b|\.uplugin\b|unreal\s+(?:engine|editor|c\+\+))", text))


def canonical_output_detail(raw):
    """Canonicalize one declared output. ONE shared function used by swarm.py (dispatcher validation) and
    tune/tools/swarm-plan-lint.py (which loads it from this file). Returns ((kind, name) | None, reason) where
    kind is "branch" (branch:<name>, legacy git:<name> alias) or "path".

    Windows-safe policy:
      * "\\" normalizes to "/"; names case-fold to lower (Windows is case-insensitive)
      * every "." segment is collapsed (src/./a.py == src/a.py; ./a.py == a.py)
      * ".." rejected; wildcards * ? [ ] rejected; trailing dots/spaces on any segment rejected
      * empty segments ("a//b"), absolute paths/drives, ":" inside a path and control chars rejected
      * branch names: plain branch paths, no wildcards/.. /spaces/empty segments; trailing dot/space rejected
    """
    if not isinstance(raw, str):
        return None, "output must be a string"
    if not raw.strip():
        return None, "empty output"
    if raw != raw.strip():
        return None, "leading/trailing whitespace is not allowed"
    if any(ord(ch) < 32 or ch == "\x7f" for ch in raw):
        return None, "control characters are not allowed"
    if any(ch in raw for ch in WILDCARD_CHARS):
        return None, "wildcards (* ? [ ]) are not allowed"
    s = raw.replace("\\", "/")
    low = s.lower()
    if low.startswith("branch:") or low.startswith("git:"):
        b = s.split(":", 1)[1]
        if not b:
            return None, "empty branch name"
        if b.startswith("/") or b.endswith("/"):
            return None, "branch name must not start or end with '/'"
        if ":" in b:
            return None, "branch name must not contain ':'"
        if any(ch.isspace() for ch in b):
            return None, "branch name must not contain whitespace"
        out = []
        for part in b.split("/"):
            if part == "":
                return None, "empty segment in branch name"
            if part == ".":
                continue
            if part == "..":
                return None, "'..' is not allowed"
            if part.endswith(".") or part.endswith(" "):
                return None, "trailing dot/space is not allowed"
            out.append(part.lower())
        if not out:
            return None, "empty branch name"
        return ("branch", "/".join(out)), ""
    if s.startswith("/") or re.match(r"^[A-Za-z]:", s):
        return None, "absolute paths are not allowed"
    if ":" in s:
        return None, "':' is not allowed in a path"
    if "//" in s:
        return None, "empty segment (double slash) is not allowed"
    if s.endswith("/"):
        s = s.rstrip("/")
        if not s:
            return None, "empty output"
    out = []
    for part in s.split("/"):
        if part == "":
            return None, "empty segment (double slash) is not allowed"
        if part == ".":
            continue
        if part == "..":
            return None, "'..' is not allowed"
        if part.endswith(".") or part.endswith(" "):
            return None, "trailing dot/space is not allowed"
        if part.startswith(" "):
            return None, "leading space is not allowed"
        out.append(part.lower())
    if not out:
        return None, "empty output"
    return ("path", "/".join(out)), ""


def canonical_output(raw):
    """-> ("branch", name) | ("path", relpath) | None (the normalized form outputs_overlap expects)."""
    return canonical_output_detail(raw)[0]


def normalize_output(o):
    """Backward-compatible B7a name for canonical_output()."""
    return canonical_output(o)


def outputs_overlap(a, b):
    """True when two canonical outputs collide. Paths collide when equal or one is a parent folder of the other;
    branches collide on the same branch name; cross-namespace outputs collide when the names are identical
    (B7x policy: cross-namespace same names are rejected, so planner lint and dispatcher share one rule)."""
    if a[0] != b[0]:
        return a[1] == b[1]
    if a[0] == "branch":
        return a[1] == b[1]
    x, y = a[1], b[1]
    return x == y or x.startswith(y + "/") or y.startswith(x + "/")


def _child_id(parent_id, n, generation=1):
    gen = int(generation or 1)
    return f"{parent_id}__s{n}" if gen <= 1 else f"{parent_id}__f{gen}__s{n}"


def _reassemble_id(parent_id, generation=1):
    gen = int(generation or 1)
    return f"{parent_id}__reassemble" if gen <= 1 else f"{parent_id}__f{gen}__reassemble"


def _brief_text(val, job_dir, what):
    """-> (text, ref) or (None, error). Brief is text, or {"file": relative path inside the job folder} or
    {"text": "..."} (matches the B7c swarm-planner skill / swarm-plan-lint brief_ok)."""
    if isinstance(val, str):
        if not val.strip():
            return None, f"{what}: empty brief text"
        return val, "text"
    if isinstance(val, dict):
        rel = val.get("file") or val.get("path")
        if rel is None and isinstance(val.get("text"), str) and val["text"].strip():
            return val["text"], "text"
        if not isinstance(rel, str) or not rel.strip():
            return None, f'{what}: brief object needs "text" or "file" (relative path inside the job folder)'
        r = rel.replace("\\", "/").strip()
        if r.startswith("/") or re.match(r"^[A-Za-z]:", r) or ".." in r.split("/"):
            return None, f"{what}: brief file must stay inside the job folder ({rel!r})"
        if job_dir is None:
            return "", r
        p = Path(job_dir) / r
        if not p.is_file():
            return None, f"{what}: brief file not found: {r}"
        try:
            return p.read_text(encoding="utf-8", errors="replace"), r
        except Exception as e:  # pragma: no cover - defensive
            return None, f"{what}: cannot read brief file {r}: {e!r}"
    return None, f"{what}: brief must be text or an object with file"


def validate_plan(plan, parent_id, c, job_dir=None, parent=None, generation=1, dm=None):
    """Validate a hermes-swarm/1 plan. Returns (ok, errors, norm) where norm is the normalized plan used by
    fan-out (child ids for this fan-out generation, resolved brief text, dependency child ids, unreal labels
    from the shared dispatcher detector incl. parent inheritance, reassemble block)."""
    errors = []
    if not isinstance(plan, dict):
        return False, ["swarm.json must be a JSON object"], None
    if plan.get("schema") != SCHEMA:
        errors.append(f'schema must be "{SCHEMA}" (got {plan.get("schema")!r})')
    if not isinstance(plan.get("parent_id"), str) or not plan["parent_id"].strip():
        errors.append(f'parent_id must be a non-empty string (got {plan.get("parent_id")!r})')
    elif str(plan.get("parent_id")) != str(parent_id):
        errors.append(f'parent_id {plan.get("parent_id")!r} does not match parent job {parent_id!r}')
    cfg = c or {}
    # Default max is 8 sub-jobs; the planner lint rejects >8 statically, so the dispatcher clamps config to 8 too.
    max_sub = max(1, min(int(cfg.get("max_subjobs", MAX_SUBJOBS)), MAX_SUBJOBS))
    for k in plan:
        if k not in ROOT_KEYS:
            errors.append(f"plan root: unknown key {k!r} (allowed: {', '.join(ROOT_KEYS)})")
    subs = plan.get("subjobs")
    if not isinstance(subs, list) or not subs:
        errors.append("subjobs must be a non-empty list")
        subs = []
    if len(subs) > max_sub:
        errors.append(f"too many subjobs: {len(subs)} > max_subjobs {max_sub}")
    if "unreal" in plan and not isinstance(plan["unreal"], bool):
        errors.append(f"plan root: unreal must be true or false when present (got {plan.get('unreal')!r})")
    plan_unreal = plan.get("unreal") is True
    known_devs = set((cfg.get("devices") or {}).keys())
    raw = []
    seen = []
    for i, s in enumerate(subs, 1):
        if not isinstance(s, dict):
            errors.append(f"subjob #{i} is not an object")
            continue
        sid_raw = s.get("id")
        sid = sid_raw.strip() if isinstance(sid_raw, str) else ""
        tag = sid or f"#{i}"
        for k in s:
            if k not in SUBJOB_KEYS:
                errors.append(f"subjob {tag}: unknown key {k!r} (allowed: {', '.join(SUBJOB_KEYS)})")
        if not sid:
            errors.append(f"subjob #{i}: missing id")
        elif not ID_RE.match(sid):
            errors.append(f"subjob {tag}: id must be 1-41 chars of letters, digits, . _ -")
        if sid:
            if sid.lower() in seen:
                errors.append(f"duplicate subjob id {sid!r}")
            else:
                seen.append(sid.lower())
        diff_raw = s.get("difficulty")
        diff = diff_raw if diff_raw in ("easy", "hard") else ""
        if diff_raw not in ("easy", "hard"):
            errors.append(f"subjob {tag}: difficulty must be easy or hard, lowercase (got {diff_raw!r})")
        if "unreal" in s and not isinstance(s["unreal"], bool):
            errors.append(f"subjob {tag}: unreal must be true or false when present (got {s.get('unreal')!r})")
        kind_raw = s.get("kind")
        kind = kind_raw.strip().lower() if isinstance(kind_raw, str) else ""
        if not kind:
            errors.append(f"subjob {tag}: missing kind")
        if "title" in s and (not isinstance(s["title"], str) or not s["title"].strip()):
            errors.append(f"subjob {tag}: title must be a non-empty string when present")
        title = _one_line(s.get("title")) or tag
        btext, bref = _brief_text(s.get("brief"), job_dir, f"subjob {tag} brief")
        if btext is None:
            errors.append(str(bref))
        outs_raw = s.get("outputs")
        norm_outs = []
        if not isinstance(outs_raw, list) or not outs_raw:
            errors.append(f"subjob {tag}: outputs must be a non-empty list (relative paths or branch:<name>)")
        else:
            for o in outs_raw:
                n, why = canonical_output_detail(o)
                if n is None:
                    errors.append(f"subjob {tag}: invalid output {o!r}: {why} (relative path or branch:<name>)")
                elif n in norm_outs:
                    errors.append(f"subjob {tag}: duplicate output {o!r}")
                else:
                    norm_outs.append(n)
        unreal = is_unreal(s, plan_unreal, parent=parent, dm=dm,
                           brief_text=btext if isinstance(btext, str) else "")
        dev_hint = ""
        for k in ("device", "target", "machine", "target_device", "host"):
            if k in s and (not isinstance(s[k], str) or not s[k].strip()):
                errors.append(f"subjob {tag}: {k} must be a non-empty string when present")
            elif isinstance(s.get(k), str) and s.get(k).strip():
                dev_hint = s.get(k).strip().lower()
                break
        if dev_hint:
            if known_devs and dev_hint not in known_devs:
                errors.append(f"subjob {tag}: unknown device hint {dev_hint!r} (configured: {sorted(known_devs)})")
            if diff == "hard" and dev_hint == "acer":
                errors.append(f"subjob {tag}: hard sub-job cannot target acer (never hard on the Acer)")
            if unreal and dev_hint == "acer":
                errors.append(f"subjob {tag}: Unreal sub-job cannot target acer (Acer only as last resort)")
        deps_in = s.get("depends_on")
        dep_list = []
        if deps_in is None:
            pass
        elif not isinstance(deps_in, list):
            errors.append(f"subjob {tag}: depends_on must be a list of sub-job ids")
        elif any(not isinstance(x, str) or not x.strip() for x in deps_in):
            errors.append(f"subjob {tag}: depends_on must be a list of sub-job ids")
        else:
            for x in deps_in:
                x = str(x).strip()
                if x in dep_list:
                    errors.append(f"subjob {tag}: depends_on lists {x!r} twice")
                else:
                    dep_list.append(x)
        raw.append({"index": i, "id": sid, "title": title, "difficulty": diff, "kind": kind,
                    "brief_text": btext or "", "brief_ref": bref if isinstance(bref, str) else "",
                    "outputs": norm_outs,
                    "outputs_raw": [str(x) for x in outs_raw] if isinstance(outs_raw, list) else [],
                    "depends_raw": dep_list, "unreal": unreal, "device_hint": dev_hint})
    # outputs must not overlap between sub-jobs
    for a in range(len(raw)):
        for b in range(a + 1, len(raw)):
            for oa in raw[a]["outputs"]:
                for ob in raw[b]["outputs"]:
                    if outputs_overlap(oa, ob):
                        lab = ("branch:" + oa[1]) if oa[0] == "branch" else oa[1]
                        errors.append(f"outputs overlap between subjobs {raw[a]['id'] or raw[a]['index']} and "
                                      f"{raw[b]['id'] or raw[b]['index']}: {lab}")
    # depends_on: known ids, no cycles
    ids = set(r["id"] for r in raw if r["id"])
    for r in raw:
        for dep in r["depends_raw"]:
            if dep not in ids:
                errors.append(f"subjob {r['id'] or r['index']}: depends_on unknown subjob {dep!r}")
            elif dep == r["id"]:
                errors.append(f"dependency cycle: {dep} -> {dep}")
    graph = {r["id"]: [x for x in r["depends_raw"] if x in ids and x != r["id"]] for r in raw if r["id"]}
    mark = {}

    def visit(n, stack):
        if mark.get(n) == 1:
            cyc = stack[stack.index(n):] + [n] if n in stack else stack + [n]
            errors.append("dependency cycle: " + " -> ".join(cyc))
            return True
        if mark.get(n) == 2:
            return False
        mark[n] = 1
        for m in graph.get(n, []):
            if visit(m, stack + [n]):
                return True
        mark[n] = 2
        return False

    for n in list(graph):
        if not mark.get(n) and visit(n, []):
            break
    # reassemble block
    re_ = plan.get("reassemble")
    norm_re = None
    if not isinstance(re_, dict):
        errors.append("reassemble must be an object with brief and checks")
    else:
        for k in re_:
            if k not in REASSEMBLE_KEYS:
                errors.append(f"reassemble: unknown key {k!r} (allowed: {', '.join(REASSEMBLE_KEYS)})")
        rb, rref = _brief_text(re_.get("brief"), job_dir, "reassemble brief")
        if rb is None:
            errors.append(str(rref))
        checks_in = re_.get("checks")
        checks = []
        if checks_in is None:
            errors.append("reassemble.checks must be a non-empty list of check commands")
        elif not isinstance(checks_in, list):
            errors.append("reassemble.checks must be a non-empty list of check commands")
        elif not checks_in:
            errors.append("reassemble.checks must be a non-empty list of check commands")
        elif any(not isinstance(x, str) or not x.strip() for x in checks_in):
            errors.append("reassemble.checks must be a list of non-empty strings")
        else:
            checks = [x.strip() for x in checks_in]
        rkind_raw = re_.get("kind")
        if "kind" in re_ and (not isinstance(rkind_raw, str) or not rkind_raw.strip()):
            errors.append(f"reassemble.kind must be a non-empty string when set (got {rkind_raw!r})")
        rkind = str(rkind_raw or "coding").strip().lower() or "coding"
        if "unreal" in re_ and not isinstance(re_["unreal"], bool):
            errors.append(f"reassemble.unreal must be true or false when present (got {re_.get('unreal')!r})")
        rdiff_raw = re_.get("difficulty")
        if rdiff_raw is not None and rdiff_raw not in ("easy", "hard"):
            errors.append(f"reassemble.difficulty must be easy or hard, lowercase, when set (got {rdiff_raw!r})")
        rdiff = rdiff_raw if rdiff_raw in ("easy", "hard") else ""
        runreal = bool(is_unreal(re_, plan_unreal, parent=parent, dm=dm,
                                 brief_text=rb if isinstance(rb, str) else ""))
        norm_re = {"brief_text": rb or "", "brief_ref": rref if isinstance(rref, str) else "",
                   "checks": list(checks), "kind": rkind, "difficulty": rdiff,
                   "unreal": runreal}
    if errors:
        return False, errors, None
    gen = int(generation or 1)
    id_to_child = {r["id"]: _child_id(parent_id, r["index"], gen) for r in raw if r["id"]}
    norm_subs = []
    for r in raw:
        x = dict(r)
        x["child_id"] = _child_id(parent_id, r["index"], gen)
        x["depends_child"] = [id_to_child[d] for d in r["depends_raw"] if d in id_to_child]
        norm_subs.append(x)
    return True, [], {"plan_unreal": plan_unreal, "subjobs": norm_subs, "reassemble": norm_re,
                      "generation": gen, "reassemble_id": _reassemble_id(parent_id, gen)}


# ---- dispatcher hook ----------------------------------------------------------------------------------------
def _default_dm():
    dm = sys.modules.get("dispatcher")
    if dm is None:
        import dispatcher as dm  # noqa: F811 - same directory as swarm.py
    return dm


def _reject(d, p, c, dm, reason):
    now = _now()
    p["state"] = "needs-retard"
    p["reason"] = str(reason)[:600]
    p["ended"] = now
    p["swarm_checked"] = False  # a requeued parent revalidates swarm.json instead of being skipped forever
    p.setdefault("history", []).append({"t": now, "event": "swarm-rejected", "reason": p["reason"]})
    dm.log(f"SWARM REJECTED {p['id']}: {p['reason']}")
    try:
        dm.notify_thread(c, f"[device-router] SWARM PLAN REJECTED {p.get('title', p['id'])}: {p['reason']}", p)
    except Exception:
        pass
    d.jstatus(p)


def _archive_folder(dm, p, folder):
    """Move a child/stale folder aside under <parent>/_swarm-rollback so a failed fan-out leaves no usable orphan
    folder and a reused id never picks up old files. Returns the archived path or None."""
    try:
        if not folder.exists():
            return None
        root = (dm.SHARED / p["id"]) / "_swarm-rollback"
        root.mkdir(parents=True, exist_ok=True)
        stamp = int(time.time() * 1000)
        dest = root / f"{folder.name}.{stamp}"
        n = 1
        while dest.exists():
            dest = root / f"{folder.name}.{stamp}-{n}"
            n += 1
        folder.rename(dest)
        return dest
    except Exception as e:  # pragma: no cover - defensive
        try:
            dm.log(f"SWARM ARCHIVE-ERR {p['id']} {folder}: {e!r}")
        except Exception:
            pass
        return None


def _archive_parent_proof(dm, p):
    """Before a re-fan-out (requeued parent with a closed previous swarm), move the parent's old proof files
    aside so the old done.json/result.md can never be mistaken for the new fan-out's output."""
    pdir = dm.SHARED / p["id"]
    names = ("done.json", "result.md", "gate.json", "review.md")
    existing = [n for n in names if (pdir / n).is_file()]
    if not existing:
        return []
    root = pdir / "_swarm-rollback"
    root.mkdir(parents=True, exist_ok=True)
    prev = p.get("swarm") if isinstance(p.get("swarm"), dict) else {}
    prev_gen = int(prev.get("generation") or p.get("swarm_fanout_count") or 0)
    stamp = int(time.time() * 1000)
    dest = root / f"parent-proof-gen{prev_gen}-{stamp}"
    n = 1
    while dest.exists():
        dest = root / f"parent-proof-gen{prev_gen}-{stamp}-{n}"
        n += 1
    dest.mkdir(parents=True, exist_ok=True)
    moved = []
    for name in existing:
        srcf, dstf = pdir / name, dest / name
        try:
            srcf.rename(dstf)
            moved.append((srcf, dstf))
        except Exception as e:  # pragma: no cover
            try:
                dm.log(f"SWARM PROOF-ARCHIVE-ERR {p['id']} {name}: {e!r}")
            except Exception:
                pass
    return moved


def _make_child(d, c, dm, p, r, cid):
    diff, kind, title = r["difficulty"], r["kind"], _one_line(r["title"]) or r["id"]
    is_unreal_child = bool(r.get("unreal"))
    headers = [f"difficulty: {diff}", f"kind: {kind}", f"title: {title}",
               f"notify: {'yes' if p.get('notify', True) else 'no'}"]
    if is_unreal_child:
        headers.append("unreal: yes")
    outs = r.get("outputs_raw") or [("branch:" + o[1]) if o[0] == "branch" else o[1] for o in r["outputs"]]
    deps_txt = ", ".join(r.get("depends_raw") or []) or "none"
    body = (r.get("brief_text") or "").strip()
    note = ("## Swarm sub-job\n\n"
            f"- parent job: {p['id']}\n"
            f"- sub-job id: {r['id']} (#{r['index']} in the swarm plan)\n"
            f"- difficulty: {diff}; kind: {kind}\n"
            f"- depends_on: {deps_txt}\n"
            "- outputs (yours only; other sub-jobs own everything else):\n"
            + "\n".join(f"  - {o}" for o in outs) + "\n\n"
            "Work only on your own outputs. The parent job is completed by a reassemble job after every sub-job "
            "passes its own done.json gate.\n")
    base = "\n".join(headers) + "\n\n" + body + "\n\n" + note
    # parent=p: the shared R2-U detector (dispatcher.is_unreal_job) inherits Unreal from an Unreal parent as
    # well as detecting Unreal markers in this child's brief text/kind/title; swarm never routes jobs itself.
    j = dm.make_job(cid, "swarm-" + (r["id"] or "sub"), base, c, parent=p)
    # Keep the shared detector authoritative if the rendered child brief adds Unreal evidence (e.g. a
    # .uproject output path) that the plan-level check could not see yet.
    is_unreal_child = bool(is_unreal_child or j.get("unreal"))
    j.update({"title": title, "difficulty": diff, "kind": kind,
              "swarm_parent": p["id"], "swarm_role": "subjob", "swarm_sub": r["id"],
              "outputs": list(outs), "depends_on": list(r.get("depends_child") or []),
              "unreal": is_unreal_child, "priority": p.get("priority", "normal"),
              "queued_at": time.time() + r["index"] * 0.000001,
              # Build caps (review A5): keep is_build True for whole-build/packaging kinds and Unreal
              # cook/package/build sub-jobs so the dispatcher's global and per-game caps apply; exempt only
              # light/partial kinds (coding, docs, game-polish, etc.) so siblings of one game can run together.
              "is_build": is_build_kind(kind)})
    if is_unreal_child and not j.get("unreal_marker"):
        j["unreal_marker"] = "swarm plan unreal label"
    if r.get("device_hint"):
        j["swarm_device_hint"] = r["device_hint"]
    j["game"] = p.get("game") or j.get("game", "")
    if j["depends_on"]:
        j["state"] = "waiting-deps"
        j["hold_reason"] = "waiting for dependencies: " + ", ".join(j["depends_on"])
        j["history"].append({"t": time.time(), "event": "waiting-deps", "depends_on": list(j["depends_on"])})
    hint = kind if kind in getattr(dm, "DONE_KINDS", ()) else ""
    text = dm.inject_completion_contract(base, cid, hint)
    cd = dm.SHARED / cid
    if cd.exists():
        # A stale folder already at this id (e.g. crashed earlier attempt): archive it before writing fresh files.
        _archive_folder(dm, p, cd)
    cd.mkdir(parents=True, exist_ok=True)
    (cd / "brief.md").write_text(text, encoding="utf-8")
    return j


def _start_swarm(d, p, c, dm, pdir, pfile):
    try:
        raw = pfile.read_bytes()
        expected = p.get("verified_plan_digest")
        if expected and expected != [len(raw), hashlib.sha256(raw).hexdigest()]:
            return _reject(d, p, c, dm, "swarm.json changed after verified transfer")
        plan = json.loads(raw.decode("utf-8-sig"))
    except Exception as e:
        return _reject(d, p, c, dm, f"swarm.json is not valid JSON: {e}")
    prev = p.get("swarm") if isinstance(p.get("swarm"), dict) else {}
    if prev:
        generation = int(prev.get("generation") or 1) + 1
    else:
        generation = int(p.get("swarm_fanout_count") or 0) + 1
    ok, errors, norm = validate_plan(plan, p["id"], c, job_dir=pdir, parent=p,
                                     generation=generation, dm=dm)
    if not ok:
        return _reject(d, p, c, dm, "invalid swarm plan: " + "; ".join(errors))
    n = len(norm["subjobs"])
    min_split = int(c.get("swarm_min_split", 2))
    if n < min_split:
        p["swarm_skipped"] = f"plan has {n} sub-job(s) < swarm_min_split {min_split}; running parent as one job"
        dm.log(f"SWARM SKIP {p['id']}: {p['swarm_skipped']}")
        if p.get("swarm_planned"):
            # The planner stopped after planning: tell the relaunched parent to do the work itself.
            with open(pdir / "brief.md", "a", encoding="utf-8") as f:
                f.write("\n\n## Swarm skipped\n\nYour swarm.json has too few sub-jobs to split. Do NOT plan again: do "
                        "the whole job yourself as one job and finish with result.md + done.json as usual.\n")
        d.jstatus(p)
        return
    now = time.time()
    gen = int(norm.get("generation") or generation)
    old_swarm = p.get("swarm") if isinstance(p.get("swarm"), dict) else None
    saved_fields = {k: p.get(k) for k in ("swarm_fanout_count", "swarm_started", "ended", "reason",
                                          "gate_pass", "self_score", "self_loops", "reassemble_id",
                                          "swarm_skipped") if k in p}

    # Phase 1: build every child dict and folder first. Nothing is registered in d.jobs yet; any error
    # archives every folder this attempt created and marks the parent needs-retard (no orphan children).
    built = []   # (cid, job)
    made = []    # (cid, folder)
    try:
        for r in norm["subjobs"]:
            cid = r["child_id"]
            cd = dm.SHARED / cid
            made.append((cid, cd))
            j = _make_child(d, c, dm, p, r, cid)
            built.append((cid, j))
    except Exception as e:
        for _cid, cd in made:
            if cd.exists():
                _archive_folder(dm, p, cd)
        p["swarm_checked"] = False
        return _reject(d, p, c, dm, f"swarm fan-out build failed, rolled back: {e!r}")

    # Phase 2: register children, p["swarm"] and parent state together; on any error roll back all of it.
    children = []
    registered = []
    moved_proof = []
    rid = norm.get("reassemble_id") or _reassemble_id(p["id"], gen)
    try:
        if prev:
            moved_proof = _archive_parent_proof(dm, p)
        for cid, j in built:
            d.jobs[cid] = j
            registered.append(cid)
            children.append(cid)
        sw = {"children": children, "reassemble_id": rid, "reassemble_created": False,
              "plan_path": str(pfile), "reassemble": norm["reassemble"],
              "plan_unreal": bool(norm["plan_unreal"]), "generation": gen,
              "subjob_map": {r["id"]: r["child_id"] for r in norm["subjobs"]},
              "closed": False}
        p["swarm"] = sw
        p["swarm_fanout_count"] = gen
        p["swarm_started"] = now
        # Fresh fan-out: drop stale parent gate/result fields from a previous generation.
        for _k in ("ended", "reason", "gate_pass", "self_score", "self_loops", "reassemble_id", "swarm_skipped"):
            p.pop(_k, None)
        p["state"] = "swarming"
        for cid in children:
            d.jstatus(d.jobs[cid])
        d.jstatus(p)
        p.setdefault("history", []).append({"t": now, "event": "swarm-fanout", "children": children,
                                            "reassemble_id": rid, "generation": gen})
        dm.log(f"SWARM FANOUT {p['id']} -> {len(children)} child job(s) ({', '.join(children)}); "
               f"parent=swarming (fan-out #{gen})")
    except Exception as e:
        for cid in registered:
            d.jobs.pop(cid, None)
        for _cid, cd in made:
            if cd.exists():
                _archive_folder(dm, p, cd)
        for srcf, dstf in moved_proof:
            try:
                if dstf.exists() and not srcf.exists():
                    dstf.rename(srcf)
            except Exception:
                pass
        if old_swarm is not None:
            p["swarm"] = old_swarm
        else:
            p.pop("swarm", None)
        for _k in ("swarm_fanout_count", "swarm_started", "ended", "reason", "gate_pass", "self_score",
                   "self_loops", "reassemble_id", "swarm_skipped"):
            if _k in saved_fields:
                p[_k] = saved_fields[_k]
            else:
                p.pop(_k, None)
        p["swarm_checked"] = False
        return _reject(d, p, c, dm, f"swarm fan-out register failed, rolled back: {e!r}")


def _create_reassemble(d, p, c, dm):
    sw = p["swarm"]
    re_ = sw.get("reassemble") or {}
    rid = sw.get("reassemble_id") or _reassemble_id(p["id"], sw.get("generation") or 1)
    rdiff = re_.get("difficulty") or "hard"
    rkind = re_.get("kind") or "coding"
    rtitle = _one_line(re_.get("title")) or "Reassemble " + p.get("title", p["id"])
    body = (re_.get("brief_text") or "").strip()
    # Shared R2-U detector incl. parent inheritance, plan-level unreal and explicit reassemble.unreal; the
    # reassemble job is a child of the parent.
    re_entry = {"kind": rkind, "title": rtitle, "difficulty": rdiff, "brief": body}
    if isinstance(re_.get("unreal"), bool):
        re_entry["unreal"] = re_["unreal"]
    unreal = bool(is_unreal(re_entry, plan_unreal=bool(sw.get("plan_unreal")), parent=p, dm=dm))
    checks = re_.get("checks") or []
    now = _now()
    headers = [f"difficulty: {rdiff}", f"kind: {rkind}", f"title: {rtitle}",
               f"notify: {'yes' if p.get('notify', True) else 'no'}"]
    if unreal:
        headers.append("unreal: yes")
    note = ("## Swarm reassemble\n\n"
            f"- parent job: {p['id']}\n"
            f"- children completed: {', '.join(sw.get('children') or [])}\n"
            "- every sub-job passed its gate. Assemble/verify the combined result, then complete the parent "
            "completion contract below.\n"
            "- required checks:\n" + "\n".join(f"  - [ ] {x}" for x in checks) + "\n")
    base_re = "\n".join(headers) + "\n\n" + body + "\n\n" + note
    j = dm.make_job(rid, "swarm-reassemble", base_re, c, parent=p)
    unreal = bool(unreal or j.get("unreal"))
    j.update({"swarm_parent": p["id"], "swarm_role": "reassemble", "game": p.get("game"), "priority": p.get("priority", "normal"),
              "unreal": unreal, "is_build": is_build_kind(rkind)})
    if unreal and not j.get("unreal_marker"):
        j["unreal_marker"] = "swarm reassemble unreal label"
    hint = rkind if rkind in getattr(dm, "DONE_KINDS", ()) else ""
    text = dm.inject_completion_contract(base_re, rid, hint)
    rd = dm.SHARED / rid
    rd.mkdir(parents=True, exist_ok=True)
    (rd / "brief.md").write_text(text, encoding="utf-8")
    d.jobs[rid] = j
    sw["reassemble_created"] = True
    sw["subjob_map"] = sw.get("subjob_map") or {}
    p.setdefault("history", []).append({"t": now, "event": "swarm-reassemble-created", "reassemble_id": rid})
    dm.log(f"SWARM REASSEMBLE {p['id']} -> queued {rid} (difficulty={rdiff}, kind={rkind}, unreal={unreal})")
    d.jstatus(j)
    d.jstatus(p)


def _mirror_proof(d, p, c, dm, r):
    """Copy the reassemble job's proof (result.md, done.json, gate.json, review.md) into the parent job folder
    with done.json.job_id rewritten to the parent id, so the parent root itself satisfies the hermes-done/1
    delivery contract (a parent job is still a job; Retard/QA can gate_check it directly)."""
    src = dm.SHARED / r["id"]
    dst = dm.SHARED / p["id"]
    if dst.resolve() == src.resolve():
        raise ValueError("invalid proof source")
    done = json.loads((src / "done.json").read_text(encoding="utf-8"))
    gate = json.loads((src / "gate.json").read_text(encoding="utf-8"))
    if done.get("job_id") != r["id"] or gate.get("job_id") != r["id"] or gate.get("pass") is not True:
        raise ValueError("invalid reassemble proof")
    if not dm.gate_check(src, c.get("review") or {}).get("pass"):
        raise ValueError("reassemble proof no longer passes")
    if done.get("kind") in dm.GAME_KINDS:
        for name in ("build", "qa", "upload", "upload.zip"):
            source = src / name
            if source.is_dir():
                if (dst / name).exists():
                    shutil.rmtree(dst / name)
                shutil.copytree(source, dst / name)
            elif source.is_file():
                shutil.copy2(source, dst / name)
    done.update(job_id=p["id"], swarm_reassemble_job=r["id"], swarm_children=p["swarm"]["children"])
    gate.update(job_id=p["id"])
    proof = {"done.json": json.dumps(done, indent=1), "gate.json": json.dumps(gate, indent=1)}
    for name in ("result.md", "review.md"):
        proof[name] = (src / name).read_text(encoding="utf-8")
    for name, body in proof.items():
        path = dst / name
        path.write_text(body, encoding="utf-8")
        if not body.strip() or path.read_text(encoding="utf-8") != body:
            raise IOError("invalid parent " + name)
    result = dm.gate_check(dst, c.get("review") or {})
    if not result.get("pass"):
        raise ValueError(result.get("missing"))


def _complete_parent(d, p, c, dm, r):
    now = time.time()
    sw = p.setdefault("swarm", {})
    try:
        _mirror_proof(d, p, c, dm, r)
    except Exception as exc:
        p["gate_pass"] = False
        p["reason"] = f"waiting for reassemble proof: {exc}"
        dm.log(f"SWARM PROOF-ERR {p['id']}: {exc!r}")
        d.jstatus(p)
        return
    sw["closed"] = True
    p["state"] = DONE_STATE
    p["ended"] = r.get("ended") or now
    p["reason"] = f"swarm complete: reassemble {r['id']} passed the done.json gate"
    p["gate_pass"] = True
    p["self_score"] = r.get("self_score")
    p["self_loops"] = r.get("self_loops")
    p["review_score"] = r.get("review_score")
    p["reassemble_id"] = r["id"]
    p.setdefault("history", []).append({"t": now, "event": "swarm-complete", "reassemble": r["id"],
                                        "self_score": p.get("self_score"), "self_loops": p.get("self_loops")})
    dm.log(f"SWARM COMPLETE {p['id']}: reassemble {r['id']} gate PASS (self-score {p.get('self_score')}/10, "
           f"{p.get('self_loops')} loops) -> ready-for-qa")
    try:
        dm.slack(c, f"[device-router] SWARM COMPLETE {p.get('title')}: reassemble gate passed - ready for Retard QA", p)
    except Exception:
        pass
    d.jstatus(p)


def _fail_parent(d, p, c, dm, reason):
    now = time.time()
    sw = p.setdefault("swarm", {})
    sw["closed"] = True
    p["state"] = "needs-retard"
    p["reason"] = ("swarm failed: " + str(reason))[:600]
    p["ended"] = now
    p.setdefault("history", []).append({"t": now, "event": "swarm-failed", "reason": p["reason"]})
    dm.log(f"SWARM FAILED {p['id']}: {p['reason']} -> needs-retard")
    targets = list(sw.get("children") or [])
    if sw.get("reassemble_id"):
        targets.append(sw["reassemble_id"])
    for tid in targets:
        ch = d.jobs.get(tid)
        if not ch or ch.get("state") in (DONE_STATE,) + FAIL_STATES:
            continue
        why = f"swarm parent {p['id']} needs-retard: {p['reason']}"[:400]
        if ch.get("state") == "publish-unknown":
            ch["cancel_requested"] = why
            d.jstatus(ch)
        elif ch.get("state") in ("queued", "running"):
            try:
                d.cancel_job(c, ch, "cancelled", why, notify=False)
            except Exception as e:  # pragma: no cover - defensive
                dm.log(f"SWARM CANCEL-ERR {tid}: {e!r}")
        elif ch.get("state") in ("waiting-deps", "needs-review"):
            # no live process to kill (waiting on deps / worker finished, gate review pending): mark cancelled
            ch["state"] = "cancelled"
            ch["reason"] = why
            ch["ended"] = now
            ch.setdefault("history", []).append({"t": now, "event": "cancelled", "reason": why})
            d.jstatus(ch)
    d.save()
    try:
        dm.notify_thread(c, f"[device-router] SWARM FAILED {p.get('title', p['id'])}: {p['reason']}", p)
    except Exception:
        pass
    d.jstatus(p)


def _advance(d, p, c, dm):
    sw = p.get("swarm") or {}
    if sw.get("closed"):
        return
    kids = sw.get("children") or []
    now = time.time()
    for cid in kids:
        ch = d.jobs.get(cid)
        if not ch:
            return _fail_parent(d, p, c, dm, f"child job {cid} missing")
        if ch.get("state") in FAIL_STATES:
            return _fail_parent(d, p, c, dm, f"sub-job {cid} {ch.get('state')}: {ch.get('reason') or ''}")
    rid = sw.get("reassemble_id")
    r = d.jobs.get(rid) if rid else None
    if r is not None and r.get("state") in FAIL_STATES:
        return _fail_parent(d, p, c, dm, f"reassemble job {rid} {r.get('state')}: {r.get('reason') or ''}")
    if sw.get("reassemble_created") and r is None:
        return _fail_parent(d, p, c, dm, f"reassemble job {rid} missing from dispatcher state")
    # unblock children whose dependencies all passed their gate
    for cid in kids:
        ch = d.jobs[cid]
        if ch.get("state") != "waiting-deps":
            continue
        deps = ch.get("depends_on") or []
        unmet = [x for x in deps if not (d.jobs.get(x) and d.jobs[x].get("state") == DONE_STATE)]
        if not unmet:
            ch["state"] = "queued"
            ch.pop("hold_reason", None)
            ch["history"].append({"t": now, "event": "deps-ready", "depends_on": list(deps)})
            dm.log(f"SWARM DEPS-READY {cid}: all {len(deps)} dependency job(s) passed the gate -> queued")
            d.jstatus(ch)
    all_done = bool(kids) and all((d.jobs.get(cid) or {}).get("state") == DONE_STATE for cid in kids)
    if all_done and not sw.get("reassemble_created"):
        _create_reassemble(d, p, c, dm)
        return
    if all_done or sw.get("reassemble_created"):
        if r is not None and r.get("state") == DONE_STATE and sw.get("reassemble_created"):
            _complete_parent(d, p, c, dm, r)


def tick(d, c, dm=None):
    """Dispatcher hook (called from D.swarm_tick before schedule). Validates swarm.json on queued parents,
    fans out children, advances dependencies/reassemble/failure. No plan -> no-op."""
    dm = dm or _default_dm()
    c = c or {}
    if c.get("swarm_enabled", True):
        for p in list(d.jobs.values()):
            if p.get("state") != "queued" or p.get("swarm_role"):
                continue
            sw = p.get("swarm")
            # Ignore a queued parent whose plan was already checked/ignored, EXCEPT a parent whose previous swarm
            # was closed and has been requeued (quality gate fix loop): it gets a fresh fan-out generation.
            if p.get("swarm_checked") and not (isinstance(sw, dict) and sw.get("closed")):
                continue
            pdir = dm.SHARED / p["id"]
            pfile = pdir / "swarm.json"
            if not pfile.is_file():
                if p.get("verified_plan_digest"):
                    _reject(d, p, c, dm, "verified swarm.json disappeared")
                continue
            p["swarm_checked"] = True
            try:
                _start_swarm(d, p, c, dm, pdir, pfile)
            except Exception as e:
                # Never fall through to schedule(): that would run a parent with an unused plan as a single job.
                _reject(d, p, c, dm, f"swarm fan-out error: {e!r}")
    for p in list(d.jobs.values()):
        if p.get("state") == "swarming":
            _advance(d, p, c, dm)
