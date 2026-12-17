"""3-уровневое сопоставление книг с ридера и применение плана обратной синхронизации."""

from __future__ import annotations

import re
import unicodedata

from core.reader_sync.models import (
    DeviceHighlightRecord,
    DeviceReadingRecord,
    DeviceSyncSnapshot,
    PlannedBookUpdate,
    ReverseSyncPlan,
    ReverseSyncResult,
)
from core.user_state import (
    UserStateStore,
    compute_target_status_and_progress,
    make_book_key,
    make_fallback_fp,
    utc_now_iso,
)

_MULTI_EXT_RE = re.compile(
    r"(?:\.kepub\.epub|\.fb2\.zip|\.epub|\.kepub|\.fb2|\.mobi|\.azw3|\.azw|\.pdf|\.cbz|\.cbr)$",
    re.IGNORECASE,
)
_LEADING_NUM_RE = re.compile(r"^\s*\d{1,3}[\s._-]+")
_SEP_RE = re.compile(r"[._]+")

_CYR_TO_LAT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e",
    "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "kh", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "shch",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
}


def _normalize_text(text: str | None) -> str:
    if not text:
        return ""
    nfc = unicodedata.normalize("NFC", str(text))
    return " ".join(nfc.strip().lower().split())


def _translit_ru(text: str) -> str:
    low = _normalize_text(text)
    return "".join(_CYR_TO_LAT.get(ch, ch) for ch in low)


def _strip_book_extension(filename: str) -> str:
    stem = str(filename or "").strip()
    if not stem:
        return ""
    return _MULTI_EXT_RE.sub("", stem).strip()


def _parse_filename_candidates(filename: str) -> list[tuple[str, str]]:
    """Извлекает пары ``(title_cand, author_cand)`` из имени файла (включая режимы keep/original)."""
    stem = _strip_book_extension(filename)
    if not stem:
        return []
    candidates: list[tuple[str, str]] = []
    # Формат "Author - Title" или "Author - Series 01 - Title"
    if " - " in stem:
        parts = [p.strip() for p in stem.split(" - ") if p.strip()]
        if len(parts) >= 2:
            candidates.append((parts[-1], parts[0]))
            candidates.append((parts[0], parts[-1]))
    # Очищенный stem (заменяем подчёркивания/точки и убираем ведущий номер серии)
    clean_stem = " ".join(_SEP_RE.sub(" ", stem).split())
    no_num = _LEADING_NUM_RE.sub("", clean_stem).strip()
    if no_num and no_num != clean_stem:
        candidates.append((no_num, ""))
    if clean_stem:
        candidates.append((clean_stem, ""))
    if stem != clean_stem:
        candidates.append((stem, ""))
    return candidates


def _author_matches(device_author: str, candidate_author: str) -> bool:
    dev = _normalize_text(device_author)
    cand = _normalize_text(candidate_author)
    if not dev or not cand:
        return True
    dev_tokens = {t for t in re.split(r"[\s,.;]+", dev) if len(t) >= 2}
    cand_tokens = {t for t in re.split(r"[\s,.;]+", cand) if len(t) >= 2}
    if dev_tokens & cand_tokens:
        return True
    # Проверка транслитерации (например, латинизированный автор на ридере vs кириллица в каталоге)
    dev_lat = {t for t in re.split(r"[\s,.;]+", _translit_ru(dev)) if len(t) >= 2}
    cand_lat = {t for t in re.split(r"[\s,.;]+", _translit_ru(cand)) if len(t) >= 2}
    return bool(dev_lat & cand_lat)


def _lookup_catalogs(
    title: str,
    author: str,
    *,
    online_catalog=None,
    inpx_index=None,
) -> str | None:
    """Ищет книгу в онлайн-каталоге и локальном INPX-индексе по названию и автору."""
    t_norm = _normalize_text(title)
    if not t_norm:
        return None

    if online_catalog is not None and hasattr(online_catalog, "find_books_by_title_author_low"):
        try:
            hits = online_catalog.find_books_by_title_author_low(t_norm, author, limit=5)
            for b in hits:
                if _author_matches(author, getattr(b, "author_display", "")):
                    return f"lib:{b.source_id}:{b.remote_id}"
            if len(hits) == 1 and not author:
                b = hits[0]
                return f"lib:{b.source_id}:{b.remote_id}"
        except Exception:
            pass

    if inpx_index is not None and hasattr(inpx_index, "find_books_by_title_author_low"):
        try:
            rows = inpx_index.find_books_by_title_author_low(t_norm, author, limit=5)
            for r in rows:
                if _author_matches(author, str(r.get("author") or "")):
                    key = make_book_key(r)
                    if not key.startswith("fp:"):
                        return key
            if len(rows) == 1 and not author:
                key = make_book_key(rows[0])
                if not key.startswith("fp:"):
                    return key
        except Exception:
            pass

    return None


def match_device_record(
    record: DeviceReadingRecord,
    user_state: UserStateStore,
    *,
    inpx_index=None,
    online_catalog=None,
) -> tuple[str, str, str, bool]:
    """3-уровневое сопоставление книги ридера с каталогом FBC.

    Возвращает ``(book_key, fallback_fp, match_tier, is_unlinked)``.
    """
    fallback_fp = make_fallback_fp(record.author, record.title)

    # Уровень 1 (exact): явная привязка из device_book_links
    link = user_state.get_device_book_link(record.device_family, record.external_id)
    if link is not None and link.book_key:
        return link.book_key, fallback_fp, "exact", link.book_key.startswith("fp:")

    # Уровень 2 (metadata): fallback_fp в user_state или поиск по title/author в каталогах
    existing_by_fp = user_state.get_item(fallback_fp=fallback_fp)
    if existing_by_fp is not None and existing_by_fp.book_key and not existing_by_fp.book_key.startswith("fp:"):
        return existing_by_fp.book_key, fallback_fp, "metadata", False

    cat_key = _lookup_catalogs(
        record.title,
        record.author,
        online_catalog=online_catalog,
        inpx_index=inpx_index,
    )
    if cat_key:
        return cat_key, fallback_fp, "metadata", False

    # Уровень 3 (filename): нормализованное имя файла (включая режимы keep / original)
    if record.filename:
        for cand_title, cand_author in _parse_filename_candidates(record.filename):
            eff_author = cand_author or record.author
            fn_fp = make_fallback_fp(eff_author, cand_title)
            existing_fn = user_state.get_item(fallback_fp=fn_fp)
            if existing_fn is not None and existing_fn.book_key and not existing_fn.book_key.startswith("fp:"):
                return existing_fn.book_key, fallback_fp, "filename", False
            fn_key = _lookup_catalogs(
                cand_title,
                eff_author,
                online_catalog=online_catalog,
                inpx_index=inpx_index,
            )
            if fn_key:
                return fn_key, fallback_fp, "filename", False

    # Фолбэк: сохраняем под fp:, чтобы не терять цитаты и прогресс (потом можно связать через migrate_book_key)
    return fallback_fp, fallback_fp, "unlinked", True


def build_reverse_sync_plan(
    snapshot: DeviceSyncSnapshot,
    user_state: UserStateStore,
    *,
    inpx_index=None,
    online_catalog=None,
    conflict_policy: str = "newest",
) -> ReverseSyncPlan:
    """Строит план обратной синхронизации без записи в user_state.db."""
    hl_by_book: dict[str, list[DeviceHighlightRecord]] = {}
    for hl in snapshot.highlights:
        hl_by_book.setdefault(hl.external_book_id, []).append(hl)

    source_device = snapshot.device_id or snapshot.device_family
    existing_uids = user_state.get_existing_highlight_uids(source_device)

    updates: list[PlannedBookUpdate] = []
    for rec in snapshot.records:
        book_key, fallback_fp, match_tier, is_unlinked = match_device_record(
            rec,
            user_state,
            inpx_index=inpx_index,
            online_catalog=online_catalog,
        )
        existing = user_state.get_item(book_key, fallback_fp=fallback_fp)
        cur_status = existing.status if existing is not None else None
        cur_progress = existing.progress_pct if existing is not None else 0

        target_status, target_progress, state_changed, _reason = compute_target_status_and_progress(
            existing,
            progress_pct=rec.progress_pct if rec.progress_pct is not None else 0,
            status_hint=rec.status,
            device_updated_at=rec.last_read_at,
            conflict_policy=conflict_policy,
        )
        status_changed = bool(state_changed and target_status != cur_status)
        progress_changed = bool(state_changed and target_progress != cur_progress)

        book_hls = tuple(hl_by_book.get(rec.external_id, ()))
        new_hl_count = sum(1 for h in book_hls if h.external_uid not in existing_uids)

        if not status_changed and not progress_changed and new_hl_count == 0:
            continue

        updates.append(
            PlannedBookUpdate(
                book_key=book_key,
                fallback_fp=fallback_fp,
                title=rec.title,
                author=rec.author,
                external_id=rec.external_id,
                device_family=rec.device_family,
                match_tier=match_tier,
                is_unlinked=is_unlinked,
                current_status=cur_status,
                current_progress=cur_progress,
                target_status=target_status,
                target_progress=target_progress,
                status_changed=status_changed,
                progress_changed=progress_changed,
                new_highlights_count=new_hl_count,
                total_device_highlights=len(book_hls),
                highlights=book_hls,
                last_read_at=rec.last_read_at,
                selected_by_default=True,
                source_device=source_device,
            )
        )

    return ReverseSyncPlan(
        device_family=snapshot.device_family,
        device_id=snapshot.device_id,
        device_name=snapshot.device_name,
        source_path=snapshot.source_path,
        conflict_policy=conflict_policy,
        updates=tuple(updates),
        total_device_books=len(snapshot.records),
        total_device_highlights=len(snapshot.highlights),
        warnings=snapshot.warnings,
    )


def apply_reverse_sync_plan(
    plan: ReverseSyncPlan,
    user_state: UserStateStore,
    *,
    selected_external_ids: set[str] | None = None,
    now_iso: str | None = None,
) -> ReverseSyncResult:
    """Применяет выбранные обновления плана к ``user_state.db`` и обновляет ``sync_cursors``."""
    from core.user_state import BookHighlight

    ts = now_iso or utc_now_iso()
    default_source = plan.device_id or plan.device_family

    books_updated = 0
    hl_inserted = 0
    hl_updated = 0
    links_saved = 0
    unlinked_books = 0

    for upd in plan.updates:
        if selected_external_ids is not None and upd.external_id not in selected_external_ids:
            continue

        eff_source = upd.source_device or default_source

        if upd.status_changed or upd.progress_changed:
            _item, applied, _reason = user_state.apply_device_progress(
                upd.book_key,
                progress_pct=upd.target_progress,
                status_hint=upd.target_status,
                fallback_fp=upd.fallback_fp,
                source_device=eff_source,
                device_updated_at=upd.last_read_at,
                conflict_policy=plan.conflict_policy,
                now_iso=ts,
            )
            if applied:
                books_updated += 1

        if upd.highlights:
            hl_models = [
                BookHighlight(
                    id=None,
                    book_key=upd.book_key,
                    source_device=eff_source,
                    external_uid=h.external_uid,
                    kind=h.kind,
                    quote_text=h.quote_text,
                    note_text=h.note_text,
                    chapter=h.chapter,
                    location=h.location,
                    progress_pct=h.progress_pct,
                    color=h.color,
                    created_at=h.created_at,
                    updated_at=h.updated_at or ts,
                )
                for h in upd.highlights
            ]
            ins, mod = user_state.upsert_highlights(hl_models)
            hl_inserted += ins
            hl_updated += mod

        if upd.is_unlinked:
            unlinked_books += 1
        else:
            confidence = "exact" if upd.match_tier == "exact" else ("fingerprint" if upd.match_tier == "metadata" else "filename")
            user_state.link_device_book(
                upd.device_family,
                upd.external_id,
                upd.book_key,
                confidence=confidence,
                now_iso=ts,
            )
            links_saved += 1

    user_state.set_sync_cursor(
        default_source,
        last_synced_at=ts,
        last_cursor=ts,
        stats={
            "books_updated": books_updated,
            "highlights_inserted": hl_inserted,
            "highlights_updated": hl_updated,
            "links_saved": links_saved,
            "unlinked_books": unlinked_books,
        },
    )

    return ReverseSyncResult(
        books_updated=books_updated,
        highlights_inserted=hl_inserted,
        highlights_updated=hl_updated,
        links_saved=links_saved,
        unlinked_books=unlinked_books,
    )
