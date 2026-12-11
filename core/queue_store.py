"""Чистое хранилище и операции состояния очереди книг (без зависимостей от PyQt6)."""

from __future__ import annotations

import os
from collections.abc import Mapping, MutableMapping, Sequence
from typing import Any

from core.fb2_processor import copy_meta_dict, find_duplicate_item_ids
from core.queue_models import BookBgSnapshot, BookStateSnapshot, CleanSummary

BG_BOOK_UPDATE_KEYS: tuple[str, ...] = (
    "orig_meta",
    "orig_cover_bytes",
    "orig_cover_mime",
    "cover_modified",
    "warnings",
    "cleaned_xml_path",
    "content_modified",
    "clean_summary",
)


def snapshot_book_state(data: Mapping[str, Any]) -> BookStateSnapshot:
    """Создаёт иммутабельный снимок редактируемого состояния книги для Undo/Redo."""
    return BookStateSnapshot.from_book_data(data)


def snapshot_book_state_dict(data: Mapping[str, Any]) -> dict[str, Any]:
    """Создаёт словарь-снимок редактируемого состояния книги (совместимый с Undo/Redo)."""
    return BookStateSnapshot.from_book_data(data).to_dict()


def snapshot_book_for_bg_task(data: Mapping[str, Any], *, item_id: str = "") -> BookBgSnapshot:
    """Создаёт потокобезопасный снимок книги для передачи в фоновый поток."""
    return BookBgSnapshot.from_book_data(data, item_id=item_id)


def apply_bg_book_updates(
    files_data: MutableMapping[str, dict[str, Any]],
    item_id: str,
    updates: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    """Применяет подтверждённые обновления из фонового потока к живой записи в files_data."""
    data = files_data.get(item_id)
    if data is None or not isinstance(updates, Mapping):
        return None
    for key in BG_BOOK_UPDATE_KEYS:
        if key not in updates:
            continue
        val = updates[key]
        if key == "orig_meta" and isinstance(val, Mapping):
            data[key] = copy_meta_dict(dict(val))
        elif key == "warnings" and isinstance(val, (list, tuple)):
            data[key] = list(val)
        elif key == "clean_summary":
            parsed = CleanSummary.from_mapping(val)
            data[key] = parsed.to_dict() if parsed is not None else (dict(val) if isinstance(val, Mapping) else val)
        else:
            data[key] = val
    if "xml" in updates and "xml" in data:
        data["xml"] = updates["xml"]
    return data


def compute_reorder(
    before_order: Sequence[str],
    visible_rows: Sequence[int],
    selected_rows: Sequence[int],
    delta: int,
) -> tuple[list[str], list[str]] | None:
    """Вычисляет новый порядок item_id при сдвиге выбранных видимых строк вверх (delta<0) или вниз (delta>0).

    Возвращает ``(after_order, selected_ids)`` или ``None``, если сдвиг невозможен/ничего не меняет.
    """
    if delta == 0 or not selected_rows or len(visible_rows) < 2:
        return None
    row_count = len(before_order)
    vis_list = [int(r) for r in visible_rows if 0 <= int(r) < row_count]
    if len(vis_list) < 2:
        return None
    vis_pos = {r: idx for idx, r in enumerate(vis_list)}
    sel_rows = sorted({int(r) for r in selected_rows if int(r) in vis_pos})
    if not sel_rows:
        return None
    sel_vis_indices = [vis_pos[r] for r in sel_rows]
    if delta < 0 and sel_vis_indices[0] <= 0:
        return None
    if delta > 0 and sel_vis_indices[-1] >= len(vis_list) - 1:
        return None

    after_order = list(before_order)
    step = -1 if delta < 0 else 1
    ordered_vis = sel_vis_indices if step < 0 else list(reversed(sel_vis_indices))
    selected_ids = [before_order[r] for r in sel_rows]
    for vi in ordered_vis:
        src_row = vis_list[vi]
        dst_row = vis_list[vi + step]
        after_order[src_row], after_order[dst_row] = after_order[dst_row], after_order[src_row]

    if after_order == list(before_order):
        return None
    return after_order, selected_ids


def apply_organize_relocation(
    files_data: MutableMapping[str, dict[str, Any]],
    path_map: Mapping[str, str],
) -> list[str]:
    """Обновляет ``path``, ``source_key`` и ``display_name`` книг после перемещения исходных файлов.

    Возвращает список ``item_id``, которые были обновлены.
    """
    if not path_map:
        return []
    updated_ids: list[str] = []
    for item_id, data in files_data.items():
        old_abs = os.path.abspath(data.get("path", ""))
        if old_abs not in path_map:
            continue
        new_path = path_map[old_abs]
        data["path"] = new_path
        entry = data.get("archive_entry")
        base = os.path.basename(new_path)
        if entry:
            data["source_key"] = f"{new_path}::{entry}"
            if " / " in (data.get("display_name") or ""):
                entry_name = os.path.basename(entry.replace("\\", "/"))
                data["display_name"] = f"{base} / {entry_name}"
            else:
                data["display_name"] = base
        else:
            data["source_key"] = new_path
            data["display_name"] = base
        updated_ids.append(item_id)
    return updated_ids


def collect_existing_source_keys(files_data: Mapping[str, Mapping[str, Any]]) -> set[str]:
    """Собирает множество уникальных ключей источников уже находящихся в очереди книг."""
    return {
        str(d.get("source_key") or os.path.abspath(d["path"]))
        for d in files_data.values()
        if d.get("source_key") or d.get("path")
    }


def prepare_imported_entries(
    imported_items: Sequence[dict[str, Any]],
    files_data: Mapping[str, Mapping[str, Any]],
    start_item_id: int,
) -> tuple[list[tuple[str, dict[str, Any]]], int]:
    """Отфильтровывает дубликаты по ``source_key`` и выделяет новые ``item_id`` для импортированных книг.

    Возвращает ``(prepared_pairs, new_last_item_id)`` без мутации ``files_data``.
    """
    existing_keys = collect_existing_source_keys(files_data)
    next_id = int(start_item_id)
    prepared: list[tuple[str, dict[str, Any]]] = []
    for entry in imported_items:
        source_key = entry.get("source_key") or (os.path.abspath(entry["path"]) if entry.get("path") else "")
        if not source_key or source_key in existing_keys:
            continue
        existing_keys.add(source_key)
        next_id += 1
        item_id = str(next_id)
        entry["item_id"] = item_id
        prepared.append((item_id, entry))
    return prepared, next_id


def refresh_duplicates(files_data: MutableMapping[str, dict[str, Any]]) -> set[str]:
    """Пересчитывает флаг ``is_duplicate`` для всех записей очереди и возвращает множество дубликатов."""
    dup_ids = find_duplicate_item_ids(files_data)
    for iid, data in files_data.items():
        data["is_duplicate"] = iid in dup_ids
    return dup_ids


class QueueStore:
    """Репозиторий-обёртка над словарём очереди ``files_data`` для явного DI в сервисы."""

    def __init__(self, files_data: dict[str, dict[str, Any]] | None = None, *, start_item_id: int = 0) -> None:
        self._files_data: dict[str, dict[str, Any]] = files_data if files_data is not None else {}
        self._next_item_id: int = int(start_item_id)

    @property
    def files_data(self) -> dict[str, dict[str, Any]]:
        return self._files_data

    @property
    def next_item_id(self) -> int:
        return self._next_item_id

    def get(self, item_id: str) -> dict[str, Any] | None:
        return self._files_data.get(item_id)

    def snapshot_state(self, item_id: str) -> BookStateSnapshot | None:
        data = self._files_data.get(item_id)
        return snapshot_book_state(data) if data is not None else None

    def snapshot_for_bg(self, item_id: str) -> BookBgSnapshot | None:
        data = self._files_data.get(item_id)
        return snapshot_book_for_bg_task(data, item_id=item_id) if data is not None else None

    def apply_bg_updates(self, item_id: str, updates: Mapping[str, Any] | None) -> dict[str, Any] | None:
        return apply_bg_book_updates(self._files_data, item_id, updates)

    def apply_relocation(self, path_map: Mapping[str, str]) -> list[str]:
        return apply_organize_relocation(self._files_data, path_map)

    def existing_source_keys(self) -> set[str]:
        return collect_existing_source_keys(self._files_data)

    def register_imported(self, imported_items: Sequence[dict[str, Any]]) -> list[tuple[str, dict[str, Any]]]:
        prepared, self._next_item_id = prepare_imported_entries(
            imported_items,
            self._files_data,
            self._next_item_id,
        )
        for item_id, entry in prepared:
            self._files_data[item_id] = entry
        return prepared

    def refresh_duplicates(self) -> set[str]:
        return refresh_duplicates(self._files_data)

    def reorder_dict(self, ordered_ids: Sequence[str]) -> list[str]:
        existing_order = [iid for iid in ordered_ids if iid in self._files_data]
        remaining = [iid for iid in self._files_data if iid not in existing_order]
        final_order = existing_order + remaining
        rebuilt = {iid: self._files_data[iid] for iid in final_order}
        self._files_data.clear()
        self._files_data.update(rebuilt)
        return final_order
