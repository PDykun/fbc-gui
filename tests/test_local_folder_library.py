"""Unit and UI tests for Local Folder Library provider (books & comics)."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
import zipfile
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QLabel,
    QLineEdit,
    QPushButton,
    QTreeWidget,
    QVBoxLayout,
    QWidget,
)

from core.online_libraries import (
    AUTH_NONE,
    MEDIA_TYPE_COMIC,
    MEDIA_TYPE_TEXT,
    PROVIDER_LOCAL_FOLDER,
    STORAGE_MODE_CUSTOM,
    LibrarySourceConfig,
    LocalFolderLibraryProvider,
    OnlineLibraryCatalogIndex,
    OnlineLibraryCredentials,
    classify_local_file_format,
    create_provider,
)
from core.online_libraries.services import (
    describe_book_status,
    is_local_folder_source,
    summarize_selected_books,
)
from ui.controllers.online_library_controller import OnlineLibraryControllerMixin
from ui.dialogs.online_library_dialog import OnlineLibrarySourceDialog

_TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
    b"\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
)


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
        self.assertIsNone(classify_local_file_format(".hidden.cbz"))
        self.assertIsNone(classify_local_file_format("Thumbs.db"))
        self.assertIsNone(classify_local_file_format("readme.pdf"))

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


class _DummyLocalFolderWindow(QWidget, OnlineLibraryControllerMixin):
    def __init__(self, base_dir: str, sources: list[LibrarySourceConfig]) -> None:
        super().__init__()
        self.base_dir = base_dir
        self._closing = False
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

        self.lib_rail_sources_layout = QVBoxLayout(self)
        self.online_lib_title_lbl = QLabel()
        self.online_lib_status_lbl = QLabel()
        self.online_lib_count_lbl = QLabel()
        self.online_lib_search_edit = QLineEdit()
        self.online_lib_status_filter = QComboBox()
        self.online_lib_tree = QTreeWidget()
        self.online_lib_tree.setColumnCount(5)
        self.online_lib_sync_btn = QPushButton()
        self.online_lib_download_sel_btn = QPushButton()
        self.online_lib_download_all_btn = QPushButton()
        self.online_lib_select_undownloaded_btn = QPushButton()
        self.online_lib_export_html_btn = QPushButton()
        self.online_lib_add_conv_btn = QPushButton()
        self.online_lib_send_reader_btn = QPushButton()
        self.online_lib_clear_checks_btn = QPushButton()
        self._ensure_online_library_state()

    def save_app_settings(self) -> None:
        self.saved_count += 1

    def enqueue_library_entries(self, entries: list[dict]) -> None:
        self.enqueued_entries.extend(entries)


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

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_dialog_local_folder_mode_and_validation(self) -> None:
        dlg = OnlineLibrarySourceDialog(None, existing_ids=set())
        try:
            idx = dlg.provider_combo.findData(PROVIDER_LOCAL_FOLDER)
            self.assertGreaterEqual(idx, 0)
            dlg.provider_combo.setCurrentIndex(idx)

            self.assertTrue(dlg.url_edit.isHidden())
            self.assertTrue(dlg.auth_combo.isHidden())
            self.assertTrue(dlg.storage_mode_combo.isHidden())
            self.assertTrue(dlg.template_edit.isHidden())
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

            # Valid folder with comics only
            dlg.include_comics_chk.setChecked(True)
            dlg.name_edit.setText("Мои комиксы")
            src, sec = dlg._collect_and_validate()
            self.assertIsNotNone(src)
            assert src is not None
            self.assertEqual(src.provider_type, PROVIDER_LOCAL_FOLDER)
            self.assertEqual(src.storage_mode, STORAGE_MODE_CUSTOM)
            self.assertEqual(src.custom_dir, self.lib_dir)
            self.assertEqual(src.include_media_types, (MEDIA_TYPE_COMIC,))
            self.assertEqual(sec, "")
        finally:
            dlg.close()
            dlg.deleteLater()
            self._app.processEvents()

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
            self.assertEqual(win.online_lib_tree.topLevelItemCount(), 1)
            self.assertEqual(win.online_lib_tree.topLevelItem(0).text(0), "Chapter One")

            # Enqueue to converter
            sel = summarize_selected_books(list(win._online_books_by_rid.values()), allow_comics=True)
            self.assertEqual(len(sel.import_entries), 1)
            self.assertEqual(sel.import_entries[0]["path"], os.path.join(self.lib_dir, "Saga_01.cbz"))
            self.assertEqual(sel.downloadable, [])
        finally:
            win._close_online_catalog_index()
            win.close()
            win.deleteLater()
            self._app.processEvents()


if __name__ == "__main__":
    unittest.main()
