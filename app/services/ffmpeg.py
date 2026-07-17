"""
FFmpeg / ffprobe wrapper. All invocations use argument lists (never shell
strings) per NFR-12. Every segment is encoded with identical parameters so the
final assembly is a lossless stream-copy concat.
"""
import asyncio
import logging
from pathlib import Path
from app.config import settings

logger = logging.getLogger(__name__)


class FFmpegError(RuntimeError):
    pass


async def _run(args: list[str], timeout: float = 600) -> str:
    """Run a subprocess; returns stdout, raises FFmpegError with stderr tail on failure."""
    proc = await asyncio.create_subprocess_exec(
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        proc.kill()
        raise FFmpegError(f"{args[0]} timed out after {timeout}s")
    if proc.returncode != 0:
        tail = err.decode(errors="replace")[-2000:]
        raise FFmpegError(f"{args[0]} failed (rc={proc.returncode}): {tail}")
    return out.decode(errors="replace")


async def probe_duration_ms(path: Path) -> int:
    out = await _run([
        settings.ffprobe_bin, "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        str(path),
    ], timeout=60)
    return int(float(out.strip()) * 1000)


async def probe_codec_types(path: Path) -> set[str]:
    out = await _run([
        settings.ffprobe_bin, "-v", "error",
        "-show_entries", "stream=codec_type",
        "-of", "csv=p=0",
        str(path),
    ], timeout=60)
    return {line.strip() for line in out.splitlines() if line.strip()}


async def normalize_audio(src: Path, dst: Path, gap_ms: int) -> None:
    """Resample to 44.1 kHz mono WAV, normalize loudness to -16 LUFS, append trailing silence."""
    af = "loudnorm=I=-16:TP=-1.5:LRA=11"
    if gap_ms > 0:
        af += f",apad=pad_dur={gap_ms / 1000:.3f}"
    await _run([
        settings.ffmpeg_bin, "-y", "-i", str(src),
        "-af", af, "-ar", "44100", "-ac", "1", "-c:a", "pcm_s16le",
        str(dst),
    ])


async def make_silence(dst: Path, ms: int) -> None:
    """Generate a silent WAV (used for chunks with an empty audio_script)."""
    await _run([
        settings.ffmpeg_bin, "-y",
        "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono",
        "-t", f"{ms / 1000:.3f}", "-c:a", "pcm_s16le",
        str(dst),
    ])


def _scale_vf() -> str:
    w, h = settings.video_width, settings.video_height
    return (
        f"scale={w}:{h}:force_original_aspect_ratio=decrease,"
        f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=black,format=yuv420p"
    )


def _encode_args() -> list[str]:
    return [
        "-c:v", "libx264",
        "-preset", settings.video_preset,
        "-crf", str(settings.video_crf),
        "-r", str(settings.video_fps),
        "-c:a", "aac", "-b:a", "128k", "-ar", "44100", "-ac", "2",
        "-movflags", "+faststart",
    ]


async def mux_still(frame: Path, audio: Path, dst: Path, duration_s: float) -> None:
    """STATIC chunk: loop a still frame for exactly the audio duration."""
    vf = _scale_vf() + ",fade=t=in:st=0:d=0.25"
    await _run([
        settings.ffmpeg_bin, "-y",
        "-loop", "1", "-framerate", str(settings.video_fps), "-i", str(frame),
        "-i", str(audio),
        "-t", f"{duration_s:.3f}",
        "-vf", vf,
        *_encode_args(),
        str(dst),
    ], timeout=900)


async def encode_frames(frames_pattern: str, capture_fps: int, audio: Path, dst: Path, duration_s: float) -> None:
    """DYNAMIC chunk: encode captured animation frames + audio into a segment.
    Frame capture always produces slightly more video than needed; -t trims to exact fit."""
    await _run([
        settings.ffmpeg_bin, "-y",
        "-framerate", str(capture_fps), "-i", frames_pattern,
        "-i", str(audio),
        "-t", f"{duration_s:.3f}",
        "-vf", _scale_vf(),
        *_encode_args(),
        str(dst),
    ], timeout=900)


async def validate_segment(path: Path, expected_ms: int, tolerance_ms: int = 100) -> None:
    """FR-4.7: segment must contain both streams and match the audio duration ±100 ms."""
    if not path.exists() or path.stat().st_size == 0:
        raise FFmpegError(f"Segment missing or empty: {path}")
    types = await probe_codec_types(path)
    if not {"video", "audio"} <= types:
        raise FFmpegError(f"Segment {path.name} missing streams (found: {types})")
    dur = await probe_duration_ms(path)
    if abs(dur - expected_ms) > tolerance_ms:
        raise FFmpegError(
            f"Segment {path.name} duration drift: {dur} ms vs expected {expected_ms} ms"
        )


def build_concat_file(segments: list[Path], dst: Path) -> None:
    lines = []
    for p in segments:
        posix = p.resolve().as_posix().replace("'", r"'\''")
        lines.append(f"file '{posix}'")
    dst.write_text("\n".join(lines) + "\n", encoding="utf-8")


async def concat_segments(list_file: Path, dst: Path) -> None:
    """Final assembly: lossless stream copy — seconds even for hour-long lectures."""
    await _run([
        settings.ffmpeg_bin, "-y",
        "-f", "concat", "-safe", "0", "-i", str(list_file),
        "-c", "copy", "-movflags", "+faststart",
        str(dst),
    ], timeout=1800)


async def check_available() -> tuple[bool, str]:
    """Preflight helper: verify ffmpeg + ffprobe are runnable."""
    try:
        out = await _run([settings.ffmpeg_bin, "-version"], timeout=15)
        await _run([settings.ffprobe_bin, "-version"], timeout=15)
        return True, out.splitlines()[0] if out else "ok"
    except (FFmpegError, FileNotFoundError, OSError) as e:
        return False, str(e)
