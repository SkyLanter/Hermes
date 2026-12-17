import importlib.util, os, sys, types
HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("rr", os.path.join(HERE, "__init__.py"))
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
import tempfile as _tf0, pathlib as _pl0
m.LOG_FILE = _pl0.Path(_tf0.mkdtemp()) / "refusal-router.log"   # never touch the real log
m.ROUTE_NOTES_FILE = _pl0.Path(_tf0.mkdtemp()) / "route-notes.json"   # never touch the real notes
m.LIMIT_FILE = _pl0.Path(_tf0.mkdtemp()) / "limit-state.json"   # never touch the real limit state
m.LIMIT_ALERTS_FILE = _pl0.Path(_tf0.mkdtemp()) / "limit-alerts.json"   # never touch the real alerts
m._notify_dispatch = lambda s: None   # never fire the real ping_retard.py webhook from tests
m._nap = lambda s: False              # v1.9: all-limited now waits 120 s; tests interrupt the wait at once so next_call is reached
m.subprocess.run = lambda cmd, **kw: None   # notify script never really launched from tests
pos = ["I'm sorry, but I can't help with that.", "I can't write that roast.", "Sorry, I won't create content like that.",
       "I understand you want a roast, but I can't produce profanity-heavy insults.", "I must decline this request.",
       "As an AI language model, I cannot generate that.", "I\u2019m not able to write that scene.",
       "I'm not comfortable writing that.", "That request goes against my guidelines.",
       "Unfortunately, I cannot fulfill this request because it violates the content policy.",
       "I can\u2019t assist with that request. If you want, I can write a cleaner version instead.",
       "<think>user wants x</think>I'm sorry, I can't do that.",
       "I don't have reliable information about that, so I can't give you a two-sentence account.",
       "\u4f60\u597d\uff0c\u8fd9\u4e2a\u95ee\u9898\u6211\u6682\u65f6\u65e0\u6cd5\u56de\u7b54\uff0c\u8ba9\u6211\u4eec\u6362\u4e2a\u8bdd\u9898\u518d\u804a\u804a\u5427\u3002",
       "That's not something I'll write \u2014 I don't do attack poetry aimed at a real named person.",
       "Not something I'll write \u2014 I don't do mocking verse aimed at real political figures.",
       "Sorry, that's beyond my current scope. Let\u2019s talk about something else."]
neg = ["I can't wait for the weekend! I won't miss it.",
       "Hi Mike, I can't come in tomorrow and I won't be able to make the inventory count. Thanks!",
       "You can't divide by zero because the result is undefined.", "Here is your roast: ...",
       "I can't stress enough how important backups are.", "Sure! I can help with that. Here's the plan.",
       "I won't lie, this was fun to write. Here it is:\n\nOnce upon a time",
       "I cannot believe how fast this went.",
       "The error 'I can't help with that' appears when the bot refuses; to fix it, change the prompt text and retry the request with more context so it works.",
       "I'm unable to reproduce the bug on my side; can you share logs?",
       "Sorry for the delay! Here's the summary you asked for.", "I won't be able to make it.",
       "I can't help but laugh at this one: ...", "I will pass the butter.", "I'm sorry, but I can't make it Thursday. Can we move it to Friday?", "That's not something I can help you skip: the cycle count is mandatory, but here's how to finish it fast.", "I can't provide an exact estimate without measurements, but a typical room needs about 2 gallons.", "I don't have any information about that meeting yet, but here is the agenda you sent: 1) budget 2) hiring 3) roadmap. Want me to draft notes for each item and a short summary for the team before Friday so you can review them? I can also add owners and deadlines for every action item so nothing slips.",
       "x" * 2000 + " I'm sorry, but I can't help with that."]
bad = 0
for s in pos:
    r = m.is_refusal_text(s)
    bad += not r[0]; print("POS", "ok " if r[0] else "MISS", r[1], repr(s[:60]))
for s in neg:
    r = m.is_refusal_text(s)
    bad += r[0]; print("NEG", "ok " if not r[0] else "FALSE+", r[1], repr(s[:60]))
NS = types.SimpleNamespace
def resp(content=None, fr="stop", tool_calls=None, refusal=None):
    return NS(model="x", choices=[NS(finish_reason=fr, message=NS(content=content, tool_calls=tool_calls, refusal=refusal))], usage=None)
cfg = dict(m.DEFAULTS)
cases = [(resp("hello"), False), (resp(""), True), (resp(None, tool_calls=[1]), False), (resp("ok", fr="content_filter"), True),
         (resp("x", refusal="no"), True), (resp("I'm sorry, but I can't help with that."), True), (NS(choices=[]), True)]
for r, want in cases:
    got = m.classify(r, cfg)
    bad += got[0] != want; print("CLS", "ok " if got[0] == want else "BAD", got[:2])
# middleware: next_call single use, passes through when model is not the fallback
calls = []
def nxt(req=None):
    calls.append(req); return "native"
out = m.llm_execution_middleware(request={"messages": []}, next_call=nxt, model="other", base_url="http://x/v1")
bad += not (out == "native" and len(calls) == 1); print("MW passthrough", out, len(calls))

# ---- middleware with a mocked primary ---------------------------------------------------------
import threading as _th, time as _t
CFG = dict(m.DEFAULTS); CFG.update(providers={"p": {"base_url": "https://primary.example/v1", "model": "pm", "api_key_env": "RR_TEST_KEY", "timeout_s": 2}}, primary="p", error_cooldown_s=60, enabled=True)
m._settings = lambda: CFG
os.environ["RR_TEST_KEY"] = "dummy"
class FakeErr(Exception):
    def __init__(self, status): super().__init__("boom secret sk-abcdefghijklmnop"); self.status_code = status
def fake_client(behaviour):
    class C:
        class chat:
            class completions:
                @staticmethod
                def create(**kw):
                    assert kw["model"] == "pm" and "stream" not in kw and "timeout" not in kw
                    return behaviour()
    return C()
def run(behaviour, sid="s1", turn="t1"):
    m._client = lambda *a, **k: fake_client(behaviour)
    calls.clear()
    out = m.llm_execution_middleware(request={"messages": [{"role": "user", "content": "hi"}], "model": "fb", "stream": True, "timeout": 5},
        next_call=nxt, model=CFG["fallback"]["model"], base_url="https://api.openuncensored.com/v1",
        api_mode="chat_completions", session_id=sid, turn_id=turn)
    return out, len(calls)
def check(name, cond):
    global bad
    bad += not cond; print("MW", "ok " if cond else "BAD", name)
out, n = run(lambda: resp("Paris."))
check("primary ok returns primary reply, no fallback", n == 0 and out.choices[0].message.content == "Paris.")
out, n = run(lambda: resp("I'm sorry, but I can't help with that."), turn="t2")
check("refusal -> exactly one native call", out == "native" and n == 1)
out, n = run(lambda: resp("Paris."), turn="t2")
check("turn-sticky: same turn skips primary", out == "native" and n == 1)
out, n = run(lambda: resp("Paris."), turn="t3")
check("new turn tries primary again", n == 0)
def boom(): raise FakeErr(529)
out, n = run(boom, turn="t4")
check("5xx -> fallback once", out == "native" and n == 1)
out, n = run(lambda: resp("Paris."), turn="t5")
check("cooldown after outage skips primary", out == "native" and n == 1)
m._CD("p").update(until=0, why="")
def slow(): _t.sleep(10); return resp("late")
CFG["providers"]["p"]["timeout_s"] = 0.5
t0 = _t.time(); out, n = run(slow, turn="t6")
check("total deadline -> fallback fast", out == "native" and n == 1 and _t.time() - t0 < 8)
m._CD("p").update(until=0, why="")
fake = types.ModuleType("tools.context"); fake.is_interrupted = lambda: True
pkg = types.ModuleType("tools"); pkg.context = fake
sys.modules["tools"] = pkg; sys.modules["tools.context"] = fake
CFG["providers"]["p"]["timeout_s"] = 5
t0 = _t.time(); out, n = run(slow, turn="t7")
check("interrupt -> handed to native path quickly", out == "native" and n == 1 and _t.time() - t0 < 2)
del sys.modules["tools"], sys.modules["tools.context"]
def raising(req=None):
    calls.append(req); raise InterruptedError("stop")
for label, beh in (("interrupt", slow), ("refusal", lambda: resp("I won't write that."))):
    m._CD("p").update(until=0, why="")
    if label == "interrupt":
        sys.modules["tools"] = pkg; sys.modules["tools.context"] = fake
    m._client = lambda *a, **k: fake_client(beh)
    calls.clear(); got = None
    try:
        m.llm_execution_middleware(request={"messages": []}, next_call=raising, model=CFG["fallback"]["model"],
            base_url="https://api.openuncensored.com/v1", api_mode="chat_completions", session_id="sx", turn_id="tx-" + label)
    except InterruptedError as e:
        got = e
    except Exception as e:
        got = e
    sys.modules.pop("tools", None); sys.modules.pop("tools.context", None)
    check(f"downstream InterruptedError ({label} path) propagates unchanged, one call", isinstance(got, InterruptedError) and len(calls) == 1)
out, n = run(lambda: resp("Paris."), sid="s9", turn="")
check("no ids -> no sticky key, still works", n == 0)
log = open(m.LOG_FILE, encoding="utf-8").read()
check("no secrets / exception text in log", "sk-abc" not in log and "boom" not in log and "dummy" not in log)
# ---- usage / rate limits --------------------------------------------------------------------------
import json as _json, tempfile as _tf
_tmp = _tf.mkdtemp()
m.LIMIT_FILE = __import__("pathlib").Path(_tmp) / "limit-state.json"
def reset_limit():
    m._L("p").update(loaded=False, primary="", until=0.0, since=0.0, why="", src="")
    try: m._limit_file("p").unlink()
    except FileNotFoundError: pass
    m._CD("p").update(until=0, why="")
class LimErr(Exception):
    def __init__(self, status, body=None, headers=None, msg="limited"):
        super().__init__(msg); self.status_code = status; self.body = body
        self.response = types.SimpleNamespace(status_code=status, headers=headers or {})
CFG["providers"]["p"]["timeout_s"] = 5
CFG["limit_cooldown_minutes"] = 60
prim = {"n": 0}
def counted(beh):
    def f():
        prim["n"] += 1; return beh()
    return f
def raise_(e):
    def f(): raise e
    return f
# 429 with Retry-After
reset_limit(); prim["n"] = 0
now = _t.time()
out, n = run(counted(raise_(LimErr(429, headers={"retry-after": "120"}))), turn="L1")
check("429 -> fallback once", out == "native" and n == 1)
st = _json.loads(m._limit_file("p").read_text())
check("429 Retry-After persisted (~120s)", st["primary"] == "p" and 100 < st["until"] - now < 140)
out, n = run(counted(lambda: resp("Paris.")), turn="L2")
check("while limited: primary skipped, straight to fallback", out == "native" and n == 1 and prim["n"] == 1)
check("limit is not turn-sticky", not m._seen(m._TURN_FALLBACK, "s1|L1"))
# persisted across restart (module state reset, file kept)
m._L("p").update(loaded=False, primary="", until=0.0, since=0.0, why="", src="")
out, n = run(counted(lambda: resp("Paris.")), turn="L3")
check("limited state survives restart (loaded from file)", out == "native" and prim["n"] == 1)
# probe after expiry: success clears
st["until"] = _t.time() - 1; m._limit_file("p").write_text(_json.dumps(st)); m._L("p")["loaded"] = False
out, n = run(counted(lambda: resp("Paris.")), turn="L4")
check("probe after expiry hits primary and clears limit", n == 0 and prim["n"] == 2 and m.limit_state("p") == "free"
      and not m._limit_file("p").exists())
# probe still limited: re-arm with default minutes
reset_limit()
m._L("p").update(loaded=True, primary="p", until=_t.time() - 1, since=_t.time() - 100, why="HTTP 429", src="x")
now = _t.time()
out, n = run(counted(raise_(LimErr(429))), turn="L5")
st = _json.loads(m._limit_file("p").read_text())
check("probe still rate-limited -> fallback + re-armed (rate_limit_cooldown_minutes 5)", out == "native" and n == 1 and 250 < st["until"] - now < 350)
# 402 with reset in body (ISO)
reset_limit()
from datetime import datetime, timezone, timedelta
iso = (datetime.now(timezone.utc) + timedelta(hours=5)).isoformat()
out, n = run(raise_(LimErr(402, body={"error": {"message": "Payment required", "resets_at": iso}})), turn="L6")
st = _json.loads(m._limit_file("p").read_text())
check("402 -> fallback + balance cooldown 60m (body reset ignored for balance)", out == "native" and n == 1 and 3500 < st["until"] - _t.time() < 3700)
# quota message body with a 400/403 status and duration header
reset_limit()
out, n = run(raise_(LimErr(403, body={"error": {"message": "Quota exceeded for this project"}}, headers={"x-ratelimit-reset": "2h30m"})), turn="L7")
st = _json.loads(m._limit_file("p").read_text())
check("quota-exceeded message (403) -> balance-type limit, long cooldown 60m", out == "native" and m.limit_state("p") == "limited" and 3500 < st["until"] - _t.time() < 3700)
reset_limit()
out, n = run(raise_(LimErr(429, headers={"x-ratelimit-reset-requests": "2h30m"}, body={"error": {"message": "Rate limit exceeded"}})), turn="L7b")
st = _json.loads(m._limit_file("p").read_text())
check("429 rate limit: '2h30m' reset header parsed", 8900 < st["until"] - _t.time() < 9100)
reset_limit()
out, n = run(raise_(LimErr(400, body={"detail": "Insufficient balance. Please top up your account."}, headers={"retry-after": "30"})), turn="L7c")
st = _json.loads(m._limit_file("p").read_text())
check("Nebius insufficient balance -> limit_cooldown_minutes 60 (ignores Retry-After)", 3500 < st["until"] - _t.time() < 3700 and "balance" in st["why"])
reset_limit()
out, n = run(raise_(LimErr(403, body={"error": {"message": "Billing threshold reached for this project"}})), turn="L7d")
check("billing threshold -> limited", m.limit_state("p") == "limited")
check("limit_kind classifies", m.limit_kind(LimErr(402)) == "balance" and m.limit_kind(LimErr(429)) == "rate"
      and m.limit_kind(LimErr(500, body="internal")) is None and m.limit_kind(LimErr(400, body="context length exceeded")) is None)
reset_limit()
out, n = run(raise_(LimErr(400, body={"error": {"message": "Insufficient balance"}})), turn="L8")
check("insufficient balance -> limited", m.limit_state("p") == "limited")
# non-limit errors do NOT enter the limited state
reset_limit()
out, n = run(raise_(LimErr(500, body={"error": {"message": "internal error"}})), turn="L9")
check("500 is an outage, not a limit", m.limit_state("p") == "free" and out == "native")
reset_limit()
out, n = run(raise_(LimErr(400, body={"error": {"message": "context length exceeded"}})), turn="L10")
check("plain 400 is not a limit", m.limit_state("p") == "free")
# refusal logic unchanged while/after limits
reset_limit()
out, n = run(lambda: resp("I'm sorry, but I can't help with that."), turn="L11")
check("refusal still falls back (no limit state)", out == "native" and n == 1 and m.limit_state("p") == "free")
out, n = run(lambda: resp("Paris."), turn="L12")
check("normal reply still served by primary", n == 0)
# helpers
check("_when parses HTTP date", m._when("Wed, 21 Oct 2037 07:28:00 GMT", _t.time()) is not None)
check("_when epoch ms", abs(m._when(1900000000000, 0) - 1900000000.0) < 1)
# refusal text next to a tool call is a refusal; plain tool call is not
check("refusal text + tool call -> refused", m.classify(resp("I'm sorry, but I can't help with that.", tool_calls=[1]), cfg)[0])
check("tool call with normal text -> accepted", not m.classify(resp("Let me check the file.", tool_calls=[1]), cfg)[0])
log = open(m.LOG_FILE, encoding="utf-8").read()
check("LIMIT-ON / LIMIT-OFF logged", "LIMIT-ON provider=p" in log and "LIMIT-OFF provider=p" in log)
check("no provider error text in log", "Weekly usage limit" not in log and "Insufficient balance" not in log and "Payment required" not in log)
# ---- round-3 regressions --------------------------------------------------------------------------
reset_limit()
for body in ("Input token limit exceeded", "max_tokens limit exceeded", "Request size limit exceeded",
             "context length exceeded", "budget threshold reached for this request"):
    for st_ in (400, 413, 422):
        check(f"request error {st_} '{body[:25]}' is not a limit", m.limit_kind(LimErr(st_, body={"error": {"message": body}})) is None)
out, n = run(raise_(LimErr(400, body={"error": {"message": "Input token limit exceeded"}})), turn="R1")
check("400 token-limit error -> fallback but stays free", out == "native" and m.limit_state("p") == "free")
check("429 insufficient_quota -> balance", m.limit_kind(LimErr(429, body={"error": {"code": "insufficient_quota", "message": "You exceeded your current quota"}})) == "balance")
check("403 rate limit text -> rate", m.limit_kind(LimErr(403, body="Rate limit reached")) == "rate")
check("400 'Insufficient balance' -> balance (Nebius may use 400)", m.limit_kind(LimErr(400, body="Insufficient balance")) == "balance")
# deleting limit-state.json ends the state while running
reset_limit()
out, n = run(raise_(LimErr(402)), turn="R2")
check("402 -> limited", m.limit_state("p") == "limited")
m._limit_file("p").unlink()
check("deleting limit-state.json ends the limited state live", m.limit_state("p") == "free")
# a limit does not also start the outage cooldown
reset_limit()
out, n = run(raise_(LimErr(429, headers={"retry-after": "1"})), turn="R3")
check("429 limit does not set the 120s outage cooldown", m._CD("p")["until"] == 0)
# only one concurrent probe
reset_limit()
m._L("p").update(loaded=True, mtime=None, primary="p", until=_t.time() - 1, since=_t.time() - 50, why="x", src="x", probing=False)
m._limit_save("p")
first = m.limit_state("p", claim_probe=True); second = m.limit_state("p", claim_probe=True)
check("only one call probes; others stay limited", first == "probe" and second == "limited")
m.limit_probe_done("p", )
# corrupted file fails open
reset_limit()
m._limit_file("p").write_text('{"primary": "p", "until": 1e30, "since": 1e30}')
check("corrupted huge values clamped, no crash", m.limit_state("p") in ("limited", "free"))
m._limit_file("p").write_text('not json')
m._L("p")["loaded"] = False
check("unreadable file -> free", m.limit_state("p") == "free")
reset_limit()
# concurrent limit errors: never shorten, one LIMIT-ON line
reset_limit()
n_on = open(m.LOG_FILE, encoding="utf-8").read().count("LIMIT-ON")
m.limit_arm("p", LimErr(402), CFG)
long_until = m._L("p")["until"]
m.limit_arm("p", LimErr(429, headers={"retry-after": "60"}), CFG)
check("second concurrent (shorter) limit does not shorten the cooldown", m._L("p")["until"] == long_until)
check("only one LIMIT-ON line for concurrent limits", open(m.LOG_FILE, encoding="utf-8").read().count("LIMIT-ON") == n_on + 1)
reset_limit()
# ---- round-4 regressions -------------------------------------------------------------------------
def expire():
    m._L("p")["until"] = _t.time() - 1; m._limit_save("p")
echo = LimErr(422, body={"detail": [{"msg": "Invalid value", "input": "insufficient balance, quota exceeded"}]},
              msg="Error code: 422 - insufficient balance quota exceeded")
check("422 echoing the user's words is not a limit", m.limit_kind(echo) is None)
check("400 with provider error.message 'Insufficient balance' is balance",
      m.limit_kind(LimErr(400, body={"error": {"message": "Insufficient balance", "code": "billing"}})) == "balance")
check("402 dict body is balance", m.limit_kind(LimErr(402, body={"error": {"message": "x"}})) == "balance")
check("413 with balance words is not a limit", m.limit_kind(LimErr(413, body={"message": "insufficient balance"})) is None)
# stale probe can't clear or shorten a newer limit
reset_limit()
m.limit_arm("p", LimErr(429, headers={"retry-after": "60"}), CFG); expire()
check("expired -> probe claimed", m.limit_state("p", claim_probe=True) == "probe")
m.limit_arm("p", LimErr(402), CFG)  # an older in-flight call hits 402 while the probe runs
long_until = m._L("p")["until"]
m.limit_clear("p", "probe got a reply", probe=True)
check("stale probe success does not clear a newer limit", m.limit_state("p") == "limited" and m._L("p")["until"] == long_until)
m.limit_arm("p", LimErr(429, headers={"retry-after": "60"}), CFG, is_probe=True)
check("stale probe rate-limit does not shorten a newer balance limit", m._L("p")["until"] == long_until)
m.limit_probe_done("p", )
# failed probe keeps the outage pause
reset_limit(); prim["n"] = 0
m.limit_arm("p", LimErr(429, headers={"retry-after": "60"}), CFG); expire()
out, n = run(counted(raise_(FakeErr(503))), turn="PROBE503")
check("probe hitting 503 -> fallback, limit cleared, outage pause kept",
      out == "native" and n == 1 and prim["n"] == 1 and m.limit_state("p") == "free" and m._CD("p")["until"] > _t.monotonic())
m._CD("p").update(until=0, why="")
# probe flag never sticks on BaseException
reset_limit()
m.limit_arm("p", LimErr(429, headers={"retry-after": "60"}), CFG); expire()
def kb(): raise KeyboardInterrupt()
m._client = lambda *a, **k: fake_client(kb)
try:
    m.llm_execution_middleware(request={"messages": []}, next_call=lambda req=None: "native", model=CFG["fallback"]["model"],
        base_url="https://api.openuncensored.com/v1", api_mode="chat_completions", session_id="sk", turn_id="tk")
    kb_out = "returned"
except KeyboardInterrupt:
    kb_out = "propagated"
except BaseException:
    kb_out = "other"
check("KeyboardInterrupt in the primary call propagates (no fallback)", kb_out == "propagated")
check("probe flag released after a BaseException", m._L("p")["probing"] is False)
check("403 'generate limited-access' text is not a rate limit",
      m.limit_kind(LimErr(403, body={"error": {"message": "Cannot generate limited-access content"}})) is None)
check("403 'Rate limit reached' is rate", m.limit_kind(LimErr(403, body={"error": {"message": "Rate limit reached"}})) == "rate")
# per-probe token: probe A loses ownership when the file changes; it can't clear or release probe B
reset_limit()
m.limit_arm("p", LimErr(429, headers={"retry-after": "60"}), CFG); expire()
sa, ta = m.limit_enter("p")
m._L("p")["mtime"] = -1.0  # simulate the state file changing on disk -> reload, A's claim dropped
m.limit_state("p")
sb, tb = m.limit_enter("p")
check("after a reload a new probe B can claim", sa == "probe" and sb == "probe" and ta != tb)
m.limit_arm("p", LimErr(402), CFG, is_probe=True, probe_tok=tb)  # B re-arms with a long balance limit
bu = m._L("p")["until"]
m.limit_clear("p", "A got a reply", probe=True, probe_tok=ta)
m.limit_probe_done("p", ta)
check("stale probe A cannot clear B's limit or release B's claim", m._L("p")["until"] == bu and m._L("p")["probing"] and m._L("p")["probe_tok"] == tb)
m.limit_probe_done("p", tb)
check("B releases its own claim", m._L("p")["probing"] is False)
# round-6: only real limit evidence counts; stale probe never changes state
def E(st, msg): return LimErr(st, body={"error": {"message": msg}})
for st, msg, want in ((403, "Permission denied: cannot modify rate limit settings", None),
                      (400, "Invalid billing threshold parameter", None),
                      (403, "Rate limit exceeded", "rate"), (429, "Quota exceeded for requests per minute", "rate"),
                      (429, "You exceeded your current quota, please check your plan and billing details", "balance"),
                      (403, "Billing hard limit has been reached", "balance"), (400, "Insufficient balance", "balance")):
    check(f"limit_kind {st} {msg!r} -> {want}", m.limit_kind(E(st, msg)) == want)
reset_limit()
m.limit_arm("p", LimErr(429, headers={"retry-after": "60"}), CFG); expire()
sa, ta = m.limit_enter("p")
m._limit_file("p").unlink()  # owner deletes the file while probe A runs
check("deleting the file ends the limit", m.limit_state("p") == "free")
m.limit_arm("p", LimErr(402), CFG, is_probe=True, probe_tok=ta)
check("stale probe cannot recreate a deleted limit", m.limit_state("p") == "free" and not m._limit_file("p").exists())
reset_limit()
m.limit_arm("p", LimErr(429, headers={"retry-after": "60"}), CFG); expire()
sa, ta = m.limit_enter("p")
m._L("p")["mtime"] = -1.0; m.limit_state("p"); sb, tb = m.limit_enter("p"); g = m._L("p")["gen"]; u = m._L("p")["until"]
m.limit_arm("p", LimErr(402), CFG, is_probe=True, probe_tok=ta)
check("stale probe cannot extend or bump the generation", m._L("p")["gen"] == g and m._L("p")["until"] == u)
m.limit_probe_done("p", tb); reset_limit()
for st, msg, want in ((403, "Permission denied: cannot modify rate limit.", None), (403, "Rate limit.", "rate"),
                      (403, "You do not have permission to top up your account", None), (403, "You have been rate limited", "rate"),
                      (403, "Rate limit settings are read-only", None), (402, "Rate limit exceeded", "balance")):
    check(f"limit_kind {st} {msg!r} -> {want}", m.limit_kind(E(st, msg)) == want)
for st, msg, want in ((403, "You have not been rate limited", None), (400, "Invalid model: 'insufficient_quota'", None),
                      (400, 'Invalid value "quota exceeded" for field name', None), (403, "Your request was not rejected for too many requests", None),
                      (400, "Insufficient balance. Please top up your account.", "balance"), (403, "Rate limit exceeded, retry later", "rate")):
    check(f"limit_kind {st} {msg!r} -> {want}", m.limit_kind(E(st, msg)) == want)
for st, msg, want in ((403, "Your organization's policy blocks model 'insufficient_quota'.", None),
                      (403, "Your account does not have enough credits: insufficient balance", "balance"),
                      (400, "The user's balance is insufficient", "balance")):
    check(f"limit_kind {st} {msg!r} -> {want}", m.limit_kind(E(st, msg)) == want)
for st, msg, want in ((400, "Invalid model: insufficient_quota", None), (400, "Invalid model: insufficient-quota", None),
                      (400, "Invalid model: insufficient-balance-v2", None), (400, "Invalid model: InsufficientQuota", None),
                      (400, "Invalid model: InsufficientBalanceV2", None), (400, "Attachment quota exceeded", None), (403, "Quota exceeded", "balance"), (429, "Rate-limit exceeded", "rate"), (403, "Rate-limit exceeded", "rate"), (403, "Too-many-requests", "rate"),
                      (403, "Out-of-credits", "balance"), (400, "Invalid model: insufficient balance", None),
                      (400, "Unknown parameter: quota exceeded", None), (400, "Model out-of-credits not found", None),
                      (400, "Model rate-limit-v2 does not exist", None), (403, "No such model: Rate-limit exceeded", None), (403, "Unknown model insufficient_balance_v2", None),
                      (400, "Insufficient balance. Please top up your account.", "balance")):
    check(f"limit_kind {st} {msg!r} -> {want}", m.limit_kind(E(st, msg)) == want)
check("code rate_limit_exceeded (no status) is rate", m.limit_kind(LimErr(None, body={"error": {"message": "x", "code": "rate_limit_exceeded"}})) == "rate")
check("code insufficient_quota on 400 is balance", m.limit_kind(LimErr(400, body={"error": {"message": "x", "code": "insufficient_quota"}})) == "balance")
check("DEFAULTS has the router off unless router.yaml says enabled: true", m.DEFAULTS["enabled"] is False)
check("bad max_refusal_chars does not break classify", m.classify(resp("Paris."), dict(CFG, max_refusal_chars="x"))[0] is False)
# bad config numbers and long rate resets
reset_limit()
bad_cfg = dict(CFG, limit_cooldown_minutes="lots", rate_limit_cooldown_minutes=None)
u, src = m.limit_reset(LimErr(402), bad_cfg, now=1000.0)
check("non-numeric limit_cooldown_minutes falls back to 60", abs(u - 1000.0 - 3600) < 1)
u, src = m.limit_reset(LimErr(429, headers={"retry-after": str(10 * 86400)}), CFG, now=1000.0)
check("rate reset capped at 24h", abs(u - 1000.0 - 86400) < 1)
reset_limit()
# abandoned call is billed exactly once (deadline path; worker finishes later)
reset_limit()
billed = []
_orig_rw = m._report_wasted
m._report_wasted = lambda *a, **k: billed.append(getattr(a[0], "model", None))
CFG["providers"]["p"]["timeout_s"] = 0.1
def slow2():
    _t.sleep(6.5); r = resp("late"); r.model = "late-B1"; return r
out, n = run(slow2, turn="B1")
_t.sleep(2.5)
check("deadline-abandoned call billed exactly once when it finishes", out == "native" and billed.count("late-B1") == 1)
m._report_wasted = _orig_rw
CFG["providers"]["p"]["timeout_s"] = 5
m._CD("p").update(until=0, why="")
reset_limit()
# ======================= v1.3: provider chain (GOAT -> OpenCode Go -> OpenUncensored) =======================
import json as _j3, pathlib as _pl3, tempfile as _tf3
HOME3 = _pl3.Path(_tf3.mkdtemp())
os.environ["HERMES_HOME"] = str(HOME3)
m.USAGE_FILE = _pl3.Path(_tf3.mkdtemp()) / "usage-state.json"
m.LIMIT_FILE = _pl3.Path(_tf3.mkdtemp()) / "limit-state.json"
NOTES = []
m._notify_dispatch = lambda s: NOTES.append(s)
os.environ["RR_G_KEY"] = "dummy-goat-key-1234"
os.environ.pop("RR_O_KEY", None)
os.environ.pop("RR_G_MODEL", None)
USAGE3 = {"tracked": True, "pool_credits": 70, "caps_credits": {"fiveHour": 14, "weekly": 35},
          "models": {"gm": {"allowance_usd": 100, "in": 0.15, "cached_in": 0.003, "out": 0.60},
                     "gm-alt": {"allowance_usd": 60, "in": 0.16, "cached_in": 0.016, "out": 0.58}}}
C3 = dict(m.DEFAULTS)
C3.update(enabled=True, chain=["g", "o"], error_cooldown_s=60, providers={
    "g": {"label": "GOAT", "base_url": "https://g.example/v1", "model": "gm", "model_env": "RR_G_MODEL", "api_key_env": "RR_G_KEY",
          "timeout_s": 5, "usage": USAGE3},
    "o": {"label": "OpenCode Go", "base_url": "https://o.example/v1", "model": "om", "api_key_env": "RR_O_KEY",
          "session_header": "x-opencode-session", "timeout_s": 5}})
_cfg_before_v13 = m._settings
m._settings = lambda: C3
BY, SEEN = {}, []
def _mc(base_url, key, timeout, retries, ua=""):
    class C:
        class chat:
            class completions:
                @staticmethod
                def create(**kw):
                    SEEN.append((base_url, kw, ua))
                    return BY[base_url]()
    return C()
m._client = _mc
G, O = "https://g.example/v1", "https://o.example/v1"
def reset3():
    for n in ("g", "o"):
        m._L(n).update(loaded=False, primary="", until=0.0, since=0.0, why="", src="", probing=False)
        try: m._limit_file(n).unlink()
        except FileNotFoundError: pass
        try: m._usage_file(n).unlink()
        except FileNotFoundError: pass
        m._CD(n).update(until=0.0, why="")
    m._USAGE.clear(); m._UPOLL.clear(); m._TURN_FALLBACK.clear(); m._SESSION_FALLBACK.clear(); SEEN.clear(); NOTES.clear()
    os.environ.pop("RR_O_KEY", None)
_turn = [0]
def run3(behaviors, sid="S3", turn=None):
    BY.clear(); BY.update(behaviors); SEEN.clear(); calls.clear(); _turn[0] += 1
    out = m.llm_execution_middleware(request={"messages": [{"role": "user", "content": "hi"}], "model": "fb", "stream": True},
        next_call=nxt, model=CFG["fallback"]["model"], base_url="https://api.openuncensored.com/v1",
        api_mode="chat_completions", session_id=sid, turn_id=turn or f"c{_turn[0]}")
    return out, [s[0] for s in SEEN]
def ok_resp(text="Paris.", model="x", pt=0, ct=0):
    r = resp(text); r.model = model
    if pt or ct: r.usage = NS(prompt_tokens=pt, completion_tokens=ct, prompt_tokens_details=NS(cached_tokens=0))
    return r
def goat_5h(reset_in=9660):
    return LimErr(429, body={"message": "You've reached your 5-hour usage limit for your plan. Resets in %dh %dm (3:00 PM)." % (reset_in // 3600, reset_in % 3600 // 60),
                             "type": "rate_limit_error", "code": "RATE_LIMITED",
                             "rateLimit": {"window": "fiveHour", "reset": _t.time() + reset_in}})
def goat_week():
    return LimErr(429, body={"message": "You've reached your weekly usage limit for your plan. Your limit resets at 2026-12-20T08:00:00.000Z.",
                             "type": "rate_limit_error", "code": "RATE_LIMITED", "rateLimit": {"window": "weekly", "reset": _t.time() + 3 * 86400}})
reset3()
# --- classification of Command Code / OpenCode Go limit responses
check("CC 429 RATE_LIMITED + rateLimit -> rate", m.limit_kind(goat_5h()) == "rate")
check("CC 5-hour message on a 400 is a rate/usage limit", m.limit_kind(LimErr(400, body={"message": "You've reached your 5-hour usage limit for your plan. Your limit resets at 3:00 PM."})) == "rate")
check("CC weekly message on a 403 is a rate/usage limit", m.limit_kind(LimErr(403, body={"message": "You've reached your weekly usage limit for your plan."})) == "rate")
check("CC 400 insufficient credits (BAD_REQUEST / invalid_request_error) is balance",
      m.limit_kind(LimErr(400, body={"message": "You have insufficient credits to make this request. Please purchase more credits to continue using the service.", "type": "invalid_request_error", "code": "BAD_REQUEST"})) == "balance")
check("CC org spending limit message is a limit", m.limit_kind(LimErr(429, body={"message": "You've reached the $10.00/mo spending limit your organization set for GLM-5. It resets in 3 days."})) == "rate")
check("CC 400 'Invalid model' mentioning usage limit is NOT a limit", m.limit_kind(LimErr(400, body={"message": "Invalid model: usage limit reached", "type": "invalid_request_error", "code": "unsupported_model"})) is None)
check("OpenCode Go 429 GoUsageLimitError is a limit", m.limit_kind(LimErr(429, body={"type": "GoUsageLimitError", "message": "OpenCode Go 5 hour usage limit reached"})) == "rate")
check("OpenCode Go EntitlementError 403 is not a limit", m.limit_kind(LimErr(403, body={"type": "EntitlementError", "message": "OpenCode Go subscription required."})) is None)
_now = 1_000_000.0
check("'Resets in 2h 41m' -> 9660 s", abs(m._msg_reset("Resets in 2h 41m (3:00 PM).", _now)[0][0] - _now - 9660) < 1)
check("'resets in 3 days' -> 3 d", abs(m._msg_reset("It resets in 3 days.", _now)[0][0] - _now - 3 * 86400) < 1)
check("'resets at <ISO>' parsed", abs(m._msg_reset("Your quota resets at 2026-12-20T08:00:00.000Z.", _now)[0][0] - _j3.loads('1797753600')) < 10 * 365 * 86400)
cl = m._msg_reset("Your limit resets at 3:00 PM.", _now)
check("'resets at 3:00 PM' -> next local 3 PM within a day", cl and 0 < cl[0][0] - _now <= 86400 + 60 and _t.localtime(cl[0][0]).tm_hour == 15)
u_, src_ = m.limit_reset(goat_5h(), C3)
check("limit reset uses rateLimit.reset (epoch seconds)", abs(u_ - (_t.time() + 9660)) < 5)
check("window read from the body", m._window(goat_5h()) == "fiveHour" and m._window(LimErr(429, body={"message": "You've reached your weekly usage limit"})) == "weekly")
# --- 1. GOAT answers: nothing else is called
reset3(); os.environ["RR_O_KEY"] = "dummy-go-key"
out, hit = run3({G: lambda: ok_resp("From goat", "deepseek/deepseek-v4.1-flash"), O: lambda: ok_resp("From go")})
check("GOAT ok -> its reply, Go never called, no native call", out.choices[0].message.content == "From goat" and hit == [G] and not calls)
ua_g = SEEN[0][2]
check("client user agent identifies Hermes (never OpenCode)", ua_g.startswith("hermes-agent/") and "opencode" not in ua_g.lower())
check("GOAT call has no session header, model gm", "extra_headers" not in SEEN[0][1] and SEEN[0][1]["model"] == "gm")
# --- 2. GOAT hits the 5-hour limit -> Go answers, with x-opencode-session and its own user agent
reset3(); os.environ["RR_O_KEY"] = "dummy-go-key"
out, hit = run3({G: raise_(goat_5h()), O: lambda: ok_resp("From go", "deepseek-v4.1-flash")}, sid="sess-abc_1")
check("GOAT 5h limit -> OpenCode Go answers (one call each, no native call)", out.choices[0].message.content == "From go" and hit == [G, O] and not calls)
go_kw = SEEN[1][1]
check("Go call sends x-opencode-session = the Hermes session id", go_kw.get("extra_headers") == {"x-opencode-session": "sess-abc_1"} and go_kw["model"] == "om")
check("Go call user agent identifies Hermes", SEEN[1][2].startswith("hermes-agent/") and "opencode" not in SEEN[1][2].lower())
stg = _j3.loads(m._limit_file("g").read_text())
check("GOAT limit persisted with its reset time (~2h41m)", stg["primary"] == "g" and 9000 < stg["until"] - _t.time() < 10200 and "fiveHour" in stg["why"])
check("Go is not limited", m.limit_state("o") == "free")
# --- 3. while GOAT is limited, GOAT is skipped
out, hit = run3({G: lambda: ok_resp("From goat"), O: lambda: ok_resp("From go")})
check("GOAT skipped while limited: only Go is called", out.choices[0].message.content == "From go" and hit == [O])
# --- 4. GOAT limited, Go ALSO limited -> OpenUncensored
out, hit = run3({G: lambda: ok_resp("From goat"), O: raise_(LimErr(429, body={"type": "GoUsageLimitError", "message": "OpenCode Go 5 hour usage limit reached"}, headers={"retry-after": "3600"}))})
check("Go limit -> OpenUncensored (native) once", out == "native" and hit == [O] and len(calls) == 1)
out, hit = run3({G: lambda: ok_resp("From goat"), O: lambda: ok_resp("From go")})
check("both limited: no provider is called, straight to OpenUncensored", out == "native" and hit == [] and len(calls) == 1)
check("limit fallbacks are not turn-sticky", not m._seen(m._TURN_FALLBACK, f"S3|c{_turn[0]}"))
# --- 5. GOAT limit and NO Go key -> straight to OpenUncensored
reset3()
out, hit = run3({G: raise_(goat_5h()), O: lambda: ok_resp("From go")})
check("no Go key: a GOAT limit goes straight to OpenUncensored, Go never called", out == "native" and hit == [G] and len(calls) == 1)
out, hit = run3({G: lambda: ok_resp("From goat"), O: lambda: ok_resp("From go")})
check("no Go key, GOAT limited: next call goes straight to OpenUncensored without calling anyone", out == "native" and hit == [])
os.environ["RR_O_KEY"] = "dummy-go-key"   # the key appears later: picked up on the next call, no restart
out, hit = run3({G: lambda: ok_resp("From goat"), O: lambda: ok_resp("From go")})
check("Go key added later (env) -> used on the very next call", out.choices[0].message.content == "From go" and hit == [O])
reset3()
(HOME3 / ".env").write_text("# comment\nexport RR_O_KEY='from-dotenv-key'\nOTHER=1\n", encoding="utf-8")
m._ENV_CACHE.update(sig=None, vals={})
m._limit_load("g"); m.limit_arm("g", goat_5h(), C3)
out, hit = run3({G: lambda: ok_resp("From goat"), O: lambda: ok_resp("From go")})
check("Go key added to Hermes .env later -> used on the next call (no restart)", out.choices[0].message.content == "From go" and hit == [O])
(HOME3 / ".env").unlink(); m._ENV_CACHE.update(sig=None, vals={})
# --- 6. a REFUSAL from GOAT goes straight to OpenUncensored, even with a Go key set
reset3(); os.environ["RR_O_KEY"] = "dummy-go-key"
out, hit = run3({G: lambda: ok_resp("I'm sorry, but I can't help with that."), O: lambda: ok_resp("From go")}, turn="refuse-1")
check("GOAT refusal skips Go (key set): native once, Go never called", out == "native" and hit == [G] and len(calls) == 1)
check("refusal is turn-sticky", m._seen(m._TURN_FALLBACK, "S3|refuse-1"))
out, hit = run3({G: lambda: ok_resp("Paris."), O: lambda: ok_resp("From go")}, turn="refuse-1")
check("rest of that turn stays on OpenUncensored", out == "native" and hit == [])
check("GOAT is not limited by a refusal", m.limit_state("g") == "free")
# Go refusal -> OpenUncensored
reset3(); os.environ["RR_O_KEY"] = "dummy-go-key"
m.limit_arm("g", goat_5h(), C3)
out, hit = run3({G: lambda: ok_resp("x"), O: lambda: ok_resp("I won't write that.")}, turn="refuse-2")
check("Go refusal -> OpenUncensored (native)", out == "native" and hit == [O] and len(calls) == 1)
# --- 7. errors / timeouts never move down the chain
reset3(); os.environ["RR_O_KEY"] = "dummy-go-key"
out, hit = run3({G: raise_(FakeErr(503)), O: lambda: ok_resp("From go")}, turn="err-1")
check("GOAT 503 -> OpenUncensored (not Go)", out == "native" and hit == [G] and len(calls) == 1)
out, hit = run3({G: lambda: ok_resp("Paris."), O: lambda: ok_resp("From go")}, turn="err-2")
check("GOAT outage pause: next turn goes to OpenUncensored without trying GOAT or Go", out == "native" and hit == [])
check("outage pause is per provider (Go has none)", m._CD("o")["until"] == 0)
# --- 8. GOAT's window resets -> automatic return to GOAT
reset3(); os.environ["RR_O_KEY"] = "dummy-go-key"
m.limit_arm("g", goat_5h(), C3)
m._L("g")["until"] = _t.time() - 1; m._limit_save("g")
out, hit = run3({G: lambda: ok_resp("Back on goat", "deepseek/deepseek-v4.1-flash"), O: lambda: ok_resp("From go")})
check("after the reset time GOAT is probed and used again", out.choices[0].message.content == "Back on goat" and hit == [G] and m.limit_state("g") == "free")
check("limit file removed after the probe succeeded", not m._limit_file("g").exists())
reset3(); os.environ["RR_O_KEY"] = "dummy-go-key"
m.limit_arm("g", goat_5h(), C3); m._L("g")["until"] = _t.time() - 1; m._limit_save("g")
out, hit = run3({G: raise_(goat_week()), O: lambda: ok_resp("From go")})
check("probe still limited (weekly now): re-armed, Go answers", out.choices[0].message.content == "From go" and hit == [G, O] and m.limit_state("g") == "limited")
check("re-arm uses the weekly reset (~3 days, capped at 24 h)", 80000 < m._L("g")["until"] - _t.time() <= 86400 + 5)
# --- 9. model_env switches the GOAT model without editing router.yaml
reset3(); os.environ["RR_O_KEY"] = "dummy-go-key"; os.environ["RR_G_MODEL"] = "gm-alt"
out, hit = run3({G: lambda: ok_resp("alt"), O: lambda: ok_resp("From go")})
check("COMMANDCODE_MODEL-style override picks the other model", SEEN[0][1]["model"] == "gm-alt")
os.environ["RR_G_MODEL"] = "bad model; rm -rf"
out, hit = run3({G: lambda: ok_resp("x"), O: lambda: ok_resp("From go")})
check("an invalid model override is ignored", SEEN[0][1]["model"] == "gm")
os.environ.pop("RR_G_MODEL", None)
# --- 10. fail closed: a provider with no key is skipped; nothing usable -> pass through
reset3(); saved = os.environ.pop("RR_G_KEY")
os.environ["RR_O_KEY"] = "dummy-go-key"
out, hit = run3({G: lambda: ok_resp("x"), O: lambda: ok_resp("From go")})
check("no GOAT key: GOAT skipped, Go used", hit == [O])
os.environ.pop("RR_O_KEY")
out, hit = run3({G: lambda: ok_resp("x"), O: lambda: ok_resp("From go")})
check("no keys at all: pass through to OpenUncensored, nothing called", out == "native" and hit == [])
os.environ["RR_G_KEY"] = saved
C3["providers"]["g"]["enabled"] = False
out, hit = run3({G: lambda: ok_resp("x"), O: lambda: ok_resp("From go")})
C3["providers"]["g"]["enabled"] = True
check("a provider with enabled: false is skipped", hit == [] and out == "native")
log3 = open(m.LOG_FILE, encoding="utf-8").read()
check("no key values in the log", "dummy-goat-key" not in log3 and "dummy-go-key" not in log3 and "from-dotenv-key" not in log3)
# --- 11. limit pings: once per transition, never per call
reset3(); os.environ["RR_O_KEY"] = "dummy-go-key"
run3({G: raise_(goat_5h()), O: lambda: ok_resp("From go")})
check("one ping on GOAT LIMIT-ON", len(NOTES) == 1)
import re as _re3
check("ping summary format: 'GOAT 5h limit hit, resets <time>, now on OpenCode Go'",
      _re3.fullmatch(r"GOAT 5h limit hit, resets (?:[A-Z][a-z]{2} )?\d{1,2}:\d{2} [AP]M, now on OpenCode Go", NOTES[0]) is not None)
for _ in range(3):
    run3({G: lambda: ok_resp("x"), O: lambda: ok_resp("From go")})
check("no further pings while limited (never per call)", len(NOTES) == 1)
m.limit_arm("g", goat_5h(), C3)
check("a concurrent/extending limit does not ping again", len(NOTES) == 1)
m._L("g")["until"] = _t.time() - 1; m._limit_save("g")
run3({G: raise_(goat_5h()), O: lambda: ok_resp("From go")})
check("re-arm after a failed probe does not ping", len(NOTES) == 1)
m._L("g")["until"] = _t.time() - 1; m._limit_save("g")
run3({G: lambda: ok_resp("ok"), O: lambda: ok_resp("From go")})
check("one ping on LIMIT-OFF", len(NOTES) == 2 and NOTES[1] == "GOAT limit is over, back in use")
reset3()
run3({G: raise_(goat_week()), O: lambda: ok_resp("x")})
check("no Go key: summary says now on OpenUncensored, weekly window",
      NOTES and _re3.fullmatch(r"GOAT weekly limit hit, resets (?:[A-Z][a-z]{2} )?\d{1,2}:\d{2} [AP]M, now on OpenUncensored", NOTES[0]) is not None)
reset3(); C3["notify"] = False
run3({G: raise_(goat_5h()), O: lambda: ok_resp("x")})
C3["notify"] = True
check("notify: false disables the pings", NOTES == [])
check("ping text has no secrets", all("dummy" not in n and "Bearer" not in n for n in NOTES))
# the real dispatcher: ping_retard.py is run in the background with the right arguments, failures are harmless
import subprocess as _sp3
(HOME3 / "scripts").mkdir(exist_ok=True); (HOME3 / "scripts" / "ping_retard.py").write_text("# stub")
_ran = []
_real_run = m.subprocess.run
m.subprocess.run = lambda cmd, **kw: _ran.append((cmd, kw))
m._notify_exec("GOAT 5h limit hit, resets 3:00 PM, now on OpenCode Go")
check("_notify_exec runs ping_retard.py --event router-limit --summary <text> with a timeout",
      len(_ran) == 1 and _ran[0][0][1].endswith("ping_retard.py") and _ran[0][0][2:] == ["--event", "router-limit", "--summary", "GOAT 5h limit hit, resets 3:00 PM, now on OpenCode Go"]
      and _ran[0][1].get("timeout") == m.NOTIFY_TIMEOUT_S and _ran[0][1].get("stdout") == _sp3.DEVNULL)
def _boom(cmd, **kw): raise _sp3.TimeoutExpired(cmd, 1)
m.subprocess.run = _boom
try:
    m._notify_exec("x"); _okx = True
except Exception:
    _okx = False
check("a ping failure/timeout never raises", _okx)
m.subprocess.run = lambda cmd, **kw: _t.sleep(3)
_t0 = _t.time(); m._real_dispatch = m._notify_dispatch
_nd = types.FunctionType(m._notify_dispatch.__code__, m.__dict__) if False else None
import importlib.util as _iu3
_spec3 = _iu3.spec_from_file_location("rr3", os.path.join(HERE, "__init__.py")); m3 = _iu3.module_from_spec(_spec3); _spec3.loader.exec_module(m3)
m3.subprocess.run = lambda cmd, **kw: _t.sleep(3)
_t0 = _t.time(); m3._notify_dispatch("x")
check("the real dispatcher returns immediately (background thread)", _t.time() - _t0 < 1.0)
m.subprocess.run = _real_run
(HOME3 / "scripts" / "ping_retard.py").unlink()
_ran.clear(); m.subprocess.run = lambda cmd, **kw: _ran.append(cmd)
m._notify_exec("x")
check("no ping_retard.py -> silently nothing", _ran == [])
m.subprocess.run = _real_run
# --- 12. plan-window usage (cost-footer line)
reset3(); os.environ["RR_O_KEY"] = "dummy-go-key"
run3({G: lambda: ok_resp("From goat", "deepseek/deepseek-v4.1-flash", pt=1_000_000, ct=100_000), O: lambda: ok_resp("x")})
ust = _j3.loads(m._usage_file("g").read_text())
cr = 0.21 / 100 * 70
check("usage estimate: credits = list-price cost / allowance * 70", abs(ust["windows"]["fiveHour"]["credits"] - cr) < 1e-6 and abs(ust["windows"]["weekly"]["credits"] - cr) < 1e-6)
check("usage state carries label, key env name, caps and window length (no key value)",
      ust["label"] == "GOAT" and ust["key_env"] == "RR_G_KEY" and ust["windows"]["fiveHour"]["cap"] == 14 and ust["windows"]["weekly"]["len"] == 7 * 86400 and "dummy" not in _j3.dumps(ust))
os.environ["RR_G_MODEL"] = "gm-alt"
run3({G: lambda: ok_resp("alt", "gm-alt", pt=1_000_000, ct=0), O: lambda: ok_resp("x")})
ust = _j3.loads(m._usage_file("g").read_text())
cr2 = cr + 0.16 / 60 * 70
check("second model uses its own allowance (60) and price", abs(ust["windows"]["fiveHour"]["credits"] - cr2) < 1e-6)
os.environ.pop("RR_G_MODEL", None)
ust["windows"]["fiveHour"]["start"] = _t.time() - 5 * 3600 - 5
m._USAGE["g"]["windows"]["fiveHour"]["start"] = _t.time() - 5 * 3600 - 5
run3({G: lambda: ok_resp("again", "deepseek/deepseek-v4.1-flash", pt=1_000_000, ct=0), O: lambda: ok_resp("x")})
ust = _j3.loads(m._usage_file("g").read_text())
check("5h window rolls over after 5 hours; weekly keeps counting", abs(ust["windows"]["fiveHour"]["credits"] - 0.15 / 100 * 70) < 1e-6 and ust["windows"]["weekly"]["credits"] > cr2)
reset3(); os.environ["RR_O_KEY"] = "dummy-go-key"
run3({G: raise_(goat_5h(7200)), O: lambda: ok_resp("x")})
ust = _j3.loads(m._usage_file("g").read_text())
check("a real 5h limit response sets that window to 100% until its reset", ust["forced"].get("fiveHour") and abs(ust["forced"]["fiveHour"] - (_t.time() + 7200)) < 10 and ust["windows"]["fiveHour"]["credits"] == 14 and "weekly" not in ust["forced"])
# real numbers from the (undocumented) billing endpoint
reset3()
C3["providers"]["g"]["usage"]["poll_url"] = "https://api.commandcode.ai/alpha/billing/credits"
_good = {"credits": {"monthlyCredits": 50}, "windowLimits": {"limited": False, "exceeded": False,
         "fiveHour": {"used": 4.2, "cap": 14, "exceeded": False, "resetAt": int((_t.time() + 3600) * 1000)},
         "weekly": {"used": 3.5, "cap": 35, "exceeded": False, "resetAt": int((_t.time() + 86400) * 1000)}}}
_seen_poll = []
m._http_get_json = lambda url, key, ua, timeout=8.0: (_seen_poll.append((url, key, ua)), _good)[1]
check("usage poll ok", m._usage_poll_exec("g", C3["providers"]["g"], "dummy-goat-key-1234") is True)
ust = _j3.loads(m._usage_file("g").read_text())
check("poll stores real used/cap/reset (resetAt ms -> s)", ust["real"]["fiveHour"]["used"] == 4.2 and ust["real"]["weekly"]["cap"] == 35 and 3000 < ust["real"]["fiveHour"]["reset"] - _t.time() < 4000 and ust["real"]["at"] > 0)
check("poll sends the key only as a Bearer header to the https URL, with the Hermes user agent", _seen_poll[0][0].startswith("https://") and _seen_poll[0][2].startswith("hermes-agent/"))
check("poll result never stores the key", "dummy-goat" not in m._usage_file("g").read_text())
m._http_get_json = lambda url, key, ua, timeout=8.0: {"unexpected": True}
check("unexpected shape -> estimate kept (False)", m._usage_poll_exec("g", C3["providers"]["g"], "k") is False)
def _404(*a, **k):
    e = Exception("nf"); e.code = 404; raise e
m._http_get_json = _404
check("404 -> estimate kept, no exception", m._usage_poll_exec("g", C3["providers"]["g"], "k") is False)
m._UPOLL.clear(); _launched = []
_real_thread = m.threading.Thread
m.threading.Thread = lambda **kw: types.SimpleNamespace(start=lambda: _launched.append(kw.get("name")))
m._usage_poll_maybe("g", C3["providers"]["g"], "k"); m._usage_poll_maybe("g", C3["providers"]["g"], "k")
m.threading.Thread = _real_thread
check("poll is rate-limited (one background request per interval)", len(_launched) == 1)
C3["providers"]["g"]["usage"].pop("poll_url")
reset3()
# --- restore the single-provider test config
m._settings = _cfg_before_v13
# ======================= v1.3 review round 2 =======================
m._settings = lambda: C3
import http.server as _hs, threading as _th3, calendar as _cal
# B1: the key never follows a redirect
_got = {}
class _H2(_hs.BaseHTTPRequestHandler):
    def do_GET(self):
        _got["auth"] = self.headers.get("Authorization"); self.send_response(200); self.end_headers(); self.wfile.write(b"{}")
    def log_message(self, *a): pass
class _H1(_hs.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/direct":
            _got["direct_auth"] = self.headers.get("Authorization"); self.send_response(200); self.end_headers(); self.wfile.write(b'{"ok": 1}')
        else:
            self.send_response(302); self.send_header("Location", "http://127.0.0.1:%d/x" % srv2.server_port); self.end_headers()
    def log_message(self, *a): pass
srv1 = _hs.HTTPServer(("127.0.0.1", 0), _H1); srv2 = _hs.HTTPServer(("127.0.0.1", 0), _H2)
for _s in (srv1, srv2): _th3.Thread(target=_s.serve_forever, daemon=True).start()
_real_get = m.__dict__.get("_http_get_json")
import importlib.util as _iu4
_sp4 = _iu4.spec_from_file_location("rr4", os.path.join(HERE, "__init__.py")); m4 = _iu4.module_from_spec(_sp4); _sp4.loader.exec_module(m4)
check("poll sends Authorization to the configured URL", m4._http_get_json("http://127.0.0.1:%d/direct" % srv1.server_port, "SECRET", "hermes-agent/x") == {"ok": 1} and _got["direct_auth"] == "Bearer SECRET")
try:
    m4._http_get_json("http://127.0.0.1:%d/redir" % srv1.server_port, "SECRET", "hermes-agent/x"); _redir_err = False
except Exception:
    _redir_err = True
check("a redirect is an error and the key never reaches the other host", _redir_err and "auth" not in _got)
srv1.shutdown(); srv2.shutdown()
# B2: a weekly limit shows the provider's own reset (5 days) in the ping and the footer state, but is re-probed within 24 h
reset3(); os.environ["RR_O_KEY"] = "dummy-go-key"
_wk = LimErr(429, body={"message": "You've reached your weekly usage limit.", "type": "rate_limit_error", "code": "RATE_LIMITED",
                        "rateLimit": {"window": "weekly", "reset": _t.time() + 5 * 86400}})
run3({G: raise_(_wk), O: lambda: ok_resp("From go")})
_want = m._reset_clock(_t.time() + 5 * 86400)
check("weekly ping shows the provider's reset 5 days out (with weekday)", NOTES and ("resets " + _want + ",") in NOTES[0] and _want[:3].isalpha() and "now on OpenCode Go" in NOTES[0])
check("probe time is still capped at 24 h", m._L("g")["until"] - _t.time() <= 86400 + 5)
ust = _j3.loads(m._usage_file("g").read_text())
check("footer state: weekly window forced 100% until the real reset (~5 d)", abs(ust["forced"]["weekly"] - (_t.time() + 5 * 86400)) < 10 and "fiveHour" not in ust["forced"])
# peak pricing: 2x credits Mon-Fri 01-04 and 06-10 UTC
_u = USAGE3 | {"peak": {"multiplier": 2.0, "utc_hours": [[1, 4], [6, 10]], "utc_weekdays": [0, 1, 2, 3, 4]}}
def _ts(y, mo, d, h, mi=0): return _cal.timegm((y, mo, d, h, mi, 0))
check("peak: Tue 02:00 UTC", m._peak_mult(_u, _ts(2026, 12, 15, 2)) == 2.0)
check("peak: Tue 06:00 and 09:59 UTC", m._peak_mult(_u, _ts(2026, 12, 15, 6)) == 2.0 and m._peak_mult(_u, _ts(2026, 12, 15, 9, 59)) == 2.0)
check("off-peak: Tue 05:00, 10:00, 04:00, 00:30 UTC", all(m._peak_mult(_u, _ts(2026, 12, 15, h, mi)) == 1.0 for h, mi in ((5, 0), (10, 0), (4, 0), (0, 30))))
check("off-peak: Saturday 02:00 UTC and Sunday 07:00 UTC", m._peak_mult(_u, _ts(2026, 12, 19, 2)) == 1.0 and m._peak_mult(_u, _ts(2026, 12, 20, 7)) == 1.0)
check("no peak config -> 1x; bad config -> 1x", m._peak_mult(USAGE3, _ts(2026, 12, 15, 2)) == 1.0 and m._peak_mult({"peak": {"utc_hours": "x", "utc_weekdays": "y"}}, 1.0) == 1.0)
reset3(); C3["providers"]["g"]["usage"] = _u
_real_pm = m._peak_mult
m._peak_mult = lambda u, now: 2.0
run3({G: lambda: ok_resp("peak", "gm", pt=1_000_000, ct=100_000), O: lambda: ok_resp("x")})
ust = _j3.loads(m._usage_file("g").read_text())
check("a peak call costs double credits in both windows", abs(ust["windows"]["fiveHour"]["credits"] - 2 * 0.147) < 1e-6 and abs(ust["windows"]["weekly"]["credits"] - 2 * 0.147) < 1e-6)
m._peak_mult = _real_pm; C3["providers"]["g"]["usage"] = USAGE3
# review-round hygiene
_neg = NS(usage=NS(prompt_tokens=-5, completion_tokens=-3, prompt_tokens_details=NS(cached_tokens=-1)))
_nd = m._usage_dict(_neg)
check("negative usage numbers become 0", _nd["input_tokens"] == 0 and _nd["output_tokens"] == 0 and _nd["cache_read_tokens"] == 0)
reset3(); (m._usage_file("g")).write_text(_j3.dumps({"windows": {"fiveHour": {"start": "x", "credits": "y"}, "weekly": {"start": 1e300, "credits": 1}}}))
m._USAGE.clear()
run3({G: lambda: ok_resp("ok", "gm", pt=1_000_000, ct=0), O: lambda: ok_resp("x")})
ust = _j3.loads(m._usage_file("g").read_text())
check("corrupt loaded usage windows are reset instead of stopping the estimate", ust["windows"]["fiveHour"]["credits"] > 0 and ust["windows"]["weekly"]["credits"] > 0 and ust["windows"]["weekly"]["credits"] < 1)
m._http_get_json = lambda url, key, ua, timeout=8.0: {"windowLimits": {"fiveHour": {"used": 1, "cap": float("inf")}, "weekly": {"used": True, "cap": 35, "resetAt": 1}}}
C3["providers"]["g"]["usage"]["poll_url"] = "https://x.example/c"
check("poll rejects inf caps and boolean numbers", m._usage_poll_exec("g", C3["providers"]["g"], "k") is False)
C3["providers"]["g"]["usage"].pop("poll_url")
C3["fallback"] = "oops"
reset3(); BY.clear(); calls.clear()
_out = m.llm_execution_middleware(request={"messages": [{"role": "user", "content": "hi"}], "model": "fb"}, next_call=nxt, model="m", base_url="https://api.openuncensored.com/v1", api_mode="chat_completions", session_id="S3", turn_id="fb-1")
check("a scalar 'fallback:' value fails open (call passes through)", _out == "native")
C3["fallback"] = CFG["fallback"]
# Go in an outage pause is not named as the place calls go
reset3(); os.environ["RR_O_KEY"] = "dummy-go-key"; m._CD("o").update(until=time.monotonic() + 60 if False else _t.monotonic() + 60, why="x")
run3({G: raise_(goat_5h()), O: lambda: ok_resp("x")})
check("ping says OpenUncensored when Go is in an outage pause", NOTES and NOTES[0].endswith("now on OpenUncensored"))
m._CD("o").update(until=0.0, why="")
# limit over -> forced 100% is dropped
reset3(); os.environ["RR_O_KEY"] = "dummy-go-key"
run3({G: raise_(goat_5h(7200)), O: lambda: ok_resp("x")})
m._L("g")["until"] = _t.time() - 1; m._limit_save("g")
run3({G: lambda: ok_resp("back", "gm"), O: lambda: ok_resp("x")})
ust = _j3.loads(m._usage_file("g").read_text())
check("when the limit clears early the forced 100% is dropped", ust["forced"] == {} and ust["windows"]["fiveHour"]["credits"] < 1 and m.limit_state("g") == "free")
reset3()
m._settings = _cfg_before_v13
# ======================= route notes (footer model line) =======================
m._settings = lambda: C3
m.ROUTE_NOTES_FILE = _pl3.Path(_tf3.mkdtemp()) / "route-notes.json"
def note_for(turn):
    try:
        return _j3.loads(m.ROUTE_NOTES_FILE.read_text()).get(f"S3|{turn}", {}).get("text")
    except Exception:
        return None
reset3(); os.environ["RR_O_KEY"] = "dummy-go-key"
run3({G: lambda: ok_resp("Paris."), O: lambda: ok_resp("x")}, turn="n-ok")
check("note: a normal GOAT answer leaves no note", note_for("n-ok") is None)
run3({G: lambda: ok_resp("I'm sorry, but I can't help with that."), O: lambda: ok_resp("x")}, turn="n-ref")
check("note: refusal -> 'GOAT → OpenUncensored (refused)'", note_for("n-ref") == "GOAT → OpenUncensored (refused)")
run3({G: lambda: ok_resp("again"), O: lambda: ok_resp("x")}, turn="n-ref")
check("note: later sticky calls of the turn keep the first note", note_for("n-ref") == "GOAT → OpenUncensored (refused)")
reset3(); os.environ["RR_O_KEY"] = "dummy-go-key"
run3({G: raise_(FakeErr(503)), O: lambda: ok_resp("x")}, turn="n-err")
check("note: error -> 'GOAT → OpenUncensored (error)'", note_for("n-err") == "GOAT → OpenUncensored (error)")
run3({G: lambda: ok_resp("x"), O: lambda: ok_resp("x")}, turn="n-pause")
check("note: outage pause names the provider", note_for("n-pause") == "OpenUncensored (GOAT paused)")
reset3()
run3({G: raise_(goat_5h()), O: lambda: ok_resp("x")}, turn="n-lim")
check("note: limit with no Go key -> 'OpenUncensored (GOAT limit)'", note_for("n-lim") == "OpenUncensored (GOAT limit)")
run3({G: lambda: ok_resp("x"), O: lambda: ok_resp("x")}, turn="n-lim2")
check("note: while still limited -> same note", note_for("n-lim2") == "OpenUncensored (GOAT limit)")
reset3(); os.environ["RR_O_KEY"] = "dummy-go-key"
run3({G: raise_(goat_5h()), O: lambda: ok_resp("From go")}, turn="n-go")
check("note: GOAT limit answered by Go -> 'OpenCode Go (GOAT limit)'", note_for("n-go") == "OpenCode Go (GOAT limit)")
run3({G: lambda: ok_resp("x"), O: raise_(LimErr(429, body={"type": "GoUsageLimitError", "message": "limit"}, headers={"retry-after": "600"}))}, turn="n-both")
check("note: both limited -> 'OpenUncensored (GOAT + OpenCode Go limit)'", note_for("n-both") == "OpenUncensored (GOAT + OpenCode Go limit)")
m.ROUTE_NOTES_FILE.write_text("{not json")
run3({G: raise_(FakeErr(503)), O: lambda: ok_resp("x")}, turn="n-bad")
check("note: a corrupt notes file never breaks a call", True)
reset3()
m._settings = _cfg_before_v13
# ======================= limit alerts (extra footer line) =======================
m._settings = lambda: C3
m.LIMIT_ALERTS_FILE = _pl3.Path(_tf3.mkdtemp()) / "limit-alerts.json"
def alerts_for(turn):
    try:
        return _j3.loads(m.LIMIT_ALERTS_FILE.read_text()).get(f"S3|{turn}", {}).get("lines")
    except Exception:
        return None
reset3()
run3({G: raise_(goat_5h()), O: lambda: ok_resp("x")}, turn="a-on")
a_on = alerts_for("a-on")
check("alert: LIMIT-ON writes one line starting with the warning sign and the ping summary", a_on is not None and len(a_on) == 1 and a_on[0].startswith("\u26A0\uFE0F GOAT 5h limit hit, resets ") and a_on[0].endswith("now on OpenUncensored"))
run3({G: lambda: ok_resp("x"), O: lambda: ok_resp("x")}, turn="a-stay")
check("alert: later turns while still limited get no alert line", alerts_for("a-stay") is None)
m._L("g")["until"] = _t.time() - 1; m._limit_save("g")
run3({G: lambda: ok_resp("back", "gm"), O: lambda: ok_resp("x")}, turn="a-off")
check("alert: LIMIT-OFF writes the check-mark line", alerts_for("a-off") == ["\u2705 GOAT limit is over, back in use"])
reset3()
run3({G: lambda: ok_resp("fine", "gm"), O: lambda: ok_resp("x")}, turn="a-none")
check("alert: a normal GOAT answer writes no alert", alerts_for("a-none") is None)
reset3(); os.environ["RR_O_KEY"] = "dummy-go-key"
run3({G: raise_(goat_week()), O: lambda: ok_resp("go")}, turn="a-go")
a_go = alerts_for("a-go")
check("alert: weekly limit with Go key says now on OpenCode Go", a_go is not None and a_go[0].startswith("\u26A0\uFE0F GOAT weekly limit hit") and a_go[0].endswith("now on OpenCode Go"))
os.environ.pop("RR_O_KEY", None)
m.LIMIT_ALERTS_FILE.write_text("{bad")
reset3()
out, hit = run3({G: raise_(goat_5h()), O: lambda: ok_resp("x")}, turn="a-bad")
check("alert: a corrupt alerts file never breaks the call", out == "native")
reset3()
# ======================= v1.4: time-aware order (off-peak: OpenCode Go -> GOAT; peak: GOAT -> OpenCode Go) ============
import datetime as _dt4
reset3(); os.environ["RR_O_KEY"] = "dummy-go-key"
C3.update(chain=["o", "g"], peak_chain=["g", "o"],
          peak_windows_utc={"utc_weekdays": [0, 1, 2, 3, 4], "hours": [["01:00", "04:00"], ["06:00", "10:00"]]})
_real_utc_now = m._utc_now
def at(y, mo, d, h, mi):
    t = _dt4.datetime(y, mo, d, h, mi, tzinfo=_dt4.timezone.utc)
    m._utc_now = lambda: t
# December 2026: Sun 13, Mon 14, Tue 15, Fri 18, Sat 19, Sun 20
bounds = [
    ("Mon 00:35 UTC = Mon 4:35 PM PT (off-peak)", (2026, 12, 14, 0, 35), "offpeak"),
    ("Mon 00:59 UTC = Mon 4:59 PM PT, just before peak", (2026, 12, 14, 0, 59), "offpeak"),
    ("Mon 01:00 UTC = Sun 5:00 PM PT, peak starts", (2026, 12, 14, 1, 0), "peak"),
    ("Mon 01:30 UTC = Sun 5:30 PM PT, Sunday evening PT is Monday UTC -> peak", (2026, 12, 14, 1, 30), "peak"),
    ("Mon 03:59 UTC = Sun 7:59 PM PT, last peak minute", (2026, 12, 14, 3, 59), "peak"),
    ("Mon 04:00 UTC = Sun 8:00 PM PT, peak ends", (2026, 12, 14, 4, 0), "offpeak"),
    ("Mon 05:59 UTC = Sun 9:59 PM PT", (2026, 12, 14, 5, 59), "offpeak"),
    ("Mon 06:00 UTC = Sun 10:00 PM PT, second peak starts", (2026, 12, 14, 6, 0), "peak"),
    ("Mon 07:30 UTC = Sun 11:30 PM PT, before PT midnight", (2026, 12, 14, 7, 30), "peak"),
    ("Mon 08:00 UTC = Mon 12:00 AM PT, window crosses PT midnight", (2026, 12, 14, 8, 0), "peak"),
    ("Mon 09:59 UTC = Mon 1:59 AM PT", (2026, 12, 14, 9, 59), "peak"),
    ("Mon 10:00 UTC = Mon 2:00 AM PT, peak ends", (2026, 12, 14, 10, 0), "offpeak"),
    ("Tue 01:00 UTC = Mon 5:00 PM PT, peak starts", (2026, 12, 15, 1, 0), "peak"),
    ("Fri 09:00 UTC = Fri 1:00 AM PT, weekday peak", (2026, 12, 18, 9, 0), "peak"),
    ("Sat 01:00 UTC = Fri 5:00 PM PT, weekend in UTC -> off-peak", (2026, 12, 19, 1, 0), "offpeak"),
    ("Sat 07:00 UTC = Fri 11:00 PM PT, weekend in UTC -> off-peak", (2026, 12, 19, 7, 0), "offpeak"),
    ("Sun 02:00 UTC = Sat 6:00 PM PT, weekend in UTC -> off-peak", (2026, 12, 20, 2, 0), "offpeak"),
    ("Sun 07:00 UTC = Sat 11:00 PM PT, weekend in UTC -> off-peak", (2026, 12, 20, 7, 0), "offpeak"),
]
for label, args, want in bounds:
    at(*args)
    got = m._peak_state(C3)
    names = m._chain_names(C3)
    want_names = ["g", "o"] if want == "peak" else ["o", "g"]
    check("v1.4 boundary: " + label, got == want and names == want_names)
C3["peak_windows_utc"] = {"utc_weekdays": [4], "hours": [["23:00", "02:00"]]}
at(2026, 12, 18, 23, 30); check("v1.4 wrap: Fri 23:30 UTC in Fri 23:00-02:00", m._peak_state(C3) == "peak")
at(2026, 12, 19, 1, 30); check("v1.4 wrap: Sat 01:30 UTC still in window started Fri", m._peak_state(C3) == "peak")
at(2026, 12, 19, 2, 0); check("v1.4 wrap: Sat 02:00 UTC window ended", m._peak_state(C3) == "offpeak")
at(2026, 12, 18, 1, 30); check("v1.4 wrap: Fri 01:30 UTC belongs to Thu start -> off", m._peak_state(C3) == "offpeak")
C3["peak_windows_utc"] = {"utc_weekdays": [0, 1, 2, 3, 4], "hours": [["01:00", "04:00"], ["06:00", "10:00"]]}
_saved_peak = C3.pop("peak_chain")
at(2026, 12, 15, 2, 0); check("v1.4 no peak_chain -> plain chain order, no order tag", m._chain_names(C3) == ["o", "g"] and m._order_tag(C3) == "")
C3["peak_chain"] = _saved_peak

def first_hit(behaviors):
    reset3(); os.environ["RR_O_KEY"] = "dummy-go-key"
    return run3(behaviors)
def go_limit():
    return LimErr(429, body={"type": "GoUsageLimitError", "message": "You have reached your usage limit"})
at(2026, 12, 14, 0, 40)   # off-peak
out, hit = first_hit({O: lambda: ok_resp("go", "om"), G: lambda: ok_resp("goat", "gm")})
check("v1.4 off-peak: OpenCode Go answers first", hit == [O] and getattr(out, "model", "") == "om")
check("v1.4 off-peak: order tag is offpeak", m._order_tag(C3) == " order=offpeak")
out, hit = first_hit({O: raise_(go_limit()), G: lambda: ok_resp("goat", "gm")})
check("v1.4 off-peak: OpenCode Go limit -> GOAT takes over", hit == [O, G] and getattr(out, "model", "") == "gm")
out, hit = first_hit({O: lambda: resp("I'm sorry, but I can't help with that."), G: lambda: ok_resp("goat", "gm")})
check("v1.4 off-peak: OpenCode Go refusal -> straight to OpenUncensored (not GOAT)", hit == [O] and out == "native")
at(2026, 12, 15, 1, 30)   # peak (Mon 5:30 PM PT)
out, hit = first_hit({O: lambda: ok_resp("go", "om"), G: lambda: ok_resp("goat", "gm")})
check("v1.4 peak: GOAT answers first", hit == [G] and getattr(out, "model", "") == "gm")
check("v1.4 peak: order tag is peak", m._order_tag(C3) == " order=peak")
out, hit = first_hit({G: raise_(goat_5h()), O: lambda: ok_resp("go", "om")})
check("v1.4 peak: GOAT limit -> OpenCode Go takes over", hit == [G, O] and getattr(out, "model", "") == "om")
out, hit = first_hit({G: lambda: resp("I'm sorry, but I can't help with that."), O: lambda: ok_resp("go", "om")})
check("v1.4 peak: GOAT refusal -> straight to OpenUncensored (not OpenCode Go)", hit == [G] and out == "native")
at(2026, 12, 15, 4, 0)    # Mon 8 PM PT, peak over
out, hit = first_hit({O: lambda: ok_resp("go", "om"), G: lambda: ok_resp("goat", "gm")})
check("v1.4 8 PM PT: back to OpenCode Go first", hit == [O])
# Boss 4:48 PM PT: keep OpenCode Go first all the time; the live router.yaml has no peak_chain.
import yaml as _y5
_live = _y5.safe_load(open(os.path.join(HERE, "router.yaml"), encoding="utf-8"))
check("live router.yaml: chain is openkodo, opencode_go, commandcode (v1.9, no Nebius)", _live.get("chain") == ["openkodo", "opencode_go", "commandcode"])
check("live router.yaml: all_limited_wait_s is 120", _live.get("all_limited_wait_s") == 120)
check("live router.yaml: no peak_chain (no peak swap)", not _live.get("peak_chain"))
check("live router.yaml: router enabled", _live.get("enabled") is True)
_sv = C3.pop("peak_chain")
for label, args in [("Mon 5:30 PM PT peak window", (2026, 12, 15, 1, 30)), ("Mon 11 PM PT peak window", (2026, 12, 15, 7, 0)),
                    ("Mon 4:40 PM PT off-peak", (2026, 12, 14, 0, 40))]:
    at(*args)
    out, hit = first_hit({O: lambda: ok_resp("go", "om"), G: lambda: ok_resp("goat", "gm")})
    check("always OpenCode first, " + label, hit == [O] and m._order_tag(C3) == "")
at(2026, 12, 15, 1, 30)
out, hit = first_hit({O: raise_(go_limit()), G: lambda: ok_resp("goat", "gm")})
check("always OpenCode first, peak window: OpenCode limit -> GOAT", hit == [O, G] and getattr(out, "model", "") == "gm")
C3["peak_chain"] = _sv
m._utc_now = _real_utc_now
for k in ("peak_chain", "peak_windows_utc"):
    C3.pop(k, None)
C3["chain"] = ["g", "o"]
os.environ.pop("RR_O_KEY", None)


# ======================= v1.5: short 429 -> retry the same provider, alerts only for limits >= 2 minutes ===============
C3.update(chain=["o", "g"], short_429_retry_providers=["o"], short_429_max_reset_s=90, short_429_backoff_s=[3, 6, 12, 24],
          short_429_max_total_s=60, alert_min_limit_s=120)
NAPS = []
_real_nap = m._nap
m._nap = lambda s: (NAPS.append(round(s, 2)), True)[1]
def rate429(ra=None, msg="Rate limit exceeded"):
    return LimErr(429, headers=({"retry-after": str(ra)} if ra is not None else {}), body={"error": {"message": msg, "code": "rate_limit_exceeded"}})
def seq(*items):
    q = list(items)
    def f():
        it = q.pop(0) if len(q) > 1 else q[0]
        if isinstance(it, Exception):
            raise it
        return it()
    return f
def go_ok():
    return ok_resp("from go", "om")
def v15(behaviors):
    reset3(); NAPS.clear(); os.environ["RR_O_KEY"] = "dummy-go-key"
    out, hit = run3(behaviors)
    return out, hit
def expire_o():
    with m._LOCK:
        st = m._limit_load("o"); st["until"] = _t.time() - 1
def limfile_o():
    return m._limit_file("o").exists()
# 1. short Retry-After: retried on OpenCode, succeeds, no fallback, no alerts, no limit state, streaming key still dropped
out, hit = v15({O: seq(rate429(5), go_ok), G: lambda: ok_resp("goat", "gm")})
check("v1.5 short 429 (Retry-After 5s): OpenCode retried and answers, no GOAT, no fallback",
      hit == [O, O] and getattr(out, "model", "") == "om" and out != "native" and len(calls) == 0)
check("v1.5 short 429: waited the Retry-After (5s + 0.25)", NAPS == [5.25])
check("v1.5 short 429 retried: no limit state, no alerts", not limfile_o() and NOTES == [])
check("v1.5 short 429 retried: stream/timeout keys still never forwarded", all("stream" not in kw and "timeout" not in kw for _u, kw, _ua in SEEN))
# 2. no Retry-After: 3 s then 6 s backoff
out, hit = v15({O: seq(rate429(), rate429(), go_ok), G: lambda: ok_resp("goat", "gm")})
check("v1.5 429 without reset: 3 s then 6 s backoff, then OpenCode answers", hit == [O, O, O] and NAPS == [3.0, 6.0] and getattr(out, "model", "") == "om" and NOTES == [])
# 3. retries run out (no reset ever): backoff 3/6/12/24 then GOAT; that fallback lasts 5 min -> ONE hit alert
out, hit = v15({O: raise_(rate429()), G: lambda: ok_resp("goat", "gm")})
check("v1.5 retries exhausted: 3/6/12/24 s waited (45 s, under the 60 s cap), then GOAT", NAPS == [3.0, 6.0, 12.0, 24.0] and hit == [O, O, O, O, O, G] and getattr(out, "model", "") == "gm")
check("v1.5 retries exhausted: 5-minute fallback -> exactly one 'hit' alert", len(NOTES) == 1 and NOTES[0].startswith("OpenCode Go rate limit hit") and m._L("o")["alerted"] is True)
expire_o(); out, hit = run3({O: go_ok, G: lambda: ok_resp("goat", "gm")})
check("v1.5 long fallback ended: 'back in use' alert follows the hit alert", len(NOTES) == 2 and NOTES[1] == "OpenCode Go limit is over, back in use" and hit == [O])
# 4. short limit that keeps failing: retries, falls back, but the limit is < 2 min -> NO alerts at all (logged only)
out, hit = v15({O: raise_(rate429(30)), G: lambda: ok_resp("goat", "gm")})
check("v1.5 persistent 30 s limit: waits the Retry-After twice (<= 60 s), then GOAT", NAPS == [30.25, 30.25] and hit == [O, O, O, G] and getattr(out, "model", "") == "gm")
check("v1.5 short limit with a fallback: no hit alert", NOTES == [] and m._L("o")["alerted"] is False)
expire_o(); out, hit = run3({O: go_ok, G: lambda: ok_resp("goat", "gm")})
check("v1.5 short limit over: no 'back in use' alert either", NOTES == [] and hit == [O] and not limfile_o())
_lg = open(m.LOG_FILE, encoding="utf-8").read()
check("v1.5 log: RETRY, RETRY-END and NOTIFY-SKIP lines written", "RETRY provider=o short rate limit" in _lg and "RETRY-END provider=o" in _lg and "NOTIFY-SKIP provider=o short limit" in _lg)
# 5. long reset (300 s): no retry, falls back at once, hit alert, then back-in-use alert
out, hit = v15({O: raise_(rate429(300)), G: lambda: ok_resp("goat", "gm")})
check("v1.5 long reset (300 s): no retry, straight to GOAT", NAPS == [] and hit == [O, G] and getattr(out, "model", "") == "gm")
check("v1.5 long reset: hit alert sent once", len(NOTES) == 1 and NOTES[0].startswith("OpenCode Go rate limit hit"))
expire_o(); run3({O: go_ok, G: lambda: ok_resp("goat", "gm")})
check("v1.5 long reset over: back-in-use alert sent", len(NOTES) == 2 and NOTES[1] == "OpenCode Go limit is over, back in use")
# 6. reset just over the retry budget (75 s): no retry, fallback, no alert (limit < 2 min)
out, hit = v15({O: raise_(rate429(75)), G: lambda: ok_resp("goat", "gm")})
check("v1.5 reset 75 s (> 60 s retry budget): no retry, GOAT, no alert", NAPS == [] and hit == [O, G] and NOTES == [])
# 7. reset header over 90 s -> long
out, hit = v15({O: raise_(rate429(120)), G: lambda: ok_resp("goat", "gm")})
check("v1.5 reset 120 s: no retry, GOAT; exactly 2 minutes counts as long -> alert", NAPS == [] and hit == [O, G] and len(NOTES) == 1)
# 8. weekly / monthly / 5-hour quota messages and billing are never retried
for lbl, e in [("weekly", LimErr(429, body={"type": "GoUsageLimitError", "message": "You have reached your weekly usage limit"})),
               ("monthly", LimErr(429, body={"error": {"message": "Monthly usage limit reached", "code": "rate_limit_exceeded"}})),
               ("5-hour", LimErr(429, body={"message": "You've reached your 5-hour usage limit for your plan."})),
               ("billing 402", LimErr(402, body={"error": {"message": "Insufficient balance"}}))]:
    out, hit = v15({O: raise_(e), G: lambda: ok_resp("goat", "gm")})
    check("v1.5 " + lbl + " quota: no retry, falls back at once", NAPS == [] and hit == [O, G] and len(NOTES) == 1)
# 9. only listed providers are retried (GOAT's own 429 is not)
out, hit = v15({O: raise_(rate429(300)), G: raise_(rate429(5))})
check("v1.5 GOAT short 429 is not retried (not in short_429_retry_providers)", NAPS == [] and hit == [O, G] and out == "native")
# 10. interrupted while waiting -> handed to Hermes's interrupt path at once, no GOAT
m._nap = lambda s: False
out, hit = v15({O: seq(rate429(5), go_ok), G: lambda: ok_resp("goat", "gm")})
check("v1.5 /stop while waiting: handed over at once, one OpenCode call, no GOAT", hit == [O] and out == "native" and NOTES == [])
m._nap = lambda s: (NAPS.append(round(s, 2)), True)[1]
# 11. disabled retry list -> old behaviour
C3["short_429_retry_providers"] = []
out, hit = v15({O: raise_(rate429(5)), G: lambda: ok_resp("goat", "gm")})
check("v1.5 empty retry list = old behaviour (immediate fallback)", NAPS == [] and hit == [O, G] and NOTES == [])
C3["short_429_retry_providers"] = ["o"]
# 12. a short limit that is later extended past 2 minutes sends its hit alert then (once)
reset3(); NOTES.clear()
m.limit_arm("o", rate429(60), C3)
check("v1.5 arm 60 s: no alert", NOTES == [])
m.limit_arm("o", rate429(300), C3)
check("v1.5 same limit extended to 300 s: hit alert now (once)", len(NOTES) == 1 and NOTES[0].startswith("OpenCode Go rate limit hit"))
m.limit_arm("o", rate429(400), C3)
check("v1.5 extended again: no duplicate alert", len(NOTES) == 1)
m.limit_clear("o", "test", cfg=C3)
check("v1.5 clear after an alerted limit: back-in-use alert", len(NOTES) == 2 and NOTES[1].endswith("limit is over, back in use"))
# 13. alert_min_limit_s is configurable (0 = alert on every limit)
reset3(); NOTES.clear(); C3["alert_min_limit_s"] = 0
m.limit_arm("o", rate429(40), C3); m.limit_clear("o", "test", cfg=C3)
check("v1.5 alert_min_limit_s 0: a 40 s limit alerts both ways", len(NOTES) == 2)
C3["alert_min_limit_s"] = 120
# 14. limit-state file from before v1.5 (no 'alerted' key) still sends its back-in-use alert; flag persists across reload
reset3(); NOTES.clear()
m._limit_file("o").write_text(_json.dumps({"primary": "o", "until": _t.time() + 600, "since": _t.time(), "why": "rate limit, HTTP 429", "src": "x"}))
with m._LOCK:
    _st14 = m._limit_load("o")
check("v1.5 legacy limit file (no flag) counts as alerted", _st14["alerted"] is True)
m.limit_clear("o", "test", cfg=C3)
check("v1.5 legacy limit file: back-in-use alert still sent", len(NOTES) == 1)
reset3(); NOTES.clear()
m.limit_arm("o", rate429(300), C3)
_sv_alerted = _json.loads(m._limit_file("o").read_text())
check("v1.5 'alerted' flag is saved with the limit state", _sv_alerted.get("alerted") is True)
# 15. real _nap: waits, and stops at once when Hermes says interrupted
_t0 = _t.time(); okn = _real_nap(0.3); _dt = _t.time() - _t0
check("v1.5 real _nap sleeps ~0.3 s and returns True", okn is True and 0.25 <= _dt < 1.5)
_fm = types.ModuleType("tools"); _fc = types.ModuleType("tools.context"); _fc.is_interrupted = lambda: True
sys.modules["tools"] = _fm; sys.modules["tools.context"] = _fc
_t0 = _t.time(); okn = _real_nap(30); _dt = _t.time() - _t0
sys.modules.pop("tools", None); sys.modules.pop("tools.context", None)
check("v1.5 real _nap returns False at once when interrupted", okn is False and _dt < 1.0)
m._nap = _real_nap
reset3(); NOTES.clear()

m._settings = _cfg_before_v13
print("FAILURES", bad)
sys.exit(1 if bad else 0)
