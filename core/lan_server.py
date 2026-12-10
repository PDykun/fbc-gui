"""Встроенный одноразовый Wi-Fi / LAN HTTP-сервер для беспроводной доставки книг из очереди конвертера.

Работает полностью средствами стандартной библиотеки Python (`http.server.ThreadingHTTPServer`),
без сторонних веб-фреймворков и без доступа к живым структурам UI из фоновых потоков.
"""

from __future__ import annotations

import base64
import collections
import dataclasses
import hashlib
import hmac
import html
import ipaddress
import os
import re
import secrets
import shutil
import socket
import tempfile
import threading
import time
import urllib.parse
import zipfile
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from core.fb2_processor import (
    DEFAULT_LIBRARY_METADATA_POLICY,
    ConversionCancelledError,
    convert_book_file,
    copy_meta_dict,
    extract_cover_from_fb2,
    load_book_xml,
    merge_library_metadata,
    normalize_library_metadata_policy,
    parse_metadata,
)
from core.fs_utils import format_bytes_human
from core.i18n import tr
from core.inpx_library import build_inpx_library_meta, resolve_book_source
from core.logger import get_logger
from core.opds_feed import (
    MIME_ACQ,
    MIME_NAV,
    MIME_OPENSEARCH,
    OPDS_PAGE_SIZE,
    render_alphabet_feed,
    render_inpx_acquisition_feed,
    render_navigation_feed,
    render_opensearch_xml,
    render_queue_acquisition_feed,
    render_root_feed,
)
from core.zip_security import read_zip_entry_streaming

logger = get_logger("lan_server")

DEFAULT_LAN_PORT = 8787
MAX_CONCURRENT_CONVERSIONS = 2
MAX_CACHE_FILES = 50
MAX_CACHE_BYTES = 200 * 1024 * 1024  # 200 МБ
MAX_ARCHIVE_BOOK_BYTES = 128 * 1024 * 1024
MAX_OPDS_COVER_CACHE = 64
STREAM_CHUNK_BYTES = 65536
SOCKET_TIMEOUT_SEC = 15.0

_VALID_AUTH_MODES = ("none", "token", "basic")
_OPDS_CONVERT_FORMATS = frozenset({"epub2", "epub3", "kepub", "kepub3", "azw3", "kfx", "azw8", "pdf"})
_SAFE_ASCII_RE = re.compile(r"[^A-Za-z0-9._ -]+")


@dataclasses.dataclass(frozen=True)
class LanQueueBook:
    """Иммутабельный снимок книги из очереди конвертера для потокобезопасной отдачи по HTTP."""

    item_id: str
    title: str
    author: str
    series: str
    num: str
    source_format: str
    target_format: str
    target_filename: str
    ready_paths: tuple[str, ...]
    source_path: str
    archive_entry: str | None
    cover_bytes: bytes | None
    cover_mime: str | None
    book_snapshot: dict


def get_lan_ipv4_addresses() -> list[str]:
    """Возвращает упорядоченный список локальных IPv4-адресов хоста (сначала активный маршрут по умолчанию)."""
    found: list[str] = []

    def _add_if_usable(ip_str: str) -> None:
        clean = str(ip_str or "").strip()
        if not clean or clean in found:
            return
        try:
            addr = ipaddress.IPv4Address(clean)
        except ipaddress.AddressValueError:
            return
        if addr.is_loopback or addr.is_link_local or addr.is_unspecified or addr.is_multicast:
            return
        found.append(clean)

    # 1. Определяем основной исходящий интерфейс через UDP connect (пакеты в сеть не отправляются)
    for target in (("192.0.2.1", 80), ("10.255.255.254", 80), ("8.8.8.8", 80)):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.settimeout(0.2)
            sock.connect(target)
            _add_if_usable(sock.getsockname()[0])
            if found:
                break
        except OSError:
            pass
        finally:
            try:
                sock.close()
            except OSError:
                pass

    # 2. Дополнительные интерфейсы хоста (Ethernet / второй Wi-Fi / VLAN)
    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            sockaddr = info[4]
            if sockaddr:
                _add_if_usable(sockaddr[0])
    except OSError:
        pass

    return found or ["127.0.0.1"]


def is_allowed_lan_client(client_ip: str, *, lan_only: bool = True) -> bool:
    """Проверяет, допускается ли клиентский IP (при lan_only=True разрешены только private и loopback)."""
    clean = str(client_ip or "").strip()
    if not clean:
        return False
    try:
        addr = ipaddress.ip_address(clean)
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    if not lan_only:
        return not (addr.is_multicast or addr.is_unspecified)
    return bool(addr.is_private or addr.is_loopback)


def guess_ebook_mime(filename: str) -> str:
    """Возвращает корректный MIME-тип электронной книги с учётом составных расширений."""
    low = str(filename or "").strip().lower()
    if low.endswith(".kepub.epub") or low.endswith(".epub"):
        return "application/epub+zip"
    if low.endswith(".fb2.zip"):
        return "application/fb2+zip"
    if low.endswith(".fb2"):
        return "application/x-fictionbook+xml"
    if low.endswith(".azw3"):
        return "application/x-mobi8-ebook"
    if low.endswith(".mobi") or low.endswith(".prc") or low.endswith(".azw"):
        return "application/x-mobipocket-ebook"
    if low.endswith(".kfx") or low.endswith(".azw8"):
        return "application/vnd.amazon.ebook"
    if low.endswith(".pdf"):
        return "application/pdf"
    if low.endswith(".zip"):
        return "application/zip"
    return "application/octet-stream"


def build_content_disposition(filename: str) -> str:
    """Формирует заголовок Content-Disposition по RFC 5987 с ASCII-фолбэком и UTF-8 именем."""
    base = os.path.basename(str(filename or "book").replace("\\", "/")) or "book"
    base = base.replace("\r", "").replace("\n", "").replace('"', "'")
    ascii_fallback = _SAFE_ASCII_RE.sub("_", base).strip(" ._")
    if not ascii_fallback:
        _, ext = os.path.splitext(base)
        safe_ext = _SAFE_ASCII_RE.sub("", ext)
        ascii_fallback = f"book{safe_ext}"
    elif "." not in ascii_fallback and "." in base:
        _, ext = os.path.splitext(base)
        safe_ext = _SAFE_ASCII_RE.sub("", ext)
        ascii_fallback = f"{ascii_fallback}{safe_ext}"
    utf8_quoted = urllib.parse.quote(base, safe="")
    return f'attachment; filename="{ascii_fallback}"; filename*=UTF-8\'\'{utf8_quoted}'


def parse_byte_range(range_header: str, total_size: int) -> tuple[int, int] | None:
    """Разбирает заголовок HTTP Range вида 'bytes=0-1023', 'bytes=500-' или 'bytes=-200'.

    Возвращает кортеж (start, end) включительно либо None, если диапазон некорректен/неудовлетворим.
    """
    if total_size <= 0 or not range_header:
        return None
    raw = str(range_header).strip()
    if not raw.lower().startswith("bytes="):
        return None
    spec = raw[6:].strip()
    if not spec or "," in spec or "-" not in spec:
        return None
    start_s, end_s = spec.split("-", 1)
    start_s = start_s.strip()
    end_s = end_s.strip()
    try:
        if not start_s:
            # Суффиксный диапазон: bytes=-N
            suffix = int(end_s)
            if suffix <= 0:
                return None
            start = max(0, total_size - suffix)
            end = total_size - 1
            return start, end
        start = int(start_s)
        end = int(end_s) if end_s else total_size - 1
    except ValueError:
        return None
    if start < 0 or start >= total_size or end < start:
        return None
    return start, min(end, total_size - 1)


def detect_client_label(user_agent: str) -> str:
    """Определяет компактное название устройства-клиента по User-Agent для журнала передач."""
    ua = str(user_agent or "").lower()
    if "kindle" in ua or "silk" in ua:
        return "Kindle"
    if "kobo" in ua:
        return "Kobo"
    if "pocketbook" in ua:
        return "PocketBook"
    if "koreader" in ua:
        return "KOReader"
    if "onyx" in ua or "boox" in ua:
        return "Boox"
    if "ipad" in ua:
        return "iPad"
    if "iphone" in ua:
        return "iPhone"
    if "android" in ua:
        return "Android"
    if "macintosh" in ua or "windows" in ua or "linux" in ua:
        return "Browser"
    return "Device"


class _LanConversionCache:
    """Потокобезопасный LRU-кэш на диске для on-the-fly конвертации книг через fb2cng."""

    def __init__(
        self,
        *,
        max_files: int = MAX_CACHE_FILES,
        max_bytes: int = MAX_CACHE_BYTES,
        max_concurrency: int = MAX_CONCURRENT_CONVERSIONS,
    ) -> None:
        self._dir = tempfile.mkdtemp(prefix="fbc_lan_cache_")
        self._max_files = max(1, int(max_files))
        self._max_bytes = max(1024 * 1024, int(max_bytes))
        self._sem = threading.Semaphore(max(1, int(max_concurrency)))
        self._lock = threading.Lock()
        self._key_locks: dict[str, threading.Lock] = {}
        self._entries: collections.OrderedDict[str, tuple[str, int]] = collections.OrderedDict()
        self._total_bytes = 0
        self._cancel_event = threading.Event()

    @property
    def cache_dir(self) -> str:
        return self._dir

    @property
    def cancel_event(self) -> threading.Event:
        return self._cancel_event

    def _get_key_lock(self, key: str) -> threading.Lock:
        with self._lock:
            lk = self._key_locks.get(key)
            if lk is None:
                lk = threading.Lock()
                self._key_locks[key] = lk
            return lk

    def get_or_convert(self, cache_key: str, converter_fn) -> str:
        """Возвращает путь к готовому файлу из кэша или запускает конвертацию с защитой от дублирования."""
        if self._cancel_event.is_set():
            raise ConversionCancelledError("LAN server is stopping")

        with self._lock:
            hit = self._entries.get(cache_key)
            if hit is not None and os.path.isfile(hit[0]):
                self._entries.move_to_end(cache_key)
                return hit[0]

        key_lock = self._get_key_lock(cache_key)
        with key_lock:
            if self._cancel_event.is_set():
                raise ConversionCancelledError("LAN server is stopping")
            with self._lock:
                hit = self._entries.get(cache_key)
                if hit is not None and os.path.isfile(hit[0]):
                    self._entries.move_to_end(cache_key)
                    return hit[0]

            with self._sem:
                if self._cancel_event.is_set():
                    raise ConversionCancelledError("LAN server is stopping")
                key_subdir = os.path.join(self._dir, hashlib.sha256(cache_key.encode("utf-8")).hexdigest()[:16])
                os.makedirs(key_subdir, exist_ok=True)
                produced_path = converter_fn(key_subdir, self._cancel_event)
                if not produced_path or not os.path.isfile(produced_path):
                    raise RuntimeError("Конвертер не создал выходной файл.")
                size = os.path.getsize(produced_path)

            with self._lock:
                prev = self._entries.pop(cache_key, None)
                if prev is not None:
                    self._total_bytes = max(0, self._total_bytes - prev[1])
                self._entries[cache_key] = (produced_path, size)
                self._total_bytes += size
                self._evict_locked(keep_key=cache_key)
            return produced_path

    def _evict_locked(self, *, keep_key: str) -> None:
        while (len(self._entries) > self._max_files or self._total_bytes > self._max_bytes) and len(self._entries) > 1:
            oldest_key, (oldest_path, oldest_size) = next(iter(self._entries.items()))
            if oldest_key == keep_key:
                self._entries.move_to_end(oldest_key)
                continue
            self._entries.pop(oldest_key, None)
            self._total_bytes = max(0, self._total_bytes - oldest_size)
            parent = os.path.dirname(oldest_path)
            try:
                if os.path.isfile(oldest_path):
                    os.remove(oldest_path)
                if parent != self._dir and os.path.isdir(parent):
                    shutil.rmtree(parent, ignore_errors=True)
            except OSError:
                pass

    def cleanup(self) -> None:
        self._cancel_event.set()
        with self._lock:
            self._entries.clear()
            self._total_bytes = 0
        if self._dir and os.path.isdir(self._dir):
            shutil.rmtree(self._dir, ignore_errors=True)


class _QuietThreadingHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, server_address, handler_cls, owner: LanDeliveryServer):
        self.owner = owner
        super().__init__(server_address, handler_cls)

    def handle_error(self, request, client_address) -> None:
        # Подавляем шумные BrokenPipeError / ConnectionResetError от мобильных браузеров
        import sys

        exc = sys.exc_info()[1]
        if isinstance(exc, (BrokenPipeError, ConnectionResetError, TimeoutError)):
            logger.debug("Клиент %s закрыл соединение: %s", client_address, exc)
            return
        logger.debug("Ошибка обработки HTTP-запроса от %s: %s", client_address, exc)


class _OpdsCoverCache:
    """Потокобезопасный in-memory LRU-кэш обложек книг INPX для OPDS."""

    def __init__(self, *, max_items: int = MAX_OPDS_COVER_CACHE, max_concurrency: int = 2) -> None:
        self._max_items = max(1, int(max_items))
        self._sem = threading.Semaphore(max(1, int(max_concurrency)))
        self._lock = threading.Lock()
        self._entries: collections.OrderedDict[int, tuple[bytes | None, str | None]] = collections.OrderedDict()

    def get_cover(self, book_id: int, inpx_path: str, book_row: dict) -> tuple[bytes | None, str | None]:
        with self._lock:
            hit = self._entries.get(book_id)
            if hit is not None:
                self._entries.move_to_end(book_id)
                return hit

        cov_bytes: bytes | None = None
        cov_mime: str | None = None
        with self._sem:
            src = resolve_book_source(inpx_path, book_row)
            if src:
                try:
                    xml_bytes = load_book_xml(src["path"], src["archive_entry"])
                    if xml_bytes:
                        cov_bytes, cov_mime = extract_cover_from_fb2(xml_bytes)
                except Exception as e:
                    logger.debug("Не удалось извлечь обложку OPDS для book_id=%s: %s", book_id, e)

        with self._lock:
            self._entries[book_id] = (cov_bytes, cov_mime)
            self._entries.move_to_end(book_id)
            while len(self._entries) > self._max_items:
                self._entries.popitem(last=False)
        return cov_bytes, cov_mime

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()


class LanDeliveryServer:
    """Встроенный HTTP + мини-OPDS 1.2 сервер для беспроводной доставки очереди и INPX-библиотеки."""

    def __init__(
        self,
        *,
        app_name: str = "FBC GUI",
        app_version: str = "",
        auth_mode: str = "none",
        token: str = "",
        username: str = "fbc",
        password: str = "",
        lan_only: bool = True,
        convert_context_provider=None,
        inpx_index=None,
        inpx_path: str = "",
        user_state_store=None,
        opds_enabled: bool = True,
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
        self.lan_only = bool(lan_only)
        self._convert_context_provider = convert_context_provider
        self.inpx_index = inpx_index
        self.inpx_path = str(inpx_path or "").strip()
        self.user_state_store = user_state_store
        self.opds_enabled = bool(opds_enabled)
        self.opds_page_size = max(5, min(200, int(opds_page_size or OPDS_PAGE_SIZE)))
        self._on_transfer = on_transfer

        self._lock = threading.RLock()
        self._books: list[LanQueueBook] = []
        self._books_by_id: dict[str, LanQueueBook] = {}
        self._server: _QuietThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._cache: _LanConversionCache | None = None
        self._cover_cache = _OpdsCoverCache()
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
        self._thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.25}, name="FbcLanServer", daemon=True)
        self._thread.start()
        logger.info("LAN-сервер запущен на %s:%d (auth=%s, lan_only=%s)", self._bind_host, self._port, self.auth_mode, self.lan_only)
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
        logger.info("LAN-сервер остановлен")

    def _check_basic_auth(self, auth_header: str) -> bool:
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
        src = resolve_book_source(self.inpx_path, book_row)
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

    def _get_user_state_books_by_libid_keys(self, book_keys) -> list[dict]:
        if not self.has_inpx:
            return []
        libids = [k[5:] for k in book_keys if isinstance(k, str) and k.startswith("inpx:") and len(k) > 5]
        if not libids:
            return []
        by_lid = self.inpx_index.get_books_by_libids(libids)
        rows = list(by_lid.values())
        rows.sort(key=lambda r: (str(r.get("author") or "").lower(), str(r.get("title") or "").lower()))
        return rows

    def render_queue_html(self) -> bytes:
        """Формирует лёгкую HTML-страницу с очередью конвертера (оптимизирована для браузеров e-ink)."""
        books = self.get_queue_snapshot()
        prefix = self.url_prefix()
        can_convert = self._can_convert_on_the_fly()

        title_txt = html.escape(f"{self.app_name} — {tr('lan_server.web_title')}", quote=True)
        hdr_title = html.escape(tr("lan_server.web_heading"), quote=True)
        hdr_sub = html.escape(tr("lan_server.web_books_count", count=len(books)), quote=True)
        refresh_lbl = html.escape(tr("lan_server.web_btn_refresh"), quote=True)
        empty_lbl = html.escape(tr("lan_server.web_empty"), quote=True)

        cards: list[str] = []
        for book in books:
            safe_id = urllib.parse.quote(book.item_id, safe="")
            b_title = html.escape(book.title or book.target_filename or "Untitled", quote=True)
            b_author = html.escape(book.author or "", quote=True)
            ser_text = ""
            if book.series:
                ser_text = f"{book.series} #{book.num}" if book.num else book.series
            b_series = html.escape(ser_text, quote=True)

            if book.cover_bytes:
                cov_html = f'<img class="cov" src="{prefix}/queue/{safe_id}/cover" alt="" loading="lazy">'
            else:
                cov_html = '<div class="cov cov-empty">📖</div>'

            actions: list[str] = []
            valid_ready = [p for p in book.ready_paths if p and os.path.isfile(p)]
            if valid_ready:
                for idx, rp in enumerate(valid_ready):
                    ext_lbl = _extract_display_ext(rp)
                    try:
                        sz_txt = format_bytes_human(os.path.getsize(rp))
                    except OSError:
                        sz_txt = ""
                    btn_lbl = html.escape(
                        tr("lan_server.web_btn_download_ready", fmt=ext_lbl, size=sz_txt) if sz_txt else tr("lan_server.web_btn_download_fmt", fmt=ext_lbl),
                        quote=True,
                    )
                    actions.append(
                        f'<a class="btn btn-primary" href="{prefix}/queue/{safe_id}/download?mode=ready&amp;idx={idx}">{btn_lbl}</a>'
                    )
            elif can_convert:
                fmt_up = html.escape((book.target_format or "epub").upper(), quote=True)
                btn_lbl = html.escape(tr("lan_server.web_btn_convert_download", fmt=fmt_up), quote=True)
                actions.append(
                    f'<a class="btn btn-primary" href="{prefix}/queue/{safe_id}/download?mode=convert">{btn_lbl}</a>'
                )

            if book.source_path and os.path.isfile(book.source_path):
                src_ext = html.escape((book.source_format or "FB2").upper(), quote=True)
                src_lbl = html.escape(tr("lan_server.web_btn_download_source", fmt=src_ext), quote=True)
                cls = "btn btn-secondary" if actions else "btn btn-primary"
                actions.append(
                    f'<a class="{cls}" href="{prefix}/queue/{safe_id}/download?mode=source">{src_lbl}</a>'
                )

            meta_lines = []
            if b_author:
                meta_lines.append(f'<div class="author">{b_author}</div>')
            if b_series:
                meta_lines.append(f'<div class="series">{b_series}</div>')

            cards.append(
                '<article class="card">'
                f"{cov_html}"
                '<div class="info">'
                f'<div class="title">{b_title}</div>'
                f'{"".join(meta_lines)}'
                f'<div class="actions">{"".join(actions)}</div>'
                "</div>"
                "</article>"
            )

        body_content = "".join(cards) if cards else f'<div class="empty">{empty_lbl}</div>'
        page = (
            "<!DOCTYPE html>"
            '<html lang="ru"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            f"<title>{title_txt}</title>"
            "<style>"
            "body{font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;"
            "margin:0;padding:14px;background:#fff;color:#111;line-height:1.4;}"
            "header{display:flex;justify-content:space-between;align-items:center;"
            "border-bottom:2px solid #111;padding-bottom:10px;margin-bottom:14px;gap:10px;flex-wrap:wrap;}"
            "h1{font-size:20px;margin:0;}"
            ".sub{font-size:14px;color:#444;margin-top:2px;}"
            ".card{display:flex;gap:12px;border:1px solid #bbb;border-radius:8px;"
            "padding:10px;margin-bottom:10px;align-items:flex-start;}"
            ".cov{width:56px;height:80px;object-fit:cover;border:1px solid #ccc;border-radius:4px;flex-shrink:0;}"
            ".cov-empty{display:flex;align-items:center;justify-content:center;font-size:24px;background:#f3f3f3;}"
            ".info{flex:1;min-width:0;}"
            ".title{font-size:16px;font-weight:700;word-wrap:break-word;}"
            ".author{font-size:14px;color:#333;margin-top:2px;}"
            ".series{font-size:13px;color:#555;font-style:italic;margin-top:2px;}"
            ".actions{display:flex;flex-wrap:wrap;gap:8px;margin-top:10px;}"
            ".btn{display:inline-block;padding:8px 14px;border-radius:6px;text-decoration:none;"
            "font-size:14px;font-weight:600;border:2px solid #111;}"
            ".btn-primary{background:#111;color:#fff;}"
            ".btn-secondary{background:#fff;color:#111;}"
            ".empty{padding:28px 12px;text-align:center;color:#444;border:1px dashed #999;border-radius:8px;}"
            "</style></head><body>"
            "<header>"
            f'<div><h1>{hdr_title}</h1><div class="sub">{hdr_sub}</div></div>'
            '<div class="actions" style="margin-top:0;">'
            + (f'<a class="btn btn-secondary" href="{prefix}/opds">OPDS</a>' if self.opds_enabled else "")
            + f'<a class="btn btn-secondary" href="{prefix}/">{refresh_lbl}</a>'
            "</div>"
            "</header>"
            f"<main>{body_content}</main>"
            "</body></html>"
        )
        return page.encode("utf-8")


def _extract_display_ext(filepath: str) -> str:
    low = str(filepath or "").lower()
    if low.endswith(".kepub.epub"):
        return "KEPUB"
    if low.endswith(".fb2.zip"):
        return "FB2.ZIP"
    _, ext = os.path.splitext(filepath)
    return ext.lstrip(".").upper() or "BOOK"


class _LanRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = SOCKET_TIMEOUT_SEC

    def log_message(self, format: str, *args) -> None:
        # Не засоряем stderr; пишем компактно в debug-лог приложения
        logger.debug("LAN HTTP %s: " + format, self.address_string(), *args)

    def _owner(self) -> LanDeliveryServer:
        return self.server.owner  # type: ignore[attr-defined]

    def _send_security_headers(self, *, is_html: bool = False) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if is_html:
            self.send_header(
                "Content-Security-Policy",
                "default-src 'none'; style-src 'unsafe-inline'; img-src 'self' data:;",
            )

    def _send_bytes(
        self,
        status: int,
        body: bytes,
        content_type: str,
        *,
        is_html: bool = False,
        extra_headers: dict[str, str] | None = None,
        head_only: bool = False,
    ) -> None:
        self.send_response(status)
        self._send_security_headers(is_html=is_html)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        if not head_only and body:
            self.wfile.write(body)

    def _send_error_text(self, status: int, message: str, *, extra_headers: dict[str, str] | None = None, head_only: bool = False) -> None:
        self._send_bytes(
            status,
            message.encode("utf-8"),
            "text/plain; charset=utf-8",
            extra_headers=extra_headers,
            head_only=head_only,
        )

    def _authorize_and_strip_prefix(self, raw_path: str, *, head_only: bool = False) -> str | None:
        owner = self._owner()
        client_ip = self.client_address[0] if self.client_address else ""
        if not is_allowed_lan_client(client_ip, lan_only=owner.lan_only):
            self._send_error_text(HTTPStatus.FORBIDDEN, "Forbidden: LAN clients only", head_only=head_only)
            return None

        if owner.auth_mode == "basic":
            if not owner._check_basic_auth(self.headers.get("Authorization", "")):
                self._send_error_text(
                    HTTPStatus.UNAUTHORIZED,
                    "Authentication required",
                    extra_headers={"WWW-Authenticate": 'Basic realm="FBC GUI", charset="UTF-8"'},
                    head_only=head_only,
                )
                return None
            return raw_path

        if owner.auth_mode == "token":
            parts = raw_path.split("/")
            # Ожидаем /s/<token> или /s/<token>/...
            if len(parts) < 3 or parts[1] != "s" or not hmac.compare_digest(parts[2], owner.token):
                self._send_error_text(HTTPStatus.FORBIDDEN, "Forbidden: invalid session token", head_only=head_only)
                return None
            rest = "/" + "/".join(parts[3:])
            return rest or "/"

        return raw_path

    def _stream_file(
        self,
        filepath: str,
        download_name: str,
        *,
        head_only: bool = False,
        mode: str = "ready",
    ) -> None:
        if not filepath or not os.path.isfile(filepath):
            self._send_error_text(HTTPStatus.NOT_FOUND, "File not found", head_only=head_only)
            return
        total_size = os.path.getsize(filepath)
        mime = guess_ebook_mime(download_name)
        disp = build_content_disposition(download_name)
        range_hdr = self.headers.get("Range")

        start = 0
        end = total_size - 1
        status = HTTPStatus.OK
        if range_hdr:
            parsed = parse_byte_range(range_hdr, total_size)
            if parsed is None:
                self._send_error_text(
                    HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE,
                    "Range Not Satisfiable",
                    extra_headers={"Content-Range": f"bytes */{total_size}"},
                    head_only=head_only,
                )
                return
            start, end = parsed
            status = HTTPStatus.PARTIAL_CONTENT

        content_len = max(0, end - start + 1) if total_size > 0 else 0
        self.send_response(status)
        self._send_security_headers(is_html=False)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Disposition", disp)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(content_len))
        if status == HTTPStatus.PARTIAL_CONTENT:
            self.send_header("Content-Range", f"bytes {start}-{end}/{total_size}")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()

        if head_only:
            return

        sent = 0
        with open(filepath, "rb") as fh:
            if start > 0:
                fh.seek(start)
            remaining = content_len
            while remaining > 0:
                chunk = fh.read(min(STREAM_CHUNK_BYTES, remaining))
                if not chunk:
                    break
                self.wfile.write(chunk)
                sent += len(chunk)
                remaining -= len(chunk)

        if start == 0:
            self._owner()._emit_transfer(
                client_ip=self.client_address[0] if self.client_address else "",
                user_agent=self.headers.get("User-Agent", ""),
                filename=download_name,
                mode=mode,
                size_bytes=sent,
            )

    def _stream_bytes_download(
        self,
        data: bytes,
        download_name: str,
        *,
        head_only: bool = False,
        mode: str = "source",
    ) -> None:
        total_size = len(data)
        mime = guess_ebook_mime(download_name)
        disp = build_content_disposition(download_name)
        range_hdr = self.headers.get("Range")

        start = 0
        end = total_size - 1
        status = HTTPStatus.OK
        if range_hdr:
            parsed = parse_byte_range(range_hdr, total_size)
            if parsed is None:
                self._send_error_text(
                    HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE,
                    "Range Not Satisfiable",
                    extra_headers={"Content-Range": f"bytes */{total_size}"},
                    head_only=head_only,
                )
                return
            start, end = parsed
            status = HTTPStatus.PARTIAL_CONTENT

        slice_bytes = data[start : end + 1] if total_size > 0 else b""
        extra = {
            "Content-Disposition": disp,
            "Accept-Ranges": "bytes",
            "Cache-Control": "no-store",
        }
        if status == HTTPStatus.PARTIAL_CONTENT:
            extra["Content-Range"] = f"bytes {start}-{end}/{total_size}"
        self._send_bytes(status, slice_bytes, mime, extra_headers=extra, head_only=head_only)

        if not head_only and start == 0:
            self._owner()._emit_transfer(
                client_ip=self.client_address[0] if self.client_address else "",
                user_agent=self.headers.get("User-Agent", ""),
                filename=download_name,
                mode=mode,
                size_bytes=len(slice_bytes),
            )

    def _handle_request(self, *, head_only: bool = False) -> None:
        parsed_url = urllib.parse.urlsplit(self.path)
        rel_path = self._authorize_and_strip_prefix(parsed_url.path, head_only=head_only)
        if rel_path is None:
            return

        owner = self._owner()
        if rel_path in ("/", "/index.html"):
            body = owner.render_queue_html()
            self._send_bytes(
                HTTPStatus.OK,
                body,
                "text/html; charset=utf-8",
                is_html=True,
                extra_headers={"Cache-Control": "no-store"},
                head_only=head_only,
            )
            return

        segments = [urllib.parse.unquote(seg) for seg in rel_path.strip("/").split("/") if seg]
        if segments and segments[0] == "opds":
            if not owner.opds_enabled:
                self._send_error_text(HTTPStatus.NOT_FOUND, "OPDS disabled", head_only=head_only)
                return
            self._handle_opds_request(segments[1:], parsed_url.query, head_only=head_only)
            return

        # /queue/<item_id>/cover или /queue/<item_id>/download
        if len(segments) == 3 and segments[0] == "queue":
            item_id, action = segments[1], segments[2]
            book = owner.get_book(item_id)
            if book is None:
                self._send_error_text(HTTPStatus.NOT_FOUND, "Book not found", head_only=head_only)
                return

            if action == "cover":
                if not book.cover_bytes:
                    self._send_error_text(HTTPStatus.NOT_FOUND, "No cover", head_only=head_only)
                    return
                mime = book.cover_mime or "image/jpeg"
                self._send_bytes(
                    HTTPStatus.OK,
                    book.cover_bytes,
                    mime,
                    extra_headers={"Cache-Control": "private, max-age=300"},
                    head_only=head_only,
                )
                return

            if action == "download":
                qs = urllib.parse.parse_qs(parsed_url.query)
                mode = str((qs.get("mode") or ["ready"])[0]).strip().lower()
                if mode == "ready":
                    idx_raw = str((qs.get("idx") or ["0"])[0]).strip()
                    idx = int(idx_raw) if idx_raw.isdigit() else 0
                    valid_ready = [p for p in book.ready_paths if p and os.path.isfile(p)]
                    if not valid_ready or idx < 0 or idx >= len(valid_ready):
                        self._send_error_text(HTTPStatus.NOT_FOUND, "Converted file not found", head_only=head_only)
                        return
                    fp = valid_ready[idx]
                    self._stream_file(fp, os.path.basename(fp), head_only=head_only, mode="ready")
                    return

                if mode == "source":
                    cleaned_path = str((book.book_snapshot or {}).get("cleaned_xml_path") or "")
                    if cleaned_path and os.path.isfile(cleaned_path):
                        raw_base = os.path.basename((book.archive_entry or book.source_path or f"{book.item_id}.fb2").replace("\\", "/"))
                        stem = raw_base[:-8] if raw_base.lower().endswith(".fb2.zip") else os.path.splitext(raw_base)[0]
                        dl_name = f"{stem or 'book'}.fb2"
                        self._stream_file(cleaned_path, dl_name, head_only=head_only, mode="source")
                        return
                    if not book.source_path or not os.path.isfile(book.source_path):
                        self._send_error_text(HTTPStatus.NOT_FOUND, "Source file not found", head_only=head_only)
                        return
                    if book.archive_entry:
                        try:
                            with zipfile.ZipFile(book.source_path, "r") as zf:
                                info = zf.getinfo(book.archive_entry)
                                raw = read_zip_entry_streaming(zf, info, max_bytes=MAX_ARCHIVE_BOOK_BYTES)
                            dl_name = os.path.basename(book.archive_entry.replace("\\", "/")) or "book.fb2"
                            self._stream_bytes_download(raw, dl_name, head_only=head_only, mode="source")
                        except Exception as e:
                            logger.warning("Ошибка чтения архивной книги %s: %s", book.item_id, e)
                            self._send_error_text(HTTPStatus.INTERNAL_SERVER_ERROR, "Failed to read archive entry", head_only=head_only)
                        return
                    self._stream_file(book.source_path, os.path.basename(book.source_path), head_only=head_only, mode="source")
                    return

                if mode == "convert":
                    try:
                        out_path = owner._convert_book_on_the_fly(book)
                    except ConversionCancelledError:
                        self._send_error_text(HTTPStatus.SERVICE_UNAVAILABLE, "Server is stopping", head_only=head_only)
                        return
                    except Exception as e:
                        logger.warning("Ошибка on-the-fly конвертации для %s: %s", book.item_id, e)
                        self._send_error_text(HTTPStatus.INTERNAL_SERVER_ERROR, "Conversion failed", head_only=head_only)
                        return
                    self._stream_file(out_path, os.path.basename(out_path), head_only=head_only, mode="convert")
                    return

                self._send_error_text(HTTPStatus.BAD_REQUEST, "Unsupported download mode", head_only=head_only)
                return

        self._send_error_text(HTTPStatus.NOT_FOUND, "Not found", head_only=head_only)

    @staticmethod
    def _opds_page_href(base: str, pg: int, extra: dict[str, str] | None = None) -> str:
        params: dict[str, str] = dict(extra or {})
        if pg > 1:
            params["page"] = str(pg)
        if not params:
            return base
        return f"{base}?{urllib.parse.urlencode(params)}"

    def _opds_handle_search(
        self,
        owner: LanDeliveryServer,
        prefix: str,
        qs: dict[str, list[str]],
        page: int,
        page_size: int,
        offset: int,
        conv_fmt: str,
        can_convert: bool,
        head_only: bool,
    ) -> None:
        q_text = str((qs.get("q") or [""])[0]).strip()
        if q_text:
            res = owner.inpx_index.search(q_text, limit=page_size, offset=offset)
            items = res["items"]
            has_next = (offset + len(items)) < int(res.get("total") or 0)
        else:
            items = []
            has_next = False
        base = f"{prefix}/opds/search"
        extra = {"q": q_text} if q_text else {}
        body = render_inpx_acquisition_feed(
            prefix,
            feed_id=f"urn:fbc-gui:opds:search:{urllib.parse.quote(q_text, safe='')}:p{page}",
            title=tr("lan_server.opds_search_title", query=q_text) if q_text else tr("lan_server.opds_search_desc"),
            books=items,
            self_href=self._opds_page_href(base, page, extra),
            prev_href=self._opds_page_href(base, page - 1, extra) if page > 1 else "",
            next_href=self._opds_page_href(base, page + 1, extra) if has_next else "",
            convert_format=conv_fmt,
            can_convert=can_convert,
            app_name=owner.app_name,
        )
        self._send_bytes(HTTPStatus.OK, body, MIME_ACQ, extra_headers={"Cache-Control": "no-store"}, head_only=head_only)

    def _opds_handle_authors(
        self,
        owner: LanDeliveryServer,
        opds_segments: list[str],
        prefix: str,
        page: int,
        page_size: int,
        offset: int,
        conv_fmt: str,
        can_convert: bool,
        head_only: bool,
    ) -> bool:
        if opds_segments == ["authors"]:
            body = render_alphabet_feed(prefix, section="authors", title=tr("lan_server.opds_section_authors"), app_name=owner.app_name)
            self._send_bytes(HTTPStatus.OK, body, MIME_NAV, extra_headers={"Cache-Control": "private, max-age=300"}, head_only=head_only)
            return True

        if len(opds_segments) == 3 and opds_segments[1] == "letter":
            ch = opds_segments[2]
            rows = owner.inpx_index.list_authors(prefix=ch, limit=page_size + 1, offset=offset)
            has_next = len(rows) > page_size
            rows = rows[:page_size]
            qch = urllib.parse.quote(ch, safe="")
            base = f"{prefix}/opds/authors/letter/{qch}"
            nav_items = [
                {
                    "id": f"urn:fbc-gui:opds:author:{r['id']}",
                    "title": r["name"],
                    "href": f"{prefix}/opds/authors/{r['id']}",
                    "link_type": MIME_ACQ,
                    "summary": tr("lan_server.web_books_count", count=r["count"]),
                }
                for r in rows
            ]
            body = render_navigation_feed(
                prefix,
                feed_id=f"urn:fbc-gui:opds:authors:letter:{qch}:p{page}",
                title=f"{tr('lan_server.opds_section_authors')} — {ch}",
                items=nav_items,
                self_href=self._opds_page_href(base, page),
                prev_href=self._opds_page_href(base, page - 1) if page > 1 else "",
                next_href=self._opds_page_href(base, page + 1) if has_next else "",
                app_name=owner.app_name,
            )
            self._send_bytes(HTTPStatus.OK, body, MIME_NAV, extra_headers={"Cache-Control": "no-store"}, head_only=head_only)
            return True

        if len(opds_segments) == 2 and opds_segments[1].isdigit():
            aid = int(opds_segments[1])
            author_row = owner.inpx_index.get_author_by_id(aid)
            if author_row is None:
                self._send_error_text(HTTPStatus.NOT_FOUND, "Author not found", head_only=head_only)
                return True
            rows = owner.inpx_index.get_books_by_author(aid, limit=page_size + 1, offset=offset)
            has_next = len(rows) > page_size
            rows = rows[:page_size]
            base = f"{prefix}/opds/authors/{aid}"
            body = render_inpx_acquisition_feed(
                prefix,
                feed_id=f"urn:fbc-gui:opds:author:{aid}:p{page}",
                title=str(author_row["name"]),
                books=rows,
                self_href=self._opds_page_href(base, page),
                prev_href=self._opds_page_href(base, page - 1) if page > 1 else "",
                next_href=self._opds_page_href(base, page + 1) if has_next else "",
                convert_format=conv_fmt,
                can_convert=can_convert,
                app_name=owner.app_name,
            )
            self._send_bytes(HTTPStatus.OK, body, MIME_ACQ, extra_headers={"Cache-Control": "no-store"}, head_only=head_only)
            return True

        return False

    def _opds_handle_series(
        self,
        owner: LanDeliveryServer,
        opds_segments: list[str],
        prefix: str,
        qs: dict[str, list[str]],
        page: int,
        page_size: int,
        offset: int,
        conv_fmt: str,
        can_convert: bool,
        head_only: bool,
    ) -> bool:
        if opds_segments == ["series"]:
            body = render_alphabet_feed(prefix, section="series", title=tr("lan_server.opds_section_series"), app_name=owner.app_name)
            self._send_bytes(HTTPStatus.OK, body, MIME_NAV, extra_headers={"Cache-Control": "private, max-age=300"}, head_only=head_only)
            return True

        if len(opds_segments) == 3 and opds_segments[1] == "letter":
            ch = opds_segments[2]
            rows = owner.inpx_index.list_series(prefix=ch, limit=page_size + 1, offset=offset)
            has_next = len(rows) > page_size
            rows = rows[:page_size]
            qch = urllib.parse.quote(ch, safe="")
            base = f"{prefix}/opds/series/letter/{qch}"
            nav_items = [
                {
                    "id": f"urn:fbc-gui:opds:series:{urllib.parse.quote(r['name'], safe='')}",
                    "title": r["name"],
                    "href": f"{prefix}/opds/series/item?{urllib.parse.urlencode({'name': r['name']})}",
                    "link_type": MIME_ACQ,
                    "summary": tr("lan_server.web_books_count", count=r["count"]),
                }
                for r in rows
            ]
            body = render_navigation_feed(
                prefix,
                feed_id=f"urn:fbc-gui:opds:series:letter:{qch}:p{page}",
                title=f"{tr('lan_server.opds_section_series')} — {ch}",
                items=nav_items,
                self_href=self._opds_page_href(base, page),
                prev_href=self._opds_page_href(base, page - 1) if page > 1 else "",
                next_href=self._opds_page_href(base, page + 1) if has_next else "",
                app_name=owner.app_name,
            )
            self._send_bytes(HTTPStatus.OK, body, MIME_NAV, extra_headers={"Cache-Control": "no-store"}, head_only=head_only)
            return True

        if len(opds_segments) == 2 and opds_segments[1] == "item":
            series_name = str((qs.get("name") or [""])[0]).strip()
            if not series_name:
                self._send_error_text(HTTPStatus.BAD_REQUEST, "Missing series name", head_only=head_only)
                return True
            rows = owner.inpx_index.get_books_by_series(series_name, limit=page_size + 1, offset=offset)
            has_next = len(rows) > page_size
            rows = rows[:page_size]
            base = f"{prefix}/opds/series/item"
            extra = {"name": series_name}
            body = render_inpx_acquisition_feed(
                prefix,
                feed_id=f"urn:fbc-gui:opds:series:item:{urllib.parse.quote(series_name, safe='')}:p{page}",
                title=series_name,
                books=rows,
                self_href=self._opds_page_href(base, page, extra),
                prev_href=self._opds_page_href(base, page - 1, extra) if page > 1 else "",
                next_href=self._opds_page_href(base, page + 1, extra) if has_next else "",
                convert_format=conv_fmt,
                can_convert=can_convert,
                app_name=owner.app_name,
            )
            self._send_bytes(HTTPStatus.OK, body, MIME_ACQ, extra_headers={"Cache-Control": "no-store"}, head_only=head_only)
            return True

        return False

    def _opds_handle_genres(
        self,
        owner: LanDeliveryServer,
        opds_segments: list[str],
        prefix: str,
        page: int,
        page_size: int,
        offset: int,
        conv_fmt: str,
        can_convert: bool,
        head_only: bool,
    ) -> bool:
        if opds_segments == ["genres"]:
            rows = owner.inpx_index.list_genres()
            nav_items = []
            for r in rows:
                code = str(r["code"])
                g_key = f"genres.{code}"
                lbl = tr(g_key)
                if lbl == g_key:
                    lbl = code
                nav_items.append({
                    "id": f"urn:fbc-gui:opds:genre:{code}",
                    "title": lbl,
                    "href": f"{prefix}/opds/genres/{urllib.parse.quote(code, safe='')}",
                    "link_type": MIME_ACQ,
                    "summary": tr("lan_server.web_books_count", count=r["count"]),
                })
            nav_items.sort(key=lambda it: str(it["title"]).lower())
            body = render_navigation_feed(
                prefix,
                feed_id="urn:fbc-gui:opds:genres",
                title=tr("lan_server.opds_section_genres"),
                items=nav_items,
                self_href=f"{prefix}/opds/genres",
                app_name=owner.app_name,
            )
            self._send_bytes(HTTPStatus.OK, body, MIME_NAV, extra_headers={"Cache-Control": "no-store"}, head_only=head_only)
            return True

        if len(opds_segments) == 2:
            code = opds_segments[1]
            res = owner.inpx_index.get_books_by_genre(code, limit=page_size, offset=offset)
            items = res["items"]
            has_next = (offset + len(items)) < int(res.get("total") or 0)
            g_key = f"genres.{code}"
            lbl = tr(g_key)
            if lbl == g_key:
                lbl = code
            qcode = urllib.parse.quote(code, safe="")
            base = f"{prefix}/opds/genres/{qcode}"
            body = render_inpx_acquisition_feed(
                prefix,
                feed_id=f"urn:fbc-gui:opds:genre:{qcode}:p{page}",
                title=lbl,
                books=items,
                self_href=self._opds_page_href(base, page),
                prev_href=self._opds_page_href(base, page - 1) if page > 1 else "",
                next_href=self._opds_page_href(base, page + 1) if has_next else "",
                convert_format=conv_fmt,
                can_convert=can_convert,
                app_name=owner.app_name,
            )
            self._send_bytes(HTTPStatus.OK, body, MIME_ACQ, extra_headers={"Cache-Control": "no-store"}, head_only=head_only)
            return True

        return False

    def _opds_handle_shelves(
        self,
        owner: LanDeliveryServer,
        opds_segments: list[str],
        prefix: str,
        page: int,
        page_size: int,
        offset: int,
        conv_fmt: str,
        can_convert: bool,
        head_only: bool,
    ) -> bool:
        if opds_segments == ["shelves"]:
            if owner.user_state_store is None:
                self._send_error_text(HTTPStatus.NOT_FOUND, "Reading tracker unavailable", head_only=head_only)
                return True
            all_items = owner.user_state_store.get_all_items()
            st_counts: dict[str, int] = {"reading": 0, "want": 0, "read": 0}
            for it in all_items:
                if it.status in st_counts:
                    st_counts[it.status] += 1
            nav_items = [
                {
                    "id": f"urn:fbc-gui:opds:shelves:status:{st_code}",
                    "title": tr(lbl_key),
                    "href": f"{prefix}/opds/shelves/status/{st_code}",
                    "link_type": MIME_ACQ,
                    "summary": tr("lan_server.web_books_count", count=st_counts[st_code]),
                }
                for st_code, lbl_key in (
                    ("reading", "library.status_reading"),
                    ("want", "library.status_want"),
                    ("read", "library.status_read"),
                )
            ]
            for sh in owner.user_state_store.list_shelves():
                cnt = len(owner.user_state_store.get_books_on_shelf(sh.id))
                nav_items.append({
                    "id": f"urn:fbc-gui:opds:shelves:shelf:{sh.id}",
                    "title": sh.name,
                    "href": f"{prefix}/opds/shelves/shelf/{sh.id}",
                    "link_type": MIME_ACQ,
                    "summary": tr("lan_server.web_books_count", count=cnt),
                })
            body = render_navigation_feed(
                prefix,
                feed_id="urn:fbc-gui:opds:shelves",
                title=tr("lan_server.opds_section_shelves"),
                items=nav_items,
                self_href=f"{prefix}/opds/shelves",
                app_name=owner.app_name,
            )
            self._send_bytes(HTTPStatus.OK, body, MIME_NAV, extra_headers={"Cache-Control": "no-store"}, head_only=head_only)
            return True

        if len(opds_segments) == 3 and opds_segments[1] == "status":
            st = opds_segments[2]
            if owner.user_state_store is None or st not in ("reading", "want", "read", "dropped"):
                self._send_error_text(HTTPStatus.NOT_FOUND, "Shelf status not found", head_only=head_only)
                return True
            keys = [it.book_key for it in owner.user_state_store.get_all_items() if it.status == st]
            all_books = owner._get_user_state_books_by_libid_keys(keys)
            slice_books = all_books[offset : offset + page_size]
            has_next = (offset + len(slice_books)) < len(all_books)
            base = f"{prefix}/opds/shelves/status/{st}"
            body = render_inpx_acquisition_feed(
                prefix,
                feed_id=f"urn:fbc-gui:opds:shelves:status:{st}:p{page}",
                title=tr(f"library.status_{st}"),
                books=slice_books,
                self_href=self._opds_page_href(base, page),
                prev_href=self._opds_page_href(base, page - 1) if page > 1 else "",
                next_href=self._opds_page_href(base, page + 1) if has_next else "",
                convert_format=conv_fmt,
                can_convert=can_convert,
                app_name=owner.app_name,
            )
            self._send_bytes(HTTPStatus.OK, body, MIME_ACQ, extra_headers={"Cache-Control": "no-store"}, head_only=head_only)
            return True

        if len(opds_segments) == 3 and opds_segments[1] == "shelf" and opds_segments[2].isdigit():
            if owner.user_state_store is None:
                self._send_error_text(HTTPStatus.NOT_FOUND, "Reading tracker unavailable", head_only=head_only)
                return True
            sid = int(opds_segments[2])
            sh = owner.user_state_store.get_shelf(sid)
            if sh is None:
                self._send_error_text(HTTPStatus.NOT_FOUND, "Shelf not found", head_only=head_only)
                return True
            keys = owner.user_state_store.get_books_on_shelf(sid)
            all_books = owner._get_user_state_books_by_libid_keys(keys)
            slice_books = all_books[offset : offset + page_size]
            has_next = (offset + len(slice_books)) < len(all_books)
            base = f"{prefix}/opds/shelves/shelf/{sid}"
            body = render_inpx_acquisition_feed(
                prefix,
                feed_id=f"urn:fbc-gui:opds:shelves:shelf:{sid}:p{page}",
                title=sh.name,
                books=slice_books,
                self_href=self._opds_page_href(base, page),
                prev_href=self._opds_page_href(base, page - 1) if page > 1 else "",
                next_href=self._opds_page_href(base, page + 1) if has_next else "",
                convert_format=conv_fmt,
                can_convert=can_convert,
                app_name=owner.app_name,
            )
            self._send_bytes(HTTPStatus.OK, body, MIME_ACQ, extra_headers={"Cache-Control": "no-store"}, head_only=head_only)
            return True

        return False

    def _opds_handle_cover(self, owner: LanDeliveryServer, bid: int, head_only: bool) -> None:
        book_row = owner.inpx_index.get_book_by_id(bid)
        if book_row is None:
            self._send_error_text(HTTPStatus.NOT_FOUND, "Book not found", head_only=head_only)
            return
        cov_bytes, cov_mime = owner._cover_cache.get_cover(bid, owner.inpx_path, book_row)
        if not cov_bytes:
            self._send_error_text(HTTPStatus.NOT_FOUND, "No cover", head_only=head_only)
            return
        self._send_bytes(
            HTTPStatus.OK,
            cov_bytes,
            cov_mime or "image/jpeg",
            extra_headers={"Cache-Control": "private, max-age=3600"},
            head_only=head_only,
        )

    def _opds_handle_book_download(self, owner: LanDeliveryServer, bid: int, fmt: str, head_only: bool) -> None:
        book_row = owner.inpx_index.get_book_by_id(bid)
        if book_row is None:
            self._send_error_text(HTTPStatus.NOT_FOUND, "Book not found", head_only=head_only)
            return
        if fmt == "fb2":
            src = resolve_book_source(owner.inpx_path, book_row)
            if not src or not os.path.isfile(src["path"]):
                self._send_error_text(HTTPStatus.NOT_FOUND, "Source book file not found", head_only=head_only)
                return
            raw_title = str(book_row.get("title") or "").strip().replace("/", "_").replace("\\", "_")
            ext = str(book_row.get("ext") or "fb2").strip().lstrip(".") or "fb2"
            fallback_name = os.path.basename((src["archive_entry"] or src["path"]).replace("\\", "/"))
            dl_name = f"{raw_title}.{ext}" if raw_title else fallback_name
            if src["archive_entry"]:
                try:
                    with zipfile.ZipFile(src["path"], "r") as zf:
                        info = zf.getinfo(src["archive_entry"])
                        raw = read_zip_entry_streaming(zf, info, max_bytes=MAX_ARCHIVE_BOOK_BYTES)
                    self._stream_bytes_download(raw, dl_name, head_only=head_only, mode="opds")
                except Exception as e:
                    logger.warning("Ошибка чтения книги OPDS %s из архива: %s", bid, e)
                    self._send_error_text(HTTPStatus.INTERNAL_SERVER_ERROR, "Failed to read archive entry", head_only=head_only)
                return
            self._stream_file(src["path"], dl_name, head_only=head_only, mode="opds")
            return

        if fmt in _OPDS_CONVERT_FORMATS:
            try:
                out_path = owner._convert_inpx_book_on_the_fly(book_row, fmt)
            except FileNotFoundError:
                self._send_error_text(HTTPStatus.NOT_FOUND, "Source book file not found", head_only=head_only)
                return
            except ConversionCancelledError:
                self._send_error_text(HTTPStatus.SERVICE_UNAVAILABLE, "Server is stopping", head_only=head_only)
                return
            except Exception as e:
                logger.warning("Ошибка on-the-fly конвертации OPDS для %s: %s", bid, e)
                self._send_error_text(HTTPStatus.INTERNAL_SERVER_ERROR, "Conversion failed", head_only=head_only)
                return
            self._stream_file(out_path, os.path.basename(out_path), head_only=head_only, mode="opds_convert")
            return

        self._send_error_text(HTTPStatus.BAD_REQUEST, "Unsupported OPDS format", head_only=head_only)

    def _handle_opds_request(self, opds_segments: list[str], query_str: str, *, head_only: bool = False) -> None:
        owner = self._owner()
        prefix = owner.url_prefix()
        qs = urllib.parse.parse_qs(query_str)
        page_raw = str((qs.get("page") or ["1"])[0]).strip()
        page = max(1, int(page_raw)) if page_raw.isdigit() else 1
        page_size = owner.opds_page_size
        offset = (page - 1) * page_size
        can_convert = owner._can_convert_on_the_fly()
        conv_fmt = owner._get_selected_convert_format()

        if not opds_segments:
            col_name, total_books = owner.get_inpx_summary()
            has_user_state = bool(owner.has_inpx and owner.user_state_store is not None)
            body = render_root_feed(
                prefix,
                app_name=owner.app_name,
                has_inpx=owner.has_inpx,
                collection_name=col_name,
                total_inpx_books=total_books,
                queue_count=len(owner.get_queue_snapshot()),
                has_user_state=has_user_state,
            )
            self._send_bytes(HTTPStatus.OK, body, MIME_NAV, extra_headers={"Cache-Control": "no-store"}, head_only=head_only)
            return

        if opds_segments == ["opensearch.xml"]:
            body = render_opensearch_xml(prefix, app_name=owner.app_name)
            self._send_bytes(HTTPStatus.OK, body, MIME_OPENSEARCH, extra_headers={"Cache-Control": "private, max-age=300"}, head_only=head_only)
            return

        if opds_segments == ["queue"]:
            body = render_queue_acquisition_feed(
                prefix,
                owner.get_queue_snapshot(),
                can_convert=can_convert,
                app_name=owner.app_name,
                guess_mime_fn=guess_ebook_mime,
            )
            self._send_bytes(HTTPStatus.OK, body, MIME_ACQ, extra_headers={"Cache-Control": "no-store"}, head_only=head_only)
            return

        if not owner.has_inpx:
            self._send_error_text(HTTPStatus.NOT_FOUND, "INPX library not configured", head_only=head_only)
            return

        head = opds_segments[0]
        if opds_segments == ["search"]:
            self._opds_handle_search(owner, prefix, qs, page, page_size, offset, conv_fmt, can_convert, head_only)
            return
        if head == "authors" and self._opds_handle_authors(
            owner, opds_segments, prefix, page, page_size, offset, conv_fmt, can_convert, head_only
        ):
            return
        if head == "series" and self._opds_handle_series(
            owner, opds_segments, prefix, qs, page, page_size, offset, conv_fmt, can_convert, head_only
        ):
            return
        if head == "genres" and self._opds_handle_genres(
            owner, opds_segments, prefix, page, page_size, offset, conv_fmt, can_convert, head_only
        ):
            return
        if head == "shelves" and self._opds_handle_shelves(
            owner, opds_segments, prefix, page, page_size, offset, conv_fmt, can_convert, head_only
        ):
            return
        if len(opds_segments) == 2 and head == "cover" and opds_segments[1].isdigit():
            self._opds_handle_cover(owner, int(opds_segments[1]), head_only)
            return
        if len(opds_segments) == 3 and head == "book" and opds_segments[1].isdigit():
            self._opds_handle_book_download(owner, int(opds_segments[1]), opds_segments[2].strip().lower(), head_only)
            return

        self._send_error_text(HTTPStatus.NOT_FOUND, "OPDS endpoint not found", head_only=head_only)

    def do_GET(self) -> None:
        self._handle_request(head_only=False)

    def do_HEAD(self) -> None:
        self._handle_request(head_only=True)
