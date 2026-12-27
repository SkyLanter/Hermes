# Report review order: predone report, then DeepSeek 1214, then Sonnet 5.6

`orchestrator/report_review_order.py` enforces one fixed order for every report
and its reviews, on one head SHA:

```
report predone (hash of the report body recorded)
  |
  v
deepseek review   reviewer deepseek-1214, model deepseek-v4.1-flash-1214
  |  FAIL -> back to report predone (next round)
  |  PASS
  v
sonnet review     reviewer sonnet-5.6, model claude-sonnet-5-6
  |  FAIL -> back to report predone (next round)
  |  PASS
  v
done -> check_merge_ready() true
```

## Rules enforced

1. **Report first.** A review is rejected with `OrderError` while the report is
   not predone for the head SHA. `submit_report` requires non-empty report text,
   records its sha256, and moves the state to `await_deepseek`.
2. **DeepSeek before Sonnet.** While the state waits for DeepSeek, a Sonnet
   review is rejected out of order. Sonnet is accepted only after DeepSeek PASS
   on the same head SHA.
3. **Same head SHA.** Every review must carry `sha` (or `reviewed_sha`) equal to
   the state head SHA, and the predone report must name that SHA too. Any other
   SHA, or a missing SHA, is rejected as a same-SHA violation.
4. **FAIL sends it back.** A FAIL verdict records the finding and returns the
   state to `await_report` (round + 1, report no longer predone). The report must
   be predone again before DeepSeek runs again; Sonnet cannot answer meanwhile.
5. **No duplicates.** A reviewer that already answered in the round is rejected.
   A report cannot be redone once a review has started in the round. A new head
   SHA (`reset_for_sha`) clears the report and all reviews.
6. **Rejection changes nothing.** Every check runs before any mutation, so a
   rejected report or review leaves the state byte for byte identical.

## State file (`hermes-report-review-order/1`)

```json
{
  "schema": "hermes-report-review-order/1",
  "head_sha": "<40 hex>",
  "stage": "await_report | await_deepseek | await_sonnet | done",
  "round": 1,
  "report": {"predone": true, "sha": "<40 hex>", "path": "result.md",
             "sha256": "<64 hex>", "at": "<PT ISO>", "round": 1},
  "reviews": [
    {"reviewer": "deepseek-1214", "model": "deepseek-v4.1-flash-1214",
     "sha": "<40 hex>", "verdict": "PASS", "findings": "", "round": 1,
     "seq": 1, "at": "<PT ISO>"}
  ],
  "history": []
}
```

## CLI

```
python orchestrator/report_review_order.py new    --state S --sha <40hex>
python orchestrator/report_review_order.py report --state S --file result.md [--sha <40hex>]
python orchestrator/report_review_order.py review --state S --reviewer deepseek|sonnet \
       --verdict PASS|FAIL --sha <40hex> [--findings TEXT] [--model NAME]
python orchestrator/report_review_order.py status --state S
python orchestrator/report_review_order.py check  --state S
```

Rejections exit 2 with `{"ok": false, "error": "..."}` on stderr. `check` exits 0
only when `check_merge_ready(state)` is true.

## Tests

```
python -m unittest discover -s orchestrator/tests -p "test_report_review_order.py" -v
```

The tests cover the full order, a review before the report, Sonnet before
DeepSeek, Sonnet after a DeepSeek FAIL, FAIL and re-predone rounds, wrong and
missing SHAs, duplicate answers, invalid verdicts and reviewers, redoing a report
mid-round, a new head SHA reset, the no-mutation-on-reject guarantee, and the
CLI end to end.

## Why Python

The module is stdlib-only state and ordering checks beside the existing Python
orchestrator reviewers; it has no service or performance need, and a Rust port
would add a build step and a second state format for one helper.
