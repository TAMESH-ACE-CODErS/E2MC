# AGENTS.md — E2MC Engineering Rules

## Mission
E2MC (Erster Mond Management Console). Stage 0 (media engine) is frozen; the Creative Studio (Stages 1-3) is implemented.

## Permanent rules
1. Working software > extensive documentation. Docs follow code, not the other way around.
2. Small, independently testable vertical slices. No big-bang builds.
3. No unnecessary abstraction / premature enterprise architecture.
4. No empty modules, no fake functionality, no fake AI, no misleading progress indicators.
5. Never claim working software without executing the relevant verification.
6. Preserve user data; never silently overwrite or delete user work.
7. Long-running operations need a recovery strategy: job states, checkpoints, atomic finalize.
8. Prefer free / open-source / locally executable tools; keep providers replaceable.
9. Windows-first: pathlib, robust subprocess handling, no Linux path assumptions, escape FFmpeg filters; document PowerShell commands.
10. Design future extensibility without implementing future complexity prematurely.

## Stage gates
- Stage 0 acceptance: `STAGE_0_BUILD_PROMPT.md` (frozen).
- Stages 1-3 are implemented: Creative Studio, Script & Storyboard Studio, Production Studio foundation.
- Next stages (asset library, render profiles, AI assistance, business operations, multi-user) require explicit approval.

## Stack
- Python 3.11+; FastAPI + SQLAlchemy + SQLite for the API; Next.js + React + TypeScript in `web/`.
- Keep `e2mc/` as the only rendering implementation; the API wraps it.
- Dependencies: `requirements.txt` (engine) and `api/requirements.txt` (service).
- Tests: pytest. Run `.venv\Scripts\python.exe -m pytest tests api/tests -q`.
- CLI entry: `python -m e2mc <document.json>`.
- API: `.venv\Scripts\python.exe -m uvicorn api.app.main:app --port 8000`; Web: `cd web; npm run dev`.
- FFmpeg must be resolvable; never mark a render COMPLETED without FFprobe validation.

## Data & secrets
- No secrets in repo. `.env` never committed. Never expose secrets to the browser.
- Generated media / temp files / user data never committed (`exports/`, `tmp/`, `data/`).

## Git
- Small, logical commits. Do not commit unless the task authorizes it. Never push without permission.
- Never commit: exports/, tmp/, data/, *.mp4, *.wav, *.mp3, *.ass, *.srt, *.json.bak, venvs, .env, node_modules, .next.

## Verification
- Every long-running operation has a defined state machine and checkpointing.
- Outputs are written to temp, validated, then atomically finalized.
