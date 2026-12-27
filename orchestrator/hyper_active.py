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
import time

try:
    from . import workflow_auto as wf
except ImportError:  # imported flat, the way orchestrator.py loads its siblings
    import workflow_auto as wf

PRIORITY_MERGE_SET = wf.PRIORITY_MERGE_SET
WAKE_DEDUPE_S = 86400
ROUTE_429_COOLDOWN_S = 60
VOLATILE_KEYS = frozenset({"ts", "time", "updated", "checked_at", "at"})
RESTRICTED_HOSTS = wf.RESTRICTED_HOSTS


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


def dispatch_open(queue, workers, room, start, now=None):
    """Start queued items on permitted workers. A failing start moves the item to the back
    with a growing cooldown: never blocks the queue, never lost."""
    now = time.time() if now is None else now
    started = []
    for worker in workers:
        if not isinstance(worker, dict):
            continue
        ids = [worker.get(k) for k in wf.IDENTITY_FIELDS if worker.get(k) not in (None, "")]
        if not (worker.get("host") or worker.get("name")) or not ids or not all(wf.host_allowed(x) for x in ids):
            continue  # NUC 1, Scar, Acer or unknown hosts never get work
        host = worker.get("host") or worker.get("name")
        try:
            left = int(room(worker))
        except Exception:
            continue
        tries = len(queue)
        while left > 0 and queue and tries > 0:
            tries -= 1
            item = queue[0]
            if not isinstance(item, dict) or _num(item.get("retry_at")) > now:
                queue.append(queue.pop(0))
                continue
            try:
                start(host, item)
            except Exception:
                item["retries"] = int(_num(item.get("retries"))) + 1
                item["retry_at"] = now + min(30 * 2 ** item["retries"], 600)
                queue.append(queue.pop(0))
                continue
            queue.pop(0)
            started.append((host, item.get("id") or item.get("stem")))
            left -= 1
    return started


def order_providers(provs, st, now):
    """Healthy provider names, fastest first. Limited, down and cooling providers are skipped."""
    cooldown = st.setdefault("cooldown", {})
    healthy = [p for p in provs if isinstance(p, dict) and p.get("name")
               and not p.get("limited") and not p.get("down") and p.get("ok") is not False
               and _num(cooldown.get(p.get("name"), 0)) <= now]
    healthy.sort(key=lambda p: (_num(p.get("latency_ms"), 1e9), p["name"]))
    return [p["name"] for p in healthy]


def _is_429(exc):
    for obj in (exc, getattr(exc, "response", None)):
        for attr in ("status", "status_code"):
            val = getattr(obj, attr, None)
            if isinstance(val, int):
                return val
    return None


def route_call(provs, st, now, call, names=None):
    """Call providers fastest first; 429, 5xx and timeout errors cool that provider and try the
    next at once. Other errors raise. Returns (name, result) or (None, None)."""
    names = list(names) if names is not None else order_providers(provs, st, now)
    for name in names:
        try:
            return name, call(name)
        except Exception as exc:
            code = _is_429(exc)
            if (code == 429 or (code is not None and 500 <= code < 600)
                    or isinstance(exc, (TimeoutError, ConnectionError)) or "timeout" in type(exc).__name__.lower()):
                st.setdefault("cooldown", {})[name] = now + ROUTE_429_COOLDOWN_S
                continue
            raise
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
    started = []
    try:
        started = dispatch_open(queue, workers, room, start, now)
    except Exception as exc:
        _say(report, "DISPATCH ERROR " + type(exc).__name__)
    order, routed, route_error = [], None, None
    try:
        order = order_providers(provs, route_st, now)
    except Exception as exc:
        route_error = type(exc).__name__
        _say(report, "ROUTE ERROR " + route_error)
    if call and order:
        try:
            routed = route_call(provs, route_st, now, call, names=order)
        except Exception as exc:
            route_error = type(exc).__name__
            _say(report, "ROUTE ERROR " + route_error)
    workflow_error = None
    try:
        result = workflow() if callable(workflow) else workflow
        if result is None and prs is not None and wf_ops is not None:
            state = wf_state if wf_state is not None else wake_st.setdefault("workflow", {})
            result = wf.run_tick(prs, plans or [], sigs or {}, state, wf_ops, checks_for, now)
    except Exception as exc:
        workflow_error = type(exc).__name__
        result = {"error": workflow_error}
        _say(report, "WORKFLOW ERROR " + workflow_error)
    return {
        "wake": wake,
        "wake_error": wake_error,
        "started": started,
        "provider_order": order,
        "routed": routed,
        "route_error": route_error,
        "workflow_error": workflow_error,
        "workflow": result,
        "priority_merge_set": PRIORITY_MERGE_SET,
    }
