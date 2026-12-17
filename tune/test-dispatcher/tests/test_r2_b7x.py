#!/usr/bin/env python
"""R2-B7x tests: swarm core safety (Opus+Astra B7 rejection items 3,4,5,7 + Unreal inheritance).

Covers:
  1. atomic fan-out rollback in _start_swarm (child build failure + registration failure)
  2. shared output canonicalization (swarm.py + tune/tools/swarm-plan-lint.py), cross-namespace collision
  3. build caps kept for game-build/game-packaging/unreal cook/package; light kinds exempt
  4. fresh child ids on a second fan-out of a requeued parent; old parent proof archived; old done.json ignored
  5. Unreal via the shared R2-U detector: brief markers, parent -> child/reassemble inheritance, routing cases
  6. lint/dispatcher schema alignment: 8 sub-job max, optional fields, difficulty lowercase, unreal bool,
     branch: prefix documented

Plain python, no live paths; run with the Python314 interpreter used by the other tests.
"""
import importlib.util
import json
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
DISP_DIR = HERE.parent
TUNE = DISP_DIR.parent
LINT = TUNE / "tools" / "swarm-plan-lint.py"
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(DISP_DIR))
import test_swarm as TS  # noqa: E402
D = TS.D
S = TS.S

DEVU = {
    "nuc": {"local": True, "ram_gate_pct": 80, "max_jobs": 1, "ram_gb": 16},
    "scar": {"ssh": "scar", "ram_gate_pct": 85, "ram_gb": 16},
    "acer": {"ssh": "acer", "ram_gate_pct": 85, "ram_gb": 16},
}


def tiny_plan(pid, outs_a, outs_b):
    return {
        "schema": "hermes-swarm/1", "parent_id": pid,
        "subjobs": [
            {"id": "a", "title": "Part A", "difficulty": "easy", "kind": "coding",
             "brief": "Do part A.", "outputs": list(outs_a)},
            {"id": "b", "title": "Part B", "difficulty": "easy", "kind": "coding",
             "brief": "Do part B.", "outputs": list(outs_b)},
        ],
        "reassemble": {"brief": "Merge the parts.", "checks": ["all outputs present"]},
    }


def run_lint(plan_obj):
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "swarm.json"
        p.write_text(json.dumps(plan_obj, indent=1), encoding="utf-8")
        r = subprocess.run([sys.executable, str(LINT), str(p)], capture_output=True, text=True, timeout=120)
        return r.returncode, (r.stdout or "") + (r.stderr or "")


def _load_lint_module():
    spec = importlib.util.spec_from_file_location("_b7x_lint_mod", str(LINT))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---- 1. atomic fan-out ---------------------------------------------------------------------------------------
def test_atomic_fanout_rolls_back_when_child_2_of_3_fails():
    env = TS.Env("t_b7x_atomic_build", devices=TS.DEV3)
    orig_make = S._make_child
    calls = []

    def flaky_make(d, c, dm, p, r, cid):
        calls.append(cid)
        if len(calls) == 2:
            # Simulate a partial folder created before the failure: rollback must archive it.
            cd = dm.SHARED / cid
            cd.mkdir(parents=True, exist_ok=True)
            (cd / "brief.md").write_text("partial child 2\n", encoding="utf-8")
            raise RuntimeError("injected child 2 build failure")
        return orig_make(d, c, dm, p, r, cid)

    try:
        pid = "20261217-100001-b7x-atomic"
        subs = [TS.sub("a", ["a.py"]), TS.sub("b", ["b.py"]), TS.sub("c", ["c.py"])]
        p = TS.add_parent(env, pid, TS.plan(pid, subs))
        S._make_child = flaky_make
        S.tick(env.d, env.c, D)
        assert len(calls) == 2, calls  # child 3 was never built
        assert p["state"] == "needs-retard", p["state"]
        assert "rolled back" in p["reason"], p.get("reason")
        assert not p.get("swarm"), p.get("swarm")
        orphan_jobs = [k for k in env.d.jobs if k.startswith(pid + "__s")]
        assert not orphan_jobs, orphan_jobs
        for n in (1, 2, 3):
            assert not (D.SHARED / f"{pid}__s{n}").exists(), f"orphan folder {pid}__s{n}"
        rb = D.SHARED / pid / "_swarm-rollback"
        archived = list(rb.iterdir()) if rb.is_dir() else []
        assert len(archived) >= 2, archived  # child 1 folder + partial child 2 folder archived
        assert all(x.is_dir() for x in archived), archived
    finally:
        S._make_child = orig_make
        env.close()


def test_atomic_fanout_rolls_back_registered_children_on_register_error():
    env = TS.Env("t_b7x_atomic_register", devices=TS.DEV3)
    orig_jstatus = env.d.jstatus
    fail_id = "20261217-100002-b7x-atomic-reg__s3"

    def flaky_jstatus(j):
        if isinstance(j, dict) and j.get("id") == fail_id:
            raise RuntimeError("injected registration failure on child 3")
        return orig_jstatus(j)

    try:
        pid = "20261217-100002-b7x-atomic-reg"
        subs = [TS.sub("a", ["a.py"]), TS.sub("b", ["b.py"]), TS.sub("c", ["c.py"])]
        p = TS.add_parent(env, pid, TS.plan(pid, subs))
        env.d.jstatus = flaky_jstatus
        S.tick(env.d, env.c, D)
        assert p["state"] == "needs-retard", p["state"]
        assert "rolled back" in p["reason"], p.get("reason")
        assert not p.get("swarm"), p.get("swarm")
        orphans = [k for k in env.d.jobs if k.startswith(pid + "__s")]
        assert not orphans, orphans
        for n in (1, 2, 3):
            assert not (D.SHARED / f"{pid}__s{n}").exists(), f"orphan folder {pid}__s{n}"
        rb = D.SHARED / pid / "_swarm-rollback"
        archived = list(rb.iterdir()) if rb.is_dir() else []
        assert len(archived) == 3, archived
    finally:
        env.d.jstatus = orig_jstatus
        env.close()


# ---- 2. shared output canonicalization -----------------------------------------------------------------------
def test_shared_output_canonicalization_and_cross_namespace_overlap():
    # shared function outputs
    assert S.canonical_output_detail("src/./a.py")[0] == ("path", "src/a.py")
    assert S.canonical_output_detail("src/a.py")[0] == ("path", "src/a.py")
    assert S.canonical_output_detail("./a.py")[0] == ("path", "a.py")
    assert S.canonical_output_detail("Src\\Sub\\A.PY")[0] == ("path", "src/sub/a.py")
    assert S.canonical_output_detail("src/././sub/./x.py")[0] == ("path", "src/sub/x.py")
    assert S.canonical_output_detail("branch:Feat/./X")[0] == ("branch", "feat/x")
    assert S.normalize_output("src/./a.py") == ("path", "src/a.py")
    assert S.canonical_output_detail("src/./a.py")[0] == S.canonical_output_detail("src/a.py")[0]
    for bad in ("src/*", "src/a?.py", "src/[ab].py", "a.py.", "a.py ", "a.py ./x", "src//a.py",
                "src/../a.py", "src//", "../a.py", "/etc/x", "C:/tmp/a", "c:tmp/a", "branch:feat/*",
                "branch:../x", "branch:feat.", "branch:feat x", "."):
        res, why = S.canonical_output_detail(bad)
        assert res is None, (bad, res)
        assert why, bad
    assert S.outputs_overlap(("path", "src/a.py"), ("path", "src/a.py"))
    assert S.outputs_overlap(("path", "src"), ("path", "src/a.py"))
    assert not S.outputs_overlap(("path", "src/a.py"), ("path", "src/b.py"))
    assert S.outputs_overlap(("branch", "feat/x"), ("branch", "feat/x"))
    assert not S.outputs_overlap(("branch", "feat/x"), ("branch", "feat/y"))
    # cross-namespace same names are rejected (B7a's "separate namespaces" claim is gone)
    assert S.outputs_overlap(("branch", "shared"), ("path", "shared"))
    assert S.outputs_overlap(("path", "shared"), ("branch", "shared"))
    assert not S.outputs_overlap(("branch", "feat/x"), ("path", "feat/x2"))

    c = TS.make_cfg(TS.DEV3)

    def val(outs_a, outs_b):
        pid = "20261217-100100-b7x-val"
        return S.validate_plan(tiny_plan(pid, outs_a, outs_b), pid, c, dm=D)

    ok, errs, _ = val(["src/./a.py"], ["src/a.py"])
    assert not ok and any("overlap" in e for e in errs), errs
    ok, errs, _ = val(["src/*"], ["a.py"])
    assert not ok and any("invalid output" in e and "wildcard" in e for e in errs), errs
    ok, errs, _ = val(["a.py."], ["b.py"])
    assert not ok and any("invalid output" in e and "trailing dot" in e for e in errs), errs
    ok, errs, _ = val(["a.py "], ["b.py"])
    assert not ok and any("invalid output" in e for e in errs), errs
    ok, errs, _ = val(["branch:shared"], ["shared"])
    assert not ok and any("overlap" in e for e in errs), errs
    ok, errs, _ = val(["src/./x.py"], ["src/y.py"])
    assert ok, errs

    # lint uses the same shared function loaded from swarm.py
    lint = _load_lint_module()
    assert lint._SHARED is not None
    assert Path(lint._SHARED.__file__).resolve() == (DISP_DIR / "swarm.py").resolve()
    assert lint.canonical_output_detail("src/./a.py")[0] == S.canonical_output_detail("src/./a.py")[0]

    pid = "20261217-100101-b7x-lint"
    for outs_a, outs_b, needle in (
        (["src/./a.py"], ["src/a.py"], "overlap"),
        (["Src\\Sub\\A.PY"], ["src/sub/a.py"], "overlap"),
        (["src/*"], ["src/a.py"], "wildcard"),
        (["a.py."], ["b.py"], "trailing dot"),
        (["a.py "], ["b.py"], "whitespace"),
        (["branch:shared"], ["shared"], "overlap"),
    ):
        rc, out = run_lint(tiny_plan(pid, outs_a, outs_b))
        assert rc == 1 and needle in out.lower(), (outs_a, outs_b, rc, out)
    rc, out = run_lint(tiny_plan(pid, ["src/./x.py"], ["src/y.py"]))
    assert rc == 0 and "SWARM-PLAN-LINT PASS" in out, out

    # dispatcher tick rejects cross-namespace same names with no orphan children
    env = TS.Env("t_b7x_overlap_tick", devices=TS.DEV3)
    try:
        tid = "20261217-100102-b7x-overlap"
        p = TS.add_parent(env, tid, tiny_plan(tid, ["branch:shared"], ["shared"]))
        S.tick(env.d, env.c, D)
        assert p["state"] == "needs-retard" and "overlap" in p["reason"], p.get("reason")
        assert not [k for k in env.d.jobs if k.startswith(tid + "__s")]
    finally:
        env.close()


# ---- 3. build caps ------------------------------------------------------------------------------------------
def test_build_caps_keep_heavy_kinds_and_exempt_light_kinds():
    for k in ("game-build", "game-packaging", "unreal-cook", "unreal-cook-package", "unreal-package",
              "unreal-packaging", "Unreal Build"):
        assert S.is_build_kind(k), k
    for k in ("coding", "writing", "research", "review", "game-design", "game-polish", "unreal-coding", ""):
        assert not S.is_build_kind(k), k

    # global build cap: only one heavy child at a time; coding sibling still launches
    env = TS.Env("t_b7x_caps_global", devices=TS.DEV3, max_builds=1, max_builds_per_game=10)
    try:
        pid = "20261217-100200-b7x-caps1"
        subs = [TS.sub("b1", ["build1.zip"], kind="game-build"),
                TS.sub("b2", ["build2/"], kind="unreal-cook-package"),
                TS.sub("code", ["src/code.py"], kind="coding")]
        p = TS.add_parent(env, pid, TS.plan(pid, subs))
        S.tick(env.d, env.c, D)
        j1, j2, jc = env.d.jobs[pid + "__s1"], env.d.jobs[pid + "__s2"], env.d.jobs[pid + "__s3"]
        assert j1["is_build"] is True and j2["is_build"] is True and jc["is_build"] is False
        env.d.schedule(env.c)
        launched = dict(env.launched)
        assert pid + "__s1" in launched and pid + "__s3" in launched, env.launched
        assert pid + "__s2" not in launched, env.launched
        assert j2["state"] == "queued", j2["state"]
        note = str(j2.get("build_wait_note") or "").lower()
        assert "build" in note, j2.get("build_wait_note")
        TS.pass_gate(env.d, env.c, pid + "__s1", kind="game-build", score=9.0, loops=5)
        env.d.schedule(env.c)
        assert any(jid == pid + "__s2" for jid, _dev in env.launched), env.launched
    finally:
        env.close()

    # reassemble keeps build classification too (game-packaging)
    env = TS.Env("t_b7x_caps_re", devices=TS.DEV3)
    try:
        pid = "20261217-100202-b7x-capsre"
        pl = tiny_plan(pid, ["a.txt"], ["b.txt"])
        pl["reassemble"]["kind"] = "game-packaging"
        TS.add_parent(env, pid, pl)
        S.tick(env.d, env.c, D)
        TS.pass_gate(env.d, env.c, pid + "__s1")
        TS.pass_gate(env.d, env.c, pid + "__s2")
        S.tick(env.d, env.c, D)
        rid = pid + "__reassemble"
        assert rid in env.d.jobs and env.d.jobs[rid]["is_build"] is True, env.d.jobs.get(rid)
    finally:
        env.close()

    # per-game cap: two heavy children of the same game serialise
    env = TS.Env("t_b7x_caps_game", devices=TS.DEV3, max_builds=4, max_builds_per_game=1)
    try:
        pid = "20261217-100201-b7x-caps2"
        subs = [TS.sub("b1", ["b1.zip"], kind="game-build"),
                TS.sub("b2", ["b2.zip"], kind="game-build"),
                TS.sub("code", ["c.py"], kind="coding")]
        p = TS.add_parent(env, pid, TS.plan(pid, subs))
        S.tick(env.d, env.c, D)
        env.d.schedule(env.c)
        launched = dict(env.launched)
        assert pid + "__s1" in launched and pid + "__s3" in launched, env.launched
        assert pid + "__s2" not in launched, env.launched
        hold = str(env.d.jobs[pid + "__s2"].get("build_wait_note") or "").lower()
        assert "build" in hold and "game" in hold, hold
    finally:
        env.close()


# ---- 4. second fan-out fresh ids -----------------------------------------------------------------------------
def test_second_fanout_uses_fresh_ids_and_ignores_old_done_json():
    env = TS.Env("t_b7x_refanout", devices=TS.DEV1)
    try:
        pid = "20261217-100300-b7x-refanout"
        pl = tiny_plan(pid, ["a.py"], ["b.py"])
        p = TS.add_parent(env, pid, pl)
        S.tick(env.d, env.c, D)
        ka, kb, rid = pid + "__s1", pid + "__s2", pid + "__reassemble"
        assert p["state"] == "swarming" and p["swarm"]["generation"] == 1
        env.d.schedule(env.c)
        TS.pass_gate(env.d, env.c, ka)
        TS.pass_gate(env.d, env.c, kb)
        S.tick(env.d, env.c, D)
        assert rid in env.d.jobs
        TS.pass_gate(env.d, env.c, rid)
        S.tick(env.d, env.c, D)
        assert p["state"] == "ready-for-qa", p["state"]
        assert (D.SHARED / pid / "done.json").is_file()
        old_ka_done = (D.SHARED / ka / "done.json").read_text(encoding="utf-8")
        assert (D.SHARED / kb / "done.json").is_file()

        # requeue the closed swarm parent -> second fan-out with fresh generation ids
        p["state"] = "queued"
        S.tick(env.d, env.c, D)
        assert p["state"] == "swarming", (p["state"], p.get("reason"))
        sw2 = p["swarm"]
        assert sw2["generation"] == 2, sw2
        assert sw2["children"] == [pid + "__f2__s1", pid + "__f2__s2"], sw2["children"]
        assert sw2["reassemble_id"] == pid + "__f2__reassemble"
        assert p.get("gate_pass") is None and p.get("self_score") is None
        # old parent proof archived; old child folders untouched; new folders clean
        proof = list((D.SHARED / pid / "_swarm-rollback").glob("parent-proof-gen1-*"))
        assert proof and (proof[0] / "done.json").is_file(), proof
        assert not (D.SHARED / pid / "done.json").exists()
        assert (D.SHARED / ka / "done.json").read_text(encoding="utf-8") == old_ka_done
        for new_cid in sw2["children"]:
            assert (D.SHARED / new_cid / "brief.md").is_file()
            assert not (D.SHARED / new_cid / "done.json").exists(), new_cid
        env.d.schedule(env.c)
        TS.pass_gate(env.d, env.c, pid + "__f2__s1")
        TS.pass_gate(env.d, env.c, pid + "__f2__s2")
        S.tick(env.d, env.c, D)
        rid2 = pid + "__f2__reassemble"
        assert rid2 in env.d.jobs, list(env.d.jobs)
        TS.pass_gate(env.d, env.c, rid2)
        S.tick(env.d, env.c, D)
        assert p["state"] == "ready-for-qa", p["state"]
        assert p["reassemble_id"] == rid2, p.get("reassemble_id")
        assert p["swarm"]["closed"] is True and p["swarm"]["generation"] == 2
        assert json.loads((D.SHARED / pid / "done.json").read_text(encoding="utf-8"))["job_id"] == pid
    finally:
        env.close()


def test_stale_folder_at_child_id_is_archived_before_reuse():
    env = TS.Env("t_b7x_stale_folder", devices=TS.DEV1)
    try:
        pid = "20261217-100301-b7x-stale"
        stale = D.SHARED / (pid + "__s1")
        stale.mkdir(parents=True, exist_ok=True)
        (stale / "done.json").write_text(json.dumps({"job_id": pid + "__s1", "stale": True}), encoding="utf-8")
        p = TS.add_parent(env, pid, tiny_plan(pid, ["a.py"], ["b.py"]))
        S.tick(env.d, env.c, D)
        assert p["state"] == "swarming"
        assert not (D.SHARED / (pid + "__s1") / "done.json").exists()
        assert (D.SHARED / (pid + "__s1") / "brief.md").is_file()
        rb = D.SHARED / pid / "_swarm-rollback"
        archived = list(rb.iterdir()) if rb.is_dir() else []
        assert any((x / "done.json").is_file() for x in archived), archived
    finally:
        env.close()


# ---- 5. Unreal shared detector + inheritance -----------------------------------------------------------------
def test_is_unreal_uses_shared_detector_markers_and_parent():
    assert S.is_unreal({"kind": "coding", "title": "Part a", "brief": "plain work"}) is False
    assert S.is_unreal({"kind": "coding", "title": "UE5 export"}) is True
    assert S.is_unreal({"kind": "coding", "brief": "Open MyGame.uproject and package content"}) is True
    assert S.is_unreal({"kind": "coding", "brief": "this is unreal results prose"}) is False
    assert S.is_unreal({"kind": "unreal-coding", "brief": "plain"}) is True
    assert S.is_unreal({"kind": "coding", "brief": "plain"}, parent={"id": "p", "unreal": True}) is True
    assert S.is_unreal({"kind": "coding", "brief": "plain"}, parent={"id": "p", "unreal": False}) is False
    assert S.is_unreal({"kind": "coding", "brief": "plain", "unreal": False},
                       parent={"id": "p", "unreal": True}) is True  # Unreal parent beats a negative flag
    pl_txt = tiny_plan("p", ["a.py"], ["b.py"])
    pl_txt["subjobs"][0]["brief"] = {"text": "Open game.uproject and export."}
    ok, errs, norm_txt = S.validate_plan(pl_txt, "p", TS.make_cfg(TS.DEV3), dm=D)
    assert ok and norm_txt["subjobs"][0]["unreal"] is True and norm_txt["subjobs"][1]["unreal"] is False, errs
    assert S.is_unreal({"kind": "coding", "brief": "plain"}, plan_unreal=True) is True
    assert S.is_unreal({"kind": "coding", "brief": "plain"}, parent=True) is True
    assert S.is_unreal({"kind": "coding", "brief": "plain"}, parent="unreal") is True
    assert S.is_unreal({"kind": "coding", "brief": "plain"}, parent=False) is False

    # plan-level unreal: true labels every sub-job and the reassemble block (non-Unreal parent)
    pid = "20261217-100400-b7x-plan-unreal"
    pl = tiny_plan(pid, ["a.py"], ["b.py"])
    pl["unreal"] = True
    ok, errs, norm = S.validate_plan(pl, pid, TS.make_cfg(TS.DEV3), dm=D)
    assert ok, errs
    assert all(x["unreal"] is True for x in norm["subjobs"]), norm["subjobs"]
    assert norm["reassemble"]["unreal"] is True


def test_unreal_child_brief_marker_detected_from_uproject():
    env = TS.Env("t_b7x_uproj_child", devices=TS.DEV3)
    try:
        pid = "20261217-100401-b7x-uproj"
        subs = [TS.sub("a", ["a.txt"], brief="Open game.uproject and export the asset list."),
                TS.sub("b", ["b.txt"], brief="Plain docs work.")]
        p = TS.add_parent(env, pid, TS.plan(pid, subs), title="Plain parent")
        S.tick(env.d, env.c, D)
        assert p["unreal"] is False
        assert env.d.jobs[pid + "__s1"]["unreal"] is True
        assert env.d.jobs[pid + "__s2"]["unreal"] is False
        assert "unreal: yes" in (D.SHARED / (pid + "__s1") / "brief.md").read_text(encoding="utf-8")
    finally:
        env.close()


def _unreal_parent_env(name):
    env = TS.Env(name, devices=DEVU)
    pid = "20261217-" + name[-6:] + "-b7x-u"
    pl = TS.plan(pid, [
        TS.sub("a", ["step/a.py"], brief="Collect the export assets only."),
        TS.sub("h", ["step/h.py"], brief="Verify the pak signatures only.", difficulty="hard"),
    ])
    p = TS.add_parent(env, pid, pl, title="Fix UE5 export pipeline")
    return env, pid, p


def test_unreal_parent_children_inherit_and_route_nuc_then_scar():
    # A) NUC free, Scar free: unlabelled easy child -> NUC; hard child -> Scar (never Acer)
    env, pid, p = _unreal_parent_env("t_b7x_ua")
    try:
        assert p["unreal"] is True, p.get("unreal_marker")
        S.tick(env.d, env.c, D)
        ka, kh = pid + "__s1", pid + "__s2"
        assert env.d.jobs[ka]["unreal"] is True and env.d.jobs[kh]["unreal"] is True
        assert "unreal: yes" in (D.SHARED / ka / "brief.md").read_text(encoding="utf-8")
        env.d.schedule(env.c)
        got = dict(env.launched)
        assert got.get(ka) == "nuc", env.launched
        assert got.get(kh) == "scar", env.launched
        assert all(dev != "acer" for _jid, dev in env.launched), env.launched
    finally:
        env.close()

    # B) NUC unavailable (over RAM gate), Scar available -> easy child lands on Scar, never Acer
    env, pid, p = _unreal_parent_env("t_b7x_ub")
    try:
        env.d.reports["nuc"] = TS.report(ram=95)
        S.tick(env.d, env.c, D)
        ka, kh = pid + "__s1", pid + "__s2"
        assert env.d.jobs[ka]["unreal"] is True and env.d.jobs[kh]["unreal"] is True
        env.d.schedule(env.c)
        got = dict(env.launched)
        assert got.get(ka) == "scar", (got, env.d.jobs[ka].get("hold_reason"))
        assert got.get(kh) == "scar", (got, env.d.jobs[kh].get("hold_reason"))
        assert all(dev != "acer" for _jid, dev in env.launched), env.launched
    finally:
        env.close()

    # C) NUC and Scar both unavailable, Acer free: easy Unreal -> Acer last resort; hard Unreal held, never Acer
    env, pid, p = _unreal_parent_env("t_b7x_uc")
    try:
        env.d.reports["nuc"] = TS.report(ram=95)
        env.d.reports["scar"] = TS.report(ram=95)
        S.tick(env.d, env.c, D)
        ka, kh = pid + "__s1", pid + "__s2"
        env.d.schedule(env.c)
        got = dict(env.launched)
        assert got.get(ka) == "acer", (got, env.d.jobs[ka].get("hold_reason"))
        assert got.get(kh) != "acer" and kh not in got, env.launched
        assert env.d.jobs[kh]["state"] == "queued", env.d.jobs[kh]["state"]
        hold = str(env.d.jobs[kh].get("hold_reason") or "").lower()
        assert "hard" in hold and "acer" in hold, hold
    finally:
        env.close()


def test_unreal_reassemble_explicit_flag_on_plain_parent():
    env = TS.Env("t_b7x_urexplicit", devices=TS.DEV3)
    try:
        pid = "20261217-100410-b7x-urexplicit"
        pl = tiny_plan(pid, ["a.txt"], ["b.txt"])
        pl["reassemble"]["unreal"] = True
        p = TS.add_parent(env, pid, pl, title="Plain parent")
        S.tick(env.d, env.c, D)
        assert env.d.jobs[pid + "__s1"]["unreal"] is False
        assert env.d.jobs[pid + "__s2"]["unreal"] is False
        TS.pass_gate(env.d, env.c, pid + "__s1")
        TS.pass_gate(env.d, env.c, pid + "__s2")
        S.tick(env.d, env.c, D)
        rid = pid + "__reassemble"
        assert rid in env.d.jobs
        assert env.d.jobs[rid]["unreal"] is True, env.d.jobs[rid].get("unreal_marker")
        assert "unreal: yes" in (D.SHARED / rid / "brief.md").read_text(encoding="utf-8")
    finally:
        env.close()


def test_unreal_reassemble_inherits_and_routes_to_scar_when_nuc_unavailable():
    env = TS.Env("t_b7x_ure", devices=DEVU)
    try:
        pid = "20261217-100411-b7x-ure"
        pl = TS.plan(pid, [TS.sub("a", ["a.txt"]), TS.sub("b", ["b.txt"])])
        p = TS.add_parent(env, pid, pl, title="Fix UE5 export pipeline")
        S.tick(env.d, env.c, D)
        assert env.d.jobs[pid + "__s1"]["unreal"] is True and env.d.jobs[pid + "__s2"]["unreal"] is True
        TS.pass_gate(env.d, env.c, pid + "__s1")
        TS.pass_gate(env.d, env.c, pid + "__s2")
        S.tick(env.d, env.c, D)
        rid = pid + "__reassemble"
        assert rid in env.d.jobs
        r = env.d.jobs[rid]
        assert r["unreal"] is True, r.get("unreal_marker")
        assert r["difficulty"] == "hard", r["difficulty"]
        assert "unreal: yes" in (D.SHARED / rid / "brief.md").read_text(encoding="utf-8")
        env.d.reports["nuc"] = TS.report(ram=95)
        env.d.schedule(env.c)
        assert (rid, "scar") in env.launched, env.launched
        assert all(jid != rid or dev != "acer" for jid, dev in env.launched), env.launched
    finally:
        env.close()


# ---- 6. schema alignment --------------------------------------------------------------------------------------
def test_lint_and_dispatcher_schema_alignment():
    c = TS.make_cfg(TS.DEV3)
    pid = "20261217-100500-b7x-schema"

    # optional fields accepted on both sides: no title (defaults to id), root/subjob/reassemble unreal bool,
    # device hint, reassemble kind/difficulty
    opt = {
        "schema": "hermes-swarm/1", "parent_id": pid, "unreal": False,
        "subjobs": [
            {"id": "a", "difficulty": "easy", "kind": "coding", "brief": "A work.", "outputs": ["a.py"]},
            {"id": "b", "difficulty": "hard", "kind": "coding", "brief": "B work.", "outputs": ["b.py"],
             "device": "nuc", "unreal": False},
        ],
        "reassemble": {"brief": "Merge.", "checks": ["ok"], "kind": "coding", "difficulty": "easy",
                       "unreal": False},
    }
    rc, out = run_lint(opt)
    assert rc == 0 and "SWARM-PLAN-LINT PASS" in out, out
    ok, errs, norm = S.validate_plan(opt, pid, c, dm=D)
    assert ok, errs
    assert norm["subjobs"][0]["title"] == "a"  # title optional, defaults to the id

    # optional title, when present, must be a non-empty string on both sides
    bad_title = json.loads(json.dumps(opt))
    bad_title["subjobs"][0]["title"] = "  "
    rc, out = run_lint(bad_title)
    assert rc == 1 and "title" in out.lower(), out
    ok, errs, _ = S.validate_plan(bad_title, pid, c, dm=D)
    assert not ok and any("title" in e for e in errs), errs

    # difficulty is lowercase easy|hard on both sides
    bad_diff = json.loads(json.dumps(opt))
    bad_diff["subjobs"][0]["difficulty"] = "Hard"
    rc, out = run_lint(bad_diff)
    assert rc == 1 and "difficulty" in out.lower(), out
    ok, errs, _ = S.validate_plan(bad_diff, pid, c, dm=D)
    assert not ok and any("difficulty" in e for e in errs), errs
    bad_rdiff = json.loads(json.dumps(opt))
    bad_rdiff["reassemble"]["difficulty"] = "Easy"
    rc, out = run_lint(bad_rdiff)
    assert rc == 1 and "difficulty" in out.lower(), out
    ok, errs, _ = S.validate_plan(bad_rdiff, pid, c, dm=D)
    assert not ok and any("difficulty" in e for e in errs), errs

    # unreal must be a JSON boolean on root, sub-job and reassemble (both sides)
    for mutate in (lambda d: d.__setitem__("unreal", "yes"),
                   lambda d: d["subjobs"][0].__setitem__("unreal", 1),
                   lambda d: d["reassemble"].__setitem__("unreal", "no")):
        bad_u = json.loads(json.dumps(opt))
        mutate(bad_u)
        rc, out = run_lint(bad_u)
        assert rc == 1 and "unreal" in out.lower(), out
        ok, errs, _ = S.validate_plan(bad_u, pid, c, dm=D)
        assert not ok and any("unreal" in e for e in errs), errs

    # 8 sub-job max on both sides
    nine = {
        "schema": "hermes-swarm/1", "parent_id": pid,
        "subjobs": [{"id": f"s{i}", "title": f"S{i}", "difficulty": "easy", "kind": "coding",
                     "brief": f"Work {i}.", "outputs": [f"f{i}.txt"]} for i in range(9)],
        "reassemble": {"brief": "Merge.", "checks": ["ok"]},
    }
    rc, out = run_lint(nine)
    assert rc == 1 and "at most 8" in out.lower(), out
    ok, errs, _ = S.validate_plan(nine, pid, c, dm=D)
    assert not ok and any("too many subjobs" in e for e in errs), errs

    # id/depends_on whitespace is trimmed identically on both sides
    ws = json.loads(json.dumps(opt))
    ws["subjobs"][0]["id"] = " a "
    ws["subjobs"][1]["depends_on"] = [" a "]
    rc, out = run_lint(ws)
    assert rc == 0 and "SWARM-PLAN-LINT PASS" in out, out
    ok, errs, norm_ws = S.validate_plan(ws, pid, c, dm=D)
    assert ok and norm_ws["subjobs"][1]["depends_raw"] == ["a"], (errs, norm_ws)

    # required-field types / duplicate output / device-hint types align on both sides
    for mutate, needle in (
        (lambda d: d["subjobs"][0].__setitem__("id", 5), "id"),
        (lambda d: d["subjobs"][0].__setitem__("id", "-bad"), "id"),
        (lambda d: d["subjobs"][0].__setitem__("kind", 7), "kind"),
        (lambda d: d["subjobs"][0].__setitem__("outputs", ["a.py", "./A.PY"]), "duplicate output"),
        (lambda d: d["subjobs"][0].__setitem__("device", 123), "device"),
        (lambda d: d["reassemble"].__setitem__("kind", None), "kind"),
    ):
        bad = json.loads(json.dumps(opt))
        mutate(bad)
        rc, out = run_lint(bad)
        assert rc == 1 and needle in out.lower(), (needle, out)
        ok, errs, _ = S.validate_plan(bad, pid, c, dm=D)
        assert not ok and any(needle in e.lower() for e in errs), (needle, errs)
    bad_pid = json.loads(json.dumps(opt))
    bad_pid["parent_id"] = 123
    rc, out = run_lint(bad_pid)
    assert rc == 1 and "parent_id" in out.lower(), out
    ok, errs, _ = S.validate_plan(bad_pid, "123", c, dm=D)
    assert not ok and any("parent_id" in e.lower() for e in errs), errs

    lint = _load_lint_module()
    assert lint.ROOT_KEYS == S.ROOT_KEYS
    assert lint.SUBJOB_KEYS == S.SUBJOB_KEYS
    assert lint.REASSEMBLE_KEYS == S.REASSEMBLE_KEYS
    assert lint.MAX_SUBJOBS == S.MAX_SUBJOBS == 8

    # branch: prefix is documented in both the linter and the dispatcher-side module
    stext = (DISP_DIR / "swarm.py").read_text(encoding="utf-8")
    ltext = LINT.read_text(encoding="utf-8")
    for text in (stext, ltext):
        assert "branch:" in text and "prefix" in text.lower(), "branch: prefix documentation missing"
    assert "required" in ltext.lower()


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
