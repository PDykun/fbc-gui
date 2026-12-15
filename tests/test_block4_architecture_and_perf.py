import io
import os
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import QApplication, QTreeWidgetItem

from core.comic_converter import convert_comic_file
from core.mtp.models import MtpBookItem, MtpEntry
from core.reader_catalog import book_matches_folder, build_reader_folder_tree
from core.remarkable.ssh_client import sync_to_remarkable_ssh
from ui.controllers.library_backup_mixin import LibraryBackupMixin
from ui.controllers.library_controller import LibraryController
from ui.controllers.library_tree_view import apply_tracker_item_presentation
from ui.controllers.online_library_controller import OnlineLibraryControllerMixin
from ui.dialogs.common import create_segmented_tabs


class TestBlock4ArchitectureAndPerf(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication([])

    def test_dev07_reader_folder_tree_disambiguates_duplicate_visible_names(self):
        folders = [
            MtpEntry(object_id="uuid-1", storage_id="s1", name="Inbox", path="Inbox", is_dir=True, parent_id=""),
            MtpEntry(object_id="uuid-2", storage_id="s1", name="Inbox", path="Inbox", is_dir=True, parent_id=""),
            MtpEntry(object_id="uuid-3", storage_id="s1", name="Sub", path="Inbox/Sub", is_dir=True, parent_id="uuid-2"),
        ]
        books = [
            MtpBookItem(entry=MtpEntry(object_id="b1", storage_id="s1", name="Book A.epub", path="Inbox/Book A.epub", is_dir=False, parent_id="uuid-1")),
            MtpBookItem(entry=MtpEntry(object_id="b2", storage_id="s1", name="Book B.epub", path="Inbox/Book B.epub", is_dir=False, parent_id="uuid-2")),
            MtpBookItem(entry=MtpEntry(object_id="b3", storage_id="s1", name="Book C.epub", path="Inbox/Sub/Book C.epub", is_dir=False, parent_id="uuid-3")),
        ]
        tree = build_reader_folder_tree(books, folders=folders)
        root_node = next(n for n in tree if n.kind == "root")
        inbox_nodes = [c for c in root_node.children if c.path == "Inbox"]
        self.assertEqual(len(inbox_nodes), 2)
        keys = {n.key for n in inbox_nodes}
        self.assertIn("Inbox", keys)
        dup_key = next(k for k in keys if k.startswith("Inbox::"))
        dup_node = next(n for n in inbox_nodes if n.key == dup_key)
        self.assertEqual(len(dup_node.children), 1)
        self.assertEqual(dup_node.children[0].object_id, "uuid-3")
        self.assertTrue(book_matches_folder(books[0], "Inbox", include_subfolders=False))
        self.assertTrue(book_matches_folder(books[2], dup_key, include_subfolders=True))

    def test_dev07_remarkable_ssh_disambiguates_duplicate_stems(self):
        import core.remarkable_driver  # noqa: F401

        with tempfile.TemporaryDirectory() as tmp:
            d1 = Path(tmp) / "a"
            d2 = Path(tmp) / "b"
            d1.mkdir()
            d2.mkdir()
            f1 = d1 / "SameTitle.epub"
            f2 = d2 / "SameTitle.epub"
            f1.write_bytes(b"epub1")
            f2.write_bytes(b"epub2")

            seen_visible_names = []

            def _capture_bundle(book_path, bundle_dir, *, parent_id="", visible_name=None):
                seen_visible_names.append(visible_name)
                return ("doc-uuid", [])

            ok_proc = subprocess.CompletedProcess(["sftp"], 0, "", "")
            with mock.patch("shutil.which", return_value="/usr/bin/sftp"), mock.patch(
                "core.remarkable.ssh_client._build_xochitl_bundle", side_effect=_capture_bundle
            ), mock.patch(
                "core.remarkable.ssh_client._run_subprocess_cancellable", return_value=ok_proc
            ), mock.patch(
                "core.remarkable_driver._run_subprocess_cancellable", return_value=ok_proc
            ):
                res = sync_to_remarkable_ssh(
                    [str(f1), str(f2)],
                    host="10.11.99.1",
                    auto_restart_xochitl=False,
                )

            self.assertEqual(len(res["copied"]), 2)
            self.assertEqual(res["skipped"], [])
            self.assertEqual(seen_visible_names, ["SameTitle", "SameTitle (2)"])

    def test_arch08_segmented_tabs_scoped_in_qss(self):
        tabs = create_segmented_tabs()
        try:
            self.assertEqual(tabs.objectName(), "SegmentedTabWidget")
            self.assertEqual(tabs.tabBar().objectName(), "SegmentedTabBar")
        finally:
            tabs.deleteLater()

        qss_path = Path(__file__).resolve().parent.parent / "themes" / "base.qss"
        qss_text = qss_path.read_text(encoding="utf-8")
        self.assertIn("QTabWidget#SegmentedTabWidget::pane", qss_text)
        self.assertIn("QTabBar#SegmentedTabBar::tab", qss_text)
        for line in qss_text.splitlines():
            stripped = line.strip()
            self.assertFalse(stripped.startswith("QTabWidget::pane"), f"Unscoped selector: {stripped}")
            self.assertFalse(stripped.startswith("QTabWidget::tab-bar"), f"Unscoped selector: {stripped}")
            self.assertFalse(stripped.startswith("QTabBar::tab"), f"Unscoped selector: {stripped}")

    def test_arch06_tracker_presentation_helper(self):
        item = QTreeWidgetItem(["Title", "Author"])
        apply_tracker_item_presentation(
            item,
            "Title",
            on_reader=True,
            status="reading",
            progress_pct=45,
            col_count=2,
            reader_color=QColor("#2B6BE6"),
            reader_tip="On Reader",
            status_colors={"reading": QColor("#5E9BFF")},
            status_labels={"reading": "Reading"},
        )
        self.assertIn("Title", item.text(0))
        self.assertIn("45%", item.text(0))
        self.assertIn("On Reader", item.toolTip(0))
        self.assertIn("Reading (45%)", item.toolTip(0))

    def test_parse06_comic_converter_disk_buffered_epub_and_pdf(self):
        with tempfile.TemporaryDirectory() as tmp:
            cbz_path = Path(tmp) / "sample.cbz"
            with zipfile.ZipFile(cbz_path, "w") as zf:
                for idx, color in enumerate(((255, 0, 0), (0, 128, 255), (40, 200, 80)), 1):
                    buf = io.BytesIO()
                    Image.new("RGB", (64, 96), color).save(buf, format="PNG")
                    zf.writestr(f"page_{idx:02d}.png", buf.getvalue())

            out_dir = Path(tmp) / "out"
            data = {
                "path": str(cbz_path),
                "meta": {"title": "Комикс Тест", "first": "Иван", "last": "Иванов"},
            }
            epub_paths = convert_comic_file(data, str(out_dir), "epub3")

            # Verify streaming PDF assembly opens and closes each PIL.Image one at a time
            open_count = 0
            peak_open = 0
            real_open = Image.open

            def _tracking_open(*args, **kwargs):
                nonlocal open_count, peak_open
                im = real_open(*args, **kwargs)
                open_count += 1
                peak_open = max(peak_open, open_count)
                orig_close = im.close

                def _wrapped_close():
                    nonlocal open_count
                    if not getattr(im, "_tracked_closed", False):
                        im._tracked_closed = True
                        open_count -= 1
                    return orig_close()

                im.close = _wrapped_close
                return im

            with mock.patch("core.comic_converter.Image.open", side_effect=_tracking_open):
                pdf_paths = convert_comic_file(data, str(out_dir), "pdf")

            self.assertLessEqual(peak_open, 1)
            self.assertEqual(open_count, 0)

            out_epub = Path(epub_paths[0])
            out_pdf = Path(pdf_paths[0])
            self.assertTrue(out_epub.is_file() and out_epub.stat().st_size > 0)
            self.assertTrue(out_pdf.is_file() and out_pdf.stat().st_size > 0)
            pdf_bytes = out_pdf.read_bytes()
            self.assertTrue(pdf_bytes.startswith(b"%PDF-1.4"))
            self.assertIn(b"/Count 3", pdf_bytes)
            self.assertIn(b"/Filter /DCTDecode", pdf_bytes)
            self.assertIn(b"/Title <FEFF", pdf_bytes)
            self.assertIn(b"/Author <FEFF", pdf_bytes)
            self.assertTrue(pdf_bytes.endswith(b"%%EOF\n"))

            with zipfile.ZipFile(out_epub, "r") as zf:
                names = zf.namelist()
                self.assertTrue(any(n.startswith("OEBPS/images/page_0001") for n in names))
                self.assertTrue(any(n.startswith("OEBPS/images/page_0002") for n in names))
                self.assertTrue(any(n.startswith("OEBPS/images/page_0003") for n in names))

    def test_arch03_library_backup_mixin_composition(self):
        from PyQt6.QtCore import QObject

        from ui.controllers.library_subcontrollers import (
            InpxLibraryController,
            OnlineLibraryController,
            UserStateBackupController,
        )

        self.assertTrue(issubclass(LibraryController, LibraryBackupMixin))
        self.assertTrue(issubclass(UserStateBackupController, QObject))
        self.assertTrue(issubclass(InpxLibraryController, QObject))
        self.assertTrue(issubclass(OnlineLibraryController, QObject))
        for method in (
            "_get_backup_controller",
            "_get_inpx_controller",
            "_get_online_controller",
            "_get_user_state_store",
            "export_user_state_json_clicked",
            "import_user_state_json_clicked",
            "export_user_state_csv_clicked",
            "manage_shelves_clicked",
        ):
            self.assertTrue(hasattr(LibraryController, method))

        class _Host(LibraryController):
            def __init__(self):
                self.base_dir = tempfile.gettempdir()
                self.app_settings = {}

        host = _Host()
        self.assertIsInstance(host._get_backup_controller(), UserStateBackupController)
        self.assertIsInstance(host._get_inpx_controller(), InpxLibraryController)
        self.assertIsInstance(host._get_online_controller(), OnlineLibraryController)

    def test_stab04_async_library_queries_and_verify_local_files(self):
        from ui.controllers.online_library_view import OnlineLibraryViewMixin

        dummy = mock.MagicMock()
        dummy._get_active_inpx_path.return_value = __file__
        dummy._get_active_inpx_source.return_value = None
        dummy._run_library_bg_query = mock.MagicMock()

        LibraryController._send_library_books_to_converter(dummy, [{"id": 1}])
        dummy._run_library_bg_query.assert_called_once()

        dummy2 = mock.MagicMock()
        dummy2._active_library_source_id = "src1"
        dummy2._get_online_source_by_id.return_value = mock.MagicMock(
            provider_type="local_folder",
            source_id="src1",
            name="Local",
            custom_dir="/tmp",
            include_media_types=("text",),
            last_sync_ts=1.0,
        )
        dummy2._online_catalog_db_path.return_value = __file__
        OnlineLibraryControllerMixin._select_library_source(dummy2, "src1")
        dummy2._get_online_library_task_runner.return_value.start_verify_task.assert_called_once()

        dummy3 = mock.MagicMock()
        dummy3._active_library_source_id = "src1"
        dummy3._get_online_source_by_id.return_value = dummy2._get_online_source_by_id.return_value
        dummy3._online_catalog_db_path.return_value = __file__
        dummy3.online_lib_search_edit = None
        dummy3.online_lib_status_filter = None
        dummy3.online_lib_title_lbl = None
        OnlineLibraryViewMixin._refresh_online_books_view(dummy3)
        dummy3._get_online_library_task_runner.return_value.start_query_task.assert_called_once()


if __name__ == "__main__":
    unittest.main()
