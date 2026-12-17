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
      up). A child counts as passed only when every declared output exists in that shared folder on the dispatcher
      machine. A git output "branch:<name>" is delivered as the bundle file out/_branches/<name>.bundle.
  devices: the folder has the same absolute path on every machine, but each machine has its own disk and Syncthing
      mirrors it with a delay nobody controls. So after a child finishes on a laptop the dispatcher copies its
      declared outputs back over scp (pull_child_outputs), and before a swarm job starts on a laptop it copies the
      inputs there (push_inputs). Both copies are verified (paths + sizes); Syncthing timing is never relied on.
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
    return isinstance(o, str) and o.strip() != "" and branch_name(o) is None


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


def branch_name(o):
    """'branch:<name>' (or the legacy 'git:<name>') -> '<name>', else None."""
    m = re.match(r"^\s*(?:branch|git):(.*)$", o, re.I) if isinstance(o, str) else None
    return m.group(1).strip() if m else None


def out_rel(o):
    """Relative path of a declared output inside the shared out folder (branch -> bundle file); None when unsafe."""
    b = branch_name(o)
    if b is None:
        return safe_rel(o)
    rel = safe_rel(b)
    return f"_branches/{rel}.bundle" if rel else None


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
    for o in outputs or []:
        rel = out_rel(o)
        line = "  - " + (str(out_dir / rel) if rel else str(o))
        b = branch_name(o)
        if rel and b:
            line += f" (git bundle of branch {b}; write: git bundle create <file> {b}; read: git fetch <file> {b})"
        lines.append(line)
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
                rl += _abs_lines(od, cj.get("outputs") or [])
                rl.append("  (whole folder: " + str(od) + ")")
            rl += ["",
                   "Verify every declared output exists in its shared folder before merging. The child job folders "
                   "(<SHARED>/<child job id>/) hold each child's own proof only; the merged work comes from the "
                   "shared folders above."]
            add += [""] + rl
    if not add:
        return res
    # A write error propagates: launch() must not start a swarm job whose brief lacks its input/output paths.
    _write_if_changed(b, text.rstrip("\n") + "\n" + "\n".join(add) + "\n")
    j["swarm_brief_paths_at"] = time.time()
    return res


# ---- verified copies between the dispatcher machine and a laptop ------------------------------------------------
def _posix(p):
    return str(p).replace("\\", "/")


def _rm(p):
    p = Path(p)
    if p.is_dir():
        shutil.rmtree(p, ignore_errors=True)
    elif p.exists():
        p.unlink()


def pull_child_outputs(shared, j, dev, tr, manifest, timeout, retries=1, log=lambda m: None):
    """Copy a finished child's declared outputs from the laptop that ran it into the shared out folder here.

    tr: dispatcher transport (manifest/copy_tree); manifest(path): local {rel: size}; timeout(bytes): seconds.
    Fresh copies replace older ones from an earlier attempt; outputs the laptop does not have are left alone.
    Returns {"ok": bool, "files": n, "why": str}; ok=False means a transfer problem, never "output missing"."""
    od = child_out_dir(shared, j.get("swarm_parent"), j["id"])
    rels = [r for r in (out_rel(o) for o in (j.get("outputs") or [])) if r]
    man = tr.manifest(dev, _posix(od), timeout(0))
    if man is None:
        return {"ok": False, "files": 0, "why": "remote listing of the child's out folder failed"}

    def under(f, rel):
        return f.lower() == rel.lower() or f.lower().startswith(rel.lower() + "/")

    want = {f: n for f, n in man.items() if ".sync-conflict-" not in f and any(under(f, r) for r in rels)}
    if not want:
        return {"ok": True, "files": 0, "why": "nothing on the device"}
    staging = od.parent / (OUT + ".part")
    od.mkdir(parents=True, exist_ok=True)
    try:
        for attempt in range(1, int(retries) + 2):
            _rm(staging)
            ok = tr.copy_tree(dev, _posix(od), staging, timeout(sum(man.values())))
            got = manifest(staging) if staging.is_dir() else {}
            if ok and all(got.get(f) == n for f, n in want.items()):
                for r in rels:
                    if any(under(f, r) for f in want):
                        _rm(od / r)
                for f in want:
                    (od / f).parent.mkdir(parents=True, exist_ok=True)
                    os.replace(staging / f, od / f)
                return {"ok": True, "files": len(want), "why": ""}
            log(f"SWARM-PULL-INCOMPLETE {j['id']} attempt {attempt}: expected {len(want)} file(s), got {len(got)}")
        return {"ok": False, "files": 0, "why": "copy from the device was incomplete"}
    finally:
        _rm(staging)


def input_ids(jobs, j):
    """Child job ids whose out folders this swarm job needs on its device: a sub-job's dependencies plus its own
    folder (so a fix loop on another device continues from the collected state), or every child for reassemble."""
    if j.get("swarm_role") == "subjob":
        return [x for x in (j.get("depends_on") or []) if x in jobs] + [j["id"]]
    if j.get("swarm_role") == "reassemble":
        pj = jobs.get(j.get("swarm_parent")) or {}
        return list((pj.get("swarm") or {}).get("children") or [])
    return []


def push_inputs(shared, jobs, j, dev, tr, manifest, timeout):
    """Copy every input folder of a swarm job to the same absolute path on the laptop. Returns (ok, why)."""
    for cid in input_ids(jobs, j):
        od = child_out_dir(shared, j.get("swarm_parent"), cid)
        man = manifest(od)
        if man and not tr.push_tree(dev, od, _posix(od), man, timeout(sum(man.values()))):
            return False, f"could not copy the files of {cid} to the device"
    return True, ""


def collect_child_outputs(shared, jobs_local, j):
    """Collect a finished child's declared outputs into its shared output folder.

    Already-there outputs are kept; missing ones are copied from the delivered job folder (<SHARED>/<child id>/ and
    its work/ subfolder) or from this machine's jobs-local attempt folder. Returns a summary dict.
    """
    shared = Path(shared)
    od = child_out_dir(shared, j.get("swarm_parent"), j["id"])
    outs = [o.strip() for o in (j.get("outputs") or []) if isinstance(o, str) and o.strip()]
    delivered = shared / j["id"]
    locals_ = []
    try:
        if jobs_local and j.get("key"):
            locals_.append(Path(jobs_local) / j["key"])
    except Exception:
        pass
    found, missing, copied = [], [], []
    for o in outs:
        rel = out_rel(o)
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
