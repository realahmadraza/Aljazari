# Aljazari — User Manual & Setup Instructions

**Version 2.0.0** · Read `aljazari_final_report.md` for what was built and why.

---

## 1. What Aljazari does

You upload a lecture script (PDF, DOCX, or TXT). Aljazari refines it, splits it into
5–12 second chunks, narrates each chunk with a neural TTS voice, renders a themed visual
for each chunk that fits the narration exactly, and assembles everything into one MP4
(with subtitles) that you download. Works for 5-minute talks up to 1-hour-plus lectures.

---

## 2. Steps to take BEFORE using it (one-time setup)

> ### ✅ Status of THIS machine (checked 2026-07-06 during the build)
> Steps 1–4 and 6 are **already done** here and verified:
> - FFmpeg 8.1.2 installed via winget ✅ · Chromium installed via Playwright ✅
> - Python deps installed in `aljazarivenv` ✅ · `.env` exists with DATABASE_URL + HF_API_KEY ✅
> - PostgreSQL 17.5 reachable; v2 schema migrations applied ✅
> - Preflight: **7/7 checks PASS** · Mini end-to-end test rendered a real 2-chunk video ✅
>
> **The only thing you must do: open a NEW terminal** (so the fresh FFmpeg PATH entry
> loads), then run Step 6 once yourself to confirm, and start the server (Step 7).

Complete these in order. Steps 1–2 are system installs; 3–6 configure the project.

### Step 1 — Install FFmpeg (required)

The pipeline shells out to `ffmpeg`/`ffprobe` for all audio/video work.

```powershell
winget install --id Gyan.FFmpeg -e
```

Then **close and reopen your terminal** (PATH update) and verify:

```powershell
ffmpeg -version
```

If you can't use winget: download the "essentials" build from https://www.gyan.dev/ffmpeg/builds/,
extract it, and either add its `bin` folder to PATH or set absolute paths in `.env`:

```
FFMPEG_BIN=C:\tools\ffmpeg\bin\ffmpeg.exe
FFPROBE_BIN=C:\tools\ffmpeg\bin\ffprobe.exe
```

### Step 2 — Install Python dependencies + Chromium (required)

From the project folder `c:\Users\ak593\aljazari`:

```powershell
.\aljazarivenv\Scripts\Activate.ps1
pip install -r requirements.txt
python -m playwright install chromium
```

`playwright install chromium` downloads the headless browser (~300 MB, one time) that
renders every visual.

> Note: `edge-tts`, `playwright`, and `jinja2` were already installed into `aljazarivenv`
> during the build, and the Chromium download was started — the preflight check in Step 6
> will tell you if anything is still missing.

### Step 3 — PostgreSQL

Make sure PostgreSQL is running and the database exists:

```sql
CREATE DATABASE aljazari;
```

Existing v1 databases are migrated automatically at startup (new columns, new statuses,
new `chunk_assets` table — all additive; your existing projects are preserved).

### Step 4 — Create your `.env`

Copy `.env.example` to `.env` and set **at minimum**:

```
DATABASE_URL=postgresql+asyncpg://postgres:YOUR_PASSWORD@localhost:5432/aljazari
HF_API_KEY=hf_xxxxxxxxxxxxxxxxxxxx
```

⚠️ v1 had a database password hardcoded in `app/config.py`. That default is gone —
**the app will not reach your DB until DATABASE_URL is set in `.env`.**

Get a free HF token at https://huggingface.co/settings/tokens (read scope is enough).

### Step 5 — (Optional) tune settings

Everything has sane defaults; the most useful knobs in `.env`:

| Setting | Default | Meaning |
|---|---|---|
| `TTS_VOICE_DEFAULT` | `en-US-AriaNeural` | Narrator voice (list: `GET /api/v1/voices`) |
| `AUDIO_WORKERS` / `VIDEO_WORKERS` | 4 / 2 | Pipeline parallelism (1/1 = fully sequential) |
| `MEDIA_ROOT` | `./media` | Where all audio/video files are written |
| `VIDEO_WIDTH/HEIGHT/FPS` | 1920/1080/30 | Output format |
| `KEEP_INTERMEDIATES` | `true` | Keep wav/frame files after segments are built |
| `DYNAMIC_CAPTURE_FPS` | 15 | Animation capture rate (lower = faster renders) |

### Step 6 — Run the preflight check

```powershell
python scripts\preflight.py
```

It verifies: HF key, media storage, all 12 templates, FFmpeg, PostgreSQL, Chromium,
and TTS connectivity — and tells you exactly what to fix if anything fails.
**Do not start the server until everything passes.**

### Step 7 — Start the server

```powershell
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Interactive API docs: http://localhost:8000/docs

---

## 3. How to create a video lecture (workflow)

```
upload (202) ──► poll status ──► generate (202) ──► poll progress ──► download
                     │                                        │
                 'chunked'                              'completed'
```

Or set `auto_generate=true` on upload and skip the middle step entirely.

### 3.1 Upload your script

```powershell
curl -X POST http://localhost:8000/api/v1/upload-script `
  -F "title=Introduction to Machine Learning" `
  -F "file=@lecture.pdf" `
  -F "theme=dark_tech" `
  -F "voice=en-US-GuyNeural" `
  -F "auto_generate=true"
```

Returns immediately with a `project_id`. Themes: `dark_mode_blue`, `light_professional`,
`dark_tech`, `colorful_educational`. Voices: `GET /api/v1/voices?locale=en-US`.

### 3.2 Watch progress

```powershell
curl http://localhost:8000/api/v1/projects/{project_id}/progress
```

```json
{
  "status": "generating_media", "stage": "generating_media",
  "chunks_total": 42, "audio_done": 30, "segments_done": 18,
  "failed_chunks": 0, "percent": 49.3, "eta_seconds": 310
}
```

Statuses flow: `pending → processing → chunked → generating_media → assembling → completed`
(or `failed` — see `error_message` and `failed_stage`).

### 3.3 Download the result

```powershell
curl -OJ http://localhost:8000/api/v1/projects/{project_id}/download
curl -OJ http://localhost:8000/api/v1/projects/{project_id}/subtitles
```

### 3.4 Review and fix individual chunks (optional)

Preview any chunk's video before/after full assembly:

```
GET /api/v1/projects/{id}/chunks/chunk_007/preview
```

Don't like a chunk? Edit it — only that chunk regenerates, then the final video is
re-assembled in seconds:

```powershell
curl -X PATCH http://localhost:8000/api/v1/projects/{id}/chunks/chunk_007 `
  -H "Content-Type: application/json" `
  -d '{"audio_script": "New narration for this part.", "generation_parameters": {"template": "flowchart", "steps": ["One", "Two", "Three"]}}'

curl -X POST http://localhost:8000/api/v1/projects/{id}/generate
```

### 3.5 Cancel / resume / retry

- **Cancel:** `POST /projects/{id}/cancel` — in-flight chunks finish, job stops, all
  completed media is kept.
- **Resume after cancel, crash, or server restart:** just `POST /projects/{id}/generate`
  again. Completed chunks are detected (spec_hash + file check) and skipped.
- **Some chunks failed:** the project ends `failed` with the chunk ids listed in
  `error_message`; inspect `GET /projects/{id}/assets`, fix (or PATCH) them, and re-run
  `/generate` — only the failed chunks are retried.

---

## 4. First-run smoke test (5 minutes)

1. Save ~200 words of any lecture text as `test.txt`.
2. `curl -X POST .../upload-script -F "title=Test" -F "file=@test.txt" -F "auto_generate=true"`
3. Poll `/progress` until `completed` (a few minutes for ~8 chunks).
4. Download and play the MP4 — check: continuous narration, one visual per chunk,
   no frozen gaps, even loudness.
5. Load the `.vtt` in VLC (Subtitle → Add Subtitle File) — cues must match the narration.

---

## 5. Where your files live

```
media/projects/{project_id}/
├── chunks/chunk_001/
│   ├── audio.wav        narration (normalized, measured)
│   ├── frame.png        rendered still (STATIC chunks)
│   ├── last_frame.png   handoff frame for visual continuity
│   └── segment.mp4      ★ this chunk's finished video+audio
└── final/
    ├── {project_id}.mp4 ★ the deliverable
    └── {project_id}.vtt subtitles
```

The database stores paths and states only — back up the DB *and* `MEDIA_ROOT` together.
`DELETE /projects/{id}` removes both the rows and the files.

---

## 6. Troubleshooting

| Symptom | Cause / fix |
|---|---|
| Preflight: FFmpeg FAIL | Step 1 not done, or new terminal not opened after install. Or set `FFMPEG_BIN`/`FFPROBE_BIN` in `.env`. |
| Preflight: Chromium FAIL | Run `python -m playwright install chromium` inside the venv. |
| Preflight: PostgreSQL FAIL | Service not running, wrong password in `DATABASE_URL`, or database not created. |
| 503 on upload/chat | `HF_API_KEY` missing in `.env`. |
| 429 errors during chunking | HuggingFace rate limit — the agent retries with backoff automatically; persistent 429 means the free tier is exhausted for now. |
| Chunks fail at audio stage | edge-tts needs internet; check connectivity and that the voice name is valid (`GET /voices`). |
| Chunks fail at video stage | See `GET /projects/{id}/assets` for the exact error; usually Chromium missing or disk full. |
| "Insufficient disk space" at generate | The pre-check needs ~1.5 MB per lecture-second + 500 MB headroom under `MEDIA_ROOT`. |
| Server restarted mid-job | Expected: state is preserved. `POST /generate` resumes where it stopped. |
| Video/audio out of sync | Should be impossible per-segment (validated ±100 ms). If you see it, check `GET /projects/{id}/assets` for a chunk with odd durations and PATCH-regenerate it. |

---

## 7. Production deployment notes

- **Restrict CORS** in `app/main.py` (`allow_origins=["*"]` is development-only).
- Put the API behind a reverse proxy (TLS); there is **no authentication yet** — do not
  expose it publicly as-is.
- Watch `MEDIA_ROOT` disk usage; set `KEEP_INTERMEDIATES=false` to roughly halve it.
- Increase throughput on strong hardware: `VIDEO_WORKERS=4`, `AUDIO_WORKERS=6`.
- Logs are structured per stage/chunk at INFO level — pipe to a file or collector.
- Scale-out path (already designed for): move the three stage functions behind a Redis
  queue (arq/Celery); the DB state machine needs no changes.
