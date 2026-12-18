"""Встроенный одноразовый Wi-Fi / LAN HTTP-сервер для беспроводной доставки книг из очереди конвертера.

Работает полностью средствами стандартной библиотеки Python (`http.server.ThreadingHTTPServer`),
без сторонних веб-фреймворков и без доступа к живым структурам UI из фоновых потоков.
"""

from __future__ import annotations

import base64
import collections
import hashlib
import hmac
import os
import secrets
import threading
import time
from http.server import ThreadingHTTPServer

from core.app_identity import APP_NAME
from core.fb2_processor import (
    DEFAULT_LIBRARY_METADATA_POLICY,
    convert_book_file,
    copy_meta_dict,
    load_book_xml,
    merge_library_metadata,
    normalize_library_metadata_policy,
    parse_metadata,
)
from core.inpx_library import build_inpx_library_meta, resolve_book_source
from core.lan_http_utils import (
    _OPDS_CONVERT_FORMATS,
    _SAFE_ASCII_RE,
    _VALID_AUTH_MODES,
    DEFAULT_LAN_PORT,
    MAX_ARCHIVE_BOOK_BYTES,
    MAX_CACHE_BYTES,
    MAX_CACHE_FILES,
    MAX_CONCURRENT_CONVERSIONS,
    MAX_OPDS_COVER_CACHE,
    SOCKET_TIMEOUT_SEC,
    STREAM_CHUNK_BYTES,
    LanQueueBook,
    _extract_display_ext,
    _LanConversionCache,
    _OpdsCoverCache,
    build_content_disposition,
    detect_client_label,
    get_lan_ipv4_addresses,
    guess_ebook_mime,
    is_allowed_lan_client,
    parse_byte_range,
)
from core.lan_http_utils import render_queue_html as _render_queue_html
from core.lan_web_handler import _LanRequestHandler
from core.logger import get_logger
from core.opds_feed import OPDS_PAGE_SIZE

logger = get_logger("lan_server")

__all__ = [
    "DEFAULT_LAN_PORT",
    "MAX_CONCURRENT_CONVERSIONS",
    "MAX_CACHE_FILES",
    "MAX_CACHE_BYTES",
    "MAX_ARCHIVE_BOOK_BYTES",
    "MAX_OPDS_COVER_CACHE",
    "STREAM_CHUNK_BYTES",
    "SOCKET_TIMEOUT_SEC",
    "_VALID_AUTH_MODES",
    "_OPDS_CONVERT_FORMATS",
    "_SAFE_ASCII_RE",
    "LanQueueBook",
    "get_lan_ipv4_addresses",
    "is_allowed_lan_client",
    "guess_ebook_mime",
    "build_content_disposition",
    "parse_byte_range",
    "detect_client_label",
    "_extract_display_ext",
    "_LanConversionCache",
    "_OpdsCoverCache",
    "_QuietThreadingHTTPServer",
    "LanDeliveryServer",
    "_LanRequestHandler",
]


MAX_CONCURRENT_CONNECTIONS = 16
AUTH_RATE_LIMIT_MAX_FAILS = 10
AUTH_RATE_LIMIT_WINDOW_SEC = 60.0
AUTH_RATE_LIMIT_BLOCK_SEC = 60.0


class _QuietThreadingHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address,
        handler_cls,
        owner: LanDeliveryServer,
        *,
        max_connections: int = MAX_CONCURRENT_CONNECTIONS,
    ):
        self.owner = owner
        self._conn_sem = threading.BoundedSemaphore(max(1, int(max_connections)))
        super().__init__(server_address, handler_cls)

    def process_request(self, request, client_address) -> None:
        if not self._conn_sem.acquire(blocking=False):
            logger.warning("LAN-сервер: превышен лимит одновременных подключений от %s", client_address)
            try:
                self.shutdown_request(request)
            except Exception:
                pass
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._conn_sem.release()
            raise

    def process_request_thread(self, request, client_address) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._conn_sem.release()

    def handle_error(self, request, client_address) -> None:
        # Подавляем шумные BrokenPipeError / ConnectionResetError от мобильных браузеров
        import sys

        exc = sys.exc_info()[1]
        if isinstance(exc, (BrokenPipeError, ConnectionResetError, TimeoutError)):
            logger.debug("Клиент %s закрыл соединение: %s", client_address, exc)
            return
        logger.debug("Ошибка обработки HTTP-запроса от %s: %s", client_address, exc)


class LanDeliveryServer:
    """Встроенный HTTP + мини-OPDS 1.2 сервер для беспроводной доставки очереди и INPX-библиотеки."""

    def __init__(
        self,
        *,
        app_name: str = APP_NAME,
        app_version: str = "",
        auth_mode: str = "none",
        token: str = "",
        username: str = "fbc",
        password: str = "",
        lan_only: bool = True,
        convert_context_provider=None,
        inpx_index=None,
        inpx_path: str = "",
        inpx_books_dir: str = "",
        user_state_store=None,
        online_catalog_index=None,
        local_folder_sources: list | None = None,
        opds_enabled: bool = True,
        kosync_enabled: bool = True,
        opds_page_size: int = OPDS_PAGE_SIZE,
        on_transfer=None,
    ) -> None:
        self.app_name = app_name
        self.app_version = app_version
        norm_mode = str(auth_mode or "none").strip().lower()
        self.auth_mode = norm_mode if norm_mode in _VALID_AUTH_MODES else "none"
        self.token = str(token or "").strip() or secrets.token_urlsafe(6)[:8]
        self.username = str(username or "fbc").strip()
        self.password = str(password or "")
        if self.auth_mode == "basic" and not self.password:
            logger.warning(
                "LAN-сервер: выбран режим basic с пустым паролем — автопереключение на режим token."
            )
            self.auth_mode = "token"
        self.lan_only = bool(lan_only)
        self._convert_context_provider = convert_context_provider
        self.inpx_index = inpx_index
        self.inpx_path = str(inpx_path or "").strip()
        self.inpx_books_dir = str(inpx_books_dir or "").strip()
        self.user_state_store = user_state_store
        self.online_catalog_index = online_catalog_index
        self._local_folder_sources: list = list(local_folder_sources or [])
        self._local_sources_by_id: dict[str, object] = {
            str(getattr(src, "source_id", "")): src
            for src in self._local_folder_sources
            if str(getattr(src, "source_id", "")).strip()
        }
        self.opds_enabled = bool(opds_enabled)
        self.kosync_enabled = bool(kosync_enabled)
        self.opds_page_size = max(5, min(200, int(opds_page_size or OPDS_PAGE_SIZE)))
        self._on_transfer = on_transfer

        self._lock = threading.RLock()
        self._books: list[LanQueueBook] = []
        self._books_by_id: dict[str, LanQueueBook] = {}
        self._server: _QuietThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._cache: _LanConversionCache | None = None
        self._cover_cache = _OpdsCoverCache()
        self._local_cover_cache: dict[int, tuple[bytes | None, str | None]] = {}
        self._auth_failures: dict[str, collections.deque[float]] = {}
        self._auth_blocked_until: dict[str, float] = {}
        self._port: int = 0
        self._bind_host: str = "0.0.0.0"

    @property
    def is_running(self) -> bool:
        return self._server is not None and self._thread is not None and self._thread.is_alive()

    @property
    def port(self) -> int:
        return self._port

    @property
    def has_inpx(self) -> bool:
        return bool(
            self.opds_enabled
            and self.inpx_index is not None
            and self.inpx_path
            and os.path.isfile(self.inpx_index.db_path)
        )

    @property
    def has_local_folders(self) -> bool:
        return bool(
            self.opds_enabled
            and self.online_catalog_index is not None
            and self._local_sources_by_id
            and os.path.isfile(self.online_catalog_index.db_path)
        )

    def get_local_folder_sources(self) -> list:
        return list(self._local_folder_sources)

    def get_local_folder_source(self, source_id: str):
        return self._local_sources_by_id.get(str(source_id or ""))

    def _is_local_path_within_source(self, source_id: str, local_path: str) -> bool:
        src = self.get_local_folder_source(source_id)
        if src is None:
            return False
        root_dir = str(getattr(src, "custom_dir", "") or "").strip()
        if not root_dir or not local_path:
            return False
        try:
            real_root = os.path.realpath(root_dir)
            real_target = os.path.realpath(local_path)
            return os.path.commonpath([real_root, real_target]) == real_root
        except (OSError, ValueError):
            return False

    def get_local_folders_summary(self) -> tuple[int, int]:
        if not self.has_local_folders:
            return 0, 0
        from core.online_libraries.models import MEDIA_TYPE_COMIC, MEDIA_TYPE_TEXT

        total = 0
        for src in self._local_folder_sources:
            sid = str(getattr(src, "source_id", "") or "")
            if sid:
                try:
                    mtypes = tuple(getattr(src, "include_media_types", ()) or (MEDIA_TYPE_TEXT, MEDIA_TYPE_COMIC))
                    total += int(self.online_catalog_index.get_counts(sid, media_types=mtypes).get("total", 0))
                except Exception:
                    pass
        return len(self._local_folder_sources), total

    def get_inpx_summary(self) -> tuple[str, int]:
        if not self.has_inpx:
            return "", 0
        meta = self.inpx_index.get_meta() or {}
        name = str(meta.get("collection_name") or os.path.splitext(os.path.basename(self.inpx_path))[0])
        try:
            total = int(meta.get("total_books") or 0)
        except (TypeError, ValueError):
            total = 0
        return name, total

    def url_prefix(self) -> str:
        if self.auth_mode == "token":
            return f"/s/{self.token}"
        return ""

    def build_base_url(self, host_ip: str) -> str:
        prefix = self.url_prefix()
        return f"http://{host_ip}:{self._port}{prefix}/"

    def build_opds_url(self, host_ip: str) -> str:
        prefix = self.url_prefix()
        return f"http://{host_ip}:{self._port}{prefix}/opds"

    def build_kosync_url(self, host_ip: str) -> str:
        prefix = self.url_prefix()
        return f"http://{host_ip}:{self._port}{prefix}/kosync"

    def update_queue_snapshot(self, books: list[LanQueueBook]) -> None:
        clean = list(books or [])
        with self._lock:
            self._books = clean
            self._books_by_id = {b.item_id: b for b in clean}

    def get_queue_snapshot(self) -> list[LanQueueBook]:
        with self._lock:
            return list(self._books)

    def get_book(self, item_id: str) -> LanQueueBook | None:
        with self._lock:
            return self._books_by_id.get(str(item_id or ""))

    def start(
        self,
        *,
        bind_host: str = "0.0.0.0",
        port: int = DEFAULT_LAN_PORT,
        fallback_random_port: bool = True,
    ) -> int:
        if self.is_running:
            return self._port
        self._bind_host = str(bind_host or "0.0.0.0")
        if self._bind_host in ("0.0.0.0", "::", ""):
            logger.warning(
                "LAN-сервер привязывается ко всем сетевым интерфейсам (%s); используйте lan_only=True или авторизацию.",
                self._bind_host or "0.0.0.0",
            )
        req_port = int(port or 0)
        if not (0 <= req_port <= 65535):
            req_port = DEFAULT_LAN_PORT

        self._cache = _LanConversionCache()
        try:
            try:
                srv = _QuietThreadingHTTPServer((self._bind_host, req_port), _LanRequestHandler, self)
            except OSError:
                if not fallback_random_port or req_port == 0:
                    raise
                srv = _QuietThreadingHTTPServer((self._bind_host, 0), _LanRequestHandler, self)
        except Exception:
            self._cache.cleanup()
            self._cache = None
            raise

        self._server = srv
        self._port = int(srv.server_address[1])
        self._thread = threading.Thread(
            target=srv.serve_forever,
            kwargs={"poll_interval": 0.25},
            name="FbcLanServer",
            daemon=True,
        )
        self._thread.start()
        logger.info(
            "LAN-сервер запущен на %s:%d (auth=%s, lan_only=%s)",
            self._bind_host,
            self._port,
            self.auth_mode,
            self.lan_only,
        )
        return self._port

    def stop(self, timeout: float = 3.0) -> None:
        cache = self._cache
        self._cache = None
        if cache is not None:
            cache.cancel_event.set()

        srv = self._server
        th = self._thread
        self._server = None
        self._thread = None
        self._port = 0

        if srv is not None:
            try:
                srv.shutdown()
            except Exception:
                pass
            try:
                srv.server_close()
            except Exception:
                pass
        if th is not None and th.is_alive():
            th.join(timeout=timeout)
        if cache is not None:
            cache.cleanup()
        self._cover_cache.clear()
        with self._lock:
            self._local_cover_cache.clear()
        logger.info("LAN-сервер остановлен")

    def _is_auth_rate_limited(self, client_ip: str) -> int:
        """Возвращает оставшиеся секунды блокировки IP при превышении лимита ошибок авторизации (0 если нет)."""
        if not client_ip:
            return 0
        now = time.monotonic()
        with self._lock:
            until = self._auth_blocked_until.get(client_ip, 0.0)
            if until > now:
                return max(1, int(until - now) + 1)
            if until:
                self._auth_blocked_until.pop(client_ip, None)
        return 0

    def _record_auth_failure(self, client_ip: str) -> int:
        """Фиксирует неудачную попытку авторизации и при превышении лимита блокирует IP."""
        if not client_ip:
            return 0
        now = time.monotonic()
        cutoff = now - AUTH_RATE_LIMIT_WINDOW_SEC
        with self._lock:
            dq = self._auth_failures.get(client_ip)
            if dq is None:
                if len(self._auth_failures) >= 256:
                    self._auth_failures.clear()
                dq = collections.deque()
                self._auth_failures[client_ip] = dq
            while dq and dq[0] < cutoff:
                dq.popleft()
            dq.append(now)
            if len(dq) >= AUTH_RATE_LIMIT_MAX_FAILS:
                self._auth_blocked_until[client_ip] = now + AUTH_RATE_LIMIT_BLOCK_SEC
                dq.clear()
                logger.warning("LAN-сервер: превышен лимит ошибок авторизации с %s (блокировка на %ds)", client_ip, int(AUTH_RATE_LIMIT_BLOCK_SEC))
                return int(AUTH_RATE_LIMIT_BLOCK_SEC)
        return 0

    def _clear_auth_failures(self, client_ip: str) -> None:
        if not client_ip:
            return
        with self._lock:
            self._auth_failures.pop(client_ip, None)
            self._auth_blocked_until.pop(client_ip, None)

    def _check_basic_auth(self, auth_header: str) -> bool:
        if not self.password:
            return False
        if not auth_header or not auth_header.startswith("Basic "):
            return False
        try:
            decoded = base64.b64decode(auth_header[6:].strip()).decode("utf-8")
        except Exception:
            return False
        if ":" not in decoded:
            return False
        user, pwd = decoded.split(":", 1)
        return hmac.compare_digest(user, self.username) and hmac.compare_digest(pwd, self.password)

    def _emit_transfer(self, *, client_ip: str, user_agent: str, filename: str, mode: str, size_bytes: int) -> None:
        cb = self._on_transfer
        if cb is None:
            return
        try:
            cb({
                "timestamp": time.strftime("%H:%M:%S"),
                "client_ip": client_ip,
                "client_label": detect_client_label(user_agent),
                "filename": filename,
                "mode": mode,
                "size_bytes": int(size_bytes),
            })
        except Exception as e:
            logger.debug("Ошибка callback on_transfer: %s", e)

    def _can_convert_on_the_fly(self) -> bool:
        if self._convert_context_provider is None:
            return False
        try:
            ctx = self._convert_context_provider()
        except Exception:
            return False
        fbc_cmd = str((ctx or {}).get("fbc_cmd") or "")
        return bool(fbc_cmd and os.path.isfile(fbc_cmd))

    def _convert_book_on_the_fly(self, book: LanQueueBook) -> str:
        if self._cache is None or self._convert_context_provider is None:
            raise RuntimeError("Конвертация на лету недоступна.")
        ctx = self._convert_context_provider() or {}
        fbc_cmd = str(ctx.get("fbc_cmd") or "")
        fbc_config = str(ctx.get("fbc_config") or "")
        base_dir = str(ctx.get("base_dir") or "")
        title_style_params = dict(ctx.get("title_style_params") or {})
        selected_format = str(book.target_format or ctx.get("selected_format") or "epub3")
        compression = ctx.get("compression")
        no_cover = bool(ctx.get("no_cover", False))
        image_color_profile = str(ctx.get("image_color_profile") or "none")
        jpeg_quality = int(ctx.get("jpeg_quality", 95) or 95)
        image_color_profile_custom = ctx.get("image_color_profile_custom")
        if not fbc_cmd or not os.path.isfile(fbc_cmd):
            raise RuntimeError("Бинарник fb2cng не найден.")

        snap = book.book_snapshot or {}
        cleaned_path = str(snap.get("cleaned_xml_path") or "")
        active_src = cleaned_path if (cleaned_path and os.path.isfile(cleaned_path)) else str(book.source_path or "")
        src_sig = ""
        if active_src and os.path.isfile(active_src):
            try:
                st = os.stat(active_src)
                src_sig = f"{active_src}:{st.st_mtime_ns}:{st.st_size}"
            except OSError:
                src_sig = active_src
        content_sig = hashlib.sha256(
            repr((
                snap.get("meta") or {},
                bool(snap.get("cover_modified", False)),
                len(snap.get("cover_bytes") or b""),
                bool(snap.get("content_modified", False)),
                src_sig,
            )).encode("utf-8")
        ).hexdigest()[:12]
        cache_key = (
            f"{book.item_id}:{selected_format}:{book.target_filename}:"
            f"{int(bool(no_cover))}:{image_color_profile}:{content_sig}"
        )

        def _do_convert(dest_dir: str, cancel_event: threading.Event) -> str:
            created = convert_book_file(
                fbc_cmd,
                fbc_config,
                base_dir,
                book.book_snapshot,
                dest_dir,
                selected_format,
                title_style_params,
                compression=compression,
                cancel_event=cancel_event,
                debug=False,
                no_cover=no_cover,
                image_color_profile=image_color_profile,
                jpeg_quality=jpeg_quality,
                image_color_profile_custom=image_color_profile_custom,
            )
            if not created:
                raise RuntimeError("Конвертер не вернул выходной файл.")
            return created[0]

        return self._cache.get_or_convert(cache_key, _do_convert)

    def _get_selected_convert_format(self) -> str:
        if self._convert_context_provider is None:
            return ""
        try:
            ctx = self._convert_context_provider() or {}
            return str(ctx.get("selected_format") or "").strip().lower()
        except Exception:
            return ""

    def _convert_inpx_book_on_the_fly(self, book_row: dict, fmt: str) -> str:
        if self._cache is None or self._convert_context_provider is None:
            raise RuntimeError("Конвертация на лету недоступна.")
        src = resolve_book_source(self.inpx_path, book_row, books_dir=self.inpx_books_dir)
        if not src or not os.path.isfile(src["path"]):
            raise FileNotFoundError("Исходный файл книги не найден.")

        ctx = self._convert_context_provider() or {}
        fbc_cmd = str(ctx.get("fbc_cmd") or "")
        fbc_config = str(ctx.get("fbc_config") or "")
        base_dir = str(ctx.get("base_dir") or "")
        title_style_params = dict(ctx.get("title_style_params") or {})
        compression = ctx.get("compression")
        no_cover = bool(ctx.get("no_cover", False))
        image_color_profile = str(ctx.get("image_color_profile") or "none")
        jpeg_quality = int(ctx.get("jpeg_quality", 95) or 95)
        image_color_profile_custom = ctx.get("image_color_profile_custom")
        if not fbc_cmd or not os.path.isfile(fbc_cmd):
            raise RuntimeError("Бинарник fb2cng не найден.")

        meta_policy = normalize_library_metadata_policy(
            ctx.get("library_metadata_policy", DEFAULT_LIBRARY_METADATA_POLICY)
        )
        xml_bytes = load_book_xml(src["path"], src["archive_entry"])
        file_meta = parse_metadata(xml_bytes) if xml_bytes else {}
        library_meta = src.get("library_meta") or build_inpx_library_meta(book_row)
        merged_meta = merge_library_metadata(file_meta, library_meta, policy=meta_policy)
        book_snapshot = {
            "path": src["path"],
            "archive_entry": src["archive_entry"],
            "display_name": str(merged_meta.get("title") or book_row.get("title") or book_row.get("file") or ""),
            "source_format": str(book_row.get("ext") or "fb2").lower(),
            "meta": merged_meta,
            "orig_meta": copy_meta_dict(file_meta) if file_meta else None,
            "cover_bytes": None,
            "cover_mime": None,
            "cover_modified": False,
        }
        bid = int(book_row.get("id") or 0)
        cache_key = f"inpx:{bid}:{fmt}:{meta_policy}:{int(bool(no_cover))}:{image_color_profile}"

        def _do_convert(dest_dir: str, cancel_event: threading.Event) -> str:
            created = convert_book_file(
                fbc_cmd,
                fbc_config,
                base_dir,
                book_snapshot,
                dest_dir,
                fmt,
                title_style_params,
                compression=compression,
                cancel_event=cancel_event,
                debug=False,
                no_cover=no_cover,
                image_color_profile=image_color_profile,
                jpeg_quality=jpeg_quality,
                image_color_profile_custom=image_color_profile_custom,
            )
            if not created:
                raise RuntimeError("Конвертер не вернул выходной файл.")
            return created[0]

        return self._cache.get_or_convert(cache_key, _do_convert)

    def _get_local_book_cover(self, rowid: int, book) -> tuple[bytes | None, str | None]:
        local_path = str(getattr(book, "local_path", "") or "")
        if not self._is_local_path_within_source(getattr(book, "source_id", ""), local_path):
            return None, None
        with self._lock:
            if rowid in self._local_cover_cache:
                return self._local_cover_cache[rowid]
        if not local_path or not os.path.isfile(local_path):
            return None, None
        try:
            from core.online_libraries import extract_local_file_preview

            preview = extract_local_file_preview(local_path, str(getattr(book, "local_format", "") or ""))
            cov_bytes = preview.get("cover_bytes")
            cov_mime = preview.get("cover_mime") or ("image/jpeg" if cov_bytes else None)
        except Exception as e:
            logger.debug("Ошибка извлечения обложки локальной книги %s: %s", rowid, e)
            cov_bytes, cov_mime = None, None
        with self._lock:
            if len(self._local_cover_cache) >= MAX_OPDS_COVER_CACHE:
                oldest = next(iter(self._local_cover_cache))
                self._local_cover_cache.pop(oldest, None)
            self._local_cover_cache[rowid] = (cov_bytes, cov_mime)
        return cov_bytes, cov_mime

    def _convert_local_book_on_the_fly(self, rowid: int, book, fmt: str) -> str:
        if self._cache is None or self._convert_context_provider is None:
            raise RuntimeError("Конвертация на лету недоступна.")
        local_path = str(getattr(book, "local_path", "") or "")
        if not self._is_local_path_within_source(getattr(book, "source_id", ""), local_path):
            raise PermissionError("Путь локальной книги выходит за пределы каталога библиотеки.")
        if not local_path or not os.path.isfile(local_path):
            raise FileNotFoundError("Исходный файл книги не найден.")

        ctx = self._convert_context_provider() or {}
        fbc_cmd = str(ctx.get("fbc_cmd") or "")
        fbc_config = str(ctx.get("fbc_config") or "")
        base_dir = str(ctx.get("base_dir") or "")
        title_style_params = dict(ctx.get("title_style_params") or {})
        compression = ctx.get("compression")
        no_cover = bool(ctx.get("no_cover", False))
        image_color_profile = str(ctx.get("image_color_profile") or "none")
        jpeg_quality = int(ctx.get("jpeg_quality", 95) or 95)
        image_color_profile_custom = ctx.get("image_color_profile_custom")
        if not fbc_cmd or not os.path.isfile(fbc_cmd):
            raise RuntimeError("Бинарник fb2cng не найден.")

        xml_bytes = load_book_xml(local_path, None)
        file_meta = parse_metadata(xml_bytes) if xml_bytes else {}
        book_snapshot = {
            "path": local_path,
            "archive_entry": None,
            "display_name": str(file_meta.get("title") or getattr(book, "title", "") or os.path.basename(local_path)),
            "source_format": str(getattr(book, "local_format", "") or "fb2").lower(),
            "meta": file_meta,
            "orig_meta": copy_meta_dict(file_meta) if file_meta else None,
            "cover_bytes": None,
            "cover_mime": None,
            "cover_modified": False,
        }
        try:
            st = os.stat(local_path)
            sig = f"{st.st_mtime_ns}:{st.st_size}"
        except OSError:
            sig = ""
        cache_key = f"local:{rowid}:{fmt}:{int(bool(no_cover))}:{image_color_profile}:{sig}"

        def _do_convert(dest_dir: str, cancel_event: threading.Event) -> str:
            created = convert_book_file(
                fbc_cmd,
                fbc_config,
                base_dir,
                book_snapshot,
                dest_dir,
                fmt,
                title_style_params,
                compression=compression,
                cancel_event=cancel_event,
                debug=False,
                no_cover=no_cover,
                image_color_profile=image_color_profile,
                jpeg_quality=jpeg_quality,
                image_color_profile_custom=image_color_profile_custom,
            )
            if not created:
                raise RuntimeError("Конвертер не вернул выходной файл.")
            return created[0]

        return self._cache.get_or_convert(cache_key, _do_convert)

    def _get_user_state_books_by_libid_keys(self, book_keys) -> list[dict]:
        rows: list[dict] = []
        if self.has_inpx:
            libids = [k[5:] for k in book_keys if isinstance(k, str) and k.startswith("inpx:") and len(k) > 5]
            if libids:
                by_lid = self.inpx_index.get_books_by_libids(libids)
                rows.extend(by_lid.values())
        if self.has_local_folders:
            lib_keys = [k for k in book_keys if isinstance(k, str) and k.startswith("lib:")]
            if lib_keys:
                pairs = self.online_catalog_index.get_books_by_tracker_keys(
                    lib_keys,
                    allowed_source_ids=list(self._local_sources_by_id.keys()),
                )
                for rowid, book in pairs:
                    rows.append({
                        "_local_rowid": rowid,
                        "_remote_book": book,
                        "author": book.author_display,
                        "title": book.title,
                    })
        rows.sort(key=lambda r: (str(r.get("author") or "").lower(), str(r.get("title") or "").lower()))
        return rows

    def render_queue_html(self) -> bytes:
        """Формирует лёгкую HTML-страницу с очередью конвертера (оптимизирована для браузеров e-ink)."""
        return _render_queue_html(
            self.get_queue_snapshot(),
            app_name=self.app_name,
            prefix=self.url_prefix(),
            can_convert=self._can_convert_on_the_fly(),
            opds_enabled=self.opds_enabled,
        )
