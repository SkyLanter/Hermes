#!/usr/bin/env python3
"""Automatic review-fix loop engine for priority PRs (durable per-PR state machine).

Loop per PR (both reviewers must PASS the exact same head SHA before merge):

    deepseek-1214_review --FAIL--> deepseek-1214_fix (commit+push) --> deepseek-1214_review (new head SHA)
           |
         PASS (same SHA, valid review signature)
           v
    sonnet-5.6_review ----FAIL----> sonnet-5.6_fix (commit+push) --> deepseek-1214_review (new head SHA)
           |
         PASS (same SHA as DeepSeek, valid review signature)
           v
         merge (gated, Boss OK on head SHA required) --> done (merged) --report-->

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
import time
from pathlib import Path

try:
    from . import review_chain
except ImportError:  # imported as a top-level module from orchestrator/
    import review_chain

STATE_SCHEMA = "hermes-pr-review-loop/1"
REVIEWERS = ("deepseek-1214", "sonnet-5.6")
REVIEW_STAGES = ("deepseek-1214_review", "sonnet-5.6_review")
FIX_STAGES = ("deepseek-1214_fix", "sonnet-5.6_fix")
STAGES = ("deepseek-1214_review", "deepseek-1214_fix",
          "sonnet-5.6_review", "sonnet-5.6_fix", "merge", "done", "blocked")
LEGACY_REVIEWER_KEYS = {"deepseek": "deepseek-1214", "opus": "sonnet-5.6"}
LEGACY_STAGES = {
    "deepseek_review": "deepseek-1214_review",
    "deepseek_fix": "deepseek-1214_fix",
    "opus_review": "sonnet-5.6_review",
    "opus_fix": "sonnet-5.6_fix",
}
MERGE_WAIT_REASONS = frozenset({"draft", "checks not green", "no boss ok on head sha",
                                "merge conflict", "mergeability unknown", "mergeable unknown"})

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
    "merge_policy": "boss_ok",  # Boss OK naming the head SHA is always required; any other value blocks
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
        "stage": "deepseek-1214_review",
        "status": "pending",
        "blocked_reason": None,
        **{rv: _new_reviewer() for rv in REVIEWERS},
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
        "signature": None,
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
    return _migrate_state(data)


def _migrate_state(data):
    """Bring older state files (deepseek/opus keys, old stage names) onto the current chain names."""
    prs = data.get("prs")
    if not isinstance(prs, dict):
        return data
    for rec in prs.values():
        if not isinstance(rec, dict):
            continue
        legacy = False
        for old, new in LEGACY_REVIEWER_KEYS.items():
            if old in rec and new not in rec:
                rec[new] = rec.pop(old)
                legacy = True
        for rv in REVIEWERS:
            if isinstance(rec.get(rv), dict):
                rec[rv].setdefault("signature", None)
        if rec.get("stage") in LEGACY_STAGES:
            rec["stage"] = LEGACY_STAGES[rec["stage"]]
            legacy = True
        if legacy:
            # Legacy passes were never signed: drop them so the chain re-reviews from the start.
            for rv in REVIEWERS:
                if isinstance(rec.get(rv), dict) and rec[rv].get("verdict") and not rec[rv].get("signature"):
                    rec[rv]["verdict"] = None
                    rec[rv]["sha"] = None
            if rec.get("stage") in ("sonnet-5.6_review", "sonnet-5.6_fix", "merge"):
                rec["stage"] = REVIEW_STAGES[0]
        lease = rec.get("lease")
        if isinstance(lease, dict) and lease.get("stage") in LEGACY_STAGES:
            lease["stage"] = LEGACY_STAGES[lease["stage"]]
    return data


def save_state(path, state, now=None):
    """Atomic save: write tmp beside the file, then replace."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    state["updated_at"] = _iso(now if now is not None else time.time())
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=False), encoding="utf-8")
    os.replace(tmp, p)


def _review_signature(res, sha, reviewer):
    """(signature, problems) from a reviewer result; PASS counts only with the full signed block."""
    raw = res.get("signature") if isinstance(res, dict) else None
    sig = review_chain.parse_signature(raw) if isinstance(raw, str) else raw
    problems = review_chain.signature_problems(sig, sha, reviewer=reviewer, require_pass=True)
    return sig, problems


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
    first, second = REVIEWERS
    for rv in REVIEWERS:
        r = rec[rv]
        if r["verdict"] != "pass" or str(r["sha"] or "") != sha:
            return f"no {rv} pass on head sha"
        problems = review_chain.signature_problems(r.get("signature"), sha, rv, require_pass=True)
        if problems:
            return f"no {rv} pass signature on head sha: " + "; ".join(problems)
    if str(rec[first]["sha"] or "") != str(rec[second]["sha"] or ""):
        return "review sha mismatch"
    if cfg.get("require_checks", True):
        checks = pr.get("checks")
        if not checks or not all(str(c.get("conclusion") or "").upper() in ("SUCCESS", "SKIPPED", "NEUTRAL")
                                 for c in checks):
            return "checks not green"
    policy = str(cfg.get("merge_policy") or "boss_ok")
    if policy != "boss_ok":
        return f"unknown merge policy {policy}"
    # Merging to main always needs Boss's explicit OK naming this exact head SHA.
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
            "reviewers": {rv: {"sha": rec[rv]["sha"], "verdict": rec[rv]["verdict"]} for rv in REVIEWERS},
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
            r.update(sha=None, verdict=None, signature=None, attempts=0, fix_attempts=0, notes="", last_error=None)
            # fix_rounds stays: it bounds total fix pushes over the PR's life.
        rec["merge"] = {"attempts": 0, "last_error": None, "merged_sha": rec["merge"].get("merged_sha")}
        rec["lease"] = None

    def _active_reviewer(self, stage):
        for rv in REVIEWERS:
            if stage.startswith(rv):
                return rv
        return REVIEWERS[0]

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
                                      "deepseek-1214": None, "sonnet-5.6": None, "merge": None, "step": step})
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
        """Manual unblock: start the PR again from deepseek-1214_review with fresh counters.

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
                rec["stage"] = REVIEW_STAGES[0]
                rec["status"] = "pending"
                rec["blocked_reason"] = None
                rec["lease"] = None
                rec["head_sha"] = ""
                rec["transient_errors"] = 0
                for rv in REVIEWERS:
                    rec[rv] = _new_reviewer()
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
        first_rv = REVIEWERS[0]
        if rec["stage"] == REVIEW_STAGES[0]:
            if (old_sha and old_sha != sha) or (rec[first_rv]["sha"] and rec[first_rv]["sha"] != sha):
                self._reset_for_head(rec)
                self._history(rec, "head_changed", f"{old_sha} -> {sha}")
        elif rec["stage"] in (FIX_STAGES + REVIEW_STAGES[1:] + ("merge",)):
            if old_sha and old_sha != sha:
                self._reset_for_head(rec)
                rec["stage"] = REVIEW_STAGES[0]
                rec["status"] = "pending"
                self._history(rec, "head_changed", f"{old_sha} -> {sha}")
        if rec["stage"] in REVIEW_STAGES:
            return self._do_review(rec, number, pr, sha)
        if rec["stage"] in FIX_STAGES:
            return self._do_fix(rec, number, pr, sha)
        if rec["stage"] == "merge":
            return self._do_merge(rec, number, pr, sha)
        return self._block(rec, f"unknown stage {rec['stage']}")

    def _count_crash(self, rec, stage):
        if stage in REVIEW_STAGES:
            rec[self._active_reviewer(stage)]["attempts"] += 1
        elif stage in FIX_STAGES:
            rec[self._active_reviewer(stage)]["fix_attempts"] += 1
        elif stage == "merge":
            rec["merge"]["attempts"] += 1

    def _do_review(self, rec, number, pr, sha):
        rv = self._active_reviewer(rec["stage"])
        r = rec[rv]
        cfg = self.cfg
        if r["attempts"] >= int(cfg["max_review_attempts"]):
            return self._block(rec, f"{rv} review attempts cap ({cfg['max_review_attempts']})")
        if rv == REVIEWERS[1]:
            first = rec[REVIEWERS[0]]
            first_sig_ok = not review_chain.signature_problems(first.get("signature"), sha, REVIEWERS[0], require_pass=True)
            if first["verdict"] != "pass" or str(first["sha"] or "") != sha or not first_sig_ok:
                rec["stage"] = REVIEW_STAGES[0]
                rec["status"] = "pending"
                self._history(rec, f"{REVIEWERS[0]}_pass_required", sha)
                return {"event": "reroute", "detail": f"no {REVIEWERS[0]} pass on this sha"}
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
            if verdict == "pass":
                sig, problems = _review_signature(res, sha, rv)
                if problems:
                    r.update(sha=sha, verdict=None, signature=None)
                    r["last_error"] = ("review signature rejected: " + "; ".join(problems))[:300]
                    self._history(rec, f"{rv}_signature_rejected", r["last_error"])
                    if r["attempts"] >= int(cfg["max_review_attempts"]):
                        return self._block(rec, f"{rv} review attempts cap ({cfg['max_review_attempts']})")
                    rec["status"] = "pending"
                    return {"event": f"{rv}_signature_rejected", "detail": r["last_error"]}
                r.update(sha=sha, verdict="pass", signature=sig, last_error=None)
                r["notes"] = ""
                rec["stage"] = REVIEW_STAGES[1] if rv == REVIEWERS[0] else "merge"
                rec["status"] = "pending"
                self._history(rec, f"{rv}_pass", sha)
                return {"event": f"{rv}_pass", "detail": sha}
            r.update(sha=sha, verdict="fail", signature=None, last_error=None)
            r["notes"] = str(res.get("detail") or res.get("notes") or "")[:8000]
            if r["fix_rounds"] >= int(cfg["max_fix_rounds"]):
                return self._block(rec, f"{rv} fix rounds cap ({cfg['max_fix_rounds']})")
            r["fix_rounds"] += 1
            r["fix_attempts"] = 0
            rec["stage"] = FIX_STAGES[0] if rv == REVIEWERS[0] else FIX_STAGES[1]
            rec["status"] = "pending"
            self._history(rec, f"{rv}_fail_fix_requested", f"round {r['fix_rounds']} sha {sha}")
            return {"event": f"{rv}_fail", "detail": sha}
        r["last_error"] = str(res.get("why") or res.get("error") or res.get("detail") or "review error")[:300]
        self._history(rec, f"{rv}_review_error", r["last_error"])
        if r["attempts"] >= int(cfg["max_review_attempts"]):
            return self._block(rec, f"{rv} review attempts cap ({cfg['max_review_attempts']})")
        rec["status"] = "pending"
        return {"event": f"{rv}_review_error", "detail": r["last_error"]}

    def _do_fix(self, rec, number, pr, sha):
        rv = self._active_reviewer(rec["stage"])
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
            rec["stage"] = REVIEW_STAGES[0]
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
            rec["stage"] = REVIEW_STAGES[0]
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
            **{rv: {k: rec[rv][k] for k in ("sha", "verdict", "attempts", "fix_rounds")} for rv in REVIEWERS},
            "merge": {"attempts": rec["merge"]["attempts"], "merged_sha": rec["merge"]["merged_sha"]},
            "step": step,
        }