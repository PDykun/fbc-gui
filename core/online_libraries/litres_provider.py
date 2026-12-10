"""Провайдер сетевой библиотеки Литрес (купленные DRM-free текстовые книги, без зависимости от PyQt6)."""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Sequence
from typing import Any

from core.logger import get_logger
from core.metadata_lookup import (
    clean_annotation_text,
    map_external_genres_to_fb2,
    normalize_lang_code,
)
from core.online_libraries.base import (
    AuthRequiredError,
    DrmRestrictedError,
    OnlineLibraryError,
    OnlineLibraryProvider,
    register_provider,
)
from core.online_libraries.credentials import OnlineLibraryCredentials
from core.online_libraries.models import (
    DEFAULT_LITRES_URL,
    MEDIA_TYPE_AUDIO,
    MEDIA_TYPE_COMIC,
    MEDIA_TYPE_TEXT,
    PROVIDER_LITRES,
    LibrarySourceConfig,
    RemoteBook,
    SyncResult,
)
from core.updater import (
    _build_ssl_context,
    is_allowed_update_host,
    is_safe_http_url,
    safe_urlopen,
)
from core.version import __version__ as _APP_VERSION

logger = get_logger("online_libraries.litres")

DEFAULT_LITRES_API_URL = "https://api.litres.ru"
DEFAULT_LITRES_ALLOWED_HOSTS = ("litres.ru",)
LITRES_USER_AGENT = f"FBC-GUI/{_APP_VERSION} (LitRes Library Client)"

DEFAULT_LITRES_TIMEOUT_SEC = 15.0
DEFAULT_LITRES_DOWNLOAD_TIMEOUT_SEC = 60.0
MAX_LITRES_API_BYTES = 8 * 1024 * 1024
MAX_LITRES_DOWNLOAD_BYTES = 250 * 1024 * 1024
DEFAULT_LITRES_PAGE_SIZE = 50
DEFAULT_MAX_LITRES_PAGES = 100
_DOWNLOAD_CHUNK_SIZE = 65536
_MAX_COOKIES_COUNT = 32
_MAX_COOKIE_VALUE_LEN = 4096

_SID_COOKIE_NAMES = ("SID", "sid", "litres_sid", "session_id")
_COOKIE_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
_UNSAFE_HEADER_CHARS = frozenset("\r\n\x00")
_YEAR_RE = re.compile(r"\b((?:1[5-9]|20)\d{2})\b")
_CD_FILENAME_STAR_RE = re.compile(r"filename\*\s*=\s*(?:UTF-8''|utf-8'')([^;\r\n]+)")
_CD_FILENAME_RE = re.compile(r'filename\s*=\s*"?([^";\r\n]+)"?')

_LITRES_FORMAT_MAP = {
    "fb2.zip": "fb2.zip",
    "fb2_zip": "fb2.zip",
    "fb2": "fb2",
    "fb3": "fb3",
    "fb3.zip": "fb3",
    "epub": "epub",
    "epub.zip": "epub",
    "ios.epub": "epub",
    "epub3": "epub",
    "pdf": "pdf",
    "pdf.zip": "pdf",
    "a4.pdf": "pdf",
    "a6.pdf": "pdf",
    "mobi": "mobi",
    "mobi.zip": "mobi",
    "mobi.prc": "mobi",
    "prc": "mobi",
    "azw3": "azw3",
    "azw3.zip": "azw3",
    "rtf": "rtf",
    "rtf.zip": "rtf",
    "txt": "txt",
    "txt.zip": "txt",
    "html": "html",
    "html.zip": "html",
    "lrf": "lrf",
    "djvu": "djvu",
    "djvu.zip": "djvu",
    "cbz": "cbz",
    "cbr": "cbr",
    "mp3": "mp3",
    "m4b": "m4b",
    "ogg": "ogg",
}
_FORMAT_TOKEN_RE = re.compile(
    r"\b(fb2\.zip|fb2_zip|fb2|fb3|epub|pdf|mobi|azw3|rtf|txt|html|djvu|lrf|cbz|cbr|mp3|m4b|ogg)\b"
)
_FILE_CONTAINER_KEYS = ("files", "available_files", "items", "file_list", "formats", "groups", "data")
_FILE_LEAF_HINT_KEYS = frozenset(
    {
        "id",
        "file_id",
        "encoding_type",
        "file_type",
        "extension",
        "ext",
        "download_url",
        "download_link",
        "url",
        "link",
        "href",
        "file_url",
        "mime_type",
        "mime",
        "filename",
    }
)
_DIAG_SAFE_FILE_KEYS = (
    "encoding_type",
    "file_type",
    "extension",
    "ext",
    "type",
    "format",
    "mime_type",
    "mime",
    "is_drm",
    "drm",
    "has_drm",
    "only_online",
    "is_available_for_download",
    "can_download",
)

_MIME_TO_FORMAT = {
    "application/fb2+zip": "fb2.zip",
    "application/x-fb2+zip": "fb2.zip",
    "application/fb2+xml": "fb2",
    "text/fb2+xml": "fb2",
    "application/epub+zip": "epub",
    "application/pdf": "pdf",
    "application/x-mobipocket-ebook": "mobi",
    "application/rtf": "rtf",
    "text/rtf": "rtf",
    "text/plain": "txt",
    "application/vnd.comicbook+zip": "cbz",
    "application/vnd.comicbook-rar": "cbr",
    "audio/mpeg": "mp3",
    "audio/mp4": "m4b",
    "audio/x-m4b": "m4b",
}

_AUDIO_FORMATS = frozenset({"mp3", "m4b", "m4a", "ogg", "opus", "flac", "aac", "audiobook"})
_COMIC_FORMATS = frozenset({"cbz", "cbr", "cb7", "cbt", "divina"})
_DRM_TYPE_MARKERS = ("drm", "adept", "lcp", "online_only", "read_online", "stream_only")
_SAFE_CAPTURED_API_HEADERS = frozenset({"app-id", "client-host", "wishlist-id", "accept-language"})
_LITRES_CATALOG_CANDIDATE_PATHS = (
    "/foundation/api/users/me/arts",
    "/foundation/api/users/me/arts?is_purchased=true",
    "/foundation/api/my-books",
    "/foundation/api/arts/my",
    "/foundation/api/users/me/my-books",
)
_LITRES_CATALOG_PREFERRED_PATHS = frozenset(
    {
        "/foundation/api/users/me/arts",
        "/foundation/api/my-books",
        "/foundation/api/arts/my",
        "/foundation/api/users/me/my-books",
    }
)
_LITRES_CATALOG_EXCLUDED_SEGMENTS = (
    "/in-progress",
    "/in_progress",
    "/reading",
    "/postponed",
    "/deferred",
    "/finished",
    "/archived",
    "/bookmarks",
    "/quotes",
    "/progress",
    "/history",
    "/recent",
    "/settings",
    "/folders",
    "/collections",
    "/subscriptions",
    "/merge-eligible",
    "/reviews",
    "/search",
    "/cart",
    "/notifications",
    "/recommendations",
    "/banners",
    "/auth/",
    "/wishlist",
    "/facets",
    "/filters",
    "/counters",
    "/counts",
    "/status",
)


class _LitresNotFoundError(OnlineLibraryError):
    """Внутреннее исключение HTTP 404 для перебора резервных эндпоинтов каталога Литрес."""


def is_litres_cookie_domain(domain: str) -> bool:
    """Проверяет, относится ли домен cookie строго к litres.ru или его поддоменам."""
    clean = str(domain or "").strip().lstrip(".").lower()
    return clean == "litres.ru" or clean.endswith(".litres.ru")


def _sanitize_captured_headers(headers: dict[str, Any] | None) -> dict[str, str]:
    if not isinstance(headers, dict):
        return {}
    out: dict[str, str] = {}
    for k, v in headers.items():
        clean_k = _clean_header_token(str(k or ""))
        clean_v = _clean_header_token(str(v or ""))
        if not clean_k or not clean_v:
            continue
        if clean_k.lower() in _SAFE_CAPTURED_API_HEADERS and len(clean_v) <= 256:
            out[clean_k] = clean_v
    return out


def _strip_pagination_params(url: str) -> str:
    parsed = urllib.parse.urlsplit(url)
    q_pairs = [
        (k, v)
        for k, v in urllib.parse.parse_qsl(parsed.query, keep_blank_values=False)
        if k.lower() not in ("offset", "limit", "page", "o", "cursor")
    ]
    new_query = urllib.parse.urlencode(q_pairs)
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path, new_query, ""))


def _append_pagination_params(base_url: str, limit: int, offset: int) -> str:
    parsed = urllib.parse.urlsplit(base_url)
    q_pairs = [
        (k, v)
        for k, v in urllib.parse.parse_qsl(parsed.query, keep_blank_values=False)
        if k.lower() not in ("limit", "offset")
    ]
    q_pairs.append(("limit", str(limit)))
    q_pairs.append(("offset", str(offset)))
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urllib.parse.urlencode(q_pairs), ""))


def _is_valid_litres_catalog_path(path: str) -> bool:
    """Проверяет, что путь API Литрес относится к полному каталогу книг, а не к подполке/служебному разделу."""
    path_low = (path or "").strip().lower().rstrip("/")
    if "/foundation/api/" not in path_low:
        return False
    if path_low in ("/foundation/api/users/me", "/foundation/api/users"):
        return False
    if any(seg in path_low for seg in _LITRES_CATALOG_EXCLUDED_SEGMENTS):
        return False
    return any(
        tok in path_low
        for tok in ("my-books", "my_books", "my-arts", "my_arts", "arts", "library", "shelf", "purchased")
    )


def extract_discovered_litres_api(
    captured_requests: Sequence[dict[str, Any]] | None,
) -> tuple[str, dict[str, str]]:
    """Извлекает из перехваченных WebView-запросов к api.litres.ru URL каталога и безопасные заголовки."""
    headers_out: dict[str, str] = {}
    catalog_url = ""
    catalog_priority = 0
    for item in captured_requests or ():
        if not isinstance(item, dict):
            continue
        raw_url = str(item.get("url") or "").strip()
        if not raw_url:
            continue
        parsed = urllib.parse.urlsplit(raw_url)
        host = (parsed.hostname or "").lower()
        if parsed.scheme != "https" or not is_litres_cookie_domain(host):
            continue
        headers_out.update(_sanitize_captured_headers(item.get("headers")))
        method = str(item.get("method") or "GET").strip().upper()
        if method != "GET":
            continue
        path_norm = (parsed.path or "").strip().lower().rstrip("/")
        if not _is_valid_litres_catalog_path(path_norm):
            continue
        priority = 2 if path_norm in _LITRES_CATALOG_PREFERRED_PATHS else 1
        if priority > catalog_priority:
            catalog_url = _strip_pagination_params(raw_url)
            catalog_priority = priority
    return catalog_url, headers_out


def _clean_header_token(val: str) -> str:
    raw = str(val or "")
    if any(ch in raw for ch in _UNSAFE_HEADER_CHARS):
        return ""
    return raw.strip()


def parse_cookie_header(raw: str) -> dict[str, str]:
    """Разбирает строку Cookie-заголовка или одиночный токен SID в словарь безопасных cookie."""
    text = str(raw or "").strip()
    if not text:
        return {}
    if text.lower().startswith("cookie:"):
        text = text.split(":", 1)[1].strip()
    # Пользователь мог вставить просто значение SID без 'SID='
    if "=" not in text and ";" not in text and " " not in text:
        clean_sid = _clean_header_token(text)
        return {"SID": clean_sid} if clean_sid and len(clean_sid) <= _MAX_COOKIE_VALUE_LEN else {}

    cookies: dict[str, str] = {}
    for part in text.split(";"):
        chunk = part.strip()
        if not chunk or "=" not in chunk:
            continue
        name, value = chunk.split("=", 1)
        name = _clean_header_token(name)
        value = _clean_header_token(value)
        if not name or not value:
            continue
        if not _COOKIE_NAME_RE.match(name) or len(value) > _MAX_COOKIE_VALUE_LEN:
            continue
        cookies[name] = value
        if len(cookies) >= _MAX_COOKIES_COUNT:
            break
    return cookies


def extract_litres_sid(cookies: dict[str, str] | None) -> str:
    """Извлекает идентификатор сессии SID из словаря cookie (без учёта регистра)."""
    if not isinstance(cookies, dict):
        return ""
    for name in _SID_COOKIE_NAMES:
        val = _clean_header_token(cookies.get(name, ""))
        if val:
            return val
    lower_map = {str(k).strip().lower(): _clean_header_token(v) for k, v in cookies.items()}
    for name in ("sid", "litres_sid", "session_id"):
        if lower_map.get(name):
            return lower_map[name]
    return ""


def _filter_litres_cookies(cookies: dict[str, str] | None) -> dict[str, str]:
    if not isinstance(cookies, dict):
        return {}
    cleaned: dict[str, str] = {}
    for k, v in cookies.items():
        name = _clean_header_token(str(k or ""))
        val = _clean_header_token(str(v or ""))
        if not name or not val:
            continue
        if not _COOKIE_NAME_RE.match(name) or len(val) > _MAX_COOKIE_VALUE_LEN:
            continue
        cleaned[name] = val
        if len(cleaned) >= _MAX_COOKIES_COUNT:
            break
    return cleaned


def _extract_scalar_str(val: Any) -> str:
    if val is None or isinstance(val, bool):
        return ""
    if isinstance(val, (str, int)):
        return str(val).strip()
    if isinstance(val, dict):
        for key in ("code", "extension", "ext", "name", "type", "slug", "title", "value"):
            sub = val.get(key)
            if isinstance(sub, (str, int)) and str(sub).strip():
                return str(sub).strip()
    return ""


def _normalize_litres_format(raw_type: str, mime: str = "", filename: str = "") -> str:
    token = str(raw_type or "").strip().lower().lstrip(".")
    if token in _LITRES_FORMAT_MAP:
        return _LITRES_FORMAT_MAP[token]
    for key, norm in _LITRES_FORMAT_MAP.items():
        if token.endswith(f".{key}") or token == key:
            return norm
    if token:
        if "fb2" in token and ("zip" in token or "архив" in token):
            return "fb2.zip"
        m_tok = _FORMAT_TOKEN_RE.search(token)
        if m_tok:
            matched = m_tok.group(1)
            return _LITRES_FORMAT_MAP.get(matched, matched)

    clean_mime = str(mime or "").split(";", 1)[0].strip().lower()
    if clean_mime in _MIME_TO_FORMAT:
        return _MIME_TO_FORMAT[clean_mime]

    low_name = str(filename or "").strip().lower()
    if low_name.endswith(".fb2.zip"):
        return "fb2.zip"
    for ext in (
        "fb2",
        "fb3",
        "epub",
        "pdf",
        "mobi",
        "azw3",
        "rtf",
        "txt",
        "html",
        "lrf",
        "djvu",
        "cbz",
        "cbr",
        "mp3",
        "m4b",
        "ogg",
    ):
        if low_name.endswith(f".{ext}"):
            return ext
    return ""


def _is_file_drm(file_obj: dict[str, Any]) -> bool:
    if not isinstance(file_obj, dict):
        return False
    for flag in ("is_drm", "drm", "has_drm", "is_protected", "only_online", "download_forbidden"):
        if file_obj.get(flag) is True:
            return True
    for avail_flag in ("is_available_for_download", "can_download"):
        if file_obj.get(avail_flag) is False:
            return True
    combined = " ".join(
        str(file_obj.get(k) or "").lower()
        for k in ("encoding_type", "type", "mime_type", "description", "drm_type")
    )
    return any(marker in combined for marker in _DRM_TYPE_MARKERS)


def _detect_litres_media_type(art: dict[str, Any], formats: Sequence[str]) -> str:
    raw_type = art.get("art_type")
    if raw_type is None:
        raw_type = art.get("type")
    if isinstance(raw_type, int):
        if raw_type == 1:
            return MEDIA_TYPE_AUDIO
        if raw_type in (4, 11):
            return MEDIA_TYPE_COMIC
        if raw_type == 0:
            return MEDIA_TYPE_TEXT
    else:
        low = str(raw_type or "").strip().lower()
        if any(k in low for k in ("audio", "audiobook", "podcast")):
            return MEDIA_TYPE_AUDIO
        if any(k in low for k in ("comic", "manga", "webtoon")):
            return MEDIA_TYPE_COMIC
        if any(k in low for k in ("text", "ebook", "book")):
            return MEDIA_TYPE_TEXT

    norm_fmts = {str(f or "").strip().lower().lstrip(".") for f in (formats or ()) if f}
    if norm_fmts and norm_fmts.issubset(_AUDIO_FORMATS):
        return MEDIA_TYPE_AUDIO
    if norm_fmts and norm_fmts.issubset(_COMIC_FORMATS):
        return MEDIA_TYPE_COMIC
    return MEDIA_TYPE_TEXT


def _extract_filename_from_disposition(content_disposition: str) -> str:
    raw = str(content_disposition or "").strip()
    if not raw:
        return ""
    m_star = _CD_FILENAME_STAR_RE.search(raw)
    if m_star:
        return urllib.parse.unquote(m_star.group(1).strip().strip('"'))
    m_plain = _CD_FILENAME_RE.search(raw)
    if m_plain:
        return m_plain.group(1).strip().strip('"')
    return ""


def _detect_download_format_from_headers(
    requested_fmt: str,
    content_type: str,
    content_disposition: str,
) -> str:
    fname = _extract_filename_from_disposition(content_disposition)
    if fname:
        from_name = _normalize_litres_format("", filename=fname)
        if from_name:
            return from_name
    clean_mime = str(content_type or "").split(";", 1)[0].strip().lower()
    if clean_mime in _MIME_TO_FORMAT:
        return _MIME_TO_FORMAT[clean_mime]
    if clean_mime == "application/zip" and requested_fmt == "fb2":
        return "fb2.zip"
    return requested_fmt


@register_provider
class LitresLibraryProvider(OnlineLibraryProvider):
    """Провайдер Литрес для синхронизации и скачивания купленных DRM-free текстовых книг."""

    provider_type = PROVIDER_LITRES
    supports_lazy_formats: bool = True

    def __init__(
        self,
        source: LibrarySourceConfig,
        credentials: OnlineLibraryCredentials | None = None,
        *,
        api_base_url: str = DEFAULT_LITRES_API_URL,
        web_base_url: str | None = None,
        allowed_hosts: Sequence[str] = DEFAULT_LITRES_ALLOWED_HOSTS,
        timeout: float = DEFAULT_LITRES_TIMEOUT_SEC,
        download_timeout: float = DEFAULT_LITRES_DOWNLOAD_TIMEOUT_SEC,
        page_size: int = DEFAULT_LITRES_PAGE_SIZE,
        max_pages: int = DEFAULT_MAX_LITRES_PAGES,
        max_download_bytes: int = MAX_LITRES_DOWNLOAD_BYTES,
    ) -> None:
        super().__init__(source=source, credentials=credentials)
        self.api_base_url = str(api_base_url or DEFAULT_LITRES_API_URL).strip().rstrip("/")
        self.web_base_url = str(web_base_url or source.url or DEFAULT_LITRES_URL).strip().rstrip("/")
        self.allowed_hosts = tuple(str(h).strip().lower() for h in (allowed_hosts or ()) if str(h).strip())
        self.timeout = max(2.0, float(timeout))
        self.download_timeout = max(5.0, float(download_timeout))
        self.page_size = max(1, min(200, int(page_size or DEFAULT_LITRES_PAGE_SIZE)))
        self.max_pages = max(1, int(max_pages or DEFAULT_MAX_LITRES_PAGES))
        self.max_download_bytes = max(1024, int(max_download_bytes or MAX_LITRES_DOWNLOAD_BYTES))

    def _is_trusted_url(self, url: str) -> bool:
        if not is_safe_http_url(url, allow_relative=False, require_https=True):
            return False
        if self.allowed_hosts and not is_allowed_update_host(url, self.allowed_hosts):
            return False
        return True

    def _resolve_trusted_url(self, raw_url: str, base_url: str) -> str:
        raw = str(raw_url or "").strip()
        if not raw:
            return ""
        resolved = urllib.parse.urljoin(base_url.rstrip("/") + "/", raw)
        return resolved if self._is_trusted_url(resolved) else ""

    def _resolve_next_page_url(self, next_page: str, active_base: str) -> str:
        """Резолвит pagination.next_page, восстанавливая префикс /foundation при необходимости."""
        resolved = self._resolve_trusted_url(next_page, self.api_base_url)
        if not resolved:
            return ""
        active_path = urllib.parse.urlsplit(active_base).path or ""
        if "/foundation/api/" in active_path:
            parsed = urllib.parse.urlsplit(resolved)
            if (parsed.path or "").startswith("/api/"):
                fixed = urllib.parse.urlunsplit(
                    (
                        parsed.scheme,
                        parsed.netloc,
                        "/foundation" + parsed.path,
                        parsed.query,
                        parsed.fragment,
                    )
                )
                if self._is_trusted_url(fixed):
                    return fixed
        return resolved

    def _load_session_state(self) -> tuple[str, dict[str, str], str]:
        data = self.credentials.load_session_json(self.source.source_id)
        cookies = _filter_litres_cookies(data.get("cookies") if isinstance(data, dict) else {})
        sid = _clean_header_token(data.get("sid", "") if isinstance(data, dict) else "")
        if not sid:
            sid = extract_litres_sid(cookies)
        if sid and not extract_litres_sid(cookies):
            cookies["SID"] = sid
        user_name = str(data.get("user_name") or "").strip() if isinstance(data, dict) else ""
        return sid, cookies, user_name

    def _is_valid_catalog_endpoint(self, url: str) -> bool:
        if not url or not self._is_trusted_url(url):
            return False
        return _is_valid_litres_catalog_path(urllib.parse.urlsplit(url).path)

    def _load_session_extras(self) -> tuple[dict[str, str], str]:
        data = self.credentials.load_session_json(self.source.source_id)
        if not isinstance(data, dict):
            return {}, ""
        extra_hdrs = _sanitize_captured_headers(data.get("extra_headers"))
        cat_url = str(data.get("catalog_endpoint") or "").strip()
        if cat_url and not self._is_valid_catalog_endpoint(cat_url):
            cat_url = ""
        return extra_hdrs, cat_url

    def has_saved_session(self) -> bool:
        """Возвращает True, если в системном хранилище сохранена сессия Литрес (SID / cookies)."""
        sid, cookies, _user = self._load_session_state()
        return bool(sid or cookies)

    def save_web_session(
        self,
        cookies: dict[str, str] | None = None,
        *,
        sid: str = "",
        user_name: str = "",
        extra_headers: dict[str, str] | None = None,
        catalog_endpoint: str = "",
    ) -> bool:
        """Сохраняет сессию Литрес (SID, auth-cookie и метаданные API) в системное хранилище keyring."""
        filtered = _filter_litres_cookies(cookies)
        clean_sid = _clean_header_token(sid) or extract_litres_sid(filtered)
        if not clean_sid and not filtered:
            raise AuthRequiredError("Сессия Литрес не содержит идентификатора SID или cookie")
        if clean_sid:
            # Отбрасываем аналитические/рекламные cookie из DevTools, чтобы не раздувать Keychain/WinCred
            compact: dict[str, str] = {"SID": clean_sid}
            for k, v in filtered.items():
                low = k.lower()
                if low in ("sid", "litres_sid", "session_id") or low.startswith("__ddg"):
                    compact[k] = v
                if len(compact) >= 8:
                    break
            filtered = compact

        prev_hdrs, prev_cat = self._load_session_extras()
        merged_hdrs = dict(prev_hdrs)
        if extra_headers:
            merged_hdrs.update(_sanitize_captured_headers(extra_headers))
        clean_cat = str(catalog_endpoint or "").strip()
        if clean_cat and not self._is_valid_catalog_endpoint(clean_cat):
            clean_cat = ""
        final_cat = clean_cat or prev_cat

        payload: dict[str, Any] = {
            "sid": clean_sid,
            "cookies": filtered,
            "user_name": str(user_name or "").strip(),
            "updated_at": time.time(),
        }
        if merged_hdrs:
            payload["extra_headers"] = merged_hdrs
        if final_cat:
            payload["catalog_endpoint"] = final_cat
        return self.credentials.save_session_json(self.source.source_id, payload)

    def import_cookie_header(self, raw_cookie_or_sid: str, *, user_name: str = "") -> bool:
        """Разбирает строку Cookie или SID из браузера и сохраняет в keyring."""
        cookies = parse_cookie_header(raw_cookie_or_sid)
        sid = extract_litres_sid(cookies)
        if not sid and not cookies:
            raise AuthRequiredError("Не удалось извлечь SID или cookie из переданной строки")
        return self.save_web_session(cookies, sid=sid, user_name=user_name)

    def logout(self) -> None:
        """Удаляет сохранённую сессию и учётные данные источника Литрес из keyring."""
        self.credentials.clear_source_credentials(self.source.source_id)

    def _build_headers(
        self,
        url: str,
        *,
        accept: str = "application/json",
        content_type: str = "",
        include_auth: bool = True,
        extra_headers: dict[str, str] | None = None,
    ) -> dict[str, str]:
        hdrs = {
            "User-Agent": LITRES_USER_AGENT,
            "Accept": accept,
            "Origin": "https://www.litres.ru",
            "Referer": "https://www.litres.ru/",
        }
        if content_type:
            hdrs["Content-Type"] = content_type
        if extra_headers:
            for k, v in extra_headers.items():
                clean_k = _clean_header_token(k)
                clean_v = _clean_header_token(v)
                if clean_k and clean_v:
                    hdrs[clean_k] = clean_v
        if include_auth and self._is_trusted_url(url):
            saved_hdrs, _cat = self._load_session_extras()
            for k, v in saved_hdrs.items():
                hdrs.setdefault(k, v)
            sid, cookies, _user = self._load_session_state()
            if sid:
                hdrs["session-id"] = sid
            if cookies:
                hdrs["Cookie"] = "; ".join(f"{k}={v}" for k, v in cookies.items())
        return hdrs

    @staticmethod
    def _extract_litres_error_detail(raw_body: str) -> str:
        """Извлекает читаемое сообщение об ошибке из JSON-ответа API Литрес."""
        if not raw_body:
            return ""
        try:
            parsed = json.loads(raw_body)
        except Exception:
            return ""
        if not isinstance(parsed, dict):
            return ""
        err = parsed.get("error")
        if isinstance(err, dict):
            for key in ("error_message", "title", "message", "detail"):
                val = str(err.get(key) or "").strip()
                if val:
                    return val[:200]
        elif isinstance(err, str) and err.strip():
            return err.strip()[:200]
        for key in ("message", "detail", "title"):
            val = str(parsed.get(key) or "").strip()
            if val:
                return val[:200]
        return ""

    def _api_request_json(
        self,
        url: str,
        *,
        method: str = "GET",
        body_dict: dict[str, Any] | None = None,
        include_auth: bool = True,
        extra_headers: dict[str, str] | None = None,
    ) -> tuple[dict[str, Any], Any]:
        if not self._is_trusted_url(url):
            raise OnlineLibraryError(f"Недоверенный URL Литрес: {url!r}")
        data_bytes = None
        ctype = ""
        if body_dict is not None:
            data_bytes = json.dumps(body_dict, ensure_ascii=False).encode("utf-8")
            ctype = "application/json"

        req = urllib.request.Request(
            url,
            data=data_bytes,
            headers=self._build_headers(
                url,
                content_type=ctype,
                include_auth=include_auth,
                extra_headers=extra_headers,
            ),
            method=method,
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
                resp_headers = resp.headers
                raw = resp.read(MAX_LITRES_API_BYTES + 1)
        except urllib.error.HTTPError as exc:
            err_raw = ""
            try:
                err_raw = exc.read(8192).decode("utf-8", errors="ignore")
            except Exception:
                err_raw = ""
            err_detail = self._extract_litres_error_detail(err_raw)
            if exc.code in (401, 403):
                detail_suffix = f" ({err_detail})" if err_detail else ""
                raise AuthRequiredError(
                    f"Литрес требует повторной авторизации (HTTP {exc.code}){detail_suffix}"
                ) from exc
            if exc.code == 429:
                raise OnlineLibraryError("Литрес временно ограничил частоту запросов (HTTP 429)") from exc
            if exc.code == 404:
                path_hint = urllib.parse.urlsplit(url).path or url
                logger.warning("LitRes API HTTP 404: %s", url)
                raise _LitresNotFoundError(
                    f"Ошибка HTTP 404 при обращении к API Литрес ({path_hint})"
                ) from exc
            raise OnlineLibraryError(f"Ошибка HTTP {exc.code} при обращении к API Литрес") from exc
        except (ValueError, urllib.error.URLError, OSError) as exc:
            raise OnlineLibraryError(f"Ошибка подключения к Литрес: {exc}") from exc

        if len(raw) > MAX_LITRES_API_BYTES:
            raise OnlineLibraryError("Ответ API Литрес превышает допустимый размер")
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except Exception as exc:
            raise OnlineLibraryError(f"Некорректный JSON-ответ API Литрес: {exc}") from exc
        if not isinstance(parsed, dict):
            raise OnlineLibraryError("API Литрес вернул неожиданный формат ответа")
        return parsed, resp_headers

    def check_session(self) -> tuple[bool, str]:
        """Проверяет валидность сохранённой сессии Литрес через /foundation/api/users/me."""
        if not self.has_saved_session():
            return False, "Требуется вход в учётную запись Литрес"

        url = f"{self.api_base_url}/foundation/api/users/me"
        try:
            data, _hdrs = self._api_request_json(url, method="GET", include_auth=True)
        except AuthRequiredError as exc:
            return False, str(exc)
        except OnlineLibraryError as exc:
            return False, str(exc)

        payload = data.get("payload") if isinstance(data.get("payload"), dict) else data
        user_obj = payload.get("data") if isinstance(payload.get("data"), dict) else payload
        if not isinstance(user_obj, dict):
            return False, "Не удалось подтвердить профиль пользователя Литрес"

        if user_obj.get("is_guest") is True or user_obj.get("authenticated") is False:
            return False, "Сессия Литрес истекла (гостевой режим)"

        display = str(
            user_obj.get("full_name")
            or user_obj.get("display_name")
            or user_obj.get("login")
            or user_obj.get("email")
            or user_obj.get("id")
            or ""
        ).strip()
        if not display:
            return False, "Сессия Литрес не подтверждена"

        sid, cookies, prev_name = self._load_session_state()
        if display != prev_name and (sid or cookies):
            try:
                self.save_web_session(cookies, sid=sid, user_name=display)
            except Exception as exc:
                logger.debug("Failed to update cached LitRes user_name: %s", exc)
        return True, display

    def _parse_art_files(
        self,
        art_id: str,
        raw_files: Any,
        art: dict[str, Any],
    ) -> tuple[list[str], dict[str, str], int, bool, dict[str, str]]:
        """Разбирает список файлов книги Литрес; DRM-файлы помечает и не включает в скачивание."""
        available_formats: list[str] = []
        download_urls: dict[str, str] = {}
        file_ids: dict[str, str] = {}
        size_bytes = 0
        has_drm_file = False

        art_drm_flag = bool(
            art.get("is_drm") is True
            or art.get("only_online") is True
            or art.get("is_available_for_download") is False
            or art.get("can_download") is False
        )

        has_explicit_empty_files = isinstance(raw_files, list) and not raw_files
        files_list = raw_files if isinstance(raw_files, list) else []
        for fobj in files_list:
            if not isinstance(fobj, dict):
                continue
            if _is_file_drm(fobj):
                has_drm_file = True
                continue
            mime = _extract_scalar_str(fobj.get("mime_type") or fobj.get("mime"))
            fname = _extract_scalar_str(fobj.get("filename") or fobj.get("file_name") or fobj.get("name"))
            fmt = ""
            for fmt_key in (
                "encoding_type",
                "file_type",
                "extension",
                "ext",
                "type",
                "format",
                "title",
                "label",
                "_format_hint",
            ):
                cand = _extract_scalar_str(fobj.get(fmt_key))
                if not cand:
                    continue
                fmt = _normalize_litres_format(cand)
                if fmt:
                    break
            if not fmt:
                fmt = _normalize_litres_format("", mime=mime, filename=fname)
            if not fmt:
                continue

            fid = _extract_scalar_str(fobj.get("id") or fobj.get("file_id"))
            direct_url = ""
            for url_key in ("download_url", "download_link", "url", "link", "href", "file_url"):
                cand_u = _extract_scalar_str(fobj.get(url_key))
                if cand_u:
                    direct_url = cand_u
                    break
            dl_url = ""
            if direct_url:
                if direct_url.startswith(("/foundation/", "/api/")):
                    base_for_rel = self.api_base_url
                else:
                    base_for_rel = self.web_base_url
                dl_url = self._resolve_trusted_url(direct_url, base_for_rel)
            elif fid and art_id:
                dl_url = f"{self.api_base_url}/foundation/api/arts/{art_id}/files/{fid}/download"

            if not dl_url:
                continue
            if fmt not in download_urls:
                download_urls[fmt] = dl_url
                available_formats.append(fmt)
                if fid:
                    file_ids[fmt] = fid
                raw_size = fobj.get("size") or fobj.get("file_size") or 0
                try:
                    sz = int(raw_size or 0)
                except (TypeError, ValueError):
                    sz = 0
                if sz > 0 and not size_bytes:
                    size_bytes = sz

        is_drm_only = bool(
            (art_drm_flag or has_drm_file or has_explicit_empty_files) and not download_urls
        )
        return available_formats, download_urls, size_bytes, is_drm_only, file_ids

    def _parse_art_item(self, art: dict[str, Any]) -> RemoteBook | None:
        if not isinstance(art, dict):
            return None
        art_id = str(art.get("id") or art.get("art_id") or "").strip()
        title = str(art.get("title") or art.get("name") or "").strip()
        if not art_id or not title:
            return None

        authors: list[str] = []
        persons = art.get("persons")
        if isinstance(persons, list):
            for p in persons:
                if not isinstance(p, dict):
                    continue
                role = str(p.get("role") or "author").strip().lower()
                if role not in ("author", "authors", "writer", ""):
                    continue
                name = str(p.get("full_name") or p.get("name") or "").strip()
                if name and name not in authors:
                    authors.append(name)
            if not authors:
                for p in persons:
                    if isinstance(p, dict):
                        name = str(p.get("full_name") or p.get("name") or "").strip()
                        if name and name not in authors:
                            authors.append(name)
        elif isinstance(art.get("authors"), list):
            for a in art["authors"]:
                name = str(a.get("full_name") or a.get("name") if isinstance(a, dict) else a or "").strip()
                if name and name not in authors:
                    authors.append(name)

        series = ""
        series_index = ""
        raw_series = art.get("series")
        if isinstance(raw_series, list) and raw_series:
            first_ser = raw_series[0]
            if isinstance(first_ser, dict):
                series = str(first_ser.get("name") or first_ser.get("title") or "").strip()
                pos = first_ser.get("art_order")
                if pos is None:
                    pos = first_ser.get("number")
                if pos is None:
                    pos = first_ser.get("position")
                if pos is not None and str(pos).strip():
                    series_index = str(pos).strip()
            elif isinstance(first_ser, str):
                series = first_ser.strip()
        elif isinstance(raw_series, dict):
            series = str(raw_series.get("name") or raw_series.get("title") or "").strip()
            pos = raw_series.get("art_order") or raw_series.get("number") or raw_series.get("position")
            if pos is not None:
                series_index = str(pos).strip()

        raw_genres: list[str] = []
        for g in (art.get("genres") or ()):
            if isinstance(g, dict):
                label = str(g.get("name") or g.get("title") or g.get("slug") or "").strip()
                if label:
                    raw_genres.append(label)
            elif isinstance(g, str) and g.strip():
                raw_genres.append(g.strip())

        lang = normalize_lang_code(str(art.get("language_code") or art.get("lang") or ""))
        annotation = clean_annotation_text(str(art.get("annotation") or art.get("description") or ""))

        raw_cover = str(art.get("cover_url") or art.get("cover") or "").strip()
        cover_url = self._resolve_trusted_url(raw_cover, self.web_base_url) if raw_cover else ""

        year = ""
        for date_key in ("year", "date_written", "release_date", "published_at"):
            m_yr = _YEAR_RE.search(str(art.get(date_key) or ""))
            if m_yr:
                year = m_yr.group(1)
                break
        purchased_at = str(art.get("purchased_at") or art.get("date_purchased") or "").strip()

        available_formats, download_urls, size_bytes, is_drm_only, file_ids = self._parse_art_files(
            art_id,
            art.get("files") if art.get("files") is not None else art.get("available_files"),
            art,
        )
        media_type = _detect_litres_media_type(art, available_formats)

        extra = {
            "art_id": art_id,
            "art_type": art.get("art_type"),
            "file_ids": file_ids,
        }
        return RemoteBook(
            source_id=self.source.source_id,
            remote_id=art_id,
            title=title,
            authors=tuple(authors),
            series=series,
            series_index=series_index,
            genres=tuple(map_external_genres_to_fb2(raw_genres)),
            lang=lang,
            annotation=annotation,
            cover_url=cover_url,
            media_type=media_type,
            available_formats=tuple(available_formats),
            download_urls=download_urls,
            is_drm_only=is_drm_only,
            size_bytes=size_bytes,
            purchased_at=purchased_at,
            year=year,
            extra_json=json.dumps(extra, ensure_ascii=False),
        )

    def _extract_arts_page(self, data: dict[str, Any]) -> tuple[list[dict[str, Any]], str, int | None, int]:
        """Извлекает список книг, next_url, next_offset и total из ответа /users/me/arts."""
        payload = data.get("payload") if isinstance(data.get("payload"), dict) else data
        raw_items = payload.get("data")
        if not isinstance(raw_items, list):
            raw_items = payload.get("arts") or payload.get("items") or []
        items = [x for x in raw_items if isinstance(x, dict)]

        pagination = payload.get("pagination")
        if not isinstance(pagination, dict):
            extra = payload.get("extra") if isinstance(payload.get("extra"), dict) else {}
            pagination = extra.get("pagination") if isinstance(extra.get("pagination"), dict) else {}

        next_page = str(pagination.get("next_page") or payload.get("next_page") or "").strip()
        next_offset_raw = pagination.get("next_offset")
        next_offset: int | None = None
        if isinstance(next_offset_raw, int) and next_offset_raw >= 0:
            next_offset = next_offset_raw
        elif isinstance(next_offset_raw, str) and next_offset_raw.isdigit():
            next_offset = int(next_offset_raw)

        total_raw = pagination.get("total_count") or pagination.get("total") or payload.get("total") or 0
        try:
            total = max(0, int(total_raw or 0))
        except (TypeError, ValueError):
            total = 0

        return items, next_page, next_offset, total

    def sync_catalog(
        self,
        progress_callback: Callable[[int, int, str], None] | None = None,
        cancel_event=None,
    ) -> tuple[list[RemoteBook], SyncResult]:
        """Загружает каталог купленных книг пользователя Литрес с пагинацией и защитой от циклов."""
        if not self.has_saved_session():
            raise AuthRequiredError("Требуется авторизация в Литрес")

        included_types = set(self.source.include_media_types or (MEDIA_TYPE_TEXT,))
        books: list[RemoteBook] = []
        seen_ids: set[str] = set()
        visited_urls: set[str] = set()
        skipped_media = 0
        drm_only = 0

        _saved_hdrs, discovered_cat = self._load_session_extras()
        candidate_bases: list[str] = []
        if discovered_cat:
            candidate_bases.append(discovered_cat)
        for rel_path in _LITRES_CATALOG_CANDIDATE_PATHS:
            full_base = f"{self.api_base_url}{rel_path}"
            if full_base not in candidate_bases:
                candidate_bases.append(full_base)

        active_base = candidate_bases[0]
        offset = 0
        current_url = _append_pagination_params(active_base, self.page_size, offset)
        page_num = 0
        while current_url and page_num < self.max_pages:
            if cancel_event is not None and cancel_event.is_set():
                break
            if current_url in visited_urls:
                logger.debug("LitRes pagination cycle detected at %s; stopping", current_url)
                break
            visited_urls.add(current_url)
            page_num += 1

            if page_num == 1:
                data = None
                last_404: _LitresNotFoundError | None = None
                for cand_idx, cand_base in enumerate(candidate_bases):
                    cand_url = _append_pagination_params(cand_base, self.page_size, 0)
                    if cand_idx > 0:
                        visited_urls.add(cand_url)
                    try:
                        data, _hdrs = self._api_request_json(cand_url, method="GET", include_auth=True)
                        active_base = cand_base
                        break
                    except _LitresNotFoundError as exc:
                        last_404 = exc
                        continue
                if data is None:
                    raise last_404 or OnlineLibraryError("Ошибка HTTP 404 при обращении к API Литрес")
            else:
                data, _hdrs = self._api_request_json(current_url, method="GET", include_auth=True)

            items, next_page, next_offset, total_hint = self._extract_arts_page(data)
            for art in items:
                book = self._parse_art_item(art)
                if book is None or book.remote_id in seen_ids:
                    continue
                seen_ids.add(book.remote_id)
                if book.media_type not in included_types:
                    skipped_media += 1
                if book.is_drm_only:
                    drm_only += 1
                books.append(book)

            if progress_callback is not None:
                progress_callback(len(books), total_hint, f"Литрес: стр. {page_num}")

            if not items:
                break

            if next_page:
                resolved_next = self._resolve_next_page_url(next_page, active_base)
                if not resolved_next or resolved_next in visited_urls:
                    break
                current_url = resolved_next
            elif next_offset is not None and next_offset > offset:
                offset = next_offset
                current_url = _append_pagination_params(active_base, self.page_size, offset)
            elif len(items) >= self.page_size and (total_hint == 0 or len(books) < total_hint):
                offset += len(items)
                current_url = _append_pagination_params(active_base, self.page_size, offset)
            else:
                break

        result = SyncResult(
            source_id=self.source.source_id,
            total_remote=len(books),
            skipped_media=skipped_media,
            drm_only=drm_only,
        )
        return books, result

    def search_remote(self, query: str, *, limit: int = 100) -> list[RemoteBook]:
        """Ищет книги среди купленных пользователем на Литрес."""
        clean_q = str(query or "").strip()
        if not clean_q:
            return []
        if not self.has_saved_session():
            raise AuthRequiredError("Требуется авторизация в Литрес")

        cap = max(1, min(200, int(limit or 100)))
        encoded_q = urllib.parse.quote_plus(clean_q)
        url = (
            f"{self.api_base_url}/foundation/api/users/me/arts"
            f"?is_purchased=true&limit={cap}&offset=0&q={encoded_q}"
        )
        data, _hdrs = self._api_request_json(url, method="GET", include_auth=True)
        items, _next_page, _next_offset, _total = self._extract_arts_page(data)
        results: list[RemoteBook] = []
        for art in items[:cap]:
            book = self._parse_art_item(art)
            if book is not None:
                results.append(book)
        return results

    @classmethod
    def _flatten_file_objects(
        cls,
        node: Any,
        *,
        depth: int = 0,
        format_hint: str = "",
    ) -> list[dict[str, Any]]:
        if depth > 4:
            return []
        if isinstance(node, list):
            out: list[dict[str, Any]] = []
            for item in node:
                out.extend(cls._flatten_file_objects(item, depth=depth + 1, format_hint=format_hint))
            return out
        if not isinstance(node, dict):
            return []

        nested_hits: list[dict[str, Any]] = []
        has_container_list = False
        for ckey in _FILE_CONTAINER_KEYS:
            val = node.get(ckey)
            if isinstance(val, list):
                has_container_list = True
                nested_hits.extend(cls._flatten_file_objects(val, depth=depth + 1, format_hint=format_hint))
            elif isinstance(val, dict):
                nested_hits.extend(cls._flatten_file_objects(val, depth=depth + 1, format_hint=format_hint))
        if has_container_list or nested_hits:
            return nested_hits

        if any(k in node for k in _FILE_LEAF_HINT_KEYS):
            if format_hint and "_format_hint" not in node:
                enriched = dict(node)
                enriched["_format_hint"] = format_hint
                return [enriched]
            return [node]

        out = []
        for k, v in node.items():
            if isinstance(v, (list, dict)):
                key_hint = _normalize_litres_format(str(k))
                out.extend(
                    cls._flatten_file_objects(
                        v,
                        depth=depth + 1,
                        format_hint=key_hint or format_hint,
                    )
                )
        return out

    @classmethod
    def _extract_file_objects_from_payload(
        cls,
        payload: Any,
    ) -> tuple[list[dict[str, Any]] | None, dict[str, Any]]:
        """Извлекает плоский список файлов из ответа /files, /files/grouped или карточки /arts/<id>."""
        if not isinstance(payload, dict):
            return None, {}
        inner = payload.get("data")
        art_meta: dict[str, Any] = inner if isinstance(inner, dict) else payload

        if isinstance(inner, list):
            if not inner:
                return [], {}
            flattened = cls._flatten_file_objects(inner)
            if flattened:
                return flattened, {}
            return [x for x in inner if isinstance(x, dict)] or None, {}

        if isinstance(inner, dict):
            for ckey in ("files", "available_files", "items", "file_list", "formats", "groups"):
                if isinstance(inner.get(ckey), list):
                    return cls._flatten_file_objects(inner[ckey]), art_meta
            collected = cls._flatten_file_objects(inner)
            if collected:
                return collected, art_meta

        if isinstance(payload.get("files"), list):
            return cls._flatten_file_objects(payload["files"]), art_meta
        return None, art_meta

    @staticmethod
    def _summarize_files_payload_for_log(url: str, payload: Any, raw_files: Any) -> str:
        path = urllib.parse.urlsplit(url).path or url
        top_keys = sorted(str(k) for k in payload.keys())[:10] if isinstance(payload, dict) else []
        inner = payload.get("data") if isinstance(payload, dict) else None
        if isinstance(inner, list):
            data_desc = f"list(len={len(inner)})"
        elif isinstance(inner, dict):
            data_desc = f"dict(keys={sorted(str(k) for k in inner.keys())[:10]})"
        else:
            data_desc = type(inner).__name__
        sample_items: list[dict[str, Any]] = []
        if isinstance(raw_files, list):
            for item in raw_files[:2]:
                if not isinstance(item, dict):
                    continue
                preview: dict[str, Any] = {"_keys": sorted(str(k) for k in item.keys())[:12]}
                for sk in _DIAG_SAFE_FILE_KEYS:
                    if sk in item and item[sk] is not None:
                        preview[sk] = str(item[sk])[:40]
                preview["_has_id"] = bool(item.get("id") or item.get("file_id"))
                preview["_has_url"] = bool(
                    any(item.get(uk) for uk in ("download_url", "download_link", "url", "link", "href", "file_url"))
                )
                sample_items.append(preview)
        count_desc = len(raw_files) if isinstance(raw_files, list) else None
        return f"{path}: payload_keys={top_keys}, data={data_desc}, extracted={count_desc}, sample={sample_items}"

    def _refresh_book_download_urls(
        self,
        book: RemoteBook,
    ) -> tuple[list[str], dict[str, str], bool, dict[str, str]]:
        """Дозагружает актуальный список файлов книги через /arts/<id>/files (с фолбэками grouped и /arts/<id>)."""
        art_id = urllib.parse.quote(book.remote_id, safe="")
        candidate_urls = (
            f"{self.api_base_url}/foundation/api/arts/{art_id}/files",
            f"{self.api_base_url}/foundation/api/arts/{art_id}/files/grouped",
            f"{self.api_base_url}/foundation/api/arts/{art_id}",
        )
        got_any_response = False
        last_404: _LitresNotFoundError | None = None
        last_result: tuple[list[str], dict[str, str], bool, dict[str, str]] = ([], {}, False, {})
        diag_notes: list[str] = []

        for url in candidate_urls:
            try:
                data, _hdrs = self._api_request_json(url, method="GET", include_auth=True)
            except _LitresNotFoundError as exc:
                last_404 = exc
                continue
            got_any_response = True
            payload = data.get("payload") if isinstance(data.get("payload"), dict) else data
            raw_files, art_meta = self._extract_file_objects_from_payload(payload)
            fmts, urls, _sz, is_drm_only, fids = self._parse_art_files(book.remote_id, raw_files, art_meta)
            if urls:
                return fmts, urls, is_drm_only, fids
            last_result = (fmts, urls, is_drm_only, fids)
            if is_drm_only:
                return last_result
            diag_notes.append(self._summarize_files_payload_for_log(url, payload, raw_files))

        if not got_any_response:
            raise last_404 or OnlineLibraryError(f"Не удалось получить список файлов книги «{book.title}»")
        if diag_notes:
            logger.warning(
                "LitRes files parse returned 0 downloadable formats for art_id=%s: %s",
                book.remote_id,
                " | ".join(diag_notes),
            )
        return last_result

    def _resolve_file_download_link(self, file_id: str) -> str:
        """Запрашивает временную ссылку скачивания через /foundation/api/arts/files/<file_id>/link."""
        fid = urllib.parse.quote(str(file_id or "").strip(), safe="")
        if not fid:
            return ""
        url = f"{self.api_base_url}/foundation/api/arts/files/{fid}/link"
        try:
            data, _hdrs = self._api_request_json(url, method="GET", include_auth=True)
        except OnlineLibraryError:
            return ""
        payload = data.get("payload") if isinstance(data.get("payload"), dict) else data
        inner = payload.get("data") if isinstance(payload.get("data"), dict) else payload
        if not isinstance(inner, dict):
            return ""
        for key in ("url", "download_url", "link"):
            raw = str(inner.get(key) or "").strip()
            if raw:
                resolved = self._resolve_trusted_url(raw, self.web_base_url)
                if resolved:
                    return resolved
        return ""

    def _stream_download_url(
        self,
        download_url: str,
        dest_path: str,
        fmt: str,
        book_title: str,
        *,
        progress_callback: Callable[[int, int], None] | None = None,
        cancel_event=None,
    ) -> tuple[int, str]:
        req = urllib.request.Request(
            download_url,
            headers=self._build_headers(download_url, accept="*/*", include_auth=True),
        )
        ctx = _build_ssl_context()
        downloaded = 0
        actual_fmt = fmt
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
                    "Литрес вернул HTML-страницу вместо файла книги — вероятно, сессия истекла"
                )
            actual_fmt = _detect_download_format_from_headers(fmt, ctype, cdisp)

            try:
                total = max(0, int(resp.headers.get("Content-Length") or 0))
            except (TypeError, ValueError):
                total = 0
            if total > self.max_download_bytes:
                raise OnlineLibraryError(
                    f"Файл книги превышает допустимый размер ({self.max_download_bytes} байт)"
                )

            with open(dest_path, "wb") as out_fh:
                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        raise OnlineLibraryError("Скачивание отменено")
                    chunk = resp.read(_DOWNLOAD_CHUNK_SIZE)
                    if not chunk:
                        break
                    downloaded += len(chunk)
                    if downloaded > self.max_download_bytes:
                        raise OnlineLibraryError(
                            f"Файл книги превышает допустимый размер ({self.max_download_bytes} байт)"
                        )
                    out_fh.write(chunk)
                    if progress_callback is not None:
                        progress_callback(downloaded, total)
        return downloaded, actual_fmt

    def download_book(
        self,
        book: RemoteBook,
        dest_path: str,
        *,
        preferred_formats: Sequence[str] | None = None,
        progress_callback: Callable[[int, int], None] | None = None,
        cancel_event=None,
    ) -> tuple[str, str]:
        """Потоково скачивает купленную DRM-free книгу с Литрес в dest_path."""
        if book.is_drm_only:
            raise DrmRestrictedError(
                f"Книга «{book.title}» защищена DRM или доступна только для онлайн-чтения на Литрес"
            )
        if not self.has_saved_session():
            raise AuthRequiredError("Требуется авторизация в Литрес")

        download_urls = dict(book.download_urls or {})
        file_ids: dict[str, str] = {}
        try:
            extra_obj = json.loads(book.extra_json or "{}")
            if isinstance(extra_obj, dict) and isinstance(extra_obj.get("file_ids"), dict):
                file_ids = {str(k): str(v) for k, v in extra_obj["file_ids"].items() if k and v}
        except Exception:
            file_ids = {}

        fmt = self.select_best_format(book, preferred_formats=preferred_formats)
        if not fmt or fmt not in download_urls:
            refreshed_fmts, refreshed_urls, is_drm_only, refreshed_fids = self._refresh_book_download_urls(book)
            if is_drm_only:
                raise DrmRestrictedError(
                    f"Книга «{book.title}» защищена DRM или доступна только для онлайн-чтения на Литрес"
                )
            download_urls.update(refreshed_urls)
            file_ids.update(refreshed_fids)
            if refreshed_fmts:
                temp_book = RemoteBook(
                    source_id=book.source_id,
                    remote_id=book.remote_id,
                    title=book.title,
                    available_formats=tuple(refreshed_fmts),
                    download_urls=download_urls,
                    is_drm_only=False,
                )
                fmt = self.select_best_format(temp_book, preferred_formats=preferred_formats)

        if not fmt or fmt not in download_urls:
            raise OnlineLibraryError(f"У книги «{book.title}» нет доступных DRM-free форматов на Литрес")

        download_url = download_urls[fmt]
        if not self._is_trusted_url(download_url):
            raise OnlineLibraryError(f"Недоверенная ссылка скачивания Литрес: {download_url!r}")

        os.makedirs(os.path.dirname(os.path.abspath(dest_path)) or ".", exist_ok=True)
        downloaded = 0
        actual_fmt = fmt
        candidate_urls = [download_url]
        fid = file_ids.get(fmt, "")
        if fid:
            web_dl = (
                f"{self.web_base_url}/download_book/"
                f"{urllib.parse.quote(book.remote_id, safe='')}/{urllib.parse.quote(fid, safe='')}/"
            )
            if self._is_trusted_url(web_dl) and web_dl not in candidate_urls:
                candidate_urls.append(web_dl)

        try:
            idx_u = 0
            tried_link_api = False
            while idx_u < len(candidate_urls):
                cur_url = candidate_urls[idx_u]
                idx_u += 1
                try:
                    downloaded, actual_fmt = self._stream_download_url(
                        cur_url,
                        dest_path,
                        fmt,
                        book.title,
                        progress_callback=progress_callback,
                        cancel_event=cancel_event,
                    )
                    break
                except urllib.error.HTTPError as exc:
                    if exc.code == 404:
                        logger.warning("LitRes download HTTP 404: %s", cur_url)
                        if fid and not tried_link_api:
                            tried_link_api = True
                            link_url = self._resolve_file_download_link(fid)
                            if link_url and link_url not in candidate_urls:
                                candidate_urls.insert(idx_u, link_url)
                        if idx_u < len(candidate_urls):
                            continue
                    if exc.code in (401, 403):
                        raise AuthRequiredError(f"Литрес требует повторной авторизации (HTTP {exc.code})") from exc
                    raise OnlineLibraryError(f"Ошибка HTTP {exc.code} при скачивании «{book.title}»") from exc
        except (AuthRequiredError, DrmRestrictedError, OnlineLibraryError):
            raise
        except (ValueError, urllib.error.URLError, OSError) as exc:
            raise OnlineLibraryError(f"Ошибка скачивания «{book.title}»: {exc}") from exc

        if downloaded == 0:
            raise OnlineLibraryError(f"Сервер Литрес вернул пустой файл для «{book.title}»")
        return dest_path, actual_fmt
