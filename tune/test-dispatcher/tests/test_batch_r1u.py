#!/usr/bin/env python
"""R1-U tests: Unreal jobs route NUC -> Scar -> Acer last resort (easy Unreal only; hard never Acer).

Boss rule 07:33 PT Dec 17: any Unreal job or sub-job goes to the NUC first, then the Scar, and to the Acer ONLY as a
last resort when the NUC and the Scar are both unavailable (offline) or over their RAM gates (NUC 80%, Scar 85%).
Hard jobs (Unreal or not) never go to the Acer at all.

Plain python, no test framework, no dispatcher loop, no live paths (fake clock, fake device reports, temp dirs).
Run:
  C:\\Users\\skyla\\AppData\\Local\\Programs\\Python\\Python314\\python.exe C:\\AI\\shared\\hermes-tuning\\repo\\tune\\test-dispatcher\\tests\\test_batch_r1u.py
"""
import json
import os
import re
import sys
import tempfile
import time
import traceback
import types
from pathlib import Path

HERE = Path(__file__).resolve().parent
DISP_DIR = HERE.parent
REPO_TUNE = DISP_DIR.parent
sys.path.insert(0, str(DISP_DIR))
import dispatcher as D  # noqa: E402

LOGS = []
D.log = lambda m: LOGS.append(str(m))
TMP = Path(tempfile.mkdtemp(prefix="r1utest-"))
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


# ---- 1. detection rule ------------------------------------------------------------------------------------------
def test_unreal_detection_headers_kind_markers():
    c = make_cfg()
    # 1) explicit header yes
    j = D.make_job("u1", "u1", brief("asset work", "unreal: yes\n"), c)
    assert j["unreal"] is True and "header" in j["unreal_marker"], j
    for val in ("yes", "true", "1", "YES", "True"):
        assert D.detect_unreal(f"unreal: {val}\nbody", "coding")[0] is True, val
    # 2) R2-U U-2: an explicit header "no" does NOT override definitive markers/kind - still Unreal + WARNING
    LOGS.clear()
    j = D.make_job("u2", "u2", brief("Unreal Engine UE5 .uproject work", "unreal: no\nkind: unreal-cpp\n"), c)
    assert j["unreal"] is True and j["kind"] == "unreal-cpp", j
    assert any("WARNING" in m and "unreal: no" in m for m in LOGS), LOGS
    for val in ("no", "false", "0", "NO"):
        LOGS.clear()
        assert D.detect_unreal(f"unreal: {val}\nUnreal Engine UE5", "unreal-cpp")[0] is True, val
        assert any("WARNING" in m for m in LOGS), (val, LOGS)
        # header no with NO definitive evidence still means NOT Unreal (explicit no is respected)
        assert D.detect_unreal(f"unreal: {val}\nfix the menu layout", "coding")[0] is False, val
    # 3) kind containing unreal
    for kind in ("unreal", "unreal-cpp", "unreal-blueprint", "Unreal_Game"):
        j = D.make_job("u3", "u3", brief("ordinary title", f"kind: {kind}\n"), c)
        assert j["unreal"] is True and "kind" in j["unreal_marker"], (kind, j)
    # 4) clear markers anywhere in the brief text
    markers = {
        "uproject": "Open MyGame.uproject and add the module.",
        "uproject2": "edit C:/work/ProjectX.UPROJECT settings",
        "uproject3": "open the .uproject file and regenerate project files",
        "ue5": "Target UE5 desktop build.",
        "ue5b": "migrate the project to UE 5.4",
        "ue4": "open the UE4 project",
        "unreal5": "build it for Unreal 5",
        "unreal-engine": "Build this in Unreal Engine 5 editor.",
        "unreal-cpp": "Fix the Unreal C++ actor class.",
        "unreal-blueprint": "Update the Unreal Blueprint graph for the HUD.",
        "unreal-blueprints": "Expose Unreal Blueprints to designers.",
        "unreal-tools": "Run UnrealBuildTool and UnrealEditor from the command line.",
        "runuat": "Use RunUAT to run the build.",
        "cook-unreal": "Cook content for Unreal before packaging.",
        "package-unreal": "Package the build for Unreal Engine.",
        "unreal-cook": "Unreal cook step fails on the map.",
        "ue5-package": "Package for UE5 and upload.",
    }
    for name, body in markers.items():
        on, why = D.detect_unreal(f"title: x\ndifficulty: easy\n\n# Body\n{body}\n", "coding")
        assert on is True, (name, why)
    # marker on an early header-ish line without unreal: header is still detected
    j = D.make_job("u4", "u4", brief("edit MyGame.uproject"), c)
    assert j["unreal"] is True and "uproject" in j["unreal_marker"], j


def test_unreal_detection_no_false_positives_on_ordinary_prose():
    prose = [
        "The level should feel unreal in the best way; an unreal atmosphere sells the game.",
        "Write a blueprint for the app flow and package the zip afterwards; cook up a demo script.",
        "A package deal that looks unreal; this is not a blueprint for success.",
        "Use UE alone as a variable name; the package manager is npm.",
        "repackage the unreal-engine-sounding docs? no tool chain named here.",  # hyphenated lowercase prose
        "The plan: fix routing, write docs, review the brief, ship it. No engine work.",
    ]
    for txt in prose:
        on, why = D.detect_unreal(txt, "coding")
        # the 5th sentence mentions lowercase 'unreal-engine' with hyphens - not one of the clear markers
        assert on is False, (txt, why)
    # markers must be the exact clear tokens; near misses do not trigger
    for near in ("MyGame.uprojectx", "UE50", "UE", "repackage the unreal-engine-sounding docs", "UnrealBlueprint",
                 "cook the meal for the unreal deal", "package for an unreal price", "notauproject file",
                 "unreal results", "an unreal deal", "feels unreal"):
        on, why = D.detect_unreal(near, "coding")
        assert on is False, (near, why)
    # "UE alone" must not trigger even next to cook/package words (only UE5 does)
    for near in ("UE cook settings are weird", "package the UE demo"):
        on, why = D.detect_unreal(near, "coding")
        assert on is False, (near, why)
    # ordinary job briefs stay non-Unreal
    c = make_cfg()
    j = D.make_job("n1", "n1", brief("Fix the Phaser game bug", "kind: coding\ntype: coding\n",
                                     "# Task\nWrite tests, build the zip, package the assets, cook nothing.\n"), c)
    assert j["unreal"] is False and j["unreal_marker"] == "", j


def test_is_unreal_job_public_predicate_for_swarm_children():
    assert D.is_unreal_job({"unreal": True}) is True
    assert D.is_unreal_job({"unreal": False}) is False
    assert D.is_unreal_job({"unreal": "yes"}) is True
    assert D.is_unreal_job({"unreal": "true"}) is True
    assert D.is_unreal_job({"unreal": "1"}) is True
    assert D.is_unreal_job({"unreal": "no"}) is False
    assert D.is_unreal_job({"unreal": "false"}) is False
    assert D.is_unreal_job({"kind": "unreal-cpp"}) is True
    assert D.is_unreal_job({"kind": "Unreal"}) is True
    assert D.is_unreal_job({"kind": "coding"}) is False
    assert D.is_unreal_job({}) is False
    # R2-U U-2: explicit false does NOT beat kind "unreal" (definitive evidence) - True + WARNING; false alone stays False
    LOGS.clear()
    assert D.is_unreal_job({"unreal": False, "kind": "unreal"}) is True
    assert any("WARNING" in m for m in LOGS), LOGS
    # hand-built child job with only a title: clear markers in the title flag it, ordinary titles do not
    assert D.is_unreal_job({"title": "Fix the MyGame.uproject compile error"}) is True
    assert D.is_unreal_job({"title": "Port the level to UE5"}) is True
    assert D.is_unreal_job({"title": "Polish the Phaser game UI"}) is False
    assert D.is_unreal_job({"title": "an unreal deal for the app"}) is False
    # planner child dict carrying its brief text (B7 schema) is flagged from the text markers too
    assert D.is_unreal_job({"title": "child 2", "brief": "Cook the map content for Unreal and upload."}) is True
    assert D.is_unreal_job({"title": "child 3", "brief": "Fix the Phaser HUD; package the zip."}) is False
    # rule constants exposed for B7/docs
    assert D.UNREAL_ORDER == {"hard": ["nuc", "scar"], "easy": ["nuc", "scar", "acer"]}
    assert D.UNREAL_LAST_RESORT == ("acer",)
    assert "unreal" in D.parse_headers("unreal: yes\n")


def test_intake_flags_unreal_from_brief(tmp=None):
    c = make_cfg()
    qdir = TMP / "queue_u"
    shared = TMP / "shared_u"
    qdir.mkdir(parents=True, exist_ok=True)
    shared.mkdir(parents=True, exist_ok=True)
    f = qdir / "uproject-brief.md"
    f.write_text(brief("Add render pass", "kind: coding\n",
                       "# Task\nOpen MyGame.uproject and update the Unreal C++ module.\n"), encoding="utf-8")
    old = time.time() - 30
    os.utime(f, (old, old))
    orig = (D.QUEUE, D.SHARED, D.PAUSED, D.DROPPED)
    D.QUEUE, D.SHARED, D.PAUSED, D.DROPPED = qdir, shared, shared / "PAUSED", shared / "dropped"
    d = make_d([])
    d.jobs = {}
    try:
        d.intake(c)
    finally:
        D.QUEUE, D.SHARED, D.PAUSED, D.DROPPED = orig
    js = list(d.jobs.values())
    assert len(js) == 1, js
    assert js[0]["unreal"] is True and "uproject" in js[0]["unreal_marker"], js[0]


# ---- 2. device order --------------------------------------------------------------------------------------------
def test_unreal_route_order_ignores_overflow_and_keeps_acer_last_for_easy():
    c = make_cfg()
    assert D.route_order(c, job("e", difficulty="easy", unreal=True)) == ["nuc", "scar", "acer"]
    assert D.route_order(c, job("h", difficulty="hard", unreal=True)) == ["nuc", "scar"]
    assert D.route_order(c, job("k", difficulty="easy", kind="unreal-cpp")) == ["nuc", "scar", "acer"]
    # a config that puts acer first for easy / lists acer for hard cannot move Unreal off the rule
    c2 = make_cfg(overflow_order={"hard": ["acer", "scar"], "easy": ["acer", "scar"]},
                  difficulty_map={"hard": ["acer", "scar", "nuc"], "easy": ["acer", "scar", "nuc"]})
    assert D.route_order(c2, job("e", difficulty="easy", unreal=True)) == ["nuc", "scar", "acer"]
    assert D.route_order(c2, job("h", difficulty="hard", unreal=True)) == ["nuc", "scar"]
    # only configured devices appear
    c3 = make_cfg(devices={"nuc": {"local": True, "ram_gate_pct": 80, "ram_gb": 16},
                           "scar": {"ssh": "scar", "ram_gate_pct": 85, "ram_gb": 16}})
    assert D.route_order(c3, job("e", difficulty="easy", unreal=True)) == ["nuc", "scar"]
    # non-Unreal order is unchanged (C4: hard never acer; easy acer before scar)
    assert D.route_order(c, job("ne", difficulty="easy")) == ["nuc", "acer", "scar"]
    assert D.route_order(c, job("nh", difficulty="hard")) == ["nuc", "scar"]
    assert D.route_order(c2, job("ne2", difficulty="easy")) == ["nuc", "acer", "scar"]
    assert D.route_order(c2, job("nh2", difficulty="hard")) == ["nuc", "scar"]


# ---- 3. acceptance routing matrix ------------------------------------------------------------------------------
def test_unreal_easy_nuc_free_goes_nuc():
    c = make_cfg()
    r = D.route(c, job("ue", difficulty="easy", unreal=True), states3(), NOW, health=NOHEALTH)
    assert r["device"] == "nuc" and r["held"] is False and r["unreal"] is True, r
    assert "unreal=yes" in r["line"] and " -> nuc " in r["line"], r["line"]
    assert re.match(r"^ROUTE ue type=build prio=normal unreal=yes -> nuc \| nuc .* \| reason=ok$", r["line"]), r["line"]


def test_unreal_easy_nuc_full_scar_free_goes_scar_not_acer():
    c = make_cfg()
    # nuc 70 + build 15 = 85 >= 80; scar 50 + 15 = 65 < 85; acer 50 free
    r = D.route(c, job("ue", difficulty="easy", unreal=True), states3(nuc=st(70), scar=st(50), acer=st(50)), NOW, health=NOHEALTH)
    assert r["device"] == "scar", r
    assert "-> scar |" in r["line"], r["line"]


def test_unreal_easy_nuc_and_scar_full_goes_acer_last_resort():
    c = make_cfg()
    # nuc 70+15=85 >= 80; scar 75+15=90 >= 85; acer 50+15=65 < 85
    r = D.route(c, job("ue", difficulty="easy", unreal=True), states3(nuc=st(70), scar=st(75), acer=st(50)), NOW, health=NOHEALTH)
    assert r["device"] == "acer", r
    assert "-> acer |" in r["line"], r["line"]
    # nuc over gate, scar over gate expressed as "offline" in parts
    assert "scar ram 75% projected 90% >= 85" in r["line"], r["line"]


def test_unreal_easy_nuc_full_scar_offline_goes_acer():
    c = make_cfg()
    r = D.route(c, job("ue", difficulty="easy", unreal=True),
                states3(nuc=st(70), scar=st(online=False), acer=st(50)), NOW, health=NOHEALTH)
    assert r["device"] == "acer", r
    assert "scar offline" in r["line"] and "-> acer |" in r["line"], r["line"]
    # scar worker not running is "unavailable" too
    r = D.route(c, job("ue2", difficulty="easy", unreal=True),
                states3(nuc=st(70), scar=st(worker_alive=False), acer=st(50)), NOW, health=NOHEALTH)
    assert r["device"] == "acer", r


def test_unreal_easy_scar_busy_under_gate_stays_on_scar():
    c = make_cfg()
    c["devices"]["scar"]["max_jobs"] = 2
    # scar is running one job at 60% RAM: 60 + 15 = 75 < 85, running 1 < max_jobs 2 -> Scar, never Acer
    s = states3(nuc=st(70), scar=st(60, running=1), acer=st(30))
    r = D.route(c, job("ue", difficulty="easy", unreal=True), s, NOW, health=NOHEALTH)
    assert r["device"] == "scar", r
    assert "-> scar |" in r["line"], r["line"]
    # scar under gate but max_jobs reached (2/2): now it is unavailable -> easy Unreal may use Acer as last resort
    s2 = states3(nuc=st(70), scar=st(60, running=2), acer=st(30))
    r2 = D.route(c, job("ue", difficulty="easy", unreal=True), s2, NOW, health=NOHEALTH)
    assert r2["device"] == "acer", r2


def test_unreal_easy_scar_avoided_goes_acer_but_only_as_last_resort():
    c = make_cfg()
    j = job("ue", difficulty="easy", unreal=True, avoid={"scar": NOW + 60})
    r = D.route(c, j, states3(nuc=st(70), scar=st(50), acer=st(50)), NOW + 5, health=NOHEALTH)
    assert r["device"] == "acer" and "avoided after infra failure" in r["line"], r
    # nuc eligible -> still NUC even when scar is avoided
    r2 = D.route(c, job("ue2", difficulty="easy", unreal=True, avoid={"scar": NOW + 60}),
                 states3(nuc=st(40), scar=st(50), acer=st(50)), NOW + 5, health=NOHEALTH)
    assert r2["device"] == "nuc", r2


def test_unreal_hard_nuc_scar_full_stays_queued_never_acer():
    c = make_cfg()
    s = states3(nuc=st(70), scar=st(75), acer=st(20))
    r = D.route(c, job("uh", difficulty="hard", unreal=True), s, NOW, health=NOHEALTH)
    assert r["device"] is None and r["held"] is True and r["hold_class"] == "capacity", r
    assert "unreal hard" in r["reason"] and "Acer never" in r["reason"], r["reason"]
    assert "-> none |" in r["line"] and "acer" not in r["line"], r["line"]
    assert "unreal=yes" in r["line"], r["line"]
    # scar offline instead of full: still queued, never Acer (even though Acer is free)
    r2 = D.route(c, job("uh2", difficulty="hard", unreal=True),
                 states3(nuc=st(70), scar=st(online=False), acer=st(20)), NOW, health=NOHEALTH)
    assert r2["device"] is None and r2["held"] is True, r2
    assert "-> none |" in r2["line"] and "acer" not in r2["line"], r2["line"]
    # hard Unreal on an empty NUC still goes NUC; on NUC full + Scar free goes Scar
    r3 = D.route(c, job("uh3", difficulty="hard", unreal=True), states3(), NOW, health=NOHEALTH)
    assert r3["device"] == "nuc", r3
    r4 = D.route(c, job("uh4", difficulty="hard", unreal=True),
                 states3(nuc=st(70), scar=st(40), acer=st(20)), NOW, health=NOHEALTH)
    assert r4["device"] == "scar", r4


def test_unreal_easy_all_unavailable_held_with_unreal_reason():
    c = make_cfg()
    s = states3(nuc=st(70), scar=st(online=False), acer=st(online=False))
    r = D.route(c, job("ue", difficulty="easy", unreal=True), s, NOW, health=NOHEALTH)
    assert r["device"] is None and r["held"] and r["hold_class"] == "capacity", r
    assert "unreal easy" in r["reason"] and "last resort" in r["reason"], r["reason"]
    assert "-> none |" in r["line"], r["line"]


def test_non_unreal_routing_and_route_line_unchanged():
    c = make_cfg()
    # ordinary easy: acer comes before scar in overflow_order, so nuc full -> acer (unchanged Batch C1 behaviour)
    r = D.route(c, job("e", difficulty="easy"), states3(nuc=st(70), scar=st(50), acer=st(50)), NOW, health=NOHEALTH)
    assert r["device"] == "acer", r
    assert "unreal" not in r["line"] and r["unreal"] is False, r
    assert re.match(r"^ROUTE e type=build prio=normal -> acer \| nuc .* \| acer .* \| scar .* \| reason=ok$", r["line"]), r["line"]
    # ordinary hard: nuc full + scar full -> queued with the plain reason, never acer
    r2 = D.route(c, job("h", difficulty="hard"), states3(nuc=st(70), scar=st(75), acer=st(20)), NOW, health=NOHEALTH)
    assert r2["device"] is None and r2["reason"] == "no device room", r2
    assert "unreal" not in r2["line"], r2["line"]
    # ordinary hard never appears on acer even if the old config lists it
    c_bad = make_cfg(overflow_order={"hard": ["scar", "acer"], "easy": ["acer", "scar"]})
    assert D.route_order(c_bad, job("h", difficulty="hard")) == ["nuc", "scar"]


# ---- 4. retries, infra requeue, offline reroute, schedule ------------------------------------------------------
def test_unreal_retry_infra_and_offline_reroute_obey_rule():
    c = make_cfg()
    global_now = NOW
    tmp_shared = TMP / "shared_r1u"
    tmp_shared.mkdir(exist_ok=True)
    orig = (D.SHARED, D.PAUSED)
    D.SHARED, D.PAUSED = tmp_shared, tmp_shared / "PAUSED"
    try:
        # easy Unreal job that hit an infra failure on Scar: scar avoided -> NUC if free, else Acer last resort
        je = job("je", difficulty="easy", unreal=True, state="running", device="scar", key="je__a1",
                 counted_attempts=1, _counted_this_attempt=True)
        de = make_d([je], reports={"nuc": st(70), "scar": st(50), "acer": st(50)})
        with fake_time(NOW):
            de.requeue(c, je, "scar offline", cls="infra")
        assert je["state"] == "queued" and je["avoid"]["scar"] == NOW + 60, je
        # nuc full (70+15=85>=80), scar avoided, acer free -> easy Unreal uses Acer as last resort
        with fake_time(NOW + 5):
            launched = de.schedule(c)
        assert [x["id"] for x in launched] == ["je"] and je["device"] == "acer", je
        # same requeue but NUC free -> NUC wins, not Acer
        je2 = job("je2", difficulty="easy", unreal=True, state="running", device="scar", key="je2__a1",
                  counted_attempts=1, _counted_this_attempt=True)
        de2 = make_d([je2], reports={"nuc": st(40), "scar": st(50), "acer": st(50)})
        with fake_time(NOW):
            de2.requeue(c, je2, "scar offline", cls="infra")
        with fake_time(NOW + 5):
            launched = de2.schedule(c)
        assert [x["id"] for x in launched] == ["je2"] and je2["device"] == "nuc", je2
        # hard Unreal job requeued from Scar (infra): NUC full + scar avoided -> stays queued, never Acer;
        # after infra_avoid_s expires and scar is free again -> Scar
        jh = job("jh", difficulty="hard", unreal=True, state="running", device="scar", key="jh__a1",
                 counted_attempts=1, _counted_this_attempt=True)
        dh = make_d([jh], reports={"nuc": st(70), "scar": st(50), "acer": st(20)})
        with fake_time(NOW):
            dh.requeue(c, jh, "scar offline", cls="infra")
        assert jh["state"] == "queued", jh
        with fake_time(NOW + 5):
            assert dh.schedule(c) == [], jh
        assert jh["state"] == "queued" and jh["device"] != "acer", jh
        assert "unreal hard" in jh.get("hold_reason", ""), jh
        with fake_time(NOW + 61):
            launched = dh.schedule(c)
        assert [x["id"] for x in launched] == ["jh"] and jh["device"] == "scar", jh
        # ordinary retry (job failure, no infra avoid): the job keeps unreal=True and routes Scar, not Acer
        jr = job("jr", difficulty="easy", unreal=True, state="running", device="nuc", key="jr__a1",
                 counted_attempts=0, _counted_this_attempt=True)
        dr = make_d([jr], reports={"nuc": st(70), "scar": st(50), "acer": st(50)})
        with fake_time(NOW):
            dr.requeue(c, jr, "tests failed")
        assert jr["state"] == "queued" and jr.get("unreal") is True, jr
        with fake_time(NOW + 5):
            launched = dr.schedule(c)
        assert [x["id"] for x in launched] == ["jr"] and jr["device"] == "scar", jr
        # offline rerouting through collect()'s requeue path (device offline -> infra requeue -> route again)
        jo = job("jo", difficulty="easy", unreal=True, state="running", device="nuc", key="jo__a1",
                 counted_attempts=1, _counted_this_attempt=True, started=NOW)
        do = make_d([jo], reports={"nuc": st(70), "scar": st(50), "acer": st(50)})
        with fake_time(NOW):
            do.requeue(c, jo, "nuc offline")
        assert jo["state"] == "queued" and jo["avoid"]["nuc"] == NOW + 60, jo
        with fake_time(NOW + 5):
            launched = do.schedule(c)
        assert [x["id"] for x in launched] == ["jo"] and jo["device"] == "scar", jo  # scar before acer
    finally:
        D.SHARED, D.PAUSED = orig


def test_unreal_schedule_prefers_scar_over_acer_and_never_launches_hard_on_acer():
    c = make_cfg()
    je = job("se", difficulty="easy", unreal=True)
    d = make_d([je], reports={"nuc": st(70), "scar": st(50), "acer": st(50)})
    with fake_time(NOW):
        launched = d.schedule(c)
    assert [x["id"] for x in launched] == ["se"] and je["device"] == "scar", je
    jh = job("sh", difficulty="hard", unreal=True)
    d2 = make_d([jh], reports={"nuc": st(70), "scar": st(75), "acer": st(10)})
    with fake_time(NOW):
        launched = d2.schedule(c)
    assert launched == [] and jh["state"] == "queued" and jh.get("hold_reason", "").startswith("no device room (unreal hard"), jh
    assert "unreal=yes" in "\n".join(LOGS), "ROUTE line for unreal carry unreal=yes"


# ---- 5. launch() belt-and-braces guards ------------------------------------------------------------------------
def test_unreal_launch_guards_on_acer():
    c = make_cfg()
    tmp_shared = TMP / "shared_launch"
    tmp_shared.mkdir(exist_ok=True)
    orig = (D.push_brief, D.slack, D.SHARED, D.PAUSED)
    D.push_brief = lambda *a, **k: True
    D.slack = lambda *a, **k: None
    D.SHARED, D.PAUSED = tmp_shared, tmp_shared / "PAUSED"
    try:
        # easy Unreal direct launch on Acer while NUC is eligible is refused
        j1 = job("l1", difficulty="easy", unreal=True)
        d = make_d([j1], reports={"nuc": st(50), "scar": st(50), "acer": st(50)}, real_launch=True)
        LOGS.clear()
        with fake_time(NOW):
            ok = d.launch(c, j1, "acer")
        assert ok is False and j1["state"] == "queued", j1
        assert any("ROUTE-FORBIDDEN" in m and "unreal easy" in m for m in LOGS), LOGS
        # a forced route_res (e.g. stubbed pick()) cannot bypass the NUC/Scar eligibility check either
        j1c = job("l1c", difficulty="easy", unreal=True)
        d1c = make_d([j1c], reports={"nuc": st(50), "scar": st(50), "acer": st(50)}, real_launch=True)
        LOGS.clear()
        with fake_time(NOW):
            ok = d1c.launch(c, j1c, "acer", route_res={"device": "acer"})
        assert ok is False and j1c["state"] == "queued" and "nuc is eligible" in "\n".join(LOGS), (j1c, LOGS)
        # ... while Scar is eligible is refused too (only NUC/scar both ineligible allows Acer)
        j1b = job("l1b", difficulty="easy", unreal=True)
        d1b = make_d([j1b], reports={"nuc": st(70), "scar": st(50), "acer": st(50)}, real_launch=True)
        LOGS.clear()
        with fake_time(NOW):
            ok = d1b.launch(c, j1b, "acer")
        assert ok is False and "scar is eligible" in "\n".join(LOGS), LOGS
        # when NUC is over gate and Scar is offline, Acer is allowed for easy Unreal
        # (device_states marks a device online only when it has a report, so offline = no scar report)
        j2 = job("l2", difficulty="easy", unreal=True)
        d2 = make_d([j2], reports={"nuc": st(70), "acer": st(50)}, real_launch=True)
        with fake_time(NOW):
            ok = d2.launch(c, j2, "acer")
        assert ok is True and j2["state"] == "running" and j2["device"] == "acer", j2
        # hard Unreal direct launch on Acer is refused
        j3 = job("l3", difficulty="hard", unreal=True)
        d3 = make_d([j3], reports={"nuc": st(70), "acer": st(50)}, real_launch=True)
        LOGS.clear()
        with fake_time(NOW):
            ok = d3.launch(c, j3, "acer")
        assert ok is False and j3["state"] == "queued", j3
        assert any("ROUTE-FORBIDDEN" in m for m in LOGS), LOGS
        # non-Unreal hard still refused on Acer (C4 guard untouched)
        j4 = job("l4", difficulty="hard")
        d4 = make_d([j4], reports={"nuc": st(70), "acer": st(50)}, real_launch=True)
        with fake_time(NOW):
            ok = d4.launch(c, j4, "acer")
        assert ok is False and "hard job refused" in "\n".join(LOGS), LOGS
    finally:
        D.push_brief, D.slack, D.SHARED, D.PAUSED = orig


# ---- 6. B7 swarm children use the same router ------------------------------------------------------------------
def test_swarm_child_jobs_get_the_unreal_rule_from_the_same_router(tmp=None):
    c = make_cfg()
    # (a) child created from its brief text by make_job (B7 dispatches children through the same intake path)
    child_txt = brief("swarm child: export assets", "kind: unreal-cpp\ndifficulty: easy\n",
                      "# Sub-job\nPackage the Unreal build.\n")
    cj = D.make_job("parent__s1", "parent__s1", child_txt, c)
    assert cj["unreal"] is True, cj
    r = D.route(c, cj, states3(), NOW, health=NOHEALTH)
    assert r["device"] == "nuc", r
    # (b) planner-authored child dict with only the unreal flag: NUC full + Scar free -> Scar, never Acer
    child = job("parent__s2", difficulty="easy", unreal=True)
    r = D.route(c, child, states3(nuc=st(70), scar=st(50), acer=st(50)), NOW, health=NOHEALTH)
    assert r["device"] == "scar", r
    # (b2) planner child dict with the brief text and no flag/kind marker: markers in the text still flag it
    child_b = job("parent__s2b", difficulty="easy", title="child export step",
                  brief="Open MyGame.uproject and package for Unreal.")
    assert D.is_unreal_job(child_b) is True
    r_b = D.route(c, child_b, states3(nuc=st(70), scar=st(50), acer=st(50)), NOW, health=NOHEALTH)
    assert r_b["device"] == "scar" and "unreal=yes" in r_b["line"], r_b
    # (c) planner-authored child with kind containing unreal and no flag
    child2 = job("parent__s3", difficulty="easy", kind="unreal-cook")
    assert D.is_unreal_job(child2) is True
    r = D.route(c, child2, states3(nuc=st(70), scar=st(75), acer=st(50)), NOW, health=NOHEALTH)
    assert r["device"] == "acer" and "unreal=yes" in r["line"], r  # easy child: Acer only when NUC and Scar both full
    # (d) hard child: never Acer
    child3 = job("parent__s4", difficulty="hard", kind="unreal")
    r = D.route(c, child3, states3(nuc=st(70), scar=st(75), acer=st(10)), NOW, health=NOHEALTH)
    assert r["device"] is None and r["held"], r
    # (e) child scheduled through D.schedule with a non-Unreal sibling: Unreal child goes Scar while sibling takes Acer
    u = job("p__u", difficulty="easy", unreal=True, queued_at=1)
    n = job("p__n", difficulty="easy", queued_at=2)
    d = make_d([u, n], reports={"nuc": st(70), "scar": st(50), "acer": st(50)})
    with fake_time(NOW):
        launched = [x["id"] for x in d.schedule(c)]
    assert launched == ["p__u", "p__n"], launched
    assert u["device"] == "scar" and n["device"] == "acer", (u.get("device"), n.get("device"))


def test_merge_plan_source_hashes_match_files():
    import hashlib
    mp = (REPO_TUNE / "proposed-live" / "dispatcher-merge-plan.md").read_text(encoding="utf-8")
    for name, rel in (("dispatcher.py", "dispatcher.py"), ("config.json", "config.json")):
        m = re.search(r"`[^`\n]*" + re.escape(name) + r"` = `([0-9a-f]{64})`", mp)
        assert m, f"hash line missing for {name}"
        actual = hashlib.sha256((DISP_DIR / rel).read_bytes()).hexdigest()
        assert m.group(1) == actual, (name, "plan says " + m.group(1) + ", file is " + actual)


TESTS = [
    test_unreal_detection_headers_kind_markers,
    test_unreal_detection_no_false_positives_on_ordinary_prose,
    test_is_unreal_job_public_predicate_for_swarm_children,
    test_intake_flags_unreal_from_brief,
    test_unreal_route_order_ignores_overflow_and_keeps_acer_last_for_easy,
    test_unreal_easy_nuc_free_goes_nuc,
    test_unreal_easy_nuc_full_scar_free_goes_scar_not_acer,
    test_unreal_easy_nuc_and_scar_full_goes_acer_last_resort,
    test_unreal_easy_nuc_full_scar_offline_goes_acer,
    test_unreal_easy_scar_busy_under_gate_stays_on_scar,
    test_unreal_easy_scar_avoided_goes_acer_but_only_as_last_resort,
    test_unreal_hard_nuc_scar_full_stays_queued_never_acer,
    test_unreal_easy_all_unavailable_held_with_unreal_reason,
    test_non_unreal_routing_and_route_line_unchanged,
    test_unreal_retry_infra_and_offline_reroute_obey_rule,
    test_unreal_schedule_prefers_scar_over_acer_and_never_launches_hard_on_acer,
    test_unreal_launch_guards_on_acer,
    test_swarm_child_jobs_get_the_unreal_rule_from_the_same_router,
    test_merge_plan_source_hashes_match_files,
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
