"""Hyper active main chat + orchestrator helpers (PR #20).

Four behaviors, all composed by hyper_tick so a host loop calls one function per cycle:
- hyper_wake: report every real change in the host snapshot at once, silent when unchanged.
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

    The first call records a baseline and reports nothing. After that, every key whose value
    is new, changed or removed is reported at once, every time it changes. Unchanged keys
    stay silent (same signature as the last call).
    """
    sigs = st.setdefault("sig", {})
    snap = _norm(snap)
    new_sigs = {k: _sig(v) for k, v in snap.items()}
    # A fresh state records a baseline; an older state that already has sigs is live.
    baseline = not st.get("initialized") and not sigs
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
        changed.append(key)
        report(("GONE " if new is None else "CHANGE ") + key)
    st["initialized"] = True
    return changed


def dispatch_open(queue, workers, room, start, log=None):
    """Start queued items while workers have room. Ignore any avoid mark.

    A non-dict queue item is skipped and reported, never started. If start() raises, the item is
    kept and deferred to the end of the queue so later items still start on this pass, and the
    failure is reported through log() when one is given.
    """
    started = []
    carry = []  # items that failed on an earlier worker, still to try on the next one
    for worker in workers:
        if not isinstance(worker, dict):
            continue
        # Check every identity field; a worker with no known host, or any restricted one, is refused.
        names = [str(worker[k]) for k in ("host", "name", "device", "machine", "target") if worker.get(k)]
        if not names or any(wf.is_restricted_host(n) for n in names):
            continue  # NUC 1, the Scar and the Acer never get dispatched work
        host = names[0]
        try:
            left = int(room(worker))  # room is read once per worker per pass
        except Exception:
            continue
        if carry:
            queue.extend(carry)
            carry = []
        failed_here = []
        while left > 0 and queue:
            item = queue.pop(0)
            if not isinstance(item, dict):
                if log:
                    log(f"DISPATCH SKIP non-dict item {type(item).__name__}")
                continue
            try:
                start(host, item)
            except Exception as exc:
                if log:
                    log(f"DISPATCH ERROR {host} {type(exc).__name__}")
                failed_here.append(item)  # later items proceed and the next worker may take it
                continue
            started.append((host, item.get("id") or item.get("stem")))
            left -= 1
        if failed_here:
            carry = failed_here
    if carry:
        queue.extend(carry)
    return started


def order_providers(provs, st, now):
    """Healthy provider names, fastest first. Limited providers and active 429 cooldowns are skipped."""
    cooldown = st.setdefault("cooldown", {})
    healthy = []
    for p in provs or []:
        if not isinstance(p, dict) or not p.get("name") or p.get("limited"):
            continue
        try:
            until = float(cooldown.get(p["name"], 0))
            latency = float(p.get("latency_ms", 1e9))
        except (TypeError, ValueError):
            continue
        if until <= now:
            healthy.append((latency, str(p["name"])))
    healthy.sort()
    return [name for _, name in healthy]


def _is_429(exc):
    resp = getattr(exc, "response", None)
    return (getattr(exc, "status", None) or getattr(exc, "status_code", None)
            or getattr(resp, "status_code", None)) == 429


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
    started = dispatch_open(queue, workers, room, start, log=report)
    order, routed, route_error = [], None, None
    try:
        order = order_providers(provs, route_st, now)
        if call:
            routed = route_call(provs, route_st, now, call, names=order)
    except Exception as exc:
        route_error = type(exc).__name__
        report("ROUTE ERROR " + route_error)
    workflow_error = None
    try:
        if callable(workflow):
            result = workflow()  # an explicit host hook always wins, even when it returns None
        elif prs is not None and wf_ops is not None:
            state = wf_state if wf_state is not None else wake_st.setdefault("workflow", {})
            result = wf.run_tick(prs, plans or [], sigs or {}, state, wf_ops, checks_for, now, report=report)
        else:
            result = workflow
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
