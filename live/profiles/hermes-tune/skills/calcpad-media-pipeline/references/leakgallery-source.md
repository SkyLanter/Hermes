# LeakGallery source API

Public, token-light API behind the site. Everything below is what a bulk
harvest needs; the site pages are only used to mint the token.

## Endpoints

| Call | Returns |
|---|---|
| `GET https://api.leakgallery.com/profile/<model>` | `mediaCount`, `profile`, first 40 `medias` |
| `GET https://api.leakgallery.com/profile/<model>/<page>?type=All&sort=<MostRecent\|MostLiked\|MostViewed\|MostViewedWeek>&tag=` | 40 `medias` for that page |
| `GET https://api.leakgallery.com/media/<id>` | full record: `views_count`, `likes_count`, `dislikes_count`, `ratioLikes`, `caption_title`, `caption_description`, `duration`, `size`, `added`, `tags[]` |
| `GET https://api.leakgallery.com/media/<id>/thumb?format=json` | presigned URL for a stored thumb (needs a user session) |

**The page number is in the PATH.** `?page=`, `?offset=`, `?limit=` on the
profile route are ignored and always return page 1 — this is the single
easiest mistake to make, because the response looks fine and just repeats.

## Auth

Header `x-app-token: <token>`, where the token is embedded in the profile
page's state:

```bash
html=$(curl -sL -A "$UA" "https://leakgallery.com/<model>")
tok=$(printf '%s' "$html" | grep -oE '"APP_TOKEN":"[^"]+"' | head -1 | cut -d'"' -f4)
```

Error codes tell you which half is wrong: `MISSING_APP_TOKEN` (header absent)
vs `INVALID_APP_TOKEN` (value stale or malformed). The token is short-lived —
re-mint it when the API rejects one.

## Enumeration recipe

```
pages = ceil(mediaCount / 40)
for page in 1..pages:  GET /profile/<model>/<page>?type=All&sort=MostRecent&tag=
```

Dedupe by media `id` — pages overlap slightly at the boundaries.

## Rank

Rank is the 1-based position in a sorted listing, not a field on the item:
walk `sort=MostLiked` (best first) and `sort=MostViewed` separately and record
each media id's position in both. Positions are **per model**, so they are not
comparable across models.

## CDN paths

`file_path` in the manifest points at `cdn.leakgallery.com/<path>` and **is
the original file**. Resolutions vary per item (608x1080, 1920x1080,
1280x720, 832x464, 720x404, …) because they are the creator's own uploads.

- Thumbnails are separate objects suffixed `_580px.webp` or `_lgw_...webp`.
- There is **no higher-resolution variant**: `_1080p`, `_1440p`, `_2160p`,
  `_4k`, `_orig`, `_original`, `_source`, `_full`, `_master` all 404.
- A path that already ends `_720p.mp4` has no non-`_720p` twin.

So "get the highest resolution" means: take `file_path` as-is, and never
substitute a `_580px` object for a photo.

## Naming local files: never truncate, always give a numeric id

Two traps that silently lose media:

- **Never truncate a URL basename to build a filename.** Inside one gallery
  the first 48 characters are often identical (`...-NierAutomata-1`, `-2`,
  `-3`), so truncating makes several images share a name and each one
  overwrites the previous. 1,573 of cosplaytele's 3,468 images were destroyed
  this way. Use the whole basename.
- **The CalcPad uploader keys local files by the integer before the first
  `_`** (`stem.split("_", 1)[0]`), so a source whose files have no numeric id
  is invisible to it. Give such sources a synthetic id
  (`<postId * 1000 + index>`) and write a matching `tmp/meta_<model>.json`.
  `tools/lg_cosplaytele_rename.py` does this; `lg_cosplaytele_repair.py`
  re-fetches anything missing by using the `sourceUrl` each sidecar records.

**Always compare the file count against the manifest.** A count mismatch is
the only cheap signal that a naming collision ate files.

## The CDN ignores HTTP Range requests

`curl -C -` does **not** resume. The CDN answers with the whole body and
`curl` appends it to the existing partial, so the finished file is *larger*
than the source and silently corrupt — it still opens, it is just wrong.

- Always compare the downloaded size against the source `Content-Length`.
- A file bigger than the source means a botched resume: delete it and fetch it
  again from scratch, without `-C -`.
- 573 belledelphine files (2.7 GB) were damaged this way before it was
  caught. `C:\hermes\calcpad\tools\lg_repair.py <model>` re-fetches every
  mismatched file; `lg_pipeline.py` now does it inline.
- **Never resume when the expected size is unknown**: an unverifiable resume
  is exactly how the corruption slips through. `lg_pipeline.py` therefore
  treats a missing `tmp/sizes_<model>.json` as "download without size
  verification" and refuses to resume a partial file in that mode.

## Rate limiting

The API returns HTTP 429 under concurrent load. Discipline that works:

- **One metadata job at a time.** Two concurrent jobs lost ~30% of items
  before this was fixed; the failures looked like empty responses, not errors.
- Exponential backoff on 429 (cap the wait ~30 s). A 429 means "not yet",
  not "failed".
- Keep a **retry pass**: items that came back empty are re-queued at the end
  and only the ones still missing after retries count as failures.
- Downloads hit the CDN, not the API, so one download may run alongside one
  metadata job.
- **The throughput ceiling is the server's, not the worker's.** Measured on the
  same 48 ids: 8 workers -> 1.3 req/s, 16 workers -> 1.3 req/s. Raising the
  worker count buys nothing, so don't spend a session tuning it. Spend the time
  on the retry pass, the checkpoint, and running the CDN-bound download
  alongside — and budget a 15k-item model at roughly 3 hours of wall clock.

## The token mint is a network call too

`APP_TOKEN` is read out of the model's page, so minting it can fail the same
way any other request fails — the page comes back rate-limited, or returns a
stub with no token in its state. Retry the mint with backoff and return
`None` rather than raising: an exception raised from the token fetch inside
the per-item loop ends the whole run and loses every item not yet written.
A metadata pass over 15k items needs the same discipline as the download
itself — checkpoint partial results to disk every N items and resume from the
checkpoint, because a crash at 7,000/15,000 must not cost the 7,000.

The retry pass does NOT cover this: it re-queues items that came back EMPTY,
not a process that was killed by an exception.

## Dead ends

- `GET /media/list` returns 400 for every parameter shape tried — not the way in.
- `POST /search/advanced` works but is **not model-scoped** and returns ~24
  mixed results across creators; it cannot replace per-item calls.
- `sitemap.xml` returns 403 to plain clients.
- `/media/<id>` and `/aryminh/<id>` return 403 to plain clients; the canonical
  public form is `/aryminh/item-<id>`.
- Item permalinks are reconstructible as
  `/aryminh/<slugify(caption_title without the model prefix)>-<id>`; items with
  no `caption_title` need `/aryminh/item-<id>` instead.

## Big models: publish the top first

`lg_metadata.py <model> --top N` fetches the items the vault will actually show
FIRST (top N by MostLiked, top N by MostViewed, plus enough of each category to
cover the app's per-model cap), publishes the meta file every 1,000 items, and
keeps working through the rest for the local sidecars. On a 48k-item model the
naive order spends ~10 h of API calls before the first row reaches CalcPad;
with `--top` the vault is populated in minutes and the sidecars finish later.

Two traps this avoids:

- **A profile listing can contain ids that are NOT in the manifest.** The
  ranking walk and the enumeration are two separate walks of a site that
  changes between them (belledelphine: 24,703 ranked ids vs 24,694 in the
  manifest). Every id lookup against the manifest must be guarded, or the
  priority pass dies with a KeyError on an id it has never heard of.
- **`lg_finish.py` waits for the metadata JOB, not the meta FILE.** A `--top`
  run keeps going for hours after it has published, so the upload it triggers
  would start hours late. Use
  `lg_upload_queue.py <model> --wait-meta <model>=1200`, which waits for the
  FILE to hold enough rows and then uploads.

Also: the priority computation is worth unit-testing offline
(`priority_ids()` in `lg_metadata.py`) rather than discovering a typo through
a 16-minute rank walk that has to be repeated after every fix.