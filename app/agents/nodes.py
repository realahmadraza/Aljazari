import re
import json
import time
import logging
from huggingface_hub import InferenceClient
from app.agents.state import AgentState, ChunkData
from app.config import settings

logger = logging.getLogger(__name__)

VALID_THEMES = {"dark_mode_blue", "light_professional", "dark_tech", "colorful_educational"}


def _call_llm(system: str, user: str, temperature: float = 0.3, max_tokens: int = 4096) -> str:
    """Call HuggingFace Inference API with retry on rate limits / model loading."""
    client = InferenceClient(token=settings.hf_api_key)
    for attempt in range(5):
        try:
            resp = client.chat_completion(
                model=settings.hf_model,
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                max_tokens=max_tokens,
                temperature=max(temperature, 0.01),
            )
            return resp.choices[0].message.content.strip()
        except Exception as e:
            err = str(e)
            if any(s in err for s in ["429", "503", "Too Many Requests", "loading", "overload"]):
                wait = min((attempt + 1) * 20, 90)
                logger.warning(f"HF API waiting {wait}s (attempt {attempt + 1}/5): {err[:120]}")
                time.sleep(wait)
                if attempt == 4:
                    raise
            else:
                raise


def _parse_json_response(raw: str) -> any:
    """Strip markdown fences and parse JSON. Recovers partial arrays when output is truncated."""
    raw = raw.strip()
    raw = re.sub(r'^```(?:json)?\s*', '', raw)
    raw = re.sub(r'\s*```$', '', raw)
    raw = raw.strip()

    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        pass

    # Recovery: find the last complete JSON object boundary (},) and close the array
    last_complete = raw.rfind('},')
    if last_complete > 5:
        partial = raw[:last_complete + 1].rstrip() + '\n]'
        try:
            result = json.loads(partial)
            if isinstance(result, list) and result:
                logger.warning(f"JSON partial recovery: extracted {len(result)} chunks from truncated response")
                return result
        except json.JSONDecodeError:
            pass

    # Last resort: close at the last } we can find
    last_brace = raw.rfind('}')
    if last_brace > 5:
        partial = raw[:last_brace + 1].rstrip() + '\n]'
        if not partial.lstrip().startswith('['):
            partial = '[' + partial
        try:
            result = json.loads(partial)
            if isinstance(result, list) and result:
                logger.warning(f"JSON last-resort recovery: extracted {len(result)} chunks")
                return result
        except json.JSONDecodeError:
            pass

    raise json.JSONDecodeError("Cannot parse JSON response", raw, 0)


# ---------------------------------------------------------------------------
# Node 1: Refine Script
# ---------------------------------------------------------------------------

REFINER_SYSTEM = """You are an expert video scriptwriter and editor.
Your task is to refine a raw script into a clean, well-structured version suitable for visual production.

Rules:
1. Fix grammar, punctuation, and sentence flow — do not change the meaning.
2. Each sentence must express ONE complete thought (no run-ons that cover multiple concepts).
3. Remove filler words and repetition.
4. Ensure all factual details and technical accuracy are preserved exactly.
5. Maintain the author's voice and style.
6. Return ONLY the refined script text — no commentary, no headers, no JSON."""


def refine_script_node(state: AgentState) -> dict:
    """Refines the raw script. Skips for very long scripts to stay within model limits."""
    word_count = len(state["raw_script"].split())
    if word_count > 2500:
        logger.info(f"Script is {word_count} words — skipping refinement, using raw script.")
        return {**state, "refined_script": state["raw_script"], "error": None}

    try:
        refined = _call_llm(
            system=REFINER_SYSTEM,
            user=f"Refine this script:\n\n{state['raw_script']}",
            temperature=0.2,
            max_tokens=4096,
        )
        logger.info("Script refinement complete.")
        return {**state, "refined_script": refined, "error": None}
    except Exception as e:
        logger.warning(f"Script refinement failed ({e}), using raw script.")
        return {**state, "refined_script": state["raw_script"], "error": None}


# ---------------------------------------------------------------------------
# Node 2: Classify and Chunk
# ---------------------------------------------------------------------------

CLASSIFIER_SYSTEM = """You are an expert video producer and visual director.
You work on all video types: educational lectures, tutorials, explainers, documentaries, and narratives.

Given a script section, break it into timed chunks and assign the best visual to each chunk.

Output format — return ONLY a valid JSON array, no markdown, no explanation:
[
  {
    "chunk_id": "chunk_001",
    "timestamp": "00:00 - 00:08",
    "audio_script": "exact sentence(s) for this chunk",
    "graphic_type": "STATIC",
    "generation_parameters": {
      "template": "concept_card",
      "title": "The key concept or topic being introduced",
      "description": "One-line summary shown on the visual",
      "theme": "dark_mode_blue"
    }
  },
  {
    "chunk_id": "chunk_002",
    "timestamp": "00:08 - 00:18",
    "audio_script": "exact sentence(s) for this chunk",
    "graphic_type": "STATIC",
    "generation_parameters": {
      "template": "flowchart",
      "steps": ["Step 1: first action", "Step 2: second action", "Step 3: outcome"],
      "theme": "dark_mode_blue"
    }
  },
  {
    "chunk_id": "chunk_003",
    "timestamp": "00:18 - 00:28",
    "audio_script": "exact sentence(s) for this chunk",
    "graphic_type": "DYNAMIC",
    "generation_parameters": {
      "prompt": "Vivid, specific animation description for the renderer, 1-3 sentences.",
      "use_history_frame": false,
      "animation_style": "2d_minimal",
      "theme": "dark_mode_blue"
    }
  }
]

Rules for chunking:
- Each chunk = 5 to 12 seconds of spoken audio (average 2.5 words/second).
- Group related sentences; never split a sentence across chunks.
- Timestamps are cumulative and continuous (00:00 → end of video), format MM:SS or HH:MM:SS.
- chunk_id is zero-padded 3 digits: chunk_001, chunk_002, ...

Rules for graphic_type:
- STATIC: a still visual that presents information — use for definitions, structures, comparisons, data, concepts.
- DYNAMIC: an animated visual — use for processes, motion, action sequences, demonstrations, transitions.
  A good video uses both. Mix them based on what each moment needs.

STATIC template selection — choose based on the content being explained, not randomly:
- "concept_card"               : single key concept, definition, term, or opening statement
- "flowchart"                  : process, algorithm, decision logic, workflow, steps with branches
- "comparison_table"           : comparing two or more things, pros/cons, feature differences
- "code_snippet"               : source code, commands, pseudocode, technical syntax
- "timeline"                   : historical events, chronological sequence, story phases, project stages
- "bar_chart"                  : numerical comparisons, rankings, statistics, performance data
- "pie_chart"                  : proportions, percentages, distribution breakdown
- "mind_map"                   : relationships between concepts, topic overview, brainstorming
- "system_architecture_diagram": system components, network topology, software layers, entity relationships
- "step_diagram"               : numbered sequential instructions, ordered steps

STATIC generation_parameters MUST include:
  - "template" : chosen from the list above — match it to the content type
  - "theme"    : MUST equal the video_theme value provided below in the request
  - content fields that match the template (title, description, steps, nodes, labels, code_language, etc.)

DYNAMIC generation_parameters MUST include:
  - "prompt"            : detailed, vivid animation description — specific enough to be rendered (1-3 sentences)
  - "use_history_frame" : true if this animation visually continues from the previous chunk; false if it starts a new scene
  - "animation_style"   : one of [2d_minimal, 3d_realistic, whiteboard, particle, infographic_motion]
  - "theme"             : MUST equal the video_theme value provided below in the request

THEME RULE: Every chunk — both STATIC and DYNAMIC — must have "theme" set to exactly the video_theme value in the request.
This is the visual identity of the entire video. Never use any other value."""


def _seconds_to_timestamp(seconds: float) -> str:
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    if h > 0:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def classify_and_chunk_node(state: AgentState) -> dict:
    """
    Segments the script into timed chunks and classifies each chunk as STATIC or DYNAMIC.
    Processes any script length via batching (5 min of speech per LLM call).
    Enforces the video_theme on every chunk after generation.
    """
    script = state["refined_script"] or state["raw_script"]
    words_per_second = state.get("words_per_second", settings.chunk_words_per_second)
    video_theme = state.get("video_theme", "dark_mode_blue")
    if video_theme not in VALID_THEMES:
        video_theme = "dark_mode_blue"

    total_words = len(script.split())
    estimated_duration_s = total_words / words_per_second
    max_words_per_call = int(words_per_second * 60 * 5)  # 5-min batches

    sentences = re.split(r'(?<=[.!?])\s+|\n{2,}', script)
    sentences = [s.strip() for s in sentences if s.strip()]

    all_chunks: list[ChunkData] = []
    global_chunk_index = 0
    time_offset_seconds = 0.0

    batches: list[list[str]] = []
    current_batch: list[str] = []
    current_words = 0
    for sentence in sentences:
        wc = len(sentence.split())
        if current_words + wc > max_words_per_call and current_batch:
            batches.append(current_batch)
            current_batch = [sentence]
            current_words = wc
        else:
            current_batch.append(sentence)
            current_words += wc
    if current_batch:
        batches.append(current_batch)

    logger.info(f"classify_and_chunk: {total_words} words → {len(batches)} batch(es), theme={video_theme}")

    for batch_idx, batch_sentences in enumerate(batches):
        batch_text = " ".join(batch_sentences)
        batch_start_ts = _seconds_to_timestamp(time_offset_seconds)

        prompt = (
            f"Video title: {state['title']}\n"
            f"video_theme: {video_theme}\n"
            f"Starting timestamp for this section: {batch_start_ts}\n"
            f"Starting chunk_id: chunk_{global_chunk_index + 1:03d}\n"
            f"Speech rate: {words_per_second} words/second\n\n"
            f"Script section to process:\n{batch_text}\n\n"
            "Return ONLY the JSON array for this section."
        )

        try:
            raw = _call_llm(
                system=CLASSIFIER_SYSTEM,
                user=prompt,
                temperature=0.3,
                max_tokens=8192,
            )
            batch_chunks = _parse_json_response(raw)
            if not isinstance(batch_chunks, list):
                raise ValueError("Response was not a JSON array")
            logger.info(f"Batch {batch_idx + 1}/{len(batches)}: {len(batch_chunks)} chunks classified.")
        except Exception as e:
            logger.warning(f"Batch {batch_idx + 1}/{len(batches)} classification failed: {e}. Using fallback.")
            batch_chunks = _fallback_chunks(
                batch_sentences, global_chunk_index, time_offset_seconds, words_per_second, video_theme
            )

        for chunk in batch_chunks:
            chunk = _validate_chunk(chunk, global_chunk_index, video_theme)
            all_chunks.append(chunk)
            global_chunk_index += 1

        batch_words = sum(len(s.split()) for s in batch_sentences)
        time_offset_seconds += batch_words / words_per_second

    logger.info(f"Chunking complete: {len(all_chunks)} chunks for ~{estimated_duration_s:.0f}s script")
    return {**state, "chunks": all_chunks}


def _validate_chunk(chunk: dict, index: int, video_theme: str) -> ChunkData:
    """Ensures all required fields exist, values are valid, and theme is enforced."""
    valid_types = {"STATIC", "DYNAMIC"}
    if chunk.get("graphic_type") not in valid_types:
        chunk["graphic_type"] = "STATIC"
    if not chunk.get("chunk_id"):
        chunk["chunk_id"] = f"chunk_{index + 1:03d}"
    if not chunk.get("generation_parameters"):
        chunk["generation_parameters"] = {"template": "concept_card", "theme": video_theme}
    if chunk["graphic_type"] == "DYNAMIC" and "use_history_frame" not in chunk.get("generation_parameters", {}):
        chunk["generation_parameters"]["use_history_frame"] = index > 0
    # Enforce theme regardless of what the LLM returned
    chunk["generation_parameters"]["theme"] = video_theme
    return ChunkData(**{k: chunk[k] for k in ChunkData.__annotations__ if k in chunk})


def _fallback_chunks(
    sentences: list[str],
    start_index: int,
    start_second: float,
    wps: float,
    video_theme: str,
) -> list[dict]:
    """Minimal fallback when LLM fails: one STATIC concept_card chunk per sentence."""
    chunks = []
    current = 0.0
    for i, sentence in enumerate(sentences):
        duration = max(len(sentence.split()) / wps, 3.0)
        ts = f"{_seconds_to_timestamp(start_second + current)} - {_seconds_to_timestamp(start_second + current + duration)}"
        chunks.append({
            "chunk_id": f"chunk_{start_index + i + 1:03d}",
            "timestamp": ts,
            "audio_script": sentence,
            "graphic_type": "STATIC",
            "generation_parameters": {"template": "concept_card", "theme": video_theme},
        })
        current += duration
    return chunks


# ---------------------------------------------------------------------------
# Node 3: Chat (conversational — plain text, no file)
# ---------------------------------------------------------------------------

CHAT_SYSTEM = """You are Aljazari, an AI assistant that helps creators produce video content.
You help users plan, outline, and write scripts for educational videos, explainers, and lectures.
Be concise, helpful, and ask follow-up questions to understand their goals.
Do NOT process or chunk scripts — that requires a file upload. Guide users toward uploading a finished script file (PDF or DOCX)."""


def chat_node(state: AgentState) -> dict:
    """Handles plain-text conversation — no file, no processing pipeline."""
    reply = _call_llm(
        system=CHAT_SYSTEM,
        user=state["raw_script"],
        temperature=0.7,
    )
    return {**state, "refined_script": reply}
