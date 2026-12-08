"""Multi-stage "Professional" audiobook text preparation & LLM prosody director.

Pure-Python headless module (zero PyQt6 imports) implementing a hybrid pipeline:
  1. Structural FB2 block extraction (headings, epigraphs, poems, dialogues, scene breaks).
  2. Deterministic baseline normalization (abbreviations, typography, Roman numerals).
  3. Targeted LLM analysis via the user's configured LLM (contextual number/date cases,
     homograph disambiguation, dialogue roles narrator/male/female, emotion/pace/pause
     direction — strictly JSON annotations, never free-form rewriting of the author's
     prose, cached in ``ai_cache.sqlite``).
  4. Text-preservation guardrail validator rejecting unsafe or hallucinated replacements.
  5. Smart prosody-aware chunking & engine-specific adaptation (Qwen3-TTS ``instruct``,
     Chatterbox ``exaggeration``/``cfg_weight``, Silero ``+`` stress marks, multi-voice
     role mapping via voice IDs or ``VoiceProfile`` slugs, and variable pauses).
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
import xml.etree.ElementTree as ET
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from core.ai.cache import AiCache
from core.ai.capabilities import get_llm_status
from core.ai.client import LOCAL_LLM_PROVIDERS, chat_completion
from core.ai.http import AiCancelledError
from core.fb2.xml_io import _local_tag, _parse_fb2_root
from core.logger import get_logger

logger = get_logger("ai_tts_director")

__all__ = [
    "DIRECTED_EMOTIONS",
    "DIRECTED_PACES",
    "DIRECTED_ROLES",
    "DirectedSegment",
    "TextBlock",
    "apply_validated_replacements",
    "convert_accents_for_silero",
    "extract_fb2_chapter_blocks",
    "extract_text_blocks_from_chapter",
    "prepare_directed_chapter_segments",
    "recompute_segment_prosody",
]

DIRECTED_EMOTIONS = (
    "neutral",
    "calm",
    "tense",
    "whisper",
    "angry",
    "sad",
    "ironic",
    "excited",
)
_VALID_EMOTIONS = frozenset(DIRECTED_EMOTIONS)

DIRECTED_PACES = ("slow", "normal", "fast")
_VALID_PACES = frozenset(DIRECTED_PACES)

DIRECTED_ROLES = ("narrator", "male", "female")
_VALID_ROLES = frozenset(DIRECTED_ROLES)

_DEFAULT_BLOCK_PAUSE_MS: dict[str, int] = {
    "heading": 1200,
    "scene_break": 1200,
    "epigraph": 750,
    "poem": 500,
    "dialogue": 450,
    "narration": 350,
}

_PACE_SPEED_FACTOR: dict[str, float] = {
    "slow": 0.92,
    "normal": 1.0,
    "fast": 1.08,
}

_CHATTERBOX_EMOTION_EXAG: dict[str, float] = {
    "neutral": 0.42,
    "calm": 0.35,
    "tense": 0.58,
    "whisper": 0.30,
    "angry": 0.78,
    "sad": 0.45,
    "ironic": 0.62,
    "excited": 0.75,
}

_CHATTERBOX_PACE_CFG: dict[str, float] = {
    "slow": 0.38,
    "normal": 0.50,
    "fast": 0.62,
}

_QWEN_INSTRUCT_RU: dict[str, str] = {
    "neutral": "Спокойный, ровный голос профессионального диктора аудиокниги",
    "calm": "Мягкий, неспешный и спокойный повествовательный тон",
    "tense": "Напряжённая, сдержанная и тревожная интонация",
    "whisper": "Тихий, приглушённый, доверительный шёпот",
    "angry": "Резкая, сердитая и эмоциональная интонация",
    "sad": "Тихий, задумчивый и слегка печальный тон",
    "ironic": "Лёгкая ироничная, чуть насмешливая интонация",
    "excited": "Живой, воодушевлённый и энергичный голос",
}

_QWEN_INSTRUCT_EN: dict[str, str] = {
    "neutral": "Calm, clear professional audiobook narrator voice",
    "calm": "Soft, unhurried, serene storytelling tone",
    "tense": "Tense, restrained, suspenseful delivery",
    "whisper": "Quiet, hushed, intimate whisper",
    "angry": "Sharp, stern, emotionally charged delivery",
    "sad": "Gentle, reflective, slightly melancholic tone",
    "ironic": "Lightly ironic, wry storytelling tone",
    "excited": "Lively, enthusiastic, energetic narration",
}

_SCENE_BREAK_RE = re.compile(r"^\s*(?:[*~•·\-–—]{3,}|(?:\*\s+){2,}\*)\s*$")
_DIALOGUE_START_RE = re.compile(r"^\s*[—–-]\s+\S")
_COMBINING_ACUTE_RE = re.compile(r"([А-Яа-яЁёA-Za-z])\u0301")

_SYSTEM_PROMPT_TTS_DIRECTOR = (
    "You are a professional audiobook director and pronunciation editor preparing book blocks for TTS synthesis.\n"
    'You receive a JSON list of numbered text blocks: [{"id": 0, "kind": "narration|dialogue|...", "text": "..."}].\n'
    "STRICT RULES:\n"
    "1. NEVER rewrite, summarize, or drop the author's prose. Return ONLY structured prosody metadata and "
    "minimal targeted `replacements` pairs `[exact_substring, spoken_form]` for genuine TTS trouble spots:\n"
    "   - Numbers, years, percentages, fractions, measurements, or Roman numerals spelled out in the EXACT grammatical case "
    '(e.g., Russian: ["в 1812 г.", "в тысяча восемьсот двенадцатом году"], ["5%", "пять процентов"]).\n'
    "   - Contextual homographs with a combining acute accent U+0301 on the stressed vowel "
    '(e.g., ["замок", "замо\\u0301к"] for a door lock vs ["замок", "за\\u0301мок"] for a castle; '
    '["стоит", "сто\\u0301ит"] vs ["стоит", "стои\\u0301т"]).\n'
    "   - Uncommon abbreviations expanded for speech.\n"
    "   - If a block needs no text replacements, omit `replacements` or pass `[]`.\n"
    "2. For each block, choose:\n"
    '   - `role`: one of "narrator" (narration, headings, epigraphs, poems, or unclear speaker), '
    '"male" (dialogue clearly spoken by a male character), or "female" (dialogue clearly spoken by a female character).\n'
    '   - `emotion`: one of "neutral", "calm", "tense", "whisper", "angry", "sad", "ironic", "excited".\n'
    '   - `pace`: one of "slow", "normal", "fast".\n'
    "   - `pause_ms`: natural pause after this block in milliseconds (integer 250..1500).\n"
    "3. Respond with valid JSON ONLY:\n"
    '{"blocks": [{"id": 0, "role": "narrator", "emotion": "calm", "pace": "normal", "pause_ms": 400, "replacements": [["old", "new"]]}]}'
)


@dataclass(frozen=True)
class TextBlock:
    """Single structural block extracted from a book chapter."""

    index: int
    kind: str  # "heading" | "epigraph" | "poem" | "scene_break" | "dialogue" | "narration"
    text: str


@dataclass(frozen=True)
class DirectedSegment:
    """TTS-ready segment with prosody direction, dialogue role, and engine-adapted parameters."""

    text: str
    kind: str = "narration"
    role: str = "narrator"
    emotion: str = "neutral"
    pace: str = "normal"
    pause_after_ms: int = 350
    instruct: str = ""
    exaggeration: float | None = None
    cfg_weight: float | None = None
    speed_factor: float = 1.0
    voice_override: str = ""
    profile_slug: str = ""


def _plain_text(el: ET.Element) -> str:
    return re.sub(r"\s+", " ", "".join(el.itertext())).strip()


def _classify_paragraph(text: str) -> str:
    if _SCENE_BREAK_RE.match(text):
        return "scene_break"
    if _DIALOGUE_START_RE.match(text):
        return "dialogue"
    return "narration"


def extract_fb2_chapter_blocks(xml_bytes: bytes) -> dict[int, list[TextBlock]]:
    """Extract structural ``TextBlock`` lists keyed by 1-based chapter index (matching ``extract_fb2_chapters``)."""
    from core.ai.xray import WORDWISE_SECTION_ID, XRAY_SECTION_ID, _find_main_body

    if not xml_bytes:
        return {}
    root = _parse_fb2_root(xml_bytes)
    if root is None:
        return {}
    body = _find_main_body(root)
    if body is None:
        return {}

    chapters_blocks: dict[int, list[TextBlock]] = {}
    ch_counter = 0

    def _blocks_from_node(node: ET.Element, own_title: str) -> list[TextBlock]:
        blocks: list[TextBlock] = []
        if own_title:
            blocks.append(TextBlock(index=len(blocks), kind="heading", text=own_title))
        for ch in node:
            lt = _local_tag(ch)
            if lt in ("title", "section"):
                continue
            if lt == "epigraph":
                txt = _plain_text(ch)
                if txt:
                    blocks.append(TextBlock(index=len(blocks), kind="epigraph", text=txt))
            elif lt == "poem":
                lines = [_plain_text(v) for v in ch.iter() if _local_tag(v) == "v" and _plain_text(v)]
                txt = "\n".join(lines) if lines else _plain_text(ch)
                if txt:
                    blocks.append(TextBlock(index=len(blocks), kind="poem", text=txt))
            elif lt == "subtitle":
                txt = _plain_text(ch)
                if txt:
                    kind = "scene_break" if _SCENE_BREAK_RE.match(txt) else "heading"
                    blocks.append(TextBlock(index=len(blocks), kind=kind, text="" if kind == "scene_break" else txt))
            elif lt in ("p", "cite", "v"):
                txt = _plain_text(ch)
                if txt:
                    kind = _classify_paragraph(txt)
                    blocks.append(TextBlock(index=len(blocks), kind=kind, text="" if kind == "scene_break" else txt))
            elif lt == "empty-line":
                if blocks and blocks[-1].kind != "scene_break":
                    blocks.append(TextBlock(index=len(blocks), kind="scene_break", text=""))
        return blocks

    def _walk(node: ET.Element, parent_title: str = "") -> None:
        nonlocal ch_counter
        sec_id = str(node.attrib.get("id") or "").strip()
        if sec_id in (XRAY_SECTION_ID, WORDWISE_SECTION_ID):
            return
        child_sections = [
            ch for ch in node
            if _local_tag(ch) == "section"
            and str(ch.attrib.get("id") or "").strip() not in (XRAY_SECTION_ID, WORDWISE_SECTION_ID)
        ]
        own_title = ""
        has_own_text = False
        for ch in node:
            lt = _local_tag(ch)
            if lt == "title":
                own_title = _plain_text(ch)
            elif lt in ("p", "subtitle", "v", "poem", "cite", "epigraph"):
                if _plain_text(ch):
                    has_own_text = True

        eff_title = own_title or parent_title
        if child_sections:
            if has_own_text:
                ch_counter += 1
                chapters_blocks[ch_counter] = _blocks_from_node(node, eff_title)
            for sub in child_sections:
                _walk(sub, parent_title=eff_title)
        elif has_own_text:
            ch_counter += 1
            chapters_blocks[ch_counter] = _blocks_from_node(node, eff_title)

    top_sections = [ch for ch in body if _local_tag(ch) == "section"]
    if top_sections:
        for sec in top_sections:
            _walk(sec)
    else:
        _walk(body, parent_title="")
    return chapters_blocks


def extract_text_blocks_from_chapter(title: str, text: str) -> list[TextBlock]:
    """Fallback structural block splitter when raw FB2 XML blocks are unavailable."""
    blocks: list[TextBlock] = []
    clean_title = (title or "").strip()
    if clean_title:
        blocks.append(TextBlock(index=len(blocks), kind="heading", text=clean_title))
    for raw_line in (text or "").replace("\r\n", "\n").split("\n"):
        line = raw_line.strip()
        if not line:
            continue
        kind = _classify_paragraph(line)
        blocks.append(TextBlock(index=len(blocks), kind=kind, text="" if kind == "scene_break" else line))
    return blocks


def apply_validated_replacements(text: str, replacements: Any) -> str:
    """Apply LLM-proposed ``[old, new]`` replacements strictly guarded against hallucinations/deletions."""
    if not text or not isinstance(replacements, list):
        return text
    result = text
    for pair in replacements:
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            continue
        old_s = str(pair[0] or "")
        new_s = str(pair[1] or "")
        if not old_s or not new_s or old_s == new_s:
            continue
        if len(old_s) > 120:
            continue
        max_allowed = max(len(old_s) * 5, len(old_s) + 80)
        if len(new_s) > max_allowed:
            continue
        if old_s not in result:
            continue
        if len(old_s) >= 20 and len(new_s) < max(3, len(old_s) // 3):
            continue
        result = result.replace(old_s, new_s, 1)
    return result


def convert_accents_for_silero(text: str) -> str:
    """Convert Unicode combining acute accents (``а\\u0301``) to Silero ``+`` notation (``+а``)."""
    if not text or "\u0301" not in text:
        return text
    return _COMBINING_ACUTE_RE.sub(r"+\1", text)


def _strip_combining_accents(text: str) -> str:
    return text.replace("\u0301", "") if "\u0301" in text else text


def _extract_director_json(raw: str) -> dict[str, Any]:
    text = (raw or "").strip()
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL | re.IGNORECASE).strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
    try:
        obj = json.loads(text)
        return obj if isinstance(obj, dict) else {}
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", text, flags=re.DOTALL)
        if m:
            try:
                obj = json.loads(m.group(0))
                return obj if isinstance(obj, dict) else {}
            except json.JSONDecodeError:
                pass
    return {}


def _resolve_director_batch_chars(app_settings: Mapping[str, Any]) -> tuple[int, int | None]:
    provider = str(app_settings.get("ai_llm_provider") or "ollama").strip().lower()
    if provider != "ollama":
        return (6000 if provider not in LOCAL_LLM_PROVIDERS else 2800), None
    raw_ctx = str(app_settings.get("ai_llm_num_ctx") or "").strip().lower()
    num_ctx = int(raw_ctx) if (raw_ctx.isdigit() and int(raw_ctx) > 0) else 4096
    if num_ctx <= 2048:
        return 1600, num_ctx
    if num_ctx >= 8192:
        return 4200, num_ctx
    return 2800, num_ctx


def _analyze_blocks_with_llm(
    blocks: list[TextBlock],
    app_settings: Mapping[str, Any],
    *,
    lang: str = "ru",
    cache_path: str | Path | None = None,
    cancel_event: threading.Event | None = None,
) -> dict[int, dict[str, Any]]:
    """Run targeted LLM prosody, role & pronunciation analysis on non-empty blocks with caching."""
    spoken = [b for b in blocks if b.kind != "scene_break" and b.text.strip()]
    if not spoken:
        return {}

    provider = str(app_settings.get("ai_llm_provider") or "ollama").strip().lower()
    model = str(app_settings.get("ai_llm_model") or "").strip()
    batch_limit, eff_num_ctx = _resolve_director_batch_chars(app_settings)

    batches: list[list[TextBlock]] = []
    cur_batch: list[TextBlock] = []
    cur_chars = 0
    for blk in spoken:
        blen = len(blk.text) + 40
        if cur_batch and (cur_chars + blen > batch_limit or len(cur_batch) >= 18):
            batches.append(cur_batch)
            cur_batch = []
            cur_chars = 0
        cur_batch.append(blk)
        cur_chars += blen
    if cur_batch:
        batches.append(cur_batch)

    results: dict[int, dict[str, Any]] = {}
    lang_label = "Russian" if (lang or "ru").lower().startswith("ru") else "English"

    for batch in batches:
        if cancel_event is not None and cancel_event.is_set():
            raise AiCancelledError("TTS LLM text analysis cancelled")

        payload_blocks = [{"id": b.index, "kind": b.kind, "text": b.text} for b in batch]
        batch_hash = hashlib.sha256(
            json.dumps(payload_blocks, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()
        cache_key = AiCache.make_key("tts_director_v2", provider, model, lang_label, batch_hash)

        parsed: dict[str, Any] | None = None
        if cache_path is not None:
            try:
                with AiCache(cache_path) as cache:
                    cached = cache.get_json(cache_key)
                    if isinstance(cached, dict) and isinstance(cached.get("blocks"), list):
                        parsed = cached
            except Exception as e:
                logger.debug("TTS director cache read failed: %s", e)

        if parsed is None:
            user_prompt = (
                f"Book language: {lang_label}\n"
                f"Analyze these blocks for professional audiobook narration:\n"
                f"{json.dumps(payload_blocks, ensure_ascii=False)}"
            )
            try:
                min_timeout = 240.0 if provider in LOCAL_LLM_PROVIDERS else 120.0
                raw = chat_completion(
                    dict(app_settings),
                    [
                        {"role": "system", "content": _SYSTEM_PROMPT_TTS_DIRECTOR},
                        {"role": "user", "content": user_prompt},
                    ],
                    json_mode=True,
                    temperature=0.1,
                    max_tokens=1600,
                    timeout=min_timeout,
                    num_ctx=eff_num_ctx,
                    cancel_event=cancel_event,
                )
                parsed = _extract_director_json(raw)
                if cache_path is not None and isinstance(parsed.get("blocks"), list):
                    try:
                        with AiCache(cache_path) as cache:
                            cache.set(cache_key, "tts_director", parsed)
                    except Exception as e:
                        logger.debug("TTS director cache write failed: %s", e)
            except AiCancelledError:
                raise
            except Exception as e:
                logger.warning("TTS director LLM batch failed; falling back to deterministic mode: %s", e)
                parsed = {}

        for item in parsed.get("blocks") if isinstance(parsed, dict) and isinstance(parsed.get("blocks"), list) else []:
            if not isinstance(item, Mapping):
                continue
            try:
                bid = int(item.get("id", -1))
            except (TypeError, ValueError):
                continue
            if bid < 0:
                continue
            role = str(item.get("role") or "narrator").strip().lower()
            if role not in _VALID_ROLES:
                role = "narrator"
            emo = str(item.get("emotion") or "neutral").strip().lower()
            if emo not in _VALID_EMOTIONS:
                emo = "neutral"
            pace = str(item.get("pace") or "normal").strip().lower()
            if pace not in _VALID_PACES:
                pace = "normal"
            try:
                pause_ms = max(150, min(2000, int(item.get("pause_ms") or 350)))
            except (TypeError, ValueError):
                pause_ms = 350
            results[bid] = {
                "role": role,
                "emotion": emo,
                "pace": pace,
                "pause_ms": pause_ms,
                "replacements": item.get("replacements") if isinstance(item.get("replacements"), list) else [],
            }

    return results


def _build_qwen_instruct(emotion: str, pace: str, *, is_ru: bool, base_instruct: str = "") -> str:
    table = _QWEN_INSTRUCT_RU if is_ru else _QWEN_INSTRUCT_EN
    desc = table.get(emotion, table["neutral"])
    if pace == "slow":
        desc += ", чуть медленнее" if is_ru else ", slightly slower"
    elif pace == "fast":
        desc += ", чуть быстрее" if is_ru else ", slightly faster"
    if base_instruct.strip():
        return f"{base_instruct.strip()}. {desc}"
    return desc


def recompute_segment_prosody(
    seg: DirectedSegment,
    *,
    engine: str,
    is_ru: bool = True,
    base_instruct: str = "",
    role_voices: Mapping[str, str] | None = None,
    role_profiles: Mapping[str, str] | None = None,
) -> DirectedSegment:
    """Recompute engine-adapted prosody & role voice/profile overrides after manual script edits."""
    eng = (engine or "kokoro").strip().lower()
    role = seg.role if seg.role in _VALID_ROLES else "narrator"
    emotion = seg.emotion if seg.emotion in _VALID_EMOTIONS else "neutral"
    pace = seg.pace if seg.pace in _VALID_PACES else "normal"
    pause_ms = max(0, min(3000, int(seg.pause_after_ms)))

    seg_instruct = ""
    seg_exag: float | None = None
    seg_cfg: float | None = None
    if eng == "qwen3_tts":
        seg_instruct = _build_qwen_instruct(emotion, pace, is_ru=is_ru, base_instruct=base_instruct)
    elif eng == "chatterbox":
        seg_exag = _CHATTERBOX_EMOTION_EXAG.get(emotion, 0.45)
        seg_cfg = _CHATTERBOX_PACE_CFG.get(pace, 0.50)

    r_voices = role_voices or {}
    r_profiles = role_profiles or {}
    voice_ovr = str(r_voices.get(role) or "").strip()
    prof_slug = str(r_profiles.get(role) or "").strip()

    return DirectedSegment(
        text=seg.text,
        kind=seg.kind,
        role=role,
        emotion=emotion,
        pace=pace,
        pause_after_ms=pause_ms,
        instruct=seg_instruct,
        exaggeration=seg_exag,
        cfg_weight=seg_cfg,
        speed_factor=_PACE_SPEED_FACTOR.get(pace, 1.0),
        voice_override=voice_ovr,
        profile_slug=prof_slug,
    )


def prepare_directed_chapter_segments(
    blocks: list[TextBlock],
    *,
    engine: str,
    app_settings: Mapping[str, Any] | None = None,
    lang: str = "ru",
    normalize_ru: bool = True,
    use_ruaccent: bool = False,
    use_llm: bool = True,
    base_instruct: str = "",
    role_voices: Mapping[str, str] | None = None,
    role_profiles: Mapping[str, str] | None = None,
    cache_path: str | Path | None = None,
    cancel_event: threading.Event | None = None,
) -> list[DirectedSegment]:
    """Run the full Professional preparation pipeline on a chapter's blocks and return engine-ready segments."""
    from core.ai.tts import (
        DEFAULT_TTS_CHUNK_CHARS,
        normalize_russian_text_for_tts,
        split_text_for_tts,
    )

    cfg = dict(app_settings or {})
    eng = (engine or "kokoro").strip().lower()
    is_ru = (lang or "ru").strip().lower().startswith("ru")
    max_chars = DEFAULT_TTS_CHUNK_CHARS.get(eng, 900)

    eff_role_voices = {
        "male": str((role_voices or {}).get("male") or cfg.get("ai_tts_role_male_voice") or "").strip(),
        "female": str((role_voices or {}).get("female") or cfg.get("ai_tts_role_female_voice") or "").strip(),
    }
    eff_role_profiles = {
        "male": str((role_profiles or {}).get("male") or cfg.get("ai_tts_role_male_profile") or "").strip(),
        "female": str((role_profiles or {}).get("female") or cfg.get("ai_tts_role_female_profile") or "").strip(),
    }

    # Stage 1: Deterministic baseline normalization per block
    norm_blocks: list[TextBlock] = []
    for blk in blocks:
        if blk.kind == "scene_break":
            norm_blocks.append(blk)
            continue
        txt = blk.text
        if is_ru and normalize_ru:
            txt = normalize_russian_text_for_tts(txt, apply_ruaccent=False)
        if txt:
            norm_blocks.append(TextBlock(index=blk.index, kind=blk.kind, text=txt))

    # Stage 2: Targeted LLM prosody, role & pronunciation analysis
    llm_annotations: dict[int, dict[str, Any]] = {}
    if use_llm and get_llm_status(cfg).ready:
        llm_annotations = _analyze_blocks_with_llm(
            norm_blocks,
            cfg,
            lang=lang,
            cache_path=cache_path,
            cancel_event=cancel_event,
        )

    # Stage 3, 4 & 5: Validated replacements, phonetics, chunking & engine adaptation
    segments: list[DirectedSegment] = []
    for blk in norm_blocks:
        if blk.kind == "scene_break":
            if segments:
                prev = segments[-1]
                segments[-1] = DirectedSegment(
                    text=prev.text,
                    kind=prev.kind,
                    role=prev.role,
                    emotion=prev.emotion,
                    pace=prev.pace,
                    pause_after_ms=max(prev.pause_after_ms, _DEFAULT_BLOCK_PAUSE_MS["scene_break"]),
                    instruct=prev.instruct,
                    exaggeration=prev.exaggeration,
                    cfg_weight=prev.cfg_weight,
                    speed_factor=prev.speed_factor,
                    voice_override=prev.voice_override,
                    profile_slug=prev.profile_slug,
                )
            continue

        ann = llm_annotations.get(blk.index)
        txt = blk.text
        if ann and ann.get("replacements"):
            txt = apply_validated_replacements(txt, ann["replacements"])

        if is_ru and normalize_ru and use_ruaccent:
            txt = normalize_russian_text_for_tts(txt, apply_ruaccent=True)

        if eng == "silero":
            txt = convert_accents_for_silero(txt)
        elif eng not in ("f5_tts", "qwen3_tts", "xtts_v2"):
            txt = _strip_combining_accents(txt)

        role = (ann or {}).get("role") or "narrator"
        if blk.kind in ("heading", "epigraph", "poem"):
            role = "narrator"
        emotion = (ann or {}).get("emotion") or ("calm" if blk.kind in ("heading", "epigraph") else "neutral")
        pace = (ann or {}).get("pace") or ("slow" if blk.kind in ("heading", "epigraph", "poem") else "normal")
        default_pause = _DEFAULT_BLOCK_PAUSE_MS.get(blk.kind, 350)
        pause_after = max(default_pause, int((ann or {}).get("pause_ms") or default_pause)) if blk.kind in (
            "heading",
            "epigraph",
        ) else int((ann or {}).get("pause_ms") or default_pause)
        pause_after = max(150, min(2000, pause_after))

        parts = split_text_for_tts(txt, max_chars=max_chars)
        for p_idx, part in enumerate(parts):
            is_last_part = p_idx == len(parts) - 1
            raw_seg = DirectedSegment(
                text=part,
                kind=blk.kind,
                role=role,
                emotion=emotion,
                pace=pace,
                pause_after_ms=pause_after if is_last_part else 220,
            )
            segments.append(
                recompute_segment_prosody(
                    raw_seg,
                    engine=eng,
                    is_ru=is_ru,
                    base_instruct=base_instruct,
                    role_voices=eff_role_voices,
                    role_profiles=eff_role_profiles,
                )
            )

    return segments
