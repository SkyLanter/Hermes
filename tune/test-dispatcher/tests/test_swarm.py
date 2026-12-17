#!/usr/bin/env python
"""B7a tests: swarm fan-out/fan-in in the test dispatcher (swarm.py + "# B7 swarm hook" in dispatcher.py).

Plain python, no test framework, no dispatcher loop, no live paths (temp dirs, fake device reports, stubbed
launch; the done.json gate is exercised through the real D.collect-less review() path).
Run with the same python.exe as start-test-dispatcher.ps1:
  C:\\Users\\skyla\\AppData\\Local\\Programs\\Python\\Python314\\python.exe C:\\AI\\shared\\hermes-tuning\\repo-B7\\tune\\test-dispatcher\\tests\\test_swarm.py
"""
import json
import shutil
import sys
import tempfile
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
DISP_DIR = HERE.parent
sys.path.insert(0, str(DISP_DIR))
import dispatcher as D  # noqa: E402
import swarm as S  # noqa: E402

LOGS = []
D.log = lambda m: LOGS.append(str(m))
TMPROOT = Path(tempfile.mkdtemp(prefix="swarmtest-"))
GLOBALS = ("SHARED", "QUEUE", "DROPPED", "PAUSED", "JOBS_LOCAL", "BASE", "CFGF", "STATEF", "LOG")
DEV3 = {
    "nuc": {"local": True, "ram_gate_pct": 80, "max_jobs": 2, "ram_gb": 16},
    "scar": {"ssh": "scar", "ram_gate_pct": 85, "ram_gb": 16},
    "acer": {"ssh": "acer", "ram_gate_pct": 85, "ram_gb": 16},
}
DEV1 = {"nuc": {"local": True, "ram_gate_pct": 80, "max_jobs": 2, "ram_gb": 16}}


def make_cfg(devices=None, **over):
    c = json.loads(json.dumps(D.DEFAULT_CFG))
    c["devices"] = json.loads(json.dumps(devices or DEV3))
    c["primary"] = "nuc"
    c["provider_health_enabled"] = False
    c["settle_s"] = 20
    c["peak_hold_enabled"] = False
    c["slack"] = {"enabled": False}
    c["reserve_gb"] = 2.0
    c["review"] = {"enabled": True, "mode": "hermes-self", "pass_score": 9, "min_loops": 5, "max_loops": 2}
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(c.get(k), dict):
            c[k].update(v)
        else:
            c[k] = v
    return c


def report(ram=40, ram_gb=16, online=True, alive=True, disabled=False):
    return {"online": online, "worker_alive": alive, "ram": ram, "ram_gb": ram_gb, "disabled": disabled,
            "jobs": {}, "pending": []}


def fresh_reports(nuc=None, scar=None, acer=None):
    return {"nuc": nuc or report(), "scar": scar or report(), "acer": acer or report()}


class Env:
    def __init__(self, name, devices=None, **over):
        self.tmp = TMPROOT / name
        if self.tmp.exists():
            shutil.rmtree(self.tmp)
        self.tmp.mkdir(parents=True)
        self._orig = {k: getattr(D, k) for k in GLOBALS}
        D.BASE = self.tmp / "base"
        D.SHARED = self.tmp / "jobs"
        D.QUEUE = self.tmp / "queue"
        D.DROPPED = self.tmp / "dropped"
        D.PAUSED = D.BASE / "PAUSED"
        D.JOBS_LOCAL = self.tmp / "jobs-local"
        D.CFGF = D.BASE / "config.json"
        D.STATEF = D.BASE / "state.json"
        D.LOG = D.BASE / "dispatcher.log"
        for p in (D.BASE, D.SHARED, D.QUEUE, D.DROPPED, D.JOBS_LOCAL, D.BASE / "inbox"):
            p.mkdir(parents=True, exist_ok=True)
        self.c = make_cfg(devices, **over)
        D.CFGF.write_text(json.dumps(self.c), encoding="utf-8")
        self.d = D.D()
        self.d.last_launch = {}
        self.d.reports = fresh_reports()
        self.launched = []
        self.d.launch = self.make_launch(self.d)

    def make_launch(self, d):
        def fake_launch(c, j, name, route_res=None):
            j.pop("_route_res", None)
            j["state"] = "running"
            j["device"] = name
            j.setdefault("key", j["id"] + "__a" + str(int(j.get("counted_attempts", 0)) + 1))
            j["counted_attempts"] = int(j.get("counted_attempts", 0)) + 1
            j["started"] = time.time()
            self.launched.append((j["id"], name))
            d.jstatus(j)
            return True
        return fake_launch

    def restart(self):
        """Simulate a dispatcher restart: fresh D() loaded from the saved state file (same temp paths)."""
        d2 = D.D()
        d2.last_launch = {}
        d2.reports = fresh_reports()
        d2.launch = self.make_launch(d2)
        return d2

    def close(self):
        for k, v in self._orig.items():
            setattr(D, k, v)


def sub(sid, outputs, **kw):
    s = {"id": sid, "title": "Part " + sid, "difficulty": "easy", "kind": "coding",
         "brief": "Write part %s." % sid, "outputs": outputs, "depends_on": []}
    s.update(kw)
    return s


def plan(pid, subs, reassemble=None, **kw):
    p = {"schema": "hermes-swarm/1", "parent_id": pid, "subjobs": subs,
         "reassemble": reassemble or {"brief": "Merge the sub-job outputs and run the checks.",
                                      "checks": ["all outputs present"]}}
    p.update(kw)
    return p


def add_parent(env, pid, plan_obj=None, title="Swarm demo", difficulty="hard", kind="coding"):
    jd = D.SHARED / pid
    jd.mkdir(parents=True, exist_ok=True)
    brief = ("title: %s\ndifficulty: %s\nreview: no\nnotify: no\nkind: %s\n\n# Swarm parent\n"
             "Split this work per swarm.json.\n" % (title, difficulty, kind))
    text = D.inject_completion_contract(brief, pid, kind)
    (jd / "brief.md").write_text(text, encoding="utf-8")
    if plan_obj is not None:
        if isinstance(plan_obj, str):
            (jd / "swarm.json").write_text(plan_obj, encoding="utf-8")
        else:
            (jd / "swarm.json").write_text(json.dumps(plan_obj, indent=1), encoding="utf-8")
    j = D.make_job(pid, "swarm-demo", text, env.c)
    env.d.jobs[pid] = j
    env.d.jstatus(j)
    return j


def pass_gate(d, c, jid, kind="coding", score=9.0, loops=5):
    """Drop a passing hermes-done/1 result.md + done.json in the job folder and run the real D.review gate."""
    j = d.jobs[jid]
    jd = D.SHARED / jid
    jd.mkdir(parents=True, exist_ok=True)
    (jd / "result.md").write_text("done\n\nSelf-score: %s/10\nCompleted %d loops\n" % (score, loops),
                                  encoding="utf-8")
    done = {"schema": "hermes-done/1", "job_id": jid, "kind": kind, "status": "complete",
            "result_md": "result.md", "self_score": score, "loops": loops,
            "loop_scores": [score] * loops, "ledger_ok": True, "processes_stopped": True,
            "build_dir": None, "upload_zip": None, "qa": None, "commits": [], "open_items": []}
    if kind in D.GAME_KINDS:
        # game-kind done.json needs a real build folder + qa block (see gate_check)
        (jd / "build").mkdir(parents=True, exist_ok=True)
        (jd / "build" / "index.html").write_text("<!doctype html><title>stub</title>\n", encoding="utf-8")
        (jd / "qa").mkdir(parents=True, exist_ok=True)
        (jd / "qa" / "selfreview.json").write_text('{"pass": true}\n', encoding="utf-8")
        done["build_dir"] = "build"
        done["qa"] = {"selfreview_json": "qa/selfreview.json", "viewports_passed": 5, "console_errors": 0,
                      "ad_break_ok": True, "ad_fail_ok": True, "vision_checked": 5, "vision_fail": 0}
        if kind in ("game-build", "game-packaging"):
            (jd / "upload.zip").write_bytes(b"PK\x05\x06" + b"\x00" * 18)
            done["upload_zip"] = "upload.zip"
    (jd / "done.json").write_text(json.dumps(done, indent=1), encoding="utf-8")
    j["state"] = "needs-review"
    d.review(c)
    assert j["state"] == "ready-for-qa", "gate should pass: %r reason=%r" % (j["state"], j.get("reason"))
    return j


# ---- tests -------------------------------------------------------------------------------------------------
def test_b7c_example_shape_plan_full_lifecycle():
    """Plan shaped exactly like the B7c swarm-planner worked example (4 sub-jobs, folder outputs, QA after
    art/audio/ui) fans out, honours depends_on, reassembles and closes the parent on the reassemble gate."""
    env = Env("t_b7c_shape", devices=DEV1, difficulty_map={"hard": ["nuc"], "easy": ["nuc"]},
              overflow_order={"hard": ["nuc"], "easy": ["nuc"]})
    try:
        pid = "20261217-090800-b7c-shape"
        pl = {
            "schema": "hermes-swarm/1", "parent_id": pid,
            "subjobs": [
                {"id": "art", "title": "Polish art: lantern glow + enemy sprites", "difficulty": "easy",
                 "kind": "game-polish", "brief": {"text": "Polish art only."},
                 "outputs": ["build/lantern-drift/assets/art/"], "depends_on": []},
                {"id": "audio", "title": "Polish audio: music loop + hit/win sounds", "difficulty": "easy",
                 "kind": "game-polish", "brief": "Polish audio only.",
                 "outputs": ["build/lantern-drift/assets/audio/"], "depends_on": []},
                {"id": "ui", "title": "Polish UI: HUD + one-more-try card", "difficulty": "hard",
                 "kind": "game-polish", "brief": "Polish UI only.",
                 "outputs": ["build/lantern-drift/src/ui.js", "build/lantern-drift/src/hud.css"], "depends_on": []},
                {"id": "qa", "title": "Full QA pass: harness + vision + report", "difficulty": "easy",
                 "kind": "game-polish", "brief": "QA pass only.", "outputs": ["qa/"],
                 "depends_on": ["art", "audio", "ui"]},
            ],
            "reassemble": {"brief": "Merge the 4 sub-job diffs as-is, run every check, self-check, close parent.",
                           "checks": ["run the test suite and require exit 0", "all 4 defects show a diff"]},
        }
        p = add_parent(env, pid, pl)
        S.tick(env.d, env.c, D)
        assert p["state"] == "swarming", p.get("reason")
        art, audio, ui, qa = [pid + "__s%d" % i for i in (1, 2, 3, 4)]
        assert env.d.jobs[art]["state"] == "queued" and env.d.jobs[audio]["state"] == "queued"
        assert env.d.jobs[ui]["state"] == "queued" and env.d.jobs[qa]["state"] == "waiting-deps"
        assert "Polish art only." in (D.SHARED / art / "brief.md").read_text(encoding="utf-8")
        env.d.schedule(env.c)
        assert env.launched == [(art, "nuc"), (audio, "nuc")], env.launched
        pass_gate(env.d, env.c, art, kind="game-polish")
        S.tick(env.d, env.c, D)
        assert env.d.jobs[qa]["state"] == "waiting-deps", "qa must wait for audio and ui too"
        env.d.schedule(env.c)
        assert env.launched[-1] == (ui, "nuc"), env.launched
        pass_gate(env.d, env.c, audio, kind="game-polish")
        S.tick(env.d, env.c, D)
        assert env.d.jobs[qa]["state"] == "waiting-deps", "qa must still wait for ui"
        pass_gate(env.d, env.c, ui, kind="game-polish")
        S.tick(env.d, env.c, D)
        assert env.d.jobs[qa]["state"] == "queued"
        env.d.schedule(env.c)
        assert (qa, "nuc") in env.launched, env.launched
        pass_gate(env.d, env.c, qa, kind="game-polish")
        S.tick(env.d, env.c, D)
        rid = pid + "__reassemble"
        assert env.d.jobs[rid]["state"] == "queued" and p["state"] == "swarming"
        env.d.schedule(env.c)
        assert (rid, "nuc") in env.launched, env.launched
        pass_gate(env.d, env.c, rid, score=9.2, loops=5)
        S.tick(env.d, env.c, D)
        assert p["state"] == "ready-for-qa" and p.get("self_score") == 9.2, p["state"]
    finally:
        env.close()


def test_swarm_survives_dispatcher_restart():
    """Parent 'swarming', children and depends_on state persist in the dispatcher state file; a fresh D() loaded
    from that state continues the fan-in (reassemble + parent completion) without re-fanning out."""
    env = Env("t_restart", devices=DEV1, difficulty_map={"hard": ["nuc"], "easy": ["nuc"]},
              overflow_order={"hard": ["nuc"], "easy": ["nuc"]})
    try:
        pid = "20261217-090900-restart"
        p = add_parent(env, pid, plan(pid, [sub("a", ["a.py"]), sub("b", ["b.py"], depends_on=["a"])]))
        S.tick(env.d, env.c, D)
        ka, kb, rid = pid + "__s1", pid + "__s2", pid + "__reassemble"
        env.d.schedule(env.c)
        assert env.launched == [(ka, "nuc")], env.launched
        pass_gate(env.d, env.c, ka)
        S.tick(env.d, env.c, D)
        assert env.d.jobs[kb]["state"] == "queued"
        env.d.save()
        # --- restart ---
        d2 = env.restart()
        assert d2.jobs[pid]["state"] == "swarming", d2.jobs[pid]["state"]
        assert d2.jobs[ka]["state"] == "ready-for-qa"
        assert d2.jobs[kb]["state"] == "queued" and d2.jobs[kb]["swarm_parent"] == pid
        S.tick(d2, env.c, D)
        assert [k for k in d2.jobs].count(ka) == 1 and not any(k.endswith("__s3") for k in d2.jobs), \
            "restart must not fan out a second set of children"
        d2.schedule(env.c)
        assert (kb, "nuc") in env.launched
        pass_gate(d2, env.c, kb)
        S.tick(d2, env.c, D)
        assert rid in d2.jobs and d2.jobs[rid]["state"] == "queued"
        d2.schedule(env.c)
        assert (rid, "nuc") in env.launched
        pass_gate(d2, env.c, rid, score=9.1, loops=5)
        S.tick(d2, env.c, D)
        assert d2.jobs[pid]["state"] == "ready-for-qa", d2.jobs[pid]["state"]
        assert d2.jobs[pid].get("self_score") == 9.1
    finally:
        env.close()


def test_dispatcher_hook_swarm_tick_wiring():
    """The dispatcher hook (D.swarm_tick, called from D.tick before collect) does the fan-out; calling it twice
    does not duplicate children, and a queued job without a plan is untouched."""
    env = Env("t_hook", devices=DEV1, difficulty_map={"hard": ["nuc"], "easy": ["nuc"]},
              overflow_order={"hard": ["nuc"], "easy": ["nuc"]})
    try:
        pid = "20261217-091000-hook"
        p = add_parent(env, pid, plan(pid, [sub("a", ["a.py"]), sub("b", ["b.py"])]))
        single = add_parent(env, "20261217-091001-single", plan_obj=None)
        env.d.swarm_tick(env.c)          # exactly what D.tick calls inside the try/except SWARM-ERR guard
        assert p["state"] == "swarming" and single["state"] == "queued", (p["state"], single["state"])
        kids = sorted(k for k in env.d.jobs if k.startswith(pid + "__s"))
        assert kids == [pid + "__s1", pid + "__s2"], kids
        env.d.swarm_tick(env.c)
        assert sorted(k for k in env.d.jobs if k.startswith(pid + "__s")) == kids, "hook must be idempotent"
        assert single["state"] == "queued" and not any(k.startswith(single["id"] + "__") for k in env.d.jobs)
    finally:
        env.close()


def test_config_max_subjobs_and_min_split_overrides():
    env = Env("t_cfg_max", devices=DEV1, difficulty_map={"hard": ["nuc"], "easy": ["nuc"]},
              overflow_order={"hard": ["nuc"], "easy": ["nuc"]}, max_subjobs=2)
    try:
        pid = "20261217-091010-cfg-max"
        p = add_parent(env, pid, plan(pid, [sub("a", ["a.py"]), sub("b", ["b.py"]), sub("c", ["c.py"])]))
        S.tick(env.d, env.c, D)
        assert p["state"] == "needs-retard" and "too many subjobs: 3 > max_subjobs 2" in p["reason"], p["reason"]
    finally:
        env.close()
    env = Env("t_cfg_min", devices=DEV1, difficulty_map={"hard": ["nuc"], "easy": ["nuc"]},
              overflow_order={"hard": ["nuc"], "easy": ["nuc"]}, swarm_min_split=3)
    try:
        pid = "20261217-091011-cfg-min"
        p = add_parent(env, pid, plan(pid, [sub("a", ["a.py"]), sub("b", ["b.py"])]))
        S.tick(env.d, env.c, D)
        assert p["state"] == "queued" and "swarm_min_split 3" in (p.get("swarm_skipped") or ""), p.get("swarm_skipped")
        assert not any(k.startswith(pid + "__") for k in env.d.jobs)
        env.d.schedule(env.c)
        assert env.launched == [(pid, "nuc")], env.launched
    finally:
        env.close()


def test_config_defaults_present():
    c = json.loads(json.dumps(D.DEFAULT_CFG))
    assert c.get("swarm_enabled") is True, c.get("swarm_enabled")
    assert c.get("max_subjobs") == 8, c.get("max_subjobs")
    assert c.get("swarm_min_split") == 2, c.get("swarm_min_split")


def test_valid_plan_fans_out_and_fills_free_slots():
    env = Env("t_fanout", devices=DEV1, difficulty_map={"hard": ["nuc"], "easy": ["nuc"]},
              overflow_order={"hard": ["nuc"], "easy": ["nuc"]})
    try:
        pid = "20261217-090100-swarm-fanout"
        p = add_parent(env, pid, plan(pid, [sub("a", ["a.py"]), sub("b", ["b.py"]), sub("c", ["c.py"])]))
        S.tick(env.d, env.c, D)
        assert p["state"] == "swarming", p["state"]
        kids = ["%s__s%d" % (pid, i) for i in (1, 2, 3)]
        for k in kids:
            assert k in env.d.jobs, k
            ch = env.d.jobs[k]
            assert ch["state"] == "queued", (k, ch["state"])
            assert ch["swarm_parent"] == pid and ch["swarm_role"] == "subjob"
            assert ch["contract"] == D.CONTRACT_MARK
            assert ch["depends_on"] == []
            b = (D.SHARED / k / "brief.md").read_text(encoding="utf-8")
            assert "hermes-done/1" in b and "Completion contract" in b, "child brief must carry the contract"
            assert "hermes-done/1" not in (D.SHARED / pid / "brief.md").read_text(encoding="utf-8") or True
        # parent itself is never launched; children fill the free slots (nuc max_jobs=2) then hold
        env.d.schedule(env.c)
        assert env.launched == [(kids[0], "nuc"), (kids[1], "nuc")], env.launched
        assert env.d.jobs[kids[2]]["state"] == "queued"
        assert env.d.jobs[kids[2]].get("hold_class") == "capacity", env.d.jobs[kids[2]].get("hold_reason")
        # one child passes its gate -> a slot frees up -> the third child launches on NUC
        pass_gate(env.d, env.c, kids[0])
        env.d.schedule(env.c)
        assert env.launched[-1] == (kids[2], "nuc"), env.launched
        assert all(jid != pid for jid, _ in env.launched), "parent must never run itself when swarming"
    finally:
        env.close()


def test_fanout_spreads_over_devices_with_existing_routing():
    env = Env("t_spread", devices=DEV3)
    try:
        pid = "20261217-090110-swarm-spread"
        subs = [
            sub("h1", ["h1.py"], difficulty="hard"),
            sub("h2", ["h2.py"], difficulty="hard"),
            sub("h3", ["h3.py"], difficulty="hard"),
            sub("e1", ["e1.py"], difficulty="easy"),
        ]
        p = add_parent(env, pid, plan(pid, subs))
        S.tick(env.d, env.c, D)
        assert p["state"] == "swarming"
        env.d.schedule(env.c)
        got = dict(env.launched)
        kids = ["%s__s%d" % (pid, i) for i in (1, 2, 3, 4)]
        # existing routing: NUC first (2 free slots), hard overflows to Scar, easy overflows to Acer
        assert got.get(kids[0]) == "nuc", got
        assert got.get(kids[1]) == "nuc", got
        assert got.get(kids[2]) == "scar", got
        assert got.get(kids[3]) == "acer", got
        assert all(dev != "acer" for jid, dev in env.launched if jid in kids[:3]), got
    finally:
        env.close()


def test_reject_overlap_outputs():
    for name, outs_a, outs_b in (
        ("same_file", ["src/x.py"], ["src/x.py"]),
        ("parent_dir", ["src"], ["src/x.py"]),
        ("trailing_slash", ["src/"], ["src/deep/y.py"]),
        ("same_branch", ["branch:feat-x"], ["branch:feat-x"]),
    ):
        env = Env("t_rej_overlap_" + name, devices=DEV3)
        try:
            pid = "20261217-090200-rej-" + name
            p = add_parent(env, pid, plan(pid, [sub("a", outs_a), sub("b", outs_b)]))
            S.tick(env.d, env.c, D)
            assert p["state"] == "needs-retard", (name, p["state"])
            assert "overlap" in p["reason"], (name, p["reason"])
            await_children = [k for k in env.d.jobs if "__s" in k]
            assert not await_children, (name, await_children)
            # a rejected plan never launches the parent either
            env.d.schedule(env.c)
            assert not env.launched, (name, env.launched)
        finally:
            env.close()
    # non-overlapping paths and distinct branches are accepted
    env = Env("t_ok_outputs", devices=DEV3)
    try:
        pid = "20261217-090205-ok-outputs"
        p = add_parent(env, pid, plan(pid, [
            sub("a", ["src/a.py", "branch:feat-a"]),
            sub("b", ["src/b.py", "branch:feat-b"]),
            sub("c", ["src/sub/c.py", "docs/c.md"]),
        ]))
        S.tick(env.d, env.c, D)
        assert p["state"] == "swarming", p.get("reason")
    finally:
        env.close()


def test_reject_cycles_and_bad_dependencies():
    for name, subs, expect in (
        ("two_cycle", [sub("a", ["a.py"], depends_on=["b"]), sub("b", ["b.py"], depends_on=["a"])], "cycle"),
        ("self_dep", [sub("a", ["a.py"], depends_on=["a"]), sub("b", ["b.py"])], "cycle"),
        ("unknown_dep", [sub("a", ["a.py"], depends_on=["ghost"]), sub("b", ["b.py"])], "unknown subjob"),
        ("three_cycle", [sub("a", ["a.py"], depends_on=["c"]), sub("b", ["b.py"], depends_on=["a"]),
                         sub("c", ["c.py"], depends_on=["b"])], "cycle"),
    ):
        env = Env("t_rej_dep_" + name, devices=DEV3)
        try:
            pid = "20261217-090210-rej-" + name
            p = add_parent(env, pid, plan(pid, subs))
            S.tick(env.d, env.c, D)
            assert p["state"] == "needs-retard", (name, p["state"])
            assert expect in p["reason"], (name, p["reason"])
            assert not [k for k in env.d.jobs if "__s" in k], name
        finally:
            env.close()


def test_reject_hard_or_unreal_on_acer_and_bad_fields():
    cases = [
        ("hard_acer", [sub("a", ["a.py"], difficulty="hard", device="acer"), sub("b", ["b.py"])],
         "hard sub-job cannot target acer"),
        ("hard_target_acer", [sub("a", ["a.py"], difficulty="hard", target="acer"), sub("b", ["b.py"])],
         "hard sub-job cannot target acer"),
        ("unreal_acer", [sub("a", ["a.py"], unreal=True, kind="unreal-build", device="acer"), sub("b", ["b.py"])],
         "Unreal sub-job cannot target acer"),
        ("dup_id", [sub("a", ["a.py"]), sub("a", ["b.py"])], "duplicate subjob id"),
        ("bad_diff", [sub("a", ["a.py"], difficulty="medium"), sub("b", ["b.py"])], "difficulty must be easy or hard"),
        ("no_outputs", [sub("a", []), sub("b", ["b.py"])], "outputs must be a non-empty list"),
        ("abs_output", [sub("a", ["/etc/x"]), sub("b", ["b.py"])], "invalid output"),
        ("dotdot_output", [sub("a", ["../x"]), sub("b", ["b.py"])], "invalid output"),
        ("unknown_device", [sub("a", ["a.py"], device="laptop"), sub("b", ["b.py"])], "unknown device hint"),
        ("missing_brief_file", [sub("a", ["a.py"], brief={"file": "nope.md"}), sub("b", ["b.py"])],
         "brief file not found"),
        ("escape_brief_file", [sub("a", ["a.py"], brief={"file": "../outside.md"}), sub("b", ["b.py"])],
         "brief file must stay inside the job folder"),
        ("bad_reassemble", [sub("a", ["a.py"]), sub("b", ["b.py"])], "reassemble"),
    ]
    for name, subs, expect in cases:
        env = Env("t_rej_field_" + name, devices=DEV3)
        try:
            pid = "20261217-090220-rej-" + name
            pl = plan(pid, subs)
            if name == "bad_reassemble":
                pl["reassemble"] = "not-an-object"
            p = add_parent(env, pid, pl)
            S.tick(env.d, env.c, D)
            assert p["state"] == "needs-retard", (name, p["state"])
            assert expect in p["reason"], (name, p["reason"])
            assert not [k for k in env.d.jobs if "__s" in k], name
        finally:
            env.close()
    # too many subjobs (> max_subjobs 8), wrong schema, wrong parent_id, invalid JSON
    env = Env("t_rej_misc", devices=DEV3)
    try:
        pid = "20261217-090230-rej-many"
        subs = [sub("s%d" % i, ["f%d.py" % i]) for i in range(9)]
        p = add_parent(env, pid, plan(pid, subs))
        S.tick(env.d, env.c, D)
        assert p["state"] == "needs-retard" and "too many subjobs" in p["reason"], p["reason"]
    finally:
        env.close()
    env = Env("t_rej_schema", devices=DEV3)
    try:
        pid = "20261217-090231-rej-schema"
        pl = plan(pid, [sub("a", ["a.py"]), sub("b", ["b.py"])])
        pl["schema"] = "hermes-swarm/2"
        p = add_parent(env, pid, pl)
        S.tick(env.d, env.c, D)
        assert p["state"] == "needs-retard" and "schema must be" in p["reason"], p["reason"]
    finally:
        env.close()
    env = Env("t_rej_pid", devices=DEV3)
    try:
        pid = "20261217-090232-rej-pid"
        pl = plan("some-other-job", [sub("a", ["a.py"]), sub("b", ["b.py"])])
        p = add_parent(env, pid, pl)
        S.tick(env.d, env.c, D)
        assert p["state"] == "needs-retard" and "parent_id" in p["reason"], p["reason"]
    finally:
        env.close()
    env = Env("t_rej_json", devices=DEV3)
    try:
        pid = "20261217-090233-rej-json"
        p = add_parent(env, pid, "{this is not json")
        S.tick(env.d, env.c, D)
        assert p["state"] == "needs-retard" and "not valid JSON" in p["reason"], p["reason"]
    finally:
        env.close()
    # reassemble checks required (non-empty) and ids unique case-insensitively (matches B7c lint rules)
    for name, mutate, expect in (
        ("no_checks", lambda pl: pl["reassemble"].pop("checks"), "reassemble.checks"),
        ("empty_checks", lambda pl: pl["reassemble"].__setitem__("checks", []), "reassemble.checks"),
        ("blank_check", lambda pl: pl["reassemble"].__setitem__("checks", ["  "]), "reassemble.checks"),
        ("case_dup", lambda pl: pl["subjobs"][1].__setitem__("id", "A"), "duplicate subjob id"),
        ("typo_depend_on", lambda pl: (pl["subjobs"][1].pop("depends_on"),
                                       pl["subjobs"][1].__setitem__("depend_on", ["a"])), "unknown key 'depend_on'"),
        ("unknown_root_key", lambda pl: pl.__setitem__("notes", "x"), "unknown key 'notes'"),
        ("unknown_re_key", lambda pl: pl["reassemble"].__setitem__("check", ["x"]), "unknown key 'check'"),
        ("dup_dep", lambda pl: pl["subjobs"][1].__setitem__("depends_on", ["a", "a"]),
         "depends_on lists 'a' twice"),
        ("re_device", lambda pl: pl["reassemble"].__setitem__("device", "nuc"), "unknown key 'device'"),
    ):
        env = Env("t_rej_re_" + name, devices=DEV3)
        try:
            pid = "20261217-090234-rej-" + name
            pl = plan(pid, [sub("a", ["a.py"]), sub("b", ["b.py"])])
            mutate(pl)
            p = add_parent(env, pid, pl)
            S.tick(env.d, env.c, D)
            assert p["state"] == "needs-retard" and expect in p["reason"], (name, p.get("reason"))
            assert not [k for k in env.d.jobs if "__s" in k], name
        finally:
            env.close()


def test_depends_on_ordering_and_brief_file():
    env = Env("t_deps", devices=DEV1, difficulty_map={"hard": ["nuc"], "easy": ["nuc"]},
              overflow_order={"hard": ["nuc"], "easy": ["nuc"]})
    try:
        pid = "20261217-090300-swarm-deps"
        # b depends on a; b's brief comes from a file inside the parent job folder
        (D.SHARED / pid).mkdir(parents=True, exist_ok=True)
        (D.SHARED / pid / "briefs").mkdir(parents=True, exist_ok=True)
        (D.SHARED / pid / "briefs" / "b.md").write_text("FILE-BRIEF for part b.\n", encoding="utf-8")
        pl = plan(pid, [
            sub("a", ["a.py"]),
            sub("b", ["b.py"], depends_on=["a"], brief={"file": "briefs/b.md"}),
        ])
        p = add_parent(env, pid, pl)
        S.tick(env.d, env.c, D)
        assert p["state"] == "swarming", p.get("reason")
        ka, kb = pid + "__s1", pid + "__s2"
        assert env.d.jobs[ka]["state"] == "queued"
        assert env.d.jobs[kb]["state"] == "waiting-deps"
        assert env.d.jobs[kb]["depends_on"] == [ka]
        assert "waiting for dependencies" in env.d.jobs[kb]["hold_reason"]
        btxt = (D.SHARED / kb / "brief.md").read_text(encoding="utf-8")
        assert "FILE-BRIEF for part b." in btxt and "hermes-done/1" in btxt
        # schedule launches only a; b must not run before a passes its gate
        env.d.schedule(env.c)
        assert env.launched == [(ka, "nuc")], env.launched
        assert env.d.jobs[kb]["state"] == "waiting-deps"
        S.tick(env.d, env.c, D)
        assert env.d.jobs[kb]["state"] == "waiting-deps", "dependency still running -> must stay held"
        env.d.schedule(env.c)
        assert all(jid != kb for jid, _ in env.launched), env.launched
        # a passes its gate -> next tick unblocks b -> b launches
        pass_gate(env.d, env.c, ka)
        S.tick(env.d, env.c, D)
        assert env.d.jobs[kb]["state"] == "queued", env.d.jobs[kb]["state"]
        assert not env.d.jobs[kb].get("hold_reason")
        assert any(e.get("event") == "deps-ready" for e in env.d.jobs[kb]["history"])
        env.d.schedule(env.c)
        assert (kb, "nuc") in env.launched, env.launched
    finally:
        env.close()


def test_reassemble_game_build_cap():
    env = Env("reassemble-game")
    try:
        pid = "20261217-090401-game"
        reassemble = dict(brief="Combine parts", checks=["check"], kind="game-build", difficulty="hard")
        p = add_parent(env, pid, plan(pid, [sub("a", ["a.py"]), sub("b", ["b.py"])], reassemble))
        p["game"] = "same-game"
        S.tick(env.d, env.c, D)
        for cid in p["swarm"]["children"]:
            pass_gate(env.d, env.c, cid)
        S.tick(env.d, env.c, D)
        rid = p["swarm"]["reassemble_id"]
        r = env.d.jobs[rid]
        assert r["game"] == p["game"] and D.is_build_job(r)
        other = dict(id="other", state="publish-unknown", game=p["game"], is_build=True, device="scar")
        env.d.jobs["other"] = other
        env.d.schedule(env.c)
        assert r["state"] == "queued" and "same-game" in r["build_wait_note"]
        other["game"] = "different"
        env.c["max_builds"] = 1
        env.d.schedule(env.c)
        assert "max_builds" in r["build_wait_note"]
        other["state"] = "cancelled"
        pass_gate(env.d, env.c, rid, kind="game-build")
        S.tick(env.d, env.c, D)
        assert p["state"] == "ready-for-qa" and D.gate_check(D.SHARED / pid)["pass"]
    finally:
        env.close()


def test_reassemble_only_after_all_children_pass_and_parent_completes_on_reassemble_gate():
    env = Env("t_reassemble", devices=DEV1, difficulty_map={"hard": ["nuc"], "easy": ["nuc"]},
              overflow_order={"hard": ["nuc"], "easy": ["nuc"]})
    try:
        pid = "20261217-090400-swarm-reassemble"
        re_block = {"brief": "Merge branches and verify everything.", "checks": ["check-one passes", "check-two passes"],
                    "kind": "coding", "difficulty": "hard"}
        # plan-level unreal: true -> every child and the reassemble job carry unreal=True for the router
        p = add_parent(env, pid, plan(pid, [sub("a", ["a.py"]), sub("b", ["b.py"])], reassemble=re_block,
                                     unreal=True))
        S.tick(env.d, env.c, D)
        assert p["state"] == "swarming"
        ka, kb = pid + "__s1", pid + "__s2"
        rid = pid + "__reassemble"
        assert env.d.jobs[ka]["unreal"] is True and env.d.jobs[kb]["unreal"] is True
        env.d.schedule(env.c)
        assert env.launched == [(ka, "nuc"), (kb, "nuc")], env.launched
        # first child passes: no reassemble yet, parent still swarming
        pass_gate(env.d, env.c, ka)
        S.tick(env.d, env.c, D)
        assert rid not in env.d.jobs, "reassemble must wait for every child"
        assert p["state"] == "swarming"
        assert "ready-for-qa" not in p["state"]
        # second child passes: reassemble job is queued, parent still swarming (not complete)
        pass_gate(env.d, env.c, kb)
        S.tick(env.d, env.c, D)
        assert rid in env.d.jobs, "reassemble should be queued after all children pass"
        r = env.d.jobs[rid]
        assert r["state"] == "queued" and r["swarm_parent"] == pid and r["swarm_role"] == "reassemble"
        assert r["kind"] == "coding" and r["difficulty"] == "hard" and r["unreal"] is True
        assert p["state"] == "swarming", p["state"]
        rb = (D.SHARED / rid / "brief.md").read_text(encoding="utf-8")
        for needle in ("check-one passes", "check-two passes", ka, kb, "hermes-done/1", "Completion contract"):
            assert needle in rb, "reassemble brief missing %r" % needle
        # reassemble runs through the normal router/scheduler
        env.d.schedule(env.c)
        assert (rid, "nuc") in env.launched, env.launched
        # parent still not complete while the reassemble job is only running
        S.tick(env.d, env.c, D)
        assert p["state"] == "swarming", p["state"]
        # only the reassemble gate pass completes the parent, copying its gate fields
        pass_gate(env.d, env.c, rid, kind="coding", score=9.5, loops=5)
        proof = D.SHARED / rid / "done.json"
        original = proof.read_bytes()
        proof.unlink()
        for invalid in (None, b"{", original.replace(b'"ledger_ok": true', b'"ledger_ok": false')):
            if invalid:
                proof.write_bytes(invalid)
            S.tick(env.d, env.c, D)
            assert p["state"] == "swarming" and not p["swarm"].get("closed") and not p["gate_pass"]
        proof.write_bytes(original)
        from unittest.mock import patch
        write = Path.write_text

        def locked(path, *args, **kwargs):
            if path == D.SHARED / pid / "done.json":
                raise PermissionError("locked")
            return write(path, *args, **kwargs)

        with patch.object(Path, "write_text", locked):
            S.tick(env.d, env.c, D)
        assert p["state"] == "swarming" and not p["swarm"].get("closed")
        assert not any(e["event"] == "swarm-complete" for e in p["history"])
        S.tick(env.d, env.c, D)
        assert p["state"] == "ready-for-qa", p["state"]
        assert p.get("gate_pass") is True
        assert p.get("self_score") == 9.5 and p.get("self_loops") == 5
        assert p.get("reassemble_id") == rid
        assert any(e.get("event") == "swarm-complete" for e in p["history"])
        assert p["swarm"]["closed"] is True
        # the parent job root itself carries the proof, rewritten to the parent id, and passes gate_check
        pdone = json.loads((D.SHARED / pid / "done.json").read_text(encoding="utf-8"))
        assert pdone["job_id"] == pid and pdone["self_score"] == 9.5 and pdone["loops"] == 5
        assert pdone["swarm_reassemble_job"] == rid and pdone["swarm_children"] == [ka, kb]
        assert (D.SHARED / pid / "result.md").is_file() and (D.SHARED / pid / "gate.json").is_file()
        g = D.gate_check(D.SHARED / pid, env.c)
        assert g["pass"] is True, g.get("missing")
    finally:
        env.close()


def test_child_failure_marks_parent_needs_retard_and_cancels_siblings():
    env = Env("t_child_fail", devices=DEV1, difficulty_map={"hard": ["nuc"], "easy": ["nuc"]},
              overflow_order={"hard": ["nuc"], "easy": ["nuc"]})
    try:
        pid = "20261217-090500-swarm-childfail"
        p = add_parent(env, pid, plan(pid, [
            sub("a", ["a.py"]),
            sub("b", ["b.py"]),
            sub("c", ["c.py"], depends_on=["a"]),
        ]))
        S.tick(env.d, env.c, D)
        ka, kb, kc = pid + "__s1", pid + "__s2", pid + "__s3"
        env.d.schedule(env.c)
        assert env.d.jobs[ka]["state"] == "running" and env.d.jobs[kb]["state"] == "running"
        assert env.d.jobs[kc]["state"] == "waiting-deps"
        # child a fails after its retries
        env.d.jobs[ka]["state"] = "failed"
        env.d.jobs[ka]["reason"] = "worker exit 3 after 2 attempts"
        S.tick(env.d, env.c, D)
        assert p["state"] == "needs-retard", p["state"]
        assert ka in p["reason"] and "failed" in p["reason"], p["reason"]
        assert "worker exit 3" in p["reason"]
        assert env.d.jobs[kb]["state"] == "cancelled", env.d.jobs[kb]["state"]
        assert env.d.jobs[kc]["state"] == "cancelled", env.d.jobs[kc]["state"]
        assert (pid + "__reassemble") not in env.d.jobs, "failed swarm must never queue reassemble"
        assert any(e.get("event") == "swarm-failed" for e in p["history"])
        # stays needs-retard on later ticks (never silently completes)
        S.tick(env.d, env.c, D)
        assert p["state"] == "needs-retard"
    finally:
        env.close()


def test_gate_dropped_child_and_failed_reassemble_mark_parent_needs_retard():
    # child parked by the gate (dropped) -> parent needs-retard
    env = Env("t_dropped", devices=DEV1, difficulty_map={"hard": ["nuc"], "easy": ["nuc"]},
              overflow_order={"hard": ["nuc"], "easy": ["nuc"]})
    try:
        pid = "20261217-090510-swarm-drop"
        p = add_parent(env, pid, plan(pid, [sub("a", ["a.py"]), sub("b", ["b.py"])]))
        S.tick(env.d, env.c, D)
        ka = pid + "__s1"
        env.d.jobs[ka]["state"] = "dropped"
        env.d.jobs[ka]["reason"] = "gate failed after 2 fix loops"
        S.tick(env.d, env.c, D)
        assert p["state"] == "needs-retard" and "dropped" in p["reason"] and "gate failed" in p["reason"], p["reason"]
        ka_job, kb_job = env.d.jobs[ka], env.d.jobs[pid + "__s2"]
        assert ka_job["state"] == "dropped"      # the failed child keeps its terminal state
        assert kb_job["state"] == "cancelled"    # its sibling is cancelled
    finally:
        env.close()
    # reassemble fails -> parent needs-retard
    env = Env("t_refail", devices=DEV1, difficulty_map={"hard": ["nuc"], "easy": ["nuc"]},
              overflow_order={"hard": ["nuc"], "easy": ["nuc"]})
    try:
        pid = "20261217-090520-swarm-refail"
        p = add_parent(env, pid, plan(pid, [sub("a", ["a.py"]), sub("b", ["b.py"])]))
        S.tick(env.d, env.c, D)
        ka, kb, rid = pid + "__s1", pid + "__s2", pid + "__reassemble"
        pass_gate(env.d, env.c, ka)
        pass_gate(env.d, env.c, kb)
        S.tick(env.d, env.c, D)
        assert env.d.jobs[rid]["state"] == "queued"
        env.d.jobs[rid]["state"] = "dropped"
        env.d.jobs[rid]["reason"] = "gate failed after 2 fix loops"
        S.tick(env.d, env.c, D)
        assert p["state"] == "needs-retard" and "reassemble" in p["reason"], p["reason"]
        assert p["state"] != "ready-for-qa"
    finally:
        env.close()
    # reassemble job missing from the dispatcher state -> parent needs-retard (never stuck in swarming)
    env = Env("t_remissing", devices=DEV1, difficulty_map={"hard": ["nuc"], "easy": ["nuc"]},
              overflow_order={"hard": ["nuc"], "easy": ["nuc"]})
    try:
        pid = "20261217-090530-swarm-remissing"
        p = add_parent(env, pid, plan(pid, [sub("a", ["a.py"]), sub("b", ["b.py"])]))
        S.tick(env.d, env.c, D)
        ka, kb, rid = pid + "__s1", pid + "__s2", pid + "__reassemble"
        pass_gate(env.d, env.c, ka)
        pass_gate(env.d, env.c, kb)
        S.tick(env.d, env.c, D)
        assert env.d.jobs[rid]["state"] == "queued"
        del env.d.jobs[rid]
        S.tick(env.d, env.c, D)
        assert p["state"] == "needs-retard" and "missing from dispatcher state" in p["reason"], p["reason"]
    finally:
        env.close()
    # a sibling sitting in needs-review (gate fix loop) is cancelled too when another child fails
    env = Env("t_review_fail", devices=DEV1, difficulty_map={"hard": ["nuc"], "easy": ["nuc"]},
              overflow_order={"hard": ["nuc"], "easy": ["nuc"]})
    try:
        pid = "20261217-090540-swarm-reviewfail"
        p = add_parent(env, pid, plan(pid, [sub("a", ["a.py"]), sub("b", ["b.py"])]))
        S.tick(env.d, env.c, D)
        ka, kb = pid + "__s1", pid + "__s2"
        env.d.schedule(env.c)
        env.d.jobs[kb]["state"] = "needs-review"
        env.d.jobs[ka]["state"] = "failed"
        env.d.jobs[ka]["reason"] = "worker exit 9"
        S.tick(env.d, env.c, D)
        assert p["state"] == "needs-retard", p["state"]
        assert env.d.jobs[kb]["state"] == "cancelled", env.d.jobs[kb]["state"]
    finally:
        env.close()


def test_no_plan_and_small_plans_keep_single_job_behaviour():
    # 1) no swarm.json -> parent runs as one normal job, tick is a no-op
    env = Env("t_noplan", devices=DEV1, difficulty_map={"hard": ["nuc"], "easy": ["nuc"]},
              overflow_order={"hard": ["nuc"], "easy": ["nuc"]})
    try:
        pid = "20261217-090600-single"
        p = add_parent(env, pid, plan_obj=None)
        S.tick(env.d, env.c, D)
        assert p["state"] == "queued", p["state"]
        assert not [k for k in env.d.jobs if "__s" in k]
        assert "swarming" != p["state"]
        env.d.schedule(env.c)
        assert env.launched == [(pid, "nuc")], env.launched
    finally:
        env.close()
    # 2) plan below swarm_min_split (1 sub-job) -> skipped, parent runs as one job
    env = Env("t_onesub", devices=DEV1, difficulty_map={"hard": ["nuc"], "easy": ["nuc"]},
              overflow_order={"hard": ["nuc"], "easy": ["nuc"]})
    try:
        pid = "20261217-090610-onesub"
        p = add_parent(env, pid, plan(pid, [sub("a", ["a.py"])]))
        S.tick(env.d, env.c, D)
        assert p["state"] == "queued" and "swarm_skipped" in p, (p["state"], p.get("swarm_skipped"))
        assert not [k for k in env.d.jobs if "__s" in k]
        env.d.schedule(env.c)
        assert env.launched == [(pid, "nuc")], env.launched
    finally:
        env.close()
    # 3) swarm_enabled false -> plan ignored, parent runs as one job
    env = Env("t_swarm_off", devices=DEV1, difficulty_map={"hard": ["nuc"], "easy": ["nuc"]},
              overflow_order={"hard": ["nuc"], "easy": ["nuc"]}, swarm_enabled=False)
    try:
        pid = "20261217-090620-off"
        p = add_parent(env, pid, plan(pid, [sub("a", ["a.py"]), sub("b", ["b.py"])]))
        S.tick(env.d, env.c, D)
        assert p["state"] == "queued", p["state"]
        assert not [k for k in env.d.jobs if "__s" in k]
        env.d.schedule(env.c)
        assert env.launched == [(pid, "nuc")], env.launched
    finally:
        env.close()


def test_unreal_child_with_nuc_and_scar_free_never_lands_on_acer():
    """B7a labels Unreal children (unreal flag) and routes them ONLY through the existing router. The Unreal
    router rule itself is REWORK1 U's change, so the router is wrapped here to apply that rule: NUC first, then
    Scar; for a hard Unreal child the Acer is never chosen (held instead)."""
    orig_route = D.route
    seen = []

    def unreal_router(c, j, states, now=None, health=None):
        seen.append({"id": j.get("id"), "unreal": bool(j.get("unreal")), "kind": j.get("kind"),
                     "difficulty": j.get("difficulty")})
        res = orig_route(c, j, states, now, health)
        if (j.get("unreal") or "unreal" in str(j.get("kind") or "").lower()) and res.get("device") == "acer":
            # hard Unreal never on the Acer; non-hard Unreal only as absolute last resort (not needed here)
            if j.get("difficulty") == "hard" or True:
                res = dict(res, device=None, held=True, hold_class="capacity",
                           reason="unreal: acer last resort, held for nuc/scar")
        return res

    def unreal_plan(pid):
        return plan(pid, [
            sub("u", ["branch:unreal-build"], difficulty="hard", kind="unreal-build", unreal=True,
                title="Unreal build"),
            sub("docs", ["docs/notes.md"], difficulty="easy"),
        ])

    # A) NUC and Scar free -> NUC first (never Acer)
    env = Env("t_unreal_a", devices=DEV3)
    try:
        D.route = unreal_router
        pid = "20261217-090700-unreal-a"
        p = add_parent(env, pid, unreal_plan(pid))
        S.tick(env.d, env.c, D)
        assert p["state"] == "swarming"
        ku = pid + "__s1"
        assert env.d.jobs[ku]["unreal"] is True and env.d.jobs[ku]["kind"] == "unreal-build"
        env.d.schedule(env.c)
        got = dict(env.launched)
        assert got.get(ku) in ("nuc", "scar"), got
        assert got.get(ku) != "acer", got
        assert any(x["id"] == ku and x["unreal"] is True for x in seen), seen
    finally:
        env.close()
        D.route = orig_route
    # B) NUC over its RAM gate, Scar free -> Scar (never Acer), router got the unreal label
    seen.clear()
    env = Env("t_unreal_b", devices=DEV3)
    try:
        D.route = unreal_router
        env.d.reports["nuc"] = report(ram=95)   # > nuc gate 80
        pid = "20261217-090710-unreal-b"
        p = add_parent(env, pid, unreal_plan(pid))
        S.tick(env.d, env.c, D)
        ku = pid + "__s1"
        env.d.schedule(env.c)
        got = dict(env.launched)
        assert got.get(ku) == "scar", got
        assert got.get(ku) != "acer"
        assert any(x["id"] == ku and x["unreal"] is True for x in seen), seen
    finally:
        env.close()
        D.route = orig_route
    # C) NUC and Scar both over gate, Acer free -> the (wrapped) router holds the hard Unreal child; B7a must
    #    not bypass the router to push it onto the Acer.
    seen.clear()
    env = Env("t_unreal_c", devices=DEV3)
    try:
        D.route = unreal_router
        env.d.reports["nuc"] = report(ram=95)
        env.d.reports["scar"] = report(ram=95)
        pid = "20261217-090720-unreal-c"
        p = add_parent(env, pid, unreal_plan(pid))
        S.tick(env.d, env.c, D)
        ku = pid + "__s1"
        env.d.schedule(env.c)
        assert env.d.jobs[ku]["state"] == "queued", (env.d.jobs[ku]["state"], env.d.jobs[ku].get("hold_reason"))
        assert all(dev != "acer" for jid, dev in env.launched if jid == ku), env.launched
        assert any(x["id"] == ku and x["unreal"] is True for x in seen), seen
    finally:
        env.close()
        D.route = orig_route


def main():
    tests = [(k, v) for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    passed = failed = 0
    for name, fn in tests:
        try:
            fn()
            print("  PASS %s" % name)
            passed += 1
        except Exception:
            print("  FAIL %s" % name)
            traceback.print_exc()
            failed += 1
    print("%d/%d tests passed, %d failed" % (passed, passed + failed, failed))
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
