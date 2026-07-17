"""
Preflight check — run this BEFORE first use to verify every external
dependency the pipeline needs. From the repo root:

    python scripts/preflight.py
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

RESULTS: list[tuple[str, bool, str]] = []


def record(name: str, ok: bool, detail: str):
    RESULTS.append((name, ok, detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}: {detail}")


async def check_ffmpeg():
    try:
        from app.services.ffmpeg import check_available
        ok, detail = await check_available()
        record("FFmpeg + ffprobe", ok, detail[:100])
    except Exception as e:
        record("FFmpeg + ffprobe", False, f"{e} — install FFmpeg and add it to PATH")


async def check_database():
    try:
        from sqlalchemy import text
        from app.database import engine
        async with engine.connect() as conn:
            version = (await conn.execute(text("SELECT version()"))).scalar()
        await engine.dispose()
        record("PostgreSQL", True, version.split(",")[0][:80])
    except Exception as e:
        record("PostgreSQL", False, f"{str(e)[:120]} — check DATABASE_URL in .env")


async def check_playwright():
    try:
        from playwright.async_api import async_playwright
        async with async_playwright() as pw:
            browser = await pw.chromium.launch()
            page = await browser.new_page(viewport={"width": 640, "height": 360})
            await page.set_content("<h1>aljazari</h1>")
            await browser.close()
        record("Playwright Chromium", True, "browser launched and rendered a page")
    except ImportError:
        record("Playwright Chromium", False, "playwright not installed — pip install -r requirements.txt")
    except Exception as e:
        record("Playwright Chromium", False, f"{str(e)[:120]} — run: playwright install chromium")


async def check_edge_tts():
    try:
        from app.services.tts import list_voices
        voices = await asyncio.wait_for(list_voices("en-US"), timeout=20)
        record("edge-tts (TTS provider)", len(voices) > 0, f"{len(voices)} en-US voices reachable")
    except ImportError:
        record("edge-tts (TTS provider)", False, "edge-tts not installed — pip install -r requirements.txt")
    except Exception as e:
        record("edge-tts (TTS provider)", False, f"{str(e)[:120]} — check internet connectivity")


def check_hf_key():
    from app.config import settings
    if settings.hf_api_key:
        record("HuggingFace API key", True, f"set (model: {settings.hf_model})")
    else:
        record("HuggingFace API key", False, "HF_API_KEY missing in .env — script agent will refuse requests")


def check_media_root():
    try:
        from app.services import storage
        root = storage.media_root()
        probe = root / ".write_test"
        probe.write_text("ok")
        probe.unlink()
        free_gb = storage.free_space_bytes() / 1e9
        ok = free_gb > 2
        record("Media storage", ok, f"{root} writable, {free_gb:.1f} GB free" + ("" if ok else " — low disk space"))
    except Exception as e:
        record("Media storage", False, str(e)[:120])


def check_templates():
    from app.services.renderer import TEMPLATE_DIR, THEMES
    expected = [
        "base.html", "concept_card.html", "flowchart.html", "comparison_table.html",
        "code_snippet.html", "timeline.html", "bar_chart.html", "pie_chart.html",
        "mind_map.html", "system_architecture_diagram.html", "step_diagram.html",
        "dynamic_scene.html",
    ]
    missing = [t for t in expected if not (TEMPLATE_DIR / t).exists()]
    record(
        "Visual templates",
        not missing,
        f"{len(expected) - len(missing)}/{len(expected)} templates, {len(THEMES)} themes"
        + (f" — MISSING: {missing}" if missing else ""),
    )


async def main():
    print("Aljazari preflight check\n" + "=" * 60)
    check_hf_key()
    check_media_root()
    check_templates()
    await check_ffmpeg()
    await check_database()
    await check_playwright()
    await check_edge_tts()

    print("=" * 60)
    failed = [name for name, ok, _ in RESULTS if not ok]
    if failed:
        print(f"RESULT: {len(failed)} check(s) FAILED: {', '.join(failed)}")
        print("Fix the items above before starting the server.")
        sys.exit(1)
    print("RESULT: all checks passed — you are ready to run:")
    print("  uvicorn app.main:app --host 0.0.0.0 --port 8000")
    sys.exit(0)


if __name__ == "__main__":
    asyncio.run(main())
