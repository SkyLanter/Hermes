---
name: delegate-clis
description: Call subscription CLIs (Claude, agy, Cursor) as delegates.
version: 1.1.0
author: Hermes Agent
license: MIT
platforms: [windows]
metadata:
  hermes:
    tags: [delegation, claude-code, antigravity, cursor, quota]
    related_skills: [code-review-loop, sub-limits-tracker]
---
# Delegate CLIs (Boss's subscriptions). Hermes calls these official CLIs itself. Never read, copy or pass their tokens.
Default worker is DeepSeek V4.1 Flash 1017 on Nebius. Use a delegate only for hard, review or second-opinion work.

## When to Use

Load this before calling Claude Code, Antigravity `agy` or Cursor `agent` from a shell, before writing a driver that keeps one of them busy for a long stretch, and whenever a headless run "produces nothing" or a spawn fails with WinError 5.

## Claude Code (Boss's Claude subscription) - works now
`claude -p "<prompt>" --model opus --output-format text`  (hard/review work; add `--effort medium`)
`claude -p "<prompt>" --model sonnet --output-format text` (cheaper). Never rely on the default model (it is Haiku).
**Long prompts: pipe, do not pass as argv.** `claude -p --model opus --effort medium --permission-mode plan < prompt.txt`
reads the whole prompt from stdin and is the only way to send a 40 KB review packet; `-p "$(cat file)"` hits the
same Windows argv ceiling as agy. Verified with a 42 KB packet.
Note: the Anthropic API key in .env has no credits, so use the CLI, not provider=anthropic.

**`claude -p` has Edit/Write/Bash enabled by default and WILL edit the repo it
can see.** A prompt asking it to review read-only does not make it read-only: in
practice it applied its own review findings to the working tree and even
committed, while the parent believed nothing but a review was running. That
silently mixes unreviewed, untested edits into your tree and looks exactly like
a concurrent writer.
- Run it with the **packet directory as cwd** and pass the repo path only as
text inside the prompt. `cd <packet-dir> && claude -p ...`.
- After any `claude -p` run, `git -C <worktree> status --short`. If files moved,
  read `git diff` before committing them — the fixes may be sound but they are
  unverified and the parent must own them deliberately, not inherit them.
- **Permission ladder for headless coding.** `claude -p` defaults to no-write: the run returns a plan and a "to unblock" list asking for edit access and approval of `npm.cmd`/`git`/`node`, and the tree is untouched. `--permission-mode acceptEdits` writes files but stops at the first shell call and prints the commands it wanted. Only `--permission-mode bypassPermissions` both writes and runs the gates — use it for autonomous coding, keep cwd on the target worktree, and never combine it with a prompt that also asks for read-only behaviour.
- **Whatever the mode, its reported test counts are read from the source, not from a run** — re-run tsc/vitest/build yourself and own the commit. Its "another agent edited this worktree" report is worth believing though: with two sessions live, that is genuinely true, so before blaming a phantom agent check `git log` and file mtimes against your own runs.
- **Spawn it by absolute path from Python**, `C:\Users\skyla\.local\bin\claude.exe`: resolving bare `claude` through `subprocess` is unreliable. And use the tools copy of git for any `git` call from Python (`C:\hermes\home\tools\git-2.56.1+1-win32-x64\cmd\git.exe`), because the WindowsApps-bundled git cannot be spawned by a Python child and raises `PermissionError: [WinError 5]`. When a wrapper dies on WinError 5, find which subprocess actually failed before changing the wrapper — wrap `subprocess.run` with a spy that prints `args`/`cwd`; if the spy never fires, the failure is an `open()` or a different tool, not the CLI.
- For long autonomous runs (queue of coding tasks, nonstop burn, quota-driven switching) follow `references/nonstop-burn-loop.md`.
- A cluster of freshly-touched files with no process running is the signature:
  the run already exited, so a live-process check finds nothing. Compare
  mtimes against when the reviewer started, and do not assume a sibling agent
  until you have ruled this out.

## Antigravity agy (Boss's Google AI Pro) - official CLI only
Binary: C:\Users\skyla\AppData\Local\agy\bin\agy.exe (on User PATH).
`agy -p "<prompt>" --model "Gemini 4 Neon (High)"` - this model only, never Hydrogen or others. Check `agy usage` first; stay inside the 5-hour and weekly limits. No swarm bursts.
Print-mode pitfalls (hit in practice):
- `-p` / `--print` takes the prompt as its attached value; `--print "text"` or piping stdin makes it eat `--model` as the prompt. Use `--print="$(cat prompt.txt)"` and put `--model` last.
- argv is capped near 32K chars on Windows. Over that, bash refuses the spawn *before* agy starts:
  stderr is `bash: \\...\agy.exe: Argument list too long`, exit code **126**, output file 0 bytes — it looks like a
  silent run, so check the exit code and stderr, not just the answer file. Stay under ~20K: send the DELTA since
  the SHA the reviewer last saw (`git diff <lastReviewed>...HEAD`) plus one paragraph naming what did not change,
  and exclude fixture JSON (`git diff base...HEAD -- . ':(exclude)tests/fixtures/*'`). Splitting into two
  "Part 1 of 2 / Part 2 of 2" prompts works but the reviewer may then answer "diff missing from context" instead
  of a verdict — keep one self-contained prompt.
- **Headless agy CAN read files, but only with a permissions FILE.** Pass `--settings <path/to/agy-review-settings.json>` whose allow list names the tool keys agy actually uses: `read(*)`, `read_file(*)`, `grep(*)`, `list(*)`, `glob(*)`, `command(*)`. Missing `read_file(*)` or `command(*)` stops it mid-review with `jetski: no output produced … a tool required the "read_file"/"command" permission that headless mode cannot prompt for`. Never write that JSON inline through a shell heredoc — it arrives mangled and the run silently produces nothing; write the file once and pass its path. Inlining the text plus "Answer from the text below only. Do NOT run any tools" is still the cheapest route for a small prompt with no files.
- **An empty output file is not a verdict.** After every headless run, `wc -c` both the output and the stderr file. 0 bytes means the run was blocked (stderr names the missing permission, and it exits 0 either way) — fix the allow rule and re-run; never report an empty file as an answer or as "no output".
- Needs no stdin/pty; run it in `terminal(background=true)` and wait on the session.
Telemetry must stay OFF (Boss sets it once in agy: /config -> Enable Telemetry -> off).
HARD: never read or print ~/.gemini/antigravity-cli/antigravity-oauth-token, never reuse it elsewhere, never proxy agy or use it as a raw model API, never share the sub.
On ANY warning, verification prompt, suspension or quota message: STOP all agy use and tell Boss. The startup line "not logged in... silent auth succeeded" is normal.
No secrets, .env contents or customer PII in prompts.

## Cursor agent (Boss's Cursor/Grok plan) - needs Boss's one-time 'agent login'
Binary: C:\Users\skyla\AppData\Local\cursor-agent\agent.cmd (on User PATH).
`agent -p "<prompt>" --model <grok-id> --output-format text` with Fast OFF.
Models per Cursor docs (non-Fast variants only): Grok 4.7 (preferred), Grok 4.6, Grok 4.5, Composer 2.5 (Fast is a separate paid-rate variant; do not pick it).
Exact id string: run `agent models` after login and use the non-Fast Grok 4.7 id; keep it in this file under 'Chosen grok id:'.
Chosen grok id: (not set until Boss logs in)
Cursor grok shares one weekly limit with Grok Bot; use it only when DeepSeek is unavailable or Boss asks.

## Routing
fast/default -> DeepSeek on Nebius; deep -> Claude Code opus; review second opinion -> agy Neon; alt writer -> Cursor grok.
Also available as Hermes providers by API key: xai grok-4.7, google gemini-flash-latest (smoke-tested). Not usable: anthropic API (no credits).

## Review-gate discipline when a delegate is the reviewer
- Demand the tip in the verdict (`End with exactly one line: VERDICT: OK <full sha>` / `VERDICT: CHANGES <reasons>`),
then compare that SHA literally before merging. Reviewers echo the previous round's SHA happily; an OK from an
earlier tip is not an OK, and a commit after the verdict resets the gate.
- A reviewer calling a caller-supplied value a tautology is right by construction: fix it by reading the live
state (storage ETag, config, remote ref) inside the function that guards, never by threading the same value in
from the caller — the caller only knows what it read, which is exactly what the lagging writer claims.
- "The test does not prove it" is settled by temporarily restoring the old file (`git checkout HEAD -- <file>`),
showing the new test fails, then restoring the fix and committing both.
