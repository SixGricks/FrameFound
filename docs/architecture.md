# FrameFound Architecture

Status: Milestone 0 draft. Decisions with lasting consequences are recorded as
[ADRs](adr/); this document is the map.

## Design principles (non-negotiable)

1. **Originals in place** — media is indexed where it lives (NAS/SMB/NFS/local),
   mounted read-only. All generated files go to an app-managed data directory.
   One thing is written into a library, and only when it is asked for: a
   timeline built for Claude goes into the library's output folder as a new
   file, where the library can be written to and the token has **Allow
   export** ([storage.md](storage.md#timelines-in-a-library)). No original is touched.
2. **Rebuildable** — the database is a cache of truth derived from originals +
   sidecars. Losing it is an inconvenience, not a catastrophe.
3. **Local-first** — all AI runs locally by default; cloud providers are
   opt-in plugins with explicit disclosure.
4. **One application** — many containers, one install, one admin UI. Users never
   see Postgres, Redis, Celery, or FFmpeg terminology.
5. **Secure by default** — no default passwords, no exposed internal ports,
   authorization on every byte served.

## System architecture

```mermaid
flowchart LR
    subgraph clients["Clients"]
        B["Browser (web UI)"]
        PP["Premiere / Lightroom panels"]
        CL["Claude (MCP connector, /api/mcp)"]
    end

    subgraph edge["Edge (only published ports)"]
        C["Caddy\nreverse proxy + auto HTTPS"]
        CT["cloudflared (optional)"]
    end

    subgraph app["Application containers (internal network)"]
        W["web\nNext.js"]
        A["api\nFastAPI"]
        WK["worker\nCelery: metadata, thumbs, proxies"]
        WAI["worker-ai\nCelery: transcribe, vision, OCR"]
        SC["scanner\nwatchdog + hot folders + reconciliation"]
        BE["scheduler\nCelery beat"]
        DD["ddns (optional)"]
    end

    subgraph data["Data plane (internal network)"]
        PG[("PostgreSQL 16\n+ pgvector")]
        R[("Redis 7\nqueue + cache")]
        DV[/"derived-data volume\nthumbs, proxies, transcripts, models"/]
    end

    subgraph nas["Original media (read-only mounts)"]
        M[/"NAS / SMB / NFS / local"/]
    end

    B --> C
    PP -.-> C
    CL -.->|"panel token"| C
    CT -.-> C
    C --> W
    C -->|"/api/*"| A
    W -->|SSR| A
    A --> PG & R & DV
    WK & WAI --> PG & R & DV
    WK & WAI -->|read-only| M
    SC -->|read-only| M
    SC --> PG & R
    BE --> R
    DD -.->|DNS updates| Internet(("DNS provider"))
```

Key properties:

- **Only Caddy publishes ports** (80/443). Postgres, Redis, API, and workers are
  reachable solely on the internal Docker network.
- **One server image, many entrypoints** — `api`, `worker`, `worker-ai`,
  `scanner`, `scheduler`, `ddns` are the same Python image with different
  commands ([ADR-0001](adr/0001-monorepo-single-server-image.md)).
- **Derived data is relocatable** — the DB stores paths relative to the data
  volume, never absolute host paths.

## Processing pipeline

```mermaid
flowchart TD
    D[DISCOVERED\nscanner finds file] --> S[STABILIZING\nsize+mtime unchanged for N s,\nreadable, optional checksum]
    S --> ID[IDENTIFIED\nsize + mtime + partial hash;\nfull hash if needed → dedupe]
    ID --> META[METADATA_EXTRACTED\nffprobe / ExifTool / Pillow]
    META --> TH[THUMBNAIL_CREATED\nimage preview / video poster]
    TH --> IX1[SEARCH_INDEXED\nfilename + metadata searchable NOW]

    META -->|video/audio| PX[PROXY_CREATED\nFFmpeg 1080p H.264]
    PX --> AU[AUDIO_EXTRACTED]
    AU --> TR[TRANSCRIBED\nfaster-whisper,\ntimestamped segments, SRT/VTT]
    TR --> IX2[transcript indexed\nFTS + embeddings]

    META -->|video| SD[SCENES_DETECTED\nkeyframes + scene changes + interval]
    SD --> FR[frame sampling]
    META -->|image| FR
    FR --> EMB[VISUAL_EMBEDDINGS_CREATED\nOpenCLIP]
    FR --> OCR[OCR_COMPLETED\noptional per profile]
    EMB --> IX3[vectors indexed]
    OCR --> IX3

    IX1 & IX2 & IX3 --> RDY[READY]

    style RDY fill:#2d6a4f,color:#fff
```

Pipeline rules:

- Stages are **independent Celery tasks**; an optional-stage failure (e.g.
  transcription) degrades the asset, never blocks it. Filename/metadata search
  works minutes after discovery; AI enrichment streams in afterward.
- Every task is **idempotent** (keyed on asset id + stage + model version) and
  **resumable** — restart-safe by construction.
- **Processing profiles** (photo / standard video / sermon / drone) select which
  stages run and with what parameters.
- Model + version recorded on every AI output so assets can be selectively
  reprocessed when models change.
- **A damaged file stops at metadata.** A file that is empty, cut short, has
  no index a player needs, or is not readable as the kind its name says is
  catalogued with the reason (`assets.damaged`, status `damaged`)
  (`processing/integrity.py`). Every stage skips it except the metadata
  stage and the content hash check (`verify_content_hash`). A fresh copy
  over the same name is read again. **Reprocess** clears the mark only
  when the file could be read at that moment and nothing is wrong with
  it; if the share or ffprobe fails then, the file stays damaged. A
  damaged editing proxy is never paired with its original, and nothing is
  decoded from it.
- **A job finds its file when it runs.** A task takes the path from the
  asset when it starts. If the file is not there, the worker looks through
  the same library for a file of that name with the same size and partial
  hash (what the scanner means by "the same file", ADR-0010) before the
  asset is called missing (`scanner/relocate.py`). One search stops after
  20 seconds or 3,000 folders, whichever comes first. A renamed file is
  left to the next scan. A stage that was skipped because the file was
  not reachable is queued again when the row is bound to its new path, by
  a scan, the watch queue or a later job (`relocate.stages_queued_again`
  in the log). That covers the proxy stage, which no sweep queues, so
  **Reprocess** is not needed after such a move.
- **A failing stage is said out loud.** Five files failing in a row, or more
  than half of at least ten in 24 hours, makes a stage "failing"
  (`processing/health.py`). A retry of a file that had already failed
  before the stage last worked does not count towards "in a row". Each
  stage is judged for each library as well as over all, and thumbnails
  for each kind of file, and the alert names the part ("Transcribing
  speech is failing in GELCO"); there is one alert for a stage at most.
  The web app shows it at the top of every page and on Processing; Claude
  sees it in `overview` and `processing_status`.

## How new files are noticed

Four routes, and they end in the same place: the stability gate
(STABILIZING above), then the one piece of code that catalogues a file.
None of them changes a file.

| Route | When | What it reads |
|---|---|---|
| Scheduled scan | each library's own interval; a library with none is scanned only when asked | the whole library |
| **Scan now**, `POST /libraries/{id}/scan`, Claude's `scan` tool | when asked | the whole library, or one folder and what is under it |
| Hot folders | every 180 seconds (`FRAMEFOUND_HOT_FOLDER_SECONDS`, held between 120 and 240), also between the batches of a scan that is running | a listing of the folders the library names, **To Sort** unless changed; no file is opened |
| Watcher | when the operating system reports a change, for a library with the watcher switched on | the path reported |

The watcher (watchdog: FSEvents on macOS, inotify on Linux) hears what
went through the server's own kernel. A shoot copied onto the NAS from
another computer does not, and neither system promises to report it. On
10 December 2026, 142 files copied into `To Sort` that way were not seen
until somebody pressed Scan now; whether that library's watcher was even
switched on is not settled ([roadmap.md](roadmap.md)). So the hot folders
are listed on a timer whatever the watcher says, and what the catalogue
does not hold, or holds with another size or date, is offered to the
gate. Of a hot folder with more than 5,000 files the first 5,000 are
listed and the rest wait for the scheduled scan (`hot.folder_problem` in
the log), so a library root named by mistake cannot become a walk of the
share every three minutes. A hot folder that cannot be entered or listed
is skipped, logged once (`hot.folder_problem`) and once more when it is
right again (`hot.folder_ok`); the other folders and libraries are still
listed.

The interval stops at 240 seconds so that five minutes holds: the worst
case is about the interval plus three turns of the scanner loop (each a
5-second sleep plus its work), and during a whole-library scan the
interval plus 10 seconds plus one batch of the scan.

The gate: a file is catalogued only once its size and date have stopped
changing, so a copy still running is never read. A scan takes a file
untouched for 60 seconds. A newer one it hands to the watch queue, which
looks every few seconds; it is not left for the next scan. That holds in
any folder, for a folder's scan and a scheduled scan alike, and the scan
row counts such files (`files_deferred`). The watch queue, which the
watcher and the hot folders also feed, looks twice and wants 10 quiet
seconds. An **empty file** is given
300 seconds, because some tools put one down before they write; one still
empty after that is what a failed copy left, and it is catalogued as
damaged (`scan.zero_length` in the log) so that somebody is told.

A file dated ahead of the server's clock (a camera clock running fast) is
catalogued on two unchanged looks like any other
(`stability.dated_ahead_of_clock` in the log); an empty one dated ahead
still waits until the clock has passed its date by five minutes. One
limit of the gate: a copy that sets the file's full length first and then
stalls for more than ten seconds can be catalogued part-written. When the
copy ends the file's date changes, so the next hot-folder pass or scan
reads it again and any "damaged" mark is dropped.

A scan that hits an error ends `failed` with the reason and "Scan again
to carry on"; no scan is left `running`, and the scanner needs no restart
(`scan.crashed`, `scan.abandoned` in the log).

## Search architecture (MVP)

Single PostgreSQL instance handles all three retrieval modes
([ADR-0003](adr/0003-postgres-pgvector.md)):

1. **Exact/quoted** — trigram + `tsquery` phrase match over filenames, transcripts, captions, OCR, tags.
2. **Full-text relevance** — `tsvector` + `ts_rank` across all text surfaces.
3. **Semantic** — pgvector HNSW cosine search over CLIP image/frame embeddings
   and text-embedding transcript segments.

Hybrid ranking merges the three result sets with **Reciprocal Rank Fusion**
(weights configurable later). A `SearchBackend` interface isolates this so
OpenSearch can be added post-1.0 without touching callers.

## Technology stack (summary — details in ADRs)

| Layer | Choice | ADR |
|---|---|---|
| Backend | Python 3.12, FastAPI, SQLAlchemy 2 + Alembic, Pydantic v2 | 0002 |
| Frontend | Next.js (App Router), TypeScript strict, Tailwind + shadcn/ui, TanStack Query | 0006 |
| Database | PostgreSQL 16 + pgvector (single store: relational + FTS + vectors) | 0003 |
| Queue | Redis 7 + Celery (beat for schedules) | 0004 |
| Media | FFmpeg/FFprobe, ExifTool, Pillow, PySceneDetect | 0007 |
| ASR | faster-whisper behind a `TranscriptionProvider` interface | 0008 |
| Vision | OpenCLIP behind an `EmbeddingProvider` interface | 0008 |
| Reverse proxy | Caddy 2 (automatic HTTPS) | 0005 |
| Auth | Local accounts, argon2id, server-side sessions, TOTP later; OIDC post-MVP | 0009 |

## Repository layout

```
apps/
  server/                 # ONE Python package: framefound
    framefound/
      main.py             # FastAPI app factory
      config.py           # pydantic-settings, env-driven
      api/v1/             # versioned routes
      db/                 # models, session, Alembic migrations
      worker.py           # Celery app + task registration
      scanner/            # watcher + reconciliation + stability
      processing/         # ffmpeg/exiftool wrappers, profiles
      ai/                 # provider interfaces + local implementations
      search/             # SearchBackend interface + Postgres impl
      auth/               # sessions, password hashing, rate limits
      ddns.py             # DDNS sidecar entrypoint
    tests/
  web/                    # Next.js frontend
  adobe-panel/            # future; research notes only for now
infrastructure/
  caddy/  scripts/  proxmox/
docs/
fixtures/                 # small redistributable test media (planned)
```

Deviation from the original brief's layout — `services/{scanner,transcriber,vision,proxy-generator}`
as separate codebases and a `packages/` tree — is deliberate: those services share 90% of their
dependencies (DB models, config, media probing) and would each need their own image, CI lane, and
release coordination. One package + queue-segregated workers gives the same runtime isolation with
a fraction of the maintenance. `packages/` gets reintroduced only when a second consumer actually
exists (the Adobe panel will consume the HTTP API, not Python packages).
