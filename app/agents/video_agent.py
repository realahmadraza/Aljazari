"""
Video Agent — renders one chunk's visual to EXACTLY the measured audio duration
and muxes it with the narration into a self-contained, normalized segment.mp4.

STATIC : themed template → PNG → ffmpeg loops the frame for the audio duration.
DYNAMIC: CSS-animated scene → deterministic frame stepping at capture_fps →
         encoded and trimmed to the audio duration (a couple of spare frames are
         always captured, so -t trims to an exact fit — design §5.2).
"""
import logging
import math
import shutil
from pathlib import Path

from app.config import settings
from app.services import storage
from app.services import ffmpeg as ff
from app.services import renderer

logger = logging.getLogger(__name__)


class VideoGenerationError(RuntimeError):
    pass


async def generate_chunk_segment(
    project_id,
    chunk: dict,
    audio_wav: Path,
    audio_ms: int,
    theme: str,
    history_frame: Path | None,
) -> Path:
    """Render + mux one chunk. Returns the validated segment path."""
    chunk_id = chunk["chunk_id"]
    duration_s = audio_ms / 1000.0
    storage.ensure_chunk_dir(project_id, chunk_id)
    segment = storage.segment_path(project_id, chunk_id)
    last_frame = storage.last_frame_path(project_id, chunk_id)

    try:
        if chunk.get("graphic_type") == "DYNAMIC":
            html = renderer.render_dynamic_html(chunk, theme, duration_s, history_frame)
            frames = storage.frames_dir(project_id, chunk_id)
            shutil.rmtree(frames, ignore_errors=True)

            capture_fps = settings.dynamic_capture_fps
            n_frames = math.ceil(duration_s * capture_fps) + 2  # spare frames; -t trims
            await renderer.capture_animation_frames(html, frames, n_frames, capture_fps)

            await ff.encode_frames(
                str(frames / "%05d.png"), capture_fps, audio_wav, segment, duration_s
            )
            captured = sorted(frames.glob("*.png"))
            if captured:
                shutil.copyfile(captured[-1], last_frame)
            if not settings.keep_intermediates:
                shutil.rmtree(frames, ignore_errors=True)
        else:
            html = renderer.render_static_html(chunk, theme, duration_s)
            frame = storage.frame_path(project_id, chunk_id)
            await renderer.capture_still(html, frame)
            await ff.mux_still(frame, audio_wav, segment, duration_s)
            shutil.copyfile(frame, last_frame)
            if not settings.keep_intermediates:
                frame.unlink(missing_ok=True)
    except (renderer.RenderError, ff.FFmpegError) as e:
        raise VideoGenerationError(f"Render/mux failed for {chunk_id}: {e}") from e

    try:
        await ff.validate_segment(segment, audio_ms)
    except ff.FFmpegError as e:
        raise VideoGenerationError(f"Segment validation failed for {chunk_id}: {e}") from e

    logger.info(f"[{chunk_id}] segment ready ({audio_ms} ms, {chunk.get('graphic_type')})")
    return segment
