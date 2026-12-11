"""Headless-сервисы и чистые хелперы подсистемы сетевых библиотек (без PyQt6)."""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from core.logger import get_logger
from core.online_libraries.base import create_provider
from core.online_libraries.credentials import OnlineLibraryCredentials
from core.online_libraries.litres_provider import LitresLibraryProvider
from core.online_libraries.models import (
    AUTH_NONE,
    AUTH_WEB_SESSION,
    MEDIA_TYPE_AUDIO,
    MEDIA_TYPE_COMIC,
    PROVIDER_LITRES,
    LibrarySourceConfig,
    RemoteBook,
)

logger = get_logger("online_library_services")


@dataclass(frozen=True)
class SelectionSummary:
    """Классификация выбранных книг сетевой библиотеки для действий UI."""

    downloadable: list[RemoteBook] = field(default_factory=list)
    downloaded: list[RemoteBook] = field(default_factory=list)
    import_entries: list[dict[str, Any]] = field(default_factory=list)


@dataclass(frozen=True)
class ToastDescriptor:
    """Описание уведомления по итогам операции без привязки к локали/виджетам."""

    kind: str
    i18n_key: str
    params: dict[str, Any] = field(default_factory=dict)
    suffix: str = ""


def load_online_library_sources(app_settings: Mapping[str, Any] | None) -> list[LibrarySourceConfig]:
    """Читает и валидирует список сетевых библиотек из app_settings."""
    if not isinstance(app_settings, Mapping):
        return []
    raw = app_settings.get("online_libraries")
    if not isinstance(raw, list):
        return []
    result: list[LibrarySourceConfig] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        try:
            result.append(LibrarySourceConfig.from_dict(item))
        except Exception as exc:
            logger.warning("Пропущен некорректный источник сетевой библиотеки: %s", exc)
    return result


def serialize_online_library_sources(sources: Sequence[LibrarySourceConfig]) -> list[dict[str, Any]]:
    """Сериализует источники сетевых библиотек для сохранения в app_settings."""
    return [src.to_dict() for src in sources]


def find_online_source_by_id(
    sources: Sequence[LibrarySourceConfig],
    source_id: str,
) -> LibrarySourceConfig | None:
    """Ищет источник сетевой библиотеки по source_id."""
    for src in sources:
        if src.source_id == source_id:
            return src
    return None


def upsert_online_source(
    sources: Sequence[LibrarySourceConfig],
    source: LibrarySourceConfig,
) -> list[LibrarySourceConfig]:
    """Обновляет существующий источник по source_id или добавляет новый в конец."""
    replaced = False
    updated: list[LibrarySourceConfig] = []
    for item in sources:
        if item.source_id == source.source_id:
            updated.append(source)
            replaced = True
        else:
            updated.append(item)
    if not replaced:
        updated.append(source)
    return updated


def remove_online_source(
    sources: Sequence[LibrarySourceConfig],
    source_id: str,
) -> list[LibrarySourceConfig]:
    """Удаляет источник сетевой библиотеки по source_id."""
    return [src for src in sources if src.source_id != source_id]


def mark_source_synced(
    sources: Sequence[LibrarySourceConfig],
    source_id: str,
    *,
    timestamp: float | None = None,
) -> list[LibrarySourceConfig]:
    """Обновляет last_sync_ts у указанного источника."""
    ts = time.time() if timestamp is None else float(timestamp)
    result = list(sources)
    for src in result:
        if src.source_id == source_id:
            src.last_sync_ts = ts
    return result


def apply_source_credentials(
    source: LibrarySourceConfig,
    credentials: OnlineLibraryCredentials,
    secret: str | None = None,
    *,
    web_session: dict[str, Any] | None = None,
    provider_factory: Callable[..., Any] = create_provider,
) -> bool:
    """Сохраняет или очищает секреты/веб-сессию источника. Возвращает True при успешной записи в keyring."""
    if source.auth_type == AUTH_NONE:
        credentials.clear_source_credentials(source.source_id)
        return True

    has_ws = isinstance(web_session, dict) and bool(str(web_session.get("sid") or "").strip())
    if not has_ws and (secret is None or not secret):
        return True

    if source.provider_type == PROVIDER_LITRES and source.auth_type == AUTH_WEB_SESSION:
        provider = provider_factory(source, credentials=credentials)
        if isinstance(provider, LitresLibraryProvider):
            if has_ws and isinstance(web_session, dict):
                cookies = web_session.get("cookies")
                extra_headers = web_session.get("extra_headers")
                return bool(
                    provider.save_web_session(
                        cookies if isinstance(cookies, dict) else None,
                        sid=str(web_session.get("sid") or ""),
                        user_name=str(web_session.get("user_name") or ""),
                        extra_headers=extra_headers if isinstance(extra_headers, dict) else None,
                        catalog_endpoint=str(web_session.get("catalog_endpoint") or ""),
                    )
                )
            if secret:
                return bool(provider.import_cookie_header(secret))
        return True

    return bool(credentials.save_secret(source.source_id, secret or "", kind="secret"))


def is_book_downloadable(book: RemoteBook) -> bool:
    """Возвращает True, если текстовую книгу можно скачать из облака."""
    return bool(not book.is_drm_only and not book.is_downloaded and book.is_text)


def is_book_ready_local(
    book: RemoteBook,
    *,
    file_exists: Callable[[str], bool] | None = None,
) -> bool:
    """Возвращает True, если книга скачана и локальный файл существует на диске."""
    if not book.is_downloaded or not book.local_path:
        return False
    exists_fn = file_exists or os.path.isfile
    return bool(exists_fn(book.local_path))


def format_book_series(book: RemoteBook) -> str:
    """Форматирует название серии и номер книги для отображения в таблице."""
    series_txt = str(book.series or "")
    if series_txt and book.series_index:
        return f"{series_txt} #{book.series_index}"
    if not series_txt and book.series_index:
        return f"#{book.series_index}"
    return series_txt


def format_book_formats(book: RemoteBook, *, max_items: int = 4) -> str:
    """Форматирует список доступных форматов книги."""
    return ", ".join(f.upper() for f in book.available_formats[:max_items])


def _parse_book_extra(book: RemoteBook) -> dict[str, Any]:
    """Безопасно читает JSON-метаданные extra_json книги."""
    if not book.extra_json:
        return {}
    try:
        data = json.loads(book.extra_json)
        return data if isinstance(data, dict) else {}
    except (ValueError, TypeError):
        return {}


def describe_book_status(
    book: RemoteBook,
    *,
    file_exists: Callable[[str], bool] | None = None,
) -> tuple[str, dict[str, Any]]:
    """Возвращает ключ локализации и параметры статуса книги."""
    if book.media_type == MEDIA_TYPE_AUDIO:
        return ("online_lib.status_audio_skipped", {})
    if book.media_type == MEDIA_TYPE_COMIC:
        return ("online_lib.status_comic_skipped", {})
    if is_book_ready_local(book, file_exists=file_exists):
        fmt = (book.local_format or "").upper()
        if fmt:
            return ("online_lib.status_downloaded_fmt", {"fmt": fmt})
        return ("online_lib.status_downloaded", {})
    extra = _parse_book_extra(book)
    dl_allowed = extra.get("download_allowed")
    if dl_allowed is True:
        return ("online_lib.status_dl_allowed", {})
    if dl_allowed is False:
        err_code = str(extra.get("download_error_code") or "").strip().lower()
        privacy = str(extra.get("privacy_downloads") or "").strip().lower()
        if err_code == "accessonlyforsubscribers" or privacy == "onlysubscribers":
            return ("online_lib.status_dl_subscribers", {})
        if err_code == "accessonlyforfriends" or privacy == "onlyfriends":
            return ("online_lib.status_dl_friends", {})
        if err_code == "purchaserequired":
            return ("online_lib.status_dl_purchase", {})
        if err_code == "workdownloadtemporarilyunavailable":
            return ("online_lib.status_dl_temp_unavailable", {})
        if err_code == "workdownloadmaxsize":
            return ("online_lib.status_dl_max_size", {})
        if privacy == "disable" or err_code in ("notfound", "downloaddisabled"):
            return ("online_lib.status_dl_read_only", {})
        return ("online_lib.status_drm", {})
    if book.is_drm_only:
        return ("online_lib.status_drm", {})
    return ("online_lib.status_cloud", {})


def describe_book_status_tooltip(book: RemoteBook) -> str:
    """Возвращает текст всплывающей подсказки для колонки статуса (путь файла или причина ограничения)."""
    if book.local_path:
        return book.local_path
    extra = _parse_book_extra(book)
    return str(extra.get("download_error_message") or "").strip()


def build_online_import_entry(book: RemoteBook) -> dict[str, Any]:
    """Собирает структуру импорта локально скачанной книги для конвертера/ридера."""
    series = str(book.series or "").strip()
    serno = str(book.series_index or "").strip() if series else ""
    return {
        "path": book.local_path,
        "archive_entry": None,
        "display_name": os.path.basename(book.local_path),
        "from_library": True,
        "library_meta": {
            "title": str(book.title or "").strip(),
            "authors": list(book.authors or ()),
            "series": series,
            "num": serno,
            "genres": list(book.genres or ()),
            "lang": str(book.lang or "").strip().lower(),
            "annotation": str(book.annotation or "").strip(),
            "author_order": "first_last",
        },
    }


def summarize_selected_books(
    books: Sequence[RemoteBook],
    *,
    file_exists: Callable[[str], bool] | None = None,
) -> SelectionSummary:
    """Разделяет выбранные книги на доступные к скачиванию и готовые локально."""
    downloadable = [b for b in books if is_book_downloadable(b)]
    downloaded = [b for b in books if is_book_ready_local(b, file_exists=file_exists)]
    import_entries = [build_online_import_entry(b) for b in downloaded]
    return SelectionSummary(
        downloadable=downloadable,
        downloaded=downloaded,
        import_entries=import_entries,
    )


def describe_download_summary(summary: Any) -> ToastDescriptor:
    """Формирует описание toast-уведомления по итогам пакетного скачивания."""
    if getattr(summary, "cancelled", 0) > 0:
        return ToastDescriptor(
            kind="info",
            i18n_key="online_lib.toast_dl_cancelled",
            params={"downloaded": summary.downloaded, "cancelled": summary.cancelled},
        )
    if getattr(summary, "failed", 0) > 0:
        tasks = getattr(summary, "tasks", None) or ()
        first_err = next((t.error for t in tasks if t.status == "failed" and t.error), "")
        return ToastDescriptor(
            kind="warning",
            i18n_key="online_lib.toast_dl_partial",
            params={"downloaded": summary.downloaded, "failed": summary.failed},
            suffix=f" ({first_err})" if first_err else "",
        )
    return ToastDescriptor(
        kind="success",
        i18n_key="online_lib.toast_dl_done",
        params={"downloaded": summary.downloaded, "skipped": summary.skipped},
    )
