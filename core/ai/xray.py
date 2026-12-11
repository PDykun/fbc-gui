"""Spoiler-free X-Ray glossary & Word Wise generator for FBC GUI.

Pure-Python headless facade & X-Ray Map-Reduce orchestrator (zero PyQt6 imports)
delegating to focused submodules:

- ``core.ai.xray_common`` — shared data models, constants, FB2 chapter extraction, chunking, and LLM JSON helpers.
- ``core.ai.xray_wordwise`` — Word Wise rare-word candidate extraction and LLM hint generation.
- ``core.ai.xray_export`` — idempotent FB2 glossary section injection and Kindle SQLite sidecar export.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
from collections import Counter
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from core.ai.cache import AiCache
from core.ai.client import (
    LOCAL_LLM_PROVIDERS,
    chat_completion,  # noqa: F401
)
from core.ai.http import AiCancelledError
from core.ai.xray_common import (
    _COMMON_STOPWORDS,
    _NON_NAME_PREFIXES,
    _PROPER_PHRASE_RE,
    _VALID_CATEGORIES,
    _XRAY_CHUNK_CHARS,
    _XRAY_LOCAL_REDUCE_BATCH_SIZE,
    _XRAY_REDUCE_BATCH_SIZE,
    WORDWISE_SECTION_ID,  # noqa: F401
    XRAY_SECTION_ID,  # noqa: F401
    ChapterChunk,
    WordWiseHint,
    WordWiseResult,
    XRayEntity,
    XRayError,
    XRayGlossary,
    _build_analysis_chunks,
    _call_llm_json,
    _count_entity_occurrences,
    _explain_llm_unready,
    _extract_json_object,  # noqa: F401
    _find_first_sentence,
    _find_main_body,  # noqa: F401
    _is_llm_ready,
    _local_chunk_chars_for_ctx,
    _offline_stem_key,
    _RawEntityRecord,
    _resolve_xray_num_ctx,
    _split_chapter_text,  # noqa: F401
    extract_fb2_chapters,
)
from core.ai.xray_export import (
    export_kindle_xray_sqlite,
    inject_xray_and_wordwise_into_fb2,
)
from core.ai.xray_wordwise import generate_wordwise_hints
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
                cache.set(
                    cache_key,
                    "xray",
                    result.to_dict(),
                    meta={"title": book_title[:200], "count": len(entities), "book_hash": xml_hash[:24]},
                )
        except Exception as e:
            logger.debug("Ошибка записи X-Ray в AI-кэш: %s", e)

    return result
