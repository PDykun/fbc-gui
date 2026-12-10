"""Multi-stage "Professional" audiobook text preparation & LLM prosody director.

Pure-Python headless module (zero PyQt6 imports) implementing a hybrid pipeline:
  1. Structural FB2 block extraction (headings, epigraphs, poems, dialogues, scene breaks).
  2. Deterministic baseline normalization (abbreviations, typography, Roman numerals).
  3. Targeted LLM analysis via the user's configured LLM (contextual number/date cases,
     homograph disambiguation, dialogue roles narrator/male/female with optional cached
     X-Ray character hints, emotion/pace/pause direction — strictly JSON annotations,
     never free-form rewriting of the author's prose, cached in ``ai_cache.sqlite``).
  4. Text-preservation guardrail validator rejecting unsafe or hallucinated replacements
     and protecting LLM homograph accents from ``RUAccent`` overwrite.
  5. Smart prosody-aware chunking (preserving poetry lines/stanzas & speaker-change pauses)
     and engine-specific adaptation (Qwen3-TTS ``instruct``, Chatterbox
     ``exaggeration``/``cfg_weight``, Silero ``+`` stress marks, multi-voice role mapping
     via voice IDs or ``VoiceProfile`` slugs, JSON script persistence, and variable pauses).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import threading
import xml.etree.ElementTree as ET
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from core.ai.cache import AiCache
from core.ai.capabilities import get_llm_status
from core.ai.client import LOCAL_LLM_PROVIDERS, chat_completion
from core.ai.http import AiCancelledError
from core.fb2.xml_io import _local_tag, _parse_fb2_root
from core.fs_utils import atomic_replace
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
    "get_book_scripts_dir",
    "load_cached_xray_characters",
    "load_directed_script",
    "prepare_directed_chapter_segments",
    "recompute_segment_prosody",
    "save_directed_script",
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
    "heading": 1500,
    "scene_break": 1200,
    "epigraph": 750,
    "poem": 500,
    "dialogue": 450,
    "narration": 350,
}

_TERMINAL_PUNCT_CHARS = frozenset(".!?…,:;—–-")
_CLOSING_WRAP_CHARS = frozenset("\"'»”’)]")

_POEM_LINE_PAUSE_MS = 280
_POEM_STANZA_PAUSE_MS = 550
_SPEAKER_CHANGE_PAUSE_MS = 650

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
_ACCENTED_WORD_RE = re.compile(r"[А-Яа-яЁёA-Za-z-]*\u0301[А-Яа-яЁёA-Za-z\u0301-]*")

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

    def to_dict(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "kind": self.kind,
            "role": self.role,
            "emotion": self.emotion,
            "pace": self.pace,
            "pause_after_ms": int(self.pause_after_ms),
            "instruct": self.instruct,
            "exaggeration": self.exaggeration,
            "cfg_weight": self.cfg_weight,
            "speed_factor": float(self.speed_factor),
            "voice_override": self.voice_override,
            "profile_slug": self.profile_slug,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> DirectedSegment:
        role = str(data.get("role") or "narrator").strip().lower()
        if role not in _VALID_ROLES:
            role = "narrator"
        emotion = str(data.get("emotion") or "neutral").strip().lower()
        if emotion not in _VALID_EMOTIONS:
            emotion = "neutral"
        pace = str(data.get("pace") or "normal").strip().lower()
        if pace not in _VALID_PACES:
            pace = "normal"
        try:
            pause_ms = max(0, min(3000, int(data.get("pause_after_ms", 350))))
        except (TypeError, ValueError):
            pause_ms = 350
        exag_raw = data.get("exaggeration")
        exag = float(exag_raw) if exag_raw is not None else None
        cfg_raw = data.get("cfg_weight")
        cfg_w = float(cfg_raw) if cfg_raw is not None else None
        try:
            sf = max(0.5, min(2.0, float(data.get("speed_factor", 1.0))))
        except (TypeError, ValueError):
            sf = 1.0
        return cls(
            text=str(data.get("text") or ""),
            kind=str(data.get("kind") or "narration"),
            role=role,
            emotion=emotion,
            pace=pace,
            pause_after_ms=pause_ms,
            instruct=str(data.get("instruct") or ""),
            exaggeration=exag,
            cfg_weight=cfg_w,
            speed_factor=sf,
            voice_override=str(data.get("voice_override") or ""),
            profile_slug=str(data.get("profile_slug") or ""),
        )


def get_book_scripts_dir(resume_dir: str | Path, xml_bytes: bytes) -> Path:
    """Return a stable directory for persisted chapter script JSONs for a given FB2 book."""
    book_hash = hashlib.sha256(xml_bytes or b"").hexdigest()[:16]
    return Path(resume_dir) / f"scripts_{book_hash}"


def save_directed_script(path: str | Path, segments: Sequence[DirectedSegment]) -> Path:
    """Atomically persist a chapter's ``DirectedSegment`` list as JSON."""
    dest = Path(path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema": 1,
        "segments": [seg.to_dict() for seg in segments if seg.text.strip()],
    }
    fd, tmp_name = tempfile.mkstemp(prefix=".fbc_script_", suffix=".tmp", dir=str(dest.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
        atomic_replace(tmp_name, dest)
    except Exception:
        try:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return dest


def load_directed_script(path: str | Path) -> list[DirectedSegment]:
    """Load a persisted chapter script JSON, returning ``[]`` if missing or invalid."""
    src = Path(path)
    if not src.is_file():
        return []
    try:
        raw = json.loads(src.read_text(encoding="utf-8"))
    except Exception as e:
        logger.debug("Failed to read persisted TTS script %s: %s", src, e)
        return []
    items = raw.get("segments") if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])
    if not isinstance(items, list):
        return []
    out: list[DirectedSegment] = []
    for item in items:
        if isinstance(item, Mapping):
            seg = DirectedSegment.from_dict(item)
            if seg.text.strip():
                out.append(seg)
    return out


def load_cached_xray_characters(
    cache_path: str | Path | None,
    *,
    xml_bytes: bytes | None = None,
    book_title: str = "",
    max_characters: int = 30,
) -> list[str]:
    """Look up cached X-Ray character names for a book in ``ai_cache.sqlite`` (best-effort, zero LLM calls)."""
    if cache_path is None:
        return []
    db_file = Path(cache_path)
    if not db_file.is_file():
        return []

    target_hash = hashlib.sha256(xml_bytes).hexdigest()[:24] if xml_bytes else ""
    target_title = re.sub(r"\s+", " ", (book_title or "").strip()).lower()
    if not target_hash and not target_title:
        return []

    try:
        with AiCache(str(db_file)) as cache:
            records = cache.list_by_kind("xray", limit=40)
    except Exception as e:
        logger.debug("X-Ray character lookup failed: %s", e)
        return []

    matched_payload: dict[str, Any] | None = None
    fallback_payload: dict[str, Any] | None = None
    for rec in records:
        meta = rec.get("meta") if isinstance(rec.get("meta"), Mapping) else {}
        meta_hash = str(meta.get("book_hash") or "").strip()
        meta_title = re.sub(r"\s+", " ", str(meta.get("title") or "").strip()).lower()
        try:
            payload = json.loads(rec["payload"].decode("utf-8"))
        except Exception:
            continue
        if not isinstance(payload, dict) or not isinstance(payload.get("entities"), list):
            continue
        if target_hash and meta_hash and meta_hash == target_hash:
            matched_payload = payload
            break
        payload_title = re.sub(r"\s+", " ", str(payload.get("book_title") or "").strip()).lower()
        if target_title and (meta_title == target_title or payload_title == target_title) and fallback_payload is None:
            fallback_payload = payload

    chosen = matched_payload or fallback_payload
    if not chosen:
        return []

    names: list[str] = []
    seen: set[str] = set()
    for ent in chosen.get("entities", []):
        if not isinstance(ent, Mapping):
            continue
        if str(ent.get("category") or "").strip().lower() != "character":
            continue
        name = re.sub(r"\s+", " ", str(ent.get("name") or "").strip())
        if name and name.lower() not in seen:
            seen.add(name.lower())
            names.append(name)
            if len(names) >= max_characters:
                break
    return names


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
                stanza_els = [c for c in ch if _local_tag(c) == "stanza"]
                if stanza_els:
                    stanzas: list[str] = []
                    for st in stanza_els:
                        v_lines = [_plain_text(v) for v in st if _local_tag(v) == "v" and _plain_text(v)]
                        if v_lines:
                            stanzas.append("\n".join(v_lines))
                    txt = "\n\n".join(stanzas)
                else:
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


def _pad_terminal_punctuation(text: str) -> str:
    """Ensure F5-TTS / XTTS v2 chunks end with terminal punctuation to prevent tail syllable clipping."""
    s = (text or "").strip()
    if not s:
        return s
    core = s.rstrip("".join(_CLOSING_WRAP_CHARS))
    if not core:
        return s
    if core[-1] in _TERMINAL_PUNCT_CHARS:
        return s
    return f"{s}."


def _apply_ruaccent_preserving_llm_accents(text: str) -> str:
    """Run ``RUAccent`` while shielding words that already carry LLM-disambiguated ``\\u0301`` marks."""
    from core.ai.tts import normalize_russian_text_for_tts

    if not text:
        return ""
    if "\u0301" not in text:
        return normalize_russian_text_for_tts(text, apply_ruaccent=True)

    protected: list[tuple[str, str]] = []

    def _shield(match: re.Match[str]) -> str:
        token = f"XFBCA{len(protected)}X"
        protected.append((token, match.group(0)))
        return token

    shielded = _ACCENTED_WORD_RE.sub(_shield, text)
    accented = normalize_russian_text_for_tts(shielded, apply_ruaccent=True)
    for token, original_word in protected:
        accented = accented.replace(token, original_word, 1)
    return accented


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
    known_characters: Sequence[str] | None = None,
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

    clean_chars = [str(c).strip() for c in (known_characters or ()) if str(c).strip()][:30]
    chars_key = hashlib.sha256(",".join(clean_chars).encode("utf-8")).hexdigest()[:12] if clean_chars else ""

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
        cache_key = (
            AiCache.make_key("tts_director_v2", provider, model, lang_label, batch_hash, chars_key)
            if chars_key
            else AiCache.make_key("tts_director_v2", provider, model, lang_label, batch_hash)
        )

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
            char_hint_line = (
                f"Known characters in this book (use to disambiguate male/female dialogue roles): {', '.join(clean_chars)}\n"
                if clean_chars
                else ""
            )
            user_prompt = (
                f"Book language: {lang_label}\n"
                f"{char_hint_line}"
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


def _split_poem_parts(text: str, *, max_chars: int, final_pause_ms: int) -> list[tuple[str, int]]:
    """Split poem text preserving individual lines and stanzas with natural poetic pauses."""
    from core.ai.tts import split_text_for_tts

    raw_stanzas = [s.strip() for s in re.split(r"\n{2,}", text.replace("\r\n", "\n")) if s.strip()]
    if not raw_stanzas:
        return []
    out: list[tuple[str, int]] = []
    for s_idx, stanza in enumerate(raw_stanzas):
        is_last_stanza = s_idx == len(raw_stanzas) - 1
        lines = [ln.strip() for ln in stanza.split("\n") if ln.strip()]
        for l_idx, line in enumerate(lines):
            is_last_line_in_stanza = l_idx == len(lines) - 1
            sub_parts = [line] if len(line) <= max_chars else split_text_for_tts(line, max_chars=max_chars)
            for sp_idx, sp in enumerate(sub_parts):
                is_last_sub = sp_idx == len(sub_parts) - 1
                if not is_last_sub:
                    pause = 200
                elif is_last_line_in_stanza and is_last_stanza:
                    pause = final_pause_ms
                elif is_last_line_in_stanza:
                    pause = max(_POEM_STANZA_PAUSE_MS, _POEM_LINE_PAUSE_MS)
                else:
                    pause = _POEM_LINE_PAUSE_MS
                out.append((sp, pause))
    return out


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
    known_characters: Sequence[str] | None = None,
    cache_path: str | Path | None = None,
    cancel_event: threading.Event | None = None,
) -> list[DirectedSegment]:
    """Run the full Professional preparation pipeline on a chapter's blocks and return engine-ready segments."""
    from core.ai.tts import (
        DEFAULT_TTS_CHUNK_CHARS,
        convert_plus_accents_to_combining,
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
            known_characters=known_characters,
            cache_path=cache_path,
            cancel_event=cancel_event,
        )

    # Stage 3, 4 & 5: Validated replacements, phonetics, chunking & engine adaptation
    segments: list[DirectedSegment] = []
    for blk in norm_blocks:
        if blk.kind == "scene_break":
            if segments:
                prev = segments[-1]
                segments[-1] = replace(
                    prev,
                    pause_after_ms=max(prev.pause_after_ms, _DEFAULT_BLOCK_PAUSE_MS["scene_break"]),
                )
            continue

        ann = llm_annotations.get(blk.index)
        txt = blk.text
        if ann and ann.get("replacements"):
            txt = apply_validated_replacements(txt, ann["replacements"])

        if is_ru and normalize_ru and use_ruaccent:
            txt = _apply_ruaccent_preserving_llm_accents(txt)

        if eng in ("silero", "f5_tts"):
            txt = convert_accents_for_silero(txt)
        elif eng in ("qwen3_tts", "xtts_v2"):
            txt = convert_plus_accents_to_combining(txt)
        else:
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
            "poem",
        ) else int((ann or {}).get("pause_ms") or default_pause)
        pause_after = max(150, min(2000, pause_after))

        if blk.kind == "poem":
            part_pairs = _split_poem_parts(txt, max_chars=max_chars, final_pause_ms=pause_after)
        else:
            raw_parts = split_text_for_tts(txt, max_chars=max_chars)
            part_pairs = [
                (part, pause_after if p_idx == len(raw_parts) - 1 else 220)
                for p_idx, part in enumerate(raw_parts)
            ]

        for part, part_pause in part_pairs:
            if eng in ("f5_tts", "xtts_v2"):
                part = _pad_terminal_punctuation(part)
            raw_seg = DirectedSegment(
                text=part,
                kind=blk.kind,
                role=role,
                emotion=emotion,
                pace=pace,
                pause_after_ms=part_pause,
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

    # Speaker-change pause: add breathing room whenever active voice role switches
    for i in range(len(segments) - 1):
        if segments[i].role != segments[i + 1].role and segments[i].pause_after_ms < _SPEAKER_CHANGE_PAUSE_MS:
            segments[i] = replace(segments[i], pause_after_ms=_SPEAKER_CHANGE_PAUSE_MS)

    return segments
