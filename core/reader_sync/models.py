"""Headless-модели обратной синхронизации с ридеров (Two-Way Sync, без PyQt6)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class DeviceReadingRecord:
    """Снимок статуса и прогресса чтения одной книги с устройства."""

    device_family: str
    external_id: str
    title: str
    author: str = ""
    filename: str = ""
    rel_path: str = ""
    status: str | None = None  # "want" | "reading" | "read" | None
    progress_pct: int | None = None
    last_read_at: str | None = None
    is_finished: bool = False


@dataclass(frozen=True)
class DeviceHighlightRecord:
    """Снимок одной цитаты, заметки или закладки с устройства."""

    external_uid: str
    external_book_id: str
    kind: str = "highlight"  # "highlight" | "note" | "bookmark"
    quote_text: str = ""
    note_text: str = ""
    chapter: str = ""
    location: str = ""
    progress_pct: int | None = None
    color: str = ""
    created_at: str | None = None
    updated_at: str | None = None


@dataclass(frozen=True)
class DeviceSyncSnapshot:
    """Полный read-only снимок прогресса и цитат, считанный с подключённого ридера."""

    device_family: str
    device_id: str
    device_name: str
    source_path: str
    records: tuple[DeviceReadingRecord, ...] = ()
    highlights: tuple[DeviceHighlightRecord, ...] = ()
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class PlannedBookUpdate:
    """Предпросмотр изменений по одной книге до применения в user_state.db."""

    book_key: str
    fallback_fp: str
    title: str
    author: str
    external_id: str
    device_family: str
    match_tier: str  # "exact" | "metadata" | "filename" | "unlinked"
    is_unlinked: bool
    current_status: str | None
    current_progress: int
    target_status: str | None
    target_progress: int
    status_changed: bool
    progress_changed: bool
    new_highlights_count: int
    total_device_highlights: int
    highlights: tuple[DeviceHighlightRecord, ...] = ()
    last_read_at: str | None = None
    selected_by_default: bool = True
    source_device: str = ""


@dataclass(frozen=True)
class ReverseSyncPlan:
    """План применения обратной синхронизации (для предпросмотра и подтверждения)."""

    device_family: str
    device_id: str
    device_name: str
    source_path: str
    conflict_policy: str
    updates: tuple[PlannedBookUpdate, ...] = ()
    total_device_books: int = 0
    total_device_highlights: int = 0
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class ReverseSyncResult:
    """Итог применения выбранных обновлений обратной синхронизации."""

    books_updated: int = 0
    highlights_inserted: int = 0
    highlights_updated: int = 0
    links_saved: int = 0
    unlinked_books: int = 0
