"""T4-B1a: isolated direct-media download service.

Exercises the real service against a local TLS server (throwaway
fixtures shared with test_url_security.py): observable socket
destinations, SNI/Host headers, streamed bytes, hashes, and
filesystem state. Loopback answers are admitted only inside these
tests via a monkeypatched address check — production validation is
untouched (no production flag exists for this).
"""

import hashlib
import ipaddress
import socket
import ssl
import threading
import time
from pathlib import Path

import pytest

from api.app import url_security
from api.app.services.source_download import (
    DownloadError,
    DownloadLimits,
    download_direct_media,
)
from api.app.url_security import (
    NormalizedUrl,
    UrlSecurityError,
    ValidatedUrl,
    validate_url,
)

TLS_DIR = Path(__file__).parent / "fixtures" / "tls"
MEDIA_CERT = TLS_DIR / "media.test.cert.pem"
MEDIA_KEY = TLS_DIR / "media.test.key.pem"
OTHER_CERT = TLS_DIR / "other.test.cert.pem"
OTHER_KEY = TLS_DIR / "other.test.key.pem"

PAYLOAD = b"fake-media-bytes" * 100  # 1_700 bytes


@pytest.fixture(autouse=True)
def _loopback_fixture_destination(monkeypatch):
    """Allow the loopback fixture destination inside tests ONLY."""
    original = url_security._is_safe_public
    monkeypatch.setattr(
        url_security, "_is_safe_public", lambda a: original(a) or a.is_loopback
    )


class CountingResolver:
    def __init__(self, mapping):
        self.mapping = mapping
        self.calls: list[tuple[str, int]] = []

    def __call__(self, host, port):
        self.calls.append((host, port))
        if host not in self.mapping:
            raise socket.gaierror(host)
        return list(self.mapping[host])


def _resolver(**extra):
    mapping = {
        "media.test": ["127.0.0.1"],
        "internal.example": ["10.0.0.5"],
        "mixed.example": ["127.0.0.1", "8.8.8.8"],
    }
    mapping.update(extra)
    return CountingResolver(mapping)


def _send_response(conn, status=200, reason="OK", headers=(), body=b"", connection_close=True):
    lines = [f"HTTP/1.1 {status} {reason}"]
    if connection_close:
        lines.append("Connection: close")
    lines += [f"{k}: {v}" for k, v in headers]
    conn.sendall(("\r\n".join(lines) + "\r\n\r\n").encode() + body)


def _send_chunked(conn, chunks, headers=(), delay=0.0):
    lines = ["HTTP/1.1 200 OK", "Transfer-Encoding: chunked", "Connection: close"]
    lines += [f"{k}: {v}" for k, v in headers]
    conn.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())
    for chunk in chunks:
        conn.sendall(f"{len(chunk):X}\r\n".encode() + chunk + b"\r\n")
        if delay:
            time.sleep(delay)
    conn.sendall(b"0\r\n\r\n")


class _TlsServer:
    """Sequential local TLS server with per-path raw handlers."""

    def __init__(self, routes, cert=MEDIA_CERT, key=MEDIA_KEY):
        self.routes = routes
        self.requests: list[str] = []
        self._stop = threading.Event()
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(str(cert), str(key))
        self._ctx = ctx
        self._listener = socket.socket()
        self._listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._listener.bind(("127.0.0.1", 0))
        self._listener.listen(8)
        self._listener.settimeout(0.2)
        self.port = self._listener.getsockname()[1]
        self._thread = threading.Thread(target=self._loop, daemon=True)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        self._thread.join(timeout=5)
        self._listener.close()

    def _loop(self):
        while not self._stop.is_set():
            try:
                conn, _ = self._listener.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            with conn:
                try:
                    self._handle(conn)
                except (OSError, ssl.SSLError):
                    pass

    def _handle(self, conn):
        with self._ctx.wrap_socket(conn, server_side=True) as secure:
            data = b""
            while b"\r\n\r\n" not in data:
                chunk = secure.recv(4096)
                if not chunk:
                    return
                data += chunk
            request_line = data.split(b"\r\n", 1)[0].decode("latin-1")
            self.requests.append(request_line)
            parts = request_line.split(" ")
            path = parts[1] if len(parts) > 1 else "/"
            handler = self.routes.get(path) or self.routes.get("*")
            if handler is None:
                _send_response(secure, 404, "Not Found", body=b"no-route-secret-body")
                return
            handler(secure)


def _connector_to(server, cert=MEDIA_CERT):
    """Test seam: real pinned connector aimed at the fixture server."""
    seen: dict = {}

    def connect(validated):
        seen["ip"] = validated.addresses[0]
        seen["host"] = validated.host
        return url_security._connect_to_ip(
            validated.host,
            validated.addresses[0],
            server.port,
            timeout=5,
            ssl_context_factory=lambda: ssl.create_default_context(cafile=str(cert)),
        )

    connect.seen = seen
    return connect


def _validated(url="https://media.test/clip.mp4", resolver=None):
    return validate_url(url, resolver or _resolver())


def _limits(**overrides):
    values = {"max_bytes": 10 * 1024 * 1024}
    values.update(overrides)
    return DownloadLimits(**values)


def _remaining_files(root: Path) -> list[Path]:
    return [p for p in root.rglob("*") if p.is_file()]


# ---------------------------------------------------------------------------
# Happy paths / integrity
# ---------------------------------------------------------------------------


def test_valid_download_hash_bytes_and_metadata(tmp_path):
    routes = {
        "/clip.mp4": lambda c: _send_response(
            c, headers=[("Content-Length", str(len(PAYLOAD))), ("Content-Type", "Video/MP4; charset=binary")], body=PAYLOAD
        )
    }
    with _TlsServer(routes) as server:
        connector = _connector_to(server)
        result = download_direct_media(
            _validated(), tmp_path, limits=_limits(), connector=connector
        )
    assert result.size_bytes == len(PAYLOAD)
    assert result.sha256 == hashlib.sha256(PAYLOAD).hexdigest()
    assert result.staging_path.read_bytes() == PAYLOAD
    assert result.final_url == "https://media.test/clip.mp4"
    assert result.redirects_followed == 0
    assert result.content_type == "video/mp4"
    assert result.max_duration_seconds == 4 * 3600  # echoed for caller's probe step
    assert connector.seen["ip"] == ipaddress.ip_address("127.0.0.1")  # validated answer
    assert connector.seen["host"] == "media.test"


def test_chunked_response_without_content_length(tmp_path):
    routes = {"/clip.mp4": lambda c: _send_chunked(c, [PAYLOAD[:500], PAYLOAD[500:]])}
    with _TlsServer(routes) as server:
        result = download_direct_media(
            _validated(), tmp_path, limits=_limits(), connector=_connector_to(server)
        )
    assert result.sha256 == hashlib.sha256(PAYLOAD).hexdigest()
    assert result.size_bytes == len(PAYLOAD)


def test_missing_content_length_identity_close(tmp_path):
    routes = {"/clip.mp4": lambda c: _send_response(c, body=PAYLOAD)}
    with _TlsServer(routes) as server:
        result = download_direct_media(
            _validated(), tmp_path, limits=_limits(), connector=_connector_to(server)
        )
    assert result.size_bytes == len(PAYLOAD)


def test_unique_staging_names_and_no_overwrite(tmp_path):
    sentinel = tmp_path / "keep.txt"
    sentinel.write_text("mine", encoding="utf-8")
    routes = {"/clip.mp4": lambda c: _send_response(c, body=PAYLOAD)}
    with _TlsServer(routes) as server:
        connector = _connector_to(server)
        one = download_direct_media(_validated(), tmp_path, limits=_limits(), connector=connector)
        two = download_direct_media(_validated(), tmp_path, limits=_limits(), connector=connector)
    assert one.staging_path != two.staging_path
    assert one.staging_path.name == "download.part"
    assert one.staging_path.parent.parent == tmp_path
    assert sentinel.read_text(encoding="utf-8") == "mine"
    assert sorted(p.name for p in _remaining_files(tmp_path)) == ["download.part", "download.part", "keep.txt"]


def test_url_path_never_becomes_filesystem_path(tmp_path):
    routes = {"/../../etc/passwd.mp4": lambda c: _send_response(c, body=PAYLOAD)}
    with _TlsServer(routes) as server:
        result = download_direct_media(
            _validated("https://media.test/../../etc/passwd.mp4"),
            tmp_path,
            limits=_limits(),
            connector=_connector_to(server),
        )
    resolved = result.staging_path.resolve()
    assert tmp_path.resolve() in resolved.parents
    assert result.staging_path.name == "download.part"


# ---------------------------------------------------------------------------
# Redirects
# ---------------------------------------------------------------------------


def test_relative_redirect_then_success(tmp_path):
    routes = {
        "/start.mp4": lambda c: _send_response(c, 302, "Found", [("Location", "/clip.mp4")]),
        "/clip.mp4": lambda c: _send_response(c, body=PAYLOAD),
    }
    resolver = _resolver()
    with _TlsServer(routes) as server:
        result = download_direct_media(
            validate_url("https://media.test/start.mp4", resolver),
            tmp_path,
            limits=_limits(),
            resolver=resolver,
            connector=_connector_to(server),
        )
    assert result.redirects_followed == 1
    assert result.final_url == "https://media.test/clip.mp4"
    assert len(server.requests) == 2


def test_redirect_to_private_rejected_before_connecting(tmp_path):
    routes = {
        "/start.mp4": lambda c: _send_response(c, 302, "Found", [("Location", "https://internal.example/x.mp4")]),
        "/clip.mp4": lambda c: _send_response(c, body=PAYLOAD),
    }
    resolver = _resolver()
    with _TlsServer(routes) as server:
        with pytest.raises(DownloadError) as excinfo:
            download_direct_media(
                validate_url("https://media.test/start.mp4", resolver),
                tmp_path,
                limits=_limits(),
                resolver=resolver,
                connector=_connector_to(server),
            )
    assert excinfo.value.code == "redirect_rejected"
    assert len(server.requests) == 1  # second destination never contacted
    assert _remaining_files(tmp_path) == []


def test_redirect_downgrade_and_signed_rejected(tmp_path):
    for location in ("http://media.test/clip.mp4", "https://media.test/clip.mp4?token=abcsecret"):
        routes = {"/start.mp4": lambda c, loc=location: _send_response(c, 302, "Found", [("Location", loc)])}
        resolver = _resolver()
        with _TlsServer(routes) as server:
            with pytest.raises(DownloadError) as excinfo:
                download_direct_media(
                    validate_url("https://media.test/start.mp4", resolver),
                    tmp_path,
                    limits=_limits(),
                    resolver=resolver,
                    connector=_connector_to(server),
                )
        assert excinfo.value.code == "redirect_rejected"
        assert "abcsecret" not in str(excinfo.value)


def test_redirect_loop_hits_limit(tmp_path):
    routes = {"/loop.mp4": lambda c: _send_response(c, 302, "Found", [("Location", "/loop.mp4")])}
    resolver = _resolver()
    with _TlsServer(routes) as server:
        with pytest.raises(DownloadError) as excinfo:
            download_direct_media(
                validate_url("https://media.test/loop.mp4", resolver),
                tmp_path,
                limits=_limits(max_redirects=3),
                resolver=resolver,
                connector=_connector_to(server),
            )
    assert excinfo.value.code == "redirect_limit_exceeded"
    assert _remaining_files(tmp_path) == []


def test_redirect_without_location_is_invalid_response(tmp_path):
    routes = {"/start.mp4": lambda c: _send_response(c, 302, "Found")}
    resolver = _resolver()
    with _TlsServer(routes) as server:
        with pytest.raises(DownloadError) as excinfo:
            download_direct_media(
                validate_url("https://media.test/start.mp4", resolver),
                tmp_path,
                limits=_limits(),
                resolver=resolver,
                connector=_connector_to(server),
            )
    assert excinfo.value.code == "invalid_response"


# ---------------------------------------------------------------------------
# Resource limits / streaming failures
# ---------------------------------------------------------------------------


def test_oversized_declared_length_rejected_early(tmp_path):
    routes = {"/clip.mp4": lambda c: _send_response(c, headers=[("Content-Length", "999999999")], body=b"tiny")}
    with _TlsServer(routes) as server:
        with pytest.raises(DownloadError) as excinfo:
            download_direct_media(
                _validated(), tmp_path, limits=_limits(max_bytes=1024), connector=_connector_to(server)
            )
    assert excinfo.value.code == "too_large"
    assert _remaining_files(tmp_path) == []


def test_actual_bytes_over_limit_rejected_midstream(tmp_path):
    routes = {"/clip.mp4": lambda c: _send_chunked(c, [b"x" * 400, b"y" * 400, b"z" * 400])}
    with _TlsServer(routes) as server:
        with pytest.raises(DownloadError) as excinfo:
            download_direct_media(
                _validated(), tmp_path, limits=_limits(max_bytes=1000), connector=_connector_to(server)
            )
    assert excinfo.value.code == "too_large"
    assert _remaining_files(tmp_path) == []


def test_unexpected_content_encoding_rejected(tmp_path):
    routes = {
        "/clip.mp4": lambda c: _send_response(
            c, headers=[("Content-Encoding", "gzip"), ("Content-Length", str(len(PAYLOAD)))], body=PAYLOAD
        )
    }
    with _TlsServer(routes) as server:
        with pytest.raises(DownloadError) as excinfo:
            download_direct_media(
                _validated(), tmp_path, limits=_limits(), connector=_connector_to(server)
            )
    assert excinfo.value.code == "unsupported_content_encoding"
    assert _remaining_files(tmp_path) == []


def test_http_status_error_is_safe_and_body_hidden(tmp_path):
    routes = {"/clip.mp4": lambda c: _send_response(c, 404, "Not Found", body=b"SECRET-BODY")}
    with _TlsServer(routes) as server:
        with pytest.raises(DownloadError) as excinfo:
            download_direct_media(
                _validated(), tmp_path, limits=_limits(), connector=_connector_to(server)
            )
    assert excinfo.value.code == "http_status"
    assert "404" in str(excinfo.value)
    assert "SECRET-BODY" not in str(excinfo.value)
    assert _remaining_files(tmp_path) == []


def test_truncated_body_is_invalid_response_and_cleaned(tmp_path):
    def handler(conn):
        # No Connection: close header: with one, stdlib treats the body as
        # close-delimited and ignores Content-Length entirely.
        _send_response(conn, headers=[("Content-Length", "10000")], body=b"short", connection_close=False)

    with _TlsServer({"/clip.mp4": handler}) as server:
        with pytest.raises(DownloadError) as excinfo:
            download_direct_media(
                _validated(), tmp_path, limits=_limits(), connector=_connector_to(server)
            )
    assert excinfo.value.code == "invalid_response"
    assert _remaining_files(tmp_path) == []


def test_read_timeout_when_server_stalls(tmp_path):
    def handler(conn):
        time.sleep(1.2)
        _send_response(conn, body=PAYLOAD)

    with _TlsServer({"/clip.mp4": handler}) as server:
        with pytest.raises(DownloadError) as excinfo:
            download_direct_media(
                _validated(),
                tmp_path,
                limits=_limits(read_timeout=0.2),
                connector=_connector_to(server),
            )
    assert excinfo.value.code == "read_timeout"
    assert _remaining_files(tmp_path) == []


def test_total_deadline_despite_trickling_data(tmp_path):
    def handler(conn):
        _send_chunked(conn, [b"x" * 64] * 60, delay=0.05)

    with _TlsServer({"/clip.mp4": handler}) as server:
        with pytest.raises(DownloadError) as excinfo:
            download_direct_media(
                _validated(),
                tmp_path,
                limits=_limits(read_timeout=5, total_deadline_seconds=0.3),
                connector=_connector_to(server),
            )
    assert excinfo.value.code == "total_deadline_exceeded"
    assert _remaining_files(tmp_path) == []


def test_cancellation_mid_stream(tmp_path):
    cancelled = threading.Event()
    release = threading.Event()

    first_sent = threading.Event()

    def handler(conn):
        head = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\nConnection: close\r\n\r\n"
        conn.sendall(head)
        first = PAYLOAD[:100]
        conn.sendall(f"{len(first):X}\r\n".encode() + first + b"\r\n")
        first_sent.set()
        release.wait(timeout=10)
        second = PAYLOAD[100:]
        conn.sendall(f"{len(second):X}\r\n".encode() + second + b"\r\n")
        conn.sendall(b"0\r\n\r\n")

    routes = {"/clip.mp4": handler}
    outcome: dict = {}

    def run():
        try:
            download_direct_media(
                _validated(),
                tmp_path,
                limits=_limits(read_timeout=10),
                cancel_check=cancelled.is_set,
                connector=_connector_to(server),
            )
            outcome["result"] = "ok"
        except DownloadError as exc:
            outcome["code"] = exc.code

    with _TlsServer(routes) as server:
        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        # Wait until the first chunk is on the wire, then cancel while the
        # client is blocked in read(); releasing the server lets the
        # in-flight read return so the loop's next cancel check fires.
        assert first_sent.wait(timeout=10), "server never sent the first chunk"
        cancelled.set()
        release.set()
        thread.join(timeout=10)
    assert not thread.is_alive()
    assert outcome.get("code") == "cancelled"
    assert _remaining_files(tmp_path) == []


def test_disk_write_failure_when_staging_root_is_a_file(tmp_path):
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x", encoding="utf-8")
    routes = {"/clip.mp4": lambda c: _send_response(c, body=PAYLOAD)}
    with _TlsServer(routes) as server:
        with pytest.raises(DownloadError) as excinfo:
            download_direct_media(
                _validated(), blocker, limits=_limits(), connector=_connector_to(server)
            )
    assert excinfo.value.code == "disk_write_failed"


# ---------------------------------------------------------------------------
# Transport identity / environment / limits validation
# ---------------------------------------------------------------------------


def test_wrong_certificate_fails_closed(tmp_path):
    routes = {"/clip.mp4": lambda c: _send_response(c, body=PAYLOAD)}
    with _TlsServer(routes, cert=OTHER_CERT, key=OTHER_KEY) as server:
        with pytest.raises(DownloadError) as excinfo:
            download_direct_media(
                _validated(), tmp_path, limits=_limits(), connector=_connector_to(server)
            )
    assert excinfo.value.code == "tls_failed"
    assert _remaining_files(tmp_path) == []


def test_proxy_environment_does_not_redirect_traffic(tmp_path, monkeypatch):
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:1")
    monkeypatch.setenv("https_proxy", "http://127.0.0.1:1")
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    routes = {"/clip.mp4": lambda c: _send_response(c, body=PAYLOAD)}
    with _TlsServer(routes) as server:
        result = download_direct_media(
            _validated(), tmp_path, limits=_limits(), connector=_connector_to(server)
        )
    assert result.size_bytes == len(PAYLOAD)


def test_signed_initial_url_never_reaches_download(tmp_path):
    # A signed URL cannot be validated upstream; a hand-built object
    # carrying one is rejected by chain revalidation before connecting.
    manual = ValidatedUrl(
        normalized=NormalizedUrl(
            url="https://media.test/clip.mp4?token=abcsecret",
            host="media.test",
            port=443,
            path_and_query="/clip.mp4?token=abcsecret",
        ),
        addresses=(ipaddress.ip_address("127.0.0.1"),),
    )
    routes = {"/clip.mp4": lambda c: _send_response(c, body=PAYLOAD)}
    with _TlsServer(routes) as server:
        with pytest.raises(DownloadError) as excinfo:
            download_direct_media(
                manual, tmp_path, limits=_limits(), connector=_connector_to(server)
            )
    assert excinfo.value.code in ("unsafe_url", "invalid_url")
    assert "abcsecret" not in str(excinfo.value)
    assert server.requests == []


@pytest.mark.parametrize(
    "overrides",
    [
        {"max_bytes": True},
        {"max_bytes": 0},
        {"max_bytes": -5},
        {"max_bytes": 1.5},
        {"max_bytes": "1024"},
        {"connect_timeout": 0},
        {"connect_timeout": "10"},
        {"read_timeout": -1},
        {"total_deadline_seconds": False},
        {"max_duration_seconds": 0},
        {"max_duration_seconds": True},
    ],
)
def test_strict_limit_validation(tmp_path, overrides):
    with pytest.raises(ValueError):
        download_direct_media(
            _validated(), tmp_path, limits=_limits(**overrides), connector=lambda v: None
        )


@pytest.mark.parametrize("bad_redirects", [-1, True, 1.5, "3", 11, 10**9])
def test_redirect_policy_validation_at_operation_start(tmp_path, bad_redirects):
    with pytest.raises(ValueError):
        download_direct_media(
            _validated(),
            tmp_path,
            limits=_limits(max_redirects=bad_redirects),
            connector=lambda v: None,
        )
    assert _remaining_files(tmp_path) == []


# ---------------------------------------------------------------------------
# T4-B1a.1 audit remediations (A-01..A-04)
# ---------------------------------------------------------------------------


def test_a01_slow_trickle_hits_total_deadline_and_cleans_up(tmp_path):
    """Deadline must trip under steady trickle (audit probe: it did not)."""

    def handler(conn):
        conn.sendall(
            b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\nConnection: close\r\n\r\n"
        )
        try:
            for _ in range(400):
                conn.sendall(b"40\r\n" + b"x" * 64 + b"\r\n")
                time.sleep(0.03)
        except OSError:
            pass

    with _TlsServer({"/clip.mp4": handler}) as server:
        started = time.monotonic()
        with pytest.raises(DownloadError) as excinfo:
            download_direct_media(
                _validated(),
                tmp_path,
                limits=_limits(read_timeout=5, total_deadline_seconds=0.6),
                connector=_connector_to(server),
            )
        elapsed = time.monotonic() - started
    assert excinfo.value.code == "total_deadline_exceeded"
    assert elapsed < 3.0  # did not wait for the 5s read timeout or the trickle
    assert _remaining_files(tmp_path) == []


def test_a01_stall_before_headers_classifies_as_deadline_not_read_timeout(tmp_path):
    def handler(conn):
        time.sleep(1.5)  # headers arrive after the 0.4s deadline

    with _TlsServer({"/clip.mp4": handler}) as server:
        started = time.monotonic()
        with pytest.raises(DownloadError) as excinfo:
            download_direct_media(
                _validated(),
                tmp_path,
                limits=_limits(read_timeout=10, total_deadline_seconds=0.4),
                connector=_connector_to(server),
            )
        elapsed = time.monotonic() - started
    assert excinfo.value.code == "total_deadline_exceeded"
    assert elapsed < 2.0
    assert _remaining_files(tmp_path) == []


def test_a02_cancellation_during_blocked_read_is_observed_and_classified(tmp_path):
    """Cancel set mid-stall surfaces as cancelled within one bounded read."""
    first_sent = threading.Event()
    release = threading.Event()

    def handler(conn):
        conn.sendall(
            b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\nConnection: close\r\n\r\n"
        )
        conn.sendall(b"2\r\nhi\r\n")
        first_sent.set()
        release.wait(timeout=15)
        try:
            conn.sendall(b"0\r\n\r\n")
        except OSError:
            pass

    cancelled = threading.Event()
    outcome: dict = {}

    def run():
        try:
            download_direct_media(
                _validated(),
                tmp_path,
                limits=_limits(read_timeout=1.0, total_deadline_seconds=60),
                cancel_check=cancelled.is_set,
                connector=_connector_to(server),
            )
            outcome["result"] = "ok"
        except DownloadError as exc:
            outcome["code"] = exc.code

    with _TlsServer({"/clip.mp4": handler}) as server:
        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        assert first_sent.wait(timeout=10)
        cancelled.set()
        cancel_at = time.monotonic()
        release.set()
        thread.join(timeout=10)
        latency = time.monotonic() - cancel_at
    assert not thread.is_alive()
    assert outcome.get("code") == "cancelled"  # not read_timeout
    assert latency < 1.5  # bounded by the 1.0s read interval, not the stall
    assert _remaining_files(tmp_path) == []


def test_a02_cancel_callback_exception_is_secret_safe(tmp_path):
    def bad_cancel():
        raise RuntimeError("cancel boom token=sekret-xyz")

    routes = {"/clip.mp4": lambda c: _send_response(c, body=PAYLOAD)}
    with _TlsServer(routes) as server:
        with pytest.raises(DownloadError) as excinfo:
            download_direct_media(
                _validated(),
                tmp_path,
                limits=_limits(),
                cancel_check=bad_cancel,
                connector=_connector_to(server),
            )
    assert excinfo.value.code == "internal_download_error"
    assert "sekret-xyz" not in str(excinfo.value)
    assert _remaining_files(tmp_path) == []


@pytest.mark.parametrize(
    "te_value",
    ["gzip", "gzip, chunked", "chunked, gzip", "chunked, chunked", "", "chunked;", "br"],
)
def test_a03_unsupported_transfer_encodings_rejected(tmp_path, te_value):
    def handler(conn):
        head = (
            "HTTP/1.1 200 OK\r\n"
            f"Transfer-Encoding: {te_value}\r\n"
            "Connection: close\r\n\r\n"
        )
        conn.sendall(head.encode() + PAYLOAD)

    with _TlsServer({"/clip.mp4": handler}) as server:
        with pytest.raises(DownloadError) as excinfo:
            download_direct_media(
                _validated(), tmp_path, limits=_limits(), connector=_connector_to(server)
            )
    assert excinfo.value.code == "invalid_response"
    assert _remaining_files(tmp_path) == []


def test_a03_duplicate_transfer_encoding_headers_rejected(tmp_path):
    def handler(conn):
        conn.sendall(
            b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n"
            b"Transfer-Encoding: chunked\r\nConnection: close\r\n\r\n" + PAYLOAD
        )

    with _TlsServer({"/clip.mp4": handler}) as server:
        with pytest.raises(DownloadError) as excinfo:
            download_direct_media(
                _validated(), tmp_path, limits=_limits(), connector=_connector_to(server)
            )
    assert excinfo.value.code == "invalid_response"


@pytest.mark.parametrize(
    "field,bad",
    [
        ("connect_timeout", float("inf")),
        ("connect_timeout", float("-inf")),
        ("connect_timeout", float("nan")),
        ("read_timeout", float("inf")),
        ("read_timeout", float("-inf")),
        ("read_timeout", float("nan")),
        ("total_deadline_seconds", float("inf")),
        ("total_deadline_seconds", float("-inf")),
        ("total_deadline_seconds", float("nan")),
        ("read_timeout", 0),
        ("connect_timeout", -1.0),
        ("total_deadline_seconds", "30"),
        ("read_timeout", True),
    ],
)
def test_a04_nonfinite_and_malformed_limits_rejected_before_io(tmp_path, field, bad):
    connector_calls: list = []

    def spy_connector(validated):
        connector_calls.append(validated)
        raise AssertionError("connector must not be called for invalid limits")

    with pytest.raises(ValueError):
        download_direct_media(
            _validated(),
            tmp_path,
            limits=_limits(**{field: bad}),
            connector=spy_connector,
        )
    assert connector_calls == []  # validation precedes all I/O
    assert _remaining_files(tmp_path) == []
    assert list(tmp_path.rglob(".dl-*")) == []  # not even staging was created
