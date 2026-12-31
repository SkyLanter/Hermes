from datetime import datetime, timedelta, timezone
HYPER_INTERVAL_SECONDS, REPORT_MAX = 120, 180
BROKEN = ("off", "down", "fail", "block", "stuck", "error", "broken", "dead")
BLOCKED = ("block", "stuck", "fail", "error", "dead")
ACTIVE = ("run", "work", "activ", "busy", "queue", "pend", "start")
def txt(v): return " ".join(str(v or "").split())
def bad(v):
 low = txt(v).lower()
 return low in ("off", "false", "no") or any(w in low for w in BROKEN)
FORBIDDEN_NAMES = {"nuc", "nuc1", "nuc-1", "head", "main"}
def hidden(name):
 import re
 low = str(name or "").strip().lower().rsplit("@", 1)[-1]
 if ":" in low and low.rsplit(":", 1)[-1].isdigit(): low = low.rsplit(":", 1)[0]
 low = re.sub(r"[\s_]+", "-", low).rstrip(".")
 if low in FORBIDDEN_NAMES: return True
 return bool(re.match(r"^(?:scar|acer|head)(?:$|[.\-])|^nuc-?1(?:$|[.\-])", low))
def watch(s):
 """Worker gateways, job queue and open PRs from a watcher snapshot."""
 s = s if isinstance(s, dict) else {}
 rw = s.get("resultwatch") if isinstance(s.get("resultwatch"), dict) else {}
 devs = (s.get("devices") or {}).get("devices") or {}
 raw = s.get("prs")
 items = (raw.get("items") if isinstance(raw, dict) else raw) or []
 return {"gateways": [{"name": str(k), "ok": not bad(v)} for k, v in sorted(devs.items()) if not hidden(k)],
         "queue": [{"id": k[7:-6], "state": txt(v).lower()} for k, v in sorted(rw.items())
                   if k.startswith("jobdir:") and k.endswith(":state")],
         "prs": sorted({"#" + str(x).lstrip("#") for x in items if x not in (None, "")}),
         "queued": (s.get("router") or {}).get("queued", 0)}
class HyperProactive:
 def __init__(self, act=None, report=None, interval_seconds=HYPER_INTERVAL_SECONDS, clock=None, tz_offset=-8, verbs=None):
  self.act, self.report, self.verbs = act, report, dict(verbs or {})
  self.clock = clock or (lambda: datetime.now(timezone.utc).timestamp())
  self.tz = timezone(timedelta(hours=float(tz_offset)))
  self.handled, self.pending = set(), []
  self.last_error, self.last_errors = "", []
 def candidates(self, view, note):
  out = [("gateway:" + g["name"], "fix", g["name"]) for g in view["gateways"] if not g["ok"]]
  blk = [j for j in view["queue"] if any(w in j["state"] for w in BLOCKED)]
  out += [("job:" + j["id"], "relaunch", j["id"]) for j in blk]
  busy = bool(blk or view.get("queued")) or any(any(w in j["state"] for w in ACTIVE) for j in view["queue"])
  for t in ([] if busy else getattr(note, "todos", None) or []):
   if str(getattr(t, "status", "open")).lower() not in ("done", "completed", "closed"):
    out.append(("todo:" + str(t.id), "start_next_todo", str(t.id))); break
  return out
 def tick(self, snapshot, note=None, now=None):
  now = self.clock() if now is None else float(now)
  view = watch(snapshot)
  cands = self.candidates(view, note)
  self.handled &= {c[0] for c in cands}  # forget handled keys once the condition cleared
  self.last_error, self.last_errors = "", []
  actions = []
  for key, kind, target in cands:
   if key in self.handled: continue
   ok = True
   err = ""
   if self.act is not None:
    try: ok = bool(self.act(kind, target))
    except Exception as exc:
     # Never swallow an act failure: record it, leave the key unhandled (retry), and say so.
     ok = False
     err = f"{kind} {target}: {type(exc).__name__}: {exc}"
     self.last_errors.append(err)
   if ok: self.handled.add(key)
   actions.append({"kind": kind, "target": target, "ok": ok, **({"error": err} if err else {})})
  self.last_error = "; ".join(self.last_errors)
  parts = []
  if self.act is None:
   # no action executor wired: the wake turn acts, so say what is needed, never claim it was done
   for kind, verb in (("fix", "fix"), ("relaunch", "relaunch"), ("start_next_todo", "start next todo")):
    got = [a["target"] for a in actions if a["kind"] == kind]
    if got: parts.append("needs " + verb + " " + ", ".join(got))
  else:
   for kind, verb in (("fix", "fixed"), ("relaunch", "relaunched"), ("start_next_todo", "started next todo")):
    verb = self.verbs.get(kind, verb)
    got = [a["target"] for a in actions if a["kind"] == kind and a["ok"]]
    if got: parts.append(verb + " " + ", ".join(got))
   for kind, label in (("fix", "fix"), ("relaunch", "relaunch"), ("start_next_todo", "start next todo")):
    bad = [a["target"] for a in actions if a["kind"] == kind and not a["ok"]]
    if bad: parts.append(label + " failed for " + ", ".join(bad))
  clock = datetime.fromtimestamp(float(now), self.tz).strftime("%H:%M:%S PT")
  line = txt("Hyper: " + "; ".join(parts) + " (" + clock + ")")[:REPORT_MAX] if actions else ""
  reported = bool(line) if self.report is None else False
  if self.report is not None:
   if line: self.pending.append(line)
   sent = []
   for q in self.pending:
    try: ok = bool(self.report(q))
    except Exception: ok = False
    if ok: sent.append(q)
   self.pending = [q for q in self.pending if q not in sent]
   reported = bool(sent)
  return {"acted": bool(actions), "actions": actions, "report": line, "reported": reported,
          "pending": len(self.pending), "watch": view}
