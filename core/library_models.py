"""Контракты данных домена локальной библиотеки INPX (без зависимостей от PyQt6)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any


class LibraryMode(StrEnum):
    """Режим навигации в локальной библиотеке INPX."""

    AUTHORS = "authors"
    SERIES = "series"
    GENRES = "genres"
    SEARCH = "search"


@dataclass(frozen=True, slots=True)
class TrackerFilter:
    """Фильтр дерева книг по статусу чтения и пользовательской полке."""

    status: str = "all"
    shelf_id: int | None = None

    @property
    def is_active(self) -> bool:
        return self.status != "all" or self.shelf_id is not None


@dataclass(frozen=True, slots=True)
class AdvancedSearchQuery:
    """Параметры расширенного поиска по локальному INPX-индексу."""

    title: str = ""
    author: str = ""
    series: str = ""
    genre: str = ""
    lang: str = "all"
    hide_deleted: bool = True

    @property
    def is_empty(self) -> bool:
        return not (self.title or self.author or self.series or self.genre)


@dataclass(frozen=True, slots=True)
class SeriesProgress:
    """Агрегированный прогресс чтения по всем книгам серии."""

    read_count: int
    marked_count: int
    total_count: int


@dataclass(frozen=True, slots=True)
class BookNode:
    """Представление книги в дереве библиотеки с готовыми отформатированными полями."""

    book: dict[str, Any]
    raw_title: str
    serno: str
    size_label: str
    rating_stars: str
    date_str: str
    genres_label: str
    status: str = ""
    progress_pct: int = 0


@dataclass(frozen=True, slots=True)
class SeriesNode:
    """Группа книг одной серии (или без серии, если name == '')."""

    name: str
    books: tuple[BookNode, ...]
    all_series_books: tuple[dict[str, Any], ...]
    progress: SeriesProgress


@dataclass(frozen=True, slots=True)
class AuthorNode:
    """Группа серий одного автора в дереве библиотеки."""

    name: str
    series: tuple[SeriesNode, ...]


@dataclass(frozen=True, slots=True)
class BookTreeViewModel:
    """Готовая headless-модель дерева книг (Автор -> Серия -> Книги)."""

    authors: tuple[AuthorNode, ...]
    shown_count: int
    total_count: int
    truncated: bool


@dataclass(frozen=True, slots=True)
class ShelfMembership:
    """Состояние принадлежности выбранных книг к пользовательской полке."""

    shelf_id: int
    name: str
    color_hex: str
    checked: bool


@dataclass(frozen=True, slots=True)
class BackupStats:
    """Статистика экспорта/импорта пользовательского состояния чтения."""

    items: int
    shelves: int


@dataclass(frozen=True, slots=True)
class LibraryResolveResult:
    """Результат разрешения исходных файлов книг из INPX-архивов."""

    resolved: tuple[dict[str, Any], ...]
    missing: tuple[Mapping[str, Any], ...]
