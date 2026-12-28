#!/usr/bin/env python3
"""Hermes -> orchestrator handoff. LIVE (one orchestrator, Dec 22).

Writes one instruction file, starts the orchestrator detached, and returns at once.
The self-looping orch_loop.py watches the inbox and plans the handoff within seconds;
its watchdog fallback (orch_loop.py --watchdog) covers the loop being down.
"""
import argparse, datetime, hashlib, json, os, re, subprocess, sys
from pathlib import Path

LIVE_SHARED = Path(r"C:\AI\shared\jobs").resolve()

RETRY_STATES = {"failed", "cancelled", "dropped", "parked", "review-failed", "needs-retard", "superseded", "blocked", "rejected"}
PLAN_GRACE_S = 900  # planless processed item retries after this


def atomic_write(path: Path, text: str):
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def read_json(p: Path):
    try:
        return json.loads(p.read_text(encoding="utf-8-sig"))
    except Exception:
        return {}


def _rows(od):
    rows = {}
    for sub, pat in (("inbox", "*.json"), ("processed", "*.json*"), ("plans", "*.json")):
        for f in (od / sub).glob(pat):
            d = read_json(f)
            if isinstance(d, dict) and d:
                wid = str(d.get("id") or d.get("work_id") or f.name.split(".")[0])
                old = rows.get(wid, {})
                st = (d.get("state") or "") if sub == "plans" else ("queued" if sub == "inbox" else
                     "rejected" if f.name.endswith(".rejected") else "unknown")
                rows[wid] = {"id": wid, "fp": d.get("fingerprint") or old.get("fp") or "",
                             "state": st or old.get("state") or "unknown", "ts": f.stat().st_mtime if sub == "processed" else old.get("ts", 0),
                             "keys": {k for k in [d.get("idem_key"), *(d.get("idem_keys") or [])] if k} | old.get("keys", set())}
    al = read_json(od / "aliases.json")
    for wid, keys in (al if isinstance(al, dict) else {}).items():
        if wid in rows and isinstance(keys, list):
            rows[wid]["keys"] |= {k for k in keys if k}
    return rows


def find_match(od, fp, key):
    rows, now = list(_rows(od).values()), datetime.datetime.now().timestamp()
    hit = [r for r in rows if key and key in r["keys"]]
    bad = [r for r in hit if r["fp"] and r["fp"] != fp]
    if bad:
        return {"conflict": bad[0]}
    hit = [r for r in hit if r["state"] not in RETRY_STATES
           and not (r["state"] == "unknown" and now - r["ts"] > PLAN_GRACE_S)]
    if hit:
        return {"dup": hit[0]}
    for r in rows:
        if fp and r["fp"] == fp and (r["state"] in ("queued", "running") or
           (r["state"] == "unknown" and now - r["ts"] <= PLAN_GRACE_S)):
            return {"dup": r}
    return {}


def save_alias(od, wid, key):
    # handoff-only alias file
    a = read_json(od / "aliases.json")
    a = a if isinstance(a, dict) else {}
    a[wid] = sorted(set(a.get(wid) or []) | {key})
    atomic_write(od / "aliases.json", json.dumps(a, indent=2))


def handoff_lock(od):
    fh = open(od / "handoff.lock", "a+")
    try:
        import msvcrt
        fh.seek(0)
        msvcrt.locking(fh.fileno(), msvcrt.LK_LOCK, 1)
    except OSError:
        fh.close()
        return None
    return fh


def kick(root: Path):
    orch = Path(__file__).with_name("orchestrator.py")
    cmd = [sys.executable, str(orch), "--root", str(root)]
    if (root / "ALLOW-LIVE-QUEUE").exists():
        cmd.append("--live-queue")
    flags = 0
    if os.name == "nt":
        flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
    subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     creationflags=flags, close_fds=True)


def submit(root, goal, parts="", context="", done_means="", priority="normal",
           from_msg="", idem_key="", no_kick=False):
    """Write one instruction file for the orchestrator, kick it unless no_kick. Returns (exit_code, payload)."""
    root = Path(root).resolve()
    if LIVE_SHARED in (root, *root.parents) or root == LIVE_SHARED.parent:
        return 2, {"ok": False, "error": "refusing to write into the live shared jobs tree"}
    od = root / "orchestrator"
    (od / "inbox").mkdir(parents=True, exist_ok=True)
    parts = [p.strip() for p in str(parts or "").split("|") if p.strip()]
    norm = json.dumps([" ".join(str(goal).lower().split()), [" ".join(p.lower().split()) for p in parts]])
    fp = hashlib.sha1(norm.encode()).hexdigest()
    key = str(idem_key or "").strip()
    lock = handoff_lock(od)
    if lock is None:
        return 1, {"ok": False, "error": "handoff is busy; try again"}
    try:
        m = find_match(od, fp, key)
        if m.get("conflict"):
            r = m["conflict"]
            return 2, {"ok": False, "conflict": True, "id": r["id"], "idem_key": key,
                       "error": f"idem_key {key} belongs to {r['id']} with a different goal or parts"}
        if m.get("dup"):
            r = m["dup"]
            if key and key not in r["keys"]:
                save_alias(od, r["id"], key)
            return 0, {"ok": True, "id": r["id"], "duplicate": True, "state": r["state"],
                       "say_to_boss": "That is already done." if r["state"] in ("done", "already-done")
                       else "That is already being worked on." if r["state"] in ("queued", "running")
                       else "That is already on file."}
        now = datetime.datetime.now()
        wid = base = f"W-{now:%Y%m%d-%H%M%S}-{fp[:6]}"
        n = 1
        while any(list((od / d).glob(wid + ".json*")) for d in ("inbox", "plans", "processed")):
            n += 1
            wid = f"{base}-{n}"
        ins = {"schema": "hermes-work-instruction/1", "id": wid, "from": "hermes-main-chat", "to": "orchestrator",
               "created": now.isoformat(timespec="seconds"), "fingerprint": fp, "idem_key": key,
               "boss_words": from_msg,
               "goal": goal, "parts": parts, "context": context, "done_means": done_means, "priority": priority}
        atomic_write(od / "inbox" / f"{wid}.json", json.dumps(ins, indent=2))
    finally:
        lock.close()
    kicked = False
    if not no_kick:
        try:
            kick(root)
            kicked = True
        except OSError:
            pass  # the scheduled tick picks it up
    return 0, {"ok": True, "id": wid, "kicked": kicked, "say_to_boss": "On it."}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", required=True)
    ap.add_argument("--goal", required=True)
    ap.add_argument("--parts", default="")
    ap.add_argument("--context", default="")
    ap.add_argument("--done-means", default="")
    ap.add_argument("--priority", default="normal")
    ap.add_argument("--from-msg", default="")
    ap.add_argument("--idem-key", default="", help="stable idem key")
    ap.add_argument("--no-kick", action="store_true")
    a = ap.parse_args()
    code, payload = submit(root=a.root, goal=a.goal, parts=a.parts, context=a.context,
                           done_means=a.done_means, priority=a.priority, from_msg=a.from_msg,
                           idem_key=a.idem_key, no_kick=a.no_kick)
    print(json.dumps(payload))
    return code


if __name__ == "__main__":
    sys.exit(main())
