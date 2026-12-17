#!/usr/bin/env python
"""R2-B7y tests: planner handoff (outcome 'swarm-planned') + cross-device child output collection.

Covers Opus+Astra B7 rejection items 1 and 2:
  1. a parent that writes swarm.json finishes with outcome 'swarm-planned' (no gate, no retry used); the worker
     copies the plan to <SHARED>/<parent_id>/swarm.json; the dispatcher validates + fans out; a parent with a
     valid unused plan NEVER completes as a single job (even with a passing done.json); unsplittable jobs run
     normally; an invalid plan ends needs-retard.
  2. one absolute shared output folder per child (<SHARED>/<parent_id>/children/<child job id>/out/); the worker
     collects declared outputs there from any device; a child passes only when ALL declared outputs exist there;
     dependents/reassemble briefs carry explicit absolute input paths; a simulated second-device work dir is
     collected into the shared folder.
  3. swarm-planner SKILL.md + plan templates: planning-phase protocol, reassemble writes the parent proof,
     example 2 has a merge sub-job before QA.

Plain python, no test framework, no live paths (temp dirs, fake device reports, stubbed or real-but-local
launch; real D.review gate + real swarm.tick + real worker functions against temp globals).
Run:  python tune\\test-dispatcher\\tests\\test_r2_b7y.py
"""
import importlib.util
import json
import shutil
import sys
import tempfile
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
DISP_DIR = HERE.parent
TUNE = DISP_DIR.parent
sys.path.insert(0, str(DISP_DIR))
import dispatcher as D  # noqa: E402
import swarm as S  # noqa: E402
import swarm_io as SIO  # noqa: E402
import worker as W  # noqa: E402

LOGS = []
D.log = lambda m: LOGS.append(str(m))
W.log = lambda m: LOGS.append(str(m))
TMPROOT = Path(tempfile.mkdtemp(prefix="b7ytest-"))
GLOBALS = ("SHARED", "QUEUE", "DROPPED", "PAUSED", "JOBS_LOCAL", "BASE", "CFGF", "STATEF", "LOG")
WGLOBALS = ("SHARED", "JOBS", "BASE", "INBOX", "STATE", "CFG", "LOG")
DEV1 = {"nuc": {"local": True, "ram_gate_pct": 80, "max_jobs": 2, "ram_gb": 16}}
DEV2 = {"nuc": {"local": True, "ram_gate_pct": 80, "max_jobs": 2, "ram_gb": 16},
        "scar": {"ssh": "scar", "ram_gate_pct": 85, "ram_gb": 16}}


def make_cfg(devices=None, **over):
    c = json.loads(json.dumps(D.DEFAULT_CFG))
    c["devices"] = json.loads(json.dumps(devices or DEV1))
    c["primary"] = "nuc"
    c["difficulty_map"] = over.pop("difficulty_map", {"hard": ["nuc"], "easy": ["nuc"]})
    c["overflow_order"] = over.pop("overflow_order", {"hard": ["nuc"], "easy": ["nuc"]})
    c["provider_pin_enabled"] = False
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


def report(ram=40, ram_gb=16, online=True, alive=True, disabled=False, jobs=None):
    return {"online": online, "worker_alive": alive, "ram": ram, "ram_gb": ram_gb, "disabled": disabled,
            "jobs": jobs or {}, "pending": []}


class Env:
    """Dispatcher test env (same idea as test_swarm.Env): temp SHARED/QUEUE/JOBS_LOCAL, stubbed launch."""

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
        self.d.reports = {"nuc": report(), "scar": report(), "acer": report()}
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

    def close(self):
        for k, v in self._orig.items():
            setattr(D, k, v)


class WEnv:
    """Temp globals for worker.py functions (job folders, shared folder, state)."""

    def __init__(self, name):
        self.tmp = TMPROOT / name
        if self.tmp.exists():
            shutil.rmtree(self.tmp)
        for p in (self.tmp / "jobs", self.tmp / "shared", self.tmp / "base" / "inbox", self.tmp / "base" / "state"):
            p.mkdir(parents=True, exist_ok=True)
        self._orig = {k: getattr(W, k) for k in WGLOBALS}
        W.SHARED = self.tmp / "shared"
        W.JOBS = self.tmp / "jobs"
        W.BASE = self.tmp / "base"
        W.INBOX = W.BASE / "inbox"
        W.STATE = W.BASE / "state"
        W.CFG = W.BASE / "config.json"
        W.LOG = W.BASE / "worker.log"

    def close(self):
        for k, v in self._orig.items():
            setattr(W, k, v)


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
        (jd / "swarm.json").write_text(plan_obj if isinstance(plan_obj, str) else json.dumps(plan_obj, indent=1),
                                       encoding="utf-8")
    j = D.make_job(pid, "swarm-demo", text, env.c)
    env.d.jobs[pid] = j
    env.d.jstatus(j)
    return j


def write_done(jid, kind="coding", score=9.2, loops=5, status="complete", extra=None, root=None):
    jd = Path(root or (D.SHARED / jid))
    jd.mkdir(parents=True, exist_ok=True)
    (jd / "result.md").write_text("done\n\nSelf-score: %s/10\nCompleted %d loops\n" % (score, loops), encoding="utf-8")
    done = {"schema": "hermes-done/1", "job_id": jid.split("__a")[0], "kind": kind, "status": status,
            "result_md": "result.md", "self_score": score, "loops": loops, "loop_scores": [score] * loops,
            "ledger_ok": True, "processes_stopped": True, "build_dir": None, "upload_zip": None, "qa": None,
            "commits": [], "open_items": []}
    if extra:
        done.update(extra)
    (jd / "done.json").write_text(json.dumps(done, indent=1), encoding="utf-8")
    (jd / "output.txt").write_text("ok finished\n", encoding="utf-8")
    return done


def pass_gate(d, c, jid, kind="coding", score=9.2, loops=5):
    j = d.jobs[jid]
    write_done(jid, kind=kind, score=score, loops=loops)
    j["state"] = "needs-review"
    d.review(c)
    assert j["state"] == "ready-for-qa", "gate should pass: %r reason=%r" % (j["state"], j.get("reason"))
    return j


def logs_have(needle):
    return any(needle in x for x in LOGS)


# ---- tests: swarm_io helpers -------------------------------------------------------------------------------
def test_swarm_io_paths_and_guards():
    assert SIO.safe_rel("src/a.py") == "src/a.py"
    assert SIO.safe_rel("./build/out/") == "build/out"
    assert SIO.safe_rel("build\\win\\x.txt") == "build/win/x.txt"
    for bad in ("/abs/a.py", "C:\\x\\a.py", "../up.py", "a/../../b.py", "a/*.py", "", None, 3):
        assert SIO.safe_rel(bad) is None, bad
    assert SIO.path_outputs(["src/a.py", "branch:feat-x", " "]) == ["src/a.py"]
    od = SIO.child_out_dir("C:/shared/jobs-tune", "20261217-parent", "20261217-parent__s1")
    assert od == Path("C:/shared/jobs-tune/20261217-parent/children/20261217-parent__s1/out"), od
    assert SIO.planner_outcome({"status": "swarm-planned"}) is True
    assert SIO.planner_outcome({"outcome": "Swarm-Planned"}) is True
    assert SIO.planner_outcome({"status": "complete"}) is False
    assert SIO.planner_outcome(None) is False


# ---- tests: worker.py side ----------------------------------------------------------------------------------
def test_worker_publishes_plan_to_shared_parent_folder():
    we = WEnv("w_publish")
    try:
        key = "20261217-100000-planner__a1"
        pid = "20261217-100000-planner"
        d = W.JOBS / key
        (d / "work").mkdir(parents=True)
        plan_text = json.dumps(plan(pid, [sub("a", ["a.py"]), sub("b", ["b.py"])]))
        (d / "work" / "swarm.json").write_text(plan_text, encoding="utf-8")
        write_done(pid, status="swarm-planned", extra={"outcome": "swarm-planned"}, root=d / "work")
        pub = W.publish_swarm_plan(key, d)
        dst = W.SHARED / pid / "swarm.json"
        assert pub and pub["dst"] == str(dst) and dst.is_file(), pub
        assert dst.read_text(encoding="utf-8") == plan_text
        assert not list((W.SHARED / pid).glob("*.tmp*")), "no temp file may stay behind"
        # a job folder without a plan publishes nothing (unsplittable jobs run normally)
        d2 = W.JOBS / "20261217-100001-single__a1"
        (d2 / "work").mkdir(parents=True)
        assert W.publish_swarm_plan("20261217-100001-single__a1", d2) is None
        assert not (W.SHARED / "20261217-100001-single").exists()
        # plan at the job root wins, attempt suffix is stripped (__a2 -> same parent id)
        d3 = W.JOBS / "20261217-100000-planner__a2"
        (d3 / "work").mkdir(parents=True)
        (d3 / "swarm.json").write_text(plan_text, encoding="utf-8")
        assert W.swarm_parent_id("x__s1__a3") == "x__s1"
        assert W.swarm_parent_id("x__a12") == "x"
        pub3 = W.publish_swarm_plan("20261217-100000-planner__a2", d3)
        assert pub3 and Path(pub3["dst"]) == dst
        # finish_swarm_io marks the state dict with the outcome + copied plan path
        s = {"state": "done", "exit": 0}
        d4 = W.JOBS / "20261217-100000-planner__a3"
        (d4 / "work").mkdir(parents=True)
        (d4 / "swarm.json").write_text(plan_text, encoding="utf-8")
        W.finish_swarm_io("20261217-100000-planner__a3", s)
        assert s.get("outcome") == "swarm-planned" and s.get("swarm_plan_copied") == str(dst), s
        # report() exposes outcome / plan copy to the dispatcher collect()
        W.save_json(W.STATE / "20261217-100000-planner__a4.json", s)
        rep = W.report()
        assert rep["jobs"]["20261217-100000-planner__a4"]["outcome"] == "swarm-planned"
        assert rep["jobs"]["20261217-100000-planner__a4"]["swarm_plan_copied"] == str(dst)
    finally:
        we.close()


def test_worker_collects_declared_outputs_any_device():
    we = WEnv("w_collect")
    try:
        pid, cid = "20261217-110000-parent", "20261217-110000-parent__s1"
        key = cid + "__a1"
        d = W.JOBS / key
        (d / "work" / "src").mkdir(parents=True)
        (d / "work" / "src" / "part.py").write_text("print('a')\n", encoding="utf-8")
        (d / "work" / "notes" / "deep").mkdir(parents=True)
        (d / "work" / "notes" / "index.md").write_text("# notes\n", encoding="utf-8")
        (d / "work" / "notes" / "deep" / "extra.md").write_text("x\n", encoding="utf-8")
        out_dir = W.SHARED / pid / "children" / cid / "out"
        meta = {"schema": SIO.META_SCHEMA, "parent_id": pid, "child_id": cid, "subjob": "a",
                "outputs": ["src/part.py", "notes/", "branch:feat-a"],
                "out_dir": str(out_dir)}
        W.save_json(d / "swarm_child.json", meta)
        rec = W.collect_swarm_outputs(d)
        assert rec and rec["missing"] == [] and sorted(rec["copied"]) == ["notes/", "src/part.py"], rec
        assert (out_dir / "src" / "part.py").read_text(encoding="utf-8") == "print('a')\n"
        assert (out_dir / "notes" / "deep" / "extra.md").is_file()
        assert (d / "outputs_collected.json").is_file()
        # idempotent: a second run copies nothing and still finds everything
        rec2 = W.collect_swarm_outputs(d)
        assert rec2["copied"] == [] and sorted(rec2["found"]) == ["notes/", "src/part.py"], rec2
        # a child that wrote straight into the absolute shared folder is accepted too
        d2 = W.JOBS / (cid + "__a2")
        d2.mkdir(parents=True)
        (out_dir / "direct.txt").write_text("hi\n", encoding="utf-8")
        W.save_json(d2 / "swarm_child.json", dict(meta, outputs=["direct.txt"]))
        rec3 = W.collect_swarm_outputs(d2)
        assert rec3["found"] == ["direct.txt"] and rec3["missing"] == [], rec3
        # missing or unsafe declared output -> listed in missing (dispatcher will fail the child)
        d3 = W.JOBS / (cid + "__a3")
        d3.mkdir(parents=True)
        W.save_json(d3 / "swarm_child.json", dict(meta, outputs=["src/absent.py", "../escape.txt"]))
        rec4 = W.collect_swarm_outputs(d3)
        assert set(rec4["missing"]) == {"src/absent.py", "../escape.txt"} and rec4["found"] == [], rec4
        assert not (W.SHARED / pid / "children" / "escape.txt").exists()
        # state dict gets swarm_outputs_missing so the dispatcher can see why
        s = {"state": "done", "exit": 0}
        W.finish_swarm_io(cid + "__a3", s)
        assert set(s.get("swarm_outputs_missing") or []) == {"src/absent.py", "../escape.txt"}, s
    finally:
        we.close()


# ---- tests: dispatcher side (item 1: planning phase) --------------------------------------------------------
def test_parent_with_valid_plan_never_completes_as_single_job():
    env = Env("d_planned")
    try:
        pid = "20261217-120000-planner"
        p = add_parent(env, pid, plan_obj=None)
        # the parent wrote the plan and a PASSING done.json (a naive gate would complete the whole job here)
        (D.SHARED / pid / "swarm.json").write_text(
            json.dumps(plan(pid, [sub("a", ["a.py"]), sub("b", ["b.py"])])), encoding="utf-8")
        write_done(pid)
        p["state"] = "needs-review"
        env.d.review(env.c)
        assert p["state"] == "queued", (p["state"], p.get("reason"))
        assert p.get("outcome") == "swarm-planned" and p.get("swarm_planned") is True
        assert not p.get("retries") and not p.get("review_loops"), "planning phase uses no retry and no gate loop"
        assert logs_have("SWARM-PLANNED " + pid), "review must log SWARM-PLANNED"
        env.d.swarm_tick(env.c)
        assert p["state"] == "swarming", (p["state"], p.get("reason"))
        assert env.d.jobs[pid + "__s1"]["state"] == "queued" and env.d.jobs[pid + "__s2"]["state"] == "queued"
        # an unsplittable job (no swarm.json) still completes as a single job through the normal gate
        pid2 = "20261217-120001-single"
        s = add_parent(env, pid2, plan_obj=None, title="One small task")
        s2 = pass_gate(env.d, env.c, pid2)
        assert s2["state"] == "ready-for-qa"
    finally:
        env.close()


def test_invalid_plan_parks_parent_needs_retard_not_complete():
    env = Env("d_badplan")
    try:
        pid = "20261217-120100-badplan"
        p = add_parent(env, pid, plan_obj=None)
        bad = plan(pid, [sub("a", ["src/x.py"]), sub("b", ["src/x.py"])])  # overlapping outputs
        (D.SHARED / pid / "swarm.json").write_text(json.dumps(bad), encoding="utf-8")
        write_done(pid)
        p["state"] = "needs-review"
        env.d.review(env.c)
        assert p["state"] == "queued" and p.get("outcome") == "swarm-planned"
        env.d.swarm_tick(env.c)
        assert p["state"] == "needs-retard", (p["state"], p.get("reason"))
        assert "overlap" in str(p.get("reason", "")).lower(), p.get("reason")
        assert not any(k.startswith(pid + "__s") for k in env.d.jobs), "an invalid plan fans out nothing"
    finally:
        env.close()


def test_collect_swarm_planned_outcome_no_gate_no_retry():
    """Worker reports outcome swarm-planned + copied plan; collect() must skip the done gate / retry path."""
    env = Env("d_collect_planned")
    try:
        pid = "20261217-120200-collect-planned"
        p = add_parent(env, pid, plan_obj=None)
        key = pid + "__a1"
        p.update({"state": "running", "device": "nuc", "key": key, "counted_attempts": 1, "started": time.time()})
        local = D.JOBS_LOCAL / key
        local.mkdir(parents=True)
        (local / "swarm.json").write_text(json.dumps(plan(pid, [sub("a", ["a.py"]), sub("b", ["b.py"])])),
                                          encoding="utf-8")
        write_done(pid, root=local)
        env.d.reports["nuc"] = report(jobs={key: {"state": "done", "exit": 0, "outcome": "swarm-planned",
                                                    "last_activity": time.time()}})
        env.d.collect(env.c)
        assert p["state"] == "needs-review", (p["state"], p.get("reason"))
        assert p.get("outcome") == "swarm-planned" and p.get("swarm_planned") is True
        assert not p.get("retries"), "a planned parent must not count a retry"
        assert logs_have("SWARM-PLANNED " + pid)
        env.d.review(env.c)
        assert p["state"] == "queued", (p["state"], p.get("reason"))
        env.d.swarm_tick(env.c)
        assert p["state"] == "swarming" and env.d.jobs[pid + "__s1"]["state"] == "queued", p.get("reason")
    finally:
        env.close()


# ---- tests: dispatcher side (item 2: shared child outputs) --------------------------------------------------
def test_child_passes_only_when_all_declared_outputs_in_shared_folder():
    env = Env("d_child_outputs")
    try:
        pid = "20261217-130000-childout"
        p = add_parent(env, pid, plan(pid, [sub("a", ["src/a.py", "notes/b.md"]), sub("b", ["src/b.py"])]))
        S.tick(env.d, env.c, D)
        assert p["state"] == "swarming", p.get("reason")
        ka, kb = pid + "__s1", pid + "__s2"
        env.d.schedule(env.c)
        assert env.launched == [(ka, "nuc"), (kb, "nuc")], env.launched
        # --- attempt 1 of child a: worker wrote only src/a.py, notes/b.md missing -> NOT passed, requeued quality
        local = D.JOBS_LOCAL / (ka + "__a1")
        (local / "work" / "src").mkdir(parents=True)
        (local / "work" / "src" / "a.py").write_text("a\n", encoding="utf-8")
        write_done(ka, root=local)
        env.d.jobs[ka].update({"state": "running", "device": "nuc", "started": time.time()})
        env.d.reports["nuc"] = report(jobs={ka + "__a1": {"state": "done", "exit": 0, "last_activity": time.time()}})
        env.d.collect(env.c)
        ja = env.d.jobs[ka]
        assert ja["state"] == "queued" and ja["retries"] == 1, (ja["state"], ja.get("reason"))
        assert any(h.get("event") == "swarm-outputs-missing" for h in ja["history"]), ja["history"][-3:]
        assert logs_have("SWARM-OUTPUTS-MISSING " + ka)
        out_a = D.SHARED / pid / "children" / ka / "out"
        assert (out_a / "src" / "a.py").is_file(), "the output that DID exist is collected to the shared folder"
        assert not (out_a / "notes" / "b.md").exists()
        # --- attempt 2 of child a: both declared outputs exist (worker collected them on the device) -> passes
        env.d.schedule(env.c)  # requeued child a is relaunched (real launch picks the next attempt key a__a2)
        key2 = ka + "__a2"
        env.d.jobs[ka]["key"] = key2  # the test's fake launch keeps the old key; real launch always bumps __aN
        local2 = D.JOBS_LOCAL / key2
        (local2 / "work" / "src").mkdir(parents=True)
        (local2 / "work" / "src" / "a.py").write_text("a2\n", encoding="utf-8")
        (local2 / "work" / "notes").mkdir(parents=True)
        (local2 / "work" / "notes" / "b.md").write_text("b\n", encoding="utf-8")
        meta = {"schema": SIO.META_SCHEMA, "parent_id": pid, "child_id": ka, "subjob": "a",
                "outputs": ["src/a.py", "notes/b.md"], "out_dir": str(out_a)}
        W.save_json(local2 / "swarm_child.json", meta)
        wsave = {k: getattr(W, k) for k in WGLOBALS}
        try:
            W.SHARED = D.SHARED
            rec = W.collect_swarm_outputs(local2)
        finally:
            for k, v in wsave.items():
                setattr(W, k, v)
        assert rec["missing"] == [] and (out_a / "notes" / "b.md").read_text(encoding="utf-8") == "b\n"
        write_done(ka, root=local2)
        env.d.jobs[ka].update({"state": "running", "device": "nuc", "started": time.time()})
        env.d.reports["nuc"] = report(jobs={key2: {"state": "done", "exit": 0, "last_activity": time.time()}})
        env.d.collect(env.c)
        assert ja["state"] == "needs-review", (ja["state"], ja.get("reason"))
        assert logs_have("SWARM-OUTPUTS-OK " + ka)
        pass_gate(env.d, env.c, ka)
        assert ja["state"] == "ready-for-qa"
        # --- child b never produces its declared output: attempt 1 requeued, attempt 2 fails -> parent needs-retard
        for attempt in (1, 2):
            jb = env.d.jobs[kb]
            if jb["state"] == "queued":
                env.d.schedule(env.c)
            keyb = jb["key"]
            lb = D.JOBS_LOCAL / keyb
            lb.mkdir(parents=True, exist_ok=True)
            write_done(kb, root=lb)
            jb.update({"state": "running", "device": "nuc", "started": time.time()})
            env.d.reports["nuc"] = report(jobs={keyb: {"state": "done", "exit": 0, "last_activity": time.time()}})
            env.d.collect(env.c)
            if attempt == 1:
                assert jb["state"] == "queued" and jb["retries"] == 1, (jb["state"], jb.get("reason"))
            else:
                assert jb["state"] == "failed", (jb["state"], jb.get("reason"))
        S.tick(env.d, env.c, D)
        assert p["state"] == "needs-retard", (p["state"], p.get("reason"))
        assert "declared outputs missing" in str(p.get("reason", "")), p.get("reason")
    finally:
        env.close()


def test_second_device_outputs_collected_into_one_shared_folder():
    """A child runs on the Scar (simulated: its own isolated work dir, remote reports, stubbed transfer): the
    outputs it wrote on that device are collected into the absolute shared folder and the child then passes."""
    env = Env("d_remote_outputs", devices=DEV2,
              difficulty_map={"hard": ["nuc", "scar"], "easy": ["nuc", "scar"]},
              overflow_order={"hard": ["nuc", "scar"], "easy": ["nuc", "scar"]})
    orig_pull = D.pull_results
    try:
        pid = "20261217-140000-remote"
        p = add_parent(env, pid, plan(pid, [sub("a", ["src/a.py"], difficulty="hard"),
                                            sub("b", ["src/b.py"], difficulty="hard")]))
        S.tick(env.d, env.c, D)
        assert p["state"] == "swarming", p.get("reason")
        ka = pid + "__s1"
        env.d.schedule(env.c)
        assert (ka, "nuc") in env.launched and (pid + "__s2", "nuc") in env.launched, env.launched
        # --- move child a onto the Scar: its work dir is a separate isolated folder on "another device"
        remote_jobs = TMPROOT / "d_remote_outputs" / "scar-device-jobs"
        rkey = ka + "__a1"
        rdir = remote_jobs / rkey
        (rdir / "work" / "src").mkdir(parents=True)
        (rdir / "work" / "src" / "a.py").write_text("print('from scar')\n", encoding="utf-8")
        out_a = D.SHARED / pid / "children" / ka / "out"
        meta = {"schema": SIO.META_SCHEMA, "parent_id": pid, "child_id": ka, "subjob": "a",
                "outputs": ["src/a.py"], "out_dir": str(out_a)}
        W.save_json(rdir / "swarm_child.json", meta)
        wsave = {k: getattr(W, k) for k in WGLOBALS}
        try:
            # the Scar worker's exit hook: collect from ITS job folder into the shared folder
            W.JOBS = remote_jobs
            W.SHARED = D.SHARED
            rec = W.collect_swarm_outputs(rdir)
        finally:
            for k, v in wsave.items():
                setattr(W, k, v)
        assert rec["missing"] == [] and rec["copied"] == ["src/a.py"], rec
        assert (out_a / "src" / "a.py").read_text(encoding="utf-8") == "print('from scar')\n"
        # --- Scar delivers only the job proof files (output.txt, done.json ...) - NOT work/ outputs; pull_results
        # is stubbed to simulate scp from the remote jobs-local folder.
        write_done(ka, root=rdir)
        (rdir / "outputs_collected.json").write_text(json.dumps(rec), encoding="utf-8")

        def fake_pull(name, dev, key, dest, cap_mb=None, c=None, transport=None):
            dest = Path(dest)
            dest.mkdir(parents=True, exist_ok=True)
            src = remote_jobs / key
            n = 0
            for f in D.DELIVER_FILES:
                if (src / f).is_file():
                    shutil.copyfile(src / f, dest / f)
                    n += 1
            return {"ok": True, "files": n, "bytes": 0, "retries": 0, "incomplete": [], "skipped": [], "dirs": []}

        D.pull_results = fake_pull
        ja = env.d.jobs[ka]
        ja.update({"state": "running", "device": "scar", "key": rkey,
                   "started": time.time()})
        env.d.reports["scar"] = report(jobs={rkey: {"state": "done", "exit": 0, "outcome": None,
                                                     "last_activity": time.time()}})
        env.d.reports["nuc"] = report(jobs={})
        env.d.collect(env.c)
        assert ja["state"] == "needs-review", (ja["state"], ja.get("reason"))
        assert logs_have("SWARM-OUTPUTS-OK " + ka)
        assert (D.SHARED / ka / "outputs_collected.json").is_file(), "child proof record delivered too"
        env.d.review(env.c)
        assert ja["state"] == "ready-for-qa", (ja["state"], ja.get("reason"))
        # a child that lost its shared output on the way (not in out dir and not in delivered job folder) fails
        jb = env.d.jobs[pid + "__s2"]
        jb.update({"state": "running", "device": "nuc", "key": pid + "__s2__a1", "started": time.time()})
        lb = D.JOBS_LOCAL / jb["key"]
        lb.mkdir(parents=True, exist_ok=True)
        write_done(jb["id"], root=lb)
        env.d.reports["nuc"] = report(jobs={jb["key"]: {"state": "done", "exit": 0, "last_activity": time.time()}})
        env.d.collect(env.c)
        assert jb["state"] == "queued" and any(h.get("event") == "swarm-outputs-missing" for h in jb["history"]), \
            jb["history"][-3:]
    finally:
        D.pull_results = orig_pull
        env.close()


def test_launch_adds_shared_paths_to_briefs_and_child_sidecar():
    env = Env("d_launch_paths")
    try:
        pid = "20261217-150000-briefs"
        pl = plan(pid, [sub("a", ["src/a.py"]), sub("b", ["src/b.py"], depends_on=["a"])])
        p = add_parent(env, pid, pl)
        S.tick(env.d, env.c, D)
        ka, kb = pid + "__s1", pid + "__s2"
        out_a = D.SHARED / pid / "children" / ka / "out"
        # real D.launch for child a (local device: writes inbox/<key>.md + inbox/<key>.swarm.json)
        assert D.D.launch(env.d, env.c, env.d.jobs[ka], "nuc"), "real launch must succeed for local nuc"
        keya = env.d.jobs[ka]["key"]
        side = D.BASE / "inbox" / (keya + ".swarm.json")
        assert side.is_file(), "child output sidecar dropped next to the brief"
        sm = json.loads(side.read_text(encoding="utf-8"))
        assert sm["out_dir"] == str(out_a) and sm["outputs"] == ["src/a.py"] and sm["child_id"] == ka, sm
        assert sm["parent_id"] == pid and sm["schema"] == SIO.META_SCHEMA
        brieffile = D.BASE / "inbox" / (keya + ".md")
        txt = brieffile.read_text(encoding="utf-8")
        assert SIO.MARK_OUT in txt and str(out_a / "src" / "a.py") in txt, "brief lists the absolute output path"
        assert "counts as passed only when every declared output exists" in txt
        # idempotent decoration: running ensure_brief_paths again never duplicates the section
        SIO.ensure_brief_paths(D.SHARED, env.d.jobs, env.d.jobs[ka])
        assert (D.SHARED / ka / "brief.md").read_text(encoding="utf-8").count(SIO.MARK_OUT) == 1
        # child b depends on a: its brief carries BOTH the shared output dir and the absolute input path of a
        env.d.jobs[kb]["state"] = "queued"
        assert D.D.launch(env.d, env.c, env.d.jobs[kb], "nuc")
        keyb = env.d.jobs[kb]["key"]
        tb = (D.BASE / "inbox" / (keyb + ".md")).read_text(encoding="utf-8")
        assert SIO.MARK_OUT in tb and SIO.MARK_IN in tb, tb[-800:]
        assert str(out_a / "src" / "a.py") in tb and ka in tb and "(a)" in tb, tb[-800:]
        assert (D.BASE / "inbox" / (keyb + ".swarm.json")).is_file()
        # finish a and b through the gate -> reassemble is created -> real launch decorates its brief with inputs
        env.d.jobs[ka].update({"state": "running", "device": "nuc"})
        env.d.jobs[kb].update({"state": "running", "device": "nuc"})
        for k in (ka, kb):
            out = D.SHARED / pid / "children" / k / "out"
            rel = "src/a.py" if k == ka else "src/b.py"
            (out / "src").mkdir(parents=True, exist_ok=True)
            (out / rel).write_text("x\n", encoding="utf-8")
            env.d.jobs[k].update({"state": "needs-review"})
            pass_gate(env.d, env.c, k)
        S.tick(env.d, env.c, D)
        rid = pid + "__reassemble"
        assert env.d.jobs[rid]["state"] == "queued", env.d.jobs[rid].get("state")
        assert D.D.launch(env.d, env.c, env.d.jobs[rid], "nuc")
        keyr = env.d.jobs[rid]["key"]
        tr = (D.BASE / "inbox" / (keyr + ".md")).read_text(encoding="utf-8")
        assert SIO.MARK_RE_IN in tr, tr[-900:]
        assert str(out_a / "src" / "a.py") in tr and str(D.SHARED / pid / "children" / kb / "out" / "src" / "b.py") in tr
        assert not (D.BASE / "inbox" / (keyr + ".swarm.json")).exists(), "reassemble is not a subjob: no sidecar"
    finally:
        env.close()


def test_skill_and_templates_documents_contract():
    skill = (TUNE / "skills" / "swarm-planner" / "SKILL.md").read_text(encoding="utf-8")
    for needle in ("swarm-planned", '"outcome": "swarm-planned"', "children/<child job id>/out/",
                   "reassemble job", "never completes as a single job", "Acer ONLY as a last resort",
                   "never Nebius", "OpenKodo", "OpenCode Go", "GOAT", "DeepSeek V4.1 Flash 1214",
                   "work as one job", "depends_on"):
        assert needle in skill, "SKILL.md missing: %r" % needle
    assert "Parent writes done.json." not in skill
    assert "The parent runs them plus its 5-loop self-check before writing done.json" not in skill
    assert "does not write" in skill and "planning done.json" in skill
    import re
    blocks = re.findall(r"```json\s*\n(.*?)\n```", skill, re.S)
    assert len(blocks) == 4, "1 schema block + 3 worked examples, got %d" % len(blocks)
    ex2 = json.loads(blocks[2])
    ids = {s["id"]: s for s in ex2["subjobs"]}
    assert ids["qa"]["depends_on"] == ["merge"] and sorted(ids["merge"]["depends_on"]) == ["art", "audio", "ui"]
    # the repo lint accepts every worked example
    spec = importlib.util.spec_from_file_location("swarm_plan_lint", str(TUNE / "tools" / "swarm-plan-lint.py"))
    lint = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lint)
    for i, b in enumerate(blocks[1:], 1):
        errs, _stats = lint.lint_plan(json.loads(b))
        assert not errs, "worked example %d lint errors: %r" % (i, errs)
    # templates carry the planner handoff + shared output rule
    for name in ("coding.md", "game-build.md", "game-polish.md", "writing.md", "examples/game-build-example.md"):
        t = (TUNE / "templates" / name).read_text(encoding="utf-8")
        assert "swarm-planned" in t and "children/<child job id>/out/" in t, name
        assert "write swarm.json per the swarm-planner skill before working" in t, name
    readme = (TUNE / "templates" / "README.md").read_text(encoding="utf-8")
    assert "B7y planner handoff" in readme and "swarm_io.py" in readme
    # the proposed-live copy is resynced to worker.py (same body, header sha of the current worker.py)
    wsrc = (DISP_DIR / "worker.py").read_bytes()
    import hashlib
    sha = hashlib.sha256(wsrc).hexdigest()
    rec = (TUNE / "proposed-live" / "worker-reconciled.py").read_bytes()
    assert sha.encode() in rec, "worker-reconciled.py header must cite the current worker.py sha256 " + sha
    # header is 5 lines; everything after it must be byte-identical to worker.py
    head, sep, body = rec.partition(b"\n# [R1-B] RECONCILED worker")
    assert sep, "worker-reconciled.py lost its worker.py body"
    assert rec.endswith(wsrc), "worker-reconciled.py body differs from worker.py"
    assert len(head.split(b"\n")) == 5, "worker-reconciled.py header must be 5 lines"


def test_relaunch_attempt_collects_into_same_child_shared_folder():
    """A child's 2nd attempt (key <child>__a2) is collected from its own jobs-local folder into the SAME shared out
    dir of the child id (<parent>/children/<child id>/out/), so a relaunch after missing outputs still lands in one
    place and the parent's swarm records (which keep the child id) stay valid."""
    with tempfile.TemporaryDirectory() as td:
        shared, jl = Path(td) / "shared", Path(td) / "jobs-local"
        pid, cid = "20261217-120000-parent", "20261217-120000-parent__s1"
        d = jl / (cid + "__a2") / "work" / "out"
        d.mkdir(parents=True)
        (d / "part.py").write_text("v2\n", encoding="utf-8")
        j = {"id": cid, "key": cid + "__a2", "swarm_role": "subjob", "swarm_parent": pid, "outputs": ["out/part.py"]}
        info = SIO.collect_child_outputs(shared, jl, j)
        want = shared / pid / "children" / cid / "out" / "out" / "part.py"
        assert info["missing"] == [] and info["copied"] == ["out/part.py"], info
        assert info["out_dir"] == str(shared / pid / "children" / cid / "out"), info
        assert want.read_text(encoding="utf-8") == "v2\n"
        # the sidecar the dispatcher pushes for that attempt names the child id (not the attempt key)
        meta = SIO.child_meta(j, shared)
        assert meta["child_id"] == cid and meta["out_dir"] == info["out_dir"], meta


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
