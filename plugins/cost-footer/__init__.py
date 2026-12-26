"""cost-footer: exact per-turn cost/usage footer on top of every Hermes reply. Zero extra model/tool calls.

Footer (2 short lines):
  \U0001F4B0 $0.0087 this task (31.2k in / 0.6k out, 2 calls, 14.6k cached) · today $0.41 · session $0.06
  \U0001F9E0 deepseek-1214 · ctx 2%
With refusal-router v1.3 and a GOAT key set, the second line also carries the plan windows:
  \U0001F9E0 deepseek-1214 · ctx 2% · GOAT 5h ~34% · wk ~12%      ("~" = local estimate, no "~" = real numbers)
  (shown only while the provider's API key env var is set; read from refusal-router's usage-state-*.json;
   it is part of the footer line, so it is stripped from what the model is sent like the rest of the footer)
Mixed models:   \U0001F9E0 mixed: deepseek-1214 $0.0070, strata-qwen4 $0 · ctx 2%
Unknown price:  \U0001F4B0 price ? this task (31.2k in / 0.6k out, 2 calls) ...   (left out of today/session totals)

How it works (all in-process; the only network use is an optional background price refresh):
  * post_api_request / post_auxiliary_call fire after EVERY provider call (tool-loop and auxiliary calls
    included). Each call's real usage is added to the turn, bucketed by (provider, host, model), so every
    call is priced by the model that actually served it.
  * transform_llm_output fires once with the final reply: per-model costs are computed from the price table,
    added to the persisted today/session totals (usage.json next to this file), and the footer is prepended.
  * llm_request middleware strips old footers from assistant messages in the request SENT to the model, so
    footers never cost input tokens on later turns (stored chat history is untouched).
  * Prices: prices.yaml (editable, wins) -> pricing-cache.json (auto-refreshed from the provider's
    GET <base_url>/models "pricing" fields in a background thread, at most every 24h, never blocks a reply)
    -> local/loopback/private-LAN endpoints cost $0 -> otherwise unknown ("price ?", never guessed).
Every entry point is wrapped: on any failure the reply/request goes through unchanged.
Other settings: $HERMES_HOME/cost-footer.json, e.g. {"position": "top", "enabled": true, "show_totals": true}.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import sys as _sys
import threading
import time
import types as _types
from ipaddress import ip_address
from pathlib import Path
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

# ---- settings (override via $HERMES_HOME/cost-footer.json) -------------------------------
POSITION = "top"            # "top" or "bottom"
ENABLED = True
SHOW_TOTALS = True          # today / session running totals (usage.json)
SHOW_MODEL_LINE = True      # second line: model(s) + context fill
SHOW_LIMITS = True          # plan-window usage of router providers on that line, e.g. "GOAT 5h ~34% · wk ~12%"
STRIP_FROM_HISTORY = True   # remove old footers from what is sent to the model
AUTO_REFRESH = True         # background refresh of prices from <base_url>/models
REFRESH_EVERY_S = 24 * 3600
RETRY_AFTER_FAIL_S = 3600
MODEL_ALIASES: dict = {}    # extra short names; prices.yaml 'short:' fields also work
# Hosts whose /models needs a key to list pricing: domain -> env var holding the key (value never logged)
# Keys are only sent over https (port 443, no userinfo) to these EXACT hosts (value never logged).
REFRESH_KEY_ENV = {
    "api.tokenfactory.nebius.com": "NEBIUS_API_KEY",
    "api.openuncensored.com": "OU_API_KEY",
}
KEEP_DAYS = 45
KEEP_SESSIONS = 300
# -----------------------------------------------------------------------------------------

DIR = Path(__file__).resolve().parent
PRICES_FILE = DIR / "prices.yaml"
CACHE_FILE = DIR / "pricing-cache.json"
USAGE_FILE = DIR / "usage.json"
LOG_FILE = DIR / "cost-footer.log"

MONEY = "\U0001F4B0"
BRAIN = "\U0001F9E0"
_LOCK = threading.Lock()
# The gateway hot-reloads plugin modules in place. A reload swaps this module's globals, so a
# turn's held output callback (captured at turn start) and the post_api_request hook that runs
# afterwards end up looking at two different _TURNS dicts and the footer silently disappears.
# Keep the accumulators in one process-wide sentinel module so every module instance shares them.
_STATE_MOD = "_hermes_cost_footer_shared_state"
if _STATE_MOD not in _sys.modules:
    _st = _types.ModuleType(_STATE_MOD)
    _st.TURNS = {}
    _st.PENDING = {}
    _st.WARNED = set()
    _st.REFRESHING = set()
    _sys.modules[_STATE_MOD] = _st
_state = _sys.modules[_STATE_MOD]
_TURNS: dict = _state.TURNS      # turn key -> accumulator
_PENDING: dict = _state.PENDING  # session_id -> accumulator for calls that arrived after their turn was finished
_MAX_AGE_S = 3600
_MAX_ENTRIES = 500
_WARNED: set = _state.WARNED
_REFRESHING: set = _state.REFRESHING
_TABLE = {"mtime": None, "data": {}}

# One exact shape for line 1 so ordinary replies that merely start with an emoji are never touched.
_L1 = (r"\U0001F4B0 (?:~?\$\d+\.\d{4}(?: \+ price \?)?|price \?|usage \?) this task \([^)\n]+ in / [^)\n]+ out, "
       r"\d+ calls?(?:, [^)\n]+ cached)?\)(?: · (?:today|session) \$(?:0|\d+\.\d{2,4}))*")
# extra alert lines directly under the model line: "⚠️ ..." / "✅ ..." (limit transitions), max 4
_ALERT_LINES = r"(?:(?:\u26A0\uFE0F|\u2705) [^\n]*\n){1,4}"
_ALERT_TAIL = r"(?:(?:\u26A0\uFE0F|\u2705) [^\n]*(?:\n|$)){1,4}"   # bottom footer: the last alert line may have no newline
# New simple one-line footer (Boss 2026-12-14 7:48 PM PT):
#   \U0001F4B0 $0.0074 · today $12.61 · OpenCode Go · 5h 4% · wk 1% · mo 0% · ctx 2%
# It never contains "this task (", so the old shape above stays recognisable for older stored replies.
_N1 = (r"\U0001F4B0 (?:~?\$\d+\.\d{4}(?: \+ price \?)?|price \?|usage \?)"
       r"(?: · today \$(?:0|\d+\.\d{2,4}))?(?: · [^\n]+)?")
# New plain multi-line footer (Boss 2026-12-16, no emoji or icons, 6 lines):
#   Cost: $0.0010 · 1 call
#   In: 69.9k (64.6k cached) · Out: <0.1k
#   Today: $2.97
#   OpenKodo · 5h 1% of $37.50
#   Week 0% of $75 · Month 6% of $250
#   Context: 70k of 1M (7%)
_N2_L1 = r"Cost: (?:~?\$[0-9]+\.[0-9]{4}(?: \+ price \?)?|price \?|usage \?)(?: · [0-9]+ calls?)?"
_N2_L2 = r"In: [0-9.<>]+k(?: \([0-9.<>]+k cached\))? · Out: [0-9.<>]+k"
_N2_L3 = r"Today: \$(?:0|[0-9]+\.[0-9]+)(?: [A-Za-z][^\n]*)?"
_N2_L4 = r"(?!Context: )(?!Today: )[A-Za-z][A-Za-z0-9 ._~()%→-]*(?: · [^\n]*)?"
_N2_L5 = r"Week [A-Za-z0-9 ._~()%$→·-][^\n]*"
_N2_L6 = r"Context: [0-9.<>]+[kM]?(?: of [0-9.<>]+[kM])?(?: \([0-9.]+%\))?"
_N2 = (_N2_L1 + r"(?:\n" + _N2_L2 + r")?(?:\n" + _N2_L3 + r")?(?:\n" + _N2_L4 + r")?"
       + r"(?:\n" + _N2_L5 + r")?(?:\n" + _N2_L6 + r")?")
_NANY = r"(?:" + _N2 + r"|" + _N1 + r")"
_START_RE = re.compile(r"^\s*(?:" + _L1 + r"|" + _NANY + r")(?:\n|$)")
_FOOTER_RE = re.compile(r"^\s*(?:" + _L1 + r"\n(?:\U0001F9E0 [^\n]*\n)?|" + _N1 + r"\n|" + _N2 + r"\n)(?:" + _ALERT_LINES + r")?\n?")
_FOOTER_BOTTOM_RE = re.compile(r"\n+(?:" + _L1 + r"(?:\n\U0001F9E0 [^\n]*)?|" + _NANY + r")(?:\n" + _ALERT_TAIL + r")?\s*$")
_NEW_LINE_RE = re.compile(r"^\s*" + _NANY + r"$")


def _home() -> Path:
    home = os.environ.get("HERMES_HOME")
    if not home:
        from hermes_constants import get_hermes_home
        home = str(get_hermes_home())
    return Path(home)


def _log(msg: str) -> None:
    """Plugin log: Hermes logger plus a small file (no secrets are ever passed in)."""
    try:
        logger.warning("cost-footer: %s", msg)
        if LOG_FILE.exists() and LOG_FILE.stat().st_size > 200_000:
            LOG_FILE.write_text("", encoding="utf-8")
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")
    except Exception:
        pass


def _settings() -> dict:
    cfg = {"position": POSITION, "enabled": ENABLED, "show_totals": SHOW_TOTALS,
           "show_model_line": SHOW_MODEL_LINE, "show_limits": SHOW_LIMITS, "strip_from_history": STRIP_FROM_HISTORY,
           "auto_refresh": AUTO_REFRESH}
    try:
        p = _home() / "cost-footer.json"
        if p.is_file():
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                for k in cfg:
                    if k in data:
                        cfg[k] = data[k]
    except Exception:
        logger.debug("cost-footer: config read failed", exc_info=True)
    return cfg


def _int(v) -> int:
    if isinstance(v, bool):
        return 0
    try:
        f = float(v or 0)
        return max(0, int(f)) if math.isfinite(f) else 0
    except (TypeError, ValueError, OverflowError):
        return 0


def _num(v):
    if isinstance(v, bool):
        return None
    try:
        f = float(v)
        return f if (math.isfinite(f) and f >= 0) else None
    except (TypeError, ValueError, OverflowError):
        return None


def _usage_tokens(usage):
    """(prompt_tokens, output_tokens, cached_tokens) from a usage dict, or None if unusable."""
    if not isinstance(usage, dict):
        return None
    cache_read = _int(usage.get("cache_read_tokens"))
    tin = _int(usage.get("input_tokens")) + cache_read + _int(usage.get("cache_write_tokens"))
    if not tin and usage.get("prompt_tokens"):
        tin = _int(usage.get("prompt_tokens"))
    tout = _int(usage.get("output_tokens"))
    if not tin and not tout:
        return None
    return tin, tout, cache_read


# ---- pricing ------------------------------------------------------------------------------
def _host(base_url) -> str:
    try:
        return (urlparse(str(base_url or "").strip()).hostname or "").lower()
    except ValueError:
        return ""


def _is_local_host(h: str) -> bool:
    if not h:
        return False
    if h == "localhost" or h.endswith((".localhost", ".local")):
        return True
    try:
        ip = ip_address(h)
        return bool(ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_unspecified)
    except ValueError:
        return False


def _load_table() -> dict:
    """prices.yaml -> {key(lowercase): {"in","out","cached_in","short"}}; reloaded when the file changes."""
    try:
        mt = PRICES_FILE.stat().st_mtime if PRICES_FILE.exists() else None
        if mt == _TABLE["mtime"] and _TABLE["data"] is not None:
            return _TABLE["data"]
        out = {}
        if mt is not None:
            import yaml
            raw = yaml.safe_load(PRICES_FILE.read_text(encoding="utf-8")) or {}
            for k, v in (raw.get("models") or {}).items():
                if not isinstance(v, dict):
                    continue
                pin = _num(v.get("in", v.get("input")))
                pout = _num(v.get("out", v.get("output")))
                if pin is None or pout is None:
                    continue
                cin = _num(v.get("cached_in", v.get("cached")))
                out[str(k).strip().lower()] = {"in": pin, "out": pout,
                                               "cached_in": pin if cin is None else cin,
                                               "short": str(v.get("short") or "")}
        _TABLE.update(mtime=mt, data=out)
        return out
    except Exception:
        _log("could not read prices.yaml; using cache/local rules only")
        _TABLE.update(mtime=None, data={})
        return {}


# ---- OpenCode Go live price: 2x during its weekday peak windows (Boss 2026-12-14 4:43 PM PT) ----------------
# Windows come from refusal-router's router.yaml (peak_windows_utc, UTC, [start, end)); the multiplier from
# prices.yaml 'peak_multipliers' (hot-reloaded). GOAT stays at list price.
ROUTER_CFG_FILE = DIR.parent / "refusal-router" / "router.yaml"
OPENCODE_PEAK_MODELS = {"deepseek-v4.1-flash", "deepseek/deepseek-v4.1-flash-1214"}  # OpenCode Go served ids
_DEFAULT_PEAK_WINDOWS = {"utc_weekdays": [0, 1, 2, 3, 4], "hours": [["01:00", "04:00"], ["06:00", "10:00"]]}
_RCFG: dict = {"mtime": None, "windows": None}
_PEAKMULT: dict = {"mtime": None, "data": {}}
_DAYS = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}


def _peak_windows() -> dict:
    try:
        mt = ROUTER_CFG_FILE.stat().st_mtime if ROUTER_CFG_FILE.exists() else None
        if mt != _RCFG["mtime"] or _RCFG["windows"] is None:
            w = None
            if mt is not None:
                import yaml
                raw = yaml.safe_load(ROUTER_CFG_FILE.read_text(encoding="utf-8")) or {}
                if isinstance(raw, dict) and isinstance(raw.get("peak_windows_utc"), dict):
                    w = raw["peak_windows_utc"]
            _RCFG.update(mtime=mt, windows=w or dict(_DEFAULT_PEAK_WINDOWS))
        return _RCFG["windows"]
    except Exception:
        return dict(_DEFAULT_PEAK_WINDOWS)


def _peak_multipliers() -> dict:
    """prices.yaml 'peak_multipliers': {model id: factor}. Default: OpenCode Go ids x2."""
    try:
        mt = PRICES_FILE.stat().st_mtime if PRICES_FILE.exists() else None
        if mt != _PEAKMULT["mtime"] or not _PEAKMULT["data"] and mt is None:
            data = {k: 2.0 for k in OPENCODE_PEAK_MODELS}
            if mt is not None:
                import yaml
                raw = yaml.safe_load(PRICES_FILE.read_text(encoding="utf-8")) or {}
                pm = raw.get("peak_multipliers") if isinstance(raw, dict) else None
                if isinstance(pm, dict):
                    data = {}
                    for k, v in pm.items():
                        f = _num(v)
                        if f is not None and f > 0:
                            data[str(k).strip().lower()] = f
            _PEAKMULT.update(mtime=mt, data=data)
        return _PEAKMULT["data"]
    except Exception:
        return {k: 2.0 for k in OPENCODE_PEAK_MODELS}


def _hhmm(v):
    try:
        if isinstance(v, bool):
            return None
        if isinstance(v, (int, float)):
            m = int(v) * 60
        else:
            t = str(v).strip()
            if ":" in t:
                h, mi = t.split(":", 1)
                m = int(h) * 60 + int(mi)
            else:
                m = int(t) * 60
        return m if 0 <= m <= 24 * 60 else None
    except Exception:
        return None


def in_peak_window(ts: float, windows: dict = None) -> bool:
    """True when epoch 'ts' falls in a peak window (UTC). Same rule as refusal-router v1.4."""
    import datetime as _dt
    w = windows if isinstance(windows, dict) else _peak_windows()
    t = _dt.datetime.fromtimestamp(ts, _dt.timezone.utc)
    days = w.get("utc_weekdays", w.get("weekdays"))
    if days is None:
        dayset = set(range(7))
    else:
        dayset = set()
        for d in (days if isinstance(days, (list, tuple)) else [days]):
            if isinstance(d, str) and d.strip().lower()[:3] in _DAYS:
                dayset.add(_DAYS[d.strip().lower()[:3]])
            elif isinstance(d, int) and not isinstance(d, bool) and 0 <= d <= 6:
                dayset.add(d)
    minute, wd = t.hour * 60 + t.minute, t.weekday()
    hours = w.get("hours") or w.get("utc_hours") or []
    for win in hours if isinstance(hours, (list, tuple)) else []:
        if not (isinstance(win, (list, tuple)) and len(win) == 2):
            continue
        a, b = _hhmm(win[0]), _hhmm(win[1])
        if a is None or b is None or a == b:
            continue
        if a < b:
            if a <= minute < b and wd in dayset:
                return True
        else:
            if (minute >= a and wd in dayset) or (minute < b and (wd - 1) % 7 in dayset):
                return True
    return False


def _load_cache() -> dict:
    try:
        d = json.loads(CACHE_FILE.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def price_for(provider: str, base_url: str, model: str):
    """-> {"in","out","cached_in","short","src"} (USD per 1M tokens) or None when unknown. Never guesses."""
    m = str(model or "").strip().lower()
    if not m:
        return None
    host = _host(base_url)
    prov = str(provider or "").strip().lower()
    table = _load_table()
    for k in (f"{host}::{m}", f"{prov}::{m}", m):
        if k in table:
            return {**table[k], "src": "prices.yaml"}
    if _is_local_host(host):
        return {"in": 0.0, "out": 0.0, "cached_in": 0.0, "short": "", "src": "local"}
    try:
        ent = ((_load_cache().get(host) or {}).get("models") or {}).get(m)
        if isinstance(ent, dict):
            pin, pout = _num(ent.get("in")), _num(ent.get("out"))
            if pin is not None and pout is not None:
                cin = _num(ent.get("cached_in"))
                return {"in": pin, "out": pout, "cached_in": pin if cin is None else cin,
                        "short": "", "src": "auto"}
    except Exception:
        logger.debug("cost-footer: bad pricing cache entry", exc_info=True)
    return None


def _parse_models_pricing(payload) -> dict:
    """OpenAI/OpenRouter-style /models list with per-token 'pricing' strings -> {id: {in,out,cached_in}} per 1M."""
    out = {}
    items = payload.get("data") if isinstance(payload, dict) else None
    for it in items or []:
        try:
            pr = it.get("pricing")
            if not isinstance(pr, dict):
                continue
            pin, pout = _num(pr.get("prompt")), _num(pr.get("completion"))
            if pin is None or pout is None:
                continue
            cached = _num(pr.get("input_cache_read"))
            ent = {"in": round(pin * 1e6, 6), "out": round(pout * 1e6, 6)}
            if cached is not None:
                ent["cached_in"] = round(cached * 1e6, 6)
            out[str(it.get("id", "")).strip().lower()] = ent
        except Exception:
            continue
    return out


_LAST_TRY: dict = {}


def _key_env_for(host: str, base_url: str):
    """Env var holding a key for this host; only for https URLs on exactly the listed hosts."""
    try:
        u = urlparse(str(base_url))
        if (u.scheme != "https" or u.hostname != host or u.port not in (None, 443)
                or u.username is not None or u.password is not None):
            return None
        return REFRESH_KEY_ENV.get(host)
    except ValueError:
        return None


def _refresh_worker(host: str, base_url: str) -> None:
    try:
        import urllib.request
        base = str(base_url).rstrip("/")
        url = base + "/models" + ("?verbose=true" if (host == "nebius.com" or host.endswith(".nebius.com")) else "")
        env = _key_env_for(host, base_url)
        attempts = [None] + ([os.environ.get(env)] if env and os.environ.get(env) else [])
        models = {}
        for key in attempts:
            req = urllib.request.Request(url, headers={"User-Agent": "hermes-cost-footer/3"})
            if key:  # unredirected: the key is never forwarded if the server redirects elsewhere
                req.add_unredirected_header("Authorization", "Bearer " + key)
            try:
                with urllib.request.urlopen(req, timeout=15) as r:
                    models = _parse_models_pricing(json.loads(r.read(5_000_000).decode("utf-8", "replace")))
                if models:
                    break
            except Exception:
                continue
        with _LOCK:
            cache = _load_cache()
            cache[host] = {"ts": time.time(), "ok": bool(models),
                           "models": models or (cache.get(host) or {}).get("models", {})}
            tmp = CACHE_FILE.with_name(f"{CACHE_FILE.name}.{os.getpid()}.{threading.get_ident()}.tmp")
            tmp.write_text(json.dumps(cache, indent=1), encoding="utf-8")
            os.replace(tmp, CACHE_FILE)
        if not models:
            logger.info("cost-footer: %s /models returned no pricing; will retry in %ss", host, RETRY_AFTER_FAIL_S)
    except Exception:
        logger.debug("cost-footer: price refresh failed", exc_info=True)
    finally:
        with _LOCK:
            _REFRESHING.discard(host)


def _maybe_refresh(base_url: str) -> None:
    """Start a background /models refresh for this host if its cache is older than 24h. Never waits."""
    try:
        host = _host(base_url)
        if not host or _is_local_host(host) or not _settings().get("auto_refresh"):
            return
        ent = _load_cache().get(host) or {}
        age = time.time() - float(ent.get("ts", 0) or 0)
        if age < (REFRESH_EVERY_S if ent.get("ok") else RETRY_AFTER_FAIL_S):
            return
        with _LOCK:
            if host in _REFRESHING or time.time() - _LAST_TRY.get(host, 0) < RETRY_AFTER_FAIL_S:
                return  # also covers an unwritable cache file: at most one attempt per host per hour
            _REFRESHING.add(host)
            _LAST_TRY[host] = time.time()
        threading.Thread(target=_refresh_worker, args=(host, str(base_url)), daemon=True,
                         name="cost-footer-refresh").start()
    except Exception:
        logger.debug("cost-footer: refresh scheduling failed", exc_info=True)


# ---- formatting -----------------------------------------------------------------------------
def _fmt_k(n: int) -> str:
    if n <= 0:
        return "0k"
    k = round(n / 1000.0, 1)
    return "<0.1k" if k == 0 else f"{k:.1f}k"


def _money(x: float) -> str:
    """Running totals: 2 decimals from $0.10, else 4 decimals with trailing zeros trimmed (min 2)."""
    if x <= 0:
        return "$0"
    if x >= 0.10:
        return "$" + f"{x:.2f}"
    s = f"{x:.4f}"
    return "$" + (s[:-2] if s.endswith("00") else s[:-1] if s.endswith("0") else s)


def _call_cost(tin: int, tout: int, cached: int, p: dict) -> float:
    cached = min(cached, tin)
    return ((tin - cached) * p["in"] + cached * p["cached_in"] + tout * p["out"]) / 1_000_000.0


def short_model(model, table_short: str = "") -> str:
    m = str(model or "").strip()
    if not m:
        return ""
    if table_short:
        return table_short
    if m in MODEL_ALIASES:
        return MODEL_ALIASES[m]
    m = m.split("/")[-1]
    return m[: -len("-uncensored")] if m.endswith("-uncensored") else m


# ---- plan-window usage written by refusal-router (usage-state-<provider>.json) ------------------------
_REAL_MAX_AGE_S = 900   # real numbers older than this fall back to the local estimate


def _env_key_set(name: str) -> bool:
    """True when the env var (process env or Hermes's .env) holds a non-empty value. The value is never read out."""
    try:
        if not name or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", name):
            return False
        if os.environ.get(name, "").strip():
            return True
        f = _home() / ".env"
        if f.is_file():
            for ln in f.read_text(encoding="utf-8", errors="replace").splitlines():
                ln = ln.strip()
                if ln.startswith("export "):
                    ln = ln[7:].lstrip()
                k, sep, v = ln.partition("=")
                if sep and k.strip() == name and v.strip().strip("'\"").strip():
                    return True
    except Exception:
        pass
    return False


def _window_pct(d: dict, w: str, now: float):
    """-> (percent 0..100, is_real, reset_epoch or 0) for window w ('fiveHour' | 'weekly'), or None if unknown."""
    forced = (d.get("forced") or {}).get(w)
    if isinstance(forced, (int, float)) and now < forced:
        return 100.0, True, float(forced)
    real = d.get("real") if isinstance(d.get("real"), dict) else {}
    rw = real.get(w)
    at = real.get("at")
    if isinstance(rw, dict) and isinstance(at, (int, float)) and 0 <= now - at <= _REAL_MAX_AGE_S:
        cap, used = _num(rw.get("cap")), _num(rw.get("used"))
        reset = _num(rw.get("reset")) or 0.0
        if cap and cap > 0 and used is not None:
            if reset and now >= reset:
                return 0.0, True, 0.0       # that real window has already reset
            return (100.0 if rw.get("exceeded") else min(100.0, max(0.0, 100.0 * used / cap))), True, reset
    win = (d.get("windows") or {}).get(w)
    if isinstance(win, dict):
        start, ln = _num(win.get("start")) or 0.0, _num(win.get("len")) or 0.0
        cap, cr = _num(win.get("cap")), _num(win.get("credits")) or 0.0
        if cap and cap > 0:
            if not start or (ln and now >= start + ln):
                return 0.0, False, 0.0      # no window open (nothing used since it expired)
            return min(100.0, max(0.0, 100.0 * cr / cap)), False, start + ln
    return None


def limits_segment(now=None, base=None) -> str:
    """'GOAT 5h ~34% · wk ~12%' for the first tracked provider whose key env var is set, else ''. Never raises."""
    try:
        now = time.time() if now is None else now
        d = None
        for f in sorted((Path(base) if base else _home() / "plugins" / "refusal-router").glob("usage-state-*.json")):
            try:
                cand = json.loads(f.read_text(encoding="utf-8"))
            except Exception:
                continue
            if isinstance(cand, dict) and _env_key_set(str(cand.get("key_env") or "")):
                d = cand
                break
        if d is None:
            return ""
        label = re.sub(r"[^A-Za-z0-9 ._-]", "", str(d.get("label") or "plan"))[:20].strip() or "plan"
        out = []
        for w, short in (("fiveHour", "5h"), ("weekly", "Week")):
            r = _window_pct(d, w, now)
            if r is None:
                continue
            pct, real, reset = r
            txt = f"{short} " + ("" if real else "~") + f"{pct:.0f}%"
            if pct >= 100 and reset > now:
                lt = time.localtime(reset)
                txt += " (resets " + ("" if reset - now < 86400 else time.strftime("%a ", lt)) + f"{lt.tm_hour % 12 or 12}:{lt.tm_min:02d} {'AM' if lt.tm_hour < 12 else 'PM'})"
            out.append(txt)
        return f"{label} " + " · ".join(out) if out else ""
    except Exception:
        logger.debug("cost-footer: limits segment failed", exc_info=True)
        return ""


def _take_limit_alerts(session_id, turn_id) -> list:
    """Pop the router's limit-alert lines for this turn (e.g. '⚠️ GOAT 5h limit hit, ...'). Never raises."""
    try:
        if not turn_id:
            return []
        f = _home() / "plugins" / "refusal-router" / "limit-alerts.json"
        if not f.is_file():
            return []
        d = json.loads(f.read_text(encoding="utf-8"))
        v = d.pop(f"{session_id or ''}|{turn_id}", None) if isinstance(d, dict) else None
        if not isinstance(v, dict):
            return []
        try:
            tmp = f.with_name(f"limit-alerts.{os.getpid()}.{threading.get_ident()}.ftmp")
            tmp.write_text(json.dumps(d), encoding="utf-8")
            os.replace(tmp, f)
        except Exception:
            pass
        out = []
        for ln in (v.get("lines") or [])[:4]:
            t = re.sub(r"[^\w ()+→.,:/'\-\u26A0\uFE0F\u2705]", "", str(ln)).strip()[:160]
            t = t.replace("this task (", "this task ( ").replace("this task (", "this task")  # never look like a footer line
            if t.startswith(("\u26A0", "\u2705")):
                out.append(t)
        return out
    except Exception:
        return []


def _take_route_note(session_id, turn_id) -> str:
    """Pop the refusal-router's note for this turn (e.g. 'OpenUncensored (GOAT limit)'), or ''. Never raises."""
    try:
        if not turn_id:
            return ""
        f = _home() / "plugins" / "refusal-router" / "route-notes.json"
        if not f.is_file():
            return ""
        d = json.loads(f.read_text(encoding="utf-8"))
        v = d.pop(f"{session_id or ''}|{turn_id}", None) if isinstance(d, dict) else None
        if v is None:
            return ""
        try:
            tmp = f.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(d), encoding="utf-8")
            os.replace(tmp, f)
        except Exception:
            pass
        t = str(v.get("text") or "") if isinstance(v, dict) else ""
        return re.sub(r"[^\w ()+→.,/-]", "", t)[:80].strip()
    except Exception:
        return ""


def _take_served_by(session_id, turn_id) -> str:
    """Pop the refusal-router's 'who really served' label for this turn (e.g. 'OpenKodo'), or ''."""
    try:
        if not turn_id:
            return ""
        f = _home() / "plugins" / "refusal-router" / "served-by.json"
        if not f.is_file():
            return ""
        d = json.loads(f.read_text(encoding="utf-8"))
        v = d.pop(f"{session_id or ''}|{turn_id}", None) if isinstance(d, dict) else None
        if v is None:
            return ""
        try:
            tmp = f.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(d), encoding="utf-8")
            os.replace(tmp, f)
        except Exception:
            pass
        t = str(v.get("text") or "") if isinstance(v, dict) else ""
        return re.sub(r"[^\w ()+/-]", "", t)[:40].strip()
    except Exception:
        return ""


def format_footer(tin: int, tout: int, calls: int, cost=None, partial_unknown: bool = False,
                  approx: bool = False, cached: int = 0, today=None, session=None,
                  models=None, ctx_pct=None, no_usage: bool = False, extra=None, route_note=None) -> str:
    """cost=None -> 'price ?'. models: list of (short_name, cost_or_None) for the second line."""
    word = "call" if calls == 1 else "calls"
    detail = f"{_fmt_k(tin)} in / {_fmt_k(tout)} out, {calls} {word}"
    if cached:
        detail += f", {_fmt_k(cached)} cached"
    if no_usage:
        head = f"{MONEY} usage ?"
    elif cost is None:
        head = f"{MONEY} price ?"
    else:
        head = f"{MONEY} " + ("~" if approx else "") + "$" + f"{cost:.4f}" + (" + price ?" if partial_unknown else "")
    line1 = f"{head} this task ({detail})"
    if today is not None:
        line1 += " · today " + _money(today)
    if session is not None:
        line1 += " · session " + _money(session)
    parts = []
    models = models or []
    if route_note:
        parts.append(str(route_note))  # e.g. "GOAT → OpenUncensored (refused)": says which models really served the task
    elif len(models) == 1:
        parts.append(models[0][0])
    elif len(models) > 1:
        split = ", ".join(f"{n} " + ("price ?" if c is None else _money(c)) for n, c in models)
        parts.append(f"mixed: {split}" if len(split) <= 70 else f"mixed ({len(models)} models)")
    if ctx_pct is not None:
        parts.append("ctx " + (f"{ctx_pct:.0f}%" if ctx_pct >= 10 else f"{ctx_pct:.1f}%"))
    if extra:
        parts.append(str(extra))
    return line1 + (f"\n{BRAIN} " + " · ".join(parts) if parts else "")

# ---- simple one-line footer (Boss 2026-12-14 7:48 PM PT: "Opencode have no limit track and also can we
# make it more simple?") ---------------------------------------------------------------------------------
#   \U0001F4B0 $0.0074 · today $12.61 · OpenCode Go · 5h 4% · wk 1% · mo 0% · ctx 2%
# cost of this reply, today's total, the provider that mainly answered, that provider's plan usage, ctx.
SIMPLE_FOOTER = True
# A second provider only makes the footer say "mixed" when it wrote a real part of the answer: at least this
# share of the answer's output tokens AND at least this many output tokens. Tiny side calls never count.
MIXED_MIN_SHARE = 0.20
MIXED_MIN_OUT = 200


def provider_label(prov, host, model, short="") -> str:
    """Friendly provider name for the simple footer."""
    s = str(short or "").strip().lower()
    m = str(model or "").strip().lower()
    h = str(host or "").strip().lower()
    pv = str(prov or "").strip().lower()
    if s.startswith("vercel") or "vercel" in h or "vercel" in pv or "ai-gateway" in h or "ai-gateway" in pv:
        return "Vercel"
    if s.startswith("openkodo") or "openkodo" in h or "openkodo" in pv:  # v1.8 router: OpenKodo first
        return "OpenKodo"
    if s.startswith("opencode go") or "opencode" in h or "opencode" in pv:
        return "OpenCode Go"
    if s.startswith("goat") or "commandcode" in h or "commandcode" in pv:
        return "GOAT"
    if "nebius" in s or "nebius" in h or "nebius" in pv:
        return "Nebius"
    if "openuncensored" in h or "openuncensored" in pv or m.endswith("-uncensored"):
        return "OpenUncensored"
    if _is_local_host(h):
        return "local " + (short_model(model, short) or "model")
    return str(short or "").strip() or short_model(model) or pv or "model"


def main_provider(served) -> str:
    """Provider that mainly answered; 'mixed' only when 2+ providers each wrote a real part of the answer."""
    try:
        agg: dict = {}
        for e in served or []:
            a = agg.setdefault(e["label"], {"main_out": 0, "out": 0, "main_calls": 0, "aux_calls": 0,
                                            "calls": 0, "known_split": True, "cost": 0.0})
            a["out"] += e.get("out", 0) or 0
            a["main_out"] += e.get("main_out", 0) or 0
            a["calls"] += e.get("calls", 0) or 0
            a["aux_calls"] += e.get("aux_calls", 0) or 0
            if e.get("main_calls") is None:
                a["known_split"] = False
            else:
                a["main_calls"] += e.get("main_calls") or 0
            a["cost"] += e.get("cost") or 0.0
        if not agg:
            return ""
        # answer weight: main-call output tokens when the main/aux split is known, else all output tokens
        weights = {}
        for lab, a in agg.items():
            if a["known_split"]:
                if a["main_calls"] > 0:
                    weights[lab] = a["main_out"] if a["main_out"] > 0 else a["main_calls"] * 0.001
            else:
                weights[lab] = a["out"]
        if not weights:  # only auxiliary calls recorded
            weights = {lab: (a["out"] or a["calls"]) for lab, a in agg.items()}
        ranked = sorted(weights.items(), key=lambda kv: kv[1], reverse=True)
        top, top_w = ranked[0]
        total = sum(weights.values()) or 1.0
        real = [lab for lab, w in ranked[1:] if w >= MIXED_MIN_OUT and w / total >= MIXED_MIN_SHARE]
        if real and top_w >= MIXED_MIN_OUT:
            return "mixed"
        return top
    except Exception:
        return ""


# ---- OpenCode Go plan usage: live from the official usage endpoint ------------------------------------
# GET https://opencode.ai/inference/go/v1/usage -> usage.rolling (5 h) / weekly / monthly: percent + resetsAt.
# Polled in a background thread (never blocks a reply), cached in usage-opencode.json next to this file.
OPENCODE_USAGE_URL = "https://opencode.ai/inference/go/v1/usage"
OPENCODE_KEY_ENV = "OPENCODE_GO_API_KEY"
OPENCODE_CACHE = DIR / "usage-opencode.json"
OPENCODE_POLL_S = 120
OPENCODE_LIVE_MAX_AGE_S = 1800
_OC = {"polling": False, "last_try": 0.0}


def _env_value(name: str) -> str:
    """Key value from process env or Hermes .env, for the usage request only. Never logged or written."""
    try:
        if not name or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", name):
            return ""
        v = os.environ.get(name, "").strip()
        if v:
            return v
        f = _home() / ".env"
        if f.is_file():
            for ln in f.read_text(encoding="utf-8", errors="replace").splitlines():
                ln = ln.strip()
                if ln.startswith("export "):
                    ln = ln[7:].lstrip()
                k, sep, val = ln.partition("=")
                if sep and k.strip() == name:
                    return val.strip().strip("'\"").strip()
    except Exception:
        pass
    return ""


def _opencode_poll() -> None:
    import urllib.request
    try:
        key = _env_value(OPENCODE_KEY_ENV)
        if not key:
            return
        req = urllib.request.Request(OPENCODE_USAGE_URL, headers={
            "Authorization": "Bearer " + key, "Accept": "application/json",
            "User-Agent": "hermes-agent (cost-footer)"})
        with urllib.request.urlopen(req, timeout=10) as r:
            data = json.loads(r.read(20000).decode("utf-8", "replace"))
        u = data.get("usage") if isinstance(data, dict) else None
        if not isinstance(u, dict):
            return
        out = {"at": time.time()}
        for src, dst in (("rolling", "fiveHour"), ("weekly", "weekly"), ("monthly", "monthly")):
            w = u.get(src)
            if isinstance(w, dict) and _num(w.get("percent")) is not None:
                out[dst] = {"percent": float(w["percent"]), "status": str(w.get("status") or ""),
                            "resetsAt": str(w.get("resetsAt") or "")}
        tmp = OPENCODE_CACHE.with_name(f"usage-opencode.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(out), encoding="utf-8")
        os.replace(tmp, OPENCODE_CACHE)
    except Exception as e:
        _log(f"OpenCode Go usage poll failed: {type(e).__name__}")
    finally:
        _OC["polling"] = False


# Plan caps shown next to each percent (Boss via Retard 2026-12-16): dollars for the paid plans,
# plain credit numbers for GOAT (14 per 5h, 35 per week, 100 per month: "of 14" / "of 35" / "of 100").
PLAN_CAPS = {
    "OpenKodo": {"5h": "$37.50", "Week": "$75", "Month": "$250"},
    "OpenCode Go": {"5h": "$20", "Week": "$50", "Month": "$100"},
    "GOAT": {"5h": "14", "Week": "35", "Month": "100"},
}


def _limit_part(label: str, pct: float, cap, approx: bool = False) -> str:
    """One plan window: '5h 1% of $37.50' (approx adds '~' before the percent); 'Month n/a' when no cap exists."""
    if cap is None:
        return f"{label} n/a"
    return f"{label} {'~' if approx else ''}{int(pct)}% of {cap}"


def _opencode_limits(now: float) -> str:
    """'5h 4% of $20 · Week 1% of $50 · Month 0% of $100' from the live endpoint (cached), or '' if unavailable."""
    try:
        if not _env_key_set(OPENCODE_KEY_ENV):
            return ""
        d = {}
        try:
            d = json.loads(OPENCODE_CACHE.read_text(encoding="utf-8"))
        except Exception:
            d = {}
        at = d.get("at") if isinstance(d, dict) else None
        age = now - at if isinstance(at, (int, float)) else None
        if (age is None or age > OPENCODE_POLL_S) and not _OC["polling"] and now - _OC["last_try"] > 30:
            _OC.update(polling=True, last_try=now)
            threading.Thread(target=_opencode_poll, name="cost-footer-opencode-usage", daemon=True).start()
        if age is None or age > OPENCODE_LIVE_MAX_AGE_S:
            return ""
        parts = []
        caps = PLAN_CAPS["OpenCode Go"]
        for w, short in (("fiveHour", "5h"), ("weekly", "Week"), ("monthly", "Month")):
            v = d.get(w)
            if isinstance(v, dict) and _num(v.get("percent")) is not None:
                parts.append(_limit_part(short, float(v["percent"]), caps[short]))
        return " · ".join(parts)
    except Exception:
        return ""


# ---- OpenKodo plan usage (Boss 2026-12-15: OpenKodo first in refusal-router v1.8) -------------------------
# GET https://api.openkodo.ai/api/plugin/usage -> window_5h_used_pct / window_7d_used_pct / plan_used_pct.
# Polled in a background thread at most every OPENKODO_POLL_S (never blocks a reply), cached in usage-openkodo.json.
OPENKODO_USAGE_URL = "https://api.openkodo.ai/api/plugin/usage"
OPENKODO_KEY_ENV = "OPENKODO_API_KEY"
OPENKODO_CACHE = DIR / "usage-openkodo.json"
OPENKODO_POLL_S = 120
OPENKODO_LIVE_MAX_AGE_S = 1800
_OK = {"polling": False, "last_try": 0.0}


def _openkodo_poll() -> None:
    import urllib.request

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):  # the key never leaves the configured URL
            return None
    try:
        key = _env_value(OPENKODO_KEY_ENV)
        if not key:
            return
        req = urllib.request.Request(OPENKODO_USAGE_URL, headers={
            "Accept": "application/json", "User-Agent": "hermes-agent (cost-footer)"})
        req.add_unredirected_header("Authorization", "Bearer " + key)
        with urllib.request.build_opener(_NoRedirect).open(req, timeout=10) as r:
            data = json.loads(r.read(50000).decode("utf-8", "replace"))
        if not isinstance(data, dict):
            return
        out = {"at": time.time()}
        for src, dst in (("window_5h_used_pct", "h5"), ("window_7d_used_pct", "d7"), ("plan_used_pct", "plan")):
            if _num(data.get(src)) is not None:
                out[dst] = float(data[src])
        for k in ("resets_5h_at", "resets_7d_at", "period_end"):
            if isinstance(data.get(k), str):
                out[k] = data[k][:40]
        if isinstance(data.get("plan"), str):
            out["plan_name"] = data["plan"][:40]
        tmp = OPENKODO_CACHE.with_name(f"usage-openkodo.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(out), encoding="utf-8")
        os.replace(tmp, OPENKODO_CACHE)
    except Exception as e:
        _log(f"OpenKodo usage poll failed: {type(e).__name__}")
    finally:
        _OK["polling"] = False


def _openkodo_limits(now: float) -> str:
    """'5h 1% of $37.50 · Week 0% of $75 · Month 6% of $250' from the OpenKodo usage endpoint (cached >= 60 s), or '' if unavailable."""
    try:
        if not _env_key_set(OPENKODO_KEY_ENV):
            return ""
        try:
            d = json.loads(OPENKODO_CACHE.read_text(encoding="utf-8"))
        except Exception:
            d = {}
        at = d.get("at") if isinstance(d, dict) else None
        age = now - at if isinstance(at, (int, float)) else None
        if (age is None or age > max(60, OPENKODO_POLL_S)) and not _OK["polling"] and now - _OK["last_try"] > 60:
            _OK.update(polling=True, last_try=now)
            threading.Thread(target=_openkodo_poll, name="cost-footer-openkodo-usage", daemon=True).start()
        if age is None or age > OPENKODO_LIVE_MAX_AGE_S:
            return ""
        parts = []
        caps = PLAN_CAPS["OpenKodo"]
        for k, short in (("h5", "5h"), ("d7", "Week"), ("plan", "Month")):
            v = _num(d.get(k))
            if v is not None:
                parts.append(_limit_part(short, v, caps[short]))
        return " · ".join(parts)
    except Exception:
        return ""


def _goat_limits(now: float) -> str:
    """'5h ~1% of 14 · Week ~0% of 35 · Month ~0% of 100' from refusal-router's usage-state-commandcode.json."""
    try:
        f = _home() / "plugins" / "refusal-router" / "usage-state-commandcode.json"
        d = json.loads(f.read_text(encoding="utf-8"))
        if not isinstance(d, dict) or not _env_key_set(str(d.get("key_env") or "COMMANDCODE_API_KEY")):
            return ""
        parts = []
        caps = PLAN_CAPS["GOAT"]
        for w, short in (("fiveHour", "5h"), ("weekly", "Week"), ("monthly", "Month")):
            r = _window_pct(d, w, now)
            if r is None:
                if w != "monthly":
                    continue
                r = (0.0, False, 0.0)   # monthly window not written by the router yet -> 0% estimate
            pct, real, _reset = r
            parts.append(_limit_part(short, pct, caps[short], approx=not real))
        return " · ".join(parts)
    except Exception:
        return ""


# ---- Vercel AI Gateway / Token Pass usage (Boss 2026-12-18: Vercel is first provider) ----
# GET https://ai-gateway.vercel.sh/v1/credits -> token_pass {granted, remaining, resets_at}, balance, total_used.
# Polled in a background thread (never blocks a reply), cached in usage-vercel.json.
VERCEL_USAGE_URL = "https://ai-gateway.vercel.sh/v1/credits"
VERCEL_KEY_ENV = "AI_GATEWAY_API_KEY"
VERCEL_CACHE = DIR / "usage-vercel.json"
VERCEL_POLL_S = 120
VERCEL_LIVE_MAX_AGE_S = 1800
_VE = {"polling": False, "last_try": 0.0}


def _vercel_poll() -> None:
    import urllib.request
    try:
        key = _env_value(VERCEL_KEY_ENV)
        if not key:
            return
        req = urllib.request.Request(VERCEL_USAGE_URL, headers={
            "Authorization": "Bearer " + key, "Accept": "application/json",
            "User-Agent": "hermes-agent (cost-footer)"})
        with urllib.request.urlopen(req, timeout=10) as r:
            data = json.loads(r.read(20000).decode("utf-8", "replace"))
        if not isinstance(data, dict):
            return
        tp = data.get("token_pass") if isinstance(data.get("token_pass"), dict) else {}
        out = {"at": time.time()}
        for k in ("granted", "remaining"):
            v = _num(tp.get(k))
            if v is not None:
                out[k] = float(v)
        for k in ("balance", "total_used"):
            v = _num(data.get(k))
            if v is not None:
                out[k] = float(v)
        if isinstance(tp.get("resets_at"), str):
            out["resets_at"] = tp["resets_at"][:40]
        tmp = VERCEL_CACHE.with_name(f"usage-vercel.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(out), encoding="utf-8")
        os.replace(tmp, VERCEL_CACHE)
    except Exception as e:
        _log(f"Vercel usage poll failed: {type(e).__name__}")
    finally:
        _VE["polling"] = False


def _vercel_limits(now: float) -> str:
    """'Token Pass 1% of $6.67' from the Vercel credits endpoint (cached), or ''. Boss 12/18: no reset date or balance."""
    try:
        if not _env_key_set(VERCEL_KEY_ENV):
            return ""
        try:
            d = json.loads(VERCEL_CACHE.read_text(encoding="utf-8"))
        except Exception:
            d = {}
        at = d.get("at") if isinstance(d, dict) else None
        age = now - at if isinstance(at, (int, float)) else None
        if (age is None or age > VERCEL_POLL_S) and not _VE["polling"] and now - _VE["last_try"] > 30:
            _VE.update(polling=True, last_try=now)
            threading.Thread(target=_vercel_poll, name="cost-footer-vercel-usage", daemon=True).start()
        if age is None or age > VERCEL_LIVE_MAX_AGE_S:
            return ""
        granted, remaining = _num(d.get("granted")), _num(d.get("remaining"))
        if not (granted and granted > 0 and remaining is not None):
            return ""
        used = max(0.0, granted - remaining)
        pct = min(100.0, 100.0 * used / granted)
        return f"Token Pass {pct:.0f}% of ${granted:.2f}"
    except Exception:
        return ""


def limits_for(label: str, now=None) -> str:
    now = time.time() if now is None else now
    if label == "OpenKodo":
        return _openkodo_limits(now)
    if label == "OpenCode Go":
        return _opencode_limits(now)
    if label == "GOAT":
        return _goat_limits(now)
    if label == "Vercel":
        return _vercel_limits(now)
    return ""   # Nebius / OpenUncensored / local: no plan window tracked


def _fmt_ctx_tokens(n) -> str:
    """Compact context token count: 69900 -> '70k', 128000 -> '128k', 2300 -> '2.3k'."""
    n = _int(n)
    if n <= 0:
        return "0"
    if n >= 1_000_000:
        return f"{n / 1e6:.1f}".rstrip("0").rstrip(".") + "M"
    if n >= 10_000:
        return f"{n / 1000:.0f}k"
    if n >= 1000:
        return f"{n / 1000:.1f}".rstrip("0").rstrip(".") + "k"
    return str(n)


def _fmt_pct(pct) -> str:
    try:
        p = float(pct)
    except (TypeError, ValueError):
        return "0%"
    return f"{p:.0f}%" if p >= 1 else f"{p:.1f}%"


def format_simple(cost=None, partial_unknown: bool = False, approx: bool = False, today=None,
                  provider: str = "", limits: str = "", ctx_pct=None, no_usage: bool = False,
                  tin=None, tout=None, cached: int = 0, calls=None,
                  ctx_tokens=None, ctx_len=None) -> str:
    """Plain 6-line footer (Boss 2026-12-16, no emoji or icons, plan split over two lines):
      Cost: $0.0010 · 1 call
      In: 69.9k (64.6k cached) · Out: <0.1k
      Today: $2.97
      OpenKodo · 5h 1% of $37.50
      Week 0% of $75 · Month 6% of $250
      Context: 70k of 1M (7%)
    """
    if no_usage:
        head = "Cost: usage ?"
    elif cost is None:
        head = "Cost: price ?"
    else:
        head = ("Cost: " + ("~" if approx else "") + "$" + f"{cost:.4f}"
                + (" + price ?" if partial_unknown else ""))
    if calls is not None:
        head += f" · {calls} " + ("call" if calls == 1 else "calls")
    lines = [head]
    if tin is not None and tout is not None and not no_usage:
        lines.append(f"In: {_fmt_k(tin)} ({_fmt_k(cached or 0)} cached) · Out: {_fmt_k(tout)}")
    if today is not None:
        lines.append("Today: " + _money(today))
    plan_first, plan_rest = limits, ""
    if limits and " · " in limits:
        _parts = limits.split(" · ", 1)
        plan_first, plan_rest = _parts[0], _parts[1]
    if provider:
        lines.append(provider + (" · " + plan_first if plan_first else ""))
    elif plan_first:
        lines.append(plan_first)
    if plan_rest:
        lines.append(plan_rest)
    if ctx_tokens and ctx_len:
        try:
            pct = ctx_pct if ctx_pct is not None else 100.0 * float(ctx_tokens) / float(ctx_len)
        except (TypeError, ValueError, ZeroDivisionError):
            pct = 0.0
        lines.append(f"Context: {_fmt_ctx_tokens(ctx_tokens)} of {_fmt_ctx_tokens(ctx_len)} ({_fmt_pct(pct)})")
    elif ctx_pct is not None:
        lines.append("Context: " + _fmt_pct(ctx_pct))
    return "\n".join(lines)

# ---- persisted running totals ---------------------------------------------------------------
def _load_usage(path: Path) -> dict:
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(d, dict) and isinstance(d.get("days", {}), dict) and isinstance(d.get("sessions", {}), dict):
            d.setdefault("days", {})
            d.setdefault("sessions", {})
            return d
        raise ValueError("unexpected usage.json shape")
    except FileNotFoundError:
        pass
    except Exception:
        try:  # keep the unreadable ledger instead of silently overwriting it
            os.replace(path, path.with_name(path.name + time.strftime(".corrupt-%Y%m%d-%H%M%S")))
            _log(f"{path.name} was unreadable; moved aside and started a new ledger")
        except Exception:
            pass
    return {"days": {}, "sessions": {}}


def _add(bucket: dict, cost: float, tin: int, tout: int, calls: int) -> float:
    bucket["cost"] = round(float(bucket.get("cost", 0.0)) + cost, 8)
    bucket["in"] = int(bucket.get("in", 0)) + tin
    bucket["out"] = int(bucket.get("out", 0)) + tout
    bucket["calls"] = int(bucket.get("calls", 0)) + calls
    return bucket["cost"]


def record_usage(session_id: str, cost: float, tin: int, tout: int, calls: int, path=None, now=None):
    """Add this turn (priced cost only) to today's and the session's totals -> (today, session) or (None, None)."""
    try:
        path = Path(path) if path else USAGE_FILE
        now = now or time.time()
        day = time.strftime("%Y-%m-%d", time.localtime(now))
        d = _load_usage(path)
        today = _add(d["days"].setdefault(day, {}), cost, tin, tout, calls)
        sess = None
        if session_id:
            s = d["sessions"].setdefault(str(session_id), {})
            sess = _add(s, cost, tin, tout, calls)
            s["ts"] = now
        for old in sorted(d["days"])[:-KEEP_DAYS]:
            d["days"].pop(old, None)
        if len(d["sessions"]) > KEEP_SESSIONS:
            keep = sorted(d["sessions"].items(), key=lambda kv: kv[1].get("ts", 0))[-KEEP_SESSIONS:]
            d["sessions"] = dict(keep)
        tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(d, indent=1), encoding="utf-8")
        os.replace(tmp, path)
        return today, sess
    except Exception:
        logger.debug("cost-footer: usage persist failed", exc_info=True)
        return None, None


# ---- accumulation ---------------------------------------------------------------------------
def _new_acc(now: float) -> dict:
    return {"by": {}, "calls": 0, "ts": now, "last_prompt": 0, "ctx_len": 0}


def _add_call(acc: dict, provider, base_url, model, usage, now: float, main: bool, ctx_len=None,
              response_model=None) -> None:
    key = (str(provider or ""), _host(base_url), str(model or ""), str(base_url or ""),
           str(response_model or ""))
    b = acc["by"].setdefault(key, {"in": 0, "out": 0, "cached": 0, "calls": 0, "missing": 0})
    got = _usage_tokens(usage)
    b["calls"] += 1
    try:  # main (answer) calls vs auxiliary side calls, for the simple footer's "who answered"
        if main:
            b["main_calls"] = b.get("main_calls", 0) + 1
            if got is not None:
                b["main_out"] = b.get("main_out", 0) + got[1]
        else:
            b["aux_calls"] = b.get("aux_calls", 0) + 1
    except Exception:
        pass
    acc["calls"] += 1
    acc["ts"] = now
    if got is None:
        b["missing"] += 1
        return
    b["in"] += got[0]
    b["out"] += got[1]
    b["cached"] += got[2]
    try:  # remember the tokens of calls made inside a peak window (priced with the peak multiplier later)
        if in_peak_window(now):
            pk = b.setdefault("peak", {"in": 0, "out": 0, "cached": 0})
            pk["in"] += got[0]; pk["out"] += got[1]; pk["cached"] += got[2]
    except Exception:
        pass
    if main:
        acc["last_prompt"] = got[0]
        if ctx_len:
            acc["ctx_len"] = _int(ctx_len)


def _prune(now: float) -> None:
    for k in [k for k, v in _TURNS.items() if now - v["ts"] > _MAX_AGE_S]:
        _TURNS.pop(k, None)
    for k in [k for k, v in _PENDING.items() if now - v["ts"] > _MAX_AGE_S * 6]:
        _PENDING.pop(k, None)
    while len(_TURNS) > _MAX_ENTRIES:
        _TURNS.pop(next(iter(_TURNS)), None)
    while len(_PENDING) > 200:
        _PENDING.pop(next(iter(_PENDING)), None)


def _key(turn_id, session_id) -> str:
    return str(turn_id) if turn_id else f"s:{session_id or ''}"


def post_api_request(session_id="", turn_id="", usage=None, model="", provider="", base_url="",
                     context_length=None, response_model=None, **_kw):
    try:
        now = time.time()
        with _LOCK:
            _prune(now)
            acc = _TURNS.setdefault(_key(turn_id, session_id), _new_acc(now))
            _add_call(acc, provider, base_url, model, usage, now, True, context_length, response_model)
        _maybe_refresh(base_url)
    except Exception:
        logger.debug("cost-footer: post_api_request failed", exc_info=True)
    return None


def post_auxiliary_call(session_id="", turn_id="", usage=None, model="", provider="", base_url="",
                        response_model=None, **_kw):
    """Auxiliary model calls (compression, titles, background review...). Successful calls are counted (without usage => "~");
    if their turn is already finished they are added to the session's next footer."""
    try:
        if _kw.get("error") or _kw.get("error_type"):
            return None  # failed attempt: not billed
        # usage=None on a successful call (e.g. streamed aux call) is counted as "missing" -> footer shows "~"
        now = time.time()
        with _LOCK:
            _prune(now)
            k = _key(turn_id, session_id)
            acc = _TURNS.get(k) or _TURNS.get(_key("", session_id))
            if acc is None:
                if not session_id:
                    return None  # sessionless orphan: nothing safe to attach it to
                acc = _PENDING.setdefault(str(session_id), _new_acc(now))
            _add_call(acc, provider, base_url, model, usage, now, False, None, response_model)
        _maybe_refresh(base_url)
    except Exception:
        logger.debug("cost-footer: post_auxiliary_call failed", exc_info=True)
    return None


def _merge(into: dict, src: dict) -> None:
    for k, b in src["by"].items():
        t = into["by"].setdefault(k, {"in": 0, "out": 0, "cached": 0, "calls": 0, "missing": 0})
        for f in ("in", "out", "cached", "calls", "missing", "main_calls", "main_out", "aux_calls"):
            if f in b or f in t:
                t[f] = t.get(f, 0) + b.get(f, 0)
        pk = b.get("peak")
        if isinstance(pk, dict):
            tp = t.setdefault("peak", {"in": 0, "out": 0, "cached": 0})
            for f in ("in", "out", "cached"):
                tp[f] += pk.get(f, 0)
    into["calls"] += src["calls"]


def summarize(acc: dict) -> dict:
    """Price every per-model bucket. Returns totals + per-model list; unknown prices are excluded from cost."""
    cost, unknown, approx = 0.0, False, False
    tin = tout = cached = 0
    models = []
    served_list = []   # simple footer: one entry per bucket {label, cost, out, main_calls, aux_calls, calls, main_out}
    for (prov, host, model, base_url, resp_model), b in acc["by"].items():
        tin += b["in"]; tout += b["out"]; cached += b["cached"]
        if b["missing"]:
            approx = True
        p = None
        if resp_model and resp_model != model:  # price by the model that actually served the call, if known
            p = price_for(prov, base_url, resp_model)
            if p is not None and p.get("src") != "local":
                model = resp_model
            else:
                p = None  # local servers echo file names etc.; keep the configured model's price and nickname
        if p is None:
            p = price_for(prov, base_url, model)
        if p is None:
            unknown = True
            tag = f"{model}@{host or prov}"
            if tag not in _WARNED:
                _WARNED.add(tag)
                _log(f"no known price for model '{model}' (provider '{prov}', host '{host}'); shown as 'price ?' "
                     f"and left out of totals. Add it to {PRICES_FILE.name}.")
            models.append((short_model(model), None))
            served_list.append({"label": provider_label(prov, host, model, short_model(model)), "cost": None,
                           "out": b["out"], "main_out": b.get("main_out", 0), "calls": b["calls"],
                           "main_calls": b.get("main_calls"), "aux_calls": b.get("aux_calls", 0)})
            continue
        c = _call_cost(b["in"], b["out"], b["cached"], p)
        pk = b.get("peak")
        if pk and (pk["in"] or pk["out"]):
            served = str(model or "").strip().lower()
            mult = _peak_multipliers().get(served)
            if mult and mult != 1.0:  # OpenCode Go calls made in a peak window: live price = list x multiplier
                c += (mult - 1.0) * _call_cost(pk["in"], pk["out"], pk["cached"], p)
        cost += c
        _short = short_model(model, p.get("short", ""))
        models.append((_short, c))
        served_list.append({"label": provider_label(prov, host, model, _short), "cost": c,
                       "out": b["out"], "main_out": b.get("main_out", 0), "calls": b["calls"],
                       "main_calls": b.get("main_calls"), "aux_calls": b.get("aux_calls", 0)})
    merged: dict = {}
    for n, c in models:  # merge buckets that share a short name
        if n in merged:
            merged[n] = None if (merged[n] is None or c is None) else merged[n] + c
        else:
            merged[n] = c
    priced_any = any(c is not None for _, c in models)
    no_usage = tin == 0 and tout == 0 and acc["calls"] > 0
    return {"cost": cost if (priced_any and not no_usage) else None, "unknown": unknown, "approx": approx,
            "no_usage": no_usage,
            "in": tin, "out": tout, "cached": cached, "calls": acc["calls"], "models": list(merged.items()),
            "served": served_list}


# ---- reply transform ------------------------------------------------------------------------
def transform_llm_output(response_text="", session_id="", turn_id="", model="", **_kw):
    try:
        cfg = _settings()
        skip = (not cfg.get("enabled") or not isinstance(response_text, str) or not response_text.strip()
                or bool(_START_RE.match(response_text)) or bool(_FOOTER_BOTTOM_RE.search(response_text)))
        with _LOCK:
            acc = _TURNS.pop(_key(turn_id, session_id), None)
            if acc is None and turn_id:
                acc = _TURNS.pop(_key("", session_id), None)
            if skip or acc is None or acc["calls"] <= 0:
                return None  # pending aux usage stays queued for the session's next footer
            pend = _PENDING.pop(str(session_id), None) if session_id else None
            if pend is not None:
                _merge(acc, pend)
        s = summarize(acc)
        today = sess = None
        if s["cost"] is not None and s["cost"] > 0:
            with _LOCK:  # always persisted; show_totals only controls display
                today, sess = record_usage(session_id, s["cost"], s["in"], s["out"], s["calls"])
        elif cfg.get("show_totals"):
            with _LOCK:
                d = _load_usage(USAGE_FILE)
                day = time.strftime("%Y-%m-%d")
                today = (d["days"].get(day) or {}).get("cost")
                sess = (d["sessions"].get(str(session_id)) or {}).get("cost")
            today = today if today is not None else (0.0 if s["cost"] is not None else None)
            sess = sess if sess is not None else (0.0 if (s["cost"] is not None and session_id) else None)
        if not cfg.get("show_totals"):
            today = sess = None
        ctx_pct = None
        if acc["ctx_len"] and acc["last_prompt"]:
            ctx_pct = 100.0 * acc["last_prompt"] / acc["ctx_len"]
        show = cfg.get("show_model_line")
        if SIMPLE_FOOTER:
            served_lbl = _take_served_by(session_id, turn_id) if show else ""
            prov = served_lbl or (main_provider(s.get("served")) if show else "")
            lim = limits_for(prov, None) if (prov and cfg.get("show_limits")) else ""
            if prov == "mixed":
                lim = ""
            line = format_simple(s["cost"], s["unknown"] and s["cost"] is not None, s["approx"], today,
                                 prov, lim, ctx_pct if show else None, s["no_usage"],
                                 tin=s["in"], tout=s["out"], cached=s["cached"], calls=s["calls"],
                                 ctx_tokens=acc["last_prompt"] if show else None,
                                 ctx_len=acc["ctx_len"] if show else None)
        else:
          line = format_footer(s["in"], s["out"], s["calls"], s["cost"], s["unknown"] and s["cost"] is not None,
                             s["approx"], s["cached"], today, sess,
                             s["models"] if show else None, ctx_pct if show else None, s["no_usage"],
                             extra=limits_segment() if (show and cfg.get("show_limits")) else None,
                             route_note=_take_route_note(session_id, turn_id) if show else None)
        alerts = []
        try:
            if cfg.get("show_limits", True):
                alerts = _take_limit_alerts(session_id, turn_id)
        except Exception:
            alerts = []
        if alerts:
            if "\U0001F9E0" not in line and line.count("\n") == 0 and not cfg.get("show_model_line"):
                pass
            line = line + "".join("\n" + a for a in alerts)
        if str(cfg.get("position")).lower() == "bottom":
            return response_text.rstrip() + "\n\n" + line
        return line + "\n\n---\n\n" + response_text
    except Exception:
        logger.debug("cost-footer: transform_llm_output failed", exc_info=True)
        return None


# ---- keep footers out of what the model is sent -----------------------------------------------
def strip_footer(text):
    """Remove a leading (or trailing) cost footer from text; returns the input unchanged if none."""
    if not isinstance(text, str):
        return text
    if "this task (" not in text:
        first = text.lstrip().split("\n", 1)[0]
        if not (_NEW_LINE_RE.match(first) or _FOOTER_BOTTOM_RE.search(text)):
            return text
    out = _FOOTER_RE.sub("", text, count=1) if _START_RE.match(text) else text
    if out is not text:  # drop the horizontal-rule divider that follows a top footer
        out = re.sub(r"^\s*(?:-{3,}|\*{3,}|_{3,})\s*\n+", "", out, count=1)
    return _FOOTER_BOTTOM_RE.sub("", out, count=1)


def strip_request_footers(request):
    """Copy of an LLM request with footers removed from assistant messages, or None if nothing changed."""
    if not isinstance(request, dict):
        return None
    key = "messages" if isinstance(request.get("messages"), list) else (
        "input" if isinstance(request.get("input"), list) else None)  # chat/messages vs Responses API
    if key is None:
        return None
    changed = False
    msgs = []
    for m in request[key]:
        if isinstance(m, dict) and m.get("role") == "assistant":
            c = m.get("content")
            if isinstance(c, str):
                n = strip_footer(c)
                if n != c:
                    m = {**m, "content": n}
                    changed = True
            elif isinstance(c, list):
                parts = []
                for p in c:
                    if isinstance(p, dict) and isinstance(p.get("text"), str):
                        n = strip_footer(p["text"])
                        if n != p["text"]:
                            p = {**p, "text": n}
                            changed = True
                    parts.append(p)
                m = {**m, "content": parts}
        msgs.append(m)
    return {**request, key: msgs} if changed else None


def llm_request_middleware(request=None, **_kw):
    try:
        if not _settings().get("strip_from_history"):
            return None
        new = strip_request_footers(request)
        if new is None:
            return None
        logger.info("cost-footer: stripped old cost footers from the request sent to the model")
        return {"request": new, "source": "cost-footer", "reason": "strip old cost footers from sent history"}
    except Exception:
        logger.debug("cost-footer: llm_request middleware failed", exc_info=True)
        return None


def register(ctx) -> None:
    ctx.register_hook("post_api_request", post_api_request)
    try:
        ctx.register_hook("post_auxiliary_call", post_auxiliary_call)
    except Exception:
        logger.warning("cost-footer: could not register post_auxiliary_call", exc_info=True)
    # hold_stream: the reply is not streamed token-by-token, so the TOP footer is guaranteed to be in what
    # the user sees (a held turn fails closed with a notice only if this callback raised/timed out; it never raises).
    ctx.register_hook("transform_llm_output", transform_llm_output, hold_stream=True)
    try:
        ctx.register_middleware("llm_request", llm_request_middleware)
    except Exception:
        logger.warning("cost-footer: could not register llm_request middleware; footers stay in history",
                       exc_info=True)
