# Aljazari — Final Build Report

**Version:** 2.0.0
**Date:** 2026-07-06
**Basis:** `aljazari_system_design.md` (architecture) + `aljazari_srs.md` (requirements)
**Companion:** `aljazari_user_manual.md` (setup steps + how to use)

---

## 1. Executive summary

Aljazari is now a **complete script-to-video pipeline**. Version 1 stopped after producing
the chunk JSON; version 2.0 implements everything after it:

```
script file ──► refine ──► chunk (JSONB)          [v1 — kept as-is]
        ──► TTS narration per chunk (measured)     [NEW  audio agent]
        ──► themed visual rendered to fit audio    [NEW  video agent]
        ──► per-chunk segment.mp4 (normalized)     [NEW]
        ──► FFmpeg concat (lossless stream copy)   [NEW  assembler]
        ──► final MP4 + WebVTT subtitles ──► download
```

All four key design decisions are implemented exactly as specified:

1. **Audio-first timing (design §5):** TTS runs first; ffprobe measures the true duration;
   the visual is rendered *to that duration*. Audio speed is never altered. All chunk
   timestamps are rewritten from measured durations after audio generation.
2. **Media on disk, not in the DB (design §6):** PostgreSQL stores only relative paths,
   durations, states, and hashes. Files live under `MEDIA_ROOT/projects/{id}/…`.
3. **Pipelined producer/consumer (design §7):** N audio workers feed a bounded queue consumed
   by M video workers (defaults 4/2/8, configurable; 1/1 = your original sequential design).
4. **Resumable per-chunk state machine:** `chunk_assets` rows track
   `pending → audio_ready → segment_ready | failed` with a `spec_hash`; re-running
   `/generate` regenerates only missing/changed/failed chunks, then re-assembles in seconds.

## 2. What was built (file inventory)

### New files

| File | Purpose |
|---|---|
| `app/services/storage.py` | Media path adapter (`MEDIA_ROOT` layout, relative↔absolute, cleanup, disk space) |
| `app/services/ffmpeg.py` | FFmpeg/ffprobe wrapper: normalize/measure audio, mux stills, encode frames, validate segments, lossless concat |
| `app/services/tts.py` | `TTSProvider` interface + edge-tts default (free, no key) + voice listing |
| `app/services/renderer.py` | Theme system (4 themes), defensive LLM-param normalization, Jinja2 HTML rendering, Playwright capture (still + deterministic animation frame-stepping) |
| `app/services/assembler.py` | Concat in chunk order, duration verification, WebVTT subtitles from the measured timeline |
| `app/services/orchestrator.py` | Background job manager: script job, generation job, ordered pipelined workers, retries, resume planning, cancel, timeline reconciliation |
| `app/agents/audio_agent.py` | Per-chunk TTS: text preprocessing, −16 LUFS normalization, gap padding, duration measurement, silence fallback |
| `app/agents/video_agent.py` | Per-chunk visual: STATIC still → loop-mux; DYNAMIC frame-stepped animation → encode; last-frame export; validation |
| `app/utils/timefmt.py` | Timestamp/WebVTT time helpers |
| `app/templates/` (12 files) | `base.html` + 10 STATIC templates (concept_card, flowchart, comparison_table, code_snippet, timeline, bar_chart, pie_chart, mind_map, system_architecture_diagram, step_diagram) + `dynamic_scene.html` (5 animation styles) — all × 4 themes via CSS variables |
| `scripts/preflight.py` | Pre-use environment check (ffmpeg, DB, Chromium, TTS, templates, disk, HF key) |
| `.env.example` | Documented configuration template |

### Modified files

| File | Change |
|---|---|
| `app/config.py` | 15 new settings (media, TTS, concurrency, video output, binaries); hardcoded DB password removed from defaults |
| `app/models/video.py` | New statuses (`chunked`, `generating_media`, `assembling`), new columns (`voice`, `final_video_path`, `final_duration_ms`, `failed_stage`), new `ChunkAsset` table |
| `app/database.py` | Idempotent auto-migrations for v1 databases (enum values + columns) |
| `app/schemas/video.py` | New request/response models (progress, generate, patch, voices, assets) |
| `app/api/routes.py` | Upload now returns **202** and runs in background; new endpoints (see §3) |
| `app/main.py` | Graceful shutdown of jobs + browser; updated description |
| `requirements.txt` | Added `edge-tts`, `playwright`, `jinja2` (existing pins preserved) |

**Unchanged:** `app/agents/nodes.py`, `app/agents/graph.py`, `app/agents/state.py`,
`app/utils/file_extractor.py` — your working v1 script pipeline is untouched.

## 3. API surface (v2)

| Endpoint | Meaning |
|---|---|
| `POST /api/v1/upload-script` | **202** — file + title + theme + voice + `auto_generate`; script pipeline runs in background |
| `POST /api/v1/projects/{id}/generate` | **202** — start/resume media generation + assembly |
| `GET /api/v1/projects/{id}/progress` | stage, chunk counts, percent, ETA |
| `GET /api/v1/projects/{id}/download` | final MP4 |
| `GET /api/v1/projects/{id}/subtitles` | WebVTT subtitles |
| `GET /api/v1/projects/{id}/chunks/{chunk_id}/preview` | one chunk's segment for QA |
| `PATCH /api/v1/projects/{id}/chunks/{chunk_id}` | edit a chunk → only it regenerates next run |
| `POST /api/v1/projects/{id}/cancel` | cooperative cancel; completed work kept |
| `DELETE /api/v1/projects/{id}` | remove project + all media |
| `GET /api/v1/voices?locale=en-US` | available TTS voices |
| `GET /api/v1/projects/{id}/assets` | per-chunk pipeline state (debugging) |
| `POST /chat`, `GET /projects…`, `/status`, `/chunks`, `/health` | as in v1 |

## 4. SRS traceability (summary)

- **Implemented (Must):** FR-1.1–1.6, FR-2.1–2.8 (v1), FR-3.1–3.5, FR-3.7, FR-4.1–4.7,
  FR-5.1–5.5, FR-5.8, FR-6.1–6.3, FR-7.1–7.4, NFR-5–9, NFR-10–13, NFR-15–21.
- **Implemented (Should):** FR-3.6 (voice selection + `/voices`), FR-5.6 (history-frame
  dependency scheduling), FR-5.7 (cancel), FR-6.4 (VTT subtitles), FR-6.5 (preview),
  FR-6.6 (chunk PATCH + selective regen), FR-6.7 (delete).
- **Implemented (Could):** FR-4.8 (resolution/fps configurable via `.env`).
- **Deferred by design (SRS §7):** auth/accounts, music bed, multi-language prompts,
  AI-video DYNAMIC providers, Redis scale-out, WebSocket progress.
- **Deviations:** none from the Must set. NFR-14 (CORS restriction) is deployment
  configuration — a marked TODO in `app/main.py`.

## 5. Verification performed

| Check | Result |
|---|---|
| `python -m compileall` over `app/` + `scripts/` | ✅ all files compile |
| Full application import (`app.main` + every new module) | ✅ |
| Template rendering: 13 static cases (incl. 3 degenerate-params fallback cases) × 4 themes + 6 dynamic styles × 4 themes = **76 renders** | ✅ all produce valid HTML |
| `spec_hash` semantics: timestamp changes do NOT invalidate; script/voice changes DO | ✅ |
| TTS text preprocessing (markdown stripping, abbreviation expansion) | ✅ |
| Time formatting (MM:SS, HH:MM:SS, WebVTT) round-trips | ✅ |
| New dependencies installed into `aljazarivenv` (edge-tts 7.2.8, playwright 1.61, jinja2 3.1.6) | ✅ |
| Real Chromium render: static still (300 KB PNG) + animation frame-stepping (frames verified to differ) | ✅ |
| **Mini end-to-end media pipeline on this machine**: real edge-tts narration → normalize → measure → STATIC + DYNAMIC (with history frame) segments, both validated ±100 ms → concat → 9.26 s final MP4, **48 ms total drift** (SRS bound: 500 ms) | ✅ |
| `scripts/preflight.py` on this machine | ✅ **7/7 PASS** (HF key, storage, templates, FFmpeg 8.1.2, PostgreSQL 17.5, Chromium, edge-tts) |
| v1→v2 DB migration against the real `aljazari` database (new columns, `chunk_assets`, enum values) | ✅ applied and verified |

**Installed during the build:** FFmpeg 8.1.2 (winget `Gyan.FFmpeg`) and Playwright
Chromium. **Not yet exercised:** a full LLM-chunked lecture through the HTTP API — that is
the first-run smoke test in the manual (§4).

## 6. Known limitations (honest list)

1. **DYNAMIC visuals are stylized motion scenes, not literal animations of the prompt.**
   The MVP renders themed CSS animation (5 styles: 2d_minimal, particle, whiteboard,
   3d_realistic, infographic_motion) with a caption derived from the prompt, plus optional
   continuity from the previous chunk's last frame. The renderer interface is built for
   drop-in upgrades (Manim, Remotion, hosted AI video) without touching the orchestrator.
2. **Visual content quality depends on the LLM.** Qwen2.5-7B sometimes emits sparse
   `generation_parameters`; the normalizer falls back to a concept card rather than fail.
   A stronger model (config: `HF_MODEL`) directly improves visuals.
3. **edge-tts requires internet** and is an unofficial Microsoft endpoint; for offline or
   SLA-grade use, add a local provider (Piper/Kokoro) behind the existing `TTSProvider`
   interface.
4. **Single-process jobs.** A server restart interrupts a running job (state survives;
   re-POST `/generate` resumes). The DB state machine is already designed for external
   Redis/arq workers when you need them.
5. **Windows + Proactor event loop** is required for subprocess support (uvicorn's default
   on Windows — nothing to configure, just don't force `--loop asyncio` selector).
6. **Dynamic render speed:** frame-stepped capture costs roughly 5–15 s per DYNAMIC chunk
   at 15 fps capture. Lower `DYNAMIC_CAPTURE_FPS` or raise `VIDEO_WORKERS` on strong machines.

## 7. Suggested next steps

1. Run `scripts/preflight.py`, then an end-to-end 1-page TXT test (manual §4).
2. Sample-check chunk previews (`/chunks/chunk_001/preview`) to tune themes/templates to taste.
3. Add auth + CORS restriction before exposing beyond localhost.
4. When quality matters more than cost: switch `HF_MODEL` to a stronger instruct model and
   consider ElevenLabs/OpenAI TTS as a second provider class in `app/services/tts.py`.
