import logging
import re
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Form
from fastapi.responses import FileResponse
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func as sa_func

from app.database import get_db
from app.models.video import VideoProject, ProjectStatus, ChunkAsset, ChunkState
from app.schemas.video import (
    ChatRequest,
    ChatResponse,
    UploadAcceptedResponse,
    GenerateAcceptedResponse,
    CancelResponse,
    ProgressResponse,
    ChunkPatchRequest,
    ProjectSummaryResponse,
    ProjectDetailResponse,
    ProjectStatusResponse,
    VoiceInfo,
    ChunkAssetResponse,
)
from app.agents.graph import chat_graph
from app.services.orchestrator import job_manager, JobConflictError
from app.services import storage
from app.services.tts import list_voices
from app.utils.file_extractor import extract_text
from app.config import settings

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1", tags=["Aljazari Video Lecture AI"])

VALID_THEMES = {"dark_mode_blue", "light_professional", "dark_tech", "colorful_educational"}


def _check_api_key():
    if not settings.hf_api_key:
        raise HTTPException(
            status_code=503,
            detail="HuggingFace API key not configured. Set HF_API_KEY in .env file.",
        )


# ---------------------------------------------------------------------------
# POST /upload-script — 202 Accepted; script pipeline runs in the background
# ---------------------------------------------------------------------------

@router.post("/upload-script", response_model=UploadAcceptedResponse, status_code=202)
async def upload_script(
    title: str = Form(..., description="Title of the video lecture"),
    file: UploadFile = File(..., description="PDF, DOCX, or TXT script file"),
    theme: str = Form(default="dark_mode_blue", description="Visual theme: dark_mode_blue | light_professional | dark_tech | colorful_educational"),
    voice: str = Form(default="", description="TTS voice (see GET /voices). Empty = server default."),
    auto_generate: bool = Form(default=False, description="Continue into media generation automatically after chunking"),
    db: AsyncSession = Depends(get_db),
):
    """
    Upload a script file (PDF / DOCX / TXT). Returns 202 immediately with a
    project_id; poll GET /projects/{id}/status. The background agent will:
    extract → refine → classify/chunk → save chunks_json (one JSONB write).
    With auto_generate=true it continues straight into audio/video generation.
    """
    _check_api_key()

    raw_text, file_type = await extract_text(file)
    if len(raw_text.split()) < 20:
        raise HTTPException(status_code=422, detail="Script is too short. Please upload a full lecture script.")

    video_theme = theme if theme in VALID_THEMES else "dark_mode_blue"
    video_voice = voice.strip() or settings.tts_voice_default

    project = VideoProject(
        title=title,
        file_type=file_type,
        raw_script=raw_text,
        video_theme=video_theme,
        voice=video_voice,
        status=ProjectStatus.PENDING,
    )
    db.add(project)
    await db.commit()
    await db.refresh(project)

    job_manager.start_script_job(project.id, auto_generate=auto_generate)

    return UploadAcceptedResponse(
        project_id=project.id,
        title=title,
        video_theme=video_theme,
        voice=video_voice,
        status=ProjectStatus.PENDING,
        detail="Script accepted. Poll GET /api/v1/projects/{id}/status; then POST /generate (or use auto_generate).",
    )


# ---------------------------------------------------------------------------
# POST /projects/{id}/generate — start or resume the media pipeline
# ---------------------------------------------------------------------------

@router.post("/projects/{project_id}/generate", response_model=GenerateAcceptedResponse, status_code=202)
async def generate_media(project_id: UUID, db: AsyncSession = Depends(get_db)):
    """
    Start (or resume) audio + video generation and final assembly.
    Safe to call again after a failure, crash, or cancel: chunks whose media is
    already valid are skipped (spec_hash check); only missing/changed/failed
    chunks are regenerated, then the video is (re)assembled.
    """
    project = await _get_project_or_404(project_id, db)
    if job_manager.is_running(project_id):
        raise HTTPException(status_code=409, detail="A job is already running for this project.")
    if project.status in (ProjectStatus.PENDING, ProjectStatus.PROCESSING):
        raise HTTPException(status_code=409, detail="Script is still being processed. Wait for status 'chunked'.")
    if not project.chunks_json:
        raise HTTPException(status_code=409, detail="Project has no chunks to generate.")

    try:
        job_manager.start_generation_job(project_id)
    except JobConflictError as e:
        raise HTTPException(status_code=409, detail=str(e))

    return GenerateAcceptedResponse(
        project_id=project_id,
        status=ProjectStatus.GENERATING_MEDIA,
        detail="Media generation started. Poll GET /api/v1/projects/{id}/progress.",
    )


# ---------------------------------------------------------------------------
# GET /projects/{id}/progress — stage + per-chunk counts + ETA
# ---------------------------------------------------------------------------

@router.get("/projects/{project_id}/progress", response_model=ProgressResponse)
async def get_progress(project_id: UUID, db: AsyncSession = Depends(get_db)):
    project = await _get_project_or_404(project_id, db)
    total = project.total_chunks or 0

    counts = dict(
        (state, n)
        for state, n in (
            await db.execute(
                select(ChunkAsset.state, sa_func.count())
                .where(ChunkAsset.project_id == project_id)
                .group_by(ChunkAsset.state)
            )
        ).all()
    )
    segments_done = counts.get(ChunkState.SEGMENT_READY, 0)
    audio_done = counts.get(ChunkState.AUDIO_READY, 0) + segments_done
    failed = counts.get(ChunkState.FAILED, 0)

    if project.status == ProjectStatus.COMPLETED:
        percent = 100.0
    elif total:
        percent = round((0.30 * audio_done + 0.65 * segments_done) / total * 100, 1)
    else:
        percent = 0.0

    return ProgressResponse(
        project_id=project_id,
        status=project.status,
        stage=project.status.value,
        chunks_total=total,
        audio_done=audio_done,
        segments_done=segments_done,
        failed_chunks=failed,
        percent=percent,
        eta_seconds=job_manager.eta_seconds(project_id, total - segments_done),
        error_message=project.error_message,
    )


# ---------------------------------------------------------------------------
# Download / preview
# ---------------------------------------------------------------------------

@router.get("/projects/{project_id}/download")
async def download_final(project_id: UUID, db: AsyncSession = Depends(get_db)):
    """Download the final MP4 (available once status is 'completed')."""
    project = await _get_project_or_404(project_id, db)
    if project.status != ProjectStatus.COMPLETED or not project.final_video_path:
        raise HTTPException(status_code=404, detail=f"Final video not ready (status: {project.status.value}).")
    path = storage.resolve(project.final_video_path)
    if not path.exists():
        raise HTTPException(status_code=404, detail="Final video file missing on disk. Re-run /generate.")
    safe_title = re.sub(r"[^\w\- ]+", "", project.title).strip()[:80] or "lecture"
    return FileResponse(path, media_type="video/mp4", filename=f"{safe_title}.mp4")


@router.get("/projects/{project_id}/subtitles")
async def download_subtitles(project_id: UUID, db: AsyncSession = Depends(get_db)):
    """Download WebVTT subtitles generated from the measured audio timeline."""
    project = await _get_project_or_404(project_id, db)
    path = storage.subtitles_path(project_id)
    if not path.exists():
        raise HTTPException(status_code=404, detail="Subtitles not available yet.")
    safe_title = re.sub(r"[^\w\- ]+", "", project.title).strip()[:80] or "lecture"
    return FileResponse(path, media_type="text/vtt", filename=f"{safe_title}.vtt")


@router.get("/projects/{project_id}/chunks/{chunk_id}/preview")
async def preview_chunk(project_id: UUID, chunk_id: str, db: AsyncSession = Depends(get_db)):
    """Stream a single chunk's segment.mp4 for QA before/after full assembly."""
    await _get_project_or_404(project_id, db)
    if not re.fullmatch(r"chunk_\d{3,}", chunk_id):
        raise HTTPException(status_code=422, detail="Invalid chunk_id format.")
    path = storage.segment_path(project_id, chunk_id)
    if not path.exists():
        raise HTTPException(status_code=404, detail="Segment not generated yet.")
    return FileResponse(path, media_type="video/mp4", filename=f"{chunk_id}.mp4")


# ---------------------------------------------------------------------------
# Chunk editing / cancel / delete
# ---------------------------------------------------------------------------

@router.patch("/projects/{project_id}/chunks/{chunk_id}")
async def patch_chunk(
    project_id: UUID, chunk_id: str, body: ChunkPatchRequest, db: AsyncSession = Depends(get_db)
):
    """
    Edit one chunk's script or visual spec. Its spec_hash changes, so the next
    POST /generate regenerates ONLY this chunk and re-assembles (FR-6.6).
    """
    if job_manager.is_running(project_id):
        raise HTTPException(status_code=409, detail="Cannot edit chunks while a job is running.")
    project = await _get_project_or_404(project_id, db)
    chunks = list(project.chunks_json or [])
    idx = next((i for i, c in enumerate(chunks) if c.get("chunk_id") == chunk_id), None)
    if idx is None:
        raise HTTPException(status_code=404, detail=f"Chunk '{chunk_id}' not found.")

    updated = dict(chunks[idx])
    if body.audio_script is not None:
        updated["audio_script"] = body.audio_script
    if body.graphic_type is not None:
        updated["graphic_type"] = body.graphic_type
    if body.generation_parameters is not None:
        params = dict(body.generation_parameters)
        params["theme"] = project.video_theme  # theme stays enforced (FR-2.5)
        updated["generation_parameters"] = params
    chunks[idx] = updated

    project.chunks_json = chunks
    if project.status == ProjectStatus.COMPLETED:
        project.status = ProjectStatus.CHUNKED  # final video is now stale
    await db.commit()
    return {"project_id": str(project_id), "chunk_id": chunk_id, "chunk": updated,
            "detail": "Chunk updated. POST /generate to regenerate this chunk and re-assemble."}


@router.post("/projects/{project_id}/cancel", response_model=CancelResponse)
async def cancel_job(project_id: UUID, db: AsyncSession = Depends(get_db)):
    """Cooperatively stop the running job. Completed chunk media is kept for resume."""
    await _get_project_or_404(project_id, db)
    cancelled = await job_manager.cancel(project_id)
    return CancelResponse(
        project_id=project_id,
        cancelled=cancelled,
        detail="Cancellation requested; in-flight chunks will finish, then the job stops."
        if cancelled else "No running job for this project.",
    )


@router.delete("/projects/{project_id}", status_code=204)
async def delete_project(project_id: UUID, db: AsyncSession = Depends(get_db)):
    """Delete the project row, its chunk assets (cascade), and all media files."""
    if job_manager.is_running(project_id):
        raise HTTPException(status_code=409, detail="Cancel the running job before deleting.")
    project = await _get_project_or_404(project_id, db)
    await db.delete(project)
    await db.commit()
    storage.delete_project_media(project_id)


# ---------------------------------------------------------------------------
# POST /chat — plain text → conversational response
# ---------------------------------------------------------------------------

@router.post("/chat", response_model=ChatResponse)
async def chat(request: ChatRequest):
    """Conversational script-planning assistant (no pipeline execution)."""
    _check_api_key()
    state = {
        "title": "chat",
        "raw_script": request.message,
        "refined_script": "",
        "chunks": [],
        "error": None,
        "words_per_second": settings.chunk_words_per_second,
    }
    try:
        result = await chat_graph.ainvoke(state)
        return ChatResponse(reply=result["refined_script"])
    except Exception as e:
        err = str(e)
        is_rate_limit = any(p in err for p in [
            "429", "402", "Too Many Requests", "rate_limit", "quota",
            "RESOURCE_EXHAUSTED", "Payment Required", "depleted",
        ])
        raise HTTPException(status_code=429 if is_rate_limit else 500, detail=err)


# ---------------------------------------------------------------------------
# GET endpoints
# ---------------------------------------------------------------------------

@router.get("/voices", response_model=list[VoiceInfo])
async def get_voices(locale: str | None = None):
    """List available TTS voices, optionally filtered by locale prefix (e.g. 'en-US')."""
    try:
        return await list_voices(locale)
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Could not fetch voice list: {e}")


@router.get("/projects/{project_id}", response_model=ProjectDetailResponse)
async def get_project(project_id: UUID, db: AsyncSession = Depends(get_db)):
    """Retrieve full project including all chunks — single DB query."""
    project = await _get_project_or_404(project_id, db)
    return ProjectDetailResponse(
        project_id=project.id,
        title=project.title,
        file_type=project.file_type,
        video_theme=project.video_theme,
        voice=project.voice,
        status=project.status,
        total_chunks=project.total_chunks,
        estimated_duration_seconds=project.estimated_duration_seconds,
        refined_script=project.refined_script,
        chunks=project.chunks_json or [],
        final_duration_ms=project.final_duration_ms or 0,
        failed_stage=project.failed_stage,
        error_message=project.error_message,
        created_at=project.created_at,
    )


@router.get("/projects/{project_id}/chunks")
async def get_chunks(project_id: UUID, db: AsyncSession = Depends(get_db)):
    """Return only the chunks JSON array — one query, instant."""
    project = await _get_project_or_404(project_id, db)
    return project.chunks_json or []


@router.get("/projects/{project_id}/assets", response_model=list[ChunkAssetResponse])
async def get_chunk_assets(project_id: UUID, db: AsyncSession = Depends(get_db)):
    """Per-chunk pipeline state — useful for debugging failed chunks."""
    await _get_project_or_404(project_id, db)
    assets = (
        (
            await db.execute(
                select(ChunkAsset)
                .where(ChunkAsset.project_id == project_id)
                .order_by(ChunkAsset.chunk_index)
            )
        )
        .scalars()
        .all()
    )
    return [
        ChunkAssetResponse(
            chunk_id=a.chunk_id, chunk_index=a.chunk_index, state=a.state.value,
            audio_duration_ms=a.audio_duration_ms, attempts=a.attempts,
            error_message=a.error_message,
        )
        for a in assets
    ]


@router.get("/projects/{project_id}/status", response_model=ProjectStatusResponse)
async def get_status(project_id: UUID, db: AsyncSession = Depends(get_db)):
    """Lightweight status poll."""
    project = await _get_project_or_404(project_id, db)
    return ProjectStatusResponse(
        project_id=project.id,
        status=project.status,
        total_chunks=project.total_chunks,
        error_message=project.error_message,
    )


@router.get("/projects", response_model=list[ProjectSummaryResponse])
async def list_projects(limit: int = 20, offset: int = 0, db: AsyncSession = Depends(get_db)):
    """List all projects (no chunks loaded — summary only)."""
    result = await db.execute(
        select(VideoProject)
        .order_by(VideoProject.created_at.desc())
        .limit(limit)
        .offset(offset)
    )
    projects = result.scalars().all()
    return [
        ProjectSummaryResponse(
            project_id=p.id,
            title=p.title,
            file_type=p.file_type,
            video_theme=p.video_theme,
            status=p.status,
            total_chunks=p.total_chunks,
            estimated_duration_seconds=p.estimated_duration_seconds,
            error_message=p.error_message,
            created_at=p.created_at,
        )
        for p in projects
    ]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

async def _get_project_or_404(project_id: UUID, db: AsyncSession) -> VideoProject:
    result = await db.execute(select(VideoProject).where(VideoProject.id == project_id))
    project = result.scalar_one_or_none()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    return project
