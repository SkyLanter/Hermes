"""Fast provider routing for PR #20 piece 3.

Router and model selection picks the fastest healthy provider first and
fails over at once on an HTTP 429, putting that provider on a short
cooldown that backs off on repeated 429s. No sleeps, so a rate-limited
provider never stalls the request.

State dict ("route state") is plain JSON-able data owned by the caller:
    {"cooldown": {provider_name: epoch_seconds}, "fails": {provider_name: int}}

Everything here is pure over the state passed in (the only side effect is
calling the caller's `call(name)`), so it is easy to test without network.
"""

BASE_COOLDOWN_S = 60
MAX_COOLDOWN_S = 600


def _latency(p):
    try:
        return float(p.get("latency_ms", 1e9))
    except (TypeError, ValueError):
        return 1e9


def _is_429(exc):
    return (getattr(exc, "status", None) or getattr(exc, "status_code", None)) == 429


def _cooling(st, name, now):
    return float(st.get("cooldown", {}).get(name, 0)) > now


def _healthy(p, st, now, model=None):
    name = p["name"]
    if p.get("limited") or p.get("down") or p.get("ok") is False:
        return False
    if _cooling(st, name, now):
        return False
    models = p.get("models")
    if model is not None and models and model not in models:
        return False
    return True


def order_providers(provs, st, now, model=None):
    """Healthy provider names, fastest first (ties by name).

    Skips limited, down, cooling providers and providers that do not serve
    `model` when a model is requested and the provider lists its models.
    """
    healthy = [p for p in provs if _healthy(p, st, now, model)]
    healthy.sort(key=lambda p: (_latency(p), p["name"]))
    return [p["name"] for p in healthy]


def select_provider(provs, st, now, model=None):
    """The provider the router should use now: fastest healthy one, or None."""
    order = order_providers(provs, st, now, model)
    return order[0] if order else None


def cooldown_s(st, name):
    """How long a provider is parked after its current run of 429s.

    First 429 parks it for BASE_COOLDOWN_S, each repeat doubles it, capped
    at MAX_COOLDOWN_S.
    """
    fails = max(1, int(st.get("fails", {}).get(name, 1)))
    return float(min(BASE_COOLDOWN_S * (2 ** (fails - 1)), MAX_COOLDOWN_S))


def mark_429(st, name, now):
    """Record a 429 and park the provider. Returns the cooldown seconds."""
    fails = st.setdefault("fails", {})
    fails[name] = int(fails.get(name, 0)) + 1
    secs = cooldown_s(st, name)
    st.setdefault("cooldown", {})[name] = now + secs
    return secs


def mark_ok(st, name):
    """A good call clears the provider's failure run and any cooldown."""
    st.setdefault("fails", {}).pop(name, None)
    st.setdefault("cooldown", {}).pop(name, None)


def route_call(provs, st, now, call, names=None, model=None):
    """Call providers fastest first, failing over immediately on 429.

    Returns (provider_name, result). Returns (None, None) when every
    candidate is limited, down or cooling. A 429 parks that provider and
    moves to the next one without sleeping. Any other error is raised
    at once, with no failover and no cooldown.
    """
    if names is None:
        names = order_providers(provs, st, now, model)
    for name in names:
        try:
            result = call(name)
        except Exception as exc:
            if _is_429(exc):
                mark_429(st, name, now)
                continue
            raise
        mark_ok(st, name)
        return name, result
    return None, None
