# Live audit: route contracts and expected numbers

The structural checks are in SKILL.md ("Live end-to-end audit"). This file is the reference sheet for
what each route must answer, so a re-audit is a comparison and not a re-derivation. Counts below are the
observed production shape; only the *relationships* are invariants.

## Paging arithmetic

- `GET /api/items` limit is clamped: `DEFAULT_ITEM_LIMIT = 50`, `MIN_ITEM_LIMIT = 10`, `MAX_ITEM_LIMIT = 100`.
  Asking `limit=1` silently answers `limit: 10` — read the echoed `limit` in the body before doing
  `total / totalPages` maths, and compute the last page as `ceil(total / echoedLimit)`. A "page N is
  empty" finding is almost always this clamp, not a paging bug.
- `hasMore` is `start + limit < total`; it must be `false` on the last page and on any page past it.
- `GET /api/models` `limit` defaults to the whole set (capped by `MAX_MODEL_LIMIT`); `totalPages` there
  follows the requested limit, unlike items where the clamp is applied first.
- The hub feed pages client-side with `MODEL_FEED_PAGE_SIZE = 24` and asks the server for one page at a
  time: `/api/items?page=N&limit=24&includeModels=0&view=all|videos|photos&sort=<mode>&model=<name>`
  plus `category=video|photo` for the narrow tabs. The tab badges are whole-model totals, so a Videos
  tab that ends at exactly its badge count (Load more gone) is the paging pass, and a tab switch must
  fire `page=1` again.

## Route contracts worth asserting

| Route | Shape |
| --- | --- |
| `/api/items?limit=&page=` | `total`, `totalPages`, `hasMore`, `counts.{video,photo}`, `models`, `tags`; sums must satisfy `total == counts.video + counts.photo` |
| `/api/items?model=<name>` | per model: `total` and `counts` identical to the model row in `/api/models` |
| `/api/items?view=history` | sorted by `lastViewedAt`, carries `lastPositionSec` on played rows |
| `/api/items/duplicates` | `{ok, groups, count}` — 0 groups means no duplicate `sha256` |
| `/api/media/<id>/thumb` | `200 image/webp`, `cache-control: private, no-cache`, ETag; `if-none-match` → `304` |
| `/api/media/<id>/stream` | `Range: bytes=0-1023` → `206 video/mp4`, `accept-ranges: bytes`, `content-range: bytes 0-1023/<original size>`; no redirect, no resolution cap |
| `/api/history` | **DELETE only** (`GET`/`POST` → 405 by design); row-level progress is `POST /api/items/<id>/history` |
| `/api/collections` | `GET` list, `POST` create (201); item add `POST /collections/<id>/items`, rename `PATCH`, delete `DELETE` (item removal also accepts `?itemId=`) |
| `/api/storage` | slow on a cold instance — probe it alone; `{ok, r2Listed, r2Truncated, r2ListingSource, r2ListingAgeSec}` |

## Payload field names that read like the wrong one

- A collection row is `{id, name, itemIds, createdAt, updatedAt}` — membership is **`itemIds`**, not
  `items`. Reading `c.items` yields `[]` on a collection that really holds items and reads as a failed
  add. The add-item response body is likewise not the place to count: re-`GET /api/collections` and count
  `itemIds.length`.
- `/api/items` rows carry `r2ThumbKey` / `r2VideoKey` (relative keys, no host) and expose **no** `thumbUrl`
  — a probe for `item.thumbUrl` returning `null` is the expected shape, not a missing thumbnail.
- `/api/models` rows carry a `pinned` boolean that the hub never sets server-side (pins live in
  `localStorage`). Never treat it as the pin contract.
- `/api/media/<id>/stream?format=json` answers `{ok, url}` with a relative `/api/media/...` path.

## Payload hygiene

The whole JSON of `/api/items`, `/api/models` and `/api/collections` must not contain
`cloudflarestorage`, `X-Amz-Signature`, or any `https://` media address. A bearer-token answer carries no
media address at all; a session answer names only `/api/media/<id>/...`.

## Prod-write etiquette during an audit

Create at most a throwaway probe (a collection named for the audit), exercise the full CRUD round-trip,
then delete it and prove the cleanup with `GET /api/collections` → `{"ok":true,"collections":[]}` (or the
pre-audit count). Never touch a row, a rating, a tag or an existing collection to "test" a write path.

Browser-side writes count too: a hub pin lives in `localStorage`, so unpin it and re-read
`calcpad.modelHub.pins.v1` (`{"version":1,"pinned":[]}`) before you call the audit clean.
