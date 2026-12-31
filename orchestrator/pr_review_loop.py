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
from concurrent.futures import ThreadPoolExecutor, wait
from pathlib import Path

STATE_SCHEMA = "hermes-pr-review-loop/1"
REVIEWERS = ("deepseek", "opus")
STAGES = ("deepseek_review", "deepseek_fix", "opus_review", "opus_fix", "merge", "done", "blocked")
MERGE_WAIT_REASONS = frozenset({"draft", "checks not green", "no boss ok on head sha", "merge conflict",
                                "mergeability unknown"})
# RouterPlus limits for parallel review calls: 20 requests in flight, 300 requests per minute.
ROUTERPLUS_MAX_IN_FLIGHT = 20
ROUTERPLUS_MAX_REQUESTS_PER_MIN = 300
# Steps that did not move a PR forward; a drain pass with only these stops.
NO_PROGRESS_EVENTS = frozenset({"busy", "merge_wait", "done", "blocked", "closed", "already_merged"})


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


class RateLimiter:
    """Sliding-window request limiter: at most max_per_min requests in any window_s seconds.

    Thread safe. clock and sleep are injectable so tests run without real waiting.
    """

    def __init__(self, max_per_min=ROUTERPLUS_MAX_REQUESTS_PER_MIN, window_s=60.0, clock=None, sleep=None):
        self.max_per_min = max(1, int(max_per_min))
        self.window_s = float(window_s)
        self._clock = clock or time.monotonic
        self._sleep = sleep or time.sleep
        self._times = []
        self._lock = threading.Lock()

    def acquire(self):
        while True:
            with self._lock:
                now = self._clock()
                cutoff = now - self.window_s
                while self._times and self._times[0] <= cutoff:
                    self._times.pop(0)
                if len(self._times) < self.max_per_min:
                    self._times.append(now)
                    return
                wait_s = self._times[0] + self.window_s - now
            self._sleep(max(0.01, wait_s))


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
    try:
        raw = p.read_text(encoding="utf-8")
        data = json.loads(raw) if raw.strip() else None
    except (OSError, ValueError) as exc:
        raise StateError(f"state file {p} is unreadable: {exc}") from exc
    if not isinstance(data, dict) or data.get("schema") != STATE_SCHEMA or not isinstance(data.get("prs"), dict):
        raise StateError(f"state file {p} does not match schema {STATE_SCHEMA}")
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

    def tick_parallel(self, numbers, max_workers=ROUTERPLUS_MAX_IN_FLIGHT,
                      max_requests_per_min=ROUTERPLUS_MAX_REQUESTS_PER_MIN, limiter=None):
        """Advance every listed PR by one step, running review calls in parallel.

        Review calls for different PRs run concurrently up to max_workers (capped at
        ROUTERPLUS_MAX_IN_FLIGHT = 20) and are paced by a sliding-window limiter (default
        300 requests per minute). Fix and merge steps run one at a time after the review
        batch, so state writes never race. The same-SHA, 3-round fix and conflict rules
        are the same as tick().
        """
        max_workers = max(1, min(int(max_workers), ROUTERPLUS_MAX_IN_FLIGHT))
        limiter = limiter or RateLimiter(max_requests_per_min)
        try:
            with StateLock(self.state_path, float(self.cfg.get("lock_stale_s") or 7200), self._t) as lock:
                self._lock = lock
                if self.state_path.exists():
                    self.state = load_state(self.state_path)
                order = [int(raw) for raw in numbers]
                results = {}
                jobs = []
                deferred = []
                for number in order:
                    self._heartbeat()
                    key = str(number)
                    rec = self.state["prs"].get(key)
                    if rec is None:
                        rec = new_record(self.cfg.get("repo") or "", number)
                        rec["created_at"] = _iso(self._t())
                        self.state["prs"][key] = rec
                    try:
                        prep = self._prepare(rec, number)
                    except Exception as exc:
                        results[number] = self._block(rec, f"engine error: {type(exc).__name__}: {exc}")
                        self._save()
                        continue
                    kind = prep.get("kind")
                    if kind == "review":
                        try:
                            started = self._review_start(rec, number, prep["pr"], prep["sha"])
                        except Exception as exc:
                            results[number] = self._block(rec, f"engine error: {type(exc).__name__}: {exc}")
                            self._save()
                            continue
                        if "job" in started:
                            jobs.append(started["job"])
                        else:
                            results[number] = started["step"]
                            self._save()
                    elif kind in ("fix", "merge"):
                        deferred.append((rec, number, prep))
                    else:
                        results[number] = prep["step"]
                        self._save()
                if jobs:
                    self._run_review_jobs(jobs, results, max_workers, limiter)
                for rec, number, prep in deferred:
                    self._heartbeat()
                    try:
                        if prep["kind"] == "fix":
                            step = self._do_fix(rec, number, prep["pr"], prep["sha"])
                        else:
                            step = self._do_merge(rec, number, prep["pr"], prep["sha"])
                    except Exception as exc:
                        step = self._block(rec, f"engine error: {type(exc).__name__}: {exc}")
                    results[number] = step
                    self._save()
                return {"ok": True, "updated_at": _iso(self._t()),
                        "prs": [self._summary(self.state["prs"][str(n)], results.get(n)) for n in order]}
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

    def _run_review_jobs(self, jobs, results, max_workers, limiter):
        """Run review adapter calls in parallel, then apply each verdict on this thread."""
        def run(job):
            limiter.acquire()
            try:
                res = self._call("review", job["rv"], job["number"], job["sha"], job["pr"]) or {}
            except Exception as exc:
                res = {"verdict": "error", "why": f"{type(exc).__name__}: {exc}"}
            return job, res

        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = [pool.submit(run, job) for job in jobs]
            pending = set(futures)
            while pending:
                done, pending = wait(pending, timeout=30)
                self._heartbeat()  # keep the state lock fresh while long reviews run
                for fut in done:
                    job, res = fut.result()
                    rec = job["rec"]
                    try:
                        step = self._review_finish(rec, job["number"], job["sha"], job["rv"], res)
                    except Exception as exc:
                        step = self._block(rec, f"engine error: {type(exc).__name__}: {exc}")
                    results[job["number"]] = step
                    self._save()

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
    def _prepare(self, rec, number):
        """Run the pre-dispatch checks for one PR.

        Returns {"kind": "review"|"fix"|"merge", "pr": pr, "sha": sha} when the PR is ready
        for that adapter step, otherwise {"step": {...}} with the terminal or no-op step.
        """
        now = self._t()
        if rec["stage"] == "done":
            if rec.get("status") == "done":
                self._report(rec, "merged")  # retries a failed report; no-op once reported
            return {"step": {"event": "done", "detail": rec["status"]}}
        if rec["stage"] == "blocked":
            self._report(rec, "blocked")  # retries a failed report; no-op once reported
            return {"step": {"event": "blocked", "detail": rec["blocked_reason"]}}
        try:
            pr = self._call("get_pr", number)
        except Exception as exc:
            rec["transient_errors"] = int(rec.get("transient_errors") or 0) + 1
            cap = int(self.cfg.get("max_transient_errors") or 5)
            msg = f"{type(exc).__name__}: {exc}"
            if rec["transient_errors"] >= cap:
                return {"step": self._block(rec, f"get_pr failed {rec['transient_errors']} times: {msg}")}
            rec["last_error"] = msg[:300]
            rec["status"] = "pending"
            self._history(rec, "get_pr_error", rec["last_error"])
            return {"step": {"event": "get_pr_error", "detail": rec["last_error"]}}
        if not isinstance(pr, dict):
            return {"step": self._block(rec, "PR not found")}
        if rec.get("transient_errors"):
            rec["transient_errors"] = 0
        sha = str(pr.get("headRefOid") or "").strip()
        if not sha:
            return {"step": self._block(rec, "PR head sha missing")}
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
            return {"step": {"event": "merged", "detail": sha}}
        if state != "OPEN":
            rec["stage"] = "done"
            rec["status"] = "closed"
            rec["lease"] = None
            self._history(rec, "closed", state)
            return {"step": {"event": "closed", "detail": state}}
        if rec.get("lease") and rec["lease"].get("stage") == rec["stage"] and rec["lease"].get("sha") == sha:
            age = now - float(rec["lease"].get("at") or 0)
            if age < float(self.cfg["stale_lease_s"]):
                rec["status"] = "running"
                return {"step": {"event": "busy", "detail": rec["stage"]}}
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
            return {"kind": "review", "pr": pr, "sha": sha}
        if rec["stage"] in ("deepseek_fix", "opus_fix"):
            return {"kind": "fix", "pr": pr, "sha": sha}
        if rec["stage"] == "merge":
            return {"kind": "merge", "pr": pr, "sha": sha}
        return {"step": self._block(rec, f"unknown stage {rec['stage']}")}

    def _advance(self, rec, number):
        prep = self._prepare(rec, number)
        kind = prep.get("kind")
        if kind == "review":
            return self._do_review(rec, number, prep["pr"], prep["sha"])
        if kind == "fix":
            return self._do_fix(rec, number, prep["pr"], prep["sha"])
        if kind == "merge":
            return self._do_merge(rec, number, prep["pr"], prep["sha"])
        return prep["step"]

    def _count_crash(self, rec, stage):
        if stage in ("deepseek_review", "opus_review"):
            rv = "deepseek" if stage == "deepseek_review" else "opus"
            rec[rv]["attempts"] += 1
        elif stage in ("deepseek_fix", "opus_fix"):
            rv = "deepseek" if stage == "deepseek_fix" else "opus"
            rec[rv]["fix_attempts"] += 1
        elif stage == "merge":
            rec["merge"]["attempts"] += 1

    def _review_start(self, rec, number, pr, sha):
        """Validate and lease a review step.

        Returns {"job": {...}} when the review adapter should be called, otherwise
        {"step": {...}} with the no-op or blocked step.
        """
        rv = "deepseek" if rec["stage"] == "deepseek_review" else "opus"
        r = rec[rv]
        cfg = self.cfg
        if r["attempts"] >= int(cfg["max_review_attempts"]):
            return {"step": self._block(rec, f"{rv} review attempts cap ({cfg['max_review_attempts']})")}
        if rv == "opus":
            ds = rec["deepseek"]
            if ds["verdict"] != "pass" or str(ds["sha"] or "") != sha:
                rec["stage"] = "deepseek_review"
                rec["status"] = "pending"
                self._history(rec, "deepseek_pass_required", sha)
                return {"step": {"event": "reroute", "detail": "no deepseek pass on this sha"}}
        rec["lease"] = {"stage": rec["stage"], "sha": sha, "at": self._t()}
        rec["status"] = "running"
        self._save()
        self._heartbeat(rec)
        return {"job": {"rv": rv, "number": number, "sha": sha, "pr": pr, "rec": rec}}

    def _review_finish(self, rec, number, sha, rv, res):
        r = rec[rv]
        cfg = self.cfg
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

    def _do_review(self, rec, number, pr, sha):
        started = self._review_start(rec, number, pr, sha)
        if "step" in started:
            return started["step"]
        job = started["job"]
        try:
            res = self._call("review", job["rv"], number, sha, pr) or {}
        except Exception as exc:
            res = {"verdict": "error", "why": f"{type(exc).__name__}: {exc}"}
        return self._review_finish(rec, number, sha, job["rv"], res)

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