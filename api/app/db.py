"""Database engine and session management."""

from pathlib import Path

from sqlalchemy import create_engine, event, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from .config import Settings


class Base(DeclarativeBase):
    pass


def _apply_sqlite_pragmas(dbapi_connection, _connection_record) -> None:
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA busy_timeout=5000")
    cursor.close()


def build_engine(settings: Settings):
    url = settings.database_url
    if url.startswith("sqlite:///"):
        db_path = Path(url.replace("sqlite:///", "", 1))
        db_path.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(
        url, connect_args={"check_same_thread": False} if url.startswith("sqlite") else {}
    )
    if url.startswith("sqlite"):
        event.listen(engine, "connect", _apply_sqlite_pragmas)
    return engine


def build_session_factory(engine):
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def ensure_source_dedup_index(engine) -> None:
    """Create the (project_id, sha256) unique index on existing databases.

    Fresh databases already get it from the model via create_all(). If
    existing rows violate uniqueness, fail loudly with a clear message —
    never silently delete or merge user source records.
    """
    if not engine.url.get_dialect().name.startswith("sqlite"):
        return
    try:
        with engine.begin() as connection:
            connection.execute(
                text(
                    "CREATE UNIQUE INDEX IF NOT EXISTS uq_source_project_sha "
                    "ON source_analyses (project_id, sha256)"
                )
            )
    except IntegrityError as exc:
        raise RuntimeError(
            "Duplicate source rows exist for the same project and content hash; "
            "resolve the duplicates before starting E2MC (no data was changed)."
        ) from exc


def ensure_clip_active_index(engine) -> None:
    """Create the partial unique index on existing databases (Stage 6.3).

    At most one QUEUED/RUNNING clip job per candidate+profile-enforced-by-
    application code; the index is the database-level backstop and matches
    the model definition used for fresh databases.
    """
    if not engine.url.get_dialect().name.startswith("sqlite"):
        return
    with engine.begin() as connection:
        connection.execute(
            text(
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_clip_active_candidate "
                "ON clip_jobs (candidate_id) "
                "WHERE status IN ('QUEUED', 'RUNNING')"
            )
        )


def ensure_highlight_columns(engine) -> None:
    """Add Stage 6.2B provenance columns to pre-existing highlight tables.

    create_all() never alters existing tables, so columns added after a
    database already exists are applied here idempotently via PRAGMA checks.
    """
    if not engine.url.get_dialect().name.startswith("sqlite"):
        return
    with engine.begin() as connection:
        existing = {
            row[1]
            for row in connection.execute(text("PRAGMA table_info(highlight_analyses)"))
        }
        if not existing:
            return  # table created fresh from the model instead
        if "ai_refined_count" not in existing:
            connection.execute(
                text("ALTER TABLE highlight_analyses ADD COLUMN ai_refined_count INTEGER")
            )
        if "ai_candidate_count" not in existing:
            connection.execute(
                text("ALTER TABLE highlight_analyses ADD COLUMN ai_candidate_count INTEGER")
            )


# (column name, SQL type/default) for T2-A source provenance. Types match
# the SourceAnalysis model; provider_metadata_json carries a DEFAULT so
# pre-existing rows read as {} instead of NULL.
_SOURCE_PROVENANCE_COLUMNS = (
    ("origin_type", "VARCHAR(32)"),
    ("provider", "VARCHAR(64)"),
    ("provider_id", "VARCHAR(255)"),
    ("submitted_url", "TEXT"),
    ("resolved_url", "TEXT"),
    ("rights_basis", "VARCHAR(32)"),
    ("rights_confirmed_at", "DATETIME"),
    ("provider_metadata_json", "TEXT NOT NULL DEFAULT '{}'"),
)


def ensure_source_provenance_columns(engine) -> None:
    """Add T2-A provenance columns to pre-existing source_analyses tables.

    create_all() never alters existing tables, so columns added after a
    database exists are applied here idempotently via PRAGMA checks,
    inside one transaction. Existing rows are never modified or deleted:
    provenance stays NULL (read as local_upload) until a future ingestion
    path records it.
    """
    if not engine.url.get_dialect().name.startswith("sqlite"):
        return
    with engine.begin() as connection:
        existing = {
            row[1]
            for row in connection.execute(text("PRAGMA table_info(source_analyses)"))
        }
        if not existing:
            return  # table created fresh from the model instead
        for name, ddl in _SOURCE_PROVENANCE_COLUMNS:
            if name not in existing:
                connection.execute(text(f"ALTER TABLE source_analyses ADD COLUMN {name} {ddl}"))
        connection.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_source_provider_ref "
                "ON source_analyses (project_id, provider, provider_id)"
            )
        )
