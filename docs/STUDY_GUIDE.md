# Aljazari — Code Study Guide

> A beginner-friendly, **step-by-step reading order** for understanding this codebase from zero.
> Read the files in the order below. Each stop tells you *why* the file matters and gives a
> **one-line description of every function** so you know what you're looking at before you read it.
>
> You are new to LangGraph — that's fine. Stop **4** is a gentle LangGraph primer grounded in
> *this* project. Everything else is plain Python + FastAPI + FFmpeg, which you already have the
> tools to read.

---

## 0. The 30-second mental model (read this first)

Aljazari turns a **lecture script file** (PDF/DOCX/TXT) into a **finished narrated MP4 video**.

It does this in two big phases:

```
  ┌─────────────────────────── PHASE A: "Script → Chunks" (fast, text only) ───────────────────────────┐
  │  upload file → extract text → LLM refines it → LLM splits it into timed "chunks",                   │
  │  each chunk = a few sentences + what visual to show. Saved as JSON in the database.                 │
  └────────────────────────────────────────────────────────────────────────────────────────────────────┘
                                              │
                                              ▼
  ┌────────────────────── PHASE B: "Chunks → Video" (slow, makes media files) ─────────────────────────┐
  │  FOR EACH chunk:                                                                                     │
  │     1. AUDIO first  → text-to-speech makes narration, we MEASURE its exact length                   │
  │     2. VIDEO second → render a visual sized to EXACTLY match that audio length                      │
  │     3. mux them into one small `segment.mp4`                                                         │
  │  THEN: glue all segment.mp4 files together → final.mp4 + subtitles                                   │
  └────────────────────────────────────────────────────────────────────────────────────────────────────┘
```

**The single most important design rule:** *audio is made first, then the picture is stretched
to fit the audio.* We never speed up or slow down the voice. Keep this in mind and half the code
will make sense immediately.

**Three actors to keep straight (they have annoyingly similar names):**

| Name | What it is | Lives in |
|------|-----------|----------|
| **The LangGraph "agent"** | The *text* brain: refine script + cut it into chunks | [app/agents/graph.py](app/agents/graph.py), [app/agents/nodes.py](app/agents/nodes.py) |
| **The Orchestrator** | The *conductor* that runs Phase B in the background | [app/services/orchestrator.py](app/services/orchestrator.py) |
| **The "agents" audio/video** | Per-chunk *workers* that make one chunk's media | [app/agents/audio_agent.py](app/agents/audio_agent.py), [app/agents/video_agent.py](app/agents/video_agent.py) |

> ⚠️ Confusingly, `audio_agent.py` and `video_agent.py` live in the `agents/` folder but are **not**
> LangGraph agents — they're plain async worker functions. Only `graph.py` + `nodes.py` are LangGraph.

**Optional warm-up:** the project already has design docs at the repo root. You don't have to read
them cover to cover, but skim [aljazari_system_design.md](aljazari_system_design.md) — the `§` section
numbers referenced in code comments (e.g. "design §5") point there.

---

## How to use this guide

- Go **top to bottom**. The order follows how one request actually flows through the system.
- Each stop lists the file, ~how long it'll take, and what to get out of it.
- ✅ Check off stops as you finish. There are **9 stops**; expect ~3–5 focused sessions.
- Don't try to memorize. On the first pass, just answer: *"what is this file responsible for?"*
- When you hit a function you don't understand, find it in the **function list** for that stop.

---

## Stop 1 — The skeleton: how the app boots ⏱️ ~20 min

**Goal:** understand how the server starts and where global config/DB come from. Small, easy files —
a confidence-building warm-up.

Read in this order:

### 1a. [run.py](run.py) — the on switch (12 lines)
The literal entry point. `python run.py` starts a uvicorn web server pointing at `app.main:app`.
Nothing clever here. Just note: the app object it runs lives in `app/main.py`.

### 1b. [app/main.py](app/main.py) — assembling the web app
Builds the FastAPI application and wires everything together.
- **`lifespan(app)`** — runs once on startup and once on shutdown. On startup: `init_db()`. On
  shutdown: stop background jobs, close the browser, close the DB. This is the app's "boot sequence."
- **`health_check()`** — `GET /health`, returns `{"status": "healthy"}`. Used to check the server is alive.
- **`root()`** — `GET /`, returns basic info + links to `/docs`.
- Also note `app.include_router(router)` — this plugs in ALL the real endpoints from `app/api/routes.py`.

### 1c. [app/config.py](app/config.py) — every setting in one place
One `Settings` class (from `pydantic-settings`) that reads values from `.env`. **Skim every field
and its comment** — this is the control panel for the whole system (DB URL, HuggingFace key, how many
audio/video workers, video resolution, TTS voice, etc.). You'll come back here constantly.
- **`get_settings()`** — returns a cached single `Settings` instance. The module-level `settings`
  object is imported *everywhere*. When you see `settings.something`, it's from here.

### 1d. [app/database.py](app/database.py) — the database connection
Sets up the async SQLAlchemy engine and session factory for PostgreSQL.
- **`engine`** / **`AsyncSessionLocal`** — the connection pool and the "start a DB session" factory.
- **`Base`** — the parent class all DB table models inherit from (you'll see it in Stop 2).
- **`get_db()`** — a FastAPI *dependency*. Endpoints declare `db = Depends(get_db)` and this hands
  them a session, then cleans it up. This is how every endpoint talks to the database.
- **`init_db()`** — on startup, creates tables if missing and runs a few idempotent `ALTER` migrations
  (so old databases get new columns). Don't sweat the migration details on first read.
- **`close_db()`** — closes the pool on shutdown.

✅ **You now understand:** how the server starts, where settings live, how DB sessions are obtained.

---

## Stop 2 — The data shapes: what actually flows through the system ⏱️ ~25 min

**Goal:** learn the *nouns* of the app. If you know the shape of the data, the logic that moves it
around becomes obvious. Three files, all declarative (no tricky logic).

### 2a. [app/models/video.py](app/models/video.py) — the database tables
Two tables. This is where the *durable truth* of a project lives.
- **`ProjectStatus`** (enum) — the lifecycle of a whole project: `pending → processing → chunked →
  generating_media → assembling → completed` (or `failed`). **Memorize this sequence** — status
  drives everything.
- **`ChunkState`** (enum) — the lifecycle of *one chunk's media*: `pending → audio_ready →
  segment_ready` (or `failed`). This is the per-chunk state machine that makes resume/retry possible.
- **`VideoProject`** — one row per uploaded script. Holds the title, raw + refined script, the
  `chunks_json` (the whole chunk list as one JSONB column), status, and paths to the final video.
  Note the design choice: **all chunks live in a single JSON column**, not their own table.
- **`ChunkAsset`** — one row *per chunk*, tracking that chunk's media progress (its `state`, audio
  duration, file paths, and `spec_hash`). This is the table workers update as they go. Media *files*
  live on disk; this table only stores their relative paths + status.

> Key idea to absorb: **`chunks_json` = the plan** (what to make). **`chunk_assets` = the progress**
> (what's been made). Keeping them separate is what lets the pipeline resume after a crash.

### 2b. [app/schemas/video.py](app/schemas/video.py) — the API request/response shapes
Pydantic models that define what JSON the API accepts and returns. There's no logic here — it's a
*dictionary of shapes*. Skim it. When an endpoint says `response_model=ProgressResponse`, come here
to see exactly what fields the caller gets back. Notable ones: `UploadAcceptedResponse`,
`ProgressResponse`, `ChunkPatchRequest` (for editing a chunk), `ProjectDetailResponse`.

### 2c. [app/agents/state.py](app/agents/state.py) — the LangGraph "state" shape (19 lines)
Tiny but important for Stop 4. LangGraph passes a single dictionary between steps; these `TypedDict`s
say what's in it.
- **`ChunkData`** — the shape of *one chunk*: `chunk_id`, `timestamp`, `audio_script`, `graphic_type`
  (`STATIC`/`DYNAMIC`), and `generation_parameters` (what visual to draw). **This is the central
  object of the entire app** — everything downstream consumes chunks in this shape.
- **`AgentState`** — the bag of data the LangGraph passes from step to step: the title, raw script,
  refined script, the growing list of chunks, the theme, etc.

✅ **You now understand:** the two DB tables, the API shapes, and the all-important `ChunkData`.

---

## Stop 3 — The front door: the API endpoints ⏱️ ~35 min

**Goal:** see every action a user can take. This file is the *table of contents* for the whole system's
behavior — every feature is triggered by one of these endpoints.

### [app/api/routes.py](app/api/routes.py)
Read top to bottom. For each endpoint, ask: *"what does the user get, and what does it kick off?"*
The endpoints are grouped; here's the map:

**Starting the pipeline**
- **`upload_script()`** — `POST /upload-script`. The main entry. Takes the file + title + theme +
  voice. Extracts text, creates a `VideoProject` row, and starts **Phase A** in the background via
  `job_manager.start_script_job(...)`. Returns `202 Accepted` immediately with a `project_id` — it
  does **not** wait for processing. (If `auto_generate=true`, Phase B runs right after Phase A.)
- **`generate_media()`** — `POST /projects/{id}/generate`. Starts (or *resumes*) **Phase B**. Safe to
  call repeatedly: already-finished chunks are skipped. This is the "make the video" button.

**Watching progress**
- **`get_progress()`** — `GET /.../progress`. The rich progress poll: counts how many chunks have
  audio/segments done, computes a percent and ETA. Read how `percent` is weighted (audio 30%, video 65%).
- **`get_status()`** — `GET /.../status`. A lightweight version (just the status enum).

**Getting results**
- **`download_final()`** — `GET /.../download`. Streams the final MP4 (only once `completed`).
- **`download_subtitles()`** — `GET /.../subtitles`. Streams the `.vtt` subtitle file.
- **`preview_chunk()`** — `GET /.../chunks/{chunk_id}/preview`. Streams ONE chunk's `segment.mp4` for QA.

**Editing / control**
- **`patch_chunk()`** — `PATCH /.../chunks/{chunk_id}`. Edit one chunk's script or visual. Changing it
  changes its `spec_hash`, so the next `/generate` regenerates *only that chunk*. This is the "fix a
  mistake without re-rendering everything" feature — connect it to `spec_hash` in Stop 5.
- **`cancel_job()`** — `POST /.../cancel`. Cooperatively stop a running job (finished chunks are kept).
- **`delete_project()`** — `DELETE /.../{id}`. Delete the row + all media files.

**Chat + info (read-only, minor)**
- **`chat()`** — `POST /chat`. A simple conversational assistant (uses a *different*, tiny LangGraph —
  see Stop 4). Not part of the video pipeline.
- **`get_voices()`** — lists available TTS voices.
- **`get_project()` / `get_chunks()` / `get_chunk_assets()` / `list_projects()`** — read-only getters
  for the frontend/inspection. `get_chunk_assets()` is great for debugging *which* chunk failed.

**Helper**
- **`_check_api_key()`** — 503s early if the HuggingFace key is missing.
- **`_get_project_or_404()`** — fetches a project by id or raises 404. Used by almost every endpoint.

> Notice the pattern: **endpoints are thin.** They validate input, touch the DB, and hand the real
> work to `job_manager` (the orchestrator). That's your cue for what to read next.

✅ **You now understand:** every user-facing action and which ones start background work.

---

## Stop 4 — The LangGraph brain: script → chunks (Phase A) ⏱️ ~45 min

**Goal:** understand LangGraph (finally!) and how raw text becomes structured chunks.

### 🧠 Mini LangGraph primer (read before the code)

LangGraph lets you build a workflow as a **graph of steps**. The vocabulary:

- **State** — one dictionary carried through the whole run. Here it's `AgentState` (from Stop 2c).
- **Node** — a plain Python function that takes the state and returns updates to it.
  `def some_node(state) -> dict`. That's it. A node is *just a function*.
- **Edge** — an arrow saying "after node A, go to node B."
- **Entry point / END** — where the graph starts and stops.
- **Compile** — you define the graph once, call `.compile()`, and get a runnable object.
- **Invoke** — `await graph.ainvoke(state)` runs it start-to-finish and returns the final state.

In *this* project the graph is deliberately simple — a straight line:

```
   refine_script  ──►  classify_and_chunk  ──►  END
```

No loops, no branching. So "LangGraph" here is really just "run these two functions in order, passing
a shared dict." Once you see that, it's not scary. (LangGraph earns its keep in bigger apps with
branches, loops, and memory — this project keeps it minimal on purpose.)

### 4a. [app/agents/graph.py](app/agents/graph.py) — wiring the graph (35 lines)
- **`create_script_processing_graph()`** — builds the 2-node line above and compiles it. This is the
  Phase A brain.
- **`create_chat_graph()`** — builds a 1-node graph (`chat → END`) for the `/chat` endpoint.
- Bottom of file: `script_graph` and `chat_graph` are compiled **once** at import time and reused.
  When `orchestrator` or `routes` calls `script_graph.ainvoke(...)`, *this* is what runs.

### 4b. [app/utils/file_extractor.py](app/utils/file_extractor.py) — reading the uploaded file
This runs *before* the graph (inside `upload_script`). Turns bytes into text.
- **`extract_text(file)`** — detects file type (PDF/DOCX/TXT), enforces a 20 MB limit, dispatches to
  the right extractor. Returns `(text, file_type)`.
- **`_extract_pdf(data)`** — pulls text out of a PDF with `pypdf`. Errors on image-only PDFs.
- **`_extract_docx(data)`** — pulls text out of a Word doc with `python-docx`.

### 4c. [app/agents/nodes.py](app/agents/nodes.py) — the actual brain work ⭐ the big one
This is the most important file in Phase A. It's where the LLM is called. Read slowly.

**LLM + parsing helpers (top of file)**
- **`_call_llm(system, user, ...)`** — the single choke point for all LLM calls. Calls the HuggingFace
  Inference API (model from `settings.hf_model`). Has a retry loop that waits and retries on rate-limit
  / model-loading errors. **Every AI call in Phase A goes through here.**
- **`_parse_json_response(raw)`** — the LLM is asked to return a JSON array of chunks, but LLMs are
  messy: they add markdown fences or get cut off. This strips fences and, if the JSON is truncated,
  *recovers* as many complete chunks as it can. A defensive-parsing workhorse.

**Node 1 — refine**
- **`refine_script_node(state)`** — takes `raw_script`, asks the LLM to clean up grammar/flow (guided
  by the `REFINER_SYSTEM` prompt right above it), returns `refined_script`. For very long scripts
  (>2500 words) it skips refinement to stay within model limits. If the LLM fails, it falls back to
  the raw script (never crashes the pipeline).

**Node 2 — classify & chunk (the heart of Phase A)**
- **`classify_and_chunk_node(state)`** — the big one. Splits the script into sentences, groups them
  into ~5-minute **batches** (so long scripts fit the model), and for each batch asks the LLM (guided
  by `CLASSIFIER_SYSTEM`) to return timed chunks with a chosen visual. It stitches all batches into one
  chunk list, keeping `chunk_id`s and timestamps continuous. Read the `CLASSIFIER_SYSTEM` prompt —
  it's the spec for what a chunk can be (which templates exist, STATIC vs DYNAMIC, the theme rule).
- **`_seconds_to_timestamp(seconds)`** — formats seconds as `MM:SS` / `HH:MM:SS` for chunk timestamps.
- **`_validate_chunk(chunk, index, theme)`** — cleans up one LLM-returned chunk: fills missing fields,
  forces a valid `graphic_type`, and **enforces the theme** (the LLM's theme choice is overridden).
  This is the safety net that guarantees every chunk is well-formed before it's saved.
- **`_fallback_chunks(...)`** — if the LLM completely fails for a batch, make one plain "concept card"
  chunk per sentence so the pipeline still produces *something*.

**Node 3 — chat (unrelated to video)**
- **`chat_node(state)`** — used only by `/chat`. Sends the user's message to the LLM with a helpful
  assistant persona and returns the reply. Not part of the video pipeline.

> After this stop you understand the entire "text" half of the app. Everything from here on is about
> turning those chunks into actual audio/video **files**.

✅ **You now understand:** LangGraph basics + exactly how a script becomes a validated list of chunks.

---

## Stop 5 — The conductor: the Orchestrator (Phase B) ⏱️ ~60 min ⭐⭐ the hardest file

**Goal:** understand how the background media pipeline is driven. This is the most sophisticated file
in the project (concurrency, resume, retries). Budget real time. It's worth it — once this clicks, you
understand the whole engine.

### [app/services/orchestrator.py](app/services/orchestrator.py)
**Read the module docstring at the very top first** — it explains the three big ideas: (1) all durable
state is in Postgres so a crash can resume, (2) audio "producers" feed video "consumers" through a
queue, (3) `spec_hash` decides what to reuse.

**The core idea in one breath:** a pool of **audio workers** makes narration for chunks and drops each
finished chunk onto a **queue**, in order; a pool of **video workers** pulls from that queue and renders
the matching visual. When all chunks are done, everything is glued into the final video.

**Top-level helpers**
- **`compute_spec_hash(chunk, theme, voice)`** — ⭐ the resume/caching key. Hashes a chunk's content +
  theme + voice + video settings into one fingerprint. If the fingerprint matches what's already on
  disk, that chunk's media is reused (skipped). Note it **excludes the timestamp** on purpose — so that
  re-timing the video doesn't invalidate finished segments. *This one function is why editing one chunk
  only re-renders that chunk.* (Connect back to `patch_chunk` from Stop 3.)

**Small data classes**
- **`_ChunkWork`** — a to-do item for one chunk during a run (its index, id, content, spec_hash, whether
  it still needs audio).
- **`_Job`** — a running background job: its asyncio task, a cancel flag, timing stats for ETA.
- **`_OrderedEmitter`** — a small gadget that forces chunks onto the queue **in strict order** even
  though audio workers finish out of order. Why it matters: a DYNAMIC chunk can "continue" from the
  previous chunk's last frame (`use_history_frame`), so a chunk's predecessor must always be processed
  first — ordering prevents a deadlock. `emit(seq, item)` blocks until it's that chunk's turn.

**The `JobManager` class** (the public conductor — one global instance `job_manager` at the bottom)
- **`is_running(project_id)`** — is a job currently active for this project?
- **`get_job(project_id)`** — fetch the `_Job` object.
- **`start_script_job(...)`** — launch Phase A (the LangGraph) in the background.
- **`start_generation_job(...)`** — launch Phase B (media) in the background.
- **`_start(...)`** — shared launcher: refuses to start if one's already running, then creates the
  asyncio task.
- **`cancel(project_id)`** — request cancellation (cooperative — in-flight chunks finish first).
- **`shutdown()`** — cancel everything on server shutdown (called from `main.py` lifespan).
- **`eta_seconds(...)`** — estimate time remaining from recent per-segment timings.

**Phase A driver**
- **`_script_pipeline(project_id, auto_generate)`** — loads the project, sets status `processing`, runs
  `script_graph.ainvoke(...)`, saves the resulting chunks + `chunked` status. If `auto_generate`, it
  chains straight into Phase B. Handles cancel/failure by marking the project `failed`.

**Phase B driver (the meat)**
- **`_generation_pipeline(project_id)`** — thin wrapper that runs `_run_generation` and catches failures.
- **`_run_generation(project_id, job)`** — ⭐ the main event loop. Read it in chunks:
  1. Load chunks/theme/voice; set status `generating_media`; check there's enough disk space.
  2. Call `_plan_work(...)` to decide what to (re)generate vs. reuse.
  3. Set up the `queue`, the `_OrderedEmitter`, and per-chunk `events` (used for the history-frame
     dependency).
  4. Define **`audio_worker()`** (inner) — pulls the next chunk, makes its audio (with retries via
     `settings.max_retries`), updates its `ChunkAsset` to `audio_ready`, and emits it to the queue in order.
  5. Define **`video_worker()`** (inner) — pulls a chunk from the queue, optionally waits for the
     previous chunk's last frame, renders + muxes the segment (with retries), updates to `segment_ready`.
  6. Launch N audio + M video workers, wait for all to finish.
  7. Call `_reconcile_timeline(...)`, then either mark failed, or assemble the final video and mark
     `completed`.
- **`_plan_work(project_id, chunks, theme, voice)`** — ⭐ the resume brain. For each chunk it compares the
  stored `spec_hash` + files on disk and decides: **skip** (segment already valid), **reuse audio but
  redo video**, or **redo both**. Also deletes assets for chunks that no longer exist. Returns the list
  of work to actually do. This is what makes `/generate` safe to call over and over.

**DB + timeline helpers (bottom)**
- **`_set_project(project_id, **fields)`** — update columns on the project row (short-lived session,
  safe under concurrency).
- **`_update_asset(project_id, chunk_id, **fields)`** — update one chunk's `ChunkAsset` row (workers
  call this constantly).
- **`_reconcile_timeline(project_id)`** — ⭐ after all audio is measured, **rewrite every chunk's
  timestamp from the REAL measured audio durations** (not the LLM's guesses). This is the "audio-first"
  rule made concrete, and it's why subtitles end up perfectly in sync.

> If you only deeply understand one file in this project, make it this one. Re-read `_run_generation`
> and `_plan_work` until the producer→queue→consumer flow feels natural.

✅ **You now understand:** how the background engine schedules, resumes, retries, and finalizes.

---

## Stop 6 — The workers: making one chunk's audio & video ⏱️ ~50 min

**Goal:** zoom into the two worker functions the orchestrator calls per chunk, and the low-level tools
they use. This is where actual media files get created.

### 6a. [app/agents/audio_agent.py](app/agents/audio_agent.py) — narration for one chunk
- **`preprocess_tts_text(text)`** — cleans script text before speaking it: strips markdown, expands
  abbreviations (`e.g.` → "for example") so the voice sounds natural.
- **`generate_chunk_audio(project_id, chunk_id, script, voice, provider)`** — ⭐ the audio pipeline for
  one chunk: synthesize speech → normalize loudness + add a small trailing gap → **measure the exact
  duration**. Returns `(duration_ms, wav_path)`. That measured duration is the clock everything else
  fits to. (Empty script → 1.2s of silence so the chunk still gets a time slot.)

### 6b. [app/services/tts.py](app/services/tts.py) — the text-to-speech provider
A pluggable abstraction so you could swap TTS engines later.
- **`TTSProvider`** — abstract base class: any provider must implement `synthesize(text, voice, out)`.
- **`EdgeTTSProvider.synthesize(...)`** — the default: uses Microsoft `edge-tts` (free, no API key).
- **`get_tts_provider()`** — returns the provider named in `settings.tts_provider`.
- **`list_voices(locale_prefix)`** — lists available voices (powers `GET /voices`).

### 6c. [app/services/ffmpeg.py](app/services/ffmpeg.py) — the media toolbox
Thin async wrappers around the `ffmpeg`/`ffprobe` command-line tools. Every media operation in the app
ends up here. You don't need to memorize FFmpeg flags — just know *what each function produces*.
- **`_run(args, timeout)`** — runs a subprocess safely (argument list, not a shell string), raises with
  the error tail on failure. All the others call this.
- **`probe_duration_ms(path)`** — measure a media file's exact length in ms. (Used to "measure audio.")
- **`probe_codec_types(path)`** — what streams a file has (video? audio?). Used for validation.
- **`normalize_audio(src, dst, gap_ms)`** — standardize loudness (-16 LUFS), 44.1 kHz mono, add trailing
  silence. Makes every chunk's audio consistent.
- **`make_silence(dst, ms)`** — generate a silent audio clip (for empty chunks).
- **`_scale_vf()` / `_encode_args()`** — the shared video scaling + encoding settings so **every segment
  is encoded identically** (this is what makes final assembly a lossless copy).
- **`mux_still(frame, audio, dst, duration)`** — STATIC chunk: loop one PNG for the audio's length + add
  the audio → a segment.
- **`encode_frames(pattern, fps, audio, dst, duration)`** — DYNAMIC chunk: turn a folder of PNG frames +
  audio into a segment, trimmed to the exact duration.
- **`validate_segment(path, expected_ms)`** — sanity-check a finished segment: has both streams and its
  length matches the audio within ±100 ms. Guards against silent corruption.
- **`build_concat_file(segments, dst)` / `concat_segments(list_file, dst)`** — used in Stop 7 to glue
  all segments into the final video (lossless stream copy).
- **`check_available()`** — preflight helper: are ffmpeg + ffprobe installed?

### 6d. [app/agents/video_agent.py](app/agents/video_agent.py) — the visual for one chunk
- **`generate_chunk_segment(project_id, chunk, audio_wav, audio_ms, theme, history_frame)`** — ⭐ renders
  one chunk's visual to *exactly* the audio length and muxes it with the narration into `segment.mp4`.
  It branches on `graphic_type`:
  - **STATIC** → render one HTML template to a PNG (`renderer.capture_still`) → `ffmpeg.mux_still`.
  - **DYNAMIC** → render an animated HTML scene → capture N frames deterministically
    (`renderer.capture_animation_frames`) → `ffmpeg.encode_frames`.
  Then it validates the segment and saves a `last_frame.png` (so the *next* chunk can continue from it).

### 6e. [app/services/renderer.py](app/services/renderer.py) — turning a chunk into pictures ⭐ big file
This is how a chunk's `generation_parameters` become an actual on-screen visual. It uses **Jinja2**
(HTML templating) + **Playwright** (a headless Chromium browser that screenshots the HTML). Read in
three parts:

**Themes + LLM-data cleanup (top half)**
- **`THEMES`** — the 4 color palettes (each is a set of CSS variables). `_theme(name)` / `_chart_colors(...)`
  fetch them.
- **`_as_str` / `_as_str_list` / `_first` / `_as_pairs`** — defensive coercers. The LLM's
  `generation_parameters` are loose and unpredictable; these turn "whatever the LLM gave us" into clean
  strings/lists/number-pairs the templates can render. (Lots of small helpers — skim, don't memorize.)
- **`_title_from` / `_concept_ctx`** — derive a title/description for the visual.
- **`_build_static_context(chunk)`** — ⭐ picks WHICH template to use (flowchart, bar_chart, timeline…)
  based on `params["template"]`, and builds the data for it. If the data needed for a fancy template is
  missing, it **falls back to a plain concept card** — so rendering never hard-fails.
- **`_comparison_ctx` / `_mindmap_layout`** — build data for two of the more complex templates.

**HTML rendering (middle)**
- **`_base_ctx(theme, duration)`** — the variables every template needs (theme colors, video size, duration).
- **`render_static_html(chunk, theme, duration)`** — pick + render the right STATIC template to an HTML string.
- **`render_dynamic_html(chunk, theme, duration, history_frame)`** — build the animated scene's HTML
  (chooses an animation style, scatters shapes deterministically, optionally embeds the previous chunk's
  last frame as the starting image).

**Browser capture (bottom)**
- **`_get_browser` / `close_renderer` / `_new_context`** — manage ONE shared headless Chromium instance,
  reused across all renders (relaunched if it dies).
- **`capture_still(html, out_png)`** — screenshot the HTML once → a PNG (for STATIC chunks).
- **`capture_animation_frames(html, dir, n_frames, fps)`** — ⭐ the clever bit: it **pauses all CSS
  animations and manually sets their `currentTime` frame-by-frame**, screenshotting each step. This makes
  the animation reproducible and *exactly* the right length for any audio duration — no matter how fast
  the machine is. This is deterministic frame-stepping, the DYNAMIC counterpart to "audio-first."

### 6f. [app/templates/](app/templates/) — the visual designs (skim, don't study)
HTML+CSS files, one per visual type. Open two to get the idea:
- **[base.html](app/templates/base.html)** — the shared skeleton: injects theme colors as CSS variables,
  sets the video size. Every other template `extends` it.
- **[concept_card.html](app/templates/concept_card.html)** — the simplest template (title + description).
  See how it fills in `{{ title }}` etc. from the context that `renderer.py` built.
- The rest (`flowchart`, `bar_chart`, `pie_chart`, `timeline`, `mind_map`, `dynamic_scene`, …) follow the
  same pattern. **This is the easiest place to make a visible change** once you want to customize looks.

✅ **You now understand:** exactly how one chunk becomes a `segment.mp4`, end to end.

---

## Stop 7 — The finish line: assembly, storage, time ⏱️ ~20 min

**Goal:** how all the segments become the final deliverable, plus the two small utility files everything
leans on.

### 7a. [app/services/assembler.py](app/services/assembler.py) — glue + subtitles
- **`assemble_project(project_id)`** — ⭐ the final step. Checks every chunk's segment is ready, gathers
  them in order, concatenates them into `final.mp4` (lossless copy), verifies the total length, and
  writes the subtitles. Returns the final video path + duration.
- **`_write_vtt(path, chunks, assets)`** — writes the `.vtt` subtitle file, **one cue per chunk timed
  from the measured audio durations** (so subtitles are always in sync).

### 7b. [app/services/storage.py](app/services/storage.py) — where every file lives
No logic, just path math — but read it, because it defines the on-disk layout you'll be looking at.
Read the docstring at the top (the folder tree). Key idea: **the DB stores only *relative* paths; this
module turns them into real paths under `MEDIA_ROOT`.**
- **`media_root()` / `resolve(rel)` / `relative(abs)`** — convert between stored relative paths and real
  absolute paths.
- **`project_dir` / `chunk_dir` / `audio_path` / `frame_path` / `segment_path` / `final_video_path` /
  `subtitles_path` / …** — the canonical location of each artifact. When you wonder "where does the WAV
  go?", it's `audio_path()`.
- **`ensure_chunk_dir` / `ensure_final_dir`** — create folders as needed.
- **`delete_project_media(project_id)`** — wipe a project's files (used by `DELETE`).
- **`free_space_bytes()`** — used by the disk-space preflight check in the orchestrator.

### 7c. [app/utils/timefmt.py](app/utils/timefmt.py) — time formatting (32 lines)
Tiny helpers used all over: **`seconds_to_timestamp`**, **`timestamp_to_seconds`** (chunk `MM:SS`
timestamps), and **`ms_to_vtt_time`** (the `HH:MM:SS.mmm` format subtitles need).

✅ **You now understand:** the complete path from segments → final MP4 + subtitles, and the file layout.

---

## Stop 8 — Operations: preflight & migrations ⏱️ ~15 min

**Goal:** the "is my machine set up correctly?" tooling and how the DB schema is versioned. Read once,
mostly for orientation.

### 8a. [scripts/preflight.py](scripts/preflight.py) — "can this app even run here?"
Run with `python scripts/preflight.py` **before** starting the server. Each `check_*` function verifies
one external dependency and prints PASS/FAIL:
- **`check_hf_key`** — HuggingFace API key present?
- **`check_media_root`** — media folder writable + enough disk?
- **`check_templates`** — all HTML templates present?
- **`check_ffmpeg`** — ffmpeg/ffprobe runnable?
- **`check_database`** — Postgres reachable?
- **`check_playwright`** — Chromium launches?
- **`check_edge_tts`** — TTS voices reachable (internet)?
- **`main()`** — runs them all and exits non-zero if any failed. **This is the first thing to run when
  something is broken.**

### 8b. [alembic/](alembic/) — database migrations (skim)
Alembic versions the DB schema. `alembic/versions/*.py` are the migration steps (initial schema, the
move to single-row JSONB chunks, adding the theme column). You mostly won't touch these until you change
the DB models — but know they exist. (Note: `init_db()` in Stop 1d also self-heals simple column adds,
so for local dev you often don't run Alembic at all.)

✅ **You now understand:** how to diagnose setup problems and where schema changes live.

---

## Stop 9 — Put it together: trace one full request 🎯 ~30 min

**Goal:** cement everything by following a single upload through every file you've read. Don't read new
code — just re-walk these with the actual files open. If you can narrate this out loud, you understand
the system.

**Scenario: a user uploads `lecture.pdf` with `auto_generate=true`.**

1. **Request arrives** → [routes.py](app/api/routes.py) `upload_script()`.
2. Text is extracted → [file_extractor.py](app/utils/file_extractor.py) `extract_text()`.
3. A `VideoProject` row is created (status `pending`) → [models/video.py](app/models/video.py).
4. Background Phase A starts → [orchestrator.py](app/services/orchestrator.py) `start_script_job()`
   → `_script_pipeline()`. Response `202` returns to the user **immediately**.
5. Phase A runs the graph → [graph.py](app/agents/graph.py) `script_graph.ainvoke()`
   → [nodes.py](app/agents/nodes.py) `refine_script_node()` then `classify_and_chunk_node()`
   (each calling `_call_llm()`). Result: a list of `ChunkData`. Status → `chunked`.
6. `auto_generate` chains into Phase B → `_run_generation()`.
7. `_plan_work()` decides every chunk needs making (first run).
8. **Audio workers** → [audio_agent.py](app/agents/audio_agent.py) `generate_chunk_audio()`
   → [tts.py](app/services/tts.py) speaks it → [ffmpeg.py](app/services/ffmpeg.py) `normalize_audio()` +
   `probe_duration_ms()` measures it. Chunk → `audio_ready`, emitted to the queue in order.
9. **Video workers** → [video_agent.py](app/agents/video_agent.py) `generate_chunk_segment()`
   → [renderer.py](app/services/renderer.py) builds HTML from a [template](app/templates/) and
   screenshots it via Playwright → [ffmpeg.py](app/services/ffmpeg.py) muxes picture+audio → validated
   `segment.mp4`. Chunk → `segment_ready`.
10. When all chunks are done → `_reconcile_timeline()` rewrites timestamps from measured durations.
11. **Assembly** → [assembler.py](app/services/assembler.py) `assemble_project()` concatenates all
    segments into `final.mp4` and writes the `.vtt`. Status → `completed`.
12. Meanwhile the user was polling → `get_progress()`; now they call `download_final()` and get the MP4.

**Where does it end?** At `completed` — with `final.mp4` + `.vtt` on disk under `MEDIA_ROOT`, their paths
saved on the `VideoProject` row. That's the whole system.

---

## You're done — now edit with confidence

You've read every source file. Good places to make your **first changes** (easy → deeper):

1. **Cosmetic / visual (easiest, most satisfying):** tweak a template in [app/templates/](app/templates/)
   or add a color palette in `THEMES` in [renderer.py](app/services/renderer.py). Instant visible payoff.
2. **Behavioral knobs:** change defaults in [config.py](app/config.py) — e.g. `video_workers`,
   `tts_voice_default`, `video_crf`, `inter_chunk_gap_ms`.
3. **Prompt engineering:** improve `REFINER_SYSTEM` / `CLASSIFIER_SYSTEM` in
   [nodes.py](app/agents/nodes.py) to change how the AI chunks and chooses visuals.
4. **New visual type:** add a template file + a branch in `_build_static_context()` in
   [renderer.py](app/services/renderer.py) + mention it in `CLASSIFIER_SYSTEM`. This touches the full
   "chunk → picture" path and is a great learning project.
5. **New capability (deepest):** a new endpoint in [routes.py](app/api/routes.py), or a new step in the
   pipeline via [orchestrator.py](app/services/orchestrator.py).

**Golden rules while editing (learned the hard way in this codebase):**
- The **audio-first** rule is load-bearing. Don't make visuals decide timing; audio duration is the clock.
- `spec_hash` **must not include the timestamp** — if you change what goes into it, understand that you
  may force every chunk to regenerate.
- Media **files** live on disk; the **DB** stores paths + state. Keep that split.
- Workers must keep updating `ChunkAsset` state — that's what makes progress, resume, and retries work.

**Recommended re-read once you start editing:** Stop 5 (orchestrator) and Stop 4 (nodes). Those two files
hold 80% of the "why is it built this way" answers.

Happy hacking. 🛠️
