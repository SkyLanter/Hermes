"""Model routing for Boss-named models (Claude / ChatGPT).

When Boss's goal or brief names a Claude model (Claude, Opus, Sonnet, Haiku),
the work must run through the Claude Code CLI on the Claude subscription.
When it names a ChatGPT/OpenAI model (ChatGPT, GPT, Codex, OpenAI), it must
run through the Codex CLI on the ChatGPT subscription. Never silently fall
back to DeepSeek V4.1 Flash 1214 workers.

The route is carried on the brief as two header lines:

    model_route: claude-cli | codex-cli | none
    model_route_model: <model alias or id>

An explicit ``model_route: none`` header wins over detection (for meta jobs
that talk about Claude or ChatGPT without asking to run on one).
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from pathlib import Path

try:  # reviewer_slot lives beside this file and owns the canonical model helpers
    import reviewer_slot as _rs
except Exception:  # pragma: no cover - keep this module importable on its own
    _rs = None

CLAUDE_PROVIDER = "claude-cli"
CODEX_PROVIDER = "codex-cli"
PROVIDERS = (CLAUDE_PROVIDER, CODEX_PROVIDER)
DEFAULT_MODEL = {CLAUDE_PROVIDER: "opus", CODEX_PROVIDER: "codex"}
DEFAULT_CLI = {CLAUDE_PROVIDER: "claude", CODEX_PROVIDER: "codex"}

# A model mention must not be glued to a path or a longer word.
_CLAUDE_MENTION_RE = re.compile(
    r"(?i)(?<![a-z0-9_./\\-])(claude(?:\s+code)?|opus|sonnet|haiku)(?:[-\s]?(\d+(?:[.-]\d+)*))?(?![a-z0-9])"
)
_CODEX_MENTION_RE = re.compile(
    r"(?i)(?<![a-z0-9_./\\-])(chat\s*gpt|openai|gpt(?:[-\s]?\d[\w.-]*)?|codex)(?![a-z0-9])"
)
_NEGATION_RE = re.compile(
    r"(?i)\b(?:not|no|never|don'?t|do\s+not|without|instead\s+of|rather\s+than|avoid|"
    r"stop\s+using|isn'?t|aren'?t|won'?t)\b"
)
_HEADER_RE = re.compile(r"(?im)^\s*model_route\s*:\s*([a-z0-9._-]+)\s*$")
_HEADER_MODEL_RE = re.compile(r"(?im)^\s*model_route_model\s*:\s*([a-z0-9._-]+)\s*$")


class ModelRouteError(RuntimeError):
    """The named model did not run. Never fall back silently to DeepSeek workers."""


def _negated(text: str, start: int) -> bool:
    window = text[max(0, start - 48):start]
    # Only the same clause counts: a negation before a comma/but/and does not
    # reach the model named after it ("do not use Claude, use ChatGPT").
    window = re.split(r"[,;.\n]|\bbut\b|\band\b", window)[-1]
    return bool(_NEGATION_RE.search(window))


def _claude_model(matched: str, version: str | None) -> str:
    raw = " ".join(matched.split()).lower()
    if raw in ("claude", "claude code"):
        return DEFAULT_MODEL[CLAUDE_PROVIDER]
    token = raw + ((" " + version) if version else "")
    if _rs is not None:
        try:
            m = _rs.model_of(token)
            if m:
                return m
        except Exception:
            pass
    if version:
        return "claude-" + raw.replace(" ", "-") + "-" + version.replace(".", "-")
    return raw


def _codex_model(matched: str) -> str:
    raw = " ".join(matched.split()).lower()
    if raw in ("chatgpt", "chat gpt", "openai", "gpt", "codex"):
        return DEFAULT_MODEL[CODEX_PROVIDER]
    return raw.replace(" ", "-")


def _mentions(text: str):
    claude, codex = [], []
    for m in _CLAUDE_MENTION_RE.finditer(text):
        if _negated(text, m.start()):
            continue
        claude.append({"named": m.group(0), "model": _claude_model(m.group(1), m.group(2)),
                       "at": m.start()})
    for m in _CODEX_MENTION_RE.finditer(text):
        if _negated(text, m.start()):
            continue
        codex.append({"named": m.group(0), "model": _codex_model(m.group(1)), "at": m.start()})
    return claude, codex


def _route(provider: str, model: str, named: str) -> dict:
    return {"family": "claude" if provider == CLAUDE_PROVIDER else "chatgpt",
            "provider": provider, "model": model or DEFAULT_MODEL[provider],
            "named": named, "cli": DEFAULT_CLI[provider]}


def detect_model_route(*texts) -> dict | None:
    """Return the model route named in the given texts, or None.

    Raises ModelRouteError when both a Claude and a ChatGPT model are named
    without one being negated: guessing would silently pick the wrong model.
    """
    text = "\n".join(str(t) for t in texts if t)
    if not text.strip():
        return None
    # Explicit header wins over detection.
    hm = _HEADER_RE.search(text)
    if hm:
        val = hm.group(1).lower()
        if val == "none":
            return None
        if val in PROVIDERS:
            mm = _HEADER_MODEL_RE.search(text)
            model = mm.group(1) if mm else DEFAULT_MODEL[val]
            return _route(val, model, val)
        raise ModelRouteError(f"unknown model_route header value {val!r}")
    claude, codex = _mentions(text)
    if claude and codex:
        raise ModelRouteError(
            "both a Claude model and a ChatGPT model are named "
            f"({claude[0]['named']!r} and {codex[0]['named']!r}); "
            "name one model or add 'model_route: none'")
    if claude:
        # Prefer the most specific mention (versioned or a named family over bare 'claude').
        best = max(claude, key=lambda x: (bool(re.search(r"\d", x["named"])),
                                          x["model"] != DEFAULT_MODEL[CLAUDE_PROVIDER],
                                          -x["at"]))
        return _route(CLAUDE_PROVIDER, best["model"], best["named"])
    if codex:
        best = max(codex, key=lambda x: (x["model"] != DEFAULT_MODEL[CODEX_PROVIDER], -x["at"]))
        return _route(CODEX_PROVIDER, best["model"], best["named"])
    return None


def route_header_lines(route: dict | None) -> list[str]:
    """Brief header lines that carry the route to the dispatcher."""
    if not route:
        return []
    return [f"model_route: {route['provider']}", f"model_route_model: {route.get('model') or DEFAULT_MODEL[route['provider']]}"]


def parse_route_header(text: str) -> dict | None:
    """Read the model_route header from a brief. None when absent or 'none'."""
    hm = _HEADER_RE.search(text or "")
    if not hm:
        return None
    val = hm.group(1).lower()
    if val == "none":
        return None
    if val not in PROVIDERS:
        return {"error": f"unknown model_route header value {val!r}", "provider": val}
    mm = _HEADER_MODEL_RE.search(text or "")
    model = mm.group(1) if mm else DEFAULT_MODEL[val]
    return _route(val, model, val)


def route_command(route: dict, prompt: str, cli: str | None = None, mode: str = "work"):
    """Build (argv, stdin_text) for the named CLI.

    mode='work' lets the CLI edit files in its working directory.
    mode='review' is read-only (used by tests and review-style checks).
    """
    prov = (route or {}).get("provider")
    if prov not in PROVIDERS:
        raise ModelRouteError(f"no supported model route: {route!r}")
    model = route.get("model") or DEFAULT_MODEL[prov]
    exe = cli or route.get("cli") or DEFAULT_CLI[prov]
    if prov == CLAUDE_PROVIDER:
        alias = _rs.claude_alias(model) if _rs is not None else model
        argv = [exe, "-p", "--model", str(alias)]
        if mode == "review":
            argv += ["--tools", "", "--strict-mcp-config", "--no-session-persistence"]
        else:
            argv += ["--permission-mode", "acceptEdits"]
        return argv, prompt
    # codex-cli
    argv = [exe, "exec", "--skip-git-repo-check"]
    if mode == "review":
        argv += ["--sandbox", "read-only"]
    else:
        # Non-interactive work: approval requests go to the automatic reviewer
        # (workspace-write) instead of being rejected as needing a human.
        argv += ["--approve-for-me"]
    if model and model not in ("codex", "chatgpt", "openai"):
        argv += ["-m", str(model)]
    argv.append("-")
    return argv, prompt


def _resolve_cli(exe: str) -> str | None:
    if os.path.isfile(exe):
        return exe
    return shutil.which(exe)


def run_routed_job(route: dict, prompt: str, workdir: str | None = None,
                   runner=None, cli: str | None = None, timeout: int = 1800,
                   mode: str = "work") -> dict:
    """Run the named CLI and return evidence of what actually ran.

    The evidence records the requested provider/model, the exact command, the
    resolved CLI path, the exit code and which provider actually ran. It never
    substitutes a DeepSeek worker.
    """
    argv, stdin_text = route_command(route, prompt, cli=cli, mode=mode)
    exe = argv[0]
    resolved = _resolve_cli(exe)
    if resolved and os.name == "nt" and resolved.lower().endswith((".cmd", ".bat")):
        # Windows cannot CreateProcess a .cmd shim (codex.CMD) directly.
        argv = ["cmd", "/c", resolved] + argv[1:]
    evidence = {
        "requested_provider": route.get("provider"),
        "requested_model": route.get("model") or DEFAULT_MODEL.get(route.get("provider")),
        "command": argv,
        "cli_path": resolved,
        "ran_provider": None,
        "exit_code": None,
        "started_at": time.time(),
        "ended_at": None,
        "stdout": "",
        "stderr": "",
    }
    if not resolved:
        evidence["error"] = f"{route.get('provider')} CLI not found: {exe!r}"
        evidence["ended_at"] = time.time()
        return evidence
    run = runner or subprocess.run
    try:
        proc = run(argv, input=stdin_text, capture_output=True, text=True,
                   timeout=timeout, cwd=workdir)
    except Exception as exc:  # timeout, missing binary, permission, ...
        evidence["error"] = f"{type(exc).__name__}: {exc}"
        evidence["ended_at"] = time.time()
        return evidence
    evidence["exit_code"] = getattr(proc, "returncode", None)
    evidence["stdout"] = getattr(proc, "stdout", "") or ""
    evidence["stderr"] = getattr(proc, "stderr", "") or ""
    # The named CLI really started and returned: record which provider ran.
    evidence["ran_provider"] = route.get("provider")
    evidence["ended_at"] = time.time()
    return evidence


def verify_evidence(route: dict, evidence: dict) -> bool:
    """True only when the named CLI actually ran and succeeded.

    Raises ModelRouteError with a loud reason otherwise. This is the check
    that stops a named-model job from passing on a DeepSeek worker run.
    """
    want = (route or {}).get("provider")
    if not evidence or not isinstance(evidence, dict):
        raise ModelRouteError(f"no model-route evidence for {want!r}")
    if evidence.get("error"):
        raise ModelRouteError(f"named model {want!r} did not run: {evidence['error']}")
    if evidence.get("requested_provider") != want:
        raise ModelRouteError(
            f"model route mismatch: requested {want!r}, evidence says {evidence.get('requested_provider')!r}")
    ran = evidence.get("ran_provider")
    if ran != want:
        raise ModelRouteError(
            f"silent fallback: requested {want!r} but {ran!r} ran")
    if not evidence.get("cli_path"):
        raise ModelRouteError(f"named model {want!r} did not run: no CLI path recorded")
    if evidence.get("exit_code") != 0:
        raise ModelRouteError(
            f"named model {want!r} CLI exited {evidence.get('exit_code')!r}")
    return True


def evidence_summary(evidence: dict) -> str:
    """One short line for result.md / status.json."""
    cmd = " ".join(str(a) for a in (evidence.get("command") or []))
    return (f"requested={evidence.get('requested_provider')} "
            f"model={evidence.get('requested_model')} "
            f"ran={evidence.get('ran_provider')} "
            f"exit={evidence.get('exit_code')} "
            f"cli={evidence.get('cli_path')} "
            f"command={cmd}")
