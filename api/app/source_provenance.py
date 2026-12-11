"""Validation for source-ingestion provenance metadata (T2-A).

Provenance describes *where a source came from and on what rights basis
it was submitted* — deliberately separate from media-processing status.
It is validated before anything is persisted, and it must never carry
credentials, cookies, authorization data, or signed-URL secrets: those
would turn a metadata column into a credential store.

Nothing here fetches URLs. Provider resolution/download is a later stage
(T4); this module only ensures that whatever a future ingestion path
records is safe and well-formed.
"""

import json
import re
from typing import Optional
from urllib.parse import parse_qsl, unquote, urlparse

# Canonical enumerations live with the models (the domain vocabulary the
# columns store); imported lazily by callers from there.
PROVIDER_PATTERN = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")

MAX_URL_LENGTH = 4096
MAX_PROVIDER_ID_LENGTH = 255
MAX_METADATA_BYTES = 8192
MAX_METADATA_KEYS = 50
MAX_METADATA_KEY_LENGTH = 64
MAX_METADATA_VALUE_LENGTH = 512

# Query parameters that typically carry signed-URL material. Persisting a
# URL with these would store a reusable secret in plaintext metadata.
_SENSITIVE_QUERY_KEYS = frozenset(
    {
        "sig",
        "signature",
        "token",
        "access_token",
        "auth",
        "key",
        "api_key",
        "apikey",
        "secret",
        "expires",
        "expiry",
        "x-amz-signature",
        "x-amz-credential",
        "x-goog-signature",
        "authorization",
    }
)

# Public alias for reuse by the T4 URL-security layer (url_security.py):
# one canonical sensitive-parameter set, no duplicated vocabulary.
SENSITIVE_QUERY_KEYS = _SENSITIVE_QUERY_KEYS


def normalize_sensitive_key(key: str) -> str:
    """Canonical form for sensitive-key comparison (T4-A.1/F-05).

    Percent-decodes, lowercases, and removes every whitespace/underscore/
    hyphen separator, so ``access_token``, ``Access Token``, ``API-KEY``
    and ``%61ccess%5Ftoken`` all compare equal to their canonical entry.
    This is the single rule shared by provenance validation and the
    URL-security redactors.
    """
    return re.sub(r"[\s_-]+", "", unquote(key).strip().lower())


_NORMALIZED_SENSITIVE_KEYS = frozenset(
    normalize_sensitive_key(key) for key in _SENSITIVE_QUERY_KEYS
)


def is_sensitive_query_key(key) -> bool:
    """True when ``key`` names a signed/credential parameter (canonical rule)."""
    return isinstance(key, str) and normalize_sensitive_key(key) in _NORMALIZED_SENSITIVE_KEYS

# Substrings (after lower-casing and stripping _/-) that mark a metadata
# key as credential-like. Matching is deliberately broad: legitimate
# provider metadata has no need for these fields.
_SENSITIVE_KEY_MARKERS = (
    "authorization",
    "cookie",
    "password",
    "passwd",
    "secret",
    "token",
    "apikey",
    "credential",
    "session",
    "privatekey",
    "signature",
)


def _is_loopback(hostname: Optional[str]) -> bool:
    return hostname in ("127.0.0.1", "localhost", "::1")


def validate_safe_url(url: Optional[str], *, field: str = "url") -> Optional[str]:
    """Validate a URL that is safe to persist in provenance metadata.

    Rules: https anywhere; http only for loopback hosts (mirroring the AI
    provider rule in ``ai_service``); a hostname is required; no embedded
    credentials (userinfo); no signed-URL query parameters. Returns the
    URL unchanged (or None) so callers can store the validated value.
    """
    if url is None:
        return None
    if not isinstance(url, str):
        raise ValueError(f"{field} must be a string")
    if len(url) > MAX_URL_LENGTH:
        raise ValueError(f"{field} is too long (max {MAX_URL_LENGTH} characters)")
    parsed = urlparse(url)
    if parsed.scheme not in ("https", "http"):
        raise ValueError(f"{field} must use https (http is allowed only for loopback hosts)")
    if parsed.scheme == "http" and not _is_loopback(parsed.hostname):
        raise ValueError(f"{field} must use https (http is allowed only for loopback hosts)")
    if not parsed.hostname:
        raise ValueError(f"{field} must include a host")
    if parsed.username or parsed.password:
        raise ValueError(f"{field} must not contain credentials")
    for key, _value in parse_qsl(parsed.query, keep_blank_values=True):
        if is_sensitive_query_key(key):
            raise ValueError(f"{field} must not contain signed or credential query parameters")
    return url


def validate_provider(provider: Optional[str]) -> Optional[str]:
    if provider is None:
        return None
    if not isinstance(provider, str) or not PROVIDER_PATTERN.fullmatch(provider):
        raise ValueError("provider must be a lowercase identifier (letters, digits, '.', '_', '-')")
    return provider


def validate_provider_id(provider_id: Optional[str]) -> Optional[str]:
    if provider_id is None:
        return None
    if not isinstance(provider_id, str) or not provider_id.strip():
        raise ValueError("provider_id must be a non-empty string")
    if len(provider_id) > MAX_PROVIDER_ID_LENGTH:
        raise ValueError(f"provider_id is too long (max {MAX_PROVIDER_ID_LENGTH} characters)")
    if any(ord(ch) < 32 for ch in provider_id):
        raise ValueError("provider_id must not contain control characters")
    return provider_id


def validate_provider_metadata(metadata) -> dict:
    """Validate provider metadata destined for ``provider_metadata_json``.

    Accepts None (-> {}) or a flat-ish dict of JSON scalars. Rejects
    credential-like keys, oversized keys/values/documents, control
    characters in strings, and any string value that is itself an unsafe
    URL (userinfo or http-to-non-loopback) — metadata must not become a
    side channel for secrets.
    """
    if metadata is None:
        return {}
    if not isinstance(metadata, dict):
        raise ValueError("provider metadata must be an object")
    if len(metadata) > MAX_METADATA_KEYS:
        raise ValueError(f"provider metadata has too many keys (max {MAX_METADATA_KEYS})")
    cleaned: dict = {}
    for key, value in metadata.items():
        if not isinstance(key, str) or not key or len(key) > MAX_METADATA_KEY_LENGTH:
            raise ValueError("provider metadata keys must be non-empty strings")
        normalized = normalize_sensitive_key(key)
        if any(marker in normalized for marker in _SENSITIVE_KEY_MARKERS):
            raise ValueError(f"provider metadata must not contain credential-like key {key!r}")
        cleaned[key] = _validate_metadata_value(value)
    serialized = json.dumps(cleaned, separators=(",", ":"), ensure_ascii=False)
    if len(serialized.encode("utf-8")) > MAX_METADATA_BYTES:
        raise ValueError(f"provider metadata is too large (max {MAX_METADATA_BYTES} bytes)")
    return cleaned


def _validate_metadata_value(value):
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, str):
        if len(value) > MAX_METADATA_VALUE_LENGTH:
            raise ValueError("provider metadata values are too long")
        if any(ord(ch) < 32 for ch in value):
            raise ValueError("provider metadata values must not contain control characters")
        if "://" in value:
            # A URL embedded in metadata gets the same safety rules minus
            # the query-secret scan (values here are display strings, and
            # the full URL fields are validated separately).
            parsed = urlparse(value)
            if parsed.username or parsed.password:
                raise ValueError("provider metadata must not contain URLs with credentials")
            if parsed.scheme == "http" and not _is_loopback(parsed.hostname):
                raise ValueError("provider metadata URLs must use https")
        return value
    if isinstance(value, list):
        if len(value) > 50:
            raise ValueError("provider metadata lists are too long")
        return [_validate_metadata_value(item) for item in value]
    if isinstance(value, dict):
        return validate_provider_metadata_nested(value)
    raise ValueError("provider metadata values must be JSON scalars, lists, or objects")


def validate_provider_metadata_nested(metadata: dict) -> dict:
    """Recursive helper: nested objects obey the same key rules, bounded."""
    cleaned: dict = {}
    for key, value in metadata.items():
        if not isinstance(key, str) or not key or len(key) > MAX_METADATA_KEY_LENGTH:
            raise ValueError("provider metadata keys must be non-empty strings")
        normalized = normalize_sensitive_key(key)
        if any(marker in normalized for marker in _SENSITIVE_KEY_MARKERS):
            raise ValueError(f"provider metadata must not contain credential-like key {key!r}")
        cleaned[key] = _validate_metadata_value(value)
    return cleaned


def validate_provenance(
    *,
    origin_type: str,
    provider: Optional[str] = None,
    provider_id: Optional[str] = None,
    submitted_url: Optional[str] = None,
    resolved_url: Optional[str] = None,
    rights_basis: Optional[str] = None,
    provider_metadata=None,
    origin_types,
    rights_bases,
) -> dict:
    """Validate a complete provenance record; returns cleaned values.

    Cross-field rules beyond shape checks:
    - ``local_upload`` sources carry no provider/URL provenance;
    - ``platform_provider`` requires a provider identifier;
    - a rights basis, when recorded, requires the confirmation timestamp
      to be supplied by the caller separately (this function is pure;
      timestamp handling stays with the write path).
    """
    if origin_type not in origin_types:
        raise ValueError(f"Invalid origin_type {origin_type!r}")
    provider = validate_provider(provider)
    provider_id = validate_provider_id(provider_id)
    submitted_url = validate_safe_url(submitted_url, field="submitted_url")
    resolved_url = validate_safe_url(resolved_url, field="resolved_url")
    if rights_basis is not None and rights_basis not in rights_bases:
        raise ValueError(f"Invalid rights_basis {rights_basis!r}")
    metadata = validate_provider_metadata(provider_metadata)
    if origin_type == "local_upload" and (provider or provider_id or submitted_url or resolved_url):
        raise ValueError("local_upload sources must not carry provider or URL provenance")
    if origin_type == "platform_provider" and not provider:
        raise ValueError("platform_provider sources require a provider identifier")
    if origin_type == "direct_media_url" and not submitted_url:
        raise ValueError("direct_media_url sources require a submitted_url")
    return {
        "origin_type": origin_type,
        "provider": provider,
        "provider_id": provider_id,
        "submitted_url": submitted_url,
        "resolved_url": resolved_url,
        "rights_basis": rights_basis,
        "provider_metadata": metadata,
    }
