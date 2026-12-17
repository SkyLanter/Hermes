#!/usr/bin/env python
"""Batch C1 tests: routing core (F3-4 projected RAM, F3-6 provider health, F3-7 types/priority/retry classes/ROUTE
lines, E-6 peak-aware scheduling, route-replay parity).

Plain python, no test framework, no dispatcher loop, no live paths (fake clock, fake device reports, temp usage files).
Run with the same python.exe as start-test-dispatcher.ps1:
  C:\\Users\\skyla\\AppData\\Local\\Programs\\Python\\Python314\\python.exe C:\\AI\\shared\\hermes-tuning\\repo\\tune\\test-dispatcher\\tests\\test_batch_c1.py
"""
import datetime
import json
import re
import subprocess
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
TMP = Path(tempfile.mkdtemp(prefix="c1test-"))
UTC = datetime.timezone.utc
NOHEALTH = {"all_limited": False, "unknown": False, "providers": {}, "detail": "stub"}


def utc(y, m, d, hh=0, mm=0):
    return datetime.datetime(y, m, d, hh, mm, tzinfo=UTC).timestamp()


# Monday 2026-12-14 02:00 UTC = Sunday 2026-12-13 18:00 PST (inside peak)
MON_0200 = utc(2026, 12, 14, 2, 0)
MON_0300 = utc(2026, 12, 14, 3, 0)
MON_0400 = utc(2026, 12, 14, 4, 0)
MON_0700 = utc(2026, 12, 14, 7, 0)
MON_0900 = utc(2026, 12, 14, 9, 0)
MON_0100 = utc(2026, 12, 14, 1, 0)
FRI_0959 = utc(2026, 12, 18, 9, 59)
FRI_1000 = utc(2026, 12, 18, 10, 0)
SAT_0200 = utc(2026, 12, 19, 2, 0)
SUN_0200 = utc(2026, 12, 20, 2, 0)
FRI_2300 = utc(2026, 12, 18, 23, 0)


# ---- fixtures -----------------------------------------------------------------------------------------------
def write_providers(pdir, now, ok=True, openkodo=(5, 10, 5), opencode=(0, 50, 30), goat=None,
                    stale=False, missing=()):
    """Write fake usage files (never the real ones). ok=True -> all three fresh and ok."""
    pdir = Path(pdir)
    pdir.mkdir(parents=True, exist_ok=True)
    t = float(now) - (99999 if stale else 0)
    if ok:
        openkodo, opencode = (5, 10, 5), (0, 50, 30)
    if "openkodo" not in missing:
        (pdir / "usage-openkodo.json").write_text(json.dumps(
            {"at": t, "h5": openkodo[0], "d7": openkodo[1], "plan": openkodo[2]}), encoding="utf-8")
    if "opencode" not in missing:
        (pdir / "usage-opencode.json").write_text(json.dumps(
            {"at": t, "fiveHour": {"percent": opencode[0], "status": "ok"},
             "weekly": {"percent": opencode[1], "status": "ok"},
             "monthly": {"percent": opencode[2], "status": "ok"}}), encoding="utf-8")
    g = {"exceeded": False, "credits": 0.0, "forced": {}}
    g.update(goat or {})
    if "goat" not in missing:
        (pdir / "usage-goat.json").write_text(json.dumps(
            {"v": 1, "real": {"at": t, "fiveHour": {"used": 0.1, "cap": 14.0, "exceeded": g["exceeded"]},
                              "weekly": {"used": 1.0, "cap": 35.0, "exceeded": False},
                              "monthly": {"used": 2.0, "cap": 100.0, "exceeded": False}},
             "windows": {"fiveHour": {"credits": g["credits"], "cap": 14.0, "start": float(now)}},
             "forced": g["forced"], "updated": t}), encoding="utf-8")
    return pdir


def make_cfg(pdir, devices=None, **over):
    c = json.loads(json.dumps(D.DEFAULT_CFG))
    c["devices"] = devices or {
        "nuc": {"local": True, "ram_gate_pct": 80, "max_jobs": 2, "ram_gb": 16},
        "scar": {"ssh": "scar", "ram_gate_pct": 85, "ram_gb": 16},
        "acer": {"ssh": "acer", "ram_gate_pct": 85, "ram_gb": 16},
    }
    c["primary"] = "nuc"
    c["settle_s"] = 20
    c["provider_files"] = {"openkodo": str(Path(pdir) / "usage-openkodo.json"),
                           "opencode": str(Path(pdir) / "usage-opencode.json"),
                           "goat": str(Path(pdir) / "usage-goat.json")}
    c["limit_state_dir"] = str(Path(pdir) / "limits")
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(c.get(k), dict):
            c[k].update(v)
        else:
            c[k] = v
    return c


def st(ram=50, ram_gb=16, online=True, worker_alive=True, running=0, pending_pct=0.0, settling=False,
       last_launch=0.0, disabled=False):
    return {"online": online, "worker_alive": worker_alive, "ram": ram, "ram_gb": ram_gb, "disabled": disabled,
            "running": running, "pending_pct": pending_pct, "settling": settling, "last_launch": last_launch}


def states3(nuc=None, scar=None, acer=None):
    return {"nuc": nuc or st(50), "scar": scar or st(50), "acer": acer or st(50)}


def job(jid, typ=None, prio=None, urgent=False, difficulty="hard", kind="", game_header="", queued_at=1.0, **extra):
    j = {"id": jid, "title": jid, "difficulty": difficulty, "review": False, "notify": False, "state": "queued",
         "attempt": 0, "counted_attempts": 0, "retries": 0, "review_loops": 0, "stage": "", "queued_at": queued_at,
         "game": "", "kind": kind, "game_header": game_header, "is_build": kind in D.GAME_KINDS or (difficulty == "hard" and bool(game_header)),
         "type": typ or "", "priority": prio or "normal", "urgent": urgent, "history": [], "attempts": []}
    j.update(extra)
    return j


def brief(jid, title, extra_headers="", difficulty="hard"):
    return f"title: {title}\ndifficulty: {difficulty}\nreview: no\nnotify: no\n{extra_headers}\n# Body\nwork\n"


def make_d(jobs, reports=None, last_launch=None, real_launch=False):
    d = object.__new__(D.D)
    d.jobs = {j["id"]: j for j in jobs}
    d.last_launch = dict(last_launch or {})
    d.reports = dict(reports or {})
    d.down_since = {}
    d.last_status_post = 0
    d.gate_since = 0.0
    d.jstatus = lambda j: None
    d.save = lambda: None
    d._launched = []
    if not real_launch:
        def fake_launch(c, j, name):
            j.pop("_route_res", None)   # the real launch() consumes the schedule decision the same way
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


# ---- F3-7 headers / job types -------------------------------------------------------------------------------
def test_headers_type_priority_urgent_parsed():
    txt = brief("j1", "build it", "type: build\npriority: high\nurgent: yes\nkind: game-build\ngame: alpha\n")
    meta = D.parse_headers(txt)
    assert meta["type"] == "build" and meta["priority"] == "high" and meta["urgent"] == "yes", meta
    c = make_cfg(TMP / "p_hdr")
    j = D.make_job("j1", "j1", txt, c)
    assert (j["type"], j["priority"], j["urgent"]) == ("build", "high", True), j
    j2 = D.make_job("j2", "j2", brief("j2", "x", "type: banana\npriority: urgent\n"), c)
    assert j2["type"] == "" and j2["priority"] == "normal" and j2["urgent"] is False, j2


def test_job_type_fallbacks_and_tuning_not_heavy():
    c = make_cfg(TMP / "p_type")
    assert D.job_type(job("a", kind="game-build")) == "build"
    assert D.job_type(job("b", kind="game-polish")) == "polish"
    assert D.job_type(job("c", kind="game-design")) == "design"
    assert D.job_type(job("d", kind="game-packaging")) == "packaging"
    assert D.job_type(job("e", kind="coding")) == "coding"
    assert D.job_type(job("f", typ="research")) == "research"
    assert D.job_type(job("g", typ="bogus", kind="writing")) == "writing"
    # tuning job: difficulty hard, no kind, no game header -> coding (never heavy, never a build)
    t = D.make_job("20261216-223846-batchC-1-x__a1", "20261216-223846-batchC-1-x__a1",
                   brief("t", "BATCH C1 - routing core", ""), c)
    assert D.job_type(t, c) == "coding", (t["type"], D.job_type(t, c))
    assert t["is_build"] is False and D.is_build_job(t) is False, t
    assert D.job_type(t, c) not in ("design", "prototype", "build", "polish")
    # hard + game: header without kind is the legacy implicit build rule
    assert D.job_type(job("h", game_header="alpha")) == "build"


def test_queue_key_priority_then_fifo():
    c = make_cfg(TMP / "p_q")
    js = [job("low-old", prio="low", queued_at=1), job("norm-new", queued_at=9), job("high-new", prio="high", queued_at=8),
          job("norm-old", queued_at=2), job("high-old", prio="high", queued_at=3), job("bad-prio", prio="weird", queued_at=0)]
    order = [x["id"] for x in sorted(js, key=D.queue_key)]
    assert order == ["high-old", "high-new", "bad-prio", "norm-old", "norm-new", "low-old"], order


# ---- F3-4 routing: NUC first, overflow, gates ---------------------------------------------------------------
def test_route_nuc_first():
    c = make_cfg(TMP / "p_r1")
    for typ in ("build", "coding"):
        r = D.route(c, job("j", typ=typ), states3(), MON_0100, health=NOHEALTH)
        assert r["device"] == "nuc" and r["line"].startswith("ROUTE j type="), r
    r = D.route(c, job("j", typ="build"), states3(nuc=st(64.9)), MON_0100, health=NOHEALTH)
    assert r["device"] == "nuc", r  # 64.9 + 15 = 79.9 < 80


def test_route_nuc_over_80_hard_to_scar_easy_to_acer():
    c = make_cfg(TMP / "p_r2")
    s = states3(nuc=st(79), scar=st(50), acer=st(50))  # nuc: 79+15=94 >= 80 and 79+2=81 >= 80
    r = D.route(c, job("hard", typ="build", difficulty="hard"), s, MON_0100, health=NOHEALTH)
    assert r["device"] == "scar", r
    r = D.route(c, job("easy", typ="writing", difficulty="easy"), s, MON_0100, health=NOHEALTH)
    assert r["device"] == "acer", r  # easy overflow order: acer, scar
    assert ">= 80" in " | ".join(r["parts"]), r["parts"]


def test_route_scar_full_or_offline_hard_queues_easy_gets_acer():
    """R1-C C4: a hard job never falls over to the Acer; an easy job does."""
    c = make_cfg(TMP / "p_r3")
    s = states3(nuc=st(82), scar=st(80), acer=st(40))  # scar 80+15=95 >= 85, acer fine but hard-forbidden
    r = D.route(c, job("h", typ="build"), s, MON_0100, health=NOHEALTH)
    assert r["device"] is None and r["held"] and r["hold_class"] == "capacity", r
    assert "acer" not in r["line"], r["line"]
    r = D.route(c, job("e", typ="build", difficulty="easy"), s, MON_0100, health=NOHEALTH)
    assert r["device"] == "acer", r
    s = states3(nuc=st(82), scar=st(online=False), acer=st(40))
    r = D.route(c, job("h", typ="build"), s, MON_0100, health=NOHEALTH)
    assert r["device"] is None and "scar offline" in " | ".join(r["parts"]), r
    r = D.route(c, job("e", typ="writing", difficulty="easy"), s, MON_0100, health=NOHEALTH)
    assert r["device"] == "acer" and "scar offline" in " | ".join(r["parts"]), r


def test_route_all_full_or_offline_queues():
    c = make_cfg(TMP / "p_r4")
    s = states3(nuc=st(85), scar=st(90), acer=st(online=False))
    r = D.route(c, job("h", typ="build"), s, MON_0100, health=NOHEALTH)
    assert r["device"] is None and r["held"] and r["hold_class"] == "capacity", r
    assert r["reason"] == "no device room" and "-> none" in r["line"], r
    s = states3(nuc=st(30), scar=st(online=False), acer=st(online=False, ))
    # nuc has ram 30 but max_jobs 2 running -> full
    s["nuc"]["running"] = 2
    r = D.route(c, job("h", typ="build"), s, MON_0100, health=NOHEALTH)
    assert r["device"] is None and "max_jobs 2" in " | ".join(r["parts"]), r


def test_projected_ram_blocks_and_passes():
    c = make_cfg(TMP / "p_r5")
    s = states3(nuc=st(66), scar=st(online=False), acer=st(online=False))
    r = D.route(c, job("b", typ="build"), s, MON_0100, health=NOHEALTH)
    assert r["device"] is None and "projected 81% >= 80" in r["line"], r  # 66 + 15
    r = D.route(c, job("c", typ="coding"), s, MON_0100, health=NOHEALTH)  # 66 + 6 = 72
    assert r["device"] == "nuc" and "projected 72% < 80" in r["line"], r


def test_ram_cost_table_and_default():
    c = make_cfg(TMP / "p_cost")
    assert D.ram_cost_pct(job("b", typ="build"), c) == 15
    assert D.ram_cost_pct(job("w", typ="writing"), c) == 2
    assert D.ram_cost_pct(job("x", typ="ops"), c) == 2
    c2 = make_cfg(TMP / "p_cost")
    c2["ram_cost_pct"] = {"build": 20, "default": 7}
    assert D.ram_cost_pct(job("b", typ="build"), c2) == 20
    assert D.ram_cost_pct(job("q", typ="research"), c2) == 7


def test_reserve_gb_blocks_small_device():
    dev = {"nuc": {"local": True, "ram_gate_pct": 85, "ram_gb": 8}}
    c = make_cfg(TMP / "p_r6", devices=dev)
    s = {"nuc": st(70, ram_gb=8)}  # 70 + 6 = 76 (< 85) but free = 8*0.24 = 1.92 GB < 2
    r = D.route(c, job("c", typ="coding"), s, MON_0100, health=NOHEALTH)
    assert r["device"] is None and "reserve" in r["line"], r
    r = D.route(c, job("c", typ="coding"), {"nuc": st(64, ram_gb=8)}, MON_0100, health=NOHEALTH)  # 70 -> 2.4 GB free
    assert r["device"] == "nuc", r
    c3 = make_cfg(TMP / "p_r6", devices=dev, reserve_gb=1.0)
    r = D.route(c3, job("c", typ="coding"), s, MON_0100, health=NOHEALTH)
    assert r["device"] == "nuc", r


def test_pending_settle_window_counts_new_launches():
    c = make_cfg(TMP / "p_r7")
    now = 1000.0
    running = job("r1", typ="build", state="running", device="nuc", started=now - 5, key="r1__a1")
    d = make_d([running], reports={"nuc": st(60, last_launch=now - 5), "scar": st(50), "acer": st(50)}, last_launch={"nuc": now - 5})
    ss = d.device_states(c, now)
    assert ss["nuc"]["pending_pct"] == 15, ss["nuc"]  # build launched 5 s ago, RAM not visible yet
    r = D.route(c, job("b2", typ="build"), ss, now, health=NOHEALTH)
    assert r["device"] == "scar", r  # 60 + 15 (new) + 15 (pending) = 90 >= 80
    assert "+15% pending" in " | ".join(r["parts"]), r["parts"]
    # job started 30 s ago (> settle_s 20) is visible in RAM already -> not counted again
    running["started"] = now - 30
    d.last_launch["nuc"] = now - 30
    ss = d.device_states(c, now)
    assert ss["nuc"]["pending_pct"] == 0, ss["nuc"]
    r = D.route(c, job("b2", typ="build"), ss, now, health=NOHEALTH)  # 60 + 15 = 75 < 80
    assert r["device"] == "nuc", r


def test_second_launch_uses_pending_projection_not_settle_wait():
    """F3-4: after a launch on nuc its RAM% is not in the reading yet; the projection counts it, so nuc can take a
    second job immediately when it still fits (no legacy settle wait) and a third overflows when it does not."""
    p = write_providers(TMP / "p_r8", 1000.0)
    c = make_cfg(p)
    c["max_builds"] = 5
    c["max_builds_per_game"] = 5
    j1, j2, j3 = job("a1", typ="build", queued_at=1), job("a2", typ="build", queued_at=2), job("a3", typ="build", queued_at=3)
    d = make_d([j1, j2, j3], reports={"nuc": st(40, last_launch=0.0), "scar": st(50), "acer": st(50)}, last_launch={"scar": 1000.0, "acer": 1000.0})
    with fake_time(1000.0):
        launched = [x["id"] for x in d.schedule(c)]
    # nuc: 40+15=55 (a1), then 40+15+15 pending=70 (a2), then 40+15+30 pending=85 >= 80 -> a3 overflows to scar
    assert launched == ["a1", "a2", "a3"], launched
    assert j1["device"] == "nuc" and j2["device"] == "nuc" and j3["device"] == "scar", (j1.get("device"), j2.get("device"), j3.get("device"))


def test_nuc_first_configurable_and_only_configured_devices():
    c = make_cfg(TMP / "p_r9", nuc_first=False)
    r = D.route(c, job("h", typ="build"), states3(), MON_0100, health=NOHEALTH)
    assert r["device"] == "scar", r
    # test-copy config has only nuc configured: overflow names scar/acer are ignored
    c2 = make_cfg(TMP / "p_r9", devices={"nuc": {"local": True, "ram_gate_pct": 80, "max_jobs": 2}})
    assert D.route_order(c2, job("h", typ="build")) == ["nuc"]
    r = D.route(c2, job("h", typ="build"), {"nuc": st(50)}, MON_0100, health=NOHEALTH)
    assert r["device"] == "nuc", r
    # legacy config without overflow_order falls back to difficulty_map
    c3 = make_cfg(TMP / "p_r9", devices={"nuc": {"ram_gate_pct": 80}, "scar": {"ram_gate_pct": 85}})
    c3.pop("overflow_order")
    c3["difficulty_map"] = {"hard": ["scar"], "easy": ["scar"]}
    assert D.route_order(c3, job("h", typ="build")) == ["nuc", "scar"]
    c3["nuc_first"] = False
    assert D.route_order(c3, job("h", typ="build")) == ["scar"]


def test_route_line_format():
    c = make_cfg(TMP / "p_line")
    s = states3(nuc=st(72), scar=st(online=False), acer=st(50))
    r = D.route(c, job("job-1", typ="build", difficulty="easy"), s, MON_0100, health=NOHEALTH)
    line = r["line"]
    rx = r"^ROUTE job-1 type=build prio=normal -> acer \| nuc ram 72% projected 87% >= 80 \| acer ram 50% projected 65% < 85 \| scar offline \| reason=ok$"
    assert re.match(rx, line), line
    # same states, hard job: the Acer is not in the order at all (R1-C C4)
    rh = D.route(c, job("job-3", typ="build", difficulty="hard"), s, MON_0100, health=NOHEALTH)
    assert re.match(r"^ROUTE job-3 type=build prio=normal -> none \| nuc ram 72% projected 87% >= 80 \| scar offline \| reason=no device room$", rh["line"]), rh["line"]
    r2 = D.route(c, job("job-2", typ="polish", prio="high"), states3(), MON_0100, health=NOHEALTH)
    assert re.match(r"^ROUTE job-2 type=polish prio=high -> nuc \| nuc ram 50% projected 60% < 80 \| scar ram 50% projected 60% < 85 \| reason=ok$", r2["line"]), r2["line"]


# ---- F3-6 provider health -------------------------------------------------------------------------------------
def test_providers_all_limited_holds_with_reason():
    p = write_providers(TMP / "p_all", MON_0100, ok=False, openkodo=(100, 40, 20), opencode=(0, 100, 30),
                        goat={"exceeded": True})
    c = make_cfg(p)
    h = D.provider_health(c, MON_0100)
    assert h["all_limited"] and not h["unknown"], h
    r = D.route(c, job("j", typ="coding"), states3(), MON_0100, health=h)
    assert r["device"] is None and r["held"] and r["hold_class"] == "limit", r
    assert r["reason"] == "all providers limited", r
    assert "| reason=all providers limited" in r["line"], r["line"]
    LOGS.clear()
    j = job("j", typ="coding")
    d = make_d([j], reports={"nuc": st(50), "scar": st(50), "acer": st(50)})
    with fake_time(MON_0100):
        launched = d.schedule(c)
    assert launched == [] and j["state"] == "queued", (launched, j["state"])
    assert j["hold_reason"] == "all providers limited" and j["hold_class"] == "limit", j
    assert any(l.startswith("ROUTE j ") and "reason=all providers limited" in l for l in LOGS), LOGS
    # second pass with the same decision does not spam ROUTE lines
    n1 = sum(1 for l in LOGS if l.startswith("ROUTE j "))
    with fake_time(MON_0100):
        d.schedule(c)
    assert sum(1 for l in LOGS if l.startswith("ROUTE j ")) == n1, LOGS


def test_providers_partial_limit_does_not_block():
    p = write_providers(TMP / "p_part", MON_0100, ok=False, openkodo=(100, 10, 10))
    c = make_cfg(p)
    h = D.provider_health(c, MON_0100)
    assert h["providers"]["openkodo"]["state"] == "limited" and not h["all_limited"], h
    r = D.route(c, job("j", typ="coding"), states3(), MON_0100, health=h)
    assert r["device"] == "nuc", r


def test_providers_missing_or_stale_unknown_logs_and_does_not_block():
    p = write_providers(TMP / "p_unk", MON_0100, stale=True)
    c = make_cfg(p)
    h = D.provider_health(c, MON_0100)
    assert h["unknown"] and not h["all_limited"], h
    p2 = write_providers(TMP / "p_miss", MON_0100, ok=False, missing=("openkodo", "opencode"))
    h2 = D.provider_health(make_cfg(p2), MON_0100)
    assert h2["unknown"] and not h2["all_limited"], h2
    LOGS.clear()
    j = job("j", typ="coding")
    d = make_d([j], reports={"nuc": st(50), "scar": st(50), "acer": st(50)})
    with fake_time(MON_0100):
        assert [x["id"] for x in d.schedule(c)] == ["j"]
    assert any("PROVIDER-HEALTH unknown" in l for l in LOGS), LOGS
    assert j["state"] == "running" and j["device"] == "nuc", j   # launched despite unknown files


def test_provider_goat_rules_and_limit_state_files():
    p = write_providers(TMP / "p_goat", MON_0100, ok=False, goat={"credits": 14.0})
    h = D.provider_health(make_cfg(p), MON_0100)
    assert h["providers"]["goat"]["state"] == "limited", h
    p2 = write_providers(TMP / "p_goat2", MON_0100, ok=False, goat={"forced": {"weekly": MON_0100 + 3600}})
    assert D.provider_health(make_cfg(p2), MON_0100)["providers"]["goat"]["state"] == "limited"
    # refusal-router limit-state files: all three -> all_limited even with ok usage files
    p3 = write_providers(TMP / "p_ls", MON_0100)
    (p3 / "limits").mkdir()
    for n in ("openkodo", "opencode_go", "commandcode"):
        (p3 / "limits" / f"limit-state-{n}.json").write_text(json.dumps({"until": MON_0100 + 600}), encoding="utf-8")
    h3 = D.provider_health(make_cfg(p3), MON_0100)
    assert h3["all_limited"], h3
    (p3 / "limits" / "limit-state-commandcode.json").write_text(json.dumps({"until": MON_0100 - 1}), encoding="utf-8")
    assert not D.provider_health(make_cfg(p3), MON_0100)["all_limited"]


def test_provider_health_disabled_switch():
    p = write_providers(TMP / "p_off", MON_0100, ok=False, openkodo=(100, 0, 0), opencode=(100, 0, 0), goat={"exceeded": True})
    c = make_cfg(p, provider_health_enabled=False)
    r = D.route(c, job("j", typ="coding"), states3(), MON_0100, health=None)
    assert r["device"] == "nuc", r


# ---- F3-7 retry classes ---------------------------------------------------------------------------------------
def test_classify_failure_classes():
    assert D.classify_failure("failed exit=1 (no output)") == "infra"
    assert D.classify_failure("worker died exit=137") == "infra"
    assert D.classify_failure("ssh failed to scar") == "infra"
    assert D.classify_failure("job vanished on worker") == "infra"
    assert D.classify_failure("stalled (no activity for 46 min)") == "infra"
    assert D.classify_failure("timeout") == "infra"
    assert D.classify_failure("scar offline") == "infra"
    assert D.classify_failure("failed exit=1", out="Error: HTTP 429 Too Many Requests") == "limit"
    assert D.classify_failure("failed exit=1", out="all providers limited") == "limit"
    assert D.classify_failure("provider limited, retry later") == "limit"
    assert D.classify_failure("quota exceeded") == "limit"
    assert D.classify_failure("gate failed: self-score 7/10 below 9") == "quality"
    assert D.classify_failure("gate fail: missing done.json") == "quality"
    assert set(D.FAILURE_CLASSES) == {"infra", "limit", "quality"}


def test_limit_retry_waits_and_does_not_count_attempts():
    p = write_providers(TMP / "p_lim", 2000.0)
    c = make_cfg(p)
    tmp_shared = TMP / "shared_lim"
    tmp_shared.mkdir(exist_ok=True)
    D.SHARED, D.PAUSED = tmp_shared, tmp_shared / "PAUSED"
    try:
        j = job("jl", typ="coding", state="running", device="nuc", key="jl__a1", counted_attempts=1, _counted_this_attempt=True)
        d = make_d([j])
        with fake_time(2000.0):
            d.requeue(c, j, "failed exit=1 (429 too many requests)", cls=D.classify_failure("failed exit=1", "429 too many requests"))
        assert j["state"] == "queued" and j["counted_attempts"] == 0, j  # refunded: limit never counts an attempt
        assert j["retry_class"] == "limit" and j["retry_not_before"] == 2000.0 + 600, j
        r = D.route(c, j, states3(), 2000.0 + 10, health=NOHEALTH)
        assert r["device"] is None and r["hold_class"] == "limit" and "provider limited" in r["reason"], r
        r = D.route(c, j, states3(), 2000.0 + 601, health=NOHEALTH)
        assert r["device"] == "nuc", r  # eligible again after limit_retry_s
    finally:
        D.SHARED, D.PAUSED = Path(r"C:\AI\shared\jobs-tune"), Path(r"C:\AI\shared\jobs-tune\PAUSED")


def test_infra_retry_moves_to_another_device():
    p = write_providers(TMP / "p_inf", 2000.0)
    c = make_cfg(p)
    tmp_shared = TMP / "shared_inf"
    tmp_shared.mkdir(exist_ok=True)
    D.SHARED, D.PAUSED = tmp_shared, tmp_shared / "PAUSED"
    try:
        j = job("ji", typ="build", state="running", device="nuc", key="ji__a1", counted_attempts=1, _counted_this_attempt=True)
        d = make_d([j])
        with fake_time(2000.0):
            d.requeue(c, j, "failed exit=1 (no output)", cls="infra")
        assert j["state"] == "queued" and j["counted_attempts"] == 1 and j["avoid"]["nuc"] == 2060.0, j
        r = D.route(c, j, states3(), 2000.0 + 5, health=NOHEALTH)
        assert r["device"] == "scar" and "avoided after infra failure" in " | ".join(r["parts"]), r
        # after infra_avoid_s the NUC is allowed again and wins (nuc first)
        r = D.route(c, j, states3(), 2061.0, health=NOHEALTH)
        assert r["device"] == "nuc", r
        # when no other device is online the avoided device waits instead of retrying immediately
        s = states3(scar=st(online=False), acer=st(online=False))
        r = D.route(c, j, s, 2000.0 + 5, health=NOHEALTH)
        assert r["device"] is None and "avoided" in r["line"], r
    finally:
        D.SHARED, D.PAUSED = Path(r"C:\AI\shared\jobs-tune"), Path(r"C:\AI\shared\jobs-tune\PAUSED")


def test_infra_requeue_counts_towards_max_attempts():
    p = write_providers(TMP / "p_inf2", 2000.0)
    c = make_cfg(p)
    tmp_shared = TMP / "shared_inf2"
    tmp_shared.mkdir(exist_ok=True)
    D.SHARED, D.PAUSED = tmp_shared, tmp_shared / "PAUSED"
    try:
        j = job("jf", typ="coding", state="running", device="scar", key="jf__a1", counted_attempts=2, _counted_this_attempt=True)
        d = make_d([j])
        with fake_time(2000.0):
            d.requeue(c, j, "stalled (no activity for 46 min)", cls="infra")
        assert j["state"] == "failed" and j["retry_class"] == "infra", j
        # quality keeps the legacy counted behaviour (the real fix loop is in review(), covered by test_batch_a)
        j2 = job("jq", typ="coding", state="running", device="nuc", key="jq__a1", counted_attempts=1, _counted_this_attempt=True)
        d2 = make_d([j2])
        with fake_time(2000.0):
            d2.requeue(c, j2, "gate failed: self-score 7/10", cls="quality")
        assert j2["state"] == "queued" and j2["counted_attempts"] == 1 and j2["retry_class"] == "quality", j2
    finally:
        D.SHARED, D.PAUSED = Path(r"C:\AI\shared\jobs-tune"), Path(r"C:\AI\shared\jobs-tune\PAUSED")


def test_collect_uses_limit_class_for_429_output():
    # classify_failure is what collect() passes to requeue(); assert the out-text path used there
    out = "started job\nError 429: rate limit from provider\n"
    assert D.classify_failure("failed exit=1", out) == "limit"
    assert D.classify_failure("failed exit=1", "") == "infra"


# ---- E-6 peak ------------------------------------------------------------------------------------------------
def test_peak_windows_and_pt_equivalence():
    c = make_cfg(TMP / "p_pk")
    assert D.is_peak(MON_0100, c) is True          # Sunday 17:00 PST
    assert D.is_peak(MON_0200, c) is True
    assert D.is_peak(MON_0400, c) is False         # window end 04:00 UTC = 20:00 PST
    assert D.is_peak(MON_0700, c) is True          # 22:00-02:00 PST window
    assert D.is_peak(FRI_0959, c) is True
    assert D.is_peak(FRI_1000, c) is False         # Friday 02:00 PST end
    assert D.is_peak(FRI_2300, c) is False         # Friday 15:00 PST
    assert D.is_peak(SAT_0200, c) is False         # Saturday
    assert D.is_peak(SUN_0200, c) is False         # Sunday
    assert D.is_peak(utc(2026, 12, 20, 23, 0), c) is False   # Sunday 15:00 PST
    assert D.is_peak(utc(2026, 12, 21, 1, 0), c) is True     # Sunday 17:00 PST = Monday 01:00 UTC
    assert D.offpeak_fraction(MON_0300, 120, c) == 0.5, D.offpeak_fraction(MON_0300, 120, c)  # 60 peak + 60 off
    assert D.offpeak_fraction(SAT_0200, 120, c) == 1.0


def test_peak_hold_on_off_and_heavy_only():
    p = write_providers(TMP / "p_ph", MON_0200)
    c_on = make_cfg(p, peak_hold_enabled=True)
    c_off = make_cfg(p)  # DEFAULT FALSE
    assert c_off["peak_hold_enabled"] is False and D.DEFAULT_CFG["peak_hold_enabled"] is False
    build = job("b", typ="build")
    held, why = D.peak_hold(build, c_on, MON_0200)
    assert held and "peak hold" in why, why
    assert D.peak_hold(build, c_off, MON_0200) == (False, "peak_hold_enabled=false")
    for typ in ("design", "prototype", "polish"):
        assert D.peak_hold(job("h", typ=typ), c_on, MON_0200)[0] is True, typ
    for typ in ("packaging", "writing", "research", "coding", "review", "ops"):
        assert D.peak_hold(job("n", typ=typ), c_on, MON_0200)[0] is False, typ
    assert D.peak_hold(build, c_on, utc(2026, 12, 19, 2, 0))[0] is False   # Saturday
    assert D.peak_hold(job("u", typ="build", urgent=True), c_on, MON_0200)[0] is False   # urgent: yes
    # tuning job (hard, no kind) is coding -> never held
    t = D.make_job("20261216-223846-batchC-1-x__a1", "x", brief("t", "BATCH C1 - routing core"), c_on)
    assert D.peak_hold(t, c_on, MON_0200)[0] is False


def test_peak_70pct_rule():
    c = make_cfg(TMP / "p_p70", peak_hold_enabled=True,
                 expected_minutes={"design": 25, "prototype": 45, "build": 200, "polish": 60, "default": 30})
    # Monday 09:00 UTC: 60 min left in the 06:00-10:00 window, then off-peak. 200 min -> 140/200 = 70.0% -> allowed
    assert D.offpeak_fraction(MON_0900, 200, c) == 0.7, D.offpeak_fraction(MON_0900, 200, c)
    assert D.peak_hold(job("b", typ="build"), c, MON_0900)[0] is False
    c2 = make_cfg(TMP / "p_p70b", peak_hold_enabled=True,
                  expected_minutes={"build": 199, "default": 30})
    assert D.peak_hold(job("b", typ="build"), c2, MON_0900)[0] is True   # 139/199 = 69.8% < 70%
    c3 = make_cfg(TMP / "p_p70c", peak_hold_enabled=True, expected_minutes={"build": 121, "default": 30})
    assert D.peak_hold(job("b", typ="build"), c3, MON_0900)[0] is True   # 61/121 = 50%
    # at 03:00 UTC a 200 min build also runs into the 06:00-10:00 window: 80 min peak -> 60% -> held
    c4 = make_cfg(TMP / "p_p70d", peak_hold_enabled=True, expected_minutes={"build": 200, "default": 30})
    assert D.offpeak_fraction(MON_0300, 200, c4) == 0.6
    assert D.peak_hold(job("b", typ="build"), c4, MON_0300)[0] is True


def test_peak_schedule_holds_heavy_but_starts_light_and_urgent():
    p = write_providers(TMP / "p_ps", MON_0200)
    c = make_cfg(p, peak_hold_enabled=True)
    heavy = job("hvy", typ="build", queued_at=1)
    light = job("lgt", typ="coding", queued_at=2)
    urg = job("urg", typ="polish", urgent=True, queued_at=3)
    d = make_d([heavy, light, urg], reports={"nuc": st(50), "scar": st(50), "acer": st(50)})
    with fake_time(MON_0200):
        launched = [x["id"] for x in d.schedule(c)]
    assert launched == ["lgt", "urg"], launched            # peak hold skips the build, lighter + urgent start
    assert heavy["state"] == "queued" and "peak hold" in heavy["hold_reason"], heavy
    assert heavy["hold_class"] == "peak"
    assert any(l.startswith("ROUTE hvy ") and "-> none" in l and "reason=peak hold" in l for l in LOGS), LOGS
    # off-peak the same build starts
    with fake_time(SAT_0200):
        heavy["queued_at"] = 0
        d.reports["nuc"]["ram"] = 50
        d.last_launch = {}
        launched = [x["id"] for x in d.schedule(c)]
    assert launched == ["hvy"], launched


# ---- compatibility / schedule ordering / ROUTE-before-START --------------------------------------------------
def test_schedule_priority_order_then_fifo():
    p = write_providers(TMP / "p_ord", 1000.0)
    c = make_cfg(p)
    jobs = [job("n1", typ="coding", prio="normal", queued_at=1), job("l1", typ="coding", prio="low", queued_at=2),
            job("h1", typ="coding", prio="high", queued_at=5), job("n2", typ="coding", prio="normal", queued_at=3),
            job("h2", typ="coding", prio="high", queued_at=4)]
    for n in c["devices"]:
        c["devices"][n]["max_jobs"] = 10
    d = make_d(jobs, reports={"nuc": st(50), "scar": st(50), "acer": st(50)})
    with fake_time(1000.0):
        launched = [x["id"] for x in d.schedule(c)]
    assert launched == ["h2", "h1", "n1", "n2", "l1"], launched


def test_schedule_tuning_jobs_unaffected_by_peak_and_routing():
    """batchB-*/batchD-*/batchC-* style tuning jobs: difficulty hard, no kind, no game header."""
    p = write_providers(TMP / "p_tun", MON_0200)
    c = make_cfg(p, peak_hold_enabled=True)
    c["devices"] = {"nuc": {"local": True, "ram_gate_pct": 80, "max_jobs": 2, "ram_gb": 16},
                    "scar": {"ssh": "scar", "ram_gate_pct": 85}, "acer": {"ssh": "acer", "ram_gate_pct": 85}}
    jobs = [D.make_job(n, n, brief(n, "BATCH D2 - laptop runners", "kind: coding" if i else ""), c)
            for i, n in enumerate(["20261216-223846-batchD-2-runners__a1", "20261216-223846-batchC-1-routing-core__a1"])]
    jobs[0]["queued_at"], jobs[1]["queued_at"] = 1, 2
    d = make_d(jobs, reports={"nuc": st(50), "scar": st(50), "acer": st(50)})
    with fake_time(MON_0200):
        launched = [x["id"] for x in d.schedule(c)]
    assert launched == [jobs[0]["id"], jobs[1]["id"]], launched
    for j in jobs:
        assert D.job_type(j, c) == "coding" and j["is_build"] is False and not j.get("hold_reason"), j
        assert j["device"] == "nuc", j


def test_every_start_has_route_line_just_before_it():
    p = write_providers(TMP / "p_rl", 1000.0)
    c = make_cfg(p)
    c["max_builds"] = 5
    c["max_builds_per_game"] = 5
    jobs = [job("s1", typ="build", queued_at=1, history=[], attempts=[]),
            job("s2", typ="coding", queued_at=2, history=[], attempts=[])]
    d = make_d(jobs, reports={"nuc": st(30), "scar": st(50), "acer": st(50)}, real_launch=True)
    d.launch = types.MethodType(D.D.launch, d)
    orig_push, orig_slack, orig_shared, orig_paused = D.push_brief, D.slack, D.SHARED, D.PAUSED
    D.push_brief = lambda *a, **k: True
    D.slack = lambda *a, **k: None
    D.SHARED, D.PAUSED = TMP / "shared_rl", TMP / "shared_rl" / "PAUSED"
    (TMP / "shared_rl").mkdir(exist_ok=True)
    LOGS.clear()
    try:
        with fake_time(1000.0):
            launched = d.schedule(c)
            assert [x["id"] for x in launched] == ["s1", "s2"], launched
            # second job: first one just launched on nuc (inside settle_s) so its RAM% is pending
            lines = [l for l in LOGS if l.startswith("ROUTE ") or l.startswith("START ")]
            starts = [i for i, l in enumerate(lines) if l.startswith("START ")]
            assert len(starts) == 2, lines
            for idx in starts:
                assert idx > 0 and lines[idx - 1].startswith("ROUTE "), lines
                jid = lines[idx].split()[1]
                assert lines[idx - 1].split()[1] == jid, lines
                assert re.match(r"^ROUTE \S+ type=\S+ prio=\S+ -> (nuc|scar|acer) \| .+ \| reason=", lines[idx - 1]), lines[idx - 1]
            # the second START must show the pending RAM% from the first launch (settle window)
            assert "pending" in lines[starts[1] - 1], lines
            # every job launched exactly once now
            assert all(j["state"] == "running" for j in jobs)
    finally:
        D.push_brief, D.slack, D.SHARED, D.PAUSED = orig_push, orig_slack, orig_shared, orig_paused


def test_hold_reason_written_to_status_and_no_internal_keys():
    p = write_providers(TMP / "p_stat", MON_0100, ok=False, openkodo=(100, 0, 0), opencode=(100, 0, 0), goat={"exceeded": True})
    c = make_cfg(p)
    j = job("hs", typ="coding")
    d = make_d([j], reports={"nuc": st(50), "scar": st(50), "acer": st(50)})
    seen = []
    d.jstatus = lambda x: seen.append(dict(x))
    with fake_time(MON_0100):
        assert d.schedule(c) == []
    assert seen and seen[-1].get("hold_reason") == "all providers limited" and seen[-1].get("hold_class") == "limit", seen[-1:]
    assert "_route_res" not in j, j.keys()
    # after the hold clears the job launches and no internal key leaks into the job dict
    write_providers(TMP / "p_stat", MON_0100, ok=True)
    d.reports["nuc"]["ram"] = 50
    with fake_time(MON_0100):
        assert [x["id"] for x in d.schedule(c)] == ["hs"]
    assert "_route_res" not in j and "hold_reason" not in j and "hold_class" not in j, j.keys()


def test_laptop_cross_overflow_and_running_job_during_peak():
    c = make_cfg(TMP / "p_x", peak_hold_enabled=True)
    s = states3(nuc=st(79), scar=st(80), acer=st(50))          # nuc 79+15=94 >= 80; scar 80+15=95 >= 85; acer ok
    # R1-C C4: no laptop-to-laptop overflow may put a hard job on the Acer -> it waits (held, capacity)
    r = D.route(c, job("h", typ="build", difficulty="hard"), s, SAT_0200, health=NOHEALTH)
    assert r["device"] is None and r["held"] and r["hold_class"] == "capacity", r
    r = D.route(c, job("e", typ="build", difficulty="easy"), s, SAT_0200, health=NOHEALTH)
    assert r["device"] == "acer", r
    s = states3(nuc=st(79), scar=st(50), acer=st(84))          # nuc 79+2=81 >= 80; acer 84+2=86 >= 85 -> easy goes to scar
    assert D.route(c, job("e", typ="writing", difficulty="easy"), s, SAT_0200, health=NOHEALTH)["device"] == "scar"
    # a heavy job already running during peak is never requeued/held by schedule()
    run = job("rb", typ="build", state="running", device="nuc", key="rb__a1", started=MON_0200 - 300)
    q = job("qb", typ="build")
    p = write_providers(TMP / "p_x", MON_0200)
    c = make_cfg(p, peak_hold_enabled=True)
    d = make_d([run, q], reports={"nuc": st(50), "scar": st(50), "acer": st(50)})
    with fake_time(MON_0200):
        assert d.schedule(c) == []
    assert run["state"] == "running" and run["device"] == "nuc" and "hold_reason" not in run, run
    assert q["state"] == "queued" and q["hold_class"] == "peak", q


def test_repo_test_config_keys_are_known_and_safe():
    """The shipped test config.json may only use keys DEFAULT_CFG knows (a typo would silently do nothing) and must
    keep the C1 switches safe for the running tuning jobs."""
    conf = json.loads((DISP_DIR / "config.json").read_text(encoding="utf-8-sig"))
    unknown = [k for k in conf if k not in D.DEFAULT_CFG]
    assert not unknown, unknown
    assert set(conf["devices"]) == {"nuc"}, conf["devices"]      # test copy: nuc only, no laptop ssh from the NUC
    assert conf["peak_hold_enabled"] is False
    assert conf["provider_health_enabled"] is True and conf["nuc_first"] is True
    for k in ("ram_cost_pct", "reserve_gb", "overflow_order", "expected_minutes", "limit_retry_s", "infra_avoid_s",
              "provider_stale_s", "provider_files", "limit_state_dir"):
        assert k in conf, k
    for t in D.JOB_TYPES:
        assert t in conf["ram_cost_pct"] and t in conf["expected_minutes"], t


def test_route_replay_tool_matches_fixture():
    tool = REPO_TUNE / "tools" / "route-replay.py"
    fixture = REPO_TUNE / "tools" / "fixtures" / "route-fixture-20261216.json"
    assert tool.exists(), tool
    out = subprocess.run([sys.executable, str(tool), str(fixture)], capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr[-2000:] + out.stdout[-2000:]
    tail = out.stdout.strip().splitlines()[-6:]
    joined = "\n".join(tail)
    assert "match" in joined.lower(), joined
    assert "100.0%" in joined or "35/35" in joined, joined


def test_legacy_single_device_config_behaves_as_before():
    tmp = TMP / "cfg_legacy"
    tmp.mkdir(exist_ok=True)
    legacy = {"enabled": True, "settle_s": 20, "devices": {"nuc": {"local": True, "ram_gate_pct": 80, "max_jobs": 2}},
              "primary": "nuc", "difficulty_map": {"hard": ["nuc"], "easy": ["nuc"]}, "max_retries": 2,
              "max_attempts": 2, "max_builds": 2, "max_builds_per_game": 1}
    D.BASE, D.CFGF = tmp, tmp / "config.json"
    (tmp / "config.json").write_text(json.dumps(legacy), encoding="utf-8-sig")
    c = D.cfg()
    assert c["ram_cost_pct"]["build"] == 15 and c["peak_hold_enabled"] is False and c["reserve_gb"] == 2.0, c
    assert D.route_order(c, job("h", typ="build")) == ["nuc"]
    r = D.route(c, job("h", typ="build"), {"nuc": st(50)}, MON_0100, health=NOHEALTH)
    assert r["device"] == "nuc", r


TESTS = [
    test_headers_type_priority_urgent_parsed,
    test_job_type_fallbacks_and_tuning_not_heavy,
    test_queue_key_priority_then_fifo,
    test_route_nuc_first,
    test_route_nuc_over_80_hard_to_scar_easy_to_acer,
    test_route_scar_full_or_offline_hard_queues_easy_gets_acer,
    test_route_all_full_or_offline_queues,
    test_projected_ram_blocks_and_passes,
    test_ram_cost_table_and_default,
    test_reserve_gb_blocks_small_device,
    test_pending_settle_window_counts_new_launches,
    test_second_launch_uses_pending_projection_not_settle_wait,
    test_nuc_first_configurable_and_only_configured_devices,
    test_route_line_format,
    test_providers_all_limited_holds_with_reason,
    test_providers_partial_limit_does_not_block,
    test_providers_missing_or_stale_unknown_logs_and_does_not_block,
    test_provider_goat_rules_and_limit_state_files,
    test_provider_health_disabled_switch,
    test_classify_failure_classes,
    test_limit_retry_waits_and_does_not_count_attempts,
    test_infra_retry_moves_to_another_device,
    test_infra_requeue_counts_towards_max_attempts,
    test_collect_uses_limit_class_for_429_output,
    test_peak_windows_and_pt_equivalence,
    test_peak_hold_on_off_and_heavy_only,
    test_peak_70pct_rule,
    test_peak_schedule_holds_heavy_but_starts_light_and_urgent,
    test_schedule_priority_order_then_fifo,
    test_schedule_tuning_jobs_unaffected_by_peak_and_routing,
    test_every_start_has_route_line_just_before_it,
    test_hold_reason_written_to_status_and_no_internal_keys,
    test_laptop_cross_overflow_and_running_job_during_peak,
    test_repo_test_config_keys_are_known_and_safe,
    test_route_replay_tool_matches_fixture,
    test_legacy_single_device_config_behaves_as_before,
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
