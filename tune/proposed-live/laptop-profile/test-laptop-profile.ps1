# test-laptop-profile.ps1 - R1-C C2 self-test for setup-laptop-slave-profile.ps1 (R2-CRED rework).
# Runs entirely on the NUC in a throw-away %TEMP% sandbox (fake HermesHome + fake HARD profile + fake worker.json).
# Never touches C:\hermes\home, C:\AI\device-router, the laptops or the live/test queues.
# Proves: dry run changes nothing; -Apply clones the right non-secret files/omits state.db+locks+cron+auth.json,
# links .env to HARD\.env without copying it (no credential values stored in the profile), sets job_profile and
# keeps the other worker.json keys (no BOM); a provider credential still resolves through the profile in a dry
# Hermes check (no network call); a second -Apply is idempotent; a foreign target dir or an old copied .env is
# refused; -Rollback restores worker.json byte-for-byte, removes the created profile, and leaves HARD\.env intact.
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
$sentKey = 'SENTINEL-DRYCHECK-KEY-123'
$sentKey2 = 'SENTINEL-DRYCHECK-GO-456'
$sentAuth = 'SENTINEL-DRYCHECK-AUTH-789'
$elevated = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
function Test-SymlinkCapable {
    $s = Join-Path $root ('symprobe-src-' + [guid]::NewGuid().ToString('N').Substring(0, 6) + '.txt')
    $t = Join-Path $root ('symprobe-dst-' + [guid]::NewGuid().ToString('N').Substring(0, 6) + '.txt')
    try {
        [IO.File]::WriteAllText($s, 'probe')
        New-Item -ItemType SymbolicLink -Path $t -Target $s -ErrorAction Stop | Out-Null
        return $true
    } catch { return $false }
    finally {
        Remove-Item -LiteralPath $t -Force -ErrorAction SilentlyContinue
        Remove-Item -LiteralPath $s -Force -ErrorAction SilentlyContinue
    }
}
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
function WriteText([string]$p, [string]$t) {
    [IO.File]::WriteAllText($p, $t, (New-Object System.Text.UTF8Encoding($false)))
}
function Test-Reparse([string]$p) {
    $it = Get-Item -LiteralPath $p -Force -ErrorAction SilentlyContinue
    if (-not $it) { return $false }
    return [bool]($it.Attributes -band [IO.FileAttributes]::ReparsePoint)
}
function Test-LinkToSource([string]$dstPath, [string]$srcPath) {
    if (-not (Test-Path -LiteralPath $dstPath -PathType Leaf)) { return $false }
    if (Test-Reparse $dstPath) {
        $it = Get-Item -LiteralPath $dstPath -Force
        $t = $null
        try { $t = $it.Target } catch { $t = $null }
        if ($t -is [array]) { $t = $t[0] }
        if (-not $t) { return $false }
        try {
            return ([IO.Path]::GetFullPath([string]$t).ToLowerInvariant() -eq [IO.Path]::GetFullPath($srcPath).ToLowerInvariant())
        } catch { return $false }
    }
    $exe = Join-Path $env:SystemRoot 'System32\fsutil.exe'
    if (-not (Test-Path -LiteralPath $exe)) { return $false }
    $want = ([IO.Path]::GetFullPath($srcPath).ToLowerInvariant() -replace '^[a-z]:', '')
    $lines = & $exe hardlink list $dstPath 2>$null
    if (-not $lines) { return $false }
    foreach ($l in @($lines)) {
        if (([string]$l).Trim().ToLowerInvariant().EndsWith($want)) { return $true }
    }
    return $false
}
function Find-HermesPayload {
    $cands = @()
    if ($env:HERMES_TEST_PAYLOAD_DIR) { $cands += $env:HERMES_TEST_PAYLOAD_DIR }
    foreach ($cmd in @(Get-Command hermes -All -ErrorAction SilentlyContinue)) {
        $s = [string]$cmd.Source
        if ($s -match '\\agent-payload\\bin\\hermes\.exe$') { $cands += ($s -replace '\\bin\\hermes\.exe$', '') }
    }
    $cands += 'C:\hermes\payload'
    # Direct path probe (listing C:\Program Files\WindowsApps is denied to non-admin PowerShell, direct subpaths work)
    if (-not ($cands | Where-Object { Test-Path -LiteralPath (Join-Path $_ 'hermes-agent\hermes_cli\env_loader.py') })) {
        $wa = 'C:\Program Files\WindowsApps'
        try {
            $dirs = @(Get-ChildItem -LiteralPath $wa -Directory -Filter 'NousResearchInc.HermesAgent*' -ErrorAction Stop | Sort-Object Name -Descending)
            foreach ($d in $dirs) { $cands += (Join-Path $d.FullName 'app\resources\agent-payload') }
        } catch { }
    }
    foreach ($c in $cands) {
        if ((Test-Path -LiteralPath (Join-Path $c 'hermes-agent\hermes_cli\env_loader.py')) -and
            (Test-Path -LiteralPath (Join-Path $c 'venv\Lib\site-packages'))) {
            # Prefer a launchable interpreter on PATH (system Python runs the payload modules + its site-packages;
            # the payload's bundled python.exe under WindowsApps is refused by PowerShell with Access denied).
            $sysPy = @(Get-Command python -ErrorAction SilentlyContinue | Where-Object { $_.Source -and $_.Source -notmatch 'WindowsApps' })
            if ($sysPy.Count -gt 0 -and (Test-Path -LiteralPath $sysPy[0].Source -PathType Leaf)) {
                return @{ payload = $c; python = [string]$sysPy[0].Source }
            }
            $pys = @()
            $tools = Join-Path $c 'tools'
            if (Test-Path -LiteralPath $tools) {
                $tdirs = @(Get-ChildItem -LiteralPath $tools -Directory -Filter 'python-*' -ErrorAction SilentlyContinue | Sort-Object Name -Descending)
                foreach ($td in $tdirs) { $pys += (Join-Path $td.FullName 'python.exe') }
            }
            $pys += (Join-Path $c 'venv\Scripts\python.exe')
            foreach ($p in $pys) {
                if (Test-Path -LiteralPath $p -PathType Leaf) { return @{ payload = $c; python = $p } }
            }
        }
    }
    return $null
}

try {
    $symCapable = Test-SymlinkCapable
    New-Item -ItemType Directory -Path (Join-Path $hard 'plugins\refusal-router'), (Join-Path $hard 'skills\s1'),
        (Join-Path $hard 'memories'), (Join-Path $hard 'cron'), (Join-Path $hard 'logs') -Force | Out-Null
    $cfgYaml = "model:`n  provider: custom:openkodo`n  default: deepseek-v4.1-flash-1214`n  api_mode: chat_completions`nproviders:`n  openkodo:`n    base_url: https://api.openkodo.ai/v1`n    api_mode: chat_completions`n    key_env: OPENKODO_API_KEY`n"
    WriteText (Join-Path $hard 'config.yaml') $cfgYaml
    $hardEnvText = "OPENKODO_API_KEY=$sentKey`r`nOPENCODE_GO_API_KEY=$sentKey2`r`n"
    WriteText (Join-Path $hard '.env') $hardEnvText
    $hardAuthText = '{"version":1,"providers":{"nous":{"token":"' + $sentAuth + '"}}}'
    WriteText (Join-Path $hard 'auth.json') $hardAuthText
    Set-Content -LiteralPath (Join-Path $hard 'SOUL.md') -Value '# soul' -Encoding ascii
    Set-Content -LiteralPath (Join-Path $hard 'plugins\refusal-router\plugin.yaml') -Value 'name: refusal-router' -Encoding ascii
    Set-Content -LiteralPath (Join-Path $hard 'skills\s1\SKILL.md') -Value '# skill' -Encoding ascii
    Set-Content -LiteralPath (Join-Path $hard 'memories\MEMORY.md') -Value '# memory' -Encoding ascii
    Set-Content -LiteralPath (Join-Path $hard 'cron\jobs.json') -Value '[]' -Encoding ascii
    Set-Content -LiteralPath (Join-Path $hard 'logs\x.log') -Value 'x' -Encoding ascii
    Set-Content -LiteralPath (Join-Path $hard 'state.db') -Value 'fake-db' -Encoding ascii
    Set-Content -LiteralPath (Join-Path $hard 'gateway.lock') -Value 'lock' -Encoding ascii
    Set-Content -LiteralPath (Join-Path $hard 'config.yaml.bak-20261216-guards') -Value 'old' -Encoding ascii
    $hardEnvBytes0 = FileBytes (Join-Path $hard '.env')
    $hardEnvSha0 = (Get-FileHash -LiteralPath (Join-Path $hard '.env') -Algorithm SHA256).Hash
    $hardAuthSha0 = (Get-FileHash -LiteralPath (Join-Path $hard 'auth.json') -Algorithm SHA256).Hash
    $wjJson = '{"env":{"PYTHONPATH":"C:\\hermes\\payload\\hermes-agent"},"hermes_home":"C:\\hermes\\home","hermes_cmd":["C:\\x\\python.exe","-m","hermes_cli.main"]}'
    WriteText $wj $wjJson
    $sha0 = (Get-FileHash -LiteralPath $wj -Algorithm SHA256).Hash

    # 0. fresh dry run
    $r = RunSetup @()
    Check 'dryrun_rc0' ($r.code -eq 0) ("rc=" + $r.code + " " + $r.out)
    Check 'dryrun_says_whatif' ($r.out -match 'WHATIF clone' -and $r.out -match 'SLAVE-DRYRUN') $r.out
    Check 'dryrun_source_env_stable' ($r.out -match 'source_env_hermes_stable=True') $r.out
    Check 'dryrun_plans_env_link_no_copy' ($r.out -match 'link \.env ->' -and $r.out -match 'no copy' -and $r.out -notmatch 'file \.env') $r.out
    Check 'dryrun_no_profile' (-not (Test-Path -LiteralPath $slave)) ''
    Check 'dryrun_worker_json_untouched' ((Get-FileHash -LiteralPath $wj -Algorithm SHA256).Hash -eq $sha0) ''
    Check 'dryrun_no_backup' (-not (Test-Path -LiteralPath (Join-Path $hh 'backups'))) ''
    Check 'dryrun_default_mode_prefers_symlink' ($r.out -match 'env_link_mode=Auto' -and $r.out -match 'env_link_effective=symlink' -and
        $r.out -match ('elevated=' + $elevated)) $r.out
    if (-not $elevated) {
        Check 'dryrun_not_elevated_warns_symlink_hint' ($r.out -match 'WHATIF WARN env_link mode Auto prefers a symlink' -and
            $r.out -match 'Hardlink' -and $r.out -match 'key rotation must re-link') $r.out
    } else {
        Check 'dryrun_elevated_no_symlink_warn' ($r.out -notmatch 'WHATIF WARN env_link mode') $r.out
    }

    # 1. apply (explicit hardlink fallback here so the sandbox works on an unelevated NUC session; warning required)
    $env:HERMES_SLAVE_SETUP_TEST = '1'
    $r = RunSetup @('-Apply', '-AllowRunning', '-EnvLinkMode', 'Hardlink')
    Check 'apply_rc0' ($r.code -eq 0) ("rc=" + $r.code + " " + $r.out)
    Check 'apply_hardlink_explicit_warning' ($r.out -match 'WARNING env_link=hardlink \(explicit fallback\)' -and $r.out -match 'key rotation must re-link') $r.out
    Check 'apply_says_applied' ($r.out -match 'APPLIED profile=' -and $r.out -match 'VERIFY job_profile=hermes-slave') $r.out
    Check 'apply_cloned_files' ((Test-Path (Join-Path $slave 'config.yaml')) -and
        (Test-Path (Join-Path $slave 'SOUL.md')) -and (Test-Path (Join-Path $slave 'profile.yaml')) -and
        (Test-Path (Join-Path $slave 'plugins\refusal-router\plugin.yaml')) -and (Test-Path (Join-Path $slave 'skills\s1\SKILL.md')) -and
        (Test-Path (Join-Path $slave 'memories\MEMORY.md'))) ''
    Check 'apply_skips_state_locks_cron_logs' (-not (Test-Path (Join-Path $slave 'state.db')) -and
        -not (Test-Path (Join-Path $slave 'gateway.lock')) -and -not (Test-Path (Join-Path $slave 'cron')) -and
        -not (Test-Path (Join-Path $slave 'logs')) -and -not (Test-Path (Join-Path $slave 'config.yaml.bak-20261216-guards'))) ''
    # R2-CRED: .env is a link to HARD\.env (no copy), no auth.json, no credential values stored in the profile
    $dstEnv = Join-Path $slave '.env'
    $envLinked = Test-LinkToSource $dstEnv (Join-Path $hard '.env')
    $envReparse = Test-Reparse $dstEnv
    Check 'apply_env_is_link_to_HARD_not_a_copy' $envLinked ("linked=" + $envLinked + " reparse=" + $envReparse + " " + $r.out)
    Check 'apply_env_copy_absent_verify' ($r.out -match 'env_link=(symlink|hardlink)' -and $r.out -match 'env_link_ok=True' -and $r.out -match 'env_copy_absent=True') $r.out
    Check 'apply_auth_json_not_copied' ((-not (Test-Path -LiteralPath (Join-Path $slave 'auth.json'))) -and ($r.out -match 'auth_json_absent=True')) $r.out
    $leaks = @()
    $secretNames = @()
    foreach ($f in @(Get-ChildItem -LiteralPath $slave -Recurse -Force -ErrorAction SilentlyContinue | Where-Object { -not $_.PSIsContainer })) {
        if ($f.FullName -eq $dstEnv) { continue }
        if ($f.Attributes -band [IO.FileAttributes]::ReparsePoint) { continue }
        if ($f.Name -match '^(auth\.json|\.op\.env|credentials(\..*)?)$') { $secretNames += $f.FullName }
        $t = [IO.File]::ReadAllText($f.FullName)
        if ($t.Contains($sentKey) -or $t.Contains($sentKey2) -or $t.Contains($sentAuth)) { $leaks += $f.FullName }
    }
    Check 'apply_no_credential_values_copied' ($leaks.Count -eq 0) ($leaks -join ',')
    Check 'apply_no_auth_secret_files_in_profile' ($secretNames.Count -eq 0) ($secretNames -join ',')
    Check 'apply_source_env_unchanged' ((Get-FileHash -LiteralPath (Join-Path $hard '.env') -Algorithm SHA256).Hash -eq $hardEnvSha0) ''
    $b1 = FileBytes $wj
    $txt = [Text.Encoding]::UTF8.GetString($b1)
    $obj = $txt | ConvertFrom-Json
    Check 'apply_worker_json_no_bom' (-not ($b1[0] -eq 0xEF)) ''
    Check 'apply_worker_json_job_profile' ($obj.job_profile -eq 'hermes-slave') $txt
    Check 'apply_worker_json_keeps_keys' ($obj.hermes_home -eq 'C:\hermes\home' -and $obj.hermes_cmd[0] -eq 'C:\x\python.exe' -and
        $obj.env.PYTHONPATH -eq 'C:\hermes\payload\hermes-agent') $txt
    $bkDirs1 = @(Get-ChildItem -LiteralPath (Join-Path $hh 'backups') -Directory | Sort-Object Name)
    $man1 = ([IO.File]::ReadAllText((Join-Path $bkDirs1[0].FullName 'manifest.json')) | ConvertFrom-Json)
    Check 'apply_backup_written' ($bkDirs1.Count -eq 1 -and (Test-Path (Join-Path $bkDirs1[0].FullName 'manifest.json')) -and
        (Test-Path (Join-Path $bkDirs1[0].FullName 'worker.json'))) ''
    $bkLeak = $false
    foreach ($f in @(Get-ChildItem -LiteralPath $bkDirs1[0].FullName -Recurse -Force | Where-Object { -not $_.PSIsContainer })) {
        $t = [IO.File]::ReadAllText($f.FullName)
        if ($t.Contains($sentKey) -or $t.Contains($sentKey2) -or $t.Contains($sentAuth)) { $bkLeak = $true }
    }
    Check 'apply_backup_contains_no_secret_values' (-not $bkLeak) ''
    Check 'apply_manifest_env_link_only' ($man1.env_copied -eq $false -and (@('symlink', 'hardlink') -contains [string]$man1.env_link_mode) -and
        $man1.hardlink_key_rotation_relink_required -eq ($man1.env_link_mode -eq 'hardlink')) ("mode=" + $man1.env_link_mode + " copied=" + $man1.env_copied)
    Check 'apply_hardlink_manifest_flag' ($man1.env_link_mode -eq 'hardlink' -and $man1.hardlink_key_rotation_relink_required -eq $true) ("mode=" + $man1.env_link_mode)
    $marker1 = ([IO.File]::ReadAllText((Join-Path $slave '.tune-r1c-profile.json')) | ConvertFrom-Json)
    $markerText = [IO.File]::ReadAllText((Join-Path $slave '.tune-r1c-profile.json'))
    Check 'apply_marker_env_link_no_secret' ($marker1.schema -eq 'hermes-laptop-slave-profile/2' -and $marker1.env_link.copied -eq $false -and
        (@('symlink', 'hardlink') -contains [string]$marker1.env_link.mode) -and $marker1.env_link.target -match 'profiles\\HARD\\\.env$' -and
        $marker1.env_link.key_rotation_relink_required -eq ($marker1.env_link.mode -eq 'hardlink') -and
        -not ($markerText.Contains($sentKey) -or $markerText.Contains($sentKey2) -or $markerText.Contains($sentAuth))) $markerText
    $sha1 = (Get-FileHash -LiteralPath $wj -Algorithm SHA256).Hash

    # 1b. dry provider resolution through the profile (real Hermes loader + auth code, NO network call)
    $found = Find-HermesPayload
    Check 'drycheck_payload_found' ($null -ne $found) 'Hermes payload/python not found (set HERMES_TEST_PAYLOAD_DIR)'
    if ($null -ne $found) {
        $dryScript = Join-Path $root 'drycheck.py'
        $dryCode = @"
import sys, os
base = r"$($found.payload)"
sys.path.insert(0, os.path.join(base, "hermes-agent"))
sys.path.insert(0, os.path.join(base, "venv", "Lib", "site-packages"))
os.environ["HERMES_HOME"] = os.environ["SANDBOX_ROOT"]
from hermes_cli.profiles import resolve_profile_env
prof = resolve_profile_env("hermes-slave")
os.environ["HERMES_HOME"] = prof
from hermes_cli.env_loader import load_hermes_dotenv
loaded = load_hermes_dotenv()
print("DRYCHECK loaded_in_profile=" + str(any(str(p).replace("\\", "/").endswith("profiles/hermes-slave/.env") for p in loaded)))
from hermes_cli.config import get_env_value_prefer_dotenv, load_config
val = get_env_value_prefer_dotenv("OPENKODO_API_KEY")
print("DRYCHECK key_matches_sentinel=" + str(val == "$sentKey"))
cfg = load_config() or {}
m = cfg.get("model") or {}
print("DRYCHECK model_provider=" + str(m.get("provider")))
print("DRYCHECK model_default=" + str(m.get("default")))
from hermes_cli.auth_declared_providers import resolve_declared_api_key_provider
r = resolve_declared_api_key_provider("openkodo")
print("DRYCHECK provider_key_matches=" + str(r.get("api_key") == "$sentKey"))
print("DRYCHECK provider_source=" + str(r.get("source")))
print("DRYCHECK base_url=" + str(r.get("base_url")))
"@
        WriteText $dryScript $dryCode
        $env:SANDBOX_ROOT = $hh
        $dryOut = ''
        try { $dryOut = (& $found.python $dryScript 2>&1 | Out-String) }
        finally { Remove-Item Env:\SANDBOX_ROOT -ErrorAction SilentlyContinue }
        Check 'drycheck_loads_profile_env_through_link' ($dryOut -match 'DRYCHECK loaded_in_profile=True' -and $dryOut -match 'DRYCHECK key_matches_sentinel=True') $dryOut
        Check 'drycheck_provider_resolves_key' ($dryOut -match 'DRYCHECK model_provider=custom:openkodo' -and $dryOut -match 'DRYCHECK model_default=deepseek-v4.1-flash-1214' -and $dryOut -match 'DRYCHECK provider_key_matches=True' -and $dryOut -match 'DRYCHECK provider_source=OPENKODO_API_KEY' -and $dryOut -match 'DRYCHECK base_url=https://api.openkodo.ai/v1') $dryOut
        Check 'drycheck_no_real_call' ($dryOut -notmatch 'api_calls|401|403|429|timeout') $dryOut
        Check 'drycheck_source_env_unchanged' ((Get-FileHash -LiteralPath (Join-Path $hard '.env') -Algorithm SHA256).Hash -eq $hardEnvSha0) ''
    }

    # 2. idempotent second apply
    $r = RunSetup @('-Apply', '-AllowRunning')
    Check 'second_apply_rc0' ($r.code -eq 0 -and $r.out -match 'SLAVE-EXISTS') ("rc=" + $r.code + " " + $r.out)
    Check 'second_apply_env_link_ok' ($r.out -match 'env_link_ok=True' -and $r.out -match 'env_copy_absent=True' -and $r.out -match 'auth_json_absent=True') $r.out
    Check 'second_apply_hardlink_warns_relink' ($r.out -match 'WARNING env_link=hardlink' -and $r.out -match 'key rotation must re-link') $r.out
    Check 'second_apply_no_change' ((Get-FileHash -LiteralPath $wj -Algorithm SHA256).Hash -eq $sha1 -and
        @(Get-ChildItem -LiteralPath (Join-Path $hh 'backups') -Directory).Count -eq 1 -and
        (Test-LinkToSource $dstEnv (Join-Path $hard '.env'))) ''

    # 3. rollback dry run then real rollback
    $r = RunSetup @('-Rollback', '-DryRun')
    Check 'rollback_dryrun' ($r.code -eq 0 -and $r.out -match 'ROLLBACK-DRYRUN' -and (Test-Path -LiteralPath $slave)) $r.out
    $r = RunSetup @('-Rollback', '-RollbackStamp', $bkDirs1[0].Name.Substring('laptop-slave-'.Length))
    Check 'rollback_rc0' ($r.code -eq 0 -and $r.out -match 'ROLLBACK-OK') ("rc=" + $r.code + " " + $r.out)
    Check 'rollback_worker_json_exact' ((Get-FileHash -LiteralPath $wj -Algorithm SHA256).Hash -eq $sha0) ''
    Check 'rollback_profile_removed' (-not (Test-Path -LiteralPath $slave)) ''
    Check 'rollback_keeps_source_env' ((Test-Path -LiteralPath (Join-Path $hard '.env')) -and
        ((Get-FileHash -LiteralPath (Join-Path $hard '.env') -Algorithm SHA256).Hash -eq $hardEnvSha0) -and
        ((Get-FileHash -LiteralPath (Join-Path $hard 'auth.json') -Algorithm SHA256).Hash -eq $hardAuthSha0)) ''
    Check 'rollback_backup_kept' (Test-Path (Join-Path $bkDirs1[0].FullName 'manifest.json')) ''

    # 4. a foreign profile dir is refused and left untouched; rollback never deletes it
    New-Item -ItemType Directory -Path $slave -Force | Out-Null
    Set-Content -LiteralPath (Join-Path $slave 'keep.txt') -Value 'foreign' -Encoding ascii
    $r = RunSetup @('-Apply', '-AllowRunning')
    Check 'foreign_dir_refused' ($r.code -eq 2 -and $r.out -match 'SLAVE-REFUSED' -and (Test-Path (Join-Path $slave 'keep.txt'))) ("rc=" + $r.code + " " + $r.out)
    $r = RunSetup @('-Rollback', '-AllowRunning')
    Check 'rollback_keeps_foreign_dir' ($r.code -eq 2 -and (Test-Path (Join-Path $slave 'keep.txt')) -and $r.out -match 'refusing to delete' -and $r.out -notmatch 'ROLLBACK profile removed') ("rc=" + $r.code + " " + $r.out)
    Remove-Item -LiteralPath $slave -Recurse -Force

    # 5. forced Hardlink mode works and rollback still leaves HARD\.env intact
    Start-Sleep -Milliseconds 1100
    $r = RunSetup @('-Apply', '-AllowRunning', '-EnvLinkMode', 'Hardlink')
    Check 'hardlink_mode_apply' ($r.code -eq 0 -and $r.out -match 'env_link=hardlink' -and $r.out -match 'env_link_ok=True' -and
        $r.out -match 'key rotation must re-link' -and
        (Test-LinkToSource $dstEnv (Join-Path $hard '.env'))) ("rc=" + $r.code + " " + $r.out)
    $stampH = ''
    if ($r.out -match 'STAMP=([0-9-]+)') { $stampH = $Matches[1] }
    $r = RunSetup @('-Rollback', '-RollbackStamp', $stampH)
    Check 'hardlink_rollback_keeps_source_env' ($r.code -eq 0 -and $r.out -match 'ROLLBACK-OK' -and
        ((Get-FileHash -LiteralPath (Join-Path $hard '.env') -Algorithm SHA256).Hash -eq $hardEnvSha0) -and
        ((Get-FileHash -LiteralPath $wj -Algorithm SHA256).Hash -eq $sha0) -and -not (Test-Path -LiteralPath $slave)) ("rc=" + $r.code + " " + $r.out)

    # 5b. default Auto mode: symlink when this host can create one (elevated/Developer Mode), otherwise refuses cleanly
    # and never silently falls back to a hardlink; refusal names the explicit -EnvLinkMode Hardlink fallback.
    Start-Sleep -Milliseconds 1100
    $r = RunSetup @('-Apply', '-AllowRunning')
    if ($symCapable) {
        Check 'auto_default_uses_symlink' ($r.code -eq 0 -and $r.out -match 'env_link=symlink' -and $r.out -match 'env_link_ok=True' -and
            (Test-Reparse $dstEnv) -and (Test-LinkToSource $dstEnv (Join-Path $hard '.env'))) ("rc=" + $r.code + " " + $r.out)
        $stampA = ''
        if ($r.out -match 'STAMP=([0-9-]+)') { $stampA = $Matches[1] }
        $r = RunSetup @('-Rollback', '-RollbackStamp', $stampA)
        Check 'auto_symlink_rollback_ok' ($r.code -eq 0 -and $r.out -match 'ROLLBACK-OK' -and -not (Test-Path -LiteralPath $slave) -and
            ((Get-FileHash -LiteralPath (Join-Path $hard '.env') -Algorithm SHA256).Hash -eq $hardEnvSha0) -and
            ((Get-FileHash -LiteralPath $wj -Algorithm SHA256).Hash -eq $sha0)) ("rc=" + $r.code + " " + $r.out)
    } else {
        Check 'auto_default_symlink_refused_no_silent_hardlink' ($r.code -eq 2 -and $r.out -match 'SLAVE-REFUSED' -and $r.out -match 'env link failed' -and
            $r.out -match 'pass -EnvLinkMode Hardlink explicitly' -and $r.out -match 'key rotation must re-link' -and
            -not (Test-Path -LiteralPath $slave) -and ((Get-FileHash -LiteralPath $wj -Algorithm SHA256).Hash -eq $sha0)) ("rc=" + $r.code + " " + $r.out)
    }

    # 6. forced Symlink mode: succeeds if the session has the privilege, otherwise refuses cleanly with no profile/worker change
    Start-Sleep -Milliseconds 1100
    $r = RunSetup @('-Apply', '-AllowRunning', '-EnvLinkMode', 'Symlink')
    $symOk = ($r.code -eq 0 -and $r.out -match 'env_link=symlink' -and $r.out -match 'env_link_ok=True' -and (Test-LinkToSource $dstEnv (Join-Path $hard '.env')))
    $symRefused = ($r.code -eq 2 -and $r.out -match 'SLAVE-REFUSED' -and $r.out -match 'env link failed' -and $r.out -match 'Hardlink' -and
        -not (Test-Path -LiteralPath $slave) -and ((Get-FileHash -LiteralPath $wj -Algorithm SHA256).Hash -eq $sha0))
    Check 'symlink_mode_link_or_clean_refusal' ($symOk -or $symRefused) ("rc=" + $r.code + " " + $r.out)
    Check 'symlink_mode_matches_host_capability' ($(if ($symCapable) { $symOk } else { $symRefused })) ("symCapable=" + $symCapable + " rc=" + $r.code + " " + $r.out)
    if ($symOk) {
        $stampS = ''
        if ($r.out -match 'STAMP=([0-9-]+)') { $stampS = $Matches[1] }
        $r = RunSetup @('-Rollback', '-RollbackStamp', $stampS)
        Check 'symlink_rollback_keeps_source_env' ($r.code -eq 0 -and $r.out -match 'ROLLBACK-OK' -and
            ((Get-FileHash -LiteralPath (Join-Path $hard '.env') -Algorithm SHA256).Hash -eq $hardEnvSha0) -and -not (Test-Path -LiteralPath $slave)) ("rc=" + $r.code + " " + $r.out)
    }

    # 7. an old-style profile with a copied .env is refused (never treated as idempotent-ok)
    New-Item -ItemType Directory -Path $slave -Force | Out-Null
    WriteText (Join-Path $slave 'config.yaml') $cfgYaml
    Copy-Item -LiteralPath (Join-Path $hard '.env') -Destination (Join-Path $slave '.env') -Force
    WriteText (Join-Path $slave '.tune-r1c-profile.json') '{"schema":"hermes-laptop-slave-profile/1"}'
    $wjCopied = '{"job_profile":"hermes-slave","hermes_home":"C:\\hermes\\home","hermes_cmd":["C:\\x\\python.exe"]}'
    WriteText $wj $wjCopied
    $shaCopied = (Get-FileHash -LiteralPath $wj -Algorithm SHA256).Hash
    $r = RunSetup @('-Apply', '-AllowRunning')
    Check 'old_copied_env_profile_refused' ($r.code -eq 2 -and $r.out -match 'SLAVE-REFUSED' -and $r.out -match 'not a link' -and
        (Test-Path (Join-Path $slave '.env')) -and ((Get-FileHash -LiteralPath $wj -Algorithm SHA256).Hash -eq $shaCopied)) ("rc=" + $r.code + " " + $r.out)

    # 7b. copied .env in a created profile whose worker.json has no job_profile is refused too (not silently replaced/deleted)
    $wjNoJp = '{"hermes_home":"C:\\hermes\\home","hermes_cmd":["C:\\x\\python.exe"]}'
    WriteText $wj $wjNoJp
    $shaNoJp = (Get-FileHash -LiteralPath $wj -Algorithm SHA256).Hash
    $copyShaBefore = (Get-FileHash -LiteralPath (Join-Path $slave '.env') -Algorithm SHA256).Hash
    $r = RunSetup @('-Apply', '-AllowRunning')
    Check 'old_copied_env_no_job_profile_refused' ($r.code -eq 2 -and $r.out -match 'SLAVE-REFUSED' -and $r.out -match 'not a link' -and
        (Test-Path (Join-Path $slave '.env')) -and ((Get-FileHash -LiteralPath (Join-Path $slave '.env') -Algorithm SHA256).Hash -eq $copyShaBefore) -and
        ((Get-FileHash -LiteralPath $wj -Algorithm SHA256).Hash -eq $shaNoJp)) ("rc=" + $r.code + " " + $r.out)

    # 8. a source .env Hermes would rewrite on load (trailing spaces) is refused; a link would become a copy
    Remove-Item -LiteralPath $slave -Recurse -Force
    WriteText $wj $wjJson
    $bkCountBefore = @(Get-ChildItem -LiteralPath (Join-Path $hh 'backups') -Directory).Count
    WriteText (Join-Path $hard '.env') ("OPENKODO_API_KEY=$sentKey   `r`nOPENCODE_GO_API_KEY=$sentKey2`r`n")
    $r = RunSetup @('-Apply', '-AllowRunning')
    Check 'unstable_source_env_refused' ($r.code -eq 2 -and $r.out -match 'SLAVE-REFUSED' -and $r.out -match 'Hermes-normalized' -and
        -not (Test-Path -LiteralPath $slave) -and ((Get-FileHash -LiteralPath $wj -Algorithm SHA256).Hash -eq $sha0) -and
        (@(Get-ChildItem -LiteralPath (Join-Path $hh 'backups') -Directory).Count -eq $bkCountBefore)) ("rc=" + $r.code + " " + $r.out)

    # 9. R3-CRED blocking regressions: existing source/stable/link required on every -Apply path
    WriteText (Join-Path $hard '.env') $hardEnvText
    Remove-Item -LiteralPath $slave -Recurse -Force -ErrorAction SilentlyContinue
    WriteText $wj $wjJson
    $r = RunSetup @('-Apply', '-AllowRunning', '-EnvLinkMode', 'Hardlink')
    Check 'r3_reapply_rc0' ($r.code -eq 0 -and $r.out -match 'APPLIED profile=') ("rc=" + $r.code + " " + $r.out)
    $shaR3 = (Get-FileHash -LiteralPath $wj -Algorithm SHA256).Hash
    $bkR3 = @(Get-ChildItem -LiteralPath (Join-Path $hh 'backups') -Directory).Count

    # 9a. idempotent re-run: exit 0, SLAVE-EXISTS, link verified, no changes
    $r = RunSetup @('-Apply', '-AllowRunning')
    Check 'r3_idempotent_rerun_ok' ($r.code -eq 0 -and $r.out -match 'SLAVE-EXISTS' -and $r.out -match 'env_link=(symlink|hardlink)' -and $r.out -match 'env_link_ok=True' -and
        ((Get-FileHash -LiteralPath $wj -Algorithm SHA256).Hash -eq $shaR3) -and
        (@(Get-ChildItem -LiteralPath (Join-Path $hh 'backups') -Directory).Count -eq $bkR3) -and
        (Test-LinkToSource (Join-Path $slave '.env') (Join-Path $hard '.env'))) ("rc=" + $r.code + " " + $r.out)

    # 9b. unstable existing profile: idempotent path must ALSO run the unstable-source refusal (no SLAVE-EXISTS ok)
    WriteText (Join-Path $hard '.env') ("OPENKODO_API_KEY=$sentKey   `r`nOPENCODE_GO_API_KEY=$sentKey2`r`n")
    $r = RunSetup @('-Apply', '-AllowRunning')
    Check 'r3_unstable_existing_profile_refused' ($r.code -eq 2 -and $r.out -match 'SLAVE-REFUSED' -and $r.out -match 'Hermes-normalized' -and
        $r.out -notmatch 'SLAVE-EXISTS' -and ((Get-FileHash -LiteralPath $wj -Algorithm SHA256).Hash -eq $shaR3) -and
        (@(Get-ChildItem -LiteralPath (Join-Path $hh 'backups') -Directory).Count -eq $bkR3) -and
        (Test-Path -LiteralPath (Join-Path $slave 'config.yaml'))) ("rc=" + $r.code + " " + $r.out)
    WriteText (Join-Path $hard '.env') $hardEnvText
    $r = RunSetup @('-Apply', '-AllowRunning')
    Check 'r3_idempotent_after_restore_ok' ($r.code -eq 0 -and $r.out -match 'SLAVE-EXISTS') ("rc=" + $r.code + " " + $r.out)

    # A valid link alone cannot authorize a re-apply onto a partial profile.
    WriteText $wj $wjNoJp
    $r = RunSetup @('-Apply', '-AllowRunning')
    Check 'partial_worker_refused' ($r.code -eq 2 -and $r.out -match '-Rollback' -and
        ((Get-FileHash -LiteralPath $wj -Algorithm SHA256).Hash -eq $shaNoJp)) $r.out
    WriteText $wj $wjCopied
    Remove-Item -LiteralPath (Join-Path $slave 'profile.yaml') -Force
    $r = RunSetup @('-Apply', '-AllowRunning')
    Check 'partial_profile_refused' ($r.code -eq 2 -and $r.out -match '-Rollback' -and
        -not (Test-Path -LiteralPath (Join-Path $slave 'profile.yaml'))) $r.out
    $shaR3 = (Get-FileHash -LiteralPath $wj -Algorithm SHA256).Hash

    # 9c. copied .env in an existing complete profile refused (never silently replaced/kept)
    $dstEnvR3 = Join-Path $slave '.env'
    if (Test-Reparse $dstEnvR3) { [IO.File]::Delete($dstEnvR3) } else { Remove-Item -LiteralPath $dstEnvR3 -Force }
    Copy-Item -LiteralPath (Join-Path $hard '.env') -Destination $dstEnvR3 -Force
    $copyShaR3 = (Get-FileHash -LiteralPath $dstEnvR3 -Algorithm SHA256).Hash
    $r = RunSetup @('-Apply', '-AllowRunning')
    Check 'r3_existing_copied_env_refused' ($r.code -eq 2 -and $r.out -match 'SLAVE-REFUSED' -and $r.out -match 'not a link' -and
        $r.out -notmatch 'SLAVE-EXISTS' -and ((Get-FileHash -LiteralPath $wj -Algorithm SHA256).Hash -eq $shaR3) -and
        ((Get-FileHash -LiteralPath $dstEnvR3 -Algorithm SHA256).Hash -eq $copyShaR3)) ("rc=" + $r.code + " " + $r.out)

    # 9d. both .env files absent on an existing profile must NOT be ok=SLAVE-EXISTS
    WriteText (Join-Path $hard '.env') $hardEnvText
    Remove-Item -LiteralPath $slave -Recurse -Force
    WriteText $wj $wjJson
    $r = RunSetup @('-Apply', '-AllowRunning', '-EnvLinkMode', 'Hardlink')
    Check 'r3_rebuild_profile_rc0' ($r.code -eq 0 -and $r.out -match 'APPLIED profile=') ("rc=" + $r.code + " " + $r.out)
    $shaR3b = (Get-FileHash -LiteralPath $wj -Algorithm SHA256).Hash
    $hardEnvHold = Join-Path $root 'hard-env-hold.txt'
    Remove-Item -LiteralPath (Join-Path $slave '.env') -Force
    Move-Item -LiteralPath (Join-Path $hard '.env') -Destination $hardEnvHold -Force
    $r = RunSetup @('-Apply', '-AllowRunning')
    Check 'r3_both_env_absent_idempotent_refused' ($r.code -eq 2 -and $r.out -match 'SLAVE-REFUSED' -and $r.out -notmatch 'SLAVE-EXISTS' -and
        $r.out -match 'missing' -and ((Get-FileHash -LiteralPath $wj -Algorithm SHA256).Hash -eq $shaR3b)) ("rc=" + $r.code + " " + $r.out)

    # 9e. missing source: dry run warns, -Apply refuses non-zero, nothing created/changed
    Remove-Item -LiteralPath (Join-Path $slave '.env') -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $slave -Recurse -Force -ErrorAction SilentlyContinue
    WriteText $wj $wjJson
    $shaNoSrc = (Get-FileHash -LiteralPath $wj -Algorithm SHA256).Hash
    $bkNoSrc = @(Get-ChildItem -LiteralPath (Join-Path $hh 'backups') -Directory).Count
    $r = RunSetup @()
    Check 'r3_missing_source_dryrun_warns' ($r.code -eq 0 -and $r.out -match 'WHATIF WARN source \.env is missing' -and $r.out -match 'source_env_present=False' -and
        -not (Test-Path -LiteralPath $slave)) ("rc=" + $r.code + " " + $r.out)
    $r = RunSetup @('-Apply', '-AllowRunning')
    Check 'r3_missing_source_refused' ($r.code -eq 2 -and $r.out -match 'SLAVE-REFUSED' -and $r.out -match 'source \.env is missing' -and
        -not (Test-Path -LiteralPath $slave) -and ((Get-FileHash -LiteralPath $wj -Algorithm SHA256).Hash -eq $shaNoSrc) -and
        (@(Get-ChildItem -LiteralPath (Join-Path $hh 'backups') -Directory).Count -eq $bkNoSrc)) ("rc=" + $r.code + " " + $r.out)
    Move-Item -LiteralPath $hardEnvHold -Destination (Join-Path $hard '.env') -Force

    # 10. R3-CRED: secret scan of the clone set (config.yaml, plugins/, hooks/) by file name and key name;
    # values are never printed; env-reference keys (key_env, *_env) are allowed; platforms is dropped.
    $scanSent = 'SCAN-SECRET-SENTINEL-999'
    $shaScan = (Get-FileHash -LiteralPath $wj -Algorithm SHA256).Hash
    $bkScan = @(Get-ChildItem -LiteralPath (Join-Path $hh 'backups') -Directory).Count
    $cfgPath = Join-Path $hard 'config.yaml'
    $cfgOrig = [IO.File]::ReadAllText($cfgPath)
    [IO.File]::AppendAllText($cfgPath, ("api_key: " + $scanSent + "`n"))
    $r = RunSetup @()
    Check 'secret_scan_dryrun_warns_config_api_key' ($r.code -eq 0 -and $r.out -match 'WHATIF WARN embedded secret material' -and
        $r.out -match 'config\.yaml line \d+ key=api_key' -and -not $r.out.Contains($scanSent)) $r.out
    $r = RunSetup @('-Apply', '-AllowRunning', '-EnvLinkMode', 'Hardlink')
    Check 'secret_scan_config_api_key_refused' ($r.code -eq 2 -and $r.out -match 'SLAVE-REFUSED' -and $r.out -match 'embedded secret material' -and
        $r.out -match 'config\.yaml line \d+ key=api_key' -and -not $r.out.Contains($scanSent) -and -not (Test-Path -LiteralPath $slave) -and
        ((Get-FileHash -LiteralPath $wj -Algorithm SHA256).Hash -eq $shaScan) -and
        (@(Get-ChildItem -LiteralPath (Join-Path $hh 'backups') -Directory).Count -eq $bkScan)) ("rc=" + $r.code + " " + $r.out)
    [IO.File]::WriteAllText($cfgPath, $cfgOrig)

    New-Item -ItemType Directory -Path (Join-Path $hard 'plugins\refusal-router'), (Join-Path $hard 'hooks'), (Join-Path $hard 'platforms') -Force | Out-Null

    $pluginCfg = Join-Path $hard 'plugins\refusal-router\config.json'
    WriteText $pluginCfg ("{`n  `"api_key`": `"" + $scanSent + "`"`n}`n")
    $r = RunSetup @('-Apply', '-AllowRunning', '-EnvLinkMode', 'Hardlink')
    Check 'secret_scan_plugin_key_refused' ($r.code -eq 2 -and $r.out -match 'embedded secret material' -and
        $r.out -match 'plugins.refusal-router.config\.json line 2 key=api_key' -and -not $r.out.Contains($scanSent) -and
        -not (Test-Path -LiteralPath $slave)) ("rc=" + $r.code + " " + $r.out)
    Remove-Item -LiteralPath $pluginCfg -Force

    $hookAuth = Join-Path $hard 'hooks\auth.json'
    WriteText $hookAuth '{ }'
    $r = RunSetup @('-Apply', '-AllowRunning', '-EnvLinkMode', 'Hardlink')
    Check 'secret_scan_filename_auth_json_refused' ($r.code -eq 2 -and $r.out -match 'embedded secret material' -and
        $r.out -match 'hooks.auth\.json \(file name\)' -and -not (Test-Path -LiteralPath $slave)) ("rc=" + $r.code + " " + $r.out)
    Remove-Item -LiteralPath $hookAuth -Force

    $plugEnvDir = Join-Path $hard 'plugins\leak'
    New-Item -ItemType Directory -Path $plugEnvDir -Force | Out-Null
    WriteText (Join-Path $plugEnvDir '.env') 'DUMMY=1'
    $r = RunSetup @('-Apply', '-AllowRunning', '-EnvLinkMode', 'Hardlink')
    Check 'secret_scan_filename_dotenv_refused' ($r.code -eq 2 -and $r.out -match 'embedded secret material' -and
        $r.out -match 'leak.\.env \(file name\)' -and -not (Test-Path -LiteralPath $slave)) ("rc=" + $r.code + " " + $r.out)
    Remove-Item -LiteralPath $plugEnvDir -Recurse -Force

    $hookPy = Join-Path $hard 'hooks\notify.py'
    WriteText $hookPy ("def go():`n    token = `"" + $scanSent + "`"`n")
    $r = RunSetup @('-Apply', '-AllowRunning', '-EnvLinkMode', 'Hardlink')
    Check 'secret_scan_hook_key_refused' ($r.code -eq 2 -and $r.out -match 'embedded secret material' -and
        $r.out -match 'hooks.notify\.py line 2 key=token' -and -not $r.out.Contains($scanSent) -and
        -not (Test-Path -LiteralPath $slave)) ("rc=" + $r.code + " " + $r.out)
    Remove-Item -LiteralPath $hookPy -Force

    # env-reference keys are not secrets; platforms is skipped and its token is never cloned.
    $pluginReadme = Join-Path $hard 'plugins\refusal-router\README.md'
    WriteText $pluginReadme ("api_key_env: OPENKODO_API_KEY`ntoken_env: SOME_TOKEN_ENV`n")
    $platSecret = 'PLATFORM-SECRET-SENTINEL-321'
    WriteText (Join-Path $hard 'platforms\discord.json') ("{`n  `"token`": `"" + $platSecret + "`"`n}`n")
    $r = RunSetup @()
    Check 'platforms_skip_and_env_refs_not_flagged' ($r.code -eq 0 -and $r.out -match 'skip platforms \(not cloned' -and
        $r.out -notmatch 'WHATIF WARN embedded') ("rc=" + $r.code + " " + $r.out)
    Start-Sleep -Milliseconds 1100
    $r = RunSetup @('-Apply', '-AllowRunning', '-EnvLinkMode', 'Hardlink')
    $platLeak = $false
    if ($r.code -eq 0 -and (Test-Path -LiteralPath $slave)) {
        if (Test-Path -LiteralPath (Join-Path $slave 'platforms')) { $platLeak = $true }
        foreach ($f in @(Get-ChildItem -LiteralPath $slave -Recurse -Force -File -ErrorAction SilentlyContinue)) {
            if ($f.Name -eq '.env' -or $f.Length -gt 4000000) { continue }
            try { $t = [IO.File]::ReadAllText($f.FullName) } catch { continue }
            if ($t.Contains($platSecret)) { $platLeak = $true }
        }
    }
    Check 'platforms_not_cloned_no_platform_token_copy' ($r.code -eq 0 -and $r.out -match 'APPLIED profile=' -and -not $platLeak -and
        -not (Test-Path -LiteralPath (Join-Path $slave 'platforms')) -and
        (Test-Path -LiteralPath (Join-Path $slave 'plugins\refusal-router\README.md'))) ("rc=" + $r.code + " " + $r.out)
    $stampP = ''
    if ($r.out -match 'STAMP=([0-9-]+)') { $stampP = $Matches[1] }
    $r = RunSetup @('-Rollback', '-RollbackStamp', $stampP)
    Check 'platforms_rollback_ok' ($r.code -eq 0 -and $r.out -match 'ROLLBACK-OK' -and -not (Test-Path -LiteralPath $slave) -and
        ((Get-FileHash -LiteralPath $wj -Algorithm SHA256).Hash -eq $shaScan)) ("rc=" + $r.code + " " + $r.out)
}
finally {
    Remove-Item Env:\HERMES_SLAVE_SETUP_TEST -ErrorAction SilentlyContinue
    if (Test-Path -LiteralPath $root) { Remove-Item -LiteralPath $root -Recurse -Force -ErrorAction SilentlyContinue }
    Check 'sandbox_cleaned' (-not (Test-Path -LiteralPath $root)) $root
}
if ($fails -eq 0) { Write-Output 'SELFTEST_ALL_PASS'; exit 0 }
Write-Output ("SELFTEST_FAILED count=" + $fails)
exit 1
