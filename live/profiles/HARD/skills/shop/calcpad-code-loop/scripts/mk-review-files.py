#!/usr/bin/env python
"""Build a CalcPad review prompt from a diff file + PR body file.

Same prompt shape as mk-review-calcpad.py, but it never spawns git/gh: python on this host cannot
CreateProcess the only git (/ucrt64/bin/git), so the caller produces the inputs in bash:

  git -C C:/hermes/calcpad/repo diff origin/main...<sha> > diff.patch
  gh pr view N --json body  --jq .body  > body.txt
  gh pr view N --json title --jq .title > title.txt
  python mk-review-files.py --pr N --sha <full> --base-sha <main7> \
      --diff-file diff.patch --body-file body.txt --title "$(cat title.txt)" --out review-N.txt

Then: claude -p --model opus --effort medium --permission-mode plan < review-N.txt > rev-opus-N.txt
"""
import argparse

LIMIT = 15000

RULES = """Repo rules for CalcPad (github.com/SkyLanter/calcpad):
- Smallest correct change. No new npm dependency. Do not touch .github/workflows.
- The vault is private: every data route must stay behind the PIN session (withAuth) and must not
  leak media, keys or R2 credentials to the client.
- Keep the calculator facade intact; the app must still boot as a calculator.
- In-app playback only; no external links, no embeds, no copy or visual redesign unless the task
  says so. No deploys, no force-push.
- Data helpers must be defensive on read (drop unreadable rows, never throw) and must never corrupt
  the existing vault document; a corrupt document must not take the app down.
- Tests first: the added test must fail on the old code and prove the fix."""


def split_diff(diff):
    """Split by whole file only, so a hunk never continues into the next part."""
    chunks, current = [], []
    for line in diff.splitlines(keepends=True):
        if line.startswith("diff --git ") and current:
            chunks.append("".join(current))
            current = []
        current.append(line)
    if current:
        chunks.append("".join(current))
    parts, buf = [], ""
    for chunk in chunks:
        if buf and len(buf) + len(chunk) > LIMIT:
            parts.append(buf)
            buf = ""
        if len(chunk) > LIMIT:
            if buf:
                parts.append(buf)
                buf = ""
            parts.append(chunk)
            continue
        buf += chunk
    if buf:
        parts.append(buf)
    return parts


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pr", required=True)
    ap.add_argument("--sha", required=True)
    ap.add_argument("--base", default="origin/main")
    ap.add_argument("--base-sha", required=True)
    ap.add_argument("--diff-file", required=True)
    ap.add_argument("--body-file", required=True)
    ap.add_argument("--title", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--extra", default="")
    args = ap.parse_args()

    diff = open(args.diff_file, encoding="utf-8").read()
    body = open(args.body_file, encoding="utf-8").read()
    parts = split_diff(diff)

    lines = [
        "Do not use any tool: the full diff and PR body are quoted below.",
        "",
        "Read-only review. Do not modify, create or delete any file, and do not run anything that writes.",
        "",
        f"Repo: C:/hermes/calcpad (github.com/SkyLanter/calcpad). Merge target: origin/main ({args.base_sha}).",
        f"PR #{args.pr}, head SHA {args.sha}",
        f"PR title: {args.title}",
        "",
        "PR body:",
        body.strip(),
        "",
    ]
    if args.extra:
        lines += [args.extra.strip(), ""]
    for index, part in enumerate(parts, start=1):
        lines.append(f"Diff (git diff {args.base}...{args.sha}), PART {index} of {len(parts)}:")
        lines.append(part)
        if len(parts) > 1:
            lines.append("The parts are split by whole file only, so a hunk never continues into the next part.")
        lines.append("")
    lines += [
        RULES,
        "",
        "Review for: (1) is the problem real and correctly described, (2) is the fix minimal and correct,",
        "(3) does the added test actually prove the fix and would it fail without it, (4) any rule break or",
        "unintended side effect, (5) anything that makes the merge unsafe.",
        "",
        "End with exactly one line, nothing after it:",
        f"VERDICT: OK {args.sha}",
        "or",
        "VERDICT: CHANGES <short reasons>",
        "",
    ]
    open(args.out, "w", encoding="utf-8").write("\n".join(lines))
    print(f"wrote {args.out}: {len(parts)} part(s), {len(diff)} diff chars")


if __name__ == "__main__":
    main()
