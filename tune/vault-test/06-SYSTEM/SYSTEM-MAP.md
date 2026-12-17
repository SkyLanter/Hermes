---
name: system-map
description: Use when you need the true picture of Hermes, the machines, routing, queues or gates. Load before answering setup questions.
---

# System map (Hermes on the NUC, 3 machines)

The true picture of the setup. Facts between the FACTS markers are generated from the live
configs by `gen_system_map.py`; the rules outside them are hand-written. If the generator
prints DRIFT, fix this rule text or the config it drifted from.
Vault copy: `C:\Users\skyla\Documents\HermesVault\99-TUNE-TEST\06-SYSTEM\SYSTEM-MAP.md`.

## Machines (job routing)

- NUC = the brain: holds Hermes, the device-router and the queues. It takes jobs first
  while its RAM is under 80%.
- Overflow when the NUC is at/over 80%: hard jobs (builds, coding, Playwright) go to Scar;
  easy jobs (writing, marketing) go to Acer. Each laptop takes jobs while its RAM is under 85%.
- If one laptop is full or offline, use the other one. If all machines are full (or the queue
  is paused), the job waits in the queue. RAM is the only gate on the live queue (no fixed job
  caps; `max_jobs` is unlimited); the test dispatcher caps its single NUC at 2 jobs.
- Never assume a laptop has no gateway or no Hermes: all three run Hermes and the same
  refusal-router plugin (synced); only the NUC runs the dispatcher.

## App agents

- Three app agents: Retarded Hermes (on the NUC), Scar, Acer. Each is a Hermes gateway bound
  to its machine.
- `hermes-slave` (profile `hermes-slave`) runs queue jobs first; it is the worker profile.
  Retarded Hermes (default profile, home config) only directs and chats, it does not queue
  jobs itself. Tuning/test runs use profile `hermes-tune` (separate home, never live queues).

## Model rule (smart router: refusal-router plugin)

- DeepSeek V4.1 Flash 1214 only, everywhere: main chat, delegation, subagents, vision/image checks.
- Order for every main-agent call: OpenKodo first. Only when OpenKodo is limited or down does
  the call move to the split between OpenCode Go and GOAT (Command Code): 30/70 until
  Sun Dec 20 2026 4 PM PT, then 50/50 (session-hash split). No rotation across the whole chain.
- When all three are limited, the call queues and retries the chain (120 s) - it never falls
  back to Hermes's own active model.
- The provider removed on Dec 15 2026 is never called and has no provider block. No other
  model family and no unfiltered variant is ever used. The `-fast` / `-ultrafast` variants
  are not used.
- Profile main model, vision model and vision fallback chain are in the FACTS block; the
  router file is `C:\hermes\home\plugins\refusal-router\router.yaml` (hot-reloads on save).
- Off switch: `enabled: false` in router.yaml. Plugin code or main config changes need a
  gateway restart; desktop app needs close and reopen.

## Queues and job paths

- Live: queue files `C:\AI\shared\jobs\queue\*.md`, jobs run in `C:\AI\jobs-local\<key>\`,
  worker inbox `C:\AI\device-router\inbox\`, state `C:\AI\device-router\state\<key>.json`,
  config `C:\AI\device-router\config.json`.
- Test (tuning): queue `C:\AI\shared\jobs-tune\queue\*.md`, jobs in
  `C:\AI\shared\jobs-tune\jobs-local\<key>\`, status `C:\AI\shared\jobs-tune\device-router-status.json`,
  config `C:\AI\shared\hermes-tuning\test-dispatcher\config.json`. Test runs only in profile
  `hermes-tune` on the NUC and never writes to live paths.
- A job folder holds `brief.md`, `progress.md`, `result.md`, `done.json` and `work\`.
- Dispatcher files: live `C:\AI\device-router\dispatcher.py` and `worker.py`.

## Pipeline gates (every dispatched job)

1. Read `brief.md` (only scope authority) and rules card `C:\AI\shared\hermes-tuning\b\config\GAME-RULES.md`;
   game jobs: archive `C:\hermes\home\jobs\games\GAME-QUALITY-LESSONS.md` only when needed.
2. `progress.md` in the job root after every step; reread it after any compaction.
3. Self-check before submit: numbers ledger + fresh full re-read of `result.md`;
   Playwright playtest of the real page when the job builds one; fix what you find.
4. `done.json` gate: schema `hermes-done/1` with status, self_score, loops, loop_scores,
   ledger_ok, processes_stopped, commits, open_items; no `done.json` = not finished.
5. Review: pass needs a real self-score of 9/10 or better after at least 5 self-review loops
   (loop table in `result.md`), ending `Self-score: X/10` and `Completed N loops`.
6. Verify-before-done: re-read or re-run the changed thing in this turn and give the proof;
   never cover a failure with success wording.

## Hard rules

- Never print, copy or quote secrets (keys, tokens, passwords); key NAMES only.
- Never kill, stop or restart a process you did not start; never touch the live gateway,
  live dispatcher/worker, or switch Hermes profiles.
- No scheduled tasks or cron jobs unless the brief says so (ships as proposed-live files).
- Low cost: batch reads, keep outputs short, new unrelated task = new session.
- Memory is vault-first: MEMORY.md/USER.md stay lean and point to the vault notes in
  `C:\Users\skyla\Documents\HermesVault\99-TUNE-TEST\Hermes\Memory\_INDEX.md`.
- Hermes docs: skill `hermes-agent`, https://hermes-agent.nousresearch.com/docs.

## Refresh (after any config change)

1. Run `gen_system_map.py` (writes the FACTS block here and the vault copy).
2. Deploy from repo-B: skills and vault parts via `C:\AI\shared\hermes-tuning\repo-B\tools\deploy-test-B.ps1`.
3. Run `gen_system_map.py --check` (exit 0 = copies match configs; exit 1 = stale or DRIFT).
4. Lint: `skill_lint.py` on this folder, `memory_lint.py` on the profile memories.
5. Quiz: `quiz.md` in this folder (10 questions); a fresh `hermes -p hermes-tune -z ... -s system-map`
   session should score 9/10 or better.

## Generated facts

<!-- FACTS:BEGIN -->
generated: by tools-b/system_map/gen_system_map.py from the live configs (read-only, key names only, no secrets) - do not edit this block by hand

profiles (model / vision / webapp):
  default: main=custom:openkodo/deepseek-v4.1-flash-1214; vision=custom:openkodo/deepseek-v4.1-flash-1214 (fallbacks: opencode-go/deepseek-v4.1-flash, commandcode/deepseek/deepseek-v4.1-flash); webapp=http://100.87.220.115:9120 (host 100.87.220.115, port 9120); providers=openkodo; custom_providers=strata
  hermes-slave: main=custom:openkodo/deepseek-v4.1-flash-1214; vision=custom:openkodo/deepseek-v4.1-flash-1214 (fallbacks: opencode-go/deepseek-v4.1-flash, commandcode/deepseek/deepseek-v4.1-flash); webapp=http://100.87.220.115:9121 (host 100.87.220.115, port 9121); providers=openkodo; custom_providers=strata
  hermes-tune: main=custom:openkodo/deepseek-v4.1-flash-1214; vision=custom:openkodo/deepseek-v4.1-flash-1214 (fallbacks: opencode-go/deepseek-v4.1-flash, commandcode/deepseek/deepseek-v4.1-flash); webapp=http://100.87.220.115:9122 (host 100.87.220.115, port 9122); providers=openkodo; custom_providers=strata
router (refusal-router, live):
  enabled=true; chain=openkodo,opencode_go,commandcode; rotation_mode=off; all_limited_wait_s=120; split_mode=session_hash; split_ratio_goat=0.7; fallback=empty; trigger_models=deepseek-v4.1-flash,deepseek-v4.1-flash-1214; provider_blocks=commandcode,opencode_go,openkodo
live-dispatcher:
  enabled=true; primary=nuc; devices: nuc(ram<80, max_jobs=unlimited); scar(ram<85, max_jobs=unlimited); acer(ram<85, max_jobs=unlimited); difficulty_map: hard=scar>acer; easy=acer>scar; max_retries=2; job_timeout_min=240; review: enabled=true, pass_score=9, min_loops=5, max_loops=2, mode=hermes-self; slack=true target=slack:C0CQTK01328
test-dispatcher:
  enabled=true; primary=nuc; devices: nuc(ram<80, max_jobs=2); difficulty_map: hard=nuc; easy=nuc; max_retries=2; job_timeout_min=240; review: enabled=true, pass_score=9, min_loops=5, max_loops=2, mode=hermes-self; slack=false
device-router status JSON (test queue): enabled=true (volatile snapshot fields not copied, so this block stays deterministic)

DRIFT: none (generated facts match the hand-written rules)
<!-- FACTS:END -->
