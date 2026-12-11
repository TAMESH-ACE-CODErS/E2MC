"""Request/response schemas."""

from datetime import datetime, timezone
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_serializer, field_validator, model_validator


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


class JobConfigOut(BaseModel):
    outputs: list[str]
    scene_count: int
    total_duration_seconds: float
    audio_source: str
    subtitles: bool


class JobOut(BaseModel):
    id: str
    project_id: str
    status: str
    error: Optional[str] = None
    output_documentary: Optional[str] = None
    output_short: Optional[str] = None
    config: Optional[JobConfigOut] = None
    created_at: datetime
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None

    @field_serializer("created_at", "started_at", "finished_at")
    def _serialize_times(self, value: Optional[datetime]) -> Optional[str]:
        return _utc_iso(value)


class PreflightSceneOut(BaseModel):
    id: str
    status: str
    issues: list[str]


class PreflightOut(BaseModel):
    ready: bool
    blocking: list[str]
    warnings: list[str]
    scenes: list[PreflightSceneOut]


class AssetOut(BaseModel):
    id: str
    filename: str
    original_name: str
    format: str
    width: int
    height: int
    path: str
    media_ref: str
    size_bytes: int
    created_at: datetime
    used_by_scene_ids: list[str] = Field(default_factory=list)
    missing: bool = False

    @field_serializer("created_at")
    def _serialize_created(self, value: datetime) -> str:
        return _utc_iso(value) or ""


SCRIPT_STATUSES = ("DRAFT", "IN_REVIEW", "APPROVED")


class ScriptUpdate(BaseModel):
    title: str = Field(default="", max_length=200)
    content: str = Field(default="", max_length=1_000_000)
    status: str = "DRAFT"


class ScriptOut(BaseModel):
    id: str
    project_id: str
    title: str
    content: str
    status: str
    word_count: int
    estimated_duration_seconds: float
    created_at: datetime
    updated_at: datetime

    @field_serializer("created_at", "updated_at")
    def _serialize_times(self, value: datetime) -> str:
        return _utc_iso(value)


class ScriptAssistRequest(BaseModel):
    mode: Literal["generate", "rewrite"]
    brief: Optional[str] = Field(default=None, max_length=2000)
    content: Optional[str] = Field(default=None, max_length=20_000)

    @model_validator(mode="after")
    def _mode_fields(self) -> "ScriptAssistRequest":
        if not (self.brief or "").strip():
            raise ValueError("brief is required")
        if self.mode == "rewrite" and not (self.content or "").strip():
            raise ValueError("content is required for rewrite mode")
        return self


class ScriptAssistResponse(BaseModel):
    title: str
    content: str
    model: str


class AiStatusOut(BaseModel):
    enabled: bool


class SourceSummaryOut(BaseModel):
    id: str
    filename: str
    size_bytes: int
    sha256: str
    status: str
    phase: str
    duration_seconds: Optional[float] = None
    width: Optional[int] = None
    height: Optional[int] = None
    transcript_status: Optional[str] = None
    transcript_segments: Optional[int] = None
    scene_count: Optional[int] = None
    error: Optional[str] = None
    created_at: datetime
    updated_at: datetime

    @field_serializer("created_at", "updated_at")
    def _serialize_times(self, value: datetime) -> str:
        return _utc_iso(value)


class SourceDetailOut(SourceSummaryOut):
    analysis: Optional[dict[str, Any]] = None


class HighlightCandidateOut(BaseModel):
    id: str
    rank: int
    start_seconds: float
    end_seconds: float
    duration_seconds: float
    score: float
    components: dict[str, float]
    title: str
    rationale: str
    evidence: list[dict[str, Any]]
    scenes: list[int]
    standalone: bool


class HighlightDetailOut(BaseModel):
    source_id: str
    status: str
    phase: str
    method: Optional[str] = None
    ai_refined_count: Optional[int] = None
    ai_candidate_count: Optional[int] = None
    detector_version: Optional[str] = None
    note: Optional[str] = None
    error: Optional[str] = None
    candidate_count: int = 0
    candidates: list[HighlightCandidateOut] = []
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None

    @field_serializer("created_at", "updated_at")
    def _serialize_times(self, value: Optional[datetime]) -> Optional[str]:
        return _utc_iso(value) if value is not None else None


class ClipTriggerRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidate_ids: list[str] = Field(..., min_length=1, max_length=50)


class ClipJobOut(BaseModel):
    id: str
    candidate_id: str
    candidate_title: str
    profile: str
    status: str
    phase: str
    requested_start: float
    requested_end: float
    requested_duration: float
    output_duration: Optional[float] = None
    output_width: Optional[int] = None
    output_height: Optional[int] = None
    container: Optional[str] = None
    video_codec: Optional[str] = None
    audio_codec: Optional[str] = None
    size_bytes: Optional[int] = None
    error: Optional[str] = None
    media_path: Optional[str] = None
    created_at: datetime
    updated_at: datetime

    @field_serializer("created_at", "updated_at")
    def _serialize_times(self, value: datetime) -> str:
        return _utc_iso(value)


class ClipTriggerOut(BaseModel):
    jobs: list[ClipJobOut]


class ClipQcOut(BaseModel):
    """Persisted advisory QC record. ``state`` is the QC execution
    lifecycle; ``status`` is the analysis verdict, which stays visible even
    when the analysis was incomplete."""

    clip_job_id: str
    project_id: str
    state: str
    status: Optional[str] = None
    qc_version: Optional[str] = None
    findings: list[Any] = Field(default_factory=list)
    measured: dict[str, Any] = Field(default_factory=dict)
    error: Optional[str] = None
    created_at: datetime
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None
    updated_at: datetime

    @field_serializer("created_at", "started_at", "finished_at", "updated_at")
    def _serialize_times(self, value: Optional[datetime]) -> Optional[str]:
        return _utc_iso(value) if value is not None else None


class ClipReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: Optional[str] = Field(default=None, max_length=500)

    @field_validator("reason")
    @classmethod
    def _clean_reason(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None


class ClipReviewOut(BaseModel):
    id: str
    clip_job_id: str
    project_id: str
    decision: str
    rejection_reason: Optional[str] = None
    created_at: datetime
    updated_at: datetime
    decided_at: Optional[datetime] = None

    @field_serializer("created_at", "updated_at", "decided_at")
    def _serialize_times(self, value: Optional[datetime]) -> Optional[str]:
        return _utc_iso(value) if value is not None else None


class SceneAssistRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    instruction: Optional[str] = Field(default=None, max_length=2000)


class SceneAssistResponse(BaseModel):
    title: str
    subtitle: str
    duration_seconds: float
    model: str


class StoryboardSceneProposal(BaseModel):
    """One AI-proposed scene. Extra fields (ids, image paths) are forbidden:
    the apply endpoint treats every client field as untrusted input."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(default="", max_length=200)
    subtitle: str = Field(min_length=1, max_length=5000)
    duration_seconds: float = Field(gt=0, le=3600, allow_inf_nan=False)
    seed: int = 200

    @field_validator("seed", "duration_seconds", mode="before")
    @classmethod
    def _reject_bool(cls, value):
        if isinstance(value, bool):
            raise ValueError("Boolean values are not valid numbers here.")
        return value

    @field_validator("subtitle", mode="after")
    @classmethod
    def _subtitle_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("subtitle must not be blank")
        return value.strip()


class StoryboardAssistResponse(BaseModel):
    scenes: list[StoryboardSceneProposal]
    total_duration_seconds: float
    model: str


class StoryboardAiApplyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["append", "replace"]
    scenes: list[StoryboardSceneProposal] = Field(min_length=1, max_length=100)


class SceneOut(BaseModel):
    id: str
    title: Optional[str] = None
    subtitle: Optional[str] = None
    duration_seconds: float
    image: dict[str, Any]
    start_seconds: float = 0.0


class SceneListOut(BaseModel):
    scenes: list[SceneOut]
    total_duration_seconds: float
    short_source_scene_id: str
    document_revision: str = ""


class SceneCreate(BaseModel):
    title: Optional[str] = Field(default=None, max_length=200)
    subtitle: Optional[str] = Field(default=None, max_length=5000)
    duration_seconds: float = Field(default=6.0, gt=0, le=3600, allow_inf_nan=False)
    seed: Optional[int] = None


class SceneUpdate(BaseModel):
    title: Optional[str] = Field(default=None, max_length=200)
    subtitle: Optional[str] = Field(default=None, max_length=5000)
    duration_seconds: Optional[float] = Field(default=None, gt=0, le=3600, allow_inf_nan=False)
    seed: Optional[int] = None
    image_path: Optional[str] = Field(default=None, max_length=1000)
    asset_id: Optional[str] = Field(default=None, max_length=64)


class SceneReorder(BaseModel):
    order: list[str]


class SceneImportRequest(BaseModel):
    mode: str = Field(default="append", pattern="^(append|replace)$")


class SceneImportPreview(BaseModel):
    mode: str
    scenes: list[SceneOut]
    total_duration_seconds: float


class ShortUpdate(BaseModel):
    source_scene_id: Optional[str] = Field(default=None, max_length=64)
    duration_seconds: Optional[float] = Field(default=None, gt=0, le=3600, allow_inf_nan=False)
