"""Провайдер сетевой библиотеки Литрес (купленные DRM-free текстовые книги, без зависимости от PyQt6)."""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Sequence
from typing import Any

from core.logger import get_logger
from core.online_libraries.base import (
    AuthRequiredError,
    DrmRestrictedError,
    OnlineLibraryError,
    OnlineLibraryProvider,
    register_provider,
)
from core.online_libraries.credentials import OnlineLibraryCredentials
from core.online_libraries.litres_parser import _LitresParserMixin
from core.online_libraries.litres_utils import (  # noqa: F401
    _AUDIO_FORMATS,
    _CD_FILENAME_RE,
    _CD_FILENAME_STAR_RE,
    _COMIC_FORMATS,
    _COOKIE_NAME_RE,
    _DIAG_SAFE_FILE_KEYS,
    _DOWNLOAD_CHUNK_SIZE,
    _DRM_TYPE_MARKERS,
    _FILE_CONTAINER_KEYS,
    _FILE_LEAF_HINT_KEYS,
    _FORMAT_TOKEN_RE,
    _LITRES_CATALOG_CANDIDATE_PATHS,
    _LITRES_CATALOG_EXCLUDED_SEGMENTS,
    _LITRES_CATALOG_PREFERRED_PATHS,
    _LITRES_FORMAT_MAP,
    _MAX_COOKIE_VALUE_LEN,
    _MAX_COOKIES_COUNT,
    _MIME_TO_FORMAT,
    _SAFE_CAPTURED_API_HEADERS,
    _SID_COOKIE_NAMES,
    _UNSAFE_HEADER_CHARS,
    _YEAR_RE,
    DEFAULT_LITRES_ALLOWED_HOSTS,
    DEFAULT_LITRES_API_URL,
    DEFAULT_LITRES_DOWNLOAD_TIMEOUT_SEC,
    DEFAULT_LITRES_TIMEOUT_SEC,
    LITRES_USER_AGENT,
    MAX_LITRES_API_BYTES,
    MAX_LITRES_DOWNLOAD_BYTES,
    _append_pagination_params,
    _clean_header_token,
    _detect_download_format_from_headers,
    _detect_litres_media_type,
    _extract_filename_from_disposition,
    _extract_scalar_str,
    _filter_litres_cookies,
    _is_file_drm,
    _is_valid_litres_catalog_path,
    _LitresNotFoundError,
    _normalize_litres_format,
    _sanitize_captured_headers,
    _strip_pagination_params,
    extract_discovered_litres_api,
    extract_litres_sid,
    is_litres_cookie_domain,
    parse_cookie_header,
)
from core.online_libraries.models import (
    DEFAULT_FORMAT_PRIORITY,
    DEFAULT_LITRES_PAGE_SIZE,
    DEFAULT_LITRES_URL,
    DEFAULT_MAX_LITRES_PAGES,
    MAX_LITRES_MAX_PAGES,
    MAX_LITRES_PAGE_SIZE,
    MEDIA_TYPE_TEXT,
    PROVIDER_LITRES,
    LibrarySourceConfig,
    RemoteBook,
    SyncResult,
)
from core.online_libraries.storage import extract_filename_from_url
from core.updater import (
    _build_ssl_context,
    is_allowed_update_host,
    is_safe_http_url,
    safe_urlopen,
)

logger = get_logger("online_libraries.litres")


@register_provider
class LitresLibraryProvider(_LitresParserMixin, OnlineLibraryProvider):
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
        page_size: int | None = None,
        max_pages: int | None = None,
        max_download_bytes: int = MAX_LITRES_DOWNLOAD_BYTES,
    ) -> None:
        super().__init__(source=source, credentials=credentials)
        self.api_base_url = str(api_base_url or DEFAULT_LITRES_API_URL).strip().rstrip("/")
        self.web_base_url = str(web_base_url or source.url or DEFAULT_LITRES_URL).strip().rstrip("/")
        self.allowed_hosts = tuple(str(h).strip().lower() for h in (allowed_hosts or ()) if str(h).strip())
        self.timeout = max(2.0, float(timeout))
        self.download_timeout = max(5.0, float(download_timeout))
        raw_page_size = (
            page_size if page_size is not None else getattr(source, "litres_page_size", DEFAULT_LITRES_PAGE_SIZE)
        )
        raw_max_pages = (
            max_pages if max_pages is not None else getattr(source, "litres_max_pages", DEFAULT_MAX_LITRES_PAGES)
        )
        self.page_size = max(1, min(MAX_LITRES_PAGE_SIZE, int(raw_page_size or DEFAULT_LITRES_PAGE_SIZE)))
        self.max_pages = max(1, min(MAX_LITRES_MAX_PAGES, int(raw_max_pages or DEFAULT_MAX_LITRES_PAGES)))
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
            orig_name = _extract_filename_from_disposition(cdisp) or extract_filename_from_url(download_url)
            if orig_name:
                self._record_download_filename(dest_path, orig_name)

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
                book.available_formats = tuple(dict.fromkeys((*book.available_formats, *refreshed_fmts)))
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
            req_fmts = tuple(
                str(f or "").strip().lower().lstrip(".")
                for f in (preferred_formats or self.source.format_priority or DEFAULT_FORMAT_PRIORITY)
                if str(f or "").strip()
            )
            if req_fmts and req_fmts != DEFAULT_FORMAT_PRIORITY and download_urls:
                req_label = ", ".join(f.upper() for f in req_fmts)
                avail_label = ", ".join(k.upper() for k in download_urls.keys())
                raise OnlineLibraryError(
                    f"У книги «{book.title}» отсутствует выбранный формат ({req_label}); "
                    f"доступные форматы на Литрес: {avail_label}"
                )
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
