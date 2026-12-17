"""Tests for the plain multi-line footer's plan line (limits next to percents, Week/Month labels).
Run: python test_footer_plan.py"""
import importlib.util, json, os, pathlib, sys, tempfile, time

HERE = os.path.dirname(os.path.abspath(__file__))
HOME = pathlib.Path(tempfile.mkdtemp()); os.environ["HERMES_HOME"] = str(HOME)
spec = importlib.util.spec_from_file_location("cf", os.path.join(HERE, "__init__.py"))
cf = importlib.util.module_from_spec(spec); sys.modules["cf"] = cf; spec.loader.exec_module(cf)
cf.USAGE_FILE = HOME / "usage.json"
fails = 0
def check(name, cond):
    global fails
    print((" ok  " if cond else "BAD ") + name); fails += 0 if cond else 1

now = time.time()
for k in ("OPENKODO_API_KEY", "OPENCODE_GO_API_KEY", "COMMANDCODE_API_KEY"):
    os.environ[k] = "dummy-key"

# OpenKodo: $37.50 / $75 / $250
cf.OPENKODO_CACHE = HOME / "usage-openkodo.json"
cf.OPENKODO_CACHE.write_text(json.dumps({"at": now, "h5": 1.52, "d7": 0.76, "plan": 6.07}))
seg = cf.limits_for("OpenKodo", now)
check("OpenKodo limits", seg == "5h 1% of $37.50 · Week 0% of $75 · Month 6% of $250")

# OpenCode Go: $20 / $50 / $100
cf.OPENCODE_CACHE = HOME / "usage-opencode.json"
cf.OPENCODE_CACHE.write_text(json.dumps({"at": now,
    "fiveHour": {"percent": 11}, "weekly": {"percent": 75}, "monthly": {"percent": 37}}))
seg = cf.limits_for("OpenCode Go", now)
check("OpenCode Go limits", seg == "5h 11% of $20 · Week 75% of $50 · Month 37% of $100")

# GOAT: 14 / 35 / 100 per month
RR = HOME / "plugins" / "refusal-router"; RR.mkdir(parents=True)
(RR / "usage-state-commandcode.json").write_text(json.dumps({
    "v": 1, "label": "GOAT", "key_env": "COMMANDCODE_API_KEY",
    "windows": {"fiveHour": {"start": now - 600, "credits": 4.9, "len": 18000, "cap": 14},
                "weekly": {"start": now - 86400, "credits": 3.5, "len": 604800, "cap": 35},
                "monthly": {"start": now - 86400, "credits": 21, "len": 2592000, "cap": 100}},
    "real": {}, "forced": {}, "updated": now}))
seg = cf.limits_for("GOAT", now)
check("GOAT estimate limits", seg == "5h ~35% of 14 · Week ~10% of 35 · Month ~21% of 100")
(RR / "usage-state-commandcode.json").write_text(json.dumps({
    "v": 1, "label": "GOAT", "key_env": "COMMANDCODE_API_KEY", "windows": {},
    "real": {"at": now - 30,
             "fiveHour": {"used": 7, "cap": 14, "reset": now + 3600, "exceeded": False},
             "weekly": {"used": 1.75, "cap": 35, "reset": now + 86400, "exceeded": False},
             "monthly": {"used": 42, "cap": 100, "reset": 0, "exceeded": False}},
    "forced": {}, "updated": now}))
seg = cf.limits_for("GOAT", now)
check("GOAT real numbers", seg == "5h 50% of 14 · Week 5% of 35 · Month 42% of 100")

# Footer line layout (plain, no emoji) with the plan line for each provider
line = cf.format_simple(0.0074, False, False, 12.61, "OpenKodo",
                        cf.limits_for("OpenKodo", now), ctx_pct=2.1,
                        tin=31200, tout=600, cached=14600, calls=2,
                        ctx_tokens=70000, ctx_len=1000000)
lines = line.split("\n")
check("plain footer", lines[0] == "Cost: $0.0074 · 2 calls"
      and lines[1] == "In: 31.2k (14.6k cached) · Out: 0.6k"
      and lines[2] == "Today: $12.61"
      and lines[3] == "OpenKodo · 5h 1% of $37.50"
      and lines[4] == "Week 0% of $75 · Month 6% of $250"
      and lines[5] == "Context: 70k of 1M (2%)" and len(lines) == 6)
check("no emoji in footer", not any(ord(c) > 0x2100 for c in line))
check("strip plain footer", cf.strip_footer(line + "\n\nAnswer") == "Answer")
check("strip plain footer bottom", cf.strip_footer("Answer\n\n" + line) == "Answer")

# End-to-end: provider served by router -> plan line uses that provider's limits
cf.post_api_request(session_id="s", turn_id="t", usage={"prompt_tokens": 2000, "completion_tokens": 100},
                    model="deepseek-v4.1-flash-1214", provider="custom", base_url="https://api.openkodo.ai/v1",
                    context_length=1000000)
out = cf.transform_llm_output(response_text="Hi", session_id="s", turn_id="t")
fl = out[:out.rindex("\n\nHi")].split("\n")
check("OpenKodo end to end plan line", len(fl) == 6 and fl[2].startswith("Today: $")
      and fl[3].startswith("OpenKodo · 5h 1% of $37.50")
      and "Week 0% of $75" in fl[4] and "Month 6% of $250" in fl[4] and "Plan" not in out)
check("no emoji end to end", not any(ord(c) > 0x2100 for c in fl[0] + fl[2] + fl[-1]))

print("FAILURES", fails)
sys.exit(1 if fails else 0)
