# Vercel: link a project and push env vars non-interactively

Everything below is run from `C:\hermes\calcpad\repo`, calling the real entry point
(`node C:/hermes/home/tools/node-<ver>-win32-x64/node_modules/vercel/dist/vc.js <cmd>`),
never the bash `vercel` shim. Every command needs `--scope sassy-closet` (the team
`team_onUAkLXHcDgFpcRyYKrnLejt`); without it the CLI acts on the personal account and
reports "no project" for a team project.

## Link

```
vc.js link --yes --project calcpad --scope sassy-closet
→ ✓ Linked  sassy-closet/calcpad
```

`link` also writes `.vercel/` and creates `.env.local` with a `VERCEL_OIDC_TOKEN`, adding
`.vercel` and `.env*` to `.gitignore`. That is a **local .gitignore modification** — leave
it uncommitted and say so in the report; never commit `.env.local`.

Project identity check: `cat .vercel/project.json` → `projectId`, `orgId`, `projectName`.

## List keys without values

```
vc.js env ls --environment production --scope sassy-closet        # human table
vc.js env ls --scope sassy-closet --json \
  | python -c "import sys,json;d=json.load(sys.stdin);rows=d.get('envs') or d;\
print('\n'.join(f\"{r['key']}\t{r['type']}\t{r['target']}\" for r in rows))"
```

The JSON `type` field is the authority for Secret vs Config: `sensitive` = Secret,
`encrypted` = Config (readable in the dashboard and via `env pull`). The human table's
"Config"/"Secret" column agrees but is easier to misread once rows stack up.

## Push values from a dotenv file

Value goes in on **stdin**, no trailing newline:

```bash
for env in production preview development; do
  for key in R2_ACCOUNT_ID R2_ACCESS_KEY_ID R2_SECRET_ACCESS_KEY; do
    val=$(grep -m1 "^$key=" /c/hermes/calcpad/.env.r2 | cut -d= -f2- | tr -d '\r')
    printf '%s' "$val" | node "$VC" env add "$key" \
      --environment "$env" --sensitive --scope sassy-closet
done; done
```

Rules that matter:

- Pass the environment as `--environment`; the positional form prints a deprecation
  warning. Repeatable or comma-separated: `--environment production,preview`.
- **Always pass `--sensitive` or `--type secret` explicitly.** Without it the CLI is
  supposed to default to Secret, but in a non-TTY loop some rows land as **Config** —
  i.e. plaintext-readable credentials. Never assume the default; re-check the type from
  `env ls --json` afterwards.
- Fix a wrongly-typed row by re-adding the same key with `--sensitive --force`; `--force`
  overwrites in place (no duplicate row).
- `tr -d '\r'` on the value — `.env.r2` is CRLF and a stray `\r` corrupts the key silently.
- `printf '%s'` not `echo` — a trailing newline becomes part of the stored value.
- Non-secret configuration (`R2_BUCKET_NAME`) is better stored as `--type config` so it
  stays pullable for local dev; credentials stay Secret.

## Verify the push without printing a secret

A Config-typed variable can be pulled and compared byte-for-byte; do that **before**
converting it to a Secret, and delete the pull afterwards:

```
vc.js env pull C:/Users/skyla/AppData/Local/Temp/pull.txt --environment development --yes --scope sassy-closet
```

Then, in Python, parse both files, print `present_in_vercel`, `match`, and the two lengths
per key — never the value — and `os.remove()` the pull. Matching lengths and `match=True`
on all four keys is the proof the stdin piping was right; production/preview used the same
code path.

## Report shape

`vercel whoami` username, the linked `team/project`, and `env ls` **key names + type +
environments only**. No values, and no "value length" for the Vercel side unless asked.
