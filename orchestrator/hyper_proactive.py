#!/usr/bin/env python3
"""Hyper proactive orchestrator helpers (PR #25, orchestrator side).

Small, local, fast handlers wired into orchestrator.py:
- fast_pickup / watch_inbox: pick up inbox jobs within seconds of arrival.
- worker_preflight: fast worker health check from the device-router status file.
- dispatch_ready: never pile briefs; queue only as many pieces as free worker slots.
- plan_relaunches: automatically relaunch failed pieces with a fresh attempt stem.
- merged_pr_lines / emit_merged_reports: one report line for each PR merged.
"""
import hashlib, json, os, re, time
from pathlib import Path

FAST_PICKUP_S = 2.0
POLL_S = 0.2
HEALTH_MAX_AGE_S = 90.0
MAX_RELAUNCH = 3
RELAUNCH_BACKOFF_S = 0.0
BAD_STATES = {"failed", "cancelled", "dropped", "parked", "review-failed", "needs-retard", "superseded"}
RELAUNCH_STATES = {"failed", "review-failed", "needs-retard"}  # never cancelled/superseded/parked/dropped
UNHEALTHY_WORDS = ("offline", "not used", "disabled", "down", "unreachable", "hold", "no room")
HEAD_DEVICES = {"nuc", "nuc1", "scar", "acer", "main", "head"}
# Free-slot math for dispatch: the device-router status line looks like "50.9% RAM, 12 jobs".
# The same limits the dispatcher uses apply here (hard job cap 14 per worker, 92% RAM gate).
MAX_JOBS_PER_DEVICE = 14
RAM_GATE_PCT = 92.0
# The dispatcher skips a queue file until it is at least this old (still syncing/being written).
# The value comes from the single shared source device-router/queue_settle.py (dispatcher uses
# the same). If that file is missing beside the orchestrator tree, fall back to the dispatcher
# default so importing hyper_proactive never breaks every orchestrator tick.
import importlib.util as _importlib_util
_QUEUE_SETTLE_FILE = Path(__file__).resolve().parents[1] / "device-router" / "queue_settle.py"
_SETTLE_FALLBACK_S = 3.0
try:
    _queue_settle_spec = _importlib_util.spec_from_file_location("queue_settle", str(_QUEUE_SETTLE_FILE))
    _queue_settle_mod = _importlib_util.module_from_spec(_queue_settle_spec)
    _queue_settle_spec.loader.exec_module(_queue_settle_mod)
    QUEUE_SETTLE_S = float(_queue_settle_mod.QUEUE_SETTLE_S)
except Exception:
    QUEUE_SETTLE_S = _SETTLE_FALLBACK_S
    import logging as _logging
    _logging.getLogger(__name__).warning(
        "queue_settle.py missing or unreadable at %s; using fallback QUEUE_SETTLE_S=%s",
        _QUEUE_SETTLE_FILE, _SETTLE_FALLBACK_S)
_RAM_RE = re.compile(r"(\d+(?:\.\d+)?)\s*%\s*ram", re.I)
_JOBS_RE = re.compile(r"(\d+)\s*jobs?\b", re.I)


def device_load(line):
    """Parse a device-router status line ('50.9% RAM, 12 jobs') into (ram_pct, jobs or None).
    Returns (None, None) when the line carries no RAM percentage (offline, not used, head only)."""
    text = str(line or "")
    m = _RAM_RE.search(text)
    if not m:
        return None, None
    try:
        ram = float(m.group(1))
    except ValueError:
        ram = None
    jm = _JOBS_RE.search(text)
    return ram, (int(jm.group(1)) if jm else None)


def free_slots_for(line):
    """Free job slots one worker has right now from its status line, or None when not a worker line.
    A worker at or above the 92% RAM gate has no room; otherwise slots = 14 - running jobs.
    A worker line with no job count keeps the old one-slot default."""
    ram, jobs = device_load(line)
    if ram is None:
        return None
    if ram >= RAM_GATE_PCT:
        return 0
    if jobs is None:
        return 1
    return max(0, MAX_JOBS_PER_DEVICE - int(jobs))


def atomic_write(path: Path, text: str):
    tmp = Path(str(path) + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def read_json(p: Path, default=None):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8-sig"))
    except Exception:
        return default


# ---- 1. fast pickup: never sit silent while the orchestrator is awake ----
def inbox_ready(inbox: Path) -> bool:
    """True when an instruction file is waiting now (retry-marked files with a future next_at are not)."""
    for f in Path(inbox).glob("*.json"):
        w = read_json(str(f) + ".retry", {}) or {}
        if time.time() >= float(w.get("next_at", 0)):
            return True
    return False


def watch_inbox(inbox: Path, wait_s: float = FAST_PICKUP_S, poll_s: float = POLL_S,
                clock=time.monotonic, sleep=time.sleep) -> bool:
    """Poll the inbox for up to wait_s seconds. True as soon as an instruction lands."""
    deadline = clock() + wait_s
    while True:
        if inbox_ready(inbox):
            return True
        left = deadline - clock()
        if left <= 0:
            return False
        sleep(min(poll_s, left))


def fast_pickup(od: Path, drain, wait_s: float = FAST_PICKUP_S, poll_s: float = POLL_S,
                clock=time.monotonic, sleep=time.sleep) -> int:
    """Drain the inbox now, then keep watching wait_s seconds and drain each arrival at once.
    Returns the number of drain passes that found work."""
    inbox = Path(od) / "inbox"
    passes, deadline = 0, clock() + wait_s
    while True:
        if inbox_ready(inbox):
            drain()
            passes += 1
        left = deadline - clock()
        if left <= 0:
            return passes
        sleep(min(poll_s, left))


# ---- 2. fast worker preflight: one local JSON read, no network, no ssh ----
def worker_preflight(status_path: Path, now: float = None, max_age_s: float = HEALTH_MAX_AGE_S) -> dict:
    """OK only when the device-router status is fresh and at least one worker device is ready."""
    p = Path(status_path)
    now = time.time() if now is None else now
    try:
        age = float(now) - p.stat().st_mtime
    except OSError:
        return {"ok": False, "age": None, "workers": [], "why": "no router status"}
    if age > max_age_s:
        return {"ok": False, "age": round(age, 1), "workers": [], "why": f"router status stale {int(age)}s"}
    st = read_json(p, None)
    if not isinstance(st, dict):
        return {"ok": False, "age": round(age, 1), "workers": [], "why": "router status unreadable"}
    if st.get("enabled") is False:
        return {"ok": False, "age": round(age, 1), "workers": [], "why": "router disabled"}
    devs = st.get("devices") if isinstance(st.get("devices"), dict) else {}
    ready = []
    free_slots = {}
    for name, val in devs.items():
        low = str(name).lower()
        text = str(val).lower()
        if low in HEAD_DEVICES:
            continue
        if "% ram" in text and not any(w in text for w in UNHEALTHY_WORDS):
            ram, _jobs = device_load(text)
            if ram is not None and ram >= RAM_GATE_PCT:
                continue  # at or above the 92% RAM gate: the dispatcher cannot place work here
            ready.append(name)
            free_slots[name] = free_slots_for(text)
    queued = st.get("queued")
    if not isinstance(queued, int) or isinstance(queued, bool) or queued < 0:
        queued = 0
    if not ready:
        return {"ok": False, "age": round(age, 1), "workers": [], "free_slots": {}, "queued": queued,
                "why": "no ready worker"}
    return {"ok": True, "age": round(age, 1), "workers": ready, "free_slots": free_slots,
            "queued": queued, "why": "ok"}


# ---- 3. dispatch as room opens: never pile pieces into the queue ----
def dispatch_ready(plan: dict, passed: dict, queue: Path, write_brief, *, slots=None, health=None,
                   now: float = None, log=None, ready=None, plans_dir=None) -> list:
    """Queue at most as many briefs as there are free worker slots.
    slots None means one slot per ready worker from the preflight. ready(b) is an optional
    per-piece readiness test (for example piece_ready from orchestrator.py); without it the
    next open phase is used. plans_dir is the folder holding every plan json (advance passes
    <root>/orchestrator/plans; when None it falls back to queue.parent/orchestrator/plans).
    Returns the stems queued."""
    if plan.get("hold"):
        return []
    if callable(health):
        health = health()
    free_slots = None
    if isinstance(health, dict):
        ok, why, workers = health.get("ok"), health.get("why", ""), health.get("workers") or []
        if isinstance(health.get("free_slots"), dict):
            free_slots = health["free_slots"]
    elif health is not None:
        ok, why, workers = bool(health[0]), (health[1] if len(health) > 1 else ""), []
    else:
        ok, why, workers = False, "no preflight", []
    if not ok:
        if log:
            log(f"PREFLIGHT not ok: {why}; dispatch held")
        return []
    briefs = plan.get("briefs") or []
    # Real free slots per ready worker (14 - running jobs, 0 at or above the 92% RAM gate) so a
    # worker with room gets every piece it can take now, not one per worker per tick.
    free_slot_sum = None
    if workers and free_slots is not None:
        free_slot_sum = 0
        for w in workers:
            v = free_slots.get(w)
            if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0:
                free_slot_sum += int(v)
            elif v is None:
                free_slot_sum += 1  # worker reported without a job count: keep the old one-slot default
    if slots is not None:
        room_limit = int(slots)
    elif free_slot_sum is not None:
        room_limit = free_slot_sum
    elif workers:
        room_limit = max(1, len(workers))  # one slot per ready worker (PR #118 room-opens contract)
    else:
        room_limit = len(briefs) + 1  # no router slot info (no status file): budget-limited only
    if room_limit <= 0:
        return []
    now = time.time() if now is None else now
    open_phases = [b["phase"] for b in briefs if not passed.get(b["stem"])]
    if not open_phases:
        return []
    phase = min(open_phases)

    def eligible(b):
        if passed.get(b["stem"]):
            return False
        if ready is not None:
            return bool(ready(b))
        return b.get("phase") == phase

    # Reserve work that the free-slot count does not already include. In the free-slot path
    # (free_slot_sum = 14 - running jobs per worker), only work that is NOT running yet:
    #   - live queue files still waiting in the shared queue folder (any plan) whose brief is
    #     marked queued, at ANY age: the dispatcher only intakes files older than QUEUE_SETTLE_S,
    #     so an older waiting file is usually still waiting for intake, not a stale orphan. It
    #     holds its slot and is never rewritten, so its age is never reset, plus
    #   - jobs the dispatcher has taken in but not launched yet (status "queued" count).
    # Briefs marked queued whose dispatcher job is already running are already inside the status
    # job count and must not be subtracted a second time (Sonnet 5.6 finding on 72e032b).
    # A stem retired by a retry or relaunch, or an exhausted piece, is dead work: a leftover queue
    # file for it never holds a slot that live pieces need.
    free_slot_based = free_slot_sum is not None
    retired = {h.get("from") for b in briefs for h in (b.get("retry_history") or []) if isinstance(h, dict)}
    retired |= {b.get("relaunch_of") for b in briefs if b.get("relaunch_of")}
    exhausted = {b["stem"] for b in briefs if b.get("stem") and b.get("relaunch_exhausted")}

    # Live stems across every plan on disk, so a queue file from another plan is still treated
    # as real waiting work while its piece is live (the brief's other option, no age cutoff).
    other_plans = []
    plans_dir = Path(plans_dir) if plans_dir is not None else Path(queue).resolve().parent / "orchestrator" / "plans"
    try:
        plan_paths = sorted(plans_dir.glob("*.json")) if plans_dir.is_dir() else []
    except OSError:
        plan_paths = []
    own_id = plan.get("work_id")
    for pf in plan_paths:
        pl = read_json(pf, None)
        if isinstance(pl, dict):
            if own_id and pl.get("work_id") == own_id:
                other_plans.append(pl)  # this plan is on disk: a second plan exists for liveness mode
                continue  # but this plan's own live stems come from the in-memory briefs + passed
            other_plans.append(pl)
            for b in pl.get("briefs") or []:
                if not isinstance(b, dict):
                    continue
                for h in (b.get("retry_history") or []):
                    if isinstance(h, dict) and h.get("from"):
                        retired.add(h.get("from"))
                if b.get("relaunch_of"):
                    retired.add(b.get("relaunch_of"))
                if b.get("stem") and b.get("relaunch_exhausted"):
                    exhausted.add(b["stem"])
    plan_files_found = bool(other_plans)

    def _live(stem):
        return bool(stem) and not passed.get(stem) and stem not in retired and stem not in exhausted

    live_stems = {b["stem"] for b in briefs if _live(b["stem"])}
    queued_live_stems = {b["stem"] for b in briefs if _live(b["stem"]) and b.get("queued")}
    for pl in other_plans:
        if (own_id and pl.get("work_id") == own_id) or str(pl.get("state", "")).lower() == "done":
            continue
        for b in pl.get("briefs") or []:
            stem = b.get("stem") if isinstance(b, dict) else None
            if stem and stem not in retired and stem not in exhausted:
                live_stems.add(stem)
                if b.get("queued"):
                    queued_live_stems.add(stem)

    counted_file_stems = set()  # queue files counted in in_flight (waiting work, reserved a slot)
    try:
        for f in Path(queue).glob("*.md"):
            stem = f.stem
            if not _live(stem):
                continue  # passed, retired or exhausted: leftover never holds a slot
            try:
                fresh = now - f.stat().st_mtime <= QUEUE_SETTLE_S
            except OSError:
                continue
            if stem in queued_live_stems:
                # Live brief marked queued: its file is real waiting work at any age. The
                # dispatcher only intakes files older than the settle window, so an old file
                # here is waiting for intake, not a stale orphan. Counted, never rewritten.
                counted_file_stems.add(stem)
                continue
            if stem in live_stems:
                # Live brief not marked queued yet: a file younger than the settle window may
                # still be being written, so it reserves; an older one is a leftover and gets
                # rewritten (and charged) when the piece is due.
                if fresh:
                    counted_file_stems.add(stem)
                continue
            if plan_files_found:
                continue  # no live brief holds this stem: stale orphan, never holds a slot
            # Dead stems already skipped above. No plan files readable (standalone caller): fall
            # back to the dispatcher settle window for unknown stems.
            if fresh:
                counted_file_stems.add(stem)
    except OSError:
        pass
    dispatcher_queued = health.get("queued") if isinstance(health, dict) else 0
    if not isinstance(dispatcher_queued, int) or isinstance(dispatcher_queued, bool) or dispatcher_queued < 0:
        dispatcher_queued = 0
    reserved_stems = set(counted_file_stems)
    if free_slot_based:
        # free_slot_sum already has running jobs subtracted. Waiting queue files and jobs the
        # dispatcher took in but has not launched reserve the rest; queued briefs already
        # running are inside the job count and never subtracted twice. An explicit slots=
        # budget caps the result instead of replacing the free-slot limit, and is not reduced
        # again by waiting files (advance already decremented its budget for them).
        in_flight = len(reserved_stems) + dispatcher_queued
        free_room = max(0, free_slot_sum - in_flight)
        room = [min(int(slots), free_room) if slots is not None else free_room]
    else:
        # No real free-slot info (old health shape or no router status): running jobs are not
        # part of room_limit here, so queued live plan briefs (launched or waiting) still reserve.
        reserved_stems |= queued_live_stems
        room = [max(0, room_limit - len(reserved_stems))]
    if room[0] <= 0:
        return []
    items = [b for b in briefs
             if eligible(b) and not b.get("queued") and not b.get("relaunch_exhausted")
             and float(b.get("not_before", 0) or 0) <= now]

    queued = []

    def _start(host, b):
        target = Path(queue) / (b["stem"] + ".md")
        if target.exists() and b["stem"] in counted_file_stems:
            b["queued"] = True
            return  # fresh file counted in in_flight: its slot was already reserved, never count it twice
        # Missing file, or a stale/uncounted leftover that held no slot: write (overwrite) it and
        # take a slot so the piece is actually queued and its room is decremented.
        write_brief(b, target)
        if log:
            log(f"QUEUED {b['stem']} (room {room[0]}/{room_limit})")
        b["queued"] = True
        b["queued_at"] = now
        room[0] -= 1
        queued.append(b["stem"])

    # The live dispatch path runs through hyper_active.dispatch_open: one item at a time,
    # one slot at a time, avoid marks ignored, restricted hosts refused.
    import hyper_active
    hyper_active.dispatch_open(
        items, [{"host": w} for w in (workers or ["queue"])], lambda _w: room[0], _start, log=log)
    return queued


# ---- 4. auto-relaunch failed pieces ----
def plan_relaunches(plan: dict, states: dict, *, max_relaunches: int = MAX_RELAUNCH,
                    backoff_s: float = RELAUNCH_BACKOFF_S, now: float = None, log=None) -> dict:
    """Relaunch failed pieces automatically until max_relaunches, each as a fresh attempt stem.
    Returns {stem: state} for pieces that are out of relaunches."""
    now = time.time() if now is None else now
    stuck = {}
    for b in plan.get("briefs") or []:
        st = states.get(b["stem"])
        if st not in RELAUNCH_STATES:
            continue
        n = int(b.get("relaunches") or 0)
        if n >= max_relaunches:
            b["relaunch_exhausted"] = True
            stuck[b["stem"]] = st
            continue
        base = b.get("base_stem") or b["stem"]
        b["base_stem"] = base
        old = b["stem"]
        b["relaunches"] = n + 1
        b["stem"] = f"{base}-r{n + 1}"
        b["queued"] = False
        b["not_before"] = (now + backoff_s) if backoff_s else 0
        b["relaunch_of"] = old
        note = f"\nPrevious attempt {old} ended {st}. Fix the cause and pass every check."
        b["review_notes"] = ((b.get("review_notes") or "") + note).strip()
        if log:
            log(f"RELAUNCH {old} -> {b['stem']} (try {n + 1}/{max_relaunches}, was {st})")
    return stuck


# ---- 5. one report line for each PR merged ----
def merged_pr_lines(prs, seen_path: Path) -> list:
    """New merged PRs as report lines; seen numbers are stored so none is reported twice."""
    p = Path(seen_path)
    seen = set((read_json(p, {}) or {}).get("reported") or [])
    out = []
    for pr in prs or []:
        if not isinstance(pr, dict) or pr.get("number") is None:
            continue
        n = pr.get("number")
        merged = str(pr.get("state") or "").upper() == "MERGED" or bool(pr.get("mergedAt"))
        if not merged or n in seen:
            continue
        title = " ".join(str(pr.get("title") or "").split())
        url = str(pr.get("url") or "").strip()
        out.append(f"PR #{n} merged: {title}" + (f" ({url})" if url else ""))
        seen.add(n)
    if out:
        atomic_write(p, json.dumps({"reported": sorted(seen, key=str)}))
    return out


def emit_merged_reports(od: Path, prs_path: Path, log=None) -> list:
    """Queue one report for every newly merged PR listed in od/prs.json. Never raises."""
    try:
        prs = read_json(prs_path, [])
        if isinstance(prs, dict):  # collector prs snapshot shape: {"items": [...]}
            prs = prs.get("items") or []
        if not isinstance(prs, list):
            return []
        Path(od).mkdir(parents=True, exist_ok=True)
        lines = merged_pr_lines(prs, Path(od) / "prs-reported.json")
        box = Path(od) / "reports"
        for line in lines:
            box.mkdir(parents=True, exist_ok=True)
            item = box / (hashlib.sha256(line.encode()).hexdigest()[:32] + ".json")
            if not item.exists():
                atomic_write(item, json.dumps({"work_id": "pr-merged", "state": "pr_merged", "kind": "pr_merged",
                                               "label": line, "occurrence": 0, "finished_at": time.strftime("%Y-%m-%dT%H:%M:%S")}))
            if log:
                log(f"REPORT queued: {line}")
        return lines
    except Exception as e:
        if log:
            try:
                log(f"PR merged report step failed: {type(e).__name__}: {e}")
            except Exception:
                pass
        return []
