# Reviewer slot: list of reviewers

The reviewer settings file is `reviewer.json`, beside `reviewer_slot.py` in `orchestrator/`.
The slot can hold a list of reviewers instead of one, and they run in list order: DeepSeek 1214
first, Opus 5.6 second.

## List format

Top level keys:

- `enabled` (bool): live review switch. It stays `false` until review is turned on on purpose.
- `require_all` (bool, default `true`): approval rule, see below.
- `loop_on_no` (bool, default follows `require_all`): when any reviewer answers REVIEW: FIX, send
  the diff to a fix round and review again in the same order until every reviewer answers
  REVIEW: PASS, up to `max_fix_rounds`. When `false`, one round decides and a no ends the run.
- `reviewers` (list): one object per reviewer with `name`, `provider`, `model`, `cli`.
  `name` is unique and is the key its verdict is recorded under. A malformed entry is rejected
  with a clear error naming the bad field.

Shipped config (enabled false):

```json
{
  "enabled": false,
  "require_all": true,
  "loop_on_no": true,
  "reviewers": [
    {"name": "deepseek-1214", "provider": "custom:openkodo", "model": "deepseek-v4.1-flash-1214", "cli": "hermes"},
    {"name": "opus-5.6", "provider": "claude-cli", "model": "opus-5.6", "cli": "C:\\Users\\skyla\\.local\\bin\\claude.exe"}
  ],
  "fallback_model": null,
  "auto_review_scope": "code-pr-tuning",
  "when_limit_hit": "queue-until-reset",
  "max_fix_rounds": 3,
  "updated_at": "2026-12-26T01:40:00-08:00",
  "updated_by": "worker-reviewer-slots"
}
```
`max_fix_rounds` (0 to 10, shipped 3), `auto_review_scope` and `when_limit_hit` may be omitted in
a hand written file; the loader fills them from the defaults shown above.

## Order

The runner walks the `reviewers` list in order. DeepSeek 1214 reviews first, Opus 5.6 second,
and the same order is kept on every re-review round.

## Approval rule

- `require_all` true: every listed reviewer must say OK (REVIEW: PASS) for approval. One non OK
  verdict blocks approval.
- `require_all` false: one OK verdict approves, but every reviewer still runs and every verdict
  is still recorded under its reviewer name.
- A reviewer that errors or hits its usage limit is recorded as not OK and never approves.

## Independent verdicts

Each reviewer runs on its own on the same compact diff. Each verdict is stored separately per
reviewer name (verdict, text), so one reviewer's answer never overwrites another's.

## Compact diff limit

Every reviewer receives the same prompt, and that prompt stays under 12 KB (12288 bytes).

- If the goal head, result notes and PR diff all fit, the prompt is left untouched.
- When it is over, the goal head is cut first (marked `[goal cut at 12KB]`) to leave room.
- Result notes keep a section: full when they fit in the room left, otherwise trimmed and marked
  `[results cut at 12KB]`.
- The PR diff always stays. A small diff is kept whole; a large one keeps at least half the
  prompt body budget (about 6 KB) and is cut with `[compact diff cut at 12KB]` if it is still
  over.

## Old single entry files still work

A file with no `reviewers` list, like the old
`{"enabled": false, "model": "opus", "provider": "claude-cli", "cli": "..."}`, still loads and
behaves as before: it is normalized to a one element list named after its model (here `opus`),
with `require_all` defaulting to true. No manual migration is needed.

## Opus 5.6 route lock (hard guard)

- Opus 5.6 runs only on the Claude Code CLI subscription: provider `claude-cli`, cli
  `C:\Users\skyla\.local\bin\claude.exe`, command
  `claude.exe -p --model <id> --tools "" --strict-mcp-config --no-session-persistence`.
- Every Claude model (`opus`, `opus-5.6`, `sonnet`, `haiku`, `fable`, `claude-*` ids) is refused on
  every other provider, including `custom:openkodo`, `opencode-go`, `commandcode` and
  `custom:vercel`. A config that puts one there fails to load with a clear message, and the
  reviewer never calls OpenKodo or the refusal-router. Old single-entry files get the same lock.
- If `claude.exe` is missing or fails, `review_runner.run()` writes `status: error` with a clear
  `why` (for example "Claude CLI not found at ...; it never falls back to OpenKodo"), the gate
  records it as a blocker signal, and no other provider is called. A Claude CLI failure is an
  error, never a usage-limit queue.
- DeepSeek routes (for example `custom:openkodo` with `deepseek-v4.1-flash-1214`) are unchanged.

## Rollout and wiring

- `orchestrator/reviewer.json` is read by `reviewer_slot.py` in the same folder (`--config`
  defaults to it). `orchestrator/reviewer_slot_live.py` on main is the older single-slot live copy
  and does not read the list shape; on rollout swap `reviewer_slot.py`, `review_runner.py`,
  `reviewer_gate.py` and `reviewer.json` together into the live orchestrator folder, with `enabled`
  kept `false` until Boss turns it on.
- `reviewer_gate.gate` is the caller entry and must be called only once every brief has passed,
  including fix briefs added by `make_fix`. Wiring that call into the orchestrator's `advance()`
  loop is a separate step; this PR ships the staged reviewer slot modules and config only and does
  not modify the live orchestrator.
- `auto_review_scope` `"code-pr-tuning"` skips small research or writing plans with no PR and no
  tuning words; `"all"` reviews every plan. `when_limit_hit` is validated and stored by the loader;
  the gate always queues until the limit resets, and a fallback model is not acted on in this PR.
