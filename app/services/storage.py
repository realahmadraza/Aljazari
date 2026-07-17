"""
Media storage adapter — all pipeline files live under MEDIA_ROOT on disk.
The database stores only *relative* paths (portable if MEDIA_ROOT moves).

Layout:
  MEDIA_ROOT/projects/{project_id}/
      chunks/{chunk_id}/{audio.wav, tts_raw.mp3, frame.png, last_frame.png, segment.mp4, frames/}
      concat.txt
      final/{project_id}.mp4, {project_id}.vtt
"""
import shutil
from pathlib import Path
from app.config import settings


def media_root() -> Path:
    root = Path(settings.media_root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


def resolve(rel_path: str) -> Path:
    """Turn a DB-stored relative path into an absolute path under MEDIA_ROOT."""
    return media_root() / rel_path


def relative(abs_path: Path) -> str:
    """Turn an absolute path into the relative form stored in the DB."""
    return abs_path.resolve().relative_to(media_root()).as_posix()


def project_dir(project_id) -> Path:
    return media_root() / "projects" / str(project_id)


def chunk_dir(project_id, chunk_id: str) -> Path:
    return project_dir(project_id) / "chunks" / chunk_id


def audio_path(project_id, chunk_id: str) -> Path:
    return chunk_dir(project_id, chunk_id) / "audio.wav"


def raw_tts_path(project_id, chunk_id: str) -> Path:
    return chunk_dir(project_id, chunk_id) / "tts_raw.mp3"


def frame_path(project_id, chunk_id: str) -> Path:
    return chunk_dir(project_id, chunk_id) / "frame.png"


def last_frame_path(project_id, chunk_id: str) -> Path:
    return chunk_dir(project_id, chunk_id) / "last_frame.png"


def frames_dir(project_id, chunk_id: str) -> Path:
    return chunk_dir(project_id, chunk_id) / "frames"


def segment_path(project_id, chunk_id: str) -> Path:
    return chunk_dir(project_id, chunk_id) / "segment.mp4"


def concat_file_path(project_id) -> Path:
    return project_dir(project_id) / "concat.txt"


def final_dir(project_id) -> Path:
    return project_dir(project_id) / "final"


def final_video_path(project_id) -> Path:
    return final_dir(project_id) / f"{project_id}.mp4"


def subtitles_path(project_id) -> Path:
    return final_dir(project_id) / f"{project_id}.vtt"


def ensure_chunk_dir(project_id, chunk_id: str) -> Path:
    d = chunk_dir(project_id, chunk_id)
    d.mkdir(parents=True, exist_ok=True)
    return d


def ensure_final_dir(project_id) -> Path:
    d = final_dir(project_id)
    d.mkdir(parents=True, exist_ok=True)
    return d


def delete_project_media(project_id) -> None:
    shutil.rmtree(project_dir(project_id), ignore_errors=True)


def free_space_bytes() -> int:
    return shutil.disk_usage(media_root()).free
