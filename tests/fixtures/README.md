# Test fixture provenance

- `hermes_stream_json_review_pass.jsonl`: REAL capture, NUC3, 2026-12-28, from
  `hermes chat -Q -q <probe prompt> --format stream-json -m deepseek-v4.1-flash-1214 --max-turns 1`.
- `claude_stream_json_rate_limit.jsonl`: REAL capture, NUC2, 2026-12-28 5:56 PM PT, claude 2.1.358,
  from `claude -p --model claude-sonnet-5-6 --tools "" --strict-mcp-config --no-session-persistence
  --output-format stream-json --verbose "Reply with exactly: PONG"`. The account was rate limited
  (5-hour limit, resets 9:40 PM PT), so the assistant message reports model "<synthetic>". cwd and
  slash command lists were redacted.
- `claude_output_format_json_sample.json`: SYNTHETIC. Hand-built single-object
  `claude -p --output-format json` shape (type result, result, modelUsage). No real capture on file.
- `claude_output_format_json_aux_model.json`: SYNTHETIC. Same hand-built object plus an auxiliary
  haiku modelUsage entry. No real capture on file.

live Claude verification not done: on NUC2 (2026-12-28 5:56 PM PT) claude 2.1.358 returned a
5-hour rate-limit error (resets 9:40 PM PT), so no live Sonnet review reply could be captured.
The claude parsing paths are covered by the synthetic fixtures and the real rate-limit capture.
