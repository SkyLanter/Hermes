#!/usr/bin/env python3
"""Automatic PR review chain: DeepSeek 1214 + Sonnet 5.6 in parallel, then merge.

One run drains as many open PRs as it can instead of stopping after the first
action.  For every eligible PR the two reviewers run concurrently on the exact
same head SHA, bounded by the RouterPlus limits (20 requests in flight, 300
requests per minute).  Rules kept from the original chain:

  * both reviews must PASS on the same head SHA before a merge;
  * a FIX verdict, failing check or merge conflict sends the PR back for a fix
    round, at most 3 rounds, then the PR is marked NEEDS HUMAN;
  * a conflicting PR is never merged;
  * a PR whose fix job is still running is skipped until the job stops;
  * both reviews PASS but Boss has not OKed the SHA -> waiting-boss;
  * the off switch file (pr_chain.OFF) stops the whole run.

State lives in one JSON file (default C:/AI/orchestrator-home/orchestrator/pr-chain.json)
and is written atomically after every PR.  Log lines go to pr-chain.log.

Language note: Python on purpose (not Rust), because this script sits beside the
existing Python orchestrator on NUC1 and is launched by the HermesPrChain
scheduled task with pythonw.exe.
"""
from __future__ import annotations

import argparse
import collections
import concurrent.futures
import contextlib
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path

STATE_SCHEMA = "hermes-pr-chain/1"
REVIEWERS = ("deepseek", "sonnet")
REVIEWER_LABELS = {"deepseek": "DeepSeek", "sonnet": "Sonnet"}
DEFAULT_MAX_FIX_ROUNDS = 3
DEFAULT_MAX_IN_FLIGHT = 20
DEFAULT_MAX_PER_MIN = 300
DEFAULT_MAX_PRS_PARALLEL = 8
DEFAULT_DEEPSEEK_MODEL = "deepseek-v4.1-flash-1214"
DEFAULT_SONNET_MODEL = "claude-sonnet-5-6"
TERMINAL_STATUSES = frozenset({"merged", "needs-human"})
GREEN_CONCLUSIONS = frozenset({"SUCCESS", "NEUTRAL", "SKIPPED"})
CONFLICT_STATES = frozenset({"DIRTY", "CONFLICTING", "CONFLICT"})


def now_pt() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S PT")


class RouterPlusLimiter:
    """Bound concurrent requests and request rate for RouterPlus.

    At most ``max_in_flight`` calls run at once and at most ``max_per_min``
    calls start inside any rolling ``window_s`` second window.  ``clock`` and
    ``sleep`` are injectable so unit tests run without real waiting.
    """

    def __init__(self, max_in_flight=DEFAULT_MAX_IN_FLIGHT,
                 max_per_min=DEFAULT_MAX_PER_MIN, window_s=60.0,
                 clock=time.monotonic, sleep=time.sleep):
        self.max_in_flight = int(max_in_flight)
        self.max_per_min = int(max_per_min)
        self.window_s = float(window_s)
        self._clock = clock
        self._sleep = sleep
        self._cond = threading.Condition(threading.Lock())
        self._in_flight = 0
        self._stamps = collections.deque()
        self.peak_in_flight = 0
        self.total_requests = 0

    def acquire(self):
        while True:
            wait_s = None
            with self._cond:
                now = self._clock()
                while self._stamps and now - self._stamps[0] >= self.window_s:
                    self._stamps.popleft()
                if (self._in_flight < self.max_in_flight
                        and len(self._stamps) < self.max_per_min):
                    self._in_flight += 1
                    self._stamps.append(now)
                    self.total_requests += 1
                    if self._in_flight > self.peak_in_flight:
                        self.peak_in_flight = self._in_flight
                    return
                if len(self._stamps) >= self.max_per_min:
                    wait_s = self.window_s - (now - self._stamps[0])
            if wait_s is not None:
                self._sleep(max(wait_s, 0.001))
            else:
                with self._cond:
                    self._cond.wait(timeout=0.05)

    def release(self):
        with self._cond:
            if self._in_flight > 0:
                self._in_flight -= 1
            self._cond.notify_all()

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.release()
        return False


def _new_record(number, pr):
    return {
        "number": int(number),
        "repo": pr.get("repo") or "",
        "status": "pending",
        "head_sha": pr.get("headRefOid") or pr.get("head_sha"),
        "fix_rounds": 0,
        "fix_job_id": None,
        "fix_sent_sha": None,
        "last_findings": [],
        "deepseek": {"sha": None, "verdict": None, "findings": [], "error": None},
        "sonnet": {"sha": None, "verdict": None, "findings": [], "error": None},
        "merged_sha": None,
        "last_error": None,
        "updated": now_pt(),
    }


class PRChain:
    """Multi-PR, parallel-review chain engine with injectable adapters."""

    def __init__(self, adapters, state_file, log_file=None, off_switch=None,
                 max_fix_rounds=DEFAULT_MAX_FIX_ROUNDS,
                 limiter=None, max_prs_parallel=DEFAULT_MAX_PRS_PARALLEL):
        self.adapters = adapters
        self.state_file = Path(state_file)
        self.log_file = Path(log_file) if log_file else None
        self.off_switch = Path(off_switch) if off_switch else None
        self.max_fix_rounds = int(max_fix_rounds)
        self.limiter = limiter or RouterPlusLimiter()
        self.max_prs_parallel = max(1, int(max_prs_parallel))
        self._state_lock = threading.Lock()
        self._log_lock = threading.Lock()

    # -- logging / state -------------------------------------------------
    def log(self, line):
        text = "%s %s" % (now_pt(), line)
        with self._log_lock:
            if self.log_file is not None:
                try:
                    self.log_file.parent.mkdir(parents=True, exist_ok=True)
                    with open(self.log_file, "a", encoding="utf-8") as fh:
                        fh.write(text + "\n")
                except OSError:
                    pass
            print(text)

    def _load_state(self):
        if self.state_file.exists():
            try:
                data = json.loads(self.state_file.read_text(encoding="utf-8"))
                if isinstance(data, dict) and isinstance(data.get("prs"), dict):
                    return data
            except (OSError, ValueError):
                pass
        return {"schema": STATE_SCHEMA, "prs": {}}

    def _save_state(self, state):
        with self._state_lock:
            self.state_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.state_file.with_suffix(self.state_file.suffix + ".tmp")
            tmp.write_text(json.dumps(state, indent=2, sort_keys=True), encoding="utf-8")
            os.replace(tmp, self.state_file)

    # -- main run --------------------------------------------------------
    def run(self):
        if self.off_switch is not None and self.off_switch.exists():
            self.log("off switch present (%s); skipping run" % self.off_switch)
            return {"skipped": "off", "processed": 0, "merged": 0}

        state = self._load_state()
        prs = list(self.adapters.list_open_prs() or [])
        eligible = []
        for pr in prs:
            number = int(pr["number"])
            with self._state_lock:
                rec = state["prs"].get(str(number))
                if rec is None:
                    rec = _new_record(number, pr)
                    state["prs"][str(number)] = rec
            if rec.get("status") in TERMINAL_STATUSES:
                continue
            if pr.get("isDraft"):
                continue
            eligible.append((pr, number))

        merged = 0
        if eligible:
            workers = min(self.max_prs_parallel, len(eligible))
            with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
                futures = [pool.submit(self._process_pr, pr, number, state)
                           for pr, number in eligible]
                for fut in futures:
                    try:
                        if fut.result():
                            merged += 1
                    except Exception as exc:  # one bad PR never stops the rest
                        self.log("PR worker error: %s: %s" % (type(exc).__name__, exc))
        self._save_state(state)
        self.log("run done: %d open, %d eligible, %d merged, %d requests"
                 % (len(prs), len(eligible), merged, self.limiter.total_requests))
        return {"skipped": None, "processed": len(eligible), "merged": merged,
                "requests": self.limiter.total_requests}

    # -- per PR ----------------------------------------------------------
    def _process_pr(self, pr, number, state):
        with self._state_lock:
            rec = state["prs"][str(number)]
        fresh = self.adapters.get_pr(number) or pr
        sha = fresh.get("headRefOid") or fresh.get("head_sha")
        if not sha:
            rec["last_error"] = "no head SHA"
            self._save_state(state)
            return False
        rec["head_sha"] = sha
        rec["updated"] = now_pt()

        # Wait while a fix job for this PR is still running.
        job_id = rec.get("fix_job_id")
        if job_id and self.adapters.fix_job_running(job_id):
            self.log("PR #%d waiting for fix job %s" % (number, job_id))
            self._save_state(state)
            return False
        if job_id and not self.adapters.fix_job_running(job_id):
            if sha == rec.get("fix_sent_sha"):
                # Job stopped without a new commit: re-send the same round.
                self.log("PR #%d fix job %s stopped with no new commit; re-sending"
                         % (number, job_id))
                if rec["fix_rounds"] >= self.max_fix_rounds:
                    self._needs_human(rec, "fix job produced no commit after %d rounds"
                                      % rec["fix_rounds"])
                else:
                    # Re-send the SAME round; a stopped job does not burn a round.
                    self._send_fix(rec, number, sha, max(1, rec["fix_rounds"]),
                                   rec.get("last_findings") or
                                   ["Fix job stopped without a new commit; apply the fixes and push."])
                self._save_state(state)
                return False
            rec["fix_job_id"] = None

        # Conflict rule: never merge a conflicting PR.
        if self.adapters.is_conflict(fresh):
            self._handle_fix_trigger(rec, number, sha,
                                     ["PR conflicts with main; rebase on main and resolve conflicts."],
                                     "merge conflict")
            self._save_state(state)
            return False

        # Failing checks send the PR back for a fix round.
        if not self.adapters.checks_green(fresh):
            self._handle_fix_trigger(rec, number, sha,
                                     ["CI checks are not green on head %s; fix the failing checks." % sha],
                                     "checks not green")
            self._save_state(state)
            return False

        # Both reviewers run in parallel on the exact same head SHA.
        results = self._run_reviews_parallel(number, sha, fresh)

        # Same-SHA rule: a head move during review discards both verdicts.
        latest = self.adapters.get_pr(number) or {}
        latest_sha = latest.get("headRefOid") or latest.get("head_sha")
        if latest_sha and latest_sha != sha:
            self.log("PR #%d head moved %s -> %s during review; verdicts discarded"
                     % (number, sha[:12], latest_sha[:12]))
            rec["head_sha"] = latest_sha
            self._save_state(state)
            return False

        errors = []
        for rv in REVIEWERS:
            res = results.get(rv) or {}
            rec[rv] = {
                "sha": sha,
                "verdict": res.get("verdict"),
                "findings": list(res.get("findings") or []),
                "error": res.get("error"),
            }
            if res.get("error"):
                errors.append("%s: %s" % (rv, res["error"]))
                self.log("PR #%d %s review: ERROR %s"
                         % (number, REVIEWER_LABELS[rv], res["error"]))
            else:
                self.log("PR #%d %s review: %s"
                         % (number, REVIEWER_LABELS[rv], res.get("verdict") or "UNKNOWN"))
        if errors:
            rec["last_error"] = "; ".join(errors)[:300]
            self._save_state(state)
            return False

        verdicts = {rv: rec[rv]["verdict"] for rv in REVIEWERS}
        if all(v == "PASS" for v in verdicts.values()):
            if not self.adapters.boss_ok(fresh, sha):
                rec["status"] = "waiting-boss"
                self.log("PR #%d both reviews PASS on %s; waiting for Boss OK"
                         % (number, sha[:12]))
                self._save_state(state)
                return False
            # Re-check conflict and checks on a fresh read right before merge.
            gate_pr = self.adapters.get_pr(number) or fresh
            if self.adapters.is_conflict(gate_pr):
                self._handle_fix_trigger(rec, number, sha,
                                         ["PR conflicts with main; rebase on main and resolve conflicts."],
                                         "merge conflict")
                self._save_state(state)
                return False
            if not self.adapters.checks_green(gate_pr):
                self._handle_fix_trigger(rec, number, sha,
                                         ["CI checks are not green on head %s; fix the failing checks." % sha],
                                         "checks not green")
                self._save_state(state)
                return False
            res = self.adapters.merge(number, sha) or {}
            if res.get("merged"):
                rec["status"] = "merged"
                rec["merged_sha"] = res.get("merge_sha") or sha
                rec["fix_job_id"] = None
                self.log("PR #%d MERGED at %s" % (number, rec["merged_sha"]))
                self._save_state(state)
                return True
            rec["last_error"] = str(res.get("error") or "merge not confirmed")[:300]
            self.log("PR #%d merge failed: %s" % (number, rec["last_error"]))
            self._save_state(state)
            return False

        findings = []
        for rv in REVIEWERS:
            if verdicts.get(rv) != "PASS":
                findings.extend(rec[rv]["findings"] or [])
        self._handle_fix_trigger(rec, number, sha, findings, "review FIX")
        self._save_state(state)
        return False

    def _handle_fix_trigger(self, rec, number, sha, findings, reason):
        if rec["fix_rounds"] >= self.max_fix_rounds:
            self._needs_human(rec, "%s after %d fix rounds" % (reason, rec["fix_rounds"]))
            return
        self._send_fix(rec, number, sha, rec["fix_rounds"] + 1, findings)

    def _send_fix(self, rec, number, sha, round_no, findings):
        job_id = "prfix-%d" % number if round_no == 1 else "prfix-%d-r%d" % (number, round_no)
        self.adapters.send_fix(number, sha, list(findings), round_no, job_id)
        rec["fix_rounds"] = round_no
        rec["fix_job_id"] = job_id
        rec["fix_sent_sha"] = sha
        rec["last_findings"] = list(findings)
        rec["status"] = "waiting-fix"
        rec["updated"] = now_pt()
        self.log("PR #%d fix round %d sent: %s" % (number, round_no, job_id))

    def _needs_human(self, rec, reason):
        rec["status"] = "needs-human"
        rec["last_error"] = reason[:300]
        rec["updated"] = now_pt()
        self.log("PR #%d NEEDS HUMAN: %s" % (rec["number"], reason))

    def _run_reviews_parallel(self, number, sha, pr):
        results = {}

        def one(reviewer):
            try:
                with self.limiter:
                    res = self.adapters.run_review(reviewer, number, sha, pr)
                results[reviewer] = res if isinstance(res, dict) else {
                    "error": "review adapter returned no dict"}
            except Exception as exc:
                results[reviewer] = {"error": "%s: %s" % (type(exc).__name__, exc)}

        threads = [threading.Thread(target=one, args=(rv,), daemon=True)
                   for rv in REVIEWERS]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        return results


# ---------------------------------------------------------------------------
# Live adapters (gh CLI, hermes CLI, claude CLI)
# ---------------------------------------------------------------------------
class LiveAdapters:
    """Real side effects for the chain.  All commands are argv lists, no shell."""

    def __init__(self, repo_dir, gh_repo, queue_dir, jobs_root,
                 hermes_bin="hermes", claude_bin="claude",
                 deepseek_model=DEFAULT_DEEPSEEK_MODEL,
                 sonnet_model=DEFAULT_SONNET_MODEL,
                 boss_ok_label="boss-ok", timeout=1800,
                 scratch_dir=None):
        self.repo_dir = str(repo_dir)
        self.gh_repo = gh_repo
        self.queue_dir = Path(queue_dir)
        self.jobs_root = Path(jobs_root)
        self.hermes_bin = hermes_bin
        self.claude_bin = claude_bin
        self.deepseek_model = deepseek_model
        self.sonnet_model = sonnet_model
        self.boss_ok_label = boss_ok_label
        self.timeout = int(timeout)
        self.scratch_dir = Path(scratch_dir) if scratch_dir else Path(tempfile.gettempdir())

    def _run(self, argv, input_text=None, timeout=None):
        return subprocess.run(argv, cwd=self.repo_dir, input=input_text,
                              capture_output=True, text=True,
                              timeout=timeout or self.timeout)

    def _gh_json(self, args):
        proc = self._run(["gh"] + list(args))
        if proc.returncode != 0:
            raise RuntimeError("gh failed: %s" % (proc.stderr.strip()[:200] or proc.returncode))
        return json.loads(proc.stdout or "{}")

    PR_FIELDS = ("number,title,headRefOid,isDraft,mergeable,mergeStateStatus,"
                 "statusCheckRollup,body,labels,state")

    def list_open_prs(self):
        data = self._gh_json(["pr", "list", "--repo", self.gh_repo, "--state", "open",
                              "--limit", "200", "--json", self.PR_FIELDS])
        return data if isinstance(data, list) else []

    def get_pr(self, number):
        return self._gh_json(["pr", "view", str(number), "--repo", self.gh_repo,
                              "--json", self.PR_FIELDS])

    def head_sha(self, number):
        return (self.get_pr(number) or {}).get("headRefOid")

    def is_conflict(self, pr):
        if not isinstance(pr, dict):
            return False
        if pr.get("mergeable") is False:
            return True
        if str(pr.get("mergeable") or "").strip().upper() == "CONFLICTING":
            return True
        return str(pr.get("mergeStateStatus") or "").strip().upper() in CONFLICT_STATES

    def checks_green(self, pr):
        rollup = pr.get("statusCheckRollup") or []
        for check in rollup:
            if not isinstance(check, dict):
                continue
            conclusion = str(check.get("conclusion") or check.get("state") or "").upper()
            if conclusion and conclusion not in GREEN_CONCLUSIONS:
                return False
        return True

    def boss_ok(self, pr, sha):
        labels = pr.get("labels") or []
        names = [l.get("name") if isinstance(l, dict) else str(l) for l in labels]
        if self.boss_ok_label in names:
            return True
        body = pr.get("body") or ""
        return bool(re.search(r"\[[xX]\]\s*Boss OK", body))

    def _review_prompt(self, number, sha):
        diff = self._run(["gh", "pr", "diff", str(number), "--repo", self.gh_repo])
        diff_text = (diff.stdout or "")[:120000]
        return (
            "Review PR #%d in %s at head SHA %s.\n"
            "Only report real code defects in the changed files, not paperwork.\n"
            "End with one line: REVIEW: PASS or REVIEW: FIX, then findings.\n\n"
            "Diff:\n%s\n" % (number, self.gh_repo, sha, diff_text)
        )

    def run_review(self, reviewer, number, sha, pr):
        prompt = self._review_prompt(number, sha)
        if reviewer == "deepseek":
            self.scratch_dir.mkdir(parents=True, exist_ok=True)
            fd, path = tempfile.mkstemp(prefix="prchain-review-", suffix=".txt",
                                        dir=str(self.scratch_dir))
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(prompt)
                proc = self._run([self.hermes_bin, "chat", "-Q", "--provider",
                                  "custom:vercel", "-m", self.deepseek_model,
                                  "--query-file", path])
            finally:
                try:
                    os.unlink(path)
                except OSError:
                    pass
        else:
            proc = self._run([self.claude_bin, "-p", "--model", self.sonnet_model,
                              "--print"], input_text=prompt)
        if proc.returncode != 0:
            return {"error": "reviewer exited %d: %s"
                             % (proc.returncode, (proc.stderr or "").strip()[:200])}
        return parse_review_output(proc.stdout or "")

    def send_fix(self, number, sha, findings, round_no, job_id):
        self.queue_dir.mkdir(parents=True, exist_ok=True)
        lines = [
            "title: %s" % job_id,
            "kind: coding",
            "priority: normal",
            "",
            "# %s: fix PR #%d round %d" % (job_id, number, round_no),
            "",
            "PR: %s#%d" % (self.gh_repo, number),
            "Head SHA reviewed: %s" % sha,
            "",
            "Fix these findings, commit and push to the PR branch:",
        ]
        lines += ["- %s" % f for f in (findings or ["Apply the requested fixes."])]
        path = self.queue_dir / ("%s.md" % job_id)
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return job_id

    def fix_job_running(self, job_id):
        if (self.queue_dir / ("%s.md" % job_id)).exists():
            return True
        try:
            for folder in self.jobs_root.glob("*%s*" % job_id):
                status = folder / "status.json"
                if status.exists():
                    try:
                        data = json.loads(status.read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        continue
                    if str(data.get("state") or data.get("status") or "").lower() in (
                            "running", "queued", "dispatched", "in_progress"):
                        return True
        except OSError:
            pass
        return False

    def merge(self, number, sha):
        proc = self._run(["gh", "pr", "merge", str(number), "--repo", self.gh_repo,
                          "--squash", "--match-head-commit", sha])
        if proc.returncode != 0:
            return {"merged": False, "error": (proc.stderr or "").strip()[:300]}
        info = self.get_pr(number) or {}
        state = str(info.get("state") or "").upper()
        commit = info.get("mergeCommit") or {}
        merge_sha = commit.get("oid") if isinstance(commit, dict) else None
        return {"merged": state == "MERGED", "merge_sha": merge_sha or sha,
                "error": None if state == "MERGED" else "state %s" % state}


def parse_review_output(text):
    """Parse the last REVIEW: PASS|FIX line and the findings after it."""
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    verdict = None
    findings = []
    for idx in range(len(lines) - 1, -1, -1):
        m = re.match(r"^REVIEW:\s*(PASS|FIX)\b", lines[idx], re.IGNORECASE)
        if m:
            verdict = m.group(1).upper()
            findings = lines[idx + 1:]
            break
    if verdict is None:
        return {"error": "no REVIEW: PASS|FIX line in reviewer output"}
    return {"verdict": verdict, "findings": findings}


def build_parser():
    parser = argparse.ArgumentParser(description="Automatic PR review chain")
    parser.add_argument("--repo", default="C:/AI/orchestrator")
    parser.add_argument("--gh-repo", default="SkyLanter/Hermes")
    parser.add_argument("--state-file",
                        default="C:/AI/orchestrator-home/orchestrator/pr-chain.json")
    parser.add_argument("--log-file",
                        default="C:/AI/orchestrator-home/orchestrator/pr-chain.log")
    parser.add_argument("--off-switch", default="C:/AI/orchestrator/pr_chain.OFF")
    parser.add_argument("--queue-dir", default="C:/AI/shared/jobs/queue")
    parser.add_argument("--jobs-root", default="C:/AI/shared/jobs")
    parser.add_argument("--hermes-bin", default="hermes")
    parser.add_argument("--claude-bin", default="claude")
    parser.add_argument("--deepseek-model", default=DEFAULT_DEEPSEEK_MODEL)
    parser.add_argument("--sonnet-model", default=DEFAULT_SONNET_MODEL)
    parser.add_argument("--max-fix-rounds", type=int, default=DEFAULT_MAX_FIX_ROUNDS)
    parser.add_argument("--max-in-flight", type=int, default=DEFAULT_MAX_IN_FLIGHT)
    parser.add_argument("--max-per-min", type=int, default=DEFAULT_MAX_PER_MIN)
    parser.add_argument("--max-prs-parallel", type=int, default=DEFAULT_MAX_PRS_PARALLEL)
    parser.add_argument("--timeout", type=int, default=1800)
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    adapters = LiveAdapters(
        repo_dir=args.repo, gh_repo=args.gh_repo, queue_dir=args.queue_dir,
        jobs_root=args.jobs_root, hermes_bin=args.hermes_bin,
        claude_bin=args.claude_bin, deepseek_model=args.deepseek_model,
        sonnet_model=args.sonnet_model, timeout=args.timeout)
    limiter = RouterPlusLimiter(max_in_flight=args.max_in_flight,
                                max_per_min=args.max_per_min)
    chain = PRChain(adapters, state_file=args.state_file, log_file=args.log_file,
                    off_switch=args.off_switch, max_fix_rounds=args.max_fix_rounds,
                    limiter=limiter, max_prs_parallel=args.max_prs_parallel)
    summary = chain.run()
    return 0 if not summary.get("skipped") else 0


if __name__ == "__main__":
    sys.exit(main())
