"""Тесты автоопределения текстовых PDF и базового импорта текстовых PDF-книг в FB2."""

from __future__ import annotations

import os
import tempfile
import unittest
import xml.etree.ElementTree as ET

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image
from PyQt6.QtWidgets import QApplication, QTableWidget

from core.comic_importer import is_comic_book_data
from core.comic_pdf import HAS_PYPDFIUM2
from core.config_defaults import get_default_app_settings
from core.fb2.metadata import parse_metadata
from core.fb2.xml_io import extract_cover_from_fb2, iter_fb2_from_file, load_book_xml
from core.i18n import tr
from core.pdf_text_importer import (
    classify_pdf_content,
    is_comic_source_file,
    is_text_pdf_file,
    pdf_to_fb2_bytes,
    resolve_pdf_import_mode,
)
from core.workers.import_workers import FileImportWorker
from fbc_cli import build_parser
from ui.controllers.queue_controller import QueueController


def _pdf_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _make_text_pdf(
    path: str,
    pages_lines: list[list[str]],
    *,
    title: str = "",
    author: str = "",
) -> None:
    """Генерирует валидный многостраничный текстовый PDF 1.4 (встроенный шрифт Helvetica)."""
    objects: list[bytes] = []

    def _add_obj(payload: bytes) -> int:
        objects.append(payload)
        return len(objects)

    catalog_id = _add_obj(b"")  # 1
    pages_id = _add_obj(b"")  # 2
    font_id = _add_obj(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")  # 3

    page_ids: list[int] = []
    for lines in pages_lines:
        stream_parts = [b"BT /F1 11 Tf 50 760 Td 14 TL"]
        for idx, line in enumerate(lines):
            esc = _pdf_escape(line).encode("latin-1", errors="replace")
            if idx == 0:
                stream_parts.append(b"(" + esc + b") Tj")
            else:
                stream_parts.append(b"T* (" + esc + b") Tj")
        stream_parts.append(b"ET")
        stream_bytes = b"\n".join(stream_parts)
        content_id = _add_obj(
            f"<< /Length {len(stream_bytes)} >>\nstream\n".encode("ascii") + stream_bytes + b"\nendstream"
        )
        page_id = _add_obj(
            f"<< /Type /Page /Parent {pages_id} 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 {font_id} 0 R >> >> /Contents {content_id} 0 R >>".encode("ascii")
        )
        page_ids.append(page_id)

    kids = " ".join(f"{pid} 0 R" for pid in page_ids)
    objects[pages_id - 1] = f"<< /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >>".encode("ascii")
    objects[catalog_id - 1] = f"<< /Type /Catalog /Pages {pages_id} 0 R >>".encode("ascii")

    info_id = None
    if title or author:
        info_entries = []
        if title:
            info_entries.append(f"/Title ({_pdf_escape(title)})")
        if author:
            info_entries.append(f"/Author ({_pdf_escape(author)})")
        info_id = _add_obj(("<< " + " ".join(info_entries) + " >>").encode("latin-1"))

    out = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = [0]
    for obj_num, payload in enumerate(objects, start=1):
        offsets.append(len(out))
        out.extend(f"{obj_num} 0 obj\n".encode("ascii"))
        out.extend(payload)
        out.extend(b"\nendobj\n")

    xref_pos = len(out)
    out.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    out.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))

    trailer = f"trailer\n<< /Size {len(objects) + 1} /Root {catalog_id} 0 R"
    if info_id is not None:
        trailer += f" /Info {info_id} 0 R"
    trailer += f" >>\nstartxref\n{xref_pos}\n%%EOF\n"
    out.extend(trailer.encode("ascii"))

    with open(path, "wb") as fh:
        fh.write(out)


def _make_comic_pdf(path: str, pages: int = 2) -> None:
    imgs = [Image.new("RGB", (400, 600), (60 + i * 40, 120, 180)) for i in range(pages)]
    try:
        imgs[0].save(path, "PDF", save_all=True, append_images=imgs[1:])
    finally:
        for im in imgs:
            im.close()


@unittest.skipUnless(HAS_PYPDFIUM2, "pypdfium2 is not installed")
class TestPdfTextImporter(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="fbc_test_pdf_text_")
        self.root = self._tmp.name
        self.comic_pdf = os.path.join(self.root, "manga_scan.pdf")
        self.text_pdf = os.path.join(self.root, "sample_novel.pdf")

        _make_comic_pdf(self.comic_pdf, pages=2)
        _make_text_pdf(
            self.text_pdf,
            pages_lines=[
                [
                    "Running Book Header",
                    "Chapter 1. The Beginning",
                    "It was a bright cold day in April, and the clocks were strik-",
                    "ing thirteen across the quiet valley of old stone towers.",
                    "Winston Smith hurried through the glass doors to escape the gritty wind.",
                    "1",
                ],
                [
                    "Running Book Header",
                    "The hallway smelled of boiled cabbage and old rag mats, while a huge",
                    "poster hung on the wall watching every visitor who passed by the stairs.",
                    "He climbed slowly toward the seventh floor without pausing to rest.",
                    "2",
                ],
                [
                    "Running Book Header",
                    "Chapter 2. The Journey",
                    "Beyond the northern ridge the road widened into an ancient paved highway",
                    "that carried travelers from the coast toward the high mountain passes.",
                    "Every lantern along the way burned steady against the evening mist.",
                    "3",
                ],
                [
                    "Running Book Header",
                    "By midnight the caravan reached the stone bridge and camped beside the",
                    "river, listening to the steady rush of water under the arches until dawn.",
                    "4",
                ],
            ],
            title="The Stone Bridge",
            author="Jane Doe",
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_classify_pdf_text_vs_comic_and_mode_override(self) -> None:
        comic_info = classify_pdf_content(self.comic_pdf)
        self.assertEqual(comic_info["kind"], "comic")
        self.assertFalse(comic_info["is_text_pdf"])
        self.assertFalse(is_text_pdf_file(self.comic_pdf))
        self.assertTrue(is_comic_source_file(self.comic_pdf))

        text_info = classify_pdf_content(self.text_pdf)
        self.assertEqual(text_info["kind"], "text")
        self.assertTrue(text_info["is_text_pdf"])
        self.assertGreaterEqual(text_info["avg_chars_per_page"], 150)
        self.assertTrue(is_text_pdf_file(self.text_pdf))
        self.assertFalse(is_comic_source_file(self.text_pdf))

        self.assertEqual(resolve_pdf_import_mode(self.text_pdf, "auto"), "text")
        self.assertEqual(resolve_pdf_import_mode(self.text_pdf, "comic"), "comic")
        self.assertEqual(resolve_pdf_import_mode(self.comic_pdf, "text"), "text")
        self.assertTrue(is_comic_source_file(self.text_pdf, pdf_mode="comic"))
        self.assertFalse(is_comic_source_file(self.comic_pdf, pdf_mode="text"))

    def test_pdf_to_fb2_bytes_cleans_headers_dehyphenates_and_splits_chapters(self) -> None:
        fb2_bytes = pdf_to_fb2_bytes(self.text_pdf, include_cover=True)
        root = ET.fromstring(fb2_bytes)
        meta = parse_metadata(fb2_bytes, root=root)
        self.assertEqual(meta["title"], "The Stone Bridge")
        self.assertEqual(meta["first"], "Jane")
        self.assertEqual(meta["last"], "Doe")
        self.assertEqual(meta["lang"], "en")

        cover_bytes, cover_mime = extract_cover_from_fb2(fb2_bytes, root=root)
        self.assertIsNotNone(cover_bytes)
        self.assertEqual(cover_mime, "image/jpeg")

        full_text = "".join(root.itertext())
        self.assertNotIn("Running Book Header", full_text)
        self.assertIn("striking thirteen", full_text)
        self.assertIn("Chapter 1. The Beginning", full_text)
        self.assertIn("Chapter 2. The Journey", full_text)

        sections = [el for el in root.iter() if el.tag.endswith("section")]
        self.assertGreaterEqual(len(sections), 2)

        # Проверка через iter_fb2_from_file и load_book_xml
        iter_items = list(iter_fb2_from_file(self.text_pdf))
        self.assertEqual(len(iter_items), 1)
        self.assertTrue(iter_items[0][3].startswith(b"<?xml"))
        loaded = load_book_xml(self.text_pdf)
        self.assertIsNotNone(loaded)

    def test_is_comic_book_data_distinguishes_text_pdf_and_comic_pdf(self) -> None:
        self.assertFalse(is_comic_book_data({"source_format": "PDF", "path": self.text_pdf, "is_comic": False}))
        self.assertTrue(is_comic_book_data({"source_format": "PDF", "path": self.comic_pdf, "is_comic": True}))
        self.assertTrue(is_comic_book_data({"source_format": "PDF", "path": self.comic_pdf}))

    def test_file_import_worker_auto_routes_text_pdf_and_comic_pdf(self) -> None:
        worker = FileImportWorker([self.comic_pdf, self.text_pdf])
        results: list[tuple[list, bool, list]] = []
        worker.finished_import.connect(lambda imp, canc, sk: results.append((imp, canc, sk)))
        worker.run()

        self.assertEqual(len(results), 1)
        imported, cancelled, skipped = results[0]
        self.assertFalse(cancelled)
        self.assertEqual(skipped, [])
        self.assertEqual(len(imported), 2)

        by_name = {os.path.basename(it["path"]): it for it in imported}
        comic_entry = by_name["manga_scan.pdf"]
        text_entry = by_name["sample_novel.pdf"]

        self.assertTrue(comic_entry.get("is_comic"))
        self.assertTrue(is_comic_book_data(comic_entry))
        self.assertEqual(comic_entry.get("page_count"), 2)

        self.assertIs(text_entry.get("is_comic"), False)
        self.assertFalse(is_comic_book_data(text_entry))
        self.assertEqual(text_entry.get("source_format"), "PDF")
        self.assertEqual(text_entry["meta"]["title"], "The Stone Bridge")
        self.assertIsNotNone(text_entry.get("cover_bytes"))

    def test_cli_parser_and_default_settings_pdf_mode(self) -> None:
        self.assertEqual(get_default_app_settings().get("pdf_import_mode"), "auto")
        parser = build_parser()
        default_args = parser.parse_args(["convert", self.text_pdf])
        self.assertEqual(default_args.pdf_mode, "")
        args = parser.parse_args(["convert", "--pdf-mode", "text", self.text_pdf])
        self.assertEqual(args.pdf_mode, "text")

    def test_file_import_worker_respects_explicit_pdf_import_mode(self) -> None:
        comic_worker = FileImportWorker([self.text_pdf], pdf_import_mode="comic")
        comic_res: list[tuple[list, bool, list]] = []
        comic_worker.finished_import.connect(lambda imp, canc, sk: comic_res.append((imp, canc, sk)))
        comic_worker.run()
        self.assertEqual(len(comic_res[0][0]), 1)
        forced_comic = comic_res[0][0][0]
        self.assertTrue(forced_comic.get("is_comic"))
        self.assertEqual(forced_comic.get("page_count"), 4)

        text_worker = FileImportWorker([self.comic_pdf], pdf_import_mode="text")
        text_res: list[tuple[list, bool, list]] = []
        text_worker.finished_import.connect(lambda imp, canc, sk: text_res.append((imp, canc, sk)))
        text_worker.run()
        self.assertEqual(len(text_res[0][0]), 1)
        forced_text = text_res[0][0][0]
        self.assertIs(forced_text.get("is_comic"), False)
        self.assertEqual(forced_text.get("source_format"), "PDF")

    def test_queue_context_menu_and_reimport_pdf_mode(self) -> None:
        class _QueueHarness(QueueController):
            def __init__(self_inner) -> None:
                self_inner.table = QTableWidget(0, 9)
                self_inner.files_data = {}
                self_inner.app_settings = get_default_app_settings()
                self_inner._updating_table_items = False
                self_inner.toasts: list[str] = []

            def _run_queue_bg_task(self_inner, fn, on_done):
                try:
                    res = fn()
                except Exception as exc:
                    on_done(None, exc)
                else:
                    on_done(res, None)

            def show_toast(self_inner, text, **_kwargs):
                self_inner.toasts.append(text)

            def _refresh_duplicates_state(self_inner):
                return set()

            def apply_table_filter(self_inner):
                pass

            def on_table_selection_changed(self_inner):
                pass

            def _refresh_filename_builder_preview(self_inner):
                pass

            def _sync_lan_server_if_running(self_inner):
                pass

            def convert_selected(self_inner, debug=False):
                pass

        harness = _QueueHarness()
        item_id = "pdf_item_1"
        harness.files_data[item_id] = {
            "item_id": item_id,
            "path": self.text_pdf,
            "display_name": os.path.basename(self.text_pdf),
            "source_format": "PDF",
            "is_comic": True,
            "page_count": 4,
            "meta": {"last": "", "first": "", "mid": "", "series": "", "num": "", "title": "Old Comic Title"},
            "orig_meta": {"last": "", "first": "", "mid": "", "series": "", "num": "", "title": "Old Comic Title"},
            "cover_bytes": None,
            "cover_mime": None,
            "cover_modified": False,
            "warnings": [],
        }
        harness.table.insertRow(0)
        harness._populate_table_row(0, item_id, harness.files_data[item_id])

        specs_comic = harness._build_table_context_menu_spec([0], 0, item_id)
        labels_comic = [s.label for s in specs_comic]
        self.assertIn(tr("converter.ctx_pdf_reimport_as_text"), labels_comic)
        self.assertNotIn(tr("converter.ctx_pdf_reimport_as_comic"), labels_comic)

        harness.reimport_pdf_rows_as_mode([0], "text")
        self.assertIs(harness.files_data[item_id]["is_comic"], False)
        self.assertEqual(harness.files_data[item_id]["page_count"], 0)
        self.assertEqual(harness.files_data[item_id]["meta"]["title"], "The Stone Bridge")
        self.assertEqual(harness.table.item(0, 6).text(), "The Stone Bridge")
        self.assertEqual(len(harness.toasts), 1)

        specs_text = harness._build_table_context_menu_spec([0], 0, item_id)
        labels_text = [s.label for s in specs_text]
        self.assertIn(tr("converter.ctx_pdf_reimport_as_comic"), labels_text)
        self.assertNotIn(tr("converter.ctx_pdf_reimport_as_text"), labels_text)

        harness.reimport_pdf_rows_as_mode([0], "comic")
        self.assertIs(harness.files_data[item_id]["is_comic"], True)
        self.assertEqual(harness.files_data[item_id]["page_count"], 4)
        self.assertEqual(len(harness.toasts), 2)


if __name__ == "__main__":
    unittest.main()
