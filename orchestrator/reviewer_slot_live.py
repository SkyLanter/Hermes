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
import argparse, datetime, json, os, re, sys, tempfile, time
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
PROVEN = ("claude-cli",)  # providers shown to run tool-free by a write test (CLI-PROOF.txt)
CANT = " It can't review yet, so jobs will be held."
MODEL_NAMES = {"opus": "Opus", "sonnet": "Sonnet", "haiku": "Haiku", "fable": "Fable", "codex": "Codex",
               "deepseek": "DeepSeek"}
CLAUDE_RE = re.compile(r"^(?:opus|sonnet|haiku|fable|claude-[a-z0-9.-]+)$")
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


def apply_choice(cfg, model=None, provider=None, cli=None):
    """New settings for a model and/or provider pick. Keeps the pair usable."""
    new = dict(cfg)
    if model and not provider:
        current = cfg["provider"]
        if CLAUDE_RE.match(model):
            provider = "claude-cli"
        elif model == "codex":
            provider = "codex-cli"
        elif current in ("claude-cli", "codex-cli"):
            provider = "codex-cli" if CODEX_RE.match(model) else "opencode-go"
        else:
            provider = current
    if provider and not model:
        model = cfg["model"]
        if provider == "claude-cli" and not CLAUDE_RE.match(model):
            model = "opus"
        elif provider == "codex-cli" and not CODEX_RE.match(model):
            model = "codex"
        elif provider not in ("claude-cli", "codex-cli") and (CLAUDE_RE.match(model) or CODEX_RE.match(model)):
            model = "deepseek"  # a CLI-only model would be a dead pair on a Hermes provider
    if provider == "claude-cli" and not CLAUDE_RE.match(model):
        raise ValueError("Claude CLI only runs Claude models")
    if provider == "codex-cli" and not CODEX_RE.match(model):
        raise ValueError("Codex CLI only runs Codex/GPT models")
    if provider != cfg["provider"] or cli:
        new["cli"] = cli or cli_for(provider)
        new.pop("endpoint", None)
    new["model"], new["provider"] = model, provider
    return new


def unsupported(cfg):
    """Why these settings must not be run, or None. The runner and the status line share this."""
    if cfg.get("provider") not in PROVEN:
        return f"no proven tool-free way to run {cfg.get('provider')}"
    if cfg.get("cli") != CLAUDE_EXE:
        return "the reviewer program is not the tested Claude CLI"
    if not CLAUDE_RE.match(str(cfg.get("model"))):
        return "Claude CLI only runs Claude models"
    return None


def pair_name(cfg):
    model = MODEL_NAMES.get(cfg["model"], cfg["model"])
    v = re.fullmatch(r"claude-(opus|sonnet|haiku|fable)-(\d+(?:-\d+)?)", cfg["model"])
    if v:
        model = f"{MODEL_NAMES[v.group(1)]} {v.group(2).replace('-', '.')}"
    return f"{model} on {PROVIDER_NAMES.get(cfg['provider'], cfg['provider'])}"


def line_for(cfg):
    if not cfg["enabled"]:
        return "Reviewer: OFF."
    return f"Reviewer: ON, {pair_name(cfg)}." + (CANT if unsupported(cfg) else "")


def parse(text):
    """Plain English -> (action, model, provider) or None. Whole-message match only, so
    'don't turn off reviewer' or a sentence that merely mentions the reviewer changes nothing."""
    t = " ".join(str(text or "").lower().replace("\u2019", "'").split())
    question = t.endswith("?")
    t = re.sub(r"^(?:(?:hey|hermes|ok|okay|yes|actually|alright|please|pls)\b[,:]? )+", "", t)
    t, polite = re.subn(r"^(?:can|could) you (?:(?:please|pls) )?", "", t)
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
    if question and not polite:  # "make opus the reviewer?" asks, it does not order
        return None

    m = re.fullmatch(r"(?:turn|switch) (on|off) reviewer|(?:turn|switch) reviewer (on|off)|reviewer (on|off)|"
                     r"(enable|disable) reviewer", t)
    if m:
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
    cfg = json.loads(path.read_text(encoding="utf-8-sig"))
    rounds = cfg.get("max_fix_rounds") if isinstance(cfg, dict) else None
    if (not isinstance(cfg, dict) or not isinstance(cfg.get("enabled"), bool)
            or not isinstance(cfg.get("model"), str) or not ID_RE.match(cfg["model"].lower())
            or not isinstance(cfg.get("provider"), str) or not cfg["provider"]
            or type(rounds) is not int or not 0 <= rounds <= 10
            or cfg.get("auto_review_scope") not in SCOPES or cfg.get("when_limit_hit") not in LIMIT_MODES
            or (cfg["when_limit_hit"] == "fallback-if-boss-allowed" and not cfg.get("fallback_model"))):
        raise ValueError("bad settings")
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


class Parser(argparse.ArgumentParser):
    def error(self, message):
        print(f"Reviewer: did not understand ({message}), nothing changed.")
        sys.exit(2)


def main(argv=None):
    common = Parser(add_help=False)
    common.add_argument("--config", default=argparse.SUPPRESS)
    common.add_argument("--by", default=argparse.SUPPRESS)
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
    rounds = None
    if a.cmd == "say":
        text = " ".join(a.text)
        if text == "-":  # Boss's message on stdin, so quotes in it cannot break the shell command
            text = sys.stdin.buffer.read().decode("utf-8-sig", "replace")
        got = parse(text)
        if not got:
            print("Reviewer: did not understand that, nothing changed.")
            return 2
        action, model, provider = got
        by = getattr(a, "by", "boss")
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

    try:
        if action == "status":
            if not path.exists():
                print("Reviewer: not set up (settings file missing), reviews are held.")
                return 1
            with locked(path):
                print(line_for(load(path)))
            return 0
        with locked(path):
            try:
                cfg = load(path)
            except ValueError:
                if action != "off":
                    raise
                # Boss's "off" must always work: keep the bad file, write a clean disabled one.
                backup = path.with_name(f"{path.name}.bad-{datetime.datetime.now():%Y%m%d-%H%M%S-%f}")
                backup.write_bytes(path.read_bytes())
                save(path, {**DEFAULT, "enabled": False, "updated_by": by,
                            "updated_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds")})
                print("Reviewer: OFF (unreadable settings file was backed up and reset).")
                return 0
            if action in ("on", "off"):
                new = {**cfg, "enabled": action == "on"}
            elif not (model or provider or cli):
                new = dict(cfg)  # only the fix limit changes
            else:
                new = apply_choice(cfg, model, provider or (cfg["provider"] if cli and not model else None), cli)
                if a.cmd == "say":
                    new["enabled"] = True  # "use X as reviewer" means use it
            if rounds is not None:
                new["max_fix_rounds"] = rounds
            if new != cfg or not path.exists():
                new["updated_at"] = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
                new["updated_by"] = by
                save(path, new)
            # "set" keeps ON/OFF as it was, so say what was stored when it is off
            extra = "" if rounds is None else f" Fix rounds: {rounds}."
            if a.cmd == "set" and not new["enabled"]:
                print(f"Reviewer: OFF (saved {pair_name(new)} for next time)." + extra)
            else:
                print(line_for(new) + extra)
        return 0
    except ValueError as e:
        why = "settings file unreadable" if isinstance(e, json.JSONDecodeError) or str(e) == "bad settings" else str(e)
        print(f"Reviewer: {why}, nothing changed.")
        return 1 if why == "settings file unreadable" else 2
    except (OSError, TimeoutError) as e:
        print(f"Reviewer: could not save ({type(e).__name__}), nothing changed.")
        return 1


if __name__ == "__main__":
    sys.exit(main())
