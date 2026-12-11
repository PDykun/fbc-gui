"""Word Wise rare-word hint generator for FBC GUI.

Pure-Python headless module (zero PyQt6 imports) extracted from ``core/ai/xray.py``.
"""

from __future__ import annotations

import hashlib
import re
import threading
from collections import Counter
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from core.ai.cache import AiCache
from core.ai.client import LOCAL_LLM_PROVIDERS
from core.ai.http import AiCancelledError
from core.ai.xray_common import (
    _COMMON_STOPWORDS,
    _WORD_RE,
    _WORDWISE_MAX_CHUNKS,
    _XRAY_CHUNK_CHARS,
    ChapterChunk,
    WordWiseHint,
    WordWiseResult,
    XRayError,
    _build_analysis_chunks,
    _call_llm_json,
    _count_entity_occurrences,
    _explain_llm_unready,
    _find_first_sentence,
    _is_llm_ready,
    _local_chunk_chars_for_ctx,
    _resolve_xray_num_ctx,
    extract_fb2_chapters,
)
from core.logger import get_logger

logger = get_logger("ai_xray")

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
