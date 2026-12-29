#!/usr/bin/env python3
"""Unattended orchestrator-to-worker pipeline gate (queue drain, reviews, merge, zero human steps).

One place for the unattended path:
  * Queue drain: every queued piece is dispatched one at a time to whichever worker has real
    live RAM room: under the 92% gate and at least 1.2 GB free (RAM_RESERVE_GB). A piece never
    sits queued while room exists; when room opens the next piece leaves at once. The dispatcher
    module in device-router/dispatcher.py is the single dispatcher implementation; this module
    drives the same code in the dry-run simulation.
  * Review gate (order is fixed): DeepSeek 1214 (deepseek-v4.1-flash-1214) first on the exact
    head SHA; only a PASS lets Sonnet 5.6 (claude-sonnet-5-6) review the same head SHA.
  * Signature gate: every review must carry a signature (reviewer, model+version, time PT, sha,
    verdict). Both signatures must be PASS, in order, for the exact head SHA. No signature, a
    placeholder, a wrong model or a stale SHA never merges.
  * Conflict refusal: a PR reported conflicting (or with an unknown mergeable state) never
    merges, even with both reviews PASS.
  * Merge with zero human input: when both signed reviews PASS on the same head SHA, checks are
    green and the PR is not conflicting, the gate merges with no Boss approval step and reads
    the PR back to confirm MERGED.

Dry run (no live PRs, no live workers touched):
    python orchestrator/unattended_pipeline.py --dry-run --out transcript.json
The dry run uses the real device-router/dispatcher.py with scripted worker RAM readings and
injected fake reviewers/merge (a copy only, never live GitHub).

Language: Python on purpose (not Rust), because the dispatcher and orchestrator are Python and
this gate reuses their code and data shapes; there is no native or performance need.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import importlib.util
import json
import os
import re
import shutil
import tempfile
import time
from pathlib import Path

RAM_GATE_PCT = 92.0
RAM_RESERVE_GB = 1.2
REVIEW_ORDER = ("deepseek-1214", "sonnet-5.6")
REVIEW_MODELS = {"deepseek-1214": "deepseek-v4.1-flash-1214", "sonnet-5.6": "claude-sonnet-5-6"}
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
TIME_PT_RE = re.compile(r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(:\d{2})?\s*PT$")
PLACEHOLDERS = ("<", "tbd", "todo", "n/a", "na", "none", "yyyy-mm-dd")
SIG_FIELDS = ("reviewer", "model", "time_pt", "sha", "verdict")
_FIELD_MAP = (
    ("reviewer", r"reviewer"),
    ("model", r"model"),
    ("time_pt", r"(?:time\s*\(?pt\)?|date\s*\(?pt\)?|time)"),
    ("sha", r"(?:sha|commit reviewed|head sha|commit)"),
    ("verdict", r"verdict"),
)


def _ok_value(value) -> bool:
    text = str(value or "").strip()
    if not text:
        return False
    low = text.lower()
    if low.startswith("<") and low.endswith(">"):
        return False
    return not any(p in low for p in PLACEHOLDERS if p != "<")


def parse_signature(text: str) -> dict:
    """Parse a review signature block into a dict; placeholder values are dropped (never valid)."""
    out = {}
    for line in str(text or "").splitlines():
        clean = line.replace("**", "").strip()
        for key, rx in _FIELD_MAP:
            m = re.match(rf"(?i)^{rx}\s*:\s*(.+)$", clean)
            if m and _ok_value(m.group(1)) and key not in out:
                out[key] = m.group(1).strip()
    return out


SIG_LABELS = {"reviewer": "Reviewer", "model": "Model", "time_pt": "Time PT",
              "sha": "SHA", "verdict": "Verdict"}


def format_signature(sig: dict) -> str:
    return "\n".join(f"{SIG_LABELS[k]}: {sig.get(k, '')}" for k in SIG_FIELDS)


def model_fits(reviewer: str, model: str) -> bool:
    low = str(model or "").lower()
    if reviewer == "deepseek-1214":
        return "deepseek" in low and "1214" in low
    if reviewer == "sonnet-5.6":
        return "sonnet" in low and ("5-6" in low or "5.6" in low)
    return False


def validate_signature(sig: dict, expected_sha: str) -> tuple[bool, str]:
    """True only for a complete PASS signature for the expected reviewer, model and exact head SHA."""
    if not isinstance(sig, dict):
        return False, "signature is not an object"
    for field in SIG_FIELDS:
        if not _ok_value(sig.get(field)):
            return False, f"signature missing {field}"
    reviewer = str(sig["reviewer"]).strip().lower()
    if reviewer not in REVIEW_MODELS:
        return False, f"unknown reviewer {sig['reviewer']!r}"
    if not model_fits(reviewer, sig["model"]):
        return False, f"model {sig['model']!r} does not match reviewer {reviewer}"
    if str(sig["verdict"]).strip().upper() != "PASS":
        return False, f"verdict is {sig['verdict']!r}, not PASS"
    sha = str(sig["sha"]).strip().lower()
    if not SHA_RE.match(sha):
        return False, f"signature sha {sig['sha']!r} is not a 40 hex sha"
    if sha != str(expected_sha or "").strip().lower():
        return False, f"signature sha {sha[:12]} does not match head sha {str(expected_sha)[:12]}"
    if not TIME_PT_RE.match(str(sig["time_pt"]).strip()):
        return False, f"signature time {sig['time_pt']!r} is not a Pacific time ending in PT"
    return True, "ok"


def verify_signatures(sigs, expected_sha: str) -> tuple[bool, str]:
    """Both reviews required, DeepSeek 1214 first then Sonnet 5.6, both PASS on the same head SHA."""
    if not isinstance(sigs, (list, tuple)):
        return False, "signatures must be a list in review order"
    if len(sigs) != 2:
        return False, f"need 2 review signatures (deepseek-1214 then sonnet-5.6), got {len(sigs)}"
    names = tuple(str((s or {}).get("reviewer") if isinstance(s, dict) else "").strip().lower()
                  for s in sigs)
    if names != REVIEW_ORDER:
        return False, "signature order must be deepseek-1214 then sonnet-5.6, got %s" % (names,)
    for sig in sigs:
        ok, why = validate_signature(sig, expected_sha)
        if not ok:
            return False, why
    return True, "ok"


def conflict_reason(pr: dict):
    """Reason string when the PR conflicts or its mergeable state is not known clean, else None."""
    pr = pr or {}
    if pr.get("merge_conflict") is True or pr.get("has_conflicts") is True or pr.get("conflict") is True:
        return "PR has a merge conflict"
    m = pr.get("mergeable")
    ms = str(pr.get("mergeable_state") or "").strip().lower()
    m_state = "" if isinstance(m, bool) or m is None else str(m).strip().upper()
    if m is False or m_state in ("CONFLICTING", "DIRTY", "FALSE"):
        return "PR is conflicting (mergeable=%s)" % (m if not isinstance(m, bool) else "false")
    if ms in ("dirty", "conflicting", "has_conflicts"):
        return "PR is conflicting (mergeable_state=%s)" % ms
    if m is True or m_state in ("MERGEABLE", "CLEAN") or ms in ("clean", "unstable", "blocked"):
        return None
    return "mergeable state unknown (refused)"


def merge_gate_reason(pr: dict, sha: str, sigs, checks=None, require_checks: bool = True):
    """None when the unattended gate may merge (no human step), else the refusal reason."""
    pr = pr or {}
    if str(pr.get("state") or "OPEN").upper() != "OPEN":
        return "PR not open"
    if pr.get("isDraft") or pr.get("draft"):
        return "PR is draft"
    if pr.get("merged") or pr.get("mergedAt"):
        return "PR already merged"
    head = str(pr.get("headRefOid") or pr.get("head_sha") or "").strip().lower()
    if not sha or head != str(sha).strip().lower():
        return "head sha mismatch"
    conflict = conflict_reason(pr)
    if conflict:
        return conflict
    ok, why = verify_signatures(sigs, sha)
    if not ok:
        return why
    if require_checks:
        if not checks or not all(
                str((c or {}).get("conclusion") or (c if isinstance(c, str) else "")).upper()
                in ("SUCCESS", "SKIPPED", "NEUTRAL") for c in checks):
            return "checks not green"
    return None


def _review_signature(result: dict, expected_sha: str):
    """Turn a reviewer result into a signature dict, or an error string."""
    if not isinstance(result, dict):
        return None, "reviewer returned no dict"
    reviewer = str(result.get("reviewer") or "").strip().lower()
    sig = {
        "reviewer": reviewer,
        "model": result.get("model"),
        "time_pt": result.get("time_pt"),
        "sha": result.get("reviewed_sha") or result.get("sha"),
        "verdict": str(result.get("verdict") or "").upper(),
    }
    if str(result.get("sha") or "").strip().lower() not in ("", str(expected_sha).strip().lower()):
        return None, f"reviewer {reviewer} answered for a different sha"
    if str(sig["verdict"]) != "PASS":
        return None, f"reviewer {reviewer} verdict {sig['verdict'] or 'missing'}"
    ok, why = validate_signature(sig, expected_sha)
    if not ok:
        return None, why
    return sig, None


class UnattendedGate:
    """Reviews in fixed order, checks signatures, refuses conflicts, merges with no human input."""

    def __init__(self, review_deepseek, review_sonnet, merge, get_pr=None, checks_for=None):
        self.review_deepseek = review_deepseek
        self.review_sonnet = review_sonnet
        self.merge = merge
        self.get_pr = get_pr
        self.checks_for = checks_for
        self.calls = []
        self.human_steps = 0

    def process(self, pr: dict, sha: str, checks=None) -> dict:
        number = (pr or {}).get("number")
        sha = str(sha or "").strip().lower()
        out = {"number": number, "sha": sha, "reviews": [], "merged": False, "blocked": None}
        conflict = conflict_reason(pr)
        if conflict:
            out["blocked"] = conflict
            out["stage"] = "conflict"
            return out
        ds = self.review_deepseek(pr, sha)
        self.calls.append(("deepseek-1214", number, sha))
        out["reviews"].append({"reviewer": "deepseek-1214", "verdict": (ds or {}).get("verdict")})
        ds_sig, err = _review_signature(ds, sha)
        if err:
            out["blocked"] = "deepseek review: " + err
            out["stage"] = "deepseek_review"
            return out
        sn = self.review_sonnet(pr, sha)
        self.calls.append(("sonnet-5.6", number, sha))
        out["reviews"].append({"reviewer": "sonnet-5.6", "verdict": (sn or {}).get("verdict")})
        sn_sig, err = _review_signature(sn, sha)
        if err:
            out["blocked"] = "sonnet review: " + err
            out["stage"] = "sonnet_review"
            return out
        sigs = [ds_sig, sn_sig]
        out["signatures"] = sigs
        if checks is None and self.checks_for is not None:
            try:
                checks = self.checks_for(number, sha)
            except Exception as exc:  # a failed checks fetch blocks, never raises
                out["blocked"] = f"checks fetch failed: {type(exc).__name__}: {exc}"
                out["stage"] = "checks"
                return out
        reason = merge_gate_reason(pr, sha, sigs, checks)
        if reason:
            out["blocked"] = reason
            out["stage"] = "merge_gate"
            return out
        try:
            res = self.merge(number, sha)
        except Exception as exc:
            out["blocked"] = f"merge call failed: {type(exc).__name__}: {exc}"
            out["stage"] = "merge"
            return out
        if isinstance(res, dict):
            merged = bool(res.get("merged"))
            merge_sha = res.get("merge_sha") or res.get("sha")
        else:
            merged = bool(res)
            merge_sha = None
        if self.get_pr is not None:
            after = self.get_pr(number) or {}
            merged = merged and (str(after.get("state") or "").upper() == "MERGED"
                                 or bool(after.get("merged") or after.get("mergedAt")))
        if not merged:
            out["blocked"] = "merge not confirmed by read-back"
            out["stage"] = "merge"
            return out
        out["merged"] = True
        out["merge_sha"] = merge_sha
        out["stage"] = "merged"
        return out


# ----------------------------------------------------------------------------------------
# Dry-run simulation: real dispatcher code, scripted workers, fake reviewers and merge.
# ----------------------------------------------------------------------------------------

def _load_dispatcher():
    path = Path(__file__).resolve().parents[1] / "device-router" / "dispatcher.py"
    spec = importlib.util.spec_from_file_location("unattended_dryrun_dispatcher", str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _mkjob(jid, queued_at):
    return {"id": jid, "title": jid, "difficulty": "hard", "review": False, "notify": False,
            "state": "queued", "attempt": 0, "counted_attempts": 0, "retries": 0, "review_loops": 0,
            "stage": "coding", "queued_at": queued_at, "game": jid, "history": [], "attempts": []}


def _sha(label: str) -> str:
    return hashlib.sha1(label.encode("utf-8")).hexdigest()


def _sig(reviewer, model, sha, verdict="PASS", time_pt="2026-12-27 14:30 PT"):
    return {"reviewer": reviewer, "model": model, "time_pt": time_pt, "sha": sha, "verdict": verdict}


def run_dry_run(n_jobs: int = 9, out: str | None = None) -> dict:
    disp = _load_dispatcher()
    tmp = Path(tempfile.mkdtemp(prefix="unattended_dryrun_"))
    transcript = {"schema": "hermes-unattended-dryrun/1",
                  "generated_at_pt": time.strftime("%Y-%m-%d %H:%M PT", time.localtime()),
                  "host": os.environ.get("COMPUTERNAME") or "unknown",
                  "ram_gate_pct": RAM_GATE_PCT, "ram_reserve_gb": RAM_RESERVE_GB,
                  "review_order": list(REVIEW_ORDER)}
    orig = {}
    try:
        for sub in ("queue", "dropped", "shared", "base"):
            (tmp / sub).mkdir(parents=True, exist_ok=True)
        for name, value in (("BASE", tmp / "base"), ("SHARED", tmp / "shared"),
                            ("QUEUE", tmp / "queue"), ("DROPPED", tmp / "dropped"),
                            ("STATEF", tmp / "base" / "dispatcher-state.json"),
                            ("LOG", tmp / "base" / "dispatcher.log")):
            orig[name] = getattr(disp, name)
            setattr(disp, name, value)
        # Round 1 merge: main now treats local: true as the head NUC 1 (never takes jobs),
        # so the two simulated workers use the ssh alias form like the dispatcher tests do.
        devices = {
            "nuc2": {"ssh": "simworker", "ram_gate_pct": 92, "max_jobs": None},
            "nuc3": {"ssh": "simworker", "ram_gate_pct": 92, "max_jobs": None},
        }
        c = copy.deepcopy(disp.DEFAULT_CFG)
        c["devices"] = devices
        c["primary"] = "nuc2"
        c["balance_devices"] = ["nuc2", "nuc3"]
        c["difficulty_map"] = {"hard": ["nuc2", "nuc3"], "easy": ["nuc2", "nuc3"]}
        c["batch_launch"] = False            # default: one piece at a time
        c["dispatch_wait_s"] = 0.0
        c["dispatch_wait_max_s"] = 0.0
        c["slack"] = dict(c["slack"], enabled=False)
        c["review"] = dict(c["review"], enabled=False)
        orig["cfg"] = disp.cfg
        disp.cfg = lambda: copy.deepcopy(c)
        orig["slack"] = disp.slack
        disp.slack = lambda c_, text, job=None: None

        # Memory model: real readings per worker; each launch uses 4% RAM.
        mem = {
            "nuc2": {"total_gb": 12.0, "ram": 87.0},   # 87% of 12 GB = 1.56 GB free
            "nuc3": {"total_gb": 16.0, "ram": 70.0},   # 70% of 16 GB = 4.8 GB free
        }
        launches = []
        tick_no = [0]

        def fake_report(name, dev):
            s = mem[name]
            ram = s["ram"]
            free = round(s["total_gb"] * (100.0 - ram) / 100.0, 3)
            return {"at": time.time() + 1000.0, "ram": ram, "mem_free_gb": free,
                    "ram_total_gb": s["total_gb"], "worker_alive": True, "jobs": {}, "pending": [],
                    "hostname": name}

        def fake_push(name, dev, key, src):
            jid = key.rsplit("__a", 1)[0]
            mem[name]["ram"] += 4.0
            launches.append({"order": len(launches) + 1, "tick": tick_no[0], "job": jid,
                             "worker": name, "ram_after_launch": mem[name]["ram"],
                             "free_gb_after_launch": round(
                                 mem[name]["total_gb"] * (100.0 - mem[name]["ram"]) / 100.0, 3)})
            return True

        orig["report"] = disp.report
        orig["push_brief"] = disp.push_brief
        disp.report = fake_report
        disp.push_brief = fake_push

        now = time.time()
        jobs = [_mkjob("j%d" % (i + 1), now - 100 + i) for i in range(n_jobs)]
        d = disp.D.__new__(disp.D)
        d.jobs = {j["id"]: j for j in jobs}
        d.last_launch = {}
        d.reports = {}
        d.down_since = {}
        d.last_status_post = 0
        d.review = lambda c_: None

        ticks = []
        max_ticks = 12
        for tick in range(1, max_ticks + 1):
            tick_no[0] = tick
            if tick == 5:
                mem["nuc2"]["ram"] = 80.0             # memory freed at tick 5, room opens
            d.refresh_reports(c)
            before = len(launches)
            d.dispatch_ready(c)
            queued_left = sorted(j["id"] for j in d.jobs.values() if j["state"] == "queued")
            ticks.append({"tick": tick,
                          "readings_before": {n: {"ram": r["ram"], "free_gb": r["mem_free_gb"]}
                                              for n, r in sorted(d.reports.items())},
                          "dispatched": [l["job"] for l in launches[before:]],
                          "readings_after": {n: {"ram": r["ram"], "free_gb": r["mem_free_gb"]}
                                             for n, r in sorted(d.reports.items())},
                          "queued_after": queued_left})
            if not queued_left:
                break

        queued_final = sorted(j["id"] for j in d.jobs.values() if j["state"] == "queued")
        by_worker = {}
        for l in launches:
            by_worker.setdefault(l["worker"], []).append(l["job"])
        transcript["queue"] = {"size": n_jobs, "drained": len(launches),
                               "queued_at_end": len(queued_final)}
        first_tick_queued = len(ticks[0]["queued_after"]) if ticks else 0
        waited_then_launched = any(l["tick"] > (ticks[0]["tick"] if ticks else 1) for l in launches)
        reserve_seen = any(r["ram"] < RAM_GATE_PCT and r["free_gb"] < RAM_RESERVE_GB
                           for t in ticks for r in t["readings_before"].values())
        gate_seen = any(r["ram"] >= RAM_GATE_PCT
                        for t in ticks for r in t["readings_before"].values())
        transcript["dispatch"] = {"one_at_a_time": bool(not c.get("batch_launch")),
                                  "launches": launches, "ticks": ticks,
                                  "workers_receiving_pieces": {k: v for k, v in sorted(by_worker.items())},
                                  "hostnames": sorted(by_worker),
                                  "queued_after_first_tick": first_tick_queued,
                                  "waited_then_launched": waited_then_launched,
                                  "reserve_block_observed": reserve_seen,
                                  "ram_gate_block_observed": gate_seen}
        transcript["dispatch_ok"] = (len(launches) == n_jobs and not queued_final
                                     and len(by_worker) >= 2 and first_tick_queued > 0
                                     and waited_then_launched and reserve_seen and gate_seen)

        # ---- PR review and merge gate simulation ----
        calls = []
        merged_calls = []

        def reviewer_for(name, verdict="PASS", model=None, sig_sha=None, time_pt="2026-12-27 14:30 PT"):
            def _run(pr, sha):
                calls.append({"reviewer": name, "pr": pr.get("number"), "sha": sha})
                return {"reviewer": name, "model": model or REVIEW_MODELS[name],
                        "sha": sha, "reviewed_sha": sig_sha or sha,
                        "time_pt": time_pt, "verdict": verdict}
            return _run

        prs_state = {}

        def fake_merge(number, sha):
            merged_calls.append({"pr": number, "sha": sha})
            prs_state[number] = {"number": number, "state": "MERGED", "merged": True,
                                 "mergedAt": "2026-12-27T22:31:00Z", "headRefOid": sha}
            return {"merged": True, "merge_sha": _sha("merge-%s" % number)}

        def get_pr(number):
            return prs_state.get(number)

        cases = []

        # Case 1: clean PR, both reviews PASS in order, auto merge with zero human steps.
        sha_clean = _sha("pr-101")
        pr_clean = {"number": 101, "state": "OPEN", "isDraft": False, "headRefOid": sha_clean,
                    "mergeable": True, "mergeable_state": "clean"}
        prs_state[101] = dict(pr_clean)
        gate = UnattendedGate(reviewer_for("deepseek-1214"), reviewer_for("sonnet-5.6"),
                              fake_merge, get_pr=get_pr)
        res = gate.process(pr_clean, sha_clean, checks=[{"conclusion": "SUCCESS"}])
        cases.append({"case": "clean_auto_merge", "pr": 101, "sha": sha_clean,
                      "merged": res["merged"], "blocked": res["blocked"],
                      "review_calls": [c for c in calls if c["pr"] == 101],
                      "human_steps": gate.human_steps})

        # Case 2: conflicting PR refused before any review or merge.
        sha_conf = _sha("pr-102")
        pr_conf = {"number": 102, "state": "OPEN", "isDraft": False, "headRefOid": sha_conf,
                   "mergeable": "CONFLICTING", "mergeable_state": "dirty"}
        gate2 = UnattendedGate(reviewer_for("deepseek-1214"), reviewer_for("sonnet-5.6"),
                               fake_merge, get_pr=get_pr)
        res2 = gate2.process(pr_conf, sha_conf, checks=[{"conclusion": "SUCCESS"}])
        cases.append({"case": "conflict_refused", "pr": 102, "sha": sha_conf,
                      "merged": res2["merged"], "blocked": res2["blocked"],
                      "review_calls": [c for c in calls if c["pr"] == 102],
                      "human_steps": gate2.human_steps})

        # Case 3: DeepSeek FAIL blocks; Sonnet is never called.
        sha_ds = _sha("pr-103")
        pr_ds = {"number": 103, "state": "OPEN", "isDraft": False, "headRefOid": sha_ds,
                 "mergeable": True, "mergeable_state": "clean"}
        gate3 = UnattendedGate(reviewer_for("deepseek-1214", verdict="FAIL"),
                               reviewer_for("sonnet-5.6"), fake_merge, get_pr=get_pr)
        res3 = gate3.process(pr_ds, sha_ds, checks=[{"conclusion": "SUCCESS"}])
        cases.append({"case": "deepseek_fail_stops", "pr": 103, "sha": sha_ds,
                      "merged": res3["merged"], "blocked": res3["blocked"],
                      "review_calls": [c for c in calls if c["pr"] == 103],
                      "human_steps": gate3.human_steps})

        # Case 4: Sonnet signature for a different SHA is refused by the signature gate.
        sha_sn = _sha("pr-104")
        pr_sn = {"number": 104, "state": "OPEN", "isDraft": False, "headRefOid": sha_sn,
                 "mergeable": True, "mergeable_state": "clean"}
        gate4 = UnattendedGate(reviewer_for("deepseek-1214"),
                               reviewer_for("sonnet-5.6", sig_sha=_sha("other-sha")),
                               fake_merge, get_pr=get_pr)
        res4 = gate4.process(pr_sn, sha_sn, checks=[{"conclusion": "SUCCESS"}])
        cases.append({"case": "sonnet_wrong_sha_refused", "pr": 104, "sha": sha_sn,
                      "merged": res4["merged"], "blocked": res4["blocked"],
                      "review_calls": [c for c in calls if c["pr"] == 104],
                      "human_steps": gate4.human_steps})

        # Case 5: signature gate refuses a missing signature, a placeholder and wrong order.
        sig_checks = {}
        ok1, why1 = verify_signatures([_sig("deepseek-1214", "deepseek-v4.1-flash-1214", sha_sn)], sha_sn)
        sig_checks["one_signature"] = {"ok": ok1, "reason": why1}
        bad = _sig("sonnet-5.6", "claude-sonnet-5-6", sha_sn)
        bad["sha"] = "TBD"
        ok2, why2 = verify_signatures([_sig("deepseek-1214", "deepseek-v4.1-flash-1214", sha_sn), bad], sha_sn)
        sig_checks["placeholder_sha"] = {"ok": ok2, "reason": why2}
        ok3, why3 = verify_signatures([_sig("sonnet-5.6", "claude-sonnet-5-6", sha_sn),
                                      _sig("deepseek-1214", "deepseek-v4.1-flash-1214", sha_sn)], sha_sn)
        sig_checks["wrong_order"] = {"ok": ok3, "reason": why3}
        ok4, why4 = verify_signatures([_sig("deepseek-1214", "deepseek-v4.1-flash-1214", sha_sn),
                                      _sig("sonnet-5.6", "claude-opus-5-6", sha_sn)], sha_sn)
        sig_checks["wrong_model"] = {"ok": ok4, "reason": why4}
        ok5, why5 = verify_signatures([_sig("deepseek-1214", "deepseek-v4.1-flash-1214", sha_sn, time_pt="2026-12-27 14:30"),
                                      _sig("sonnet-5.6", "claude-sonnet-5-6", sha_sn, time_pt="2026-12-27 14:30")], sha_sn)
        sig_checks["missing_pt"] = {"ok": ok5, "reason": why5}

        transcript["pr_gate"] = {
            "cases": cases,
            "signature_checks": sig_checks,
            "merges": merged_calls,
            "total_review_calls": len(calls),
            "human_steps_total": sum(c["human_steps"] for c in cases),
            "merged_prs": [c["pr"] for c in cases if c["merged"]],
            "refused_prs": [c["pr"] for c in cases if not c["merged"]],
        }
        transcript["pr_gate_ok"] = (
            cases[0]["merged"] is True
            and cases[0]["review_calls"][0]["reviewer"] == "deepseek-1214"
            and cases[0]["review_calls"][1]["reviewer"] == "sonnet-5.6"
            and cases[1]["merged"] is False and "conflict" in (cases[1]["blocked"] or "").lower()
            and cases[2]["merged"] is False and len(cases[2]["review_calls"]) == 1
            and cases[3]["merged"] is False
            and all(not v["ok"] for v in sig_checks.values())
            and transcript["pr_gate"]["human_steps_total"] == 0
        )
        transcript["overall_ok"] = bool(transcript["dispatch_ok"] and transcript["pr_gate_ok"])
        if out:
            Path(out).parent.mkdir(parents=True, exist_ok=True)
            Path(out).write_text(json.dumps(transcript, indent=2), encoding="utf-8")
        return transcript
    finally:
        for k, v in orig.items():
            setattr(disp, k, v)
        shutil.rmtree(tmp, ignore_errors=True)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Unattended pipeline gate and dry-run simulation.")
    ap.add_argument("--dry-run", action="store_true", help="simulate queue drain + reviews + merge")
    ap.add_argument("--jobs", type=int, default=9, help="queued pieces in the dry run")
    ap.add_argument("--out", default=None, help="write the dry-run transcript JSON here")
    args = ap.parse_args(argv)
    if not args.dry_run:
        ap.error("only --dry-run is supported here; the orchestrator drives UnattendedGate live")
    tr = run_dry_run(args.jobs, args.out)
    print(json.dumps({"overall_ok": tr["overall_ok"],
                      "drained": tr["queue"]["drained"],
                      "hostnames": tr["dispatch"]["hostnames"],
                      "workers_receiving_pieces": tr["dispatch"]["workers_receiving_pieces"],
                      "merged_prs": tr["pr_gate"]["merged_prs"],
                      "refused_prs": tr["pr_gate"]["refused_prs"],
                      "human_steps": tr["pr_gate"]["human_steps_total"]}, indent=2))
    return 0 if tr["overall_ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
