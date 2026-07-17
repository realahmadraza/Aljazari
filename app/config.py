from pydantic_settings import BaseSettings
from functools import lru_cache


class Settings(BaseSettings):
    # Application
    app_name: str = "Aljazari Video Lecture AI"
    app_version: str = "2.0.0"
    debug: bool = False

    # PostgreSQL — set the real URL (with credentials) in .env; never commit secrets.
    database_url: str = "postgresql+asyncpg://postgres:postgres@localhost:5432/aljazari"
    database_pool_size: int = 10
    database_max_overflow: int = 20

    # HuggingFace Inference API
    hf_api_key: str = ""
    hf_model: str = "Qwen/Qwen2.5-7B-Instruct"

    # Agent settings
    max_retries: int = 3
    chunk_words_per_second: float = 2.5  # average speech rate

    # Media storage
    media_root: str = "./media"
    keep_intermediates: bool = True  # keep wav/frames after segment is validated

    # TTS (audio agent)
    tts_provider: str = "edge"                     # edge (free, no key) | future: openai, elevenlabs
    tts_voice_default: str = "en-US-AriaNeural"
    inter_chunk_gap_ms: int = 250                  # trailing silence appended to each chunk

    # Pipeline concurrency (1/1 reproduces strict sequential chunk-by-chunk)
    audio_workers: int = 4
    video_workers: int = 2
    queue_size: int = 8

    # Video output
    video_width: int = 1920
    video_height: int = 1080
    video_fps: int = 30
    video_crf: int = 20
    video_preset: str = "medium"
    dynamic_capture_fps: int = 15                  # frame-capture rate for DYNAMIC renders

    # External binaries (must be on PATH, or set absolute paths here)
    ffmpeg_bin: str = "ffmpeg"
    ffprobe_bin: str = "ffprobe"

    class Config:
        env_file = ".env"
        env_file_encoding = "utf-8"
        case_sensitive = False


@lru_cache()
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
