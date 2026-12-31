# Review signature system - design spec

Work id: W-20261226-011606-d82c80
Landed on: PR #4 of SkyLanter/Hermes, branch pr-4-review-signatures
Source host (actual): NUC3
Status: implementation in `review_sig.py` on the same branch. Updated where the first staged copy
was revised after the independent Opus review (F1 to F12): dry_run default, visible writers,
stale flag, timestamp normalization, model token, dedupe key with repo, BOM read, PT label,
CRLF trailers, type checks, stale lock and the single-module layout. The ledger file
`C:/AI/shared/review-ledger.jsonl` is created only by a live `publish_review(dry_run=False)`
run approved by Boss.

## 1. Goal, in Boss's terms

Every review of a PR or code change leaves a signature that says who reviewed it (reviewer name and model), what they decided (OK or FAIL), which exact commit they reviewed (12-char short sha), and when (ISO time with timezone). The signature is visible where the change lives (git trailer, PR comment, JOBS.md activity line) and is also written to one shared ledger file. A sorted plain-text queue then tells Boss what to re-review first: anything never reviewed comes first, then the review that happened longest ago.

## 2. Language choice

Python 3.11 or newer. Boss's Rust-by-default rule has a stated exception here because this is job and ledger tooling: it glues git trailers, `gh`/PR comments, JSONL files and the Hermes JOBS.md table, all of which are scripted in Python on these machines. No long-lived service is added, so there is no runtime or performance reason to pick Rust. This spec records that reason as required.

## 3. Review record schema

One review = one JSON object. Field names are exact and fixed.

| field | type | required | rule |
|---|---|---|---|
| `schema` | string | yes | constant `review-sig/1` |
| `reviewer_name` | string | yes | who reviewed, e.g. `Opus`, `DeepSeek`, `Neon`, `Opus+DeepSeek`. Free text, no spaces in the trailer token form after the `Reviewed-by:` prefix beyond the allowed shape (see 5.1). |
| `reviewer_model` | string | yes | exact model id/version used, e.g. `claude-opus-4-6`, `deepseek-v4.1-flash-1214`. |
| `verdict` | string | yes | exactly `OK` or `FAIL`. Any other value is rejected at `record()`. |
| `repo` | string | yes | `owner/name` or local repo name, e.g. `sassy-closet/shop`. |
| `pr_number` | integer or null | yes (may be null) | PR number if a PR exists; null for a bare commit review. |
| `commit_sha` | string | yes | full 40-char lowercase hex sha of the reviewed commit. |
| `sha12` | string | yes | first 12 chars of `commit_sha`, lowercase. Always derived, never supplied by the caller via a different value. `record()` rejects a mismatch. |
| `reviewed_at` | string | yes | ISO 8601 with explicit timezone offset, e.g. `2026-12-26T01:20:13-08:00`. No `Z`-less or naive timestamps; UTC `+00:00` is allowed. Default when omitted: current local time on the recording worker with its offset. |
| `source` | string | yes | actual hostname of the worker that recorded the review, e.g. `NUC3`. Default: `socket.gethostname()`. A caller may pass a more specific origin like `NUC3:orchestrator`, always starting with the hostname. |
| `notes` | string or null | no | one short line, optional, no secrets. |
| `pr_url` | string or null | no | PR URL when known. |
| `dedupe_key` | string | yes (derived) | `repo + "|" + sha12 + "|" + reviewer_name + "|" + reviewer_model + "|" + verdict + "|" + reviewed_at`, see 4.2. |

Validation rules enforced by `record()`:
- `commit_sha` must be 40 lowercase hex chars; `sha12 = commit_sha[:12]`.
- `verdict` must be literal `OK` or `FAIL`.
- `reviewed_at` must parse as ISO 8601 and carry a non-empty offset.
- `reviewer_name`, `reviewer_model`, `repo`, `source` must be non-empty strings.
- `pr_number` is an int >= 1 or null.
- No field may contain a newline; strings are single-line.

Example record:

```json
{"schema":"review-sig/1","reviewer_name":"Opus","reviewer_model":"claude-opus-4-6","verdict":"OK","repo":"sassy-closet/shop","pr_number":42,"commit_sha":"3f9a1c0d2b7e4f5a6b8c9d0e1f2a3b4c5d6e7f80","sha12":"3f9a1c0d2b7e","reviewed_at":"2026-12-26T01:20:13-08:00","source":"NUC3","notes":null,"pr_url":null,"dedupe_key":"sassy-closet/shop|3f9a1c0d2b7e|Opus|claude-opus-4-6|OK|2026-12-26T01:20:13-08:00"}
```

## 4. Ledger

### 4.1 File and format

- Path: `C:/AI/shared/review-ledger.jsonl` (exact, fixed constant `LEDGER_PATH` in `review_sig`). One shared file for all devices and all repos.
- Format: append-only JSONL. One JSON object per line, one line per review record matching section 3, UTF-8, `\n` line endings, no blank lines, no trailing commas, no wrapping array.
- Append only: records are never edited or deleted. A correction is a new record line (for example a new review with verdict `FAIL` or `OK` at the same sha). Readers take the last line per dedupe key and the last `reviewed_at` per `(sha12, reviewer_name)` as current.
- Concurrency: append using one binary `os.write` of one line ending in `\n`; if the existing file does not end in a newline a leading `\n` is added first so the new record never glues onto the last line. A lock file `C:/AI/shared/review-ledger.jsonl.lock` created with `O_CREAT|O_EXCL` holds `<host> <pid> <time>`; a same-host lock whose pid is gone is broken at once, another host's lock is broken after 300 s, and a held lock retries briefly then fails loudly.
- Creation: if the ledger file does not exist, the first append creates it. Never pre-seed it with fake rows.

### 4.2 Dedupe key

Key = `repo` + `sha12` + `reviewer_name` + `reviewer_model` + `verdict` + `reviewed_at`, joined with a pipe: `"<repo>|<sha12>|<reviewer_name>|<reviewer_model>|<verdict>|<reviewed_at>"`. `repo` was added after the independent review (F7), `reviewer_model` after review round 2, and `reviewed_at` so a repeat verdict by the same reviewer at a later time appends as its own row. Behavior:
- `append_ledger(record)` computes the key. If any existing line already has the same key, it is a no-op: it does not append and returns the existing record with `"appended": false`.
- Otherwise it appends and returns the written record with `"appended": true`.
- The same sha reviewed again by the same reviewer with a changed verdict has a new key (different verdict) and is appended as a new line. Review by a different reviewer is a new key. A re-review by the same reviewer with the same verdict at a later time has a new `reviewed_at`, so it also appends as a new line; only an exact repeat (same reviewer, verdict and `reviewed_at`) is a no-op. The newest matching row per reviewer at a sha decides the tier (see 6.3).
- Migration note: the key format changed from a 5-part key (no `reviewed_at`) to the current 6-part key. Existing ledger lines written with the old 5-part key will not match newly computed 6-part keys, so re-recording an old review appends a duplicate row instead of deduping. This is harmless for tiering because the duplicate carries the same verdict and reviewer, and the newest row per reviewer still decides the tier. No rewrite of old lines is needed; the ledger stays append-only.

## 5. Visible signature formats

### 5.1 Git commit trailer line

Produced by `review_sig.trailer_line(record)`. Exact shape:

```
Reviewed-by: <reviewer name> <model> <ISO time> sha=<sha12> verdict=<OK|FAIL>
```

Literal regex: `^Reviewed-by: (?P<reviewer>.+?) (?P<model>\S+) (?P<at>\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:[+-]\d{2}:\d{2}|Z)) sha=(?P<sha12>[0-9a-f]{12}) verdict=(?P<verdict>OK|FAIL)$`

Rules:
- One trailer per review line, placed in the commit message trailer block (last paragraph of the message, after the subject and body).
- `publish_review(amend_trailer=True)` adds a small empty review marker commit on the current branch whose message is `review signature: sha=<sha12>` plus the trailer line. It never rewrites the reviewed commit (so the signed sha stays in history), never runs on `master` or `main` or a detached HEAD, refuses when staged changes exist or the reviewed sha is not an ancestor of HEAD, and never pushes: publishing the marker commit to the PR is a separate Boss-approved push step.
- The trailer records the reviewed commit, not the commit that adds the trailer. If the trailer must live on a different commit (a review marker commit), that commit's message carries the trailer and its own body notes the target sha. The `sha=<sha12>` field always names the reviewed commit.
- Multiple reviewers on the same commit produce multiple `Reviewed-by:` lines, one each.

Example:

```
Reviewed-by: Opus claude-opus-4-6 2026-12-26T01:20:13-08:00 sha=3f9a1c0d2b7e verdict=OK
```

### 5.2 PR comment block

Produced by `review_sig.pr_comment_block(record)`. Markdown, posted as one PR comment:

```
### Review signature
- Reviewer: Opus (claude-opus-4-6)
- Verdict: OK
- Commit: 3f9a1c0d2b7e (3f9a1c0d2b7e4f5a6b8c9d0e1f2a3b4c5d6e7f80)
- Reviewed at: 2026-12-26T01:20:13-08:00
- Source: NUC3
- Schema: review-sig/1
```

Rules:
- Every line is plain text; no dashes used as punctuation, only the leading `- ` list marker.
- `sha12` and the full `commit_sha` both appear. Time is the full ISO string with offset. `Source` is the recording hostname.
- If `notes` is set, one extra line `- Notes: <notes>`. If `pr_number` is present it appears in a `- PR: #<n>` line.
- The block is deterministic: same record in, identical string out, so re-posting can be deduped by exact body match.
- Optional label: the adapter may apply one label `reviewed:OK` or `reviewed:FAIL` on the PR, replacing the other; labels are advisory and the comment is the source of truth. In staged mode labels are only proposed, not applied.

### 5.3 JOBS.md activity line

Produced by `review_sig.jobs_activity_line(record)` and appended by `publish_review`. One line under the activity list in the Hermes JOBS.md (vault `Hermes/JOBS.md`), matching its existing `- <date time> PT | ... | owner: ...` style:

```
- 2026-12-26 01:20 PT | review signature: reviewer=Opus model=claude-opus-4-6 verdict=OK sha=3f9a1c0d2b7e pr=sassy-closet/shop#42 | owner: review_sig
```

Rules:
- Single line, no wrapping, no dash punctuation beyond the leading `- `.
- Time shown in Pacific with the literal suffix ` PT`, converted from `reviewed_at`.
- `pr=<repo>#<pr_number>` when a PR exists, otherwise `pr=none`.
- Idempotent: the adapter skips the append if an identical line is already present.
- Appended by one append call; the existing table rows and other lines are never rewritten.

## 6. Re-review ordering (`rereview_order`) and queue print (`render_queue`)

### 6.1 Inputs

- `changes`: list of change dicts describing what could be re-reviewed. Each has at least `repo`, `sha12`, `pr_number` (may be null), `title` (short), `committed_at` (ISO 8601 with offset, optional), `status` (open or merged).
- `records`: review records, default loaded from `read_ledger()`.

### 6.2 Matching

A record matches a change when `record.repo == change.repo` and `record.sha12 == change.sha12`. If `changes` carry `pr_number` and a record has the same `pr_number` but a different `sha12`, that record is treated as STALE for that change (the code moved on since the review).

### 6.3 Sort rules (highest priority first)

1. Tier 0, UNREVIEWED: no matching record at all, or only STALE records (reviewed an older sha, current sha never reviewed). Sorted inside the tier by `committed_at` ascending (oldest unreviewed change first); missing `committed_at` sorts last inside the tier; tiebreak `sha12` ascending then `repo` ascending.
2. Tier 1, FAIL: take the newest matching record per reviewer at the current sha (by `reviewed_at`, ties by ledger line), then the tier is FAIL if any reviewer's newest verdict is FAIL. A corrected OK after a FAIL clears the tier only for the same reviewer (DeepSeek FAIL then DeepSeek OK); a later OK from a different reviewer (DeepSeek FAIL then Sonnet OK) stays FAIL. Sorted by the latest FAIL record's `reviewed_at` ascending (oldest failure first); tiebreak `sha12` ascending then `repo`.
3. Tier 2, OK: no reviewer's newest matching record at the current sha is FAIL (every reviewer's newest verdict is OK). Sorted by the latest matching record's `reviewed_at` ascending (oldest signed off first, so Boss re-reviews the oldest signature first); tiebreak `sha12` ascending then `repo`. On equal `reviewed_at` values the last ledger line wins. A change with no `repo` never matches a record.

Each output row carries: `rank` (1-based), `tier` (`UNREVIEWED` | `FAIL` | `OK`), `repo`, `pr_number`, `sha12`, `title`, `status`, `reviewer_name`, `reviewer_model`, `verdict` (null for unreviewed), `reviewed_at` (null for unreviewed), `age_days` (whole days from `reviewed_at` to now, null when unreviewed), `stale` (bool).

### 6.4 Plain-text output layout from `render_queue`

Monospace fixed columns, one header line, one column header line, one row per change, then a one-line summary. Example:

```
Re-review queue (oldest signature first, unreviewed first)  as of 2026-12-26T01:25:00-08:00 PT
RANK  TIER        REPO               PR    SHA12         VERDICT  REVIEWED_AT               REVIEWER/MODEL
1     UNREVIEWED  sassy-closet/shop  51    9c2d4e6f7a8b  -        never                     -
2     FAIL        calcpad/web        44    1a2b3c4d5e6f  FAIL     2026-12-20T15:04:00-08:00 Opus/claude-opus-4-6
3     OK          slime-hybrid       17    d0556ef01234  OK       2026-12-22T11:08:00-08:00 DeepSeek/deepseek-v4.1-flash-1214
Total: 3   Unreviewed: 1   Failed: 1   Signed OK: 1
```

Rules:
- Header states the sort rule in words and the `as of` time in ISO 8601 with offset and the ` PT` marker when the time is Pacific.
- Columns are fixed width, space padded, left aligned; `TIER` is 10 chars (`UNREVIEWED`, `FAIL`, `OK`); `REVIEWED_AT` shows `never` for unreviewed; nulls show `-`.
- Rows are ordered by `rank` exactly as returned by `rereview_order`; long values are truncated with `..` to keep columns aligned (the row data keeps the full values).
- Summary counts derive from the rows; they are never typed by hand.
- No ANSI color, no box drawing that breaks in a plain terminal, no em or en dashes.

## 7. Module and function contract (pinned names)

Module `review_sig` (Python), constant `LEDGER_PATH = "C:/AI/shared/review-ledger.jsonl"`:

- `review_sig.record(reviewer_name, reviewer_model, verdict, repo, pr_number, commit_sha, reviewed_at=None, source=None, notes=None, pr_url=None) -> dict`
  Builds and validates one record per section 3, fills `sha12`, `schema`, `dedupe_key`, defaults `reviewed_at` to now with local offset and `source` to `socket.gethostname()`. Pure function, no I/O.
- `review_sig.validate(record: dict) -> dict`
  Normalizes an existing record (used by readers and writers); `reviewed_at` is stored as `YYYY-MM-DDTHH:MM:SS+HH:MM`.
- `review_sig.append_ledger(record: dict, ledger_path: str = LEDGER_PATH) -> dict`
  Appends one JSON line under lock, honoring the dedupe key in 4.2. Returns `{"appended": bool, "record": <dict>}`. Raises on invalid record or lock timeout. A lock names its host and pid: a same-host dead pid is broken at once, another host's lock after 300 s.
- `review_sig.read_ledger(ledger_path: str = LEDGER_PATH) -> list[dict]`
  Reads the JSONL in file order, tolerating a UTF-8 BOM and skipping malformed lines without crashing (revised from the first draft: the job brief requires the queue never to crash on a bad line). Missing file returns `[]`.
- `review_sig.trailer_line(record: dict) -> str`
  Returns the exact `Reviewed-by: ...` line from 5.1, no trailing newline.
- `review_sig.append_trailer(msg: str, line: str) -> str`
  Appends the trailer to the final trailer block or a new block, keeps existing trailers, is idempotent, and preserves the message line endings.
- `review_sig.pr_comment_block(record: dict) -> str`
  Returns the deterministic markdown comment block from 5.2, no trailing newline.
- `review_sig.jobs_activity_line(record: dict) -> str`
  Returns the single JOBS.md activity line from 5.3.
- `review_sig.rereview_order(changes: list[dict], records: list[dict] | None = None) -> list[dict]`
  Implements section 6; non-dict entries in `changes` are skipped. When `records` is None, calls `read_ledger()`; a path string is also accepted. Returns ranked rows as in 6.3. `stale` is true only when the change's current sha has no review while the same PR has a review at another sha.
- `review_sig.render_queue(ordered: list[dict], now: str | None = None) -> str`
  Implements 6.4 on the output of `rereview_order`. `now` defaults to current local time; the header time is shown in Pacific with a literal ` PT` suffix. Long values are truncated with `..` to keep columns aligned.
- `review_sig.publish_review(result: dict, *, repo_dir: str | None = None, dry_run: bool = True, post_comment: bool = False, amend_trailer: bool = False, jobs_md: str | None = None, ledger_path: str = LEDGER_PATH, run=None) -> dict`
  Orchestrates one review publication. Steps: (a) build and validate the record, (b) build `trailer`, `comment`, `jobs_line`, (c) when `dry_run` is True (default) write nothing anywhere and return the payloads with `"applied": false` and a read-only `duplicate` flag; when `dry_run` is False append one deduped ledger line and apply only what the caller enabled: `amend_trailer` adds a review marker commit carrying the trailer (never rewrites the reviewed commit; refused on `master`, detached HEAD or with staged changes; never pushes), `post_comment` posts the PR comment through `gh pr comment` unless an identical comment body already exists (pre-checked with `gh api ... --paginate --slurp`; a failed pre-check skips the post), `jobs_md` appends the single JOBS.md line if absent. All free text in the PR comment (reviewer, model, source, notes) is published with `@`, `<` and `>` neutralized; trailer fields reject newlines. Optional-writer failures are collected in `"errors"`, never raised. Returns `{"record", "ledger": {"appended": bool}, "trailer", "comment", "jobs_line", "applied": bool, "duplicate": bool, "errors": [...]}`.
- CLI `review_sig.py add ... --ledger PATH` (`--ledger` required, the live ledger is never a default) and `review_sig.py queue --changes FILE --ledger PATH [--now ISO]`.

## 8. Wiring (piece 4 reference, staged)

- The reviewer slot flow (Opus plus DeepSeek reviewer step) calls `review_sig.record(...)` with its own reviewer name, model id, verdict, repo, PR number and the reviewed `commit_sha` right after it finishes a review, then `review_sig.append_ledger(...)`, then `review_sig.publish_review(..., dry_run=True)` to stage the three visible forms.
- In staged mode the adapter never amends, never posts, never writes JOBS.md. Turning `dry_run` off for a live run is a separate, Boss-approved step.
- Nothing in this spec or the staged code writes to SOUL.md or orchestrator_brain.py, restarts anything, or pushes to master.

## 9. Tests the implementation pieces must include

1. `record()` rejects bad verdict, bad sha length, naive timestamp; computes `sha12` and `dedupe_key` correctly.
2. `append_ledger()` on a temp file: first append writes one line; same sha12+reviewer+verdict+reviewed_at second call is a no-op (`appended: false`); changed verdict, changed reviewer, or a later `reviewed_at` appends; each line is valid JSON.
3. `read_ledger()` returns records in order; missing file returns `[]`; malformed lines are skipped without crashing; a UTF-8 BOM does not drop the first line.
4. `trailer_line()` matches the regex in 5.1 for both OK and FAIL and round-trips back to fields.
5. `pr_comment_block()` contains reviewer, model, verdict, sha12, full sha, time with offset, source.
6. `rereview_order()` places UNREVIEWED first (including stale-sha changes), then FAIL oldest `reviewed_at` first, then OK oldest `reviewed_at` first; ties break deterministically.
7. `render_queue()` output matches the column layout and the summary counts equal the row counts.
8. `publish_review(dry_run=True)` writes no files and makes no git or gh calls (asserted with a fake runner that records zero calls); returns the three payloads and `"applied": false`. `dry_run=False` covers the comment, marker-commit trailer and JOBS.md writers with a fake runner, including duplicate suppression, the failed comment pre-check and the master refusal.
9. Ledger append repairs a missing final newline; equal timestamps pick the last line; the newest record per reviewer at the current sha decides the tier (any reviewer's newest FAIL keeps the tier FAIL, and a same-reviewer corrected OK clears it) and a repeat verdict at a new reviewed_at appends; `append_trailer` rejects a line with a trailing newline; notes mentions in the PR comment are neutralized; the CLI `add` without `--ledger` exits.

## 10. Out of scope and safety

- Nothing in this branch runs live: the ledger, PR comments, trailers and JOBS.md writes only happen in a live caller with `dry_run=False`, which needs Boss's OK. Tests use temp ledgers and a fake runner.
- No edits to live Hermes runtime, SOUL.md, orchestrator_brain.py, or any file outside the job staging folder.
- Staged code, when the implementation pieces land, goes on a branch behind a PR; nothing merged or published until Boss says so.
