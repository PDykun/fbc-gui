"""Модели данных и константы для сетевых библиотек (Литрес, OPDS и др.)."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

PROVIDER_LITRES = "litres"
PROVIDER_AUTHOR_TODAY = "author_today"
PROVIDER_OPDS = "opds"
PROVIDER_LOCAL_FOLDER = "local_folder"
PROVIDER_INPX = "inpx"
PROVIDER_INPX_7Z = "inpx_7z"
VALID_PROVIDER_TYPES = (
    PROVIDER_LITRES,
    PROVIDER_AUTHOR_TODAY,
    PROVIDER_OPDS,
    PROVIDER_LOCAL_FOLDER,
    PROVIDER_INPX,
    PROVIDER_INPX_7Z,
)

FLIBRARY_EXTRA_COVERS_DIR = "covers_dir"
FLIBRARY_EXTRA_IMAGES_DIR = "images_dir"
FLIBRARY_EXTRA_ANNOTATIONS = "annotations_path"
FLIBRARY_EXTRA_COMPILATIONS = "compilations_path"
FLIBRARY_EXTRA_REVIEWS_DIR = "reviews_dir"
VALID_FLIBRARY_EXTRA_KEYS = (
    FLIBRARY_EXTRA_COVERS_DIR,
    FLIBRARY_EXTRA_IMAGES_DIR,
    FLIBRARY_EXTRA_ANNOTATIONS,
    FLIBRARY_EXTRA_COMPILATIONS,
    FLIBRARY_EXTRA_REVIEWS_DIR,
)
FLIBRARY_EXTRA_DIR_KEYS = frozenset(
    {FLIBRARY_EXTRA_COVERS_DIR, FLIBRARY_EXTRA_IMAGES_DIR, FLIBRARY_EXTRA_REVIEWS_DIR}
)
FLIBRARY_EXTRA_FILE_KEYS = frozenset(
    {FLIBRARY_EXTRA_ANNOTATIONS, FLIBRARY_EXTRA_COMPILATIONS}
)

MEDIA_TYPE_TEXT = "text"
MEDIA_TYPE_AUDIO = "audio"
MEDIA_TYPE_COMIC = "comic"
VALID_MEDIA_TYPES = (MEDIA_TYPE_TEXT, MEDIA_TYPE_AUDIO, MEDIA_TYPE_COMIC)

AUTH_NONE = "none"
AUTH_BASIC = "basic"
AUTH_BEARER = "bearer"
AUTH_WEB_SESSION = "web_session"
VALID_AUTH_TYPES = (AUTH_NONE, AUTH_BASIC, AUTH_BEARER, AUTH_WEB_SESSION)

STORAGE_MODE_APP = "app"
STORAGE_MODE_CUSTOM = "custom"
VALID_STORAGE_MODES = (STORAGE_MODE_APP, STORAGE_MODE_CUSTOM)

FILENAME_MODE_TEMPLATE = "template"
FILENAME_MODE_SETTINGS = "settings"
FILENAME_MODE_ORIGINAL = "original"
VALID_FILENAME_MODES = (FILENAME_MODE_TEMPLATE, FILENAME_MODE_SETTINGS, FILENAME_MODE_ORIGINAL)

FBC_SUPPORTED_ONLINE_FORMATS = (
    "fb2",
    "fb2.zip",
    "fb3",
    "epub",
    "azw3",
    "mobi",
    "prc",
    "azw",
    "docx",
    "txt",
    "md",
    "cbz",
    "cbr",
)
DEFAULT_FORMAT_PRIORITY = (
    "fb2",
    "fb2.zip",
    "fb3",
    "epub",
    "azw3",
    "mobi",
    "prc",
    "azw",
    "docx",
    "txt",
    "md",
    "cbz",
    "cbr",
    "pdf",
    "rtf",
)
_LEGACY_DEFAULT_FORMAT_PRIORITY = ("fb2", "fb2.zip", "epub", "pdf", "mobi", "rtf", "txt")
_LEGACY_DEFAULT_FORMAT_PRIORITIES = (
    _LEGACY_DEFAULT_FORMAT_PRIORITY,
    ("fb2", "fb2.zip", "epub", "azw3", "mobi", "prc", "azw", "docx", "txt", "md", "cbz", "cbr", "pdf", "rtf"),
)


_EQUIVALENT_FORMAT_GROUPS: dict[str, tuple[str, ...]] = {
    "fb2": ("fb2", "fb2.zip"),
    "fb2.zip": ("fb2.zip", "fb2"),
}


def build_format_priority(preferred_format: str = "") -> tuple[str, ...]:
    """Строит приоритет скачивания: Авто (все поддерживаемые форматы) или строго выбранный формат."""
    pref = str(preferred_format or "").strip().lower().lstrip(".")
    if not pref or pref == "auto":
        return DEFAULT_FORMAT_PRIORITY
    return ("fb2", "fb2.zip") if pref == "fb2" else (pref,)


def is_strict_format_priority(preferred_formats: Sequence[str] | None) -> bool:
    """Возвращает True, если задан строгий выбор формата (а не режим «Авто»)."""
    if not preferred_formats:
        return False
    norm = tuple(
        dict.fromkeys(
            str(f or "").strip().lower().lstrip(".")
            for f in preferred_formats
            if str(f or "").strip()
        )
    )
    return bool(norm and norm != DEFAULT_FORMAT_PRIORITY)


def expand_equivalent_formats(fmt: str) -> tuple[str, ...]:
    """Возвращает эквивалентные обозначения формата (например, fb2 <-> fb2.zip)."""
    norm = str(fmt or "").strip().lower().lstrip(".")
    if not norm:
        return ()
    return _EQUIVALENT_FORMAT_GROUPS.get(norm, (norm,))


def _infer_format_from_path(path: str) -> str:
    low = os.path.basename(str(path or "")).strip().lower()
    if not low:
        return ""
    if low.endswith(".fb2.zip"):
        return "fb2.zip"
    if low.endswith(".mobi.prc"):
        return "prc"
    _stem, ext = os.path.splitext(low)
    return ext.lstrip(".")


def _migrate_legacy_format_priority(norm_raw: tuple[str, ...]) -> tuple[str, ...]:
    """Мигрирует старые списки format_priority (когда к выбранному формату дописывался DEFAULT_FORMAT_PRIORITY)."""
    if not norm_raw or norm_raw in _LEGACY_DEFAULT_FORMAT_PRIORITIES or norm_raw == DEFAULT_FORMAT_PRIORITY:
        return DEFAULT_FORMAT_PRIORITY
    first = norm_raw[0]
    for base_default in (DEFAULT_FORMAT_PRIORITY, *_LEGACY_DEFAULT_FORMAT_PRIORITIES):
        expected_old = tuple(dict.fromkeys((first,) + base_default))
        if norm_raw == expected_old and norm_raw != base_default:
            return ("fb2", "fb2.zip") if first == "fb2" else (first,)
    return norm_raw
DEFAULT_PATH_TEMPLATE = "{author_last} {author_first} {author_middle}/{series}/{serno} - {title}"
DEFAULT_STORAGE_SUBDIR = "online_libraries"
DEFAULT_LITRES_URL = "https://www.litres.ru"
DEFAULT_AUTHOR_TODAY_URL = "https://author.today"
DEFAULT_LITRES_PAGE_SIZE = 50
MAX_LITRES_PAGE_SIZE = 200
DEFAULT_MAX_LITRES_PAGES = 100
MAX_LITRES_MAX_PAGES = 10000

_SECRET_FIELD_NAMES = frozenset(
    {"password", "token", "access_token", "refresh_token", "cookie", "cookies", "session", "secret", "api_key"}
)
_SOURCE_ID_CLEAN_RE = re.compile(r"[^a-z0-9_]+")
_MULTI_UNDERSCORE_RE = re.compile(r"_+")
_SERNO_LEADING_DIGITS_RE = re.compile(r"^(\d+)")


def sanitize_source_id(raw_id: str, fallback: str = "source") -> str:
    """Нормализует идентификатор источника к безопасному формату [a-z0-9_]."""
    text = str(raw_id or "").strip().lower()
    cleaned = _SOURCE_ID_CLEAN_RE.sub("_", text)
    cleaned = _MULTI_UNDERSCORE_RE.sub("_", cleaned).strip("_")
    if len(cleaned) > 48:
        cleaned = cleaned[:48].rstrip("_")
    return cleaned or fallback


def parse_series_index_int(serno: str) -> int:
    """Преобразует строковый номер в серии в целое число для сортировки (999999 если нет номера)."""
    s = str(serno or "").strip()
    if s.isdigit():
        return int(s)
    m = _SERNO_LEADING_DIGITS_RE.match(s)
    return int(m.group(1)) if m else 999999


def strip_secret_fields(raw: dict) -> dict:
    """Удаляет потенциальные секретные поля перед сериализацией конфигурации источника на диск."""
    if not isinstance(raw, dict):
        return {}
    return {k: v for k, v in raw.items() if str(k).strip().lower() not in _SECRET_FIELD_NAMES}


@dataclass(slots=True)
class LibrarySourceConfig:
    """Конфигурация подключённого источника сетевой библиотеки (без секретов)."""

    source_id: str
    provider_type: str
    name: str
    enabled: bool = True
    url: str = ""
    auth_type: str = AUTH_NONE
    username: str = ""
    storage_mode: str = STORAGE_MODE_APP
    custom_dir: str = ""
    path_template: str = DEFAULT_PATH_TEMPLATE
    filename_mode: str = FILENAME_MODE_TEMPLATE
    format_priority: tuple[str, ...] = DEFAULT_FORMAT_PRIORITY
    allow_private_ips: bool = False
    skip_drm_only: bool = True
    auto_clean_fb2: bool = True
    include_media_types: tuple[str, ...] = (MEDIA_TYPE_TEXT,)
    litres_page_size: int = DEFAULT_LITRES_PAGE_SIZE
    litres_max_pages: int = DEFAULT_MAX_LITRES_PAGES
    last_sync_ts: float = 0.0
    seven_zip_path: str = ""
    books_dir: str = ""
    extra_sources: dict[str, str] = field(default_factory=dict)
    extra_sources_disabled: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        self.source_id = sanitize_source_id(self.source_id, fallback=self.provider_type or "source")
        if self.provider_type not in VALID_PROVIDER_TYPES:
            raise ValueError(f"Unsupported provider_type: {self.provider_type!r}")
        is_local_type = self.provider_type in (PROVIDER_LOCAL_FOLDER, PROVIDER_INPX, PROVIDER_INPX_7Z)
        if not str(self.name or "").strip():
            if self.provider_type == PROVIDER_LITRES:
                self.name = "Литрес"
            elif self.provider_type == PROVIDER_AUTHOR_TODAY:
                self.name = "Author.Today"
            elif self.provider_type == PROVIDER_LOCAL_FOLDER:
                self.name = "Локальная папка"
            elif self.provider_type == PROVIDER_INPX:
                self.name = "Библиотека INPX"
            elif self.provider_type == PROVIDER_INPX_7Z:
                self.name = "Коллекция FLibrary (7z)"
            else:
                self.name = self.source_id
        else:
            self.name = str(self.name).strip()
        self.enabled = bool(self.enabled)
        self.url = "" if is_local_type else str(self.url or "").strip()
        if not self.url:
            if self.provider_type == PROVIDER_LITRES:
                self.url = DEFAULT_LITRES_URL
            elif self.provider_type == PROVIDER_AUTHOR_TODAY:
                self.url = DEFAULT_AUTHOR_TODAY_URL
        if self.provider_type == PROVIDER_LITRES:
            self.auth_type = AUTH_WEB_SESSION
        elif self.provider_type == PROVIDER_AUTHOR_TODAY:
            self.auth_type = AUTH_BEARER
        elif is_local_type:
            self.auth_type = AUTH_NONE
        elif self.auth_type not in VALID_AUTH_TYPES:
            self.auth_type = AUTH_NONE
        self.username = str(self.username or "").strip()
        if is_local_type:
            self.storage_mode = STORAGE_MODE_CUSTOM
        elif self.storage_mode not in VALID_STORAGE_MODES:
            self.storage_mode = STORAGE_MODE_APP
        self.custom_dir = str(self.custom_dir or "").strip()
        self.seven_zip_path = str(self.seven_zip_path or "").strip()
        self.books_dir = str(self.books_dir or "").strip()
        if self.provider_type in (PROVIDER_INPX, PROVIDER_INPX_7Z):
            if isinstance(self.extra_sources, dict):
                self.extra_sources = {
                    str(k).strip(): str(v).strip()
                    for k, v in self.extra_sources.items()
                    if str(k).strip() in VALID_FLIBRARY_EXTRA_KEYS and str(v or "").strip()
                }
            else:
                self.extra_sources = {}
            if isinstance(self.extra_sources_disabled, (list, tuple, set, frozenset)):
                self.extra_sources_disabled = tuple(
                    dict.fromkeys(
                        str(k).strip()
                        for k in self.extra_sources_disabled
                        if str(k).strip() in VALID_FLIBRARY_EXTRA_KEYS
                    )
                )
            else:
                self.extra_sources_disabled = ()
        else:
            self.extra_sources = {}
            self.extra_sources_disabled = ()
        tpl = str(self.path_template or "").strip()
        self.path_template = tpl or DEFAULT_PATH_TEMPLATE
        if self.filename_mode not in VALID_FILENAME_MODES:
            self.filename_mode = FILENAME_MODE_TEMPLATE

        fmts = tuple(
            dict.fromkeys(
                str(f).strip().lower().lstrip(".")
                for f in (self.format_priority or DEFAULT_FORMAT_PRIORITY)
                if str(f or "").strip()
            )
        )
        self.format_priority = fmts or DEFAULT_FORMAT_PRIORITY

        self.allow_private_ips = bool(self.allow_private_ips) if self.provider_type == PROVIDER_OPDS else False
        self.skip_drm_only = bool(self.skip_drm_only)
        self.auto_clean_fb2 = bool(self.auto_clean_fb2)

        mtypes = tuple(
            dict.fromkeys(
                str(m).strip().lower()
                for m in (self.include_media_types or (MEDIA_TYPE_TEXT,))
                if str(m or "").strip().lower() in VALID_MEDIA_TYPES
            )
        )
        self.include_media_types = mtypes or (MEDIA_TYPE_TEXT,)
        try:
            ps = int(self.litres_page_size)
        except (TypeError, ValueError):
            ps = DEFAULT_LITRES_PAGE_SIZE
        self.litres_page_size = max(1, min(MAX_LITRES_PAGE_SIZE, ps))

        try:
            mp = int(self.litres_max_pages)
        except (TypeError, ValueError):
            mp = DEFAULT_MAX_LITRES_PAGES
        self.litres_max_pages = max(1, min(MAX_LITRES_MAX_PAGES, mp))
        try:
            self.last_sync_ts = max(0.0, float(self.last_sync_ts or 0.0))
        except (TypeError, ValueError):
            self.last_sync_ts = 0.0

    def to_dict(self) -> dict:
        return {
            "source_id": self.source_id,
            "provider_type": self.provider_type,
            "name": self.name,
            "enabled": self.enabled,
            "url": self.url,
            "auth_type": self.auth_type,
            "username": self.username,
            "storage_mode": self.storage_mode,
            "custom_dir": self.custom_dir,
            "path_template": self.path_template,
            "filename_mode": self.filename_mode,
            "format_priority": list(self.format_priority),
            "allow_private_ips": self.allow_private_ips,
            "skip_drm_only": self.skip_drm_only,
            "auto_clean_fb2": self.auto_clean_fb2,
            "include_media_types": list(self.include_media_types),
            "litres_page_size": self.litres_page_size,
            "litres_max_pages": self.litres_max_pages,
            "last_sync_ts": self.last_sync_ts,
            "seven_zip_path": self.seven_zip_path,
            "books_dir": self.books_dir,
            "extra_sources": dict(self.extra_sources),
            "extra_sources_disabled": list(self.extra_sources_disabled),
        }

    @classmethod
    def from_dict(cls, raw: dict) -> LibrarySourceConfig:
        if not isinstance(raw, dict):
            raise ValueError("LibrarySourceConfig payload must be a dict")
        clean = strip_secret_fields(raw)
        provider_type = str(clean.get("provider_type") or "").strip().lower()
        if provider_type not in VALID_PROVIDER_TYPES:
            raise ValueError(f"Unsupported provider_type: {provider_type!r}")
        raw_fmts = clean.get("format_priority")
        if isinstance(raw_fmts, (list, tuple)):
            norm_raw = tuple(
                dict.fromkeys(
                    str(f).strip().lower().lstrip(".") for f in raw_fmts if str(f or "").strip()
                )
            )
            fmts = _migrate_legacy_format_priority(norm_raw)
        else:
            fmts = DEFAULT_FORMAT_PRIORITY
        default_mtypes = (
            (MEDIA_TYPE_TEXT, MEDIA_TYPE_COMIC)
            if provider_type == PROVIDER_LOCAL_FOLDER
            else (MEDIA_TYPE_TEXT,)
        )
        raw_mtypes = clean.get("include_media_types")
        mtypes = tuple(raw_mtypes) if isinstance(raw_mtypes, (list, tuple)) else default_mtypes
        default_auth = (
            AUTH_WEB_SESSION
            if provider_type == PROVIDER_LITRES
            else (AUTH_BEARER if provider_type == PROVIDER_AUTHOR_TODAY else AUTH_NONE)
        )
        default_storage = (
            STORAGE_MODE_CUSTOM
            if provider_type in (PROVIDER_LOCAL_FOLDER, PROVIDER_INPX, PROVIDER_INPX_7Z)
            else STORAGE_MODE_APP
        )
        return cls(
            source_id=str(clean.get("source_id") or provider_type),
            provider_type=provider_type,
            name=str(clean.get("name") or ""),
            enabled=bool(clean.get("enabled", True)),
            url=str(clean.get("url") or ""),
            auth_type=str(clean.get("auth_type") or default_auth),
            username=str(clean.get("username") or ""),
            storage_mode=str(clean.get("storage_mode") or default_storage),
            custom_dir=str(clean.get("custom_dir") or ""),
            path_template=str(clean.get("path_template") or DEFAULT_PATH_TEMPLATE),
            filename_mode=str(clean.get("filename_mode") or FILENAME_MODE_TEMPLATE),
            format_priority=fmts,
            allow_private_ips=bool(clean.get("allow_private_ips", False)),
            skip_drm_only=bool(clean.get("skip_drm_only", True)),
            auto_clean_fb2=bool(clean.get("auto_clean_fb2", True)),
            include_media_types=mtypes,
            litres_page_size=clean.get("litres_page_size", DEFAULT_LITRES_PAGE_SIZE),
            litres_max_pages=clean.get("litres_max_pages", DEFAULT_MAX_LITRES_PAGES),
            last_sync_ts=float(clean.get("last_sync_ts") or 0.0),
            seven_zip_path=str(clean.get("seven_zip_path") or ""),
            books_dir=str(clean.get("books_dir") or ""),
            extra_sources=(clean.get("extra_sources") if isinstance(clean.get("extra_sources"), dict) else {}),
            extra_sources_disabled=(
                tuple(clean.get("extra_sources_disabled"))
                if isinstance(clean.get("extra_sources_disabled"), (list, tuple))
                else ()
            ),
        )


@dataclass(slots=True)
class RemoteBook:
    """Единая модель книги из сетевой библиотеки (с заделом на аудиокниги и комиксы)."""

    source_id: str
    remote_id: str
    title: str
    authors: tuple[str, ...] = ()
    series: str = ""
    series_index: str = ""
    genres: tuple[str, ...] = ()
    lang: str = ""
    annotation: str = ""
    cover_url: str = ""
    media_type: str = MEDIA_TYPE_TEXT
    available_formats: tuple[str, ...] = ()
    download_urls: dict[str, str] = field(default_factory=dict)
    is_drm_only: bool = False
    size_bytes: int = 0
    purchased_at: str = ""
    year: str = ""
    local_path: str = ""
    local_format: str = ""
    local_size: int = 0
    local_mtime_ns: int = 0
    downloaded_at: float = 0.0
    extra_json: str = "{}"

    def __post_init__(self) -> None:
        self.source_id = sanitize_source_id(self.source_id)
        self.remote_id = str(self.remote_id or "").strip()
        if not self.remote_id:
            raise ValueError("RemoteBook.remote_id must not be empty")
        self.title = str(self.title or "").strip() or self.remote_id
        self.authors = tuple(
            dict.fromkeys(str(a).strip() for a in (self.authors or ()) if str(a or "").strip())
        )
        self.series = str(self.series or "").strip()
        self.series_index = str(self.series_index or "").strip()
        self.genres = tuple(
            dict.fromkeys(str(g).strip().lower() for g in (self.genres or ()) if str(g or "").strip())
        )
        self.lang = str(self.lang or "").strip().lower()
        self.annotation = str(self.annotation or "").strip()
        self.cover_url = str(self.cover_url or "").strip()
        mt = str(self.media_type or MEDIA_TYPE_TEXT).strip().lower()
        self.media_type = mt if mt in VALID_MEDIA_TYPES else MEDIA_TYPE_TEXT
        self.available_formats = tuple(
            dict.fromkeys(
                str(f).strip().lower().lstrip(".")
                for f in (self.available_formats or ())
                if str(f or "").strip()
            )
        )
        if isinstance(self.download_urls, dict):
            self.download_urls = {
                str(k).strip().lower().lstrip("."): str(v).strip()
                for k, v in self.download_urls.items()
                if str(k or "").strip() and str(v or "").strip()
            }
        else:
            self.download_urls = {}
        self.is_drm_only = bool(self.is_drm_only)
        self.size_bytes = max(0, int(self.size_bytes or 0))
        self.purchased_at = str(self.purchased_at or "").strip()
        self.year = str(self.year or "").strip()
        self.local_path = str(self.local_path or "").strip()
        self.local_format = str(self.local_format or "").strip().lower().lstrip(".")
        self.local_size = max(0, int(self.local_size or 0))
        self.local_mtime_ns = max(0, int(self.local_mtime_ns or 0))
        try:
            self.downloaded_at = max(0.0, float(self.downloaded_at or 0.0))
        except (TypeError, ValueError):
            self.downloaded_at = 0.0
        if not isinstance(self.extra_json, str):
            self.extra_json = json.dumps(self.extra_json or {}, ensure_ascii=False)
        elif not self.extra_json.strip():
            self.extra_json = "{}"

    @property
    def author_display(self) -> str:
        return ", ".join(self.authors)

    @property
    def serno_num(self) -> int:
        return parse_series_index_int(self.series_index)

    @property
    def is_text(self) -> bool:
        return self.media_type == MEDIA_TYPE_TEXT

    @property
    def is_comic(self) -> bool:
        return self.media_type == MEDIA_TYPE_COMIC

    @property
    def is_downloaded(self) -> bool:
        return bool(self.local_path)

    def to_organizer_meta(self) -> dict:
        """Возвращает словарь метаданных, совместимый с core.fb2.templates.render_filename_from_tokens."""
        primary = self.authors[0] if self.authors else ""
        parts = primary.split()
        if len(parts) >= 3:
            first, mid, last = parts[0], parts[1], " ".join(parts[2:])
        elif len(parts) == 2:
            first, mid, last = parts[0], "", parts[1]
        elif len(parts) == 1:
            first, mid, last = "", "", parts[0]
        else:
            first, mid, last = "", "", ""
        return {
            "title": self.title,
            "series": self.series,
            "num": self.series_index,
            "last": last,
            "first": first,
            "mid": mid,
            "author": self.author_display,
            "lang": self.lang,
            "year": self.year,
        }


@dataclass(slots=True)
class DownloadTask:
    """Элемент очереди загрузки книги из сетевой библиотеки."""

    source_id: str
    remote_id: str
    title: str
    target_format: str = ""
    expected_bytes: int = 0
    downloaded_bytes: int = 0
    status: str = "pending"  # pending | running | done | skipped | failed | cancelled
    local_path: str = ""
    error: str = ""


@dataclass(slots=True)
class SyncResult:
    """Сводка результатов синхронизации каталога сетевой библиотеки."""

    source_id: str
    total_remote: int = 0
    added: int = 0
    updated: int = 0
    removed: int = 0
    skipped_media: int = 0
    drm_only: int = 0
    error: str = ""


def _is_valid_existing_file(path: str, file_exists: Callable[[str], bool] | None = None) -> bool:
    if not path:
        return False
    if file_exists is not None:
        return bool(file_exists(path))
    try:
        return os.path.isfile(path) and os.path.getsize(path) > 0
    except OSError:
        return False


def get_book_local_files(
    book: RemoteBook,
    *,
    verify_exists: bool = False,
    file_exists: Callable[[str], bool] | None = None,
) -> dict[str, dict[str, Any]]:
    """Возвращает словарь локально скачанных форматов книги {fmt: {path, size, mtime_ns, downloaded_at}}."""
    result: dict[str, dict[str, Any]] = {}
    raw_extra: dict[str, Any] = {}
    if book.extra_json:
        try:
            parsed = json.loads(book.extra_json)
            if isinstance(parsed, dict):
                raw_extra = parsed
        except (ValueError, TypeError):
            raw_extra = {}

    raw_map = raw_extra.get("local_files")
    if isinstance(raw_map, dict):
        for raw_fmt, entry in raw_map.items():
            fmt = str(raw_fmt or "").strip().lower().lstrip(".")
            if isinstance(entry, str):
                path = entry.strip()
                info = {"path": path, "size": 0, "mtime_ns": 0, "downloaded_at": 0.0}
            elif isinstance(entry, dict):
                path = str(entry.get("path") or "").strip()
                info = {
                    "path": path,
                    "size": max(0, int(entry.get("size") or 0)),
                    "mtime_ns": max(0, int(entry.get("mtime_ns") or 0)),
                    "downloaded_at": max(0.0, float(entry.get("downloaded_at") or 0.0)),
                }
            else:
                continue
            if not fmt:
                fmt = _infer_format_from_path(path)
            if not fmt or not path:
                continue
            if verify_exists and not _is_valid_existing_file(path, file_exists):
                continue
            result[fmt] = info

    if book.local_path:
        primary_fmt = (
            str(book.local_format or "").strip().lower().lstrip(".")
            or _infer_format_from_path(book.local_path)
        )
        if primary_fmt and primary_fmt not in result:
            if not verify_exists or _is_valid_existing_file(book.local_path, file_exists):
                result[primary_fmt] = {
                    "path": book.local_path,
                    "size": max(0, int(book.local_size or 0)),
                    "mtime_ns": max(0, int(book.local_mtime_ns or 0)),
                    "downloaded_at": max(0.0, float(book.downloaded_at or 0.0)),
                }
    return result


def has_local_format(
    book: RemoteBook,
    preferred_formats: Sequence[str] | None = None,
    *,
    verify_exists: bool = False,
    file_exists: Callable[[str], bool] | None = None,
) -> bool:
    """Проверяет, скачана ли книга в нужном формате (в режиме Авто достаточно любого локального файла)."""
    local_files = get_book_local_files(book, verify_exists=verify_exists, file_exists=file_exists)
    if not local_files:
        return False
    if not is_strict_format_priority(preferred_formats):
        return True
    for raw_fmt in preferred_formats or ():
        for eq in expand_equivalent_formats(raw_fmt):
            if eq in local_files:
                return True
    return False


def resolve_book_local_file(
    book: RemoteBook,
    preferred_formats: Sequence[str] | None = None,
    *,
    verify_exists: bool = False,
    file_exists: Callable[[str], bool] | None = None,
) -> tuple[str, str]:
    """Возвращает (path, fmt) наиболее подходящей локальной копии книги с учётом preferred_formats."""
    local_files = get_book_local_files(book, verify_exists=verify_exists, file_exists=file_exists)
    if not local_files:
        return "", ""
    if preferred_formats:
        for raw_fmt in preferred_formats:
            for eq in expand_equivalent_formats(raw_fmt):
                entry = local_files.get(eq)
                if entry and entry.get("path"):
                    return str(entry["path"]), eq
    primary_fmt = str(book.local_format or "").strip().lower().lstrip(".")
    if primary_fmt and primary_fmt in local_files and local_files[primary_fmt].get("path"):
        return str(local_files[primary_fmt]["path"]), primary_fmt
    for fmt in DEFAULT_FORMAT_PRIORITY:
        entry = local_files.get(fmt)
        if entry and entry.get("path"):
            return str(entry["path"]), fmt
    first_fmt, first_entry = next(iter(local_files.items()))
    return str(first_entry.get("path") or ""), first_fmt
