
"""Tests for cost-footer OpenCode Go peak (live) pricing. Run: python test_footer_peak.py"""
import importlib.util, os, sys, pathlib, tempfile, datetime as dt

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("cf", os.path.join(HERE, "__init__.py"))
cf = importlib.util.module_from_spec(spec); sys.modules["cf"] = cf; spec.loader.exec_module(cf)
bad = 0
def check(name, cond):
    global bad
    bad += not cond
    print(" ok " if cond else "BAD", name)

def ts(y, mo, d, h, mi):
    return dt.datetime(y, mo, d, h, mi, tzinfo=dt.timezone.utc).timestamp()

W = cf._peak_windows()
print("windows from router.yaml:", W)
for label, args, want in [
    ("Mon 00:59 UTC (4:59 PM PT) off", (2026, 12, 14, 0, 59), False),
    ("Mon 01:00 UTC peak", (2026, 12, 14, 1, 0), True),
    ("Mon 03:59 UTC peak", (2026, 12, 14, 3, 59), True),
    ("Mon 04:00 UTC off", (2026, 12, 14, 4, 0), False),
    ("Mon 06:00 UTC (Sun 10 PM PT) peak", (2026, 12, 14, 6, 0), True),
    ("Mon 08:00 UTC (Mon 12 AM PT, crosses PT midnight) peak", (2026, 12, 14, 8, 0), True),
    ("Mon 10:00 UTC (2 AM PT) off", (2026, 12, 14, 10, 0), False),
    ("Sat 02:00 UTC (Fri 6 PM PT) weekend off", (2026, 12, 19, 2, 0), False),
    ("Sun 02:00 UTC (Sat 6 PM PT) weekend off", (2026, 12, 20, 2, 0), False),
]:
    check("window: " + label, cf.in_peak_window(ts(*args), W) == want)

U = {"input_tokens": 1_000_000, "output_tokens": 0}
def cost_for(model, resp_model, when, base="https://api.openuncensored.com/v1"):
    acc = cf._new_acc(when)
    cf._add_call(acc, "custom", base, model, U, when, True, None, resp_model)
    return cf.summarize(acc)["cost"]

UC = {"input_tokens": 500_000, "cache_read_tokens": 500_000, "output_tokens": 1_000_000}
want = 2 * (0.5 * 0.15 + 0.5 * 0.003 + 1.0 * 0.60)
off = ts(2026, 12, 14, 0, 40)    # Mon 4:40 PM PT
peak = ts(2026, 12, 15, 1, 30)   # Mon 5:30 PM PT
c_off = cost_for("deepseek-v4.1-flash-1214-uncensored", "deepseek-v4.1-flash", off)
c_peak = cost_for("deepseek-v4.1-flash-1214-uncensored", "deepseek-v4.1-flash", peak)
check("OpenCode Go off-peak 1M input = $0.15 (got %r)" % c_off, c_off is not None and abs(c_off - 0.15) < 1e-9)
check("OpenCode Go peak 1M input = $0.30 (got %r)" % c_peak, c_peak is not None and abs(c_peak - 0.30) < 1e-9)
c_can = cost_for("deepseek-v4.1-flash-1214-uncensored", "deepseek/deepseek-v4.1-flash-1214", peak)
check("OpenCode Go canonical 1214 id peak = $0.30 (got %r)" % c_can, c_can is not None and abs(c_can - 0.30) < 1e-9)
g_peak = cost_for("deepseek-v4.1-flash-1214-uncensored", "deepseek/deepseek-v4.1-flash", peak)
check("GOAT peak = live price 2x = $0.30 (got %r)" % g_peak, g_peak is not None and abs(g_peak - 0.30) < 1e-9)
g_off = cost_for("deepseek-v4.1-flash-1214-uncensored", "deepseek/deepseek-v4.1-flash", off)
check("GOAT off-peak = list price $0.15 (got %r)" % g_off, g_off is not None and abs(g_off - 0.15) < 1e-9)
g_sat = cost_for("deepseek-v4.1-flash-1214-uncensored", "deepseek/deepseek-v4.1-flash", ts(2026, 12, 19, 2, 0))
check("GOAT Saturday 02:00 UTC (weekend) = list price $0.15 (got %r)" % g_sat, g_sat is not None and abs(g_sat - 0.15) < 1e-9)
g_end = cost_for("deepseek-v4.1-flash-1214-uncensored", "deepseek/deepseek-v4.1-flash", ts(2026, 12, 15, 4, 0))
check("GOAT Mon 8:00 PM PT (04:00 UTC, window end) = list price $0.15 (got %r)" % g_end, g_end is not None and abs(g_end - 0.15) < 1e-9)
acc = cf._new_acc(peak)
cf._add_call(acc, "custom", "https://api.openuncensored.com/v1", "deepseek-v4.1-flash-1214-uncensored", UC, peak, True, None, "deepseek/deepseek-v4.1-flash")
gc = cf.summarize(acc)["cost"]
check("GOAT peak with cached input + output = %.4f (got %r)" % (want, gc), gc is not None and abs(gc - want) < 1e-9)
ou_peak = cost_for("deepseek-v4.1-flash-1214-uncensored", "deepseek-v4.1-flash-1214-uncensored", peak)
check("OpenUncensored peak stays list $0.28 (got %r)" % ou_peak, ou_peak is not None and abs(ou_peak - 0.28) < 1e-9)

# mixed turn: one off-peak + one peak OpenCode call -> 0.15 + 0.30
acc = cf._new_acc(off)
cf._add_call(acc, "custom", "https://api.openuncensored.com/v1", "deepseek-v4.1-flash-1214-uncensored", U, off, True, None, "deepseek-v4.1-flash")
cf._add_call(acc, "custom", "https://api.openuncensored.com/v1", "deepseek-v4.1-flash-1214-uncensored", U, peak, True, None, "deepseek-v4.1-flash")
cm = cf.summarize(acc)["cost"]
check("turn spanning the 5 PM boundary: off-peak call 1x + peak call 2x = $0.45 (got %r)" % cm, cm is not None and abs(cm - 0.45) < 1e-9)

# cached tokens use cached price, doubled at peak
UC = {"input_tokens": 500_000, "cache_read_tokens": 500_000, "output_tokens": 1_000_000}
acc = cf._new_acc(peak)
cf._add_call(acc, "custom", "https://api.openuncensored.com/v1", "deepseek-v4.1-flash-1214-uncensored", UC, peak, True, None, "deepseek-v4.1-flash")
cc = cf.summarize(acc)["cost"]
want = 2 * (0.5 * 0.15 + 0.5 * 0.003 + 1.0 * 0.60)
check("peak with cached input + output = %.4f (got %r)" % (want, cc), cc is not None and abs(cc - want) < 1e-9)
print("FAILURES", bad)
sys.exit(1 if bad else 0)
