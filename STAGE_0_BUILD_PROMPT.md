# STAGE_0_BUILD_PROMPT.md — Executable Stage 0 Instructions

## Objective
Transform `examples/sample_doc.json` into:
- `exports/documentary_60s.mp4` — 1920x1080, H.264 + AAC audio, non-zero duration
- `exports/short_vertical.mp4` — 1080x1920, H.264 + AAC audio, non-zero duration

## Setup (Windows, PowerShell)
1. `python -m pip install -r requirements.txt` (installs Python dependencies plus the FFmpeg binary via `static-ffmpeg`).
2. Alternatively: `winget install --id ffmpeg --accept-source-agreements --disable-interactivity -e`.
3. Ensure `ffmpeg` and `ffprobe` are available.

## Commands
- Render: `python -m e2mc examples/sample_doc.json`
- Test: `python -m pytest tests/ -q`

## Acceptance (Stage 0 must pass all)
1. Valid storyboard input → renders both outputs.
2. Invalid storyboard input → rejected, no output written.
3. Missing audio → error path.
4. Missing image → error path.
5. Invalid file path → error path.
6. FFmpeg unavailable → graceful error.
7. Interrupted rendering → resume from checkpoint, no corruption.
8. Resume from checkpoint → completed outputs valid.
9. Duplicate render request → idempotent.
10. Corrupted/incomplete output → not marked COMPLETED.
11. Insufficient disk space → best-effort handling.
12. FFprobe verification (codec, W/H, audio, duration, size, decodability).

## Out of scope for Stage 0
Auth, web dashboard, PostgreSQL, Redis, FastAPI, Next.js, AI, billing, multi-tenancy, accounting.

## Done criteria
Both outputs exist, pass FFprobe + decode validation, non-zero duration, correct dimensions.
