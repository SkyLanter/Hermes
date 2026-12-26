import json, os, sys, tempfile, time, types, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "orchestrator"))
import pickup as p  # noqa: E402
D = lambda: Path(tempfile.mkdtemp())
class T(unittest.TestCase):
 def test_room_opens(self):
  q, ev = [{"id": "A"}, {"id": "B"}, {"id": "C"}], []
  ws = [{"host": "nuc2"}, {"host": "nuc3"}]; r = lambda m: (lambda w: m[w["host"]])
  s = p.dispatch_as_room_opens(q, ws, r({"nuc2": 1, "nuc3": 0}), lambda h, i: ev.append((h, i["id"], len(q))))
  self.assertEqual((s, [x["id"] for x in q], ev), ([("nuc2", "A")], ["B", "C"], [("nuc2", "A", 2)]))
  self.assertEqual(p.dispatch_as_room_opens(q, ws, r({"nuc2": 0, "nuc3": 2}), lambda h, i: None), [("nuc3", "B"), ("nuc3", "C")])
  self.assertEqual(q, [])
 def test_no_avoid_lock(self):
  q = [{"id": "A", "avoid_device": "nuc2", "avoid": ["nuc2", "nuc3"]}, {"id": "B", "avoid_devices": ["nuc2"]}]
  self.assertEqual(p.dispatch_as_room_opens(q, [{"host": "nuc2", "avoid": ["A"]}], lambda w: 1, lambda h, i: None), [("nuc2", "A")])
  self.assertNotIn("avoid_device", q[0]); self.assertEqual([x["id"] for x in q], ["B"])
 def test_queue_one_per_slot(self):
  d, br = D(), [{"stem": "s1"}, {"stem": "s2"}, {"stem": "s3"}]
  tgt = lambda b: d / (b["stem"] + ".md")
  wr = lambda b: tgt(b).write_text("x") and None; mk = lambda b: b.__setitem__("queued", True)
  self.assertEqual(p.queue_briefs(br, 2, tgt, lambda b: False, wr, mk), ["s1", "s2"])
  self.assertEqual(p.queue_briefs([br[2]], 1, tgt, lambda b: False, wr, mk), ["s3"])
 def test_tick_cache(self):
  f = D() / "W-1.json"; f.write_text(json.dumps({"work_id": "W-1", "state": "running"}, indent=2))
  c = p.PlanCache(); plan = c.load(f); c.load(f)
  self.assertEqual(c.parses, 1); self.assertFalse(c.save_if_changed(f, plan)); self.assertEqual(c.writes, 0)
  plan["state"] = "done"; self.assertTrue(c.save_if_changed(f, plan)); self.assertEqual(c.writes, 1)
 def test_due_inbox(self):
  od = D(); (od / "inbox").mkdir()
  a = od / "inbox" / "a.json"; a.write_text("{}"); os.utime(a, (time.time() - 10,) * 2)
  (od / "inbox" / "b.json").write_text("{}")
  (od / "inbox" / "b.json.retry").write_text(json.dumps({"next_at": time.time() + 600}))
  self.assertEqual([x.name for x in p.due_inbox(od)], ["a.json"])
 def test_brief_no_avoid(self):
  try: import orchestrator as o
  except ModuleNotFoundError: sys.modules["review_gate"] = types.ModuleType("review_gate"); import orchestrator as o
  b = {"stem": "s1", "kind": "coding", "phase": 1, "piece": "p", "done_means": "d", "avoid_device": "nuc2"}
  t = o.brief_text({"work_id": "W-1", "goal": "g", "context": "", "boss_words": "", "priority": "normal"}, b, [])
  self.assertNotIn("avoid_device", t)
if __name__ == "__main__":
 unittest.main()
