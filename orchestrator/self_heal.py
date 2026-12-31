"""Self-healing orchestrator tick.

Every orchestrator tick (orchestrator.advance -> self_heal.tick) inspects the live state and
repairs reversible failures on its own:
- queue: stalled queued briefs, stale queue claims, stuck inbox retry markers
- worker gateways: nuc2 and nuc3 heartbeat, pid and lock files
- failed/blocked pieces: transient blocked plans (same guard and cap as workflow_auto)
- open PRs: open non-draft PRs with no passing review and no active review get a review launched
- dispatcher log: error/stall lines in the dispatcher log resume routing
- goals: GOALS.md is checked for presence and open items

Repairs are safe and local: clear a lock whose holder pid is dead, reset a stuck retry marker,
re-touch a stalled brief so the router picks it again, flip a transient blocked plan back to
running, and write a missing review brief. It never restarts or kills a process or machine.
Every repair writes one log line "SELF-HEAL <surface> <action> ok=True: ..." and the full report
goes to orchestrator/self-heal.json.

Standalone: python self_heal.py --root <root> [--queue <dir>] [--json]
"""
import argparse
import datetime
import json
import os
import re
import sys
import time
from pathlib import Path

try:
    import workflow_auto as _wf
except ImportError:  # imported from repo root
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import workflow_auto as _wf

DEFAULT_GATEWAYS = ("nuc2", "nuc3")
LOCK_STALE_S = 900
QUEUE_STALL_S = 300
GATEWAY_STALE_S = 180
REVIEW_COOLDOWN_S = 300
REVIEW_MAX_ATTEMPTS = 3
REVIEW_ACTIVE_MAX_S = 6 * 3600
RETRY_MARKER_MAX_WAIT_S = 300
DISPATCH_LOG_TAIL_BYTES = 8192
DISPATCH_ERROR_WINDOW = 10
LOG_ERROR_RE = re.compile(
    r"(?i)\b(error|failed|exception|traceback|stalled|stuck|lock busy|no worker|no device|"
    r"refused|crash|timeout|timed out)\b")


def _read_json(p, default=None):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8-sig"))
    except Exception:
        return default


def _write_json(p, obj):
    p = Path(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(str(p) + ".tmp")
    tmp.write_text(json.dumps(obj, sort_keys=True, indent=1), encoding="utf-8")
    os.replace(tmp, p)


def _read_text(p, default=""):
    try:
        return Path(p).read_text(encoding="utf-8", errors="replace")
    except Exception:
        return default


def _mtime(p):
    try:
        return Path(p).stat().st_mtime
    except OSError:
        return 0.0


def _cfg_float(value, default):
    """Float config value or the default when unreadable (never raises)."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)


_PLAIN_PID_RE = re.compile(r"^(\d+)$")
_CLAIM_PID_RE = re.compile(r"^(\d+)\s+\d+(?:\.\d+)?$")  # "<pid> <epoch timestamp>" inbox claim
# Real PIDs stay far below epoch-timestamp magnitudes (current epoch seconds are 10 digits,
# milliseconds 13). Linux pid_max tops out at 2^22 = 4194304, so anything above that is a
# timestamp, never a live pid.
_MAX_PID = 4_194_304


def parse_pid(text):
    """PID from a lock, pid or claim file.

    Accepted forms only: JSON dict {"pid": N} (any JSON without a usable pid field gives None),
    a bare positive integer (gateway.pid), or the claim form "<pid> <epoch timestamp>".
    Anything else, including timestamps or dependency lockfiles, gives None. A bare integer
    timestamp (for example 1766000000) is rejected because it is above _MAX_PID.
    """
    text = str(text or "").strip()
    if not text:
        return None
    try:
        obj = json.loads(text)
    except Exception:
        obj = None
    if isinstance(obj, dict):
        if obj.get("pid") is None:
            return None
        try:
            pid = int(obj["pid"])
        except (TypeError, ValueError):
            return None
        return pid if 0 < pid <= _MAX_PID else None
    m = _PLAIN_PID_RE.match(text) or _CLAIM_PID_RE.match(text)
    if not m:
        return None
    pid = int(m.group(1))
    return pid if 0 < pid <= _MAX_PID else None


def pid_alive(pid):
    """True when the PID is running. Unknown or access denied counts as alive."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return True
    if pid <= 0:
        return False
    if pid == os.getpid():
        return True
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.OpenProcess.restype = wintypes.HANDLE
            k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
            k32.CloseHandle.argtypes = [wintypes.HANDLE]
            h = k32.OpenProcess(0x1000, False, pid)
            if not h:
                return ctypes.get_last_error() != 87  # 87 = invalid parameter, pid is gone
            try:
                code = wintypes.DWORD()
                ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
                return bool(ok) and code.value == 259  # STILL_ACTIVE
            finally:
                k32.CloseHandle(h)
        except Exception:
            return True
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except OSError:
        return True


def _lock_stale(path, now, stale_s, alive, allow_age=False):
    """(stale, reason) for a lock/claim file. A live holder pid is never stale."""
    text = _read_text(path)
    pid = parse_pid(text)
    age = now - _mtime(path)
    if pid is not None:
        if not alive(pid):
            return True, f"holder pid {pid} is dead (age {int(max(0, age))}s)"
        return False, f"holder pid {pid} is alive"
    if allow_age and age > stale_s:
        return True, f"lock file age {int(age)}s is past {int(stale_s)}s with no pid"
    return False, "no pid, not aged out"


def _parse_ts(value):
    """Epoch seconds from a number, numeric string or ISO timestamp. None when unreadable."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        v = float(value)
        if v > 1e11:  # milliseconds
            v /= 1000.0
        return v if v > 0 else None
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return None
        try:
            v = float(s)
            return v / 1000.0 if v > 1e11 else v
        except ValueError:
            pass
        try:
            return datetime.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    return None


def _heartbeat_ts(path):
    obj = _read_json(path, None)
    if isinstance(obj, dict):
        for k in ("updated", "at", "time", "last_beat", "ts", "updated_at"):
            ts = _parse_ts(obj.get(k))
            if ts is not None:
                return ts
        hb = obj.get("heartbeat")
        ts = _parse_ts(hb)
        if ts is not None:
            return ts
    return _mtime(path) or None


def _resolve(path, root):
    p = Path(path)
    return p if p.is_absolute() else (Path(root) / p)


def _file_fp(p):
    """Fingerprint of a lock file (mtime_ns, raw bytes) to detect a reacquired lock."""
    try:
        return (Path(p).stat().st_mtime_ns, Path(p).read_bytes())
    except OSError:
        return None


def _gateway_conf(name, conf, root):
    """Normalize a gateway entry into heartbeat, lock and pid paths."""
    if isinstance(conf, (str, Path)):
        base = _resolve(conf, root)
        if base.suffix.lower() == ".json":
            return {"heartbeat": base, "lock": base.with_name("gateway.lock"), "pid": base.with_name("gateway.pid")}
        return {"heartbeat": base / "heartbeat.json", "lock": base / "gateway.lock", "pid": base / "gateway.pid"}
    if isinstance(conf, dict):
        out = {}
        for key in ("heartbeat", "lock", "pid"):
            if conf.get(key):
                out[key] = _resolve(conf[key], root)
        return out
    return {}


def _review_dir(results_root, number, sha):
    if results_root is None or not Path(results_root).is_dir():
        return None
    stem = f"pr-review-{number}-{str(sha)[:8]}"
    try:
        hits = sorted((d for d in Path(results_root).iterdir()
                       if d.is_dir() and d.name.endswith("-" + stem)), key=lambda d: d.name)
    except OSError:
        return None
    return hits[-1] if hits else None


def _review_done(od, results_root, number, sha, sigs):
    # Only a passing review signature for this head sha counts as reviewed. A finished
    # review directory (done.json) with no passing signature is a failed review and must be
    # relaunched after the cooldown, never treated as done.
    return bool(_wf.review_passed((sigs or {}).get(str(number)) or {}, sha))


def _review_active(queue, results_root, number, sha, now):
    if (Path(queue) / f"pr-review-{number}-{str(sha)[:8]}.md").exists():
        return True
    d = _review_dir(results_root, number, sha)
    if d is None:
        return False
    if (d / "done.json").exists():
        return False
    status_path = d / "status.json"
    status = _read_json(status_path, {}) or {}
    state = str(status.get("state") or "").lower()
    if state not in ("", "queued", "running", "pending"):
        return False
    return (now - _mtime(status_path)) < REVIEW_ACTIVE_MAX_S


def review_brief_text(number, sha):
    """Review-gate brief text. Uses hyper_wire's shared template so the reviewer model never drifts."""
    try:
        import hyper_wire
        return hyper_wire.review_brief_text(number, sha)
    except Exception:
        return (
            f"title: PR #{number} review gate\ndifficulty: hard\nreview: yes\n\n"
            f"Run the DeepSeek 1214 review first, then the Sonnet 5.6 review through the Claude Code CLI "
            f"(claude -p --model claude-sonnet-5-6) on the full PR #{number} diff at commit {sha}, "
            f"fix blockers on the branch, re-run tests and re-review. Write result.md and done.json.\n")


def _review_brief(queue, number, sha, log):
    f = Path(queue) / f"pr-review-{number}-{str(sha)[:8]}.md"
    if not f.exists():
        Path(queue).mkdir(parents=True, exist_ok=True)
        f.write_text(review_brief_text(number, sha), encoding="utf-8")
    return f


def _find_locks(root, od, queue, config):
    """Lock candidates: orchestrator and queue locks, inbox claims, configured extra locks."""
    out = []
    for base in (od, queue, Path(queue).parent):
        if base.is_dir():
            for pat in ("*.lock", "*.claim"):
                for f in sorted(base.glob(pat)):
                    if f.is_file() and f not in out:
                        out.append(f)
    for f in sorted((od / "inbox").glob("*.claim")) if (od / "inbox").is_dir() else []:
        if f not in out:
            out.append(f)
    for extra in config.get("locks") or []:
        p = _resolve(extra, root)
        if p.is_file() and p not in out:
            out.append(p)
    # OS byte-lock files have no pid and are released by the OS on exit: never age-clear them.
    return [f for f in out if f.name not in ("orchestrator.lock", "orch-loop.lock")]


def _dispatch_log_path(root, od, queue, config):
    if config.get("dispatcher_log"):
        return _resolve(config["dispatcher_log"], root)
    for cand in (Path(queue).parent / "dispatcher.log", od / "dispatcher.log", Path(root) / "dispatcher.log"):
        if cand.is_file():
            return cand
    return None


def _goals_path(root, od, config):
    if config.get("goals"):
        return _resolve(config["goals"], root)
    for cand in (Path(root) / "GOALS.md", od / "GOALS.md"):
        if cand.is_file():
            return cand
    return None


def tick(root, queue=None, results_root=None, log=None, now=None, *, config=None,
         alive=None, resume=None, ops=None, write_state=True):
    """One self-heal pass: inspect all surfaces, repair reversible failures, return the report.

    Never raises: an internal error is caught, logged and returned in report["error"].
    """
    log = log or (lambda msg: None)
    alive = alive or pid_alive
    now = time.time() if now is None else float(now)
    root = Path(root)
    od = root / "orchestrator"
    queue = Path(queue) if queue else (root / "queue")
    results_root = Path(results_root) if results_root else (root / "test-results")
    cfg = _read_json(od / "self-heal-config.json", {}) or {}
    if not isinstance(cfg, dict):
        cfg = {}
    if isinstance(config, dict):
        cfg.update(config)
    lock_stale_s = _cfg_float(cfg.get("lock_stale_s", LOCK_STALE_S), LOCK_STALE_S)
    queue_stall_s = _cfg_float(cfg.get("queue_stall_s", QUEUE_STALL_S), QUEUE_STALL_S)
    gw_stale_s = _cfg_float(cfg.get("gateway_stale_s", GATEWAY_STALE_S), GATEWAY_STALE_S)
    review_cd_s = _cfg_float(cfg.get("review_cooldown_s", REVIEW_COOLDOWN_S), REVIEW_COOLDOWN_S)
    max_wait_s = _cfg_float(cfg.get("retry_marker_max_wait_s", RETRY_MARKER_MAX_WAIT_S), RETRY_MARKER_MAX_WAIT_S)

    state_path = od / "self-heal.json"
    st = _read_json(state_path, {}) or {}
    if not isinstance(st, dict):
        st = {}
    findings, repairs, checks = [], [], {}
    error = None

    def finding(surface, kind, detail, path=None, action=None, fixable=True):
        findings.append({"surface": surface, "kind": kind, "detail": str(detail)[:300],
                         "path": str(path) if path is not None else None,
                         "action": action, "fixable": fixable})

    def repaired(surface, action, ok, detail, path=None):
        repairs.append({"surface": surface, "action": action, "ok": bool(ok),
                        "detail": str(detail)[:300], "path": str(path) if path is not None else None})
        log(f"SELF-HEAL {surface} {action} ok={bool(ok)}: {str(detail)[:240]}")

    def do_resume(reason):
        if callable(resume):
            try:
                return resume(reason)
            except Exception as e:
                log(f"SELF-HEAL resume callback failed: {type(e).__name__}: {e}")
                return False
        log(f"SELF-HEAL resume requested with no callback wired: {reason}")
        return False  # no hook means no resume happened: never report a no-op as repaired

    age_lock_paths = set()
    age_locks_cfg = cfg.get("age_locks")
    if isinstance(age_locks_cfg, (list, tuple)):
        for entry in age_locks_cfg:
            try:
                age_lock_paths.add(os.path.normcase(str(_resolve(entry, root).resolve())))
            except Exception:
                try:
                    age_lock_paths.add(os.path.normcase(str(_resolve(entry, root))))
                except Exception:
                    continue

    try:
        # ---------- 1. stale locks (orchestrator, queue, inbox claims, configured) ----------
        lock_rows, lock_findings = [], []
        for f in _find_locks(root, od, queue, cfg):
            allow_age = (f.suffix == ".claim" or
                         os.path.normcase(str(f.resolve())) in age_lock_paths)
            stale, why = _lock_stale(f, now, lock_stale_s, alive, allow_age=allow_age)
            lock_rows.append({"path": str(f), "stale": stale, "why": why})
            if stale:
                lock_findings.append((f, why, allow_age, _file_fp(f)))
                finding("locks", "stale_lock", f"{f.name}: {why}", f, "clear_lock")
        checks["locks"] = {"ok": not lock_findings, "checked": len(lock_rows), "stale": len(lock_findings),
                           "files": lock_rows[:20]}

        # ---------- 2. worker gateways (nuc2 and nuc3) ----------
        gws_cfg = cfg.get("gateways")
        gw_rows, gw_findings = [], []
        if gws_cfg is None:
            discovered = {}
            for name in DEFAULT_GATEWAYS:
                for base in (root / "gateways" / name, od / "gateways" / name):
                    if base.is_dir():
                        discovered[name] = str(base)
                        break
            gws_cfg = discovered
        if not isinstance(gws_cfg, dict):
            gws_cfg = {}
        for name in sorted(gws_cfg):
            g = _gateway_conf(name, gws_cfg[name], root)
            row = {"name": name, "status": "ok"}
            hb = g.get("heartbeat")
            if hb is None or not hb.exists():
                row["status"] = "missing"
                row["heartbeat"] = str(hb) if hb else None
                gw_findings.append((name, "gateway_missing", f"{name} heartbeat missing", hb, "retry_intake"))
            else:
                ts = _heartbeat_ts(hb)
                age = None if ts is None else now - ts
                row["heartbeat_age_s"] = None if age is None else int(age)
                if age is not None and age > gw_stale_s:
                    row["status"] = "stale"
                    gw_findings.append((name, "gateway_stale",
                                        f"{name} heartbeat is {int(age)}s old (limit {int(gw_stale_s)}s)", hb, "retry_intake"))
            pid_path = g.get("pid")
            if pid_path is not None and pid_path.exists():
                pid = parse_pid(_read_text(pid_path))
                row["pid"] = pid
                if pid is not None and not alive(pid):
                    row["status"] = "pid_dead"
                    gw_findings.append((name, "gateway_pid_dead", f"{name} gateway pid {pid} is not running",
                                        pid_path, "retry_intake"))
            lock_path = g.get("lock")
            if lock_path is not None and lock_path.exists():
                stale, why = _lock_stale(lock_path, now, lock_stale_s, alive, allow_age=True)
                row["lock_stale"] = stale
                if stale:
                    row["status"] = "stale_lock"
                    gw_findings.append((name, "gateway_stale_lock", f"{name} gateway lock: {why}",
                                        lock_path, "clear_lock"))
            gw_rows.append(row)
            for _, kind, detail, path, action in [x for x in gw_findings if x[0] == name]:
                finding("gateways", kind, detail, path, action)
        checks["gateways"] = {"ok": not gw_findings, "configured": bool(gws_cfg), "workers": gw_rows}

        # ---------- 3. queue: stalled briefs, stale claims, stuck retry markers ----------
        q_rows, q_stalled, attempts = [], [], []
        qfiles = sorted(queue.glob("*.md")) if queue.is_dir() else []
        for f in qfiles:
            age = now - _mtime(f)
            row = {"file": f.name, "age_s": int(age)}
            if age > queue_stall_s:
                row["stalled"] = True
                q_stalled.append((f, age))
                finding("queue", "queue_stall", f"{f.name} waiting {int(age)}s with no pickup", f, "retry_intake")
            q_rows.append(row)
        inbox = od / "inbox"
        retry_markers = sorted(inbox.glob("*.retry")) if inbox.is_dir() else []
        stuck_markers = []
        for m in retry_markers:
            info = _read_json(m, {}) or {}
            try:
                next_at = float(info.get("next_at", 0))
            except (TypeError, ValueError):
                next_at = 0.0
            if next_at - now > max_wait_s:
                stuck_markers.append((m, info, next_at))
                finding("queue", "intake_retry_stuck",
                        f"{m.name}: handoff retry is parked {int(next_at - now)}s out", m, "retry_intake")
        checks["queue"] = {"ok": not q_stalled and not stuck_markers, "files": len(qfiles),
                           "stalled": len(q_stalled), "stuck_retry_markers": len(stuck_markers),
                           "items": q_rows[:30]}

        # ---------- 4. failed/blocked pieces ----------
        plans = []
        for p in sorted((od / "plans").glob("*.json")):
            pl = _read_json(p, None)
            if isinstance(pl, dict) and pl.get("work_id"):
                plans.append((p, pl))
        hyper_st = _read_json(od / "hyper-state.json", {}) or {}
        relaunches = ((hyper_st.get("workflow") or {}).get("relaunches") or {}) if isinstance(hyper_st, dict) else {}
        blocked_rows, transient_blocked = [], []
        for p, pl in plans:
            if pl.get("state") != "blocked":
                continue
            wid = str(pl.get("work_id"))
            rec = relaunches.get(wid) or {}
            try:
                reason = _wf.relaunch_block_reason(pl, rec, now)
            except Exception:
                reason = "error"
            blocked_rows.append({"work_id": wid, "note": str(pl.get("note") or "")[:160],
                                 "resumable": reason is None, "why": reason or "transient"})
            if reason is None:
                transient_blocked.append((p, pl))
                finding("pieces", "blocked_piece", f"{wid} blocked by a transient failure: {pl.get('note')}", p, "resume_piece")
        checks["pieces"] = {"ok": not transient_blocked, "plans": len(plans),
                            "blocked": len(blocked_rows), "resumable": len(transient_blocked),
                            "blocked_plans": blocked_rows[:30]}

        # ---------- 5. open PRs without a review trigger ----------
        prs_raw = _read_json(od / "prs.json", []) or []
        prs = prs_raw.get("items") or [] if isinstance(prs_raw, dict) else prs_raw
        sigs = _read_json(od / "review-signatures.json", {}) or {}
        review_cd = st.get("reviews") if isinstance(st.get("reviews"), dict) else {}
        missing_reviews, pr_rows = [], []
        for pr in prs or []:
            if not isinstance(pr, dict):
                continue
            state_str = str(pr.get("state") or "OPEN").upper()
            if state_str not in ("OPEN", "OPENED"):
                continue
            if pr.get("isDraft") or pr.get("draft"):
                continue
            num = _wf._int(pr.get("number"), 0)
            sha = str(pr.get("headRefOid") or pr.get("headOid") or pr.get("head") or pr.get("head_sha") or "")
            if not num or not sha:
                continue
            done = _review_done(od, results_root, num, sha, sigs)
            active = _review_active(queue, results_root, num, sha, now)
            rec = review_cd.get(str(num)) or {}
            attempts = _wf._int(rec.get("attempts"), 0) if str(rec.get("sha") or "") == sha else 0
            cooling = (attempts >= REVIEW_MAX_ATTEMPTS or
                       (str(rec.get("sha") or "") == sha and now - _wf._num(rec.get("at"), 0) < review_cd_s))
            pr_rows.append({"number": num, "sha": sha[:8], "done": done, "active": active,
                            "attempts": attempts, "cooling": bool(cooling and not done and not active)})
            if done or active or cooling:
                continue
            missing_reviews.append((num, sha))
            finding("prs", "missing_review", f"open PR #{num} at {sha[:8]} has no review started", None, "launch_review")
        checks["prs"] = {"ok": not missing_reviews, "open_checked": len(pr_rows),
                         "missing_review": len(missing_reviews), "items": pr_rows[:30]}

        # ---------- 6. dispatcher log ----------
        dlog = _dispatch_log_path(root, od, queue, cfg)
        pending_q = len(qfiles)
        dlog_state = st.get("dispatcher_log") if isinstance(st.get("dispatcher_log"), dict) else {}
        dlog_finding = None
        if dlog is None:
            checks["dispatcher_log"] = {"ok": True, "path": None, "status": "missing", "pending_queue": pending_q}
        else:
            try:
                size = dlog.stat().st_size
                with dlog.open("rb") as fh:
                    if size > DISPATCH_LOG_TAIL_BYTES:
                        fh.seek(size - DISPATCH_LOG_TAIL_BYTES)
                    tail = fh.read().decode("utf-8", errors="replace")
            except OSError:
                tail = ""
            lines = [ln.strip() for ln in tail.splitlines() if ln.strip()]
            window = lines[-DISPATCH_ERROR_WINDOW:]
            err_line = ""
            for ln in reversed(window):
                if LOG_ERROR_RE.search(ln):
                    err_line = ln
                    break
            import hashlib
            err_hash = hashlib.sha256(err_line.encode("utf-8")).hexdigest()[:16] if err_line else ""
            last_hash = str(dlog_state.get("last_hash") or "")
            last_at = _wf._num(dlog_state.get("last_repair_at"), 0)
            in_cooldown = bool(err_line and err_hash == last_hash and (now - last_at) < review_cd_s)
            if err_line and pending_q > 0 and not in_cooldown:
                dlog_finding = err_line
                finding("dispatcher_log", "dispatcher_error_stall",
                        f"{pending_q} queued briefs and dispatcher log error: {err_line[:160]}", dlog, "resume_routing")
            checks["dispatcher_log"] = {"ok": not dlog_finding, "path": str(dlog),
                                        "status": "error" if err_line else "ok",
                                        "pending_queue": pending_q, "last_error": err_line[:200],
                                        "cooldown": in_cooldown}

        # ---------- 7. goals ----------
        goals = _goals_path(root, od, cfg)
        if goals is None or not goals.exists():
            checks["goals"] = {"ok": False, "path": str(goals) if goals else None, "status": "missing"}
            finding("goals", "goals_missing", f"goals file not found: {goals or 'GOALS.md'}",
                    goals, None, fixable=False)
        else:
            text = _read_text(goals)
            lines = [ln for ln in text.splitlines() if ln.strip()]
            open_items = [ln for ln in lines if re.match(r"\s*[-*]\s*\[ \]", ln)]
            ok = bool("\n".join(lines).strip())
            checks["goals"] = {"ok": ok, "path": str(goals), "status": "ok" if ok else "empty",
                               "lines": len(lines), "open_items": len(open_items)}
            if not ok:
                finding("goals", "goals_empty", f"goals file is empty: {goals}", goals, None, fixable=False)

        # ---------- repairs ----------
        # 1. clear stale locks (general and gateway); re-check each lock right before unlink
        # so a lock released and reacquired between scan and repair is never deleted.
        for f, why, allow_age, fp in lock_findings:
            if _file_fp(f) != fp:
                log(f"SELF-HEAL locks skip {f.name}: lock changed after scan")
                continue
            stale_now, why_now = _lock_stale(f, now, lock_stale_s, alive, allow_age=allow_age)
            if not stale_now:
                log(f"SELF-HEAL locks skip {f.name}: {why_now}")
                continue
            ok = False
            try:
                f.unlink(missing_ok=True)
                ok = not f.exists()
            except OSError as e:
                why = f"{why}; unlink failed: {e}"
            repaired("locks", "clear_lock", ok, why, f)
        for name, kind, detail, path, action in gw_findings:
            if action == "clear_lock" and path is not None:
                gp = Path(path)
                if gp.exists():
                    stale_now, why_now = _lock_stale(gp, now, lock_stale_s, alive, allow_age=True)
                    if not stale_now:
                        log(f"SELF-HEAL gateways:{name} skip clear_lock: {why_now}")
                        continue
                ok = False
                try:
                    gp.unlink(missing_ok=True)
                    ok = not gp.exists()
                except OSError as e:
                    detail = f"{detail}; unlink failed: {e}"
                repaired(f"gateways:{name}", "clear_lock", ok, detail, path)
        # 2. gateway retry intake (marker only; never restarts a process)
        for name, kind, detail, path, action in gw_findings:
            if action != "retry_intake":
                continue
            marker = od / "intake-requests" / f"{name}.json"
            ok = False
            try:
                _write_json(marker, {"at": now, "gateway": name, "reason": detail})
                ok = marker.exists()
            except Exception as e:
                detail = f"{detail}; marker write failed: {e}"
            repaired(f"gateways:{name}", "retry_intake", ok, detail, marker)
        # 3. stale queue claims already handled by lock scan; stalled briefs + stuck retry markers
        for f, age in q_stalled:
            ok = False
            try:
                os.utime(f, (now, now))
                ok = True
            except OSError as e:
                log(f"SELF-HEAL touch failed {f.name}: {e}")
            resumed = do_resume(f"queue stall {f.name}")
            repaired("queue", "retry_intake", ok, f"re-touched {f.name} (age {int(age)}s), resume={resumed}", f)
        for m, info, next_at in stuck_markers:
            ok = False
            try:
                info = dict(info) if isinstance(info, dict) else {}
                info["next_at"] = now
                _write_json(m, info)
                ok = True
            except Exception as e:
                next_at = e
            resumed = do_resume(f"stuck retry marker {m.name}")
            repaired("queue", "retry_intake", ok, f"reset {m.name} wait to now, resume={resumed}", m)
        # 4. blocked pieces: same guard and shared cap as workflow_auto
        for p, pl in transient_blocked:
            wid = str(pl.get("work_id"))
            ok = False
            detail = f"{wid} transient block reset to running: {pl.get('note') or 'transient'}"
            try:
                fresh = _read_json(p, None)
                if not isinstance(fresh, dict) or fresh.get("work_id") != wid or fresh.get("state") != "blocked":
                    log(f"SELF-HEAL pieces skip {wid}: plan changed after scan")
                    continue
                rec = relaunches.get(wid) or {}
                if _wf.relaunch_block_reason(fresh, rec, now) is not None:
                    log(f"SELF-HEAL pieces skip {wid}: relaunch guard no longer passes")
                    continue
                rec = dict(rec) if isinstance(rec, dict) else {}
                rec["count"] = _wf._int(rec.get("count"), 0) + 1
                rec["at"] = now
                relaunches[wid] = rec
                hst = _read_json(od / "hyper-state.json", {}) or {}
                if not isinstance(hst, dict):
                    hst = {}
                wfs = hst.get("workflow")
                if not isinstance(wfs, dict):
                    wfs = {}
                    hst["workflow"] = wfs
                wfs["relaunches"] = relaunches
                _write_json(od / "hyper-state.json", hst)  # save the cap count before flipping state
                fresh["state"] = "running"
                fresh["note"] = ""
                fresh.setdefault("self_heal", []).append({"at": now, "action": "resume_piece", "reason": "transient block"})
                _write_json(p, fresh)
                ok = (_read_json(p, {}) or {}).get("state") == "running"
            except Exception as e:
                detail = f"{wid} resume failed: {type(e).__name__}: {e}"
            repaired("pieces", "resume_piece", ok, detail, p)
        # 5. missing review trigger
        for num, sha in missing_reviews:
            ok = False
            rec = review_cd.get(str(num)) if str((review_cd.get(str(num)) or {}).get("sha") or "") == sha else {}
            rec = dict(rec or {})
            rec.update(sha=sha, at=now, attempts=_wf._int(rec.get("attempts"), 0) + 1)
            review_cd[str(num)] = rec  # count the attempt before the call so a failure still cools down
            brief = queue / f"pr-review-{num}-{str(sha)[:8]}.md"
            try:
                if ops is not None and hasattr(ops, "review"):
                    ops.review(num, sha)
                else:
                    _review_brief(queue, num, sha, log)
                ok = brief.exists()
            except Exception as e:
                log(f"SELF-HEAL launch_review failed PR #{num}: {type(e).__name__}: {e}")
            repaired("prs", "launch_review", ok, f"review launched for PR #{num} at {sha[:8]}", brief)
        # 6. dispatcher log error resumes routing
        if dlog_finding:
            r1 = do_resume(f"dispatcher log error with queued work: {dlog_finding[:160]}")
            ok = bool(r1 is not False)
            dlog_state = {"last_hash": err_hash, "last_repair_at": now}
            repaired("dispatcher_log", "resume_routing", ok,
                     f"routing resumed with {pending_q} queued briefs after error: {dlog_finding[:120]}", dlog)

        # state
        # Smooth only when every repair succeeded and no finding was left unfixable.
        smooth = all(r["ok"] for r in repairs) and not any(not f.get("fixable", True) for f in findings)
        report = {
            "at": now,
            "healthy": not findings,
            "smooth": bool(smooth),
            "repaired": sum(1 for r in repairs if r["ok"]),
            "findings": findings,
            "repairs": repairs,
            "checks": checks,
            "error": None,
        }
        st["runs"] = _wf._int(st.get("runs"), 0) + 1
        st["last_at"] = now
        st["last"] = report
        st["reviews"] = review_cd
        st["dispatcher_log"] = dlog_state
        if write_state:
            try:
                _write_json(state_path, st)
            except Exception as e:
                log(f"SELF-HEAL state write failed: {type(e).__name__}: {e}")
        return report
    except Exception as e:
        error = f"{type(e).__name__}: {e}"
        log(f"SELF-HEAL tick error {error}")
        return {"at": now, "healthy": False, "smooth": False, "repaired": 0, "findings": findings,
                "repairs": repairs, "checks": checks, "error": error}


def main():
    ap = argparse.ArgumentParser(description="One self-heal orchestrator tick")
    ap.add_argument("--root", required=True)
    ap.add_argument("--queue", default="")
    ap.add_argument("--results", default="")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    lines = []
    rep = tick(Path(a.root), a.queue or None, a.results or None, log=lines.append)
    if a.json:
        print(json.dumps(rep, sort_keys=True, indent=1))
    else:
        for ln in lines:
            print(ln)
        print(f"SELF-HEAL tick: healthy={rep['healthy']} smooth={rep['smooth']} findings={len(rep['findings'])} repaired={rep['repaired']}")
    return 0 if rep.get("smooth") else 1


if __name__ == "__main__":
    sys.exit(main())
