#!/usr/bin/env python3
"""Zero-human-step pipeline engine for ONE handoff (durable state machine).

    handoff -> planned -> dispatched -> worker_running -> pr_opened
      -> deepseek_review (FAIL -> deepseek_fix -> deepseek_review)
      -> sonnet_review   (FAIL -> sonnet_fix   -> deepseek_review)
      -> merge -> done            (any stage may end in blocked)

A failed, blocked or timed out worker goes back to handoff and is planned and
dispatched again, up to max_worker_attempts. A PASS is valid only for the SHA
that was reviewed: any new commit restarts both reviewers from DeepSeek.
The merge needs both PASS verdicts on the current head SHA, green checks and
Boss authorization.

Pure engine: no network or subprocess calls. All I/O goes through the injected
adapters object (see Adapters below). Real adapters: full_pipeline_cli.py.

Python on purpose (not Rust): the whole orchestrator is Python and this sits
beside it, reusing pr_review_loop.StateLock. There is no performance need.

Usage and rules: docs/AUTO-PIPELINE.md.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from pr_review_loop import LockBusy, StateError, StateLock  # noqa: E402

STATE_SCHEMA = "hermes-full-pipeline/1"
STAGES = ("handoff", "planned", "dispatched", "worker_running", "pr_opened", "deepseek_review",
          "deepseek_fix", "sonnet_review", "sonnet_fix", "merge", "done", "blocked")
DEEPSEEK = "deepseek-1214"
SONNET = "sonnet-5.6"
REVIEWERS = (DEEPSEEK, SONNET)
MERGE_POLICIES = ("boss_ok", "auto")
WAIT_BOSS = "no boss ok on head sha"
SHA_RE = re.compile(r"^[0-9a-fA-F]{40}$")
WORKER_FAILED_STATES = frozenset({"failed", "blocked", "crashed", "timeout", "cancelled", "error"})
FAILED_CHECKS = frozenset({"FAILURE", "ERROR", "TIMED_OUT", "CANCELLED", "STARTUP_FAILURE", "ACTION_REQUIRED"})
GREEN_CHECKS = frozenset({"SUCCESS", "SKIPPED", "NEUTRAL"})

DEFAULT_CONFIG = {
    "max_worker_attempts": 3,
    "worker_cooldown_s": 60,
    "worker_timeout_s": 3600,   # also bounds one asynchronous fix job
    "max_fix_rounds": 3,        # total fixes over the whole pipeline
    "max_review_attempts": 3,   # per reviewer, per head SHA
    "max_merge_attempts": 3,
    "max_adapter_errors": 5,    # consecutive failures of one adapter call
    "lock_stale_s": 7200,
    "merge_policy": "boss_ok",
    "boss_authorized": False,   # only an explicit True allows merge_policy "auto"
    "require_checks": True,
}


class Adapters:
    """The I/O surface the engine needs. Implementations may raise; the engine bounds retries.

    plan(handoff) -> plan dict
    dispatch(plan) -> work id. MUST be idempotent on plan["dispatch_key"].
    worker_status(work_id) -> {"state": "running"|"done"|"failed"|"blocked"|"crashed", "result": str}
    ensure_pr(work_id) -> {"number", "headRefOid", "url"}
    get_pr(number) -> {"number", "state", "isDraft", "headRefOid", "merged", "merge_commit",
                       "checks": [{"name", "conclusion"}], "boss_ok", "boss_ok_sha"}
    review(reviewer, sha, diff) -> strict verdict dict from reviewers.py
    fix(reviewer, findings, sha) -> new sha, or a dict. {"pending": True} means still running.
        MUST be idempotent while the same fix is pending.
    merge(pr, sha) -> merged commit sha
    report(event, rec), alert(rec, reason)
    Optional: clock() -> seconds, set_context(rec) called before each step.
    Optional: cancel(work_id) called when a worker or fix job times out so the old job stops.
    """


def _iso(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(float(ts)))


def _has_head(pr):
    return isinstance(pr, dict) and bool(SHA_RE.match(str(pr.get("headRefOid") or "")))


def handoff_id(handoff):
    """The handoff's own id, else a stable id from its content."""
    given = str(handoff.get("id") or "").strip()
    if given:
        return given
    return "H-" + _fingerprint(handoff)[:10]


def _fingerprint(handoff):
    return hashlib.sha1(json.dumps(handoff, sort_keys=True).encode("utf-8")).hexdigest()


def new_record(handoff):
    return {
        "schema": STATE_SCHEMA,
        "id": handoff_id(handoff),
        "fingerprint": _fingerprint(handoff),
        "handoff": handoff,
        "stage": "handoff",
        "status": "pending",
        "wait_reason": None,
        "blocked_reason": None,
        "blocked_from": None,
        "plan": None,
        "work_id": None,
        "worker_attempts": 0,
        "worker_since": None,
        "not_before": 0,
        "failures": [],
        "pr": None,
        "head_sha": "",
        "reviews": {name: _new_review() for name in REVIEWERS},
        "fix_rounds": 0,
        "fix_request": None,
        "pending_fix": None,
        "merge_attempts": 0,
        "merged_sha": None,
        "errors": {},
        "history": [],
        "report_lines": [],
        "outbox": [],
        "alert_due": False,
        "updated_at": None,
    }


def _new_review():
    return {"sha": None, "verdict": None, "attempts": 0, "findings": "", "last_error": None}


def load_record(path, handoff):
    """Saved record for this handoff, or a fresh one. Corrupt or foreign state raises StateError."""
    p = Path(path)
    if not p.exists():
        if handoff is None:
            raise StateError(f"state file {p} does not exist and no handoff was given")
        return new_record(handoff)
    try:
        rec = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise StateError(f"state file {p} is unreadable: {exc}") from exc
    if not isinstance(rec, dict) or rec.get("schema") != STATE_SCHEMA or rec.get("stage") not in STAGES:
        raise StateError(f"state file {p} does not match schema {STATE_SCHEMA}")
    if handoff is not None and rec.get("fingerprint") != _fingerprint(handoff):
        raise StateError(f"state file {p} belongs to a different handoff ({rec.get('id')})")
    return rec


def save_record(path, rec):
    """Atomic save: write tmp beside the file, then replace."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(rec, indent=2), encoding="utf-8")
    os.replace(tmp, p)


class FullPipeline:
    """One engine over one state file. Call tick() until done or blocked."""

    def __init__(self, state_path, adapters, handoff=None, config=None, now=None):
        cfg = dict(DEFAULT_CONFIG)
        cfg.update(config or {})
        if cfg["merge_policy"] not in MERGE_POLICIES:
            raise ValueError(f"unknown merge policy {cfg['merge_policy']!r}")
        if handoff is not None and not str(handoff.get("goal") or "").strip():
            raise ValueError("handoff needs a non-empty goal")
        self.cfg = cfg
        self.state_path = Path(state_path)
        self.adapters = adapters
        self.handoff = handoff
        self._clock = now or getattr(adapters, "clock", None) or time.time
        self.rec = load_record(self.state_path, handoff)

    # -- helpers ---------------------------------------------------------
    def _t(self):
        return float(self._clock())

    def _save(self):
        self.rec["updated_at"] = _iso(self._t())
        save_record(self.state_path, self.rec)

    def _record(self, before, event, detail=""):
        """One history entry and one compact report line per transition."""
        rec = self.rec
        entry = {"at": _iso(self._t()), "from": before, "to": rec["stage"], "event": event,
                 "detail": str(detail)[:400]}
        rec["history"] = (rec["history"] + [entry])[-300:]
        line = f"{entry['at']} {rec['id']} {before}->{rec['stage']} {event} {entry['detail'][:120]}".rstrip()
        rec["report_lines"] = (rec["report_lines"] + [line])[-300:]
        rec["outbox"].append(event)

    def _move(self, stage, event, detail=""):
        before = self.rec["stage"]
        self.rec.update(stage=stage, status="done" if stage == "done" else "pending", wait_reason=None)
        self._record(before, event, detail)
        return {"event": event, "detail": str(detail)}

    def _wait(self, reason):
        self.rec.update(status="waiting", wait_reason=reason)
        return {"event": "wait", "detail": reason}

    def _block(self, reason):
        rec = self.rec
        before = rec["stage"]
        rec.update(stage="blocked", status="blocked", wait_reason=None,
                   blocked_reason=str(reason)[:400], blocked_from=before, alert_due=True)
        self._record(before, "blocked", reason)
        return {"event": "blocked", "detail": rec["blocked_reason"]}

    def _adapter(self, name, *args, valid=None):
        """Call an adapter. Returns (ok, value). Failures are counted per call name.

        valid(value) False counts as a failure too, so bad data is bounded like an exception.
        """
        try:
            value = getattr(self.adapters, name)(*args)
            if valid and not valid(value):
                raise ValueError(f"{name} returned unusable data")
        except Exception as exc:  # noqa: BLE001 - recorded and bounded by the caller
            count = self.rec["errors"].get(name, 0) + 1
            self.rec["errors"][name] = count
            return False, f"{type(exc).__name__}: {exc}"[:300]
        self.rec["errors"].pop(name, None)
        return True, value

    def _adapter_failed(self, name, message):
        cap = int(self.cfg["max_adapter_errors"])
        if self.rec["errors"].get(name, 0) >= cap:
            return self._block(f"{name} failed {cap} times: {message}")
        self.rec["status"] = "pending"
        return {"event": f"{name}_error", "detail": message}

    def _flush(self):
        """Deliver queued reports and alerts. A failed delivery stays queued for the next tick."""
        rec = self.rec
        while rec["outbox"]:
            try:
                self.adapters.report(rec["outbox"][0], rec)
            except Exception as exc:  # noqa: BLE001
                rec["last_report_error"] = f"{type(exc).__name__}: {exc}"[:300]
                break
            rec["outbox"].pop(0)
        if rec["alert_due"]:
            try:
                self.adapters.alert(rec, rec["blocked_reason"])
                rec["alert_due"] = False
            except Exception as exc:  # noqa: BLE001
                rec["last_report_error"] = f"{type(exc).__name__}: {exc}"[:300]

    # -- public ----------------------------------------------------------
    def tick(self):
        """Advance by one step and save. Safe to call repeatedly."""
        try:
            with StateLock(self.state_path, float(self.cfg["lock_stale_s"]), self._t):
                # Re-read under the lock so a tick never acts on another writer's stale state.
                self.rec = load_record(self.state_path, self.handoff)
                context = getattr(self.adapters, "set_context", None)
                if context:
                    context(self.rec)
                step = self._advance()
                self._save()
                self._flush()
                self._save()
                return self.summary(step)
        except LockBusy as exc:
            return self.summary({"event": "busy", "detail": str(exc)})

    def run_until_done(self, max_steps=200, sleep=None, poll_s=0):
        """Tick until done, blocked, waiting for Boss, or the step cap.

        sleep(poll_s) is called between ticks that could not make progress.
        """
        result = self.summary(None)
        for _ in range(int(max_steps)):
            result = self.tick()
            if result["stage"] in ("done", "blocked"):
                return result
            if result["status"] == "waiting" and result["wait_reason"] == WAIT_BOSS:
                return result  # only Boss can change this
            event = result["step"]["event"]
            if sleep and (event in ("wait", "busy") or event.endswith("_error")):
                sleep(poll_s)
        result["step_cap"] = True
        return result

    run = run_until_done

    def summary(self, step):
        rec = self.rec
        return {
            "id": rec["id"],
            "stage": rec["stage"],
            "status": rec["status"],
            "wait_reason": rec["wait_reason"],
            "blocked_reason": rec["blocked_reason"],
            "work_id": rec["work_id"],
            "pr": rec["pr"],
            "head_sha": rec["head_sha"],
            "merged_sha": rec["merged_sha"],
            "worker_attempts": rec["worker_attempts"],
            "fix_rounds": rec["fix_rounds"],
            "step": step,
        }

    # -- state machine ---------------------------------------------------
    def _advance(self):
        stage = self.rec["stage"]
        if stage in ("done", "blocked"):
            return {"event": stage, "detail": self.rec["blocked_reason"] or ""}
        if stage == "handoff":
            return self._plan()
        if stage == "planned":
            return self._dispatch()
        if stage == "dispatched":
            return self._move("worker_running", "worker_started", self.rec["work_id"])
        if stage == "worker_running":
            return self._poll_worker()
        if stage == "pr_opened":
            return self._move("deepseek_review", "review_requested", self.rec["head_sha"])
        return self._pr_step(stage)

    def _plan(self):
        rec = self.rec
        if self._t() < float(rec["not_before"] or 0):
            return self._wait("worker retry cooldown")
        request = dict(rec["handoff"], id=rec["id"])
        if rec["failures"]:
            request["previous_failure"] = rec["failures"][-1]
        ok, plan = self._adapter("plan", request)
        if not ok:
            return self._adapter_failed("plan", plan)
        if not isinstance(plan, dict):
            return self._block("plan adapter returned no plan")
        attempt = rec["worker_attempts"] + 1
        rec["plan"] = dict(plan, dispatch_key=f"{rec['id']}-a{attempt}", attempt=attempt)
        return self._move("planned", "planned", f"attempt {attempt}")

    def _dispatch(self):
        rec = self.rec
        # The plan and its dispatch_key are already on disk, so a crash here re-sends the same key.
        ok, work_id = self._adapter("dispatch", rec["plan"])
        if not ok:
            return self._adapter_failed("dispatch", work_id)
        if not work_id:
            return self._block("dispatch adapter returned no work id")
        rec.update(work_id=str(work_id), worker_attempts=rec["plan"]["attempt"], worker_since=self._t())
        return self._move("dispatched", "dispatched", work_id)

    def _cancel(self, work_id):
        """Tell the adapter to cancel a timed-out job. Optional; failures here are recorded only."""
        fn = getattr(self.adapters, "cancel", None)
        if not work_id or not callable(fn):
            return
        try:
            fn(str(work_id))
        except Exception as exc:  # noqa: BLE001
            self.rec["last_cancel_error"] = f"{type(exc).__name__}: {exc}"[:300]

    def _poll_worker(self):
        rec = self.rec
        ok, status = self._adapter("worker_status", rec["work_id"])
        if not ok:
            return self._adapter_failed("worker_status", status)
        status = status if isinstance(status, dict) else {}
        state = str(status.get("state") or "").lower()
        result = str(status.get("result") or "").strip()
        if state in WORKER_FAILED_STATES:
            return self._worker_failed(f"worker {state}: {result}")
        if state == "done":
            if result.upper().startswith("VERDICT: FAIL"):
                return self._worker_failed(f"worker reported {result}")
            return self._open_pr()
        if self._t() - float(rec["worker_since"] or 0) > float(self.cfg["worker_timeout_s"]):
            self._cancel(rec["work_id"])
            return self._worker_failed(f"worker timeout after {self.cfg['worker_timeout_s']}s")
        return self._wait("worker running")

    def _open_pr(self):
        rec = self.rec
        ok, pr = self._adapter("ensure_pr", rec["work_id"],
                               valid=lambda v: _has_head(v) and bool(v.get("number")))
        if not ok:
            if rec["errors"].get("ensure_pr", 0) >= int(self.cfg["max_adapter_errors"]):
                rec["errors"].pop("ensure_pr", None)
                return self._worker_failed(f"worker finished without a usable PR: {pr}")
            rec["status"] = "pending"
            return {"event": "ensure_pr_error", "detail": pr}
        rec["pr"] = {"number": pr["number"], "url": pr.get("url") or ""}
        rec["head_sha"] = str(pr["headRefOid"])
        return self._move("pr_opened", "pr_opened", f"#{pr['number']} {rec['head_sha']}")

    def _worker_failed(self, reason):
        rec = self.rec
        rec["failures"] = (rec["failures"] + [str(reason)[:600]])[-10:]
        cap = int(self.cfg["max_worker_attempts"])
        if rec["worker_attempts"] >= cap:
            return self._block(f"worker failed {rec['worker_attempts']} times (limit {cap}): {reason}")
        rec["not_before"] = self._t() + float(self.cfg["worker_cooldown_s"])
        rec["work_id"] = None
        return self._move("handoff", "worker_retry", reason)

    # -- PR stages -------------------------------------------------------
    def _get_pr(self):
        return self._adapter("get_pr", self.rec["pr"]["number"], valid=_has_head)

    def _pr_step(self, stage):
        ok, pr = self._get_pr()
        if not ok:
            return self._adapter_failed("get_pr", pr)
        sha = str(pr["headRefOid"])
        state = str(pr.get("state") or "OPEN").upper()
        if pr.get("merged") or state == "MERGED":
            return self._merged_elsewhere(pr, sha)
        if state != "OPEN":
            return self._block(f"PR is {state.lower()}, not open")
        if sha != self.rec["head_sha"]:
            return self._new_head(sha)
        if stage in ("deepseek_review", "sonnet_review"):
            return self._review(DEEPSEEK if stage == "deepseek_review" else SONNET, pr, sha)
        if stage in ("deepseek_fix", "sonnet_fix"):
            return self._fix(sha)
        return self._merge(pr, sha)

    def _merged_elsewhere(self, pr, sha):
        """The PR is already merged: fine only when both reviews passed exactly this head."""
        if sha == self.rec["head_sha"] and self._both_passed(sha):
            self.rec["merged_sha"] = str(pr.get("merge_commit") or "") or sha
            return self._move("done", "already_merged", self.rec["merged_sha"])
        return self._block(f"PR was merged outside the pipeline without both reviews on {sha}")

    def _new_head(self, sha):
        """Same-SHA rule: a new commit voids every verdict and restarts from DeepSeek."""
        rec = self.rec
        old = rec["head_sha"]
        rec.update(head_sha=sha, fix_request=None, pending_fix=None, merge_attempts=0,
                   reviews={name: _new_review() for name in REVIEWERS})
        return self._move("deepseek_review", "head_changed", f"{old} -> {sha}")

    def _passed(self, reviewer, sha):
        r = self.rec["reviews"][reviewer]
        return r["verdict"] == "PASS" and r["sha"] == sha

    def _both_passed(self, sha):
        return all(self._passed(name, sha) for name in REVIEWERS)

    def _review(self, reviewer, pr, sha):
        rec = self.rec
        if reviewer == SONNET and not self._passed(DEEPSEEK, sha):
            return self._move("deepseek_review", "deepseek_pass_required", sha)
        r = rec["reviews"][reviewer]
        cap = int(self.cfg["max_review_attempts"])
        if r["attempts"] >= cap:
            return self._block(f"{reviewer} gave no valid verdict in {cap} attempts: {r['last_error']}")
        r["attempts"] += 1
        self._save()  # a crash during the call still counts as an attempt
        ok, res = self._adapter("review", reviewer, sha, pr.get("diff"))
        rec["errors"].pop("review", None)  # review retries are bounded by attempts above
        res = res if ok and isinstance(res, dict) else {"verdict": "ERROR", "reason": res}
        verdict = str(res.get("verdict") or "ERROR").upper()
        reviewed = str(res.get("reviewed_sha") or "").lower()
        if verdict in ("PASS", "FAIL") and res.get("valid") is True and reviewed == sha.lower():
            r.update(sha=sha, verdict=verdict, findings=str(res.get("findings") or "")[:8000], last_error=None)
            if verdict == "PASS":
                nxt = "sonnet_review" if reviewer == DEEPSEEK else "merge"
                return self._move(nxt, f"{reviewer}_pass", sha)
            return self._request_fix("deepseek_fix" if reviewer == DEEPSEEK else "sonnet_fix",
                                     reviewer, r["findings"], f"{reviewer}_fail")
        if verdict in ("PASS", "FAIL") and reviewed != sha.lower():
            r["last_error"] = f"stale verdict {verdict} for {reviewed or 'no sha'}, expected {sha}"
        else:
            r["last_error"] = f"{verdict}: {res.get('reason') or res.get('error') or 'no valid verdict'}"[:300]
        if r["attempts"] >= cap:
            return self._block(f"{reviewer} gave no valid verdict in {cap} attempts: {r['last_error']}")
        rec["status"] = "pending"
        return {"event": "review_error", "detail": r["last_error"]}

    def _request_fix(self, stage, reviewer, findings, event):
        rec = self.rec
        cap = int(self.cfg["max_fix_rounds"])
        if rec["fix_rounds"] >= cap:
            return self._block(f"fix rounds exhausted ({cap}), last failure from {reviewer}")
        rec["fix_rounds"] += 1
        rec["fix_request"] = {"reviewer": reviewer, "findings": findings}
        rec["pending_fix"] = None
        return self._move(stage, event, rec["head_sha"])

    def _fix(self, sha):
        """Dispatch or poll the fix. Only a new head SHA seen on the PR counts as fixed."""
        rec = self.rec
        request = rec["fix_request"]
        if not rec["pending_fix"]:
            rec["pending_fix"] = {"since": self._t(), "round": rec["fix_rounds"]}
            self._save()  # a crash from here resumes the same fix, not a second one
        ok, res = self._adapter("fix", request["reviewer"], request["findings"], sha)
        if not ok:
            # Adapter error (for example an unreadable plan file): retry the SAME fix round
            # instead of using one up and starting a second fix job.
            return self._adapter_failed("fix", res)
        rec["errors"].pop("fix", None)  # fix retries are bounded by fix rounds
        if isinstance(res, dict) and res.get("pending"):
            if res.get("work_id") and not rec["pending_fix"].get("work_id"):
                rec["pending_fix"]["work_id"] = str(res["work_id"])
            if self._t() - float(rec["pending_fix"]["since"]) <= float(self.cfg["worker_timeout_s"]):
                return self._wait("fix running")
            self._cancel(rec["pending_fix"].get("work_id"))
            return self._fix_failed("fix timed out")
        seen, pr = self._get_pr()
        if not seen:
            # Keep pending_fix: the next tick asks again and reads the head again.
            return self._adapter_failed("get_pr", pr)
        head = str(pr["headRefOid"])
        if head != sha:
            return self._new_head(head)
        error = res.get("error") if isinstance(res, dict) else None
        return self._fix_failed(error or "fix did not push a new commit")

    def _fix_failed(self, error):
        rec = self.rec
        request = rec["fix_request"]
        return self._request_fix(rec["stage"], request["reviewer"], request["findings"],
                                 f"fix_retry ({str(error)[:200]})")

    # -- merge -----------------------------------------------------------
    def _authorization_problem(self, pr, sha):
        """None when Boss authorized this merge. Never inferred from PR text or reviewer output."""
        policy = self.cfg["merge_policy"]
        if policy == "auto":
            return None if self.cfg["boss_authorized"] is True else "auto merge needs Boss authorization"
        if policy == "boss_ok":
            ok = pr.get("boss_ok") is True and str(pr.get("boss_ok_sha") or "").lower() == sha.lower()
            return None if ok else WAIT_BOSS
        return f"unknown merge policy {policy!r}"

    def _merge(self, pr, sha):
        rec = self.rec
        if not self._both_passed(sha):
            return self._move("deepseek_review", "both_passes_required", sha)
        if pr.get("isDraft"):
            return self._wait("PR is draft")
        if self.cfg["require_checks"]:
            checks = pr.get("checks") or []
            conclusions = [str(c.get("conclusion") or "").upper() for c in checks]
            failed = [str(c.get("name") or "?") for c, got in zip(checks, conclusions) if got in FAILED_CHECKS]
            if failed:
                return self._request_fix("sonnet_fix", "ci-checks",
                                         "CI checks failed: " + ", ".join(failed), "checks_failed")
            if not checks or any(got not in GREEN_CHECKS for got in conclusions):
                return self._wait("checks not green")
        problem = self._authorization_problem(pr, sha)
        if problem == WAIT_BOSS:
            return self._wait(problem)
        if problem:
            return self._block(problem)
        cap = int(self.cfg["max_merge_attempts"])
        if rec["merge_attempts"] >= cap:
            return self._block(f"merge failed {cap} times")
        rec["merge_attempts"] += 1
        self._save()
        ok, merged = self._adapter("merge", pr, sha)
        rec["errors"].pop("merge", None)  # merge retries are bounded by merge_attempts
        return self._verify_merge(ok, merged, sha)

    def _verify_merge(self, ok, merged, sha):
        """Confirm the merge on the PR itself before calling it done."""
        rec = self.rec
        seen, after = self._get_pr()
        landed = seen and (after.get("merged") or str(after.get("state") or "").upper() == "MERGED")
        if landed:
            if str(after["headRefOid"]) != sha:
                return self._block(f"PR merged with head {after['headRefOid']}, reviewed {sha}")
            commit = str(after.get("merge_commit") or "")
            returned = str(merged) if ok and SHA_RE.match(str(merged)) else ""
            if returned and commit and returned != commit:
                return self._block(f"merged sha mismatch: merge returned {returned}, PR shows {commit}")
            if not (returned or commit):
                return self._block("PR shows merged but no merge commit sha could be verified")
            rec["merged_sha"] = commit or returned
            return self._move("done", "merged", rec["merged_sha"])
        error = merged if not ok else "merge not confirmed on the PR"
        if rec["merge_attempts"] >= int(self.cfg["max_merge_attempts"]):
            return self._block(f"merge failed {rec['merge_attempts']} times: {error}")
        rec["status"] = "pending"
        return {"event": "merge_error", "detail": str(error)}


if __name__ == "__main__":
    from full_pipeline_cli import main

    sys.exit(main())
