"""B7b: spread concurrently-running swarm sub-jobs across all 3 provider subscriptions (TEST copy).

Rules (Boss, 07:27-07:30 PT Dec 17 2026):
  * Spread sub-jobs over OpenKodo (first, by its capacity), then OpenCode Go / GOAT at 30/70 until
    Sun 2026-12-20 16:00 PT, then 50/50. Every one of the 3 subscriptions is used when 3 or more
    sub-jobs run at once (while they are healthy).
  * A limited / unhealthy provider is skipped (its slots move to the healthy providers).
  * All providers limited / unhealthy -> HOLD (no sub-job is launched without a provider).
  * NEVER Nebius. Any request for Nebius is refused with NebiusRefused (also pin_for("nebius")).
  * Model is ALWAYS DeepSeek V4.1 Flash 1214. The canonical "model" field is always
    "deepseek-v4.1-flash-1214"; "pin.cli_model" carries the provider's wire slug for the same 1214
    model (see router.yaml providers and hermes-tune config.yaml auxiliary fallback_chain).
  * Deterministic and logged: no randomness, no clock reads inside allocation (only the `now`
    argument decides the 30/70 vs 50/50 split), and every choose() logs one PROVIDER-SPREAD line.

Public API:
  choose(subjobs, health=None, now=None, *, openkodo_capacity=None, avoid=None) -> dict
  pin_for(provider) -> dict            launch flags + model slugs for one provider
  launch_args(assignment_or_provider) -> list[str]   ["--provider", P, "-m", M] for hermes CLI
  switch_epoch() -> float              epoch of Sun 2026-12-20 16:00 PT (2026-12-21 00:00 UTC)
  classify_provider_error(text) -> "limit" | "error" | None   (B7z mid-run pin failover)
  failover(failed_provider, error="", *, subjob=None, running=None, health=None, now=None,
           openkodo_capacity=None) -> dict   B7z: move a failed pin to another allowed provider
           or HOLD (queue); result["requeue"]["cls"] == "limit" (never counts a retry, never
           fails the parent) - see the B7z block at the end of this docstring
  NebiusRefused(ValueError)

subjobs: ordered list of sub-job ids (str/int) or dicts.
  dict keys: "id"/"name"/"subjob"/"key" (id), and optionally "provider" / "pinned_provider" /
  "requested_provider" / "preferred_provider" to pin an ALREADY-RUNNING sub-job to the provider it
  was launched with (so a later choose() for the same running set keeps its pin stable). Any
  Nebius request raises NebiusRefused.

health: dispatcher.provider_health(c, now) output
        {"providers": {"openkodo": {"state": "ok|limited|unknown", ...}, "opencode": {...},
                        "goat": {...}}, "all_limited": bool, ...}
        or a flat dict {"openkodo": "ok", "opencode": "limited", "goat": "ok"} / {"providers": {...}}.
        Missing entries / "unknown" are treated as usable (dispatcher rule: unknown never blocks).
        Optional "openkodo_capacity" (top level, or providers.openkodo.capacity) sets OpenKodo's
        spread capacity (default DEFAULT_OPENKODO_CAPACITY = 1; clamped so 3+ concurrent sub-jobs
        always use all 3 healthy subscriptions).

Allocation (largest-remainder split, deterministic tie -> OpenCode Go, chain order):
  1. OpenKodo takes min(openkodo_capacity, n) first slots, clamped to n - len(healthy fallbacks)
     when n >= 3 so all 3 healthy subscriptions get at least one sub-job.
  2. Remaining slots split OpenCode Go / GOAT 30/70 (now < 2026-12-20 16:00 PT) or 50/50 (from
     that moment on). Only the two fallbacks are weighted; if a fallback is limited its sibling
     takes the rest; if BOTH fallbacks are limited, healthy OpenKodo absorbs the rest (the
     router allows 13 concurrent OpenKodo calls on the NUC, far above a swarm).
  3. No healthy provider -> hold=True, assignments=[], held=<all ids>.

Return dict:
  schema "provider-spread/1", at, mode ("assign"|"hold"|"empty"), hold, held, reason,
  model, ratio_opencode_go, ratio_goat, switch_at, counts, providers_used,
  assignments: [{index, subjob, provider, provider_label, model, pin, fixed}], health, line.

B7z failover (mid-run limit/error on a pinned GOAT or OpenCode Go child):
  classify_provider_error(text) -> "limit" (429/rate limit/quota/credits/allowance) or "error"
  (5xx, timeout, connection reset, upstream/provider unavailable, auth/payment) or None (normal
  job-quality failure - do NOT failover).
  failover(failed_provider, error, subjob=..., running=[other running {"id","provider"}...],
           health=...) runs choose() with the failed provider in avoid=[failed_provider] and the
           failed child as the only unassigned slot; the other running children keep their pins.
  * action "switch": provider/pin/launch_args for the replacement provider, always != failed.
  * action "hold": no allowed provider left -> queue (hold=True, queue=True, held=[subjob]).
  * action "none": the error text is a normal job-quality failure (classify_provider_error None)
    -> no provider failover; keep the existing quality/review path.
  * "switch"/"hold" always set: counted_attempt=False, retries_used=0, parent_failed=False and
    requeue={"cls": "limit", "counts_attempt": False} - the dispatcher must requeue with
    cls="limit" (refunds the attempt, never reaches max_attempts, parent stays swarming); the
    merge hook is written in tune/proposed-live/provider-spread.md section 4.
  * Never Nebius: failed_provider "nebius" raises NebiusRefused; no assignment ever returns it.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import logging
import re
import time
from datetime import datetime, timezone

SCHEMA = "provider-spread/1"
FAILOVER_SCHEMA = "provider-spread/failover/1"
PIN_SCHEMA = "provider-spread/pin/1"
FAILOVER_RETRY_CLASS = "limit"
FAILOVER_HTTP = (500, 501, 502, 503, 504, 520, 521, 522, 523, 524, 529)
MODEL = "deepseek-v4.1-flash-1214"

OPENKODO = "openkodo"
OPENCODE_GO = "opencode_go"
GOAT = "goat"
PROVIDERS = (OPENKODO, OPENCODE_GO, GOAT)

LABELS = {OPENKODO: "OpenKodo", OPENCODE_GO: "OpenCode Go", GOAT: "GOAT"}

# Health keys accepted for each provider (dispatcher uses openkodo/opencode/goat; the router chain
# names are openkodo/opencode_go/commandcode).
HEALTH_KEYS = {
    OPENKODO: ("openkodo",),
    OPENCODE_GO: ("opencode_go", "opencode", "opencode-go"),
    GOAT: ("goat", "commandcode", "command_code"),
}

DEFAULT_OPENKODO_CAPACITY = 1
MIN_CONCURRENT_FOR_ALL_THREE = 3
REFUSED_PROVIDERS = ("nebius",)

# Per-launch Hermes pin. Verified in the hermes-tune profile (Dec 17 2026):
#   hermes chat --help: --provider PROVIDER ("Built-in or a user-defined name from `providers:` in
#   config.yaml") and -m/--model MODEL; worker.py build_hermes_cmd builds the same argv.
#   openkodo     -> user-defined providers.openkodo (config.yaml model.provider custom:openkodo),
#                   model slug deepseek-v4.1-flash-1214.
#   opencode-go  -> Hermes built-in provider registry, model slug deepseek-v4.1-flash (requires endpoint verification).
#   commandcode  -> Hermes built-in provider registry, model slug deepseek/deepseek-v4.1-flash.
_PINS = {
    OPENKODO: {"cli_provider": "openkodo", "cli_model": "deepseek-v4.1-flash-1214",
               "api_key_env": "OPENKODO_API_KEY"},
    OPENCODE_GO: {"cli_provider": "opencode-go", "cli_model": "deepseek-v4.1-flash",
                  "api_key_env": "OPENCODE_GO_API_KEY"},
    GOAT: {"cli_provider": "commandcode", "cli_model": "deepseek/deepseek-v4.1-flash",
           "api_key_env": "COMMANDCODE_API_KEY"},
}

# Sun 2026-12-20 16:00 America/Los_Angeles (PST, UTC-8) == 2026-12-21 00:00 UTC == 1797811200.
SWITCH_AT_PT_LOCAL = "2026-12-20T16:00:00-08:00"
SWITCH_AT_EPOCH_FALLBACK = 1797811200.0

_UNAVAILABLE_HINTS = (
    "limit", "unhealth", "down", "disable", "paus", "error", "offline", "fail", "exceed",
    "full", "unavailable", "blocked", "rate_limit",
)

logger = logging.getLogger("provider_spread")


class NebiusRefused(ValueError):
    """Raised whenever Nebius is requested: Nebius is never used (Boss rule)."""


def switch_epoch():
    """Epoch seconds of the 30/70 -> 50/50 switch: Sun 2026-12-20 16:00 PT (PST, UTC-8)."""
    try:
        from zoneinfo import ZoneInfo  # stdlib on 3.9+; tzdata present on this host
        return datetime(2026, 12, 20, 16, 0, tzinfo=ZoneInfo("America/Los_Angeles")).timestamp()
    except Exception:
        # December is PST (UTC-8, no DST): 16:00 PST == 00:00 UTC next day.
        return float(SWITCH_AT_EPOCH_FALLBACK)


def _check_nebius(value, where):
    if "nebius" in str(value or "").strip().lower():
        raise NebiusRefused(
            "Nebius is refused (%s): Nebius is never used (Boss rule). Only OpenKodo, OpenCode Go "
            "and GOAT are allowed, model DeepSeek V4.1 Flash 1214." % where)


def normalize_provider(provider):
    """Provider id -> openkodo|opencode_go|goat, or None. Raises NebiusRefused for Nebius."""
    _check_nebius(provider, "provider name")
    s = str(provider or "").strip().lower().replace("-", "_").replace(" ", "_")
    if s.startswith("custom:"):
        s = s[len("custom:"):]
    if s in ("openkodo", "kodo"):
        return OPENKODO
    if s in ("opencode_go", "opencode", "opencodego"):
        return OPENCODE_GO
    if s in ("goat", "commandcode", "command_code"):
        return GOAT
    return None


_LIMIT_ERROR_RE = re.compile(
    r"\b429\b|provider limited|all providers limited|rate[ _-]?limit|usage limit|quota|"
    r"credit limit|out of credits|insufficient (?:credits|quota|balance)|allowance|"
    r"too many requests|limit exceeded|limit reached", re.I)
_PROVIDER_ERROR_RE = re.compile(
    r"\b(?:500|501|502|503|504|520|521|522|523|524|529)\b|internal server error|bad gateway|"
    r"service unavailable|gateway time-?out|overloaded|timed? ?out|timeout|"
    r"connection (?:reset|refused|aborted|closed|error)|remotely closed|"
    r"name or service not known|temporary failure in name resolution|"
    r"upstream (?:error|unavailable|failed)|provider (?:error|unavailable|failed|down)|"
    r"model (?:not available|unavailable)|invalid api key|unauthori[sz]ed|forbidden|"
    r"payment required|api error", re.I)


def classify_provider_error(text):
    """B7z: 'limit' | 'error' | None for a pinned child's failure text.

    'limit' covers 429 / rate limit / usage limit / quota / credits / allowance; 'error' covers
    HTTP 5xx, timeout, connection reset, upstream / provider unavailable, auth and payment.
    None means it does not look like a provider failure (normal job-quality failure -> no failover).
    """
    t = str(text or "")
    if not t.strip():
        return None
    if _LIMIT_ERROR_RE.search(t):
        return "limit"
    if _PROVIDER_ERROR_RE.search(t):
        return "error"
    return None


def is_provider_error(text):
    """True when classify_provider_error(text) says limit or error."""
    return classify_provider_error(text) is not None


def _avoid_set(avoid):
    if avoid is None:
        return set()
    if isinstance(avoid, (str, bytes)):
        avoid = [avoid]
    if not hasattr(avoid, "__iter__"):
        raise TypeError("avoid must be a list of provider ids")
    out = set()
    for a in avoid:
        _check_nebius(a, "avoid")
        k = normalize_provider(a)
        if k is None:
            if str(a or "").strip():
                raise ValueError("avoid: unknown provider %r; allowed: %s"
                                 % (a, ", ".join(PROVIDERS)))
            continue
        out.add(k)
    return out


def pin_for(provider):
    """Launch pin for one provider: CLI --provider value, wire model slug, and canonical model."""
    key = normalize_provider(provider)
    if key is None:
        raise ValueError("unknown provider %r; allowed: %s" % (provider, ", ".join(PROVIDERS)))
    pin = dict(_PINS[key])
    pin["provider"] = key
    pin["canonical_model"] = MODEL
    return pin


def launch_args(assignment_or_provider):
    """Hermes CLI flags pinning one launch: [--provider, <provider>, -m, <model>]."""
    if isinstance(assignment_or_provider, dict):
        prov = assignment_or_provider.get("provider")
        if not prov and isinstance(assignment_or_provider.get("pin"), dict):
            prov = assignment_or_provider["pin"].get("provider")
    else:
        prov = assignment_or_provider
    pin = pin_for(prov)
    return ["--provider", pin["cli_provider"], "-m", pin["cli_model"]]


def _norm_state(value):
    if isinstance(value, dict):
        for k in ("state", "status", "health"):
            if k in value:
                return _norm_state(value[k])
        if "healthy" in value:
            return "ok" if value["healthy"] else "unhealthy"
        return "unknown"
    if isinstance(value, bool):
        return "ok" if value else "unhealthy"
    if value is None:
        return "unknown"
    return str(value).strip().lower() or "unknown"


def provider_state(health, provider):
    """Normalized health state string for one provider (ok|limited|unhealthy|unknown|...)."""
    key = normalize_provider(provider)
    if key is None or not isinstance(health, dict):
        return "unknown"
    provs = health.get("providers") if isinstance(health.get("providers"), dict) else health
    for k in HEALTH_KEYS[key]:
        if k in provs:
            return _norm_state(provs[k])
    low = {str(k).lower(): v for k, v in provs.items()}
    for k in HEALTH_KEYS[key]:
        if k.lower() in low:
            return _norm_state(low[k.lower()])
    return "unknown"


def _available(health, provider):
    st = provider_state(health, provider)
    if st in ("", "unknown", "ok", "healthy", "available", "up", "ready"):
        return True
    if any(h in st for h in _UNAVAILABLE_HINTS):
        return False
    # Any other explicit non-ok state is treated as unhealthy (skip it).
    return False


def _openkodo_capacity(health, override):
    v = override
    if v is None and isinstance(health, dict):
        v = health.get("openkodo_capacity")
        if v is None and isinstance(health.get("providers"), dict):
            ok = health["providers"].get("openkodo")
            if not isinstance(ok, dict):
                ok = health["providers"].get("openkodo_capacity")
            if isinstance(ok, dict):
                v = ok.get("capacity")
        if v is None:
            v = health.get("capacity")
    try:
        cap = int(v) if v is not None else DEFAULT_OPENKODO_CAPACITY
    except (TypeError, ValueError):
        cap = DEFAULT_OPENKODO_CAPACITY
    return max(1, cap)


def _split_weighted(total, ratio_opencode, ratio_goat):
    """Largest-remainder split of `total` slots between OpenCode Go and GOAT. Tie -> OpenCode Go."""
    if total <= 0:
        return 0, 0
    raw = {OPENCODE_GO: total * ratio_opencode, GOAT: total * ratio_goat}
    base = {OPENCODE_GO: int(raw[OPENCODE_GO]), GOAT: int(raw[GOAT])}
    left = total - base[OPENCODE_GO] - base[GOAT]
    order = sorted(
        (OPENCODE_GO, GOAT),
        key=lambda k: (-(raw[k] - base[k]), 0 if k == OPENCODE_GO else 1),
    )
    for k in order[:left]:
        base[k] += 1
    return base[OPENCODE_GO], base[GOAT]


def _target_counts(n, avail, ratio_opencode, ratio_goat, kodo_capacity):
    """Target slot counts per provider for n concurrent sub-jobs (deterministic)."""
    counts = {p: 0 for p in PROVIDERS}
    if n <= 0 or not avail:
        return counts
    fallback = [p for p in (OPENCODE_GO, GOAT) if p in avail]
    kodo = 0
    if OPENKODO in avail:
        kodo = min(kodo_capacity, n)
        if n >= MIN_CONCURRENT_FOR_ALL_THREE and fallback:
            # Keep room for every healthy fallback so all 3 subscriptions are in use at >= 3.
            kodo = min(kodo, max(0, n - len(fallback)))
        counts[OPENKODO] = kodo
    rest = n - kodo
    if rest > 0:
        if len(fallback) == 2:
            go, gt = _split_weighted(rest, ratio_opencode, ratio_goat)
            counts[OPENCODE_GO] = go
            counts[GOAT] = gt
        elif len(fallback) == 1:
            counts[fallback[0]] += rest
        elif OPENKODO in avail:
            # Both fallbacks limited/unhealthy: healthy OpenKodo takes the rest.
            counts[OPENKODO] += rest
    return counts


def _norm_subjobs(subjobs):
    if subjobs is None:
        subjobs = []
    if isinstance(subjobs, (str, bytes)) or not hasattr(subjobs, "__iter__"):
        raise TypeError("subjobs must be an ordered list of sub-job ids or dicts")
    out = []
    for i, s in enumerate(subjobs):
        fixed = None
        if isinstance(s, dict):
            sid = None
            for k in ("id", "name", "subjob", "key"):
                if s.get(k) not in (None, ""):
                    sid = s.get(k)
                    break
            if sid is None:
                sid = "subjob-%d" % i
            for k in ("provider", "pinned_provider", "requested_provider", "preferred_provider"):
                val = s.get(k)
                if val in (None, ""):
                    continue
                _check_nebius(val, "subjob[%d].%s" % (i, k))
                key = normalize_provider(val)
                if key is None:
                    raise ValueError("subjob[%d].%s: unknown provider %r; allowed: %s"
                                     % (i, k, val, ", ".join(PROVIDERS)))
                fixed = key
            out.append({"index": i, "id": str(sid), "fixed": fixed})
        else:
            out.append({"index": i, "id": str(s) if s is not None else "subjob-%d" % i,
                        "fixed": None})
    return out


def _fill_slots(norm, avail, counts, ratio_opencode, ratio_goat):
    """Assign providers to sub-jobs: keep fixed pins, fill the rest from the target counts."""
    fixed_counts = {p: 0 for p in PROVIDERS}
    for s in norm:
        if s["fixed"]:
            fixed_counts[s["fixed"]] += 1
    unassigned = [s for s in norm if not s["fixed"]]
    slots = []
    for p in PROVIDERS:
        if p in avail:
            slots.extend([p] * max(0, counts[p] - fixed_counts[p]))
    # If fixed pins overfilled some targets, the target slots can fall short (or run over).
    if len(slots) < len(unassigned):
        left = len(unassigned) - len(slots)
        fallback = [p for p in (OPENCODE_GO, GOAT) if p in avail]
        if len(fallback) == 2:
            go, gt = _split_weighted(left, ratio_opencode, ratio_goat)
            slots.extend([OPENCODE_GO] * go + [GOAT] * gt)
        elif len(fallback) == 1:
            slots.extend([fallback[0]] * left)
        elif OPENKODO in avail:
            slots.extend([OPENKODO] * left)
    slots = slots[:len(unassigned)]
    assigned = {}
    for s in norm:
        if s["fixed"]:
            assigned[s["index"]] = s["fixed"]
    for s, p in zip(unassigned, slots):
        assigned[s["index"]] = p
    return assigned


ENDPOINTS = {
    OPENKODO: "https://api.openkodo.ai/v1",
    OPENCODE_GO: "https://opencode.ai/inference/go/openai/v1",
    GOAT: "https://api.commandcode.ai/provider/v1",
}
VERIFICATION_FILE = Path(__file__).with_name("provider-verification.json")
# Evidence older than this (seconds) no longer verifies a provider; re-verify the endpoint to re-admit it.
# None disables the age check (offline fixtures only). Override: HERMES_PROVIDER_EVIDENCE_MAX_AGE_S or the
# max_age_s argument (dispatcher config "provider_evidence_max_age_s").
EVIDENCE_MAX_AGE_S = 24 * 3600


def evidence_max_age(override=None):
    """Effective max age in seconds (None = unlimited). A malformed override fails closed to the 24h default."""
    raw = override if override is not None else os.environ.get("HERMES_PROVIDER_EVIDENCE_MAX_AGE_S")
    if raw is None:
        return EVIDENCE_MAX_AGE_S
    try:
        v = float(raw)
    except (TypeError, ValueError):
        return 24 * 3600
    return v if v > 0 else 24 * 3600


def verified_providers(at, max_age_s=None):
    limit = evidence_max_age(max_age_s)
    try:
        data = json.loads(VERIFICATION_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    verified = set()
    for provider, pin in _PINS.items():
        row = data.get(provider) if isinstance(data, dict) else None
        if not isinstance(row, dict):
            continue
        stamp = row.get("verified_at")
        if (type(stamp) in (float, int) and 0 < stamp <= at
                and (limit is None or at - stamp <= limit)
                and row.get("endpoint") == ENDPOINTS[provider]
                and row.get("method") in ("models-list", "pinned-call")
                and row.get("cli_provider") == pin["cli_provider"]
                and row.get("cli_model") == pin["cli_model"]
                and row.get("resolved_model") == MODEL):
            verified.add(provider)
    return verified


def choose(subjobs, health=None, now=None, *, openkodo_capacity=None, avoid=None, evidence_max_age_s=None):
    """Assign each concurrently-running sub-job a provider. Deterministic, logged, pure.

    avoid: optional provider ids treated as unavailable for this call only (B7z failover uses
    avoid=[failed_provider]); it never mutates the health input and never allows Nebius.
    """
    at = time.time() if now is None else float(now)
    sw = switch_epoch()
    ratio_goat = 0.7 if at < sw else 0.5
    ratio_go = round(1.0 - ratio_goat, 6)
    ratio_label = "30/70" if ratio_goat == 0.7 else "50/50"

    norm = _norm_subjobs(subjobs)
    n = len(norm)
    ids = [s["id"] for s in norm]
    cap = _openkodo_capacity(health, openkodo_capacity)
    states = {p: provider_state(health, p) for p in PROVIDERS}
    avoided = _avoid_set(avoid)

    result = {
        "schema": SCHEMA,
        "at": at,
        "mode": "assign",
        "hold": False,
        "held": [],
        "reason": "",
        "model": MODEL,
        "ratio_opencode_go": ratio_go,
        "ratio_goat": ratio_goat,
        "switch_at": sw,
        "openkodo_capacity": cap,
        "counts": {p: 0 for p in PROVIDERS},
        "providers_used": [],
        "assignments": [],
        "health": states,
        "avoid": [p for p in PROVIDERS if p in avoided],
        "line": "",
    }

    if n == 0:
        result["mode"] = "empty"
        result["line"] = "PROVIDER-SPREAD n=0 ratio=%s -> empty" % ratio_label
        logger.info(result["line"])
        return result

    verified = verified_providers(at, evidence_max_age_s)
    result["unverified"] = [p for p in PROVIDERS if p not in verified]
    for provider in result["unverified"]:
        logger.warning("OWNER QUESTION: verify %s endpoint resolves to %s before assignment", provider, MODEL)
    avail = [p for p in PROVIDERS if p in verified and _available(health, p) and p not in avoided]
    if isinstance(health, dict) and health.get("all_limited") is True:
        avail = []
    if any(s["fixed"] and s["fixed"] not in verified for s in norm):
        avail = []
    if not avail:
        all_limited = (isinstance(health, dict) and health.get("all_limited") is True) or all(
            s == "limited" for s in states.values())
        result.update(mode="hold", hold=True, held=ids,
                      reason="all providers limited" if all_limited else "all providers unavailable")
        result["line"] = ("PROVIDER-SPREAD n=%d ratio=%s HOLD reason=%s health=%s"
                          % (n, ratio_label, result["reason"],
                             ",".join("%s:%s" % (p, states[p]) for p in PROVIDERS)))
        logger.info(result["line"])
        return result

    counts = _target_counts(n, avail, ratio_go, ratio_goat, cap)
    assigned = _fill_slots(norm, avail, counts, ratio_go, ratio_goat)

    actual = {p: 0 for p in PROVIDERS}
    assignments = []
    for s in norm:
        p = assigned.get(s["index"])
        if p not in PROVIDERS:
            # Defensive: should never happen when avail is non-empty.
            p = avail[0]
        pin = pin_for(p)
        actual[p] += 1
        assignments.append({
            "index": s["index"],
            "subjob": s["id"],
            "provider": p,
            "provider_label": LABELS[p],
            "model": MODEL,
            "pin": pin,
            "fixed": bool(s["fixed"]),
        })

    result["counts"] = actual
    result["providers_used"] = [p for p in PROVIDERS if actual[p] > 0]
    result["assignments"] = assignments
    result["line"] = ("PROVIDER-SPREAD n=%d ratio=%s kodo_cap=%d -> counts %s | %s"
                      % (n, ratio_label, cap,
                         " ".join("%s=%d" % (p, actual[p]) for p in PROVIDERS),
                         " ".join("%s=%s" % (a["subjob"], a["provider"]) for a in assignments)))
    logger.info(result["line"])
    return result


def failover(failed_provider, error="", *, subjob=None, running=None, health=None, now=None,
             openkodo_capacity=None):
    """B7z: move one pinned child off a provider that hit a mid-run limit/error.

    The failed provider is put in choose(avoid=[...]); other running pinned children keep their
    pins. Never counts a retry and never fails the parent: result["requeue"] is always
    {"cls": "limit", "counts_attempt": False, "retries_used": 0, "parent_failed": False}.
    Returns action "switch" (provider/pin/launch_args for another allowed provider) or "hold"
    (queue: hold=True, queue=True, held=[subjob]).
    """
    at = time.time() if now is None else float(now)
    fp = normalize_provider(failed_provider)
    if fp is None:
        raise ValueError("unknown failed provider %r; allowed: %s"
                         % (failed_provider, ", ".join(PROVIDERS)))
    raw_cls = classify_provider_error(error)
    if str(error or "").strip() and raw_cls is None:
        # Normal job-quality failure (e.g. gate self-score too low): never a provider failover.
        out = {
            "schema": FAILOVER_SCHEMA, "at": at, "action": "none", "hold": False, "queue": False,
            "held": [], "reason": "not a provider failure", "from_provider": fp, "error_class": None,
            "provider": None, "provider_label": None, "model": MODEL, "pin": None, "launch_args": [],
            "requeue": {"cls": None, "counts_attempt": None, "retries_used": 0, "parent_failed": False},
            "counted_attempt": None, "retries_used": 0, "parent_failed": False,
            "counts": {p: 0 for p in PROVIDERS}, "providers_used": [], "assignments": [],
            "health": {p: provider_state(health, p) for p in PROVIDERS}, "avoid": [],
            "line": "PROVIDER-FAILOVER %s from=%s -> NONE (not a provider failure)" % (subjob, fp),
        }
        logger.info(out["line"])
        return out
    cls = raw_cls or "error"
    sid = str(subjob) if subjob not in (None, "") else "failed-subjob"
    others = []
    if running is not None:
        if isinstance(running, (str, bytes)) or not hasattr(running, "__iter__"):
            raise TypeError("running must be an ordered list of running sub-jobs (ids or dicts)")
        for r in running:
            if isinstance(r, dict):
                rid = None
                for k in ("id", "subjob", "key", "name"):
                    if r.get(k) not in (None, ""):
                        rid = r.get(k)
                        break
                if rid is not None and str(rid) == sid:
                    continue
                others.append(r)
            elif str(r) != sid:
                others.append(r)
    entries = list(others) + [{"id": sid}]
    res = choose(entries, health, at, openkodo_capacity=openkodo_capacity, avoid=[fp])

    requeue = {"cls": FAILOVER_RETRY_CLASS, "counts_attempt": False,
               "retries_used": 0, "parent_failed": False}
    out = {
        "schema": FAILOVER_SCHEMA,
        "at": at,
        "action": "hold",
        "hold": True,
        "queue": True,
        "held": [sid],
        "reason": res["reason"],
        "from_provider": fp,
        "error_class": cls,
        "provider": None,
        "provider_label": None,
        "model": MODEL,
        "pin": None,
        "launch_args": [],
        "requeue": requeue,
        "counted_attempt": False,
        "retries_used": 0,
        "parent_failed": False,
        "counts": res["counts"],
        "providers_used": res["providers_used"],
        "assignments": res["assignments"],
        "health": res["health"],
        "avoid": res["avoid"],
        "line": "",
    }
    chosen = None
    for a in res["assignments"]:
        if str(a["subjob"]) == sid and not a["fixed"]:
            chosen = a
            break
    if chosen is not None and chosen["provider"] != fp:
        pin = dict(chosen["pin"])
        pin.update({"schema": PIN_SCHEMA, "provider": chosen["provider"], "model": MODEL,
                    "job_id": sid, "assigned_at": at, "failover_from": fp})
        out.update(action="switch", hold=False, queue=False, held=[], reason="",
                   provider=chosen["provider"], provider_label=chosen["provider_label"],
                   pin=pin, launch_args=launch_args(pin))
        out["line"] = ("PROVIDER-FAILOVER %s from=%s class=%s -> switch %s (%s) requeue=limit "
                       "counts_attempt=False"
                       % (sid, fp, cls, chosen["provider"], " ".join(out["launch_args"])))
    else:
        out["line"] = ("PROVIDER-FAILOVER %s from=%s class=%s -> HOLD queue reason=%s requeue=limit "
                       "counts_attempt=False" % (sid, fp, cls, out["reason"]))
    logger.info(out["line"])
    return out


def _demo():
    """`python provider_spread.py`: print the expected mixes for Retard's manual check."""
    import json
    healthy = {"providers": {"openkodo": {"state": "ok"}, "opencode": {"state": "ok"},
                             "goat": {"state": "ok"}}, "all_limited": False}
    limited_kodo = {"providers": {"openkodo": {"state": "limited"}, "opencode": {"state": "ok"},
                                  "goat": {"state": "ok"}}, "all_limited": False}
    all_limited = {"providers": {"openkodo": {"state": "limited"},
                                 "opencode": {"state": "limited"},
                                 "goat": {"state": "limited"}}, "all_limited": True}
    before = switch_epoch() - 60
    after = switch_epoch()
    print(json.dumps({"model": MODEL, "switch_at": switch_epoch(),
                      "switch_pt": SWITCH_AT_PT_LOCAL, "providers": list(PROVIDERS)}, indent=1))
    for label, n, h, now in (
        ("healthy n=1 before", 1, healthy, before),
        ("healthy n=2 before", 2, healthy, before),
        ("healthy n=3 before", 3, healthy, before),
        ("healthy n=6 before", 6, healthy, before),
        ("healthy n=10 before", 10, healthy, before),
        ("healthy n=10 after", 10, healthy, after),
        ("openkodo limited n=3", 3, limited_kodo, before),
        ("all limited n=3", 3, all_limited, before),
    ):
        r = choose(["s%d" % i for i in range(1, n + 1)], h, now)
        print("%-24s %s" % (label, r["line"]))


if __name__ == "__main__":
    _demo()
