"""Reviewer-notes round 2: follow-up fixes for defects found in the PR #138 Opus review."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "orchestrator"))
import hyper_active as h  # noqa: E402
import workflow_auto as w  # noqa: E402

SHA = "a" * 40
SIG = ("Reviewer: r1\nModel: opus\nCommit reviewed: {sha}\nDate (PT): 2026-12-26 03:00\n"
       "Verdict: PASS\nSigned-off: r1")
SIGMAP = lambda: {"12": w.parse_signature(SIG.format(sha=SHA))}


def pr(**k):
    d = {"number": 12, "state": "OPEN", "isDraft": False, "headRefOid": SHA, "baseRefName": "main",
         "files": ["orchestrator/x.py"], "boss_ok": True, "boss_ok_sha": SHA,
         "mergeable": True, "mergeStateStatus": "CLEAN"}
    d.update(k)
    return d


class Ops:
    def __init__(self):
        self.calls = []

    def merge(self, n, s):
        self.calls.append(("merge", n, s))

    def get_pr(self, n):
        return {"state": "MERGED"}


class Round2WorkflowTests(unittest.TestCase):
    def test_stale_running_review_does_not_block_merge(self):
        o = Ops()
        st = {"reviews": {"12": {"sha": SHA, "status": "running", "at": 1}}}
        out = w.auto_merge([pr()], SIGMAP(), st, o, lambda n, s: [{"conclusion": "SUCCESS"}], now=100000)
        self.assertEqual(out, [12])

    def test_pass_signature_marks_running_record_done(self):
        st = {"reviews": {"12": {"sha": SHA, "status": "running", "at": 1, "attempts": 1}}}
        calls = []
        out = w.auto_review([pr()], st, lambda n, s: calls.append((n, s)), now=100, sigs=SIGMAP())
        self.assertEqual(out, [])
        self.assertEqual(calls, [])
        self.assertEqual(st["reviews"]["12"]["status"], "done")


class Round2DispatchTests(unittest.TestCase):
    def test_failover_second_worker_takes_items_first_failed(self):
        q = [{"id": "a"}, {"id": "b"}]
        starts = []

        def start(host, item):
            if host == "nuc2":
                raise RuntimeError("nuc2 refused")
            starts.append((host, item["id"]))

        out = h.dispatch_open(q, [{"host": "nuc2"}, {"host": "nuc3"}], lambda w_: 2, start,
                              log=lambda m: None)
        self.assertEqual(starts, [("nuc3", "a"), ("nuc3", "b")])
        self.assertEqual(q, [])
        self.assertEqual(sorted(i for _, i in out), ["a", "b"])

    def test_room_read_once_per_worker(self):
        calls = []

        def room(worker):
            calls.append(worker["host"])
            return 1

        q = [{"id": "a"}, {"id": "b"}, {"id": "c"}]
        out = h.dispatch_open(q, [{"host": "nuc2"}], room, lambda h_, i: None, log=lambda m: None)
        self.assertEqual(len(out), 1)
        self.assertEqual(calls, ["nuc2"])
        self.assertEqual(len(q), 2)


if __name__ == "__main__":
    unittest.main()
