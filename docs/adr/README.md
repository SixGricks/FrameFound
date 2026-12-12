# Architecture Decision Records

Format: [template.md](template.md). One decision per file, numbered, never
deleted — superseded ADRs are marked as such.

## Index

| # | Title | Status |
|---|---|---|
| [0001](0001-monorepo-single-server-image.md) | Monorepo with a single Python server image | Accepted |
| [0002](0002-fastapi-backend.md) | FastAPI + SQLAlchemy backend | Accepted |
| [0003](0003-postgres-pgvector.md) | PostgreSQL + pgvector as the only datastore for MVP | Accepted |
| [0004](0004-celery-redis-queue.md) | Celery + Redis for background jobs | Accepted |
| [0005](0005-caddy-reverse-proxy.md) | Caddy as default reverse proxy | Accepted |
| 0006 | Next.js App Router frontend | TODO(m6) |
| 0007 | FFmpeg/ExifTool media toolchain and subprocess sandboxing | TODO(m2) |
| 0008 | AI provider interfaces (ASR, embeddings, captions, OCR) | TODO(m4) |
| [0009](0009-local-auth-sessions.md) | Local auth with server-side sessions; OIDC deferred | Accepted |
| [0010](0010-file-identity.md) | File identity strategy (size + mtime + partial/full hash) | Accepted |
| 0011 | Hybrid search ranking via Reciprocal Rank Fusion | Implemented (search/ranking.py) |
| [0012](0012-signed-media-urls.md) | Signed short-lived media URLs | Accepted |
| 0013 | Remote access modes (Tailscale / DDNS+Caddy / Cloudflare Tunnel) | TODO(m7) |
| 0014 | Update & rollback strategy, release manifest | TODO(m8) |
| 0015 | Adobe panel technology (UXP vs CEP) — research first | TODO(m9) |
| [0016](0016-valkey-queue-store.md) | Valkey as the queue store image | Accepted |
| [0017](0017-onnx-embeddings.md) | ONNX Runtime for visual embeddings (no AVX required) | Accepted |
| 0018 | Privileged mount helper for UI-managed storage | TODO |
| [0019](0019-premiere-panel.md) | Premiere panel: FCP7 XML first, panel tokens | Accepted |
| [0020](0020-mcp-connector.md) | Claude as a client: MCP connector in the API, tag suggestions, one spend ledger and cap | Accepted |
| [0021](0021-proxy-pairing-and-selects.md) | Editing proxies paired, not catalogued; selects to Premiere as markers and a string-out | Accepted |
| [0022](0022-native-mac-install.md) | Native install on the Mac mini (launchd agents, movable proxy store, one-command migration); workers on another machine as an option | Accepted |
| [0023](0023-managed-model-runtimes.md) | Local AI models and the software that runs them managed from the UI (versioned runtimes, one model server, one gate, one lane) | Accepted |
| [0024](0024-compare-measures-agreement-not-quality.md) | Compare measures agreement with decisions already made, not quality (counts with their denominators, a frozen sample and truth, the owner decides) | Accepted |
| [0025](0025-capture-time-zones.md) | A capture time is placed by the file's own offset, else by what its camera is known to write, else as a wall clock in the library's time zone (rule kept on the asset; corrections by an ops tool that reports first) | Accepted |
| [0026](0026-one-rule-for-every-kind-of-model.md) | One publisher rule, one licence check and one memory gate for every kind of model (speech-to-text, search and text-to-speech join the Looker and Editor) | Proposed |
| [0027](0027-speech-to-text-engines.md) | Speech-to-text engines chosen in the UI; one transcript format; the graphics chip only when the memory budget has room | Proposed |
| [0028](0028-search-model-switch-over.md) | A new search model is filled in beside the old one and switched to when complete, with a way back | Proposed |
| [0029](0029-speaker-role-and-synthetic-audio.md) | A Speaker role for text-to-speech; generated audio is always marked synthetic; a cloned voice needs a stored consent note | Proposed |
