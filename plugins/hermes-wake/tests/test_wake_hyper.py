"""Hyper proactive wake tests: wake always acts and always reports one short line."""
import sys, unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace as NS
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import hyper_proactive as HP  # noqa: E402
PT = timezone(timedelta(hours=-8)); NOW = datetime(2026, 12, 26, 14, 0, tzinfo=PT); T0 = NOW.timestamp()
SNAP = lambda dev=None, jobs=None, q=0: {"devices": {"devices": dev or {"nuc2": "on"}}, "prs": {"items": ["#25"]}, "router": {"queued": q}, "resultwatch": {"jobdir:%s:state" % k: v for k, v in (jobs or {}).items()}}
NOTE = lambda *t: NS(todos=[NS(id=i, status=s) for i, s in t])

def mk(fail=False):
    acted, sent = [], []
    def rep(line):
        if fail: return False
        sent.append(line); return True
    return HP.HyperProactive(lambda k, t: acted.append((k, t)) or True, rep, clock=lambda: T0), acted, sent

class HyperTest(unittest.TestCase):
    def test_wake_does_something(self):
        w, acted, sent = mk()
        w.tick(SNAP({"nuc2": "offline"}, {"W-7": "blocked"}), NOTE(("t-1", "open")))
        self.assertEqual(acted, [("fix", "nuc2"), ("relaunch", "W-7")])
        self.assertFalse(w.tick(SNAP({"nuc2": "offline"}, {"W-7": "blocked"}))["acted"])
        w2, acted2, sent2 = mk()
        w2.tick(SNAP(), NOTE(("t-1", "done"), ("t-2", "open")))
        self.assertEqual(acted2, [("start_next_todo", "t-2")])
        self.assertTrue(sent2[0].startswith("Hyper: started next todo t-2 ("))
        self.assertFalse(mk()[0].tick(SNAP(q=1), NOTE(("t-2", "open")))["acted"])
        v = HP.watch(SNAP({"nuc2": "offline"}, {"W-7": "blocked"}))
        self.assertEqual(v, {"gateways": [{"name": "nuc2", "ok": False}], "queue": [{"id": "W-7", "state": "blocked"}], "prs": ["#25"], "queued": 0})

    def test_no_executor_says_needs_and_never_claims_it_was_done(self):
        w = HP.HyperProactive(None, None, clock=lambda: T0)
        out = w.tick(SNAP({"nuc2": "offline"}))
        self.assertEqual(out["actions"], [{"kind": "fix", "target": "nuc2", "ok": True}])
        self.assertTrue(out["report"].startswith("Hyper: needs fix nuc2 ("))
        self.assertNotIn("fixed", out["report"])

    def test_always_reports_one_short_line(self):
        self.assertEqual(HP.HYPER_INTERVAL_SECONDS, 120)
        w, _, sent = mk()
        out = w.tick(SNAP({"nuc2": "offline"}))
        self.assertEqual((len(sent), out["reported"], sent[0]), (1, True, out["report"]))
        self.assertTrue(sent[0].startswith("Hyper: fixed nuc2 (") and sent[0].endswith("PT)"))
        self.assertNotIn("\n", sent[0]); self.assertLessEqual(len(sent[0]), HP.REPORT_MAX)
        wf, _, _ = mk(fail=True)
        o = wf.tick(SNAP({"nuc2": "offline"}))
        self.assertEqual((o["acted"], o["reported"], o["pending"]), (True, False, 1))
        got = []
        wf.report = lambda line: got.append(line) or True
        self.assertEqual((got, wf.tick(SNAP({"nuc2": "offline"}))["reported"]), ([o["report"]], True))


class HiddenDeviceTest(unittest.TestCase):
    def test_head_and_forbidden_devices_are_never_watched_or_acted_on(self):
        snap = SNAP({"nuc": "offline", "scar": "offline", "acer": "offline", "nuc1": "offline",
                     "NUC 1": "offline", "user@scar:22": "offline", "nuc2": "offline", "nuc10": "offline"})
        v = HP.watch(snap)
        self.assertEqual([g["name"] for g in v["gateways"]], ["nuc10", "nuc2"], "nuc10 is a worker; head forms are hidden")
        w, acted, _ = mk()
        w.tick(snap)
        self.assertEqual(acted, [("fix", "nuc10"), ("fix", "nuc2")])
        self.assertEqual(HP.watch(SNAP({"nuc3": "on"})), {"gateways": [{"name": "nuc3", "ok": True}],
                                                           "queue": [], "prs": ["#25"], "queued": 0})


if __name__ == "__main__":
    unittest.main()
