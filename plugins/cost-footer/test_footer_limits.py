"""Tests for the cost-footer v3.3.0 GOAT plan-limit segment. Run: python3 test_footer_limits.py (no Hermes needed)."""
import importlib.util, json, os, pathlib, sys, tempfile, time

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("cf", os.path.join(HERE, "__init__.py"))
cf = importlib.util.module_from_spec(spec); sys.modules["cf"] = cf; spec.loader.exec_module(cf)
cf.SIMPLE_FOOTER = False  # this file covers the classic two-line footer and the legacy GOAT segment
bad = 0
def check(name, cond):
    global bad
    if not cond:
        bad += 1; print("BAD", name)
    else:
        print(" ok ", name)

HOME = pathlib.Path(tempfile.mkdtemp()); os.environ["HERMES_HOME"] = str(HOME)
cf.USAGE_FILE = HOME / "usage.json"
RR = HOME / "plugins" / "refusal-router"; RR.mkdir(parents=True)
os.environ.pop("COMMANDCODE_API_KEY", None)
now = time.time()
def state(**kw):
    d = {"v": 1, "label": "GOAT", "key_env": "COMMANDCODE_API_KEY",
         "windows": {"fiveHour": {"start": now - 600, "credits": 4.9, "len": 18000, "cap": 14},
                     "weekly": {"start": now - 86400, "credits": 3.5, "len": 604800, "cap": 35}},
         "real": {}, "forced": {}, "updated": now}
    d.update(kw); (RR / "usage-state-commandcode.json").write_text(json.dumps(d))
state()
check("no GOAT key -> no segment (shown only when the key is set)", cf.limits_segment(now) == "")
os.environ["COMMANDCODE_API_KEY"] = "dummy-key-value"
seg = cf.limits_segment(now)
check("estimate: 'GOAT 5h ~35% · Week ~10%'", seg == "GOAT 5h ~35% · Week ~10%")
check("one short line, no secret", "\n" not in seg and "dummy" not in seg and len(seg) < 40)
os.environ.pop("COMMANDCODE_API_KEY")
(HOME / ".env").write_text("COMMANDCODE_API_KEY='abc'\n", encoding="utf-8")
check("key in Hermes .env counts as set", cf.limits_segment(now) == seg)
(HOME / ".env").write_text("COMMANDCODE_API_KEY=\n", encoding="utf-8")
check("empty key in .env -> hidden", cf.limits_segment(now) == "")
(HOME / ".env").unlink(); os.environ["COMMANDCODE_API_KEY"] = "k"
state(real={"at": now - 30, "fiveHour": {"used": 7, "cap": 14, "reset": now + 3600, "exceeded": False},
            "weekly": {"used": 1.75, "cap": 35, "reset": now + 86400, "exceeded": False}})
check("real numbers shown without '~'", cf.limits_segment(now) == "GOAT 5h 50% · Week 5%")
state(real={"at": now - 3000, "fiveHour": {"used": 7, "cap": 14, "reset": now + 3600, "exceeded": False}})
check("stale real numbers (>15 min) fall back to the estimate", cf.limits_segment(now) == "GOAT 5h ~35% · Week ~10%")
state(forced={"fiveHour": now + 7200})
s100 = cf.limits_segment(now)
check("forced window (real limit response) -> 100% with reset time, no '~'", s100.startswith("GOAT 5h 100% (resets ") and s100.endswith(") · Week ~10%"))
state(forced={"fiveHour": now - 5})
check("forced window past its reset -> back to the estimate", cf.limits_segment(now) == "GOAT 5h ~35% · Week ~10%")
state(windows={"fiveHour": {"start": now - 20000, "credits": 9, "len": 18000, "cap": 14}, "weekly": {"start": now - 86400, "credits": 3.5, "len": 604800, "cap": 35}})
check("expired 5h window shows ~0%", cf.limits_segment(now) == "GOAT 5h ~0% · Week ~10%")
state(windows={"fiveHour": {"start": 0, "credits": 0, "len": 18000, "cap": 14}, "weekly": {"start": 0, "credits": 0, "len": 604800, "cap": 35}})
check("unused windows show ~0%", cf.limits_segment(now) == "GOAT 5h ~0% · Week ~0%")
(RR / "usage-state-commandcode.json").write_text("{not json")
check("corrupt state file -> nothing, no exception", cf.limits_segment(now) == "")
(RR / "usage-state-commandcode.json").unlink()
check("no state file -> nothing", cf.limits_segment(now) == "")
state(label="GOAT<script>\nx")
check("label is sanitised", "\n" not in cf.limits_segment(now) and "<" not in cf.limits_segment(now))
state()
# format + strip
line = cf.format_footer(1000, 50, 1, 0.01, models=[("goat-deepseek", 0.01)], ctx_pct=2.0, extra=seg)
check("footer's second line carries the segment", line.split("\n")[1] == "\U0001F9E0 goat-deepseek · ctx 2.0% · " + seg)
check("without extra the footer is unchanged", "GOAT" not in cf.format_footer(1000, 50, 1, 0.01, models=[("a", 0.01)], ctx_pct=2.0))
reply = line + "\n\nHello there"
check("strip_footer removes the whole footer including the GOAT segment", cf.strip_footer(reply) == "Hello there")
check("bottom position stripped too", cf.strip_footer("Hello there\n\n" + line) == "Hello there")
req = {"messages": [{"role": "user", "content": "hi"}, {"role": "assistant", "content": reply}, {"role": "user", "content": "next"}]}
out = cf.llm_request_middleware(request=req)
sent = out["request"]["messages"]
check("llm_request middleware strips the footer (and GOAT line) from what is sent to the model",
      sent[1]["content"] == "Hello there" and "GOAT" not in json.dumps(sent) and "this task" not in json.dumps(sent))
check("stored history (the original request object) is untouched", "GOAT" in req["messages"][1]["content"])
cfg = HOME / "cost-footer.json"
cfg.write_text(json.dumps({"strip_from_history": False}))
check("strip_from_history false -> middleware does nothing", cf.llm_request_middleware(request=req) is None)
cfg.unlink(missing_ok=True)
# end to end: a router reply served as GOAT, footer on top with the segment
cf.post_api_request(session_id="s1", turn_id="t1", usage={"prompt_tokens": 2000, "completion_tokens": 100}, model="deepseek-v4.1-flash-1214-uncensored",
                    provider="custom:openuncensored", base_url="https://api.openuncensored.com/v1", response_model="deepseek/deepseek-v4.1-flash")
res = cf.transform_llm_output(response_text="Answer", session_id="s1", turn_id="t1")
lines = (res or "").split("\n")
check("end to end: priced as GOAT deepseek-v4.1-flash, segment on the model line", res is not None and "GOAT deepseek-v4.1-flash" in lines[1] and lines[1].endswith(seg) and lines[-1] == "Answer")
check("end to end: the footer is removed again before the next request", cf.strip_footer(res) == "Answer")
cfg.write_text(json.dumps({"show_limits": False}))
cf.post_api_request(session_id="s1", turn_id="t2", usage={"prompt_tokens": 2000, "completion_tokens": 100}, model="x", provider="custom:openuncensored",
                    base_url="https://api.openuncensored.com/v1", response_model="deepseek/deepseek-v4.1-flash")
res2 = cf.transform_llm_output(response_text="Answer", session_id="s1", turn_id="t2")
check("show_limits false hides the segment", res2 is not None and "GOAT 5h" not in res2 and "GOAT deepseek-v4.1-flash" in res2)
cfg.write_text(json.dumps({"show_model_line": False}))
cf.post_api_request(session_id="s1", turn_id="t3", usage={"prompt_tokens": 2000, "completion_tokens": 100}, model="x", provider="custom:openuncensored",
                    base_url="https://api.openuncensored.com/v1", response_model="deepseek/deepseek-v4.1-flash")
res3 = cf.transform_llm_output(response_text="Answer", session_id="s1", turn_id="t3")
check("show_model_line false also hides it (one line footer)", res3 is not None and "GOAT 5h" not in res3 and "\U0001F9E0" not in res3)
cfg.unlink(missing_ok=True)
# route notes from refusal-router drive the model name part
NOTES = RR / "route-notes.json"
def turn(tid, note=None):
    if note is not None:
        d = json.loads(NOTES.read_text()) if NOTES.exists() else {}
        d["s1|" + tid] = {"t": time.time(), "text": note}; NOTES.write_text(json.dumps(d))
    cf.post_api_request(session_id="s1", turn_id=tid, usage={"prompt_tokens": 2000, "completion_tokens": 100}, model="x", provider="custom:openuncensored",
                        base_url="https://api.openuncensored.com/v1", response_model="deepseek/deepseek-v4.1-flash")
    return cf.transform_llm_output(response_text="Answer", session_id="s1", turn_id=tid)
state()
r1 = turn("n1")
check("no note: line 2 is '🧠 GOAT deepseek-v4.1-flash · GOAT 5h ... · wk ...'", r1.split("\n")[1].startswith("\U0001F9E0 GOAT deepseek-v4.1-flash · GOAT 5h ~"))
r2 = turn("n2", "GOAT → OpenUncensored (refused)")
check("refusal note replaces the model name", r2.split("\n")[1].startswith("\U0001F9E0 GOAT → OpenUncensored (refused) · GOAT 5h ~") and "deepseek-v4.1-flash" not in r2.split("\n")[1])
check("the note is consumed (popped) from the file", "s1|n2" not in json.loads(NOTES.read_text()))
check("footer with an arrow note is stripped from the history", cf.strip_footer(r2) == "Answer")
state(forced={"fiveHour": now + 3600})
r3 = turn("n3", "OpenUncensored (GOAT limit)")
l3 = r3.split("\n")[1]
check("limit note + real 100% with reset time, no '~' on 5h", l3.startswith("\U0001F9E0 OpenUncensored (GOAT limit) · GOAT 5h 100% (resets ") and ") · Week ~" in l3)
check("limit footer stripped too", cf.strip_footer(r3) == "Answer")
NOTES.write_text("{bad")
check("a corrupt notes file never breaks the footer", turn("n4") is not None)
d_ = json.dumps({"s1|n5": {"t": 1, "text": "x\ny<b>\u0000 (bad)"}}); NOTES.write_text(d_)
r5 = turn("n5")
_r5_footer = r5.split("\n\n---\n\n")[0] if r5 else ""
check("note text is sanitised to one line",
      r5 is not None and r5.endswith("\n\n---\n\nAnswer") and len(_r5_footer.split("\n")) == 2
      and "<" not in _r5_footer and "xyb (bad)" in _r5_footer)
cfg.unlink(missing_ok=True)
# limit alert line
ALERTS = RR / "limit-alerts.json"
def aturn(tid, lines=None):
    if lines is not None:
        d = json.loads(ALERTS.read_text()) if ALERTS.exists() else {}
        d["s1|" + tid] = {"t": time.time(), "lines": lines}; ALERTS.write_text(json.dumps(d))
    cf.post_api_request(session_id="s1", turn_id=tid, usage={"prompt_tokens": 2000, "completion_tokens": 100}, model="x", provider="custom:openuncensored",
                        base_url="https://api.openuncensored.com/v1", response_model="deepseek/deepseek-v4.1-flash")
    return cf.transform_llm_output(response_text="Answer", session_id="s1", turn_id=tid)
state()
A1 = "\u26A0\uFE0F GOAT 5h limit hit, resets 6:40 PM, now on OpenUncensored"
r = aturn("al1", [A1])
L = r.split("\n")
check("alert line is the 3rd line, under the model line", L[1].startswith("\U0001F9E0") and L[2] == A1 and L[-1] == "Answer")
check("alert is consumed: shown only on that turn", "s1|al1" not in json.loads(ALERTS.read_text()))
r2 = aturn("al2")
check("next turn has no alert line", "\u26A0" not in r2 and "\u2705" not in r2)
check("strip_footer removes the alert line with the footer (top)", cf.strip_footer(r) == "Answer")
check("strip_footer removes it at the bottom too", cf.strip_footer("Answer\n\n" + "\n".join(L[:3])) == "Answer")
req = {"messages": [{"role": "assistant", "content": r}]}
sent = cf.llm_request_middleware(request=req)["request"]["messages"][0]["content"]
check("llm_request middleware strips the alert line from what is sent to the model", sent == "Answer")
A2 = "\u2705 GOAT limit is over, back in use"
r3 = aturn("al3", [A1, A2])
check("two alerts (limit hit and over in one turn) both shown and stripped", r3.split("\n")[2] == A1 and r3.split("\n")[3] == A2 and cf.strip_footer(r3) == "Answer")
ALERTS.write_text("{bad")
check("corrupt alerts file never breaks the footer", aturn("al4") is not None)
ALERTS.write_text("{}")
r5 = aturn("al5b", ["\u26A0\uFE0F bad\nline \U0001F4B0 $1 this task (x"])
check("no forged second footer from an alert", r5.count("this task (") == 1 and cf.strip_footer(r5) == "Answer")
r6 = aturn("al6", ["no sign here"])
check("an alert without the warning/check sign is ignored", "no sign" not in r6)
cfg.write_text(json.dumps({"position": "bottom"}))
r7 = aturn("al7", [A1])
check("bottom position: alert after the model line, stripped", r7.startswith("Answer") and r7.rstrip().endswith(A1) and cf.strip_footer(r7) == "Answer")
cfg.unlink(missing_ok=True)
print("FAILURES", bad)
sys.exit(1 if bad else 0)
