#!/usr/bin/env python
"""B7y swarm I/O helpers for the test dispatcher (planner handoff + cross-device child outputs).

New file (r2-B7y). swarm.py is owned by r2-B7x and is not edited; dispatcher.py calls these helpers from its
swarm hooks (launch / collect / review). worker.py carries its own small copies of the same rules because the
live worker is deployed as a single file (proposed-live/worker-reconciled.py).

Protocol (schema notes for the swarm-planner skill):
  planner parent: writes swarm.json in its job folder (job root, next to brief.md) and finishes with outcome
      'swarm-planned' (done.json "status"/"outcome": "swarm-planned"; no gate, no retry used). The worker copies
      the plan to <SHARED>/<parent_id>/swarm.json; the dispatcher validates and fans out (swarm.tick).
  child outputs: one absolute shared folder per child job:
      <SHARED>/<parent_id>/children/<child job id>/out/
      A child writes each declared output there (or in its work folder, same relative path - the worker copies it
      up). A child counts as passed only when every declared path output exists in that shared folder.
  inputs: dependent children and the reassemble job get explicit absolute input paths (the dependency's shared
      output folder + declared outputs) appended to their brief before the brief is pushed.

All paths are passed in (no module-level constants) so tests can run against temp folders.
"""
import os
import re
import shutil
import time
from pathlib import Path

CHILDREN = "children"
OUT = "out"
MARK_OUT = "## Shared output folder (absolute)"
MARK_IN = "## Inputs from dependencies (absolute paths)"
MARK_RE_IN = "## Shared inputs from all sub-jobs (absolute paths)"
META_SCHEMA = "hermes-swarm-child/1"
MAX_SECTION_BYTES = 6000


def is_path_output(o):
    """Declared output that is a file/folder path (git 'branch:<name>' outputs have no file to collect)."""
    return isinstance(o, str) and o.strip() != "" and not o.strip().lower().startswith("branch:")


def path_outputs(outputs):
    return [o.strip() for o in (outputs or []) if is_path_output(o)]


def safe_rel(o):
    """Normalise a declared relative output path; None when unsafe or unsupported for collection."""
    if not isinstance(o, str):
        return None
    s = o.strip().replace("\\", "/")
    while s.startswith("./"):
        s = s[2:]
    if not s or s.startswith("/") or re.match(r"^[A-Za-z]:", s):
        return None
    if any(ch in s for ch in "*?[]"):
        return None
    parts = [p for p in s.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        return None
    return "/".join(parts)


def child_out_dir(shared, parent_id, child_id):
    """The one absolute shared output folder of a child job: <SHARED>/<parent>/children/<child job id>/out."""
    return Path(shared) / str(parent_id) / CHILDREN / str(child_id) / OUT


def out_exists(p):
    """A declared output exists: a file, or a folder holding at least one file."""
    try:
        p = Path(p)
        if p.is_file():
            return True
        if p.is_dir():
            for q in p.rglob("*"):
                if q.is_file():
                    return True
    except OSError:
        pass
    return False


def _copy_out(src, dst):
    src, dst = Path(src), Path(dst)
    if src.is_dir():
        shutil.copytree(src, dst, dirs_exist_ok=True)
    else:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)


def child_meta(j, shared):
    """Sidecar pushed next to a child's brief (worker moves it to <job>/swarm_child.json)."""
    outs = list(j.get("outputs") or [])
    return {"schema": META_SCHEMA, "parent_id": str(j.get("swarm_parent") or ""), "child_id": str(j.get("id") or ""),
            "subjob": str(j.get("swarm_sub") or ""), "outputs": outs,
            "out_dir": str(child_out_dir(shared, j.get("swarm_parent"), j.get("id")))}


def _abs_lines(out_dir, outputs):
    lines = []
    for o in path_outputs(outputs):
        rel = safe_rel(o)
        lines.append("  - " + (str(out_dir / rel) if rel else str(o)))
    for o in outputs or []:
        if not is_path_output(o) and isinstance(o, str) and o.strip():
            lines.append("  - " + o.strip() + " (git branch; no file in the shared folder)")
    return lines


def _write_if_changed(p, text):
    tmp = p.with_name(p.name + ".swarmio.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, p)


def ensure_brief_paths(shared, jobs, j):
    """Append explicit absolute shared output/input paths to a swarm child's or reassemble job's brief.md.

    Idempotent (marker headings): a relaunched or gate-fix-loop job never gets the section twice.
    Returns {'out_dir': ...} for a subjob, {'inputs': [...]} for reassemble, or None when nothing to do.
    """
    role = j.get("swarm_role")
    if role not in ("subjob", "reassemble"):
        return None
    b = Path(shared) / j["id"] / "brief.md"
    if not b.is_file():
        return None
    try:
        text = b.read_text(encoding="utf-8")
    except OSError:
        return None
    add = []
    res = {}
    if role == "subjob":
        od = child_out_dir(shared, j.get("swarm_parent"), j["id"])
        j["swarm_out_dir"] = str(od)
        res["out_dir"] = str(od)
        outs = list(j.get("outputs") or [])
        if MARK_OUT not in text:
            block = [MARK_OUT, "",
                     "The device router collects your declared outputs across devices into this one shared folder.",
                     "Write each declared output here (absolute path; create the folders you need):",
                     str(od), "",
                     "Your outputs:"] + _abs_lines(od, outs) + [
                     "",
                     "You may also write them inside your work folder at the same relative paths; the worker copies "
                     "them to the shared folder. This job counts as passed only when every declared output exists in "
                     "the shared folder above."]
            if len("\n".join(block)) > MAX_SECTION_BYTES:
                block = [MARK_OUT, "", "Shared output folder (absolute): " + str(od), "Outputs:"] + _abs_lines(od, outs)
            add += [""] + block
        deps = [x for x in (j.get("depends_on") or []) if x in jobs]
        if deps and MARK_IN not in text:
            dl = [MARK_IN, "",
                  "Read these finished sub-job outputs from their shared folders (absolute paths; do not edit them):"]
            for dep in deps:
                dj = jobs.get(dep) or {}
                dd = child_out_dir(shared, j.get("swarm_parent"), dep)
                dl.append(f"- `{dep}` ({dj.get('swarm_sub', '')}) outputs:")
                dl += ["  - " + x.strip() for x in _abs_lines(dd, dj.get("outputs") or [])]
                dl.append("  (whole folder: " + str(dd) + ")")
            add += [""] + dl
    else:  # reassemble
        # swarm.tick stores the child job ids on the parent record (p["swarm"]["children"]); a reassemble job has
        # no depends_on of its own.
        pj = jobs.get(j.get("swarm_parent")) or {}
        kids = [x for x in ((pj.get("swarm") or {}).get("children") or (j.get("depends_on") or [])) if x in jobs]
        res["inputs"] = [str(child_out_dir(shared, j.get("swarm_parent"), cid)) for cid in kids]
        j["swarm_inputs"] = list(res["inputs"])
        if MARK_RE_IN not in text:
            rl = [MARK_RE_IN, "",
                  "Every sub-job's declared outputs were collected to these absolute shared folders (a child job "
                  "passes only when its declared outputs exist there). Merge from here:"]
            for cid in kids:
                cj = jobs.get(cid) or {}
                od = child_out_dir(shared, j.get("swarm_parent"), cid)
                rl.append(f"- `{cid}` ({cj.get('swarm_sub', '')}) - {cj.get('title', '')}:")
                for o in cj.get("outputs") or []:
                    rel = safe_rel(o) if is_path_output(o) else None
                    if rel:
                        rl.append("  - " + str(od / rel))
                    elif is_path_output(o):
                        rl.append("  - " + str(o))
                    elif isinstance(o, str) and o.strip():
                        rl.append("  - " + o.strip() + " (git branch; no file in the shared folder)")
                rl.append("  (whole folder: " + str(od) + ")")
            rl += ["",
                   "Verify every declared output exists in its shared folder before merging. The child job folders "
                   "(<SHARED>/<child job id>/) hold each child's own proof only; the merged work comes from the "
                   "shared folders above."]
            add += [""] + rl
    if not add:
        return res
    try:
        _write_if_changed(b, text.rstrip("\n") + "\n" + "\n".join(add) + "\n")
        j["swarm_brief_paths_at"] = time.time()
    except OSError:
        pass
    return res


def collect_child_outputs(shared, jobs_local, j):
    """Collect a finished child's declared path outputs into its shared output folder.

    Already-there outputs are kept; missing ones are copied from the delivered job folder (<SHARED>/<child id>/ and
    its work/ subfolder) or from this machine's jobs-local attempt folder. Returns a summary dict.
    """
    shared = Path(shared)
    od = child_out_dir(shared, j.get("swarm_parent"), j["id"])
    outs = path_outputs(j.get("outputs") or [])
    delivered = shared / j["id"]
    locals_ = []
    try:
        if jobs_local and j.get("key"):
            locals_.append(Path(jobs_local) / j["key"])
    except Exception:
        pass
    found, missing, copied = [], [], []
    for o in outs:
        rel = safe_rel(o)
        if not rel:
            missing.append(o)
            continue
        target = od / rel
        if out_exists(target):
            found.append(o)
            continue
        src = None
        for base in [delivered] + locals_:
            for cand in (base / rel, base / "work" / rel):
                try:
                    if cand.exists():
                        src = cand
                        break
                except OSError:
                    pass
            if src is not None:
                break
        if src is not None:
            try:
                od.mkdir(parents=True, exist_ok=True)
                _copy_out(src, target)
            except Exception:
                src = None
        if out_exists(target):
            found.append(o)
            if src is not None:
                copied.append(o)
        else:
            missing.append(o)
    return {"out_dir": str(od), "outputs": outs, "found": found, "missing": missing, "copied": copied}


def has_shared_plan(shared, job_id):
    return (Path(shared) / str(job_id) / "swarm.json").is_file()


def planner_outcome(done):
    """True when a planner parent's done.json marks the swarm-planned outcome (status or outcome field)."""
    if not isinstance(done, dict):
        return False
    for k in ("outcome", "status"):
        v = done.get(k)
        if isinstance(v, str) and v.strip().lower() == "swarm-planned":
            return True
    return False
