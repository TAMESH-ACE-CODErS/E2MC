import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from api.app.config import Settings  # noqa: E402
from api.app.main import create_app  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402


@pytest.fixture
def settings(tmp_path) -> Settings:
    s = Settings()
    s.data_dir = tmp_path / "data"
    s.database_url = f"sqlite:///{(s.data_dir / 'test.db').as_posix()}"
    s.cors_origins = ["http://localhost:3000"]
    return s


@pytest.fixture
def client(settings):
    app = create_app(settings)
    with TestClient(app) as c:
        yield c


@pytest.fixture
def project(client):
    resp = client.post("/api/projects", json={"name": "Test Project"})
    assert resp.status_code == 201
    return resp.json()
