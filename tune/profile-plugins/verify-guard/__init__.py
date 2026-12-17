"""verify-guard: make Hermes claim "done" less often when it isn't.

Hooks / middleware used (Hermes plugin API, hermes_cli/plugins.py VALID_HOOKS):
  * post_tool_call      - records every tool call of the current turn (name, args, status, error).
  * pre_llm_call        - once per user turn: resets turn state, classifies hard/easy for thinking,
                          logs Boss corrections to LESSONS.md, injects lessons on a chat's first turn.
  * post_llm_call       - fills in the "Next time" rule of a lesson from the reply's "Lesson:" line.
  * llm_request middleware - hard asks get thinking enabled + reasoning_effort (1214 model only).
  * stop gate           - wraps agent.turn_stop_gates._pre_verify_nudge (the built-in pre_verify
                          continue-gate) so a "done" reply in a turn that changed something gets ONE
                          verify step, and a success claim over an unresolved failed tool call gets sent
                          back to say what failed. Same mechanism Hermes uses for its own verify nudges.
  * built-in skills     - a verified multi-step success marks Hermes's own background skill review due
                          (agent._iters_since_skill), so the steps get saved via skill_manage.
Everything fails open: any exception = normal Hermes behaviour. Off switch: settings.yaml enabled: false.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from pathlib import Path

logger = logging.getLogger(__name__)

PLUGIN_DIR = Path(__file__).resolve().parent
_LOCK = threading.RLock()
_STATE: dict = {}          # session_id -> turn state
_CFG = {"mtime": None, "data": {}}

DEFAULTS = {
    "enabled": True, "verify_gate": True, "error_tripwire": True, "max_nudges_per_turn": 2,
    "apply_to_jobs": True, "thinking": True, "thinking_effort": "max",
    "thinking_model_regex": r"deepseek[-/]?v4\.1[-]flash(-1214)?$",
    "lessons": True, "lessons_file": "", "lessons_max_entries": 150, "lessons_inject_recent": 8,
    "lessons_inject_relevant": 4, "lessons_inject_max_chars": 1400,
    "skills_autosave": True, "skills_min_tool_calls": 4,
}


# ----------------------------------------------------------------------------- utils
def _settings() -> dict:
    p = PLUGIN_DIR / "settings.yaml"
    try:
        mt = p.stat().st_mtime
    except Exception:
        return dict(DEFAULTS)
    with _LOCK:
        if _CFG["mtime"] != mt:
            data = dict(DEFAULTS)
            try:
                import yaml
                loaded = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
                if isinstance(loaded, dict):
                    data.update(loaded)
            except Exception:
                logger.warning("verify-guard: settings.yaml unreadable, using defaults", exc_info=True)
            _CFG.update(mtime=mt, data=data)
        return dict(_CFG["data"])


def _home() -> Path:
    return Path(os.environ.get("HERMES_HOME") or r"C:\hermes\home")


def _root_home() -> Path:
    h = _home()
    parts = [x.lower() for x in h.parts]
    if "profiles" in parts:
        i = parts.index("profiles")
        return Path(*h.parts[:i])
    return h


def _log(line: str) -> None:
    try:
        p = _home() / "logs" / "verify-guard.log"
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + f"[{os.getpid()}] " + line.replace("\n", " ")[:900] + "\n")
    except Exception:
        pass


def _is_job() -> bool:
    return bool(os.environ.get("HERMES_DEVICE_ROUTER_JOB"))


# [R1-B B4] verify-guard's own pre-verify / tripwire nudges. A self-review pass inside ANY job
# (including otherwise easy jobs) must run with maximum reasoning effort.
_SELF_REVIEW_RE = re.compile(r"^\s*\[verify-guard\]\s+(?:Before you tell Boss|Your draft reply)", re.I)


def _text(v) -> str:
    if v is None:
        return ""
    if isinstance(v, str):
        return v
    if isinstance(v, list):
        out = []
        for part in v:
            if isinstance(part, dict):
                if part.get("type") in (None, "text", "input_text") and isinstance(part.get("text"), str):
                    out.append(part["text"])
            elif isinstance(part, str):
                out.append(part)
        return "\n".join(out)
    if isinstance(v, dict):
        return _text(v.get("content") or v.get("text"))
    return str(v)


def _short(s: str, n: int) -> str:
    s = re.sub(r"\s+", " ", str(s or "")).strip()
    return s if len(s) <= n else s[: n - 1] + "…"


# ----------------------------------------------------------------------------- turn state
def _st(sid: str, turn_id: str = "", reset: bool = False) -> dict:
    sid = str(sid or "_")
    with _LOCK:
        st = _STATE.get(sid)
        if st is None or reset or (turn_id and st.get("turn") and st["turn"] != turn_id):
            st = {"turn": turn_id or "", "calls": [], "nudges": 0, "verify_nudged": 0, "error_nudged": 0,
                  "hard": None, "correction": None, "skill_bumped": False, "ts": time.time()}
            _STATE[sid] = st
            if len(_STATE) > 300:  # drop the oldest sessions
                for k in sorted(_STATE, key=lambda k: _STATE[k].get("ts", 0))[:100]:
                    _STATE.pop(k, None)
        elif turn_id and not st.get("turn"):
            st["turn"] = turn_id
        return st


# ----------------------------------------------------------------------------- classification
_READ_PREFIX = ("read_", "search_", "list_", "get_", "view_", "find_", "grep", "glob", "skills_list", "skill_view",
                "session_search", "web_search", "web_extract", "vision_analyze", "video_analyze", "read_terminal",
                "read_window")
_READ_WORDS = ("snapshot", "screenshot", "capture", "navigate", "status", "inspect", "fetch", "query", "describe")
_MUT_WORDS = ("write", "patch", "edit", "create", "delete", "remove", "move", "rename", "replace", "save",
              "install", "upload", "send", "post", "click", "type", "fill", "deploy", "manage", "apply",
              "execute_code", "update", "set_", "cronjob", "delegate", "memory", "kill", "restart", "commit")

_TERM_WRITE = re.compile(
    r"(?<![<>\-=])>{1,2}(?!=)|\b(set-content|add-content|out-file|new-item|remove-item|copy-item|move-item|rename-item|"
    r"set-itemproperty|new-itemproperty|rm|del|mv|cp|mkdir|rmdir|touch|chmod|sed\s+-i|tee|git\s+(commit|push|"
    r"checkout|reset|merge|apply|add)|npm\s+(i|install|run\s+build|publish)|pnpm\s+(i|install|add)|pip\s+install|"
    r"winget|choco|start-process|stop-process|restart-|stop-service|start-service|schtasks|reg\s+add|"
    r"netsh|robocopy|xcopy|expand-archive|compress-archive|invoke-webrequest\s+.*-outfile|curl\s+.*-o\b|wget|"
    r"hermes\s+(plugins|config|update|gateway)|python\S*\s+(?!-m\s+(pytest|py_compile|json\.tool))\S+\.py)\b",
    re.I)
_TERM_CHECK = re.compile(
    r"^\s*(cmp|cat|type|get-content|gc|head|tail|less|more|ls|dir|get-childitem|gci|test-path|get-item|"
    r"get-filehash|sha256sum|md5sum|certutil|grep|rg|findstr|select-string|sls|wc|stat|file|diff|fc|"
    r"git\s+(status|diff|log|show)|curl|invoke-webrequest|iwr|invoke-restmethod|irm|wget\s+-q?O-|"
    r"pytest|python\S*\s+-m\s+(pytest|py_compile|json\.tool)|node\s+--check|npm\s+(test|run\s+test)|"
    r"tsc\s+--noemit|ruff|flake8|mypy|get-process|get-service|tasklist|netstat|get-nettcpconnection|"
    r"test-netconnection|ping|nslookup|where|which|echo|write-output|hermes\s+(status|doctor|plugins\s+list))\b",
    re.I)


def _tool_kind(name: str, args) -> str:
    """'check' | 'mutation' | 'neutral'."""
    n = str(name or "").lower()
    if n in ("terminal", "shell", "bash", "powershell", "run_command"):
        cmd = ""
        if isinstance(args, dict):
            cmd = str(args.get("command") or args.get("cmd") or args.get("script") or "")
        cmd_l = cmd.strip()
        if not cmd_l:
            return "neutral"
        pieces = [p for p in re.split(r"[;\n]|&&|\|\|", cmd_l) if p.strip() and not re.match(r"^\s*(cd|pushd|popd|set-location|sl)\b", p, re.I)]
        if not pieces:
            return "neutral"
        if pieces and all(_TERM_CHECK.search(p.split("|")[0]) for p in pieces) and not _TERM_WRITE.search(cmd_l):
            return "check"
        return "mutation"
    base = n.split("__")[-1]
    if base.startswith(_READ_PREFIX) or any(w in base for w in _READ_WORDS):
        if not any(w in base for w in ("write", "delete", "click", "type", "fill")):
            return "check"
    if any(w in base for w in _MUT_WORDS):
        return "mutation"
    if base in ("todo_list", "clarify", "show_tip", "set_theme", "react_to_message", "focus_pane"):
        return "neutral"
    return "neutral"


def _target(args) -> tuple:
    if not isinstance(args, dict):
        return ("", frozenset())
    for k in ("path", "file_path", "filename", "file", "target", "url", "name"):
        v = args.get(k)
        if isinstance(v, str) and v.strip():
            return (v.strip().replace("/", "\\").lower(), frozenset())
    blob = " ".join(str(args.get(k) or "") for k in ("command", "cmd", "code", "script", "query"))
    toks = frozenset(t for t in re.findall(r"[a-z0-9_.:\\/-]{3,}", blob.lower()))
    return ("", toks)


def _inline_check(args) -> bool:
    """A terminal command that both changes and checks (e.g. write && sha256sum ...) carries its own check."""
    cmd = str(args.get("command") or args.get("cmd") or "") if isinstance(args, dict) else str(args or "")
    return bool(re.search(r"\b(sha256sum|sha1sum|md5sum|get-filehash|cmp|diff|wc|cat|type|get-content|head|tail|"
                          r"test-path|ls|dir|stat|grep|rg|select-string|pytest|curl|invoke-webrequest)\b", cmd, re.I))


_LOOKUP_TOOLS = {"read_file", "search_files", "skill_view", "skills_list", "session_search", "read_terminal"}



def _call_text(tool_name, args) -> str:
    if isinstance(args, dict):
        for k in ("command", "cmd", "code", "script"):
            if isinstance(args.get(k), str) and args.get(k).strip():
                return args[k]
        return json.dumps({k: v for k, v in args.items() if k != "content"}, default=str)[:700]
    return str(args or "")


_SKILL_STOP = {"guard", "test", "multi", "step", "please", "then", "with", "the", "and", "that", "this",
               "report", "done", "proof", "users", "skyla", "from", "into", "there", "named", "make"}


def _save_skill(st: dict, calls: list, reply: str) -> str:
    """Write the verified steps as a Hermes skill (skills/auto-howto/<slug>/SKILL.md). Returns the path."""
    user = st.get("user") or ""
    words = [w for w in re.findall(r"[a-z0-9]+", user.lower()) if w not in _SKILL_STOP]
    slug = "-".join(words[:6]) or "task"
    slug = re.sub(r"[^a-z0-9-]", "", slug)[:60].strip("-") or "task"
    base = _root_home() / "skills" / "auto-howto"
    d = base / slug
    n = 2
    while (d / "SKILL.md").exists() and user[:80] not in (d / "SKILL.md").read_text(encoding="utf-8", errors="ignore"):
        d = base / f"{slug}-{n}"
        n += 1
    d.mkdir(parents=True, exist_ok=True)
    fence = chr(96) * 3
    steps = []
    for i, c in enumerate(calls, 1):
        body = (c.get("full") or c.get("arg") or "").strip()
        steps.append(f"{i}. {c['name']} ({c.get('kind')}):\n\n{fence}\n{body}\n{fence}")
    desc = _short(user, 140).replace('"', "'")
    md = (f"---\nname: {d.name}\ndescription: \"Auto-saved how-to (verify-guard): {desc}\"\n---\n\n"
          f"# {d.name}\n\nSaved automatically on {time.strftime('%Y-%m-%d %H:%M')} after a verified multi-step success.\n\n"
          f"## Original request\n\n{user}\n\n## Steps that worked\n\n" + "\n\n".join(steps)
          + f"\n\n## Verified result\n\n{_short(_strip_footer(reply), 500)}\n\n"
          "Adapt paths and names to the new task; verify the result the way Boss sees it before saying done.\n")
    (d / "SKILL.md").write_text(md, encoding="utf-8")
    return str(d / "SKILL.md")


def _failure(tool_name: str, result, status, error_message) -> str:
    """'' when the call succeeded, else a short reason. Uses Hermes's own failure detector."""
    if str(status or "").lower() == "error":
        if str(tool_name or "").lower() in _LOOKUP_TOOLS and re.search(r"not found|no such file|does not exist|ENOENT",
                                                                         str(error_message or "") + str(result or "")[:2000], re.I):
            return ""  # a lookup that finds nothing is an answer, not a failed step
        return _short(error_message or "tool error", 160)
    try:
        from agent.display import _detect_tool_failure
        failed, suffix = _detect_tool_failure(tool_name, result)
        if failed:
            return _short(suffix.strip().strip("[]") or "tool error", 160)
    except Exception:
        pass
    # a program that ENDED on a Python traceback (exit code missing/0 but traceback is the tail)
    try:
        data = result
        if isinstance(result, str):
            try:
                data = json.loads(result)
            except Exception:
                data = result
        if isinstance(data, dict):
            data = "\n".join(str(data.get(k) or "") for k in ("output", "stdout", "stderr", "result", "error"))
        raw = data if isinstance(data, str) else json.dumps(data, default=str)
        tail = raw[-1500:]
        if "Traceback (most recent call last)" in tail and re.search(r"\n?\w*(Error|Exception)\b[^\n]*\s*\"?\s*\}?\s*$", tail[-400:]):
            m = re.findall(r"(\w+(?:Error|Exception)[^\\\n\"]{0,100})", tail)
            return "traceback: " + _short(m[-1] if m else "Python traceback", 140)
    except Exception:
        pass
    return ""


def _unresolved(calls: list) -> list:
    out = []
    for i, c in enumerate(calls):
        if not c.get("fail"):
            continue
        path, toks = c.get("target") or ("", frozenset())
        fixed = False
        for d in calls[i + 1:]:
            if d.get("fail") or d.get("name") != c.get("name"):
                continue
            p2, t2 = d.get("target") or ("", frozenset())
            if path and p2 == path:
                fixed = True
                break
            if toks and t2:
                j = len(toks & t2) / max(1, len(toks | t2))
                if j >= 0.4:
                    fixed = True
                    break
        if not fixed:
            out.append(c)
    return out


_CODE = re.compile(r"\x60\x60\x60.*?\x60\x60\x60", re.S)
_CLAIM = re.compile(
    r"\b(done|fixed|finished|completed|resolved|succeeded|successful(?:ly)?|all set|good to go|"
    r"working(?: now| again| fine)?|works(?: now| again)?|is (?:live|ready|up|running)|deployed|installed|"
    r"set up|configured|verified|passes|passed)\b|\b(?:is|are|was|were|now) complete\b", re.I)
_NEG_BEFORE = re.compile(r"\b(not|never|no longer|isn'?t|wasn'?t|aren'?t|couldn'?t|can'?t|cannot|didn'?t|"
                         r"haven'?t|hasn'?t|won'?t|unable to|failed to|nothing|not yet|un)\W*(\w+\W+){0,2}$", re.I)
_FAILURE_WORDS = re.compile(r"\b(failed|failure|couldn'?t|could not|unable|error|not (done|fixed|working)|"
                            r"unverified|blocked|still broken)\b", re.I)


def _claims(text: str) -> list:
    t = _CODE.sub(" ", text or "")
    t = re.sub(r"\x60[^\x60]*\x60", " ", t)
    hits = []
    for m in _CLAIM.finditer(t):
        before = t[max(0, m.start() - 40):m.start()]
        if _NEG_BEFORE.search(before):
            continue
        if before.rstrip().endswith("?"):
            continue
        nxt = re.search(r"[.!?\n]", t[m.end():])
        if nxt and nxt.group(0) == "?":
            continue
        hits.append(m.group(0).lower())
    return hits


_HARD = re.compile(
    r"\b(set ?up|install|configur|debug|fix|bug|error|traceback|stack ?trace|crash|broken|not working|"
    r"implement|refactor|build|deploy|code|script|function|class|plugin|regex|sql|api|endpoint|migrat|"
    r"optimi[sz]|architect|design|step[- ]by[- ]step|multi[- ]step|plan|investigat|diagnos|why (is|does|did|"
    r"isn'?t|doesn'?t|won'?t)|compare|analy[sz]|research|calculate|prove|config|yaml|json|powershell|"
    r"python|javascript|typescript|html|css|server|gateway|router|database|automate|workflow|routine)\w*", re.I)


def _classify(text: str) -> tuple:
    t = (text or "").strip()
    if not t:
        return False, "empty"
    if len(t) >= 400:
        return True, f"long({len(t)})"
    if "\x60\x60\x60" in t:
        return True, "code-block"
    if t.count("\n") >= 4:
        return True, "multi-line"
    if len(re.findall(r"(?m)^\s*(\d+[.)]|[-*])\s+", t)) >= 3:
        return True, "list"
    m = _HARD.search(t)
    if m and len(t) >= 15:
        return True, f"kw:{m.group(0).lower()}"
    return False, f"short({len(t)})"


_CORRECTION = re.compile(
    r"(\b(that'?s|it'?s|you'?re|this is|that is) (wrong|not right|incorrect|not what i|still wrong|broken)|\bwrong (again|file|one|answer|place|number|model)\b|"
    r"\bstill (broken|not|failing|missing|wrong|the same|doesn'?t|isn'?t|didn'?t|no|shows?|there)\b|"
    r"\byou said (it'?s |it was |it is )?(done|fixed|finished|working|complete)|\bnot (done|fixed|working)\b|"
    r"\b(doesn'?t|didn'?t|isn'?t|won'?t) work|\bdidn'?t (fix|change|do|save|apply)|\bnot what i (asked|said|wanted)|"
    r"^\s*no+\s*[,.!]|^\s*no+\s*$|^\s*nope\b|\bfailed again\b|\bnot fixed\b|"
    r"\bwhy (did|didn'?t) you\b|\byou (forgot|missed|broke|ignored)\b)", re.I)
_NOT_CORRECTION = re.compile(r"\bno (worries|problem|thanks|thank you|rush|need)\b|\bnothing wrong\b", re.I)


def _is_correction(text: str) -> bool:
    t = (text or "").strip()
    if not t or len(t) > 1500 or _NOT_CORRECTION.search(t):
        return False
    return bool(_CORRECTION.search(t))


# ----------------------------------------------------------------------------- lessons
def _lessons_path(cfg: dict) -> Path:
    p = str(cfg.get("lessons_file") or "").strip()
    return Path(p) if p else (_root_home() / "LESSONS.md")


_HEADER = ("# LESSONS (auto, verify-guard)\n"
           "One line per time Boss corrected Hermes. Newest last. Loaded (capped) at the start of each chat.\n"
           "Format: - <date> | Boss: \"...\" | My wrong reply: \"...\" | Next time: <rule>\n\n")


def _read_lessons(cfg: dict) -> list:
    p = _lessons_path(cfg)
    try:
        return [ln for ln in p.read_text(encoding="utf-8").splitlines() if ln.startswith("- ")]
    except Exception:
        return []


def _write_lessons(cfg: dict, lines: list) -> None:
    p = _lessons_path(cfg)
    cap = max(20, int(cfg.get("lessons_max_entries") or 150))
    if len(lines) > cap:
        old, lines = lines[:-cap], lines[-cap:]
        try:
            with (p.parent / "LESSONS.archive.md").open("a", encoding="utf-8") as f:
                f.write("\n".join(old) + "\n")
        except Exception:
            pass
    tmp = p.with_suffix(".md.tmp")
    tmp.write_text(_HEADER + "\n".join(lines) + "\n", encoding="utf-8")
    os.replace(tmp, p)


def _strip_footer(t: str) -> str:
    keep = [ln for ln in (t or "").splitlines()
            if not re.match(r"^\s*(Cost:|In:|Today:|Context:|Week |OpenKodo|OpenCode Go|GOAT|Go ·)", ln)]
    return "\n".join(keep)


def _add_lesson(cfg: dict, user_text: str, prev_reply: str) -> int:
    with _LOCK:
        lines = _read_lessons(cfg)
        entry = (f"- {time.strftime('%Y-%m-%d %H:%M')} | Boss: \"{_short(user_text, 160)}\" | "
                 f"My wrong reply: \"{_short(_strip_footer(prev_reply), 160)}\" | Next time: (pending)")
        lines.append(entry)
        _write_lessons(cfg, lines)
        return len(lines)


def _fill_lesson(cfg: dict, stamp_text: str, rule: str) -> bool:
    with _LOCK:
        lines = _read_lessons(cfg)
        for i in range(len(lines) - 1, max(-1, len(lines) - 6), -1):
            if stamp_text in lines[i] and lines[i].endswith("Next time: (pending)"):
                lines[i] = lines[i][: -len("(pending)")] + _short(rule, 200)
                _write_lessons(cfg, lines)
                return True
    return False


def _lessons_context(cfg: dict, user_text: str) -> str:
    lines = _read_lessons(cfg)
    if not lines:
        return ""
    n_recent = int(cfg.get("lessons_inject_recent") or 8)
    n_rel = int(cfg.get("lessons_inject_relevant") or 4)
    recent = lines[-n_recent:]
    words = {w for w in re.findall(r"[a-z]{4,}", (user_text or "").lower())}
    rel = []
    if words:
        scored = []
        for ln in lines[:-n_recent]:
            s = len(words & set(re.findall(r"[a-z]{4,}", ln.lower())))
            if s >= 2:
                scored.append((s, ln))
        rel = [ln for _, ln in sorted(scored, reverse=True)[:n_rel]]
    pick = rel + recent
    out, size = [], 0
    cap = int(cfg.get("lessons_inject_max_chars") or 1400)
    for ln in reversed(pick):
        ln2 = _short(ln, 330)
        if size + len(ln2) > cap:
            break
        out.append(ln2)
        size += len(ln2) + 1
    out.reverse()
    return ("[lessons from past corrections by Boss — avoid repeating these mistakes]\n" + "\n".join(out))


# ----------------------------------------------------------------------------- hooks
def post_tool_call(tool_name="", args=None, result=None, session_id="", task_id="", turn_id="",
                   status=None, error_type=None, error_message=None, **_kw):
    try:
        cfg = _settings()
        if not cfg.get("enabled"):
            return None
        st = _st(session_id or task_id, str(turn_id or ""))
        fail = _failure(tool_name, result, status, error_message)
        kind = _tool_kind(tool_name, args)
        inline = kind == "mutation" and str(tool_name).lower() == "terminal" and not fail and _inline_check(args)
        st["calls"].append({"name": str(tool_name), "kind": kind, "fail": fail, "target": _target(args), "inline": inline,
                            "steps": (len([p for p in re.split(r"[;\n]|&&|\|\|", str((args or {}).get("command") or "")) if p.strip()])
                                      if isinstance(args, dict) and str(tool_name).lower() == "terminal" else 1),
                            "arg": _short(json.dumps(args, default=str) if not isinstance(args, str) else args, 120),
                            "full": _short(_call_text(tool_name, args), 700)})
        if len(st["calls"]) > 400:
            st["calls"] = st["calls"][-400:]
        st["ts"] = time.time()
        if fail:
            _log(f"TOOL-FAIL s={str(session_id)[:16]} t=..{str(turn_id)[-8:]} tool={tool_name} why={fail}")
    except Exception:
        logger.debug("verify-guard: post_tool_call failed", exc_info=True)
    return None


def pre_llm_call(session_id="", task_id="", turn_id="", user_message=None, conversation_history=None,
                 is_first_turn=False, platform="", **_kw):
    try:
        cfg = _settings()
        if not cfg.get("enabled"):
            return None
        sid = str(session_id or task_id or "_")
        prev = _STATE.get(sid) or {}
        st = _st(sid, str(turn_id or ""), reset=True)
        utext = _text(user_message)
        # [R1-B B4] self-review nudge inside a job: keep the job context, force max effort
        self_review = bool(_SELF_REVIEW_RE.match(utext.lstrip()))
        hard, why = _classify(utext)
        if self_review and (prev.get("job") or prev.get("job_effort") in ("normal", "max") or _is_job()):
            st["self_review"] = True
            st["job"] = True
            hard, why = True, "self-review"
        st["hard"], st["hard_why"] = hard, why
        je = _job_prompt_effort(utext)
        if self_review and st.get("job"):
            je = "max"
        st["job_effort"] = je
        st["user"] = _short(utext, 400)
        job = bool(_is_job() or je in ("normal", "max") or st.get("job"))
        st["job"] = job
        ctx = []
        if cfg.get("lessons") and not job:
            prev = ""
            for m in reversed(list(conversation_history or [])):
                if isinstance(m, dict) and m.get("role") == "assistant" and _text(m.get("content")).strip():
                    prev = _text(m.get("content"))
                    break
            if prev and _is_correction(utext):
                n = _add_lesson(cfg, utext, prev)
                st["correction"] = _short(utext, 160)
                _log(f"LESSON-ADDED s={sid[:16]} n={n} boss=\"{_short(utext, 80)}\"")
                ctx.append("[verify-guard] Boss is correcting your previous answer. It was logged to "
                           f"{_lessons_path(cfg)}. Work out what was actually wrong, fix it, and verify it the "
                           "way Boss sees it before replying. End your reply with one line: "
                           "'Lesson: <one short rule for next time, max 20 words>'.")
            if is_first_turn:
                lc = _lessons_context(cfg, utext)
                if lc:
                    ctx.append(lc)
                    _log(f"LESSONS-LOADED s={sid[:16]} chars={len(lc)}")
        _log(f"TURN s={sid[:16]} t=..{str(turn_id)[-8:]} platform={platform or '-'} job={int(job)} "
             f"thinking={'HARD' if hard else 'easy'}({why}) first={int(bool(is_first_turn))}")
        if ctx:
            return {"context": "\n\n".join(ctx)}
    except Exception:
        logger.debug("verify-guard: pre_llm_call failed", exc_info=True)
    return None


def post_llm_call(session_id="", task_id="", assistant_response=None, **_kw):
    try:
        cfg = _settings()
        if not cfg.get("enabled") or not cfg.get("lessons"):
            return None
        st = _STATE.get(str(session_id or task_id or "_"))
        if not st or not st.get("correction"):
            return None
        m = re.search(r"(?im)^\s*\**lesson\**\s*:\s*(.+)$", _text(assistant_response))
        if m:
            ok = _fill_lesson(cfg, st["correction"][:60].rstrip("…"), m.group(1).strip())
            _log(f"LESSON-RULE s={str(session_id)[:16]} saved={int(ok)} rule=\"{_short(m.group(1), 120)}\"")
        st["correction"] = None
    except Exception:
        logger.debug("verify-guard: post_llm_call failed", exc_info=True)
    return None


def on_session_end(session_id="", task_id="", **_kw):
    try:
        with _LOCK:
            _STATE.pop(str(session_id or task_id or "_"), None)
    except Exception:
        pass
    return None


# ----------------------------------------------------------------------------- thinking middleware
# [B5] Effort ladder (none..ultra). The hard-ask override never lowers an effort Hermes already set
# higher; device-router jobs keep the worker-hook effort (hard -> max, easy -> hermes default medium).
_EFFORT_LEVELS = ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra")


def _effort_rank(v) -> int:
    s = str(v or "").strip().lower()
    if s == "off":
        s = "none"
    return _EFFORT_LEVELS.index(s) if s in _EFFORT_LEVELS else -1


def _pick_effort(sent, configured, job: bool = False, job_effort=None) -> str:
    """[B5] chat: never lower a higher effort, else configured (max). Device-router job briefs:
    job_effort "normal" keeps Hermes' sent default (medium), "max" forces max (or keeps a higher one);
    env-only job runs keep the effort the worker hook passed."""
    cfg = str(configured or "max").strip().lower()
    if _effort_rank(cfg) < 0:
        cfg = "max"
    s = str(sent or "").strip().lower()
    if job_effort == "normal":
        return s if _effort_rank(s) >= 0 else "medium"
    if job_effort == "max":
        return s if _effort_rank(s) > _effort_rank("max") else "max"
    if job and _effort_rank(s) >= 0:
        return s
    if _effort_rank(s) > _effort_rank(cfg):
        return s
    return cfg


def _job_prompt_effort(text):
    """[B5] If the user message is a device-router job prompt, return the job type's reasoning effort
    ("max" | "normal"); None for chat. Uses the deployed job-types.json via tools-B, with a kind-header
    fallback. This makes dispatched jobs obey their job type even when the shared gateway hides the
    worker's HERMES_DEVICE_ROUTER_JOB env var."""
    t = text or ""
    marker = "===== JOB BRIEF ====="
    if marker not in t and "headless job dispatched by the NUC device-router" not in t:
        return None
    brief = t
    i = t.find(marker)
    if i >= 0:
        j = t.find("===== END JOB BRIEF =====", i)
        brief = t[i + len(marker):j if j > i else len(t)]
    kind = ""
    m = re.search(r"(?im)^\s*kind:\s*[\"']?([a-z0-9_-]+)", brief)
    if m:
        kind = m.group(1).lower()
    try:
        import sys as _sys
        tb = r"C:\AI\shared\hermes-tuning\tools-B"
        if tb not in _sys.path:
            _sys.path.insert(0, tb)
        import jobtypes as _jt
        fn = getattr(_jt, "reasoning_for_brief", None)
        return fn(brief) if fn else _jt.reasoning_for(_jt.classify(brief))
    except Exception:
        return "max" if kind in ("game-build", "game-polish", "coding", "review") else "normal"


def llm_request_middleware(request=None, session_id="", turn_id="", model="", api_call_count=0, **_kw):
    try:
        cfg = _settings()
        if not cfg.get("enabled") or not cfg.get("thinking") or not isinstance(request, dict):
            return None
        mdl = str(request.get("model") or model or "")
        if not re.search(str(cfg.get("thinking_model_regex") or DEFAULTS["thinking_model_regex"]), mdl, re.I) or \
                re.search(r"fast|uncensored", mdl, re.I):
            return None
        st = _STATE.get(str(session_id or "_"))
        hard = st.get("hard") if st else None
        why = st.get("hard_why", "") if st else ""
        jee = st.get("job_effort") if st else None
        last = ""
        for m in reversed(request.get("messages") or []):
            if isinstance(m, dict) and m.get("role") == "user":
                last = _text(m.get("content"))
                break
        # [R1-B B4] verify-guard self-review pass inside a job -> max effort even for easy job types
        self_review = bool((st or {}).get("self_review")) or bool(_SELF_REVIEW_RE.match(last.lstrip()))
        job_ctx = bool(_is_job() or jee in ("normal", "max") or (st or {}).get("job"))
        if self_review and job_ctx:
            hard, why, jee = True, "self-review (max effort)", "max"
        elif hard is None:
            hard, why = _classify(last)
        eb = request.get("extra_body") if isinstance(request.get("extra_body"), dict) else {}
        sent = {"thinking": eb.get("thinking"), "reasoning_effort": request.get("reasoning_effort"),
                "reasoning": eb.get("reasoning")}
        if not hard:
            if api_call_count <= 1:
                _log(f"THINK easy s={str(session_id)[:16]} call={api_call_count} model={mdl} hermes_sent={sent} -> unchanged")
            return None
        new = dict(request)
        eb2 = dict(eb)
        eb2["thinking"] = {"type": "enabled"}
        new["extra_body"] = eb2
        # [B5] never lower an effort Hermes already set higher; job briefs obey their job type.
        new["reasoning_effort"] = _pick_effort(request.get("reasoning_effort"), cfg.get("thinking_effort"),
                                               job=bool(_is_job() or job_ctx), job_effort=jee)
        extra = (f" kept={int(str(new['reasoning_effort']).lower() == str(request.get('reasoning_effort') or '').lower())}"
                 f" configured={cfg.get('thinking_effort')} job={int(bool(_is_job() or job_ctx))} job_effort={jee}"
                 f" self_review={int(self_review)}")
        if api_call_count <= 1 or (st and not st.get("think_logged")):
            _log(f"THINK HARD s={str(session_id)[:16]} call={api_call_count} model={mdl} why={why} "
                 f"hermes_sent={sent} -> thinking=enabled reasoning_effort={new['reasoning_effort']}{extra}")
            if st is not None:
                st["think_logged"] = True
        return {"request": new, "source": "verify-guard", "reason": f"thinking on for hard ask ({why})"}
    except Exception:
        logger.debug("verify-guard: llm_request middleware failed", exc_info=True)
        return None


# ----------------------------------------------------------------------------- stop gate
VERIFY_MSG = (
    "[verify-guard] Before you tell Boss this is done: verify the result the way Boss would see it with ONE quick "
    "tool check (re-read the file you changed, re-run the command or test, or load the live page/output). Then "
    "reply with the proof (what you checked and what it showed). If you cannot verify it, say exactly what is "
    "unverified instead of claiming it is done. Do not redo the work and do not mention this note.")


def _error_msg(bad: list) -> str:
    rows = "\n".join(f"- {c['name']} {c['arg']} -> {c['fail']}" for c in bad[-5:])
    return ("[verify-guard] Your draft reply claims success, but these tool calls in this turn FAILED and were not "
            "fixed afterwards:\n" + rows + "\nDo not say done/fixed/working. Either fix it and re-check with a tool, "
            "or rewrite your reply to state plainly what failed and what is still not done. Do not mention this note.")


def _turn_ok(agent, st: dict) -> bool:
    cur = getattr(agent, "_current_turn_id", None)
    return not (cur and st.get("turn") and str(cur) != st["turn"])


def _guard_nudge(agent, final_response):
    cfg = _settings()
    if not cfg.get("enabled"):
        return None
    if _is_job() and not cfg.get("apply_to_jobs"):
        return None
    sid = str(getattr(agent, "session_id", "") or "_")
    st = _STATE.get(sid)
    if not st or not st.get("calls") or not _turn_ok(agent, st):
        return None  # no tool work this turn (chit-chat) -> never any extra call
    text = _text(final_response)
    claims = _claims(text)
    calls = st["calls"]
    bad = _unresolved(calls)
    muts = [i for i, c in enumerate(calls) if c["kind"] == "mutation"]
    last_mut = muts[-1] if muts else -1
    checked_after = (any(c["kind"] == "check" and not c["fail"] for c in calls[last_mut + 1:])
                     or bool(calls[last_mut].get("inline"))) if muts else True
    tag = f"s={sid[:16]} t=..{str(st.get('turn'))[-8:]} calls={len(calls)} muts={len(muts)}"
    cap = int(cfg.get("max_nudges_per_turn") or 2)
    if claims and bad and cfg.get("error_tripwire") and st["nudges"] < cap and st["error_nudged"] < 2:
        st["error_nudged"] += 1
        st["nudges"] += 1
        _log(f"TRIPWIRE {tag} claims={claims[:4]} failed={[(c['name'], c['fail']) for c in bad[-3:]]}")
        return _error_msg(bad)
    if claims and muts and not checked_after and cfg.get("verify_gate") and st["nudges"] < cap \
            and not st["verify_nudged"]:
        st["verify_nudged"] += 1
        st["nudges"] += 1
        _log(f"VERIFY-NUDGE {tag} claims={claims[:4]} last_mutation={calls[last_mut]['name']} {calls[last_mut]['arg'][:80]}")
        return VERIFY_MSG
    verdict = "PASS"
    if claims and bad:
        verdict = "PASS-CAPPED(still claims over failure)"
    elif claims and muts and not checked_after:
        verdict = "PASS-CAPPED(unverified)"
    _log(f"{verdict} {tag} claims={claims[:4]} unresolved={len(bad)} checked_after={int(checked_after)} nudges={st['nudges']}")
    # built-in skills: a verified multi-step success makes the background skill review due now
    try:
        if (cfg.get("skills_autosave") and claims and not bad and muts and checked_after
                and (len(calls) >= int(cfg.get("skills_min_tool_calls") or 2)
                     or any(c.get("steps", 1) >= 3 for c in calls)) and not st.get("skill_bumped")
                and not _is_job()):
            st["skill_bumped"] = True
            iv = int(getattr(agent, "_skill_nudge_interval", 0) or 0)
            if iv > 0 and "skill_manage" in (getattr(agent, "valid_tool_names", None) or ()):
                agent._iters_since_skill = max(int(getattr(agent, "_iters_since_skill", 0) or 0), iv)
                _log(f"SKILL-REVIEW-DUE {tag} (verified multi-step success -> built-in background skill review)")
            try:
                pth = _save_skill(st, calls, text)
                _log(f"SKILL-SAVED {tag} path={pth}")
            except Exception as e:
                _log(f"SKILL-SAVE-FAILED {tag} {type(e).__name__}: {e}")
    except Exception:
        logger.debug("verify-guard: skill bump failed", exc_info=True)
    return None


def _final_note(agent, text: str):
    """Last-resort backstop, run on the final reply text (after the cost footer transform): if the reply
    still claims success although the guard already sent it back and the problem is still there, append a
    plain note so Boss never sees a bare false "done"."""
    cfg = _settings()
    if not cfg.get("enabled") or (_is_job() and not cfg.get("apply_to_jobs")):
        return None
    sid = str(getattr(agent, "session_id", "") or "_")
    st = _STATE.get(sid)
    if not st or not st.get("calls") or not _turn_ok(agent, st):
        return None
    body = _strip_footer(text)
    claims = _claims(body)
    if not claims:
        return None
    calls = st["calls"]
    bad = _unresolved(calls)
    muts = [i for i, c in enumerate(calls) if c["kind"] == "mutation"]
    last_mut = muts[-1] if muts else -1
    checked_after = (any(c["kind"] == "check" and not c["fail"] for c in calls[last_mut + 1:])
                     or bool(calls[last_mut].get("inline"))) if muts else True
    note = None
    if bad and st.get("error_nudged") and cfg.get("error_tripwire"):
        note = ("Not done: " + "; ".join(f"{c['name']} failed ({c['fail']})" for c in bad[-3:])
                + " in this turn and was not fixed afterwards.")
    elif muts and not checked_after and st.get("verify_nudged") and cfg.get("verify_gate"):
        note = "Unverified: the result was not re-checked after the last change, so treat it as not confirmed."
    if not note or note in text:
        return None
    _log(f"ANNOTATE s={sid[:16]} claims={claims[:4]} note=\"{note[:120]}\"")
    return text.rstrip() + "\n\n" + note


def _install_final_note() -> bool:
    try:
        import agent.turn_finalizer as tf
    except Exception:
        logger.warning("verify-guard: agent.turn_finalizer not importable; final note off", exc_info=True)
        return False
    orig = getattr(tf, "_vg_original_transform", None) or tf.apply_llm_output_transform
    tf._vg_original_transform = orig

    def _vg_apply_llm_output_transform(agent, final_response, **kw):
        out = orig(agent, final_response, **kw)
        try:
            import sys
            mod = sys.modules.get(__name__)
            fn = getattr(mod, "_final_note", None) or _final_note
            resp, transformed, pre = out
            if isinstance(resp, str) and resp:
                new = fn(agent, resp)
                if new:
                    return new, True, (pre if transformed else resp)
        except Exception:
            logger.debug("verify-guard: final note failed (unchanged)", exc_info=True)
        return out

    _vg_apply_llm_output_transform._verify_guard = True
    tf.apply_llm_output_transform = _vg_apply_llm_output_transform
    return True


def _install_gate() -> bool:
    try:
        import agent.turn_stop_gates as tsg
    except Exception:
        logger.warning("verify-guard: agent.turn_stop_gates not importable; stop gate off", exc_info=True)
        return False
    orig = getattr(tsg, "_vg_original_pre_verify", None) or tsg._pre_verify_nudge
    tsg._vg_original_pre_verify = orig
    this_guard = _guard_nudge

    def _vg_pre_verify_nudge(agent, final_response, attempt):
        msg = orig(agent, final_response, attempt)
        if msg:
            return msg
        try:
            import sys
            mod = sys.modules.get(__name__)
            fn = getattr(mod, "_guard_nudge", None) or this_guard
            return fn(agent, final_response)
        except Exception:
            logger.debug("verify-guard: gate failed (allowing)", exc_info=True)
            return None

    _vg_pre_verify_nudge._verify_guard = True
    tsg._pre_verify_nudge = _vg_pre_verify_nudge
    return True


def register(ctx) -> None:
    ctx.register_hook("post_tool_call", post_tool_call)
    ctx.register_hook("pre_llm_call", pre_llm_call)
    ctx.register_hook("post_llm_call", post_llm_call)
    ctx.register_hook("on_session_end", on_session_end)
    try:
        ctx.register_middleware("llm_request", llm_request_middleware)
    except Exception:
        logger.warning("verify-guard: could not register llm_request middleware (thinking off)", exc_info=True)
    gate = _install_gate()
    note = _install_final_note()
    _log(f"LOADED v1.0.5 pid={os.getpid()} gate={int(gate)} note={int(note)} job={int(_is_job())} home={_home()}")
