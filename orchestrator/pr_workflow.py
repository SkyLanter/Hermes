"""PR #20 live host entry: one hyper_tick (wake + PR workflow) per orchestrator pass.

Called from orchestrator.py core_section and both proactive critical sections. Real adapters:
- wake snapshot: RESULTS-FOR-HERMES.md head hash and every plan state (state in od/hyper-wake.json);
  reported changes go to the log and to the chat report queue od/reports.
- PR workflow over od/prs.json through the gh CLI: a merge needs review PASS at the head sha,
  Boss OK from od/boss-ok.json bound to that sha (prs.json boss_ok values are always discarded),
  base main, a file list without SOUL.md and all checks green (all pages, case-insensitive).
- blocked-plan relaunch uses hyper_proactive.plan_relaunches on the real plan files.
Never raises.
"""
import hashlib
import json
import os
import subprocess
import time
from pathlib import Path

import hyper_active
import hyper_proactive
import workflow_auto


def _read(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return default


def _write(path: Path, text: str):
    tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    os.replace(tmp, path)


class GhOps:
    """Real gh CLI adapters for workflow_auto. Repo from od/workflow.json, default SkyLanter/Hermes."""

    def __init__(self, od: Path, log, run=None):
        cfg = _read(Path(od) / "workflow.json", {}) or {}
        self.repo = str(cfg.get("repo") or "SkyLanter/Hermes") if isinstance(cfg, dict) else "SkyLanter/Hermes"
        self.od, self.log = Path(od), log
        self._run = run or subprocess.run

    def _gh(self, *args, timeout=60):
        argv = ["gh", *args]
        if args and args[0] != "api":
            argv += ["--repo", self.repo]
        r = self._run(argv, capture_output=True, text=True, timeout=timeout, encoding="utf-8",
                      errors="replace", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if r.returncode != 0:
            raise RuntimeError((r.stderr or r.stdout or "gh failed").strip()[:200])
        return r.stdout

    def review(self, number, sha):
        box = self.od / "pr-reviews"
        box.mkdir(parents=True, exist_ok=True)
        item = box / f"{number}-{str(sha)[:12]}.json"
        if not item.exists():
            _write(item, json.dumps({"pr": number, "sha": sha, "repo": self.repo, "at": time.time()}))
        return {"queued": str(item)}

    def merge(self, number, sha):
        self._gh("pr", "merge", str(number), "--squash", "--match-head-commit", str(sha))

    def get_pr(self, number):
        d = json.loads(self._gh("pr", "view", str(number), "--json",
                                "state,mergedAt,headRefOid,baseRefName,files,body") or "{}")
        if isinstance(d.get("files"), list):
            d["files"] = [f.get("path") if isinstance(f, dict) else f for f in d["files"]]
        return d

    def checks(self, number, sha):
        pages = json.loads(self._gh("api", f"repos/{self.repo}/commits/{sha}/check-runs?per_page=100",
                                    "--paginate", "--slurp") or "[]")
        runs = [c for page in (pages if isinstance(pages, list) else [pages])
                for c in (page.get("check_runs") or [])]
        return [{"conclusion": str(c.get("conclusion") or "").upper()} for c in runs]

    def get_plan(self, work_id):
        return _read(self.od / "plans" / f"{work_id}.json", {}) or {}

    def relaunch(self, work_id, plan):
        path = self.od / "plans" / f"{work_id}.json"
        cur = _read(path, {}) or plan
        note = str(cur.get("note") or "")
        states = {b["stem"]: "failed" for b in cur.get("briefs") or [] if b.get("stem") and b["stem"] in note}
        if not states:
            raise RuntimeError("no failed piece named in plan")
        hyper_proactive.plan_relaunches(cur, states, log=self.log)
        cur["state"] = "running"
        _write(path, json.dumps(cur))


def pr_workflow_step(root: Path, log, cache=None, ops=None):
    """One hyper_tick per planner pass (see module docstring). Returns the tick result or None."""
    od = root / "orchestrator"
    try:
        plans, snap = [], {"summary": ""}
        summary = od / "RESULTS-FOR-HERMES.md"
        if summary.exists():
            snap["summary"] = hashlib.sha256(summary.read_bytes()[:2000]).hexdigest()[:16]
        for p in sorted((od / "plans").glob("*.json")):
            pl = _read(p, {}) or {}
            if isinstance(pl, dict):
                plans.append(pl)
                snap["plan." + p.stem] = pl.get("state")
        wake_st = _read(od / "hyper-wake.json", {}) or {}
        wf_st = _read(od / "workflow-state.json", {}) or {}
        prs_raw = _read(od / "prs.json", [])
        if isinstance(prs_raw, dict):
            prs_raw = prs_raw.get("items") or []
        prs = [pr for pr in prs_raw if isinstance(pr, dict)] if isinstance(prs_raw, list) else []
        boss = _read(od / "boss-ok.json", {}) or {}
        boss = boss if isinstance(boss, dict) else {}
        ops = ops or GhOps(od, log)
        sigs = {}
        for pr in prs:
            pr.pop("boss_ok", None)
            pr.pop("boss_ok_sha", None)
            n = str(pr.get("number"))
            if n in boss:
                pr["boss_ok"], pr["boss_ok_sha"] = True, boss[n]
            if pr.get("number") in workflow_auto.PRIORITY_PRS:
                try:
                    live = ops.get_pr(pr["number"]) or {}
                except Exception:
                    live = {}
                for k in ("state", "headRefOid", "baseRefName", "files", "body"):
                    if live.get(k) is not None:
                        pr[k] = live[k]
            sig = workflow_auto.parse_signature(pr.get("body") or "")
            if sig:
                sigs[n] = sig

        def report(msg):
            log(msg)
            try:
                box = od / "reports"
                box.mkdir(parents=True, exist_ok=True)
                it = box / (hashlib.sha256(str(msg).encode("utf-8")).hexdigest()[:32] + ".json")
                if not it.exists():
                    _write(it, json.dumps({"work_id": "hyper-wake", "state": "hyper_wake",
                                           "kind": "hyper_wake", "label": msg, "occurrence": 0,
                                           "finished_at": time.strftime("%Y-%m-%dT%H:%M:%S")}))
            except Exception:
                pass

        res = hyper_active.hyper_tick(snap, wake_st, time.time(), [], [], lambda w: 0, lambda host, item: None,
                                      [], {}, None, report=report, prs=prs, plans=plans, sigs=sigs,
                                      wf_ops=ops, checks_for=ops.checks, wf_state=wf_st)
        for name, obj in (("hyper-wake.json", wake_st), ("workflow-state.json", wf_st)):
            path = od / name
            text = json.dumps(obj)
            if not path.exists() or path.read_text(encoding="utf-8") != text:
                _write(path, text)
        wf = res.get("workflow") if isinstance(res.get("workflow"), dict) else {}
        if res.get("wake") or res.get("workflow_error") or any(wf.values()):
            log(f"HYPER TICK wake={res.get('wake')} workflow={wf}")
        return res
    except Exception as e:
        log(f"HYPER STEP failed: {type(e).__name__}: {e}")
        return None
