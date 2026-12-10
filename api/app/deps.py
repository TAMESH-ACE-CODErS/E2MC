"""Shared request dependencies."""

from fastapi import Request


def get_session(request: Request):
    factory = request.app.state.session_factory
    with factory() as session:
        yield session


def get_worker(request: Request):
    return request.app.state.worker


def get_ai_provider(request: Request):
    return getattr(request.app.state, "ai_provider", None)
