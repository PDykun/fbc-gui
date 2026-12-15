"""Headless-сервисы и чистые хелперы подсистемы сетевых библиотек (без PyQt6)."""

from __future__ import annotations

import html as _html
import json
import os
import time
import urllib.parse
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from core.config_defaults import LEGACY_DEFAULT_ONLINE_PATH_TEMPLATE
from core.fb2_genres import get_genre_label
from core.fs_utils import format_bytes_human, split_ebook_ext
from core.logger import get_logger
from core.online_libraries.base import create_provider
from core.online_libraries.credentials import OnlineLibraryCredentials
from core.online_libraries.litres_provider import LitresLibraryProvider
from core.online_libraries.local_folder_provider import LOCAL_WRITABLE_FORMATS
from core.online_libraries.models import (
    AUTH_NONE,
    AUTH_WEB_SESSION,
    DEFAULT_AUTHOR_TODAY_URL,
    DEFAULT_FORMAT_PRIORITY,
    DEFAULT_LITRES_URL,
    DEFAULT_PATH_TEMPLATE,
    MEDIA_TYPE_AUDIO,
    MEDIA_TYPE_COMIC,
    PROVIDER_AUTHOR_TODAY,
    PROVIDER_INPX,
    PROVIDER_INPX_7Z,
    PROVIDER_LITRES,
    PROVIDER_LOCAL_FOLDER,
    PROVIDER_OPDS,
    LibrarySourceConfig,
    RemoteBook,
    expand_equivalent_formats,
    get_book_local_files,
    has_local_format,
    is_strict_format_priority,
    resolve_book_local_file,
)
from core.updater import is_safe_http_url

logger = get_logger("online_library_services")

PROVIDER_DISPLAY_ORDER: dict[str, int] = {
    PROVIDER_LOCAL_FOLDER: 0,
    PROVIDER_INPX: 1,
    PROVIDER_INPX_7Z: 2,
    PROVIDER_LITRES: 3,
    PROVIDER_AUTHOR_TODAY: 4,
    PROVIDER_OPDS: 5,
}


def sort_online_library_sources(
    sources: Sequence[LibrarySourceConfig],
) -> list[LibrarySourceConfig]:
    """Сортирует источники библиотек по приоритету провайдеров с сохранением порядка внутри группы."""
    return sorted(sources, key=lambda src: PROVIDER_DISPLAY_ORDER.get(src.provider_type, 99))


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


def remove_online_source_from_settings(
    app_settings: dict[str, Any],
    source_id: str,
) -> list[LibrarySourceConfig]:
    """
    Полностью удаляет настройки библиотеки (включая её path_template) из app_settings.
    Если после удаления библиотек не осталось или глобальный шаблон устарел, сбрасывает
    online_libraries_path_template на актуальный DEFAULT_PATH_TEMPLATE.
    """
    remaining = remove_online_source(load_online_library_sources(app_settings), source_id)
    app_settings["online_libraries"] = serialize_online_library_sources(remaining)
    if str(app_settings.get("online_libraries_active_source") or "").strip() == str(source_id or "").strip():
        app_settings["online_libraries_active_source"] = remaining[0].source_id if remaining else ""
    raw_global_tpl = str(app_settings.get("online_libraries_path_template") or "").strip()
    if not remaining or not raw_global_tpl or raw_global_tpl == LEGACY_DEFAULT_ONLINE_PATH_TEMPLATE:
        app_settings["online_libraries_path_template"] = DEFAULT_PATH_TEMPLATE
    return remaining


def is_inpx_source(source: LibrarySourceConfig | None) -> bool:
    """Возвращает True, если источник является библиотекой INPX (классической ZIP или сжатой 7z)."""
    return bool(source is not None and source.provider_type in (PROVIDER_INPX, PROVIDER_INPX_7Z))


def is_inpx_7z_source(source: LibrarySourceConfig | None) -> bool:
    """Возвращает True, если источник является сжатой коллекцией FLibrary 7z."""
    return bool(source is not None and source.provider_type == PROVIDER_INPX_7Z)


def migrate_legacy_inpx_setting(
    app_settings: dict[str, Any],
    *,
    default_name: str = "Библиотека INPX",
) -> bool:
    """Однократно переносит устаревший library_inpx_path в подключаемый источник INPX без потери кэша."""
    if not isinstance(app_settings, dict):
        return False
    if str(app_settings.get("library_inpx_migrated", "false")).strip().lower() == "true":
        return False
    legacy_path = str(app_settings.get("library_inpx_path") or "").strip()
    sources = load_online_library_sources(app_settings)
    if not legacy_path:
        return False

    norm_legacy = os.path.normcase(os.path.abspath(legacy_path))
    for src in sources:
        if is_inpx_source(src) and src.custom_dir:
            if os.path.normcase(os.path.abspath(src.custom_dir)) == norm_legacy:
                app_settings["library_inpx_migrated"] = "true"
                return False

    stem = os.path.splitext(os.path.basename(legacy_path))[0].strip()
    name = stem or str(default_name or "").strip() or "Библиотека INPX"
    existing_ids = {s.source_id for s in sources}
    sid = "inpx_default"
    idx = 2
    while sid in existing_ids:
        sid = f"inpx_default_{idx}"
        idx += 1
    migrated_src = LibrarySourceConfig(
        source_id=sid,
        provider_type=PROVIDER_INPX,
        name=name,
        custom_dir=legacy_path,
    )
    updated_sources = upsert_online_source(sources, migrated_src)
    app_settings["online_libraries"] = serialize_online_library_sources(updated_sources)
    app_settings["library_inpx_migrated"] = "true"
    cur_active = str(app_settings.get("online_libraries_active_source") or "").strip()
    if not cur_active or cur_active == "local":
        app_settings["online_libraries_active_source"] = sid
    return True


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


def is_local_folder_source(source: LibrarySourceConfig | None) -> bool:
    """Возвращает True, если источник является локальной папкой-библиотекой."""
    return bool(source is not None and source.provider_type == PROVIDER_LOCAL_FOLDER)


def make_online_book_key(book: RemoteBook) -> str:
    """Возвращает стабильный ключ книги из локальной папки или сетевой библиотеки для user_state.db."""
    sid = str(book.source_id or "").strip()
    rid = str(book.remote_id or "").strip()
    if sid and rid:
        return f"lib:{sid}:{rid}"
    return ""


def parse_online_book_key(book_key: str) -> tuple[str, str] | None:
    """Разбирает ключ формата ``lib:{source_id}:{remote_id}`` на пару ``(source_id, remote_id)``."""
    raw = str(book_key or "").strip()
    if not raw.startswith("lib:"):
        return None
    rest = raw[4:]
    if ":" not in rest:
        return None
    sid, rid = rest.split(":", 1)
    sid = sid.strip()
    rid = rid.strip()
    if not sid or not rid:
        return None
    return sid, rid


def make_online_book_tracker_row(book: RemoteBook) -> dict[str, Any]:
    """Адаптирует RemoteBook к словарю, совместимому с UserStateStore (book_key + fallback_fp)."""
    return {
        "book_key": make_online_book_key(book),
        "author": str(book.author_display or "").strip(),
        "title": str(book.title or "").strip(),
        "series": str(book.series or "").strip(),
        "serno": str(book.series_index or "").strip(),
    }


def is_book_downloadable(
    book: RemoteBook,
    *,
    allow_comics: bool = False,
    preferred_formats: Sequence[str] | None = None,
    file_exists: Callable[[str], bool] | None = None,
) -> bool:
    """Возвращает True, если книгу (или комикс при allow_comics=True) можно скачать из облака."""
    media_ok = book.is_text or (allow_comics and book.media_type == MEDIA_TYPE_COMIC)
    if book.is_drm_only or not media_ok:
        return False
    if is_strict_format_priority(preferred_formats):
        return not has_local_format(
            book,
            preferred_formats,
            verify_exists=file_exists is not None,
            file_exists=file_exists,
        )
    return not book.is_downloaded


def is_book_ready_local(
    book: RemoteBook,
    *,
    file_exists: Callable[[str], bool] | None = None,
) -> bool:
    """Возвращает True, если книга скачана и хотя бы один локальный файл существует на диске."""
    exists_fn = file_exists or os.path.isfile
    if book.is_downloaded and book.local_path and exists_fn(book.local_path):
        return True
    return bool(get_book_local_files(book, verify_exists=True, file_exists=exists_fn))


def _resolve_local_book_format(book: RemoteBook) -> str:
    fmt = str(book.local_format or "").strip().lower().lstrip(".")
    if fmt:
        return fmt
    if book.local_path:
        _stem, ext = split_ebook_ext(os.path.basename(book.local_path))
        return ext.lower().lstrip(".")
    return ""


def can_write_back_local_book(
    book: RemoteBook,
    *,
    file_exists: Callable[[str], bool] | None = None,
) -> bool:
    """Возвращает True, если локальный файл книги/комикса поддерживает атомарную запись метаданных."""
    if not is_book_ready_local(book, file_exists=file_exists):
        return False
    return _resolve_local_book_format(book) in LOCAL_WRITABLE_FORMATS


def is_local_cbr_book(
    book: RemoteBook,
    *,
    file_exists: Callable[[str], bool] | None = None,
) -> bool:
    """Возвращает True, если локальный файл является комиксом .cbr."""
    if not is_book_ready_local(book, file_exists=file_exists):
        return False
    return _resolve_local_book_format(book) == "cbr"


def build_online_book_details_html(
    book: RemoteBook,
    details: Mapping[str, Any] | None,
    *,
    link_color: str = "#5E9BFF",
    tr_fn: Callable[..., str],
    is_local_folder: bool = False,
) -> str:
    """Строит безопасный (HTML-экранированный) HTML карточки описания книги/комикса."""
    del link_color  # зарезервировано для единообразия с build_book_details_html
    title = _html.escape(str(book.title or book.remote_id or ""), quote=True)
    authors_txt = _html.escape(str(book.author_display or "").strip() or "—", quote=True)
    series_txt = _html.escape(format_book_series(book) or "—", quote=True)
    genres_list = [get_genre_label(g, tr_fn) for g in (book.genres or ()) if str(g).strip()]
    genres_txt = _html.escape(", ".join(genres_list) or "—", quote=True)

    extra = _parse_book_extra(book)
    page_count = int((details or {}).get("page_count") or extra.get("page_count") or 0)
    manga_flag = str((details or {}).get("manga") or extra.get("manga") or "").strip().lower()
    is_rtl = manga_flag in ("yes", "yesandrighttoleft")

    annotation = str((details or {}).get("annotation") or book.annotation or "").strip()
    if details is None and book.local_path:
        anno_html = f'<p style="opacity:0.65;">{_html.escape(tr_fn("library.details_loading"))}</p>'
    elif annotation:
        paras = [_html.escape(p.strip()) for p in annotation.splitlines() if p.strip()]
        anno_html = "".join(f"<p style='margin:6px 0;line-height:1.45;'>{p}</p>" for p in paras)
    else:
        anno_html = f'<p style="opacity:0.6;">{_html.escape(tr_fn("library.details_no_annotation"))}</p>'

    fmt_str = (book.local_format or format_book_formats(book) or "").upper()
    size_val = int((details or {}).get("size_bytes") or book.local_size or book.size_bytes or 0)
    size_str = format_bytes_human(size_val) if size_val > 0 else ""

    meta_badges: list[str] = []
    if fmt_str:
        meta_badges.append(fmt_str)
    if size_str:
        meta_badges.append(size_str)
    if page_count > 0:
        meta_badges.append(tr_fn("online_lib.detail_pages", count=page_count))
    if is_rtl:
        meta_badges.append("RTL")
    if book.year:
        meta_badges.append(str(book.year))
    if book.lang:
        meta_badges.append(str(book.lang).upper())

    local_files = get_book_local_files(book, verify_exists=False)
    ordered_local = _order_format_keys(local_files.keys())
    cloud_only = _collect_cloud_only_formats(book, local_files)

    footer_lines: list[str] = []
    if meta_badges:
        footer_lines.append(
            f"<b>{_html.escape(tr_fn('online_lib.detail_format_info'))}</b> "
            f"{_html.escape(' • '.join(meta_badges))}"
        )
    if len(ordered_local) > 1:
        copy_rows: list[str] = []
        for lfmt in ordered_local:
            info = local_files[lfmt]
            lpath = str(info.get("path") or "")
            lsize = int(info.get("size") or 0)
            sz_part = f" ({format_bytes_human(lsize)})" if lsize > 0 else ""
            copy_rows.append(
                f"&nbsp;&nbsp;• <b>{_html.escape(lfmt.upper())}</b>"
                f"{_html.escape(sz_part)} — {_html.escape(lpath)}"
            )
        footer_lines.append(
            f"<b>{_html.escape(tr_fn('online_lib.detail_downloaded_formats'))}</b><br>"
            + "<br>".join(copy_rows)
        )
    elif book.local_path:
        footer_lines.append(
            f"<b>{_html.escape(tr_fn('library.detail_path'))}</b> "
            f"{_html.escape(book.local_path)}"
        )
    elif not is_local_folder:
        st_key, st_params = describe_book_status(book)
        footer_lines.append(
            f"<b>{_html.escape(tr_fn('online_lib.detail_status'))}</b> "
            f"{_html.escape(tr_fn(st_key, **st_params))}"
        )
    if not is_local_folder and cloud_only:
        footer_lines.append(
            f"<b>{_html.escape(tr_fn('online_lib.detail_cloud_formats'))}</b> "
            f"{_html.escape(', '.join(f.upper() for f in cloud_only))}"
        )

    footer_html = (
        "<div style='margin-top:10px;padding:8px 10px;border-radius:6px;"
        "background:rgba(127,127,127,0.14);font-size:12px;line-height:1.45;'>"
        + "<br>".join(footer_lines)
        + "</div>"
        if footer_lines
        else ""
    )

    return (
        f"<h2 style='margin:0 0 8px 0;font-size:18px;'>{title}</h2>"
        f"<div style='margin-bottom:8px;line-height:1.45;'>"
        f"<b>{_html.escape(tr_fn('library.detail_author'))}</b> {authors_txt}<br>"
        f"<b>{_html.escape(tr_fn('library.detail_genre'))}</b> {genres_txt}<br>"
        f"<b>{_html.escape(tr_fn('library.detail_series'))}</b> {series_txt}"
        f"</div>"
        f"{anno_html}"
        f"{footer_html}"
    )


def format_book_series(book: RemoteBook) -> str:
    """Форматирует название серии и номер книги для отображения в таблице."""
    series_txt = str(book.series or "")
    if series_txt and book.series_index:
        return f"{series_txt} #{book.series_index}"
    if not series_txt and book.series_index:
        return f"#{book.series_index}"
    return series_txt


def _order_format_keys(keys: Sequence[str] | Any) -> list[str]:
    norm_keys = [str(k or "").strip().lower().lstrip(".") for k in keys if str(k or "").strip()]
    seen: set[str] = set()
    ordered: list[str] = []
    for prio in DEFAULT_FORMAT_PRIORITY:
        if prio in norm_keys and prio not in seen:
            seen.add(prio)
            ordered.append(prio)
    for k in norm_keys:
        if k not in seen:
            seen.add(k)
            ordered.append(k)
    return ordered


def _collect_cloud_only_formats(
    book: RemoteBook,
    local_files: Mapping[str, Any],
) -> list[str]:
    covered: set[str] = set()
    for lfmt in local_files:
        covered.update(expand_equivalent_formats(lfmt))
    cloud: list[str] = []
    for raw_fmt in book.available_formats or ():
        fmt = str(raw_fmt or "").strip().lower().lstrip(".")
        if not fmt or fmt in covered:
            continue
        cloud.append(fmt)
        covered.update(expand_equivalent_formats(fmt))
    return cloud


def build_book_format_badges(
    book: RemoteBook,
    *,
    max_items: int = 5,
    file_exists: Callable[[str], bool] | None = None,
) -> tuple[list[tuple[str, bool]], int]:
    """Возвращает список бейджей (FORMAT_UPPER, is_downloaded) и число скрытых форматов."""
    local_files = get_book_local_files(
        book,
        verify_exists=file_exists is not None,
        file_exists=file_exists,
    )
    ordered_local = _order_format_keys(local_files.keys())
    cloud_only = _collect_cloud_only_formats(book, local_files)
    badges: list[tuple[str, bool]] = [(f.upper(), True) for f in ordered_local]
    badges.extend((f.upper(), False) for f in cloud_only)
    limit = max(1, int(max_items or 5))
    if len(badges) <= limit:
        return badges, 0
    return badges[:limit], len(badges) - limit


def describe_book_formats_tooltip(
    book: RemoteBook,
    *,
    tr_fn: Callable[..., str] | None = None,
    file_exists: Callable[[str], bool] | None = None,
) -> str:
    """Формирует подробный tooltip для колонки форматов (скачанные копии и доступные в облаке)."""
    local_files = get_book_local_files(
        book,
        verify_exists=file_exists is not None,
        file_exists=file_exists,
    )
    ordered_local = _order_format_keys(local_files.keys())
    cloud_only = _collect_cloud_only_formats(book, local_files)
    if not ordered_local and not cloud_only:
        return ""
    dl_hdr = tr_fn("online_lib.formats_tooltip_downloaded") if tr_fn else "Downloaded:"
    cloud_hdr = tr_fn("online_lib.formats_tooltip_cloud") if tr_fn else "Available in cloud:"
    lines: list[str] = []
    if ordered_local:
        lines.append(dl_hdr)
        for lfmt in ordered_local:
            info = local_files[lfmt]
            lpath = str(info.get("path") or "")
            lsize = int(info.get("size") or 0)
            sz_part = f" ({format_bytes_human(lsize)})" if lsize > 0 else ""
            lines.append(f"  • {lfmt.upper()}{sz_part} — {lpath}" if lpath else f"  • {lfmt.upper()}{sz_part}")
    if cloud_only:
        lines.append(f"{cloud_hdr} {', '.join(f.upper() for f in cloud_only)}")
    return "\n".join(lines)


def format_book_formats(book: RemoteBook, *, max_items: int = 4) -> str:
    """Форматирует список доступных форматов книги."""
    badges, overflow = build_book_format_badges(book, max_items=max_items)
    if not badges:
        return ""
    text = ", ".join(fmt for fmt, _dl in badges)
    return f"{text} +{overflow}" if overflow > 0 else text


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
    allow_comics: bool = False,
    local_folder: bool = False,
) -> tuple[str, dict[str, Any]]:
    """Возвращает ключ локализации и параметры статуса книги."""
    if book.media_type == MEDIA_TYPE_AUDIO:
        return ("online_lib.status_audio_skipped", {})
    if book.media_type == MEDIA_TYPE_COMIC and not allow_comics:
        return ("online_lib.status_comic_skipped", {})
    if is_book_ready_local(book, file_exists=file_exists):
        fmt = (book.local_format or "").upper()
        if local_folder:
            size_str = format_bytes_human(book.local_size or book.size_bytes)
            if fmt and (book.local_size or book.size_bytes):
                return ("online_lib.status_local_fmt_size", {"fmt": fmt, "size": size_str})
            if fmt:
                return ("online_lib.status_local_fmt", {"fmt": fmt})
            return ("online_lib.status_local_file", {})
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
        if err_code == "drm":
            return ("online_lib.status_drm", {})
        if privacy == "disable" or err_code in ("notfound", "downloaddisabled", "only_online"):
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


def get_book_web_url(book: RemoteBook, source: LibrarySourceConfig | None = None) -> str:
    """Возвращает безопасный HTTP(S)-адрес страницы книги на сайте источника или пустую строку."""
    extra = _parse_book_extra(book)
    for key in ("book_url", "work_url", "web_url", "url", "alternate_url"):
        cand = str(extra.get(key) or "").strip()
        if cand and is_safe_http_url(cand, allow_relative=False, require_https=False):
            return cand
    if source is not None and book.remote_id:
        rid = urllib.parse.quote(str(book.remote_id).strip(), safe="")
        if source.provider_type == PROVIDER_LITRES:
            base = str(source.url or DEFAULT_LITRES_URL).strip().rstrip("/")
            cand = f"{base}/book/{rid}/"
            if is_safe_http_url(cand, allow_relative=False, require_https=False):
                return cand
        elif source.provider_type == PROVIDER_AUTHOR_TODAY:
            base = str(source.url or DEFAULT_AUTHOR_TODAY_URL).strip().rstrip("/")
            cand = f"{base}/work/{rid}"
            if is_safe_http_url(cand, allow_relative=False, require_https=False):
                return cand
    return ""


def filter_undownloaded_books(
    books: Sequence[RemoteBook],
    *,
    file_exists: Callable[[str], bool] | None = None,
    allow_comics: bool = False,
) -> list[RemoteBook]:
    """Возвращает все нескачанные книги (и комиксы при allow_comics=True), включая read-only и DRM."""
    return [
        b
        for b in books
        if (b.is_text or (allow_comics and b.media_type == MEDIA_TYPE_COMIC))
        and not is_book_ready_local(b, file_exists=file_exists)
    ]


def render_undownloaded_books_html(
    books: Sequence[RemoteBook],
    *,
    source: LibrarySourceConfig | None = None,
    source_name: str = "",
    title: str = "",
    lang: str = "ru",
    status_resolver: Callable[[RemoteBook], str] | None = None,
    col_labels: Sequence[str] | None = None,
    link_label: str = "",
    generated_at: str = "",
) -> str:
    """Генерирует автономный HTML-список нескачанных книг со ссылками на страницы на сайте."""
    clean_lang = "en" if str(lang or "").strip().lower().startswith("en") else "ru"
    src_title = str(source_name or (source.name if source is not None else "") or "").strip()
    if title:
        page_title = str(title).strip()
    elif clean_lang == "en":
        page_title = f"Undownloaded Books — {src_title}" if src_title else "Undownloaded Books"
    else:
        page_title = f"Нескачанные книги — {src_title}" if src_title else "Нескачанные книги"

    cols = list(col_labels or ())
    if len(cols) < 6:
        if clean_lang == "en":
            cols = ["#", "Title", "Author", "Series", "Status", "Website"]
        else:
            cols = ["№", "Название", "Автор", "Серия", "Статус", "Сайт"]
    open_lbl = str(link_label or ("Open" if clean_lang == "en" else "Открыть")).strip()
    ts_text = str(generated_at or datetime.now().strftime("%Y-%m-%d %H:%M")).strip()
    count_lbl = f"Total: {len(books)}" if clean_lang == "en" else f"Всего книг: {len(books)}"

    rows_html: list[str] = []
    for idx, book in enumerate(books, start=1):
        web_url = get_book_web_url(book, source)
        safe_title = _html.escape(str(book.title or ""), quote=True)
        safe_author = _html.escape(str(book.author_display or ""), quote=True)
        safe_series = _html.escape(format_book_series(book), quote=True)
        if status_resolver is not None:
            raw_status = str(status_resolver(book) or "")
        else:
            st_key, _st_params = describe_book_status(book)
            raw_status = st_key
        safe_status = _html.escape(raw_status, quote=True)
        status_tip = describe_book_status_tooltip(book)
        tip_attr = f' title="{_html.escape(status_tip, quote=True)}"' if status_tip else ""

        if web_url:
            safe_url = _html.escape(web_url, quote=True)
            title_cell = f'<a href="{safe_url}" target="_blank" rel="noopener noreferrer">{safe_title}</a>'
            link_cell = (
                f'<a class="btn" href="{safe_url}" target="_blank" rel="noopener noreferrer">'
                f"{_html.escape(open_lbl, quote=True)}</a>"
            )
        else:
            title_cell = safe_title
            link_cell = "—"

        rows_html.append(
            "<tr>"
            f'<td class="num">{idx}</td>'
            f"<td>{title_cell}</td>"
            f"<td>{safe_author}</td>"
            f"<td>{safe_series}</td>"
            f'<td{tip_attr}>{safe_status}</td>'
            f'<td class="link">{link_cell}</td>'
            "</tr>"
        )

    body_rows = "\n".join(rows_html)
    head_cells = "".join(f"<th>{_html.escape(str(c), quote=True)}</th>" for c in cols[:6])
    return (
        "<!DOCTYPE html>\n"
        f'<html lang="{clean_lang}">\n'
        "<head>\n"
        '<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{_html.escape(page_title, quote=True)}</title>\n"
        "<style>\n"
        ":root { color-scheme: light dark; }\n"
        "body { font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; "
        "margin: 24px; line-height: 1.45; color: #1f2328; background: #ffffff; }\n"
        "@media (prefers-color-scheme: dark) { "
        "body { color: #e6edf3; background: #0d1117; } "
        "table { border-color: #30363d; } "
        "th { background: #161b22; } "
        "tr:nth-child(even) { background: #161b22; } "
        "a { color: #58a6ff; } "
        ".meta { color: #8b949e; } "
        ".btn { border-color: #30363d; background: #21262d; } }\n"
        "h1 { font-size: 20px; margin: 0 0 6px 0; }\n"
        ".meta { font-size: 13px; color: #57606a; margin-bottom: 16px; }\n"
        "table { width: 100%; border-collapse: collapse; border: 1px solid #d0d7de; font-size: 14px; }\n"
        "th, td { padding: 8px 10px; border-bottom: 1px solid #d0d7de; text-align: left; vertical-align: top; }\n"
        "th { background: #f6f8fa; font-weight: 600; }\n"
        "tr:nth-child(even) { background: #f6f8fa; }\n"
        "td.num { width: 40px; text-align: right; color: #57606a; }\n"
        "td.link { white-space: nowrap; }\n"
        "a { color: #0969da; text-decoration: none; }\n"
        "a:hover { text-decoration: underline; }\n"
        ".btn { display: inline-block; padding: 3px 10px; border: 1px solid #d0d7de; "
        "border-radius: 6px; background: #f6f8fa; font-size: 13px; }\n"
        "</style>\n"
        "</head>\n"
        "<body>\n"
        f"<h1>{_html.escape(page_title, quote=True)}</h1>\n"
        f'<div class="meta">{_html.escape(count_lbl, quote=True)} &bull; {_html.escape(ts_text, quote=True)}</div>\n'
        "<table>\n"
        f"<thead><tr>{head_cells}</tr></thead>\n"
        "<tbody>\n"
        f"{body_rows}\n"
        "</tbody>\n"
        "</table>\n"
        "</body>\n"
        "</html>\n"
    )


def build_online_import_entry(
    book: RemoteBook,
    *,
    preferred_formats: Sequence[str] | None = None,
    explicit_format: str = "",
    file_exists: Callable[[str], bool] | None = None,
) -> dict[str, Any]:
    """Собирает структуру импорта локально скачанной книги для конвертера/ридера."""
    resolved_path = ""
    if explicit_format:
        norm_explicit = str(explicit_format).strip().lower().lstrip(".")
        local_files = get_book_local_files(
            book,
            verify_exists=file_exists is not None,
            file_exists=file_exists,
        )
        entry = local_files.get(norm_explicit)
        if entry and entry.get("path"):
            resolved_path = str(entry["path"])
    if not resolved_path:
        resolved_path, _fmt = resolve_book_local_file(
            book,
            preferred_formats=preferred_formats,
            verify_exists=file_exists is not None,
            file_exists=file_exists,
        )
    if not resolved_path:
        resolved_path = book.local_path
    series = str(book.series or "").strip()
    serno = str(book.series_index or "").strip() if series else ""
    return {
        "path": resolved_path,
        "archive_entry": None,
        "display_name": os.path.basename(resolved_path),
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
    allow_comics: bool = False,
    preferred_formats: Sequence[str] | None = None,
) -> SelectionSummary:
    """Разделяет выбранные книги на доступные к скачиванию и готовые локально."""
    downloadable = [
        b
        for b in books
        if is_book_downloadable(
            b,
            allow_comics=allow_comics,
            preferred_formats=preferred_formats,
            file_exists=file_exists,
        )
    ]
    downloaded = [b for b in books if is_book_ready_local(b, file_exists=file_exists)]
    import_entries = [
        build_online_import_entry(
            b,
            preferred_formats=preferred_formats,
            file_exists=file_exists,
        )
        for b in downloaded
    ]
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
