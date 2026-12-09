import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from api.app.db import Base, build_engine, build_session_factory
from api.app.models import Job


def test_sqlite_pragmas(settings):
    engine = build_engine(settings)
    Base.metadata.create_all(engine)
    with engine.connect() as conn:
        assert conn.execute(text("PRAGMA foreign_keys")).scalar() == 1
        assert str(conn.execute(text("PRAGMA journal_mode")).scalar()).lower() == "wal"


def test_foreign_keys_enforced(settings):
    engine = build_engine(settings)
    Base.metadata.create_all(engine)
    factory = build_session_factory(engine)
    with factory() as session:
        session.add(Job(project_id="does-not-exist", status="QUEUED"))
        with pytest.raises(IntegrityError):
            session.commit()
