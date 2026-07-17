"""
TTS provider abstraction (NFR-15): the orchestrator only knows this interface.
Default provider is edge-tts — free, async, no API key required.
"""
import abc
import logging
from pathlib import Path
from app.config import settings

logger = logging.getLogger(__name__)


class TTSError(RuntimeError):
    pass


class TTSProvider(abc.ABC):
    name: str = "base"

    @abc.abstractmethod
    async def synthesize(self, text: str, voice: str, out_path: Path) -> None:
        """Synthesize `text` to an audio file at out_path (any ffmpeg-readable format)."""


class EdgeTTSProvider(TTSProvider):
    name = "edge"

    async def synthesize(self, text: str, voice: str, out_path: Path) -> None:
        import edge_tts

        communicate = edge_tts.Communicate(text, voice=voice)
        await communicate.save(str(out_path))
        if not out_path.exists() or out_path.stat().st_size == 0:
            raise TTSError(f"edge-tts produced no audio for voice '{voice}'")


_PROVIDERS: dict[str, type[TTSProvider]] = {
    "edge": EdgeTTSProvider,
}


def get_tts_provider() -> TTSProvider:
    cls = _PROVIDERS.get(settings.tts_provider)
    if cls is None:
        raise TTSError(
            f"Unknown TTS_PROVIDER '{settings.tts_provider}'. Available: {sorted(_PROVIDERS)}"
        )
    return cls()


async def list_voices(locale_prefix: str | None = None) -> list[dict]:
    """List available voices for the default (edge) provider."""
    import edge_tts

    voices = await edge_tts.list_voices()
    result = [
        {
            "short_name": v["ShortName"],
            "locale": v["Locale"],
            "gender": v["Gender"],
        }
        for v in voices
    ]
    if locale_prefix:
        result = [v for v in result if v["locale"].lower().startswith(locale_prefix.lower())]
    return sorted(result, key=lambda v: v["short_name"])
