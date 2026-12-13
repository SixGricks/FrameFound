# Benchmarks (M8)

```bash
docker compose exec api python -m framefound.ops.benchmark
```

Measured against whatever the deployment actually holds — this hardware, this
storage, this catalogue. A figure from a laptop with warm caches would not tell
anyone anything useful.

Reported as p50/p95/max rather than averages, because an average hides the case
someone complains about. Search that is usually 40 ms and occasionally four
seconds is a slow search.

---

## Reference deployment

A 2012 Mac Pro 5,1 (Westmere Xeons, **no AVX**), 6 GB VM, media on an SMB share
measured at **5.2 MB/s**. Deliberately modest: if it is comfortable here it
will be comfortable anywhere.

| | |
|---|---|
| Assets | 15,774 (15,714 online) |
| Frames | 10,288 — 9,429 embedded |
| Derivatives ready | 31,204 |
| Transcripts | 88 |
| Located assets | 6,867 |

## Results — 2026-07-30

| Query | p50 | p95 | Notes |
|---|---|---|---|
| Browse page 1 (50, sorted) | 34.2 ms | 93.1 ms | |
| Asset count | 3.0 ms | 3.3 ms | drives pagination |
| Browse page 100 (offset 4950) | 57.6 ms | 68.0 ms | offset paging holds up at this depth |
| Filename search (ILIKE) | 3.6 ms | 11.5 ms | no trigram index; scales linearly |
| Transcript phrase search | 6.6 ms | 7.1 ms | |
| **Visual similarity (top 40)** | **2.8 ms** | **6.6 ms** | HNSW index |
| Load located assets | 32.1 ms | 85.3 ms | places clusters this in Python |
| Duplicate grouping | 18.1 ms | 23.4 ms | |

Budget is a 200 ms p95, which leaves room for the network and the browser
inside a sub-second page. Everything is comfortably inside it.

---

## What the first run found

Vector search was doing a **Sort over 9,235 rows instead of an HNSW index
scan** — 75 ms p50, and growing linearly with the library.

The diagnosis took a wrong turn worth recording. The plans initially suggested
`WHERE embedding IS NOT NULL` was blocking the index, because removing the
filter produced an index scan. That was a coincidence of ordering. The real
cause was **stale statistics**: 9,429 embeddings had arrived in one background
run, autovacuum had not caught up, and the planner mis-costed the index scan.
After `ANALYZE frames` the index is used *with* the filter in place, and the
partial index that appeared to fix it turned out to be unnecessary.

| | p50 | p95 |
|---|---|---|
| Before | 75.0 ms | 84.3 ms |
| After `ANALYZE` | **2.8 ms** | **6.6 ms** |

**27× faster**, from a statistics refresh.

This is the worst class of performance bug: it degrades linearly and nothing in
the application looks wrong. The fix is that the scanner now ANALYZEs the
bulk-growing tables on its existing five-minute maintenance tick, and the
benchmark warns — naming stale statistics as the likely cause — if the plan is
ever not an index scan again.

---

## Reading the results

**A single p95 spike is usually a transient — re-run before chasing it.** Seen
in practice: visual similarity reported a 843 ms p95 while the vision queue was
draining, then 6.6 ms on an immediate re-run with the same queue depth and
Postgres at 0% CPU. Twelve samples is enough to see a real tail and few enough
that one cold page-cache miss moves p95. Two consecutive runs disagreeing means
the number is noise; two agreeing means it is not.

## Shot analysis throughput — 2026-11-09

The motion pass (`analyze_motion`, framefound/processing/shots.py) decodes a
video's 1080p proxy at 320 px and runs the block phase correlation over every
frame. Measured on the reference VM with `python -m framefound.ops.shots
inspect`, in a container capped at **two cores**, beside the live workers:

| Source | Footage | Taken | Real time |
|---|---|---|---|
| 1080p proxies of three DJI 59.94 fps clips (Intel) | 78 s | 55 s | **1.42×** (1.28–1.53) |
| GELCO Brookside 4K 59.94 originals over SMB (validation only) | 317 s | 2,290 s | 0.14× |

From a proxy the analysis is faster than real time even at 60 fps; Brookside's
48 minutes of video would take about 35 minutes. From a 4K original it is
**decode-bound** — FFmpeg held both cores while Python sat at 8% waiting for
frames — which is why production never reads an original. The same 4K decode
is the cost of *making* the proxy, so for a library with proxies off (GELCO)
the proxies, not the analysis, set the pace: at the rate above, about 6–8 h
for Brookside and 12–16 h for Conestoga (95 min), an overnight job per
course with `ops.shots backfill --make-proxies`. On a desktop CPU (the
operator's PC) the pure analysis runs at about 135 frames a second.

Per clip the analysis writes a ~10 KB motion track, its windows (one row
each), and three 480 px stills per window.

## Known scaling limits

Honest about where this will bend first:

- **Filename search has no trigram index.** Linear in asset count; 3.6 ms at
  15k, so roughly 250 ms at 1M. Add `pg_trgm` when a library gets there.
- **Offset pagination** degrades with depth. Fine to page 100; keyset
  pagination would be needed for deep browsing of a very large library.
- **Places clusters on every request** in Python. 6,867 located assets load in
  32 ms and cluster in well under a second; above ~50k this wants persisting.
- **Tag suggestion scores every embedded frame** in one pass. ~4 seconds at 9k
  frames. Above ~100k this wants the same HNSW index the search uses.
- **SMB at 5.2 MB/s** is the binding constraint on anything that reads whole
  files — thumbnails of large TIFFs, full-content hashing, proxy transcodes.
  No amount of query tuning touches it.

## How long ingest takes

The benchmark above times searches and queries. How long each ingest stage
took on a batch of files is a second report, read from the times every job
records. In the web app it is **Manage → System → Ingest times**; from
Terminal:

```bash
framefound ops ingest_times --library GELCO --captured-on 2026-12-10
```

It changes nothing. [mac.md](mac.md) has the options.

**Before phase 2** (Mac mini, release `be4f073`, GELCO, shot 10 December
2026: 72 videos, 1 h 27 min of footage, and 11 stills):

| Stage (videos) | Median | 95th | Slowest | Total | Against footage |
| --- | --- | --- | --- | --- | --- |
| Reading file details | 1.7 s | 5.9 s | 12 s | 2 min 42 s | |
| Making thumbnails | 2.7 s | 8.5 s | 9.8 s | 3 min 54 s | |
| Making video proxies | 49 s | 2 min 57 s | 4 min 42 s | 1 h 22 min | 1.1x |
| Sampling frames | 5.1 s | 21 s | 34 s | 8 min 57 s | |
| Indexing for visual search | 0.4 s | 1.1 s | 2.3 s | 33 s | |
| Transcribing speech (30 files) | 26 s | 3 min 37 s | 3 min 55 s | 27 min 30 s | 2.4x |
| Analysing shot motion | 8.1 s | 45 s | 1 min 35 s | 16 min 51 s | 5.2x |
| Describing shots | 0.0 s | 0.2 s | 0.4 s | 5.2 s | |
| Catalogued to last stage done | 25 min 56 s | 1 h 07 min | | | |

Stills: details 0.9 s median, thumbnails 4.3 s, frames 0.1 s, visual index
0.3 s; catalogued to done 12 min 27 s median, 20 min 32 s at the 95th.

**After phase 2:** not taken. Nothing in the web app re-ingests a shoot,
so it waits for the next real one on the new release.

## Speech to text: Try it on a sample

Mac mini, 13 December 2026, release `cf6973a`. The sample was 31 seconds
that are mostly music, and the processor's time includes loading its
1.5 GB model, so read these as a first look only. Both are fixed in the
release after (a spoken sample; the load timed apart).

| Engine | Time | Against the clip | Memory |
| --- | --- | --- | --- |
| faster-whisper, built in (`base`) | 0.89 s | 34.8x | 0.63 GB (worker) |
| faster-whisper 1.2.1, `deepdml/faster-whisper-large-v3-turbo-ct2` | 145.9 s with the load | 0.21x | 2.33 GB (worker) |
| MLX Whisper 0.4.3, `mlx-community/whisper-large-v3-turbo-fp16` | failed to load | | |

## Speech to text on corrected clips

Which speech-to-text model is most accurate on this footage, and what it
costs in time and memory, is measured from the web app: **AI models →
Speech to text → Compare on your corrected clips**. There is no Terminal
command.

What it does:

1. Takes the three newest clips whose transcripts were corrected by hand
   and whose proxies are on this machine, and the first ten minutes of
   each.
2. Has each engine that can run now transcribe that sound, one clip at a
   time, with the library's glossary as hints and its replacements applied
   afterwards, as at ingest.
3. Counts the words each engine got wrong against the corrected words
   (substituted, left out, added; case and punctuation ignored), and
   records seconds of sound per second of work and the most memory held.

It changes no transcript. An engine that cannot run now is listed with the
reason.

Before comparing, open each of the three clips, press **Correct** above
the transcript, and read the first ten minutes against the sound,
correcting what is wrong. A transcript counts as
corrected once any word of it was, and the unchecked words are still the
first engine's, which flatters that engine.

A clip corrected once stays usable: when its transcript is made again
(**Listen again** on its page, or a redo), the corrected words are kept as
its reference. After a comparison, **Read what each engine wrote** shows
each engine's words under yours, which is how a name ("George E. Ley
Company", "Mallick", "Corey") is checked.

"Copy the table" on the page gives the table below. None has been recorded
yet: on the mini the comparison could not be run on 13 December (no screen
to correct on, and no MLX build that loaded).

| Engine | Word error rate | Words | Speed | Peak memory |
| --- | --- | --- | --- | --- |
| _not yet measured_ | | | | |

## Search models on your catalogue

Which model visual search should rest on is measured from the web app:
**AI models → Search → Compare search models on your catalogue**. There is
no Terminal command.

What it does:

1. Takes up to 1,000 files, one frame each: every file with an approved
   tag first, then the rest in a fixed order, so two runs use the same
   pictures until the catalogue changes.
2. Has the model in use and each installed search model prepare those
   pictures, one model at a time.
3. Searches each model's pictures for your approved tags (the tag's name
   is the search; the files carrying it are the right answers; a tag needs
   three files) and for up to 40 of the Looker's captions (the caption's
   own file is the right answer).
4. Reports the share of right answers in the first 10 and 20, the time for
   1,000 pictures, the memory held, and the size of the whole catalogue's
   index with that model.

Tags that began as a suggestion were proposed by the model in use, so
they favour it; tags somebody typed are counted apart and are the fairer
test. A caption has one right file, so its column is the harshest.

It changes nothing: no vector is stored and search keeps its model.

"Copy the table" on the page gives the table below. None has been
recorded yet: this has not been run on the Mac mini.

| Model | Typed tags, first 10 / 20 | Other tags, first 10 / 20 | Captions, first 10 / 20 | 1,000 pictures | Memory | Index |
| --- | --- | --- | --- | --- | --- | --- |
| _not yet measured_ | | | | | | |

## Re-running after a large import

Statistics are refreshed automatically, but if a scan has just added many
thousands of assets and something feels slow, the direct check is:

```bash
docker compose exec postgres psql -U framefound -d framefound -c "ANALYZE"
docker compose exec api python -m framefound.ops.benchmark
```
