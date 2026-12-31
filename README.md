# hermes-core

Private repository for the Hermes pieces Boss cares about. Everything here is reviewed before it goes live. This repo is PRIVATE.

## What is in this repo

- `plugins/hermes-wake/`: the Hermes wake plugin (Python plugin code: __init__.py, wake_engine.py, wake_note.py, tests) plus the Rust collector under `collector/` and its docs.
- `plugins/refusal-router/`: the DeepSeek smart router plugin (code, router.yaml, plugin.yaml, tests). router.yaml stores only environment variable names for keys (for example `api_key_env: OPENKODO_API_KEY`), never key values.
- `plugins/cost-footer/`: the cost footer plugin (code, prices table, tests, refresh helper script) and its settings file `cost-footer.json`, which holds only the enabled flag and no keys.
- `plugins/wise-spend/`: token-wise spending planner (Rust crate, zero external crates, tests, CLI, 16-turn before/after token estimate). Staged prebuild, not installed; see its README.
- `orchestrator/`: orchestrator scripts (handoff.py, orchestrator.py) and the reviewer slot script (reviewer_slot_live.py).
- `scripts/admin/`: Windows admin setup scripts (`admin-setup-hermes.ps1`, which raises Hermes scheduled tasks to Highest), the Startup folder launchers (`startup-vbs/`; the device-router worker launcher starts it non-elevated in the normal interactive desktop session, see `docs/WORKER-START-BREAKAWAY.md`), and the worker start installer (`worker-start/install-worker-start.ps1`).
- `review-signature/`: review signature system (ledger, commit trailer, PR comment block, re-review queue).
- `rules/rules.md`: Boss's standing rules for Hermes (copied from the Obsidian vault, Hermes/Memory/rules.md).
- `vault/JOBS.md`: the Hermes job board note (copied from the Obsidian vault, Hermes/JOBS.md).
- `playbooks/`: the Obsidian vault 01-RULES playbooks (workflow map, proactive playbook, PR handling, and others).
- `MANIFEST.txt`: included files with sha256, size and source.
- `.gitignore`: patterns kept out of git.

## What is excluded and why

- `.env`, `auth.json`, `hosts.yml`, any file holding API keys, tokens, cookies or browser profile data. Credentials never belong in git.
- Private vault notes: Hermes/Life, 01-DAILY, 00-INBOX, and other personal or daily notes. Only the shared rules, job board and 01-RULES playbooks are copied.
- Machine specific config that carries keys, live runtime state (router served-by, limit alerts, rotate state, usage counters, logs), and caches.
- Editor and backup clutter: backup copies, sync-conflict copies, __pycache__, .pyc files, logs.
- Anything that fails the pre-push secret scan. The scan greps for key prefixes (sk-, ghp_, gho_, github_pat_, xoxb, AIza, AKIA, HF_), Bearer tokens, password/secret/token/api_key assignments, and private key headers. A single hit aborts the push.

## How changes go in

1. Create a branch from `main`. Never commit directly to `main`.
2. Make the change and run the secret scan over the tree before pushing. Zero hits required.
3. Push the branch and open a PR against `main` (gh pr create).
4. Every PR needs a review signature line from the reviewer (name, date PT, and Signed-off: <reviewer>) in the PR body or a review comment. No signature, no merge.
5. Only Boss gives the OK to publish or put a change live. Merging to `main` happens only after Boss's OK.

## First import

First import pushed from worker host NUC2 on Dec 26, 2026 (PT). See `MANIFEST.txt` for file origins.
