"""Database models for the Creative Studio foundation."""

import uuid
from datetime import datetime, timezone

from sqlalchemy import DateTime, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def new_id() -> str:
    return uuid.uuid4().hex


# --- T2 domain vocabularies -------------------------------------------------
# Canonical enumerated values for the columns/models below. Validation
# lives in schemas/services; the database stores plain strings, matching
# the existing status/phase convention (no CHECK constraints anywhere).

SOURCE_ORIGIN_TYPES = ("local_upload", "direct_media_url", "platform_provider")
RIGHTS_BASES = ("own_content", "licensed", "public_domain", "creative_commons", "other_permission")
AUTOMATION_OUTPUT_TYPES = ("shorts", "long_form", "compilation")
AUTOMATION_RUN_STATUSES = (
    "QUEUED",
    "RESOLVING",
    "INGESTING",
    "ANALYZING",
    "SELECTING",
    "RENDERING",
    "QUALITY_CHECK",
    "REVIEW",
    "COMPLETED",
    "FAILED",
    "CANCELLED",
)
AUTOMATION_SCHEMA_VERSION = 1


class Project(Base):
    __tablename__ = "projects"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="ACTIVE", nullable=False)
    document_json: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    jobs = relationship("Job", back_populates="project", cascade="all, delete-orphan")
    script = relationship("Script", back_populates="project", uselist=False, cascade="all, delete-orphan")
    assets = relationship("Asset", back_populates="project", cascade="all, delete-orphan")
    source_analyses = relationship(
        "SourceAnalysis", back_populates="project", cascade="all, delete-orphan"
    )
    automation_profiles = relationship(
        "AutomationProfile", back_populates="project", cascade="all, delete-orphan"
    )
    automation_runs = relationship(
        "AutomationRun", back_populates="project", cascade="all, delete-orphan"
    )


class Script(Base):
    __tablename__ = "scripts"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), unique=True, nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    content: Mapped[str] = mapped_column(Text, default="", nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="DRAFT", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    project = relationship("Project", back_populates="script")


class Asset(Base):
    """Metadata for an uploaded project asset.

    Files stay on disk; this table makes them discoverable and safe to manage.
    Added as a new table so existing databases upgrade via create_all().
    """

    __tablename__ = "assets"
    __table_args__ = (UniqueConstraint("project_id", "filename", name="uq_asset_project_filename"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    original_name: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    format: Mapped[str] = mapped_column(String(16), default="", nullable=False)
    width: Mapped[int] = mapped_column(default=0, nullable=False)
    height: Mapped[int] = mapped_column(default=0, nullable=False)
    size_bytes: Mapped[int] = mapped_column(default=0, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)

    project = relationship("Project", back_populates="assets")


class SourceAnalysis(Base):
    """One uploaded source video and its ingestion lifecycle (Stage 6.1).

    The full analysis document lives in ``analysis_json`` (mirroring
    ``Project.document_json``); media/checkpoint files live on disk under
    the project's ``sources/<id>/`` directory.
    """

    __tablename__ = "source_analyses"

    # Stage 6.1B: database-level dedup guarantee (project, content hash).
    # Existing databases get the same index via ensure_source_dedup_index().
    __table_args__ = (
        Index("uq_source_project_sha", "project_id", "sha256", unique=True),
        # T2-A provenance lookup (provider reference dedup is enforced by
        # the future ingestion stage; this index only accelerates draws).
        Index("ix_source_provider_ref", "project_id", "provider", "provider_id"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    status: Mapped[str] = mapped_column(String(20), default="QUEUED", nullable=False, index=True)
    phase: Mapped[str] = mapped_column(String(32), default="queued", nullable=False)
    filename: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    size_bytes: Mapped[int] = mapped_column(default=0, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), default="", nullable=False, index=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    cancel_requested: Mapped[bool] = mapped_column(default=False, nullable=False)
    analysis_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    # T2-A ingestion provenance (additive; pre-T2 rows read NULL and are
    # presented as local_upload — see routers/sources._summary). Kept
    # separate from status/phase: provenance never implies the media was
    # processed, and a public URL is never proof of reuse permission.
    origin_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    provider: Mapped[str | None] = mapped_column(String(64), nullable=True)
    provider_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    submitted_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    resolved_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    rights_basis: Mapped[str | None] = mapped_column(String(32), nullable=True)
    rights_confirmed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    provider_metadata_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    project = relationship("Project", back_populates="source_analyses")
    highlight_analysis = relationship(
        "HighlightAnalysis",
        back_populates="source_analysis",
        uselist=False,
        cascade="all, delete-orphan",
    )


class HighlightAnalysis(Base):
    """Highlight-detection lifecycle for one source analysis (Stage 6.2).

    One row per source analysis (unique FK); candidates are replaced
    atomically on each successful run.
    """

    __tablename__ = "highlight_analyses"

    __table_args__ = (
        UniqueConstraint("source_analysis_id", name="uq_highlight_per_source"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    source_analysis_id: Mapped[str] = mapped_column(
        ForeignKey("source_analyses.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    status: Mapped[str] = mapped_column(String(20), default="QUEUED", nullable=False, index=True)
    phase: Mapped[str] = mapped_column(String(32), default="queued", nullable=False)
    method: Mapped[str | None] = mapped_column(String(32), nullable=True)
    ai_refined_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ai_candidate_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    detector_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    cancel_requested: Mapped[bool] = mapped_column(default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    source_analysis = relationship("SourceAnalysis", back_populates="highlight_analysis")
    candidates = relationship(
        "HighlightCandidate",
        back_populates="highlight_analysis",
        cascade="all, delete-orphan",
        order_by="HighlightCandidate.rank",
    )


class HighlightCandidate(Base):
    """One ranked highlight candidate moment (Stage 6.2)."""

    __tablename__ = "highlight_candidates"

    __table_args__ = (
        UniqueConstraint("highlight_analysis_id", "rank", name="uq_highlight_candidate_rank"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    highlight_analysis_id: Mapped[str] = mapped_column(
        ForeignKey("highlight_analyses.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    rank: Mapped[int] = mapped_column(nullable=False)
    start_seconds: Mapped[float] = mapped_column(Float, nullable=False)
    end_seconds: Mapped[float] = mapped_column(Float, nullable=False)
    duration_seconds: Mapped[float] = mapped_column(Float, nullable=False)
    score: Mapped[float] = mapped_column(Float, nullable=False)
    component_scores_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    title: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    rationale: Mapped[str] = mapped_column(Text, default="", nullable=False)
    evidence_json: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    scene_refs_json: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    standalone: Mapped[bool] = mapped_column(default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    highlight_analysis = relationship("HighlightAnalysis", back_populates="candidates")


class ClipJob(Base):
    """One durable clip-generation job for a highlight candidate (Stage 6.3).

    Requested timestamps are snapshotted from the candidate at trigger time
    and are the rendering source of truth; output fields are populated only
    after independent FFprobe/decode verification.
    """

    __tablename__ = "clip_jobs"

    __table_args__ = (
        # At most one active (QUEUED/RUNNING) job per candidate.
        Index(
            "uq_clip_active_candidate",
            "candidate_id",
            unique=True,
            sqlite_where=text("status IN ('QUEUED', 'RUNNING')"),
        ),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    source_analysis_id: Mapped[str] = mapped_column(
        ForeignKey("source_analyses.id", ondelete="CASCADE"), nullable=False, index=True
    )
    highlight_analysis_id: Mapped[str] = mapped_column(
        ForeignKey("highlight_analyses.id", ondelete="CASCADE"), nullable=False, index=True
    )
    candidate_id: Mapped[str] = mapped_column(
        ForeignKey("highlight_candidates.id", ondelete="CASCADE"), nullable=False, index=True
    )
    profile: Mapped[str] = mapped_column(String(32), default="original", nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="QUEUED", nullable=False, index=True)
    phase: Mapped[str] = mapped_column(String(32), default="queued", nullable=False)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    cancel_requested: Mapped[bool] = mapped_column(default=False, nullable=False)
    candidate_title: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    requested_start: Mapped[float] = mapped_column(Float, nullable=False)
    requested_end: Mapped[float] = mapped_column(Float, nullable=False)
    requested_duration: Mapped[float] = mapped_column(Float, nullable=False)
    output_duration: Mapped[float | None] = mapped_column(Float, nullable=True)
    output_width: Mapped[int | None] = mapped_column(Integer, nullable=True)
    output_height: Mapped[int | None] = mapped_column(Integer, nullable=True)
    container: Mapped[str | None] = mapped_column(String(64), nullable=True)
    video_codec: Mapped[str | None] = mapped_column(String(64), nullable=True)
    audio_codec: Mapped[str | None] = mapped_column(String(64), nullable=True)
    size_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    qc_result = relationship(
        "ClipQcResult",
        back_populates="clip_job",
        uselist=False,
        cascade="all, delete-orphan",
    )

    review = relationship(
        "ClipReview",
        back_populates="clip_job",
        uselist=False,
        cascade="all, delete-orphan",
    )


class ClipQcResult(Base):
    """Durable advisory QC result for one completed clip job (Stage 6.4B).

    One row per clip job (unique FK). ``state`` is the QC execution
    lifecycle (QUEUED/RUNNING/COMPLETED/FAILED) and is deliberately
    independent of the clip job status: a QC failure never changes the
    clip lifecycle. ``status``/``findings_json``/``measured_json`` mirror
    the audited ``qc_service.analyze_clip()`` report verbatim.
    """

    __tablename__ = "clip_qc_results"

    __table_args__ = (
        UniqueConstraint("clip_job_id", name="uq_clip_qc_per_job"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    clip_job_id: Mapped[str] = mapped_column(
        ForeignKey("clip_jobs.id", ondelete="CASCADE"), nullable=False
    )
    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    state: Mapped[str] = mapped_column(String(20), default="QUEUED", nullable=False, index=True)
    status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    qc_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    findings_json: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    measured_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    clip_job = relationship("ClipJob", back_populates="qc_result")


class ClipReview(Base):
    """One durable editorial decision per clip job (Stage 6.4C).

    Deliberately separate from ``ClipQcResult``: a review never rewrites
    QC findings, execution state, or analysis status, and a rejection is an
    editorial outcome rather than a render failure. ``PENDING`` is the
    schema default; a clip with no row has not been reviewed yet.
    """

    __tablename__ = "clip_reviews"

    __table_args__ = (
        UniqueConstraint("clip_job_id", name="uq_clip_review_per_job"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    clip_job_id: Mapped[str] = mapped_column(
        ForeignKey("clip_jobs.id", ondelete="CASCADE"), nullable=False
    )
    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    decision: Mapped[str] = mapped_column(
        String(20), default="PENDING", nullable=False, index=True
    )
    rejection_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    clip_job = relationship("ClipJob", back_populates="review")


class Job(Base):
    __tablename__ = "jobs"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(20), default="QUEUED", nullable=False, index=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(200), unique=True, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    output_documentary: Mapped[str | None] = mapped_column(String(500), nullable=True)
    output_short: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    project = relationship("Project", back_populates="jobs")
    config = relationship("JobConfig", back_populates="job", uselist=False, cascade="all, delete-orphan")


class JobConfig(Base):
    __tablename__ = "job_configs"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    job_id: Mapped[str] = mapped_column(
        ForeignKey("jobs.id", ondelete="CASCADE"), unique=True, nullable=False, index=True
    )
    config_json: Mapped[str] = mapped_column(Text, nullable=False)

    job = relationship("Job", back_populates="config")


class AutomationProfile(Base):
    """Reusable saved automation settings for one project (T2-B).

    A profile is configuration only — storing one produces no content and
    starts no work (execution orchestration is a later stage). Output
    kinds, counts, durations and edit-profile references are validated
    in schemas/services before they reach these JSON columns.
    """

    __tablename__ = "automation_profiles"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    enabled: Mapped[bool] = mapped_column(default=True, nullable=False)
    outputs_json: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    output_counts_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    min_duration_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    max_duration_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    theme: Mapped[str] = mapped_column(Text, default="", nullable=False)
    audience: Mapped[str] = mapped_column(Text, default="", nullable=False)
    language: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    edit_profile_ids_json: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    schema_version: Mapped[int] = mapped_column(
        Integer, default=AUTOMATION_SCHEMA_VERSION, nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    project = relationship("Project", back_populates="automation_profiles")


class AutomationRun(Base):
    """One durable end-to-end automation attempt (T2-C, foundation only).

    The row records intent and lifecycle; no worker consumes it yet.
    ``config_snapshot_json`` freezes the requested configuration at
    creation so later profile edits never rewrite history. Lifecycle
    transitions are validated by ``services.automation_service``; the
    underlying source/highlight/clip lifecycles are unaffected.
    """

    __tablename__ = "automation_runs"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    profile_id: Mapped[str | None] = mapped_column(
        ForeignKey("automation_profiles.id", ondelete="CASCADE"), nullable=True, index=True
    )
    source_analysis_id: Mapped[str | None] = mapped_column(
        ForeignKey("source_analyses.id", ondelete="CASCADE"), nullable=True, index=True
    )
    status: Mapped[str] = mapped_column(String(20), default="QUEUED", nullable=False, index=True)
    phase: Mapped[str] = mapped_column(String(32), default="queued", nullable=False)
    config_snapshot_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    schema_version: Mapped[int] = mapped_column(
        Integer, default=AUTOMATION_SCHEMA_VERSION, nullable=False
    )
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    cancel_requested: Mapped[bool] = mapped_column(default=False, nullable=False)
    retry_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    project = relationship("Project", back_populates="automation_runs")
