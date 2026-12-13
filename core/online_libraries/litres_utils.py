"""Константы, исключения и утилиты cookie/URL/форматов/DRM для провайдера Литрес."""

from __future__ import annotations

import re
import urllib.parse
from collections.abc import Sequence
from typing import Any

from core.online_libraries.base import OnlineLibraryError
from core.online_libraries.models import (
    MEDIA_TYPE_AUDIO,
    MEDIA_TYPE_COMIC,
    MEDIA_TYPE_TEXT,
)
from core.version import __version__ as _APP_VERSION

DEFAULT_LITRES_API_URL = "https://api.litres.ru"
DEFAULT_LITRES_ALLOWED_HOSTS = ("litres.ru",)
LITRES_USER_AGENT = f"FBC-GUI/{_APP_VERSION} (LitRes Library Client)"

DEFAULT_LITRES_TIMEOUT_SEC = 15.0
DEFAULT_LITRES_DOWNLOAD_TIMEOUT_SEC = 60.0
MAX_LITRES_API_BYTES = 8 * 1024 * 1024
MAX_LITRES_DOWNLOAD_BYTES = 250 * 1024 * 1024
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
    "epub2": "epub",
    "epub3": "epub",
    "pdf": "pdf",
    "pdf.zip": "pdf",
    "a4.pdf": "pdf",
    "a6.pdf": "pdf",
    "mobi": "mobi",
    "mobi.zip": "mobi",
    "mobi.prc": "prc",
    "prc": "prc",
    "prc.zip": "prc",
    "azw": "azw",
    "azw.zip": "azw",
    "azw3": "azw3",
    "azw3.zip": "azw3",
    "kf8": "azw3",
    "kf8.zip": "azw3",
    "docx": "docx",
    "docx.zip": "docx",
    "rtf": "rtf",
    "rtf.zip": "rtf",
    "txt": "txt",
    "txt.zip": "txt",
    "md": "md",
    "md.zip": "md",
    "markdown": "md",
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
    r"\b(fb2\.zip|fb2_zip|fb2|fb3|epub3|epub2|epub|pdf|mobi\.prc|mobi|prc|azw3|azw|kf8|docx|rtf|txt|markdown|md|html|djvu|lrf|cbz|cbr|mp3|m4b|ogg)\b"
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
    "application/fb3+zip": "fb3",
    "application/x-fb3+zip": "fb3",
    "application/vnd.fictionbook3+zip": "fb3",
    "application/epub+zip": "epub",
    "application/pdf": "pdf",
    "application/x-mobipocket-ebook": "mobi",
    "application/x-mobi8-ebook": "azw3",
    "application/vnd.amazon.ebook": "azw",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
    "application/rtf": "rtf",
    "text/rtf": "rtf",
    "text/plain": "txt",
    "text/markdown": "md",
    "text/x-markdown": "md",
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


def _clean_header_token(val: str) -> str:
    raw = str(val or "")
    if any(ch in raw for ch in _UNSAFE_HEADER_CHARS):
        return ""
    return raw.strip()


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
    if low_name.endswith(".mobi.prc"):
        return "prc"
    for ext in (
        "fb2",
        "fb3",
        "epub",
        "pdf",
        "mobi",
        "prc",
        "azw3",
        "azw",
        "docx",
        "rtf",
        "txt",
        "md",
        "html",
        "lrf",
        "djvu",
        "cbz",
        "cbr",
        "mp3",
        "m4b",
        "ogg",
    ):
        if low_name.endswith(f".{ext}") or low_name.endswith(f".{ext}.zip"):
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
