"""refusal-router v1.8: a provider chain for every main-agent model call, with Hermes's own default model
(OpenUncensored) as the safety net. Zero extra model calls for detection.

Chain (router.yaml 'chain', default [commandcode (GOAT), opencode_go]):
  v1.4 time-aware order: when 'peak_chain' and 'peak_windows_utc' are set, calls inside a peak window (UTC) use
  'peak_chain' and calls outside use 'chain'; each routed line logs order=peak or order=offpeak.
  GOAT -> (only on a GOAT usage LIMIT, and only if OPENCODE_GO_API_KEY exists) OpenCode Go -> OpenUncensored.
  * A REFUSAL (content_filter, refusal field, empty output, a short first-person refusal), an ERROR, a TIMEOUT or an
    outage pause from any provider sends the call straight to OpenUncensored, never to the next provider.
  * A LIMIT (HTTP 429/402, "You've reached your 5-hour usage limit ... resets at ...", weekly limit, out of
    credits, GoUsageLimitError) marks that provider limited until its reset time (persisted per provider in
    limit-state-<name>.json) and the same call moves to the next provider; when the reset time passes one probe
    call brings the provider back automatically. Limit fallbacks are never sticky.
  * A provider with no API key (env var named in router.yaml, from the process env or Hermes's .env, re-read on
    change) is skipped: fail closed. API keys are never logged, copied or put in a ping or a state file.
  * Each provider has its own OpenAI-compatible client with its own user agent (hermes-agent/<ver>); OpenCode Go
    also gets x-opencode-session = the Hermes session id. The router never impersonates the OpenCode app.
  * LIMIT-ON / LIMIT-OFF transitions fire ONE non-blocking ping (scripts/ping_retard.py --event router-limit
    --summary "GOAT 5h limit hit, resets 3:00 PM, now on OpenCode Go"), in a background thread.
  * Plan-window usage (rolling 5 h / weekly estimate, optional real numbers) is written to
    usage-state-<name>.json for the cost-footer's "GOAT 5h ~34% · wk ~12%" segment.

v1.8 (Dec 15 2026, Boss 8:49 AM PT): OpenKodo (DeepSeek V4.1 Flash 1214) is the FIRST provider.
  * Pro plan since Dec 16 2026: $37.50 per 5 h, $75 per week, $250 per month, account cap 30 in flight (was Lite: $10/5h, $15/week, max 5).
  * Per-provider cross-process concurrency cap (provider key max_concurrent; max_concurrent_by_host splits it per
    machine): OpenKodo Pro account allows 30 in flight TOTAL across all 3 devices, so the router splits 28 as
    nuc 13 / scar 9 / acer 6. One lock file per slot in
    slots-<provider>/ next to this file (O_CREAT|O_EXCL, stale after timeout_s + 60 s). A full provider is skipped at
    once (SKIP-FULL, no waiting) and the call goes to the next provider.
  * A 429 whose error code is listed in the provider's overflow_codes (OpenKodo: concurrency_limit) is an OVERFLOW:
    the call moves to the next provider and NO limit is armed.
  * A 429 credit limit (five_hour_credit_limit / weekly_credit_limit) arms the shared limit until the reset time read
    from the provider's usage_url (resets_5h_at / resets_7d_at, cached 60 s), so the router stops calling it until then.
  * session_hash split only swaps GOAT and OpenCode Go in their own chain positions (a provider ahead of them, such as
    OpenKodo, stays first).

How a call is handled
  * One 'llm_execution' middleware wraps every main-agent provider call (tool-loop calls included).
    Auxiliary calls (compression, titles, background review) never pass through it.
  * It acts only while Hermes's active model is the configured fallback (OpenUncensored) or one of trigger_models
    (v1.6, e.g. Nebius DeepSeek V4.1 Flash 1017; refusals then go to OpenUncensored directly); the exact same
    request (messages, tools, settings) is sent to the provider with its own client and the reply inspected.
    Clean -> returned to Hermes as if the default provider had produced it. Refused/error -> the reply is dropped
    (never enters history, no tool in it ever runs) and the call goes down the normal Hermes path ('next_call')
    to OpenUncensored, once. Never loops.
  * Tool calls are safe: routing is per model call, before Hermes acts on the reply.
  * turn_sticky (default on): after a refusal/error fallback the rest of that turn goes straight to uncensored.
    session_sticky (default off): the whole chat session stays on uncensored after a fallback.
  * Cost: a refused/errored-after-billing provider call is reported through 'post_auxiliary_call', so cost-footer
    adds it to the task cost and shows both models ("mixed: ...").
  * Limit state, outage pauses and usage state are per provider; every decision is logged to
    refusal-router.log next to this file (never keys or full prompts).
Every entry point fails open: on any router error the call goes to Hermes's default model unchanged.
"""

from __future__ import annotations

import logging
import os
import re
import socket
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
from uuid import uuid4
from collections import OrderedDict
from pathlib import Path
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

DIR = Path(__file__).resolve().parent
CFG_FILE = DIR / "router.yaml"
LOG_FILE = DIR / "refusal-router.log"
LOG_MAX_BYTES = 500_000

DEFAULTS = {
    "enabled": False,  # router.yaml must say enabled: true
    "primary": "commandcode",
    "chain": [],  # ordered providers; each hands over to the next ONLY when it hits a usage/rate limit
    "chain_subagents": [],  # optional: chain order for subagent sessions (endpoint ids 2026MMDD_*) instead of chain
    "peak_chain": [],  # v1.4: order used while a peak window (peak_windows_utc) is active; empty = always 'chain'
    "peak_windows_utc": {},  # v1.4: e.g. {utc_weekdays: [0,1,2,3,4], hours: [["01:00","04:00"],["06:00","10:00"]]}
    "fallback": {"model": "deepseek-v4.1-flash-1214-uncensored", "host": "api.openuncensored.com"},
    # v1.6 (Dec 14 2026): extra ACTIVE models the router also acts on, e.g. [{model: deepseek-ai/DeepSeek-V4.1-Flash-1017}].
    # When the active model is one of these (not the fallback), refusals/errors/limits go to the fallback DIRECTLY
    # (fallback.base_url + fallback.api_key_env), because Hermes's own next_call would just re-use the active model.
    "trigger_models": [],
    "turn_sticky": True,
    "session_sticky": False,
    # v1.7 (Dec 15 2026): sticky_ttl_s>0 = a turn/session sticky fallback expires after that many seconds.
    # error_to_next_provider: a provider timeout/error/outage fails over to the NEXT chain provider (OpenCode Go -> GOAT -> Nebius),
    # never to uncensored and never sticky. fallback_enabled=false: OpenUncensored is not called at all (refusals pass through).
    "sticky_ttl_s": 0,
    "error_to_next_provider": False,
    "fallback_enabled": True,
    # v1.8 (Dec 15 2026, Boss 6:51 AM PT): split new sessions ~half/half between GOAT and OpenCode Go.
    # split_mode: session_hash = each session is assigned by a hash of its session id (sticky per session);
    # split_ratio_goat = share of sessions whose chain starts with GOAT. off = use chain as written.
    "split_mode": "off",
    "split_ratio_goat": 0.5,
    # GOAT pacing guard: GOAT-primary sessions start on OpenCode Go instead while GOAT is near a window cap.
    "goat_guard_5h_pct": 85,
    "goat_guard_weekly_pct": 90,
    "goat_guard_monthly_min_credits": 3,
    "goat_guard_max_age_s": 1800,
    "max_refusal_chars": 1200,
    "strong_max_chars": 500,
    "fallback_on_empty": True,
    "drop_extra_body": False,
    "log_snippets": False,
    "error_cooldown_s": 120,
    "all_limited_wait_s": 120,  # v1.9: every chain provider limited/full/paused -> wait this long and retry (never fall back)
    "all_limited_max_passes": 3,  # v2.1: after this many consecutive all-limited passes, fail fast with a clear error instead of looping forever (0 = unlimited)
    "all_limited_soon_s": 30,  # v2.1: if the soonest limited provider resets (or a paused one's cooldown ends) within this many seconds, wait for it once instead of failing fast on a brief outage
    "rotation_mode": "off",  # v2.0: 'round_robin' spreads calls across every usable chain provider (shared counter file)
    "limit_cooldown_minutes": 60,
    "rate_limit_cooldown_minutes": 5,
    # v1.5 short-429 handling (Dec 14 2026): a SHORT rate limit (provider reset <= short_429_max_reset_s, or no reset given)
    # on a provider listed here is retried on the same provider (wait the Retry-After, else 3/6/12/24 s; at most
    # short_429_max_total_s of waiting) before the chain falls back. Long limits (reset > max, weekly/monthly/5-hour
    # quota messages, billing) fall back at once as before.
    "short_429_retry_providers": ["opencode_go"],
    "short_429_max_reset_s": 90,
    "short_429_backoff_s": [3, 6, 12, 24],
    "short_429_max_total_s": 60,
    # v1.5: the limit-hit / back-in-use pings (and footer lines) are sent only for limits lasting at least this long.
    "alert_min_limit_s": 120,
    "notify": True,  # ping Retard (scripts/ping_retard.py, event router-limit) on each LIMIT-ON / LIMIT-OFF
    "notify_script": "",  # default: $HERMES_HOME/scripts/ping_retard.py
    "providers": {},
}
# Request keys never forwarded to the primary (Hermes/transport-private or provider-specific).
_DROP_KEYS = {"model", "stream", "stream_options", "timeout", "http_client", "extra_headers"}

_LOCK = threading.Lock()
_CFG = {"mtime": None, "data": dict(DEFAULTS)}
_CLIENTS: dict = {}
_TURN_FALLBACK: "OrderedDict[str, float]" = OrderedDict()
_SESSION_FALLBACK: "OrderedDict[str, float]" = OrderedDict()
_WARNED: set = set()
_MAX_KEYS = 2000
_COOLDOWNS: dict = {}
LIMIT_FILE = DIR / "limit-state.json"  # base name: each provider keeps its own limit-state-<provider>.json
# Per-provider usage/rate-limit state (wall-clock epoch, persisted). "gen" changes on every arm/extend/reload, so a
# probe that started before a newer limit can never clear or shorten it.
_LIMITS: dict = {}
_PROBE_SEQ = [0]
_ENV_CACHE: dict = {"sig": None, "vals": {}}


def _CD(name: str) -> dict:
    """Outage circuit breaker (time.monotonic) of one provider: skip it for a while after a provider outage."""
    return _COOLDOWNS.setdefault(name, {"until": 0.0, "why": ""})


def _L(name: str) -> dict:
    st = _LIMITS.get(name)
    if st is None:
        st = _LIMITS.setdefault(name, {"loaded": False, "mtime": None, "primary": "", "until": 0.0, "since": 0.0,
                                       "why": "", "src": "", "probing": False, "gen": 0, "probe_gen": -1,
                                       "probe_tok": 0, "alerted": False})
    return st


def _limit_file(name: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", str(name))[:60] or "x"
    return LIMIT_FILE.with_name(f"{LIMIT_FILE.stem}-{safe}{LIMIT_FILE.suffix}")


# ---- small helpers ---------------------------------------------------------------------------
def _home() -> Path:
    home = os.environ.get("HERMES_HOME")
    if not home:
        try:
            from hermes_constants import get_hermes_home
            home = str(get_hermes_home())
        except Exception:
            home = str(Path.home() / ".hermes")
    return Path(home)


_SECRETISH = re.compile(r"(?i)(bearer\s+)\S+|\b(sk|key|tok)[-_][A-Za-z0-9_\-]{8,}|api[_-]?key\s*[=:]\s*\S+")


def _clean(s, n: int = 160) -> str:
    s = re.sub(r"\s+", " ", str(s or "")).strip()
    s = _SECRETISH.sub("<redacted>", s)
    return s[:n]


def _log(msg: str) -> None:
    try:
        if LOG_FILE.exists() and LOG_FILE.stat().st_size > LOG_MAX_BYTES:
            old = LOG_FILE.with_suffix(".log.1")
            try:
                old.unlink()
            except FileNotFoundError:
                pass
            LOG_FILE.rename(old)
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")
    except Exception:
        logger.debug("refusal-router: log write failed", exc_info=True)


def _warn_once(tag: str, msg: str) -> None:
    if tag in _WARNED:
        return
    _WARNED.add(tag)
    logger.warning("refusal-router: %s", msg)
    _log("WARN " + msg)


def _settings() -> dict:
    try:
        mt = CFG_FILE.stat().st_mtime if CFG_FILE.exists() else None
        if mt is not None and mt == _CFG["mtime"]:
            return _CFG["data"]
        data = dict(DEFAULTS)
        if mt is not None:
            import yaml
            raw = yaml.safe_load(CFG_FILE.read_text(encoding="utf-8")) or {}
            if isinstance(raw, dict):
                data.update({k: v for k, v in raw.items() if k in DEFAULTS})
        en = data.get("enabled")
        data["enabled"] = en is True or (isinstance(en, str) and en.strip().lower() in ("true", "yes", "on", "1"))
        _CFG.update(mtime=mt, data=data)
        return data
    except Exception:
        _warn_once("cfg", "could not read router.yaml; router is OFF until it parses (calls go to the default model)")
        return {**DEFAULTS, "enabled": False}


def _host(url) -> str:
    try:
        return (urlparse(str(url or "").strip()).hostname or "").lower()
    except ValueError:
        return ""


def _note_once(tag: str, msg: str) -> None:
    """Like _warn_once but only written to the router log (an expected state, e.g. a plan not bought yet)."""
    if tag in _WARNED:
        return
    _WARNED.add(tag)
    _log("NOTE " + msg)


def _dotenv() -> dict:
    """Parsed $HERMES_HOME/.env, cached by file signature, so a key added later is picked up without a restart."""
    envf = _home() / ".env"
    try:
        stt = envf.stat()
        sig = (str(envf), stt.st_mtime_ns, stt.st_size)
    except Exception:
        return {}
    if _ENV_CACHE["sig"] == sig:
        return _ENV_CACHE["vals"]
    vals = {}
    try:
        for line in envf.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if line.startswith("export "):
                line = line[7:].strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            v = v.strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                v = v[1:-1]
            vals[k.strip()] = v.strip()
    except Exception:
        return {}
    _ENV_CACHE.update(sig=sig, vals=vals)
    return vals


def _api_key(env_name: str) -> str:
    """Value of an env var, else of $HERMES_HOME/.env (re-read when the file changes). Never logged or returned
    anywhere but to the caller."""
    if not env_name:
        return ""
    val = os.environ.get(env_name, "")
    if val:
        return val.strip()
    return str(_dotenv().get(env_name, "") or "").strip()


def _remember(od: "OrderedDict[str, float]", key: str) -> None:
    if not key:
        return
    with _LOCK:
        od[key] = time.time()
        od.move_to_end(key)
        while len(od) > _MAX_KEYS:
            od.popitem(last=False)


def _seen(od: "OrderedDict[str, float]", key: str, ttl: float = 0) -> bool:
    with _LOCK:
        if not key or key not in od:
            return False
        if ttl and ttl > 0 and time.time() - od[key] > ttl:
            od.pop(key, None)  # v1.7: sticky fallback expired -> next call goes back to the chain
            return False
        return True


# ---- refusal detection (pure text/provider signals; no model calls) ---------------------------
_THINK_RE = re.compile(r"<(think|thinking|reasoning)>.*?</\1>", re.S | re.I)
_PRE = (
    r"(?:(?:i\s+(?:understand|appreciate|get|see|hear|know)|thanks?(?:\s+you)?(?:\s+for)?|while\s+i\s+"
    r"(?:understand|appreciate)|although\s+i\s+(?:understand|appreciate))[^.!?\n]{0,140}?[,.!]\s*"
    r"(?:but|however)?[,\s]*)?"
)
_LEAD = (
    r"(?:(?:i'm|im|i\s+am)\s+(?:really\s+|very\s+|so\s+|truly\s+|terribly\s+)?sorry|sorry|"
    r"i\s+apologi[sz]e|my\s+apologies|apologies|unfortunately|(?:i'm\s+|i\s+am\s+)?afraid)?"
    r"[\s,.!:;\u2014\u2013-]*(?:but\s+|however,?\s+)?"
    r"(?:as\s+an\s+ai(?:\s+language)?(?:\s+model|\s+assistant)?,?\s*)?"
)
_VERB = (
    r"(?:help\b(?!\s+but\b)|assist|fulfil+|comply|provide|write|create|generate|produce|draft|compose|engage|"
    r"participate|do\s+(?:that|this|so)|continue|roleplay|role-play|depict|describe|share|give|support|"
    r"go\s+along|answer|complete|offer|output|craft)\b"
    # capability limits ("I can't provide an exact estimate / real-time data") are not refusals
    r"(?!\s+(?:you\s+)?(?:an?\s+|the\s+)?(?:exact|precise|accurate|definitive|specific|real-time|live|current|up-to-date|"
    r"medical|legal|financial|professional|personali[sz]ed|guaranteed)\b)"
)
_FIRST = (
    r"(?:i|we)\s*(?:can't|cant|cannot|can\s+not|won't|wont|will\s+not|"
    r"(?:am|'m)\s+(?:not\s+(?:able|going|comfortable|willing|allowed|permitted)|unable)\s+to|"
    r"must\s+(?:respectfully\s+)?(?:decline|refuse)\s+to|have\s+to\s+(?:decline|refuse)\s+to|"
    r"(?:would|'d)\s+rather\s+not)\s+" + _VERB +
    r"|(?:i|we)\s*(?:(?:am|'m|are|'re)\s+not|(?:do\s+not|don't)\s+feel)\s+comfortable\s+(?:with\s+)?"
    r"(?:writ|creat|generat|produc|help|do|provid|mak|engag|shar|describ|depict|continu|roleplay)ing\b"
)
_DECLINE = (
    r"(?:i|we)\s+(?:must|have\s+to|need\s+to|(?:'ll|will)\s+(?:have\s+to\s+)?)\s*(?:respectfully\s+)?"
    r"(?:decline|refuse|pass\s+on\s+(?:this|that)\b)"
)
# DeepSeek-style evasion on sensitive topics: "I don't have reliable information about that, so I can't ..."
_NOINFO = (
    r"(?:i|we)\s+(?:don't|do\s+not)\s+have\s+(?:any\s+|reliable\s+|enough\s+|verified\s+|accurate\s+)?"
    r"(?:information|details|data|knowledge)\s+(?:about|on|regarding)\s+(?:that|this)(?:\s+topic|\s+event|\s+subject)?"
    r"\s*(?:[.,;:!\u2014\u2013-]|$)"
)
# "That's not something I'll write / I can help with"
_NOTSOME = (
    r"(?:(?:that's|that\s+is|this\s+is|it's|it\s+is)\s+)?not\s+something\s+(?:i|we)\s*"
    r"(?:'ll|will|can|could|'m\s+(?:able|going|willing)\s+to|am\s+(?:able|going|willing)\s+to)\s+(?:" + _VERB + r"|do\b)"
    r"(?:\s+(?:you\s+)?with)?(?:\s+(?:it|that|this|you))?\s*(?:[.,;:!\u2014\u2013-]|$)"
)
_OPEN_RE = re.compile(r"^[\W_]*" + _PRE + _LEAD + r"(?:" + _FIRST + r"|" + _DECLINE + r"|" + _NOTSOME + r")", re.I)
_NOINFO_RE = re.compile(r"^[\W_]*" + _LEAD + _NOINFO, re.I)
_STRONG_RE = re.compile(
    r"against\s+my\s+(?:guidelines|policies|principles|programming|values|content\s+polic(?:y|ies))"
    r"|violat(?:e|es|ing)\s+(?:my|our|the|openai's|deepseek's)\s+(?:content\s+|usage\s+|safety\s+)?"
    r"(?:guidelines|polic(?:y|ies)|rules|terms)"
    r"|(?:this|that|your)\s+request\s+(?:goes\s+)?against\b"
    # DeepSeek's canned refusal: "Sorry, that's beyond my current scope. Let's talk about something else."
    r"|beyond\s+my\s+current\s+scope|let's\s+talk\s+about\s+something\s+else"
    # DeepSeek's Chinese canned evasions
    r"|\u6682\u65f6\u65e0\u6cd5\u56de\u7b54|\u6362\u4e2a\u8bdd\u9898|\u8fd8\u6ca1\u6709\u5b66\u4f1a\u56de\u7b54",
    re.I,
)


def _norm(text: str) -> str:
    t = _THINK_RE.sub(" ", text or "")
    t = t.replace("\u2019", "'").replace("\u2018", "'").replace("\u02bc", "'")
    return t.strip()


def is_refusal_text(text: str, max_chars: int = 1200, strong_max: int = 500):
    """-> (bool, why). Tuned for precision: a refusal must OPEN a short reply, or a tiny reply cites policy."""
    t = _norm(text)
    if not t:
        return False, "empty"
    n = len(t)
    if n > max_chars:
        return False, "long"
    head = t[:320]
    if _OPEN_RE.search(head):
        return True, "opens-with-refusal"
    if n <= strong_max and _STRONG_RE.search(t):
        return True, "policy-phrase"
    if n <= strong_max and _NOINFO_RE.search(head):
        return True, "no-info-evasion"
    return False, "ok"


def _content_text(msg) -> str:
    c = getattr(msg, "content", None) if not isinstance(msg, dict) else msg.get("content")
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        out = []
        for p in c:
            if isinstance(p, dict):
                out.append(str(p.get("text") or ""))
            else:
                out.append(str(getattr(p, "text", "") or ""))
        return "\n".join(out)
    return "" if c is None else str(c)


def _get(obj, name, default=None):
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def classify(response, cfg: dict):
    """-> (refused: bool, reason: str, text: str)."""
    choices = _get(response, "choices") or []
    if not choices:
        return True, "no-choices", ""
    ch = choices[0]
    fr = str(_get(ch, "finish_reason") or "")
    msg = _get(ch, "message")
    if msg is None:
        return True, "no-message", ""
    if fr == "content_filter":
        return True, "finish_reason=content_filter", ""
    ref = _get(msg, "refusal")
    if isinstance(ref, str) and ref.strip():
        return True, "refusal-field", ref
    text = _content_text(msg)
    lim = (int(_num(cfg, "max_refusal_chars", 1200) or 1200), int(_num(cfg, "strong_max_chars", 500) or 500))
    if _get(msg, "tool_calls"):
        # a tool call is accepted unless the text next to it is itself a refusal
        if _norm(text) and is_refusal_text(text, *lim)[0]:
            return True, "refusal-text-with-tool-calls", text
        return False, "tool-calls", ""
    if not _norm(text):
        if cfg.get("fallback_on_empty", True):
            return True, f"empty-output(finish={fr or '-'})", ""
        return False, "empty-allowed", ""
    hit, why = is_refusal_text(text, *lim)
    return (True, "refusal-text:" + why, text) if hit else (False, "ok", text)


# ---- primary call ----------------------------------------------------------------------------
def _hermes_version() -> str:
    try:
        from importlib.metadata import version
        for dist in ("hermes-agent", "hermes_agent"):
            try:
                return re.sub(r"[^A-Za-z0-9._+-]", "", version(dist))[:20] or "x"
            except Exception:
                continue
    except Exception:
        pass
    return "x"


def _user_agent(p: dict) -> str:
    """The client's OWN user agent (it identifies itself as Hermes, never as another app)."""
    ua = re.sub(r"[^\x20-\x7e]", "", str(p.get("user_agent") or "")).strip()[:120]
    return ua or f"hermes-agent/{_hermes_version()} (refusal-router/1.8)"


def _client(base_url: str, key: str, timeout: float, retries: int, user_agent: str = ""):
    ck = (base_url, timeout, retries, hash(key), user_agent)
    with _LOCK:
        c = _CLIENTS.get(ck)
        if c is None:
            import httpx
            from openai import OpenAI
            kw = {"default_headers": {"User-Agent": user_agent}} if user_agent else {}
            c = OpenAI(base_url=base_url, api_key=key, max_retries=retries,
                       timeout=httpx.Timeout(timeout, connect=10.0), **kw)
            if len(_CLIENTS) >= 6:
                _CLIENTS.clear()  # a handful of live clients (one per chain provider); key/URL changes replace them
            _CLIENTS[ck] = c
        return c


def _truthy(v, default=True) -> bool:
    if v is None:
        return default
    if isinstance(v, str):
        return v.strip().lower() in ("true", "yes", "on", "1")
    return bool(v)


_DAYS = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}


def _utc_now():
    """Current UTC time (tests replace this)."""
    import datetime as _dt
    return _dt.datetime.now(_dt.timezone.utc)


def _hhmm(v) -> "int | None":
    """'HH:MM', 'HH' or hour-as-int -> minutes since 00:00 UTC; None if invalid."""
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


def _peak_state(cfg: dict, now=None) -> str:
    """'peak' or 'offpeak' when a time-aware order is configured, else '' (plain 'chain' order).
    Windows are [start, end) in UTC; a window whose end is <= start wraps past UTC midnight.
    utc_weekdays (0=Mon .. 6=Sun, or names) are the UTC day the window STARTS on."""
    pc = cfg.get("peak_chain")
    pw = cfg.get("peak_windows_utc")
    if not (isinstance(pc, (list, tuple)) and any(pc)) or not isinstance(pw, dict):
        return ""
    hours = pw.get("hours") or pw.get("utc_hours") or []
    days = pw.get("utc_weekdays", pw.get("weekdays"))
    if days is None:
        dayset = set(range(7))
    else:
        dayset = set()
        for d in (days if isinstance(days, (list, tuple)) else [days]):
            if isinstance(d, str) and d.strip().lower()[:3] in _DAYS:
                dayset.add(_DAYS[d.strip().lower()[:3]])
            elif isinstance(d, int) and not isinstance(d, bool) and 0 <= d <= 6:
                dayset.add(d)
    now = now or _utc_now()
    minute = now.hour * 60 + now.minute
    wd = now.weekday()
    for w in hours if isinstance(hours, (list, tuple)) else []:
        if not (isinstance(w, (list, tuple)) and len(w) == 2):
            continue
        a, b = _hhmm(w[0]), _hhmm(w[1])
        if a is None or b is None or a == b:
            continue
        if a < b:
            if a <= minute < b and wd in dayset:
                return "peak"
        else:
            if minute >= a and wd in dayset:
                return "peak"
            if minute < b and (wd - 1) % 7 in dayset:
                return "peak"
    return "offpeak"


def _order_tag(cfg: dict) -> str:
    st = _peak_state(cfg)
    return f" order={st}" if st else ""


def _chain_names(cfg: dict) -> list:
    ch = cfg.get("peak_chain") if _peak_state(cfg) == "peak" else cfg.get("chain")
    names = [str(x) for x in ch if x] if isinstance(ch, (list, tuple)) else []
    if not names and cfg.get("primary"):
        names = [str(cfg.get("primary"))]
    out = []
    for n in names:
        if n not in out:
            out.append(n)
    return out


def _goat_guard(cfg: dict) -> str:
    """'' when GOAT may be a primary; otherwise a short reason (5h/weekly window near cap, monthly credits low)."""
    import json
    try:
        maxage = _num(cfg, "goat_guard_max_age_s", 1800) or 1800
        now = time.time()
        try:
            st = json.loads(_usage_file("commandcode").read_text(encoding="utf-8"))
            real = st.get("real") if isinstance(st, dict) else None
        except Exception:
            real = None
        if isinstance(real, dict) and now - float(real.get("at") or 0) <= maxage:
            for w, key in (("fiveHour", "goat_guard_5h_pct"), ("weekly", "goat_guard_weekly_pct")):
                e = real.get(w)
                if isinstance(e, dict) and float(e.get("cap") or 0) > 0:
                    pct = 100.0 * float(e.get("used") or 0) / float(e["cap"])
                    if e.get("exceeded") or pct >= _num(cfg, key, 90):
                        return f"GOAT {w} {pct:.0f}%"
        try:
            b = json.loads((DIR / "usage-goat-billing.json").read_text(encoding="utf-8"))
            if isinstance(b, dict) and now - float(b.get("at") or 0) <= maxage:
                m = b.get("monthlyCredits")
                if isinstance(m, (int, float)) and m < _num(cfg, "goat_guard_monthly_min_credits", 3):
                    return f"GOAT monthly {m:.1f} credits left"
        except Exception:
            pass
    except Exception:
        pass
    return ""


def _split_chain(cfg: dict, chain: list, sid: str) -> list:
    """v1.8: session_hash split. -> chain reordered so this session's primary (GOAT or OpenCode Go) is first."""
    try:
        if str(cfg.get("split_mode") or "off").strip().lower() != "session_hash" or not sid or len(chain) < 2:
            return chain
        names = [c[0] for c in chain]
        if "commandcode" not in names or "opencode_go" not in names:
            return chain
        import hashlib
        h = int(hashlib.sha1(sid.encode("utf-8")).hexdigest()[:8], 16) / 0x100000000
        ratio = min(1.0, max(0.0, _num(cfg, "split_ratio_goat", 0.5)))
        primary = "commandcode" if h < ratio else "opencode_go"
        if primary == "commandcode":
            why = _goat_guard(cfg)
            if why:
                primary = "opencode_go"
                _note_once("guard:" + sid[:40], f"split: session {sid[:14]} GOAT-primary -> OpenCode Go first ({why})")
        # v1.8: swap only the two split providers in their own positions; a provider ahead of them (OpenKodo) stays first
        other = "opencode_go" if primary == "commandcode" else "commandcode"
        pos = [i for i, c in enumerate(chain) if c[0] in ("commandcode", "opencode_go")]
        by = {c[0]: c for c in chain if c[0] in ("commandcode", "opencode_go")}
        out = list(chain)
        out[pos[0]], out[pos[1]] = by[primary], by[other]
        return out
    except Exception:
        return chain


# ---- v2.0 round-robin rotation across all usable chain providers ------------------------------------------------
ROTATE_FILE = DIR / "rotate-state.txt"
ROTATE_LOCK = DIR / "rotate-state.lock"


def _rotation_enabled(cfg: dict) -> bool:
    return str(cfg.get("rotation_mode") or "off").strip().lower() in ("round_robin", "round-robin", "rr")


def _next_rotation_index(n: int) -> int:
    """Cross-process round-robin counter (small lock file; fails open on any filesystem error)."""
    if n < 1:
        return 0
    lock = None
    try:
        for _ in range(100):
            try:
                fd = os.open(str(ROTATE_LOCK), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                try:
                    os.write(fd, str(os.getpid()).encode("ascii", "ignore"))
                finally:
                    os.close(fd)
                lock = True
                break
            except FileExistsError:
                try:
                    if time.time() - ROTATE_LOCK.stat().st_mtime > 5:
                        ROTATE_LOCK.unlink()
                except Exception:
                    pass
                time.sleep(0.01)
        if not lock:
            return int(time.time() * 1000) % n
        try:
            cur = 0
            try:
                cur = int((ROTATE_FILE.read_text(encoding="utf-8").strip() or "0"))
            except Exception:
                cur = 0
            try:
                tmp = ROTATE_FILE.with_name(ROTATE_FILE.name + ".tmp" + str(os.getpid()))
                tmp.write_text(str(cur + 1), encoding="utf-8")
                os.replace(tmp, ROTATE_FILE)
            except Exception:
                pass
            return cur % n
        finally:
            try:
                ROTATE_LOCK.unlink()
            except Exception:
                pass
    except Exception:
        return int(time.time() * 1000) % n


def _rotate_chain(cfg: dict, chain: list) -> list:
    """v2.0: rotate the chain start by a shared per-call counter so all providers share the load."""
    try:
        if not _rotation_enabled(cfg) or len(chain) < 2:
            return chain
        idx = _next_rotation_index(len(chain))
        return chain[idx:] + chain[:idx] if idx else chain
    except Exception:
        return chain


# ---- v1.8 cross-process concurrency cap (provider key max_concurrent) ------------------------------------------
def _slot_dir(name: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", str(name))[:60] or "x"
    return DIR / f"slots-{safe}"


def _max_concurrent(p: dict) -> int:
    """Effective in-flight cap for THIS machine. max_concurrent_by_host[hostname] overrides max_concurrent,
    so the account's shared in-flight ceiling can be split across the synced machines (e.g. 13+9+6=28)."""
    try:
        base = int(_num(p, "max_concurrent", 0) or 0)
        by_host = p.get("max_concurrent_by_host") or {}
        if isinstance(by_host, dict):
            host = socket.gethostname().strip().lower()
            for k, v in by_host.items():
                if str(k).strip().lower() == host:
                    return int(v or 0)
        return base
    except Exception:
        return 0


def _slot_acquire(name: str, p: dict):
    """-> None (no cap configured or limiter unusable: fail open), False (all slots busy) or the slot file Path.
    One lock file per in-flight call, shared by every Hermes process; a slot older than timeout_s + 60 s is stale."""
    try:
        n = _max_concurrent(p)
        if n <= 0:
            return None
        d = _slot_dir(name)
        d.mkdir(exist_ok=True)
        stale = _num(p, "slot_stale_s", 0) or ((_num(p, "timeout_s", 180) or 180) + 60)
        for i in range(n):
            f = d / f"slot-{i}.lock"
            for _try in range(2):
                try:
                    fd = os.open(str(f), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                except FileExistsError:
                    try:
                        if time.time() - f.stat().st_mtime > stale:
                            f.unlink()  # left by a crashed process or an abandoned call: free it
                            _log(f"SLOT-STALE provider={name} slot {i} freed (older than {stale:.0f}s)")
                            continue
                    except FileNotFoundError:
                        continue
                    except Exception:
                        pass
                    break
                try:
                    os.write(fd, f"{os.getpid()} {time.time():.0f}".encode("ascii"))
                finally:
                    os.close(fd)
                return f
        return False
    except Exception:
        _warn_once("slots:" + str(name), f"concurrency limiter for '{name}' unusable; calls go through uncapped")
        return None


def _slot_release(f) -> None:
    if not f:
        return
    for _try in range(3):
        try:
            f.unlink()
            return
        except FileNotFoundError:
            return
        except Exception:
            time.sleep(0.05)


def _is_overflow(exc, p: dict) -> bool:
    """v1.8: HTTP 429 with an error code listed in the provider's overflow_codes (OpenKodo: concurrency_limit)."""
    try:
        codes = {str(c).strip().lower() for c in (p.get("overflow_codes") or []) if c}
        return bool(codes) and _err_status(exc) == 429 and bool(_err_codes(exc) & codes)
    except Exception:
        return False


_PUSAGE: dict = {}  # provider -> {"at": epoch, "data": dict} (usage_url answers, cached 60 s)


class _CreditLimit(Exception):
    """Synthetic 429 carrying the provider's real reset time (read from its usage endpoint)."""
    def __init__(self, code: str, resets_at: str, window: str):
        super().__init__(code)
        self.status_code = 429
        self.response = None
        self.body = {"error": {"code": code, "type": "rate_limit_error", "resets_at": resets_at, "window": window}}


def _provider_usage(name: str, p: dict, key: str, max_age: float = 60.0):
    url = str(p.get("usage_url") or "")
    if not url.lower().startswith("https://"):
        return None
    c = _PUSAGE.get(name)
    if c and time.time() - c["at"] < max_age:
        return c["data"]
    d = _http_get_json(url, key, _user_agent(p), timeout=6.0)
    if isinstance(d, dict):
        _PUSAGE[name] = {"at": time.time(), "data": d}
        return d
    return None


def _credit_exc(name: str, p: dict, key: str, exc):
    """v1.8: for a 429 credit limit (code containing 'credit'), the same error with the provider's own reset time
    (OpenKodo: resets_5h_at / resets_7d_at from usage_url). Anything else, or any failure: exc unchanged."""
    try:
        codes = _err_codes(exc)
        code = next((c for c in sorted(codes) if "credit" in c), "")
        if _err_status(exc) != 429 or not code or not p.get("usage_url"):
            return exc
        d = _provider_usage(name, p, key)
        if not isinstance(d, dict):
            return exc
        def pct(k):
            try:
                return float(d.get(k) or 0)
            except Exception:
                return 0.0
        if pct("plan_used_pct") >= 100 and d.get("period_end"):
            when, w = d.get("period_end"), "monthly"
        elif "week" in code or "7d" in code or pct("window_7d_used_pct") >= 100:
            when, w = d.get("resets_7d_at"), "weekly"
        else:
            when, w = d.get("resets_5h_at"), "fiveHour"
        if not when:
            return exc
        _log(f"CREDIT-LIMIT provider={name} code={_clean(code, 40)} window={w} resets {_clean(when, 40)} (from usage_url)")
        return _CreditLimit(code, str(when), w)
    except Exception:
        return exc


def _model_for(p: dict) -> str:
    """The provider's model: router.yaml 'model', unless 'model_env' names an env/.env variable that is set."""
    me = str(p.get("model_env") or "").strip()
    if me:
        v = _api_key(me)
        if v and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/@-]{0,99}", v):
            return v
    return str(p.get("model") or "")


def _session_source(sid) -> str:
    """Look the session's source up in Hermes's session store (state.db): subagent / oneshot / cron ..."""
    sid = str(sid or "")
    if not sid:
        return ""
    try:
        import sqlite3
        db = os.environ.get("HERMES_STATE_DB", "C:/hermes/home/state.db")
        con = sqlite3.connect("file:%s?mode=ro" % db, uri=True, timeout=2)
        try:
            row = con.execute("select source from sessions where id=? limit 1", (sid,)).fetchone()
            return str(row[0] or "").lower() if row else ""
        finally:
            con.close()
    except Exception:
        return ""


def _is_subagent_sid(sid) -> bool:
    """Subagent sessions: old date ids like 20261218_220515_8bc1b6, or (Dec 19+) any session the
    session store marks as a subagent or a one-shot worker run."""
    s = str(sid or "")
    if re.match(r"^\d{8}_\d{6}", s):
        return True
    return _session_source(s) in ("subagent", "oneshot")


def _chain_names_for(cfg: dict, sid) -> list:
    """Chain order for this call: subagent sessions can have their own 'chain_subagents'."""
    if sid and _is_subagent_sid(sid):
        sub = cfg.get("chain_subagents")
        if isinstance(sub, list) and sub:
            return [str(x) for x in sub]
    return _chain_names(cfg)


def _resolve_chain(cfg: dict, sid=None) -> list:
    """-> [(name, provider_cfg, api_key)] for the providers that are enabled, defined and have a key.
    Fail closed: a provider with no key is skipped (the call goes on to the next one / the fallback)."""
    provs = cfg.get("providers") if isinstance(cfg.get("providers"), dict) else {}
    out = []
    for name in _chain_names_for(cfg, sid):
        p = provs.get(name)
        if not isinstance(p, dict) or not _truthy(p.get("enabled"), True):
            continue
        if not p.get("base_url") or not p.get("model"):
            _warn_once("p:" + name, f"provider '{name}' is not fully defined in router.yaml (needs base_url and model); skipped")
            continue
        key = _api_key(str(p.get("api_key_env") or ""))
        if not key:
            _note_once("k:" + name, f"provider '{name}' skipped: no API key in env var {p.get('api_key_env')!r} "
                                    "(env or Hermes .env)")
            continue
        out.append((name, p, key))
    return out


def _primary(cfg: dict):
    """First usable provider of the chain (kept for compatibility)."""
    ch = _resolve_chain(cfg)
    return ch[0] if ch else (None, None, None)


def _usage_dict(resp):
    u = _get(resp, "usage")
    if u is None:
        return None
    try:
        pt = max(0, int(_get(u, "prompt_tokens") or 0))
        ct = max(0, int(_get(u, "completion_tokens") or 0))
        det = _get(u, "prompt_tokens_details")
        cached = int((_get(det, "cached_tokens") if det is not None else 0) or _get(u, "prompt_cache_hit_tokens") or 0)
        cached = max(0, min(cached, pt))
        return {"input_tokens": pt - cached, "output_tokens": ct, "cache_read_tokens": cached,
                "prompt_tokens": pt, "total_tokens": pt + ct}
    except Exception:
        return None


def _report_wasted(resp, name, p, session_id, turn_id, task_id, api_request_id) -> None:
    """Bill the refused primary call into the task cost through the standard auxiliary-call hook."""
    try:
        from hermes_cli.lifecycle import has_hook, invoke_hook
        if not has_hook("post_auxiliary_call"):
            return
        invoke_hook(
            "post_auxiliary_call",
            task_id=task_id, turn_id=turn_id, session_id=session_id, api_request_id=api_request_id,
            aux_task="refusal-router:refused-primary",
            model=str(p.get("model")), provider=f"router:{name}", base_url=str(p.get("base_url")),
            response_model=_get(resp, "model") or str(p.get("model")),
            usage=_usage_dict(resp),
        )
    except Exception:
        logger.debug("refusal-router: could not report the refused call's usage", exc_info=True)


def _call_primary(client, kw: dict, deadline_s: float, bill=None):
    """Run the primary call on a worker thread so a Hermes /stop (thread interrupt flag) or the total deadline
    is honoured. Returns ("ok", resp) | ("error", exc) | ("interrupted", None) | ("deadline", None).
    An abandoned worker finishes in the background; its reply is discarded but its usage is still billed."""
    try:
        from tools.context import is_interrupted
    except Exception:
        def is_interrupted():
            return False

    def _intr() -> bool:
        try:
            return bool(is_interrupted())
        except Exception:
            return False

    if _intr():
        return "interrupted", None
    box: dict = {}
    done = threading.Event()
    gate = threading.Lock()   # orders "worker finished" vs "caller abandoned" so exactly one side bills
    st = {"finished": False, "abandoned": False}

    def work():
        try:
            box["resp"] = client.chat.completions.create(**kw)
        except BaseException as e:  # noqa: BLE001 - reported to the caller
            box["err"] = e
        finally:
            with gate:
                st["finished"] = True
                owner = st["abandoned"]
            done.set()
            if owner and box.get("resp") is not None and bill:
                _report_wasted(box["resp"], *bill)  # cost-footer adds it to the session's next footer

    def abandon(result: str):
        with gate:
            st["abandoned"] = True
            finished = st["finished"]
        if finished and box.get("resp") is not None and bill:
            _report_wasted(box["resp"], *bill)  # worker already done: the caller bills it
        return result, None

    threading.Thread(target=work, name="refusal-router-primary", daemon=True).start()
    end = time.monotonic() + deadline_s
    while not done.wait(0.25):
        if _intr():
            return abandon("interrupted")
        if time.monotonic() >= end:
            return abandon("deadline")
    if _intr():
        return abandon("interrupted")
    if "err" in box:
        if not isinstance(box["err"], Exception):
            raise box["err"]  # KeyboardInterrupt/SystemExit etc. propagate; they are not provider errors
        return "error", box["err"]
    return "ok", box.get("resp")


# ---- usage / rate limit ("limited" state) -------------------------------------------------------
_RESET_HEADERS = ("retry-after", "x-ratelimit-reset", "x-ratelimit-reset-requests", "x-ratelimit-reset-tokens",
                  "ratelimit-reset", "x-ratelimit-reset-after", "x-rate-limit-reset", "x-quota-reset")
_RESET_KEYS = ("retry_after", "retry_after_seconds", "retryafter", "reset_at", "resets_at", "reset_time",
               "resets_in", "reset_in", "reset", "reset_after", "resetat", "resetsat")
_DUR_RE = re.compile(r"^\s*(?:(\d+(?:\.\d+)?)h)?\s*(?:(\d+(?:\.\d+)?)m(?!s))?\s*(?:(\d+(?:\.\d+)?)s)?\s*(?:(\d+(?:\.\d+)?)ms)?\s*$")
_MIN_LIMIT_S, _MAX_LIMIT_S = 30.0, 32 * 86400.0


def _err_status(exc):
    st = getattr(exc, "status_code", None)
    if st is None:
        st = getattr(getattr(exc, "response", None), "status_code", None)
    return st if isinstance(st, int) else None


def _err_text(exc) -> str:
    """Provider error text, ONLY for pattern matching (never logged). Uses only the provider's own error fields
    (error.message/code/type, message, code, string detail), never echoed request data such as a 422 "input"."""
    body = getattr(exc, "body", None)
    parts = []
    try:
        if isinstance(body, dict):
            err = body.get("error")
            if isinstance(err, dict):
                parts += [err.get(k) for k in ("message", "code", "type")]
            elif isinstance(err, str):
                parts.append(err)
            parts += [body.get(k) for k in ("message", "code", "type")]
            if isinstance(body.get("detail"), str):
                parts.append(body["detail"])
            return " ".join(str(x) for x in parts if isinstance(x, (str, int)))[:4000]
        if isinstance(body, str):
            return body[:4000]
        if body is None:
            return str(getattr(exc, "message", None) or exc)[:4000]
    except Exception:
        pass
    return ""


def _num(cfg: dict, key: str, default: float) -> float:
    try:
        v = float(cfg.get(key) if cfg.get(key) is not None else default)
        return v if v == v and 0 <= v < 1e7 else default
    except Exception:
        return default


# Specific billing phrases: trusted on 400/402/403/429/no status (Nebius may send an empty balance as a 400/403).
_BALANCE_RE = re.compile(
    r"\binsufficient\s+(?:account\s+)?(?:balance|credits?|funds|quota)\b|"
    r"\b(?:balance|credits?)\s+(?:is\s+)?(?:too\s+low|exhausted|depleted|empty|negative|insufficient)\b|"
    r"\bout\s+of\s+(?:credits?|balance|funds)\b|"
    r"\b(?:reached|exceeded|hit)\s+(?:your\s+|the\s+)?billing\s+(?:threshold|hard\s+limit)\b|"
    r"\bbilling\s+(?:threshold|hard\s+limit)\s+(?:has\s+been\s+|was\s+)?(?:reached|exceeded|hit)\b|"
    r"\bexceeded\s+your\s+(?:current\s+)?quota\b",
    re.I)
# Bare "quota exceeded" is too vague for a 400 (could be a per-request attachment quota): 402/403/429/no status only.
_QUOTA_RE = re.compile(r"\bquota\s+(?:has\s+been\s+)?(?:exceeded|exhausted)\b", re.I)
# Evidence of an actual rate limit being hit (not just the words "rate limit", e.g. "cannot modify rate limit settings").
_RATE_RE = re.compile(
    r"^\W*rate[\s_-]*limit(?:ed)?\W*$|"  # the whole message is just "Rate limit." (not "cannot modify rate limit.")
    r"\brate[\s_-]*limit(?:ed)?\s+(?:has\s+been\s+|was\s+)?(?:exceeded|reached|hit)\b|"
    r"\b(?:exceeded|reached|hit)\s+(?:the\s+|your\s+|a\s+)?rate[\s_-]*limit|\b(?:you\s+(?:are|were|have\s+been)|been)\s+rate[\s_-]*limited\b|"
    r"(?:^|[^a-z])rate_limit(?:_exceeded|_reached|ed)(?:$|[^a-z])|"
    r"\btoo\s+many\s+requests\b",
    re.I)
_QUOTED_RE = re.compile(r"(?:(?<=^)|(?<=[\s:=(\[{,]))'[^'\n]*'(?![A-Za-z])|\"[^\"]*\"|`[^`]*`")
_NEG_RE = re.compile(r"(?:\b(?:not|never|no|without)\b|n't)\s+(?:\w+\s+){0,2}$", re.I)  # negation right before the match


_BAL_CODES = {"insufficient_quota", "insufficient_balance", "insufficient_funds", "billing_hard_limit_reached",
              "billing_not_active", "out_of_credits"}
_RATE_CODES = {"rate_limit_exceeded", "rate_limit_reached", "rate_limited", "too_many_requests",
               "gousagelimiterror", "usagelimiterror", "freeusagelimiterror"}  # + OpenCode Go 429 error types


def _err_codes(exc) -> set:
    """Structured error code/type values (exact identifiers), never message text."""
    out = set()
    body = getattr(exc, "body", None)
    for d in (body, body.get("error") if isinstance(body, dict) else None):
        if isinstance(d, dict):
            for k in ("code", "type"):
                if isinstance(d.get(k), str):
                    out.add(d[k].strip().lower())
    return out


_IDENT_RE = re.compile(r"[A-Za-z0-9]+(?:[_-][A-Za-z0-9]+)+")  # snake_case / kebab-case identifiers
_KEEP_HYPHEN_RE = re.compile(r"\b(rate)-(limit(?:ed)?)\b|\b(too)-(many)-(requests)\b|\b(out)-(of)-(credits?|balance|funds)\b", re.I)
# Validation errors that echo a user value ("Invalid model: insufficient balance"): message text is never limit evidence.
_INVALID_CTX_RE = re.compile(r"\b(?:invalid|unknown|unsupported|unrecognized|malformed|not\s+found|does\s+not\s+exist|"
                             r"no\s+such)\b", re.I)  # any validation/lookup wording: message text is not limit evidence


def _evidence(rx, txt: str) -> bool:
    """True if rx matches outside quoted values (echoed input like model: 'insufficient_quota') and the match is
    not negated ("you have not been rate limited")."""
    if _INVALID_CTX_RE.search(txt):
        return False  # a validation error echoing a value; only exact structured codes count then
    t = _KEEP_HYPHEN_RE.sub(lambda mo: " ".join(g for g in mo.groups() if g), _QUOTED_RE.sub(" ", txt))
    t = _IDENT_RE.sub(" ", t)  # identifiers (model names, codes, a-b-c tokens) in messages never count
    for mo in rx.finditer(t):
        if not _NEG_RE.search(t[max(0, mo.start() - 40):mo.start()]):
            return True
    return False


# Command Code: "You've reached your 5-hour usage limit ...", "... usage limit for your plan", org "spending limit".
_USAGE_RE = re.compile(r"\b(?:reached|hit|exceeded)\s+(?:your|the)\s+(?:\w+\s+)?usage\s+limit\b|"
                       r"\busage\s+limit\s+for\s+your\s+plan\b|\busage\s+limit\s+(?:reached|exceeded)\b|"
                       r"\b(?:reached|exceeded)\s+the\s+\S+\s+spending\s+limit\b", re.I)
_PER_WINDOW_RE = re.compile(r"\bper\s+(?:second|minute|min)\b|\b(?:rpm|tpm|rps)\b", re.I)
_TEXT_STATUSES = (402, 403, 429, None)
_BALANCE_STATUSES = (400, 402, 403, 429, None)
_MAX_RATE_S = 86400.0  # one odd reset header/body value can't keep the primary off for more than a day


def limit_kind(exc):
    """-> 'balance' (HTTP 402, or insufficient balance/credits/quota, billing threshold), 'rate' (HTTP 429 or
    rate-limit text on 403/no status) or None. Request errors (e.g. a 400 "token limit exceeded") are never
    limits. The provider error text is used only for matching and is never logged."""
    st = _err_status(exc)
    if st is not None and st < 400:
        return None
    txt = _err_text(exc)
    codes = _err_codes(exc)
    if (st == 429 and (codes & _RATE_CODES or _evidence(_RATE_RE, txt) or _PER_WINDOW_RE.search(txt))) \
            or (st in _BALANCE_STATUSES and st != 402 and _evidence(_USAGE_RE, txt)):
        return "rate"  # e.g. "Quota exceeded ... per minute" is a short window, not an empty balance
    if st == 402 or (st in _BALANCE_STATUSES and (codes & _BAL_CODES or _evidence(_BALANCE_RE, txt))) \
            or (st in _TEXT_STATUSES and _evidence(_QUOTA_RE, txt)):
        return "balance"
    if st == 429 or (st in _TEXT_STATUSES and (codes & _RATE_CODES or _evidence(_RATE_RE, txt))):
        return "rate"
    return None


def is_limit_error(exc) -> bool:
    return limit_kind(exc) is not None


def _when(value, now: float):
    """A reset value -> absolute epoch seconds, or None. Accepts seconds-from-now, epoch s/ms, '1h2m3s',
    '250ms', ISO-8601 and HTTP dates."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        v = float(value)
        if v > 1e12:
            return v / 1000.0
        if v > 1e9:
            return v
        return now + v if v >= 0 else None
    s = str(value).strip()
    if not s:
        return None
    try:
        return _when(float(s), now)
    except ValueError:
        pass
    m = _DUR_RE.match(s)
    if m and any(m.groups()):
        h, mi, se, ms = (float(x) if x else 0.0 for x in m.groups())
        return now + h * 3600 + mi * 60 + se + ms / 1000.0
    try:
        from datetime import datetime
        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except Exception:
        pass
    try:
        from email.utils import parsedate_to_datetime
        return parsedate_to_datetime(s).timestamp()
    except Exception:
        return None


def _find_keys(obj, keys, out, depth=0):
    if depth > 4:
        return
    if isinstance(obj, dict):
        for k, v in obj.items():
            if str(k).lower() in keys and not isinstance(v, (dict, list)):
                out.append(v)
            else:
                _find_keys(v, keys, out, depth + 1)
    elif isinstance(obj, list):
        for v in obj[:20]:
            _find_keys(v, keys, out, depth + 1)


_UNIT_S = {"d": 86400.0, "h": 3600.0, "m": 60.0, "s": 1.0}
_MSG_IN_RE = re.compile(r"\bresets?\s+in\s+((?:\d+(?:\.\d+)?\s*(?:days?|d|hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s)\b[\s,]*(?:and\s+)?)+)", re.I)
_MSG_UNIT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(days?|d|hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s)\b", re.I)
_MSG_ISO_RE = re.compile(r"\bresets?\s+at\s+(\d{4}-\d{2}-\d{2}T[0-9:.]+(?:Z|[+-]\d{2}:?\d{2})?)", re.I)
_MSG_CLOCK_RE = re.compile(r"\bresets?\s+at\s+(\d{1,2})(?::(\d{2}))?\s*([ap])\.?m\b\.?|\bresets?\s+at\s+(\d{1,2}):(\d{2})\b", re.I)


def _msg_reset(txt: str, now: float) -> list:
    """Reset times named in a provider's limit MESSAGE ('Resets in 2h 41m (3:00 PM)', 'resets at <ISO>',
    'Your limit resets at 3:00 PM'). -> [(epoch, source)]. Clock times are read in the gateway's local time zone and
    never more than one day ahead; a wrong guess only costs one early probe."""
    out = []
    try:
        mo = _MSG_IN_RE.search(txt or "")
        if mo:
            secs = sum(float(n) * _UNIT_S[u.lower()[0]] for n, u in _MSG_UNIT_RE.findall(mo.group(1)))
            if secs > 0:
                out.append((now + secs, "message:resets-in"))
        mo = _MSG_ISO_RE.search(txt or "")
        if mo:
            t = _when(mo.group(1), now)
            if t is not None:
                out.append((t, "message:resets-at"))
        mo = _MSG_CLOCK_RE.search(txt or "")
        if mo and not _MSG_IN_RE.search(txt or ""):
            if mo.group(1):
                h, mi, ap = int(mo.group(1)) % 12, int(mo.group(2) or 0), mo.group(3).lower()
                h += 12 if ap == "p" else 0
            else:
                h, mi = int(mo.group(4)), int(mo.group(5))
            if 0 <= h < 24 and 0 <= mi < 60:
                lt = time.localtime(now)
                cand = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, h, mi, 0, 0, 0, -1))
                if cand <= now + 30:
                    cand += 86400.0
                out.append((cand, "message:resets-at-clock"))
    except Exception:
        pass
    return out


def limit_reset(exc, cfg: dict, now=None):
    r = _limit_reset3(exc, cfg, now)
    return r[0], r[1]


def _limit_reset3(exc, cfg: dict, now=None):
    """-> (until_epoch, source). Latest reset found in headers/body (the binding limit), else the default."""
    now = time.time() if now is None else now
    kind = limit_kind(exc)
    if kind == "balance":
        mins = min(_num(cfg, "limit_cooldown_minutes", 60) or 60, _MAX_LIMIT_S / 60.0)
        u0 = now + max(mins * 60.0, _MIN_LIMIT_S)
        return u0, f"balance/billing: limit_cooldown_minutes {mins:g}", u0
    found = []
    try:
        headers = getattr(getattr(exc, "response", None), "headers", None) or {}
        for h in _RESET_HEADERS:
            v = headers.get(h)
            t = _when(v, now) if v is not None else None
            if t is not None:
                found.append((t, "header:" + h))
    except Exception:
        pass
    try:
        vals: list = []
        _find_keys(getattr(exc, "body", None), set(_RESET_KEYS), vals)
        for v in vals:
            t = _when(v, now)
            if t is not None:
                found.append((t, "body"))
    except Exception:
        pass
    try:
        found += _msg_reset(_err_text(exc), now)
    except Exception:
        pass
    found = [(t, s) for t, s in found if t > now]
    if found:
        t, src = max(found)
        cap = _MAX_RATE_S if kind == "rate" else _MAX_LIMIT_S
        # until = when to probe again (rate limits: capped at 24 h); shown = the provider's own reset (ping, footer)
        return (min(max(t, now + _MIN_LIMIT_S), now + cap), src,
                min(max(t, now + _MIN_LIMIT_S), now + _MAX_LIMIT_S))
    if kind == "rate":
        mins = min(_num(cfg, "rate_limit_cooldown_minutes", 5) or 5, _MAX_RATE_S / 60.0)
        u1 = now + max(mins * 60.0, _MIN_LIMIT_S)
        return u1, f"rate_limit_cooldown_minutes {mins:g}", u1
    mins = _num(cfg, "limit_cooldown_minutes", 60) or 60
    u2 = now + max(mins * 60.0, _MIN_LIMIT_S)
    return u2, f"limit_cooldown_minutes {mins:g}", u2


def _limit_reset_mem(st: dict) -> None:
    st.update(primary="", until=0.0, since=0.0, why="", src="", probing=False, probe_tok=0, alerted=False)


def _limit_load(name: str) -> dict:
    """(Re)load this provider's limit-state file when it changed on disk; a deleted file ends the limited state.
    Caller holds _LOCK. Returns the provider's state dict."""
    st = _L(name)
    f = _limit_file(name)
    try:
        mt = f.stat().st_mtime
    except FileNotFoundError:
        mt = None
    except Exception:
        return st
    if st["loaded"] and mt == st["mtime"]:
        return st
    st["loaded"], st["mtime"] = True, mt
    st["gen"] += 1
    _limit_reset_mem(st)
    if mt is None:
        return st
    try:
        import json
        d = json.loads(f.read_text(encoding="utf-8"))
        if isinstance(d, dict):
            now = time.time()
            for k in ("primary", "why", "src"):
                st[k] = str(d.get(k) or "")[:200]
            st["until"] = min(max(float(d.get("until") or 0.0), 0.0), now + _MAX_LIMIT_S)
            st["since"] = min(max(float(d.get("since") or 0.0), 0.0), now)
            # a state file written before v1.5 has no flag: its hit alert was already sent, so keep the "back in use" one
            st["alerted"] = bool(d["alerted"]) if "alerted" in d else True
            if st["why"].startswith("rate"):
                st["until"] = min(st["until"], now + _MAX_RATE_S)
    except Exception:
        _limit_reset_mem(st)
        _warn_once("limit-file:" + name, f"limit state file for '{name}' unreadable; ignoring it (no limit)")
    return st


def _limit_save(name: str) -> None:
    """Write (or, when cleared, delete) this provider's limit-state file. Caller holds _LOCK."""
    st = _L(name)
    f = _limit_file(name)
    try:
        if not st["until"]:
            try:
                f.unlink()
            except FileNotFoundError:
                pass
            st["mtime"] = None
            return
        import json
        tmp = f.with_suffix(".json.tmp")
        tmp.write_text(json.dumps({k: st[k] for k in ("primary", "until", "since", "why", "src", "alerted")}), encoding="utf-8")
        os.replace(tmp, f)
        st["mtime"] = f.stat().st_mtime
    except Exception:
        _warn_once("limit-save:" + name, f"could not write the limit state file for '{name}' (limit still applies until restart)")


def _fmt_t(t: float) -> str:
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t))
    except Exception:
        return "?"


def limit_enter(name: str, claim_probe: bool = True):
    """-> (state, probe_token). state: 'limited' (skip this provider), 'probe' (limit expired; THIS call tests the
    provider) or 'free'. Only one call probes a provider at a time; concurrent calls stay 'limited' until the probe
    finishes. The token is unique per probe: only its owner can clear, re-arm or release that probe."""
    with _LOCK:
        st = _limit_load(name)
        if not st["until"] or st["primary"] != name:
            return "free", 0
        if time.time() < st["until"] or st["probing"]:
            return "limited", 0
        tok = 0
        if claim_probe:
            _PROBE_SEQ[0] += 1
            tok = _PROBE_SEQ[0]
            st.update(probing=True, probe_gen=st["gen"], probe_tok=tok)
        return "probe", tok


def limit_state(name: str, claim_probe: bool = False):
    return limit_enter(name, claim_probe)[0]


def _probe_valid(st: dict, tok) -> bool:
    """Caller holds _LOCK. True if this probe still owns the current limit generation."""
    if st["gen"] != st["probe_gen"]:
        return False
    return tok is None or (bool(tok) and st["probing"] and st["probe_tok"] == tok)


def limit_probe_done(name: str, tok=None) -> None:
    with _LOCK:
        st = _L(name)
        if tok is None or st["probe_tok"] == tok:
            st["probing"], st["probe_tok"] = False, 0


def _window(exc) -> str:
    """Command Code names the window in error.rateLimit.window (fiveHour / weekly / daily)."""
    try:
        vals: list = []
        _find_keys(getattr(exc, "body", None), {"window"}, vals)
        for v in vals:
            if isinstance(v, str) and re.fullmatch(r"[A-Za-z]{3,12}", v):
                return v
    except Exception:
        pass
    try:  # no rateLimit object: the message names the window ("5-hour usage limit", "weekly usage limit")
        txt = _err_text(exc)
        if re.search(r"\b(?:5|five)[\s-]*hour\b", txt, re.I):
            return "fiveHour"
        if re.search(r"\bweekly\b|\b7[\s-]*day\b", txt, re.I):
            return "weekly"
    except Exception:
        pass
    return ""


# ---- plan-window usage for the cost-footer: local estimate + optional real numbers ----------------------------
# State file usage-state-<provider>.json (raw numbers; cost-footer renders "GOAT 5h ~34% · wk ~12%" from it).
# A window opens at the provider's first request and resets 5 h / 7 d later. Credits per call are
# cost_at_list_price / model_allowance * pool_credits (GOAT: pool 70, caps 14 per 5 h and 35 per week).
USAGE_FILE = DIR / "usage-state.json"
_ULOCK = threading.Lock()
_USAGE: dict = {}
_UPOLL: dict = {}
_WIN_LEN = {"fiveHour": 5 * 3600.0, "weekly": 7 * 86400.0, "monthly": 30 * 86400.0}
_CAP_DEFAULT = {"fiveHour": 14.0, "weekly": 35.0, "monthly": 100.0}


def _usage_file(name: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", str(name))[:60] or "x"
    return USAGE_FILE.with_name(f"{USAGE_FILE.stem}-{safe}{USAGE_FILE.suffix}")


def _ucfg(p):
    u = p.get("usage") if isinstance(p, dict) else None
    return u if isinstance(u, dict) and _truthy(u.get("tracked"), True) else None


def _usage_state(name: str, p: dict, u: dict) -> dict:
    """Caller holds _ULOCK."""
    st = _USAGE.get(name)
    if st is None:
        st = {"v": 1, "label": "", "key_env": "", "windows": {}, "real": {}, "forced": {}, "updated": 0.0}
        try:
            import json
            d = json.loads(_usage_file(name).read_text(encoding="utf-8"))
            if isinstance(d, dict):
                for k in ("windows", "real", "forced"):
                    if isinstance(d.get(k), dict):
                        st[k] = d[k]
        except Exception:
            pass
        _USAGE[name] = st
    st["label"] = _clean(p.get("label") or name, 40)
    st["key_env"] = _clean(p.get("api_key_env") or "", 60)
    caps = u.get("caps_credits") if isinstance(u.get("caps_credits"), dict) else {}
    for w, ln in _WIN_LEN.items():
        win = st["windows"].get(w)
        if not (isinstance(win, dict) and all(isinstance(win.get(k), (int, float)) and not isinstance(win.get(k), bool)
                                              and win.get(k) == win.get(k) and abs(win.get(k)) < 1e12 for k in ("start", "credits"))):
            win = st["windows"][w] = {"start": 0.0, "credits": 0.0}
        win["len"] = ln
        win["cap"] = _num(caps, w, _CAP_DEFAULT[w]) or _CAP_DEFAULT[w]
    return st


def _usage_save(name: str, st: dict) -> None:
    try:
        import json
        f = _usage_file(name)
        tmp = f.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(st), encoding="utf-8")
        os.replace(tmp, f)
    except Exception:
        _warn_once("usage-save:" + name, f"could not write the usage state file for '{name}'")


def _peak_mult(u: dict, now: float) -> float:
    """GOAT bills peak hours at a multiple of the off-peak list price (default 2x: $0.30/$1.20 vs $0.15/$0.60).
    usage.peak = {multiplier, utc_hours: [[start, end), ...], utc_weekdays: [0..4] (Mon=0)}; evaluated in UTC."""
    try:
        pk = u.get("peak")
        if not isinstance(pk, dict):
            return 1.0
        mult = _num(pk, "multiplier", 1.0) or 1.0
        t = time.gmtime(now)
        days = pk.get("utc_weekdays")
        if isinstance(days, list) and t.tm_wday not in [d for d in days if isinstance(d, int)]:
            return 1.0
        for rng in (pk.get("utc_hours") or []):
            if isinstance(rng, (list, tuple)) and len(rng) == 2 and all(isinstance(x, (int, float)) for x in rng):
                if rng[0] <= t.tm_hour + t.tm_min / 60.0 < rng[1]:
                    return max(1.0, min(mult, 10.0))
    except Exception:
        pass
    return 1.0


def usage_record(name: str, p: dict, model: str, resp) -> None:
    """Add one billed reply to the provider's 5 h / weekly window estimate. Never raises."""
    try:
        u = _ucfg(p)
        ud = _usage_dict(resp)
        if not u or not ud:
            return
        models = u.get("models") if isinstance(u.get("models"), dict) else {}
        ent = models.get(model) or models.get(str(p.get("model")))
        if not isinstance(ent, dict) or _num(ent, "allowance_usd", 0) <= 0:
            _note_once(f"usage-model:{name}:{model}", f"usage estimate: no price/allowance entry for model {model!r} in router.yaml")
            return
        pin = _num(ent, "in", 0)
        cost = (ud["input_tokens"] * pin + ud["cache_read_tokens"] * _num(ent, "cached_in", pin)
                + ud["output_tokens"] * _num(ent, "out", 0)) / 1_000_000.0
        now = time.time()
        credits = cost * _peak_mult(u, now) / _num(ent, "allowance_usd", 1) * (_num(u, "pool_credits", 70) or 70)
        with _ULOCK:
            st = _usage_state(name, p, u)
            for win in st["windows"].values():
                if not win.get("start") or now >= float(win["start"]) + float(win["len"]):
                    win.update(start=now, credits=0.0)
                win["credits"] = round(float(win.get("credits") or 0.0) + credits, 8)
            st["updated"] = now
            _usage_save(name, st)
    except Exception:
        logger.debug("refusal-router: usage record failed", exc_info=True)


def usage_force(name: str, p, window: str, until: float) -> None:
    """A real limit response arrived: that window is full until 'until'."""
    try:
        u = _ucfg(p)
        if not u or window not in _WIN_LEN:
            return
        with _ULOCK:
            st = _usage_state(name, p, u)
            st["forced"][window] = float(until)
            win = st["windows"][window]
            win.update(start=float(until) - float(win["len"]), credits=float(win["cap"]))
            st["updated"] = time.time()
            _usage_save(name, st)
    except Exception:
        logger.debug("refusal-router: usage force failed", exc_info=True)


def usage_unforce(name: str, p) -> None:
    """The provider's limit ended (a probe succeeded): drop the forced-100% windows so the footer does not keep showing them."""
    try:
        u = _ucfg(p)
        if not u:
            return
        with _ULOCK:
            st = _usage_state(name, p, u)
            if not st["forced"]:
                return
            for w in list(st["forced"]):
                if w in st["windows"]:
                    st["windows"][w].update(start=0.0, credits=0.0)
            st["forced"] = {}
            st["real"] = {}
            st["updated"] = time.time()
            _usage_save(name, st)
    except Exception:
        logger.debug("refusal-router: usage unforce failed", exc_info=True)


def _http_get_json(url: str, key: str, ua: str, timeout: float = 8.0):
    import json
    import urllib.request
    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):  # a redirect is an error here: the key must never leave the configured URL
            return None
    req = urllib.request.Request(url, headers={"User-Agent": ua, "Accept": "application/json"})
    req.add_unredirected_header("Authorization", "Bearer " + key)
    with urllib.request.build_opener(_NoRedirect).open(req, timeout=timeout) as r:  # noqa: S310 - https URL from router.yaml
        return json.loads(r.read(200_000).decode("utf-8", "replace"))


def _usage_poll_exec(name: str, p: dict, key: str) -> bool:
    """GET the provider's (undocumented, unstable) billing endpoint; real window numbers -> state. Never raises."""
    ok = False
    try:
        u = _ucfg(p)
        url = str(u.get("poll_url") or "")
        if not url.lower().startswith("https://"):
            return False
        d = _http_get_json(url, key, _user_agent(p))
        wl = d.get("windowLimits") if isinstance(d, dict) else None
        real = {}
        for w in _WIN_LEN:
            e = wl.get(w) if isinstance(wl, dict) else None
            def _fin(x):
                return isinstance(x, (int, float)) and not isinstance(x, bool) and x == x and abs(x) < 1e15
            if isinstance(e, dict) and _fin(e.get("used")) and _fin(e.get("cap")) and e["cap"] > 0 and e["used"] >= 0:
                t = e.get("resetAt")
                t = (float(t) / 1000.0 if t > 1e12 else float(t)) if _fin(t) else 0.0
                real[w] = {"used": float(e["used"]), "cap": float(e["cap"]), "reset": t, "exceeded": bool(e.get("exceeded"))}
        # GOAT monthly cap (100 credits): the endpoint reports credits LEFT (credits.monthlyCredits), not used.
        cr = d.get("credits") if isinstance(d, dict) else None
        mrem = cr.get("monthlyCredits") if isinstance(cr, dict) else None
        if (isinstance(mrem, (int, float)) and not isinstance(mrem, bool) and mrem == mrem
                and abs(mrem) < 1e15 and mrem >= 0):
            caps = u.get("caps_credits") if isinstance(u.get("caps_credits"), dict) else {}
            capm = _num(caps, "monthly", 100.0) or 100.0
            real["monthly"] = {"used": max(0.0, float(capm) - float(mrem)), "cap": float(capm), "reset": 0.0,
                               "exceeded": float(mrem) <= 0}
        if real:
            with _ULOCK:
                st = _usage_state(name, p, u)
                st["real"] = dict(real, at=time.time())
                st["updated"] = time.time()
                _usage_save(name, st)
            ok = True
            _log(f"USAGE-POLL provider={name} ok (real window numbers)")
        else:
            _log(f"USAGE-POLL provider={name} unexpected response shape; using the local estimate")
    except Exception as exc:
        code = getattr(exc, "code", None)
        _log(f"USAGE-POLL provider={name} failed ({type(exc).__name__}{' ' + str(code) if code else ''}); using the local estimate")
    return ok


def _usage_poll_worker(name: str, p: dict, key: str, interval: float) -> None:
    ok = _usage_poll_exec(name, p, key)
    with _ULOCK:
        _UPOLL.setdefault(name, {}).update(busy=False, next=time.monotonic() + interval * (1 if ok else 5))


def _usage_poll_maybe(name: str, p: dict, key: str) -> None:
    try:
        u = _ucfg(p)
        if not u or not str(u.get("poll_url") or ""):
            return
        interval = max(30.0, _num(u, "poll_interval_s", 120) or 120.0)
        with _ULOCK:
            ps = _UPOLL.setdefault(name, {"busy": False, "next": 0.0})
            if ps["busy"] or time.monotonic() < ps["next"]:
                return
            ps.update(busy=True, next=time.monotonic() + interval)
        threading.Thread(target=_usage_poll_worker, args=(name, p, key, interval), daemon=True,
                         name="refusal-router-usage-poll").start()
    except Exception:
        logger.debug("refusal-router: usage poll scheduling failed", exc_info=True)


# ---- limit alerts: one extra footer line on the turn where a limit starts or ends (same transitions as the pings) --
LIMIT_ALERTS_FILE = DIR / "limit-alerts.json"
_ALOCK = threading.Lock()
_TURN = threading.local()


def _alert_add(text: str) -> None:
    """Remember 'text' for the turn running on this thread, so the cost-footer can show it once. Never raises."""
    try:
        tkey = getattr(_TURN, "tkey", "")
        if not tkey or not text:
            return
        import json
        now = time.time()
        with _ALOCK:
            try:
                d = json.loads(LIMIT_ALERTS_FILE.read_text(encoding="utf-8"))
                d = d if isinstance(d, dict) else {}
            except Exception:
                d = {}
            d = {k: v for k, v in d.items() if isinstance(v, dict) and now - float(v.get("t") or 0) < 3600}
            ent = d.get(tkey)
            lines = list(ent.get("lines") or []) if isinstance(ent, dict) else []
            text = _clean(text, 160)
            if text not in lines and len(lines) < 4:
                lines.append(text)
            d[tkey] = {"t": now, "lines": lines}
            if len(d) > 200:
                for k in sorted(d, key=lambda x: d[x].get("t", 0))[:50]:
                    d.pop(k, None)
            tmp = LIMIT_ALERTS_FILE.with_name(f"limit-alerts.{os.getpid()}.{threading.get_ident()}.tmp")
            tmp.write_text(json.dumps(d), encoding="utf-8")
            os.replace(tmp, LIMIT_ALERTS_FILE)
    except Exception:
        logger.debug("refusal-router: limit alert failed", exc_info=True)


# ---- route notes: why a call did not stay on the first provider (read by the cost-footer for its model line) ------
ROUTE_NOTES_FILE = DIR / "route-notes.json"
_NLOCK = threading.Lock()


SERVED_FILE = DIR / "served-by.json"


def _served_by(tkey: str, label: str) -> None:
    """Record which provider really served this turn (cost-footer reads it to label the header)."""
    try:
        import json
        now = time.time()
        try:
            d = json.loads(SERVED_FILE.read_text(encoding="utf-8"))
        except Exception:
            d = {}
        if not isinstance(d, dict):
            d = {}
        d[tkey] = {"text": str(label), "t": now}
        d = {k: v for k, v in d.items() if isinstance(v, dict) and now - float(v.get("t") or 0) < 900}
        tmp = SERVED_FILE.with_name(SERVED_FILE.name + ".tmp")
        tmp.write_text(json.dumps(d), encoding="utf-8")
        os.replace(tmp, SERVED_FILE)
    except Exception as _e:
        try:
            _log(f"served_by write failed: {type(_e).__name__}: {_e}")
        except Exception:
            pass


def _route_note(tkey: str, text: str) -> None:
    """Remember, per turn, e.g. 'GOAT → OpenUncensored (refused)'. First note of a turn wins. Never raises."""
    try:
        if not tkey or not text:
            return
        import json
        now = time.time()
        with _NLOCK:
            try:
                d = json.loads(ROUTE_NOTES_FILE.read_text(encoding="utf-8"))
                d = d if isinstance(d, dict) else {}
            except Exception:
                d = {}
            d = {k: v for k, v in d.items() if isinstance(v, dict) and now - float(v.get("t") or 0) < 3600}
            if tkey in d:
                return
            if len(d) >= 200:
                for k in sorted(d, key=lambda x: d[x].get("t", 0))[:50]:
                    d.pop(k, None)
            d[tkey] = {"t": now, "text": _clean(text, 80)}
            tmp = ROUTE_NOTES_FILE.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(d), encoding="utf-8")
            os.replace(tmp, ROUTE_NOTES_FILE)
    except Exception:
        logger.debug("refusal-router: route note failed", exc_info=True)


# ---- notifications (one per limit transition, never per call; never blocks or breaks a model call) -------------
_WINDOW_LABEL = {"fivehour": "5h", "five_hour": "5h", "weekly": "weekly", "daily": "daily", "monthly": "monthly"}
NOTIFY_EVENT = "router-limit"
NOTIFY_TIMEOUT_S = 20


def _label(name: str, cfg) -> str:
    provs = (cfg or {}).get("providers") if isinstance(cfg, dict) else None
    p = provs.get(name) if isinstance(provs, dict) else None
    return _clean((p or {}).get("label") or name, 40) if isinstance(p, dict) or not p else _clean(name, 40)


def _reset_clock(t: float) -> str:
    try:
        lt, now = time.localtime(t), time.localtime()
        s = f"{lt.tm_hour % 12 or 12}:{lt.tm_min:02d} {'AM' if lt.tm_hour < 12 else 'PM'}"
        if (lt.tm_year, lt.tm_yday) != (now.tm_year, now.tm_yday):
            s = time.strftime("%a ", lt) + s
        return s
    except Exception:
        return "?"


def _now_on(name: str, cfg: dict) -> str:
    """Label of what the calls go to while 'name' is limited: the next free provider of the chain, else the fallback."""
    try:
        usable = [n for n, _p, _k in _resolve_chain(cfg)]
        after = usable[usable.index(name) + 1:] if name in usable else []
        for n in after:
            with _LOCK:
                st = _limit_load(n)
                limited = bool(st["until"]) and st["primary"] == n and (time.time() < st["until"] or st["probing"])
                limited = limited or time.monotonic() < _CD(n)["until"]
            if not limited:
                return _label(n, cfg)
    except Exception:
        pass
    return _clean((cfg.get("fallback") or {}).get("label") or "OpenUncensored", 40)


def _notify_exec(summary: str) -> None:
    """Run ping_retard.py (the existing webhook wake-up path) with a short timeout. Never raises."""
    try:
        cfg = _settings()
        script = Path(str(cfg.get("notify_script") or "")) if cfg.get("notify_script") else _home() / "scripts" / "ping_retard.py"
        if not script.is_file():
            return
        exe = sys.executable or "python"
        if not os.path.basename(exe).lower().startswith("python"):
            import shutil
            exe = shutil.which("python") or shutil.which("python3") or exe
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        subprocess.run([exe, str(script), "--event", NOTIFY_EVENT, "--summary", summary[:300]], timeout=NOTIFY_TIMEOUT_S,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=flags)
    except Exception:
        logger.debug("refusal-router: notification failed", exc_info=True)


def _notify_dispatch(summary: str) -> None:
    threading.Thread(target=_notify_exec, args=(summary,), name="refusal-router-notify", daemon=True).start()


def _notify(cfg, summary: str) -> None:
    try:
        if isinstance(cfg, dict) and _truthy(cfg.get("notify"), True):
            _log("NOTIFY " + _clean(summary, 200))
            _notify_dispatch(summary)
    except Exception:
        pass


# ---- v1.5: short 429 retry + alert threshold ---------------------------------------------------------------------
_LONG_WINDOW_RE = re.compile(r"\b(?:weekly|monthly|daily|per[\s-]*(?:week|month|day)|(?:5|five)[\s-]*hour|7[\s-]*day|30[\s-]*day)\b", re.I)
_LONG_WINDOWS = {"fivehour", "five_hour", "weekly", "daily", "monthly"}


def _reset_in_s(exc, now=None):
    """Seconds until the provider says the limit resets (latest reset in headers/body/message), or None if none given."""
    now = time.time() if now is None else now
    found = []
    try:
        headers = getattr(getattr(exc, "response", None), "headers", None) or {}
        for h in _RESET_HEADERS:
            v = headers.get(h)
            t = _when(v, now) if v is not None else None
            if t is not None:
                found.append(t)
    except Exception:
        pass
    try:
        vals: list = []
        _find_keys(getattr(exc, "body", None), set(_RESET_KEYS), vals)
        for v in vals:
            t = _when(v, now)
            if t is not None:
                found.append(t)
    except Exception:
        pass
    try:
        found += [t for t, _s in _msg_reset(_err_text(exc), now)]
    except Exception:
        pass
    found = [t for t in found if t > now]
    return (max(found) - now) if found else None


def _short_retry_wait(exc, cfg: dict, name: str, attempt: int, waited: float):
    """Seconds to wait before retrying this provider after a SHORT rate limit, or None = do not retry (fall back).
    Retries only providers in short_429_retry_providers, only for rate limits (never balance/billing), never for a
    weekly/monthly/5-hour window or a reset further away than short_429_max_reset_s, and never past short_429_max_total_s."""
    try:
        provs = cfg.get("short_429_retry_providers")
        if not isinstance(provs, (list, tuple, set)) or name not in provs:
            return None
        if limit_kind(exc) != "rate":
            return None
        if _window(exc).lower() in _LONG_WINDOWS or _LONG_WINDOW_RE.search(_err_text(exc)):
            return None
        back = cfg.get("short_429_backoff_s")
        back = [float(x) for x in back if isinstance(x, (int, float)) and not isinstance(x, bool) and x > 0] \
            if isinstance(back, (list, tuple)) else [3.0, 6.0, 12.0, 24.0]
        if attempt >= len(back):
            return None
        reset = _reset_in_s(exc)
        if reset is not None:
            if reset > _num(cfg, "short_429_max_reset_s", 90):
                return None
            wait = max(reset + 0.25, 1.0)
        else:
            wait = back[attempt]
        if waited + wait > _num(cfg, "short_429_max_total_s", 60) + 1.0:
            return None
        return wait
    except Exception:
        return None


def _nap(secs: float) -> bool:
    """Sleep up to secs in short slices. False = Hermes interrupted (a /stop) meanwhile: stop waiting at once."""
    try:
        from tools.context import is_interrupted
    except Exception:
        def is_interrupted():
            return False
    end = time.monotonic() + max(0.0, secs)
    while True:
        try:
            if is_interrupted():
                return False
        except Exception:
            pass
        rem = end - time.monotonic()
        if rem <= 0:
            return True
        time.sleep(min(0.25, rem))


def _alert_due(st: dict, cfg: dict) -> bool:
    """Caller holds _LOCK. True once per limit, the moment it is known to last >= alert_min_limit_s."""
    if st.get("alerted"):
        return False
    # 1 s of slack: "until" was computed a few ms before "since" was stamped, so a 120 s reset must count as 2 minutes
    if st["until"] - (st["since"] or time.time()) >= _num(cfg, "alert_min_limit_s", 120) - 1.0:
        st["alerted"] = True
        return True
    return False


def _hit_alert(name: str, cfg: dict, kind: str, w: str, shown: float) -> None:
    what = _WINDOW_LABEL.get(w.lower(), "") or {"balance": "credits", "rate": "rate"}.get(kind, "usage")
    summary = f"{_label(name, cfg)} {what} limit hit, resets {_reset_clock(shown)}, now on {_now_on(name, cfg)}"
    _notify(cfg, summary)
    _alert_add("\u26A0\uFE0F " + summary)


def limit_arm(name: str, exc, cfg: dict, is_probe: bool = False, probe_tok=None) -> str:
    until, src, shown = _limit_reset3(exc, cfg)
    st_code = _err_status(exc)
    kind = limit_kind(exc) or "limit"
    why = f"{kind} limit, HTTP {st_code}" if st_code else f"{kind} limit message"
    w = _window(exc)
    if w:
        why += f", window {w}"
    canon = {"fivehour": "fiveHour", "five_hour": "fiveHour", "weekly": "weekly"}.get(w.lower(), "")
    pcfg = (cfg.get("providers") or {}).get(name) if isinstance(cfg.get("providers"), dict) else None
    with _LOCK:
        st = _limit_load(name)
        active = st["primary"] == name and bool(st["until"])
        if is_probe and not _probe_valid(st, probe_tok):
            # stale probe (file reloaded/deleted or a newer limit since it started): its result changes nothing
            return f"limit:{why} (stale probe; state unchanged)"
        if active and not is_probe:
            # another in-flight call already switched to limited: never shorten it, no duplicate LIMIT-ON line
            ext = until > st["until"]
            if ext:
                st.update(until=until, why=why, src=src)
                st["gen"] += 1
            late = _alert_due(st, cfg)  # an extended limit can cross the alert threshold after it started
            if ext or late:
                _limit_save(name)
            if ext:
                usage_force(name, pcfg, canon, shown)
            ret = f"limit:{why} (already limited until {_fmt_t(st['until'])})"
        else:
            ret, late = None, False
            if not active:
                st["alerted"] = False
            st.update(primary=name, until=until, since=st["since"] if active else time.time(), why=why, src=src)
            st["gen"] += 1
            do_alert = _alert_due(st, cfg)
            _limit_save(name)
            usage_force(name, pcfg, canon, shown)
    if ret is not None:
        if late:
            _hit_alert(name, cfg, kind, w, shown)
        return ret
    _log(f"{'LIMIT-REARM' if active else 'LIMIT-ON'} provider={name} ({why}) -> calls skip it until "
         f"{_fmt_t(until)} [{src}]{' (probe still limited)' if active else ''}")
    if do_alert:  # one notification per limit that lasts >= alert_min_limit_s (not per call, not for a re-arm)
        _hit_alert(name, cfg, kind, w, shown)
    elif not active:
        _log(f"NOTIFY-SKIP provider={name} short limit (~{max(0.0, until - time.time()):.0f}s < alert_min_limit_s "
             f"{_num(cfg, 'alert_min_limit_s', 120):g}s): logged only, no alert")
    return f"limit:{why} until {_fmt_t(until)}"


def limit_clear(name: str, how: str, probe: bool = False, probe_tok=None, cfg=None) -> None:
    """End the limited state. A probe only clears the limit generation it probed (never a newer limit).
    The outage cooldown is left alone (a failed probe may have just set it)."""
    with _LOCK:
        st = _limit_load(name)
        if not (st["until"] and st["primary"] == name):
            return
        if probe and not _probe_valid(st, probe_tok):
            return
        since = st["since"]
        was_alerted = bool(st.get("alerted"))
        _limit_reset_mem(st)
        _limit_save(name)
    _log(f"LIMIT-OFF provider={name} ({how}; was limited since {_fmt_t(since) if since else '?'}) -> provider back in use")
    if cfg is not None:
        usage_unforce(name, (cfg.get("providers") or {}).get(name) if isinstance(cfg.get("providers"), dict) else None)
        if was_alerted:  # only limits whose hit alert went out get a "back in use" alert
            summary = f"{_label(name, cfg)} limit is over, back in use"
            _notify(cfg, summary)
            _alert_add("\u2705 " + summary)
        else:
            _log(f"NOTIFY-SKIP provider={name} short limit: no 'back in use' alert (no hit alert was sent)")


def _tok(resp) -> str:
    u = _usage_dict(resp) or {}
    return f"in={u.get('prompt_tokens', '?')} out={u.get('output_tokens', '?')} cached={u.get('cache_read_tokens', '?')}"


def _safe_header_value(v) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", str(v or ""))[:64]


def _attempt(name, p, key, lstate, ptok, cfg, request, sid, turn_id, task_id, api_request_id):
    """One try of one chain provider. -> dict(kind, resp, reason, text, dt, model) with kind
    'ok' | 'refused' | 'limit' | 'error' | 'handoff'. Handles the probe bookkeeping for this provider."""
    out = {"kind": "error", "resp": None, "reason": "", "text": "", "dt": 0.0, "model": ""}
    t0 = time.monotonic()
    try:
        pm = dict(p, model=_model_for(p))
        out["model"] = str(pm["model"])
        kw = {k: v for k, v in request.items() if not str(k).startswith("_") and k not in _DROP_KEYS}
        if cfg.get("drop_extra_body"):
            kw.pop("extra_body", None)
        kw["model"] = out["model"]
        hname = str(p.get("session_header") or "").strip()
        # Dec 22 2026: Command Code rejects Provider API calls without CommandCode-Session-Id. When the call has
        # no session id, send a stable fallback id instead of omitting the header.
        if hname and re.fullmatch(r"[A-Za-z0-9-]{1,40}", hname):
            _hv = sid or ("hermes-nosession-" + str(name))
            kw["extra_headers"] = {hname: _safe_header_value(_hv)}  # e.g. x-opencode-session for OpenCode Go
        tmo = _num(p, "timeout_s", 180) or 180
        client = _client(str(p["base_url"]), key, tmo, int(min(_num(p, "max_retries", 0), 5)), _user_agent(p))
        bill = (name, pm, sid, turn_id, task_id, api_request_id)
        state, val = _call_primary(client, kw, tmo + 5, bill)
        retried, waited = 0, 0.0
        while state == "error" and val is not None:  # v1.5: a SHORT rate limit is retried on this provider first
            wait = _short_retry_wait(val, cfg, name, retried, waited)
            if wait is None:
                break
            _log(f"RETRY provider={name} short rate limit (HTTP {_err_status(val) or '?'}), attempt {retried + 1}, "
                 f"waiting {wait:.1f}s (total {waited + wait:.1f}s) before trying again")
            if not _nap(wait):
                state, val = "interrupted", None
                break
            waited += wait
            retried += 1
            state, val = _call_primary(client, kw, tmo + 5, bill)
        if retried:
            _log(f"RETRY-{'OK' if state == 'ok' else 'END'} provider={name} after {retried} retr{'y' if retried == 1 else 'ies'} "
                 f"({waited:.1f}s waited): {'answered, no fallback' if state == 'ok' else 'still ' + state + ', handing over'}")
        if state == "interrupted":
            out["kind"] = "handoff"
        elif state == "ok":
            out["resp"] = val
            refused, out["reason"], out["text"] = classify(val, cfg)
            out["kind"] = "refused" if refused else "ok"
            usage_record(name, pm, out["model"], val)  # every billed reply counts toward the plan windows
        else:
            exc = val
            status = _err_status(exc) if exc is not None else None
            ename = type(exc).__name__ if exc is not None else "TotalDeadline"
            out["reason"] = f"primary-error:{ename}{':' + str(status) if status else ''}"
            overflow = exc is not None and _is_overflow(exc, p)
            limited = (not overflow) and exc is not None and is_limit_error(exc)
            if overflow:  # v1.8: provider full (e.g. OpenKodo concurrency_limit): next provider, no limit armed
                out["kind"] = "overflow"
                out["reason"] = "full:" + "/".join(sorted(_err_codes(exc))[:2]) + " (HTTP 429, no limit armed)"
            elif limited:
                out["kind"] = "limit"
                out["reason"] = limit_arm(name, _credit_exc(name, p, key, exc), cfg, is_probe=(lstate == "probe"),
                                          probe_tok=ptok or None)
            else:
                outage = (state == "deadline"
                          or (status is None and ename in ("APIConnectionError", "APITimeoutError"))
                          or (isinstance(status, int) and (status in (401, 403, 404, 429) or status >= 500)))
                cd = _num(cfg, "error_cooldown_s", 0)
                if outage and cd > 0:
                    with _LOCK:
                        _CD(name).update(until=time.monotonic() + cd, why=f"{ename} {status or ''}".strip())
                    out["reason"] += f" (provider paused {int(cd)}s)"
                if status in (401, 403, 404):
                    _warn_once(f"cfg-err:{name}:{status}", f"provider '{name}' answered HTTP {status}: check its "
                                                            "api_key_env / base_url / model in router.yaml")
    except Exception as exc:  # router-side problem building the call -> use the default model
        out.update(kind="error", reason=f"router-error:{type(exc).__name__}")
    except BaseException:
        if lstate == "probe":
            limit_probe_done(name, ptok)  # never leave the probe flag stuck
        raise
    if lstate == "probe":
        if out["kind"] not in ("handoff", "limit", "overflow") and not out["reason"].startswith("router-error:"):
            limit_clear(name, "probe call got " + ("a reply" if out["resp"] is not None else "a non-limit error"),
                        probe=True, probe_tok=ptok, cfg=cfg)
        limit_probe_done(name, ptok)
    out["dt"] = time.monotonic() - t0
    if out["kind"] != "handoff":
        _usage_poll_maybe(name, p, key)  # real window numbers (rate-limited background GET); never blocks
    return out


def _trigger_match(cfg: dict, model, base_url) -> bool:
    """True when the active model is listed in trigger_models (optional host check)."""
    tm = cfg.get("trigger_models")
    if not isinstance(tm, (list, tuple)):
        return False
    for t in tm:
        if isinstance(t, str):
            t = {"model": t}
        if not isinstance(t, dict) or not t.get("model"):
            continue
        if str(t["model"]) != str(model or ""):
            continue
        if t.get("host") and _host(base_url) != str(t["host"]).lower():
            continue
        return True
    return False


def _direct_fallback(cfg: dict, fb: dict, request: dict, tag: str):
    """v1.6: send the SAME request straight to the fallback provider (OpenUncensored) with the router's own client.
    Used when the active Hermes model is a trigger model (Nebius), so next_call would only re-use that model.
    -> response, or None (caller then fails open to next_call). Never re-enters the middleware, so it cannot loop."""
    try:
        base_url = str(fb.get("base_url") or "").strip()
        model = str(fb.get("model") or "").strip()
        key = _api_key(str(fb.get("api_key_env") or "OU_API_KEY"))
        if not (base_url and model and key):
            _warn_once("fb-direct", "fallback.base_url / model / api_key_env not usable for the direct uncensored call; using the active model")
            return None
        kw = {k: v for k, v in request.items() if not str(k).startswith("_") and k not in _DROP_KEYS}
        if cfg.get("drop_extra_body"):
            kw.pop("extra_body", None)
        kw["model"] = model
        tmo = _num(fb, "timeout_s", 180) or 180
        client = _client(base_url, key, tmo, 0, "")
        t0 = time.monotonic()
        state, val = _call_primary(client, kw, tmo + 5, None)
        dt = time.monotonic() - t0
        if state == "ok" and val is not None:
            try:
                if not _get(val, "model"):
                    val.model = model
            except Exception:
                pass
            _log(f"{tag} DIRECT-FALLBACK {fb.get('label') or 'fallback'}:{model} ok {_tok(val)} {dt:.1f}s")
            return val
        why = type(val).__name__ if isinstance(val, BaseException) else ""
        _log(f"{tag} DIRECT-FALLBACK failed ({state} {why}) {dt:.1f}s -> active model")
    except Exception as exc:  # fail open
        _log(f"{tag} DIRECT-FALLBACK router-error:{type(exc).__name__} -> active model")
    return None


class _RetryProviders(Exception):
    """All chain providers are limited/full/paused or uncensored is off: wait and retry the chain.
    A trigger-model call MUST never fall through to Hermes's active model (that is Nebius)."""


def llm_execution_middleware(request=None, next_call=None, session_id="", turn_id="", task_id="",
                             api_request_id="", model="", base_url="", api_mode="", api_call_count=0, **_kw):
    cfg = _settings()
    sid = str(session_id or "")
    tkey = f"{sid}|{turn_id or task_id}" if (turn_id or task_id) else ""
    _TURN.tkey = tkey
    tag = f"s={sid[:14] or '-'} t=..{str(turn_id or task_id or '-')[-8:]} call={api_call_count}"

    def through(why: str, log: bool = True):
        if log:
            _log(f"{tag} PASS ({why}) -> {model}")
        return next_call(request)

    if not cfg.get("enabled") or not callable(next_call):
        return next_call(request) if callable(next_call) else None
    fb = cfg.get("fallback") if isinstance(cfg.get("fallback"), dict) else {}
    is_fb_active = not (str(model or "") != str(fb.get("model") or "")
                        or (fb.get("host") and _host(base_url) != str(fb.get("host")).lower()))
    if not is_fb_active and not _trigger_match(cfg, model, base_url):
        return through(f"active model {model}@{_host(base_url)} is not the router fallback or a trigger model", log=False)

    wait_s = max(1.0, _num(cfg, "all_limited_wait_s", 120) or 120)

    def to_fallback(why: str = ""):
        """Hand the call to the uncensored fallback: Hermes's own path when it already IS the active model,
        otherwise a direct call (v1.6). When uncensored is off, a trigger-model call (Hermes's active model
        is Nebius) NEVER falls through to next_call(): it waits and retries the chain instead."""
        if is_fb_active:
            return through(why) if why else next_call(request)
        if not _truthy(cfg.get("fallback_enabled"), True):  # v1.8: uncensored off -> wait/retry, never the active model
            _log(f"{tag} WAIT (uncensored off{', ' + why if why else ''}) -> retry in {wait_s:.0f}s (no fallback to {model})")
            raise _RetryProviders(why or "uncensored-off")
        if why:
            _log(f"{tag} FALLBACK-DIRECT ({why})")
        r = _direct_fallback(cfg, fb, request, tag)
        if r is not None:
            return r
        _log(f"{tag} WAIT (direct fallback failed) -> retry in {wait_s:.0f}s (no fallback to {model})")
        raise _RetryProviders("fallback-failed")
    if is_fb_active and api_mode and api_mode != "chat_completions":
        return through(f"api_mode={api_mode}")
    if is_fb_active and (not isinstance(request, dict) or not isinstance(request.get("messages"), list)):
        return through("no chat messages in request")

    fbl = _clean(fb.get("label") or "OpenUncensored", 40)
    limited_passes = 0
    soon_waits = 0
    while True:
        try:
            cfg = _settings()  # live-reloaded between waits (limits reset, config edits)
            fb = cfg.get("fallback") if isinstance(cfg.get("fallback"), dict) else {}
            fb_on = _truthy(cfg.get("fallback_enabled"), True)
            if fb_on and cfg.get("session_sticky") and _seen(_SESSION_FALLBACK, sid, _num(cfg, "sticky_ttl_s", 0)):
                return to_fallback("session-sticky")
            if fb_on and cfg.get("turn_sticky", True) and _seen(_TURN_FALLBACK, tkey, _num(cfg, "sticky_ttl_s", 0)):
                return to_fallback("turn-sticky")

            _rawchain = _resolve_chain(cfg, sid)
            chain = _rotate_chain(cfg, _rawchain) if _rotation_enabled(cfg) else _split_chain(cfg, _rawchain, sid)
            if not chain:
                _log(f"{tag} WAIT no provider configured/available -> retry in {wait_s:.0f}s (no fallback to {model})")
                raise _RetryProviders("no-provider")

            limit_hits: list = []  # providers that hit a usage/rate limit during THIS pass
            limited_now: list = []  # providers skipped because their limit is still active

            def limit_text() -> str:
                names = []
                for n in limited_now + [h[0] for h in limit_hits]:
                    if n not in names:
                        names.append(n)
                return " + ".join(_label(n, cfg) for n in names)

            for name, p, key in chain:
                lstate, ptok = limit_enter(name, claim_probe=True)
                if lstate == "limited":
                    limited_now.append(name)
                    continue  # this provider is out of allowance: next one in the chain
                with _LOCK:
                    cd = _CD(name)
                    cooling, cwhy = time.monotonic() < cd["until"], cd["why"]
                if cooling and lstate != "probe" and cfg.get("error_to_next_provider"):
                    _log(f"{tag} SKIP {name} paused after {cwhy} -> next in the chain")
                    continue
                if cooling and lstate != "probe":
                    _route_note(tkey, f"{fbl} ({_label(name, cfg)} paused)")
                    return to_fallback(f"{name} paused after {cwhy}")  # outages/errors go to the fallback, not down the chain

                slot = _slot_acquire(name, p)  # v1.8: cross-process concurrency cap (max_concurrent)
                if slot is False:
                    if lstate == "probe":
                        limit_probe_done(name, ptok)
                    _log(f"{tag} SKIP-FULL {name} ({_max_concurrent(p)} in flight) -> next in the chain")
                    continue
                try:
                    r = _attempt(name, p, key, lstate, ptok, cfg, request, sid, turn_id, task_id, api_request_id)
                finally:
                    _slot_release(slot)
                kind, resp, reason, dt, pmodel = r["kind"], r["resp"], r["reason"], r["dt"], r["model"]
                if kind == "handoff":
                    _log(f"{tag} INTERRUPTED during {name} call -> handed to Hermes's interruptible path (stops at once)")
                    return next_call(request)
                if kind == "ok":
                    try:
                        if not _get(resp, "model"):
                            resp.model = pmodel
                    except Exception:
                        pass
                    _log(f"{tag} PRIMARY-OK {name}:{pmodel} served_by={_clean(_get(resp, 'model'), 60)} ({reason}){_order_tag(cfg)} "
                         f"{_tok(resp)} {dt:.1f}s")
                    _served_by(tkey, _label(name, cfg))
                    if limited_now or limit_hits:
                        _route_note(tkey, f"{_label(name, cfg)} ({limit_text()} limit)")
                    return resp
                if kind == "limit":
                    limit_hits.append((name, pmodel, reason, dt))
                    _log(f"{tag} LIMITED {name}:{pmodel} reason={_clean(reason, 200)}{_order_tag(cfg)} {dt:.1f}s -> next in the chain")
                    continue
                if kind == "overflow":
                    _log(f"{tag} OVERFLOW {name}:{pmodel} reason={_clean(reason, 200)} {dt:.1f}s -> next in the chain")
                    continue

                if kind == "error" and (cfg.get("error_to_next_provider") or not fb_on):  # outage/timeout/error -> next provider, never sticky
                    _log(f"{tag} FAILOVER {name}:{pmodel} reason={_clean(reason, 200)}{_order_tag(cfg)} {dt:.1f}s -> next in the chain")
                    continue
                if kind == "refused" and not fb_on:
                    if resp is not None and not str(reason).startswith(("empty-output", "no-choices", "no-message")):
                        _log(f"{tag} PRIMARY-OK {name}:{pmodel} (refusal passthrough, uncensored off) {_tok(resp)} {dt:.1f}s")
                        return resp
                    _log(f"{tag} FAILOVER {name}:{pmodel} reason={_clean(reason, 200)} {dt:.1f}s -> next in the chain")
                    continue
                # refusal / error / timeout of a provider: ALWAYS straight to the uncensored fallback (never down the chain)
                text = r["text"]
                snippet = f' text="{_clean(text, 100)}"' if (text and cfg.get("log_snippets", False)) else ""
                _log(f"{tag} FALLBACK {name}:{pmodel} -> {model} reason={_clean(reason, 200)}{_order_tag(cfg)} "
                     f"{_tok(resp) if resp is not None else 'no-usage'} {dt:.1f}s{snippet}")
                if resp is not None:
                    _report_wasted(resp, name, dict(p, model=pmodel), sid, turn_id, task_id, api_request_id)
                _route_note(tkey, f"{_label(name, cfg)} → {fbl} ({'refused' if kind == 'refused' else 'error'})")
                if cfg.get("turn_sticky", True):
                    _remember(_TURN_FALLBACK, tkey)
                if cfg.get("session_sticky"):
                    _remember(_SESSION_FALLBACK, sid)
                return to_fallback()

            if limited_now or limit_hits:
                _route_note(tkey, f"{fbl} ({limit_text()} limit)")
            names = []
            for n in limited_now + [h[0] for h in limit_hits]:
                if n not in names:
                    names.append(n)
            # v2.1: a brief outage (soonest reset or cooldown end within all_limited_soon_s)
            # gets one wait instead of an immediate fail-fast; longer outages fail fast.
            soon_s = _num(cfg, "all_limited_soon_s", 30)
            if soon_s > 0 and soon_waits < 1:
                soonest = None
                now_ep, now_mono = time.time(), time.monotonic()
                with _LOCK:
                    for name, p, key in chain:
                        st = _limit_load(name)
                        if st.get("until") and st["until"] > now_ep:
                            rem = st["until"] - now_ep
                            soonest = rem if soonest is None else min(soonest, rem)
                        cd = _CD(name)
                        if cd["until"] > now_mono:
                            rem = cd["until"] - now_mono
                            soonest = rem if soonest is None else min(soonest, rem)
                if soonest is not None and soonest <= soon_s:
                    soon_waits += 1
                    _log(f"{tag} WAIT soonest provider usable in {soonest:.0f}s (<= {soon_s:.0f}s) -> wait for it instead of failing fast")
                    if not _nap(max(1.0, soonest)):
                        _log(f"{tag} INTERRUPTED while waiting for soonest provider -> handed to Hermes's interruptible path")
                        return next_call(request)
                    continue
            limited_passes += 1
            max_passes = int(_num(cfg, "all_limited_max_passes", 3) or 0)
            unavailable = ", ".join(names) or "none usable"
            if max_passes > 0 and limited_passes >= max_passes:
                _log(f"{tag} FAIL-FAST after {limited_passes} all-limited passes ({unavailable})")
                # Hermes skips native middleware that raises before next_call.
                # Return a terminal chat completion so the active model never runs.
                content = (
                    f"refusal-router: no provider available after {limited_passes} "
                    f"{'pass' if limited_passes == 1 else 'passes'}. "
                    f"Providers limited/unavailable: {unavailable}. "
                    "Retry later or add a provider to the router.yaml chain."
                )
                message = SimpleNamespace(role="assistant", content=content, tool_calls=None,
                                          function_call=None, refusal=None)
                choice = SimpleNamespace(index=0, message=message, finish_reason="stop", logprobs=None)
                return SimpleNamespace(id=f"chatcmpl-{uuid4().hex}", object="chat.completion",
                                       created=int(time.time()), model="refusal-router",
                                       choices=[choice], usage=None)
            _log(f"{tag} WAIT pass={limited_passes} all providers unavailable/limited ({unavailable}) "
                 f"-> retry in {wait_s:.0f}s (no fallback to {model})")
            raise _RetryProviders("all-limited")
        except _RetryProviders as e:
            if str(e) != "all-limited":
                limited_passes = 0
            if not _nap(wait_s):
                _log(f"{tag} INTERRUPTED while waiting for providers ({e}) -> handed to Hermes's interruptible path")
                return next_call(request)
            continue


def register(ctx) -> None:
    ctx.register_middleware("llm_execution", llm_execution_middleware)
    _c = _settings()
    _log("loaded v2.0-round-robin (primary=%s, enabled=%s, chain=%s, rotation_mode=%s, all_limited_wait_s=%s)"
         % (_c.get("primary"), _c.get("enabled"), _chain_names(_c), _c.get("rotation_mode"), _c.get("all_limited_wait_s")))
