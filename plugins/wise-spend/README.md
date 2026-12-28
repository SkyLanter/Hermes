# wise-spend

Wise token spending for a Hermes turn. It decides, before any tool runs, how
much a question is allowed to cost:

1. **Trivia gets zero lookups.** Knowledge questions ("what is", "define",
   "difference between", "who was" ...) are answered from model memory. Any
   other plain question gets at most ONE fast lookup round.
2. **Independent reads are batched.** All reads in one round with no
   dependency share a single call (one wave). Reads that wait on another read
   land in later waves and are deferred out of a one-lookup turn.
3. **Repeated status reads are cached.** A status answer is stored with the
   Pacific time of the read (`2026-12-26 02:01:00 PT`). A repeat inside the
   TTL (default 600 s) answers with zero lookups and carries that PT stamp;
   an expired entry is stale and costs one re-read.
4. **Heavy checks run only for a real failure.** A failure question ("why did
   the build fail", "the suite is broken") allows a heavy check only when a
   real failure signal is present: non-zero exit code, error line, missing
   path, or a failing test count above zero. A clean signal, a zero exit or
   no failure count refuses the heavy check and leaves one fast lookup.

This is a **staged prebuild**. Nothing here is installed, wired into a live
Hermes, or changes any machine setting. It is a library plus a CLI, so a
later PR can call it from the wake or orchestrator path.

## Layout

```
plugins/wise-spend/
  Cargo.toml            crate wise-spend, zero external crates
  src/lib.rs            classify, Signal, allow_heavy, plan_turn, remember_status, Decision
  src/batch.rs          ReadRequest, plan_batches (waves, dependency check)
  src/cache.rs          StatusCache (PT stamps, TTL, JSON load/save)
  src/estimate.rs       before/after token estimate for a scenario
  src/main.rs           CLI: plan, batch, estimate
  tests/wise_spend.rs   integration tests (rules end to end, scenario, CLI)
  scenarios/session.json  the 16-turn scenario used for the token estimate
```

Written in Rust because Boss's rule is Rust by default for new tools, and it
adds no dependency: it reuses the std-only JSON value and Pacific time helpers
from `plugins/hermes-wake/collector` (same repo) by path dependency, so it
builds offline with `cargo test --offline`.

## CLI

```
wise-spend plan --question Q [--now T] [--reads FILE] [--signals a,b]
                [--cache FILE] [--value V] [--ttl SECS]
wise-spend batch --reads FILE
wise-spend estimate --scenario FILE [--json]
```

`--now` takes an ISO time with offset (`2026-12-26T02:01:00-08:00`), a Pacific
wall time (`2026-12-26 02:01`), or `now`. Signals: `exit:<n>`, `error_line`,
`error:<text>`, `missing_path`, `test_failed:<n>`, `clean`, `ok`.

Example: first status read is a miss and is stamped, the repeat is a hit.

```
$ wise-spend plan --question "is the job done" --now 2026-12-26T02:01:00-08:00 \
    --value "done, job 731 finished" --cache status-cache.json
{ "cache": "miss", "lookups": ["status"], "store_after_read": true,
  "checked_at_pt": "2026-12-26 02:01:00 PT", ... }

$ wise-spend plan --question "is the job done" --now 2026-12-26T02:04:00-08:00 \
    --cache status-cache.json
{ "cache": "hit", "max_lookups": 0, "lookups": [],
  "cached_value": "done, job 731 finished",
  "checked_at_pt": "2026-12-26 02:01:00 PT", ... }
```

## Before / after token estimate

Run it yourself:

```
cd plugins/wise-spend
cargo run --offline -- estimate --scenario scenarios/session.json
```

The scenario is 16 realistic turns: 4 trivia, 5 status (three repeats inside
the TTL, one stale), 4 lookup (one with 4 independent reads, one with 3, one
with a 3-deep dependency chain), 2 failure questions (one clean signal, one
real failure), plus plain reads.

Model, stated so the numbers can be argued with: every model call re-sends
the whole context, so a call costs the context at that moment. Context starts
at 6000 tokens (system prompt, rules card, memory) and grows by every tool
output and every answer (120 tokens). Baseline = what an unguarded turn does
today: one separate call per read, no cache, heavy check on every failure
question. Wise = this crate. A cache hit embeds the cached value in the answer
prompt once (charged) but costs no extra lookup call.

Measured output of the binary on 2026-12-26 (cargo 1.100.1, rustc 1.100.1):

```
turn | tier   | note | base calls | base tokens | wise calls | wise tokens
1 | trivia | trivia: 0 lookups, 1 read skipped | 2 | 12800 | 1 | 6000
2 | status | status cache miss: one read, stamped 2026-12-26 02:01:00 PT | 2 | 13990 | 2 | 12390
3 | status | status cache hit (2026-12-26 02:01:00 PT), 0 lookups, 150 value tokens embedded | 2 | 14530 | 1 | 6540
4 | status | status cache hit (2026-12-26 02:01:00 PT), 0 lookups, 150 value tokens embedded | 2 | 15070 | 1 | 6660
5 | status | status cache stale: one re-read, stamped 2026-12-26 02:12:00 PT | 2 | 15610 | 2 | 13410
6 | trivia | trivia: 0 lookups, 1 read skipped | 2 | 16600 | 1 | 6900
7 | lookup | 4 reads batched into 1 wave, 0 deferred | 5 | 50000 | 2 | 16440
8 | lookup | 3 reads batched into 1 wave, 0 deferred | 4 | 48560 | 2 | 20680
9 | lookup | 1 read batched into 1 wave, 2 deferred | 4 | 54440 | 2 | 23020
10 | heavy | no failure signal: heavy refused, 1 read in 1 wave | 3 | 46140 | 2 | 24960
11 | heavy | real failure signal: heavy check allowed, 1 read in 1 wave | 3 | 53400 | 3 | 43500
12 | trivia | trivia: 0 lookups, 0 reads skipped | 1 | 19020 | 1 | 15720
13 | status | status cache miss: one read, stamped 2026-12-26 02:23:00 PT | 2 | 38480 | 2 | 31880
14 | status | status cache hit (2026-12-26 02:23:00 PT), 0 lookups, 200 value tokens embedded | 2 | 39120 | 1 | 16360
15 | lookup | 1 read batched into 1 wave, 0 deferred | 2 | 40560 | 2 | 33560
16 | trivia | trivia: 0 lookups, 1 read skipped | 2 | 42300 | 1 | 17400
TOTAL (16 turns): baseline 40 calls / 520620 tokens, wise 26 calls / 295420 tokens, saved 14 calls / 225200 tokens (43.3%)
```

Short version: **40 calls to 26 calls, 520,620 to 295,420 tokens, 43.3% less**.
No turn spends more under the wise policy (the tests assert that per turn).
Turn 11 (real failure) spends the same as baseline on purpose: a real failure
still gets the heavy check.

## Tests

```
cd plugins/wise-spend
cargo test --offline
```

51 tests: 25 unit tests in the library (classification, signals, batch waves,
cache TTL and JSON, estimate arithmetic) and 26 integration tests in
`tests/wise_spend.rs` (each of the four rules end to end, the shipped
scenario, and the CLI binary via `CARGO_BIN_EXE_wise-spend`).

## Limits, stated plainly

- The classifier is a keyword cue list (English). It is deterministic and
  testable, not a model. Status is matched before trivia, failure cues before
  status, so "what is the status" is a status read and "why did the build
  fail" is a failure question.
- In a one-lookup turn only wave 0 runs; reads that depend on another read
  are deferred, not guessed.
- The token estimate is a model (context re-sent per call), not a live meter.
  Swap in real usage numbers from the cost footer when a live run exists.
- The cache key is the normalized question wording only, not the target.
  Two status questions with identical wording about different targets inside
  the TTL would share one entry. A later version can key on target plus
  question.
- In the estimate, a cache hit charges the embedded value once in the
  answering turn and does not grow the stored context afterwards, while a
  baseline read does grow it. That is slightly generous to the wise policy in
  later turns; the per-turn figures in the table are the per-turn truth.
- Not wired into Hermes yet: no plugin hook, no config change, no install on
  any machine. That wiring is the next PR, after Boss reviews this one.
