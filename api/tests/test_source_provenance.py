"""T2-A: source provenance validation, compatibility, and migration."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from api.app.db import (
    Base,
    build_engine,
    build_session_factory,
    ensure_source_provenance_columns,
)
from api.app.main import create_app
from api.app.models import RIGHTS_BASES, SOURCE_ORIGIN_TYPES, SourceAnalysis
from api.app.source_provenance import (
    validate_provenance,
    validate_provider_metadata,
    validate_safe_url,
)

PROVENANCE_COLUMNS = {
    "origin_type",
    "provider",
    "provider_id",
    "submitted_url",
    "resolved_url",
    "rights_basis",
    "rights_confirmed_at",
    "provider_metadata_json",
}


def _provenance(**overrides):
    kwargs = {"origin_type": "platform_provider", "provider": "example-platform"}
    kwargs.update(overrides)
    return validate_provenance(
        origin_types=SOURCE_ORIGIN_TYPES, rights_bases=RIGHTS_BASES, **kwargs
    )


# ---------------------------------------------------------------------------
# URL + metadata safety
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "https://cdn.example.com/video.mp4",
        "https://example.com/watch?v=abc123",
        "http://127.0.0.1:8000/clip.mp4",
        "http://localhost/clip.mp4",
    ],
)
def test_safe_urls_accepted(url):
    assert validate_safe_url(url) == url
    assert validate_safe_url(None) is None


@pytest.mark.parametrize(
    "url",
    [
        "http://example.com/clip.mp4",  # plain http off-loopback
        "ftp://example.com/clip.mp4",
        "https://user:pass@example.com/clip.mp4",  # embedded credentials
        "https://example.com/clip.mp4?X-Amz-Signature=abc",  # signed URL
        "https://example.com/clip.mp4?token=abc",
        "https://example.com/clip.mp4?Expires=123",
        "https:///missing-host.mp4",
    ],
)
def test_unsafe_urls_rejected(url):
    with pytest.raises(ValueError):
        validate_safe_url(url)


def test_overlong_url_rejected():
    with pytest.raises(ValueError):
        validate_safe_url("https://example.com/" + "a" * 5000)


@pytest.mark.parametrize(
    "metadata",
    [
        {"Authorization": "Bearer secret"},
        {"access_token": "abc"},
        {"api_key": "abc"},
        {"Cookie": "session=abc"},
        {"nested": {"refresh_token": "abc"}},
        {"download": "https://user:pass@example.com/x.mp4"},
        {"download": "http://example.com/x.mp4"},
        {"blob": "x" * 600},
        {"title": "line\nbreak"},
        "not-a-dict",
        {f"k{i}": i for i in range(60)},
    ],
)
def test_unsafe_provider_metadata_rejected(metadata):
    with pytest.raises(ValueError):
        validate_provider_metadata(metadata)


def test_safe_provider_metadata_accepted():
    cleaned = validate_provider_metadata(
        {"title": "Demo", "views": 12, "public": True, "tags": ["a", "b"], "link": "https://example.com/v"}
    )
    assert cleaned["title"] == "Demo"
    assert validate_provider_metadata(None) == {}


# ---------------------------------------------------------------------------
# provenance cross-field rules
# ---------------------------------------------------------------------------


def test_local_upload_record_is_clean():
    result = _provenance(origin_type="local_upload", provider=None)
    assert result["origin_type"] == "local_upload"
    assert result["provider"] is None


def test_local_upload_with_provider_provenance_rejected():
    with pytest.raises(ValueError):
        _provenance(origin_type="local_upload", provider="example-platform")


def test_platform_provider_requires_provider():
    with pytest.raises(ValueError):
        _provenance(provider=None)


def test_direct_media_url_requires_submitted_url():
    with pytest.raises(ValueError):
        _provenance(origin_type="direct_media_url", provider=None)
    ok = _provenance(
        origin_type="direct_media_url",
        provider=None,
        submitted_url="https://cdn.example.com/movie.mp4",
        rights_basis="own_content",
    )
    assert ok["submitted_url"] == "https://cdn.example.com/movie.mp4"


def test_invalid_enums_rejected():
    with pytest.raises(ValueError):
        _provenance(origin_type="carrier_pigeon")
    with pytest.raises(ValueError):
        _provenance(rights_basis="found_on_internet")


def test_public_url_is_not_treated_as_rights():
    # A resolvable URL with no rights basis stays rights-less: provenance
    # records where media came from, never presumes permission to reuse.
    result = _provenance(
        origin_type="direct_media_url",
        provider=None,
        submitted_url="https://cdn.example.com/movie.mp4",
    )
    assert result["rights_basis"] is None


# ---------------------------------------------------------------------------
# persistence + API compatibility
# ---------------------------------------------------------------------------


def test_upload_reports_local_upload_origin(client, project):
    resp = client.post(
        f"/api/projects/{project['id']}/sources",
        files={"file": ("clip.mp4", b"not-a-real-video-but-uploadable", "video/mp4")},
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["origin_type"] == "local_upload"
    assert body["provider"] is None
    assert body["submitted_url"] is None
    assert body["provider_metadata"] == {}


def test_stored_provenance_round_trips_through_api(client, project, settings):
    factory = build_session_factory(build_engine(settings))
    cleaned = _provenance(
        provider_id="vid-123",
        submitted_url="https://example.com/watch?v=vid-123",
        rights_basis="licensed",
        provider_metadata={"title": "Demo"},
    )
    with factory() as session:
        row = SourceAnalysis(
            project_id=project["id"],
            filename="remote.mp4",
            sha256="ab" * 32,
            origin_type=cleaned["origin_type"],
            provider=cleaned["provider"],
            provider_id=cleaned["provider_id"],
            submitted_url=cleaned["submitted_url"],
            rights_basis=cleaned["rights_basis"],
        )
        session.add(row)
        session.commit()
        source_id = row.id

    listed = client.get(f"/api/projects/{project['id']}/sources").json()
    match = [s for s in listed if s["id"] == source_id]
    assert len(match) == 1
    assert match[0]["origin_type"] == "platform_provider"
    assert match[0]["provider"] == "example-platform"
    assert match[0]["provider_id"] == "vid-123"
    assert match[0]["rights_basis"] == "licensed"


def test_fresh_database_has_provenance_columns(settings):
    engine = build_engine(settings)
    Base.metadata.create_all(engine)
    with engine.connect() as conn:
        columns = {row[1] for row in conn.execute(text("PRAGMA table_info(source_analyses)"))}
    assert PROVENANCE_COLUMNS <= columns


# ---------------------------------------------------------------------------
# upgrade path: pre-T2 database gains columns, rows preserved, idempotent
# ---------------------------------------------------------------------------

_OLD_PROJECTS_DDL = """
CREATE TABLE projects (
    id VARCHAR(32) PRIMARY KEY, name VARCHAR(200) NOT NULL,
    description TEXT NOT NULL, status VARCHAR(20) NOT NULL,
    document_json TEXT NOT NULL, created_at DATETIME NOT NULL,
    updated_at DATETIME NOT NULL
)
"""

# source_analyses exactly as before T2 (no provenance columns).
_OLD_SOURCES_DDL = """
CREATE TABLE source_analyses (
    id VARCHAR(32) PRIMARY KEY, project_id VARCHAR(32) NOT NULL,
    status VARCHAR(20) NOT NULL, phase VARCHAR(32) NOT NULL,
    filename VARCHAR(255) NOT NULL, size_bytes INTEGER NOT NULL,
    sha256 VARCHAR(64) NOT NULL, error TEXT, cancel_requested BOOLEAN NOT NULL,
    analysis_json TEXT, created_at DATETIME NOT NULL,
    started_at DATETIME, finished_at DATETIME, updated_at DATETIME NOT NULL
)
"""

_TS = "2026-01-01 00:00:00.000000"


def _old_database(settings, path):
    """Create a pre-T2 database file with one project + one source row."""
    settings.database_url = f"sqlite:///{path.as_posix()}"
    engine = build_engine(settings)
    with engine.begin() as conn:
        conn.execute(text(_OLD_PROJECTS_DDL))
        conn.execute(text(_OLD_SOURCES_DDL))
        conn.execute(
            text(
                "INSERT INTO projects VALUES (:id, 'Legacy', '', 'ACTIVE', '{}', :ts, :ts)"
            ),
            {"id": "proj-legacy", "ts": _TS},
        )
        conn.execute(
            text(
                "INSERT INTO source_analyses VALUES (:id, 'proj-legacy', 'COMPLETED',"
                " 'completed', 'old.mp4', 1234, :sha, NULL, 0, NULL, :ts, NULL, NULL, :ts)"
            ),
            {"id": "src-legacy", "sha": "cd" * 32, "ts": _TS},
        )
    return engine


def test_upgrade_adds_columns_preserves_rows_and_is_idempotent(settings, tmp_path):
    engine = _old_database(settings, tmp_path / "old.db")

    ensure_source_provenance_columns(engine)
    ensure_source_provenance_columns(engine)  # repeated run: safe no-op

    with engine.connect() as conn:
        columns = {row[1] for row in conn.execute(text("PRAGMA table_info(source_analyses)"))}
        assert PROVENANCE_COLUMNS <= columns
        row = conn.execute(
            text("SELECT filename, sha256, origin_type, provider_metadata_json FROM source_analyses")
        ).fetchone()
    assert row[0] == "old.mp4" and row[1] == "cd" * 32  # existing record untouched
    assert row[2] is None  # NULL reads as local_upload at the API layer
    assert row[3] == "{}"

    # Full application startup on the upgraded database also works and
    # serves the legacy source with local-upload provenance defaults.
    app = create_app(settings)
    with TestClient(app) as client:
        sources = client.get("/api/projects/proj-legacy/sources")
        assert sources.status_code == 200
        (source,) = sources.json()
        assert source["filename"] == "old.mp4"
        assert source["origin_type"] == "local_upload"
        assert source["provider"] is None
        assert source["provider_metadata"] == {}
