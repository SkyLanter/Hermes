# Worker result template (plain wording)

Line 1 of `result.md` is always the verdict. Nothing goes above it. Only line 1 decides the
verdict; a `Verdict: FAIL` line quoted later in a passing report's prose is not treated as the
verdict (and the wording check still applies to that prose).

## Passing report

```
Verdict: PASS

Ran on <hostname>.

What changed:
- <plain line>

Verified:
- <command and result>

Open items: none
```

In a passing report, do not use the words `fail`, `failed` or `error` anywhere in the prose, and
avoid their forms (`fails`, `failing`, `failure`, `errors`). Say it another way, for example
"the test rejects the old wording and passes on the new wording", "the check reports a problem".
Only fenced code blocks, `inline code`, lines starting with `>` and quoted earlier-result blocks are
exempt from this check: fence pasted command output and put literal words in backticks. All other
text, including double-quoted text, is checked as prose.

## Genuine failure report

```
Verdict: FAIL: <short plain reason>

Ran on <hostname>.

What happened:
- <plain line>

Verified so far:
- <command and result>

Open items: <what is left>
```

A genuine failure report may use the banned words freely.

## Hostname mismatch

Line 1 is exactly:

```
Verdict: FAIL: wrong worker (needed <target>, ran on <actual_hostname>)
```

The same rule applies when a merge or checker piece finds a required distinct worker missing:
line 1 is `Verdict: FAIL: missing worker coverage`.

## Orchestrator summary

Each work section in `RESULTS-FOR-HERMES.md` shows a `Verdict:` line right under its heading:
`Verdict: PASS` for a finished work item, `Verdict: FAIL: <reason>` for a blocked one, and no
verdict line while it is still running.
