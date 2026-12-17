#!/usr/bin/env python3
"""One fixed-prompt prefill/decode probe against a local OpenAI-compatible server.

Same prompt, same token budget every run, so several engine settings can be compared.
Reads the engine's own timings (prompt_per_second / predicted_per_second).

  python probe_chat.py <label> [--port 8080] [--tokens 128] [--prompt-words 1200] [--second]

Run it three times per arm and report median / best / worst, plus the condition (cold vs cached).
"""
import argparse, json, sys, time, urllib.request

FILLER = ("The quick brown fox jumps over the lazy dog while the river runs beside the old stone bridge. "
          "Engineers measure tokens per second because a model that answers slowly is a model nobody uses. ")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("label")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--tokens", type=int, default=128)
    ap.add_argument("--prompt-words", type=int, default=1200)
    ap.add_argument("--second", action="store_true", help="also send one identical follow-up request (cached path)")
    a = ap.parse_args()

    words = (FILLER * ((a.prompt_words // len(FILLER.split())) + 1)).split()[: a.prompt_words]
    prompt = ("Read the following text and then answer with one short sentence.\n\n" + " ".join(words)
              + "\n\nQuestion: what animal jumps over the lazy dog?")

    def one(tag):
        body = json.dumps({"model": "any", "messages": [{"role": "user", "content": prompt}],
                           "max_tokens": a.tokens, "temperature": 0, "stream": False}).encode()
        req = urllib.request.Request(f"http://127.0.0.1:{a.port}/v1/chat/completions", data=body,
                                     headers={"Content-Type": "application/json", "Authorization": "Bearer x"})
        t0 = time.time()
        with urllib.request.urlopen(req, timeout=1800) as r:
            d = json.loads(r.read().decode())
        wall = time.time() - t0
        tm = d.get("timings") or {}
        u = d.get("usage") or {}
        out = {"label": a.label, "run": tag, "wall_s": round(wall, 2),
               "prompt_tokens": u.get("prompt_tokens"), "completion_tokens": u.get("completion_tokens"),
               "prefill_tps": tm.get("prompt_per_second"), "decode_tps": tm.get("predicted_per_second"),
               "prompt_n": tm.get("prompt_n"), "predicted_n": tm.get("predicted_n")}
        print(json.dumps(out, indent=1))
        return out

    try:
        one("cold")
        if a.second:
            one("warm")
    except Exception as e:                                   # noqa: BLE001
        print(f"probe failed: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
