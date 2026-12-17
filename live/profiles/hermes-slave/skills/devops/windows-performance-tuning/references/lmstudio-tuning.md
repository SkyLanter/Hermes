# LM Studio as the local-LLM server: files, CLI, KV cache, JIT behaviour

Verified on LM Studio 0.4.x on this host (Windows, RTX 3070 Ti Laptop 8 GB, WDDM driver).

## Where the state lives

| Path | What it holds |
|---|---|
| `~/.lmstudio/bin/lms.exe` | the CLI — **not on PATH**, and *not* under `%LOCALAPPDATA%\Programs\lms`; pass it in native forward-slash form (`C:/Users/<user>/.lmstudio/bin/lms.exe`) so the MSYS shell does not mangle the path |
| `~/.lmstudio/settings.json` | UI settings: `defaultContextLength`, `unloadPreviousModelOnSelect`, `modelLoadingGuardrails`, `developer.jitModelTTL` |
| `~/.lmstudio/.internal/http-server-config.json` | **the OpenAI server's defaults**: `port` (1234), `justInTimeModelLoading`, `defaultContextLength` (JIT requests get *this* context, not the UI's) |
| `~/.lmstudio/.internal/backend-preferences-v2.json` | chosen llama.cpp backend (e.g. `llama.cpp-win-x86_64-nvidia-cuda12-avx2` + version) |
| `~/.lmstudio/server-logs/<YYYY-MM>/<date>.N.log` | the authoritative activity log: load lines, `common_fit_params`, per-slot timings, API errors with client ids |
| `~/.lmstudio/config-presets/`, `~/.lmstudio/hub/presets/` | per-model load presets — **empty on a default install**, so nothing on disk carries KV/GPU-layer settings |

The live engine's real config is only visible from its command line:
`Get-CimInstance Win32_Process -Filter "Name='llama-server.exe'"` → `--n-gpu-layers`, `--ctx-size`,
`--cache-type-k/-v`, `--flash-attn`, `--parallel`, `--load-mode mmap+mlock`. The API key is also in that
line — read individual flags, never echo the whole string to chat.

## CLI capabilities (`lms load --help`)

`--context-length`, `--gpu <off|max|0..1>`, `--parallel`, `--ttl`, `--identifier`, `--estimate-only`,
`--engine-config-file <path>`. **There is no KV-cache-quantisation flag**, and `--estimate-only` is rejected
in config-file mode ("Resource estimation is unavailable in config-file mode"), so the config-file schema
cannot be validated without a real load. Do not blind-test it on the only model on the box.

`lms ps` / `lms status` show identifier, context, parallel, status and load config per instance.

## KV cache quantisation (the real VRAM lever)

The Python SDK is the only scriptable interface that exposes it:

```
python -m pip install --user lmstudio          # 1.5.x, no console script needed
```

```python
import lmstudio as lms
c = lms.get_default_client()
c.llm.unload("model-key")
h = c.llm.load_new_instance("model-key", ttl=3600, config=dict(
    context_length=65536, flash_attention=True, offload_kv_cache_to_gpu=True,
    llama_k_cache_quantization_type="q8_0",   # f32 f16 q8_0 q4_0 q4_1 iq4_nl q5_0 q5_1 | False
    llama_v_cache_quantization_type="q8_0",   # needs flash attention on
))
```

Other fields: `gpu`, `gpu_strict_vram_cap`, `eval_batch_size`, `keep_model_in_memory`, `try_mmap`, `rope_*`.
There is no `parallel` field — slot count is a load-time argument LM Studio chooses.

**Value cache quantisation requires flash attention** — enabling V-cache quant with FA off silently degrades or fails.

Typical shape of the win on an 8 GB card with a 9B Q4_K_M at 64K: f16 KV → 7.8–8.0 GB used and auto-fit
pinning ~29 of 36 layers on GPU (rest on CPU, ~5 GB RAM with `mmap+mlock`); q8_0 KV → 7.25–7.34 GB used at the
*same* context, i.e. ~550 MB of headroom that lets auto-fit move more layers up.

## Why a custom load does not stick

With `justInTimeModelLoading: true` and `unloadPreviousModelOnLoad: true`, any other client hitting
`/v1/chat/completions` triggers a fresh JIT load that **evicts the custom instance within seconds** — the
SDK handle then errors `LMStudioError: Model unloaded by user or API request`. A JIT load whose pinned layer
count no longer fits logs `common_fit_params: failed to fit params to free device memory: n_gpu_layers already
set by user to N, abort` and leaves the model unloaded, so the next caller fails too.

Consequences to design around:

- Never reload this server while another agent is probing it; the swap costs *their* requests, and you must
  disclose the failed ones in the report.
- A per-load override is a measurement tool, not a fix. The durable options are: (a) the per-model load config in
  the app UI (My Models → model → K/V Cache Quantisation, GPU offload Max, context) which JIT loads inherit, or
  (b) point the Hermes provider's `base_url` at a llama-server you start yourself with
  `--cache-type-k q8_0 --cache-type-v q8_0 --n-gpu-layers 99 --ctx-size 65536 --flash-attn --parallel 1`.
- Leave the server in the configuration you found it in. Reproduce it with
  `lms load <key> -c 65536 --parallel 1 -y` (silent, ~10–45 s; suppress the progress spinner by redirecting stdout).

## Restoring the server after a debloat unload

Symptom on the Hermes side: `HTTP 400: No models loaded` from `http://localhost:1234/v1`. The server process is
up; nothing is resident, or a JIT load was starved of VRAM.

1. `lms ps` first — a `STATUS` row of `IDLE` means an instance *is* loaded and answering; only an empty table
   means nothing is resident.
2. Reload pinned and long-lived: `lms load <key> -c 65536 --gpu max --parallel 1 -y`. Omit `--ttl` entirely —
   an empty TTL column is "never auto-unload", which is what a model Boss chats with needs.
3. **Re-run `lms ps` immediately after loading.** Loading a key that is already resident does not replace it,
   it spawns `<key>:2` at a second full copy of the weights (two 6.5 GB instances on an 8 GB card), and the
   API then resolves to whichever identifier the client asks for. Unload the extra with
   `lms unload "<key>:2"` and confirm a single row remains.
4. `/v1/models` proves nothing about load state: with `justInTimeModelLoading: true` it lists every *downloaded*
   model. Trust `lms ps` plus one real completion.
5. **Test with a generous `max_tokens` (≥2000), not 8.** A thinking model spends ~1200 reasoning tokens on
   "say OK"; at `max_tokens` 8/200/600 the reply comes back with `content: ""` and
   `finish_reason: "length"`, which reads like a broken model. Check `reasoning_content` and the usage block
   before concluding anything. Also tell the user the same limit — a Desktop client capped low will show empty
   messages.
6. **Flash attention has no CLI flag** in this build, so verify it from the engine log rather than guessing:
   `grep -i "flash" ~/.lmstudio/server-logs/<YYYY-MM>/<newest>.log`. `resolve_fused_ops: Flash Attention over
   K/V rows not supported, set to disabled` appears only on **partial** offloads (n_gpu_layers 28/29); a
   `--gpu max` load (log shows `n_gpu_layers already set by user to 999999`) with no such line is FA-enabled.
   Do not disable FA to satisfy a warning that came from a previous load.

## Reading throughput honestly

- The log's `slot print_timing: n_gen = N, tg = X t/s, tg_3s = Y` is authoritative for generation speed; the SDK
  gives the same via `res.stats.tokens_per_second`.
- Throughput measured while another client is processing a long prompt is contention, not the model's speed — a
  9B at 64K/29 layers reads ~14 t/s under a concurrent 28K-token prompt and ~30 t/s alone. Quote both, or say
  which condition each number came from.
