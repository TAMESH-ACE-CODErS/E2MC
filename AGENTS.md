# AGENTS.md — E2MC Engineering Rules

## Mission
E2MC (Erster Mond Management Console) — Stage 0: deterministic, local media render CLI.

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
- Stage 0 acceptance list lives in `STAGE_0_BUILD_PROMPT.md`. Do not start Stage 1 until it passes.
- No Stage 1+ features (web, DB, auth, AI, billing, multi-tenancy) without explicit stage approval.

## Code standards
- Python 3.11+ baseline (3.8 tolerated only for local runs).
- Tests: pytest. Run with `python -m pytest tests/ -q`.
- CLI entry: `python -m e2mc <document.json>`.
- FFmpeg must be installed and resolvable; never mark a render COMPLETED without FFprobe validation.

## Data & secrets
- No secrets in repo. `.env` never committed. No credentials in source, logs, frontend or docs.
- Generated media / temp files / user data never committed.

## Git
- Small, logical commits.
- Never commit: exports/, tmp/, *.mp4, *.wav, *.mp3, *.ass, *.srt, *.json.bak, venvs, .env.

## Verification
- Every long-running operation has a defined state machine and checkpointing.
- Outputs are written to temp, validated, then atomically finalized.
