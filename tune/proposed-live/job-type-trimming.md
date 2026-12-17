# E-4 trimmed tools per job type: measured (proposed-live notes, NOT deployed)

Measured 2026-12-16 on hermes v1.0.4, profile hermes-tune, model deepseek-v4.1-flash-1214.
Method: `hermes -p hermes-tune -z "Reply with the single word OK." --usage-file <job>\evidence\<name>.json`
with `-t <toolsets> -s <skills>` from `jobtypes.build_args(type)`. `input_tokens` comes from
the usage file (first call; full raw numbers in the job's `evidence\*`).

## Before / after (first-call input tokens)

| run | args | input tokens | vs default |
|---|---|---|---|
| a default (no -t) | (none) | 21,862 | - |
| b writing | -t file,terminal,skills,todo,no_mcp -s job-runbook | 14,963 | -6,899 (-31.6%) |
| c game-build | -t file,terminal,code_execution,skills,todo,mcp-playwright -s job-runbook,phaser-arcade-build,playwright-game-qa,game-self-review | 20,972 | -890 (-4.1%) |
| d coding | -t file,terminal,code_execution,skills,todo,no_mcp -s job-runbook,self-check-before-submit | 16,670 | -5,192 (-23.7%) |

Supporting probes (same prompt):

| probe | input tokens | reads |
|---|---|---|
| e -t file,terminal,skills,todo (no sentinel, no -s) | 13,718 | base toolsets only |
| f game-build toolsets incl code_execution, no_mcp, no skills | 14,371 | +code_execution = 653 |
| h f + mcp-playwright | 14,761 | playwright MCP = 390 tokens |
| i game-build toolsets + 5 skills (old list), no mcp | 21,636 | 5 skills = 7,265 |

Per-skill cost over f (each run = f's toolsets + one skill): job-runbook +1,245,
phaser-arcade-build +1,640, playwright-game-qa +1,294, game-self-review +2,032,
self-check-before-submit +1,054. Sum 7,265 = i - f, so the skill cost is linear.

## What this proved

1. Default surface = all 17 CLI toolsets + plugin toolsets (a2a, mobile_device) + 4 MCP
   servers (claude-mem, github, playwright, artex) = 21,862 tokens. A trimmed `-t` list
   alone (no sentinel) is 13,718: toolsets/MCP trimming saves 8,144 tokens (37%).
2. MCP servers do NOT load when `-t` is an explicit list that names no `mcp-<server>`:
   probe e (no `no_mcp`, no skills) is 13,718, the same base that b reaches by subtraction
   (14,963 - 1,245 job-runbook = 13,718). So no `--ignore-user-config`, no new profile and
   no per-type profile overlay is needed to drop claude-mem/github/artex; `build_args`
   still appends the harmlessly named `no_mcp` sentinel for empty lists.
3. `mcp-playwright` costs only 390 tokens (config already limits it to 19 browser_*
   tools), so game types get it and nobody else does.
4. The real cost driver is preloaded skills: 1.0-2.0k tokens each, paid on every call.
   Hence the trim in `job-types.json`: game-build/polish preload 4 (job-runbook,
   phaser-arcade-build, playwright-game-qa, game-self-review; self-check-before-submit is
   covered by job-runbook + game-self-review), coding 2, game-design 2, game-packaging 2,
   writing/research/review/default 1 (job-runbook). All 8 B1 skills stay installed; a job
   can `skill_view` the rest on demand.
5. Game-build is the one type that is nearly flat vs default (20,972): the trim removes
   8.1k but 4 preloaded skills add 6.2k and playwright 0.4k. Dropping playwright-game-qa
   from the preload would give 19,678 (-10.0%) if a lower token budget matters more than
   having the QA harness text in every call.

## Known limits

- `-s` preloads skill bodies into the prompt; there is no lazy "load if used" flag. Trim
  the preload lists in `job-types.json` if skill token cost outweighs compliance.
- `classify()` is keyword/header based; keep the brief header `kind: <type>` for exact
  routing (all real briefs today classify as expected: baseline-game-* -> game-build,
  batchA-4 -> review, everything else coding).
- Nothing here changes the live worker; the hook is in `tune\test-dispatcher\worker.py`
  only ([B4] `_b4_tooltrim_args`).

## R1-B B1 fix (rework round 1, after Opus review)

The E-4 trim above dropped the `vision` toolset from every type and `browser` from the game
kinds, so game jobs lost `vision_analyze` (the A2 game-self-review gate needs
`vision_checked >= 5`) and the built-in browser tools. Fix in `tune\config-b\job-types.json`
(deployed to `b\config\job-types.json` by `tools\deploy-test-B.ps1 -Part config`):

| type | effective `-t` list after R1-B B1 |
|---|---|
| game-build | file,terminal,code_execution,skills,todo,vision,browser,mcp-playwright |
| game-polish | file,terminal,code_execution,skills,todo,vision,browser,mcp-playwright |
| game-packaging | file,terminal,code_execution,skills,todo,vision,browser,mcp-playwright |
| review | file,terminal,skills,todo,vision,no_mcp |
| research | file,web,skills,todo,terminal,no_mcp |
| game-design / coding / writing / default | unchanged |

- `vision` (vision_analyze with DeepSeek V4.1 Flash 1214) and `browser` are restored on all
  three game kinds; game kinds also keep `mcp-playwright` and `code_execution`; `review` gets
  `vision` to judge screenshots.
- `tools-b\jobtypes.py` now exposes `GATE_TOOLSETS = ("file", "terminal")`,
  `gate_toolsets()` and `missing_gate_toolsets(job_type)`: every job kind must keep the tools
  the done.json gate depends on (write result.md/done.json/qa files; run the verify commands).
  `research` gains `terminal` for that reason.
- `python tune\tools-b\jobtypes.py --toolsets` prints the effective list per kind plus
  `gate_gaps=[]`.
- Test: `python tune\tools-b\tests\test_jobtypes.py` -> 40 tests OK, `TestB1ToolCoverage`
  prints the effective toolsets for game-build, game-polish, writing and coding and asserts
  vision + browser + file/terminal (+ code_execution, mcp-playwright) on game kinds and
  file + terminal on every kind.
