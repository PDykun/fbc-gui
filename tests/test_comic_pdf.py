"""Тесты поддержки PDF как входного формата для комиксов на базе pypdfium2."""

from __future__ import annotations

import os
import tempfile
import unittest
import zipfile

from PIL import Image, ImageDraw
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication, QTableWidget, QTableWidgetItem

from core.comic_converter import convert_comic_file
from core.comic_importer import (
    COMIC_EXTENSIONS,
    extract_cbz_metadata_for_kobo,
    inspect_comic,
    is_comic_book_data,
    is_comic_path,
)
from core.comic_layout import ComicTransformConfig
from core.comic_omnibus import merge_comics_to_omnibus
from core.comic_pdf import (
    HAS_PYPDFIUM2,
    PdfComicReader,
    convert_pdf_to_cbz,
    inspect_pdf_comic,
    is_pdf_path,
    is_valid_pdf_file,
)
from core.comic_preview import ComicPreviewSession
from core.fb2.metadata import save_book_changes_to_source
from core.fb2.xml_io import SUPPORTED_BOOK_EXTENSIONS, detect_source_format
from core.i18n import LOCALE, init_locale, tr
from core.online_libraries.local_folder_provider import (
    classify_local_file_format,
    extract_local_file_metadata,
    extract_local_file_preview,
)
from ui.controllers.queue_table_menus import QueueTableMenusMixin
from ui.dialogs.comic_preview_dialog import ComicPreviewDialog

_APP = QApplication.instance() or QApplication([])
_LOCALES_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "locales")
init_locale(_LOCALES_DIR, _LOCALES_DIR)
LOCALE.set_language("ru")


def _make_page_image(width: int, height: int, bg: tuple[int, int, int], accent: tuple[int, int, int]) -> Image.Image:
    im = Image.new("RGB", (width, height), bg)
    draw = ImageDraw.Draw(im)
    pad = max(12, min(width, height) // 10)
    draw.rectangle((pad, pad, width - pad, height - pad), fill=accent)
    return im


def _create_sample_comic_pdf(path: str) -> None:
    """Создаёт 4-страничный PDF-комикс: обложка, обычная стр., двойной разворот, webtoon-лента."""
    p0 = _make_page_image(600, 900, (255, 255, 255), (210, 60, 60))
    p1 = _make_page_image(600, 900, (255, 255, 255), (60, 120, 210))
    p2_spread = _make_page_image(1400, 900, (255, 255, 255), (60, 180, 90))
    p3_webtoon = _make_page_image(600, 2200, (255, 255, 255), (160, 80, 200))
    try:
        p0.save(
            path,
            "PDF",
            resolution=150.0,
            save_all=True,
            append_images=[p1, p2_spread, p3_webtoon],
            title="Test Manga PDF",
            author="Kenji Sato",
        )
    finally:
        for im in (p0, p1, p2_spread, p3_webtoon):
            im.close()


def _create_sample_cbz(path: str) -> None:
    import io

    with zipfile.ZipFile(path, "w") as zf:
        for idx, color in enumerate(((200, 50, 50), (50, 100, 200)), start=1):
            im = _make_page_image(500, 750, (255, 255, 255), color)
            buf = io.BytesIO()
            im.save(buf, format="JPEG", quality=88)
            im.close()
            zf.writestr(f"{idx:03d}.jpg", buf.getvalue())


class _DummyQueueHost(QueueTableMenusMixin):
    def __init__(self, rows_data: list[dict]) -> None:
        self.app_settings = {"output_format": "epub3", "ui_mode": "pro"}
        self.table = QTableWidget(len(rows_data), 2)
        self.files_data = {}
        for row_idx, data in enumerate(rows_data):
            iid = f"item_{row_idx}"
            self.files_data[iid] = data
            it0 = QTableWidgetItem(data.get("display_name", ""))
            it0.setData(Qt.ItemDataRole.UserRole, iid)
            self.table.setItem(row_idx, 0, it0)
            self.table.setItem(row_idx, 1, QTableWidgetItem(data.get("source_format", "")))

    def _rows_can_reload_meta_from_file(self, _rows):
        return False

    def _rows_can_apply_library_meta(self, _rows):
        return False

    def convert_selected(self, debug=False):
        pass

    def open_comic_preview_row(self, _row, _iid):
        pass

    def edit_book_row(self, _row, _iid):
        pass

    def batch_edit_rows(self, _rows):
        pass

    def lookup_book_metadata_row(self, _row, _iid):
        pass

    def open_cover_studio_rows(self, _rows):
        pass

    def save_rows_to_source(self, _rows):
        pass

    def organize_fb2_rows(self, _rows):
        pass

    def merge_omnibus_rows(self, _rows):
        pass

    def autonumber_series_rows(self, _rows):
        pass

    def move_selected_rows(self, _delta):
        pass

    def remove_book_rows(self, _rows):
        pass


@unittest.skipUnless(HAS_PYPDFIUM2, "pypdfium2 is not installed")
class TestComicPdf(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="fbc_test_comic_pdf_")
        self.tmp_dir = self._tmp.name
        self.pdf_path = os.path.join(self.tmp_dir, "Test_Manga_Vol01.pdf")
        _create_sample_comic_pdf(self.pdf_path)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_detection_and_extensions(self) -> None:
        self.assertIn(".pdf", COMIC_EXTENSIONS)
        self.assertIn(".pdf", SUPPORTED_BOOK_EXTENSIONS)
        self.assertTrue(is_pdf_path(self.pdf_path))
        self.assertTrue(is_comic_path(self.pdf_path))
        self.assertTrue(is_valid_pdf_file(self.pdf_path))
        self.assertEqual(detect_source_format(self.pdf_path), "PDF")
        self.assertTrue(is_comic_book_data({"path": self.pdf_path, "source_format": "PDF"}))

        fake_pdf = os.path.join(self.tmp_dir, "fake.pdf")
        with open(fake_pdf, "wb") as fh:
            fh.write(b"NOT A PDF DOCUMENT")
        self.assertFalse(is_valid_pdf_file(fake_pdf))
        with self.assertRaises(ValueError):
            PdfComicReader(fake_pdf)

    def test_reader_and_inspect_pdf_comic(self) -> None:
        with PdfComicReader(self.pdf_path) as reader:
            self.assertEqual(reader.page_count, 4)
            w0, h0 = reader.get_page_size(0)
            w2, h2 = reader.get_page_size(2)
            self.assertGreater(h0, w0)
            self.assertGreater(w2, h2)  # spread page

            raw_jpg = reader.render_page_bytes(0, target_dpi=120)
            self.assertTrue(raw_jpg.startswith(b"\xff\xd8"))
            with self.assertRaises(IndexError):
                reader.get_page_size(99)

        with self.assertRaises(RuntimeError):
            reader.get_page_size(0)

        info = inspect_comic(self.pdf_path)
        self.assertEqual(info["source_format"], "PDF")
        self.assertEqual(info["page_count"], 4)
        self.assertEqual(info["meta"]["title"], "Test Manga PDF")
        self.assertEqual(info["meta"]["first"], "Kenji")
        self.assertEqual(info["meta"]["last"], "Sato")
        self.assertIsNotNone(info["cover_bytes"])
        self.assertEqual(info["cover_mime"], "image/jpeg")

        kobo_meta = extract_cbz_metadata_for_kobo(self.pdf_path)
        self.assertEqual(kobo_meta["title"], "Test Manga PDF")
        self.assertEqual(kobo_meta["author"], "Kenji Sato")

    def test_preview_session_and_dialog_on_pdf(self) -> None:
        cfg = ComicTransformConfig(
            crop_margins=False,
            fit_screen=True,
            screen_width=800,
            screen_height=1200,
            spread_mode="split",
            webtoon_mode="auto",
        )
        with ComicPreviewSession(self.pdf_path) as session:
            self.assertEqual(session.page_count, 4)
            self.assertEqual(session.find_next_interesting_page(0), 2)
            self.assertEqual(session.find_next_interesting_page(2), 3)

            res_spread = session.render_preview_page(2, cfg, simulate_eink=False)
            self.assertTrue(res_spread.was_split)
            self.assertEqual(len(res_spread.outputs), 2)

            res_webtoon = session.render_preview_page(3, cfg, simulate_eink=False)
            self.assertTrue(res_webtoon.was_sliced)
            self.assertGreaterEqual(len(res_webtoon.outputs), 2)

        dlg = ComicPreviewDialog(
            comic_path=self.pdf_path,
            display_name=os.path.basename(self.pdf_path),
            app_settings={
                "screen_width": "800",
                "screen_height": "1200",
                "comic_spread_mode": "split",
                "comic_webtoon_mode": "auto",
            },
        )
        try:
            self.assertEqual(dlg.spin_page.maximum(), 4)
            dlg._on_find_interesting_page()
            self.assertEqual(dlg.spin_page.value(), 3)  # 1-based for page idx 2
        finally:
            dlg.close()
            dlg.deleteLater()

    def test_convert_pdf_to_epub_kepub_and_non_overwriting_pdf(self) -> None:
        info = inspect_pdf_comic(self.pdf_path)
        book_data = {
            "path": self.pdf_path,
            "display_name": os.path.basename(self.pdf_path),
            "source_format": "PDF",
            "is_comic": True,
            "meta": info["meta"],
            "cover_bytes": info["cover_bytes"],
            "cover_modified": False,
        }
        out_dir = os.path.join(self.tmp_dir, "out")
        os.makedirs(out_dir, exist_ok=True)
        settings = {
            "filename_mode": "source",
            "screen_width": "800",
            "screen_height": "1200",
            "comic_crop_margins": "false",
            "comic_fit_screen": "true",
            "comic_spread_mode": "split",
            "comic_webtoon_mode": "off",
        }

        created_epub = convert_comic_file(book_data, out_dir, "epub3", app_settings=settings)
        self.assertEqual(len(created_epub), 1)
        self.assertTrue(created_epub[0].endswith(".epub"))
        with zipfile.ZipFile(created_epub[0], "r") as zf:
            names = zf.namelist()
            xhtml_pages = [n for n in names if n.startswith("OEBPS/xhtml/page_") and n.endswith(".xhtml")]
            # 4 исходных стр. -> разворот (стр. 3) разрезан на 2 = 5 страниц
            self.assertEqual(len(xhtml_pages), 5)

        created_kepub = convert_comic_file(book_data, out_dir, "kepub3", app_settings=settings)
        self.assertEqual(len(created_kepub), 1)
        self.assertTrue(created_kepub[0].endswith(".kepub.epub"))

        # PDF -> PDF в ту же папку НЕ должен перезаписывать исходник!
        orig_size = os.path.getsize(self.pdf_path)
        created_pdf = convert_comic_file(book_data, self.tmp_dir, "pdf", app_settings=settings)
        self.assertEqual(len(created_pdf), 1)
        self.assertNotEqual(os.path.abspath(created_pdf[0]), os.path.abspath(self.pdf_path))
        self.assertEqual(os.path.getsize(self.pdf_path), orig_size)
        with PdfComicReader(created_pdf[0]) as out_reader:
            self.assertEqual(out_reader.page_count, 5)

    def test_convert_pdf_to_cbz_and_omnibus(self) -> None:
        cbz_out = convert_pdf_to_cbz(self.pdf_path, output_dir=self.tmp_dir, dpi=120)
        self.assertTrue(os.path.isfile(cbz_out))
        with zipfile.ZipFile(cbz_out, "r") as zf:
            names = zf.namelist()
            self.assertIn("ComicInfo.xml", names)
            jpgs = [n for n in names if n.endswith(".jpg")]
            self.assertEqual(len(jpgs), 4)

        cbz2 = os.path.join(self.tmp_dir, "issue2.cbz")
        _create_sample_cbz(cbz2)
        omnibus_cbz = os.path.join(self.tmp_dir, "omnibus.cbz")
        res = merge_comics_to_omnibus(
            [
                {"path": self.pdf_path, "meta": {"title": "Vol 1", "series": "Manga"}},
                {"path": cbz2, "meta": {"title": "Vol 2", "series": "Manga"}},
            ],
            omnibus_cbz,
        )
        self.assertEqual(res["page_count"], 6)
        self.assertTrue(os.path.isfile(omnibus_cbz))

    def test_readonly_writeback_guard_and_queue_menu_and_local_folder(self) -> None:
        with self.assertRaises(RuntimeError):
            save_book_changes_to_source(
                {"path": self.pdf_path, "meta": {"title": "Changed"}, "orig_meta": {"title": "Test Manga PDF"}}
            )

        host = _DummyQueueHost(
            [
                {
                    "path": self.pdf_path,
                    "display_name": os.path.basename(self.pdf_path),
                    "source_format": "PDF",
                    "is_comic": True,
                }
            ]
        )
        specs = host._build_table_context_menu_spec([0], 0, "item_0")
        labels = [s.label for s in specs if s.label]
        self.assertIn(tr("converter.ctx_comic_preview"), labels)
        self.assertNotIn(tr("converter.ctx_save_source"), labels)
        self.assertNotIn(tr("converter.ctx_cbr_to_cbz"), labels)

        self.assertEqual(classify_local_file_format("manga.pdf"), ("pdf", "comic"))
        loc_meta = extract_local_file_metadata(self.pdf_path, "pdf")
        self.assertEqual(loc_meta["title"], "Test Manga PDF")
        self.assertEqual(loc_meta["extra"]["page_count"], 4)
        loc_prev = extract_local_file_preview(self.pdf_path, "pdf")
        self.assertEqual(loc_prev["page_count"], 4)
        self.assertIsNotNone(loc_prev["cover_bytes"])


if __name__ == "__main__":
    unittest.main()
