# Desktop app → browser sign-in / OAuth handoff

Applies to "click Sign in and stop when the browser opens", and to the
follow-up "approve consent so the app is actually signed in". When the ask is
just "open the sign-in page", the handoff — not the login — is the deliverable.

## Sequence

1. `capture` the app before touching anything. The screen is often NOT the one
   the user described: an app whose auth attempt timed out shows "Continue in
   your browser" (spinner + Reopen link / Copy link / Cancel), and a later
   capture may show the same window with a real `Sign in` button plus a red
   "stopped waiting for your browser … or sign in again" notice. Report what is
   actually there instead of assuming a missing button means a broken task.
2. If a consent/`Authorize` page is already open in the browser, `list_windows`
   and capture it — that page is your stop condition, already met. Say so.
3. If the stale attempt is dead (app says it stopped waiting), one click on the
   app's `Sign in` starts a fresh flow and opens a new browser tab. Use that
   button only; do not click `Reopen link`/`Copy link`/`Cancel` unless the user
   asked for it, and never `Cancel` an in-flight flow on your way out.
4. Stop at the consent page. Never click the page's own `Sign in`, never pick
   an account, never type email/password/2FA. The account shown is the user's
   business; completing consent is theirs.
5. Tell them which tab is live: a new flow opens a NEW tab, so the older
   `Authorize` tab is dead weight once the app timed out — an exact count
   ("11 tabs now, newest is the rightmost Authorize tab") saves them a failed
   consent on the stale one. The AX tree does NOT mark which `TabItem` is
   selected, so identify the live tab by the window title plus left-to-right
   order (newest = rightmost), clicking it and re-capturing to confirm.
6. If the user then asks you to approve consent, expect TWO screens: the
   identity consent ("Signing into <app> as: …") and a second confirmation
   ("<app> is asking to sign in with this account" + a warning box). Both are
   one approval each; a password/2FA/account-picker screen is not — stop there.
7. Browser-side `All set` is NOT the app being signed in. After the browser
   shows the completion page, capture the app window and read it: if it still
   shows "Continue in your browser" / the sign-in screen ~10-20s later, the
   deep-link/callback handoff failed. Report browser-done + app-not-signed-in
   and offer the app's own retry, rather than clicking consent again — a second
   consent cannot fix a missed callback.

## Retry when the app never leaves the waiting screen

Queued user ask: "click Reopen link; if that fails, Cancel then Sign in again."

- `Reopen link` frequently re-issues nothing visible (no new tab, no state
  change, `effect:"unverifiable"`). Confirm with a tab count before retrying.
- `Cancel` on the waiting screen may need `delivery_mode="foreground"` — the
  background synthetic click can be swallowed while an adjacent `Sign in` click
  in the same window went through fine. Do not repeat a background click that
  produced no state change; escalate once.
- The completion can land asynchronously: a window that still read "Continue in
  your browser" 8 s after the browser said "All set" flipped to the signed-in
  workspace while the next action was being issued. Always re-capture the app
  right before declaring failure — and right after a foreground click, because
  the click may have coincided with a callback that finally arrived.
- The `All set` page renders late. A blank white page at
  `cursor.com/loginDeepGrokBot` became "All set! You can close this tab and
  return to Grok Bot" with an `Open Grok Bot` button on a later capture. Blank
  is not broken; wait and re-capture before concluding the handoff failed.

## Reporting

Attach a screenshot of both states (app window + browser page) when replying on
a chat platform — the user needs to see where you stopped. State plainly whether
the app itself is signed in; never infer it from the browser side.
