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
    AUTH_PASSWORD,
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
    "epub": "epub",
    "ios.epub": "epub",
    "epub3": "epub",
    "pdf": "pdf",
    "a4.pdf": "pdf",
    "a6.pdf": "pdf",
    "mobi": "mobi",
    "mobi.prc": "mobi",
    "prc": "mobi",
    "azw3": "azw3",
    "rtf": "rtf",
    "rtf.zip": "rtf",
    "txt": "txt",
    "txt.zip": "txt",
    "djvu": "djvu",
    "cbz": "cbz",
    "cbr": "cbr",
    "mp3": "mp3",
    "m4b": "m4b",
    "ogg": "ogg",
}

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
_CAPTCHA_OR_2FA_MARKERS = ("captcha", "two_factor", "2fa", "otp", "confirmation_required", "sms_code")
_SAFE_CAPTURED_API_HEADERS = frozenset({"app-id", "client-host", "wishlist-id", "accept-language"})
_LITRES_CATALOG_CANDIDATE_PATHS = (
    "/foundation/api/users/me/arts?is_purchased=true",
    "/foundation/api/my-books",
    "/foundation/api/arts/my",
    "/foundation/api/users/me/my-books",
)
_LITRES_CATALOG_EXCLUDED_SEGMENTS = (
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


def extract_discovered_litres_api(
    captured_requests: Sequence[dict[str, Any]] | None,
) -> tuple[str, dict[str, str]]:
    """Извлекает из перехваченных WebView-запросов к api.litres.ru URL каталога и безопасные заголовки."""
    headers_out: dict[str, str] = {}
    catalog_url = ""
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
        if method != "GET" or catalog_url:
            continue
        path_low = (parsed.path or "").lower()
        if "/foundation/api/" not in path_low:
            continue
        if path_low.rstrip("/") in ("/foundation/api/users/me", "/foundation/api/users"):
            continue
        if any(seg in path_low for seg in _LITRES_CATALOG_EXCLUDED_SEGMENTS):
            continue
        if any(tok in path_low for tok in ("my-books", "my_books", "my-arts", "my_arts", "arts", "library", "shelf", "purchased")):
            catalog_url = _strip_pagination_params(raw_url)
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


def _normalize_litres_format(raw_type: str, mime: str = "", filename: str = "") -> str:
    token = str(raw_type or "").strip().lower().lstrip(".")
    if token in _LITRES_FORMAT_MAP:
        return _LITRES_FORMAT_MAP[token]
    for key, norm in _LITRES_FORMAT_MAP.items():
        if token.endswith(f".{key}") or token == key:
            return norm

    clean_mime = str(mime or "").split(";", 1)[0].strip().lower()
    if clean_mime in _MIME_TO_FORMAT:
        return _MIME_TO_FORMAT[clean_mime]

    low_name = str(filename or "").strip().lower()
    if low_name.endswith(".fb2.zip"):
        return "fb2.zip"
    for ext in ("fb2", "epub", "pdf", "mobi", "azw3", "rtf", "txt", "djvu", "cbz", "cbr", "mp3", "m4b", "ogg"):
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


def _extract_sid_from_set_cookie(headers) -> str:
    if headers is None:
        return ""
    raw_list: list[str] = []
    if hasattr(headers, "get_all"):
        raw_list = list(headers.get_all("Set-Cookie") or ())
    elif isinstance(headers, dict):
        val = headers.get("Set-Cookie") or headers.get("set-cookie")
        if isinstance(val, str):
            raw_list = [val]
        elif isinstance(val, list):
            raw_list = [str(x) for x in val]
    for item in raw_list:
        first_pair = str(item or "").split(";", 1)[0].strip()
        parsed = parse_cookie_header(first_pair)
        sid = extract_litres_sid(parsed)
        if sid:
            return sid
    return ""


@register_provider
class LitresLibraryProvider(OnlineLibraryProvider):
    """Провайдер Литрес для синхронизации и скачивания купленных DRM-free текстовых книг."""

    provider_type = PROVIDER_LITRES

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

    def _load_session_extras(self) -> tuple[dict[str, str], str]:
        data = self.credentials.load_session_json(self.source.source_id)
        if not isinstance(data, dict):
            return {}, ""
        extra_hdrs = _sanitize_captured_headers(data.get("extra_headers"))
        cat_url = str(data.get("catalog_endpoint") or "").strip()
        if cat_url and not self._is_trusted_url(cat_url):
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
        if clean_cat and not self._is_trusted_url(clean_cat):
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
        auth_login_flow: bool = False,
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
            err_body = err_raw.lower()
            err_detail = self._extract_litres_error_detail(err_raw)
            if exc.code in (401, 403):
                if any(m in err_body for m in _CAPTCHA_OR_2FA_MARKERS):
                    raise AuthRequiredError(
                        "Литрес запросил капчу или двухфакторную проверку; выполните вход через браузерную сессию"
                    ) from exc
                if auth_login_flow:
                    detail_suffix = f": {err_detail}" if err_detail else ""
                    raise AuthRequiredError(
                        f"Вход по логину и паролю отклонён Литрес (HTTP {exc.code}{detail_suffix}). "
                        "Литрес защищает прямой вход по паролю антибот-проверкой — используйте режим «Сессия браузера (SID / Cookie)»."
                    ) from exc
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

    def login_with_password(
        self,
        username: str | None = None,
        password: str | None = None,
    ) -> tuple[bool, str]:
        """Опциональный вход по логину и паролю с сохранением полученной сессии SID в keyring."""
        login = str(username if username is not None else self.source.username or "").strip()
        secret = (
            str(password)
            if password is not None
            else self.credentials.load_secret(self.source.source_id, kind="secret")
        )
        if not login or not secret:
            raise AuthRequiredError("Укажите логин и пароль учётной записи Литрес")

        url = f"{self.api_base_url}/foundation/api/auth/login"
        data, resp_headers = self._api_request_json(
            url,
            method="POST",
            body_dict={"login": login, "password": secret},
            include_auth=False,
            extra_headers={"Client-Host": "www.litres.ru"},
            auth_login_flow=True,
        )

        # Проверяем на ответ с требованием капчи / 2FA в теле JSON
        err_blob = json.dumps(data.get("error") or {}, ensure_ascii=False).lower()
        if any(m in err_blob for m in _CAPTCHA_OR_2FA_MARKERS):
            raise AuthRequiredError(
                "Литрес запросил капчу или двухфакторную проверку; выполните вход через браузерную сессию"
            )

        payload = data.get("payload") if isinstance(data.get("payload"), dict) else data
        inner = payload.get("data") if isinstance(payload.get("data"), dict) else payload
        sid = _clean_header_token(
            str(
                inner.get("sid")
                or payload.get("sid")
                or data.get("sid")
                or _extract_sid_from_set_cookie(resp_headers)
                or ""
            )
        )
        if not sid:
            raise AuthRequiredError("Литрес не вернул идентификатор сессии (SID); используйте вход через браузер")

        user_name = str(
            inner.get("login")
            or inner.get("email")
            or inner.get("display_name")
            or login
        ).strip()
        self.save_web_session({"SID": sid}, sid=sid, user_name=user_name)
        return True, user_name

    def check_session(self) -> tuple[bool, str]:
        """Проверяет валидность сохранённой сессии Литрес через /foundation/api/users/me."""
        if not self.has_saved_session():
            if self.source.auth_type == AUTH_PASSWORD:
                return False, "Сессия Литрес не активна — выполните вход"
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
            except Exception:
                pass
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

        files_list = raw_files if isinstance(raw_files, list) else []
        for fobj in files_list:
            if not isinstance(fobj, dict):
                continue
            if _is_file_drm(fobj):
                has_drm_file = True
                continue
            raw_type = str(
                fobj.get("encoding_type")
                or fobj.get("type")
                or fobj.get("format")
                or ""
            ).strip()
            mime = str(fobj.get("mime_type") or fobj.get("mime") or "").strip()
            fname = str(fobj.get("filename") or fobj.get("name") or "").strip()
            fmt = _normalize_litres_format(raw_type, mime=mime, filename=fname)
            if not fmt:
                continue

            fid = str(fobj.get("id") or fobj.get("file_id") or "").strip()
            direct_url = str(fobj.get("download_url") or fobj.get("url") or "").strip()
            dl_url = ""
            if direct_url:
                dl_url = self._resolve_trusted_url(direct_url, self.api_base_url)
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

        is_drm_only = bool((art_drm_flag or has_drm_file or not files_list) and not download_urls)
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
                resolved_next = self._resolve_trusted_url(next_page, self.api_base_url)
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

    def _refresh_book_download_urls(self, book: RemoteBook) -> tuple[list[str], dict[str, str], bool]:
        """Дозагружает актуальный список файлов книги через /foundation/api/arts/<id>/files."""
        art_id = urllib.parse.quote(book.remote_id, safe="")
        url = f"{self.api_base_url}/foundation/api/arts/{art_id}/files"
        data, _hdrs = self._api_request_json(url, method="GET", include_auth=True)
        payload = data.get("payload") if isinstance(data.get("payload"), dict) else data
        raw_files = payload.get("data")
        if not isinstance(raw_files, list):
            raw_files = payload.get("files") or []
        fmts, urls, _sz, is_drm_only, _fids = self._parse_art_files(book.remote_id, raw_files, {})
        return fmts, urls, is_drm_only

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
        fmt = self.select_best_format(book, preferred_formats=preferred_formats)
        if not fmt or fmt not in download_urls:
            refreshed_fmts, refreshed_urls, is_drm_only = self._refresh_book_download_urls(book)
            if is_drm_only:
                raise DrmRestrictedError(
                    f"Книга «{book.title}» защищена DRM или доступна только для онлайн-чтения на Литрес"
                )
            download_urls.update(refreshed_urls)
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

        req = urllib.request.Request(
            download_url,
            headers=self._build_headers(download_url, accept="*/*", include_auth=True),
        )
        ctx = _build_ssl_context()
        os.makedirs(os.path.dirname(os.path.abspath(dest_path)) or ".", exist_ok=True)
        downloaded = 0
        actual_fmt = fmt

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
        except urllib.error.HTTPError as exc:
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
