"""B7a: swarm fan-out / fan-in for the device-router dispatcher (TEST copy, hermes-tuning).

A parent job may carry a swarm plan in its job folder: <SHARED>/<parent_id>/swarm.json, written by
Hermes's planner (B7c). Schema "hermes-swarm/1":

  {
    "schema": "hermes-swarm/1",
    "parent_id": "<parent job id>",
    "unreal": false,                                  # optional: true labels every child + reassemble Unreal
    "subjobs": [
      {"id": "alpha",                                 # unique, [A-Za-z0-9][A-Za-z0-9_.-]{0,40}
       "title": "Alpha part",
       "difficulty": "easy" | "hard",
       "kind": "coding",                              # any dispatcher kind (coding/writing/research/game-build...)
       "brief": "text..." | {"file": "subjobs/alpha.md"},   # file = relative path inside the parent job folder
       "outputs": ["src/a.py", "branch:feat-alpha"],  # relative paths and/or branch:<name>; must not overlap
       "depends_on": ["beta"],                        # sub-job ids; a child runs only after they pass the gate
       "unreal": false,                               # optional label (or "unreal" in kind/title) for the router
       "device": "nuc" | "scar" | "acer"},            # optional hint; hard/Unreal -> acer is rejected
      ...
    ],
    "reassemble": {"brief": "...", "checks": ["..."], "kind": "coding", "difficulty": "hard"}
  }

Rules enforced here (validate_plan):
  * schema + parent_id match, unique sub-job ids, 1..max_subjobs sub-jobs, difficulty easy|hard, kind present,
    brief text or an existing relative file inside the parent job folder, outputs non-empty and non-overlapping.
  * outputs overlap = same path, one path is a parent folder of another, or the same branch:<name> twice
    (branch and path namespaces are separate). Absolute paths and ".." are rejected.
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
     mandatory hermes-done/1 contract. Children without unmet depends_on start queued; the rest wait as
     "waiting-deps" and become queued when every dependency child is "ready-for-qa" (its done.json gate passed).
  2. Children are ordinary jobs: the existing scheduler launches them in parallel into every free device slot,
     routes them with route(), collects them, and runs the existing done.json gate on each.
  3. When every child passed its gate, a reassemble job <parent>__reassemble (difficulty/kind/brief/checks from
     plan.reassemble) is queued. Only when the reassemble job passes its own done.json gate does the parent
     become "ready-for-qa" (gate fields copied from the reassemble job).
  4. Any child or the reassemble job ending in failed/dropped/needs-retard/cancelled/superseded -> the parent
     becomes "needs-retard" with the child's id and reason; remaining queued/running siblings are cancelled.

No plan -> swarm.tick is a no-op and single-job behaviour is unchanged. Config keys (DEFAULT_CFG):
swarm_enabled (true), max_subjobs (8), swarm_min_split (2).
"""
import json
import re
import sys
import time
from pathlib import Path

SCHEMA = "hermes-swarm/1"
DONE_STATE = "ready-for-qa"
FAIL_STATES = ("failed", "dropped", "needs-retard", "cancelled", "superseded")
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,40}$")
# Strict key sets (same idea as B7c's swarm-plan-lint: catch typos like "depend_on" that would otherwise be
# silently ignored and run a dependent sub-job too early). The B7a extras are optional and documented:
#   root: "unreal" (whole plan is Unreal); subjob: device hints + unreal; reassemble: kind/difficulty/unreal/device hints.
ROOT_KEYS = ("schema", "parent_id", "subjobs", "reassemble", "unreal")
SUBJOB_KEYS = ("id", "title", "difficulty", "kind", "brief", "outputs", "depends_on", "unreal",
               "device", "target", "machine", "target_device", "host")
REASSEMBLE_KEYS = ("brief", "checks", "kind", "difficulty", "unreal",
                   "device", "target", "machine", "target_device", "host")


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


def is_unreal(entry, plan_unreal=False):
    """Unreal label for the router: explicit "unreal": true, or "unreal" in kind/title, or plan-level unreal.
    The router rule itself (NUC first, then Scar, Acer only as last resort for non-hard Unreal; hard Unreal
    never on the Acer) lives in the dispatcher routing code (REWORK1 U); swarm only labels children and
    never places them itself."""
    if plan_unreal:
        return True
    if not isinstance(entry, dict):
        return False
    if _truthy(entry.get("unreal")):
        return True
    hay = (str(entry.get("kind") or "") + " " + str(entry.get("title") or "")).lower()
    return "unreal" in hay


def normalize_output(o):
    """-> ("branch", name) | ("path", relpath) | None. Outputs are relative paths or branch:<name>."""
    if not isinstance(o, str):
        return None
    s = o.strip().replace("\\", "/")
    if not s:
        return None
    low = s.lower()
    if low.startswith("branch:") or low.startswith("git:"):
        b = s.split(":", 1)[1].strip()
        if not b or b.startswith("/") or ".." in b.split("/") or any(ch.isspace() for ch in b):
            return None
        return ("branch", b.lower())
    if s.startswith("/") or re.match(r"^[A-Za-z]:", s):
        return None
    while s.startswith("./"):
        s = s[2:]
    s = re.sub(r"/+", "/", s).rstrip("/")
    if not s or s == "." or ".." in s.split("/"):
        return None
    return ("path", s.lower())


def outputs_overlap(a, b):
    """True when two normalized outputs collide. Branches collide only with the same branch name; paths
    collide when equal or when one is a parent folder of the other."""
    if a[0] != b[0]:
        return False
    if a[0] == "branch":
        return a[1] == b[1]
    x, y = a[1], b[1]
    return x == y or x.startswith(y + "/") or y.startswith(x + "/")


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


def validate_plan(plan, parent_id, c, job_dir=None):
    """Validate a hermes-swarm/1 plan. Returns (ok, errors, norm) where norm is the normalized plan used by
    fan-out (child ids, resolved brief text, dependency child ids, unreal labels, reassemble block)."""
    errors = []
    if not isinstance(plan, dict):
        return False, ["swarm.json must be a JSON object"], None
    if plan.get("schema") != SCHEMA:
        errors.append(f'schema must be "{SCHEMA}" (got {plan.get("schema")!r})')
    if str(plan.get("parent_id") or "") != str(parent_id):
        errors.append(f'parent_id {plan.get("parent_id")!r} does not match parent job {parent_id!r}')
    cfg = c or {}
    max_sub = int(cfg.get("max_subjobs", 8))
    for k in plan:
        if k not in ROOT_KEYS:
            errors.append(f"plan root: unknown key {k!r} (allowed: {', '.join(ROOT_KEYS)})")
    subs = plan.get("subjobs")
    if not isinstance(subs, list) or not subs:
        errors.append("subjobs must be a non-empty list")
        subs = []
    if len(subs) > max_sub:
        errors.append(f"too many subjobs: {len(subs)} > max_subjobs {max_sub}")
    plan_unreal = _truthy(plan.get("unreal"))
    known_devs = set((cfg.get("devices") or {}).keys())
    raw = []
    seen = []
    for i, s in enumerate(subs, 1):
        if not isinstance(s, dict):
            errors.append(f"subjob #{i} is not an object")
            continue
        sid = str(s.get("id") or "").strip()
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
        diff = str(s.get("difficulty") or "").strip().lower()
        if diff not in ("easy", "hard"):
            errors.append(f"subjob {tag}: difficulty must be easy or hard (got {s.get('difficulty')!r})")
        kind = str(s.get("kind") or "").strip().lower()
        if not kind:
            errors.append(f"subjob {tag}: missing kind")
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
                n = normalize_output(o)
                if n is None:
                    errors.append(f"subjob {tag}: invalid output {o!r} (relative path or branch:<name>)")
                elif n not in norm_outs:
                    norm_outs.append(n)
        unreal = is_unreal(s, plan_unreal)
        dev_hint = ""
        for k in ("device", "target", "machine", "target_device", "host"):
            if isinstance(s.get(k), str) and s.get(k).strip():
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
                    "depends_raw": dep_list, "unreal": unreal,
                    "device_hint": dev_hint, "type": str(s.get("type") or "").strip().lower()})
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
        rkind = str(re_.get("kind") or "coding").strip().lower() or "coding"
        rdiff = str(re_.get("difficulty") or "").strip().lower()
        if rdiff and rdiff not in ("easy", "hard"):
            errors.append("reassemble.difficulty must be easy or hard when set")
        runreal = bool(is_unreal(re_, plan_unreal))
        rhint = ""
        for k in ("device", "target", "machine", "target_device", "host"):
            if isinstance(re_.get(k), str) and re_.get(k).strip():
                rhint = re_.get(k).strip().lower()
                break
        if rhint == "acer" and (rdiff == "hard" or runreal):
            errors.append("reassemble: hard/Unreal reassemble cannot target acer")
        norm_re = {"brief_text": rb or "", "brief_ref": rref if isinstance(rref, str) else "",
                   "checks": list(checks), "kind": rkind, "difficulty": rdiff,
                   "unreal": runreal}
    if errors:
        return False, errors, None
    id_to_child = {r["id"]: f"{parent_id}__s{r['index']}" for r in raw if r["id"]}
    norm_subs = []
    for r in raw:
        x = dict(r)
        x["child_id"] = f"{parent_id}__s{r['index']}"
        x["depends_child"] = [id_to_child[d] for d in r["depends_raw"] if d in id_to_child]
        norm_subs.append(x)
    return True, [], {"plan_unreal": plan_unreal, "subjobs": norm_subs, "reassemble": norm_re}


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
    p.setdefault("history", []).append({"t": now, "event": "swarm-rejected", "reason": p["reason"]})
    dm.log(f"SWARM REJECTED {p['id']}: {p['reason']}")
    try:
        dm.notify_thread(c, f"[device-router] SWARM PLAN REJECTED {p.get('title', p['id'])}: {p['reason']}", p)
    except Exception:
        pass
    d.jstatus(p)


def _make_child(d, c, dm, p, r, cid):
    diff, kind, title = r["difficulty"], r["kind"], _one_line(r["title"]) or r["id"]
    headers = [f"difficulty: {diff}", f"kind: {kind}", f"title: {title}",
               f"notify: {'yes' if p.get('notify', True) else 'no'}"]
    if r.get("type") in getattr(dm, "JOB_TYPES", ()):
        headers.append(f"type: {r['type']}")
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
    j = dm.make_job(cid, "swarm-" + (r["id"] or "sub"), base, c)
    j.update({"title": title, "difficulty": diff, "kind": kind,
              "swarm_parent": p["id"], "swarm_role": "subjob", "swarm_sub": r["id"],
              "outputs": list(outs), "depends_on": list(r.get("depends_child") or []),
              "unreal": bool(r.get("unreal")), "priority": p.get("priority", "normal"),
              "queued_at": time.time() + r["index"] * 0.000001,
              # A swarm sub-job is a partial task with its own disjoint outputs, not a whole game build/packaging
              # pass: the per-game / global build caps would otherwise serialise sibling sub-jobs of one game
              # (B7c's game-polish example). The reassemble job stays a normal job, so the build caps still
              # apply to the merged result. RAM gates, max_jobs and provider routing are unchanged.
              "is_build": False})
    if r.get("unreal") and "unreal" not in kind:
        # keep the label visible to the router in the job dict (kind header keeps the planner's kind)
        j["unreal"] = True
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
    cd.mkdir(parents=True, exist_ok=True)
    (cd / "brief.md").write_text(text, encoding="utf-8")
    return j


def _start_swarm(d, p, c, dm, pdir, pfile):
    try:
        plan = json.loads(pfile.read_text(encoding="utf-8-sig"))
    except Exception as e:
        return _reject(d, p, c, dm, f"swarm.json is not valid JSON: {e}")
    ok, errors, norm = validate_plan(plan, p["id"], c, job_dir=pdir)
    if not ok:
        return _reject(d, p, c, dm, "invalid swarm plan: " + "; ".join(errors))
    n = len(norm["subjobs"])
    min_split = int(c.get("swarm_min_split", 2))
    if n < min_split:
        p["swarm_skipped"] = f"plan has {n} sub-job(s) < swarm_min_split {min_split}; running parent as one job"
        dm.log(f"SWARM SKIP {p['id']}: {p['swarm_skipped']}")
        d.jstatus(p)
        return
    now = time.time()
    p["state"] = "swarming"
    p["swarm_started"] = now
    children = []
    for r in norm["subjobs"]:
        cid = r["child_id"]
        j = _make_child(d, c, dm, p, r, cid)
        d.jobs[cid] = j
        children.append(cid)
        d.jstatus(j)
    rid = f"{p['id']}__reassemble"
    p["swarm"] = {"children": children, "reassemble_id": rid, "reassemble_created": False,
                  "plan_path": str(pfile), "reassemble": norm["reassemble"],
                  "plan_unreal": bool(norm["plan_unreal"]),
                  "subjob_map": {r["id"]: r["child_id"] for r in norm["subjobs"]},
                  "closed": False}
    p.setdefault("history", []).append({"t": now, "event": "swarm-fanout", "children": children,
                                        "reassemble_id": rid})
    dm.log(f"SWARM FANOUT {p['id']} -> {len(children)} child job(s) ({', '.join(children)}); parent=swarming")
    d.jstatus(p)


def _create_reassemble(d, p, c, dm):
    sw = p.get("swarm") or {}
    re_ = sw.get("reassemble") or {}
    kids = sw.get("children") or []
    rid = sw.get("reassemble_id") or (p["id"] + "__reassemble")
    kind = str(re_.get("kind") or "coding").strip().lower() or "coding"
    diff = str(re_.get("difficulty") or p.get("difficulty") or "hard").strip().lower()
    if diff not in ("easy", "hard"):
        diff = "hard"
    title = _one_line(f"Reassemble {p.get('title', p['id'])}")
    headers = [f"difficulty: {diff}", f"kind: {kind}", f"title: {title}",
               f"notify: {'yes' if p.get('notify', True) else 'no'}"]
    body = (re_.get("brief_text") or "").strip()
    checks = re_.get("checks") or []
    lines = [f"## Swarm reassemble ({p['id']})", "",
             f"All {len(kids)} sub-jobs passed their done.json gate. Merge their branches / collect their files "
             "(each sub-job wrote only its own outputs), run every check below, then run your own self-review "
             "(5+ loops) and write result.md + done.json.", ""]
    if body:
        lines += [body, ""]
    if checks:
        lines += ["## Reassembly checks (all must pass before done.json)"] + [f"- [ ] {x}" for x in checks] + [""]
    lines.append("## Sub-jobs")
    for cid in kids:
        ch = d.jobs.get(cid) or {}
        outs = ch.get("outputs") or []
        lines.append(f"- `{cid}` ({ch.get('swarm_sub', '')}): {_one_line(ch.get('title', ''))} — outputs: "
                     f"{', '.join(outs)}; job folder: {dm.SHARED / cid}")
    text0 = "\n".join(headers) + "\n\n" + "\n".join(lines) + "\n"
    hint = kind if kind in getattr(dm, "DONE_KINDS", ()) else "coding"
    text = dm.inject_completion_contract(text0, rid, hint)
    j = dm.make_job(rid, "swarm-reassemble", text, c)
    p_unreal = is_unreal({"kind": p.get("kind"), "title": p.get("title")})
    unreal = bool(re_.get("unreal")) or bool(sw.get("plan_unreal")) or p_unreal
    j.update({"title": title, "difficulty": diff, "kind": kind, "swarm_parent": p["id"],
              "swarm_role": "reassemble", "unreal": unreal, "depends_on": list(kids), "queued_at": time.time()})
    j["game"] = p.get("game") or j.get("game", "")
    rd = dm.SHARED / rid
    rd.mkdir(parents=True, exist_ok=True)
    (rd / "brief.md").write_text(text, encoding="utf-8")
    d.jobs[rid] = j
    sw["reassemble_created"] = True
    p.setdefault("history", []).append({"t": time.time(), "event": "swarm-reassemble", "reassemble": rid})
    dm.log(f"SWARM REASSEMBLE {p['id']}: all {len(kids)} sub-jobs passed their gate -> queued {rid}")
    d.jstatus(j)


def _mirror_proof(d, p, c, dm, r):
    """Copy the reassemble job's proof (result.md, done.json, gate.json, review.md) into the parent job folder
    with done.json.job_id rewritten to the parent id, so the parent root itself satisfies the hermes-done/1
    delivery contract (a parent job is still a job; Retard/QA can gate_check it directly)."""
    src = dm.SHARED / r["id"]
    dst = dm.SHARED / p["id"]
    try:
        if dst.resolve() == src.resolve():
            return
        dst.mkdir(parents=True, exist_ok=True)
        for name in ("result.md", "gate.json", "review.md"):
            f = src / name
            if f.is_file():
                (dst / name).write_text(f.read_text(encoding="utf-8", errors="replace"), encoding="utf-8")
        dj = src / "done.json"
        if dj.is_file():
            done = json.loads(dj.read_text(encoding="utf-8", errors="replace"))
            if isinstance(done, dict):
                done["job_id"] = p["id"]
                done["swarm_reassemble_job"] = r["id"]
                done["swarm_children"] = list((p.get("swarm") or {}).get("children") or [])
                (dst / "done.json").write_text(json.dumps(done, indent=1), encoding="utf-8")
        dm.log(f"SWARM PROOF {p['id']}: copied result.md/done.json (job_id={p['id']}) from reassemble {r['id']}")
    except Exception as e:  # pragma: no cover - defensive
        dm.log(f"SWARM PROOF-ERR {p['id']}: {e!r}")


def _complete_parent(d, p, c, dm, r):
    now = time.time()
    sw = p.setdefault("swarm", {})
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
    _mirror_proof(d, p, c, dm, r)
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
        if ch.get("state") in ("queued", "running"):
            try:
                d.cancel_job(c, ch, "cancelled", why, notify=False)
            except Exception as e:  # pragma: no cover - defensive
                dm.log(f"SWARM CANCEL-ERR {tid}: {e!r}")
        elif ch.get("state") == "waiting-deps":
            ch["state"] = "cancelled"
            ch["reason"] = why
            ch["ended"] = now
            ch.setdefault("history", []).append({"t": now, "event": "cancelled", "reason": why})
            d.jstatus(ch)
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
            if p.get("state") != "queued" or p.get("swarm_role") or p.get("swarm_checked"):
                continue
            pdir = dm.SHARED / p["id"]
            pfile = pdir / "swarm.json"
            if not pfile.is_file():
                continue
            p["swarm_checked"] = True
            _start_swarm(d, p, c, dm, pdir, pfile)
    for p in list(d.jobs.values()):
        if p.get("state") == "swarming":
            _advance(d, p, c, dm)
