from typing import TypedDict, Any


class ChunkData(TypedDict):
    chunk_id: str
    timestamp: str
    audio_script: str
    graphic_type: str          # "STATIC" | "DYNAMIC"
    generation_parameters: dict[str, Any]


class AgentState(TypedDict):
    title: str
    raw_script: str            # original extracted text
    refined_script: str        # LLM-refined version
    chunks: list[ChunkData]    # final output — the full JSON array
    error: str | None
    words_per_second: float
    video_theme: str           # visual theme applied consistently to every chunk
