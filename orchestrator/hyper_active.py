"""Hyper active main chat + orchestrator helpers (PR #20).

Four behaviors, all composed by hyper_tick so a host loop calls one function per cycle:
- hyper_wake: report a real transition at once, silent when unchanged.
- dispatch_open: start queued work on NUC 2 / NUC 3 workers with room, one item at a time.
- order_providers / route_call: fastest healthy provider first, failover on 429/5xx/timeout.
- workflow automation: workflow_auto.run_tick (auto review, safe priority merge, blocked relaunch).

All functions are pure over the state dicts passed in; no threads, no live writes, no network.
"""
import hashlib
import json
import math
import time

try:
    from . import workflow_auto as wf
except ImportError:  # imported flat, the way orchestrator.py loads its siblings
    import workflow_auto as wf

PRIORITY_MERGE_SET = wf.PRIORITY_MERGE_SET
ROUTE_429_COOLDOWN_S = 60
VOLATILE_KEYS = frozenset({"ts", "time", "updated", "checked_at", "at"})
RESTRICTED_HOSTS = wf.RESTRICTED_HOSTS
WORKER_ID_FIELDS = ("host", "name", "device", "target", "worker", "machine")


def _num(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _say(report, msg):
    try:
        report(msg)
    except Exception:
        pass


def _norm(obj):
    """Strip volatile keys at any depth and sort dict keys so a hash is stable."""
    if isinstance(obj, dict):
        return {k: _norm(v) for k, v in sorted(obj.items()) if k not in VOLATILE_KEYS}
    if isinstance(obj, list):
        return [_norm(v) for v in obj]
    return obj


def _sig(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:16]


def hyper_wake(snap, st, now=None, report=lambda msg: None):
    """Return the keys whose value really changed since the last call. First call is a silent
    baseline; after that every real transition reports at once. State saves only after report()."""
    sigs = st.setdefault("sig", {})
    baseline = not st.get("initialized") and not sigs
    new_sigs = {k: _sig(v) for k, v in _norm(snap).items()}
    changed = []
    for key in sorted(set(sigs) | set(new_sigs)):
        old, new = sigs.get(key), new_sigs.get(key)
        if old == new:
            continue
        if not baseline:
            try:
                report(("GONE " if new is None else "CHANGE ") + key)
            except Exception:
                continue  # old sig stays, so the change is reported again next tick
            changed.append(key)
        if new is None:
            del sigs[key]
        else:
            sigs[key] = new
    st["initialized"] = True
    return changed


def _cooling(item, host, now):
    """True when this item is cooling down for this host. Cooldowns are per worker, so a
    failed worker never blocks a healthy one from taking the item."""
    hosts = item.get("retry_hosts")
    if isinstance(hosts, dict):
        until = hosts.get(host)
        if until is None:
            return False
        if _num(until) > now:
            return True
        hosts.pop(host, None)
        return False
    return _num(item.get("retry_at")) > now  # legacy item-wide cooldown


def _worker_host_ok(host):
    """NUC 2 / NUC 3 allowlist. "queue" is the local pseudo-worker label hyper_proactive
    passes when there is no router worker list yet, meaning the local queue folder only."""
    return wf.host_allowed(host) or str(host or "").strip().lower() == "queue"


def dispatch_open(queue, workers, room, start, log=None, now=None):
    """Start queued items on permitted workers. A worker whose start fails is skipped for
    the rest of the cycle; the failed item moves to the back with a per-worker cooldown:
    never blocks healthy workers, never lost."""
    now = time.time() if now is None else now
    started = []
    for worker in workers:
        if not isinstance(worker, dict):
            continue
        ids = [worker.get(k) for k in WORKER_ID_FIELDS if worker.get(k) not in (None, "")]
        if not (worker.get("host") or worker.get("name")) or not ids or not all(_worker_host_ok(x) for x in ids):
            continue  # NUC 1, Scar, Acer or unknown hosts never get work
        host = worker.get("host") or worker.get("name")
        try:
            left = int(room(worker))
        except Exception:
            continue
        while left > 0 and queue:
            pick = None
            for i, item in enumerate(queue):
                if isinstance(item, dict) and not _cooling(item, host, now):
                    pick = i
                    break
            if pick is None:
                break  # no queued item is eligible for this worker
            item = queue[pick]
            try:
                start(host, item)
            except Exception as exc:
                if any(c.__name__ == "_LeaseLost" for c in type(exc).__mro__):
                    raise  # the tick no longer owns the orchestrator lease: stop dispatching
                if log:
                    try:
                        log(f"DISPATCH ERROR {host} {type(exc).__name__}")
                    except Exception:
                        pass
                item["retries"] = int(_num(item.get("retries"))) + 1
                until = now + min(30 * 2 ** item["retries"], 600)
                item["retry_at"] = until
                item.setdefault("retry_hosts", {})[host] = until
                queue.append(queue.pop(pick))
                break  # stop sending work to a worker that just failed this cycle
            queue.pop(pick)
            started.append((host, item.get("id") or item.get("stem")))
            left -= 1
    return started


def _latency(p):
    """Finite nonnegative latency in ms, or None when the reported value is invalid (None,
    negative, NaN, infinite or non-numeric) and the provider must be skipped. A provider that
    reports no latency_ms key at all is unknown and sorts last, still eligible."""
    if "latency_ms" not in p:
        return 1e9
    value = p["latency_ms"]
    if value is None or isinstance(value, bool):
        return None
    try:
        lat = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(lat) or lat < 0:
        return None
    return lat


def order_providers(provs, st, now):
    """Healthy provider names, fastest first. Limited, down, cooling providers and providers
    with a bad latency (negative, NaN, infinite or non-numeric) are skipped."""
    cooldown = st.setdefault("cooldown", {})
    healthy = []
    for p in provs or []:
        if not isinstance(p, dict) or not p.get("name") or p.get("limited") or p.get("down") or p.get("ok") is False:
            continue
        if _num(cooldown.get(p.get("name"), 0)) > now:
            continue
        lat = _latency(p)
        if lat is None:
            continue
        healthy.append((lat, str(p["name"])))
    healthy.sort()
    return [name for _, name in healthy]


def _http_status(exc):
    """First valid HTTP status (100..599) on the exception or its response, else None.
    Out-of-range values (0, -1, socket errno) are ignored so later fields are still checked."""
    for obj in (exc, getattr(exc, "response", None)):
        if obj is None:
            continue
        for attr in ("status", "status_code"):
            val = getattr(obj, attr, None)
            if isinstance(val, int) and not isinstance(val, bool) and 100 <= val < 600:
                return val
    return None


def _is_429(exc):
    return _http_status(exc) == 429


_FAILOVER_NAMES = frozenset({
    "urlerror", "connecterror", "connectionerror", "clientconnectorerror", "readerror",
    "remoteprotocolerror", "networkerror", "proxyerror", "newconnectionerror",
})


def _is_failover(exc):
    """True for errors worth failing over: 429, 5xx, timeouts and connection errors from
    built-in and common HTTP clients (requests, httpx, aiohttp, urllib). Any other HTTP
    status (for example a 404 HTTPError) is a real error and is raised. A non-HTTP integer
    .code (for example -1 or a socket errno) falls back to the class checks."""
    code = _http_status(exc)
    if code is None:
        attr = getattr(exc, "code", None)
        if isinstance(attr, int) and not isinstance(attr, bool) and 100 <= attr < 600:
            code = attr
    if code is not None:
        return code == 429 or 500 <= code < 600
    # Check the whole class hierarchy: aiohttp ServerDisconnectedError / ClientOSError and
    # httpx WriteError only show up as connection/network errors on a parent class.
    for cls in type(exc).__mro__:
        if cls in (TimeoutError, ConnectionError):
            return True
        name = cls.__name__.lower()
        if "timeout" in name or name in _FAILOVER_NAMES:
            return True
        if name.endswith("connectionerror") or name.endswith("connecterror"):
            return True
    return False


def route_call(provs, st, now, call, names=None):
    """Call providers fastest first; 429, 5xx and timeout errors cool that provider and try the
    next at once. Other errors raise. Returns (name, result), or (None, None) when every
    attempted provider failed; st["last_error"] then names the last failover error."""
    names = list(names) if names is not None else order_providers(provs, st, now)
    if isinstance(st, dict):
        st["last_error"] = None
    last_error = None
    for name in names:
        try:
            return name, call(name)
        except Exception as exc:
            if _is_failover(exc):
                st.setdefault("cooldown", {})[name] = now + ROUTE_429_COOLDOWN_S
                last_error = type(exc).__name__
                continue
            raise
    if last_error is not None and isinstance(st, dict):
        st["last_error"] = last_error
    return None, None


def hyper_tick(snap, wake_st, now, queue, workers, room, start, provs, route_st, call,
               workflow=None, report=lambda msg: None, prs=None, plans=None, sigs=None,
               wf_ops=None, checks_for=None, wf_state=None):
    """One hyper-active cycle: wake check, instant dispatch, fast routing, workflow tick.

    Every step is isolated: one failure reports and never skips the others.
    Workflow automation runs every tick without an external lambda when prs and wf_ops are
    given (workflow_auto.run_tick: auto review, safe merge, blocked relaunch). A callable
    `workflow` still overrides it for tests or a custom host. Workflow state lives under
    wake_st["workflow"] unless wf_state is passed.
    """
    wake, wake_error = [], None
    try:
        wake = hyper_wake(snap, wake_st, now, report)
    except Exception as exc:
        wake_error = type(exc).__name__
        _say(report, "WAKE ERROR " + wake_error)
    started, dispatch_error = [], None
    try:
        started = dispatch_open(queue, workers, room, start, now=now)
    except Exception as exc:
        dispatch_error = type(exc).__name__
        _say(report, "DISPATCH ERROR " + dispatch_error)
    order, routed, route_error = [], None, None
    try:
        order = order_providers(provs, route_st, now)
    except Exception as exc:
        route_error = type(exc).__name__
        _say(report, "ROUTE ERROR " + route_error)
    if call and order:
        try:
            routed = route_call(provs, route_st, now, call, names=order)
            if routed == (None, None):
                route_error = (route_st.get("last_error") if isinstance(route_st, dict) else None) or "AllProvidersFailed"
                _say(report, "ROUTE ERROR " + route_error)
        except Exception as exc:
            route_error = type(exc).__name__
            _say(report, "ROUTE ERROR " + route_error)
    elif call and route_error is None:
        # No provider available (down, limited, cooling or none listed): keep the (None, None)
        # route result shape and report it.
        routed = (None, None)
        route_error = "NoHealthyProvider"
        _say(report, "ROUTE ERROR " + route_error)
    workflow_error = None
    try:
        if callable(workflow):
            # An explicit host hook always wins, even when it returns None: never fall through to
            # workflow automation (auto review, safe merge, blocked relaunch) behind its back.
            result = workflow()
        else:
            result = workflow
            if result is None and prs is not None and wf_ops is not None:
                state = wf_state if wf_state is not None else wake_st.setdefault("workflow", {})
                result = wf.run_tick(prs, plans or [], sigs or {}, state, wf_ops, checks_for, now, report=report)
    except Exception as exc:
        if getattr(exc, "_lease_lost", False):
            raise  # a lease-lost abort must stop the tick, never be swallowed
        workflow_error = type(exc).__name__
        result = {"error": workflow_error}
        _say(report, "WORKFLOW ERROR " + workflow_error)
    return {
        "wake": wake,
        "wake_error": wake_error,
        "started": started,
        "dispatch_error": dispatch_error,
        "provider_order": order,
        "routed": routed,
        "route_error": route_error,
        "workflow_error": workflow_error,
        "workflow": result,
        "priority_merge_set": PRIORITY_MERGE_SET,
    }
