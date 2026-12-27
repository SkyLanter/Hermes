# Report review order: predone report, then DeepSeek 1214, then Sonnet 5.6

`orchestrator/report_review_order.py` enforces one fixed order for every report
and its reviews, on one head SHA:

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

   A `model`, if given, must be exactly the model in the table (case ignored). If
   omitted, the table's model is recorded.
5. **FAIL starts a new round.** The report must be predone again, then DeepSeek
   reviews again, then Sonnet.
6. **No duplicates, no swaps.** A reviewer answers once per round, and a predone
   report cannot be replaced until a FAIL or a new head SHA.
7. **New head SHA resets the gate.** The report and all reviews are cleared;
   `history` keeps the record.
8. **Rejection changes nothing.** A rejected call raises `OrderError` and leaves
   the state as it was.

`check_merge_ready(state, head_sha=None)` returns `(ready, reasons)`. Loading and
checking a state also verifies that its stage agrees with its report and reviews
(SHA, model, report hash, order), so a damaged or edited file is not merge-ready.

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
       --verdict PASS|FAIL --sha <40hex> [--findings TEXT] [--model NAME]
python orchestrator/report_review_order.py status --state S [--sha <40hex>]
python orchestrator/report_review_order.py check  --state S [--sha <40hex>]
```

- `new` creates the state. On an existing state, a different SHA resets the gate
  and the same SHA changes nothing. **Run it whenever the branch head moves.**
- `status` and `check` take the live branch head in `--sha`; a state for another
  SHA is then not merge-ready.
- `check` exits 0 when merge-ready and 1 when not.
- Rejections and unreadable files exit 2 with `{"ok": false, "error": "..."}` on
  stderr.

The gate reads no git data itself: the caller supplies the head SHA.

## Tests

```
python -m unittest discover -s orchestrator/tests -p "test_report_review_order.py" -v
```
