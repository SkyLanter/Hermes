#!/usr/bin/env python3
"""Automatic review-fix loop engine for priority PRs (durable per-PR state machine).

Loop per PR (both reviewers must PASS the exact same head SHA before merge):

    deepseek_review --FAIL--> deepseek_fix (commit+push) --> deepseek_review (new head SHA)
           |
         PASS (same SHA)
           v
    opus_review ----FAIL----> opus_fix (commit+push) --> deepseek_review (new head SHA)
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
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

STATE_SCHEMA = "hermes-pr-review-loop/1"
REVIEWERS = ("deepseek", "opus")
STAGES = ("deepseek_review", "deepseek_fix", "opus_review", "opus_fix", "merge", "done", "blocked")
MERGE_WAIT_REASONS = frozenset({"draft", "checks not green", "no boss ok on head sha", "merge conflict",
                                "mergeability unknown"})
DEFAULT_SLOTS = 4
MAX_SLOTS = 32
_STATE_WRITE_LOCK = threading.RLock()


def clamp_slots(value):
    """Reviewer slot count: 1..MAX_SLOTS, default DEFAULT_SLOTS."""
    try:
        n = int(value)
    except (TypeError, ValueError):
        n = DEFAULT_SLOTS
    return max(1, min(MAX_SLOTS, n))


def merge_conflict(pr):
    """True when the PR says the branch conflicts; a conflict is never merged.

    GitHub's `gh pr view --json mergeable` returns the string enum "MERGEABLE",
    "CONFLICTING" or "UNKNOWN". Older callers pass the boolean False, so both
    shapes are treated as a conflict.
    """
    if not isinstance(pr, dict):
        return False
    mergeable = pr.get("mergeable")
    if mergeable is False:
        return True
    if str(mergeable).strip().upper() == "CONFLICTING":
        return True
    for key in ("mergeStateStatus", "mergeable_state", "mergeableStatus"):
        state = str(pr.get(key) or "").strip().upper()
        if state in ("DIRTY", "CONFLICTING", "CONFLICT"):
            return True
    return bool(pr.get("has_conflict") or pr.get("conflict"))


def mergeability_unknown(pr):
    """True when GitHub has not reported a usable mergeability answer yet.

    Fail closed: a missing, null or "UNKNOWN" mergeable with an empty or
    "UNKNOWN" merge state means the gate must wait, never attempt a merge.
    """
    if not isinstance(pr, dict):
        return True
    mergeable = pr.get("mergeable")
    if isinstance(mergeable, bool):
        return False  # True = mergeable, False = conflict (already handled)
    if str(mergeable).strip().upper() in ("MERGEABLE", "CONFLICTING"):
        return False
    # Any other mergeable value (missing, null, "", "UNKNOWN") is not a usable
    # answer: wait even when mergeStateStatus reports CLEAN or BLOCKED.
    return True

DEFAULT_CONFIG = {
    "max_fix_rounds": 3,
    "max_review_attempts": 3,
    "max_fix_attempts": 2,
    "max_merge_attempts": 3,
    "max_transient_errors": 5,
    "stale_lease_s": 3600,  # above fix_timeout_s (1800); a lease covers one adapter call
    "lock_stale_s": 7200,   # above review_timeout_s + fix_timeout_s (3300); refreshed each step
    "merge_policy": "boss_ok",  # Boss OK naming the exact head SHA is always required; "auto" is refused
    "require_checks": True,
    "priority_prs": [12, 13, 15, 20, 24, 25, 26, 27, 28],
    "repo": "",
    "review_slots": DEFAULT_SLOTS,  # independent reviewer slots that run reviews at the same time
    "limit_cooldown_s": 18000,      # reviewer usage/rate limit: wait for the reset (5 h) instead of burning attempts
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
        "opus": _new_reviewer(),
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


def load_state(path):
    """Load the state file. Missing file gives a fresh state; corrupt content raises StateError."""
    p = Path(path)
    if not p.exists():
        return empty_state()
    raw = None
    for attempt in range(6):
        try:
            raw = p.read_text(encoding="utf-8")
            break
        except PermissionError as exc:  # Windows: a concurrent os.replace holds the file briefly
            if attempt == 5:
                raise StateError(f"state file {p} is unreadable: {exc}") from exc
            time.sleep(0.02)
        except (OSError, ValueError) as exc:
            raise StateError(f"state file {p} is unreadable: {exc}") from exc
    try:
        data = json.loads(raw) if raw.strip() else None
    except ValueError as exc:
        raise StateError(f"state file {p} is unreadable: {exc}") from exc
    if not isinstance(data, dict) or data.get("schema") != STATE_SCHEMA or not isinstance(data.get("prs"), dict):
        raise StateError(f"state file {p} does not match schema {STATE_SCHEMA}")
    return data


def save_state(path, state, now=None):
    """Atomic save: write tmp beside the file, then replace."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    state["updated_at"] = _iso(now if now is not None else time.time())
    tmp = p.with_name(f"{p.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=False), encoding="utf-8")
    for attempt in range(6):
        try:
            os.replace(tmp, p)
            break
        except PermissionError:
            if attempt == 5:
                raise
            time.sleep(0.02)  # Windows: a reader holds the target briefly


def merge_gate_reason(rec, pr, sha, cfg):
    """None when the PR may be merged now, otherwise the reason it must wait or reroute."""
    state = str(pr.get("state") or "OPEN").upper()
    if state != "OPEN" or pr.get("merged") or pr.get("mergedAt") or state == "MERGED":
        return "not open"
    if pr.get("isDraft"):
        return "draft"
    if not sha or str(pr.get("headRefOid") or "") != sha:
        return "head sha mismatch"
    if merge_conflict(pr):
        return "merge conflict"
    if mergeability_unknown(pr):
        return "mergeability unknown"
    ds, op = rec["deepseek"], rec["opus"]
    if ds["verdict"] != "pass" or str(ds["sha"] or "") != sha:
        return "no deepseek pass on head sha"
    if op["verdict"] != "pass" or str(op["sha"] or "") != sha:
        return "no opus pass on head sha"
    if str(ds["sha"] or "") != str(op["sha"] or ""):
        return "review sha mismatch"
    if cfg.get("require_checks", True):
        checks = pr.get("checks")
        if not checks or not all(str(c.get("conclusion") or "").upper() in ("SUCCESS", "SKIPPED", "NEUTRAL")
                                 for c in checks):
            return "checks not green"
    policy = str(cfg.get("merge_policy") or "boss_ok")
    if policy != "boss_ok":
        return f"unknown merge policy {policy}"  # only boss_ok exists; there is no bypass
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
        self._merge_save = False
        self._active_key = None
        with _STATE_WRITE_LOCK:
            self.state = load_state(self.state_path)

    # -- clock / helpers -------------------------------------------------
    def _t(self):
        return float(self._clock() if callable(self._clock) else (self._clock if self._clock is not None else time.time()))

    def _call(self, name, *args):
        fn = getattr(self.adapters, name)
        return fn(*args)

    def _save(self):
        if self._merge_save and self._active_key is not None:
            # Parallel slot mode: only this PR's record is written, merged into the latest
            # state on disk, so concurrent slots never clobber each other's records.
            with _STATE_WRITE_LOCK:
                try:
                    disk = load_state(self.state_path) if self.state_path.exists() else empty_state()
                except StateError:
                    disk = self.state
                disk["prs"][self._active_key] = self.state["prs"][self._active_key]
                save_state(self.state_path, disk, now=self._t())
                self.state = disk
            return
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
            "opus": {"sha": rec["opus"]["sha"], "verdict": rec["opus"]["verdict"]},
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
            r.update(sha=None, verdict=None, attempts=0, fix_attempts=0, notes="", last_error=None)
            # fix_rounds stays: it bounds total fix pushes over the PR's life.
        rec["merge"] = {"attempts": 0, "last_error": None, "merged_sha": rec["merge"].get("merged_sha")}
        rec["lease"] = None

    def _active_reviewer(self, stage):
        return "opus" if stage.startswith("opus") else "deepseek"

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
                                      "deepseek": None, "opus": None, "merge": None, "step": step})
                else:
                    summaries.append(self._summary(rec, step))
            return {"ok": True, "busy": True, "detail": str(exc), "updated_at": _iso(self._t()),
                    "prs": summaries}
        finally:
            self._lock = None

    def step_one(self, number):
        """Advance one PR under its own per-PR lock, merge-saving only its record.

        Used by ParallelReviewPool so several PRs advance at the same time without racing
        each other or a sequential tick (the per-PR lock is separate from the whole-state
        lock; the state write itself is serialized by _STATE_WRITE_LOCK).
        """
        number = int(number)
        key = str(number)
        lock_path = str(self.state_path) + f".pr-{number}"
        try:
            with StateLock(lock_path, float(self.cfg.get("lock_stale_s") or 7200), self._t) as lock:
                self._lock = lock
                self._merge_save = True
                self._active_key = key
                try:
                    with _STATE_WRITE_LOCK:
                        self.state = load_state(self.state_path) if self.state_path.exists() else empty_state()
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
                    return self._summary(rec, step)
                finally:
                    self._merge_save = False
                    self._active_key = None
                    self._lock = None
        except LockBusy as exc:
            step = {"event": "busy", "detail": str(exc)}
            rec = self.state["prs"].get(key)
            if rec is None:
                return {"number": number, "repo": self.cfg.get("repo") or "", "stage": None,
                        "status": "busy", "head_sha": None, "blocked_reason": None,
                        "deepseek": None, "opus": None, "merge": None, "step": step}
            return self._summary(rec, step)

    def tick_parallel(self, numbers, slots=None):
        """Advance every listed PR at the same time on a pool of reviewer slots."""
        pool = ParallelReviewPool(self.state_path, self.adapters, self.cfg, slots=slots, now=self._clock)
        return pool.run(numbers)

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
                rec["opus"] = _new_reviewer()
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
        if rec.get("status") == "waiting_limit":
            until = float(rec.get("limit_until_ts") or 0)
            if now < until:
                return {"event": "limit_wait", "detail": rec.get("limit_until")}
            rec["status"] = "pending"
            rec.pop("limit_until_ts", None)
            rec.pop("limit_until", None)
            rec.pop("limit_reviewer", None)
            self._history(rec, "limit_cooldown_over", sha)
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
        elif rec["stage"] in ("deepseek_fix", "opus_review", "opus_fix", "merge"):
            if old_sha and old_sha != sha:
                self._reset_for_head(rec)
                rec["stage"] = "deepseek_review"
                rec["status"] = "pending"
                self._history(rec, "head_changed", f"{old_sha} -> {sha}")
        if rec["stage"] in ("deepseek_review", "opus_review"):
            return self._do_review(rec, number, pr, sha)
        if rec["stage"] in ("deepseek_fix", "opus_fix"):
            return self._do_fix(rec, number, pr, sha)
        if rec["stage"] == "merge":
            return self._do_merge(rec, number, pr, sha)
        return self._block(rec, f"unknown stage {rec['stage']}")

    def _count_crash(self, rec, stage):
        if stage in ("deepseek_review", "opus_review"):
            rv = "deepseek" if stage == "deepseek_review" else "opus"
            rec[rv]["attempts"] += 1
        elif stage in ("deepseek_fix", "opus_fix"):
            rv = "deepseek" if stage == "deepseek_fix" else "opus"
            rec[rv]["fix_attempts"] += 1
        elif stage == "merge":
            rec["merge"]["attempts"] += 1

    def _do_review(self, rec, number, pr, sha):
        rv = "deepseek" if rec["stage"] == "deepseek_review" else "opus"
        r = rec[rv]
        cfg = self.cfg
        if r["attempts"] >= int(cfg["max_review_attempts"]):
            return self._block(rec, f"{rv} review attempts cap ({cfg['max_review_attempts']})")
        if rv == "opus":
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
        if verdict == "limit":
            return self._handle_limit(rec, rv, r, sha, res)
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
                rec["stage"] = "opus_review" if rv == "deepseek" else "merge"
                rec["status"] = "pending"
                self._history(rec, f"{rv}_pass", sha)
                return {"event": f"{rv}_pass", "detail": sha}
            r["notes"] = str(res.get("detail") or res.get("notes") or "")[:8000]
            if r["fix_rounds"] >= int(cfg["max_fix_rounds"]):
                return self._block(rec, f"{rv} fix rounds cap ({cfg['max_fix_rounds']})")
            r["fix_rounds"] += 1
            r["fix_attempts"] = 0
            rec["stage"] = "deepseek_fix" if rv == "deepseek" else "opus_fix"
            rec["status"] = "pending"
            self._history(rec, f"{rv}_fail_fix_requested", f"round {r['fix_rounds']} sha {sha}")
            return {"event": f"{rv}_fail", "detail": sha}
        r["last_error"] = str(res.get("why") or res.get("error") or res.get("detail") or "review error")[:300]
        self._history(rec, f"{rv}_review_error", r["last_error"])
        if r["attempts"] >= int(cfg["max_review_attempts"]):
            return self._block(rec, f"{rv} review attempts cap ({cfg['max_review_attempts']})")
        rec["status"] = "pending"
        return {"event": f"{rv}_review_error", "detail": r["last_error"]}

    def _handle_limit(self, rec, rv, r, sha, res):
        """Reviewer usage/rate limit (Sonnet 5.6): wait for the reset, never burn attempts."""
        cfg = self.cfg
        now = self._t()
        r["last_error"] = str(res.get("why") or res.get("detail") or "reviewer limit hit")[:300]
        cooldown = float(cfg.get("limit_cooldown_s") or 18000)
        rec["status"] = "waiting_limit"
        rec["limit_until_ts"] = now + cooldown
        rec["limit_until"] = _iso(now + cooldown)
        rec["limit_reviewer"] = rv
        rec["lease"] = None
        self._history(rec, f"{rv}_limit", f"waiting until {rec['limit_until']}")
        return {"event": f"{rv}_limit", "detail": rec["limit_until"]}

    def _do_fix(self, rec, number, pr, sha):
        rv = "deepseek" if rec["stage"] == "deepseek_fix" else "opus"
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
        reason = merge_gate_reason(rec, pr, sha, cfg)
        if reason:
            self._history(rec, "merge_gate_blocked", reason)
            if reason.startswith("unknown merge policy"):
                return self._block(rec, f"config error: {reason}")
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
            "opus": {k: rec["opus"][k] for k in ("sha", "verdict", "attempts", "fix_rounds")},
            "merge": {"attempts": rec["merge"]["attempts"], "merged_sha": rec["merge"]["merged_sha"]},
            "step": step,
        }


class ParallelReviewPool:
    """Run PR review steps on a pool of independent reviewer slots at the same time.

    Each slot is a worker thread that advances one PR at a time. Several PRs (and both
    reviewers of a PR once its turn comes) run concurrently instead of one at a time.
    Every PR step takes its own per-PR lock file and merge-saves only its own record, so
    slots never clobber each other's state and the same-SHA, 3-round fix, conflict and
    limit-wait rules stay exactly as in the sequential tick.
    """

    def __init__(self, state_path, adapters, config=None, slots=None, now=None):
        self.state_path = Path(state_path)
        self.adapters = adapters
        cfg = dict(DEFAULT_CONFIG)
        if config:
            cfg.update(config)
        self.cfg = cfg
        self.slots = clamp_slots(slots if slots is not None else cfg.get("review_slots", DEFAULT_SLOTS))
        self._clock = now
        self._mu = threading.Lock()
        self._active = 0
        self._peak = 0
        self._free_slots = list(range(self.slots))
        self.slot_log = []  # (number, slot_id, started_at, ended_at)

    def _t(self):
        return float(self._clock() if callable(self._clock) else (self._clock if self._clock is not None else time.time()))

    def _run_one(self, number):
        with self._mu:
            slot = self._free_slots.pop(0) if self._free_slots else -1
            self._active += 1
            self._peak = max(self._peak, self._active)
            started = self._t()
        try:
            loop = PrReviewLoop(self.state_path, self.adapters, self.cfg, now=self._clock)
            return loop.step_one(number)
        finally:
            with self._mu:
                self._active -= 1
                if slot >= 0:
                    self._free_slots.append(slot)
                self.slot_log.append((int(number), slot, started, self._t()))

    def run(self, numbers):
        numbers = [int(n) for n in numbers]
        if not numbers:
            return {"ok": True, "updated_at": _iso(self._t()), "slots": self.slots,
                    "peak_active": 0, "prs": []}
        results = [None] * len(numbers)
        with ThreadPoolExecutor(max_workers=self.slots) as ex:
            futs = [(ex.submit(self._run_one, n), i) for i, n in enumerate(numbers)]
            for fut, i in futs:
                results[i] = fut.result()
        return {"ok": True, "updated_at": _iso(self._t()), "slots": self.slots,
                "peak_active": self._peak, "prs": results}


def ready_for_review(pr, rec=None):
    """True when a PR is ready for a review step to start right now.

    Ready means: open, not a draft, no merge conflict, has a head SHA, and its record is
    not finished, blocked or waiting out a reviewer limit.
    """
    if not isinstance(pr, dict):
        return False
    state = str(pr.get("state") or "OPEN").upper()
    if state != "OPEN" or pr.get("merged") or pr.get("mergedAt"):
        return False
    if pr.get("isDraft"):
        return False
    if merge_conflict(pr):
        return False
    if not str(pr.get("headRefOid") or "").strip():
        return False
    if rec:
        if rec.get("stage") in ("done", "blocked"):
            return False
        if rec.get("status") == "waiting_limit":
            return False
    return True


class ReviewWatcher:
    """Poll for ready PRs and start each review the moment it becomes ready.

    A scheduled tick runs one pass every few minutes, so a PR that reaches ready-for-qa
    waits for the next tick. The watcher checks the PR list every poll_seconds and hands
    each ready PR to a free reviewer slot immediately, so the review starts within one
    poll interval of the PR becoming ready instead of at the next scheduled tick.
    """

    def __init__(self, state_path, adapters, config=None, numbers=None, poll_seconds=2.0,
                 slots=None, now=None):
        self.state_path = Path(state_path)
        self.adapters = adapters
        cfg = dict(DEFAULT_CONFIG)
        if config:
            cfg.update(config)
        self.cfg = cfg
        self.numbers = [int(n) for n in (numbers if numbers is not None else cfg.get("priority_prs") or [])]
        self.poll_seconds = max(0.01, float(poll_seconds))
        self.slots = clamp_slots(slots if slots is not None else cfg.get("review_slots", DEFAULT_SLOTS))
        self._clock = now
        self._ex = ThreadPoolExecutor(max_workers=self.slots)
        self._inflight = {}
        self._mu = threading.Lock()
        self.started = []  # (number, started_at)

    def _t(self):
        return float(self._clock() if callable(self._clock) else (self._clock if self._clock is not None else time.time()))

    def _load_recs(self):
        with _STATE_WRITE_LOCK:
            try:
                state = load_state(self.state_path) if self.state_path.exists() else empty_state()
            except StateError:
                state = empty_state()
        return state.get("prs") or {}

    def _reap(self):
        with self._mu:
            done = [n for n, f in self._inflight.items() if f.done()]
            for n in done:
                fut = self._inflight.pop(n)
                try:
                    fut.result()
                except Exception:
                    pass

    def poll_once(self):
        """One poll: start every ready PR that fits in a free slot. Returns started numbers."""
        self._reap()
        recs = self._load_recs()
        started = []
        for number in self.numbers:
            with self._mu:
                if number in self._inflight or len(self._inflight) >= self.slots:
                    continue
            try:
                pr = self.adapters.get_pr(number)
            except Exception:
                continue
            if not ready_for_review(pr, recs.get(str(number))):
                continue
            with self._mu:
                if number in self._inflight or len(self._inflight) >= self.slots:
                    continue
                loop = PrReviewLoop(self.state_path, self.adapters, self.cfg, now=self._clock)
                fut = self._ex.submit(loop.step_one, number)
                self._inflight[number] = fut
                self.started.append((number, self._t()))
                started.append(number)
        return started

    def run(self, max_seconds=None, stop_event=None):
        """Watch until every PR is done/blocked, max_seconds passes, or stop_event is set."""
        deadline = None if max_seconds is None else self._t() + float(max_seconds)
        started_all = []
        try:
            while True:
                if stop_event is not None and stop_event.is_set():
                    break
                if deadline is not None and self._t() >= deadline:
                    break
                started = self.poll_once()
                started_all.extend(started)
                with self._mu:
                    busy = len(self._inflight)
                if busy == 0 and not started:
                    recs = self._load_recs()
                    if all(recs.get(str(n), {}).get("stage") in ("done", "blocked") for n in self.numbers):
                        break
                if stop_event is not None:
                    stop_event.wait(self.poll_seconds)
                else:
                    time.sleep(self.poll_seconds)
        finally:
            self.close()
        return started_all

    def close(self):
        self._ex.shutdown(wait=True)
