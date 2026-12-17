# Pipeline (queues, job folders, gates)

## Queue paths
- Live (NUC): queue files `C:\AI\shared\jobs\queue\*.md`; jobs run in `C:\AI\jobs-local\<key>\`;
  worker inbox `C:\AI\device-router\inbox\`; job state `C:\AI\device-router\state\<key>.json`;
  config `C:\AI\device-router\config.json`; dispatcher `C:\AI\device-router\dispatcher.py` and
  `C:\AI\device-router\worker.py`; status `C:\AI\device-router\dispatcher-state.json`.
- Test (tuning, profile hermes-tune on the NUC): queue `C:\AI\shared\jobs-tune\queue\*.md`;
  jobs `C:\AI\shared\jobs-tune\jobs-local\<key>\`; status
  `C:\AI\shared\jobs-tune\device-router-status.json`; config
  `C:\AI\shared\hermes-tuning\test-dispatcher\config.json`; dispatcher/worker in
  `C:\AI\shared\hermes-tuning\test-dispatcher\`.
- Workers run `hermes -p <profile> -z "<job prompt>" --usage-file <job>\usage.json` in the job
  folder. Live jobs use the profile chosen by the dispatcher (hermes-slave runs queue jobs
  first); test jobs always use `hermes-tune`.

## Job folder layout
- Job root: `brief.md`, `progress.md`, `result.md`, `done.json`; scratch in `work\`; evidence
  in `evidence\`; delivered game artifacts in `build\`, `upload\`, `qa\`.
- `done.json` schema `hermes-done/1`: job_id, kind, status (complete|incomplete|blocked),
  result_md, self_score, loops, loop_scores, ledger_ok, processes_stopped, build_dir,
  upload_zip, qa, commits, open_items.
- `result.md`: what changed, every commit (hash + message), exact verify commands, open
  problems, loop table (Loop | what was tested | score | fixed), then exactly:
  `Self-score: X/10` and `Completed N loops`.

## Gates (in order)
1. Start: read `brief.md`; read `progress.md` if it exists; write `progress.md` v1; contract
   rules first (for tuning jobs `BATCH-B-CONTRACT.md` etc.).
2. Work: progress line after every state change; real verification output, never a stub.
3. Self-check before submit: numbers ledger + fresh full re-read of `result.md`; Playwright
   playtest of the real page/game when the job builds one (5 viewports, ads, failed ads,
   console, FPS, claims vs reality); fix what you find.
4. Self-review: >= 5 loops, honest score out of 10 each loop, fix the weakest point; pass
   needs 9/10 or better (`review.pass_score: 9`, `review.min_loops: 5`, `max_loops: 2`).
5. `done.json` gate: the job is not finished without a valid `done.json` (kind matches the
   brief, commits listed, processes stopped).
6. Stop every process you started before finishing.

## Dispatcher review settings (live + test)
- review: enabled, pass_score 9, min_loops 5, max_loops 2, mode hermes-self.
- Live slack notifications: enabled, target #retard-hermes (C0CQTK01328); test: disabled.
