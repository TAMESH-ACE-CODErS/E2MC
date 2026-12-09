# E2MC

**Erster Mond Management Console** — a lightweight, AI-powered operating platform for creative production and business operations, built by Erster Mond.

> **Current development status: Stage 0 — Standalone Media Engine (in development).**

## Vision

E2MC is planned to become a unified operating platform for creative production and business operations: creative operations, business operations, and shared platform capabilities such as AI-assisted workflows, orchestration, notifications and integrations.

Stage 0 is the only implementation stage authorized today. It proves the core promise: **turn a structured storyboard into two usable, verified videos.**

## What actually works today (Stage 0)

- Local Python media pipeline CLI (`python -m e2mc <document.json>`).
- Deterministic sample documentary input: `examples/sample_doc.json`.
- Generates programmatic visuals (Pillow) and deterministic generated audio (WAV), renders with FFmpeg.
- Produces `exports/documentary_60s.mp4` (1920x1080) and `exports/short_vertical.mp4` (1080x1920).
- Verifies outputs with FFprobe (codec, dimensions, audio stream, duration, file size, decodability).

## Planned capabilities (Stages 1–4, not yet implemented)

- Creative Studio: projects, script/storyboard, production, exports.
- Business Operations: clients, leads, tasks, documents, reports.
- Stage 3: unified automation, AI orchestration, agents, integrations, analytics.
- Stage 4: commercial platform: multi-tenant, billing, self-hosting.

These are **planned**, not available.

## Technology stack

- Python 3.11+
- FFmpeg / FFprobe
- Pillow, Matplotlib
- FFmpeg via robust local subprocess pipeline

## Installation

### Windows (PowerShell)
```powershell
python -m pip install -r requirements.txt
```

`requirements.txt` installs the Python dependencies plus the FFmpeg binary via `static-ffmpeg`. A standalone FFmpeg installation is also supported (for example `winget install --id ffmpeg --accept-source-agreements --disable-interactivity -e`), provided `ffmpeg` and `ffprobe` are on `PATH`.

## Usage
```powershell
python -m e2mc examples/sample_doc.json
```

## Testing
```powershell
python -m pytest tests/ -q
```

## Project structure

```
E2MC/
├── AGENTS.md
├── STAGE_0_BUILD_PROMPT.md
├── README.md
├── e2mc/
├── examples/
├── tests/
└── exports/
```

## Security & reliability

- No secrets in repository. `.env` never committed.
- Job state machine + checkpoints + atomic finalize for long-running renders.
- No silent overwrites.

## Contributing

Follow `AGENTS.md` rules. Keep changes small and verified.

## License

Not yet decided. Do not assume a license.
