"""hermes-wake: hidden 5-minute wake and instant nudge wake for the main chat (staged package).

Phase 2 integration of the staged pieces:
- wake_engine.py: host-agnostic core wake loop (timer, nudges, smart filter, quiet hours,
  double-wake guard, snapshot adapter, prompt builder, hidden-only sink),
- wake_note.py: strict Obsidian wake note module (schema hermes-wake/1),
- collector/: std-only Rust snapshot collector (full watcher field set + coverage checklist),
- staged-diff.patch: full unified diff of what gets installed (11 core seam files + every new
  plugins/hermes-wake file, code and tests) that makes the wake turn invisible (NOT applied).

The plugin has no visible delivery path: CtxHost.inject_hidden only calls
ctx.inject_message(text, hidden=True). An older core without the hidden keyword refuses
instead of posting a visible line. The staged core seam carries hidden end to end (classic
CLI, TUI, gateway keys, origin and keyless paths). Nothing live is changed by this staged package.
"""
from __future__ import annotations

import hashlib
import sys
import threading
import time
from pathlib import Path

_PKG_DIR = Path(__file__).resolve().parent
if str(_PKG_DIR) not in sys.path:
    sys.path.insert(0, str(_PKG_DIR))

import wake_engine as E  # noqa: E402
import wake_note as WN  # noqa: E402

PLUGIN_ID = E.PLUGIN_ID
WAKE_PREFIX = E.WAKE_PREFIX
SILENT = E.SILENT

# Host defaults for the NUC 1 main chat; overridable through ctx.get_config / settings.yaml.
DEFAULTS = dict(E.DEFAULTS, **{
    "wake_note": "C:/Users/skyla/Documents/HermesVault/03-NOTES/HERMES-WAKE-NOTE.md",
    "orch_report": "C:/Users/skyla/Documents/HermesVault/03-NOTES/HERMES-ORCH-REPORT.md",
    "watcher_state": "C:/hermes/home/cache/scratch/mold-polish/WATCH-STATE.json",
    "to_hermes": "C:/hermes/home/cache/scratch/mold-polish/TO-HERMES.md",
    "goals": "C:/hermes/home/GOALS.md",
    "device_status": "C:/AI/shared/jobs/device-router-status.json",
    "router_heartbeat": "C:/AI/device-router/heartbeat.json",
    "cron_jobs": "C:/hermes/home/cron/jobs.json",
    "jobs_md": "C:/Users/skyla/Documents/HermesVault/Hermes/JOBS.md",
    "fleet_md": "C:/hermes/home/memories/FLEET.md",
    "results": "C:/AI/orchestrator-home/orchestrator/RESULTS-FOR-HERMES.md",
    "inbox_dir": "C:/AI/orchestrator-home/orchestrator/inbox",
    "results_dir": "C:/AI/shared/jobs",
    "limits_claude": "C:/Users/skyla/Documents/HermesVault/Hermes/Memory/live/claude-limit-nuc1.txt",
    "limits_opencode": "C:/hermes/home/cache/opencode-limit.txt",
    "collector_bin": str(_PKG_DIR / "collector" / "wake-collector.exe"),
    "nudge_cooldown_seconds": 30, "turn_active_seconds": 45, "interval_seconds": 120, "hyper_proactive": True,
})


MSG_DEDUPE_SECONDS = 10.0
# The gateway hook records the message when it arrives; the LLM hook reuses that id even
# if the message waited longer than the duplicate window (for example behind an active turn).
MSG_PAIR_SECONDS = 300.0

_MSG_RECENT_EVENTS = {}
_MSG_MINT_LOCK = threading.Lock()
_MSG_MINT_SEQ = 0


def _next_msg_mint_seq():
    """Per-process counter so two fresh ids minted in the same millisecond stay unique."""
    global _MSG_MINT_SEQ
    with _MSG_MINT_LOCK:
        _MSG_MINT_SEQ += 1
        return _MSG_MINT_SEQ


def _msg_hash(text):
    return hashlib.sha256(str(text).encode("utf-8", "replace")).hexdigest()[:12]


def _msg_event_id(text, now=None, recent=None, role="gateway", force_new=False):
    """Event id for one Boss message.

    recent maps text hash -> (first_seen_ts, event_id, claimed_ts or None). The gateway
    hook (role="gateway") creates the id and the first LLM hook (role="llm") reuses and
    claims it (pairing window 300 s). A claimed id is reused only within 10 s of its
    claim; a repeat later, or after a repeated gateway receipt, gets a fresh id.
    force_new=True mints a fresh id instead of pairing when the unclaimed gateway id was
    already delivered by the engine, so a new same-text LLM-only message is not lost.
    """
    h = _msg_hash(text)
    now = time.time() if now is None else float(now)
    if recent is None:
        recent = _MSG_RECENT_EVENTS
    hit = recent.get(h)
    if role == "llm" and hit and not force_new:
        claimed_ts = hit[2]
        if claimed_ts is None and (now - hit[0]) < MSG_PAIR_SECONDS:
            # First LLM hook for a gateway receipt: claim the id.
            recent[h] = (hit[0], hit[1], now)
            return hit[1]
        if claimed_ts is not None and (now - claimed_ts) < MSG_DEDUPE_SECONDS:
            # Retry / repeated hook call for the message just claimed.
            return hit[1]
    if role != "llm" and hit and hit[2] is None and (now - hit[0]) < MSG_DEDUPE_SECONDS:
        return hit[1]
    ev = "boss_message:%s:%d:%d" % (h, int(now * 1000), _next_msg_mint_seq())
    recent[h] = (now, ev, now if role == "llm" else None)
    if len(recent) > 64:
        for key in sorted(recent, key=lambda k: recent[k][0])[:len(recent) - 64]:
            recent.pop(key, None)
    return ev


class CtxHost:
    """Only hidden delivery. No visible fallback: an older core without hidden=True refuses."""

    def __init__(self, ctx):
        self.ctx = ctx
        self.refused = 0
        self.last_error = ""

    def inject_hidden(self, text):
        key = getattr(self.ctx, "config", {}).get("session_key") or ""
        self.last_error = ""
        try:
            if key:
                ok = bool(self.ctx.inject_message(text, session_key=key, hidden=True))
            else:
                ok = bool(self.ctx.inject_message(text, hidden=True))
        except TypeError:
            # Core without the hidden seam: refuse cleanly and say why, so the engine can
            # report delivery_failed and retry instead of treating the wake as delivered.
            self.refused += 1
            self.last_error = "core inject_message does not accept hidden=True"
            return False
        except Exception as exc:
            # Any other host error is a refusal too, with its own cause recorded.
            self.refused += 1
            self.last_error = type(exc).__name__
            return False
        if not ok:
            self.refused += 1
            self.last_error = "host did not accept the hidden wake"
        return ok


def _load_cfg(ctx):
    cfg = {}
    for key, default in DEFAULTS.items():
        try:
            value = ctx.get_config(key, default)
        except Exception:
            value = default
        cfg[key] = value if value is not None else default
    return cfg


def make_sink(host):
    def sink(prompt, meta):
        # Hidden-only guard: a non-hidden meta is refused and nothing is posted.
        if not isinstance(meta, dict) or meta.get("hidden") is not True:
            return False
        return host.inject_hidden(prompt)
    sink.host = host
    return sink


def register(ctx):
    cfg = _load_cfg(ctx)
    host = CtxHost(ctx)
    sink = make_sink(host)
    state_dir = None
    try:
        state_dir = str(ctx.state.data_dir)
    except Exception:
        pass
    state_path = str(Path(state_dir) / "wake-state.json") if state_dir else None
    engine = E.WakeEngine(sink, cfg=cfg, note_module=WN, state_path=state_path)
    engine.config = cfg
    # Startup must not wait on the baseline: prime() can read the wake note, run the
    # collector binary (network gh call, up to collector_timeout_s) and scan the
    # results folder. Hooks register first; the wake loop primes on its first poll
    # (poll() calls prime() while baseline_done is false) in the background thread.
    # The cheap nudge baseline (inbox listing and RESULTS headings) is still captured
    # here, so a handoff that arrives during the background prime is not absorbed.
    try:
        engine.prime_nudges()
    except Exception as exc:
        # Never swallow silently: prime() will re-prime the nudge source and report the fallback.
        engine.nudge_prime_error = f"{type(exc).__name__}: {exc}"

    recent_messages = {}

    def _llm_event_id(text, same_gateway=False):
        # An unclaimed gateway receipt pairs with this LLM call. A gateway LLM hook
        # (host platform is the adapter name: slack/telegram/discord/..., while local CLI
        # and local platform are mapped to "cli") is the same message the gateway hook
        # recorded, so it always reuses that id and the guard drops the second nudge
        # regardless of turn timing. A local CLI message whose gateway receipt was never
        # claimed: if the engine already delivered that gateway event, this may be a new
        # same-text message whose gateway hook never ran (must not be lost), so mint a fresh id.
        hit = recent_messages.get(_msg_hash(text))
        force_new = False
        if not same_gateway:
            guard = getattr(engine, "guard", None)
            if hit and hit[2] is None and guard is not None:
                try:
                    force_new = bool(guard.is_seen(hit[1]))
                except Exception:
                    force_new = False
        return _msg_event_id(text, recent=recent_messages, role="llm", force_new=force_new)

    def pre_llm_call(user_message=None, platform=None, **_kw):
        try:
            text = user_message if isinstance(user_message, str) else ""
            if text and not text.lstrip().startswith(WAKE_PREFIX) and platform not in ("subagent", "cron"):
                engine.set_turn_active(True)
                same_gateway = bool(platform) and platform not in ("cli", "local", "subagent", "cron")
                engine.nudge(_llm_event_id(text, same_gateway=same_gateway), "boss message")
        except Exception:
            pass
        return None

    def pre_gateway_dispatch(event=None, **_kw):
        try:
            text = getattr(event, "text", None) if event is not None else None
            if isinstance(text, str) and text.strip() and not text.lstrip().startswith(WAKE_PREFIX):
                engine.nudge(_msg_event_id(text, recent=recent_messages), "boss message")
        except Exception:
            pass
        return None

    def on_session_start(**_kw):
        return None

    def on_session_end(**_kw):
        return None

    for name, cb in (("pre_llm_call", pre_llm_call), ("pre_gateway_dispatch", pre_gateway_dispatch),
                     ("on_session_start", on_session_start), ("on_session_end", on_session_end)):
        try:
            ctx.register_hook(name, cb)
        except Exception:
            pass

    stop = threading.Event()

    def loop():
        while not stop.is_set():
            try:
                engine.poll()  # first pass primes the baseline; later passes poll nudges and the timer
            except Exception:
                pass
            stop.wait(float(cfg.get("nudge_poll_seconds", 2.0)))

    try:
        from agent.memory_provider import spawn_context_thread
        thread = spawn_context_thread(loop, name="hermes-wake")
    except Exception:
        thread = threading.Thread(target=loop, name="hermes-wake", daemon=True)
    thread.start()
    try:
        ctx.on_unload(stop.set)
    except Exception:
        pass
    return {"engine": engine, "host": host, "sink": sink, "stop": stop, "thread": thread}


__all__ = ["DEFAULTS", "CtxHost", "register", "make_sink", "PLUGIN_ID", "WAKE_PREFIX", "SILENT"]
