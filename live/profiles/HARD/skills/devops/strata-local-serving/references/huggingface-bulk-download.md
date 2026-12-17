# Pulling 30 GB+ GGUF shards from Hugging Face

## One connection is throttled; parallel ranges are not

A single `curl -L` against `huggingface.co/<repo>/resolve/main/<path>` on this link measures ~1.4–3 MB/s and does not
speed up. Eight to twelve concurrent range requests reach the link ceiling (measured 10–15 MB/s, ~4x), and adding
more connections beyond that gives nothing — the cap is the link, not the server.

Recipe that works (stdlib only, resumable):

1. Read the pinned size and sha from the API, never from the download:
   `curl -sL https://huggingface.co/api/models/<repo>/tree/main/<folder>` → each entry has `size` and
   `lfs.oid` (the sha256 of the file).
2. Preallocate the file to its final size (`fh.truncate(size)`), then fetch 16 MiB ranges with a small thread pool,
   each writing at its own offset under a lock.
3. **Track completed chunks in a sidecar file** (`<file>.chunks`, one offset per line). A preallocated sparse file
   is full length from the start, so its size says nothing about what actually arrived — resume from the sidecar,
   not from `stat`.
4. Retry each chunk with backoff; a short read is an error, not a partial success.
5. Hash the finished file and compare with the LFS oid before using it. Print the digest either way — a mismatch is
   a re-download, not a warning.

If a sequential download was interrupted, keep its whole-chunk prefix instead of restarting: seed the sidecar with
`range(0, (prefix_bytes // CHUNK) * CHUNK, CHUNK)`. Verify hashes afterwards regardless.

## The lock that makes the engine say "cannot open"

A `curl -C -` (resume) that survives as an orphan keeps the destination **open for writing**. The file has the right
size and hashes fine from another process, but a loader opening it for mapping gets
`cannot open <path>` and dies. Symptoms and checks:

- The engine/loader reports `cannot open` on a file that `open(path,'rb').read(16)` reads fine.
- Prove it is a lock, not a permission problem:
  `[System.IO.File]::Open('<path>','Open','Read','None')` → *"being used by another process"*.

So: after every interrupted or superseded download, kill the **downloader process tree** (a shell wrapper restarts
its `curl` child, so killing only `curl` is not enough), re-hash the file, and only then start the engine. When a
first attempt is replaced by a better one, kill the old job before starting the new — two writers on one shard
corrupt or lock it while looking successful.
