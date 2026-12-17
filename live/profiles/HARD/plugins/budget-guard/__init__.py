"""budget-guard: daily $ cap + per-task runaway stopper for Hermes. Fail-safe: any internal error -> allow.

* Daily cap (default $3.00/day, local time): today's spend = cost-footer's usage.json days[today].cost
  (finished turns) + the cost of turns still running. At >= warn_pct (80%) a warning line is added to the
  reply's footer. At >= 100% a new turn is blocked before any model call (pre_llm_call) and, mid-turn, every
  further tool call is blocked with an instruction to stop and report (pre_tool_call).
* Runaway stopper (default 60 main API calls or $0.75 per task/turn): past either limit every further tool
  call in that turn is blocked with an instruction to stop, so the model writes a short status and ends.
* Overrides in the user's message: "#nolimit" = this task ignores the runaway limits; "#overbudget" = this
  task may run past the daily cap. Settings live in budget.yaml next to this file (re-read on change).
* No extra model calls, no prompt injection (cache-safe). Prices come from the cost-footer plugin when it is
  loaded, else a conservative default price.
"""
from __future__ import annotations

import json
import logging
import os
import sys
import threading
import time
from pathlib import Path

logger = logging.getLogger(__name__)
DIR = Path(__file__).resolve().parent
CONFIG_FILE = DIR / "budget.yaml"

DEFAULTS = {
    "enabled": True,
    "daily_cap_usd": 3.00,
    "warn_pct": 80,
    "task_max_api_calls": 60,
    "task_max_cost_usd": 0.75,
    "override_runaway_tag": "#nolimit",
    "override_budget_tag": "#overbudget",
    # used only when cost-footer has no price for a non-local model: USD per 1M tokens
    "fallback_price": {"in": 0.28, "out": 1.0, "cached_in": 0.028},
}

_LOCK = threading.RLock()
_TURNS: dict = {}          # turn key -> {"calls","cost","ts","nolimit","overbudget","tripped","warned"}
_MAX_AGE_S = 6 * 3600
_CFG_CACHE = {"mtime": None, "cfg": dict(DEFAULTS)}
_USAGE_CACHE = {"path": None, "mtime": None, "data": None}
_CHILDREN: dict = {}       # child session id -> (parent session id, parent turn id)


def _home() -> Path:
    h = os.environ.get("HERMES_HOME")
    if h:
        return Path(h)
    try:
        from hermes_constants import get_hermes_home
        return Path(get_hermes_home())
    except Exception:
        return DIR.parent.parent


def _num(v, default, lo=0.0):
    try:
        if isinstance(v, bool) or v is None:
            return default
        f = float(v)
        return f if f >= lo else default
    except Exception:
        return default


def _parse_simple_yaml(text: str) -> dict:
    """Tiny flat 'key: value' reader, so the plugin has no yaml dependency. Comments with #."""
    out = {}
    for raw in text.splitlines():
        line = raw.split(" #", 1)[0].rstrip()
        if not line.strip() or line.lstrip().startswith("#") or ":" not in line or line.startswith((" ", "\t")):
            continue
        k, v = line.split(":", 1)
        v = v.strip().strip('"').strip("'")
        lv = v.lower()
        if lv in ("true", "yes", "on"):
            out[k.strip()] = True
        elif lv in ("false", "no", "off"):
            out[k.strip()] = False
        else:
            out[k.strip()] = v
    return out


def settings(path=None) -> dict:
    p = Path(path) if path else CONFIG_FILE
    try:
        mt = p.stat().st_mtime if p.is_file() else None
    except Exception:
        mt = None
    with _LOCK:
        if path is None and mt is not None and mt == _CFG_CACHE["mtime"]:
            return _CFG_CACHE["cfg"]
        cfg = dict(DEFAULTS)
        try:
            if mt is not None:
                raw = _parse_simple_yaml(p.read_text(encoding="utf-8"))
                if isinstance(raw.get("enabled"), bool):
                    cfg["enabled"] = raw["enabled"]
                cfg["daily_cap_usd"] = _num(raw.get("daily_cap_usd"), DEFAULTS["daily_cap_usd"])
                cfg["warn_pct"] = _num(raw.get("warn_pct"), DEFAULTS["warn_pct"])
                cfg["task_max_api_calls"] = int(_num(raw.get("task_max_api_calls"), DEFAULTS["task_max_api_calls"], 1))
                cfg["task_max_cost_usd"] = _num(raw.get("task_max_cost_usd"), DEFAULTS["task_max_cost_usd"])
                for k in ("override_runaway_tag", "override_budget_tag"):
                    if isinstance(raw.get(k), str) and raw[k].strip():
                        cfg[k] = raw[k].strip()
        except Exception:
            logger.debug("budget-guard: bad budget.yaml, using defaults", exc_info=True)
        if path is None:
            _CFG_CACHE.update(mtime=mt, cfg=cfg)
        return cfg


# ---- pricing ------------------------------------------------------------------------------------
def _cost_footer():
    for mod in list(sys.modules.values()):
        f = str(getattr(mod, "__file__", "") or "").replace("\\", "/")
        if f.endswith("cost-footer/__init__.py") and hasattr(mod, "price_for") and hasattr(mod, "_usage_tokens"):
            return mod
    return None


def _int(v) -> int:
    try:
        return max(0, int(v or 0))
    except Exception:
        return 0


def _tokens(usage):
    cf = _cost_footer()
    if cf is not None:
        try:
            return cf._usage_tokens(usage)
        except Exception:
            pass
    if not isinstance(usage, dict):
        return None
    cr = _int(usage.get("cache_read_tokens"))
    tin = _int(usage.get("input_tokens")) + cr + _int(usage.get("cache_write_tokens"))
    if not tin:
        tin = _int(usage.get("prompt_tokens"))
        det = usage.get("prompt_tokens_details")
        if not cr and isinstance(det, dict):
            cr = _int(det.get("cached_tokens"))
    tout = _int(usage.get("output_tokens")) or _int(usage.get("completion_tokens"))
    if not tin and not tout:
        return None
    return tin, tout, cr


def call_cost(provider, base_url, model, usage, response_model=None, cfg=None) -> float:
    """USD for one call. Unknown price -> fallback price (never 0 for a paid unknown); local servers -> 0."""
    t = _tokens(usage)
    if not t:
        return 0.0
    tin, tout, cached = t
    cached = min(cached, tin)
    p = None
    cf = _cost_footer()
    if cf is not None:
        try:
            for m in ([response_model] if response_model and response_model != model else []) + [model]:
                p = cf.price_for(provider, base_url, m)
                if p is not None:
                    break
        except Exception:
            p = None
    if p is None:
        host = str(base_url or "").lower()
        if any(h in host for h in ("127.0.0.1", "localhost", "0.0.0.0")):
            return 0.0
        p = (cfg or settings())["fallback_price"]
    try:
        return ((tin - cached) * float(p["in"]) + cached * float(p.get("cached_in", p["in"]))
                + tout * float(p["out"])) / 1_000_000.0
    except Exception:
        return 0.0


# ---- day totals -----------------------------------------------------------------------------------
def committed_today(usage_path=None, now=None) -> float:
    p = Path(usage_path) if usage_path else (_home() / "plugins" / "cost-footer" / "usage.json")
    day = time.strftime("%Y-%m-%d", time.localtime(now or time.time()))
    try:
        mt = p.stat().st_mtime
    except Exception:
        return 0.0
    with _LOCK:
        if _USAGE_CACHE["path"] != str(p) or _USAGE_CACHE["mtime"] != mt:
            try:
                _USAGE_CACHE.update(path=str(p), mtime=mt, data=json.loads(p.read_text(encoding="utf-8")))
            except Exception:
                return 0.0
        d = _USAGE_CACHE["data"] or {}
    try:
        return float(((d.get("days") or {}).get(day) or {}).get("cost") or 0.0)
    except Exception:
        return 0.0


def _key(turn_id, session_id) -> str:
    return f"{session_id or ''}|{turn_id}" if turn_id else f"s:{session_id or ''}"


def _turn(turn_id, session_id, now=None) -> dict:
    now = now or time.time()
    for k in [k for k, v in _TURNS.items() if now - v["ts"] > _MAX_AGE_S]:
        _TURNS.pop(k, None)
    while len(_TURNS) > 500:
        _TURNS.pop(next(iter(_TURNS)), None)
    k = _key(turn_id, session_id)
    t = _TURNS.get(k)
    if t is None:
        t = _TURNS[k] = {"calls": 0, "cost": 0.0, "ts": now, "nolimit": False, "overbudget": False,
                         "tripped": "", "warned": False, "open": False}
    return t


_OPEN_MAX_AGE_S = 2 * 3600  # an "open" turn idle this long is treated as finished (crash/interrupt safety)


def running_cost(now=None) -> float:
    """Cost of open turns (started by pre_llm_call) not yet in cost-footer's ledger (removed at on_session_end)."""
    now = now or time.time()
    with _LOCK:
        return sum(v["cost"] for v in _TURNS.values() if v.get("open") and now - v["ts"] <= _OPEN_MAX_AGE_S)


def _session_of(key: str) -> str:
    return key[2:] if key.startswith("s:") else key.split("|", 1)[0]


def _parent_of(turn_id, session_id):
    """(session, turn) of the running parent task when session_id is a delegated sub-agent (up to 5 levels), else
    the arguments unchanged. Only redirects to a parent turn that is still open."""
    sid, tid = session_id, turn_id
    for _ in range(5):
        link = _CHILDREN.get(str(sid or ""))
        if not link:
            break
        psid, ptid = link
        if str(psid or "") not in _CHILDREN and _TURNS.get(_key(ptid, psid)) is None and not any(
                v.get("open") and _session_of(kk) == str(psid or "") for kk, v in _TURNS.items()):
            break
        sid, tid = psid, ptid
    return tid, sid


def _resolve(turn_id, session_id) -> dict:
    """Entry for (session, turn). If the exact key is unknown, fall back to the session's newest open turn, so a
    hook that got no/other turn_id still counts against the running task. Creates an entry as a last resort."""
    turn_id, session_id = _parent_of(turn_id, session_id)
    k = _key(turn_id, session_id)
    t = _TURNS.get(k)
    if t is not None:
        return t
    sid = str(session_id or "")
    cands = [v for kk, v in _TURNS.items() if v.get("open") and _session_of(kk) == sid]
    if cands:
        return max(cands, key=lambda v: v["ts"])
    return _turn(turn_id, session_id)


def _money(x: float) -> str:
    return f"{x:.2f}"


def _push_footer_alert(session_id, turn_id, line: str) -> None:
    """One line in this turn's cost-footer (cost-footer pops refusal-router/limit-alerts.json; lines must start
    with the warning sign; '$' is filtered there, so lines say USD). Best-effort, never raises."""
    try:
        if not turn_id:
            return
        f = _home() / "plugins" / "refusal-router" / "limit-alerts.json"
        if not f.parent.is_dir():
            return
        with _LOCK, _FileLock(f):
            try:
                d = json.loads(f.read_text(encoding="utf-8")) if f.is_file() else {}
            except Exception:
                d = {}
            if not isinstance(d, dict):
                d = {}
            k = f"{session_id or ''}|{turn_id}"
            v = d.get(k) if isinstance(d.get(k), dict) else {}
            lines = [x for x in (v.get("lines") or []) if isinstance(x, str)]
            if line not in lines:
                lines.append(line)
            v["lines"] = lines[:4]
            v.setdefault("ts", time.time())
            d[k] = v
            tmp = f.with_name(f"limit-alerts.bg.{os.getpid()}.{threading.get_ident()}.ftmp")
            tmp.write_text(json.dumps(d), encoding="utf-8")
            os.replace(tmp, f)
    except Exception:
        logger.debug("budget-guard: footer alert failed", exc_info=True)


class _FileLock:
    """Best-effort cross-process lock (O_EXCL lock file, 1.5 s wait, stale after 5 s). Fail-open: if the lock
    cannot be taken the write still happens (atomic replace), exactly as before."""
    def __init__(self, path):
        self.path = str(path) + ".lock"
        self.fd = None

    def __enter__(self):
        deadline = time.time() + 1.5
        while True:
            try:
                self.fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                return self
            except FileExistsError:
                try:
                    if time.time() - os.path.getmtime(self.path) > 5:
                        os.unlink(self.path)
                        continue
                except Exception:
                    pass
                if time.time() >= deadline:
                    return self
                time.sleep(0.02)
            except Exception:
                return self

    def __exit__(self, *a):
        if self.fd is not None:
            try:
                os.close(self.fd)
                os.unlink(self.path)
            except Exception:
                pass
        return False


def _msg_text(user_message) -> str:
    if isinstance(user_message, str):
        return user_message
    if isinstance(user_message, list):
        return " ".join(str(p.get("text", "")) for p in user_message if isinstance(p, dict))
    return ""


# ---- hooks ----------------------------------------------------------------------------------------
def pre_llm_call(session_id="", turn_id="", user_message=None, **_kw):
    try:
        cfg = settings()
        if not cfg["enabled"]:
            return None
        text = _msg_text(user_message).lower()
        with _LOCK:
            sid = str(session_id or "")
            for kk in [kk for kk, v in _TURNS.items() if _session_of(kk) == sid and kk != _key(turn_id, session_id)]:
                _TURNS.pop(kk, None)  # a new turn in this session: earlier turns of it are finished
            t = _turn(turn_id, session_id)
            t["open"] = True  # a real turn: its cost counts as running spend until on_session_end
            t["nolimit"] = cfg["override_runaway_tag"].lower() in text
            t["overbudget"] = cfg["override_budget_tag"].lower() in text
        cap = cfg["daily_cap_usd"]
        if cap <= 0:
            return None
        spent = committed_today() + running_cost()
        if spent >= cap and not t["overbudget"]:
            logger.info("budget-guard: blocked a turn, daily cap reached (%.4f >= %.2f)", spent, cap)
            with _LOCK:
                _TURNS.pop(_key(turn_id, session_id), None)
            return {"action": "block", "message": (
                f"\u26d4 Daily budget reached: \u0024{_money(spent)} spent today of the \u0024{_money(cap)} cap, so I did "
                f"not start this task (no model calls were made). It resets at midnight. To run this one task "
                f"anyway, send it again with {cfg['override_budget_tag']}. To change the cap, edit daily_cap_usd "
                f"in {CONFIG_FILE}.")}
        if spent >= cap * cfg["warn_pct"] / 100.0:
            _push_footer_alert(session_id, turn_id,
                               f"\u26a0\ufe0f Budget: {_money(spent)} of {_money(cap)} USD used today ({spent / cap * 100:.0f} pct)")
            with _LOCK:
                t["warned"] = True
    except Exception:
        logger.debug("budget-guard: pre_llm_call failed (allowing)", exc_info=True)
    return None


def _account(session_id, turn_id, provider, base_url, model, usage, response_model, main: bool):
    cfg = settings()
    c = call_cost(provider, base_url, model, usage, response_model, cfg)
    with _LOCK:
        t = _resolve(turn_id, session_id)
        if main:
            t["calls"] += 1
        t["cost"] += c
        t["ts"] = time.time()


def post_api_request(session_id="", turn_id="", usage=None, model="", provider="", base_url="",
                     response_model=None, **_kw):
    try:
        _account(session_id, turn_id, provider, base_url, model, usage, response_model, True)
    except Exception:
        logger.debug("budget-guard: post_api_request failed", exc_info=True)
    return None


def post_auxiliary_call(session_id="", turn_id="", usage=None, model="", provider="", base_url="",
                        response_model=None, **_kw):
    try:
        if _kw.get("error") or _kw.get("error_type") or not (turn_id or session_id):
            return None
        with _LOCK:
            known = _key(turn_id, session_id) in _TURNS or any(
                v.get("open") and _session_of(kk) == str(session_id or "") for kk, v in _TURNS.items())
        if known:  # only charge aux calls to a turn that is still running
            _account(session_id, turn_id, provider, base_url, model, usage, response_model, False)
    except Exception:
        logger.debug("budget-guard: post_auxiliary_call failed", exc_info=True)
    return None


def check_turn(session_id="", turn_id="", cfg=None):
    """-> block message or None. Pure decision for pre_tool_call (fast; no model calls, cached file reads)."""
    cfg = cfg or settings()
    if not cfg["enabled"]:
        return None
    with _LOCK:
        t = _resolve(turn_id, session_id)
        calls, cost, nolimit, overbudget = t["calls"], t["cost"], t["nolimit"], t["overbudget"]
    reason, kind = "", "RUNAWAY STOP"
    if not nolimit:
        if calls >= cfg["task_max_api_calls"]:
            reason = f"this task used {calls} model calls (limit {cfg['task_max_api_calls']})"
        elif cfg["task_max_cost_usd"] > 0 and cost >= cfg["task_max_cost_usd"]:
            reason = f"this task cost about {_money(cost)} USD (limit {_money(cfg['task_max_cost_usd'])} USD)"
    if not reason and not overbudget and cfg["daily_cap_usd"] > 0:
        spent = committed_today() + running_cost()
        if spent >= cfg["daily_cap_usd"]:
            reason = f"today's spend is {_money(spent)} USD (daily cap {_money(cfg['daily_cap_usd'])} USD)"
            kind = "DAILY BUDGET STOP"
    if not reason:
        return None
    with _LOCK:
        first = not t["tripped"]
        t["tripped"] = kind
    if first:
        logger.info("budget-guard: %s for %s: %s", kind, _key(turn_id, session_id), reason)
        tag = cfg["override_runaway_tag"] if kind == "RUNAWAY STOP" else cfg["override_budget_tag"]
        _push_footer_alert(session_id, turn_id,
                           f"\u26a0\ufe0f {kind.title()}: {reason}. Reply continue to resume, or add {tag}")
    return (f"[budget-guard] {kind}: {reason}. Tool calls are now blocked for this task. Do NOT call any more "
            f"tools. Reply to the user now in a few short lines: what is done, what is left, and the exact next "
            f"step, and tell them to reply 'continue' to resume (a new message starts a fresh allowance).")


def pre_tool_call(tool_name="", args=None, task_id="", session_id="", turn_id="", **_kw):
    try:
        msg = check_turn(session_id or task_id, turn_id)
        if msg:
            return {"action": "block", "message": msg}
    except Exception:
        logger.debug("budget-guard: pre_tool_call failed (allowing)", exc_info=True)
    return None


def subagent_start(parent_session_id="", parent_turn_id="", child_session_id="", **_kw):
    """Delegated sub-agent: its model calls and cost count toward the parent task's runaway limits."""
    try:
        if child_session_id and parent_session_id:
            with _LOCK:
                if len(_CHILDREN) > 500:
                    _CHILDREN.pop(next(iter(_CHILDREN)), None)
                _CHILDREN[str(child_session_id)] = (str(parent_session_id), str(parent_turn_id or ""))
    except Exception:
        logger.debug("budget-guard: subagent_start failed", exc_info=True)
    return None


def on_session_end(session_id="", turn_id="", **_kw):
    """Turn finished: its cost is now in cost-footer's ledger, so stop counting it as running."""
    try:
        with _LOCK:
            if turn_id:
                _TURNS.pop(_key(turn_id, session_id), None)
            else:  # no turn id: the session's turns are all finished
                sid = str(session_id or "")
                for kk in [kk for kk in _TURNS if _session_of(kk) == sid]:
                    _TURNS.pop(kk, None)
    except Exception:
        pass
    return None


def register(ctx) -> None:
    ctx.register_hook("pre_llm_call", pre_llm_call)
    ctx.register_hook("post_api_request", post_api_request)
    ctx.register_hook("pre_tool_call", pre_tool_call)
    for name, fn in (("post_auxiliary_call", post_auxiliary_call), ("on_session_end", on_session_end),
                     ("subagent_start", subagent_start)):
        try:
            ctx.register_hook(name, fn)
        except Exception:
            logger.warning("budget-guard: could not register %s", name, exc_info=True)
