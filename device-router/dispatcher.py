r"""device-router dispatcher (NUC only). One brain, three sets of hands.

Queue: drop a brief (markdown) into C:\AI\shared\jobs\queue\<name>.md  (Syncthing folder ai-projects, so a brief
dropped on any machine reaches the NUC). Optional header lines at the very top of the brief:
    difficulty: hard | easy      (default: hard if the brief mentions game/code/build/playwright..., else easy)
    review: yes | no             (Hermes self-review gate, pass = self-score >= 9; default yes for hard, no for easy)
    notify: yes | no             (Slack start/result posts in #retard-hermes; default yes)
Routing (config.json, all values editable live):
  * Filesystem routing by config.json devices. Scar and Acer are NEVER selected and never contacted for
    reports (hard-coded, matched on device key, ssh alias and hostname including FQDN forms), whatever the
    config says.
  * The head NUC 1 (device "nuc"/"nuc1", or any device marked head) is NEVER selected: it coordinates only.
  * Worker utilization: every ready queued job is launched to the least-loaded eligible device (equal-load
    ties rotate round-robin, least recent launch first, never pinned to the primary name) whose LIVE RAM
    reading is under the single 92% gate. Admission is SIZED from the live RAM reading in GB, not a fixed job
    count: slots = floor((free_gb - floor_gb - reserved_gb) / job_ram_gb), where floor_gb keeps free RAM above
    max(1.2 GB reserve, the 8% headroom left by the 92% gate). Each launched piece holds one job_ram_gb
    reservation until its memory shows up in a later live reading, so a burst cannot overshoot the reserve.
    Optional config max_jobs is still honored as an explicit ceiling. No avoid lock, no stale estimate.
  * Default dispatch is one piece at a time (config batch_launch false or absent, matching the real_ram_only
    rule dispatch_one_at_a_time = true): after each launch that device's RAM is read again before the next
    launch decision. With config "batch_launch": true each pass batches every eligible queued piece per
    worker into ONE concurrent launch pass (all SSH pushes run in parallel, one RAM reading per worker after
    the batch; a real reading still under 92% lets the next batch launch at once). When no device has room, a
    short bounded wait loop re-reads memory so the next piece leaves the moment room opens; each pass re-reads
    config.json live and honors STOP/PAUSED/enabled:false before every launch attempt.
  * The main loop never sits idle while queued work exists: with queued pieces it yields only poll_queued_s
    (default 0.05 s) between ticks, so the next piece launches the moment capacity frees. With running work
    only it polls at poll_busy_s. Only a truly empty queue backs off, from poll_idle_min_s up to poll_s.
  * An avoid_device header or past failures never mark or reorder a worker; a worker is eligible purely on
    its fresh live RAM reading.
  * If no device has room, the job stays queued; one full device never blocks a later job from another device.
Results: C:\AI\shared\jobs\<id>\ (brief.md, status.json, result.md, output.txt, usage.json, review.md).
Failures / lost / offline devices: re-queued up to max_retries (2). A dead dispatch (worker ended failed,
exit 1, no output: gateway down signature) fails fast to state "needs-fix" on the first attempt, never
retried. A failed review or failed check (self-review below the pass score or outside 0..10, too few
loops, max_loops below min_loops, or no self-score found in the finished result) also fails fast to state "needs-fix" in one step: no fix loop, no requeue,
and the job is never left waiting open in needs-review. Kill switch: config.json "enabled": false
or the file C:\AI\device-router\STOP (running jobs finish, nothing new starts).
Model choice is NOT made here: every machine runs the same refusal-router plugin (synced), OpenKodo first.
"""
import base64, ctypes, ipaddress, json, math, os, re, shutil, socket, sqlite3, subprocess, sys, threading, time
from concurrent.futures import ThreadPoolExecutor, wait as wait_futures
from pathlib import Path

# Env overrides exist so tests can point every path at a temp folder; production leaves them unset.
BASE = Path(os.environ.get("DEVICE_ROUTER_BASE") or r"C:\AI\device-router")
SHARED = Path(os.environ.get("DEVICE_ROUTER_SHARED") or r"C:\AI\shared\jobs")
QUEUE = SHARED / "queue"
DROPPED = SHARED / "dropped"
PAUSED = SHARED / "PAUSED"
JOBS_LOCAL = Path(os.environ.get("DEVICE_ROUTER_JOBS_LOCAL") or r"C:\AI\jobs-local")
HERMES_HOME = Path(os.environ.get("DEVICE_ROUTER_HERMES_HOME") or r"C:\hermes\home")
CFGF = BASE / "config.json"
STATEF = BASE / "dispatcher-state.json"
LOG = BASE / "dispatcher.log"
PY_REMOTE = r"C:\Users\skyla\AppData\Local\Programs\Python\Python314\python.exe"
WORKER = r"C:\AI\device-router\worker.py"
# Hard safety ceilings. Config may make these stricter, never looser.
RAM_GATE_MAX = 92.0        # no job is launched at or above this live RAM percent
RAM_RESERVE_GB = 1.2       # hard minimum free RAM kept on every worker (Boss Dec 25: 1.2 GB reserve)
DEFAULT_JOB_RAM_GB = 0.35  # admitted-size of one Hermes job (measured RSS 0.1-0.4 GB on a 15.5 GB worker)
RESERVATION_TTL_S = 60.0   # a job reservation older than this releases (warm-up; memory already in readings)
JOB_WARMUP_S = 4.0         # a usable reading this long after launch already includes that job's memory
JOB_CAL_MIN_GB = 0.05      # measured per-job RAM floor (matches the sanitize floor)
JOB_CAL_MARGIN = 1.15      # safety margin over measured per-job RAM (never above the admitted ceiling)
DEFAULT_RAM_TOTAL_GB = 8.0  # conservative fallback total when neither report nor config gives RAM size
DISPATCH_WAIT_S = 0.25     # short wait between live RAM re-checks when all workers are full
MAX_PUSH_PER_DEVICE = 6    # concurrent brief pushes per worker: below OpenSSH MaxStartups default 10
MAX_JOBS_PER_DEVICE = 14   # ceiling for an explicit config max_jobs; None/absent means RAM-sized only
DISPATCH_WAIT_MAX_S = 5.0  # cap on the wait loop per tick
POLL_QUEUED_S = 0.05       # tiny yield between ticks while queued work exists (never a poll sleep)
POLL_IDLE_MIN_S = 0.25     # first backoff step when the queue is truly empty (ramps up to poll_s)
FORBIDDEN_DEVICES = {"scar", "acer"}  # never selected, even if a config enables them


def norm_host(n):
    """Bare host form of a device key, ssh alias or hostname: lowercase, user@ stripped,
    :port (or [ipv6]:port) stripped, whitespace/underscore compacted to "-", trailing dot removed.
    Shared by the Scar/Acer guard and the head guard so every spelling is matched the same way."""
    s = str(n or "").strip().lower()
    if not s:
        return ""
    if "@" in s:
        s = s.rsplit("@", 1)[-1]  # ssh "user@host": match only the host part
    if s.startswith("[") and "]" in s:
        s = s[1:s.index("]")]  # [ipv6]:port
    elif s.count(":") == 1:
        h, _, port = s.partition(":")
        if port.isdigit():
            s = h
    s = re.sub(r"[\s_]+", "-", s)
    return s.rstrip(".")


def is_forbidden(name, dev=None):
    """True for Scar or Acer (the only two forbidden devices), matched on the device key, its
    ssh alias or its hostname, including FQDN/suffix forms like scar.lan, scar-pc or Acer, and
    user@ or :port spellings like user@scar:22 or acer.lan:22. Never selected, never contacted
    by the router, even if a config enables them under another key."""
    dev = dev or {}

    def hit(n):
        compact = norm_host(n)
        if not compact:
            return False
        return bool(re.match(r"^(scar|acer)($|[.\-_])", compact))

    return any(hit(n) for n in (name, dev.get("ssh"), dev.get("hostname")))


def ram_free_gb(rep):
    """Real free memory in GB from a live worker report, or None when the report has no
    mem_free_gb and no ram_total_gb to derive it from (older worker reports carry only ram%).
    Prefers the worker's own mem_free_gb; otherwise derives it from ram_total_gb and the live ram
    percent. Raises ValueError for a present but non-finite/invalid field so the gate fails closed."""
    rep = rep or {}
    if rep.get("mem_free_gb") is not None:
        v = float(rep["mem_free_gb"])
        if not math.isfinite(v):
            raise ValueError("mem_free_gb")
        return v
    if rep.get("ram_total_gb") is not None:
        total = float(rep["ram_total_gb"])
        if not math.isfinite(total) or total <= 0:
            raise ValueError("ram_total_gb")
        ram = float(rep.get("ram"))
        if not math.isfinite(ram):
            raise ValueError("ram")
        return total * (100.0 - ram) / 100.0
    return None
# The head NUC 1 device coordinates only and never takes a dispatched job.
HEAD_DEVICES = {"nuc", "nuc1", "nuc-1", "nuc_1", "head"}
for _d in (QUEUE, BASE / "inbox", DROPPED):
    _d.mkdir(parents=True, exist_ok=True)

DEFAULT_CFG = {
    "enabled": True, "poll_s": 5, "poll_busy_s": 1, "settle_s": 20,
    "reserve_gb": RAM_RESERVE_GB, "job_ram_gb": DEFAULT_JOB_RAM_GB,
    "dispatch_wait_s": DISPATCH_WAIT_S, "dispatch_wait_max_s": DISPATCH_WAIT_MAX_S,
    "poll_queued_s": POLL_QUEUED_S, "poll_idle_min_s": POLL_IDLE_MIN_S,
    "batch_launch": False,  # default off: the real_ram_only rule (dispatch_one_at_a_time) is the default
    "devices": {
        "nuc": {"local": True, "ram_gate_pct": 92, "head": True},
        "nuc2": {"ssh": "nuc2", "ram_gate_pct": 92},
        "nuc3": {"ssh": "nuc3", "ram_gate_pct": 92},
        "scar": {"ssh": "scar", "ram_gate_pct": 92},
        "acer": {"ssh": "acer", "ram_gate_pct": 92},
    },
    "primary": "nuc2",
    "balance_devices": ["nuc2", "nuc3"],
    "difficulty_map": {"hard": ["nuc2", "nuc3"], "easy": ["nuc2", "nuc3"]},
    "hard_keywords": ["game", "phaser", "code", "coding", "build", "playwright", "fix", "bug", "deploy", "app",
                      "script", "refactor", "test", "website", "heavy"],
    "max_retries": 2, "max_attempts": 2, "stall_flag_min": 45, "stall_kill_min": 90, "heartbeat_s": 60, "offline_requeue_s": 90, "offline_after_failed_polls": 3, "job_timeout_min": 240,
    "slack": {"enabled": True, "target": "slack:C0CQTK01328", "progress_min": 10, "status_min": 30},
    "review": {"enabled": True, "mode": "hermes-self", "pass_score": 9, "min_loops": 5, "max_loops": 5},
}


def norm_dev_token(s):
    """Lowercase device token with spaces/underscores folded to dashes ('NUC 1' -> 'nuc-1')."""
    return re.sub(r"[\s_]+", "-", str(s or "").strip().lower())


LOCAL_HOSTS = {"localhost", "localhost.localdomain", "ip6-localhost", "ip6-loopback", "127.0.0.1", "::1",
               "0:0:0:0:0:0:0:1", "::ffff:127.0.0.1"}

def has_remote_ssh(dev):
    """True when a device has a usable ssh target string (remote workers only): non-empty, no
    leading dash (would be parsed as an ssh option), no whitespace or control characters."""
    ssh = dev.get("ssh") if isinstance(dev, dict) else None
    if not isinstance(ssh, str):
        return False
    s = ssh.strip()
    if not s or s != ssh or s.startswith("-") or "/" in s or "\\" in s:
        return False
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in s):
        return False
    if not re.fullmatch(r"[A-Za-z0-9._@:\[\]-]+", s):
        return False  # shell metacharacters (; & | $ ` < > quotes) never belong in an ssh target
    # Exact ssh/scp target grammar: [user@]host with at most one '@', no ':port' anywhere
    # (ports would need -p flags; scp would read text before the first colon as the host, which
    # could turn 'scar:22:33' or '127.0.0.1:22@nuc2' into a forbidden/head target).
    if s.count("@") > 1:
        return False
    user, _, host = s.rpartition("@")
    if "@" in s and (not user or ":" in user):
        return False
    if not host or host.startswith("-"):
        return False
    if host.startswith("["):
        if not host.endswith("]"):
            return False
        try:
            ipaddress.IPv6Address(host[1:-1])
        except ValueError:
            return False
        return True
    if "@" not in s and len(host) == 1 and host.isalpha():
        return False  # a bare single letter like "C" turns an scp target into a local drive path
    return ":" not in host


KEY_RE = re.compile(r"^[A-Za-z0-9._-]+$")


RESERVED_WIN_NAMES = {"CON", "PRN", "AUX", "NUL", "COM1", "COM2", "COM3", "COM4", "COM5",
                      "COM6", "COM7", "COM8", "COM9", "LPT1", "LPT2", "LPT3", "LPT4", "LPT5",
                      "LPT6", "LPT7", "LPT8", "LPT9"}


def valid_job_key(key):
    """True for a job id/key safe as one path segment and in a single-quoted PowerShell command:
    only letters, digits, dot, underscore, dash; never '.', '..', a trailing dot, or a
    Windows-reserved device stem (CON, NUL, COM1.. with or without an extension)."""
    if not isinstance(key, str) or not KEY_RE.fullmatch(key) or ".." in key:
        return False
    if key == "." or key.endswith("."):
        return False
    return key.split(".", 1)[0].upper() not in RESERVED_WIN_NAMES


def ssh_host(tok):
    """Host part of a name/ssh/hostname token: strips user@, :port, [brackets], trailing dot, case.
    Handles IPv6 forms such as [::1]:22."""
    t = str(tok or "").strip().lower()
    if not t:
        return ""
    if t.startswith("ssh://"):
        t = t[6:]
    if "@" in t:
        t = t.rsplit("@", 1)[1]
    if t.startswith("["):
        t = t[1:].split("]", 1)[0]
    elif t.count(":") == 1:
        t = t.split(":", 1)[0]
    t = t.rstrip(".")
    return t if t in LOCAL_HOSTS else norm_dev_token(t)


def is_forbidden_alias(*names):
    """True when any name/ssh/hostname token names Scar or Acer (exact, FQDN or suffix, any case,
    including user@host, host:port, [host], host. forms)."""
    for n in names:
        t = ssh_host(n)
        if not t:
            continue
        for base in FORBIDDEN_DEVICES:
            if t == base or t.startswith(base + "-") or t.startswith(base + "."):
                return True
    return False


def is_local_address(tok):
    """True for loopback/unspecified/localhost hosts in any textual form (127.0.0.2, 127.1,
    127.000.000.001, 2130706433, 0x7f000001, ::0001, 0::1, 0.0.0.0, ::ffff:127.0.0.1, localhost,
    anything.localhost, ip6-loopback, ...). Non-canonical IPv4 forms are parsed with socket.inet_aton."""
    t = ssh_host(tok)
    if not t:
        return False
    if t in LOCAL_HOSTS or t.endswith(".localhost"):
        return True

    def _local(ip):
        v4 = getattr(ip, "ipv4_mapped", None)
        return bool(ip.is_loopback or ip.is_unspecified or
                    (v4 is not None and (v4.is_loopback or v4.is_unspecified)))

    try:
        return _local(ipaddress.ip_address(t))
    except ValueError:
        pass
    try:
        return _local(ipaddress.IPv4Address(socket.inet_aton(t)))
    except (OSError, ValueError):
        return False


def is_head_device(name, dev=None):
    """True for the head NUC 1 device (or any device marked head): coordinates only, never takes a job."""
    dev = dev if isinstance(dev, dict) else {}

    def alias(n):
        t = ssh_host(n)
        if not t:
            return False
        if t in HEAD_DEVICES or t in LOCAL_HOSTS or is_local_address(n):
            return True  # loopback / localhost is the router machine, the head NUC 1
        # nuc1, nuc-1, nuc1.lan, nuc-1-pc; nuc.lan, nuc.local, head.lan, nuc-pc; never nuc2,
        # nuc-2, nuc10, nuc-10 or head2 (workers / not a known head alias)
        return bool(re.match(r"^nuc-?1($|[.-])", t)
                    or re.match(r"^(?:head|nuc)($|\.)", t)
                    or re.match(r"^(?:head|nuc)-(?!\d)", t))

    if any(alias(n) for n in (name, dev.get("ssh"), dev.get("hostname"))):
        return True
    head_flag = dev.get("head")
    if head_flag is True or str(head_flag).strip().lower() in ("true", "yes", "1", "head"):
        return True
    local_flag = dev.get("local")
    if local_flag is True or str(local_flag).strip().lower() in ("true", "yes", "1"):
        return True  # a local:true device runs on the head NUC 1, so it is never a worker
    role = str(dev.get("role") or "").strip().lower()
    return role == "head" or role.startswith("head ")


def _pos_overflow(v):
    """True when a value is a positive numeric overflow (+inf or a float() overflow such as '1e400')."""
    if isinstance(v, bool) or v is None or isinstance(v, int):
        return False
    try:
        return float(v) == float("inf")
    except OverflowError:
        return True
    except (TypeError, ValueError):
        return False


def _neg_overflow(v):
    """True when a value is a negative numeric overflow (-inf or '-1e400')."""
    if isinstance(v, bool) or v is None or isinstance(v, int):
        return False
    try:
        return float(v) == float("-inf")
    except (TypeError, ValueError, OverflowError):
        return False


def _strict_num(v):
    """Finite number or None (rejects NaN, infinities, booleans and non-numbers). Arbitrary-size
    integers are returned as int so huge config limits clamp to their ceiling or fail closed,
    never turning into a reset to the shipped defaults."""
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, int):
        return v
    try:
        f = float(v)
    except (TypeError, ValueError, OverflowError):
        return None
    if f != f or f in (float("inf"), float("-inf")):
        return None
    return f


def sanitize_cfg(c):
    """Make config values safe: review settings can only be tightened, never loosened. Invalid
    values fail closed (explicit or invalid max_jobs 0; an absent max_jobs stays unlimited, capped at
    14 by _job_cap; non-dict review config reset to the shipped on/5/5/9 settings). review.mode is
    forced to hermes-self because that is the only reviewer implemented, so any other configured mode
    is intentionally normalized and tested. Device ram_gate_pct and max_jobs clamp to their hard ceilings (RAM_GATE_MAX,
    MAX_JOBS_PER_DEVICE); can_take() always gates launches on the single fixed RAM_GATE_MAX (92)
    live reading and never on the per-device ram_gate_pct value, so a sanitized 0 there does not
    block launches. max_loops below min_loops is kept and review() then refuses to pass."""
    devs = c.get("devices")
    if not isinstance(devs, dict):
        c["devices"] = {}
        devs = c["devices"]
    for dev in devs.values():
        if not isinstance(dev, dict):
            continue
        rg = _strict_num(dev.get("ram_gate_pct", RAM_GATE_MAX))
        dev["ram_gate_pct"] = 0.0 if rg is None else max(0.0, min(RAM_GATE_MAX, rg))
        if "max_jobs" in dev:
            m = _strict_num(dev.get("max_jobs"))
            # Never raise a ceiling: absent means unlimited (capped at 14 by _job_cap), while an
            # explicit null or any invalid value fails closed to 0 (no jobs).
            dev["max_jobs"] = 0 if m is None else int(max(0, min(MAX_JOBS_PER_DEVICE, math.floor(m))))
    rv = c.get("review")
    if not isinstance(rv, dict):
        rv = {"enabled": True, "mode": "hermes-self", "pass_score": 9, "min_loops": 5, "max_loops": 5}
        c["review"] = rv
    # The review gate can only be tightened: always on, always hermes-self, never below 9 score
    # and 5 loops. pass_score and min_loops have NO upper clamp (raising them above 10 keeps the gate
    # unpassable, failing closed instead of loosening it); only max_loops is capped at 10. Non-integral
    # limits round to the stricter side (ceil for score/min_loops, floor for max_loops); an inconsistent
    # window (max_loops < min_loops) stays inconsistent so the gate fails closed.
    rv["enabled"] = True
    rv["mode"] = "hermes-self"
    # A positive numeric overflow (1e400, Infinity, "1e400") is an intentionally unpassable limit,
    # so it fails closed to 11/11 with max_loops at its 10 ceiling; non-numeric junk resets to the
    # shipped 9/5/5 defaults.
    ps = _strict_num(rv.get("pass_score", 9))
    if ps is None:
        rv["pass_score"] = 11 if _pos_overflow(rv.get("pass_score", 9)) else 9
    else:
        rv["pass_score"] = int(max(9, math.ceil(ps)))
    mn, mx = _strict_num(rv.get("min_loops", 5)), _strict_num(rv.get("max_loops", 5))
    if mn is None:
        rv["min_loops"] = 11 if _pos_overflow(rv.get("min_loops", 5)) else 5
    else:
        rv["min_loops"] = int(max(5, math.ceil(mn)))
    if mx is None:
        if _pos_overflow(rv.get("max_loops", 5)):
            rv["max_loops"] = 10
        elif _neg_overflow(rv.get("max_loops", 5)):
            rv["max_loops"] = 0
        else:
            rv["max_loops"] = 5
    else:
        rv["max_loops"] = int(max(0, min(10, math.floor(mx))))
    if rv["max_loops"] < rv["min_loops"]:
        # Deploy migration is required: the window is kept as configured (never raised silently)
        # and review() fails closed, so log loudly that every self-review will end in needs-fix.
        log(f"CFG-REVIEW-WINDOW max_loops {rv['max_loops']} < min_loops {rv['min_loops']}: "
            f"every self-review will fail closed until max_loops is raised to at least min_loops")
    return c


def log(m):
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + m + "\n")
    except Exception:
        pass


def lj(p, d):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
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
    return sanitize_cfg(c)


def _real_number(v):
    """A finite int/float (never a bool, never a string), or None."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    if not math.isfinite(v):
        return None
    return float(v)


def _explicit_free_gb(rep):
    """Free RAM in GB from an explicit free-bytes report field, or None."""
    if not isinstance(rep, dict):
        return None
    for k in ("ram_avail_gb", "mem_free_gb", "free_gb"):
        v = _real_number(rep.get(k))
        if v is not None and v >= 0:
            return v
    return None


def report_has_ram_reading(rep):
    """True when a worker report carries a usable RAM reading.

    Usable means an explicit free-bytes field (ram_avail_gb/mem_free_gb/free_gb) or a finite
    "ram" percent number from 0 to 100. A report missing "ram" and with no free-bytes field is
    refused, never treated as 0% used (which would size a full burst on a 16 GB worker from an
    unknown reading).
    """
    if not isinstance(rep, dict):
        return False
    if _explicit_free_gb(rep) is not None:
        return True
    ram = _real_number(rep.get("ram"))
    return ram is not None and 0.0 <= ram <= 100.0


def _report_total_gb(rep, total_hint=None):
    total = None
    for k in ("ram_total_gb", "mem_total_gb"):
        v = rep.get(k)
        if v is None or isinstance(v, bool):
            continue
        try:
            total = float(v)
            if math.isfinite(total) and total > 0:
                break
            total = None
        except (TypeError, ValueError):
            pass
    if total is None or total <= 0:
        total = _config_number(total_hint)
        if total is None or total <= 0:
            total = DEFAULT_RAM_TOTAL_GB
    return total


def report_mem_gb(rep, total_hint=None):
    """Return (total_gb, free_gb) for a worker report.

    Worker reports carry ram (percent) today; when they supply ram_total_gb/mem_total_gb and
    ram_avail_gb/mem_free_gb those bytes are used. Otherwise free GB is derived from the live
    percent and the device's ram_total_gb hint (or DEFAULT_RAM_TOTAL_GB). Raises ValueError when
    the report has no usable RAM reading (missing/unparseable "ram" and no free-bytes field).
    """
    rep = rep if isinstance(rep, dict) else {}
    if not report_has_ram_reading(rep):
        raise ValueError("report has no usable RAM reading (missing ram and no free-bytes field)")
    total = _report_total_gb(rep, total_hint)
    free = _explicit_free_gb(rep)
    if free is None:
        ram = _real_number(rep.get("ram"))
        if ram is None:
            raise ValueError("report has no usable RAM reading (missing ram and no free-bytes field)")
        free = total * max(0.0, 100.0 - ram) / 100.0
    # A free-bytes field can never exceed the worker's total RAM (a bad or hostile report must
    # not open a burst larger than the machine).
    return total, min(total, max(0.0, free))


def _config_number(raw):
    """Finite float from config (number or numeric string), else None."""
    if isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        n = float(raw)
    elif isinstance(raw, str):
        try:
            n = float(raw.strip())
        except ValueError:
            return None
    else:
        return None
    return n if math.isfinite(n) else None


def _sanitize_reserve(raw):
    """Reserve floor from config: finite and at least the 1.2 GB minimum, else the default."""
    n = _config_number(raw)
    if n is None or n <= 0:
        return RAM_RESERVE_GB
    return max(RAM_RESERVE_GB, n)


def _sanitize_gate(raw):
    """RAM gate percent from config: finite in (0, 100], else the default 92% gate."""
    n = _config_number(raw)
    if n is None or not (0.0 < n <= 100.0):
        return RAM_GATE_MAX
    return n


def reserve_gb_for(c, name):
    """Free-RAM floor on a worker: config may raise the 1.2 GB reserve, never lower it.
    Non-finite, NaN or non-positive values fall back to the 1.2 GB floor."""
    dev = (c.get("devices", {}) or {}).get(name) or {}
    raw = dev.get("reserve_gb", c.get("reserve_gb", RAM_RESERVE_GB))
    return _sanitize_reserve(raw)


def job_ram_gb_for(c, name):
    """Admitted RAM size of one job on a worker (config override, minimum 0.05 GB).
    Non-finite (NaN/Inf), non-positive or unparseable values fall back to 0.35 GB."""
    dev = (c.get("devices", {}) or {}).get(name) or {}
    raw = dev.get("job_ram_gb", c.get("job_ram_gb", DEFAULT_JOB_RAM_GB))
    n = _config_number(raw)
    if n is None or n <= 0:
        return DEFAULT_JOB_RAM_GB
    return max(0.05, n)


def admission_sizing(rep, reserve_gb=RAM_RESERVE_GB, job_ram_gb=DEFAULT_JOB_RAM_GB,
                     gate=RAM_GATE_MAX, reserved_gb=0.0, total_hint=None):
    """How many MORE jobs a worker can admit right now, sized from live RAM in GB.

    budget_gb = free_gb - floor_gb - reserved_gb
    floor_gb  = max(reserve_gb, total_gb * (100 - gate) / 100)
    slots     = floor(budget_gb / job_ram_gb), 0 when at/over the gate

    The reserve floor is never below 1.2 GB, and the 92% gate headroom is kept on top of it, so
    admitting up to `slots` jobs (each held as a reservation until its memory appears in a later
    reading) fills the worker toward the gate without breaching the reserve.
    """
    rep = rep if isinstance(rep, dict) else {}
    # Validate job_ram_gb here too: direct callers bypass job_ram_gb_for, and a 0 divisor
    # would raise ZeroDivisionError. Reject bool/non-finite/unparseable like job_ram_gb_for,
    # then clamp to the same 0.05 GB floor.
    jram = _config_number(job_ram_gb)
    if jram is None or jram <= 0:
        jram = DEFAULT_JOB_RAM_GB
    jram = max(0.05, jram)
    reserve = _sanitize_reserve(reserve_gb)
    gate = _sanitize_gate(gate)
    held_n = _real_number(reserved_gb)
    held = max(0.0, held_n) if held_n is not None else 0.0
    if not report_has_ram_reading(rep):
        total = _report_total_gb(rep, total_hint)
        reserve = min(reserve, total)
        gate_free = total * max(0.0, 100.0 - gate) / 100.0
        floor_gb = max(reserve, gate_free)
        return {"slots": 0, "ram": 0.0, "total_gb": round(total, 3), "free_gb": 0.0,
                "floor_gb": round(floor_gb, 3), "reserve_gb": round(reserve, 3),
                "gate_free_gb": round(gate_free, 3), "budget_gb": 0.0,
                "job_ram_gb": round(jram, 3), "reserved_gb": round(held, 3),
                "allowed": False, "usable": False, "reason": "no usable RAM reading"}
    total, free = report_mem_gb(rep, total_hint)
    reserve = min(reserve, total)  # a reserve above the worker's total RAM is bounded to the total
    ram = _real_number(rep.get("ram"))
    if ram is None or not 0.0 <= ram <= 100.0:
        ram = max(0.0, 100.0 * (1.0 - free / total)) if total > 0 else 0.0
    gate_free = total * max(0.0, 100.0 - gate) / 100.0
    floor_gb = max(reserve, gate_free)
    budget = free - floor_gb - held
    if ram < gate and budget >= jram:
        slots = int(budget // jram)
    else:
        slots = 0
    return {"slots": slots, "ram": ram, "total_gb": round(total, 3), "free_gb": round(free, 3),
            "floor_gb": round(floor_gb, 3), "reserve_gb": round(reserve, 3),
            "gate_free_gb": round(gate_free, 3), "budget_gb": round(budget, 3),
            "job_ram_gb": round(jram, 3), "reserved_gb": round(held, 3),
            "allowed": ram < gate and slots > 0, "usable": True, "reason": ""}


NOWIN = 0x08000000


def run(cmd, timeout=40, inp=None):
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=timeout, creationflags=NOWIN, input=inp)
        return p.returncode, p.stdout.decode("utf-8", "replace"), p.stderr.decode("utf-8", "replace")
    except Exception as e:
        return -1, "", repr(e)


SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8"]


REPORT_TIMEOUT_REMOTE_S = 60   # worker.py --report takes several seconds on a busy worker; 40 s timed out under load
REPORT_TIMEOUT_LOCAL_S = 30
REPORT_QUICK_RETRY_S = 10      # retry once only when the failed attempt returned fast (SSH hiccup), never double a long timeout
REPORT_KEYS = ("ram", "worker_alive")  # a real worker report has both; a JSON log line has neither


def ps_encoded(script):
    """PowerShell invocation that is safe under any remote ssh default shell (cmd.exe or
    PowerShell): -EncodedCommand takes UTF-16LE base64 with no shell-level quoting or variable
    expansion, so $vars and exit codes reach the inner PowerShell untouched."""
    blob = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    return f"powershell -NoProfile -EncodedCommand {blob}"


def remote_report_args(dev):
    """Command for a remote worker report. The ssh default shell on Windows workers may be
    cmd.exe or PowerShell, so the script goes through powershell -NoProfile -EncodedCommand.
    Refuses forbidden (Scar/Acer), head, local and malformed devices exactly like report(), so a
    direct caller can never build an ssh command for a device that must never be contacted."""
    dev = dev if isinstance(dev, dict) else {}
    if is_forbidden_alias(dev.get("ssh"), dev.get("hostname")):
        raise ValueError("forbidden device")
    if dev.get("local") or is_head_device("", dev):
        raise ValueError("head or local device is never contacted")
    if not has_remote_ssh(dev):
        raise ValueError("device has no ssh target")
    # -Command returns 0 even when the native python process fails or PowerShell writes a
    # non-terminating error, so force Stop on errors and exit with the real process status.
    ps = (f"$ErrorActionPreference='Stop'; & '{PY_REMOTE}' '{WORKER}' --report; "
          f"$c=$LASTEXITCODE; if ($null -eq $c) {{ $c=0 }}; exit $c")
    return SSH + [dev["ssh"], ps_encoded(ps)]


def _report_once(name, dev, timeout):
    dev = dev if isinstance(dev, dict) else {}
    if is_forbidden_alias(name, dev.get("ssh"), dev.get("hostname")) or is_head_device(name, dev) or dev.get("local"):
        return None  # never probe Scar, Acer, the head NUC 1 or a local device
    if not has_remote_ssh(dev):
        return None  # malformed device entry without an ssh target
    rc, out, err = run(remote_report_args(dev), timeout)
    if rc != 0:
        return None
    # The report JSON is the last JSON-object line on stdout; ignore any noise lines (profiles, banners)
    # and trailing JSON log lines that are not the worker report (missing ram/worker_alive).
    for line in reversed(out.splitlines()):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            rep = json.loads(line)
        except Exception:
            continue
        if isinstance(rep, dict) and all(k in rep for k in REPORT_KEYS):
            now = time.time()
            rep["at"] = now
            rep["reading_at"] = now   # time of the actual RAM/jobs reading (used by can_take settling)
            return rep
    return None


def report(name, dev):
    """One worker presence reading. A fast failed attempt (SSH handshake hiccup) is retried once."""
    t0 = time.monotonic()
    rep = _report_once(name, dev, REPORT_TIMEOUT_REMOTE_S)
    if rep is not None:
        return rep
    if time.monotonic() - t0 <= REPORT_QUICK_RETRY_S:
        return _report_once(name, dev, REPORT_TIMEOUT_REMOTE_S)
    return None


def push_brief(name, dev, key, src):
    dev = dev if isinstance(dev, dict) else {}
    if is_forbidden_alias(name, dev.get("ssh"), dev.get("hostname")) or is_head_device(name, dev) or dev.get("local"):
        log(f"PUSH-REFUSED {key} -> {name}")
        return False
    if not has_remote_ssh(dev):
        log(f"PUSH-REFUSED malformed device {name} (no ssh target) for {key}")
        return False
    if not valid_job_key(key):
        log(f"PUSH-REFUSED invalid job key {key!r} -> {name}")
        return False
    tgt = f"{dev['ssh']}:C:/AI/device-router/inbox/{key}.tmp"
    rc, _, err = run(["scp", "-q", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", str(src), tgt], 60)
    if rc != 0:
        log(f"PUSH-FAIL {key} -> {name}: {err.strip()[:200]}")
        return False
    k = key.replace("'", "''")
    ps = (f"$ErrorActionPreference='Stop'; try {{ Move-Item -Force "
          f"'C:/AI/device-router/inbox/{k}.tmp' 'C:/AI/device-router/inbox/{k}.md' -ErrorAction Stop; "
          f"exit 0 }} catch {{ exit 1 }}")
    rc, _, err = run(SSH + [dev["ssh"], ps_encoded(ps)], 30)
    return rc == 0


def pull_results(name, dev, key, dest):
    """Copy a job's result files off a remote worker. Refuses forbidden, head, local, malformed and
    ssh-less devices and unsafe job keys, exactly like report()/push_brief(). Returns True only when
    every scp copy succeeded; a failed scp is logged and returns False."""
    dev = dev if isinstance(dev, dict) else {}
    if is_forbidden_alias(name, dev.get("ssh"), dev.get("hostname")) or is_head_device(name, dev) or dev.get("local"):
        return False
    if not has_remote_ssh(dev) or not valid_job_key(key):
        return False
    dest.mkdir(parents=True, exist_ok=True)
    files = ["output.txt", "result.md", "usage.json", "err.log"]
    # Remove result files from an earlier attempt first, so a failed or partial pull can never
    # leave a stale output.txt that looks like this attempt's result.
    for f in files:
        try:
            (dest / f).unlink()
        except FileNotFoundError:
            pass
        except OSError as e:
            log(f"PULL-CLEAN-FAIL {key}/{f}: {e}")
    ok = True
    for f in files:
        rc, _, err = run(["scp", "-q", "-o", "BatchMode=yes", f"{dev['ssh']}:C:/AI/jobs-local/{key}/{f}", str(dest / f)], 60)
        if rc != 0:
            ok = False
            log(f"PULL-FAIL {key}/{f} <- {name}: rc={rc} {(err or '').strip()[:160]}")
    return ok


def slack(c, text, job=None):
    s = c.get("slack") or {}
    if not s.get("enabled") or (job is not None and not job.get("notify", True)):
        return
    rc, _, err = run(["hermes", "send", "-q", "--to", s.get("target", "slack:C0CQTK01328"), text], 60)
    if rc != 0:
        log(f"SLACK-FAIL rc={rc} {err.strip()[:200]}")


def kill_pid(name, dev, pid):
    """Best-effort kill of a job process tree over SSH. Applies the same refusal guards as
    report/push/pull: never Scar, Acer, the head NUC 1, a local device or a malformed/ssh-less
    entry. Returns True only when a kill command was actually sent."""
    dev = dev if isinstance(dev, dict) else {}
    if is_forbidden_alias(name, dev.get("ssh"), dev.get("hostname")) or is_head_device(name, dev) or dev.get("local"):
        log(f"KILL-REFUSED forbidden/head/local device {name} pid={pid}")
        return False
    if not has_remote_ssh(dev):
        log(f"KILL-REFUSED malformed device {name} (no ssh target) pid={pid}")
        return False
    try:
        pid = int(pid or 0)
    except Exception:
        return False
    if pid <= 0:
        return False
    rc, _, err = run(SSH + [dev["ssh"], f"taskkill /T /F /PID {pid}"], 30)
    if rc != 0 and "not found" not in (err or "").lower():
        log(f"KILL-FAIL pid={pid} dev={dev.get('ssh', 'nuc')} rc={rc} {err.strip()[:120]}")
    return True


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


# ---- fail-fast to needs-fix (dead dispatch, failed review, failed check) ----------------
NEEDS_FIX_STATE = "needs-fix"
NEEDS_FIX_EXIT = 1
NEEDS_FIX_KINDS = ("dispatch", "review", "check")
NEEDS_FIX_CONFIRM_S = 30.0    # grace after a dead-dispatch signature so a lagging result pull is not final
SELFREVIEW_WAIT_S = 120.0     # grace for result.md to appear before a missing self-score is a failed check


def _exit_code(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def is_dead_dispatch(state, exit_code, output):
    """Gateway-down signature: the worker attempt ended failed with exit 1 and wrote no output.

    A worker whose Hermes gateway is down dies like this on its first action. Retrying it once
    more on another device burns a second dead attempt (about 5 minutes each), so the job is
    marked needs-fix on the first dead attempt instead of being requeued.
    """
    return (str(state or "").lower() == "failed" and _exit_code(exit_code) == NEEDS_FIX_EXIT
            and not str(output or "").strip())


def write_drop_marker(slug, state="dropped", reason="", job_id=""):
    DROPPED.mkdir(parents=True, exist_ok=True)
    clean = "-".join(slug_tokens(slug)) or str(slug)
    sj(DROPPED / (clean + ".json"), {"slug": clean, "state": state, "reason": reason, "job": job_id, "at": time.time()})
    return clean


def parse_brief(text, c):
    meta = {}
    for line in text.splitlines()[:12]:
        m = re.match(r"^\s*(difficulty|review|notify|title|stage)\s*:\s*(.+?)\s*$", line, re.I)
        if m:
            meta[m.group(1).lower()] = m.group(2).strip()
    diff = meta.get("difficulty", "").lower()
    if diff not in ("hard", "easy"):
        low = text.lower()
        diff = "hard" if any(re.search(r"\b" + re.escape(k) + r"\b", low) for k in c["hard_keywords"]) else "easy"
    review = meta.get("review", "yes" if diff == "hard" else "no").lower() in ("yes", "true", "1", "opus")
    notify = meta.get("notify", "yes").lower() not in ("no", "false", "0")
    return diff, review, notify, meta.get("title")


def parse_stall_sec(text):
    for line in text.splitlines()[:12]:
        m = re.match(r"^\s*stall_sec\s*:\s*(\d+(?:\.\d+)?)\s*$", line.lstrip("\ufeff"), re.I)
        if m:
            try:
                return float(m.group(1))
            except Exception:
                return None
    return None


def _num(v, default):
    """Defensive float for live config values: bad, missing or non-finite values fall back to the default."""
    if v is None:
        return float(default)
    try:
        f = float(v)
    except (TypeError, ValueError, OverflowError):
        return float(default)
    return f if math.isfinite(f) else float(default)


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


SYNCTHING_TMP_PREFIX = "~syncthing~"   # Syncthing writes incoming files under this temp name and renames on finish
SYNCTHING_TMP_SUFFIX = ".tmp"
QUEUE_SETTLE_S = 3.0                 # a queue file younger than this may still be syncing/being written
QUEUE_TMP_STALE_S = 60.0             # recovered Syncthing temp brief must be at least this old (sync is over)
TMP_RENAME_BACKOFF_S = 300.0         # after a failed rename, stop treating that temp brief as queued work this long
_TMP_RENAME_FAILS = {}               # str(path) -> (mtime, failed_at) for temps whose os.replace failed


def _brief_text(p):
    """UTF-8 text of a brief file, or '' when the file is empty or a zero-filled Syncthing placeholder."""
    try:
        raw = p.read_bytes()
    except OSError:
        return ""
    if not raw or b"\x00" in raw:
        return ""  # empty/zero-filled placeholder or a preallocated file with a NUL tail: not a complete brief
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return ""  # binary/half-synced garbage is not a brief


_SHARED_SKIP_DIRS = {"queue", "dropped", "archive", "stage1", "PAUSED"}


class _DispatchHistoryUnavailable(Exception):
    """Raised when SHARED dispatch history cannot be read, so recovery must be deferred."""


def _brief_already_dispatched(p, text, shared=None):
    """True when SHARED already has a job folder for this brief (same stem or identical content).

    Intake removes a dispatched brief from the queue, so a leftover Syncthing temp with full text
    for an already dispatched brief must never be renamed and run again as a second job.
    Raises _DispatchHistoryUnavailable when SHARED cannot be read: a transient access failure must
    never look like "not dispatched" and trigger a duplicate run.
    """
    name = p.name
    inner = name[len(SYNCTHING_TMP_PREFIX):-len(SYNCTHING_TMP_SUFFIX)]
    stem = inner[:-3] if inner.lower().endswith(".md") else inner
    safe_stem = re.sub(r"[^A-Za-z0-9_-]", "-", stem)[:40]
    def flat(t):
        # compare ignoring a leading "stage: prototype" line, which intake may add using the
        # temp name, the title or the job id
        t = re.sub(r"^\s*stage:\s*prototype\s*(?:\r?\n)+", "", str(t or "").lstrip(), flags=re.I)
        return " ".join(t.split())
    want = flat(text)
    stamp = r"^\d{8}-\d{6}-"
    # Only an untruncated exact stem can match by name alone; a 40-char truncated/sanitized
    # stem shared by two different briefs must fall through to the content comparison.
    exact = [re.compile(stamp + re.escape(stem) + r"$")] if stem else []
    root = SHARED if shared is None else shared
    try:
        entries = list(root.iterdir())
    except OSError as e:
        raise _DispatchHistoryUnavailable(f"cannot list {root}: {e}") from e
    for d in entries:
        try:
            is_dir = d.is_dir()
        except OSError as e:
            raise _DispatchHistoryUnavailable(f"cannot stat {d}: {e}") from e
        if not is_dir or d.name in _SHARED_SKIP_DIRS:
            continue
        if d.name == stem or any(rx.match(d.name) for rx in exact):
            return True
        b = d / "brief.md"
        try:
            is_file = b.is_file()
        except OSError as e:
            raise _DispatchHistoryUnavailable(f"cannot stat {b}: {e}") from e
        if is_file:
            try:
                raw = b.read_bytes()
            except OSError as e:
                raise _DispatchHistoryUnavailable(f"cannot read {b}: {e}") from e
            if not raw or b"\x00" in raw:
                saved = ""
            else:
                try:
                    saved = raw.decode("utf-8")
                except UnicodeDecodeError:
                    saved = ""
            if flat(saved) == want:
                return True
    return False


def syncthing_tmp_recoverable(p, now=None):
    """Read-only check: True when p is an aged, non-empty Syncthing temp brief ready to be renamed.

    Shares every check with finalize_syncthing_tmp (name shape, age, real UTF-8 text, target not taken)
    so has_queued_work counts only temp briefs that can actually be recovered, never dead placeholders.
    """
    name = p.name
    if not (name.startswith(SYNCTHING_TMP_PREFIX) and name.endswith(SYNCTHING_TMP_SUFFIX)):
        return False
    inner = name[len(SYNCTHING_TMP_PREFIX):-len(SYNCTHING_TMP_SUFFIX)]
    if not inner.lower().endswith(".md"):
        return False
    now = time.time() if now is None else now
    try:
        if not p.is_file():
            return False
        st = p.stat()
    except OSError:
        return False
    if now - st.st_mtime < QUEUE_TMP_STALE_S:
        return False  # still being synced
    failed = _TMP_RENAME_FAILS.get(str(p))
    if failed and failed[0] == st.st_mtime and now - failed[1] < TMP_RENAME_BACKOFF_S:
        return False  # rename keeps failing (for example the file is locked): do not fast-poll for it
    text = _brief_text(p)
    if not text.strip():
        return False  # zero-filled/empty placeholder: not a brief, leave it alone
    try:
        if _brief_already_dispatched(p, text):
            return False  # this brief was already dispatched as a job: never run it twice
    except _DispatchHistoryUnavailable:
        return False  # cannot verify dispatch history: defer recovery, leave the temp untouched
    if p.with_name(inner).exists():
        return False  # never overwrite a brief already in the queue
    return True


def finalize_syncthing_tmp(p, now=None):
    """Recover a complete Syncthing temp brief (``~syncthing~<name>.md.tmp``) to its real ``<name>.md``.

    Syncthing receives a file as ``~syncthing~<name>.md.tmp`` and renames it after the sync completes. A sync
    that dies mid-transfer leaves the temp file behind (often all NUL bytes); intake only globs ``*.md`` so a
    real brief stuck under the temp name was never seen. This renames an aged temp file that holds real brief
    text to ``<name>.md`` in the same folder and returns the new path. Incomplete/NUL temp files and any temp
    file still being written are left untouched (never deleted). Returns None when nothing was recovered.
    """
    if not syncthing_tmp_recoverable(p, now=now):
        return None
    name = p.name
    inner = name[len(SYNCTHING_TMP_PREFIX):-len(SYNCTHING_TMP_SUFFIX)]
    target = p.with_name(inner)
    try:
        os.replace(p, target)
    except OSError:
        try:
            mt = p.stat().st_mtime
        except OSError:
            mt = None
        _TMP_RENAME_FAILS[str(p)] = (mt, time.time())
        return None
    _TMP_RENAME_FAILS.pop(str(p), None)
    log(f"QUEUE-RECOVERED {name} -> {target.name}")
    return target


def queued_brief_files(now=None):
    """Queue briefs ready for intake: plain ``*.md`` files plus recovered Syncthing temp briefs, oldest first."""
    now = time.time() if now is None else now
    files = {}
    for p in QUEUE.glob("*.md"):
        try:
            if p.is_file():
                files[p] = p.stat().st_mtime
        except OSError:
            pass
    for p in QUEUE.glob(SYNCTHING_TMP_PREFIX + "*"):
        try:
            if not p.is_file():
                continue
        except OSError:
            continue
        final = finalize_syncthing_tmp(p, now=now)
        if final is not None:
            try:
                files[final] = final.stat().st_mtime
            except OSError:
                pass
    return sorted(files, key=lambda x: files[x])


def measured_ram_pct(rep):
    """The real measured RAM percent from a worker report, or None when there is no real reading.

    Only rep["ram"] counts, and only as a number from 0 to 100. There is deliberately no fallback to
    estimate, projection, reserve or pending fields.
    """
    v = (rep or {}).get("ram")
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    if not 0 <= v <= 100:  # also rejects NaN and infinity
        return None
    return float(v)


class D:
    def __init__(self):
        st = lj(STATEF, {})
        self.jobs = st.get("jobs", {})          # id -> job dict
        self.last_launch = st.get("last_launch", {})
        self.reports = {}
        self.job_res_gb = st.get("job_res_gb", {}) if isinstance(st.get("job_res_gb"), dict) else {}
        self.reserved_gb = {}                   # device -> admitted job RAM not yet visible in a live reading
        obs = st.get("observed_job_gb", {})
        self.observed_job_gb = obs if isinstance(obs, dict) else {}  # device -> measured GB per running job (EWMA)
        self.cal_anchor = {}                    # device -> last steady-state (free GB, running jobs) for calibration
        clean_ledger = {}
        for jid, ent in self.job_res_gb.items():
            if not isinstance(ent, dict):
                continue
            dev = ent.get("device")
            if not isinstance(dev, str) or not dev:
                continue  # unhashable/empty device would crash reserved_gb lookup
            raw_gb = ent.get("gb")
            if isinstance(raw_gb, bool):
                continue
            try:
                gb = float(raw_gb or 0.0)
            except (AttributeError, TypeError, ValueError):
                continue
            # Persisted state is untrusted input: skip non-finite/negative sizes so an inf or NaN
            # entry can never make reserved_gb infinite (and unreleasable).
            if math.isfinite(gb) and gb > 0:
                ent = dict(ent)
                ent["gb"] = gb  # normalize the stored value for release/consume
                clean_ledger[jid] = ent
                self.reserved_gb[dev] = self.reserved_gb.get(dev, 0.0) + gb
        self.job_res_gb = clean_ledger
        self.down_since = {}
        self.dead_polls = set()   # devices that failed a poll since start; mid-wait reads skip them
        # Consecutive failed presence polls per device; persisted in STATEF so a restart or rebuild
        # between ticks does not reset the counter and leave a dead worker shown online forever.
        raw_fails = st.get("report_fails") or {}
        self.report_fails = {}
        if isinstance(raw_fails, dict):
            for k, v in raw_fails.items():
                try:
                    self.report_fails[str(k)] = max(0, int(v))
                except (TypeError, ValueError):
                    pass
        self.dropped_reports = set()
        self.last_status_post = 0
        for j in self.jobs.values():
            if "counted_attempts" not in j:
                # Crash/timeout attempts only; review fix loops do not count toward max_attempts.
                j["counted_attempts"] = 0 if int(j.get("review_loops", 0) or 0) > 0 else int(j.get("attempt", 0) or 0)

    def normalize_proto_briefs(self):
        """Add stage: prototype to queued prototype briefs (name contains proto/prototype) that lack it."""
        for f in list(QUEUE.glob("*.md")):
            if "proto" not in f.stem.lower():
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
        sj(STATEF, {"jobs": self.jobs, "last_launch": self.last_launch,
                    "report_fails": getattr(self, "report_fails", {}),
                    "job_res_gb": getattr(self, "job_res_gb", {}),
                    "observed_job_gb": getattr(self, "observed_job_gb", {})})

    def jstatus(self, j):
        sj(SHARED / j["id"] / "status.json", {k: v for k, v in j.items() if k != "brief_path"})

    # ---- guards: heartbeat/stall, retry supersede, max attempts, dropped/parked ------------------------------------
    def live_pid(self, j):
        """PID of a currently running attempt only (report first, local state file fallback)."""
        rep = self.reports.get(j.get("device"))
        if rep and not rep.get("held"):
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

    def _set_needs_fix(self, c, j, reason, kind, info=None, notice=None):
        """One-step write to terminal state needs-fix: state, reason, history, attempt, notice, status.json."""
        now = time.time()
        j["state"] = NEEDS_FIX_STATE
        self._release_job_reservation(j)
        j["reason"] = reason
        payload = {"reason": reason, "kind": kind, "device": j.get("device"), "at": now}
        if info:
            payload.update(info)
        j["needs_fix"] = payload
        j["ended"] = now
        j["history"].append({"t": now, "event": NEEDS_FIX_STATE, "kind": kind, "why": reason,
                             "key": j.get("key"), "device": j.get("device")})
        self.mark_attempt(j, j.get("key"), NEEDS_FIX_STATE, {"ended": now, "reason": reason})
        log(f"NEEDS-FIX {j['id']} on {str(j.get('device')).upper()} key={j.get('key')}: {reason}")
        notify_thread(c, notice or f"[device-router] NEEDS-FIX {j.get('title')} on {str(j.get('device')).upper()}: "
                                   f"{reason}", j)
        self.jstatus(j)

    def mark_needs_fix(self, c, j, state, exit_code, why=None):
        """Fail fast on a dead dispatch: state needs-fix on the first dead attempt, no retry.
        No avoid mark: routing always uses the fresh live RAM reading under the 92% gate only."""
        code = _exit_code(exit_code)
        reason = ("dead dispatch: worker ended %s exit %s with no output (gateway down signature); "
                  "marked needs-fix, not retried" % (state or "failed", exit_code))
        if why:
            reason += "; " + str(why)
        self._set_needs_fix(c, j, reason, "dispatch", {"exit": code},
                            notice=f"[device-router] NEEDS-FIX {j.get('title')} on {str(j.get('device')).upper()}: "
                                   f"dead dispatch (exit {exit_code}, no output, gateway down signature); not retrying")

    def mark_needs_fix_review(self, c, j, why, kind="review", info=None):
        """Fail fast on a failed review or failed check: one step to needs-fix, no fix loop, never waits open."""
        reason = f"{kind} failed: {why}; marked needs-fix, not retried"
        self._set_needs_fix(c, j, reason, kind, info,
                            notice=f"[device-router] NEEDS-FIX {j.get('title')} on {str(j.get('device')).upper()}: "
                                   f"{kind} failed ({why}); not retrying")

    def fail_job(self, c, j, why):
        j["state"] = "failed"
        self._release_job_reservation(j)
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
                    kill_pid(j.get("device"), c.get("devices", {}).get(j.get("device"), {}), pid)
            except Exception as e:
                log(f"KILL-ERR {j['id']}: {e!r}")
            self.mark_attempt(j, key, new_state, {"reason": reason, "ended": time.time()})
        j["state"] = new_state
        self._release_job_reservation(j)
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
        """Cancel only older queued/running jobs for the same game (earlier queued_at than the
        retry). A newer sibling job (for example a packaging piece taken in after the retry)
        is valid newer work and must never be killed by an older retry."""
        slug = new_j.get("game") or derive_game_slug(new_j.get("title", ""), new_j.get("id", ""))
        new_at = float(new_j.get("queued_at") or 0)
        for oid, o in list(self.jobs.items()):
            if oid == new_j["id"]:
                continue
            if o.get("state") not in ("queued", "running") or not job_matches_slug(o, slug):
                continue
            old_at = float(o.get("queued_at") or 0)
            if old_at >= new_at:
                continue  # newer (or same-time) sibling work is never superseded by an older retry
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
        self._release_job_reservation(j)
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
        for f in queued_brief_files():
            try:
                if time.time() - f.stat().st_mtime < QUEUE_SETTLE_S:
                    continue  # still being written / synced
            except OSError:
                continue
            jid = time.strftime("%Y%m%d-%H%M%S-") + re.sub(r"[^A-Za-z0-9_-]", "-", f.stem)[:40]
            d = SHARED / jid
            d.mkdir(parents=True, exist_ok=True)
            text = f.read_text(encoding="utf-8", errors="replace")
            text = ensure_proto_header(text, f.stem)
            (d / "brief.md").write_text(text, encoding="utf-8")
            f.unlink()
            diff, review, notify, title = parse_brief(text, c)
            if "proto" in (jid + " " + str(title or f.stem)).lower():
                btxt = (d / "brief.md").read_text(encoding="utf-8", errors="replace")
                ntxt = ensure_proto_header(btxt, title or f.stem)
                ntxt = ensure_proto_header(ntxt, jid)
                if ntxt != btxt:
                    (d / "brief.md").write_text(ntxt, encoding="utf-8")
                    text = ntxt
                stage = "prototype" if "proto" in (jid + " " + str(title or f.stem)).lower() else _stage_of(text)
            else:
                stage = _stage_of(text)
            j = {"id": jid, "title": title or f.stem, "difficulty": diff, "review": review, "notify": notify,
                 "state": "queued", "attempt": 0, "counted_attempts": 0, "retries": 0, "review_loops": 0, "stage": stage, "queued_at": time.time(),
                 "game": derive_game_slug(title or f.stem, jid), "history": [], "attempts": []}
            stall_sec = parse_stall_sec(text)
            if stall_sec:
                j["stall_sec"] = stall_sec  # test hook only; production jobs use config stall_min (20 min)
            m = re.search(r"slack:C0CQTK01328:(\d+\.\d+)", text)
            if m:
                j["thread"] = "slack:C0CQTK01328:" + m.group(1)
            self.jobs[jid] = j
            self.jstatus(j)
            log(f"QUEUED {jid} difficulty={diff} review={review} game={j['game']}")
            if is_retry_job(j):
                self.supersede_older(c, j)

    # ---- orphan recovery -----------------------------------------------------------------------------------
    ADOPT_SKIP = {"queue", "dropped", "archive", "stage1", "PAUSED"}

    def adopt_orphans(self, c):
        """Re-adopt queued job dirs in SHARED that are missing from the dispatcher-state jobs map.

        A job dir can be state queued on disk but absent from dispatcher-state.json (state reset, crash
        between intake and save, a dir copied in by hand). dispatch_ready only looks at self.jobs, so
        such a dir would sit queued forever. Every pass rebuilds its job record from status.json plus
        brief.md, adds it to self.jobs, and lets the same tick route it. Queued dirs with no brief.md
        cannot be routed and are skipped with a log line.
        """
        adopted = []
        try:
            dirs = sorted(p for p in SHARED.iterdir() if p.is_dir())
        except OSError:
            return adopted
        for d in dirs:
            jid = d.name
            if jid in self.jobs or jid in self.ADOPT_SKIP:
                continue
            stf = d / "status.json"
            if not stf.is_file():
                continue
            st = lj(stf, None)
            if not isinstance(st, dict) or str(st.get("state", "")).lower() != "queued":
                continue
            bf = d / "brief.md"
            if not bf.is_file():
                log(f"ADOPT-SKIP {jid}: status queued but brief.md missing")
                continue
            try:
                text = bf.read_text(encoding="utf-8", errors="replace")
            except OSError:
                text = ""
            diff, review, notify, title = parse_brief(text, c) if text else ("hard", True, True, None)
            j = dict(st)
            j["id"] = jid
            j["title"] = j.get("title") or title or jid
            if j.get("difficulty") not in ("hard", "easy"):
                j["difficulty"] = diff
            j["review"] = bool(j.get("review", review))
            j["notify"] = bool(j.get("notify", notify))
            j["state"] = "queued"
            for k, dv in (("attempt", 0), ("counted_attempts", 0), ("retries", 0), ("review_loops", 0)):
                try:
                    j[k] = int(j.get(k, dv) or dv)
                except (TypeError, ValueError):
                    j[k] = dv
            j["stage"] = j.get("stage") or _stage_of(text)
            try:
                j["queued_at"] = float(j.get("queued_at") or time.time())
            except (TypeError, ValueError):
                j["queued_at"] = time.time()
            j["game"] = j.get("game") or derive_game_slug(j["title"], jid)
            if not isinstance(j.get("history"), list):
                j["history"] = []
            if not isinstance(j.get("attempts"), list):
                j["attempts"] = []
            # Drop live-attempt fields from any stale status.json: the job starts fresh in the queue.
            for k in ("key", "device", "started", "last_progress", "stalled", "stall_flagged", "stall_flag_act", "ended", "reason"):
                j.pop(k, None)
            stall_sec = parse_stall_sec(text) if text else None
            if stall_sec:
                j["stall_sec"] = stall_sec
            m = re.search(r"slack:C0CQTK01328:(\d+\.\d+)", text)
            if m:
                j["thread"] = "slack:C0CQTK01328:" + m.group(1)
            if not valid_job_key(jid) or not self._safe_contained_id(jid):
                if not self._safe_contained_id(jid):
                    # Folder resolves outside SHARED (junction/symlink) or is not a safe Windows
                    # name: fail closed and write nothing into the job folder.
                    log(f"ADOPT-SKIP {jid!r}: job dir is not a contained folder under SHARED")
                    continue
                # Folder name is not a safe job id: fail it once on disk (the folder exists, so
                # status.json/notify are safe) and never adopt it again.
                j["history"].append({"t": time.time(), "event": "adopted-orphan",
                                     "why": "queued dir missing from dispatcher-state.json jobs map"})
                self.fail_job(c, j, "invalid job id")
                continue
            j["history"].append({"t": time.time(), "event": "adopted-orphan",
                                 "why": "queued dir missing from dispatcher-state.json jobs map"})
            self.jobs[jid] = j
            self.jstatus(j)
            log(f"ADOPT-ORPHAN {jid}: queued job dir missing from dispatcher-state jobs map; re-added to jobs and queued")
            if is_retry_job(j):
                self.supersede_older(c, j)
            adopted.append(jid)
        return adopted

    # ---- device eligibility ----------------------------------------------------------------------------------
    def is_head(self, name, dev=None):
        """True for the head NUC 1 device (or any device marked head): coordinates only, never takes a job."""
        return is_head_device(name, dev)

    def _effective_job_ram_gb(self, c, name):
        """Admitted RAM per job for sizing and reservations.

        Starts at the configured/default ceiling (0.35 GB) and is calibrated DOWN to the measured
        per-job RAM on this worker (EWMA of observed free-RAM drops per new running job, times a
        safety margin) once a reading shows how much a job really uses. The measured value never
        raises admission above the configured ceiling, so a worker with heavier jobs stays capped.
        """
        base = job_ram_gb_for(c, name)
        obs = (getattr(self, "observed_job_gb", {}) or {}).get(name)
        try:
            obs = float(obs)
        except (TypeError, ValueError):
            return base
        if not math.isfinite(obs) or obs <= 0:
            return base
        est = max(JOB_CAL_MIN_GB, obs * JOB_CAL_MARGIN)
        return max(JOB_CAL_MIN_GB, min(base, est))

    def _sizing(self, c, name, rep=None, extra_reserved_gb=0.0):
        """RAM-sized admission for a worker: live reading in GB minus the 1.2 GB reserve floor and
        reservations held for already-launched jobs whose memory is not yet in the reading."""
        rep = rep if rep is not None else (self.reports.get(name) or {})
        dev = (c.get("devices", {}) or {}).get(name) or {}
        self._reconcile_job_reservations()
        return admission_sizing(rep, reserve_gb=reserve_gb_for(c, name), job_ram_gb=self._effective_job_ram_gb(c, name),
                                gate=RAM_GATE_MAX,
                                reserved_gb=getattr(self, "reserved_gb", {}).get(name, 0.0) + float(extra_reserved_gb or 0.0),
                                total_hint=dev.get("ram_total_gb"))

    def can_take(self, c, name, extra_reserved_gb=0.0):
        dev = c["devices"].get(name)
        if dev is not None and not isinstance(dev, dict):
            return False, "malformed device"
        if is_forbidden_alias(name, (dev or {}).get("ssh"), (dev or {}).get("hostname")):
            return False, "forbidden device"
        if dev and dev.get("local"):
            return False, "local device (runs on the head NUC 1)"
        if self.is_head(name, dev):
            return False, "head device (NUC 1 never takes jobs)"
        if not dev or not has_remote_ssh(dev):
            return False, "malformed device (no ssh target)"
        if dev.get("disabled"):
            return False, "disabled"
        rep = self.reports.get(name)
        if not rep:
            return False, "offline"
        if not rep.get("worker_alive"):
            return False, "worker not running"
        # A held snapshot is an old reading kept only so a busy healthy worker is not shown offline.
        # It is not a confirmed reading: never launch new work on it. Any failed poll in a row also
        # leaves the reading unconfirmed until a probe succeeds, so keep the worker online but settle.
        if rep.get("held") or int(getattr(self, "report_fails", {}).get(name, 0) or 0) > 0:
            return None, "settling"
        if not report_has_ram_reading(rep):
            return False, "no usable RAM reading"
        last = float(self.last_launch.get(name, 0))
        # Use the actual reading time (reading_at) so a report read before the last launch counts
        # as a pre-launch reading until a fresh probe after the launch.
        read_at = float(rep.get("reading_at", rep.get("at", 0)) or 0)
        if read_at <= last:
            return None, "settling"  # need a RAM reading taken AFTER the last launch on this device
        sz = self._sizing(c, name, rep, extra_reserved_gb)
        # Use the safe percent computed by admission_sizing (handles ram None / "n/a" with an
        # explicit free-bytes field); never re-parse rep["ram"] raw here.
        if sz["ram"] >= RAM_GATE_MAX:
            return False, f"RAM {sz['ram']}% >= {RAM_GATE_MAX}%"
        mj = self._config_job_cap(c, name)
        running = sum(1 for j in self.jobs.values() if j["state"] == "running" and j.get("device") == name)
        if mj is not None and running >= mj:
            return False, f"max_jobs {mj}"
        if sz["slots"] <= 0:
            return False, (f"admission full: free {sz['free_gb']}GB, floor {sz['floor_gb']}GB "
                           f"(reserve {sz['reserve_gb']}GB, gate {RAM_GATE_MAX}%), budget {sz['budget_gb']}GB")
        return True, "ok"

    def pick(self, c, j):
        """-> device name, or None (wait). Eligible device with the fewest running jobs; a device that
        needs a fresh reading is skipped, not treated as the end of the queue. The head NUC 1 is never picked."""
        order = []
        for n in [c.get("primary")] + list(c.get("balance_devices") or []) + list(c.get("difficulty_map", {}).get(j["difficulty"], [])):
            if n and n not in order:
                order.append(n)
        best = None
        for pos, name in enumerate(order):
            ok, why = self.can_take(c, name)
            if not ok:
                continue
            running = sum(1 for x in self.jobs.values() if x["state"] == "running" and x.get("device") == name)
            # Least-loaded first; equal load rotates round-robin by least-recent launch instead of
            # always pinning ties to the primary machine.
            key = (running, float(self.last_launch.get(name, 0) or 0), pos)
            if best is None or key < best[0]:
                best = (key, name)
        return best[1] if best else None

    def _pick_in_batch(self, c, j, extra):
        """Same choice as pick(), counting pieces already assigned in the batch (`extra` per worker)."""
        order = []
        for n in [c.get("primary")] + list(c.get("balance_devices") or []) + list(c.get("difficulty_map", {}).get(j["difficulty"], [])):
            if n and n not in order:
                order.append(n)
        best = None
        for pos, name in enumerate(order):
            in_batch = int(extra.get(name, 0))
            ok, why = self.can_take(c, name, extra_reserved_gb=in_batch * self._effective_job_ram_gb(c, name))
            if not ok:
                continue
            running = sum(1 for x in self.jobs.values() if x["state"] == "running" and x.get("device") == name) + in_batch
            mj = self._config_job_cap(c, name)
            if mj is not None and running >= mj:
                continue
            # Same tie-break as pick(): round-robin by least-recent launch on equal load.
            key = (running, float(self.last_launch.get(name, 0) or 0), pos)
            if best is None or key < best[0]:
                best = (key, name)
        return best[1] if best else None

    # ---- launch / collect ---------------------------------------------------------------------------------
    def _config_job_cap(self, c, name):
        """Optional explicit config max_jobs ceiling; None means admission is RAM-sized only.
        A parsed value <= 0 is a real zero cap (the worker takes no jobs); an unparseable value
        fails closed as 0 instead of silently becoming unlimited."""
        dev = c.get("devices", {}).get(name) or {}
        mj = dev.get("max_jobs")
        if mj is None:
            return None
        try:
            mj = int(mj)
        except (TypeError, ValueError):
            return 0
        return mj if mj > 0 else 0

    def _job_cap(self, c, name):
        """Compatibility view of the explicit config max_jobs ceiling: absent means the
        MAX_JOBS_PER_DEVICE safety ceiling, explicit null or invalid fails closed to 0.
        Admission itself is RAM-sized via _config_job_cap/admission_sizing."""
        cap = self._config_job_cap(c, name)
        return MAX_JOBS_PER_DEVICE if cap is None else cap

    def _safe_contained_id(self, jid):
        """True when jid is one contained folder name under SHARED (no separators, drive, dot or
        parent segments) that Windows resolves to the same folder, so writing
        SHARED/<jid>/status.json can never escape the shared folder and can never collide with a
        sibling folder (a trailing dot or a reserved device name is refused)."""
        if not isinstance(jid, str) or not jid or jid in (".", "..") or jid != jid.strip():
            return False
        if len(jid) > 255:
            return False  # NTFS component limit: longer names are not a safe folder under SHARED
        if any(ch in jid for ch in ("/", "\\", ":", "\x00", "?", "*", "<", ">", "|", "\"")):
            return False  # separators, drive colon, NUL and every Windows-invalid path character
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in jid):
            return False  # control characters are not a valid Windows folder name
        if jid.endswith("."):
            return False  # Windows strips a trailing period: "job." would alias "job"
        if jid.split(".", 1)[0].upper() in RESERVED_WIN_NAMES:
            return False  # CON, NUL, COM1 ... map to devices, not a folder under SHARED
        try:
            root = SHARED.resolve()
            (root / jid).resolve().relative_to(root)
        except (OSError, ValueError):
            return False
        return True

    def _fail_invalid_job(self, c, j):
        """Fail a launch whose job id is not a safe key/path segment. For a contained folder id it
        fails through fail_job() so status.json and the notice are written; for ids that could
        escape SHARED it writes no job-dir files but still saves state and sends the notice."""
        why = "invalid job id"
        jid = j.get("id")
        if self._safe_contained_id(jid):
            self.fail_job(c, j, why)
            return
        j["state"] = "failed"
        j["reason"] = why
        j["ended"] = time.time()
        if not isinstance(j.get("history"), list):
            j["history"] = []
        j["history"].append({"t": time.time(), "event": "failed", "why": why})
        log(f"LAUNCH-REFUSED invalid job id {jid!r}")
        notify_thread(c, f"[device-router] FAILED {j.get('title')}: {why}", j)
        self.save()

    def _prepare_launch(self, c, j, name):
        """Validate and prepare one launch (checks, retry supersede, key). No push, no state=running yet."""
        dev = c["devices"].get(name)
        if not isinstance(dev, dict):
            log(f"LAUNCH-REFUSED unknown or malformed device {name} for {j.get('id')}")
            return None
        if is_forbidden_alias(name, dev.get("ssh"), dev.get("hostname")):
            log(f"LAUNCH-REFUSED forbidden device {name} for {j.get('id')}")
            return None
        if dev.get("local"):
            log(f"LAUNCH-REFUSED local device {name} for {j.get('id')} (runs on the head NUC 1)")
            return None
        if self.is_head(name, dev):
            log(f"LAUNCH-REFUSED head device {name} for {j.get('id')}")
            return None
        if not has_remote_ssh(dev):
            log(f"LAUNCH-REFUSED malformed device {name} (no ssh target) for {j.get('id')}")
            return None
        jid = j.get("id")
        contained = self._safe_contained_id(jid)
        if j.get("state") == "dropped":
            j["state"] = "dropped"
            if contained:
                self.jstatus(j)
            else:
                # An escaping id never touches the job folder; still persist the state.
                self.save()
            return None
        if contained and (SHARED / jid / "DROPPED.md").exists():
            # Honor a DROPPED.md marker before the invalid-id failure for any contained folder.
            j["state"] = "dropped"
            self.jstatus(j)
            return None
        if not valid_job_key(jid) or not contained:
            # Fail closed before any launch or job-dir write: an id that is not a safe contained
            # folder (including a SHARED/<id> symlink or junction resolved outside SHARED) never
            # launches and never gets status.json written.
            self._fail_invalid_job(c, j)
            return None
        review_launch = bool(j.get("review_loop_pending"))
        cap = int(c.get("max_attempts", 2))
        old_attempt = int(j.get("attempt", 0))
        old_counted = int(j.get("counted_attempts", 0))
        if not review_launch and old_counted >= cap:
            self.fail_job(c, j, f"max attempts ({cap}) reached")
            return None
        old_key = j.get("key")
        attempt_total = old_attempt + 1
        new_key = f"{j['id']}__a{attempt_total}"
        need_kill = bool(old_key and j.get("state") != "running" and old_key != new_key)
        need_record = need_kill and j.get("superseded_key") != old_key
        if need_kill:
            # Retry replaces: kill any still-live previous attempt. The kill is retried on every launch
            # while the old key is being replaced, even if a previous kill failed.
            try:
                old_j = dict(j); old_j["key"] = old_key
                pid = self.live_pid(old_j)
                if pid:
                    kill_pid(j.get("device"), c.get("devices", {}).get(j.get("device"), {}), pid)
            except Exception as e:
                log(f"SUPERSEDE-KILL-ERR {j['id']}: {e!r}")
        if need_record:
            # Mark it superseded in status.json and history once per old key.
            j["superseded_key"] = old_key
            self.mark_attempt(j, old_key, "superseded", {"reason": "replaced by new attempt", "ended": time.time()})
            j["history"].append({"t": time.time(), "event": "superseded", "key": old_key, "why": "replaced by new attempt"})
            self.jstatus(j)
        return {"key": new_key, "attempt": attempt_total, "old_counted": old_counted,
                "review_launch": review_launch}

    def _reserve_for_job(self, c, j, name):
        """Hold one job's admitted RAM on `name` until it leaves running or the drop is observed."""
        if not hasattr(self, "reserved_gb"):
            self.reserved_gb = {}
        if not hasattr(self, "job_res_gb"):
            self.job_res_gb = {}
        self._release_job_reservation(j)  # a re-launch after requeue never double counts
        amt = self._effective_job_ram_gb(c, name)
        self.job_res_gb[j.get("id")] = {"device": name, "gb": amt, "t": time.time()}
        self.reserved_gb[name] = self.reserved_gb.get(name, 0.0) + amt

    def _release_job_reservation(self, j):
        """Release the outstanding reservation held for one job (job id or job dict)."""
        ledger = getattr(self, "job_res_gb", None)
        if not ledger:
            return 0.0
        jid = j.get("id") if isinstance(j, dict) else j
        ent = ledger.pop(jid, None)
        if not ent:
            return 0.0
        name = ent.get("device")
        try:
            amt = float(ent.get("gb") or 0.0)
        except (TypeError, ValueError):
            amt = 0.0
        if not math.isfinite(amt) or amt < 0:
            amt = 0.0
        if name and amt > 0:
            res = getattr(self, "reserved_gb", None)
            if res is None:
                res = {}
                self.reserved_gb = res
            left = max(0.0, res.get(name, 0.0) - amt)
            if left > 1e-9:
                res[name] = left
            else:
                res.pop(name, None)
        return amt

    def _consume_job_reservations(self, name, amount):
        """Reduce per-job outstanding reservations FIFO by a free-RAM drop already released."""
        ledger = getattr(self, "job_res_gb", None)
        if not ledger or amount <= 0:
            return
        left = float(amount)
        for jid, ent in list(ledger.items()):
            if ent.get("device") != name:
                continue
            try:
                gb = float(ent.get("gb") or 0.0)
            except (TypeError, ValueError):
                gb = 0.0
            if not math.isfinite(gb) or gb < 0:
                gb = 0.0
            take = min(gb, left)
            if take <= 0:
                continue
            gb -= take
            left -= take
            if gb <= 1e-9:
                ledger.pop(jid, None)
            else:
                ent["gb"] = gb
            if left <= 1e-9:
                break

    def _reconcile_job_reservations(self):
        """Drop reservations for jobs that are no longer running, and expire any entry older
        than RESERVATION_TTL_S (memory that never appeared in a reading must not stay held
        forever when jobs use less than their admitted size)."""
        ledger = getattr(self, "job_res_gb", None)
        if not ledger:
            return
        jobs = getattr(self, "jobs", {}) or {}
        now = time.time()
        for jid in list(ledger.keys()):
            j = jobs.get(jid)
            ent = ledger.get(jid) or {}
            t = ent.get("t")
            # A missing, non-numeric or non-finite timestamp cannot prove the entry is fresh, so
            # treat it as expired: a corrupted persisted entry must never hold a reservation forever.
            try:
                tf = float(t)
                expired = ((not math.isfinite(tf)) or (now - tf) > RESERVATION_TTL_S
                           or tf > now + 5.0)
            except (TypeError, ValueError):
                expired = True
            if j is None or j.get("state") != "running" or expired:
                self._release_job_reservation(jid)

    def _commit_launch(self, c, j, name, prep, notify=True):
        """After a successful brief push: mark the job running and record the launch."""
        key = prep["key"]
        review_launch = prep["review_launch"]
        j["attempt"] = prep["attempt"]
        if review_launch:
            j["review_loop_pending"] = False
        else:
            j["counted_attempts"] = prep["old_counted"] + 1
        j.update({"state": "running", "device": name, "key": key, "started": time.time(), "last_progress": time.time()})
        j.pop("stalled", None)
        j.pop("stall_flagged", None)
        j.pop("stall_flag_act", None)
        self.mark_attempt(j, key, "running", {"attempt": j["attempt"], "device": name, "started": time.time()})
        j["history"].append({"t": time.time(), "event": "start", "device": name, "key": key,
                             "ram": (self.reports.get(name) or {}).get("ram"),
                             "counted_attempt": j.get("counted_attempts"), "review_loop": review_launch})
        self.last_launch[name] = time.time()
        self._reserve_for_job(c, j, name)
        self.jstatus(j); self.save()
        log(f"START {j['id']} on {name} (key {key}, difficulty {j['difficulty']}, RAM {(self.reports.get(name) or {}).get('ram')}%, "
            f"counted_attempt={j.get('counted_attempts')}, review_loop={review_launch})")
        if notify:
            slack(c, f"[device-router] START {j['title']} on {name.upper()} ({j['difficulty']}, attempt {j.get('counted_attempts')})", j)

    def launch(self, c, j, name):
        dev = c["devices"].get(name) or {}
        prep = self._prepare_launch(c, j, name)
        if not prep:
            return False
        if not push_brief(name, dev, prep["key"], SHARED / j["id"] / "brief.md"):
            # Drop only the cached report: reservations of jobs already launched on this worker
            # stay held until an observed free-RAM drop against a real report releases them.
            self._drop_report(name)
            if not hasattr(self, "dropped_reports"):
                self.dropped_reports = set()
            self.dropped_reports.add(name)
            return False
        self._commit_launch(c, j, name, prep)
        return True

    def launch_batch(self, c, assignments):
        """Launch every piece in `assignments` [(job, device)] in ONE concurrent pass.

        All brief pushes run in parallel threads (each push runs its scp then ssh step sequentially; at
        most MAX_PUSH_PER_DEVICE at once per worker so OpenSSH MaxStartups 10 is not flooded), then each
        successful push is committed on its own (one commit error never blocks the rest), then the START
        notifications are sent one at a time after the commits, never from concurrent threads (slack()
        shares session/retry state). No per-piece sleep or RAM read happens here: the caller re-reads
        live RAM once per worker after the whole batch returns.
        Returns the number of pieces launched.
        """
        self._batch_failed = []  # reset first: an early return must never leave the previous batch's ids
        self._batch_failed_devices = []
        items = []
        for j, name in assignments:
            prep = self._prepare_launch(c, j, name)
            if prep:
                items.append((j, name, c["devices"].get(name) or {}, prep))
        if not items:
            return 0
        t0 = time.monotonic()

        def _push(it):
            j, name, dev, prep = it
            try:
                return bool(push_brief(name, dev, prep["key"], SHARED / j["id"] / "brief.md"))
            except Exception as e:
                log(f"PUSH-ERR {j.get('id')} -> {name}: {e!r}")
                return False

        sems = {}
        for _j, name, _dev, _prep in items:
            sems.setdefault(name, threading.Semaphore(MAX_PUSH_PER_DEVICE))

        def _bounded_push(it):
            with sems[it[1]]:
                return _push(it)

        if len(items) == 1:
            oks = [_push(items[0])]
        else:
            with ThreadPoolExecutor(max_workers=min(len(items), 32)) as ex:
                oks = list(ex.map(_bounded_push, items))
        launched = []
        failed = []
        failed_devs = set()
        for (j, name, dev, prep), ok in zip(items, oks):
            if ok:
                try:
                    self._commit_launch(c, j, name, prep, notify=False)
                except Exception as e:
                    # The brief is already on the worker. Do the same bookkeeping in a guarded way and
                    # persist it, so a restart can never leave the job queued for a second dispatch.
                    # The START notice is emitted after the loop for every pushed piece (this fallback
                    # is still added to `launched`), so an operator still sees the piece start.
                    log(f"COMMIT-ERR {j.get('id')} -> {name}: {e!r}")
                    try:
                        j["attempt"] = prep["attempt"]
                        if prep["review_launch"]:
                            j["review_loop_pending"] = False
                        else:
                            j["counted_attempts"] = prep["old_counted"] + 1
                        j.update({"state": "running", "device": name, "key": prep["key"],
                                  "started": time.time(), "last_progress": time.time()})
                        for k in ("stalled", "stall_flagged", "stall_flag_act"):
                            j.pop(k, None)
                        j["history"].append({"t": time.time(), "event": "start", "device": name,
                                             "key": prep["key"], "commit_error": repr(e)[:120]})
                        self.last_launch[name] = time.time()
                        self._reserve_for_job(c, j, name)
                        self.jstatus(j)
                    except Exception as e2:
                        log(f"COMMIT-ERR bookkeeping failed for {j.get('id')}: {e2!r}")
                    try:
                        self.save()
                    except Exception as e2:
                        log(f"COMMIT-ERR save failed for {j.get('id')}: {e2!r}")
                launched.append((j, name))
            else:
                self._drop_report(name)
                if not hasattr(self, "dropped_reports"):
                    self.dropped_reports = set()
                self.dropped_reports.add(name)
                failed.append(j["id"])
                failed_devs.add(name)
        self._batch_failed = failed
        self._batch_failed_devices = sorted(failed_devs)
        if launched:
            if len(launched) == 1:
                j, name = launched[0]
                try:
                    slack(c, f"[device-router] START {j['title']} on {name.upper()} ({j['difficulty']}, attempt {j.get('counted_attempts')})", j)
                except Exception as e:
                    log(f"SLACK-ERR {j.get('id')}: {e!r}")
            else:
                # Serialized on purpose: slack() shares session/retry state, so it is never called
                # from concurrent threads; a failed notice is logged and never blocks the batch.
                for j, name in launched:
                    try:
                        slack(c, f"[device-router] START {j['title']} on {name.upper()} ({j['difficulty']}, attempt {j.get('counted_attempts')})", j)
                    except Exception as e:
                        log(f"SLACK-ERR {j.get('id')}: {e!r}")
        by_dev = {}
        for _j, name in launched:
            by_dev[name] = by_dev.get(name, 0) + 1
        log(f"BATCH-PASS launched {len(launched)}/{len(items)} in {int((time.monotonic() - t0) * 1000)}ms "
            f"concurrent across {by_dev or 'no worker'}")
        return len(launched)

    def requeue(self, c, j, why):
        self._release_job_reservation(j)
        if PAUSED.exists():
            self.pause_job(c, j, why)
            return
        if j.get("state") == "dropped" or (SHARED / j["id"] / "DROPPED.md").exists():
            j["state"] = "dropped"
            j["reason"] = why
            j["ended"] = time.time()
            self.jstatus(j)
            return
        j["retries"] = int(j.get("retries", 0)) + 1
        j["history"].append({"t": time.time(), "event": "requeue", "why": why, "device": j.get("device")})
        cap = int(c.get("max_attempts", 2))
        counted = int(j.get("counted_attempts", 0))
        if counted >= cap:
            j["state"] = "failed"
            j["reason"] = why
            j["ended"] = time.time()
            j["history"].append({"t": time.time(), "event": "failed", "why": why, "device": j.get("device")})
            log(f"FAILED {j['id']} ({why}), max attempts ({cap}) reached")
            notify_thread(c, f"[device-router] FAILED {j['title']} on {str(j.get('device')).upper()}: {why} (max {cap} attempts reached)", j)
        else:
            j["state"] = "queued"
            j["review_loop_pending"] = False
            log(f"REQUEUE {j['id']} ({why}) retry {j['retries']} counted_attempts={counted}/{cap}")
        self.jstatus(j)

    def pending_holds(self, name, key, rep):
        """True when a pending name in a worker report belongs to a still-running attempt for this
        key, so the job is not requeued into a duplicate dispatch. The router's own latest attempt
        for the key decides; a terminal latest attempt is dead evidence and not a hold. Pending
        names never project RAM and never affect can_take/pick; routing stays on the live RAM
        reading under the 92% gate."""
        key = str(key or "").strip()
        if not key:
            return False
        owner = None
        for j in self.jobs.values():
            keys = [j.get("key")] + [a.get("key") for a in (j.get("attempts") or [])]
            if key in [k for k in keys if k]:
                owner = j
                break
        if owner is None or owner.get("state") != "running" or owner.get("key") != key:
            return False
        dead = {"done", "failed", "cancelled", "superseded", "ready-for-qa", "review-failed",
                "dropped", "parked", "needs-fix", "blocked"}
        last = None
        for a in (owner.get("attempts") or []):
            if a.get("key") == key:
                last = a
        if last is not None:
            return last.get("state") not in dead
        return True

    def kill_orphans(self, c):
        """Kill an old attempt still running on a worker after its job was requeued (for example
        after a short offline blip), so it cannot duplicate work or overwrite the new attempt's
        results. Runs only while not paused."""
        for j in list(self.jobs.values()):
            o = j.get("orphan")
            if not isinstance(o, dict):
                continue
            name, key = o.get("device"), o.get("key")
            rep = self.reports.get(name)
            if rep is None:
                continue  # worker still unreachable; try again on a later tick
            js = (rep.get("jobs") or {}).get(key)
            if isinstance(js, dict) and js.get("state") == "running":
                dev = c["devices"].get(name, {})
                kill_pid(name, dev, js.get("pid"))
                log(f"ORPHAN-KILL {j['id']} on {name} key={key} pid={js.get('pid')}")
                j.setdefault("history", []).append({"t": time.time(), "event": "orphan-kill",
                                                    "device": name, "key": key})
            j.pop("orphan", None)

    def resume_paused(self, c):
        """Move jobs paused by a Boss pause back to work once PAUSED is gone: back to running
        when the worker job is still running, otherwise back to queued so it is dispatched again."""
        resumed = []
        for j in self.jobs.values():
            if j.get("state") != "paused":
                continue
            name = j.get("device")
            rep = self.reports.get(name) if name else None
            js = ((rep or {}).get("jobs") or {}).get(j.get("key")) if isinstance(rep, dict) else None
            if isinstance(js, dict) and js.get("state") == "running":
                j["state"] = "running"
            else:
                j["state"] = "queued"
            j.pop("paused_at", None)
            j.pop("paused_reason", None)
            j.setdefault("history", []).append({"t": time.time(), "event": "resumed",
                                                "device": name, "key": j.get("key")})
            resumed.append(j["id"])
        if resumed:
            log(f"RESUMED {len(resumed)} paused job(s): {', '.join(resumed)}")
        return resumed

    def collect(self, c):
        if not PAUSED.exists():
            self.kill_orphans(c)
        for j in list(self.jobs.values()):
            if j["state"] != "running":
                continue
            name = j["device"]; dev = c["devices"].get(name, {})
            if not isinstance(dev, dict):
                dev = {}
            rep = self.reports.get(name)
            if rep is not None and rep.get("held"):
                # Held snapshot: an old reading kept only for presence hysteresis. It may predate the
                # launch and not list the job. Never reconcile, requeue or relaunch from stale data.
                continue
            if rep is None:
                if PAUSED.exists():
                    continue
                since = self.down_since.setdefault(name, time.time())
                if time.time() - since > c["offline_requeue_s"]:
                    j["orphan"] = {"device": name, "key": j["key"]}
                    self.requeue(c, j, f"{name} offline")
                continue
            js = rep["jobs"].get(j["key"])
            if js is None:
                if PAUSED.exists():
                    continue
                pending = rep.get("pending")
                if (isinstance(pending, list) and j["key"] in pending
                        and self.pending_holds(name, j["key"], rep)):
                    continue
                if time.time() - j["started"] > 120:
                    self.requeue(c, j, "job vanished on worker")
                continue
            st = js.get("state")
            if st == "running":
                if PAUSED.exists():
                    continue  # paused: let the job reach its checkpoint; no stall/timeout kill
                now = time.time()
                act = float(js.get("last_activity") or 0)
                # Local devices are refused policy-wide, so a running job is always remote and its
                # liveness comes from the worker report (no local job_liveness fallback path).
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
                    kill_pid(name, dev, pid)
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
                    kill_pid(name, dev, js.get("pid"))
                    self.requeue(c, j, "timeout")
                elif now - j.get("last_progress", 0) > c["slack"].get("progress_min", 10) * 60:
                    j["last_progress"] = now
                    mins = int((now - j["started"]) / 60)
                    slack(c, f"[device-router] still running {j['title']} on {name.upper()} ({mins} min)", j)
                continue
            dest = SHARED / j["id"]
            pulled = pull_results(name, dev, j["key"], dest)
            if not pulled:
                log(f"COLLECT-PULL-INCOMPLETE {j['id']} from {name} key={j['key']} (some result files missing)")
            out = (dest / "output.txt").read_text(encoding="utf-8", errors="replace").strip() if (dest / "output.txt").exists() else ""
            if st == "done" and out:
                j.update({"ended": time.time(), "exit": js.get("exit")})
                j["history"].append({"t": time.time(), "event": "done", "device": name})
                self.mark_attempt(j, j["key"], "done", {"ended": time.time()})
                j["state"] = "needs-review" if j["review"] else "done"
                self._release_job_reservation(j)
                log(f"DONE {j['id']} on {name} in {int(j['ended'] - j['started'])}s -> {j['state']}")
                slack(c, f"[device-router] DONE {j['title']} on {name.upper()} in {int((j['ended'] - j['started']) / 60)} min"
                         + (" - waiting for Hermes self-review" if j["review"] else "") + f"\nResult: C:\\AI\\shared\\jobs\\{j['id']}", j)
                self.jstatus(j)
                continue
            if PAUSED.exists():
                self.pause_job(c, j, f"hustle paused; worker state={st} exit={js.get('exit')}")
                continue
            if is_dead_dispatch(st, js.get("exit"), out):
                # Fail fast: the gateway-down signature gets state needs-fix on the first dead attempt,
                # but only after a short grace so a lagging or failed result pull is not treated as final.
                pending = getattr(self, "dead_pending", None)
                if not isinstance(pending, dict):
                    pending = {}
                    self.dead_pending = pending
                first = pending.setdefault(j["id"], time.time())
                grace = float(c.get("dead_confirm_s", NEEDS_FIX_CONFIRM_S))
                if time.time() - first < grace:
                    log(f"DEAD-CONFIRM-WAIT {j['id']} on {name}: exit {js.get('exit')} no output yet; "
                        f"re-pulling results for {int(grace)}s before needs-fix")
                    continue
                pending.pop(j["id"], None)
                self.mark_needs_fix(c, j, st, js.get("exit"))
            else:
                # A live/ordinary failure clears the dead-dispatch grace timer so a later dead
                # attempt on the same job id gets its own full grace window.
                pending = getattr(self, "dead_pending", None)
                if isinstance(pending, dict):
                    pending.pop(j["id"], None)
                self.mark_attempt(j, j["key"], "failed", {"exit": js.get("exit"), "ended": time.time()})
                self.requeue(c, j, f"{st} exit={js.get('exit')}" + ("" if out else " (no output)"))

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
        self._release_job_reservation(j)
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
        # Fail fast: a failed review goes straight to needs-fix in one step, no fix loop and no parked wait.
        self.mark_needs_fix_review(c, j, f"{reviewer} {score}/10 (needs {pass_score})", kind="review",
                                   info={"reviewer": reviewer, "score": score, "pass_score": pass_score})

    def self_review(self, d):
        """Hermes self-review (Boss Dec 16 2026: Hermes reviews its own work on DeepSeek 1214; no Opus).
        Reads the self-score Hermes writes in result.md (or status.json 'self_score'). Returns (score, loops, note)."""
        score, loops, note = None, None, ""
        try:
            sj_ = d / "status.json"
            if sj_.exists():
                data = json.loads(sj_.read_text(encoding="utf-8", errors="replace"))
                v = data.get("self_score")
                if isinstance(v, (int, float)):
                    score = float(v)
                lv = data.get("self_loops", data.get("loops"))
                if isinstance(lv, (int, float)):
                    loops = int(lv)
        except Exception:
            pass
        txt = ""
        try:
            txt = (d / "result.md").read_text(encoding="utf-8", errors="replace")
        except Exception:
            pass
        if txt:
            pats = [
                r"(?im)^\s*(?:final\s+)?self[- _]?score\s*[:=]\s*\**\s*(\d+(?:\.\d+)?)\s*/\s*10",
                r"(?i)self[- _]?score\s*(?:of|is|:|=)?\s*\**\s*(\d+(?:\.\d+)?)\s*/\s*10",
                r"(?i)\**\s*(\d+(?:\.\d+)?)\s*/\s*10\**\s*self[- _]?score",
            ]
            if score is None:
                for pat in pats:
                    ms = re.findall(pat, txt)
                    if ms:
                        score = float(ms[-1])
                        break
            if loops is None:
                lm = re.findall(r"(?i)(\d+)\s+(?:logged\s+)?(?:self[- _]?review\s+)?loops", txt)
                if lm:
                    loops = max(int(x) for x in lm)
        if score is None:
            note = "no self-score found in result.md or status.json"
        return score, loops, note

    def review(self, c):
        """Self-review gate: no Opus / Claude / box reviewer is called. Pass needs self-score >= pass_score (9)."""
        rc_cfg = c.get("review") or {}
        if not rc_cfg.get("enabled"):
            return
        # Same normalization as sanitize_cfg(): pass_score >= 9 and min_loops >= 5 (ceil),
        # non-numeric resets to the shipped 9/5, positive overflow fails closed at 11.
        ps = _strict_num(rc_cfg.get("pass_score", 9))
        if ps is None:
            pass_score = 11 if _pos_overflow(rc_cfg.get("pass_score", 9)) else 9
        else:
            pass_score = int(max(9, math.ceil(ps)))
        mn = _strict_num(rc_cfg.get("min_loops", 5))
        if mn is None:
            min_loops = 11 if _pos_overflow(rc_cfg.get("min_loops", 5)) else 5
        else:
            min_loops = int(max(5, math.ceil(mn)))
        # Same normalization as sanitize_cfg() for max_loops: non-numeric or null resets to the
        # shipped 5, positive overflow clamps to the 10 ceiling, negative overflow clamps to 0.
        mx = _strict_num(rc_cfg.get("max_loops", 5))
        if mx is None:
            if _pos_overflow(rc_cfg.get("max_loops", 5)):
                max_loops = 10
            elif _neg_overflow(rc_cfg.get("max_loops", 5)):
                max_loops = 0
            else:
                max_loops = 5
        else:
            max_loops = int(max(0, min(10, math.floor(mx))))
        window_ok = max_loops >= min_loops
        if not window_ok:
            log(f"REVIEW-CONFIG window max_loops {max_loops} < min_loops {min_loops}: gate fails closed")
        for j in [x for x in self.jobs.values() if x["state"] == "needs-review"]:
            d = SHARED / j["id"]
            score, loops, note = self.self_review(d)
            if score is None:
                # Grace first: a missing result or self-score can be a lagging copy. Only after the wait
                # is a finished job with no self-score a failed check, and it never sits open in needs-review.
                waits = getattr(self, "selfreview_wait", None)
                if not isinstance(waits, dict):
                    waits = {}
                    self.selfreview_wait = waits
                first = waits.setdefault(j["id"], time.time())
                wait = float(rc_cfg.get("selfreview_wait_s", SELFREVIEW_WAIT_S))
                if time.time() - first < wait:
                    msg = f"waiting for Hermes self-score in result.md ({note or 'no self-score found'})"
                    if j.get("review_note") != msg:
                        j["review_note"] = msg
                        log(f"SELF-REVIEW-WAIT {j['id']}: {note}; grace {int(wait)}s before needs-fix")
                        self.jstatus(j)
                    continue
                waits.pop(j["id"], None)
                self.mark_needs_fix_review(c, j, note or "no self-score found", kind="check",
                                           info={"reviewer": "hermes-self"})
                continue
            if isinstance(getattr(self, "selfreview_wait", None), dict):
                self.selfreview_wait.pop(j["id"], None)
            loops_ok = loops is None or loops >= min_loops
            score_ok = 0 <= score <= 10 and score >= pass_score
            ok = score_ok and loops_ok and window_ok
            (d / "review.md").write_text(
                f"Reviewer: hermes-self (DeepSeek self-score)\n\nSelf-score: {score:g}/10\nLoops: {loops if loops is not None else 'not stated'}\n"
                f"Pass rule: self-score >= {pass_score}, at least {min_loops} loops and min_loops <= max_loops ({min_loops}/{max_loops}).\n"
                f"Verdict: {'PASS' if ok else 'FAIL'}\n", encoding="utf-8")
            j["history"].append({"t": time.time(), "event": "review", "reviewer": "hermes-self", "score": score, "loops": loops})
            j["review_score"] = score
            j.pop("review_note", None)
            if ok:
                j["state"] = "ready-for-qa"
                slack(c, f"[device-router] SELF-REVIEW PASS {j['title']}: Hermes self-score {score:g}/10 - ready for Retard QA", j)
                log(f"SELF-REVIEW {j['id']}: {score:g}/10 loops={loops} -> ready-for-qa")
                self.jstatus(j)
                continue
            parts = []
            if not score_ok:
                if 0 <= score <= 10:
                    parts.append(f"self-score {score:g}/10 below {pass_score}/10")
                else:
                    parts.append(f"self-score {score:g}/10 out of range (need 0..10)")
            if not loops_ok:
                parts.append(f"only {loops} loops (<{min_loops})")
            if not window_ok:
                parts.append(f"review window max_loops {max_loops} < min_loops {min_loops}")
            why = ", ".join(parts) or "self-review failed"
            # Fail fast: one step to needs-fix. No fix-loop requeue, no parked drop that waits on a person.
            self.mark_needs_fix_review(c, j, why, kind="review",
                                       info={"reviewer": "hermes-self", "score": score, "loops": loops,
                                             "pass_score": pass_score, "min_loops": min_loops})

    # ---- main loop ----------------------------------------------------------------------------------------
    def _set_report(self, name, rep, total_hint=None):
        """Store a fresh live report and release reservations by the free-RAM drop it shows.

        A job launched a moment ago is admitted memory on paper (reserved_gb) until a later live
        reading shows free RAM has dropped; that observed drop releases the same amount of
        reservation, so real memory is never counted twice and the 1.2 GB reserve is never crossed.
        total_hint is the device's ram_total_gb (same hint admission_sizing uses) so a percent-only
        report on an 8 GB or 32 GB worker derives free GB on the right total.
        """
        if not hasattr(self, "reserved_gb"):
            self.reserved_gb = {}
        if rep is None:
            self._drop_report(name)
            return
        if not hasattr(self, "last_free_gb"):
            self.last_free_gb = {}
        if not hasattr(self, "last_free_meta"):
            self.last_free_meta = {}
        # Only a real, usable report can release reservations, measured against the last usable
        # free-RAM reading on this worker (kept across dropped or unusable reports).
        if report_has_ram_reading(rep):
            hint = total_hint
            if hint is None:
                try:
                    dev = (cfg().get("devices", {}) or {}).get(name) or {}
                    hint = dev.get("ram_total_gb")
                except Exception:
                    hint = None
            total, nf = report_mem_gb(rep, hint)
            src = "bytes" if _explicit_free_gb(rep) is not None else "pct"
            base = self.last_free_gb.get(name)
            base_meta = self.last_free_meta.get(name) or {}
            if base is None:
                prev = self.reports.get(name)
                if prev is not None and report_has_ram_reading(prev):
                    prev_total, base = report_mem_gb(prev, hint)
                    prev_src = "bytes" if _explicit_free_gb(prev) is not None else "pct"
                    base_meta = {"total": prev_total, "src": prev_src}
            if base is not None and not base_meta:
                # Unknown baseline basis (legacy/manual state): do not release against it; the
                # current reading becomes the new same-basis baseline.
                base = None
            if base is not None:
                # Keep both sides of the drop on the same total-RAM basis: a percent-derived
                # baseline is rescaled when the device total/hint changes; an explicit-bytes
                # baseline is already absolute GB.
                old_total = base_meta.get("total")
                try:
                    old_total = float(old_total) if old_total is not None else None
                except (TypeError, ValueError):
                    old_total = None
                if (old_total and old_total > 0 and abs(old_total - total) > 1e-9
                        and base_meta.get("src") == "pct"):
                    base = max(0.0, min(total, base * total / old_total))
                    base_meta = {"total": total, "src": "pct"}
            drop = 0.0
            if not hasattr(self, "observed_job_gb"):
                self.observed_job_gb = {}
            if not hasattr(self, "cal_anchor"):
                self.cal_anchor = {}
            rep_at = None
            try:
                rep_at = float(rep.get("at"))
                if not math.isfinite(rep_at) or rep_at <= 0:
                    rep_at = None
            except (TypeError, ValueError):
                rep_at = None
            ledger_now = getattr(self, "job_res_gb", None) or {}
            if base is not None and self.reserved_gb.get(name, 0.0) > 0:
                cur = self.reserved_gb.get(name, 0.0)
                drop = max(0.0, base - nf)
                released = min(cur, drop)
                if released > 0:
                    left = max(0.0, cur - released)
                    if left > 1e-9:
                        self.reserved_gb[name] = left
                    else:
                        self.reserved_gb.pop(name, None)
                    self._consume_job_reservations(name, released)
            # A usable reading taken JOB_WARMUP_S or more after a job's launch already includes that
            # job's real memory in free RAM, so its leftover reservation is released in full.
            if rep_at is not None:
                for jid, ent in list(ledger_now.items()):
                    if ent.get("device") != name:
                        continue
                    try:
                        lt = float(ent.get("t") or 0)
                    except (TypeError, ValueError):
                        continue
                    if lt + JOB_WARMUP_S <= rep_at:
                        self._release_job_reservation(jid)
            # Calibrate the admitted per-job RAM from steady-state readings only: when no
            # reservation is outstanding (every launched job's memory is already in free RAM),
            # compare free RAM and running job count with the previous such reading. A default
            # 0.35 GB reservation against jobs that really use ~0.1-0.15 GB stopped a burst
            # several points below the 92% gate; the measured EWMA (times a margin) fills it.
            # Early readings during process start-up are skipped (memory still ramping in).
            if self.reserved_gb.get(name, 0.0) <= 1e-9:
                running_now = 0
                for j in (getattr(self, "jobs", {}) or {}).values():
                    if j.get("state") == "running" and j.get("device") == name:
                        running_now += 1
                anchor = self.cal_anchor.get(name)
                if not isinstance(anchor, dict):
                    self.cal_anchor[name] = {"free": nf, "running": running_now}
                else:
                    djobs = running_now - int(anchor.get("running") or 0)
                    dfree = float(anchor.get("free") or nf) - nf
                    if djobs > 0 and dfree > 0:
                        sample = min(1.0, max(JOB_CAL_MIN_GB, dfree / float(djobs)))
                        old = self.observed_job_gb.get(name)
                        try:
                            old = float(old)
                            if not math.isfinite(old) or old <= 0:
                                old = None
                        except (TypeError, ValueError):
                            old = None
                        self.observed_job_gb[name] = sample if old is None else round(0.5 * old + 0.5 * sample, 4)
                    self.cal_anchor[name] = {"free": nf, "running": running_now}
            # The baseline never rises while reservations are still outstanding: a free-RAM rise
            # must not let a later fall release the same reservation again (RAM oscillation).
            still = self.reserved_gb.get(name, 0.0)
            if still > 0 and base is not None:
                if base <= nf:
                    self.last_free_gb[name] = base
                    self.last_free_meta[name] = base_meta or {"total": total, "src": src}
                else:
                    self.last_free_gb[name] = nf
                    self.last_free_meta[name] = {"total": total, "src": src}
            else:
                self.last_free_gb[name] = nf
                self.last_free_meta[name] = {"total": total, "src": src}
        self.reports[name] = rep

    def _drop_report(self, name):
        """Drop only the cached live report; never pop reserved_gb.

        Failure paths (push_brief failure, batch failure, failed worker read) use this so the
        reservations of already-launched jobs stay held. reserved_gb is released only by an
        observed free-RAM drop in _set_report against a real, usable report.
        """
        if not hasattr(self, "reserved_gb"):
            self.reserved_gb = {}
        self.reports.pop(name, None)

    def refresh_reports(self, c, names=None, only_alive=False, wait_candidates=False, timeout_s=None):
        """Read live worker reports in parallel (one thread per device, never sequential SSH).

        Refused devices (forbidden/head/local/malformed/ssh-less) are never probed; a disabled
        device is only probed while it still owns a running job, so its result is collected.
        Mid-wait reads (only_alive=True) skip devices already known not alive (stored not-alive report or in
        down_since) and re-read an unknown worker at most once: a None answer lands in down_since, so later
        wait passes skip it. wait_candidates is kept for callers; the refused filter above already skips the
        head and forbidden devices that can never take a job. timeout_s bounds how long a mid-wait read may
        wait for replies so a slow worker cannot stall the tick past the wait deadline; replies that arrive
        after it are discarded.
        """
        for gone in set(self.reports) - set(c["devices"]):
            # Device removed from config: drop its stale report and start the offline clock.
            self.reports.pop(gone, None)
            self.down_since.setdefault(gone, time.time())
        # Device-level cleanup runs for every configured device, independent of the names/only_alive
        # probe filter: refused devices never keep a stale report, and an idle disabled device never
        # keeps a stale reading.
        for name, dev in c["devices"].items():
            refused = (not isinstance(dev, dict)
                       or is_forbidden_alias(name, dev.get("ssh"), dev.get("hostname"))
                       or self.is_head(name, dev) or bool(dev.get("local"))
                       or not has_remote_ssh(dev))
            if refused:
                self.reports.pop(name, None)
                self.down_since.setdefault(name, time.time())
            elif dev.get("disabled") and not any(j.get("state") == "running" and j.get("device") == name
                                                 for j in self.jobs.values()):
                self.reports.pop(name, None)
        if names is None:
            names = list(c["devices"])  # disabled devices are filtered in the probe loop below
        else:
            names = list(names)
        if only_alive:
            dead = getattr(self, "dead_polls", None)
            if dead is None:
                dead = set(); self.dead_polls = dead
            # dead_polls: devices that already failed a poll this process. A mid-wait read skips them so an
            # offline worker is read once, not every wait pass; normal tick polls still check every device.
            names = [n for n in names
                     if n not in self.down_since and n not in dead
                     and not (n in self.reports and not (self.reports.get(n) or {}).get("worker_alive"))]
        probe = []
        for name in names:
            dev = c["devices"].get(name)
            refused = (not isinstance(dev, dict)
                       or is_forbidden_alias(name, dev.get("ssh"), dev.get("hostname"))
                       or self.is_head(name, dev) or bool(dev.get("local"))
                       or not has_remote_ssh(dev))
            if refused:
                # Never probe these devices (their stale report was dropped in the cleanup above).
                continue
            if dev.get("disabled") and not any(j.get("state") == "running" and j.get("device") == name
                                               for j in self.jobs.values()):
                # Idle disabled device: no probe (could block a tick on a dead worker); a disabled
                # device that still owns a running job is probed so that job is collected normally.
                continue
            probe.append(name)

        def _one(name):
            return name, report(name, c["devices"].get(name, {}))

        if not probe:
            got = []
        elif len(probe) == 1 and timeout_s is None:
            got = [_one(probe[0])]
        elif timeout_s is not None:
            # Bounded read: do not wait past timeout_s; unfinished replies are ignored, not applied.
            ex = ThreadPoolExecutor(max_workers=len(probe))
            try:
                futs = [ex.submit(_one, n) for n in probe]
                done, _pending = wait_futures(futs, timeout=max(0.0, float(timeout_s)))
                got = [f.result() for f in futs if f in done]
            finally:
                ex.shutdown(wait=False, cancel_futures=True)
        elif len(probe) > 1:
            with ThreadPoolExecutor(max_workers=len(probe)) as ex:
                got = list(ex.map(_one, probe))
        else:
            got = []
        # A single slow or failed SSH poll must not flip a busy but healthy worker to offline: keep the
        # last good report and only mark the device offline after offline_after_failed_polls failures in a row.
        fails_all = getattr(self, "report_fails", None)
        if fails_all is None:
            fails_all = {}; self.report_fails = fails_all
        max_fails = max(1, int(c.get("offline_after_failed_polls", 3) or 3))
        for name, rep in got:
            if rep is None:
                fails_all[name] = fails_all.get(name, 0) + 1
                dead = getattr(self, "dead_polls", None)
                if dead is None:
                    dead = set(); self.dead_polls = dead
                dead.add(name)
                if fails_all[name] >= max_fails:
                    # Same branch as the reports.pop: down_since (read by the offline requeue and any
                    # down gate) starts only when the worker is actually marked offline, never on poll 1.
                    self.down_since.setdefault(name, time.time())
                    self._drop_report(name)
                    getattr(self, "dropped_reports", set()).discard(name)
                else:
                    # Hysteresis hold: keep the last good reading so the worker stays shown online
                    # through a slow poll. Never rewrite "at": it stays the real reading time, and the
                    # snapshot is marked held so can_take and job reconciliation treat it as unconfirmed.
                    held = self.reports.get(name)
                    if isinstance(held, dict):
                        if "reading_at" not in held:
                            held["reading_at"] = held.get("at", 0)
                        held["held"] = True
            else:
                fails_all.pop(name, None)
                self.down_since.pop(name, None)
                getattr(self, "dead_polls", set()).discard(name)
                rep.setdefault("reading_at", rep.get("at", time.time()))
                rep.pop("held", None)
                getattr(self, "dropped_reports", set()).discard(name)
                hint = ((c.get("devices", {}) or {}).get(name) or {}).get("ram_total_gb")
                self._set_report(name, rep, total_hint=hint)
        return got

    def has_live_worker(self, c, wait_for_finish=False, include_dropped=False):
        """True when a short wait for RAM to free makes sense for some alive worker under its config
        max_jobs cap.

        wait_for_finish=False (the default, used by the batch dispatch_ready wait loop): keeps the
        #80 gate-only rule unchanged -- any alive, eligible worker under its config cap counts, so
        the loop re-reads RAM after the wait and retries queued pieces.

        wait_for_finish=True (used by the one-at-a-time wait loop after a launch): a worker with zero
        running jobs cannot finish anything and a reading at/over the gate with no sized slot cannot
        open room, so it does NOT count unless running > 0 or a sized slot > 0. This stops the loop
        spinning for dispatch_wait_max_s after a launch.

        include_dropped=True also counts an eligible worker whose report was dropped by a failed push
        this tick: it is re-read once during the wait (never repeatedly), so a single worker whose first
        push failed can still take the next queued piece in the same tick."""
        dropped = getattr(self, "dropped_reports", set()) if include_dropped else set()
        for name, rep in self.reports.items():
            if not (rep or {}).get("worker_alive"):
                continue
            if self._eligible_wait_worker(c, name, rep=rep, wait_for_finish=wait_for_finish):
                return True
        for name in dropped:
            if name in self.reports:
                continue  # has a live report already checked above
            if self._eligible_wait_worker(c, name, rep=None, allow_dropped=True,
                                          wait_for_finish=wait_for_finish):
                return True
        return False

    def _eligible_wait_worker(self, c, name, rep=None, allow_dropped=False, wait_for_finish=False):
        if name not in c.get("devices", {}):
            return False  # device removed from live config
        dev = c.get("devices", {}).get(name) or {}
        if is_forbidden(name, dev) or str(name).lower() in FORBIDDEN_DEVICES or self.is_head(name, dev) or dev.get("disabled"):
            return False
        mj = self._config_job_cap(c, name)
        running = sum(1 for j in self.jobs.values() if j["state"] == "running" and j.get("device") == name)
        if mj is not None and running >= mj:
            return False
        if not wait_for_finish:
            # Earlier (#80 gate-only) behaviour for non-wait callers: alive and under the config cap.
            return True
        # wait_for_finish=True: only wait for a worker that can actually change in a short wait.
        if running > 0:
            if rep is None:
                return bool(allow_dropped)  # dropped report is re-read once during the wait
            # A running job can free room, but only when the report carries a usable RAM reading;
            # an unusable report cannot admit anything after the wait, so do not spin on it.
            return report_has_ram_reading(rep)
        if rep is not None:
            return bool(report_has_ram_reading(rep) and self._sizing(c, name, rep)["slots"] > 0)
        # wait_for_finish=True with zero running jobs and no cached report: nothing is known to
        # free or admit, so do not spin the wait loop on a dropped report (the caller's explicit
        # fallback refresh still re-reads once when it has launches to justify it).
        return False

    def _dispatch_one_at_a_time(self, c, live_cfg_from_file=False):
        """Default one-at-a-time dispatch (real_ram_only rule: dispatch_one_at_a_time = true).

        Room is judged on the fresh RAM reading only (never current + pending projection). After each launch the
        worker's RAM is read again before the next piece is considered. When no worker has room, a short wait loop
        re-reads memory until room opens or dispatch_wait_max_s passes, so the next piece leaves the moment memory
        frees instead of piling up in the queue.
        """
        wait_s = max(0.0, _num(c.get("dispatch_wait_s"), DISPATCH_WAIT_S))
        wait_max = min(max(0.0, _num(c.get("dispatch_wait_max_s"), DISPATCH_WAIT_MAX_S)), 30.0)
        deadline = time.monotonic() + wait_max
        launches = 0
        failed = set()  # jobs whose launch() failed this tick; never retried in a tight loop
        base_cfg = c

        def live_cfg():
            # Production tick() passes live_cfg_from_file=True so every pass re-reads config.json: a device
            # removed, disabled or given a lower gate during the wait takes effect at once. A direct caller
            # (a one-off dispatch_ready(cfg) in tests) keeps the config it passed.
            if not live_cfg_from_file:
                return base_cfg
            try:
                live = cfg()
            except Exception:
                return base_cfg
            return live if isinstance(live, dict) else base_cfg

        while True:
            c = live_cfg()
            if PAUSED.exists() or (BASE / "STOP").exists() or not c.get("enabled", True):
                return launches
            queued = sorted([x for x in self.jobs.values() if x["state"] == "queued"],
                            key=lambda x: x.get("queued_at", 0))
            if not queued:
                return launches
            placed = False
            for j in queued:
                if j["id"] in failed:
                    continue
                # Recheck the kill switch before every launch attempt: several slow failed launches in one
                # pass must not let a later job launch after STOP/PAUSED or enabled:false appears.
                c = live_cfg()
                if PAUSED.exists() or (BASE / "STOP").exists() or not c.get("enabled", True):
                    return launches
                name = self.pick(c, j)
                if not name:
                    continue
                if self.launch(c, j, name):
                    launches += 1
                    placed = True
                    rep = report(name, c["devices"].get(name, {}))  # fresh reading right after the launch
                    if rep:
                        rep.setdefault("reading_at", rep.get("at", time.time()))
                        rep.pop("held", None)
                        self._set_report(name, rep, total_hint=c["devices"].get(name, {}).get("ram_total_gb"))
                    else:
                        # One failed post-launch probe is the same hysteresis hold as refresh_reports:
                        # keep the old report as-is, never rewrite "at", and mark it held. Its reading_at
                        # stays before last_launch and held=True, so can_take keeps returning "settling"
                        # and collect skips the stale jobs snapshot until a fresh probe succeeds.
                        held = self.reports.get(name)
                        if isinstance(held, dict):
                            if "reading_at" not in held:
                                held["reading_at"] = held.get("at", 0)
                            held["held"] = True
                    break  # one piece at a time; next pass re-checks memory before sending another
                failed.add(j["id"])
            if placed:
                continue
            if all(j["id"] in failed for j in queued):
                return launches  # nothing left worth waiting for this tick
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return launches
            if wait_s <= 0:
                return launches
            if not self.has_live_worker(c, wait_for_finish=launches > 0, include_dropped=True):
                # A job might have finished since the last RAM read, so the cached at/over-gate
                # reading can be stale. Take one fresh reading and try the queued pieces again
                # before giving up on the wait (a worker with zero running jobs and a fresh
                # at/over-gate reading has nothing to wait for).
                if launches > 0:
                    left = deadline - time.monotonic()
                    if left <= 0:
                        return launches
                    c = live_cfg()
                    self.refresh_reports(c, only_alive=True, wait_candidates=True, timeout_s=left)
                    for j in queued:
                        if j["id"] in failed:
                            continue
                        if deadline - time.monotonic() <= 0:
                            return launches  # a slow refresh must not let a launch run past the deadline
                        c = live_cfg()
                        if PAUSED.exists() or (BASE / "STOP").exists() or not c.get("enabled", True):
                            return launches
                        name = self.pick(c, j)
                        if not name:
                            continue
                        if self.launch(c, j, name):
                            launches += 1
                            rep = report(name, c["devices"].get(name, {}))
                            self._set_report(name, rep, total_hint=c["devices"].get(name, {}).get("ram_total_gb"))
                            placed = True
                            break
                        failed.add(j["id"])
                    if placed:
                        continue
                return launches
            time.sleep(min(wait_s, remaining))  # never sleep past the wait deadline
            left = deadline - time.monotonic()
            if left <= 0:
                return launches
            self.refresh_reports(c, only_alive=True, wait_candidates=True, timeout_s=left)

    def dispatch_ready(self, c, live_cfg_from_file=False):
        """Dispatch queued pieces to whichever worker has room, using the live RAM reading and the 92% gate.

        Default (config batch_launch false or absent, matching the real_ram_only rule
        dispatch_one_at_a_time = true): pieces are dispatched one at a time; after each launch that worker's
        RAM is read again before the next launch decision, and only a real live reading at or above the 92%
        gate stops new launches. With config batch_launch true: each pass batches every eligible queued
        piece per worker into one concurrent launch_batch() (all pushes in parallel, one RAM reading per
        worker after the batch); if the real reading is still under 92% the next batch launches at once.
        Never adds pending/projected RAM and never applies an avoid lock. Admission subtracts the 1.2 GB
        reserve floor (and in-flight reservations) inside admission_sizing. When no
        worker has room, a short bounded wait re-reads memory so the next piece leaves the moment room opens
        instead of sitting queued.
        """
        if not c.get("batch_launch", False):
            return self._dispatch_one_at_a_time(c, live_cfg_from_file=live_cfg_from_file)
        wait_s = max(0.0, _num(c.get("dispatch_wait_s"), DISPATCH_WAIT_S))
        wait_max = min(max(0.0, _num(c.get("dispatch_wait_max_s"), DISPATCH_WAIT_MAX_S)), 30.0)
        deadline = time.monotonic() + wait_max
        launches = 0
        failed_ids = set()
        base_cfg = c
        last_good = [c]

        def live_cfg():
            # Production tick() passes live_cfg_from_file=True so every pass re-reads config.json: a device
            # removed, disabled or given a lower gate during the wait takes effect at once. A direct caller
            # (a one-off dispatch_ready(cfg) in tests) keeps the config it passed. A failed read keeps the
            # last good live config, not the stale start config.
            if not live_cfg_from_file:
                return base_cfg
            try:
                live = cfg()
            except Exception:
                return last_good[0]
            if isinstance(live, dict):
                last_good[0] = live
                return live
            return last_good[0]

        while True:
            c = live_cfg()
            if PAUSED.exists() or (BASE / "STOP").exists() or not c.get("enabled", True):
                return launches
            queued = sorted([x for x in self.jobs.values() if x["state"] == "queued"],
                            key=lambda x: x.get("queued_at", 0))
            if not queued:
                return launches
            # Batch every eligible queued piece for each worker in this pass (no RAM projection: use the live
            # reading we have, respecting only the RAM-sized admission (92% gate + 1.2 GB reserve) already checked by can_take).
            assignments = []
            extra = {}
            for j in queued:
                if j["id"] in failed_ids:
                    continue  # a push that already failed this tick waits for the next tick, no tight retry
                name = self._pick_in_batch(c, j, extra)
                if not name:
                    continue
                assignments.append((j, name))
                extra[name] = extra.get(name, 0) + 1
            if assignments:
                # Recheck the kill switch and config right before the launch: a STOP/PAUSED or enabled:false
                # that appeared while picking must stop the batch, and a changed device list must apply.
                c = live_cfg()
                if PAUSED.exists() or (BASE / "STOP").exists() or not c.get("enabled", True):
                    return launches
                n = self.launch_batch(c, assignments)
                launches += n
                failed_ids.update(getattr(self, "_batch_failed", []) or [])
                if n:
                    # One fresh real RAM reading per worker after the whole batch (parallel), never per piece.
                    # A worker with a failed push already had its reading dropped; it is re-read on the next
                    # wait pass or the next tick, never reused stale in this pass.
                    failed_devs = set(getattr(self, "_batch_failed_devices", []) or [])
                    names = sorted({name for _j, name in assignments if name not in failed_devs})
                    if names:
                        self.refresh_reports(c, names)
                    continue
                if getattr(self, "_batch_failed", None):
                    return launches  # push failure, not RAM: let the next tick retry
                # Nothing was prepared or launched (dropped, cap, refused device): do not spin on the
                # same jobs until the wait deadline; the next tick re-reads them.
                return launches
            if failed_ids and not assignments:
                return launches  # the only queued jobs left failed their push this tick: next tick
            if time.monotonic() >= deadline:
                return launches
            if wait_s <= 0 or not self.has_live_worker(c, wait_for_finish=True, include_dropped=True):
                return launches
            time.sleep(min(wait_s, max(0.0, deadline - time.monotonic())))
            left = deadline - time.monotonic()
            if left <= 0:
                return launches
            self.refresh_reports(c, only_alive=True, wait_candidates=True, timeout_s=left)

    def tick(self):
        c = cfg()
        self.refresh_reports(c)
        paused = PAUSED.exists()
        if not paused:
            self.resume_paused(c)
            self.reconcile_retries(c)
            self.normalize_proto_briefs()
            self.intake(c)
            self.adopt_orphans(c)
            self.check_drops(c)
        self.collect(c)
        active = c.get("enabled", True) and not (BASE / "STOP").exists() and not paused
        if active:
            self.enforce_attempt_cap(c)
            self.dispatch_ready(c, live_cfg_from_file=True)
        paused = paused or PAUSED.exists()  # PAUSED may appear during the dispatch wait; do not review then
        if not paused:
            try:
                self.review(c)
            except Exception as e:
                log(f"REVIEW-ERR {e!r}")
        # dashboard
        lines = {n: (f"{r.get('ram', '?')}% RAM" + (" (held)" if r.get("held") else "")
                     + f", {sum(1 for j in self.jobs.values() if j['state']=='running' and j.get('device')==n)} jobs"
                     if (r := self.reports.get(n)) else "offline") for n in c["devices"]}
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
            if j["state"] in ("done", "failed", "cancelled", "superseded", "ready-for-qa", "review-failed", NEEDS_FIX_STATE) and time.time() - j.get("ended", j["queued_at"]) > 3 * 86400:
                self.jobs.pop(jid)
        self.save()
        return c


def has_queued_work(jobs):
    """True when any piece is queued or a brief file is waiting in the queue folder."""
    return (any(j.get("state") == "queued" for j in jobs) or any(QUEUE.glob("*.md"))
            or any(syncthing_tmp_recoverable(p)
                   for p in QUEUE.glob(SYNCTHING_TMP_PREFIX + "*")))


def loop_delay(c, queued, running, idle_streak=0):
    """Seconds to sleep after a dispatcher tick.

    Queued work: only a tiny yield (poll_queued_s), so the loop is tight and the next piece launches as
    soon as capacity is free. Running work but nothing queued: poll_busy_s. Truly empty: short backoff
    starting at poll_idle_min_s, doubling each empty tick, capped at poll_s.
    """
    if queued:
        return max(0.0, float(c.get("poll_queued_s", POLL_QUEUED_S)))
    if running:
        return max(0.0, float(c.get("poll_busy_s", 1)))
    base = max(0.0, float(c.get("poll_idle_min_s", POLL_IDLE_MIN_S)))
    cap = max(base, float(c.get("poll_s", 5)))
    return min(cap, base * (2 ** min(max(0, int(idle_streak)), 16)))


def run_loop(d, sleep=time.sleep, max_steps=None, no_progress_cap=60, no_progress_s=0.25):
    """Dispatcher main loop: tick, then sleep loop_delay(...). max_steps is for tests.

    Fast path: while queued work exists the loop yields only poll_queued_s (0.05 s). If that many
    consecutive queued ticks (default 60, about 3 s) make no state change at all (for example a
    queued piece that no device can take), the yield rises to no_progress_s (0.25 s) until a state
    change happens, so an unplaceable queue cannot spin the tick at 20 per second for hours.
    A live full worker is already covered by dispatch_ready's bounded 5 s wait loop.
    """
    idle_streak = 0
    no_progress = 0
    steps = 0
    while max_steps is None or steps < max_steps:
        before = tuple(sorted((str(k), j.get("state"), j.get("started"))
                              for k, j in d.jobs.items()))
        try:
            c = d.tick()
        except Exception as e:
            log(f"TICK-ERR {e!r}")
            c = DEFAULT_CFG
        after = tuple(sorted((str(k), j.get("state"), j.get("started"))
                             for k, j in d.jobs.items()))
        # Kill switch (config disabled, STOP file or PAUSED): back off like an empty queue, never hot-loop.
        active = c.get("enabled", True) and not (BASE / "STOP").exists() and not PAUSED.exists()
        queued = active and has_queued_work(d.jobs.values())
        running = active and any(j.get("state") == "running" for j in d.jobs.values())
        delay = loop_delay(c, queued, running, idle_streak)
        no_progress = no_progress + 1 if (queued and after == before) else 0
        if queued and no_progress > no_progress_cap:
            delay = max(delay, no_progress_s)
        idle_streak = 0 if (queued or running) else idle_streak + 1
        steps += 1
        if max_steps is not None and steps >= max_steps:
            break
        sleep(delay)
    return d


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
    log("dispatcher started pid=%d" % os.getpid())
    run_loop(d)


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
