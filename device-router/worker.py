# device-router/worker.py - device-router worker job lifecycle (PR #67 branch feat/worker-lifecycle-cleanup).
# Started as a copy of the repo-B7 tune/test-dispatcher/worker.py source, but it is NO LONGER byte-identical
# to it: this file carries lifecycle fixes (adoption-safe job objects, owner-scoped process sweep, per-brief
# launch retry/set-aside, state save ordering). Edit this file directly; do NOT regenerate it from repo-B7.
# Includes Scar admission, heartbeat fields, provider pins and swarm I/O.
# [R1-B] RECONCILED worker: ONE worker.py with B4/B4b/B5 hooks + C3 resolve_job_profile + C5 profile allowlist + B2 configurable tool paths.
# WORKER-STOP file pauses new starts; running ones finish.
r"""device-router worker (runs on NUC, Acer and Scar in the user's session).
Picks briefs dropped into C:\AI\device-router\inbox\<jobkey>.md, runs each as a one-shot headless Hermes job
(hermes -z) in C:\AI\jobs-local\<jobkey>\ and records state in C:\AI\device-router\state\<jobkey>.json.
The NUC dispatcher reads "python worker.py --report" over SSH (or locally) and collects results.
Config: C:\AI\device-router\worker.json  {"hermes_cmd": ["...hermes.exe"], "hermes_home": "C:\\hermes\\home", "job_profile": "hermes-slave"}
F3-3: every job runs in the profile named by "job_profile" (-p <profile>); a missing/empty/"default"
job_profile is refused (CONFIG-FAIL log, no new starts, inbox briefs stay queued - never a fallback to the
default profile = Retarded Hermes). Dry run: worker.py --print-cmd <brief.md> [--config worker.json].
Stop: create C:\AI\device-router\WORKER-STOP (no new jobs start; running ones finish).

Lifecycle (job end): each launched job process is put in a Windows Job Object WITHOUT kill-on-close, so a
running job tree survives a worker exit/restart and is adopted by the next worker. Descendants (node/python/
browser/bash) are grouped in the job object and killed explicitly with TerminateJobObject when the job ends,
even if the root exited first. The worker then records cleanup + ram_at_end in state/<key>.json; adopted jobs
from a previous worker get an owner-scoped sweep (only the recorded root's process tree or executables inside
the job folder, never a key substring or a bare argument mention, and never another running job's processes);
stale 'running' states whose process is gone are reconciled to 'lost' on startup; a failed launch returns
the brief to the inbox and counts attempts per key, setting the brief aside (not deleted) after a few
failures so one bad brief cannot block the queue; one failing job finalizer cannot kill the loop.

Heartbeat / stall guard: a running job gets a heartbeat file (C:\AI\jobs-local\<key>\heartbeat)
created at start and refreshed roughly every minute while the job is producing progress (new or
changed files in its job folder / work tree). A wedged or silent job stops refreshing it, so the
dispatcher's stall reaper can tell a slow-but-working job from a stuck one without ever killing a
healthy job. The report includes last_activity for the reaper.
"""
import hashlib
import tempfile
import ctypes, json, os, re, subprocess, sys, time, shutil, sqlite3, threading
from pathlib import Path
try:
    import psutil
except Exception:
    psutil = None

BASE = Path(r"C:\AI\device-router")
INBOX = BASE / "inbox"
STATE = BASE / "state"
WRITER = BASE / "writer"
JOBS = Path(r"C:\AI\jobs-local")
SHARED = Path(r"C:\AI\shared\jobs")
LOG = BASE / "worker.log"
CFG = BASE / "worker.json"
if os.name == "nt":
    for _d in (INBOX, STATE, JOBS, WRITER):
        _d.mkdir(parents=True, exist_ok=True)

HB_NAME = "heartbeat"
HB_SCAN_EVERY = 15.0
HB_RECENT_ON_ADOPT = 120.0
HEARTBEAT_ACTIVITY = {}
HEARTBEAT_SCAN_AT = {}


class MEMSTAT(ctypes.Structure):
    _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong), ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong), ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong), ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong), ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]


def ram_pct() -> float:
    """Real physical RAM used percent. Uses the Win32 API on Windows and /proc/meminfo elsewhere so
    the state/poll logic tests also run on non-Windows hosts (no ctypes.windll there)."""
    if os.name == "nt":
        m = MEMSTAT(); m.dwLength = ctypes.sizeof(MEMSTAT)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
        return round(100.0 * (1 - m.ullAvailPhys / m.ullTotalPhys), 1)
    try:
        vals = {}
        with open("/proc/meminfo", encoding="ascii", errors="replace") as f:
            for line in f:
                k, _, rest = line.partition(":")
                parts = rest.split()
                if parts:
                    vals[k.strip()] = float(parts[0])
        total = vals.get("MemTotal") or 0.0
        avail = vals.get("MemAvailable", vals.get("MemFree", 0.0))
        if total > 0:
            return round(100.0 * (1 - avail / total), 1)
    except Exception:
        pass
    return 0.0


def pid_alive(pid) -> bool:
    try:
        pid = int(pid or 0)
    except Exception:
        return False
    if not pid:
        return False
    h = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return False
    code = ctypes.c_ulong()
    ok = ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
    ctypes.windll.kernel32.CloseHandle(h)
    return bool(ok) and code.value == 259  # STILL_ACTIVE


def log(msg: str) -> None:
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")
    except Exception:
        pass


def load_json(p: Path, default):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return default


def save_json(p: Path, data) -> None:
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    os.replace(tmp, p)


# ---- job process containment: every job's child tree dies when the job ends ---------------------------
# [lifecycle] A Windows job object groups the launched hermes process and ALL its descendants
# (node, python, browser, bash ...) so the whole tree is killed explicitly at normal job end
# (TerminateJobObject in close_process_job). The job object is NOT created with
# JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE: a worker crash, restart or update closes the handle and would
# otherwise kill every running job tree before the next worker could adopt it.
CREATE_FLAGS = 0x08000000 | 0x00000200 | 0x01000000  # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP | CREATE_BREAKAWAY_FROM_JOB
BREAKAWAY_FLAG = 0x01000000
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
JOB_OBJECT_EXTENDED_LIMIT_INFO = 9
JOB_HANDLES: dict = {}  # key -> Windows job object handle


class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong),
                ("PerJobUserTimeLimit", ctypes.c_longlong),
                ("LimitFlags", ctypes.c_ulong),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", ctypes.c_ulong),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", ctypes.c_ulong),
                ("SchedulingClass", ctypes.c_ulong)]


class _IO_COUNTERS(ctypes.Structure):
    _fields_ = [(n, ctypes.c_ulonglong) for n in ("ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                                                   "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]


class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
                ("IoInfo", _IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t)]


def spawn_job_process(cmd, cwd, env, stdout=None, stderr=None):
    """Popen a job process, falling back without CREATE_BREAKAWAY_FROM_JOB when the worker itself runs
    inside a job that forbids breakaway (WinError 5 Access is denied), instead of failing every launch."""
    flags = CREATE_FLAGS if os.name == "nt" else 0
    try:
        return subprocess.Popen(cmd, cwd=cwd, env=env, stdout=stdout, stderr=stderr, stdin=subprocess.DEVNULL,
                                creationflags=flags)
    except PermissionError:
        retry_flags = (CREATE_FLAGS & ~BREAKAWAY_FLAG) if os.name == "nt" else 0
        return subprocess.Popen(cmd, cwd=cwd, env=env, stdout=stdout, stderr=stderr, stdin=subprocess.DEVNULL,
                                creationflags=retry_flags)


def create_process_job(pid) -> int:
    """Create a job object grouping process pid and its future children. Returns the handle (int) or 0.
    Deliberately does NOT set JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE: closing the handle when the worker
    exits must not kill the job tree, so the next worker can adopt it. Killing happens only through
    the explicit TerminateJobObject in close_process_job."""
    if os.name != "nt":
        return 0
    hjob = 0
    try:
        k32 = ctypes.windll.kernel32
        k32.CreateJobObjectW.restype = ctypes.c_void_p
        k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
        k32.SetInformationJobObject.restype = ctypes.c_int
        k32.SetInformationJobObject.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_ulong]
        k32.AssignProcessToJobObject.restype = ctypes.c_int
        k32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        k32.OpenProcess.restype = ctypes.c_void_p
        k32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        hjob = k32.CreateJobObjectW(None, None)
        if not hjob:
            return 0
        info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = 0  # no kill-on-close: job tree must survive worker exit
        if not k32.SetInformationJobObject(hjob, JOB_OBJECT_EXTENDED_LIMIT_INFO, ctypes.byref(info), ctypes.sizeof(info)):
            k32.CloseHandle(ctypes.c_void_p(hjob))
            return 0
        hproc = k32.OpenProcess(0x0100 | 0x0001, False, int(pid))  # PROCESS_SET_QUOTA | PROCESS_TERMINATE
        if not hproc:
            k32.CloseHandle(ctypes.c_void_p(hjob))
            return 0
        ok = k32.AssignProcessToJobObject(ctypes.c_void_p(hjob), hproc)
        k32.CloseHandle(hproc)
        if not ok:
            k32.CloseHandle(ctypes.c_void_p(hjob))
            return 0
        return int(hjob)
    except Exception:
        try:
            if hjob:
                ctypes.windll.kernel32.CloseHandle(ctypes.c_void_p(hjob))
        except Exception:
            pass
        return 0


def close_process_job(key: str) -> bool:
    """Terminate every process still in the job's group and release the handle."""
    h = JOB_HANDLES.pop(key, None)
    if not h:
        return False
    try:
        k32 = ctypes.windll.kernel32
        k32.TerminateJobObject.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        k32.TerminateJobObject(ctypes.c_void_p(h), 1)
        k32.CloseHandle(ctypes.c_void_p(h))
        return True
    except Exception:
        return False


def attach_process_job(key: str, pid) -> bool:
    """Put pid (and every child it spawns) into this key's job object; replaces any previous handle."""
    close_process_job(key)
    h = create_process_job(pid)
    if h:
        JOB_HANDLES[key] = h
        return True
    return False


# ---- [B7y] swarm planner handoff + shared child outputs ----------------------------------------------------
SWARM_CHILD_META = "swarm_child.json"


def swarm_parent_id(key: str) -> str:
    """Parent job id of a worker attempt key: '<job>__a1' -> '<job>' (child ids keep their '__s<n>' suffix)."""
    return re.sub(r"__a\d+$", "", key or "")


def is_swarm_member(key: str) -> bool:
    """[B7y] True for a swarm sub-job or reassemble attempt key (these never plan a swarm of their own)."""
    return bool(re.search(r"__(?:s\d+|reassemble)$", swarm_parent_id(key)))


def _swarm_inline_briefs(src: Path, d: Path) -> None:
    """[B7y] Only swarm.json itself reaches the dispatcher, so replace {"file": "x.md"} briefs by their text. A file
    that cannot be found is left as it is: the dispatcher then rejects the plan with a clear reason."""
    try:
        plan = json.loads(src.read_text(encoding="utf-8-sig"))
        entries = [e for e in list(plan.get("subjobs") or []) + [plan.get("reassemble")] if isinstance(e, dict)]
    except Exception:
        return
    changed = False
    for e in entries:
        b = e.get("brief")
        rel = _swarm_rel(b.get("file") or b.get("path")) if isinstance(b, dict) else None
        for base in ((src.parent, d, d / "work") if rel else ()):
            if (base / rel).is_file():
                e["brief"] = {"text": (base / rel).read_text(encoding="utf-8", errors="replace")}
                changed = True
                break
    if changed:
        save_json(src, plan)


def publish_swarm_plan(key: str, d: Path):
    """[B7y] A planner parent wrote swarm.json in its job folder (or work/): copy it to <SHARED>/<parent id>/swarm.json
    so the dispatcher validates and fans out. Returns {'src','dst'} or None."""
    if is_swarm_member(key):
        return None
    src = None
    for cand in (d / "swarm.json", d / "work" / "swarm.json"):
        if cand.is_file():
            src = cand
            break
    if src is None:
        return None
    _swarm_inline_briefs(src, d)
    dst_dir = SHARED / swarm_parent_id(key)
    dst_dir.mkdir(parents=True, exist_ok=True)
    dst = dst_dir / "swarm.json"
    tmp = dst_dir / ("swarm.json.tmp-" + str(os.getpid()))
    shutil.copyfile(src, tmp)
    os.replace(tmp, dst)
    return {"src": str(src), "dst": str(dst)}


def _swarm_out_exists(p: Path) -> bool:
    try:
        if p.is_file():
            return True
        if p.is_dir():
            for q in p.rglob("*"):
                if q.is_file():
                    return True
    except OSError:
        pass
    return False


def _swarm_rel(o):
    if not isinstance(o, str):
        return None
    s = o.strip().replace("\\", "/")
    while s.startswith("./"):
        s = s[2:]
    if not s or s.startswith("/") or re.match(r"^[A-Za-z]:", s) or any(ch in s for ch in "*?[]"):
        return None
    parts = [p for p in s.split("/") if p not in ("", ".")]
    if not parts or ".." in parts:
        return None
    return "/".join(parts)


def _swarm_branch(o):
    """[B7y] 'branch:<name>' (or legacy 'git:<name>') -> '<name>', else None."""
    m = re.match(r"^\s*(?:branch|git):(.*)$", o, re.I) if isinstance(o, str) else None
    return m.group(1).strip() if m else None


def _swarm_bundle(d: Path, branch: str, target: Path) -> bool:
    """[B7y] Bundle a declared git branch from a repo in the job's work folder (work/ or work/<repo>) into target."""
    work = d / "work"
    for repo in [work] + (sorted(work.iterdir()) if work.is_dir() else []):
        if not (repo / ".git").exists():
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".tmp")
        r = subprocess.run(["git", "-C", str(repo), "bundle", "create", str(tmp), "refs/heads/" + branch],
                           capture_output=True, stdin=subprocess.DEVNULL, timeout=300,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if r.returncode == 0 and tmp.is_file():
            os.replace(tmp, target)
            return True
        if tmp.exists():
            tmp.unlink()
    return False


def _fingerprint(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return [path.stat().st_size, digest.hexdigest()]


def _inventory(root):
    return {f.relative_to(root).as_posix(): _fingerprint(f)
            for f in root.rglob("*") if f.is_file()}


def verify_swarm_inputs(meta):
    """[B7g] Child ids whose input folder does not hash to the accepted receipt in the sidecar ([] = all good)."""
    bad = []
    for item in (meta.get("inputs") or []) if isinstance(meta, dict) else []:
        rec = item.get("receipt") if isinstance(item, dict) else None
        name = str((item or {}).get("child_id") or (item or {}).get("dir")) if isinstance(item, dict) else "?"
        try:
            root = Path(str(item["dir"]))
            files = _inventory(root) if root.is_dir() else None
        except Exception:
            files = None
        if files is None or not isinstance(rec, dict):
            bad.append(name)
            continue
        encoded = json.dumps(files, sort_keys=True, separators=(",", ":")).encode("ascii")
        if (len(files), sum(v[0] for v in files.values()), hashlib.sha256(encoded).hexdigest()) != (
                rec.get("count"), rec.get("bytes"), rec.get("sha256")):
            bad.append(name)
    return bad


# [B7h] Brief markers written by the dispatcher (swarm.py / swarm_io.ensure_brief_paths) for jobs that consume
# accepted swarm outputs: a dependent sub-job and the reassemble job. Kept in sync with swarm_io.MARK_IN/MARK_RE_IN.
_SWARM_INPUT_HEADINGS_RE = re.compile(
    r"(?m)^## (?:Swarm reassemble|Inputs from dependencies \(absolute paths\)"
    r"|Shared inputs from all sub-jobs \(absolute paths\))[ \t]*\r?$")
_SWARM_SUBJOB_RE = re.compile(r"(?m)^## Swarm sub-job[ \t]*\r?$")
_SWARM_DEPENDS_RE = re.compile(r"(?mi)^-[ \t]*depends_on:[ \t]*(.*?)[ \t]*\r?$")
_SWARM_REASSEMBLE_KEY_RE = re.compile(r"__reassemble(?:__|$)")


def swarm_inputs_required(key, brief_text):
    """[B7h] Why this job must verify accepted swarm inputs before it starts ('' = not required). Decided from the
    job key and the brief alone - never from the optional sidecar - so a missing/unreadable sidecar cannot turn
    verification off: reassemble jobs (key or brief heading), and sub-jobs whose brief lists dependencies (or the
    dependency input section). A sub-job heading without a readable depends_on line fails closed (required)."""
    if _SWARM_REASSEMBLE_KEY_RE.search(str(key or "")):
        return "reassemble job"
    text = str(brief_text or "")
    m = _SWARM_INPUT_HEADINGS_RE.search(text)
    if m:
        return "brief section " + m.group(0).strip()
    m = _SWARM_SUBJOB_RE.search(text)
    if m:
        dep = _SWARM_DEPENDS_RE.search(text, m.end())
        if dep is None:
            return "swarm sub-job without a depends_on line"
        if dep.group(1).strip().lower() not in ("", "none"):
            return "dependent swarm sub-job (depends_on: " + dep.group(1).strip()[:120] + ")"
    return ""


class SwarmInputHold(ValueError):
    """Swarm input verification cannot pass yet. The brief stays queued as a HOLD (never counted as a
    launch failure and never set aside) while later briefs may still start."""


def require_swarm_inputs(meta, why):
    """[B7h] A job that requires input verification needs valid sidecar metadata with a non-empty "inputs" list of
    {dir, receipt} objects. Raises SwarmInputHold (brief stays queued: HOLD, never START against an unverified tree)."""
    if not isinstance(meta, dict):
        raise SwarmInputHold(f"swarm input verification required ({why}) but the swarm_child sidecar is missing or "
                             "unreadable; holding the job")
    inputs = meta.get("inputs")
    if not isinstance(inputs, list) or not inputs:
        raise SwarmInputHold(f"swarm input verification required ({why}) but the swarm_child sidecar has no inputs; "
                             "holding the job")
    for item in inputs:
        if not (isinstance(item, dict) and str(item.get("dir") or "").strip() and isinstance(item.get("receipt"), dict)):
            raise SwarmInputHold(f"swarm input verification required ({why}) but the swarm_child sidecar has a malformed "
                                 "input entry; holding the job")
    return inputs


def collect_swarm_outputs(d: Path, meta=None):
    """[B7y] Collect a finished swarm child's declared outputs from its job folder (work/ or root) into the absolute
    output folder from swarm_child.json (<SHARED>/<parent>/children/<child job id>/out/). On a laptop that folder is on
    the laptop's own disk; the dispatcher then copies it to its machine (swarm_io.pull_child_outputs). A
    "branch:<name>" output is delivered as _branches/<name>.bundle. Writes outputs_collected.json in the job folder;
    returns the record or None."""
    meta = meta if isinstance(meta, dict) else load_json(d / SWARM_CHILD_META, None)
    if not isinstance(meta, dict):
        return None
    out_dir = str(meta.get("out_dir") or "").strip()
    outs = [o.strip() for o in (meta.get("outputs") or []) if isinstance(o, str) and o.strip()]
    if not out_dir or not outs:
        return None
    od = Path(out_dir)
    od.parent.mkdir(parents=True, exist_ok=True)
    found, missing = [], []
    with tempfile.TemporaryDirectory(dir=od.parent) as tmp:
        stage = Path(tmp) / "out"
        stage.mkdir()
        for o in outs:
            branch = _swarm_branch(o)
            rel = _swarm_rel(o if branch is None else branch)
            if not rel:
                missing.append(o)
                continue
            if branch is not None:
                rel = f"_branches/{rel}.bundle"
            target = stage / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            src = next((x for x in (d / "work" / rel, d / rel) if x.exists()), None)
            if src and src.is_dir():
                ignore = shutil.ignore_patterns(".git", "node_modules")
                shutil.copytree(src, target, ignore=ignore)
                expected = {f.relative_to(src).as_posix(): _fingerprint(f)
                            for f in src.rglob("*") if f.is_file() and
                            not {".git", "node_modules"}.intersection(f.relative_to(src).parts)}
                if _inventory(target) != expected:
                    raise IOError("directory copy mismatch")
            elif src:
                shutil.copy2(src, target)
                if _fingerprint(src) != _fingerprint(target):
                    raise IOError("file copy mismatch")
            elif branch is not None:
                _swarm_bundle(d, branch, target)
            (found if _swarm_out_exists(target) else missing).append(o)
        inventory = _inventory(stage)
        if od.exists():
            shutil.rmtree(od)
        os.replace(stage, od)
    copied = list(found)
    rec = {"schema": "hermes-swarm-outputs/1", "at": time.time(), "job_key": d.name, "files": inventory,
           "child_id": meta.get("child_id"), "out_dir": out_dir, "outputs": outs,
           "copied": copied, "found": found, "missing": missing}
    try:
        save_json(d / "outputs_collected.json", rec)
    except Exception as e:
        log(f"OUTPUTS-REC-ERR {d.name}: {e!r}")
    log(f"OUTPUTS {d.name}: published {len(copied)}, "
        f"{len(missing)} missing -> {out_dir}")
    return rec


def finish_swarm_io(key: str, s: dict) -> None:
    """[B7y] After a job process ends: publish a planner parent's swarm.json and collect a swarm child's declared
    outputs into the shared output folder. Updates the state dict s in place (outcome / plan / missing)."""
    try:
        pub = publish_swarm_plan(key, JOBS / key)
        if pub:
            s["plan_digest"] = _fingerprint(Path(pub["src"]))
            s["swarm_plan_copied"] = pub["dst"]
            s["outcome"] = "swarm-planned"
            log(f"SWARM-PLANNED {key}: plan {pub['src']} -> {pub['dst']}")
    except Exception as e:
        log(f"SWARM-PLAN-ERR {key}: {e!r}")
    try:
        rec = collect_swarm_outputs(JOBS / key)
        if rec is not None:
            # Reports include historical jobs. Keep full manifests in the attempt folder.
            files = rec["files"]
            encoded = json.dumps(files, sort_keys=True, separators=(",", ":")).encode("ascii")
            s["output_receipt"] = {"key": key, "count": len(files), "bytes": sum(v[0] for v in files.values()),
                                   "sha256": hashlib.sha256(encoded).hexdigest()}
            if rec.get("missing"):
                s["swarm_outputs_missing"] = list(rec["missing"])
            else:
                s.pop("swarm_outputs_missing", None)
    except Exception as e:
        s["output_receipt"] = {"key": key, "error": True}
        log(f"OUTPUTS-ERR {key}: {e!r}")


def newest_activity(d: Path) -> float:
    """Latest mtime of any file in the folder besides the heartbeat itself."""
    newest = 0.0
    try:
        for root, dirs, files in os.walk(d):
            dirs[:] = [x for x in dirs if x not in ("node_modules", ".git")]
            for f in files:
                if f == HB_NAME:
                    continue
                try:
                    m = os.path.getmtime(os.path.join(root, f))
                    if m > newest:
                        newest = m
                except OSError:
                    pass
    except OSError:
        pass
    return newest


_ACT_CACHE = {}


def session_activity(key: str, hermes_home: str) -> float:
    """Latest session activity for sessions whose cwd contains this job key.
    Batch C3 (F3-5): only read the sessions table (one aggregate query per DB, no messages scan of the
    1.5 GB state.db). sessions.last_activity_at is Hermes's own activity timestamp (seconds, may lag
    the newest message by ~30 s which is far inside the 45/90 min stall thresholds)."""
    newest = 0.0
    hh = Path(hermes_home)
    dbs = [hh / "state.db"]
    try:
        if (hh / "profiles").exists():
            dbs += sorted((hh / "profiles").glob("*/state.db"))
    except OSError:
        pass
    like = "%" + key + "%"
    for db in dbs:
        if not db.exists():
            continue
        try:
            con = sqlite3.connect("file:" + str(db) + "?mode=ro", uri=True, timeout=1)
            try:
                try:
                    r = con.execute("SELECT MAX(last_activity_at) FROM sessions WHERE cwd LIKE ?", (like,)).fetchone()
                    if r and r[0]:
                        newest = max(newest, float(r[0]))
                except sqlite3.OperationalError:
                    # very old schema without last_activity_at: fall back to per-session message max
                    for sid, la in con.execute("SELECT id, started_at FROM sessions WHERE cwd LIKE ?", (like,)):
                        try:
                            if la and float(la) > newest:
                                newest = float(la)
                        except Exception:
                            pass
                        try:
                            r = con.execute("SELECT MAX(timestamp) FROM messages WHERE session_id=?", (sid,)).fetchone()
                            if r and r[0] and float(r[0]) > newest:
                                newest = float(r[0])
                        except Exception:
                            pass
            finally:
                con.close()
        except Exception:
            pass
    return newest


def activity_all(key: str, d: Path, hermes_home: str, use_cache: bool = True) -> float:
    """Newest write across job folder, jobs-local key, shared job folder, hermes out key, and session/log activity."""
    now = time.time()
    ck = (key, hermes_home)
    ent = _ACT_CACHE.get(ck)
    if use_cache and ent and now - ent[0] < 10:
        return ent[1]
    job_id = key.rsplit("__a", 1)[0]
    newest = max(
        newest_activity(d),
        newest_activity(JOBS / key),
        newest_activity(SHARED / job_id),
        newest_activity(Path(hermes_home) / "jobs" / "games" / "out" / key),
        session_activity(key, hermes_home),
    )
    _ACT_CACHE[ck] = (now, newest)
    return newest


def child_write_state(key: str, pid) -> tuple:
    """Persistent poll-to-poll IO write counter for the job process + children.
    Returns (writer_recent, last_child_write_ts). A live child that writes files is never killed."""
    try:
        pid = int(pid or 0)
        if not pid or psutil is None:
            return False, 0.0
        p = psutil.Process(pid)
        procs = [p] + p.children(recursive=True)
        total = 0
        for q in procs:
            try:
                io = q.io_counters()
                total += int(getattr(io, "write_bytes", 0) or 0) + int(getattr(io, "write_chars", 0) or 0)
            except Exception:
                pass
        now = time.time()
        sp = WRITER / (key + ".json")
        prev = load_json(sp, {})
        last = float(prev.get("last_write") or 0.0)
        if prev.get("pid") == pid and total > int(prev.get("total") or 0):
            last = now
        save_json(sp, {"pid": pid, "total": total, "at": now, "last_write": last})
        return bool(last and now - last < 120), last
    except Exception:
        return False, 0.0


def touch_heartbeat(key: str, at: float = None) -> None:
    try:
        hb = JOBS / key / HB_NAME
        hb.write_text(f"{at or time.time():.3f}\n", encoding="utf-8")
        if at:
            os.utime(hb, (at, at))
    except Exception:
        pass


def init_heartbeat(key: str, age_from_activity: bool = False, hermes_home: str = None) -> None:
    """Start (or adopt) a job heartbeat. On adoption its mtime is the job's real last file activity,
    so the reaper sees slow-but-working vs stuck without trusting the worker blindly."""
    hh = hermes_home or load_json(CFG, {}).get("hermes_home", r"C:\hermes\home")
    d = JOBS / key
    newest = activity_all(key, d, hh)
    HEARTBEAT_ACTIVITY[key] = newest
    HEARTBEAT_SCAN_AT[key] = time.time()
    touch_heartbeat(key, newest if (age_from_activity and newest > 0) else time.time())


def maintain_heartbeats() -> None:
    """Refresh the heartbeat when the job has made progress since the last scan."""
    now = time.time()
    hh = load_json(CFG, {}).get("hermes_home", r"C:\hermes\home")
    for key in list(RUNNING) + list(ADOPTED):
        last = HEARTBEAT_SCAN_AT.get(key, 0.0)
        if now - last < HB_SCAN_EVERY:
            continue
        HEARTBEAT_SCAN_AT[key] = now
        d = JOBS / key
        if not d.exists():
            continue
        newest = activity_all(key, d, hh)
        prev = HEARTBEAT_ACTIVITY.get(key)
        if prev is None:
            HEARTBEAT_ACTIVITY[key] = newest
            # Adopted after a worker restart: only keep it warm if it is active right now.
            if newest > now - HB_RECENT_ON_ADOPT:
                touch_heartbeat(key, newest)
            continue
        if newest > prev + 0.5:
            HEARTBEAT_ACTIVITY[key] = newest
            touch_heartbeat(key, newest)


def forget_heartbeat(key: str) -> None:
    HEARTBEAT_ACTIVITY.pop(key, None)
    HEARTBEAT_SCAN_AT.pop(key, None)


SCAR_MINIMUM = ("UnrealEditor", "UnrealEditor-Cmd", "UE4Editor", "UE5Editor",
                "UnrealBuildTool", "ShaderCompileWorker", "CrashReportClientEditor", "blender")


def scar_busy(cfg):
    """True for activity, None for an unavailable Scar probe, False for clear."""
    try:
        marker = INBOX / "scar-processes.txt"
        try:
            additions = marker.read_text(encoding="utf-8-sig").splitlines()
            if not additions:
                return None
        except FileNotFoundError:
            if not any(str(n).casefold() == "scar" for n in
                       (cfg.get("device"), cfg.get("name"), cfg.get("device_name"), os.getenv("COMPUTERNAME"))):
                return False
            additions = []
        names = cfg.get("scar_guard_processes", [])
        if not isinstance(names, list):
            return None
        targets = {n.casefold().removesuffix(".exe") for n in [*SCAR_MINIMUM, *names, *additions]}
        result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                                 "$ErrorActionPreference='Stop'; (Get-Process -ErrorAction Stop).ProcessName"],
                                capture_output=True, text=True, timeout=5, check=True)
        if result.stdout.strip():
            return any(n.casefold().removesuffix(".exe") in targets for n in result.stdout.splitlines())
    except Exception:
        return None
    return None


def busy_fields(cfg):
    busy = scar_busy(cfg)
    return {"busy_app": busy, "unreal_or_blender_running": busy}


def report() -> dict:
    jobs = {}
    hb = load_json(BASE / "heartbeat.json", {})
    hh = load_json(CFG, {}).get("hermes_home", r"C:\hermes\home")
    for f in STATE.glob("*.json"):
        s = load_json(f, {})
        running = s.get("state") == "running"
        if running and not pid_alive(s.get("pid", 0)):
            # finished a moment ago and the live worker will record it within ~3 s; otherwise the worker that owned it is gone
            same_worker = hb.get("pid") == s.get("worker_pid") and time.time() - float(hb.get("at", 0)) < 15
            s["state"] = "running" if same_worker else "lost"
            running = s.get("state") == "running"
        # F3-5 cheap report: db/disk activity scans are only needed for running jobs (stall detection).
        # Finished jobs just report their recorded timestamps and never touch state.db.
        hbm = 0.0
        if running:
            try:
                p = JOBS / f.stem / HB_NAME
                if p.exists():
                    hbm = p.stat().st_mtime
            except OSError:
                pass
            last_activity = max(float(s.get("started") or 0), hbm)
            try:
                last_activity = max(last_activity, activity_all(f.stem, JOBS / f.stem, hh))
            except Exception:
                pass
        else:
            last_activity = max(float(s.get("started") or 0), float(s.get("ended") or 0))
        cw, lcw = False, 0.0
        if running and s.get("pid"):
            try:
                cw, lcw = child_write_state(f.stem, s.get("pid"))
            except Exception:
                pass
        jobs[f.stem] = {k: s.get(k) for k in ("state", "exit", "started", "ended", "pid")}
        # [B7y] planner handoff / child output collection results for the dispatcher's collect()
        if s.get("outcome"):
            jobs[f.stem]["outcome"] = s.get("outcome")
        for field in ("plan_digest", "output_receipt"):
            if field in s:
                jobs[f.stem][field] = s[field]
        if s.get("swarm_plan_copied"):
            jobs[f.stem]["swarm_plan_copied"] = s.get("swarm_plan_copied")
        if "swarm_outputs_missing" in s:
            jobs[f.stem]["swarm_outputs_missing"] = s.get("swarm_outputs_missing")
        jobs[f.stem]["last_activity"] = last_activity
        jobs[f.stem]["child_writing"] = cw
        jobs[f.stem]["last_child_write"] = lcw
    pending = [f.stem for f in INBOX.glob("*.md")]
    return {**busy_fields(load_json(CFG, {})), "host": os.environ.get("COMPUTERNAME", "?"), "ram": ram_pct(), "at": time.time(), "jobs": jobs,
            "pending": pending, "worker_alive": time.time() - float(hb.get("at", 0)) < 30,
            "running": sum(1 for j in jobs.values() if j["state"] == "running")}


PROMPT = ("You are running a headless job dispatched by the NUC device-router. Your task brief is included below (also saved as {d}\\brief.md) - "
          "read it and do exactly what it says. Work inside the folder {d}\\work. When you finish, write your final "
          "report to {d}\\result.md and reply with a one-paragraph summary. If your context is ever compressed or "
          "compacted, before continuing you must reread progress.md (or brief.md and result.md when there is no "
          "progress.md) plus the lessons file named in the brief or C:\\hermes\\home\\jobs\\games\\GAME-QUALITY-LESSONS.md.")

# Same default keyword list as dispatcher.py DEFAULT_CFG["hard_keywords"].
HARD_KEYWORDS = ("game", "phaser", "code", "coding", "build", "playwright", "fix", "bug", "deploy", "app",
                 "script", "refactor", "test", "website", "heavy")


def brief_is_hard(text: str) -> bool:
    """difficulty: hard|easy in the first 12 lines (as the dispatcher parses it), else keyword fallback."""
    diff = ""
    for line in text.splitlines()[:12]:
        m = re.match(r"^\s*difficulty\s*:\s*(.+?)\s*$", line, re.I)
        if m:
            diff = m.group(1).strip().lower()
            break
    if diff in ("hard", "easy"):
        return diff == "hard"
    low = text.lower()
    return any(re.search(r"\b" + re.escape(k) + r"\b", low) for k in HARD_KEYWORDS)


# ---- Session titles for job sessions (Boss 2026-12-16). Best-effort: never fails or delays a job. ----
import re

# Session titles for device-router jobs (Boss 2026-12-16): "<Game or Project Name> · <stage>".
_STAGES = {"build", "design", "packaging", "polish", "marketing", "fix", "review", "prototype", "playtest", "test"}


def _tc(words):
    return " ".join(w[:1].upper() + w[1:].lower() for w in words if w)


def job_title(key: str) -> str:
    """'20261216-125508-build-pick-01-lantern-drift-retry__a1' -> 'Lantern Drift · build'."""
    s = re.sub(r"__a\d+$", "", str(key or "").strip())
    s = re.sub(r"^\d{8}-\d{6}-", "", s)
    low = s.lower()
    stage = None
    if "stage1-proto" in low:
        stage = "prototype"
        s = re.sub(r"(?i)stage1-proto-?", "", s)
    parts = [p for p in s.split("-") if p]
    out = []
    passn = None
    i = 0
    while i < len(parts):
        p = parts[i].lower()
        if p == "pick" and i + 1 < len(parts) and parts[i + 1].isdigit():
            i += 2
            continue
        if p == "retry":
            i += 1
            continue
        m = re.fullmatch(r"pass(\d+)", p)
        if m:
            passn = m.group(1)
            i += 1
            continue
        out.append(parts[i])
        i += 1
    if out and out[0].lower() in _STAGES and len(out) > 1:
        stage = out.pop(0).lower()
    name = _tc(out) or "Job"
    if stage and passn:
        stage = stage + " " + passn
    elif passn and not stage:
        stage = "pass " + passn
    return name + (" - " + stage if stage else "")


def legacy_title(brief: str, cwd: str) -> str:
    """Older (Dec 15) job sessions: brief file name or work-folder name."""
    b = (brief or "").strip()
    cwd = cwd or ""
    if b:
        b = re.sub(r"\.(md|txt)$", "", b)
    if "marketing-dec14" in cwd or re.match(r"^H\d+", b):
        rest = re.sub(r"^H\d+-", "", b) if b else ""
        return (_tc(rest.split("-")) or "Marketing") + " \u00b7 marketing"
    if "playtest" in cwd.lower():
        name = cwd.rstrip("\\/").split("\\")[-1]
        return _tc(name.split("-")) + " \u00b7 playtest"
    src = b or cwd.rstrip("\\/").split("\\")[-1]
    parts = [p for p in src.split("-") if p]
    stage = None
    if parts and re.fullmatch(r"G\d+", parts[0], re.I):
        parts.pop(0)
    if len(parts) > 1 and parts[0].lower() == "fix19":
        stage = "fix"
        parts.pop(0)
        if parts and parts[0].isdigit():
            parts.pop(0)
    if not parts:
        return ""
    return _tc(parts) + (" \u00b7 " + stage if stage else " \u00b7 job")


def _title_dbs(home: str) -> list:
    return _title_dbs_plus(home)


def _find_job_sessions(home: str, key: str, since: float) -> list:
    """[(db, session_id, title)] for one-shot sessions of this job key started around the job start."""
    found = []
    needle = "jobs-local\\" + key
    for db in _title_dbs(home):
        if not os.path.exists(db):
            continue
        try:
            c = sqlite3.connect("file:" + db.replace("\\", "/") + "?mode=ro", uri=True, timeout=5)
            try:
                rows = c.execute("select id, cwd, title from sessions where source='oneshot' and started_at >= ?",
                                 (since - 120,)).fetchall()
                for sid, cwd, title in rows:
                    if needle.lower() in (cwd or "").lower():
                        found.append((db, sid, title))
                        continue
                    m = c.execute("select content from messages where session_id=? and role='user' order by id limit 1",
                                  (sid,)).fetchone()
                    if m and needle.lower() in (m[0] or "").lower():
                        found.append((db, sid, title))
            finally:
                c.close()
        except Exception as e:
            log(f"TITLE-SCAN-ERR {key}: {e!r}")
    return found


def _set_title_if_untitled(db: str, sid: str, base: str) -> str:
    """Set title only when the session is still untitled. Titles are unique per DB, so add (2), (3)... on clash."""
    c = sqlite3.connect(db, timeout=10)
    try:
        c.execute("begin immediate")
        row = c.execute("select title, source from sessions where id=?", (sid,)).fetchone()
        if not row or row[1] != "oneshot" or (row[0] or "").strip():
            c.execute("rollback")
            return ""
        title = base
        n = 2
        while c.execute("select 1 from sessions where title=? and id<>?", (title, sid)).fetchone():
            title = f"{base} ({n})"
            n += 1
            if n > 200:
                c.execute("rollback")
                return ""
        c.execute("update sessions set title=?, title_source='user' where id=? and (title is null or title='')",
                  (title, sid))
        c.execute("commit")
        return title
    except Exception:
        try:
            c.execute("rollback")
        except Exception:
            pass
        raise
    finally:
        c.close()


def _ctx196b_write_long_usage(key: str, s: dict, cfg: dict = None) -> None:
    """[ctx196b] Long-brief jobs run 'hermes chat --query-file', and that route never writes the
    --usage-file ledger that short '-z' jobs get. After such a job ends, rebuild usage.json from the
    job's own session rows in the profile state.db (read only). Never overwrites an existing file.
    Any error is logged and ignored, so job handling is unchanged."""
    try:
        d = JOBS / key
        target = d / "usage.json"
        if target.exists() or not (d / PROMPT_FILE_NAME).exists():
            return
        cfg = cfg or load_json(CFG, {})
        home = str(cfg.get("hermes_home", r"C:\hermes\home"))
        prof = resolve_job_profile(cfg)
        db = os.path.join(home, "profiles", prof, "state.db")
        if not os.path.exists(db):
            return
        since = float(s.get("started") or 0) or (time.time() - 86400)
        sep = chr(92)
        needle = str(d).rstrip(sep + "/").lower() + sep  # exact folder: job "a" must not match job "a2"
        c = sqlite3.connect("file:" + db.replace(sep, "/") + "?mode=ro", uri=True, timeout=5)
        try:
            rows = c.execute(
                "select id, cwd, model, billing_provider, input_tokens, output_tokens, cache_read_tokens, "
                "cache_write_tokens, reasoning_tokens, api_call_count, estimated_cost_usd, cost_status, cost_source, end_reason "
                "from sessions where source='oneshot' and started_at >= ? order by started_at", (since - 120,)).fetchall()
        finally:
            c.close()
        hit = [r for r in rows if needle in ((r[1] or "").lower().rstrip(sep + "/") + sep)]
        if not hit:
            log(f"USAGE {key}: no session found for long brief; usage.json not written")
            return
        r = hit[-1]  # latest session of this job (a retry starts a new one)
        n = lambda v: int(v or 0)
        sm = lambda i: sum(n(x[i]) for x in hit)  # sum every session of this job folder (retries)
        inp, outp, cr, cw = sm(4) + sm(6), sm(5), sm(6), sm(7)
        total = inp + outp
        rc = s.get("exit")
        usage = {
            "estimated_cost_usd": float(r[10] or 0.0),
            "cost_status": r[11] or "unknown",
            "cost_source": r[12] or "none",
            "input_tokens": inp,
            "output_tokens": outp,
            "cache_read_tokens": cr,
            "cache_write_tokens": cw,
            "reasoning_tokens": sm(8),
            "total_tokens": total,
            "api_calls": sm(9),
            "model": r[2],
            "provider": r[3] or "custom",
            "session_id": r[0],
            "completed": rc == 0,
            "partial": False,
            "interrupted": False,
            "turn_exit_reason": r[13],
            "failed": rc not in (0, None),
            "service_tier": None,
            "auxiliary": {"api_calls": 0, "input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0,
                          "cache_write_tokens": 0, "reasoning_tokens": 0, "estimated_cost_usd": 0,
                          "total_tokens": 0, "by_task": {}},
            "total_including_auxiliary": {"estimated_cost_usd": float(r[10] or 0.0), "total_tokens": total, "api_calls": sm(9)},
            "usage_source": "ctx196b: rebuilt by worker.py from state.db session rows (long brief, chat --query-file)",
        }
        tmp = d / "usage.json.tmp"
        tmp.write_text(json.dumps(usage, indent=2), encoding="utf-8")
        os.replace(tmp, target)
        log(f"USAGE {key}: wrote usage.json from {len(hit)} session(s), latest {r[0][:30]} (long brief)")
    except Exception as e:
        try:
            log(f"USAGE-ERR {key}: {e!r}")
        except Exception:
            pass



def title_job_sessions(key: str, home: str, since: float) -> int:
    done = 0
    try:
        try:
            brief_text = (JOBS / key / "brief.md").read_text(encoding="utf-8", errors="replace")
        except Exception:
            brief_text = ""
        base = project_title(key, brief_text)
        assign_job_projects(key, home, since, brief_text)
        for db, sid, title in _find_job_sessions(home, key, since):
            if (title or "").strip():
                continue
            t = _set_title_if_untitled(db, sid, base)
            if t:
                done += 1
                log(f"TITLE {key} -> {t}")
    except Exception as e:
        try:
            log(f"TITLE-ERR {key}: {e!r}")
        except Exception:
            pass
    return done


def _title_job_later(key: str, home: str, since: float) -> None:
    try:
        deadline = time.time() + 180
        while time.time() < deadline:
            time.sleep(5)
            if title_job_sessions(key, home, since):
                return
    except Exception:
        pass


def schedule_job_title(key: str, home: str, since: float) -> None:
    try:
        threading.Thread(target=_title_job_later, args=(key, home, since), daemon=True).start()
    except Exception:
        pass



# ---- PROJECT FOLDERS for job sessions (Boss 2026-12-16 6:06 PM). Best-effort: never fails or delays a job. ----
# Hermes "projects" (projects.db, per profile) are the app's folders. A session lands in a project when
# sessions.project_id is that project's id, or when its cwd is inside one of the project's folders.
PROJECT_LABELS = {"hustle": "Hustle", "sassy-closet": "Sassy Closet", "calcpad": "CalcPad"}
MAX_INLINE_BRIEF = 24000  # chars; keeps the Windows command line under its 32,767 limit
PROMPT_FILE_NAME = "prompt.txt"  # [ctx196] full job prompt for briefs over MAX_INLINE_BRIEF


def _ctx196_write_prompt_file(d, brief_text: str, cfg: dict = None) -> None:
    """[ctx196] Write the full, uncut job prompt to d/prompt.txt before a long-brief job launches."""
    d = Path(d)
    d.mkdir(parents=True, exist_ok=True)
    text = build_job_prompt(d, brief_text, cfg, no_cut=True)
    tmp = d / (PROMPT_FILE_NAME + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, d / PROMPT_FILE_NAME)


def _title_dbs_plus(home: str) -> list:
    dbs = [os.path.join(home, "state.db")]
    pdir = os.path.join(home, "profiles")
    if os.path.isdir(pdir):
        for n in sorted(os.listdir(pdir)):
            p = os.path.join(pdir, n, "state.db")
            if os.path.exists(p) and p.lower() not in [d.lower() for d in dbs]:
                dbs.append(p)
    return dbs


def classify_project(key: str, brief: str) -> str:
    """Return project slug: 'calcpad', 'sassy-closet', 'hustle', or '' when unclear."""
    lines = (brief or "").splitlines()
    m = re.search(r"(?im)^\s*project\s*:\s*(.+?)\s*$", "\n".join(lines[:15]))
    if m:
        v = m.group(1).lower()
        if "calc" in v:
            return "calcpad"
        if "sassy" in v or "closet" in v or "shop" in v:
            return "sassy-closet"
        if "hustle" in v or "money" in v:
            return "hustle"
    k = re.sub(r"^\d{8}-\d{6}-", "", re.sub(r"__a\d+$", "", str(key or ""))).lower()
    head = "\n".join(lines[:25]).lower()
    if re.search(r"calc ?pad", k) or re.search(r"(?im)^\s*(title|project)\s*:.*calc ?pad", head):
        return "calcpad"
    if re.search(r"sassy|closet", k) or re.search(r"(?im)^\s*(title|project)\s*:.*(sassy|closet)", head):
        return "sassy-closet"
    if re.search(r"hustle|money-?lab|gumroad|medium|bayline|\bdot\b|game|design|build|polish|packaging|proto|marketing|backlog|pitch|portal|playtest", k):
        return "hustle"
    if re.search(r"money-?lab|gumroad|crazygames|\bpoki\b|\bgame\b", head):
        return "hustle"
    return ""


def project_title(key: str, brief: str) -> str:
    base = job_title(key)
    slug = classify_project(key, brief)
    return ("[" + PROJECT_LABELS[slug] + "] " + base) if slug else base


def _project_id_for(pdb: str, slug: str) -> str:
    if not slug or not os.path.exists(pdb):
        return ""
    try:
        c = sqlite3.connect("file:" + pdb.replace("\\", "/") + "?mode=ro", uri=True, timeout=5)
        try:
            row = c.execute("select id from projects where slug=? and archived=0", (slug,)).fetchone()
            return row[0] if row else ""
        finally:
            c.close()
    except Exception:
        return ""


def assign_job_projects(key: str, home: str, since: float, brief: str) -> int:
    """Stamp project_id on this job's one-shot sessions when still unset."""
    slug = classify_project(key, brief)
    if not slug:
        return 0
    done = 0
    for db, sid, title in _find_job_sessions(home, key, since):
        pid = _project_id_for(os.path.join(os.path.dirname(db), "projects.db"), slug)
        if not pid:
            continue
        try:
            c = sqlite3.connect(db, timeout=10)
            try:
                cur = c.execute("update sessions set project_id=? where id=? and project_id is null", (pid, sid))
                c.commit()
                if cur.rowcount:
                    done += 1
                    log(f"PROJECT {key} {sid[:24]} -> {slug} ({pid})")
            finally:
                c.close()
        except Exception as e:
            log(f"PROJECT-ERR {key}: {e!r}")
    return done


def _swarm_plan_line(d, brief_text: str, cfg: dict = None) -> str:
    """[B7y] Explicit planning phase for every ordinary job. It names the brief's completion contract because that one
    asks for a "complete" done.json, which a planner must not write. Nothing is added for sub-jobs and
    reassemble jobs, for fix loops, or after the dispatcher declined a too-small plan ("Swarm skipped").
    worker.json "swarm_enabled": false turns it off (set it together with the dispatcher's swarm_enabled)."""
    key = getattr(d, "name", "")
    if (cfg or {}).get("swarm_enabled", True) is False or is_swarm_member(key) or re.search(
            r"(?m)^## (?:Gate fix loop|Review loop|Swarm skipped)\b", brief_text or ""):
        return ""
    return (f"\n\n[Planning phase, before any work: decide whether this job has 2+ independent parts (swarm-planner "
            f"skill). If yes, write {d}\\swarm.json (schema hermes-swarm/1, parent_id {swarm_parent_id(key)}), then "
            f"{d}\\done.json with \"status\" and \"outcome\" set to \"swarm-planned\", and STOP without doing any of the "
            f"work; this replaces the brief's completion contract for this run. If no, do not write swarm.json and do the "
            f"whole job as one job.]")


def build_job_prompt(d, brief_text: str, cfg: dict = None, no_cut: bool = False) -> str:
    head = PROMPT.format(d=d) + _swarm_plan_line(d, brief_text, cfg)  # [B7y] "" for swarm members and fix loops
    body = (brief_text or "").strip()
    if len(body) > MAX_INLINE_BRIEF and not no_cut:
        body = body[:MAX_INLINE_BRIEF] + "\n\n[brief truncated here; full brief: " + str(d) + "\\brief.md]"
    prompt = head + "\n\n===== JOB BRIEF =====\n" + body + "\n===== END JOB BRIEF ====="
    return prompt + _b4b_budget_line(brief_text, getattr(d, "name", ""), cfg=cfg)  # [B4b] per-type call budget line; "" on error
# ---- end project folders

# ---- end session titles 
RUNNING: dict = {}
# Per-key launch failure counter: a brief whose launch fails every time (bad command line, NUL in
# brief, ...) is retried a few cycles, then given a failed state and set aside (never deleted) so it
# cannot block the briefs behind it in run_cycle.
LAUNCH_FAIL_MAX = 3
LAUNCH_ATTEMPTS: dict = {}
ADOPTED: dict = {}  # jobs started by an earlier worker process that are still alive: key -> pid
RUNNING_META: dict = {}  # [B5/R1-B B4] key -> argv/cwd/env for the max-preserving retry/hold path


# [R1-B B2] Hook/tool locations are configurable and default at merge to the LIVE tool location.
# Precedence: env HERMES_JOBTYPES_DIR > worker.json "tools_dir" > LIVE_TOOLS_DIR.
# Live override: worker.json "tools_dir" or env; default C:\AI\device-router\tools.
LIVE_TOOLS_DIR = r"C:\AI\device-router\tools"


def _b4_tools_dir(cfg: dict = None) -> str:
    """[R1-B B2] folder holding jobtypes.py (+ job-types.json live). Live default, configurable."""
    env = (os.environ.get("HERMES_JOBTYPES_DIR") or "").strip()
    if env:
        return env
    if isinstance(cfg, dict) and str(cfg.get("tools_dir") or "").strip():
        return str(cfg["tools_dir"]).strip()
    return LIVE_TOOLS_DIR


def _b4_jobtypes(cfg: dict = None):
    """[B4/B4b] import jobtypes.py from the configured tools dir (live default at merge)."""
    tb = _b4_tools_dir(cfg)
    if tb not in sys.path:
        sys.path.insert(0, tb)
    import jobtypes
    return jobtypes


def _ctx196_add_memory_toolset(args: list) -> list:
    """[ctx196] Add 'memory' to the -t list of a trimmed job. The wiki memory provider block and its
    wiki_memory tools are only put in the prompt when the memory toolset is enabled, and the main Hermes
    chat has it. Jobs then get the same wiki context. Any error -> args unchanged."""
    try:
        args = list(args)
        if "-t" in args:
            i = args.index("-t") + 1
            names = [x for x in str(args[i]).split(",") if x]
            if "memory" not in names:
                names.append("memory")
                args[i] = ",".join(names)
        return args
    except Exception:
        return args


def _b4_tooltrim_args(brief_text: str, key: str = "", cfg: dict = None) -> list:
    """[B4] E-4: per-job-type -t/-s args from jobtypes.py; any error -> [] (old cmd)."""
    try:
        jobtypes = _b4_jobtypes(cfg)
        jt = jobtypes.classify(brief_text); args = jobtypes.build_args(jt)
        args = _ctx196_add_memory_toolset(args)  # [ctx196] keep the memory toolset so jobs get the wiki memory block
        log(f"TOOLTRIM {key} type={jt} args={' '.join(args)[:200]}")
        return args
    except Exception as e:
        log(f"TOOLTRIM {key} fallback to old cmd: {type(e).__name__}: {e}")
        return []


def _b4b_budget_line(brief_text: str, key: str = "", cfg: dict = None) -> str:
    """[B4b] E-5: one-line per-type call budget after the brief (the profile ceiling is one value for all types); any error -> "" (prompt unchanged)."""
    try:
        jobtypes = _b4_jobtypes(cfg)
        jt = jobtypes.classify(brief_text)
        budget = int(jobtypes.call_budget(jt)); wrap = int(budget * 0.8)
        log(f"BUDGET {key} type={jt} calls={budget} wrap={wrap}")
        return (f"\n[Call budget: {budget} calls for this {jt} job. At {wrap} calls, "
                f"checkpoint and wrap up: progress.md, result.md, done.json.]")
    except Exception as e:
        log(f"BUDGET {key} fallback to prompt without budget line: {type(e).__name__}: {e}")
        return ""


# ---- [B5 / R1-B B4] per-job-type reasoning effort: FAIL CLOSED, never strip max ----------------
# Hard jobs (and self-review passes inside any job, handled by verify-guard) must ALWAYS run with
# --reasoning max. If classification fails or a provider rejects reasoning_effort, the job is HELD /
# retried WITH the same --reasoning max argv - never relaunched on the old no-reasoning command.
_B5_PROVIDER_REJECT = re.compile(r"reasoning[_\s-]?effort", re.I)
B5_MAX_REASONING_RETRIES = 2          # same-argv retries while a provider keeps rejecting reasoning_effort
B5_HOLD_BACKOFF_S = 300.0             # seconds before the requeued brief is offered to the worker again
_B5_HOLD_LOGGED: dict = {}            # key -> last hold log time (log throttle)


class HoldJob(Exception):
    """[R1-B B4] Raised when a job must not be launched now (reasoning requirement cannot be
    guaranteed). start_job raises it BEFORE moving the brief, so the brief stays queued in the
    inbox and the job is never marked failed."""


def _b5_effort_for(brief_text: str, cfg: dict = None) -> tuple:
    """(job_type, effort) for this brief, effort in {max, normal}. Fail-closed: a classification or
    job-types.json error raises HoldJob instead of guessing normal effort."""
    try:
        jobtypes = _b4_jobtypes(cfg)
        jt = jobtypes.classify(brief_text)
        fn = getattr(jobtypes, "reasoning_for_brief", None) or jobtypes.reasoning_for
        effort = str(fn(brief_text) if fn is getattr(jobtypes, "reasoning_for_brief", None) else fn(jt)).strip().lower()
        if effort not in ("max", "normal"):
            raise ValueError(f"bad reasoning effort {effort!r} for type {jt!r}")
        return jt, effort
    except HoldJob:
        raise
    except Exception as e:
        raise HoldJob(f"job-type classification failed: {type(e).__name__}: {e}") from e


def _b5_reasoning_args(brief_text: str, key: str = "", cfg: dict = None) -> list:
    """[B4] ["--reasoning", "max"] for hard types, [] for normal. Never falls back to the old command:
    a classification/config error raises HoldJob so the job stays queued."""
    try:
        jt, effort = _b5_effort_for(brief_text, cfg)
    except HoldJob as e:
        log(f"REASONING-HOLD {key}: {e}; brief stays queued")
        raise
    if effort == "max":
        log(f"REASONING {key} type={jt} effort=low (hard type, Boss Dec 23 low rule)")
        return ["--reasoning", "low"]  # Boss Dec 23 1:18 PM PT: always low, loop on
    log(f"REASONING {key} type={jt} effort=low (normal type, Boss Dec 23 low rule)")
    return ["--reasoning", "low"]


def _b5_cmd_is_max(cmd: list) -> bool:
    try:
        i = list(cmd).index("--reasoning")
        return i + 1 < len(cmd) and str(cmd[i + 1]).strip().lower() == "low"  # Boss Dec 23: low everywhere
    except (ValueError, AttributeError):
        return False


def _b5_assert_hard_max(key: str, brief_text: str, cmd: list, cfg: dict = None) -> None:
    """[B4] Last line of defence: a hard job can never be launched without --reasoning max."""
    jt, effort = _b5_effort_for(brief_text, cfg)
    if effort == "max" and not _b5_cmd_is_max(cmd):
        raise HoldJob(f"refusing to launch {jt} job {key} without --reasoning low")


def _b5_reasoning_rejected(cmd: list, err_text: str) -> bool:
    """[B4] True only when the failing argv carried --reasoning and the error text names
    reasoning_effort (e.g. an HTTP 400 from a provider that rejects the parameter)."""
    try:
        return "--reasoning" in list(cmd or []) and bool(_B5_PROVIDER_REJECT.search(err_text or ""))
    except Exception:
        return False


def _b5_hold_after_reject(key: str, s: dict) -> bool:
    """[R1-B B4] A provider rejected --reasoning max. NEVER strip the flag: retry the SAME argv
    (still --reasoning max) up to B5_MAX_REASONING_RETRIES times; after that HOLD the job (state
    held), put its brief back in the inbox and retry later with max. Returns True when a retry was
    launched (process alive); False when the caller should finalize/cleanup."""
    try:
        meta = RUNNING_META.get(key)
        if not meta:
            return False
        cmd = list(meta.get("cmd") or [])
        if "--query-file" in cmd:  # [ctx196] long brief prompt file must exist for a relaunch
            try:
                pf = Path(cmd[cmd.index("--query-file") + 1])
                if not pf.is_file():
                    _bd = Path(meta["d"]) / "brief.md"
                    _ctx196_write_prompt_file(meta["d"], _bd.read_text(encoding="utf-8", errors="replace"), meta.get("cfg"))
            except Exception as e:
                log(f"PROMPTFILE-ERR {key}: retry prompt file unavailable: {e!r}")
                return False
        if not _b5_cmd_is_max(cmd):
            return False  # normal-effort job (no --reasoning) or non-max argv: nothing to preserve
        d = meta["d"]
        text = ""
        for name in ("err.log", "output.txt"):
            try:
                text += (d / name).read_text(encoding="utf-8", errors="replace")[-8000:]
            except Exception:
                pass
        if not _b5_reasoning_rejected(cmd, text):
            return False
        tries = int(s.get("reasoning_retry") or 0)
        if tries < B5_MAX_REASONING_RETRIES and scar_busy(meta.get("cfg") or {}) is False:
            out = open(d / "output.txt", "ab"); err = open(d / "err.log", "ab")
            try:
                p2 = spawn_job_process(cmd, meta["cwd"], meta["env"], stdout=out, stderr=err)
            finally:
                out.close(); err.close()
            attach_process_job(key, p2.pid)
            RUNNING[key] = p2
            s.update({"state": "running", "pid": p2.pid, "reasoning_retry": tries + 1})
            save_json(STATE / f"{key}.json", s)
            log(f"REASONING {key} provider rejected reasoning_effort -> retry {tries + 1}/{B5_MAX_REASONING_RETRIES} WITH --reasoning max (flag kept)")
            return True
        # retries exhausted -> HOLD: no further run until the backoff passes; brief requeued for a max retry
        backoff = float(os.environ.get("HERMES_B5_HOLD_BACKOFF_S") or B5_HOLD_BACKOFF_S)
        until = time.time() + backoff
        s.update({"state": "held", "ended": time.time(), "reasoning_retry": tries,
                  "hold_reason": "provider rejected reasoning_effort; --reasoning max not available",
                  "retry_after": until})
        save_json(STATE / f"{key}.json", s)
        inbox_brief = INBOX / f"{key}.md"
        if not inbox_brief.exists() and (d / "brief.md").exists():
            shutil.copyfile(d / "brief.md", inbox_brief)
        log(f"REASONING-HOLD {key}: provider rejected reasoning_effort after {tries} retries -> job HELD (never run at normal effort); brief requeued, next try after {time.strftime('%H:%M:%S', time.localtime(until))}")
        return False
    except Exception as e:
        log(f"REASONING-HOLD-ERR {key}: {type(e).__name__}: {e}")
        return False


# [R1-B C5] Narrow job-profile allowlist. Live NUC queue jobs use hermes-slave; REWORK1 C C2 gave the
# laptops the same hermes-slave profile (cloned from HARD, worker.json "job_profile": "hermes-slave");
# the TEST copy uses hermes-tune. Any other profile (including path-like names) is refused.
ALLOWED_JOB_PROFILES = ("hermes-slave", "hermes-tune")


class ProfileRefused(ValueError):
    """A worker-config (job_profile) refusal. Unlike brief-specific ValueErrors from start_job
    (bad provider pin, malformed swarm sidecar, unreadable brief), this is queue-wide: run_cycle
    logs CONFIG-FAIL and stops starting new jobs until the profile is fixed."""


def resolve_job_profile(cfg: dict) -> str:
    """F3-3 + C5: the Hermes profile every job runs in is chosen by config (worker.json "job_profile").
    Refuses missing/empty/invalid names, the default profile and anything outside the narrow
    allowlist ALLOWED_JOB_PROFILES, so a job can never fall back to Retarded Hermes or an unplanned
    profile; the brief stays queued (ProfileRefused -> CONFIG-FAIL, never marked failed)."""
    raw = cfg.get("job_profile") if isinstance(cfg, dict) else None
    prof = raw.strip() if isinstance(raw, str) else ""
    if not prof:
        raise ProfileRefused("job_profile is required in worker config; refusing to fall back to the default profile")
    if prof.lower() == "default":
        raise ProfileRefused("job_profile 'default' is refused (would run jobs in Retarded Hermes); set a named profile")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", prof):
        raise ProfileRefused(f"job_profile {prof!r} is not a valid profile name")
    if prof not in ALLOWED_JOB_PROFILES:
        raise ProfileRefused(f"job_profile {prof!r} is not in the allowed job-profile allowlist "
                             f"{list(ALLOWED_JOB_PROFILES)}; refusing (brief stays queued)")
    return prof


# ---- [B7d] provider pins: B7b provider_spread.choose() -> one provider per swarm sub-job ---------------------
# The dispatcher writes inbox/<key>.pin.json next to the brief; start_job moves it into the job folder as
# provider_pin.json and build_hermes_cmd adds `--provider <cli> -m <model>` (never --api-key: keys stay in the
# profile key_env). Kept in sync with provider_spread._PINS by tests/test_b7d_provider_pin.py.
PROVIDER_PINS = {
    "openkodo": {"cli_provider": "openkodo", "cli_model": "deepseek-v4.1-flash-1214"},
    "opencode_go": {"cli_provider": "opencode-go", "cli_model": "deepseek-v4.1-flash"},
    "goat": {"cli_provider": "commandcode", "cli_model": "deepseek/deepseek-v4.1-flash"},
}
REFUSED_PROVIDERS = ("nebius",)  # Boss rule: never Nebius


def validate_provider_pin(pin) -> dict:
    """[B7d] Normalize + validate a pin dict; ValueError on Nebius, unknown provider, or CLI flags that do not
    match the provider's table entry (so a job can never launch on a provider nobody chose)."""
    if not isinstance(pin, dict):
        raise ValueError("provider_pin.json must be a JSON object")
    prov = str(pin.get("provider") or "").strip().lower()
    cp0 = str(pin.get("cli_provider") or "").lower(); cm0 = str(pin.get("cli_model") or "").lower()
    if prov in REFUSED_PROVIDERS or "nebius" in prov or "nebius" in cp0 or "nebius" in cm0:
        raise ValueError(f"provider pin {prov or pin!r} is refused: provider nebius is never allowed")
    if prov not in PROVIDER_PINS:
        raise ValueError(f"provider_pin.json: unknown provider {prov!r} (allowed: {', '.join(PROVIDER_PINS)})")
    want = PROVIDER_PINS[prov]
    out = dict(pin); out["provider"] = prov
    cp = str(out.get("cli_provider") or want["cli_provider"]).strip()
    cm = str(out.get("cli_model") or want["cli_model"]).strip()
    if (cp, cm) != (want["cli_provider"], want["cli_model"]):
        raise ValueError(f"provider_pin.json: {prov} pin must be --provider {want['cli_provider']} -m "
                         f"{want['cli_model']} (got --provider {cp} -m {cm})")
    out["cli_provider"], out["cli_model"] = cp, cm
    return out


def read_provider_pin(d):
    """[B7d] Provider pin for job folder d (d/provider_pin.json) or None; ValueError on an invalid pin."""
    p = Path(d) / "provider_pin.json"
    if not p.is_file():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
    except Exception as e:
        raise ValueError(f"provider_pin.json is not valid JSON: {e}")
    return validate_provider_pin(data)


def build_hermes_cmd(cfg: dict, brief_text: str, d) -> list:
    """Exact hermes argv for one job: always -p <job_profile> (never the default profile)."""
    prof = resolve_job_profile(cfg)
    # [ctx196] briefs over MAX_INLINE_BRIEF go through a prompt file (hermes chat --query-file) so the
    # full brief reaches the worker instead of being cut at 24,000 chars; shorter briefs keep the -z form.
    if len((brief_text or "").strip()) > MAX_INLINE_BRIEF:
        prompt_file = Path(d) / PROMPT_FILE_NAME
        cmd = list(cfg["hermes_cmd"]) + ["-p", prof, "chat", "--query-file", str(prompt_file), "--oneshot", "-Q"]
    else:
        cmd = list(cfg["hermes_cmd"]) + ["-p", prof, "-z", build_job_prompt(d, brief_text, cfg), "--usage-file", str(Path(d) / "usage.json")]
    pin = read_provider_pin(d)  # [B7d] dispatcher-chosen provider pin (swarm sub-jobs); None = router decides
    if pin:
        cmd += ["--provider", pin["cli_provider"], "-m", pin["cli_model"]]  # never --api-key: keys stay in the profile
    cmd += _b4_tooltrim_args(brief_text, getattr(d, "name", ""), cfg)  # [B4] per-job-type -t/-s trim; [] on any error
    cmd += _b5_reasoning_args(brief_text, getattr(d, "name", ""), cfg)  # [R1-B B4] --reasoning max for hard types; HoldJob on classification error
    _b5_assert_hard_max(getattr(d, "name", ""), brief_text, cmd, cfg)  # [R1-B B4] hard job can never go out without max
    return cmd


def start_job(key: str, brief: Path, cfg: dict) -> bool:
    if scar_busy(cfg) is not False:
        return False  # leave brief and sidecars together until admission is safe
    profile = resolve_job_profile(cfg)  # refuse empty/default BEFORE touching the brief or launching anything
    d = JOBS / key
    # [B7d] provider pin dropped by the dispatcher next to the brief: validate it BEFORE anything moves
    # (a bad pin raises ValueError -> brief stays queued in the inbox, nothing launches) then move it in.
    src_pin = brief.with_name(brief.stem + ".pin.json")
    if src_pin.is_file():
        try:
            validate_provider_pin(json.loads(src_pin.read_text(encoding="utf-8-sig")))
        except ValueError:
            raise
        except Exception as e:
            raise ValueError(f"provider_pin.json is not valid JSON: {e}")
        d.mkdir(parents=True, exist_ok=True)
        dst_pin = d / "provider_pin.json"
        if dst_pin.exists():
            dst_pin.unlink()
        shutil.move(str(src_pin), str(dst_pin))
    # [B7y] swarm child output sidecar dropped by the dispatcher next to the brief (absolute shared out dir +
    # declared outputs): validate BEFORE anything moves, then move it into the job folder for the exit hook.
    # [B7h] whether this job must verify accepted swarm inputs is decided from the key + brief (independent of the
    # optional sidecar). An unreadable brief cannot be classified: hold it (fail closed) rather than guess.
    try:
        brief_text = brief.read_text(encoding="utf-8", errors="replace")
    except Exception as e:
        raise ValueError(f"brief is not readable; cannot decide swarm input verification: {e}")
    inputs_why = swarm_inputs_required(key, brief_text)
    src_sc = brief.with_name(brief.stem + ".swarm.json")
    swarm_meta, swarm_meta_err = None, ""
    if src_sc.is_file():
        try:
            _meta = json.loads(src_sc.read_text(encoding="utf-8-sig"))
            if not isinstance(_meta, dict) or not (str(_meta.get("out_dir") or "").strip()
                                                   or isinstance(_meta.get("inputs"), list)):
                raise ValueError("swarm_child sidecar needs an out_dir or inputs")
        except ValueError:
            raise
        except Exception as e:
            raise ValueError(f"swarm_child sidecar is not valid JSON: {e}")
        d.mkdir(parents=True, exist_ok=True)
        dst_sc = d / SWARM_CHILD_META
        if dst_sc.exists():
            dst_sc.unlink()
        shutil.move(str(src_sc), str(dst_sc))
        swarm_meta = _meta  # [B7h] reuse the validated parse; never a silent optional re-read
    elif (d / SWARM_CHILD_META).exists():
        # retry after a hold: the sidecar was already moved into the job folder; read it strictly
        try:
            swarm_meta = json.loads((d / SWARM_CHILD_META).read_text(encoding="utf-8-sig"))
            if not isinstance(swarm_meta, dict):
                raise ValueError("not a JSON object")
        except Exception as e:
            swarm_meta, swarm_meta_err = None, f"{type(e).__name__}: {e}"
    if inputs_why:
        require_swarm_inputs(swarm_meta, inputs_why + (f"; sidecar error {swarm_meta_err}" if swarm_meta_err else ""))
    elif swarm_meta_err:
        raise ValueError(f"swarm_child sidecar in the job folder is unreadable ({swarm_meta_err}); holding the job")
    # [B7g] accepted swarm inputs are re-verified on THIS disk right before the job may read them: a delayed sync
    # that restored an older attempt's file (or added an obsolete one) fails the attempt instead of feeding it.
    _inputs_bad = verify_swarm_inputs(swarm_meta) if isinstance(swarm_meta, dict) else []
    if _inputs_bad:
        raise IOError("swarm inputs do not match their accepted outputs: " + ", ".join(_inputs_bad))
    # [R1-B B4] build + validate the command BEFORE moving the brief: a HoldJob leaves it queued in the inbox.
    cmd = build_hermes_cmd(cfg, brief_text, d)
    (d / "work").mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env["HERMES_HOME"] = cfg.get("hermes_home", r"C:\hermes\home")
    env["PYTHONIOENCODING"] = "utf-8"
    env["HERMES_DEVICE_ROUTER_JOB"] = key
    hard = brief_is_hard(brief_text)
    env.pop("HERMES_MANAGED_DIR", None)
    env.update({str(k): str(v) for k, v in (cfg.get("env") or {}).items()})
    busy = scar_busy(cfg)
    if busy is not False:
        reason = "Unreal or Blender running" if busy else "application probe failed"
        log(f"DEFER {key}: {reason}")
        return False
    dst_brief = d / "brief.md"
    if dst_brief.exists():
        dst_brief.unlink()  # retry after a hold: replace the previous copy
    shutil.move(str(brief), str(dst_brief))
    if "--query-file" in cmd:  # [ctx196] long brief: full prompt from file
        try:
            _ctx196_write_prompt_file(d, brief_text, cfg)
        except Exception as e:
            log(f"PROMPTFILE-ERR {key}: {e!r}; brief returned to inbox")
            LAUNCH_ATTEMPTS[key] = LAUNCH_ATTEMPTS.get(key, 0) + 1
            try:
                if dst_brief.exists() and not brief.exists():
                    shutil.move(str(dst_brief), str(brief))
            except Exception:
                pass
            return False
    out = err = None
    try:
        out = open(d / "output.txt", "wb"); err = open(d / "err.log", "wb")
        p = spawn_job_process(cmd, str(d / "work"), env, stdout=out, stderr=err)
    except Exception as e:
        # [lifecycle] launch failed before any process existed: put the brief back in the inbox so the
        # job is retried instead of being stranded in its job folder with no state file. The attempt is
        # counted per key so run_cycle can skip this brief and, after LAUNCH_FAIL_MAX tries, set it aside.
        log(f"START-LAUNCH-FAIL {key}: {type(e).__name__}: {e}; brief returned to inbox")
        LAUNCH_ATTEMPTS[key] = LAUNCH_ATTEMPTS.get(key, 0) + 1
        try:
            if dst_brief.exists() and not brief.exists():
                shutil.move(str(dst_brief), str(brief))
        except Exception:
            pass
        return False
    finally:
        for fh in (out, err):
            try:
                if fh:
                    fh.close()
            except Exception:
                pass
    try:
        job_attached = attach_process_job(key, p.pid)
        save_json(STATE / f"{key}.json", {"state": "running", "pid": p.pid, "started": time.time(), "ram_at_start": ram_pct(),
                                          "worker_pid": os.getpid(), "profile": profile, "job_object": job_attached})
    except Exception as e:
        # never leave a launched process behind with no state file: kill it and requeue the brief
        log(f"START-STATE-FAIL {key}: {type(e).__name__}: {e}; killing process and returning brief to inbox")
        LAUNCH_ATTEMPTS[key] = LAUNCH_ATTEMPTS.get(key, 0) + 1
        try:
            close_process_job(key)
            p.kill()
        except Exception:
            pass
        try:
            if dst_brief.exists() and not brief.exists():
                shutil.move(str(dst_brief), str(brief))
        except Exception:
            pass
        return False
    init_heartbeat(key)
    _record_job_tree(key, p.pid, snapshot=False)
    LAUNCH_ATTEMPTS.pop(key, None)
    RUNNING[key] = p
    RUNNING_META[key] = {"cfg": cfg, "cmd": cmd, "cwd": str(d / "work"), "env": env, "d": d, "profile": profile}  # [B5] fallback retry
    schedule_job_title(key, env["HERMES_HOME"], time.time())
    log(f"START {key} pid={p.pid} ram={ram_pct()}% difficulty={'hard' if hard else 'easy'} profile={profile}")
    return True


def print_cmd(argv: list) -> int:
    """Dry-run: print the exact hermes argv for a brief without creating folders, moving files or launching."""
    if "--print-cmd" not in argv:
        return 2
    i = argv.index("--print-cmd")
    if i + 1 >= len(argv):
        print("usage: worker.py --print-cmd <brief.md|brief text> [--config worker.json]")
        return 2
    arg = argv[i + 1]
    cfg_path = CFG
    if "--config" in argv:
        try:
            cfg_path = Path(argv[argv.index("--config") + 1])
        except Exception:
            print("usage: worker.py --print-cmd <brief.md|brief text> [--config worker.json]")
            return 2
    cfg_data = load_json(cfg_path, None)
    if not isinstance(cfg_data, dict):
        print(json.dumps({"error": f"cannot read worker config {cfg_path}"}))
        return 1
    p = Path(arg)
    try:
        if p.is_file():
            brief_text = p.read_text(encoding="utf-8", errors="replace")
            key = p.stem
        else:
            brief_text = arg
            key = "print-cmd"
    except OSError:
        brief_text = arg
        key = "print-cmd"
    try:
        cmd = build_hermes_cmd(cfg_data, brief_text, JOBS / key)
        prof = resolve_job_profile(cfg_data)
    except Exception as e:
        print(json.dumps({"error": str(e), "config": str(cfg_path), "dry_run": True}, indent=1))
        return 1
    print(json.dumps({"dry_run": True, "config": str(cfg_path), "job_profile": prof,
                      "tools_dir": _b4_tools_dir(cfg_data),
                      "difficulty": "hard" if brief_is_hard(brief_text) else "easy",
                      "argv": cmd, "command": subprocess.list2cmdline(cmd)}, indent=1))
    return 0


TREE_SNAP_EVERY_S = 30.0
_TREE_SNAP: dict = {}  # key -> last tree snapshot time (throttle for adopted-job snapshots)
TREE_CTIME_TOL_S = 2.0  # recorded pid must still have (about) the same creation time: guards against PID reuse


def _snapshot_tree(root) -> list:
    """[[pid, create_time], ...] of root and every live descendant right now (Windows only).
    Uses psutil when available, else PowerShell CIM. Empty list on any error."""
    try:
        root = int(root or 0)
    except Exception:
        root = 0
    if not root or os.name != "nt":
        return []
    if psutil is not None:
        try:
            procs = list(psutil.process_iter(["pid", "ppid", "create_time"]))
            children, times = {}, {}
            for p in procs:
                try:
                    info = p.info
                    pid = int(info.get("pid") or 0)
                    ppid = int(info.get("ppid") or 0)
                    times[pid] = round(float(info.get("create_time") or 0), 3)
                except Exception:
                    continue
                children.setdefault(ppid, []).append(pid)
            seen = {root}
            stack = [root]
            while stack:
                cur = stack.pop()
                for c in children.get(cur, ()):
                    if c not in seen:
                        seen.add(c)
                        stack.append(c)
            return [[pid, times.get(pid, 0.0)] for pid in sorted(seen)]
        except Exception:
            return []
    ps = ("$ErrorActionPreference='SilentlyContinue'; $root=" + str(root) + "; "
          "$all=@(Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,CreationDate); "
          "$set=@{}; $set[$root]=$true; $ch=$true; while($ch){ $ch=$false; foreach($p in $all){ "
          "$pp=[int]$p.ParentProcessId; $id=[int]$p.ProcessId; "
          "if($pp -ne 0 -and $set.ContainsKey($pp) -and -not $set.ContainsKey($id)){ $set[$id]=$true; $ch=$true } } }; "
          "$epoch=(New-Object DateTime(1970,1,1,0,0,0,[DateTimeKind]::Utc)); "
          "foreach($p in $all){ $id=[int]$p.ProcessId; if($set.ContainsKey($id)){ $cd=$p.CreationDate; "
          "if($cd -isnot [datetime]){ $cd=[Management.ManagementDateTimeConverter]::ToDateTime([string]$cd) }; "
          "$ct=$cd.ToUniversalTime().Subtract($epoch).TotalSeconds; "
          "Write-Output ('{0} {1}' -f $id, [math]::Round($ct,3)) } }")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=60)
        out = []
        for line in (r.stdout or "").splitlines():
            parts = line.split()
            if len(parts) == 2:
                try:
                    out.append([int(parts[0]), float(parts[1])])
                except Exception:
                    pass
        return out
    except Exception:
        return []


def _job_tree(key: str) -> list:
    """Recorded [[pid, create_time], ...] for this key's process tree (state file 'tree')."""
    try:
        s = load_json(STATE / f"{key}.json", {})
        tree = s.get("tree") if isinstance(s, dict) else None
        out = []
        if isinstance(tree, list):
            for item in tree:
                try:
                    if isinstance(item, (list, tuple)) and len(item) == 2:
                        out.append([int(item[0]), float(item[1] or 0)])
                except Exception:
                    pass
        return out
    except Exception:
        return []


def _record_job_tree(key: str, pid, snapshot: bool = True) -> list:
    """Merge a snapshot of this job's live process tree into its state file ('tree'). An adopted job
    has no job object handle, so if its root exits before cleanup, its recorded descendants (pid +
    creation time) are what still identifies the orphans safely. The full snapshot costs a CIM query
    when psutil is missing, so start_job records only the root pid (snapshot=False) and the full tree
    is taken at adoption and refreshed while the adopted root is alive. Limitation: a descendant
    spawned after the last snapshot is only caught by the job-folder executable rule; a root that
    exits while the worker is down (before adoption) leaves only the last recorded tree."""
    if snapshot:
        snap = _snapshot_tree(pid)
    else:
        try:
            snap = [[int(pid), 0.0]] if pid else []
        except Exception:
            snap = []
    _TREE_SNAP[key] = time.time()
    if not snap:
        return _job_tree(key)
    try:
        p = STATE / f"{key}.json"
        s = load_json(p, {})
        if not isinstance(s, dict):
            return []
        old = s.get("tree") if isinstance(s.get("tree"), list) else []
        merged = {}
        for item in list(old) + list(snap):
            try:
                k = int(item[0])
            except Exception:
                continue
            try:
                t = float(item[1] or 0)
            except Exception:
                t = 0.0
            if k not in merged or t:
                merged[k] = t
        new = [[k, merged[k]] for k in sorted(merged)]
        if new != old:
            s["tree"] = new
            save_json(p, s)
        return new
    except Exception:
        return _job_tree(key)


def _reap_with_psutil(root: int, excl: list, m1: str, m2: str, tree=None) -> int:
    """Fast path of reap_job_python when psutil is available (same ownership rules as the PowerShell
    fallback): own root pid + descendants, recorded tree pids whose creation time still matches, or
    executable path inside the job folder; never anything in excl or descended from excl, never this
    process."""
    me = os.getpid()
    try:
        procs = list(psutil.process_iter(["pid", "ppid", "exe", "create_time"]))
    except Exception:
        return 0
    children = {}
    by_pid = {}
    for p in procs:
        try:
            info = p.info
            pid = int(info.get("pid") or 0)
            ppid = int(info.get("ppid") or 0)
        except Exception:
            continue
        by_pid[pid] = info
        children.setdefault(ppid, []).append(pid)
    def desc(seeds):
        seen = set(int(s) for s in seeds if s)
        stack = list(seen)
        while stack:
            cur = stack.pop()
            for c in children.get(cur, ()):
                if c not in seen:
                    seen.add(c)
                    stack.append(c)
        return seen
    own_seeds = set([root] if root else [])
    for item in (tree or []):
        try:
            tpid, tct = int(item[0]), float(item[1] or 0)
        except Exception:
            continue
        info = by_pid.get(tpid)
        if info is not None:
            try:
                if not tct or abs(float(info.get("create_time") or 0) - tct) <= TREE_CTIME_TOL_S:
                    own_seeds.add(tpid)
            except Exception:
                pass
    own = desc(own_seeds)
    blocked = desc(excl) | {me}
    targets = []
    for pid, info in by_pid.items():
        if pid == me or pid in blocked:
            continue
        exe = (info.get("exe") or "").casefold()
        if pid in own or (exe and (exe.startswith(m1) or exe.startswith(m2))):
            targets.append(pid)
    n = 0
    for pid in targets:
        try:
            psutil.Process(pid).kill()
            n += 1
        except Exception:
            pass
    return n


def _sweep_excluded_roots(key: str) -> list:
    """PIDs of every OTHER running or adopted job: in-memory RUNNING/ADOPTED entries plus live
    'running' state files on disk. Their processes and descendants are never touched by this key's sweep."""
    roots = set()
    for k, p in list(RUNNING.items()):
        if k != key:
            pid = getattr(p, "pid", p)
            try:
                if pid:
                    roots.add(int(pid))
            except Exception:
                pass
    for k, pid in list(ADOPTED.items()):
        if k != key:
            try:
                if pid:
                    roots.add(int(pid))
            except Exception:
                pass
    try:
        for f in STATE.glob("*.json"):
            if f.stem == key:
                continue
            s = load_json(f, {})
            if isinstance(s, dict) and s.get("state") == "running":
                if s.get("pid"):
                    try:
                        roots.add(int(s["pid"]))
                    except Exception:
                        pass
                tree = s.get("tree")
                if isinstance(tree, list):
                    for item in tree:
                        try:
                            roots.add(int(item[0]))
                        except Exception:
                            pass
    except Exception:
        pass
    return sorted(roots)


def reap_job_python(key: str, pid=None) -> int:
    """Owner-scoped fallback sweep for jobs the worker did not launch itself (adopted after a restart) or
    where the job object could not be attached. Kills only processes that BELONG to this job:
    the recorded root pid and its descendants (process tree) or executables inside this job's folder.
    Also kills recorded tree descendants (pid + matching creation time) after the root has exited.
    Never matches a bare argument mention (another job's brief may name this folder), never a key
    substring, and never the PIDs or descendants of any other running/adopted job (their memory entries,
    live 'running' state files or recorded trees). Returns the number of processes stopped."""
    try:
        if os.name != "nt":
            return 0
        if pid is None:
            s = load_json(STATE / f"{key}.json", {})
            pid = s.get("pid") if isinstance(s, dict) else None
        try:
            root = int(pid or 0)
        except Exception:
            root = 0
        tree = _job_tree(key)
        excl = [x for x in _sweep_excluded_roots(key) if x != root]
        m1 = str(JOBS / key) + os.sep
        m2 = m1.replace("\\", "/")
        if psutil is not None:
            return _reap_with_psutil(root, excl, m1.casefold(), m2.casefold(), tree)
        excl_ps = "@(" + ",".join(str(x) for x in excl) + ")"
        tree_ps = "@(" + ",".join("(@(%d,%.3f))" % (int(t[0]), float(t[1] or 0)) for t in tree) + ")"
        # $PID excludes this PowerShell process itself: its own command line carries the marker text.
        ps = ("$ErrorActionPreference='SilentlyContinue'; $me=$PID; "
              "$m1='" + m1.replace("'", "''") + "'; $m2='" + m2.replace("'", "''") + "'; "
              f"$root={root}; $excl={excl_ps}; $tree={tree_ps}; "
              "$epoch=(New-Object DateTime(1970,1,1,0,0,0,[DateTimeKind]::Utc)); "
              "$all=@(Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,ExecutablePath,CommandLine,CreationDate); "
              "function Desc($seeds){ $set=@{}; foreach($s in $seeds){ if($s -and ([int]$s) -ne 0){ $set[[int]$s]=$true } }; "
              "$ch=$true; while($ch){ $ch=$false; foreach($p in $all){ $pp=[int]$p.ParentProcessId; $id=[int]$p.ProcessId; "
              "if($pp -ne 0 -and $set.ContainsKey($pp) -and -not $set.ContainsKey($id)){ $set[$id]=$true; $ch=$true } } }; return $set }; "
              "$own=Desc @($root); "
              "foreach($t in $tree){ $tid=[int]$t[0]; $tct=[double]$t[1]; "
              "$tp=$all | Where-Object { [int]$_.ProcessId -eq $tid } | Select-Object -First 1; "
              "if($tp){ $cd=$tp.CreationDate; if($cd -isnot [datetime]){ $cd=[Management.ManagementDateTimeConverter]::ToDateTime([string]$cd) }; "
              "$ct=$cd.ToUniversalTime().Subtract($epoch).TotalSeconds; "
              "if($tct -eq 0 -or [math]::Abs($ct-$tct) -le 2){ $own[$tid]=$true } } }; "
              "$own=Desc @($own.Keys); $ex=Desc $excl; "
              "$procs=@($all | Where-Object { $id=[int]$_.ProcessId; $id -ne $me -and -not $ex.ContainsKey($id) -and ("
              "$own.ContainsKey($id) -or ($_.ExecutablePath -and ($_.ExecutablePath.StartsWith($m1,[StringComparison]::OrdinalIgnoreCase) -or "
              "$_.ExecutablePath.StartsWith($m2,[StringComparison]::OrdinalIgnoreCase))) ) }); "
              "$n=$procs.Count; foreach ($p in $procs) { Stop-Process -Id $p.ProcessId -Force }; "
              "Write-Output $n")
        # 60s: Get-CimInstance can take 25s+ on a loaded host; a 20s timeout made the sweep silently return 0.
        r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=60)
        try:
            return int((r.stdout or "").strip().splitlines()[-1] or 0)
        except Exception:
            return 0
    except Exception:
        return 0


def cleanup_job_processes(key: str, pid=None, sweep=None) -> dict:
    """Release every child process of a finished job and record what was cleaned. The job object covers
    jobs this worker launched (instant, whole tree); the exact-path sweep is the fallback for adopted
    jobs or when attach failed."""
    job_closed = close_process_job(key)
    if sweep is None:
        sweep = not job_closed
    swept = reap_job_python(key, pid) if sweep else 0
    return {"job_object": job_closed, "swept": swept}


def finalize_running_job(key: str, rc) -> None:
    """A launched job process exited: handle reasoning hold/retry, kill leftover children, record state."""
    s = load_json(STATE / f"{key}.json", {})
    if rc != 0 and _b5_hold_after_reject(key, s):
        return
    if rc != 0 and s.get("state") == "held":
        cleanup = cleanup_job_processes(key, s.get("pid"))
        s.update({"cleanup": cleanup, "ram_at_end": ram_pct()})
        save_json(STATE / f"{key}.json", s)
        RUNNING.pop(key, None)
        RUNNING_META.pop(key, None)
        forget_heartbeat(key)
        log(f"HELD {key} cleanup={cleanup} ram={s.get('ram_at_end')}%")
        return
    cleanup = cleanup_job_processes(key, s.get("pid"))
    s.update({"state": "done" if rc == 0 else "failed", "exit": rc, "ended": time.time(),
              "cleanup": cleanup, "ram_at_end": ram_pct()})
    try:
        finish_swarm_io(key, s)  # [B7y] publish planner swarm.json / collect child outputs to the shared folder
    except Exception as e:
        log(f"SWARM-IO-ERR {key}: {type(e).__name__}: {e}")
    try:
        save_json(STATE / f"{key}.json", s)
    except Exception:
        # keep the key in RUNNING so report() keeps showing it running and a later cycle retries the save
        raise
    RUNNING.pop(key, None)
    RUNNING_META.pop(key, None)
    forget_heartbeat(key)
    log(f"END {key} exit={rc} cleanup={cleanup} ram={s.get('ram_at_end')}%")
    _ctx196b_write_long_usage(key, s)  # [ctx196b] long-brief jobs: usage.json from state.db
    try:
        title_job_sessions(key, load_json(CFG, {}).get("hermes_home", r"C:\hermes\home"), float(s.get("started") or time.time()))
    except Exception:
        pass


def finalize_adopted_job(key: str, pid) -> None:
    """An adopted job's process is gone: clean up its leftover child tree, record state, release RAM."""
    s = load_json(STATE / f"{key}.json", {})
    cleanup = cleanup_job_processes(key, pid, sweep=True)
    ADOPTED.pop(key, None)
    forget_heartbeat(key)
    s.update({"state": "done", "exit": s.get("exit"), "ended": time.time(), "adopted": True,
              "cleanup": cleanup, "ram_at_end": ram_pct()})
    try:
        finish_swarm_io(key, s)  # [B7y] same handoff/collection for an adopted job
    except Exception as e:
        log(f"SWARM-IO-ERR {key}: {type(e).__name__}: {e}")
    save_json(STATE / f"{key}.json", s)
    log(f"END {key} (adopted, exit unknown) cleanup={cleanup} ram={s.get('ram_at_end')}%")
    _ctx196b_write_long_usage(key, s)  # [ctx196b] long-brief jobs: usage.json from state.db
    try:
        title_job_sessions(key, load_json(CFG, {}).get("hermes_home", r"C:\hermes\home"), float(s.get("started") or time.time()))
    except Exception:
        pass


def reconcile_dead_states() -> list:
    """Worker restart reconciliation: a state file left 'running' by a dead worker whose job pid is also
    gone is persisted as 'lost' on disk (report() only said lost in memory) and its leftover children
    are swept, so the job never sits in 'running' forever and its RAM is released."""
    fixed = []
    for f in STATE.glob("*.json"):
        s = load_json(f, {})
        if not isinstance(s, dict) or s.get("state") != "running":
            continue
        pid = s.get("pid")
        if pid_alive(pid):
            continue
        key = f.stem
        cleanup = cleanup_job_processes(key, pid, sweep=True)
        s.update({"state": "lost", "ended": s.get("ended") or time.time(),
                  "error": s.get("error") or "job process exited while the worker was down; result not recorded",
                  "cleanup": cleanup, "ram_at_end": ram_pct()})
        save_json(f, s)
        forget_heartbeat(key)
        log(f"LOST {key} pid={pid}: process gone before adoption cleanup={cleanup}")
        fixed.append(key)
    return fixed


def poll_running() -> None:
    for key, p in list(RUNNING.items()):
        try:
            rc = p.poll()
            if rc is not None:
                finalize_running_job(key, rc)
        except Exception as e:
            log(f"FINALIZE-ERR {key}: {type(e).__name__}: {e}")


def poll_adopted() -> None:
    for key, pid in list(ADOPTED.items()):
        try:
            if not pid_alive(pid):
                finalize_adopted_job(key, pid)
            elif time.time() - _TREE_SNAP.get(key, 0) >= TREE_SNAP_EVERY_S:
                # refresh the recorded tree while the adopted root is alive, so children it spawned
                # after adoption are still identified if the root exits before cleanup
                _record_job_tree(key, pid)
        except Exception as e:
            log(f"ADOPT-FINALIZE-ERR {key}: {type(e).__name__}: {e}")


def set_aside_failed_brief(key: str, brief: Path, reason: str) -> None:
    """A brief that failed to launch every attempt gets a terminal failed state and is moved to
    inbox/set-aside (never deleted) so it stops blocking the briefs behind it. Not read again because
    run_cycle only globs *.md directly under the inbox."""
    save_json(STATE / f"{key}.json", {"state": "failed", "exit": -1, "error": reason[:300], "ended": time.time()})
    aside = INBOX / "set-aside"
    aside.mkdir(parents=True, exist_ok=True)
    dst = aside / brief.name
    try:
        if dst.exists():
            dst.unlink()
        shutil.move(str(brief), str(dst))
    except Exception as e:
        log(f"SET-ASIDE-ERR {key}: {type(e).__name__}: {e}")
    LAUNCH_ATTEMPTS.pop(key, None)
    log(f"LAUNCH-GIVEUP {key}: {reason}; brief set aside at {dst}")


_CFG_OK = None


def run_cycle() -> None:
    """One worker loop pass. Any error is logged and the loop keeps running (no silent worker death)."""
    global _CFG_OK
    cfg = load_json(CFG, {})
    try:
        resolve_job_profile(cfg)
        if _CFG_OK is False:
            log("CONFIG-OK job_profile restored")
        _CFG_OK = True
    except Exception as e:
        # F3-3: refuse to run new jobs without a named profile; keep reaping running jobs, leave inbox queued
        if _CFG_OK is not False:
            log(f"CONFIG-FAIL {e}; no new jobs will start until job_profile is set")
        _CFG_OK = False
    cfg_ok = _CFG_OK
    try:
        save_json(BASE / "heartbeat.json", {**busy_fields(cfg), "at": time.time(), "pid": os.getpid(), "ram": ram_pct(), "running": len(RUNNING) + len(ADOPTED)})
    except Exception:
        pass
    try:
        maintain_heartbeats()
    except Exception:
        pass
    poll_running()
    poll_adopted()
    if cfg_ok and not (BASE / "WORKER-STOP").exists() and cfg.get("hermes_cmd"):
        try:
            briefs = sorted(INBOX.glob("*.md"), key=lambda f: f.stat().st_mtime)
        except OSError as e:
            log(f"INBOX-ERR {type(e).__name__}: {e}")
            briefs = []
        for b in briefs:
            _hs = load_json(STATE / f"{b.stem}.json", {})
            if isinstance(_hs, dict) and _hs.get("state") == "held" and float(_hs.get("retry_after") or 0) > time.time():
                continue  # [R1-B B4] held (max reasoning unavailable): retry only after the backoff
            before = LAUNCH_ATTEMPTS.get(b.stem, 0)
            try:
                ok = start_job(b.stem, b, cfg)
            except HoldJob as e:
                # [R1-B B4] classification/reasoning requirement cannot be met: brief stays queued, nothing marked failed
                if time.time() - _B5_HOLD_LOGGED.get(b.stem, 0) > 60:
                    log(f"REASONING-HOLD {b.stem}: {e}; brief stays queued")
                    _B5_HOLD_LOGGED[b.stem] = time.time()
                break
            except ProfileRefused as e:
                # F3-3 profile refusal: never mark the job failed or delete its brief; leave it queued
                log(f"CONFIG-FAIL {b.stem}: {e}; brief stays queued")
                break
            except SwarmInputHold as e:
                # swarm inputs not ready: brief stays queued as a HOLD (never counted), later briefs may still start
                if time.time() - _B5_HOLD_LOGGED.get(b.stem, 0) > 60:
                    log(f"SWARM-HOLD {b.stem}: {e}; brief stays queued")
                    _B5_HOLD_LOGGED[b.stem] = time.time()
                continue
            except Exception as e:
                # unexpected exception from start_job: count it per key exactly like a launch failure
                # (a transient locked file or disk fault must not shelve a good brief); only after
                # LAUNCH_FAIL_MAX tries get a failed state and set the brief aside, and keep looking
                # at the briefs behind it meanwhile.
                log(f"START-FAIL {b.stem}: {e!r}")
                LAUNCH_ATTEMPTS[b.stem] = LAUNCH_ATTEMPTS.get(b.stem, 0) + 1
                n = LAUNCH_ATTEMPTS.get(b.stem, 0)
                if n >= LAUNCH_FAIL_MAX:
                    try:
                        set_aside_failed_brief(b.stem, b, f"start failed {n} times: {e!r}")
                    except Exception as e2:
                        log(f"START-FAIL-ASIDE-ERR {b.stem}: {type(e2).__name__}: {e2}")
                continue  # this brief is specific-broken; keep looking at the others
            if ok:
                LAUNCH_ATTEMPTS.pop(b.stem, None)
                continue
            # start_job returned False: a counted launch failure is specific to this brief and must not
            # block the briefs behind it; an uncounted False (Scar busy, defer) leaves the queue alone.
            n = LAUNCH_ATTEMPTS.get(b.stem, 0)
            if n <= before:
                break  # uncounted False (Scar busy, defer): leave the queue alone
            if n >= LAUNCH_FAIL_MAX:
                try:
                    set_aside_failed_brief(b.stem, b, f"launch failed {n} times")
                except Exception as e:
                    log(f"LAUNCH-GIVEUP-ERR {b.stem}: {type(e).__name__}: {e}")
            continue


_LAST_CLEAN = 0.0


def cleanup_old_job_folders() -> None:
    global _LAST_CLEAN
    if time.time() - _LAST_CLEAN <= 3600:
        return
    _LAST_CLEAN = time.time()
    for f in STATE.glob("*.json"):
        try:
            if time.time() - f.stat().st_mtime > 3 * 86400:
                if f.stem in RUNNING or f.stem in ADOPTED:
                    continue  # never delete a live job's state or folder
                f.unlink()
                shutil.rmtree(JOBS / f.stem, ignore_errors=True)
        except Exception:
            pass


def adopt_running_jobs() -> list:
    """Startup adoption: a 'running' state file whose recorded pid is still alive came from an earlier
    worker process. Because job objects no longer kill on close, that process survived the worker exit
    and is taken over here instead of being marked lost."""
    adopted = []
    for f in STATE.glob("*.json"):
        s = load_json(f, {})
        if isinstance(s, dict) and s.get("state") == "running" and pid_alive(s.get("pid", 0)):
            ADOPTED[f.stem] = s.get("pid"); s["worker_pid"] = os.getpid(); save_json(f, s)
            init_heartbeat(f.stem, age_from_activity=True)
            _record_job_tree(f.stem, s.get("pid"))
            log(f"ADOPT {f.stem} pid={s.get('pid')}")
            adopted.append(f.stem)
    return adopted


def loop() -> None:
    log("worker started pid=%d" % os.getpid())
    adopt_running_jobs()
    try:
        reconcile_dead_states()
    except Exception as e:
        log(f"RECONCILE-ERR {type(e).__name__}: {e}")
    while True:
        try:
            run_cycle()
        except Exception as e:
            log(f"LOOP-ERR {type(e).__name__}: {e}")
        try:
            cleanup_old_job_folders()
        except Exception:
            pass
        time.sleep(3)


if __name__ == "__main__":
    if "--report" in sys.argv:
        print(json.dumps(report()))
    elif "--print-cmd" in sys.argv:
        sys.exit(print_cmd(sys.argv[1:]))
    else:
        lock = BASE / "worker.pid"
        old = load_json(lock, {})
        if old.get("pid") and old.get("pid") != os.getpid() and pid_alive(old.get("pid")):
            sys.exit(0)  # already running
        save_json(lock, {"pid": os.getpid()})
        loop()
