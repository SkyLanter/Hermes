
import json, os, sys, time, urllib.request
from pathlib import Path
home = Path(r"C:\hermes\home")
def key_from(p):
    try:
        for ln in p.read_text(encoding="utf-8", errors="replace").splitlines():
            ln = ln.strip()
            if ln.startswith("export "):
                ln = ln[7:].lstrip()
            k, sep, v = ln.partition("=")
            if sep and k.strip() == "OPENKODO_API_KEY" and v.strip():
                return v.strip().strip("'\"")
    except Exception:
        pass
    return ""
key = os.environ.get("OPENKODO_API_KEY", "").strip() or key_from(home / ".env")
log = home / "plugins" / "cost-footer" / "openkodo-refresh.log"
def note(msg):
    try:
        with open(log, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%dT%H:%M:%S ") + msg + "\n")
        if log.stat().st_size > 100_000:
            log.write_text("", encoding="utf-8")
    except Exception:
        pass
if not key:
    note("no OPENKODO_API_KEY"); sys.exit(1)
class NR(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None
data = None
err = ""
for attempt in range(3):
    try:
        req = urllib.request.Request("https://api.openkodo.ai/api/plugin/usage", headers={"Accept": "application/json", "User-Agent": "hermes-agent (cost-footer refresh)"})
        req.add_unredirected_header("Authorization", "Bearer " + key)
        with urllib.request.build_opener(NR).open(req, timeout=20) as r:
            data = json.loads(r.read(50000).decode("utf-8", "replace"))
        break
    except Exception as e:
        err = type(e).__name__
        time.sleep(3)
if not isinstance(data, dict):
    note("refresh failed: " + err); sys.exit(2)
out = {"at": time.time()}
for src, dst in (("window_5h_used_pct", "h5"), ("window_7d_used_pct", "d7"), ("plan_used_pct", "plan")):
    v = data.get(src)
    if isinstance(v, (int, float)):
        out[dst] = float(v)
for k in ("resets_5h_at", "resets_7d_at", "period_end"):
    if isinstance(data.get(k), str):
        out[k] = data[k][:40]
if isinstance(data.get("plan"), str):
    out["plan_name"] = data["plan"][:40]
targets = [home / "plugins" / "cost-footer"]
pd = home / "profiles"
if pd.exists():
    for d in pd.iterdir():
        t = d / "plugins" / "cost-footer"
        if t.is_dir():
            targets.append(t)
n = 0
for t in targets:
    f = t / "usage-openkodo.json"
    tmp = t / ("usage-openkodo.refresh.%d.tmp" % os.getpid())
    tmp.write_text(json.dumps(out), encoding="utf-8")
    os.replace(tmp, f)
    n += 1
note("refreshed %d cache file(s): 5h %s%% week %s%% month %s%%" % (n, out.get("h5"), out.get("d7"), out.get("plan")))
