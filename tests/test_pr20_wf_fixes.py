"""PR #20 review-gate fix tests: workflow_auto guards."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "orchestrator"))
import workflow_auto as w

SHA, NEW = "a" * 40, "b" * 40
SIG = ("Reviewer: r1\nModel: opus\nCommit reviewed: {sha}\nDate (PT): 2026-12-26 03:00\n"
       "Verdict: PASS\nSigned-off: r1")


def pr(n=12, sha=SHA, **k):
    d = {"number": n, "state": "OPEN", "isDraft": False, "headRefOid": sha,
         "boss_ok": True, "boss_ok_sha": sha}
    d.update(k)
    return d


def sig(sha=SHA):
    return w.parse_signature(SIG.format(sha=sha))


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

    def test_run_tick_never_raises(self):
        bad = type("X", (), {"review": 1})()
        r = w.run_tick([None, pr(20)], [None], {"20": sig()}, {}, bad, None, now=100)
        self.assertEqual(r, {"reviewed": [], "merged": [], "relaunched": []})

    def test_relaunch_host_allowlist(self):
        for p in (plan(host="NUC 1"), plan(device="scar"), plan(target="acer"), plan(host="nuc1.lan"),
                  plan(host="scar-laptop"), plan(host="retard"), plan(host="192.168.1.5", name="Scar"),
                  plan(host="nuc2", worker="nuc1"), plan(host=None), plan(host="")):
            o = Ops()
            self.assertEqual(w.relaunch_blocked([p], {}, o.relaunch, o.get_plan, now=100), [])
            self.assertEqual(o.calls, [])
        A = self.assertEqual
        A(w.relaunch_blocked([plan(host="nuc-2")], {}, Ops().relaunch, Ops().get_plan, now=100), ["W-1"])
        A(w.relaunch_blocked([plan(host="nuc3", device="scar")], {}, Ops().relaunch, Ops().get_plan, now=100), [])

    def test_relaunch_host_reasons_and_plan_name_is_not_a_host(self):
        # Missing identity field and disallowed host are distinct, testable reasons.
        self.assertEqual(w.relaunch_block_reason(plan(host=None), {}, now=100), "host missing")
        self.assertEqual(w.relaunch_block_reason(plan(host=""), {}, now=100), "host missing")
        self.assertEqual(w.relaunch_block_reason(plan(host="scar"), {}, now=100), "host not permitted")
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
