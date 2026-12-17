# Design-document numbers pass (Stage 1–2 picks and builds)

A reviewer (Opus) scores a design doc 7–8/10 with "the design holds, but more than ten numbers
contradict each other and draft text is left in — clean it in one pass". This file is the
procedure that pass takes: measure, arbitrate, write once, verify, re-submit.

## What a doc of this class contains

Sections the brief demands (keep every one when rewriting): target player/portal, 30-second
hook, core loop numbers, first-5-minute script, progression, juice list, sound list, ad points,
9-point addiction checklist, references/competitor notes, portal pass/fail checklist, share
card + copy-result (emoji strip, no link), daily seed/reward, one-more-run reasons, mobile
portrait + landscape notes, lessons must-avoids (R1–R9 mapped), "What an 11/10 looks like",
"Ads and upload package", self-critique vs 11/10, sim evidence appendix, playtest protocol.
Every number carries a tag: **[P]** kept from the research pick, **[S]** measured by the job's
simulator, **[N]** new in this revision.

## Procedure

1. **Read the whole job folder first:** `brief.md`, `review.md` (all lines — "block B" items
   often hide mid-file), `status.json`, and the doc. A 70 KB doc is ~2 read_file calls; do both
   before editing because reads get pruned in long sessions and you will write the full file.
2. **Find the sim and the persisted dataset.** Job work dir is
   `C:\AI\jobs-local\<job-key>__a1\work\`. Check for `*sim*.py`, `measure*.py`, `*sweep*.py`,
   and a results JSON. If the only dataset is the old sim (e.g. an 8-band variant) and the fix
   needs more bands, write a generator script (`mk_sim3.py` → `pp_sim3.py`) rather than editing
   the old one, so the old numbers stay reproducible.
3. **Re-run the sweep and persist it to JSON** (`work\meas3.json`, keys per bot/mode), with
   every analysis script re-runnable from that file. Output printed to the terminal is lost when
   context is compacted — the JSON is the artifact.
4. **Arbitrate every contradiction with one rule:** the sim-measured [S] value wins; where a
   section is structurally wrong, fix the formula or the script narrative, not the digit. Keep
   one bot dataset for the whole document; retire the old sim's tables to a "superseded" note
   in the appendix and add the old values to a banned-string list for the final scan.
5. **Write the NUMBERS LEDGER at the very top** (after the title/tag line, before §1): one row
   per quantity — Value (with tags) — Used in §refs. Then write the body quoting it. When a
   value is derived (ladder ×1.12^n, camera clamp boundary mass, per-event weather percent),
   compute it in python before typing it in — never in your head.
6. **Design-risk fixes are sim changes, not prose.** "Unlocks after 1:00" = add late bands and
   thresholds to the sim, re-run, quote the measured size-up times; "weather matters late" =
   scale rain/wind with current mass and quote the measured swing. Anything the sim still does
   not model (ambush rule, upgrades, continuous Time Attack) is labelled design spec in the
   text and in the appendix's known-limits paragraph.
7. **Rewrite with write_file once**, then apply later corrections as small anchored replaces in
   a python script that asserts `count(old) == 1` before each replacement.
8. **Verify before posting:** banned old values absent, no draft leftovers (search for the
   phrases the review quoted: music/coins/canvas placeholders, truncated sentences), headings
   list matches the section inventory, ledger sits before §1, `md5sum result.md`, `wc -c`,
   `progress.md` appended; re-run the node ads harness from `work/` and capture the
   `N/25 checks passed` tail; then `python C:\hermes\home\scripts\ping_retard.py --event reply`.
9. Reply in the job's Slack thread with the result path, MD5, size/word count, what changed
   (contradictions fixed + design risks answered), and what was verified this turn.

## Pitfalls

- **Grep the sim for bot parameters before restating them.** The old doc described the greedy bot
  as "0.4 s decisions"; the sim code used `0.25`. Search `pp_sim*.py` for `player ==`, `dec`,
  `tick`, `skill`, `CHASE_CAP` before writing prose about the bots.
- **numpy multiprocessing sweeps hang with a big pool.** `mp.Pool(11)` timed out (exit 124) twice;
  `mp.Pool(8)` with `OMP_NUM_THREADS=1`, an `if __name__ == '__main__':` guard and flushed
  progress prints completed in ~1 min. Always cap the pool at core count − a few and run with a
  generous timeout (600 s).
- **Bots returning dicts vs numbers:** analysis scripts that mix per-run dicts and scores throw
  `TypeError: '<' not supported between instances of 'dict' and 'dict'` — append `x["score"]`.
  A `trace` entry is a 2-tuple `(t, size)`; unpack two values, not three.
- **Arithmetic traps seen in review:** `+0.6%/s for 10 s` is `1.006**10 = +6.2%`, not linear; a
  ladder rounded "to the nearest 10" must say half-up (3,850×1.12^5 = 6,785.0 → 6,790);
  camera clamp boundary mass from `r = 18*(1+m/25)**0.45`: zoom leaves 1.0 at m = 869 (r = 90),
  hits the 0.40 floor at m = 6,822.
- **Rounded/derived values in the body must match the ledger character-for-character** (6,790
  not 6,780; 33,160 not 29,290). The banned-string scan catches the retired ones; a grep for the
  ledger's key values catches typos.
- **A node harness next to its module must be run from the module's directory** (`cd work &&
  node ads_check.js`); running it from the job dir fails on `require('./ads.js')`.
- **Old sim2 numbers look plausible and survive.** Build the scan list from the retired tables
  (medians, ranks, rival counts, combo shares, shop totals, album size) before editing; a
  leftover pair such as an old per-yard 3★ count in the ledger is the hardest to spot.
- **Slack/Retard handoff:** the job thread is the only place to post; the final Slack reply is
  the "post the result and MD5 here". After it, `ping_retard.py --event reply` returns HTTP 200
  and returns the runUuid to cite.
