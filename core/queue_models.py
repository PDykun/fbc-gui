"""Иммутабельные контракты данных и DTO для слоя очереди конвертера (без зависимостей от PyQt6)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from core.fb2_processor import copy_meta_dict


class CleanMode(StrEnum):
    REVIEW = "review"
    ALL = "all"
    HIGH = "high"
    SELECTED = "selected"


class CleanTargetAction(StrEnum):
    APPLY_QUEUE = "apply_queue"
    SAVE_SOURCE = "save_source"
    EXPORT_FB2 = "export_fb2"
    RESET_CLEAN = "reset_clean"


@dataclass(frozen=True, slots=True)
class CleanSummary:
    """Сводка результатов чистки контента книги."""

    total_removed: int = 0
    removed_orphan_binaries: int = 0

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any] | CleanSummary | None) -> CleanSummary | None:
        if raw is None:
            return None
        if isinstance(raw, cls):
            return raw
        if not isinstance(raw, Mapping):
            return None
        return cls(
            total_removed=int(raw.get("total_removed", 0) or 0),
            removed_orphan_binaries=int(raw.get("removed_orphan_binaries", 0) or 0),
        )

    def merged_with(self, stats: Mapping[str, Any] | None) -> CleanSummary:
        if not isinstance(stats, Mapping):
            return self
        return CleanSummary(
            total_removed=self.total_removed + int(stats.get("total_removed", 0) or 0),
            removed_orphan_binaries=(
                self.removed_orphan_binaries + int(stats.get("removed_orphan_binaries", 0) or 0)
            ),
        )

    def to_dict(self) -> dict[str, int]:
        return {
            "total_removed": self.total_removed,
            "removed_orphan_binaries": self.removed_orphan_binaries,
        }


@dataclass(frozen=True, slots=True)
class BookStateSnapshot:
    """Иммутабельный снимок редактируемого состояния книги для Undo/Redo."""

    meta: dict[str, Any]
    meta_source: str = "file"
    cover_bytes: bytes | None = None
    cover_mime: str | None = None
    cover_modified: bool = False
    cleaned_xml_path: str = ""
    content_modified: bool = False
    clean_summary: CleanSummary | None = None

    @classmethod
    def from_book_data(cls, data: Mapping[str, Any]) -> BookStateSnapshot:
        return cls(
            meta=copy_meta_dict(data.get("meta") or {}),
            meta_source=str(data.get("meta_source") or "file"),
            cover_bytes=data.get("cover_bytes"),
            cover_mime=data.get("cover_mime"),
            cover_modified=bool(data.get("cover_modified", False)),
            cleaned_xml_path=str(data.get("cleaned_xml_path") or ""),
            content_modified=bool(data.get("content_modified", False)),
            clean_summary=CleanSummary.from_mapping(data.get("clean_summary")),
        )

    @classmethod
    def from_mapping(cls, snap: Mapping[str, Any] | BookStateSnapshot) -> BookStateSnapshot:
        if isinstance(snap, cls):
            return snap.clone()
        return cls.from_book_data(snap)

    def clone(self) -> BookStateSnapshot:
        return BookStateSnapshot(
            meta=copy_meta_dict(self.meta),
            meta_source=self.meta_source,
            cover_bytes=self.cover_bytes,
            cover_mime=self.cover_mime,
            cover_modified=self.cover_modified,
            cleaned_xml_path=self.cleaned_xml_path,
            content_modified=self.content_modified,
            clean_summary=self.clean_summary,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "meta": copy_meta_dict(self.meta),
            "meta_source": self.meta_source,
            "cover_bytes": self.cover_bytes,
            "cover_mime": self.cover_mime,
            "cover_modified": self.cover_modified,
            "cleaned_xml_path": self.cleaned_xml_path,
            "content_modified": self.content_modified,
            "clean_summary": self.clean_summary.to_dict() if self.clean_summary is not None else None,
        }


@dataclass(frozen=True, slots=True)
class BookBgSnapshot:
    """Потокобезопасный снимок книги, передаваемый в фоновые воркеры."""

    item_id: str = ""
    path: str = ""
    archive_entry: str | None = None
    source_key: str = ""
    display_name: str = ""
    source_format: str = ""
    is_comic: bool = False
    page_count: int = 0
    meta: dict[str, Any] = field(default_factory=dict)
    orig_meta: dict[str, Any] = field(default_factory=dict)
    cover_bytes: bytes | None = None
    cover_mime: str | None = None
    orig_cover_bytes: bytes | None = None
    orig_cover_mime: str | None = None
    cover_modified: bool = False
    warnings: tuple[str, ...] = ()
    cleaned_xml_path: str = ""
    content_modified: bool = False
    clean_summary: CleanSummary | None = None
    xml: bytes | None = None
    has_xml: bool = False

    @classmethod
    def from_book_data(cls, data: Mapping[str, Any], *, item_id: str = "") -> BookBgSnapshot:
        has_xml = "xml" in data
        return cls(
            item_id=str(item_id or data.get("item_id") or ""),
            path=str(data.get("path") or ""),
            archive_entry=data.get("archive_entry"),
            source_key=str(data.get("source_key") or ""),
            display_name=str(data.get("display_name") or ""),
            source_format=str(data.get("source_format") or ""),
            is_comic=bool(data.get("is_comic", False)),
            page_count=int(data.get("page_count", 0) or 0),
            meta=copy_meta_dict(data.get("meta") or {}),
            orig_meta=copy_meta_dict(data.get("orig_meta") or {}),
            cover_bytes=data.get("cover_bytes"),
            cover_mime=data.get("cover_mime"),
            orig_cover_bytes=data.get("orig_cover_bytes"),
            orig_cover_mime=data.get("orig_cover_mime"),
            cover_modified=bool(data.get("cover_modified", False)),
            warnings=tuple(data.get("warnings") or ()),
            cleaned_xml_path=str(data.get("cleaned_xml_path") or ""),
            content_modified=bool(data.get("content_modified", False)),
            clean_summary=CleanSummary.from_mapping(data.get("clean_summary")),
            xml=data.get("xml") if has_xml else None,
            has_xml=has_xml,
        )

    def to_dict(self) -> dict[str, Any]:
        snap: dict[str, Any] = {
            "path": self.path,
            "archive_entry": self.archive_entry,
            "source_key": self.source_key,
            "display_name": self.display_name,
            "source_format": self.source_format,
            "is_comic": self.is_comic,
            "page_count": self.page_count,
            "meta": copy_meta_dict(self.meta),
            "orig_meta": copy_meta_dict(self.orig_meta),
            "cover_bytes": self.cover_bytes,
            "cover_mime": self.cover_mime,
            "orig_cover_bytes": self.orig_cover_bytes,
            "orig_cover_mime": self.orig_cover_mime,
            "cover_modified": self.cover_modified,
            "warnings": list(self.warnings),
            "cleaned_xml_path": self.cleaned_xml_path,
            "content_modified": self.content_modified,
            "clean_summary": self.clean_summary.to_dict() if self.clean_summary is not None else None,
        }
        if self.has_xml:
            snap["xml"] = self.xml
        return snap


@dataclass(frozen=True, slots=True)
class BookChange:
    """Атомарное изменение состояния одной книги для Undo/Redo."""

    item_id: str
    before: BookStateSnapshot
    after: BookStateSnapshot

    def to_dict(self) -> dict[str, Any]:
        return {
            "item_id": self.item_id,
            "before": self.before.to_dict(),
            "after": self.after.to_dict(),
        }


@dataclass(frozen=True, slots=True)
class CleanerRulesPaths:
    """Пути к встроенным и пользовательским правилам Чистильщика."""

    bundled_path: str | None
    user_path: str | None


@dataclass(frozen=True, slots=True)
class InspectorCleanRequest:
    """Параметры запуска очистки/типографики одной книги из Инспектора."""

    item_id: str
    action: CleanTargetAction
    selected_match_ids: tuple[str, ...] = ()
    remove_orphan_binaries: bool = True
    edited_xml_bytes: bytes | None = None
    toc_modified: bool = False
    typography_options: Any = None
    export_dest: str = ""
    revision: int = 1
    spam_matches: tuple[Any, ...] = ()
