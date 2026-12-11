"""Narrow event-loop filter for expected client disconnects (Windows).

On Windows, uvicorn serves on the default Proactor event loop. When a
browser hangs up mid-transfer (video seek/range churn, navigation, tab
close, launcher shutdown), the transport's ``_call_connection_lost``
callback can raise ``ConnectionResetError [WinError 10054]`` *after* the
application-level response has already ended quietly (see
``media._DisconnectTolerantFileResponse``). The loop then logs::

    Exception in callback _ProactorBasePipeTransport._call_connection_lost(None)
    ConnectionResetError: [WinError 10054] ...

That noise is an expected disconnect, not a server failure. This module
installs a loop exception handler that downgrades *only* that exact
shape — connection-lost transport callback + ``ConnectionResetError`` /
``BrokenPipeError`` + a recognised disconnect errno — and delegates
everything else, untouched, to the previously installed handler (or the
loop default). It never suppresses arbitrary exceptions, including
during shutdown.
"""

import asyncio
import logging
from contextlib import contextmanager
from typing import Iterator, Optional

logger = logging.getLogger("e2mc.disconnect")

# Windows sockets report 10054 (ECONNRESET / forcibly closed by peer) and
# 10053 (ECONNABORTED / connection aborted by local software). POSIX
# equivalents for the same conditions are 104/103, and a broken pipe from
# a send carries EPIPE (32). Anything outside this set is delegated.
_DISCONNECT_ERRNOS = frozenset({10053, 10054, 32, 103, 104})
_DISCONNECT_TYPES = (ConnectionResetError, BrokenPipeError)


def is_expected_disconnect(context: dict) -> bool:
    """True only for the narrow transport connection-lost disconnect shape."""
    exc = context.get("exception")
    if not isinstance(exc, _DISCONNECT_TYPES):
        return False
    if getattr(exc, "errno", None) not in _DISCONNECT_ERRNOS:
        return False
    # Require the transport connection-lost callback context, so genuine
    # task failures ("Task exception was never retrieved") and unrelated
    # callback errors still reach the normal handler.
    message = str(context.get("message") or "")
    handle = context.get("handle")
    handle_text = str(handle) if handle is not None else ""
    return "connection_lost" in message or "connection_lost" in handle_text


def make_disconnect_handler(previous):
    """Build a loop exception handler delegating to ``previous`` (or default)."""

    def handler(loop: asyncio.AbstractEventLoop, context: dict) -> None:
        if is_expected_disconnect(context):
            exc = context["exception"]
            logger.debug(
                "Client disconnected during transfer (expected): %s errno=%s",
                type(exc).__name__,
                getattr(exc, "errno", None),
            )
            return
        if previous is not None and not getattr(previous, "_e2mc_disconnect_filter", False):
            previous(loop, context)
        else:
            loop.default_exception_handler(context)

    handler._e2mc_disconnect_filter = True  # type: ignore[attr-defined]
    return handler


@contextmanager
def disconnect_log_filter(loop: Optional[asyncio.AbstractEventLoop] = None) -> Iterator[None]:
    """Install the disconnect filter for ``loop``; restore the prior handler."""
    loop = loop or asyncio.get_running_loop()
    previous = loop.get_exception_handler()
    loop.set_exception_handler(make_disconnect_handler(previous))
    try:
        yield
    finally:
        # Only restore if ours is still installed; a later installer wins.
        current = loop.get_exception_handler()
        if getattr(current, "_e2mc_disconnect_filter", False):
            loop.set_exception_handler(previous)
