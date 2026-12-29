# Report review order: predone report, then DeepSeek 1214, then Sonnet 5.6

`orchestrator/report_review_order.py` is the order gate for one report and its reviews,
on one head SHA. It is enforced inside the PR review loop engine
(`orchestrator/pr_review_loop.py`), which consults the gate before every review dispatch
and requires `check_merge_ready(state, live_head_sha)` before any merge; the CLI can
also drive the gate by hand:

```
report predone    non-empty report recorded with its sha256
  |
  v
deepseek-1214     model deepseek-v4.1-flash-1214
  |  FAIL -> back to report predone (next round)
  |  PASS
  v
sonnet-5.6        model claude-sonnet-5-6
  |  FAIL -> back to report predone (next round)
  |  PASS
  v
done              merge-ready
```

## Rules

1. **Report first.** Every review is rejected until the report is predone.
2. **DeepSeek before Sonnet.** Sonnet is accepted only after DeepSeek PASS on the
   same head SHA and the same report.
3. **Same head SHA.** Every review must carry `sha` equal to the full 40 character
   head SHA. A different or missing SHA is rejected.
4. **Matching reviewer and model.** Only these reviewer names are accepted:

   | Reviewer | Accepted names | Model |
   | --- | --- | --- |
   | `deepseek-1214` | `deepseek`, `deepseek-1214`, `deepseek-v4.1-flash-1214` | `deepseek-v4.1-flash-1214` |
   | `sonnet-5.6` | `sonnet`, `sonnet-5.6`, `sonnet-5-6`, `claude-sonnet-5-6` | `claude-sonnet-5-6` |

   `model` is required and must be exactly the model in the table (case ignored);
   an omitted or different model is rejected. The table's model is never filled in
   for an unverified verdict.
5. **Every verdict names the report it reviewed.** A review must carry
   `report_sha256` (the sha256 of the predone report) or `round` (the round number),
   or both; both, when given, must match. A missing value, a wrong digest or an old
   round (for example a late verdict from before a FAIL and a new report) is rejected
   as stale, so a verdict cannot be stamped onto a report that replaced it.
6. **FAIL starts a new round.** The report must be predone again, then DeepSeek
   reviews again, then Sonnet.
7. **No duplicates, no swaps.** A reviewer answers once per round, and a predone
   report cannot be replaced until a FAIL or a new head SHA.
8. **New head SHA resets the gate.** The report and all reviews are cleared;
   `history` keeps the record.
9. **Rejection changes nothing.** A rejected call raises `OrderError` and leaves
   the state as it was.

`check_merge_ready(state, head_sha=None)` returns `(ready, reasons)`. Loading and
checking a state also verifies that its stage agrees with its report and reviews
(SHA, model, report hash, order), so a damaged or edited file is not merge-ready.
Pass the live branch head SHA every time; the CLI `check` command requires `--sha`.

## Relation to `opus_review` then merge

The loop engine's stages stay `deepseek_review`, `opus_review`, `merge`. Inside the
loop the second reviewer slot is still keyed `opus` (and configured under `opus` in
`reviewer.json`), but for this gate it is the Sonnet 5.6 reviewer: the slot's model
must be `claude-sonnet-5-6` and each verdict must report that model. `deepseek_review`
is the DeepSeek 1214 review of the predone report, `opus_review` is the Sonnet 5.6
review on the same head SHA and the same report, and `merge` requires
`check_merge_ready(gate_state, live_head_sha)` in addition to the existing merge gate
(checks, Boss OK on the head SHA).

The repo config matches this pin: `orchestrator/reviewer.json` has the second slot
(named `opus-5.6`, provider `claude-cli`) with model `claude-sonnet-5-6`, and the
first slot `deepseek-1214` with model `deepseek-v4.1-flash-1214`. A test in
`orchestrator/tests/test_pr_review_loop.py` loads the real `reviewer.json` and takes
both reviews through the gate to merge with a fake transport. The live adapters record
the model the transport reports in its output metadata (claude-cli JSON `modelUsage`,
hermes stream-json init `model`); a review with no serving-model metadata is refused,
never recorded as the configured model.

A PR reviewed before this gate has no gate state: in a review stage it restarts at
`await_report` (predone report, then DeepSeek, then Sonnet); at the merge stage the
engine blocks with "report review order refused merge: report review order state
missing" and `reset` restarts it through the gate.

## State file (`hermes-report-review-order/1`)

```json
{
  "schema": "hermes-report-review-order/1",
  "head_sha": "<40 hex>",
  "stage": "await_report | await_deepseek | await_sonnet | done",
  "round": 1,
  "report": {"predone": true, "sha": "<40 hex>", "path": "result.md",
             "sha256": "<64 hex>", "at": "<ISO time, UTC-8>", "round": 1},
  "reviews": [
    {"reviewer": "deepseek-1214", "model": "deepseek-v4.1-flash-1214",
     "sha": "<40 hex>", "report_sha256": "<64 hex>", "verdict": "PASS",
     "findings": "", "round": 1, "seq": 1, "at": "<ISO time, UTC-8>"}
  ],
  "history": [],
  "updated_at": "<ISO time, UTC-8>"
}
```

Saves are atomic (temporary file, then replace). There is no file lock, so run one
writer at a time per state file.

## CLI

```
python orchestrator/report_review_order.py new    --state S --sha <40hex>
python orchestrator/report_review_order.py report --state S --file result.md [--sha <40hex>]
python orchestrator/report_review_order.py review --state S --reviewer deepseek|sonnet \
       --verdict PASS|FAIL --sha <40hex> --model <exact model> \
       [--report-sha256 <64hex>] [--round N] [--findings TEXT]
python orchestrator/report_review_order.py status --state S [--sha <40hex>]
python orchestrator/report_review_order.py check  --state S --sha <40hex>
```

- `new` creates the state. On an existing state, a different SHA resets the gate
  and the same SHA changes nothing. **Run it whenever the branch head moves.**
- `review` requires `--model` (no default) and at least one of `--report-sha256`
  or `--round`; a verdict without them or with a mismatching value is rejected.
- `status` and `check` take the live branch head in `--sha`; a state for another
  SHA is then not merge-ready. `check` requires `--sha`, so a stale state cannot
  pass by omission.
- `check` exits 0 when merge-ready and 1 when not; a missing required option exits 2
  with the argparse usage error.
- Rejections and unreadable files exit 2 with `{"ok": false, "error": "..."}` on
  stderr.

The gate reads no git data itself: the caller supplies the head SHA.

## Tests

```
python -m unittest discover -s orchestrator/tests -p "test_report_review_order.py" -v
```

21 tests cover the order itself, missing or wrong model, missing or stale report
sha256/round (including a late verdict from an earlier round), required `--sha` on
`check`, and required `--model` plus report binding on `review`.
