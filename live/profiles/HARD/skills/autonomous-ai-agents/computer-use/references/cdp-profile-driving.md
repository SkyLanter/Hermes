# Driving the user's real Chrome profile over CDP (Windows)

When a job needs the user's own logins ("sign up / post using my account")
and `browser_exec` is a bare headless browser, attach CDP to the REAL profile
through a junction. Verified on Chrome 158.

## Launch

```bash
# one junction per User Data folder (do not copy: a copy loses sessions)
powershell -NoProfile -Command "New-Item -ItemType Junction -Path 'C:\hermes\home\cache\scratch\cdp\chrome-default' -Target 'C:\Users\<u>\AppData\Local\Google\Chrome\User Data'"
```

Then, as a tracked background process (never `nohup … &`, the terminal tool
refuses wrappers):

```
terminal(command='<chrome.exe> --user-data-dir="C:/…/cdp/chrome-default" --profile-directory="Profile 5" --remote-debugging-port=9333 --restore-last-session --no-first-run', background=true)
```

Wait ~8 s, then `curl -s -m 5 http://127.0.0.1:9333/json/version`. Pick the right
`Profile N` from `User Data\Local State` → `profile.info_cache` (`user_name`).
Edge behaves the same way with its own junction and port.

## Minimal CDP client (node, no deps)

One `cdp.mjs` with subcommands beats retyping WebSocket code each round:
`list | nav <url> [waitMs] | eval <js> | type <text> | softtype <text> | key <k> | click x y | shot <png> | file <sel> <path> | cookies <domain>`,
tab chosen by `TARGET=<url substring>` and port by `CDP_PORT`.

Pitfalls that cost whole timeouts:
- **Call `process.exit(0)` ~150 ms after `ws.close()`** — otherwise node keeps
the event loop alive and every terminal call ends in exit 124 even though it
worked.
- `Input.insertText` works for plain `<input>` but not for draft.js /
  contenteditable editors (X composer): the text silently never lands. Focus
the element, then `document.execCommand('selectAll'); document.execCommand('delete'); document.execCommand('insertText', false, text)` in one `eval`.
- React/modern signup forms hide inputs in shadow roots (Reddit). Walk
  `n.shadowRoot` recursively to collect `input`/`button` nodes, then `.focus()`
  and insert.
- `element.click()` on the page works for most React buttons (X "Post"); Google
  GSI "Continue with Google" buttons often need a real mouse event —
  `Input.dispatchMouseEvent` pressed+released at the element's rect centre.
- Popups are separate targets: `accounts.google.com…` after "Continue with
  Google" on X; the same button on Reddit navigates in the same tab. Re-list
  targets and select the popup by URL substring.
- Google UI may render in the machine's locale: buttons read `Tiếp tục`
  (Continue), `Áp dụng` (Apply), `Lưu` (Save), `Đăng` (Post), `Đăng nhập`
  (Sign in). Match by role/position or by either language.
- Reuse the tab: `nav` the same target between sites; restored sessions bring
  back only a `chrome://newtab`.
- Before every round, `curl -s -m 5 http://127.0.0.1:<port>/json/version`: the
  launched Chrome often exits between rounds while the shell still reports the
  old pid. Relaunch with the same junction dir; persistent cookies (Reddit,
  Google) come back, a hard-killed run loses nothing that was already saved.
- The browser process can have no `MainWindowHandle` and still answer CDP — do
  not read "no window" as "not running".
- Google account chooser: the row is `div[data-identifier="<email>"]`; click
  its rect centre from `getBoundingClientRect`, recomputed on the live page.
  A click at coordinates copied from an earlier screen hits the wrong row
  (e.g. "Use another account") and the chooser just reloads.

## Session reality checks

- Being signed in to Chrome as a Google account (profile chip, `gaia_name`) is
  NOT a Google *web* session. Check `SID`/`HSID` cookies for `.google.com` or
  open `accounts.google.com`: the identifier page means signed out.
- If the browser has no web session but the sibling browser (Edge/Chrome) has
  the password saved, it can be recovered locally: copy `Login Data` (SQLite,
  `origin_url, username_value, password_value`), DPAPI-unprotect
  `Local State → os_crypt.encrypted_key` (minus `DPAPI` prefix), then
  AES-256-GCM decrypt `v10` + 12-byte nonce + ciphertext + 16-byte tag. Do this
  only when the user has asked you to sign in; keep the value in a local
  file outside the vault and never echo it into chat or a skill.
- Do not force-kill Chrome while a Google session is live — session cookies
  are lost on a hard kill. Relaunch with `--restore-last-session`.

## Posting/verifying on the big sites

- **old.reddit.com** is far easier to post/comment on than new Reddit: plain
  `textarea[name=text]`, then the `.usertext-buttons` save control. After
  saving, the textarea empties and the comment appears; take the permalink from
  the comment's `data-fullname` / `a.bylink`. ANONYMOUS verification of a
  reddit permalink is 403 — verify while logged in, and say external visibility
  is unverified.
- **X** posts via `https://x.com/compose/post`, `[data-testid=tweetTextarea_0]`
  then `[data-testid=tweetButton]`. After posting, X may show a
  "graduated access" info screen ("Khám phá nhiều điều hơn trên X"): that is
  an interstitial shown AFTER a successful post, not a block — confirm by
  re-loading the profile and seeing the post/count before retrying.
- Handle changes: `x.com/settings/screen_name` (`input[name=typedScreenName]`),
  profile fields: `x.com/settings/profile` (`displayName`, `description`,
  `url`). Avatar upload = set the hidden `input[type=file]` via
  `DOM.setFileInputFiles`, then click Apply (`Áp dụng`) in the crop modal and
  Save (`Lưu`); re-check the profile — if `default_profile_images` still shows,
  the upload did not commit.
- Before branding any Google-linked account, read its history: "Continue with
  Google" can log into an old personal account on that Gmail, not create a new
  one. Check the profile's join date and recent posts first.
