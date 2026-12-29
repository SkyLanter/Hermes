"""Tests for the plain multi-line cost footer (Boss 2026-12-16, no emoji/icons).
Run: python test_footer_tokens.py"""
import importlib.util, os, sys, pathlib, tempfile
HERE = os.path.dirname(os.path.abspath(__file__))
HOME = pathlib.Path(tempfile.mkdtemp()); os.environ["HERMES_HOME"] = str(HOME)
spec = importlib.util.spec_from_file_location("cf", os.path.join(HERE, "__init__.py"))
cf = importlib.util.module_from_spec(spec); sys.modules["cf"] = cf; spec.loader.exec_module(cf)
cf.USAGE_FILE = HOME / "usage.json"
fails = 0
def check(name, cond):
    global fails
    print((" ok  " if cond else "BAD ") + name); fails += 0 if cond else 1

OC = dict(model="deepseek-v4.1-flash", provider="custom", base_url="https://opencode.ai/inference/go/openai/v1")
cf.post_api_request(session_id="s", turn_id="a", usage={"input_tokens": 16600, "output_tokens": 300, "cache_read_tokens": 14600},
                    context_length=1000000, **OC)
cf.post_api_request(session_id="s", turn_id="a", usage={"input_tokens": 16600, "output_tokens": 300, "cache_read_tokens": 14600},
                    context_length=1000000, **OC)
out = cf.transform_llm_output(response_text="Hi", session_id="s", turn_id="a")
check("a horizontal rule separates the footer from the reply", out.endswith("\n\n---\n\nHi"))
footer = out.split("\n\n---\n\n")[0]
lines = footer.split("\n")
print("   " + footer.replace("\n", " | "))
check("five footer lines then reply", out.endswith("\n\nHi") and len(lines) == 5)
check("line1 cost + calls", lines[0].startswith("Cost: $") and lines[0].endswith(" \u00b7 2 calls"))
check("line2 in cached out", lines[1] == "In: 62.4k (29.2k cached) \u00b7 Out: 0.6k")
check("line3 today alone", lines[2].startswith("Today: $") and "OpenCode Go" not in lines[2])
check("line4 provider + plan", lines[3].startswith("OpenCode Go"))
check("line5 context used of max", lines[4].startswith("Context: ") and " of 1M (" in lines[4] and lines[4].endswith(")"))
check("strip removes new footer", cf.strip_footer(out) == "Hi")
check("strip removes new footer at bottom", cf.strip_footer("Hi\n\n" + footer) == "Hi")
req = {"messages": [{"role": "assistant", "content": out}]}
new = cf.strip_request_footers(req)
check("middleware strips new footer", new is not None and new["messages"][0]["content"] == "Hi")

cf.post_api_request(session_id="s", turn_id="b", usage={"input_tokens": 22800, "output_tokens": 17}, context_length=1000000, **OC)
out2 = cf.transform_llm_output(response_text="Hi", session_id="s", turn_id="b")
footer2 = out2.split("\n\n---\n\n")[0]
lines2 = footer2.split("\n")
print("   " + footer2.replace("\n", " | "))
check("cached shown even when 0", lines2[1] == "In: 22.8k (0k cached) \u00b7 Out: <0.1k")
check("singular call", lines2[0].endswith(" \u00b7 1 call"))
check("strip singular", cf.strip_footer(out2) == "Hi")

old = ("\U0001F4B0 $0.0074 this task (24.7k in / <0.1k out, 2 calls) \u00b7 today $12.61 \u00b7 session $0.0074\n"
       "\U0001F9E0 mixed: a $0.0073, b $0.0001 \u00b7 ctx 2.4%\n\nHi")
check("old two-line footer still stripped", cf.strip_footer(old) == "Hi")
prev = "\U0001F4B0 $0.0069 \u00b7 today $12.65 \u00b7 OpenCode Go \u00b7 5h 4% \u00b7 ctx 2.3%\n\nHi"
check("previous one-line footer still stripped", cf.strip_footer(prev) == "Hi")
check("ordinary reply untouched", cf.strip_footer("\U0001F4B0 budget is fine\nnext") == "\U0001F4B0 budget is fine\nnext")
print("FAILURES", fails)
sys.exit(1 if fails else 0)
