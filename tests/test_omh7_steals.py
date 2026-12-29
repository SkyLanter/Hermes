#!/usr/bin/env python3
"""Repo-side tests for the OMH 7.0.0 big steals (PR #3).

Runs against the files in this repo (no live machine, no network).
Usage: python tests/test_omh7_steals.py
"""
import ast
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HANDOFF = ROOT / "orchestrator" / "handoff.py"
ORCH = ROOT / "orchestrator" / "orchestrator.py"
SKILL = ROOT / "skills" / "code-review-loop" / "SKILL.md"
DESIGN = ROOT / "design" / "omh-big-steals.md"
DIFF = ROOT / "design" / "omh7-steals-r4.diff"
SCRATCH = Path(tempfile.mkdtemp(prefix="omh7steals_"))
RESULTS = []


def fp_of(goal):
    return hashlib.sha1(json.dumps([" ".join(goal.lower().split()), []]).encode()).hexdigest()


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), detail))
    print(("PASS " if ok else "FAIL ") + name + (" :: " + str(detail) if detail else ""))


def fresh_root(name):
    root = SCRATCH / name
    (root / "orchestrator" / "inbox").mkdir(parents=True)
    for d in ("plans", "processed"):
        (root / "orchestrator" / d).mkdir(parents=True, exist_ok=True)
    return root


def settle_inbox(root):
    od = root / "orchestrator"
    for f in list((od / "inbox").glob("*.json")):
        shutil.move(str(f), str(od / "processed" / f.name))


def run_h(root, args):
    r = subprocess.run([sys.executable, str(HANDOFF), "--root", str(root), "--no-kick"] + args,
                       capture_output=True, text=True)
    try:
        return r.returncode, json.loads(r.stdout)
    except Exception:
        return r.returncode, {"raw": r.stdout + r.stderr}


try:
    # T0 files and placeholder removal
    check("T0a_files_present", all(p.exists() for p in (HANDOFF, ORCH, SKILL, DESIGN, DIFF)),
          str([p.name for p in (HANDOFF, ORCH, SKILL, DESIGN, DIFF) if not p.exists()]))
    ls = subprocess.run(["git", "-C", str(ROOT), "ls-files"], capture_output=True, text=True)
    tracked = [ln for ln in ls.stdout.splitlines() if ".todo" in ln]
    on_disk = [str(p.relative_to(ROOT)) for p in ROOT.rglob("*") if ".todo" in p.name and ".git" not in p.parts]
    check("T0b_no_todo_placeholder_in_branch_tree", ls.returncode == 0 and not tracked and not on_disk,
          f"tracked={tracked} disk={on_disk}")
    size = DIFF.stat().st_size
    dt = DIFF.read_text(encoding="utf-8", errors="replace")
    headers = sorted(ln[4:] for ln in dt.splitlines() if ln.startswith("--- a/"))
    want = sorted(["a/AI/orchestrator/handoff.py", "a/AI/orchestrator/orchestrator.py",
                   "a/hermes/home/skills/code-review-loop/SKILL.md"])
    check("T0c_staged_diff_artifact", size < 12000 and headers == want, f"{size} bytes {headers}")
    check("T0d_design_doc_content",
          all(x in DESIGN.read_text(encoding="utf-8") for x in
              ("idem-key", "PLAN_GRACE_S", "os.utime", "Never touch `SOUL.md`", "staged")))

    # T1 syntax and orchestrator steals lines
    hs = HANDOFF.read_text(encoding="utf-8")
    osrc = ORCH.read_text(encoding="utf-8")
    ok = True
    try:
        ast.parse(hs)
        ast.parse(osrc)
    except SyntaxError as e:
        ok = False
        print("syntax error:", e)
    check("T1a_ast_parse_ok", ok)
    i_rep = osrc.find('os.replace(f, od / "processed" / f.name)')
    i_ut = osrc.find('os.utime(od / "processed" / f.name)')
    check("T1b_orchestrator_keeps_idem_key_and_stamps_processed_time",
          osrc.count('"idem_key": ins.get("idem_key") or ""') == 2 and i_rep > 0 and i_ut > i_rep
          and osrc[i_rep:i_ut].count("\n") <= 1,
          f"idem_saves={osrc.count('idem_key')} replace_at={i_rep} utime_at={i_ut}")

    # T2 handoff behavior
    r1 = fresh_root("a_repeat")
    rc1, o1 = run_h(r1, ["--goal", "first wording", "--idem-key", "K1"])
    rc2, o2 = run_h(r1, ["--goal", "first wording", "--idem-key", "K1"])
    check("T2a_pending_key_repeat_duplicate", rc1 == 0 and rc2 == 0 and not o1.get("duplicate")
          and o2.get("duplicate") is True and o2.get("id") == o1.get("id"), f"{o1} -> {o2}")

    r2 = fresh_root("b_retry")
    rc3, o3 = run_h(r2, ["--goal", "job one", "--idem-key", "K2"])
    wid3 = o3.get("id")
    settle_inbox(r2)
    plan3 = r2 / "orchestrator" / "plans" / f"{wid3}.json"
    plan3.write_text(json.dumps({"work_id": wid3, "idem_key": "K2", "state": "blocked", "goal": "job one"}), encoding="utf-8")
    rc4, o4 = run_h(r2, ["--goal", "job one", "--idem-key", "K2"])
    plan3_after = json.loads(plan3.read_text(encoding="utf-8"))
    check("T2b_blocked_plan_retry_creates_new_work", rc3 == 0 and rc4 == 0 and not o4.get("duplicate")
          and o4.get("id") != wid3 and plan3_after.get("state") == "blocked", f"{wid3} -> {o4.get('id')}")

    r3 = fresh_root("c_same_second")
    rc5, o5 = run_h(r3, ["--goal", "burst a", "--idem-key", "K3"])
    w5 = o5.get("id")
    settle_inbox(r3)
    (r3 / "orchestrator" / "plans" / f"{w5}.json").write_text(
        json.dumps({"work_id": w5, "idem_key": "K3", "state": "blocked"}), encoding="utf-8")
    rc5b, o5b = run_h(r3, ["--goal", "burst a", "--idem-key", "K3"])
    w5b = o5b.get("id")
    check("T2c_same_second_retry_gets_distinct_file", rc5 == 0 and rc5b == 0 and not o5b.get("duplicate")
          and w5b and w5b != w5 and (r3 / "orchestrator" / "inbox" / f"{w5b}.json").exists(), f"{w5} -> {w5b}")

    r4 = fresh_root("d_done")
    rc6, o6 = run_h(r4, ["--goal", "finished job", "--idem-key", "K4"])
    w6 = o6.get("id")
    settle_inbox(r4)
    (r4 / "orchestrator" / "plans" / f"{w6}.json").write_text(
        json.dumps({"work_id": w6, "idem_key": "K4", "state": "done"}), encoding="utf-8")
    rc7, o7 = run_h(r4, ["--goal", "finished job", "--idem-key", "K4"])
    check("T2d_done_plan_blocks_repeat", rc7 == 0 and o7.get("duplicate") is True and o7.get("id") == w6
          and "already done" in o7.get("say_to_boss", ""), str(o7))

    r5 = fresh_root("e_processed")
    proc = r5 / "orchestrator" / "processed"
    (proc / "W-OLD-D.json").write_text(json.dumps({"id": "W-OLD-D", "idem_key": "K5", "fingerprint": fp_of("processed done")}), encoding="utf-8")
    (r5 / "orchestrator" / "plans" / "W-OLD-D.json").write_text(json.dumps({"work_id": "W-OLD-D", "state": "done"}), encoding="utf-8")
    rc8, o8 = run_h(r5, ["--goal", "processed done", "--idem-key", "K5"])
    (proc / "W-OLD-B.json").write_text(json.dumps({"id": "W-OLD-B", "idem_key": "K6", "fingerprint": fp_of("processed blocked")}), encoding="utf-8")
    (r5 / "orchestrator" / "plans" / "W-OLD-B.json").write_text(json.dumps({"work_id": "W-OLD-B", "state": "blocked"}), encoding="utf-8")
    rc9, o9 = run_h(r5, ["--goal", "processed blocked", "--idem-key", "K6"])
    check("T2e_processed_done_blocks_blocked_retries", rc8 == 0 and o8.get("duplicate") is True
          and o8.get("id") == "W-OLD-D" and rc9 == 0 and not o9.get("duplicate") and o9.get("id") != "W-OLD-B",
          f"{o8.get('id')} / {o9.get('id')}")

    r6 = fresh_root("f_fingerprint")
    rc10, o10 = run_h(r6, ["--goal", "no key goal A"])
    rc11, o11 = run_h(r6, ["--goal", "no key goal A"])
    rc12, o12 = run_h(r6, ["--goal", "no key goal B"])
    check("T2f_fingerprint_dedupe_intact", not o10.get("duplicate") and o11.get("duplicate") is True
          and o12.get("duplicate") is not True and o10.get("id") != o12.get("id"))

    rg = fresh_root("g_alias")
    rcg1, og1 = run_h(rg, ["--goal", "alias goal"])
    wg = og1.get("id")
    settle_inbox(rg)
    plan_g = rg / "orchestrator" / "plans" / f"{wg}.json"
    plan_g.write_text(json.dumps({"work_id": wg, "state": "running", "fingerprint": fp_of("alias goal")}), encoding="utf-8")
    plan_before = plan_g.read_bytes()
    proc_g = rg / "orchestrator" / "processed" / f"{wg}.json"
    proc_before = proc_g.read_bytes()
    rcg2, og2 = run_h(rg, ["--goal", "alias goal", "--idem-key", "KA"])
    al = json.loads((rg / "orchestrator" / "aliases.json").read_text(encoding="utf-8"))
    check("T2g_alias_in_own_file_plan_processed_untouched",
          rcg2 == 0 and og2.get("duplicate") is True and og2.get("id") == wg and al.get(wg) == ["KA"]
          and plan_g.read_bytes() == plan_before and proc_g.read_bytes() == proc_before, f"aliases={al}")

    rh = fresh_root("h_inbox")
    rch1, oh1 = run_h(rh, ["--goal", "pending job", "--idem-key", "KH"])
    wh = oh1.get("id")
    inb_h = rh / "orchestrator" / "inbox" / f"{wh}.json"
    inb_before = inb_h.read_bytes()
    rch2, oh2 = run_h(rh, ["--goal", "pending job", "--idem-key", "KH"])
    rch3, oh3 = run_h(rh, ["--goal", "pending job", "--idem-key", "KH2"])
    check("T2h_inbox_bytes_unchanged_and_new_key_saved", rch2 == 0 and oh2.get("duplicate") is True
          and oh3.get("duplicate") is True and inb_h.read_bytes() == inb_before)

    rconf = fresh_root("i_conflict")
    rcc1, oc1 = run_h(rconf, ["--goal", "goal alpha", "--idem-key", "KC"])
    rcc2, oc2 = run_h(rconf, ["--goal", "goal beta", "--idem-key", "KC"])
    check("T2i_key_reuse_different_goal_conflict", rcc1 == 0 and rcc2 == 2 and oc2.get("conflict") is True, str(oc2))

    ru = fresh_root("j_unknown")
    rcu1, ou1 = run_h(ru, ["--goal", "unknown job", "--idem-key", "KU"])
    wu1 = ou1.get("id")
    inb_u = ru / "orchestrator" / "inbox" / f"{wu1}.json"
    old = time.time() - 3600
    os.utime(inb_u, (old, old))
    shutil.move(str(inb_u), str(ru / "orchestrator" / "processed" / f"{wu1}.json"))
    os.utime(ru / "orchestrator" / "processed" / f"{wu1}.json")
    rcu2, ou2 = run_h(ru, ["--goal", "unknown job", "--idem-key", "KU"])
    rcu3, ou3 = run_h(ru, ["--goal", "unknown job"])
    os.utime(ru / "orchestrator" / "processed" / f"{wu1}.json", (old, old))
    rcu4, ou4 = run_h(ru, ["--goal", "unknown job", "--idem-key", "KU"])
    check("T2j_unknown_within_grace_blocks_keyed_and_keyless_then_retries",
          rcu2 == 0 and ou2.get("duplicate") is True and ou2.get("state") == "unknown"
          and rcu3 == 0 and ou3.get("duplicate") is True and ou3.get("id") == wu1
          and rcu4 == 0 and not ou4.get("duplicate") and ou4.get("id") != wu1,
          f"{ou2.get('state')} / {ou3.get('id')} / {ou4.get('id')}")

    rk = fresh_root("k_keyless_grace")
    rck1, ok1 = run_h(rk, ["--goal", "keyless job"])
    wk = ok1.get("id")
    settle_inbox(rk)
    rck2, ok2 = run_h(rk, ["--goal", "keyless job"])
    os.utime(rk / "orchestrator" / "processed" / f"{wk}.json", (old, old))
    rck3, ok3 = run_h(rk, ["--goal", "keyless job"])
    check("T2k_fingerprint_fallback_respects_grace_then_retries",
          rck2 == 0 and ok2.get("duplicate") is True and ok2.get("id") == wk
          and rck3 == 0 and not ok3.get("duplicate") and ok3.get("id") != wk, f"{ok2} / {ok3.get('id')}")

    # T3 reviewer skill rules
    c = SKILL.read_text(encoding="utf-8")
    need = [
        "not_observed: re-run that reviewer once on the same tip; if still not_observed, stop and report to Boss as not reviewed.",
        'Only P0/P1 block (the "Important" level); P2/P3 never block.',
        "Only confirmed P0/P1 items go back to the writer.",
        "Raise only P0/P1 (Important) findings; suppress new nits.",
        "VERDICT: OK <full sha> or VERDICT: FAIL <full sha>",
    ]
    check("T3a_skill_review_rules", all(x in c for x in need),
          "missing: " + "; ".join(x for x in need if x not in c) if not all(x in c for x in need) else "ok")
    check("T3b_skill_replaced_old_rules", "Re-review ratchet from round 2" in c
          and "Any FAIL or disagreement: go to 6" not in c and "Send goal and finish line" in c)

    # T4 no locked or secret files in the branch tree
    check("T4a_no_soul_md_in_repo", not (ROOT / "SOUL.md").exists() and not (ROOT / "rules" / "SOUL.md").exists())
    blob_paths = [str(p) for p in ROOT.rglob("*") if p.is_file() and ".git" not in p.parts]
    bad = [p for p in blob_paths if p.lower().endswith((".env", ".pem", ".key", "auth.json", "hosts.yml"))]
    check("T4b_no_secret_files", not bad, str(bad[:5]))
except Exception as e:
    import traceback
    traceback.print_exc()
    check("UNCAUGHT", False, repr(e))
finally:
    shutil.rmtree(SCRATCH, ignore_errors=True)

passed = sum(1 for _, ok, _ in RESULTS if ok)
print(f"TOTAL {len(RESULTS)} PASSED {passed} FAILED {len(RESULTS) - passed}")
sys.exit(0 if passed == len(RESULTS) else 1)
