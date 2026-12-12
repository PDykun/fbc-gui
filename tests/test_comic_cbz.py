"""Тесты поддержки комиксов CBZ (Этап 1): импорт, ComicInfo.xml, доставка и UI-ограничения."""

from __future__ import annotations

import io
import os
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile
from unittest.mock import MagicMock, patch

from PIL import Image

from core.comic_importer import (
    build_comic_info_xml,
    extract_cbz_metadata_for_kobo,
    inspect_cbz,
    is_comic_book_data,
    is_comic_path,
    parse_comic_info_xml,
    save_cbz_metadata_to_source,
)
from core.device_sync import EBOOK_SYNC_EXTENSIONS, collect_sync_book_files
from core.fb2.xml_io import SUPPORTED_BOOK_EXTENSIONS
from core.fb2_processor import detect_source_format, save_book_changes_to_source
from core.kobo_db import _kobo_mime_type, extract_book_metadata_for_kobo
from core.lan_http_utils import LanQueueBook, guess_ebook_mime, render_queue_html
from core.network_delivery import _guess_mime
from core.opds_feed import render_queue_acquisition_feed
from core.queue_models import BookBgSnapshot
from core.settings_services import (
    build_sync_book_metadata_map,
    collect_existing_queue_output_files,
    collect_unconverted_queue_items,
    partition_items_for_reader_send,
)


def _make_png_bytes(color: tuple[int, int, int] = (200, 50, 50), size: tuple[int, int] = (24, 32)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


def _make_jpg_bytes(color: tuple[int, int, int] = (40, 120, 220), size: tuple[int, int] = (30, 40)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="JPEG")
    return buf.getvalue()


def _create_cbz(
    path: str,
    pages: dict[str, bytes] | None = None,
    comic_info_xml: bytes | None = None,
) -> str:
    if pages is None:
        pages = {
            "page10.png": _make_png_bytes((10, 10, 10)),
            "page2.png": _make_png_bytes((20, 200, 20)),
            "page1.png": _make_png_bytes((220, 30, 30)),
        }
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_STORED) as zf:
        for name, data in pages.items():
            zf.writestr(name, data)
        if comic_info_xml is not None:
            zf.writestr("ComicInfo.xml", comic_info_xml)
    return path


class ComicCbzCoreTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def test_extensions_and_detection(self):
        self.assertIn(".cbz", SUPPORTED_BOOK_EXTENSIONS)
        self.assertIn(".cbz", EBOOK_SYNC_EXTENSIONS)
        self.assertEqual(detect_source_format("Saga_01.cbz"), "CBZ")
        self.assertTrue(is_comic_path("Manga/Volume 1.CBZ"))
        self.assertFalse(is_comic_path("book.fb2.zip"))
        self.assertTrue(is_comic_book_data({"source_format": "CBZ"}))
        self.assertTrue(is_comic_book_data({"is_comic": True}))
        self.assertTrue(is_comic_book_data({"path": "/tmp/a.cbz"}))
        self.assertFalse(is_comic_book_data({"source_format": "FB2", "path": "/tmp/a.fb2"}))

    def test_inspect_cbz_natural_sort_and_fallback_title(self):
        cbz_path = _create_cbz(os.path.join(self.tmp_dir, "My_Comic_01.cbz"))
        info = inspect_cbz(cbz_path)
        self.assertEqual(info["page_count"], 3)
        self.assertEqual(info["pages"], ["page1.png", "page2.png", "page10.png"])
        self.assertEqual(info["cover_entry"], "page1.png")
        self.assertEqual(info["cover_mime"], "image/png")
        self.assertIsNotNone(info["cover_bytes"])
        self.assertEqual(info["meta"]["title"], "My_Comic_01")
        self.assertIsNone(info["comic_info_entry"])

    def test_inspect_cbz_with_comic_info_and_front_cover(self):
        xml = b"""<?xml version="1.0" encoding="utf-8"?>
<ComicInfo>
  <Title>Dune Graphic Novel</Title>
  <Series>Dune</Series>
  <Number>1</Number>
  <Writer>Brian Herbert</Writer>
  <LanguageISO>en</LanguageISO>
  <Genre>Sci-Fi, Adventure</Genre>
  <Summary>Arrakis desert planet.</Summary>
  <Publisher>Abrams</Publisher>
  <Pages>
    <Page Image="0" Type="InnerCover" />
    <Page Image="1" Type="FrontCover" />
  </Pages>
</ComicInfo>"""
        cbz_path = _create_cbz(
            os.path.join(self.tmp_dir, "dune.cbz"),
            pages={
                "01.png": _make_png_bytes((10, 10, 10)),
                "02.jpg": _make_jpg_bytes((50, 150, 250)),
            },
            comic_info_xml=xml,
        )
        info = inspect_cbz(cbz_path)
        self.assertEqual(info["comic_info_entry"], "ComicInfo.xml")
        self.assertEqual(info["cover_entry"], "02.jpg")
        self.assertEqual(info["cover_mime"], "image/jpeg")
        meta = info["meta"]
        self.assertEqual(meta["title"], "Dune Graphic Novel")
        self.assertEqual(meta["series"], "Dune")
        self.assertEqual(meta["num"], "1")
        self.assertEqual(meta["first"], "Brian")
        self.assertEqual(meta["last"], "Herbert")
        self.assertEqual(meta["lang"], "en")
        self.assertEqual(meta["annotation"], "Arrakis desert planet.")
        self.assertIn("sci-fi", meta["genres"])

    def test_parse_comic_info_rejects_xxe(self):
        xxe = b"""<?xml version="1.0"?>
<!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>
<ComicInfo><Title>&xxe;</Title></ComicInfo>"""
        parsed = parse_comic_info_xml(xxe)
        self.assertEqual(parsed["meta"]["title"], "")

    def test_inspect_cbz_rejects_path_traversal(self):
        bad_cbz = os.path.join(self.tmp_dir, "evil.cbz")
        with zipfile.ZipFile(bad_cbz, "w") as zf:
            zf.writestr("../escape.png", _make_png_bytes())
        with self.assertRaises(ValueError):
            inspect_cbz(bad_cbz)

    def test_save_cbz_metadata_preserves_extra_tags_and_replaces_cover(self):
        xml = b"""<?xml version="1.0" encoding="utf-8"?>
<ComicInfo>
  <Title>Old Title</Title>
  <Publisher>Dark Horse</Publisher>
  <Manga>YesAndRightToLeft</Manga>
</ComicInfo>"""
        cbz_path = _create_cbz(
            os.path.join(self.tmp_dir, "berserk.cbz"),
            pages={"001.png": _make_png_bytes((255, 0, 0)), "002.png": _make_png_bytes((0, 255, 0))},
            comic_info_xml=xml,
        )
        new_meta = {
            "title": "Berserk Vol. 1",
            "first": "Kentaro",
            "last": "Miura",
            "series": "Berserk",
            "num": "1",
            "lang": "ru",
            "genres": ["sf_fantasy"],
            "annotation": "Black Swordsman",
        }
        new_cover = _make_jpg_bytes((10, 20, 200), size=(40, 60))
        ok = save_cbz_metadata_to_source(
            cbz_path,
            new_meta,
            cover_bytes=new_cover,
            cover_mime="image/jpeg",
            cover_modified=True,
        )
        self.assertTrue(ok)

        with zipfile.ZipFile(cbz_path, "r") as zf:
            self.assertIsNone(zf.testzip())
            raw_xml = zf.read("ComicInfo.xml")
            root = ET.fromstring(raw_xml)
            self.assertEqual(root.findtext("Title"), "Berserk Vol. 1")
            self.assertEqual(root.findtext("Series"), "Berserk")
            self.assertEqual(root.findtext("Number"), "1")
            self.assertEqual(root.findtext("Writer"), "Kentaro Miura")
            self.assertEqual(root.findtext("Publisher"), "Dark Horse")
            self.assertEqual(root.findtext("Manga"), "YesAndRightToLeft")

        reloaded = inspect_cbz(cbz_path)
        self.assertEqual(reloaded["meta"]["title"], "Berserk Vol. 1")
        self.assertEqual(reloaded["cover_bytes"], new_cover)
        self.assertEqual(reloaded["cover_mime"], "image/jpeg")

    def test_save_book_changes_to_source_dispatches_cbz(self):
        cbz_path = _create_cbz(os.path.join(self.tmp_dir, "dispatch.cbz"))
        book_data = {
            "path": cbz_path,
            "archive_entry": None,
            "source_format": "CBZ",
            "is_comic": True,
            "meta": {"title": "Updated Issue", "first": "Alan", "last": "Moore", "series": "Watchmen", "num": "1"},
            "cover_modified": False,
        }
        saved_path = save_book_changes_to_source(book_data)
        self.assertEqual(saved_path, cbz_path)
        self.assertEqual(book_data["meta"]["title"], "Updated Issue")
        self.assertEqual(book_data["meta"]["series"], "Watchmen")

        # Verify ComicInfo.xml was created inside the archive
        info = inspect_cbz(cbz_path)
        self.assertEqual(info["comic_info_entry"], "ComicInfo.xml")
        self.assertEqual(info["meta"]["title"], "Updated Issue")

    def test_build_comic_info_xml_page_count(self):
        xml_bytes = build_comic_info_xml({"title": "Test"}, page_count=12)
        root = ET.fromstring(xml_bytes)
        self.assertEqual(root.findtext("Title"), "Test")
        self.assertEqual(root.findtext("PageCount"), "12")


class ComicCbzDeliveryAndIntegrationTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def test_kobo_and_network_mime_and_metadata(self):
        xml = b"""<ComicInfo><Title>Akira 1</Title><Series>Akira</Series><Number>1</Number><Writer>Katsuhiro Otomo</Writer><Genre>Cyberpunk</Genre></ComicInfo>"""
        cbz_path = _create_cbz(os.path.join(self.tmp_dir, "akira_01.cbz"), comic_info_xml=xml)

        self.assertEqual(_kobo_mime_type(cbz_path), "application/x-cbz")
        self.assertEqual(_guess_mime(cbz_path), "application/vnd.comicbook+zip")
        self.assertEqual(guess_ebook_mime(cbz_path), "application/vnd.comicbook+zip")

        raw_kobo = extract_cbz_metadata_for_kobo(cbz_path)
        self.assertEqual(raw_kobo["series"], "Akira")
        self.assertEqual(raw_kobo["series_index"], "1")
        self.assertEqual(raw_kobo["author"], "Katsuhiro Otomo")

        kobo_meta = extract_book_metadata_for_kobo(cbz_path)
        self.assertEqual(kobo_meta["title"], "Akira 1")
        self.assertEqual(kobo_meta["series"], "Akira")
        self.assertEqual(kobo_meta["series_index"], "1")

        collected = collect_sync_book_files(self.tmp_dir)
        self.assertEqual(collected, [os.path.abspath(cbz_path)])

    def test_settings_services_direct_delivery_for_cbz(self):
        cbz_path = _create_cbz(os.path.join(self.tmp_dir, "direct.cbz"))
        comic_item = {
            "path": cbz_path,
            "source_format": "CBZ",
            "is_comic": True,
            "meta": {"title": "Direct Comic", "series": "Heroes", "num": "2"},
        }
        files_data = {"item-1": comic_item}
        settings = {"output_format": "kepub", "device_sync_delete_after_send": "true"}

        pending = collect_unconverted_queue_items(settings, files_data, "kepub")
        self.assertEqual(pending, [])

        ready = collect_existing_queue_output_files(settings, files_data, "kepub")
        self.assertEqual(ready, [os.path.abspath(cbz_path)])

        plan = partition_items_for_reader_send([comic_item], settings, "kepub")
        self.assertEqual(plan.pending_items, [])
        self.assertEqual(plan.existing_files, [os.path.abspath(cbz_path)])

        meta_map = build_sync_book_metadata_map(settings, files_data)
        self.assertIn("direct.cbz", meta_map)
        self.assertEqual(meta_map["direct.cbz"]["series"], "Heroes")

    def test_lan_html_and_opds_omit_convert_for_cbz(self):
        cbz_path = _create_cbz(os.path.join(self.tmp_dir, "lan_comic.cbz"))
        qbook = LanQueueBook(
            item_id="c1",
            title="LAN Comic",
            author="Author Name",
            series="Run",
            num="3",
            source_format="CBZ",
            target_format="epub3",
            target_filename="lan_comic.cbz",
            ready_paths=(),
            source_path=cbz_path,
            archive_entry=None,
            cover_bytes=None,
            cover_mime=None,
            book_snapshot={},
        )
        html_bytes = render_queue_html([qbook], app_name="FBC GUI", prefix="", can_convert=True, opds_enabled=True)
        html_text = html_bytes.decode("utf-8")
        self.assertNotIn("mode=convert", html_text)
        self.assertIn("mode=source", html_text)

        opds_bytes = render_queue_acquisition_feed(
            "",
            [qbook],
            can_convert=True,
            guess_mime_fn=guess_ebook_mime,
        )
        opds_text = opds_bytes.decode("utf-8")
        self.assertNotIn("mode=convert", opds_text)
        self.assertIn("mode=source", opds_text)
        self.assertIn("application/vnd.comicbook+zip", opds_text)

    def test_book_bg_snapshot_preserves_comic_flags(self):
        snap = BookBgSnapshot.from_book_data(
            {"path": "/tmp/a.cbz", "source_format": "CBZ", "is_comic": True, "page_count": 24, "meta": {"title": "A"}},
            item_id="id1",
        )
        self.assertTrue(snap.is_comic)
        self.assertEqual(snap.page_count, 24)
        d = snap.to_dict()
        self.assertTrue(d["is_comic"])
        self.assertEqual(d["page_count"], 24)

    def test_ipc_manager_allows_cbz(self):
        from core.workers.ipc_manager import SingleInstanceManager

        self.assertIn(".cbz", SingleInstanceManager._ALLOWED_IPC_EXTENSIONS)

    def test_file_import_worker_imports_cbz_without_fb2_parsing(self):
        from core.workers.import_workers import FileImportWorker

        cbz_path = _create_cbz(os.path.join(self.tmp_dir, "worker_issue.cbz"))
        worker = FileImportWorker([cbz_path])
        captured = []
        worker.finished_import.connect(lambda imp, canc, skp: captured.append((imp, canc, skp)))
        worker.run()

        self.assertEqual(len(captured), 1)
        imported, cancelled, skipped = captured[0]
        self.assertFalse(cancelled)
        self.assertEqual(skipped, [])
        self.assertEqual(len(imported), 1)
        entry = imported[0]
        self.assertTrue(entry["is_comic"])
        self.assertEqual(entry["source_format"], "CBZ")
        self.assertEqual(entry["page_count"], 3)
        self.assertIsNotNone(entry["cover_bytes"])

    def test_ui_context_menu_and_conversion_gating_for_cbz(self):
        from PyQt6.QtCore import Qt

        from ui.controllers.conversion_controller import ConversionController
        from ui.controllers.queue_table_menus import QueueTableMenusMixin

        class _FakeItem:
            def __init__(self, iid):
                self._iid = iid

            def data(self, role):
                return self._iid if role == Qt.ItemDataRole.UserRole else None

        class _FakeTable:
            def item(self, row, col):
                return _FakeItem("comic-1") if (row == 0 and col == 0) else None

        class _DummyMenuHost(QueueTableMenusMixin):
            table = _FakeTable()
            files_data = {"comic-1": {"path": "/tmp/x.cbz", "source_format": "CBZ", "is_comic": True}}

            def _rows_can_reload_meta_from_file(self, _rows):
                return False

            def _rows_can_apply_library_meta(self, _rows):
                return False

            convert_selected = MagicMock()
            inspect_book_row = MagicMock()
            clean_books_rows = MagicMock()
            edit_book_row = MagicMock()
            batch_edit_rows = MagicMock()
            lookup_book_metadata_row = MagicMock()
            open_cover_studio_rows = MagicMock()
            open_xray_dialog_row = MagicMock()
            open_audiobook_dialog_row = MagicMock()
            save_rows_to_source = MagicMock()
            organize_fb2_rows = MagicMock()
            merge_omnibus_rows = MagicMock()
            autonumber_series_rows = MagicMock()
            move_selected_rows = MagicMock()
            remove_book_rows = MagicMock()

        host = _DummyMenuHost()
        specs = host._build_table_context_menu_spec([0], 0, "comic-1")
        labels = [s.label for s in specs if not s.separator]
        # Text-only actions must be omitted for CBZ
        from core.i18n import tr

        self.assertNotIn(tr("converter.ctx_convert_selected"), labels)
        self.assertNotIn(tr("converter.ctx_inspect"), labels)
        self.assertNotIn(tr("converter.ctx_clean_menu"), labels)
        self.assertNotIn(tr("converter.ctx_xray_wordwise"), labels)
        self.assertNotIn(tr("converter.ctx_export_audiobook"), labels)
        self.assertNotIn(tr("converter.ctx_organize_fb2"), labels)
        # Supported actions must stay present
        self.assertIn(tr("converter.ctx_edit"), labels)
        self.assertIn(tr("converter.ctx_cover_studio"), labels)
        self.assertIn(tr("converter.ctx_save_source"), labels)
        self.assertIn(tr("converter.ctx_delete"), labels)

        # ConversionController._run_conversion must not invoke fb2cng for CBZ-only list
        class _DummyConvHost(ConversionController):
            fbc_cmd = "/nonexistent/fbc"

        conv_host = _DummyConvHost()
        with patch("ui.controllers.conversion_controller.show_themed_message") as mock_msg:
            res = conv_host._run_conversion(
                [{"item_id": "comic-1", "path": "/tmp/x.cbz", "source_format": "CBZ", "is_comic": True}]
            )
            self.assertIsNone(res)
            mock_msg.assert_called_once()


if __name__ == "__main__":
    unittest.main()
