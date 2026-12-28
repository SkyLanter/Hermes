# Report review order (predone, DeepSeek 1214, Sonnet 5.6)

`orchestrator/review_loop.py` runs every report through one strict order on the
same head SHA:

```
predone (report ready for this head SHA)
  |
  v
deepseek-1214 review (DeepSeek V4.1 Flash 1214)
  | FAIL -> fix, push new SHA -> restart at predone
  | PASS on the same SHA
  v
sonnet-5.6 review (Sonnet 5.6 through the Claude Code CLI, claude-sonnet-5-6)
  | FAIL -> fix, push new SHA -> restart at predone
  | PASS on the same SHA as DeepSeek
  v
merge (gated)
```

## Enforced rules

- The reviewer tuple must be exactly `("deepseek-1214", "sonnet-5.6")`. A wrong order
  (for example Sonnet first), a missing reviewer or a renamed reviewer raises
  `ValueError("review order must be predone then deepseek-1214 then sonnet-5.6")`
  before any review or merge can happen.
- A predone callable is required. Without one, `ReviewLoop(...)` raises
  `ValueError("predone step is required before any review")`.
- The predone step runs first for each head SHA, before DeepSeek. A not-ready
  result, an exception, or a head move during predone blocks the PR; no reviewer
  runs and nothing merges.
- A PASS only counts for the exact head SHA that was reviewed. A FAIL from either
  reviewer runs the fixer, reads the new head SHA, and restarts the chain at the
  predone step so predone, DeepSeek and Sonnet all run again in order on the new SHA.
- The predone step can be customized with `--predone-cmd` (or
  `REVIEW_LOOP_PREDONE_CMD`); it gets `{pr}`, `{sha}`, `{round}` and `{prompt_file}`
  and exit 0 means ready. When no predone command is configured the predone step
  fails closed: it returns not ready and the PR is blocked before any reviewer runs
  (the built-in path cannot verify that a report for the exact head SHA is ready).
  The step never modifies the working tree.

## Tests

```
python -m unittest discover -s orchestrator/tests -p "test_report_order.py" -v
python -m unittest discover -s orchestrator/tests -p "test_review_loop.py" -v
```

`test_report_order.py` asserts the exact event order predone -> deepseek-1214 ->
sonnet-5.6 on the same SHA, rejects Sonnet-first and missing-predone setups, and
shows a FAIL from either reviewer sends the report back to fix and restarts at
predone on the new SHA. `test_review_loop.py` covers the live `run_predone`
adapter (command template, prompt file cleanup, nonzero exit, head moves, and the
fail-closed default when no predone command is set) plus `_as_predone` parsing.
