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
from dataclasses import asdict, dataclass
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

_WORD_RE = re.compile(r"\b[A-Za-zА-Яа-яЁё][A-Za-zА-Яа-яЁё'-]{2,}\b")
_PROPER_PHRASE_RE = re.compile(
    r"(?<=[a-zа-яё,;:\-—«\"(]\s)([A-ZА-ЯЁ][a-zа-яё]{2,}(?:\s+[A-ZА-ЯЁ][a-zа-яё]{2,})?)"
)

_SYSTEM_PROMPT_XRAY = (
    "You are a spoiler-free book glossary compiler (Kindle X-Ray style). "
    "Analyze ONLY the provided chapter excerpt and extract NEW important characters, "
    "locations, or domain/world-building terms that are NOT in the already-known list. "
    "CRITICAL: Every summary MUST be strictly spoiler-free (1 short sentence, max 18 words) "
    "describing ONLY what is known at the entity's introduction in this chapter — never reveal future plot twists. "
    "Respond with valid JSON ONLY in the schema: "
    '{"entities": [{"name": "...", "category": "character|location|term", "summary": "...", "aliases": ["..."]}]}. '
    "Return at most 8 most notable new entities for this chapter."
)

_SYSTEM_PROMPT_WORDWISE = (
    "You are a concise literary dictionary assistant (Kindle Word Wise style). "
    "For each given rare/advanced word from a book, provide a very short, clear definition "
    "or translation in the requested target language (2 to 6 words). "
    "Respond with valid JSON ONLY in the schema: "
    '{"hints": [{"word": "...", "lemma": "...", "hint": "..."}]}.'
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
        return str(app_settings.get("ai_allow_local_endpoints", "false")).strip().lower() == "true"
    return bool(resolve_ai_secret(dict(app_settings), "ai_llm_api_key", ENV_LLM_API_KEY))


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


def _find_first_sentence(text: str, needle: str, max_len: int = 140) -> str:
    idx = text.lower().find(needle.lower())
    if idx < 0:
        return ""
    start = max(0, text.rfind(".", 0, idx) + 1, text.rfind("\n", 0, idx) + 1)
    end_candidates = [p for p in (text.find(".", idx + len(needle)), text.find("!", idx), text.find("?", idx), text.find("\n", idx)) if p >= 0]
    end = min(end_candidates) + 1 if end_candidates else min(len(text), idx + max_len)
    snippet = re.sub(r"\s+", " ", text[start:end]).strip()
    if len(snippet) > max_len:
        snippet = snippet[: max_len - 1].rsplit(" ", 1)[0].rstrip(" ,;:-") + "…"
    return snippet


def _extract_entities_offline(
    chapters: list[ChapterChunk],
    *,
    lang: str = "ru",
    max_entities: int = 60,
) -> list[XRayEntity]:
    """Deterministic spoiler-free proper-noun extractor used when LLM is unavailable."""
    counts: Counter[str] = Counter()
    first_seen: dict[str, tuple[int, str]] = {}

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
            counts[cand] += 1
            if cand not in first_seen:
                ctx = _find_first_sentence(ch.text, cand, max_len=120)
                first_seen[cand] = (ch.index, ctx)

    # Require at least 2 occurrences (or 1 if the book is very short)
    min_occ = 2 if sum(len(c.text) for c in chapters) > 1200 else 1
    ranked = [
        (name, cnt)
        for name, cnt in counts.most_common(max_entities * 2)
        if cnt >= min_occ
    ][:max_entities]

    entities: list[XRayEntity] = []
    for name, cnt in ranked:
        ch_idx, ctx = first_seen[name]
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


def generate_xray_glossary(
    xml_bytes: bytes,
    app_settings: Mapping[str, Any] | None = None,
    *,
    lang: str = "ru",
    use_llm: bool = True,
    max_chapters: int = 40,
    max_entities: int = 80,
    cache_path: str | Path | None = None,
    progress_callback: Callable[[int, int, str], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> XRayGlossary:
    """Build a spoiler-free X-Ray glossary for an FB2 book."""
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
    llm_ready = bool(use_llm and _is_llm_ready(app_settings))
    provider = str((app_settings or {}).get("ai_llm_provider") or "offline").strip().lower()
    model = str((app_settings or {}).get("ai_llm_model") or "").strip()
    xml_hash = hashlib.sha256(xml_bytes).hexdigest()

    cache_key = AiCache.make_key(
        "xray_v1",
        xml_hash,
        eff_lang,
        provider if llm_ready else "offline",
        model if llm_ready else "",
        int(max_chapters),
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
        known_lower: set[str] = set()
        known_names: list[str] = []
        total_ch = len(selected_chapters)
        lang_label = "Russian" if eff_lang.startswith("ru") else "English"

        for idx, ch in enumerate(selected_chapters, start=1):
            if cancel_event is not None and cancel_event.is_set():
                raise AiCancelledError("X-Ray generation cancelled")
            if progress_callback is not None:
                progress_callback(idx, total_ch, ch.title)

            excerpt = ch.text[:3800]
            if len(excerpt) < 40:
                continue
            known_str = ", ".join(known_names[-60:]) if known_names else "none"
            user_prompt = (
                f"Book: {book_title or 'Unknown'}\n"
                f"Chapter {ch.index}: {ch.title}\n"
                f"Output language for summaries: {lang_label}\n"
                f"Already-known entities (DO NOT repeat): {known_str}\n\n"
                f"Chapter excerpt:\n{excerpt}"
            )
            try:
                raw = chat_completion(
                    dict(app_settings or {}),
                    [
                        {"role": "system", "content": _SYSTEM_PROMPT_XRAY},
                        {"role": "user", "content": user_prompt},
                    ],
                    json_mode=True,
                    temperature=0.2,
                    max_tokens=700,
                    cancel_event=cancel_event,
                )
                used_llm = True
                parsed = _extract_json_object(raw)
                items = parsed.get("entities") if isinstance(parsed, dict) else None
                if not isinstance(items, list):
                    continue
                for item in items:
                    if not isinstance(item, Mapping):
                        continue
                    name = str(item.get("name") or "").strip()
                    if not name or name.lower() in known_lower:
                        continue
                    cat = str(item.get("category") or "term").strip().lower()
                    if cat not in _VALID_CATEGORIES:
                        cat = "term"
                    summary = re.sub(r"\s+", " ", str(item.get("summary") or "").strip())
                    raw_aliases = item.get("aliases") if isinstance(item.get("aliases"), list) else []
                    aliases = tuple(
                        str(a).strip() for a in raw_aliases if str(a).strip() and str(a).strip().lower() != name.lower()
                    )
                    occ = max(1, full_text_low.count(name.lower()))
                    known_lower.add(name.lower())
                    for al in aliases:
                        known_lower.add(al.lower())
                    known_names.append(name)
                    entities.append(
                        XRayEntity(
                            name=name,
                            category=cat,
                            first_chapter=ch.index,
                            summary=summary,
                            aliases=aliases,
                            occurrences=occ,
                        )
                    )
                    if len(entities) >= max_entities:
                        break
            except AiCancelledError:
                raise
            except Exception as e:
                logger.debug("Ошибка LLM при анализе главы %d для X-Ray: %s", ch.index, e)
                if not used_llm:
                    # Fallback immediately if the LLM endpoint itself is unreachable
                    break
            if len(entities) >= max_entities:
                break

    if not entities:
        used_llm = False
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
    difficulty: str = "medium",
    max_words: int = 50,
    cache_path: str | Path | None = None,
    progress_callback: Callable[[int, int, str], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> WordWiseResult:
    """Generate Word Wise rare-word hints for a book."""
    book_title, declared_lang, chapters = extract_fb2_chapters(xml_bytes)
    full_text = "\n".join(c.text for c in chapters)
    src_lang = _detect_text_language(full_text, source_lang or declared_lang)
    tgt_lang = (target_lang or "ru").strip().lower()

    if not chapters:
        return WordWiseResult(
            book_title=book_title,
            source_lang=src_lang,
            target_lang=tgt_lang,
            hints=[],
            used_llm=False,
        )

    llm_ready = bool(use_llm and _is_llm_ready(app_settings))
    provider = str((app_settings or {}).get("ai_llm_provider") or "offline").strip().lower()
    model = str((app_settings or {}).get("ai_llm_model") or "").strip()
    xml_hash = hashlib.sha256(xml_bytes).hexdigest()

    cache_key = AiCache.make_key(
        "wordwise_v1",
        xml_hash,
        src_lang,
        tgt_lang,
        difficulty,
        int(max_words),
        provider if llm_ready else "offline",
        model if llm_ready else "",
    )

    if cache_path is not None:
        try:
            with AiCache(cache_path) as cache:
                cached = cache.get_json(cache_key)
                if isinstance(cached, dict) and "hints" in cached:
                    return WordWiseResult.from_dict(cached)
        except Exception as e:
            logger.debug("Ошибка чтения Word Wise из AI-кэша: %s", e)

    candidates = _extract_rare_word_candidates(chapters, difficulty=difficulty, max_words=max_words)
    cand_map = {w: (freq, ex) for w, freq, ex in candidates}
    hints: list[WordWiseHint] = []
    used_llm = False

    if llm_ready and candidates:
        batch_size = 25
        batches = [candidates[i : i + batch_size] for i in range(0, len(candidates), batch_size)]
        tgt_label = "Russian" if tgt_lang.startswith("ru") else "English"
        for b_idx, batch in enumerate(batches, start=1):
            if cancel_event is not None and cancel_event.is_set():
                raise AiCancelledError("Word Wise generation cancelled")
            if progress_callback is not None:
                progress_callback(b_idx, len(batches), batch[0][0])
            words_list = ", ".join(w for w, _, _ in batch)
            user_prompt = (
                f"Source language: {src_lang}\n"
                f"Target hint language: {tgt_label}\n"
                f"Words: {words_list}"
            )
            try:
                raw = chat_completion(
                    dict(app_settings or {}),
                    [
                        {"role": "system", "content": _SYSTEM_PROMPT_WORDWISE},
                        {"role": "user", "content": user_prompt},
                    ],
                    json_mode=True,
                    temperature=0.1,
                    max_tokens=900,
                    cancel_event=cancel_event,
                )
                used_llm = True
                parsed = _extract_json_object(raw)
                items = parsed.get("hints") if isinstance(parsed, dict) else None
                if not isinstance(items, list):
                    continue
                for item in items:
                    if not isinstance(item, Mapping):
                        continue
                    w = str(item.get("word") or "").strip().lower()
                    hint_txt = str(item.get("hint") or "").strip()
                    if not w or not hint_txt:
                        continue
                    freq, ex = cand_map.get(w, (1, ""))
                    hints.append(
                        WordWiseHint(
                            word=w,
                            lemma=str(item.get("lemma") or w).strip().lower(),
                            hint=hint_txt,
                            example=ex,
                            frequency=freq,
                        )
                    )
            except AiCancelledError:
                raise
            except Exception as e:
                logger.debug("Ошибка LLM при генерации Word Wise (пакет %d): %s", b_idx, e)
                if not used_llm:
                    break

    if not hints:
        used_llm = False
        for word, freq, ex in candidates:
            fallback_hint = ex or (
                f"Редкое слово (встречается {freq} раз)"
                if tgt_lang.startswith("ru")
                else f"Rare word (occurs {freq}x)"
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
