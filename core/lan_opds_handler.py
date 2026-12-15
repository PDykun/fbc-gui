"""Обработчик OPDS 1.2 + OpenSearch 1.1 эндпоинтов для встроенного LAN-сервера.

Чистый Python-модуль без зависимостей от PyQt6.
"""

from __future__ import annotations

import os
import urllib.parse
import zipfile
from http import HTTPStatus
from typing import TYPE_CHECKING

from core.fb2_processor import ConversionCancelledError
from core.i18n import tr
from core.inpx_library import resolve_book_source
from core.lan_http_utils import _OPDS_CONVERT_FORMATS, MAX_ARCHIVE_BOOK_BYTES, guess_ebook_mime, sanitize_cover_mime
from core.logger import get_logger
from core.opds_feed import (
    MIME_ACQ,
    MIME_NAV,
    MIME_OPENSEARCH,
    render_alphabet_feed,
    render_inpx_acquisition_feed,
    render_navigation_feed,
    render_opensearch_xml,
    render_queue_acquisition_feed,
    render_root_feed,
)
from core.zip_security import read_zip_entry_streaming

if TYPE_CHECKING:
    from core.lan_server import LanDeliveryServer

logger = get_logger("lan_server")


class _LanOpdsHandlerMixin:
    """Миксин HTTP-обработчика для маршрутов /opds/* поверх INPX-библиотеки, очереди и полок."""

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
        items: list[dict] = []
        has_next = False
        if q_text:
            if owner.has_inpx:
                res = owner.inpx_index.search(q_text, limit=page_size, offset=offset)
                items = list(res["items"])
                has_next = (offset + len(items)) < int(res.get("total") or 0)
            if not items and owner.has_local_folders:
                local_sids = [str(getattr(s, "source_id", "")) for s in owner.get_local_folder_sources()]
                local_res = owner.online_catalog_index.search_across_sources_with_rowids(
                    local_sids,
                    q_text,
                    limit=page_size,
                    offset=offset,
                )
                local_rows = list(local_res.get("items") or [])
                local_total = int(local_res.get("total") or 0)
                items = [
                    {"_local_rowid": rid, "_remote_book": bk, "author": bk.author_display, "title": bk.title}
                    for rid, bk in local_rows
                ]
                has_next = (offset + len(items)) < local_total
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
            body = render_alphabet_feed(
                prefix,
                section="authors",
                title=tr("lan_server.opds_section_authors"),
                app_name=owner.app_name,
            )
            self._send_bytes(
                HTTPStatus.OK,
                body,
                MIME_NAV,
                extra_headers={"Cache-Control": "private, max-age=300"},
                head_only=head_only,
            )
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
            body = render_alphabet_feed(
                prefix,
                section="series",
                title=tr("lan_server.opds_section_series"),
                app_name=owner.app_name,
            )
            self._send_bytes(
                HTTPStatus.OK,
                body,
                MIME_NAV,
                extra_headers={"Cache-Control": "private, max-age=300"},
                head_only=head_only,
            )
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
        cov_bytes, cov_mime = owner._cover_cache.get_cover(bid, owner.inpx_path, book_row, books_dir=owner.inpx_books_dir)
        if not cov_bytes:
            self._send_error_text(HTTPStatus.NOT_FOUND, "No cover", head_only=head_only)
            return
        self._send_bytes(
            HTTPStatus.OK,
            cov_bytes,
            sanitize_cover_mime(cov_mime),
            extra_headers={"Cache-Control": "private, max-age=3600"},
            head_only=head_only,
        )

    def _opds_handle_book_download(self, owner: LanDeliveryServer, bid: int, fmt: str, head_only: bool) -> None:
        book_row = owner.inpx_index.get_book_by_id(bid)
        if book_row is None:
            self._send_error_text(HTTPStatus.NOT_FOUND, "Book not found", head_only=head_only)
            return
        native_ext = str(book_row.get("ext") or "fb2").strip().lstrip(".").lower() or "fb2"
        if fmt in (native_ext, "source") or (fmt == "fb2" and native_ext not in _OPDS_CONVERT_FORMATS):
            src = resolve_book_source(owner.inpx_path, book_row, books_dir=owner.inpx_books_dir)
            if not src or not os.path.isfile(src["path"]):
                self._send_error_text(HTTPStatus.NOT_FOUND, "Source book file not found", head_only=head_only)
                return
            raw_title = str(book_row.get("title") or "").strip().replace("/", "_").replace("\\", "_")
            ext = native_ext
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
                    self._send_error_text(
                        HTTPStatus.INTERNAL_SERVER_ERROR,
                        "Failed to read archive entry",
                        head_only=head_only,
                    )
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

    def _opds_handle_local_folders(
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
        if not owner.has_local_folders:
            self._send_error_text(HTTPStatus.NOT_FOUND, "Local folder libraries not configured", head_only=head_only)
            return True

        if opds_segments == ["local"]:
            from core.online_libraries.models import MEDIA_TYPE_COMIC, MEDIA_TYPE_TEXT

            nav_items = []
            for src in owner.get_local_folder_sources():
                sid = str(getattr(src, "source_id", "") or "")
                if not sid:
                    continue
                mtypes = tuple(getattr(src, "include_media_types", ()) or (MEDIA_TYPE_TEXT, MEDIA_TYPE_COMIC))
                cnt = int(owner.online_catalog_index.get_counts(sid, media_types=mtypes).get("total", 0))
                nav_items.append({
                    "id": f"urn:fbc-gui:opds:local:{sid}",
                    "title": str(getattr(src, "name", "") or sid),
                    "href": f"{prefix}/opds/local/{urllib.parse.quote(sid, safe='')}",
                    "link_type": MIME_ACQ,
                    "summary": tr("lan_server.web_books_count", count=cnt),
                })
            body = render_navigation_feed(
                prefix,
                feed_id="urn:fbc-gui:opds:local",
                title=tr("lan_server.opds_section_local_folders"),
                items=nav_items,
                self_href=f"{prefix}/opds/local",
                app_name=owner.app_name,
            )
            self._send_bytes(HTTPStatus.OK, body, MIME_NAV, extra_headers={"Cache-Control": "no-store"}, head_only=head_only)
            return True

        if len(opds_segments) == 3 and opds_segments[1] == "cover" and opds_segments[2].isdigit():
            rowid = int(opds_segments[2])
            book = owner.online_catalog_index.get_book_by_rowid(rowid)
            if book is None or owner.get_local_folder_source(book.source_id) is None:
                self._send_error_text(HTTPStatus.NOT_FOUND, "Book not found", head_only=head_only)
                return True
            local_path = str(getattr(book, "local_path", "") or "")
            if not owner._is_local_path_within_source(book.source_id, local_path):
                self._send_error_text(HTTPStatus.FORBIDDEN, "Path outside library root", head_only=head_only)
                return True
            cov_bytes, cov_mime = owner._get_local_book_cover(rowid, book)
            if not cov_bytes:
                self._send_error_text(HTTPStatus.NOT_FOUND, "No cover", head_only=head_only)
                return True
            self._send_bytes(
                HTTPStatus.OK,
                cov_bytes,
                sanitize_cover_mime(cov_mime),
                extra_headers={"Cache-Control": "private, max-age=3600"},
                head_only=head_only,
            )
            return True

        if len(opds_segments) == 4 and opds_segments[1] == "book" and opds_segments[2].isdigit():
            rowid = int(opds_segments[2])
            fmt = opds_segments[3].strip().lower()
            book = owner.online_catalog_index.get_book_by_rowid(rowid)
            if book is None or owner.get_local_folder_source(book.source_id) is None:
                self._send_error_text(HTTPStatus.NOT_FOUND, "Book not found", head_only=head_only)
                return True
            local_path = str(getattr(book, "local_path", "") or "")
            if not owner._is_local_path_within_source(book.source_id, local_path):
                self._send_error_text(HTTPStatus.FORBIDDEN, "Path outside library root", head_only=head_only)
                return True
            if not local_path or not os.path.isfile(local_path):
                self._send_error_text(HTTPStatus.NOT_FOUND, "Source book file not found", head_only=head_only)
                return True
            native_ext = str(getattr(book, "local_format", "") or "").strip().lstrip(".").lower()
            if not native_ext:
                _, ext_raw = os.path.splitext(local_path)
                native_ext = ext_raw.lstrip(".").lower() or "fb2"
            if fmt in (native_ext, "source"):
                dl_name = os.path.basename(local_path)
                self._stream_file(local_path, dl_name, head_only=head_only, mode="opds")
                return True
            if fmt in _OPDS_CONVERT_FORMATS and native_ext not in ("cbz", "cbr", "pdf"):
                try:
                    out_path = owner._convert_local_book_on_the_fly(rowid, book, fmt)
                except PermissionError:
                    self._send_error_text(HTTPStatus.FORBIDDEN, "Path outside library root", head_only=head_only)
                    return True
                except FileNotFoundError:
                    self._send_error_text(HTTPStatus.NOT_FOUND, "Source book file not found", head_only=head_only)
                    return True
                except ConversionCancelledError:
                    self._send_error_text(HTTPStatus.SERVICE_UNAVAILABLE, "Server is stopping", head_only=head_only)
                    return True
                except Exception as e:
                    logger.warning("Ошибка on-the-fly конвертации OPDS для локальной книги %s: %s", rowid, e)
                    self._send_error_text(HTTPStatus.INTERNAL_SERVER_ERROR, "Conversion failed", head_only=head_only)
                    return True
                self._stream_file(out_path, os.path.basename(out_path), head_only=head_only, mode="opds_convert")
                return True
            self._send_error_text(HTTPStatus.BAD_REQUEST, "Unsupported OPDS format", head_only=head_only)
            return True

        if len(opds_segments) == 2:
            source_id = opds_segments[1]
            src = owner.get_local_folder_source(source_id)
            if src is None:
                self._send_error_text(HTTPStatus.NOT_FOUND, "Local folder not found", head_only=head_only)
                return True
            local_res = owner.online_catalog_index.search_with_rowids(
                source_id,
                limit=page_size,
                offset=offset,
            )
            local_rows = list(local_res.get("items") or [])
            total = int(local_res.get("total") or 0)
            items = [
                {"_local_rowid": rid, "_remote_book": bk, "author": bk.author_display, "title": bk.title}
                for rid, bk in local_rows
            ]
            has_next = (offset + len(items)) < total
            qsid = urllib.parse.quote(source_id, safe="")
            base = f"{prefix}/opds/local/{qsid}"
            body = render_inpx_acquisition_feed(
                prefix,
                feed_id=f"urn:fbc-gui:opds:local:{qsid}:p{page}",
                title=str(getattr(src, "name", "") or source_id),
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
            local_folders_cnt, local_books_cnt = owner.get_local_folders_summary()
            has_user_state = bool((owner.has_inpx or owner.has_local_folders) and owner.user_state_store is not None)
            body = render_root_feed(
                prefix,
                app_name=owner.app_name,
                has_inpx=owner.has_inpx,
                collection_name=col_name,
                total_inpx_books=total_books,
                queue_count=len(owner.get_queue_snapshot()),
                has_user_state=has_user_state,
                has_local_folders=owner.has_local_folders,
                local_folder_count=local_folders_cnt,
                total_local_folder_books=local_books_cnt,
            )
            self._send_bytes(HTTPStatus.OK, body, MIME_NAV, extra_headers={"Cache-Control": "no-store"}, head_only=head_only)
            return

        if opds_segments == ["opensearch.xml"]:
            body = render_opensearch_xml(prefix, app_name=owner.app_name)
            self._send_bytes(
                HTTPStatus.OK,
                body,
                MIME_OPENSEARCH,
                extra_headers={"Cache-Control": "private, max-age=300"},
                head_only=head_only,
            )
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

        head = opds_segments[0]
        if head == "local" and self._opds_handle_local_folders(
            owner, opds_segments, prefix, page, page_size, offset, conv_fmt, can_convert, head_only
        ):
            return
        if opds_segments == ["search"] and (owner.has_inpx or owner.has_local_folders):
            self._opds_handle_search(owner, prefix, qs, page, page_size, offset, conv_fmt, can_convert, head_only)
            return
        if head == "shelves" and (owner.has_inpx or owner.has_local_folders) and self._opds_handle_shelves(
            owner, opds_segments, prefix, page, page_size, offset, conv_fmt, can_convert, head_only
        ):
            return

        if not owner.has_inpx:
            self._send_error_text(HTTPStatus.NOT_FOUND, "INPX library not configured", head_only=head_only)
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
        if len(opds_segments) == 2 and head == "cover" and opds_segments[1].isdigit():
            self._opds_handle_cover(owner, int(opds_segments[1]), head_only)
            return
        if len(opds_segments) == 3 and head == "book" and opds_segments[1].isdigit():
            self._opds_handle_book_download(owner, int(opds_segments[1]), opds_segments[2].strip().lower(), head_only)
            return

        self._send_error_text(HTTPStatus.NOT_FOUND, "OPDS endpoint not found", head_only=head_only)
