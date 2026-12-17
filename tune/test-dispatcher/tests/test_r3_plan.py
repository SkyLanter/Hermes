#!/usr/bin/env python
"""R3-PLAN tests: round-3 review defects A1/A2/C1/C2/C3, their notes, and owner items X1-X4 in the merge plan.

Text checks on the real docs, plus behaviour checks: the python helper scripts embedded in the plan are extracted from
their here-strings and run on temp files. No live paths, no network, no PowerShell. (PowerShell itself is only checked
as text here.)

Run:
  C:\\Users\\skyla\\AppData\\Local\\Programs\\Python\\Python314\\python.exe C:\\AI\\shared\\hermes-tuning\\repo\\tune\\test-dispatcher\\tests\\test_r3_plan.py
"""
import ast
import json
import os
import re
import subprocess
import sys
import tempfile
import traceback
import warnings
from pathlib import Path

HERE = Path(__file__).resolve().parent
DISP_DIR = HERE.parent
PLIVE = DISP_DIR.parent / "proposed-live"
TEXT = (PLIVE / "dispatcher-merge-plan.md").read_text(encoding="utf-8")
ROUTING = (PLIVE / "03-c1-routing-config.md").read_text(encoding="utf-8")


def sec(start, end):
    i = TEXT.index(start)
    return TEXT[i:TEXT.index(end, i)]


S2 = sec("## 2. Merge sequence", "## 3. Quiesce")
S3 = sec("## 3. Quiesce", "## 4. Authoritative")
S4 = sec("## 4. Authoritative", "## 5. Dispatcher install")
S5 = sec("## 5. Dispatcher install", "## 6. Live config")
S6 = sec("## 6. Live config", "## 7. Start order")
S7 = sec("## 7. Start order", "## 8. Controlled smoke")
S8 = sec("## 8. Controlled smoke", "## 9. Exact rollback")
S9 = sec("## 9. Exact rollback", "## 10. Live state")
S12 = sec("## 12. Authoritative worker", "## 13. Integrated")
S13 = sec("## 13. Integrated", "## 14. R1-U")
S15 = sec("## 15. Open items", "## 16. Source hashes")
BLOCKS = re.findall(r"```powershell\n(.*?)```", TEXT, re.S)


def script(var):
    """python source of the here-string assigned to $var in the plan"""
    m = re.findall(r"\$" + var + r" = @'\n(.*?)\n'@", TEXT, re.S)
    assert len(m) == 1, (var, len(m))
    return m[0] + "\n"


def in_order(text, *tokens):
    pos = [text.index(x) for x in tokens]
    assert pos == sorted(pos), list(zip(tokens, pos))


def run_py(path, *args):
    p = subprocess.run([sys.executable, str(path)] + [str(a) for a in args], capture_output=True, text=True, timeout=60)
    return p.returncode, p.stdout + p.stderr


def jdump(p, data):
    p.write_text(json.dumps(data), encoding="utf-8")


def jload(p):
    return json.loads(p.read_text(encoding="utf-8"))


JOBS = {
    "new": {"id": "new", "state": "queued", "queued_at": 1},
    "infra": {"id": "infra", "state": "queued", "retries": 1, "queued_at": 1},
    "fix": {"id": "fix", "state": "queued", "review_loop_pending": True, "review_loops": 1, "queued_at": 1},
    "rev": {"id": "rev", "state": "needs-review", "queued_at": 1},
    "ok": {"id": "ok", "state": "ready-for-qa", "queued_at": 1},
}


# ---------------------------------------------------------------- A1
def test_a1_preexisting_queued_jobs_block_the_unpause_until_held():
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        tool, state = td / "state-hold.py", td / "state.json"
        tool.write_text(script("stateHoldPy"), encoding="ascii")
        jdump(state, {"jobs": JOBS})
        original = jload(state)
        rc, out = run_py(tool, state, td, "--check")
        assert rc == 1 and "REFUSE-UNPAUSE" in out, out
        rc, out = run_py(tool, state, td, "--hold")
        assert rc == 0 and "HELD 4" in out, out
        assert {k: j["state"] for k, j in jload(state)["jobs"].items()} == {
            "new": "held-smoke", "infra": "held-smoke", "fix": "held-smoke", "rev": "held-smoke", "ok": "ready-for-qa"}
        assert run_py(tool, state, td, "--check")[0] == 0
        assert run_py(tool, state, td, "--hold")[0] == 3          # never overwrites the saved originals
        # a held job that woke up, or a running job, refuses again
        s = jload(state)
        for change in ({"new": "cancelled"}, {"ok": "running"}):
            bad = json.loads(json.dumps(s))
            for k, v in change.items():
                bad["jobs"][k]["state"] = v
            jdump(state, bad)
            assert run_py(tool, state, td, "--check")[0] == 1, change
        jdump(state, s)
        rc, out = run_py(tool, state, td, "--release")
        assert rc == 0 and jload(state) == original, out


def test_a1_dispatcher_never_launches_or_reviews_held_jobs():
    old = os.getcwd()
    with tempfile.TemporaryDirectory() as td:
        os.chdir(td)      # on Linux the module creates its Windows-named folders in the current folder
        sys.path.insert(0, str(DISP_DIR))
        saved = {}
        try:
            import dispatcher as d
            saved = {n: getattr(d, n) for n in ("gate_job", "SHARED", "LOG")}
            d.SHARED, d.LOG = Path(td) / "jobs", Path(td) / "dispatcher.log"
            d.gate_job = lambda folder, cfg, job_id=None: seen.append(job_id) or {"pass": True, "self_score": 9, "self_loops": 5}
            cfg = dict(d.DEFAULT_CFG, provider_health_enabled=False)
            for held, want_launch, want_review in ((True, [], []), (False, ["q"], ["r"])):
                seen, launched = [], []
                router = object.__new__(d.D)
                router.last_launch, router.gate_since = {}, 0
                router.reports = {"nuc": {"worker_alive": True, "ram": 10, "jobs": {}}}
                router.jobs = {k: {"id": k, "title": k, "difficulty": "easy", "queued_at": 1, "history": [], "attempts": [],
                                   "state": "held-smoke" if held else st} for k, st in (("q", "queued"), ("r", "needs-review"))}
                router.launch = lambda c, j, name, route_res=None: launched.append(j["id"]) or True
                router.enforce_attempt_cap(cfg)
                router.schedule(cfg)
                router.collect(cfg)
                router.review(cfg)
                assert (launched, seen) == (want_launch, want_review), (held, launched, seen)
        finally:
            for n, v in saved.items():
                setattr(d, n, v)
            sys.path.remove(str(DISP_DIR))
            os.chdir(old)


def test_a1_queue_guard_quarantines_without_losing_briefs():
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        q, hold = td / "queue", td / "hold"
        q.mkdir(), hold.mkdir()
        (td / "guard.py").write_text(script("guardPy"), encoding="ascii")
        (td / "allow.txt").write_text("smoke-merge-stub.md\n", encoding="ascii")
        (q / "smoke-merge-stub.md").write_text("stub")
        (q / "work.md").write_text("second")
        (hold / "work.md").write_text("first")                  # same name quarantined earlier
        rc, out = run_py(td / "guard.py", q, hold, td / "log", td / "allow.txt", "--sweep")
        assert rc == 0 and "moved=1" in out, out
        assert [f.name for f in q.iterdir()] == ["smoke-merge-stub.md"]
        assert (hold / "work.md").read_text() == "first" and (hold / "work-2.md").read_text() == "second"
    # the 8.5a sweep uses the real hold folder (a late brief must come back in 8.5c); returns never overwrite
    assert "sweep-check" not in TEXT
    assert TEXT.count("never overwrite a brief") == 2


def test_a1_hold_is_placed_after_backup_before_start_and_released_last():
    in_order(S2, "| 4 |", "| 9 |", "smoke state hold first", "| 11 |", "| 13 |")
    in_order(S7, "--hold", "Start-Process -FilePath $pyw")
    in_order(S8, "--check", "Remove-Item C:\\AI\\shared\\jobs\\PAUSED", "#### 8.5a", "#### 8.5b", "#### 8.5c", "--release")
    in_order(S8[S8.index("#### 8.5c"):], "Stop-Process -Id $dp", "--release", "dispatcher-heartbeat.json -ErrorAction", "Start-Process -FilePath $pyw")


# ---------------------------------------------------------------- A2
def test_a2_one_order_in_every_section():
    assert TEXT.count("Remove-Item C:\\AI\\shared\\jobs\\PAUSED") == 1
    in_order(S2, "removal of `PAUSED`", "| 11 |", "| 12 | D step 9", "| 13 | Open ordinary intake")
    in_order(S8, "### 8.2 THE single unpause point", "#### 8.5a", "#### 8.5b D step 9", "#### 8.5c Open ordinary intake")
    in_order(S13, "point 8.2 (isolated smoke only)", "**D step 9 verify**", "section 8.5c opens ordinary intake")
    in_order(S15, "8.2 removes PAUSED once", "8.5a", "8.5b D\n  step 9", "8.5c open ordinary intake")
    assert "PAUSED is removed ONCE at section 8.2 for the isolated smoke only" in S15
    assert "until 8.5 passes" not in TEXT and "until section 8.5 passes" not in TEXT


# ---------------------------------------------------------------- C1 / C2 / C3
def test_c1_laptop_backup_before_profile_script_and_verified_rollback():
    s = S12[S12.index("# 12.3.0"):S12.index("### 12.3.5")]
    in_order(s, "laptop-merge-record.json", "12.3.1 verify + stop", "Copy-Item C:\\AI\\device-router\\worker.py, C:\\AI\\device-router\\worker.json -Destination $lbk",
             "hashes.json", "Save-Rec\n", "-File $pscript -DryRun", "-File $pscript -Apply", "$pm.worker_json_sha256_before -ne $lbkH.worker_json", "Move-Item -Force C:\\AI\\device-router\\worker.py.new")
    assert "12.3 already ran on this laptop" in s          # no second backup of already changed files
    assert s.count("Copy-Item C:\\AI\\device-router\\worker.py,") == 1
    rb = S9[S9.index("9.6 Laptop rollback"):S9.index("9.7 Start")]
    in_order(rb, "lbk backup is damaged", "Disable-ScheduledTask", "Stop-ScheduledTask", "Stop-Process -Id $x.ProcessId", "worker_json_sha256_before", "-Rollback -RollbackStamp $pstamp",
             'Copy-Item "$lbk\\worker.py", "$lbk\\worker.json"', "differs from lbk hashes.json", "restored worker.json differs from the manifest", "--restore", "E-9-rollback.ps1", "Start-Process -FilePath")
    box = S12[S12.index("### 12.3.5"):S12.index("### 12.4")]
    in_order(box, "$before = Snap", "-Destination $lbk", "-Apply", "-Rollback", "-Destination $S -Force", "SANDBOX C1 OK byte-identical")


def test_c2_worker_hash_reaches_the_laptops_as_a_file():
    in_order(S12, "Set-Content -Path C:\\AI\\device-router\\worker-live-hash.txt -Value $workerLiveHash", "scp C:/AI/device-router/worker-live-hash.txt", "# 12.3.0 (C2) read the literal NUC hash",
             "differs from the NUC recorded worker-live-hash.txt - do NOT install")
    in_order(S12[S12.index("# 12.3.0 (C2)"):], "$workerLiveHash = (Get-Content C:\\AI\\device-router\\worker-live-hash.txt -Raw).Trim()\nif ($workerLiveHash -notmatch '^[0-9a-f]{64}$')")
    laptop = S12[S12.index("# 12.3.0"):S12.index("### 12.3.5")]
    in_order(laptop, "$workerLiveHash = (Get-Content", "do NOT install", "Move-Item -Force")
    for key in ("lbk = $lbk", "$rec.tlbk = $tlbk", "$rec.profile_stamp = $pstamp", "worker_live_hash = $workerLiveHash"):
        assert key in laptop, key


def test_c3_setup_failure_stops_at_once():
    laptop = S12[S12.index("# 12.3.0"):S12.index("### 12.3.5")]
    runs = re.findall(r"-File \$pscript [^\n]*\n([^\n]*)\n([^\n]*)", laptop)
    assert len(runs) == 3
    for a, b in runs:
        assert a.startswith("$rc = $LASTEXITCODE") and b.startswith("if ($rc -ne 0) { throw"), (a, b)
    assert laptop.count("-Apply -EnvLinkMode Symlink *>") == 2 and "not elevated" in laptop


# ---------------------------------------------------------------- notes
def test_drain_needs_two_clean_readings_and_dead_dispatcher_branch():
    for text in (S3, S9):
        assert "$clean++ } else { $clean = 0 }" in text and "if ($clean -ge 2) { break }" in text
    dead = S9[S9.index("# rollback branch for a dead dispatcher"):S9.index("ROLLBACK-DRAINED")]
    assert "device-router\\state" in dead and "--report" in dead and "'scar','acer'" in dead
    # the always-running worker process must not count as a running job, or the drain never ends
    assert "The worker process itself always runs and does not count as a job" in S9
    assert "$busy += $worker" not in S9 and "$hung" in S9


def test_rollback_returns_briefs_and_keeps_later_progress():
    # a pointer left by an earlier merge attempt must never be restored
    in_order(S3, "# 3.1 pause intake", "Remove-Item C:\\AI\\device-router\\backups\\LAST-BK.txt", "# 3.2 drain")
    in_order(S9, "9.1 recreate PAUSED FIRST", "9.2 drain", "9.3 verify pid", "state-at-rollback.json", "9.4 verify", "9.5 restore", "9.5b unstage",
             "smoke-laptop-scar.md", "QUEUE RETURNED", "# 9.5c restore", "# 9.5d jobs", "9.7 Start")
    with tempfile.TemporaryDirectory() as td:
        bk = Path(td)
        (bk / "rollback").mkdir()
        tool, live = bk / "carry.py", bk / "live.json"
        tool.write_text(script("carry"), encoding="ascii")
        jdump(bk / "dispatcher-state.json", {"jobs": JOBS})
        # failure inside the smoke window: held jobs + smoke jobs only -> the section 4 copy stays byte-identical
        now = {k: dict(j, state="held-smoke" if j["state"] != "ready-for-qa" else j["state"]) for k, j in JOBS.items()}
        now["20261217-120000-smoke-merge-stub"] = {"state": "ready-for-qa", "attempt": 1}
        jdump(bk / "rollback" / "state-at-rollback.json", {"jobs": now, "gate_since": 5})
        live.write_bytes((bk / "dispatcher-state.json").read_bytes())
        rc, out = run_py(tool, bk, live)
        assert rc == 0 and "CARRIED 0" in out and live.read_bytes() == (bk / "dispatcher-state.json").read_bytes(), out
        # failure after intake opened: finished and new jobs keep their record, gate_since is not carried
        now = dict(JOBS, new={"id": "new", "state": "ready-for-qa", "attempt": 1}, later={"id": "later", "state": "queued", "attempt": 0},
                   dead={"id": "dead", "state": "running", "attempt": 1})
        jdump(bk / "rollback" / "state-at-rollback.json", {"jobs": now, "gate_since": 5})
        rc, out = run_py(tool, bk, live)
        s = jload(live)
        assert rc == 0 and "CARRIED 3" in out and "gate_since" not in s, out
        assert s["jobs"]["new"]["state"] == "ready-for-qa" and s["jobs"]["dead"]["state"] == "needs-retard" and "later" in s["jobs"]
        assert (bk / "rollback" / "expected-count.txt").read_text() == str(len(JOBS) + 2)


def test_powershell_blocks_are_standalone_and_checked():
    assert "Never paste a block line by\nline into a console" in TEXT
    for b in BLOCKS:
        ps = re.sub(r"@'\n.*?\n'@", "@''@", b, flags=re.S)      # code without the here-strings
        assert '\\"' not in ps.replace('\\" + key', "").replace("jobs-local\\\\\"", ""), re.findall(r'.*\\".*', ps)
        use = re.search(r"\$bk\b.{0,2}", ps)
        assert use is None or use.group(0) == "$bk =", ps[:300]      # every block reloads $bk before using it
        lines = ps.splitlines()
        for i, line in enumerate(lines):
            if re.match(r"\s*(python|& \$lpy|& \$py) ", line) and "ProcessId=812" not in ps:
                tail = "\n".join(lines[i + 1:i + 3])
                assert "$LASTEXITCODE" in tail, line[:160]
    for h in re.findall(r"@'\n(.*?)\n'@", TEXT, re.S):
        assert h.isascii(), "Set-Content -Encoding ascii would damage this here-string"
    for var in ("chk", "stateHoldPy", "compPy", "x2py", "tbpy", "guardPy", "waitPy", "helper", "carry", "py"):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", SyntaxWarning)      # the plan runs the marker check with -W ignore
            ast.parse(script(var))


def test_hash_records_are_csv_or_json_and_tracebacks_count_after_start():
    assert "Export-Csv" in S4 and "Format-Table Path,Hash" not in TEXT and "hashes.txt" not in TEXT
    assert "hashes.json" in S12 and "TRACEBACKS-AFTER-START" in S7 and "lines[idx[-1]:]" in S7


def test_key_rotation_link_check():
    s = S12[S12.index("### 12.5 Key rotation"):]
    assert "SymbolicLink" in s and "HARD\\.env" in s and "re-link" in s and "Hardlink" in s


# ---------------------------------------------------------------- X1
CONFIGS = {
    "typical": ("a: 1\r\ncompression:\r\n  enabled: true\r\n  threshold: 0.3\r\n  tail_mode: auto\r\n  target_ratio: 0.3\r\n  proactive_prune_tokens: 30000  # old\r\n"
                "  threshold_tokens: 60000\r\n  proactive_prune_min_result_chars: 2000\r\nauxiliary:\r\n  compression:\r\n"
                "    threshold_tokens: 7\r\n",
                "a: 1\r\ncompression:\r\n  enabled: true\r\n  threshold: 0.5\r\n  tail_mode: legacy\r\n  target_ratio: 0.5\r\n  proactive_prune_tokens: 0  # old\r\n"
                "  threshold_tokens: 256000\r\n  proactive_prune_min_result_chars: 2000\r\nauxiliary:\r\n  compression:\r\n"
                "    threshold_tokens: 7\r\n"),
    "keys missing": ("compression:\n    enabled: true\nz: 1\n",
                     "compression:\n    threshold: 0.5\n    target_ratio: 0.5\n    tail_mode: legacy\n    proactive_prune_tokens: 0\n    threshold_tokens: 256000\n    enabled: true\nz: 1\n"),
    "block missing": ("a: 1", "a: 1\ncompression:\n  threshold: 0.5\n  target_ratio: 0.5\n  tail_mode: legacy\n  proactive_prune_tokens: 0\n  threshold_tokens: 256000\n"),
}


def test_x1_compression_script_edits_only_five_settings_and_restores():
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        tool = td / "reconcile-compression.py"
        tool.write_text(script("compPy"), encoding="ascii")
        for name, (before, after) in CONFIGS.items():
            d = td / name.replace(" ", "-")
            (d / "slave").mkdir(parents=True)
            a, b = d / "config.yaml", d / "slave" / "config.yaml"
            for f in (a, b):
                f.write_bytes(before.encode())
            args = (d / "bk", f"nuc-default={a}", f"nuc-slave={b}")
            rc, out = run_py(tool, *args)
            assert rc == 0 and out.count("threshold_tokens=256000 proactive_prune_tokens=0 tail_mode=legacy target_ratio=0.5 threshold=0.5") == 2, out
            assert a.read_bytes() == b.read_bytes() == after.encode(), (name, a.read_bytes())
            assert "ALREADY" in run_py(tool, *args)[1]
            a.write_bytes(b"changed: later\n")
            assert run_py(tool, *args)[0] == 1                  # the original backup is never overwritten
            rc, out = run_py(tool, "--restore", *args)
            assert rc == 0 and "WARNING nuc-default" in out, out
            assert a.read_bytes() == b.read_bytes() == before.encode(), name
            assert (d / "bk" / "compression" / "nuc-default.drifted.yaml").read_bytes() == b"changed: later\n"
        # unknown layouts: refuse before anything is written
        good = td / "good.yaml"
        for bad in ("compression: {enabled: true}\n", "compression:\n  threshold_tokens: 1\n  threshold_tokens: 2\n", "compression:\n\tenabled: true\n"):
            f = td / "bad.yaml"
            good.write_text("a: 1\n"), f.write_text(bad)
            rc, out = run_py(tool, td / "bkbad", f"g={good}", f"b={f}")
            assert rc == 1 and good.read_text() == "a: 1\n" and f.read_text() == bad, out
        # laptop rollback order: the profile folder is already gone -> skipped, HARD restored
        hard, slave = td / "HARD", td / "hermes-slave"
        for p in (hard, slave):
            p.mkdir()
            (p / "config.yaml").write_text("a: 1\n")
        args = (td / "lap", f"hard={hard / 'config.yaml'}", f"slave={slave / 'config.yaml'}")
        assert run_py(tool, *args)[0] == 0
        (slave / "config.yaml").unlink(), slave.rmdir()
        rc, out = run_py(tool, "--restore", *args)
        assert rc == 0 and "SKIP slave" in out and (hard / "config.yaml").read_text() == "a: 1\n", out


def test_x1_covers_every_live_profile_and_rollback():
    for token in ("nuc-default=C:\\hermes\\home\\config.yaml", "nuc-slave=C:\\hermes\\home\\profiles\\hermes-slave\\config.yaml"):
        assert token in S6 and token in S9, token
    for token in ("hard=C:\\hermes\\home\\profiles\\HARD\\config.yaml", "slave=C:\\hermes\\home\\profiles\\hermes-slave\\config.yaml"):
        assert token in S12 and token in S9, token
    in_order(S12, "-File $pscript -Apply", "12.3.2c (X1)")       # after the clone, so both laptop profiles exist


# ---------------------------------------------------------------- X2
def test_x2_repair_after_backup_right_before_gateway_restart():
    s = S6[S6.index("### 6.3"):]
    in_order(s, "run the section 4 backup first", "Save-Deps 'before'", "& $hermes pm repair", "gateway NOT restarted", "telemetry-check.py\" mark",
             "gateway restart *>", "telemetry-check.py\" check", "X2 OK", "Rollback note (X2)")
    assert TEXT.count("--profile default gateway restart *>") == 1
    assert "single exception: the one planned default-gateway restart in section 6.3" in S3
    in_order(S2, "Authoritative final backup", "X2 `hermes pm repair`")
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        tool, marks, log = td / "check.py", td / "marks.json", td / "gateway.log"
        tool.write_text(script("x2py"), encoding="ascii")
        warn = ("WARNING hermes_cli.plugins: Plugin hermes-telemetry declares Python dependencies that are not installed: watchdog>=3.0,<7.\n",
                "Plugin 'hermes-telemetry' is loaded but will fail when used: its Python dependencies are missing\n")
        log.write_text(warn[0])
        assert run_py(tool, "mark", marks, td)[0] == 0
        assert run_py(tool, "check", marks, td)[0] == 1          # no new output proves nothing
        base = log.read_text() + "gateway started\n"
        log.write_text(base)
        assert run_py(tool, "check", marks, td)[0] == 0          # the old warning does not count
        for w in warn:
            log.write_text(base + w)
            assert run_py(tool, "check", marks, td)[0] == 1, w


# ---------------------------------------------------------------- X3 / X4
APPS = ("UnrealEditor", "UE4Editor", "UE5Editor", "UnrealBuildTool", "ShaderCompileWorker", "UnrealEditor-Cmd", "CrashReportClientEditor", "blender")


def test_x3_guard_is_deployed_checked_and_has_a_rollback():
    code = (DISP_DIR / "dispatcher.py").read_text(encoding="utf-8")
    # the plan may only rely on names and log texts the dispatcher really has
    for token in ("def scar_guard(", '"scar_guard_enabled": True', '"UnrealEditor-Cmd"', '"blender"', "scar_guard_processes",
                  "SKIP scar: ", "Unreal or Blender running", "application probe failed or timed out"):
        assert token in code, token
    for app in APPS:
        assert f'"{app}"' in code and app in S5 and app in S8 and f"`{app}`" in ROUTING, app
    assert "ZERO jobs" in S5 and "Rollback: section 9.5" in S5 and "5.1" in S9
    assert "X3: the live config must not switch the Scar busy-app guard off" in S6
    scar = S8[S8.index("Scar run (NUC and Acer disabled"):S8.index("Both laptop stubs must show")]
    in_order(scar, '"$rdummy -Probe"', '"$rdummy -Run"', "set-devices.py", "smoke-laptop-scar.md", "--held", '"$rdummy -Stop"', "smoke-laptop-scar scar 60", "finally")
    assert "Never close the owner's app" in scar


def test_x3_wait_helper_reads_guard_and_smoke_results():
    jid = "20261217-120000-smoke-laptop-scar"
    old = "2026-12-17 11:59:00 SKIP scar: Unreal or Blender running (treated as busy)\n"
    q = f"2026-12-17 12:00:00 QUEUED {jid} difficulty=easy review=False game=x contract=hermes-done/1\n"
    skip = "2026-12-17 12:00:05 SKIP scar: Unreal or Blender running (treated as busy)\n"
    none = f"2026-12-17 12:00:05 ROUTE {jid} type=writing prio=normal -> none | nuc disabled | acer disabled | scar Unreal or Blender running | reason=no device room\n"
    route = f"2026-12-17 12:01:00 ROUTE {jid} type=writing prio=normal -> scar | nuc disabled | reason=ok\n"
    start = f"2026-12-17 12:01:00 START {jid} on scar (key {jid}__a1, difficulty easy)\n"
    gate = f"2026-12-17 12:05:00 GATE PASS {jid}: 9/10 loops=5 (done.json) -> ready-for-qa\n"
    deliv = f"2026-12-17 12:04:00 DELIVERY {jid}__a1: done.json <- remote 400 B VERIFIED timeout=120s attempt=1\n"
    full = q + route + start + deliv + gate
    cases = [
        (old + q + skip + none, "queued", None, ["--held"], 0),
        (old + q + none, "queued", None, ["--held"], 1),                  # SKIP line from before the stub proves nothing
        (q + skip + none + start, "running", "scar", ["--held"], 1),
        (full, "ready-for-qa", "scar", [], 0),
        (full.replace(deliv, ""), "ready-for-qa", "scar", [], 1),
        (full, "ready-for-qa", "acer", [], 1),
        (full.replace("loops=5", "loops=4"), "ready-for-qa", "scar", [], 1),
        (q, "failed", "scar", [], 1),
    ]
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        src = script("waitPy")
        assert 'r"C:\\AI\\device-router"' in src and "time.sleep(5)" in src
        (td / "wait.py").write_text(src.replace('r"C:\\AI\\device-router"', repr(str(td))).replace("time.sleep(5)", "time.sleep(0.05)"), encoding="ascii")
        for log, state, dev, extra, want in cases:
            (td / "dispatcher.log").write_text(log, encoding="utf-8")
            jdump(td / "dispatcher-state.json", {"jobs": {jid: {"state": state, "device": dev}}})
            rc, out = run_py(td / "wait.py", "smoke-laptop-scar", "scar", "0.01", *extra)
            assert rc == want, (state, dev, extra, out)


def test_x4_routing_doc_has_the_current_unreal_and_scar_rules():
    for token in ("ANY case","kinds `unreal-*`", "NOT an override", "inherits `unreal: true`", "`UnrealEngine`", "`.uasset`", "`.umap`", "`unreal project`",
                  "does not cancel it", "UNREAL-BACKFILL", "## X3 Scar busy-app rule", "ZERO jobs of any kind", "scar_guard_enabled", "fail closed"):
        assert token in ROUTING, token


TESTS = [v for k, v in list(globals().items()) if k.startswith("test_") and callable(v)]


def main():
    failed = 0
    for fn in TESTS:
        try:
            fn()
            print(f"ok   - {fn.__name__}")
        except Exception as e:
            failed += 1
            print(f"FAIL - {fn.__name__}: {e}")
            if not isinstance(e, AssertionError):
                traceback.print_exc()
    print(f"\n{len(TESTS) - failed}/{len(TESTS)} tests passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
