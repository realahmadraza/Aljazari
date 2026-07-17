"""
Audio Agent — synthesizes and normalizes narration for one chunk.

Audio-first timing (design §5): this agent runs BEFORE the video agent and its
measured duration is the authoritative clock the visual is rendered to fit.
"""
import logging
import re
from pathlib import Path

from app.config import settings
from app.services import storage
from app.services import ffmpeg as ff
from app.services.tts import TTSProvider

logger = logging.getLogger(__name__)


class AudioGenerationError(RuntimeError):
    pass


# TTS engines mispronounce these routinely; expand before synthesis (FR-3.7)
_ABBREVIATIONS = [
    (re.compile(r"\be\.g\.", re.IGNORECASE), "for example"),
    (re.compile(r"\bi\.e\.", re.IGNORECASE), "that is"),
    (re.compile(r"\betc\.", re.IGNORECASE), "et cetera"),
    (re.compile(r"\bvs\.", re.IGNORECASE), "versus"),
    (re.compile(r"\bDr\."), "Doctor"),
    (re.compile(r"\bFig\.", re.IGNORECASE), "figure"),
]

_MD_PATTERNS = [
    re.compile(r"```[\s\S]*?```"),      # fenced code blocks
    re.compile(r"`([^`]*)`"),           # inline code (keep content)
    re.compile(r"^#{1,6}\s*", re.MULTILINE),   # headings
    re.compile(r"[*_]{1,3}"),           # emphasis markers
    re.compile(r"^\s*[-•]\s+", re.MULTILINE),  # bullets
]


def preprocess_tts_text(text: str) -> str:
    """Strip markdown artifacts and expand abbreviations so narration sounds natural."""
    out = text or ""
    out = _MD_PATTERNS[0].sub(" ", out)
    out = _MD_PATTERNS[1].sub(r"\1", out)
    for pat in _MD_PATTERNS[2:]:
        out = pat.sub(" " if pat.pattern.startswith("^") else "", out)
    for pat, repl in _ABBREVIATIONS:
        out = pat.sub(repl, out)
    return re.sub(r"\s+", " ", out).strip()


async def generate_chunk_audio(
    project_id, chunk_id: str, audio_script: str, voice: str, provider: TTSProvider
) -> tuple[int, Path]:
    """
    Synthesize → normalize (-16 LUFS, 44.1 kHz mono, trailing gap) → measure.
    Returns (audio_duration_ms, wav_path). Raises AudioGenerationError on failure.
    """
    storage.ensure_chunk_dir(project_id, chunk_id)
    wav = storage.audio_path(project_id, chunk_id)
    text = preprocess_tts_text(audio_script)

    if not text:
        # A visual-only chunk still needs a timed slot: 1.2 s of silence.
        logger.info(f"[{chunk_id}] empty audio_script — generating silence")
        await ff.make_silence(wav, 1200)
    else:
        raw = storage.raw_tts_path(project_id, chunk_id)
        try:
            await provider.synthesize(text, voice, raw)
        except Exception as e:
            raise AudioGenerationError(f"TTS failed ({provider.name}, voice={voice}): {e}") from e
        try:
            await ff.normalize_audio(raw, wav, settings.inter_chunk_gap_ms)
        except ff.FFmpegError as e:
            raise AudioGenerationError(f"Audio normalization failed: {e}") from e
        finally:
            if not settings.keep_intermediates:
                raw.unlink(missing_ok=True)

    try:
        duration_ms = await ff.probe_duration_ms(wav)
    except ff.FFmpegError as e:
        raise AudioGenerationError(f"Could not measure audio duration: {e}") from e

    if duration_ms < 100:
        raise AudioGenerationError(f"Audio suspiciously short ({duration_ms} ms)")

    logger.info(f"[{chunk_id}] audio ready: {duration_ms} ms")
    return duration_ms, wav
