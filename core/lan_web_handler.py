"""HTTP-обработчик запросов для встроенного Wi-Fi / LAN-сервера доставки книг."""

from __future__ import annotations

import hmac
import os
import urllib.parse
import zipfile
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler
from typing import TYPE_CHECKING

from core.fb2_processor import ConversionCancelledError
from core.fs_utils import split_ebook_ext
from core.lan_http_utils import (
    MAX_ARCHIVE_BOOK_BYTES,
    SOCKET_TIMEOUT_SEC,
    STREAM_CHUNK_BYTES,
    build_content_disposition,
    guess_ebook_mime,
    is_allowed_lan_client,
    parse_byte_range,
    sanitize_cover_mime,
)
from core.lan_kosync_handler import _LanKosyncHandlerMixin
from core.lan_opds_handler import _LanOpdsHandlerMixin
from core.logger import get_logger, redact_url_credentials
from core.zip_security import read_zip_entry_streaming

if TYPE_CHECKING:
    from core.lan_server import LanDeliveryServer

logger = get_logger("lan_server")


class _LanRequestHandler(_LanKosyncHandlerMixin, _LanOpdsHandlerMixin, BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = SOCKET_TIMEOUT_SEC

    def log_message(self, format: str, *args) -> None:
        # Не засоряем stderr; пишем компактно в debug-лог приложения с маскировкой токенов
        try:
            msg = format % args if args else str(format)
        except Exception:
            msg = f"{format} {args}"
        logger.debug("LAN HTTP %s: %s", self.address_string(), redact_url_credentials(msg))

    def _owner(self) -> LanDeliveryServer:
        return self.server.owner  # type: ignore[attr-defined]

    def _send_security_headers(self, *, is_html: bool = False) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if is_html:
            self.send_header(
                "Content-Security-Policy",
                "default-src 'none'; style-src 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none';",
            )
        else:
            self.send_header(
                "Content-Security-Policy",
                "default-src 'none'; sandbox; frame-ancestors 'none';",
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

    def _send_error_text(
        self,
        status: int,
        message: str,
        *,
        extra_headers: dict[str, str] | None = None,
        head_only: bool = False,
    ) -> None:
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

        if owner.auth_mode in ("basic", "token"):
            retry_after = owner._is_auth_rate_limited(client_ip)
            if retry_after > 0:
                self._send_error_text(
                    HTTPStatus.TOO_MANY_REQUESTS,
                    "Too Many Requests",
                    extra_headers={"Retry-After": str(retry_after)},
                    head_only=head_only,
                )
                return None

        if owner.auth_mode == "basic":
            # KOSync-клиенты KOReader передают x-auth-user / x-auth-key вместо Basic Auth
            if raw_path == "/kosync" or raw_path.startswith("/kosync/"):
                return raw_path
            auth_hdr = self.headers.get("Authorization", "")
            if not owner._check_basic_auth(auth_hdr):
                if auth_hdr:
                    retry_after = owner._record_auth_failure(client_ip)
                    if retry_after > 0:
                        self._send_error_text(
                            HTTPStatus.TOO_MANY_REQUESTS,
                            "Too Many Requests",
                            extra_headers={"Retry-After": str(retry_after)},
                            head_only=head_only,
                        )
                        return None
                self._send_error_text(
                    HTTPStatus.UNAUTHORIZED,
                    "Authentication required",
                    extra_headers={"WWW-Authenticate": f'Basic realm="{owner.app_name}", charset="UTF-8"'},
                    head_only=head_only,
                )
                return None
            owner._clear_auth_failures(client_ip)
            return raw_path

        if owner.auth_mode == "token":
            parts = raw_path.split("/")
            # Ожидаем /s/<token> или /s/<token>/...
            if len(parts) < 3 or parts[1] != "s" or not hmac.compare_digest(parts[2], owner.token):
                retry_after = owner._record_auth_failure(client_ip)
                if retry_after > 0:
                    self._send_error_text(
                        HTTPStatus.TOO_MANY_REQUESTS,
                        "Too Many Requests",
                        extra_headers={"Retry-After": str(retry_after)},
                        head_only=head_only,
                    )
                    return None
                self._send_error_text(HTTPStatus.FORBIDDEN, "Forbidden: invalid session token", head_only=head_only)
                return None
            owner._clear_auth_failures(client_ip)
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

    def _handle_request(self, *, method: str = "GET", head_only: bool = False) -> None:
        parsed_url = urllib.parse.urlsplit(self.path)
        rel_path = self._authorize_and_strip_prefix(parsed_url.path, head_only=head_only)
        if rel_path is None:
            return

        owner = self._owner()
        segments = [urllib.parse.unquote(seg) for seg in rel_path.strip("/").split("/") if seg]
        if segments and segments[0] == "kosync":
            self._handle_kosync_request(segments[1:], method=method, head_only=head_only)
            return

        if method not in ("GET", "HEAD"):
            self._send_error_text(HTTPStatus.METHOD_NOT_ALLOWED, "Method Not Allowed")
            return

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
                mime = sanitize_cover_mime(book.cover_mime)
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
                        raw_base = os.path.basename(
                            (book.archive_entry or book.source_path or f"{book.item_id}.fb2").replace("\\", "/")
                        )
                        stem, _ = split_ebook_ext(raw_base)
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
                            self._send_error_text(
                                HTTPStatus.INTERNAL_SERVER_ERROR,
                                "Failed to read archive entry",
                                head_only=head_only,
                            )
                        return
                    self._stream_file(book.source_path, os.path.basename(book.source_path), head_only=head_only, mode="source")
                    return

                if mode == "convert":
                    if (book.source_format or "").upper() == "CBZ":
                        if book.source_path and os.path.isfile(book.source_path):
                            self._stream_file(
                                book.source_path,
                                os.path.basename(book.source_path),
                                head_only=head_only,
                                mode="source",
                            )
                            return
                        self._send_error_text(HTTPStatus.NOT_FOUND, "Source file not found", head_only=head_only)
                        return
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

    def do_GET(self) -> None:
        self._handle_request(method="GET", head_only=False)

    def do_HEAD(self) -> None:
        self._handle_request(method="HEAD", head_only=True)

    def do_PUT(self) -> None:
        self._handle_request(method="PUT", head_only=False)

    def do_POST(self) -> None:
        self._handle_request(method="POST", head_only=False)
