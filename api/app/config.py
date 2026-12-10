"""E2MC API settings from environment."""

import os
from pathlib import Path


def _env_path(name: str, default: Path) -> Path:
    raw = os.environ.get(name)
    return Path(raw) if raw else default


BASE_DIR = Path(__file__).resolve().parents[2]  # repo root

DEFAULT_MAX_REQUEST_BYTES = 12 * 1024 * 1024  # 12 MiB: 10 MiB asset + multipart overhead
MAX_CONFIGURABLE_MAX_REQUEST_BYTES = 64 * 1024 * 1024
DEFAULT_MAX_SOURCE_BYTES = 2 * 1024 * 1024 * 1024  # 2 GiB source videos


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_ai_timeout() -> int:
    """Read E2MC_AI_TIMEOUT_SECONDS (5-120); fall back to 30 when invalid."""
    raw = os.environ.get("E2MC_AI_TIMEOUT_SECONDS")
    if raw is None:
        return 30
    try:
        value = int(raw)
    except ValueError:
        return 30
    if value < 5 or value > 120:
        return 30
    return value


def _env_max_source_bytes() -> int:
    """Read E2MC_MAX_SOURCE_BYTES; fall back to 2 GiB when invalid."""
    raw = os.environ.get("E2MC_MAX_SOURCE_BYTES")
    if raw is None:
        return DEFAULT_MAX_SOURCE_BYTES
    try:
        value = int(raw)
    except ValueError:
        return DEFAULT_MAX_SOURCE_BYTES
    if value <= 0:
        return DEFAULT_MAX_SOURCE_BYTES
    return value


def _env_max_request_bytes() -> int:
    """Read E2MC_MAX_REQUEST_BYTES; fall back to the default when invalid/unreasonable."""
    raw = os.environ.get("E2MC_MAX_REQUEST_BYTES")
    if raw is None:
        return DEFAULT_MAX_REQUEST_BYTES
    try:
        value = int(raw)
    except ValueError:
        return DEFAULT_MAX_REQUEST_BYTES
    if value <= 0 or value > MAX_CONFIGURABLE_MAX_REQUEST_BYTES:
        return DEFAULT_MAX_REQUEST_BYTES
    return value


class Settings:
    def __init__(self) -> None:
        self.data_dir: Path = _env_path("E2MC_DATA_DIR", BASE_DIR / "data")
        self.database_url: str = os.environ.get(
            "E2MC_DATABASE_URL", f"sqlite:///{(self.data_dir / 'e2mc.db').as_posix()}"
        )
        origins = os.environ.get("E2MC_CORS_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000")
        self.cors_origins = [o.strip() for o in origins.split(",") if o.strip()]
        self.max_request_bytes = _env_max_request_bytes()
        # Optional AI assistance (Stage 5.1). Disabled unless explicitly
        # enabled; the API key stays server-side and is never exposed.
        self.ai_enabled: bool = _env_bool("E2MC_AI_ENABLED")
        self.ai_base_url: str = os.environ.get(
            "E2MC_AI_BASE_URL", "https://api.openai.com/v1"
        ).strip().rstrip("/")
        self.ai_api_key: str = os.environ.get("E2MC_AI_API_KEY", "")
        self.ai_model: str = os.environ.get("E2MC_AI_MODEL", "").strip()
        self.ai_timeout_seconds: int = _env_ai_timeout()
        self.ai_transcription_model: str = os.environ.get(
            "E2MC_AI_TRANSCRIPTION_MODEL", ""
        ).strip()
        self.max_source_bytes: int = _env_max_source_bytes()

    @property
    def projects_dir(self) -> Path:
        return self.data_dir / "projects"


def get_settings() -> Settings:
    return Settings()
