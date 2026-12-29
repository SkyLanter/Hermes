
import importlib.util, os, sys, types, tempfile, pathlib, time, json, threading
HERE = os.path.dirname(os.path.abspath(__file__))
for k in ("OPENKODO_API_KEY", "OPENCODE_GO_API_KEY", "COMMANDCODE_API_KEY", "NEBIUS_API_KEY"):
    os.environ[k] = "test-not-a-key"
os.environ["HERMES_HOME"] = tempfile.mkdtemp()
spec = importlib.util.spec_from_file_location("rr18", os.path.join(HERE, "__init__.py"))
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
T = pathlib.Path(tempfile.mkdtemp())
m.LOG_FILE = T / "rr.log"; m.ROUTE_NOTES_FILE = T / "notes.json"; m.LIMIT_FILE = T / "limit-state.json"
m.LIMIT_ALERTS_FILE = T / "alerts.json"; m.USAGE_FILE = T / "usage-state.json"; m.DIR = T
m._notify_dispatch = lambda s: None
m._nap = lambda s: False  # v1.9: all-limited waits 120 s; tests interrupt the wait at once
m._usage_poll_maybe = lambda *a, **k: None
m._report_wasted = lambda *a, **k: None
NS = types.SimpleNamespace
bad = 0
def check(name, cond):
    global bad
    bad += not cond
    print(("ok   " if cond else "FAIL ") + name)
cfg = m._settings()
check("router.yaml parses, enabled", cfg.get("enabled") is True)
_live_chain = m._chain_names(cfg)
check("live router.yaml chain has openkodo and no Nebius", "openkodo" in _live_chain and "nebius" not in _live_chain)
check("router.yaml lists no Nebius provider", "nebius" not in (cfg.get("providers") or {}))
# The routing behaviour below is tested on a fixed chain so a live chain edit (Vercel added first,
# Dec 18) does not break this OpenKodo-focused suite.
cfg = dict(cfg)
cfg["chain"] = ["openkodo", "opencode_go", "commandcode"]
cfg["chain_subagents"] = ["openkodo", "opencode_go", "commandcode"]
check("chain = openkodo, opencode_go, commandcode (no Nebius)", m._chain_names(cfg) == ["openkodo", "opencode_go", "commandcode"])
ch = m._resolve_chain(cfg)
check("all 3 providers resolve (keys present)", [c[0] for c in ch] == ["openkodo", "opencode_go", "commandcode"])
check("openkodo model is deepseek-v4.1-flash-1214", m._model_for(ch[0][1]) == "deepseek-v4.1-flash-1214")
check("GOAT model unchanged deepseek/deepseek-v4.1-flash", m._model_for(dict(cfg["providers"]["commandcode"])) == "deepseek/deepseek-v4.1-flash")
# split
firsts, seconds = set(), {"opencode_go": 0, "commandcode": 0}
m._goat_guard = lambda c: ""
for i in range(400):
    o = [c[0] for c in m._split_chain(cfg, ch, f"local-{i:064x}")]
    firsts.add(o[0]); seconds[o[1]] += 1
    if set(o[1:]) != {"opencode_go", "commandcode"}:
        check("split order shape", False); break
check("split: openkodo always first", firsts == {"openkodo"})
check(f"split: GOAT/OpenCode ~50/50 ({seconds})", 150 < seconds["commandcode"] < 250)
# slots
p = cfg["providers"]["openkodo"]
got = [m._slot_acquire("openkodo", p) for _ in range(m._max_concurrent(p))]
check(f"{m._max_concurrent(p)} slots acquired", all(isinstance(g, pathlib.Path) for g in got))
check("next slot refused (False)", m._slot_acquire("openkodo", p) is False)
m._slot_release(got[0])
g6 = m._slot_acquire("openkodo", p)
check("slot reusable after release", isinstance(g6, pathlib.Path))
old = time.time() - 1000
os.utime(got[1], (old, old))
g7 = m._slot_acquire("openkodo", p)
check("stale slot (1000 s old) reclaimed", isinstance(g7, pathlib.Path))
for g in got[2:] + [g6, g7]:
    m._slot_release(g)
check("all slots released", not list(m._slot_dir("openkodo").glob("*.lock")))
check("no cap -> None", m._slot_acquire("opencode_go", cfg["providers"]["opencode_go"]) is None)

class E(Exception):
    def __init__(self, status, code, msg="x", headers=None):
        super().__init__(msg)
        self.status_code = status
        self.body = {"code": code, "message": msg, "type": "rate_limit_error"}
        self.response = NS(headers=headers or {}, status_code=status)
def ok(model):
    return NS(model=model, choices=[NS(finish_reason="stop", message=NS(content="hello there", tool_calls=None, refusal=None))], usage=None)
BEHAV = {}
CALLS = []
def fake_call(client, kw, deadline_s, bill=None):
    CALLS.append(kw["model"])
    b = BEHAV.get(kw["model"], "ok")
    if b == "ok":
        return "ok", ok(kw["model"])
    if isinstance(b, Exception):
        return "error", b
    return b
m._call_primary = fake_call


class _FakeClient:
    class chat:
        class completions:
            @staticmethod
            def create(**kw):
                raise RuntimeError("fake client create must not be called: _call_primary is mocked")


m._client = lambda *a, **k: _FakeClient()
OK_M, OC_M, GT_M = "deepseek-v4.1-flash-1214", "deepseek-v4.1-flash", "deepseek/deepseek-v4.1-flash"
def run(sid="local-" + "a" * 64):
    CALLS.clear()
    return m.llm_execution_middleware(request={"messages": [{"role": "user", "content": "hi"}], "max_tokens": 20},
                                      next_call=lambda r: "native", session_id=sid, turn_id="t" + str(time.time()),
                                      model="deepseek-v4.1-flash-1214",
                                      base_url="https://ai-gateway.vercel.sh/v1", api_mode="chat_completions")
r = run()
check("normal: served by openkodo", getattr(r, "model", None) == OK_M and CALLS == [OK_M])
BEHAV[OK_M] = E(429, "concurrency_limit", "This plan's in-flight request limit is reached.", {"retry-after": "1"})
r = run()
check(f"429 concurrency_limit -> next provider ({CALLS})", len(CALLS) == 2 and CALLS[1] in (OC_M, GT_M) and getattr(r, "model", None) == CALLS[1])
check("429 concurrency_limit arms NO limit", m.limit_state("openkodo") == "free" and not m._limit_file("openkodo").exists())
log = m.LOG_FILE.read_text(encoding="utf-8")
check("OVERFLOW logged", " OVERFLOW openkodo:" in log)
BEHAV.pop(OK_M)
held = [m._slot_acquire("openkodo", p) for _ in range(m._max_concurrent(p))]
r = run()
check(f"{m._max_concurrent(p)} slots busy -> openkodo skipped at once ({CALLS})", CALLS and CALLS[0] != OK_M and getattr(r, "model", None) == CALLS[0])
check("SKIP-FULL logged", " SKIP-FULL openkodo " in m.LOG_FILE.read_text(encoding="utf-8"))
for g in held:
    m._slot_release(g)
BEHAV[OK_M] = E(500, "server_error", "boom")
r = run()
check(f"5xx -> next provider ({CALLS})", len(CALLS) == 2 and CALLS[1] != OK_M and getattr(r, "model", None) == CALLS[1])
check("5xx arms no limit", m.limit_state("openkodo") == "free")
with m._LOCK:
    m._CD("openkodo").update(until=0.0, why="")
BEHAV[OK_M] = ("deadline", None)
r = run()
check(f"timeout -> next provider ({CALLS})", len(CALLS) == 2 and getattr(r, "model", None) == CALLS[1])
with m._LOCK:
    m._CD("openkodo").update(until=0.0, why="")
reset_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 7200))
m._http_get_json = lambda url, key, ua, timeout=8.0: {"window_5h_used_pct": 100, "window_7d_used_pct": 40, "plan_used_pct": 10,
                                                     "resets_5h_at": reset_at, "resets_7d_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 3 * 86400))}
BEHAV[OK_M] = E(429, "five_hour_credit_limit", "5-hour credit limit reached")
r = run()
st = json.loads(m._limit_file("openkodo").read_text())
check(f"credit 429 -> next provider ({CALLS})", len(CALLS) == 2 and getattr(r, "model", None) == CALLS[1])
check(f"credit 429 parks openkodo until resets_5h_at (~2 h: {st.get('until', 0) - time.time():.0f}s)", 7100 < st.get("until", 0) - time.time() < 7300)
r = run()
check(f"parked openkodo is skipped ({CALLS})", OK_M not in CALLS and getattr(r, "model", None) == CALLS[0])
BEHAV.pop(OK_M)
m.limit_clear("openkodo", "test")
BEHAV[OK_M] = E(429, "weekly_credit_limit", "weekly credit limit reached")
m._PUSAGE.clear()
r = run()
st = json.loads(m._limit_file("openkodo").read_text())
check(f"weekly credit 429 parks until min(resets_7d_at, 24 h cap) ({st.get('until', 0) - time.time():.0f}s)", 86000 < st.get("until", 0) - time.time() < 86500)
m.limit_clear("openkodo", "test"); BEHAV.clear()
r = run()
check("after clear: openkodo serves again", getattr(r, "model", None) == OK_M)
print("FAILURES", bad)
sys.exit(1 if bad else 0)

