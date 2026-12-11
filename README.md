# E2MC

**Erster Mond Management Console** — a lightweight, AI-powered operating platform for creative production and business operations, built by Erster Mond.

> **Current development status: Stage 3 — Production Studio foundation (implemented). Stages 0–2 are accepted.**

## Vision

E2MC is planned to become a unified operating platform for creative production and business operations: creative operations, business operations, and shared platform capabilities such as AI-assisted workflows, orchestration, notifications and integrations.

Stage 0 proved the core promise: **turn a structured storyboard into two usable, verified videos.** Later stages build the Creative Studio around it: project management, scripting, storyboard editing and production setup.

## What actually works today

### Stage 0 media engine
- Local Python media pipeline CLI (`python -m e2mc <document.json>`).
- Deterministic sample documentary input: `examples/sample_doc.json`.
- Generates programmatic visuals (Pillow) and deterministic generated audio (WAV), renders with FFmpeg.
- Produces `exports/documentary_60s.mp4` (1920x1080) and `exports/short_vertical.mp4` (1080x1920).
- Verifies outputs with FFprobe (codec, dimensions, audio stream, duration, decodability).

### Stage 1 Creative Studio foundation
- FastAPI backend with SQLite persistence (projects, render jobs).
- Project management: create, list, open, rename, edit storyboard, archive, hard delete with safeguards.
- Render submission through the backend; the frontend never runs FFmpeg.
- Durable job records (ID, status, timestamps, outputs, errors) that survive a process restart; unfinished jobs are requeued on startup and resumed through Stage 0 checkpoints.
- Idempotent render submission (`Idempotency-Key` header or active-job deduplication).
- Media delivery of rendered MP4s via `/media`.
- Next.js dark-first UI: projects list and project detail with storyboard editor, render controls and job status.

### Stage 2 Script & Storyboard Studio
- Script entity per project with title, status, live word count and estimated narration duration, plus draft recovery.
- Structured scene management: add, edit, reorder, delete (with safeguards), import from script with preview (append/replace).
- All scene mutations preserve the Stage 0 storyboard invariants.

### Stage 3 Production Studio foundation
- Local image upload per project (validated format, size, dimensions; atomic storage under `data/projects/<id>/assets/`).
- Scene visual assignment with preview, replacement and removal; generated-visual fallback preserved.
- Production preflight derived from real render requirements: blocking errors and non-blocking warnings, shown in the UI and enforced by the backend on submission.
- Job configuration snapshot persisted with each job (outputs, scene count, duration, audio source, subtitles) and shown in job history.

## Planned capabilities (later stages, not yet implemented)

- Asset library, render profiles, audio/voice production, subtitle controls.
- AI-assisted script and storyboard workflows, multi-model orchestration.
- Business Operations: clients, leads, tasks, documents, reports.
- Commercial platform: multi-tenant, billing, self-hosting.

These are **planned**, not available.

## Technology stack

- Python 3.11+, FastAPI, SQLAlchemy, SQLite
- Next.js 16, React 19, TypeScript
- FFmpeg / FFprobe via `static-ffmpeg` (or a system install)
- Pillow, Matplotlib
- Pytest

## Installation

### Windows (PowerShell)
```powershell
py -3.11 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt -r api/requirements.txt
cd web
npm install
```

`requirements.txt` covers the Stage 0 media engine (including the FFmpeg binary via `static-ffmpeg`); `api/requirements.txt` covers the FastAPI service and its test tooling. A standalone FFmpeg installation is also supported (for example `winget install --id ffmpeg --accept-source-agreements --disable-interactivity -e`), provided `ffmpeg` and `ffprobe` are on `PATH`.

## Running

One-tap launcher (Windows) — starts backend and frontend together, opens the browser, and stops both on exit:
```powershell
.\E2MC.cmd          # or double-click it / E2MC.exe
```

If the frontend production build is missing or incomplete, the launcher runs `next build` in `web/` first and serves the result with `next start`; a failed build aborts startup before the backend starts. Use `.\E2MC.exe --dev` to force `next dev` instead.

Or run the services separately.

Backend (port 8000):
```powershell
$env:PATH = "<venv>\Lib\site-packages\static_ffmpeg\bin\win32;$env:PATH"  # if using static-ffmpeg
.venv\Scripts\python.exe -m uvicorn api.app.main:app --host 127.0.0.1 --port 8000
```

Frontend (port 3000):
```powershell
cd web
npm run dev
```

Then open http://localhost:3000.

Configuration is environment-based: `E2MC_DATA_DIR` (default `data/`), `E2MC_DATABASE_URL` (default SQLite in the data dir), `E2MC_CORS_ORIGINS`, `E2MC_MAX_REQUEST_BYTES` (default `12582912`, i.e. 12 MiB; covers the 10 MB per-file asset limit plus multipart overhead), and `NEXT_PUBLIC_API_URL` for the frontend.

Optional AI script assistance (Stage 5.1) is **disabled by default** and only activates when configured server-side:

```powershell
$env:E2MC_AI_ENABLED = "true"
$env:E2MC_AI_BASE_URL = "https://api.openai.com/v1"   # or a local OpenAI-compatible server, e.g. http://127.0.0.1:11434/v1
$env:E2MC_AI_API_KEY = "<server-side key; never NEXT_PUBLIC_*, never committed>"
$env:E2MC_AI_MODEL = "<model name>"
$env:E2MC_AI_TIMEOUT_SECONDS = "30"                  # 5-120, default 30
$env:E2MC_AI_TRANSCRIPTION_MODEL = "<optional; defaults to E2MC_AI_MODEL>"  # Stage 6.1 speech-to-text
$env:E2MC_MAX_SOURCE_BYTES = "2147483648"             # default 2 GiB max source video per upload
```

Source-video ingestion (Stage 6.1): upload a video you own or are authorized to process from the Production page ("Source videos"). The API streams the upload to disk under an aggregate cap (`E2MC_MAX_SOURCE_BYTES` plus 1 MiB of multipart overhead, enforced during receive), hashes and deduplicates it per project, then a background worker probes metadata, extracts audio, optionally transcribes via the configured provider (`POST {E2MC_AI_BASE_URL}/audio/transcriptions`; analysis still completes with transcript status "unavailable" when no transcriber is configured), detects scene boundaries at source frame rate, and stores a versioned analysis document. Source files are never served through the public `/media` route. Highlight detection (Stage 6.2) runs from the Production page's "Source videos" panel: after a source analysis completes, "Find highlights" ranks candidate moments from the transcript (deterministic component scores with optional validated AI title/rationale refinement when an AI provider is configured). Candidates are review suggestions. Clip generation (Stage 6.3): select one or more candidates in the same panel to render verified MP4 clips (H.264/AAC, original aspect) from the exact candidate timestamps; every clip is FFprobe- and decode-verified before it is published, and can be previewed or downloaded from the Production page.

Plain `http://` base URLs are accepted only for loopback hosts; remote providers require `https://` and an API key. When enabled, the Script page shows an AI draft panel: briefs/instructions and (for rewrite) script text are sent to the configured provider **only when you click "Draft with AI"**, and the returned proposal is editable in the normal editor — nothing is saved or approved automatically.

Request bodies are limited to the configured global maximum (HTTP 413 when exceeded). The limit is enforced on the declared `Content-Length` when present and on the actual received body bytes. The request body is buffered up to the configured limit before the application is invoked: requests within the limit are delivered to the app; oversized or incomplete requests are rejected with 413 and the app is not invoked. Asset uploads are additionally limited to 10 MB per file by the upload validator. A rejected streamed request may cause the server to close the connection because the body is not fully consumed.

## CLI usage
```powershell
python -m e2mc examples/sample_doc.json
```

## Testing
```powershell
.venv\Scripts\python.exe -m pytest tests api/tests -q
```

## Project structure

```
E2MC/
├── e2mc/          # Stage 0 media engine (CLI)
├── api/           # FastAPI backend (projects, scripts, scenes, assets, production, jobs)
│   ├── app/
│   └── tests/
├── web/           # Next.js Creative Studio UI
├── examples/      # Sample storyboard
├── tests/         # Stage 0 engine tests
├── data/          # Runtime data (SQLite DB, project media) - gitignored
└── exports/       # CLI render output - gitignored
```

## Security & reliability

- No secrets in repository. `.env` never committed. No credentials are exposed to the browser.
- Server-side validation for every project and storyboard write.
- Job state machine + checkpoints + atomic finalize for long-running renders.
- Media files are written to temp, verified, then atomically finalized.
- Archive is the default project removal; hard delete is explicit and blocked while jobs are active.
- **Supported deployment: one API/worker process per database.** Jobs are claimed atomically (`QUEUED → RUNNING`) and unfinished jobs are recovered on restart, but running multiple server processes against one database is not supported.

## Contributing

Follow `AGENTS.md` rules. Keep changes small and verified.

## License

Not yet decided. Do not assume a license.
