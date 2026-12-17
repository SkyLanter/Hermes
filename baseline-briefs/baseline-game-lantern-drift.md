title: BUILD 11/10 - LANTERN DRIFT (Step B, one long build) (retry)
difficulty: hard
review: yes
notify: yes

# ONE LONG BUILD - LANTERN DRIFT (overkill 11/10 target)

FIRST read C:\hermes\home\jobs\games\GAME-QUALITY-LESSONS.md and obey every rule. Work in your own Slack thread in #retard-hermes (C0CQTK01328) for LANTERN DRIFT only: post START, an update at least every 10 minutes, and RESULT. Do not deploy, do not upload to any portal, no GitHub, no secrets, no Nebius.


## RETRY NOTE (attempt 2, queued by Retard 12:52 PT)
Attempt 1 (job 20261216-110230-build-pick-01-lantern-drift) died: the gateway stopped it after 30 min with no tool call ("Agent inactive for 30 min", API call #21) and delivered nothing. err.log also showed "install out of sync (venv: out of sync with uv.lock)".
- First look for any partial work from attempt 1 under C:\hermes (out\lantern-drift or similar) and CONTINUE from it; do not start over if it exists.
- Avoid the inactivity timeout: work in small steps, never one giant generation. Write files incrementally, run a tool call at least every few minutes, and update progress.md after every step.
- Checkpoint: copy the current playable build to this job folder (build\lantern-drift\) and update result.md after EVERY loop, so a crash never loses the work.
- If the venv/uv error blocks a tool, post it in the Slack thread and continue with what works.

## Inputs (read all before coding)
- Approved design (Opus 8/10): C:\AI\shared\jobs\20261216-094123-design-pick-01-lantern-drift\result.md. This is the spec; keep its numbers.
- Opus design fix notes: C:\AI\shared\jobs\20261216-094123-design-pick-01-lantern-drift\review.md. Apply EVERY numbered fix note first and write how each was resolved in progress.md.
- Portal rules: C:\AI\shared\jobs\stage1\20261216-research-picks\portal-playbook.md.

## G42 build rules
Phaser 3 with full juice (shake, tweens, particles, real hit-stop that freezes tweens+camera, screen flash, squash/stretch), jsfxr/Howler sound for every action, success, fail, UI and a music loop, Playwright playtest bot, progress.md kept current, QA checklist, mobile portrait + landscape, daily seed/reward, share card / copy result, onboarding in the first 30 s with no text walls, 9-point addiction checklist mapped to real features.

## What an 11/10 looks like
Better than the best portal game in its genre on feel, juice, sound, first-minute hook, retention and polish. A new player is hooked within 30 s, wants "one more run" at every results screen, and nothing looks placeholder.

## Ads and upload package (required)
1. ads.js adapter: CrazyGames HTML5 SDK v3 + Poki SDK + no-op local mode (auto-detect; ?ads=local forces it). Calls loading start/stop and gameplay start/stop. Midgame breaks ONLY at natural pauses (run end, level/wave set cleared), never mid-action and never in the first 60 s, with a cooldown. Rewarded ads optional and player-chosen with a clear bonus (revive, double reward). Mute all audio and pause input during any ad, then resume. Ad error, adblock or no SDK never freezes or breaks the game (timeout fallback). No outside ad networks, links or popups.
2. Portal-ready build: static HTML5, index.html at zip root, relative paths, works in an iframe, no network calls except the portal SDK, under 10 MB, playable in ~5 s, desktop + mobile touch, zero console errors, localStorage saves, back-button safe, tab-switch pauses + mutes.
3. Upload kit in THIS job folder under upload\: game.zip; covers 1920x1080, 800x450, 512x512; 15-30 s gameplay video/GIF captured by the Playwright bot; title, short + long description, controls text, tags/genre; submission-checklist.md mapping every CrazyGames and Poki requirement to pass/fail with proof, including a run with the SDK stubbed to FAIL and a run with a stub SDK showing break + rewarded flow with audio muted.

## No time limit: internal loops
Loop: build -> Playwright bot (desktop 1280x720 + phone 390x844 + landscape 844x390; normal, failing and missing SDK) -> honest self-score against the 11/10 definition, the ad rules and the portal checklist -> fix the weakest area -> repeat. Log every loop's scores in progress.md. Submit ONLY after at least 5 loops, when the self-score is 10+ and the upload kit is complete.

## Result
result.md must stand alone: core loop, how each Opus fix note was resolved, 9-point checklist, portal checklist, loop-by-loop self-scores, playtest log, main scene source. Copy the playable build into this job folder as build\lantern-drift\ because the reviewer cannot open C:\hermes. Reviewer (Opus): score game quality, ad fit and upload readiness. 9+ = ready-for-qa.


## Review loop 1 (opus-box scored 1/10). Fix everything in these notes, then rewrite result.md:

I reviewed the job folder and there is nothing to score. The build agent timed out and delivered nothing.

**What's in the folder:**
- **`result.md` is missing.** The brief requires it to stand alone (core loop, fix-note resolutions, 9-point checklist, portal checklist, loop scores, playtest log, main scene source).
- **`build/lantern-drift/` is missing**, so there is no game to open or play.
- **`upload/` is missing**: no game.zip, no covers, no gameplay video or GIF, no store text, no submission-checklist.md.
- **No `progress.md` and no `ads.js`.**
- **`output.txt`** is only a gateway timeout: "Agent inactive for 30 min … starting API call #21 … Your request was not processed."
- **`usage.json`** says `"completed": false, "failed": true`, after 21 API calls. The agent stopped long before the 5 required build loops.
- **`err.log`**: "install out of sync (venv: out of sync with uv.lock)". The tooling environment on the NUC is broken, which may be part of the cause.
- **`status.json`** says `needs-review`. That is wrong: the run failed and should not have been sent to review.

**What I couldn't check:** the C:\hermes and C:\AI\shared paths (the design spec, the Opus fix notes, the portal playbook and GAME-QUALITY-LESSONS.md) aren't readable here. A partial build may exist under C:\hermes on Boss's machine. If so, none of it was copied into this job folder, so I can't give it credit.

**Fix notes:**
1. **Fix the environment first.** Rebuild the desktop-managed install so the venv matches uv.lock, then rerun the job.
2. **Stop the gateway timeout killing long builds.** Raise or turn off `agent.gateway_timeout` for this job (0 means no limit), or split the build into checkpointed sub-jobs: (a) apply fix notes and build the core loop, (b) juice, sound and ads.js, (c) playtest bot and loops, (d) the upload kit.
3. **Save work to the job folder as it goes.** After each loop, copy `progress.md` and the current `build/lantern-drift/` here, so a crash still leaves something to review.
4. **Fix the job runner's state logic.** A run with `failed: true` or no `result.md` should be marked failed and retried, not marked `needs-review`.
5. **On the rerun, check everything the brief asks for:**
   - `result.md` with every section listed above
   - the build folder and `upload/game.zip`
   - covers at 1920x1080, 800x450 and 512x512
   - a 15–30 s gameplay capture from the Playwright bot
   - store text: title, short and long description, controls, tags
   - `submission-checklist.md`, including proof from a run with the SDK stubbed to fail, a run with no SDK, and a stub-SDK run showing the break and rewarded flow with audio muted
   - at least 5 logged loops, with a self-score of 10+ before submitting

Nothing was delivered on the game, the 9-point checklist, ad fit or upload readiness, so every criterion fails.

SCORE: 1/10


## BASELINE TEST COPY NOTE (Retard, Dec 16 2026 - test run on profile hermes-tune)
This is a baseline run on the TEST copy. The brief above is the original, unchanged. Output locations for this test run:
- Your job folder is the TEST job folder under C:\AI\shared\jobs-tune\ (the folder that holds this brief.md). Put result.md, progress.md, build\lantern-drift\ and upload\ there.
- Work only inside your job folder's work\ directory (C:\AI\shared\jobs-tune\jobs-local\<this job>\work).
- Do NOT write, move or delete anything under C:\AI\jobs-local, C:\AI\shared\jobs, C:\hermes\home\jobs, or anywhere else in the live setup. You may READ the earlier attempt-1 partial work under C:\AI\jobs-local\20261216-110230-build-pick-01-lantern-drift__a1 and __a2 (read only), then copy what you need into your test work folder and continue there.
- Slack is OFF in this test profile: do not post to Slack; write progress updates to progress.md instead.
- Do not deploy, do not upload to any portal, no GitHub, no secrets, no Nebius.