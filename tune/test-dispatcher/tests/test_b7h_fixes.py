#!/usr/bin/env python
"""B7h review fixes: regression tests for the two remaining blocking defects.

  B7    the worker decides whether a job must verify accepted swarm inputs from its key + brief (dependent sub-jobs,
        reassemble jobs), independently of the optional sidecar. Such a job is HELD (ValueError, brief stays queued,
        nothing built or launched) when the sidecar is missing, unreadable, malformed or lacks inputs, and the
        validated sidecar parse is reused (a failed/None re-read can no longer switch verification off).
  INT   kill_pid()/pid_absent() accept "process not found" only for taskkill's exit code 128 with exactly one
        normalized 'ERROR: The process "<pid>" not found.' line; transport exit codes (ssh 255) or extra diagnostic
        lines keep the cancellation intent and the device/RAM/build reservations.

Plain python, temp dirs only. Run:  python tune/test-dispatcher/tests/test_b7h_fixes.py
"""
import json
import shutil
import sys
import time
import traceback
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import test_r2_b7y as H  # noqa: E402  (shared harness: temp globals, fake reports, simulated Scar disk)
import test_b7g_fixes as G  # noqa: E402  (cancel_env / two_children helpers)

D, S, SIO, W = H.D, H.S, H.SIO, H.W


def logs_have(needle):
    return any(needle in m for m in H.LOGS)


class Built(Exception):
    """Raised by the patched build_hermes_cmd: the worker got past input verification."""


# ---- briefs as the dispatcher writes them ---------------------------------------------------------------------------
def real_briefs(name):
    """Dependent sub-job + reassemble briefs rendered by the real swarm/swarm_io code. Returns (dep_text, re_text)."""
    env = H.Env(name)
    try:
        pid = "20261217-180000-" + name.replace("_", "")
        ka, kb = G.two_children(env, pid)
        jb = env.d.jobs[kb]
        SIO.ensure_brief_paths(D.SHARED, env.d.jobs, jb)
        dep = (D.SHARED / kb / "brief.md").read_text(encoding="utf-8")
        p = env.d.jobs[pid]
        S._create_reassemble(env.d, p, env.c, D)
        rid = p["swarm"]["reassemble_id"]
        SIO.ensure_brief_paths(D.SHARED, env.d.jobs, env.d.jobs[rid])
        rea = (D.SHARED / rid / "brief.md").read_text(encoding="utf-8")
        indep = (D.SHARED / ka / "brief.md").read_text(encoding="utf-8")
        return dep, rea, indep
    finally:
        env.close()


DEP, REA, INDEP = None, None, None


def briefs():
    global DEP, REA, INDEP
    if DEP is None:
        DEP, REA, INDEP = real_briefs("h_briefs")
    return DEP, REA, INDEP


def worker_dirs(name):
    tmp = H.TMPROOT / name
    if tmp.exists():
        shutil.rmtree(tmp)
    inbox, jobs, inp = tmp / "inbox", tmp / "jobs", tmp / "in" / "out"
    for p in (inbox, jobs, inp):
        p.mkdir(parents=True)
    (inp / "a.py").write_text("accepted\n", encoding="utf-8")
    return tmp, inbox, jobs, inp


def run_start(inbox, jobs, key, extra=None):
    """start_job with the launch stubbed out. Returns ('built'|'hold'|'fail', detail, built_calls)."""
    built = []

    def build(*a, **k):
        built.append(a)
        raise Built()

    patches = dict(INBOX=inbox, JOBS=jobs, scar_busy=lambda cfg: False,
                   resolve_job_profile=lambda cfg: "hermes-tune", build_hermes_cmd=build)
    patches.update(extra or {})
    with patch.multiple(W, **patches):
        try:
            W.start_job(key, inbox / (key + ".md"), {})
            return "returned", "", built
        except Built:
            return "built", "", built
        except ValueError as e:
            return "hold", str(e), built
        except IOError as e:
            return "fail", str(e), built


def cases():
    dep, rea, _ = briefs()
    # (label, key, brief): dependent child, reassemble by key, reassemble detected from the brief alone
    return [("dependent", "p__s2__a1", dep), ("reassemble", "p__reassemble__a1", rea),
            ("reassemble-brief-only", "p__s9__a1", rea)]


def good_meta(tmp, inp, reassemble=False):
    meta = {"schema": SIO.META_SCHEMA, "child_id": "p__s2",
            "inputs": [{"child_id": "p__s1", "dir": str(inp), "receipt": SIO.receipt_of(inp)}]}
    if not reassemble:
        meta.update(outputs=["b.py"], out_dir=str(tmp / "o"))
    return meta


# ---- B7: requirement detection ------------------------------------------------------------------------------------
def test_requirement_detected_from_key_and_real_briefs():
    dep, rea, indep = briefs()
    assert W.swarm_inputs_required("x__s2__a1", dep), "dependent sub-job brief"
    assert W.swarm_inputs_required("x__s9__a1", rea), "reassemble brief"
    assert W.swarm_inputs_required("p__reassemble__a3", ""), "reassemble key"
    assert W.swarm_inputs_required("p__f2__reassemble__a1", ""), "regenerated reassemble key"
    assert not W.swarm_inputs_required("x__s1__a1", indep), "independent sub-job: depends_on none"
    assert not W.swarm_inputs_required("plain__a1", "title: t\nkind: coding\n\nReply OK\n")
    assert W.swarm_inputs_required("x__a1", "title: t\n\n## Swarm sub-job\n\n- parent job: x\n"), \
        "sub-job heading without a depends_on line fails closed"


# ---- B7: missing / unreadable / malformed sidecar ----------------------------------------------------------------
def test_missing_sidecar_holds_dependent_and_reassemble():
    for label, key, text in cases():
        tmp, inbox, jobs, inp = worker_dirs("h_missing_" + label)
        (inbox / (key + ".md")).write_text(text, encoding="utf-8")
        res, why, built = run_start(inbox, jobs, key)
        assert res == "hold" and "sidecar is missing or unreadable" in why, (label, res, why)
        assert not built and (inbox / (key + ".md")).is_file(), (label, "nothing built; brief stays queued")


def test_sidecar_without_inputs_holds_dependent_and_reassemble():
    for label, key, text in cases():
        tmp, inbox, jobs, inp = worker_dirs("h_noinputs_" + label)
        (inbox / (key + ".md")).write_text(text, encoding="utf-8")
        # passes the legacy sidecar shape check (out_dir present) but carries no inputs to verify
        variants = [{"schema": SIO.META_SCHEMA, "outputs": ["b.py"], "out_dir": str(tmp / "o")},
                    {"schema": SIO.META_SCHEMA, "out_dir": str(tmp / "o"), "inputs": []},
                    {"schema": SIO.META_SCHEMA, "out_dir": str(tmp / "o"), "inputs": [{"dir": str(inp)}]}]
        for meta in variants:
            (inbox / (key + ".swarm.json")).write_text(json.dumps(meta), encoding="utf-8")
            res, why, built = run_start(inbox, jobs, key)
            assert res == "hold" and "swarm input verification required" in why, (label, meta, res, why)
            assert not built and (inbox / (key + ".md")).is_file(), label


def test_malformed_sidecar_in_inbox_holds():
    for label, key, text in cases():
        tmp, inbox, jobs, inp = worker_dirs("h_badjson_" + label)
        (inbox / (key + ".md")).write_text(text, encoding="utf-8")
        (inbox / (key + ".swarm.json")).write_text("{not json", encoding="utf-8")
        res, why, built = run_start(inbox, jobs, key)
        assert res == "hold", (label, res, why)
        assert not built and (inbox / (key + ".md")).is_file(), label


def test_unreadable_sidecar_in_job_folder_on_retry_holds():
    """Retry after a hold: the sidecar already sits in the job folder; a corrupt/unreadable copy is never skipped."""
    for label, key, text in cases():
        for bad in ("{truncated", "[]", ""):
            tmp, inbox, jobs, inp = worker_dirs("h_retry_" + label)
            (inbox / (key + ".md")).write_text(text, encoding="utf-8")
            (jobs / key).mkdir(parents=True)
            (jobs / key / W.SWARM_CHILD_META).write_text(bad, encoding="utf-8")
            res, why, built = run_start(inbox, jobs, key)
            assert res == "hold" and "sidecar is missing or unreadable" in why, (label, bad, res, why)
            assert not built and (inbox / (key + ".md")).is_file(), label


def test_failed_reread_after_move_still_verifies_with_parsed_sidecar():
    """The moved sidecar is never re-read optionally: a re-read returning None (load_json default) cannot skip the
    check - stale inputs still fail, accepted inputs still start."""
    none_reader = {"load_json": lambda p, default=None: default}
    for label, key, text in cases():
        tmp, inbox, jobs, inp = worker_dirs("h_reread_" + label)
        (inbox / (key + ".md")).write_text(text, encoding="utf-8")
        meta = good_meta(tmp, inp, reassemble="reassemble" in label)
        (inp / "a.py").write_text("stale\n", encoding="utf-8")  # delayed sync after the receipt was taken
        (inbox / (key + ".swarm.json")).write_text(json.dumps(meta), encoding="utf-8")
        res, why, built = run_start(inbox, jobs, key, none_reader)
        assert res == "fail" and "p__s1" in why, (label, res, why)
        assert not built and (inbox / (key + ".md")).is_file(), label
        # accepted tree: the retry reads the moved sidecar strictly and starts
        (inp / "a.py").write_text("accepted\n", encoding="utf-8")
        res, why, built = run_start(inbox, jobs, key, none_reader)
        assert res == "built" and built, (label, res, why)


def test_reread_on_retry_uses_strict_job_folder_sidecar():
    """Sidecar moved on an earlier (held) attempt: the retry verifies it from the job folder, also with stale input."""
    for label, key, text in cases():
        tmp, inbox, jobs, inp = worker_dirs("h_retry_ok_" + label)
        (inbox / (key + ".md")).write_text(text, encoding="utf-8")
        (jobs / key).mkdir(parents=True)
        meta = good_meta(tmp, inp, reassemble="reassemble" in label)
        (jobs / key / W.SWARM_CHILD_META).write_text(json.dumps(meta), encoding="utf-8")
        (inp / "a.py").write_text("stale\n", encoding="utf-8")
        res, why, built = run_start(inbox, jobs, key, {"load_json": lambda p, default=None: default})
        assert res == "fail" and "p__s1" in why, (label, res, why)
        assert not built, label


def test_not_required_jobs_still_start_without_sidecar():
    _, _, indep = briefs()
    for key, text in (("plain__a1", "title: t\nkind: coding\n\nReply OK\n"), ("p__s1__a1", indep)):
        tmp, inbox, jobs, inp = worker_dirs("h_plain_" + key.replace("_", ""))
        (inbox / (key + ".md")).write_text(text, encoding="utf-8")
        res, why, built = run_start(inbox, jobs, key)
        assert res == "built", (key, res, why)


# ---- INTEGRATION: kill_pid strictness -----------------------------------------------------------------------------
MIXED = [(255, "", 'ERROR: The process "4242" not found.\nssh: connection unexpectedly closed'),
         (255, "", 'ERROR: The process "4242" not found.'),
         (1, "", 'ERROR: The process "4242" not found.\r\nkex_exchange_identification: Connection closed by remote host'),
         (1, "", 'ERROR: The process "4242" not found.'),
         (128, "", 'ERROR: The process "4242" not found.\nClient_loop: send disconnect: Connection reset'),
         (128, "", 'ssh: connect to host scar port 22: Connection refused\nERROR: The process "4242" not found.'),
         (128, "", 'ERROR: The process "4242" not found.\nERROR: The process "4242" not found.'),
         (128, "partial output", 'ERROR: The process "4242" not found.'),
         (128, "", 'ERROR: The process "42420" not found.'),
         (128, "", 'xERROR: The process "4242" not found. (retrying)'),
         (128, "", "")]


def test_kill_pid_rejects_mixed_diagnostics_and_transport_exit_codes():
    for dev in ({"local": True}, {"ssh": "scar"}):
        for res in MIXED:
            with patch.object(D, "run", return_value=res):
                assert D.kill_pid(dev, 4242) is False, (dev, res)
        for ok in ((128, "", 'ERROR: The process "4242" not found.\r\n'),
                   (128, "\r\n", '\r\nERROR:  The process "4242" not found.  \r\n')):
            with patch.object(D, "run", return_value=ok):
                assert D.kill_pid(dev, 4242) is True, (dev, ok)


def test_ambiguous_kill_keeps_cancellation_intent_and_reservations():
    for i, res in enumerate(MIXED[:5]):
        H.LOGS.clear()
        env, child = G.cancel_env("h_cancel_mixed_%d" % i, None)
        try:
            child.update(is_build=True, game="mixgame", kind="game-build")
            with patch.object(D, "run", return_value=res):
                env.d.collect(env.c)
            assert child["state"] == "publish-unknown" and child.get("publication"), (res, child["state"])
            assert not any(h.get("event") == "cancelled" for h in child.get("history", [])), res
            assert env.d.swarm_cancel_reason(child) == "swarm parent closed", res
            st = env.d.device_states(env.c, now=time.time())["scar"]
            assert st["running"] >= 1, ("device slot retained", res)
            assert st["pending_pct"] > 0, ("RAM reservation retained", res)
            running = [x for x in env.d.jobs.values() if x.get("state") in ("running", "publish-unknown")]
            other = {"id": "other", "is_build": True, "game": "mixgame"}
            ok, why = D.build_cap_ok(other, running, 1, 1)
            assert not ok, ("build reservation retained", res, why)
            assert logs_have("KILL-FAIL pid=4242"), res
        finally:
            env.close()


def test_definitive_absent_still_completes_cancellation():
    env, child = G.cancel_env("h_cancel_ok", None)
    try:
        with patch.object(D, "run", return_value=(128, "", 'ERROR: The process "4242" not found.\r\n')):
            env.d.collect(env.c)
        assert child["state"] == "cancelled" and "publication" not in child, child["state"]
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
