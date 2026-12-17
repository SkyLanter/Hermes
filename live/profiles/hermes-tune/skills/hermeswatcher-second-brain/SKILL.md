---
name: hermeswatcher-second-brain
description: Set up and run a Karpathy-style LLM Wiki "second brain" in an Obsidian vault with Hermes: one shared vault path, house rules, a raw/inbox drop folder, YouTube notes, and a daily ingest + weekly health-check routine. Works alongside the official llm-wiki skill and the Obsidian plugin.
version: 1.0.0
author: HermesWatcher
license: MIT
related_skills: [llm-wiki, obsidian]
---

# Second brain with Hermes + Obsidian

This skill adds the setup and daily routine around the official **llm-wiki** skill (`hermes skills install official/research/llm-wiki`) and the official **Obsidian** plugin (`hermes plugins install obsidian --enable`). Use llm-wiki for every ingest, query and lint; this skill only covers the pieces around it.

## 1. One vault for both tools
1. Pick a folder named `wiki` in your notes location and use its full path. Copy the path from your file manager.
2. Set both settings to that path:
   - `hermes config set WIKI_PATH <full path>`
   - `hermes config set OBSIDIAN_VAULT_PATH <full path>`
3. Run `hermes gateway restart` so scheduled jobs see the new paths.
4. Check from a new chat: ask Hermes to run `echo $WIKI_PATH`. If it prints nothing, add both names to `terminal.env_passthrough` in config.yaml and restart the gateway.
5. In Obsidian: Open folder as vault → the same folder. Settings → Files and links → keep **Use [[Wikilinks]]** on.

## 2. Start the wiki (one message)
"start a new llm-wiki in <path> about <your topic>, add raw/inbox for drop-offs and a my-notes folder you never edit, then git init it"

Then the house rules (one message):
"add three rules to SCHEMA.md: never edit, create or delete anything in my-notes, end every wiki page with a Sources section that wikilinks its raw files, and ask me before changing 10 or more existing pages, then commit a save point"

The `## Sources` wikilinks matter: Obsidian only draws graph lines for links in the page body, so this is what connects every page to its source.

## 3. Long pages
Web pages are cut at 15,000 characters by default. For long docs: `hermes config set web.extract_char_limit 100000`.

## 4. YouTube videos as notes
When asked to save a YouTube video into the wiki:
1. Try `defuddle parse "<url>" --json` (install with `npm i -g defuddle` if missing; ask first). Use title, author (channel), published, description and content (transcript).
2. If defuddle returns no transcript, try `yt-dlp --skip-download --write-auto-subs --sub-format vtt -o "%(id)s" "<url>"` and convert the captions to plain text.
3. If both fail, save the metadata from `https://www.youtube.com/oembed?url=<url>&format=json` and note "transcript unavailable".
Save to `raw/transcripts/<slug>-<video-id>.md` with frontmatter: title, channel, published, source_url, sha256 of the body. Do not ingest unless asked; then ingest with llm-wiki like any other source.

## 5. Inbox + routines
- Drop links or notes into `raw/inbox/` (a note with one URL per line works).
- Daily job (ask in chat): "every day at 7am use the llm-wiki skill on <path> to ingest anything new in raw/inbox, skip the takeaway discussion, go ahead even if 10 or more pages change, and list every change"
- Weekly job (ask in chat): "every Sunday at 8am use the llm-wiki skill to check <path>, fix orphan pages, broken links and off-list tags, update the index, go ahead even if 10 or more pages change, and report what you fixed"
- Jobs run inside the gateway: check with `hermes cron status`. Use "Run now" in Routines to test a job.
- Give background jobs a smaller model if you want them cheaper (`--model` on the job).

## 6. Bring existing notes
Copy old notes into `my-notes/` yourself, then: "read everything in my-notes and link the wiki to it, don't copy those notes into raw and don't change them". The SCHEMA rule keeps my-notes read-only.

## Quick fixes
- Links not in the graph → Use [[Wikilinks]] on; every page needs a body `## Sources` section.
- Graph crowded with grey raw notes → graph filter `-path:raw`.
- YouTube note empty → the fallback chain in section 4.
