# Lazy-loaded skills for Hermes (OMH 7.0.0 steal)

Status: staged in repo branch `todo/omh-big-steals` (PR #3). Not live. Nothing in this branch
changes a running machine.

Owner piece: lazy-loaded skills (one of the three PR #3 steals). Source work: blocked design job
W-20261226-010938-db5544 (staging piece o-b55a4e4fabce-p1s2 on NUC3, close-out p1s3 on NUC3,
review o-b55a4e4fabce-p2s6 on NUC2), then this job on NUC2 which fixed the four review points
and added the code here.

## 1. The steal

OMH 7.0.0 lists only 2 of its 154 skills in Hermes' `<available_skills>` prompt index and hides
the rest by writing `metadata.hermes.fallback_for_tools: [skill_view]` into every other SKILL.md.
Hermes hides an index row when the named fallback tool is present (`_skill_should_show` in
agent/prompt_builder.py), and the index only renders for a session that has skill_view, so hidden
rows never show. Loading is not affected: skill_view ignores the gate and skills_list reads
folders. Net effect: 150+ index rows become 2, about 6.7k fewer prompt tokens on every request,
zero loss of skill access.

## 2. What changes (new files only, no existing SKILL.md edited by the tool's diff)

- `scripts/lazy_skills.py`: the tool (stdlib only). Commands:
  - `apply --root DIR [--root DIR] --manifest FILE [--dry-run]`: adds
    `fallback_for_tools: [skill_view]` under `metadata.hermes` for every non-visible skill.
    Handles the three live frontmatter shapes (no metadata block, metadata without hermes,
    metadata with hermes), mixed CRLF/LF, keeps BOM, is idempotent. Refuses and reports inline
    `metadata: {...}` and inline `hermes: {...}` instead of inserting a second key, and reports
    missing frontmatter. Saves sha256 before and after plus a byte backup per edited file.
    Requires `--manifest` unless `--dry-run`; exit 2 without it.
  - `rollback --manifest FILE [--dry-run]`: the manifest records the roots it was applied to.
    Restores only SKILL.md entries under those roots whose sha still equals sha_after, then
    verifies sha_before; refuses entries with no recorded roots, entries outside the roots,
    any basename other than SKILL.md, and SOUL.md or orchestrator_brain.py; reports conflicts
    instead of forcing.
  - `catalog --root DIR --router DIR`: rebuilds `skill-router/references/catalog-index.md` from
    disk (full descriptions, deterministic, excludes skill-router).
  - `check --root DIR [--catalog FILE]`: exit 1 on a non-visible skill missing the gate, a
    visible skill carrying the gate, missing frontmatter, duplicate names, or a stale catalog.
  - Usage errors (missing --root, missing --router, missing --manifest on apply, root not a
    directory) exit 2 with a JSON error.
- `skills/skill-router/SKILL.md`: the one new visible entry. Tells the model to read
  `references/catalog-index.md` or call skills_list, then load by exact bare leaf name.
- `tests/test_lazy_skills.py`: 25 stdlib unittest cases run against temp trees, plus a real-tree
  end-to-end test that runs only when a live skills tree exists on the host and always on a
  temp copy.

Visible allowlist (stay in the index): `skill-router`, `skill-index-hygiene`.

Language note (Rust rule): the tool is Python stdlib. The repo's host-side tooling it pairs
with (orchestrator, plugins) is Python, Hermes loads it from a Python runtime on every host,
and the machines that run it have no Rust toolchain at run time; a binary would need a build
and a per-OS artifact step for no gain in a text-rewrite tool. No third-party packages.

## 3. Measured on NUC2 this job (live tree read only)

From `work/qa/live_tree_qa.json` in the job folder, live tree C:/hermes/home/skills:

- 317 SKILL.md files live, 0 changed by the job (live tree aggregate sha256 equal before and
  after in qa/live_tree_qa.json).
- Temp copy with skill-router added: 318 files. apply changed 316, visible 2, skipped 0,
  actions: 144 added_metadata_block, 108 added_hermes_line, 64 added_hermes_block.
- catalog: 57,803 byte catalog written with full descriptions.
- check --catalog: rc 0, total 318, visible 2, no issues.
- rollback: rc 0, restored 316, conflicts [], every file byte-exact to before.

Earlier NUC3 measurement (piece p1s2, reported on NUC3): 310 live files, 26,857 index chars
before and 196 after, saving 26,661 chars = 99.3 percent, about 6,665 tokens at 4 chars per
token (26,661 / 4 = 6,665; the full pre-patch index was 26,857 / 4 = 6,714 tokens).

## 4. Fixes after the Opus review (OPUS-REVIEW-PHASE1.md, Idea 1, FAIL 4 points)

1. Inline `hermes:` mapping under metadata is now detected and reported as
   `skipped_hermes_inline` without editing the file, so no second `hermes:` key is inserted and
   the original inline data is not dropped by YAML. Test 11.
2. `apply` without `--manifest` and without `--dry-run` exits 2 and edits nothing. Test 12.
3. Missing `--root` for apply, catalog and check exits 2; a root that is not a directory also
   exits 2; catalog without `--router` exits 2. Test 13.
4. Rollback records roots in the manifest (schema `lazy-skills-manifest/2`) and refuses entries
   with no roots, outside the roots, with a basename other than SKILL.md, or named SOUL.md or
   orchestrator_brain.py (basename check on the path and its resolved target). The REFUSE check
   is now live instead of dead code. Tests 14 to 16.
5. Design wording fixed: the 6,665 token figure is the saving (26,661 / 4), the full pre-patch
   index is 6,714 tokens.
6. Re-apply after a rollback and an external edit (for example a sync rewriting a SKILL.md)
   now records a fresh sha_before and backup for that file, so a later rollback restores the
   bytes from just before the last apply instead of a stale first-apply backup. Test 18.
7. Tests 19 to 22 cover BOM preservation, usage errors and rollback --dry-run, multiple roots in one
   manifest, and a corrupt manifest refused with exit 2.
8. Review fixes (P2/P3): a manifest entry with no usable `path` (missing key, empty, not a string,
   not an object) or a non-list `roots` or `entries` is refused with exit 2 on apply and rollback
   instead of a KeyError crash (tests 23 and 24). `under_roots` compares real paths
   (`os.path.realpath`), so a symlink cannot point outside a root. `catalog` skips both visible
   skills (`skill-router` and `skill-index-hygiene`), and the catalog test expects 4 rows.

## 5. Risks and rollback

- A sync or auto-howto write can drop the key: `check` fails, rerun `apply` (idempotent).
- New skills default hidden and the catalog drifts: `check --catalog` fails on a stale catalog.
- A session without skill_view fails open (all rows show), harmless.
- `skills.disabled` is not used because it blocks loading by name.
- Rollback is one command per host: `python scripts/lazy_skills.py rollback --manifest <file>`,
  then delete `skills/skill-router/`. No existing file is edited by the rollout diff.

## 6. Rollout (only after Boss allows)

1. Copy `scripts/lazy_skills.py` and `skills/skill-router/SKILL.md` in, install the router first
   so the index is never empty.
2. Run `apply --dry-run`, then `apply --manifest`, then `catalog`, then `check --catalog`.
3. Verify read only: skills_list count unchanged, skill_view on 5 random names works, the built
   prompt index shows 2 rows, one worker job runs normally.
4. Repeat per host; add `check --catalog` to the skill sync step later.

## 7. Numbers ledger

| Number | Value | Source |
| --- | --- | --- |
| Visible skills kept in the index | 2 (`skill-router`, `skill-index-hygiene`) | `VISIBLE` in `scripts/lazy_skills.py` |
| Hidden-key line added | `fallback_for_tools: [skill_view]` under `metadata.hermes` | `KEY_LINE` |
| Manifest schema | `lazy-skills-manifest/2` | `MANIFEST_SCHEMA` |
| Exit codes | 0 ok, 1 check or conflict failure, 2 usage or unsafe invocation | module docstring |
| Live SKILL.md count on NUC2 (read only) | 317, 0 changed | section 3 QA JSON |
| Temp-copy apply | 318 files, 316 changed, 2 visible, 144 added_metadata_block, 108 added_hermes_line, 64 added_hermes_block | section 3 |
| Catalog size | 57,803 bytes | section 3 |
| NUC3 index chars before/after | 26,857 -> 196 (99.3 percent saved, 26,661 chars, 6,665 tokens at 4 chars/token) | section 3 |
| Repo tests | 25 | `tests/test_lazy_skills.py` |
| Token assumption | 4 chars per token | section 3, stated assumption |

## 8. Review response (PR #3 body review at f0c4d11)

| Sev | Finding | Status |
| --- | --- | --- |
| P2 | `lazy_skills.py` manifest entry without `path` raises an uncaught KeyError (exit 1) instead of the documented exit 2 refusal, for apply and rollback | Fixed: validate each entry has a non-empty `path` and return the usage refusal (exit 2) before any edit; covered by tests 23 and 24 |
| P3 | Catalog skips `skill-router` but not `skill-index-hygiene` | Fixed: catalog skips both visible skills (VISIBLE = skill-router, skill-index-hygiene) |
| P3 | `under_roots` uses `abspath` instead of `realpath`, so a symlink could resolve outside the roots | Fixed: both sides resolve with realpath before the containment check |
| P3 | Python not Rust | Answer in section 2 language note (no Rust runtime on hosts, pairs with Python host tooling, no third-party packages) |

## 8b. Second review fixes (DeepSeek 1214, 2026-12-28)

| Sev | Finding | Status |
| --- | --- | --- |
| P2 | The manifest was written once at the end and not atomically; an exception mid-loop left rewritten skills with no manifest entry | Fixed: `write_atomic` (temp file plus `os.replace`) and the manifest is saved after every changed file; test 25 checks a crash mid-loop |
| P2 | The reviewer skill named a Nebius writer and Opus/Neon reviewers | Fixed in `skills/code-review-loop/SKILL.md`: DeepSeek V4.1 Flash 1214 through the smart router as writer, Sonnet 5.6 through the Claude CLI as reviewer, never Nebius |
| P3 | Gate detection matched `fallback_for_tools:` anywhere in the frontmatter | Fixed in ab1a52b: `gate_in_hermes` counts only the key under `metadata.hermes` |
| P3 | `fm_desc` returned `>` for a folded block description | Fixed: `>` and `|` block descriptions are joined; test 25 |

## 9. Acceptance criteria

- [x] The tool implements apply, rollback, catalog and check with exit codes 0, 1 and 2 as specced.
- [x] No existing SKILL.md is edited by the branch diff; the tool edits only when run.
- [x] Measured savings recorded from the NUC3 and NUC2 runs (numbers ledger section 7).
- [x] 25 repo tests pass; rollback restores every file byte exact.
- [ ] P2 and the two P3 fixes above before any live rollout.
- [x] Staged only, PR #3 draft and held, not merged, `SOUL.md` untouched.
