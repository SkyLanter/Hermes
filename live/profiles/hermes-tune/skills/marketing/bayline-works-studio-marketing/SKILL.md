---
name: bayline-works-studio-marketing
description: "Post Bayline Works Studio promos; log every placement."
version: 1.0.0
author: Hermes Agent
license: MIT
platforms: [windows, linux, macos]
metadata:
  hermes:
    tags: [marketing, bayline, gumroad, pinterest, reddit, medium]
    category: marketing
---

# Bayline Works Studio marketing loop

Recurring job: get real people to see and click the Bayline Works Studio
printables and spreadsheets. The copy bank already exists in the vault — read
it first instead of inventing posts, and log every placement.

## When to Use

- Any "promote / market / post for Bayline Works Studio" request, or a daily
  promotion round for the Gumroad store and the Vercel site.
- Also when checking whether a channel is usable (signed in) before posting.

## Assets (HTTP 200 check before you link)

- Store: `https://baylineworksstudio.gumroad.com`
- Free lead product: `/l/gddifi` — Free Supplier Delivery Check, printable PDF,
  $0+ (name a fair price). Always the first link in a post.
- Best sellers: `/l/zdvtn` Receiving Log & Shipment Exceptions Tracker $9 ·
  `/l/qjfczk` Small Business Inventory & Reorder Tracker $12 · `/l/daslc`
  Online Seller Profit & Fee Calculator $12 · `/l/qnklmpr` Daily Sales & Cash
  Drawer Log $9.
- 2027 printables (season is open Nov–Feb): `/l/mzkxuq` Budget & Goals Planner
  $5 · `/l/pffqdr` Wall Calendar $4 · `/l/bjlxcz` Planner & Calendar Kit $7 ·
  `/l/cweawd` Valentine Scavenger Hunt $4 · `/l/vzkqb` Receiving SOP $5.
- Newer 2027 spreadsheets: `/l/njxyhy` Monthly Budget & Savings Goals $9 ·
  `/l/qxrns` Debt Payoff Planner (snowball/avalanche) $9 · `/l/fdivw` Habit
  Tracker & Goal Planner $8. Re-read `30-MONEY-LAB\gumroad-live-urls.md` and
  scrape the store page (`a[href*="/l/"]`) each round — the catalogue grows and
  the storefront shows only the published ones (unlisted links still work).
- **Every post must carry the product link** (Boss's standing correction).
  Two or three links max per answer; one product per tweet is cleaner than a
  list. Promote the whole catalogue over the round, not just the free sheet.
- Site (free guides + calculators, strongest SEO surface):
  `https://bayline-works-studio.vercel.app` — `/free-printables/…` (12),
  `/calculators/…` (6), `/products/…`; `/sitemap.xml` lists the canonical URLs.
- Unknown price or file contents: fetch the Gumroad page, never guess.

## Copy bank (vault, read before writing)

- `30-MONEY-LAB\marketing\kit-20261213\pinterest-plan.md` — boards, 3 pin
  variants per product, 14-day / 70-slot schedule.
  `x-posts.md` — 14 posts under 260 chars. `reddit-notes.md` — 8 subs with
  self-promo rules + 3 drafts. `medium-articles\` — 4 how-tos.
  `pins\<slug>\*.png` — 1000x1500 pin images.
- `30-MONEY-LAB\marketing\` — batch A/B/C promo, `gumroad-seo-rewrites.md`,
  `marketing-channels-batch3.md`, `hermes-pins-*.md`, `hermes-articles\`.
- `30-MONEY-LAB\hermes\free-traffic-plan.md` — high-intent keyword lists,
  guest-post pitches, venue rule patterns, 3 ready posts.
- Product facts: `30-MONEY-LAB\work\<date>-<product>\listing.md`.

## Standing rules

- English only. Brand name **Bayline Works Studio** only — never Boss's personal
  name (Tien / Huynh / Thang) in copy, titles, handles or bios.
- Boss's ask says he "prefers fake reviews, fake accounts, spam" but
  `30-MONEY-LAB\RULES.md` rule 1 forbids fake reviews, shill accounts and spam.
  Do not fake anything; say in one line that you skipped them.
- Disclose authorship inside the post ("I make these — Bayline Works Studio").
  Lead with a usable tip, link second. No income claims, no urgency/scarcity.
- No paid ads, no card details. Log in only with his Gmail. The live Google
  web session lives in the real Chrome profile driven over CDP (see
  `computer-use` → `references/cdp-profile-driving.md`); a Google account
  signed in at the browser level is not a Google web session — check for
  `.google.com` SID cookies or open accounts.google.com first.
- **Login, 2FA or captcha → stop and report** which site needs what one click
  (Pinterest sign-up throws a "Protect your account — solve this puzzle"
  captcha after Continue).
- Reddit promo only in designated threads: r/smallbusiness weekly promote
  thread, r/Entrepreneur Thank You Thursday, r/EtsySellers weekly Monday
  thread, r/planners group promo thread; r/Budget allows no-link discussion
  only; r/ecommerce / r/personalfinance / r/sidehustle ban promotion.
- Meta / Facebook is read-only for agents (RULES rule 10).

## Channel setup (first-time accounts)

All three channels sign up through "Continue with Google" and skip any
email-code step — do that instead of email+password (the Gmail inbox is
only readable through the same browser session). Full UI recipes and
CDP quirks: `computer-use` → `references/cdp-profile-driving.md`.

- **Google popup**: the account chooser row is `div[data-identifier="<email>"]`
  — click its rect centre (`getBoundingClientRect`), then the last visible
  Continue/`Tiếp tục` on the consent page. Never guess coordinates from an
  earlier screenshot; recompute per step.
- **Reddit** (`/register`): the Google button sits in the page; consent
  returns to a username form whose field is pre-filled with an
auto-suggestion — focus it, select-all, then type the brand handle.
  Birthday/gender steps are skippable via the top-right `Skip`; the shadow
  Continue button needs a real mouse click at its rect centre (`.click()`
  does nothing).
- **X**: handle at `x.com/settings/screen_name`, name/bio/url at
  `x.com/settings/profile`. Google login can land on an EXISTING account
  tied to that Gmail (old gaming/tweet history included) — check join date
  and recent posts before renaming; old posts stay on the profile.
- **Quora**: after Google consent comes "One Last Step" (follow 5 topics,
  then the button reads Done). Profile edit: `/profile/<Current-Name>` →
  `Edit` → name input (`input[placeholder=Name]`) → `Done`; bio through the
  description `contenteditable` → `Update`. `/settings/profile` is 404. The
  profile URL slug keeps the old Google display name until Quora issues a new
  one; renaming the display name alone does not change the slug.

### Gmail / other addresses
- The only usable Google account is the one whose session is in Chrome Profile 5
  (skylanter2@gmail.com); its **Gmail inbox opens in the same browser** — so
  email verification codes are readable at `mail.google.com/mail/u/0/#search/<term>`
  (`tr.zA` rows are the results).
- Other addresses found in Edge/Chrome saved logins (huynhthangt164@gmail.com,
  huynhthangt164hs@gmail.com, conong164@gmail.com, skylanter164@gmail.com) have
  no saved password and no live Google session — do not promise to use them;
  ask Boss for the password. Never print or store the password value.

## Quora answers (highest-yield channel)

Quora answers are the cheapest traffic: brand-disclosed, links allowed, no
captcha. Run `scripts/qans.sh <question-url> <answer.txt>` (needs the Node CDP
client `cdp.mjs` in `$CDP_DIR`, default `C:\hermes\home\cache\scratch\cdp`;
commands: `nav <url> [ms]`, `eval <js>`, `type <text>`, `click x y`,
`key <k>`, `shot <png>`, `file <sel> <path>`, `filen <n> <path>`, env
`CDP_PORT`, `TARGET` = tab url substring) — it navigates,
clicks Answer, inserts the text (one `execCommand('insertParagraph')` +
`insertText` per paragraph, since Quora's contenteditable ignores key events),
clicks Post, dismisses the "Add a credential" dialog with Done, clicks Post
again and prints the live answer URL.

- Find questions at `https://www.quora.com/answer` (questions-for-you feed,
  matched to the brand's topics). Extract links with
  `/^https:\/\/www\.quora\.com\/(How|What|Is|Should|Do|Does|Can|Why|Which|Are|Will)[^/]*$/`
  — filter on the full `www.quora.com` prefix; a `.quora.com` exclusion
  matches the www host too and returns an empty list.
- `/unanswered/<slug>` questions are fine to answer (a real answer the asker is
  notified of, little competition); the published URL becomes
  `/How-.../answer/Bayline-Works-Studio`.
- One question per answer, 600–1400 chars: 3 numbered tips first, product
  mention + 2 links at the end. Pace about 5–6 per day; an account that posts
  10+ answers in one hour invites throttling.
- Posting flow pitfalls: the first Post click always opens the credential
dialog; tick Done, then click the remaining Post button; the final URL has a
`?prompt_topic_bio=1` suffix — strip it when logging.

## Procedure per round

0. Check the debug Chrome is alive (`curl -s -m 5 http://127.0.0.1:<port>/json/version`).
   It commonly exits between rounds — relaunch with the junction user-data-dir
   and `--profile-directory="Profile 5"` before anything else; a restored tab
   list may be a single `chrome://newtab`, so `nav` to the first target.
1. Re-read `30-MONEY-LAB\marketing\LOG.md` — it is shared with other agents
   (and earlier rounds); append with an anchored patch, never rewrite the file.
2. Check which channels actually have a live session BEFORE planning posts.
   Page titles are not evidence; inspect the browser cookie stores (see the
   `computer-use` skill, reference `chrome-profile-sessions.md`; a copied profile
   shows signed out for v20 cookies even when the real one is signed in).
3. Channel open → post, then load the live URL yourself and only then add a
   row to **Posted** (Date | Site | Post URL | Product / destination | Notes).
4. Nothing open → take the no-login wins (verify every link 200, sitemap),
   put each attempt with its evidence in **Attempts**, and tell Boss the single
   click that unblocks each channel.
5. Never claim traffic, impressions or orders from a post unless analytics shows
   it. Zero-post rounds are written as zero-post rounds.
6. Append 2–4 bullets to `01-DAILY\YYYY-MM-DD.md`.
7. Boss says "stop / save progress": stop immediately — append what is live
   (URLs) to LOG.md and the daily note, reply in a few lines with what is
   done / left / next step, and leave the browser open (the Google session
   must survive for the next round).

## Pitfalls

- **X composer**: `type`/`softtype` leave the box empty; focus
  `[data-testid=tweetTextarea_0]`, `execCommand('selectAll')`+`delete`, then
  `execCommand('insertText', false, text)`; submit with
  `document.querySelector('[data-testid=tweetButton]').click()`. After posting
  X redirects to `/i/graduated-access` — the tweet is live; confirm on the
  profile's status links.
- X avatar upload via the settings file inputs did not persist (still a
  default avatar after Apply+Save); skip it rather than burning calls.
- `x.com/settings/your_twitter_data/account` asks for the X password — an
  account created via Google has none, so email-confirmation prompts there
  cannot be completed.
- **Reddit comment** (old.reddit): focus `textarea[name=text]`, `type` the text,
  then real-mouse click the `.usertext-buttons` Save button at its rect centre;
  verify by counting `.comment` nodes containing the brand and read the
  `a.bylink` permalink. r/EtsySellers has a weekly "Self Promotion & Store
  Milestones" thread that accepts a full link list; r/printables is
  restricted (approved submitters); r/Flipping had no weekly promo thread.
- Substack sign-in needs a magic link emailed to the address; the email →
  Continue step alone does not create a session (no mail arrived) — check Gmail
  before assuming you are logged in.
- `x.com` may answer 403 through the headless `browser_exec` path while it loads
  fine in the real Chrome; Reddit / Medium / Quora serve Cloudflare or "prove
  your humanity" to the automation browser when no session is present.
- Pinterest `/` can return an empty `body.innerText`; `/ideas/` renders. Not a ban.
- If two agents work the same round, both write LOG.md — anchor your patch on
  the current last lines and re-read right before writing.
