# test-laptop-profile.ps1 - R1-C C2 self-test for setup-laptop-slave-profile.ps1.
# Runs entirely on the NUC in a throw-away %TEMP% sandbox (fake HermesHome + fake HARD profile + fake worker.json).
# Never touches C:\hermes\home, C:\AI\device-router, the laptops or the live/test queues.
# Proves: dry run changes nothing; -Apply clones the right files/omits state.db+locks+cron, sets job_profile and
# keeps the other worker.json keys (no BOM); a second -Apply is idempotent; a foreign target dir is refused;
# -Rollback restores worker.json byte-for-byte and removes the created profile; it refuses to delete a foreign dir.
# Usage: powershell -NoProfile -ExecutionPolicy Bypass -File test-laptop-profile.ps1
$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$setup = Join-Path $here 'setup-laptop-slave-profile.ps1'
$root = Join-Path $env:TEMP ("r1c-laptop-profile-test-" + [guid]::NewGuid().ToString('N').Substring(0, 8))
$hh = Join-Path $root 'hermes-home'
$hard = Join-Path $hh 'profiles\HARD'
$slave = Join-Path $hh 'profiles\hermes-slave'
$wj = Join-Path $root 'worker.json'
$fails = 0
function Check([string]$name, [bool]$cond, [string]$detail = '') {
    if ($cond) { Write-Output ("SELFTEST_OK " + $name) }
    else { $script:fails++; Write-Output ("SELFTEST_FAIL " + $name + " " + $detail) }
}
function RunSetup([string[]]$extra) {
    $args2 = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', $setup, '-HermesHome', $hh, '-WorkerJson', $wj) + $extra
    $out = & powershell @args2 2>&1 | Out-String
    return @{ code = $LASTEXITCODE; out = $out }
}
function FileBytes([string]$p) { return [IO.File]::ReadAllBytes($p) }

try {
    New-Item -ItemType Directory -Path (Join-Path $hard 'plugins\refusal-router'), (Join-Path $hard 'skills\s1'),
        (Join-Path $hard 'memories'), (Join-Path $hard 'cron'), (Join-Path $hard 'logs') -Force | Out-Null
    Set-Content -LiteralPath (Join-Path $hard 'config.yaml') -Value 'model: fake-placeholder' -Encoding ascii
    Set-Content -LiteralPath (Join-Path $hard '.env') -Value 'KEY=placeholder-not-a-secret' -Encoding ascii
    Set-Content -LiteralPath (Join-Path $hard 'SOUL.md') -Value '# soul' -Encoding ascii
    Set-Content -LiteralPath (Join-Path $hard 'plugins\refusal-router\plugin.yaml') -Value 'name: refusal-router' -Encoding ascii
    Set-Content -LiteralPath (Join-Path $hard 'skills\s1\SKILL.md') -Value '# skill' -Encoding ascii
    Set-Content -LiteralPath (Join-Path $hard 'memories\MEMORY.md') -Value '# memory' -Encoding ascii
    Set-Content -LiteralPath (Join-Path $hard 'cron\jobs.json') -Value '[]' -Encoding ascii
    Set-Content -LiteralPath (Join-Path $hard 'logs\x.log') -Value 'x' -Encoding ascii
    Set-Content -LiteralPath (Join-Path $hard 'state.db') -Value 'fake-db' -Encoding ascii
    Set-Content -LiteralPath (Join-Path $hard 'gateway.lock') -Value 'lock' -Encoding ascii
    Set-Content -LiteralPath (Join-Path $hard 'config.yaml.bak-20261216-guards') -Value 'old' -Encoding ascii
    $wjJson = '{"env":{"PYTHONPATH":"C:\\hermes\\payload\\hermes-agent"},"hermes_home":"C:\\hermes\\home","hermes_cmd":["C:\\x\\python.exe","-m","hermes_cli.main"]}'
    [IO.File]::WriteAllText($wj, $wjJson, (New-Object System.Text.UTF8Encoding($false)))
    $sha0 = (Get-FileHash -LiteralPath $wj -Algorithm SHA256).Hash

    # 0. fresh dry run
    $r = RunSetup @()
    Check 'dryrun_rc0' ($r.code -eq 0) ("rc=" + $r.code + " " + $r.out)
    Check 'dryrun_says_whatif' ($r.out -match 'WHATIF clone' -and $r.out -match 'SLAVE-DRYRUN') $r.out
    Check 'dryrun_no_profile' (-not (Test-Path -LiteralPath $slave)) ''
    Check 'dryrun_worker_json_untouched' ((Get-FileHash -LiteralPath $wj -Algorithm SHA256).Hash -eq $sha0) ''
    Check 'dryrun_no_backup' (-not (Test-Path -LiteralPath (Join-Path $hh 'backups'))) ''

    # 1. apply (AllowRunning: the NUC has the live/test worker processes; the sandbox has no real laptop worker)
    $env:HERMES_SLAVE_SETUP_TEST = '1'
    $r = RunSetup @('-Apply', '-AllowRunning')
    Check 'apply_rc0' ($r.code -eq 0) ("rc=" + $r.code + " " + $r.out)
    Check 'apply_says_applied' ($r.out -match 'APPLIED profile=' -and $r.out -match 'VERIFY job_profile=hermes-slave') $r.out
    Check 'apply_cloned_files' ((Test-Path (Join-Path $slave 'config.yaml')) -and (Test-Path (Join-Path $slave '.env')) -and
        (Test-Path (Join-Path $slave 'SOUL.md')) -and (Test-Path (Join-Path $slave 'profile.yaml')) -and
        (Test-Path (Join-Path $slave 'plugins\refusal-router\plugin.yaml')) -and (Test-Path (Join-Path $slave 'skills\s1\SKILL.md')) -and
        (Test-Path (Join-Path $slave 'memories\MEMORY.md'))) ''
    Check 'apply_skips_state_locks_cron_logs' (-not (Test-Path (Join-Path $slave 'state.db')) -and
        -not (Test-Path (Join-Path $slave 'gateway.lock')) -and -not (Test-Path (Join-Path $slave 'cron')) -and
        -not (Test-Path (Join-Path $slave 'logs')) -and -not (Test-Path (Join-Path $slave 'config.yaml.bak-20261216-guards'))) ''
    $b1 = FileBytes $wj
    $txt = [Text.Encoding]::UTF8.GetString($b1)
    $obj = $txt | ConvertFrom-Json
    Check 'apply_worker_json_no_bom' (-not ($b1[0] -eq 0xEF)) ''
    Check 'apply_worker_json_job_profile' ($obj.job_profile -eq 'hermes-slave') $txt
    Check 'apply_worker_json_keeps_keys' ($obj.hermes_home -eq 'C:\hermes\home' -and $obj.hermes_cmd[0] -eq 'C:\x\python.exe' -and
        $obj.env.PYTHONPATH -eq 'C:\hermes\payload\hermes-agent') $txt
    $bkDirs1 = @(Get-ChildItem -LiteralPath (Join-Path $hh 'backups') -Directory | Sort-Object Name)
    Check 'apply_backup_written' ($bkDirs1.Count -eq 1 -and (Test-Path (Join-Path $bkDirs1[0].FullName 'manifest.json')) -and
        (Test-Path (Join-Path $bkDirs1[0].FullName 'worker.json'))) ''
    $sha1 = (Get-FileHash -LiteralPath $wj -Algorithm SHA256).Hash

    # 2. idempotent second apply
    $r = RunSetup @('-Apply', '-AllowRunning')
    Check 'second_apply_rc0' ($r.code -eq 0 -and $r.out -match 'SLAVE-EXISTS') ("rc=" + $r.code + " " + $r.out)
    Check 'second_apply_no_change' ((Get-FileHash -LiteralPath $wj -Algorithm SHA256).Hash -eq $sha1 -and
        @(Get-ChildItem -LiteralPath (Join-Path $hh 'backups') -Directory).Count -eq 1) ''

    # 3. rollback dry run then real rollback
    $r = RunSetup @('-Rollback', '-DryRun')
    Check 'rollback_dryrun' ($r.code -eq 0 -and $r.out -match 'ROLLBACK-DRYRUN' -and (Test-Path -LiteralPath $slave)) $r.out
    $r = RunSetup @('-Rollback', '-RollbackStamp', $bkDirs1[0].Name.Substring('laptop-slave-'.Length))
    Check 'rollback_rc0' ($r.code -eq 0 -and $r.out -match 'ROLLBACK-OK') ("rc=" + $r.code + " " + $r.out)
    Check 'rollback_worker_json_exact' ((Get-FileHash -LiteralPath $wj -Algorithm SHA256).Hash -eq $sha0) ''
    Check 'rollback_profile_removed' (-not (Test-Path -LiteralPath $slave)) ''
    Check 'rollback_backup_kept' (Test-Path (Join-Path $bkDirs1[0].FullName 'manifest.json')) ''

    # 4. a foreign profile dir is refused and left untouched; rollback never deletes it
    New-Item -ItemType Directory -Path $slave -Force | Out-Null
    Set-Content -LiteralPath (Join-Path $slave 'keep.txt') -Value 'foreign' -Encoding ascii
    $r = RunSetup @('-Apply', '-AllowRunning')
    Check 'foreign_dir_refused' ($r.code -eq 2 -and $r.out -match 'SLAVE-REFUSED' -and (Test-Path (Join-Path $slave 'keep.txt'))) ("rc=" + $r.code + " " + $r.out)
    $r = RunSetup @('-Rollback', '-AllowRunning')
    Check 'rollback_keeps_foreign_dir' ($r.code -eq 2 -and (Test-Path (Join-Path $slave 'keep.txt')) -and $r.out -match 'refusing to delete' -and $r.out -notmatch 'ROLLBACK profile removed') ("rc=" + $r.code + " " + $r.out)
}
finally {
    Remove-Item Env:\HERMES_SLAVE_SETUP_TEST -ErrorAction SilentlyContinue
    if (Test-Path -LiteralPath $root) { Remove-Item -LiteralPath $root -Recurse -Force -ErrorAction SilentlyContinue }
    Check 'sandbox_cleaned' (-not (Test-Path -LiteralPath $root)) $root
}
if ($fails -eq 0) { Write-Output 'SELFTEST_ALL_PASS'; exit 0 }
Write-Output ("SELFTEST_FAILED count=" + $fails)
exit 1
