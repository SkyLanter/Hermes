import re,time
def _nw(n):return time.time() if n is None else n
PRIORITY_MERGE_SET=(6,12,13,15,17,18,20)
PRIORITY_PRS=frozenset(PRIORITY_MERGE_SET)
RELAUNCH_LIMIT,RELAUNCH_COOLDOWN_S,MERGE_RETRY_COOLDOWN_S=2,300,900
PH=("<","tbd","todo","n/a","yyyy-mm-dd")
STICKY=re.compile(r"(?i)exhausted|dropped|cancel|soul\.md|merge conflict|review (still failing|could not run|said no)")
TRANSIENT=re.compile(r"(?i)timed? ?out|worker (failed|lost|unreachable)|no result|failed|error|killed|empty result|unreachable")
FIELDS=(("reviewer","reviewer"),("model","model"),("date",r"(?:date|time|date/time)\s*\(pt\)"),("verdict","verdict"),("signed_off",r"signed[- ]off(?:-by)?"),("commit","commit reviewed"))
def _ok(v):
 x=str(v or "").strip();return bool(x) and not any(p in x.lower() for p in PH)
def parse_signature(t):
 o={}
 for ln in str(t or "").splitlines():
  for k,rx in FIELDS:
   m=re.match(rf"(?i)^{rx}\s*:\s*(.+)$",ln.replace("**","").strip())
   if m and _ok(m.group(1)):o[k]=m.group(1).strip()
 return o
def review_passed(s,sha):
 return isinstance(s,dict) and bool(sha) and all(_ok(s.get(k)) for k,_ in FIELDS) and str(s.get("verdict","")).strip().upper()=="PASS" and str(s.get("commit","")).strip().lower()==str(sha).lower()
def auto_review(prs,st,go):
 rev,q=st.setdefault("reviews",{}),[]
 for p in prs:
  n,sha,r=p.get("number"),p.get("headRefOid") or "",rev.get(str(p.get("number"))) or {}
  if p.get("state")!="OPEN" or p.get("isDraft") or not sha or (r.get("sha")==sha and r.get("status") in ("running","done","pass","fix")):continue
  try:go(n,sha);rev[str(n)]={"sha":sha,"status":"running"};q.append(n)
  except Exception as e:rev[str(n)]={"sha":sha,"status":"error"}
 return q
def merge_block_reason(p,rec,s,checks=None,now=None):
 now=_nw(now);rec=rec or {}
 if p.get("number") not in PRIORITY_PRS:return "not priority"
 if p.get("state")!="OPEN" or p.get("isDraft") or p.get("merged"):return "not ready"
 if not review_passed(s or {},p.get("headRefOid")):return "no review"
 if checks is not None and (not checks or any(c.get("conclusion")!="SUCCESS" for c in checks)):return "checks red"
 if rec.get("sha")==p.get("headRefOid") and rec.get("status")=="error" and now-float(rec.get("at",0))<MERGE_RETRY_COOLDOWN_S:return "merge cooldown"
 return None
def auto_merge(prs,sigs,st,gh,checks_for=None,now=None):
 now=_nw(now);mm,out=st.setdefault("merges",{}),[]
 for p in prs:
  n,sha=p.get("number"),p.get("headRefOid") or "";rec=mm.setdefault(str(n),{})
  if merge_block_reason(p,rec,(sigs or {}).get(str(n)),checks_for(n,sha) if checks_for else None,now):continue
  try:
   gh.merge(n,sha);b=gh.get_pr(n) or {}
   if b.get("state")!="MERGED" and not b.get("merged"):raise RuntimeError("x")
   rec.update(sha=sha,status="merged",at=now);out.append(n)
  except Exception as e:rec.update(sha=sha,status="error",at=now)
 return out
def relaunch_block_reason(p,rec,now=None):
 now=_nw(now);rec=rec or {}
 if p.get("state")!="blocked":return "not blocked"
 if (p.get("reviewer") or {}).get("status")=="exhausted" or "review" in str(p.get("hold") or "").lower():return "review"
 s=str(p.get("note") or p.get("blocked_reason") or "")
 if STICKY.search(s) or not TRANSIENT.search(s):return "not transient"
 if int(rec.get("count",0))>=RELAUNCH_LIMIT:return "limit"
 if rec.get("at") and now-float(rec["at"])<RELAUNCH_COOLDOWN_S:return "cooldown"
 return None
def relaunch_blocked(plans,st,launch,get_plan,now=None):
 now=_nw(now);rel,out=st.setdefault("relaunches",{}),[]
 for p in plans:
  wid=p.get("work_id") or p.get("id")
  if not wid:continue
  rec=rel.setdefault(str(wid),{})
  if relaunch_block_reason(p,rec,now):continue
  try:
   launch(wid,p)
   if (get_plan(wid) or {}).get("state")!="running":raise RuntimeError("x")
   rec.update(count=int(rec.get("count",0))+1,at=now);out.append(wid)
  except Exception as e:rec.update(at=now,last_error=type(e).__name__)
 return out
def run_tick(prs,plans,sigs,st,ops,checks_for=None,now=None):
 return {"reviewed":auto_review(prs,st,ops.review),"merged":auto_merge(prs,sigs,st,ops,checks_for,now),"relaunched":relaunch_blocked(plans,st,ops.relaunch,ops.get_plan,now)}
