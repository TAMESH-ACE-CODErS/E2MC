# E2MC

**Erster Mond Management Console** — a lightweight, AI-powered operating platform for creative production and business operations, built by Erster Mond.

> **Current development status: Stage 1 — Creative Studio foundation (in development). Stage 0 is frozen.**

## Vision

E2MC is planned to become a unified operating platform for creative production and business operations: creative operations, business operations, and shared platform capabilities such as AI-assisted workflows, orchestration, notifications and integrations.

Stage 0 proved the core promise: **turn a structured storyboard into two usable, verified videos.** Stage 1 begins the Creative Studio: a web application for managing projects and rendering them through the Stage 0 engine.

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

## Planned capabilities (Stages 1–4, not yet implemented)

- Script & Storyboard studio, Production pipeline, Exports area.
- Business Operations: clients, leads, tasks, documents, reports.
- Stage 3: unified automation, AI orchestration, agents, integrations, analytics.
- Stage 4: commercial platform: multi-tenant, billing, self-hosting.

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
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe -m pip install fastapi uvicorn sqlalchemy httpx
cd web
npm install
```

`requirements.txt` installs the Python dependencies plus the FFmpeg binary via `static-ffmpeg`. A standalone FFmpeg installation is also supported (for example `winget install --id ffmpeg --accept-source-agreements --disable-interactivity -e`), provided `ffmpeg` and `ffprobe` are on `PATH`.

## Running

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

Configuration is environment-based: `E2MC_DATA_DIR` (default `data/`), `E2MC_DATABASE_URL` (default SQLite in the data dir), `E2MC_CORS_ORIGINS`, and `NEXT_PUBLIC_API_URL` for the frontend.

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
├── api/           # FastAPI backend (projects, jobs, media)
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
