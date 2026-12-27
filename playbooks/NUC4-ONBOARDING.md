---
note: NUC 4 worker onboarding (plug-in slot)
updated: 2026-12-25
owner: hermes
priority: 1
tags: [rules, fleet, nuc4, onboarding, worker]
---
> Staged proposal for `01-RULES/NUC4-ONBOARDING.md`. Not live. NUC 4 gets no jobs until Boss says "add NUC 4", every preflight gate passes, and registration marks it ready.

# NUC 4 onboarding (zero-mistake plug-and-play)

NUC 4 is the next worker beside NUC 2 and NUC 3. Hermes onboards it with the staged scripts below. Do not guess a host, path, hash, or key. Anything marked TO FILL AT INSTALL is read from the named live source first.

## Roles that never change
- NUC 1 stays the head and orchestrator host. It does not run worker jobs.
- Scar and Acer are never workers. Scar still receives every sync and update, and the 5/5 check always includes Scar.
- Model stays DeepSeek V4.1 Flash, context 1,000,000. No other first choice.
- Worker gate is fresh live RAM under 92% with a 14-job cap per worker and no RAM reserve (`max_jobs` null uses the default 14 cap; NUC 2 and NUC 3 run with that default today).
- The Reviewer slot stays as installed. Onboarding never edits reviewer files and never turns the Reviewer on or off.
- SOUL.md is locked. Onboarding may copy the existing worker SOUL onto NUC 4 and compare hashes. It never edits SOUL.md content.
- Background jobs stay silent (local / log only). No "Cronjob Response" chat posts.

## Live baseline checked on NUC 1 (Dec 25, 2026)
- `C:\AI\device-router\config.json`: devices are `nuc` (head, local), `scar` (disabled), `acer` (disabled), `nuc2` and `nuc3` (`ram_gate_pct` 92, `max_jobs` null; `reserve_gb` is a legacy key the router ignores). `balance_devices`, `difficulty_map`, and `overflow_order` list only `nuc2` and `nuc3`. No `nuc4` yet. No SSH alias `nuc4` yet.
- Live orchestrator still names workers nuc2 and nuc3 in code. `C:\AI\orchestrator\workers.json` is not live yet. The dynamic registry is the staged To-Do #2 design: a node gets work only when `role: worker` and `state: ready`, and the file is re-read every tick.
- Until that registry is live, the router config is what actually sends jobs. Registration therefore updates both `workers.json` and `device-router\config.json`, and it adds NUC 4 to the router lists only when every gate passed.
- SSH aliases on NUC 1 today: `acer`, `scar`, `nuc2`, `nuc3`.
- Reviewer config `C:\AI\orchestrator-home\orchestrator\reviewer.json` is installed with `enabled: false` (Boss turns it on or off in plain words). Leave that file byte-identical.

## NUC 2 / NUC 3 worker baseline NUC 4 must match
- Hermes v1.1.0 at `C:\hermes\payload`. Python at `C:\hermes\payload\tools\python-3.14.9+20261021-win32-x64\python.exe`.
- Web app on port 9120, bound to that machine's Tailscale IP. `/api/status` returns HTTP 200.
- Syncthing folders: `hermesvault`, `hermes-skills`, `hermes-plugins`, `ai-projects`.
- Worker files on the node: `C:\AI\device-router\worker.py`, `worker.json`, `worker-watchdog.ps1`.
- Never sleep or hibernate.
- Worker SOUL copied byte-identical from NUC 2/NUC 3 and left read-only. Compare hashes; do not rewrite.
- No gateway-only NUC 1 services, no orchestrator, no cron jobs on NUC 4.

## Preflight (dry-run by default)
Run on NUC 1:

```
python scripts\nuc4-bootstrap-preflight.py --fixture <checks.json>
```

Every gate must PASS before NUC 4 is marked ready:
1. Target is `nuc4`. Scar, Acer, NUC, and NUC 1 are refused.
2. The command runs on NUC 1 (hostname `NUC`).
3. Tailscale lists `nuc4` online.
4. SSH key login round-trip returns hostname `NUC4`.
5. Syncthing on NUC 4 has the four folders and is connected.
6. Gateway `http://<nuc4-tailscale-ip>:9120/api/status` returns HTTP 200.
7. Hermes payload and Python are present.
8. Free RAM on NUC 4 is at least 2.0 GB at install. Later job packing uses fresh live RAM under 92% with at most 14 jobs per worker.
9. Free disk on C: is at least 40 GB.
10. SOUL.md hash is unchanged from the recorded baseline.

A missing remote value is PLACEHOLDER, not PASS. PLACEHOLDER means NUC 4 is not ready. Dry-run does not probe the network and does not write.

## Registration (idempotent, staged unless Boss approved live)
- `workers.json`: add `{"id":"nuc4","name":"NUC 4","ssh":"nuc4","role":"worker","state":"planned"}` if missing. If the file is missing, seed `nuc2` and `nuc3` as ready and `nuc4` as planned.
- Only when every gate PASSed: set `nuc4` to `state: ready`, and add `devices.nuc4` = `{"ssh":"nuc4","ram_gate_pct":92,"max_jobs":null}`. Also add `nuc4` once to `difficulty_map.hard`, `difficulty_map.easy`, `overflow_order.hard`, `overflow_order.easy`, and `balance_devices`.
- If any gate failed or is still a placeholder: leave `nuc4` planned (or absent from the router) and do not put it in the rotation.
- Never change `devices.scar` or `devices.acer`. They stay disabled.
- Never write SOUL.md.
- A second run makes no further change.
- `--apply` writes only inside this staging folder unless `--live-approved` is also passed. This staging task never passes `--live-approved`.

## Steps
1. Dry-run preflight. Fix or report every FAIL or PLACEHOLDER first.
2. Timestamped backup of `C:\AI\device-router\config.json` and, if present, `workers.json`.
3. After Boss approves, install NUC 4 to match the NUC 2/NUC 3 baseline: Tailscale alias `nuc4`, Tailscale-only SSH from NUC 1, Hermes payload, worker config, Syncthing, never-sleep, gateway on 9120.
4. Re-run the gates live: SSH hostname, gateway HTTP 200, Syncthing connected, SOUL hash parity, one tiny read-only test job on NUC 4 returns `Verdict: PASS`.
5. Only then register NUC 4 as ready in `workers.json` and in `device-router\config.json`.
6. Run the Obsidian slot update and verify 5/5 sync.
7. If any gate fails: restore the backup, leave NUC 4 out of rotation, report the failed gate first.

## Auto-Obsidian rule (mandatory)
- Onboarding MUST update the matching Obsidian files: `01-RULES/WORKFLOW-MAP.md`, `00-HOME.md`, `Sync.md`, and the daily log `01-DAILY/YYYY-MM-DD.md`. It also creates `Hermes/Memory/live/worker-NUC4-MEMORY.md` if that note is missing.
- `nuc4_obsidian_sync.py` writes only a vault copy inside staging unless `--live-approved`. It is idempotent: each block has `<!-- worker-slot:nuc4 -->`, so a second run changes nothing.
- It refuses to write while NUC 4 is not ready, and it refuses any path named SOUL.md.
- Verify 5/5: the marker is read back on NUC 1, NUC 2, NUC 3, Scar, and Acer. Pending is not synced. Scar is always included.
- Later, Hermes does this Obsidian update and the 5/5 check itself whenever it onboards or changes the fleet. No manual vault edits. Never SOUL.md.

## Rollback
Restore the backed-up router config and `workers.json`, set `nuc4` back to `planned` or remove `devices.nuc4`, and confirm Scar and Acer are still disabled. NUC 4 stays listed as a slot with no jobs.

## TO FILL AT INSTALL
- NUC 4 Tailscale IP and the `nuc4` SSH alias (from `tailscale status` and `ssh -G nuc4` on NUC 1).
- Syncthing device IDs, read from each `config.xml`, never printed.
- NUC 4 `.env` values, entered securely, never printed and never stored in the vault.
