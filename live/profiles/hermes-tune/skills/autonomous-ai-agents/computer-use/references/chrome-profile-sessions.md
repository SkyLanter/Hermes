# Chrome / Edge profile sessions (Windows): who is signed in, and how to reuse it

When a task says "use the accounts I'm already signed into", the browser window
tells you nothing: a signed-out Pinterest tab is titled "Pinterest", a Gumroad
tab "Log in to Gumroad". Prove the session from the profile's cookie store
first, then pick the access route that keeps it alive.

## 1. Inventory profiles

`<User Data>\Local State` (Chrome: `%LOCALAPPDATA%\Google\Chrome\User Data`,
Edge: `%LOCALAPPDATA%\Microsoft\Edge\User Data`) has JSON
`profile.info_cache.<dir>` with `name`, `user_name`, `gaia_name`, and
`profile.last_used`. The machine can hold many personal profiles
(`Default`, `Profile 1`…); which one is the signed-in one is not guessable —
check every `\<dir>\Network\Cookies`.

## 2. Read the cookie store (does a session exist?)

The cookie DB is SQLite at `<User Data>\<Profile>\Network\Cookies`.

- Locked while the browser runs. Read raw and copy: `open(db,'rb')` → write to
  temp → `sqlite3.connect(tmp)`; set `con.text_factory = bytes` (encrypted_value
  is binary and otherwise throws "Could not decode to UTF-8").
- `b"v10"` prefix = AES-256-GCM. Key = DPAPI-decrypt(base64(Local State →
  `os_crypt.encrypted_key`)[5:]) → 32 bytes. Layout: `v10` + 12-byte nonce +
  ciphertext+tag. DPAPI via `ctypes.windll.crypt32.CryptUnprotectData` (same
  user), AES via `cryptography.hazmat.primitives.ciphers.aead.AESGCM`.
- Chrome cookie DB v24 (≥130) prepends `SHA256(host_key)` (32 bytes) to the
  plaintext — strip 32 bytes from the decrypted value.
- `b"v20"` = app-bound. `os_crypt.app_bound_encrypted_key` is `APPB` + a blob
  wrapped by Chrome's elevation service; plain DPAPI-decrypt with or without
  entropy returns None. Treat v20 values as unreadable from Python: the cookie
  NAME still tells you a session exists, the value cannot be exported.
- Session cookie names worth grepping: `auth_token` (X), `_pinterest_sess`,
  `_gumroad_app_session`, `c_user`/`xs` (Facebook), `SID` (Google),
  `reddit_session`, `sid` (Medium).
- `_pinterest_sess` written today with `_auth=0` is the anonymous guest session
  Chrome creates on any visit — not a login.

Installer pitfall: a venv `python` with no `pip` module while `pip` points at
another interpreter silently installs nothing you can import. Install into a
folder instead: `<other python> -m pip install --target=<dir> <pkg>` and pass
`PYTHONPATH=<dir>` to the interpreter you run.

## 3. A copied profile loses v20 sessions — the trap

v20 cookies are bound to the original user-data-dir path. Launching Chrome on a
**copy** of the profile makes Chrome drop them: every v20 site shows signed out.
v10 cookies still decrypt in a copy. A directory junction (`New-Item -ItemType
Junction`) keeps the same path target, so v10 sessions (Google, Reddit, anything
with a `v10` value) load normally — that is the route to CDP on the real
profile (`references/cdp-profile-driving.md`); v20 sites may still drop.

So "signed out in my copy" is NOT "signed out in the user's browser". Only a
v10-decrypted session cookie with a plausible value proves a live session, and
an empty v10 result can still hide a live v20 session (Facebook, Gumroad, X on
recent Chrome are often v20). Say which one you actually checked before
reporting "no accounts are signed in".

## 4. The default-profile debugging restriction

Chrome 136+ ignores `--remote-debugging-port` when `--user-data-dir` is the
default path (trailing slash does not help) — the port simply never opens, and
`nohup … &` wrappers are refused by the terminal tool anyway; launch with
`background=true`. Edge behaves the same.

Consequence: a junctioned `--user-data-dir` gives CDP plus the v10 sessions;
v20 app-bound sites may read as signed out there.
- Real logins you need behind CDP → launch through the junction (v10 works).
- v20-bound site → drive the real browser with `computer_use` / UIA
  (`references/chromium-uia-page-driving.md`), no CDP.
- A copied dir opens the port but keeps only v10 sessions.

## 5. Reusing v10 cookies in the automation browser

- `cdp("Network.clearBrowserCookies")` FIRST. A stale guest cookie of the same
  name otherwise wins the request and the site keeps showing "Log in" even
  though `Network.getCookies` lists the session cookie.
- Then per cookie: `cdp("Network.setCookie", name=…, value=…, domain=".site.com",
  path=…, secure=True, httpOnly=…)`; verify with `Network.getCookies`.
- Related: `goto_url` + `wait_for_load`; `body.innerText` of Pinterest `/` can
  be empty until you hit `/ideas/` — do not read that as a block. Pinterest
  resource endpoints want a `csrftoken` header and still answer 403
  "Invalid Resource Request" to plain requests — use the UI.

## 6. Don't kill every browser on the machine

`taskkill /F /IM chrome.exe` / `Stop-Process -Name chrome -Force` also kills
other agents' debug instances and the user's own windows. Filter on the
CommandLine opened with your own `--user-data-dir`:
`Get-CimInstance Win32_Process -Filter "name='chrome.exe'"` → stop matching PIDs.
When done, relaunch the user's browser with `--restore-last-session` so their
tabs come back, and leave their profile's last-used profile unchanged.
