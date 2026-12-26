import hashlib,json
import workflow_auto as wf
PRIORITY_MERGE_SET=wf.PRIORITY_MERGE_SET
WAKE_DEDUPE_S,ROUTE_429_COOLDOWN_S=86400,60
VOL=frozenset({"ts","time","updated","checked_at","at"})
def _norm(o):
 if isinstance(o,dict):return {k:_norm(v) for k,v in sorted(o.items()) if k not in VOL}
 return [_norm(v) for v in o] if isinstance(o,list) else o
def hyper_wake(snap,st,now,report=lambda m:0):
 seen,sigs,out=st.setdefault("seen",{}),st.setdefault("sig",{}),[]
 for k,t in list(seen.items()):
  if now-float(t)>=WAKE_DEDUPE_S:del seen[k]
 for k,v in _norm(snap).items():
  s=hashlib.sha256(json.dumps(v,sort_keys=True,default=str).encode()).hexdigest()[:16];old=sigs.get(k)
  if old==s:continue
  sigs[k]=s;tag=k+":"+s
  if old is not None and tag not in seen:seen[tag]=now;out.append(k);report("CHANGE "+k)
 return out
def dispatch_open(queue,workers,room,start):
 out=[]
 for w in workers:
  host,left=w.get("host") or w.get("name"),int(room(w))
  while left>0 and queue:
   it=queue.pop(0);start(host,it);out.append((host,it.get("id") or it.get("stem")));left-=1
 return out
def order_providers(provs,st,now):
 cool=st.setdefault("cooldown",{})
 ok=[p for p in provs if not p.get("limited") and float(cool.get(p["name"],0))<=now]
 return [p["name"] for p in sorted(ok,key=lambda p:(float(p.get("latency_ms",1e9)),p["name"]))]
def route_call(provs,st,now,call):
 names=order_providers(provs,st,now)
 for n in names:
  try:return n,call(n)
  except Exception as e:
   if (getattr(e,"status",None) or getattr(e,"status_code",None))==429:st.setdefault("cooldown",{})[n]=now+ROUTE_429_COOLDOWN_S;continue
   raise
 return None,None
def hyper_tick(snap,wake_st,now,queue,workers,room,start,provs,route_st,call,workflow=None,report=lambda m:0):
 wake=hyper_wake(snap,wake_st,now,report);started=dispatch_open(queue,workers,room,start)
 order=order_providers(provs,route_st,now);routed=route_call(provs,route_st,now,call) if call else None
 return {"wake":wake,"started":started,"provider_order":order,"routed":routed,"workflow":workflow() if callable(workflow) else workflow,"priority_merge_set":PRIORITY_MERGE_SET}
