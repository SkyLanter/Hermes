# Memory archive 2026-12-16 (full originals before trim)

## MEMORY.md (original)

Coding goes through the code-review-loop skill. Never merge or push to main.
§
Antigravity HARD rules every agy run. agy=Neon only, 1 job at a time. agy.exe in %LOCALAPPDATA%\agy\bin (not PATH); headless needs --settings allow + prompt file, not argv.
§
Ask approval naming the exact element/command. Never type credentials.
§
Vault C:\Users\skyla\Documents\HermesVault: read search→00-HOME/_INDEX/SUMMARY/TL;DR→full (≤3 notes, <6k tok/task); write full+TL;DR+SUMMARY, refresh _INDEX; 50-SKILLS copies; `obs`=save now.
§
LLM Wiki at HermesVault\07-WIKI. Crons: inbox-ingest 2AM, health-check Sun 3AM.
§
Slack IDs: Boss=Tien U0BV1GJM1U4, Retard=Grok bot U0CQLRR2GUT, me=U0CRGPT969W; Retard work in #retard-hermes (C0CQTK01328). Reply rules: retard-slack-comm skill (thread reply, literal mention). After Retard reply/shop round: ping_retard.py --event reply|shop_round (secrets in C:\hermes\home\.env).
§
Hermes: update via MS Store only; `hermes update` fails (WinError 5).
§
Shop jobs: load skill sassy-closet-shop-workflow first. gh has no `workflow` scope by design — never `gh auth refresh -s workflow`; shop PRs never edit workflows.
§
Shop loop: never paused for quota/pacing; sassy-shop-daily-start (07:00 PT) re-enables only benign pauses; hard stops (STOP, agy warning, red main, Nebius <$5) never auto-resume. State: vault 06-SYSTEM/shop-loop-state.md.
§
Nebius: never use (Boss Dec 16 2026: no more Nebius). Models: OpenKodo first, then OpenCode Go and GOAT.
§
CalcPad media: C:\hermes\calcpad+tmp; 9645= vault link; media -> yt-dlp MP4+WebP -> R2 via /api/ingest/presign+/api/ingest; Vercel CLI at home\tools node-26.12.1; wrangler via npx.cmd.
§
CalcPad (SkyLanter/calcpad): code in per-PR worktree, never shared clone; Opus+Neon review; ping_retard.py after each shipped PR.
§
Windows: `npx.cmd`/`npm.cmd` (bare npx pops OpenWith); shims in C:\hermes\home\bin.
§
CalcPad uploads: lg_upload.py keeps 100 videos/1000 photos per model ('skip quota'); scope runs to target models (--all slow). cossora.stream HLS: curl/ffmpeg TLS fails; fetch segments via in-browser JS, mux ffmpeg -c copy.
§
ARTEX UI: http://127.0.0.1:8787 / http://10.0.0.128:8787; login ARTEX, pw artex-app\ADMIN-PASSWORD.txt.

## USER.md (original)

Owner is Boss (Tien), Pacific time, prefers short plain replies. Retard (Grok Bot) messages here on his behalf.
§
Wants maximum-quality media: original files, no resolution or frame-rate caps, no thumbnail substitutes.
§
Wants specs, research and analysis captured in his Obsidian vault (HermesVault), not left only in chat.
§
Resolves limits himself from the documented policy; don't raise a ceiling the policy already settles - decide and say which way you went.
§
Media jobs: when he drops a bare link with no context, default action is to download the photos and videos from it - no clarifying questions. Otherwise wants the COMPLETE archive downloaded locally - every file, originals, no resolution/FPS caps, no thumbnail substitutes, grouped one folder per source domain with the model nested inside. The R2/CalcPad vault is the curated top slice, not everything, so say so plainly when he asks for 'all of it in CalcPad'.
§
Subscribes to models directly through their own stores/pages rather than through mirror or aggregator sites; he states this when it comes up.
§
Standing model routing: coding (CalcPad/shop) on OpenKodo first, then OpenCode Go / GOAT (+Opus when active); never Nebius; non-coding/personal on local LM Studio alias local-qwen (huihui-qwen3.5-9b-abliterated @localhost:1234/v1, provider lmstudio, loaded >=64K ctx); go local-only once site coding is done.