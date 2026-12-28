import importlib.util, json, sys
from pathlib import Path
DIR = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("rr_under_test", str(DIR / "__init__.py"))
rr = importlib.util.module_from_spec(spec); spec.loader.exec_module(rr)
logs=[]; naps={"n":0}
rr._log = lambda m: logs.append(str(m))
rr._nap = lambda s: (naps.__setitem__("n",naps["n"]+1) or True)
rr._resolve_chain = lambda cfg: []
base={"enabled":True,"chain":["x"],"all_limited_wait_s":1,"all_limited_max_wait_s":2,
      "fallback":{"model":"deepseek-v4.1-flash-1214-uncensored","host":"api.openuncensored.com"},
      "fallback_enabled":False,"trigger_models":[],"log_snippets":False}
rr._settings = lambda: dict(base)
req={"messages":[{"role":"user","content":"hi"}]}
kw=dict(request=req, next_call=lambda r: "NEXT", session_id="s1", turn_id="t1",
        model="deepseek-v4.1-flash-1214-uncensored", base_url="https://api.openuncensored.com",
        api_mode="chat_completions", api_call_count=1)
err=None; out=None
try:
    out = rr.llm_execution_middleware(**kw)
except RuntimeError as e:
    err=str(e)
give=[l for l in logs if "GIVE-UP" in l]
res={"case":"max_wait_2s","raised":bool(err),"error":err,"out":out,"naps":naps["n"],"give_up_logged":bool(give),
     "give_up_line":give[-1] if give else "", "log_tail":logs[-3:]}
ok = bool(err) and "all providers still limited" in err and naps["n"]==2 and bool(give)
naps["n"]=0; logs.clear(); calls={"n":0}
def nap_interrupt(s):
    calls["n"]+=1; return calls["n"]<2
rr._nap = nap_interrupt
base["all_limited_max_wait_s"]=0
out2 = rr.llm_execution_middleware(**kw)
res["case_unbounded"]={"returned":out2,"naps":calls["n"]}
ok = ok and out2=="NEXT"
print(json.dumps({"ok":ok,"tests":[res]},indent=1))
sys.exit(0 if ok else 1)
