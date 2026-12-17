#!/usr/bin/env python
"""B7g review fixes (b7g-review.md): regression tests for the three blocking defects + non-blocking note 8.

  B7-1  accepted child outputs are protected after acceptance: the accepted receipt + a private per-attempt snapshot
        are persisted; a shared out folder that drifts (delayed sync restores an older file / adds an obsolete one)
        AFTER collection but BEFORE a dependent launch is restored (or the launch is held), locally and for a remote
        device; the worker re-verifies the pushed inputs on its own disk before starting.
  B7-2  verification / copy / promotion failures (a vanishing file, a Windows sharing violation) at the collection
        boundary hold the affected child, never crash collect(), and become an infra requeue after the retry budget.
  INT-1 kill_pid() trusts only taskkill's definitive "process <pid> not found"; an unrelated "not found" (missing
        executable, host lookup) keeps the cancellation intent and the reservation.
  N-8   provider revision evidence older than the max age (default 24h, configurable) no longer verifies a provider.

Plain python, temp dirs only. Run:  python tune/test-dispatcher/tests/test_b7g_fixes.py
"""
import errno
import json
import os
import shutil
import sys
import time
import traceback
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import test_r2_b7y as H  # noqa: E402  (shared harness: temp globals, fake reports, simulated Scar disk)

D, S, SIO, W, PS = H.D, H.S, H.SIO, H.W, H.PS
Env, report, plan, sub, add_parent, write_done, pass_gate = (H.Env, H.report, H.plan, H.sub, H.add_parent,
                                                             H.write_done, H.pass_gate)


def logs_have(needle):
    return any(needle in m for m in H.LOGS)


def local_done(env, jid, files):
    """Child jid ran on the NUC (attempt key from the fake launch) and wrote files under work/; report it done."""
    j = env.d.jobs[jid]
    key = j["key"]
    base = D.JOBS_LOCAL / key
    for rel, text in files.items():
        (base / "work" / rel).parent.mkdir(parents=True, exist_ok=True)
        (base / "work" / rel).write_text(text, encoding="utf-8")
    write_done(jid, root=base)
    j.update({"state": "running", "device": "nuc", "started": time.time()})
    return key


def two_children(env, pid):
    add_parent(env, pid, plan(pid, [sub("a", ["src/a.py"]), sub("b", ["src/b.py"], depends_on=["a"])]))
    S.tick(env.d, env.c, D)
    return pid + "__s1", pid + "__s2"


def accept_a_locally(env, pid):
    ka, kb = two_children(env, pid)
    env.d.schedule(env.c)
    key = local_done(env, ka, {"src/a.py": "accepted attempt 2\n"})
    env.d.reports["nuc"] = report(jobs={key: {"state": "done", "exit": 0, "last_activity": time.time()}})
    env.d.collect(env.c)
    ja = env.d.jobs[ka]
    assert ja["state"] == "needs-review", (ja["state"], ja.get("reason"))
    pass_gate(env.d, env.c, ka)
    return ka, kb


# ---- B7-1 -----------------------------------------------------------------------------------------------------------
def test_accepted_receipt_and_snapshot_are_persisted():
    env = Env("g_persist")
    try:
        pid = "20261217-170000-persist"
        ka, _kb = accept_a_locally(env, pid)
        so = env.d.jobs[ka]["swarm_outputs"]
        out_a = SIO.child_out_dir(D.SHARED, pid, ka)
        assert SIO.same_tree(so["receipt"], SIO.receipt_of(out_a)) and so["receipt"]["key"] == env.d.jobs[ka]["key"]
        snap = Path(so["snapshot"])
        assert snap.is_dir() and env.d.jobs[ka]["key"] in str(snap) and SIO.verified(snap, so["receipt"])
        # persisted with the dispatcher state (survives a restart)
        env.d.save()
        saved = json.loads(D.STATEF.read_text(encoding="utf-8"))
        jobs = saved.get("jobs", saved)
        assert jobs[ka]["swarm_outputs"]["receipt"]["sha256"] == so["receipt"]["sha256"]
    finally:
        env.close()


def test_shared_tree_changed_after_collection_is_restored_before_local_dependent_launch():
    env = Env("g_drift_local")
    try:
        pid = "20261217-170100-drift"
        ka, kb = accept_a_locally(env, pid)
        out_a = SIO.child_out_dir(D.SHARED, pid, ka)
        # delayed sync after acceptance: attempt 1's file comes back and an obsolete member appears
        (out_a / "src" / "a.py").write_text("stale attempt 1\n", encoding="utf-8")
        (out_a / "src" / "old_helper.py").write_text("obsolete\n", encoding="utf-8")
        S.tick(env.d, env.c, D)
        jb = env.d.jobs[kb]
        assert jb["state"] == "queued", jb["state"]
        assert D.D.launch(env.d, env.c, jb, "nuc"), jb.get("hold_reason")
        assert (out_a / "src" / "a.py").read_text(encoding="utf-8") == "accepted attempt 2\n"
        assert not (out_a / "src" / "old_helper.py").exists(), "obsolete member removed"
        assert logs_have("SWARM-INPUT-RESTORED " + kb)
        side = json.loads((D.BASE / "inbox" / (jb["key"] + ".swarm.json")).read_text(encoding="utf-8"))
        assert side["inputs"][0]["receipt"]["sha256"] == env.d.jobs[ka]["swarm_outputs"]["receipt"]["sha256"]
    finally:
        env.close()


def test_drift_with_bad_snapshot_holds_dependent_fail_closed():
    env = Env("g_drift_hold")
    try:
        pid = "20261217-170200-hold"
        ka, kb = accept_a_locally(env, pid)
        out_a = SIO.child_out_dir(D.SHARED, pid, ka)
        (out_a / "src" / "a.py").write_text("stale attempt 1\n", encoding="utf-8")
        snap = Path(env.d.jobs[ka]["swarm_outputs"]["snapshot"])
        (snap / "src" / "a.py").write_text("tampered\n", encoding="utf-8")
        S.tick(env.d, env.c, D)
        jb = env.d.jobs[kb]
        assert not D.D.launch(env.d, env.c, jb, "nuc")
        assert jb["state"] == "queued" and "no longer matches its accepted outputs" in jb["hold_reason"], jb
        assert not list((D.BASE / "inbox").glob(kb + "*.md")), "nothing published"
    finally:
        env.close()


def test_drift_after_acceptance_before_remote_dependent_launch_and_worker_recheck():
    env, scar, close = H.remote_env("g_drift_remote")
    try:
        pid = "20261217-170300-remote"
        ka, kb = two_children(env, pid)
        out_a = SIO.child_out_dir(D.SHARED, pid, ka)
        ja = H.scar_round(env, scar, ka, {"src/a.py": "accepted from scar\n"})
        assert ja["state"] == "needs-review", ja["history"][-2:]
        env.d.review(env.c)
        assert ja["state"] == "ready-for-qa", ja.get("reason")
        # NUC side drifts after acceptance (delayed sync of an earlier attempt + obsolete member)
        (out_a / "src" / "a.py").write_text("stale attempt 1\n", encoding="utf-8")
        (out_a / "ghost.txt").write_text("obsolete\n", encoding="utf-8")
        S.tick(env.d, env.c, D)
        jb = env.d.jobs[kb]
        assert D.D.launch(env.d, env.c, jb, "scar"), jb.get("hold_reason")
        pushed = scar.path(out_a)
        assert (pushed / "src" / "a.py").read_text(encoding="utf-8") == "accepted from scar\n"
        assert not (pushed / "ghost.txt").exists(), "the device receives the accepted tree, not the drifted one"
        meta = json.loads((scar.inbox / (jb["key"] + ".swarm.json")).read_text(encoding="utf-8"))
        local_meta = dict(meta, inputs=[dict(x, dir=str(scar.path(x["dir"]))) for x in meta["inputs"]])
        assert W.verify_swarm_inputs(local_meta) == []
        # ...and the laptop's own delayed sync after the push is caught by the worker before the job starts
        (pushed / "src" / "a.py").write_text("stale attempt 1\n", encoding="utf-8")
        assert W.verify_swarm_inputs(local_meta) == [ka]
    finally:
        close()


def test_worker_refuses_to_start_on_mismatched_inputs():
    tmp = H.TMPROOT / "g_worker_inputs"
    if tmp.exists():
        shutil.rmtree(tmp)
    inbox, jobs, inp = tmp / "inbox", tmp / "jobs", tmp / "in" / "out"
    for p in (inbox, jobs, inp):
        p.mkdir(parents=True)
    (inp / "a.py").write_text("accepted\n", encoding="utf-8")
    rec = SIO.receipt_of(inp)
    (inp / "a.py").write_text("stale\n", encoding="utf-8")
    key = "p__s2__a1"
    (inbox / (key + ".md")).write_text("title: t\nkind: coding\n\nReply OK\n", encoding="utf-8")
    meta = {"schema": SIO.META_SCHEMA, "child_id": "p__s2", "outputs": ["b.py"], "out_dir": str(tmp / "o"),
            "inputs": [{"child_id": "p__s1", "dir": str(inp), "receipt": rec}]}
    (inbox / (key + ".swarm.json")).write_text(json.dumps(meta), encoding="utf-8")
    started = []
    with patch.multiple(W, INBOX=inbox, JOBS=jobs, scar_busy=lambda cfg: False,
                        resolve_job_profile=lambda cfg: "hermes-tune",
                        build_hermes_cmd=lambda *a, **k: started.append(a) or ["x"]):
        try:
            W.start_job(key, inbox / (key + ".md"), {})
            raise AssertionError("mismatched inputs must not start")
        except ValueError:
            raise AssertionError("must be a START-FAIL (attempt failed, retried), not a forever-queued ValueError")
        except IOError as e:
            assert "p__s1" in str(e)
    assert not started and (inbox / (key + ".md")).is_file(), "nothing built or launched; brief not consumed"
    # a reassemble sidecar has inputs only: accepted by the worker's sidecar validation
    assert W.verify_swarm_inputs({"inputs": []}) == []


# ---- B7-2 -----------------------------------------------------------------------------------------------------------
def vanish_then_ok(times, exc):
    real = SIO.fingerprint
    state = {"n": 0}

    def fp(path):
        if state["n"] < times:
            state["n"] += 1
            raise exc
        return real(path)
    return fp


def test_disappearing_file_during_verification_holds_child_and_loop_continues():
    env = Env("g_vanish")
    try:
        pid = "20261217-170400-vanish"
        add_parent(env, pid, plan(pid, [sub("a", ["src/a.py"]), sub("b", ["src/b.py"])]))
        S.tick(env.d, env.c, D)
        ka, kb = pid + "__s1", pid + "__s2"
        env.d.schedule(env.c)
        k1 = local_done(env, ka, {"src/a.py": "a\n"})
        k2 = local_done(env, kb, {"src/b.py": "b\n"})
        env.d.reports["nuc"] = report(jobs={k1: {"state": "done", "exit": 0, "last_activity": time.time()},
                                            k2: {"state": "done", "exit": 0, "last_activity": time.time()}})
        gone = FileNotFoundError(errno.ENOENT, "No such file or directory", "src/a.py")
        with patch.object(SIO, "fingerprint", vanish_then_ok(1, gone)):
            env.d.collect(env.c)  # must not raise
        ja, jb = env.d.jobs[ka], env.d.jobs[kb]
        assert ja["state"] == "running" and ja["collect_errors"] == 1, (ja["state"], ja.get("collect_errors"))
        assert "swarm_outputs" not in ja, "not accepted"
        assert logs_have("SWARM-COLLECT-HOLD " + ka)
        assert jb["state"] == "needs-review", "the other child is still collected in the same pass"
        env.d.collect(env.c)  # next tick: the file is readable again
        assert ja["state"] == "needs-review" and "collect_errors" not in ja and ja["swarm_outputs"]["receipt"]
    finally:
        env.close()


def test_windows_sharing_violation_during_verification_becomes_infra_requeue():
    env = Env("g_locked")
    try:
        pid = "20261217-170500-locked"
        add_parent(env, pid, plan(pid, [sub("a", ["src/a.py"]), sub("b", ["src/b.py"])]))
        S.tick(env.d, env.c, D)
        ka = pid + "__s1"
        env.d.schedule(env.c)
        k1 = local_done(env, ka, {"src/a.py": "a\n"})
        env.d.reports["nuc"] = report(jobs={k1: {"state": "done", "exit": 0, "last_activity": time.time()}})
        locked = PermissionError(errno.EACCES, "The process cannot access the file because it is being used by "
                                               "another process", "src/a.py")
        limit = int(env.c.get("transfer_retries", D.TRANSFER_RETRIES)) + 1
        with patch.object(SIO, "fingerprint", vanish_then_ok(10 ** 6, locked)):
            for n in range(1, limit + 1):
                env.d.collect(env.c)
                assert env.d.jobs[ka]["state"] == "running" and env.d.jobs[ka]["collect_errors"] == n
            env.d.collect(env.c)
        ja = env.d.jobs[ka]
        assert ja["state"] == "queued" and ja["retry_class"] == "infra", (ja["state"], ja.get("retry_class"))
        assert "collect_errors" not in ja and "swarm_outputs" not in ja
        assert logs_have("SWARM-COLLECT-FAIL " + ka)
    finally:
        env.close()


def test_local_copy_and_promotion_failures_are_held():
    env = Env("g_copyfail")
    try:
        pid = "20261217-170600-copy"
        add_parent(env, pid, plan(pid, [sub("a", ["src/a.py"]), sub("b", ["src/b.py"])]))
        S.tick(env.d, env.c, D)
        ka = pid + "__s1"
        env.d.schedule(env.c)
        k1 = local_done(env, ka, {"src/a.py": "a\n"})
        env.d.reports["nuc"] = report(jobs={k1: {"state": "done", "exit": 0, "last_activity": time.time()}})
        with patch.object(SIO.shutil, "copy2", side_effect=PermissionError(errno.EACCES, "sharing violation")):
            env.d.collect(env.c)
        assert env.d.jobs[ka]["state"] == "running" and env.d.jobs[ka]["collect_errors"] == 1
        with patch.object(SIO.os, "replace", side_effect=PermissionError(errno.EACCES, "sharing violation")):
            env.d.collect(env.c)
        assert env.d.jobs[ka]["state"] == "running" and env.d.jobs[ka]["collect_errors"] == 2
        with patch.object(SIO, "preserve_accepted", side_effect=OSError("snapshot disk full")):
            env.d.collect(env.c)
        assert "swarm_outputs" not in env.d.jobs[ka], "never accepted without its snapshot"
        env.d.collect(env.c)
        assert env.d.jobs[ka]["state"] in ("needs-review", "queued"), env.d.jobs[ka]["state"]
    finally:
        env.close()


def test_remote_verification_error_is_infra_not_crash():
    env, scar, close = H.remote_env("g_remote_err")
    try:
        pid = "20261217-170700-rerr"
        ka, _kb = two_children(env, pid)
        j = env.d.jobs[ka]
        env.d.reports["scar"] = report()
        assert D.D.launch(env.d, env.c, j, "scar")
        s = scar.run_child(j["key"], {"src/a.py": "a\n"})
        env.d.reports["scar"] = report(jobs={j["key"]: s})
        locked = PermissionError(errno.EACCES, "sharing violation")
        with patch.object(SIO, "verified", side_effect=locked):
            env.d.collect(env.c)  # inside pull_child_outputs + collect_child_outputs: must not raise
        assert j["state"] in ("running", "queued"), j["state"]
        assert "swarm_outputs" not in j
    finally:
        close()


# ---- INTEGRATION-1 --------------------------------------------------------------------------------------------------
def test_kill_pid_only_trusts_definitive_target_absent():
    cases = [((0, "SUCCESS", ""), True),
             ((128, "", 'ERROR: The process "4242" not found.\r\n'), True),
             ((127, "", "bash: taskkill: command not found"), False),
             ((1, "", "'taskkill' is not recognized as an internal or external command"), False),
             ((255, "", "ssh: Could not resolve hostname scar: Name or service not known"), False),
             ((1, "", "Get-Process : not found"), False),
             ((128, "", 'ERROR: The process "42" not found.'), False),  # a different pid
             ((-1, "", "TimeoutExpired(cmd, 15)"), False)]
    for dev in ({"local": True}, {"ssh": "scar"}):
        for res, want in cases:
            with patch.object(D, "run", return_value=res):
                assert D.kill_pid(dev, 4242) is want, (dev, res, want)


def cancel_env(name, err):
    env = Env(name, devices=H.DEV2)
    pid = "20261217-170800-cancel"
    key = pid + "__s1__a1"
    env.d.jobs[pid] = {"id": pid, "state": "needs-retard", "swarm": {"closed": True, "children": [pid + "__s1"]},
                       "history": []}
    child = {"id": pid + "__s1", "state": "publish-unknown", "device": "scar", "key": key, "swarm_parent": pid,
             "difficulty": "easy", "started": time.time(), "history": [],
             "publication": {"stage": "a" * 32 + ".tmp", "previous": {"state": "queued"}}}
    env.d.jobs[child["id"]] = child
    env.d.reports["scar"] = dict(report(), jobs={key: {"state": "running", "pid": 4242}})
    return env, child


def test_unrelated_not_found_keeps_cancellation_intent_and_reservation():
    env, child = cancel_env("g_cancel_ambiguous", None)
    try:
        with patch.object(D, "run", return_value=(127, "", "bash: taskkill: command not found")):
            env.d.collect(env.c)
        assert child["state"] == "publish-unknown" and child.get("publication"), child["state"]
        assert env.d.swarm_cancel_reason(child) == "swarm parent closed"
        st = env.d.device_states(env.c, now=time.time())["scar"]
        assert st["running"] >= 1, "the unresolved publication still reserves its slot"
        assert logs_have("KILL-FAIL pid=4242")
    finally:
        env.close()


def test_actual_missing_pid_completes_cancellation():
    env, child = cancel_env("g_cancel_missing", None)
    try:
        with patch.object(D, "run", return_value=(128, "", 'ERROR: The process "4242" not found.')):
            env.d.collect(env.c)
        assert child["state"] == "cancelled" and "publication" not in child, child["state"]
    finally:
        env.close()


# ---- note 8 ---------------------------------------------------------------------------------------------------------
def evidence(tmp, age_s, now):
    rows = json.loads((HERE / "fixtures" / "offline-providers.json").read_text(encoding="utf-8"))
    for row in rows.values():
        if isinstance(row, dict) and "verified_at" in row:
            row["verified_at"] = now - age_s
    p = tmp / ("evidence-%d.json" % age_s)
    p.write_text(json.dumps(rows), encoding="utf-8")
    return p


def test_provider_evidence_max_age_enforced_and_configurable():
    tmp = H.TMPROOT / "g_evidence"
    tmp.mkdir(parents=True, exist_ok=True)
    now = 1_800_000_000.0
    fresh, stale = evidence(tmp, 3600, now), evidence(tmp, 25 * 3600, now)
    with patch.object(PS, "EVIDENCE_MAX_AGE_S", 24 * 3600), patch.dict(os.environ, {}, clear=False):
        os.environ.pop("HERMES_PROVIDER_EVIDENCE_MAX_AGE_S", None)
        with patch.object(PS, "VERIFICATION_FILE", fresh):
            assert PS.verified_providers(now), "evidence 1h old verifies"
        with patch.object(PS, "VERIFICATION_FILE", stale):
            assert PS.verified_providers(now) == set(), "evidence 25h old is ignored by default"
            res = PS.choose(["a"], None, now)
            assert res.get("hold") and not res.get("assignments"), res
            assert PS.verified_providers(now, 48 * 3600), "max age is configurable per call"
            assert PS.choose(["a"], None, now, evidence_max_age_s=48 * 3600).get("assignments")
            with patch.dict(os.environ, {"HERMES_PROVIDER_EVIDENCE_MAX_AGE_S": "172800"}):
                assert PS.verified_providers(now), "and through the environment"
            with patch.dict(os.environ, {"HERMES_PROVIDER_EVIDENCE_MAX_AGE_S": "bogus"}):
                assert PS.verified_providers(now) == set(), "a malformed override falls back to 24h (fail closed)"
            assert PS.verified_providers(now, -5) == set(), "a non-positive override falls back to 24h"
    assert PS.evidence_max_age() is None or PS.evidence_max_age() > 0


def test_dispatcher_passes_configured_evidence_age():
    env = Env("g_evidence_cfg")
    try:
        seen = {}
        real = PS.choose

        def spy(*a, **k):
            seen.update(k)
            return real(*a, **k)
        env.c["provider_evidence_max_age_s"] = 7200
        with patch.object(PS, "choose", spy):
            env.d.spread_pick(env.c, {"id": "x__s1", "swarm_parent": "x"})
        assert seen.get("evidence_max_age_s") == 7200, seen
    finally:
        env.close()


def main():
    tests = [(k, v) for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    passed = failed = 0
    try:
        for name, fn in tests:
            try:
                fn()
                print("  PASS %s" % name)
                passed += 1
            except Exception:
                print("  FAIL %s" % name)
                traceback.print_exc()
                failed += 1
    finally:
        shutil.rmtree(H.TMPROOT, ignore_errors=True)
    print("%d/%d tests passed, %d failed" % (passed, passed + failed, failed))
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
