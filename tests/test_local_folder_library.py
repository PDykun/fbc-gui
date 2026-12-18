"""Unit and UI tests for Local Folder Library provider (books & comics)."""

from __future__ import annotations

import csv
import json
import os
import tempfile
import threading
import unittest
import xml.etree.ElementTree as ET
import zipfile
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QLabel,
    QLineEdit,
    QPushButton,
    QTextBrowser,
    QTreeWidget,
    QVBoxLayout,
    QWidget,
)

from core.i18n import LOCALE
from core.lan_server import LanDeliveryServer
from core.library_services import LibraryBackupService
from core.online_libraries import (
    AUTH_NONE,
    FILENAME_MODE_TEMPLATE,
    MEDIA_TYPE_COMIC,
    MEDIA_TYPE_TEXT,
    PROVIDER_AUTHOR_TODAY,
    PROVIDER_INPX,
    PROVIDER_INPX_7Z,
    PROVIDER_LITRES,
    PROVIDER_LOCAL_FOLDER,
    PROVIDER_OPDS,
    STORAGE_MODE_CUSTOM,
    LibrarySourceConfig,
    LocalFolderLibraryProvider,
    OnlineLibraryCatalogIndex,
    OnlineLibraryCredentials,
    RemoteBook,
    apply_local_book_edit_and_sync,
    classify_local_file_format,
    convert_local_cbr_to_cbz_and_sync,
    create_provider,
    delete_local_folder_books,
    extract_local_file_preview,
    load_local_book_for_edit,
    organize_local_folder_books,
)
from core.online_libraries.services import (
    build_online_book_details_html,
    can_write_back_local_book,
    describe_book_status,
    is_local_cbr_book,
    is_local_folder_source,
    make_online_book_key,
    make_online_book_tracker_row,
    parse_online_book_key,
    summarize_selected_books,
)
from core.user_state import UserStateStore
from tests.test_lan_server import _dispatch_http
from ui.controllers.online_library_controller import OnlineLibraryControllerMixin
from ui.dialogs.online_library_dialog import OnlineLibrarySourceDialog
from ui.pages.library_page import StarRatingWidget


def _make_valid_png_bytes() -> bytes:
    import struct
    import zlib

    def _chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", 2, 2, 8, 2, 0, 0, 0)
    raw = b"\x00" + b"\xff\x00\x00" * 2 + b"\x00" + b"\x00\xff\x00" * 2
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", zlib.compress(raw)) + _chunk(b"IEND", b"")


_TINY_PNG = _make_valid_png_bytes()


def _make_cbz(path: str, comic_info_xml: str | None = None, pages: int = 2) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        if comic_info_xml is not None:
            zf.writestr("ComicInfo.xml", comic_info_xml.encode("utf-8"))
        for idx in range(1, pages + 1):
            zf.writestr(f"{idx:03d}.png", _TINY_PNG)


def _make_fb2_bytes(title: str, first: str, last: str, series: str = "", num: str = "") -> bytes:
    seq = f'<sequence name="{series}" number="{num}"/>' if series else ""
    xml = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">'
        "<description><title-info>"
        "<genre>sf</genre>"
        f"<author><first-name>{first}</first-name><last-name>{last}</last-name></author>"
        f"<book-title>{title}</book-title>"
        "<lang>ru</lang>"
        f"{seq}"
        "</title-info></description>"
        "<body><section><p>Text</p></section></body>"
        "</FictionBook>"
    )
    return xml.encode("utf-8")


def _make_epub(path: str, title: str, author: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    container = (
        '<?xml version="1.0"?>'
        '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
        "<rootfiles>"
        '<rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>'
        "</rootfiles></container>"
    )
    opf = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0">'
        '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
        f"<dc:title>{title}</dc:title>"
        f"<dc:creator>{author}</dc:creator>"
        "<dc:language>en</dc:language>"
        "</metadata>"
        "<manifest><item id=\"c1\" href=\"c1.xhtml\" media-type=\"application/xhtml+xml\"/></manifest>"
        "<spine><itemref idref=\"c1\"/></spine>"
        "</package>"
    )
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip")
        zf.writestr("META-INF/container.xml", container)
        zf.writestr("OEBPS/content.opf", opf)
        zf.writestr("OEBPS/c1.xhtml", "<html xmlns='http://www.w3.org/1999/xhtml'><body><p>Hi</p></body></html>")


class TestLocalFolderLibraryCore(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name
        self.db_path = os.path.join(self.root, "_cache.sqlite")
        self.lib_dir = os.path.join(self.root, "MyLibrary")
        os.makedirs(self.lib_dir, exist_ok=True)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_config_defaults_and_roundtrip(self) -> None:
        src = LibrarySourceConfig.from_dict(
            {
                "source_id": "local_comics",
                "provider_type": PROVIDER_LOCAL_FOLDER,
                "name": "Комиксы",
                "custom_dir": self.lib_dir,
            }
        )
        self.assertEqual(src.provider_type, PROVIDER_LOCAL_FOLDER)
        self.assertEqual(src.auth_type, AUTH_NONE)
        self.assertEqual(src.storage_mode, STORAGE_MODE_CUSTOM)
        self.assertEqual(src.url, "")
        self.assertEqual(src.include_media_types, (MEDIA_TYPE_TEXT, MEDIA_TYPE_COMIC))
        self.assertTrue(is_local_folder_source(src))

        restored = LibrarySourceConfig.from_dict(src.to_dict())
        self.assertEqual(restored.custom_dir, self.lib_dir)
        self.assertEqual(restored.include_media_types, (MEDIA_TYPE_TEXT, MEDIA_TYPE_COMIC))

        provider = create_provider(src)
        self.assertIsInstance(provider, LocalFolderLibraryProvider)

    def test_classify_local_file_format(self) -> None:
        self.assertEqual(classify_local_file_format("book.fb2"), ("fb2", MEDIA_TYPE_TEXT))
        self.assertEqual(classify_local_file_format("book.fb2.zip"), ("fb2.zip", MEDIA_TYPE_TEXT))
        self.assertEqual(classify_local_file_format("book.fb3.zip"), ("fb3.zip", MEDIA_TYPE_TEXT))
        self.assertEqual(classify_local_file_format("book.EPUB"), ("epub", MEDIA_TYPE_TEXT))
        self.assertEqual(classify_local_file_format("issue.CBZ"), ("cbz", MEDIA_TYPE_COMIC))
        self.assertEqual(classify_local_file_format("issue.cbr"), ("cbr", MEDIA_TYPE_COMIC))
        self.assertEqual(classify_local_file_format("manga.pdf"), ("pdf", MEDIA_TYPE_COMIC))
        self.assertIsNone(classify_local_file_format(".hidden.cbz"))
        self.assertIsNone(classify_local_file_format("Thumbs.db"))
        self.assertIsNone(classify_local_file_format("notes.rtf"))

    def test_mixed_scan_check_session_and_incremental_rescan(self) -> None:
        # 1. CBZ with ComicInfo.xml
        _make_cbz(
            os.path.join(self.lib_dir, "Comics", "Watchmen_01.cbz"),
            comic_info_xml=(
                "<ComicInfo>"
                "<Title>At Midnight, All the Agents</Title>"
                "<Series>Watchmen</Series>"
                "<Number>1</Number>"
                "<Writer>Alan Moore</Writer>"
                "<Publisher>DC Comics</Publisher>"
                "<Year>1986</Year>"
                "<Genre>Superhero, Mystery</Genre>"
                "<LanguageISO>en</LanguageISO>"
                "</ComicInfo>"
            ),
            pages=3,
        )
        # 2. CBZ without ComicInfo.xml (filename fallback)
        _make_cbz(os.path.join(self.lib_dir, "Comics", "Spider-Man #005 (2023).cbz"), comic_info_xml=None, pages=2)
        # 3. ZIP-renamed CBR with ComicInfo.xml
        _make_cbz(
            os.path.join(self.lib_dir, "Comics", "Sandman_01.cbr"),
            comic_info_xml="<ComicInfo><Title>Sleep of the Just</Title><Series>The Sandman</Series><Number>1</Number><Writer>Neil Gaiman</Writer></ComicInfo>",
            pages=2,
        )
        # 4. Native RAR-header CBR (filename fallback, no unrar needed)
        with open(os.path.join(self.lib_dir, "Comics", "Berserk v01 (1990).cbr"), "wb") as fh:
            fh.write(b"Rar!\x1a\x07\x00dummy_rar_payload")
        # 5. FB2
        fb2_path = os.path.join(self.lib_dir, "Books", "dune.fb2")
        os.makedirs(os.path.dirname(fb2_path), exist_ok=True)
        with open(fb2_path, "wb") as fh:
            fh.write(_make_fb2_bytes("Дюна", "Фрэнк", "Герберт", "Хроники Дюны", "1"))
        # 6. FB2.ZIP
        with zipfile.ZipFile(os.path.join(self.lib_dir, "Books", "messiah.fb2.zip"), "w") as zf:
            zf.writestr("messiah.fb2", _make_fb2_bytes("Мессия Дюны", "Фрэнк", "Герберт", "Хроники Дюны", "2"))
        # 7. EPUB
        _make_epub(os.path.join(self.lib_dir, "Books", "foundation.epub"), "Foundation", "Isaac Asimov")
        # 8. TXT
        with open(os.path.join(self.lib_dir, "Books", "Ivan Petrov - Notes.txt"), "w", encoding="utf-8") as fh:
            fh.write("Hello world")
        # 9. Hidden & system files (must be ignored)
        os.makedirs(os.path.join(self.lib_dir, ".hidden"), exist_ok=True)
        with open(os.path.join(self.lib_dir, ".hidden", "secret.fb2"), "wb") as fh:
            fh.write(_make_fb2_bytes("Secret", "A", "B"))
        os.makedirs(os.path.join(self.lib_dir, "__MACOSX"), exist_ok=True)
        _make_cbz(os.path.join(self.lib_dir, "__MACOSX", "._ghost.cbz"))

        # 10. Symlink outside library root (must be ignored)
        outside = os.path.join(self.root, "outside.txt")
        with open(outside, "w", encoding="utf-8") as fh:
            fh.write("outside")
        try:
            os.symlink(outside, os.path.join(self.lib_dir, "link_outside.txt"))
        except (OSError, NotImplementedError):
            pass

        src = LibrarySourceConfig(
            source_id="local_mix",
            provider_type=PROVIDER_LOCAL_FOLDER,
            name="Домашняя папка",
            custom_dir=self.lib_dir,
            include_media_types=(MEDIA_TYPE_TEXT, MEDIA_TYPE_COMIC),
        )
        provider = LocalFolderLibraryProvider(src)

        ok, details = provider.check_session()
        self.assertTrue(ok)
        self.assertIn("(8)", details)

        books, sync_res = provider.sync_catalog()
        self.assertEqual(len(books), 8)
        self.assertEqual(sync_res.total_remote, 8)
        self.assertEqual(sync_res.skipped_media, 0)

        by_id = {b.remote_id: b for b in books}
        watchmen = by_id["Comics/Watchmen_01.cbz"]
        self.assertEqual(watchmen.title, "At Midnight, All the Agents")
        self.assertEqual(watchmen.series, "Watchmen")
        self.assertEqual(watchmen.series_index, "1")
        self.assertEqual(watchmen.authors, ("Alan Moore",))
        self.assertEqual(watchmen.media_type, MEDIA_TYPE_COMIC)
        self.assertEqual(watchmen.local_format, "cbz")
        self.assertTrue(watchmen.is_downloaded)
        extra = json.loads(watchmen.extra_json)
        self.assertEqual(extra["page_count"], 3)
        self.assertTrue(extra["has_comic_info"])

        sandman = by_id["Comics/Sandman_01.cbr"]
        self.assertEqual(sandman.title, "Sleep of the Just")
        self.assertEqual(sandman.series, "The Sandman")
        self.assertEqual(sandman.authors, ("Neil Gaiman",))

        dune = by_id["Books/dune.fb2"]
        self.assertEqual(dune.title, "Дюна")
        self.assertEqual(dune.series, "Хроники Дюны")
        self.assertEqual(dune.series_index, "1")
        self.assertEqual(dune.authors, ("Фрэнк Герберт",))

        foundation = by_id["Books/foundation.epub"]
        self.assertEqual(foundation.title, "Foundation")
        self.assertEqual(foundation.authors, ("Isaac Asimov",))

        # Status formatting for local folder
        st_key, st_params = describe_book_status(watchmen, allow_comics=True, local_folder=True)
        self.assertEqual(st_key, "online_lib.status_local_fmt_size")
        self.assertEqual(st_params["fmt"], "CBZ")

        # Save to SQLite FTS5 index & verify counts and search
        index = OnlineLibraryCatalogIndex(self.db_path)
        stats = index.upsert_books(src.source_id, books, prune_missing=True)
        self.assertEqual(stats["added"], 8)
        counts = index.get_media_counts(src.source_id, media_types=(MEDIA_TYPE_TEXT, MEDIA_TYPE_COMIC))
        self.assertEqual(counts["total"], 8)
        self.assertEqual(counts["books"], 4)
        self.assertEqual(counts["comics"], 4)

        search_res = index.search(src.source_id, "Watchmen", media_types=(MEDIA_TYPE_TEXT, MEDIA_TYPE_COMIC))
        self.assertEqual(search_res["total"], 1)
        self.assertEqual(search_res["items"][0].remote_id, "Comics/Watchmen_01.cbz")

        # Incremental rescan: unchanged files must NOT be re-parsed
        cached_map = index.get_books_map(src.source_id)
        provider.set_cached_books(cached_map)
        with mock.patch("core.online_libraries.local_folder_provider.extract_local_file_metadata") as mock_extract:
            books2, _ = provider.sync_catalog()
            self.assertEqual(len(books2), 8)
            mock_extract.assert_not_called()

        # Modify one file -> only that file is re-parsed
        with open(fb2_path, "wb") as fh:
            fh.write(_make_fb2_bytes("Дюна (обновлённая)", "Фрэнк", "Герберт", "Хроники Дюны", "1"))
        with mock.patch(
            "core.online_libraries.local_folder_provider.extract_local_file_metadata",
            wraps=__import__(
                "core.online_libraries.local_folder_provider", fromlist=["extract_local_file_metadata"]
            ).extract_local_file_metadata,
        ) as spy_extract:
            books3, _ = provider.sync_catalog()
            self.assertEqual(spy_extract.call_count, 1)
            by_id3 = {b.remote_id: b for b in books3}
            self.assertEqual(by_id3["Books/dune.fb2"].title, "Дюна (обновлённая)")

        # Comics-only filter
        comics_only_src = LibrarySourceConfig(
            source_id="comics_only",
            provider_type=PROVIDER_LOCAL_FOLDER,
            name="Комиксы",
            custom_dir=self.lib_dir,
            include_media_types=(MEDIA_TYPE_COMIC,),
        )
        comics_books, comics_res = LocalFolderLibraryProvider(comics_only_src).sync_catalog()
        self.assertEqual(len(comics_books), 4)
        self.assertEqual(comics_res.skipped_media, 4)

        # Cancellation stops scan early
        ev = threading.Event()
        ev.set()
        cancelled_books, _ = provider.sync_catalog(cancel_event=ev)
        self.assertEqual(cancelled_books, [])

    def test_check_session_missing_folder(self) -> None:
        src = LibrarySourceConfig(
            source_id="missing_dir",
            provider_type=PROVIDER_LOCAL_FOLDER,
            name="Нет папки",
            custom_dir=os.path.join(self.root, "does_not_exist"),
        )
        ok, msg = LocalFolderLibraryProvider(src).check_session()
        self.assertFalse(ok)
        self.assertTrue(bool(msg))

    def test_extract_local_file_preview_cbz_fb2_epub_and_missing(self) -> None:
        cbz_path = os.path.join(self.lib_dir, "Akira_01.cbz")
        _make_cbz(
            cbz_path,
            comic_info_xml=(
                "<ComicInfo>"
                "<Title>Neo-Tokyo</Title>"
                "<Series>Akira</Series>"
                "<Summary>Cyberpunk classic</Summary>"
                "<Manga>YesAndRightToLeft</Manga>"
                "</ComicInfo>"
            ),
            pages=3,
        )
        prev_cbz = extract_local_file_preview(cbz_path, "cbz")
        self.assertEqual(prev_cbz["annotation"], "Cyberpunk classic")
        self.assertEqual(prev_cbz["page_count"], 3)
        self.assertEqual(prev_cbz["manga"], "YesAndRightToLeft")
        self.assertTrue(bool(prev_cbz["cover_bytes"]))
        self.assertGreater(prev_cbz["size_bytes"], 0)

        import base64

        b64_png = base64.b64encode(_TINY_PNG).decode("ascii")
        fb2_path = os.path.join(self.lib_dir, "with_cover.fb2")
        fb2_xml = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0" '
            'xmlns:l="http://www.w3.org/1999/xlink">'
            "<description><title-info>"
            "<book-title>With Cover</book-title>"
            "<annotation><p>FB2 annotation text</p></annotation>"
            '<coverpage><image l:href="#cov.png"/></coverpage>'
            "</title-info></description>"
            "<body><section><p>Body</p></section></body>"
            f'<binary id="cov.png" content-type="image/png">{b64_png}</binary>'
            "</FictionBook>"
        )
        with open(fb2_path, "wb") as fh:
            fh.write(fb2_xml.encode("utf-8"))
        prev_fb2 = extract_local_file_preview(fb2_path, "fb2")
        self.assertEqual(prev_fb2["annotation"], "FB2 annotation text")
        self.assertEqual(prev_fb2["cover_bytes"], _TINY_PNG)

        epub_path = os.path.join(self.lib_dir, "with_cover.epub")
        container = (
            '<?xml version="1.0"?>'
            '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
            '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles>'
            "</container>"
        )
        opf = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<package xmlns="http://www.idpf.org/2007/opf" version="3.0">'
            '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
            "<dc:title>EPUB Book</dc:title>"
            "<dc:description>EPUB summary line</dc:description>"
            "</metadata>"
            "<manifest>"
            '<item id="cov" href="cover.png" media-type="image/png" properties="cover-image"/>'
            '<item id="c1" href="c1.xhtml" media-type="application/xhtml+xml"/>'
            "</manifest>"
            '<spine><itemref idref="c1"/></spine>'
            "</package>"
        )
        with zipfile.ZipFile(epub_path, "w") as zf:
            zf.writestr("mimetype", "application/epub+zip")
            zf.writestr("META-INF/container.xml", container)
            zf.writestr("OEBPS/content.opf", opf)
            zf.writestr("OEBPS/cover.png", _TINY_PNG)
            zf.writestr("OEBPS/c1.xhtml", "<html xmlns='http://www.w3.org/1999/xhtml'><body><p>Hi</p></body></html>")
        prev_epub = extract_local_file_preview(epub_path, "epub")
        self.assertEqual(prev_epub["annotation"], "EPUB summary line")
        self.assertEqual(prev_epub["cover_bytes"], _TINY_PNG)

        prev_missing = extract_local_file_preview(os.path.join(self.lib_dir, "missing.cbz"), "cbz")
        self.assertIsNone(prev_missing["cover_bytes"])
        self.assertEqual(prev_missing["annotation"], "")
        self.assertEqual(prev_missing["size_bytes"], 0)

    def test_build_online_book_details_html_and_write_back_flags(self) -> None:
        cbz_path = os.path.join(self.lib_dir, "test.cbz")
        _make_cbz(cbz_path)
        cbr_path = os.path.join(self.lib_dir, "test.cbr")
        _make_cbz(cbr_path)
        txt_path = os.path.join(self.lib_dir, "notes.txt")
        with open(txt_path, "w", encoding="utf-8") as fh:
            fh.write("notes")

        b_cbz = RemoteBook(
            source_id="s1",
            remote_id="test.cbz",
            title="<script>alert(1)</script>Comic",
            authors=("Author <One>",),
            series="MySeries",
            series_index="2",
            media_type=MEDIA_TYPE_COMIC,
            available_formats=("cbz",),
            local_path=cbz_path,
            local_format="cbz",
            local_size=2048,
            extra_json=json.dumps({"page_count": 24, "manga": "YesAndRightToLeft"}),
        )
        self.assertTrue(can_write_back_local_book(b_cbz))
        self.assertFalse(is_local_cbr_book(b_cbz))

        html_doc = build_online_book_details_html(
            b_cbz,
            {"annotation": "Line 1\n<b>Bold</b>", "page_count": 24, "manga": "YesAndRightToLeft", "size_bytes": 2048},
            tr_fn=lambda k, **kw: f"{kw['count']} pages" if k == "online_lib.detail_pages" else k,
            is_local_folder=True,
        )
        self.assertNotIn("<script>", html_doc)
        self.assertIn("&lt;script&gt;", html_doc)
        self.assertIn("24", html_doc)
        self.assertIn("RTL", html_doc)
        self.assertIn("CBZ", html_doc)

        b_cbr = RemoteBook(
            source_id="s1",
            remote_id="test.cbr",
            title="Test CBR",
            media_type=MEDIA_TYPE_COMIC,
            local_path=cbr_path,
            local_format="cbr",
        )
        self.assertFalse(can_write_back_local_book(b_cbr))
        self.assertTrue(is_local_cbr_book(b_cbr))

        b_txt = RemoteBook(
            source_id="s1",
            remote_id="notes.txt",
            title="Notes",
            local_path=txt_path,
            local_format="txt",
        )
        self.assertFalse(can_write_back_local_book(b_txt))
        self.assertFalse(is_local_cbr_book(b_txt))

    def test_edit_write_back_and_instant_cache_sync_cbz_and_fb2(self) -> None:
        cbz_path = os.path.join(self.lib_dir, "Comics", "Hero_01.cbz")
        _make_cbz(cbz_path, comic_info_xml="<ComicInfo><Title>Old Title</Title></ComicInfo>", pages=2)
        fb2_path = os.path.join(self.lib_dir, "Books", "novel.fb2")
        os.makedirs(os.path.dirname(fb2_path), exist_ok=True)
        with open(fb2_path, "wb") as fh:
            fh.write(_make_fb2_bytes("Старое название", "Иван", "Петров"))

        src = LibrarySourceConfig(
            source_id="local_edit",
            provider_type=PROVIDER_LOCAL_FOLDER,
            name="Библиотека",
            custom_dir=self.lib_dir,
            include_media_types=(MEDIA_TYPE_TEXT, MEDIA_TYPE_COMIC),
        )
        provider = LocalFolderLibraryProvider(src)
        books, _ = provider.sync_catalog()
        index = OnlineLibraryCatalogIndex(self.db_path)
        index.upsert_books(src.source_id, books, prune_missing=True)

        by_id = index.get_books_map(src.source_id)
        cbz_book = by_id["Comics/Hero_01.cbz"]
        data_cbz = load_local_book_for_edit(cbz_book)
        data_cbz["meta"]["title"] = "Updated Hero"
        data_cbz["meta"]["series"] = "Hero Saga"
        data_cbz["meta"]["num"] = "1"
        data_cbz["meta"]["last"] = "Kirby"
        data_cbz["meta"]["first"] = "Jack"
        data_cbz["meta"]["annotation"] = "Fresh summary"
        updated_cbz = apply_local_book_edit_and_sync(
            data_cbz, cbz_book, catalog_index=index, root_dir=self.lib_dir
        )
        self.assertEqual(updated_cbz.title, "Updated Hero")
        self.assertEqual(updated_cbz.series, "Hero Saga")
        self.assertEqual(updated_cbz.authors, ("Jack Kirby",))

        found = index.search(src.source_id, "Updated Hero", media_types=(MEDIA_TYPE_TEXT, MEDIA_TYPE_COMIC))
        self.assertEqual(found["total"], 1)
        self.assertEqual(found["items"][0].remote_id, "Comics/Hero_01.cbz")

        fb2_book = by_id["Books/novel.fb2"]
        data_fb2 = load_local_book_for_edit(fb2_book)
        data_fb2["meta"]["title"] = "Новое название"
        updated_fb2 = apply_local_book_edit_and_sync(
            data_fb2, fb2_book, catalog_index=index, root_dir=self.lib_dir
        )
        self.assertEqual(updated_fb2.title, "Новое название")
        found_fb2 = index.search(src.source_id, "Новое название", media_types=(MEDIA_TYPE_TEXT, MEDIA_TYPE_COMIC))
        self.assertEqual(found_fb2["total"], 1)

        provider.set_cached_books(index.get_books_map(src.source_id))
        with mock.patch("core.online_libraries.local_folder_provider.extract_local_file_metadata") as mock_extract:
            rescanned, _ = provider.sync_catalog()
            self.assertEqual(len(rescanned), 2)
            mock_extract.assert_not_called()

    def test_convert_local_cbr_to_cbz_and_sync(self) -> None:
        cbr_path = os.path.join(self.lib_dir, "Comics", "Issue_01.cbr")
        _make_cbz(
            cbr_path,
            comic_info_xml="<ComicInfo><Title>Issue One</Title><Series>TestRun</Series></ComicInfo>",
            pages=2,
        )
        src = LibrarySourceConfig(
            source_id="local_cbr",
            provider_type=PROVIDER_LOCAL_FOLDER,
            name="Комиксы",
            custom_dir=self.lib_dir,
            include_media_types=(MEDIA_TYPE_COMIC,),
        )
        books, _ = LocalFolderLibraryProvider(src).sync_catalog()
        index = OnlineLibraryCatalogIndex(self.db_path)
        index.upsert_books(src.source_id, books, prune_missing=True)
        cbr_book = index.get_books_map(src.source_id)["Comics/Issue_01.cbr"]

        cbz_book = convert_local_cbr_to_cbz_and_sync(cbr_book, catalog_index=index, root_dir=self.lib_dir)
        self.assertEqual(cbz_book.remote_id, "Comics/Issue_01.cbz")
        self.assertEqual(cbz_book.local_format, "cbz")
        self.assertTrue(os.path.isfile(cbz_book.local_path))
        self.assertEqual(cbz_book.title, "Issue One")

        all_map = index.get_books_map(src.source_id)
        self.assertIn("Comics/Issue_01.cbr", all_map)
        self.assertIn("Comics/Issue_01.cbz", all_map)

    def test_tracker_keys_user_state_and_backup_csv_export(self) -> None:
        cbz_path = os.path.join(self.lib_dir, "Saga_01.cbz")
        _make_cbz(
            cbz_path,
            comic_info_xml="<ComicInfo><Title>Chapter One</Title><Series>Saga</Series><Number>1</Number><Writer>Brian K. Vaughan</Writer></ComicInfo>",
        )
        src = LibrarySourceConfig(
            source_id="local_tr",
            provider_type=PROVIDER_LOCAL_FOLDER,
            name="Комиксы",
            custom_dir=self.lib_dir,
            include_media_types=(MEDIA_TYPE_COMIC,),
        )
        books, _ = LocalFolderLibraryProvider(src).sync_catalog()
        index = OnlineLibraryCatalogIndex(self.db_path)
        index.upsert_books(src.source_id, books, prune_missing=True)
        book = index.get_books_map(src.source_id)["Saga_01.cbz"]

        key = make_online_book_key(book)
        self.assertEqual(key, "lib:local_tr:Saga_01.cbz")
        self.assertEqual(parse_online_book_key(key), ("local_tr", "Saga_01.cbz"))
        self.assertIsNone(parse_online_book_key("inpx:12345"))

        row = make_online_book_tracker_row(book)
        self.assertEqual(row["book_key"], key)
        self.assertEqual(row["title"], "Chapter One")

        store = UserStateStore(os.path.join(self.root, "user_state.db"))
        try:
            store.set_status(row, "reading")
            store.set_rating(row, 5)
            store.set_note(row, "Great issue")
            shelf = store.create_shelf("Избранные комиксы")
            store.set_book_shelf(row, shelf.id, True)

            st = store.get_item(book_row=row)
            self.assertIsNotNone(st)
            assert st is not None
            self.assertEqual(st.book_key, key)
            self.assertEqual(st.status, "reading")
            self.assertEqual(st.rating, 5)
            self.assertEqual(st.user_note, "Great issue")
            self.assertIn(shelf.id, store.get_book_shelf_ids(book_row=row))

            csv_path = os.path.join(self.root, "tracker_export.csv")
            svc = LibraryBackupService(
                get_user_state=lambda: store,
                get_library_index=lambda: None,
                get_online_catalog_index=lambda: index,
            )
            exported_cnt = svc.export_csv(csv_path)
            self.assertEqual(exported_cnt, 1)
            with open(csv_path, encoding="utf-8-sig", newline="") as fh:
                rows_csv = list(csv.DictReader(fh))
            self.assertEqual(len(rows_csv), 1)
            self.assertEqual(rows_csv[0]["Title"], "Chapter One")
            self.assertEqual(rows_csv[0]["Author"], "Brian K Vaughan")
            self.assertEqual(rows_csv[0]["Series"], "Saga")
            self.assertEqual(rows_csv[0]["SeriesNum"], "1")
            self.assertEqual(rows_csv[0]["Status"], "reading")
            self.assertEqual(rows_csv[0]["Rating"], "5")
            self.assertEqual(rows_csv[0]["Note"], "Great issue")
            self.assertIn("Избранные комиксы", rows_csv[0]["Shelves"])
        finally:
            store.close()

    def test_organize_local_folder_books_moves_cleans_reindexes_and_migrates_tracker(self) -> None:
        nested_dir = os.path.join(self.lib_dir, "Inbox", "Unsorted")
        os.makedirs(nested_dir, exist_ok=True)
        fb2_path = os.path.join(nested_dir, "raw_dune.fb2")
        with open(fb2_path, "wb") as fh:
            fh.write(_make_fb2_bytes("Дюна", "Фрэнк", "Герберт", "Хроники Дюны", "1"))
        cbz_path = os.path.join(nested_dir, "raw_saga.cbz")
        _make_cbz(
            cbz_path,
            comic_info_xml=(
                "<ComicInfo>"
                "<Title>Chapter One</Title>"
                "<Series>Saga</Series>"
                "<Number>1</Number>"
                "<Writer>Brian K. Vaughan</Writer>"
                "</ComicInfo>"
            ),
            pages=2,
        )
        # Duplicate book that will collide on target path -> gets (2) suffix
        dup_dir = os.path.join(self.lib_dir, "Inbox2")
        os.makedirs(dup_dir, exist_ok=True)
        fb2_dup_path = os.path.join(dup_dir, "copy_dune.fb2")
        with open(fb2_dup_path, "wb") as fh:
            fh.write(_make_fb2_bytes("Дюна", "Фрэнк", "Герберт", "Хроники Дюны", "1"))

        src = LibrarySourceConfig(
            source_id="local_org",
            provider_type=PROVIDER_LOCAL_FOLDER,
            name="Моя папка",
            custom_dir=self.lib_dir,
            path_template="{author}/{series}/{serno}. {title}",
            filename_mode=FILENAME_MODE_TEMPLATE,
            include_media_types=(MEDIA_TYPE_TEXT, MEDIA_TYPE_COMIC),
        )
        books, _ = LocalFolderLibraryProvider(src).sync_catalog()
        index = OnlineLibraryCatalogIndex(self.db_path)
        index.upsert_books(src.source_id, books, prune_missing=True)
        by_id = index.get_books_map(src.source_id)
        fb2_book = by_id["Inbox/Unsorted/raw_dune.fb2"]
        cbz_book = by_id["Inbox/Unsorted/raw_saga.cbz"]
        dup_book = by_id["Inbox2/copy_dune.fb2"]

        # External metadata edit before organize -> organize must re-parse fresh metadata
        with open(fb2_path, "wb") as fh:
            fh.write(_make_fb2_bytes("Дюна (издание 2)", "Фрэнк", "Герберт", "Хроники Дюны", "1"))

        store = UserStateStore(os.path.join(self.root, "user_state.db"))
        try:
            old_row = make_online_book_tracker_row(fb2_book)
            store.set_status(old_row, "reading", progress_pct=50)
            store.set_rating(old_row, 5)
            store.set_note(old_row, "Перечитываю")
            shelf = store.create_shelf("Фантастика")
            store.set_book_shelf(old_row, shelf.id, True)

            summary = organize_local_folder_books(
                src,
                [fb2_book, cbz_book, dup_book],
                catalog_index=index,
                user_state=store,
            )
            self.assertEqual(summary.moved, 3)
            self.assertEqual(summary.already_in_place, 0)
            self.assertEqual(summary.failed, 0)

            # Empty intermediate dirs removed, root library dir preserved
            self.assertTrue(os.path.isdir(self.lib_dir))
            self.assertFalse(os.path.exists(nested_dir))
            self.assertFalse(os.path.exists(os.path.join(self.lib_dir, "Inbox")))
            self.assertFalse(os.path.exists(dup_dir))

            # Catalog index updated: old remote_ids removed, new ones present
            updated_map = index.get_books_map(src.source_id)
            self.assertNotIn("Inbox/Unsorted/raw_dune.fb2", updated_map)
            self.assertNotIn("Inbox/Unsorted/raw_saga.cbz", updated_map)
            self.assertNotIn("Inbox2/copy_dune.fb2", updated_map)
            self.assertEqual(len(updated_map), 3)

            new_fb2 = summary.items[0].book
            self.assertIsNotNone(new_fb2)
            assert new_fb2 is not None
            self.assertIn("Дюна (издание 2)", new_fb2.remote_id)
            self.assertTrue(os.path.isfile(new_fb2.local_path))

            # Tracker & shelf migrated to new remote_id key
            self.assertIsNone(store.get_item(make_online_book_key(fb2_book)))
            migrated_st = store.get_item(make_online_book_key(new_fb2))
            self.assertIsNotNone(migrated_st)
            assert migrated_st is not None
            self.assertEqual(migrated_st.status, "reading")
            self.assertEqual(migrated_st.rating, 5)
            self.assertEqual(migrated_st.user_note, "Перечитываю")
            self.assertIn(shelf.id, store.get_book_shelf_ids(make_online_book_key(new_fb2)))

            # Second run on already-organized books marks all as already_in_place
            already_organized = [r.book for r in summary.items if r.book is not None]
            summary2 = organize_local_folder_books(
                src,
                already_organized,
                catalog_index=index,
                user_state=store,
            )
            self.assertEqual(summary2.moved, 0)
            self.assertEqual(summary2.already_in_place, 3)
            self.assertEqual(summary2.failed, 0)
        finally:
            store.close()

    def test_delete_local_folder_books_removes_files_db_and_protects_outside_and_symlinks(self) -> None:
        nested_dir = os.path.join(self.lib_dir, "Articles", "2026")
        os.makedirs(nested_dir, exist_ok=True)
        fb2_path = os.path.join(nested_dir, "article_1.fb2")
        with open(fb2_path, "wb") as fh:
            fh.write(_make_fb2_bytes("Статья 1", "Иван", "Иванов"))
        keep_path = os.path.join(self.lib_dir, "keep.fb2")
        with open(keep_path, "wb") as fh:
            fh.write(_make_fb2_bytes("Оставить", "Пётр", "Петров"))

        src = LibrarySourceConfig(
            source_id="local_del",
            provider_type=PROVIDER_LOCAL_FOLDER,
            name="Библиотека URL",
            custom_dir=self.lib_dir,
            include_media_types=(MEDIA_TYPE_TEXT, MEDIA_TYPE_COMIC),
        )
        books, _ = LocalFolderLibraryProvider(src).sync_catalog()
        index = OnlineLibraryCatalogIndex(self.db_path)
        index.upsert_books(src.source_id, books, prune_missing=True)
        by_id = index.get_books_map(src.source_id)
        art_book = by_id["Articles/2026/article_1.fb2"]

        # 1. Normal delete removes file, empty parent folders (not root), and DB record
        summary = delete_local_folder_books(src, [art_book], catalog_index=index)
        self.assertEqual(summary.deleted, 1)
        self.assertEqual(summary.failed, 0)
        self.assertEqual(summary.removed_files, 1)
        self.assertFalse(os.path.exists(fb2_path))
        self.assertFalse(os.path.exists(nested_dir))
        self.assertFalse(os.path.exists(os.path.join(self.lib_dir, "Articles")))
        self.assertTrue(os.path.isdir(self.lib_dir))
        self.assertTrue(os.path.isfile(keep_path))
        remaining = index.get_books_map(src.source_id)
        self.assertNotIn("Articles/2026/article_1.fb2", remaining)
        self.assertIn("keep.fb2", remaining)

        # 2. Outside file and symlink must be rejected without deleting files or DB records
        outside_path = os.path.join(self.root, "outside_secret.fb2")
        with open(outside_path, "wb") as fh:
            fh.write(_make_fb2_bytes("Внешний", "А", "Б"))
        outside_book = RemoteBook(
            source_id=src.source_id,
            remote_id="outside_secret.fb2",
            title="Внешний",
            local_path=outside_path,
            local_format="fb2",
        )
        symlink_path = os.path.join(self.lib_dir, "sym_link.fb2")
        has_symlink = False
        try:
            os.symlink(outside_path, symlink_path)
            has_symlink = True
        except (OSError, NotImplementedError):
            has_symlink = False
        symlink_book = RemoteBook(
            source_id=src.source_id,
            remote_id="sym_link.fb2",
            title="Ссылка",
            local_path=symlink_path,
            local_format="fb2",
        )
        rejected_books = [outside_book] + ([symlink_book] if has_symlink else [])
        index.upsert_books(src.source_id, rejected_books, prune_missing=False)
        summary_rej = delete_local_folder_books(src, rejected_books, catalog_index=index)
        self.assertEqual(summary_rej.deleted, 0)
        self.assertEqual(summary_rej.failed, len(rejected_books))
        self.assertTrue(os.path.isfile(outside_path))
        if has_symlink:
            self.assertTrue(os.path.islink(symlink_path))
        after_rej = index.get_books_map(src.source_id)
        self.assertIn("outside_secret.fb2", after_rej)

        # 3. Missing file inside root_dir still cleans up stale DB record
        stale_path = os.path.join(self.lib_dir, "gone.fb2")
        stale_book = RemoteBook(
            source_id=src.source_id,
            remote_id="gone.fb2",
            title="Исчезнувшая",
            local_path=stale_path,
            local_format="fb2",
        )
        index.upsert_books(src.source_id, [stale_book], prune_missing=False)
        summary_stale = delete_local_folder_books(src, [stale_book], catalog_index=index)
        self.assertEqual(summary_stale.deleted, 1)
        self.assertEqual(summary_stale.failed, 0)
        self.assertEqual(summary_stale.removed_files, 0)
        self.assertNotIn("gone.fb2", index.get_books_map(src.source_id))


class TestLocalFolderOpdsServer(unittest.TestCase):
    """OPDS 1.2 integration tests for Local Folder sources without INPX."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="fbc_test_local_opds_")
        self.root = self._tmp.name
        self.lib_dir = os.path.join(self.root, "ComicsAndBooks")
        os.makedirs(self.lib_dir, exist_ok=True)
        _make_cbz(
            os.path.join(self.lib_dir, "Saga_01.cbz"),
            comic_info_xml="<ComicInfo><Title>Chapter One</Title><Series>Saga</Series><Number>1</Number><Writer>Brian K. Vaughan</Writer></ComicInfo>",
            pages=2,
        )
        with open(os.path.join(self.lib_dir, "dune.fb2"), "wb") as fh:
            fh.write(_make_fb2_bytes("Дюна", "Фрэнк", "Герберт", "Хроники Дюны", "1"))

        self.src = LibrarySourceConfig(
            source_id="local_opds",
            provider_type=PROVIDER_LOCAL_FOLDER,
            name="Комиксы и книги",
            custom_dir=self.lib_dir,
            include_media_types=(MEDIA_TYPE_TEXT, MEDIA_TYPE_COMIC),
        )
        books, _ = LocalFolderLibraryProvider(self.src).sync_catalog()
        self.index = OnlineLibraryCatalogIndex(os.path.join(self.root, "online_cache.sqlite"))
        self.index.upsert_books(self.src.source_id, books, prune_missing=True)

        self.store = UserStateStore(os.path.join(self.root, "user_state.db"))
        saga_book = self.index.get_books_map(self.src.source_id)["Saga_01.cbz"]
        saga_row = make_online_book_tracker_row(saga_book)
        self.store.set_status(saga_row, "reading")
        shelf = self.store.create_shelf("В планшет")
        self.shelf_id = shelf.id
        self.store.set_book_shelf(saga_row, shelf.id, True)

        self.srv = LanDeliveryServer(
            auth_mode="none",
            lan_only=True,
            inpx_index=None,
            user_state_store=self.store,
            online_catalog_index=self.index,
            local_folder_sources=[self.src],
            opds_enabled=True,
            opds_page_size=20,
        )

    def tearDown(self) -> None:
        self.srv.stop()
        self.store.close()
        self._tmp.cleanup()

    def test_opds_local_folders_browse_cover_download_search_and_shelves(self) -> None:
        ns = {"a": "http://www.w3.org/2005/Atom"}

        # Root feed includes /opds/local, /opds/shelves, /opds/queue, OpenSearch (no INPX authors)
        st, hdrs, body = _dispatch_http(self.srv, "GET", "/opds")
        self.assertEqual(st, 200)
        self.assertIn("kind=navigation", hdrs.get("Content-Type", ""))
        root = ET.fromstring(body)
        hrefs = [el.attrib.get("href", "") for el in root.findall("a:entry/a:link", ns)]
        self.assertIn("/opds/local", hrefs)
        self.assertIn("/opds/shelves", hrefs)
        self.assertIn("/opds/queue", hrefs)
        self.assertNotIn("/opds/authors", hrefs)
        search_links = [el.attrib.get("href", "") for el in root.findall("a:link", ns) if el.attrib.get("rel") == "search"]
        self.assertIn("/opds/opensearch.xml", search_links)

        # /opds/local lists connected folders
        st, _h, loc_xml = _dispatch_http(self.srv, "GET", "/opds/local")
        self.assertEqual(st, 200)
        self.assertIn("/opds/local/local_opds", loc_xml.decode("utf-8"))
        self.assertIn("Комиксы и книги", loc_xml.decode("utf-8"))

        # /opds/local/<source_id> lists CBZ and FB2 entries with proper MIME types
        st, _h, src_xml = _dispatch_http(self.srv, "GET", "/opds/local/local_opds")
        self.assertEqual(st, 200)
        src_feed = ET.fromstring(src_xml)
        entries = src_feed.findall("a:entry", ns)
        self.assertEqual(len(entries), 2)
        src_text = src_xml.decode("utf-8")
        self.assertIn("Chapter One", src_text)
        self.assertIn("Дюна", src_text)
        self.assertIn("application/vnd.comicbook+zip", src_text)

        # Find rowid for Saga_01.cbz
        res = self.index.search_with_rowids(self.src.source_id, "Saga")
        self.assertEqual(res["total"], 1)
        saga_rowid, _saga_book = res["items"][0]

        # Cover endpoint returns tiny PNG from CBZ
        st, hdrs, cov_bytes = _dispatch_http(self.srv, "GET", f"/opds/local/cover/{saga_rowid}")
        self.assertEqual(st, 200)
        self.assertIn("image/", hdrs.get("Content-Type", ""))
        self.assertEqual(cov_bytes, _TINY_PNG)

        # Native CBZ download & HTTP Range 206
        st, hdrs, cbz_bytes = _dispatch_http(self.srv, "GET", f"/opds/local/book/{saga_rowid}/cbz")
        self.assertEqual(st, 200)
        self.assertTrue(cbz_bytes.startswith(b"PK\x03\x04"))
        self.assertIn("filename*=UTF-8''", hdrs.get("Content-Disposition", ""))

        st, _h, part = _dispatch_http(
            self.srv, "GET", f"/opds/local/book/{saga_rowid}/cbz", headers={"Range": "bytes=0-3"}
        )
        self.assertEqual(st, 206)
        self.assertEqual(part, b"PK\x03\x04")

        # /opds/search?q=Saga works without INPX
        st, _h, srch_xml = _dispatch_http(self.srv, "GET", "/opds/search?q=Saga")
        self.assertEqual(st, 200)
        self.assertIn("Chapter One", srch_xml.decode("utf-8"))

        # /opds/shelves + status/reading + custom shelf include tracked local comic
        st, _h, sh_xml = _dispatch_http(self.srv, "GET", "/opds/shelves")
        self.assertEqual(st, 200)
        self.assertIn("В планшет", sh_xml.decode("utf-8"))

        st, _h, st_xml = _dispatch_http(self.srv, "GET", "/opds/shelves/status/reading")
        self.assertEqual(st, 200)
        self.assertIn("Chapter One", st_xml.decode("utf-8"))

        st, _h, cs_xml = _dispatch_http(self.srv, "GET", f"/opds/shelves/shelf/{self.shelf_id}")
        self.assertEqual(st, 200)
        self.assertIn("Chapter One", cs_xml.decode("utf-8"))


class _DummyLocalFolderWindow(QWidget, OnlineLibraryControllerMixin):
    def __init__(self, base_dir: str, sources: list[LibrarySourceConfig]) -> None:
        super().__init__()
        self.base_dir = base_dir
        self._closing = False
        self._user_state_store: UserStateStore | None = None
        self.app_settings = {
            "online_libraries": [s.to_dict() for s in sources],
            "online_libraries_sidebar_collapsed": "false",
        }
        self._online_credentials = OnlineLibraryCredentials(
            saver_fn=lambda _a, _v: True,
            loader_fn=lambda _a: "",
            availability_fn=lambda: True,
        )
        self.saved_count = 0
        self.enqueued_entries: list[dict] = []
        self.toasts: list[tuple[str, str]] = []

        self.lib_rail_sources_layout = QVBoxLayout(self)
        self.online_lib_title_lbl = QLabel()
        self.online_lib_status_lbl = QLabel()
        self.online_lib_count_lbl = QLabel()
        self.online_lib_search_edit = QLineEdit()
        self.online_lib_status_filter = QComboBox()
        self.online_lib_reading_filter = QComboBox()
        for val in ("all", "unread", "want", "reading", "read", "dropped"):
            self.online_lib_reading_filter.addItem(val, val)
        self.online_lib_shelf_filter = QComboBox()
        self.online_lib_shelf_filter.addItem("all", None)
        self.online_lib_tree = QTreeWidget()
        self.online_lib_tree.setColumnCount(5)
        self.online_lib_sync_btn = QPushButton()
        self.online_lib_download_sel_btn = QPushButton()
        self.online_lib_download_all_btn = QPushButton()
        self.online_lib_select_undownloaded_btn = QPushButton()
        self.online_lib_export_html_btn = QPushButton()
        self.online_lib_add_conv_btn = QPushButton()
        self.online_lib_send_reader_btn = QPushButton()
        self.online_lib_delete_books_btn = QPushButton()
        self.online_lib_clear_checks_btn = QPushButton()
        self.online_lib_book_details = QTextBrowser()
        self.online_lib_book_cover = QLabel()
        self.online_lib_tracker_bar = QWidget()
        self.online_lib_tracker_status_combo = QComboBox()
        for val in ("", "want", "reading", "read", "dropped"):
            self.online_lib_tracker_status_combo.addItem(val or "none", val)
        self.online_lib_tracker_rating = StarRatingWidget()
        self.online_lib_tracker_shelves_btn = QPushButton()
        self.online_lib_tracker_note_edit = QLineEdit()
        self._ensure_online_library_state()

    def _get_user_state_store(self) -> UserStateStore:
        if self._user_state_store is None:
            self._user_state_store = UserStateStore(os.path.join(self.base_dir, "user_state.db"))
        return self._user_state_store

    def save_app_settings(self) -> None:
        self.saved_count += 1

    def enqueue_library_entries(self, entries: list[dict]) -> None:
        self.enqueued_entries.extend(entries)

    def show_toast(self, text: str, kind: str = "info", **_kwargs) -> None:
        self.toasts.append((kind, text))


class TestLocalFolderLibraryUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name
        self.lib_dir = os.path.join(self.root, "ComicsLib")
        os.makedirs(self.lib_dir, exist_ok=True)
        _make_cbz(
            os.path.join(self.lib_dir, "Saga_01.cbz"),
            comic_info_xml="<ComicInfo><Title>Chapter One</Title><Series>Saga</Series><Number>1</Number><Writer>Brian K. Vaughan</Writer></ComicInfo>",
        )
        with open(os.path.join(self.lib_dir, "book.fb2"), "wb") as fh:
            fh.write(_make_fb2_bytes("Книга", "Иван", "Иванов"))

    def _wait_online_query(self, win, timeout: float = 3.0) -> None:
        import time

        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self._app.processEvents()
            q_workers = getattr(win, "_online_lib_query_workers", None)
            if not q_workers and getattr(win, "_online_lib_query_worker", None) is None:
                break
            time.sleep(0.005)
        self._app.processEvents()

    def tearDown(self) -> None:
        from PyQt6.QtCore import QEvent

        self._app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self._app.processEvents()
        self._tmp.cleanup()

    def test_dialog_local_folder_mode_and_validation(self) -> None:
        prev_lang = LOCALE.lang_code
        LOCALE.set_language("ru")
        try:
            dlg = OnlineLibrarySourceDialog(None, existing_ids=set())
            try:
                providers = [dlg.provider_combo.itemData(i) for i in range(dlg.provider_combo.count())]
                self.assertEqual(
                    providers,
                    [
                        PROVIDER_LOCAL_FOLDER,
                        PROVIDER_INPX,
                        PROVIDER_INPX_7Z,
                        PROVIDER_LITRES,
                        PROVIDER_AUTHOR_TODAY,
                        PROVIDER_OPDS,
                    ],
                )
                self.assertEqual(dlg.provider_combo.currentData(), PROVIDER_LOCAL_FOLDER)

                self.assertTrue(dlg.url_edit.isHidden())
                self.assertTrue(dlg.auth_combo.isHidden())
                self.assertTrue(dlg.storage_mode_combo.isHidden())
                self.assertFalse(dlg.filename_mode_combo.isHidden())
                self.assertFalse(dlg.template_edit.isHidden())
                self.assertFalse(dlg.template_preview_lbl.isHidden())
                self.assertFalse(dlg.storage_dir_row.isHidden())
                self.assertFalse(dlg.include_books_chk.isHidden())
                self.assertFalse(dlg.include_comics_chk.isHidden())
                self.assertTrue(dlg.include_books_chk.isChecked())
                self.assertTrue(dlg.include_comics_chk.isChecked())

                # Nonexistent folder fails validation
                dlg.storage_dir_edit.setText(os.path.join(self.root, "no_such_folder"))
                src, _sec = dlg._collect_and_validate()
                self.assertIsNone(src)

                # Empty media types fails validation
                dlg.storage_dir_edit.setText(self.lib_dir)
                dlg.include_books_chk.setChecked(False)
                dlg.include_comics_chk.setChecked(False)
                src, _sec = dlg._collect_and_validate()
                self.assertIsNone(src)

                # Invalid path template fails validation for local folder
                dlg.include_comics_chk.setChecked(True)
                dlg.template_edit.setText("../escape/{title}")
                src, _sec = dlg._collect_and_validate()
                self.assertIsNone(src)

                # Valid folder with comics only and custom template
                dlg.template_edit.setText("{series}/{serno}. {title}")
                dlg.name_edit.setText("Мои комиксы")
                src, sec = dlg._collect_and_validate()
                self.assertIsNotNone(src)
                assert src is not None
                self.assertEqual(src.provider_type, PROVIDER_LOCAL_FOLDER)
                self.assertEqual(src.storage_mode, STORAGE_MODE_CUSTOM)
                self.assertEqual(src.custom_dir, self.lib_dir)
                self.assertEqual(src.include_media_types, (MEDIA_TYPE_COMIC,))
                self.assertEqual(src.path_template, "{series}/{serno}. {title}")
                self.assertEqual(src.filename_mode, FILENAME_MODE_TEMPLATE)
                self.assertEqual(sec, "")
            finally:
                dlg.close()
                dlg.deleteLater()
                self._app.processEvents()
        finally:
            LOCALE.set_language(prev_lang)

    def test_view_hides_cloud_controls_filters_and_enqueues(self) -> None:
        src = LibrarySourceConfig(
            source_id="local_comics",
            provider_type=PROVIDER_LOCAL_FOLDER,
            name="Мои комиксы",
            custom_dir=self.lib_dir,
            include_media_types=(MEDIA_TYPE_TEXT, MEDIA_TYPE_COMIC),
        )
        win = _DummyLocalFolderWindow(self.root, [src])
        try:
            win._rebuild_library_source_rail()
            self.assertIn("local_comics", win._online_rail_buttons)

            books, _ = LocalFolderLibraryProvider(src).sync_catalog()
            win._get_online_catalog_index().upsert_books(src.source_id, books, prune_missing=True)
            win._active_library_source_id = src.source_id
            win._refresh_online_books_view()
            self._wait_online_query(win)

            # Cloud-only buttons hidden
            self.assertTrue(win.online_lib_download_sel_btn.isHidden())
            self.assertTrue(win.online_lib_download_all_btn.isHidden())
            self.assertTrue(win.online_lib_select_undownloaded_btn.isHidden())
            self.assertTrue(win.online_lib_export_html_btn.isHidden())

            # Filter combo has Books / Comics
            filter_vals = [
                win.online_lib_status_filter.itemData(i)
                for i in range(win.online_lib_status_filter.count())
            ]
            self.assertEqual(filter_vals, ["all", "text", "comic", "on_reader"])
            self.assertEqual(win.online_lib_tree.topLevelItemCount(), 2)

            # Filter by comics only
            win.online_lib_status_filter.setCurrentIndex(filter_vals.index("comic"))
            win._refresh_online_books_view()
            self._wait_online_query(win)
            self.assertEqual(win.online_lib_tree.topLevelItemCount(), 1)
            self.assertEqual(win.online_lib_tree.topLevelItem(0).text(0), "Chapter One")

            # Enqueue to converter
            sel = summarize_selected_books(list(win._online_books_by_rid.values()), allow_comics=True)
            self.assertEqual(len(sel.import_entries), 1)
            self.assertEqual(sel.import_entries[0]["path"], os.path.join(self.lib_dir, "Saga_01.cbz"))
            self.assertEqual(sel.downloadable, [])

            # Preview card renders details & ignores stale req_id
            win._on_online_book_current_changed(win.online_lib_tree.topLevelItem(0))
            book = win._online_books_by_rid["Saga_01.cbz"]
            req_id = win._online_preview_req_id
            win._apply_online_book_preview(
                req_id,
                book,
                {"annotation": "Saga preview text", "cover_bytes": _TINY_PNG, "page_count": 2, "size_bytes": 512},
            )
            self.assertIn("Saga preview text", win.online_lib_book_details.toPlainText())
            self.assertFalse(win.online_lib_book_cover.pixmap().isNull())

            # Stale response must be ignored
            win._apply_online_book_preview(
                req_id - 1,
                book,
                {"annotation": "STALE SHOULD NOT SHOW", "cover_bytes": None},
            )
            self.assertNotIn("STALE SHOULD NOT SHOW", win.online_lib_book_details.toPlainText())
        finally:
            for w in list(getattr(win, "_online_lib_preview_workers", ()) or ()):
                try:
                    w.wait(2000)
                except RuntimeError:
                    pass
            if win._user_state_store is not None:
                win._user_state_store.close()
            win._close_online_catalog_index()
            win.close()
            win.deleteLater()
            self._app.processEvents()

    def test_tracker_bar_filters_shelves_and_glyphs(self) -> None:
        src = LibrarySourceConfig(
            source_id="local_comics",
            provider_type=PROVIDER_LOCAL_FOLDER,
            name="Мои комиксы",
            custom_dir=self.lib_dir,
            include_media_types=(MEDIA_TYPE_TEXT, MEDIA_TYPE_COMIC),
        )
        win = _DummyLocalFolderWindow(self.root, [src])
        try:
            books, _ = LocalFolderLibraryProvider(src).sync_catalog()
            win._get_online_catalog_index().upsert_books(src.source_id, books, prune_missing=True)
            win._active_library_source_id = src.source_id
            win._refresh_online_books_view()
            self._wait_online_query(win)
            self.assertEqual(win.online_lib_tree.topLevelItemCount(), 2)

            # Select Saga_01.cbz -> tracker bar becomes enabled
            saga_item = None
            for i in range(win.online_lib_tree.topLevelItemCount()):
                it = win.online_lib_tree.topLevelItem(i)
                if it.text(0) == "Chapter One":
                    saga_item = it
                    break
            self.assertIsNotNone(saga_item)
            win._on_online_book_current_changed(saga_item)
            self.assertTrue(win.online_lib_tracker_bar.isEnabled())

            # Update status -> reading, rating -> 5, note -> "Top pick"
            idx_reading = win.online_lib_tracker_status_combo.findData("reading")
            win.online_lib_tracker_status_combo.setCurrentIndex(idx_reading)
            win._on_online_card_status_changed()
            win._on_online_card_rating_changed(5)
            win.online_lib_tracker_note_edit.setText("Top pick")
            win._on_online_card_note_edited("Top pick")
            win._flush_online_card_note_save()

            store = win._get_user_state_store()
            saga_book = win._online_books_by_rid["Saga_01.cbz"]
            st = store.get_item(book_row=make_online_book_tracker_row(saga_book))
            self.assertIsNotNone(st)
            assert st is not None
            self.assertEqual(st.status, "reading")
            self.assertEqual(st.rating, 5)
            self.assertEqual(st.user_note, "Top pick")

            # Status glyph ◉ appears in tree
            win._refresh_online_library_reader_highlights()
            titles = [win.online_lib_tree.topLevelItem(i).text(0) for i in range(win.online_lib_tree.topLevelItemCount())]
            self.assertTrue(any("◉" in t and "Chapter One" in t for t in titles))

            # Reading status filter: reading -> 1 item; after marking read, unread -> 1 item
            win.online_lib_reading_filter.setCurrentIndex(win.online_lib_reading_filter.findData("reading"))
            win._refresh_online_books_view()
            self._wait_online_query(win)
            self.assertEqual(win.online_lib_tree.topLevelItemCount(), 1)
            self.assertIn("Chapter One", win.online_lib_tree.topLevelItem(0).text(0))

            win._apply_online_books_status([saga_book], "read")
            win.online_lib_reading_filter.setCurrentIndex(win.online_lib_reading_filter.findData("unread"))
            win._refresh_online_books_view()
            self._wait_online_query(win)
            self.assertEqual(win.online_lib_tree.topLevelItemCount(), 1)
            self.assertIn("Книга", win.online_lib_tree.topLevelItem(0).text(0))

            # Reset reading filter & test shelf filter
            win.online_lib_reading_filter.setCurrentIndex(0)
            shelf = store.create_shelf("Маст-рид")
            win._apply_online_books_shelf([saga_book], shelf.id, True)
            win.online_lib_shelf_filter.addItem(shelf.name, shelf.id)
            win.online_lib_shelf_filter.setCurrentIndex(win.online_lib_shelf_filter.findData(shelf.id))
            win._refresh_online_books_view()
            self._wait_online_query(win)
            self.assertEqual(win.online_lib_tree.topLevelItemCount(), 1)
            self.assertIn("Chapter One", win.online_lib_tree.topLevelItem(0).text(0))
        finally:
            for w in list(getattr(win, "_online_lib_preview_workers", ()) or ()):
                try:
                    w.wait(2000)
                except RuntimeError:
                    pass
            if win._user_state_store is not None:
                win._user_state_store.close()
            win._close_online_catalog_index()
            win.close()
            win.deleteLater()
            self._app.processEvents()

    def test_organize_action_and_controller_moves_and_refreshes(self) -> None:
        import time

        src = LibrarySourceConfig(
            source_id="local_ui_org",
            provider_type=PROVIDER_LOCAL_FOLDER,
            name="Мои комиксы",
            custom_dir=self.lib_dir,
            path_template="{author}/{series}/{serno}. {title}",
            filename_mode=FILENAME_MODE_TEMPLATE,
            include_media_types=(MEDIA_TYPE_TEXT, MEDIA_TYPE_COMIC),
        )
        win = _DummyLocalFolderWindow(self.root, [src])
        try:
            books, _ = LocalFolderLibraryProvider(src).sync_catalog()
            win._get_online_catalog_index().upsert_books(src.source_id, books, prune_missing=True)
            win._active_library_source_id = src.source_id
            win._refresh_online_books_view()
            self._wait_online_query(win)

            saga_book = win._online_books_by_rid["Saga_01.cbz"]
            win._online_checked_rids.add("Saga_01.cbz")
            store = win._get_user_state_store()
            store.set_status(make_online_book_tracker_row(saga_book), "reading")

            win._organize_online_local_books([saga_book])
            deadline = time.monotonic() + 10.0
            while win._online_lib_bg_worker is not None and time.monotonic() < deadline:
                self._app.processEvents()
                time.sleep(0.02)
            self._wait_online_query(win)

            # File moved out of root into author/series subfolder and catalog updated
            self.assertNotIn("Saga_01.cbz", win._online_books_by_rid)
            moved_books = [b for b in win._online_books_by_rid.values() if b.title == "Chapter One"]
            self.assertEqual(len(moved_books), 1)
            moved = moved_books[0]
            self.assertTrue(os.path.isfile(moved.local_path))
            self.assertIn(moved.remote_id, win._online_checked_rids)
            self.assertNotIn("Saga_01.cbz", win._online_checked_rids)
            self.assertIsNotNone(store.get_item(make_online_book_key(moved)))
            self.assertEqual(store.get_item(make_online_book_key(moved)).status, "reading")
            self.assertTrue(any(kind == "success" for kind, _txt in win.toasts))
        finally:
            for w in list(getattr(win, "_online_lib_preview_workers", ()) or ()):
                try:
                    w.wait(2000)
                except RuntimeError:
                    pass
            if win._user_state_store is not None:
                win._user_state_store.close()
            win._close_online_catalog_index()
            win.close()
            win.deleteLater()
            self._app.processEvents()

    def test_delete_books_button_confirm_cancel_and_delete(self) -> None:
        import time

        src = LibrarySourceConfig(
            source_id="local_ui_del",
            provider_type=PROVIDER_LOCAL_FOLDER,
            name="Библиотека URL",
            custom_dir=self.lib_dir,
            include_media_types=(MEDIA_TYPE_TEXT, MEDIA_TYPE_COMIC),
        )
        win = _DummyLocalFolderWindow(self.root, [src])
        try:
            books, _ = LocalFolderLibraryProvider(src).sync_catalog()
            win._get_online_catalog_index().upsert_books(src.source_id, books, prune_missing=True)
            win._active_library_source_id = src.source_id
            win._refresh_online_books_view()
            self._wait_online_query(win)

            # Visible for local folder, disabled when nothing selected
            self.assertFalse(win.online_lib_delete_books_btn.isHidden())
            self.assertFalse(win.online_lib_delete_books_btn.isEnabled())

            book_fb2 = win._online_books_by_rid["book.fb2"]
            win._online_checked_rids.add("book.fb2")
            win._online_current_book = book_fb2
            win._update_online_selection_buttons()
            self.assertTrue(win.online_lib_delete_books_btn.isEnabled())

            # Cancelled confirm keeps file & DB entry intact
            with mock.patch("ui.controllers.online_library_controller.show_themed_confirm", return_value=False):
                win._delete_selected_online_local_books()
            self.assertTrue(os.path.isfile(book_fb2.local_path))
            self.assertIn("book.fb2", win._get_online_catalog_index().get_books_map(src.source_id))

            # Confirmed delete removes file from disk, DB record, checked set, and current book
            with mock.patch("ui.controllers.online_library_controller.show_themed_confirm", return_value=True):
                win._delete_selected_online_local_books()
            deadline = time.monotonic() + 10.0
            while win._online_lib_bg_worker is not None and time.monotonic() < deadline:
                self._app.processEvents()
                time.sleep(0.02)
            self._wait_online_query(win)

            self.assertFalse(os.path.exists(book_fb2.local_path))
            self.assertNotIn("book.fb2", win._get_online_catalog_index().get_books_map(src.source_id))
            self.assertNotIn("book.fb2", win._online_books_by_rid)
            self.assertNotIn("book.fb2", win._online_checked_rids)
            self.assertIsNone(win._online_current_book)
            self.assertEqual(win.online_lib_tree.topLevelItemCount(), 1)
            self.assertTrue(any(kind == "success" for kind, _txt in win.toasts))
        finally:
            for w in list(getattr(win, "_online_lib_preview_workers", ()) or ()):
                try:
                    w.wait(2000)
                except RuntimeError:
                    pass
            if win._user_state_store is not None:
                win._user_state_store.close()
            win._close_online_catalog_index()
            win.close()
            win.deleteLater()
            self._app.processEvents()


if __name__ == "__main__":
    unittest.main()
