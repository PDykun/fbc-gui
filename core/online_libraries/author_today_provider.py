"""Провайдер сетевой библиотеки Author.Today для FBC GUI (строго легальный режим).

Работает исключительно с официальным REST API Author.Today (https://api.author.today/v1/)
и скачивает только книги, для которых автор явно разрешил загрузку файла (allowDownloads=True).
Книги с ограничением скачивания помечаются как is_drm_only=True с сохранением точной причины.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, replace
from typing import Any

from core.fb2.cleaner_engine import apply_spam_cleanup, scan_fb2_for_spam
from core.fb2.cleaner_rules import load_cleaner_rules
from core.fs_utils import atomic_replace
from core.logger import get_logger
from core.online_libraries.base import (
    AuthRequiredError,
    DrmRestrictedError,
    OnlineLibraryError,
    OnlineLibraryProvider,
    register_provider,
)
from core.online_libraries.credentials import OnlineLibraryCredentials
from core.online_libraries.models import (
    DEFAULT_AUTHOR_TODAY_URL,
    MEDIA_TYPE_AUDIO,
    MEDIA_TYPE_TEXT,
    PROVIDER_AUTHOR_TODAY,
    LibrarySourceConfig,
    RemoteBook,
    SyncResult,
)
from core.online_libraries.storage import (
    extract_filename_from_content_disposition,
    extract_filename_from_url,
)
from core.updater import (
    _build_ssl_context,
    is_allowed_update_host,
    is_safe_http_url,
    safe_urlopen,
)
from core.version import __version__ as FBC_VERSION
from core.zip_security import (
    ZipReadBudget,
    ZipSecurityError,
    read_zip_entry_streaming,
    validate_zip_entries_count,
)

logger = get_logger("online_libraries.author_today")

DEFAULT_AUTHOR_TODAY_API_URL = "https://api.author.today/v1"
DEFAULT_AUTHOR_TODAY_ALLOWED_HOSTS = ("author.today", "api.author.today", "cm.author.today")
DEFAULT_AUTHOR_TODAY_USER_AGENT = f"FBC-GUI/{FBC_VERSION} (AuthorToday)"
DEFAULT_AUTHOR_TODAY_TIMEOUT_SEC = 20.0
DEFAULT_AUTHOR_TODAY_DOWNLOAD_TIMEOUT_SEC = 60.0
DEFAULT_AUTHOR_TODAY_PAGE_SIZE = 50
DEFAULT_AUTHOR_TODAY_MAX_PAGES = 100
DEFAULT_AUTHOR_TODAY_MIN_INTERVAL_SEC = 0.12
DEFAULT_AUTHOR_TODAY_DETAILS_WORKERS = 3
MAX_AUTHOR_TODAY_API_BYTES = 8 * 1024 * 1024
MAX_AUTHOR_TODAY_DOWNLOAD_BYTES = 100 * 1024 * 1024
_DOWNLOAD_CHUNK_SIZE = 64 * 1024
_ZIP_MAGIC = b"PK\x03\x04"

SUPPORTED_AUTHOR_TODAY_FORMATS = ("fb2", "fb2.zip", "epub", "mobi", "txt")
_DRM_DOWNLOAD_ERROR_CODES = frozenset(
    {
        "notfound",
        "accessonlyforsubscribers",
        "accessonlyforfriends",
        "purchaserequired",
        "downloaddisabled",
    }
)
_CD_FILENAME_RE = re.compile(r'filename="?([^";]+)"?', re.IGNORECASE)
_UNSAFE_HEADER_RE = re.compile(r"[\r\n\x00]")


@dataclass(slots=True)
class CleanerReport:
    """Сводка результатов автоочистки скачанного FB2-файла."""

    cleaned: bool = False
    mode: str = "high"
    matched_count: int = 0
    removed_count: int = 0
    removed_orphan_binaries: int = 0
    old_size: int = 0
    new_size: int = 0
    fired_rules: tuple[str, ...] = ()
    skipped_reason: str = ""


def _clean_header_value(value: str) -> str:
    text = str(value or "").strip()
    if not text or _UNSAFE_HEADER_RE.search(text):
        return ""
    return text


def _normalize_bearer_token(raw_token: str) -> str:
    cleaned = _clean_header_value(raw_token)
    if cleaned.lower().startswith("bearer "):
        cleaned = cleaned[7:].strip()
    return cleaned


def _extract_str(obj: Mapping[str, Any], *keys: str) -> str:
    for key in keys:
        val = obj.get(key)
        if isinstance(val, (str, int, float)) and not isinstance(val, bool):
            text = str(val).strip()
            if text:
                return text
    return ""


def _extract_bool(obj: Mapping[str, Any], *keys: str) -> bool | None:
    for key in keys:
        if key in obj and obj[key] is not None:
            val = obj[key]
            if isinstance(val, bool):
                return val
            if isinstance(val, (int, float)):
                return bool(val)
            if isinstance(val, str):
                low = val.strip().lower()
                if low in ("true", "1", "yes"):
                    return True
                if low in ("false", "0", "no"):
                    return False
    return None


def _extract_int(obj: Mapping[str, Any], *keys: str, default: int = 0) -> int:
    for key in keys:
        val = obj.get(key)
        if val is None or isinstance(val, bool):
            continue
        try:
            return int(val)
        except (TypeError, ValueError):
            continue
    return default


def _parse_authors(raw: Mapping[str, Any]) -> tuple[str, ...]:
    names: list[str] = []
    for key in ("authorFIO", "coAuthorFIO", "secondCoAuthorFIO"):
        val = str(raw.get(key) or "").strip()
        if val and val not in names:
            names.append(val)
    if not names:
        fallback = str(raw.get("authorUserName") or "").strip()
        if fallback:
            names.append(fallback)
    authors_list = raw.get("authors")
    if isinstance(authors_list, list):
        for item in authors_list:
            if isinstance(item, str) and item.strip():
                if item.strip() not in names:
                    names.append(item.strip())
            elif isinstance(item, dict):
                name = _extract_str(item, "fio", "fullName", "name", "userName")
                if name and name not in names:
                    names.append(name)
    return tuple(names)


def _parse_genres(raw: Mapping[str, Any]) -> tuple[str, ...]:
    genres: list[str] = []
    for key in ("genre", "firstSubGenre", "secondSubGenre"):
        val = raw.get(key)
        if isinstance(val, str) and val.strip():
            genres.append(val.strip().lower())
        elif isinstance(val, dict):
            title = _extract_str(val, "title", "name", "code")
            if title:
                genres.append(title.lower())
    raw_list = raw.get("genres")
    if isinstance(raw_list, list):
        for item in raw_list:
            if isinstance(item, str) and item.strip():
                genres.append(item.strip().lower())
            elif isinstance(item, dict):
                title = _extract_str(item, "title", "name", "code")
                if title:
                    genres.append(title.lower())
    return tuple(dict.fromkeys(genres))


def _detect_download_allowed(raw: Mapping[str, Any]) -> bool | None:
    """Определяет, разрешил ли автор официальное скачивание файла (None = неизвестно до /details)."""
    flag = _extract_bool(
        raw,
        "allowDownloads",
        "downloadAllowed",
        "isDownloadAllowed",
        "allowDownload",
        "canDownload",
        "isDownloadable",
    )
    if flag is not None:
        return flag
    files = raw.get("files") or raw.get("downloadLinks") or raw.get("downloads")
    if isinstance(files, (list, dict)):
        return len(files) > 0
    return None


def _detect_work_status(raw: Mapping[str, Any]) -> str:
    is_finished = _extract_bool(raw, "isFinished", "finished")
    if is_finished is True:
        return "finished"
    if is_finished is False:
        return "in_progress"
    raw_status = _extract_str(raw, "status", "workStatus").lower()
    if raw_status in ("finished", "completed", "done"):
        return "finished"
    if raw_status in ("inprogress", "in_progress", "draft", "writing", "subscription"):
        return "in_progress"
    return "unknown"


def _extract_official_download_urls(
    raw: Mapping[str, Any],
    work_id: str,
    api_base_url: str,
    web_base_url: str,
    *,
    download_allowed: bool | None,
) -> tuple[tuple[str, ...], dict[str, str]]:
    """Извлекает официальные API-ссылки скачивания для книг с разрешённой загрузкой."""
    if download_allowed is not True:
        return (), {}

    urls: dict[str, str] = {}
    formats_raw = raw.get("files") or raw.get("downloadLinks") or raw.get("downloads")
    if isinstance(formats_raw, dict):
        for fmt, link in formats_raw.items():
            norm = str(fmt or "").strip().lower().lstrip(".")
            if norm in SUPPORTED_AUTHOR_TODAY_FORMATS and isinstance(link, str) and link.strip():
                urls[norm] = urllib.parse.urljoin(web_base_url.rstrip("/") + "/", link.strip())
    elif isinstance(formats_raw, list):
        for entry in formats_raw:
            if not isinstance(entry, dict):
                continue
            norm = _extract_str(entry, "format", "type", "ext").lower().lstrip(".")
            link = _extract_str(entry, "url", "downloadUrl", "link")
            if norm in SUPPORTED_AUTHOR_TODAY_FORMATS and link:
                urls[norm] = urllib.parse.urljoin(web_base_url.rstrip("/") + "/", link)

    if not urls and work_id:
        wid = urllib.parse.quote(work_id, safe="")
        base = api_base_url.rstrip("/")
        for fmt in ("fb2", "epub", "mobi", "txt"):
            urls[fmt] = f"{base}/work/{wid}/download?type={fmt}&trial=false&withoutImages=false"

    return tuple(urls.keys()), urls


def parse_author_today_work_item(
    raw: Mapping[str, Any],
    *,
    source_id: str = PROVIDER_AUTHOR_TODAY,
    api_base_url: str = DEFAULT_AUTHOR_TODAY_API_URL,
    web_base_url: str = DEFAULT_AUTHOR_TODAY_URL,
) -> RemoteBook | None:
    """Конвертирует JSON-запись книги Author.Today в RemoteBook FBC GUI."""
    if not isinstance(raw, Mapping):
        return None
    work = raw.get("work") if isinstance(raw.get("work"), Mapping) else raw
    work_id = _extract_str(work, "id", "workId")
    if not work_id:
        return None

    title = _extract_str(work, "title", "name") or f"Work #{work_id}"
    authors = _parse_authors(work)
    series = _extract_str(work, "seriesTitle", "cycleTitle")
    if not series and isinstance(work.get("series"), Mapping):
        series = _extract_str(work["series"], "title", "name")

    explicit_num = _extract_str(work, "seriesWorkNumber", "numberInSeries")
    raw_order = work.get("seriesOrder")
    if explicit_num and explicit_num != "0":
        series_index = explicit_num
    elif raw_order is not None and not isinstance(raw_order, bool) and series:
        try:
            series_index = str(int(raw_order) + 1)
        except (TypeError, ValueError):
            series_index = str(raw_order).strip()
    else:
        series_index = _extract_str(work, "cycleOrder")
        if series_index == "0":
            series_index = ""

    genres = _parse_genres(work)
    annotation = _extract_str(work, "annotation", "description")
    cover_url = _extract_str(work, "coverUrl", "cover")
    if cover_url and not cover_url.startswith(("http://", "https://")):
        cover_url = urllib.parse.urljoin("https://cm.author.today/", cover_url)

    work_form = _extract_str(work, "format", "workForm").lower()
    is_audio = bool(_extract_bool(work, "isAudio") or work_form == "audiobook")
    media_type = MEDIA_TYPE_AUDIO if is_audio else MEDIA_TYPE_TEXT

    download_allowed = _detect_download_allowed(work)
    if download_allowed is None and raw is not work:
        download_allowed = _detect_download_allowed(raw)
    avail_fmts, dl_urls = _extract_official_download_urls(
        work,
        work_id,
        api_base_url,
        web_base_url,
        download_allowed=download_allowed,
    )

    work_status = _detect_work_status(work)
    chapter_count = _extract_int(work, "chapterCount", "chaptersCount", default=0)
    if chapter_count == 0 and isinstance(work.get("chapters"), list):
        chapter_count = len(work["chapters"])
    last_mod = _extract_str(work, "lastUpdateTime", "lastModificationTime", "modifiedAt")
    purchased = _extract_bool(work, "isPurchased", "isBought")
    if purchased is None and raw is not work:
        purchased = _extract_bool(raw, "isPurchased", "isBought")
    price = _extract_int(work, "price", default=0)
    shelf = _extract_str(raw, "inLibraryState", "libraryState", "shelf", "state")

    year = ""
    pub_date = _extract_str(work, "finishTime", "lastUpdateTime", "lastModificationTime", "creationTime")
    if len(pub_date) >= 4 and pub_date[:4].isdigit():
        year = pub_date[:4]

    raw_dl_err_code = _extract_str(work, "downloadErrorCode")
    raw_dl_err_msg = _extract_str(work, "downloadErrorMessage")
    if download_allowed is True and not raw_dl_err_msg and raw_dl_err_code.lower() == "invalidtoken":
        raw_dl_err_code = ""

    extra = {
        "provider": PROVIDER_AUTHOR_TODAY,
        "work_url": f"{web_base_url.rstrip('/')}/work/{work_id}",
        "work_status": work_status,
        "chapter_count": chapter_count,
        "text_length": _extract_int(work, "textLength", default=0),
        "last_modified": last_mod,
        "download_allowed": download_allowed,
        "download_error_code": raw_dl_err_code,
        "download_error_message": raw_dl_err_msg,
        "privacy_downloads": _extract_str(work, "privacyDownloads"),
        "is_purchased": bool(purchased) if purchased is not None else False,
        "is_free": price == 0,
        "shelf": shelf,
    }

    return RemoteBook(
        source_id=source_id,
        remote_id=work_id,
        title=title,
        authors=authors,
        series=series,
        series_index=series_index,
        genres=genres,
        lang="ru",
        annotation=annotation,
        cover_url=cover_url,
        media_type=media_type,
        available_formats=avail_fmts,
        download_urls=dl_urls,
        is_drm_only=(download_allowed is False),
        size_bytes=_extract_int(work, "textLength", default=0),
        purchased_at=_extract_str(raw, "purchaseTime", "addedToLibraryTime", "addedAt", "purchasedAt"),
        year=year,
        extra_json=json.dumps(extra, ensure_ascii=False),
    )


def _merge_work_details(base: RemoteBook, details: RemoteBook) -> RemoteBook:
    """Объединяет базовую запись из user-library со статусом скачивания и форматами из /work/{id}/details."""
    try:
        base_extra = json.loads(base.extra_json or "{}")
        if not isinstance(base_extra, dict):
            base_extra = {}
    except (ValueError, TypeError):
        base_extra = {}
    try:
        det_extra = json.loads(details.extra_json or "{}")
        if not isinstance(det_extra, dict):
            det_extra = {}
    except (ValueError, TypeError):
        det_extra = {}

    merged_extra = dict(base_extra)
    for key in (
        "download_allowed",
        "download_error_code",
        "download_error_message",
        "privacy_downloads",
    ):
        if key in det_extra:
            merged_extra[key] = det_extra[key]
    for key in ("chapter_count", "text_length", "last_modified", "work_status"):
        val = det_extra.get(key)
        if val and (not merged_extra.get(key) or merged_extra.get(key) == "unknown"):
            merged_extra[key] = val

    return replace(
        base,
        annotation=base.annotation or details.annotation,
        genres=base.genres or details.genres,
        cover_url=base.cover_url or details.cover_url,
        available_formats=details.available_formats,
        download_urls=details.download_urls,
        is_drm_only=details.is_drm_only,
        extra_json=json.dumps(merged_extra, ensure_ascii=False),
    )


def _detect_format_from_headers(fallback_fmt: str, content_type: str, content_disp: str, file_path: str) -> str:
    cdisp_match = _CD_FILENAME_RE.search(content_disp or "")
    if cdisp_match:
        fname = cdisp_match.group(1).strip().lower()
        if fname.endswith(".fb2.zip"):
            return "fb2.zip"
        for ext in ("fb2", "epub", "mobi", "txt"):
            if fname.endswith(f".{ext}"):
                return ext

    ctype = (content_type or "").lower()
    if "application/epub" in ctype:
        return "epub"
    if "application/zip" in ctype and fallback_fmt in ("fb2", "fb2.zip"):
        return "fb2.zip"

    if os.path.isfile(file_path):
        try:
            with open(file_path, "rb") as fh:
                magic = fh.read(4)
            if magic == _ZIP_MAGIC and fallback_fmt == "fb2":
                return "fb2.zip"
        except OSError:
            pass
    return fallback_fmt or "fb2"


def clean_downloaded_fb2(
    filepath: str,
    *,
    fmt: str = "",
    mode: str = "high",
    lang: str = "ru",
    remove_orphan_binaries: bool = True,
) -> CleanerReport:
    """Прогоняет скачанный .fb2 или .fb2.zip через встроенный Чистильщик FBC GUI."""
    if mode not in ("high", "all"):
        raise ValueError(f"Unsupported cleaner mode: {mode!r}")
    if not os.path.isfile(filepath):
        raise FileNotFoundError(f"Файл не найден: {filepath}")

    norm_fmt = str(fmt or "").strip().lower().lstrip(".")
    low_name = filepath.lower()
    is_zip = norm_fmt in ("fb2.zip", "zip") or low_name.endswith(".fb2.zip") or low_name.endswith(".zip")
    is_fb2 = norm_fmt == "fb2" or low_name.endswith(".fb2")
    if not is_zip and not is_fb2:
        return CleanerReport(
            cleaned=False,
            mode=mode,
            skipped_reason="Unsupported format for FB2 cleaner",
        )

    fb2_entry_name = ""
    if is_zip:
        try:
            with zipfile.ZipFile(filepath, "r") as zf:
                validate_zip_entries_count(zf)
                fb2_infos = [i for i in zf.infolist() if not i.is_dir() and i.filename.lower().endswith(".fb2")]
                if not fb2_infos:
                    return CleanerReport(
                        cleaned=False,
                        mode=mode,
                        skipped_reason="No .fb2 entry inside ZIP archive",
                    )
                fb2_entry_name = fb2_infos[0].filename
                xml_bytes = read_zip_entry_streaming(zf, fb2_infos[0], budget=ZipReadBudget())
        except (zipfile.BadZipFile, ZipSecurityError) as exc:
            raise OnlineLibraryError(f"ZIP-архив не прошёл проверку безопасности: {exc}") from exc
    else:
        with open(filepath, "rb") as fh:
            xml_bytes = fh.read(MAX_AUTHOR_TODAY_DOWNLOAD_BYTES + 1)
        if len(xml_bytes) > MAX_AUTHOR_TODAY_DOWNLOAD_BYTES:
            raise OnlineLibraryError("Размер FB2 превышает допустимый лимит")

    rules = load_cleaner_rules()
    matches = scan_fb2_for_spam(xml_bytes, rules=rules, lang=lang)
    selected = matches if mode == "all" else [m for m in matches if m.confidence == "high"]
    fired_rules = tuple(dict.fromkeys(m.rule_id for m in selected))
    if not selected:
        return CleanerReport(
            cleaned=False,
            mode=mode,
            matched_count=len(matches),
            removed_count=0,
            old_size=len(xml_bytes),
            new_size=len(xml_bytes),
            fired_rules=(),
        )

    cleaned_bytes, stats = apply_spam_cleanup(
        xml_bytes,
        [m.match_id for m in selected],
        rules=rules,
        matches=matches,
        remove_orphan_binaries=remove_orphan_binaries,
        lang=lang,
    )
    removed_cnt = int(stats.get("total_removed", 0) or 0)
    if removed_cnt <= 0:
        return CleanerReport(
            cleaned=False,
            mode=mode,
            matched_count=len(matches),
            removed_count=0,
            old_size=len(xml_bytes),
            new_size=len(xml_bytes),
            fired_rules=fired_rules,
        )

    parent_dir = os.path.dirname(os.path.abspath(filepath)) or "."
    fd, tmp_path = tempfile.mkstemp(prefix=".at_clean_", suffix=".tmp", dir=parent_dir)
    os.close(fd)
    try:
        if is_zip:
            with zipfile.ZipFile(filepath, "r") as src_zf, zipfile.ZipFile(
                tmp_path, "w", compression=zipfile.ZIP_DEFLATED
            ) as dst_zf:
                for info in src_zf.infolist():
                    if info.filename == fb2_entry_name:
                        dst_zf.writestr(info.filename, cleaned_bytes)
                    elif not info.is_dir():
                        data = read_zip_entry_streaming(src_zf, info, budget=ZipReadBudget())
                        dst_zf.writestr(info.filename, data)
        else:
            with open(tmp_path, "wb") as out_fh:
                out_fh.write(cleaned_bytes)
        atomic_replace(tmp_path, filepath)
        tmp_path = ""
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass

    return CleanerReport(
        cleaned=True,
        mode=mode,
        matched_count=len(matches),
        removed_count=removed_cnt,
        removed_orphan_binaries=int(stats.get("removed_orphan_binaries", 0) or 0),
        old_size=int(stats.get("old_size", len(xml_bytes)) or len(xml_bytes)),
        new_size=int(stats.get("new_size", len(cleaned_bytes)) or len(cleaned_bytes)),
        fired_rules=fired_rules,
    )


@register_provider
class AuthorTodayLibraryProvider(OnlineLibraryProvider):
    """Официальный провайдер сетевой библиотеки Author.Today (Bearer-токен + 2FA, только DRM-free)."""

    provider_type = PROVIDER_AUTHOR_TODAY
    supports_lazy_formats = True

    def __init__(
        self,
        source: LibrarySourceConfig,
        credentials: OnlineLibraryCredentials | None = None,
        *,
        api_base_url: str = DEFAULT_AUTHOR_TODAY_API_URL,
        allowed_hosts: Sequence[str] = DEFAULT_AUTHOR_TODAY_ALLOWED_HOSTS,
        timeout: float = DEFAULT_AUTHOR_TODAY_TIMEOUT_SEC,
        download_timeout: float = DEFAULT_AUTHOR_TODAY_DOWNLOAD_TIMEOUT_SEC,
        min_request_interval: float = DEFAULT_AUTHOR_TODAY_MIN_INTERVAL_SEC,
    ) -> None:
        super().__init__(source=source, credentials=credentials)
        self.api_base_url = str(api_base_url or DEFAULT_AUTHOR_TODAY_API_URL).strip().rstrip("/")
        self.web_base_url = str(source.url or DEFAULT_AUTHOR_TODAY_URL).strip().rstrip("/")
        self.allowed_hosts = tuple(str(h).strip().lower() for h in (allowed_hosts or ()) if str(h).strip())
        self.timeout = max(2.0, float(timeout))
        self.download_timeout = max(5.0, float(download_timeout))
        self.min_request_interval = max(0.0, float(min_request_interval))
        self._rate_lock = threading.Lock()
        self._last_req_ts = 0.0

    def _get_bearer_token(self) -> str:
        raw = self.credentials.load_secret(self.source.source_id, kind="secret")
        if not raw:
            raw = self.credentials.load_secret(self.source.source_id, kind="token")
        return _normalize_bearer_token(raw)

    def save_token(self, token: str) -> bool:
        """Сохраняет Bearer-токен Author.Today в системном защищённом хранилище ключей."""
        clean = _normalize_bearer_token(token)
        return self.credentials.save_secret(self.source.source_id, clean, kind="secret")

    def _is_trusted_url(self, url: str) -> bool:
        if not is_safe_http_url(url, allow_relative=False, require_https=True):
            return False
        if self.allowed_hosts and not is_allowed_update_host(url, self.allowed_hosts):
            return False
        return True

    def _wait_rate_limit(self, cancel_event: threading.Event | None = None) -> None:
        if self.min_request_interval <= 0.0:
            return
        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise OnlineLibraryError("Операция отменена")
            with self._rate_lock:
                now = time.monotonic()
                wait_sec = self.min_request_interval - (now - self._last_req_ts)
                if wait_sec <= 0.0:
                    self._last_req_ts = now
                    return
            if cancel_event is not None:
                if cancel_event.wait(wait_sec):
                    raise OnlineLibraryError("Операция отменена")
            else:
                time.sleep(wait_sec)

    def _build_headers(
        self,
        url: str,
        *,
        accept: str = "application/json",
        include_auth: bool = True,
        referer: str = "",
    ) -> dict[str, str]:
        hdrs = {
            "User-Agent": DEFAULT_AUTHOR_TODAY_USER_AGENT,
            "Accept": accept,
            "Accept-Language": "ru",
            "Referer": referer or f"{self.web_base_url}/",
        }
        if include_auth and self._is_trusted_url(url):
            token = self._get_bearer_token()
            if token:
                hdrs["Authorization"] = f"Bearer {token}"
        return hdrs

    def _api_get_json(
        self,
        path_or_url: str,
        *,
        params: Mapping[str, Any] | None = None,
        include_auth: bool = True,
        cancel_event: threading.Event | None = None,
    ) -> Any:
        if path_or_url.startswith(("http://", "https://")):
            url = path_or_url
        else:
            url = f"{self.api_base_url}/{path_or_url.lstrip('/')}"
        if params:
            q = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None and v != ""})
            if q:
                sep = "&" if "?" in url else "?"
                url = f"{url}{sep}{q}"

        if not self._is_trusted_url(url):
            raise OnlineLibraryError(f"Недоверенный URL Author.Today: {url!r}")

        self._wait_rate_limit(cancel_event)
        req = urllib.request.Request(
            url,
            headers=self._build_headers(url, include_auth=include_auth),
            method="GET",
        )
        ctx = _build_ssl_context()
        try:
            with safe_urlopen(
                req,
                timeout=self.timeout,
                context=ctx,
                require_https=True,
                allowed_hosts=self.allowed_hosts or None,
                allow_private_ips=False,
            ) as resp:
                raw = resp.read(MAX_AUTHOR_TODAY_API_BYTES + 1)
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):
                raise AuthRequiredError(
                    f"Author.Today требует авторизации или сессия истекла (HTTP {exc.code})"
                ) from exc
            if exc.code == 429:
                raise OnlineLibraryError("Author.Today ограничил частоту запросов (HTTP 429)") from exc
            raise OnlineLibraryError(f"Ошибка HTTP {exc.code} при обращении к API Author.Today") from exc
        except (ValueError, urllib.error.URLError, OSError) as exc:
            raise OnlineLibraryError(f"Ошибка подключения к Author.Today: {exc}") from exc

        if len(raw) > MAX_AUTHOR_TODAY_API_BYTES:
            raise OnlineLibraryError("Ответ API Author.Today превышает допустимый размер")
        try:
            return json.loads(raw.decode("utf-8"))
        except Exception as exc:
            raise OnlineLibraryError(f"Некорректный JSON-ответ Author.Today: {exc}") from exc

    def _api_post_json(
        self,
        path_or_url: str,
        body: Mapping[str, Any],
        *,
        include_auth: bool = False,
        guest_bearer: bool = False,
        cancel_event: threading.Event | None = None,
    ) -> Any:
        if path_or_url.startswith(("http://", "https://")):
            url = path_or_url
        else:
            url = f"{self.api_base_url}/{path_or_url.lstrip('/')}"
        if not self._is_trusted_url(url):
            raise OnlineLibraryError(f"Недоверенный URL Author.Today: {url!r}")

        self._wait_rate_limit(cancel_event)
        headers = self._build_headers(url, include_auth=include_auth)
        headers["Content-Type"] = "application/json"
        if guest_bearer and "Authorization" not in headers:
            headers["Authorization"] = "Bearer guest"
        payload = json.dumps(dict(body), ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
        ctx = _build_ssl_context()
        try:
            with safe_urlopen(
                req,
                timeout=self.timeout,
                context=ctx,
                require_https=True,
                allowed_hosts=self.allowed_hosts or None,
                allow_private_ips=False,
            ) as resp:
                raw = resp.read(MAX_AUTHOR_TODAY_API_BYTES + 1)
        except urllib.error.HTTPError as exc:
            err_msg = ""
            try:
                err_body = exc.read(4096).decode("utf-8", errors="ignore")
                err_obj = json.loads(err_body)
                if isinstance(err_obj, dict):
                    err_msg = _extract_str(err_obj, "message", "error", "code")
            except Exception:
                err_msg = ""
            suffix = f": {err_msg}" if err_msg else ""
            if exc.code in (400, 401, 403):
                raise AuthRequiredError(
                    f"Ошибка авторизации Author.Today (HTTP {exc.code}{suffix})"
                ) from exc
            if exc.code == 429:
                raise OnlineLibraryError("Author.Today ограничил частоту запросов (HTTP 429)") from exc
            raise OnlineLibraryError(f"Ошибка HTTP {exc.code} при обращении к API Author.Today{suffix}") from exc
        except (ValueError, urllib.error.URLError, OSError) as exc:
            raise OnlineLibraryError(f"Ошибка подключения к Author.Today: {exc}") from exc

        if len(raw) > MAX_AUTHOR_TODAY_API_BYTES:
            raise OnlineLibraryError("Ответ API Author.Today превышает допустимый размер")
        try:
            return json.loads(raw.decode("utf-8"))
        except Exception as exc:
            raise OnlineLibraryError(f"Некорректный JSON-ответ Author.Today: {exc}") from exc

    def login_by_password(
        self,
        login: str,
        password: str,
        *,
        code: str = "",
        save: bool = False,
    ) -> dict[str, Any]:
        """Авторизуется по логину/email и паролю с поддержкой 2FA-кода из письма."""
        clean_login = str(login or "").strip()
        clean_pwd = str(password or "")
        if not clean_login or not clean_pwd:
            raise AuthRequiredError("Необходимо указать логин (email) и пароль")
        body: dict[str, Any] = {"login": clean_login, "password": clean_pwd}
        if code and str(code).strip():
            body["code"] = str(code).strip()

        data = self._api_post_json(
            "account/login-by-password",
            body,
            include_auth=False,
            guest_bearer=True,
        )
        if not isinstance(data, dict):
            raise AuthRequiredError("API Author.Today вернул неожиданный ответ при входе")

        token = _normalize_bearer_token(_extract_str(data, "token", "accessToken", "access_token"))
        if not token:
            return {
                "token": "",
                "requires_code": True,
                "two_factor_type": _extract_str(data, "twoFactorType"),
                "raw": data,
            }
        if save:
            self.save_token(token)
        return {
            "token": token,
            "requires_code": False,
            "expires": _extract_str(data, "expires", "expiresAt"),
            "user_id": _extract_str(data, "userId", "id"),
            "raw": data,
        }

    def check_session(self) -> tuple[bool, str]:
        """Проверяет валидность сохранённого Bearer-токена через API профиля Author.Today."""
        token = self._get_bearer_token()
        if not token:
            return False, "Не указан Bearer-токен Author.Today"
        for endpoint in ("account/current-user", "account/profile", "account/user-library?page=1&pageSize=1"):
            try:
                data = self._api_get_json(endpoint, include_auth=True)
            except AuthRequiredError as exc:
                return False, str(exc)
            except OnlineLibraryError:
                continue
            if isinstance(data, dict):
                name = _extract_str(data, "fio", "userName", "nickName", "login", "email", "id")
                if name:
                    return True, name
                if any(k in data for k in ("worksInLibrary", "libraryRecords", "items", "works")):
                    return True, "Author.Today"
            elif isinstance(data, list):
                return True, "Author.Today"
        return False, "Не удалось подтвердить авторизацию в Author.Today"

    def get_work_details(self, work_id: str, *, cancel_event=None) -> RemoteBook:
        """Загружает актуальную карточку книги по ID (включая allowDownloads и причину ограничения)."""
        raw_wid = str(work_id or "").strip()
        wid = urllib.parse.quote(raw_wid, safe="")
        if not wid:
            raise ValueError("work_id must not be empty")
        data = self._api_get_json(
            f"work/{wid}/details",
            params={"recommendationsCount": 0},
            include_auth=bool(self._get_bearer_token()),
            cancel_event=cancel_event,
        )
        if isinstance(data, Mapping) and "id" not in data and "workId" not in data:
            data = dict(data)
            data["id"] = raw_wid
        book = parse_author_today_work_item(
            data,
            source_id=self.source.source_id,
            api_base_url=self.api_base_url,
            web_base_url=self.web_base_url,
        )
        if book is None:
            raise OnlineLibraryError(f"Не удалось разобрать метаданные книги #{wid}")
        return book

    @staticmethod
    def _needs_download_status_lookup(book: RemoteBook) -> bool:
        if book.media_type != MEDIA_TYPE_TEXT:
            return False
        try:
            ex = json.loads(book.extra_json or "{}")
            return isinstance(ex, dict) and ex.get("download_allowed") is None
        except (ValueError, TypeError):
            return True

    def sync_catalog(
        self,
        progress_callback: Callable[[int, int, str], None] | None = None,
        cancel_event=None,
        *,
        resolve_download_status: bool = True,
    ) -> tuple[list[RemoteBook], SyncResult]:
        """Синхронизирует личную библиотеку пользователя на Author.Today."""
        if not self._get_bearer_token():
            raise AuthRequiredError("Для синхронизации Author.Today требуется авторизация")

        books: list[RemoteBook] = []
        seen_ids: set[str] = set()
        skipped_media = 0
        drm_only = 0
        psize = DEFAULT_AUTHOR_TODAY_PAGE_SIZE

        for page in range(1, DEFAULT_AUTHOR_TODAY_MAX_PAGES + 1):
            if cancel_event is not None and cancel_event.is_set():
                break
            data = self._api_get_json(
                "account/user-library",
                params={"page": page, "pageSize": psize},
                include_auth=True,
                cancel_event=cancel_event,
            )

            if isinstance(data, list):
                items = data
                total_hint = len(items)
            elif isinstance(data, dict):
                items = (
                    data.get("worksInLibrary")
                    or data.get("libraryRecords")
                    or data.get("works")
                    or data.get("items")
                    or data.get("books")
                    or []
                )
                total_hint = _extract_int(data, "totalCount", "total", "count", default=0)
            else:
                items = []
                total_hint = 0

            if not isinstance(items, list) or not items:
                break

            page_added = 0
            for raw_item in items:
                book = parse_author_today_work_item(
                    raw_item,
                    source_id=self.source.source_id,
                    api_base_url=self.api_base_url,
                    web_base_url=self.web_base_url,
                )
                if book is None or book.remote_id in seen_ids:
                    continue
                seen_ids.add(book.remote_id)
                page_added += 1
                if book.media_type != MEDIA_TYPE_TEXT:
                    skipped_media += 1
                if book.is_drm_only:
                    drm_only += 1
                books.append(book)

            if progress_callback is not None:
                progress_callback(len(books), total_hint, f"Author.Today: стр. {page}")

            if page_added == 0 or len(items) < psize:
                break
            if total_hint > 0 and len(books) >= total_hint:
                break

        if resolve_download_status and books and not (cancel_event is not None and cancel_event.is_set()):
            pending_indices = [idx for idx, bk in enumerate(books) if self._needs_download_status_lookup(bk)]
            total_to_check = len(pending_indices)
            if total_to_check > 0:
                if progress_callback is not None:
                    progress_callback(0, total_to_check, f"Author.Today: доступность 0/{total_to_check}")
                done = 0
                max_workers = max(1, min(DEFAULT_AUTHOR_TODAY_DETAILS_WORKERS, total_to_check))
                with ThreadPoolExecutor(max_workers=max_workers) as pool:
                    future_to_idx = {
                        pool.submit(self.get_work_details, books[idx].remote_id, cancel_event=cancel_event): idx
                        for idx in pending_indices
                    }
                    for fut in as_completed(future_to_idx):
                        if cancel_event is not None and cancel_event.is_set():
                            break
                        idx = future_to_idx[fut]
                        try:
                            details = fut.result()
                            books[idx] = _merge_work_details(books[idx], details)
                        except Exception as exc:
                            logger.warning(
                                "Не удалось получить статус скачивания Author.Today #%s: %s",
                                books[idx].remote_id,
                                exc,
                            )
                        done += 1
                        if progress_callback is not None:
                            progress_callback(done, total_to_check, f"Author.Today: доступность {done}/{total_to_check}")

        drm_only = sum(1 for b in books if b.is_drm_only)
        result = SyncResult(
            source_id=self.source.source_id,
            total_remote=len(books),
            skipped_media=skipped_media,
            drm_only=drm_only,
        )
        return books, result

    @staticmethod
    def _extract_drm_reason(book: RemoteBook) -> str:
        try:
            ex = json.loads(book.extra_json or "{}")
            msg = str(ex.get("download_error_message") or "").strip()
            if msg:
                return msg
        except (ValueError, TypeError):
            pass
        return "автор отключил или ограничил скачивание"

    def download_book(
        self,
        book: RemoteBook,
        dest_path: str,
        *,
        preferred_formats: Sequence[str] | None = None,
        progress_callback: Callable[[int, int], None] | None = None,
        cancel_event=None,
    ) -> tuple[str, str]:
        """Скачивает официальный файл книги (только при allowDownloads=True) и при необходимости чистит FB2."""
        if book.is_drm_only:
            raise DrmRestrictedError(
                f"Книга «{book.title}» недоступна для скачивания: {self._extract_drm_reason(book)}"
            )

        fmt = self.select_best_format(book, preferred_formats=preferred_formats)
        if not fmt or fmt not in book.download_urls:
            refreshed = self.get_work_details(book.remote_id, cancel_event=cancel_event)
            if refreshed.is_drm_only:
                raise DrmRestrictedError(
                    f"Книга «{book.title}» недоступна для скачивания: {self._extract_drm_reason(refreshed)}"
                )
            book = refreshed
            fmt = self.select_best_format(book, preferred_formats=preferred_formats)

        if not fmt or fmt not in book.download_urls:
            raise DrmRestrictedError(
                f"У книги «{book.title}» нет официальных ссылок для скачивания"
            )

        download_url = book.download_urls[fmt]
        if not self._is_trusted_url(download_url):
            raise OnlineLibraryError(f"Недоверенная ссылка скачивания Author.Today: {download_url!r}")

        self._wait_rate_limit(cancel_event)
        parent_dir = os.path.dirname(os.path.abspath(dest_path)) or "."
        os.makedirs(parent_dir, exist_ok=True)
        work_referer = f"{self.web_base_url}/work/{urllib.parse.quote(book.remote_id, safe='')}"
        req = urllib.request.Request(
            download_url,
            headers=self._build_headers(
                download_url,
                accept="*/*",
                include_auth=True,
                referer=work_referer,
            ),
            method="GET",
        )
        ctx = _build_ssl_context()
        downloaded = 0
        actual_fmt = fmt

        fd, tmp_path = tempfile.mkstemp(prefix=".at_dl_", suffix=".tmp", dir=parent_dir)
        os.close(fd)
        try:
            with safe_urlopen(
                req,
                timeout=self.download_timeout,
                context=ctx,
                require_https=True,
                allowed_hosts=self.allowed_hosts or None,
                allow_private_ips=False,
            ) as resp:
                ctype = str(resp.headers.get("Content-Type") or "").lower()
                cdisp = str(resp.headers.get("Content-Disposition") or "")
                if "text/html" in ctype:
                    raise AuthRequiredError(
                        "Author.Today вернул HTML вместо файла книги — авторизация истекла или скачивание недоступно"
                    )
                try:
                    total = max(0, int(resp.headers.get("Content-Length") or 0))
                except (TypeError, ValueError):
                    total = 0
                if total > MAX_AUTHOR_TODAY_DOWNLOAD_BYTES:
                    raise OnlineLibraryError("Файл книги превышает допустимый размер")

                with open(tmp_path, "wb") as out_fh:
                    while True:
                        if cancel_event is not None and cancel_event.is_set():
                            raise OnlineLibraryError("Скачивание отменено")
                        chunk = resp.read(_DOWNLOAD_CHUNK_SIZE)
                        if not chunk:
                            break
                        downloaded += len(chunk)
                        if downloaded > MAX_AUTHOR_TODAY_DOWNLOAD_BYTES:
                            raise OnlineLibraryError("Файл книги превышает допустимый размер")
                        out_fh.write(chunk)
                        if progress_callback is not None:
                            progress_callback(downloaded, total)

            if downloaded == 0:
                raise OnlineLibraryError("Сервер Author.Today вернул пустой файл")

            actual_fmt = _detect_format_from_headers(fmt, ctype, cdisp, tmp_path)
            if actual_fmt in ("fb2.zip", "epub", "zip"):
                try:
                    with zipfile.ZipFile(tmp_path, "r") as zf:
                        validate_zip_entries_count(zf)
                except (zipfile.BadZipFile, ZipSecurityError) as exc:
                    raise OnlineLibraryError(f"Скачанный архив повреждён или небезопасен: {exc}") from exc

            if self.source.auto_clean_fb2 and actual_fmt in ("fb2", "fb2.zip"):
                try:
                    report = clean_downloaded_fb2(
                        tmp_path,
                        fmt=actual_fmt,
                        mode="high",
                        lang=book.lang or "ru",
                    )
                    if report.cleaned:
                        logger.info(
                            "Author.Today Чистильщик: «%s» — удалено блоков=%d, сиротских бинарников=%d (%d → %d байт)",
                            book.title,
                            report.removed_count,
                            report.removed_orphan_binaries,
                            report.old_size,
                            report.new_size,
                        )
                except Exception as exc:
                    logger.warning("Не удалось выполнить автоочистку FB2 для «%s»: %s", book.title, exc)

            atomic_replace(tmp_path, dest_path)
            tmp_path = ""
            orig_name = extract_filename_from_content_disposition(cdisp) or extract_filename_from_url(download_url)
            if orig_name:
                self._record_download_filename(dest_path, orig_name)
        except urllib.error.HTTPError as exc:
            err_code = ""
            err_msg = ""
            try:
                err_body = exc.read(4096).decode("utf-8", errors="ignore")
                err_obj = json.loads(err_body)
                if isinstance(err_obj, dict):
                    err_code = _extract_str(err_obj, "code", "errorCode")
                    err_msg = _extract_str(err_obj, "message", "error")
            except Exception:
                pass
            low_code = err_code.lower()
            if low_code in _DRM_DOWNLOAD_ERROR_CODES or exc.code == 404:
                reason = err_msg or err_code or f"HTTP {exc.code}"
                raise DrmRestrictedError(
                    f"Книга «{book.title}» недоступна для скачивания: {reason}"
                ) from exc
            if low_code == "workdownloadtemporarilyunavailable":
                raise OnlineLibraryError(
                    err_msg or f"Файл книги «{book.title}» ещё формируется сервером Author.Today, повторите позже"
                ) from exc
            if exc.code == 401 or low_code == "authorizationrequired":
                raise AuthRequiredError(
                    err_msg or f"Требуется повторная авторизация Author.Today (HTTP {exc.code})"
                ) from exc
            if exc.code == 403:
                reason = err_msg or err_code or "доступ к скачиванию ограничен"
                raise DrmRestrictedError(
                    f"Книга «{book.title}» недоступна для скачивания: {reason}"
                ) from exc
            raise OnlineLibraryError(
                f"Ошибка HTTP {exc.code} при скачивании «{book.title}»"
            ) from exc
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass

        return dest_path, actual_fmt
