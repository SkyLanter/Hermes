# Verifying which Claude model and effort a run actually used

Aliases are commands, not model identities: `opus` / `sonnet` / `haiku` re-point whenever the CLI ships a
new generation, so a model ID quoted from an old note is wrong the moment the subscription upgrades.

## Live probe (authoritative, costs one tiny request)

```bash
claude -p 'Reply with exactly: ok' --model opus --effort medium --permission-mode plan --output-format json \
  | python -c "import sys,json; d=json.load(sys.stdin); print('MODEL', d.get('modelUsage')); print('USAGE', d['usage'])"
```

What to read:

- `modelUsage` keys — the real model IDs billed for the run.
- each key's `canonicalModel` — authoritative ID when the key is an alias variant.
- `provider` (`firstParty` for the Claude subscription) and `costUSD` (list-basis estimate).
- `usage.service_tier` and `usage.speed` — `standard` means no priority/burst spend.
- `usage.fallback_credit: null` — no fallback model served the request; a non-null credit means it did.

## Historical runs (what a past review actually did)

Every run appends to `~/.claude/projects/<mangled-cwd>/<session-id>.jsonl`; assistant lines carry
`message.model`, `message.usage.service_tier`, and a top-level `effort`. Filter by a marker unique to the
prompt so unrelated sessions and housekeeping turns drop out:

```bash
cd "$HOME/.claude/projects" && python -c "
import json,glob,collections
c=collections.Counter()
for f in glob.glob('*/*.jsonl'):
    try: txt=open(f,encoding='utf-8',errors='replace').read()
    except OSError: continue
    kind='scan' if 'READ-ONLY scan' in txt else ('review' if 'Review this pull request' in txt else None)
    if not kind: continue
    for line in txt.splitlines():
        try: d=json.loads(line)
        except ValueError: continue
        m=d.get('message') or {}; u=m.get('usage') or {}
        if m.get('model') or u: c[(kind,m.get('model'),u.get('service_tier'),d.get('effort'))]+=1
for k,v in c.items(): print(k,v)"
```

Project dir names mangle the cwd (`C--shop-wt-519`), so runs made from a worktree live under that worktree's
directory — glob all `*/*.jsonl` instead of guessing the repo dir.

## Pitfalls

- The cheap model dominates the raw counts (titles, compaction, summaries). A Haiku line is never proof of a
  Haiku review; check the model on the turn whose content holds the verdict.
- `--output-format text` runs record the same metadata, so verifying past reviews needs no new request — do the
  live probe only when the question is about the alias today.
- `--effort` accepts `low|medium|high|xhigh|max`; report the level recorded per turn rather than the flag you
  believe you passed, since a resumed or continued session can carry a different one.
