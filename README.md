# hermes-core

Private repository for the Hermes pieces Boss cares about. Everything here is reviewed before it goes live. This repo is PRIVATE.

## What is in this repo

- `plugins/hermes-wake/`: the Hermes wake plugin (Python plugin code: __init__.py, wake_engine.py, wake_note.py, tests) plus the Rust collector under `collector/` and its docs.
- `plugins/refusal-router/`: the DeepSeek smart router plugin (code, router.yaml, plugin.yaml, tests). router.yaml stores only environment variable names for keys (for example `api_key_env: OPENKODO_API_KEY`), never key values.
- `plugins/cost-footer/`: the cost footer plugin (code, prices table, tests, refresh helper script) and its settings file `cost-footer.json`, which holds only the enabled flag and no keys.
- `orchestrator/`: orchestrator scripts (handoff.py, orchestrator.py) and the reviewer slot script (reviewer_slot_live.py).
- `scripts/admin/`: Windows admin setup scripts (`admin-setup-hermes.ps1`, which raises Hermes scheduled tasks to Highest) and the Startup folder launchers that start Hermes, the device router and Syncthing elevated (`startup-vbs/`).
- `review-signature/`: review signature system (ledger, commit trailer, PR comment block, re-review queue).
- `rules/rules.md`: Boss's standing rules for Hermes (copied from the Obsidian vault, Hermes/Memory/rules.md).
- `vault/JOBS.md`: the Hermes job board note (copied from the Obsidian vault, Hermes/JOBS.md).
- `playbooks/`: the Obsidian vault 01-RULES playbooks (workflow map, proactive playbook, PR handling, and others).
- `design/`: staged design notes and patch artifacts (for example `design/omh-big-steals.md`, the OMH 7.0.0 big steals design, with its reviewed patch `design/omh7-steals-r4.diff`).
- `skills/code-review-loop/SKILL.md`: the updated reviewer skill rules (same-packet same-SHA review, P0 to P3 severity, re-review ratchet).
- `scripts/lazy_skills.py`: the lazy-loaded skills tool (stdlib Python: apply, rollback, catalog, check). Adds `fallback_for_tools: [skill_view]` to hide skills from the prompt index while skill_view and skills_list still work.
- `skills/skill-router/SKILL.md`: the visible router skill that points the model at the generated skill catalog and skills_list.
- `design/lazy-loaded-skills.md`: the lazy-loaded skills design, measured numbers and rollout notes.
- `scripts/outcome_watch.py`: the approve-once drift-checking goals watcher (stdlib Python). One approval fingerprint bound to metric, target, direction, keep, folder and budget; two out-of-range looks open one fix row in the vault queue; silent local log, no model call.
- `skills/watched-outcome/SKILL.md`: the watched-outcome skill v2.0.0 (approve-once registry, no per-look model routine).
- `design/approve-once-drift-goals.md`: the approve-once drift-checking goals design, rollout steps, conflict check and test coverage.
- `tests/`: repo-side tests for staged items (for example `tests/test_omh7_steals.py`, `tests/test_lazy_skills.py`, `tests/test_handover_mode.py`, `tests/test_outcome_watch.py`).
- `orchestrator/handover_mode.py`: handover mode helper (stdlib Python: done-when contract parser and gate, print-only command refusal, one-line review signature, fixed acknowledgement line). Used by `orchestrator/orchestrator.py` and `orchestrator/handoff.py`.
- `design/handover-mode.md`: the handover mode design, the staged patches and their verify commands.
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
