#!/usr/bin/env python
"""R2-PLAN tests: the dispatcher merge plan text has one backup, one unpause point, config reconcile, one worker deploy.

These tests read the real docs (tune/proposed-live/dispatcher-merge-plan.md, 03-c1-routing-config.md) and the real
source files whose hashes the plan pins. No dispatcher loop, no live paths, no subprocesses.

Run:
  C:\\Users\\skyla\\AppData\\Local\\Programs\\Python\\Python314\\python.exe C:\\AI\\shared\\hermes-tuning\\repo\\tune\\test-dispatcher\\tests\\test_r2_plan.py
"""
import hashlib
import re
import sys
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
DISP_DIR = HERE.parent
REPO_TUNE = DISP_DIR.parent
PLAN = REPO_TUNE / "proposed-live" / "dispatcher-merge-plan.md"
ROUTING_DOC = REPO_TUNE / "proposed-live" / "03-c1-routing-config.md"


def _plan():
    return PLAN.read_text(encoding="utf-8")


def _section(text, start_marker, next_marker):
    i = text.index(start_marker)
    j = text.index(next_marker, i)
    return text[i:j]


def _sec2(text):
    return _section(text, "## 2. Merge sequence", "## 3. Quiesce")


def _sec3(text):
    return _section(text, "## 3. Quiesce", "## 4. Authoritative")


def _sec4(text):
    return _section(text, "## 4. Authoritative", "## 5. Dispatcher install")


def _sec5(text):
    return _section(text, "## 5. Dispatcher install", "## 6. Live config")


def _sec6(text):
    return _section(text, "## 6. Live config", "## 7. Start order")


def _sec7(text):
    return _section(text, "## 7. Start order", "## 8. Controlled smoke")


def _sec8(text):
    return _section(text, "## 8. Controlled smoke", "## 9. Exact rollback")


def _sec9(text):
    return _section(text, "## 9. Exact rollback", "## 10. Live state")


def _sec11(text):
    return _section(text, "## 11. R1-C rework", "## 12. Authoritative worker")


def _sec12(text):
    return _section(text, "## 12. Authoritative worker", "## 13. Integrated")


def _sec13(text):
    return _section(text, "## 13. Integrated", "## 14. R1-U")


def _sec16(text):
    return _section(text, "## 16. Source hashes", "\n## ") if "\n## " in text[text.index("## 16. Source hashes"):] else text[text.index("## 16. Source hashes"):]


def test_plan_has_the_expected_sections_in_order():
    mp = _plan()
    markers = [
        "## 3. Quiesce and stop",
        "## 4. Authoritative final backup",
        "## 5. Dispatcher install step",
        "## 6. Live config reconciliation",
        "## 7. Start order and gate_since cutover",
        "## 8. Controlled smoke procedure with THE ONE UNPAUSE POINT",
        "## 9. Exact rollback",
        "## 12. Authoritative worker deployment",
        "## 13. Integrated A/B/C/D(+B7) run order",
        "## 16. Source hashes",
    ]
    pos = [mp.index(m) for m in markers]
    assert pos == sorted(pos), list(zip(markers, pos))
    assert "PROPOSAL ONLY" in mp
    assert "REWORK2 R2-PLAN" in mp and "R3-PLAN" in mp


def test_final_backup_is_taken_after_stop_hashed_and_verified():
    mp = _plan()
    stop, b4, inst = _sec3(mp), _sec4(mp), _sec5(mp)
    # section 3 stops the router (dispatcher first, then worker) before section 4 copies state
    assert "STOPPED dispatcher=$dp worker=$wp" in stop
    assert stop.index("Stop-Process -Id $dp -Force") < stop.index("Stop-Process -Id $wp -Force")
    assert "drain" in stop.lower() and "running" in stop and "inbox" in stop
    # section 4 copies the five router files after the stop and hashes them into a manifest
    for n in ("dispatcher.py", "config.json", "dispatcher-state.json", "worker.py", "worker.json"):
        assert n in b4, n
    assert "backup-manifest.json" in b4
    assert "man['jobs_count']=len(s['jobs'])" in b4
    assert "man['state_sha256']=man['files']['dispatcher-state.json']['sha256']" in b4
    assert "FINAL-BACKUP OK $bk jobs=$finalCount state_sha256=$finalStateHash" in b4
    assert "assert s.get('gate_since') is None" in b4
    assert "assert all(hashlib.sha256((src/n).read_bytes()).hexdigest()==man['files'][n]['sha256'] for n in names)" in b4
    # section 5 verifies the section 4 hash BEFORE installing anything
    assert "if ($finalStateHash -ne $man.files.'dispatcher-state.json'.sha256)" in inst
    assert "if ((Get-FileHash \"$bk\\dispatcher-state.json\" -Algorithm SHA256).Hash.ToLower() -ne $finalStateHash)" in inst
    assert "PRE-INSTALL HASHES OK state_sha256=$finalStateHash jobs=$finalCount" in inst
    assert inst.index("PRE-INSTALL HASHES OK") < inst.index("Move-Item -Force C:\\AI\\device-router\\dispatcher.py.new")
    assert "if ((Get-FileHash C:\\AI\\device-router\\dispatcher.py -Algorithm SHA256).Hash.ToLower() -ne $newDispHash)" in inst


def test_rollback_starts_with_paused_drains_and_verifies_pid_command_lines():
    mp = _plan()
    rb = _sec9(mp)
    # PAUSED recreated FIRST in rollback, before any stop or restore
    assert rb.index("9.1 recreate PAUSED FIRST") < rb.index("9.2 drain") < rb.index("9.3 verify pid") < rb.index("9.5 restore")
    assert "New-Item -ItemType File -Force -Path C:\\AI\\shared\\jobs\\PAUSED" in rb
    assert "if (-not (Test-Path C:\\AI\\shared\\jobs\\PAUSED)) { throw \"PAUSED not recreated" in rb
    # drain running jobs / inbox before stopping
    assert "rollback drain timeout" in rb
    assert "STATE" or True
    # exact Get-CimInstance command-line verification before stopping
    assert 'Get-CimInstance Win32_Process -Filter "ProcessId=$procId"' in rb
    # a reused pid is never stopped (R3: it is skipped, then a command-line scan proves no live router is left)
    assert "if ($p.CommandLine -notmatch $pair[1]) { Write-Output" in rb and "not stopped\"; continue }" in rb
    assert "live router process without a matching pid file" in rb
    assert "device-router\\\\dispatcher\\.py" in rb and "device-router\\\\worker\\.py" in rb
    assert rb.index("@('dispatcher.pid'") < rb.index("@('worker.pid'")
    # restores EXACTLY the section 4 copy, hash-verified against the manifest
    for n in ("dispatcher.py", "config.json", "dispatcher-state.json", "worker.py", "worker.json"):
        assert f'Copy-Item "$bk\\{n}"' in rb, n
    assert "foreach ($n in 'dispatcher.py','config.json','dispatcher-state.json','worker.py','worker.json')" in rb
    assert "restore mismatch: $n" in rb
    assert "RESTORED-FINAL-BACKUP $bk state_sha256=$($man.state_sha256) jobs=$finalCount" in rb
    assert "assert len(s['jobs'])==int(sys.argv[1])" in rb and "assert s.get('gate_since') is None" in rb
    assert "ROLLBACK STATE OK jobs" in rb
    assert "while ($true)" in rb and "Start-Sleep -Seconds 30" in rb
    # keep PAUSED until the queue owner resumes it
    assert "keep `PAUSED`" in rb or "keep PAUSED" in rb


def test_one_unpause_point_and_controlled_smoke_queue():
    mp = _plan()
    assert mp.count("Remove-Item C:\\AI\\shared\\jobs\\PAUSED") == 1
    s8 = _sec8(mp)
    assert "### 8.2 THE single unpause point" in s8
    assert "UNPAUSED (the single unpause point)" in s8
    assert "queue-hold-" in s8
    assert "normal intake stays blocked" in s8.lower() or "Normal intake stays blocked" in s8
    assert "queue must hold only the tiny smoke stub" in s8
    assert "if (@(Get-ChildItem C:\\AI\\shared\\jobs\\queue -Filter *.md | Where-Object { $_.Name -eq 'smoke-merge-stub.md' }).Count -ne 1" in s8
    # pre-unpause checklist includes laptop profile + worker deploy + E-9 + laptop check
    assert "### 8.1 Pre-unpause checklist" in s8
    for token in ("setup-laptop-slave-profile.ps1 -Apply", "section 12 worker", "E-9", "check-laptop-runners.ps1", "heartbeat <= 90 s"):
        assert token in s8, token
    assert r"C:\AI\device-router\tools" in s8 and "jobtypes.py" in s8
    # mandatory laptop delivery smoke (real scp path) with both laptops and overlay restore
    assert "### 8.4 Mandatory laptop delivery smoke" in s8
    assert "ROUTE" in s8 and "START" in s8 and "GATE PASS" in s8 and "DELIVERY" in s8 and "VERIFIED" in s8
    assert "DELIVERY-INCOMPLETE" in s8
    assert "smoke-laptop-acer.md" in s8 and "smoke-laptop-scar.md" in s8
    assert "set-devices.py" in s8 and "nuc=1 scar=1 acer=0" in s8 and "nuc=1 acer=1 scar=0" in s8
    assert s8.count("Copy-Item \"$bk\\config.reconciled.json\" C:\\AI\\device-router\\config.json -Force") == 2
    assert "config restore after acer smoke mismatch" in s8 and "config restore after scar smoke mismatch" in s8
    # post-smoke count check against $finalCount (+3), never a fixed number
    assert "assert n==int(sys.argv[1])+3" in s8
    assert "overflow-sim.py --dispatcher C:\\AI\\device-router\\dispatcher.py" in s8
    assert "Do NOT release" not in s8 and "do NOT release held briefs" in s8


def test_tiny_stub_wording_and_no_full_game():
    mp = _plan()
    assert "one game job" not in mp
    assert "never a full game" in mp or "never a full\ngame" in mp
    assert "No full game build" in mp
    s8 = _sec8(mp)
    assert s8.lower().count("tiny stub") >= 6, s8.lower().count("tiny stub")
    assert "Tiny smoke stub (merge check, not a real task)" in s8
    assert "not a real deliverable and not a game" in s8
    for t in ("title: smoke-merge-stub", "title: smoke-laptop-acer", "title: smoke-laptop-scar"):
        assert t in s8, t
    # the stub brief itself carries no contract / done.json instructions (intake injects them)
    stub = s8[s8.index("title: smoke-merge-stub"):s8.index("### 8.1")]
    assert "hermes-done" not in stub and "done.json" not in stub and "Self-score" not in stub
    # the NUC tiny stub test checks injection and gate loops=5
    assert "contract=hermes-done/1" in s8
    assert "Completion contract - done.json (hermes-done/1) is REQUIRED for every job" in s8
    assert "GATE PASS <id>: .* loops=5 \\(done\\.json\\) -> ready-for-qa" in s8
    assert "review: no" in s8  # stub says review: no and the gate still runs


def test_config_reconciliation_c2_is_backed_up_verified_and_reversible():
    mp = _plan()
    s6 = _sec6(mp)
    assert "## 6. Live config reconciliation (C-2)" in mp
    assert 'c["overflow_order"] = {"hard": ["scar"], "easy": ["acer", "scar"]}' in s6
    assert '("nuc", 80), ("scar", 85), ("acer", 85)' in s6
    assert 'c["review"]["enabled"] = True' in s6
    assert 'c["review"]["pass_score"] = 9' in s6
    assert 'c["review"]["min_loops"] = 5' in s6
    assert 'assert c.get("gate_since") is None' in s6
    assert 'assert before == hashlib.sha256((bk / "config.json").read_bytes()).hexdigest()' in s6
    assert "config-reconcile.json" in s6 and "config.reconciled.json" in s6
    assert '$reconciledCfgHash = (Get-FileHash C:\\AI\\device-router\\config.json -Algorithm SHA256).Hash.ToLower()' in s6
    assert "CONFIG-RECONCILED sha256_before=" in s6 and "CONFIG SNAPSHOT" in s6
    assert "overflow_order {'hard': ['scar'], 'easy': ['acer', 'scar']}" in s6
    assert 'Set-Content -Path "$bk\\reconcile-config.py"' in s6
    assert 'python "$bk\\reconcile-config.py" $bk' in s6
    # rollback restores the backed-up config
    rb = _sec9(mp)
    assert 'Copy-Item "$bk\\config.json"' in rb and "restore mismatch: $n" in rb
    # ordering: reconciliation after install, before start/unpause
    assert mp.index("## 5. Dispatcher install") < mp.index("## 6. Live config reconciliation") < mp.index("## 8. Controlled smoke")


def test_worker_deploy_c3_is_the_one_authoritative_step():
    mp = _plan()
    s12 = _sec12(mp)
    assert "## 12. Authoritative worker deployment (C-3)" in mp
    assert "the ONE worker step" in mp
    # source + build with the real rewrite pairs and marker checks
    assert r"tune\proposed-live\worker-reconciled.py" in s12
    assert r"@('jobs-tune\\jobs-local\\', 'jobs-local\\')" in s12
    assert r"'needle = \"jobs-local\\\\\" + key'" in s12 or r'''needle = "jobs-local\\" + key''' in s12
    assert "ALLOWED_JOB_PROFILES" in s12 and "resolve_job_profile" in s12 and "validate_provider_pin" in s12
    assert "WORKER-BUILD OK" in s12 and "ast.parse" in s12
    # NUC install: backup-manifest hash check, swap, worker.json job_profile, dry-run argv
    assert "$man.files.'worker.py'.sha256" in s12 and "$man.files.'worker.json'.sha256" in s12
    assert "Move-Item -Force C:\\AI\\device-router\\worker.py.new C:\\AI\\device-router\\worker.py" in s12
    assert "c['job_profile']='hermes-slave'" in s12
    assert "--print-cmd" in s12 and " -p hermes-slave" in s12
    assert "NUC WORKER INSTALLED" in s12
    # live tools dir (12.1b): fail-closed worker needs jobtypes.py + job-types.json on NUC and laptops
    assert "### 12.1b Live tools dir" in s12
    assert "$wantT = '1b08d251fd7cd27089ea44c9d819fa93a7cecdd950c8db2cd88dcbf8df64fe85'" in s12
    assert "$wantJ = '6c8623395461f922d0fb3ecfe14e90babf2693c1fd524e6fb799b2c3c6e5c2d9'" in s12
    assert r"repo-B\tune\tools-b\jobtypes.py" in s12 and r"repo-B\tune\config-b\job-types.json" in s12
    assert "HoldJob" in s12 and "JOBTYPES OK" in s12 and "TOOLS INSTALLED" in s12
    assert "tools-src-merge" in s12 and "LAPTOP TOOLS INSTALLED" in s12
    assert "tools-before" in s12 and "EXISTED" in s12
    assert "jobtypes self-test failed" in s12
    assert "tools_dir -ne 'C:\\AI\\device-router\\tools'" in s12
    assert s12.count("tools_dir -ne 'C:\\AI\\device-router\\tools'") == 2
    assert "worker argv missing the jobtypes tool trim" in s12
    # tools rollback in section 9.5
    rb = _sec9(mp)
    assert r'Remove-Item -Recurse -Force C:\AI\device-router\tools' in rb
    assert r'$bk\tools-before\EXISTED' in rb
    assert r"Remove-Item -Recurse -Force C:\AI\device-router\tools-src-merge" in rb
    # laptops: per-machine backup, stop, profile, install, hash verify, rollback
    assert r"backups\worker-merge-" in s12
    assert "setup-laptop-slave-profile.ps1" in s12
    assert "-File $pscript -Apply" in s12
    assert "$pscript -Rollback -RollbackStamp" in s12
    assert "SLAVE-EXISTS" in s12
    assert "scp C:/AI/device-router/worker.py.new" in s12
    assert "LAPTOP WORKER INSTALLED" in s12
    assert "LAPTOP PROFILE OK" in s12
    assert "scar" in s12 and "acer" in s12
    assert "HermesMerge-DeviceRouterWorker" in s12
    assert "check-laptop-runners.ps1" in s12
    for n in ("scar", "acer"):
        assert f"ssh {n}" in s12
    assert "does not match" not in s12  # exact command-line checks use -notmatch with throw
    assert "refusing to stop" in s12
    # section 11 removes the old contradiction
    s11 = _sec11(mp)
    assert "Batch C does NOT patch `worker.py`" in s11
    assert "worker-patch-from-R1-C.md" in mp
    assert "Batch C patches live worker.py" not in mp
    assert "R1-C rework additions" in mp and "setup-laptop-slave-profile.ps1" in mp and "HARD_NEVER_DEVICES" in mp


def test_integrated_abcd_b7_run_order_references_repo_d():
    mp = _plan()
    s13 = _sec13(mp)
    assert r"repo-D\merge-scripts\README.md" in s13
    assert "Batch D merge run order" in s13 and "Rollback order" in s13
    assert "does not edit repo-D" in s13
    tokens = [
        "**Preconditions**",
        "**D Step 0**",
        "**D steps 1-4**",
        "**A/B/C sequence (sections 3-6)**",
        "**C-3 worker deployment (section 12.1-12.4)**",
        "**D step 5 E-11 laptops**",
        "**D step 7 E-13**",
        "**A start + smoke (sections 7-8)**",
        "**D step 9 verify**",
    ]
    pos = [s13.index(t) for t in tokens]
    assert pos == sorted(pos), list(zip(tokens, pos))
    for item in ("E-0", "E-7", "E-8", "E-9", "E-10", "E-11", "E-12", "E-13", "E-14", "B7"):
        assert item in s13, item
    assert "E-14 is skipped" in s13 or "E-14 skipped" in s13 or "D step 8 E-14 is skipped" in s13
    assert "DEFERRED" in s13 and "ADMIN NEEDED" in s13
    assert "Combined rollback order" in s13
    assert "E-13 -> E-9 -> E-11 (laptops) -> E-8 -> E-10 -> E-7 -> E-12" in s13
    # stop happens before final backup before install before start, per section 2
    s2 = _sec2(mp)
    order = ["Quiesce and stop", "Authoritative final backup", "Dispatcher install", "Live config reconciliation",
             "Authoritative worker deployment", "Start NUC worker then dispatcher", "THE ONE UNPAUSE POINT"]
    p2 = [s2.index(x) for x in order]
    assert p2 == sorted(p2), list(zip(order, p2))


def test_no_hardcoded_job_count_in_expected_checks():
    mp = _plan()
    assert "$finalCount" in mp and mp.count("$finalCount") >= 12
    assert "jobs=35" not in mp
    assert "== 35" not in mp and "==35" not in mp
    assert re.search(r"jobs\s*==\s*35", mp) is None
    assert re.search(r"len\(s\['jobs'\]\)\s*==\s*35", mp) is None
    assert "never a fixed number" in mp
    # the only 35s are the read-only snapshot mentions, and they say snapshot nearby
    for m in re.finditer(r"\b35\b", mp):
        ctx = mp[max(0, m.start() - 80):m.end() + 80]
        assert "snapshot" in ctx, ctx
        assert "never" in ctx or "read-only" in ctx, ctx
    # section 7 checks gate_since, count from final backup, legacy count, old briefs untouched, PAUSED present
    s7 = _sec7(mp)
    assert "assert n==int(sys.argv[1]), (n, sys.argv[1])" in s7
    assert "legacy==int(sys.argv[1])" in s7
    assert "pid files missing after start" in s7
    assert "STATE OK jobs" in s7
    assert "PAUSED disappeared before the smoke" in s7
    assert "dispatcher started pid=$dp dispatcher_sha=$dh config_sha=$ch" in s7
    assert "heartbeat hashes mismatch" in s7
    # R3-PLAN non-blocking fix: tracebacks are counted ONLY after the new dispatcher startup line
    assert "TRACEBACKS-AFTER-START" in s7
    assert "idx[-1]" in s7


def test_routing_config_doc_c2_and_r2u_rule():
    rc = ROUTING_DOC.read_text(encoding="utf-8")
    assert "## Live config reconciliation at merge (R2-PLAN C-2)" in rc
    assert '"overflow_order": {"hard": ["scar"], "easy": ["acer", "scar"]}' in rc
    assert '"transfer_min_bps": 1048576' in rc and "HARD_NEVER_DEVICES" in rc and "transfer_min_bps" in rc
    assert "config-reconcile.json" in rc and "config.reconciled.json" in rc
    assert "devices.nuc.ram_gate_pct = 80" in rc and "review.pass_score = 9" in rc and "review.min_loops = 5" in rc
    assert "gate_since" in rc and "absent/null" in rc
    assert "R1-U / R2-U Unreal rule" in rc
    assert "is_unreal_job(job, parent=None)" in rc
    assert "ANY case" in rc
    assert "unreal: no|false|0" in rc and "NOT an override" in rc and "WARNING" in rc
    assert "inherits `unreal: true`" in rc
    assert "UNREAL_ORDER" in rc and "UNREAL_LAST_RESORT" in rc


def test_source_hash_lines_match_all_files():
    mp = _plan()
    s16 = _sec16(mp)
    files = [
        ("dispatcher.py", DISP_DIR / "dispatcher.py"),
        ("config.json", DISP_DIR / "config.json"),
        ("build-live-dispatcher.ps1", REPO_TUNE / "proposed-live" / "build-live-dispatcher.ps1"),
        ("game-build-example.md", REPO_TUNE / "templates" / "examples" / "game-build-example.md"),
        ("worker-reconciled.py", REPO_TUNE / "proposed-live" / "worker-reconciled.py"),
        ("jobtypes.py", REPO_TUNE.parents[1] / "repo-B" / "tune" / "tools-b" / "jobtypes.py"),
        ("job-types.json", REPO_TUNE.parents[1] / "repo-B" / "tune" / "config-b" / "job-types.json"),
    ]
    for name, path in files:
        m = re.search(r"`[^`\n]*" + re.escape(name) + r"` = `([0-9a-f]{64})`", s16)
        assert m, f"hash line missing in section 16 for {name}"
        actual = hashlib.sha256(path.read_bytes()).hexdigest()
        assert m.group(1) == actual, (name, "plan says " + m.group(1) + ", file is " + actual)
    # the older guarded hash test must find the same dispatcher.py / config.json lines
    for name, path in files[:2]:
        m = re.search(r"`[^`\n]*" + re.escape(name) + r"` = `([0-9a-f]{64})`", mp)
        assert m, f"hash line missing for {name}"
        assert m.group(1) == hashlib.sha256(path.read_bytes()).hexdigest()


def test_docs_point_at_authoritative_worker_step():
    PLIVE = REPO_TUNE / "proposed-live"
    sl = (PLIVE / "slave-jobs" / "README.md").read_text(encoding="utf-8")
    lr = (PLIVE / "laptop-runners" / "README.md").read_text(encoding="utf-8")
    assert "DO NOT patch live worker.py here" in sl
    assert "dispatcher-merge-plan.md` section 12" in sl
    assert "must NOT be git-applied" in sl
    assert "Do not hand-reverse `worker.py.patch` on live" in sl
    assert "dispatcher-merge-plan.md` section 13" in lr
    assert "section 12.3" in lr and "section 8.2" in lr and "12.1b" in lr
    assert "tools dir" in lr


TESTS = [
    test_plan_has_the_expected_sections_in_order,
    test_final_backup_is_taken_after_stop_hashed_and_verified,
    test_rollback_starts_with_paused_drains_and_verifies_pid_command_lines,
    test_one_unpause_point_and_controlled_smoke_queue,
    test_tiny_stub_wording_and_no_full_game,
    test_config_reconciliation_c2_is_backed_up_verified_and_reversible,
    test_worker_deploy_c3_is_the_one_authoritative_step,
    test_integrated_abcd_b7_run_order_references_repo_d,
    test_no_hardcoded_job_count_in_expected_checks,
    test_routing_config_doc_c2_and_r2u_rule,
    test_docs_point_at_authoritative_worker_step,
    test_source_hash_lines_match_all_files,
]


def main():
    passed = failed = 0
    for fn in TESTS:
        try:
            fn()
            passed += 1
            print(f"ok   - {fn.__name__}")
        except Exception as e:
            failed += 1
            print(f"FAIL - {fn.__name__}: {e}")
            if not isinstance(e, AssertionError):
                traceback.print_exc()
    print(f"\n{passed}/{passed + failed} tests passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
