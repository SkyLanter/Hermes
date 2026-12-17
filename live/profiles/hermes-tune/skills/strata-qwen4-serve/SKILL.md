---
name: strata-qwen4-serve
description: Use when serving or benchmarking Strata Qwen4.
---

# Serving / benchmarking Strata Qwen4 (q4_lite engine) on this host

## Launch (`%LOCALAPPDATA%\Strata\terminal\0.1.78`)

- **Primary recipe — Config A+:** `run-cfgAp.bat` (profile `strata-cfgAp-h2.json`).
  Sets `STRATA_RAM_KEEP_GIB=0` + `STRATA_RESIDENT_HEADROOM_GIB=2`; the profile carries
  `--ple-io direct --max-context 16384 --vram-reserve-mib 640 --expert-cache 2000 --kv int8
  --spec 2 --pool-cores 2,4,6,8,10 --conversation-cache-mib 0`.
  Validated 2026-12-11 Round 4, interleaved same-session: **+15.7 % warm multi-turn decode vs Config A**
  (24.3 vs 21.0 tok/s), TTFT 1.88–1.92 s vs 2.11–2.22 s, expert-cache hits not worse, zero crashes/OOMs.
- **Safe multitasking fallback — Config A:** `run-round2-configA.bat` (profile
  `strata-sc117-round2-configA.json`, `STRATA_RESIDENT_HEADROOM_GIB=3`). Same args, smaller resident RAM
  copy (~3 GiB vs ~3.2 GiB): slower (~21 tok/s warm in Round 4 conditions) but leaves ~2.2 GB RAM free
  and ~700 MB less pagefile — use it when other apps must stay open.
- Start with the wrappers, never `serve/server.py` directly.
- `run-round2-configA.bat` passes `--ready-file ready-configA.json`; delete that file before launching or
  the start fails with `--ready-file already exists`. `run-cfgAp.bat` has no `--ready-file`, so re-runs are safe.
- **The launch regenerates engine args.** Hand edits to `"args"` are ignored; persistent overrides go in
  `"user_args"` as a flat list (`["--expert-cache","2000", "--max-context","16384", ...]`).
  Confirm with `strata.py serve --profile <cfg> --plan --json` and check `engine_argv`.
- After start, assert the flags on the `engine started:` line of the model log — anything else means you
  are measuring a different config than you think.

## Hygiene — hard rules

1. **Never run LM Studio and Strata at the same time.** They fight for the 8 GB card; the engine then
   sizes its expert cache against a phantom GPU/RAM and collapses to ~100 slots / ~15 % hits.
2. Before every Strata launch: `lms unload --all`, then **kill `LM Studio.exe` and `llama-server.exe`**.
   Unloading models is not enough — the LM Studio GUI JIT-respawns `llama-server.exe` (~6 GB RSS,
   ~7 GB VRAM) on the next `:1234` request.
3. Kill `strata.exe` **and** the `strata.py serve` python wrapper (both hold the port), then poll until
   nothing listens on 8080.
4. Poll `nvidia-smi --query-gpu=memory.used` down to **<700 MiB**. A dying engine keeps its VRAM for a
   while; starting early makes `--expert-cache auto` size against a phantom 0.3 GiB.
5. Require free physical RAM ≥ 5 GiB (not just VRAM).
6. Never touch `:1234` mid-run — its backend JIT-loads on any request and holds ~7 GB.

## Tuning facts (8 GB RTX 3070 Ti laptop, 16 GB RAM)

- **Config A+ = Config A + `STRATA_RESIDENT_HEADROOM_GIB=2`** (headroom 3 → 2). The smaller headroom lets
  the resident RAM complement grow 2.1 → 3.1–3.2 GiB of hot experts. Only lever that gained in Rounds 3 *and* 4.
- **The 2941 MB pagefile "ceiling" is a false red flag.** Config A+ sits at 3700–3750 MB pagefile with
  ~1.6 GB free RAM and decode-phase `\Memory\Page Reads/sec` ≈ **1.98/s** (single 732/s spike, never
  sustained >1000). That is static commit, not thrashing. Judge by page-read rate + free RAM, not pagefile MB.
- **Rejected:** `--expert-cache 2400` (VRAM clamps to 2042, slower, one repeat crashed; 2500 never tried).
  `STRATA_ROUTE_TAIL_SKIP=7` (Config B) is lossy and scored 3 pts *below* Config A on Round 3 intelligence
  — do not use it for real work. `--expert-cache 2000` stays.
- **Drafting OFF does not exist on the SC117 IQ4_XS native pack.** The engine refuses to start without
  `--spec T` (`needs --native SHARD1, --spec T (T >= 2)`), and no MTP sidecar is installed, so
  `drafting: off` and `drafting: mtp` emit an identical argv (no `--mtp` either way). Do not spend an arm
  on "off vs spec 2"; A/B the `--spec` value instead — 2 beats 3 and 4.
- **`--prefill-head-alias` is unusable here**: it needs `--short-read 0`, `--expert-cache auto` *and* an
  MTP/dflash2 drafter with `--mtp-draft-vocab`. Skip it unless a drafter is downloaded.
- Order of levers that actually moved decode (all lossless except the last):
  `STRATA_RAM_KEEP_GIB=0 STRATA_RESIDENT_HEADROOM_GIB=3` (17 → 21 tok/s), a learned `expert_profile_save`
  profile (21 → 30), `--pool-cores 2,4,6,8,10` on the 6 P-cores (26 → 37-40), then Round 4's `headroom=2`
  on top (+15.7 %). Lossy `STRATA_ROUTE_TAIL_SKIP=7` (+~8 %) is not worth the lost points.
- The learned profile is written on a graceful QUIT or every `expert_profile_save_every` minutes
  (set 1 so a killed run still saves); next start auto-swaps `--expert-profile` for it when the shape matches.
- `--ple-io direct` is the engine default; the log line `PLE direct read probe: … (fine)` proves it.
- `--expert-cache 2000` is the sweet spot; `auto` lands on the same ceiling (~2042) and above that is capped.
  1000 slots starves the cache (14 % hits). `--max-context 16384` (not 65536) frees VRAM for cache slots.
- MTP `--spec 2` beats drafting OFF by ~40 %; DFlash2 is refused for Qwen4.
- Experts still stream from NVMe (`experts via mmap`) because the arena wants 21.25 GiB. That is the ceiling
  — more slots/context will not fix it; more RAM will. Boss's manual items (fixed 65,536 MB pagefile via
  `set_pagefile.ps1`, NVIDIA CUDA Sysmem Fallback = *Prefer No Sysmem Fallback*) attack the same ceiling.

## What the model is worth (Round 3/4 task sets)

- Round 3 suite (34 tasks, 100 pts): Strata A 35B **97/100** think-OFF, **100/100** think-ON;
  LM Studio 9B 84/100 OFF, 42/100 ON (58.8 % truncated — it reasons and never emits the answer).
  Speed: 35B ~20 tok/s vs 9B ~62 tok/s, but the 35B finishes the suite in comparable wall time.
- Round 4 hard suite (20 tasks, 100 pts): 9B OFF **0/100**, Strata A+ OFF **35/100**, Strata A+ ON **30/40**
  on a matched 8-task subset (≈75/100 scaled). Thinking is worth ~+50 points here; the 35B is a tier above
  the 9B, not 13 points above it.
- **The 9B's think-ON failure is "thinking never closes", not greedy looping.** With Qwen's recommended
  thinking sampling (`temp 0.6 / top_p 0.95 / top_k 20 / presence_penalty 1.5 / max_tokens 6144`) the 9B
  scored 6/19 on six Round-3 tasks that had truncated at temp 0 — 2/6 full marks. Every failure burned the
  whole 6144-token budget *inside* the thinking block and emitted **zero content words**. Do not re-litigate
  "the 9B would be fine if we sampled non-greedily": it would not. Re-run only to measure a new drafter or
  a new context budget (`cache\scratch\round4\probe9b_on.py`, cap 8 min).

## Measuring

- Read the server's own `timings` from `/v1/chat/completions`; also parse the model log for
  `decode expert cache hit rate`, `expert cache N slots`, `prompt N tokens = … tok/s`.
- Use ≥2 rounds + a warm-up; a 192-token generation measures much slower than 20 tokens (MTP windows and
  cache warm-up), so compare like with like.
- Quote cold and warm decode separately (cold first request ~20–23 tok/s, warm multi-turn 24–40 tok/s).
- Record `nvidia-smi` used/free at steady state; below ~1024 MiB free Windows starts spilling.
- Absolute numbers drift with machine state (page-cache age, thermals): Round 2 measured 40.1 tok/s for
  Config A; Rounds 3–4 measured 21–32 on the same config. Only same-session interleaved comparisons count.

## Restoring the normal Hermes baseline afterwards

- Strata is a benchmarking alias only. Day-to-day Hermes runs on **LM Studio `:1234`**:
  `lms server start`, then
  `lms load huihui-qwen3.5-9b-abliterated --context-length 65536 --gpu max --parallel 1 --yes`
  (~12–15 s, 6.1 GiB). **Pass `--parallel 1` explicitly**: the default is 4, which multiplies the KV cache
  and pins 8006/8192 MiB of the card; parallel 1 at the same 65536 ctx settles at ~7926 MiB. Confirm with
  `lms ps` (shows CONTEXT and PARALLEL) and `lms unload <identifier>` before reloading with different flags.
  Non-thinking smoke test: send `reasoning_effort:"none"` (the only switch LM Studio honours;
  `chat_template_kwargs.enable_thinking` is silently ignored there).
- Stop Strata completely (port 8080 free, GPU back to 0 MiB) before starting LM Studio, and leave
  `config.yaml` `model:` on `provider: lmstudio` unless a Strata run is actively in progress.

## Reference

Full measured sweeps and host details: Obsidian `03-NOTES/strata-qwen4-16gb-tuning-2026-12-11.md`.
