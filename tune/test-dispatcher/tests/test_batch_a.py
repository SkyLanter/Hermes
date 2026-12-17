#!/usr/bin/env python
"""Batch A1 tests: score/loop parser, done.json gate, build counter, delivery.

Plain python, no test framework, no dispatcher loop, no live paths. Run with the same python.exe as
start-test-dispatcher.ps1:
  C:\\Users\\skyla\\AppData\\Local\\Programs\\Python\\Python314\\python.exe C:\\AI\\shared\\hermes-tuning\\repo\\tune\\test-dispatcher\\tests\\test_batch_a.py
"""
import json
import os
import re
import shutil
import sys
import tempfile
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
DISP_DIR = HERE.parent
FIX = HERE / "fixtures"
sys.path.insert(0, str(DISP_DIR))
import dispatcher as D  # noqa: E402

REVIEW_CFG = {"enabled": True, "pass_score": 9, "min_loops": 5, "max_loops": 2}
LOGS = []
D.log = lambda m: LOGS.append(str(m))


def copy_fixture(name, tmp):
    dst = Path(tmp) / name.replace("/", "_")
    shutil.copytree(FIX / name, dst)
    return dst


def merge_dict(a, b):
    for k, v in b.items():
        if isinstance(v, dict) and isinstance(a.get(k), dict):
            merge_dict(a[k], v)
        else:
            a[k] = v


def apply_override(job_dir, over):
    """Apply a done.json override (and keep result.md in sync unless _result_md_score is given)."""
    over = dict(over)
    rms = over.pop("_result_md_score", None)
    rmd = over.pop("_result_md", None)
    dj = job_dir / "done.json"
    done = json.loads(dj.read_text(encoding="utf-8"))
    merge_dict(done, over)
    dj.write_text(json.dumps(done, indent=1), encoding="utf-8")
    if "self_score" in over and rms is None:
        rms = over["self_score"]
    if rms is not None:
        rp = job_dir / "result.md"
        t = rp.read_text(encoding="utf-8")
        t = re.sub(r"(?m)^Self-score:.*$", f"Self-score: {float(rms):g}/10", t)
        rp.write_text(t, encoding="utf-8")
    if rmd is not None:
        (job_dir / "result.md").write_text(rmd, encoding="utf-8")


def make_test_d(jobs):
    d = object.__new__(D.D)
    d.jobs = {j["id"]: j for j in jobs}
    d.last_launch = {}
    d.reports = {}
    d.down_since = {}
    d.last_status_post = 0
    launched = []

    def fake_launch(c, j, name):
        j["state"] = "running"
        j["device"] = name
        j["key"] = j["id"] + "__a1"
        launched.append(j["id"])
        return True

    d.pick = lambda c, j: "nuc"
    d.launch = fake_launch
    return d, launched


def brief(jid, title, extra_headers="", difficulty="hard"):
    return f"title: {title}\ndifficulty: {difficulty}\nreview: yes\nnotify: no\n{extra_headers}\n# Body\nwork to do\n"


HQ = {"devices": {"nuc": {"local": True}}, "difficulty_map": {"hard": ["nuc"], "easy": ["nuc"]}, "primary": "nuc",
      "hard_keywords": ["game", "build", "code"], "max_builds": 2, "max_builds_per_game": 1}


# ---------------------------------------------------------------- parser ------------------------------------------------------------------
def test_parser_baseline():
    txt = (FIX / "baseline_result.md").read_text(encoding="utf-8")
    r = D.parse_result_md(txt)
    assert r["score"] == 9.0, f"expected 9.0, got {r}"
    assert r["loops"] == 5, f"expected 5 loops, got {r}"
    assert r["score_source"] == "honest_status", r
    assert r["loops_source"] == "loop_table_rows", r


def test_parser_variants():
    man = json.loads((FIX / "parse" / "manifest.json").read_text(encoding="utf-8"))
    assert len(man) >= 7, "need 6+ text variants plus baseline"
    bad = []
    for rel, exp in man.items():
        txt = (FIX / rel).read_text(encoding="utf-8")
        r = D.parse_result_md(txt)
        if r["score"] != exp["score"] or r["loops"] != exp["loops"]:
            bad.append(f"{rel}: expected {exp}, got {r}")
    assert not bad, "; ".join(bad)


def test_parser_no_score():
    r = D.parse_result_md("# nothing here\njust prose.\n")
    assert r["score"] is None and r["loops"] is None, r


def test_read_self_report_prefers_done_json():
    with tempfile.TemporaryDirectory() as tmp:
        d = copy_fixture("gate_pass", tmp)
        r = D.read_self_report(d)
        assert r["score"] == 9.5 and r["loops"] == 5 and r["score_source"] == "done.json", r
        (d / "done.json").unlink()
        r2 = D.read_self_report(d)
        assert r2["score"] == 9.5 and r2["loops"] == 5 and r2["score_source"].startswith("result.md:"), r2


# ---------------------------------------------------------------- gate --------------------------------------------------------------------
def test_gate_pass():
    with tempfile.TemporaryDirectory() as tmp:
        d = copy_fixture("gate_pass", tmp)
        res = D.gate_check(d, REVIEW_CFG)
        assert res["pass"] is True, f"passing fixture failed: {res}"
        assert res["missing"] == [], res
        assert res["self_score"] == 9.5 and res["self_loops"] == 5 and res["score_source"] == "done.json", res
        # gate_job writes gate.json into the folder
        res2 = D.gate_job(d, REVIEW_CFG, job_id="fixture-1")
        gj = json.loads((d / "gate.json").read_text(encoding="utf-8"))
        assert gj["pass"] is True and gj["missing"] == [] and gj["job_id"] == "fixture-1", gj
        assert res2["pass"] is True


def test_gate_fail_no_done_json():
    with tempfile.TemporaryDirectory() as tmp:
        d = copy_fixture("gate_pass", tmp)
        (d / "done.json").unlink()
        res = D.gate_check(d, REVIEW_CFG)
        assert res["pass"] is False, res
        assert res["missing"] == ["done.json missing"], res
        assert res["result_md_score"] == 9.5, f"result.md score should still be reported: {res}"


def test_gate_fail_invalid_json():
    with tempfile.TemporaryDirectory() as tmp:
        d = copy_fixture("gate_pass", tmp)
        (d / "done.json").write_text("{ not json", encoding="utf-8")
        res = D.gate_check(d, REVIEW_CFG)
        assert res["pass"] is False and len(res["missing"]) == 1, res
        assert res["missing"][0].startswith("done.json invalid JSON"), res


def test_gate_fail_variants():
    man = json.loads((FIX / "gate_fails" / "manifest.json").read_text(encoding="utf-8"))
    assert len(man) >= 6, "need at least 5 failing fixtures"
    bad = []
    for name, expect in man.items():
        over = json.loads((FIX / "gate_fails" / name).read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as tmp:
            d = copy_fixture("gate_pass", tmp)
            apply_override(d, over)
            res = D.gate_check(d, REVIEW_CFG)
            if res["pass"] is not False or res["missing"] != expect:
                bad.append(f"{name}: expected missing {expect}, got pass={res['pass']} missing={res['missing']}")
    assert not bad, " | ".join(bad)


def test_gate_polish_needs_no_zip():
    with tempfile.TemporaryDirectory() as tmp:
        d = copy_fixture("gate_pass", tmp)
        apply_override(d, {"kind": "game-polish", "upload_zip": None})
        res = D.gate_check(d, REVIEW_CFG)
        assert res["pass"] is True, f"game-polish should pass without upload_zip: {res}"


def test_gate_game_design():
    with tempfile.TemporaryDirectory() as tmp:
        d = copy_fixture("gate_pass", tmp)
        apply_override(d, {"kind": "game-design", "files": ["design.md"], "build_dir": None, "upload_zip": None, "qa": None})
        res = D.gate_check(d, REVIEW_CFG)
        assert res["pass"] is False and "design doc missing" in res["missing"][0], res
        (d / "design.md").write_text("# design doc\n", encoding="utf-8")
        res2 = D.gate_check(d, REVIEW_CFG)
        assert res2["pass"] is True, res2


def test_gate_blocked_paths():
    with tempfile.TemporaryDirectory() as tmp:
        d = copy_fixture("gate_pass", tmp)
        apply_override(d, {"upload_zip": "../outside.zip"})
        res = D.gate_check(d, REVIEW_CFG)
        assert res["pass"] is False and any("upload_zip" in m for m in res["missing"]), res


# ---------------------------------------------------------------- review flow / status.json ----------------------------------------------
def test_review_gate_fix_loop_and_park():
    saved = (D.SHARED, D.DROPPED, D.slack, D.notify_thread)
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        D.SHARED = base
        D.DROPPED = base / "dropped"
        D.slack = lambda *a, **k: None
        try:
            # --- failing job: score 8.5 -> one fix loop append, queued
            jid = "20261216-120001-fixture-fail"
            jd = base / jid
            shutil.copytree(FIX / "gate_pass", jd)
            apply_override(jd, {"self_score": 8.5})
            (jd / "brief.md").write_text("# fixture brief\n", encoding="utf-8")
            j = {"id": jid, "title": "fixture fail", "state": "needs-review", "review": True, "notify": False,
                 "difficulty": "hard", "game": "demo-game", "review_loops": 0, "history": [], "attempts": [],
                 "queued_at": 1, "device": "nuc", "key": jid + "__a1", "contract": "hermes-done/1"}
            d, _ = make_test_d([j])
            d.review({"review": REVIEW_CFG})
            assert j["state"] == "queued" and j["review_loops"] == 1 and j.get("review_loop_pending") is True, j
            brief_txt = (jd / "brief.md").read_text(encoding="utf-8")
            assert "Gate fix loop 1" in brief_txt and "- [ ] self_score 8.5 < 9" in brief_txt, brief_txt
            st = json.loads((jd / "status.json").read_text(encoding="utf-8"))
            assert st["gate_pass"] is False and st["self_score"] == 8.5 and st["self_loops"] == 5, st
            assert st["gate_missing"] == ["self_score 8.5 < 9"] and st["score_source"] == "done.json", st
            gj = json.loads((jd / "gate.json").read_text(encoding="utf-8"))
            assert gj["pass"] is False and gj["missing"] == ["self_score 8.5 < 9"], gj

            # --- second failure after max_loops (2) -> parked (dropped) with DROPPED.md
            j["state"] = "needs-review"
            j["review_loops"] = 2
            d.review({"review": REVIEW_CFG})
            assert j["state"] == "dropped", j
            assert (jd / "DROPPED.md").exists(), "DROPPED.md not written on park"
            st = json.loads((jd / "status.json").read_text(encoding="utf-8"))
            assert st["state"] == "dropped" and st["gate_pass"] is False and "gate failed" in str(st.get("reason", "")), st
            assert (base / "dropped" / "demo-game.json").exists(), "drop marker missing"

            # --- passing job -> ready-for-qa, status.json agrees with result.md / done.json
            jid2 = "20261216-120002-fixture-pass"
            jd2 = base / jid2
            shutil.copytree(FIX / "gate_pass", jd2)
            (jd2 / "brief.md").write_text("# fixture brief\n", encoding="utf-8")
            j2 = {"id": jid2, "title": "fixture pass", "state": "needs-review", "review": True, "notify": False,
                  "difficulty": "hard", "game": "demo-game", "review_loops": 0, "history": [], "attempts": [],
                  "queued_at": 2, "device": "nuc", "key": jid2 + "__a1", "contract": "hermes-done/1"}
            d2, _ = make_test_d([j2])
            d2.review({"review": REVIEW_CFG})
            assert j2["state"] == "ready-for-qa", j2
            st2 = json.loads((jd2 / "status.json").read_text(encoding="utf-8"))
            assert st2["gate_pass"] is True and st2["gate_missing"] == [] and st2["self_score"] == 9.5, st2
            assert st2["self_loops"] == 5 and st2["score_source"] == "done.json", st2
            assert (jd2 / "gate.json").exists() and (jd2 / "review.md").exists()
            assert json.loads((jd2 / "gate.json").read_text(encoding="utf-8"))["pass"] is True
        finally:
            D.SHARED, D.DROPPED, D.slack, D.notify_thread = saved


def test_legacy_needs_review_not_relaunched():
    """Legacy job (no contract marker at intake) in needs-review: gate for info only, needs-retard, no requeue, brief unchanged."""
    saved = (D.SHARED, D.DROPPED, D.slack, D.notify_thread)
    LOGS.clear()
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        D.SHARED = base
        D.DROPPED = base / "dropped"
        D.slack = lambda *a, **k: None
        try:
            # (a) legacy job with no done.json, result.md passes 9.5/5 (the live baseline failure case)
            jid = "20261216-193027-baseline-legacy-nodone"
            jd = base / jid
            shutil.copytree(FIX / "gate_pass", jd)
            (jd / "done.json").unlink()
            (jd / "status.json").unlink(missing_ok=True)
            brief_txt = "# legacy brief\n\noriginal text, must stay byte-identical\n"
            (jd / "brief.md").write_text(brief_txt, encoding="utf-8")
            j = {"id": jid, "title": "legacy baseline", "state": "needs-review", "review": True, "notify": False,
                 "difficulty": "hard", "game": "lantern-drift", "review_loops": 0, "history": [], "attempts": [],
                 "queued_at": 1, "device": "nuc", "key": jid + "__a1"}  # no "contract" key -> legacy
            d, launched = make_test_d([j])
            d.gate_since = 1000.0
            d.review({"review": REVIEW_CFG})
            assert j["state"] == "needs-retard", j["state"]
            assert launched == [], f"legacy job must not be launched: {launched}"
            assert j["review_loops"] == 0 and not j.get("review_loop_pending"), j
            assert (jd / "brief.md").read_text(encoding="utf-8") == brief_txt, "brief.md was modified for a legacy job"
            gj = json.loads((jd / "gate.json").read_text(encoding="utf-8"))
            assert gj["pass"] is False and gj["missing"] == ["done.json missing"], gj
            assert gj["self_score"] == 9.5 and gj["self_loops"] == 5, gj
            st = json.loads((jd / "status.json").read_text(encoding="utf-8"))
            assert st["state"] == "needs-retard" and st["gate_missing"] == ["done.json missing"], st
            assert st["self_score"] == 9.5 and st["self_loops"] == 5, st
            assert st["gate_pass"] is False and st["gate_mode"] == "legacy-informational", st
            leg = [l for l in LOGS if "GATE LEGACY" in l and jid in l]
            assert len(leg) == 1 and "needs-retard" in leg[0], LOGS
            # a second tick must not log again (state left needs-review)
            n_logs = len(LOGS)
            d.review({"review": REVIEW_CFG})
            assert len(LOGS) == n_logs, "legacy job re-processed on the next review pass"

            # (b) legacy job whose gate PASSES: a passing gate is proof -> ready-for-qa like any other job (brief unchanged)
            jid2 = "20261216-193028-baseline-legacy-passing"
            jd2 = base / jid2
            shutil.copytree(FIX / "gate_pass", jd2)
            brief2 = "# legacy brief 2\n"
            (jd2 / "brief.md").write_text(brief2, encoding="utf-8")
            j2 = {"id": jid2, "title": "legacy passing", "state": "needs-review", "review": True, "notify": False,
                  "difficulty": "hard", "game": "lantern-drift", "review_loops": 0, "history": [], "attempts": [],
                  "queued_at": 2, "device": "nuc", "key": jid2 + "__a1"}
            d2, launched2 = make_test_d([j2])
            d2.gate_since = 1000.0
            d2.review({"review": REVIEW_CFG})
            assert j2["state"] == "ready-for-qa" and launched2 == [], j2
            assert (jd2 / "brief.md").read_text(encoding="utf-8") == brief2, "brief.md modified"
            assert json.loads((jd2 / "gate.json").read_text(encoding="utf-8"))["pass"] is True
            assert (jd2 / "review.md").exists(), "review.md missing for passing legacy job"
            st2 = json.loads((jd2 / "status.json").read_text(encoding="utf-8"))
            assert st2["gate_pass"] is True and st2["gate_missing"] == [] and st2["state"] == "ready-for-qa", st2

            # (c) contract marker set, but queued before gate_since -> still legacy
            jid3 = "20261216-193029-queued-pre-gate"
            jd3 = base / jid3
            shutil.copytree(FIX / "gate_pass", jd3)
            (jd3 / "done.json").unlink()
            (jd3 / "brief.md").write_text("# pre-gate\n", encoding="utf-8")
            j3 = {"id": jid3, "title": "pre gate", "state": "needs-review", "review": True, "notify": False,
                  "difficulty": "hard", "game": "lantern-drift", "review_loops": 0, "history": [], "attempts": [],
                  "queued_at": 5, "device": "nuc", "key": jid3 + "__a1", "contract": "hermes-done/1"}
            d3, launched3 = make_test_d([j3])
            d3.gate_since = 1000.0
            assert D.is_legacy_job(j3, 1000.0) is True and D.is_legacy_job(j3, 1.0) is False
            d3.review({"review": REVIEW_CFG})
            assert j3["state"] == "needs-retard" and launched3 == [], j3
            assert (jd3 / "brief.md").read_text(encoding="utf-8") == "# pre-gate\n"
        finally:
            D.SHARED, D.DROPPED, D.slack, D.notify_thread = saved


def test_new_job_missing_done_json_proof_only_fix_loop():
    """New job (contract marker) with done.json missing but result.md passing 9.5/5: fix loop asks only for the proof."""
    saved = (D.SHARED, D.DROPPED, D.slack, D.notify_thread)
    LOGS.clear()
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        D.SHARED = base
        D.DROPPED = base / "dropped"
        D.slack = lambda *a, **k: None
        try:
            jid = "20261216-220001-new-proof-only"
            jd = base / jid
            shutil.copytree(FIX / "gate_pass", jd)
            (jd / "done.json").unlink()
            (jd / "brief.md").write_text("# new brief\n", encoding="utf-8")
            j = {"id": jid, "title": "new proof only", "state": "needs-review", "review": True, "notify": False,
                 "difficulty": "hard", "game": "demo-game", "review_loops": 0, "history": [], "attempts": [],
                 "queued_at": 5000, "device": "nuc", "key": jid + "__a1", "contract": "hermes-done/1"}
            d, launched = make_test_d([j])
            d.gate_since = 1000.0
            d.review({"review": REVIEW_CFG})
            assert j["state"] == "queued" and launched == [], j
            assert j["review_loops"] == 1 and j.get("review_loop_pending") is True, j
            assert j.get("gate_fix_mode") == "proof-only", j
            bt = (jd / "brief.md").read_text(encoding="utf-8")
            assert "Gate fix loop 1" in bt and "- [ ] done.json missing" in bt, bt
            assert "do not rebuild; only produce the missing proof" in bt.lower(), bt
            assert "Fix every item" not in bt, bt
            assert "## Gate fix loop" in bt.split("\n")[-6] or bt.count("## Gate fix loop") == 1, bt
            st = json.loads((jd / "status.json").read_text(encoding="utf-8"))
            assert st["gate_pass"] is False and st["gate_missing"] == ["done.json missing"], st
            assert st["gate_fix_mode"] == "proof-only" and st["self_score"] == 9.5 and st["self_loops"] == 5, st
            gj = json.loads((jd / "gate.json").read_text(encoding="utf-8"))
            assert gj["pass"] is False and gj["missing"] == ["done.json missing"], gj
            assert any("proof-only" in l for l in LOGS), LOGS

            # missing done.json but result.md failing (8.0) -> ordinary full fix wording, no proof-only phrase
            jid2 = "20261216-220002-new-failing-result"
            jd2 = base / jid2
            shutil.copytree(FIX / "gate_pass", jd2)
            (jd2 / "done.json").unlink()
            t = (jd2 / "result.md").read_text(encoding="utf-8").replace("Self-score: 9.5/10", "Self-score: 8/10")
            (jd2 / "result.md").write_text(t, encoding="utf-8")
            (jd2 / "brief.md").write_text("# new brief 2\n", encoding="utf-8")
            j2 = {"id": jid2, "title": "new fail", "state": "needs-review", "review": True, "notify": False,
                  "difficulty": "hard", "game": "demo-game", "review_loops": 0, "history": [], "attempts": [],
                  "queued_at": 5001, "device": "nuc", "key": jid2 + "__a1", "contract": "hermes-done/1"}
            d2, _ = make_test_d([j2])
            d2.review({"review": REVIEW_CFG})
            assert j2["state"] == "queued" and j2.get("gate_fix_mode") == "full", j2
            bt2 = (jd2 / "brief.md").read_text(encoding="utf-8")
            assert "Fix every item" in bt2 and "only produce the missing proof" not in bt2.lower(), bt2

            # missing done.json and result.md with only a loop-table score (no Self-score line) -> full fix, not proof-only
            jid3 = "20261216-220003-new-table-only"
            jd3 = base / jid3
            jd3.mkdir()
            tbl = json.loads((FIX / "gate_fails" / "result_table_only.json").read_text(encoding="utf-8"))
            (jd3 / "result.md").write_text(tbl["_result_md"], encoding="utf-8")
            (jd3 / "brief.md").write_text("# new brief 3\n", encoding="utf-8")
            j3 = {"id": jid3, "title": "new table only", "state": "needs-review", "review": True, "notify": False,
                  "difficulty": "hard", "game": "demo-game", "review_loops": 0, "history": [], "attempts": [],
                  "queued_at": 5002, "device": "nuc", "key": jid3 + "__a1", "contract": "hermes-done/1"}
            d3, _ = make_test_d([j3])
            d3.review({"review": REVIEW_CFG})
            assert j3["state"] == "queued" and j3.get("gate_fix_mode") == "full", j3
            bt3 = (jd3 / "brief.md").read_text(encoding="utf-8")
            assert "Fix every item" in bt3 and "only produce the missing proof" not in bt3.lower(), bt3

            # make_job sets the contract marker at intake; is_legacy_job unit checks
            mj = D.make_job("j9", "b9", brief("j9", "new coding job", "kind: coding\n"), HQ)
            assert mj.get("contract") == "hermes-done/1", mj
            assert D.is_legacy_job(mj, None) is False and D.is_legacy_job({}, None) is False
            assert D.is_legacy_job({}, 20.0) is True  # no marker but queued before gate_since -> legacy by time
            assert D.is_legacy_job({"queued_at": 30}, 20.0) is False  # no marker after gate_since -> NOT legacy
            assert D.is_legacy_job({"contract": "hermes-done/1", "queued_at": 10}, 20.0) is True
            assert D.is_legacy_job({"contract": "hermes-done/1", "queued_at": 30}, 20.0) is False
        finally:
            D.SHARED, D.DROPPED, D.slack, D.notify_thread = saved


def test_gate_since_persisted_in_state():
    """D.__init__ stores gate_since in dispatcher-state.json on first gate start; legacy jobs stay legacy across restarts."""
    saved = (D.STATEF, D.BASE, D.SHARED)
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        try:
            D.STATEF = tmp / "dispatcher-state.json"
            D.BASE = tmp
            D.SHARED = tmp / "shared"
            legacy = {"id": "old-job", "title": "old", "state": "needs-review", "review": True, "notify": False,
                      "difficulty": "hard", "review_loops": 0, "history": [], "attempts": [], "queued_at": 100.0}
            D.STATEF.write_text(json.dumps({"jobs": {"old-job": legacy}, "last_launch": {}}), encoding="utf-8")
            d1 = D.D()
            assert isinstance(d1.gate_since, float) and d1.gate_since > 100.0, d1.gate_since
            assert D.is_legacy_job(d1.jobs["old-job"], d1.gate_since) is True
            d1.save()
            st = json.loads(D.STATEF.read_text(encoding="utf-8"))
            assert st["gate_since"] == d1.gate_since and "old-job" in st["jobs"], st
            d2 = D.D()
            assert d2.gate_since == d1.gate_since, "gate_since changed across restart"
            newj = D.make_job("new-job", "brief", "# t\n", HQ)
            assert newj["contract"] == "hermes-done/1" and newj["queued_at"] > d2.gate_since
            assert D.is_legacy_job(newj, d2.gate_since) is False, "new job after gate_since wrongly flagged legacy"
        finally:
            D.STATEF, D.BASE, D.SHARED = saved


# ---------------------------------------------------------------- build counter -----------------------------------------------------------
def test_build_rule_kinds():
    c = HQ
    b1 = D.make_job("j1", "b1", brief("j1", "DEMO build", "kind: game-build\ngame: demo\n"), c)
    assert b1["is_build"] is True and b1["game"] == "demo", b1
    b2 = D.make_job("j2", "b2", brief("j2", "SOME HARD JOB", "game: sky-drift\n"), c)
    assert b2["is_build"] is True and b2["game"] == "sky-drift", b2
    n1 = D.make_job("j3", "b3", brief("j3", "BATCH tuning hard job", "kind: coding\n"), c)
    assert n1["is_build"] is False, n1
    n2 = D.make_job("j4", "b4", brief("j4", "SOME HARD JOB no header"), c)
    assert n2["is_build"] is False, n2
    n3 = D.make_job("j5", "b5", brief("j5", "easy game note", "game: demo\n", difficulty="easy"), c)
    assert n3["is_build"] is False, n3
    p1 = D.make_job("j6", "b6", brief("j6", "POLISH demo", "kind: game-polish\ngame: demo\n"), c)
    assert p1["is_build"] is True, p1
    assert D.is_build_job({"difficulty": "hard", "game": "demo", "kind": "coding"}) is False, "legacy job without is_build must not count"
    assert D.is_build_job({"difficulty": "hard", "kind": "game-build"}) is True


def test_build_counter_third_build_waits():
    c = HQ
    jobs = [
        D.make_job("b1", "b1", brief("b1", "BUILD alpha", "kind: game-build\ngame: alpha\n"), c),
        D.make_job("b2", "b2", brief("b2", "BUILD beta", "kind: game-build\ngame: beta\n"), c),
        D.make_job("b3", "b3", brief("b3", "BUILD gamma", "kind: game-build\ngame: gamma\n"), c),
    ]
    for i, j in enumerate(jobs):
        j["queued_at"] = i + 1
    d, launched = make_test_d(jobs)
    d.schedule(c)
    assert launched == ["b1", "b2"], f"expected b1,b2 launched, got {launched}"
    assert jobs[2]["state"] == "queued" and "max_builds" in jobs[2].get("build_wait_note", ""), jobs[2]
    # one build finishes -> gamma starts on the next tick
    jobs[0]["state"] = "done"
    d.schedule(c)
    assert launched == ["b1", "b2", "b3"], launched
    assert jobs[2]["state"] == "running" and "build_wait_note" not in jobs[2], jobs[2]


def test_build_counter_same_game_second_waits():
    c = HQ
    jobs = [
        D.make_job("g1", "g1", brief("g1", "BUILD lantern pass 1", "kind: game-build\ngame: lantern-drift\n"), c),
        D.make_job("g2", "g2", brief("g2", "POLISH lantern pass 2", "kind: game-polish\ngame: lantern-drift\n"), c),
        D.make_job("g3", "g3", brief("g3", "BUILD other", "kind: game-build\ngame: other-game\n"), c),
    ]
    for i, j in enumerate(jobs):
        j["queued_at"] = i + 1
    d, launched = make_test_d(jobs)
    d.schedule(c)
    assert launched == ["g1", "g3"], f"second lantern-drift build must wait, other game may start: {launched}"
    assert jobs[0]["state"] == "running" and jobs[2]["state"] == "running", [j["state"] for j in jobs]
    assert jobs[1]["state"] == "queued" and "lantern-drift" in jobs[1].get("build_wait_note", ""), jobs[1]
    jobs[0]["state"] = "done"
    d.schedule(c)
    assert launched == ["g1", "g3", "g2"], launched


def test_build_counter_nonbuild_not_blocked():
    c = HQ
    jobs = [
        D.make_job("b1", "b1", brief("b1", "BUILD alpha", "kind: game-build\ngame: alpha\n"), c),
        D.make_job("b2", "b2", brief("b2", "BUILD beta", "kind: game-build\ngame: beta\n"), c),
        D.make_job("b3", "b3", brief("b3", "BUILD gamma", "kind: game-build\ngame: gamma\n"), c),
        D.make_job("n1", "n1", brief("n1", "BATCH A tuning hard job", "kind: coding\n"), c),
        D.make_job("n2", "n2", brief("n2", "writing task", "kind: writing\n"), c),
    ]
    for i, j in enumerate(jobs):
        j["queued_at"] = i + 1
    d, launched = make_test_d(jobs)
    d.schedule(c)
    assert launched == ["b1", "b2", "n1", "n2"], f"non-build jobs must not be blocked behind a waiting build: {launched}"
    assert jobs[2]["state"] == "queued", jobs[2]
    assert jobs[3]["state"] == "running" and jobs[4]["state"] == "running"


def test_build_counter_two_already_running():
    c = HQ
    r1 = D.make_job("r1", "r1", brief("r1", "BUILD alpha", "kind: game-build\ngame: alpha\n"), c)
    r2 = D.make_job("r2", "r2", brief("r2", "BUILD beta", "kind: game-build\ngame: beta\n"), c)
    r1["state"] = "running"; r2["state"] = "running"
    q1 = D.make_job("q1", "q1", brief("q1", "BUILD gamma", "kind: game-build\ngame: gamma\n"), c)
    n1 = D.make_job("q2", "q2", brief("q2", "BATCH tuning", "kind: coding\n"), c)
    q1["queued_at"] = 1; n1["queued_at"] = 2
    d, launched = make_test_d([r1, r2, q1, n1])
    d.schedule(c)
    assert launched == ["q2"], launched
    assert q1["state"] == "queued"


# ---------------------------------------------------------------- delivery ----------------------------------------------------------------
def _mk_jobs_local(root, key, work_fallback=True):
    src = root / key
    (src / "build" / "demo").mkdir(parents=True)
    (src / "build" / "demo" / "index.html").write_text("<html>demo</html>", encoding="utf-8")
    (src / "build" / "demo" / "node_modules" / "pkg").mkdir(parents=True)
    (src / "build" / "demo" / "node_modules" / "pkg" / "x.js").write_text("skip me", encoding="utf-8")
    (src / "build" / "demo" / ".git").mkdir(parents=True)
    (src / "build" / "demo" / ".git" / "config").write_text("skip me too", encoding="utf-8")
    up = (src / "work" if work_fallback else src) / "upload"
    up.mkdir(parents=True)
    (up / "game.zip").write_bytes(b"PK\x05\x06" + b"\x00" * 40)
    (up / "cover.png").write_bytes(b"\x89PNG" + b"\x00" * 20)
    qa = (src / "work" if work_fallback else src) / "qa"
    qa.mkdir(parents=True)
    (qa / "selfreview.json").write_text('{"pass": true}', encoding="utf-8")
    for f, body in [("progress.md", "progress"), ("done.json", '{"schema": "hermes-done/1"}'), ("result.md", "# result"),
                    ("output.txt", "out"), ("usage.json", "{}"), ("err.log", "")]:
        (src / f).write_text(body, encoding="utf-8")
    return src


def test_delivery_local_copy_with_work_fallback():
    saved_local = D.JOBS_LOCAL
    LOGS.clear()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            root = tmp / "jobs-local"
            key = "20261216-120000-fixture-delivery__a1"
            _mk_jobs_local(root, key, work_fallback=True)
            D.JOBS_LOCAL = root
            dest = tmp / "shared" / "job-1"
            D.pull_results("nuc", {"local": True}, key, dest)
            need = ["build/demo/index.html", "upload/game.zip", "upload/cover.png", "qa/selfreview.json",
                    "progress.md", "done.json", "result.md", "output.txt", "usage.json", "err.log"]
            for rel in need:
                assert (dest / rel).is_file(), f"missing delivered file {rel}"
            assert not (dest / "build/demo/node_modules").exists(), "node_modules must be skipped"
            assert not (dest / "build/demo/.git").exists(), ".git must be skipped"
            assert not (dest / "work").exists(), "work/ itself must not be copied"
            assert (dest / "upload/game.zip").read_bytes().startswith(b"PK"), "upload zip bytes changed"
            assert any("DELIVERY" in l and "work\\" in l for l in LOGS), LOGS

            # files at attempt root win over work/ fallback
            _mk_jobs_local(root, key + "_root", work_fallback=False)
            dest2 = tmp / "shared" / "job-2"
            D.pull_results("nuc", {"local": True}, key + "_root", dest2)
            assert (dest2 / "build/demo/index.html").is_file() and (dest2 / "upload/game.zip").is_file(), "root delivery failed"
            assert (dest2 / "qa/selfreview.json").is_file()
    finally:
        D.JOBS_LOCAL = saved_local


def test_delivery_cap_skips_and_logs():
    saved_local = D.JOBS_LOCAL
    LOGS.clear()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            root = tmp / "jobs-local"
            key = "20261216-120001-fixture-cap__a1"
            src = _mk_jobs_local(root, key, work_fallback=True)
            (src / "work" / "upload" / "big.bin").write_bytes(b"\x00" * 20000)
            D.JOBS_LOCAL = root
            dest = tmp / "shared" / "job-cap"
            # 45 byte cap: build/demo/index.html (15 B) and cover.png (23 B) fit (38 B); big.bin (20000 B) and the
            # remaining files are skipped and logged.
            D.pull_results("nuc", {"local": True}, key, dest, cap_mb=45 / 1048576)
            assert (dest / "build/demo/index.html").is_file()
            assert not (dest / "upload/big.bin").exists(), "oversize file was copied past the cap"
            assert not (dest / "upload/game.zip").exists(), "file over the remaining cap was copied"
            assert not (dest / "result.md").exists(), "file over the remaining cap was copied (text)"
            assert any("CAP" in l for l in LOGS), f"no cap log line: {LOGS}"
    finally:
        D.JOBS_LOCAL = saved_local


def test_cfg_loads_config_json_with_bom():
    """The test config.json is written by PowerShell (UTF-8 BOM); lj() must still load it (max_jobs 2, build keys)."""
    saved = D.CFGF
    try:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "config.json"
            raw = (DISP_DIR / "config.json").read_text(encoding="utf-8-sig")
            p.write_bytes(b"\xef\xbb\xbf" + raw.encode("utf-8"))
            D.CFGF = p
            c = D.cfg()
            assert c["devices"]["nuc"]["max_jobs"] == 2, c["devices"]
            assert c["max_builds"] == 2 and c["max_builds_per_game"] == 1, {k: c.get(k) for k in ("max_builds", "max_builds_per_game")}
            assert c["review"]["pass_score"] == 9 and c["review"]["min_loops"] == 5 and c["review"]["max_loops"] == 2, c["review"]
    finally:
        D.CFGF = saved


def test_gate_check_cli():
    """tools/gate-check.py: PASS exit 0, FAIL exit 1 + missing list, usage error exit 2 (repo copy, no live paths)."""
    import subprocess
    cli = DISP_DIR.parent / "tools" / "gate-check.py"
    py = sys.executable
    r = subprocess.run([py, str(cli), str(FIX / "gate_pass")], capture_output=True, text=True)
    assert r.returncode == 0 and r.stdout.splitlines()[0].strip() == "PASS", (r.returncode, r.stdout, r.stderr)
    with tempfile.TemporaryDirectory() as tmp:
        d = copy_fixture("gate_pass", tmp)
        apply_override(d, {"self_score": 8.5})
        r2 = subprocess.run([py, str(cli), str(d)], capture_output=True, text=True)
        assert r2.returncode == 1 and r2.stdout.splitlines()[0].strip() == "FAIL", (r2.returncode, r2.stdout, r2.stderr)
        assert "- self_score 8.5 < 9" in r2.stdout, r2.stdout
        d3 = Path(tmp) / "gate_pass_nodone"
        shutil.copytree(FIX / "gate_pass", d3)
        (d3 / "done.json").unlink()
        r3 = subprocess.run([py, str(cli), str(d3)], capture_output=True, text=True)
        assert r3.returncode == 1 and "- done.json missing" in r3.stdout, r3.stdout
    r4 = subprocess.run([py, str(cli)], capture_output=True, text=True)
    assert r4.returncode == 2 and "usage" in r4.stdout.lower(), (r4.returncode, r4.stdout)
    r5 = subprocess.run([py, str(cli), str(FIX / "does-not-exist")], capture_output=True, text=True)
    assert r5.returncode == 2, (r5.returncode, r5.stdout)


def test_round3_post_gate_old_intake_passes_and_fails():
    """(a) job intaken by old code (no contract marker) queued AFTER gate_since, gate passes -> ready-for-qa.
    (b) same but gate fails -> normal fix loop (brief appended, requeued)."""
    saved = (D.SHARED, D.DROPPED, D.slack, D.notify_thread)
    LOGS.clear()
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        D.SHARED = base
        D.DROPPED = base / "dropped"
        D.slack = lambda *a, **k: None
        try:
            # (a) passing, no marker, queued after gate_since
            jid = "20261216-213500-old-intake-passing"
            jd = base / jid
            shutil.copytree(FIX / "gate_pass", jd)
            brief_txt = "# old-intake brief, must stay unchanged\n"
            (jd / "brief.md").write_text(brief_txt, encoding="utf-8")
            j = {"id": jid, "title": "old intake passing", "state": "needs-review", "review": True, "notify": False,
                 "difficulty": "hard", "game": "lantern-drift", "review_loops": 0, "history": [], "attempts": [],
                 "queued_at": 5000, "device": "nuc", "key": jid + "__a1"}  # no contract marker
            assert "contract" not in j
            d, launched = make_test_d([j])
            d.gate_since = 1000.0
            assert D.is_legacy_job(j, d.gate_since) is False
            d.review({"review": REVIEW_CFG})
            assert j["state"] == "ready-for-qa", j
            assert launched == [], launched
            assert (jd / "brief.md").read_text(encoding="utf-8") == brief_txt, "brief.md changed on passing job"
            assert (jd / "review.md").exists() and (jd / "gate.json").exists()
            st = json.loads((jd / "status.json").read_text(encoding="utf-8"))
            assert st["state"] == "ready-for-qa" and st["gate_pass"] is True and st["gate_missing"] == [], st
            assert any("GATE PASS" in l and jid in l for l in LOGS), LOGS

            # (b) failing, no marker, queued after gate_since -> normal fix loop
            jid2 = "20261216-213501-old-intake-failing"
            jd2 = base / jid2
            shutil.copytree(FIX / "gate_pass", jd2)
            apply_override(jd2, {"self_score": 8.5})
            brief2 = "# old-intake brief 2\n"
            (jd2 / "brief.md").write_text(brief2, encoding="utf-8")
            j2 = {"id": jid2, "title": "old intake failing", "state": "needs-review", "review": True, "notify": False,
                  "difficulty": "hard", "game": "lantern-drift", "review_loops": 0, "history": [], "attempts": [],
                  "queued_at": 5001, "device": "nuc", "key": jid2 + "__a1"}  # no contract marker
            d2, launched2 = make_test_d([j2])
            d2.gate_since = 1000.0
            d2.review({"review": REVIEW_CFG})
            assert j2["state"] == "queued", j2
            assert j2["review_loops"] == 1 and j2.get("review_loop_pending") is True, j2
            assert j2.get("gate_fix_mode") == "full", j2
            assert launched2 == [], launched2
            bt = (jd2 / "brief.md").read_text(encoding="utf-8")
            assert bt.startswith(brief2) and "Gate fix loop 1" in bt and "- [ ] self_score 8.5 < 9" in bt, bt
            st2 = json.loads((jd2 / "status.json").read_text(encoding="utf-8"))
            assert st2["state"] == "queued" and st2["gate_pass"] is False, st2
            assert st2["gate_missing"] == ["self_score 8.5 < 9"], st2
        finally:
            D.SHARED, D.DROPPED, D.slack, D.notify_thread = saved


def test_round3_pre_gate_fail_needs_retard_and_config_persisted():
    """(c) job queued BEFORE gate_since, gate fails -> needs-retard, no relaunch, brief unchanged.
    (d) config gate_since is persisted by the first Dispatcher start and reused by the next start."""
    saved = (D.SHARED, D.DROPPED, D.slack, D.notify_thread, D.STATEF, D.BASE, D.CFGF)
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        D.SHARED = tmp / "shared"
        D.SHARED.mkdir()
        D.DROPPED = tmp / "dropped"
        D.slack = lambda *a, **k: None
        try:
            # (c) pre-gate failing job with marker set
            jid = "20261216-210000-pre-gate-failing"
            jd = D.SHARED / jid
            shutil.copytree(FIX / "gate_pass", jd)
            apply_override(jd, {"self_score": 8.5})
            brief_txt = "# pre-gate brief must stay byte-identical\n"
            (jd / "brief.md").write_text(brief_txt, encoding="utf-8")
            j = {"id": jid, "title": "pre gate failing", "state": "needs-review", "review": True, "notify": False,
                 "difficulty": "hard", "game": "lantern-drift", "review_loops": 0, "history": [], "attempts": [],
                 "queued_at": 500, "device": "nuc", "key": jid + "__a1", "contract": "hermes-done/1"}
            d, launched = make_test_d([j])
            d.gate_since = 1000.0
            d.review({"review": REVIEW_CFG})
            assert j["state"] == "needs-retard", j
            assert launched == [], launched
            assert j["review_loops"] == 0 and not j.get("review_loop_pending"), j
            assert (jd / "brief.md").read_text(encoding="utf-8") == brief_txt, "brief.md modified for legacy job"
            st = json.loads((jd / "status.json").read_text(encoding="utf-8"))
            assert st["state"] == "needs-retard" and st["gate_pass"] is False, st
            assert st["gate_mode"] == "legacy-informational", st

            # (d) gate_since from config.json persisted on first start and reused (even if config changes)
            D.STATEF = tmp / "dispatcher-state.json"
            D.BASE = tmp
            D.CFGF = tmp / "config.json"
            D.CFGF.write_text(json.dumps({"gate_since": 1234.5}), encoding="utf-8")
            D.STATEF.write_text(json.dumps({"jobs": {}, "last_launch": {}}), encoding="utf-8")
            d1 = D.D()
            assert d1.gate_since == 1234.5, d1.gate_since
            st1 = json.loads(D.STATEF.read_text(encoding="utf-8"))
            assert st1.get("gate_since") == 1234.5, st1  # persisted immediately on first start
            # second start: persisted value wins over a changed config
            D.CFGF.write_text(json.dumps({"gate_since": 9999.0}), encoding="utf-8")
            d2 = D.D()
            assert d2.gate_since == 1234.5, f"gate_since not reused across starts: {d2.gate_since}"
            st2 = json.loads(D.STATEF.read_text(encoding="utf-8"))
            assert st2.get("gate_since") == 1234.5, st2
            # jobs around the persisted boundary
            assert D.is_legacy_job({"queued_at": 1200}, d2.gate_since) is True
            assert D.is_legacy_job({"queued_at": 1300}, d2.gate_since) is False
        finally:
            D.SHARED, D.DROPPED, D.slack, D.notify_thread, D.STATEF, D.BASE, D.CFGF = saved


TESTS = [
    test_cfg_loads_config_json_with_bom,
    test_gate_check_cli,
    test_parser_baseline,
    test_parser_variants,
    test_parser_no_score,
    test_read_self_report_prefers_done_json,
    test_gate_pass,
    test_gate_fail_no_done_json,
    test_gate_fail_invalid_json,
    test_gate_fail_variants,
    test_gate_polish_needs_no_zip,
    test_gate_game_design,
    test_gate_blocked_paths,
    test_review_gate_fix_loop_and_park,
    test_legacy_needs_review_not_relaunched,
    test_new_job_missing_done_json_proof_only_fix_loop,
    test_gate_since_persisted_in_state,
    test_round3_post_gate_old_intake_passes_and_fails,
    test_round3_pre_gate_fail_needs_retard_and_config_persisted,
    test_build_rule_kinds,
    test_build_counter_third_build_waits,
    test_build_counter_same_game_second_waits,
    test_build_counter_nonbuild_not_blocked,
    test_build_counter_two_already_running,
    test_delivery_local_copy_with_work_fallback,
    test_delivery_cap_skips_and_logs,
]


def main():
    passed = failed = 0
    for fn in TESTS:
        try:
            fn()
            passed += 1
            print(f"ok   - {fn.__name__}")
        except Exception as e:
            failed += 1
            print(f"FAIL - {fn.__name__}: {e}")
            if not isinstance(e, AssertionError):
                traceback.print_exc()
    print(f"\n{passed}/{passed + failed} tests passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
