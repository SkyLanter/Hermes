# Proposed live change: nightly skill curator (5:30 AM PT, Acer)

Status: PROPOSED - nothing scheduled. Applied only at merge, after approval.
Batch B job 3 (test copy). Everything below was built and tested on the hermes-tune
test profile; the live profile is untouched.

## What it does

Every night at 05:30 PT the Acer (easy-job machine) runs one command:

    python C:\AI\shared\hermes-tuning\tools-B\skill_curator\curator.py --skills-root C:\hermes\home\skills\tuning
    (live run requires config.json "live_roots_enabled": true; test copy default = false)

1. Reads new lessons from `C:\AI\shared\hermes-tuning\b\lessons-inbox\*.jsonl` since the
   last run (state: `b\curator\state.json`).
2. Groups similar lessons. A lesson repeated 2+ times becomes a patch on the owning
   skill (skill_hint or best match in the pack); singles wait in `pending`.
3. Patch wording is written by DeepSeek V4.1 Flash 1214 through the normal router
   (`hermes -p hermes-tune -z`). No Opus, no Claude/Astra, no outside reviewer.
4. Self-run guards, all in code:
   - size cap: SKILL.md <= 8,000 bytes, tuning pack <= 64,000 bytes (`config.json`);
   - backup: previous skill copied to `b\curator\backups\<time>\<skill>\` + sha256 manifest,
     last 14 runs kept;
   - self-test: `selftest.py` scores BEFORE/AFTER (skill_lint hard checks + cases\<skill>.json
     required/forbidden phrases + the repeated lesson's key terms);
   - auto-rollback: any hard failure or after < before restores the backup and proves the
     restored sha256 matches the manifest; logged as ROLLBACK.
5. Staging (`skills\tuning\_staging\<name>\` with meta.json): bad/missing meta or
   calls < 10 rejected to backup; duplicates/owner_skill merged through the same guards;
   valid new skills promoted only when lint, caps and self-test pass.
6. Writes `b\curator\reports\<date>.json` + `.md`, mirrored to
   `HermesVault\99-TUNE-TEST\05-HERMES-OUTPUTS\curator\` (live: HermesVault outputs folder).

## The ready script

`tune\proposed-live\nightly-curator.ps1` runs the curator, appends stdout to
`b\curator\logs\curator-<date>.log` and exits with the curator's exit code.
It is NOT deployed by `deploy-test-B.ps1` (proposed-live is never deployed); at merge
copy it next to `curator.py` in the live tools folder. Run it by hand once on the Acer
before scheduling:

    powershell -NoProfile -ExecutionPolicy Bypass -File C:\AI\shared\hermes-tuning\tools-B\skill_curator\nightly-curator.ps1

Tested on Dec 16 2026 against a temp copy: `-SkillsRoot <temp copy>` exited 0 and wrote
`b\curator\logs\curator-2026-12-16.log` (start line, NO_CHANGES because the state was
already processed, exit 0).

R1-B B3/B6 rehearsal (Dec 17 2026, test-only): `tests\test_curator.py` test 21 copies parts of the
real live default skills folder (`C:\hermes\home\skills\productivity`, read-only) plus the
tuning pack into `%TEMP%`, flips `live_roots_enabled: true` in a temp config, and runs this exact
ps1 through a PowerShell subprocess with pass-through dirs: first with `-ForceWorse -NoLlm` to
prove the scheduled shape backs up, fails the self-test and auto-rolls back to identical hashes
(manifest verified), then a clean run that logs `[APPLIED] job-runbook`. The real live folder is
hash-checked unchanged and `C:\hermes\home\skills\tuning` must not exist. Extra rehearsal
params: `-Config -Inbox -State -Backups -Reports -Mirror -NoMirror -DryRun -ForceWorse -NoLlm`.

## Task Scheduler (only at merge; NOT created now)

    schtasks /Create /TN "Hermes nightly skill curator" /SC DAILY /ST 05:30 ^
      /TR "powershell -NoProfile -ExecutionPolicy Bypass -File C:\AI\shared\hermes-tuning\tools-B\skill_curator\nightly-curator.ps1"

- Daily 05:30 local (PT), Acer only; runs as the logged-in user, no admin.
- The task must not overlap the live dispatcher window; if a job is running the curator
  is a cheap (< 2 s when there are no new lessons) separate process, so no lock is needed.
- To stop: `schtasks /Delete /TN "Hermes nightly skill curator" /F` (or disable it).

## Merge-time edits (needed before the live schedule can run)

0. **R1-B B3/B6 allowlist (new)**: `curator.py` has a narrow allowlist `LIVE_SKILL_ROOTS` with the
   two exact live skills folders `C:\hermes\home\skills` (default profile) and
   `C:\hermes\home\profiles\hermes-slave\skills`. They are REFUSED by default: `config.json`
   ships `"live_roots_enabled": false` (test-only: hermes-tune profile + `%TEMP%`). The merge flip
   is `"live_roots_enabled": true` in the deployed `config.json`; `live_roots` lists the two exact
   paths and the code only accepts an entry that equals (or is inside) one of the hardcoded
   `LIVE_SKILL_ROOTS`, so the config can select but never widen the allowlist. Path traversal or
   any other root (`hermes-tune-evil`, `skills-evil`, `C:\Windows`, repo folders) stays REFUSED
   with exit code 2. All guards are unchanged (8000 B skill cap, 64000 B pack cap, backup +
   sha256 manifest keep 14, selftest BEFORE/AFTER, auto-rollback, staging rules).
1. `DEFAULT_SKILLS_ROOT` in `curator.py` and the `-SkillsRoot` default in `nightly-curator.ps1`
   currently point at `C:\hermes\home\profiles\hermes-tune\skills\tuning`. At merge set
   `-SkillsRoot` (and the default if the pack is installed there) to the live pack path under one
   of the allowlisted roots, e.g. `C:\hermes\home\skills\tuning`.
2. `config.json` `llm_profile` stays the routing profile of the live agent (same router).
4. Copy `tune\tools-b\skill_curator\` to the live tools path (the deploy map already lands
   it in `C:\AI\shared\hermes-tuning\tools-B\`), copy `nightly-curator.ps1` next to
   `curator.py`, and copy `tune\skills\skill-save-rules\SKILL.md` into the live skills pack.
5. Lessons inbox directory `C:\AI\shared\hermes-tuning\b\lessons-inbox\` is shared; seed
   file `seed-lessons.jsonl` is test data and can stay.

## Not done here (on purpose)

- No scheduled task, no cron job, no registry change, no live file written.
- No change to the live dispatcher/worker/gateway.
- `hermes-tune` profile config was checked and NOT changed: Hermes has
  `skills.write_approval` (stages every skill_manage write into ~/.hermes/pending/skills
  for a human /skills approve - that IS an outside review gate, which Boss rejected) and
  `curator.*` (its own LLM consolidation, off by default, 50-100 API calls per sweep, no
  size cap/backup/selftest/rollback, no _staging, no call-count rule). No Hermes setting
  routes new skills to `_staging` or requires 10+ calls / verified. So the save rules are
  enforced by `curator.py` + `skill-save-rules` instead of config keys.
