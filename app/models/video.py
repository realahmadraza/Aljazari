import uuid
from datetime import datetime
from sqlalchemy import (
    String, Text, Integer, DateTime, Enum as SAEnum, func, Index, ForeignKey,
)
from sqlalchemy.dialects.postgresql import UUID, JSONB
from sqlalchemy.orm import Mapped, mapped_column
import enum
from app.database import Base


class ProjectStatus(str, enum.Enum):
    PENDING = "pending"
    PROCESSING = "processing"            # script agent running
    CHUNKED = "chunked"                  # chunks ready, media not generated
    GENERATING_MEDIA = "generating_media"
    ASSEMBLING = "assembling"
    COMPLETED = "completed"
    FAILED = "failed"


class ChunkState(str, enum.Enum):
    PENDING = "pending"
    AUDIO_READY = "audio_ready"
    SEGMENT_READY = "segment_ready"
    FAILED = "failed"


class VideoProject(Base):
    """
    Single-row-per-project design.
    Chunk *definitions* are stored as a JSONB array in one column — no joins, one query.
    Mutable per-chunk pipeline state lives in chunk_assets (atomic per-chunk updates).
    """
    __tablename__ = "video_projects"
    __table_args__ = (
        Index("ix_video_projects_status", "status"),
        Index("ix_video_projects_created_at", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    file_type: Mapped[str] = mapped_column(String(20), nullable=False, server_default="pdf")
    video_theme: Mapped[str] = mapped_column(String(50), nullable=False, server_default="dark_mode_blue")
    voice: Mapped[str] = mapped_column(String(100), nullable=False, server_default="en-US-AriaNeural")
    raw_script: Mapped[str] = mapped_column(Text, nullable=False)
    refined_script: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Full chunks JSON array stored in one column — single query to read/write all chunks
    chunks_json: Mapped[list | None] = mapped_column(JSONB, nullable=True)

    status: Mapped[ProjectStatus] = mapped_column(
        SAEnum(
            ProjectStatus,
            values_callable=lambda x: [e.value for e in x],
            name="projectstatus",
        ),
        default=ProjectStatus.PENDING,
        nullable=False,
    )
    total_chunks: Mapped[int] = mapped_column(Integer, default=0)
    estimated_duration_seconds: Mapped[int] = mapped_column(Integer, default=0)
    final_video_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    final_duration_ms: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    failed_stage: Mapped[str | None] = mapped_column(String(30), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class ChunkAsset(Base):
    """
    Per-chunk media pipeline state. One row per chunk — atomic updates under
    concurrent workers, cheap GROUP BY state for progress, resume via spec_hash.
    Media bytes live on disk under MEDIA_ROOT; only relative paths are stored here.
    """
    __tablename__ = "chunk_assets"
    __table_args__ = (
        Index("ix_chunk_assets_project_state", "project_id", "state"),
        Index("ix_chunk_assets_project_index", "project_id", "chunk_index"),
    )

    project_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("video_projects.id", ondelete="CASCADE"),
        primary_key=True,
    )
    chunk_id: Mapped[str] = mapped_column(String(20), primary_key=True)
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False)

    state: Mapped[ChunkState] = mapped_column(
        SAEnum(
            ChunkState,
            values_callable=lambda x: [e.value for e in x],
            name="chunkstate",
        ),
        default=ChunkState.PENDING,
        nullable=False,
    )
    audio_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    audio_duration_ms: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    video_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    spec_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
