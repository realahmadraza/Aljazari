import uuid
from datetime import datetime
from typing import Any, Literal
from pydantic import BaseModel, Field
from app.models.video import ProjectStatus

VALID_THEMES = Literal["dark_mode_blue", "light_professional", "dark_tech", "colorful_educational"]


class ChatRequest(BaseModel):
    message: str


class ChatResponse(BaseModel):
    reply: str


class UploadAcceptedResponse(BaseModel):
    project_id: uuid.UUID
    title: str
    video_theme: str
    voice: str
    status: ProjectStatus
    detail: str


class GenerateAcceptedResponse(BaseModel):
    project_id: uuid.UUID
    status: ProjectStatus
    detail: str


class CancelResponse(BaseModel):
    project_id: uuid.UUID
    cancelled: bool
    detail: str


class ProgressResponse(BaseModel):
    project_id: uuid.UUID
    status: ProjectStatus
    stage: str
    chunks_total: int
    audio_done: int
    segments_done: int
    failed_chunks: int
    percent: float
    eta_seconds: int | None
    error_message: str | None


class ChunkPatchRequest(BaseModel):
    audio_script: str | None = None
    graphic_type: Literal["STATIC", "DYNAMIC"] | None = None
    generation_parameters: dict[str, Any] | None = None


class ProjectSummaryResponse(BaseModel):
    project_id: uuid.UUID
    title: str
    file_type: str
    video_theme: str
    status: ProjectStatus
    total_chunks: int
    estimated_duration_seconds: int
    error_message: str | None
    created_at: datetime

    model_config = {"from_attributes": True}


class ProjectDetailResponse(ProjectSummaryResponse):
    voice: str
    refined_script: str | None
    chunks: list[dict[str, Any]]
    final_duration_ms: int = 0
    failed_stage: str | None = None


class ProjectStatusResponse(BaseModel):
    project_id: uuid.UUID
    status: ProjectStatus
    total_chunks: int
    error_message: str | None


class VoiceInfo(BaseModel):
    short_name: str
    locale: str
    gender: str


class ChunkAssetResponse(BaseModel):
    chunk_id: str
    chunk_index: int
    state: str
    audio_duration_ms: int
    attempts: int
    error_message: str | None

    model_config = {"from_attributes": True}
