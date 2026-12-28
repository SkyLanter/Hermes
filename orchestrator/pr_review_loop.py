#!/usr/bin/env python3
"""Automatic review-fix loop engine for priority PRs (durable per-PR state machine).

Loop per PR (both reviewers must PASS the exact same head SHA before merge):

    deepseek_review --FAIL--> deepseek_fix (commit+push) --> deepseek_review (new head SHA)
           |
         PASS (same SHA)
           v
    sonnet_review ----FAIL----> sonnet_fix (commit+push) --> deepseek_review (new head SHA)
           |
         PASS (same SHA as DeepSeek)
           v
         merge (gated) --> done (merged) --report-->

Any push moves the head SHA. A PASS is only valid for the SHA that was reviewed:
after any new commit both reviewers run again on the new SHA (same-SHA rule).

Pure engine: all side effects go through the injected adapters object
(get_pr, review, fix, merge, report). State is one JSON file, saved atomically
after every step, so a crash or restart resumes from the saved stage.

Schema and invocation contract: docs/PR-REVIEW-LOOP.md.
"""
from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

STATE_SCHEMA = "hermes-pr-review-loop/1"
REVIEWERS = ("deepseek", "sonnet")
STAGES = ("deepseek_review", "deepseek_fix", "sonnet_review", "sonnet_fix", "merge", "done", "blocked")
MERGE_WAIT_REASONS = frozenset({"draft", "checks not green", "no boss ok on head sha",
                                "mergeable status unknown"})
SIGNATURE_FIELDS = ("Reviewer", "Model", "Commit reviewed", "Date (PT)", "Verdict", "Signed-off")
SIGNATURE_PLACEHOLDERS = frozenset({"", "todo", "tbd", "n/a", "na", "none", "pending"})


def merge_conflict(pr):
    """True when the PR says the branch conflicts; a conflict is never merged.

    GitHub returns the string enum "MERGEABLE", "CONFLICTING" or "UNKNOWN". Older
    callers pass the boolean False, so both shapes are treated as a conflict.
    mergeStateStatus UNKNOWN/DIRTY is not treated as a conflict: it waits instead.
    """
    if not isinstance(pr, dict):
        return False
    mergeable = pr.get("mergeable")
    if mergeable is False:
        return True
    if str(mergeable).strip().upper() == "CONFLICTING":
        return True
    return bool(pr.get("has_conflict") or pr.get("conflict"))


def mergeability_unknown(pr):
    """True when GitHub has not reported a usable mergeable answer yet (wait, never block)."""
    if not isinstance(pr, dict):
        return True
    mergeable = pr.get("mergeable")
    if isinstance(mergeable, bool):
        if mergeable is False:
            return False  # explicit conflict (handled by merge_conflict)
        state = "MERGEABLE"
    else:
        state = str(mergeable or "").strip().upper()
    if state == "CONFLICTING":
        return False
    if state != "MERGEABLE":
        return True
    merge_state = str(pr.get("mergeStateStatus") or "").strip().upper()
    return merge_state in ("UNKNOWN", "DIRTY")


_SIG_HEADING_RE = re.compile(r"(?im)^[ \t]*##[ \t]*Review signature[ \t]*$")


def _split_signature_section(text):
    """Split text into (text through heading, section body, tail after the next heading).
    Returns (None, None, None) when there is no Review signature section."""
    m = _SIG_HEADING_RE.search(text)
    if not m:
        return None, None, None
    start = m.end()
    nxt = re.search(r"(?m)^[ \t]*#{1,6}[ \t]+\S", text[start:])
    end = start + nxt.start() if nxt else len(text)
    return text[:start], text[start:end], text[end:]


def parse_review_signature(body):
    """Read the PR body's Review signature section into a {field: value} dict (empty fields kept).
    Only labels inside the '## Review signature' section are matched."""
    text = str(body or "")
    _, section, _ = _split_signature_section(text)
    if section is None:
        return {}
    out = {}
    for label in SIGNATURE_FIELDS:
        m = re.search(r"(?im)^[ \t]*" + re.escape(label) + r"[ \t]*:[ \t]*(.*)$", section)
        if m:
            out[label] = m.group(1).strip()
    return out


def review_signature_problem(body, sha):
    """None when the PR body carries a complete PASS signature for this exact head SHA, else the reason."""
    sig = parse_review_signature(body)
    if not sig:
        return "review signature missing"
    for label in SIGNATURE_FIELDS:
        val = sig.get(label) or ""
        if val.startswith("<") or val.strip().lower() in SIGNATURE_PLACEHOLDERS:
            return f"review signature incomplete: {label}"
    want = str(sha or "").strip().lower()
    got = sig["Commit reviewed"].strip().lower()
    if len(want) != 40 or len(got) != 40 or got != want:
        return "review signature commit does not match head sha"
    if sig["Verdict"].strip().upper() != "PASS":
        return "review signature verdict is not PASS"
    return None


def fill_review_signature(body, fields):
    """Return body with the Review signature section fields filled; appends the section when absent."""
    text = str(body or "")
    head, section, tail = _split_signature_section(text)
    if section is None:
        if text and not text.endswith("\n"):
            text += "\n"
        head = text + ("\n" if text else "") + "## Review signature\n"
        section = "\n"
        tail = ""
    for label in SIGNATURE_FIELDS:
        value = str((fields or {}).get(label) or "").strip()
        if not value:
            continue
        pat = re.compile(r"(?im)^([ \t]*" + re.escape(label) + r"[ \t]*:).*$")
        if pat.search(section):
            section = pat.sub(lambda m, v=value: f"{m.group(1)} {v}", section, count=1)
        else:
            if not section.endswith("\n"):
                section += "\n"
            section += f"{label}: {value}\n"
    return head + section + tail


def _now_pt_str():
    try:
        from zoneinfo import ZoneInfo
        tz = ZoneInfo("America/Los_Angeles")
    except Exception:
        tz = timezone(timedelta(hours=-8))
    return datetime.now(tz).strftime("%Y-%m-%d %H:%M PT")


def render_review_signature(body, reviewer, model, sha, verdict="PASS", date_pt=None, signed_off=""):
    """Fill the PR body's Review signature block with the given review result and return the new body."""
    now_pt = date_pt or _now_pt_str()
    return fill_review_signature(body, {
        "Reviewer": reviewer, "Model": model, "Commit reviewed": sha,
        "Date (PT)": now_pt, "Verdict": verdict, "Signed-off": signed_off or reviewer,
    })

DEFAULT_CONFIG = {
    "max_fix_rounds": 3,
    "max_review_attempts": 3,
    "max_fix_attempts": 2,
    "max_merge_attempts": 3,
    "max_sign_attempts": 3,
    "max_sign_total_attempts": 9,  # total sign_review calls per head across ticks before blocking
    "max_transient_errors": 5,
    "stale_lease_s": 3600,  # above fix_timeout_s (1800); a lease covers one adapter call
    "lock_stale_s": 7200,   # above review_timeout_s + fix_timeout_s (3300); refreshed each step
    "merge_policy": "boss_ok",  # boss_ok is the ONLY live policy: Boss OK naming the exact head SHA; anything else is refused
    "merge_policy_overrides": {},  # explicit per-PR policy override, {"<pr number>": "boss_ok"}; never read from reviewer.json
    "require_checks": True,
    "priority_prs": [12, 13, 15, 20, 24, 25, 26, 27, 28],
    "repo": "",
}


class StateError(ValueError):
    """The state file exists but cannot be trusted; it is never overwritten."""


class FixerUnavailable(RuntimeError):
    """No fixer is configured for this reviewer."""


class LockBusy(RuntimeError):
    """Another live tick holds the state lock."""


class StateLock:
    """Exclusive lock file beside the state file, held for a whole tick.

    O_CREAT|O_EXCL makes acquisition atomic on Windows and POSIX. A lock older than stale_s
    is treated as left by a crashed tick and taken over once; a fresh one means another
    tick is running and this tick must return busy instead of racing it.
    """

    def __init__(self, state_path, stale_s, clock, pid=None):
        self.path = Path(str(state_path) + ".lock")
        self.stale_s = float(stale_s)
        self._clock = clock
        self._pid = os.getpid() if pid is None else pid
        self.held = False

    def _read_lock(self):
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def _payload(self):
        return json.dumps({"pid": self._pid, "at": float(self._clock())})

    def _age(self):
        data = self._read_lock()
        if isinstance(data, dict):
            try:
                return float(self._clock()) - float(data.get("at") or 0)
            except (TypeError, ValueError):
                pass
        # Unreadable or partial lock file: age it from the file mtime, never treat it as
        # stale just because it cannot be parsed (a fresh file stays owned by its tick).
        try:
            return time.time() - self.path.stat().st_mtime
        except OSError:
            return self.stale_s + 1

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        for _ in range(2):
            try:
                fd = os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                age = self._age()
                if age < self.stale_s:
                    data = self._read_lock()
                    pid = data.get("pid") if isinstance(data, dict) else "?"
                    raise LockBusy(f"state lock {self.path.name} held by pid {pid} for {age:.0f}s")
                try:
                    self.path.unlink()
                except OSError as exc:
                    raise LockBusy(f"stale state lock {self.path.name} could not be cleared: {exc}") from exc
                continue
            try:
                os.write(fd, self._payload().encode("utf-8"))
            finally:
                os.close(fd)
            self.held = True
            return self
        raise LockBusy(f"could not acquire state lock {self.path.name}")

    def __exit__(self, *exc):
        if self.held:
            try:
                self.path.unlink()
            except OSError:
                pass
            self.held = False
        return False

    def refresh(self):
        """Heartbeat: atomically bump the lock timestamp (temp file + replace)."""
        if not self.held:
            return
        tmp = self.path.with_name(self.path.name + f".{os.getpid()}.tmp")
        try:
            tmp.write_text(self._payload(), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError:
            try:
                tmp.unlink()
            except OSError:
                pass


def _iso(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(float(ts)))


def new_record(repo, number, title=""):
    return {
        "repo": repo,
        "number": int(number),
        "title": title,
        "head_sha": "",
        "stage": "deepseek_review",
        "status": "pending",
        "blocked_reason": None,
        "deepseek": _new_reviewer(),
        "sonnet": _new_reviewer(),
        "merge": {"attempts": 0, "last_error": None, "merged_sha": None},
        "lease": None,
        "transient_errors": 0,
        "reported": {"merged": False, "blocked": False},
        "history": [],
        "created_at": None,
        "updated_at": None,
    }


def _new_reviewer():
    return {
        "sha": None,
        "verdict": None,
        "attempts": 0,
        "fix_rounds": 0,
        "fix_attempts": 0,
        "sign_attempts": 0,
        "notes": "",
        "last_error": None,
    }


def empty_state(now=None):
    return {
        "schema": STATE_SCHEMA,
        "version": 1,
        "updated_at": _iso(now if now is not None else time.time()),
        "prs": {},
    }


LEGACY_STAGES = {"opus_review": "sonnet_review", "opus_fix": "sonnet_fix"}


def _migrate_legacy(state):
    """Move a pre-Sonnet state record onto the sonnet slot in place (slot key, stages, events)."""
    for rec in state.get("prs", {}).values():
        if not isinstance(rec, dict):
            continue
        migrated_pass = False
        migrated = False
        if "opus" in rec and "sonnet" not in rec:
            migrated = True
            old = rec.pop("opus")
            if isinstance(old, dict):
                if old.get("verdict") == "pass":
                    migrated_pass = True  # an Opus PASS is NOT a Sonnet 5.6 PASS
                old = dict(old, sha=None, verdict=None, notes="")
            rec["sonnet"] = old
        elif "opus" in rec:
            migrated = True
            rec.pop("opus", None)
        if rec.get("stage") in LEGACY_STAGES:
            rec["stage"] = LEGACY_STAGES[rec["stage"]]
        if migrated and rec.get("stage") in ("sonnet_fix", "merge", "sonnet_review") \
                and (rec.get("stage") == "sonnet_fix" or migrated_pass):
            # Legacy opus_fix records have no valid findings to fix, and an Opus PASS is not
            # a Sonnet 5.6 PASS: send both back for a fresh review on this head.
            rec["stage"] = "deepseek_review"
            rec["status"] = "pending"
        lease = rec.get("lease")
        if isinstance(lease, dict) and lease.get("stage") in LEGACY_STAGES:
            lease["stage"] = LEGACY_STAGES[lease["stage"]]
        for h in rec.get("history") or []:
            if isinstance(h, dict):
                if h.get("stage") in LEGACY_STAGES:
                    h["stage"] = LEGACY_STAGES[h["stage"]]
                ev = h.get("event")
                if isinstance(ev, str) and ev.startswith("opus_"):
                    h["event"] = "sonnet_" + ev[len("opus_"):]
    return state


def load_state(path):
    """Load the state file. Missing file gives a fresh state; corrupt content raises StateError."""
    p = Path(path)
    if not p.exists():
        return empty_state()
    try:
        raw = p.read_text(encoding="utf-8")
        data = json.loads(raw) if raw.strip() else None
    except (OSError, ValueError) as exc:
        raise StateError(f"state file {p} is unreadable: {exc}") from exc
    if not isinstance(data, dict) or data.get("schema") != STATE_SCHEMA or not isinstance(data.get("prs"), dict):
        raise StateError(f"state file {p} does not match schema {STATE_SCHEMA}")
    _migrate_legacy(data)
    return data


def save_state(path, state, now=None):
    """Atomic save: write tmp beside the file, then replace."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    state["updated_at"] = _iso(now if now is not None else time.time())
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=False), encoding="utf-8")
    os.replace(tmp, p)


def merge_gate_reason(rec, pr, sha, cfg):
    """None when the PR may be merged now, otherwise the reason it must wait or reroute."""
    # Merge policy is checked FIRST so any non-boss_ok config fails closed immediately,
    # never masked by a wait reason (unknown mergeable, missing signature).
    overrides = cfg.get("merge_policy_overrides") or {}
    policy = str(overrides.get(str(rec.get("number")), cfg.get("merge_policy") or "boss_ok") or "boss_ok").strip()
    if policy != "boss_ok":
        return f"unknown merge policy {policy}"  # boss_ok is the only live policy; there is no silent bypass
    state = str(pr.get("state") or "OPEN").upper()
    if state != "OPEN" or pr.get("merged") or pr.get("mergedAt") or state == "MERGED":
        return "not open"
    if pr.get("isDraft"):
        return "draft"
    if not sha or str(pr.get("headRefOid") or "") != sha:
        return "head sha mismatch"
    ds, op = rec["deepseek"], rec["sonnet"]
    if ds["verdict"] != "pass" or str(ds["sha"] or "") != sha:
        return "no deepseek pass on head sha"
    if op["verdict"] != "pass" or str(op["sha"] or "") != sha:
        return "no sonnet pass on head sha"
    if str(ds["sha"] or "") != str(op["sha"] or ""):
        return "review sha mismatch"
    if cfg.get("require_checks", True):
        checks = pr.get("checks")
        if not checks or not all(str(c.get("conclusion") or "").upper() in ("SUCCESS", "SKIPPED", "NEUTRAL")
                                 for c in checks):
            return "checks not green"
    if merge_conflict(pr):
        return "merge conflict: PR is not mergeable"
    if mergeability_unknown(pr):
        # GitHub reports UNKNOWN (or False/DIRTY) while it computes mergeability: wait, never block.
        return "mergeable status unknown"
    sig_problem = review_signature_problem(pr.get("body"), sha)
    if sig_problem:
        return sig_problem
    if pr.get("boss_ok") is not True or str(pr.get("boss_ok_sha") or "").lower() != sha.lower():
        return "no boss ok on head sha"
    return None


class PrReviewLoop:
    """One engine over a state file. Call tick(numbers) repeatedly until every PR is done or blocked."""

    def __init__(self, state_path, adapters, config=None, now=None):
        self.state_path = Path(state_path)
        self.adapters = adapters
        cfg = dict(DEFAULT_CONFIG)
        if config:
            cfg.update(config)
        self.cfg = cfg
        self._clock = now
        self._lock = None
        self.state = load_state(self.state_path)

    # -- clock / helpers -------------------------------------------------
    def _t(self):
        return float(self._clock() if callable(self._clock) else (self._clock if self._clock is not None else time.time()))

    def _call(self, name, *args):
        fn = getattr(self.adapters, name)
        return fn(*args)

    def _save(self):
        save_state(self.state_path, self.state, now=self._t())

    def _heartbeat(self, rec=None):
        """Refresh the tick lock (and the running lease when given) before/after adapter calls."""
        if self._lock is not None:
            self._lock.refresh()
        if rec is not None and rec.get("lease"):
            rec["lease"]["at"] = self._t()

    def _history(self, rec, event, detail=""):
        rec["history"].append({"at": _iso(self._t()), "stage": rec["stage"], "event": event, "detail": str(detail)[:400]})
        rec["history"] = rec["history"][-200:]
        rec["updated_at"] = _iso(self._t())

    def _report(self, rec, event):
        if rec["reported"].get(event):
            return
        payload = {
            "repo": rec.get("repo") or self.cfg.get("repo") or "",
            "number": rec["number"],
            "event": event,
            "stage": rec["stage"],
            "status": rec["status"],
            "head_sha": rec.get("head_sha"),
            "blocked_reason": rec.get("blocked_reason"),
            "deepseek": {"sha": rec["deepseek"]["sha"], "verdict": rec["deepseek"]["verdict"]},
            "sonnet": {"sha": rec["sonnet"]["sha"], "verdict": rec["sonnet"]["verdict"]},
            "merged_sha": rec["merge"].get("merged_sha"),
        }
        try:
            self._call("report", payload)
        except Exception as exc:
            # Mark the event reported only after the adapter succeeded; a failed report is
            # retried on the next tick instead of being lost.
            rec["last_report_error"] = f"{type(exc).__name__}: {exc}"[:300]
            self._history(rec, "report_error", rec["last_report_error"])
            return
        rec["reported"][event] = True
        rec.pop("last_report_error", None)

    def _block(self, rec, reason):
        rec["stage"] = "blocked"
        rec["status"] = "blocked"
        rec["blocked_reason"] = str(reason)[:300]
        rec["lease"] = None
        self._history(rec, "blocked", reason)
        self._report(rec, "blocked")
        return {"event": "blocked", "detail": rec["blocked_reason"]}

    def _reset_for_head(self, rec):
        """A new head SHA invalidates every per-SHA review result and its counters."""
        for rv in REVIEWERS:
            r = rec[rv]
            r.update(sha=None, verdict=None, attempts=0, fix_attempts=0, sign_attempts=0, notes="", last_error=None)
            # fix_rounds stays: it bounds total fix pushes over the PR's life.
        rec["merge"] = {"attempts": 0, "last_error": None, "merged_sha": rec["merge"].get("merged_sha")}
        rec["lease"] = None

    def _active_reviewer(self, stage):
        return "sonnet" if stage.startswith("sonnet") else "deepseek"

    # -- main entry ------------------------------------------------------
    def tick(self, numbers):
        """Advance each listed PR by one step. Saves state after each PR. Never raises for a PR error."""
        try:
            with StateLock(self.state_path, float(self.cfg.get("lock_stale_s") or 7200), self._t) as lock:
                self._lock = lock
                if self.state_path.exists():
                    # Re-read under the lock so a tick never races another writer with stale state.
                    self.state = load_state(self.state_path)
                results = []
                for raw in numbers:
                    self._heartbeat()  # keep lock fresh across a multi-step tick
                    number = int(raw)
                    key = str(number)
                    rec = self.state["prs"].get(key)
                    if rec is None:
                        rec = new_record(self.cfg.get("repo") or "", number)
                        rec["created_at"] = _iso(self._t())
                        self.state["prs"][key] = rec
                    try:
                        step = self._advance(rec, number)
                    except Exception as exc:  # keep other PRs moving; this PR records the failure
                        step = self._block(rec, f"engine error: {type(exc).__name__}: {exc}")
                    self._save()
                    results.append(self._summary(rec, step))
                return {"ok": True, "updated_at": _iso(self._t()), "prs": results}
        except LockBusy as exc:
            step = {"event": "busy", "detail": str(exc)}
            summaries = []
            for raw in numbers:
                number = int(raw)
                rec = self.state["prs"].get(str(number))
                if rec is None:
                    summaries.append({"number": number, "repo": self.cfg.get("repo") or "", "stage": None,
                                      "status": "busy", "head_sha": None, "blocked_reason": None,
                                      "deepseek": None, "sonnet": None, "merge": None, "step": step})
                else:
                    summaries.append(self._summary(rec, step))
            return {"ok": True, "busy": True, "detail": str(exc), "updated_at": _iso(self._t()),
                    "prs": summaries}
        finally:
            self._lock = None

    def status(self):
        return {"ok": True, "updated_at": self.state.get("updated_at"),
                "prs": [self._summary(rec, None) for _, rec in sorted(self.state["prs"].items())]}

    def reset(self, number):
        """Manual unblock: start the PR again from deepseek_review with fresh counters.

        Takes the same state lock as tick and re-reads the state under it, so a reset never
        races a running tick.
        """
        key = str(int(number))
        try:
            with StateLock(self.state_path, float(self.cfg.get("lock_stale_s") or 7200), self._t):
                if self.state_path.exists():
                    self.state = load_state(self.state_path)
                rec = self.state["prs"].get(key)
                if rec is None:
                    raise StateError(f"PR {key} is not in state")
                rec["stage"] = "deepseek_review"
                rec["status"] = "pending"
                rec["blocked_reason"] = None
                rec["lease"] = None
                rec["head_sha"] = ""
                rec["transient_errors"] = 0
                rec["deepseek"] = _new_reviewer()
                rec["sonnet"] = _new_reviewer()
                rec["merge"] = {"attempts": 0, "last_error": None, "merged_sha": None}
                rec["reported"] = {"merged": False, "blocked": False}
                rec.pop("last_report_error", None)
                self._history(rec, "manual_reset", key)
                self._save()
                return self._summary(rec, None)
        except LockBusy as exc:
            raise StateError(f"PR {key} reset skipped: {exc}") from exc

    # -- state machine ---------------------------------------------------
    def _advance(self, rec, number):
        now = self._t()
        if rec["stage"] == "done":
            if rec.get("status") == "done":
                self._report(rec, "merged")  # retries a failed report; no-op once reported
            return {"event": "done", "detail": rec["status"]}
        if rec["stage"] == "blocked":
            self._report(rec, "blocked")  # retries a failed report; no-op once reported
            return {"event": "blocked", "detail": rec["blocked_reason"]}
        try:
            pr = self._call("get_pr", number)
        except Exception as exc:
            rec["transient_errors"] = int(rec.get("transient_errors") or 0) + 1
            cap = int(self.cfg.get("max_transient_errors") or 5)
            msg = f"{type(exc).__name__}: {exc}"
            if rec["transient_errors"] >= cap:
                return self._block(rec, f"get_pr failed {rec['transient_errors']} times: {msg}")
            rec["last_error"] = msg[:300]
            rec["status"] = "pending"
            self._history(rec, "get_pr_error", rec["last_error"])
            return {"event": "get_pr_error", "detail": rec["last_error"]}
        if not isinstance(pr, dict):
            return self._block(rec, "PR not found")
        if rec.get("transient_errors"):
            rec["transient_errors"] = 0
        sha = str(pr.get("headRefOid") or "").strip()
        if not sha:
            return self._block(rec, "PR head sha missing")
        state = str(pr.get("state") or "OPEN").upper()
        merged = bool(pr.get("merged") or pr.get("mergedAt") or state == "MERGED")
        old_sha = str(rec.get("head_sha") or "")
        rec["head_sha"] = sha
        if merged:
            rec["stage"] = "done"
            rec["status"] = "done"
            rec["merge"]["merged_sha"] = (rec["merge"].get("merged_sha")
                                         or str(pr.get("merge_commit") or "") or sha)
            rec["lease"] = None
            if not any(h["event"] in ("merged", "already_merged") for h in rec["history"]):
                self._history(rec, "already_merged", sha)
            self._report(rec, "merged")
            return {"event": "merged", "detail": sha}
        if state != "OPEN":
            rec["stage"] = "done"
            rec["status"] = "closed"
            rec["lease"] = None
            self._history(rec, "closed", state)
            return {"event": "closed", "detail": state}
        if rec.get("lease") and rec["lease"].get("stage") == rec["stage"] and rec["lease"].get("sha") == sha:
            age = now - float(rec["lease"].get("at") or 0)
            if age < float(self.cfg["stale_lease_s"]):
                rec["status"] = "running"
                return {"event": "busy", "detail": rec["stage"]}
            rec["lease"] = None
            self._history(rec, "lease_expired", f"{rec['stage']} {sha}")
            self._count_crash(rec, rec["stage"])
        # same-SHA rule: any head change starts again from DeepSeek on the new SHA
        if rec["stage"] == "deepseek_review":
            if (old_sha and old_sha != sha) or (rec["deepseek"]["sha"] and rec["deepseek"]["sha"] != sha):
                self._reset_for_head(rec)
                self._history(rec, "head_changed", f"{old_sha} -> {sha}")
        elif rec["stage"] in ("deepseek_fix", "sonnet_review", "sonnet_fix", "merge"):
            if old_sha and old_sha != sha:
                self._reset_for_head(rec)
                rec["stage"] = "deepseek_review"
                rec["status"] = "pending"
                self._history(rec, "head_changed", f"{old_sha} -> {sha}")
        if rec["stage"] in ("deepseek_review", "sonnet_review"):
            return self._do_review(rec, number, pr, sha)
        if rec["stage"] in ("deepseek_fix", "sonnet_fix"):
            return self._do_fix(rec, number, pr, sha)
        if rec["stage"] == "merge":
            return self._do_merge(rec, number, pr, sha)
        return self._block(rec, f"unknown stage {rec['stage']}")

    def _count_crash(self, rec, stage):
        if stage in ("deepseek_review", "sonnet_review"):
            rv = "deepseek" if stage == "deepseek_review" else "sonnet"
            rec[rv]["attempts"] += 1
        elif stage in ("deepseek_fix", "sonnet_fix"):
            rv = "deepseek" if stage == "deepseek_fix" else "sonnet"
            rec[rv]["fix_attempts"] += 1
        elif stage == "merge":
            rec["merge"]["attempts"] += 1

    def _merge_policy_for(self, rec):
        """Effective merge policy for this PR: explicit per-PR override wins over the run policy."""
        overrides = self.cfg.get("merge_policy_overrides") or {}
        return str(overrides.get(str(rec.get("number")), self.cfg.get("merge_policy") or "boss_ok") or "boss_ok").strip()

    def _both_passed_on_sha(self, rec, sha):
        """True only when BOTH reviewers passed the exact same full head SHA."""
        for rv in REVIEWERS:
            r = rec[rv]
            if r.get("verdict") != "pass" or str(r.get("sha") or "") != str(sha or ""):
                return False
        return True

    def _do_review(self, rec, number, pr, sha):
        rv = "deepseek" if rec["stage"] == "deepseek_review" else "sonnet"
        r = rec[rv]
        cfg = self.cfg
        if rv == "sonnet" and self._merge_policy_for(rec) != "boss_ok" and r["verdict"] == "pass":
            # A refused merge policy must never write a live signature; send straight to the
            # merge gate, which blocks on unknown merge policy before touching the PR.
            rec["stage"] = "merge"
            rec["status"] = "pending"
            return {"event": "reroute", "detail": "invalid merge policy"}
        if (rv == "sonnet" and r["verdict"] == "pass" and str(r["sha"] or "") == sha
                and self._both_passed_on_sha(rec, sha)
                and hasattr(self.adapters, "sign_review") and self._merge_policy_for(rec) == "boss_ok"):
            # Sonnet already passed this SHA but the signature write failed last time: retry signing
            # instead of running the review again or blocking at the merge gate.
            ok, err = self._sign_with_retries(rec, number, sha, pr)
            if not ok:
                r["last_error"] = err
                if int(r.get("sign_attempts") or 0) >= max(1, int(cfg.get("max_sign_total_attempts") or 9)):
                    return self._block(rec, f"sonnet {err}")
                rec["status"] = "waiting"
                return {"event": "review_sign_error", "detail": err}
            self._history(rec, "review_signed", sha)
            rec["stage"] = "merge"
            rec["status"] = "pending"
            return {"event": "sonnet_pass", "detail": sha}
        if r["attempts"] >= int(cfg["max_review_attempts"]):
            return self._block(rec, f"{rv} review attempts cap ({cfg['max_review_attempts']})")
        if rv == "sonnet":
            ds = rec["deepseek"]
            if ds["verdict"] != "pass" or str(ds["sha"] or "") != sha:
                rec["stage"] = "deepseek_review"
                rec["status"] = "pending"
                self._history(rec, "deepseek_pass_required", sha)
                return {"event": "reroute", "detail": "no deepseek pass on this sha"}
        rec["lease"] = {"stage": rec["stage"], "sha": sha, "at": self._t()}
        rec["status"] = "running"
        self._save()
        self._heartbeat(rec)
        try:
            res = self._call("review", rv, number, sha, pr) or {}
        except Exception as exc:
            res = {"verdict": "error", "why": f"{type(exc).__name__}: {exc}"}
        self._heartbeat(rec)
        rec["lease"] = None
        if not isinstance(res, dict):
            res = {"verdict": "error", "why": "review adapter returned no dict"}
        verdict = str(res.get("verdict") or "error").strip().lower()
        got_sha = str(res.get("sha") or "").strip()
        r["attempts"] += 1
        if verdict in ("pass", "fail"):
            if got_sha.lower() != sha.lower():
                # same-SHA check: a verdict that does not name the exact reviewed SHA never counts
                r["last_error"] = f"stale review: verdict {verdict} names {got_sha or '?'}, expected {sha}"
                self._history(rec, "stale_review", f"{rv} {verdict} for {got_sha or '?'} asked {sha}")
                if r["attempts"] >= int(cfg["max_review_attempts"]):
                    return self._block(rec, f"{rv} stale review cap ({cfg['max_review_attempts']})")
                rec["status"] = "pending"
                return {"event": "stale_review", "detail": got_sha}
            r.update(sha=sha, verdict=verdict, last_error=None)
            if verdict == "pass":
                r["notes"] = ""
                if rv == "sonnet" and hasattr(self.adapters, "sign_review") \
                        and self._both_passed_on_sha(rec, sha) \
                        and self._merge_policy_for(rec) == "boss_ok":
                    # The review step fills the PR body's Review signature block before the merge gate reads it.
                    ok, err = self._sign_with_retries(rec, number, sha, pr)
                    if not ok:
                        # Never advance to merge unsigned: wait and retry, or block once the cap is hit.
                        r["last_error"] = err
                        if int(r.get("sign_attempts") or 0) >= max(1, int(cfg.get("max_sign_total_attempts") or 9)):
                            return self._block(rec, f"sonnet {err}")
                        rec["stage"] = "sonnet_review"
                        rec["status"] = "waiting"
                        return {"event": "review_sign_error", "detail": err}
                    self._history(rec, "review_signed", sha)
                rec["stage"] = "sonnet_review" if rv == "deepseek" else "merge"
                rec["status"] = "pending"
                self._history(rec, f"{rv}_pass", sha)
                return {"event": f"{rv}_pass", "detail": sha}
            r["notes"] = str(res.get("detail") or res.get("notes") or "")[:8000]
            if r["fix_rounds"] >= int(cfg["max_fix_rounds"]):
                return self._block(rec, f"{rv} fix rounds cap ({cfg['max_fix_rounds']})")
            r["fix_rounds"] += 1
            r["fix_attempts"] = 0
            rec["stage"] = "deepseek_fix" if rv == "deepseek" else "sonnet_fix"
            rec["status"] = "pending"
            self._history(rec, f"{rv}_fail_fix_requested", f"round {r['fix_rounds']} sha {sha}")
            return {"event": f"{rv}_fail", "detail": sha}
        r["last_error"] = str(res.get("why") or res.get("error") or res.get("detail") or "review error")[:300]
        self._history(rec, f"{rv}_review_error", r["last_error"])
        if r["attempts"] >= int(cfg["max_review_attempts"]):
            return self._block(rec, f"{rv} review attempts cap ({cfg['max_review_attempts']})")
        rec["status"] = "pending"
        return {"event": f"{rv}_review_error", "detail": r["last_error"]}

    def _sign_with_retries(self, rec, number, sha, pr):
        """Write the review signature into the PR body, retrying transient sign_review failures.
        Bounded per tick (max_sign_attempts) AND in total per head (max_sign_total_attempts)
        so a permanent gh pr edit failure blocks instead of retrying forever."""
        per_tick = max(1, int(self.cfg.get("max_sign_attempts") or 3))
        total_cap = max(1, int(self.cfg.get("max_sign_total_attempts") or 9))
        r = rec["sonnet"]
        last_err = "sign_review did not run"
        for _ in range(min(per_tick, max(0, total_cap - int(r.get("sign_attempts") or 0)))):
            r["sign_attempts"] = int(r.get("sign_attempts") or 0) + 1
            rec["lease"] = {"stage": rec["stage"], "sha": sha, "at": self._t()}
            rec["status"] = "running"
            self._save()
            self._heartbeat(rec)
            try:
                self._call("sign_review", number, sha, rec, pr)
                rec["lease"] = None
                return True, None
            except Exception as exc:
                rec["lease"] = None
                last_err = f"{type(exc).__name__}: {exc}"
                self._history(rec, "review_sign_error", last_err)
        if int(r.get("sign_attempts") or 0) >= total_cap:
            return False, f"sign attempts cap ({total_cap}): {last_err}"
        return False, last_err

    def _do_fix(self, rec, number, pr, sha):
        rv = "deepseek" if rec["stage"] == "deepseek_fix" else "sonnet"
        r = rec[rv]
        cfg = self.cfg
        if r["fix_attempts"] >= int(cfg["max_fix_attempts"]):
            return self._block(rec, f"{rv} fix attempts cap ({cfg['max_fix_attempts']})")
        rec["lease"] = {"stage": rec["stage"], "sha": sha, "at": self._t()}
        rec["status"] = "running"
        self._save()
        self._heartbeat(rec)
        try:
            res = self._call("fix", rv, number, sha, r.get("notes") or "", pr) or {}
        except FixerUnavailable as exc:
            rec["lease"] = None
            return self._block(rec, f"{rv} fixer unavailable: {exc}")
        except Exception as exc:
            res = {"pushed": False, "error": f"{type(exc).__name__}: {exc}"}
        self._heartbeat(rec)
        rec["lease"] = None
        if not isinstance(res, dict):
            res = {"pushed": False, "error": "fix adapter returned no dict"}
        r["fix_attempts"] += 1
        new_sha = str(res.get("new_sha") or "").strip()
        if res.get("pushed") and new_sha and new_sha.lower() != sha.lower():
            rec["head_sha"] = new_sha
            self._reset_for_head(rec)
            rec["head_sha"] = new_sha
            rec["stage"] = "deepseek_review"
            rec["status"] = "pending"
            self._history(rec, f"{rv}_fix_pushed", f"{sha} -> {new_sha}")
            return {"event": f"{rv}_fix_pushed", "detail": new_sha}
        r["last_error"] = str(res.get("error") or "fix did not push a new commit")[:300]
        self._history(rec, f"{rv}_fix_error", r["last_error"])
        if r["fix_attempts"] >= int(cfg["max_fix_attempts"]):
            return self._block(rec, f"{rv} fix attempts cap ({cfg['max_fix_attempts']})")
        rec["status"] = "pending"
        return {"event": f"{rv}_fix_error", "detail": r["last_error"]}

    def _do_merge(self, rec, number, pr, sha):
        cfg = self.cfg
        # A migrated record can arrive at stage "merge" with the sonnet PASS already on this
        # head SHA but no signature written yet: sign it here (bounded) instead of blocking.
        s = rec["sonnet"]
        sig_now = parse_review_signature(pr.get("body"))
        verdict_now = str(sig_now.get("Verdict") or "").strip().upper()
        if (self._both_passed_on_sha(rec, sha)
                and verdict_now in ("", "PENDING", "PASS")
                and hasattr(self.adapters, "sign_review")
                and self._merge_policy_for(rec) == "boss_ok"
                and review_signature_problem(pr.get("body"), sha)):
            ok, err = self._sign_with_retries(rec, number, sha, pr)
            if ok:
                self._history(rec, "review_signed_at_merge", sha)
                try:
                    refreshed = self.adapters.get_pr(number)
                except Exception:
                    refreshed = None
                if isinstance(refreshed, dict) and not review_signature_problem(refreshed.get("body"), sha):
                    pr = refreshed
                # else: keep the live PR record; the merge gate blocks on the missing signature.
            else:
                # Signing failed: fall through so the merge gate blocks on the signature.
                s["last_error"] = err
        reason = merge_gate_reason(rec, pr, sha, cfg)
        if reason:
            self._history(rec, "merge_gate_blocked", reason)
            if reason.startswith("unknown merge policy"):
                return self._block(rec, f"config error: {reason}")
            if reason.startswith(("merge conflict", "review signature")):
                return self._block(rec, f"merge blocked: {reason}")
            if reason in MERGE_WAIT_REASONS:
                rec["status"] = "waiting"
                return {"event": "merge_wait", "detail": reason}
            if reason == "not open":
                return self._block(rec, "PR not open at merge")
            rec["stage"] = "deepseek_review"
            rec["status"] = "pending"
            self._history(rec, "merge_reroute", reason)
            return {"event": "merge_reroute", "detail": reason}
        m = rec["merge"]
        if m["attempts"] >= int(cfg["max_merge_attempts"]):
            return self._block(rec, f"merge attempts cap ({cfg['max_merge_attempts']})")
        m["attempts"] += 1
        rec["lease"] = {"stage": "merge", "sha": sha, "at": self._t()}
        rec["status"] = "running"
        self._save()
        self._heartbeat(rec)
        try:
            res = self._call("merge", number, sha, pr) or {}
        except Exception as exc:
            res = {"merged": False, "error": f"{type(exc).__name__}: {exc}"}
        self._heartbeat(rec)
        rec["lease"] = None
        if not isinstance(res, dict):
            res = {"merged": False, "error": "merge adapter returned no dict"}
        if res.get("merged"):
            m["merged_sha"] = str(res.get("merge_sha") or sha)
            m["last_error"] = None
            rec["stage"] = "done"
            rec["status"] = "done"
            self._history(rec, "merged", m["merged_sha"])
            self._report(rec, "merged")
            return {"event": "merged", "detail": m["merged_sha"]}
        m["last_error"] = str(res.get("error") or "merge not confirmed")[:300]
        self._history(rec, "merge_error", m["last_error"])
        if m["attempts"] >= int(cfg["max_merge_attempts"]):
            return self._block(rec, f"merge attempts cap ({cfg['max_merge_attempts']})")
        rec["status"] = "pending"
        return {"event": "merge_error", "detail": m["last_error"]}

    # -- views -----------------------------------------------------------
    def _summary(self, rec, step):
        return {
            "number": rec["number"],
            "repo": rec.get("repo") or self.cfg.get("repo") or "",
            "stage": rec["stage"],
            "status": rec["status"],
            "head_sha": rec.get("head_sha"),
            "blocked_reason": rec.get("blocked_reason"),
            "deepseek": {k: rec["deepseek"][k] for k in ("sha", "verdict", "attempts", "fix_rounds")},
            "sonnet": {k: rec["sonnet"][k] for k in ("sha", "verdict", "attempts", "fix_rounds")},
            "merge": {"attempts": rec["merge"]["attempts"], "merged_sha": rec["merge"]["merged_sha"]},
            "step": step,
        }