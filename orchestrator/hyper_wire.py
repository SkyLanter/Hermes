"""Wire hyper_active into the live orchestrator host loop (PR #20 review fix).

orchestrator.advance() calls host_tick() at the end of every pass, so the real host files
drive one hyper-active tick:
- wake: snapshot built from the live plans, PR snapshot and queue dir; every real change is
  logged at once as "HYPER CHANGE <key>" (state kept in orchestrator/hyper-state.json).
- dispatch: the live dispatch path (hyper_proactive.dispatch_ready) writes briefs through
  hyper_active.dispatch_open.
- routing: providers from orchestrator/providers.json (name, latency_ms, limited), fastest
  healthy first, 429 failover and cooldown; `call` is the host provider caller when one is given.
- workflow: workflow_auto.run_tick with real adapters: review drops a review brief in the
  live queue (device-router launches it), merge and checks use the gh CLI, relaunch flips a
  blocked plan back to running on disk, get_plan reads the plan file back.
"""
import json
import os
import shutil
import subprocess
import time
from pathlib import Path


def _read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except Exception:
        return default


def _write_json(path, obj):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(str(p) + ".tmp")
    tmp.write_text(json.dumps(obj, sort_keys=True, indent=1), encoding="utf-8")
    os.replace(tmp, p)


class HostOps:
    """Real adapters for workflow_auto: gh CLI for PRs, plan files for relaunch."""

    def __init__(self, od, queue, plan_files, log=lambda m: None, timeout=45):
        self.od, self.queue, self.plan_files = Path(od), Path(queue), plan_files
        self.log, self.timeout = log, timeout

    def _gh(self, *args):
        exe = shutil.which("gh")
        if not exe:
            raise RuntimeError("gh CLI not found")
        p = subprocess.run([exe, *args], capture_output=True, text=True, timeout=self.timeout)
        if p.returncode != 0:
            raise RuntimeError((p.stderr or p.stdout or "gh failed").strip()[:300])
        return p.stdout

    def review(self, number, sha):
        f = self.queue / f"pr-review-{number}-{str(sha)[:8]}.md"
        if not f.exists():
            self.queue.mkdir(parents=True, exist_ok=True)
            f.write_text(
                f"title: PR #{number} review gate\ndifficulty: hard\nreview: yes\n\n"
                f"Run the DeepSeek 1214 review then the Opus 5.6 review through the Claude Code CLI "
                f"on the full PR #{number} diff at commit {sha}, fix blockers on the branch, re-run "
                f"tests and re-review. Write result.md and done.json.\n", encoding="utf-8")
        self.log(f"HYPER REVIEW requested PR #{number} {str(sha)[:8]}")

    def checks_for(self, number, sha=None):
        try:
            out = self._gh("pr", "view", str(number), "--json", "statusCheckRollup")
            rows = json.loads(out).get("statusCheckRollup") or []
            return [{"conclusion": str(r.get("conclusion") or r.get("state") or "")}
                    for r in rows if isinstance(r, dict)]
        except Exception:
            return None

    def merge(self, number, sha):
        self._gh("pr", "merge", str(number), "--squash", "--match-head-commit", str(sha))
        self.log(f"HYPER MERGED PR #{number} {str(sha)[:8]}")

    def get_pr(self, number):
        out = self._gh("pr", "view", str(number), "--json", "state,mergedAt")
        d = json.loads(out)
        merged = bool(d.get("mergedAt")) or str(d.get("state") or "").upper() == "MERGED"
        return {"state": "MERGED" if merged else d.get("state"), "merged": merged}

    def relaunch(self, work_id, plan):
        path = self.plan_files.get(str(work_id))
        if path is None:
            raise RuntimeError(f"no plan file for {work_id}")
        fresh = _read_json(path, None)
        if not isinstance(fresh, dict):
            raise RuntimeError("plan file unreadable")
        fresh["state"] = "running"
        fresh["note"] = ""
        _write_json(path, fresh)
        self.log(f"HYPER RELAUNCH {work_id}")

    def get_plan(self, work_id):
        path = self.plan_files.get(str(work_id))
        return _read_json(path, {}) if path else {}


def host_tick(root, queue, results_root=None, log=lambda m: None, now=None, call=None):
    """One hyper-active tick from the live orchestrator files; never raises."""
    try:
        import hyper_active as HA
    except Exception:
        return None
    try:
        now = time.time() if now is None else float(now)
        od = Path(root) / "orchestrator"
        state_path = od / "hyper-state.json"
        st = _read_json(state_path, {})
        if not isinstance(st, dict):
            st = {}
        plans, plan_files = [], {}
        for p in sorted((od / "plans").glob("*.json")):
            pl = _read_json(p, None)
            if not isinstance(pl, dict):
                continue
            wid = str(pl.get("work_id") or pl.get("id") or "")
            if not wid:
                continue
            plans.append(pl)
            plan_files[wid] = p
        prs = _read_json(od / "prs.json", []) or []
        if isinstance(prs, dict):
            prs = prs.get("items") or []
        prs = [pr for pr in prs if isinstance(pr, dict)]
        sigs = _read_json(od / "review-signatures.json", {}) or {}
        provs = _read_json(od / "providers.json", []) or []
        qdir = Path(queue)
        qfiles = sorted(x.name for x in qdir.glob("*.md")) if qdir.is_dir() else []
        snap = {
            "plans": {str(pl.get("work_id") or pl.get("id")): {"state": pl.get("state"), "note": pl.get("note") or ""}
                      for pl in plans},
            "queue": qfiles,
            "prs": {str(pr.get("number")): {"state": pr.get("state"), "draft": bool(pr.get("isDraft")),
                                           "head": pr.get("headRefOid")} for pr in prs},
        }
        ops = HostOps(od, qdir, plan_files, log)
        res = HA.hyper_tick(
            snap, st.setdefault("wake", {}), now, [], [], lambda _w: 0, lambda _h, _i: None,
            provs, st.setdefault("route", {}), call, prs=prs, plans=plans, sigs=sigs,
            wf_ops=ops, checks_for=ops.checks_for, wf_state=st.setdefault("workflow", {}),
            report=lambda m: log("HYPER " + str(m)))
        _write_json(state_path, st)
        return res
    except Exception as exc:
        try:
            log(f"HYPER tick error {type(exc).__name__}")
        except Exception:
            pass
        return None
