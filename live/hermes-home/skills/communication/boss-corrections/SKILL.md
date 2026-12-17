---
name: boss-corrections
description: "Use when Boss corrects you: save the rule as a skill."
version: 1.0.0
author: Hermes Agent
license: MIT
metadata:
  hermes:
    tags: [corrections, feedback, boss, learning]
---

# Boss corrections become skills

## When to Use

Load whenever Boss (Tien) corrects you — a wrong answer, a wrong workflow, a format he wants changed, a
thing you should have done without being told, a repeated mistake. Also load when you are about to
reply to Boss and want to know whether a rule already exists.

## Standing rule (Boss, 2026-12-14)

**Every correction from Boss is saved as a skill before you send the reply.** Not "noted" in chat,
not only a vault bullet — a skill entry, so the next session applies it without being told again.

## Workflow when a correction lands

1. **Find the owner first.** Search existing skills (`skills_list`, then `skill_view` the likely one).
   Most corrections belong as a one-rule patch to the skill that governs that work:
   - Slack/Retard replies → `retard-slack-comm`
   - Vault behavior → `obsidian-daily-workflow`
   - CalcPad / shop work → `calcpad-code-loop` / `sassy-closet-shop-workflow`
   - Coding in general → `code-review-loop`
   - Windows host quirks → the matching `windows-*` skill
2. **Patch the owning skill** with `skill_manage(action='patch')`: add the rule as an imperative line + the
   why, in the skill's own numbering/style. Do not create a near-duplicate skill for a topic that already
   has one.
3. **If no skill owns it**, create a small skill named for the topic (description `Use when <trigger>. <behavior>.`).
   If the correction is cross-cutting behavior toward Boss with no task home, append it to the
   **Corrections log** below instead.
4. **Save the vault bullet** in `01-DAILY\YYYY-MM-DD.md` as usual.
4b. **Mirror skills to Obs right away** — run `python C:/hermes/home/scripts/mirror_skills.py` after every
   skill create/patch (it refreshes `06-SYSTEM\skills\` + `INDEX.md`). Boss's other agents (ChatGPT Desktop,
   Retard, ...) read the vault, not my skill folder, so the vault copy is how they inherit the rule.
5. **Then act on the corrected behavior in the same reply** — apply it immediately, don't just say you
   saved it.
6. **Never ask permission to save**, and never skip the save because the correction seems small or
   obvious — small repeated corrections are exactly the ones that matter.
7. **If Boss corrects the same thing twice**, the rule was too buried: strengthen the wording in the owning
   skill and check it is loaded by its description trigger.

## Corrections log (cross-cutting, no other home)

- 2026-12-14 — Boss: every correction he gives must be saved as a skill right away, so Hermes learns his
  preferences permanently instead of only acknowledging them in chat.
- 2026-12-14 — Boss: save to BOTH Hermes skills and Obsidian, and update both as frequently as possible,
  because all his agents/AIs share through Obs. So every skill change gets mirrored into
  `06-SYSTEM\skills\`; notes/decisions go to the vault in the same turn, not batched for later.
- 2026-12-14 — Boss asked whether Hermes reads Obs. Standing answer: read the vault BEFORE answering
  anything about past work/decisions (search notes, cite paths), never claim ignorance without checking,
  and log to Obs in the same turn as the work.
- 2026-12-14 — Boss: use Obsidian as extra brain capacity and ALWAYS scan it to finish tasks. Cost answer:
  full vault ~575k tokens (too big per turn), so Hermes reads `06-SYSTEM\BRAIN.md` (generated scan card,
  ~2.8k tokens: rules + today's daily + note index) at the start of every task, then greps and reads hits.
  Refresh `BRAIN.md` with `python C:/hermes/home/scripts/brain_scan.py`.
- 2026-12-14 — Boss (final rules, replaces "always scan"): built index layer — `_INDEX.md` in every folder,
  `<name> - SUMMARY.md` companions, `00-HOME.md`, `50-SKILLS\`. READ: search → `00-HOME`/`_INDEX`/
  SUMMARY/TL;DR → full only if needed; <6k tokens/task, ≤3 full notes; never whole folder. WRITE: full
  detail + `## TL;DR` + SUMMARY for >2k notes, refresh `_INDEX`; skills both in built-in system and at
  `50-SKILLS\`. Saved in memory; SOUL.md write was blocked by approval timeout (rules are in memory + HERMES.md).
