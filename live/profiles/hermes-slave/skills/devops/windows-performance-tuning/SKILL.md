---
name: windows-performance-tuning
description: "Free GPU/RAM/CPU on this Windows host for local AI."
version: 1.0.0
author: Hermes Agent
license: MIT
metadata:
  hermes:
    tags: [windows, performance, vram, ram, startup, lm-studio]
---

# Windows host performance tuning (VRAM / RAM / CPU)

## When to Use

A job says "free up VRAM/RAM/CPU", "the laptop is slow for local AI", "make the local model fit in 8 GB",
or asks for a before/after resource report on this machine. Also load before benchmarking a local model,
so the baseline and the post-change numbers are measured the same way.

## Hard rules

1. **Attribute before you kill.** The top VRAM/RAM holder on this host is normally the inference server
   itself, not "background bloat"; shrinking its placement/config beats stopping twenty small apps.
2. **Only idle consumer bloat is fair game.** Never stop host agents, coding agents, terminals, the
   gateway, the editor, or anything a job names as protected. Check for visible windows / active logs first.
3. **Read-only by default; escalate only with Boss at the keyboard.** The shell has no admin token, so
   `HKLM`, `Software\Policies`, services, tasks and `Remove-AppxProvisionedPackage` all need a UAC click.
   `Start-Process powershell -Verb RunAs -ArgumentList '-NoProfile','-ExecutionPolicy','Bypass','-File',<ps1>`
   works only while he is physically there; unattended it returns *"The operation was canceled by the user"*
   within seconds. Write the script so it **appends to a log file after every step** — you cannot see an
   elevated process's stdout, so the log is the only progress signal. Account `skyla` is in Administrators;
   the limit is UAC, not group membership.
4. **Report only what you can defend.** Say which deltas are real committed savings and which are
   working-set/cache movement (see pitfalls). Fabricated wins are worse than "nothing to free here".

## Procedure

1. **Baseline, batched into one turn:**
   - `nvidia-smi` (full text) — memory used/total, util, pstate, power draw vs cap, clocks.
   - Per-process VRAM: WDDM does **not** report it — `nvidia-smi` prints `N/A` for every row. Use
     `powershell -NoProfile -Command "(Get-Counter '\GPU Process Memory(*)\Local Usage').CounterSamples | Where-Object CookedValue -gt 20MB | Sort-Object CookedValue -Descending"`.
   - RAM: `(Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory` (KB) and `TotalVisibleMemorySize`;
     commit = `TotalVirtualMemorySize - FreeVirtualMemory`.
   - CPU: `(Get-Counter '\Processor(_Total)\% Processor Time' -SampleInterval 3 -MaxSamples 3)` — take the last sample only.
   - Inventory: `Get-Process | Group-Object ProcessName` with summed `WorkingSet64`, and
     `Get-CimInstance Win32_Process -Filter "Name='<exe>'"` for command lines (the real config lives there:
     `--n-gpu-layers`, `--ctx-size`, `--cache-type-k`).
2. **Find the actual owner** from the attribution counter, then read its command line. A model that only
   partially fits is offloaded by *layer count*, and that number plus the KV cache type is the whole story.
3. **Non-admin trims that are safe and reversible:**
   - Startup: disable by writing `HKCU\Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run`
     for the entry name, `REG_BINARY` = `03 00 00 00` + 8 zero bytes. This is what Task Manager does and it
     keeps the `Run` value intact, so re-enabling is one click — never delete the `Run` value.
   - Widgets: `Get-AppxPackage MicrosoftWindows.Client.WebExperience | Remove-AppxPackage` (reinstallable from the Store).
   - Game bar: `HKCU\System\GameConfigStore\GameDVR_Enabled=0` and `HKCU\...\GameDVR\AppCaptureEnabled=0`.
   - Idle per-user apps worth stopping: the Adobe CC stack (`Adobe Desktop Service`, `AdobeIPCBroker`,
     `CCXProcess`, `CoreSync`, `Creative Cloud Helper`, `Adobe Crash Processor`), `ms-teams`,
     `OneDrive.Sync.Service`, `PhoneExperienceHost`. Expect **tens of MB total** — this is tidiness, not a win.
4. **Know the ACL walls.** `reg add` / `Set-ItemProperty` on `HKCU\...\Explorer\Advanced` (e.g. `TaskbarDa`)
   and `HKCU\Software\Policies\Microsoft\Edge` fail with *Access is denied* / PowerShell *"unauthorized
   operation"* even though it is HKCU. Do not retry variants — report the elevated HKLM equivalent:
   `reg add "HKLM\SOFTWARE\Policies\Microsoft\Edge" /v StartupBoostEnabled /t REG_DWORD /d 0 /f`
   (+ `BackgroundModeEnabled`). GPU-heavy Electron browsers also run preload/background helper processes
   that cannot be trimmed without closing the user's tabs — say so rather than killing renderers.
5. **Power/GPU:** `powercfg /getactivescheme`, `powercfg /query SCHEME_CURRENT SUB_PROCESSOR PROCTHROTTLEMIN`,
   and `nvidia-smi --query-gpu=pstate,power.draw,power.default_limit,clocks.gr,clocks.max.gr`. The ASUS plans
   ("Turbo") already run AC min processor state at 100 % with no throttling. "Already tuned" is a valid finding —
   do not invent a change to have something to report.
6. **Local model memory:** see `references/lmstudio-tuning.md` for LM Studio paths, the `lms` CLI, KV-cache
   quantisation via the Python SDK, and why overrides do not persist under JIT loading — plus the
   "restore the server after an unload" recipe at the end of that file.
7. **Leave the endpoint serving.** Any step that unloads or evicts the model is not finished until one instance
   is resident again: `lms ps` lists it and a real chat completion returns 200. An unload left behind shows up
   in Boss's Desktop chat as `HTTP 400: No models loaded`, so reload it yourself before reporting done.
8. **Only one inference engine owns the card.** A second server (another runtime, a bigger model) must not be
   started until the first one's VRAM is actually released — see the `lms server stop` / engine-exclusivity
   pitfalls below. Two engines on this 16 GB box each reserve a ~20 GB expert arena and crash each other's loads.
7. **Report:** before/after bullets (used vs free, CPU busy vs idle, what was trimmed), the exact commands run,
   anything blocked on elevation, and the vault path. Write the analysis to the HermesVault, not only to chat.

## Verified numbers on this host (G533ZW: RTX 3070 Ti 8 GB, 16 GB RAM)

- `local-qwen` = Huihui-Qwen3.5-9B Q4_K_M, 32 layers, 4 KV heads, head_dim 256.
  KV per token = 128 KiB at f16, so **64 K = 8.0 GiB** (q8_0 4.25, q4_0 2.25) against 6.1 GiB of weights.
  **64 K never fully fits an 8 GB card**; llama.cpp spills KV to system RAM. Prompt speed collapses
  ~1,600 → ~190 t/s when it does.
- `--parallel 1` is worth more than any debloat: 28.6 → **62–66 t/s** at 64 K (parallel 4 splits 64 K into
  4 × 16 K slots and halves generation). Set it with
  `lms load <key> -c 65536 --parallel 1 --gpu max -y` (`maxParallelPredictions` is ignored by the Python SDK).
- q8_0 KV saves ~660 MiB (7,959 → 7,300 MiB) but the SDK cannot combine it with parallel 1; parallel 1 + f16
  beats parallel 4 + q8_0 (62 vs 33 t/s).
- Idle desktop VRAM with no model loaded: **61–215 MiB**. Anything near 8 GB is the inference server, full stop.

## Pitfalls

- **PowerShell traps that cost an hour:** `Wait-Process -Timeout` returns `void`, so
  `if (-not ($p | Wait-Process -Timeout N))` is *always* true and kills a perfectly good uninstaller — use
  `$p.WaitForExit($ms)`. `$args` is an automatic variable, so a function parameter named `$args` breaks every
  `Start-Process` call inside it. Use `*.cmd` shims for npm/npx.
- **Adobe removal recipe that actually exits 0:** kill `Adobe Crash Processor`, `Adobe Desktop Service`,
  `AdobeIPCBroker`, `CCXProcess`, `CoreSync`, `Creative Cloud*` first, then run
  `"C:\Program Files (x86)\Common Files\Adobe\Adobe Desktop Common\HDBox\Uninstaller.exe" --uninstall=1
  --sapCode=PHSP|LRCC|UXPW --productVersion=… --productAdobeCode=… --productName=… --mode=2` (silent, <1 s per
  product). `AdobeCleanUpUtility.exe` is usually already gone. Deleting the leftover folders afterwards fails
  with *access denied* until the respawning `Adobe Crash Processor.exe` is killed in the same elevated pass.
- **The bundled `llama-server.exe` cannot be launched from a shell** on this box:
  `api-ms-win-crt-heap-l1-1-0.dll` is missing from `System32` (only `System32\downlevel` has the UCRT
  forwarders), so it dies with 0xC0000135. Drive loads through `lms` or the Python SDK — never by hand.
- **Working-set trimming is not freed memory.** Windows evicts mmapped GGUF pages from a process's working set
  under pressure, so "free RAM" can jump by gigabytes and snap back when the model reloads. Compare at rest,
  after any reload, and report real app-exit savings separately and plainly.
- **Never unload a model mid-request.** llama.cpp logs `slot print_timing` / `prompt processing` every ~3 s;
  log mtime < 6 s means it is busy. Long-context jobs (11K–28K-token prompts) run for minutes — wait for a gap
  or report the change as prepared-but-not-applied.
- **`lms server stop` does not free the card; `lms unload` does.** Stopping the LM Studio server leaves the
  loaded instance resident (`lms ps` still lists it, ~7 GB still held), so the next engine gets a shrunken
  expert cache and thrashes. Unload by identifier — including the `:2` instance a JIT reload leaves behind —
  then confirm `nvidia-smi --query-gpu=memory.used` reads ~0–50 MiB before starting anything else.
- **One inference engine at a time.** Two engines each try their full RAM arena; the second falls back to
  mmap-experts, the GPU cache collapses to ~100 experts, and both oscillate. Before every start:
  `netstat -ano | grep :<port>`, `nvidia-smi --query-gpu=memory.used`, and kill leftover engine processes by
  name. Killing the shell wrapper does not kill the engine — stop by process name, not by session.
- **A "ready" handshake is not proof the engine survived.** Servers print/save ready while the engine is still
  finishing, and a start can read ready and die seconds later. Verify with VRAM actually held plus one real
  chat completion, never with the ready file alone.
- **A "GENERATING" status can be someone else's health probe.** Small `{"content":"say OK"}` requests with
  `max_tokens: 8` keep a local model pinned at 27–80 % GPU forever; that is not idle load you can reclaim.
- Per-process GPU attribution is one counter away, but it names the *inference server*, not the child CUDA
  context — a model taking 7.8 of 8.2 GB is the config, not "Windows bloat".
