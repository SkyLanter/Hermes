#!/usr/bin/env python3
"""Reviewer slot switch (PREBUILD, staged only, not installed).

    reviewer_slot.py [--config PATH] status | on | off
    reviewer_slot.py [--config PATH] set --model M [--provider P] [--cli PATH]
    reviewer_slot.py [--config PATH] say "use DeepSeek on opencode-go as reviewer"

Every command prints exactly one line. --config defaults to reviewer.json beside this script.
Exit 0 ok, 1 settings file problem, 2 not understood / bad arguments (nothing changed).
Python on purpose (not Rust): it sits beside the Python orchestrator and reuses its file conventions.
Feed `say` only with Boss's own message, never worker, bot or reviewer text.
"""
import argparse, datetime, json, os, re, shutil, sys, tempfile, time
from contextlib import contextmanager
from pathlib import Path

CLAUDE_EXE = r"C:\Users\skyla\.local\bin\claude.exe"
DEFAULT = {"enabled": False, "model": "opus", "provider": "claude-cli", "cli": CLAUDE_EXE, "fallback_model": None,
           "auto_review_scope": "code-pr-tuning", "when_limit_hit": "queue-until-reset", "max_fix_rounds": 3,
           "updated_at": "2026-12-25T00:00:00-08:00", "updated_by": "prebuild-default"}

PROVIDER_ALIASES = {
    "claude cli": "claude-cli", "claude-cli": "claude-cli", "claude code": "claude-cli", "claude": "claude-cli",
    "codex cli": "codex-cli", "codex-cli": "codex-cli",
    "opencode-go": "opencode-go", "opencode go": "opencode-go", "opencodego": "opencode-go",
    "commandcode": "commandcode", "command code": "commandcode",
    "openkodo": "custom:openkodo", "custom:openkodo": "custom:openkodo",
    "vercel": "custom:vercel", "custom:vercel": "custom:vercel",
}
# Short names accepted only after "on/via/with", so a bare "use codex" stays a model pick.
PAIR_ALIASES = {"codex": "codex-cli", "openkodo": "custom:openkodo", "opencode": "opencode-go"}
PROVIDER_NAMES = {"claude-cli": "Claude CLI", "codex-cli": "Codex CLI",
                  "custom:openkodo": "OpenKodo", "custom:vercel": "Vercel"}
PROVEN = ("claude-cli", "codex-cli", "custom:openkodo", "opencode-go", "commandcode", "custom:vercel")
# Providers the runner can drive tool-free: claude -p --tools "", codex exec --sandbox read-only,
# and hermes chat with a --query-file prompt for the rest.
CANT = " It can't review yet, so jobs will be held."
BY_ALLOWED = ("boss", "cli", "hermes", "prebuild-default")
MODEL_NAMES = {"opus": "Opus", "sonnet": "Sonnet", "haiku": "Haiku", "fable": "Fable", "codex": "Codex",
               "deepseek": "DeepSeek"}
CLAUDE_RE = re.compile(r"^(?:(?:opus|sonnet|haiku|fable)(?:-\d+(?:[.-]\d+)*)?|claude-[a-z0-9.-]+)$", re.IGNORECASE)
CLAUDE_ALIAS_RE = re.compile(r"^(opus|sonnet|haiku|fable)(?:-(\d+(?:[.-]\d+)*))?(?![a-z])", re.IGNORECASE)
CODEX_RE = re.compile(r"^(?:codex|gpt-?[a-z0-9.-]*|o[34][a-z0-9.-]*)$")
VERSIONED_RE = re.compile(r"^(?:claude[ -])?(opus|sonnet|haiku|fable)[ -]?(\d+(?:[.-]\d+)*)$")
SCOPES = ("code-pr-tuning", "all")
LIMIT_MODES = ("queue-until-reset", "fallback-if-boss-allowed")
FAMILY_RE = re.compile(r"^(?:opus|sonnet|haiku|fable|claude|codex|gpt|o[34]|deepseek|kimi|qwen|glm|gemini|grok|llama|"
                       r"mistral|minimax)(?![a-z])")
ID_RE = re.compile(r"^[a-z0-9][a-z0-9._:/-]{0,79}$")
# The only words allowed after the first one in a spoken model name ("deepseek v4.1 flash")
VARIANTS = ("flash", "pro", "mini", "max", "turbo", "coder", "chat")
VERSION_WORD_RE = re.compile(r"^[a-z]?\d+(?:\.\d+)*[a-z]?$")


def provider_of(text):
    t = " ".join(text.split())
    if t in PROVIDER_ALIASES:
        return PROVIDER_ALIASES[t]
    return t if re.fullmatch(r"custom:[a-z0-9._-]+", t) else None


def model_of(text):
    """A model alias/id, or None when the words do not look like a model."""
    t = " ".join(text.split())
    v = VERSIONED_RE.match(t)
    if v:  # "opus 4.5" -> claude-opus-4-5, so it stays on the Claude CLI
        return f"claude-{v.group(1)}-{v.group(2).replace('.', '-')}"
    t = re.sub(r"^(?:claude )?(opus|sonnet|haiku|fable)$", r"\1", t)
    words = t.replace("deep seek", "deepseek").split(" ")
    # Never join a sentence into a model name. Claude names with more words were handled above.
    if len(words) > 1 and (words[0].startswith(("opus", "sonnet", "haiku", "fable", "claude"))
                           or not all(w in VARIANTS or VERSION_WORD_RE.match(w) for w in words[1:])):
        return None
    t = "-".join(words)
    return t if ID_RE.match(t) and FAMILY_RE.match(t) else None


def cli_for(provider):
    return {"claude-cli": CLAUDE_EXE, "codex-cli": "codex"}.get(provider, "hermes")


def default_model(provider):
    """Model to pair with a provider when the current one does not fit."""
    return {"claude-cli": "opus", "codex-cli": "codex"}.get(provider, "deepseek-v4.1-flash-1214")


def claude_alias(model):
    """Claude CLI model id: a bare alias stays, a versioned short name keeps its version
    as a full id (opus-4.5 -> claude-opus-4-5), other and full ids pass through unchanged."""
    m = CLAUDE_ALIAS_RE.match(str(model or "").lower())
    if not m:
        return model
    if not m.group(2):
        return m.group(1)
    return "claude-" + m.group(1) + "-" + m.group(2).replace(".", "-")


def is_claude_model(model):
    """True for any Opus/Sonnet/Haiku/Fable/claude-* name, including provider-prefixed ids
    (anthropic/claude-opus-5.6), suffixed variants (claude-opus-5.6:thinking), dot-prefixed
    ids (anthropic.claude-opus-5-6) and versionless aliases (opus-latest)."""
    m = str(model or "").strip().lower()
    if CLAUDE_RE.match(m):
        return True
    for part in re.split(r"[/:.]+", m):
        if not part:
            continue
        if CLAUDE_RE.match(part):
            return True
        if re.match(r"^(?:opus|sonnet|haiku|fable|claude)(?![a-z])", part):
            return True
    return False


# Bare alias ids mapped to the alias the Claude CLI accepts for --model.
# Evidence: `claude --help` (Claude Code 2.1.358) says "Use an alias for the latest model
# (e.g. 'fable', 'opus', or 'sonnet') or a model's full name", so opus, sonnet, haiku and
# fable are all valid CLI aliases. Bare "claude" and "claude-latest" are not CLI aliases;
# they resolve to "opus" because that is this repo's default claude-cli model
# (DEFAULT["model"] and default_model("claude-cli") are both "opus").
CLAUDE_CLI_ALIASES = {"claude": "opus", "claude-latest": "opus",
                      "opus-latest": "opus", "sonnet-latest": "sonnet",
                      "haiku-latest": "haiku", "fable-latest": "fable"}


def claude_cli_id(model):
    """Canonical Claude CLI model id for a name, including provider/dot prefixed and :suffixed ids.
    Bare alias ids (opus-latest, claude) map explicitly to the CLI-accepted alias instead of
    falling through the segment loop into claude_alias."""
    raw = str(model or "").strip().lower()
    m = raw.rsplit("/", 1)[-1]
    m = m.split(":", 1)[0]
    if m.startswith("anthropic."):
        m = m.split(".", 1)[1]
    if m in CLAUDE_CLI_ALIASES:
        return CLAUDE_CLI_ALIASES[m]
    if CLAUDE_RE.match(m):
        return m.replace(".", "-") if m.startswith("claude-") else claude_alias(m)
    for part in re.split(r"[/:.]+", raw):
        if part in CLAUDE_CLI_ALIASES:
            return CLAUDE_CLI_ALIASES[part]
        if part and (CLAUDE_RE.match(part) or re.match(r"^(?:opus|sonnet|haiku|fable|claude)(?![a-z])", part)):
            return part.replace(".", "-") if part.startswith("claude-") else claude_alias(part)
    return claude_alias(m)


def model_fits(model, provider):
    """True when the model can run on the provider. A Claude model (Opus, Sonnet, Haiku, Fable,
    claude-* id) runs ONLY on the Claude Code CLI subscription (claude-cli), never on OpenKodo,
    the refusal-router or any other Hermes provider. Hermes providers take other ids such as
    gpt-5-codex; a bare codex alias is turned away off codex-cli too."""
    if not isinstance(model, str) or not ID_RE.match(model):
        return False
    if provider == "claude-cli":
        return is_claude_model(model)
    if is_claude_model(model):
        return False  # never route an Opus/Claude reviewer through OpenKodo or the refusal-router
    if provider == "codex-cli":
        return bool(CODEX_RE.match(model))
    return model != "codex"


def claude_route_error(rv):
    """Why this reviewer may not run on its current route, or None.
    Opus/Claude models run only on the Claude Code CLI subscription (claude-cli)."""
    model, prov = rv.get("model"), rv.get("provider")
    if is_claude_model(model) and prov != "claude-cli":
        return (f"Opus/Claude model {model!r} is set to provider {prov!r}; it only runs on the "
                "Claude Code CLI subscription (claude-cli) and never on OpenKodo or the refusal-router")
    return None


REVIEWER_KEYS = ("name", "provider", "model", "cli")
OPTIONAL_REVIEWER_KEYS = ("ssh_host",)
SSH_HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@-]{0,79}$")
# Only the host that has the signed-in Claude Code CLI subscription (the main NUC 1).
# Scar, the Acer, other workers and any other host are refused.
SSH_HOSTS_ALLOWED = ("nuc1", "nuc-1")


def ssh_host_error(rv):
    """Why ssh_host on this reviewer is bad, or None. ssh_host runs the same tested
    Claude CLI path on another host (for example the NUC 1 machine) over OpenSSH."""
    if "ssh_host" not in rv:
        return None
    host = rv.get("ssh_host")
    if not isinstance(host, str) or not SSH_HOST_RE.match(host):
        return f"bad ssh_host {host!r}: must be a plain SSH host or alias"
    if host.lower() not in SSH_HOSTS_ALLOWED:
        return (f"ssh_host {host!r} is not allowed: Opus CLI runs only on the NUC 1 host "
                f"({', '.join(SSH_HOSTS_ALLOWED)}); the Scar, the Acer and other hosts are refused")
    if rv.get("provider") != "claude-cli":
        return "ssh_host only applies to provider 'claude-cli'"
    return None


def check_reviewers(items):
    """Validated reviewer list with unique names; a bad entry raises a clear error."""
    if not isinstance(items, list) or not items:
        raise ValueError("bad reviewers: must be a non-empty list")
    out, seen = [], set()
    for i, r in enumerate(items):
        if not isinstance(r, dict):
            raise ValueError(f"bad reviewer entry {i}: not an object")
        for k in REVIEWER_KEYS:
            if not isinstance(r.get(k), str) or not r[k].strip():
                raise ValueError(f"reviewer {i} missing field '{k}'")
        if not ID_RE.match(r["name"].lower()):
            raise ValueError(f"reviewer {i} has a bad name {r['name']!r}")
        if not ID_RE.match(r["provider"]):
            raise ValueError(f"reviewer {i} has a bad provider {r['provider']!r}")
        why = claude_route_error(r)
        if why:
            raise ValueError(f"reviewer {i}: {why}")
        why = ssh_host_error(r)
        if why:
            raise ValueError(f"reviewer {i}: {why}")
        if not model_fits(r["model"], r["provider"]):
            raise ValueError(f"reviewer {i} model {r['model']!r} cannot run on {r['provider']!r}")
        if r["name"].lower() in seen:
            raise ValueError(f"duplicate reviewer name {r['name']!r}")
        seen.add(r["name"].lower())
        out.append({k: r[k] for k in REVIEWER_KEYS + OPTIONAL_REVIEWER_KEYS if k in r})
    return out


def reviewers_of(cfg):
    """Reviewer list; an old single-entry file becomes one reviewer named after its model.
    The Opus/Claude route lock applies to old-shaped files too."""
    if cfg.get("reviewers") is not None:
        return check_reviewers(cfg["reviewers"])
    one = {"name": cfg["model"], "provider": cfg["provider"], "model": cfg["model"], "cli": cfg.get("cli")}
    if cfg.get("ssh_host") is not None:
        one["ssh_host"] = cfg["ssh_host"]
    why = claude_route_error(one)
    if why:
        raise ValueError(why)
    why = ssh_host_error(one)
    if why:
        raise ValueError(why)
    return [one]


def apply_choice(cfg, model=None, provider=None, cli=None):
    """New settings for a model and/or provider pick. Keeps the pair usable."""
    new = dict(cfg)
    if cfg.get("reviewers") is not None:
        rs = reviewers_of(cfg)
        prior = rs[0]
        if model and not provider:
            if is_claude_model(model):
                provider = "claude-cli"
            elif model == "codex" or CODEX_RE.match(model):
                provider = "codex-cli"
            elif prior["provider"] in ("claude-cli", "codex-cli"):
                provider = "custom:openkodo"
            else:
                provider = prior["provider"]
        if provider and not model:
            model = prior["model"] if model_fits(prior["model"], provider) else default_model(provider)
        if model and provider and not model_fits(model, provider):
            why = claude_route_error({"model": model, "provider": provider})
            if why:
                raise ValueError(why)
            if provider == "claude-cli":
                raise ValueError("Claude CLI only runs Claude models")
            if provider == "codex-cli":
                raise ValueError("Codex CLI only runs Codex/GPT models")
            raise ValueError(f"{provider} cannot run {model}")
        if provider == "claude-cli" and model:
            model = claude_alias(model)
        first = dict(prior, **{k: v for k, v in (("model", model), ("provider", provider), ("cli", cli)) if v})
        if cli:
            first["cli"] = cli
        elif provider and provider != prior["provider"]:
            first["cli"] = cli_for(provider)
        if provider and provider != "claude-cli":
            first.pop("ssh_host", None)
        new["reviewers"] = [check_reviewers([first])[0], *rs[1:]]
        return new
    picked = model is not None
    if model and not provider:
        if is_claude_model(model):
            provider = "claude-cli"
        elif model == "codex":
            provider = "codex-cli"
        elif cfg["provider"] in ("claude-cli", "codex-cli"):
            provider = "codex-cli" if CODEX_RE.match(model) else "opencode-go"
        else:
            provider = cfg["provider"]
    provider = provider or cfg["provider"]
    if picked and not model_fits(model, provider):
        why = claude_route_error({"model": model, "provider": provider})
        if why:
            raise ValueError(why)
        if provider == "claude-cli":
            raise ValueError("Claude CLI only runs Claude models")
        if provider == "codex-cli":
            raise ValueError("Codex CLI only runs Codex/GPT models")
        raise ValueError(f"{provider} cannot run {model}")
    if not model:
        model = cfg["model"] if model_fits(cfg["model"], provider) else default_model(provider)
    if provider == "claude-cli":
        model = claude_alias(model)
    if provider != cfg["provider"] or cli:
        new["cli"] = cli or cli_for(provider)
        new.pop("endpoint", None)
    if provider != "claude-cli":
        new.pop("ssh_host", None)
    new["model"], new["provider"] = model, provider
    return new


def unsupported(cfg):
    """Why these settings must not be run, or None. The runner and the status line share this."""
    prov = cfg.get("provider")
    if prov not in PROVEN:
        return f"no proven tool-free way to run {prov}"
    why = claude_route_error(cfg)
    if why:
        return why
    why = ssh_host_error(cfg)
    if why:
        return why
    if prov == "claude-cli":
        if os.path.normcase(os.path.normpath(str(cfg.get("cli") or ""))) != os.path.normcase(os.path.normpath(CLAUDE_EXE)):
            return "the reviewer program is not the tested Claude CLI"
        if not is_claude_model(str(cfg.get("model"))):
            return "Claude CLI only runs Claude models"
    if prov == "codex-cli":
        m = str(cfg.get("model"))
        if m != "codex" and not CODEX_RE.match(m):
            return "Codex CLI only runs Codex/GPT models"
    return None


def pair_name(cfg):
    if cfg.get("reviewers") is not None:
        cfg = reviewers_of(cfg)[0]
    model = MODEL_NAMES.get(cfg["model"], cfg["model"])
    v = re.fullmatch(r"claude-(opus|sonnet|haiku|fable)-(\d+(?:-\d+)?)", cfg["model"])
    if v:
        model = f"{MODEL_NAMES[v.group(1)]} {v.group(2).replace('-', '.')}"
    return f"{model} on {PROVIDER_NAMES.get(cfg['provider'], cfg['provider'])}"


def line_for(cfg):
    if not cfg["enabled"]:
        return "Reviewer: OFF."
    if cfg.get("reviewers") is not None:
        rs, rule = reviewers_of(cfg), "require all OK" if cfg.get("require_all", True) else "any one OK approves"
        loop = ", loop on any no" if cfg.get("loop_on_no", cfg.get("require_all", True)) else ""
        return (f"Reviewer: ON, {len(rs)} reviewers ({', '.join(r['name'] for r in rs)}); {rule}{loop}."
                + (CANT if any(unsupported(r) for r in rs) else ""))
    return f"Reviewer: ON, {pair_name(cfg)}." + (CANT if unsupported(cfg) else "")


def parse(text):
    """Plain English -> (action, model, provider) or None. Whole-message match only, so
    'don't turn off reviewer' or a sentence that merely mentions the reviewer changes nothing."""
    t = " ".join(str(text or "").lower().replace("\u2019", "'").split())
    question = t.endswith("?")
    t = re.sub(r"^(?:(?:hey|hermes|ok|okay|yes|actually|alright|please|pls)\b[,:]? )+", "", t)
    t, polite = re.subn(r"^(?:can|could) you (?:(?:please|pls) )?", "", t)
    asking = question and not polite
    t = re.sub(r"[\s.!?]+$", "", t)
    t = re.sub(r"(?:,? (?:please|pls|right now|for now|now|from now on|thanks))+$", "", t)
    t = re.sub(r"\b(?:the|a|an|my) (?=reviewer\b)", "", t)
    t = t.replace("code reviewer", "reviewer").replace("reviewer bot", "reviewer")
    t = re.sub(r"\bwhats\b", "what's", t)
    t = t.replace("reviewer's", "reviewer")
    # "use Opus as reviewer on Claude CLI" -> "use Opus on Claude CLI as reviewer"
    t = re.sub(r"^(use|make) (.+?) ((?:as|for) (?:our )?reviewer) ((?:on|via|with|using) .+)$", r"\1 \2 \4 \3", t)

    # "reviewer off?" is a question, never a switch
    if (question and re.fullmatch(r"reviewer (?:on|off)", t)) or re.fullmatch(
            r"(?:what|which) reviewer(?: model| provider)?(?: is)?(?: on| active| set| now| on now| being used)?|"
            r"(?:what|which) reviewer are (?:you|we) using|"
            r"(?:what|which) (?:model|provider) is reviewer(?: on| using| set to)?(?: now)?|"
            r"what(?: is|'s) reviewer(?: model| provider)?(?: on| set to| using| now)?|"
            r"(?:what|who)(?: is|'s) (?:on )?(?:the )?reviewer(?: now)?|"
            r"reviewer(?: status| on or off)?|is reviewer (?:turned )?(?:on|off)(?: or off| or on)?|status of reviewer", t):
        return ("status", None, None)
    m = re.fullmatch(r"(?:turn|switch) (on|off) reviewer|(?:turn|switch) reviewer (on|off)|reviewer (on|off)|"
                     r"(enable|disable) reviewer", t)
    if m:
        if asking:
            return ("status", None, None)
        word = next(g for g in m.groups() if g)
        return ("on" if word in ("on", "enable") else "off", None, None)

    m = (re.fullmatch(r"(?:use|make) (?P<spec>.+?) (?:as|for) (?:our )?reviewer", t)
         # "make Sonnet the reviewer": one model word (plus version), so "make sonnet fix reviewer" is no match
         or re.fullmatch(r"make (?P<spec>[\w.:/-]+(?: \d[\d.]*)?(?: (?:on|via|with|using) [\w.: -]+?)?) reviewer", t)
         or re.fullmatch(r"(?:switch|set|change) reviewer(?: model| provider)? to (?P<spec>.+)", t)
         or re.fullmatch(r"(?:turn|switch) (?:on reviewer|reviewer on) (?:with|using) (?P<spec>.+)", t))
    if not m:
        return None
    spec = m.group("spec")
    if asking:
        return ("status", None, None)
    if spec in ("on", "off"):
        return (spec, None, None)
    # "<model> on|via|from <provider>"
    pair = re.fullmatch(r"(.+?) (?:on|via|from|through|with|using) (.+)", spec)
    if pair:
        where = re.sub(r"^the ", "", pair.group(2))
        model, provider = model_of(pair.group(1)), PAIR_ALIASES.get(where) or provider_of(where)
        return ("set", model, provider) if model and provider else None
    # "codex" alone is both a model and a CLI; "claude" alone means the Claude CLI
    if provider_of(spec):
        return ("set", None, provider_of(spec))
    model = model_of(spec)
    return ("set", model, None) if model else None


@contextmanager
def locked(path, wait=10.0):
    """OS byte lock beside the file; released by the OS if the process dies."""
    fh = open(str(path) + ".lock", "a+")
    end = time.time() + wait
    try:
        while True:
            try:
                fh.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.time() > end:
                    raise TimeoutError("settings file is locked")
                time.sleep(0.05)
        yield
    finally:
        fh.close()


def load(path):
    if not path.exists():
        return dict(DEFAULT)
    try:
        cfg = json.loads(path.read_text(encoding="utf-8-sig"))
    except UnicodeDecodeError:
        raise ValueError("bad settings")
    if isinstance(cfg, dict):
        # Older files and the short docs examples may omit these; fill them from DEFAULT.
        cfg = {**{k: DEFAULT[k] for k in ("max_fix_rounds", "auto_review_scope", "when_limit_hit")}, **cfg}
    rounds = cfg.get("max_fix_rounds") if isinstance(cfg, dict) else None
    if isinstance(cfg, dict) and "reviewers" in cfg:
        if "require_all" in cfg and not isinstance(cfg["require_all"], bool):
            raise ValueError("bad require_all: must be true or false")
        if "loop_on_no" in cfg and not isinstance(cfg["loop_on_no"], bool):
            raise ValueError("bad loop_on_no: must be true or false")
        if not isinstance(cfg.get("enabled"), bool):
            raise ValueError("bad settings")
        if (type(rounds) is not int or not 0 <= rounds <= 10
                or cfg.get("auto_review_scope") not in SCOPES or cfg.get("when_limit_hit") not in LIMIT_MODES
                or (cfg["when_limit_hit"] == "fallback-if-boss-allowed" and not cfg.get("fallback_model"))):
            raise ValueError("bad settings")
        check_reviewers(cfg["reviewers"])
        return cfg
    if (not isinstance(cfg, dict) or not isinstance(cfg.get("enabled"), bool)
            or not isinstance(cfg.get("model"), str) or not ID_RE.match(cfg["model"].lower())
            or not isinstance(cfg.get("provider"), str) or not cfg["provider"]
            or type(rounds) is not int or not 0 <= rounds <= 10
            or cfg.get("auto_review_scope") not in SCOPES or cfg.get("when_limit_hit") not in LIMIT_MODES
            or (cfg["when_limit_hit"] == "fallback-if-boss-allowed" and not cfg.get("fallback_model"))):
        raise ValueError("bad settings")
    why = claude_route_error(cfg)
    if why:  # an Opus/Claude reviewer on OpenKodo or any non claude-cli provider is refused at load
        raise ValueError(why)
    why = ssh_host_error(cfg)
    if why:
        raise ValueError(why)
    return cfg


def save(path, cfg):
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(cfg, indent=2) + "\n")
            f.flush()
            os.fsync(f.fileno())
        for attempt in range(20):  # Windows refuses the swap while a reader has the file open
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                if attempt == 19:
                    raise
                time.sleep(0.05)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def log_say(path, text, outcome):
    """Append one JSON line about a say attempt beside the settings file.
    Never raises: a log problem must not block the switch or break the one-line reply."""
    try:
        rec = {"at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
               "said": " ".join(str(text or "").split())[:500], "outcome": outcome}
        with open(str(path.with_name(path.stem + ".say.log")), "a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(rec) + "\n")
        return True
    except OSError:
        return False


def force_off(path, by):
    """Turn the reviewer off even when the settings file is corrupt.
    Takes the lock, reloads inside it, backs up the bad file first, then saves a minimal OFF config.
    Returns the backup path, or None when the reload found the file valid (nothing written)."""
    with locked(path):
        try:
            load(path)
            return None
        except (ValueError, OSError):
            pass
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        backup = None
        if path.exists():
            backup = path.with_name(path.name + ".bad-" + stamp)
            shutil.copy2(str(path), str(backup))
        new = dict(DEFAULT)
        new["enabled"] = False
        new["updated_at"] = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
        new["updated_by"] = by
        save(path, new)
        return backup


class SettingsError(ValueError):
    """Reviewer settings file problem (CLI exit 1), not a bad argument (CLI exit 2)."""


def _load_settings(path):
    try:
        return load(path)
    except json.JSONDecodeError:
        raise SettingsError("bad settings")
    except ValueError as e:
        raise SettingsError(str(e))


class Parser(argparse.ArgumentParser):
    def error(self, message):
        print(f"Reviewer: did not understand ({message}), nothing changed.")
        sys.exit(2)


def main(argv=None):
    common = Parser(add_help=False)
    common.add_argument("--config", default=argparse.SUPPRESS)
    common.add_argument("--by", default=argparse.SUPPRESS)
    common.add_argument("--turn", default=argparse.SUPPRESS)
    ap = Parser(prog="reviewer_slot.py", parents=[common])
    sub = ap.add_subparsers(dest="cmd", required=True, parser_class=Parser)
    for name in ("status", "on", "off"):
        sub.add_parser(name, parents=[common])
    s = sub.add_parser("set", parents=[common])
    s.add_argument("--model")
    s.add_argument("--provider")
    s.add_argument("--cli")
    s.add_argument("--max-fix-rounds", type=int)
    sub.add_parser("say", parents=[common]).add_argument("text", nargs="+")
    a = ap.parse_args(argv)

    path = Path(getattr(a, "config", None) or Path(__file__).with_name("reviewer.json")).resolve()
    action, model, provider, cli, by = a.cmd, None, None, None, getattr(a, "by", "cli")
    if by not in BY_ALLOWED:
        print("Reviewer: --by must be one of " + ", ".join(BY_ALLOWED) + ", nothing changed.")
        return 2
    turn = getattr(a, "turn", None)
    if turn is not None and not re.fullmatch(r"[A-Za-z0-9._:-]{1,40}", turn):
        print("Reviewer: --turn must be a short chat message id, nothing changed.")
        return 2
    rounds = None
    if a.cmd == "say":
        text = " ".join(a.text)
        if text == "-":  # Boss's message on stdin, so quotes in it cannot break the shell command
            text = sys.stdin.buffer.read().decode("utf-8-sig", "replace")
        got = parse(text)
        if not got:
            log_say(path, text, "did not understand")
            print("Reviewer: did not understand that, nothing changed.")
            return 2
        action, model, provider = got
        by = getattr(a, "by", "boss") + (":" + turn if turn else "")
    elif a.cmd == "set":
        model = model_of(a.model.lower()) if a.model else None
        if a.model and not model and a.provider:  # unknown ids need the provider too, so a typo is not saved
            model = a.model.lower() if ID_RE.match(a.model.lower()) else None
        provider = (provider_of(a.provider.lower()) or a.provider.lower()) if a.provider else None
        cli, rounds = a.cli, a.max_fix_rounds
        if (a.model and not model) or (provider and not re.fullmatch(r"[a-z0-9][a-z0-9._:-]{0,79}", provider)) \
                or (rounds is not None and not 0 <= rounds <= 10) \
                or not (model or provider or cli or rounds is not None):
            print("Reviewer: did not understand that, nothing changed.")
            return 2

    # Without --config, only an existing file beside the script is touched, so an installed copy
    # can never create a second settings file that the orchestrator does not read.
    if not getattr(a, "config", None) and not path.exists():
        print("Reviewer: settings file missing (pass --config), nothing changed.")
        return 1

    backup = None
    try:
        if action == "status":
            if not path.exists():
                print("Reviewer: not set up (settings file missing), reviews are held.")
                return 1
            with locked(path):
                reply = line_for(_load_settings(path))
            if a.cmd == "say":
                log_say(path, text, reply)
            print(reply)
            return 0
        try:
            with locked(path):
                _load_settings(path)
        except ValueError:
            if action != "off":
                raise
            backup = force_off(path, by)  # lock, reload, back up the bad file, write a minimal OFF config
        with locked(path):
            cfg = _load_settings(path)
            if action in ("on", "off"):
                new = {**cfg, "enabled": action == "on"}
            elif not (model or provider or cli):
                new = dict(cfg)  # only the fix limit changes
            else:
                new = apply_choice(cfg, model, provider or (cfg.get("provider") if cli and not model else None), cli)
            if rounds is not None:
                new["max_fix_rounds"] = rounds
            if new != cfg or not path.exists():
                new["updated_at"] = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
                new["updated_by"] = by
                save(path, new)
            # a model/provider pick keeps ON/OFF as it was, so say what was stored when it is off
            extra = "" if rounds is None else f" Fix rounds: {rounds}."
            if action == "set" and not new["enabled"]:
                reply = f"Reviewer: OFF (saved {pair_name(new)} for next time)." + extra
            else:
                reply = line_for(new) + extra
            if backup:
                reply += f" Settings file was unreadable, old file kept as {backup.name}."
        if a.cmd == "say":
            log_say(path, text, reply)
        print(reply)
        return 0
    except ValueError as e:
        bad_file = isinstance(e, (SettingsError, json.JSONDecodeError)) or str(e) == "bad settings"
        why = "settings file unreadable" if isinstance(e, json.JSONDecodeError) or str(e) == "bad settings" else str(e)
        if a.cmd == "say":
            log_say(path, text, "failed: " + why)
        print(f"Reviewer: {why}, nothing changed.")
        return 1 if bad_file else 2
    except (OSError, TimeoutError) as e:
        if a.cmd == "say":
            log_say(path, text, "failed: " + type(e).__name__)
        print(f"Reviewer: could not save ({type(e).__name__}), nothing changed.")
        return 1


if __name__ == "__main__":
    sys.exit(main())
