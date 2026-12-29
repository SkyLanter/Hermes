"""wake_signals: snapshot + diff engine replacing resultwatch.py for hermes-wake.
scan(cfg, now) -> JSON wake decision. CLI: wake_signals.py --config cfg.json [--state f] [--now t]"""
import hashlib, json, re, sys, time
from datetime import datetime, timedelta, timezone
from pathlib import Path
S = "hermes-wake-scan/1"; PT = timezone(timedelta(hours=-8))
KNOWN_ST = {"running", "done", "complete", "completed", "blocked", "stuck", "failed", "fail", "queued", "pending", "error", "active", "waiting", "stopped", "canceled", "cancelled", "finished", "already-done", "passed", "pass", "ok", "draft", "working", "paused", "review", "reviewing"}
ST = re.compile(r"\b(?:state|status)\s*[:=]\s*([a-z_][a-z_-]{0,23})", re.I)
PG = re.compile(r"\b(\d{1,3})/(\d{1,3})\b")
VD = re.compile(r"\bverdict\s*[:=]\s*(.+)", re.I)
ORCH = "C:/Users/skyla/Documents/HermesVault/03-NOTES/HERMES-ORCH-REPORT.md"
ORCH_ST = re.compile(r"^[^|]+\|[^|]+\|\s*(blocked|finished)\s*(?:\||$)", re.I)
def _orch_state(text):
    m = ORCH_ST.search(str(text or ""))
    return m.group(1).lower() if m else ""
TY = {"orch_report": "orch_report", "job_state": "job_state", "job_blocked": "job_state", "job_failed": "job_state", "job_done": "job_state", "job_progress": "job_state", "job_verdict": "job_state", "results_edit": "results_edit", "results_rewrite": "results_edit", "job_board_flag": "job_board", "fleet_change": "fleet", "pr_change": "pr", "limit_change": "limits"}
def _hdr(hdr):
    """Parse a RESULTS-FOR-HERMES section header: 'W-id: state (done/count) title' -> (id, state, progress, title)."""
    m = re.match(r"^([A-Za-z0-9][A-Za-z0-9_.-]{0,79})(.*)$", hdr.strip())
    if not m: return hdr.strip()[:80] or "section", "", "", ""
    hid, rest = m.group(1), m.group(2).strip()
    pm = re.search(r"\((\d{1,3})/(\d{1,3})\)", rest)
    hp = "%s/%s" % (pm.group(1), pm.group(2)) if pm else ""
    if pm: rest = (rest[:pm.start()] + " " + rest[pm.end():]).strip()
    if rest.startswith(":"): rest = rest[1:].strip()
    hst = ""
    parts = rest.split(None, 1)
    if parts and parts[0].lower() in KNOWN_ST:
        hst = parts[0].lower(); rest = parts[1] if len(parts) > 1 else ""
    return hid[:80], hst, hp, rest.strip()[:60]
def _sections(text):
    """Split a results report into (heading, body) pairs on '## ' lines."""
    out, k, buf = [], None, []
    for ln in text.splitlines():
        if ln.startswith("## "):
            if k is not None: out.append((k, "\n".join(buf)))
            k, buf = ln[3:].strip()[:120], []
        elif k is not None: buf.append(ln)
    if k is not None: out.append((k, "\n".join(buf)))
    return out
def job_states(text):
    """Per '## ' section state fields: {job_id: {title, state, progress, verdict}}."""
    out = {}
    for hdr, b in _sections(text):
        k, hst, hpg, title = _hdr(hdr)
        st, vd, pg = ST.search(b), VD.search(b), None
        for ln in b.splitlines():
            if re.search(r"\b(?:state|status|progress|step)\b", ln, re.I):
                pg = PG.search(ln)
                if pg: break
        key = k[:120]
        if key in out:
            n = 2
            while f"{key}#{n}" in out:
                n += 1
            key = f"{key}#{n}"
        out[key] = {"title": title, "state": hst or (st.group(1).strip().lower() if st else ""),
                    "progress": hpg or (pg.group(0) if pg else ""),
                    "verdict": re.sub(r"\s+", " ", vd.group(1).strip().lower())[:60] if vd else ""}
    return out
def _t(p):
    try: return Path(p).read_text(encoding="utf-8", errors="replace") if p else ""
    except OSError: return ""
def _j(p):
    try: return json.loads(Path(p).read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError, TypeError): return {}
def snapshot(c):
    s, rt = {}, _t(c.get("results"))
    if rt:
        s["results:sha"] = hashlib.sha256(rt.encode("utf-8", "replace")).hexdigest()[:16]
        for k, d in job_states(rt).items():
            if d.get("title"): s["job:%s:head" % k] = d["title"]
            s["job:%s:state" % k] = d["state"]
            s["job:%s:progress" % k] = d["progress"]
            s["job:%s:verdict" % k] = d["verdict"]
    for ln in _t(c.get("jobs_md")).splitlines():
        if not ln.strip().startswith("|"): continue
        cells = [x.strip() for x in ln.strip().strip("|").split("|")]
        if not cells or set("".join(cells)) <= set("-: "): continue
        b = re.sub(r"[^a-z0-9_.-]+", "-", cells[0].lower()).strip("-")[:60] or "row"
        row = re.sub(r"\s+", " ", " | ".join(cells[1:]).lower()).strip()
        if row: s["board:" + b] = row
    fl = []
    for ln in _t(c.get("fleet_md")).splitlines():
        t = re.sub(r"\s+", " ", ln.strip())
        if not t or re.match(r"^(?:[-*] )?updated\b", t, re.I): continue
        t = re.sub(r"\b\d{4}-\d{2}-\d{2}\b", "<d>", t)
        t = re.sub(r"\bqueued\s+\d+\b", "queued <n>", t, flags=re.I)
        t = re.sub(r"\b\d{1,2}:\d{2}(?::\d{2})?(?:\s*PT)?\b|\b\d+(?:\.\d+)?\s*%\s*RAM|\b\d+\s*jobs?\b|\b\d+\s*(?:s|sec|min|minutes?)\s*ago\b", "<v>", t, flags=re.I)
        fl.append(t)
    if fl: s["fleet"] = "\n".join(fl)
    w = _j(c.get("watcher_state"))
    for pr in (w.get("prs") or w.get("open_prs") or []) if isinstance(w, dict) else []:
        if not isinstance(pr, dict): pr = {"number": str(pr), "state": "open"}
        b = pr.get("number", pr.get("id", ""))
        s["pr:%s:draft" % b] = bool(pr.get("isDraft") or pr.get("draft"))
        s["pr:%s:state" % b] = str(pr.get("state") or ("open" if pr.get("isOpen", True) else "")).lower()
    for src, key in (("claude", "limits_claude"), ("opencode", "limits_opencode")):
        raw = _t(c.get(key))
        for ln in raw.splitlines():
            m = re.match(r"^\s*([a-z0-9_]+)\s*[=:]\s*(-?\d+(?:\.\d+)?)\s*%?\s*$", ln, re.I)
            if m: s["limit:%s:%s" % (src, m.group(1).lower())] = float(m.group(2))
        for i, m in enumerate(re.finditer(r"(-?\d+(?:\.\d+)?)\s*%", raw)):
            s["limit:%s:p%d" % (src, i)] = float(m.group(1))
    jd = c.get("jobs_dir") or c.get("results_dir") or ""
    if jd and Path(jd).is_dir():
        try: dirs = sorted(p for p in Path(jd).iterdir() if p.is_dir())
        except OSError: dirs = []
        for d in dirs:
            sp = d / "status.json"
            data = _j(str(sp)) if sp.exists() else None
            if not isinstance(data, dict): data = {}
            pm = d / "progress.md"
            pmtext = _t(str(pm)) if pm.exists() else ""
            if not data and not pmtext:
                continue
            jid = str(data.get("id") or d.name)[:80]
            st = str(data.get("state") or data.get("status") or "").strip().lower()[:24]
            if st: s["jobdir:%s:state" % jid] = st
            if pmtext:
                ms = list(re.finditer(r"\b(?:state|status)\s*[:=]\s*([a-z_][a-z_-]{0,23})", pmtext, re.I))
                if ms: s["jobdir:%s:state_md" % jid] = ms[-1].group(1).lower()
            lp = ""
            if data.get("loops") is not None:
                lp = "%s/%s" % (data.get("loops"), data.get("loops_total", data.get("loops")))
                s["jobdir:%s:loops" % jid] = lp
            if pmtext:
                ml = list(re.finditer(r"loops?\s*[:=]?\s*(\d{1,3})\s*/\s*(\d{1,3})", pmtext, re.I))
                if ml: s["jobdir:%s:progress_md" % jid] = "%s/%s" % (ml[-1].group(1), ml[-1].group(2))
    for ln in _t(c.get("orch_report", ORCH)).splitlines():
        t = re.sub(r"\s+", " ", ln.strip())
        if not t or t.startswith("#") or not _orch_state(t): continue
        s["orch_report:" + hashlib.sha256(t.encode("utf-8", "replace")).hexdigest()[:12]] = t[:240]
    return s
def _p(x):
    m = re.match(r"^(\d+)/(\d+)$", str(x or ""))
    return (int(m.group(1)), int(m.group(2))) if m else None
def _f(v):
    try: return float(v)
    except (TypeError, ValueError): return None
def _s(v, n=60):
    t = "true" if v is True else ("false" if v is False else str(v))
    return t if len(t) <= n else t[:n - 1] + "~"
def _stype(n):
    if re.search(r"\b(?:block|stuck)", n): return "job_blocked"
    if re.search(r"\bfail", n): return "job_failed"
    if n in ("done", "complete", "completed", "finished", "already-done"): return "job_done"
    return "job_state"
def _vbroken(n): return bool(re.search(r"\b(?:fail|failed|error|rejected|blocked|block)\b", n))
def _vfinished(n): return bool(re.match(r"^(?:pass|passed|ok|done|complete|completed|approved)\b", n))
def classify(k, old, new):
    o, n = ("" if old is None else str(old).lower()), ("" if new is None else str(new).lower())
    c = {"type": k.split(":", 1)[0], "path": k, "old": old, "new": new, "milestone": True, "broken": False}
    if k.startswith("jobdir:"):
        job, f = k[7:].rsplit(":", 1); c["job"] = job
        if old is None:
            if f in ("state", "state_md") and n:
                c["type"] = _stype(n); c["broken"] = c["type"] in ("job_blocked", "job_failed")
                c["text"] = "job %s state added: %s" % (job, _s(new))
            else:
                c.update(type="job_progress", text="job %s status added: %s" % (job, _s(new)))
        elif new is None: c.update(type="results_edit", milestone=True, broken=True, text="job %s status removed" % job)
        elif f in ("state", "state_md"):
            c["type"] = _stype(n)
            c["broken"] = c["type"] in ("job_blocked", "job_failed")
            c["text"] = "job %s state %s to %s" % (job, _s(o), _s(n))
        else:
            c["type"] = "job_progress"; c["milestone"] = old != new
            c["text"] = "job %s progress %s to %s" % (job, _s(o), _s(n))
    elif k.startswith("job:"):
        job, f = k[4:].rsplit(":", 1); c["job"] = job
        if f == "head":
            if old is None: c.update(type="results_edit", text="results file: section %s %s added" % (job, _s(new)))
            elif new is None: c.update(type="results_edit", broken=True, text="results file: section %s %s removed" % (job, _s(old)))
            else: c.update(type="results_edit", text="results file: section %s title %s to %s" % (job, _s(o), _s(n)))
        elif old is None:
            if f in ("state", "state_md") and n:
                c.update(type=_stype(n), broken=_stype(n) in ("job_blocked", "job_failed"), text="results file: section %s state added: %s" % (job, _s(new)))
            elif f == "progress" and n:
                c.update(type="job_progress", milestone=True, text="results file: section %s progress added: %s" % (job, _s(new)))
            elif f == "verdict" and n:
                c.update(type="job_verdict", broken=_vbroken(n), text="results file: section %s verdict added: %s" % (job, _s(new)))
            else:
                c.update(type="results_edit", milestone=bool(n), text="results file: section %s added" % job)
        elif new is None: c.update(type="results_edit", broken=True, text="results file: section %s %s removed" % (job, f))
        elif f in ("state", "state_md"):
            c["type"] = _stype(n)
            c["broken"] = c["type"] in ("job_blocked", "job_failed")
            c["text"] = "job %s state %s to %s" % (job, _s(o), _s(n))
        elif f == "progress":
            po, pn = _p(o), _p(n); c["type"] = "job_progress"
            c["milestone"] = bool(pn and pn != po)
            c["text"] = "job %s progress %s to %s" % (job, _s(o), _s(n))
        elif f == "verdict":
            c.update(type="job_verdict", broken=_vbroken(n), text="job %s verdict %s to %s" % (job, _s(o), _s(n)))
        else:
            c.update(type="results_edit", text="job %s %s %s to %s" % (job, f, _s(o), _s(n)))
    elif k.startswith("results:"): c.update(type="results_rewrite", milestone=True, broken=(new is None), text="results file rewritten" if new is not None else "results file removed")
    elif k.startswith("board:"): c.update(type="job_board_flag", text="job board %s flags %s to %s" % (k[6:], _s(o), _s(n)))
    elif k == "fleet" or k.startswith("fleet:"):
        a, b = set(str(old or "").split("\n")), set(str(new or "").split("\n"))
        add, rem = sorted(b - a), sorted(a - b)
        c.update(type="fleet_change", added=add, removed=rem, broken=bool(re.search(r"\boff\b|offline|\bdown\b|broken", " ".join(rem if new is None else add).lower())),
                 text="fleet: line %s %s" % ("added" if new is not None else "removed", _s(add[0] if add else (rem[0] if rem else ""), 90)))
    elif k.startswith("pr:"):
        pr, f = k[3:].rsplit(":", 1)
        c.update(type="pr_change", text="PR #%s %s %s to %s" % (pr, f, _s(o), _s(n)))
    elif k.startswith("orch_report:"):
        if old is None:
            c.update(type="orch_report", milestone=True, broken=_orch_state(new) == "blocked",
                     text="orchestrator report: %s" % _s(new, 240))
        else:
            c.update(type="orch_report", milestone=False, broken=False,
                     text="orchestrator report line removed" if new is None else "orchestrator report line changed")
    elif k.startswith("limit:"):
        on, nn = _f(old), _f(new); c["type"] = "limit_change"
        if on is not None and nn is not None:
            frac = on <= 1.0 and nn <= 1.0
            c["milestone"] = on != nn
            c["broken"] = nn >= (0.95 if frac else 95)
        else: c["milestone"] = old != new
        c["text"] = "limit %s %s to %s" % (k[6:], _s(o), _s(n))
    return c
def _finished(x):
    """True for a signal that means a job report is finished (quiet-hours exemption)."""
    t = x.get("type")
    if t == "job_done": return True
    if t == "job_verdict": return _vfinished(str(x.get("new") or "").lower())
    if t == "orch_report": return _orch_state(x.get("new")) == "finished"
    return False
def _due(now, c):
    if c.get("due"): return True
    today = datetime.fromtimestamp(now, PT).strftime("%Y-%m-%d")
    for m in re.finditer(r"\[\s\].*?due[:\s]+(\d{4}-\d{2}-\d{2})", _t(c.get("wake_note")), re.I):
        if m.group(1) <= today: return True
    return False
def scan(c, now=None, save=True):
    """One scan -> JSON wake decision; persists the snapshot to state_file."""
    now = time.time() if now is None else float(now)
    sf = Path(c.get("scan_state") or "wake-scan-state.json")
    new, old = snapshot(c), _j(str(sf))
    base = not isinstance(old, dict) or old.get("schema") != S or not isinstance(old.get("state"), dict)
    prev = {} if base else old["state"]
    sigs = [] if base else [classify(k, prev.get(k), new.get(k)) for k in sorted(set(prev) | set(new)) if prev.get(k) != new.get(k)]
    ms = [x for x in sigs if x["milestone"]]
    h = datetime.fromtimestamp(now, PT).hour
    qs, qe = int(c.get("quiet_start_hour", 22)) % 24, int(c.get("quiet_end_hour", 7)) % 24
    quiet = False if qs == qe else (qs <= h < qe if qs < qe else (h >= qs or h < qe))
    exempt = None
    if quiet and ms:
        if any(x["broken"] for x in sigs): exempt = "broken"
        elif any((_finished(x) or (x["type"] == "results_rewrite" and all(y["type"] == "results_rewrite" for y in ms))) and x.get("milestone") for x in ms): exempt = "finished_report"
        elif _due(now, c): exempt = "due"
    if base: reason, wake = "baseline", False
    elif not sigs: reason, wake = "no_change", False
    elif not ms: reason, wake = "filtered", False
    elif quiet and not exempt: reason, wake = "quiet_hours", False
    else: reason, wake = "changed", True
    tops = sorted({TY.get(x["type"], "none") for x in ms})
    dec = {"schema": S, "changed": bool(sigs), "wake": wake, "reason": reason,
           "signal_type": "multiple" if len(tops) > 1 else (tops[0] if tops else "none"),
           "summary": "; ".join(x.get("text", "") for x in ms)[:600] if ms else ("baseline set" if base else "no milestone change"),
           "quiet_hours": quiet, "exempt": exempt, "signals": sigs, "state_file": str(sf),
           "at": datetime.fromtimestamp(now, PT).strftime("%Y-%m-%d %H:%M:%S PT")}
    if save:
        try:
            sf.parent.mkdir(parents=True, exist_ok=True)
            sf.write_text(json.dumps({"schema": S, "state": new, "checked_at_pt": dec["at"], "last_reason": reason}, sort_keys=True), encoding="utf-8")
        except OSError as e: dec["state_error"] = str(e)
    else:
        dec["_state"] = new  # computed snapshot; save_scan_state() persists it after delivery
    return dec


def save_scan_state(c, dec):
    """Persist the snapshot a save=False scan computed, without re-reading any source."""
    new = (dec or {}).get("_state")
    if not isinstance(new, dict):
        return False
    sf = Path(c.get("scan_state") or "wake-scan-state.json")
    try:
        sf.parent.mkdir(parents=True, exist_ok=True)
        sf.write_text(json.dumps({"schema": S, "state": new, "checked_at_pt": (dec or {}).get("at", ""),
                                  "last_reason": (dec or {}).get("reason", "")}, sort_keys=True), encoding="utf-8")
        return True
    except OSError:
        return False
def main(argv=None):
    a = list(sys.argv[1:] if argv is None else argv)
    c, now, state = {}, None, ""
    for i, x in enumerate(a):
        v = a[i + 1] if i + 1 < len(a) else ""
        if x == "--config": c.update(_j(v))
        elif x == "--state": state = v
        elif x == "--now" and v: now = float(v)
    if state: c["scan_state"] = state
    print(json.dumps(scan(c, now=now), sort_keys=True))
    return 0
if __name__ == "__main__":
    sys.exit(main())