---
name: electronics-ebay-resell
description: "eBay reselling of new/open-box electronic components."
version: 1.0.0
author: Hermes Agent
license: MIT
platforms: [windows]
metadata:
  hermes:
    tags: [ebay, reselling, electronics, listing, inventory]
    category: productivity
    related_skills: [computer-use, stocks, product-price-monitor]
---

# Electronics eBay Resell

Turn a part number or a photo into a ready-to-click eBay draft for Boss's electronics
reselling. Workspace: `C:\Users\skyla\ElectronicsResell\`.

```
photos\inbox\    new photos waiting to be listed
photos\listed\   photos of items that are live
listings\        one <SKU>.md draft per item
inventory.xlsx   master sheet (sheet "Inventory")
```

Boss sells **brand new** electronic components: some sealed in the retail box, some
brand new without the original box. Platform is **eBay only**. He wants to be able to
sell immediately, so the goal of every run is: draft fully filled in eBay's create-listing
page, stopped before publish.

## Hard safety rules

- **Never type a password, 2FA code or card number.** If eBay asks for sign-in, stop and
  ask Boss to sign in (leave the sign-in page open for him).
- **Never click "List it" / publish / "Save and publish".** Stop at the review step.
  Saving an actual eBay *draft* is allowed only if Boss asked for a draft.
- Flag **counterfeit / grey-market risk** (suspiciously cheap stock, no label, mismatched
  branding) and **restricted items** (lithium batteries shipped alone, items eBay
  restricts) instead of listing them.
- **Ask Boss if the MPN is unclear** — never guess a part number. A wrong MPN is a
  guaranteed return and a defect on the account.
- Do not change Hermes config.yaml or the default model.

## Step 0 — what is in the inbox

List `photos\inbox\`. Group files into items (a folder per item, or a filename prefix such
as `ELEC-0004_*.jpg`). Give each new item the next free SKU from inventory.xlsx
(`ELEC-0001`, `ELEC-0002`, ...). One **SKU per physical item**.

## Step 1 — identify Brand + MPN

- Read the label photo with **vision** (`vision_analyze`) — the label or the silkscreen on
  the part carries the MPN; the barcode carries the UPC/EAN. Read both if present.
- Cross-check the part number on the web. The manufacturer datasheet page confirms the
  brand, the exact MPN suffix and the key electrical specs.
- If the photo is unreadable or the number is ambiguous, ask Boss with the specific photo
  and the candidate readings. Do not proceed on a guess.

## Step 2 — comps (what it actually sells for)

- eBay's Sold filter (`LH_Sold=1&LH_Complete=1`) no longer works headless and, since mid-2026,
  even signed-out browsers are pushed to sign-in; from this host `/sch/` returns a hard 403
  (direct nav, form submit, same-origin fetch, UA override, ebay.ca/co.uk, curl+cookies all
  fail). Get comps from a sold-listing index instead — `resellbot.com/ebay-sold-listings/?q=`
  (free 10 searches/day, ~40 comps each with dates) and
  `soldfetch.com/tools/ebay-sold-price-checker` (free 5/day, 10 rows + median/IQR). Budget the
  searches: they run out for the day, and one query per item class is enough because the rows
  repeat across products. If a real sold-list check is needed, use Boss's signed-in Edge via
  computer_use.
- Record **Comp Low / Comp High** as the interquartile-ish range of sold prices for the
  same condition (sealed vs open box are different markets — compare like with like).
- Ignore: listings with 0 sold, "for parts", multi-packs when Boss has a single unit,
  and obvious fakes priced at a fraction of the pack.
- Sanity-check against an authorized distributor (Digi-Key, Mouser) price — Boss's stock
  is new, so it should not price above new-distributor retail.
- Use `web_search` / `web_extract` for the non-eBay side; the browser tool for the eBay
  sold search when the page needs JS or login.

## Step 3 — condition mapping (never shade this)

| Reality | eBay condition | Wording |
|---|---|---|
| Factory sealed retail box | **New** | "Brand new, factory sealed." |
| Brand new, never used, no retail box | **Open box** | "Brand new, never used, without original retail box. Stored in anti-static/ESD packaging." |

A new part without its box is **Open box**, full stop — not "New", not "New (other)".
This is what keeps the account's condition accuracy clean.

## Step 4 — write the draft

**Title** (<= 80 chars, put the words buyers search first):
`<Brand> <MPN> <key spec> <type> - <Sealed|Open Box> New` — e.g.
`Texas Instruments SN74LS00N Quad 2-Input NAND Gate DIP-14 IC - Sealed New`.
Brand + MPN + one or two key specs + condition. No ALL CAPS, no "L@@K", no keyword spam.

**Item specifics**: Brand, MPN, Type, key electrical specs (voltage, current, package,
pin count, tolerance, frequency — whichever apply), Country of Origin, Features,
Condition. Fill every field eBay marks required, and the ones that matter for search.

**Description** — HTML-light, honest, short:

```
<h3>Brand New, Never Used</h3>
<p><b>Brand:</b> ... <b>MPN:</b> ...</p>
<ul><li>...</li></ul>
<p>Stored in anti-static/ESD packaging. Ships in 1 business day, tracked.</p>
<p>Returns: 30 days, buyer pays return shipping. Item must be returned unused in the
same packaging.</p>
```

Say what it is, what it fits, and how it ships. No fake "retail $199" anchors.

**Price**: start at the top of the sold range minus a small margin to sell fast, or at
`Comp High - $1` when stock is thin. Check the net: `Est. Net = Price - Shipping - Fees -
Cost` with fees at **13.25% + $0.30**. If net < 15% of cost, say so to Boss before drafting.

## Step 5 — persist the draft

1. `listings\<SKU>.md` — the full draft: SKU, brand, MPN, condition, title, specifics
   table, description HTML, price, comps, shipping, notes, photo filenames.
2. `inventory.xlsx` — **update the existing SKU row if present, never duplicate a SKU**.
   Fill MPN, Brand, Item Name, Condition, Qty, Cost, Comp Low/High, List Price, Shipping,
   eBay URL, Notes; set **Status = Draft**. The fee and net columns are live formulas —
   do not type over columns L and M.
   Use openpyxl (`py -3`, openpyxl 3.1.5 is installed) and keep the workbook's formatting:
   load, write cells, save.

## Step 6 — fill eBay's create-listing page, then stop

- Open `https://www.ebay.com/sl/prelist/suggest` (or `https://www.ebay.com/sl/sell`) in the
  browser and start a new listing: title, condition, photos, item specifics, price,
  shipping, returns, description.
- Upload the photos from `photos\inbox\`.
- **Stop at the final review screen. Do not click "List it".** Tell Boss: "Draft is filled
  in Edge, review and click List it."
- If the page asks for sign-in, or the account needs seller registration / payouts /
  ID verification, stop there and hand it to Boss (see "Browser reality" below).

## Step 7 — after Boss publishes

- Set Status = Listed and paste the live eBay URL into the inventory row.
- Move that item's photos from `photos\inbox\` to `photos\listed\`.
- On sale: Status = Sold.

## Browser reality (important on this machine)

- **Boss's signed-in browser is Microsoft Edge**, not Chrome. `browser_exec` (browser
  toolset, `cloud_provider: local`) drives its **own local Chromium profile**, headless —
  it is **not** Boss's signed-in Edge. It is fine for non-eBay lookups (distributor pages,
  datasheets, Google).
- **eBay blocks the headless browser**: `www.ebay.com/sh/ovw` lands on eBay's
  "Pardon Our Interruption" splash and then a CAPTCHA page. Do not burn turns fighting it
  and never try to solve the CAPTCHA — get comps from eBay's sold search in Boss's real
  Edge (computer_use) instead.
- The real "fill the listing for Boss and let him click List it" path is
  **computer_use** on the visible **Microsoft Edge** window Boss is signed into:
  `C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe`, Boss's normal Edge
  profile — directory `Default` (`%LOCALAPPDATA%\Microsoft\Edge\User Data\Default`, window
  title reads "Personal", signed in as skylanter164@gmail.com / Thang Tien Huynh). Launch it
  detached with
  `powershell Start-Process`, never in the foreground (a foreground launch blocks and
  gets killed with the terminal call, closing Edge). If Edge is already running, reuse the
  existing window — do not start a second instance with a different profile.
- eBay pages paint **white/blank for a few seconds** on first load in that Edge window;
  wait ~8 s and re-capture before concluding the page is broken.
- Never switch Edge to another profile or to InPrivate/guest for eBay — the sign-in lives
  in Boss's normal profile. If eBay shows a sign-in page, stop and let Boss sign in;
  never type his password.

## Inventory column map

A SKU · B MPN · C Brand · D Item Name · E Condition · F Qty · G Cost · H Comp Low ·
I Comp High · J List Price · K Shipping · L Est. eBay Fees (formula) ·
M Est. Net Profit (formula) · N Status · O eBay URL · P Notes
