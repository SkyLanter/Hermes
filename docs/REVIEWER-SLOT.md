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
  ]
}
```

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

Every reviewer receives the same compact diff, and that diff must stay under 12 KB (12288
bytes). A diff over the limit is refused, not trimmed and not sent partly.

## Old single entry files still work

A file with no `reviewers` list, like the old
`{"enabled": false, "model": "opus", "provider": "claude-cli", "cli": "..."}`, still loads and
behaves as before: it is normalized to a one element list named after its model (here `opus`),
with `require_all` defaulting to true. No manual migration is needed.
