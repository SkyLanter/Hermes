---
name: sharpen
description: "Sharpen (/sharpen): make a task deeper, not bigger, then rewrite the prompt."
platforms: [linux, macos, windows]
version: 1.0.0
author: pstack (poteto), adapted for Hermes
category: productivity
metadata:
  hermes:
    tags: [sharpen, prompt, depth, planning, rewrite]
---

# Sharpen

The user wants a deeper version of this task, not a bigger one.

## When to Use

- The user types `/sharpen <task or prompt>` (in chat, the gateway, or a one-shot prompt), or asks to "sharpen" a task or prompt.
- Before handing a task to an agent (Hermes itself, a delegate CLI, or a subagent), when the user wants the prompt to aim at expert-level depth.

Do NOT use it to execute the task. Sharpen ends with the rewritten prompt.

## Procedure

Before rewriting it, do four things:

1. Say what a top professional in this field would do here that the user is not asking for.
2. Name the rawest material they would start from instead of what has already been digested for the user.
3. Name the specific methods and tools they would use.
4. Say what, other than you or the user, would show the result is right.

Then rewrite the user's prompt to ask for exactly that.

## Rewrite rules

- Have the rewritten prompt ask the agent to prototype any choice an experiment can settle and recommend an option based on what it observed.
- Leave product or preference choices that no experiment can settle for the user to make.
- Deeper, not bigger: do not add scope, features or deliverables the original task did not need.
