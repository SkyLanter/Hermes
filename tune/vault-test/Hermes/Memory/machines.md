# Machines (Hermes setup, 3 machines)

## Routing rule (from the system map)
- NUC = the brain: holds Hermes, the device-router (live dispatcher) and the queues. It takes
  jobs first while its RAM is under 80%.
- Overflow when the NUC is at/over 80%: hard jobs (builds, coding, Playwright) go to Scar;
  easy jobs (writing, marketing) go to Acer. Each laptop takes jobs while its RAM is under 85%.
- If one laptop is full or offline, use the other. If all machines are full (or the queue is
  paused), the job waits in the queue. RAM is the only gate; live `max_jobs` is unlimited.
- Never assume a laptop has no gateway or no Hermes: all three run Hermes and the same
  refusal-router plugin (synced). Only the NUC runs the dispatcher/worker.

## Live dispatcher config (`C:\AI\device-router\config.json`)
- enabled, primary `nuc`; devices: nuc (local, ram_gate_pct 80), scar (ssh scar, 85),
  acer (ssh acer, 85); max_jobs null (unlimited) on all three.
- difficulty_map: hard -> [scar, acer], easy -> [acer, scar].
- max_retries 2, offline_requeue_s 90, job_timeout_min 240, max_attempts 2, heartbeat_s 60,
  stall_flag_min 45, stall_kill_min 90.
- review: enabled, pass_score 9, min_loops 5, max_loops 2, mode hermes-self.
- slack: enabled, target #retard-hermes (C0CQTK01328).
- Live machines heartbeat shows in the device-router status; RAM only, no fixed job caps.

## Test dispatcher config (`C:\AI\shared\hermes-tuning\test-dispatcher\config.json`)
- enabled, primary `nuc` only; devices: nuc (local, ram_gate_pct 80, max_jobs 2).
- difficulty_map: hard -> [nuc], easy -> [nuc]; slack disabled.
- Queue status file: `C:\AI\shared\jobs-tune\device-router-status.json`.

## App agents
- Retarded Hermes (on the NUC), Scar, Acer: three app agents, each a Hermes gateway bound to
  its machine.
- `hermes-slave` (profile `hermes-slave`) runs queue jobs first (worker profile).
  Retarded Hermes (default profile) only directs and chats.
- Tuning/test runs use profile `hermes-tune` (own home, own webapp port 9122); never touches
  live queues.

## Webapp / Tailscale
- Webapp host `100.87.220.115` (Tailscale IP of the NUC); ports: default 9120,
  hermes-slave 9121, hermes-tune 9122. The older HARD profile uses 8447.
