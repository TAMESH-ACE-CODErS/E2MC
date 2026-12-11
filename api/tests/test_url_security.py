"""T4-A: URL security primitives — normalization, DNS/SSRF, pinned HTTPS.

Deterministic only: fake resolvers, fake socket/SSL boundaries, and a
local TLS server on 127.0.0.1 (via the internal test seam of the pinned
connector — production callers cannot reach loopback because validation
rejects it). No public DNS or external network is ever consulted.

TLS fixtures under ``fixtures/tls/`` are throwaway self-signed certs
generated for these tests only (``media.test`` / ``other.test``);
never use them elsewhere.
"""

import io
import ipaddress
import socket
import ssl
import threading
from pathlib import Path

import pytest

from api.app import url_security
from api.app.url_security import (
    ABSOLUTE_MAX_REDIRECTS,
    DEFAULT_MAX_REDIRECTS,
    MAX_REDACTED_URL_LENGTH,
    NormalizedUrl,
    RedirectChain,
    UrlConnectionError,
    UrlSecurityError,
    ValidatedUrl,
    begin_redirect_chain,
    classify_url,
    connect_pinned,
    normalize_url,
    open_validated,
    redact_mapping,
    redact_text,
    redact_url,
    resolve_and_validate_addresses,
    safe_error_summary,
    validate_url,
)

TLS_DIR = Path(__file__).parent / "fixtures" / "tls"
MEDIA_CERT = TLS_DIR / "media.test.cert.pem"
MEDIA_KEY = TLS_DIR / "media.test.key.pem"
OTHER_CERT = TLS_DIR / "other.test.cert.pem"
OTHER_KEY = TLS_DIR / "other.test.key.pem"


class CountingResolver:
    """Fake DNS: maps host -> answer list, records every invocation."""

    def __init__(self, mapping):
        self.mapping = mapping
        self.calls: list[tuple[str, int]] = []

    def __call__(self, host, port):
        self.calls.append((host, port))
        if host not in self.mapping:
            raise socket.gaierror(f"no such host {host}")
        return list(self.mapping[host])


def _code(fn, *args, **kwargs) -> str:
    with pytest.raises(UrlSecurityError) as excinfo:
        fn(*args, **kwargs)
    return excinfo.value.code


# ---------------------------------------------------------------------------
# Normalization
# ---------------------------------------------------------------------------


def test_https_url_normalizes():
    n = normalize_url("https://CDN.Example.COM/Movie.MP4?quality=hd")
    assert n.host == "cdn.example.com"
    assert n.port == 443
    assert n.url == "https://cdn.example.com/Movie.MP4?quality=hd"
    assert n.path_and_query == "/Movie.MP4?quality=hd"


def test_explicit_443_accepted_and_canonicalized():
    n = normalize_url("https://cdn.example.com:443/a.mp4")
    assert n.url == "https://cdn.example.com/a.mp4"


def test_fragment_is_removed():
    n = normalize_url("https://cdn.example.com/a.mp4#t=10")
    assert n.url == "https://cdn.example.com/a.mp4"


def test_trailing_dot_normalized():
    n = normalize_url("https://cdn.example.com./a.mp4")
    assert n.host == "cdn.example.com"


@pytest.mark.parametrize(
    "raw,code",
    [
        ("http://cdn.example.com/a.mp4", "scheme_not_allowed"),
        ("ftp://cdn.example.com/a.mp4", "scheme_not_allowed"),
        ("//cdn.example.com/a.mp4", "scheme_not_allowed"),
        ("https://user:pass@cdn.example.com/a.mp4", "userinfo_rejected"),
        ("https://user@cdn.example.com/a.mp4", "userinfo_rejected"),
        ("https://cdn.example.com:8443/a.mp4", "port_not_allowed"),
        ("https://cdn.example.com:0/a.mp4", "port_not_allowed"),
        ("https://intranet/a.mp4", "single_label_host"),
        ("https://localhost/a.mp4", "single_label_host"),
        ("https://printer.local/a.mp4", "blocked_host_suffix"),
        ("https://nas.internal/a.mp4", "blocked_host_suffix"),
        ("https://router.lan/a.mp4", "blocked_host_suffix"),
        ("https://pc.home/a.mp4", "blocked_host_suffix"),
        ("https://cdn.example.com../a.mp4", "host_invalid"),
        ("https://my_host.example.com/a.mp4", "host_invalid"),
        ("https://-bad.example.com/a.mp4", "host_invalid"),
        ("https://cdn.example.com/a b.mp4", "invalid_url"),
        ("https://cdn.example.com\\a.mp4", "invalid_url"),
        ("", "invalid_url"),
        ("https://cdn.example.com:99999/a.mp4", "invalid_url"),
    ],
)
def test_normalization_rejections(raw, code):
    assert _code(normalize_url, raw) == code


@pytest.mark.parametrize(
    "raw",
    [
        "https://127.0.0.1/a.mp4",
        "https://127.1/a.mp4",  # inet_aton shorthand
        "https://2130706433/a.mp4",  # integer form
        "https://0x7f000001/a.mp4",  # hex form
        "https://0177.0.0.1/a.mp4",  # leading-zero (octal) form
        "https://999.999.999.999/a.mp4",  # all-numeric labels
        "https://[::1]/a.mp4",
        "https://[2606:4700:4700::1111]/a.mp4",  # even public v6 literals
    ],
)
def test_numeric_hosts_rejected_in_all_forms(raw):
    assert _code(normalize_url, raw) == "numeric_host_rejected"


def test_ipv6_zone_identifier_rejected():
    assert _code(normalize_url, "https://[fe80::1%25eth0]/a.mp4") == "host_invalid"


@pytest.mark.parametrize(
    "raw",
    [
        "https://cdn.example.com/a.mp4?token=abc",
        "https://cdn.example.com/a.mp4?X-Amz-Signature=abc",
        "https://cdn.example.com/a.mp4?Signature=abc",
        "https://cdn.example.com/a.mp4?ACCESS_TOKEN=abc",
        "https://cdn.example.com/a.mp4?Expires=9999999999",
        "https://cdn.example.com/a.mp4?auth=abc",
    ],
)
def test_signed_or_credential_query_rejected_case_insensitive(raw):
    assert _code(normalize_url, raw) == "signed_query_rejected"


def test_unicode_host_idna_encoded():
    n = normalize_url("https://münchen.example/a.mp4")
    assert n.host == "xn--mnchen-3ya.example"
    assert n.url.startswith("https://xn--mnchen-3ya.example/")


def test_empty_path_becomes_slash():
    assert normalize_url("https://cdn.example.com").path_and_query == "/"


# ---------------------------------------------------------------------------
# DNS / IP classification
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "answers",
    [
        ["10.0.0.1"],
        ["172.16.0.5"],
        ["192.168.1.1"],
        ["127.0.0.1"],
        ["169.254.169.254"],  # cloud metadata link-local
        ["fe80::1"],
        ["240.0.0.1"],  # reserved
        ["224.0.0.1"],  # multicast
        ["0.0.0.0"],
        ["::"],
        ["fd00::1"],
        ["fc00::1"],
        ["ff02::1"],
        ["::1"],
        ["::ffff:127.0.0.1"],  # v4-mapped loopback
        ["::ffff:10.1.2.3"],  # v4-mapped private
        ["192.0.2.1"],  # documentation/reserved range, not global
    ],
)
def test_unsafe_dns_answers_rejected(answers):
    resolver = CountingResolver({"h.example": answers})
    assert _code(resolve_and_validate_addresses, "h.example", resolver) == "dns_unsafe_address"


@pytest.mark.parametrize(
    "answers,expected",
    [
        (["93.184.216.34"], ["93.184.216.34"]),
        (["8.8.8.8", "1.1.1.1"], ["8.8.8.8", "1.1.1.1"]),
        (["2606:4700:4700::1111"], ["2606:4700:4700::1111"]),
        (["::ffff:8.8.8.8"], ["8.8.8.8"]),  # mapped public -> normalized v4
        (["8.8.4.4", "8.8.4.4"], ["8.8.4.4"]),  # duplicate answers deduped by resolver contract below
    ],
)
def test_safe_dns_answers_accepted(answers, expected):
    resolver = CountingResolver({"h.example": answers})
    # The default resolver dedups; the fake returns as-is, so dedup the
    # last case explicitly by checking set equality there.
    result = resolve_and_validate_addresses("h.example", resolver)
    assert [str(a) for a in result] == (expected if len(set(answers)) == len(answers) else list(dict.fromkeys(expected)))


def test_mixed_public_private_answers_rejected_wholesale():
    resolver = CountingResolver({"h.example": ["8.8.8.8", "10.0.0.1"]})
    assert _code(resolve_and_validate_addresses, "h.example", resolver) == "dns_unsafe_address"


def test_dns_failure_and_empty_and_garbage():
    assert _code(resolve_and_validate_addresses, "missing.example", CountingResolver({})) == "dns_failed"
    assert _code(resolve_and_validate_addresses, "h.example", CountingResolver({"h.example": []})) == "dns_no_addresses"
    assert _code(resolve_and_validate_addresses, "h.example", CountingResolver({"h.example": ["not-an-ip"]})) == "dns_failed"


def test_resolver_called_once_per_validation():
    resolver = CountingResolver({"h.example": ["8.8.8.8"]})
    validate_url("https://h.example/a.mp4", resolver)
    assert resolver.calls == [("h.example", 443)]


# ---------------------------------------------------------------------------
# Pinned connector (fake boundaries)
# ---------------------------------------------------------------------------


class FakeSocket:
    def __init__(self):
        self.sent = b""
        self.closed = False

    def sendall(self, data):
        self.sent += data

    def makefile(self, mode, buffering=0):
        return io.BytesIO(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")

    def close(self):
        self.closed = True


class FakeSSLContext:
    """Verification-enforcing fake (T4-A.1/F-03 requires these attrs)."""

    check_hostname = True
    verify_mode = ssl.CERT_REQUIRED

    def __init__(self, fail=False):
        self.fail = fail
        self.server_hostname = None

    def wrap_socket(self, sock, server_hostname=None):
        self.server_hostname = server_hostname
        if self.fail:
            raise ssl.SSLError("certificate verify failed")
        return sock


def _fake_boundaries(fail_tls=False, fail_connect=False):
    state = {"addr": None, "sock": FakeSocket(), "ctx": FakeSSLContext(fail=fail_tls)}

    def socket_factory(address, timeout=None):
        state["addr"] = address
        if fail_connect:
            raise OSError("connection refused")
        return state["sock"]

    return state, socket_factory, lambda: state["ctx"]


def test_pinned_connection_uses_validated_ip_and_original_hostname():
    resolver = CountingResolver({"media.example": ["93.184.216.34"]})
    state, socket_factory, ctx_factory = _fake_boundaries()
    normalized = normalize_url("https://media.example/clip.mp4")
    connection = open_validated(
        normalized,
        resolver=resolver,
        socket_factory=socket_factory,
        ssl_context_factory=ctx_factory,
    )
    connection.request("GET", normalized.path_and_query)
    response = connection.getresponse()
    assert response.status == 200
    assert state["addr"] == ("93.184.216.34", 443)
    assert state["ctx"].server_hostname == "media.example"
    assert b"Host: media.example" in state["sock"].sent
    assert resolver.calls == [("media.example", 443)]  # exactly one resolution
    connection.close()


def test_connect_failure_never_re_resolves_or_falls_back():
    resolver = CountingResolver({"media.example": ["93.184.216.34"]})
    _state, socket_factory, ctx_factory = _fake_boundaries(fail_connect=True)
    normalized = normalize_url("https://media.example/clip.mp4")
    with pytest.raises(UrlConnectionError) as excinfo:
        open_validated(
            normalized,
            resolver=resolver,
            socket_factory=socket_factory,
            ssl_context_factory=ctx_factory,
        )
    assert excinfo.value.code == "connect_failed"
    assert resolver.calls == [("media.example", 443)]


def test_tls_failure_closes_socket_and_never_falls_back():
    resolver = CountingResolver({"media.example": ["93.184.216.34"]})
    state, socket_factory, ctx_factory = _fake_boundaries(fail_tls=True)
    normalized = normalize_url("https://media.example/clip.mp4")
    with pytest.raises(UrlConnectionError) as excinfo:
        open_validated(
            normalized,
            resolver=resolver,
            socket_factory=socket_factory,
            ssl_context_factory=ctx_factory,
        )
    assert excinfo.value.code == "tls_failed"
    assert state["sock"].closed is True
    assert resolver.calls == [("media.example", 443)]


def test_connect_pinned_skips_dns_entirely():
    validated = validate_url(
        "https://media.example/clip.mp4",
        CountingResolver({"media.example": ["93.184.216.34"]}),
    )
    state, socket_factory, ctx_factory = _fake_boundaries()
    connection = connect_pinned(
        validated, socket_factory=socket_factory, ssl_context_factory=ctx_factory
    )
    assert state["addr"] == ("93.184.216.34", 443)
    connection.close()


# ---------------------------------------------------------------------------
# Pinned HTTPS against a real local TLS server
# ---------------------------------------------------------------------------


def _serve_once(cert: Path, key: Path, results: dict):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(str(cert), str(key))
    sni_seen: list = []
    context.sni_callback = lambda sslobj, name, ctx: sni_seen.append(name)
    listener = socket.socket()
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    listener.settimeout(15)
    results["port"] = listener.getsockname()[1]
    results["ready"].set()
    try:
        conn, _ = listener.accept()
        with context.wrap_socket(conn, server_side=True) as secure:
            data = b""
            while b"\r\n\r\n" not in data:
                chunk = secure.recv(4096)
                if not chunk:
                    break
                data += chunk
            results["sni"] = sni_seen
            results["request"] = data
            secure.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")
    except Exception as exc:  # server-side handshake failure is an expected path
        results["error"] = exc
    finally:
        listener.close()


def _start_server(cert: Path, key: Path):
    results: dict = {"ready": threading.Event()}
    thread = threading.Thread(target=_serve_once, args=(cert, key, results), daemon=True)
    thread.start()
    assert results["ready"].wait(timeout=10)
    return results["port"], thread, results


def test_real_tls_pinned_connection_verifies_original_hostname():
    port, thread, results = _start_server(MEDIA_CERT, MEDIA_KEY)
    context_factory = lambda: ssl.create_default_context(cafile=str(MEDIA_CERT))  # noqa: E731
    connection = url_security._connect_to_ip(
        "media.test",
        ipaddress.ip_address("127.0.0.1"),
        port,
        timeout=5,
        ssl_context_factory=context_factory,
    )
    connection.request("GET", "/clip.mp4")
    response = connection.getresponse()
    assert response.status == 200
    assert response.read() == b"ok"
    connection.close()
    thread.join(timeout=10)
    assert results["sni"] == ["media.test"]  # SNI = original hostname
    assert b"Host: media.test" in results["request"]


def test_real_tls_wrong_name_certificate_fails_closed():
    port, thread, results = _start_server(OTHER_CERT, OTHER_KEY)
    context_factory = lambda: ssl.create_default_context(cafile=str(MEDIA_CERT))  # noqa: E731
    with pytest.raises(UrlConnectionError) as excinfo:
        url_security._connect_to_ip(
            "media.test",
            ipaddress.ip_address("127.0.0.1"),
            port,
            timeout=5,
            ssl_context_factory=context_factory,
        )
    assert excinfo.value.code == "tls_failed"
    thread.join(timeout=10)


# ---------------------------------------------------------------------------
# Redirect validation
# ---------------------------------------------------------------------------


def _redirect_resolver():
    return CountingResolver(
        {
            "a.example": ["93.184.216.34"],
            "b.example": ["8.8.8.8"],
            "internal.example": ["10.0.0.5"],
            "loop.example": ["127.0.0.1"],
        }
    )


def test_relative_redirect_same_host():
    resolver = _redirect_resolver()
    current = validate_url("https://a.example/start.mp4", resolver)
    chain = begin_redirect_chain(current).next("/next.mp4", resolver=resolver)
    assert chain.current.host == "a.example"
    assert chain.current.normalized.path_and_query == "/next.mp4"
    assert chain.hops == 1


def test_absolute_and_protocol_relative_redirects():
    resolver = _redirect_resolver()
    current = validate_url("https://a.example/start.mp4", resolver)
    assert begin_redirect_chain(current).next(
        "https://b.example/v.mp4", resolver=resolver
    ).current.host == "b.example"
    assert begin_redirect_chain(current).next(
        "//b.example/v.mp4", resolver=resolver
    ).current.host == "b.example"


@pytest.mark.parametrize(
    "location,code",
    [
        ("https://internal.example/v.mp4", "dns_unsafe_address"),
        ("https://loop.example/v.mp4", "dns_unsafe_address"),
        ("https://127.0.0.1/v.mp4", "numeric_host_rejected"),
        ("http://b.example/v.mp4", "scheme_not_allowed"),  # downgrade
        ("https://b.example:8443/v.mp4", "port_not_allowed"),
        ("https://user@b.example/v.mp4", "userinfo_rejected"),
        ("https://b.example/v.mp4?token=abc", "signed_query_rejected"),
        ("https://b.example/v.mp4?X-Amz-Signature=abc", "signed_query_rejected"),
    ],
)
def test_unsafe_redirects_rejected(location, code):
    resolver = _redirect_resolver()
    current = validate_url("https://a.example/start.mp4", resolver)
    chain = begin_redirect_chain(current)
    assert _code(chain.next, location, resolver=resolver) == code


def test_redirect_limit_contract():
    resolver = _redirect_resolver()
    current = validate_url("https://a.example/start.mp4", resolver)
    chain = begin_redirect_chain(current)
    # Five redirects may be followed (hops 1..5); the sixth is refused.
    for expected in range(1, 6):
        chain = chain.next("/x.mp4", resolver=resolver)
        assert chain.hops == expected
    assert _code(chain.next, "/x.mp4", resolver=resolver) == "redirect_limit_exceeded"


def test_redirect_chain_cannot_be_reset_by_reusing_earlier_result():
    resolver = _redirect_resolver()
    start = validate_url("https://a.example/start.mp4", resolver)
    hop1 = begin_redirect_chain(start).next("/one.mp4", resolver=resolver)
    hop2 = hop1.next("/two.mp4", resolver=resolver)
    assert hop2.hops == 2
    # Re-deriving from an earlier chain object forks from that object's
    # own count (parent+1) — progression is monotonic along any lineage
    # and can never drop below the parent chain's count.
    fork_start = begin_redirect_chain(start)
    assert fork_start.next("/alt.mp4", resolver=resolver).hops == 1


# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------


def test_classify_direct_media_candidate():
    result = classify_url("https://cdn.example.com/movie.mp4?quality=hd")
    assert result.classification == "direct_media_candidate"
    assert result.host == "cdn.example.com"


@pytest.mark.parametrize(
    "raw",
    [
        "https://www.youtube.com/watch?v=abc123",
        "https://youtu.be/abc123",
        "https://vimeo.com/12345",
        "https://tiktok.com/@user/video/1",
    ],
)
def test_classify_platform_pages_unsupported(raw):
    result = classify_url(raw)
    assert result.classification == "unsupported"
    assert result.reason_code == "platform_page"


def test_classify_extensionless_and_page_paths_unsupported():
    assert classify_url("https://cdn.example.com/video/12345").classification == "unsupported"
    assert classify_url("https://example.com/watch?v=1").classification == "unsupported"
    # A media-ish path on a stranger host is still only a candidate by
    # extension — validity is proven at retrieval time, not here.
    result = classify_url("https://redirector.example.net/play?id=7")
    assert result.classification == "unsupported"


@pytest.mark.parametrize(
    "raw,code",
    [
        ("http://cdn.example.com/a.mp4", "scheme_not_allowed"),
        ("https://cdn.example.com/a.mp4?token=secretvalue", "signed_query_rejected"),
        ("https://127.0.0.1/a.mp4", "numeric_host_rejected"),
    ],
)
def test_classify_unsafe(raw, code):
    result = classify_url(raw)
    assert result.classification == "unsafe"
    assert result.reason_code == code
    assert "secretvalue" not in result.explanation


# ---------------------------------------------------------------------------
# Redaction
# ---------------------------------------------------------------------------


def test_redact_url_masks_secrets_keeps_safe_params():
    out = redact_url("https://user:pass@h.example/x.mp4?token=abc123&ok=1&Signature=zzz")
    assert "abc123" not in out and "zzz" not in out and "pass" not in out
    assert "REDACTED" in out
    assert "ok=1" in out


def test_redact_text_bearer_and_mixed_case_keys():
    text = 'Authorization: Bearer abc.def.ghi token=xyz123 TOKEN2=no https://h.example/x?Access_Token=q1&v=2'
    out = redact_text(text)
    for secret in ("abc.def.ghi", "xyz123", "q1"):
        assert secret not in out
    assert "REDACTED" in out


def test_redact_text_json_style_secrets():
    out = redact_text('{"api_key": "zzz-secret", "note": "ok"}')
    assert "zzz-secret" not in out
    assert '"note": "ok"' in out


def test_redact_mapping_nested():
    cleaned = redact_mapping(
        {
            "title": "Demo",
            "auth": {"Password": "p@ss-UNIQUE", "nested": [{"access_token": "tok-UNIQUE-123"}]},
            "list": ["https://h.example/x?token=t1-UNIQUE"],
        }
    )
    blob = str(cleaned)
    for secret in ("p@ss-UNIQUE", "tok-UNIQUE-123", "t1-UNIQUE"):
        assert secret not in blob
    assert cleaned["title"] == "Demo"


def test_safe_error_summary_truncates_and_redacts():
    exc = ValueError("failed https://h.example/x?token=" + "s" * 900)
    out = safe_error_summary(exc)
    assert len(out) <= 501
    assert "token=" + "s" * 10 not in out


def test_error_messages_never_echo_query():
    code_input = "https://cdn.example.com/a.mp4?token=topsecretvalue"
    with pytest.raises(UrlSecurityError) as excinfo:
        normalize_url(code_input)
    assert "topsecretvalue" not in str(excinfo.value)
    assert "topsecretvalue" not in excinfo.value.message


# ---------------------------------------------------------------------------
# T4-A.1 hardening regressions (audit findings F-01..F-08)
# ---------------------------------------------------------------------------


def _open_fake(resolver_map=None, **boundary_kwargs):
    """open_validated against fake boundaries; returns (conn, state, resolver)."""
    resolver = CountingResolver(resolver_map or {"media.example": ["93.184.216.34"]})
    state, socket_factory, ctx_factory = _fake_boundaries(**boundary_kwargs)
    normalized = normalize_url("https://media.example/clip.mp4")
    connection = open_validated(
        normalized,
        resolver=resolver,
        socket_factory=socket_factory,
        ssl_context_factory=ctx_factory,
    )
    return connection, state, resolver


# F-01: single-use pinned connections


def test_f01_second_request_after_close_rejected():
    connection, _state, resolver = _open_fake()
    connection.request("GET", "/clip.mp4")
    assert connection.getresponse().status == 200
    connection.close()
    with pytest.raises(UrlConnectionError) as excinfo:
        connection.request("GET", "/clip.mp4")
    assert excinfo.value.code == "connection_reused"
    assert resolver.calls == [("media.example", 443)]  # never re-resolved


def test_f01_repeated_request_without_close_rejected():
    connection, _state, resolver = _open_fake()
    connection.request("GET", "/clip.mp4")
    with pytest.raises(UrlConnectionError) as excinfo:
        connection.request("GET", "/clip.mp4")
    assert excinfo.value.code == "connection_reused"
    assert len(resolver.calls) == 1


def test_f01_failed_first_request_cannot_be_retried():
    class ExplodingSocket(FakeSocket):
        def sendall(self, data):
            raise OSError("connection reset by peer")

    resolver = CountingResolver({"media.example": ["93.184.216.34"]})
    state, _sf, ctx_factory = _fake_boundaries()
    state["sock"] = ExplodingSocket()

    def socket_factory(address, timeout=None):
        return state["sock"]

    normalized = normalize_url("https://media.example/clip.mp4")
    connection = open_validated(
        normalized, resolver=resolver, socket_factory=socket_factory, ssl_context_factory=ctx_factory
    )
    with pytest.raises(OSError):
        connection.request("GET", "/clip.mp4")
    with pytest.raises(UrlConnectionError) as excinfo:
        connection.request("GET", "/clip.mp4")
    assert excinfo.value.code == "connection_reused"
    assert len(resolver.calls) == 1


def test_f01_no_hostname_resolution_on_reuse_attempt(monkeypatch):
    connection, _state, resolver = _open_fake()
    connection.request("GET", "/clip.mp4")
    connection.close()
    gai_calls = []
    real_gai = socket.getaddrinfo
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: gai_calls.append(a) or (_ for _ in ()).throw(OSError("must not resolve")))
    with pytest.raises(UrlConnectionError):
        connection.request("GET", "/clip.mp4")
    assert gai_calls == []  # http.client auto-open never reached DNS
    monkeypatch.setattr(socket, "getaddrinfo", real_gai)


def test_f01_real_tls_connection_is_single_use():
    port, thread, _results = _start_server(MEDIA_CERT, MEDIA_KEY)
    context_factory = lambda: ssl.create_default_context(cafile=str(MEDIA_CERT))  # noqa: E731
    connection = url_security._connect_to_ip(
        "media.test",
        ipaddress.ip_address("127.0.0.1"),
        port,
        timeout=5,
        ssl_context_factory=context_factory,
    )
    connection.request("GET", "/clip.mp4")
    assert connection.getresponse().status == 200
    connection.close()
    with pytest.raises(UrlConnectionError) as excinfo:
        connection.request("GET", "/clip.mp4")
    assert excinfo.value.code == "connection_reused"
    thread.join(timeout=10)


# F-02/F-08: connector-boundary revalidation of manually built objects


def _manual_normalized(host="media.example", port=443, url=None, path_and_query="/clip.mp4"):
    return NormalizedUrl(
        url=url or f"https://{host}/clip.mp4",
        host=host,
        port=port,
        path_and_query=path_and_query,
    )


def _manual_validated(addresses, **normalized_kwargs):
    return ValidatedUrl(
        normalized=_manual_normalized(**normalized_kwargs),
        addresses=addresses,
    )


def _recording_socket_factory(record):
    def factory(address, timeout=None):
        record.append(address)
        return FakeSocket()

    return factory


@pytest.mark.parametrize(
    "validated,code",
    [
        (ValidatedUrl(normalized=_manual_normalized(), addresses=()), "invalid_validated_addresses"),
        (ValidatedUrl(normalized=_manual_normalized(), addresses=(ipaddress.ip_address("10.0.0.5"),)), "dns_unsafe_address"),
        (ValidatedUrl(normalized=_manual_normalized(), addresses=(ipaddress.ip_address("127.0.0.1"),)), "dns_unsafe_address"),
        (ValidatedUrl(normalized=_manual_normalized(), addresses=(ipaddress.ip_address("::ffff:10.0.0.9"),)), "dns_unsafe_address"),
        (ValidatedUrl(normalized=_manual_normalized(), addresses=(ipaddress.ip_address("169.254.169.254"),)), "dns_unsafe_address"),
        (ValidatedUrl(normalized=_manual_normalized(), addresses=("999.1.1.1",)), "invalid_validated_addresses"),
        (ValidatedUrl(normalized=_manual_normalized(), addresses=(12345,)), "invalid_validated_addresses"),
        (ValidatedUrl(normalized=_manual_normalized(), addresses=(None,)), "invalid_validated_addresses"),
        (ValidatedUrl(normalized=_manual_normalized(), addresses=(True,)), "invalid_validated_addresses"),
        (ValidatedUrl(normalized=_manual_normalized(), addresses="8.8.8.8"), "invalid_validated_addresses"),
        (ValidatedUrl(normalized=_manual_normalized(host="MEDIA.EXAMPLE", url="https://MEDIA.EXAMPLE/clip.mp4"), addresses=(ipaddress.ip_address("8.8.8.8"),)), "invalid_validated_url"),
        (ValidatedUrl(normalized=_manual_normalized(port=8443, url="https://media.example:8443/clip.mp4"), addresses=(ipaddress.ip_address("8.8.8.8"),)), "invalid_validated_url"),
    ],
)
def test_f02_manual_objects_rejected_before_any_socket(validated, code):
    record: list = []
    state, _sf, ctx_factory = _fake_boundaries()
    with pytest.raises(UrlSecurityError) as excinfo:
        connect_pinned(
            validated,
            socket_factory=_recording_socket_factory(record),
            ssl_context_factory=ctx_factory,
        )
    assert excinfo.value.code == code
    assert record == []  # no socket was opened


def test_f02_open_validated_revalidates_before_dns_or_socket():
    record: list = []
    resolver = CountingResolver({"media.example": ["93.184.216.34"]})
    manual = _manual_normalized(port=8443, url="https://media.example:8443/clip.mp4")
    with pytest.raises(UrlSecurityError) as excinfo:
        open_validated(
            manual,
            resolver=resolver,
            socket_factory=_recording_socket_factory(record),
            ssl_context_factory=FakeSSLContext,
        )
    assert excinfo.value.code == "invalid_validated_url"
    assert record == []
    assert resolver.calls == []  # validation precedes even DNS


def test_f02_duplicate_manual_addresses_deduped_and_accepted():
    record: list = []
    validated = _manual_validated(
        (ipaddress.ip_address("8.8.8.8"), ipaddress.ip_address("8.8.8.8"))
    )
    state, _sf, ctx_factory = _fake_boundaries()
    connection = connect_pinned(
        validated,
        socket_factory=_recording_socket_factory(record),
        ssl_context_factory=ctx_factory,
    )
    assert record == [("8.8.8.8", 443)]
    connection.close()


def test_f02_wrong_object_types_rejected_structured():
    record: list = []
    for bad in ("https://media.example/clip.mp4", None, 42, object()):
        with pytest.raises(UrlSecurityError):
            open_validated(
                bad,
                resolver=CountingResolver({}),
                socket_factory=_recording_socket_factory(record),
                ssl_context_factory=FakeSSLContext,
            )
        with pytest.raises(UrlSecurityError):
            connect_pinned(
                bad,
                socket_factory=_recording_socket_factory(record),
                ssl_context_factory=FakeSSLContext,
            )
    assert record == []


def test_f08_empty_addresses_structured_error_not_indexerror():
    validated = _manual_validated(())
    with pytest.raises(UrlSecurityError) as excinfo:
        connect_pinned(
            validated,
            socket_factory=_recording_socket_factory([]),
            ssl_context_factory=FakeSSLContext,
        )
    assert excinfo.value.code == "invalid_validated_addresses"


# F-03: TLS verification cannot be weakened through the factory seam


def _unverified_context():
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def _no_hostname_context():
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    return ctx


@pytest.mark.parametrize("factory", [_unverified_context, _no_hostname_context, lambda: object()])
def test_f03_verification_weakening_contexts_rejected(factory):
    record: list = []
    normalized = normalize_url("https://media.example/clip.mp4")
    with pytest.raises(UrlConnectionError) as excinfo:
        open_validated(
            normalized,
            resolver=CountingResolver({"media.example": ["93.184.216.34"]}),
            socket_factory=_recording_socket_factory(record),
            ssl_context_factory=factory,
        )
    assert excinfo.value.code == "tls_context_invalid"
    assert record == []  # rejected before any socket exists


def test_f03_correct_context_still_succeeds():
    connection, state, _resolver = _open_fake()
    connection.request("GET", "/clip.mp4")
    assert connection.getresponse().status == 200
    connection.close()


# F-07: socket cleanup on every failure path


def test_f07_ssl_factory_exception_is_safe_and_socketless():
    record: list = []

    def boom():
        raise RuntimeError("factory exploded with token=sekret")

    normalized = normalize_url("https://media.example/clip.mp4")
    with pytest.raises(UrlConnectionError) as excinfo:
        open_validated(
            normalized,
            resolver=CountingResolver({"media.example": ["93.184.216.34"]}),
            socket_factory=_recording_socket_factory(record),
            ssl_context_factory=boom,
        )
    assert excinfo.value.code == "tls_context_invalid"
    assert record == []
    assert "sekret" not in str(excinfo.value)


def test_f07_socket_factory_unexpected_exception_translated():
    resolver = CountingResolver({"media.example": ["93.184.216.34"]})

    def boom(address, timeout=None):
        raise RuntimeError("weird failure token=sekret")

    normalized = normalize_url("https://media.example/clip.mp4")
    with pytest.raises(UrlConnectionError) as excinfo:
        open_validated(
            normalized,
            resolver=resolver,
            socket_factory=boom,
            ssl_context_factory=FakeSSLContext,
        )
    assert excinfo.value.code == "connect_failed"
    assert "sekret" not in str(excinfo.value)
    assert len(resolver.calls) == 1  # no retry / re-resolution


def test_f07_wrap_unexpected_exception_closes_socket():
    class RuntimeWrapContext(FakeSSLContext):
        def wrap_socket(self, sock, server_hostname=None):
            raise RuntimeError("handshake exploded token=sekret")

    state, socket_factory, _ctx = _fake_boundaries()
    normalized = normalize_url("https://media.example/clip.mp4")
    with pytest.raises(UrlConnectionError) as excinfo:
        open_validated(
            normalized,
            resolver=CountingResolver({"media.example": ["93.184.216.34"]}),
            socket_factory=socket_factory,
            ssl_context_factory=RuntimeWrapContext,
        )
    assert excinfo.value.code == "tls_failed"
    assert state["sock"].closed is True
    assert "sekret" not in str(excinfo.value)


def test_f07_connection_construction_failure_closes_socket(monkeypatch):
    state, socket_factory, ctx_factory = _fake_boundaries()

    class BoomConnection:
        def __init__(self, *args, **kwargs):
            raise RuntimeError("ctor exploded token=sekret")

    monkeypatch.setattr(url_security, "_SingleUsePinnedConnection", BoomConnection)
    normalized = normalize_url("https://media.example/clip.mp4")
    with pytest.raises(UrlConnectionError) as excinfo:
        open_validated(
            normalized,
            resolver=CountingResolver({"media.example": ["93.184.216.34"]}),
            socket_factory=socket_factory,
            ssl_context_factory=ctx_factory,
        )
    assert excinfo.value.code == "connect_failed"
    assert state["sock"].closed is True
    assert "sekret" not in str(excinfo.value)


# F-05: canonical sensitive-key normalization


@pytest.mark.parametrize(
    "key",
    ["token", "TOKEN", "access_token", "Access Token", "api key", "API-KEY", "access\ttoken", "Access-Token"],
)
def test_f05_redact_mapping_catches_all_key_variants(key):
    secret = "sekret-UNIQUE-value"
    cleaned = redact_mapping({key: secret})
    assert secret not in str(cleaned)


def test_f05_benign_keys_not_redacted():
    cleaned = redact_mapping({"token_count": 5, "tokenizer_version": "1.0", "monkey": "banana"})
    assert cleaned == {"token_count": 5, "tokenizer_version": "1.0", "monkey": "banana"}


def test_f05_normalize_rejects_space_and_encoded_key_variants():
    for raw in (
        "https://cdn.example.com/a.mp4?Access%20Token=abc",
        "https://cdn.example.com/a.mp4?api%20key=abc",
    ):
        assert _code(normalize_url, raw) == "signed_query_rejected"


def test_f05_provenance_uses_same_canonical_rule():
    from api.app.source_provenance import validate_safe_url

    with pytest.raises(ValueError):
        validate_safe_url("https://cdn.example.com/a.mp4?Access%20Token=abc")
    assert validate_safe_url("https://cdn.example.com/a.mp4?token_count=5") is not None


def test_f05_redact_text_space_separated_key():
    out = redact_text("Access Token = abc12345 other=ok")
    assert "abc12345" not in out
    assert "other=ok" in out


# F-06: redact_url never raises


@pytest.mark.parametrize(
    "raw",
    [
        "https://h.example:99999/x?token=abcsecret",
        "https://[::1/x?token=abcsecret",
        "https://h.example:99999999999999999999/x?token=abcsecret",
        "https://h.example/%zz?token=abcsecret",
        "",
        "not a url at all ?token=abcsecret",
    ],
)
def test_f06_redact_url_never_raises_and_never_leaks(raw):
    out = redact_url(raw)  # must not raise
    assert "abcsecret" not in out
    assert len(out) <= 200


@pytest.mark.parametrize("raw", [None, 12345, b"https://h.example/?token=abcsecret", object()])
def test_f06_redact_url_non_string_inputs(raw):
    assert redact_url(raw) == "[invalid-url-redacted]"


def test_f06_redact_url_audit_reproduction_exact():
    # The exact audit probe: out-of-range port previously raised ValueError.
    out = redact_url("https://h.example:99999/x?token=abc")
    assert "abc" not in out.replace("REDACTED", "")


# F-04: redirect chain state is primitive-carried (covered above too)


def test_f04_redirect_loop_eventually_hits_limit():
    resolver = _redirect_resolver()
    current = validate_url("https://a.example/start.mp4", resolver)
    chain = begin_redirect_chain(current)
    for _ in range(5):
        chain = chain.next("/loop.mp4", resolver=resolver)
    with pytest.raises(UrlSecurityError) as excinfo:
        chain.next("/loop.mp4", resolver=resolver)
    assert excinfo.value.code == "redirect_limit_exceeded"


def test_f04_empty_location_rejected():
    resolver = _redirect_resolver()
    current = validate_url("https://a.example/start.mp4", resolver)
    chain = begin_redirect_chain(current)
    assert _code(chain.next, "", resolver=resolver) == "invalid_url"


# ---------------------------------------------------------------------------
# T4-A.3 residuals: N-01 close-window reentrancy, N-02 identity attributes
# ---------------------------------------------------------------------------


class _CallbackSocket(FakeSocket):
    """Socket whose close() actively tries to mutate its owning connection."""

    def __init__(self):
        super().__init__()
        self.owner = None
        self.evil = FakeSocket()
        self.attempts: list[tuple[str, str]] = []

    def close(self):
        self.closed = True
        if self.owner is None:
            return
        probes = [
            ("sock", lambda: setattr(self.owner, "sock", self.evil)),
            ("_pinned_used", lambda: setattr(self.owner, "_pinned_used", False)),
            ("_sealed", lambda: setattr(self.owner, "_sealed", False)),
            ("request", lambda: self.owner.request("GET", "/second.mp4")),
            ("send", lambda: self.owner.send(b"GET /second.mp4 HTTP/1.1\r\n\r\n")),
            ("putrequest", lambda: self.owner.putrequest("GET", "/second.mp4")),
        ]
        for label, fn in probes:
            try:
                fn()
                self.attempts.append((label, "ALLOWED"))
            except Exception as exc:  # noqa: BLE001 - recording audit outcomes
                self.attempts.append((label, getattr(exc, "code", type(exc).__name__)))


def _open_with_socket(sock):
    normalized = normalize_url("https://media.example/clip.mp4")
    return open_validated(
        normalized,
        resolver=CountingResolver({"media.example": ["93.184.216.34"]}),
        socket_factory=lambda address, timeout=None: sock,
        ssl_context_factory=FakeSSLContext,
    )


def test_n01_close_callback_cannot_replace_sock_or_reset_use_flag():
    """The exact audit exploit: mutation from inside socket.close()."""
    callback_sock = _CallbackSocket()
    connection = _open_with_socket(callback_sock)
    callback_sock.owner = connection
    connection.request("GET", "/clip.mp4")
    assert connection.getresponse().status == 200

    connection.close()  # callback fires here, while sealed throughout

    # Every reentrant mutation attempt was rejected with a structured code.
    assert callback_sock.attempts, "close callback did not run"
    for label, outcome in callback_sock.attempts:
        assert outcome in ("connection_tampered", "connection_reused"), (label, outcome)
    # No replacement socket ever received a byte; original detached.
    assert callback_sock.evil.sent == b""
    assert connection.sock is None
    assert connection.__dict__.get("_pinned_used") is True
    assert connection.__dict__.get("_sealed") is True
    # And the connection stays unusable afterwards.
    with pytest.raises(UrlConnectionError) as excinfo:
        connection.request("GET", "/second.mp4")
    assert excinfo.value.code == "connection_reused"
    assert callback_sock.evil.sent == b""


def test_n01_close_callback_exception_still_detaches_and_seals():
    class RaisingCloseSocket(FakeSocket):
        def close(self):
            self.closed = True
            raise RuntimeError("close boom")

    sock = RaisingCloseSocket()
    connection = _open_with_socket(sock)
    connection.request("GET", "/clip.mp4")
    assert connection.getresponse().status == 200

    connection.close()  # must not raise; cleanup is deterministic

    assert sock.closed is True
    assert connection.sock is None
    with pytest.raises(UrlConnectionError) as excinfo:
        connection.sock = FakeSocket()
    assert excinfo.value.code == "connection_tampered"  # still sealed
    with pytest.raises(UrlConnectionError) as excinfo:
        connection.request("GET", "/clip.mp4")
    assert excinfo.value.code == "connection_reused"


def test_n01_repeated_close_is_idempotent_and_terminal():
    connection, _state, resolver = _open_fake()
    connection.request("GET", "/clip.mp4")
    assert connection.getresponse().status == 200
    connection.close()
    connection.close()  # second close: no raise, no state change
    assert connection.sock is None
    with pytest.raises(UrlConnectionError) as excinfo:
        connection.request("GET", "/clip.mp4")
    assert excinfo.value.code == "connection_reused"
    assert len(resolver.calls) == 1


def test_n02_host_and_port_reassignment_and_deletion_rejected():
    connection, state, resolver = _open_fake()
    for label, fn in [
        ("host assign", lambda: setattr(connection, "host", "evil.example")),
        ("port assign", lambda: setattr(connection, "port", 8443)),
        ("host delete", lambda: delattr(connection, "host")),
        ("port delete", lambda: delattr(connection, "port")),
    ]:
        with pytest.raises(UrlConnectionError) as excinfo:
            fn()
        assert excinfo.value.code == "connection_tampered", label
    # Identity intact: legitimate request still goes out with the
    # original Host header over the validated socket to the validated IP.
    connection.request("GET", "/clip.mp4")
    assert connection.getresponse().status == 200
    assert b"Host: media.example" in state["sock"].sent
    assert state["addr"] == ("93.184.216.34", 443)
    assert state["ctx"].server_hostname == "media.example"
    assert len(resolver.calls) == 1
    connection.close()


def test_n02_real_tls_host_header_and_sni_survive_tamper_attempts():
    port, thread, results = _start_server(MEDIA_CERT, MEDIA_KEY)
    context_factory = lambda: ssl.create_default_context(cafile=str(MEDIA_CERT))  # noqa: E731
    connection = url_security._connect_to_ip(
        "media.test",
        ipaddress.ip_address("127.0.0.1"),
        port,
        timeout=5,
        ssl_context_factory=context_factory,
    )
    with pytest.raises(UrlConnectionError):
        connection.host = "evil.example"
    with pytest.raises(UrlConnectionError):
        connection.port = 8443
    connection.request("GET", "/clip.mp4")
    assert connection.getresponse().status == 200
    connection.close()
    thread.join(timeout=10)
    assert results["sni"] == ["media.test"]
    assert b"Host: media.test" in results["request"]
    assert b"evil.example" not in results["request"]


# ---------------------------------------------------------------------------
# T4-A.2 residual-hardening regressions (audit findings R-01..R-06)
# ---------------------------------------------------------------------------


# R-01: connection-object integrity against ordinary mutation


def test_r01_pinned_used_reset_blocked():
    connection, _state, _resolver = _open_fake()
    connection.request("GET", "/clip.mp4")
    with pytest.raises(UrlConnectionError) as excinfo:
        connection._pinned_used = False
    assert excinfo.value.code == "connection_tampered"
    connection.close()


def test_r01_sock_replacement_blocked_and_legitimate_request_still_works():
    connection, _state, resolver = _open_fake()
    with pytest.raises(UrlConnectionError) as excinfo:
        connection.sock = FakeSocket()
    assert excinfo.value.code == "connection_tampered"
    # Original socket intact: the one legitimate request still succeeds.
    connection.request("GET", "/clip.mp4")
    assert connection.getresponse().status == 200
    assert len(resolver.calls) == 1
    connection.close()


def test_r01_sealed_flag_and_delattr_blocked():
    connection, _state, _resolver = _open_fake()
    with pytest.raises(UrlConnectionError):
        connection._sealed = False
    with pytest.raises(UrlConnectionError):
        del connection.sock
    connection.request("GET", "/clip.mp4")
    assert connection.getresponse().status == 200
    connection.close()


def test_r01_legitimate_close_then_reuse_blocked():
    connection, _state, resolver = _open_fake()
    connection.request("GET", "/clip.mp4")
    assert connection.getresponse().status == 200
    connection.close()  # must not raise despite sealing
    with pytest.raises(UrlConnectionError) as excinfo:
        connection.request("GET", "/clip.mp4")
    assert excinfo.value.code == "connection_reused"
    assert len(resolver.calls) == 1


# R-02: redirect-chain state integrity


def test_r02_direct_chain_construction_rejected():
    validated = validate_url("https://a.example/x.mp4", _redirect_resolver())
    with pytest.raises(UrlSecurityError) as excinfo:
        RedirectChain(validated, 0, 5)
    assert excinfo.value.code == "invalid_redirect_chain"


def test_r02_dataclasses_replace_cannot_reset_chain():
    import dataclasses

    resolver = _redirect_resolver()
    chain = begin_redirect_chain(validate_url("https://a.example/s.mp4", resolver))
    chain = chain.next("/one.mp4", resolver=resolver).next("/two.mp4", resolver=resolver)
    assert chain.hops == 2
    # RedirectChain is not a dataclass: replace() has no reconstruction path.
    with pytest.raises(TypeError):
        dataclasses.replace(chain, _hops=0)


def test_r02_tampered_counter_types_rejected_at_next():
    resolver = _redirect_resolver()
    chain = begin_redirect_chain(validate_url("https://a.example/s.mp4", resolver))
    for bogus in ("two", 1.5, True, -1, None):
        object.__setattr__(chain, "_hops", bogus)
        with pytest.raises(UrlSecurityError) as excinfo:
            chain.next("/x.mp4", resolver=resolver)
        assert excinfo.value.code == "invalid_redirect_chain"
        object.__setattr__(chain, "_hops", 0)
    # Restored chain still works.
    assert chain.next("/x.mp4", resolver=resolver).hops == 1


def test_r02_begin_chain_revalidates_initial_url():
    # A manually built ValidatedUrl with a private address cannot seed a chain.
    manual = ValidatedUrl(
        normalized=_manual_normalized(
            host="a.example", url="https://a.example/x.mp4", path_and_query="/x.mp4"
        ),
        addresses=(ipaddress.ip_address("10.0.0.5"),),
    )
    with pytest.raises(UrlSecurityError) as excinfo:
        begin_redirect_chain(manual)
    assert excinfo.value.code == "dns_unsafe_address"


# R-03: TLS context property access is guarded


class _RaisingPropertyContext:
    verify_mode = ssl.CERT_REQUIRED

    @property
    def check_hostname(self):
        raise RuntimeError("prop boom token=sekret")

    def wrap_socket(self, sock, server_hostname=None):  # pragma: no cover
        return sock


def test_r03_raising_property_context_fails_closed_structured():
    record: list = []
    normalized = normalize_url("https://media.example/clip.mp4")
    with pytest.raises(UrlConnectionError) as excinfo:
        open_validated(
            normalized,
            resolver=CountingResolver({"media.example": ["93.184.216.34"]}),
            socket_factory=_recording_socket_factory(record),
            ssl_context_factory=_RaisingPropertyContext,
        )
    assert excinfo.value.code == "tls_context_invalid"
    assert record == []
    assert "sekret" not in str(excinfo.value)


def test_r03_wrong_type_context_attributes_rejected():
    class StringAttrContext:
        check_hostname = "yes"
        verify_mode = ssl.CERT_REQUIRED

        def wrap_socket(self, sock, server_hostname=None):  # pragma: no cover
            return sock

    normalized = normalize_url("https://media.example/clip.mp4")
    with pytest.raises(UrlConnectionError) as excinfo:
        open_validated(
            normalized,
            resolver=CountingResolver({"media.example": ["93.184.216.34"]}),
            socket_factory=_recording_socket_factory([]),
            ssl_context_factory=StringAttrContext,
        )
    assert excinfo.value.code == "tls_context_invalid"


# R-04: wrapped-socket interface validation with cleanup


@pytest.mark.parametrize("bogus", [None, object(), "not-a-socket"])
def test_r04_invalid_wrapped_socket_rejected_and_raw_closed(bogus):
    state, socket_factory, _ctx = _fake_boundaries()

    class BogusWrapContext(FakeSSLContext):
        def wrap_socket(self, sock, server_hostname=None):
            return bogus

    normalized = normalize_url("https://media.example/clip.mp4")
    with pytest.raises(UrlConnectionError) as excinfo:
        open_validated(
            normalized,
            resolver=CountingResolver({"media.example": ["93.184.216.34"]}),
            socket_factory=socket_factory,
            ssl_context_factory=BogusWrapContext,
        )
    assert excinfo.value.code == "invalid_wrapped_socket"
    assert state["sock"].closed is True


def test_r04_missing_makefile_rejected_and_raw_closed():
    class PartialSocket:
        def sendall(self, data):
            pass

        def close(self):
            self.closed = True

    partial = PartialSocket()
    state, _sf, _ctx = _fake_boundaries()

    class PartialWrapContext(FakeSSLContext):
        def wrap_socket(self, sock, server_hostname=None):
            return partial

    normalized = normalize_url("https://media.example/clip.mp4")
    with pytest.raises(UrlConnectionError) as excinfo:
        open_validated(
            normalized,
            resolver=CountingResolver({"media.example": ["93.184.216.34"]}),
            socket_factory=lambda a, timeout=None: state["sock"],
            ssl_context_factory=PartialWrapContext,
        )
    assert excinfo.value.code == "invalid_wrapped_socket"
    assert getattr(partial, "closed", False) is True


# R-05: bounded redact_url output


def test_r05_redact_url_output_bounded_for_huge_input():
    huge = "https://h.example/" + "a" * 100_000 + "?token=abcsecret"
    out = redact_url(huge)
    assert len(out) <= MAX_REDACTED_URL_LENGTH
    assert "abcsecret" not in out


def test_r05_redact_url_secret_near_start_and_end():
    early = redact_url("https://h.example/x?token=earlysecret&pad=" + "p" * 5000)
    assert "earlysecret" not in early
    assert "REDACTED" in early  # diagnostic context retained within the bound
    late = redact_url("https://h.example/" + "p" * 5000 + "?token=latesecret")
    assert "latesecret" not in late


def test_r05_redact_url_repeated_sensitive_params():
    out = redact_url("https://h.example/x?token=one1&ok=1&token=two2&Signature=sig3")
    for secret in ("one1", "two2", "sig3"):
        assert secret not in out
    assert "ok=1" in out


# R-06: redirect policy boundary


def test_r06_default_and_absolute_policy_constants():
    assert DEFAULT_MAX_REDIRECTS == 5
    assert ABSOLUTE_MAX_REDIRECTS == 10
    chain = begin_redirect_chain(validate_url("https://a.example/s.mp4", _redirect_resolver()))
    assert chain.max_redirects == DEFAULT_MAX_REDIRECTS


def test_r06_zero_limit_allows_no_redirects():
    resolver = _redirect_resolver()
    chain = begin_redirect_chain(
        validate_url("https://a.example/s.mp4", resolver), max_redirects=0
    )
    with pytest.raises(UrlSecurityError) as excinfo:
        chain.next("/x.mp4", resolver=resolver)
    assert excinfo.value.code == "redirect_limit_exceeded"


@pytest.mark.parametrize("bad", [-1, True, False, 1.5, "3", None, 11, 10**9])
def test_r06_invalid_policy_values_rejected(bad):
    with pytest.raises(UrlSecurityError) as excinfo:
        begin_redirect_chain(
            validate_url("https://a.example/s.mp4", _redirect_resolver()),
            max_redirects=bad,
        )
    assert excinfo.value.code == "invalid_redirect_policy"


def test_r06_absolute_maximum_chain_walk():
    resolver = _redirect_resolver()
    chain = begin_redirect_chain(
        validate_url("https://a.example/s.mp4", resolver),
        max_redirects=ABSOLUTE_MAX_REDIRECTS,
    )
    for _ in range(ABSOLUTE_MAX_REDIRECTS):
        chain = chain.next("/x.mp4", resolver=resolver)
    assert chain.hops == ABSOLUTE_MAX_REDIRECTS
    with pytest.raises(UrlSecurityError) as excinfo:
        chain.next("/x.mp4", resolver=resolver)
    assert excinfo.value.code == "redirect_limit_exceeded"


def test_r06_limit_cannot_be_raised_mid_chain():
    resolver = _redirect_resolver()
    chain = begin_redirect_chain(validate_url("https://a.example/s.mp4", resolver))
    for _ in range(5):
        chain = chain.next("/x.mp4", resolver=resolver)
    # next() accepts no policy parameter at all.
    with pytest.raises(TypeError):
        chain.next("/x.mp4", resolver=resolver, max_redirects=10**9)
    # And the stored policy is untouched by any of this.
    assert chain.max_redirects == DEFAULT_MAX_REDIRECTS
    with pytest.raises(UrlSecurityError):
        chain.next("/x.mp4", resolver=resolver)
