#!/usr/bin/env python
"""B7z tests: provider identity evidence, mid-run pin failover, live-router merge gate, rollback doc.

Plain python (no pytest), temp dirs only, no live dispatcher/worker/router touched, no network calls.
Run with the Python314 used by start-test-dispatcher.ps1:
  C:\\Users\\skyla\\AppData\\Local\\Programs\\Python\\Python314\\python.exe C:\\AI\\shared\\hermes-tuning\\repo-B7\\tune\\test-dispatcher\\tests\\test_r2_b7z.py
"""
import json
import logging
import re
import shutil
import sys
import tempfile
import time
import traceback
from pathlib import Path
from urllib.parse import urlparse


HERE = Path(__file__).resolve().parent
DISP_DIR = HERE.parent
REPO = HERE.parents[2]
sys.path.insert(0, str(DISP_DIR))
import dispatcher as D  # noqa: E402
import provider_spread as PS  # noqa: E402
PS.VERIFICATION_FILE = Path(__file__).parent / "fixtures" / "offline-providers.json"
PS.EVIDENCE_MAX_AGE_S = None  # offline fixtures carry epoch-1 stamps; age is tested in test_b7g_fixes
import worker as W  # noqa: E402

LOGS = []
D.log = lambda m: LOGS.append(str(m))
W.log = lambda m: LOGS.append("W:" + str(m))
D.notify_thread = lambda *a, **k: None


class _LogHandler(logging.Handler):
    def emit(self, record):
        LOGS.append(record.getMessage())


_PSLOG = logging.getLogger("provider_spread")
_PSLOG.addHandler(_LogHandler())
_PSLOG.setLevel(logging.INFO)
TMPROOT = Path(tempfile.mkdtemp(prefix="b7z-"))
GLOBALS = ("SHARED", "QUEUE", "DROPPED", "PAUSED", "JOBS_LOCAL", "BASE", "CFGF", "STATEF", "LOG")
DEV1 = {"nuc": {"local": True, "ram_gate_pct": 80, "max_jobs": 4, "ram_gb": 16}}
HEALTH = {"providers": {"openkodo": {"state": "ok"}, "opencode": {"state": "ok"}, "goat": {"state": "ok"}}}
DOC = REPO / "tune" / "proposed-live" / "provider-spread.md"
TEST_ROUTER = Path(r"C:\hermes\home\profiles\hermes-tune\plugins\refusal-router\router.yaml")
LIVE_MIRRORS = [
    REPO / "live" / "hermes-home" / "plugins" / "refusal-router" / "router.yaml",
    REPO / "live" / "profiles" / "HARD" / "plugins" / "refusal-router" / "router.yaml",
    REPO / "live" / "profiles" / "hermes-slave" / "plugins" / "refusal-router" / "router.yaml",
    REPO / "live" / "profiles" / "hermes-tune" / "plugins" / "refusal-router" / "router.yaml",
]
PRE = 1797500000.0   # Fri 2026-12-18, before Sun 2026-12-20 16:00 PT switch
POST = 1797900000.0  # after the switch (50/50)
CHECKS = []


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)
    CHECKS.append(msg)


# ---- dispatcher env (same temp-dir pattern as tests/test_b7d_provider_pin.py) -------------------------------
def make_cfg(**over):
    c = json.loads(json.dumps(D.DEFAULT_CFG))
    c["devices"] = json.loads(json.dumps(DEV1))
    c["primary"] = "nuc"
    c.update({"provider_health_enabled": False, "settle_s": 20, "peak_hold_enabled": False,
              "slack": {"enabled": False}, "reserve_gb": 2.0, "max_attempts": 2,
              "review": {"enabled": True, "mode": "hermes-self", "pass_score": 9, "min_loops": 5, "max_loops": 2}})
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(c.get(k), dict):
            c[k].update(v)
        else:
            c[k] = v
    return c


class Env:
    def __init__(self, name, **over):
        self.tmp = TMPROOT / name
        self.tmp.mkdir(parents=True, exist_ok=True)
        self._orig = {k: getattr(D, k) for k in GLOBALS}
        D.BASE = self.tmp / "base"
        D.SHARED = self.tmp / "jobs"
        D.QUEUE = self.tmp / "queue"
        D.DROPPED = self.tmp / "dropped"
        D.PAUSED = D.BASE / "PAUSED"
        D.JOBS_LOCAL = self.tmp / "jobs-local"
        D.CFGF = D.BASE / "config.json"
        D.STATEF = D.BASE / "state.json"
        D.LOG = D.BASE / "dispatcher.log"
        for p in (D.BASE, D.SHARED, D.QUEUE, D.DROPPED, D.JOBS_LOCAL, D.BASE / "inbox"):
            p.mkdir(parents=True, exist_ok=True)
        self.c = make_cfg(**over)
        D.CFGF.write_text(json.dumps(self.c), encoding="utf-8")
        self.d = D.D()
        LOGS.clear()

    def close(self):
        for k, v in self._orig.items():
            setattr(D, k, v)


def add_job(env, jid, title="swarm-part", parent=None, **kw):
    jd = D.SHARED / jid
    jd.mkdir(parents=True, exist_ok=True)
    brief = f"title: {title}\ndifficulty: easy\nreview: no\nnotify: no\nkind: coding\n\nWrite {jid}.\n"
    (jd / "brief.md").write_text(brief, encoding="utf-8")
    j = D.make_job(jid, title, brief, env.c)
    if parent:
        j.update({"swarm_parent": parent, "swarm_role": "subjob", "outputs": [], "depends_on": []})
    j.update(kw)
    env.d.jobs[jid] = j
    return j


def make_parent(env, children):
    p = add_job(env, "par", title="swarm-parent")
    p.update({"state": "swarming", "swarm_children": list(children),
              "swarm_plan": {"subjobs": [{"id": c} for c in children]}})
    env.d.jstatus(p)
    return p


def pin_dict(provider, jid):
    p = PS.pin_for(provider)
    p.update({"schema": "provider-spread/pin/1", "provider": provider, "model": PS.MODEL,
              "job_id": jid, "assigned_at": time.time()})
    return p


def pinned_child(env, jid, provider, state="running", **kw):
    j = add_job(env, jid, parent="par")
    j.update({"state": state, "device": "nuc", "started": time.time() - 5, "counted_attempts": 1,
              "_counted_this_attempt": True, "retries": 0, "provider_pin": pin_dict(provider, jid),
              "provider": provider})
    j.update(kw)
    env.d.jstatus(j)
    return j


# ---- 1. classify_provider_error --------------------------------------------------------------------------
def test_classify_provider_error():
    limits = ["HTTP 429 Too Many Requests", "ERROR 429 rate limit exceeded from commandcode",
              "usage limit reached for this window", "out of credits on GOAT", "quota exceeded",
              "provider limited: wait and retry later", "insufficient quota", "credit limit hit"]
    errors = ["HTTP 502 Bad Gateway", "503 Service Unavailable", "upstream provider unavailable",
              "ReadTimeout: timed out", "connection reset by peer", "connection refused",
              "invalid api key", "401 Unauthorized", "payment required", "api error 500"]
    for t in limits:
        check(PS.classify_provider_error(t) == "limit", f"limit: {t!r}")
    for t in errors:
        check(PS.classify_provider_error(t) == "error", f"error: {t!r}")
    for t in ["GATE FAIL: self_score 3 < 9; loops 1 < 5", "gate failed: self_score 4 < 9",
              "done.json status 'incomplete' != 'complete'", "loops 1 < 5", "", None]:
        check(PS.classify_provider_error(t) is None, f"not a provider error: {t!r}")
        check(PS.is_provider_error(t) is False, f"is_provider_error False: {t!r}")


# ---- 2. choose(avoid=...) --------------------------------------------------------------------------------
def test_choose_avoid():
    r = PS.choose(["a"], HEALTH, now=PRE)
    check(r["providers_used"] == ["openkodo"], f"n=1 -> openkodo: {r['providers_used']}")
    check(r["avoid"] == [], "avoid defaults empty")
    r = PS.choose(["a"], HEALTH, now=PRE, avoid=["openkodo"])
    check(r["assignments"][0]["provider"] == "goat", f"n=1 avoid kodo -> goat: {r['assignments'][0]['provider']}")
    check(r["avoid"] == ["openkodo"], "avoid echoed")
    r = PS.choose(["a"], HEALTH, now=PRE, avoid=["openkodo", "goat"])
    check(r["assignments"][0]["provider"] == "opencode_go", f"n=1 avoid kodo+goat -> opencode_go: {r['assignments'][0]['provider']}")
    r = PS.choose(["a", "b", "c", "d"], HEALTH, now=PRE, avoid=["openkodo"])
    check("openkodo" not in r["providers_used"], f"avoided kodo absent: {r['providers_used']}")
    check(sum(r["counts"].values()) == 4, f"counts sum 4: {r['counts']}")
    r = PS.choose(["a", "b"], HEALTH, now=PRE, avoid=["openkodo", "opencode_go", "goat"])
    check(r["mode"] == "hold" and r["hold"] is True and r["assignments"] == [], "all avoided -> hold")
    for bad in (["nebius"], "nebius"):
        try:
            PS.choose(["a"], HEALTH, now=PRE, avoid=bad)
            raise AssertionError(f"avoid {bad!r} must be refused")
        except PS.NebiusRefused:
            CHECKS.append("avoid nebius refused")


# ---- 3. failover: switch / hold / none / Nebius ----------------------------------------------------------
def test_failover_goat_limit_switch():
    r = PS.failover("goat", "HTTP 429 rate limit exceeded", subjob="par__s2",
                    running=[{"id": "par__s1", "provider": "openkodo"}, {"id": "par__s3", "provider": "opencode_go"}],
                    health=HEALTH, now=PRE)
    check(r["schema"] == "provider-spread/failover/1", "failover schema")
    check(r["action"] == "switch" and r["hold"] is False and r["queue"] is False, f"switch: {r['action']}")
    check(r["from_provider"] == "goat" and r["provider"] != "goat", f"moved off goat -> {r['provider']}")
    check(r["provider"] in ("openkodo", "opencode_go", "goat"), "allowed provider")
    check(r["error_class"] == "limit", f"class limit: {r['error_class']}")
    check(r["requeue"] == {"cls": "limit", "counts_attempt": False, "retries_used": 0, "parent_failed": False},
          f"requeue flags: {r['requeue']}")
    check(r["counted_attempt"] is False and r["retries_used"] == 0 and r["parent_failed"] is False, "no retry/parent fail")
    pin = r["pin"]
    check(pin["schema"] == "provider-spread/pin/1" and pin["provider"] == r["provider"] and pin["job_id"] == "par__s2"
          and pin["failover_from"] == "goat" and pin["model"] == PS.MODEL, f"pin fields: {pin}")
    check(r["launch_args"] == PS.launch_args(r["provider"]), f"launch_args: {r['launch_args']}")
    check(r["line"].startswith("PROVIDER-FAILOVER par__s2 from=goat class=limit -> switch "), f"line: {r['line']}")
    # running siblings keep their pins (fixed)
    fixed = {a["subjob"]: (a["provider"], a["fixed"]) for a in r["assignments"] if a["fixed"]}
    check(fixed.get("par__s1", (None,))[0] == "openkodo", f"s1 kept kodo: {fixed}")
    check(fixed.get("par__s3", (None,))[0] == "opencode_go", f"s3 kept opencode_go: {fixed}")
    # the new pin is accepted by the worker validator and builds the right argv
    v = W.validate_provider_pin(pin)
    check(v["provider"] == r["provider"], f"worker validates failover pin: {v['provider']}")
    d = TMPROOT / "pincheck"
    d.mkdir(parents=True, exist_ok=True)
    (d / "provider_pin.json").write_text(json.dumps(pin), encoding="utf-8")
    cfgw = {"hermes_cmd": ["hermes.exe"], "job_profile": "hermes-tune", "tools_dir": str(REPO / "tune" / "tools-b"),
            "hermes_home": str(TMPROOT)}
    cmd = W.build_hermes_cmd(cfgw, "title: tiny\nkind: coding\ndifficulty: easy\n\nReply OK\n", d)
    want = PS.pin_for(r["provider"])
    check(cmd[cmd.index("--provider") + 1] == want["cli_provider"] and cmd[cmd.index("-m") + 1] == want["cli_model"],
          f"worker cmd uses new provider: {cmd[4:12]}")
    check(cmd.count("--provider") == 1 and "--api-key" not in cmd, "one pin, no api-key flag")


def test_failover_opencode_go_error_switch():
    r = PS.failover("opencode_go", "HTTP 502 Bad Gateway from upstream", subjob="s3", health=HEALTH, now=PRE)
    check(r["action"] == "switch" and r["provider"] != "opencode_go", f"502 moves off opencode_go -> {r['provider']}")
    check(r["error_class"] == "error", f"class error: {r['error_class']}")
    check(r["requeue"]["cls"] == "limit" and r["requeue"]["counts_attempt"] is False, "502 still requeued as limit")
    check(r["pin"]["failover_from"] == "opencode_go", "pin failover_from opencode_go")
    # failed the only healthy non-kodo provider: avoid opencode_go + kodo limited -> goat
    h = {"providers": {"openkodo": {"state": "limited"}, "opencode": {"state": "ok"}, "goat": {"state": "ok"}}}
    r2 = PS.failover("opencode_go", "ReadTimeout: timed out", subjob="s3", health=h, now=PRE)
    check(r2["action"] == "switch" and r2["provider"] == "goat", f"timeout -> goat: {r2['provider']}")


def test_failover_hold_when_no_other_provider():
    h = {"providers": {"openkodo": {"state": "limited"}, "opencode": {"state": "limited"}, "goat": {"state": "ok"}}}
    r = PS.failover("goat", "usage limit reached", subjob="par__s2", health=h, now=PRE)
    check(r["action"] == "hold" and r["hold"] is True and r["queue"] is True, f"hold: {r}")
    check(r["provider"] is None and r["pin"] is None and r["assignments"] == [] and r["launch_args"] == [], "hold empty")
    check(r["held"] == ["par__s2"], f"held: {r['held']}")
    check(r["requeue"]["cls"] == "limit" and r["counted_attempt"] is False and r["parent_failed"] is False, "hold no count")
    check("-> HOLD queue" in r["line"], f"hold line: {r['line']}")
    # all three limited -> also hold
    h2 = {"providers": {"openkodo": {"state": "limited"}, "opencode": {"state": "limited"}, "goat": {"state": "limited"}}}
    r2 = PS.failover("opencode_go", "429", subjob="s1", health=h2, now=PRE)
    check(r2["action"] == "hold" and r2["queue"] is True, "all limited -> queue")


def test_failover_quality_error_is_none():
    for err in ("GATE FAIL: self_score 3 < 9; loops 1 < 5", "done.json status 'incomplete' != 'complete'",
                "loops 1 < 5", "review: self-review found missing tests"):
        r = PS.failover("goat", err, subjob="s1", health=HEALTH, now=PRE)
        check(r["action"] == "none" and r["hold"] is False and r["queue"] is False, f"quality none ({err!r}): {r['action']}")
        check(r["provider"] is None and r["pin"] is None and r["requeue"]["cls"] is None, "none leaves job alone")
        check(r["counted_attempt"] is None and r["retries_used"] == 0, "none no retry accounting")
    # empty error text from caller that says 'it failed' = treated as a provider error
    r = PS.failover("goat", "", subjob="s1", health=HEALTH, now=PRE)
    check(r["action"] == "switch" and r["error_class"] == "error", "empty error -> generic provider error")


def test_failover_never_nebius():
    for bad in ("nebius", "Nebius", "NEBIUS"):
        try:
            PS.failover(bad, "429", subjob="s1", health=HEALTH, now=PRE)
            raise AssertionError(f"failover {bad!r} must be refused")
        except PS.NebiusRefused:
            CHECKS.append(f"failover {bad} refused")
    try:
        PS.failover("openai", "429", subjob="s1", health=HEALTH, now=PRE)
        raise AssertionError("unknown provider must raise")
    except ValueError:
        CHECKS.append("unknown provider refused")
    for fp in ("goat", "opencode_go", "openkodo"):
        r = PS.failover(fp, "429", subjob="s1", health=HEALTH, now=PRE)
        check("nebius" not in json.dumps(r).lower(), f"no nebius in failover result ({fp})")


# ---- 4. simulated mid-run failures through the real dispatcher requeue ------------------------------------
def test_simulated_goat_limit_requeue_no_retry_no_parent_fail():
    env = Env("sim-goat-429")
    try:
        parent = make_parent(env, ["par__s1", "par__s2", "par__s3"])
        add_job(env, "par__s1", parent="par", state="queued", provider="openkodo")
        child = pinned_child(env, "par__s2", "goat")
        add_job(env, "par__s3", parent="par", state="queued", provider="opencode_go")
        err = "ERROR 429 rate limit exceeded from commandcode"
        check(D.classify_failure(err, "") == "limit", f"dispatcher classifies 429 as limit: {D.classify_failure(err, '')}")
        fo = PS.failover("goat", err, subjob="par__s2",
                         running=[{"id": "par__s1", "provider": "openkodo"}, {"id": "par__s3", "provider": "opencode_go"}],
                         health=HEALTH, now=time.time())
        check(fo["action"] == "switch" and fo["provider"] != "goat", f"failover switch: {fo['provider']}")
        child["provider_pin"] = fo["pin"]
        child["provider"] = fo["provider"]
        env.d.requeue(env.c, child, err, cls=fo["requeue"]["cls"])
        check(child["state"] == "queued", f"child queued after limit requeue: {child['state']}")
        check(int(child["counted_attempts"]) == 0, f"attempt refunded: {child['counted_attempts']}")
        check(int(child["retries"]) == 0, f"retries still 0: {child['retries']}")
        check(child["retry_class"] == "limit" and "provider limited" in child["hold_reason"], f"limit hold: {child['hold_reason']}")
        check(child.get("retry_not_before", 0) > time.time(), "retry_not_before set in the future")
        check(child["provider_pin"]["provider"] == fo["provider"] and child["provider_pin"]["failover_from"] == "goat",
              "next launch carries the new pin")
        check(parent["state"] == "swarming", f"parent untouched: {parent['state']}")
        check(not any(j.get("state") == "failed" for j in env.d.jobs.values()), "no job failed")
        check(any("REQUEUE par__s2 class=limit" in m for m in LOGS), "limit requeue log line")
        check(any("PROVIDER-FAILOVER par__s2 from=goat" in m for m in LOGS), "failover log line")
    finally:
        env.close()


def test_simulated_opencode_go_error_requeue_cls_limit():
    err = "HTTP 502 Bad Gateway from upstream"
    check(D.classify_failure(err, "") == "infra", f"default dispatcher would treat 502 as infra: {D.classify_failure(err, '')}")
    # without the B7z hook cls=infra counts a retry (and at max_attempts fails the child)
    env0 = Env("sim-ocgo-502-default")
    try:
        parent0 = make_parent(env0, ["p__s1"])
        c0 = pinned_child(env0, "p__s1", "opencode_go", counted_attempts=2, _counted_this_attempt=False)
        env0.d.requeue(env0.c, c0, err)  # default cls = infra
        check(c0["state"] == "failed", f"default path fails child at max_attempts: {c0['state']}")
        check(int(c0["retries"]) == 1, f"default path counts a retry: {c0['retries']}")
        check(parent0["state"] == "swarming", "parent state itself not changed by requeue (swarm tick would fail it)")
    finally:
        env0.close()
    # with the B7z hook: failover + cls=limit -> queued, refunded, retries 0, parent stays swarming
    env = Env("sim-ocgo-502")
    try:
        parent = make_parent(env, ["par__s1", "par__s2"])
        child = pinned_child(env, "par__s2", "opencode_go", counted_attempts=2, _counted_this_attempt=False)
        fo = PS.failover("opencode_go", err, subjob="par__s2",
                         running=[{"id": "par__s1", "provider": "openkodo"}], health=HEALTH, now=time.time())
        check(fo["action"] == "switch" and fo["provider"] != "opencode_go", f"502 fails over: {fo['provider']}")
        check(fo["error_class"] == "error" and fo["requeue"]["cls"] == "limit", "hook uses cls=limit")
        child["provider_pin"] = fo["pin"]
        env.d.requeue(env.c, child, err, cls=fo["requeue"]["cls"])
        check(child["state"] == "queued", f"child queued: {child['state']}")
        check(int(child["retries"]) == 0, f"retries not counted: {child['retries']}")
        check(child["retry_class"] == "limit", f"class limit: {child['retry_class']}")
        check(parent["state"] == "swarming", f"parent stays swarming: {parent['state']}")
        check(not any(j.get("state") == "failed" for j in env.d.jobs.values()), "no failed job")
        check(child["provider_pin"]["provider"] == fo["provider"] and child["provider_pin"]["failover_from"] == "opencode_go",
              "new pin stored for relaunch")
    finally:
        env.close()


def test_split_unchanged_1_of_10():
    r = PS.choose([f"s{i}" for i in range(10)], HEALTH, now=PRE)
    check((r["counts"]["openkodo"], r["counts"]["opencode_go"], r["counts"]["goat"]) == (1, 3, 6),
          f"pre-switch n=10 split unchanged: {r['counts']}")
    r2 = PS.choose([f"s{i}" for i in range(10)], HEALTH, now=POST)
    check((r2["counts"]["openkodo"], r2["counts"]["opencode_go"], r2["counts"]["goat"]) == (1, 5, 4),
          f"post-switch n=10 split unchanged: {r2['counts']}")


# ---- 5. router config / live-router merge gate -------------------------------------------------------------
def load_router(path):
    import yaml
    return yaml.safe_load(Path(path).read_text(encoding="utf-8"))


def trigger_match(cfg, model, url):
    """Mirror of refusal-router _trigger_match: model equal and (no host on the entry or host == url host)."""
    host = (urlparse(url).hostname or "").lower()
    for e in cfg.get("trigger_models") or []:
        if isinstance(e, str):
            if e == model:
                return True
        elif isinstance(e, dict) and str(e.get("model", "")) == model:
            eh = str(e.get("host") or "").strip().lower()
            if not eh or eh == host:
                return True
            # refusal-router also accepts subdomain/base-host style matches; exact host is enough for these slugs
            if host.endswith("." + eh) or eh.endswith("." + host):
                return True
    return False


def live_router_gate(path):
    """Merge prerequisite gate for one router.yaml copy. Returns list of error strings ([] = pass)."""
    errs = []
    p = Path(path)
    if not p.is_file():
        return [f"{p}: missing"]
    raw = p.read_text(encoding="utf-8")
    cfg = load_router(p) or {}
    chain = list(cfg.get("chain") or [])
    if chain != ["openkodo", "opencode_go", "commandcode"]:
        errs.append(f"{p.name}: chain is {chain}, expected ['openkodo', 'opencode_go', 'commandcode']")
    provs = cfg.get("providers") if isinstance(cfg.get("providers"), dict) else {}
    for k in provs:
        if "nebius" in str(k).lower():
            errs.append(f"{p.name}: nebius provider block present")
    if "nebius" in [str(x).lower() for x in chain]:
        errs.append(f"{p.name}: nebius in chain")
    # OpenCode Go pins must NOT match the trigger (otherwise the router intercepts and serves from OpenKodo)
    for url in ("https://opencode.ai/zen/go/v1", "https://opencode.ai/inference/go/openai/v1"):
        if trigger_match(cfg, "deepseek-v4.1-flash", url):
            errs.append(f"{p.name}: opencode-go pin deepseek-v4.1-flash at {urlparse(url).hostname} is intercepted (silently sent to chain/OpenKodo)")
    if trigger_match(cfg, "deepseek/deepseek-v4.1-flash", "https://api.commandcode.ai/provider/v1"):
        errs.append(f"{p.name}: goat pin is intercepted")
    # OpenKodo-hosted calls must still be intercepted
    if not trigger_match(cfg, "deepseek-v4.1-flash-1214", "https://api.openkodo.ai/v1"):
        errs.append(f"{p.name}: openkodo 1214 call no longer triggers the router")
    if re.search(r"sk-[A-Za-z0-9_-]{12,}", raw):
        errs.append(f"{p.name}: literal sk- key present")
    return errs


def test_test_router_config_and_gate():
    cfg = load_router(TEST_ROUTER)
    check(list(cfg["chain"]) == ["openkodo", "opencode_go", "commandcode"], "TEST chain order")
    oc = cfg["providers"]["opencode_go"]
    check(oc["base_url"] == "https://opencode.ai/inference/go/openai/v1", f"router opencode_go base_url: {oc['base_url']}")
    check(oc["model"] == "deepseek-v4.1-flash" and oc["api_key_env"] == "OPENCODE_GO_API_KEY", "router opencode_go model/key_env")
    check(oc["session_header"] == "x-opencode-session", "router opencode_go session header")
    check(cfg["providers"]["commandcode"]["model"] == "deepseek/deepseek-v4.1-flash", "router goat (commandcode) model")
    check(not any("nebius" in str(k).lower() for k in cfg["providers"]), "TEST providers have no nebius")
    errs = live_router_gate(TEST_ROUTER)
    check(errs == [], f"TEST router passes live gate: {errs}")
    # TEST trigger: opencode-go passthrough, openkodo intercepted
    check(trigger_match(cfg, "deepseek-v4.1-flash", "https://opencode.ai/zen/go/v1") is False, "TEST: opencode-go passthrough")
    check(trigger_match(cfg, "deepseek-v4.1-flash-1214", "https://api.openkodo.ai/v1") is True, "TEST: openkodo intercepted")
    check(trigger_match(cfg, "deepseek/deepseek-v4.1-flash", "https://api.commandcode.ai/provider/v1") is False, "TEST: goat passthrough")


def test_live_router_mirrors_gate_state():
    """Live mirrors currently lack the B7d host guard -> gate reports only that expected gap (before merge).
    After the merge applies the guard, every mirror returns [] and this test still passes."""
    status = {}
    for p in LIVE_MIRRORS:
        errs = live_router_gate(p)
        status[p.parents[2].name + "/" + p.parents[1].name if False else str(p.relative_to(REPO)).replace("\\", "/")] = errs
        for e in errs:
            check("opencode-go pin deepseek-v4.1-flash" in e or "goat pin" in e,
                  f"live mirror {p}: unexpected gate error {e!r}")
    # chain/nebius are already right on every live mirror (the guard is the only blocker)
    for p in LIVE_MIRRORS:
        cfg = load_router(p)
        check(list(cfg["chain"]) == ["openkodo", "opencode_go", "commandcode"], f"live mirror chain ok: {p.name}")
        check(not any("nebius" in str(k).lower() for k in cfg.get("providers", {})), f"live mirror no nebius: {p.name}")
    print("      live_router_gate mirror status ([] = guard applied):")
    for k, v in status.items():
        print(f"        {k}: {'PASS' if not v else 'BLOCKED - ' + v[0].split(': ', 1)[-1]}")


# ---- 6. docs: rollback rewrite, superseded B7d, owner question, identity evidence -------------------------
def test_doc_rollback_rewrite():
    doc = DOC.read_text(encoding="utf-8")
    sec = doc.split("## 5. Rollback", 1)[1].split("## 6. How to verify", 1)[0]
    for needle in ("swarming", "waiting-deps", "drain", "cancel", "*.pin.json", "provider_pin.json",
                   "sha256sum -c manifest.sha256", "not hot-reloaded", "restart", "Post-rollback verification",
                   "PAUSED", "stop-test-dispatcher.ps1", "start-test-dispatcher.ps1",
                   "Never delete a pin to force default routing", "5d0ffb8^", "refusal-router.log",
                   "host: api.openkodo.ai"):
        check(needle.lower() in sec.lower(), f"rollback section mentions {needle!r}")
    for h in ("5d0ffb8", "b316978", "c54f666", "6102838", "605a9f3", "b9cd389", "d7ecf40",
              "2631069", "c929ceb", "5dfbe20", "8d6ba21", "5a20ec5", "bfdf3e2", "7b28e86"):
        check(h in sec, f"rollback section lists pin-work commit {h}")
    for h in ("4b49cde55df62e71430a4c9b67a40e1bf576f939b3fd584ed62084bc6566019c",
              "191740273dad0e78e67525515154c38acbcc2af3992e0137820a3a1a04f991ad",
              "de876622ae2ebcdc36f0c6ca7a0f3c14a6f0aa766fb409dba21c2903f2506e67",
              "5b639b80ac685d630ed37ef3af8df96db8da6836b95f3414c050c061e4c8d1d8",
              "12b9a1f6a8e1d1fb64a399da4496bde355097a23b06fae37b2fa5d4a8be5b85c",
              "953ee54c5fe5d98fb38d82a5292816b39eb8750eb7bfe9b7ca9f9c507953a5d0",
              "2743475921e2bc94f92ff99a20e4c20e97de5a24a680eae76b46d8ba3c714fbd",
              "1b9d2894fb762a1397fb0cfceed991db8b7358738b651555184905086827172d",
              "a1d2847cd07487b74d568ced862f1a2f7eb3a76270d4663c8ef941d8bfea6818"):
        check(h in sec, f"rollback section lists sha256 {h[:12]}...")
    check("rollback-baseline" in sec, "rollback points to baseline copies")


def test_doc_superseded_b7d():
    doc = DOC.read_text(encoding="utf-8")
    check("## 8. B7d verification - stub swarm end to end (SUPERSEDED by B7d2, section 9)" in doc,
          "section 8 heading marked SUPERSEDED by B7d2")
    sec8 = doc.split("## 8. B7d verification", 1)[1].split("## 9. B7d2 verification", 1)[0]
    check("SUPERSEDED by B7d2 (section 9)" in sec8 and "pass_score 7" in sec8 and "min_loops 1" in sec8,
          "section 8 body states relaxed gate was superseded")
    check("section 8 - SUPERSEDED by the real-gate B7d2 run in section 9" in doc, "intro marks section 8 superseded")
    check("## 9. B7d2 verification - same stub swarm with the REAL gate (pass_score 9, min_loops 5)" in doc,
          "section 9 real-gate heading intact")


def test_doc_owner_question_and_identity():
    doc = DOC.read_text(encoding="utf-8")
    check("OWNER QUESTION" in doc and "**1 of 10**" in doc and "OpenKodo first" in doc,
          "OpenKodo 1-of-10 owner question present")
    check("split NOT changed" in doc or "split not changed" in doc.lower(), "owner question says split unchanged")
    check("### 2.1 Provider identity" in doc and "canonical_id" in doc and "deepseek/deepseek-v4.1-flash-1214" in doc,
          "identity evidence records OpenCode Go canonical_id 1214")
    check("not provable" in doc.lower() and "DeepSeek V4.1 Flash (latest)" in doc, "GOAT identity says not provable/latest")
    check("identity_models_detail.json" in doc and "billing_source" in doc, "identity evidence paths + billing_source recorded")
    check("### 3.1 Live-router merge prerequisite + smoke test" in doc and "MERGE PREREQUISITE (blocking)" in doc,
          "live-router prerequisite section present")
    check("logs must match the real provider" in doc, "smoke test requires logs match real provider")
    sec4 = doc.split("## 4. Where this plugs", 1)[1].split("## 5. Rollback", 1)[0]
    check("classify_provider_error" in sec4 and "failover(" in sec4 and 'fo["requeue"]["cls"]' in sec4,
          "section 4 documents failover hook")
    check("apply the dispatcher failover hook" in doc.lower() or "apply the dispatcher failover hook" in doc,
          "section 6 lists merge hook")


def main():
    tests = [
        test_classify_provider_error,
        test_choose_avoid,
        test_failover_goat_limit_switch,
        test_failover_opencode_go_error_switch,
        test_failover_hold_when_no_other_provider,
        test_failover_quality_error_is_none,
        test_failover_never_nebius,
        test_simulated_goat_limit_requeue_no_retry_no_parent_fail,
        test_simulated_opencode_go_error_requeue_cls_limit,
        test_split_unchanged_1_of_10,
        test_test_router_config_and_gate,
        test_live_router_mirrors_gate_state,
        test_doc_rollback_rewrite,
        test_doc_superseded_b7d,
        test_doc_owner_question_and_identity,
    ]
    failed = 0
    for fn in tests:
        try:
            fn()
            print(f"PASS {fn.__name__}")
        except Exception:
            failed += 1
            print(f"FAIL {fn.__name__}")
            traceback.print_exc()
    print(f"B7Z TESTS {'FAIL' if failed else 'PASS'}: {len(tests) - failed}/{len(tests)} tests, {len(CHECKS)} checks")
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
