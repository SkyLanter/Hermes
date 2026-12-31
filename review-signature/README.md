# review-signature

Review signature system: every review of a PR or code change leaves a signature that records
what was reviewed (repo, PR, commit sha), by whom (reviewer name and model), the verdict
(OK or FAIL) and when (ISO 8601 time with UTC offset). Signatures are visible with the change
as a git commit trailer and a PR comment, one line in the Hermes JOBS.md activity list, and
one shared JSONL ledger. A sorted queue shows Boss what to re-review first: never-reviewed
changes first, then the oldest signed-off first.

Language: Python 3.11 or newer, a deliberate exception to Boss's Rust default. This is git, gh,
JSONL and JOBS.md glue with no service or performance need (same reason recorded in `spec.md`
section 2).

## Files

- `review_sig.py`: the whole system (core, formatters, adapter, CLI).
- `test_review_sig.py`: 29 tests, temp ledgers only, never writes the real ledger.
- `spec.md`: the design spec, updated for the fixes listed below.

## Quick start

    python review_sig.py add --reviewer-name Opus --reviewer-model claude-opus-5-6 \
        --verdict OK --repo SkyLanter/Hermes --pr-number 4 \
        --commit-sha <40-hex> --ledger <ledger path>   # --ledger is required, never defaulted live
    python review_sig.py queue --changes changes.json --ledger C:/AI/shared/review-ledger.jsonl

Python API:

    import review_sig as rs
    rec = rs.record("Opus", "claude-opus-5-6", "OK", "SkyLanter/Hermes", 4, "<40-hex>",
                    reviewed_at="2026-12-26T01:20:13-08:00", source="NUC3")
    rs.append_ledger(rec, ledger_path="path/to/review-ledger.jsonl")  # deduped, locked, one JSON line
    rs.trailer_line(rec)                        # Reviewed-by: ... sha=<sha12> verdict=OK
    rs.pr_comment_block(rec)                    # deterministic markdown block
    rs.jobs_activity_line(rec)                  # - <PT time> PT | review signature: ... | owner: review_sig
    rs.rereview_order(changes)                  # UNREVIEWED, then FAIL, then OK (oldest first)
    rs.render_queue(rows)                       # plain-text fixed-column queue

Recording a finished review (the reviewer flow calls this once per reviewer):

    rs.publish_review({
        "reviewer_name": "Opus", "reviewer_model": "claude-opus-5-6", "verdict": "OK",
        "repo": "SkyLanter/Hermes", "pr_number": 4, "commit_sha": "<40-hex>",
    }, dry_run=True)

`publish_review(result, *, repo_dir=None, dry_run=True, post_comment=False,
amend_trailer=False, jobs_md=None, ledger_path=LEDGER_PATH, run=None)`:

- `dry_run=True` is the default and writes nothing anywhere (not even the ledger). It still
  returns the record, `trailer`, `comment`, `jobs_line` and a `duplicate` flag.
- `dry_run=False` appends one deduped ledger line and applies only what is enabled:
  `post_comment` posts the PR comment with `gh` (pre-checked with `gh api ... --paginate
  --slurp`; skipped when an identical comment exists, and skipped with an error if the
  pre-check fails), `amend_trailer` adds a small review marker commit carrying the trailer
  (never rewrites the reviewed commit, refused on `master` or a detached HEAD, never pushes),
  `jobs_md` appends the JOBS.md line when absent (idempotent, keeps the file's CRLF or LF).
  Errors land in `"errors"`, never raised for the optional writers.

## Rules baked in

- Ledger: `C:/AI/shared/review-ledger.jsonl`, append-only JSONL, one line per review, locked
  append. The lock names its host and pid: a same-host dead pid is broken at once; another
  host's lock is broken after 300 s. Malformed lines are skipped on read.
- Dedupe key: `repo|sha12|reviewer_name|reviewer_model|verdict|reviewed_at`. Same review twice
  (same time) is a no-op; a new verdict, reviewer, model, repo, sha or later reviewed_at appends
  a new line. Old 5-part keys (no `reviewed_at`) do not match new 6-part keys, so re-recording
  an old review appends a duplicate row; harmless for tiering since the verdict is the same.
- `reviewed_at` must carry a UTC offset; shapes with no seconds, fractional seconds or a space
  separator are normalized to `YYYY-MM-DDTHH:MM:SS+HH:MM` so the trailer always matches
  `^Reviewed-by: (?P<reviewer>.+?) (?P<model>\S+) (?P<at>...\d{2}:\d{2}:\d{2}(?:[+-]\d{2}:\d{2}|Z)) sha=(?P<sha12>[0-9a-f]{12}) verdict=(OK|FAIL)$`.
- `reviewer_model` is one token (no spaces); `reviewer_name` uses single spaces. `notes` and
  `pr_url` are strings or null.
- Pacific times use the US post-2007 DST rule (no tzdata dependency).
- Re-review order: tier UNREVIEWED (no record for this sha, including stale: same PR reviewed
  at an older sha) by `committed_at` ascending, then FAIL oldest `reviewed_at` first, then OK
  oldest first. Times compare as real instants across offsets. The newest matching record per
  reviewer at that sha (by `reviewed_at`, ties by ledger line) decides the tier: the tier is
  FAIL if any reviewer's newest verdict is FAIL, so a same-reviewer corrected OK after an
  earlier FAIL takes effect (DeepSeek FAIL then DeepSeek OK) while a later OK from a different
  reviewer does not clear another reviewer's FAIL (DeepSeek FAIL then Sonnet OK stays FAIL); a
  repeat verdict by the same reviewer at a new `reviewed_at` appends as its own ledger row. A
  change without a repo never matches a record.
- Ledger append is one binary write under the lock and repairs a missing final newline
  instead of gluing the new record onto the last line. `--ledger` is required on the CLI
  `add` command so a bare command can never write the live ledger. All free text in the PR
  comment is mention and HTML neutralized; trailer fields reject newlines; bad `changes` entries
  are skipped by the queue; the CLI reports bad input without a traceback.

## Environment

Python 3.11+ (uses `datetime.fromisoformat` shapes such as `T01:20-08:00` and `Z`).

## Fixes over the first staged copy (work item W-20261226-011606-d82c80)

- `publish_review` defaults `dry_run=True` and writes nothing unless asked; the old adapter
  wrote the live ledger by default.
- `dry_run=False` now implements the visible writers (PR comment, trailer, JOBS.md) that were
  missing.
- `stale` is only set when the current sha has no review; a PR reviewed at an older sha then
  reviewed again is OK and not stale.
- Timestamps are normalized; whitespace models, non-string notes and cross-repo dedupe
  collisions are rejected or fixed.
- One formatter set (the duplicate `review_signature.py` with its placeholder line is gone).
- Three modules and three test files consolidated into `review_sig.py` and `test_review_sig.py`.
- Live-writer review round 2: `amend_trailer` adds a marker commit instead of rewriting the
  reviewed commit; append repairs a missing newline; equal timestamps and mixed reviewer
  verdicts sort safely; published notes escape mentions and HTML; the comment pre-check uses
  `--slurp` and fails closed; temp files are written as UTF-8 bytes.

## Tests

    PYTHONDONTWRITEBYTECODE=1 python -B test_review_sig.py
