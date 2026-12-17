#!/usr/bin/env python
"""Batch A rework round 1 tests (R1-A): universal done.json contract injection, mandatory gate (no review:no
bypass), A3 template example parse, gate_since first-start persistence, live-dispatcher path rewrite tool.

Plain python, no test framework, no live paths.
  C:\\Users\\skyla\\AppData\\Local\\Programs\\Python\\Python314\\python.exe C:\\AI\\shared\\hermes-tuning\\repo\\tune\\test-dispatcher\\tests\\test_batch_r1.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
DISP_DIR = HERE.parent
TUNE = DISP_DIR.parent
REPO = TUNE.parent
FIX = HERE / "fixtures"
sys.path.insert(0, str(DISP_DIR))
import dispatcher as D  # noqa: E402

REVIEW_CFG = {"enabled": True, "pass_score": 9, "min_loops": 5, "max_loops": 2}
LOGS = []
D.log = lambda m: LOGS.append(str(m))

HQ = dict(D.DEFAULT_CFG)
HQ["devices"] = {"nuc": {"local": True, "ram_gate_pct": 80, "max_jobs": None}}
HQ["difficulty_map"] = {"hard": ["nuc"], "easy": ["nuc"]}
HQ["primary"] = "nuc"


class patched_globals:
    """Save/restore the dispatcher module path globals the tests redirect to a temp folder."""

    NAMES = ("SHARED", "QUEUE", "DROPPED", "PAUSED", "JOBS_LOCAL", "BASE", "CFGF", "STATEF", "LOG")

    def __enter__(self):
        self.saved = {n: getattr(D, n) for n in self.NAMES}
        return self

    def __exit__(self, *a):
        for n, v in self.saved.items():
            setattr(D, n, v)


def write_brief_without_done_json(qdir, name, kind, title=None):
    p = qdir / (name + ".md")
    p.write_text(f"title: {title or name}\ndifficulty: easy\nreview: no\nnotify: no\nkind: {kind}\n\n"
                 f"# Original brief body\nDeliver the thing. This original brief never mentions the completion file.\n",
                 encoding="utf-8")
    old = time.time() - 60
    os.utime(p, (old, old))
    return p


CONTRACT_TOKENS = ["hermes-done/1", "schema", "self_score >= 9", "loops >= 5", "loop_scores", "ledger_ok",
                   "processes_stopped", "build_dir", "upload_zip", "qa", "selfreview_json", "viewports_passed",
                   "console_errors", "ad_break_ok", "ad_fail_ok", "vision_checked", "vision_fail", "files"]


def test_intake_injects_full_contract_for_every_kind():
    """A1 acceptance: a brief with no done.json text, after intake, contains the full contract block; every kind."""
    LOGS.clear()
    with patched_globals() as pg, tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        (tmp / "queue").mkdir(); (tmp / "dropped").mkdir()
        D.SHARED = tmp / "shared"; D.SHARED.mkdir()
        D.QUEUE = tmp / "queue"; D.DROPPED = tmp / "dropped"; D.PAUSED = tmp / "PAUSED"
        D.JOBS_LOCAL = tmp / "jobs-local"
        D.BASE = tmp; D.CFGF = tmp / "config.json"; D.STATEF = tmp / "dispatcher-state.json"
        D.LOG = tmp / "dispatcher.log"
        D.CFGF.write_text(json.dumps({"devices": {"nuc": {"local": True}}}), encoding="utf-8")
        d = D.D()
        by_kind = {}
        for kind in D.DONE_KINDS:
            p = write_brief_without_done_json(D.QUEUE, kind + "-brief", kind, title=f"{kind} deliverable")
            orig = p.read_text(encoding="utf-8")
            assert "done.json" not in orig.lower() and "hermes-done" not in orig.lower(), "test brief must not mention contract"
            d.intake(HQ)
            assert not p.exists(), "queue file not consumed"
            jid = [jid for jid, j in d.jobs.items() if j["kind"] == kind][-1]
            bt = (D.SHARED / jid / "brief.md").read_text(encoding="utf-8")
            assert bt.startswith(orig.split("\n")[0]), "original brief header lost"
            assert "Deliver the thing. This original brief never mentions the completion file." in bt, "original body lost"
            assert D.CONTRACT_HEADING in bt, f"contract heading missing for {kind}"
            assert bt.count(D.CONTRACT_HEADING) == 1, f"contract injected more than once for {kind}"
            assert jid in bt, "job id missing in contract block"
            assert f'For this job use "kind": "{kind}"' in bt, f"kind hint missing for {kind}:\n{bt[-500:]}"
            low = bt.lower()
            missing = [t for t in CONTRACT_TOKENS if t.lower() not in low]
            assert not missing, f"{kind}: contract missing tokens {missing}"
            # the sample done.json block must be valid JSON with the concrete kind and a files list
            block = bt.split("```json", 1)[1].split("```", 1)[0]
            sample = json.loads(block)
            assert sample["schema"] == "hermes-done/1" and sample["kind"] == kind and sample["job_id"] == jid, sample
            assert isinstance(sample["files"], list) and sample["files"], sample
            assert isinstance(sample["loop_scores"], list) and len(sample["loop_scores"]) == sample["loops"], sample
            for phrase in ("game kinds (game-build, game-polish, game-packaging)", "game-design", "self_score",
                           "loops", "ledger_ok", "processes_stopped"):
                assert phrase.lower() in low, f"{kind}: missing contract phrase {phrase!r}"
            st = json.loads((D.SHARED / jid / "status.json").read_text(encoding="utf-8"))
            assert st.get("contract") == "hermes-done/1", st.get("contract")
            by_kind[kind] = bt
        assert len(by_kind) == 8, len(by_kind)
        # idempotent: injecting again changes nothing
        one = by_kind["writing"]
        assert D.inject_completion_contract(one, "whatever", "writing") == one
        # a brief that already mentions done.json still gets the full contract block
        already = "# Already\nWrite done.json with schema hermes-done/1 and result.md.\n"
        out = D.inject_completion_contract(already, "jid-9", "coding")
        assert D.CONTRACT_HEADING in out and 'For this job use "kind": "coding"' in out
        assert "Write done.json with schema hermes-done/1 and result.md." in out


def make_collect_d(tmp):
    """Real Dispatcher object with temp paths (no __init__ side effects on the real state file)."""
    d = object.__new__(D.D)
    d.jobs = {}
    d.last_launch = {}
    d.reports = {"nuc": {"worker_alive": True, "ram": 20, "jobs": {}}}
    d.down_since = {}
    d.last_status_post = 0
    d.gate_since = 1000.0
    return d


def put_attempt_files(tmp, key, kind, score, loops, review_flag):
    """Write a minimal job attempt folder under JOBS_LOCAL (what pull_results copies from)."""
    src = tmp / "jobs-local" / key
    src.mkdir(parents=True, exist_ok=True)
    (src / "output.txt").write_text("job finished\n", encoding="utf-8")
    done = {"schema": "hermes-done/1", "job_id": key.split("__")[0], "kind": kind, "status": "complete",
            "result_md": "result.md", "self_score": score, "loops": loops,
            "loop_scores": [score] * loops, "ledger_ok": True, "processes_stopped": True,
            "build_dir": None, "upload_zip": None, "qa": None, "files": ["out.md"], "commits": [], "open_items": []}
    (src / "done.json").write_text(json.dumps(done, indent=1), encoding="utf-8")
    (src / "result.md").write_text(f"# result\n\n| Loop | tested | score |\n|---|---|---|\n"
                                   + "\n".join(f"| {i} | t | {score} |" for i in range(1, loops + 1))
                                   + f"\n\nSelf-score: {score}/10\nCompleted {loops} loops\n", encoding="utf-8")
    return src


def test_review_no_writing_job_score8_is_not_done_and_gets_fix_loop():
    """A2 acceptance: writing job with review:no + 8/10 after 1 loop is NOT accepted; it gets the gate fix loop."""
    LOGS.clear()
    saved_slack = D.slack
    D.slack = lambda *a, **k: None
    try:
        with patched_globals(), tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            D.SHARED = tmp / "shared"; D.SHARED.mkdir()
            D.DROPPED = tmp / "dropped"; D.JOBS_LOCAL = tmp / "jobs-local"
            D.PAUSED = tmp / "PAUSED"; D.BASE = tmp; D.LOG = tmp / "dispatcher.log"
            D.STATEF = tmp / "state.json"; D.STATEF.write_text(json.dumps({"jobs": {}, "last_launch": {}}), encoding="utf-8")
            D.CFGF = tmp / "config.json"; D.CFGF.write_text("{}", encoding="utf-8")
            c = json.loads(json.dumps(HQ)); c["review"] = REVIEW_CFG; c["devices"]["nuc"]["local"] = True
            c["slack"] = {"enabled": False}
            jid = "20261217-060001-writing-easy"
            key = jid + "__a1"
            j = D.make_job(jid, "brief", "title: Write a post\ndifficulty: easy\nreview: no\nnotify: no\nkind: writing\n\n# B\nhomepage copy\n", c)
            assert j["review"] is False and j["difficulty"] == "easy" and j["kind"] == "writing", j
            j.update({"state": "running", "device": "nuc", "key": key, "started": time.time() - 30,
                      "review_loops": 0, "history": [], "attempts": []})
            # brief.md as intake writes it (with contract)
            jd = D.SHARED / jid; jd.mkdir(parents=True)
            (jd / "brief.md").write_text(D.inject_completion_contract("# B\nhomepage copy\n", jid, "writing"), encoding="utf-8")
            put_attempt_files(tmp, key, "writing", 8, 1, False)
            d = make_collect_d(tmp)
            d.jobs[jid] = j
            d.reports["nuc"]["jobs"][key] = {"state": "done", "exit": 0}
            d.collect(c)
            assert j["state"] == "needs-review", f"review:no job must still enter the gate, got {j['state']}"
            d.review(c)
            assert j["state"] == "queued" and j.get("review_loop_pending") is True, j
            assert j["review_loops"] == 1 and j.get("gate_fix_mode") == "full", j
            gj = json.loads((jd / "gate.json").read_text(encoding="utf-8"))
            assert gj["pass"] is False and any("self_score 8 < 9" in m for m in gj["missing"]), gj
            assert any("loops 1 < 5" in m for m in gj["missing"]), gj
            assert "Gate fix loop 1" in (jd / "brief.md").read_text(encoding="utf-8")
            st = json.loads((jd / "status.json").read_text(encoding="utf-8"))
            assert st["gate_pass"] is False and st["self_score"] == 8 and st["self_loops"] == 1, st
    finally:
        D.slack = saved_slack


def test_review_no_research_and_game_design_low_score_get_fix_loop():
    """A2 acceptance: another easy/review:no job (research and game-design) with 8/1 is not accepted either."""
    D.slack = lambda *a, **k: None
    try:
        with patched_globals(), tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            D.SHARED = tmp / "shared"; D.SHARED.mkdir()
            D.DROPPED = tmp / "dropped"; D.JOBS_LOCAL = tmp / "jobs-local"
            D.PAUSED = tmp / "PAUSED"; D.BASE = tmp; D.LOG = tmp / "dispatcher.log"
            for kind in ("research", "game-design"):
                jid = f"20261217-06000-{kind}"
                key = jid + "__a1"
                brief_txt = f"title: easy {kind}\ndifficulty: easy\nreview: no\nnotify: no\nkind: {kind}\n\n# body\n"
                j = D.make_job(jid, "brief", brief_txt, HQ)
                assert j["review"] is False
                j.update({"state": "running", "device": "nuc", "key": key, "started": time.time() - 30,
                          "review_loops": 0, "history": [], "attempts": []})
                jd = D.SHARED / jid; jd.mkdir(parents=True)
                (jd / "brief.md").write_text(D.inject_completion_contract(brief_txt, jid, kind), encoding="utf-8")
                put_attempt_files(tmp, key, kind, 8, 1, False)
                if kind == "game-design":
                    (tmp / "jobs-local" / key / "design.md").write_text("# design\n", encoding="utf-8")
                    dj = json.loads((tmp / "jobs-local" / key / "done.json").read_text(encoding="utf-8"))
                    dj["files"] = ["design.md"]
                    (tmp / "jobs-local" / key / "done.json").write_text(json.dumps(dj), encoding="utf-8")
                d = make_collect_d(tmp); d.jobs[jid] = j
                d.reports["nuc"]["jobs"][key] = {"state": "done", "exit": 0}
                c = json.loads(json.dumps(HQ)); c["review"] = REVIEW_CFG; c["slack"] = {"enabled": False}
                d.collect(c)
                assert j["state"] == "needs-review", (kind, j["state"])
                d.review(c)
                assert j["state"] == "queued" and j["review_loops"] == 1, (kind, j["state"], j.get("review_loops"))
                st = json.loads((jd / "status.json").read_text(encoding="utf-8"))
                assert st["gate_pass"] is False, (kind, st)
                assert any("self_score 8 < 9" in m for m in st["gate_missing"]), (kind, st["gate_missing"])
    finally:
        pass


def test_review_no_job_92_five_loops_passes_gate():
    """A2 acceptance: a 9.2 / 5-loop easy review:no job passes the gate -> ready-for-qa (not 'done' bypass)."""
    D.slack = lambda *a, **k: None
    with patched_globals(), tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        D.SHARED = tmp / "shared"; D.SHARED.mkdir()
        D.DROPPED = tmp / "dropped"; D.JOBS_LOCAL = tmp / "jobs-local"
        D.PAUSED = tmp / "PAUSED"; D.BASE = tmp; D.LOG = tmp / "dispatcher.log"
        jid = "20261217-060002-research-good"; key = jid + "__a1"
        brief_txt = "title: good research\ndifficulty: easy\nreview: no\nnotify: no\nkind: research\n\n# body\n"
        j = D.make_job(jid, "brief", brief_txt, HQ)
        assert j["review"] is False
        j.update({"state": "running", "device": "nuc", "key": key, "started": time.time() - 30,
                  "review_loops": 0, "history": [], "attempts": []})
        jd = D.SHARED / jid; jd.mkdir(parents=True)
        (jd / "brief.md").write_text(D.inject_completion_contract(brief_txt, jid, "research"), encoding="utf-8")
        put_attempt_files(tmp, key, "research", 9.2, 5, False)
        d = make_collect_d(tmp); d.jobs[jid] = j
        d.reports["nuc"]["jobs"][key] = {"state": "done", "exit": 0}
        c = json.loads(json.dumps(HQ)); c["review"] = REVIEW_CFG; c["slack"] = {"enabled": False}
        d.collect(c)
        assert j["state"] == "needs-review", j["state"]
        d.review(c)
        assert j["state"] == "ready-for-qa", j
        gj = json.loads((jd / "gate.json").read_text(encoding="utf-8"))
        assert gj["pass"] is True and gj["self_score"] == 9.2 and gj["self_loops"] == 5, gj
        st = json.loads((jd / "status.json").read_text(encoding="utf-8"))
        assert st["gate_pass"] is True and st["self_score"] == 9.2 and st["self_loops"] == 5, st


def test_template_example_and_headers_parse_correctly():
    """A2 acceptance: the A3 game-build example parses difficulty hard / review yes (was easy / no); all templates sane."""
    tdir = TUNE / "templates"
    expect = {"game-build": ("hard", True), "game-polish": ("hard", True), "game-packaging": ("hard", True),
              "coding": ("hard", True), "game-design": ("easy", False), "writing": ("easy", False),
              "research": ("easy", False), "review": ("easy", False)}
    for stem, (diff, rev) in expect.items():
        txt = (tdir / (stem + ".md")).read_text(encoding="utf-8")
        meta = D.parse_headers(txt)
        assert meta.get("kind") == stem, (stem, meta)
        d, r, _, _ = D.parse_brief(txt, D.DEFAULT_CFG)
        assert d == diff and r is rev, f"{stem}.md: expected {diff}/{rev}, got {d}/{r}"
    ex = (tdir / "examples" / "game-build-example.md").read_text(encoding="utf-8")
    meta = D.parse_headers(ex)
    assert meta.get("kind") == "game-build" and meta.get("difficulty") == "hard" and meta.get("review") == "yes", meta
    d, r, _, _ = D.parse_brief(ex, D.DEFAULT_CFG)
    assert d == "hard" and r is True, f"game-build-example.md still parses {d}/{r}"
    # template-lint passes on the templates folder
    lint = TUNE / "tools" / "template-lint.py"
    p = subprocess.run([sys.executable, str(lint), "--dir", str(tdir)], capture_output=True, text=True, timeout=60)
    assert p.returncode == 0, (p.stdout + p.stderr)[-1500:]


def test_gate_loop_scores_required():
    """Gate checks loop_scores is a non-empty numeric list (contract states it)."""
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp) / "job"; shutil.copytree(FIX / "gate_pass", d)
        dj = json.loads((d / "done.json").read_text(encoding="utf-8"))
        dj["loop_scores"] = []
        (d / "done.json").write_text(json.dumps(dj), encoding="utf-8")
        res = D.gate_check(d, REVIEW_CFG)
        assert res["pass"] is False and res["missing"] == ["loop_scores missing or not a non-empty list of numbers"], res
        dj["loop_scores"] = [6, "x", 9]
        (d / "done.json").write_text(json.dumps(dj), encoding="utf-8")
        assert D.gate_check(d, REVIEW_CFG)["pass"] is False


def test_gate_since_null_config_first_start_writes_wall_clock_and_persists():
    """A3: config gate_since null -> first start writes the ACTUAL start time (epoch now) and persists it;
    second start keeps the exact value; jobs queued before it are legacy, after it are not."""
    with patched_globals() as pg, tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        D.BASE = tmp; D.CFGF = tmp / "config.json"; D.STATEF = tmp / "dispatcher-state.json"
        D.CFGF.write_text(json.dumps({"gate_since": None, "devices": {"nuc": {"local": True}}}), encoding="utf-8")
        D.STATEF.write_text(json.dumps({"jobs": {}, "last_launch": {}}), encoding="utf-8")
        t0 = time.time()
        d1 = D.D()
        t1 = time.time()
        assert t0 - 2 <= d1.gate_since <= t1 + 2, (t0, d1.gate_since, t1)
        st1 = json.loads(D.STATEF.read_text(encoding="utf-8"))
        assert st1.get("gate_since") == d1.gate_since, st1
        # second start: same value, even if the config later carries a different number or null
        time.sleep(0.05)
        D.CFGF.write_text(json.dumps({"gate_since": 1797485499, "devices": {"nuc": {"local": True}}}), encoding="utf-8")
        d2 = D.D()
        assert d2.gate_since == d1.gate_since, "persisted gate_since overwritten on restart"
        assert D.is_legacy_job({"queued_at": d1.gate_since - 1}, d1.gate_since) is True
        assert D.is_legacy_job({"queued_at": d1.gate_since + 1}, d1.gate_since) is False
        # the shipped test config has gate_since null (live cutover is written by the merge start)
        conf = json.loads((DISP_DIR / "config.json").read_text(encoding="utf-8-sig"))
        assert conf.get("gate_since") is None, conf.get("gate_since")


def test_live_dispatcher_path_rewrite_tool():
    """A3: the generated live dispatcher.py gets live paths only and parses as Python (not imported)."""
    script = TUNE / "proposed-live" / "build-live-dispatcher.ps1"
    assert script.is_file(), script
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "dispatcher-live.py"
        p = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script),
                            "-Out", str(out)], capture_output=True, text=True, timeout=120)
        assert p.returncode == 0, p.stdout[-1200:] + p.stderr[-1200:]
        assert "SYNTAX OK" in p.stdout and "LIVE-MARKERS OK" in p.stdout, p.stdout
        txt = out.read_text(encoding="utf-8")
        assert 'BASE = Path(r"C:\\AI\\device-router")' in txt or 'BASE = Path(r"C:\\AI\\device-router")'.replace("\\\\", "\\") in txt
        assert 'BASE = Path(r"C:\\AI\\device-router")' in txt, "BASE not rewritten"
        assert 'SHARED = Path(r"C:\\AI\\shared\\jobs")' in txt, "SHARED not rewritten"
        assert 'JOBS_LOCAL = Path(r"C:\\AI\\jobs-local")' in txt, "JOBS_LOCAL not rewritten"
        assert 'WORKER = r"C:\\AI\\device-router\\worker.py"' in txt, "WORKER not rewritten"
        assert 'rbase = f"C:/AI/jobs-local/{key}"' in txt, "remote jobs-local path not rewritten"
        low = txt.lower()
        assert "jobs-tune" not in low and "hermes-tuning\\test-dispatcher" not in low and "hermes-tuning/test-dispatcher" not in low, "test paths leaked into live file"
        assert "def inject_completion_contract" in txt and "j[\"state\"] = \"needs-review\"" in txt


def test_review_no_missing_done_json_good_result_gets_proof_fix_loop_then_passes():
    """A1/A2 regression of the Lantern Drift defect: a review:no job whose result.md already scores 9.8/6 loops
    but wrote no done.json is NOT accepted; it gets a proof-only fix loop, the brief keeps the contract block, and
    the next attempt with done.json passes -> ready-for-qa."""
    D.slack = lambda *a, **k: None
    with patched_globals(), tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        D.SHARED = tmp / "shared"; D.SHARED.mkdir()
        D.DROPPED = tmp / "dropped"; D.JOBS_LOCAL = tmp / "jobs-local"
        D.PAUSED = tmp / "PAUSED"; D.BASE = tmp; D.LOG = tmp / "dispatcher.log"
        jid = "20261217-060003-game-nodone"; key = jid + "__a1"
        brief_txt = "title: tiny game\ndifficulty: hard\nreview: yes\nnotify: no\nkind: game-build\ngame: demo\n\n# body\n"
        j = D.make_job(jid, "brief", brief_txt, HQ)
        j.update({"state": "running", "device": "nuc", "key": key, "started": time.time() - 30,
                  "review_loops": 0, "history": [], "attempts": []})
        jd = D.SHARED / jid; jd.mkdir(parents=True)
        bt = D.inject_completion_contract(brief_txt, jid, "game-build")
        (jd / "brief.md").write_text(bt, encoding="utf-8")
        # attempt a1: good result.md, no done.json
        src = put_attempt_files(tmp, key, "game-build", 9.8, 6, True)
        (src / "done.json").unlink()
        d = make_collect_d(tmp); d.jobs[jid] = j
        d.reports["nuc"]["jobs"][key] = {"state": "done", "exit": 0}
        c = json.loads(json.dumps(HQ)); c["review"] = REVIEW_CFG; c["slack"] = {"enabled": False}
        d.collect(c)
        assert j["state"] == "needs-review", j["state"]
        d.review(c)
        assert j["state"] == "queued" and j["review_loops"] == 1, j
        assert j.get("gate_fix_mode") == "proof-only", j.get("gate_fix_mode")
        gj = json.loads((jd / "gate.json").read_text(encoding="utf-8"))
        assert gj["pass"] is False and gj["missing"] == ["done.json missing"], gj
        after = (jd / "brief.md").read_text(encoding="utf-8")
        assert D.CONTRACT_HEADING in after, "fix loop wiped the injected contract from brief.md"
        assert "Gate fix loop 1" in after and "do not rebuild" in after and "done.json missing" in after, after[-500:]
        # attempt a2: same result.md now with done.json + the game proof files -> gate passes
        src = put_attempt_files(tmp, key, "game-build", 9.8, 6, True)
        (src / "build").mkdir(); (src / "build" / "index.html").write_text("<!doctype html><canvas></canvas>", encoding="utf-8")
        (src / "qa").mkdir(); (src / "qa" / "selfreview.json").write_text('{"viewports": 5, "console_errors": 0}', encoding="utf-8")
        (src / "upload").mkdir(); (src / "upload" / "game.zip").write_bytes(b"PK\x05\x06" + b"\x00" * 18)
        dj = json.loads((src / "done.json").read_text(encoding="utf-8"))
        dj.update({"build_dir": "build", "upload_zip": "upload/game.zip",
                   "qa": {"selfreview_json": "qa/selfreview.json", "viewports_passed": 5, "console_errors": 0,
                          "ad_break_ok": True, "ad_fail_ok": True, "vision_checked": 5, "vision_fail": 0}})
        (src / "done.json").write_text(json.dumps(dj), encoding="utf-8")
        j.update({"state": "running", "device": "nuc", "started": time.time() - 20})
        d.reports["nuc"]["jobs"][key] = {"state": "done", "exit": 0}
        d.collect(c)
        assert j["state"] == "needs-review", j["state"]
        d.review(c)
        assert j["state"] == "ready-for-qa", j
        st = json.loads((jd / "status.json").read_text(encoding="utf-8"))
        assert st["gate_pass"] is True and st["self_score"] == 9.8 and st["self_loops"] == 6, st


TESTS = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]


def main():
    passed = failed = 0
    for fn in TESTS:
        try:
            fn()
            passed += 1
            print(f"ok   - {fn.__name__}")
        except Exception:
            failed += 1
            print(f"FAIL - {fn.__name__}")
            traceback.print_exc()
    print(f"\n{passed}/{passed + failed} tests passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
