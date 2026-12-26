"""Benchmark for the hermes-wake main chat turn path (startup, snapshot, results lookup, nudge poll).
Usage: python bench_turn_path.py <out_json> [collector.exe] [package_dir]
Builds a realistic fixture (large RESULTS file, many job dirs) and times:
  startup_prime   : WakeEngine.prime() with builtin snapshot
  prime_nudges    : WakeEngine.prime_nudges() (inbox listing + RESULTS headings, runs in register)
  register        : plugin register(ctx) wall time (includes prime)
  builtin_snapshot: one full builtin_snapshot(cfg)
  nudge_poll      : one FileNudgeSource.poll()
  latest_results  : one _latest_results(shared jobs dir)
  results_lookup  : results_head + mgr_results on the big RESULTS file
Also writes snapshot digest + poll events to compare before/after.
"""
import json, os, sys, tempfile, time, shutil, hashlib
from pathlib import Path
from statistics import median
from datetime import datetime, timedelta, timezone

PACIFIC = timezone(timedelta(hours=-8))
PKG = None  # set by _setup() from main(); nothing runs at import time
E = None
WN = None


def _setup(pkg_arg=None):
    """Resolve the package dir and import the wake modules only when a run starts."""
    global PKG, E, WN
    PKG = Path(pkg_arg).resolve() if pkg_arg else Path(__file__).resolve().parent
    if str(PKG) not in sys.path:
        sys.path.insert(0, str(PKG))
    import wake_engine as _E
    import wake_note as _WN
    E, WN = _E, _WN
    return PKG

def make_results(path, headings=150):
    parts = ["# RESULTS-FOR-HERMES\n\n"]
    for i in range(headings):
        parts.append(f"## W-20261225-{i:06d}-abc{i%7} job {i} finished\n")
        parts.append("- did: built the thing and ran tests, 7 passed\n" * 12)
        parts.append("- verdict: PASS\n\n")
    path.write_text("".join(parts), encoding="utf-8")

def build_fixture(base: Path):
    (base / "inbox").mkdir(parents=True, exist_ok=True)
    for i in range(40):
        (base / "inbox" / f"handoff-{i}.json").write_text("{}", encoding="utf-8")
    make_results(base / "RESULTS-FOR-HERMES.md")
    note = base / "03-NOTES" / "HERMES-WAKE-NOTE.md"
    note.parent.mkdir(parents=True)
    n = WN.new_note(datetime(2026, 12, 25, 20, 0, tzinfo=PACIFIC))
    WN.add_todo(n, WN.Todo(id="t-001", title="speed pr", priority="P1", boss_set=True, boss_priority_raw="today", status="open", due="2026-12-25"),
                WN.TaskDetail(id="t-001", goal="bench", steps=["run"], done_when="fast", updated=WN.fmt_stamp(datetime(2026, 12, 25, 20, 0, tzinfo=PACIFIC))))
    WN.save_note(note, n, now=datetime(2026, 12, 25, 20, 0, tzinfo=PACIFIC))
    (base / "WATCH-STATE.json").write_text(json.dumps({"prs": [{"number": i, "isDraft": i % 2 == 0} for i in range(1, 10)]}), encoding="utf-8")
    (base / "TO-HERMES.md").write_text("- item\n" * 50, encoding="utf-8")
    (base / "GOALS.md").write_text("- goal\n" * 40, encoding="utf-8")
    (base / "device-router-status.json").write_text(json.dumps({"running": True, "queued": 2, "waiting_long": 0, "devices": {"nuc1": "on", "nuc2": "82% RAM", "nuc3": "offline"}}), encoding="utf-8")
    (base / "heartbeat.json").write_text(json.dumps({"at": "2026-12-26 02:00 PT"}), encoding="utf-8")
    (base / "jobs.json").write_text(json.dumps({"jobs": [{"id": f"c{i}", "name": f"job{i}", "schedule": "*/15", "enabled": True, "delivered": "local"} for i in range(20)]}), encoding="utf-8")
    (base / "JOBS.md").write_text("| id | status |\n|---|---|\n" + "| J-1 | overdue |\n" * 30, encoding="utf-8")
    (base / "FLEET.md").write_text("Updated: 2026-12-26 02:00 PT\n" + "- row\n" * 60, encoding="utf-8")
    (base / "claude-limit.txt").write_text("Claude 5h used 8.8%\n", encoding="utf-8")
    (base / "opencode.txt").write_text("opencode 5h remaining 70%\n", encoding="utf-8")
    # synthetic results dir: 1000 job dirs, 850 with result.md (sizes vary 5 to 25 KB)
    rdir = base / "jobs"
    rdir.mkdir()
    for i in range(1000):
        d = rdir / f"20261225-{i:06d}-job-{i}"
        d.mkdir()
        if i % 7 != 0:
            body = ("- did: work line\n" * (40 + (i % 30) * 20)) + "Verdict: PASS\nSelf-score: 9/10\n"
            (d / "result.md").write_text(body, encoding="utf-8")
    cfg = {
        "interval_seconds": 300, "nudge_poll_seconds": 2.0, "quiet_start_hour": 22, "quiet_end_hour": 7,
        "note_tz_offset": -8, "max_note_chars": 6000, "max_results_chars": 3000,
        "wake_note": str(note), "results": str(base / "RESULTS-FOR-HERMES.md"), "inbox_dir": str(base / "inbox"),
        "watcher_state": str(base / "WATCH-STATE.json"), "to_hermes": str(base / "TO-HERMES.md"),
        "goals": str(base / "GOALS.md"), "device_status": str(base / "device-router-status.json"),
        "router_heartbeat": str(base / "heartbeat.json"), "cron_jobs": str(base / "jobs.json"),
        "jobs_md": str(base / "JOBS.md"), "fleet_md": str(base / "FLEET.md"), "results_dir": str(rdir),
        "limits_claude": str(base / "claude-limit.txt"), "limits_opencode": str(base / "opencode.txt"),
        "collector_bin": "", "collector_config": "", "collector_timeout_s": 15,
    }
    return cfg

def timeit(fn, n):
    ts = []
    for _ in range(n):
        t0 = time.perf_counter(); fn(); ts.append((time.perf_counter() - t0) * 1000.0)
    return {"median_ms": round(median(ts), 2), "min_ms": round(min(ts), 2), "max_ms": round(max(ts), 2), "n": n}

def main():
    out = sys.argv[1]
    _setup(sys.argv[3] if len(sys.argv) > 3 else None)
    arg2 = sys.argv[2].strip() if len(sys.argv) > 2 and sys.argv[2] else ""
    collector = Path(arg2) if arg2 and arg2 != "-" else None
    tmp = Path(tempfile.mkdtemp(prefix="wake-bench-"))
    try:
        base = tmp / "fix"; cfg = build_fixture(base)
        shared = Path("C:/AI/shared/jobs")
        res = {"fixture": {"results_bytes": (base / "RESULTS-FOR-HERMES.md").stat().st_size,
                           "job_dirs": sum(1 for p in (base / "jobs").iterdir() if p.is_dir()),
                           "shared_dirs": sum(1 for p in shared.iterdir() if p.is_dir()) if shared.exists() else 0}}
        res["builtin_snapshot"] = timeit(lambda: E.builtin_snapshot(cfg), 15)
        res["results_lookup"] = timeit(lambda: (E._results_head(cfg["results"]), E._mgr_results(cfg["results"])), 15)
        res["latest_results_fixture"] = timeit(lambda: E._latest_results(cfg["results_dir"]), 10)
        if shared.exists():
            res["latest_results_shared"] = timeit(lambda: E._latest_results(str(shared)), 5)
        ns = E.FileNudgeSource(cfg["inbox_dir"], cfg["results"]); ns.prime()
        res["nudge_poll"] = timeit(lambda: ns.poll(), 60)
        # startup prime (builtin snapshot, no collector)
        sink = lambda p, m: True
        def do_prime():
            st = base / "state.json"
            if st.exists(): st.unlink()
            e = E.WakeEngine(sink, cfg=cfg, note_module=WN, state_path=str(st))
            e.prime()
        res["startup_prime"] = timeit(do_prime, 7)

        def do_prime_nudges():
            e = E.WakeEngine(sink, cfg=cfg, note_module=WN, state_path=None)
            e.prime_nudges()
        res["prime_nudges"] = timeit(do_prime_nudges, 15)
        # full plugin register (includes prime + hooks + thread start)
        import importlib.util
        spec = importlib.util.spec_from_file_location("hermes_wake_bench", PKG / "__init__.py")
        W = importlib.util.module_from_spec(spec); spec.loader.exec_module(W)
        class Ctx:
            def __init__(self, use_cfg=None):
                self.config = {"session_key": ""}; self.hooks = {}; self.unload = []; self.inj = []
                self.state = type("S", (), {"data_dir": str(base / "plugstate")})()
                self._cfg = use_cfg if use_cfg is not None else cfg
            def get_config(self, k, d=None): return self._cfg.get(k, d)
            def register_hook(self, n, cb): self.hooks.setdefault(n, []).append(cb)
            def on_unload(self, cb): self.unload.append(cb)
            def inject_message(self, t, **kw): self.inj.append((t, kw)); return True
        def reg_times(use_cfg):
            ready_l, base_l = [], []
            for _ in range(5):
                shutil.rmtree(base / "plugstate", ignore_errors=True)
                c = Ctx(use_cfg); t0 = time.perf_counter(); r = W.register(c)
                ready = (time.perf_counter() - t0) * 1000.0
                deadline = time.time() + 20
                while not r["engine"].baseline_done and time.time() < deadline:
                    time.sleep(0.005)
                base_ms = (time.perf_counter() - t0) * 1000.0
                r["stop"].set(); r["thread"].join(timeout=5)
                ready_l.append(ready); base_l.append(base_ms)
            return {"ready_ms_median": round(median(ready_l), 2), "baseline_ready_ms_median": round(median(base_l), 2),
                    "baseline_ready_ms_max": round(max(base_l), 2), "n": len(ready_l)}
        res["register_builtin"] = reg_times(cfg)
        if collector is not None and collector.is_file():
            res["register_with_collector"] = reg_times(dict(cfg, collector_bin=str(collector)))
        if collector is not None and collector.is_file():
            ccfg = dict(cfg, collector_bin=str(collector))
            res["collector_snapshot"] = timeit(lambda: E.collector_snapshot(ccfg), 7)
        # correctness digests
        snap = E.builtin_snapshot(cfg)
        snap.pop("sources", None)
        snap["nudges"]["inbox_dir"] = "<inbox>"  # temp path differs per run
        res["snapshot_digest"] = hashlib.sha256(json.dumps(E.normalize(snap), sort_keys=True).encode()).hexdigest()[:16]
        res["snapshot_keys"] = sorted(snap.keys())
        ns2 = E.FileNudgeSource(cfg["inbox_dir"], cfg["results"]); ns2.prime()
        res["poll_events_empty"] = ns2.poll()
        with open(cfg["results"], "a", encoding="utf-8") as f: f.write("## W-NEW finished\n")
        res["poll_events_after"] = ns2.poll()
        Path(out).write_text(json.dumps(res, indent=2), encoding="utf-8")
        print(json.dumps(res, indent=2))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

if __name__ == "__main__":
    main()
