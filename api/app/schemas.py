"""Request/response schemas."""

from datetime import datetime, timezone
from typing import Any, Optional

from pydantic import BaseModel, Field, field_serializer


def _utc_iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


class ProjectCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str = ""
    document: Optional[dict[str, Any]] = None


class ProjectUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=200)
    description: Optional[str] = None
    status: Optional[str] = None
    document: Optional[dict[str, Any]] = None


class ProjectOut(BaseModel):
    id: str
    name: str
    description: str
    status: str
    document: dict[str, Any]
    created_at: datetime
    updated_at: datetime

    @field_serializer("created_at", "updated_at")
    def _serialize_times(self, value: datetime) -> str:
        return _utc_iso(value)


class JobOut(BaseModel):
    id: str
    project_id: str
    status: str
    error: Optional[str] = None
    output_documentary: Optional[str] = None
    output_short: Optional[str] = None
    created_at: datetime
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None

    @field_serializer("created_at", "started_at", "finished_at")
    def _serialize_times(self, value: Optional[datetime]) -> Optional[str]:
        return _utc_iso(value)
