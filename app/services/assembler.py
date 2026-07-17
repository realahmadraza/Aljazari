"""
Assembly Service — final step of the pipeline.

All segments share identical codec parameters, so assembly is a lossless
FFmpeg concat stream copy (seconds even for hour-long lectures). Subtitles are
generated from the MEASURED audio timeline, so they are always in sync (FR-6.4).
"""
import logging

from sqlalchemy import select

from app.database import AsyncSessionLocal
from app.models.video import VideoProject, ChunkAsset, ChunkState
from app.services import storage
from app.services import ffmpeg as ff
from app.utils.timefmt import ms_to_vtt_time

logger = logging.getLogger(__name__)


class AssemblyError(RuntimeError):
    pass


async def assemble_project(project_id) -> tuple[str, str, int]:
    """
    Concatenate all segments in chunk order and write subtitles.
    Returns (final_video_rel_path, subtitles_rel_path, total_duration_ms).
    """
    async with AsyncSessionLocal() as db:
        project = (
            await db.execute(select(VideoProject).where(VideoProject.id == project_id))
        ).scalar_one_or_none()
        if project is None:
            raise AssemblyError("Project not found")
        chunks = project.chunks_json or []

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

    if not assets:
        raise AssemblyError("No chunk assets to assemble")

    not_ready = [a.chunk_id for a in assets if a.state != ChunkState.SEGMENT_READY]
    if not_ready:
        raise AssemblyError(f"Chunks not ready for assembly: {not_ready[:10]}")
    if len(assets) != len(chunks):
        raise AssemblyError(
            f"Asset count ({len(assets)}) does not match chunk count ({len(chunks)})"
        )

    segments = []
    for a in assets:
        seg = storage.resolve(a.video_path)
        if not seg.exists():
            raise AssemblyError(f"Segment file missing on disk: {a.chunk_id}")
        segments.append(seg)

    storage.ensure_final_dir(project_id)
    concat_file = storage.concat_file_path(project_id)
    final_mp4 = storage.final_video_path(project_id)

    ff.build_concat_file(segments, concat_file)
    logger.info(f"Assembling {len(segments)} segments → {final_mp4.name}")
    await ff.concat_segments(concat_file, final_mp4)

    total_ms = await ff.probe_duration_ms(final_mp4)
    expected_ms = sum(a.audio_duration_ms for a in assets)
    if abs(total_ms - expected_ms) > 500:
        raise AssemblyError(
            f"Final duration {total_ms} ms deviates from expected {expected_ms} ms by > 500 ms"
        )

    vtt = storage.subtitles_path(project_id)
    _write_vtt(vtt, chunks, assets)

    logger.info(f"Assembly complete: {total_ms} ms, subtitles at {vtt.name}")
    return storage.relative(final_mp4), storage.relative(vtt), total_ms


def _write_vtt(path, chunks: list[dict], assets: list) -> None:
    """One cue per chunk, timed from measured audio durations."""
    text_by_id = {c.get("chunk_id"): (c.get("audio_script") or "").strip() for c in chunks}
    lines = ["WEBVTT", ""]
    cursor = 0
    for i, a in enumerate(assets, start=1):
        start, end = cursor, cursor + a.audio_duration_ms
        cue_text = " ".join(text_by_id.get(a.chunk_id, "").split())
        if cue_text:
            lines += [str(i), f"{ms_to_vtt_time(start)} --> {ms_to_vtt_time(end)}", cue_text, ""]
        cursor = end
    path.write_text("\n".join(lines), encoding="utf-8")
