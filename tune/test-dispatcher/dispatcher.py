# TEST COPY (hermes tuning) - points only at C:\AI\shared\jobs-tune and the hermes-tune profile on the NUC.
r"""device-router dispatcher (NUC only). One brain, three sets of hands.

Queue: drop a brief (markdown) into C:\AI\shared\jobs-tune\queue\<name>.md  (Syncthing folder ai-projects, so a brief
dropped on any machine reaches the NUC). Optional header lines at the very top of the brief:
    difficulty: hard | easy      (default: hard if the brief mentions game/code/build/playwright..., else easy)
    review: yes | no             (optional extra reviewer pass only; NEVER disables the done.json gate - every job
                                  runs the mandatory hermes-done/1 gate; default yes for hard, no for easy)
    notify: yes | no             (Slack start/result posts in #retard-hermes; default yes)
F3-5 supervision (Batch C3): startup logs pid + first 12 hex of sha256 for dispatcher.py and config.json; every
main-loop tick measures its duration, writes C:\AI\shared\hermes-tuning\test-dispatcher\dispatcher-heartbeat.json
(at, last_tick, tick_s, ticks, pid, shas, recent_tick_s last 200) and logs "TICK <s> ticks=N p95=<s>"; the tool
tune\tools\dispatcher-health.py exits 1 when the heartbeat is older than 60 s; run() clamps every synchronous
call (Slack, SSH, scp, worker --report) to 15 s and Slack sends run in a background daemon thread. The worker's
own heartbeat.json is untouched (worker.py owns it); dispatcher-heartbeat.json is the dispatcher liveness file.
Routing (config.json, all values editable live):
  * NUC takes the job while its RAM < devices.nuc.ram_gate_pct (80).
  * Otherwise overflow by difficulty: hard -> Scar first, easy -> Acer first (difficulty_map). A laptop takes a job
    while its RAM < its gate (85) and it is online; if the preferred one is over/offline, the other one is used.
  * R1-U/R2-U Unreal exception (Boss 07:33 PT Dec 17): Unreal jobs go NUC -> Scar -> Acer last resort (easy Unreal
    only; hard never on the Acer). Detection (R2-U: engine names any case, negative flag never overrides definitive
    markers, child inherits from an Unreal parent) and exact rules are in the R1-U/R2-U block near the routing core.
  * F3-4 replaced the old settle wait: a launch's expected RAM% is added as pending (up to settle_s, 20 s, while the
    reading predates it), and the next job is checked against RAM% + its cost + pending.
  * Optional max_jobs per device (null = off). If every device is over its gate, the job waits in the queue.
Results: C:\AI\shared\jobs-tune\<id>\ (brief.md, status.json, result.md, output.txt, usage.json, review.md).
Failures / lost / offline devices: re-queued up to max_retries (2). Kill switch: config.json "enabled": false
or the file C:\AI\shared\hermes-tuning\test-dispatcher\STOP (running jobs finish, nothing new starts).
Model choice is NOT made here: every machine runs the same refusal-router plugin (synced), OpenKodo first.
Done.json gate: EVERY completed job goes to needs-review and through gate_check, regardless of the brief's
"review:" header (review:no only skips an optional extra reviewer pass, never the 9+/5-loop gate). Legacy = job
queued before the gate went live (queued_at < gate_since, epoch seconds). gate_since comes from dispatcher-state.json
when present; else config.json "gate_since" only when it is a number (the shipped test config has null); else the
current time - so at a live merge the first start of this code writes the ACTUAL cutover time and persists it in
dispatcher-state.json, and later starts reuse that exact value. The hermes-done/1 contract marker is informational
only: a missing marker alone does NOT make a job legacy.
Every brief intaken gets the full hermes-done/1 completion contract appended (inject_completion_contract), whatever
the original brief says, so the job knows exactly which done.json fields the gate checks.

Routing core (Batch C1, audit F3-4 / F3-6 / F3-7 / E-6). Every feature has a config key with a safe default:
  * F3-4 projected RAM: projected = current RAM% + ram_cost_pct[type] + pending, where pending = ram_cost_pct of jobs
    already launched on that device inside the settle window (settle_s) whose RAM is not yet in the reading. A device is
    eligible only if projected < ram_gate_pct (nuc 80, laptops 85) AND the RAM still free at that projection is >=
    reserve_gb (default 2 GB for gateway + dispatcher). Device size = report "ram_gb"/"total_gb", else
    devices.<name>.ram_gb, else 16. Blocked jobs stay queued with hold_reason.
  * F3-6 provider health (read-only usage files; never Nebius, never uncensored): all_limited when OpenKodo
    (cost-footer usage-openkodo.json: h5/d7/plan >= 100), OpenCode Go (cost-footer usage-opencode.json: fiveHour /
    weekly / monthly percent >= 100 or a limited status) AND GOAT (refusal-router usage-state-commandcode.json:
    real.*.exceeded true or credits >= cap, or forced window in the future) are all limited, or the router's
    limit-state-<name>.json (refusal-router) has until > now. A missing or stale file (older than provider_stale_s) is
    "provider health unknown" and never blocks. All limited -> job stays queued with hold reason "all providers limited".
    No provider switching by clock ever happens here.
  * F3-7 types, priorities, retries: brief headers type: design|prototype|build|polish|packaging|writing|research|
    coding|review|ops, priority: high|normal|low (default normal), urgent: yes|no. Without a valid type header job_type()
    falls back to the kind header, then the game build rule, else "coding" (tuning jobs: difficulty hard without a game
    build kind are coding = not heavy and never peak-held). Queue order = priority (high, normal, low), then queued_at
    (FIFO), then id. Retry classes (classify_failure): limit (provider limited / 429 / quota) -> wait limit_retry_s and
    retry later, never counts against max_attempts; infra (worker died, ssh failed, crash with no output, job vanished,
    stalled, timeout, device offline) -> requeue and avoid the failed device for infra_avoid_s so it retries on another
    eligible device; quality (gate fail) -> the existing review() fix loop.
  * ROUTE log: one line per routing decision in dispatcher.log, e.g.
    "ROUTE <id> type=build prio=normal -> nuc | nuc ram 72% projected 77% < 80 | scar offline | reason=ok"
    logged when the decision or reason changes, and always immediately before every START line.
  * R1-C C1 result copies: pull_results() is the only call path exempt from the 15 s cap; it uses a size-aware
    timeout (transfer_timeout: base 120 s + bytes/1 MiB/s, max 7200 s), copies to <name>.part staging, verifies
    file count + exact per-file sizes, retries (transfer_retries) and never delivers a partial copy (collect()
    requeues on an incomplete delivery instead of marking the job done).
  * R1-C C4 hard never on Acer: HARD_NEVER_DEVICES = ("acer",) is filtered out of route_order() for hard jobs
    whatever config/overflow_order/difficulty_map says, device_check() refuses it, launch() refuses a direct
    hard->acer launch, and DEFAULT_CFG overflow_order hard is ["scar"] (easy ["acer","scar"]).
  * R1-U/R2-U Unreal rule (Boss 07:33 PT Dec 17): any Unreal job or sub-job (detect_unreal/is_unreal_job: brief header
    "unreal: yes", kind containing "unreal", or a clear marker - .uproject/.uplugin, UE4/UE5, "Unreal Engine",
    "Unreal Editor", "Unreal 4/5", "Unreal C++", "Unreal Blueprint", UnrealEditor/UnrealBuildTool/UnrealPak/RunUAT/
    BuildCookRun, cook/package near Unreal/UE5 - engine names matched in ANY case with word boundaries; bare
    lowercase "unreal" prose stays excluded) routes NUC first (under gate), then Scar (under gate), and the Acer ONLY
    as a last resort for an EASY Unreal job when NUC and Scar are both ineligible (offline/worker down/over RAM
    gate/max_jobs/avoid). Hard Unreal jobs never go to the Acer. R2-U: an explicit "unreal: no"/false flag never
    overrides definitive Unreal evidence (.uproject/.uplugin, kind containing unreal, engine markers): the job is
    treated as Unreal and a WARNING is logged. Child job of an Unreal parent inherits unreal: true -
    is_unreal_job(child, parent=parent_job). The order is UNREAL_ORDER in route_order() and needs no config key;
    retries, infra requeues, offline rerouting and laptop-to-laptop overflow re-enter the same route(). Swarm
    children (B7) use the same router: is_unreal_job(child, parent=parent_job) (or "unreal": true / kind containing
    unreal), or create it with make_job(..., parent=parent_job) from its brief text; ROUTE lines for Unreal jobs
    carry unreal=yes.
  * E-6 peak-aware scheduling: peak = Mon-Fri 01:00-04:00 and 06:00-10:00 UTC (= 5-8 PM and 10 PM-2 AM Pacific, i.e.
    Sunday 5 PM through Friday 2 AM PT, the UTC day offset handled by evaluating the fixed UTC windows). Weekends are
    off-peak all day. Fixed PST rule documented here instead of zoneinfo: Pacific is UTC-8 in December/January; if the
    windows are ever needed in PDT, shift peak_windows_utc to [[0,3],[5,9]] in config.json (no code change). With peak_hold_enabled true (DEFAULT FALSE in the test config) a NEW heavy job (heavy_types:
    design, prototype, build, polish) is held during peak unless >= peak_min_offpeak (0.70) of its expected_minutes[type]
    falls in off-peak; brief header urgent: yes bypasses the hold. Running jobs continue; providers never change.
"""
import uuid
import base64, ctypes, datetime, hashlib, json, math, os, queue, re, shutil, sqlite3, subprocess, sys, threading, time
from pathlib import Path
_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
import proc_tree  # shared job process-tree cleanup (Job Object + taskkill /T /F + job-folder sweep)

BASE = Path(r"C:\AI\shared\hermes-tuning\test-dispatcher")
SHARED = Path(r"C:\AI\shared\jobs-tune")
QUEUE = SHARED / "queue"
DROPPED = SHARED / "dropped"
PAUSED = SHARED / "PAUSED"
JOBS_LOCAL = Path(r"C:\AI\shared\jobs-tune\jobs-local")


def accepted_vault():
    """B7g: snapshots of accepted swarm child outputs, one folder per accepted attempt key (never rewritten)."""
    return SHARED / "_swarm-accepted"


HERMES_HOME = Path(r"C:\hermes\home")
CFGF = BASE / "config.json"
STATEF = BASE / "dispatcher-state.json"
LOG = BASE / "dispatcher.log"
HEARTBEAT = BASE / "dispatcher-heartbeat.json"   # F3-5 dispatcher heartbeat (worker.py owns BASE/heartbeat.json)
CALL_TIMEOUT_MAX = 15.0                          # F3-5: no synchronous slow call may block the loop longer than this
# R1-C C1: result transfers (pull_results) are the only calls exempt from the 15 s loop cap. Their timeout is
# size-aware: transfer_base_s + bytes / transfer_min_bps, clamped to [base, max]. Probes keep the 15 s cap.
TRANSFER_BASE_S = 120.0
TRANSFER_MIN_BPS = 1048576.0     # design floor 1 MiB/s: a 400 MB result gets 120 + 400 = 520 s (LAN scp is faster)
TRANSFER_MAX_S = 7200.0
TRANSFER_RETRIES = 2             # extra attempts per item (attempts = 1 + retries); each attempt is verified
HARD_NEVER_DEVICES = ("acer",)   # Boss rule (R1-C C4): a hard job must NEVER run on the Acer, on any path
# R1-U/R2-U Boss rule (07:33 PT Dec 17): Unreal -> NUC, then Scar; Acer ONLY as a last resort for an EASY Unreal job
# when the NUC and the Scar are both unavailable (offline) or over their RAM gates. Hard Unreal never goes to the Acer.
UNREAL_ORDER = {"hard": ["nuc", "scar"], "easy": ["nuc", "scar", "acer"]}
UNREAL_LAST_RESORT = ("acer",)
PY_REMOTE = r"C:\Users\skyla\AppData\Local\Programs\Python\Python314\python.exe"
WORKER = r"C:\AI\shared\hermes-tuning\test-dispatcher\worker.py"
for _d in (QUEUE, BASE / "inbox", DROPPED):
    _d.mkdir(parents=True, exist_ok=True)

SCAR_MINIMUM = ("UnrealEditor", "UnrealEditor-Cmd", "UE4Editor", "UE5Editor",
                             "UnrealBuildTool", "ShaderCompileWorker", "CrashReportClientEditor", "blender")

DEFAULT_CFG = {
    "enabled": True, "poll_s": 15, "poll_busy_s": 5, "settle_s": 20,
    "devices": {
        "nuc": {"local": True, "ram_gate_pct": 80, "max_jobs": None},
    },
    "primary": "nuc",
    "difficulty_map": {"hard": ["nuc"], "easy": ["nuc"]},
    "hard_keywords": ["game", "phaser", "code", "coding", "build", "playwright", "fix", "bug", "deploy", "app",
                      "script", "refactor", "test", "website", "heavy"],
    "max_retries": 2, "max_attempts": 2, "stall_flag_min": 45, "stall_kill_min": 90, "heartbeat_s": 60, "offline_requeue_s": 90, "job_timeout_min": 240,
    "max_builds": 2, "max_builds_per_game": 1,
    "slack": {"enabled": False, "target": "", "progress_min": 10, "status_min": 30},
    "review": {"enabled": True, "mode": "hermes-self", "pass_score": 9, "min_loops": 5, "max_loops": 2},
    # Epoch seconds when the done.json gate first went live. Used on the first start of the gate code and
    # persisted in dispatcher-state.json ("gate_since"); later starts reuse the persisted value.
    "gate_since": None,
    # ---- routing core (Batch C1). Safe defaults: with only the legacy keys a config behaves exactly as before. ----
    # F3-4: expected extra RAM% per job type; ram_cost_pct["default"] is the fallback.
    "ram_cost_pct": {"design": 4, "prototype": 8, "build": 15, "polish": 10, "packaging": 4,
                     "writing": 2, "research": 3, "coding": 6, "review": 2, "ops": 2, "default": 5},
    "reserve_gb": 2.0,             # free RAM that must remain at the projected load (gateway + dispatcher)
    # F3-6: read-only provider usage files (missing/stale -> "provider health unknown", never blocks).
    "provider_health_enabled": True,
    "provider_stale_s": 1800,
    "provider_files": {"openkodo": r"C:\hermes\home\plugins\cost-footer\usage-openkodo.json",
                       "opencode": r"C:\hermes\home\plugins\cost-footer\usage-opencode.json",
                       "goat": r"C:\hermes\home\plugins\refusal-router\usage-state-commandcode.json"},
    "limit_state_dir": r"C:\hermes\home\plugins\refusal-router",
    "limit_state_files": {"openkodo": "limit-state-openkodo.json",
                          "opencode": "limit-state-opencode_go.json",
                          "goat": "limit-state-commandcode.json"},
    # F3-7: Boss's machine order (nuc first while under its gate, then overflow by difficulty), configurable.
    "nuc_first": True,
    # R1-C C4: hard overflow is Scar ONLY - the Acer is never a hard-job device (also enforced in code by
    # HARD_NEVER_DEVICES, so a config that still lists acer for hard cannot send a hard job there).
    "scar_guard_enabled": True,
    "scar_guard_processes": list(SCAR_MINIMUM),
    "smoke_only_allowlist": [],
    "overflow_order": {"hard": ["scar"], "easy": ["acer", "scar"]},
    # R1-C C1: result-copy timeout = clamp(base + bytes/transfer_min_bps, base, max); retries = extra attempts.
    "transfer_base_s": 120, "transfer_min_bps": 1048576, "transfer_max_s": 7200, "transfer_retries": 2,
    "limit_retry_s": 600,          # limit class: wait this long before retrying (does not count against attempts)
    "infra_avoid_s": 60,           # infra class: keep the job off the device that just failed it for this long
    # E-6: peak-aware scheduling. peak_hold_enabled is FALSE by default (tuning jobs run during peak).
    "peak_hold_enabled": False,
    "peak_windows_utc": [[1, 4], [6, 10]],   # Mon-Fri 01:00-04:00 and 06:00-10:00 UTC
    "peak_days_utc": [0, 1, 2, 3, 4],        # Monday=0 .. Friday=4 (UTC weekday)
    "peak_min_offpeak": 0.70,
    "heavy_types": ["design", "prototype", "build", "polish"],
    "expected_minutes": {"design": 25, "prototype": 45, "build": 120, "polish": 60, "packaging": 20,
                         "writing": 15, "research": 20, "coding": 30, "review": 10, "ops": 5, "default": 30},
    # B7 swarm hook: a parent job may carry swarm.json (schema hermes-swarm/1, see swarm.py). No plan -> unchanged.
    "swarm_enabled": True, "max_subjobs": 8, "swarm_min_split": 2,
    # B7d provider pinning: each swarm sub-job is pinned to a provider via provider_spread.choose()
    # (--provider/-m flags in its worker argv). False = no pin files, children fall back to the router.
    "provider_pin_enabled": True,
    # Optional "provider_evidence_max_age_s": provider revision evidence older than this is ignored (default 24h,
    # see provider_spread.EVIDENCE_MAX_AGE_S / HERMES_PROVIDER_EVIDENCE_MAX_AGE_S).
}

# ---- Batch C1 routing vocabulary ---------------------------------------------------------------------------
JOB_TYPES = ("design", "prototype", "build", "polish", "packaging", "writing", "research", "coding", "review", "ops")
PRIORITIES = ("high", "normal", "low")
PRIO_RANK = {"high": 0, "normal": 1, "low": 2}
HEAVY_TYPES = ("design", "prototype", "build", "polish")
KIND_TO_TYPE = {"game-design": "design", "game-build": "build", "game-polish": "polish", "game-packaging": "packaging"}
FAILURE_CLASSES = ("infra", "limit", "quality")


def log(m):
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + m + "\n")
    except Exception:
        pass


def lj(p, d):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8-sig"))
    except Exception:
        return d


def sj(p, data):
    p = Path(p); p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    os.replace(tmp, p)


def cfg():
    c = json.loads(json.dumps(DEFAULT_CFG))
    u = lj(CFGF, {})
    for k, v in u.items():
        if isinstance(v, dict) and isinstance(c.get(k), dict):
            for k2, v2 in v.items():
                if isinstance(v2, dict) and isinstance(c[k].get(k2), dict):
                    c[k][k2].update(v2)
                else:
                    c[k][k2] = v2
        else:
            c[k] = v
    return c


NOWIN = 0x08000000


def run(cmd, timeout=40, inp=None):
    """F3-5: every synchronous call is clamped to CALL_TIMEOUT_MAX (15 s) so a slow Slack/SSH/scp/report
    call can never hang the dispatcher loop for long."""
    try:
        tout = min(float(timeout), float(CALL_TIMEOUT_MAX))
    except Exception:
        tout = float(CALL_TIMEOUT_MAX)
    try:
        # R1-C C1: never inherit the console stdin - ssh/scp must not wait on input, and CreateProcess fails
        # with PermissionError when the inherited stdin handle is closed (verified with real ssh from a
        # non-interactive python process, 2026-12-17).
        p = subprocess.run(cmd, capture_output=True, timeout=tout, creationflags=NOWIN,
                           input=(b"" if inp is None else inp))
        return p.returncode, p.stdout.decode("utf-8", "replace"), p.stderr.decode("utf-8", "replace")
    except Exception as e:
        return -1, "", repr(e)


def run_transfer(cmd, timeout):
    """R1-C C1: the ONLY long-running call path (result pulls in pull_results). Deliberately NOT clamped to
    CALL_TIMEOUT_MAX (15 s): copying a big laptop result (game.zip, videos, frames; ~400 MB) over scp takes
    minutes. The caller passes a size-aware timeout from transfer_timeout()."""
    try:
        tout = max(1.0, float(timeout))
    except Exception:
        tout = float(TRANSFER_BASE_S)
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=tout, creationflags=NOWIN, input=b"")
        return p.returncode, p.stdout.decode("utf-8", "replace"), p.stderr.decode("utf-8", "replace")
    except subprocess.TimeoutExpired:
        return -1, "", f"timeout after {tout:g}s"
    except Exception as e:
        return -1, "", repr(e)


def transfer_timeout(size_bytes, c=None):
    """R1-C C1: size-aware timeout for ONE result transfer: clamp(base + bytes / min_bps, base, max).
    400 MB at the 1 MiB/s design floor -> 520 s; small files -> base (120 s); never below base, never above max."""
    c = c or {}
    try:
        base = float(c.get("transfer_base_s", TRANSFER_BASE_S))
    except Exception:
        base = TRANSFER_BASE_S
    try:
        bps = float(c.get("transfer_min_bps", TRANSFER_MIN_BPS)) or TRANSFER_MIN_BPS
    except Exception:
        bps = TRANSFER_MIN_BPS
    try:
        mx = float(c.get("transfer_max_s", TRANSFER_MAX_S))
    except Exception:
        mx = TRANSFER_MAX_S
    need = base + max(0.0, float(size_bytes or 0)) / bps
    return min(max(base, mx), max(base, need))


def sha12(path) -> str:
    """First 12 hex chars of a file's sha256 (for the startup log / heartbeat)."""
    try:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()[:12]
    except Exception:
        return "missing"


def write_heartbeat(tick_s=None, ticks=0, recent=None):
    """F3-5 dispatcher heartbeat, written after every loop tick. Separate from worker.py's heartbeat.json."""
    now = time.time()
    sj(HEARTBEAT, {"at": now, "last_tick": now, "tick_s": round(float(tick_s), 4) if tick_s is not None else 0.0,
                   "ticks": int(ticks), "pid": os.getpid(), "dispatcher_sha": sha12(Path(__file__)),
                   "config_sha": sha12(CFGF), "recent_tick_s": list(recent or [])[-200:]})


def tick_p95(values):
    """p95 of a sample of tick durations (nearest-rank)."""
    vals = sorted(float(v) for v in values if v is not None)
    if not vals:
        return 0.0
    import math
    return vals[max(0, min(len(vals) - 1, math.ceil(0.95 * len(vals)) - 1))]


SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8"]


def validate_scar_guard(c):
    """Return effective targets for merge checks and runtime. Reject unsafe settings."""
    names = c.get("scar_guard_processes", [])
    if c.get("scar_guard_enabled", True) is not True or not isinstance(names, list):
        raise ValueError("invalid Scar guard configuration")
    targets = {n.casefold(): n for n in SCAR_MINIMUM}
    for name in names:
        if not isinstance(name, str) or not re.fullmatch(r"[\w.-]+", name):
            raise ValueError("invalid scar_guard_processes")
        stem = re.sub(r"(?i)\.exe$", "", name)
        if not stem:
            raise ValueError("empty process name")
        targets.setdefault(stem.casefold(), stem)
    return tuple(targets.values())


def scar_guard(c, name):
    return name == "scar"


def smoke_allowed(c, stem):
    allowed = (c or {}).get("smoke_only_allowlist")
    return not allowed or (isinstance(allowed, list) and stem in allowed)



def busy_reason(st):
    for key in ("busy_app", "unreal_or_blender_running"):
        if key in st and st[key] is not False:
            return "Unreal or Blender running" if st[key] is True else "application probe failed"
    return ""


def scar_busy(c, dev, rep, publish_key=None, stage=None):
    """False means clear (or published), True means busy, None means unknown."""
    reason = busy_reason(rep or {})
    if rep is not None and not reason:
        try:
            targets = ",".join("'" + n + "'" for n in validate_scar_guard(c))
            # Recheck on the remote host immediately before making a staged brief visible.
            publish = ""
            if publish_key is not None:
                path = REMOTE_INBOX + "/" + publish_key.replace("'", "''")
                source = REMOTE_INBOX + "/" + stage
                # Persist device identity and configured additions before exposing the brief.
                publish = (f"Set-Content -LiteralPath '{REMOTE_INBOX}/scar-processes.txt' -Value $names -Encoding UTF8; "
                           f"[IO.File]::Move('{source}', '{path}.md'); ")
            cleanup = f"Remove-Item -LiteralPath '{source}' -ErrorAction SilentlyContinue; " if publish else ""
            ps = ("$ErrorActionPreference='Stop'; $names=@(" + targets + "); "
                  "$p=@(Get-Process -ErrorAction Stop); if (!$p.Count) {exit 1}; "
                  "if ($p | Where-Object {$names -icontains ($_.ProcessName -replace '\\.exe$','')}) {"
                  + cleanup + "'busy'} else {" + publish + "'clear'}")
            rc, out, _ = run(SSH + [dev["ssh"], _ps_command(ps)], 10)
            if rc == 0 and out.strip() == "clear":
                return False
            reason = "Unreal or Blender running" if rc == 0 and out.strip() == "busy" else ""
        except Exception:
            reason = ""
    log("SKIP scar: " + (reason or "application probe failed or timed out") + " (treated as busy)")
    return True if reason == "Unreal or Blender running" else None


def guarded_report(c, name, dev):
    rep = report(name, dev)
    if scar_guard(c, name):
        busy = scar_busy(c, dev, rep)
        if rep is not None:
            rep["busy_app"] = busy
    return rep


def report(name, dev):
    if dev.get("local"):
        rc, out, err = run([sys.executable, WORKER, "--report"], 30)
    else:
        rc, out, err = run(SSH + [dev["ssh"], f"& '{PY_REMOTE}' {WORKER} --report"], 40)
    if rc != 0:
        return None
    try:
        rep = json.loads(out.strip().splitlines()[-1]); rep["at"] = time.time(); return rep
    except Exception:
        return None


REMOTE_INBOX = str(BASE).replace("\\", "/") + "/inbox"


def push_brief(name, dev, key, src, c=None, stage=None):
    if dev.get("local") and name != "scar":
        shutil.copyfile(src, BASE / "inbox" / (key + ".tmp"))
        os.replace(BASE / "inbox" / (key + ".tmp"), BASE / "inbox" / (key + ".md"))
        return True
    inbox = REMOTE_INBOX if name == "scar" else "C:/AI/device-router/inbox"
    stage = stage or dev.get("_brief_stage") or uuid.uuid4().hex + ".tmp"
    tgt = f"{dev['ssh']}:{inbox}/{stage}"
    rc, _, err = run(["scp", "-q", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", str(src), tgt], 60)
    if rc != 0:
        log(f"PUSH-FAIL {key} -> {name}: {err.strip()[:200]}")
        return False
    if scar_guard(c, name):
        busy = scar_busy(c or DEFAULT_CFG, dev, {}, publish_key=key, stage=stage)
        return None if busy is None else not busy
    dest = key.replace("'", "''")
    ps = (f"$ErrorActionPreference='Stop'; [IO.File]::Move('{inbox}/{stage}', "
          f"'{inbox}/{dest}.md'); 'published'")
    rc, out, _ = run(SSH + [dev["ssh"], _ps_command(ps)], 30)
    return True if rc == 0 and out.strip() == "published" else None


def fence_stage(name, dev, stage, key, cancel_pending=False):
    # Only one same-directory rename can win. Keep the cancellation receipt
    # so losing the fence acknowledgement is itself recoverable.
    if not re.fullmatch(r"[0-9a-f]{32}\.tmp", stage or ""):
        return False
    inbox = REMOTE_INBOX if name == "scar" else "C:/AI/device-router/inbox"
    src = inbox + "/" + stage
    dst = inbox + "/" + key.replace("'", "''") + ".md"
    # Use the same durable receipt if publication won but the worker has yet to pick it up.
    pending = (f"if ([IO.File]::Exists('{dst}')) {{[IO.File]::Move('{dst}', '{src}.cancelled')}}; "
               if cancel_pending else "")
    ps = (f"$ErrorActionPreference='Stop'; {pending}"
          f"if ([IO.File]::Exists('{src}')) {{[IO.File]::Move('{src}', '{src}.cancelled')}}; "
          f"if ([IO.File]::Exists('{src}.cancelled') -and !(Test-Path -LiteralPath '{dst}')) {{'fenced'}}")
    rc, out, _ = run(SSH + [dev["ssh"], _ps_command(ps)], 10)
    return rc == 0 and out.strip() == "fenced"


def push_pin(name, dev, key, pin):
    """B7d: drop the provider pin next to the brief as inbox/<key>.pin.json (worker moves it into the job folder
    before reading the brief). Written BEFORE push_brief so the pin is there when the brief appears."""
    try:
        data = json.dumps(pin, indent=1).encode("utf-8")
        tmp = BASE / "inbox" / (key + ".pin.json.tmp")
        dst = BASE / "inbox" / (key + ".pin.json")
        tmp.write_bytes(data)
        if dev.get("local"):
            os.replace(tmp, dst)
            return True
        tgt = f"{dev['ssh']}:C:/AI/device-router/inbox/{key}.pin.json.tmp"
        rc, _, err = run(["scp", "-q", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", str(tmp), tgt], 60)
        if rc != 0:
            log(f"PIN-PUSH-FAIL {key} -> {name}: {err.strip()[:200]}")
            try: tmp.unlink()
            except OSError: pass
            return False
        rc, _, err = run(SSH + [dev["ssh"], f"Move-Item -Force C:\\AI\\device-router\\inbox\\{key}.pin.json.tmp C:\\AI\\device-router\\inbox\\{key}.pin.json"], 30)
        try: tmp.unlink()
        except OSError: pass
        return rc == 0
    except Exception as e:
        log(f"PIN-PUSH-ERR {key} -> {name}: {e!r}")
        return False


def push_swarm_child(name, dev, key, meta):
    """B7y: drop the swarm child output sidecar next to the brief as inbox/<key>.swarm.json (worker moves it to
    <job>/swarm_child.json and collects the child's declared outputs into the absolute shared out dir on exit).
    Written BEFORE push_brief so the sidecar is there when the brief appears."""
    try:
        data = json.dumps(meta, indent=1).encode("utf-8")
        tmp = BASE / "inbox" / (key + ".swarm.json.tmp")
        dst = BASE / "inbox" / (key + ".swarm.json")
        tmp.write_bytes(data)
        if dev.get("local"):
            os.replace(tmp, dst)
            return True
        tgt = f"{dev['ssh']}:C:/AI/device-router/inbox/{key}.swarm.json.tmp"
        rc, _, err = run(["scp", "-q", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", str(tmp), tgt], 60)
        if rc != 0:
            log(f"SWARM-CHILD-PUSH-FAIL {key} -> {name}: {err.strip()[:200]}")
            try: tmp.unlink()
            except OSError: pass
            return False
        rc, _, err = run(SSH + [dev["ssh"], f"Move-Item -Force C:\\AI\\device-router\\inbox\\{key}.swarm.json.tmp C:\\AI\\device-router\\inbox\\{key}.swarm.json"], 30)
        try: tmp.unlink()
        except OSError: pass
        return rc == 0
    except Exception as e:
        log(f"SWARM-CHILD-PUSH-ERR {key} -> {name}: {e!r}")
        return False


def swarm_io_mod():
    """B7y helpers next to this file (swarm_io.py): planner handoff + cross-device child output collection."""
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    import swarm_io
    return swarm_io


DELIVER_DIRS = ["build", "upload", "qa"]
DELIVER_FILES = ["progress.md", "done.json", "output.txt", "result.md", "usage.json", "err.log",
                 "swarm.json", "outputs_collected.json"]
DELIVER_SKIP = ("node_modules", ".git")
DELIVERY_CAP_MB = 400


def _copy_tree_capped(src, dst, budget):
    """Copy a folder tree (skips node_modules/.git) using at most budget bytes.
    Returns (copied_bytes, copied_files, skipped_bytes, skipped_files)."""
    src = Path(src); dst = Path(dst)
    copied = cfiles = skipped = sfiles = 0
    for root, dirs, files in os.walk(src):
        dirs[:] = sorted(x for x in dirs if x not in DELIVER_SKIP)
        rel = os.path.relpath(root, src)
        tdir = dst if rel == "." else dst / rel
        Path(tdir).mkdir(parents=True, exist_ok=True)
        for f in sorted(files):
            sp = Path(root) / f
            try:
                sz = sp.stat().st_size
            except OSError:
                continue
            if copied + sz > budget:
                skipped += sz; sfiles += 1
                continue
            try:
                shutil.copy2(sp, Path(tdir) / f)
            except OSError as e:
                log(f"DELIVERY-COPY-ERR {sp}: {e!r}")
                continue
            copied += sz; cfiles += 1
    return copied, cfiles, skipped, sfiles


def _ps_command(ps):
    """Encode a PowerShell script as UTF-16LE base64 for `powershell -NoProfile -NonInteractive -EncodedCommand`
    (R1-C C1: no quoting/escaping issues over SSH for listing big result trees)."""
    return "powershell -NoProfile -NonInteractive -EncodedCommand " + base64.b64encode(ps.encode("utf-16-le")).decode("ascii")


def _local_manifest(root):
    """R1-C C1: {relative posix path: size} for every file under root, skipping node_modules/.git (what DELIVERY
    copies). Used to verify a copy: same keys + same per-file byte sizes as the remote listing (count + bytes)."""
    root = Path(root)
    out = {}
    if not root.is_dir():
        return out
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in DELIVER_SKIP)
        for f in sorted(filenames):
            fp = Path(dirpath) / f
            try:
                out[fp.relative_to(root).as_posix()] = int(fp.stat().st_size)
            except OSError:
                continue
    return out


def _prune_skipped(root):
    """R1-C C1: drop node_modules/.git from a staging copy before it is verified/replaced into the delivered folder."""
    root = Path(root)
    if not root.is_dir():
        return
    for dirpath, dirnames, _files in os.walk(root):
        for d in list(dirnames):
            if d in DELIVER_SKIP:
                shutil.rmtree(Path(dirpath) / d, ignore_errors=True)
                dirnames.remove(d)


def _remote_manifest(dev, rdir, timeout):
    """R1-C C1: remote folder listing as {relative posix path: size} (read-only, one SSH command).
    {} when the folder is missing/empty; None when the listing could not be read or parsed."""
    root = str(rdir).replace("/", "\\").rstrip("\\")
    ps = ("$ErrorActionPreference='SilentlyContinue';"
          "$root='" + root.replace("'", "''") + "';"
          "$r=@(Get-ChildItem -LiteralPath $root -Recurse -File -ErrorAction SilentlyContinue | "
          "Where-Object { $_.FullName -notmatch '\\\\(node_modules|\\.git)\\\\' } | "
          "ForEach-Object { @{ p=$_.FullName.Substring($root.Length).TrimStart('\\','/').Replace('\\','/'); s=[int64]$_.Length } });"
          "if ($r.Count -eq 0) { '[]' } else { ConvertTo-Json -InputObject $r -Compress -Depth 4 }")
    rc, out, err = run_transfer(SSH + [dev.get("ssh", ""), _ps_command(ps)], timeout)
    if rc != 0:
        log(f"DELIVERY-MANIFEST-ERR {dev.get('ssh')}:{rdir}: rc={rc} {(err or out).strip()[:200]}")
        return None
    line = ""
    for ln in reversed(out.strip().splitlines()):
        st = ln.strip()
        if st.startswith("[") or st.startswith("{"):   # array (normal) or a single serialized object
            line = st
            break
    if not line:
        if out.count("[]"):
            return {}
        log(f"DELIVERY-MANIFEST-ERR {dev.get('ssh')}:{rdir}: unparseable listing ({out.strip()[:160]!r})")
        return None
    try:
        items = json.loads(line)
    except Exception as e:
        log(f"DELIVERY-MANIFEST-ERR {dev.get('ssh')}:{rdir}: json {e!r}")
        return None
    man = {}
    for it in items if isinstance(items, list) else [items]:
        try:
            rel = str(it["p"]).replace("\\", "/").lstrip("/")
            if rel:
                man[rel] = int(it["s"])
        except Exception:
            continue
    return man


def _remote_file_size(dev, rpath, timeout):
    """R1-C C1: size in bytes of one remote file; None when it does not exist; -1 when the SSH probe failed
    (transport error - must never be read as 'missing')."""
    rp = str(rpath).replace("/", "\\")
    ps = ("$ErrorActionPreference='SilentlyContinue';"
          "$p='" + rp.replace("'", "''") + "';"
          "if (Test-Path -LiteralPath $p -PathType Leaf) { [string](Get-Item -LiteralPath $p).Length } else { 'MISSING' }")
    rc, out, err = run_transfer(SSH + [dev.get("ssh", ""), _ps_command(ps)], timeout)
    if rc != 0:
        log(f"DELIVERY-SIZE-ERR {dev.get('ssh')}:{rpath}: rc={rc} {(err or out).strip()[:200]}")
        return -1
    for ln in reversed(out.strip().splitlines()):
        ln = ln.strip()
        if ln.isdigit():
            return int(ln)
        if ln == "MISSING":
            return None
    return None


class RealTransport:
    """R1-C C1: SSH/scp transport for pull_results. Tests pass a local fake with the same 4 methods."""

    allow_push = None
    def __init__(self, ssh_cmd=None):
        self.ssh_cmd = list(ssh_cmd or [])

    def _cmd(self, cmd):
        return self.ssh_cmd + cmd if self.ssh_cmd else cmd

    def manifest(self, dev, rdir, timeout):
        return _remote_manifest(dev, rdir, timeout)

    def size(self, dev, rpath, timeout):
        return _remote_file_size(dev, rpath, timeout)

    def copy_tree(self, dev, rdir, staging, timeout):
        rc, _, err = run_transfer(self._cmd(["scp", "-q", "-r", "-o", "BatchMode=yes",
                                             f"{dev.get('ssh', '')}:{rdir}", str(staging)]), timeout)
        if rc != 0:
            log(f"DELIVERY-SCP-ERR tree {dev.get('ssh')}:{rdir} rc={rc}: {(err or '').strip()[:200]}")
        return rc == 0

    def copy_file(self, dev, rpath, dst, timeout):
        rc, _, err = run_transfer(self._cmd(["scp", "-q", "-o", "BatchMode=yes",
                                             f"{dev.get('ssh', '')}:{rpath}", str(dst)]), timeout)
        if rc != 0:
            log(f"DELIVERY-SCP-ERR file {dev.get('ssh')}:{rpath} rc={rc}: {(err or '').strip()[:200]}")
        return rc == 0

    def push_tree(self, dev, local, rdir, man, timeout):
        """B7y: copy a local folder to rdir on a laptop: upload into a "rdir.push" staging folder, verify it against
        man (same paths + sizes), then swap it in. A partial upload never replaces the old folder."""
        host = dev.get("ssh", "")
        part = str(rdir).rstrip("/") + ".push"
        name = Path(local).name

        def q(x):
            return "'" + str(x).replace("/", "\\").replace("'", "''") + "'"
        prep = (f"$ErrorActionPreference='Stop'; $p={q(part)}; if (Test-Path -LiteralPath $p) {{ Remove-Item "
                f"-LiteralPath $p -Recurse -Force }}; [void](New-Item -ItemType Directory -Force -Path $p)")
        swap = (f"$ErrorActionPreference='Stop'; $p={q(part)}; $o={q(rdir)}; if (Test-Path -LiteralPath $o) {{ "
                f"Move-Item -LiteralPath $o -Destination (Join-Path $p '_old') }}; "
                f"Move-Item -LiteralPath (Join-Path $p {q(name)}) -Destination $o; "
                f"Remove-Item -LiteralPath $p -Recurse -Force")
        base = transfer_timeout(0)
        if self.allow_push and not self.allow_push():
            return False
        rc, _, err = run_transfer(self._cmd(SSH + [host, _ps_command(prep)]), base)
        if rc == 0:
            if self.allow_push and not self.allow_push():
                return False
            rc, _, err = run_transfer(self._cmd(["scp", "-q", "-r", "-o", "BatchMode=yes", str(local),
                                                 f"{host}:{part}/"]), timeout)
        if rc == 0 and self.manifest(dev, f"{part}/{name}", base) != man:
            rc, err = -1, "uploaded folder does not match the local files"
        if rc == 0:
            if self.allow_push and not self.allow_push():
                return False
            rc, _, err = run_transfer(self._cmd(SSH + [host, _ps_command(swap)]), base)
        if rc != 0:
            log(f"SWARM-PUSH-ERR {host}:{rdir} rc={rc}: {(err or '').strip()[:200]}")
        return rc == 0


def pull_results(name, dev, key, dest, cap_mb=None, c=None, transport=None):
    """Contract 'Delivery': copy build/, upload/, qa/, progress.md, done.json + output.txt, result.md, usage.json,
    err.log from the jobs-local attempt folder to the shared job folder (work/ fallback for attempted builds).

    R1-C C1 (laptop results): remote copies use the size-aware transfer_timeout() (never the 15 s loop cap), go to
    a '<name>.part' staging dir first and are VERIFIED (file count + exact per-file byte sizes) before they replace
    the delivered folder. An interrupted/partial copy is detected (staging removed, never delivered), retried up to
    1 + transfer_retries times, then reported in the returned dict with ok=False so collect() requeues instead of
    marking the job done. Returns {"ok", "files", "bytes", "retries", "incomplete", "skipped", "dirs"}."""
    dest = Path(dest); dest.mkdir(parents=True, exist_ok=True)
    cap = int((DELIVERY_CAP_MB if cap_mb is None else cap_mb) * 1024 * 1024)
    c = c or {}
    try:
        extra = max(0, int(c.get("transfer_retries", TRANSFER_RETRIES)))
    except Exception:
        extra = TRANSFER_RETRIES
    summary = {"ok": True, "files": 0, "bytes": 0, "retries": 0, "incomplete": [], "skipped": [], "dirs": []}
    base = JOBS_LOCAL / key
    if dev.get("local"):
        budget = cap
        for dname in DELIVER_DIRS:
            src = base / dname; fb = False
            if not src.exists() and (base / "work" / dname).exists():
                src = base / "work" / dname; fb = True
            if not src.is_dir():
                continue
            before = _local_manifest(src)
            c_, cf, sk, skf = _copy_tree_capped(src, dest / dname, budget)
            after = _local_manifest(dest / dname)
            verified = (sum(after.values()) + sk == sum(before.values()) and len(after) + skf == len(before))
            budget = max(0, budget - c_)
            summary["files"] += cf; summary["bytes"] += c_; summary["dirs"].append(dname)
            if skf:
                summary["skipped"].append(f"{dname}/ ({skf} files, {sk / 1048576:.2f} MB over cap)")
            log(f"DELIVERY {key}: {dname}\\ <- {'work\\' if fb else ''}{cf} files {c_ / 1048576:.2f} MB"
                + (f"; CAP SKIPPED {skf} files {sk / 1048576:.2f} MB" if skf else ""))
            if not verified:
                summary["ok"] = False; summary["incomplete"].append(dname)
                log(f"DELIVERY-INCOMPLETE {key} {dname}/ local copy mismatch: expected {len(before)} files "
                    f"{sum(before.values())} B, got {len(after)} files {sum(after.values())} B - NOT delivered")
        for f in DELIVER_FILES:
            src = base / f; fb = False
            if not src.exists() and (base / "work" / f).exists():
                src = base / "work" / f; fb = True
            if not src.is_file():
                continue
            try:
                sz = src.stat().st_size
            except OSError:
                continue
            if sz > budget:
                log(f"DELIVERY CAP {key}: skipped {f} ({sz / 1048576:.2f} MB) - {cap / 1048576:.0f} MB job cap reached")
                summary["skipped"].append(f)
                continue
            try:
                shutil.copyfile(src, dest / f)
                if (dest / f).stat().st_size != sz:
                    raise OSError(f"size mismatch after copy ({sz} B expected)")
                budget = max(0, budget - sz)
                summary["files"] += 1; summary["bytes"] += sz
            except OSError as e:
                log(f"DELIVERY-COPY-ERR {key}/{f}: {e!r}")
                summary["ok"] = False; summary["incomplete"].append(f)
        return summary

    sshhost = dev.get("ssh", "")
    tr = transport or RealTransport()
    rbase = f"C:/AI/shared/jobs-tune/jobs-local/{key}"
    budget = cap
    mto = transfer_timeout(0, c)          # listing timeout: base (120 s) is plenty for a 400 MB tree
    for dname in DELIVER_DIRS:
        rdir = ""; fb = False; man = None; merr = False
        for cand, cand_fb in ((f"{rbase}/{dname}", False), (f"{rbase}/work/{dname}", True)):
            m = tr.manifest(dev, cand, mto)
            if m is None:                  # R1-C C1: transport/listing failure is NOT "folder missing"
                merr = True
                break
            if m:                          # non-empty listing wins (same as before: empty/missing -> work fallback)
                rdir, fb, man = cand, cand_fb, m
                break
        if merr:
            log(f"DELIVERY-INCOMPLETE {key} {dname}/: remote listing failed after {mto:.0f}s - NOT delivered (not treated as missing)")
            summary["ok"] = False; summary["incomplete"].append(dname)
            continue
        if not man:
            continue
        total = sum(man.values()); nfiles = len(man)
        if total > budget:
            log(f"DELIVERY CAP {key}: skipped {dname}/ ({total / 1048576:.2f} MB) - {cap / 1048576:.0f} MB job cap reached")
            summary["skipped"].append(dname)
            continue
        good = False
        for attempt in range(1, extra + 2):
            staging = dest / (dname + ".part")
            if staging.exists():
                shutil.rmtree(staging, ignore_errors=True)
            tmo = transfer_timeout(total, c)
            t0 = time.time()
            cok = tr.copy_tree(dev, rdir, staging, tmo)
            if cok:
                _prune_skipped(staging)
            got = _local_manifest(staging) if staging.is_dir() else {}
            if cok and got == man:
                target = dest / dname
                if target.exists():
                    shutil.rmtree(target, ignore_errors=True)
                os.replace(staging, target)
                budget = max(0, budget - total)
                summary["files"] += nfiles; summary["bytes"] += total; summary["dirs"].append(dname)
                log(f"DELIVERY {key}: {dname}\\ <- {'work\\' if fb else ''}remote {nfiles} files {total / 1048576:.2f} MB "
                    f"VERIFIED (count+bytes) timeout={tmo:.0f}s attempt={attempt}")
                good = True
                break
            missing = sum(1 for r in man if r not in got)
            mism = sum(1 for r in man if r in got and got[r] != man[r])
            extra_f = sum(1 for r in got if r not in man)
            log(f"DELIVERY-INCOMPLETE {key} {dname}/ attempt {attempt}/{extra + 1}: rc_ok={cok} expected {nfiles} files "
                f"{total / 1048576:.2f} MB, got {len(got)} files {sum(got.values()) / 1048576:.2f} MB "
                f"(missing={missing} size_mismatch={mism} extra={extra_f}) in {time.time() - t0:.1f}s - NOT delivered")
            shutil.rmtree(staging, ignore_errors=True)
            if attempt <= extra:
                summary["retries"] += 1
        if not good:
            summary["ok"] = False; summary["incomplete"].append(dname)
    for f in DELIVER_FILES:
        if f == "swarm.json":
            continue  # verified separately using the planner receipt
        rpath = ""; rsz = None; serr = False
        for cand in (f"{rbase}/{f}", f"{rbase}/work/{f}"):
            szf = tr.size(dev, cand, mto)
            if szf is None:
                continue
            if int(szf) < 0:               # R1-C C1: SSH probe failed -> not the same as "file missing"
                serr = True
                break
            rpath, rsz = cand, int(szf)
            break
        if serr:
            log(f"DELIVERY-INCOMPLETE {key} {f}: remote size probe failed - NOT delivered (not treated as missing)")
            summary["ok"] = False; summary["incomplete"].append(f)
            continue
        if rpath == "":
            continue
        if rsz > budget:
            log(f"DELIVERY CAP {key}: skipped {f} ({rsz / 1048576:.2f} MB) - {cap / 1048576:.0f} MB job cap reached")
            summary["skipped"].append(f)
            continue
        good = False
        for attempt in range(1, extra + 2):
            tmpf = dest / (f + ".part")
            try:
                tmpf.unlink(missing_ok=True)
            except OSError:
                pass
            tmo = transfer_timeout(rsz, c)
            t0 = time.time()
            cok = tr.copy_file(dev, rpath, tmpf, tmo)
            got = tmpf.stat().st_size if tmpf.is_file() else -1
            if cok and got == rsz:
                os.replace(tmpf, dest / f)
                budget = max(0, budget - rsz)
                summary["files"] += 1; summary["bytes"] += rsz
                log(f"DELIVERY {key}: {f} <- remote {rsz} B VERIFIED timeout={tmo:.0f}s attempt={attempt}")
                good = True
                break
            log(f"DELIVERY-INCOMPLETE {key} {f} attempt {attempt}/{extra + 1}: rc_ok={cok} expected {rsz} B got {got} B "
                f"in {time.time() - t0:.1f}s - NOT delivered")
            try:
                tmpf.unlink(missing_ok=True)
            except OSError:
                pass
            if attempt <= extra:
                summary["retries"] += 1
        if not good:
            summary["ok"] = False; summary["incomplete"].append(f)
    return summary


_SLACK_Q = queue.Queue()
_SLACK_THREAD = None
_SLACK_LOCK = threading.Lock()


def _slack_loop():
    while True:
        cmd = _SLACK_Q.get()
        try:
            rc, _, err = run(cmd, CALL_TIMEOUT_MAX)
            if rc != 0:
                log(f"SLACK-FAIL rc={rc} {err.strip()[:200]}")
        except Exception as e:
            log(f"SLACK-ERR {e!r}")


def slack(c, text, job=None):
    """F3-5: Slack sends run in a background daemon thread (bounded by CALL_TIMEOUT_MAX) so the
    dispatcher loop never waits on Slack. Disabled (or notify false) -> no-op."""
    global _SLACK_THREAD
    s = c.get("slack") or {}
    if not s.get("enabled") or (job is not None and not job.get("notify", True)):
        return
    cmd = ["hermes", "send", "-q", "--to", s.get("target", "slack:C0CQTK01328"), text]
    with _SLACK_LOCK:
        if _SLACK_THREAD is None or not _SLACK_THREAD.is_alive():
            _SLACK_THREAD = threading.Thread(target=_slack_loop, name="slack-send", daemon=True)
            _SLACK_THREAD.start()
    _SLACK_Q.put(cmd)


def cleanup_job_tree(dev, pid, key):
    """DONE path: after a job's results are pulled, kill any leftover descendant of its process tree.

    The worker already terminates the job's Job Object when the job ends; this is the dispatcher-side
    guarantee (covers an older/fallback worker, a timeout/cancel kill, or a crash): taskkill /T /F on the
    pid (local or over SSH) plus a sweep for processes whose command line names the job folder."""
    job_dir = str(JOBS_LOCAL / key)
    try:
        if dev.get("local"):
            res = proc_tree.cleanup_job_tree(pid, job_dir=job_dir)
            log(f"TREE-CLEAN {key} local pid={res.get('pid')} job_object={res.get('job_object')} "
                f"taskkill_rc={res.get('taskkill_rc')} swept={res.get('swept')}")
            return res
        cmd = proc_tree.remote_cleanup_command(pid, job_dir)
        rc, out, err = run(SSH + [dev.get("ssh", ""), cmd], 30)
        swept = [x for x in (out or "").strip().split(",") if x.strip().isdigit()]
        log(f"TREE-CLEAN {key} remote dev={dev.get('ssh', '')} pid={pid} rc={rc} swept={swept}")
        return {"pid": pid, "remote": True, "rc": rc, "swept": swept,
                "err": (err or "").strip()[:160]}
    except Exception as e:
        log(f"TREE-CLEAN-ERR {key}: {e!r}")
        return {"pid": pid, "error": repr(e)}


def kill_pid(dev, pid):
    """Best-effort kill of a job process tree (local taskkill or over SSH). Returns True if asked to kill."""
    try:
        pid = int(pid or 0)
    except Exception:
        return False
    if pid <= 0:
        return False
    if dev.get("local"):
        rc, out, err = run(["taskkill", "/T", "/F", "/PID", str(pid)], 30)
    else:
        rc, out, err = run(SSH + [dev.get("ssh", ""), f"taskkill /T /F /PID {pid}"], 30)
    if rc != 0 and not pid_absent(pid, err, rc=rc, out=out):
        log(f"KILL-FAIL pid={pid} dev={dev.get('ssh', 'nuc')} rc={rc} {(err or '').strip()[:120]}")
        return False
    return True


TASKKILL_NOT_FOUND_RC = 128  # [B7h] taskkill's exit code for "process not found"


def pid_absent(pid, err, rc=TASKKILL_NOT_FOUND_RC, out=""):
    """True only for taskkill's definitive answer that THIS pid does not exist: exit code 128 AND the whole output is
    exactly one 'ERROR: The process "<pid>" not found.' line (stdout empty). Any other failure - a missing
    taskkill/ssh/powershell ('command not found', 'is not recognized'), a host lookup error, access denied, a
    timeout, a transport exit code (ssh 255) or extra diagnostics next to the expected line ('ssh: connection
    unexpectedly closed') - is ambiguous: the process may still be alive, so callers keep the cancellation intent and
    the job's reservations and retry later."""
    try:
        if int(rc) != TASKKILL_NOT_FOUND_RC or str(out or "").strip():
            return False
        pid = int(pid)
    except Exception:
        return False
    lines = [" ".join(x.split()) for x in str(err or "").splitlines() if x.strip()]
    return len(lines) == 1 and bool(re.fullmatch(r'(?i)error: the process "%d" not found\.' % pid, lines[0]))


def slug_tokens(s):
    return [t for t in re.split(r"[^a-z0-9]+", str(s or "").lower()) if t]


def job_matches_slug(j, slug):
    toks = slug_tokens(slug)
    if not toks:
        return False
    hay = set(slug_tokens(" ".join(str(x or "") for x in (j.get("id"), j.get("title"), j.get("game")))))
    return all(t in hay for t in toks)


def derive_game_slug(title, jid=""):
    t = str(title or "")
    m = re.search(r"(?:[-:\u00b7])\s*([A-Za-z0-9][A-Za-z0-9 '&!?+.-]{1,60}?)(?:\s*\(|\s*$|\s+(?:ads|retry|step|polish|pass|build)\b)", t, re.I)
    name = m.group(1) if m else t
    stop = {"build", "polish", "stage", "proto", "prototype", "design", "packaging", "retry", "pass", "pass1",
            "pass2", "a", "the", "and", "for", "job", "ads", "adapter", "portal", "upload", "kit"}
    toks = [x for x in slug_tokens(name) if x not in stop]
    if not toks:
        toks = [x for x in slug_tokens(jid) if x not in stop and not x.isdigit()][:3]
    return "-".join(toks[:3])


def is_retry_job(j):
    s = " ".join(str(x or "") for x in (j.get("id"), j.get("title"))).lower()
    return bool(re.search(r"(?:^|[-_ ])retry(?:\b|$)|\(retry\)", s))


def thread_target(j):
    """Game's Slack thread: slack:C0CQTK01328:<ts> from brief.md, job thread field, or a sibling job for the same game."""
    try:
        text = (SHARED / j["id"] / "brief.md").read_text(encoding="utf-8", errors="replace")
        m = re.search(r"slack:C0CQTK01328:(\d+\.\d+)", text)
        if m:
            return "slack:C0CQTK01328:" + m.group(1)
    except Exception:
        pass
    if j.get("thread"):
        return j["thread"]
    slug = j.get("game") or derive_game_slug(j.get("title", ""), j.get("id", ""))
    try:
        dirs = sorted([p for p in SHARED.iterdir() if p.is_dir()], key=lambda p: p.stat().st_mtime, reverse=True)[:80]
        for p in dirs:
            if p.name == j.get("id"):
                continue
            try:
                txt = (p / "brief.md").read_text(encoding="utf-8", errors="replace")
            except Exception:
                continue
            m = re.search(r"slack:C0CQTK01328:(\d+\.\d+)", txt)
            if not m:
                continue
            st = lj(p / "status.json", {})
            st["id"] = p.name
            if job_matches_slug(st, slug):
                return "slack:C0CQTK01328:" + m.group(1)
    except Exception:
        pass
    return None


def notify_thread(c, text, job=None):
    """Post in the game's Slack thread (fallback: channel target). Always records the notice on the job."""
    s = c.get("slack") or {}
    target = None
    if job is not None:
        job.setdefault("notices", []).append({"t": time.time(), "text": text})
        target = thread_target(job)
    if not s.get("enabled") or (job is not None and not job.get("notify", True)):
        return
    target = target or s.get("target", "slack:C0CQTK01328")
    rc, _, err = run(["hermes", "send", "-q", "--to", target, text], 60)
    if rc != 0:
        log(f"SLACK-FAIL rc={rc} {err.strip()[:200]}")


def write_drop_marker(slug, state="dropped", reason="", job_id=""):
    DROPPED.mkdir(parents=True, exist_ok=True)
    clean = "-".join(slug_tokens(slug)) or str(slug)
    sj(DROPPED / (clean + ".json"), {"slug": clean, "state": state, "reason": reason, "job": job_id, "at": time.time()})
    return clean


def parse_headers(text):
    """Header lines at the top of a brief: difficulty, review, notify, title, stage, kind, game,
    type, priority, urgent (Batch C1 routing headers), unreal (R1-U/R2-U: yes/no; a "no" never overrides
    definitive Unreal evidence - see detect_unreal/is_unreal_job)."""
    meta = {}
    for line in (text or "").lstrip("\ufeff").splitlines()[:12]:
        m = re.match(r"^\s*(difficulty|review|notify|title|stage|kind|game|type|priority|urgent|unreal)\s*:\s*(.+?)\s*$", line, re.I)
        if m:
            meta[m.group(1).lower()] = m.group(2).strip()
    return meta


# ---- R1-U/R2-U Unreal rule: detection vocabulary ----------------------------------------------------------------
# Boss rule 07:33 PT Dec 17: any Unreal job or sub-job goes to the NUC first, then the Scar, and to the Acer ONLY as
# a last resort when the NUC and the Scar are both unavailable (offline) or over their RAM gates (NUC 80%, Scar 85%).
# Hard Unreal jobs never go to the Acer (hard never goes to the Acer at all, R1-C C4).
# Detection rule, in order (tests/test_batch_r1u.py + tests/test_r2_u.py cover every branch and false positives):
#   R2-U U-1: engine names are matched in ANY case with word boundaries: "unreal engine", "unreal editor",
#   "unreal 4/5" (Unreal 4, Unreal 5, Unreal 5.4), "ue4"/"ue5", .uproject/.uplugin, "Unreal C++", "Unreal
#   Blueprint(s)", UnrealEditor/UnrealBuildTool/UnrealPak/RunUAT/BuildCookRun. Bare "unreal" prose ("unreal results",
#   "feels unreal", "unreal deal") stays excluded.
#   R2-U U-2: an explicit "unreal: no"/false flag only suppresses jobs with NO definitive evidence. Definitive
#   evidence = kind containing unreal, or a clear marker above. When a negative flag meets definitive evidence the
#   job is treated as Unreal and a WARNING is logged (never silently downgraded).
#   R2-U U-3: a child job of an Unreal parent inherits unreal: true via is_unreal_job(child, parent=parent_job)
#   (or make_job(..., parent=parent_job)).
#   1. brief header "unreal: yes" (true/1/y)            -> Unreal
#   2. definitive evidence (kind / clear marker)        -> Unreal; if header "unreal: no" -> WARNING + Unreal
#   3. brief header "unreal: no" (false/0/n), no evidence -> NOT Unreal (explicit)
#   4. otherwise NOT Unreal.
UNREAL_HEADER_YES = ("yes", "true", "1", "y", "on", "enabled", "enable")
UNREAL_HEADER_NO = ("no", "false", "0", "n", "off", "disabled", "disable")
_STATE_JOBS = None   # latest loaded jobs map (D.__init__/save) for parent job-id lookups


_UNREAL_WARNED = set()


def _warn_unreal(jid, category, message):
    key = (jid, category)
    if jid and jid != "?":
        if key in _UNREAL_WARNED:
            return
        _UNREAL_WARNED.add(key)
    log(message)


def _lookup_job_id(pid):
    """R3-U 4: resolve a parent job id from the live jobs map, falling back to dispatcher-state.json."""
    pid = str(pid or "").strip()
    if not pid:
        return None
    if isinstance(_STATE_JOBS, dict):
        pj = _STATE_JOBS.get(pid)
        if isinstance(pj, dict):
            return pj
    try:
        st = lj(STATEF, {})
        if isinstance(st, dict) and isinstance(st.get("jobs"), dict):
            pj = st["jobs"].get(pid)
            if isinstance(pj, dict):
                return pj
    except Exception:
        pass
    return None


def _parent_is_unreal(parent, depth=0):
    """True when parent (job dict, bool flag, or job id string looked up in dispatcher state) is Unreal."""
    if depth >= 64:
        return False
    if parent is None:
        return False
    if isinstance(parent, bool):
        return parent
    if isinstance(parent, dict):
        return is_unreal_job(parent, _depth=depth + 1)
    if isinstance(parent, str):
        s = parent.strip()
        if not s:
            return False
        low = s.lower()
        if low in UNREAL_HEADER_YES or low == "unreal":
            return True
        if low in UNREAL_HEADER_NO:
            return False
        pj = _lookup_job_id(s)
        if pj is None:
            _warn_unreal(s, "missing-parent", f"WARNING Unreal parent job {s!r} not found")
            return False
        return is_unreal_job(pj, _depth=depth + 1)
    return False


def _unreal_flag(v):
    """R3-U 6: parse an unreal flag / header value -> (state, shown). state is True/False for common truthy/falsy
    words (yes/true/1/y/on/enabled, no/false/0/n/off/disabled; leading word wins so 'yes (UE project)' is yes),
    None when absent or unrecognised. shown is the actual value text (never None) for WARNING messages."""
    if v is None:
        return None, ""
    if isinstance(v, bool):
        return v, "true" if v else "false"
    if isinstance(v, (int, float)):
        return bool(v), str(v)
    raw = str(v).strip()
    if not raw:
        return None, ""
    m = re.match(r"([a-z0-9]+)", raw.lower())
    tok = m.group(1) if m else raw.lower()
    if tok in UNREAL_HEADER_YES or tok == "unreal":
        return True, raw
    if tok in UNREAL_HEADER_NO:
        return False, raw
    return None, raw


UNREAL_MARKER_RES = (
    ("unreal-kind", re.compile(r"(?<![A-Za-z0-9])unreal[-_](?:cpp|c\+\+|blueprints?|engine|editor|projects?|games?|levels?|cook|packag(?:e|ing)|build)(?![A-Za-z])", re.I)),
    ("uproject", re.compile(r"(?<![\w.-])[\w.-]*\.uproject\b", re.I)),
    ("uplugin", re.compile(r"(?<![\w.-])[\w.-]*\.uplugin\b", re.I)),
    ("ue4-ue5", re.compile(r"(?<![A-Za-z0-9])UE[ -]?[45](?:\.[0-9]+)?(?![A-Za-z0-9])", re.I)),
    ("ue-editor", re.compile(r"(?<![A-Za-z0-9])UE[45](?:Editor|BuildTool|Pak)(?![A-Za-z0-9])", re.I)),
    ("unreal-engine", re.compile(r"(?<![A-Za-z0-9])unreal[\s_-]*engine(?![A-Za-z])", re.I)),
    ("unreal-editor", re.compile(r"(?<![A-Za-z0-9])unreal[\s_-]+editor(?![A-Za-z])", re.I)),
    ("unreal-domain", re.compile(r"(?<![A-Za-z0-9])unreal[\s_-]+(?:projects?|games?|levels?)(?![A-Za-z])", re.I)),
    ("unreal-4-5", re.compile(r"\bunreal\s+(?:engine\s+)?[45](?:\.[0-9]+)?\b", re.I)),
    ("unreal-cpp", re.compile(r"\bunreal\s+c\+\+", re.I)),
    ("unreal-blueprint", re.compile(r"\bunreal\s+blueprints?\b", re.I)),
    ("unreal-tools", re.compile(r"\b(?:UnrealEditor|UnrealBuildTool|UnrealPak|RunUAT|BuildCookRun)\b", re.I)),
    ("uasset", re.compile(r"(?<![\w.-])[\w.-]*\.uasset\b", re.I)),
    ("umap", re.compile(r"(?<![\w.-])[\w.-]*\.umap\b", re.I)),
    ("unreal-cook-package", re.compile(r"(?i:\b(?:cook|cooking|cooked|package|packaging)\b)[^\n]{0,40}\b(?:Unreal(?:\s+Engine)?|UE5)\b")),
    ("unreal-cook-package", re.compile(r"\b(?:Unreal(?:\s+Engine)?|UE5)\b[^\n]{0,40}(?i:\b(?:cook|cooking|cooked|package|packaging)\b)")),
)


def _unreal_evidence(text, kind=""):
    """R2-U: definitive Unreal evidence in kind or text -> (True, why) / (False, ""). No header parsing here: the
    engine-name markers are case-insensitive with word boundaries (U-1) and never match bare lowercase prose
    "unreal" (e.g. "unreal results")."""
    k = str(kind or "").strip().lower()
    if "unreal" in k:
        return True, f"kind {k} contains unreal"
    for name, rx in UNREAL_MARKER_RES:
        m = rx.search(text or "")
        if m:
            return True, f"marker {name}: {m.group(0).strip()[:60]}"
    return False, ""


def detect_unreal(text, kind="", header=None, jid=""):
    """R1-U/R2-U: (is_unreal: bool, why: str). Rule in the R1-U comment above. header defaults to the brief's
    `unreal:` header line. Header "yes" -> Unreal. Definitive evidence (kind containing unreal or a clear marker)
    -> Unreal; if the header says "no" the contradiction is logged as a WARNING and the job stays Unreal (U-2).
    Header "no" without definitive evidence -> NOT Unreal. Otherwise NOT Unreal."""
    text = text or ""
    if header is None:
        header = parse_headers(text).get("unreal", "")
    flag, shown = _unreal_flag(header)
    if flag is None and shown:
        _warn_unreal(jid, "unknown", f"WARNING detect_unreal {jid or '?'}: unrecognised unreal header value {shown!r} ignored (use yes/no)")
    if flag is True:
        return True, f"header unreal: {shown}"
    ev, why = _unreal_evidence(text, kind)
    if ev:
        if flag is False:
            _warn_unreal(jid, "contradiction", f"WARNING detect_unreal {jid or '?'}: explicit unreal: {shown} ignored - definitive Unreal evidence "
                f"({why}); job treated as Unreal")
        return True, why
    if flag is False:
        return False, f"header unreal: {shown}"
    return False, ""


def is_unreal_job(j, parent=None, *, _depth=0):
    """R1-U/R2-U public predicate, shared by the dispatcher router and B7 swarm children (one router, no duplicated
    routing). Signature: is_unreal_job(job_dict, parent=None) -> bool.

    True when:
      * the job has an explicit positive flag: unreal true/yes/1/"unreal";
      * a child job's parent is Unreal (U-3 inheritance): pass the parent job dict as parent=parent_job, or embed
        it as j["parent"]; an Unreal parent makes the child Unreal even when the child has no marker of its own;
      * a positive `unreal: yes` header inside its brief/text;
      * definitive evidence on the job itself: kind containing "unreal", or a clear marker (U-1: .uproject/.uplugin,
        UE4/UE5, "unreal engine", "unreal editor", "unreal 4/5", "Unreal C++", ...) in its title/brief/text.
    An explicit unreal: false/no/0 flag suppresses ONLY jobs with no definitive evidence and no Unreal parent (U-2);
    when definitive evidence or an Unreal parent exists the negative flag is ignored, the job is treated as Unreal
    and a WARNING is logged. make_job() sets j["unreal"] via detect_unreal() and accepts parent=parent_job; a
    planner-authored swarm child can simply pass its parent to is_unreal_job(child, parent)."""
    if not isinstance(j, dict):
        return False
    jid = j.get("id") or "?"
    u = j.get("unreal")
    flag, shown = _unreal_flag(u)
    pos = flag is True
    neg = flag is False
    neg_val = shown if neg else ""
    if flag is None and shown:
        _warn_unreal(jid, "unknown", f"WARNING is_unreal_job {jid}: unrecognised unreal flag value {shown!r} ignored (use yes/no)")
    if pos:
        return True
    # a planner child dict carrying its brief text: `unreal:` and `kind:` header lines inside brief/text count
    # (R3-U Astra blocking: kind: unreal-cpp inside an embedded brief is definitive evidence, not only top-level kind)
    kind_hdrs = []
    for key in ("brief", "text"):
        t = j.get(key)
        if isinstance(t, str) and t.strip():
            meta = parse_headers(t)
            hv = meta.get("unreal", "")
            if hv:
                hflag, hshown = _unreal_flag(hv)
                if hflag is None and hshown:
                    _warn_unreal(jid, "unknown", f"WARNING is_unreal_job {jid}: unrecognised unreal header value {hshown!r} in {key} "
                        f"ignored (use yes/no)")
                elif hflag is True:
                    pos = True
                elif hflag is False:
                    neg = True
                    neg_val = hshown
            kh = meta.get("kind", "")
            if kh:
                kind_hdrs.append(str(kh).strip())
    if pos:
        return True
    # U-2: definitive evidence on the job itself (never hidden by an explicit negative flag)
    kind = " ".join(k for k in ([str(j.get("kind") or "").strip()] + kind_hdrs) if k)
    ev = False
    why = ""
    texts = []
    for key in ("title", "brief", "text"):
        t = j.get(key)
        if isinstance(t, str) and t.strip():
            texts.append(t)
    ev, why = _unreal_evidence("\n".join(texts), kind)
    if ev:
        if neg:
            _warn_unreal(jid, "contradiction", f"WARNING is_unreal_job {jid}: explicit unreal: {neg_val} ignored - definitive Unreal evidence "
                f"({why}); job treated as Unreal")
        return True
    # U-3: child inherits unreal: true from an Unreal parent (dict, bool, or job id string in dispatcher state)
    if parent is None and isinstance(j.get("parent"), (dict, bool, str)):
        parent = j.get("parent")
    if _parent_is_unreal(parent, _depth):
        if neg:
            _warn_unreal(jid, "contradiction", f"WARNING is_unreal_job {jid}: explicit unreal: {neg_val} on child ignored - parent job is Unreal; "
                f"child treated as Unreal")
        return True
    return bool(j.get("unreal_pending"))


def make_job(jid, stem, text, c, parent=None):
    """Job dict from a brief text (used by intake and tests): headers kind/game feed the build-limit rule,
    headers type/priority/urgent feed routing (Batch C1). parent=parent_job makes a child of an Unreal parent
    inherit unreal: true (R2-U U-3); an explicit "unreal: no" contradicted by evidence or an Unreal parent keeps
    the job Unreal and logs a WARNING (R2-U U-2)."""
    meta = parse_headers(text)
    diff, review, notify, title = parse_brief(text, c)
    resolved_title = title or stem or ""
    kind = (meta.get("kind") or "").strip().lower()
    game_hdr = (meta.get("game") or "").strip()
    game_slug = "-".join(slug_tokens(game_hdr)) if game_hdr else derive_game_slug(title or stem, jid)
    is_build = kind in GAME_KINDS or (diff == "hard" and bool(game_hdr))
    jtype = (meta.get("type") or "").strip().lower()
    if jtype not in JOB_TYPES:
        jtype = ""  # absent or unknown -> job_type() falls back to kind/difficulty
    prio = (meta.get("priority") or "").strip().lower()
    if prio not in PRIORITIES:
        prio = "normal"
    urgent = (meta.get("urgent") or "").strip().lower() in ("yes", "true", "1")
    # R3-U 3: detection sees the resolved title too (title header, else the brief file stem) so a stem marker is
    # detected at intake instead of producing a misleading "explicit unreal: False ignored" warning later.
    det_text = text or ""
    if resolved_title and resolved_title not in det_text:
        det_text = det_text + "\n" + resolved_title
    unreal, unreal_why = detect_unreal(det_text, kind, meta.get("unreal"), jid=jid)
    if not unreal and parent is not None and _parent_is_unreal(parent):
        uflag, ushown = _unreal_flag(meta.get("unreal"))
        if uflag is False:
            _warn_unreal(jid, "contradiction", f"WARNING make_job {jid}: explicit unreal: {ushown} ignored - parent job is Unreal; "
                f"child treated as Unreal")
        unreal, unreal_why = True, "inherited from Unreal parent"
    return {"id": jid, "title": resolved_title, "difficulty": diff, "review": review, "notify": notify,
            "state": "queued", "attempt": 0, "counted_attempts": 0, "retries": 0, "review_loops": 0, "stage": _stage_of(text),
            "queued_at": time.time(), "game": game_slug, "kind": kind, "game_header": game_hdr, "is_build": is_build,
            "type": jtype, "priority": prio, "urgent": urgent,
            "unreal": unreal, "unreal_marker": unreal_why,
            "contract": CONTRACT_MARK, "history": [], "attempts": []}


def parse_brief(text, c):
    meta = parse_headers(text)
    diff = meta.get("difficulty", "").lower()
    if diff not in ("hard", "easy"):
        low = text.lower()
        diff = "hard" if any(re.search(r"\b" + re.escape(k) + r"\b", low) for k in c["hard_keywords"]) else "easy"
    review = meta.get("review", "yes" if diff == "hard" else "no").lower() in ("yes", "true", "1", "opus")
    notify = meta.get("notify", "yes").lower() not in ("no", "false", "0")
    return diff, review, notify, meta.get("title")


# ---- score / loop parser (result.md + done.json) ----------------------------------------------------------
CONTRACT_MARK = "hermes-done/1"  # gate/contract marker set on every job at intake; jobs without it are legacy (pre-gate)
GAME_KINDS = ("game-build", "game-polish", "game-packaging")
DONE_KINDS = ("game-design", "game-build", "game-polish", "game-packaging", "writing", "research", "coding", "review")
CONTRACT_HEADING = "## Completion contract - done.json (hermes-done/1) is REQUIRED for every job"


def completion_contract(jid, kind_hint=""):
    """The universal done.json completion contract injected into EVERY brief at intake (Batch A rework A1).
    States exactly what gate_check enforces, for every kind, whether or not the original brief mentions done.json."""
    kinds = "|".join(DONE_KINDS)
    kind_val = kind_hint if kind_hint in DONE_KINDS else "game-build"
    if kind_hint in DONE_KINDS:
        hint = f'For this job use "kind": "{kind_hint}".'
    else:
        hint = ('Set "kind" to the one matching this job: the brief\'s kind header when present, else '
                'game-build / game-polish / game-packaging for a game build job, game-design for a design job, '
                'writing / research / coding / review otherwise.')
    return f"""{CONTRACT_HEADING}

The device-router gate checks this after you finish, whatever this brief says above (even if it never mentions
done.json). Missing or failing proof sends the job back for a fix loop, then parks it.

Write `done.json` (valid JSON) in the job root next to `result.md`:

```json
{{
  "schema": "hermes-done/1",
  "job_id": "{jid}",
  "kind": "{kind_val}",
  "status": "complete",
  "result_md": "result.md",
  "self_score": 9.0,
  "loops": 5,
  "loop_scores": [6.0, 7.0, 8.0, 8.5, 9.0],
  "ledger_ok": true,
  "processes_stopped": true,
  "build_dir": null,
  "upload_zip": null,
  "qa": null,
  "files": ["result.md"],
  "commits": ["<hash> <message>"],
  "open_items": []
}}
```

The gate checks the following; it passes only when ALL of these hold:
1. done.json is a JSON object with schema "hermes-done/1", status "complete", and a valid kind ({kinds}).
2. self_score >= 9 and loops >= 5; loop_scores is a list of at least `loops` numbers (record one score per loop;
   the example below has loop_scores length == loops).
3. ledger_ok is true (numbers ledger + one fresh full re-read of result.md done after the last change) and
   processes_stopped is true (a JSON boolean, not a string; stop every server/browser/node process you started).
4. result.md exists, its self-score line equals done.json self_score, and it ends with exactly these two lines:
   Self-score: X/10
   Completed N loops
   (X = self_score, N = loops; a score that appears only in a loop table does not count).
5. Game kinds (game-build, game-polish, game-packaging):
   - build_dir: relative path inside the job folder to the build directory, which must exist and contain index.html.
   - qa: an object with selfreview_json (relative path to an existing qa/selfreview.json), viewports_passed >= 5,
     console_errors == 0, ad_break_ok true, ad_fail_ok true, vision_checked >= 5, vision_fail == 0.
   - game-build and game-packaging also need upload_zip (relative path to an existing zip, e.g. upload/game.zip);
     game-polish keeps upload_zip null.
6. game-design: files is a non-empty list and at least one listed file (the design doc) exists; set build_dir,
   upload_zip and qa to null.
7. writing, research, coding and review: set build_dir, upload_zip and qa to null; list your deliverables in files.
Every path in done.json must be relative and stay inside the job folder. "status": "incomplete" or "blocked" is
honest when you could not finish, but the gate then fails. {hint}"""


def inject_completion_contract(text, jid, kind_hint=""):
    """Append the universal contract block to a brief at intake unless it is already there (idempotent)."""
    if CONTRACT_HEADING in (text or ""):
        return text
    return (text or "").rstrip() + "\n\n" + completion_contract(jid, kind_hint) + "\n"


def _valid_score(v):
    try:
        f = float(v)
    except Exception:
        return None
    return f if 0.0 <= f <= 10.0 else None


def _last_valid(pattern, text):
    for m in reversed(list(re.finditer(pattern, text))):
        v = _valid_score(m.group(1))
        if v is not None:
            return v
    return None


def parse_loop_tables(text):
    """Markdown tables with a Loop column and a Score column -> [{rows, last_score, header}]."""
    out = []
    lines = (text or "").splitlines()
    i = 0
    while i < len(lines):
        if not lines[i].strip().startswith("|"):
            i += 1
            continue
        j = i
        while j < len(lines) and lines[j].strip().startswith("|"):
            j += 1
        block = lines[i:j]
        i = j
        if len(block) < 3:
            continue
        cells = lambda ln: [c.strip() for c in ln.strip().strip("|").split("|")]
        hdr = [c.lower() for c in cells(block[0])]
        loop_idx = score_idx = None
        for k, h in enumerate(hdr):
            if loop_idx is None and re.search(r"\bloop\b", h):
                loop_idx = k
            if score_idx is None and re.search(r"\bscore\b", h):
                score_idx = k
        if loop_idx is None or score_idx is None:
            continue
        rows, last_score = 0, None
        for rl in block[2:]:
            c = cells(rl)
            if len(c) <= max(loop_idx, score_idx):
                continue
            lv = re.sub(r"[*`]", "", c[loop_idx]).strip()
            if not re.match(r"^(?:loop\s*|l|#)?\s*\d+$", lv, re.I):
                continue
            rows += 1
            m = re.search(r"(\d+(?:\.\d+)?)", re.sub(r"[*`]", "", c[score_idx]))
            if m:
                v = _valid_score(m.group(1))
                if v is not None:
                    last_score = v
        if rows:
            out.append({"rows": rows, "last_score": last_score, "header": block[0]})
    return out


SCORE_PATTERNS = [
    ("self_score_line", r"(?im)^[\s>*#-]*(?:final\s+)?self[-_ ]?score\s*[:=]\s*(\d+(?:\.\d+)?)\s*/\s*10"),
    ("self_score_line", r"(?im)^[\s>*#-]*(?:final\s+)?self[-_ ]?score\s*[:=]\s*(\d+(?:\.\d+)?)\s*$"),
    ("self_score_inline", r"(?i)\b(?:final\s+)?self[-_ ]?score\s*[:=]\s*(\d+(?:\.\d+)?)\s*/\s*10"),
    ("honest_status", r"(?i)honest\s+status\s*[:=]?\s*(\d+(?:\.\d+)?)\s*/\s*10"),
    ("x_of_10_self_score", r"(?i)(\d+(?:\.\d+)?)\s*/\s*10\s*self[-_ ]?score"),
]
TAIL_SCORE_PATTERNS = [
    r"(?im)^[\s>*#-]*(?:final\s+)?score\s*[:=]\s*(\d+(?:\.\d+)?)\s*/\s*10",
    r"(?i)\bscore\s*[:=]\s*(\d+(?:\.\d+)?)\s*/\s*10",
]


def parse_result_md(text):
    """Score and loop count from a result.md. Handles 'Self-score: X/10', 'Final self-score', 'Honest status: X/10',
    'Score: X/10' near the end, 'X/10 self-score', bold/markdown variants, loop tables and loop-count wordings."""
    raw = text or ""
    flat = re.sub(r"[*`]+", "", raw)
    score, score_src = None, None
    for name, pat in SCORE_PATTERNS:
        v = _last_valid(pat, flat)
        if v is not None:
            score, score_src = v, name
            break
    if score is None:
        tail = "\n".join([l for l in flat.splitlines() if l.strip()][-40:])
        for pat in TAIL_SCORE_PATTERNS:
            v = _last_valid(pat, tail)
            if v is not None:
                score, score_src = v, "score_tail"
                break
    tables = parse_loop_tables(raw)
    if score is None:
        lt = [t for t in tables if t["last_score"] is not None]
        if lt:
            score, score_src = lt[-1]["last_score"], "loop_table_last_score"
    loops, loops_src = None, None
    ms = re.findall(r"(?i)completed\s*[:\-]?\s*(\d+)\s+loops?\b", flat)
    if ms:
        loops, loops_src = int(ms[-1]), "completed_loops"
    if loops is None and tables:
        best = max(tables, key=lambda t: t["rows"])
        loops, loops_src = int(best["rows"]), "loop_table_rows"
    if loops is None:
        cands = [int(x) for x in re.findall(r"(?i)\b(\d+)\s+(?:logged\s+|done\s+|total\s+)?(?:self[-_ ]?review\s+)?loops?\b", flat)
                 if 1 <= int(x) <= 99]
        if cands:
            loops, loops_src = max(cands), "n_loops"
    if loops is None:
        heads = [int(x) for x in re.findall(r"(?im)^\s*#{1,6}\s+.*?\bloop\s+(\d+)\b", flat) if 1 <= int(x) <= 99]
        if heads:
            loops, loops_src = max(heads), "loop_headings"
    return {"score": score, "loops": loops, "score_source": score_src, "loops_source": loops_src}


def read_self_report(d):
    """Prefer done.json self_score/loops; else parse result.md. Returns {score, loops, score_source, loops_source, note}."""
    d = Path(d)
    score = loops = None
    score_src = loops_src = None
    done = {}
    try:
        p = d / "done.json"
        if p.is_file():
            v = json.loads(p.read_text(encoding="utf-8", errors="replace"))
            if isinstance(v, dict):
                done = v
    except Exception:
        done = {}
    ds = _gate_num(done.get("self_score"))
    dl = _gate_num(done.get("loops"))
    if ds is not None:
        score, score_src = ds, "done.json"
    if dl is not None:
        loops, loops_src = int(dl), "done.json"
    txt = ""
    try:
        p = d / "result.md"
        if p.is_file():
            txt = p.read_text(encoding="utf-8", errors="replace")
    except Exception:
        txt = ""
    parsed = parse_result_md(txt) if txt else {"score": None, "loops": None, "score_source": None, "loops_source": None}
    if score is None and parsed.get("score") is not None:
        score, score_src = parsed["score"], "result.md:" + str(parsed.get("score_source"))
    if loops is None and parsed.get("loops") is not None:
        loops, loops_src = parsed["loops"], "result.md:" + str(parsed.get("loops_source"))
    note = "" if score is not None else "no self-score found in done.json or result.md"
    return {"score": score, "loops": loops, "score_source": score_src, "loops_source": loops_src, "note": note}


# ---- done.json gate (contract section 'Gate') -------------------------------------------------------------
def _gate_num(v):
    """Finite number only: rejects bools, non-numbers and NaN/Infinity (json.loads accepts NaN/Infinity literals,
    so a done.json with NaN self_score/loops/loop_scores must fail the gate cleanly; R3-U 7)."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    try:
        f = float(v)
    except Exception:
        return None
    return f if math.isfinite(f) else None


def _gate_path_ok(rel):
    """Relative path inside the job folder only."""
    if not isinstance(rel, str) or not rel.strip():
        return False
    r = rel.replace("\\", "/").strip()
    if r.startswith("/") or re.match(r"^[A-Za-z]:", r):
        return False
    return ".." not in r.split("/")


def _gate_exists(d, rel):
    return _gate_path_ok(rel) and (Path(d) / str(rel).replace("\\", "/")).exists()


def gate_check(d, review_cfg=None):
    """Contract 'Gate' (pure read). Returns {pass, missing[], self_score, self_loops, score_source, kind, ...}.
    R2-U: loop_scores must be a list of numbers with at least `loops` entries (loops >= min_loops)."""
    d = Path(d)
    rc = review_cfg or {}
    pass_score = float(rc.get("pass_score", 9))
    min_loops = int(rc.get("min_loops", 5))
    missing = []
    info = {"pass": False, "missing": missing, "self_score": None, "self_loops": None, "score_source": None,
            "kind": None, "done_json": False, "has_result_md": False, "result_md_score": None}
    rp = d / "result.md"
    res_txt = ""
    if rp.is_file():
        info["has_result_md"] = True
        try:
            res_txt = rp.read_text(encoding="utf-8", errors="replace")
        except Exception:
            res_txt = ""
    parsed = parse_result_md(res_txt) if res_txt else {"score": None, "loops": None, "score_source": None, "loops_source": None}
    info["result_md_score"] = parsed.get("score")
    if parsed.get("score") is not None:
        info["self_score"] = parsed["score"]
        info["self_loops"] = parsed.get("loops")
        info["score_source"] = "result.md:" + str(parsed.get("score_source"))
    dj = d / "done.json"
    if not dj.is_file():
        missing.append("done.json missing")
        return info
    info["done_json"] = True
    try:
        done = json.loads(dj.read_text(encoding="utf-8", errors="replace"))
    except Exception as e:
        missing.append(f"done.json invalid JSON: {e}")
        return info
    if not isinstance(done, dict):
        missing.append("done.json is not a JSON object")
        return info
    ds = _gate_num(done.get("self_score"))
    dl = _gate_num(done.get("loops"))
    if ds is not None:
        info["self_score"] = ds
        info["score_source"] = "done.json"
    if dl is not None:
        info["self_loops"] = int(dl)
    if done.get("schema") != "hermes-done/1":
        missing.append(f"done.json schema {done.get('schema')!r} != 'hermes-done/1'")
    if done.get("status") != "complete":
        missing.append(f"done.json status {done.get('status')!r} != 'complete'")
    kind = done.get("kind")
    info["kind"] = kind
    if kind not in DONE_KINDS:
        missing.append(f"done.json kind {kind!r} is not a valid kind")
    if ds is None:
        missing.append("done.json self_score missing")
    elif ds < pass_score:
        missing.append(f"self_score {ds:g} < {pass_score:g}")
    if dl is None:
        missing.append("done.json loops missing")
    elif int(dl) < min_loops:
        missing.append(f"loops {int(dl)} < {min_loops}")
    ls = done.get("loop_scores")
    if not isinstance(ls, list) or not ls or any(_gate_num(x) is None for x in ls):
        missing.append("loop_scores missing or not a non-empty list of numbers")
    elif dl is not None and len(ls) < int(dl):
        # R2-U (requested by Opus+Astra): one score per loop - a 5-loop claim needs at least 5 loop_scores
        missing.append(f"loop_scores has {len(ls)} entries < loops {int(dl)}")
    if done.get("ledger_ok") is not True:
        missing.append("ledger_ok is not true")
    if done.get("processes_stopped") is not True:
        missing.append("processes_stopped is not true")
    # 4. result.md exists and its self-score equals done.json self_score
    if not rp.is_file():
        missing.append("result.md missing")
    elif parsed.get("score") is None:
        missing.append("result.md self-score not found")
    elif parsed.get("score_source") == "loop_table_last_score":
        missing.append("result.md self-score line missing (only a loop table score found)")
    elif ds is not None and abs(float(parsed["score"]) - ds) > 1e-9:
        missing.append(f"result.md self-score {parsed['score']:g} != done.json self_score {ds:g}")
    # 5. game kinds
    if kind in GAME_KINDS:
        bd = done.get("build_dir")
        if not _gate_path_ok(bd):
            missing.append(f"build_dir missing or invalid ({bd!r})")
        elif not (d / str(bd).replace("\\", "/")).is_dir():
            missing.append(f"build_dir '{bd}' missing")
        elif not (d / str(bd).replace("\\", "/") / "index.html").is_file():
            missing.append(f"build_dir '{bd}' has no index.html")
        qa = done.get("qa")
        if not isinstance(qa, dict):
            missing.append("qa block missing")
            qa = {}
        sr = qa.get("selfreview_json")
        if not _gate_path_ok(sr):
            missing.append(f"qa.selfreview_json missing or invalid ({sr!r})")
        elif not (d / str(sr).replace("\\", "/")).is_file():
            missing.append(f"qa.selfreview_json '{sr}' missing")
        vp = _gate_num(qa.get("viewports_passed"))
        if vp is None:
            missing.append("qa.viewports_passed missing")
        elif vp < 5:
            missing.append(f"qa viewports_passed {vp:g} < 5")
        ce = _gate_num(qa.get("console_errors"))
        if ce is None:
            missing.append("qa.console_errors missing")
        elif ce != 0:
            missing.append(f"qa console_errors {ce:g} != 0")
        if qa.get("ad_break_ok") is not True:
            missing.append("qa.ad_break_ok is not true")
        if qa.get("ad_fail_ok") is not True:
            missing.append("qa.ad_fail_ok is not true")
        vc = _gate_num(qa.get("vision_checked"))
        if vc is None:
            missing.append("qa.vision_checked missing")
        elif vc < 5:
            missing.append(f"qa vision_checked {vc:g} < 5")
        vf = _gate_num(qa.get("vision_fail"))
        if vf is None:
            missing.append("qa.vision_fail missing")
        elif vf != 0:
            missing.append(f"qa vision_fail {vf:g} != 0")
        if kind in ("game-build", "game-packaging"):
            uz = done.get("upload_zip")
            if not _gate_path_ok(uz):
                missing.append(f"upload_zip missing or invalid ({uz!r})")
            elif not (d / str(uz).replace("\\", "/")).is_file():
                missing.append(f"upload_zip '{uz}' missing")
    # 6. game-design
    elif kind == "game-design":
        files = done.get("files")
        if not isinstance(files, list) or not files:
            missing.append("game-design files list missing in done.json")
        elif not any(_gate_exists(d, f) for f in files):
            missing.append("game-design design doc missing (none of the files listed in done.json exists)")
    info["pass"] = not missing
    return info


def is_legacy_job(j, gate_since=None):
    """True only for a job queued BEFORE the done.json gate first went live (gate_since, epoch seconds).
    Decided by time only: the contract marker is informational, so a missing marker alone is NEVER legacy
    (jobs intaken by an older still-running dispatcher lack it but are post-gate). If gate_since is unknown
    (None) nothing is legacy, so a job can never be parked just because its marker is missing."""
    if gate_since is None:
        return False
    try:
        return float(j.get("queued_at") or 0) < float(gate_since)
    except Exception:
        return False


def proof_only_fix(res, pass_score, min_loops):
    """True when done.json is missing entirely AND result.md alone parses to a passing self-score line with
    enough loops: the fix loop then asks only for the missing proof files, not a rebuild."""
    if res.get("done_json") or not res.get("has_result_md"):
        return False
    src = str(res.get("score_source") or "")
    if not src.startswith("result.md:") or "loop_table" in src:
        return False
    sc, lp = res.get("self_score"), res.get("self_loops")
    if sc is None or lp is None:
        return False
    try:
        return float(sc) >= float(pass_score) and int(lp) >= int(min_loops)
    except Exception:
        return False


def gate_job(d, review_cfg=None, job_id=None):
    """Run gate_check and write gate.json into the job folder. Returns the gate result dict."""
    d = Path(d)
    res = gate_check(d, review_cfg)
    res = dict(res)
    res["job_id"] = job_id or d.name
    res["at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    try:
        sj(d / "gate.json", res)
    except Exception as e:
        log(f"GATE-WRITE-ERR {d.name}: {e!r}")
    return res


# ---- build limits (audit F2-5): at most max_builds running, max_builds_per_game per game slug --------------
def is_build_job(j):
    """A build job = brief kind header is game-build/game-polish/game-packaging, OR difficulty hard with a game: header.
    Tuning/coding jobs (even difficulty hard) are not builds unless they carry one of those."""
    if "is_build" in j:
        return bool(j.get("is_build"))
    kind = str(j.get("kind") or "").strip().lower()
    if kind in GAME_KINDS:
        return True
    return j.get("difficulty") == "hard" and bool(j.get("game_header"))


def build_cap_ok(j, running_jobs, max_builds, max_builds_per_game):
    builds = [x for x in running_jobs if x is not j and is_build_job(x)]
    if len(builds) >= int(max_builds):
        return False, f"max_builds ({int(max_builds)}) running"
    slug = j.get("game") or ""
    if slug:
        same = [x for x in builds if (x.get("game") or "") == slug]
        if len(same) >= int(max_builds_per_game):
            return False, f"game {slug} already has {len(same)} build running (max {int(max_builds_per_game)})"
    return True, "ok"


def parse_stall_sec(text):
    for line in text.splitlines()[:12]:
        m = re.match(r"^\s*stall_sec\s*:\s*(\d+(?:\.\d+)?)\s*$", line.lstrip("\ufeff"), re.I)
        if m:
            try:
                return float(m.group(1))
            except Exception:
                return None
    return None


def ensure_proto_header(text, name):
    """Prototype briefs must carry stage: prototype; infer it from proto/prototype in the name."""
    if "proto" not in str(name or "").lower():
        return text
    if re.search(r"^\s*stage\s*:", text, re.M | re.I):
        return text
    return "stage: prototype\n" + text


def _newest_file(p):
    newest = 0.0
    try:
        p = Path(p)
        if not p.exists():
            return 0.0
        if p.is_file():
            return p.stat().st_mtime
        for root, dirs, files in os.walk(p):
            dirs[:] = [x for x in dirs if x not in ("node_modules", ".git")]
            for f in files:
                if f == "heartbeat":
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


def job_liveness(key, job_id, hermes_home=None, use_cache=True):
    """Newest activity across job folder, jobs-local key, hermes out key, and job session/log activity."""
    hh = Path(hermes_home or HERMES_HOME)
    now = time.time()
    ck = (str(key), str(job_id), str(hh))
    ent = _ACT_CACHE.get(ck)
    if use_cache and ent and now - ent[0] < 10:
        return ent[1]
    newest = 0.0
    newest = max(newest, _newest_file(SHARED / str(job_id)))
    newest = max(newest, _newest_file(JOBS_LOCAL / str(key)))
    newest = max(newest, _newest_file(hh / "jobs" / "games" / "out" / str(key)))
    # session activity: latest last_activity_at / message timestamp for sessions whose cwd contains this job key
    dbs = [hh / "state.db"] + sorted((hh / "profiles").glob("*/state.db")) if (hh / "profiles").exists() else [hh / "state.db"]
    for db in dbs:
        if not db.exists():
            continue
        try:
            con = sqlite3.connect("file:" + str(db) + "?mode=ro", uri=True, timeout=1)
            try:
                rows = list(con.execute("SELECT id, last_activity_at FROM sessions WHERE cwd LIKE ?", ("%" + str(key) + "%",)))
                for sid, la in rows:
                    try:
                        if la and float(la) > newest:
                            newest = float(la)
                    except Exception:
                        pass
                    try:
                        r = con.execute("SELECT MAX(timestamp) FROM messages WHERE session_id=?", (sid,)).fetchone()
                        if r and r[0]:
                            if float(r[0]) > newest:
                                newest = float(r[0])
                    except Exception:
                        pass
            finally:
                con.close()
        except Exception:
            pass
    _ACT_CACHE[ck] = (now, newest)
    return newest


def _stage_of(text):
    for line in text.splitlines()[:12]:
        m = re.match(r"^\s*stage\s*:\s*(.+?)\s*$", line.lstrip("\ufeff"), re.I)
        if m:
            return m.group(1).strip().lower()
    return ""


# =====================================================================================================================
# Routing core (Batch C1): pure functions shared by the dispatcher and tune\tools\route-replay.py. No dispatcher loop,
# no global state; time and device states are arguments so tests and the replay tool can use a fake clock.
# =====================================================================================================================
def job_type(j, c=None):
    """Job type from the brief type: header, else the kind header, else the game build rule, else 'coding'.
    Tuning jobs (difficulty hard, no game build kind) fall back to 'coding' so they are never heavy/peak-held."""
    t = str(j.get("type") or "").strip().lower()
    if t in JOB_TYPES:
        return t
    kind = str(j.get("kind") or "").strip().lower()
    if kind in KIND_TO_TYPE:
        return KIND_TO_TYPE[kind]
    if kind in JOB_TYPES:
        return kind
    if j.get("difficulty") == "hard" and j.get("game_header") and not j.get("kind"):
        return "build"
    return "coding"


def job_priority(j):
    p = str(j.get("priority") or "normal").strip().lower()
    return p if p in PRIORITIES else "normal"


def queue_key(j):
    """Queue order: priority first (high, normal, low), then FIFO (queued_at), then id."""
    return (PRIO_RANK[job_priority(j)], float(j.get("queued_at") or 0), str(j.get("id") or ""))


def ram_cost_pct(j, c):
    tbl = (c or {}).get("ram_cost_pct") or DEFAULT_CFG["ram_cost_pct"]
    return float(tbl.get(job_type(j, c), tbl.get("default", 5)))


def expected_minutes(j, c):
    tbl = (c or {}).get("expected_minutes") or DEFAULT_CFG["expected_minutes"]
    return float(tbl.get(job_type(j, c), tbl.get("default", 30)))


def _fmt_ts(ts):
    return datetime.datetime.fromtimestamp(float(ts), datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")


def is_peak(ts, c=None):
    """True inside a peak window: Mon-Fri 01:00-04:00 and 06:00-10:00 UTC (peak_windows_utc / peak_days_utc).
    In Pacific time (UTC-8) that is 5-8 PM and 10 PM-2 AM, Sunday 5 PM through Friday 2 AM PT. Evaluating the fixed
    UTC windows on the UTC weekday handles the day offset and DST (the windows are defined in UTC by policy).
    Weekends (UTC Sat/Sun, i.e. Friday 2 AM PT through Sunday 5 PM PT) are off-peak all day."""
    c = c or {}
    wins = c.get("peak_windows_utc", [[1, 4], [6, 10]])
    days = c.get("peak_days_utc", [0, 1, 2, 3, 4])
    dt = datetime.datetime.fromtimestamp(float(ts), datetime.timezone.utc)
    if dt.weekday() not in days:
        return False
    h = dt.hour + dt.minute / 60.0 + dt.second / 3600.0
    return any(float(a) <= h < float(b) for a, b in wins)


def offpeak_fraction(ts, minutes, c=None):
    """Fraction of a run of `minutes` starting at `ts` that falls in off-peak (1-minute resolution)."""
    minutes = float(minutes)
    if minutes <= 0:
        return 0.0 if is_peak(ts, c) else 1.0
    n = max(1, int(round(minutes)))
    peak_min = sum(1 for i in range(n) if is_peak(float(ts) + i * 60.0, c))
    return max(0.0, min(1.0, (n - peak_min) / float(n)))


def peak_hold(j, c, now):
    """E-6: should this NEW job be held right now? -> (held: bool, why: str).
    Off when peak_hold_enabled is false (default). Never holds urgent jobs, non-heavy types, or anything off-peak."""
    if not (c or {}).get("peak_hold_enabled"):
        return False, "peak_hold_enabled=false"
    if j.get("urgent"):
        return False, "urgent"
    t = job_type(j, c)
    heavy = tuple(c.get("heavy_types") or HEAVY_TYPES)
    if t not in heavy:
        return False, f"type {t} not heavy"
    if not is_peak(now, c):
        return False, "off-peak"
    exp = expected_minutes(j, c)
    frac = offpeak_fraction(now, exp, c)
    need = float(c.get("peak_min_offpeak", 0.70))
    if frac + 1e-9 >= need:
        return False, f"offpeak {frac * 100:.0f}% >= {need * 100:.0f}%"
    return True, f"peak hold: {t} expected {exp:g} min, only {frac * 100:.0f}% off-peak (< {need * 100:.0f}%)"


# ---- F3-6 provider health ----------------------------------------------------------------------------------
def _provider_from_usage(name, path, now, stale):
    """Read ONE usage file (read-only). -> (state, why); state in ok|limited|unknown. Missing/stale -> unknown."""
    try:
        d = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return "unknown", "file missing"
    except Exception:
        return "unknown", "unreadable"
    if not isinstance(d, dict):
        return "unknown", "bad shape"
    fresh = lambda at: isinstance(at, (int, float)) and not isinstance(at, bool) and 0 <= now - float(at) <= stale
    if name == "openkodo":
        if not fresh(d.get("at")):
            return "unknown", "stale"
        vals = {k: d.get(k) for k in ("h5", "d7", "plan") if isinstance(d.get(k), (int, float))}
        if not vals:
            return "unknown", "no window fields"
        hi = [f"{k}={v:g}%" for k, v in vals.items() if v >= 100]
        return ("limited", ",".join(hi)) if hi else ("ok", "")
    if name == "opencode":
        if not fresh(d.get("at")):
            return "unknown", "stale"
        hits = []
        for w in ("fiveHour", "weekly", "monthly"):
            wv = d.get(w)
            if not isinstance(wv, dict):
                continue
            pct = wv.get("percent")
            stt = str(wv.get("status") or "").strip().lower()
            if (isinstance(pct, (int, float)) and pct >= 100) or stt in ("limited", "exceeded", "blocked",
                                                                           "rate_limited", "over_limit", "error"):
                hits.append(w)
        return ("limited", ",".join(hits)) if hits else ("ok", "")
    if name == "goat":
        real = d.get("real") if isinstance(d.get("real"), dict) else {}
        at = real.get("at") if fresh(real.get("at")) else d.get("updated")
        if not fresh(at):
            return "unknown", "stale"
        hits = []
        for w in ("fiveHour", "weekly", "monthly"):
            rw = real.get(w)
            if isinstance(rw, dict) and rw.get("exceeded"):
                hits.append(w)
        for w, wv in (d.get("windows") or {}).items():
            if isinstance(wv, dict):
                cap, cr = wv.get("cap"), wv.get("credits")
                if isinstance(cap, (int, float)) and cap > 0 and isinstance(cr, (int, float)) and cr >= cap:
                    hits.append(w)
        for w, until in (d.get("forced") or {}).items():
            if isinstance(until, (int, float)) and float(until) > now and w in ("fiveHour", "weekly", "monthly"):
                hits.append(w + " forced")
        return ("limited", ",".join(hits)) if hits else ("ok", "")
    return "unknown", "no rule"


def provider_health(c, now=None):
    """F3-6: read the usage files the router/cost-footer already write. -> {providers{}, all_limited, unknown, detail}.
    Provider is limited when refusal-router's limit-state-<name>.json has until > now, or the usage file says so.
    Missing/stale file -> unknown (never blocks). Only ALL THREE limited (openkodo, opencode, goat) blocks launches."""
    now = time.time() if now is None else float(now)
    stale = float((c or {}).get("provider_stale_s", 1800))
    files = (c or {}).get("provider_files") or {}
    ldir = Path(str((c or {}).get("limit_state_dir") or r"C:\hermes\home\plugins\refusal-router"))
    lfiles = (c or {}).get("limit_state_files") or {}
    out = {"providers": {}, "all_limited": False, "unknown": False, "detail": "", "at": now}
    for name in ("openkodo", "opencode", "goat"):
        state, why = "unknown", ""
        lf = ldir / str(lfiles.get(name, f"limit-state-{name}.json"))
        try:
            ld = json.loads(lf.read_text(encoding="utf-8-sig"))
            until = float(ld.get("until") or 0)
            if until > now:
                state, why = "limited", f"router limit until {_fmt_ts(until)}"
        except FileNotFoundError:
            pass
        except Exception:
            pass
        if state == "unknown":
            fp = files.get(name)
            state, why = _provider_from_usage(name, fp, now, stale) if fp else ("unknown", "no path")
        out["providers"][name] = {"state": state, "why": why}
    states = [v["state"] for v in out["providers"].values()]
    out["all_limited"] = all(s == "limited" for s in states)
    out["unknown"] = any(s == "unknown" for s in states)
    out["detail"] = " ".join(f"{n}={v['state']}" + (f"({v['why']})" if v["why"] else "")
                             for n, v in out["providers"].items())
    return out


# ---- F3-7 failure classes ------------------------------------------------------------------------------------
_LIMIT_RE = re.compile(r"\b429\b|provider limited|all providers limited|rate[ _-]?limit|usage limit|quota|"
                       r"credit limit|out of credits|too many requests", re.I)
_QUALITY_RE = re.compile(r"gate fail|gate failed|self[- ]?score|quality|low score|review fail|missing proof", re.I)


def classify_failure(why="", out=""):
    """Retry class of a failed attempt (F3-7):
      limit   - provider limited / HTTP 429 / quota / out of credits: wait limit_retry_s, retry later, never counts
                against max_attempts.
      quality - gate fail / low self-score: the existing review() fix loop owns it (never requeued here).
      infra   - everything else: worker died, ssh failed, crash with no output, job vanished, stalled, timeout,
                device offline. The job is requeued and kept off the failed device (infra_avoid_s) so it retries on
                another eligible device."""
    hay = str(why or "")
    tail = str(out or "")[-2000:]
    if _LIMIT_RE.search(hay) or _LIMIT_RE.search(tail):
        return "limit"
    if _QUALITY_RE.search(hay):
        return "quality"
    return "infra"


# ---- F3-4 / F3-7 routing decision (pure) ---------------------------------------------------------------------
def route_order(c, j, states=None):
    """Device order for this job: primary (NUC) first while nuc_first is true, then overflow_order[difficulty]
    (config; legacy difficulty_map is the fallback). Only devices configured in c["devices"] (or present in states).
    R1-C C4: a HARD job never gets a HARD_NEVER_DEVICES device (the Acer): forbidden names are dropped from the
    order here, whatever the config says (overflow_order, legacy difficulty_map, retries, infra avoidance).
    R1-U Unreal rule: an UNREAL job ignores overflow_order/difficulty_map and uses UNREAL_ORDER - NUC, then Scar,
    then (EASY Unreal only) the Acer last. Hard / non-easy Unreal jobs never have the Acer in their order."""
    c = c or {}
    diff = j.get("difficulty")
    prim = c.get("primary", "nuc")
    known = set((c.get("devices") or {}).keys()) or set((states or {}).keys())
    uj = is_unreal_job(j)
    if uj:
        order = list(UNREAL_ORDER["easy" if diff == "easy" else "hard"])
    else:
        ov = (c.get("overflow_order") or {}).get(diff)
        if not ov:
            ov = [d for d in (c.get("difficulty_map") or {}).get(diff or "hard", []) if d != prim]
        order = []
        if c.get("nuc_first", True) and prim not in ov:
            order.append(prim)
        for d in ov:
            if d not in order:
                order.append(d)
        if not order:
            order = [prim]
    forbidden = HARD_NEVER_DEVICES if diff == "hard" else ()
    if uj and diff != "easy":
        forbidden = tuple(dict.fromkeys(list(forbidden) + list(UNREAL_LAST_RESORT)))
    order = [d for d in order if d not in forbidden and d in known]
    if not order:
        # fallback: primary if allowed (and configured when any device is configured), else first known allowed one
        if prim not in forbidden and (not known or prim in known):
            order = [prim]
        else:
            order = [d for d in sorted(known) if d not in forbidden][:1]
    return order


def _dev_ram_gb(st):
    for k in ("ram_gb", "total_gb"):
        v = (st or {}).get(k)
        if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0:
            return float(v)
    return None


def device_check(c, j, name, st, now, cost=None):
    """F3-4 check of one device for one job -> (eligible: bool, text, info).
    text is the ROUTE fragment, e.g. 'ram 72% projected 77% < 80' or 'offline'. Jobs launched on this device inside
    the settle window are already inside projected (state pending_pct), so no settle wait is needed."""
    dev = ((c or {}).get("devices") or {}).get(name, {}) or {}
    if j.get("difficulty") == "hard" and name in HARD_NEVER_DEVICES:
        return False, "forbidden for hard jobs (hard never runs on the Acer)", {}
    if is_unreal_job(j) and name in UNREAL_LAST_RESORT and j.get("difficulty") != "easy":
        return False, "last resort for easy Unreal only (hard/unreal non-easy never runs on the Acer)", {}
    if dev.get("disabled"):
        return False, "disabled", {}
    if not st or not st.get("online"):
        return False, "offline", {}
    if scar_guard(c, name) and busy_reason(st):
        return False, busy_reason(st), {}
    if st.get("worker_alive") is False:
        return False, "worker not running", {}
    av = (j.get("avoid") or {}).get(name, 0)
    if av and float(av) > now:
        return False, f"avoided after infra failure until {_fmt_ts(av)}", {}
    gate = float(dev.get("ram_gate_pct", 80 if name == (c or {}).get("primary", "nuc") else 85))
    cost = ram_cost_pct(j, c) if cost is None else float(cost)
    ram = st.get("ram")
    if not isinstance(ram, (int, float)):
        return False, "ram unknown", {}
    pending = float(st.get("pending_pct") or 0)
    projected = float(ram) + cost + pending
    txt = f"ram {float(ram):g}% projected {projected:g}%" + (f" (+{pending:g}% pending)" if pending else "")
    if projected >= gate:
        return False, f"{txt} >= {gate:g}", {"projected": projected}
    rg = _dev_ram_gb(st)
    reserve = float((c or {}).get("reserve_gb", 2.0))
    if rg:
        free = rg * (100.0 - projected) / 100.0
        if free < reserve:
            return False, f"{txt} free {free:.1f}GB < {reserve:g}GB reserve", {"projected": projected, "free_gb": free}
    mj = dev.get("max_jobs")
    if mj and int(st.get("running") or 0) >= int(mj):
        return False, f"{txt} max_jobs {int(mj)}", {"projected": projected}
    return True, f"{txt} < {gate:g}", {"projected": projected}


def route_line(j, res):
    """ROUTE log line for a decision:
    ROUTE <id> type=<type> prio=<prio> [unreal=yes] -> <device|none> | <dev status> | ... | reason=<reason>
    unreal=yes is present only for Unreal jobs (R1-U); non-Unreal lines are byte-identical to before."""
    parts = res.get("parts") or []
    dev = res.get("device") or "none"
    u = " unreal=yes" if is_unreal_job(j) else ""
    return (f"ROUTE {j.get('id')} type={res.get('type') or job_type(j)} prio={res.get('prio') or job_priority(j)}{u} "
            f"-> {dev} | " + " | ".join(parts) + f" | reason={res.get('reason') or 'ok'}")


def _parts(c, j, states, now, cost=None):
    return [f"{n} {device_check(c, j, n, (states or {}).get(n), now, cost)[1]}" for n in route_order(c, j, states)]


def route(c, j, states, now=None, health=None):
    """THE routing function (dispatcher + route-replay). Pure. states: {name: {online, worker_alive, ram, ram_gb,
    disabled, running, pending_pct}}. Returns dict with device (name or None), held, hold_class ("" | peak | limit |
    capacity), reason, parts, type, prio, cost_pct, line."""
    now = time.time() if now is None else float(now)
    c = c or DEFAULT_CFG
    typ, prio = job_type(j, c), job_priority(j)
    cost = ram_cost_pct(j, c)
    uj = is_unreal_job(j)
    res = {"device": None, "type": typ, "prio": prio, "held": False, "hold_class": "",
           "reason": "", "parts": [], "cost_pct": cost, "now": now, "unreal": uj}
    # 1) per-job / global holds that do not depend on any device
    rnb = float(j.get("retry_not_before") or 0)
    if rnb > now:
        res.update(held=True, hold_class="limit", reason=f"provider limited: wait and retry after {_fmt_ts(rnb)}")
        res["parts"] = _parts(c, j, states, now, cost)
        res["line"] = route_line(j, res)
        return res
    h = health
    if h is None and (c or {}).get("provider_health_enabled", True):
        h = provider_health(c, now)
    if h is not None:
        res["health"] = h
        if h.get("all_limited"):
            res.update(held=True, hold_class="limit", reason="all providers limited")
            res["parts"] = _parts(c, j, states, now, cost)
            res["line"] = route_line(j, res)
            return res
    held, why = peak_hold(j, c, now)
    if held:
        res.update(held=True, hold_class="peak", reason=why)
        res["parts"] = _parts(c, j, states, now, cost)
        res["line"] = route_line(j, res)
        return res
    # 2) devices in order (NUC first, then overflow by difficulty)
    order = route_order(c, j, states)
    for i, name in enumerate(order):
        ok, why, _info = device_check(c, j, name, states.get(name), now, cost)
        res["parts"].append(f"{name} {why}")
        if ok:
            res["device"] = name
            res["reason"] = "ok"
            # informational status of the remaining devices (same format as the brief's example line)
            for other in order[i + 1:]:
                res["parts"].append(f"{other} {device_check(c, j, other, states.get(other), now, cost)[1]}")
            break
    if res["device"] is None:
        res["held"] = True
        res["hold_class"] = "capacity"
        if uj and j.get("difficulty") == "easy":
            res["reason"] = "no device room (unreal easy: NUC, Scar and Acer last resort all unavailable or over RAM gate)"
        elif uj:
            res["reason"] = "no device room (unreal hard: NUC and Scar unavailable or over RAM gate; Acer never for hard)"
        else:
            res["reason"] = "no device room"
    res["line"] = route_line(j, res)
    return res


class D:
    def __init__(self):
        st = lj(STATEF, {})
        self.jobs = st.get("jobs", {})          # id -> job dict
        self.last_launch = st.get("last_launch", {})
        # Gate start time (legacy = queued_at < gate_since). Order: persisted state, then config.json
        # "gate_since" only when it is a number, then now (actual live cutover on first start).
        gs = None
        persisted = st.get("gate_since")
        if persisted is not None:
            try:
                gs = float(persisted)
            except Exception:
                gs = None
        if gs is None:
            conf_gs = cfg().get("gate_since")
            if conf_gs is not None and not isinstance(conf_gs, bool):
                try:
                    gs = float(conf_gs)
                except Exception:
                    gs = None
        if gs is None:
            gs = time.time()
        self.gate_since = gs
        self.reports = {}
        self.down_since = {}
        self.last_status_post = 0
        for j in self.jobs.values():
            if "counted_attempts" not in j:
                # Crash/timeout attempts only; review fix loops do not count toward max_attempts.
                j["counted_attempts"] = 0 if int(j.get("review_loops", 0) or 0) > 0 else int(j.get("attempt", 0) or 0)
        global _STATE_JOBS
        _STATE_JOBS = self.jobs
        n_backfill = 0
        try:
            n_backfill = self.backfill_unreal()
        except Exception as e:
            log(f"WARNING backfill_unreal failed: {e}")
        if st.get("gate_since") != gs or n_backfill:
            self.save()  # persist gate cutover / backfilled unreal flags

    def backfill_unreal(self, job=None):
        """Classify active legacy jobs. Retry unavailable briefs before dispatch."""
        changed = 0
        items = self.jobs.items() if job is None else [(job["id"], job)]
        for jid, j in items:
            if not isinstance(j, dict) or j.get("state") in (
                    "done", "failed", "cancelled", "superseded", "ready-for-qa", "review-failed"):
                continue
            if "unreal" in j and j.get("unreal") is not None:
                continue
            text = None
            for b in (SHARED / jid / "brief.md", JOBS_LOCAL / jid / "brief.md"):
                try:
                    if b.is_file():
                        text = b.read_text(encoding="utf-8", errors="replace")
                        break
                except Exception:
                    pass
            meta = parse_headers(text) if text else {}
            kind = " ".join(k for k in (str(j.get("kind") or "").strip(), str(meta.get("kind") or "").strip()) if k)
            title = str(j.get("title") or "")
            det_text = text or ""
            if title and title not in det_text:
                det_text = det_text + "\n" + title
            on, why = detect_unreal(det_text, kind, meta.get("unreal", ""), jid=jid)
            if text is None and not on:
                j["unreal_pending"] = True
                continue
            j.pop("unreal_pending", None)
            j["unreal"] = bool(on)
            j["unreal_marker"] = why or "backfill from brief file"
            changed += 1
            log(f"UNREAL-BACKFILL {jid}: unreal={bool(on)} ({j['unreal_marker']})")
        return changed

    def normalize_proto_briefs(self, c=None):
        """Add stage: prototype to queued prototype briefs (name contains proto/prototype) that lack it."""
        for f in list(QUEUE.glob("*.md")):
            if not smoke_allowed(c, f.stem) or "proto" not in f.stem.lower():
                continue
            try:
                txt = f.read_text(encoding="utf-8", errors="replace")
                nt = ensure_proto_header(txt, f.stem)
                if nt != txt:
                    f.write_text(nt, encoding="utf-8")
                    log(f"PROTO-HEADER added stage: prototype to queued brief {f.name}")
            except Exception:
                pass
        for j in self.jobs.values():
            if j.get("state") != "queued":
                continue
            if "proto" not in (str(j.get("id", "")) + " " + str(j.get("title", ""))).lower():
                continue
            b = SHARED / j["id"] / "brief.md"
            if not b.exists():
                continue
            try:
                txt = b.read_text(encoding="utf-8", errors="replace")
                nt = ensure_proto_header(txt, j.get("title", "") + " " + j.get("id", ""))
                if nt != txt:
                    b.write_text(nt, encoding="utf-8")
                    j["stage"] = "prototype"
                    log(f"PROTO-HEADER added stage: prototype to queued job {j['id']}")
            except Exception:
                pass

    def save(self):
        global _STATE_JOBS
        _STATE_JOBS = self.jobs
        st = {"jobs": self.jobs, "last_launch": self.last_launch}
        gs = getattr(self, "gate_since", None)
        if gs is not None:
            st["gate_since"] = gs
        sj(STATEF, st)

    def jstatus(self, j):
        sj(SHARED / j["id"] / "status.json", {k: v for k, v in j.items() if k != "brief_path"})

    # ---- guards: heartbeat/stall, retry supersede, max attempts, dropped/parked ------------------------------------
    def live_pid(self, j):
        """PID of a currently running attempt only (report first, local state file fallback)."""
        rep = self.reports.get(j.get("device"))
        if rep:
            js = (rep.get("jobs") or {}).get(j.get("key"))
            if js and js.get("state") == "running" and js.get("pid"):
                return js.get("pid")
        key = j.get("key")
        if key and j.get("device") == "nuc":
            s = lj(BASE / "state" / f"{key}.json", {})
            if s.get("state") == "running" and s.get("pid"):
                return s.get("pid")
        return None

    def mark_attempt(self, j, key, state, extra=None):
        if not key:
            return
        for a in j.setdefault("attempts", []):
            if a.get("key") == key:
                a["state"] = state
                if extra:
                    a.update(extra)
                return a
        a = {"key": key, "attempt": j.get("attempt"), "state": state, "device": j.get("device")}
        if extra:
            a.update(extra)
        j["attempts"].append(a)
        return a

    def fail_job(self, c, j, why):
        j["state"] = "failed"
        j["reason"] = why
        j["ended"] = time.time()
        j["history"].append({"t": time.time(), "event": "failed", "why": why, "device": j.get("device")})
        log(f"FAILED {j['id']} ({why})")
        notify_thread(c, f"[device-router] FAILED {j['title']}: {why}", j)
        self.jstatus(j)

    def cancel_job(self, c, j, new_state, reason, notify=True):
        """Cancel a queued or running job: kill its process first, mark state in status.json + history."""
        if j.get("state") not in ("queued", "running"):
            return False
        prev = j.get("state")
        key = j.get("key")
        if prev == "running" and key:
            try:
                pid = self.live_pid(j)
                if pid:
                    kill_pid(c.get("devices", {}).get(j.get("device"), {}), pid)
            except Exception as e:
                log(f"KILL-ERR {j['id']}: {e!r}")
            self.mark_attempt(j, key, new_state, {"reason": reason, "ended": time.time()})
        j["state"] = new_state
        j["reason"] = reason
        j["ended"] = time.time()
        j["history"].append({"t": time.time(), "event": new_state, "reason": reason, "device": j.get("device"), "key": key})
        log(f"{new_state.upper()} {j['id']} ({reason})")
        if notify:
            notify_thread(c, f"[device-router] {new_state.upper()} {j['title']}: {reason}", j)
        self.jstatus(j)
        return True

    def cancel_game(self, c, slug, reason, exclude_id=None, notify=True):
        n = 0
        for j in list(self.jobs.values()):
            if exclude_id and j.get("id") == exclude_id:
                continue
            if j.get("state") in ("queued", "running") and job_matches_slug(j, slug):
                if self.cancel_job(c, j, "cancelled", f"concept dropped/parked: {reason}", notify=notify):
                    n += 1
        return n

    def supersede_older(self, c, new_j):
        slug = new_j.get("game") or derive_game_slug(new_j.get("title", ""), new_j.get("id", ""))
        for oid, o in list(self.jobs.items()):
            if oid == new_j["id"]:
                continue
            if o.get("state") in ("queued", "running") and job_matches_slug(o, slug):
                self.cancel_job(c, o, "superseded", f"superseded by retry {new_j['id']}", notify=True)

    def reconcile_retries(self, c):
        retries = [j for j in self.jobs.values() if j.get("state") in ("queued", "running") and is_retry_job(j)]
        for r in sorted(retries, key=lambda x: x.get("queued_at", 0)):
            self.supersede_older(c, r)

    def check_drops(self, c):
        if not DROPPED.exists():
            return
        for f in sorted(DROPPED.glob("*.json")):
            m = lj(f, {})
            slug = m.get("slug") or f.stem
            state = m.get("state", "dropped")
            if not slug:
                continue
            for j in list(self.jobs.values()):
                if j.get("state") in ("queued", "running") and job_matches_slug(j, slug):
                    self.cancel_job(c, j, "cancelled", f"concept {state}: {m.get('reason', '')}".strip(), notify=True)

    def enforce_attempt_cap(self, c):
        cap = int(c.get("max_attempts", 2))
        for j in list(self.jobs.values()):
            if j.get("state") == "queued" and not j.get("review_loop_pending"):
                counted = int(j.get("counted_attempts", 0))
                if counted >= cap:
                    self.fail_job(c, j, f"max attempts ({cap}) reached")

    # ---- intake -------------------------------------------------------------------------------------------
    def pause_job(self, c, j, why="hustle paused"):
        """Paused mid-run: keep the current attempt and checkpoint, never requeue or mark failed."""
        now = time.time()
        j["state"] = "paused"
        j["paused_at"] = now
        j["paused_reason"] = why
        j["ended"] = now
        j["review_loop_pending"] = False
        self.mark_attempt(j, j.get("key"), "paused", {"ended": now, "reason": why})
        j.setdefault("history", []).append({"t": now, "event": "paused", "device": j.get("device"),
                                            "key": j.get("key"), "why": why})
        log(f"PAUSED {j['id']} on {str(j.get('device')).upper()} key={j.get('key')} ({why})")
        notify_thread(c, f"[device-router] PAUSED {j.get('title')} on {str(j.get('device')).upper()} ({why}) - queue frozen", j)
        self.jstatus(j)

    def intake(self, c):
        if PAUSED.exists():
            return  # Boss pause: leave queue files untouched, start nothing
        for f in sorted(QUEUE.glob("*.md"), key=lambda x: x.stat().st_mtime):
            if not smoke_allowed(c, f.stem):
                continue
            if time.time() - f.stat().st_mtime < 3:
                continue  # still being written / synced
            jid = time.strftime("%Y%m%d-%H%M%S-") + re.sub(r"[^A-Za-z0-9_-]", "-", f.stem)[:40]
            d = SHARED / jid
            d.mkdir(parents=True, exist_ok=True)
            text = f.read_text(encoding="utf-8", errors="replace")
            text = ensure_proto_header(text, f.stem)
            f.unlink()
            meta = parse_headers(text)
            diff, review, notify, title = parse_brief(text, c)
            if "proto" in (jid + " " + str(title or f.stem)).lower():
                text = ensure_proto_header(ensure_proto_header(text, title or f.stem), jid)
                stage = "prototype"
            else:
                stage = _stage_of(text)
            j = make_job(jid, f.stem, text, c)
            # A1: every brief carries the full done.json contract, independently of what the original brief says.
            hint = j.get("kind") if j.get("kind") in DONE_KINDS else (
                f.stem.lower() if f.stem.lower() in DONE_KINDS else ("game-build" if j.get("is_build") else ""))
            text = inject_completion_contract(text, jid, hint)
            (d / "brief.md").write_text(text, encoding="utf-8")
            if stage and not j.get("stage"):
                j["stage"] = stage
            stall_sec = parse_stall_sec(text)
            if stall_sec:
                j["stall_sec"] = stall_sec  # test hook only; production jobs use config stall_min (20 min)
            m = re.search(r"slack:C0CQTK01328:(\d+\.\d+)", text)
            if m:
                j["thread"] = "slack:C0CQTK01328:" + m.group(1)
            self.jobs[jid] = j
            self.jstatus(j)
            log(f"QUEUED {jid} difficulty={diff} review={review} game={j['game']} contract={CONTRACT_MARK}")
            if is_retry_job(j):
                self.supersede_older(c, j)

    # ---- device eligibility ----------------------------------------------------------------------------------
    def can_take(self, c, name):
        """Legacy pre-C1 capacity check (kept for callers/tests that do not pass a job). New routing uses route()."""
        dev = c["devices"].get(name)
        if not dev or dev.get("disabled"):
            return False, "disabled"
        rep = self.reports.get(name)
        if not rep:
            return False, "offline"
        if scar_guard(c, name) and busy_reason(rep):
            return False, busy_reason(rep)
        if not rep.get("worker_alive"):
            return False, "worker not running"
        last = float(self.last_launch.get(name, 0))
        if time.time() - last < c["settle_s"] or rep.get("at", 0) < last + c["settle_s"]:
            return None, "settling"
        if rep["ram"] >= float(dev.get("ram_gate_pct", 85)):
            return False, f"RAM {rep['ram']}% >= {dev.get('ram_gate_pct')}%"
        mj = dev.get("max_jobs")
        running = sum(1 for j in self.jobs.values() if j["state"] in ("running", "publish-unknown") and j.get("device") == name)
        if mj and running >= int(mj):
            return False, f"max_jobs {mj}"
        return True, "ok"

    def device_states(self, c, now=None):
        """Routing snapshot of every configured device for route(): the report plus F3-4 pending_pct = ram_cost_pct
        of jobs already launched on that device inside the settle window whose RAM is not in the reading yet."""
        now = time.time() if now is None else float(now)
        settle = float(c.get("settle_s", 20))
        states = {}
        for name, dev in (c.get("devices") or {}).items():
            rep = self.reports.get(name)
            last = float(self.last_launch.get(name, 0) or 0)
            st = {"online": rep is not None,
                  "worker_alive": bool(rep.get("worker_alive")) if rep else False,
                  "ram": rep.get("ram") if rep else None,
                  "ram_gb": ((rep or {}).get("ram_gb") or (rep or {}).get("total_gb") or dev.get("ram_gb") or 16.0),
                  "disabled": bool(dev.get("disabled")),
                  "running": sum(1 for x in self.jobs.values() if x.get("state") in ("running", "publish-unknown") and x.get("device") == name),
                  "pending_pct": 0.0, "last_launch": last}
            if scar_guard(c, name):
                st.update({k: rep[k] for k in ("busy_app", "unreal_or_blender_running") if rep and k in rep})
            pend = 0.0
            for x in self.jobs.values():
                if x.get("state") in ("running", "publish-unknown") and x.get("device") == name:
                    started = float(x.get("started") or 0)
                    if x["state"] == "publish-unknown" or (started and now - started < settle):
                        pend += ram_cost_pct(x, c)
            st["pending_pct"] = pend
            states[name] = st
        return states

    def _retry_unreal(self, j):
        if j.get("unreal_pending") and self.backfill_unreal(j):
            self.save()

    def route_job(self, c, j, now=None, health=None):
        """F3-4/F3-6/F3-7: routing decision for one job through the shared pure route() function."""
        now = time.time() if now is None else float(now)
        if health is None and c.get("provider_health_enabled", True):
            health = provider_health(c, now)
        self._retry_unreal(j)
        return route(c, j, self.device_states(c, now), now, health=health)

    def pick(self, c, j):
        """-> device name or None (wait/hold). NUC first while it is under its gate; overflow by difficulty
        (hard -> scar, acer; easy -> acer, scar) while the laptop is under 85%; none when every device is full."""
        res = self.route_job(c, j)
        return res.get("device")

    def spread_pick(self, c, j, now=None):
        """B7d: pick this swarm sub-job's provider with provider_spread.choose() over the running pinned
        sub-jobs plus this job last. Running sub-jobs keep their pins (passed as fixed 'provider').
        Returns (pin, spread_result); pin is None when the spread holds (no provider available)."""
        here = str(Path(__file__).resolve().parent)
        if here not in sys.path:
            sys.path.insert(0, here)
        import provider_spread as ps
        now = time.time() if now is None else float(now)
        h = provider_health(c, now) if (c or {}).get("provider_health_enabled", True) else None
        running = [x for x in self.jobs.values()
                   if x.get("state") == "running" and x.get("id") != j.get("id") and x.get("provider_pin")]
        running.sort(key=lambda x: (float(x.get("started") or 0), str(x.get("id"))))
        entries = [{"id": x["id"], "provider": (x.get("provider_pin") or {}).get("provider")} for x in running]
        entries.append({"id": j.get("id") or "job"})
        try:
            av = j.get("provider_avoid") or {}  # B7z: provider that just failed this sub-job, until a time
            res = ps.choose(entries, health=h, now=now,
                            avoid=[av["provider"]] if float(av.get("until") or 0) > now else None,
                            evidence_max_age_s=(c or {}).get("provider_evidence_max_age_s"))
        except Exception as e:
            log(f"PROVIDER-SPREAD-ERR {j.get('id')}: {e!r}")
            return None, {"hold": True, "reason": f"provider spread error: {e}",
                          "line": f"PROVIDER-SPREAD-ERR {j.get('id')}: {e!r}"}
        for provider in res.get("unverified", []):
            log(f"OWNER QUESTION: verify {provider} resolves to {ps.MODEL} before assignment")
        if res.get("line"):
            log(res["line"])
        if res.get("hold") or not res.get("assignments"):
            return None, res
        a = res["assignments"][-1]
        pin = dict(a.get("pin") or {})
        pin.update({"schema": "provider-spread/pin/1", "provider": a.get("provider"), "model": a.get("model"),
                    "job_id": j.get("id"), "assigned_at": now})
        return pin, res

    def provider_failover(self, c, j, err):
        """B7z: a pinned swarm sub-job ended on a provider limit/error -> requeue it without using a retry and make the
        next launch pick another provider. At most 3 times per job: job output can look like a provider error, and
        then the normal counted path must take over. Returns True when the job was requeued here."""
        pin = j.get("provider_pin") or {}
        if not j.get("swarm_parent") or not pin.get("provider") or int(j.get("provider_failovers", 0)) >= 3:
            return False
        try:
            import provider_spread as ps
            now = time.time()
            running = [{"id": x["id"], "provider": x["provider_pin"]["provider"]} for x in self.jobs.values()
                       if x.get("state") == "running" and x.get("id") != j["id"] and x.get("provider_pin")]
            fo = ps.failover(pin["provider"], err, subjob=j["id"], running=running, now=now,
                             health=provider_health(c, now) if c.get("provider_health_enabled", True) else None)
        except Exception as e:
            log(f"PROVIDER-FAILOVER-ERR {j['id']}: {e!r}")
            return False
        if not str(err).strip() or fo["action"] == "none":
            return False
        log(fo["line"])
        j["provider_failovers"] = int(j.get("provider_failovers", 0)) + 1
        self.requeue(c, j, f"provider {pin['provider']} {fo['error_class']}", cls=fo["requeue"]["cls"])
        if fo["action"] == "switch" and j.get("state") == "queued":
            j["provider_avoid"] = {"provider": pin["provider"], "until": now + float(c.get("limit_retry_s", 600))}
            j.pop("retry_not_before", None)  # another provider is free: no need to wait for this one
            j.pop("hold_reason", None)
            self.jstatus(j)
        return True

    # ---- launch / collect ---------------------------------------------------------------------------------
    def swarm_cancel_reason(self, j):
        parent = self.jobs.get(j.get("swarm_parent"), {})
        if (parent.get("swarm") or {}).get("closed"):
            return "swarm parent closed"
        return j.get("cancel_requested")

    def launch(self, c, j, name, route_res=None):
        if j.get("state") == "publish-unknown" or self.swarm_cancel_reason(j):
            return False
        if route_res is None:
            route_res = j.pop("_route_res", None)
        if j.get("difficulty") == "hard" and name in HARD_NEVER_DEVICES:
            # R1-C C4: belt and braces - no path (schedule, review relaunch, manual call) may start a hard job there.
            log(f"ROUTE-FORBIDDEN {j['id']}: hard job refused on {name} (hard jobs never run on the Acer)")
            return False
        if is_unreal_job(j) and name in UNREAL_LAST_RESORT:
            # R1-U belt and braces: the Acer is last resort for an EASY Unreal job only, and only while NUC and Scar
            # are both ineligible (offline / worker down / over RAM gate / max_jobs / avoid).
            if j.get("difficulty") != "easy":
                log(f"ROUTE-FORBIDDEN {j['id']}: unreal job refused on {name} (Acer is last resort for easy Unreal only)")
                return False
            # Always verify at launch time (also closes a stubbed pick() / forced route_res bypass): Acer is only
            # allowed while NUC and Scar are both ineligible right now.
            tnow = time.time()
            sts = self.device_states(c, tnow)
            for other in ("nuc", "scar"):
                ok, why, _ = device_check(c, j, other, sts.get(other), tnow)
                if ok:
                    log(f"ROUTE-FORBIDDEN {j['id']}: unreal easy job refused on {name} while {other} is eligible ({why})")
                    return False
        dev = c["devices"][name]
        if j.get("state") == "dropped" or (SHARED / j["id"] / "DROPPED.md").exists():
            j["state"] = "dropped"
            self.jstatus(j)
            return False
        review_launch = bool(j.get("review_loop_pending"))
        cap = int(c.get("max_attempts", 2))
        old_attempt = int(j.get("attempt", 0))
        old_counted = int(j.get("counted_attempts", 0))
        if not review_launch and old_counted >= cap:
            self.fail_job(c, j, f"max attempts ({cap}) reached")
            return False
        if scar_guard(c, name):
            busy = scar_busy(c, dev, self.reports.get(name))
            if busy is not False:
                if self.reports.get(name) is not None:
                    self.reports[name]["busy_app"] = busy
                return False
        old_key = j.get("key")
        attempt_total = old_attempt + 1
        new_key = f"{j['id']}__a{attempt_total}"
        # B7d: swarm sub-jobs get a provider pin from provider_spread.choose() before the brief is pushed.
        pin = None
        if j.get("swarm_parent"):
            if not c.get("provider_pin_enabled", True):
                j["hold_reason"] = "swarm requires verified provider pins"
                log(f"OWNER QUESTION: {j['hold_reason']} for {j['id']}")
                self.jstatus(j)
                return False
            pin, sp = self.spread_pick(c, j)
            if pin is None:
                why = "provider spread hold: " + str(sp.get("reason") or "no provider available")
                if j.get("hold_reason") != why:
                    j["hold_reason"] = why
                    j["hold_class"] = "limit"
                    if not sp.get("line"):
                        log(f"PROVIDER-SPREAD HOLD {j['id']}: {why}")
                    self.jstatus(j)
                return False
        if old_key and j.get("state") != "running" and old_key != new_key:
            # Retry replaces: kill any still-live previous attempt and mark it superseded in status.json.
            try:
                old_j = dict(j); old_j["key"] = old_key
                pid = self.live_pid(old_j)
                if pid:
                    kill_pid(c.get("devices", {}).get(j.get("device"), {}), pid)
            except Exception as e:
                log(f"SUPERSEDE-KILL-ERR {j['id']}: {e!r}")
            self.mark_attempt(j, old_key, "superseded", {"reason": "replaced by new attempt", "ended": time.time()})
            j["history"].append({"t": time.time(), "event": "superseded", "key": old_key, "why": "replaced by new attempt"})
            self.jstatus(j)
        if pin is not None and not push_pin(name, dev, new_key, pin):
            self.reports.pop(name, None)
            return False
        if j.get("swarm_role") in ("subjob", "reassemble"):
            # B7y: explicit absolute shared output/input paths in the brief + the child's output sidecar for the worker.
            try:
                si = swarm_io_mod()
                # B7g: accepted inputs are re-verified (and restored from the accepted snapshot when a delayed sync
                # changed them) before anything is consumed; the receipts also go to the worker in the sidecar.
                ok_in, why_in, inputs = si.verify_inputs(SHARED, self.jobs, j, vault=accepted_vault(), log=log)
                if not ok_in:
                    self.hold_inputs(j, why_in)
                    return False
                si.ensure_brief_paths(SHARED, self.jobs, j)
                if not dev.get("local"):
                    # Every device has its own disk: copy the inputs to the device the router chose.
                    if scar_guard(c, name) and scar_busy(c, dev, self.reports.get(name)) is not False:
                        return False
                    transport = RealTransport()
                    if scar_guard(c, name):
                        transport.allow_push = lambda: scar_busy(c, dev, self.reports.get(name)) is False
                    ok_in, why_in = si.push_inputs(SHARED, self.jobs, j, dev, transport, _local_manifest,
                                                   lambda n: transfer_timeout(n, c))
                    if not ok_in:
                        log(f"SWARM-INPUT-PUSH-FAIL {j['id']} -> {name}: {why_in} - not started")
                        self.reports.pop(name, None)
                        return False
                    # The pushed copy must be the accepted tree: no drift (and no restore) while it was uploaded.
                    ok_in, why_in, inputs = si.verify_inputs(SHARED, self.jobs, j, vault=None, log=log)
                    if not ok_in:
                        self.hold_inputs(j, why_in)
                        return False
                # Input transfer can take minutes. Recheck before staging sidecars or the brief.
                if scar_guard(c, name) and scar_busy(c, dev, self.reports.get(name)) is not False:
                    return False
                if not push_swarm_child(name, dev, new_key, si.child_meta(j, SHARED, inputs)):
                    self.reports.pop(name, None)
                    return False
            except Exception as e:
                log(f"SWARM-IO-ERR {j['id']}: {e!r} - not started")
                return False  # never start a swarm job without its shared paths / output sidecar
        stage = None
        if not dev.get("local") or name == "scar":
            stage = uuid.uuid4().hex + ".tmp"
            j["publication"] = dict(stage=stage, previous={k: j[k] for k in ("state", "device", "key") if k in j})
            j.update(state="publish-unknown", device=name, key=new_key)
            j["pending_provider_pin"] = pin
            self.save()
            dev = dict(dev, _brief_stage=stage)
        published = push_brief(name, dev, new_key, SHARED / j["id"] / "brief.md", c)
        if published is None:
            self.jstatus(j)
            log(f"HOLD {new_key} on {name}: publication unknown")
            return False
        if not published:
            if stage:
                self.release_publication(j)
            self.reports.pop(name, None)
            return False
        return self.commit_launch(c, j, name, new_key, route_res, pin)

    def hold_inputs(self, j, why):
        """B7g: a swarm job whose accepted inputs cannot be verified stays queued (fail closed, retried next tick)."""
        why = "swarm input hold: " + str(why)
        if j.get("hold_reason") != why:
            j["hold_reason"] = why
            j["hold_class"] = "inputs"
            log(f"SWARM-INPUT-HOLD {j['id']}: {why} - not started")
            self.jstatus(j)

    def cancel_publication(self, j, reason):
        j.pop("publication", None)
        j.pop("pending_provider_pin", None)
        j.update(state="cancelled", reason=reason, ended=time.time())
        j.setdefault("history", []).append(dict(t=j["ended"], event="cancelled", reason=reason))
        self.save()
        self.jstatus(j)

    def release_publication(self, j):
        previous = j.pop("publication")["previous"]
        j.pop("pending_provider_pin", None)
        j.pop("key")
        j.pop("device")
        j.update(previous)
        self.save()
        self.jstatus(j)

    def commit_launch(self, c, j, name, new_key, route_res=None, pin=None):
        j.pop("publication", None)
        j.pop("pending_provider_pin", None)
        attempt_total = int(j.get("attempt", 0)) + 1
        old_counted = int(j.get("counted_attempts", 0))
        review_launch = bool(j.get("review_loop_pending"))
        j["attempt"] = attempt_total
        if review_launch:
            j["review_loop_pending"] = False
        else:
            j["counted_attempts"] = old_counted + 1
        j["_counted_this_attempt"] = not review_launch
        key = new_key
        j.update({"state": "running", "device": name, "key": key, "started": time.time(), "last_progress": time.time()})
        if pin is not None:
            j["provider_pin"] = pin
            j["provider"] = pin.get("provider")
            log(f"PROVIDER-PIN {j['id']} key={key}: {pin.get('provider')} "
                f"(--provider {pin.get('cli_provider')} -m {pin.get('cli_model')})")
        else:
            j.pop("provider_pin", None)
            j.pop("provider", None)
        for k in ("stalled", "stall_flagged", "stall_flag_act", "hold_reason", "hold_class", "retry_not_before", "avoid"):
            j.pop(k, None)
        self.mark_attempt(j, key, "running", {"attempt": j["attempt"], "device": name, "started": time.time()})
        j["history"].append({"t": time.time(), "event": "start", "device": name, "key": key,
                             "ram": (self.reports.get(name) or {}).get("ram"),
                             "counted_attempt": j.get("counted_attempts"), "review_loop": review_launch})
        self.last_launch[name] = time.time()
        self.jstatus(j); self.save()
        # ROUTE line immediately before every START (F3-7). schedule() passes the decision it just made (job key
        # _route_res); a direct launch() call (tests, manual) computes it here so the guarantee holds either way.
        if route_res is None:
            # forced launch (review relaunch or manual call): log the device status as it is right now
            try:
                tnow = time.time()
                route_res = {"device": name, "type": job_type(j, c), "prio": job_priority(j), "reason": "forced",
                             "parts": _parts(c, j, self.device_states(c, tnow), tnow)}
            except Exception:
                route_res = {"device": name, "type": job_type(j, c), "prio": job_priority(j), "reason": "forced",
                             "parts": []}
        route_res = dict(route_res)
        route_res["device"] = name
        log(route_line(j, route_res))
        log(f"START {j['id']} on {name} (key {key}, difficulty {j['difficulty']}, RAM {(self.reports.get(name) or {}).get('ram')}%, "
            f"counted_attempt={j.get('counted_attempts')}, review_loop={review_launch})")
        slack(c, f"[device-router] START {j['title']} on {name.upper()} ({j['difficulty']}, attempt {j.get('counted_attempts')})", j)
        return True

    def requeue(self, c, j, why, cls=None):
        """Requeue/fail a job after an attempt. F3-7 retry classes:
          limit   -> provider limited / 429: wait limit_retry_s, retry later, never counts against max_attempts
          infra   -> worker died / ssh failed / crash with no output / stalled / timeout / offline: requeue and avoid
                     the device that failed it for infra_avoid_s, so it retries on another eligible device
          quality -> gate fail: owned by review()'s fix loop (if it ever arrives here it uses the legacy counted path)"""
        cls = cls or classify_failure(why)
        j["retry_class"] = cls
        if PAUSED.exists():
            self.pause_job(c, j, why)
            return
        if j.get("state") == "dropped" or (SHARED / j["id"] / "DROPPED.md").exists():
            j["state"] = "dropped"
            j["reason"] = why
            j["ended"] = time.time()
            self.jstatus(j)
            return
        if cls == "limit":
            # Wait and retry later: refund the attempt counter so a provider limit never uses up max_attempts.
            if j.pop("_counted_this_attempt", False) and int(j.get("counted_attempts", 0)) > 0:
                j["counted_attempts"] = int(j.get("counted_attempts", 0)) - 1
            wait_s = float(c.get("limit_retry_s", 600))
            j["retry_not_before"] = time.time() + wait_s
            j["state"] = "queued"
            j["review_loop_pending"] = False
            j["hold_reason"] = "provider limited: wait and retry later"
            j["history"].append({"t": time.time(), "event": "requeue", "class": "limit", "why": why,
                                 "device": j.get("device"), "retry_not_before": j["retry_not_before"]})
            log(f"REQUEUE {j['id']} class=limit ({why}) not counted, retry after {_fmt_ts(j['retry_not_before'])} "
                f"counted_attempts={int(j.get('counted_attempts', 0))}/{int(c.get('max_attempts', 2))}")
            self.jstatus(j)
            return
        j["retries"] = int(j.get("retries", 0)) + 1
        if cls == "infra" and j.get("device"):
            av = j.setdefault("avoid", {})
            av[j["device"]] = time.time() + float(c.get("infra_avoid_s", 60))
        j["history"].append({"t": time.time(), "event": "requeue", "class": cls, "why": why, "device": j.get("device")})
        cap = int(c.get("max_attempts", 2))
        counted = int(j.get("counted_attempts", 0))
        if counted >= cap:
            j["state"] = "failed"
            j["reason"] = why
            j["ended"] = time.time()
            j["history"].append({"t": time.time(), "event": "failed", "why": why, "device": j.get("device")})
            log(f"FAILED {j['id']} class={cls} ({why}), max attempts ({cap}) reached")
            notify_thread(c, f"[device-router] FAILED {j['title']} on {str(j.get('device')).upper()}: {why} (max {cap} attempts reached)", j)
        else:
            j["state"] = "queued"
            j["review_loop_pending"] = False
            av_note = f" avoid={j.get('avoid')}" if cls == "infra" else ""
            log(f"REQUEUE {j['id']} class={cls} ({why}) retry {j['retries']} counted_attempts={counted}/{cap}{av_note}")
        self.jstatus(j)

    def collect(self, c):
        for j in list(self.jobs.values()):
            if j["state"] == "publish-unknown":
                rep = self.reports.get(j["device"]) or {}
                key = j["key"]
                cancel = self.swarm_cancel_reason(j)
                if cancel and key in rep.get("jobs", {}):
                    status = rep["jobs"][key]
                    if status.get("state") == "running":
                        dev = c["devices"][j["device"]]
                        if not status.get("pid") or not kill_pid(dev, status["pid"]):
                            continue
                    elif status.get("state") not in ("done", "failed", "cancelled", "lost"):
                        continue
                    self.cancel_publication(j, cancel)
                    continue
                # Absence can mean pickup between the inbox and state snapshots.
                if not cancel and (key in rep.get("pending", []) or key in rep.get("jobs", {})):
                    self.commit_launch(c, j, j["device"], key, pin=j.get("pending_provider_pin", None))
                elif rep and j.get("publication"):
                    name = j["device"]
                    dev = c["devices"][name]
                    if fence_stage(name, dev, j["publication"]["stage"], key, cancel_pending=bool(cancel)):
                        fresh = report(name, dev)
                        if (fresh and isinstance(fresh.get("jobs"), dict)
                                and isinstance(fresh.get("pending"), list)
                                and key not in fresh["jobs"] and key not in fresh["pending"]):
                            if cancel:
                                self.cancel_publication(j, cancel)
                            else:
                                self.release_publication(j)
                continue
            if j["state"] != "running":
                continue
            name = j["device"]; dev = c["devices"].get(name, {})
            rep = self.reports.get(name)
            if rep is None:
                if PAUSED.exists():
                    continue
                since = self.down_since.get(name, time.time())
                if time.time() - since > c["offline_requeue_s"]:
                    self.requeue(c, j, f"{name} offline")
                continue
            js = rep["jobs"].get(j["key"])
            if js is None:
                if PAUSED.exists():
                    continue
                if j["key"] in rep.get("pending", []):
                    continue
                if time.time() - j["started"] > 120:
                    self.requeue(c, j, "job vanished on worker")
                continue
            if name == "scar" and js.get("started"):
                # Waiting in the inbox for a protected app to exit consumes no runtime.
                j["started"] = float(js["started"])
            st = js.get("state")
            if st == "running":
                if PAUSED.exists():
                    continue  # paused: let the job reach its checkpoint; no stall/timeout kill
                now = time.time()
                act = float(js.get("last_activity") or 0)
                if dev.get("local"):
                    try:
                        act = max(act, job_liveness(j["key"], j["id"], HERMES_HOME))
                    except Exception:
                        pass
                last_cw = float(js.get("last_child_write") or 0)
                if last_cw > 0:
                    act = max(act, last_cw)
                writer_recent = bool(js.get("child_writing")) or (last_cw > 0 and now - last_cw < 120)
                if writer_recent:
                    act = max(act, now)  # live child process writing files: never flag/kill as stalled
                act = max(act, float(j.get("started") or 0))
                idle = max(0.0, now - act)
                test_stall = j.get("stall_sec")
                if test_stall:
                    flag_s = float(test_stall)
                    kill_s = float(j.get("stall_kill_sec") or (flag_s * 2))
                else:
                    flag_s = float(c.get("stall_flag_min", 45)) * 60
                    kill_s = float(c.get("stall_kill_min", 90)) * 60
                # 45 min: flag only, keep running. 90 min: kill + requeue, unless a child is writing files.
                if idle > flag_s:
                    if not j.get("stall_flagged") or j.get("stall_flag_act") != act:
                        j["stall_flagged"] = True
                        j["stall_flag_act"] = act
                        j["history"].append({"t": now, "event": "stall-flag", "device": name, "key": j["key"],
                                             "idle_s": int(idle), "threshold_s": int(flag_s)})
                        log(f"STALL-FLAG {j['id']} on {name} key={j['key']} idle={int(idle)}s > {int(flag_s)}s (still running, kill at {int(kill_s)}s)")
                        notify_thread(c, f"[device-router] STALL-FLAG {j['title']} on {name.upper()}: no activity for "
                                          f"{max(1, int(round(idle / 60)))} min - still running, will kill after "
                                          f"{max(1, int(round(kill_s / 60)))} min", j)
                        self.jstatus(j)
                elif j.get("stall_flagged"):
                    j.pop("stall_flagged", None)
                    j.pop("stall_flag_act", None)
                if idle > kill_s:
                    if writer_recent:
                        log(f"STALL-KILL-SKIP {j['id']} on {name} key={j['key']} pid={js.get('pid')}: live child process writing files")
                        continue
                    pid = js.get("pid")
                    kill_pid(dev, pid)
                    j["state"] = "stalled"
                    j["stalled"] = True
                    j["stall_count"] = int(j.get("stall_count", 0)) + 1
                    j["stalled_at"] = now
                    j["history"].append({"t": now, "event": "stalled", "device": name, "key": j["key"], "pid": pid,
                                         "why": f"no activity in job/jobs-local/out/session for {int(idle)}s (kill threshold {int(kill_s)}s)"})
                    self.mark_attempt(j, j["key"], "stalled", {"reason": f"no activity for {int(idle)}s",
                                                               "ended": now})
                    log(f"STALLED {j['id']} on {name} pid={pid} key={j['key']} idle={int(idle)}s > {int(kill_s)}s - killing and requeuing")
                    notify_thread(c, f"[device-router] STALLED {j['title']} on {name.upper()}: no activity for "
                                      f"{max(1, int(round(idle / 60)))} min - killed, requeueing", j)
                    self.jstatus(j)
                    self.requeue(c, j, f"stalled (no activity for {max(1, int(round(idle / 60)))} min)")
                    continue
                if now - j["started"] > c["job_timeout_min"] * 60:
                    kill_pid(dev, js.get("pid"))
                    self.requeue(c, j, "timeout")
                elif now - j.get("last_progress", 0) > c["slack"].get("progress_min", 10) * 60:
                    j["last_progress"] = now
                    mins = int((now - j["started"]) / 60)
                    slack(c, f"[device-router] still running {j['title']} on {name.upper()} ({mins} min)", j)
                continue
            dest = SHARED / j["id"]
            # Legacy workers can still serve read-only results. Probe swarm transfers directly.
            if scar_guard(c, name) and (busy_reason(rep) or (j.get("swarm_role") and
                    scar_busy(c, dev, rep) is not False)):
                continue
            remote_plan = js.get("outcome") == "swarm-planned" and not dev.get("local")
            # A planner hands off only the plan and its digest. Generic result copying
            # would expose the jobs-local copy before verification.
            deliv = None if remote_plan else pull_results(name, dev, j["key"], dest, c=c)
            out = (dest / "output.txt").read_text(encoding="utf-8", errors="replace").strip() if (dest / "output.txt").exists() else ""
            if PAUSED.exists():
                self.pause_job(c, j, f"hustle paused; worker state={st} exit={js.get('exit')}")
                continue
            if isinstance(deliv, dict) and not deliv.get("ok", True):
                # R1-C C1: a partial/unverified result copy is NEVER delivered: flag, requeue infra, try again later.
                why = "result delivery incomplete: " + (", ".join(str(x) for x in (deliv.get("incomplete") or [])) or "unknown")
                log(f"DELIVERY-INCOMPLETE {j['id']} on {name} key={j['key']} ({why}) - job NOT marked done, requeue class=infra")
                j["history"].append({"t": time.time(), "event": "delivery-incomplete", "device": name, "key": j["key"],
                                     "incomplete": deliv.get("incomplete"), "retries": deliv.get("retries")})
                self.requeue(c, j, why, cls="infra")
                continue
            # DONE/CANCEL/TIMEOUT/CRASH: results are pulled - kill the job's whole process tree (no orphan children).
            if js.get("pid") and j.get("_tree_cleaned_key") != j["key"]:
                try:
                    cleanup_job_tree(dev, js.get("pid"), j["key"])
                    j["_tree_cleaned_key"] = j["key"]
                except Exception as e:
                    log(f"TREE-CLEAN-ERR {j['key']}: {e!r}")
            try:
                si = swarm_io_mod()
            except Exception:
                si = None
            if remote_plan:
                try:
                    if scar_guard(c, name) and scar_busy(c, dev, rep) is not False:
                        continue
                    if not si.pull_plan(dest / "swarm.json", dev, RealTransport(), js.get("plan_digest"),
                                        lambda n: transfer_timeout(n, c)):
                        log(f"HOLD {j['key']}: waiting for verified swarm.json")
                        continue
                except Exception as exc:
                    log(f"HOLD {j['key']}: swarm.json transfer failed {exc!r}")
                    continue
                j["verified_plan_digest"] = js["plan_digest"]
            planned = (si and c.get("swarm_enabled", True) and not j.get("swarm_role")
                       and not j.get("swarm_checked") and (remote_plan or
                       (dev.get("local") and si.has_shared_plan(SHARED, j["id"]))))
            if not si and j.get("swarm_role") == "subjob":
                log(f"HOLD {j['key']}: output verification unavailable")
                continue
            if si and j.get("swarm_role") == "subjob" and st == "done":
                # B7y item 2: one absolute shared output folder per child; a child passes only when EVERY declared
                # output exists there (collected from its device's work dir / delivered job folder).
                if not dev.get("local"):
                    if scar_guard(c, name) and scar_busy(c, dev, rep) is not False:
                        continue
                    try:
                        pr = si.pull_child_outputs(SHARED, j, dev, RealTransport(), _local_manifest,
                                                   lambda n: transfer_timeout(n, c),
                                                   retries=int(c.get("transfer_retries", TRANSFER_RETRIES)), log=log,
                                                   receipt=js.get("output_receipt"))
                    except Exception as exc:
                        pr = {"ok": False, "why": f"transfer error {exc!r}"}
                    if not pr["ok"]:
                        why = f"result delivery incomplete: swarm outputs from {name}: {pr['why']}"
                        log(f"DELIVERY-INCOMPLETE {j['id']} on {name} key={j['key']} ({why}) - requeue class=infra")
                        j["history"].append({"t": time.time(), "event": "delivery-incomplete", "device": name,
                                             "key": j["key"], "incomplete": ["swarm outputs"]})
                        self.requeue(c, j, why, cls="infra")
                        continue
                # B7g: hashing / copying / promotion / snapshotting can hit a vanished or locked file (Syncthing,
                # antivirus, a Windows sharing violation). That fails closed for THIS child only: it is not accepted,
                # the loop keeps going for every other job, and the collection is retried on the next tick; after
                # transfer_retries+1 failed ticks the child is requeued as an infrastructure retry.
                try:
                    oinfo = si.collect_child_outputs(SHARED, JOBS_LOCAL if dev.get("local") else None, j,
                                                     js.get("output_receipt"))
                    # An output the worker could not deliver from this attempt never passes on an older attempt's copy.
                    oinfo["missing"] += [o for o in (js.get("swarm_outputs_missing") or [])
                                         if o not in oinfo["missing"]]
                    if oinfo.get("missing"):
                        oinfo.pop("receipt", None)  # only an accepted attempt's tree is ever protected / consumed
                    else:
                        si.preserve_accepted(SHARED, j, oinfo, accepted_vault())
                except Exception as exc:
                    n = int(j.get("collect_errors") or 0) + 1
                    limit = int(c.get("transfer_retries", TRANSFER_RETRIES)) + 1
                    why = f"swarm output verification failed on {name}: {exc!r}"
                    if n <= limit:
                        j["collect_errors"] = n
                        log(f"SWARM-COLLECT-HOLD {j['id']} key={j['key']} ({why}) - retry {n}/{limit} next tick")
                        continue
                    j.pop("collect_errors", None)
                    log(f"SWARM-COLLECT-FAIL {j['id']} key={j['key']} ({why}) - requeue class=infra")
                    j["history"].append({"t": time.time(), "event": "delivery-incomplete", "device": name,
                                         "key": j["key"], "incomplete": ["swarm outputs"], "why": why})
                    self.requeue(c, j, "result delivery incomplete: " + why, cls="infra")
                    continue
                j.pop("collect_errors", None)
                j["swarm_outputs"] = oinfo
                if oinfo.get("missing"):
                    why = ("declared outputs missing in shared folder " + oinfo["out_dir"] + ": "
                           + ", ".join(oinfo["missing"]))
                    j["history"].append({"t": time.time(), "event": "swarm-outputs-missing", "device": name,
                                         "key": j["key"], "out_dir": oinfo["out_dir"], "missing": oinfo["missing"]})
                    log(f"SWARM-OUTPUTS-MISSING {j['id']} on {name} key={j['key']}: {why} - child NOT passed, requeue class=quality")
                    self.mark_attempt(j, j["key"], "failed", {"exit": js.get("exit"), "ended": time.time(), "reason": why})
                    self.requeue(c, j, why, cls="quality")
                    continue
                log(f"SWARM-OUTPUTS-OK {j['id']} on {name}: {len(oinfo.get('found') or [])} declared output(s) in {oinfo['out_dir']}")
            if planned:
                # B7y item 1: explicit planning phase - a parent that wrote swarm.json never completes as a single
                # job, even if it also wrote a passing done.json. No gate, no retry used; swarm.tick validates + fans out.
                j.update({"ended": time.time(), "exit": js.get("exit")})
                j["outcome"] = "swarm-planned"
                j["swarm_planned"] = True
                if j.pop("_counted_this_attempt", False) and int(j.get("counted_attempts", 0)) > 0:
                    j["counted_attempts"] = int(j["counted_attempts"]) - 1  # planning never uses up an attempt
                j["swarm_plan_path"] = str(SHARED / j["id"] / "swarm.json")
                j["history"].append({"t": time.time(), "event": "swarm-planned", "device": name, "key": j["key"],
                                     "plan": j["swarm_plan_path"]})
                self.mark_attempt(j, j["key"], "done" if st == "done" else "failed",
                                  {"ended": time.time(), "outcome": "swarm-planned", "exit": js.get("exit")})
                j["state"] = "needs-review"
                log(f"SWARM-PLANNED {j['id']} on {name} key={j['key']}: plan at {j['swarm_plan_path']} -> needs-review "
                    "(no gate, no retry used; swarm.tick validates + fans out)")
                self.jstatus(j)
            elif st == "done" and out:
                j.update({"ended": time.time(), "exit": js.get("exit")})
                j["history"].append({"t": time.time(), "event": "done", "device": name})
                self.mark_attempt(j, j["key"], "done", {"ended": time.time()})
                # A2: the done.json gate is mandatory for every deliverable job; "review: no" never bypasses it.
                j["state"] = "needs-review"
                log(f"DONE {j['id']} on {name} in {int(j['ended'] - j['started'])}s -> needs-review (done.json gate)")
                slack(c, f"[device-router] DONE {j['title']} on {name.upper()} in {int((j['ended'] - j['started']) / 60)} min"
                         f" - waiting for Hermes self-review (done.json gate)\nResult: C:\\AI\\shared\\jobs\\{j['id']}", j)
                self.jstatus(j)
            else:
                self.mark_attempt(j, j["key"], "failed", {"exit": js.get("exit"), "ended": time.time()})
                why = f"{st} exit={js.get('exit')}" + ("" if out else " (no output)")
                errf = dest / "err.log"
                errt = errf.read_text(encoding="utf-8", errors="replace")[-2000:] if errf.is_file() else ""
                if self.provider_failover(c, j, (errt + "\n" + out[-2000:]).strip()):
                    continue
                self.requeue(c, j, why, cls=classify_failure(why, out))

    # ---- Opus review gate ---------------------------------------------------------------------------------
    @staticmethod
    def is_prototype(j, d):
        st = str(j.get("stage", "")).lower()
        if not st:
            try:
                for line in (d / "brief.md").read_text(encoding="utf-8", errors="replace").splitlines()[:12]:
                    m = re.match(r"^\s*stage\s*:\s*(\S+)", line, re.I)
                    if m:
                        st = m.group(1).lower()
                        break
            except Exception:
                pass
        if st.startswith("prototype") or st in ("1", "stage-1", "stage1"):
            return True
        hay = " ".join(str(x or "") for x in (j.get("id"), j.get("title"), j.get("name"), getattr(d, "name", ""))).lower()
        return "proto" in hay

    @staticmethod
    def external_review(d):
        """Box Opus reviewer (until Claude Code is logged in on the NUC) drops review-external.md with a SCORE line."""
        p = d / "review-external.md"
        if not p.exists():
            return None
        try:
            txt = p.read_text(encoding="utf-8", errors="replace")
        except Exception:
            return None
        return txt if re.search(r"SCORE:\s*\d+", txt) else None

    def drop_job(self, c, j, d, kind, reason, notice=None):
        """Write DROPPED.md in the job folder, mark status dropped, cancel siblings, never requeue."""
        d = Path(d)
        try:
            (d / "DROPPED.md").write_text(
                f"# DROPPED\n\n- job: {j['id']}\n- title: {j.get('title', '')}\n- kind: {kind}\n"
                f"- reason: {reason}\n- at: {time.strftime('%Y-%m-%d %H:%M:%S')}\n", encoding="utf-8")
        except Exception as e:
            log(f"DROP-MD-ERR {j['id']}: {e!r}")
        slug = j.get("game") or derive_game_slug(j.get("title", ""), j.get("id", ""))
        try:
            write_drop_marker(slug, kind, reason, j["id"])
            n_cancelled = self.cancel_game(c, slug, reason, exclude_id=j["id"], notify=False)
            if n_cancelled:
                log(f"{kind.upper()} {slug}: cancelled {n_cancelled} queued/running job(s)")
        except Exception as e:
            log(f"DROP-CANCEL-ERR {slug}: {e!r}")
        j["state"] = "dropped"
        j["reason"] = reason
        j["ended"] = time.time()
        j["history"].append({"t": time.time(), "event": "dropped", "kind": kind, "reason": reason, "job": j["id"]})
        log(f"DROPPED {j['id']} kind={kind} ({reason})")
        notify_thread(c, notice or f"[device-router] DROPPED {j.get('title')}: {reason}", j)
        self.jstatus(j)
        self.save()

    def apply_review(self, c, rc_cfg, j, d, reviewer, out):
        score = int(re.findall(r"SCORE:\s*(\d+)", out)[-1])
        (d / "review.md").write_text(f"Reviewer: {reviewer}\n\n{out}", encoding="utf-8")
        j["history"].append({"t": time.time(), "event": "review", "reviewer": reviewer, "score": score})
        j["review_score"] = score
        j.pop("review_note", None)
        proto = self.is_prototype(j, d)
        pass_score = 7 if proto else int(rc_cfg.get("pass_score", 8))
        max_loops = 0 if proto else int(rc_cfg.get("max_loops", 2))
        if score >= pass_score:
            j["state"] = "ready-for-qa"
            slack(c, f"[device-router] REVIEW PASS {j['title']}: {reviewer} {score}/10 - ready for Retard QA", j)
            log(f"REVIEW {j['id']} by {reviewer}: {score}/10 -> ready-for-qa" + (" (prototype gate 7)" if proto else ""))
            self.jstatus(j)
            return
        if proto:
            reason = f"{reviewer} {score}/10 (needs 7)"
            self.drop_job(c, j, d, "dropped", reason,
                          f"[device-router] PROTOTYPE DROPPED {j['title']}: {reviewer} {score}/10 (needs 7) - concept dropped, no fix loop")
            return
        if int(j.get("review_loops", 0)) < max_loops:
            j["review_loops"] = int(j.get("review_loops", 0)) + 1
            j["review_loop_pending"] = True
            b = d / "brief.md"
            b.write_text(b.read_text(encoding="utf-8") + f"\n\n## Review loop {j['review_loops']} ({reviewer} scored {score}/10). "
                         "Fix everything in these notes, then rewrite result.md:\n\n" + out, encoding="utf-8")
            j["state"] = "queued"
            slack(c, f"[device-router] REVIEW {score}/10 {j['title']} - sent back to Hermes with {reviewer} notes (loop {j['review_loops']})", j)
            log(f"REVIEW {j['id']} by {reviewer}: {score}/10 -> queued (fix loop {j['review_loops']}, not counted toward max_attempts)")
            self.jstatus(j)
            return
        reason = f"{reviewer} {score}/10 after {j['review_loops']} fix loops"
        self.drop_job(c, j, d, "parked", reason,
                      f"[device-router] REVIEW FAIL {j['title']}: {score}/10 after {j['review_loops']} fix loops - parked, needs Retard")

    def self_review(self, d):
        """Score/loops for status.json: prefers done.json self_score/loops, else parses result.md.
        Kept for backwards compatibility; the gate (gate_check/gate_job) is what decides review pass."""
        rep = read_self_report(d)
        return rep["score"], rep["loops"], rep["note"]

    def record_gate(self, j, res):
        """Copy the gate result into status.json fields so status.json and result.md always agree."""
        j["self_score"] = res.get("self_score")
        j["self_loops"] = res.get("self_loops")
        j["gate_pass"] = bool(res.get("pass"))
        j["gate_missing"] = list(res.get("missing") or [])
        j["score_source"] = res.get("score_source")
        j.pop("review_note", None)

    def review(self, c):
        """Self-review gate: contract section 'Gate'. Pass (-> ready-for-qa) only when gate_check finds no missing item.
        Legacy jobs (queued before gate_since): a PASS goes to ready-for-qa like any other job (proof is proof);
        a FAIL writes gate.json + status.json only, state needs-retard, never appends to brief.md and never
        requeues. All other jobs: Fail -> missing list appended to brief.md (fix loop, up to review.max_loops),
        then parked. If only done.json is missing and result.md already passes, the fix loop asks only for the
        missing proof (no rebuild)."""
        # B7y item 1: a parent with an unused swarm.json never completes as a single job: skip the done.json gate,
        # use no retry; queue it so swarm.tick validates + fans out before schedule can relaunch it as one job.
        for j in [x for x in self.jobs.values() if x["state"] == "needs-review"]:
            if not c.get("swarm_enabled", True) or j.get("swarm_role") or j.get("swarm_checked"):
                continue
            d = SHARED / j["id"]
            if j.get("verified_plan_digest"):
                try:
                    valid = swarm_io_mod().fingerprint(d / "swarm.json") == j["verified_plan_digest"]
                except OSError:
                    valid = False
                if not valid:
                    j["state"] = "running"  # repeat verified transfer from the same attempt
                    self.jstatus(j)
                    continue
            if not (d / "swarm.json").is_file():
                continue
            j["state"] = "queued"
            j["swarm_planned"] = True
            j["outcome"] = "swarm-planned"
            j["swarm_plan_path"] = str(d / "swarm.json")
            j["history"].append({"t": time.time(), "event": "swarm-planned-review", "plan": j["swarm_plan_path"]})
            log(f"SWARM-PLANNED {j['id']}: plan present -> queued for validate + fan-out (gate skipped, no retry used)")
            self.jstatus(j)
        rc_cfg = c.get("review") or {}
        if not rc_cfg.get("enabled"):
            return
        pass_score = float(rc_cfg.get("pass_score", 9))
        min_loops = int(rc_cfg.get("min_loops", 5))
        max_loops = int(rc_cfg.get("max_loops", 2))
        for j in [x for x in self.jobs.values() if x["state"] == "needs-review"]:
            d = SHARED / j["id"]
            try:
                res = gate_job(d, rc_cfg, job_id=j["id"])
            except Exception as e:
                log(f"GATE-ERR {j['id']}: {e!r}")
                continue
            self.record_gate(j, res)
            missing = list(res.get("missing") or [])
            if is_legacy_job(j, getattr(self, "gate_since", None)) and not res.get("pass"):
                # Queued before the gate existed and gate FAILED: informational only. No brief append, no fix loop,
                # never relaunch. A legacy job whose gate PASSES falls through to the normal ready-for-qa path.
                j["state"] = "needs-retard"
                j["reason"] = "legacy job (queued before the done.json gate): gate run for information only, not relaunched"
                j["gate_mode"] = "legacy-informational"
                j["history"].append({"t": time.time(), "event": "gate-legacy", "gate_pass": bool(res.get("pass")),
                                     "missing": missing})
                log(f"GATE LEGACY {j['id']}: informational only -> needs-retard (pass={bool(res.get('pass'))}, "
                    f"self_score={res.get('self_score')}, loops={res.get('self_loops')}, "
                    f"missing={'; '.join(missing) or 'none'})")
                self.jstatus(j)
                continue
            if res.get("pass"):
                score = res.get("self_score"); loops = res.get("self_loops")
                try:
                    (d / "review.md").write_text(
                        f"Reviewer: hermes-self (DeepSeek self-score; done.json gate)\n\nGate: PASS\n"
                        f"Self-score: {score:g}/10\nLoops: {loops}\n"
                        f"Score source: {res.get('score_source')}\n"
                        f"Pass rule: done.json hermes-done/1, self_score >= {pass_score:g}, loops >= {min_loops}, ledger_ok, "
                        f"processes_stopped, result.md agrees, game files/qa present.\n", encoding="utf-8")
                except Exception as e:
                    log(f"REVIEW-MD-ERR {j['id']}: {e!r}")
                j["history"].append({"t": time.time(), "event": "review", "reviewer": "hermes-self", "score": score,
                                     "loops": loops, "gate": "pass"})
                j["review_score"] = score
                j["state"] = "ready-for-qa"
                slack(c, f"[device-router] GATE PASS {j['title']}: self-score {score:g}/10, {loops} loops - ready for Retard QA", j)
                log(f"GATE PASS {j['id']}: {score:g}/10 loops={loops} ({res.get('score_source')}) -> ready-for-qa")
                self.jstatus(j)
                continue
            why = "gate failed: " + "; ".join(missing)
            j["retry_class"] = "quality"
            j["history"].append({"t": time.time(), "event": "gate-fail", "class": "quality", "missing": missing})
            log(f"GATE FAIL {j['id']} class=quality: " + "; ".join(missing))
            if int(j.get("review_loops", 0)) < max_loops:
                j["review_loops"] = int(j.get("review_loops", 0)) + 1
                j["review_loop_pending"] = True
                proof_only = proof_only_fix(res, pass_score, min_loops)
                j["gate_fix_mode"] = "proof-only" if proof_only else "full"
                b = d / "brief.md"
                stamp = time.strftime("%Y-%m-%d %H:%M")
                if proof_only:
                    head = (f"\n\n## Gate fix loop {j['review_loops']} ({stamp}): done.json gate FAILED "
                            f"({len(missing)} missing). result.md already scores {float(res['self_score']):g}/10 "
                            f"with {int(res['self_loops'])} loops: do not rebuild; only produce the missing proof. "
                            f"Do not rerun the build or redo the work. Only create/fix the missing proof files "
                            f"(plus result.md/done.json agreement), then stop:\n\n")
                else:
                    head = (f"\n\n## Gate fix loop {j['review_loops']} ({stamp}): done.json gate FAILED "
                            f"({len(missing)} missing). Fix every item, then rewrite result.md and done.json:\n\n")
                try:
                    with open(b, "a", encoding="utf-8") as f:
                        f.write(head + "".join(f"- [ ] {m}\n" for m in missing))
                except Exception as e:
                    log(f"GATE-BRIEF-ERR {j['id']}: {e!r}")
                j["state"] = "queued"
                slack(c, f"[device-router] GATE FAIL {j['title']}: {len(missing)} missing item(s) - sent back to Hermes "
                         f"(loop {j['review_loops']}, " + ("proof-only" if proof_only else "full fix") + "): "
                         + "; ".join(missing)[:300], j)
                log(f"GATE {j['id']}: sent back to Hermes with missing list (fix loop {j['review_loops']}, "
                    + ("proof-only - do not rebuild, only produce the missing proof" if proof_only else "full") + ")")
                self.jstatus(j)
                continue
            reason = f"{why} after {j['review_loops']} fix loops"[:400]
            self.drop_job(c, j, d, "parked", reason,
                          f"[device-router] GATE FAIL {j['title']}: {len(missing)} missing item(s) after {j['review_loops']} fix loops - parked, needs Retard")

    # ---- scheduling: priority then FIFO, routing core (C1), build limits (max_builds, max_builds_per_game) --------
    def schedule(self, c):
        """Launch queued jobs: priority first (high, normal, low), then FIFO (queued_at). Each job goes through
        route() (F3-4 projected RAM, F3-6 provider health, F3-7 types, E-6 peak hold) and every launch writes a ROUTE
        line immediately before its START line. A job held globally (all providers limited, limit retry window, peak
        hold) is skipped so lighter jobs behind it can run; a job with no device room stops the pass (break, as
        before). Build jobs over the build limit are skipped (continue). Returns launched jobs."""
        launched = []
        max_b = c.get("max_builds"); max_b = 2 if max_b is None else int(max_b)
        max_g = c.get("max_builds_per_game"); max_g = 1 if max_g is None else int(max_g)
        running = [x for x in self.jobs.values() if x.get("state") in ("running", "publish-unknown")]
        now = time.time()
        h = provider_health(c, now) if c.get("provider_health_enabled", True) else None
        if h is not None and h.get("unknown") and not h.get("all_limited"):
            if getattr(self, "_ph_sig", None) != h["detail"]:
                self._ph_sig = h["detail"]
                log(f"PROVIDER-HEALTH unknown ({h['detail']}) - not blocking launches")
        elif h is not None:
            self._ph_sig = None
        queued = sorted([x for x in self.jobs.values() if x.get("state") == "queued"], key=queue_key)
        for j in queued:
            bld = is_build_job(j)
            if bld:
                ok, why = build_cap_ok(j, running, max_b, max_g)
                if not ok:
                    if j.get("build_wait_note") != why:
                        j["build_wait_note"] = why
                        log(f"BUILD-WAIT {j['id']}: {why}")
                    continue
            self._retry_unreal(j)
            res = route(c, j, self.device_states(c, now), now, health=h)
            name = res.get("device")
            if not name:
                # Compatibility: a test or caller that stubbed pick() (pre-C1 style) still gets its device choice.
                if getattr(self.pick, "__func__", None) is not D.pick:
                    alt = self.pick(c, j)
                    if alt:
                        name = alt
                        res = dict(res, device=alt, held=False, hold_class="", reason="ok")
            if not name:
                changed = j.get("hold_reason") != res["reason"] or j.get("hold_class") != res.get("hold_class")
                j["hold_reason"] = res["reason"]
                j["hold_class"] = res.get("hold_class", "")
                if changed:
                    log(res["line"])
                    self.jstatus(j)  # expose hold_reason/hold_class in status.json for the dashboard
                if res.get("hold_class") in ("peak", "limit"):
                    continue  # global/per-job hold: let other queued jobs behind it try
                break  # no device room: stop the pass (FIFO, as before)
            j.pop("hold_reason", None)
            j.pop("hold_class", None)
            j["_route_res"] = dict(res, device=name)
            if self.launch(c, j, name):
                j.pop("build_wait_note", None)
                launched.append(j)
                running.append(j)
            else:
                j.pop("_route_res", None)
                if j["state"] == "publish-unknown":
                    running.append(j)
        return launched

    # B7 swarm hook -----------------------------------------------------------------------------------------
    def swarm_tick(self, c):
        """B7 swarm hook: validates swarm.json plans, fans out/fans in sub-jobs via swarm.py next to this file.
        No swarm.json on a queued job -> no-op, single-job behaviour is unchanged."""
        here = str(Path(__file__).resolve().parent)
        if here not in sys.path:
            sys.path.insert(0, here)
        import swarm
        swarm.tick(self, c, sys.modules.get(__name__))

    # ---- main loop ----------------------------------------------------------------------------------------
    def tick(self):
        c = cfg()
        for name, dev in c["devices"].items():
            if dev.get("disabled"):
                continue
            rep = guarded_report(c, name, dev)
            if rep is None:
                self.down_since.setdefault(name, time.time())
                self.reports.pop(name, None)
            else:
                self.down_since.pop(name, None)
                self.reports[name] = rep
        paused = PAUSED.exists()
        if not paused:
            self.reconcile_retries(c)
            self.normalize_proto_briefs(c)
            self.intake(c)
            self.check_drops(c)
            # B7 swarm hook: fan out swarm.json plans / unblock dependencies / fan in reassemble (no-op without plan)
            try:
                self.swarm_tick(c)
            except Exception as e:
                log(f"SWARM-ERR {e!r}")
        self.collect(c)
        active = c.get("enabled", True) and not (BASE / "STOP").exists() and not paused
        if active:
            self.enforce_attempt_cap(c)
            for lj_ in self.schedule(c):
                nm = lj_.get("device")
                if nm and nm in c["devices"]:
                    rep = guarded_report(c, nm, c["devices"][nm])  # fresh reading right after launch
                    if rep:
                        self.reports[nm] = rep
        if not paused:
            try:
                self.review(c)
            except Exception as e:
                log(f"REVIEW-ERR {e!r}")
        # dashboard
        lines = {n: (f"{r['ram']}% RAM, {sum(1 for j in self.jobs.values() if j['state']=='running' and j.get('device')==n)} jobs"
                     if (r := self.reports.get(n)) else "offline") for n in c["devices"]}
        reason = busy_reason(self.reports.get("scar") or {})
        if reason and "scar" in lines:
            lines["scar"] += ", " + reason
        q = sum(1 for j in self.jobs.values() if j["state"] == "queued")
        sj(SHARED / "device-router-status.json", {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "enabled": active,
                                                  "devices": lines, "queued": q})
        busy = q or any(j["state"] == "running" for j in self.jobs.values())
        smin = c["slack"].get("status_min", 30)
        if busy and smin and time.time() - self.last_status_post > smin * 60:
            self.last_status_post = time.time()
            slack(c, "[device-router] " + " | ".join(f"{n.upper()}: {v}" for n, v in lines.items()) + f" | queued: {q}")
        # forget finished jobs after 3 days
        for jid, j in list(self.jobs.items()):
            if j["state"] in ("done", "failed", "cancelled", "superseded", "ready-for-qa", "review-failed") and time.time() - j.get("ended", j["queued_at"]) > 3 * 86400:
                self.jobs.pop(jid)
        self.save()
        return c


def main():
    lock = BASE / "dispatcher.pid"
    old = lj(lock, {})
    if old.get("pid") and old.get("pid") != os.getpid():
        h = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(old["pid"]))
        if h:
            code = ctypes.c_ulong(); ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code)); ctypes.windll.kernel32.CloseHandle(h)
            if code.value == 259:
                return
    sj(lock, {"pid": os.getpid()})
    d = D()
    log("dispatcher started pid=%d dispatcher_sha=%s config_sha=%s" % (os.getpid(), sha12(Path(__file__)), sha12(CFGF)))
    try:
        write_heartbeat(0.0, 0, [])
    except Exception:
        pass
    ticks = 0
    recent = []
    while True:
        t0 = time.time()
        try:
            c = d.tick()
        except Exception as e:
            log(f"TICK-ERR {e!r}")
            c = DEFAULT_CFG
        dur = time.time() - t0
        ticks += 1
        recent.append(round(dur, 4))
        if len(recent) > 200:
            recent = recent[-200:]
        try:
            write_heartbeat(dur, ticks, recent)
        except Exception:
            pass
        log(f"TICK {dur:.3f}s ticks={ticks} p95={tick_p95(recent):.3f}s")
        busy = any(j["state"] == "queued" for j in d.jobs.values()) or any(QUEUE.glob("*.md"))
        time.sleep(c.get("poll_busy_s", 5) if busy else c.get("poll_s", 15))


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--drop":
        # Retard/Boss call: python dispatcher.py --drop <game-slug> [--parked] [--reason "..."]
        slug = sys.argv[2] if len(sys.argv) > 2 else ""
        state = "parked" if "--parked" in sys.argv else "dropped"
        reason = ""
        if "--reason" in sys.argv:
            try:
                reason = sys.argv[sys.argv.index("--reason") + 1]
            except Exception:
                reason = ""
        if not slug:
            print("usage: dispatcher.py --drop <slug> [--parked] [--reason TEXT]")
            sys.exit(2)
        clean = write_drop_marker(slug, state, reason or "Retard call", "")
        print(json.dumps({"dropped_marker": str(DROPPED / (clean + ".json")), "slug": clean, "state": state, "reason": reason}, indent=1))
    else:
        main()
