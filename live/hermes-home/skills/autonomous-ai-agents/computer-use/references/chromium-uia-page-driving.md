# Driving a Chromium page by Windows UIA (no CDP)

Use this when the target is a page inside the user's own browser window (their
profile, their tabs, their logins) and there is no CDP endpoint: the
`computer_use` capture returns a stale or empty element list, and the page body
never appears in `som`/`ax`.

## Why the capture tree is empty here

On `Chrome_WidgetWin_1` the driver's tree often enumerates *other* tabs'
documents (the ones that were attached when it snapshotted) while the tab you
are looking at is absent. The screenshot is current, the element list is not.
Do not fight it with repeated captures — read the page yourself.

## Read the page: exact bounds for every control

```powershell
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
$root = [System.Windows.Automation.AutomationElement]::RootElement
$cond = New-Object System.Windows.Automation.PropertyCondition(
  [System.Windows.Automation.AutomationElement]::ProcessIdProperty, <pid>)
$wins = $root.FindAll([System.Windows.Automation.TreeScope]::Children, $cond)
foreach ($w in $wins) {
  foreach ($e in $w.FindAll([System.Windows.Automation.TreeScope]::Descendants,
                            [System.Windows.Automation.Condition]::TrueCondition)) {
    $n = $e.Current.Name
    if ($n -match 'Create|Save|Token|bucket') {
      $b = $e.Current.BoundingRectangle
      "$($e.Current.ControlType.ProgrammaticName) | $n | x=$([int]$b.X) y=$([int]$b.Y) w=$([int]$b.Width) h=$([int]$b.Height)"
    }
  }
}
```

These bounds ARE native desktop coordinates, and they are exact — vision boxes
off a 1456-px-wide screenshot were off by tens of pixels and the click missed a
36-px-tall button entirely. Read the tree before clicking, not after.

## Click a button without pixels

`InvokePattern` fires the control directly; no coordinates, no scale, no focus.

```powershell
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
$root = [System.Windows.Automation.AutomationElement]::RootElement
$cond = New-Object System.Windows.Automation.PropertyCondition(
  [System.Windows.Automation.AutomationElement]::ProcessIdProperty, <pid>)
$wins = $root.FindAll([System.Windows.Automation.TreeScope]::Children, $cond)
foreach ($w in $wins) {
  foreach ($e in $w.FindAll([System.Windows.Automation.TreeScope]::Descendants,
                            [System.Windows.Automation.Condition]::TrueCondition)) {
    if ($e.Current.ControlType -eq [System.Windows.Automation.ControlType]::Button -and
        $e.Current.Name -eq 'Create Account API Token') {
      $e.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
      'invoked'
    }
  }
}
```

Order `Add-Type` BEFORE touching `[System.Windows.Automation.AutomationElement]`
— in a one-liner that puts the type first you get "Unable to find type", then a
cascade of null-valued-expression errors that look like the app failed.

For text fields, `click(coordinate=…)` in screenshot space is fine (they are
large), then `type` with `delivery_mode="foreground"`; comboboxes that add a
chips/tags value need a click on the suggestion row, not `return`.

## Electron/MSIX apps: sandboxed iframes and background clicks

Desktop apps built on Chromium (ChatGPT/Codex desktop is an MSIX Electron-style
app) hide their plugin/connector panels inside a sandboxed iframe
(`*.web-sandbox.oaiusercontent.com`). `som` and `ax` captures return every
sidebar and chat control but silently omit those buttons, so a `element=N` click
can never reach them.

- Do not conclude the button is missing. Confirm by a UIA dump of the same pid:
  the sandboxed controls DO appear there with exact bounds.
- `click(element=N)` on such an app often returns `ok:true, effect:"unverifiable"`
  and changes nothing. `delivery_mode="foreground"` is the escalation that works,
  but it steals focus from Hermes; prefer UIA `InvokePattern` by exact Name.
- Sidebar chat buttons may expose `ListItem` without `InvokePattern`
  ("Unsupported Pattern") — loop over all matches and tolerate the throw, or
  click the sibling Button with the same Name.
- Reading a long conversation: dump every `Text`/`ListItem` control with its
  bounding rectangle and sort by Y. Off-screen rows carry negative Y, so filter
  by Y range instead of assuming 0..height. `[int]$b.Y` throws
  "too large or too small for Int32" on virtualized rows — wrap each cast in
  `try/catch`.
- To fill a composer that will not take focus: find the `Edit` by Name and use
  `ValuePattern.SetValue(text)`, then send `return`. Verify the text appears as
  a conversation row before assuming it sent.
- Approval gates inside a chat ("Allow … to run tool X?") render as real
  Buttons (`Allow once`, `Deny`) — same InvokePattern path, and they block the
  turn until answered, so a timeout on the user prompt means the agent stalls.

## Capture a one-time secret without printing it

A success page that shows a token once ("these values will not be shown again")
is a read-once secret. Pattern that keeps it out of the transcript:

1. Dump the whole window's UIA tree to a scratch file, values and all:
   `... $out += ($e.Current.ControlType.ProgrammaticName + ' :: ' + $n) ...` then
   `$out | Set-Content -Encoding UTF8 <scratch>.txt`. Never echo the dump.
2. Parse it in Python: locate the labelled list items, strip the label prefix and
   the trailing `Click to copy`, and write the values straight into the target
   `.env`. Print only `{key: length}` — lengths are enough to prove the parse
   worked and leak nothing.
3. Delete the scratch dump, then close the tab that held the secret
   (`ctrl+w` foreground works on Chromium) and verify the tab count dropped, so
   the value is not left on the user's screen.

Same rule for storage keys: verify them against the real service instead of
trusting the parse — a wrong-but-plausible parse fails a signed request
immediately.
