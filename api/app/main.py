"""FastAPI application factory."""

import logging
import math
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from .config import Settings, get_settings
from .db import (
    Base,
    build_engine,
    build_session_factory,
    ensure_clip_active_index,
    ensure_highlight_columns,
    ensure_source_dedup_index,
    ensure_source_provenance_columns,
)
from .disconnects import disconnect_log_filter
from .media import router as media_router
from .middleware import OriginGuardMiddleware, RequestSizeLimitMiddleware
from .routers import (
    assets,
    automation_profiles,
    clips,
    edit_profiles,
    highlights,
    jobs,
    production,
    projects,
    scenes,
    scripts,
    sources,
)
from .services import ai_service, transcription
from .services.clip_worker import ClipWorker
from .services.highlight_worker import HighlightWorker
from .services.job_worker import JobWorker
from .services.source_worker import SourceWorker

logger = logging.getLogger("e2mc.api")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    try:
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        settings.projects_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise RuntimeError(f"Cannot create E2MC data directory {settings.data_dir}: {exc}") from exc

    engine = build_engine(settings)
    Base.metadata.create_all(engine)
    ensure_source_dedup_index(engine)
    ensure_highlight_columns(engine)
    ensure_clip_active_index(engine)
    ensure_source_provenance_columns(engine)
    session_factory = build_session_factory(engine)
    worker = JobWorker(session_factory, settings.projects_dir)
    transcriber = transcription.build_transcriber(settings)
    source_worker = SourceWorker(session_factory, settings.projects_dir, transcriber=transcriber)

    ai_provider = ai_service.build_provider(settings)
    highlight_worker = HighlightWorker(session_factory, provider=ai_provider)
    clip_worker = ClipWorker(session_factory, settings.projects_dir)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # Downgrade only expected Windows transport disconnects (client
        # seek/navigation/shutdown resets) that reach the event loop after
        # the ASGI response has ended; see disconnects.py. The previous
        # handler is restored on shutdown.
        with disconnect_log_filter():
            worker.start()
            source_worker.start()
            highlight_worker.start()
            clip_worker.start()
            try:
                yield
            finally:
                worker.stop()
                source_worker.stop()
                highlight_worker.stop()
                clip_worker.stop()

    app = FastAPI(title="E2MC API", version="0.2.0", lifespan=lifespan)
    app.state.settings = settings
    app.state.session_factory = session_factory
    app.state.worker = worker
    app.state.source_worker = source_worker
    app.state.highlight_worker = highlight_worker
    app.state.clip_worker = clip_worker
    app.state.transcriber = transcriber
    app.state.ai_provider = ai_provider

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_middleware(OriginGuardMiddleware, allowed_origins=settings.cors_origins)
    app.add_middleware(
        RequestSizeLimitMiddleware,
        max_bytes=settings.max_request_bytes,
        source_max_bytes=settings.max_source_bytes,
    )

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(request: Request, exc: RequestValidationError):
        # Starlette renders with allow_nan=False, so non-finite floats echoed in
        # validation errors (e.g. a NaN duration) must be stringified first,
        # otherwise the 422 response itself raises and surfaces as a 500.
        def _safe(value):
            if isinstance(value, float) and not math.isfinite(value):
                return str(value)
            if isinstance(value, Exception):
                return str(value)
            if isinstance(value, dict):
                return {key: _safe(item) for key, item in value.items()}
            if isinstance(value, (list, tuple)):
                return [_safe(item) for item in value]
            return value

        errors = _safe(jsonable_encoder(_safe(exc.errors())))
        return JSONResponse({"detail": errors}, status_code=422)

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception):
        logger.exception("Unhandled error on %s %s", request.method, request.url.path, exc_info=exc)
        return JSONResponse({"detail": "Internal server error."}, status_code=500)

    app.include_router(projects.router)
    app.include_router(jobs.router)
    app.include_router(scripts.router)
    app.include_router(scenes.router)
    app.include_router(assets.router)
    app.include_router(production.router)
    app.include_router(sources.router)
    app.include_router(highlights.router)
    app.include_router(clips.router)
    app.include_router(automation_profiles.router)
    app.include_router(edit_profiles.router)
    app.include_router(media_router)

    @app.get("/api/health")
    @app.get("/health")
    def health():
        return {"status": "ok", "service": "e2mc-api"}

    return app


app = create_app()
