"""E2MC API settings from environment."""

import os
from pathlib import Path


def _env_path(name: str, default: Path) -> Path:
    raw = os.environ.get(name)
    return Path(raw) if raw else default


BASE_DIR = Path(__file__).resolve().parents[2]  # repo root


class Settings:
    def __init__(self) -> None:
        self.data_dir: Path = _env_path("E2MC_DATA_DIR", BASE_DIR / "data")
        self.database_url: str = os.environ.get(
            "E2MC_DATABASE_URL", f"sqlite:///{(self.data_dir / 'e2mc.db').as_posix()}"
        )
        origins = os.environ.get("E2MC_CORS_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000")
        self.cors_origins = [o.strip() for o in origins.split(",") if o.strip()]

    @property
    def projects_dir(self) -> Path:
        return self.data_dir / "projects"


def get_settings() -> Settings:
    return Settings()
