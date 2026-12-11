"""T1: Windows client-disconnect handling in the uvicorn/Proactor loop.

Covers the narrow event-loop exception filter (``api.app.disconnects``):
expected transport disconnects are downgraded, everything else is
delegated to the previously installed handler. Media range behaviour and
oversized-request disconnects are covered by test_assets.py /
test_request_size.py and exercised in the full-suite run.
"""

import asyncio

from fastapi.testclient import TestClient

from api.app.disconnects import disconnect_log_filter, is_expected_disconnect, make_disconnect_handler
from api.app.main import create_app

_PROACTOR_MSG = "Exception in callback _ProactorBasePipeTransport._call_connection_lost(None)"


def _ctx(exc, message=_PROACTOR_MSG):
    return {"message": message, "exception": exc}


# ---------------------------------------------------------------------------
# predicate matrix
# ---------------------------------------------------------------------------


def test_expected_connection_reset_is_recognised():
    assert is_expected_disconnect(_ctx(ConnectionResetError(10054, "forcibly closed")))


def test_expected_connection_aborted_variant_is_recognised():
    assert is_expected_disconnect(_ctx(ConnectionResetError(10053, "software abort")))


def test_expected_broken_pipe_is_recognised():
    assert is_expected_disconnect(_ctx(BrokenPipeError(32, "Broken pipe")))


def test_unrelated_exception_is_not_recognised():
    assert not is_expected_disconnect(_ctx(RuntimeError("boom")))


def test_reset_outside_connection_lost_context_is_not_recognised():
    # Same exception type/errno, but a task failure must still surface.
    ctx = _ctx(ConnectionResetError(10054, "forcibly closed"), "Task exception was never retrieved")
    assert not is_expected_disconnect(ctx)


def test_reset_with_unlisted_errno_is_not_recognised():
    assert not is_expected_disconnect(_ctx(ConnectionResetError(9999, "other")))


def test_missing_exception_is_not_recognised():
    assert not is_expected_disconnect({"message": _PROACTOR_MSG})


def test_handle_text_can_supply_connection_lost_context():
    class FakeHandle:
        def __str__(self):
            return "<Handle _ProactorBasePipeTransport._call_connection_lost(None)>"

    ctx = {
        "message": "Exception in callback <Handle>",
        "exception": ConnectionResetError(10054, "forcibly closed"),
        "handle": FakeHandle(),
    }
    assert is_expected_disconnect(ctx)


# ---------------------------------------------------------------------------
# handler delegation / suppression
# ---------------------------------------------------------------------------


def test_expected_disconnect_does_not_reach_previous_handler():
    loop = asyncio.new_event_loop()
    delegated = []
    handler = make_disconnect_handler(lambda l, c: delegated.append(c))
    try:
        handler(loop, _ctx(ConnectionResetError(10054, "forcibly closed")))
        handler(loop, _ctx(BrokenPipeError(32, "Broken pipe")))
        assert delegated == []
    finally:
        loop.close()


def test_unrelated_exception_reaches_previous_handler():
    loop = asyncio.new_event_loop()
    delegated = []
    handler = make_disconnect_handler(lambda l, c: delegated.append(c))
    try:
        ctx = _ctx(RuntimeError("boom"))
        handler(loop, ctx)
        assert delegated == [ctx]
    finally:
        loop.close()


def test_no_previous_handler_falls_back_to_loop_default():
    loop = asyncio.new_event_loop()
    defaults = []
    loop.default_exception_handler = lambda context: defaults.append(context)  # type: ignore[method-assign]
    handler = make_disconnect_handler(None)
    try:
        ctx = _ctx(RuntimeError("boom"))
        handler(loop, ctx)
        assert defaults == [ctx]
    finally:
        loop.close()


def test_double_wrap_delegates_to_default_not_recursion():
    loop = asyncio.new_event_loop()
    defaults = []
    loop.default_exception_handler = lambda context: defaults.append(context)  # type: ignore[method-assign]
    inner = make_disconnect_handler(None)
    outer = make_disconnect_handler(inner)
    try:
        ctx = _ctx(ValueError("bad"))
        outer(loop, ctx)
        assert defaults == [ctx]
    finally:
        loop.close()


# ---------------------------------------------------------------------------
# install / restore around a live loop
# ---------------------------------------------------------------------------


def test_install_and_restore_preserves_previous_handler():
    loop = asyncio.new_event_loop()
    delegated = []

    def previous(l, c):
        delegated.append(c)

    loop.set_exception_handler(previous)
    try:
        with disconnect_log_filter(loop):
            installed = loop.get_exception_handler()
            assert installed is not previous
            assert getattr(installed, "_e2mc_disconnect_filter", False)
            # Expected disconnect swallowed by the installed handler.
            installed(loop, _ctx(ConnectionResetError(10054, "forcibly closed")))
            assert delegated == []
            # Unrelated still delegated to the previous handler.
            ctx = _ctx(RuntimeError("boom"))
            installed(loop, ctx)
            assert delegated == [ctx]
        assert loop.get_exception_handler() is previous
    finally:
        loop.close()


def test_restore_to_default_when_no_previous_handler():
    loop = asyncio.new_event_loop()
    try:
        assert loop.get_exception_handler() is None
        with disconnect_log_filter(loop):
            assert loop.get_exception_handler() is not None
        assert loop.get_exception_handler() is None
    finally:
        loop.close()


# ---------------------------------------------------------------------------
# application startup/shutdown with the filter installed (lifespan)
# ---------------------------------------------------------------------------


def test_app_startup_shutdown_with_disconnect_filter(settings):
    app = create_app(settings)
    with TestClient(app) as client:
        resp = client.get("/api/health")
        assert resp.status_code == 200
        assert resp.json()["status"] == "ok"
    # Exiting the context ran lifespan shutdown (handler restore included)
    # without error; a second app instance starts cleanly afterwards.
    with TestClient(app) as client:
        assert client.get("/api/health").status_code == 200
