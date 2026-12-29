# Handover mode for Hermes (OMH 7.0.0 steal)

Status: staged in repo branch `todo/omh-big-steals` (PR #3). Not live. Nothing in this
branch changes a running machine.

Owner piece: handover mode (one of the three PR #3 steals). Spec source: OMH 7.0.0 design
report `w1-nuc2-omh-13-handover-main-session-free.md` under
`C:/Users/skyla/tune-snap-dec23/omh7-swarm/reports/`, written for the design job
W-20261226-010938-db5544. This job (NUC2, `20261226-023253-o-2e474e5a8904-p1s2r1`) turns
the report's adopted patches 1 to 5 into working code in this repo.

## 1. The steal

In OMH 7.0.0 the main chat stays free. The head only acknowledges and hands the goal over,
the worker gets an executable card, and the card is accepted only when its own done-when
check moved from fail to pass. The adopted parts for Hermes, taken from the report:

- F1 / F5 (patches 1 and 2): the orchestrator manager prompt and worker brief carry a
  DONE WHEN CONTRACT. The worker writes five labelled lines near the top of result.md
  (Goal, Constraints, Done when, Evidence, Known facts), runs the Done when command before
  changing anything, and writes `Check run: <command>` plus `Check result: FAIL before,
  PASS after` (or `PASS before, kept PASS after` for a goal that must stay true). A
  print-only command (echo, printf, cat, true), a shell chain or an inline script is not a
  check. The result gate in `check_result_content` refuses a PASS without the contract
  when the brief carries the marker, and it skips contract-labelled lines in the generic
  failure scan (a contract may say "the test fails today").
- F3 (patch 5): one fixed acknowledgement line. `handoff.py` prints
  `"say_to_boss": "Slaves will be on it."` instead of "On it.", matching the playbook.
- F2 / F4 (patches 3 and 4): playbook bullets for the Done means contract and for the
  one-line review signature `Written by <writer>, reviewed by <reviewer> · independent`
  (same model maker is `not independent`).

Backward compatible: a brief without `DONE WHEN CONTRACT:` keeps the old gate behavior,
so old jobs and tests are untouched.

Skipped from the same report, as it recommends: the `omh handover on` config switch
(would run cards on NUC 1), per-request tool narrowing (needs a plugin hook not in the
snapshot and would break everyday chat tools), the outcome engine, stays-open goals,
silent board news, forward parsing, card edit/reopen, the 2 second tick, and SQLite maker
attribution.

## 2. What changed in this branch

- `orchestrator/handover_mode.py` (new): stdlib Python helper. Parses the contract lines,
  extracts the command in code marks, refuses print-only commands, shell chains, redirects,
  inline scripts, bare git print commands and `test` without a file operand, gates result.md
  against the brief marker, builds the one-line review signature, and holds the one ack
  line `ONE_ACK = "Slaves will be on it."`.
- `orchestrator/orchestrator.py`: imports `handover_mode`; PROMPT gains the CONTRACT rule
  for the manager; `brief_text` emits the DONE WHEN CONTRACT block and the tightened
  VERDICT LINE; `check_result_content` skips contract-labelled lines in the failure scan
  and calls `handover_mode.enforce_contract` after the existing verdict check.
- `orchestrator/handoff.py`: `say_to_boss` on a new handoff is `Slaves will be on it.`
  Duplicate messages keep their existing wording.
- `playbooks/PROACTIVE-PLAYBOOK.md`: section 6.4 gains the review signature bullet,
  section 10.4 gains the Done means contract bullets (from report patches 3 and 4).
- `README.md`, `MANIFEST.txt`: list and hash the new files and the changed files.
- `tests/test_handover_mode.py` (new): repo-side checks for every point above.
- `design/handover-mode.md` (new): this note.

Not in this repo and not edited: the live handoff skill
(`hermes-orchestrator-handoff/SKILL.md`) and the live orchestrator files under
`C:/AI/orchestrator`. Report patch 5 also changes the skill wording to
`Reply "Slaves will be on it." exactly`; that live file stays untouched until Boss says so.

## 3. Language

Python, not Rust, because the touched code is the existing Python orchestrator and
handoff scripts and a Rust rewrite of one helper would add a second runtime to a stdlib
script pair that runs on the NUC with the system Python. The RUST RULE allows another
language when technically necessary; here the module is imported by an existing Python
file and must stay dependency free.

## 4. Verify

Run from the repo root with the system Python 3:

    python tests/test_handover_mode.py
    python tests/test_omh7_steals.py
    python tests/test_lazy_skills.py

`tests/test_handover_mode.py` stubs the reviewer slot modules (`review_gate`,
`review_runner`, not in this repo) before importing `orchestrator.py`, so it needs no live
machine and no network.

## 5. Open notes

- Staged only: PR #3 stays open and unmerged, draft until Boss decides. No live install or
  config change on any machine.
- Never touch `SOUL.md`; the locked head rules file is out of scope.
- The worker-side skill wording for the new contract lines lives in the orchestrator
  worker rules, not in this repo; if the live prompt template changes, keep the marker
  `DONE WHEN CONTRACT:` exact or the gate will fall back to old behavior.
- Report note kept as open: `DONE WHEN CONTRACT` enforcement applies to future briefs only;
  running jobs with old briefs are not re-gated.
- Deploy note for the day Boss says go live: copy BOTH `orchestrator/handover_mode.py` and
  `orchestrator/orchestrator.py` beside each other in `C:/AI/orchestrator` (the orchestrator
  imports handover_mode from its own folder), and copy `orchestrator/handoff.py`.
- Small CLI for a manual check: `python orchestrator/handover_mode.py contract <job folder>`
  gates a result (and re-runs the Done-when command in that folder; `--no-run` does text checks
  only), `command "<cmd>"` judges a Done-when command, `review --writer A --reviewer B` prints
  the review signature line.

## 6. Numbers ledger

| Number | Value | Source |
| --- | --- | --- |
| Contract lines required in result.md | 5 (Goal, Constraints, Done when, Evidence, Known facts) plus Check run and Check result | `CONTRACT_LABELS`, `GATE_LABELS` |
| Brief marker | `DONE WHEN CONTRACT:` | `CONTRACT_MARKER` |
| Acknowledgement line | `Slaves will be on it.` | `ONE_ACK` |
| Print-only programs refused | 10 (`echo`, `printf`, `cat`, `true`, `false`, `:`, `yes`, `pwd`, `ls`, `dir`) | `PRINT_ONLY` |
| Accepted Check result prefixes | 2 (`FAIL before, PASS after`; `PASS before, kept PASS after`) | `CHECK_RESULT_OK_RE` |
| Exit code of the CLI | 0 ok, 1 gate refused, 2 usage | `_cli` |
| Repo checks in this suite | 68 | `tests/test_handover_mode.py` |

## 7. Review response (PR #3 body review at f0c4d11)

| Sev | Finding | Status |
| --- | --- | --- |
| P1 | The gate is text only: a result with the labels and the Check result line passes with no proof the command ran, and an unrelated destructive command was accepted | Fixed: the gate re-runs the Done when command in the job folder and refuses a non-zero exit; see section 9 |
| P1 | `check_command` accepts `rm` and `git push` | Fixed: DENY_PROGRAMS and GIT_DENY refuse them; see section 9 |
| P3 | `orchestrator.py` hard imports `handover_mode`; deploy both files together | Fixed: guarded import raises a clear ImportError naming section 5 |
| P3 | Contract-labelled lines skipped in the generic failed-check scan | Fixed: skipped only when the brief carries the contract (has_contract) |

## 7b. Second review fixes (DeepSeek 1214, 2026-12-28)

| Sev | Finding | Status |
| --- | --- | --- |
| P2 | The new reviewer skill named a Nebius writer and Opus/Neon reviewers | Fixed in `skills/code-review-loop/SKILL.md`: DeepSeek 1214 writer, Sonnet 5.6 reviewer, never Nebius |
| P3 | `branch` sat in both `GIT_DENY` and `GIT_PRINT`, so the print entry was dead code | Fixed: `branch` removed from `GIT_PRINT`; T3d checks it is denied |
| P3 | `test -f` with no path operand passed `check_command` | Fixed: a file test flag needs a non-flag operand token; T3c checks `test -f` and `[ -f ]` |
| P3 | `python -m pip install ...` bypassed the read-only allowlist | Fixed: `DENY_MODULES` refuses `python -m pip`, `pip.*`, `venv`, `http.server`, `webbrowser`, `site`, `runpy`; T3c checks it |
| P3 | `has_contract` depended on the exact template phrase | Fixed in ab1a52b: the marker line alone counts, a `Keep: yes` brief line is required for kept-PASS |
| P3 | The gate re-runs the command text from result.md behind a denylist | Documented by design: the command allowlist above constrains what the gate may run |

## 8. Acceptance criteria

- [x] Contract lines, marker, refusal rules and the gate are implemented as specced and covered by 68
      repo checks.
- [x] A brief without the marker keeps old behavior.
- [x] One fixed acknowledgement line on new handoffs only.
- [x] Deploy note names all three files.
- [x] P1 gate-strength and command-allowlist fixes (section 7) done in code and tests.
- [x] Staged only; PR #3 open, draft, not merged; no live file changed; `SOUL.md` untouched.

## 9. Review fixes (P1 and content-check gap)

- The gate is no longer text only. `enforce_contract(..., runner=...)` re-runs the Done-when
  command (180 s timeout) and refuses the result unless it exits 0. Since fix round 3 the runner
  runs only in the project checkout named by a `Checkout:` line in the brief, never in the job
  results folder on the orchestrator host (see section 11).
  `check_result_content` passes that runner, so a claimed `Check result: FAIL before, PASS after`
  with a command that does not pass now fails the gate. The CLI `contract` command does the same
  by default.
- `Check run:` must be the same command as `Done when:`. When the brief's own Done when line names
  a real command (not the template example `pytest tests/test_name.py::test_it`), the result's
  command must be that command too.
- `check_command` refuses destructive, writing and network programs (`rm`, `del`, `mv`, `cp`,
  `curl`, `wget`, `pip`, `npm`, and the OS halt programs) and writing git subcommands (`git push`,
  `git reset`, `git clean`, `git checkout`, ...), not only print-only commands, chains and inline
  scripts. Arguments are split with a Windows-safe splitter that keeps backslashes in paths.
- Content-check gap that blocked piece o-2e474e5a8904-p2s4 (W-20261226-015702): its real result.md
  was refused with "result.md reports a failed check" because the line `TOTAL 38 PASSED 38 FAILED 0`
  contains FAILED, and its brief mentions `DONE WHEN CONTRACT:` only in prose and in a quoted
  earlier result. `ZERO_FAIL_RE` now ignores zero fail counts (`FAILED 0`, `FAILURES 0`, `0 failed`)
  and `has_contract` requires the real contract block line, skipping quoted earlier results.
  `check_result_content` on that job folder now returns `(True, 'ok')`.

## 10. Second review fixes (Opus 5.6 review at 259f548)

- P1-1 `check_command`: a git global option before the subcommand (`git -C . push --force`) is refused;
  PowerShell aliases `-enc`, `-e`, `-ec`, `-encoded` are refused; a leading `env`, `command`, `nohup`,
  `time` or `exec` wrapper is unwrapped and the real program is judged.
- P2-1 kept PASS: `Check result: PASS before, kept PASS after` is accepted only when the brief carries
  a `Keep: yes` line (KEEP_TRUE_RE); the contract template tells the manager to add it for keep-true goals.
- P2-2 contract detection: `has_contract` matches the marker line itself (`^\s*DONE WHEN CONTRACT:(\s|$)`),
  so wording edits to the template line no longer disable enforcement; quoted earlier results are still stripped.
- P2-3 outcome_watch: `check_metric_command` refuses print-only, destructive, network, shell-chain, inline
  script, git-write and git global-option metrics before measuring; a refused metric sets last_error and
  never runs.
- P2-4 outcome_watch lock: default `stale_s` is 900 s (above the 600 s default measure timeout); stale
  takeover renames the old lock to a unique name and checks its age before unlinking, so two waiters
  cannot both steal a fresh lock.
- P2-5 lazy_skills: the gate is counted only under `metadata -> hermes`; a top-level or misplaced
  `fallback_for_tools` key is reported as `skipped_gate_outside_hermes` instead of `already`, and `check`
  no longer treats it as gated.
- Repo tests on the branch: test_handover_mode 53/53, test_omh7_steals 21/21, test_lazy_skills 24, test_outcome_watch 32.

## 11. Fix round 3 (DeepSeek 1214 review at cabcdde and Opus 5.6 review at b3a850a)

- P1-1 / P1-B command guard: `check_command` is now allowlist based. Only plain read-only check
  runners pass: `pytest`, `python`/`python3`/`py` running a `.py` file or an allowed `-m` module
  (`unittest`, `pytest`, `py_compile`, `doctest`), `cargo test|check|build|clippy|bench|fmt`,
  `go test|vet|build`, `node` running a `.js` file, `npm test`, read-only `git` with `--exit-code`
  or `--verify`, and `test`/`[` with a file operand. Wrappers (`env`, `bash`, `powershell`, `sh`,
  `cmd`, `timeout`, `nohup`, `time`, `exec`, `command`), aliases with an extension (`npm.cmd`,
  `python3.12`), inline code flags (`-c`, `-Bc`, `--eval`), shell chains, print-only programs,
  destructive or network programs and writing git subcommands (`push`, `pull`, `add`, `worktree`,
  ...) are refused. T3e covers the bypass list from the review.
- P1-2 / P1-A gate location: the gate runs the check only in the checkout named by the brief's
  `Checkout:` line (`checkout_from_brief`), never in the job results folder on the orchestrator
  host. Fix round 4: no `Checkout:` line, or a `Checkout:` folder that does not exist, fails the
  gate closed. The check is re-run on every gate call; there is no cache file in the job folder.
  The contract lines come from the saved plan (`plan_brief_text`), not from a `brief.md` file in
  the job folder. The CLI `contract` takes `--checkout <dir>` and refuses to run without one
  unless `--no-run` is given.
- P1-3 / P1-C brief command enforced: `brief_commands` reads each `Done when:` line, a
  `Check command:` line, and backticked commands in the `DONE MEANS:` line that pass the allowlist
  (the template example is skipped). A brief that carries the contract block but names no command
  fails closed. The result's Done when command must be one the brief names (T4j, T4r, T4s).
- P2-1 metric guard parity: `outcome_watch.check_metric_command` uses the same allowlist, wrapper
  and alias refusals, `python -m` deny list and `test` operand rule as `check_command`.
- P2-4 lock: `MAX_TIMEOUT_S = 1800` caps `timeout_s`; the stale window is `max(900, 2 x longest
  timeout + 60)`; the lock holds a pid plus uuid token, is refreshed (`os.utime`) before each
  metric, and is released only by the owner (`release_lock`). Takeover compares the token before
  and after the rename, and the moved lock's inode and mtime with the stat taken before the
  rename, and puts a fresh lock back if either changed.
- P2-5 lazy_skills: an empty `fallback_for_tools: []` value gates nothing; the manifest entry is
  saved before the skill rewrite and again after it.
- Registry merge: a run writes back only watcher-owned fields (`needs_approval`, `last_value`,
  `last_check`, `last_error`, `drift_streak`, `fix_ref`) for entries whose approval and terms did
  not change during the run; a goal added or re-approved mid-run is kept as Boss left it.
- NaN/inf target or budget is rejected as an error, never a drift.
- `brief_text` emits the DONE WHEN CONTRACT block only for check kinds (coding, game-build,
  game-polish, game-packaging, writing, research), plus `Check command:`, `Keep: yes` and
  `Checkout:` lines when the piece sets them; review briefs get the VERDICT LINE only.
- `strip_zero_fail` treats `PASSED 38 FAILED 0` as a zero count while `3 FAILED 0 SKIPPED` stays
  visible to the content check.
- Repo tests on the branch after round 3: test_handover_mode 61/61, test_omh7_steals 21/21,
  test_lazy_skills 26, test_outcome_watch 39.

## 12. Fix round 4 (Opus 5.6 review 6538750892 at 07ecbf5)

- P1-1 manager prompt and validate: the manager prompt now documents `check_command`, `checkout`
  and `keep_true` with an example, and `validate` rejects a coding, game-build, game-polish or
  game-packaging piece that names no `check_command` or no `checkout` (T2e, T2f, T2g).
- P1-2 re-run proof: the gate fails closed when a contract brief names a command but no existing
  `Checkout:` folder (T5n, T5p), re-runs on every call with no cache file (T5o), and rebuilds the
  contract lines from the saved plan instead of a `brief.md` file in the job folder (T5q).
- P2-1 guard bypasses closed in both guards: `python -X` and `-W` take a value and are skipped as
  a pair, `node --eval=` and `-e=` are refused, `git ... --output` is refused, `cargo fmt` is
  allowed only with `--check` (T3e).
- P2-3 lock takeover race: the moved lock's inode and mtime must match the stat taken before the
  rename, else the lock is put back.
- P2-4 CLI `contract` refuses to run without an existing checkout unless `--no-run` is given.
- P3: `timeout_s` overflow is caught, a non-finite `budget` is an error like a non-finite target,
  the lazy_skills rollback restores a file whose manifest entry has no `sha_after` yet, and the
  `Keep: yes` wording says the manager sets the line.
- Repo tests after round 4: test_handover_mode 68/68, test_omh7_steals 21/21, test_lazy_skills 26,
  test_outcome_watch 39.
