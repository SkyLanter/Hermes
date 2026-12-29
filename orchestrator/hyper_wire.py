"""Wire hyper_active into the live orchestrator host loop (PR #20 review fix).

orchestrator.advance() calls host_tick() at the end of every pass, so the real host files
drive one hyper-active tick:
- wake: snapshot built from the live plans, PR snapshot and queue dir; every real change is
  logged at once as "HYPER CHANGE <key>" (state kept in orchestrator/hyper-state.json).
- dispatch: the live dispatch path (hyper_proactive.dispatch_ready) writes briefs through
  hyper_active.dispatch_open.
- routing: providers from orchestrator/providers.json (name, flag, latency_ms, limited), fastest
  healthy first, 429 failover and cooldown. ask_manager() calls the manager LLM through
  hyper_wire.manager_route() -> hyper_active.route_call, using the provider flag for each call.
- workflow: workflow_auto.run_tick with real adapters: review drops a review brief in the
  live queue (device-router launches it), merge and checks use the gh CLI pinned to the repo,
  relaunch flips a blocked plan back to running on disk, get_plan reads the plan file back.
  A merge needs a review PASS at the head sha and Boss OK from od/boss-ok.json bound to that
  sha; any boss_ok values in prs.json are always discarded.
"""
import json
import os
import shutil
import subprocess
import time
from pathlib import Path

REPO = "SkyLanter/Hermes"
REVIEW_ACTIVE_MAX_S = 6 * 3600  # a review job with no status update for 6h is stale, not active


class RateLimited(Exception):
    """A provider answered 429 / usage limit; route_call parks it and tries the next provider."""
    status_code = 429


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

    def __init__(self, od, queue, plan_files, log=lambda m: None, timeout=45, results_root=None):
        self.od, self.queue, self.plan_files = Path(od), Path(queue), plan_files
        self.log, self.timeout = log, timeout
        self.results_root = Path(results_root) if results_root else None

    def _gh(self, *args):
        exe = shutil.which("gh")
        if not exe:
            raise RuntimeError("gh CLI not found")
        # pin the repo so the call never depends on the working directory
        cmd = [exe, *args[:2], "--repo", REPO, *args[2:]] if len(args) >= 2 and args[0] == "pr" else [exe, *args]
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=self.timeout)
        if p.returncode != 0:
            raise RuntimeError((p.stderr or p.stdout or "gh failed").strip()[:300])
        return p.stdout

    def _review_dir(self, number, sha):
        if not self.results_root or not self.results_root.is_dir():
            return None
        stem = f"pr-review-{number}-{str(sha)[:8]}"
        hits = sorted((d for d in self.results_root.iterdir()
                       if d.is_dir() and d.name.endswith("-" + stem)), key=lambda d: d.name)
        return hits[-1] if hits else None

    def _review_queued(self, number, sha):
        return (self.queue / f"pr-review-{number}-{str(sha)[:8]}.md").exists()

    def review_done(self, number, sha):
        sigs = _read_json(self.od / "review-signatures.json", {}) or {}
        try:
            import workflow_auto as wf
            # The review is done only when BOTH required reviewers (DeepSeek 1214 and
            # Sonnet 5.6) have valid PASS signatures on this exact head sha.
            if wf.review_passed(sigs.get(str(number)) or {}, sha):
                return True
        except Exception:
            pass
        d = self._review_dir(number, sha)
        return bool(d is not None and (d / "done.json").exists())

    def review_active(self, number, sha):
        if self._review_queued(number, sha):
            return True  # brief still waiting in the device-router queue
        d = self._review_dir(number, sha)
        if d is None or (d / "done.json").exists():
            return False
        status_path = d / "status.json"
        status = _read_json(status_path, {}) or {}
        state = str(status.get("state") or "").lower()
        if state not in ("", "queued", "running", "pending"):
            return False
        try:
            age = time.time() - status_path.stat().st_mtime
        except OSError:
            return False
        return age < REVIEW_ACTIVE_MAX_S  # a dead job is not active forever

    def review(self, number, sha):
        f = self.queue / f"pr-review-{number}-{str(sha)[:8]}.md"
        if not f.exists():
            self.queue.mkdir(parents=True, exist_ok=True)
            f.write_text(
                f"title: PR #{number} review gate\ndifficulty: hard\nreview: yes\n\n"
                f"Run the DeepSeek 1214 review then the Sonnet 5.6 review through the Claude Code CLI "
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

    def mergeable_for(self, number, sha=None):
        """Live conflict state right before merge, so a conflicting PR is never merged."""
        try:
            out = self._gh("pr", "view", str(number), "--json", "mergeable,mergeStateStatus")
            data = json.loads(out)
            if not isinstance(data, dict):
                return None
            return {"mergeable": data.get("mergeable"), "mergeStateStatus": data.get("mergeStateStatus")}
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


def manager_providers(root, cmd):
    """Providers for the manager call: orchestrator/providers.json, else the command's own --provider."""
    rows = _read_json(Path(root) / "orchestrator" / "providers.json", None)
    good = [r for r in (rows if isinstance(rows, list) else [])
            if isinstance(r, dict) and r.get("name") and r.get("flag")]
    if good:
        return good
    flag = ""
    for i, c in enumerate(cmd or []):
        if c == "--provider" and i + 1 < len(cmd):
            flag = cmd[i + 1]
    return [{"name": flag or "default", "flag": flag, "latency_ms": 0}]


def apply_boss_ok(prs, boss):
    """Set boss_ok/boss_ok_sha on PR entries from od/boss-ok.json only.

    Any boss_ok values already in prs.json are discarded, so a PR snapshot cannot
    approve itself. The approval names the exact head sha Boss approved.
    """
    boss = boss if isinstance(boss, dict) else {}
    for pr in prs:
        if not isinstance(pr, dict):
            continue
        pr.pop("boss_ok", None)
        pr.pop("boss_ok_sha", None)
        sha = boss.get(str(pr.get("number")))
        if sha:
            pr["boss_ok"] = True
            pr["boss_ok_sha"] = str(sha)
    return prs


def _save_section(path, key, value):
    """Update only one section of the shared state file so another writer's sections are kept."""
    st = _read_json(path, {})
    if not isinstance(st, dict):
        st = {}
    st[key] = value
    _write_json(path, st)


def manager_route(root, cmd, run, now=None):
    """Call the manager LLM through hyper_active.route_call: fastest healthy first, 429 failover.

    run(cmd_list) performs the call and raises RateLimited on a 429/usage limit. Returns
    (provider_name, result), or (None, None) when every provider is limited or cooling down.
    """
    import hyper_active as HA
    sp = Path(root) / "orchestrator" / "hyper-state.json"
    st = _read_json(sp, {}) or {}
    route_st = st.setdefault("route", {}) if isinstance(st, dict) else {}
    provs = manager_providers(root, cmd)
    flags = {str(p["name"]): str(p.get("flag") or "") for p in provs}

    def call(name):
        c2 = list(cmd or [])
        flag = flags.get(name, "")
        if flag:
            for i, x in enumerate(c2):
                if x == "--provider" and i + 1 < len(c2):
                    c2[i + 1] = flag
        return run(c2)

    try:
        return HA.route_call(provs, route_st, time.time() if now is None else now, call)
    finally:
        try:
            _save_section(sp, "route", route_st)  # keep any 429 cooldown even when a later call raises
        except Exception:
            pass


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
        apply_boss_ok(prs, _read_json(od / "boss-ok.json", {}) or {})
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
        ops = HostOps(od, qdir, plan_files, log, results_root=results_root)
        res = HA.hyper_tick(
            snap, st.setdefault("wake", {}), now, [], [], lambda _w: 0, lambda _h, _i: None,
            provs, st.setdefault("route", {}), call, prs=prs, plans=plans, sigs=sigs,
            wf_ops=ops, checks_for=ops.checks_for, wf_state=st.setdefault("workflow", {}),
            report=lambda m: log("HYPER " + str(m)))
        try:
            fresh = _read_json(state_path, {})
            if not isinstance(fresh, dict):
                fresh = {}
            for key in ("wake", "route", "workflow"):
                if key in st:
                    fresh[key] = st[key]
            _write_json(state_path, fresh)
        except Exception:
            pass
        return res
    except Exception as exc:
        try:
            log(f"HYPER tick error {type(exc).__name__}")
        except Exception:
            pass
        return None
