# Queue runner mechanics

## Paths

- Games queue: `C:\hermes\home\jobs\games\` — runner `parallel-runner.ps1`, briefs
  `briefs\G*.md`, state `status.txt` / `runner.log`, per-job `<job>.log`, `.err.log`,
  `.done`, `.attempts`, and `<slug>.result.md`.
- Marketing queue: `C:\hermes\home\jobs\marketing-dec14\` — runner
  `run-marketing-queue.ps1`, briefs `briefs\H*.txt`, same state/result naming.
- Config files: `concurrency.txt` (max slots), `ram-limit.txt` (RAM gate), optional `STOP`.
- Paused briefs: `briefs\paused\` (excluded because the runner does not recurse).

## Runner rules worth knowing

- Candidate scan: top-level briefs only, filtered to `G*.md` (games) or `H*.txt`
  (marketing), skipping names that already have a `.done` marker or are already running.
- Port for a games job is `8940 + number parsed from ^[A-Za-z]+(\d+)`; the brief must use
  the same number. Never give a restored/renumbered brief a port held by a live job.
- Result path strips a leading `G<digits>-` from the job name, yielding `<slug>.result.md`.
- A failed job with no result and fewer than two attempts gets `will retry in 10 min`; a
  `.done` marker ends retries. Timing/exit codes are in `runner.log`.
- Effective concurrency: `effMax = max(1, configured - recent_failures_30m)`; failures are
  kept in memory by the running runner process. Status line shows `running=[...] max=N
  (cfg M, fails30m K) RAM=...`.
- Runner prompt is built fresh from the brief each start. Editing the brief is enough; the
  `prompts\<job>.prompt.txt` copy is regenerated on start.
- Marketing jobs may have a `work\live\<game>\data.js` copy and older game copies under
  `src\workspace\money-lab\games\site\`; update all local copies when a theme/name changes.

## Read-only inspection snippets

List running hermes chat job names on Windows:

```powershell
Get-CimInstance Win32_Process | Where-Object { $_.Name -eq 'hermes.exe' -and $_.CommandLine -match 'chat' } |
  ForEach-Object { $m=[regex]::Match($_.CommandLine,'(G\d+-[A-Za-z0-9-]+|H\d+-[A-Za-z0-9-]+)'); $_.ProcessId.ToString() + ' ' + $m.Value }
```

Read Slack thread parts with the bot token without printing it:

```python
import os, json, urllib.parse, urllib.request
# read SLACK_BOT_TOKEN from C:/hermes/home/.env into a local variable only
def slack_api(method, token, **params):
    req = urllib.request.Request(
        'https://slack.com/api/' + method,
        data=urllib.parse.urlencode(params).encode(),
        headers={'Authorization': 'Bearer ' + token,
                 'Content-Type': 'application/x-www-form-urlencoded'})
    return json.load(urllib.request.urlopen(req, timeout=20))
# search.messages is not allowed for bot tokens; use conversations.history / conversations.replies
```

Check provider chain evidence:

```bash
cd /c/hermes/home/plugins/refusal-router
grep -n 'loaded v1.9-no-nebius' refusal-router.log | tail -1
awk '$2 >= "13:45:05"' refusal-router.log | grep -i nebius | grep -v 'loaded v1.9' | wc -l
```
