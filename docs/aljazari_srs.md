# Aljazari — Software Requirements Specification (SRS)

**Project:** Aljazari Video Lecture AI
**Version:** 1.0
**Date:** 2026-07-06
**Companion document:** `aljazari_system_design.md` (architecture and design rationale)

---

## 1. Introduction

### 1.1 Purpose
This SRS defines the functional and non-functional requirements for Aljazari, an agentic AI
system that converts a user-supplied lecture script into a complete narrated video lecture
(5 minutes to over 1 hour). It covers the full pipeline: script ingestion, refinement,
chunking, audio (TTS) generation, visual rendering, per-chunk segment muxing, and final
FFmpeg assembly.

### 1.2 Scope
**In scope:** REST API backend, LLM script-processing agents, TTS audio agent, visual
rendering agent (STATIC templates and DYNAMIC animations), FFmpeg assembly, PostgreSQL
persistence, local media storage, progress reporting, and download of the final MP4.

**Out of scope (this version):** user authentication/accounts, billing/quotas, frontend UI,
multi-language narration, talking-head avatars, stock-footage sourcing, horizontal scaling
infrastructure (designed for, not required).

### 1.3 Definitions

| Term | Meaning |
|---|---|
| **Chunk** | A 5–12 second unit of the lecture: one `audio_script` plus one visual specification |
| **STATIC chunk** | Visual is a rendered still frame from a named template (e.g., `flowchart`) held for the chunk's duration |
| **DYNAMIC chunk** | Visual is an animation rendered from a prompt + `animation_style` |
| **Segment** | A self-contained MP4 for one chunk: rendered visual muxed with its narration audio, normalized codec parameters |
| **Measured duration** | Actual audio length from ffprobe after TTS — the authoritative clock (LLM timestamps are estimates only) |
| **Theme** | One of `dark_mode_blue`, `light_professional`, `dark_tech`, `colorful_educational`; applied uniformly to every chunk |
| **spec_hash** | SHA-256 of a chunk's JSON spec + theme + voice; used for resume and selective regeneration |
| **Project** | One lecture job: one `video_projects` row, its chunks, media files, and final output |

### 1.4 References
- IEEE 830-1998 (SRS structure, adapted)
- `aljazari_system_design.md` — architecture, data flow, and design decisions
- Existing implementation: `app/` (FastAPI, LangGraph, SQLAlchemy)

---

## 2. Overall description

### 2.1 Product perspective
Backend service (FastAPI, Python 3.12) with PostgreSQL and filesystem media storage.
Consumed by any HTTP client (future web frontend, curl, Postman). External dependencies:
HuggingFace Inference API (LLM), a TTS provider (default: edge-tts), headless Chromium
(Playwright) for rendering, and FFmpeg/ffprobe binaries.

### 2.2 User classes
| User | Description |
|---|---|
| Creator | Uploads a script, selects theme/voice, monitors progress, downloads the lecture |
| Operator | Deploys/configures the service (`.env`), monitors logs and disk usage |

### 2.3 Operating environment
- Windows / Linux server, Python 3.12, PostgreSQL 14+, FFmpeg 6+ on PATH, Playwright Chromium installed.
- Internet access to HuggingFace and the TTS provider (unless a local TTS provider is configured).

### 2.4 Assumptions and dependencies
- Scripts are text-extractable (image-only PDFs are rejected — OCR is out of scope).
- Uploaded content is educational text authored or licensed by the user.
- One machine executes a project's pipeline at a time (multi-worker scale-out is a designed
  upgrade path, not an MVP requirement).

### 2.5 Requirement priorities (MoSCoW)
**M** = Must have (MVP) · **S** = Should have · **C** = Could have (future)

---

## 3. Functional requirements

### 3.1 Script ingestion (implemented)

| ID | Requirement | Priority |
|---|---|---|
| FR-1.1 | The system shall accept script uploads as PDF, DOCX, or TXT via `POST /api/v1/upload-script` with `title`, `theme`, and `voice` fields. | M |
| FR-1.2 | The system shall accept plain-text conversation via `POST /api/v1/chat` for script planning assistance (no pipeline execution). | M |
| FR-1.3 | The system shall reject files over 20 MB (HTTP 413), unsupported types (415), unextractable files (422), and scripts under 20 words (422). | M |
| FR-1.4 | The system shall reject image-only PDFs with a clear error message. | M |
| FR-1.5 | Upload shall return **202 Accepted** with a `project_id` immediately; all LLM processing shall run as a background job (replaces the current synchronous behavior). | M |
| FR-1.6 | An `auto_generate` flag on upload shall, when true, automatically continue into media generation after chunking succeeds. | S |

### 3.2 Script refinement and chunking (implemented)

| ID | Requirement | Priority |
|---|---|---|
| FR-2.1 | The system shall refine the raw script with an LLM (grammar, flow, filler removal) while preserving meaning; on refinement failure it shall fall back to the raw script and continue. | M |
| FR-2.2 | The system shall segment the script into chunks of 5–12 seconds of estimated speech (2.5 words/sec default, configurable), never splitting a sentence across chunks. | M |
| FR-2.3 | Each chunk shall conform to the chunk JSON schema: `chunk_id` (zero-padded, ordered), `timestamp`, `audio_script`, `graphic_type` ∈ {STATIC, DYNAMIC}, and `generation_parameters` appropriate to its type/template. | M |
| FR-2.4 | STATIC chunks shall use one of the 10 defined templates; DYNAMIC chunks shall include `prompt`, `animation_style`, and `use_history_frame`. | M |
| FR-2.5 | The selected theme shall be enforced on every chunk regardless of LLM output. | M |
| FR-2.6 | Scripts of any supported length (≥ 1 hour of speech) shall be processed via batching (≈ 5 minutes of speech per LLM call), with continuous timestamps and chunk numbering across batches. | M |
| FR-2.7 | On LLM/JSON failure for a batch, the system shall produce fallback chunks (one STATIC concept card per sentence) rather than failing the project. | M |
| FR-2.8 | The complete chunk list shall be stored in a single JSONB column (`chunks_json`) so it is written and read in one query. | M |

### 3.3 Audio generation (new)

| ID | Requirement | Priority |
|---|---|---|
| FR-3.1 | The system shall synthesize narration for each chunk's `audio_script` using a pluggable TTS provider interface; the default provider shall require no paid API key. | M |
| FR-3.2 | Each chunk's audio shall be normalized: 44.1 kHz mono WAV, loudness `-16 LUFS` (±1), true peak ≤ −1.5 dBTP, with a configurable trailing silence gap (default 250 ms). | M |
| FR-3.3 | The system shall measure each audio file's duration with ffprobe and persist it (`audio_duration_ms`) as the authoritative chunk duration. | M |
| FR-3.4 | Audio files shall be stored on the filesystem under `MEDIA_ROOT/projects/{project_id}/chunks/{chunk_id}/`; the database shall store only the path, duration, and state — never audio bytes. | M |
| FR-3.5 | After all audio is generated, the system shall recompute all chunk timestamps from measured durations and update `chunks_json`. | M |
| FR-3.6 | The user shall be able to select a narration voice at upload from the provider's voice list. | S |
| FR-3.7 | TTS text preprocessing (markdown stripping, abbreviation expansion) shall be applied before synthesis. | S |

### 3.4 Video generation (new)

| ID | Requirement | Priority |
|---|---|---|
| FR-4.1 | For each chunk, the system shall render a visual whose duration exactly matches the chunk's **measured audio duration**; audio playback speed shall never be altered to fit video. | M |
| FR-4.2 | STATIC chunks shall render their template + theme + content parameters to a 1920×1080 frame and hold it (optionally with a subtle zoom/pan) for the full chunk duration. | M |
| FR-4.3 | DYNAMIC chunks shall render an animation scaled to the target duration; if a fixed-length render mismatches, the system shall pad by freezing the last frame (short) or trim the tail / apply retiming bounded to ±10 % (long). | M |
| FR-4.4 | Each of the 10 STATIC templates shall have an implementation for all 4 themes. | M |
| FR-4.5 | When `use_history_frame` is true, the renderer shall receive the previous chunk's final frame for visual continuity, and each renderer shall export its own final frame. | S |
| FR-4.6 | Each chunk's visual shall be muxed with its audio into `segment.mp4` with normalized parameters: H.264 yuv420p, 1920×1080, 30 fps, AAC 128 kbps 44.1 kHz, `+faststart`. | M |
| FR-4.7 | Each segment shall be validated (streams present; duration within ±100 ms of audio duration) before being marked `SEGMENT_READY`. | M |
| FR-4.8 | Output resolution/fps shall be configurable per deployment (default 1080p30). | C |

### 3.5 Orchestration, state, and resumability (new)

| ID | Requirement | Priority |
|---|---|---|
| FR-5.1 | `POST /api/v1/projects/{id}/generate` shall start (or resume) the media pipeline for a chunked project and return 202; starting an already-running job shall return 409. | M |
| FR-5.2 | Audio and video generation shall run as a pipelined producer/consumer with configurable concurrency (defaults: 4 audio workers, 2 video workers, queue size 8); setting 1/1 shall reproduce strict sequential chunk-by-chunk behavior. | M |
| FR-5.3 | Per-chunk pipeline state (`pending → audio_ready → segment_ready`, or `failed`) shall be persisted in a `chunk_assets` row per chunk with atomic per-chunk updates. | M |
| FR-5.4 | A failed chunk shall be retried up to `max_retries` (default 3); a chunk that exhausts retries shall not abort the job — remaining chunks complete and the project ends `failed` with the failed chunk ids listed. | M |
| FR-5.5 | Re-invoking `/generate` shall regenerate **only** chunks that are failed or whose `spec_hash` no longer matches (resume after crash; selective regeneration after edits). | M |
| FR-5.6 | Chunks with `use_history_frame=true` shall wait for their predecessor's segment; all other chunks may be processed out of order. | S |
| FR-5.7 | `POST /api/v1/projects/{id}/cancel` shall cooperatively stop a running job, leaving completed per-chunk assets intact for later resume. | S |
| FR-5.8 | Project status shall progress through `pending → processing → chunked → generating_media → assembling → completed | failed`. | M |

### 3.6 Assembly and delivery (new)

| ID | Requirement | Priority |
|---|---|---|
| FR-6.1 | When every chunk is `SEGMENT_READY`, the system shall concatenate segments in `chunk_index` order using the FFmpeg concat demuxer with stream copy (no re-encode). | M |
| FR-6.2 | The final MP4's measured duration shall equal the sum of segment durations within ±0.5 s, and shall be persisted (`final_duration_ms`). | M |
| FR-6.3 | `GET /api/v1/projects/{id}/download` shall stream the final MP4 (404 until `completed`). | M |
| FR-6.4 | The system shall generate a WebVTT subtitle file from each chunk's `audio_script` and the measured timeline, downloadable alongside the video. | S |
| FR-6.5 | `GET /api/v1/projects/{id}/chunks/{chunk_id}/preview` shall stream a single chunk's segment for review. | S |
| FR-6.6 | `PATCH /api/v1/projects/{id}/chunks/{chunk_id}` shall allow editing a chunk's `audio_script` or `generation_parameters` before/after generation; only edited chunks regenerate, followed by re-assembly. | S |
| FR-6.7 | `DELETE /api/v1/projects/{id}` shall remove the project row, chunk assets, and the project's media directory. | S |

### 3.7 Monitoring and querying (partially implemented)

| ID | Requirement | Priority |
|---|---|---|
| FR-7.1 | `GET /projects/{id}/status` shall return a lightweight status (implemented). | M |
| FR-7.2 | `GET /projects/{id}/progress` shall return `{stage, chunks_total, audio_done, segments_done, percent, eta_seconds}`. | M |
| FR-7.3 | `GET /projects`, `GET /projects/{id}`, `GET /projects/{id}/chunks` shall behave as currently implemented. | M |
| FR-7.4 | All pipeline stages shall log structured progress (project_id, chunk_id, stage, duration) at INFO level. | M |

---

## 4. External interface requirements

### 4.1 API
REST/JSON over HTTP (OpenAPI docs at `/docs`). Long-running operations follow the async
pattern: `202 Accepted` → poll `/status` or `/progress` → fetch result. Error responses use
appropriate status codes: 404 (not found), 409 (conflict/already running), 413/415/422
(upload validation), 429 (upstream rate limit), 500 (internal), 503 (missing configuration).

### 4.2 Software interfaces
| Interface | Contract |
|---|---|
| LLM | HuggingFace Inference API chat completion; retry with backoff on 429/503; model configurable (`hf_model`) |
| TTS | `TTSProvider.synthesize(text, voice, out_path)` async interface; provider set in config |
| Renderer | `render(chunk_spec, target_duration_s, theme, history_frame) → media path`; per-`graphic_type` registry |
| FFmpeg | Invoked as subprocess with argument lists (no shell); ffprobe for measurement/validation |
| PostgreSQL | SQLAlchemy 2 async (asyncpg); schema per design doc §8 |

### 4.3 Configuration (`.env`)
`DATABASE_URL`, `HF_API_KEY`, `HF_MODEL`, `TTS_PROVIDER`, `TTS_VOICE_DEFAULT`, `MEDIA_ROOT`,
`AUDIO_WORKERS`, `VIDEO_WORKERS`, `QUEUE_SIZE`, `CHUNK_WORDS_PER_SECOND`, `MAX_RETRIES`,
`VIDEO_RESOLUTION`, `VIDEO_FPS`, `KEEP_INTERMEDIATES`, `INTER_CHUNK_GAP_MS`.
No secrets shall have hardcoded defaults in source.

---

## 5. Non-functional requirements

### 5.1 Performance
| ID | Requirement |
|---|---|
| NFR-1 | A 5-minute lecture (≈ 40 chunks) shall complete script→final-MP4 in ≤ 15 minutes on a 4-core machine with default settings. |
| NFR-2 | A 60-minute lecture (≈ 450 chunks) shall complete without manual intervention; target ≤ 4 hours on the same hardware. |
| NFR-3 | Final assembly (concat, stream copy) shall take ≤ 60 s for a 60-minute lecture. |
| NFR-4 | Status/progress endpoints shall respond in < 200 ms (single indexed query / count). |
| NFR-5 | Peak memory shall stay bounded regardless of lecture length (streaming pipeline; bounded queue; no full-lecture media held in memory). |

### 5.2 Reliability
| ID | Requirement |
|---|---|
| NFR-6 | A process crash at any point shall lose at most the chunks in flight; resume shall not repeat completed work (verified by spec_hash + file existence). |
| NFR-7 | Audio/visual sync error shall be ≤ 100 ms per chunk and shall not accumulate across the lecture (per-segment muxing guarantees this). |
| NFR-8 | Loudness shall be uniform across the lecture (−16 LUFS ±1 per chunk). |
| NFR-9 | A single failing chunk shall never corrupt or block the rest of the pipeline (isolation per FR-5.4). |

### 5.3 Security
| ID | Requirement |
|---|---|
| NFR-10 | Secrets only via environment/`.env`; never committed or defaulted in code. |
| NFR-11 | Uploaded content shall be treated as untrusted: parsed (never executed), size-capped, and HTML-escaped before template rendering. |
| NFR-12 | All subprocess invocations (ffmpeg, renderers) shall use argument arrays, never shell interpolation of user content. |
| NFR-13 | Download/preview paths shall be resolved from DB records only; client-supplied paths shall never touch the filesystem API. |
| NFR-14 | CORS shall be restricted to configured origins in production. |

### 5.4 Maintainability & portability
| ID | Requirement |
|---|---|
| NFR-15 | TTS providers and renderers shall be swappable via config without changes to orchestration code. |
| NFR-16 | The job runner shall be replaceable by an external queue (Redis/arq) without schema changes — all job state lives in PostgreSQL. |
| NFR-17 | The system shall run on Windows and Linux (paths via `pathlib`; ffmpeg/Playwright available on both). |
| NFR-18 | Media layout under `MEDIA_ROOT` shall be behind a storage adapter to allow S3/MinIO later. |

### 5.5 Storage
| ID | Requirement |
|---|---|
| NFR-19 | Binary media shall never be stored in PostgreSQL. |
| NFR-20 | Before generation, required disk space shall be estimated (duration × bitrate + headroom) and the job failed fast if insufficient. |
| NFR-21 | Intermediate files (wav, frames) shall be deletable after segment validation via `KEEP_INTERMEDIATES=false`. |

---

## 6. Acceptance criteria (system-level)

1. **Happy path:** upload a 5-minute TXT script → 202 → status reaches `completed` → downloaded
   MP4 plays end-to-end in VLC with continuous narration, visuals matching each chunk's spec,
   uniform loudness, and no frozen/black gaps.
2. **Sync:** for 10 sampled chunks of a completed lecture, visible visual boundaries occur
   within ±100 ms of the corresponding narration boundaries.
3. **Long form:** a ≥ 60-minute script completes; final duration equals the sum of measured
   chunk durations ±0.5 s.
4. **Crash resume:** kill the process at ~50 % of media generation; re-invoke `/generate`;
   job completes; logs confirm zero regenerated pre-existing segments.
5. **Selective edit:** PATCH one chunk's `audio_script`, re-generate → exactly one chunk
   regenerates, re-assembly succeeds, final video reflects the edit.
6. **Failure isolation:** force one chunk's TTS to fail permanently → project ends `failed`
   listing that chunk; all other segments exist; fixing and re-generating completes the project.
7. **Validation:** oversized (413), unsupported (415), empty/image-only (422) uploads are
   rejected with descriptive errors; missing `HF_API_KEY` yields 503 with guidance.

---

## 7. Future requirements (recorded, not committed)

- Background music bed with ducking under narration (`amix` + `sidechaincompress`).
- Multi-language narration and localized templates.
- AI-generated video providers for DYNAMIC chunks (fixed-duration fitting rules already specified).
- User accounts, quotas, and per-user project isolation (prerequisite for public deployment).
- Horizontal scaling: Redis-backed queue, multiple render workers, S3 media storage.
- WebSocket push progress (replacing polling).
