---
note: PR handling and reporting format
updated: 2026-12-24
generated_by: retard
tags: [rules, github, pr, formatting]
---
# PR Handling & Reporting Format (Boss Rule)

When opening, listing, reviewing, or reporting GitHub pull requests to Boss:
- **Format every PR as:** `#<number> <quick title>: <quick 1-line details>`
- **Example:** `#12 Fix checkout tax rounding: rounds subtotal before Stripe session creation and adds 3 unit tests.`
- Keep each PR to one clean, scannable line—lead with what changed and whether checks passed.
- Always work on a feature branch (`feat/...` or `fix/...`), run build/tests before opening the PR, and never force-push or merge to `main` without passing checks (and Boss/Retard approval when required).
- For multi-PR updates, list one PR per bullet in the exact `#<number> <quick title>: <quick 1-line details>` format, newest or highest-priority first.