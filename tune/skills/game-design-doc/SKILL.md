---
name: game-design-doc
description: Use when writing a game design doc or pitch. Template, numbers ledger, 5k cap.
---

# Game design doc

Rules: `C:\AI\shared\hermes-tuning\b\config\GAME-RULES.md` section G. Rules archive:
`C:\hermes\home\jobs\games\GAME-QUALITY-LESSONS.md`.

## 1. Shape (cap ~5,000 words)

1. Title + one-line pitch (the fantasy in one sentence, 13+ audience).
2. Core loop (5 steps max): what the player does every 3-10 seconds, what they earn, what
   they spend it on.
3. First minute: first fun action under 5 s, level 1 is a guaranteed win, the exact first
   three actions with the on-screen cue that teaches each one.
4. Systems: scoring, progression (levels or floors), failure and retry, daily challenge,
   one-more-try card, meta (coins, skins, missions, daily reward).
5. Content: level/seed rules, generators and validation, difficulty curve, par-times.
6. Juice and audio: shake, hit-stop, particles, flash, sfx per event, music loop.
7. Ads and portals: break points (natural pauses only), rewarded offers (optional, player
   chosen), portal targets.
8. Art and tone: original look (no near-copies of hit games), palette, reference mood only.
9. Risks and open questions with owners.
10. Numbers ledger (section 2 below) — mandatory, always present.

Keep it tight: bullet points and tables, no filler, no repeated paragraphs.

## 2. Numbers ledger (mandatory)

A single table that holds EVERY tunable number in the doc. Each row: parameter, value,
unit, where it appears in code (`src\data.js` key), and what it is derived from or tested
against.

| Parameter | Value | Unit | Code key | Basis / check |
|---|---|---|---|---|
| Player HP | 3 | hits | `data.player.hp` | level 1 cannot be lost (R8) |
| ... | | | | |

Rules for the ledger:
- Every "needs X or Y" or "around N" sentence in the doc gets a concrete number that is in
  the ledger. No orphan numbers: every number in the text appears in the ledger.
- One source of truth per number: if two places state it, they must match the ledger.
- Recompute every derived number (totals, prices, income per minute, time-to-unlock) in a
  script and paste the script output; never hand-add in the text.
- Check every gate against the real maximum: star gates against the all-1-star and
  all-2-star totals, unlock costs against income at the measured rate, par times against the
  measured sweep.

## 3. Prove the math

- Write a small simulator or sweep script in `work\`, save its results as JSON, and build
  the doc tables from the JSON (not retyped).
- Sanity checks to run and report: win rate rises with skill; no level is unwinnable; no
  price is unreachable in reasonable play; every cost ladder is monotone; every "X per
  minute" figure matches the ledger.

## 4. Drafting loop

Draft -> numbers check -> re-read for contradictions -> revise once more. Respect the
one-rewrite limit: if the design is dropped after the rewrite, archive it and move on.
Append one lesson line to the archive after the job (pass or fail).

## 5. Checklist before you call it done

- Word count <= ~5,000 (count it, state the number).
- Numbers ledger present and every number in the text is in it.
- Required meta described: daily challenge, one-more-try card, level 1 cannot be lost.
- No near-copy of a hit game in look, mechanics, names or currency.
- Audience 13+: no kids/6-11 framing.
- Ads described as natural-pause breaks only, rewarded optional.
