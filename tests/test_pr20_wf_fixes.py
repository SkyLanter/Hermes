"""PR #20 review-gate fix tests: workflow_auto guards."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "orchestrator"))
import workflow_auto as w

SHA, NEW = "a" * 40, "b" * 40
DS_SIG = ("Reviewer: deepseek-1214\nModel: deepseek-v4.1-flash-1214\nCommit reviewed: {sha}\n"
          "Date (PT): 2026-12-26 03:00 PT\nVerdict: PASS\nSigned-off: deepseek-1214")
SN_SIG = ("Reviewer: sonnet-5.6\nModel: claude-sonnet-5-6\nCommit reviewed: {sha}\n"
          "Date (PT): 2026-12-26 03:00 PT\nVerdict: PASS\nSigned-off: sonnet-5.6")


def pr(n=12, sha=SHA, **k):
    d = {"number": n, "state": "OPEN", "isDraft": False, "headRefOid": sha,
         "baseRefName": "main", "files": ["orchestrator/x.py"],
         "boss_ok": True, "boss_ok_sha": sha,
         "mergeable": True, "mergeStateStatus": "CLEAN"}
    d.update(k)
    d.setdefault("boss_ok", True)
    d.setdefault("boss_ok_sha", d["headRefOid"])
    return d


def sig(sha=SHA, verdict=None):
    """Both required review signatures (DeepSeek 1214 + Sonnet 5.6) on this head sha."""
    out = []
    for text in (DS_SIG, SN_SIG):
        s = text.format(sha=sha)
        if verdict:
            s = s.replace("Verdict: PASS", "Verdict: " + verdict)
        out.append(w.parse_signature(s))
    return out


def plan(wid="W-1", **k):
    d = {"work_id": wid, "state": "blocked", "note": "worker timed out", "host": "nuc2"}
    d.update(k)
    return d


class Ops:
    def __init__(self, m=True, r=True):
        self.calls, self.m, self.r = [], m, r

    def review(self, n, s):
        self.calls.append(("review", n, s))

    def merge(self, n, s):
        self.calls.append(("merge", n, s))
        if not self.m:
            raise RuntimeError("boom")

    def get_pr(self, n):
        return {"state": "MERGED" if self.m else "OPEN", "merged": self.m}

    def relaunch(self, wid, p):
        self.calls.append(("relaunch", wid))

    def get_plan(self, wid):
        return {"state": "running" if self.r else "blocked"}


GO = lambda n, s: [{"conclusion": "SUCCESS"}]


class WFFixTests(unittest.TestCase):
    def test_review_skips_signed_head_and_keeps_sync_done(self):
        o, st = Ops(), {}
        self.assertEqual(w.auto_review([pr(12)], {}, o.review, now=100, sigs={"12": sig()}), [])
        self.assertEqual(o.calls, [])
        def go(n, s):
            st["reviews"][str(n)] = {"sha": s, "status": "done", "attempts": 1}
        self.assertEqual(w.auto_review([pr(12)], st, go, now=100), [12])
        self.assertEqual(st["reviews"]["12"]["status"], "done")
        self.assertEqual(w.auto_review([pr(12)], st, Ops().review, now=200), [])

    def test_verdict_at_head_accepts_fail_and_short_sha(self):
        A = self.assertEqual
        A(w.verdict_at_head(sig(), SHA), "PASS")
        A(w.verdict_at_head(sig(verdict="FAIL: relaunch refuses every real plan"), SHA), "FAIL")
        A(w.verdict_at_head(sig(verdict="FIX at this head"), SHA), "FIX")
        A(w.verdict_at_head(sig(sha=SHA[:7]), SHA), "PASS")
        A(w.verdict_at_head(sig(verdict="FAIL: reason", sha=SHA[:10]), SHA), "FAIL")
        A(w.verdict_at_head(sig(sha=NEW[:7]), SHA), None)
        A(w.verdict_at_head(sig(sha="abc"), SHA), None)
        A(w.verdict_at_head(sig(verdict="MAYBE"), SHA), None)
        # A completed FAIL review at the head is not queued again.
        o = Ops()
        A(w.auto_review([pr(12)], {}, o.review, now=100, sigs={"12": sig(verdict="FAIL: bug")}), [])
        A(o.calls, [])
        # A short-SHA PASS review at the head is not queued again either.
        o2 = Ops()
        A(w.auto_review([pr(12)], {}, o2.review, now=100, sigs={"12": sig(sha=SHA[:7])}), [])
        A(o2.calls, [])

    def test_merge_guards_base_and_protected_files(self):
        A = self.assertEqual
        for p in (pr(baseRefName="master"), pr(baseRefName=None), pr(files=["SOUL.md"]),
                  pr(files=["C:/hermes/home/SOUL.md"]), pr(files=[{"path": "vault/soul.md"}]),
                  pr(files=[{"filename": "SOUL.md"}]), pr(files=[{"previous_filename": "SOUL.md"}]),
                  pr(files=[{}]), pr(files=[None]), pr(files=[1]),
                  pr(files=["x.py"], changedFiles=2), pr(files=["f%03d.py" % i for i in range(100)]),
                  pr(files=None), pr(files=[])):
            o = Ops()
            A(w.auto_merge([p], {"12": sig()}, {}, o, GO, now=100), [])
            A(o.calls, [])
        o = Ops()
        A(w.auto_merge([pr()], {"12": sig()}, {}, o, GO, now=100), [12])
        A(o.calls, [("merge", 12, SHA)])

    def test_run_tick_never_raises_and_reports_stage_errors(self):
        bad = type("X", (), {"review": 1})()
        r = w.run_tick([None, pr(20)], [None], {"20": sig()}, {}, bad, None, now=100)
        self.assertEqual(r, {"reviewed": [], "merged": [], "relaunched": []})
        msgs = []
        r2 = w.run_tick([pr(12)], [], {}, {"reviews": 5}, Ops(), GO, now=100, report=msgs.append)
        self.assertEqual(r2, {"reviewed": [], "merged": [], "relaunched": []})
        r3 = w.run_tick([pr(12)], [plan()], {"12": sig()}, {"merges": 5, "relaunches": 5},
                        Ops(), GO, now=100, report=msgs.append)
        self.assertEqual(r3, {"reviewed": [], "merged": [], "relaunched": []})
        self.assertEqual(sorted(msgs), ["WORKFLOW merge ERROR AttributeError",
                                        "WORKFLOW relaunch ERROR AttributeError",
                                        "WORKFLOW review ERROR AttributeError"])

    def test_restricted_host_retard(self):
        self.assertTrue(w.is_restricted_host("retard"))
        self.assertFalse(w.host_allowed("retard"))

    def test_relaunch_host_allowlist(self):
        for p in (plan(host="NUC 1"), plan(device="scar"), plan(target="acer"), plan(host="nuc1.lan"),
                  plan(host="scar-laptop"), plan(host="retard"), plan(host="192.168.1.5", name="Scar"),
                  plan(host="nuc2", worker="nuc1")):
            o = Ops()
            self.assertEqual(w.relaunch_blocked([p], {}, o.relaunch, o.get_plan, now=100), [])
            self.assertEqual(o.calls, [])
        A = self.assertEqual
        A(w.relaunch_blocked([plan(host="nuc-2")], {}, Ops().relaunch, Ops().get_plan, now=100), ["W-1"])
        A(w.relaunch_blocked([plan(host="nuc3", device="scar")], {}, Ops().relaunch, Ops().get_plan, now=100), [])

    def test_relaunch_host_reasons_and_plan_name_is_not_a_host(self):
        # A disallowed host identity is blocked; a missing identity field is the normal
        # host-agnostic plan shape (placement is the router's job) and relaunches.
        self.assertEqual(w.relaunch_block_reason(plan(host="scar"), {}, now=100), "host not permitted")
        real = {"work_id": "W-9", "state": "blocked", "note": "worker timed out", "briefs": []}
        self.assertIsNone(w.relaunch_block_reason(real, {}, now=100))
        self.assertEqual(w.relaunch_blocked([real], {}, Ops().relaunch, Ops().get_plan, now=100), ["W-9"])
        self.assertIsNone(w.relaunch_block_reason(plan(host=None), {}, now=100))
        self.assertIsNone(w.relaunch_block_reason(plan(host=""), {}, now=100))
        # A plan title in "name" is not treated as a host identity field.
        p = plan(host="nuc2", name="W-20261226-190056-o-9beeb3b1b937 job title")
        self.assertEqual(w.relaunch_blocked([p], {}, Ops().relaunch, Ops().get_plan, now=100), ["W-1"])

    def test_relaunch_allowed_host_forms(self):
        # Real host spellings on NUC 2 / NUC 3 still relaunch; one bad identity field blocks.
        for host in ("nuc2", "nuc3", "NUC 2", "nuc2.local", "nuc2.lan", "nuc2home", "nuc2worker"):
            o = Ops()
            self.assertEqual(w.relaunch_blocked([plan(host=host)], {}, o.relaunch, o.get_plan, now=100),
                             ["W-1"], host)
        o = Ops()
        p = plan(host="nuc2", device="nuc3")
        self.assertEqual(w.relaunch_blocked([p], {}, o.relaunch, o.get_plan, now=100), ["W-1"])
        self.assertEqual(w.relaunch_block_reason(plan(host="nuc2", worker="nuc1"), {}, now=100),
                         "host not permitted")

    def test_auto_review_int_keyed_sigs_skips_signed_head(self):
        o = Ops()
        self.assertEqual(w.auto_review([pr(12)], {}, o.review, now=100, sigs={12: sig()}), [])
        self.assertEqual(o.calls, [])

    def test_auto_review_go_error_records_error_once(self):
        st = {}
        def boom(n, s):
            st["reviews"][str(n)] = {"sha": s, "status": "partial"}
            raise RuntimeError("dispatch failed")
        self.assertEqual(w.auto_review([pr(12)], st, boom, now=100), [])
        self.assertEqual(st["reviews"]["12"], {"sha": SHA, "status": "error", "at": 100, "attempts": 1})
        # Within the retry cooldown the error head is not queued again.
        self.assertEqual(w.auto_review([pr(12)], st, Ops().review, now=150), [])


if __name__ == "__main__":
    unittest.main()
