---
name: obsidian
description: Read, search, create, and edit notes in the Obsidian vault.
version: 1.0.0
author: Teknium (teknium1), Hermes Agent
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [Obsidian, Notes, Markdown, Vault]
    related_skills: []
---

# Obsidian Vault

Use this skill for filesystem-first Obsidian vault work: reading notes, listing notes, searching note files, creating notes, appending content, and adding wikilinks.

## Vault path

Use a known or resolved vault path before calling file tools.

The documented vault-path convention is the `OBSIDIAN_VAULT_PATH` environment variable, for example from `${HERMES_HOME:-~/.hermes}/.env`. If it is unset, use `~/Documents/Obsidian Vault`.

File tools do not expand shell variables. Do not pass paths containing `$OBSIDIAN_VAULT_PATH` to `read_file`, `write_file`, `patch`, or `search_files`; resolve the vault path first and pass a concrete absolute path. Vault paths may contain spaces, which is another reason to prefer file tools over shell commands.

If the vault path is unknown, `terminal` is acceptable for resolving `OBSIDIAN_VAULT_PATH` or checking whether the fallback path exists. Once the path is known, switch back to file tools.

## Read a note

Use `read_file` with the resolved absolute path to the note. Prefer this over `cat` because it provides line numbers and pagination.

## List notes

Use `search_files` with `target: "files"` and the resolved vault path. Prefer this over `find` or `ls`.

- To list all markdown notes, use `pattern: "*.md"` under the vault path.
- To list a subfolder, search under that subfolder's absolute path.

## Search

Use `search_files` for both filename and content searches. Prefer this over `grep`, `find`, or `ls`.

- For filenames, use `search_files` with `target: "files"` and a filename `pattern`.
- For note contents, use `search_files` with `target: "content"`, the content regex as `pattern`, and `file_glob: "*.md"` when you want to restrict matches to markdown notes.

## Create a note

Use `write_file` with the resolved absolute path and the full markdown content. Prefer this over shell heredocs or `echo` because it avoids shell quoting issues and returns structured results.

## Append to a note

Prefer a native file-tool workflow when it is not awkward:

- Read the target note with `read_file`.
- Use `patch` for an anchored append when there is stable context, such as adding a section after an existing heading or appending before a known trailing block.
- Use `write_file` when rewriting the whole note is clearer than constructing a fragile patch.

For an anchored append with `patch`, replace the anchor with the anchor plus the new content.

For a simple append with no stable context, `terminal` is acceptable if it is the clearest safe option.

## Targeted edits

Use `patch` for focused note changes when the current content gives you stable context. Prefer this over shell text rewriting.

## Wikilinks

Obsidian links notes with `[[Note Name]]` syntax. When creating notes, use these to link related content.

## Project notes for Boss

When Boss asks for scope, options or "everything that would make this better", the deliverable is a **decision-ready list in the vault**, not a chat answer. Write it down.

- **Cover the space, not three picks.** He asked for "all that can make us build the app better" — enumerate every filter, sort, grouping and view that the data supports, with what each one needs. A short list reads as not having thought it through.
- **Put the shape of each option next to it**: what it needs (schema field, index, API change), and which ones are cheap vs structural. He reads these to decide what goes next, so "add a rank sort" alone is not actionable — say it needs a `rank` field on the item record.
- **File by purpose**: the durable state and decisions of a project go in `02-PROJECTS/<project>.md`; a topic that stands on its own (a filter backlog, a design comparison) goes in `03-NOTES/<topic>.md`. Cross-link them with `[[wikilinks]]` so the project note points at the detail.
- **Record constraints and their numbers** — caps, limits, measured throughput. They are the inputs to every later decision, and they are the first thing to go stale.
- **Mark a proposal as a proposal, and re-check before you write it.** A backlog written before the repo moved reads as "not built" forever, and a future session either rebuilds it or waits for it. Before writing "X needs a `rank` field", check whether that field or feature already exists on a branch — and when it does, rewrite the entry to say what is shipped versus what is still open. The same applies to a cap: if a limit is already paid for or already raised, the note must say so rather than describing it as a ceiling to approve.

## Keep a note true, not merely present

A note that contradicts itself is worse than one that is slightly stale. When a fact you recorded turns out to be wrong, **edit the sentence that said it** — do not append an "UPDATE:" line, a "corrected:" paragraph, or a new section dated after the fact. The old claim is what a future session reads first and believes.

The same applies to a plan that got replaced: rewrite the plan, and keep only the reasoning that still holds. Reserve dated lines for genuinely append-only history (what happened, in order), not for corrections.

When a note and the live system disagree, the live system wins and the note is what gets fixed — re-check the note against reality before the next session reads it as fact.

## Verify after writing

After creating or editing a note, read it back and confirm the file landed at the intended path with the intended content. A note written to the wrong folder or with a stale wikilink target is invisible until someone follows it.
