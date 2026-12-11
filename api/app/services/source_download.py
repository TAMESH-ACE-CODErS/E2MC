"""Isolated direct-media download service (T4-B1a).

Downloads one already-validated direct-media URL to a caller-provided
staging directory through the T4-A pinned-connection boundary, and
nothing else: no endpoints, no worker integration, no publishing, no
database records. A later stage (T4-B1b) will host this inside the
source worker and probe the staged file for duration/stream validity
before finalization — this service deliberately does **not** claim
media validity or duration (HTTP headers prove neither).

Security contract (all enforced here, on top of T4-A):

- every hop connects via ``connect_pinned`` to the address validated
  for that hop's hostname; the hostname is never re-resolved by this
  service or by the connection object;
- redirects advance only through ``RedirectChain`` (full revalidation
  per hop, immutable policy pinned at operation start);
- each hop uses a fresh single-use connection; responses/connections
  are closed on every path;
- bytes are counted as streamed (headers are hints only), capped at
  ``max_bytes``, bounded by a monotonic total deadline and a per-read
  socket timeout, and cancellable cooperatively between reads. Reads
  use ``read1`` (at most one chunk / one underlying read per call) with
  the socket timeout recomputed as ``min(read_timeout, remaining
  deadline)`` before every blocking read, so neither a trickling
  server nor a stalled one can starve the deadline or cancellation
  checks. Cancellation latency is therefore bounded by one read
  interval (≤ the effective timeout above), never instantaneous;
- the staging filename is server-generated (``download.part`` inside a
  unique per-operation directory) — URL path components never reach
  the filesystem;
- failures raise ``DownloadError`` with a safe category code and a
  secret-free message; partial files are removed on every failure.
"""

import hashlib
import http.client
import math
import re
import socket
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from .. import url_security
from ..url_security import (
    DEFAULT_CONNECT_TIMEOUT_SECONDS,
    DEFAULT_MAX_REDIRECTS,
    DEFAULT_READ_TIMEOUT_SECONDS,
    DEFAULT_TOTAL_DOWNLOAD_DEADLINE_SECONDS,
    UrlConnectionError,
    UrlSecurityError,
    ValidatedUrl,
    begin_redirect_chain,
    connect_pinned,
)

__all__ = [
    "DownloadError",
    "DownloadLimits",
    "DownloadResult",
    "download_direct_media",
]

_CHUNK_BYTES = 64 * 1024
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_USER_AGENT = "E2MC-Ingestion/1.0"
_CONTENT_TYPE_PATTERN = re.compile(r"^[a-z0-9!#$&^_*.\-+]+/[a-z0-9!#$&^_*.\-+]+$")

# UrlSecurityError codes that mean "this URL (or redirect target) is not
# eligible" as opposed to an operational failure.
_UNSAFE_CODES = frozenset(
    {
        "invalid_url",
        "scheme_not_allowed",
        "port_not_allowed",
        "userinfo_rejected",
        "host_invalid",
        "single_label_host",
        "blocked_host_suffix",
        "numeric_host_rejected",
        "signed_query_rejected",
        "dns_failed",
        "dns_no_addresses",
        "dns_unsafe_address",
        "invalid_validated_url",
        "invalid_validated_addresses",
    }
)


class DownloadError(Exception):
    """Structured, secret-safe download failure.

    ``code`` is a stable category (see module docstring/spec list);
    ``message`` is safe to display and log — it never contains URLs,
    query values, credentials, response bodies, or raw exception text.
    The causing exception is chained (``__cause__``) for server-side
    diagnostics.
    """

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class DownloadLimits:
    """Strictly validated resource limits for one download operation."""

    max_bytes: int
    connect_timeout: float = DEFAULT_CONNECT_TIMEOUT_SECONDS
    read_timeout: float = DEFAULT_READ_TIMEOUT_SECONDS
    total_deadline_seconds: float = DEFAULT_TOTAL_DOWNLOAD_DEADLINE_SECONDS
    max_redirects: int = DEFAULT_MAX_REDIRECTS
    # Carried for the caller's post-download probe step (T4-B1b): the
    # download service itself cannot establish media duration and does
    # not enforce it. Validated here so misconfiguration fails early.
    max_duration_seconds: int = 4 * 60 * 60


@dataclass(frozen=True)
class DownloadResult:
    staging_path: Path
    sha256: str
    size_bytes: int
    final_url: str  # canonical final-hop URL (signed URLs never reach here)
    redirects_followed: int
    content_type: Optional[str]  # reported type, sanitized; not proof of media
    max_duration_seconds: int  # echoed for the caller's probe step


def _require_int(name: str, value, *, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}.")
    return value


def _require_positive_number(name: str, value) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or not value > 0
    ):
        raise ValueError(f"{name} must be a finite positive number.")
    return float(value)


def _validate_limits(limits: DownloadLimits) -> None:
    _require_int("max_bytes", limits.max_bytes, minimum=1)
    _require_positive_number("connect_timeout", limits.connect_timeout)
    _require_positive_number("read_timeout", limits.read_timeout)
    _require_positive_number("total_deadline_seconds", limits.total_deadline_seconds)
    _require_int("max_duration_seconds", limits.max_duration_seconds, minimum=1)
    # Redirect policy bounds (0..ABSOLUTE_MAX_REDIRECTS) are enforced by
    # the T4-A primitive itself at chain creation; surface its error.
    url_security._validate_redirect_policy(limits.max_redirects)


def _map_url_error(exc: UrlSecurityError, *, redirect: bool) -> DownloadError:
    if exc.code == "redirect_limit_exceeded":
        return DownloadError(
            "redirect_limit_exceeded", "Too many redirects; the download was stopped."
        )
    if redirect:
        return DownloadError(
            "redirect_rejected", "The server redirect target is not an eligible media URL."
        )
    if exc.code in _UNSAFE_CODES:
        return DownloadError(
            "unsafe_url", "The URL is not eligible for direct-media ingestion."
        )
    return DownloadError("invalid_url", "The URL is invalid.")


def _sanitize_content_type(raw: Optional[str]) -> Optional[str]:
    if not raw:
        return None
    media_type = raw.split(";", 1)[0].strip().lower()
    if len(media_type) > 200 or not _CONTENT_TYPE_PATTERN.fullmatch(media_type):
        return None
    return media_type


def _cleanup_staging(staging_dir: Path) -> None:
    """Best-effort removal; never masks the primary outcome."""
    try:
        (staging_dir / "download.part").unlink(missing_ok=True)
        staging_dir.rmdir()
    except OSError:
        pass


def download_direct_media(
    initial: ValidatedUrl,
    staging_root: Path,
    *,
    limits: DownloadLimits,
    cancel_check: Optional[Callable[[], bool]] = None,
    resolver=None,
    connector: Optional[Callable[[ValidatedUrl], http.client.HTTPConnection]] = None,
) -> DownloadResult:
    """Download ``initial`` (already validated) into a staging file.

    ``initial`` must come from ``url_security.validate_url``. The
    redirect policy is pinned from ``limits`` at operation start and
    the chain lives only in memory for this call. ``resolver`` is
    threaded to redirect validation (production: system resolver).
    ``connector`` defaults to ``connect_pinned`` with the configured
    connect timeout and exists as a test seam — production callers
    must not pass it. Returns only after the file is fully written,
    flushed, and closed; every failure removes the partial file and
    raises ``DownloadError``.

    Cancellation is cooperative: it is observed between bounded reads,
    so worst-case latency after the callback turns true is one read
    interval — at most ``min(read_timeout, remaining deadline)`` plus
    scheduler granularity — never instantaneous, and never more than
    the configured read timeout.

    Duration/media validity are NOT established here: the caller must
    probe ``result.staging_path`` (e.g. ffprobe) before publishing.
    """
    _validate_limits(limits)
    if not isinstance(initial, ValidatedUrl):
        raise DownloadError("invalid_url", "URL was not produced by validation.")
    staging_root = Path(staging_root)
    staging_dir = staging_root / f".dl-{uuid.uuid4().hex}"
    staging_path = staging_dir / "download.part"

    try:
        staging_dir.mkdir(parents=False, exist_ok=False)
    except OSError as exc:
        raise DownloadError(
            "disk_write_failed", "Could not create the download staging area."
        ) from exc

    try:
        return _download_into(
            initial,
            staging_path,
            limits=limits,
            cancel_check=cancel_check,
            resolver=resolver,
            connector=connector,
        )
    except BaseException:
        _cleanup_staging(staging_dir)
        raise


def _download_into(
    initial: ValidatedUrl,
    staging_path: Path,
    *,
    limits: DownloadLimits,
    cancel_check,
    resolver,
    connector,
) -> DownloadResult:
    deadline = time.monotonic() + float(limits.total_deadline_seconds)
    try:
        chain = begin_redirect_chain(initial, max_redirects=limits.max_redirects)
    except UrlSecurityError as exc:
        if exc.code == "invalid_redirect_policy":
            raise  # configuration error: fail loudly, not as a download failure
        raise _map_url_error(exc, redirect=False) from exc

    connect = connector or (
        lambda validated: connect_pinned(validated, timeout=float(limits.connect_timeout))
    )

    hasher = hashlib.sha256()
    total = 0
    out = None
    try:
        try:
            out = open(staging_path, "xb")
        except OSError as exc:
            raise DownloadError(
                "disk_write_failed", "Could not create the download staging file."
            ) from exc

        while True:
            if cancel_check is not None and cancel_check():
                raise DownloadError("cancelled", "Download cancelled.")
            if time.monotonic() > deadline:
                raise DownloadError(
                    "total_deadline_exceeded", "Download exceeded its time limit."
                )
            current = chain.current
            connection = None
            response = None
            try:
                try:
                    connection = connect(current)
                except UrlConnectionError as exc:
                    code = exc.code if exc.code in ("connect_failed", "tls_failed") else "connect_failed"
                    message = (
                        "Secure connection to the host failed verification."
                        if code == "tls_failed"
                        else "Could not connect to the host."
                    )
                    raise DownloadError(code, message) from exc
                except UrlSecurityError as exc:
                    raise _map_url_error(exc, redirect=chain.hops > 0) from exc

                _apply_read_timeout(connection, _effective_timeout(limits, deadline))
                try:
                    connection.request(
                        "GET",
                        current.normalized.path_and_query,
                        headers={
                            "Accept-Encoding": "identity",
                            "User-Agent": _USER_AGENT,
                        },
                    )
                    response = connection.getresponse()
                except (socket.timeout, TimeoutError) as exc:
                    raise _timeout_error(exc, deadline, cancel_check) from exc
                except (http.client.HTTPException, OSError) as exc:
                    raise DownloadError(
                        "invalid_response", "The server response could not be read."
                    ) from exc

                status = response.status
                if status in _REDIRECT_STATUSES:
                    location = response.getheader("Location")
                    if not location:
                        raise DownloadError(
                            "invalid_response", "Redirect response had no usable target."
                        )
                    try:
                        chain = chain.next(location, resolver=resolver)
                    except UrlSecurityError as exc:
                        raise _map_url_error(exc, redirect=True) from exc
                    continue

                if status != 200:
                    raise DownloadError(
                        "http_status", f"The server responded with status {status}."
                    )

                _validate_transfer_encoding(response)
                encoding = response.getheader("Content-Encoding")
                if encoding is not None and encoding.strip().lower() not in ("", "identity"):
                    raise DownloadError(
                        "unsupported_content_encoding",
                        "The server used a content encoding that is not accepted.",
                    )

                content_type = _sanitize_content_type(response.getheader("Content-Type"))
                declared_length = _check_declared_length(
                    response.getheader("Content-Length"), limits
                )

                while True:
                    if cancel_check is not None and cancel_check():
                        raise DownloadError("cancelled", "Download cancelled.")
                    _apply_read_timeout(connection, _effective_timeout(limits, deadline))
                    try:
                        # read1 returns after at most one chunk / one
                        # underlying read, so deadline+cancellation checks
                        # run between trickle bursts instead of starving
                        # inside one accumulating read() (A-01/A-02).
                        chunk = response.read1(_CHUNK_BYTES)
                    except (socket.timeout, TimeoutError) as exc:
                        raise _timeout_error(exc, deadline, cancel_check) from exc
                    except (http.client.HTTPException, OSError) as exc:
                        raise DownloadError(
                            "invalid_response", "The server response could not be read."
                        ) from exc
                    if cancel_check is not None and cancel_check():
                        raise DownloadError("cancelled", "Download cancelled.")
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > limits.max_bytes:
                        raise DownloadError(
                            "too_large", "Download exceeded the maximum source size."
                        )
                    hasher.update(chunk)
                    try:
                        out.write(chunk)
                    except OSError as exc:
                        raise DownloadError(
                            "disk_write_failed", "Writing the downloaded file failed."
                        ) from exc
                if time.monotonic() >= deadline:
                    raise DownloadError(
                        "total_deadline_exceeded", "Download exceeded its time limit."
                    )
                # http.client's bounded read() returns partial data silently
                # on truncation; the declared length is the only witness.
                if declared_length is not None and total != declared_length:
                    raise DownloadError(
                        "invalid_response",
                        "The server response ended before its declared size.",
                    )
            finally:
                if response is not None:
                    try:
                        response.close()
                    except Exception:
                        pass
                if connection is not None:
                    try:
                        connection.close()
                    except Exception:
                        pass

            # Success for this hop: finish the file before reporting it.
            try:
                out.flush()
                out.close()
            except OSError as exc:
                raise DownloadError(
                    "disk_write_failed", "Writing the downloaded file failed."
                ) from exc
            out = None
            return DownloadResult(
                staging_path=staging_path,
                sha256=hasher.hexdigest(),
                size_bytes=total,
                final_url=chain.current.normalized.url,
                redirects_followed=chain.hops,
                content_type=content_type,
                max_duration_seconds=limits.max_duration_seconds,
            )
    except DownloadError:
        raise
    except UrlSecurityError as exc:
        raise _map_url_error(exc, redirect=False) from exc
    except Exception as exc:
        raise DownloadError(
            "internal_download_error", "The download failed unexpectedly."
        ) from exc
    finally:
        if out is not None:
            try:
                out.close()
            except Exception:
                pass


def _effective_timeout(limits: DownloadLimits, deadline: float) -> float:
    """Socket timeout for the next blocking read: min(read, remaining).

    Raises the deadline error when the budget is already spent, so a
    read that starts before the deadline cannot run past it by more
    than the scheduler granularity of one bounded read1.
    """
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise DownloadError(
            "total_deadline_exceeded", "Download exceeded its time limit."
        )
    return min(float(limits.read_timeout), remaining)


def _timeout_error(exc: BaseException, deadline: float, cancel_check) -> DownloadError:
    """Classify a blocking-read timeout deterministically (A-01/A-02).

    Precedence: cancellation (re-checked at the moment the timeout
    fires) > total deadline > ordinary read timeout. A raising
    cancel_check propagates to the outer handler, which normalizes it
    to a secret-safe internal error.
    """
    if cancel_check is not None and cancel_check():
        return DownloadError("cancelled", "Download cancelled.")
    if time.monotonic() >= deadline:
        return DownloadError(
            "total_deadline_exceeded", "Download exceeded its time limit."
        )
    return DownloadError(
        "read_timeout", "Timed out waiting for the server response."
    )


def _validate_transfer_encoding(response) -> None:
    """Accept exactly one framing: a sole ``chunked`` transfer coding.

    ``http.client`` only implements chunked framing; any other final
    coding (gzip, compress, deflate…), duplicated chunked, empty or
    malformed values are ambiguous and rejected fail-closed (A-03).
    ``getheader`` combines duplicate headers with ", ", which the
    split below naturally exposes.
    """
    raw = response.getheader("Transfer-Encoding")
    if raw is None:
        return
    codings = [part.strip().lower() for part in raw.split(",")]
    if codings != ["chunked"]:
        raise DownloadError(
            "invalid_response",
            "The server used a transfer encoding that is not accepted.",
        )


def _apply_read_timeout(connection, read_timeout: float) -> None:
    sock = getattr(connection, "sock", None)
    if sock is not None:
        try:
            sock.settimeout(float(read_timeout))
        except (AttributeError, OSError):
            pass


def _check_declared_length(raw: Optional[str], limits: DownloadLimits) -> Optional[int]:
    """Content-Length is an early hint only; streamed bytes rule.

    Returns the declared length (or None) so the caller can verify the
    streamed total against it at EOF — http.client's bounded read()
    does not raise on truncation.
    """
    if raw is None:
        return None
    try:
        declared = int(raw.strip())
    except (ValueError, AttributeError) as exc:
        raise DownloadError(
            "invalid_response", "The server response had an invalid size header."
        ) from exc
    if declared < 0:
        raise DownloadError(
            "invalid_response", "The server response had an invalid size header."
        )
    if declared > limits.max_bytes:
        raise DownloadError(
            "too_large", "Download exceeded the maximum source size."
        )
    return declared
