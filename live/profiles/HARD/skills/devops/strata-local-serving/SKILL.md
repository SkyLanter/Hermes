---
name: strata-local-serving
description: "Serve big GGUFs with Strata on this Windows host."
version: 1.0.0
author: Hermes Agent
license: MIT
metadata:
  hermes:
    tags: [strata, gguf, local-llm, vram, inference, windows, benchmark]
---

# Strata local serving (GGUF + .strata tiers, Windows)

## When to Use

Installing, importing or adopting a model into Strata; A/B-testing or benchmarking engine settings; diagnosing an
engine that refuses a file, dies after "ready", or reports a crash; or handing a Strata model to Hermes as an
OpenAI-compatible alias. Load `windows-performance-tuning` with it — same box, same VRAM/RAM accounting.

## Where everything lives

- Terminal install: `%LOCALAPPDATA%\Strata\terminal\<ver>`. Run it as `python\python.exe strata.py <cmd>`
  (bundled 3.12; nothing is on PATH). `setup.py` beside it is the installer/importer — there is **no**
  `strata setup` subcommand, and `strata launch` is the interactive screens CLI.
- Run configs and start scripts are written **into the terminal dir**: `strata-<tag>.json`, `run-<tag>.bat`.
  `%APPDATA%\Strata\settings.json` holds only the data dir, so do not look for configs there.
- Engine: `%LOCALAPPDATA%\Strata\components\shapes\<shape>\engine\<ver>\strata.exe`; `strata.exe --help` is the
  authoritative flag list.
- Prepared artifacts go to `<data_dir>\models\<family>\prepared\<SIZE>\` (trunk view + expert profile) and
  `<data_dir>\packs\<tag>\` — never into the model folder. Budget ~20 GB for an IQ4_XS-class quant.

## Import a renamed or fine-tuned GGUF

1. Download the shards under their **published names**; never rename them to satisfy a tool.
2. Check them by content first: `python\python.exe strata.py scan <folder>` must report `found shard1`,
   `found shard2` and `can start`. It matches by size/pin, not by name, so a renamed copy is accepted here.
3. Import through the role map and keep a label:

   ```
   python\python.exe setup.py --family <family> --model <SIZE> \
     --gguf-dir "<folder>" \
     --gguf-file "shard1=<abs path to shard 1>" --gguf-file "shard2=<abs path to shard 2>" \
     --custom-label "<label>" --context 65536 --kv int8 --vision no --loop off \
     --port 8080 --no-browser --no-start --yes
   ```

   `--gguf-dir <folder>` alone is refused for a renamed build (`<published name> is missing`); pointing
   `--gguf-dir` at the shard-1 **file** also works. `--custom-label` requires `--family` and `--model`.
4. A sha that differs from the pinned one is only a warning for own files, and only when the GGUF is whole
   ("Strata uses it as it is; check a few answers"). A short file is refused and left on disk, never deleted.
5. Read back what it wrote before serving: `drafting` plus the `args` (`--kv`, `--max-context`, `--spec`,
   `--conversation-cache-mib`). Re-running setup carries unknown args over and saves a `.bak`.

## Serving discipline (this is where the time goes)

- **One engine, proven empty first.** `nvidia-smi --query-gpu=memory.used`, `netstat -ano | grep :<port>`, and
  kill leftovers by name (`strata.exe`, `*strata.py serve*`) before every start. Two engines on a 16 GB box each
  reserve their full arena, the second falls back to mmap-experts, the GPU cache collapses to ~100 experts, and
  both processes thrash and crash.
- **A dead wrapper is not a dead engine.** `python strata.py serve … | tee log` leaves the engine running when the
  tracked process exits, so retrying silently starts a second engine. Stop by process name; start once per change.
- **"ready" is not proof.** The server can print its ready line (and write the ready file) while the engine is
  still filling its cache, and a start can read ready and die seconds later. Verify with VRAM actually held plus
  one real chat completion.
- `strata runtime start` wants a **saved profile name**, not a run-config path; for a config path use `serve`.
  `serve --ready-file` requires an absolute Windows path.

## Knobs that actually matter

| Flag | Effect |
|---|---|
| `--max-context`, `--kv` | window and KV format; int8 is the default from 8K up |
| `--expert-cache auto` | sizes the GPU expert cache from free VRAM; the "N experts, X GiB" start line is the decode-speed driver |
| `--vram-reserve-mib` | setup writes 512; the engine raises the effective display reserve to 640 and says so |
| `--mtp` + `--spec K` | MTP draft layer; needs ~700 MiB free VRAM and competes with the expert cache |
| `--conversation-cache-mib N` | RAM budget for parked conversations; **0 = off** |
| `--ple-io ram\|mmap\|direct` | where the n-gram (PLE) table is read; `ram` costs the table's size in RAM |
| `--prefill N` | prompt chunk; `auto:32768` measured faster on unified-memory parts |

`strata drafting plan --config <cfg> --mode mtp|dflash2` prices the drafter (download + VRAM); `strata drafting
fetch` installs it. The GGUF drafter is built from the **base** model repo, so an abliterated or fine-tuned build
borrows the base model's draft layer — acceptance drops, and answers must be spot-checked.

## Measure three numbers, not one

1. **Cold**: fresh conversation, fixed prompt (~1.3K tokens), identical `max_tokens` for every arm — read
   `timings.prompt_per_second` and `timings.predicted_per_second` from `/v1/chat/completions`.
2. **Same-conversation continuation**: shows the prefix-cache benefit (several times faster). Never present it
   as "the" speed.
3. **Steady multi-turn**: 3–4 turns in one conversation, each answered from the growing history.

`scripts/probe_chat.py <label>` runs (1)/(2); repeat it three times and quote the median, the best and the worst,
saying which condition each number came from.

## Stability: crashes that are config, not hardware

- A crash landing right after `conversation cache: the reply this request replaces is not parked` (server side:
  `local file operation failed (OSError)`) is the parking path under zero RAM headroom. `--conversation-cache-mib 0`
  fixes it, at the cost of re-reading the prompt every turn. Rule out the drive first: `Get-PhysicalDisk`
  `HealthStatus`, and no disk/NTFS events in the System log.
- A stale `qwen4_mtp` path in the run config makes serve pass `--mtp` **even with `drafting: off`** — the expert
  cache shrinks and the engine dies in warm-up. Delete `qwen4_mtp`, `qwen4_mtp_mode`, `qwen4_mtp_spec` for a true off.
- On an 8 GB card drafting rarely pays: the drafter's VRAM comes out of the expert cache, and lost cache hits cost
  more than the accepted drafts save. Measure before keeping it.

## Fit rule first, before downloading tens of GB

Ask the family module instead of guessing:

```python
# from the terminal dir, with the bundled python
import sys; sys.path.insert(0, '.')
from strata_control import qwen4_fit as f
print(f.gguf_plan(8.0, 16.0, ctx=65536, mtp=False, kv='int8', build='UD-IQ4_XS'))  # (vram GiB, ram GiB, mode)
```

`mode == 'drive'` means the model streams from NVMe. State that in the report **before** the numbers, so a
single-digit decode is read as the hardware ceiling rather than a tuning failure.

## Verified on this host (G533ZW, 8 GB VRAM / 16 GB RAM, NVMe)

Qwen4-35B-A3B `UD-IQ4_XS` (32.0 GB of files), 64K, int8 KV, drafting off, conversation cache off:

- Strata's own fit: **21.4 GiB VRAM + 30.1 GiB RAM**, mode `drive` (`vram_min` 20).
- **prefill 153–163 tok/s** cold; **decode 3.5–5.0 tok/s** cold, **11–13 tok/s** steady multi-turn,
  17.6–24.2 tok/s on a cached continuation. Expert cache 1574 experts / 2.50 GiB / 74–83 % hit.
- DFlash2: 94–144 prefill, 6.7–8.6 decode, expert-cache hit **0 %**, hundreds of GB read from the GGUF, engine crashed.
- MTP `--spec 2`: engine dies in its own warm-up (~717 MiB free VRAM needed against a 640 reserve).
- Ceiling, not a bug: a 32 GB MoE wants a 20 GB+ card; on 8 GB the numbers above are what it does.

## Support files

- `references/huggingface-bulk-download.md` — pulling 30 GB+ shards fast and safely, and the open-for-write lock
  that makes the engine report `cannot open <file>`.
- `scripts/probe_chat.py` — one fixed-prompt prefill/decode probe against any OpenAI-compatible local server.
