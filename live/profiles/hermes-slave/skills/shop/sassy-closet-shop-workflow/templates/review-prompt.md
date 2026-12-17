# Review prompt (same file to Opus and Neon, one file per head SHA)

Build it in this order so both reviewers see identical inputs. Regenerate the file
whenever the head SHA changes (a merge-from-main or a fix push).

```
Do not use any tool: the full diff and PR body are quoted below.

Read-only review. Do not modify, create or delete any file, and do not run anything that writes.

Repo: C:\shop\Sassy-closet (github.com/SkyLanter/Sassy-closet). Merge target: origin/main (<main sha8>).
PR #<N>, head SHA <full sha>
PR title: <title>

PR body:
<gh pr view N --json body --jq .body>

Diff (git diff origin/main...<full sha>):
<git diff origin/main...<full sha>>

Repo rules (CLAUDE.md + skip list): smallest possible change; tests first; never change price,
the price formula or tiers, S06, data/held.json, sassy-closet/lib/store.ts, Meta
(Facebook/Instagram) or delete data; no CSS, layout, markup or user-facing copy changes without
Boss; scripts/run_tests.sh and scripts/hard_recheck.sh must stay green; no force-push, no deploys.

Review for: (1) is the problem real and correctly described, (2) is the fix minimal and correct,
(3) does the added test actually prove the fix and would it fail without it, (4) any rule break or
unintended side effect, (5) anything that makes the merge unsafe.

End with exactly one line, nothing after it:
VERDICT: OK <full sha>
or
VERDICT: CHANGES <short reasons>
```

The closing line must carry the FULL sha, so a stale or mismatched verdict is obvious.
Grep the answer for `VERDICT` rather than reading the prose: the reviewers write long
notes and the verdict is always the last line.

## Build the diff into a FILE, never paste it through a shell command

`git diff origin/main...<sha>` run inline gets cut off at the tool's stdout
limit, and the reviewer sees an `[OUTPUT TRUNCATED]` marker and reports the diff
is incomplete — a correct refusal that costs a whole round. Write it first and
substitute the file's contents:

```bash
git diff origin/main...<sha> > C:/shop/review-N.diff
```

Read that file in Python (never through the shell) and confirm it contains no
truncation marker before building the prompt. Over roughly 16k characters, split
into parts of at most ~16k, one whole file per part, each labelled
`PART n of m`, and say in the prompt that the parts are split by file only so a
hunk continuing into the next part is not reported as a missing hunk.

## Tell the reviewer that `***` is masking

Hermes redacts secret-looking literals (session cookies, auth headers) when it
echoes text, so a pasted diff can show `{ cookie: ***` }`. A reviewer reads that
as invalid TypeScript and reports it as a defect. Add one line to the prompt:

```
NOTE: `***` in the diff above is a secret-masking filter applied to the text I
pasted to you, not the file's content. The file contains zero literal `***`
characters and `tsc --noEmit` exits 0 on this SHA. Please do not report the
masking as a defect.
```

Check the "zero literal `***`" claim yourself before making it.
