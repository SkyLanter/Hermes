# Scan prompt (same file to Opus and Neon)

Replace `<SHA>` with the exact `git rev-parse HEAD` of a clean `origin/main`.

```
Repo: C:\shop\Sassy-closet (github.com/SkyLanter/Sassy-closet), checked out at commit <SHA>
on origin/main. This is a READ-ONLY scan: do not modify, create or delete any file.

Task: List up to 5 small, safe, high-value fixes for this repo at <SHA>: real bugs,
failing or missing tests, flaky CI, error handling. For each give file(s), the problem,
the fix, and the test that proves it.

Excluded (never suggest): anything visual (CSS, layout, markup, copy/wording), price /
pricing formula / tiers, S06, data/held.json, sassy-closet/lib/store.ts, Meta
(Facebook/Instagram) changes, any data delete, and anything that needs a human decision.

Format for each idea as:
IDEA n: <one-line title>
FILES: <paths>
PROBLEM: <what is wrong>
FIX: <smallest change>
TEST: <the test that proves it>
```

Cross-check pass (the other model's list goes into the placeholder):

```
Do not use any tool. Answer from the code quoted below, in one pass.

A second reviewer proposed these <N> fixes for this repo at <SHA>. For each, say AGREE if
it is a real, small, safe fix with a test that proves it, or DISAGREE with one line of why.
Be strict: if the bug cannot actually be reached, or the fix would change look, layout,
markup, copy, price, data/held.json, S06, Meta, or delete data, say DISAGREE.

<their ideas, with the relevant code quoted>

Answer format, exactly one block per idea:
IDEA n: AGREE | DISAGREE — <one line: why>
```
