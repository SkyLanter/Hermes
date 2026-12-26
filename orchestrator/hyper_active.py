"""Hyper active main chat + orchestrator helpers (PR #20).

Four behaviors, all composed by hyper_tick so a host loop calls one function per cycle:
- hyper_wake: report a real change in the host snapshot at once, dedupe for 24h, silent when unchanged.
- dispatch_open: start queued work on any worker with room, no avoid lock, one item at a time.
- order_providers / route_call: fastest healthy provider first, fast failover on 429 with a short cooldown.
- workflow automation: workflow_auto.run_tick (auto review, safe priority merge, blocked relaunch).

All functions are pure over the state dicts passed in; no threads, no live writes, no network.
"""
import hashlib
import json

try:
    from . import workflow_auto as wf
except ImportError:  # imported flat, the way orchestrator.py loads its siblings
    import workflow_auto as wf

PRIORITY_MERGE_SET = wf.PRIORITY_MERGE_SET
WAKE_DEDUPE_S = 86400
ROUTE_429_COOLDOWN_S = 60
VOLATILE_KEYS = frozenset({"ts", "time", "updated", "checked_at", "at"})
RESTRICTED_HOSTS = wf.RESTRICTED_HOSTS


def _norm(obj):
    """Strip volatile keys at any depth and sort dict keys so a hash is stable."""
    if isinstance(obj, dict):
        return {k: _norm(v) for k, v in sorted(obj.items()) if k not in VOLATILE_KEYS}
    if isinstance(obj, list):
        return [_norm(v) for v in obj]
    return obj


def _sig(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:16]


def hyper_wake(snap, st, now, report=lambda msg: None):
    """Return the keys whose value really changed since the last call.

    The first call records a baseline and reports nothing. After that, a new key, a removed key
    or a changed value reports the key once; the same key+value pair is silent for 24h.
    """
    seen = st.setdefault("seen", {})
    sigs = st.setdefault("sig", {})
    for tag, at in list(seen.items()):
        if now - float(at) >= WAKE_DEDUPE_S:
            del seen[tag]

    snap = _norm(snap)
    new_sigs = {k: _sig(v) for k, v in snap.items()}
    # A fresh state records a baseline; an older state that already has sigs/seen is live.
    baseline = not st.get("initialized") and not st.get("sig") and not st.get("seen")
    changed = []
    for key in sorted(set(sigs) | set(new_sigs)):
        old, new = sigs.get(key), new_sigs.get(key)
        if old == new:
            continue
        if new is None:
            del sigs[key]
        else:
            sigs[key] = new
        if baseline:
            continue
        tag = key + ":" + str(new)
        if tag in seen:
            continue
        seen[tag] = now
        changed.append(key)
        report("CHANGE " + key)
    st["initialized"] = True
    return changed


def dispatch_open(queue, workers, room, start):
    """Start queued items while workers have room. Ignore any avoid mark.

    If start() raises, the item goes back to the front of the queue and that worker is skipped
    for this cycle so no item is lost.
    """
    started = []
    for worker in workers:
        if not isinstance(worker, dict):
            continue
        host = worker.get("host") or worker.get("name")
        if wf.is_restricted_host(host):
            continue  # NUC 1, the Scar and the Acer never get dispatched work
        try:
            left = int(room(worker))
        except Exception:
            continue
        while left > 0 and queue:
            item = queue[0]
            try:
                start(host, item)
            except Exception:
                break
            queue.pop(0)
            started.append((host, item.get("id") or item.get("stem")))
            left -= 1
    return started


def order_providers(provs, st, now):
    """Healthy provider names, fastest first. Limited providers and active 429 cooldowns are skipped."""
    cooldown = st.setdefault("cooldown", {})
    healthy = [p for p in provs
               if not p.get("limited") and float(cooldown.get(p["name"], 0)) <= now]
    healthy.sort(key=lambda p: (float(p.get("latency_ms", 1e9)), p["name"]))
    return [p["name"] for p in healthy]


def _is_429(exc):
    return (getattr(exc, "status", None) or getattr(exc, "status_code", None)) == 429


def route_call(provs, st, now, call, names=None):
    """Call providers in fast-first order. A 429 puts that provider on cooldown and tries the next.

    Returns (provider_name, result), or (None, None) when every provider is limited or cooling down.
    Any error other than 429 is raised here; hyper_tick catches it, reports ROUTE ERROR and continues.
    """
    names = list(names) if names is not None else order_providers(provs, st, now)
    for name in names:
        try:
            return name, call(name)
        except Exception as exc:
            if _is_429(exc):
                st.setdefault("cooldown", {})[name] = now + ROUTE_429_COOLDOWN_S
                continue
            raise
    return None, None


def hyper_tick(snap, wake_st, now, queue, workers, room, start, provs, route_st, call,
               workflow=None, report=lambda msg: None, prs=None, plans=None, sigs=None,
               wf_ops=None, checks_for=None, wf_state=None):
    """One hyper-active cycle: wake check, instant dispatch, fast routing, workflow tick.

    Workflow automation runs every tick without an external lambda when prs and wf_ops are
    given (workflow_auto.run_tick: auto review, safe merge, blocked relaunch). A callable
    `workflow` still overrides it for tests or a custom host. Workflow state lives under
    wake_st["workflow"] unless wf_state is passed.
    """
    wake = hyper_wake(snap, wake_st, now, report)
    started = dispatch_open(queue, workers, room, start)
    order = order_providers(provs, route_st, now)
    routed, route_error = None, None
    if call:
        try:
            routed = route_call(provs, route_st, now, call, names=order)
        except Exception as exc:
            route_error = type(exc).__name__
            report("ROUTE ERROR " + route_error)
    workflow_error = None
    try:
        result = workflow() if callable(workflow) else workflow
        if result is None and prs is not None and wf_ops is not None:
            state = wf_state if wf_state is not None else wake_st.setdefault("workflow", {})
            result = wf.run_tick(prs, plans or [], sigs or {}, state, wf_ops, checks_for, now)
    except Exception as exc:
        workflow_error = type(exc).__name__
        result = {"error": workflow_error}
        report("WORKFLOW ERROR " + workflow_error)
    return {
        "wake": wake,
        "started": started,
        "provider_order": order,
        "routed": routed,
        "route_error": route_error,
        "workflow_error": workflow_error,
        "workflow": result,
        "priority_merge_set": PRIORITY_MERGE_SET,
    }
