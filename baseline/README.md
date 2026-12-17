# Baseline (Step 2) - test copy hermes-tune, before any tuning

Run Dec 16 2026, 7:30-8:40 PM PT, on the test profile hermes-tune (DeepSeek V4.1 Flash 1214) via the test dispatcher (NUC only, max 1 job at a time).

## Jobs chosen
- Game: `20261216-125508-build-pick-01-lantern-drift-retry` (live, NUC, needs-review). Most recent real full game build ("one long build", 11/10 target, ads + upload kit), ran ~119 min live with 142 calls. Brief reused verbatim; a short test-copy note was appended that only redirects outputs into jobs-tune, forbids writes to the live setup, and says Slack is off.
- Writing/marketing: `20261216-122224-marketing-drafts-flicker-tallowdusk` (live, done, ~5 min). SKIPPED by Boss decision at 8:37 PM PT. It had already started at 8:40 PM PT when the game job ended; it was stopped about a minute later and moved to `C:\AI\shared\jobs-tune\dropped\` with status dropped.

## Game baseline numbers
| Metric | Value |
|---|---|
| Wall time | 69.8 min (7:30:27 - 8:40:17 PM PT), 1 attempt, 0 review loops |
| Model calls | 200 (182 main + 18 auxiliary: 8 compression, 10 vision) |
| Input tokens | 19,243,668 (18,877,697 cached) |
| Output tokens | 243,340 |
| Cost | $0.2579 (cost footer in output.txt; usage.json/session db report 0 = unknown) |
| Model / provider | deepseek-v4.1-flash-1214 / OpenKodo (footer) |
| Self-scores by loop | 6.0, 7.0, 8.0, 8.5, 9.0 |
| First / final self-score | 6.0 / 9.0 |
| Loops | 5 |
| result.md vs status.json | disagree in effect: result.md says complete, self-score 9/10; status.json = needs-review because the self-review gate did not recognise "Honest status: 9/10" |
| Repeat mistakes | Loop 1 found low-contrast HUD and landscape title overlap (lessons R1/R2); fixed in loops 2-5 |
| Playwright/QA at 5 viewports | yes - qa-headless desktop, desktop-xl, tablet, mobile, mobile-sm, all ok, 0 errors |
| Console errors | 0 |
| Ads integration | present (src/ads.js; no-SDK, CrazyGames-fail stub, Poki stub runs passed) |
| Upload kit | present in jobs-local: game.zip, 3 covers, gameplay.mp4/gif, store-text.md, submission-checklist.md, evidence |
| Build/upload copied to shared job folder | NO - only in jobs-tune\jobs-local\...__a1; shared job folder has brief, result, status, usage, output |

Caveat: the brief is a retry brief, so the test run continued from the earlier live attempt-2 build (read-only copy), as the brief instructs. Live run for comparison: ~119 min, 142 calls (117 main + 25 aux), final state needs-review.

Files: `baseline-game-lantern-drift.json` (metrics), `..\tools\metrics.py` (collector).