"""PR #20 combined tests (four behaviors + lint)."""
import ast,sys,unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"orchestrator"))
import workflow_auto as w,hyper_active as h
SHA,NEW="a"*40,"b"*40
SIG="Reviewer: r1\nModel: opus\nCommit reviewed: {sha}\nDate (PT): 2026-12-26 03:00\nVerdict: PASS\nSigned-off: r1"
def pr(n=12,sha=SHA,**k):
 d={"number":n,"state":"OPEN","isDraft":False,"headRefOid":sha};d.update(k);return d
def sig(sha=SHA):return w.parse_signature(SIG.format(sha=sha))
def plan(wid="W-1",**k):
 d={"work_id":wid,"state":"blocked","note":"worker timed out"};d.update(k);return d
class Ops:
 def __init__(self,m=True,r=True):self.calls,self.m,self.r=[],m,r
 def review(self,n,s):self.calls.append(("review",n,s))
 def merge(self,n,s):
  self.calls.append(("merge",n,s))
  if not self.m:raise RuntimeError("boom")
 def get_pr(self,n):return {"state":"MERGED" if self.m else "OPEN","merged":self.m}
 def relaunch(self,wid,p):self.calls.append(("relaunch",wid))
 def get_plan(self,wid):return {"state":"running" if self.r else "blocked"}
class R429(Exception):status_code=429
GO=lambda n,s:[{"conclusion":"SUCCESS"}]
AR,AM,AB,RT=w.auto_review,w.auto_merge,w.relaunch_blocked,w.run_tick
HW,DO,OP,RC,HT=h.hyper_wake,h.dispatch_open,h.order_providers,h.route_call,h.hyper_tick
class WFTests(unittest.TestCase):
 def test_signature(self):
  A,F=self.assertTrue,self.assertFalse
  A(w.review_passed(sig(),SHA));F(w.review_passed(sig(),NEW))
  F(w.review_passed(w.parse_signature(SIG.format(sha=SHA).replace("opus","TODO")),SHA))
  F(w.review_passed(dict(sig(),verdict="FAIL"),SHA))
 def test_auto_review(self):
  o,st=Ops(),{};A=self.assertEqual
  A(AR([pr(12),pr(13,isDraft=True),pr(14,state="CLOSED")],st,o.review),[12])
  A(AR([pr(12)],st,o.review),[]);A(AR([pr(12,sha=NEW)],st,o.review),[12])
  A(o.calls,[("review",12,SHA),("review",12,NEW)])
  st2={};A(AR([pr(12)],st2,lambda n,s:1/0),[]);A(AR([pr(12)],st2,lambda n,s:None),[12])
 def test_merge(self):
  o,st=Ops(),{};A=self.assertEqual;BAD=lambda n,x:[{"conclusion":"FAILURE"}]
  A(AM([pr(12)],{"12":sig()},st,o,GO,now=100),[12])
  for p,s,g in [(pr(12,sha=NEW),sig(),None),(pr(12),sig(),BAD),(pr(12),{},None)]:
   o2=Ops();A(AM([p],{"12":s},{},o2,g,now=100),[]);A(o2.calls,[])
  A(w.PRIORITY_MERGE_SET,(6,12,13,15,17,18,20))
  b,st2=Ops(m=False),{}
  A(AM([pr(12)],{"12":sig()},st2,b,now=100),[]);A(st2["merges"]["12"]["status"],"error")
  A(AM([pr(12)],{"12":sig()},st2,Ops(),now=200),[])
  A(AM([pr(12)],{"12":sig()},st2,Ops(),now=100+w.MERGE_RETRY_COOLDOWN_S),[12])
 def test_relaunch(self):
  o,st=Ops(),{};A=self.assertEqual
  A(AB([plan()],st,o.relaunch,o.get_plan,now=100),["W-1"])
  A(AB([plan()],st,o.relaunch,o.get_plan,now=100+w.RELAUNCH_COOLDOWN_S),["W-1"])
  A(AB([plan()],st,o.relaunch,o.get_plan,now=5000),[])
  for p in [plan(note="review could not run"),plan(reviewer={"status":"exhausted"},note="worker failed"),plan(note="plan was dropped"),plan(note="mystery")]:
   o2=Ops();A(AB([p],{},o2.relaunch,o2.get_plan,now=100),[]);A(o2.calls,[])
 def test_lint(self):
  root=Path(__file__).resolve().parents[1]
  for rel in ("orchestrator/workflow_auto.py","orchestrator/hyper_active.py","tests/test_pr20_hyper.py"):ast.parse((root/rel).read_text(encoding="utf-8"))
class HyperTests(unittest.TestCase):
 def test_wake(self):
  st,msgs={},[];A=self.assertEqual
  A(HW({"jobs":1},st,1000,msgs.append),[]);A(HW({"jobs":1},st,1060,msgs.append),[])
  A(HW({"jobs":2},st,1120,msgs.append),["jobs"]);A(HW({"jobs":1},st,1240,msgs.append),["jobs"])
  A(HW({"jobs":2},st,1300,msgs.append),[]);A(msgs,["CHANGE jobs"]*2)
 def test_dispatch(self):
  A=self.assertEqual;q=[{"id":"A","avoid_device":"nuc2"},{"id":"B"},{"id":"C"}]
  A(DO(q,[{"host":"nuc2"},{"host":"nuc3"}],lambda x:1 if x["host"]=="nuc2" else 2,lambda host,i:None),[("nuc2","A"),("nuc3","B"),("nuc3","C")])
  A(q,[]);q2=[{"id":"A"},{"id":"B"}];A(DO(q2,[{"host":"nuc2"}],lambda x:0,lambda host,i:None),[]);A(len(q2),2)
 def test_route(self):
  A=self.assertEqual;pv=[{"name":"slow","latency_ms":900},{"name":"fast","latency_ms":100},{"name":"limited","latency_ms":1,"limited":True}];st,tries={},[]
  A(OP(pv,st,10),["fast","slow"])
  def call(n):
   tries.append(n)
   if n=="fast":raise R429("429")
   return "ok"
  A(RC(pv,st,10,call),("slow","ok"));A(tries,["fast","slow"])
  A(OP(pv,st,20),["slow"]);A(OP(pv,st,10+h.ROUTE_429_COOLDOWN_S),["fast","slow"])
 def test_integration_tick(self):
  A=self.assertEqual;o=Ops()
  r=HT({"jobs":2},{"sig":{"jobs":"x"}},100,[{"id":"A"}],[{"host":"nuc2"}],lambda x:1,lambda host,i:None,
   [{"name":"fast","latency_ms":10},{"name":"slow","latency_ms":20}],{},lambda n:"ok",
   lambda:RT([pr(20)],[plan()],{"20":sig()},{},o,GO,now=100),lambda m:None)
  A(r["wake"],["jobs"]);A(r["started"],[("nuc2","A")]);A(r["provider_order"],["fast","slow"]);A(r["routed"],("fast","ok"))
  A(r["workflow"],{"reviewed":[20],"merged":[20],"relaunched":["W-1"]});A(r["priority_merge_set"],(6,12,13,15,17,18,20))
