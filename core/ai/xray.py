"""Spoiler-free X-Ray glossary & Word Wise generator for FBC GUI.

Pure-Python module (zero PyQt6 imports) safe for both GUI workers and Headless CLI.
Supports local/cloud LLMs via ``core.ai.client.chat_completion`` with deterministic
offline fallbacks, ``AiCache`` caching, idempotent FB2 glossary section injection
(for EPUB/KEPUB/AZW3/KFX/PDF), and Kindle ``XRAY.entities.<ASIN>.asc`` SQLite export.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import tempfile
import threading
import xml.etree.ElementTree as ET
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from core.ai.cache import AiCache
from core.ai.client import (
    ENV_LLM_API_KEY,
    LOCAL_LLM_PROVIDERS,
    chat_completion,
    resolve_ai_secret,
)
from core.ai.http import AiCancelledError
from core.fb2.xml_io import (
    _find_title_info,
    _get_root_ns_uri,
    _local_tag,
    _parse_fb2_root,
    _qtag,
    serialize_fb2_root,
)
from core.logger import get_logger

logger = get_logger("ai_xray")

__all__ = [
    "ChapterChunk",
    "WordWiseHint",
    "WordWiseResult",
    "XRayEntity",
    "XRayError",
    "XRayGlossary",
    "export_kindle_xray_sqlite",
    "extract_fb2_chapters",
    "generate_wordwise_hints",
    "generate_xray_glossary",
    "inject_xray_and_wordwise_into_fb2",
]

XRAY_SECTION_ID = "fbc-xray-glossary"
WORDWISE_SECTION_ID = "fbc-wordwise-glossary"

_VALID_CATEGORIES = frozenset({"character", "location", "term"})

_COMMON_STOPWORDS = frozenset({
    # English common words (top function/frequent words)
    "the", "and", "that", "have", "for", "not", "with", "you", "this", "but", "his", "from",
    "they", "say", "her", "she", "will", "one", "all", "would", "there", "their", "what",
    "about", "which", "when", "make", "can", "like", "time", "just", "him", "know", "take",
    "people", "into", "year", "your", "good", "some", "could", "them", "see", "other", "than",
    "then", "now", "look", "only", "come", "its", "over", "think", "also", "back", "after",
    "work", "first", "well", "even", "want", "because", "these", "give", "most", "before",
    "being", "between", "through", "where", "while", "should", "still", "never", "under",
    "around", "without", "again", "against", "something", "nothing", "everything", "another",
    "already", "always", "almost", "thought", "looked", "turned", "walked", "seemed", "asked",
    "called", "started", "wanted", "needed", "moment", "little", "behind", "inside",
    "outside", "morning", "evening", "night", "chapter", "prologue", "epilogue", "part", "book",
    # Russian common words
    "что", "как", "это", "все", "она", "так", "его", "только", "мне", "было", "вот", "меня",
    "еще", "ещё", "нет", "очень", "когда", "даже", "чтобы", "если", "уже", "или", "быть",
    "был", "была", "были", "тебя", "себя", "свой", "свои", "своих", "своего", "который",
    "которая", "которые", "которого", "потом", "потому", "здесь", "там", "теперь", "тогда",
    "после", "перед", "между", "через", "всегда", "никогда", "ничего", "нечего", "можно",
    "нужно", "надо", "сказал", "сказала", "говорил", "спросил", "ответил", "подумал",
    "глава", "часть", "пролог", "эпилог", "книга", "однако", "впрочем", "конечно", "словно",
    "будто", "почти", "вдруг", "снова", "опять", "сейчас", "просто", "совсем", "вообще",
    "именно", "каждый", "другой", "другие", "первый", "второй", "время", "жизнь", "человек",
    "людей", "голову", "глаза", "руки", "слово", "слова", "дело", "место", "день", "ночь",
})

_NON_NAME_PREFIXES = frozenset({
    "глава", "часть", "книга", "том", "пролог", "эпилог", "раздел", "примечание",
    "chapter", "part", "book", "volume", "prologue", "epilogue", "section", "note",
    "однако", "потом", "теперь", "тогда", "когда", "если", "хотя", "после", "перед",
    "через", "вдруг", "снова", "опять", "почему", "зачем", "откуда", "неужели",
    "however", "suddenly", "meanwhile", "finally", "perhaps", "maybe", "although",
    "because", "before", "after", "during", "inside", "outside", "without", "within",
})

_WORD_RE = re.compile(r"\b[A-Za-zА-Яа-яЁё][A-Za-zА-Яа-яЁё'’-]{2,}\b")
_PROPER_TOKEN = r"[A-ZА-ЯЁ][a-zа-яё'’-]{2,}(?:-[A-ZА-ЯЁ][a-zа-яё'’-]{2,})?"
_PROPER_PHRASE_RE = re.compile(
    rf"(?<=[a-zа-яё,;:\-—«\"(]\s)({_PROPER_TOKEN}(?:\s+{_PROPER_TOKEN}){{0,2}})"
)

_XRAY_CHUNK_CHARS = 9000
_XRAY_LOCAL_CHUNK_CHARS = 3000
_XRAY_CHUNK_OVERLAP = 300
_XRAY_MAX_CHUNKS = 80
_XRAY_REDUCE_BATCH_SIZE = 50
_XRAY_LOCAL_REDUCE_BATCH_SIZE = 25

_SYSTEM_PROMPT_XRAY_MAP = (
    "You are a literary analyst building a structured Kindle X-Ray index from a book fragment. "
    "Extract the most important characters, locations, and world-building terms/organizations mentioned in this fragment.\n"
    "RULES:\n"
    "1. Canonical name & nominative case: ALWAYS write `name` in the nominative case (именительный падеж for Russian: "
    "'Ромашка', NEVER 'Ромашку'; 'Догева', NEVER 'Догевы'). Use the fullest known form from the text, keeping titles, "
    "surnames, hyphens, and apostrophes intact (e.g., 'Магистр Данияр', 'Вольха Редная', \"Арр'акктур\").\n"
    "2. Aliases: Put all alternative names, titles, nicknames, or roles referring to the SAME entity in this fragment "
    "into `aliases` (nominative case) instead of creating duplicate entries (e.g., if 'Магистр Данияр' is called "
    "'Учитель' or 'Магистр', put them in `aliases`).\n"
    "3. Category: Strictly distinguish `character` (people, sentient beings, named animals/mounts), "
    "`location` (cities, valleys, countries, schools, buildings), and `term` (magic, organizations, artifacts, species, ranks).\n"
    "4. Fact (NO QUOTES OR DIALOGUE): Write 1 concise encyclopedic sentence in third person describing WHO or WHAT "
    "the entity is and their role/relation based strictly on this fragment. NEVER copy book sentences or dialogue lines.\n"
    "EXAMPLE (BAD — never do this): {\"name\": \"Учителя\", \"fact\": \"«Почерк у моего Учителя — для секретных документов...»\"}\n"
    "EXAMPLE (GOOD): {\"name\": \"Магистр Стармин\", \"category\": \"character\", "
    "\"aliases\": [\"Учитель\", \"Магистр\", \"Стармин\"], "
    "\"fact\": \"Преподаватель и научный руководитель Вольхи Редной в Высшей Школе Чародеев.\"}\n"
    "Respond with valid JSON ONLY: "
    '{"entities": [{"name": "...", "category": "character|location|term", "aliases": ["..."], "fact": "..."}]}. '
    "Return at most 10 most notable entities for this fragment."
)

_SYSTEM_PROMPT_XRAY_REDUCE = (
    "You are a senior book editor compiling the final, strictly spoiler-free Kindle X-Ray glossary. "
    "You receive raw extracted entity candidates with their earliest chapter numbers, aliases, and introductory facts.\n"
    "YOUR TASKS:\n"
    "1. Entity Resolution (MERGE duplicates): If two or more candidates refer to the SAME character, location, or term "
    "(including titles, roles, nicknames, short names, or inflected forms — e.g., 'Магистр', 'Стармин', 'Учитель', 'Учителя' "
    "referring to the same person, or 'Повелитель' and \"Арр'акктур\"), MERGE them into ONE entry. "
    "Choose the fullest, clearest canonical name in nominative case as `name`, place meaningful alternative names/titles "
    "in `aliases` (nominative case, excluding bare grammatical inflections), and set `first_chapter` to the MINIMUM "
    "first_chapter among merged candidates.\n"
    "2. Clean & classify: Fix misclassified categories (e.g., valleys/cities/schools are `location`, not `character`). "
    "Drop broken fragments, generic common words, or insignificant one-off mentions.\n"
    "3. Spoiler-free encyclopedic summary: Write 1-2 crisp sentences (max 30 words) in the requested output language "
    "explaining who/what the entity is, their role, and relation to main characters, using ONLY the provided introductory facts. "
    "NEVER copy raw dialogue or book quotes, and NEVER reveal later plot twists.\n"
    "Respond with valid JSON ONLY: "
    '{"entities": [{"name": "...", "category": "character|location|term", "first_chapter": 1, "aliases": ["..."], "summary": "..."}]}'
)

_WORDWISE_MAX_CHUNKS = 40

_SYSTEM_PROMPT_WORDWISE = (
    "You are an expert literary lexicographer creating Kindle Word Wise reading hints from a book fragment.\n"
    "WHAT TO SELECT (strictly high-value unfamiliar words ONLY):\n"
    "- Archaic, historical, or obsolete words (устаревшие слова, историзмы: e.g., 'аршин', 'челобитная', 'денщик').\n"
    "- Genuinely rare literary, scholarly, or specialized domain terms (e.g., 'астролябия', 'палимпсест', 'констелляция', 'perspicacious').\n"
    "- Uncommon foreign loanwords, dialectal terms, or professional jargon.\n"
    "- Author-invented neologisms, magic/sci-fi/world-building terms whose meaning needs clarification.\n"
    "- If source_language != target_language: also include challenging non-everyday vocabulary (B2+ for medium, C1-C2/rare for advanced).\n"
    "STRICT EXCLUSIONS (NEVER include these):\n"
    "- NEVER select ordinary everyday words just because they are long or appear once in the book "
    "(e.g., NEVER 'останавливаться', 'приостановился', 'прислушивался', 'перевернуться', 'нерешительный', 'африканский', 'зажмуривался').\n"
    "- NEVER select proper names of people, characters, cities, or countries (those belong to X-Ray).\n"
    "- If the fragment contains only ordinary everyday vocabulary, return {\"hints\": []}.\n"
    "OUTPUT RULES:\n"
    "1. `word`: exact lowercase word as it appears in the fragment.\n"
    "2. `lemma`: dictionary base form (infinitive for verbs, nominative singular for nouns/adjectives).\n"
    "3. `hint`: a crisp dictionary definition, synonym, or translation in the requested target language (3 to 12 words). "
    "For author-invented terms, briefly explain what it means in the book's context. "
    "CRITICAL: NEVER copy a sentence or quote from the book into `hint`!\n"
    "EXAMPLE (BAD — never do this): {\"word\": \"перевернулось\", \"lemma\": \"перевернулось\", \"hint\": \"У приятеля аж все перевернулось внутри.\"}\n"
    "EXAMPLE (GOOD): {\"word\": \"астролябием\", \"lemma\": \"астролябия\", \"hint\": \"древний астрономический прибор для измерения углов светил\"}\n"
    "EXAMPLE (GOOD): {\"word\": \"констелляцию\", \"lemma\": \"констелляция\", \"hint\": \"взаимное расположение звёзд, созвездие\"}\n"
    "Respond with valid JSON ONLY: "
    '{"hints": [{"word": "...", "lemma": "...", "hint": "..."}]}. '
    "Return at most 8 genuinely rare or unfamiliar words for this fragment."
)


class XRayError(RuntimeError):
    """Raised when X-Ray or Word Wise processing fails."""


@dataclass(frozen=True)
class ChapterChunk:
    """Extracted chapter from an FB2 document."""

    index: int  # 1-based
    title: str
    text: str
    char_offset: int


@dataclass(frozen=True)
class XRayEntity:
    """Single spoiler-free glossary entry."""

    name: str
    category: str = "character"  # character | location | term
    first_chapter: int = 1
    summary: str = ""
    aliases: tuple[str, ...] = ()
    occurrences: int = 1

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["aliases"] = list(self.aliases)
        return d

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> XRayEntity:
        cat = str(data.get("category") or "term").strip().lower()
        if cat not in _VALID_CATEGORIES:
            cat = "term"
        raw_aliases = data.get("aliases") or ()
        aliases = tuple(str(a).strip() for a in raw_aliases if str(a).strip())
        try:
            ch = max(1, int(data.get("first_chapter", 1) or 1))
        except (TypeError, ValueError):
            ch = 1
        try:
            occ = max(1, int(data.get("occurrences", 1) or 1))
        except (TypeError, ValueError):
            occ = 1
        return cls(
            name=str(data.get("name") or "").strip(),
            category=cat,
            first_chapter=ch,
            summary=str(data.get("summary") or "").strip(),
            aliases=aliases,
            occurrences=occ,
        )


@dataclass(frozen=True)
class XRayGlossary:
    """Complete spoiler-free X-Ray glossary for a book."""

    book_title: str
    language: str
    entities: list[XRayEntity]
    chapters_analyzed: int
    used_llm: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "book_title": self.book_title,
            "language": self.language,
            "chapters_analyzed": self.chapters_analyzed,
            "used_llm": self.used_llm,
            "entities": [e.to_dict() for e in self.entities],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> XRayGlossary:
        raw_entities = data.get("entities") or []
        entities = [
            XRayEntity.from_dict(item)
            for item in raw_entities
            if isinstance(item, Mapping) and str(item.get("name") or "").strip()
        ]
        return cls(
            book_title=str(data.get("book_title") or "").strip(),
            language=str(data.get("language") or "ru").strip(),
            entities=entities,
            chapters_analyzed=int(data.get("chapters_analyzed", 0) or 0),
            used_llm=bool(data.get("used_llm", False)),
        )


@dataclass(frozen=True)
class WordWiseHint:
    """Single rare-word hint entry."""

    word: str
    lemma: str
    hint: str
    example: str = ""
    frequency: int = 1

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> WordWiseHint:
        return cls(
            word=str(data.get("word") or "").strip(),
            lemma=str(data.get("lemma") or data.get("word") or "").strip(),
            hint=str(data.get("hint") or "").strip(),
            example=str(data.get("example") or "").strip(),
            frequency=max(1, int(data.get("frequency", 1) or 1)),
        )


@dataclass(frozen=True)
class WordWiseResult:
    """Collection of Word Wise hints for a book."""

    book_title: str
    source_lang: str
    target_lang: str
    hints: list[WordWiseHint]
    used_llm: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "book_title": self.book_title,
            "source_lang": self.source_lang,
            "target_lang": self.target_lang,
            "used_llm": self.used_llm,
            "hints": [h.to_dict() for h in self.hints],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> WordWiseResult:
        raw_hints = data.get("hints") or []
        hints = [
            WordWiseHint.from_dict(item)
            for item in raw_hints
            if isinstance(item, Mapping) and str(item.get("word") or "").strip()
        ]
        return cls(
            book_title=str(data.get("book_title") or "").strip(),
            source_lang=str(data.get("source_lang") or "").strip(),
            target_lang=str(data.get("target_lang") or "ru").strip(),
            hints=hints,
            used_llm=bool(data.get("used_llm", False)),
        )


def _is_llm_ready(app_settings: Mapping[str, Any] | None) -> bool:
    if not isinstance(app_settings, Mapping):
        return False
    if str(app_settings.get("ai_enabled", "false")).strip().lower() != "true":
        return False
    model = str(app_settings.get("ai_llm_model") or "").strip()
    if not model:
        return False
    provider = str(app_settings.get("ai_llm_provider") or "ollama").strip().lower()
    if provider in LOCAL_LLM_PROVIDERS:
        return str(app_settings.get("ai_allow_local_endpoints", "true")).strip().lower() != "false"
    return bool(resolve_ai_secret(dict(app_settings), "ai_llm_api_key", ENV_LLM_API_KEY))


def _explain_llm_unready(app_settings: Mapping[str, Any] | None, lang: str = "ru") -> str:
    is_ru = (lang or "ru").strip().lower().startswith("ru")
    if not isinstance(app_settings, Mapping) or str(app_settings.get("ai_enabled", "false")).strip().lower() != "true":
        return (
            "AI-модули выключены в «Настройки → AI и плагины»."
            if is_ru
            else "AI modules are disabled in Settings → AI & Plugins."
        )
    model = str(app_settings.get("ai_llm_model") or "").strip()
    if not model:
        return (
            "Не указана модель LLM в «Настройки → AI и плагины»."
            if is_ru
            else "LLM model is not configured in Settings → AI & Plugins."
        )
    provider = str(app_settings.get("ai_llm_provider") or "ollama").strip().lower()
    if provider in LOCAL_LLM_PROVIDERS:
        if str(app_settings.get("ai_allow_local_endpoints", "true")).strip().lower() == "false":
            return (
                "Локальные серверы AI запрещены в «Настройки → AI и плагины»."
                if is_ru
                else "Local AI endpoints are disabled in Settings → AI & Plugins."
            )
    elif not resolve_ai_secret(dict(app_settings), "ai_llm_api_key", ENV_LLM_API_KEY):
        return (
            f"Не указан API-ключ для провайдера {provider} в «Настройки → AI и плагины»."
            if is_ru
            else f"Missing API key for provider {provider} in Settings → AI & Plugins."
        )
    return "LLM недоступна." if is_ru else "LLM is not ready."


def _element_plain_text(el: ET.Element) -> str:
    return re.sub(r"\s+", " ", "".join(el.itertext())).strip()


def _find_main_body(root: ET.Element) -> ET.Element | None:
    bodies = [child for child in root if _local_tag(child) == "body"]
    for b in bodies:
        name = str(b.attrib.get("name") or "").strip().lower()
        if name not in ("notes", "comments"):
            return b
    return bodies[0] if bodies else None


def extract_fb2_chapters(xml_bytes: bytes) -> tuple[str, str, list[ChapterChunk]]:
    """Extract ``(book_title, book_lang, chapters)`` from FB2 XML bytes."""
    if not xml_bytes:
        raise XRayError("Empty FB2 content")
    root = _parse_fb2_root(xml_bytes)
    if root is None:
        raise XRayError("Failed to parse FB2 XML")

    book_title = ""
    book_lang = ""
    ti, ns_uri = _find_title_info(root)
    if ti is not None:
        bt = ti.find(_qtag(ns_uri, "book-title"))
        if bt is not None:
            book_title = _element_plain_text(bt)
        lg = ti.find(_qtag(ns_uri, "lang"))
        if lg is not None:
            book_lang = _element_plain_text(lg).lower()

    body = _find_main_body(root)
    if body is None:
        return book_title, book_lang, []

    chapters: list[ChapterChunk] = []
    offset = 0

    def _collect_sections(node: ET.Element, parent_title: str = "") -> None:
        nonlocal offset
        sec_id = str(node.attrib.get("id") or "").strip()
        if sec_id in (XRAY_SECTION_ID, WORDWISE_SECTION_ID):
            return
        child_sections = [
            ch for ch in node
            if _local_tag(ch) == "section"
            and str(ch.attrib.get("id") or "").strip() not in (XRAY_SECTION_ID, WORDWISE_SECTION_ID)
        ]
        own_title = ""
        text_parts: list[str] = []
        for ch in node:
            lt = _local_tag(ch)
            if lt == "title":
                own_title = _element_plain_text(ch)
            elif lt in ("p", "subtitle", "v", "poem", "cite", "epigraph"):
                txt = _element_plain_text(ch)
                if txt:
                    text_parts.append(txt)

        eff_title = own_title or parent_title
        if child_sections:
            if text_parts:
                body_txt = "\n".join(text_parts)
                chapters.append(
                    ChapterChunk(
                        index=len(chapters) + 1,
                        title=eff_title or f"Chapter {len(chapters) + 1}",
                        text=body_txt,
                        char_offset=offset,
                    )
                )
                offset += len(body_txt) + 1
            for sub in child_sections:
                _collect_sections(sub, parent_title=eff_title)
        elif text_parts:
            body_txt = "\n".join(text_parts)
            chapters.append(
                ChapterChunk(
                    index=len(chapters) + 1,
                    title=eff_title or f"Chapter {len(chapters) + 1}",
                    text=body_txt,
                    char_offset=offset,
                )
            )
            offset += len(body_txt) + 1

    top_sections = [ch for ch in body if _local_tag(ch) == "section"]
    if top_sections:
        for sec in top_sections:
            _collect_sections(sec)
    else:
        _collect_sections(body, parent_title=book_title or "Text")

    return book_title, book_lang, chapters


def _extract_json_object(raw: str) -> dict[str, Any]:
    text = (raw or "").strip()
    # Strip <think>...</think> blocks emitted by reasoning models (Qwen3, DeepSeek-R1, etc.)
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL | re.IGNORECASE).strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
    try:
        obj = json.loads(text)
        return obj if isinstance(obj, dict) else {}
    except json.JSONDecodeError:
        pass

    m = re.search(r"\{.*\}", text, flags=re.DOTALL)
    if m:
        try:
            obj = json.loads(m.group(0))
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            pass

    # Salvage complete objects from a truncated JSON array like {"entities": [{...}, {...
    arr_match = re.search(r'"(entities|hints)"\s*:\s*\[', text)
    if arr_match:
        key = arr_match.group(1)
        pos = arr_match.end()
        decoder = json.JSONDecoder()
        items: list[dict[str, Any]] = []
        n = len(text)
        while pos < n:
            while pos < n and text[pos] in " \t\r\n,":
                pos += 1
            if pos >= n or text[pos] != "{":
                break
            try:
                item, next_pos = decoder.raw_decode(text, pos)
            except json.JSONDecodeError:
                break
            if isinstance(item, dict):
                items.append(item)
            pos = next_pos
        if items:
            return {key: items}
    return {}


_XRAY_DEFAULT_OLLAMA_NUM_CTX = 4096


def _resolve_xray_num_ctx(app_settings: Mapping[str, Any] | None, num_ctx: int | None) -> int | None:
    """Resolve Ollama context window for X-Ray / Word Wise (defaults to 4096 when global is auto)."""
    provider = str((app_settings or {}).get("ai_llm_provider") or "ollama").strip().lower()
    if provider != "ollama":
        return None
    if num_ctx is not None and int(num_ctx) > 0:
        return int(num_ctx)
    raw_cfg = str((app_settings or {}).get("ai_llm_num_ctx") or "").strip().lower()
    if raw_cfg.isdigit() and int(raw_cfg) > 0:
        return int(raw_cfg)
    return _XRAY_DEFAULT_OLLAMA_NUM_CTX


def _local_chunk_chars_for_ctx(num_ctx: int | None) -> int:
    if num_ctx is None:
        return _XRAY_LOCAL_CHUNK_CHARS
    if num_ctx <= 2048:
        return 1800
    if num_ctx >= 8192:
        return 5000
    return _XRAY_LOCAL_CHUNK_CHARS


def _call_llm_json(
    app_settings: Mapping[str, Any],
    system_prompt: str,
    user_prompt: str,
    *,
    expected_key: str,
    temperature: float = 0.15,
    max_tokens: int = 1600,
    num_ctx: int | None = None,
    cancel_event: threading.Event | None = None,
) -> dict[str, Any]:
    """Call LLM expecting a JSON object with ``expected_key``; retry once on invalid JSON."""
    provider = str(app_settings.get("ai_llm_provider") or "ollama").strip().lower()
    try:
        cfg_timeout = float(app_settings.get("ai_llm_timeout_sec") or 0)
    except (TypeError, ValueError):
        cfg_timeout = 0.0
    min_timeout = 240.0 if provider in LOCAL_LLM_PROVIDERS else 120.0
    eff_timeout = max(min_timeout, cfg_timeout)

    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]
    raw = chat_completion(
        dict(app_settings),
        messages,
        json_mode=True,
        temperature=temperature,
        max_tokens=max_tokens,
        timeout=eff_timeout,
        num_ctx=num_ctx,
        cancel_event=cancel_event,
    )
    parsed = _extract_json_object(raw)
    if isinstance(parsed.get(expected_key), list):
        return parsed

    # Single retry at lower temperature if the first response had malformed JSON
    raw_retry = chat_completion(
        dict(app_settings),
        messages,
        json_mode=True,
        temperature=min(0.1, temperature),
        max_tokens=max_tokens,
        timeout=eff_timeout,
        num_ctx=num_ctx,
        cancel_event=cancel_event,
    )
    return _extract_json_object(raw_retry)


def _find_first_sentence(text: str, needle: str, max_len: int = 140) -> str:
    idx = text.lower().find(needle.lower())
    if idx < 0:
        return ""
    start = max(0, text.rfind(".", 0, idx) + 1, text.rfind("\n", 0, idx) + 1)
    end_candidates = [
        p
        for p in (
            text.find(".", idx + len(needle)),
            text.find("!", idx),
            text.find("?", idx),
            text.find("\n", idx),
        )
        if p >= 0
    ]
    end = min(end_candidates) + 1 if end_candidates else min(len(text), idx + max_len)
    snippet = re.sub(r"\s+", " ", text[start:end]).strip()
    if len(snippet) > max_len:
        snippet = snippet[: max_len - 1].rsplit(" ", 1)[0].rstrip(" ,;:-") + "…"
    return snippet


_RU_CASE_SUFFIXES = (
    "ами", "ями", "ого", "его", "ому", "ему", "ыми", "ими",
    "ов", "ев", "ёв", "ей", "ам", "ям", "ах", "ях", "ом", "ем", "ой", "ей",
    "а", "я", "у", "ю", "е", "и", "ы", "ь",
)


def _offline_stem_key(phrase: str) -> str:
    """Lightweight inflection-folding key for offline Russian/English deduplication."""
    parts: list[str] = []
    for tok in phrase.lower().split():
        clean = tok.strip(".,;:!?\"'«»()")
        if len(clean) >= 5 and any("а" <= c <= "я" or c == "ё" for c in clean):
            for suf in _RU_CASE_SUFFIXES:
                if clean.endswith(suf) and len(clean) - len(suf) >= 4:
                    clean = clean[: -len(suf)]
                    break
        parts.append(clean)
    return " ".join(parts)


def _extract_entities_offline(
    chapters: list[ChapterChunk],
    *,
    lang: str = "ru",
    max_entities: int = 60,
) -> list[XRayEntity]:
    """Deterministic spoiler-free proper-noun extractor used when LLM is unavailable."""
    group_counts: Counter[str] = Counter()
    group_forms: dict[str, Counter[str]] = {}
    group_first: dict[str, tuple[int, str]] = {}

    for ch in chapters:
        for m in _PROPER_PHRASE_RE.finditer(ch.text):
            cand = m.group(1).strip(" .,;:!?\"'«»()")
            low = cand.lower()
            first_tok = low.split()[0]
            if (
                len(cand) < 3
                or low in _COMMON_STOPWORDS
                or first_tok in _NON_NAME_PREFIXES
                or first_tok in _COMMON_STOPWORDS
            ):
                continue
            key = _offline_stem_key(cand)
            group_counts[key] += 1
            forms = group_forms.setdefault(key, Counter())
            forms[cand] += 1
            if key not in group_first:
                ctx = _find_first_sentence(ch.text, cand, max_len=120)
                group_first[key] = (ch.index, ctx)

    # Require at least 2 occurrences (or 1 if the book is very short)
    min_occ = 2 if sum(len(c.text) for c in chapters) > 1200 else 1
    ranked = [
        (key, cnt)
        for key, cnt in group_counts.most_common(max_entities * 2)
        if cnt >= min_occ
    ][:max_entities]

    entities: list[XRayEntity] = []
    for key, cnt in ranked:
        forms = group_forms[key]
        # Prefer the most frequent surface form (ties broken by shorter/nominative-like form)
        name = sorted(forms.items(), key=lambda kv: (-kv[1], len(kv[0]), kv[0].lower()))[0][0]
        ch_idx, ctx = group_first[key]
        if ctx:
            summary = ctx
        else:
            summary = (
                f"Впервые упоминается в главе {ch_idx}."
                if lang == "ru"
                else f"First introduced in chapter {ch_idx}."
            )
        cat = "character" if " " in name or len(name) <= 14 else "term"
        entities.append(
            XRayEntity(
                name=name,
                category=cat,
                first_chapter=ch_idx,
                summary=summary,
                occurrences=cnt,
            )
        )
    entities.sort(key=lambda e: (e.first_chapter, -e.occurrences, e.name.lower()))
    return entities


@dataclass
class _AnalysisChunk:
    chapter_index: int
    chapter_title: str
    part_index: int
    part_total: int
    text: str


@dataclass
class _RawEntityRecord:
    name: str
    categories: Counter[str] = field(default_factory=Counter)
    first_chapter: int = 1
    aliases: list[str] = field(default_factory=list)
    facts: list[tuple[int, str]] = field(default_factory=list)


def _split_chapter_text(
    text: str,
    *,
    chunk_chars: int = _XRAY_CHUNK_CHARS,
    overlap: int = _XRAY_CHUNK_OVERLAP,
    max_parts: int = 6,
) -> list[str]:
    """Split chapter text into overlapping chunks on paragraph/sentence boundaries."""
    cleaned = (text or "").strip()
    if len(cleaned) < 40:
        return []
    if len(cleaned) <= chunk_chars:
        return [cleaned]

    parts: list[str] = []
    n = len(cleaned)
    start = 0
    while start < n and len(parts) < max_parts:
        end = min(n, start + chunk_chars)
        if end < n:
            # Prefer paragraph break, then sentence end, then whitespace
            cut = cleaned.rfind("\n", start + chunk_chars // 2, end)
            if cut < 0:
                cut = max(
                    cleaned.rfind(". ", start + chunk_chars // 2, end),
                    cleaned.rfind("! ", start + chunk_chars // 2, end),
                    cleaned.rfind("? ", start + chunk_chars // 2, end),
                )
                if cut >= 0:
                    cut += 1
            if cut < 0:
                cut = cleaned.rfind(" ", start + chunk_chars // 2, end)
            if cut > start:
                end = cut
        chunk = cleaned[start:end].strip()
        if len(chunk) >= 40:
            parts.append(chunk)
        if end >= n:
            break
        start = max(end - overlap, start + 1)
    return parts


def _build_analysis_chunks(
    chapters: list[ChapterChunk],
    *,
    chunk_chars: int = _XRAY_CHUNK_CHARS,
    overlap: int = _XRAY_CHUNK_OVERLAP,
    max_total_chunks: int = _XRAY_MAX_CHUNKS,
) -> list[_AnalysisChunk]:
    """Build ordered list of chapter chunks for Stage 1 extraction."""
    result: list[_AnalysisChunk] = []
    for ch in chapters:
        parts = _split_chapter_text(ch.text, chunk_chars=chunk_chars, overlap=overlap)
        total_parts = len(parts)
        for p_idx, p_txt in enumerate(parts, start=1):
            result.append(
                _AnalysisChunk(
                    chapter_index=ch.index,
                    chapter_title=ch.title,
                    part_index=p_idx,
                    part_total=total_parts,
                    text=p_txt,
                )
            )
            if len(result) >= max_total_chunks:
                return result
    return result


def _merge_raw_mention(
    records: list[_RawEntityRecord],
    lookup: dict[str, int],
    *,
    name: str,
    category: str,
    chapter_index: int,
    aliases: list[str],
    fact: str,
) -> None:
    """Merge a Stage 1 mention into existing raw records if name/alias matches."""
    clean_name = re.sub(r"\s+", " ", name).strip(" .,;:!?\"'«»()")
    if not clean_name:
        return
    clean_aliases: list[str] = []
    seen_al: set[str] = {clean_name.lower()}
    for a in aliases:
        ca = re.sub(r"\s+", " ", str(a or "")).strip(" .,;:!?\"'«»()")
        if ca and ca.lower() not in seen_al:
            seen_al.add(ca.lower())
            clean_aliases.append(ca)

    keys_to_check = [clean_name.lower(), *[a.lower() for a in clean_aliases]]
    rec_idx: int | None = None
    for k in keys_to_check:
        if k in lookup:
            rec_idx = lookup[k]
            break

    if rec_idx is None:
        rec = _RawEntityRecord(
            name=clean_name,
            categories=Counter({category: 1}),
            first_chapter=chapter_index,
            aliases=list(clean_aliases),
            facts=[(chapter_index, fact)] if fact else [],
        )
        rec_idx = len(records)
        records.append(rec)
    else:
        rec = records[rec_idx]
        rec.categories[category] += 1
        rec.first_chapter = min(rec.first_chapter, chapter_index)
        # Upgrade short name to fuller canonical form if one contains the other
        if (
            len(clean_name) > len(rec.name)
            and rec.name.lower() in clean_name.lower()
            and len(clean_name.split()) <= 4
        ):
            old_name = rec.name
            rec.name = clean_name
            if old_name.lower() != rec.name.lower() and all(
                a.lower() != old_name.lower() for a in rec.aliases
            ):
                rec.aliases.append(old_name)
        elif clean_name.lower() != rec.name.lower() and all(
            a.lower() != clean_name.lower() for a in rec.aliases
        ):
            rec.aliases.append(clean_name)

        existing_al_low = {rec.name.lower(), *(a.lower() for a in rec.aliases)}
        for ca in clean_aliases:
            if ca.lower() not in existing_al_low:
                rec.aliases.append(ca)
                existing_al_low.add(ca.lower())
        if fact and all(f.lower() != fact.lower() for _, f in rec.facts):
            rec.facts.append((chapter_index, fact))

    lookup[rec.name.lower()] = rec_idx
    for a in rec.aliases:
        lookup.setdefault(a.lower(), rec_idx)


def _select_introductory_facts(rec: _RawEntityRecord, max_facts: int = 4) -> list[str]:
    """Return ONLY early-chapter facts (first_chapter .. first_chapter+1) to prevent spoilers."""
    if not rec.facts:
        return []
    ordered = sorted(rec.facts, key=lambda pair: pair[0])
    cutoff = rec.first_chapter + 1
    early = [f"[ch.{ch}] {txt}" for ch, txt in ordered if ch <= cutoff][:max_facts]
    if early:
        return early
    return [f"[ch.{ch}] {txt}" for ch, txt in ordered[:2]]


def _count_entity_occurrences(full_text_low: str, name: str, aliases: tuple[str, ...]) -> int:
    """Count total case-insensitive occurrences across canonical name and aliases."""
    total = 0
    seen_terms: set[str] = set()
    for term in (name, *aliases):
        low = term.strip().lower()
        if len(low) < 2 or low in seen_terms:
            continue
        seen_terms.add(low)
        cnt = full_text_low.count(low)
        if cnt == 0 and " " not in low and len(low) >= 5:
            stem = _offline_stem_key(low)
            if len(stem) >= 4:
                cnt = full_text_low.count(stem)
        total += cnt
    return max(1, total)


def _records_to_fallback_entities(
    records: list[_RawEntityRecord],
    full_text_low: str,
    max_entities: int,
) -> list[XRayEntity]:
    """Convert pre-merged Stage 1 records directly to XRayEntity if Stage 2 fails."""
    entities: list[XRayEntity] = []
    for rec in records:
        cat = rec.categories.most_common(1)[0][0] if rec.categories else "term"
        if cat not in _VALID_CATEGORIES:
            cat = "term"
        ordered_facts = sorted(rec.facts, key=lambda pair: pair[0])
        summary = ordered_facts[0][1] if ordered_facts else ""
        aliases = tuple(a for a in rec.aliases if a.lower() != rec.name.lower())[:5]
        occ = _count_entity_occurrences(full_text_low, rec.name, aliases)
        entities.append(
            XRayEntity(
                name=rec.name,
                category=cat,
                first_chapter=rec.first_chapter,
                summary=summary,
                aliases=aliases,
                occurrences=occ,
            )
        )
    entities.sort(key=lambda e: (e.first_chapter, -e.occurrences, e.name.lower()))
    return entities[:max_entities]


def _consolidate_entities_llm(
    records: list[_RawEntityRecord],
    *,
    book_title: str,
    lang_label: str,
    app_settings: Mapping[str, Any],
    full_text_low: str,
    max_chapter_num: int,
    max_entities: int,
    num_ctx: int | None = None,
    cancel_event: threading.Event | None = None,
) -> list[XRayEntity]:
    """Stage 2 (Reduce): Global entity resolution, alias merging, and spoiler-free summaries."""
    if not records:
        return []

    provider = str(app_settings.get("ai_llm_provider") or "ollama").strip().lower()
    is_local = provider in LOCAL_LLM_PROVIDERS
    if is_local:
        if num_ctx is not None and num_ctx <= 2048:
            batch_sz = 15
            reduce_max_tokens = 1100
        elif num_ctx is not None and num_ctx >= 8192:
            batch_sz = 40
            reduce_max_tokens = 2600
        else:
            batch_sz = _XRAY_LOCAL_REDUCE_BATCH_SIZE
            reduce_max_tokens = 1800
    else:
        batch_sz = _XRAY_REDUCE_BATCH_SIZE
        reduce_max_tokens = 3200

    # Sort so closely-introduced and high-signal entities appear in the same batch
    ordered = sorted(records, key=lambda r: (r.first_chapter, -len(r.facts), r.name.lower()))
    batches = [
        ordered[i : i + batch_sz]
        for i in range(0, len(ordered), batch_sz)
    ]

    # Map known lower-case names/aliases back to minimum first_chapter from Stage 1
    min_chapter_by_key: dict[str, int] = {}
    for rec in ordered:
        for key in (rec.name.lower(), *(a.lower() for a in rec.aliases)):
            prev = min_chapter_by_key.get(key)
            if prev is None or rec.first_chapter < prev:
                min_chapter_by_key[key] = rec.first_chapter

    merged_entities: list[XRayEntity] = []
    seen_canonical: dict[str, int] = {}

    for batch in batches:
        if cancel_event is not None and cancel_event.is_set():
            raise AiCancelledError("X-Ray consolidation cancelled")

        payload_items = []
        for idx, rec in enumerate(batch, start=1):
            cat = rec.categories.most_common(1)[0][0] if rec.categories else "term"
            payload_items.append({
                "id": idx,
                "name": rec.name,
                "category": cat,
                "first_chapter": rec.first_chapter,
                "aliases": rec.aliases[:8],
                "facts": _select_introductory_facts(rec, max_facts=4),
            })

        user_prompt = (
            f"Book: {book_title or 'Unknown'}\n"
            f"Output language for names and summaries: {lang_label}\n"
            f"Maximum entities to return: {min(max_entities, len(batch))}\n"
            f"Raw extracted candidates (JSON):\n"
            f"{json.dumps(payload_items, ensure_ascii=False)}"
        )

        parsed = _call_llm_json(
            app_settings,
            _SYSTEM_PROMPT_XRAY_REDUCE,
            user_prompt,
            expected_key="entities",
            temperature=0.15,
            max_tokens=reduce_max_tokens,
            num_ctx=num_ctx,
            cancel_event=cancel_event,
        )
        items = parsed.get("entities")
        if not isinstance(items, list):
            continue

        for item in items:
            if not isinstance(item, Mapping):
                continue
            name = re.sub(r"\s+", " ", str(item.get("name") or "").strip())
            if not name:
                continue
            cat = str(item.get("category") or "term").strip().lower()
            if cat not in _VALID_CATEGORIES:
                cat = "term"
            summary = re.sub(r"\s+", " ", str(item.get("summary") or "").strip())
            raw_aliases = item.get("aliases") if isinstance(item.get("aliases"), list) else []
            aliases_list: list[str] = []
            al_seen = {name.lower()}
            for a in raw_aliases:
                ca = re.sub(r"\s+", " ", str(a or "").strip())
                if ca and ca.lower() not in al_seen:
                    al_seen.add(ca.lower())
                    aliases_list.append(ca)
            aliases = tuple(aliases_list)

            try:
                ch_num = int(item.get("first_chapter", 1) or 1)
            except (TypeError, ValueError):
                ch_num = 1
            ch_num = max(1, min(max_chapter_num, ch_num))

            # Anchor first_chapter to the earliest observed Stage 1 chapter if matched
            matched_chs = [
                min_chapter_by_key[k]
                for k in (name.lower(), *(a.lower() for a in aliases))
                if k in min_chapter_by_key
            ]
            if matched_chs:
                ch_num = min(ch_num, min(matched_chs))

            # Deduplicate across batches if name or alias already exists
            existing_idx: int | None = None
            for k in (name.lower(), *(a.lower() for a in aliases)):
                if k in seen_canonical:
                    existing_idx = seen_canonical[k]
                    break

            occ = _count_entity_occurrences(full_text_low, name, aliases)
            if existing_idx is None:
                ent = XRayEntity(
                    name=name,
                    category=cat,
                    first_chapter=ch_num,
                    summary=summary,
                    aliases=aliases,
                    occurrences=occ,
                )
                existing_idx = len(merged_entities)
                merged_entities.append(ent)
            else:
                prev = merged_entities[existing_idx]
                best_name = name if (len(name) > len(prev.name) and prev.name.lower() in name.lower()) else prev.name
                comb_al_list: list[str] = []
                comb_seen = {best_name.lower()}
                for a in (prev.name, name, *prev.aliases, *aliases):
                    if a.lower() not in comb_seen:
                        comb_seen.add(a.lower())
                        comb_al_list.append(a)
                comb_aliases = tuple(comb_al_list)
                best_summary = prev.summary if len(prev.summary) >= len(summary) else summary
                merged_entities[existing_idx] = XRayEntity(
                    name=best_name,
                    category=prev.category,
                    first_chapter=min(prev.first_chapter, ch_num),
                    summary=best_summary,
                    aliases=comb_aliases,
                    occurrences=_count_entity_occurrences(full_text_low, best_name, comb_aliases),
                )

            cur_ent = merged_entities[existing_idx]
            seen_canonical[cur_ent.name.lower()] = existing_idx
            for a in cur_ent.aliases:
                seen_canonical.setdefault(a.lower(), existing_idx)

    merged_entities.sort(key=lambda e: (e.first_chapter, -e.occurrences, e.name.lower()))
    return merged_entities[:max_entities]


def generate_xray_glossary(
    xml_bytes: bytes,
    app_settings: Mapping[str, Any] | None = None,
    *,
    lang: str = "ru",
    use_llm: bool = True,
    fallback_to_offline: bool = True,
    max_chapters: int = 40,
    max_entities: int = 80,
    chunk_chars: int | None = None,
    num_ctx: int | None = None,
    cache_path: str | Path | None = None,
    progress_callback: Callable[[int, int, str], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> XRayGlossary:
    """Build a spoiler-free X-Ray glossary for an FB2 book.

    When ``use_llm=True`` and an LLM is configured, runs a two-stage Map-Reduce pipeline:
      1. Stage 1 (Map): extracts canonical entities, aliases, and third-person facts
         across full chapter chunks.
      2. Stage 2 (Reduce): merges duplicate names/titles/aliases globally and synthesizes
         strictly spoiler-free encyclopedic summaries from introductory chapters only.
    """
    book_title, book_lang, chapters = extract_fb2_chapters(xml_bytes)
    if not chapters:
        return XRayGlossary(
            book_title=book_title,
            language=lang or book_lang or "ru",
            entities=[],
            chapters_analyzed=0,
            used_llm=False,
        )

    eff_lang = (lang or book_lang or "ru").strip().lower()
    is_ru = eff_lang.startswith("ru")
    llm_ready = bool(use_llm and _is_llm_ready(app_settings))
    if use_llm and not llm_ready and not fallback_to_offline:
        raise XRayError(_explain_llm_unready(app_settings, lang=eff_lang))

    provider = str((app_settings or {}).get("ai_llm_provider") or "offline").strip().lower()
    model = str((app_settings or {}).get("ai_llm_model") or "").strip()
    eff_num_ctx = _resolve_xray_num_ctx(app_settings, num_ctx) if llm_ready else None
    eff_chunk_chars = (
        max(1000, int(chunk_chars))
        if chunk_chars is not None
        else (_local_chunk_chars_for_ctx(eff_num_ctx) if provider in LOCAL_LLM_PROVIDERS else _XRAY_CHUNK_CHARS)
    )
    xml_hash = hashlib.sha256(xml_bytes).hexdigest()

    cache_key = AiCache.make_key(
        "xray_v2",
        xml_hash,
        eff_lang,
        provider if llm_ready else "offline",
        model if llm_ready else "",
        int(max_chapters),
        eff_chunk_chars,
        eff_num_ctx or 0,
    )

    if cache_path is not None:
        try:
            with AiCache(cache_path) as cache:
                cached = cache.get_json(cache_key)
                if isinstance(cached, dict) and "entities" in cached:
                    return XRayGlossary.from_dict(cached)
        except Exception as e:
            logger.debug("Ошибка чтения X-Ray из AI-кэша: %s", e)

    selected_chapters = chapters[: max(1, int(max_chapters))]
    full_text_low = "\n".join(c.text for c in chapters).lower()
    entities: list[XRayEntity] = []
    used_llm = False

    if llm_ready:
        chunks = _build_analysis_chunks(selected_chapters, chunk_chars=eff_chunk_chars)
        total_steps = len(chunks) + 1  # Stage 1 chunks + Stage 2 consolidation
        lang_label = "Russian" if is_ru else "English"

        raw_records: list[_RawEntityRecord] = []
        raw_lookup: dict[str, int] = {}
        seen_names: list[str] = []
        seen_names_set: set[str] = set()
        llm_calls_ok = 0
        last_llm_error: Exception | None = None

        # --- Stage 1 (Map): Extract entities, aliases, and facts per chunk ---
        for step_idx, chunk in enumerate(chunks, start=1):
            if cancel_event is not None and cancel_event.is_set():
                raise AiCancelledError("X-Ray generation cancelled")
            if progress_callback is not None:
                part_suffix = f" ({chunk.part_index}/{chunk.part_total})" if chunk.part_total > 1 else ""
                progress_callback(step_idx, total_steps, f"{chunk.chapter_title}{part_suffix}")

            known_str = ", ".join(seen_names[-80:]) if seen_names else "none"
            user_prompt = (
                f"Book: {book_title or 'Unknown'}\n"
                f"Chapter {chunk.chapter_index}: {chunk.chapter_title}"
                f"{f' (part {chunk.part_index}/{chunk.part_total})' if chunk.part_total > 1 else ''}\n"
                f"Output language: {lang_label}\n"
                f"Already-seen entity names (reuse exact canonical name if the same entity appears): {known_str}\n\n"
                f"Fragment:\n{chunk.text}"
            )
            try:
                parsed = _call_llm_json(
                    app_settings or {},
                    _SYSTEM_PROMPT_XRAY_MAP,
                    user_prompt,
                    expected_key="entities",
                    temperature=0.15,
                    max_tokens=1600,
                    num_ctx=eff_num_ctx,
                    cancel_event=cancel_event,
                )
                llm_calls_ok += 1
                used_llm = True
                items = parsed.get("entities")
                if not isinstance(items, list):
                    continue
                for item in items:
                    if not isinstance(item, Mapping):
                        continue
                    name = str(item.get("name") or "").strip()
                    if not name:
                        continue
                    cat = str(item.get("category") or "term").strip().lower()
                    if cat not in _VALID_CATEGORIES:
                        cat = "term"
                    fact = re.sub(
                        r"\s+",
                        " ",
                        str(item.get("fact") or item.get("summary") or "").strip(),
                    )
                    raw_aliases = item.get("aliases") if isinstance(item.get("aliases"), list) else []
                    aliases_list = [str(a).strip() for a in raw_aliases if str(a).strip()]
                    _merge_raw_mention(
                        raw_records,
                        raw_lookup,
                        name=name,
                        category=cat,
                        chapter_index=chunk.chapter_index,
                        aliases=aliases_list,
                        fact=fact,
                    )
                    if name.lower() not in seen_names_set:
                        seen_names_set.add(name.lower())
                        seen_names.append(name)
            except AiCancelledError:
                raise
            except Exception as e:
                last_llm_error = e
                logger.warning("Ошибка LLM на этапе 1 X-Ray (глава %d): %s", chunk.chapter_index, e)
                if llm_calls_ok == 0:
                    # Endpoint unreachable / auth error on first chunk — fail fast
                    break

        if llm_calls_ok == 0 and last_llm_error is not None:
            raise XRayError(
                f"Ошибка обращения к LLM: {last_llm_error}"
                if is_ru
                else f"LLM request failed: {last_llm_error}"
            )

        # --- Stage 2 (Reduce): Global entity resolution & spoiler-free synthesis ---
        if raw_records:
            if cancel_event is not None and cancel_event.is_set():
                raise AiCancelledError("X-Ray generation cancelled")
            if progress_callback is not None:
                consolidation_label = (
                    "Объединение персонажей и генерация описаний…"
                    if is_ru
                    else "Merging entities and writing summaries…"
                )
                progress_callback(total_steps, total_steps, consolidation_label)
            try:
                entities = _consolidate_entities_llm(
                    raw_records,
                    book_title=book_title,
                    lang_label=lang_label,
                    app_settings=app_settings or {},
                    full_text_low=full_text_low,
                    max_chapter_num=len(chapters),
                    max_entities=max_entities,
                    num_ctx=eff_num_ctx,
                    cancel_event=cancel_event,
                )
            except AiCancelledError:
                raise
            except Exception as e:
                logger.warning("Ошибка LLM на этапе 2 (консолидация) X-Ray, используем этап 1: %s", e)
                entities = []

            if not entities:
                entities = _records_to_fallback_entities(raw_records, full_text_low, max_entities)

    if not used_llm and not entities:
        entities = _extract_entities_offline(selected_chapters, lang=eff_lang, max_entities=max_entities)

    result = XRayGlossary(
        book_title=book_title,
        language=eff_lang,
        entities=entities,
        chapters_analyzed=len(selected_chapters),
        used_llm=used_llm,
    )

    if cache_path is not None:
        try:
            with AiCache(cache_path) as cache:
                cache.set(cache_key, "xray", result.to_dict(), meta={"title": book_title[:200], "count": len(entities)})
        except Exception as e:
            logger.debug("Ошибка записи X-Ray в AI-кэш: %s", e)

    return result


def _detect_text_language(text: str, declared_lang: str = "") -> str:
    decl = (declared_lang or "").strip().lower()
    if decl:
        return decl.split("-")[0]
    cyr = sum(1 for ch in text[:5000] if "а" <= ch.lower() <= "я" or ch.lower() == "ё")
    lat = sum(1 for ch in text[:5000] if "a" <= ch.lower() <= "z")
    return "ru" if cyr >= lat else "en"


def _extract_rare_word_candidates(
    chapters: list[ChapterChunk],
    *,
    difficulty: str = "medium",
    max_words: int = 60,
) -> list[tuple[str, int, str]]:
    """Return ``(word, frequency, example_sentence)`` for rare non-proper words."""
    min_len = 8 if difficulty == "advanced" else 6
    lower_counts: Counter[str] = Counter()
    upper_counts: Counter[str] = Counter()
    first_example: dict[str, str] = {}

    for ch in chapters:
        for m in _WORD_RE.finditer(ch.text):
            raw = m.group(0).strip("'-")
            if len(raw) < min_len or not raw.isalpha():
                continue
            low = raw.lower()
            if low in _COMMON_STOPWORDS:
                continue
            if raw[0].isupper():
                upper_counts[low] += 1
            else:
                lower_counts[low] += 1
            if low not in first_example:
                first_example[low] = _find_first_sentence(ch.text, raw, max_len=120)

    candidates: list[tuple[str, int, str]] = []
    for word, low_cnt in lower_counts.items():
        # Exclude proper nouns (appear mostly capitalized)
        if upper_counts[word] > low_cnt:
            continue
        total = low_cnt + upper_counts[word]
        if 1 <= total <= 6:
            candidates.append((word, total, first_example.get(word, "")))

    # Prefer rarer and longer words
    candidates.sort(key=lambda item: (item[1], -len(item[0]), item[0]))
    return candidates[:max_words]


def generate_wordwise_hints(
    xml_bytes: bytes,
    app_settings: Mapping[str, Any] | None = None,
    *,
    target_lang: str = "ru",
    source_lang: str = "",
    use_llm: bool = True,
    fallback_to_offline: bool = True,
    difficulty: str = "medium",
    max_chapters: int = 40,
    max_words: int = 50,
    chunk_chars: int | None = None,
    num_ctx: int | None = None,
    cache_path: str | Path | None = None,
    progress_callback: Callable[[int, int, str], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> WordWiseResult:
    """Generate Word Wise hints for genuinely rare, archaic, specialized, or invented words."""
    book_title, declared_lang, chapters = extract_fb2_chapters(xml_bytes)
    full_text = "\n".join(c.text for c in chapters)
    src_lang = _detect_text_language(full_text, source_lang or declared_lang)
    tgt_lang = (target_lang or "ru").strip().lower()
    is_ru_tgt = tgt_lang.startswith("ru")

    if not chapters:
        return WordWiseResult(
            book_title=book_title,
            source_lang=src_lang,
            target_lang=tgt_lang,
            hints=[],
            used_llm=False,
        )

    llm_ready = bool(use_llm and _is_llm_ready(app_settings))
    if use_llm and not llm_ready and not fallback_to_offline:
        raise XRayError(_explain_llm_unready(app_settings, lang=tgt_lang))

    provider = str((app_settings or {}).get("ai_llm_provider") or "offline").strip().lower()
    model = str((app_settings or {}).get("ai_llm_model") or "").strip()
    eff_num_ctx = _resolve_xray_num_ctx(app_settings, num_ctx) if llm_ready else None
    eff_chunk_chars = (
        max(1000, int(chunk_chars))
        if chunk_chars is not None
        else (_local_chunk_chars_for_ctx(eff_num_ctx) if provider in LOCAL_LLM_PROVIDERS else _XRAY_CHUNK_CHARS)
    )
    xml_hash = hashlib.sha256(xml_bytes).hexdigest()

    cache_key = AiCache.make_key(
        "wordwise_v2",
        xml_hash,
        src_lang,
        tgt_lang,
        difficulty,
        int(max_words),
        provider if llm_ready else "offline",
        model if llm_ready else "",
        eff_chunk_chars,
        eff_num_ctx or 0,
    )

    if cache_path is not None:
        try:
            with AiCache(cache_path) as cache:
                cached = cache.get_json(cache_key)
                if isinstance(cached, dict) and "hints" in cached:
                    return WordWiseResult.from_dict(cached)
        except Exception as e:
            logger.debug("Ошибка чтения Word Wise из AI-кэша: %s", e)

    selected_chapters = chapters[: max(1, int(max_chapters))]
    full_text_low = full_text.lower()
    hints: list[WordWiseHint] = []
    used_llm = False

    if llm_ready:
        chunks = _build_analysis_chunks(
            selected_chapters,
            chunk_chars=eff_chunk_chars,
            max_total_chunks=_WORDWISE_MAX_CHUNKS,
        )
        tgt_label = "Russian" if is_ru_tgt else "English"
        src_label = "Russian" if src_lang.startswith("ru") else ("English" if src_lang.startswith("en") else src_lang)
        same_lang = src_lang[:2] == tgt_lang[:2]
        if same_lang:
            level_desc = (
                "STRICTLY rare, archaic, scholarly/specialized, foreign/dialectal, or author-invented words ONLY "
                "(same language as book — skip all ordinary everyday words)"
                if difficulty != "advanced"
                else "ONLY very rare, obsolete/archaic, esoteric, or author-invented neologisms"
            )
        else:
            level_desc = (
                "uncommon literary/B2+ vocabulary, idioms, archaic, specialized, or invented terms"
                if difficulty != "advanced"
                else "STRICTLY C1-C2 rare, archaic, specialized, or author-invented terms ONLY"
            )

        seen_lemmas: set[str] = set()
        seen_words: set[str] = set()
        collected_lemmas: list[str] = []
        llm_calls_ok = 0
        last_llm_error: Exception | None = None

        for idx, chunk in enumerate(chunks, start=1):
            if cancel_event is not None and cancel_event.is_set():
                raise AiCancelledError("Word Wise generation cancelled")
            if progress_callback is not None:
                part_suffix = f" ({chunk.part_index}/{chunk.part_total})" if chunk.part_total > 1 else ""
                progress_callback(idx, len(chunks), f"{chunk.chapter_title}{part_suffix}")

            known_str = ", ".join(collected_lemmas[-80:]) if collected_lemmas else "none"
            user_prompt = (
                f"Book: {book_title or 'Unknown'}\n"
                f"Source language: {src_label}\n"
                f"Target hint language: {tgt_label}\n"
                f"Selection level ({difficulty}): {level_desc}\n"
                f"Already-collected lemmas (DO NOT repeat): {known_str}\n\n"
                f"Fragment:\n{chunk.text}"
            )
            try:
                parsed = _call_llm_json(
                    app_settings or {},
                    _SYSTEM_PROMPT_WORDWISE,
                    user_prompt,
                    expected_key="hints",
                    temperature=0.15,
                    max_tokens=1400,
                    num_ctx=eff_num_ctx,
                    cancel_event=cancel_event,
                )
                llm_calls_ok += 1
                used_llm = True
                items = parsed.get("hints")
                if not isinstance(items, list):
                    continue
                chunk_low = chunk.text.lower()
                for item in items:
                    if not isinstance(item, Mapping):
                        continue
                    w = str(item.get("word") or "").strip(" .,;:!?\"'«»()").lower()
                    lemma = str(item.get("lemma") or w).strip(" .,;:!?\"'«»()").lower()
                    hint_txt = re.sub(r"\s+", " ", str(item.get("hint") or "").strip())
                    if not w or not hint_txt or w in _COMMON_STOPWORDS or lemma in _COMMON_STOPWORDS:
                        continue
                    if lemma in seen_lemmas or w in seen_words:
                        continue
                    # Guard against verbatim copied book sentences leaking into `hint`
                    if len(hint_txt) >= 35 and hint_txt.rstrip("….!?").lower() in chunk_low:
                        continue
                    ex = _find_first_sentence(chunk.text, w, max_len=140)
                    freq = _count_entity_occurrences(full_text_low, w, (lemma,) if lemma != w else ())
                    seen_lemmas.add(lemma)
                    seen_words.add(w)
                    collected_lemmas.append(lemma)
                    hints.append(
                        WordWiseHint(
                            word=w,
                            lemma=lemma,
                            hint=hint_txt,
                            example=ex,
                            frequency=freq,
                        )
                    )
                    if len(hints) >= max_words:
                        break
            except AiCancelledError:
                raise
            except Exception as e:
                last_llm_error = e
                logger.warning("Ошибка LLM при генерации Word Wise (глава %d): %s", chunk.chapter_index, e)
                if llm_calls_ok == 0:
                    break
            if len(hints) >= max_words:
                break

        if llm_calls_ok == 0 and last_llm_error is not None:
            raise XRayError(
                f"Ошибка обращения к LLM: {last_llm_error}"
                if is_ru_tgt
                else f"LLM request failed: {last_llm_error}"
            )

    if not used_llm and not hints:
        candidates = _extract_rare_word_candidates(selected_chapters, difficulty=difficulty, max_words=max_words)
        for word, freq, ex in candidates:
            fallback_hint = (
                f"Редкое слово ({freq}×) — включите LLM для пояснения"
                if is_ru_tgt
                else f"Rare word ({freq}x) — enable LLM for definition"
            )
            hints.append(WordWiseHint(word=word, lemma=word, hint=fallback_hint, example=ex, frequency=freq))

    result = WordWiseResult(
        book_title=book_title,
        source_lang=src_lang,
        target_lang=tgt_lang,
        hints=hints,
        used_llm=used_llm,
    )

    if cache_path is not None:
        try:
            with AiCache(cache_path) as cache:
                cache.set(cache_key, "wordwise", result.to_dict(), meta={"title": book_title[:200], "count": len(hints)})
        except Exception as e:
            logger.debug("Ошибка записи Word Wise в AI-кэш: %s", e)

    return result


def inject_xray_and_wordwise_into_fb2(
    xml_bytes: bytes,
    *,
    glossary: XRayGlossary | None = None,
    wordwise: WordWiseResult | None = None,
    lang: str = "ru",
) -> bytes:
    """Idempotently inject spoiler-free X-Ray and/or Word Wise appendix sections into FB2 XML.

    Works seamlessly with all ``fb2cng`` output formats (EPUB, KEPUB, AZW3, KFX, PDF).
    """
    root = _parse_fb2_root(xml_bytes)
    if root is None:
        raise XRayError("Failed to parse FB2 XML for glossary injection")

    body = _find_main_body(root)
    if body is None:
        raise XRayError("FB2 has no main <body> element")

    ns_uri = _get_root_ns_uri(root)
    is_ru = (lang or "ru").strip().lower().startswith("ru")

    # Remove previously injected sections for idempotency
    for child in list(body):
        if _local_tag(child) == "section" and child.attrib.get("id") in (XRAY_SECTION_ID, WORDWISE_SECTION_ID):
            body.remove(child)

    def _add_title(parent: ET.Element, text: str) -> None:
        t = ET.SubElement(parent, _qtag(ns_uri, "title"))
        p = ET.SubElement(t, _qtag(ns_uri, "p"))
        p.text = text

    if glossary is not None and glossary.entities:
        sec = ET.SubElement(body, _qtag(ns_uri, "section"), {"id": XRAY_SECTION_ID})
        _add_title(
            sec,
            "Справочник персонажей и терминов (X-Ray)" if is_ru else "Characters & Terms Glossary (X-Ray)",
        )
        intro = ET.SubElement(sec, _qtag(ns_uri, "subtitle"))
        intro.text = (
            "Без спойлеров — описания основаны на первом появлении в книге"
            if is_ru
            else "Spoiler-free — summaries reflect each entry's first appearance"
        )

        cat_order = (
            ("character", "Персонажи" if is_ru else "Characters"),
            ("location", "Локации" if is_ru else "Locations"),
            ("term", "Термины и понятия" if is_ru else "Terms & Concepts"),
        )
        ch_prefix = "Гл." if is_ru else "Ch."
        for cat_id, cat_title in cat_order:
            items = [e for e in glossary.entities if e.category == cat_id]
            if not items:
                continue
            sub = ET.SubElement(sec, _qtag(ns_uri, "section"))
            _add_title(sub, cat_title)
            for ent in items:
                p = ET.SubElement(sub, _qtag(ns_uri, "p"))
                strong = ET.SubElement(p, _qtag(ns_uri, "strong"))
                strong.text = ent.name
                meta_part = f" ({ch_prefix} {ent.first_chapter})"
                if ent.aliases:
                    meta_part += f" [{', '.join(ent.aliases[:3])}]"
                strong.tail = f"{meta_part} — {ent.summary}" if ent.summary else meta_part

    if wordwise is not None and wordwise.hints:
        sec_ww = ET.SubElement(body, _qtag(ns_uri, "section"), {"id": WORDWISE_SECTION_ID})
        _add_title(
            sec_ww,
            "Словарь редких слов (Word Wise)" if is_ru else "Rare Words Glossary (Word Wise)",
        )
        for item in wordwise.hints:
            p = ET.SubElement(sec_ww, _qtag(ns_uri, "p"))
            strong = ET.SubElement(p, _qtag(ns_uri, "strong"))
            strong.text = item.word
            lemma_note = f" ({item.lemma})" if (item.lemma and item.lemma.lower() != item.word.lower()) else ""
            strong.tail = f"{lemma_note} — {item.hint}"

    return serialize_fb2_root(root)


def export_kindle_xray_sqlite(
    glossary: XRayGlossary,
    output_path: str | Path,
    *,
    asin: str = "FBCXRAY001",
) -> Path:
    """Export a Kindle-compatible ``XRAY.entities.<ASIN>.asc`` SQLite sidecar file."""
    dest = Path(output_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    clean_asin = re.sub(r"[^A-Za-z0-9_-]", "", (asin or "FBCXRAY001").strip()) or "FBCXRAY001"

    fd, tmp_name = tempfile.mkstemp(prefix=".fbc_xray_", suffix=".tmp", dir=str(dest.parent))
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        conn = sqlite3.connect(str(tmp_path))
        try:
            cur = conn.cursor()
            cur.executescript(
                """
                CREATE TABLE book_metadata (
                    srl INTEGER,
                    erl INTEGER,
                    has_images TINYINT,
                    has_excerpts TINYINT,
                    show_spoilers_default TINYINT,
                    num_people INTEGER,
                    num_terms INTEGER,
                    num_images INTEGER,
                    preview_images TEXT
                );
                CREATE TABLE entity (
                    id INTEGER PRIMARY KEY,
                    label TEXT,
                    loc_label INTEGER,
                    type INTEGER,
                    count INTEGER,
                    has_info_card TINYINT
                );
                CREATE TABLE entity_description (
                    text TEXT,
                    source_wildcard TEXT,
                    source INTEGER,
                    entity INTEGER
                );
                CREATE TABLE occurrence (
                    entity INTEGER,
                    start INTEGER,
                    length INTEGER
                );
                CREATE TABLE type (
                    id INTEGER PRIMARY KEY,
                    label INTEGER,
                    singular_label INTEGER,
                    icon INTEGER,
                    top_mentioned_entities TEXT
                );
                CREATE TABLE string (
                    id INTEGER,
                    language TEXT,
                    text TEXT
                );
                """
            )
            num_people = sum(1 for e in glossary.entities if e.category == "character")
            num_terms = len(glossary.entities) - num_people
            cur.execute(
                "INSERT INTO book_metadata VALUES (0, 0, 0, 0, 0, ?, ?, 0, '')",
                (num_people, num_terms),
            )
            cur.execute("INSERT INTO type VALUES (1, 1, 1, 1, '')")
            cur.execute("INSERT INTO type VALUES (2, 2, 2, 2, '')")
            lang_code = glossary.language or "ru"
            cur.execute("INSERT INTO string VALUES (1, ?, ?)", (lang_code, "People"))
            cur.execute("INSERT INTO string VALUES (2, ?, ?)", (lang_code, "Terms"))

            for idx, ent in enumerate(glossary.entities, start=1):
                ent_type = 1 if ent.category == "character" else 2
                cur.execute(
                    "INSERT INTO entity VALUES (?, ?, NULL, ?, ?, 1)",
                    (idx, ent.name, ent_type, ent.occurrences),
                )
                desc = f"[Ch. {ent.first_chapter}] {ent.summary}".strip()
                cur.execute(
                    "INSERT INTO entity_description VALUES (?, ?, 1, ?)",
                    (desc, clean_asin, idx),
                )
            conn.commit()
        finally:
            conn.close()
        os.replace(tmp_path, dest)
        return dest
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise
