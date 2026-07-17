"""
Job Orchestrator — background pipeline execution (design §7).

- Jobs run as in-process asyncio tasks; ALL durable state lives in PostgreSQL
  (`chunk_assets` state machine + `spec_hash`), so a crashed/cancelled job is
  resumed by simply calling /generate again (NFR-16, FR-5.5).
- Audio workers (N) produce into a bounded queue consumed by video workers (M):
  the pipelined producer/consumer generalization of sequential chunk-by-chunk.
  Emission into the queue is strictly ordered by chunk index, so a chunk's
  predecessor is always dequeued first — `use_history_frame` dependencies can
  never deadlock (design §7.2).
- spec_hash EXCLUDES the chunk's timestamp field: timestamps are rewritten by
  timeline reconciliation and must not invalidate finished segments.
"""
import asyncio
import hashlib
import json
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import select, update, delete

from app.config import settings
from app.database import AsyncSessionLocal
from app.models.video import VideoProject, ProjectStatus, ChunkAsset, ChunkState
from app.agents.graph import script_graph
from app.agents.audio_agent import generate_chunk_audio
from app.agents.video_agent import generate_chunk_segment
from app.services import storage
from app.services.assembler import assemble_project, AssemblyError
from app.services.tts import get_tts_provider
from app.utils.timefmt import seconds_to_timestamp, timestamp_to_seconds

logger = logging.getLogger(__name__)

_RENDERER_VERSION = "r1"  # bump to force regeneration of all visuals


class JobConflictError(RuntimeError):
    pass


def compute_spec_hash(chunk: dict, theme: str, voice: str) -> str:
    """Identity of a chunk's generated media. Timestamp excluded (see module doc)."""
    payload = {k: v for k, v in chunk.items() if k != "timestamp"}
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    extra = f"|{theme}|{voice}|{settings.video_width}x{settings.video_height}@{settings.video_fps}|{_RENDERER_VERSION}"
    return hashlib.sha256((raw + extra).encode()).hexdigest()


@dataclass
class _ChunkWork:
    index: int
    chunk_id: str
    chunk: dict
    spec_hash: str
    need_audio: bool = True
    audio_ms: int = 0


@dataclass
class _Job:
    kind: str                       # "script" | "generation"
    task: asyncio.Task | None = None
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    started_at: float = field(default_factory=time.monotonic)
    seg_times: list[float] = field(default_factory=list)


class _OrderedEmitter:
    """Serializes queue puts into strict sequence order (see module docstring)."""

    def __init__(self, queue: asyncio.Queue):
        self._queue = queue
        self._next = 0
        self._cond = asyncio.Condition()

    async def emit(self, seq: int, item) -> None:
        async with self._cond:
            while seq != self._next:
                await self._cond.wait()
            if item is not None:
                await self._queue.put(item)
            self._next += 1
            self._cond.notify_all()


class JobManager:
    def __init__(self):
        self._jobs: dict[str, _Job] = {}

    # ------------------------------------------------------------------ API

    def is_running(self, project_id) -> bool:
        job = self._jobs.get(str(project_id))
        return job is not None and job.task is not None and not job.task.done()

    def get_job(self, project_id) -> _Job | None:
        return self._jobs.get(str(project_id))

    def start_script_job(self, project_id, auto_generate: bool = False) -> None:
        self._start(project_id, "script", self._script_pipeline(project_id, auto_generate))

    def start_generation_job(self, project_id, replace_current: bool = False) -> None:
        self._start(
            project_id, "generation", self._generation_pipeline(project_id),
            replace_current=replace_current,
        )

    def _start(self, project_id, kind: str, coro, replace_current: bool = False) -> None:
        key = str(project_id)
        existing = self._jobs.get(key)
        if existing and existing.task and not existing.task.done():
            if not (replace_current and existing.task is asyncio.current_task()):
                coro.close()
                raise JobConflictError(f"A {existing.kind} job is already running for this project")
        job = _Job(kind=kind)
        job.task = asyncio.create_task(coro, name=f"{kind}:{key}")
        self._jobs[key] = job

    async def cancel(self, project_id) -> bool:
        job = self._jobs.get(str(project_id))
        if not job or not job.task or job.task.done():
            return False
        if job.kind == "script":
            job.task.cancel()
        else:
            job.cancel_event.set()
        return True

    async def shutdown(self) -> None:
        for job in self._jobs.values():
            if job.task and not job.task.done():
                job.cancel_event.set()
                job.task.cancel()

    def eta_seconds(self, project_id, remaining_segments: int) -> int | None:
        job = self._jobs.get(str(project_id))
        if not job or not job.seg_times or remaining_segments <= 0:
            return None
        recent = job.seg_times[-10:]
        avg = sum(recent) / len(recent)
        return int(remaining_segments * avg / max(settings.video_workers, 1))

    # ------------------------------------------------- Stage 1: script agent

    async def _script_pipeline(self, project_id, auto_generate: bool) -> None:
        try:
            async with AsyncSessionLocal() as db:
                project = (
                    await db.execute(select(VideoProject).where(VideoProject.id == project_id))
                ).scalar_one()
                project.status = ProjectStatus.PROCESSING
                await db.commit()
                initial_state = {
                    "title": project.title,
                    "raw_script": project.raw_script,
                    "refined_script": "",
                    "chunks": [],
                    "error": None,
                    "words_per_second": settings.chunk_words_per_second,
                    "video_theme": project.video_theme,
                }

            final_state = await script_graph.ainvoke(initial_state)
            chunks = final_state.get("chunks", [])
            refined = final_state.get("refined_script", "")

            total_seconds = 0
            if chunks:
                last_ts = chunks[-1].get("timestamp", "").split(" - ")[-1]
                total_seconds = timestamp_to_seconds(last_ts)

            await _set_project(
                project_id,
                refined_script=refined,
                chunks_json=chunks,
                status=ProjectStatus.CHUNKED,
                total_chunks=len(chunks),
                estimated_duration_seconds=total_seconds,
                error_message=None,
                failed_stage=None,
            )
            logger.info(f"[{project_id}] script pipeline complete: {len(chunks)} chunks")

            if auto_generate and chunks:
                self.start_generation_job(project_id, replace_current=True)

        except asyncio.CancelledError:
            logger.warning(f"[{project_id}] script job cancelled")
            await _set_project(
                project_id, status=ProjectStatus.FAILED,
                failed_stage="script", error_message="Cancelled by user",
            )
        except Exception as e:
            logger.error(f"[{project_id}] script pipeline failed: {e}", exc_info=True)
            await _set_project(
                project_id, status=ProjectStatus.FAILED,
                failed_stage="script", error_message=str(e)[:2000],
            )

    # -------------------------------------------- Stage 2–4: media pipeline

    async def _generation_pipeline(self, project_id) -> None:
        job = self._jobs[str(project_id)]
        try:
            await self._run_generation(project_id, job)
        except asyncio.CancelledError:
            logger.warning(f"[{project_id}] generation task cancelled (shutdown)")
        except Exception as e:
            logger.error(f"[{project_id}] generation pipeline failed: {e}", exc_info=True)
            await _set_project(
                project_id, status=ProjectStatus.FAILED,
                failed_stage="pipeline", error_message=str(e)[:2000],
            )

    async def _run_generation(self, project_id, job: _Job) -> None:
        async with AsyncSessionLocal() as db:
            project = (
                await db.execute(select(VideoProject).where(VideoProject.id == project_id))
            ).scalar_one()
            chunks: list[dict] = list(project.chunks_json or [])
            theme, voice = project.video_theme, project.voice
            est_duration_s = project.estimated_duration_seconds or 60
            project.status = ProjectStatus.GENERATING_MEDIA
            project.error_message = None
            project.failed_stage = None
            await db.commit()

        if not chunks:
            raise RuntimeError("Project has no chunks — run the script pipeline first")

        # NFR-20: fail fast if disk space is clearly insufficient
        required = int(est_duration_s * 1_500_000) + 500 * 1024 * 1024
        free = storage.free_space_bytes()
        if free < required:
            raise RuntimeError(
                f"Insufficient disk space: {free / 1e9:.1f} GB free, "
                f"~{required / 1e9:.1f} GB required for this lecture"
            )

        work, done_frames, failed = await self._plan_work(project_id, chunks, theme, voice)
        total = len(chunks)
        pending = [w for w in work if w is not None]
        logger.info(
            f"[{project_id}] generation start: {total} chunks total, "
            f"{total - len(pending)} reusable, {len(pending)} to generate"
        )

        # Dependency signals: events[index] fires when that chunk's video is terminal
        events: dict[int, asyncio.Event] = {}
        last_frames: dict[int, Path | None] = {}
        for idx in range(total):
            events[idx] = asyncio.Event()
        for idx, frame in done_frames.items():
            last_frames[idx] = frame
            events[idx].set()

        queue: asyncio.Queue = asyncio.Queue(maxsize=max(settings.queue_size, 1))
        emitter = _OrderedEmitter(queue)
        provider = get_tts_provider()
        seq_lock = asyncio.Lock()
        work_iter = iter(enumerate(pending))

        async def next_work():
            async with seq_lock:
                return next(work_iter, None)

        # ----- audio workers (producers) -----
        async def audio_worker():
            while True:
                nxt = await next_work()
                if nxt is None:
                    return
                seq, w = nxt
                if job.cancel_event.is_set():
                    events[w.index].set()
                    await emitter.emit(seq, None)
                    continue
                if not w.need_audio:
                    await emitter.emit(seq, w)
                    continue
                ok = False
                for attempt in range(1, settings.max_retries + 1):
                    try:
                        ms, _ = await generate_chunk_audio(
                            project_id, w.chunk_id, w.chunk.get("audio_script", ""), voice, provider
                        )
                        w.audio_ms = ms
                        await _update_asset(
                            project_id, w.chunk_id,
                            state=ChunkState.AUDIO_READY,
                            audio_path=storage.relative(storage.audio_path(project_id, w.chunk_id)),
                            audio_duration_ms=ms,
                            attempts=attempt,
                            error_message=None,
                        )
                        ok = True
                        break
                    except Exception as e:
                        logger.warning(f"[{w.chunk_id}] audio attempt {attempt} failed: {e}")
                        if attempt == settings.max_retries:
                            failed.append(w.chunk_id)
                            await _update_asset(
                                project_id, w.chunk_id,
                                state=ChunkState.FAILED,
                                attempts=attempt,
                                error_message=f"audio: {str(e)[:1000]}",
                            )
                        else:
                            await asyncio.sleep(2 * attempt)
                if ok:
                    await emitter.emit(seq, w)
                else:
                    events[w.index].set()
                    await emitter.emit(seq, None)

        # ----- video workers (consumers) -----
        async def video_worker():
            while True:
                w: _ChunkWork | None = await queue.get()
                if w is None:
                    return
                if job.cancel_event.is_set():
                    events[w.index].set()
                    continue

                history: Path | None = None
                params = w.chunk.get("generation_parameters") or {}
                if params.get("use_history_frame") and w.index > 0:
                    try:
                        await asyncio.wait_for(events[w.index - 1].wait(), timeout=300)
                        history = last_frames.get(w.index - 1)
                    except asyncio.TimeoutError:
                        logger.warning(f"[{w.chunk_id}] predecessor frame timeout — rendering without history")

                audio_wav = storage.audio_path(project_id, w.chunk_id)
                ok = False
                for attempt in range(1, settings.max_retries + 1):
                    started = time.monotonic()
                    try:
                        segment = await generate_chunk_segment(
                            project_id, w.chunk, audio_wav, w.audio_ms, theme, history
                        )
                        await _update_asset(
                            project_id, w.chunk_id,
                            state=ChunkState.SEGMENT_READY,
                            video_path=storage.relative(segment),
                            error_message=None,
                        )
                        job.seg_times.append(time.monotonic() - started)
                        ok = True
                        break
                    except Exception as e:
                        logger.warning(f"[{w.chunk_id}] video attempt {attempt} failed: {e}")
                        if attempt == settings.max_retries:
                            failed.append(w.chunk_id)
                            await _update_asset(
                                project_id, w.chunk_id,
                                state=ChunkState.FAILED,
                                error_message=f"video: {str(e)[:1000]}",
                            )
                        else:
                            await asyncio.sleep(2 * attempt)

                lf = storage.last_frame_path(project_id, w.chunk_id)
                last_frames[w.index] = lf if (ok and lf.exists()) else None
                events[w.index].set()

        producers = [asyncio.create_task(audio_worker()) for _ in range(max(settings.audio_workers, 1))]
        consumers = [asyncio.create_task(video_worker()) for _ in range(max(settings.video_workers, 1))]
        await asyncio.gather(*producers)
        for _ in consumers:
            await queue.put(None)
        await asyncio.gather(*consumers)

        # FR-3.5: real timeline from measured durations
        await _reconcile_timeline(project_id)

        if job.cancel_event.is_set():
            await _set_project(
                project_id, status=ProjectStatus.CHUNKED,
                error_message="Generation cancelled by user — completed chunks retained; call /generate to resume.",
            )
            logger.info(f"[{project_id}] generation cancelled; state preserved for resume")
            return

        if failed:
            ids = sorted(set(failed))
            await _set_project(
                project_id, status=ProjectStatus.FAILED, failed_stage="media",
                error_message=f"{len(ids)} chunk(s) failed after retries: {', '.join(ids[:20])}. "
                              f"Fix or PATCH them, then call /generate to retry only those chunks.",
            )
            return

        await _set_project(project_id, status=ProjectStatus.ASSEMBLING)
        try:
            final_rel, _vtt_rel, total_ms = await assemble_project(project_id)
        except AssemblyError as e:
            await _set_project(
                project_id, status=ProjectStatus.FAILED,
                failed_stage="assembly", error_message=str(e)[:2000],
            )
            return

        await _set_project(
            project_id, status=ProjectStatus.COMPLETED,
            final_video_path=final_rel, final_duration_ms=total_ms,
            error_message=None, failed_stage=None,
        )
        logger.info(f"[{project_id}] COMPLETED — {total_ms / 1000:.1f}s final video")

    # ---------------------------------------------------------- work planning

    async def _plan_work(
        self, project_id, chunks: list[dict], theme: str, voice: str
    ) -> tuple[list[_ChunkWork | None], dict[int, Path], list[str]]:
        """
        Upsert chunk_assets and decide, per chunk: skip (segment valid), audio+video,
        or video-only (valid audio survives). Returns (pending work, reusable last
        frames by index, pre-seeded failed list).
        """
        async with AsyncSessionLocal() as db:
            existing = {
                a.chunk_id: a
                for a in (
                    await db.execute(select(ChunkAsset).where(ChunkAsset.project_id == project_id))
                ).scalars()
            }
            current_ids = {c.get("chunk_id") for c in chunks}
            stale = [cid for cid in existing if cid not in current_ids]
            if stale:
                await db.execute(
                    delete(ChunkAsset).where(
                        ChunkAsset.project_id == project_id, ChunkAsset.chunk_id.in_(stale)
                    )
                )

            pending: list[_ChunkWork] = []
            done_frames: dict[int, Path] = {}

            for index, chunk in enumerate(chunks):
                chunk_id = chunk.get("chunk_id") or f"chunk_{index + 1:03d}"
                h = compute_spec_hash(chunk, theme, voice)
                asset = existing.get(chunk_id)
                segment = storage.segment_path(project_id, chunk_id)
                audio = storage.audio_path(project_id, chunk_id)

                if (
                    asset is not None
                    and asset.spec_hash == h
                    and asset.state == ChunkState.SEGMENT_READY
                    and segment.exists()
                ):
                    lf = storage.last_frame_path(project_id, chunk_id)
                    if lf.exists():
                        done_frames[index] = lf
                    else:
                        done_frames[index] = None  # terminal, but no frame available
                    continue

                audio_ok = (
                    asset is not None
                    and asset.spec_hash == h
                    and asset.audio_duration_ms > 0
                    and audio.exists()
                )
                w = _ChunkWork(
                    index=index, chunk_id=chunk_id, chunk=chunk, spec_hash=h,
                    need_audio=not audio_ok,
                    audio_ms=asset.audio_duration_ms if audio_ok else 0,
                )
                pending.append(w)

                state = ChunkState.AUDIO_READY if audio_ok else ChunkState.PENDING
                if asset is None:
                    db.add(ChunkAsset(
                        project_id=project_id, chunk_id=chunk_id, chunk_index=index,
                        state=state, spec_hash=h,
                        audio_path=storage.relative(audio) if audio_ok else None,
                        audio_duration_ms=w.audio_ms,
                    ))
                else:
                    asset.chunk_index = index
                    asset.state = state
                    asset.spec_hash = h
                    asset.audio_path = storage.relative(audio) if audio_ok else None
                    asset.audio_duration_ms = w.audio_ms
                    asset.video_path = None
                    asset.attempts = 0
                    asset.error_message = None

            await db.commit()
        return pending, done_frames, []


# ---------------------------------------------------------------------------
# DB helpers (fresh short-lived sessions — safe under concurrent workers)
# ---------------------------------------------------------------------------

async def _set_project(project_id, **fields) -> None:
    async with AsyncSessionLocal() as db:
        await db.execute(update(VideoProject).where(VideoProject.id == project_id).values(**fields))
        await db.commit()


async def _update_asset(project_id, chunk_id: str, **fields) -> None:
    async with AsyncSessionLocal() as db:
        await db.execute(
            update(ChunkAsset)
            .where(ChunkAsset.project_id == project_id, ChunkAsset.chunk_id == chunk_id)
            .values(**fields)
        )
        await db.commit()


async def _reconcile_timeline(project_id) -> None:
    """Rewrite chunk timestamps from MEASURED audio durations (single JSONB update)."""
    async with AsyncSessionLocal() as db:
        project = (
            await db.execute(select(VideoProject).where(VideoProject.id == project_id))
        ).scalar_one_or_none()
        if project is None or not project.chunks_json:
            return
        assets = {
            a.chunk_id: a
            for a in (
                await db.execute(select(ChunkAsset).where(ChunkAsset.project_id == project_id))
            ).scalars()
        }
        cursor = 0.0
        rewritten = []
        for chunk in project.chunks_json:
            asset = assets.get(chunk.get("chunk_id"))
            if asset and asset.audio_duration_ms > 0:
                dur = asset.audio_duration_ms / 1000.0
            else:  # fallback: keep the word-count estimate
                dur = max(len((chunk.get("audio_script") or "").split()) / settings.chunk_words_per_second, 1.0)
            ts = f"{seconds_to_timestamp(cursor)} - {seconds_to_timestamp(cursor + dur)}"
            rewritten.append({**chunk, "timestamp": ts})
            cursor += dur
        project.chunks_json = rewritten
        project.estimated_duration_seconds = int(cursor)
        await db.commit()


job_manager = JobManager()
