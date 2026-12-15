"""Утилиты, кэши и HTML-рендеринг веб-полки для встроенного LAN / OPDS сервера.

Чистый Python-модуль без зависимостей от PyQt6 (используется и в GUI, и в headless CLI).
"""

from __future__ import annotations

import collections
import dataclasses
import hashlib
import html
import ipaddress
import os
import re
import shutil
import socket
import tempfile
import threading
import urllib.parse

from core.fb2_processor import ConversionCancelledError, extract_cover_from_fb2, load_book_xml
from core.fs_utils import format_bytes_human
from core.i18n import tr
from core.inpx_library import resolve_book_source
from core.logger import get_logger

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
_SAFE_COVER_MIMES = frozenset({"image/jpeg", "image/png", "image/webp", "image/gif"})
_SAFE_ASCII_RE = re.compile(r"[^A-Za-z0-9._ -]+")


def sanitize_cover_mime(mime: str | None) -> str:
    """Нормализует MIME-тип обложки, разрешая только безопасные растровые форматы."""
    clean = str(mime or "").split(";", 1)[0].strip().lower()
    if not clean or clean == "image/jpg":
        return "image/jpeg"
    if clean in _SAFE_COVER_MIMES:
        return clean
    return "application/octet-stream"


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
    if low.endswith(".fb3.zip") or low.endswith(".fb3"):
        return "application/fb3+zip"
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
    if low.endswith(".cbz"):
        return "application/vnd.comicbook+zip"
    if low.endswith(".cbr"):
        return "application/vnd.comicbook-rar"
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


def _extract_display_ext(filepath: str) -> str:
    low = str(filepath or "").lower()
    if low.endswith(".kepub.epub"):
        return "KEPUB"
    if low.endswith(".fb2.zip"):
        return "FB2.ZIP"
    if low.endswith(".fb3.zip"):
        return "FB3.ZIP"
    _, ext = os.path.splitext(filepath)
    return ext.lstrip(".").upper() or "BOOK"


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
        self._closed = False

    @property
    def cache_dir(self) -> str:
        return self._dir

    @property
    def cancel_event(self) -> threading.Event:
        return self._cancel_event

    def _get_key_lock(self, key: str) -> threading.Lock:
        with self._lock:
            if self._closed:
                raise ConversionCancelledError("LAN server is stopping")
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
            if self._closed:
                raise ConversionCancelledError("LAN server is stopping")
            hit = self._entries.get(cache_key)
            if hit is not None and os.path.isfile(hit[0]):
                self._entries.move_to_end(cache_key)
                return hit[0]

        key_lock = self._get_key_lock(cache_key)
        with key_lock:
            if self._cancel_event.is_set():
                raise ConversionCancelledError("LAN server is stopping")
            with self._lock:
                if self._closed:
                    raise ConversionCancelledError("LAN server is stopping")
                hit = self._entries.get(cache_key)
                if hit is not None and os.path.isfile(hit[0]):
                    self._entries.move_to_end(cache_key)
                    return hit[0]

            with self._sem:
                with self._lock:
                    if self._closed or self._cancel_event.is_set():
                        raise ConversionCancelledError("LAN server is stopping")
                    key_subdir = os.path.join(self._dir, hashlib.sha256(cache_key.encode("utf-8")).hexdigest()[:16])
                    os.makedirs(key_subdir, exist_ok=True)
                produced_path = converter_fn(key_subdir, self._cancel_event)
                if not produced_path or not os.path.isfile(produced_path):
                    raise RuntimeError("Конвертер не создал выходной файл.")
                size = os.path.getsize(produced_path)

            with self._lock:
                if self._closed or self._cancel_event.is_set():
                    try:
                        if os.path.isdir(key_subdir):
                            shutil.rmtree(key_subdir, ignore_errors=True)
                        elif os.path.isfile(produced_path):
                            os.remove(produced_path)
                    except OSError:
                        pass
                    if self._dir and os.path.isdir(self._dir):
                        shutil.rmtree(self._dir, ignore_errors=True)
                    raise ConversionCancelledError("LAN server is stopping")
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
            old_lk = self._key_locks.get(oldest_key)
            if old_lk is not None and not old_lk.locked():
                self._key_locks.pop(oldest_key, None)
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
            self._closed = True
            self._entries.clear()
            self._key_locks.clear()
            self._total_bytes = 0
            cache_dir = self._dir
        if cache_dir and os.path.isdir(cache_dir):
            shutil.rmtree(cache_dir, ignore_errors=True)


class _OpdsCoverCache:
    """Потокобезопасный in-memory LRU-кэш обложек книг INPX для OPDS."""

    def __init__(self, *, max_items: int = MAX_OPDS_COVER_CACHE, max_concurrency: int = 2) -> None:
        self._max_items = max(1, int(max_items))
        self._sem = threading.Semaphore(max(1, int(max_concurrency)))
        self._lock = threading.Lock()
        self._entries: collections.OrderedDict[int, tuple[bytes | None, str | None]] = collections.OrderedDict()

    def get_cover(
        self,
        book_id: int,
        inpx_path: str,
        book_row: dict,
        *,
        books_dir: str = "",
    ) -> tuple[bytes | None, str | None]:
        with self._lock:
            hit = self._entries.get(book_id)
            if hit is not None:
                self._entries.move_to_end(book_id)
                return hit

        cov_bytes: bytes | None = None
        cov_mime: str | None = None
        with self._sem:
            src = resolve_book_source(inpx_path, book_row, books_dir=books_dir)
            if src:
                try:
                    ext = str(book_row.get("ext") or "").strip().lstrip(".").lower()
                    src_name = str(src.get("archive_entry") or src.get("path") or "").lower()
                    if ext == "fb3" or src_name.endswith(".fb3"):
                        import zipfile

                        from core.epub_xml_utils import _MAX_TOTAL_UNCOMPRESSED_BYTES
                        from core.fb3_importer import extract_fb3_metadata_and_cover
                        from core.zip_security import read_zip_entry_streaming

                        if src["archive_entry"] is None:
                            _meta, cov_bytes, cov_mime = extract_fb3_metadata_and_cover(src["path"])
                        else:
                            with zipfile.ZipFile(src["path"], "r") as zf:
                                raw_fb3 = read_zip_entry_streaming(
                                    zf,
                                    zf.getinfo(src["archive_entry"]),
                                    max_bytes=_MAX_TOTAL_UNCOMPRESSED_BYTES,
                                )
                            _meta, cov_bytes, cov_mime = extract_fb3_metadata_and_cover(
                                raw_fb3, source_name=src["archive_entry"]
                            )
                    else:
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


def render_queue_html(
    books: list[LanQueueBook],
    *,
    app_name: str,
    prefix: str,
    can_convert: bool,
    opds_enabled: bool,
) -> bytes:
    """Формирует лёгкую HTML-страницу с очередью конвертера (оптимизирована для браузеров e-ink)."""
    title_txt = html.escape(f"{app_name} — {tr('lan_server.web_title')}", quote=True)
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
                    tr("lan_server.web_btn_download_ready", fmt=ext_lbl, size=sz_txt)
                    if sz_txt
                    else tr("lan_server.web_btn_download_fmt", fmt=ext_lbl),
                    quote=True,
                )
                actions.append(
                    f'<a class="btn btn-primary" href="{prefix}/queue/{safe_id}/download?mode=ready&amp;idx={idx}">{btn_lbl}</a>'
                )
        elif can_convert and (book.source_format or "").upper() not in ("CBZ", "CBR"):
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
        + (f'<a class="btn btn-secondary" href="{prefix}/opds">OPDS</a>' if opds_enabled else "")
        + f'<a class="btn btn-secondary" href="{prefix}/">{refresh_lbl}</a>'
        "</div>"
        "</header>"
        f"<main>{body_content}</main>"
        "</body></html>"
    )
    return page.encode("utf-8")
