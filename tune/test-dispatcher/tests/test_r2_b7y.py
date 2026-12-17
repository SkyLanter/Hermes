#!/usr/bin/env python
"""R2-B7y tests: planner handoff (outcome 'swarm-planned') + cross-device child output collection.

Covers Opus+Astra B7 rejection items 1 and 2:
  1. a parent that writes swarm.json finishes with outcome 'swarm-planned' (no gate, no retry used); the worker
     copies the plan to <SHARED>/<parent_id>/swarm.json; the dispatcher validates + fans out; a parent with a
     valid unused plan NEVER completes as a single job (even with a passing done.json); unsplittable jobs run
     normally; an invalid plan ends needs-retard.
  2. one absolute shared output folder per child (<SHARED>/<parent_id>/children/<child job id>/out/); the worker
     collects declared outputs there and the dispatcher copies them from (and inputs to) a laptop's own disk; a child passes only when ALL declared outputs exist there;
     dependents/reassemble briefs carry explicit absolute input paths; the simulated second device
     has a separate disk, so nothing reaches the NUC unless the dispatcher copies it.
  3. swarm-planner SKILL.md + plan templates: planning-phase protocol, reassemble writes the parent proof,
     example 2 has a merge sub-job before QA.

Plain python, no test framework, no live paths (temp dirs, fake device reports, stubbed or real-but-local
launch; real D.review gate + real swarm.tick + real worker functions against temp globals).
Run:  python tune\\test-dispatcher\\tests\\test_r2_b7y.py
"""
import importlib.util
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
sys.path.insert(0, str(DISP_DIR))
import dispatcher as D  # noqa: E402
import swarm as S  # noqa: E402
import swarm_io as SIO  # noqa: E402
import worker as W  # noqa: E402

LOGS = []
D.log = lambda m: LOGS.append(str(m))
W.log = lambda m: LOGS.append(str(m))
if os.name != "nt":
    W.ram_pct = lambda: 40.0  # worker.report() reads RAM through a Windows API
import provider_spread as PS
PS.VERIFICATION_FILE = Path(__file__).parent / "fixtures" / "offline-providers.json"
PS.EVIDENCE_MAX_AGE_S = None  # offline fixtures carry epoch-1 stamps; age is tested in test_b7g_fixes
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
    c["provider_pin_enabled"] = True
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


class ScarDisk:
    """A second device with its OWN disk. Same 5 methods as dispatcher.RealTransport, but every remote path is mapped
    to a separate local folder, so a file is on the 'NUC' only if the dispatcher really copied it."""

    def __init__(self, root):
        self.shared, self.jobs, self.inbox = root / "shared", root / "jobs-local", root / "inbox"
        for p in (self.shared, self.jobs, self.inbox):
            p.mkdir(parents=True)
        self.broken = False

    def path(self, rpath):
        r = str(rpath).replace("\\", "/")
        for pre, base in (("C:/AI/shared/jobs-tune/jobs-local", self.jobs), (str(D.SHARED).replace("\\", "/"), self.shared)):
            if r.startswith(pre):
                return base / r[len(pre):].lstrip("/")
        raise AssertionError("unexpected remote path " + r)

    def manifest(self, dev, rdir, timeout):
        return D._local_manifest(self.path(rdir))

    def size(self, dev, rpath, timeout):
        p = self.path(rpath)
        return p.stat().st_size if p.is_file() else None

    def copy_tree(self, dev, rdir, staging, timeout):
        shutil.copytree(self.path(rdir), staging)
        if self.broken:  # interrupted copy: one file is lost
            next(p for p in Path(staging).rglob("*") if p.is_file()).unlink()
        return True

    def copy_file(self, dev, rpath, dst, timeout):
        shutil.copyfile(self.path(rpath), dst)
        return True

    def push_tree(self, dev, local, rdir, man, timeout):
        if self.broken:
            return False
        dst = self.path(rdir)
        if dst.exists():
            shutil.rmtree(dst)
        shutil.copytree(local, dst)
        return D._local_manifest(dst) == man

    def run_child(self, key, outputs):
        """What the Scar's worker does: job folder from the inbox, the job writes into work/, exit hook collects."""
        d = self.jobs / key
        (d / "work").mkdir(parents=True)
        shutil.move(str(self.inbox / (key + ".swarm.json")), str(d / "swarm_child.json"))
        meta = json.loads((d / "swarm_child.json").read_text(encoding="utf-8"))
        meta["out_dir"] = str(self.path(meta["out_dir"]))  # same absolute path in production; own disk here
        W.save_json(d / "swarm_child.json", meta)
        for rel, text in outputs.items():
            (d / "work" / rel).parent.mkdir(parents=True, exist_ok=True)
            (d / "work" / rel).write_text(text, encoding="utf-8")
        write_done(meta["child_id"], root=d)
        s = {"state": "done", "exit": 0, "last_activity": time.time()}
        old = W.JOBS, W.SHARED
        W.JOBS, W.SHARED = self.jobs, self.shared
        try:
            W.finish_swarm_io(key, s)
        finally:
            W.JOBS, W.SHARED = old
        return s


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
        repo = d / "work" / "repo"
        for cmd in (["init", "-q", str(repo)], ["-C", str(repo), "checkout", "-q", "-b", "feat-a"],
                    ["-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q",
                     "--allow-empty", "-m", "x"]):
            subprocess.run(["git"] + cmd, check=True, capture_output=True)
        out_dir = W.SHARED / pid / "children" / cid / "out"
        meta = {"schema": SIO.META_SCHEMA, "parent_id": pid, "child_id": cid, "subjob": "a",
                "outputs": ["src/part.py", "notes/", "branch:feat-a"],
                "out_dir": str(out_dir)}
        W.save_json(d / "swarm_child.json", meta)
        rec = W.collect_swarm_outputs(d)
        assert rec and rec["missing"] == [] and sorted(rec["copied"]) == ["branch:feat-a", "notes/", "src/part.py"], rec
        assert (out_dir / "_branches" / "feat-a.bundle").is_file(), "a declared branch is delivered as a bundle"
        assert (out_dir / "src" / "part.py").read_text(encoding="utf-8") == "print('a')\n"
        assert (out_dir / "notes" / "deep" / "extra.md").is_file()
        assert (d / "outputs_collected.json").is_file()
        # Retry produces only one directory member, no file and no branch.
        d2 = W.JOBS / (cid + "__a2")
        (d2 / "work" / "notes").mkdir(parents=True)
        (d2 / "work" / "notes" / "index.md").write_text("new")
        W.save_json(d2 / "swarm_child.json", meta)
        rec2 = W.collect_swarm_outputs(d2)
        assert rec2["missing"] == ["src/part.py", "branch:feat-a"]
        assert not (out_dir / "_branches" / "feat-a.bundle").exists()
        assert not (out_dir / "src" / "part.py").exists()
        assert not (out_dir / "notes" / "deep" / "extra.md").exists()
        assert (out_dir / "notes" / "index.md").read_text() == "new"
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


def remote_env(name):
    """Env whose jobs can be launched for real on a simulated Scar with its own disk."""
    env = Env(name, devices=DEV2)
    scar = ScarDisk(env.tmp / "scar-disk")
    saved = {k: getattr(D, k) for k in ("RealTransport", "push_swarm_child", "push_brief", "push_pin", "run")}

    def push_child(name, dev, key, meta):
        (scar.inbox / (key + ".swarm.json")).write_text(json.dumps(meta), encoding="utf-8")
        return True

    def push_brief(name, dev, key, src, c=None):
        shutil.copyfile(src, scar.inbox / (key + ".md"))
        return True

    D.push_pin = lambda *args: True
    D.RealTransport = lambda: scar
    D.run = lambda *args, **kwargs: (0, "clear", "")  # Simulated Scar process probe
    D.push_swarm_child = push_child
    D.push_brief = push_brief

    def close():
        for k, v in saved.items():
            setattr(D, k, v)
        env.close()
    return env, scar, close


def scar_round(env, scar, jid, outputs):
    """Launch jid on the Scar (real launch), let its worker finish, collect on the NUC."""
    j = env.d.jobs[jid]
    env.d.reports["scar"] = report()
    assert D.D.launch(env.d, env.c, j, "scar"), j.get("hold_reason")
    s = scar.run_child(j["key"], outputs)
    env.d.reports["scar"] = report(jobs={j["key"]: s})
    env.d.collect(env.c)
    return j


def test_second_device_outputs_and_inputs_cross_separate_disks():
    """Child a runs on the Scar, whose disk is separate: its outputs reach the NUC only through the dispatcher. The
    dependent child b, also on the Scar, gets a's output at the absolute path in its brief."""
    env, scar, close = remote_env("d_remote_outputs")
    try:
        pid = "20261217-140000-remote"
        p = add_parent(env, pid, plan(pid, [sub("a", ["src/a.py"], difficulty="hard"),
                                            sub("b", ["src/b.py"], difficulty="hard", depends_on=["a"])]))
        S.tick(env.d, env.c, D)
        assert p["state"] == "swarming", p.get("reason")
        ka, kb = pid + "__s1", pid + "__s2"
        out_a, out_b = SIO.child_out_dir(D.SHARED, pid, ka), SIO.child_out_dir(D.SHARED, pid, kb)
        ja = scar_round(env, scar, ka, {"src/a.py": "from scar\n", "junk.txt": "undeclared"})
        assert ja["state"] == "needs-review", (ja["state"], ja["history"][-2:])
        assert (out_a / "src" / "a.py").read_text(encoding="utf-8") == "from scar\n"
        assert not (out_a.parent / "out.part").exists(), "staging folder is removed"
        env.d.review(env.c)
        assert ja["state"] == "ready-for-qa", ja.get("reason")
        # b: a's folder on the Scar is wiped first, so only push_inputs can put the input there
        shutil.rmtree(scar.path(out_a))
        S.tick(env.d, env.c, D)
        assert env.d.jobs[kb]["state"] == "queued"
        jb = env.d.jobs[kb]
        assert D.D.launch(env.d, env.c, jb, "scar")
        assert scar.path(out_a / "src" / "a.py").read_text(encoding="utf-8") == "from scar\n"
        assert str(out_a / "src" / "a.py") in (scar.inbox / (jb["key"] + ".md")).read_text(encoding="utf-8")
        # b finishes without its declared output -> not passed
        env.d.reports["scar"] = report(jobs={jb["key"]: scar.run_child(jb["key"], {"other.txt": "x"})})
        env.d.collect(env.c)
        assert jb["state"] == "queued" and any(h.get("event") == "swarm-outputs-missing" for h in jb["history"])
        # next attempt delivers it; reassemble on the NUC finds both files
        jb = scar_round(env, scar, kb, {"src/b.py": "b\n"})
        assert jb["state"] == "needs-review" and (out_b / "src" / "b.py").is_file(), jb["history"][-2:]
    finally:
        close()


def test_second_device_later_attempt_replaces_older_output_and_broken_copy_is_infra():
    env, scar, close = remote_env("d_remote_retry")
    try:
        pid = "20261217-141000-retry"
        add_parent(env, pid, plan(pid, [sub("a", ["src/a.py"]), sub("b", ["src/b.py"])]))
        S.tick(env.d, env.c, D)
        ka = pid + "__s1"
        out_a = SIO.child_out_dir(D.SHARED, pid, ka)
        (out_a / "src").mkdir(parents=True)
        (out_a / "src" / "a.py").write_text("attempt on the nuc\n", encoding="utf-8")
        # inputs/own files cannot be copied to the Scar -> the job is not started there
        scar.broken = True
        assert not D.D.launch(env.d, env.c, env.d.jobs[ka], "scar") and env.d.jobs[ka]["state"] == "queued"
        assert logs_have("SWARM-INPUT-PUSH-FAIL " + ka)
        scar.broken = False
        env.d.reports["scar"] = report()
        ja = env.d.jobs[ka]
        assert D.D.launch(env.d, env.c, ja, "scar")
        st = scar.run_child(ja["key"], {"src/a.py": "newer, from scar\n"})
        env.d.reports["scar"] = report(jobs={ja["key"]: st})
        scar.broken = True
        env.d.collect(env.c)
        assert ja["state"] == "queued" and ja["retry_class"] == "infra" and "scar" in ja["avoid"], ja["history"][-1]
        assert (out_a / "src" / "a.py").read_text(encoding="utf-8") == "attempt on the nuc\n", "partial copy not used"
        scar.broken = False
        ja = scar_round(env, scar, ka, {"src/a.py": "newest\n"})
        assert ja["state"] == "needs-review", ja["history"][-2:]
        assert (out_a / "src" / "a.py").read_text(encoding="utf-8") == "newest\n", "stale output must be replaced"
    finally:
        close()


def test_push_tree_stages_verifies_then_swaps():
    calls = []
    src = TMPROOT / "push" / "out"
    src.mkdir(parents=True)
    (src / "a.txt").write_text("a", encoding="utf-8")
    saved = D.run_transfer, D._remote_manifest
    try:
        D.run_transfer = lambda cmd, timeout: (calls.append(cmd), (0, "", ""))[1]
        D._remote_manifest = lambda dev, rdir, timeout: (calls.append(rdir), {"a.txt": 1})[1]
        ok = D.RealTransport().push_tree({"ssh": "scar"}, src, "C:/AI/shared/jobs-tune/p/children/c/out", {"a.txt": 1}, 9)
        assert ok and len(calls) == 4, calls
        assert calls[1][0] == "scp" and calls[1][-1] == "scar:C:/AI/shared/jobs-tune/p/children/c/out.push/", calls[1]
        assert calls[2] == "C:/AI/shared/jobs-tune/p/children/c/out.push/out"
        calls.clear()
        assert not D.RealTransport().push_tree({"ssh": "scar"}, src, "C:/x/out", {"a.txt": 2}, 9)
        assert len(calls) == 3, "a bad upload is never swapped in"
    finally:
        D.run_transfer, D._remote_manifest = saved


def test_later_attempt_on_same_device_replaces_older_output():
    we = WEnv("w_stale")
    try:
        pid, cid = "20261217-150100-p", "20261217-150100-p__s1"
        out = W.SHARED / pid / "children" / cid / "out"
        out.mkdir(parents=True)
        d = W.JOBS / (cid + "__a2")
        (d / "work").mkdir(parents=True)
        for f in ("a.txt", "b.txt"):
            (out / f).write_text("attempt 1", encoding="utf-8")
            os.utime(out / f, (1000, 1000))
            (d / "work" / f).write_text("attempt 2", encoding="utf-8")
        W.save_json(d / "swarm_child.json", {"out_dir": str(out), "outputs": ["a.txt", "b.txt"], "child_id": cid})
        os.utime(d / "swarm_child.json", (2000, 2000))
        # b.txt: even a newer shared file cannot override the keyed attempt
        (out / "b.txt").write_text("final", encoding="utf-8")
        os.utime(d / "work" / "b.txt", (3000, 3000))
        rec = W.collect_swarm_outputs(d)
        assert rec["missing"] == [] and rec["copied"] == ["a.txt", "b.txt"], rec
        assert (out / "a.txt").read_text(encoding="utf-8") == "attempt 2"
        assert (out / "b.txt").read_text(encoding="utf-8") == "attempt 2"
    finally:
        we.close()


def test_worker_reported_missing_output_never_passes_on_older_copy():
    env = Env("d_worker_missing")
    try:
        pid = "20261217-150200-p"
        add_parent(env, pid, plan(pid, [sub("a", ["a.py"]), sub("b", ["b.py"])]))
        S.tick(env.d, env.c, D)
        ka = pid + "__s1"
        od = SIO.child_out_dir(D.SHARED, pid, ka)
        od.mkdir(parents=True)
        (od / "a.py").write_text("old attempt", encoding="utf-8")
        ja = env.d.jobs[ka]
        ja.update({"state": "running", "device": "nuc", "key": ka + "__a1", "started": time.time()})
        write_done(ka, root=D.JOBS_LOCAL / ja["key"])
        env.d.reports["nuc"] = report(jobs={ja["key"]: {"state": "done", "exit": 0, "swarm_outputs_missing": ["a.py"]}})
        env.d.collect(env.c)
        assert ja["state"] == "queued" and ja["history"][-1]["class"] == "quality", ja["history"][-1]
    finally:
        env.close()


def test_plan_brief_files_are_inlined_before_handoff():
    we = WEnv("w_inline")
    try:
        pid = "20261217-150300-p"
        d = W.JOBS / (pid + "__a1")
        (d / "subjobs").mkdir(parents=True)
        (d / "subjobs" / "a.md").write_text("Do part a.", encoding="utf-8")
        pl = plan(pid, [sub("a", ["a.py"], brief={"file": "subjobs/a.md"}), sub("b", ["b.py"])])
        (d / "swarm.json").write_text(json.dumps(pl), encoding="utf-8")
        W.publish_swarm_plan(d.name, d)
        got = json.loads((W.SHARED / pid / "swarm.json").read_text(encoding="utf-8"))
        assert got["subjobs"][0]["brief"] == {"text": "Do part a."}
        # collect() delivers the job folder's copy on top, so that one must carry the text too
        assert json.loads((d / "swarm.json").read_text(encoding="utf-8")) == got
        ok, errors, _ = S.validate_plan(got, pid, make_cfg(), job_dir=W.SHARED / pid, dm=D)
        assert ok, errors
        # a sub-job never plans a swarm of its own
        k = W.JOBS / (pid + "__s1__a1")
        k.mkdir()
        (k / "swarm.json").write_text(json.dumps(pl), encoding="utf-8")
        assert W.publish_swarm_plan(k.name, k) is None and not (W.SHARED / (pid + "__s1")).exists()
    finally:
        we.close()


def test_ordinary_job_prompt_has_planning_phase():
    d = Path("jobs") / "20261217-x__a1"
    txt = W._swarm_plan_line(d, "title: x\n\nDo it.", {})
    assert "parent_id 20261217-x)" in txt and "swarm-planned" in txt and "whole job as one job" in txt, txt
    assert txt in W.build_job_prompt(d, "title: x\n\nDo it.", {}), "part of every ordinary prompt"
    for name in ("p__s1__a1", "p__f2__s3__a2", "p__reassemble__a1"):
        assert W._swarm_plan_line(Path("jobs") / name, "x", {}) == "", name
    for head in ("Gate fix loop 1 (x)", "Review loop 1", "Swarm skipped"):
        assert W._swarm_plan_line(d, "x\n\n## " + head, {}) == "", head
    assert W._swarm_plan_line(d, "x", {"swarm_enabled": False}) == ""


def test_too_small_plan_costs_no_attempt_and_runs_as_one_job():
    env = Env("d_small_plan")
    try:
        pid = "20261217-150400-small"
        p = add_parent(env, pid)
        env.d.schedule(env.c)
        assert p["counted_attempts"] == 1
        p["_counted_this_attempt"] = True  # set by the real launch()
        local = D.JOBS_LOCAL / p["key"]
        local.mkdir(parents=True)
        (local / "swarm.json").write_text(json.dumps(plan(pid, [sub("a", ["a.py"])])), encoding="utf-8")
        env.d.reports["nuc"] = report(jobs={p["key"]: {"state": "done", "exit": 0, "outcome": "swarm-planned"}})
        env.d.collect(env.c)
        assert p["counted_attempts"] == 0, "planning must not use up an attempt"
        env.d.review(env.c)
        env.d.swarm_tick(env.c)
        assert p["state"] == "queued" and p.get("swarm_skipped"), p.get("reason")
        assert "## Swarm skipped" in (D.SHARED / pid / "brief.md").read_text(encoding="utf-8")
        env.d.schedule(env.c)
        assert p["state"] == "running"
        pass_gate(env.d, env.c, pid)
    finally:
        env.close()


def test_fanout_crash_never_runs_planned_parent_as_single_job():
    env = Env("d_crash")
    saved = S.validate_plan
    try:
        pid = "20261217-150500-crash"
        p = add_parent(env, pid, plan(pid, [sub("a", ["a.py"]), sub("b", ["b.py"])]))

        def boom(*a, **k):
            raise RuntimeError("boom")
        S.validate_plan = boom
        env.d.swarm_tick(env.c)
        assert p["state"] == "needs-retard" and "boom" in p["reason"], (p["state"], p.get("reason"))
        assert env.d.schedule(env.c) == [] and env.launched == []
    finally:
        S.validate_plan = saved
        env.close()


def test_provider_limit_mid_run_switches_provider_without_using_a_retry():
    """Real collect() -> failover -> real launch(): the next attempt is pinned to a different provider."""
    env = Env("d_failover", provider_pin_enabled=True)
    try:
        pid = "20261217-150700-failover"
        p = add_parent(env, pid, plan(pid, [sub("a", ["a.py"]), sub("b", ["b.py"])]))
        env.d.swarm_tick(env.c)
        j = env.d.jobs[pid + "__s1"]

        def fail_once(err):
            env.d.reports["nuc"] = report()
            assert D.D.launch(env.d, env.c, j, "nuc"), j.get("hold_reason")
            prov = j["provider_pin"]["provider"]
            local = D.JOBS_LOCAL / j["key"]
            local.mkdir(parents=True)
            (local / "err.log").write_text(err, encoding="utf-8")
            env.d.reports["nuc"] = report(jobs={j["key"]: {"state": "failed", "exit": 1}})
            env.d.collect(env.c)
            return prov

        used = [fail_once("HTTP 429 rate limit exceeded") for _ in range(3)]
        assert used[0] != used[1] and used[1] != used[2], used
        assert j["state"] == "queued" and not j.get("retries") and j["counted_attempts"] == 0, j["history"][-1]
        assert "retry_not_before" not in j and p["state"] == "swarming"
        # the 4th provider error falls back to the normal counted path, so this can never loop for ever
        fail_once("HTTP 502 Bad Gateway")
        assert j["retries"] == 1 and j["counted_attempts"] == 1, j["history"][-1]
    finally:
        env.close()


def test_swarm_children_go_through_the_router():
    """The Scar busy-app rule (Unreal/Blender running -> no jobs) lives in route(). Children are placed only by
    schedule() -> route(): when route() refuses the Scar they wait, even with a "scar" hint in the plan."""
    env = Env("d_router", devices=DEV2)
    saved = D.route
    try:
        pid = "20261217-150600-router"
        add_parent(env, pid, plan(pid, [sub("a", ["a.py"], difficulty="hard", device="scar"), sub("b", ["b.py"])]))
        asked = []

        def busy_scar(c, j, states, now, health=None):
            asked.append(j["id"])
            return {"device": None, "reason": "scar busy: UnrealEditor running", "hold_class": "peak", "line": "ROUTE hold"}
        D.route = busy_scar
        env.d.swarm_tick(env.c)
        assert env.d.schedule(env.c) == [] and env.launched == []
        assert asked == [pid + "__s1", pid + "__s2"], asked
        assert "scar busy" in env.d.jobs[pid + "__s1"]["hold_reason"]
    finally:
        D.route = saved
        env.close()
    assert ".launch(" not in (DISP_DIR / "swarm.py").read_text(encoding="utf-8"), "swarm.py never launches a job itself"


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
        # B7g: a dependency that was never accepted (no receipt) holds the dependent
        assert not D.D.launch(env.d, env.c, env.d.jobs[kb], "nuc")
        assert "no accepted output receipt" in env.d.jobs[kb]["hold_reason"], env.d.jobs[kb].get("hold_reason")

        def accept(k, rel):
            out = D.SHARED / pid / "children" / k / "out"
            (out / "src").mkdir(parents=True, exist_ok=True)
            (out / rel).write_text("x\n", encoding="utf-8")
            oi = {"receipt": dict(SIO.receipt_of(out), key=env.d.jobs[k]["key"] or k + "__k")}
            SIO.preserve_accepted(D.SHARED, env.d.jobs[k], oi, D.accepted_vault())
            env.d.jobs[k]["swarm_outputs"] = oi
        accept(ka, "src/a.py")
        assert D.D.launch(env.d, env.c, env.d.jobs[kb], "nuc")
        keyb = env.d.jobs[kb]["key"]
        sb = json.loads((D.BASE / "inbox" / (keyb + ".swarm.json")).read_text(encoding="utf-8"))
        assert [x["child_id"] for x in sb["inputs"]] == [ka] and sb["inputs"][0]["dir"] == str(out_a), sb
        tb = (D.BASE / "inbox" / (keyb + ".md")).read_text(encoding="utf-8")
        assert SIO.MARK_OUT in tb and SIO.MARK_IN in tb, tb[-800:]
        assert str(out_a / "src" / "a.py") in tb and ka in tb and "(a)" in tb, tb[-800:]
        assert (D.BASE / "inbox" / (keyb + ".swarm.json")).is_file()
        # finish a and b through the gate -> reassemble is created -> real launch decorates its brief with inputs
        env.d.jobs[ka].update({"state": "running", "device": "nuc"})
        env.d.jobs[kb].update({"state": "running", "device": "nuc"})
        for k in (ka, kb):
            accept(k, "src/a.py" if k == ka else "src/b.py")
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
        sr = json.loads((D.BASE / "inbox" / (keyr + ".swarm.json")).read_text(encoding="utf-8"))
        assert "out_dir" not in sr and "outputs" not in sr, "reassemble sidecar carries inputs only"
        assert sorted(x["child_id"] for x in sr["inputs"]) == sorted([ka, kb]), sr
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


def test_remote_plan_requires_verified_transfer():
    env, scar, close = remote_env("isolated-plan")
    try:
        pid = "20261217-140100-planner"
        key = pid + "__a1"
        parent = add_parent(env, pid, None)
        parent.update(state="running", device="scar", key=key, started=time.time())
        local = scar.jobs / key
        local.mkdir()
        write_done(pid, root=local)
        data = json.dumps(plan(pid, [sub("a", ["a.py"]), sub("b", ["b.py"])]))
        (local / "swarm.json").write_text(data)
        status = dict(state="done", exit=0, last_activity=time.time())
        from unittest.mock import patch
        with patch.multiple(W, JOBS=scar.jobs, SHARED=scar.shared):
            W.finish_swarm_io(key, status)
        env.d.reports["scar"] = report(jobs={key: status})
        remote = scar.shared / pid / "swarm.json"
        dest = D.SHARED / pid / "swarm.json"
        remote.write_text("x" * len(data))
        env.d.collect(env.c)
        assert parent["state"] == "running" and not dest.exists()
        remote.write_text(data)
        env.d.collect(env.c)
        assert parent["state"] == "needs-review" and dest.read_text() == data
        dest.write_text("stale")
        env.d.review(env.c)
        assert parent["state"] == "running"
        env.d.collect(env.c)
        env.d.review(env.c)
        S.tick(env.d, env.c, D)
        assert parent["state"] == "swarming"
    finally:
        close()


def test_empty_remote_retry_cannot_reuse_old_outputs():
    env, scar, close = remote_env("remote-empty")
    try:
        pid = "20261217-140101-empty"
        add_parent(env, pid, plan(pid, [sub("a", ["a.py"]), sub("b", ["b.py"])]))
        S.tick(env.d, env.c, D)
        cid = pid + "__s1"
        od = SIO.child_out_dir(D.SHARED, pid, cid)
        od.mkdir(parents=True, exist_ok=True)
        (od / "a.py").write_text("prior attempt")
        env.d.jobs[cid]["attempt"] = 1
        child = scar_round(env, scar, cid, {})
        assert child["swarm_outputs"]["missing"] == ["a.py"]
        assert not (od / "a.py").exists()
    finally:
        close()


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
