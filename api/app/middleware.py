"""Cross-origin and request-size protections for the local API."""

import json
import re

from starlette.datastructures import Headers
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

STATE_CHANGING_METHODS = {"POST", "PUT", "PATCH", "DELETE"}

# Only this exact route streams (Stage 6.1 source uploads); every other
# path keeps the buffered-body limit below.
SOURCE_UPLOAD_PATH = re.compile(r"^/api/projects/[^/]+/sources$")
SOURCE_UPLOAD_OVERHEAD_BYTES = 1024 * 1024  #multipart framing allowance


class _UploadTooLarge(Exception):
    pass


class OriginGuardMiddleware(BaseHTTPMiddleware):
    """Reject cross-origin state-changing requests.

    CORS only controls which origins may *read* responses; it does not stop a
    hostile page from firing state-changing requests. Requests without an
    Origin header (curl, tests, native launchers) are allowed.
    """

    def __init__(self, app, allowed_origins):
        super().__init__(app)
        self.allowed_origins = set(allowed_origins)

    async def dispatch(self, request: Request, call_next):
        if request.method in STATE_CHANGING_METHODS:
            origin = request.headers.get("origin")
            if origin is not None and origin not in self.allowed_origins:
                return JSONResponse({"detail": "Cross-origin request rejected."}, status_code=403)
        return await call_next(request)


async def _reject(send: Send, status_code: int, detail: str) -> None:
    """Send a JSON error response without invoking the downstream app."""
    payload = json.dumps({"detail": detail}).encode("utf-8")
    await send(
        {
            "type": "http.response.start",
            "status": status_code,
            "headers": [(b"content-type", b"application/json")],
        }
    )
    await send({"type": "http.response.body", "body": payload})


class RequestSizeLimitMiddleware:
    """Enforce the max request body size, with or without Content-Length.

    The full request body is buffered (bounded by max_bytes) before the
    downstream application is invoked. This preserves an atomic boundary:

    - if the complete body is within the limit, it is replayed to downstream
      exactly once;
    - if the body exceeds the limit (declared Content-Length or actual bytes),
      a 413 is returned without invoking downstream;
    - if the client disconnects before the body is complete, downstream is not
      invoked.

    Buffering is capped at max_bytes (+ the final chunk that crosses the
    limit), so memory use per request is bounded by the configured limit.
    """

    def __init__(self, app: ASGIApp, max_bytes: int, source_max_bytes: int | None = None) -> None:
        self.app = app
        self.max_bytes = max_bytes
        self.source_max_bytes = source_max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        if (
            self.source_max_bytes is not None
            and scope.get("method") == "POST"
            and SOURCE_UPLOAD_PATH.match(scope.get("path", ""))
        ):
            await self._stream_upload(scope, receive, send)
            return

        raw_length = Headers(scope=scope).get("content-length")
        if raw_length is not None:
            try:
                length = int(raw_length)
            except ValueError:
                await _reject(send, 400, "Invalid Content-Length header.")
                return
            if length > self.max_bytes:
                await _reject(
                    send, 413, f"Request body too large (limit {self.max_bytes} bytes)."
                )
                return

        body = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                # Client disconnected before sending a complete request body.
                # Do not invoke downstream.
                return
            if message["type"] != "http.request":
                continue
            body.extend(message.get("body", b""))
            if len(body) > self.max_bytes:
                await _reject(
                    send, 413, f"Request body too large (limit {self.max_bytes} bytes)."
                )
                return
            if not message.get("more_body", False):
                break

        buffered = bytes(body)
        state = {"sent": False}

        async def replay_receive() -> Message:
            if not state["sent"]:
                state["sent"] = True
                return {"type": "http.request", "body": buffered, "more_body": False}
            # After the buffered body is delivered, forward any subsequent
            # messages (e.g. http.disconnect) from the original receive.
            return await receive()

        await self.app(scope, replay_receive, send)

    async def _stream_upload(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Pass a source upload through without buffering it in memory.

        The aggregate cap (file cap + multipart overhead) is enforced on
        the declared Content-Length when present, and by counting bytes as
        they stream through ``receive`` when it is absent or understated.
        The endpoint independently enforces the per-file cap while spooling.
        """
        aggregate = self.source_max_bytes + SOURCE_UPLOAD_OVERHEAD_BYTES
        raw_length = Headers(scope=scope).get("content-length")
        if raw_length is not None:
            try:
                length = int(raw_length)
            except ValueError:
                await _reject(send, 400, "Invalid Content-Length header.")
                return
            if length > aggregate:
                await _reject(
                    send, 413, f"Request body too large (limit {aggregate} bytes)."
                )
                return

        total = 0
        response_started = False

        async def counting_receive() -> Message:
            nonlocal total
            message = await receive()
            if message["type"] == "http.request":
                total += len(message.get("body", b""))
                if total > aggregate:
                    raise _UploadTooLarge
            return message

        async def tracking_send(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, counting_receive, tracking_send)
        except _UploadTooLarge:
            if response_started:
                raise
            await _reject(
                send, 413, f"Request body too large (limit {aggregate} bytes)."
            )
