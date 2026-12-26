import json, os
from pathlib import Path
AVOID_KEYS = ("avoid_device", "avoid", "avoid_devices", "avoid_hosts")
def _room(w, room):
    n = room(w) if callable(room) else w.get("room", w.get("free", w.get("slots", 0)))
    return max(0, int(n or 0))
def dispatch_as_room_opens(queue, workers, room, start):
    out = []
    for w in workers:
        host, left = w.get("host") or w.get("name") or "", _room(w, room)
        while left > 0 and queue:
            it = queue.pop(0)
            if isinstance(it, dict):
                for k in AVOID_KEYS: it.pop(k, None)
            start(host, it)
            out.append((host, it.get("id") or it.get("stem")))
            left -= 1
    return out
def queue_briefs(briefs, budget, target_for, taken, write_brief, mark_queued):
    out = []
    for b in briefs:
        if budget is not None and budget <= 0: break
        if not taken(b) and not Path(target_for(b)).exists():
            write_brief(b); out.append(b.get("stem") or b.get("id"))
            if budget is not None: budget -= 1
        mark_queued(b)
    return out
def scan_plans(plans_dir):
    with os.scandir(plans_dir) as it:
        names = sorted(e.path for e in it if e.is_file() and e.name.endswith(".json"))
    return [Path(n) for n in names]
def due_inbox(od):
    inbox, out = od / "inbox", []
    try: entries = list(os.scandir(inbox))
    except OSError: return []
    for e in entries:
        if not (e.is_file() and e.name.endswith(".json")): continue
        mark, nxt = inbox / (e.name + ".retry"), 0.0
        if mark.exists():
            try: nxt = float((json.loads(mark.read_text(encoding="utf-8-sig")) or {}).get("next_at", 0) or 0)
            except Exception: nxt = 0.0
        if nxt <= _now(): out.append((e.stat().st_mtime, Path(e.path)))
    return [p for _, p in sorted(out, key=lambda t: t[0])]
def _now():
    import time
    return time.time()
class PlanCache:
    def __init__(self): self._raw, self._meta, self.parses, self.writes = {}, {}, 0, 0
    def meta(self, path): return self._meta.get(str(Path(path)))
    def load(self, path):
        p = Path(path)
        try: st = p.stat()
        except OSError: self._raw.pop(str(p), None); return None
        hit = self._raw.get(str(p))
        if hit and hit[0] == st.st_mtime_ns and hit[1] == st.st_size: return hit[3]
        try: text = p.read_text(encoding="utf-8-sig"); obj = json.loads(text)
        except Exception: self._raw.pop(str(p), None); return None
        self.parses += 1
        self._raw[str(p)] = (st.st_mtime_ns, st.st_size, text, obj)
        if isinstance(obj, dict): self._meta[str(p)] = (obj.get("state"), int(obj.get("occurrence") or 0))
        return obj
    def save_if_changed(self, path, plan, indent=2):
        p, text = Path(path), json.dumps(plan, indent=indent)
        hit = self._raw.get(str(p))
        if hit and hit[2] == text: return False
        tmp = p.with_name(p.name + ".tmp"); tmp.write_text(text, encoding="utf-8"); os.replace(tmp, p)
        st = p.stat()
        self._raw[str(p)] = (st.st_mtime_ns, st.st_size, text, plan)
        self._meta[str(p)] = (plan.get("state"), int(plan.get("occurrence") or 0))
        self.writes += 1
        return True
_TICK_CACHE = PlanCache()
