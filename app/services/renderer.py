"""
Visual renderer for chunks.

STATIC chunks → themed Jinja2 HTML template → headless-Chromium screenshot (PNG).
DYNAMIC chunks → themed CSS-animated HTML scene → deterministic frame stepping:
  every CSS animation is paused and its currentTime is set per frame, so the
  captured animation is exact for any target duration (audio-first fit, design §5).

A single shared Chromium instance is reused across renders (relaunched if it dies).
All user-derived text passes through Jinja2 autoescape (NFR-11).
"""
import asyncio
import base64
import hashlib
import logging
import math
import random
import re
from pathlib import Path
from jinja2 import Environment, FileSystemLoader, select_autoescape

from app.config import settings

logger = logging.getLogger(__name__)

TEMPLATE_DIR = Path(__file__).resolve().parent.parent / "templates"

_env = Environment(
    loader=FileSystemLoader(str(TEMPLATE_DIR)),
    autoescape=select_autoescape(["html"]),
)


class RenderError(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# Themes — CSS variable sets; every template works with every theme.
# ---------------------------------------------------------------------------

THEMES: dict[str, dict[str, str]] = {
    "dark_mode_blue": dict(
        bg="#0b1220", bg2="#13203d", panel="#16233f", panel2="#1c2c4f",
        accent="#4f8cff", accent2="#7dd3fc", text="#e8eefc", muted="#9db0d0",
        border="#2a3b61", code_bg="#0d1526", code_text="#c9d8f5",
    ),
    "light_professional": dict(
        bg="#f4f6fb", bg2="#e9edf5", panel="#ffffff", panel2="#f1f5f9",
        accent="#2563eb", accent2="#0ea5e9", text="#1e293b", muted="#64748b",
        border="#dbe2ec", code_bg="#0f172a", code_text="#d8e3f8",
    ),
    "dark_tech": dict(
        bg="#0a0e12", bg2="#101820", panel="#131c25", panel2="#182430",
        accent="#00e5a0", accent2="#00b4d8", text="#e6f1ef", muted="#8fa3a0",
        border="#22323e", code_bg="#0b1218", code_text="#c3ece0",
    ),
    "colorful_educational": dict(
        bg="#fff8ef", bg2="#ffeeda", panel="#ffffff", panel2="#fff4e6",
        accent="#f97316", accent2="#8b5cf6", text="#31343f", muted="#7a7f8c",
        border="#f3e3cf", code_bg="#2d2a3a", code_text="#f3ead8",
    ),
}

_CHART_EXTRA = ["#f59e0b", "#ef4444", "#10b981", "#a78bfa", "#f472b6", "#38bdf8"]


def _theme(name: str) -> dict[str, str]:
    return THEMES.get(name, THEMES["dark_mode_blue"])


def _chart_colors(theme: dict) -> list[str]:
    return [theme["accent"], theme["accent2"], *_CHART_EXTRA]


# ---------------------------------------------------------------------------
# Parameter normalization — LLM output is loose; coerce defensively and fall
# back to concept_card whenever a template's required data is missing.
# ---------------------------------------------------------------------------

def _as_str(v) -> str:
    if v is None:
        return ""
    if isinstance(v, (list, tuple)):
        return ", ".join(_as_str(x) for x in v)
    if isinstance(v, dict):
        return ", ".join(f"{k}: {_as_str(x)}" for k, x in v.items())
    return str(v)


def _as_str_list(v) -> list[str]:
    """Coerce a params value into a flat list of display strings."""
    if v is None:
        return []
    if isinstance(v, str):
        return [v.strip()] if v.strip() else []
    if isinstance(v, dict):
        return [f"{k}: {_as_str(x)}" for k, x in v.items()]
    if isinstance(v, (list, tuple)):
        out = []
        for item in v:
            if isinstance(item, dict):
                label = item.get("label") or item.get("title") or item.get("name") or item.get("step")
                desc = item.get("description") or item.get("text") or item.get("detail") or item.get("value")
                if label and desc:
                    out.append(f"{_as_str(label)}: {_as_str(desc)}")
                elif label or desc:
                    out.append(_as_str(label or desc))
                else:
                    out.append(_as_str(item))
            else:
                out.append(_as_str(item))
        return [s for s in out if s]
    return [_as_str(v)]


def _first(params: dict, *keys):
    for k in keys:
        if k in params and params[k] not in (None, "", [], {}):
            return params[k]
    return None


_NUM_RE = re.compile(r"(-?\d+(?:\.\d+)?)\s*%?\s*$")


def _as_pairs(params: dict) -> list[tuple[str, float]]:
    """Coerce chart-ish params into (label, value) pairs."""
    raw = _first(params, "data", "values", "items", "bars", "segments", "distribution", "stats")
    pairs: list[tuple[str, float]] = []
    if isinstance(raw, dict):
        for k, v in raw.items():
            try:
                pairs.append((str(k), float(str(v).rstrip("%"))))
            except (TypeError, ValueError):
                continue
    elif isinstance(raw, (list, tuple)):
        for item in raw:
            if isinstance(item, dict):
                label = _as_str(_first(item, "label", "name", "title", "category") or "")
                val = _first(item, "value", "amount", "percent", "percentage", "count", "score")
                try:
                    pairs.append((label or "?", float(str(val).rstrip("%"))))
                except (TypeError, ValueError):
                    continue
            elif isinstance(item, (list, tuple)) and len(item) >= 2:
                try:
                    pairs.append((_as_str(item[0]), float(str(item[1]).rstrip("%"))))
                except (TypeError, ValueError):
                    continue
            elif isinstance(item, str):
                m = _NUM_RE.search(item)
                if m:
                    pairs.append((item[: m.start()].strip(" :-–"), float(m.group(1))))
    return [(label, val) for label, val in pairs if val >= 0][:10]


def _title_from(chunk: dict) -> str:
    params = chunk.get("generation_parameters") or {}
    title = _as_str(_first(params, "title", "heading", "topic", "subject") or "")
    if title:
        return title[:90]
    words = (chunk.get("audio_script") or "").split()
    return " ".join(words[:9]) + ("…" if len(words) > 9 else "")


def _concept_ctx(chunk: dict, params: dict) -> dict:
    return {
        "title": _title_from(chunk),
        "description": _as_str(
            _first(params, "description", "text", "subtitle", "summary", "definition")
            or chunk.get("audio_script", "")
        )[:420],
    }


def _build_static_context(chunk: dict) -> tuple[str, dict]:
    """Returns (template_file, context). Falls back to concept_card when data is missing."""
    params = chunk.get("generation_parameters") or {}
    template = str(params.get("template") or "concept_card").strip().lower()
    title = _title_from(chunk)

    try:
        if template == "flowchart":
            steps = _as_str_list(_first(params, "steps", "nodes", "items", "stages", "flow"))
            if steps:
                return "flowchart.html", {"title": title, "steps": steps[:8]}

        elif template == "step_diagram":
            steps = _as_str_list(_first(params, "steps", "items", "instructions", "stages"))
            if steps:
                return "step_diagram.html", {"title": title, "steps": steps[:8]}

        elif template == "timeline":
            events = _as_str_list(_first(params, "events", "milestones", "steps", "items", "phases"))
            if events:
                return "timeline.html", {"title": title, "events": events[:7]}

        elif template == "comparison_table":
            ctx = _comparison_ctx(params, title)
            if ctx:
                return "comparison_table.html", ctx

        elif template == "code_snippet":
            code = _first(params, "code", "snippet", "content", "example", "command")
            if code:
                return "code_snippet.html", {
                    "title": title,
                    "code": _as_str(code) if not isinstance(code, str) else code,
                    "language": _as_str(_first(params, "code_language", "language", "lang") or ""),
                }

        elif template == "bar_chart":
            pairs = _as_pairs(params)
            if pairs:
                max_v = max(v for _, v in pairs) or 1.0
                bars = [
                    {"label": label, "value": v, "pct": round(v / max_v * 100, 1)}
                    for label, v in pairs
                ]
                return "bar_chart.html", {"title": title, "bars": bars}

        elif template == "pie_chart":
            pairs = _as_pairs(params)
            if pairs:
                total = sum(v for _, v in pairs) or 1.0
                colors = _chart_colors(_theme(params.get("theme", "")))
                slices, gradient_parts, cum = [], [], 0.0
                for i, (label, v) in enumerate(pairs):
                    pct = v / total * 100
                    color = colors[i % len(colors)]
                    gradient_parts.append(f"{color} {cum:.2f}% {cum + pct:.2f}%")
                    slices.append({"label": label, "pct": round(pct, 1), "color": color})
                    cum += pct
                return "pie_chart.html", {
                    "title": title,
                    "slices": slices,
                    "gradient": ", ".join(gradient_parts),
                }

        elif template == "mind_map":
            center = _as_str(_first(params, "center", "central_topic", "topic", "title") or title)
            branches = _as_str_list(_first(params, "branches", "nodes", "children", "concepts", "items"))
            if branches:
                return "mind_map.html", {
                    "title": title,
                    "center": center[:40],
                    "branches": _mindmap_layout(branches[:8]),
                }

        elif template == "system_architecture_diagram":
            comps = _as_str_list(_first(params, "components", "nodes", "layers", "elements", "modules", "steps"))
            if comps:
                return "system_architecture_diagram.html", {"title": title, "components": comps[:7]}

    except Exception as e:
        logger.warning(f"Template normalization failed for '{template}': {e} — falling back to concept_card")

    return "concept_card.html", _concept_ctx(chunk, params)


def _comparison_ctx(params: dict, title: str) -> dict | None:
    rows_raw = _first(params, "rows", "comparisons", "entries")
    columns = _as_str_list(_first(params, "columns", "headers", "header"))
    rows: list[list[str]] = []
    if isinstance(rows_raw, (list, tuple)):
        for r in rows_raw:
            if isinstance(r, dict):
                if not columns:
                    columns = [str(k) for k in r.keys()][:5]
                rows.append([_as_str(r.get(c, "")) for c in (list(r.keys())[:5] if not columns else columns)])
            elif isinstance(r, (list, tuple)):
                rows.append([_as_str(c) for c in r][:5])
            else:
                rows.append([_as_str(r)])
    elif isinstance(rows_raw, dict):
        columns = columns or ["Item", "Detail"]
        rows = [[str(k), _as_str(v)] for k, v in rows_raw.items()]
    else:
        items = _first(params, "items")
        if isinstance(items, dict):
            columns = [str(k) for k in items.keys()][:4]
            cols_vals = [_as_str_list(v) for v in items.values()][:4]
            depth = max((len(c) for c in cols_vals), default=0)
            rows = [[(col[i] if i < len(col) else "") for col in cols_vals] for i in range(depth)]
    if not rows:
        return None
    if not columns:
        columns = [f"Option {i + 1}" for i in range(len(rows[0]))]
    width = len(columns)
    rows = [(r + [""] * width)[:width] for r in rows[:8]]
    return {"title": title, "columns": columns, "rows": rows}


def _mindmap_layout(branches: list[str]) -> list[dict]:
    """Precompute radial positions + connector lines (px, 1720x900 stage)."""
    cx, cy = 860, 450
    n = len(branches)
    out = []
    for i, label in enumerate(branches):
        angle = (2 * math.pi * i / n) - math.pi / 2
        bx = cx + 560 * math.cos(angle)
        by = cy + 300 * math.sin(angle)
        length = math.hypot(bx - cx, by - cy)
        deg = math.degrees(math.atan2(by - cy, bx - cx))
        out.append({
            "label": label[:60],
            "x": round(bx), "y": round(by),
            "len": round(length), "angle": round(deg, 1),
        })
    return out


# ---------------------------------------------------------------------------
# HTML rendering
# ---------------------------------------------------------------------------

def _base_ctx(theme_name: str, duration_s: float) -> dict:
    return {
        "t": _theme(theme_name),
        "duration": f"{max(duration_s, 1.0):.2f}",
        "vw": settings.video_width,
        "vh": settings.video_height,
    }


def render_static_html(chunk: dict, theme_name: str, duration_s: float) -> str:
    template_file, ctx = _build_static_context(chunk)
    ctx.update(_base_ctx(theme_name, duration_s))
    return _env.get_template(template_file).render(**ctx)


_STYLE_SHAPES = {"2d_minimal": 6, "3d_realistic": 1, "whiteboard": 0, "particle": 36, "infographic_motion": 5}


def render_dynamic_html(
    chunk: dict, theme_name: str, duration_s: float, history_frame: Path | None
) -> str:
    params = chunk.get("generation_parameters") or {}
    style = str(params.get("animation_style") or "2d_minimal").strip().lower()
    if style not in _STYLE_SHAPES:
        style = "2d_minimal"

    prompt = _as_str(params.get("prompt") or "")
    caption = _as_str(params.get("title") or "")
    if not caption and prompt:
        words = prompt.split()
        caption = " ".join(words[:9]) + ("…" if len(words) > 9 else "")

    # Deterministic per-chunk shape placement (stable across re-renders)
    seed = int(hashlib.sha256(str(chunk.get("chunk_id", "")).encode()).hexdigest()[:8], 16)
    rng = random.Random(seed)
    shapes = [
        {
            "left": rng.randint(2, 92),
            "top": rng.randint(2, 88),
            "size": rng.randint(24, 260),
            "delay": round(rng.uniform(0, 4), 2),
            "dur": round(rng.uniform(5, 11), 2),
            "alt": i % 2 == 0,
        }
        for i in range(_STYLE_SHAPES[style])
    ]

    history_uri = None
    if history_frame and history_frame.exists():
        try:
            b64 = base64.b64encode(history_frame.read_bytes()).decode()
            history_uri = f"data:image/png;base64,{b64}"
        except OSError as e:
            logger.warning(f"Could not embed history frame {history_frame}: {e}")

    ctx = {
        "style": style,
        "caption": caption[:110],
        "shapes": shapes,
        "history_uri": history_uri,
        **_base_ctx(theme_name, duration_s),
    }
    return _env.get_template("dynamic_scene.html").render(**ctx)


# ---------------------------------------------------------------------------
# Playwright capture — shared browser, page per render
# ---------------------------------------------------------------------------

_pw = None
_browser = None
_browser_lock: asyncio.Lock | None = None


def _get_lock() -> asyncio.Lock:
    global _browser_lock
    if _browser_lock is None:
        _browser_lock = asyncio.Lock()
    return _browser_lock


async def _get_browser():
    global _pw, _browser
    async with _get_lock():
        if _browser is not None and _browser.is_connected():
            return _browser
        try:
            from playwright.async_api import async_playwright
        except ImportError as e:
            raise RenderError("playwright is not installed. Run: pip install playwright && playwright install chromium") from e
        if _pw is None:
            _pw = await async_playwright().start()
        try:
            _browser = await _pw.chromium.launch(
                args=["--force-color-profile=srgb", "--disable-lcd-text", "--hide-scrollbars"]
            )
        except Exception as e:
            raise RenderError(
                f"Could not launch Chromium ({e}). Run: playwright install chromium"
            ) from e
        return _browser


async def close_renderer() -> None:
    global _pw, _browser
    if _browser is not None:
        try:
            await _browser.close()
        except Exception:
            pass
        _browser = None
    if _pw is not None:
        try:
            await _pw.stop()
        except Exception:
            pass
        _pw = None


async def _new_context():
    browser = await _get_browser()
    return await browser.new_context(
        viewport={"width": settings.video_width, "height": settings.video_height},
        device_scale_factor=1,
    )


async def capture_still(html: str, out_png: Path) -> None:
    """Render HTML and screenshot a single frame (STATIC chunks)."""
    ctx = await _new_context()
    try:
        page = await ctx.new_page()
        await page.set_content(html, wait_until="load")
        await page.evaluate("() => document.fonts.ready")
        await page.screenshot(path=str(out_png))
    finally:
        await ctx.close()


async def capture_animation_frames(
    html: str, frames_dir: Path, n_frames: int, capture_fps: int
) -> None:
    """Deterministic frame stepping: pause all CSS animations, seek per frame, screenshot.
    Produces frames_dir/00000.png … so any target duration is captured exactly."""
    frames_dir.mkdir(parents=True, exist_ok=True)
    ctx = await _new_context()
    try:
        page = await ctx.new_page()
        await page.set_content(html, wait_until="load")
        await page.evaluate("() => document.fonts.ready")
        await page.evaluate("() => { for (const a of document.getAnimations()) a.pause(); }")
        step_ms = 1000.0 / capture_fps
        for i in range(n_frames):
            await page.evaluate(
                "(t) => { for (const a of document.getAnimations()) a.currentTime = t; }",
                i * step_ms,
            )
            await page.screenshot(path=str(frames_dir / f"{i:05d}.png"))
    finally:
        await ctx.close()
