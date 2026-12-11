"""Shared data models, constants, FB2 chapter extraction, chunking, and LLM JSON helpers for X-Ray & Word Wise.

Pure-Python headless module (zero PyQt6 imports) extracted from ``core/ai/xray.py``.
"""

from __future__ import annotations

import json
import re
import sys
import threading
import xml.etree.ElementTree as ET
from collections import Counter
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from typing import Any

from core.ai.client import LOCAL_LLM_PROVIDERS, chat_completion
from core.fb2.xml_io import (
    _find_title_info,
    _local_tag,
    _parse_fb2_root,
    _qtag,
)


def _xray_hook(name: str, default: Any) -> Any:
    """Resolve a monkeypatchable symbol via ``core.ai.xray`` when loaded."""
    mod = sys.modules.get("core.ai.xray")
    return getattr(mod, name, default) if mod is not None else default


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

_RU_CASE_SUFFIXES = (
    "ами", "ями", "ого", "его", "ому", "ему", "ыми", "ими",
    "ов", "ев", "ёв", "ей", "ам", "ям", "ах", "ях", "ом", "ем", "ой", "ей",
    "а", "я", "у", "ю", "е", "и", "ы", "ь",
)

_XRAY_CHUNK_CHARS = 9000
_XRAY_LOCAL_CHUNK_CHARS = 3000
_XRAY_CHUNK_OVERLAP = 300
_XRAY_MAX_CHUNKS = 80
_XRAY_REDUCE_BATCH_SIZE = 50
_XRAY_LOCAL_REDUCE_BATCH_SIZE = 25
_WORDWISE_MAX_CHUNKS = 40
_XRAY_DEFAULT_OLLAMA_NUM_CTX = 4096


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


def _is_llm_ready(app_settings: Mapping[str, Any] | None) -> bool:
    from core.ai.capabilities import get_llm_status

    return get_llm_status(app_settings).ready


def _explain_llm_unready(app_settings: Mapping[str, Any] | None, lang: str = "ru") -> str:
    from core.ai.capabilities import get_llm_status

    return get_llm_status(app_settings, lang=lang).message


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
    llm_call = _xray_hook("chat_completion", chat_completion)
    raw = llm_call(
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
    raw_retry = llm_call(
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
