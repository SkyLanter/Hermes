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
      A child writes declared outputs under work/ and the worker publishes a verified snapshot. A child counts as passed only when every declared output exists in that shared folder on the dispatcher
      machine. A git output "branch:<name>" is delivered as the bundle file out/_branches/<name>.bundle.
  devices: the folder has the same absolute path on every machine, but each machine has its own disk and Syncthing
      mirrors it with a delay nobody controls. So after a child finishes on a laptop the dispatcher copies its
      declared outputs back over scp (pull_child_outputs), and before a swarm job starts on a laptop it copies the
      inputs there (push_inputs). Both copies are verified (paths + sizes); Syncthing timing is never relied on.
  inputs: dependent children and the reassemble job get explicit absolute input paths (the dependency's shared
      output folder + declared outputs) appended to their brief before the brief is pushed.

All paths are passed in (no module-level constants) so tests can run against temp folders.
"""
import hashlib
import json
import tempfile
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


SKIP_DIRS = (".git", "node_modules")


def _copy_out(src, dst):
    src, dst = Path(src), Path(dst)
    if src.is_dir():
        shutil.copytree(src, dst, dirs_exist_ok=True, ignore=shutil.ignore_patterns(*SKIP_DIRS))
    else:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)


def child_meta(j, shared, inputs=None):
    """Sidecar pushed next to a swarm job's brief (worker moves it to <job>/swarm_child.json).

    Sub-jobs carry their out_dir + declared outputs; every swarm job carries "inputs": the accepted receipt of each
    input folder, which the worker re-verifies on its own disk immediately before starting the job. A reassemble
    job has inputs only (no out_dir)."""
    meta = {"schema": META_SCHEMA, "parent_id": str(j.get("swarm_parent") or ""), "child_id": str(j.get("id") or ""),
            "subjob": str(j.get("swarm_sub") or ""), "inputs": list(inputs or [])}
    if j.get("swarm_role") != "reassemble":
        meta["outputs"] = list(j.get("outputs") or [])
        meta["out_dir"] = str(child_out_dir(shared, j.get("swarm_parent"), j.get("id")))
    return meta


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
                     "Write outputs under work/ using the declared relative paths. Published destinations:",
                     str(od), "",
                     "Your outputs:"] + _abs_lines(od, outs) + [
                     "",
                     "Only files from this attempt are accepted. The worker copies "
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


def fingerprint(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return [path.stat().st_size, digest.hexdigest()]


def pull_plan(dst, dev, tr, expected, timeout):
    if not expected:
        return False
    with tempfile.TemporaryDirectory(dir=dst.parent) as tmp:
        stage = Path(tmp) / dst.name
        if not tr.copy_file(dev, _posix(dst), stage, timeout(expected[0])) or fingerprint(stage) != expected:
            return False
        os.replace(stage, dst)
        return True


def inventory(root):
    return {f.relative_to(root).as_posix(): fingerprint(f)
            for f in Path(root).rglob("*") if f.is_file()}


def receipt_of(root):
    """{count, bytes, sha256} of a tree: the same summary the worker reports as output_receipt. Raises OSError when
    a member cannot be read (callers fail closed)."""
    files = inventory(root)
    encoded = json.dumps(files, sort_keys=True, separators=(",", ":")).encode("ascii")
    return {"count": len(files), "bytes": sum(v[0] for v in files.values()),
            "sha256": hashlib.sha256(encoded).hexdigest()}


def same_tree(a, b):
    return (isinstance(a, dict) and isinstance(b, dict)
            and all(a.get(k) == b.get(k) for k in ("count", "bytes", "sha256")))


def verified(root, receipt):
    """True when root holds exactly the attested tree. A member that disappears or cannot be opened while it is being
    hashed raises OSError (callers handle it at the collection / launch boundary)."""
    if not Path(root).is_dir():
        return False
    return same_tree(receipt_of(root), receipt)


def pull_child_outputs(shared, j, dev, tr, manifest, timeout, retries=1, log=lambda m: None, receipt=None):
    """Promote only the exact tree attested by this attempt's worker."""
    od = child_out_dir(shared, j.get("swarm_parent"), j["id"])
    failure = {"ok": False, "files": 0, "why": "missing or incomplete attempt output receipt"}
    if not receipt or receipt.get("error") or not j.get("key") or receipt.get("key") != j["key"]:
        return failure
    od.parent.mkdir(parents=True, exist_ok=True)
    for attempt in range(int(retries) + 1):
        try:
            with tempfile.TemporaryDirectory(dir=od.parent) as tmp:
                stage = Path(tmp) / OUT
                if receipt["count"]:
                    if not tr.copy_tree(dev, _posix(od), stage, timeout(receipt["bytes"])):
                        continue
                else:
                    stage.mkdir()
                if verified(stage, receipt):
                    _rm(od)
                    os.replace(stage, od)
                    return {"ok": True, "files": receipt["count"], "why": ""}
        except OSError as exc:
            log(f"SWARM-PULL-INCOMPLETE {j['id']} attempt {attempt + 1}: {exc}")
    return failure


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


def collect_child_outputs(shared, jobs_local, j, receipt=None):
    """Accept a verified worker delivery or stage from the keyed local attempt."""
    od = child_out_dir(shared, j.get("swarm_parent"), j["id"])
    outs = j.get("outputs") or []
    found, copied, accepted = [], [], None
    if receipt and j.get("key") and receipt.get("key") == j["key"] and verified(od, receipt):
        found = [o for o in outs if out_rel(o) and out_exists(od / out_rel(o))]
        accepted = {k: receipt[k] for k in ("count", "bytes", "sha256")}
    elif jobs_local and j.get("key") and receipt is None:
        base = Path(jobs_local) / j["key"]
        od.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=od.parent) as tmp:
            stage = Path(tmp) / OUT
            stage.mkdir()
            for o in outs:
                rel = out_rel(o)
                if not rel:
                    continue
                for src in (base / "work" / rel, base / rel):
                    if out_exists(src):
                        dst = stage / rel
                        _copy_out(src, dst)
                        if src.is_file():
                            ok = fingerprint(src) == fingerprint(dst)
                        else:
                            ok = inventory(dst) == {k: v for k, v in inventory(src).items()
                                                    if not set(SKIP_DIRS).intersection(k.split("/"))}
                        if not ok:
                            raise IOError("attempt output copy mismatch")
                        found.append(o)
                        copied.append(o)
                        break
            accepted = receipt_of(stage)
            _rm(od)
            os.replace(stage, od)
    res = {"out_dir": str(od), "outputs": outs, "found": found,
           "missing": [o for o in outs if o not in found], "copied": copied}
    if accepted is not None:
        res["receipt"] = dict(accepted, key=j.get("key"))
    return res


# ---- accepted-output integrity (B7g) -------------------------------------------------------------------------------
# The shared out folder is mutable and Syncthing-mirrored: a delayed sync can restore an earlier attempt's file or add
# an obsolete member AFTER the dispatcher accepted the child. So on acceptance the dispatcher (1) persists the accepted
# receipt in j["swarm_outputs"]["receipt"] and (2) keeps a private snapshot keyed by the accepted attempt
# (<vault>/<child id>/<attempt key>/out, a path no earlier attempt ever wrote). Before any dependent / reassemble job
# is launched, verify_inputs() re-hashes each input folder against its accepted receipt and restores it from the
# snapshot when it drifted; the receipts also travel in the job's sidecar so the worker re-verifies them on its own
# disk (after the push to a laptop) immediately before the job starts.
def _vault_path(vault, cid, key):
    def clean(x):
        return re.sub(r"[^A-Za-z0-9._-]", "_", str(x))
    return Path(vault) / clean(cid) / clean(key) / OUT


def _install(src, dst, receipt):
    """Copy src to dst through a sibling staging folder; dst is replaced only by a verified copy."""
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dst.parent) as tmp:
        stage = Path(tmp) / dst.name
        shutil.copytree(src, stage)
        if not verified(stage, receipt):
            raise IOError(f"copy of {src} does not match the accepted receipt")
        _rm(dst)
        os.replace(stage, dst)


def preserve_accepted(shared, j, oinfo, vault):
    """Snapshot an accepted child's out folder into the vault (verified against the accepted receipt). Raises OSError
    on any failure; the caller must not accept the child without its snapshot."""
    rec = oinfo.get("receipt")
    if not rec:
        raise IOError("accepted outputs have no receipt")
    od = child_out_dir(shared, j.get("swarm_parent"), j["id"])
    snap = _vault_path(vault, j["id"], rec.get("key") or j.get("key"))
    _install(od, snap, rec)
    oinfo["snapshot"] = str(snap)
    return str(snap)


def verify_inputs(shared, jobs, j, vault=None, log=lambda m: None):
    """Re-verify every input folder of a swarm job against its accepted receipt right before launch.

    Returns (ok, why, inputs) where inputs = [{"child_id", "dir", "receipt"}] for the worker sidecar. A folder that
    drifted is restored from its accepted snapshot when a vault is given; otherwise (or when the snapshot is also
    bad) the launch fails closed. Never raises: OSError while hashing/restoring -> (False, why, [])."""
    out = []
    try:
        for cid in input_ids(jobs, j):
            cj = jobs.get(cid) or {}
            rec = (cj.get("swarm_outputs") or {}).get("receipt")
            if cid == j.get("id") and not rec:
                continue  # a sub-job's own folder before any accepted attempt: nothing to protect yet
            if not rec:
                return False, f"input {cid} has no accepted output receipt", []
            od = child_out_dir(shared, j.get("swarm_parent"), cid)
            if not verified(od, rec):
                snap = (cj.get("swarm_outputs") or {}).get("snapshot")
                if not vault or not snap or not verified(Path(snap), rec):
                    return False, f"input {cid} at {od} no longer matches its accepted outputs", []
                _install(snap, od, rec)
                log(f"SWARM-INPUT-RESTORED {j.get('id')}: {cid} drifted after acceptance; restored from {snap}")
            out.append({"child_id": cid, "dir": str(od),
                        "receipt": {k: rec[k] for k in ("count", "bytes", "sha256")}})
    except OSError as exc:
        return False, f"input verification failed: {exc}", []
    return True, "", out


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
