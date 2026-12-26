---
name: skill-router
description: Use at the start of any multi step task to pick a skill on demand.
---

# Skill Router

Most installed skills are hidden from the prompt skill list to save tokens on
every request. All of them still load by name.

1. Read `references/catalog-index.md` in this folder for every skill and its
   full description, or call skills_list.
2. Load the chosen skill by its exact bare name with skill_view, with no
   category prefix.
3. Rebuild the catalog after skill changes with
   `python scripts/lazy_skills.py catalog --root <skills-root> --router <this folder>`.
