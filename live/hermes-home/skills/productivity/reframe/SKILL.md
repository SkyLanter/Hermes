---
name: reframe
description: "Reframe (/reframe): teach expert words for what is being built, then rewrite it."
platforms: [linux, macos, windows]
version: 1.0.0
author: pstack (poteto), adapted for Hermes
category: productivity
metadata:
  hermes:
    tags: [reframe, vocabulary, prompt, planning, terminology]
---

# Reframe

Teach the user the expert words for what they are building. Start from their own files, code and description, not a summary.

## When to Use

- The user types `/reframe <description or task>` (in chat, the gateway, or a one-shot prompt), or asks to "reframe" something.
- The user describes a project or problem in lay terms and wants the proper terms, so they can search, read and ask agents more precisely.
- Before planning or building, when the description is vague or could mean several different problems.

Do NOT use it to do the task itself. Reframe ends with a rewritten description; it does not start building.

## Procedure

If their description could name more than one problem, first list the two or three problems it could be, each with the one term that names it and the sign that would tell it apart from the others. Then teach the words for the most likely one and say why you picked it.

1. Give 8 to 12 terms, ranked by how much each would change what gets built. For each, give:
   - the word and its meaning in one plain sentence,
   - the part of their description it names,
   - one real project, paper or system that uses it that way, with a link,
   - what it lets them ask an agent for.
2. Pick 2 or 3 neighboring fields that solved the same shape of problem under other names. For each, say what carries over, where the analogy breaks, and which terms come back.
3. Name what they didn't mention but should care about.
4. Rewrite their description with the new words.

## Checks

- If files or code are referenced, read them first (file tools or terminal) instead of working from a summary.
- Open every link (web tools or a fetch) and confirm it uses the term that way. Cut any citation you can't confirm. If web access is unavailable, say which citations are unverified or leave them out.
- No padding.
