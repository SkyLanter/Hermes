---
name: task
description: "Auto-saved how-to (verify-guard): "
---

# task

Saved automatically on 2026-12-16 14:37 after a verified multi-step success.

## Original request



## Steps that worked

1. skill_view (check):

```
{"name": "devops:game-quality-lessons"}
```

2. skill_view (check):

```
{"name": "communication:retard-slack-comm"}
```

3. skill_manage (mutation):

```
{"operations": [{"action": "write_file", "file_content": "# Portal packaging & ad placement (CrazyGames / Poki)\n\nDepth for portal packaging jobs (adapter `ads.js`, per-portal zips, upload kit, checklist).\n\n## Placement rule (hard)\n\n- CrazyGames ad rules (Rewarded ads \u2192 Placement): the rewarded request button must NOT be on an\n active gameplay screen. Play screen draws only non-ad controls (free hints, menu, pause);\n rewarded offers live on the PAUSED overlay and on the results card. Midgame only from the\n results-card transition buttons (NEXT / ONE MORE TRY), never in the first 60 s, cooldown \u2265 100 s.\n- Pause overlay shape: primary `RESUME` = same width as the offers,
```

4. skill_manage (mutation):

```
{"operations": [{"action": "patch", "name": "game-quality-lessons", "new_string": "## Portal packaging & ad placement (details: references/portal-packaging-ads.md)\n\n- CrazyGames ad rules: a rewarded request button must NEVER sit on an active gameplay screen.\n Play screen draws only free hints / menu / pause; rewarded offers live on the PAUSED overlay\n (below a bigger, default-focus `RESUME`) and on the results card. Midgame only at the results\n transition buttons, never in the first 60 s, cooldown >= 100 s.\n- Rewards bought on PAUSED are held in `pendingReward` and applied on resume; ad error / skip /\n timeout returns to PAUSED with no reward and no auto-resume. Gate each offer by
```

5. skill_manage (mutation):

```
{"operations": [{"action": "patch", "name": "retard-slack-comm", "new_string": "12. **Long job threads: START, then an update at least every 10 minutes, then RESULT \u2014 post the\n update BEFORE starting any long batch.** A pass of 4-5 Playwright suites plus a video\n re-record + encode runs 10-20 minutes and silently swallows the cadence window (the gap is\n visible in the thread timestamps and Boss notices). Write the update text file and post it\n first, then run the batch; if a gap already happened, name it in the next update (gap length,\n why) instead of slipping past it. START and every update open with the literal\n `<@U0CQLRR2GUT>` mention. If the brief demands a statu
```

6. skill_view (check):

```
{"name": "devops:game-quality-lessons", "file_path": "references/portal-packaging-ads.md"}
```

7. skill_view (check):

```
{"name": "communication:retard-slack-comm"}
```

8. skill_view (check):

```
{"name": "devops:game-quality-lessons"}
```

## Verified result

Verified by re-loading the skills: `game-quality-lessons` now lists `references/portal-packaging-ads.md` in its linked files and its SKILL.md carries the new "Portal packaging & ad placement" section pointing to it (read back in full, ~70 lines, covering the play-screen rule, pause-offer/RESUME shape, deferred reward, untouched `ads.js`, test inversion + stdout redirects, doc regeneration, video re-record, `status.json`). `retard-slack-comm` SKILL.md now ends its Rules with rule 12 on the 10-mi…

Adapt paths and names to the new task; verify the result the way Boss sees it before saying done.
