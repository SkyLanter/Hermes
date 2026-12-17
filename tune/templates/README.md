# Job brief templates (Batch A3)

Short brief templates for the dispatcher. Copy the template for the job kind to `brief.md`,
replace every `<placeholder>`, keep the 9 sections in order. Headers must stay in the first
12 lines because the dispatcher's `parse_headers()` reads only the first 12 lines.

| template | kind | use for | one line |
|---|---|---|---|
| game-design.md | game-design | design doc only, no build | writes `build/<slug>/design.md` with numbers, R1-R9 answers and the portal-ads spec |
| game-build.md | game-build | new HTML5 game from scratch | build, harness QA, upload kit, done.json with build_dir and upload_zip |
| game-polish.md | game-polish | fix or polish an existing game | defect list fixed, R1-R9 + harness + vision, build_dir and qa only |
| game-packaging.md | game-packaging | package a finished game for portals | game.zip, covers, gameplay video, descriptions, checklist, harness on the unpacked zip |
| writing.md | writing | docs, copy, marketing text | deliverable file with scripted checks and sourced facts |
| research.md | research | web/API research with citations | report where every claim has a live-checked source and date |
| coding.md | coding | scoped code change in a repo | TDD, scoped diff, tests re-run after the last edit |
| review.md | review | audit an artifact or diff | findings with file:line + evidence, PASS/FAIL verdict per criterion |

Example: `examples/game-build-example.md` is a filled `game-build` brief for the dummy game
`test-dummy`.

## How to fill a template

1. Copy the template to `<job-root>/brief.md`; keep the `## 1. Header` block first.
2. Set the header values: `title`, `difficulty` (hard|easy), `review` (yes|no), `notify` (yes|no),
   `kind` (one of the 8 contract kinds), `game` (game kinds only, lowercase slug).
3. Replace every `<...>` placeholder in sections 2-9. Do not add or reorder the 9 sections;
   game templates keep the `### Portal ads` block and (build/packaging) the `### Upload kit` block.
4. Section 4 lists real Hermes skill names (backticked, exact `name:` from the skill's SKILL.md).
5. Absolute paths in a brief must exist on this host; job-root outputs stay relative (`build/<slug>/`).
6. Run the linter before sending:

    python C:/AI/shared/hermes-tuning/repo/tune/tools/template-lint.py
    # deployed copy: python C:/AI/shared/hermes-tuning/tools/template-lint.py

It checks header lines (first 12 lines), the 9 sections in order, a valid kind, the done.json block,
that every referenced path and skill name exists, required keywords per kind, the 78-line limit (70 contract lines + 5-line Swarm by default
section), and the trailing `## Swarm by default` heading with its rule sentence.
Exit 0 = all templates OK, exit 1 = list of problems. `--dir <folder>` lints another folder
(for example a broken copy in `%TEMP%`).

## Swarm by default (B7c)

Every brief template ends with a `## Swarm by default` section:

    If this job has 2+ independent parts, write swarm.json per the swarm-planner skill before working; otherwise work as one job.

- Skill: `tune/skills/swarm-planner/SKILL.md` (deployed as skill `swarm-planner`): when to split, how
  to split (output ownership, difficulty easy|hard, depends_on, Unreal label), reassemble, 3 worked examples.
- B7y planner handoff: the parent writes `swarm.json` in the job root and finishes with outcome
  `swarm-planned` (done.json `status`/`outcome`; no gate, no retry used); the worker copies the plan to
  `<SHARED>/<parent_id>/swarm.json`, the dispatcher validates + fans out, and a parent with an unused
  plan never completes as a single job (the reassemble job writes the parent's result.md + done.json).
- B7y cross-device outputs: one absolute shared folder per child
  `<SHARED>/<parent_id>/children/<child job id>/out/`; the worker collects declared outputs there from
  any device and a child passes only when all declared outputs exist there; dependents and reassemble
  get explicit absolute input paths in their briefs. Helpers: `tune/test-dispatcher/swarm_io.py`
  (the dispatcher copies outputs from, and inputs to, a laptop's own disk; `branch:<name>` outputs travel
  as `out/_branches/<name>.bundle`).
- Plan schema `hermes-swarm/1` (parent_id, subjobs[{id,title,difficulty,kind,brief,outputs,depends_on}],
  reassemble{brief,checks}); valid example: `tune/templates/swarm-plan-example.json`.
- Lint a plan with `python tune/tools/swarm-plan-lint.py swarm.json` (exit 0 pass, 1 with FAIL lines).
- Append the section at the END of each brief template only (after section 9); do not reorder sections.
