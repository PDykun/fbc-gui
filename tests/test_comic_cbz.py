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
            app_settings = {"output_format": "kfx"}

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
        # Text-only actions and unsupported KFX conversion must be omitted for CBZ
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

        # When output_format is EPUB3/KEPUB3/PDF, ctx_convert_selected IS shown for CBZ
        host.app_settings = {"output_format": "epub3"}
        specs_epub = host._build_table_context_menu_spec([0], 0, "comic-1")
        labels_epub = [s.label for s in specs_epub if not s.separator]
        self.assertIn(tr("converter.ctx_convert_selected"), labels_epub)
        self.assertNotIn(tr("converter.ctx_debug_convert"), labels_epub)

        # ConversionController._run_conversion rejects CBZ for unsupported formats (e.g. kfx)
        class _DummyConvHost(ConversionController):
            fbc_cmd = "/nonexistent/fbc"
            app_settings = {"output_format": "kfx"}

        conv_host = _DummyConvHost()
        with patch("ui.controllers.conversion_controller.show_themed_message") as mock_msg:
            res = conv_host._run_conversion(
                [{"item_id": "comic-1", "path": "/tmp/x.cbz", "source_format": "CBZ", "is_comic": True}]
            )
            self.assertIsNone(res)
            mock_msg.assert_called_once()


class ComicCbzConverterStage2Test(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def test_format_checks_and_rtl_resolution(self):
        from core.comic_converter import is_comic_convertible_format, resolve_comic_rtl

        for fmt in ("epub2", "epub3", "kepub", "kepub3", "pdf", "EPUB3", "PDF"):
            self.assertTrue(is_comic_convertible_format(fmt))
        for fmt in ("kfx", "azw3", "azw8", "txt", "md", "", None):
            self.assertFalse(is_comic_convertible_format(fmt))

        self.assertTrue(resolve_comic_rtl("Yes", "auto"))
        self.assertTrue(resolve_comic_rtl("YesAndRightToLeft", "auto"))
        self.assertFalse(resolve_comic_rtl("No", "auto"))
        self.assertFalse(resolve_comic_rtl("Yes", "ltr"))
        self.assertTrue(resolve_comic_rtl("No", "rtl"))

    def test_trim_page_margins_and_fit_screen(self):
        from core.comic_converter import fit_image_to_screen, trim_page_margins

        # White 200x300 page with a dark 100x160 artwork box in the center
        im = Image.new("RGB", (200, 300), (255, 255, 255))
        for x in range(50, 150):
            for y in range(70, 230):
                im.putpixel((x, y), (30, 40, 50))
        cropped = trim_page_margins(im, pad_px=4)
        self.assertLess(cropped.width, 130)
        self.assertLess(cropped.height, 190)
        self.assertGreaterEqual(cropped.width, 100)
        self.assertGreaterEqual(cropped.height, 160)

        # Blank page must not be collapsed
        blank = Image.new("RGB", (200, 300), (255, 255, 255))
        self.assertEqual(trim_page_margins(blank).size, (200, 300))

        # Fit screen downscales preserving aspect ratio, never upscales
        big = Image.new("RGB", (2000, 3000), (100, 100, 100))
        fitted = fit_image_to_screen(big, 1000, 1200)
        self.assertEqual(fitted.size, (800, 1200))

        small = Image.new("RGB", (400, 600), (100, 100, 100))
        self.assertEqual(fit_image_to_screen(small, 1000, 1200).size, (400, 600))

    def test_convert_cbz_to_fixed_layout_epub3_with_manga_rtl_and_eink(self):
        from core.comic_converter import convert_comic_file

        xml = b"""<?xml version="1.0" encoding="utf-8"?>
<ComicInfo>
  <Title>Blame! Vol 1</Title>
  <Series>Blame!</Series>
  <Number>1</Number>
  <Writer>Tsutomu Nihei</Writer>
  <LanguageISO>en</LanguageISO>
  <Manga>YesAndRightToLeft</Manga>
</ComicInfo>"""
        page1 = _make_png_bytes((220, 40, 40), size=(600, 900))
        page2 = _make_png_bytes((40, 180, 60), size=(600, 900))
        cbz_path = _create_cbz(
            os.path.join(self.tmp_dir, "blame_01.cbz"),
            pages={"01.png": page1, "02.png": page2},
            comic_info_xml=xml,
        )
        out_dir = os.path.join(self.tmp_dir, "out")
        data = {
            "path": cbz_path,
            "source_format": "CBZ",
            "is_comic": True,
            "meta": {
                "title": "Blame! Vol 1",
                "first": "Tsutomu",
                "last": "Nihei",
                "series": "Blame!",
                "num": "1",
                "lang": "en",
            },
        }
        settings = {
            "comic_fit_screen": "true",
            "comic_crop_margins": "false",
            "comic_manga_rtl": "auto",
            "screen_width": "300",
            "screen_height": "450",
            "screen_dpi": "300",
        }
        claimed = set()
        created = convert_comic_file(
            data,
            out_dir,
            "epub3",
            app_settings=settings,
            claimed_outputs=claimed,
            image_color_profile="eink_bw",
            jpeg_quality=85,
        )
        self.assertEqual(len(created), 1)
        epub_path = created[0]
        self.assertTrue(epub_path.endswith(".epub"))
        self.assertTrue(os.path.isfile(epub_path))

        with zipfile.ZipFile(epub_path, "r") as zf:
            self.assertIsNone(zf.testzip())
            infos = zf.infolist()
            self.assertEqual(infos[0].filename, "mimetype")
            self.assertEqual(infos[0].compress_type, zipfile.ZIP_STORED)
            self.assertEqual(zf.read("mimetype"), b"application/epub+zip")
            names = set(zf.namelist())
            self.assertIn("META-INF/container.xml", names)
            self.assertIn("OEBPS/content.opf", names)
            self.assertIn("OEBPS/nav.xhtml", names)
            self.assertIn("OEBPS/toc.ncx", names)
            self.assertIn("OEBPS/xhtml/page_0001.xhtml", names)
            self.assertIn("OEBPS/xhtml/page_0002.xhtml", names)

            opf = zf.read("OEBPS/content.opf").decode("utf-8")
            self.assertIn("pre-paginated", opf)
            self.assertIn('page-progression-direction="rtl"', opf)
            self.assertIn("Blame! Vol 1", opf)
            self.assertIn("Tsutomu Nihei", opf)

            # Verify screen fitting was applied to page image
            img_entry = next(n for n in names if n.startswith("OEBPS/images/page_0001."))
            with Image.open(io.BytesIO(zf.read(img_entry))) as im:
                self.assertEqual(im.size, (300, 450))

        # Second conversion into same claimed_outputs must avoid filename collision
        created2 = convert_comic_file(
            data,
            out_dir,
            "epub3",
            app_settings=settings,
            claimed_outputs=claimed,
        )
        self.assertEqual(len(created2), 1)
        self.assertNotEqual(created2[0], epub_path)
        self.assertTrue(created2[0].endswith(" (2).epub"))

    def test_convert_cbz_to_kepub3_and_pdf(self):
        from core.comic_converter import convert_comic_file

        cbz_path = _create_cbz(
            os.path.join(self.tmp_dir, "issue_01.cbz"),
            pages={"p1.png": _make_png_bytes((200, 100, 50), (120, 180)), "p2.jpg": _make_jpg_bytes((50, 100, 200), (120, 180))},
        )
        out_dir = os.path.join(self.tmp_dir, "out_multi")
        data = {
            "path": cbz_path,
            "source_format": "CBZ",
            "is_comic": True,
            "meta": {"title": "Issue 1", "last": "Artist"},
        }

        kepub_files = convert_comic_file(data, out_dir, "kepub3", app_settings={"comic_manga_rtl": "ltr"})
        self.assertEqual(len(kepub_files), 1)
        self.assertTrue(kepub_files[0].endswith(".kepub.epub"))
        with zipfile.ZipFile(kepub_files[0], "r") as zf:
            opf = zf.read("OEBPS/content.opf").decode("utf-8")
            self.assertIn('page-progression-direction="ltr"', opf)

        pdf_files = convert_comic_file(data, out_dir, "pdf", app_settings={"screen_dpi": "229"})
        self.assertEqual(len(pdf_files), 1)
        self.assertTrue(pdf_files[0].endswith(".pdf"))
        with open(pdf_files[0], "rb") as fh:
            header = fh.read(5)
        self.assertEqual(header, b"%PDF-")

    def test_convert_cbz_cancellation_and_unsupported_format(self):
        import threading

        from core.comic_converter import convert_comic_file
        from core.fb2.common import ConversionCancelledError

        cbz_path = _create_cbz(os.path.join(self.tmp_dir, "cancel.cbz"))
        data = {"path": cbz_path, "source_format": "CBZ", "is_comic": True, "meta": {"title": "Cancel"}}

        cancel_ev = threading.Event()
        cancel_ev.set()
        with self.assertRaises(ConversionCancelledError):
            convert_comic_file(data, self.tmp_dir, "epub3", cancel_event=cancel_ev)

        with self.assertRaises(ValueError):
            convert_comic_file(data, self.tmp_dir, "kfx")

    def test_conversion_worker_dispatches_cbz_without_fbc_cmd(self):
        from core.workers.conversion_worker import ConversionWorker

        cbz_path = _create_cbz(os.path.join(self.tmp_dir, "worker_conv.cbz"))
        out_dir = os.path.join(self.tmp_dir, "worker_out")
        os.makedirs(out_dir, exist_ok=True)
        item = {
            "item_id": "cbz-1",
            "path": cbz_path,
            "source_format": "CBZ",
            "is_comic": True,
            "meta": {"title": "Worker Comic", "last": "Author"},
        }
        worker = ConversionWorker(
            items=[item],
            selected_format="epub3",
            save_mode="custom",
            custom_dir=out_dir,
            title_style_params={},
            compression=None,
            email_enabled=False,
            app_settings={"comic_fit_screen": "true", "comic_crop_margins": "false", "comic_manga_rtl": "auto"},
            fbc_cmd="",
            fbc_config="",
        )
        results = []
        worker.finished_all.connect(lambda *args: results.append(args))
        worker.run()

        self.assertEqual(len(results), 1)
        success_count, converted_files, convert_errors, _email_err, cancelled, _failed = results[0]
        self.assertFalse(cancelled)
        self.assertEqual(convert_errors, [])
        self.assertEqual(success_count, 1)
        self.assertEqual(len(converted_files), 1)
        self.assertTrue(converted_files[0].endswith(".epub"))
        self.assertTrue(os.path.isfile(converted_files[0]))

    def test_queue_target_cell_and_config_defaults(self):
        from core.config_defaults import get_default_app_settings
        from ui.controllers.queue_table_view import QueueTableViewMixin

        defaults = get_default_app_settings()
        self.assertEqual(defaults["comic_fit_screen"], "true")
        self.assertEqual(defaults["comic_crop_margins"], "false")
        self.assertEqual(defaults["comic_manga_rtl"], "auto")

        class _DummyTableHost(QueueTableViewMixin):
            def __init__(self, fmt):
                self.app_settings = {"output_format": fmt}

            def simulate_fbc_target(self, meta):
                return f"{meta.get('title')}.{self.app_settings['output_format']}"

        comic_data = {"path": "/tmp/vol1.cbz", "source_format": "CBZ", "is_comic": True, "meta": {"title": "Vol 1"}}
        self.assertEqual(_DummyTableHost("epub3")._format_target_cell_text(comic_data), "Vol 1.epub3")
        self.assertEqual(_DummyTableHost("pdf")._format_target_cell_text(comic_data), "Vol 1.pdf")
        self.assertEqual(_DummyTableHost("kfx")._format_target_cell_text(comic_data), "vol1.cbz")


class ComicCbrAndEcosystemStage3Test(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def _create_zip_as_cbr(self, filename: str = "issue.cbr", comic_info_xml: bytes | None = None) -> str:
        path = os.path.join(self.tmp_dir, filename)
        pages = {
            "__MACOSX/._01.png": b"junk",
            "page10.png": _make_png_bytes((10, 10, 10)),
            "page2.png": _make_png_bytes((20, 200, 20)),
            "page1.png": _make_png_bytes((220, 30, 30)),
        }
        return _create_cbz(path, pages=pages, comic_info_xml=comic_info_xml)

    def test_cbr_magic_detection_and_entry_validation(self):
        from core.comic_rar import (
            RAR4_MAGIC,
            RAR5_MAGIC,
            CbrSecurityError,
            _validate_archive_entry_name,
            is_rar_file,
            is_valid_cbr_file,
            is_zip_renamed_as_cbr,
        )

        rar4_path = os.path.join(self.tmp_dir, "v4.cbr")
        with open(rar4_path, "wb") as fh:
            fh.write(RAR4_MAGIC + b"\x00" * 16)
        self.assertTrue(is_rar_file(rar4_path))
        self.assertFalse(is_zip_renamed_as_cbr(rar4_path))
        self.assertTrue(is_valid_cbr_file(rar4_path))

        rar5_path = os.path.join(self.tmp_dir, "v5.cbr")
        with open(rar5_path, "wb") as fh:
            fh.write(RAR5_MAGIC + b"\x00" * 16)
        self.assertTrue(is_rar_file(rar5_path))
        self.assertTrue(is_valid_cbr_file(rar5_path))

        zip_cbr = self._create_zip_as_cbr("renamed.cbr")
        self.assertFalse(is_rar_file(zip_cbr))
        self.assertTrue(is_zip_renamed_as_cbr(zip_cbr))
        self.assertTrue(is_valid_cbr_file(zip_cbr))

        bad_path = os.path.join(self.tmp_dir, "text.cbr")
        with open(bad_path, "wb") as fh:
            fh.write(b"not an archive")
        self.assertFalse(is_valid_cbr_file(bad_path))

        self.assertEqual(_validate_archive_entry_name("ch1/001.jpg"), "ch1/001.jpg")
        parent_seg = chr(46) * 2
        with self.assertRaises(CbrSecurityError):
            _validate_archive_entry_name(f"{parent_seg}/escape.jpg")
        with self.assertRaises(CbrSecurityError):
            _validate_archive_entry_name("/abs/page.jpg")

    def test_convert_cbr_to_cbz_and_collision_handling(self):
        from core.comic_rar import (
            RAR5_MAGIC,
            CbrExtractorNotFoundError,
            convert_cbr_to_cbz,
            resolve_cbz_output_path,
        )

        xml = b"<ComicInfo><Title>Saga #1</Title><Series>Saga</Series><Number>1</Number></ComicInfo>"
        cbr_path = self._create_zip_as_cbr("saga_01.cbr", comic_info_xml=xml)
        out_cbz = convert_cbr_to_cbz(cbr_path, output_dir=self.tmp_dir)
        self.assertTrue(out_cbz.endswith("saga_01.cbz"))
        self.assertTrue(os.path.isfile(out_cbz))

        with zipfile.ZipFile(out_cbz, "r") as zf:
            self.assertIsNone(zf.testzip())
            names = zf.namelist()
            self.assertIn("ComicInfo.xml", names)
            self.assertNotIn("__MACOSX/._01.png", names)
            self.assertEqual([n for n in names if n.endswith(".png")], ["page1.png", "page2.png", "page10.png"])

        next_path = resolve_cbz_output_path(cbr_path, output_dir=self.tmp_dir)
        self.assertTrue(next_path.endswith("saga_01 (1).cbz"))

        rar_path = os.path.join(self.tmp_dir, "real.cbr")
        with open(rar_path, "wb") as fh:
            fh.write(RAR5_MAGIC + b"\x00" * 16)
        with patch("core.comic_rar.find_cbr_extractor", return_value=None):
            with self.assertRaises(CbrExtractorNotFoundError):
                convert_cbr_to_cbz(rar_path, output_dir=self.tmp_dir)

    def test_cbr_importer_converter_readonly_and_ecosystem_wiring(self):
        from core.comic_converter import convert_comic_file
        from core.comic_importer import inspect_cbr, inspect_comic
        from core.watch_rules import WATCH_SUPPORTED_EXTS, is_file_readable_and_ready
        from core.workers.ipc_manager import SingleInstanceManager

        self.assertIn(".cbr", SUPPORTED_BOOK_EXTENSIONS)
        self.assertIn(".cbr", EBOOK_SYNC_EXTENSIONS)
        self.assertIn(".cbz", WATCH_SUPPORTED_EXTS)
        self.assertIn(".cbr", WATCH_SUPPORTED_EXTS)
        self.assertIn(".cbr", SingleInstanceManager._ALLOWED_IPC_EXTENSIONS)
        self.assertEqual(detect_source_format("Issue.cbr"), "CBR")
        self.assertTrue(is_comic_path("Issue.CBR"))
        self.assertEqual(_kobo_mime_type("Issue.cbr"), "application/x-cbr")
        self.assertEqual(_guess_mime("Issue.cbr"), "application/vnd.comicbook-rar")
        self.assertEqual(guess_ebook_mime("Issue.cbr"), "application/vnd.comicbook-rar")

        xml = b"<ComicInfo><Title>Sandman 1</Title><Writer>Neil Gaiman</Writer></ComicInfo>"
        cbr_path = self._create_zip_as_cbr("sandman_01.cbr", comic_info_xml=xml)
        self.assertTrue(is_file_readable_and_ready(cbr_path))

        info = inspect_cbr(cbr_path)
        self.assertEqual(info["page_count"], 3)
        self.assertEqual(info["meta"]["title"], "Sandman 1")
        self.assertEqual(inspect_comic(cbr_path)["meta"]["title"], "Sandman 1")

        # .cbr is read-only for metadata save-back
        with self.assertRaises(RuntimeError):
            save_book_changes_to_source(
                {
                    "path": cbr_path,
                    "source_format": "CBR",
                    "is_comic": True,
                    "meta": {"title": "Edited"},
                }
            )

        # Transparent .cbr -> epub3 and pdf conversion
        out_dir = os.path.join(self.tmp_dir, "cbr_out")
        book_data = {
            "path": cbr_path,
            "source_format": "CBR",
            "is_comic": True,
            "meta": {"title": "Sandman 1", "first": "Neil", "last": "Gaiman"},
        }
        epub_res = convert_comic_file(book_data, out_dir, "epub3", app_settings={})
        self.assertEqual(len(epub_res), 1)
        self.assertTrue(epub_res[0].endswith(".epub"))

        pdf_res = convert_comic_file(book_data, out_dir, "pdf", app_settings={})
        self.assertEqual(len(pdf_res), 1)
        self.assertTrue(pdf_res[0].endswith(".pdf"))

    def test_fbc_cli_comic_convert_and_watch_without_fbc(self):
        import fbc_cli

        parser = fbc_cli.build_parser()
        args_cbz = parser.parse_args(["convert", "issue.cbr", "--to", "cbz"])
        self.assertEqual(args_cbz.to, "cbz")

        cbr_path = self._create_zip_as_cbr("cli_comic.cbr")
        out_dir = os.path.join(self.tmp_dir, "cli_out")
        os.makedirs(out_dir, exist_ok=True)

        from core.watch_folder import WatchStateStore

        cli_data_dir = os.path.join(self.tmp_dir, "cli_data")
        os.makedirs(cli_data_dir, exist_ok=True)

        # .cbr -> .cbz without fbc binary
        args1 = parser.parse_args(["--data-dir", cli_data_dir, "convert", cbr_path, "--to", "cbz", "--out", out_dir])
        with patch("fbc_cli.resolve_local_fbc", return_value=None):
            rc = fbc_cli.cmd_convert(args1)
        self.assertEqual(rc, 0)
        self.assertTrue(os.path.isfile(os.path.join(out_dir, "cli_comic.cbz")))

        # .cbz -> .epub3 without fbc binary
        cbz_path = os.path.join(out_dir, "cli_comic.cbz")
        out_epub_dir = os.path.join(self.tmp_dir, "cli_epub")
        args2 = parser.parse_args(["--data-dir", cli_data_dir, "convert", cbz_path, "--to", "epub3", "--out", out_epub_dir])
        with patch("fbc_cli.resolve_local_fbc", return_value=None):
            rc2 = fbc_cli.cmd_convert(args2)
        self.assertEqual(rc2, 0)
        epubs = [f for f in os.listdir(out_epub_dir) if f.endswith(".epub")]
        self.assertEqual(len(epubs), 1)

        # Headless watch pass with .cbz without fbc binary
        watch_in = os.path.join(self.tmp_dir, "watch_in")
        watch_out = os.path.join(self.tmp_dir, "watch_out")
        os.makedirs(watch_in, exist_ok=True)
        os.makedirs(watch_out, exist_ok=True)
        _create_cbz(os.path.join(watch_in, "watch_issue.cbz"))
        with patch("fbc_cli.resolve_local_fbc", return_value=None):
            rt = fbc_cli.load_cli_runtime(data_dir=cli_data_dir)
        rt["app_settings"]["output_format"] = "epub3"
        rt["app_settings"]["watch_folders"] = [
            {
                "id": "rule-comic",
                "name": "Comics",
                "enabled": True,
                "folder": watch_in,
                "output_dir": watch_out,
                "delivery_mode": "folder",
                "post_action": "keep",
                "recursive": False,
            }
        ]
        store = WatchStateStore(os.path.join(self.tmp_dir, "watch_state.json"))
        res = fbc_cli.run_watch_pass_headless(rt, store)
        self.assertEqual(res["converted"], 1)
        self.assertEqual(res["errors"], 0)
        self.assertEqual(len([f for f in os.listdir(watch_out) if f.endswith(".epub")]), 1)

    def test_online_libraries_opt_in_comics(self):
        from core.online_libraries.models import (
            FBC_SUPPORTED_ONLINE_FORMATS,
            MEDIA_TYPE_COMIC,
            MEDIA_TYPE_TEXT,
            LibrarySourceConfig,
            RemoteBook,
        )
        from core.online_libraries.services import (
            describe_book_status,
            filter_undownloaded_books,
            is_book_downloadable,
            summarize_selected_books,
        )

        self.assertIn("cbz", FBC_SUPPORTED_ONLINE_FORMATS)
        self.assertIn("cbr", FBC_SUPPORTED_ONLINE_FORMATS)

        default_cfg = LibrarySourceConfig(source_id="s1", provider_type="opds", name="Test")
        self.assertEqual(default_cfg.include_media_types, (MEDIA_TYPE_TEXT,))

        comic_book = RemoteBook(
            source_id="s1",
            remote_id="c-1",
            title="Comic Issue",
            media_type=MEDIA_TYPE_COMIC,
            available_formats=("cbz",),
            download_urls={"cbz": "https://example.test/c.cbz"},
        )
        self.assertTrue(comic_book.is_comic)

        # Default (allow_comics=False): skipped
        self.assertFalse(is_book_downloadable(comic_book))
        self.assertEqual(describe_book_status(comic_book)[0], "online_lib.status_comic_skipped")
        self.assertEqual(filter_undownloaded_books([comic_book]), [])

        # Opt-in (allow_comics=True): downloadable
        self.assertTrue(is_book_downloadable(comic_book, allow_comics=True))
        self.assertEqual(describe_book_status(comic_book, allow_comics=True)[0], "online_lib.status_cloud")
        self.assertEqual(filter_undownloaded_books([comic_book], allow_comics=True), [comic_book])
        summary = summarize_selected_books([comic_book], allow_comics=True)
        self.assertEqual(summary.downloadable, [comic_book])
        self.assertEqual(summary.downloaded, [])

    def test_queue_context_menu_offers_cbr_to_cbz_and_hides_save_source(self):
        from PyQt6.QtCore import Qt

        from core.i18n import tr
        from ui.controllers.queue_table_menus import QueueTableMenusMixin

        class _FakeItem:
            def __init__(self, iid):
                self._iid = iid

            def data(self, role):
                return self._iid if role == Qt.ItemDataRole.UserRole else None

        class _FakeTable:
            def item(self, row, col):
                return _FakeItem("cbr-1") if (row == 0 and col == 0) else None

        class _DummyHost(QueueTableMenusMixin):
            table = _FakeTable()
            files_data = {"cbr-1": {"path": "/tmp/issue.cbr", "source_format": "CBR", "is_comic": True}}
            app_settings = {"output_format": "epub3"}

            def _rows_can_reload_meta_from_file(self, _rows):
                return False

            def _rows_can_apply_library_meta(self, _rows):
                return False

            convert_selected = MagicMock()
            convert_cbr_rows_to_cbz = MagicMock()
            edit_book_row = MagicMock()
            batch_edit_rows = MagicMock()
            lookup_book_metadata_row = MagicMock()
            open_cover_studio_rows = MagicMock()
            save_rows_to_source = MagicMock()
            autonumber_series_rows = MagicMock()
            move_selected_rows = MagicMock()
            remove_book_rows = MagicMock()

        host = _DummyHost()
        self.assertEqual(host._selection_cbr_rows([0]), [0])
        specs = host._build_table_context_menu_spec([0], 0, "cbr-1")
        labels = [s.label for s in specs if not s.separator]
        self.assertIn(tr("converter.ctx_cbr_to_cbz"), labels)
        self.assertNotIn(tr("converter.ctx_save_source"), labels)


class ComicOmnibusAndLibraryStage4Test(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def test_comic_info_bookmarks_and_manga_roundtrip(self):
        xml_bytes = build_comic_info_xml(
            {"title": "Omnibus Vol 1", "series": "Saga", "lang": "en"},
            page_count=6,
            manga="YesAndRightToLeft",
            page_bookmarks=[(0, "Issue 1"), (3, "Issue 2")],
        )
        parsed = parse_comic_info_xml(xml_bytes)
        self.assertEqual(parsed["manga"], "YesAndRightToLeft")
        self.assertEqual(parsed["page_count"], 6)
        self.assertEqual(parsed["front_cover_index"], 0)
        self.assertEqual(parsed["bookmarks"], [(0, "Issue 1"), (3, "Issue 2")])

    def test_merge_comics_to_omnibus_cbz_epub_kepub_pdf(self):
        from core.comic_omnibus import merge_comics_to_omnibus

        cbz1 = _create_cbz(
            os.path.join(self.tmp_dir, "issue1.cbz"),
            pages={
                "01.png": _make_png_bytes((200, 40, 40), (120, 180)),
                "02.png": _make_png_bytes((40, 200, 40), (120, 180)),
            },
            comic_info_xml=b"<ComicInfo><Title>Dawn</Title><Series>Chronicles</Series><Number>1</Number><Manga>YesAndRightToLeft</Manga></ComicInfo>",
        )
        cbr2 = _create_cbz(
            os.path.join(self.tmp_dir, "issue2.cbr"),
            pages={
                "01.png": _make_png_bytes((40, 40, 200), (120, 180)),
                "02.png": _make_png_bytes((200, 200, 40), (120, 180)),
                "03.png": _make_png_bytes((200, 40, 200), (120, 180)),
            },
            comic_info_xml=b"<ComicInfo><Title>Dusk</Title><Series>Chronicles</Series><Number>2</Number></ComicInfo>",
        )
        items = [
            {
                "path": cbz1,
                "source_format": "CBZ",
                "is_comic": True,
                "meta": {"title": "Dawn", "series": "Chronicles", "num": "1", "first": "Jane", "last": "Doe", "lang": "en"},
            },
            {
                "path": cbr2,
                "source_format": "CBR",
                "is_comic": True,
                "meta": {"title": "Dusk", "series": "Chronicles", "num": "2", "first": "Jane", "last": "Doe", "lang": "en"},
            },
        ]

        # 1. Merge into .cbz
        out_cbz = os.path.join(self.tmp_dir, "chronicles_omnibus.cbz")
        res_cbz = merge_comics_to_omnibus(items, out_cbz, default_omnibus_suffix="Omnibus")
        self.assertEqual(res_cbz["format"], "cbz")
        self.assertEqual(res_cbz["books_count"], 2)
        self.assertEqual(res_cbz["page_count"], 5)
        self.assertEqual(res_cbz["chapters"], [(0, "#1 — Dawn"), (2, "#2 — Dusk")])
        with zipfile.ZipFile(out_cbz, "r") as zf:
            self.assertIsNone(zf.testzip())
            info = inspect_cbz(out_cbz)
            self.assertEqual(info["page_count"], 5)
            self.assertEqual(info["manga"], "YesAndRightToLeft")
            self.assertEqual(info["bookmarks"], [(0, "#1 — Dawn"), (2, "#2 — Dusk")])

        # 2. Merge into Fixed-Layout .epub with multi-chapter TOC
        out_epub = os.path.join(self.tmp_dir, "chronicles_omnibus.epub")
        res_epub = merge_comics_to_omnibus(items, out_epub, default_omnibus_suffix="Omnibus")
        self.assertEqual(res_epub["format"], "epub3")
        with zipfile.ZipFile(out_epub, "r") as zf:
            self.assertIsNone(zf.testzip())
            nav = zf.read("OEBPS/nav.xhtml").decode("utf-8")
            ncx = zf.read("OEBPS/toc.ncx").decode("utf-8")
            opf = zf.read("OEBPS/content.opf").decode("utf-8")
            self.assertIn("#1 — Dawn", nav)
            self.assertIn("#2 — Dusk", nav)
            self.assertIn("xhtml/page_0001.xhtml", nav)
            self.assertIn("xhtml/page_0003.xhtml", nav)
            self.assertIn("#1 — Dawn", ncx)
            self.assertIn("#2 — Dusk", ncx)
            self.assertIn('page-progression-direction="rtl"', opf)

        # 3. Merge into .kepub.epub and .pdf
        out_kepub = os.path.join(self.tmp_dir, "chronicles_omnibus.kepub.epub")
        res_kepub = merge_comics_to_omnibus(items, out_kepub)
        self.assertEqual(res_kepub["format"], "kepub3")
        self.assertTrue(os.path.isfile(out_kepub))

        out_pdf = os.path.join(self.tmp_dir, "chronicles_omnibus.pdf")
        res_pdf = merge_comics_to_omnibus(items, out_pdf)
        self.assertEqual(res_pdf["format"], "pdf")
        with open(out_pdf, "rb") as fh:
            self.assertEqual(fh.read(5), b"%PDF-")

    def test_inpx_library_indexes_cbz_and_loads_preview(self):
        from core.inpx_library import InpxLibraryIndex
        from core.inpx_parser import load_book_preview_details, resolve_book_source
        from core.workers.import_workers import FileImportWorker

        lib_dir = os.path.join(self.tmp_dir, "inpx_lib")
        os.makedirs(lib_dir, exist_ok=True)
        xml = b"<ComicInfo><Title>Local Comic</Title><Summary>Comic summary text.</Summary></ComicInfo>"
        _create_cbz(os.path.join(lib_dir, "101.cbz"), comic_info_xml=xml)

        inpx_path = os.path.join(lib_dir, "comics.inpx")
        sep = "\x04"
        inp_line = (
            sep.join(
                [
                    "Moore,Alan:",
                    "sf_fantasy:",
                    "Local Comic",
                    "Watchmen",
                    "1",
                    "101",
                    "2048",
                    "101",
                    "0",
                    "cbz",
                    "2026-01-01",
                    "en",
                    "5",
                    "",
                ]
            )
            + "\n"
        )
        with zipfile.ZipFile(inpx_path, "w") as zf:
            zf.writestr("collection.info", "Comics Collection\n")
            zf.writestr("version.info", "1.0\n")
            zf.writestr("comics.inp", inp_line.encode("utf-8"))

        cache_db = os.path.join(self.tmp_dir, "inpx_cache.sqlite")
        idx = InpxLibraryIndex(cache_db)
        idx.build_index(inpx_path)
        res = idx.search_advanced(title="Local Comic")
        books = res["books"] if "books" in res else res["items"]
        self.assertEqual(res["total"], 1)
        self.assertEqual(books[0]["ext"], "cbz")

        src = resolve_book_source(inpx_path, books[0])
        self.assertIsNotNone(src)
        self.assertTrue(src["path"].endswith("101.cbz"))

        preview = load_book_preview_details(inpx_path, books[0])
        self.assertTrue(preview["found"])
        self.assertEqual(preview["annotation"], "Comic summary text.")
        self.assertIsNotNone(preview["cover_bytes"])

        worker = FileImportWorker([], explicit_entries=[src])
        captured = []
        worker.finished_import.connect(lambda imp, canc, skp: captured.append((imp, canc, skp)))
        worker.run()
        self.assertEqual(len(captured), 1)
        imported, cancelled, skipped = captured[0]
        self.assertFalse(cancelled)
        self.assertEqual(skipped, [])
        self.assertEqual(len(imported), 1)
        self.assertTrue(imported[0]["is_comic"])
        self.assertTrue(imported[0]["from_library"])

    def test_cover_studio_generates_missing_cover_for_comic_and_saves_to_cbz(self):
        from core.cover_studio import CoverSpec
        from ui.dialogs.cover_studio_workers import apply_cover_studio_to_books

        cbz_no_cov = _create_cbz(os.path.join(self.tmp_dir, "no_cover.cbz"))
        cbz_has_cov = _create_cbz(os.path.join(self.tmp_dir, "has_cover.cbz"))

        class _DummyUndoStack:
            def push(self, cmd):
                cmd.redo()

        class _DummyCoverTarget:
            app_settings = {"language": "ru", "device_profile": "kindle_paperwhite"}
            undo_stack = _DummyUndoStack()
            files_data = {
                "c1": {
                    "path": cbz_no_cov,
                    "source_format": "CBZ",
                    "is_comic": True,
                    "meta": {"title": "No Cover Issue", "last": "Author", "series": "Saga", "num": "1"},
                    "cover_bytes": None,
                    "cover_mime": None,
                    "cover_modified": False,
                },
                "c2": {
                    "path": cbz_has_cov,
                    "source_format": "CBZ",
                    "is_comic": True,
                    "meta": {"title": "Has Cover Issue", "last": "Author"},
                    "cover_bytes": _make_png_bytes(),
                    "cover_mime": "image/png",
                    "cover_modified": False,
                },
            }

            def _apply_book_snapshots(self, pairs):
                for iid, st in pairs:
                    self.files_data[iid].update(st)

            def refresh_cover_preview(self):
                pass

        target = _DummyCoverTarget()
        applied = apply_cover_studio_to_books(
            target,
            ["c1", "c2"],
            CoverSpec(),
            only_missing=True,
            background=False,
        )
        self.assertEqual(applied, 1)
        self.assertIsNotNone(target.files_data["c1"]["cover_bytes"])
        self.assertTrue(target.files_data["c1"]["cover_modified"])
        self.assertFalse(target.files_data["c2"]["cover_modified"])

        # Saving generated cover back into source .cbz succeeds
        save_book_changes_to_source(target.files_data["c1"])
        reloaded = inspect_cbz(cbz_no_cov)
        self.assertEqual(reloaded["cover_bytes"], target.files_data["c1"]["cover_bytes"])

    def test_queue_menu_enables_omnibus_for_multiple_comics_and_hides_for_mixed(self):
        from PyQt6.QtCore import Qt

        from core.i18n import tr
        from ui.controllers.queue_table_menus import QueueTableMenusMixin

        row_map = {0: "c1", 1: "c2", 2: "fb1"}

        class _FakeItem:
            def __init__(self, iid):
                self._iid = iid

            def data(self, role):
                return self._iid if role == Qt.ItemDataRole.UserRole else None

        class _FakeTable:
            def item(self, row, col):
                return _FakeItem(row_map[row]) if (row in row_map and col == 0) else None

        class _DummyHost(QueueTableMenusMixin):
            table = _FakeTable()
            files_data = {
                "c1": {"path": "/tmp/a.cbz", "source_format": "CBZ", "is_comic": True},
                "c2": {"path": "/tmp/b.cbr", "source_format": "CBR", "is_comic": True},
                "fb1": {"path": "/tmp/book.fb2", "source_format": "FB2", "is_comic": False},
            }
            app_settings = {"output_format": "epub3"}

            def _rows_can_reload_meta_from_file(self, _rows):
                return False

            def _rows_can_apply_library_meta(self, _rows):
                return False

            convert_selected = MagicMock()
            convert_cbr_rows_to_cbz = MagicMock()
            edit_book_row = MagicMock()
            batch_edit_rows = MagicMock()
            lookup_book_metadata_row = MagicMock()
            open_cover_studio_rows = MagicMock()
            save_rows_to_source = MagicMock()
            merge_omnibus_rows = MagicMock()
            autonumber_series_rows = MagicMock()
            move_selected_rows = MagicMock()
            remove_book_rows = MagicMock()

        host = _DummyHost()
        # 2 comics -> omnibus IS available
        specs_comics = host._build_table_context_menu_spec([0, 1], 0, "c1")
        labels_comics = [s.label for s in specs_comics if not s.separator]
        self.assertIn(tr("converter.ctx_merge_omnibus", count=2), labels_comics)

        # Mixed comic + FB2 -> omnibus is NOT available
        specs_mixed = host._build_table_context_menu_spec([0, 2], 0, "c1")
        labels_mixed = [s.label for s in specs_mixed if not s.separator]
        self.assertNotIn(tr("converter.ctx_merge_omnibus", count=2), labels_mixed)


    def test_comic_info_recovers_malformed_xml_and_respects_xxe_and_no_lxml(self):
        # 1. Битый ComicInfo.xml: голый &, управляющий символ и незакрытый тег Summary
        malformed = (
            b'<?xml version="1.0" encoding="utf-8"?>'
            b"<ComicInfo>"
            b"<Title>Tom & Jerry\x07</Title>"
            b"<Series>Classic & Fun</Series>"
            b"<Number>2</Number>"
            b"<Manga>YesAndRightToLeft</Manga>"
            b"<Summary>Unclosed summary"
            b"</ComicInfo>"
        )
        parsed = parse_comic_info_xml(malformed)
        self.assertTrue(parsed["valid_xml"])
        self.assertEqual(parsed["meta"]["title"], "Tom & Jerry")
        self.assertEqual(parsed["meta"]["series"], "Classic & Fun")
        self.assertEqual(parsed["meta"]["num"], "2")
        self.assertEqual(parsed["manga"], "YesAndRightToLeft")

        # 2. build_comic_info_xml сохраняет дополнительные теги (<Manga>) при восстановлении битого исходника
        rebuilt = build_comic_info_xml({"title": "Updated Title", "series": "Classic & Fun", "num": "2"}, existing_xml_bytes=malformed)
        root = ET.fromstring(rebuilt)
        self.assertEqual(root.findtext("Title"), "Updated Title")
        self.assertEqual(root.findtext("Manga"), "YesAndRightToLeft")

        # 3. Защита от XXE/DOCTYPE сохраняется даже при битом XML
        xxe_malformed = b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "1">]><ComicInfo><Title>&a;</ComicInfo>'
        self.assertFalse(parse_comic_info_xml(xxe_malformed)["valid_xml"])

        # 4. Graceful degradation при HAS_LXML=False: простой голый & чинится, а незакрытый тег безопасно возвращает valid_xml=False
        bare_amp = b"<ComicInfo><Title>A & B</Title></ComicInfo>"
        with patch("core.comic_importer.HAS_LXML", False):
            self.assertEqual(parse_comic_info_xml(bare_amp)["meta"]["title"], "A & B")
            self.assertFalse(parse_comic_info_xml(malformed)["valid_xml"])


if __name__ == "__main__":
    unittest.main()
