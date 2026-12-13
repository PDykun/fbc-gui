"""Чистая headless бизнес-логика пакетных операций очереди конвертера (без зависимостей от PyQt6)."""

from __future__ import annotations

import os
from collections.abc import Mapping, MutableMapping, Sequence
from dataclasses import dataclass
from typing import Any

from core.fb2_genres import normalize_genre_list
from core.fb2_processor import (
    apply_fb2_typography,
    apply_spam_cleanup,
    copy_meta_dict,
    export_cleaned_fb2,
    get_book_xml,
    load_cleaner_rules,
    merge_library_metadata,
    parse_metadata,
    save_cleaned_xml_to_source,
    write_session_cleaned_fb2,
)
from core.logger import get_logger
from core.queue_models import (
    BookChange,
    BookStateSnapshot,
    CleanerRulesPaths,
    CleanSummary,
    CleanTargetAction,
    InspectorCleanRequest,
)
from core.queue_store import apply_bg_book_updates, snapshot_book_for_bg_task, snapshot_book_state

logger = get_logger("app")


@dataclass(frozen=True, slots=True)
class BatchCleanApplySummary:
    """Результат разбора ответа пакетного Чистильщика для применения в UI/Undo."""

    queue_changes: tuple[BookChange, ...]
    queue_revisions: tuple[tuple[str, int], ...]
    source_updated_ids: tuple[str, ...]
    skipped_clean: int
    errors: tuple[tuple[str, str], ...]
    total_removed: int
    total_orphans: int
    save_to_source: bool

    @property
    def cleaned_count(self) -> int:
        return len(self.queue_changes) + len(self.source_updated_ids)


def collect_common_batch_meta(
    files_data: Mapping[str, Mapping[str, Any]],
    item_ids: Sequence[str],
    *,
    keys: Sequence[str] = ("last", "first", "mid", "series", "lang"),
) -> dict[str, str]:
    """Возвращает общие значения метаданных по выбранным книгам (или пустую строку при расхождении)."""
    common_meta: dict[str, str] = {}
    for key in keys:
        vals: set[str] = set()
        for item_id in item_ids:
            data = files_data.get(item_id)
            if data is not None:
                vals.add(str((data.get("meta") or {}).get(key, "")))
        common_meta[key] = next(iter(vals)) if len(vals) == 1 else ""
    return common_meta


def build_batch_edit_changes(
    files_data: Mapping[str, Mapping[str, Any]],
    item_ids: Sequence[str],
    updates: Mapping[str, Any] | None,
    *,
    genre_op: tuple[str, Sequence[str]] | None = None,
) -> list[BookChange]:
    """Формирует список Undo-изменений для пакетного редактирования метаданных и жанров."""
    if not updates and genre_op is None:
        return []
    changes: list[BookChange] = []
    for item_id in item_ids:
        data = files_data.get(item_id)
        if data is None:
            continue
        before = snapshot_book_state(data)
        after_meta = copy_meta_dict(before.meta)
        if updates:
            after_meta.update(updates)
        if genre_op is not None:
            g_mode, g_codes = genre_op
            cur_genres = normalize_genre_list(after_meta.get("genres"))
            if g_mode == "replace":
                after_meta["genres"] = list(g_codes)
            elif g_mode == "add":
                after_meta["genres"] = normalize_genre_list(cur_genres + list(g_codes))
            elif g_mode == "remove":
                drop = set(g_codes)
                after_meta["genres"] = [g for g in cur_genres if g not in drop]
        after = BookStateSnapshot(
            meta=after_meta,
            meta_source=before.meta_source,
            cover_bytes=before.cover_bytes,
            cover_mime=before.cover_mime,
            cover_modified=before.cover_modified,
            cleaned_xml_path=before.cleaned_xml_path,
            content_modified=before.content_modified,
            clean_summary=before.clean_summary,
        )
        if before != after:
            changes.append(BookChange(item_id=item_id, before=before, after=after))
    return changes


def build_autonumber_changes(
    files_data: Mapping[str, Mapping[str, Any]],
    item_ids: Sequence[str],
) -> list[BookChange]:
    """Формирует список Undo-изменений для последовательной автонумерации книг в серии."""
    changes: list[BookChange] = []
    for seq_num, item_id in enumerate(item_ids, start=1):
        data = files_data.get(item_id)
        if data is None:
            continue
        before = snapshot_book_state(data)
        after_meta = copy_meta_dict(before.meta)
        after_meta["num"] = str(seq_num)
        after = BookStateSnapshot(
            meta=after_meta,
            meta_source=before.meta_source,
            cover_bytes=before.cover_bytes,
            cover_mime=before.cover_mime,
            cover_modified=before.cover_modified,
            cleaned_xml_path=before.cleaned_xml_path,
            content_modified=before.content_modified,
            clean_summary=before.clean_summary,
        )
        if before != after:
            changes.append(BookChange(item_id=item_id, before=before, after=after))
    return changes


def can_reload_meta_from_file(
    files_data: Mapping[str, Mapping[str, Any]],
    item_ids: Sequence[str],
) -> bool:
    """Проверяет, есть ли среди выбранных книг те, чьи метаданные отличаются от исходного файла."""
    for item_id in item_ids:
        data = files_data.get(item_id)
        if data is None:
            continue
        orig = data.get("orig_meta")
        if isinstance(orig, dict) and (data.get("meta") != orig or data.get("meta_source") == "library"):
            return True
    return False


def can_apply_library_meta(
    files_data: Mapping[str, Mapping[str, Any]],
    item_ids: Sequence[str],
) -> bool:
    """Проверяет, можно ли применить метаданные библиотеки (library_priority) к выбранным книгам."""
    for item_id in item_ids:
        data = files_data.get(item_id)
        if data is None:
            continue
        lib_meta = data.get("library_meta")
        if not isinstance(lib_meta, dict) or not lib_meta:
            continue
        base_file_meta = data.get("orig_meta") or data.get("meta") or {}
        merged = merge_library_metadata(base_file_meta, lib_meta, policy="library_priority")
        if data.get("meta") != merged:
            return True
    return False


def build_library_meta_changes(
    files_data: Mapping[str, Mapping[str, Any]],
    item_ids: Sequence[str],
) -> list[BookChange]:
    """Формирует список Undo-изменений для применения метаданных библиотеки (library_priority)."""
    changes: list[BookChange] = []
    for item_id in item_ids:
        data = files_data.get(item_id)
        if data is None:
            continue
        lib_meta = data.get("library_meta")
        if not isinstance(lib_meta, dict) or not lib_meta:
            continue
        base_file_meta = data.get("orig_meta") or data.get("meta") or {}
        merged = merge_library_metadata(base_file_meta, lib_meta, policy="library_priority")
        before = snapshot_book_state(data)
        after = BookStateSnapshot(
            meta=copy_meta_dict(merged),
            meta_source="library" if merged != base_file_meta else "file",
            cover_bytes=before.cover_bytes,
            cover_mime=before.cover_mime,
            cover_modified=before.cover_modified,
            cleaned_xml_path=before.cleaned_xml_path,
            content_modified=before.content_modified,
            clean_summary=before.clean_summary,
        )
        if before != after:
            changes.append(BookChange(item_id=item_id, before=before, after=after))
    return changes


def split_reload_meta_targets(
    files_data: Mapping[str, Mapping[str, Any]],
    item_ids: Sequence[str],
) -> tuple[list[BookChange], list[tuple[str, dict[str, Any]]]]:
    """Разделяет книги на мгновенное восстановление из ``orig_meta`` и фоновое чтение XML.

    Возвращает ``(immediate_changes, bg_snapshots)``, где ``bg_snapshots`` — список пар
    ``(item_id, snap_dict)`` для чтения в фоновом воркере без блокировки UI-потока.
    """
    immediate_changes: list[BookChange] = []
    bg_targets: list[tuple[str, dict[str, Any]]] = []
    for item_id in item_ids:
        data = files_data.get(item_id)
        if data is None:
            continue
        file_meta = data.get("orig_meta")
        if isinstance(file_meta, dict) and file_meta:
            before = snapshot_book_state(data)
            after = BookStateSnapshot(
                meta=copy_meta_dict(file_meta),
                meta_source="file",
                cover_bytes=before.cover_bytes,
                cover_mime=before.cover_mime,
                cover_modified=before.cover_modified,
                cleaned_xml_path=before.cleaned_xml_path,
                content_modified=before.content_modified,
                clean_summary=before.clean_summary,
            )
            if before != after:
                immediate_changes.append(BookChange(item_id=item_id, before=before, after=after))
        else:
            bg_targets.append((item_id, snapshot_book_for_bg_task(data, item_id=item_id).to_dict()))
    return immediate_changes, bg_targets


def read_missing_file_metadata_batch(
    targets: Sequence[tuple[str, Mapping[str, Any]]],
) -> list[tuple[str, dict[str, Any]]]:
    """Читает метаданные из исходных файлов для книг без кэшированного ``orig_meta`` (для фона)."""
    parsed: list[tuple[str, dict[str, Any]]] = []
    for item_id, snap in targets:
        try:
            xml_bytes = get_book_xml(dict(snap))
            file_meta = parse_metadata(xml_bytes) if xml_bytes else None
        except Exception as exc:
            logger.warning(
                "Не удалось прочитать метаданные из файла (%s): %s",
                snap.get("display_name") or snap.get("path"),
                exc,
            )
            file_meta = None
        if isinstance(file_meta, dict) and file_meta:
            parsed.append((item_id, copy_meta_dict(file_meta)))
    return parsed


def build_reload_meta_changes_from_parsed(
    files_data: Mapping[str, Mapping[str, Any]],
    parsed_pairs: Sequence[tuple[str, Mapping[str, Any]]],
) -> list[BookChange]:
    """Собирает ``BookChange`` на основе метаданных, прочитанных из файлов в фоновом потоке."""
    changes: list[BookChange] = []
    for item_id, file_meta in parsed_pairs:
        data = files_data.get(item_id)
        if data is None or not isinstance(file_meta, Mapping) or not file_meta:
            continue
        before = snapshot_book_state(data)
        after = BookStateSnapshot(
            meta=copy_meta_dict(dict(file_meta)),
            meta_source="file",
            cover_bytes=before.cover_bytes,
            cover_mime=before.cover_mime,
            cover_modified=before.cover_modified,
            cleaned_xml_path=before.cleaned_xml_path,
            content_modified=before.content_modified,
            clean_summary=before.clean_summary,
        )
        if before != after:
            changes.append(BookChange(item_id=item_id, before=before, after=after))
    return changes


def build_omnibus_default_path(
    items: Sequence[Mapping[str, Any]],
    omnibus_suffix: str,
    *,
    ext: str = ".fb2",
) -> str:
    """Формирует путь по умолчанию для сохранения объединённого тома (FB2 или CBZ Омнибуса)."""
    first = items[0]
    first_meta = first.get("meta") or {}
    base_dir = os.path.dirname(os.path.abspath(str(first.get("path") or "")))
    default_stem = str(first_meta.get("series") or first_meta.get("title") or "omnibus").strip()
    safe_stem = "".join(ch for ch in default_stem if ch not in '<>:"/\\|?*').strip() or "omnibus"
    clean_ext = ext if str(ext).startswith(".") else f".{ext}"
    return os.path.join(base_dir, f"{safe_stem} ({omnibus_suffix}){clean_ext}")


def build_reset_clean_change(
    item_id: str,
    live_data: Mapping[str, Any],
) -> BookChange | None:
    """Формирует Undo-изменение для сброса временной очистки контента книги в очереди."""
    before = snapshot_book_state(live_data)
    after = BookStateSnapshot(
        meta=copy_meta_dict(before.meta),
        meta_source=before.meta_source,
        cover_bytes=before.cover_bytes,
        cover_mime=before.cover_mime,
        cover_modified=before.cover_modified,
        cleaned_xml_path="",
        content_modified=False,
        clean_summary=None,
    )
    return BookChange(item_id=item_id, before=before, after=after) if before != after else None


def run_inspector_clean_pipeline(
    snap: Mapping[str, Any],
    request: InspectorCleanRequest,
    *,
    rules_paths: CleanerRulesPaths,
    lang: str = "ru",
) -> dict[str, Any]:
    """Выполняет фоновый пайплайн чистки/типографики одной книги из Инспектора."""
    snap_dict = dict(snap)
    orig_xml_bytes = get_book_xml(snap_dict)
    base_xml_bytes = request.edited_xml_bytes if request.edited_xml_bytes else orig_xml_bytes
    if not base_xml_bytes:
        raise RuntimeError("Не удалось прочитать исходный FB2")
    old_size_bytes = len(orig_xml_bytes or base_xml_bytes)

    if request.selected_match_ids:
        rules = load_cleaner_rules(
            bundled_path=rules_paths.bundled_path,
            user_rules_path=rules_paths.user_path,
        )
        cleaned_bytes, stats = apply_spam_cleanup(
            base_xml_bytes,
            list(request.selected_match_ids),
            rules=rules,
            matches=list(request.spam_matches) if request.spam_matches else None,
            remove_orphan_binaries=request.remove_orphan_binaries,
            lang=lang,
        )
        stats["old_size"] = old_size_bytes
    else:
        cleaned_bytes = base_xml_bytes
        stats = {
            "removed_sections": 0,
            "removed_paragraphs": 0,
            "removed_annotation_paragraphs": 0,
            "removed_orphan_binaries": 0,
            "total_removed": 0,
            "old_size": old_size_bytes,
            "new_size": len(cleaned_bytes),
        }

    typo_opts = request.typography_options
    if typo_opts is not None and typo_opts.any_enabled():
        typo_res = apply_fb2_typography(cleaned_bytes, options=typo_opts, max_samples=0)
        cleaned_bytes = typo_res.xml_bytes
        stats["new_size"] = len(cleaned_bytes)
        stats["typography"] = typo_res.to_stats_dict()

    if request.action == CleanTargetAction.APPLY_QUEUE:
        ovl_path = write_session_cleaned_fb2(
            cleaned_bytes,
            item_id=request.item_id,
            revision=request.revision,
        )
        return {
            "action": CleanTargetAction.APPLY_QUEUE.value,
            "overlay_path": ovl_path,
            "stats": stats,
            "rev": request.revision,
        }
    if request.action == CleanTargetAction.SAVE_SOURCE:
        updates = save_cleaned_xml_to_source(snap_dict, cleaned_bytes, mutate=False)
        return {
            "action": CleanTargetAction.SAVE_SOURCE.value,
            "updates": updates,
            "stats": stats,
        }
    saved_path = export_cleaned_fb2(cleaned_bytes, request.export_dest)
    return {
        "action": CleanTargetAction.EXPORT_FB2.value,
        "export_path": saved_path,
        "stats": stats,
    }


def build_inspector_queue_clean_change(
    item_id: str,
    live_data: Mapping[str, Any],
    *,
    overlay_path: str,
    stats: Mapping[str, Any] | None,
) -> BookChange:
    """Формирует ``BookChange`` для применения очищенного оверлея к книге в очереди."""
    prev_summary = CleanSummary.from_mapping(live_data.get("clean_summary")) or CleanSummary()
    merged_summary = prev_summary.merged_with(stats)
    before = snapshot_book_state(live_data)
    after = BookStateSnapshot(
        meta=copy_meta_dict(before.meta),
        meta_source=before.meta_source,
        cover_bytes=before.cover_bytes,
        cover_mime=before.cover_mime,
        cover_modified=before.cover_modified,
        cleaned_xml_path=overlay_path,
        content_modified=True,
        clean_summary=merged_summary,
    )
    return BookChange(item_id=item_id, before=before, after=after)


def apply_batch_clean_payload(
    files_data: MutableMapping[str, dict[str, Any]],
    res: Mapping[str, Any],
) -> BatchCleanApplySummary:
    """Разбирает результат пакетного Чистильщика, формирует Undo-изменения и обновляет source-книги."""
    cleaned_items = list(res.get("cleaned_items") or [])
    skipped_clean = int(res.get("skipped_clean", 0) or 0)
    raw_errors = list(res.get("errors") or [])
    errors = tuple((str(name), str(msg)) for name, msg in raw_errors)
    total_removed = int(res.get("total_removed", 0) or 0)
    total_orphans = int(res.get("total_orphans", 0) or 0)
    save_to_source = bool(res.get("save_to_source", False))

    queue_changes: list[BookChange] = []
    queue_revisions: list[tuple[str, int]] = []
    source_updated_ids: list[str] = []

    for entry in cleaned_items:
        iid = entry.get("item_id")
        if iid is None:
            continue
        live_data = files_data.get(iid)
        if live_data is None:
            continue
        stats = entry.get("stats") or {}
        action = entry.get("action")
        if action == CleanTargetAction.APPLY_QUEUE.value:
            rev = int(entry.get("rev", 1) or 1)
            live_data["_clean_rev"] = rev
            queue_revisions.append((iid, rev))
            queue_changes.append(
                build_inspector_queue_clean_change(
                    iid,
                    live_data,
                    overlay_path=str(entry.get("overlay_path") or ""),
                    stats=stats,
                )
            )
        elif action == CleanTargetAction.SAVE_SOURCE.value:
            updated = apply_bg_book_updates(files_data, iid, entry.get("updates"))
            if updated is not None:
                updated["converted_outputs"] = []
                source_updated_ids.append(iid)

    return BatchCleanApplySummary(
        queue_changes=tuple(queue_changes),
        queue_revisions=tuple(queue_revisions),
        source_updated_ids=tuple(source_updated_ids),
        skipped_clean=skipped_clean,
        errors=errors,
        total_removed=total_removed,
        total_orphans=total_orphans,
        save_to_source=save_to_source,
    )
