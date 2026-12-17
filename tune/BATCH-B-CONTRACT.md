# Batch B contract (written by Retard; every Batch B job follows it)

Test copy only. Batch A runs AT THE SAME TIME in the other worktree; never disturb it.

## Where you work
- Your repo: C:\AI\shared\hermes-tuning\repo-B (a git worktree on branch tune-B). Source of truth = repo-B\tune\.
- C:\AI\shared\hermes-tuning\repo (branch tune) belongs to Batch A: READ ONLY. Never commit there, never run git commands with -C pointing at it.
- Git: C:\hermes\home\tools\git-2.56.1+1-win32-x64\cmd\git.exe -C C:\AI\shared\hermes-tuning\repo-B ...
  Never checkout, switch, reset, rebase, stash, amend, merge, worktree or push. git add ONLY your own paths (never -A or .).
  If index.lock exists wait 10 s and retry (up to 2 min). Commit with:
  git -c user.name="Hermes tune" -c user.email=hermes-tune@local commit -m "[B<n>] <clear message>"
  Every distinct change = its own commit.
- Runtime test data (lessons inbox, curator state, backups, reports, evidence): C:\AI\shared\hermes-tuning\b\

## Deploy (TEST locations only)
powershell -NoProfile -ExecutionPolicy Bypass -File C:\AI\shared\hermes-tuning\repo-B\tools\deploy-test-B.ps1 -Part <skills|tools|config|vault|memory|all>

| repo-B folder | deployed to (test only) |
|---|---|
| tune\skills\<name>\ | C:\hermes\home\profiles\hermes-tune\skills\tuning\<name>\ |
| tune\tools-b\ | C:\AI\shared\hermes-tuning\tools-B\ |
| tune\config-b\ | C:\AI\shared\hermes-tuning\b\config\ |
| tune\vault-test\ | C:\Users\skyla\Documents\HermesVault\99-TUNE-TEST\ |
| tune\profile-memories\MEMORY.md, USER.md | C:\hermes\home\profiles\hermes-tune\memories\ (old files backed up first to b\backups\memories-<time>\) |
| tune\proposed-live\ | NOT deployed. Applied only at merge, after approvals. |
| tune\test-dispatcher\ | NOT deployed by Batch B (Batch A owns the running test dispatcher). |

Do not edit tune\test-dispatcher\dispatcher.py. Only Batch B job 4 may add a small hook to tune\test-dispatcher\worker.py (not deployed).

## Python
Use the python.exe that C:\AI\shared\hermes-tuning\test-dispatcher\start-test-dispatcher.ps1 uses (read it). Write the exact command in result.md.

## Skills format
SKILL.md with YAML frontmatter (name: same as folder, description: one line). Hard cap 8,000 bytes per SKILL.md (extra detail goes in a references\ file in the same folder, max 8,000 bytes each). Every Windows path or command a skill names must exist on the NUC (checked by tools-b\skill_lint.py from job 1).

## done.json (job root, next to result.md), same schema as Batch A
{"schema":"hermes-done/1","job_id":"<shared job id>","kind":"coding","status":"complete|incomplete|blocked","result_md":"result.md","self_score":9.0,"loops":5,"loop_scores":[...],"ledger_ok":true,"processes_stopped":true,"build_dir":null,"upload_zip":null,"qa":null,"commits":["<hash> <message>"],"open_items":[]}

## result.md ending (every job)
What you changed, every commit (hash + message), exact verify commands, open problems, a loop table (Loop | what was tested | score | fixed), then exactly these two lines at the very end:
Self-score: X/10
Completed N loops
