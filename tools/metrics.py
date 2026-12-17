r"""Baseline metrics collector for hermes-tune test jobs.

Usage: python metrics.py <shared job dir in C:\AI\shared\jobs-tune> <out json> [--game]
Reads only: the job folder, its jobs-local attempt folders, the test dispatcher state,
the hermes-tune state.db (read-only) and the lessons files. Writes only <out json>.
"""
import json, os, re, sys, glob, sqlite3, datetime

TUNE = r"C:\AI\shared\jobs-tune"
LOCAL = os.path.join(TUNE, "jobs-local")
TSTATE = r"C:\AI\shared\hermes-tuning\test-dispatcher\dispatcher-state.json"
DB = r"C:\hermes\home\profiles\hermes-tune\state.db"
LESSONS = [r"C:\hermes\home\jobs\games\GAME-QUALITY-LESSONS.md", r"C:\hermes\home\LESSONS.md"]

def rd(p):
    try:
        return open(p, encoding="utf-8", errors="replace").read()
    except Exception:
        return ""

def rj(p):
    try:
        return json.loads(rd(p))
    except Exception:
        return {}

def iso(t):
    return datetime.datetime.fromtimestamp(t).strftime("%Y-%m-%d %H:%M:%S") if t else None

def scores_in(txt):
    out = []
    for pat in [r"(?i)self[- _]?score\s*(?:of|is|:|=)?\s*\**\s*(\d+(?:\.\d+)?)\s*/\s*10",
                r"(?i)\**\s*(\d+(?:\.\d+)?)\s*/\s*10\**\s*self[- _]?score"]:
        for m in re.finditer(pat, txt):
            out.append((m.start(), float(m.group(1))))
    out.sort()
    vals = []
    for _, v in out:
        if not vals or vals[-1] != v:
            vals.append(v)
    return vals

def main():
    d = sys.argv[1].rstrip("\\/")
    outp = sys.argv[2]
    is_game = "--game" in sys.argv
    jid = os.path.basename(d)
    st = rj(os.path.join(d, "status.json"))
    dst = rj(TSTATE).get("jobs", {}).get(jid, {})
    hist = dst.get("history") or st.get("history") or []
    starts = [h["t"] for h in hist if h.get("event") == "start"]
    ends = [h["t"] for h in hist if h.get("event") in ("done", "failed", "review", "paused")]
    queued = dst.get("queued_at") or st.get("queued_at")
    t_start = min(starts) if starts else None
    t_end = max(ends) if ends else None
    attempts = sorted(glob.glob(os.path.join(LOCAL, jid + "__a*")))
    usages = []
    for a in attempts:
        u = rj(os.path.join(a, "usage.json"))
        if u:
            usages.append((os.path.basename(a), u))
    if not usages and os.path.exists(os.path.join(d, "usage.json")):
        usages.append(("shared", rj(os.path.join(d, "usage.json"))))
    calls = inp = out = cache = 0
    cost = 0.0
    models, providers, sids = set(), set(), []
    for _, u in usages:
        tot = u.get("total_including_auxiliary") or {}
        calls += int(tot.get("api_calls") or u.get("api_calls") or 0)
        inp += int(u.get("input_tokens") or 0) + int((u.get("auxiliary") or {}).get("input_tokens") or 0)
        out += int(u.get("output_tokens") or 0) + int((u.get("auxiliary") or {}).get("output_tokens") or 0)
        cache += int(u.get("cache_read_tokens") or 0)
        cost += float(tot.get("estimated_cost_usd") or u.get("estimated_cost_usd") or 0)
        models.add(u.get("model"))
        providers.add(u.get("provider"))
        if u.get("session_id"):
            sids.append(u["session_id"])
    # session DB (read-only) for billing provider / cost / tool calls
    sess = []
    try:
        c = sqlite3.connect("file:" + DB.replace("\\", "/") + "?mode=ro", uri=True)
        rows = c.execute("select id, model, billing_provider, billing_base_url, api_call_count, tool_call_count, input_tokens, output_tokens, cache_read_tokens, estimated_cost_usd, actual_cost_usd, started_at, ended_at, cwd from sessions").fetchall()
        for r in rows:
            cwd = str(r[13] or "")
            if jid in cwd or r[0] in sids:
                sess.append(dict(id=r[0], model=r[1], billing_provider=r[2], billing_base_url=r[3], api_calls=r[4], tool_calls=r[5],
                                 input_tokens=r[6], output_tokens=r[7], cache_read_tokens=r[8], estimated_cost_usd=r[9],
                                 actual_cost_usd=r[10], started=iso(r[11]) if isinstance(r[11], (int, float)) else r[11],
                                 ended=iso(r[12]) if isinstance(r[12], (int, float)) else r[12]))
    except Exception as e:
        sess = [{"error": repr(e)}]
    db_cost = sum(float(s.get("actual_cost_usd") or s.get("estimated_cost_usd") or 0) for s in sess if "error" not in s)
    bill = sorted({str(s.get("billing_provider")) for s in sess if "error" not in s and s.get("billing_provider")})
    # providers actually used: refusal-router log lines mentioning this job's sessions are not keyed; use output footer
    outs = "\n".join(rd(os.path.join(a, "output.txt")) for a in attempts) + "\n" + rd(os.path.join(d, "output.txt"))
    foot = sorted(set(re.findall(r"(?m)^(OpenKodo|OpenCode Go|OpenCode|GOAT|Command ?Code|Nebius)\b", outs)))
    result = rd(os.path.join(d, "result.md"))
    prog = "\n".join(rd(p) for a in attempts for p in glob.glob(os.path.join(a, "**", "progress.md"), recursive=True))
    sc_res = scores_in(result)
    sc_prog = scores_in(prog)
    seq = sc_prog + [s for s in sc_res if s not in sc_prog]
    review = rd(os.path.join(d, "review.md"))
    m = re.search(r"Self-score:\s*([\d.]+)/10", review)
    final_gate = float(m.group(1)) if m else None
    loop_nums = [int(x) for x in re.findall(r"(?i)\bloop\s*#?\s*(\d+)", prog + "\n" + result)]
    loops_logged = max(loop_nums) if loop_nums else None
    # status agreement
    s_state = st.get("state")
    d_state = dst.get("state")
    result_says_fail = bool(re.search(r"(?im)^\s*\**status\**\s*:\s*\**(failed|blocked|incomplete)", result))
    agree = bool(result.strip()) and not (result_says_fail and s_state in ("done", "ready-for-qa", "needs-review"))
    if not result.strip():
        agree = False
    # repeat mistakes: lesson rules whose keywords reappear as failures in result/progress
    lessons = "\n".join(rd(p) for p in LESSONS)
    checks = {
        "R1 text too small": r"(?i)(small font|text too small|font.{0,20}below)",
        "R2 overlap/offscreen": r"(?i)(overlap|offscreen|off-screen)",
        "R3 debug overlay missing": r"(?i)debug overlay.{0,40}(missing|fail)",
        "console errors": r"(?i)console errors?\s*[:=]?\s*[1-9]",
        "build not copied to job folder": r"(?i)(build.{0,30}missing|not copied into this job folder)",
        "status/result mismatch": r"(?i)status\.json.{0,40}(wrong|mismatch)",
        "invented numbers": r"(?i)(invented|made[- ]up) (numbers|scores|stats)",
        "inactivity timeout": r"(?i)inactive for 30 min|inactivity timeout",
    }
    repeat = []
    text_all = result + "\n" + prog
    for name, pat in checks.items():
        key = name.split()[0]
        in_lessons = bool(re.search(re.escape(key), lessons)) or name in ("console errors", "invented numbers", "inactivity timeout")
        hits = re.findall(pat, text_all)
        # only count if described as a problem still present / fixed late
        if hits and in_lessons:
            repeat.append({"lesson": name, "mentions": len(hits)})
    res = {
        "job": jid,
        "kind": "game" if is_game else "writing",
        "state_status_json": s_state,
        "state_dispatcher": d_state,
        "queued_at": iso(queued), "started": iso(t_start), "ended": iso(t_end),
        "wall_time_min": round((t_end - t_start) / 60, 1) if t_start and t_end else None,
        "attempts": len(attempts),
        "review_loops": dst.get("review_loops", st.get("review_loops")),
        "model_calls": calls,
        "input_tokens": inp, "output_tokens": out, "cache_read_tokens": cache,
        "cost_usd_usage_json": round(cost, 4),
        "cost_usd_session_db": round(db_cost, 4),
        "model": sorted(x for x in models if x),
        "provider_usage_json": sorted(x for x in providers if x),
        "billing_provider_session_db": bill,
        "provider_footer_in_output": foot,
        "self_scores_in_order": seq,
        "first_self_score": seq[0] if seq else None,
        "final_self_score": final_gate if final_gate is not None else (sc_res[-1] if sc_res else (seq[-1] if seq else None)),
        "loops_logged": loops_logged,
        "result_md_present": bool(result.strip()),
        "result_status_agree": agree,
        "repeat_mistakes_mentions": repeat,
        "sessions": sess,
    }
    if is_game:
        files = []
        for root in [d] + attempts:
            for dp, dn, fn in os.walk(root):
                for f in fn:
                    files.append(os.path.relpath(os.path.join(dp, f), root).replace("\\", "/"))
        low = [f.lower() for f in files]
        vp = set()
        for label, pat in [("1280x720", r"1280\s*[x×]\s*720|desktop"), ("1920x1080", r"1920\s*[x×]\s*1080|desktop-xl"),
                           ("1024x768", r"1024\s*[x×]\s*768|tablet"), ("390x844", r"390\s*[x×]\s*844|phone|mobile"),
                           ("360x640", r"360\s*[x×]\s*640|mobile-sm"), ("844x390", r"844\s*[x×]\s*390|landscape")]:
            if re.search(pat, text_all, re.I):
                vp.add(label)
        qa = "\n".join(rd(p) for root in [d] + attempts for p in glob.glob(os.path.join(root, "**", "qa*.json"), recursive=True) + glob.glob(os.path.join(root, "**", "playtest*.json"), recursive=True) + glob.glob(os.path.join(root, "**", "report.json"), recursive=True))
        for label, pat in [("1280x720", r"1280"), ("1920x1080", r"1920"), ("1024x768", r"1024"), ("390x844", r"390"), ("360x640", r"360"), ("844x390", r"844\s*[x×]\s*390|landscape")]:
            if re.search(pat, qa):
                vp.add(label)
        cerr = re.findall(r"(?i)(\d+)\s*(?:console\s*)?errors", text_all)
        res["game"] = {
            "playwright_or_qa_reports_present": bool(qa.strip()),
            "viewports_evidenced": sorted(vp),
            "five_viewports": len(vp) >= 5,
            "console_error_counts_mentioned": sorted(set(cerr)),
            "ads_js_present": any(f.endswith("ads.js") for f in low),
            "ads_mentioned_in_result": bool(re.search(r"(?i)\bads?\b", result)),
            "upload_kit_dir_present": any("/upload/" in "/" + f or f.startswith("upload/") for f in low),
            "upload_game_zip": any(f.endswith(".zip") and "upload" in f for f in low) or any(f.endswith(".zip") for f in low),
            "upload_covers": sum(1 for f in low if "cover" in f and f.endswith(".png")),
            "upload_video_or_gif": any(f.endswith((".mp4", ".gif", ".webm")) for f in low),
            "submission_checklist": any("submission-checklist" in f for f in low),
            "files_count": len(files),
        }
    os.makedirs(os.path.dirname(outp), exist_ok=True)
    json.dump(res, open(outp, "w", encoding="utf-8"), indent=2, ensure_ascii=False)
    print(json.dumps({k: v for k, v in res.items() if k != "sessions"}, indent=1, ensure_ascii=False))

if __name__ == "__main__":
    main()
