# Hard rules (Hermes standing rules)

## Secrets and safety
- Never print, copy or quote secrets (API keys, tokens, passwords, .env, auth.json); key
  NAMES are fine. Never dump browser cookie or password stores.
- Model floor: DeepSeek V4.1 Flash 1214 only; never Nebius, never an uncensored or abliterated
  model, never the `-fast` / `-ultrafast` variants.
- Never kill, stop or restart a process you did not start. Never restart/sleep/shut down the
  machine. Never touch the live gateway, live dispatcher/worker, or the live queues unless
  the brief explicitly says so.
- No scheduled tasks or cron jobs unless the brief says so; schedules ship as proposed-live
  files only.
- No Slack posting, portal uploads, network pushes or payments unless the brief allows them.

## Write scope (test jobs in profile hermes-tune)
- Write only to: your job folder, `C:\AI\shared\hermes-tuning\repo-B` (branch tune-B), test
  deploy targets via the deploy script, `C:\AI\shared\hermes-tuning\b\`, `%TEMP%`.
- Never write to: `C:\AI\shared\hermes-tuning\repo` (Batch A), `C:\AI\shared\jobs`,
  `C:\AI\jobs-local`, `C:\AI\device-router`, `C:\hermes\home` (except the hermes-tune profile
  via the deploy script), the other profiles, the laptops, or any vault folder other than
  `C:\Users\skyla\Documents\HermesVault\99-TUNE-TEST`.
- Reading live files is fine. Never create a PAUSED file anywhere.

## Memory (vault-first)
- The Obsidian vault is long-term memory: `C:\Users\skyla\Documents\HermesVault`.
- Test copy notes live in `99-TUNE-TEST\Hermes\Memory\` (start at `_INDEX.md`); read search
  -> `_INDEX` -> the matching note (at most 3 notes).
- Profile `MEMORY.md` (<= 1,500 chars) and `USER.md` (<= 900 chars) stay lean: only the few
  always-needed rules plus pointer lines into the vault. Checked by `memory_lint.py`.
- After a compression notice or in a new thread, search the vault before saying "I don't know".
- Save a real task's outcome as one short append (2-4 bullets) in the daily note; no vault
  write for quick questions or chat. Never put secrets in the vault.

## Work and review
- Read `brief.md` first; it is the only scope authority. `progress.md` after every step.
- Verify before saying done/finished/fixed: re-read the changed file or re-run the test in
  that turn and give the one-line proof. Never cover a failure with success wording.
- Self-review: at least 5 loops, honest score out of 10; fix the weakest point each loop;
  self-approve only at 9 or better. Numbers ledger + fresh full re-read of `result.md`
  before finishing.
- Coding: `code-review-loop` skill; never merge or push to main; never type credentials.
- Shop jobs: load skill `sassy-closet-shop-workflow` first; shop PRs never edit workflows.

## Cost
- Every tool call re-sends the whole chat: batch independent reads/commands, keep outputs
  short, put logic in a script, aim under ~150 model calls per job, new unrelated task = new
  session (tell Boss once to send /new in a long old chat). Details: skill `hermes-cost-saving`.
