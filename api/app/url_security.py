"""URL security primitives for permission-aware ingestion (T4-A).

This module is the network-facing trust boundary for user-supplied
URLs. It implements, with the standard library only:

- strict URL normalization (HTTPS-only, port 443, no userinfo, no
  numeric-host tricks, no signed/credential query parameters);
- DNS validation where **any** unsafe answer rejects the whole host;
- a pinned HTTPS connector: the validated IP is connected to directly
  while the original hostname remains the TLS identity (SNI + certificate
  verification) and the HTTP Host header — the hostname is never
  re-resolved during connection, and there is no unpinned fallback.
  Returned connections are single-use: after one request (successful or
  not) they cannot reconnect, re-resolve, or be reused;
- manual redirect validation (every hop revalidated from scratch);
- conservative URL classification (no fetching, no scraping);
- secret redaction for errors and logs.

Security invariants:

1. Parsing success never implies safety — validation is layered:
   normalize → classify addresses → pin.
2. A hostname is rejected if *any* DNS answer is non-public; we never
   cherry-pick a public answer from a mixed set.
3. The connector uses only addresses produced by step 2. It contains no
   DNS lookup of its own and no fallback path.
4. Error messages and classification output never contain query strings,
   credentials, or response bodies.
5. There is deliberately **no** configuration to allow private networks.

Proposed (not yet wired) T4-B defaults live in the ``DEFAULT_*``
constants below; Settings integration belongs to the ingestion stage.
"""

import http.client
import ipaddress
import re
import socket
import ssl
from dataclasses import dataclass
from typing import Callable, Iterable, Optional, Union
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse

from .source_provenance import is_sensitive_query_key, normalize_sensitive_key

__all__ = [
    "DEFAULT_CONNECT_TIMEOUT_SECONDS",
    "DEFAULT_MAX_REDIRECTS",
    "DEFAULT_MAX_MEDIA_DURATION_SECONDS",
    "DEFAULT_READ_TIMEOUT_SECONDS",
    "DEFAULT_TOTAL_DOWNLOAD_DEADLINE_SECONDS",
    "ClassificationResult",
    "NormalizedUrl",
    "Resolver",
    "UrlConnectionError",
    "UrlSecurityError",
    "ValidatedUrl",
    "classify_url",
    "connect_pinned",
    "default_resolver",
    "normalize_url",
    "RedirectChain",
    "begin_redirect_chain",
    "open_validated",
    "redact_mapping",
    "redact_text",
    "redact_url",
    "resolve_and_validate_addresses",
    "safe_error_summary",
    "validate_url",
]

Address = Union[ipaddress.IPv4Address, ipaddress.IPv6Address]
Resolver = Callable[[str, int], Iterable[str]]

# Proposed T4-B defaults (documented here; intentionally NOT wired into
# Settings in T4-A — the ingestion stage owns download configuration).
DEFAULT_MAX_REDIRECTS = 5
# Absolute ceiling for the redirect policy (T4-A.2/R-06): ordinary media
# flows follow at most a handful of redirects; 10 leaves generous
# headroom while making it impossible to configure the limit away.
ABSOLUTE_MAX_REDIRECTS = 10
MAX_REDACTED_URL_LENGTH = 500
DEFAULT_CONNECT_TIMEOUT_SECONDS = 10.0
DEFAULT_READ_TIMEOUT_SECONDS = 30.0
DEFAULT_TOTAL_DOWNLOAD_DEADLINE_SECONDS = 1800
DEFAULT_MAX_MEDIA_DURATION_SECONDS = 14400  # 4 hours

_BLOCKED_HOST_SUFFIXES = (".local", ".internal", ".lan", ".home")
_LABEL_PATTERN = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?$")
_MEDIA_EXTENSIONS = frozenset(
    {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".mp3", ".m4a", ".wav", ".ogg", ".ogv", ".avi"}
)
# Well-known platform *page* hosts: never direct-media candidates. This
# list is a conservative deny-list for classification only — absence
# from it does not make a URL supported (the extension rule decides).
_PLATFORM_PAGE_HOSTS = frozenset(
    {
        "youtube.com",
        "youtu.be",
        "vimeo.com",
        "player.vimeo.com",
        "tiktok.com",
        "instagram.com",
        "facebook.com",
        "fb.watch",
        "twitch.tv",
        "dailymotion.com",
        "x.com",
        "twitter.com",
    }
)


class UrlSecurityError(ValueError):
    """Validation failure carrying a safe, stable reason code.

    ``code`` is safe to surface to users/callers; ``message`` never
    contains query strings, credentials, or other secrets.
    """

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class UrlConnectionError(UrlSecurityError):
    """Pinned-connection failure. Raised instead of any fallback path."""


@dataclass(frozen=True)
class NormalizedUrl:
    url: str  # canonical: https://host[:path][?query] (fragment removed)
    host: str  # IDNA-encoded lowercase hostname
    port: int = 443
    path_and_query: str = "/"


@dataclass(frozen=True)
class ValidatedUrl:
    normalized: NormalizedUrl
    addresses: tuple[Address, ...]  # validated public IPs (may be v4-mapped-normalized)

    @property
    def host(self) -> str:
        return self.normalized.host

    @property
    def url(self) -> str:
        return self.normalized.url


@dataclass(frozen=True)
class ClassificationResult:
    classification: str  # direct_media_candidate | unsupported | unsafe
    reason_code: str
    explanation: str
    host: Optional[str]


# ---------------------------------------------------------------------------
# URL normalization
# ---------------------------------------------------------------------------


def _is_numeric_token(token: str) -> bool:
    """True for decimal/octal/hex integer tokens used in IP shorthand."""
    if not token:
        return False
    lowered = token.lower()
    if lowered.startswith("0x"):
        return bool(re.fullmatch(r"0x[0-9a-fA-F]+", token))
    return token.isdigit()


def _is_numeric_host(host: str) -> bool:
    """Detect IP-literal hosts in any representation.

    Covers standard dotted/colon forms (via ipaddress) and inet_aton
    shorthand/integer/hex/octal forms (via manual token analysis, which
    is platform-independent). Any numeric host is rejected wholesale:
    legitimate ingestion URLs name DNS hosts, not addresses.
    """
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        pass
    parts = host.split(".")
    if 1 <= len(parts) <= 4 and all(_is_numeric_token(part) for part in parts):
        return True
    return False


def normalize_url(raw: str) -> NormalizedUrl:
    """Normalize and structurally validate a user-supplied HTTPS URL.

    Policy: https only; port 443 only (explicit allowed); no userinfo;
    no whitespace/control/backslash characters anywhere; fragment
    removed (recorded nowhere, never sent); hostname must be a
    multi-label DNS name (IDNA-encoded), never numeric in any form, and
    never a blocked internal suffix; signed/credential query parameters
    rejected using the canonical T2 set.
    """
    if not isinstance(raw, str) or not raw:
        raise UrlSecurityError("invalid_url", "URL is empty or not a string.")
    if any(ord(ch) < 32 or ch.isspace() or ch == "\\" for ch in raw):
        raise UrlSecurityError("invalid_url", "URL contains invalid characters.")

    try:
        parsed = urlparse(raw)
        port = parsed.port  # raises ValueError for malformed ports
        hostname = parsed.hostname
    except ValueError:
        raise UrlSecurityError("invalid_url", "URL is malformed.") from None

    if parsed.scheme.lower() != "https":
        raise UrlSecurityError("scheme_not_allowed", "Only https URLs are supported.")
    if parsed.username or parsed.password:
        raise UrlSecurityError("userinfo_rejected", "URLs with embedded credentials are not accepted.")
    if port not in (None, 443):
        raise UrlSecurityError("port_not_allowed", "Only the standard https port (443) is supported.")
    if not hostname:
        raise UrlSecurityError("host_invalid", "URL must include a host name.")

    host = hostname
    if "%" in host:
        raise UrlSecurityError("host_invalid", "URL host contains an invalid character.")
    if host.endswith("."):
        host = host[:-1]  # one FQDN root dot is normalized away
        if not host or host.endswith("."):
            raise UrlSecurityError("host_invalid", "URL host is malformed.")
    if _is_numeric_host(host):
        raise UrlSecurityError("numeric_host_rejected", "URL hosts must be DNS names, not IP addresses.")

    try:
        encoded_host = host.encode("idna").decode("ascii").lower()
    except (UnicodeError, ValueError):
        raise UrlSecurityError("host_invalid", "URL host is not a valid DNS name.") from None

    labels = encoded_host.split(".")
    if len(encoded_host) > 253 or any(
        not (1 <= len(label) <= 63) or not _LABEL_PATTERN.fullmatch(label) for label in labels
    ):
        raise UrlSecurityError("host_invalid", "URL host is not a valid DNS name.")
    if len(labels) < 2:
        raise UrlSecurityError("single_label_host", "URL host must be a fully qualified DNS name.")
    if encoded_host.endswith(_BLOCKED_HOST_SUFFIXES):
        raise UrlSecurityError("blocked_host_suffix", "Internal host names are not accepted.")

    query_pairs = parse_qsl(parsed.query, keep_blank_values=True)
    for key, _value in query_pairs:
        if is_sensitive_query_key(key):
            raise UrlSecurityError(
                "signed_query_rejected",
                "Signed or credential-bearing URLs are not accepted.",
            )

    path = parsed.path or "/"
    query = f"?{parsed.query}" if parsed.query else ""
    canonical = f"https://{encoded_host}{path}{query}"
    return NormalizedUrl(
        url=canonical,
        host=encoded_host,
        port=443,
        path_and_query=f"{path}{query}",
    )


# ---------------------------------------------------------------------------
# DNS resolution and address classification
# ---------------------------------------------------------------------------


def default_resolver(host: str, port: int) -> list[str]:
    """Resolve via getaddrinfo, returning unique IP strings in answer order."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError, OSError) as exc:
        raise UrlSecurityError("dns_failed", "Could not resolve the URL host.") from exc
    seen: set[str] = set()
    addresses: list[str] = []
    for info in infos:
        ip_text = str(info[4][0])
        if ip_text not in seen:
            seen.add(ip_text)
            addresses.append(ip_text)
    return addresses


def _is_safe_public(address: Address) -> bool:
    return bool(
        address.is_global
        and not address.is_private
        and not address.is_loopback
        and not address.is_link_local
        and not address.is_multicast
        and not address.is_reserved
        and not address.is_unspecified
    )


def resolve_and_validate_addresses(
    host: str, resolver: Optional[Resolver] = None
) -> tuple[Address, ...]:
    """Resolve ``host`` once; reject the host if *any* answer is unsafe.

    IPv4-mapped IPv6 answers are classified (and returned) as their IPv4
    form. Mixed public/private answer sets are rejected wholesale.
    """
    resolver = resolver or default_resolver
    try:
        answers = list(resolver(host, 443))
    except UrlSecurityError:
        raise
    except Exception as exc:
        raise UrlSecurityError("dns_failed", "Could not resolve the URL host.") from exc
    if not answers:
        raise UrlSecurityError("dns_no_addresses", "The URL host did not resolve to any address.")

    validated: list[Address] = []
    for answer in answers:
        try:
            address = ipaddress.ip_address(str(answer))
        except ValueError:
            raise UrlSecurityError(
                "dns_failed", "The URL host resolved to an invalid address."
            ) from None
        effective: Address = address
        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
            effective = address.ipv4_mapped
        if not _is_safe_public(effective):
            raise UrlSecurityError(
                "dns_unsafe_address",
                "The URL host resolves to a non-public address and is not accepted.",
            )
        if effective not in validated:
            validated.append(effective)
    return tuple(validated)


def validate_url(raw: str, resolver: Optional[Resolver] = None) -> ValidatedUrl:
    """Full validation: normalize, then DNS-resolve and classify addresses."""
    normalized = normalize_url(raw)
    addresses = resolve_and_validate_addresses(normalized.host, resolver)
    return ValidatedUrl(normalized=normalized, addresses=addresses)


# ---------------------------------------------------------------------------
# Redirect validation (manual; every hop fully revalidated)
# ---------------------------------------------------------------------------


def _validate_redirect_policy(max_redirects) -> int:
    """Validate a redirect-limit policy value (R-06).

    Must be a real integer (booleans and floats rejected) between 0 and
    ``ABSOLUTE_MAX_REDIRECTS`` inclusive. 0 is meaningful: no redirects
    permitted. The policy is resolved once per ingestion operation by
    the caller (future T4-B settings) and then carried immutably by
    ``RedirectChain`` for the whole chain.
    """
    if (
        isinstance(max_redirects, bool)
        or not isinstance(max_redirects, int)
        or max_redirects < 0
        or max_redirects > ABSOLUTE_MAX_REDIRECTS
    ):
        raise UrlSecurityError(
            "invalid_redirect_policy",
            f"Redirect limit must be an integer between 0 and {ABSOLUTE_MAX_REDIRECTS}.",
        )
    return max_redirects


_CHAIN_TOKEN = object()


class RedirectChain:
    """Immutable redirect progression state (R-02).

    Instances can only be created by ``begin_redirect_chain()`` or by
    ``next()`` on an existing chain — direct construction and
    ``dataclasses.replace()``-style rebuilding fail because the private
    token is required. The hop count and the redirect policy are
    captured at chain start and cannot be reset or raised mid-chain
    through the public contract. (Deliberate in-process tampering via
    ``object.__setattr__`` remains possible against any Python object;
    the guarantee covers accidental misuse and ordinary control flow,
    which is the threat model for application code.)

    T4-B consumption: keep the chain object in memory for the duration
    of one download; never reconstruct hop state from storage.
    """

    __slots__ = ("_current", "_hops", "_max_redirects")

    def __init__(self, current, hops, max_redirects, *, _token=None):
        if _token is not _CHAIN_TOKEN:
            raise UrlSecurityError(
                "invalid_redirect_chain",
                "RedirectChain must be created via begin_redirect_chain() or next().",
            )
        object.__setattr__(self, "_current", current)
        object.__setattr__(self, "_hops", hops)
        object.__setattr__(self, "_max_redirects", max_redirects)

    @property
    def current(self) -> ValidatedUrl:
        """The most recently validated URL in the chain."""
        return self._current

    @property
    def hops(self) -> int:
        """Redirects followed so far in this chain."""
        return self._hops

    @property
    def max_redirects(self) -> int:
        """The immutable redirect policy captured at chain start."""
        return self._max_redirects

    def next(
        self, location: str, *, resolver: Optional[Resolver] = None
    ) -> "RedirectChain":
        """Validate the next redirect target and return the extended chain.

        The target — relative references resolved against the current
        URL — must pass complete normalization + DNS validation again,
        including HTTPS-only (downgrade impossible) and the signed-query
        rule. Raises ``redirect_limit_exceeded`` once the chain's policy
        budget is spent.
        """
        if (
            isinstance(self._hops, bool)
            or not isinstance(self._hops, int)
            or self._hops < 0
            or isinstance(self._max_redirects, bool)
            or not isinstance(self._max_redirects, int)
            or self._max_redirects < 0
        ):
            raise UrlSecurityError(
                "invalid_redirect_chain", "Redirect chain state is malformed."
            )
        if self._hops >= self._max_redirects:
            raise UrlSecurityError(
                "redirect_limit_exceeded", "Too many redirects; the download was stopped."
            )
        if not isinstance(location, str) or not location:
            raise UrlSecurityError("invalid_url", "Redirect target is empty.")
        joined = urljoin(self._current.normalized.url, location)
        target = validate_url(joined, resolver)
        return RedirectChain(
            target, self._hops + 1, self._max_redirects, _token=_CHAIN_TOKEN
        )


def begin_redirect_chain(
    validated: ValidatedUrl,
    *,
    max_redirects: int = DEFAULT_MAX_REDIRECTS,
) -> RedirectChain:
    """Start a redirect chain from a validated URL under a fixed policy.

    The initial URL is re-validated at this boundary (same checks the
    connector applies), so a manually assembled ``ValidatedUrl`` cannot
    smuggle unsafe state into a chain.
    """
    if not isinstance(validated, ValidatedUrl):
        raise UrlSecurityError(
            "invalid_validated_url", "Redirect chain must start from a validated URL."
        )
    policy = _validate_redirect_policy(max_redirects)
    normalized = _revalidate_normalized(validated.normalized)
    addresses = _revalidate_addresses(validated.addresses)
    fresh = ValidatedUrl(normalized=normalized, addresses=addresses)
    return RedirectChain(fresh, 0, policy, _token=_CHAIN_TOKEN)


# ---------------------------------------------------------------------------
# Pinned HTTPS connection
# ---------------------------------------------------------------------------


def _revalidate_normalized(normalized) -> NormalizedUrl:
    """Re-check a NormalizedUrl at the connector boundary (F-02).

    Dataclasses are freely constructible, so connector entry points must
    not trust them: the object must be a real NormalizedUrl whose fields
    exactly match a fresh normalization of its own URL. Anything else —
    wrong types, noncanonical host, non-443 port — fails closed with a
    structured error before any socket or DNS activity.
    """
    if not isinstance(normalized, NormalizedUrl):
        raise UrlSecurityError(
            "invalid_validated_url", "URL object was not produced by validation."
        )
    host, port, url, path_and_query = (
        getattr(normalized, "host", None),
        getattr(normalized, "port", None),
        getattr(normalized, "url", None),
        getattr(normalized, "path_and_query", None),
    )
    if (
        not isinstance(host, str)
        or not isinstance(url, str)
        or not isinstance(path_and_query, str)
        or isinstance(port, bool)
        or not isinstance(port, int)
        or port != 443
    ):
        raise UrlSecurityError(
            "invalid_validated_url", "URL object was not produced by validation."
        )
    try:
        canonical = normalize_url(url)
    except UrlSecurityError:
        raise UrlSecurityError(
            "invalid_validated_url", "URL object was not produced by validation."
        ) from None
    if (
        canonical.host != host
        or canonical.port != port
        or canonical.url != url
        or canonical.path_and_query != path_and_query
    ):
        raise UrlSecurityError(
            "invalid_validated_url", "URL object was not produced by validation."
        )
    return canonical


def _revalidate_addresses(addresses) -> tuple[Address, ...]:
    """Re-check a validated-address collection at the connector boundary.

    Non-empty tuple/list of parseable IPs, every one (after v4-mapped
    unwrapping) safe-public; returns the normalized, deduped tuple.
    Malformed containers/entries and unsafe addresses fail closed —
    never an IndexError or a socket attempt (F-02/F-08).
    """
    if isinstance(addresses, (str, bytes)) or not isinstance(addresses, (tuple, list)):
        raise UrlSecurityError(
            "invalid_validated_addresses", "Validated address collection is malformed."
        )
    if not addresses:
        raise UrlSecurityError(
            "invalid_validated_addresses", "Validated address collection is empty."
        )
    validated: list[Address] = []
    for entry in addresses:
        if isinstance(entry, bool) or not isinstance(entry, (str, ipaddress.IPv4Address, ipaddress.IPv6Address)):
            raise UrlSecurityError(
                "invalid_validated_addresses", "Validated address collection is malformed."
            )
        try:
            address = ipaddress.ip_address(entry)
        except ValueError:
            raise UrlSecurityError(
                "invalid_validated_addresses", "Validated address collection is malformed."
            ) from None
        effective: Address = address
        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
            effective = address.ipv4_mapped
        if not _is_safe_public(effective):
            raise UrlSecurityError(
                "dns_unsafe_address",
                "A validated address is not a public address and is not accepted.",
            )
        if effective not in validated:
            validated.append(effective)
    return tuple(validated)


_CONNECTION_GUARDED_ATTRS = frozenset(
    {"sock", "host", "port", "_pinned_used", "_in_request", "_sealed"}
)


class _SingleUsePinnedConnection(http.client.HTTPConnection):
    """HTTPConnection that permits exactly one request attempt, ever.

    The first request/send/putrequest consumes the connection *before*
    delegating (so a failed attempt locks it too); close() is terminal.
    connect() — http.client's auto-open/reconnect path, which would
    re-resolve the hostname — is overridden to always raise. After
    construction the connector seals the object: ordinary assignment to
    ``sock`` or the guard state raises ``connection_tampered``, and
    deletion of guarded attributes is likewise rejected (R-01). This
    protects against accidental or ordinary external mutation; code
    executing in-process with deliberate ``object.__setattr__`` /
    ``__dict__`` manipulation remains outside the trust boundary any
    Python object can enforce.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        object.__setattr__(self, "_pinned_used", False)
        object.__setattr__(self, "_in_request", False)
        object.__setattr__(self, "_sealed", False)

    def __setattr__(self, name, value):
        if name in _CONNECTION_GUARDED_ATTRS and self.__dict__.get("_sealed", False):
            raise UrlConnectionError(
                "connection_tampered",
                "Pinned connection state cannot be modified after establishment.",
            )
        super().__setattr__(name, value)

    def __delattr__(self, name):
        if name in _CONNECTION_GUARDED_ATTRS and self.__dict__.get("_sealed", False):
            raise UrlConnectionError(
                "connection_tampered",
                "Pinned connection state cannot be modified after establishment.",
            )
        super().__delattr__(name)

    def _consume(self) -> None:
        if self._pinned_used:
            raise UrlConnectionError(
                "connection_reused",
                "Pinned connections are single-use and cannot be reused or reconnected.",
            )
        object.__setattr__(self, "_pinned_used", True)

    def connect(self):  # noqa: D102 - guarded below
        raise UrlConnectionError(
            "connection_reused",
            "Pinned connections cannot reconnect or re-resolve their host.",
        )

    def request(self, method, url, body=None, headers={}, *, encode_chunked=False):
        self._consume()
        object.__setattr__(self, "_in_request", True)
        try:
            return super().request(
                method, url, body=body, headers=headers, encode_chunked=encode_chunked
            )
        finally:
            object.__setattr__(self, "_in_request", False)

    def send(self, data):
        # http.client's own request() flow calls send() internally while
        # _in_request is set; direct external send() consumes the use.
        if self._pinned_used and not self._in_request:
            raise UrlConnectionError(
                "connection_reused",
                "Pinned connections are single-use and cannot be reused or reconnected.",
            )
        object.__setattr__(self, "_pinned_used", True)
        return super().send(data)

    def putrequest(self, method, url, **kwargs):
        if not self._in_request:
            self._consume()
        return super().putrequest(method, url, **kwargs)

    def close(self):
        # No unsealing window (N-01): the object stays sealed for the
        # entire close sequence. The socket is detached via
        # object.__setattr__ (the same mechanism stdlib close() uses
        # internally: capture sock, set self.sock = None, close it, then
        # close any response) so a socket close() callback that tries to
        # mutate this connection hits the seal instead of succeeding.
        object.__setattr__(self, "_pinned_used", True)
        object.__setattr__(
            self, "_HTTPConnection__state", getattr(http.client, "_CS_IDLE", "Idle")
        )
        sock = object.__getattribute__(self, "sock")
        object.__setattr__(self, "sock", None)
        try:
            if sock is not None:
                _close_quietly(sock)
        finally:
            response = self.__dict__.get("_HTTPConnection__response")
            object.__setattr__(self, "_HTTPConnection__response", None)
            if response is not None:
                _close_quietly(response)


def _close_quietly(sock) -> None:
    try:
        sock.close()
    except Exception:
        pass


def _validate_wrapped_socket(wrapped) -> None:
    """Prove a wrapped socket satisfies http.client's lifecycle (R-04).

    http.client needs ``sendall`` to transmit, ``makefile`` to read the
    response, and ``close`` for cleanup. Anything else is rejected now —
    with the raw socket closed by the caller — instead of failing later
    as a raw AttributeError mid-request.
    """
    for attr in ("sendall", "makefile", "close"):
        try:
            member = getattr(wrapped, attr, None)
        except Exception:
            member = None
        if not callable(member):
            raise UrlConnectionError(
                "invalid_wrapped_socket",
                "Secure connection returned an unusable socket.",
            )


def _make_verified_context(ssl_context_factory):
    """Build an SSL context and prove it actually verifies (F-03/R-03).

    Every attribute read is guarded: a context whose properties raise
    (or raise anything but AttributeError) fails closed as
    ``tls_context_invalid`` rather than escaping raw. BaseExceptions
    (KeyboardInterrupt/SystemExit) are deliberately not caught.
    """
    factory = ssl_context_factory or ssl.create_default_context
    try:
        context = factory()
    except Exception as exc:
        raise UrlConnectionError(
            "tls_context_invalid", "Secure connection context could not be created."
        ) from exc
    try:
        check_hostname = context.check_hostname
        verify_mode = context.verify_mode
        wrap_socket = context.wrap_socket
    except Exception as exc:
        raise UrlConnectionError(
            "tls_context_invalid",
            "Secure connection context does not enforce certificate verification.",
        ) from exc
    if check_hostname is not True or verify_mode != ssl.CERT_REQUIRED or not callable(wrap_socket):
        raise UrlConnectionError(
            "tls_context_invalid",
            "Secure connection context does not enforce certificate verification.",
        )
    return context


def _connect_to_ip(
    host: str,
    ip: Address,
    port: int,
    *,
    timeout: float,
    socket_factory=None,
    ssl_context_factory=None,
) -> http.client.HTTPConnection:
    """Connect to a previously validated IP with TLS bound to ``host``.

    Internal primitive: public entry points pass addresses from
    ``resolve_and_validate_addresses`` (re-validated at the boundary);
    this function performs no DNS resolution. The TLS context is built
    and proven verification-enforcing *before* any socket exists, and
    every failure after socket creation closes that socket (F-03/F-07).
    Failure at any step raises ``UrlConnectionError`` with a safe code;
    there is no retry and no unpinned fallback.
    """
    context = _make_verified_context(ssl_context_factory)
    socket_factory = socket_factory or socket.create_connection
    try:
        raw_socket = socket_factory((str(ip), port), timeout=timeout)
    except Exception as exc:
        raise UrlConnectionError(
            "connect_failed", "Could not connect to the URL host."
        ) from exc
    secure_socket = None
    try:
        secure_socket = context.wrap_socket(raw_socket, server_hostname=host)
        _validate_wrapped_socket(secure_socket)
    except UrlSecurityError:
        _close_quietly(secure_socket)
        if secure_socket is not raw_socket:
            _close_quietly(raw_socket)
        raise
    except Exception as exc:
        _close_quietly(raw_socket)
        raise UrlConnectionError(
            "tls_failed", "Secure connection to the URL host failed verification."
        ) from exc
    try:
        connection = _SingleUsePinnedConnection(host, port=port, timeout=timeout)
        connection.sock = secure_socket
        object.__setattr__(connection, "_sealed", True)
    except Exception as exc:
        _close_quietly(secure_socket)
        raise UrlConnectionError(
            "connect_failed", "Could not connect to the URL host."
        ) from exc
    return connection


def connect_pinned(
    validated: ValidatedUrl,
    *,
    timeout: float = DEFAULT_CONNECT_TIMEOUT_SECONDS,
    socket_factory=None,
    ssl_context_factory=None,
) -> http.client.HTTPConnection:
    """Open an HTTPS connection pinned to the first validated address.

    The returned connection is addressed to the original hostname
    (correct Host header) but rides a socket connected to the validated
    IP with TLS verified against that hostname. It is single-use: one
    request attempt, then it can never reconnect or re-resolve. Inputs
    are re-validated at this boundary regardless of how the
    ``ValidatedUrl`` was constructed (F-02).
    """
    if not isinstance(validated, ValidatedUrl):
        raise UrlSecurityError(
            "invalid_validated_url", "URL object was not produced by validation."
        )
    normalized = _revalidate_normalized(validated.normalized)
    addresses = _revalidate_addresses(validated.addresses)
    return _connect_to_ip(
        normalized.host,
        addresses[0],
        normalized.port,
        timeout=timeout,
        socket_factory=socket_factory,
        ssl_context_factory=ssl_context_factory,
    )


def open_validated(
    normalized: NormalizedUrl,
    *,
    resolver: Optional[Resolver] = None,
    timeout: float = DEFAULT_CONNECT_TIMEOUT_SECONDS,
    socket_factory=None,
    ssl_context_factory=None,
) -> http.client.HTTPConnection:
    """Resolve+validate ``normalized`` once, then connect pinned.

    This is the entry point future ingestion code should use: the
    ``NormalizedUrl`` is re-validated first, DNS is consulted exactly
    once per call, and the connection can only ever reach the addresses
    that resolution returned. The connection is single-use (F-01).
    """
    canonical = _revalidate_normalized(normalized)
    addresses = resolve_and_validate_addresses(canonical.host, resolver)
    return _connect_to_ip(
        canonical.host,
        addresses[0],
        canonical.port,
        timeout=timeout,
        socket_factory=socket_factory,
        ssl_context_factory=ssl_context_factory,
    )


# ---------------------------------------------------------------------------
# Classification (structural only — no fetching, no DNS)
# ---------------------------------------------------------------------------


def classify_url(raw: str) -> ClassificationResult:
    """Classify a URL without any network activity.

    ``direct_media_candidate`` means only that the URL *shape* looks like
    a direct media file link worth attempting in the ingestion stage —
    media validity is established later by retrieval + FFprobe, never
    here. Structurally unsafe URLs are ``unsafe`` with the validator's
    reason code; everything else that isn't a plausible direct file is
    ``unsupported``.
    """
    try:
        normalized = normalize_url(raw)
    except UrlSecurityError as exc:
        return ClassificationResult(
            classification="unsafe",
            reason_code=exc.code,
            explanation=exc.message,
            host=None,
        )
    host = normalized.host
    if host in _PLATFORM_PAGE_HOSTS or any(
        host.endswith(f".{platform}") for platform in _PLATFORM_PAGE_HOSTS
    ):
        return ClassificationResult(
            classification="unsupported",
            reason_code="platform_page",
            explanation="This looks like a platform page, not a direct media file. "
            "Platform pages cannot be imported as media downloads.",
            host=host,
        )
    path = normalized.path_and_query.split("?", 1)[0].lower()
    if any(path.endswith(extension) for extension in _MEDIA_EXTENSIONS):
        return ClassificationResult(
            classification="direct_media_candidate",
            reason_code="media_extension",
            explanation="This looks like a direct media file link. The file itself "
            "is verified only after retrieval.",
            host=host,
        )
    return ClassificationResult(
        classification="unsupported",
        reason_code="unsupported_path",
        explanation="This URL does not look like a direct media file link.",
        host=host,
    )


# ---------------------------------------------------------------------------
# Secret redaction
# ---------------------------------------------------------------------------

_URL_IN_TEXT = re.compile(r"https?://[^\s\"'<>]+")
_KEY_VALUE = re.compile(
    r"(?i)(authorization|api[\s_-]?key|access[\s_-]?token|refresh[\s_-]?token|token|secret|password|passwd|cookie|signature|sig)"
    r"(\"?\s*[:=]\s*\"?)([^\s&,;\"']+)"
)
_BEARER = re.compile(r"(?i)\bBearer\s+\S+")
_REDACTED = "REDACTED"


def redact_url(url) -> str:
    """Return a log-safe rendering of ``url`` (secrets replaced).

    Sensitive query values (canonical key rule, F-05) and any password
    are replaced with ``REDACTED``. This function **never raises** on
    untrusted input (F-06): malformed URLs — bad ports, broken IPv6
    brackets, non-string input — collapse to a fixed placeholder that
    contains no part of the input, so a secret can never leak through
    the failure path.
    """
    if not isinstance(url, str):
        return "[invalid-url-redacted]"
    try:
        parsed = urlparse(url)
        host = parsed.hostname or ""
        userinfo = "REDACTED@" if (parsed.username or parsed.password) else ""
        try:
            port = f":{parsed.port}" if parsed.port else ""
        except ValueError:
            port = ":<invalid-port>"
        pairs = parse_qsl(parsed.query, keep_blank_values=True)
        redacted_pairs = [
            (key, _REDACTED if is_sensitive_query_key(key) else value)
            for key, value in pairs
        ]
        query = f"?{urlencode(redacted_pairs)}" if redacted_pairs else ""
        rendered = f"{parsed.scheme}://{userinfo}{host}{port}{parsed.path}{query}"
        # Bounded output (R-05): redaction happens first, truncation last,
        # so a secret can never survive past the cut.
        if len(rendered) > MAX_REDACTED_URL_LENGTH:
            rendered = rendered[: MAX_REDACTED_URL_LENGTH - 1] + "…"
        return rendered
    except Exception:
        return "[invalid-url-redacted]"


def redact_text(text: str, max_length: int = 500) -> str:
    """Redact URLs, bearer tokens, and key=value secrets in free text."""
    if not isinstance(text, str):
        text = str(text)
    redacted = _URL_IN_TEXT.sub(lambda m: redact_url(m.group(0)), text)
    redacted = _BEARER.sub("Bearer " + _REDACTED, redacted)
    redacted = _KEY_VALUE.sub(lambda m: f"{m.group(1)}{m.group(2)}{_REDACTED}", redacted)
    if len(redacted) > max_length:
        redacted = redacted[:max_length] + "…"
    return redacted


def redact_mapping(value):
    """Recursively redact sensitive keys in dicts/lists of metadata."""
    if isinstance(value, dict):
        return {
            key: (_REDACTED if _is_sensitive_key(key) else redact_mapping(item))
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [redact_mapping(item) for item in value]
    if isinstance(value, str):
        return redact_text(value, max_length=1000)
    return value


def _is_sensitive_key(key) -> bool:
    """Sensitive-key test using the canonical T2 normalization (F-05).

    Percent-decoding, case, and every whitespace/underscore/hyphen
    separator variant compare equal, so ``Access Token``, ``api key``
    and tab-separated spellings cannot evade redaction.
    """
    if not isinstance(key, str):
        return False
    if is_sensitive_query_key(key):
        return True
    normalized = normalize_sensitive_key(key)
    return any(
        marker in normalized
        for marker in ("authorization", "apikey", "accesstoken", "refreshtoken", "password", "secret", "cookie", "signature", "credential")
    )


def safe_error_summary(exc: BaseException, max_length: int = 500) -> str:
    """Exception text made safe for logs/error summaries (redacted+bounded)."""
    return redact_text(str(exc), max_length=max_length)
