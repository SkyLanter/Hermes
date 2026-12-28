# PR flow

How a change gets into `main` in this repo. Applies to every Hermes change pushed here.

## 1. Branch

- Start from up to date `main`: `git fetch origin && git checkout -b <name> origin/main`.
- Use a short descriptive branch name, like `wake/fix-note-diff` or `docs/pr-flow`.
- Never commit directly to `main`, and never force push a shared branch.

## 2. Make the change

- Keep the branch to one topic.
- Never commit secrets: no `.env`, API keys, cookies, tokens, private vault notes (Hermes/Life, 01-DAILY, 00-INBOX) or machine config that carries keys.
- Run the secret scan over the tree before pushing. Zero hits required.
- Run the tests that cover what you touched and write the commands and results in the PR body.

## 3. Open a PR

- Push the branch, then run `gh pr create --base main --fill` (or fill the template in the web UI).
- The template in `.github/PULL_REQUEST_TEMPLATE.md` asks for: what changed, checks run, the review signature, and Boss's OK.
- Keep the PR body plain: no secrets, no machine keys.
- Keep a draft PR a draft until a reviewer has signed it.

## 4. Review signature

Every PR needs a review signature before it can go live. Put it in the PR body in the `Review signature` section, or in the review comment (a PR comment or a review body both count). The gate reads each signature block as a whole: the PR body first, then review bodies and comments (dismissed reviews never count). Review bodies and comments are ordered by timestamp, and the newest block that carries a Verdict is the signature that counts; any review or comment verdict therefore overrides the PR body. Every field must come from that same block; fields are never stitched across sources, so a later partial comment cannot rebind an old PASS to a new head SHA.

The signature fields (names are matched without case, with or without bold markers):

```
Reviewer: <reviewer name>
Model: <reviewer model>
Commit reviewed: <head sha that was reviewed>
Date (PT): <YYYY-MM-DD HH:MM PT>
Verdict: <PASS or FAIL>
Signed-off: <reviewer name>
```

Field rules:

- `Reviewer` and `Signed-off` are the person or bot that reviewed the change. Both are required. `Signed-off-by` is accepted as the same field.
- `Model` is the reviewer model (for example Opus, GPT, DeepSeek). Required.
- `Commit reviewed` is the reviewed head sha. Optional in the gate, but the ledger expects it, so fill it in. When it is given it must match the PR head commit.
- `Date (PT)` is the date and time in Pacific with the letters PT, for example `2026-12-26 02:10 PT`. Required. `Time (PT)` and `Date/time (PT)` are accepted as the same field.
- `Verdict` must be `PASS` or `FAIL`. Required. A `FAIL` verdict keeps the gate red.
- Placeholders such as `<...>`, `TBD`, `TODO`, `N/A` or `YYYY-MM-DD` do not count as filled.

## 5. Gate

- The workflow `.github/workflows/review-signature.yml` runs the check in `.github/scripts/review_signature_gate.js` only when the gate matters: by manual `workflow_dispatch` with a PR number, or on PR and review events for a PR against `main` that carries the `ready-to-merge` label (label added, body edited, new commit, reopened, ready for review, review submitted or dismissed).
- Ordinary PR activity starts no job: opening a PR or removing a label does not trigger the workflow at all, and label, edit, push and review events on PRs without `ready-to-merge` are skipped by the job-level `if` before any step runs. Noise events cannot produce a failed run or a failure email.
- Draft PRs are skipped until they are marked ready for review.
- Every started run is enforced: it fails the run if a required signature field is missing, left as a placeholder, or the verdict is not `PASS`, and passes when a valid `PASS` signature names the head commit.
- The orchestrator merge gate (`orchestrator/workflow_auto.py`) also requires a valid signature for the head commit before it will merge.
- Re-run it by adding the `ready-to-merge` label, editing the PR body or pushing while the label is on, leaving a review with the signature, or running the workflow manually.

## 6. Branches on GitHub plan limits

- Branch protection and repository rulesets on a private repo need a paid GitHub plan. On this account both the branch protection API and the rulesets API answer HTTP 403: "Upgrade to GitHub Pro or make this repository public to enable this feature."
- Until the plan changes, the review-signature workflow is the enforced check and the branch + PR + review signature steps above are the team rule.
- When a paid plan is available, set a rule on `main`: require a pull request before publishing, at least one approving review, block direct pushes, and require the review-signature check. Read it back with the API to confirm it is on.

## 7. Boss OK is required to go live

- The PR staying green is not permission to go live. Only Boss gives the OK to publish or put a change live.
- main is updated only after Boss's OK. State the PR URL, the check result and the review signature when asking for it.
- Never force push `main`, never rewrite history on `main`, and never delete a branch that has an open PR.
