# Aljazari — System Design Document

**Project:** Aljazari Video Lecture AI
**Version:** 1.0
**Date:** 2026-07-06
**Status:** Phase 1 (script processing) implemented · Phases 2–4 (audio, video, assembly) designed

---

## 1. Overview

Aljazari is an agentic AI system that converts a lecture script (PDF / DOCX / TXT / raw text)
into a complete narrated video lecture of 5 minutes to 1+ hour. The system:

1. Extracts and refines the script (LLM).
2. Segments it into timed **chunks**, each with an `audio_script` and a visual specification
   (`STATIC` template or `DYNAMIC` animation prompt).
3. Generates narration audio per chunk (TTS).
4. Renders a visual per chunk, **fitted exactly to the measured audio duration**.
5. Muxes each chunk into a self-contained video segment (video + audio).
6. Concatenates all segments with FFmpeg into the final MP4 the user downloads.

### 1.1 Design goals

| Goal | Approach |
|---|---|
| Support 5 min – 1 hr+ lectures | Batched LLM chunking (implemented), streaming pipeline, resumable per-chunk generation |
| Perfect audio/video sync | **Audio-first timing**: measured audio duration drives visual duration (see §5) |
| Crash resilience | Per-chunk asset state machine; resume from the last completed chunk |
| Cheap final assembly | Every segment is pre-muxed with identical codec parameters → final concat is a stream copy (no re-encode) |
| Provider independence | TTS and renderers behind interfaces; swap edge-tts ↔ ElevenLabs, HTML renderer ↔ Manim without touching the orchestrator |

---

## 2. Current implemented state (Phase 1)

| Component | File | Status |
|---|---|---|
| FastAPI app, health, CORS | `app/main.py` | ✅ |
| Config (Pydantic settings, `.env`) | `app/config.py` | ✅ |
| Async PostgreSQL (SQLAlchemy 2 + asyncpg) | `app/database.py` | ✅ |
| `video_projects` table (single row per project, chunks in one JSONB column) | `app/models/video.py` | ✅ |
| File extraction (pypdf, python-docx, txt) | `app/utils/file_extractor.py` | ✅ |
| LangGraph pipeline: `refine_script → classify_and_chunk` | `app/agents/graph.py`, `app/agents/nodes.py` | ✅ |
| LLM: HuggingFace Inference API (Qwen2.5-7B-Instruct), retry, batching, JSON recovery, theme enforcement | `app/agents/nodes.py` | ✅ |
| REST API: upload-script, chat, projects CRUD/status | `app/api/routes.py` | ✅ |

**Known Phase-1 issue to fix in Phase 2:** `POST /upload-script` runs the whole LLM pipeline
inside the HTTP request. For a 60-minute script (~12 batched LLM calls with retries) the request
can exceed client/proxy timeouts. → Move to the background-job pattern in §7 and return
`202 Accepted` immediately; the existing `GET /projects/{id}/status` endpoint already supports polling.

---

## 3. High-level architecture

```
                ┌────────────────────────────────────────────────────────────────┐
                │                        FastAPI (app/api)                       │
  Client ─────► │  POST /upload-script      POST /projects/{id}/generate        │
  (upload,      │  GET  /projects/{id}/progress   GET /projects/{id}/download   │
   poll,        └───────────────┬────────────────────────────────────────────────┘
   download)                    │ enqueue job (202 Accepted)
                                ▼
                ┌────────────────────────────────────────────────────────────────┐
                │                     Job Orchestrator                           │
                │   (asyncio task queue — upgrade path: Redis + arq/Celery)      │
                └───────┬───────────────────┬──────────────────┬─────────────────┘
                        │                   │                  │
              ┌─────────▼────────┐ ┌────────▼─────────┐ ┌──────▼──────────┐
              │ SCRIPT AGENT     │ │ AUDIO AGENT      │ │ VIDEO AGENT     │
              │ (implemented)    │ │ TTS per chunk    │ │ render visual   │
              │ refine → chunk   │ │ measure duration │ │ to audio length │
              │ → chunks_json    │ │ normalize -16LUFS│ │ mux → segment   │
              └─────────┬────────┘ └────────┬─────────┘ └──────┬──────────┘
                        │                   │  bounded queue   │
                        │                   └──────►───────────┘
                        │                          (pipelined, §7.2)
                        ▼                                      │
              ┌──────────────────┐                    ┌────────▼──────────┐
              │   PostgreSQL     │                    │ ASSEMBLY SERVICE  │
              │ project row +    │                    │ ffmpeg concat     │
              │ chunks_json +    │                    │ (-c copy)         │
              │ chunk_assets     │                    │ → final MP4       │
              └──────────────────┘                    └────────┬──────────┘
                        ▲                                      │
                        │         ┌──────────────────┐         │
                        └─────────│  MEDIA STORAGE   │◄────────┘
                                  │  (filesystem /   │
                                  │   S3-compatible) │
                                  └──────────────────┘
```

**Agents are pipeline stages, not free-form LLM agents.** Only the Script Agent calls an LLM.
The Audio and Video agents are deterministic workers driven by the chunk specifications the
Script Agent produced — this keeps generation reproducible, cheap, and debuggable.

---

## 4. End-to-end data flow

```
1. POST /upload-script (file, title, theme, voice)
   └─ extract text → create project row (PENDING) → 202 Accepted {project_id}
2. Background: SCRIPT AGENT
   └─ refine → classify_and_chunk → UPDATE video_projects SET chunks_json=… , status='chunked'
3. POST /projects/{id}/generate  (or auto_generate=true on upload)
   └─ 202 Accepted → orchestrator starts media pipeline
4. Background: AUDIO AGENT (concurrency N)
   └─ for each chunk: TTS(audio_script) → wav → ffprobe duration
      → save audio file → upsert chunk_assets(audio_path, audio_duration_ms, state='audio_ready')
      → push chunk onto bounded queue
5. TIMELINE RECONCILER (after each audio, incrementally)
   └─ real start/end times = cumulative measured durations (+ inter-chunk gap)
      → rewrite chunk timestamps in chunks_json once, when all audio is done
6. Background: VIDEO AGENT (concurrency M, consumes queue)
   └─ STATIC: render template → PNG → ffmpeg loop image + audio → segment.mp4
      DYNAMIC: render animation to target duration → mux with audio → segment.mp4
      → upsert chunk_assets(video_path, state='segment_ready')
7. ASSEMBLY (when every chunk is segment_ready)
   └─ write concat list in chunk order → ffmpeg -f concat -c copy → final.mp4
      → UPDATE project status='completed', final_video_path
8. GET /projects/{id}/download → streams final.mp4
```

---

## 5. The timing problem — audio-first design (key decision)

**Question:** if a chunk's audio is 8 s, how do we make the video exactly 8 s? Speed up the
video? Make the renderer "understand" the audio?

**Decision: audio is the master clock. Video is always generated *to fit* measured audio.
Neither audio nor video is ever speed-adjusted to match the other.**

Rationale:
- The `timestamp` values produced by the LLM chunker are **estimates** (2.5 words/sec). Real TTS
  duration varies by voice, punctuation, and numbers — a 60-min script can drift by minutes.
- Changing audio speed is immediately audible and unacceptable for lectures.
- Changing video speed distorts animation pacing and is unnecessary, because we control
  rendering: we know the exact audio duration *before* we render the visual.

### 5.1 Ordering rule

For every chunk: **TTS first → measure with ffprobe → render visual with
`target_duration = audio_duration + tail_padding`** (tail padding default 0.3 s of visual hold +
0.25 s of appended silence between chunks so narration doesn't slam from topic to topic).

### 5.2 Fitting strategy per graphic type

| Case | Strategy |
|---|---|
| STATIC | Trivial exact fit: `ffmpeg -loop 1 -i frame.png -i audio.wav -t {duration}`. Optional subtle Ken-Burns zoom/pan (`zoompan`) parameterized by duration so long holds don't feel frozen. |
| DYNAMIC, duration-parametric renderer (HTML/CSS timeline, Manim) | Pass `target_duration` into the scene; the animation timeline scales to it natively. Exact fit. |
| DYNAMIC render came out **short** (e.g., AI-generated clip of fixed length) | Freeze/extend last frame with `tpad=stop_mode=clone:stop_duration=Δ`. Invisible for ≤ ~2 s gaps. |
| DYNAMIC render came out **long** | Trim tail: `-t {duration}`. If overshoot > 20 %, use mild `setpts` retiming (bounded to ±10 %) plus trim — never let retiming be perceptible. |

### 5.3 Timeline reconciliation

After all audio exists, the real timeline is recomputed:

```
start(chunk_i) = Σ_{j<i} (audio_duration(j) + gap)
```

and `chunks_json` timestamps are rewritten once. The LLM estimates are kept only as
`estimated_timestamp` for debugging. Subtitles/chapters (§12) are generated from the *measured*
timeline, so they are always in sync.

---

## 6. Storage design — what goes in the DB? (key decision)

**Question:** should generated audio, and video-with-audio per chunk, be saved in the DB?

**Decision: binary media never goes into PostgreSQL. Media lives on disk (or S3-compatible
object storage); the DB stores paths, durations, checksums, and per-chunk state.**

Rationale:
- A 60-min 1080p lecture is ~450 chunks ≈ 0.5–1.5 GB of segments plus audio. BLOBs of that size
  bloat Postgres, slow backups/replication, and buy nothing — you can't `ffmpeg` a bytea column;
  you'd copy it back to disk anyway.
- Files on disk make every stage inspectable (play any chunk's wav/mp4 directly) and make
  resume-after-crash trivial (file exists + checksum matches ⇒ skip).

**But yes — the per-chunk *muxed segment* (video already combined with its audio) is persisted**,
exactly as you proposed. That is what makes final assembly a pure `concat -c copy` (seconds, not
minutes) and lets a crashed job resume without regenerating anything.

### 6.1 Media layout

```
MEDIA_ROOT/
└── projects/{project_id}/
    ├── chunks/
    │   └── {chunk_id}/
    │       ├── audio.wav        # normalized narration
    │       ├── frame.png        # STATIC master frame (if applicable)
    │       ├── last_frame.png   # exported for the next chunk's use_history_frame
    │       └── segment.mp4      # video+audio, final codec params  ← unit of assembly
    ├── concat.txt               # ffmpeg concat manifest (generated at assembly)
    └── final/
        ├── {project_id}.mp4     # deliverable
        └── {project_id}.vtt     # subtitles (from measured timeline)
```

`MEDIA_ROOT` is a config setting (`settings.media_root`). Local filesystem for MVP; the path
abstraction means switching to S3/MinIO later only changes the storage adapter, not the pipeline.

### 6.2 Retention

- `audio.wav`, `frame.png` — deletable after `segment.mp4` passes validation (config flag
  `keep_intermediates`, default keep, for per-chunk regeneration).
- `segment.mp4` — keep until project deleted (enables cheap single-chunk re-edit + re-concat).
- `final/` — keep until user deletes project or TTL cleanup job removes expired projects.

---

## 7. Orchestration & concurrency

### 7.1 Job model

`POST /upload-script` and `POST /projects/{id}/generate` both return **202 immediately** and run
work in a background job. MVP implementation: an in-process `asyncio` job registry
(`asyncio.create_task` + semaphore-bounded workers). Upgrade path (no design change): move the
same stage functions behind a Redis queue (arq or Celery) with separate worker processes — the
per-chunk state machine in the DB already makes jobs restartable across processes.

### 7.2 Pipelined producer/consumer (generalization of your design)

Your proposal — audio agent produces chunk *n+1* while the video agent renders chunk *n* — is a
producer/consumer pipeline with concurrency 1/1. The design generalizes it with a **bounded
asyncio queue**:

```
AUDIO WORKERS (N=4, I/O-bound TTS)  ──►  Queue(maxsize=8)  ──►  VIDEO WORKERS (M=2, CPU-bound)
```

- Audio (network I/O) is much faster than video rendering (CPU/GPU), so N > M keeps the queue
  full; `maxsize` provides backpressure so audio doesn't run unbounded ahead (memory + wasted
  work if the job is cancelled).
- **Chunk order does not matter during generation** — only at assembly. Each segment is
  self-contained, so video workers may finish out of order; the assembler sorts by `chunk_index`.
  This is why parallel video workers are safe and where the big wall-clock win over strict
  one-by-one generation comes from.
- Exception: a DYNAMIC chunk with `use_history_frame=true` depends on the previous chunk's
  `last_frame.png`. The scheduler holds such a chunk until its predecessor's segment is done
  (dependency edge), while independent chunks proceed in parallel.
- Set N=1, M=1 in config to get exactly your original sequential behavior for debugging.

### 7.3 Per-chunk state machine (`chunk_assets`)

```
PENDING ─► AUDIO_READY ─► SEGMENT_READY
   │             │              │
   └──────► FAILED(stage, error, attempts) ──► retried up to max_retries
```

Resume logic on job (re)start: for each chunk, if `segment.mp4` exists and its recorded
`spec_hash` (SHA-256 of the chunk's JSON spec + theme + voice) matches the current spec ⇒ skip.
Editing a chunk changes its hash ⇒ only that chunk regenerates, then re-concat (~seconds).

### 7.4 Project status (extends the existing enum)

```
pending → processing → chunked → generating_media → assembling → completed
                                        │
                                        └→ failed (error_message, failed_stage)
```

Progress endpoint reports: stage, chunks_total, audio_done, segments_done, ETA
(rolling average seconds/segment × remaining).

---

## 8. Database schema

### 8.1 `video_projects` (existing — additive changes only)

New columns:

| Column | Type | Purpose |
|---|---|---|
| `voice` | varchar(100) | TTS voice id chosen at upload |
| `final_video_path` | text, null | set at assembly completion |
| `final_duration_ms` | integer | measured, not estimated |
| `failed_stage` | varchar(30), null | which stage failed |

`chunks_json` (JSONB) remains the single source of truth for **chunk definitions** — your
"load all chunks in one query" property is preserved: the audio agent starts with exactly one
`SELECT chunks_json FROM video_projects WHERE id=…`.

### 8.2 `chunk_assets` (new) — mutable pipeline state

| Column | Type | Notes |
|---|---|---|
| `project_id` | UUID FK | composite PK with `chunk_id` |
| `chunk_id` | varchar(20) | `chunk_001` … |
| `chunk_index` | integer | assembly order |
| `state` | enum | pending / audio_ready / segment_ready / failed |
| `audio_path` | text | |
| `audio_duration_ms` | integer | measured by ffprobe — drives everything in §5 |
| `video_path` | text | segment.mp4 |
| `spec_hash` | char(64) | resume/regenerate detection |
| `attempts` | integer | retry counter |
| `error_message` | text, null | |
| `updated_at` | timestamptz | |

**Why a separate table instead of putting asset state inside `chunks_json`:** generation state
mutates constantly (450 chunks × ≥2 updates each). A JSONB update rewrites the *entire* array —
that is a full-row rewrite per status change, and with N+M concurrent workers doing
read-modify-write on one JSONB blob you get lost updates unless you serialize everything.
Row-per-chunk gives atomic per-chunk `UPDATE`s, safe concurrency, and cheap
`SELECT count(*) … GROUP BY state` for progress — while the immutable chunk *definitions* stay
in JSONB exactly as you designed. Best of both.

---

## 9. Component specifications

### 9.1 Audio Agent (`app/agents/audio_agent.py` — new)

- **Provider interface:** `class TTSProvider: async def synthesize(text, voice, out_path) -> None`
- **Default provider: `edge-tts`** — free, async, no API key, 300+ neural voices; good enough
  quality for MVP and it removes a billing dependency. Pluggable alternatives behind the same
  interface: OpenAI TTS, ElevenLabs (best quality), Kokoro/Piper (fully local/offline).
- Post-processing per chunk (single ffmpeg pass):
  - resample to 44.1 kHz mono PCM WAV,
  - loudness normalization `loudnorm=I=-16:TP=-1.5:LRA=11` (uniform volume across chunks —
    otherwise chunk boundaries are audible in the final video),
  - append `gap` (default 250 ms) trailing silence.
- Measure duration: `ffprobe -show_entries format=duration`. Store `audio_duration_ms`.
- Text preprocessing before TTS: strip markdown artifacts, expand common abbreviations,
  spell out things TTS engines mispronounce (configurable rules).

### 9.2 Video Agent (`app/agents/video_agent.py` — new)

**Renderer interface:** `async def render(chunk_spec, target_duration_s, theme, history_frame|None) -> video_path_or_frame`

**STATIC renderer (MVP):**
- Jinja2 HTML/CSS template per `template` type (`concept_card`, `flowchart`,
  `comparison_table`, `code_snippet`, `timeline`, `bar_chart`, `pie_chart`, `mind_map`,
  `system_architecture_diagram`, `step_diagram`) × 4 themes — themes are CSS variable sets,
  so 10 templates cover all 40 combinations.
- Rendered to PNG at 1920×1080 with **Playwright headless Chromium** (already handles fonts,
  flexbox, SVG, syntax highlighting via highlight.js for `code_snippet`).
- Muxed: `ffmpeg -loop 1 -framerate 30 -i frame.png -i audio.wav -t {dur} …` with optional
  `zoompan` slow zoom (1.0 → 1.05 over the duration) to keep long statics alive.

**DYNAMIC renderer (MVP → later):**
1. **MVP:** the same HTML engine with CSS/JS animation. The `prompt` + `animation_style` are
   translated (one small LLM call, or rule-based for MVP) into a parameterized animated scene;
   Playwright captures frames at 30 fps into ffmpeg. Duration-parametric ⇒ exact fit.
2. **Phase 2 options behind the same interface:** Manim (excellent for math/algorithm scenes),
   Remotion (React), or hosted AI video models (expensive; fixed durations — handled by the
   fitting rules in §5.2).
- `use_history_frame=true` ⇒ scene starts from the predecessor's `last_frame.png` (visual
  continuity); the renderer also exports its own `last_frame.png` on completion.

**Segment normalization (critical for concat):** every `segment.mp4` uses identical parameters —
`H.264 (libx264, yuv420p), 1920×1080, 30 fps, CRF 20, preset medium, AAC 128k 44.1 kHz stereo,
+faststart`. Identical params are what make lossless `-c copy` concat possible.

### 9.3 Assembly Service (`app/services/assembler.py` — new)

1. Verify all chunks `SEGMENT_READY`; sort by `chunk_index`.
2. Validate each segment (ffprobe: streams present, duration ≈ audio_duration ± 100 ms).
3. Write `concat.txt` → `ffmpeg -f concat -safe 0 -i concat.txt -c copy final.mp4`.
   Stream copy ⇒ assembling a 1-hour lecture takes seconds and no quality loss.
4. Generate `final.vtt` subtitles from `audio_script` + measured timeline; optional MP4 chapter
   marks at section boundaries.
5. Update project row: `completed`, `final_video_path`, `final_duration_ms`.

---

## 10. API additions (`/api/v1`)

| Method & path | Purpose |
|---|---|
| `POST /upload-script` | (existing) becomes async: returns **202** + project_id; accepts new form fields `voice`, `auto_generate: bool` |
| `POST /projects/{id}/generate` | Start (or resume) the media pipeline for a chunked project → 202 |
| `GET /projects/{id}/progress` | `{stage, chunks_total, audio_done, segments_done, percent, eta_seconds}` |
| `GET /projects/{id}/download` | FileResponse of final MP4 (404 until completed) |
| `GET /projects/{id}/chunks/{chunk_id}/preview` | Stream a single segment.mp4 for QA |
| `PATCH /projects/{id}/chunks/{chunk_id}` | Edit a chunk's `audio_script`/`generation_parameters` (only that chunk regenerates on next `/generate`) |
| `POST /projects/{id}/cancel` | Cooperative cancel of a running job |
| `DELETE /projects/{id}` | Delete project row + media directory |

Existing endpoints (`/chat`, `/projects`, `/projects/{id}`, `/status`, `/chunks`) are unchanged.

---

## 11. Error handling & resilience

| Failure | Handling |
|---|---|
| LLM rate limit / model loading | Existing exponential backoff retry (5 attempts) + per-batch fallback chunker — already implemented |
| TTS failure on a chunk | Retry `max_retries` (3); then chunk → FAILED; job continues with other chunks and finishes as `failed` listing failed chunk_ids; `/generate` retries only failed chunks |
| Renderer crash / ffmpeg non-zero exit | Same per-chunk retry+isolate policy; stderr captured into `error_message` |
| Process/server crash mid-job | On restart, `/generate` resumes via `chunk_assets` state + `spec_hash` file validation — nothing already completed is redone |
| Segment validation mismatch (A/V drift > 100 ms) | Chunk marked failed and regenerated rather than poisoning the final concat |
| Disk full | Pre-flight check before generation: estimated bytes (duration × bitrate) vs free space → fail fast with clear error |

---

## 12. Non-goals for MVP / future work

- **Talking-head avatars, stock footage, AI-diffusion video** — later `DYNAMIC` providers.
- **Multi-language lectures** — TTS voices support it; chunker prompt needs i18n pass.
- **Background music bed** — one extra ffmpeg `amix` at assembly; trivially added later.
- **User accounts/auth, quotas, billing** — required before any public deployment (§13).
- **Horizontal scaling** — Redis queue + stateless workers + S3; the design already isolates
  everything needed behind the job/state-machine boundary.

## 13. Security & operational notes

- `database_url` currently has a hardcoded password default in `app/config.py` — must come from
  `.env` only; defaults should be non-secret.
- Uploaded files: size-capped 20 MB (implemented); parse with pypdf/python-docx only, never
  execute; text sanitized before templating (Jinja2 autoescape on) to prevent HTML injection
  into rendered frames.
- CORS `allow_origins=["*"]` is fine for dev, must be restricted in deployment.
- FFmpeg invoked with argument lists (never shell string interpolation of user content).
- Media download paths derived only from DB values, never client-supplied paths.

## 14. Technology summary

| Concern | MVP choice | Alternatives (same interface) |
|---|---|---|
| API | FastAPI (existing) | — |
| Agent orchestration | LangGraph (existing) + asyncio job runner | Redis + arq/Celery |
| LLM | HF Inference API, Qwen2.5-7B (existing) | Claude / OpenAI for better chunk quality |
| TTS | edge-tts (free) | ElevenLabs, OpenAI TTS, Kokoro (local) |
| STATIC render | Jinja2 + Playwright/Chromium → PNG | Pillow, matplotlib |
| DYNAMIC render | HTML/CSS/JS animation captured via Playwright | Manim, Remotion, hosted video models |
| Muxing/assembly | FFmpeg (segments normalized; final = concat `-c copy`) | — |
| DB | PostgreSQL: JSONB chunk definitions + `chunk_assets` rows | — |
| Media storage | Local filesystem under `MEDIA_ROOT` | S3/MinIO adapter |
