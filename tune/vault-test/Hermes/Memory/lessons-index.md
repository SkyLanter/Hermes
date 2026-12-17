# Lessons index (where the rules and lessons live)

## Game rules card (short, read every job)
- `C:\AI\shared\hermes-tuning\b\config\GAME-RULES.md` (~12 KB): the 22 recurring game-job
  mistakes as short rules. Vault mirror: `C:\Users\skyla\Documents\HermesVault\99-TUNE-TEST\04-RESOURCES\GAME-RULES.md`.
- Source of truth at merge: the rules card is deployed into the worker prompt and brief
  templates (see `proposed-live\game-rules-switch.md` in repo-B).

## Archive lessons log (full stories, read only when a rule needs context)
- `C:\hermes\home\jobs\games\GAME-QUALITY-LESSONS.md` (~58 KB, append-only; never edit or
  delete old lines, only append new lessons at the end).
- Use it when a rule in the card is unclear, or when a new mistake needs writing down: add
  the story here, then add the one-line rule to the card.

## Skill-level lessons
- `system-map` skill: the true picture of setup (machines, routing, queue paths, gates).
- `job-runbook`: start/finish order for every dispatched job.
- `self-check-before-submit`: prove it, then submit.
- `hermes-cost-saving`: batching and budget rules (under ~150 model calls per job).
- `boss-corrections`: when Boss corrects you, save the rule as a skill.
- `hermes-agent`: configuring, extending or troubleshooting Hermes itself.

## Standing rules about lessons
- One lesson = one imperative rule + why; no log narration, no dates in the rule.
- A repeated mistake becomes a rule line in the card and a line in the matching skill.
- Never put secrets or personal data in lessons or the vault.
