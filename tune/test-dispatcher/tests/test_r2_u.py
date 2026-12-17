#!/usr/bin/env python
"""R2-U tests (review round 2 rework, ITEM U): Unreal detection fixes, U-1/U-2/U-3 + loop_scores gate rule.

U-1 detect_unreal: "unreal engine", "unreal editor", "unreal 4/5", "ue4", "ue5" in ANY case (word boundaries),
    .uproject/.uplugin, Unreal C++; bare "unreal" prose ("unreal results", "unreal deal") stays excluded.
U-2 an explicit "unreal: no"/false flag never overrides definitive markers (.uproject, "Unreal Engine", UE5, kind
    unreal...): the job is Unreal and a WARNING is logged - tested at intake, child job and launch.
U-3 a child of an Unreal parent inherits unreal: true: is_unreal_job(job, parent=None) / make_job(..., parent=...).
Gate: loop_scores needs at least `loops` entries (and loops >= min_loops).

Plain python, no test framework, no dispatcher loop, no live paths (fake clock, fake reports, temp dirs).
Run:
  C:\\Users\\skyla\\AppData\\Local\\Programs\\Python\\Python314\\python.exe C:\\AI\\shared\\hermes-tuning\\repo\\tune\\test-dispatcher\\tests\\test_r2_u.py
"""
import json
import os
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
TMP = Path(tempfile.mkdtemp(prefix="r2utest-"))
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


# ---- U-1: case-insensitive engine names, bare "unreal" still excluded ------------------------------------------
def test_u1_case_insensitive_engine_names_trigger():
    positives = [
        "fix the menu in my unreal engine project",
        "fix the unreal engine material graph",
        "UNREAL ENGINE 5 upgrade",
        "open the unreal editor and fix the lights",
        "Unreal Editor crashes on startup",
        "migrate to unreal 4",
        "build it for unreal 5",
        "Unreal 5.4 upgrade notes",
        "UNREAL 5 build",
        "target ue4 desktop",
        "open the ue5 project",
        "UE5 desktop build",
        "UE 5.4 desktop build",
        "UE-4 packaging step",
        "Open MyGame.UProject and add the module.",
        "open mygame.uproject",
        "edit Plugin.UPLUGIN settings",
        "enable the MyPlugin.uplugin file",
        "add a .uplugin entry",
        "fix the unreal c++ actor class",
        "Fix the Unreal C++ actor class.",
        "update unreal blueprints",
    ]
    for txt in positives:
        on, why = D.detect_unreal(f"title: x\ndifficulty: easy\n\n# Body\n{txt}\n", "coding")
        assert on is True, (txt, why)
        assert D.is_unreal_job({"id": "c", "title": "child", "brief": txt, "kind": "coding"}) is True, txt
    # through make_job/intake as well (brief with only lowercase "unreal engine" body)
    c = make_cfg()
    j = D.make_job("u1", "u1", brief("fix the menu in my unreal engine project", "kind: coding\n"), c)
    assert j["unreal"] is True and "unreal-engine" in j["unreal_marker"], j
    j2 = D.make_job("u1b", "u1b", brief("tooling", "kind: coding\n", "# Task\nOpen Game.uplugin and check it.\n"), c)
    assert j2["unreal"] is True and "uplugin" in j2["unreal_marker"], j2


def test_u1_bare_unreal_and_word_boundaries_do_not_trigger():
    negatives = [
        "the unreal deal of the year",
        "an unreal deal for the app",
        "unreal results after the refactor",
        "that feels unreal, great work",
        "The level should feel unreal in the best way; an unreal atmosphere sells the game.",
        # R3-U 2: "repackage the unreal-engine-sounding docs" is now accepted (hyphenated unreal-engine spelling;
        # false positive = Scar before Acer, acceptable per round-3 brief)
        "Use UE alone as a variable name; the package manager is npm.",
        "UE cook settings are weird",
        "package the UE demo",
        "notauproject file",
        "MyGame.uprojectx",
        "Plugin.upluginx",
        "cook the meal for the unreal deal",
        "package for an unreal price",
        "UE50",
        "queue5 is a variable name",        # ue5 inside a word, not a token
        "blue4 value",                      # not ue4
        "exunreal engine fan",              # word boundary before unreal broken? no: "exunreal" has no boundary
        "unrealed editing of plain text",
    ]
    for txt in negatives:
        on, why = D.detect_unreal(f"title: x\ndifficulty: easy\n\n# Body\n{txt}\n", "coding")
        assert on is False, (txt, why)
    # explicit header no without any definitive evidence is still respected
    assert D.detect_unreal("unreal: no\nfix the layout, unreal results expected\n", "coding")[0] is False


# ---- U-2: negative flag never overrides definitive markers -----------------------------------------------------
def test_u2_detect_negative_flag_vs_definitive_markers():
    for val in ("no", "false", "0", "n", "NO", "False"):
        for body in ("Open MyGame.uproject and add the module.",
                     "Build this in Unreal Engine 5.",
                     "Target UE5 desktop build.",
                     "the unreal engine material graph is broken",
                     "enable Plugin.uplugin"):
            LOGS.clear()
            on, why = D.detect_unreal(f"unreal: {val}\ntitle: t\n\n# Body\n{body}\n", "coding")
            assert on is True, (val, body, why)
            assert any("WARNING" in m and "unreal:" in m for m in LOGS), (val, body, LOGS)
        # and a negative flag without evidence is still NOT Unreal, no warning
        LOGS.clear()
        on, why = D.detect_unreal(f"unreal: {val}\ntitle: t\n\n# Body\nwrite the docs and tests\n", "coding")
        assert on is False and not any("WARNING" in m for m in LOGS), (val, why, LOGS)


def test_u2_detect_explicit_header_arg_and_bare_uproject():
    # explicit header= argument (not only a header line in text): "no" never hides a definitive marker
    for hv in ("no", "false", "0"):
        LOGS.clear()
        on, why = D.detect_unreal("Open MyGame.uproject now", "coding", hv)
        assert on is True and any("WARNING" in m for m in LOGS), (hv, why, LOGS)
    on, why = D.detect_unreal("open the .uproject file", "coding")
    assert on is True and "uproject" in why, why
    LOGS.clear()
    child = {"id": "cx", "kind": "coding", "unreal": False, "brief": "We use Unreal Engine for this title."}
    assert D.is_unreal_job(child) is True and any("WARNING" in m for m in LOGS), LOGS


def test_u2_negative_flag_at_intake():
    c = make_cfg()
    qdir = TMP / "queue_u2"
    shared = TMP / "shared_u2"
    qdir.mkdir(parents=True, exist_ok=True)
    shared.mkdir(parents=True, exist_ok=True)
    txt = brief("menu fix", "kind: coding\nunreal: no\n",
                "# Task\nfix the menu in my unreal engine project (.uproject is MyGame.uproject)\n")
    f = qdir / "neg-brief.md"
    f.write_text(txt, encoding="utf-8")
    old = time.time() - 30
    os.utime(f, (old, old))
    orig = (D.QUEUE, D.SHARED, D.PAUSED, D.DROPPED)
    D.QUEUE, D.SHARED, D.PAUSED, D.DROPPED = qdir, shared, shared / "PAUSED", shared / "dropped"
    d = make_d([])
    d.jobs = {}
    LOGS.clear()
    try:
        d.intake(c)
    finally:
        D.QUEUE, D.SHARED, D.PAUSED, D.DROPPED = orig
    js = list(d.jobs.values())
    assert len(js) == 1, js
    assert js[0]["unreal"] is True, js[0]
    assert any("WARNING" in m and "unreal: no" in m for m in LOGS), LOGS
    # easy job with negative header + definitive marker: NUC full -> Scar (never Acer-first overflow)
    r = D.route(c, js[0], states3(nuc=st(76), scar=st(50), acer=st(50)), NOW, health=NOHEALTH)
    assert r["device"] == "scar" and "unreal=yes" in r["line"], r
    # a negative header with no marker stays non-Unreal and uses ordinary overflow (Acer before Scar for easy)
    jn = D.make_job("n1", "n1", brief("plain work", "kind: coding\nunreal: no\n", "# Task\nwrite docs\n"), c)
    assert jn["unreal"] is False, jn
    rn = D.route(c, jn, states3(nuc=st(76), scar=st(50), acer=st(50)), NOW, health=NOHEALTH)
    assert rn["device"] == "acer" and "unreal=yes" not in rn["line"], rn


def test_u2_negative_flag_in_child_job():
    c = make_cfg()
    # child with explicit unreal: false but a definitive marker is still Unreal + WARNING
    LOGS.clear()
    child = job("p__c1", difficulty="easy", kind="coding", unreal=False, title="child step",
                brief="Open MyGame.uproject and add the module.")
    assert D.is_unreal_job(child) is True
    assert any("WARNING" in m for m in LOGS), LOGS
    r = D.route(c, child, states3(nuc=st(70), scar=st(50), acer=st(50)), NOW, health=NOHEALTH)
    assert r["device"] == "scar" and "unreal=yes" in r["line"], r
    # child with unreal: "no" string + lowercase "unreal engine" title
    LOGS.clear()
    child2 = {"id": "p__c2", "title": "fix the unreal engine menu", "kind": "coding", "unreal": "no"}
    assert D.is_unreal_job(child2) is True and any("WARNING" in m for m in LOGS), LOGS
    # child of an Unreal parent: inherits unreal: true (U-3) and a negative flag cannot cancel the inheritance
    parent = job("p", difficulty="hard", unreal=True)
    LOGS.clear()
    child3 = job("p__c3", difficulty="easy", kind="coding", unreal=False, title="plain child step")
    assert D.is_unreal_job(child3, parent=parent) is True
    assert any("WARNING" in m for m in LOGS), LOGS
    # make_job(..., parent=parent) inherits too
    child4 = D.make_job("p__c4", "p__c4", brief("plain child", "kind: coding\n", "# Task\npack the zip\n"), c, parent=parent)
    assert child4["unreal"] is True and "parent" in child4["unreal_marker"], child4
    r4 = D.route(c, child4, states3(nuc=st(76), scar=st(50), acer=st(50)), NOW, health=NOHEALTH)
    assert r4["device"] == "scar" and "unreal=yes" in r4["line"], r4


def test_u2_negative_flag_at_launch():
    c = make_cfg()
    tmp_shared = TMP / "shared_launch_u2"
    tmp_shared.mkdir(exist_ok=True)
    orig = (D.push_brief, D.slack, D.SHARED, D.PAUSED)
    D.push_brief = lambda *a, **k: True
    D.slack = lambda *a, **k: None
    D.SHARED, D.PAUSED = tmp_shared, tmp_shared / "PAUSED"
    try:
        # easy job flagged unreal:false but titled with lowercase "unreal engine": launch on Acer while NUC eligible refused
        j1 = job("x1", difficulty="easy", kind="coding", unreal=False, title="fix the unreal engine menu")
        d = make_d([j1], reports={"nuc": st(50), "scar": st(50), "acer": st(50)}, real_launch=True)
        LOGS.clear()
        with fake_time(NOW):
            ok = d.launch(c, j1, "acer")
        assert ok is False and j1["state"] == "queued", j1
        assert any("ROUTE-FORBIDDEN" in m and "unreal easy" in m for m in LOGS), LOGS
        assert any("WARNING" in m for m in LOGS), LOGS
        # hard job flagged unreal:false with .uproject in its brief: never on Acer
        j2 = job("x2", difficulty="hard", kind="coding", unreal=False, title="build step",
                 brief="Open MyGame.uproject and package it.")
        d2 = make_d([j2], reports={"nuc": st(70), "scar": st(50), "acer": st(50)}, real_launch=True)
        LOGS.clear()
        with fake_time(NOW):
            ok = d2.launch(c, j2, "acer")
        assert ok is False and j2["state"] == "queued", j2
        assert any("ROUTE-FORBIDDEN" in m for m in LOGS), LOGS
        # child job dict carrying its Unreal parent: unreal:false cannot cancel inheritance at launch
        j3 = job("x3", difficulty="easy", kind="coding", unreal=False, title="plain child",
                 parent={"id": "p", "unreal": True})
        d3 = make_d([j3], reports={"nuc": st(50), "scar": st(50), "acer": st(50)}, real_launch=True)
        LOGS.clear()
        with fake_time(NOW):
            ok = d3.launch(c, j3, "acer")
        assert ok is False and j3["state"] == "queued", j3
        assert any("ROUTE-FORBIDDEN" in m for m in LOGS), LOGS
        # positive control: same kind of job still allowed on Acer as last resort when NUC over gate and Scar offline
        j4 = job("x4", difficulty="easy", kind="coding", unreal=False, title="fix the unreal engine menu")
        d4 = make_d([j4], reports={"nuc": st(70), "acer": st(50)}, real_launch=True)
        with fake_time(NOW):
            ok = d4.launch(c, j4, "acer")
        assert ok is True and j4["state"] == "running" and j4["device"] == "acer", j4
    finally:
        D.push_brief, D.slack, D.SHARED, D.PAUSED = orig


def test_u2_brief_header_flag_in_child_dict():
    # a planner child dict carrying its brief text: `unreal:` header lines in brief/text still count
    assert D.is_unreal_job({"id": "c1", "title": "child", "brief": "title: c\nunreal: yes\nplain work\n"}) is True
    assert D.is_unreal_job({"id": "c2", "title": "child", "brief": "title: c\nunreal: no\nplain work\n"}) is False
    LOGS.clear()
    c3 = {"id": "c3", "title": "child", "kind": "coding", "brief": "unreal: no\nOpen MyGame.uproject and add it.\n"}
    assert D.is_unreal_job(c3) is True
    assert any("WARNING" in m for m in LOGS), LOGS
    # routed NUC -> Scar, never Acer-first
    c = make_cfg()
    ch = job("pc1", difficulty="easy", kind="coding", title="child", brief="title: c\nunreal: yes\nplain work\n")
    r = D.route(c, ch, states3(nuc=st(76), scar=st(50), acer=st(50)), NOW, health=NOHEALTH)
    assert r["device"] == "scar" and "unreal=yes" in r["line"], r


def test_u2_intake_then_schedule_end_to_end():
    """A brief with `unreal: no` + a .uproject is treated as Unreal end to end: intake -> schedule picks Scar."""
    c = make_cfg()
    qdir = TMP / "queue_e2e"
    shared = TMP / "shared_e2e"
    qdir.mkdir(parents=True, exist_ok=True)
    shared.mkdir(parents=True, exist_ok=True)
    txt = brief("asset fix", "kind: coding\nunreal: no\n",
                "# Task\nOpen MyGame.uproject and fix the import.\n")
    f = qdir / "e2e.md"
    f.write_text(txt, encoding="utf-8")
    old_t = time.time() - 30
    os.utime(f, (old_t, old_t))
    orig = (D.QUEUE, D.SHARED, D.PAUSED, D.DROPPED)
    D.QUEUE, D.SHARED, D.PAUSED, D.DROPPED = qdir, shared, shared / "PAUSED", shared / "dropped"
    LOGS.clear()
    try:
        d = make_d([], reports={"nuc": st(76), "scar": st(50), "acer": st(50)})
        d.jobs = {}
        d.intake(c)
        assert len(d.jobs) == 1
        with fake_time(NOW):
            launched = d.schedule(c)
    finally:
        D.QUEUE, D.SHARED, D.PAUSED, D.DROPPED = orig
    j = launched[0] if launched else None
    assert j is not None and j["unreal"] is True and j["device"] == "scar", (j, LOGS)
    assert any("WARNING" in m and "unreal: no" in m for m in LOGS), LOGS


# ---- U-3: child of an Unreal parent inherits unreal: true ------------------------------------------------------
def test_u3_child_inherits_from_unreal_parent():
    parent = {"id": "p1", "unreal": True}
    # child with no marker, no flag, no kind
    child = {"id": "p1__s1", "title": "export the assets", "kind": "coding"}
    assert D.is_unreal_job(child) is False
    assert D.is_unreal_job(child, parent=parent) is True
    assert D.is_unreal_job(child, parent) is True          # positional parent works too
    # child embedded parent dict
    assert D.is_unreal_job(dict(child, parent=parent)) is True
    # non-Unreal parent does not infect the child; the child's own marker still counts
    plain_parent = {"id": "p2", "unreal": False}
    assert D.is_unreal_job(child, parent=plain_parent) is False
    marked = {"id": "p1__s2", "title": "fix the menu", "brief": "fix the unreal engine menu", "kind": "coding"}
    assert D.is_unreal_job(marked, parent=plain_parent) is True
    # child of an Unreal parent routes NUC -> Scar (not Acer-first) even with no marker of its own
    c = make_cfg()
    ch = job("p1__s3", difficulty="easy", kind="coding", title="export step", parent=parent)
    r = D.route(c, ch, states3(nuc=st(70), scar=st(50), acer=st(50)), NOW, health=NOHEALTH)
    assert r["device"] == "scar" and "unreal=yes" in r["line"], r
    # make_job with parent inherits for a plain child brief
    cj = D.make_job("p1__s4", "p1__s4", brief("sub task", "kind: coding\n", "# Task\nzip and upload\n"), c, parent=parent)
    assert cj["unreal"] is True and "parent" in cj["unreal_marker"], cj
    # helper is documented for B7 swarm
    doc = D.is_unreal_job.__doc__ or ""
    assert "parent" in doc and "is_unreal_job(j" in doc, doc[:200]


# ---- non-blocking A: loop_scores length rule -------------------------------------------------------------------
def _gate_job(tmp, loops, loop_scores, score=9.5):
    d = Path(tmp)
    done = {"schema": "hermes-done/1", "job_id": "j1", "kind": "coding", "status": "complete",
            "result_md": "result.md", "self_score": score, "loops": loops, "loop_scores": loop_scores,
            "ledger_ok": True, "processes_stopped": True, "build_dir": None, "upload_zip": None, "qa": None,
            "files": ["result.md"], "commits": [], "open_items": []}
    (d / "done.json").write_text(json.dumps(done), encoding="utf-8")
    (d / "result.md").write_text(f"# result\n\nwork\n\nSelf-score: {score}/10\nCompleted {loops} loops\n", encoding="utf-8")
    return D.gate_check(d, {"pass_score": 9, "min_loops": 5})


def test_gate_loop_scores_length_must_cover_loops():
    rc = {"pass_score": 9, "min_loops": 5}
    with tempfile.TemporaryDirectory() as t1:
        res = _gate_job(t1, 5, [6, 7, 8, 9, 9.5])
        assert res["pass"] is True, res
    with tempfile.TemporaryDirectory() as t2:
        res = _gate_job(t2, 5, [9.5])              # loops 5 but only 1 score -> fail
        assert res["pass"] is False, res
        assert any("loop_scores has 1 entries < loops 5" in m for m in res["missing"]), res["missing"]
    with tempfile.TemporaryDirectory() as t3:
        res = _gate_job(t3, 5, [6, 7, 8, 9])       # 4 scores for 5 loops -> fail
        assert res["pass"] is False and any("loop_scores has 4 entries < loops 5" in m for m in res["missing"]), res
    with tempfile.TemporaryDirectory() as t4:
        res = _gate_job(t4, 4, [6, 7, 8, 9])       # loops 4 < min_loops 5 -> fail even with 4 scores
        assert res["pass"] is False and any("loops 4 < 5" in m for m in res["missing"]), res
        assert not any("loop_scores has" in m for m in res["missing"]), res["missing"]
    with tempfile.TemporaryDirectory() as t5:
        res = _gate_job(t5, 6, [6, 7, 8, 9, 9.5])  # loops 6 needs 6 scores
        assert res["pass"] is False and any("loop_scores has 5 entries < loops 6" in m for m in res["missing"]), res
    with tempfile.TemporaryDirectory() as t6:
        res = _gate_job(t6, 6, [6, 7, 8, 9, 9, 9.5])  # 6 scores for 6 loops -> pass
        assert res["pass"] is True, res
    with tempfile.TemporaryDirectory() as t7:
        res = _gate_job(t7, 5, [6, "x", 9])         # non-numeric keeps the original message
        assert res["pass"] is False
        assert res["missing"] == ["loop_scores missing or not a non-empty list of numbers"], res["missing"]
    # contract text states the rule
    txt = D.completion_contract("j1", "coding")
    assert "at least `loops` numbers" in txt, txt[:400]


TESTS = [
    test_u1_case_insensitive_engine_names_trigger,
    test_u1_bare_unreal_and_word_boundaries_do_not_trigger,
    test_u2_detect_negative_flag_vs_definitive_markers,
    test_u2_detect_explicit_header_arg_and_bare_uproject,
    test_u2_negative_flag_at_intake,
    test_u2_negative_flag_in_child_job,
    test_u2_negative_flag_at_launch,
    test_u2_brief_header_flag_in_child_dict,
    test_u2_intake_then_schedule_end_to_end,
    test_u3_child_inherits_from_unreal_parent,
    test_gate_loop_scores_length_must_cover_loops,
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
