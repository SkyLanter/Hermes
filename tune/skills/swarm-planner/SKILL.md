---
name: swarm-planner
description: Split a job into safe parallel sub-jobs and write swarm.json.
version: 1.0.0
author: Hermes tune
license: MIT
platforms: [windows]
metadata:
  hermes:
    tags: [swarm, planner, parallel, routing, brief, done.json]
    category: devops
---

# Swarm planner (split a job into safe parallel sub-jobs)

Boss rule (Dec 17 2026): split every job into as many parallel sub-jobs as is SAFE, spread over the
NUC (first, under 80% RAM), the Scar (hard sub-jobs, under 85% RAM) and the Acer (easy sub-jobs
only, under 85% RAM; never a hard sub-job on the Acer), and over all 3 provider subscriptions
(OpenKodo, OpenCode Go, GOAT). Small jobs that cannot be split safely run as one job - never force
a split.

## Decide: split or work as one job

If the job has 2+ independent parts, write swarm.json per this skill before working; otherwise
work as one job. Split only when ALL of these hold:
- 2+ independent parts that can be finished without each other's edits (separate files, areas or defects).
- Every required output can be owned by exactly ONE sub-job (a relative file/folder path or a git branch).
- A reassemble step can merge the pieces and prove the merge (final merge + self-check + done.json gate).
- Each sub-job is real work (more than a one-line edit); splitting tiny work only adds overhead.

Do NOT split: one small change; parts that edit the same files (outputs would overlap); ordered
steps where the next cannot start before the previous finishes (keep them in one sub-job, or use
depends_on only for a real handoff); vague work with no clear output owner. If unsure, run as one job.

## How to split

- One sub-job per file, area or defect. Parallel by default: as many sub-jobs as is safe
  (2..max_subjobs, 8 in the test dispatcher), never more than there are independent output owners.
- Output ownership: outputs are relative paths or branch names. No two sub-jobs may own
  overlapping paths (the same path, or one folder containing the other). A sub-job edits only its
  own outputs/branch.
- depends_on: list of sub-job ids that must finish first; only for a real handoff (e.g. QA after
  art/audio/UI). Independent sub-jobs use [] so they run in parallel. No cycles, no unknown ids.
- difficulty: "easy" = isolated docs/copy/template/text or small single-file fix; "hard" =
  invasive code, multi-file refactor, tricky debugging, performance or anything risky. Unsure -> "hard".
- kind: normal job kind (coding, game-polish, game-build, game-design, game-packaging, writing,
  research, review).
- Unreal: any Unreal Engine / UE5 / .uproject / Unreal C++ / Blueprint / cook / package sub-job is
  labelled `"unreal": true` (or a kind containing "unreal", e.g. "unreal-coding"). It goes to the
  NUC first, then the Scar, and to the Acer ONLY as a last resort when NUC and Scar are both
  unavailable (offline) or over their RAM gates. Hard Unreal jobs never go to the Acer.
- Do NOT pick devices or providers in swarm.json - the dispatcher/router routes each child and
  spreads them. Providers: OpenKodo first, then OpenCode Go / GOAT (30/70 until Sun Dec 20 4 PM PT,
  then 50/50), then queue; never Nebius; DeepSeek V4.1 Flash 1214 only.

## swarm.json (schema hermes-swarm/1, written in the job root before working)

```json
{
  "schema": "hermes-swarm/1",
  "parent_id": "<parent job id>",
  "subjobs": [
    {
      "id": "<unique-slug>",
      "title": "<one line>",
      "difficulty": "easy|hard",
      "kind": "coding",
      "brief": "<self-contained work order>",
      "outputs": ["relative/path"],
      "depends_on": []
    }
  ],
  "reassemble": {
    "brief": "<how to merge the pieces and close the parent>",
    "checks": ["<command that must pass after the merge>"]
  }
}
```

- id: unique slug; child job ids become `<parent_id>__s<n>`.
- brief: full text (or `{"file": "path"}` / `{"text": "..."}`): inputs, files it may touch, rules,
  acceptance tests, result.md + done.json ending (each child writes its own).
- reassemble.brief: merge order, conflict rule, which files change in the parent.
- reassemble.checks: concrete commands (tests, template-lint, self-review) that prove the merged
  parent is done. The parent runs them plus its 5-loop self-check before writing done.json.
- Lint before working: `python C:\AI\shared\hermes-tuning\tools\swarm-plan-lint.py swarm.json`
  (deployed copy; repo copy `tune\tools\swarm-plan-lint.py`) must exit 0: it checks schema, unique
  ids, non-overlapping outputs, no cycles, easy|hard, reassemble.

## Worked example 1 - 4-defect fix job (4 independent sub-jobs)

Brief lists defects D1 demo-scroll jitter in `src/game.js`, D2 missing pause icon in
`src/ui.js`, D3 wrong best-score key in `src/storage.js`, D4 README controls text in `README.md`.
Four different files -> four output owners, all parallel:

```json
{"schema": "hermes-swarm/1", "parent_id": "20261217-game-bugs",
 "subjobs": [
   {"id": "fix-scroll", "title": "Fix D1 demo scroll jitter", "difficulty": "hard", "kind": "coding",
    "brief": "Fix D1 in src/game.js only. Acceptance: no jitter at 60 fps; loop plays start->game over.",
    "outputs": ["src/game.js"], "depends_on": []},
   {"id": "fix-pause", "title": "Add D2 pause icon", "difficulty": "easy", "kind": "coding",
    "brief": "Add the pause icon in src/ui.js only. Acceptance: icon toggles pause, 13+ tone.",
    "outputs": ["src/ui.js"], "depends_on": []},
   {"id": "fix-best", "title": "Fix D3 best-score key", "difficulty": "easy", "kind": "coding",
    "brief": "Fix the storage key in src/storage.js only. Acceptance: best score survives reload.",
    "outputs": ["src/storage.js"], "depends_on": []},
   {"id": "fix-readme", "title": "Fix D4 controls text", "difficulty": "easy", "kind": "writing",
    "brief": "Correct controls in README.md only. Acceptance: text matches the real keys.",
    "outputs": ["README.md"], "depends_on": []}
 ],
 "reassemble": {"brief": "Merge the 4 diffs as-is (no shared files) and close the parent.",
   "checks": ["run the game harness: 5 viewports, 0 console errors", "one fresh full re-read of result.md"]}}
```

## Worked example 2 - game polish split art / audio / UI / QA

One build folder, but each sub-job owns its own area; QA comes after the other three:

```json
{"schema": "hermes-swarm/1", "parent_id": "20261217-polish-lantern-drift",
 "subjobs": [
   {"id": "art", "title": "Polish art: lantern glow + enemy sprites", "difficulty": "easy", "kind": "game-polish",
    "brief": "Replace sprites under build/lantern-drift/assets/art/ only; original art, 13+ tone.",
    "outputs": ["build/lantern-drift/assets/art/"], "depends_on": []},
   {"id": "audio", "title": "Polish audio: music loop + hit/win sounds", "difficulty": "easy", "kind": "game-polish",
    "brief": "Add/trim audio under build/lantern-drift/assets/audio/ only; mute-safe, no autoplay errors.",
    "outputs": ["build/lantern-drift/assets/audio/"], "depends_on": []},
   {"id": "ui", "title": "Polish UI: HUD + one-more-try card", "difficulty": "hard", "kind": "game-polish",
    "brief": "Edit build/lantern-drift/src/ui.js and hud.css only; text >= 13 px, no overlap.",
    "outputs": ["build/lantern-drift/src/ui.js", "build/lantern-drift/src/hud.css"], "depends_on": []},
   {"id": "qa", "title": "Full QA pass: harness + vision + report", "difficulty": "easy", "kind": "game-polish",
    "brief": "After art/audio/UI: run selfreview.js and vision checks on the merged build; write qa/ and result.md.",
    "outputs": ["qa/"], "depends_on": ["art", "audio", "ui"]}
 ],
 "reassemble": {"brief": "art/audio/UI touch disjoint paths; QA runs last on the merged build. Parent writes done.json.",
   "checks": ["qa/selfreview.json: 5 viewports, 0 console errors, ad break ok, ad fail ok", "qa vision: 5 checked, 0 fail"]}}
```

## Worked example 3 - writing job for 3 games

Three games, three copy packs, one sub-job each; all easy and fully parallel:

```json
{"schema": "hermes-swarm/1", "parent_id": "20261217-store-copy-3-games",
 "subjobs": [
   {"id": "game-a-copy", "title": "Store copy for game A", "difficulty": "easy", "kind": "writing",
    "brief": "Write short + long description and 5 tag lines for game A into drafts/game-a/. 13+ tone, no banned claims.",
    "outputs": ["drafts/game-a/"], "depends_on": []},
   {"id": "game-b-copy", "title": "Store copy for game B", "difficulty": "easy", "kind": "writing",
    "brief": "Write short + long description and 5 tag lines for game B into drafts/game-b/. 13+ tone, no banned claims.",
    "outputs": ["drafts/game-b/"], "depends_on": []},
   {"id": "game-c-copy", "title": "Store copy for game C", "difficulty": "easy", "kind": "writing",
    "brief": "Write short + long description and 5 tag lines for game C into drafts/game-c/. 13+ tone, no banned claims.",
    "outputs": ["drafts/game-c/"], "depends_on": []}
 ],
 "reassemble": {"brief": "Merge the three drafts into result.md, unify tone, check every claim against each design doc.",
   "checks": ["every game has short + long description and 5 tag lines", "no banned claims; 13+ tone; ledger numbers match drafts"]}}
```
