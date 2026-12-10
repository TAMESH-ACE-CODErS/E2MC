"""FastAPI application factory."""

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from .config import Settings, get_settings
from .db import Base, build_engine, build_session_factory
from .middleware import OriginGuardMiddleware, RequestSizeLimitMiddleware
from .routers import assets, jobs, production, projects, scenes, scripts
from .services.job_worker import JobWorker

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
    session_factory = build_session_factory(engine)
    worker = JobWorker(session_factory, settings.projects_dir)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        worker.start()
        try:
            yield
        finally:
            worker.stop()

    app = FastAPI(title="E2MC API", version="0.2.0", lifespan=lifespan)
    app.state.settings = settings
    app.state.session_factory = session_factory
    app.state.worker = worker

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_middleware(OriginGuardMiddleware, allowed_origins=settings.cors_origins)
    app.add_middleware(RequestSizeLimitMiddleware, max_bytes=settings.max_request_bytes)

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
    app.mount("/media", StaticFiles(directory=settings.projects_dir), name="media")

    @app.get("/api/health")
    def health():
        return {"status": "ok", "service": "e2mc-api"}

    return app


app = create_app()
