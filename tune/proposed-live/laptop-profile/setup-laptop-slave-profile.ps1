# setup-laptop-slave-profile.ps1 - R1-C C2 (R2-CRED rework): create the 'hermes-slave' profile on a laptop
# (clone of HARD, except credentials) and point the laptop worker at it (worker.json "job_profile": "hermes-slave").
#
# Runs ON the laptop (Scar / Acer) at merge time by Retard. NOT run by the tuning job (laptops are read-only here).
# Default is a DRY RUN: prints WHATIF lines and changes nothing. Add -Apply to write. -Rollback undoes one apply
# (it executes the rollback; add -DryRun to only print what a rollback would do).
#
# Credential rule (R2-CRED): the new profile gets NO copy of HARD\.env and NO auth.json. HARD\.env is shared by an
# NTFS link (symbolic link first; hardlink fallback when symlink privilege is missing) so only one copy of the
# secret file exists on disk. Hermes profiles do not inherit the root home .env: `hermes -p <profile>` sets
# HERMES_HOME to profiles\<profile> and the env loader reads only <HERMES_HOME>/.env (verified in the laptops'
# Hermes source; see README.md). The link is created BEFORE any clone copy; if it cannot be created the script
# refuses and leaves no profile and no worker.json change - it never falls back to copying .env.
#
# What -Apply does (in this order):
#   1. refuses when a device-router worker.py process is running (unless -AllowRunning): the running worker keeps
#      the old worker.json in memory, and a job must not be launched in the middle of the switch;
#   2. refuses when profiles\hermes-slave already exists and was NOT created by this script (marker file
#      .tune-r1c-profile.json) - an existing profile is never overwritten or deleted;
#   3. writes a backup folder <HermesHome>\backups\laptop-slave-<stamp>\ with worker.json (if present) and
#      manifest.json (schema, paths, sha256 before, created flags, env link mode) BEFORE changing anything;
#   4. creates profiles\hermes-slave and links .env -> profiles\HARD\.env (symbolic link or hardlink, no copy;
#      env link mode Auto/Symlink/Hardlink); refuses and cleans up if the link cannot be made;
#   5. copies the non-secret clone set from profiles\HARD to profiles\hermes-slave: config.yaml, SOUL.md,
#      hwiki.json, log_hash_salt and the dirs plugins, skills, memories, hooks, platforms, skins. It does NOT copy
#      .env, auth.json, state.db*, locks, logs, sessions, cron, caches, backups, telemetry, pairing, plans,
#      projects.db, plugin-data, runtime;
#   6. writes profiles\hermes-slave\profile.yaml (display name/description) and the marker file;
#   7. sets "job_profile": "hermes-slave" in worker.json, keeping every other key (hermes_cmd, hermes_home, env)
#      untouched; writes UTF-8 without BOM so json.load() in worker.py can read it.
# Idempotent: a second -Apply after a successful apply prints SLAVE-EXISTS / VERIFY lines and exits 0 (it also
# verifies .env is still a link to HARD\.env and refuses if someone turned it into a copy).
#
# Rollback: -Rollback [-RollbackStamp <stamp>] (default: newest laptop-slave-* manifest): restores worker.json
# byte-for-byte from the backup and removes the profile dir only when the manifest says this script created it.
# Removing the profile dir removes the .env link only; HARD\.env is never touched.
#
# Exit codes: 0 ok / nothing to do; 2 refused or failed.
[CmdletBinding()]
param(
    [string]$HermesHome = 'C:\hermes\home',
    [string]$SourceProfile = 'HARD',
    [string]$TargetProfile = 'hermes-slave',
    [string]$WorkerJson = 'C:\AI\device-router\worker.json',
    [string]$BackupRoot = '',
    [ValidateSet('Auto', 'Symlink', 'Hardlink')]
    [string]$EnvLinkMode = 'Auto',
    [switch]$Apply,
    [switch]$DryRun,
    [switch]$Rollback,
    [string]$RollbackStamp = '',
    [switch]$AllowRunning
)
$ErrorActionPreference = 'Stop'
if (-not $BackupRoot) { $BackupRoot = Join-Path $HermesHome 'backups' }
$profilesDir = Join-Path $HermesHome 'profiles'
$src = Join-Path $profilesDir $SourceProfile
$dst = Join-Path $profilesDir $TargetProfile
$markerName = '.tune-r1c-profile.json'
$envName = '.env'
# R3-CRED: platforms is NOT cloned - headless device-router jobs run `hermes -p hermes-slave -z ...` with no
# gateway/chat platform, and platform configs commonly hold bot tokens, so leaving them out avoids one class of
# credential copy (Hermes recreates platforms/ on demand if it ever needs it).
$cloneDirs = @('plugins', 'skills', 'memories', 'hooks', 'skins')
$cloneFiles = @('config.yaml', 'SOUL.md', 'hwiki.json', 'log_hash_salt')
$excluded = @('state.db', 'sessions', 'cron', 'logs', 'backups', 'cache', 'audio_cache', 'image_cache', 'telemetry',
              'pairing', 'plans', 'projects.db', 'plugin-data', 'runtime', 'plugin-update-checks', 'workspace')
$srcEnvPath = Join-Path $src $envName
$dstEnvPath = Join-Path $dst $envName

function Say([string]$m) { Write-Output $m }
function Fail([string]$m) { Write-Output ("SLAVE-REFUSED " + $m); exit 2 }
function Test-Elevated {
    try {
        $id = [Security.Principal.WindowsIdentity]::GetCurrent()
        $pr = New-Object Security.Principal.WindowsPrincipal($id)
        return $pr.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    } catch { return $false }
}
function Get-HardlinkWarningText {
    return ("env_link=hardlink (explicit fallback): a hardlink is only a second name for HARD\.env - if HARD\.env is atomically replaced on key rotation the link does NOT follow it, so key rotation must re-link (run -Rollback then -Apply with -EnvLinkMode Symlink from an elevated session)")
}
function Say-HardlinkWarning { Say ("WARNING " + (Get-HardlinkWarningText)) }
function Get-Sha256([string]$p) {
    if (-not (Test-Path -LiteralPath $p -PathType Leaf)) { return '' }
    return (Get-FileHash -LiteralPath $p -Algorithm SHA256).Hash.ToLower()
}
function Get-WorkerPid {
    $p = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -match 'device-router\\worker\.py' } | Select-Object -First 1
    if ($p) { return [int]$p.ProcessId }
    return 0
}
function Read-JsonFile([string]$p) {
    $raw = [IO.File]::ReadAllText($p, [Text.Encoding]::UTF8)
    if ($raw.Length -gt 0 -and $raw[0] -eq [char]0xFEFF) { $raw = $raw.Substring(1) }
    return ($raw | ConvertFrom-Json)
}
function Write-JsonNoBom([string]$p, $obj) {
    $json = $obj | ConvertTo-Json -Depth 12
    $enc = New-Object System.Text.UTF8Encoding($false)
    $tmp = $p + '.' + [Guid]::NewGuid().ToString('N') + '.tmp'
    try {
        [IO.File]::WriteAllText($tmp, $json + "`r`n", $enc)
        Move-Item -LiteralPath $tmp -Destination $p -Force -ErrorAction Stop
    } finally {
        Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue
    }
}
function Test-ReparsePoint([string]$p) {
    $it = Get-Item -LiteralPath $p -Force -ErrorAction SilentlyContinue
    if (-not $it) { return $false }
    return [bool]($it.Attributes -band [IO.FileAttributes]::ReparsePoint)
}
function Get-LinkTargetPath([string]$p) {
    $it = Get-Item -LiteralPath $p -Force
    $t = $null
    try { $t = $it.Target } catch { $t = $null }
    if ($t -is [array]) { $t = $t[0] }
    if (-not $t) { return '' }
    $t = [string]$t
    if (-not [IO.Path]::IsPathRooted($t)) { $t = Join-Path (Split-Path -Parent $p) $t }
    try { return [IO.Path]::GetFullPath($t) } catch { return $t }
}
function Get-HardlinkList([string]$p) {
    if (-not (Test-Path -LiteralPath $p -PathType Leaf)) { return @() }
    $exe = Join-Path $env:SystemRoot 'System32\fsutil.exe'
    if (-not (Test-Path -LiteralPath $exe)) { return @() }
    $out = & $exe hardlink list $p 2>$null
    if (-not $out) { return @() }
    return @($out | ForEach-Object { ([string]$_).Trim() } | Where-Object { $_ })
}
function Test-SameFileHardlink([string]$a, [string]$b) {
    try {
        $fa = [IO.Path]::GetFullPath($a).ToLowerInvariant()
        $fb = [IO.Path]::GetFullPath($b).ToLowerInvariant()
    } catch { return $false }
    if ($fa -eq $fb) { return $true }
    $wantB = ($fb -replace '^[a-z]:', '')
    foreach ($l in (Get-HardlinkList $a)) {
        if ($l.ToLowerInvariant().EndsWith($wantB)) { return $true }
    }
    $wantA = ($fa -replace '^[a-z]:', '')
    foreach ($l in (Get-HardlinkList $b)) {
        if ($l.ToLowerInvariant().EndsWith($wantA)) { return $true }
    }
    return $false
}
function Get-EnvLinkState([string]$srcEnv, [string]$dstEnv) {
    $srcExists = Test-Path -LiteralPath $srcEnv -PathType Leaf
    $dstExists = Test-Path -LiteralPath $dstEnv -PathType Leaf
    $kind = 'absent'
    $target = ''
    $ok = $false
    if ($dstExists) {
        if (Test-ReparsePoint $dstEnv) {
            $kind = 'symlink'
            $target = Get-LinkTargetPath $dstEnv
            try { $want = [IO.Path]::GetFullPath($srcEnv) } catch { $want = $srcEnv }
            $ok = $srcExists -and ($target.ToLowerInvariant() -eq $want.ToLowerInvariant())
        } elseif ($srcExists -and (Test-SameFileHardlink $dstEnv $srcEnv)) {
            $kind = 'hardlink'
            $target = [IO.Path]::GetFullPath($srcEnv)
            $ok = $true
        } else {
            $kind = 'copy'
            $ok = $false
        }
    } elseif (-not $srcExists) {
        # R3-CRED blocking fix: both .env files absent is NOT ok (a profile without a shared link
        # to an existing HARD\.env must never be accepted as valid).
        $kind = 'absent'
        $ok = $false
    } else {
        $kind = 'missing'
        $ok = $false
    }
    return [pscustomobject]@{
        src_exists = $srcExists; dst_exists = $dstExists; kind = $kind; target = $target;
        ok = $ok; copied = ($kind -eq 'copy')
    }
}
function Test-EnvSanitizeStable([string]$p) {
    # Mirrors Hermes env_loader._dotenv_rewrite(): Hermes rewrites a .env (tmp + atomic replace) only if
    # UTF-16 BOM/NUL bytes or a missing final newline or leading/trailing spaces on a non-comment line make
    # sanitize change it. An atomic replace of a symlink/hardlink would turn the profile .env into a copy.
    try { $raw = [IO.File]::ReadAllBytes($p) } catch { return $false }
    if ($raw.Length -eq 0) { return $true }
    if ($raw.Length -ge 4) {
        $u32le = ($raw[0] -eq 0xFF -and $raw[1] -eq 0xFE -and $raw[2] -eq 0 -and $raw[3] -eq 0)
        $u32be = ($raw[0] -eq 0 -and $raw[1] -eq 0 -and $raw[2] -eq 0xFE -and $raw[3] -eq 0xFF)
        if ($u32le -or $u32be) { return $true }  # Hermes refuses to rewrite UTF-32 (left untouched)
    }
    if ($raw.Length -ge 2 -and (($raw[0] -eq 0xFF -and $raw[1] -eq 0xFE) -or ($raw[0] -eq 0xFE -and $raw[1] -eq 0xFF))) { return $false }
    foreach ($b in $raw) { if ($b -eq 0) { return $false } }
    $start = 0
    if ($raw.Length -ge 3 -and $raw[0] -eq 0xEF -and $raw[1] -eq 0xBB -and $raw[2] -eq 0xBF) { $start = 3 }
    try { $txt = (New-Object System.Text.UTF8Encoding($false, $true)).GetString($raw, $start, $raw.Length - $start) } catch { return $false }
    if ($txt.Length -eq 0) { return $true }
    if (-not ($txt.EndsWith("`n") -or $txt.EndsWith("`r"))) { return $false }
    $lines = [regex]::Split($txt, "`r`n|`r|`n")
    $n = $lines.Count
    if ($n -gt 0 -and $lines[$n - 1] -eq '') { $n-- }
    for ($i = 0; $i -lt $n; $i++) {
        $ln = $lines[$i]
        if ($ln.Trim().Length -eq 0) { continue }
        if ($ln.TrimStart().StartsWith('#')) { continue }
        if ($ln -ne $ln.Trim()) { return $false }
    }
    return $true
}
function Find-SecretNameHits([string]$srcRoot, [string[]]$scanFiles, [string[]]$scanDirs) {
    # R3-CRED: scan the clone set (config.yaml, plugins/, hooks/) by file name and key name for embedded
    # credential material. Returns short "relpath [line N key=K]" strings only - values are NEVER read into
    # the result or printed. Env-reference keys (key_env, *_env, *_env_vars, *_from_env) are references, not
    # secrets, and are allowed.
    $keyRx = [regex]'(?i)(^|[._\-])(api[_-]?key|apikey|tokens?|secrets?|passwd|password)([._\-]|$)'
    $nameRx = [regex]'(?i)(^|[._\-])(api[_-]?key|apikey|tokens?|secrets?|passwd|password)([._\-]|$)|\.env($|\.)|(^|[._\-])auth\.json($|\.)'
    $envRefRx = [regex]'(?i)(^|[._\-])env(_vars?)?$|_from_env$'
    $hits = New-Object System.Collections.ArrayList
    $files = New-Object System.Collections.ArrayList
    foreach ($f in $scanFiles) {
        $p = Join-Path $srcRoot $f
        if (Test-Path -LiteralPath $p -PathType Leaf) { [void]$files.Add($p) }
    }
    foreach ($d in $scanDirs) {
        $p = Join-Path $srcRoot $d
        if (Test-Path -LiteralPath $p -PathType Container) {
            foreach ($fi in @(Get-ChildItem -LiteralPath $p -Recurse -Force -File -ErrorAction SilentlyContinue)) { [void]$files.Add($fi.FullName) }
        }
    }
    foreach ($fp in $files) {
        $rel = $fp
        if ($fp.StartsWith($srcRoot, [StringComparison]::OrdinalIgnoreCase)) { $rel = $fp.Substring($srcRoot.Length).TrimStart('\', '/') }
        $name = [IO.Path]::GetFileName($fp)
        if ($nameRx.IsMatch($name)) {
            [void]$hits.Add(($rel + ' (file name)'))
            continue
        }
        try { $bytes = [IO.File]::ReadAllBytes($fp) } catch { continue }
        if ($bytes.Length -eq 0) { continue }
        $isBin = $false
        foreach ($b in $bytes) { if ($b -eq 0) { $isBin = $true; break } }
        if ($isBin) { continue }
        $text = [Text.Encoding]::UTF8.GetString($bytes)
        $ln = 0
        foreach ($line in [regex]::Split($text, "`r`n|`r|`n")) {
            $ln++
            $m = [regex]::Match($line, '^\s*(?:-\s*)?["'']?([A-Za-z_][A-Za-z0-9_.\-]*)["'']?\s*[:=]')
            if (-not $m.Success) { continue }
            $k = $m.Groups[1].Value
            if ($envRefRx.IsMatch($k)) { continue }
            if ($keyRx.IsMatch($k)) { [void]$hits.Add(($rel + ' line ' + $ln + ' key=' + $k)) }
        }
    }
    return @($hits)
}
function New-EnvLink([string]$srcEnv, [string]$dstEnv, [string]$mode) {
    if (-not (Test-Path -LiteralPath $srcEnv -PathType Leaf)) {
        # R3-CRED blocking fix: never create (or silently report) an absent source link.
        throw ("source " + $envName + " is missing: " + $srcEnv + " - refusing to create an env link")
    }
    # R3-CRED: prefer Symlink. Auto/Symlink both mean symlink (default when elevated); a hardlink is
    # only created when the caller explicitly passes -EnvLinkMode Hardlink (fallback, with warning).
    $t = if ($mode -eq 'Hardlink') { 'hardlink' } else { 'symlink' }
    $hint = if ($t -eq 'symlink') { ' - run this script elevated to create a symlink, or pass -EnvLinkMode Hardlink explicitly to accept the hardlink fallback (warning: key rotation must re-link)' } else { '' }
    $errs = @()
    try {
        if ($t -eq 'symlink') {
            New-Item -ItemType SymbolicLink -Path $dstEnv -Target $srcEnv -ErrorAction Stop | Out-Null
        } else {
            New-Item -ItemType HardLink -Path $dstEnv -Target $srcEnv -ErrorAction Stop | Out-Null
        }
    } catch {
        $errs += ($t + ': ' + $_.Exception.Message)
        if (Test-Path -LiteralPath $dstEnv) {
            try {
                if (Test-ReparsePoint $dstEnv) { [IO.File]::Delete($dstEnv) } else { Remove-Item -LiteralPath $dstEnv -Force }
            } catch { }
        }
        throw ("cannot link " + $envName + " to " + $srcEnv + " without copying (" + ($errs -join ' | ') + ")" + $hint)
    }
    $st = Get-EnvLinkState $srcEnv $dstEnv
    if ($st.ok -and $st.kind -eq $t) { return $st.kind }
    $errs += ($t + ': verification failed (kind=' + $st.kind + ')')
    if (Test-Path -LiteralPath $dstEnv) {
        try {
            if (Test-ReparsePoint $dstEnv) { [IO.File]::Delete($dstEnv) } else { Remove-Item -LiteralPath $dstEnv -Force }
        } catch { }
    }
    throw ("cannot link " + $envName + " to " + $srcEnv + " without copying (" + ($errs -join ' | ') + ")" + $hint)
}
function New-Backup([string]$stamp) {
    $dir = Join-Path $BackupRoot ("laptop-slave-" + $stamp)
    New-Item -ItemType Directory -Path $dir -Force | Out-Null
    $hadWorker = Test-Path -LiteralPath $WorkerJson -PathType Leaf
    $wsha = ''
    if ($hadWorker) {
        Copy-Item -LiteralPath $WorkerJson -Destination (Join-Path $dir 'worker.json') -Force
        $wsha = Get-Sha256 $WorkerJson
    }
    $man = [ordered]@{
        schema = 'hermes-laptop-slave/1'
        stamp = $stamp
        hermes_home = $HermesHome
        source_profile = $SourceProfile
        target_profile = $TargetProfile
        worker_json = $WorkerJson
        worker_json_existed = $hadWorker
        worker_json_sha256_before = $wsha
        created_profile = $false
        worker_json_changed = $false
        env_link_mode = 'none'
        env_link_target = ''
        env_copied = $false
        hardlink_key_rotation_relink_required = $false
    }
    Write-JsonNoBom (Join-Path $dir 'manifest.json') $man
    return @{ dir = $dir; manifest = $man }
}

# ---------------------------------------------------------------- ROLLBACK
if ($Rollback) {
    if (-not (Test-Path -LiteralPath $BackupRoot)) { Fail "no backup root $BackupRoot" }
    $cands = @(Get-ChildItem -LiteralPath $BackupRoot -Directory -Filter 'laptop-slave-*' -ErrorAction SilentlyContinue |
        Sort-Object Name)
    if ($cands.Count -eq 0) { Fail "no laptop-slave-* backup under $BackupRoot" }
    $pick = $null
    if ($RollbackStamp) {
        $pick = $cands | Where-Object { $_.Name -eq ("laptop-slave-" + $RollbackStamp) } | Select-Object -First 1
        if (-not $pick) { Fail "backup laptop-slave-$RollbackStamp not found" }
    } else {
        $pick = $cands[-1]
    }
    $mp = Join-Path $pick.FullName 'manifest.json'
    if (-not (Test-Path -LiteralPath $mp)) { Fail "manifest missing in $($pick.FullName)" }
    $man = Read-JsonFile $mp
    if ($DryRun) {
        Say ("WHATIF rollback: would restore " + $man.worker_json + " from " + (Join-Path $pick.FullName 'worker.json'))
        Say ("WHATIF rollback: would remove profile dir " + $dst + " (created_profile=" + $man.created_profile + ", env_link_mode=" + $man.env_link_mode + ")")
        Say ("ROLLBACK-DRYRUN backup=" + $pick.Name)
        exit 0
    }
    if ($man.worker_json_existed) {
        $bk = Join-Path $pick.FullName 'worker.json'
        if (-not (Test-Path -LiteralPath $bk)) { Fail "backup worker.json missing in $($pick.FullName)" }
        Copy-Item -LiteralPath $bk -Destination $man.worker_json -Force
        $after = Get-Sha256 $man.worker_json
        if ($after -ne $man.worker_json_sha256_before) { Fail "worker.json restore hash mismatch ($after)" }
        Say ("ROLLBACK worker.json restored sha256=" + $after.Substring(0, 12) + " from=" + $pick.Name)
    }
    $srcEnvForRollback = Join-Path (Join-Path $profilesDir ([string]$man.source_profile)) $envName
    $srcEnvHashBefore = Get-Sha256 $srcEnvForRollback
    if ($man.created_profile -and (Test-Path -LiteralPath $dst)) {
        $mk = Join-Path $dst $markerName
        if (-not (Test-Path -LiteralPath $mk)) { Fail "refusing to delete $dst - no $markerName marker (not created by this script)" }
        # Remove a linked .env FIRST as a link only (never follow it to HARD\.env); hardlinks just lose one name.
        $rollEnv = Join-Path $dst $envName
        if (Test-Path -LiteralPath $rollEnv) {
            if (Test-ReparsePoint $rollEnv) {
                [IO.File]::Delete($rollEnv)
                Say ("ROLLBACK removed .env symlink only (target untouched): " + $srcEnvForRollback)
            } else {
                Remove-Item -LiteralPath $rollEnv -Force
            }
        }
        Remove-Item -LiteralPath $dst -Recurse -Force
        Say ("ROLLBACK profile removed " + $dst)
        $srcEnvHashAfter = Get-Sha256 $srcEnvForRollback
        if ($srcEnvHashBefore -and ($srcEnvHashAfter -ne $srcEnvHashBefore)) {
            Fail "rollback changed or removed source .env ($srcEnvForRollback) - inspect immediately"
        }
    }
    Say ("ROLLBACK-OK backup=" + $pick.Name)
    exit 0
}

# ---------------------------------------------------------------- VALIDATE / STATUS
if (-not (Test-Path -LiteralPath $src -PathType Container)) { Fail "source profile dir not found: $src" }
$exists = Test-Path -LiteralPath $dst -PathType Container
$markerPath = Join-Path $dst $markerName
$createdByUs = $exists -and (Test-Path -LiteralPath $markerPath -PathType Leaf)
$workerObj = $null
$workerExists = Test-Path -LiteralPath $WorkerJson -PathType Leaf
if ($workerExists) { try { $workerObj = Read-JsonFile $WorkerJson } catch { Fail "worker.json unreadable: $WorkerJson" } }
$hasKey = $false; $curVal = ''
if ($workerObj -ne $null -and ($workerObj.PSObject.Properties.Name -contains 'job_profile')) {
    $hasKey = $true; $curVal = [string]$workerObj.job_profile
}
$srcEnvExists = Test-Path -LiteralPath $srcEnvPath -PathType Leaf
$srcEnvStable = if ($srcEnvExists) { Test-EnvSanitizeStable $srcEnvPath } else { $false }
$elevated = Test-Elevated
$effectiveEnvMode = if ($EnvLinkMode -eq 'Hardlink') { 'hardlink' } else { 'symlink' }

Say ("STATUS host=" + $env:COMPUTERNAME + " hermes_home=" + $HermesHome + " source=" + $SourceProfile + " target=" + $TargetProfile + " env_link_mode=" + $EnvLinkMode + " env_link_effective=" + $effectiveEnvMode + " elevated=" + $elevated + " source_env_present=" + $srcEnvExists + " source_env_hermes_stable=" + $srcEnvStable)
Say ("STATUS target_exists=" + $exists + " created_by_this_script=" + $createdByUs + " worker_json_exists=" + $workerExists + " job_profile=" + $(if ($hasKey) { $curVal } else { '<missing>' }))

if ($exists -and -not $createdByUs) { Fail "profile dir $dst already exists and was not created by this script; left untouched" }
if (-not $workerExists) { Fail "worker.json not found: $WorkerJson" }
if ($workerObj.PSObject.Properties.Name -contains 'job_profile' -and $curVal -ne $TargetProfile -and -not $exists) {
    Fail "worker.json already has job_profile='$curVal' (expected '$TargetProfile' or missing); left untouched"
}
if ($exists -and $createdByUs -and $hasKey -and $curVal -eq $TargetProfile) {
    # R3-CRED: the idempotent re-run is a successful -Apply path, so it requires an existing,
    # Hermes-normalized source .env and a verified symlink or hardlink - and it runs the same
    # unstable-source refusal as the fresh apply path.
    if (-not $srcEnvExists) {
        Fail ("existing profile $dst cannot be accepted: source " + $envName + " is missing: $srcEnvPath (no shared link to an existing source) - restore it or run -Rollback then -Apply")
    }
    if (-not $srcEnvStable) {
        Fail ("source " + $envName + " $srcEnvPath is not in Hermes-normalized form (Hermes would rewrite it on load and replace the link with a regular copy); run the $SourceProfile profile once so Hermes normalizes it, then re-run -Apply")
    }
    $envState = Get-EnvLinkState $srcEnvPath $dstEnvPath
    $noAuth = -not (Test-Path -LiteralPath (Join-Path $dst 'auth.json'))
    if (-not $envState.ok -or @('symlink', 'hardlink') -notcontains $envState.kind) {
        $why = if ($envState.kind -eq 'copy') { 'refusing to keep a copied credential file' } else { 'no shared link to the source .env' }
        Fail ("existing profile $dst has $envName kind=" + $envState.kind + " (not a link to $srcEnvPath; " + $why + ") - run -Rollback then -Apply")
    }
    try { $existingMarker = Read-JsonFile $markerPath }
    catch { Fail "unreadable profile marker at $dst - run -Rollback before -Apply" }
    if ($existingMarker.complete -ne $true -or
        -not (Test-Path -LiteralPath (Join-Path $dst 'profile.yaml') -PathType Leaf) -or
        -not (Test-Path -LiteralPath (Join-Path $dst 'workspace') -PathType Container) -or
        -not (Test-Path -LiteralPath (Join-Path $dst 'memories') -PathType Container) -or
        ($existingMarker.config_cloned -and -not (Test-Path -LiteralPath (Join-Path $dst 'config.yaml') -PathType Leaf))) {
        Fail "partial or unverified profile at $dst - run -Rollback before -Apply"
    }
    if ($envState.kind -eq 'hardlink') { Say-HardlinkWarning }
    Say ("SLAVE-EXISTS created_by_this_script=True worker_job_profile=" + $curVal + " env_link=" + $envState.kind + " env_link_ok=True - nothing to do (idempotent)")
    Say ("VERIFY profile_dir=True profile_yaml=" + (Test-Path -LiteralPath (Join-Path $dst 'profile.yaml')) + " config_yaml=" + (Test-Path -LiteralPath (Join-Path $dst 'config.yaml')) + " env_link=" + $envState.kind + " env_link_ok=True env_copy_absent=True auth_json_absent=" + $noAuth)
    exit 0
}

$preLinkState = Get-EnvLinkState $srcEnvPath $dstEnvPath
if ($Apply -and -not $DryRun -and $exists -and $preLinkState.dst_exists -and -not $preLinkState.ok) {
    Fail ("existing profile $dst has $envName kind=" + $preLinkState.kind + " (not a link to $srcEnvPath) - run -Rollback then -Apply")
}
if ($exists -and $Apply -and -not $DryRun) {
    Fail "partial profile at $dst (worker job_profile mismatch) - run -Rollback before -Apply"
}
# R3-CRED: scan everything -Apply would clone (config.yaml, plugins/, hooks/) for embedded credential material.
$secretScanFiles = @('config.yaml')
$secretScanDirs = @('plugins', 'hooks')
$secretHits = @(Find-SecretNameHits $src $secretScanFiles $secretScanDirs)
if ($secretHits.Count -gt 0) {
    Say ("STATUS clone_set_secret_hits=" + $secretHits.Count)
}
$wp = Get-WorkerPid
if ($Apply -and $wp -ne 0 -and -not $AllowRunning) {
    Fail "device-router worker.py is running (pid $wp); stop the laptop worker during the merge window first (or pass -AllowRunning)"
}

# ---------------------------------------------------------------- PLAN / APPLY
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$plan = @()
foreach ($f in $cloneFiles) {
    if (Test-Path -LiteralPath (Join-Path $src $f) -PathType Leaf) {
        $plan += ("file " + $f + " (" + (Get-Item -LiteralPath (Join-Path $src $f)).Length + " B)")
    }
}
if ($srcEnvExists) {
    $plan += ("link " + $envName + " -> " + $srcEnvPath + " (no copy; mode=" + $EnvLinkMode + ")")
} else {
    $plan += ("MISSING " + $envName + " in " + $SourceProfile + " (-Apply will refuse: a profile env link requires an existing source; credentials are never copied)")
}
foreach ($d in $cloneDirs) {
    if (Test-Path -LiteralPath (Join-Path $src $d) -PathType Container) {
        $n = @(Get-ChildItem -LiteralPath (Join-Path $src $d) -Recurse -Force -ErrorAction SilentlyContinue |
            Where-Object { -not $_.PSIsContainer }).Count
        $plan += ("dir " + $d + "/ (" + $n + " files)")
    }
}
foreach ($x in $excluded) {
    if (Test-Path -LiteralPath (Join-Path $src $x)) { $plan += ("skip " + $x) }
}
if (Test-Path -LiteralPath (Join-Path $src 'platforms')) { $plan += 'skip platforms (not cloned: headless jobs need no chat platform; avoids copying platform tokens)' }
if ($src -and (Test-Path -LiteralPath (Join-Path $src 'auth.json'))) { $plan += 'skip auth.json (never copied)' }
if (-not $Apply -or $DryRun) {
    if ($secretHits.Count -gt 0) {
        Say ("WHATIF WARN embedded secret material in clone set: " + ($secretHits -join '; ') + " - -Apply will refuse (values never printed)")
    }
    if (-not $srcEnvExists) {
        Say ("WHATIF WARN source .env is missing: " + $srcEnvPath + " - -Apply will refuse (every applied profile requires a shared link to an existing, Hermes-normalized source .env)")
    }
    if ($srcEnvExists -and -not $srcEnvStable) {
        Say ("WHATIF WARN source .env is not in Hermes-normalized form (Hermes would rewrite it on load and replace the link with a copy); -Apply will refuse until HARD normalizes it")
    }
    if ($EnvLinkMode -eq 'Hardlink') {
        Say ("WHATIF WARN " + (Get-HardlinkWarningText))
    } elseif (-not $elevated) {
        Say ("WHATIF WARN env_link mode " + $EnvLinkMode + " prefers a symlink which needs an elevated session (currently not elevated); -Apply will try a symlink and refuse if the privilege is missing - run elevated, or pass -EnvLinkMode Hardlink explicitly (hardlink fallback warning: key rotation must re-link)")
    }
    Say ("WHATIF clone " + $src + " -> " + $dst + " : " + ($plan -join '; '))
    Say ("WHATIF write " + (Join-Path $dst 'profile.yaml') + " (display_name Hermes's slave / laptop job profile)")
    Say ("WHATIF set worker.json job_profile=" + $TargetProfile + " in " + $WorkerJson + " (keep hermes_cmd, hermes_home, env)")
    Say ("WHATIF backup " + (Join-Path $BackupRoot ("laptop-slave-" + $stamp)) + " (worker.json + manifest.json)")
    Say ("SLAVE-DRYRUN target=" + $TargetProfile + " env_link_mode=" + $EnvLinkMode + " - nothing changed (add -Apply)")
    exit 0
}
if (-not $srcEnvExists) {
    Fail ("source " + $envName + " is missing: " + $srcEnvPath + " - refusing -Apply (every applied profile requires a shared link to an existing, Hermes-normalized source .env; credentials are never copied)")
}
if (-not $srcEnvStable) {
    Fail "source .env $srcEnvPath is not in Hermes-normalized form (Hermes would rewrite it on load and replace the link with a regular copy); run the $SourceProfile profile once so Hermes normalizes it, then re-run -Apply"
}
if ($secretHits.Count -gt 0) {
    Fail ("embedded secret material found in clone set: " + ($secretHits -join '; ') + " - refusing -Apply (values never printed); move credentials out of the cloned files (use key_env references) and re-run")
}

$bk = New-Backup $stamp
$bk.manifest.created_profile = $true
if ($EnvLinkMode -eq 'Hardlink') { Say-HardlinkWarning }
Write-JsonNoBom (Join-Path $bk.dir 'manifest.json') $bk.manifest
$dstExistedBefore = $exists
New-Item -ItemType Directory -Path $dst -Force | Out-Null
# Write a marker as soon as the profile dir exists so even a crash before/at link creation is rollback-able.
$marker = [ordered]@{
    complete = $false
    config_cloned = $false
    schema = 'hermes-laptop-slave-profile/2'
    created_by = 'tune/proposed-live/laptop-profile/setup-laptop-slave-profile.ps1'
    source_profile = $SourceProfile
    target_profile = $TargetProfile
    backup = $bk.dir
    stamp = $stamp
    env_link = [ordered]@{
        name = $envName
        mode = 'pending'
        target = ''
        copied = $false
        key_rotation_relink_required = $false
    }
}
if (-not (Test-Path -LiteralPath (Join-Path $dst $markerName))) {
    Write-JsonNoBom (Join-Path $dst $markerName) $marker
}
if ($preLinkState.ok -and $preLinkState.dst_exists) {
    $envKind = $preLinkState.kind
} else {
    try {
        $envKind = New-EnvLink $srcEnvPath $dstEnvPath $EnvLinkMode
    } catch {
        if (-not $dstExistedBefore) { try { Remove-Item -LiteralPath $dst -Recurse -Force } catch { } }
        Fail ("env link failed: " + $_.Exception.Message + " - refusing to copy " + $envName + " (no secret copies); profile not created")
    }
}
$envState = Get-EnvLinkState $srcEnvPath $dstEnvPath
if (-not $envState.ok -or @('symlink', 'hardlink') -notcontains $envState.kind) {
    if (-not $dstExistedBefore) { try { Remove-Item -LiteralPath $dst -Recurse -Force } catch { } }
    Fail ("env link verification failed (kind=" + $envState.kind + "); profile not created")
}
$bk.manifest.created_profile = $true
$bk.manifest.env_link_mode = $envState.kind
$bk.manifest.env_link_target = $(if ($envState.src_exists) { $srcEnvPath } else { '' })
$bk.manifest.env_copied = $false
$bk.manifest.hardlink_key_rotation_relink_required = ($envState.kind -eq 'hardlink')
Write-JsonNoBom (Join-Path $bk.dir 'manifest.json') $bk.manifest
$marker.env_link.mode = $envState.kind
$marker.env_link.target = $(if ($envState.src_exists) { $srcEnvPath } else { '' })
$marker.env_link.key_rotation_relink_required = ($envState.kind -eq 'hardlink')
Write-JsonNoBom (Join-Path $dst $markerName) $marker

$copiedFiles = 0
$copiedDirs = 0
try {
    foreach ($f in $cloneFiles) {
        $sp = Join-Path $src $f
        if (Test-Path -LiteralPath $sp -PathType Leaf) {
            Copy-Item -LiteralPath $sp -Destination (Join-Path $dst $f) -Force
            if ($f -eq 'config.yaml') { $marker.config_cloned = $true }
            $copiedFiles++
        }
    }
    foreach ($d in $cloneDirs) {
        $sp = Join-Path $src $d
        if (Test-Path -LiteralPath $sp -PathType Container) {
            Copy-Item -LiteralPath $sp -Destination (Join-Path $dst $d) -Recurse -Force
            $copiedDirs++
        }
    }
    foreach ($d in @('memories', 'workspace')) {
        $dp = Join-Path $dst $d
        if (-not (Test-Path -LiteralPath $dp)) { New-Item -ItemType Directory -Path $dp -Force | Out-Null }
    }
    $enc = New-Object System.Text.UTF8Encoding($false)
    $profileYaml = @"
display_name: "Hermes's slave"
description: "Laptop job profile (cloned from $SourceProfile for device-router jobs, R1-C C2)."
description_auto: false
"@
    [IO.File]::WriteAllText((Join-Path $dst 'profile.yaml'), $profileYaml + "`n", $enc)
} catch {
    Fail ("copy failed: " + $_.Exception.Message + " - partial profile left at " + $dst + "; run -Rollback -RollbackStamp " + $stamp)
}

$changed = $false
if (-not ($hasKey -and $curVal -eq $TargetProfile)) {
    $workerObj | Add-Member -NotePropertyName job_profile -NotePropertyValue $TargetProfile -Force
    Write-JsonNoBom $WorkerJson $workerObj
    $changed = $true
}
$bk.manifest.created_profile = $true
$bk.manifest.worker_json_changed = $changed
$bk.manifest.env_link_mode = $envState.kind
$bk.manifest.env_link_target = $(if ($envState.src_exists) { $srcEnvPath } else { '' })
$bk.manifest.env_copied = $false
$bk.manifest.hardlink_key_rotation_relink_required = ($envState.kind -eq 'hardlink')
Write-JsonNoBom (Join-Path $bk.dir 'manifest.json') $bk.manifest
# re-read the written worker.json (verify as the worker would see it)
$check = Read-JsonFile $WorkerJson
$ok = ($check.PSObject.Properties.Name -contains 'job_profile') -and ([string]$check.job_profile -eq $TargetProfile)
$stFinal = Get-EnvLinkState $srcEnvPath $dstEnvPath
$noAuth = -not (Test-Path -LiteralPath (Join-Path $dst 'auth.json'))
if (-not $ok) { Fail "verification failed: worker.json job_profile not $TargetProfile after write" }
if (-not $stFinal.ok -or @('symlink', 'hardlink') -notcontains $stFinal.kind) { Fail "verification failed: .env is not a link to HARD\.env (kind=$($stFinal.kind))" }
if (-not (Test-EnvSanitizeStable $srcEnvPath)) {
    Fail "source .env changed or became unreadable during setup - run -Rollback before -Apply"
}
$marker.complete = $true
Write-JsonNoBom $markerPath $marker
Say ("APPLIED profile=" + $dst + " files=" + $copiedFiles + " dirs=" + $copiedDirs + " env_link=" + $stFinal.kind + " env_link_ok=" + $stFinal.ok + " env_copied=False worker_json_changed=" + $changed + " backup=" + $bk.dir)
Say ("VERIFY job_profile=" + $(if ($ok) { [string]$check.job_profile } else { 'MISSING' }) + " hermes_cmd_kept=" + ($null -ne $check.hermes_cmd) + " hermes_home_kept=" + ($null -ne $check.hermes_home) + " config_yaml=" + (Test-Path -LiteralPath (Join-Path $dst 'config.yaml')) + " env_link=" + $stFinal.kind + " env_link_ok=" + $stFinal.ok + " env_copy_absent=" + (-not $stFinal.copied) + " auth_json_absent=" + $noAuth)
if ($env:HERMES_SLAVE_SETUP_TEST -eq '1') { Say ("STAMP=" + $stamp) }
exit 0
