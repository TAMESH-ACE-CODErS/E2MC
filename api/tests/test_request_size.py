"""Tests for request-size configuration and enforcement (Stage 3.5).

Covers:
- the new default global request limit (12 MiB) and safe env parsing,
- Content-Length based rejection (existing behavior),
- chunked/streamed requests without Content-Length (new counting enforcement),
- multipart uploads within/over the global limit and the per-file asset limit.
"""

import asyncio
import io
import os

import httpx
import pytest
from PIL import Image
from starlette.testclient import TestClient

from api.app.main import create_app
from api.app.middleware import RequestSizeLimitMiddleware

MAX_MIB = 1024 * 1024


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def png_bytes(width: int, height: int) -> bytes:
    data = os.urandom(width * height * 3)
    img = Image.frombytes("RGB", (width, height), data)
    buf = io.BytesIO()
    img.save(buf, format="PNG", compress_level=0)
    return buf.getvalue()


def build_multipart(fields, boundary: str = "e2mctestboundary") -> bytes:
    chunks = []
    for name, filename, data, content_type in fields:
        chunks.append(f"--{boundary}\r\n".encode())
        chunks.append(
            f'Content-Disposition: form-data; name="{name}"; filename="{filename}"\r\n'.encode()
        )
        chunks.append(f"Content-Type: {content_type}\r\n\r\n".encode())
        chunks.append(data)
        chunks.append(b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode())
    return b"".join(chunks)


def chunk_generator(data: bytes):
    async def gen():
        yield data

    return gen()


def post_chunked(app, path: str, content, headers=None):
    """POST without a Content-Length (streamed/chunked request)."""

    async def run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.post(path, content=content, headers=headers or {})

    return asyncio.run(run())


# ---------------------------------------------------------------------------
# config
# ---------------------------------------------------------------------------


def test_settings_default_max_request_bytes_is_12_mib(monkeypatch):
    monkeypatch.delenv("E2MC_MAX_REQUEST_BYTES", raising=False)
    from api.app.config import Settings

    assert Settings().max_request_bytes == 12 * 1024 * 1024


@pytest.mark.parametrize("raw", ["abc", "0", "-5", "999999999999"])
def test_invalid_max_request_bytes_falls_back_to_default(monkeypatch, raw):
    monkeypatch.setenv("E2MC_MAX_REQUEST_BYTES", raw)
    from api.app.config import Settings

    assert Settings().max_request_bytes == 12 * 1024 * 1024


# ---------------------------------------------------------------------------
# Content-Length enforcement
# ---------------------------------------------------------------------------


def test_content_length_over_limit_rejected(settings):
    settings.max_request_bytes = 100
    app = create_app(settings)
    with TestClient(app) as client:
        resp = client.post("/api/projects", json={"name": "x" * 200})
        assert resp.status_code == 413
        assert "too large" in resp.json()["detail"]


def test_content_length_exactly_at_limit_is_allowed(settings):
    settings.max_request_bytes = 64
    app = create_app(settings)
    with TestClient(app) as client:
        resp = client.post("/api/projects", content=b"x" * 64)
        assert resp.status_code != 413


def test_content_length_one_byte_over_limit_rejected(settings):
    settings.max_request_bytes = 64
    app = create_app(settings)
    with TestClient(app) as client:
        resp = client.post("/api/projects", content=b"x" * 65)
        assert resp.status_code == 413


# ---------------------------------------------------------------------------
# Chunked / missing Content-Length enforcement
# ---------------------------------------------------------------------------


def test_chunked_json_over_limit_rejected(settings):
    settings.max_request_bytes = 100
    app = create_app(settings)
    resp = post_chunked(app, "/api/projects", chunk_generator(b"x" * 120))
    assert resp.status_code == 413
    assert "too large" in resp.json()["detail"]


def test_chunked_json_exactly_at_limit_is_allowed(settings):
    settings.max_request_bytes = 64
    app = create_app(settings)
    resp = post_chunked(app, "/api/projects", chunk_generator(b"x" * 64))
    assert resp.status_code != 413


def test_chunked_json_under_limit_allowed(settings):
    settings.max_request_bytes = 100
    app = create_app(settings)
    resp = post_chunked(app, "/api/projects", chunk_generator(b"x" * 50))
    assert resp.status_code != 413


def test_chunked_multipart_over_limit_rejected(settings):
    settings.max_request_bytes = 1000
    app = create_app(settings)
    with TestClient(app) as client:
        project = client.post("/api/projects", json={"name": "P"}).json()
        pid = project["id"]
    data = build_multipart([("file", "big.png", b"x" * 900, "image/png")])
    assert len(data) > 1000
    resp = post_chunked(
        app,
        f"/api/projects/{pid}/assets",
        chunk_generator(data),
        headers={"content-type": "multipart/form-data; boundary=e2mctestboundary"},
    )
    assert resp.status_code == 413


def test_chunked_multipart_small_upload_succeeds(settings):
    app = create_app(settings)
    with TestClient(app) as client:
        project = client.post("/api/projects", json={"name": "P"}).json()
        pid = project["id"]
    data = build_multipart([("file", "t.png", png_bytes(4, 4), "image/png")])
    resp = post_chunked(
        app,
        f"/api/projects/{pid}/assets",
        chunk_generator(data),
        headers={"content-type": "multipart/form-data; boundary=e2mctestboundary"},
    )
    assert resp.status_code == 201


# ---------------------------------------------------------------------------
# Asset upload: per-file limit, global request limit, format validation
# ---------------------------------------------------------------------------


def test_valid_asset_smaller_than_limit_uploads(client, project):
    resp = client.post(
        f"/api/projects/{project['id']}/assets",
        files=[("file", ("t.png", png_bytes(4, 4), "image/png"))],
    )
    assert resp.status_code == 201


def test_valid_asset_near_advertised_maximum_passes_global_limit(client, project):
    data = png_bytes(1700, 1700)
    assert 8 * MAX_MIB < len(data) < 10 * MAX_MIB
    resp = client.post(
        f"/api/projects/{project['id']}/assets",
        files=[("file", ("t.png", data, "image/png"))],
    )
    assert resp.status_code == 201


def test_asset_exceeding_per_file_limit_rejected_by_asset_validator(client, project):
    data = png_bytes(1900, 1900)
    assert len(data) > 10 * MAX_MIB
    assert len(data) < 12 * MAX_MIB
    resp = client.post(
        f"/api/projects/{project['id']}/assets",
        files=[("file", ("t.png", data, "image/png"))],
    )
    assert resp.status_code == 413
    assert "Asset too large (limit 10 MB)" in resp.json()["detail"]


def test_oversized_overall_request_rejected_with_413(client):
    resp = client.post("/api/projects", content=b"x" * (12 * 1024 * 1024 + 1))
    assert resp.status_code == 413


def test_invalid_image_format_still_422(client, project):
    resp = client.post(
        f"/api/projects/{project['id']}/assets",
        files=[("file", ("t.txt", b"hello", "text/plain"))],
    )
    assert resp.status_code == 422
    assert "Unsupported or corrupt image." in resp.json()["detail"]


def test_chunked_request_scope_has_no_content_length():
    """Guard: the chunked test requests must not carry a Content-Length."""
    captured = {}

    async def echo_app(scope, receive, send):
        captured["headers"] = list(scope.get("headers", []))
        while True:
            msg = await receive()
            if msg["type"] == "http.request" and not msg.get("more_body", False):
                break
        await send(
            {"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"text/plain")]}
        )
        await send({"type": "http.response.body", "body": b"ok"})

    async def run():
        transport = httpx.ASGITransport(app=echo_app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            await client.post("/x", content=chunk_generator(b"hello"))

    asyncio.run(run())
    names = [k for k, _ in captured["headers"]]
    assert not any(name == b"content-length" for name in names)


def test_oversized_streamed_request_never_invokes_downstream():
    """An oversized streamed request must not invoke the downstream app at all."""
    invoked = []

    async def downstream_app(scope, receive, send):
        invoked.append(True)
        body = b""
        while True:
            msg = await receive()
            if msg["type"] == "http.request":
                body += msg.get("body", b"")
                if not msg.get("more_body", False):
                    break
        await send(
            {"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"text/plain")]}
        )
        await send({"type": "http.response.body", "body": b"ok"})

    app = RequestSizeLimitMiddleware(downstream_app, max_bytes=10)

    async def run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            async def body():
                yield b"xxxxx"       # 5 bytes (within limit)
                yield b"yyyyyyyyyy"  # 10 bytes -> total 15 > 10
                yield b"LATE"

            resp = await client.post("/x", content=body())
            return resp

    resp = asyncio.run(run())
    assert resp.status_code == 413
    assert invoked == []  # downstream was never called


def test_oversized_streamed_request_single_chunk_not_forwarded():
    """When the first chunk already exceeds the limit, downstream is never invoked."""
    invoked = []

    async def downstream_app(scope, receive, send):
        invoked.append(True)
        body = b""
        while True:
            msg = await receive()
            if msg["type"] == "http.request":
                body += msg.get("body", b"")
                if not msg.get("more_body", False):
                    break
        await send(
            {"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"text/plain")]}
        )
        await send({"type": "http.response.body", "body": b"ok"})

    app = RequestSizeLimitMiddleware(downstream_app, max_bytes=10)

    async def run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.post("/x", content=chunk_generator(b"y" * 15))
            return resp

    resp = asyncio.run(run())
    assert resp.status_code == 413
    assert invoked == []


def test_complete_prefix_then_oversized_chunk_never_invokes_downstream():
    """A complete valid-looking prefix followed by an oversized chunk must not
    reach downstream (Stage 3.8 P1 shape)."""
    invoked = []

    async def downstream_app(scope, receive, send):
        invoked.append(True)
        while True:
            msg = await receive()
            if msg["type"] == "http.request" and not msg.get("more_body", False):
                break
        await send(
            {"type": "http.response.start", "status": 201, "headers": [(b"content-type", b"text/plain")]}
        )
        await send({"type": "http.response.body", "body": b"created"})

    app = RequestSizeLimitMiddleware(downstream_app, max_bytes=40)

    async def run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            async def body():
                yield b'{"name":"ok","description":""}'  # complete JSON, under limit
                yield b"X" * 50                         # pushes over limit

            return await client.post("/x", content=body())

    resp = asyncio.run(run())
    assert resp.status_code == 413
    assert invoked == []


def test_p1_complete_prefix_then_oversized_chunk_creates_no_project(settings):
    """Stage 3.8 P1 reproduction: real route must not execute/commit."""
    settings.max_request_bytes = 80
    app = create_app(settings)
    prefix = b'{"name": "PPartial", "description": ""}'
    assert len(prefix) < 80

    async def body():
        yield prefix
        yield b"X" * 100

    resp = post_chunked(app, "/api/projects", body(), headers={"content-type": "application/json"})
    assert resp.status_code == 413

    from api.app.db import Base, build_engine, build_session_factory
    from api.app.models import Project

    engine = build_engine(settings)
    Base.metadata.create_all(engine)
    factory = build_session_factory(engine)
    with factory() as session:
        assert session.query(Project).count() == 0


def test_valid_chunked_body_is_replayed_to_downstream_exactly_once():
    received = []

    async def downstream_app(scope, receive, send):
        body = b""
        while True:
            msg = await receive()
            if msg["type"] == "http.request":
                body += msg.get("body", b"")
                if not msg.get("more_body", False):
                    break
        received.append(body)
        await send(
            {"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"text/plain")]}
        )
        await send({"type": "http.response.body", "body": b"ok"})

    app = RequestSizeLimitMiddleware(downstream_app, max_bytes=100)

    async def run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            async def body():
                yield b"hello "
                yield b"world"

            return await client.post("/x", content=body())

    resp = asyncio.run(run())
    assert resp.status_code == 200
    assert received == [b"hello world"]


def test_disconnect_before_complete_body_does_not_invoke_downstream():
    invoked = []

    async def downstream_app(scope, receive, send):
        invoked.append(True)
        while True:
            msg = await receive()
            if msg["type"] == "http.request" and not msg.get("more_body", False):
                break
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    app = RequestSizeLimitMiddleware(downstream_app, max_bytes=100)

    async def run():
        messages = [
            {"type": "http.request", "body": b"partial", "more_body": True},
            {"type": "http.disconnect"},
        ]
        scope = {"type": "http", "method": "POST", "path": "/", "headers": []}
        sent = []

        async def receive():
            return messages.pop(0)

        async def send(message):
            sent.append(message)

        await app(scope, receive, send)
        return invoked, sent

    invoked, sent = asyncio.run(run())
    assert invoked == []
    assert sent == []  # no response sent; connection already gone


def test_concurrent_near_limit_requests_are_isolated():
    async def downstream_app(scope, receive, send):
        body = b""
        while True:
            msg = await receive()
            if msg["type"] == "http.request":
                body += msg.get("body", b"")
                if not msg.get("more_body", False):
                    break
        await send(
            {"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"text/plain")]}
        )
        await send({"type": "http.response.body", "body": body})

    app = RequestSizeLimitMiddleware(downstream_app, max_bytes=20)

    async def run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            async def ok_body():
                yield b"1234567890"
                yield b"1234567890"  # total 20 == limit

            async def over_body():
                yield b"1234567890"
                yield b"1234567890X"  # total 21 > limit

            results = await asyncio.gather(
                client.post("/x", content=ok_body()),
                client.post("/x", content=over_body()),
                client.post("/x", content=ok_body()),
            )
            return results

    r_ok1, r_over, r_ok2 = asyncio.run(run())
    assert r_ok1.status_code == 200
    assert r_ok1.content == b"12345678901234567890"
    assert r_over.status_code == 413
    assert r_ok2.status_code == 200
    assert r_ok2.content == b"12345678901234567890"
