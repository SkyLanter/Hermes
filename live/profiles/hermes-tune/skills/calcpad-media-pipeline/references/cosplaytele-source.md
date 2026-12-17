# cosplaytele.com source (WordPress)

A second source domain for the CalcPad vault, with a completely different
toolchain from LeakGallery. Its content is galleries of photos in WordPress
posts; there are no videos in the categories seen so far.

## Enumerate via the REST API, not by scraping

```
GET https://cosplaytele.com/wp-json/wp/v2/categories?slug=<slug>
    -> id, count, name
GET https://cosplaytele.com/wp-json/wp/v2/posts?categories=<id>&per_page=100
    -> posts; headers x-wp-total, x-wp-totalpages
```

Each post's `content.rendered` holds the gallery. The **original, full
resolution** uploads are in there (there are no `-300x300` derivatives to
strip); images are ~1280x1600 at 120-150 KB. Collect the `<img src>` values,
dedupe, and map each to an index within its post.

## Category facts observed

- `okita-rinka` -> category id **277**, 73 posts, **3,468** images, 0 videos.

## Tooling

- `tools/lg_cosplaytele.py` enumerates and downloads a category, writing
  `tmp/manifest_cosplaytele.com_<category>.json` and a sidecar `.meta.json`
  per file (which carries the `sourceUrl` needed to re-fetch a lost file).
- `tools/lg_cosplaytele_rename.py` gives the files the numeric ids the
  CalcPad uploader expects and writes `tmp/meta_<category>.json`.
- `tools/lg_cosplaytele_repair.py` re-fetches anything whose local file went
  missing, using the `sourceUrl` in the sidecar, and rebuilds the meta file.
- Register the model in `tools/lg_paths.py` `SOURCE_DOMAINS` so it lands in
  `inbox\cosplaytele.com\<model>\` - the rule is one folder per domain with
  the model nested inside.

**Never truncate the basename** (see `references/leakgallery-source.md`,
"Naming local files"). The uploader keys local files by the integer before
the first `_`, and galleries have no per-image id, so a synthetic
`<postId * 1000 + index>` is needed.