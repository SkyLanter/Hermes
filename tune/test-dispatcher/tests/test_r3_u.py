#!/usr/bin/env python
"""R3-U tests (round-3 unreal detection follow-up: Astra blocking + Opus notes).

R3-U 1 (Astra blocking): is_unreal_job parses `kind:` from embedded brief/text headers too; any Unreal kind
    (unreal, unreal-cpp, unreal-blueprint, unreal-* ...) is definitive evidence beating `unreal: no` (WARNING kept);
    the marker regex recognises unreal-cpp style kinds. Child {easy, unreal False, brief "kind: unreal-cpp\\n
    unreal: no\\nFix the menu."} detects True and routes NUC -> Scar (never Acer-first) through detection, schedule
    and launch.
R3-U 2 (Opus): spellings unreal-engine/unreal_engine/UnrealEngine, UE4Editor/UE5Editor, "unreal project/game/level/
    editor", .uasset, .umap; 'unreal results this week' stays False.
R3-U 3: make_job includes the resolved title (incl. file stem) in detection (no misleading explicit unreal: False
    ignored warning); flag words on/off/disabled etc. accepted, unknown header value -> WARNING with the actual value.
R3-U 4: parent given as a job id string is looked up in dispatcher state; parent=True inherits. Queued jobs carried
    over from an older state (no unreal field) are re-detected from their brief files at startup.
R3-U 5: _gate_num rejects NaN/Infinity; contract done.json example has loop_scores length == loops.

Plain python, no test framework, no dispatcher loop, no live paths (fake clock, fake reports, temp dirs).
Run:
  C:\\\\Users\\\\skyla\\\\AppData\\\\Local\\\\Programs\\\\Python\\\\Python314\\\\python.exe C:\\\\AI\\\\shared\\\\hermes-tuning\\\\repo\\\\tune\\\\test-dispatcher\\\\tests\\\\test_r3_u.py
"""
import json
import os
import re
import sys
import tempfile
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
DISP_DIR = HERE.parent
sys.path.insert(0, str(DISP_DIR))
import dispatcher as D  # noqa: E402

LOGS = []
D.log = lambda m: LOGS.append(str(m))
TMP = Path(tempfile.mkdtemp(prefix="r3utest-"))
NOHEALTH = {"all_limited": False, "unknown": False, "providers": {}, "detail": "stub"}
NOW = 2000.0


# ---- fixtures ---------------------------------------------------------------------------------------------------
def make_cfg(devices=None, **over):
    c = json.loads(json.dumps(D.DEFAULT_CFG))
    c["devices"] = devices or {
        "nuc": {"local": True, "ram_gate_pct": 80, "max_jobs": 2, "ram_gb": 16},
        "scar": {"ssh": "scar", "ram_gate_pct": 85, "ram_gb": 16},
        "acer": {"ssh": "acer", "ram_gate_pct": 85, "ram_gb": 16},
    }
    c["primary"] = "nuc"
    c["settle_s"] = 20
    c["provider_health_enabled"] = False
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(c.get(k), dict):
            c[k].update(v)
        else:
            c[k] = v
    return c


def st(ram=50, ram_gb=16, online=True, worker_alive=True, running=0, pending_pct=0.0, disabled=False):
    return {"online": online, "worker_alive": worker_alive, "ram": ram, "ram_gb": ram_gb, "disabled": disabled,
            "running": running, "pending_pct": pending_pct, "last_launch": 0.0}


def states3(nuc=None, scar=None, acer=None):
    return {"nuc": nuc or st(50), "scar": scar or st(50), "acer": acer or st(50)}


def job(jid, typ="build", prio="normal", difficulty="easy", kind="", unreal=None, queued_at=1.0, **extra):
    j = {"id": jid, "title": jid, "difficulty": difficulty, "review": False, "notify": False, "state": "queued",
         "attempt": 0, "counted_attempts": 0, "retries": 0, "review_loops": 0, "stage": "", "queued_at": queued_at,
         "game": "", "kind": kind, "game_header": "", "is_build": False, "type": typ, "priority": prio,
         "urgent": False, "history": [], "attempts": []}
    if unreal is not None:
        j["unreal"] = unreal
    j.update(extra)
    return j


def brief(title, extra_headers="", body="# Body\nwork\n", difficulty="easy"):
    return f"title: {title}\ndifficulty: {difficulty}\nreview: no\nnotify: no\n{extra_headers}\n{body}"


def make_d(jobs, reports=None, real_launch=False):
    d = object.__new__(D.D)
    d.jobs = {j["id"]: j for j in jobs}
    d.last_launch = {}
    d.reports = dict(reports or {})
    d.down_since = {}
    d.last_status_post = 0
    d.gate_since = 0.0
    d.jstatus = lambda j: None
    d.save = lambda: None
    d._launched = []
    if not real_launch:
        def fake_launch(c, j, name):
            j.pop("_route_res", None)
            j["state"] = "running"
            j["device"] = name
            j["key"] = j["id"] + "__a1"
            j["counted_attempts"] = int(j.get("counted_attempts", 0)) + 1
            j["started"] = time.time()
            d._launched.append(j["id"])
            return True
        d.launch = fake_launch
    return d


class fake_time:
    def __init__(self, t):
        self.t = float(t)

    def __enter__(self):
        self.orig = time.time
        time.time = lambda: self.t
        return self

    def __exit__(self, *a):
        time.time = self.orig


# ---- R3-U 1 (BLOCKING, Astra): embedded kind header + unreal-* kind marker --------------------------------------
def test_r3_u1_astra_child_embedded_kind_header_detects_and_routes():
    child = {"id": "p__c1", "title": "child", "difficulty": "easy", "unreal": False,
             "brief": "kind: unreal-cpp\nunreal: no\nFix the menu."}
    LOGS.clear()
    assert D.is_unreal_job(child) is True, LOGS
    assert any("WARNING" in m and "unreal-cpp" in m for m in LOGS), LOGS
    # detect_unreal also sees kind: unreal-cpp in the text / marker regex recognises unreal-* kinds
    LOGS.clear()
    on, why = D.detect_unreal("kind: unreal-cpp\nunreal: no\nFix the menu.", "coding")
    assert on is True and any("WARNING" in m for m in LOGS), (on, why, LOGS)
    for txt in ("kind: unreal-blueprint\nFix it", "kind: unreal-cooking\nFix it", "use the unreal-cpp toolchain",
                "kind: unreal-game\nCook it"):
        assert D.is_unreal_job({"id": "k", "title": "x", "brief": "unreal: no\n" + txt}) is True, txt
        assert D.is_unreal_job({"id": "k2", "title": "x", "brief": "kind: coding\n" + txt}) is True, txt
    # a plain child with embedded kind: coding and no markers stays non-Unreal
    assert D.is_unreal_job({"id": "k3", "title": "x", "brief": "kind: coding\nunreal: no\nFix the menu."}) is False
    # through detection -> schedule -> launch: NUC full -> Scar, never Acer-first
    c = make_cfg()
    ch = job("p__c1r", difficulty="easy", kind="coding", unreal=False, title="child",
             brief="kind: unreal-cpp\nunreal: no\nFix the menu.")
    assert D.is_unreal_job(ch) is True
    assert D.route_order(c, ch) == ["nuc", "scar", "acer"]
    r = D.route(c, ch, states3(nuc=st(76), scar=st(50), acer=st(50)), NOW, health=NOHEALTH)
    assert r["device"] == "scar" and "unreal=yes" in r["line"], r
    # schedule picks Scar while NUC is over gate and Scar is free
    ch2 = job("p__c1s", difficulty="easy", kind="coding", unreal=False, title="child",
              brief="kind: unreal-cpp\nunreal: no\nFix the menu.")
    LOGS.clear()
    d = make_d([ch2], reports={"nuc": st(76), "scar": st(50), "acer": st(50)})
    with fake_time(NOW):
        launched = d.schedule(c)
    assert launched == [ch2] and ch2["device"] == "scar" and ch2["state"] == "running", (ch2, LOGS)
    assert any("p__c1s" in m and "unreal-cpp" in m for m in LOGS), LOGS  # detected as Unreal by the router
    # launch guard: Acer refused while NUC is eligible; allowed only as last resort (NUC over gate, Scar offline)
    tmp_shared = TMP / "shared_launch_r3u1"
    tmp_shared.mkdir(exist_ok=True)
    orig = (D.push_brief, D.slack, D.SHARED, D.PAUSED)
    D.push_brief = lambda *a, **k: True
    D.slack = lambda *a, **k: None
    D.SHARED, D.PAUSED = tmp_shared, tmp_shared / "PAUSED"
    try:
        j1 = job("p__c1l", difficulty="easy", kind="coding", unreal=False, title="child",
                 brief="kind: unreal-cpp\nunreal: no\nFix the menu.")
        d1 = make_d([j1], reports={"nuc": st(50), "scar": st(50), "acer": st(50)}, real_launch=True)
        LOGS.clear()
        with fake_time(NOW):
            ok = d1.launch(c, j1, "acer")
        assert ok is False and j1["state"] == "queued", j1
        assert any("ROUTE-FORBIDDEN" in m and "unreal easy" in m for m in LOGS), LOGS
        j2 = job("p__c1m", difficulty="easy", kind="coding", unreal=False, title="child",
                 brief="kind: unreal-cpp\nunreal: no\nFix the menu.")
        d2 = make_d([j2], reports={"nuc": st(76), "acer": st(50)}, real_launch=True)
        LOGS.clear()
        with fake_time(NOW):
            ok2 = d2.launch(c, j2, "acer")
        assert ok2 is True and j2["state"] == "running" and j2["device"] == "acer", (j2, LOGS)
        assert any("ROUTE p__c1m" in m and "unreal=yes" in m for m in LOGS), LOGS
    finally:
        D.push_brief, D.slack, D.SHARED, D.PAUSED = orig


# ---- R3-U 2 (Opus): extra spellings ----------------------------------------------------------------------------
def test_r3_u2_extra_unreal_spellings():
    positives = [
        "work in the unreal-engine repo",
        "fix-unreal-engine-menu",
        "repackage the unreal-engine-sounding docs (hyphenated unreal-engine accepted)",
        "bump unreal_engine to the new version",
        "open UnrealEngine and rebuild the project",
        "UE4Editor crashed on launch",
        "UE5Editor is slow to open",
        "fix the unreal project settings",
        "polish the unreal game hud",
        "open the unreal level map",
        "the unreal editor hangs on startup",
        "import Hero.uasset into the project",
        "edit MainMenu.umap in the editor",
        "open the .uasset file",
        "check the .umap file",
    ]
    for txt in positives:
        on, why = D.detect_unreal(f"title: x\ndifficulty: easy\n\n# Body\n{txt}\n", "coding")
        assert on is True, (txt, why)
        assert D.is_unreal_job({"id": "s", "title": "x", "brief": txt}) is True, txt
    negatives = [
        "unreal results this week",
        "unreal results this week are great",
        "that feels unreal, great work",
        "an unreal deal for the app",
        "UnrealBlueprint is one joined word",
        "myUnrealEngineWidget variable name",
        "MyGame.umapx",
        "Hero.uassetx",
    ]
    for txt in negatives:
        on, why = D.detect_unreal(f"title: x\ndifficulty: easy\n\n# Body\n{txt}\n", "coding")
        assert on is False, (txt, why)
        assert D.is_unreal_job({"id": "n", "title": txt}) is False, txt


# ---- R3-U 3: make_job resolved title/stem + flag words & unknown-header warnings --------------------------------
def test_r3_u3_make_job_resolved_title_and_stem_in_detection():
    c = make_cfg()
    body = "difficulty: easy\nreview: no\nnotify: no\nkind: coding\n\n# Task\nFix the menu.\n"
    LOGS.clear()
    j = D.make_job("u3a", "fix-unreal-engine-menu", body, c)
    assert j["unreal"] is True and j["title"] == "fix-unreal-engine-menu", j
    assert any("unreal-engine" in m for m in [j.get("unreal_marker", "")]), j.get("unreal_marker")
    assert not any("False ignored" in m for m in LOGS), LOGS
    # explicit unreal: no + stem evidence -> contradiction warning prints the real header value, not False
    LOGS.clear()
    j2 = D.make_job("u3b", "fix-unreal-engine-menu", body.replace("kind: coding", "kind: coding\nunreal: no"), c)
    assert j2["unreal"] is True, j2
    assert any("WARNING" in m and "unreal: no" in m for m in LOGS), LOGS
    assert not any("False ignored" in m or "None" in m for m in LOGS if "WARNING" in m), LOGS
    # title header marker counts too
    ttext = "title: Unreal Engine menu fix\ndifficulty: easy\nreview: no\nnotify: no\n\n# Task\nFix it.\n"
    LOGS.clear()
    j3 = D.make_job("u3c", "plain-stem", ttext, c)
    assert j3["unreal"] is True and not any("WARNING" in m for m in LOGS), (j3, LOGS)
    # .uproject in stem
    LOGS.clear()
    j4 = D.make_job("u3d", "update-MyGame.uproject", body, c)
    assert j4["unreal"] is True and not any("WARNING" in m for m in LOGS), (j4, LOGS)
    # plain stem + plain body with unreal: no stays non-Unreal
    LOGS.clear()
    j5 = D.make_job("u3e", "fix-menu", body.replace("kind: coding", "kind: coding\nunreal: no"), c)
    assert j5["unreal"] is False and not any("WARNING" in m for m in LOGS), (j5, LOGS)
    # resulting job routes NUC -> Scar, never Acer-first
    assert D.route_order(c, j) == ["nuc", "scar", "acer"]
    r = D.route(c, j, states3(nuc=st(76), scar=st(50), acer=st(50)), NOW, health=NOHEALTH)
    assert r["device"] == "scar", r


def test_r3_u3_flag_words_and_unknown_header_warning():
    for val in ("on", "ON", "enabled", "Yes", "yes (UE project)", "true (UE)"):
        LOGS.clear()
        on, why = D.detect_unreal(f"unreal: {val}\ntitle: t\nbody", "coding")
        assert on is True and not any("WARNING" in m for m in LOGS), (val, why, LOGS)
        assert D.is_unreal_job({"id": "f", "unreal": val}) is True, val
    for val in ("off", "OFF", "disabled", "no (plain)", "0"):
        LOGS.clear()
        on, why = D.detect_unreal(f"unreal: {val}\ntitle: t\nbody", "coding")
        assert on is False and not any("WARNING" in m for m in LOGS), (val, why, LOGS)
        assert D.is_unreal_job({"id": "f", "unreal": val}) is False, val
    # unknown value: WARNING prints the actual value (not None) and falls back to evidence
    for val in ("maybe", "sometimes", "UE project"):
        LOGS.clear()
        on, why = D.detect_unreal(f"unreal: {val}\ntitle: t\nplain work", "coding")
        assert on is False, (val, why)
        assert any("WARNING" in m and val in m for m in LOGS), (val, LOGS)
        LOGS.clear()
        assert D.is_unreal_job({"id": "f", "unreal": val}) is False
        assert any("WARNING" in m and val in m for m in LOGS), (val, LOGS)
    LOGS.clear()
    on, why = D.detect_unreal("unreal: maybe\nOpen MyGame.uproject now", "coding")
    assert on is True and any("WARNING" in m and "maybe" in m for m in LOGS), (on, why, LOGS)
    # embedded header unknown in a child dict -> WARNING with the actual value
    LOGS.clear()
    ch = {"id": "c6", "title": "child", "brief": "unreal: sometimes\nFix the menu."}
    assert D.is_unreal_job(ch) is False
    assert any("WARNING" in m and "sometimes" in m for m in LOGS), LOGS
    # embedded unreal: no + evidence with NO top-level unreal flag -> warning prints "no", never None
    LOGS.clear()
    ch3 = {"id": "c8", "title": "child", "brief": "unreal: no\nOpen MyGame.uproject."}
    assert D.is_unreal_job(ch3) is True
    msgs = [m for m in LOGS if "WARNING" in m]
    assert msgs and all("None" not in m for m in msgs) and any("unreal: no" in m for m in msgs), msgs
    # top-level False + embedded no -> prints a real value, never None
    LOGS.clear()
    ch2 = {"id": "c7", "title": "child", "unreal": False, "brief": "unreal: no\nOpen MyGame.uproject."}
    assert D.is_unreal_job(ch2) is True
    msgs = [m for m in LOGS if "WARNING" in m]
    assert msgs and all("None" not in m for m in msgs), msgs


# ---- R3-U 4: parent job-id lookup / parent=True inherits + carried-over queue backfill -------------------------
def test_r3_u4_parent_job_id_lookup_and_true():
    c = make_cfg()
    tmp = TMP / "r3u4_parent"
    tmp.mkdir(exist_ok=True)
    stf = tmp / "state.json"
    stf.write_text(json.dumps({"jobs": {
        "up1": {"id": "up1", "title": "up", "state": "running", "kind": "unreal-cpp", "difficulty": "hard"},
        "plain1": {"id": "plain1", "title": "plain", "state": "running", "kind": "coding", "difficulty": "easy",
                   "unreal": False},
    }, "last_launch": {}}), encoding="utf-8")
    saved = (D.STATEF, D._STATE_JOBS)
    try:
        D.STATEF = stf
        D._STATE_JOBS = None
        child = {"id": "c1", "title": "child", "difficulty": "easy", "kind": "coding", "unreal": False}
        assert D.is_unreal_job(child, parent="up1") is True
        assert D.is_unreal_job(child, parent="plain1") is False
        assert D.is_unreal_job(child, parent="missing-id") is False
        assert D.is_unreal_job(dict(child, parent="up1")) is True
        assert D.is_unreal_job(child, parent=True) is True
        assert D.is_unreal_job(child, parent=False) is False
        b = "difficulty: easy\nreview: no\nnotify: no\nkind: coding\nunreal: no\n\n# Task\nFix the menu.\n"
        mj = D.make_job("c2", "menu", b, c, parent="up1")
        assert mj["unreal"] is True and "inherited" in mj["unreal_marker"], mj
        mj2 = D.make_job("c3", "menu", b, c, parent=True)
        assert mj2["unreal"] is True, mj2
        mj3 = D.make_job("c4", "menu", b, c, parent="up1")
        assert D.route_order(c, mj3) == ["nuc", "scar", "acer"]
        r = D.route(c, mj3, states3(nuc=st(76), scar=st(50), acer=st(50)), NOW, health=NOHEALTH)
        assert r["device"] == "scar", r
        # in-memory live jobs map fallback when the state file lacks the id
        D.STATEF = tmp / "empty.json"
        D._STATE_JOBS = {"up1": {"id": "up1", "title": "up", "kind": "unreal-cpp"}}
        assert D.is_unreal_job(child, parent="up1") is True
    finally:
        D.STATEF, D._STATE_JOBS = saved


def test_r3_u4_backfill_carried_over_queue_jobs():
    tmp = TMP / "r3u4_backfill"
    tmp.mkdir(exist_ok=True)
    shared = tmp / "shared"
    local = tmp / "local"

    def mk(root, jid, text):
        d = root / jid
        d.mkdir(parents=True, exist_ok=True)
        (d / "brief.md").write_text(text, encoding="utf-8")

    mk(shared, "old1", "title: Old project\nkind: coding\nunreal: no\n\n# Task\nOpen MyGame.uproject and fix the menu.\n")
    mk(shared, "old2", "title: Plain docs\nkind: coding\nunreal: no\n\n# Task\nWrite the changelog.\n")
    mk(local, "old3", "kind: unreal-cpp\nunreal: no\n\n# Task\nFix the menu.\n")
    stf = tmp / "state.json"
    state = {"jobs": {
        "old1": {"id": "old1", "title": "Old project", "state": "queued", "difficulty": "easy", "kind": "coding",
                 "queued_at": 1.0},
        "old2": {"id": "old2", "title": "Plain docs", "state": "queued", "difficulty": "easy", "kind": "coding",
                 "queued_at": 1.0},
        "old3": {"id": "old3", "title": "old3", "state": "queued", "difficulty": "easy", "kind": "", "queued_at": 1.0},
        "old4": {"id": "old4", "title": "Unreal level work", "state": "queued", "difficulty": "easy", "kind": "coding",
                 "queued_at": 1.0},
        "run1": {"id": "run1", "title": "Open MyGame.uproject", "state": "running", "difficulty": "easy",
                 "kind": "coding"},
        "new1": {"id": "new1", "title": "Open MyGame.uproject", "state": "queued", "difficulty": "easy", "kind": "coding",
                 "unreal": False, "unreal_marker": "x"},
    }, "last_launch": {}, "gate_since": 1.0}
    stf.write_text(json.dumps(state), encoding="utf-8")
    saved = (D.STATEF, D.SHARED, D.JOBS_LOCAL, D._STATE_JOBS)
    try:
        D.STATEF, D.SHARED, D.JOBS_LOCAL = stf, shared, local
        D._STATE_JOBS = None
        LOGS.clear()
        d = D.D()
        assert d.jobs["old1"]["unreal"] is True and "uproject" in d.jobs["old1"]["unreal_marker"], d.jobs["old1"]
        assert d.jobs["old2"]["unreal"] is False, d.jobs["old2"]
        assert d.jobs["old3"]["unreal"] is True and "unreal-cpp" in d.jobs["old3"]["unreal_marker"], d.jobs["old3"]
        assert d.jobs["old4"]["unreal"] is True, d.jobs["old4"]  # no brief file -> title "Unreal level work"
        assert "unreal" not in d.jobs["run1"], "running job must not be backfilled"
        assert d.jobs["new1"]["unreal"] is False and d.jobs["new1"]["unreal_marker"] == "x", "existing field kept"
        assert any("UNREAL-BACKFILL old1" in m for m in LOGS), LOGS
        st2 = json.loads(stf.read_text(encoding="utf-8"))
        assert st2["jobs"]["old1"]["unreal"] is True and st2["jobs"]["old3"]["unreal"] is True, st2["jobs"]["old1"]
        c = make_cfg()
        assert D.route_order(c, d.jobs["old3"]) == ["nuc", "scar", "acer"]
        r = D.route(c, d.jobs["old3"], states3(nuc=st(76), scar=st(50), acer=st(50)), NOW, health=NOHEALTH)
        assert r["device"] == "scar", r
    finally:
        D.STATEF, D.SHARED, D.JOBS_LOCAL, D._STATE_JOBS = saved


# ---- R3-U 5: gate number parsing NaN/Infinity + contract example loop_scores length == loops --------------------
def test_r3_u5_gate_num_rejects_nan_inf_and_contract_example():
    for bad in (float("nan"), float("inf"), float("-inf")):
        assert D._gate_num(bad) is None, bad
    assert D._gate_num(True) is None and D._gate_num(False) is None
    assert D._gate_num("9") is None and D._gate_num(None) is None
    assert D._gate_num(9) == 9.0 and D._gate_num(8.5) == 8.5 and D._gate_num(0) == 0.0
    tmp = TMP / "r3u5_gate"
    tmp.mkdir(exist_ok=True)
    (tmp / "result.md").write_text("done\n\nSelf-score: 9/10\nCompleted 5 loops\n", encoding="utf-8")
    base = {"schema": "hermes-done/1", "status": "complete", "kind": "coding", "result_md": "result.md",
            "self_score": 9.0, "loops": 5, "loop_scores": [6.0, 7.0, 8.0, 8.5, 9.0], "ledger_ok": True,
            "processes_stopped": True, "files": ["result.md"], "commits": [], "open_items": []}
    (tmp / "done.json").write_text(json.dumps(base), encoding="utf-8")
    ok = D.gate_check(tmp, {"pass_score": 9, "min_loops": 5})
    assert ok["pass"] is True, ok
    raw = json.dumps(base)
    variants = [
        ('"self_score": 9.0', '"self_score": NaN', "self_score missing"),
        ('"self_score": 9.0', '"self_score": Infinity', "self_score missing"),
        ('"loops": 5', '"loops": Infinity', "loops missing"),
        ('"loops": 5', '"loops": NaN', "loops missing"),
        ('"loop_scores": [6.0, 7.0, 8.0, 8.5, 9.0]', '"loop_scores": [6.0, 7.0, 8.0, 8.5, NaN]', "loop_scores"),
        ('"loop_scores": [6.0, 7.0, 8.0, 8.5, 9.0]', '"loop_scores": [6.0, 7.0, 8.0, 8.5, Infinity]', "loop_scores"),
    ]
    for old, new, want in variants:
        (tmp / "done.json").write_text(raw.replace(old, new), encoding="utf-8")
        res = D.gate_check(tmp, {"pass_score": 9, "min_loops": 5})
        assert res["pass"] is False, (new, res)
        assert any(want in m for m in res["missing"]), (new, res["missing"])
    # contract example: loop_scores length == loops (and scores non-decreasing)
    ctext = D.completion_contract("j1", "coding")
    assert "at least `loops` numbers" in ctext
    m = re.search(r"```json\s*(\{.*?\})\s*```", ctext, re.S)
    assert m, "contract JSON example not found"
    ex = json.loads(m.group(1))
    assert ex["loops"] == len(ex["loop_scores"]) and ex["loops"] >= 5, (ex["loops"], ex["loop_scores"])
    assert ex["loop_scores"] == sorted(ex["loop_scores"]), ex["loop_scores"]


TESTS = [
    test_r3_u1_astra_child_embedded_kind_header_detects_and_routes,
    test_r3_u2_extra_unreal_spellings,
    test_r3_u3_make_job_resolved_title_and_stem_in_detection,
    test_r3_u3_flag_words_and_unknown_header_warning,
    test_r3_u4_parent_job_id_lookup_and_true,
    test_r3_u4_backfill_carried_over_queue_jobs,
    test_r3_u5_gate_num_rejects_nan_inf_and_contract_example,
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
