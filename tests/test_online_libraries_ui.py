"""Offscreen PyQt6 tests for Online Libraries UI (collapsible rail, dialog, controller, reader integration)."""

from __future__ import annotations

import os
import tempfile
import time
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication, QMainWindow, QWidget

from core.i18n import LOCALE, init_locale, tr
from core.mtp.models import normalize_book_match_key
from core.online_libraries import (
    AUTH_BASIC,
    AUTH_NONE,
    AUTH_WEB_SESSION,
    DEFAULT_PATH_TEMPLATE,
    FILENAME_MODE_TEMPLATE,
    MEDIA_TYPE_TEXT,
    PROVIDER_AUTHOR_TODAY,
    PROVIDER_INPX,
    PROVIDER_INPX_7Z,
    PROVIDER_LITRES,
    PROVIDER_LOCAL_FOLDER,
    PROVIDER_OPDS,
    STORAGE_MODE_APP,
    STORAGE_MODE_CUSTOM,
    LibrarySourceConfig,
    OnlineLibraryCatalogIndex,
    OnlineLibraryCredentials,
    RemoteBook,
)
from ui.controllers.online_library_controller import (
    ONLINE_RAIL_WIDTH_COLLAPSED,
    ONLINE_RAIL_WIDTH_EXPANDED,
    OnlineLibraryControllerMixin,
)
from ui.controllers.reader_controller import ReaderController
from ui.dialogs.online_library_dialog import OnlineLibrarySourceDialog
from ui.pages.library_page import (
    LIB_SOURCE_VIEW_EMPTY,
    LIB_SOURCE_VIEW_LOCAL,
    LIB_SOURCE_VIEW_ONLINE,
    build_library_page,
)
from ui.state_snapshot import capture_ui_state, restore_ui_state
from ui.svg_icons import SvgTextButton


def _make_memory_credentials() -> OnlineLibraryCredentials:
    store: dict[str, str] = {}

    def _save(account: str, secret: str) -> bool:
        if not secret:
            store.pop(account, None)
        else:
            store[account] = secret
        return True

    def _load(account: str) -> str:
        return store.get(account, "")

    return OnlineLibraryCredentials(saver_fn=_save, loader_fn=_load, availability_fn=lambda: True)


class _DummyLibraryWindow(OnlineLibraryControllerMixin, ReaderController, QMainWindow):
    """Lightweight harness mimicking MainWindow hooks used by build_library_page & OnlineLibraryControllerMixin."""

    def __init__(self, base_dir: str, credentials: OnlineLibraryCredentials):
        super().__init__()
        self.base_dir = base_dir
        self.app_settings: dict = {
            "online_libraries": [],
            "online_libraries_sidebar_collapsed": "false",
            "online_libraries_path_template": DEFAULT_PATH_TEMPLATE,
            "library_inpx_path": "",
            "library_hide_deleted": "true",
            "library_language_filter": "",
            "reader_highlight_existing": "true",
            "file_name_transliterate": "false",
            "output_format": "epub",
            "filename_mode": "default",
        }
        self._online_credentials = credentials
        self._reader_book_match_keys: set[str] = set()
        self._closing = False
        self.saved_count = 0
        self.enqueued_paths: list[str] = []
        self.sent_to_reader_items: list[dict] = []
        self.toasts: list[tuple[str, str]] = []

        # Minimal stubs required by build_library_page's existing INPX section
        self._lib_current_book = None
        self._lib_current_book_details = None

        root = QWidget(self)
        self.setCentralWidget(root)
        build_library_page(self, root)

    def save_app_settings(self) -> None:
        self.saved_count += 1

    def enqueue_import_paths(self, paths: list[str]) -> None:
        self.enqueued_paths.extend(paths)

    def enqueue_library_entries(self, entries: list[dict]) -> None:
        self.enqueued_entries = getattr(self, "enqueued_entries", [])
        self.enqueued_entries.extend(entries)
        self.enqueued_paths.extend(e["path"] for e in entries if e.get("path"))

    def _has_blocking_workers(self) -> bool:
        return False

    def send_to_reader_clicked(self, target_items=None) -> None:
        if target_items:
            self.sent_to_reader_items.extend(target_items)

    def show_toast(self, text: str, kind: str = "info", **_kwargs) -> None:
        self.toasts.append((kind, text))

    def __getattr__(self, name: str):
        # No-op stubs for local INPX slots connected by build_library_page
        if name in (
            "_edit_active_inpx_source",
            "_delete_active_inpx_source",
            "_on_inpx_source_selected",
        ) or any(
            name.startswith(p)
            for p in (
                "choose_library_",
                "reindex_library_",
                "on_library_",
                "run_library_",
                "clear_library_",
                "show_library_",
                "add_selected_library_",
                "send_selected_library_",
                "open_lan_server_",
                "toggle_library_",
                "select_library_",
                "flush_library_",
            )
        ):
            return lambda *_a, **_kw: None
        raise AttributeError(name)


class TestOnlineLibrariesUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])
        repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        locales_dir = os.path.join(repo_root, "locales")
        init_locale(locales_dir, locales_dir)
        LOCALE.set_language("ru")

    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.base_dir = self._tmpdir.name
        self.creds = _make_memory_credentials()

    def _wait_online_query(self, win, timeout: float = 3.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self._app.processEvents()
            q_workers = getattr(win, "_online_lib_query_workers", None)
            v_workers = getattr(win, "_online_lib_verify_workers", None)
            if not q_workers and getattr(win, "_online_lib_query_worker", None) is None and not v_workers:
                break
            time.sleep(0.005)
        self._app.processEvents()

    def tearDown(self) -> None:
        from PyQt6.QtCore import QEvent

        for w in list(self._app.topLevelWidgets()):
            try:
                if w.isVisible():
                    w.close()
            except RuntimeError:
                pass
        self._app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self._app.processEvents()
        self._tmpdir.cleanup()

    def test_svg_text_button_icon_only_toggle(self) -> None:
        btn = SvgTextButton("cloud", "Synthetic Source", icon_size=15, icon_only=False)
        self.assertEqual(btn.text(), "Synthetic Source")
        self.assertEqual(btn.property("collapsed"), "false")

        btn.set_icon_only(True)
        self.assertEqual(btn.text(), "")
        self.assertEqual(btn.property("collapsed"), "true")

        btn.set_icon_only(False)
        self.assertEqual(btn.text(), "Synthetic Source")
        self.assertEqual(btn.property("collapsed"), "false")
        btn.deleteLater()

    def test_source_dialog_validation_and_opds_creation(self) -> None:
        dlg = OnlineLibrarySourceDialog(
            None,
            source=None,
            existing_ids=set(),
            default_path_template=DEFAULT_PATH_TEMPLATE,
            credentials=self.creds,
        )
        try:
            # Switch to OPDS
            idx_opds = dlg.provider_combo.findData(PROVIDER_OPDS)
            self.assertGreaterEqual(idx_opds, 0)
            dlg.provider_combo.setCurrentIndex(idx_opds)

            # Empty URL should fail validation
            dlg.name_edit.setText("Home Catalog")
            dlg.url_edit.setText("")
            cfg, secret = dlg._collect_and_validate()
            self.assertIsNone(cfg)
            self.assertTrue(bool(dlg.status_lbl.text()))

            # Valid OPDS with Basic Auth
            dlg.url_edit.setText("https://catalog.example.test/opds")
            idx_basic = dlg.auth_combo.findData(AUTH_BASIC)
            dlg.auth_combo.setCurrentIndex(idx_basic)
            dlg.user_edit.setText("reader01")
            dlg.secret_edit.setText("synthetic-pass")
            dlg.allow_private_chk.setChecked(True)

            cfg, secret = dlg._collect_and_validate()
            self.assertIsNotNone(cfg)
            self.assertEqual(cfg.provider_type, PROVIDER_OPDS)
            self.assertEqual(cfg.name, "Home Catalog")
            self.assertEqual(cfg.url, "https://catalog.example.test/opds")
            self.assertEqual(cfg.auth_type, AUTH_BASIC)
            self.assertEqual(cfg.username, "reader01")
            self.assertTrue(cfg.allow_private_ips)
            self.assertEqual(secret, "synthetic-pass")

            # Invalid template shows error
            dlg.template_edit.setText("../escape/{title}")
            cfg2, _sec2 = dlg._collect_and_validate()
            self.assertIsNone(cfg2)
            self.assertTrue(bool(dlg.status_lbl.text()))
        finally:
            dlg.deleteLater()

    def test_source_dialog_edit_preserves_id_and_optional_secret(self) -> None:
        existing = LibrarySourceConfig(
            source_id="litres_main",
            provider_type=PROVIDER_LITRES,
            name="My LitRes",
            url="https://api.litres.ru",
            auth_type=AUTH_WEB_SESSION,
            storage_mode=STORAGE_MODE_APP,
            path_template=DEFAULT_PATH_TEMPLATE,
            filename_mode=FILENAME_MODE_TEMPLATE,
        )
        dlg = OnlineLibrarySourceDialog(
            None,
            source=existing,
            existing_ids={"litres_main"},
            default_path_template=DEFAULT_PATH_TEMPLATE,
            credentials=self.creds,
        )
        try:
            self.assertFalse(dlg.provider_combo.isEnabled())
            dlg.name_edit.setText("My LitRes Renamed")
            dlg.secret_edit.setText("")  # keep existing secret
            cfg, secret = dlg._collect_and_validate()
            self.assertIsNotNone(cfg)
            self.assertEqual(cfg.source_id, "litres_main")
            self.assertEqual(cfg.name, "My LitRes Renamed")
            self.assertIsNone(secret)

            # Custom storage mode requires non-empty path
            idx_custom = dlg.storage_mode_combo.findData(STORAGE_MODE_CUSTOM)
            dlg.storage_mode_combo.setCurrentIndex(idx_custom)
            dlg.storage_dir_edit.setText("")
            cfg_bad, _s = dlg._collect_and_validate()
            self.assertIsNone(cfg_bad)
            self.assertTrue(bool(dlg.status_lbl.text()))
        finally:
            dlg.deleteLater()

    def test_collapsible_rail_and_source_switching(self) -> None:
        win = _DummyLibraryWindow(self.base_dir, self.creds)
        try:
            src_inpx = LibrarySourceConfig(
                source_id="inpx_main",
                provider_type=PROVIDER_INPX,
                name="Flibusta INPX",
                custom_dir=os.path.join(self.base_dir, "flibusta.inpx"),
            )
            src = LibrarySourceConfig(
                source_id="opds_home",
                provider_type=PROVIDER_OPDS,
                name="Synthetic OPDS",
                url="https://books.example.test/opds",
                auth_type=AUTH_NONE,
            )
            win.app_settings["online_libraries"] = [src_inpx.to_dict(), src.to_dict()]
            win._refresh_online_library_view_on_show()

            # Expanded by default, first sorted source (INPX) is selected
            self.assertEqual(win.lib_source_rail.width(), ONLINE_RAIL_WIDTH_EXPANDED)
            self.assertTrue(win.lib_rail_title_lbl.isVisibleTo(win.lib_source_rail))
            self.assertEqual(win.lib_source_stack.currentIndex(), LIB_SOURCE_VIEW_LOCAL)
            self.assertIn("inpx_main", win._online_rail_buttons)
            self.assertIn("opds_home", win._online_rail_buttons)

            # Toggle collapse
            win._toggle_library_source_rail()
            self.assertEqual(win.lib_source_rail.width(), ONLINE_RAIL_WIDTH_COLLAPSED)
            self.assertEqual(win.app_settings["online_libraries_sidebar_collapsed"], "true")
            self.assertEqual(win._online_rail_buttons["inpx_main"].text(), "")
            self.assertEqual(win._online_rail_buttons["opds_home"].text(), "")
            self.assertEqual(win.lib_rail_add_btn.text(), "")
            self.assertEqual(win.lib_rail_io_btn.text(), "")
            self.assertGreaterEqual(win.saved_count, 1)

            # Switch to online source
            win._select_library_source("opds_home")
            self.assertEqual(win.lib_source_stack.currentIndex(), LIB_SOURCE_VIEW_ONLINE)
            self.assertEqual(win._active_library_source_id, "opds_home")

            # UiStateSnapshot preserves active source across language switch
            snap = capture_ui_state(win)
            self.assertEqual(snap.library_active_source_id, "opds_home")
            win._select_library_source("inpx_main")
            self.assertEqual(win.lib_source_stack.currentIndex(), LIB_SOURCE_VIEW_LOCAL)
            restore_ui_state(win, snap)
            self.assertEqual(win._active_library_source_id, "opds_home")
            self.assertEqual(win.lib_source_stack.currentIndex(), LIB_SOURCE_VIEW_ONLINE)
        finally:
            win._close_online_catalog_index()
            win.deleteLater()

    def test_online_catalog_rendering_search_filter_and_enqueue(self) -> None:
        win = _DummyLibraryWindow(self.base_dir, self.creds)
        try:
            src = LibrarySourceConfig(
                source_id="litres_test",
                provider_type=PROVIDER_LITRES,
                name="Synthetic LitRes",
                url="https://api.example.test",
                auth_type=AUTH_WEB_SESSION,
            )
            win.app_settings["online_libraries"] = [src.to_dict()]

            local_book_path = os.path.join(self.base_dir, "downloaded_book.fb2")
            with open(local_book_path, "w", encoding="utf-8") as f:
                f.write("<FictionBook/>")

            idx = OnlineLibraryCatalogIndex(win._online_catalog_db_path())
            books = [
                RemoteBook(
                    source_id="litres_test",
                    remote_id="b1",
                    title="Alpha Synthetic Chronicle",
                    authors=["Ivanov Ivan"],
                    series="Cycle One",
                    series_index="1",
                    media_type=MEDIA_TYPE_TEXT,
                    available_formats=["fb2", "epub"],
                    is_drm_only=False,
                    local_path=local_book_path,
                    local_format="fb2",
                ),
                RemoteBook(
                    source_id="litres_test",
                    remote_id="b2",
                    title="Beta Cloud Novel",
                    authors=["Petrov Petr"],
                    media_type=MEDIA_TYPE_TEXT,
                    available_formats=["epub"],
                    is_drm_only=False,
                ),
                RemoteBook(
                    source_id="litres_test",
                    remote_id="b3",
                    title="Gamma Protected Edition",
                    authors=["Sidorov Sid"],
                    media_type=MEDIA_TYPE_TEXT,
                    available_formats=[],
                    is_drm_only=True,
                ),
            ]
            idx.upsert_books("litres_test", books)

            win._refresh_online_library_view_on_show()
            win._select_library_source("litres_test")
            self._wait_online_query(win)

            self.assertEqual(win.online_lib_tree.topLevelItemCount(), 3)

            # Text items (including DRM/read-only) are user-checkable for HTML export,
            # while checking only DRM keeps Download button disabled and enables HTML export.
            items_by_title = {
                win.online_lib_tree.topLevelItem(i).text(0): win.online_lib_tree.topLevelItem(i)
                for i in range(win.online_lib_tree.topLevelItemCount())
            }
            self.assertTrue(bool(items_by_title["Alpha Synthetic Chronicle"].flags() & Qt.ItemFlag.ItemIsUserCheckable))
            self.assertTrue(bool(items_by_title["Gamma Protected Edition"].flags() & Qt.ItemFlag.ItemIsUserCheckable))
            items_by_title["Gamma Protected Edition"].setCheckState(0, Qt.CheckState.Checked)
            self.assertFalse(win.online_lib_download_sel_btn.isEnabled())
            self.assertTrue(win.online_lib_export_html_btn.isEnabled())
            items_by_title["Gamma Protected Edition"].setCheckState(0, Qt.CheckState.Unchecked)

            # Filter by status = downloaded
            idx_dl = win.online_lib_status_filter.findData("downloaded")
            win.online_lib_status_filter.setCurrentIndex(idx_dl)
            self._wait_online_query(win)
            self.assertEqual(win.online_lib_tree.topLevelItemCount(), 1)
            self.assertEqual(win.online_lib_tree.topLevelItem(0).text(0), "Alpha Synthetic Chronicle")

            # Check downloaded book and send to converter
            win.online_lib_tree.topLevelItem(0).setCheckState(0, Qt.CheckState.Checked)
            self.assertTrue(win.online_lib_add_conv_btn.isEnabled())
            win._add_online_books_to_converter()
            self.assertEqual(win.enqueued_paths, [local_book_path])

            # Reset filter & search via FTS5
            idx_all = win.online_lib_status_filter.findData("all")
            win.online_lib_status_filter.setCurrentIndex(idx_all)
            win.online_lib_search_edit.setText("Beta")
            self._wait_online_query(win)
            self.assertEqual(win.online_lib_tree.topLevelItemCount(), 1)
            self.assertEqual(win.online_lib_tree.topLevelItem(0).text(0), "Beta Cloud Novel")
        finally:
            win._close_online_catalog_index()
            win.deleteLater()

    def test_online_book_on_reader_matching_highlight_and_filter(self) -> None:
        win = _DummyLibraryWindow(self.base_dir, self.creds)
        try:
            src = LibrarySourceConfig(
                source_id="opds_reader_test",
                provider_type=PROVIDER_OPDS,
                name="Synthetic OPDS",
                url="https://catalog.example.test/opds",
                auth_type=AUTH_NONE,
            )
            win.app_settings["online_libraries"] = [src.to_dict()]

            local_fp = os.path.join(self.base_dir, "Custom_Local_File_01.fb2")
            with open(local_fp, "w", encoding="utf-8") as f:
                f.write("<FictionBook/>")

            idx = OnlineLibraryCatalogIndex(win._online_catalog_db_path())
            books = [
                RemoteBook(
                    source_id="opds_reader_test",
                    remote_id="r1",
                    title="Starlight Journey",
                    authors=["Petrov Petr"],
                    media_type=MEDIA_TYPE_TEXT,
                    available_formats=["fb2"],
                ),
                RemoteBook(
                    source_id="opds_reader_test",
                    remote_id="r2",
                    title="Local Filename Match",
                    authors=["Sidorov Sid"],
                    media_type=MEDIA_TYPE_TEXT,
                    available_formats=["fb2"],
                    local_path=local_fp,
                    local_format="fb2",
                ),
                RemoteBook(
                    source_id="opds_reader_test",
                    remote_id="r3",
                    title="Unmatched Cloud Book",
                    authors=["Kuznetsov Kirill"],
                    media_type=MEDIA_TYPE_TEXT,
                    available_formats=["epub"],
                ),
            ]
            idx.upsert_books("opds_reader_test", books)

            win._refresh_online_library_view_on_show()
            win._select_library_source("opds_reader_test")
            self._wait_online_query(win)

            # Initially no reader connected -> no highlights
            self.assertFalse(win.is_online_book_on_reader(books[0]))
            self.assertEqual(win.online_lib_tree.topLevelItemCount(), 3)
            for i in range(3):
                self.assertFalse(win.online_lib_tree.topLevelItem(i).text(0).startswith("✓ "))

            # Simulate reader with keys matching r1 by title and r2 by local filename
            win._reader_book_match_keys = {
                normalize_book_match_key("Starlight Journey.epub"),
                normalize_book_match_key("Custom_Local_File_01.kfx"),
            }
            win._refresh_reader_highlights_everywhere()

            self.assertTrue(win.is_online_book_on_reader(books[0]))
            self.assertTrue(win.is_online_book_on_reader(books[1]))
            self.assertFalse(win.is_online_book_on_reader(books[2]))

            items_by_text = {
                win.online_lib_tree.topLevelItem(i).text(0): win.online_lib_tree.topLevelItem(i)
                for i in range(win.online_lib_tree.topLevelItemCount())
            }
            self.assertIn("✓ Starlight Journey", items_by_text)
            self.assertIn("✓ Local Filename Match", items_by_text)
            self.assertIn("Unmatched Cloud Book", items_by_text)
            self.assertEqual(items_by_text["✓ Starlight Journey"].toolTip(0), tr("reader.tooltip_on_reader"))
            self.assertEqual(items_by_text["Unmatched Cloud Book"].toolTip(0), "")

            # Filter by on_reader shows only the 2 matched books
            idx_on_r = win.online_lib_status_filter.findData("on_reader")
            self.assertGreaterEqual(idx_on_r, 0)
            win.online_lib_status_filter.setCurrentIndex(idx_on_r)
            self._wait_online_query(win)
            self.assertEqual(win.online_lib_tree.topLevelItemCount(), 2)

            # Removing a key from reader refreshes the on_reader filtered view live
            win._reader_book_match_keys = {normalize_book_match_key("Starlight Journey.epub")}
            win._refresh_reader_highlights_everywhere()
            self._wait_online_query(win)
            self.assertEqual(win.online_lib_tree.topLevelItemCount(), 1)
            self.assertEqual(win.online_lib_tree.topLevelItem(0).text(0), "✓ Starlight Journey")

            # Turning off reader highlight clears prefix and empties on_reader filter
            win.on_reader_highlight_toggled(False)
            self._wait_online_query(win)
            self.assertEqual(win.online_lib_tree.topLevelItemCount(), 0)

            idx_all = win.online_lib_status_filter.findData("all")
            win.online_lib_status_filter.setCurrentIndex(idx_all)
            self._wait_online_query(win)
            self.assertEqual(win.online_lib_tree.topLevelItemCount(), 3)
            for i in range(3):
                self.assertFalse(win.online_lib_tree.topLevelItem(i).text(0).startswith("✓ "))
        finally:
            win._close_online_catalog_index()
            win.deleteLater()

    def test_online_send_to_reader_button_and_worker_flow(self) -> None:
        win = _DummyLibraryWindow(self.base_dir, self.creds)
        try:
            src = LibrarySourceConfig(
                source_id="litres_send_test",
                provider_type=PROVIDER_LITRES,
                name="Synthetic LitRes",
                url="https://api.example.test",
                auth_type=AUTH_WEB_SESSION,
            )
            win.app_settings["online_libraries"] = [src.to_dict()]

            fb2_path = os.path.join(self.base_dir, "reader_send_sample.fb2")
            with open(fb2_path, "w", encoding="utf-8") as f:
                f.write(
                    '<?xml version="1.0" encoding="utf-8"?>'
                    '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">'
                    "<description><title-info>"
                    "<author><first-name>Ivan</first-name><last-name>Ivanov</last-name></author>"
                    "<book-title>Reader Ready Book</book-title>"
                    "<lang>ru</lang>"
                    "</title-info></description>"
                    "<body><section><p>Hello reader</p></section></body>"
                    "</FictionBook>"
                )

            idx = OnlineLibraryCatalogIndex(win._online_catalog_db_path())
            idx.upsert_books(
                "litres_send_test",
                [
                    RemoteBook(
                        source_id="litres_send_test",
                        remote_id="s1",
                        title="Reader Ready Book",
                        authors=["Ivanov Ivan"],
                        media_type=MEDIA_TYPE_TEXT,
                        available_formats=["fb2"],
                        local_path=fb2_path,
                        local_format="fb2",
                    ),
                    RemoteBook(
                        source_id="litres_send_test",
                        remote_id="s2",
                        title="Cloud Only Book",
                        authors=["Petrov Petr"],
                        media_type=MEDIA_TYPE_TEXT,
                        available_formats=["fb2"],
                    ),
                ],
            )

            win._refresh_online_library_view_on_show()
            win._select_library_source("litres_send_test")
            self._wait_online_query(win)

            # Initially disabled with zero badges
            self.assertFalse(win.online_lib_send_reader_btn.isEnabled())
            self.assertEqual(win.online_lib_send_reader_btn.badge_count, 0)
            self.assertEqual(win.online_lib_add_conv_btn.badge_count, 0)
            self.assertEqual(win.online_lib_download_sel_btn.badge_count, 0)

            # Check only the downloaded book -> buttons enabled with badge count 1 and clean labels
            for i in range(win.online_lib_tree.topLevelItemCount()):
                it = win.online_lib_tree.topLevelItem(i)
                if "Reader Ready Book" in it.text(0):
                    it.setCheckState(0, Qt.CheckState.Checked)
                    break

            self.assertTrue(win.online_lib_send_reader_btn.isEnabled())
            self.assertEqual(win.online_lib_send_reader_btn.text(), tr("library.btn_send_to_reader_empty"))
            self.assertEqual(win.online_lib_send_reader_btn.badge_count, 1)
            self.assertEqual(win.online_lib_add_conv_btn.text(), tr("library.btn_add_to_converter_empty"))
            self.assertEqual(win.online_lib_add_conv_btn.badge_count, 1)
            self.assertEqual(win.online_lib_clear_checks_btn.badge_count, 1)
            self.assertEqual(win.online_lib_download_sel_btn.badge_count, 0)

            # Checking the cloud book updates Download Selected badge without altering downloaded badges
            for i in range(win.online_lib_tree.topLevelItemCount()):
                it = win.online_lib_tree.topLevelItem(i)
                if "Cloud Only Book" in it.text(0):
                    it.setCheckState(0, Qt.CheckState.Checked)
                    break
            self.assertTrue(win.online_lib_download_sel_btn.isEnabled())
            self.assertEqual(win.online_lib_download_sel_btn.text(), tr("online_lib.btn_download_sel"))
            self.assertEqual(win.online_lib_download_sel_btn.badge_count, 1)
            self.assertEqual(win.online_lib_clear_checks_btn.badge_count, 2)
            self.assertEqual(win.online_lib_send_reader_btn.badge_count, 1)

            # Trigger Send to Reader and wait for FileImportWorker to finish
            win._send_online_books_to_reader()
            deadline = time.monotonic() + 10.0
            while not win.sent_to_reader_items and time.monotonic() < deadline:
                self._app.processEvents()
                time.sleep(0.02)

            self.assertEqual(len(win.sent_to_reader_items), 1)
            self.assertEqual(win.sent_to_reader_items[0]["meta"]["title"], "Reader Ready Book")
            self.assertEqual(os.path.abspath(win.sent_to_reader_items[0]["path"]), os.path.abspath(fb2_path))
        finally:
            win._close_online_catalog_index()
            win.deleteLater()

    def test_offline_verify_local_files_and_snapshot_preserves_online_state(self) -> None:
        win = _DummyLibraryWindow(self.base_dir, self.creds)
        try:
            src = LibrarySourceConfig(
                source_id="opds_offline",
                provider_type=PROVIDER_OPDS,
                name="Offline OPDS",
                url="https://offline.example.test/opds",
                auth_type=AUTH_NONE,
            )
            win.app_settings["online_libraries"] = [src.to_dict()]

            vanished_fp = os.path.join(self.base_dir, "vanished_book.fb2")
            with open(vanished_fp, "w", encoding="utf-8") as f:
                f.write("<FictionBook/>")

            idx = OnlineLibraryCatalogIndex(win._online_catalog_db_path())
            idx.upsert_books(
                "opds_offline",
                [
                    RemoteBook(
                        source_id="opds_offline",
                        remote_id="off1",
                        title="Vanished Local Book",
                        authors=["Author One"],
                        media_type=MEDIA_TYPE_TEXT,
                        available_formats=["fb2"],
                        local_path=vanished_fp,
                        local_format="fb2",
                    ),
                    RemoteBook(
                        source_id="opds_offline",
                        remote_id="off2",
                        title="Persistent Cloud Book",
                        authors=["Author Two"],
                        media_type=MEDIA_TYPE_TEXT,
                        available_formats=["epub"],
                    ),
                ],
            )

            # Remove file externally while offline, then open source (no network needed)
            os.remove(vanished_fp)
            win._refresh_online_library_view_on_show()
            win._select_library_source("opds_offline")
            self._wait_online_query(win)

            # verify_local_files() should have cleared stale local_path
            self.assertEqual(idx.get_book("opds_offline", "off1").local_path, "")
            idx_dl = win.online_lib_status_filter.findData("downloaded")
            win.online_lib_status_filter.setCurrentIndex(idx_dl)
            self._wait_online_query(win)
            self.assertEqual(win.online_lib_tree.topLevelItemCount(), 0)

            # Set search, filter, and checked item, then round-trip through UiStateSnapshot
            idx_cloud = win.online_lib_status_filter.findData("cloud")
            win.online_lib_status_filter.setCurrentIndex(idx_cloud)
            win.online_lib_search_edit.setText("Vanished")
            self._wait_online_query(win)
            self.assertEqual(win.online_lib_tree.topLevelItemCount(), 1)
            win.online_lib_tree.topLevelItem(0).setCheckState(0, Qt.CheckState.Checked)
            self.assertEqual(win._online_checked_rids, {"off1"})

            snap = capture_ui_state(win)
            self.assertEqual(snap.online_lib_search, "Vanished")
            self.assertEqual(snap.online_lib_status_filter, "cloud")
            self.assertEqual(snap.online_lib_checked_rids, {"off1"})

            # Mutate state and restore snapshot (simulating apply_language())
            win._select_library_source("")
            win.online_lib_search_edit.setText("")
            win.online_lib_status_filter.setCurrentIndex(0)
            win._online_checked_rids.clear()

            restore_ui_state(win, snap)
            self._wait_online_query(win)
            self.assertEqual(win._active_library_source_id, "opds_offline")
            self.assertEqual(win.online_lib_search_edit.text(), "Vanished")
            self.assertEqual(win.online_lib_status_filter.currentData(), "cloud")
            self.assertEqual(win._online_checked_rids, {"off1"})
            self.assertEqual(win.online_lib_tree.topLevelItemCount(), 1)
            self.assertEqual(win.online_lib_tree.topLevelItem(0).checkState(0), Qt.CheckState.Checked)
        finally:
            win._close_online_catalog_index()
            win.deleteLater()

    def test_litres_rail_icon_and_session_fallback_warning(self) -> None:
        from core.online_libraries import create_provider
        from ui.svg_icons import SVG_ICONS

        self.assertIn("litres", SVG_ICONS)
        failing_creds = OnlineLibraryCredentials(
            saver_fn=lambda _acc, _val: False,
            loader_fn=lambda _acc: None,
            availability_fn=lambda: False,
        )
        win = _DummyLibraryWindow(self.base_dir, failing_creds)
        try:
            src = LibrarySourceConfig(
                source_id="litres_icon_test",
                provider_type=PROVIDER_LITRES,
                name="LitRes",
                url="https://www.litres.ru",
                auth_type=AUTH_WEB_SESSION,
            )
            win.app_settings["online_libraries"] = [src.to_dict()]
            win._refresh_online_library_view_on_show()

            btn = win._online_rail_buttons["litres_icon_test"]
            self.assertEqual(btn.icon_name, "litres")

            # Applying SID when keychain fails warns user, yet session works in memory
            persisted = win._apply_source_secret(src, "SID=session_mem_fallback_123")
            self.assertFalse(persisted)
            self.assertTrue(any(kind == "warning" for kind, _txt in win.toasts))

            prov = create_provider(src, credentials=win._online_credentials)
            self.assertTrue(prov.has_saved_session())
        finally:
            win._close_online_catalog_index()
            win.deleteLater()

    def test_litres_browser_login_button_visibility_and_web_session_apply(self) -> None:
        from unittest.mock import patch

        # Legacy LitRes config with auth_type="password" normalizes safely to web_session
        migrated = LibrarySourceConfig.from_dict({"provider_type": "litres", "auth_type": "password"})
        self.assertEqual(migrated.auth_type, AUTH_WEB_SESSION)

        dlg = OnlineLibrarySourceDialog(
            None,
            source=None,
            existing_ids=set(),
            default_path_template=DEFAULT_PATH_TEMPLATE,
            credentials=self.creds,
        )
        try:
            idx_litres = dlg.provider_combo.findData(PROVIDER_LITRES)
            self.assertGreaterEqual(idx_litres, 0)
            dlg.provider_combo.setCurrentIndex(idx_litres)
            self.assertTrue(dlg.btn_litres_browser_login.isVisibleTo(dlg))
            self.assertEqual(dlg.auth_combo.count(), 1)
            self.assertEqual(dlg.auth_combo.currentData(), AUTH_WEB_SESSION)
            self.assertEqual(dlg.auth_combo.findData("password"), -1)

            # Clicking browser login passes start_url= cleanly (no TypeError) and applies result
            captured_kwargs: dict = {}

            class _FakeLoginDlg:
                class DialogCode:
                    Accepted = 1

                def __init__(self, parent=None, *, start_url: str = ""):
                    captured_kwargs["parent"] = parent
                    captured_kwargs["start_url"] = start_url
                    self.result_sid = "webview_sid_42"
                    self.result_user_name = "reader_demo"
                    self.result_session_payload = {
                        "sid": "webview_sid_42",
                        "cookies": {"SID": "webview_sid_42"},
                        "user_name": "reader_demo",
                        "extra_headers": {"app-id": "115"},
                        "catalog_endpoint": "",
                    }

                def exec(self) -> int:
                    return self.DialogCode.Accepted

                def deleteLater(self) -> None:
                    pass

            with (
                patch("ui.dialogs.online_library_dialog.is_embedded_browser_supported", return_value=True),
                patch("ui.dialogs.online_library_dialog.LitresLoginDialog", _FakeLoginDlg),
            ):
                dlg._on_litres_browser_login()

            self.assertIn("start_url", captured_kwargs)
            self.assertTrue(captured_kwargs["start_url"].startswith("https://"))
            self.assertEqual(dlg.secret_edit.text(), "webview_sid_42")
            self.assertIsNotNone(dlg._captured_web_session)
            self.assertEqual(dlg._captured_web_session.get("sid"), "webview_sid_42")

            idx_opds = dlg.provider_combo.findData(PROVIDER_OPDS)
            dlg.provider_combo.setCurrentIndex(idx_opds)
            self.assertFalse(dlg.btn_litres_browser_login.isVisibleTo(dlg))
        finally:
            dlg.deleteLater()

        win = _DummyLibraryWindow(self.base_dir, self.creds)
        try:
            src = LibrarySourceConfig(
                source_id="litres_webview_test",
                provider_type=PROVIDER_LITRES,
                name="LitRes",
                url="https://www.example.test",
                auth_type=AUTH_WEB_SESSION,
            )
            ok = win._apply_source_secret(
                src,
                "ws_demo_99",
                web_session={
                    "sid": "ws_demo_99",
                    "extra_headers": {"app-id": "115"},
                },
            )
            self.assertTrue(ok)
            saved = self.creds.load_session_json("litres_webview_test")
            self.assertEqual(saved.get("sid"), "ws_demo_99")
            self.assertEqual(saved.get("extra_headers"), {"app-id": "115"})
        finally:
            win._close_online_catalog_index()
            win.deleteLater()


    def test_select_undownloaded_export_html_and_open_on_website(self) -> None:
        from unittest.mock import patch

        win = _DummyLibraryWindow(self.base_dir, self.creds)
        try:
            src = LibrarySourceConfig(
                source_id="litres_export_test",
                provider_type=PROVIDER_LITRES,
                name="LitRes Export",
                url="https://litres.example.test",
                auth_type=AUTH_WEB_SESSION,
            )
            win.app_settings["online_libraries"] = [src.to_dict()]

            local_fp = os.path.join(self.base_dir, "local_ready.fb2")
            with open(local_fp, "w", encoding="utf-8") as f:
                f.write("<FictionBook/>")

            idx = OnlineLibraryCatalogIndex(win._online_catalog_db_path())
            idx.upsert_books(
                "litres_export_test",
                [
                    RemoteBook(
                        source_id="litres_export_test",
                        remote_id="e1",
                        title="Downloaded Book",
                        authors=["Author A"],
                        media_type=MEDIA_TYPE_TEXT,
                        local_path=local_fp,
                        local_format="fb2",
                    ),
                    RemoteBook(
                        source_id="litres_export_test",
                        remote_id="e2",
                        title="Cloud Book",
                        authors=["Author B"],
                        media_type=MEDIA_TYPE_TEXT,
                        available_formats=["fb2"],
                        extra_json='{"book_url": "https://litres.example.test/book/cloud-e2/", "download_allowed": true}',
                    ),
                    RemoteBook(
                        source_id="litres_export_test",
                        remote_id="e3",
                        title="Online Only Book",
                        authors=["Author C"],
                        media_type=MEDIA_TYPE_TEXT,
                        is_drm_only=True,
                        extra_json='{"download_allowed": false, "download_error_code": "only_online"}',
                    ),
                ],
            )
            win._refresh_online_library_view_on_show()
            win._select_library_source("litres_export_test")
            self._wait_online_query(win)

            # Select all undownloaded selects e2 and e3, not e1
            win._select_all_undownloaded_online_books()
            self.assertEqual(win._online_checked_rids, {"e2", "e3"})
            self.assertTrue(win.online_lib_export_html_btn.isEnabled())

            # Export HTML to file
            out_html = os.path.join(self.base_dir, "undownloaded.html")
            win._export_undownloaded_online_books_html(save_path=out_html)
            self.assertTrue(os.path.isfile(out_html))
            with open(out_html, encoding="utf-8") as f:
                html_text = f.read()
            self.assertIn("Cloud Book", html_text)
            self.assertIn("Online Only Book", html_text)
            self.assertNotIn("Downloaded Book", html_text)
            self.assertIn("https://litres.example.test/book/cloud-e2/", html_text)
            self.assertIn("/book/e3/", html_text)

            # Open on website uses QDesktopServices.openUrl with safe URL
            opened_urls: list[str] = []

            def _fake_open_url(qurl):
                opened_urls.append(qurl.toString())
                return True

            with patch("ui.controllers.online_library_view.QDesktopServices.openUrl", side_effect=_fake_open_url):
                book_e2 = idx.get_book("litres_export_test", "e2")
                win._open_online_book_on_website(book_e2)
            self.assertEqual(opened_urls, ["https://litres.example.test/book/cloud-e2/"])
        finally:
            win._close_online_catalog_index()
            win.deleteLater()

    def test_source_dialog_wrapping_hint_does_not_clip_vertically(self) -> None:
        dlg = OnlineLibrarySourceDialog(
            None,
            source=None,
            existing_ids=set(),
            default_path_template=DEFAULT_PATH_TEMPLATE,
            credentials=self.creds,
        )
        try:
            idx_litres = dlg.provider_combo.findData(PROVIDER_LITRES)
            dlg.provider_combo.setCurrentIndex(idx_litres)
            dlg.resize(560, dlg.sizeHint().height())
            dlg.show()
            self._app.processEvents()
            lbl = dlg.litres_pagination_hint_lbl
            w = max(lbl.width(), 240)
            needed_h = lbl.heightForWidth(w)
            self.assertGreater(needed_h, 0)
            self.assertGreaterEqual(lbl.minimumHeight(), needed_h)
            self.assertGreaterEqual(lbl.height(), needed_h)
        finally:
            dlg.hide()
            dlg.deleteLater()

    def test_source_dialog_preferred_format_selection_and_restore(self) -> None:
        from core.online_libraries import (
            DEFAULT_FORMAT_PRIORITY,
            build_format_priority,
        )

        dlg = OnlineLibrarySourceDialog(
            None,
            source=None,
            existing_ids=set(),
            default_path_template=DEFAULT_PATH_TEMPLATE,
            credentials=self.creds,
        )
        try:
            # По умолчанию выбрана Локальная папка — выбор формата скачивания скрыт
            self.assertEqual(dlg.provider_combo.currentData(), PROVIDER_LOCAL_FOLDER)
            self.assertFalse(dlg.format_priority_combo.isVisibleTo(dlg))
            # Видимо для LitRes и OPDS, скрыто для Author.Today
            idx_litres = dlg.provider_combo.findData(PROVIDER_LITRES)
            dlg.provider_combo.setCurrentIndex(idx_litres)
            self.assertTrue(dlg.format_priority_combo.isVisibleTo(dlg))
            idx_at = dlg.provider_combo.findData(PROVIDER_AUTHOR_TODAY)
            dlg.provider_combo.setCurrentIndex(idx_at)
            self.assertFalse(dlg.format_priority_combo.isVisibleTo(dlg))
            dlg.provider_combo.setCurrentIndex(idx_litres)
            self.assertTrue(dlg.format_priority_combo.isVisibleTo(dlg))

            # По умолчанию — Авто (DEFAULT_FORMAT_PRIORITY)
            self.assertEqual(dlg.format_priority_combo.currentData(), "")
            cfg_auto, _ = dlg._collect_and_validate()
            self.assertIsNotNone(cfg_auto)
            self.assertEqual(cfg_auto.format_priority, DEFAULT_FORMAT_PRIORITY)

            # Выбор FB3 доступен и ставит fb3 на первое место
            idx_fb3 = dlg.format_priority_combo.findData("fb3")
            self.assertGreaterEqual(idx_fb3, 0)
            dlg.format_priority_combo.setCurrentIndex(idx_fb3)
            cfg_fb3, _ = dlg._collect_and_validate()
            self.assertIsNotNone(cfg_fb3)
            self.assertEqual(cfg_fb3.format_priority, build_format_priority("fb3"))

            # Выбор PRC ставит prc на первое место с фолбэком по остальным форматам FBC GUI
            idx_prc = dlg.format_priority_combo.findData("prc")
            self.assertGreaterEqual(idx_prc, 0)
            dlg.format_priority_combo.setCurrentIndex(idx_prc)
            cfg_prc, _ = dlg._collect_and_validate()
            self.assertIsNotNone(cfg_prc)
            self.assertEqual(cfg_prc.format_priority, build_format_priority("prc"))
        finally:
            dlg.deleteLater()

        # Повторное открытие диалога редактирования восстанавливает выбранный формат
        dlg_edit = OnlineLibrarySourceDialog(
            None,
            source=cfg_prc,
            existing_ids={cfg_prc.source_id},
            default_path_template=DEFAULT_PATH_TEMPLATE,
            credentials=self.creds,
        )
        try:
            self.assertEqual(dlg_edit.format_priority_combo.currentData(), "prc")
            idx_fb3_edit = dlg_edit.format_priority_combo.findData("fb3")
            self.assertGreaterEqual(idx_fb3_edit, 0)
            dlg_edit.format_priority_combo.setCurrentIndex(idx_fb3_edit)
            cfg_fb3_edit, _ = dlg_edit._collect_and_validate()
            self.assertIsNotNone(cfg_fb3_edit)
            self.assertEqual(cfg_fb3_edit.format_priority, build_format_priority("fb3"))
            idx_epub = dlg_edit.format_priority_combo.findData("epub")
            dlg_edit.format_priority_combo.setCurrentIndex(idx_epub)
            cfg_epub, _ = dlg_edit._collect_and_validate()
            self.assertIsNotNone(cfg_epub)
            self.assertEqual(cfg_epub.format_priority, build_format_priority("epub"))
        finally:
            dlg_edit.deleteLater()

    def test_source_dialog_provider_order_and_default_local_folder(self) -> None:
        dlg = OnlineLibrarySourceDialog(
            None,
            source=None,
            existing_ids=set(),
            default_path_template=DEFAULT_PATH_TEMPLATE,
            credentials=self.creds,
        )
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
        finally:
            dlg.deleteLater()

    def test_source_dialog_provider_order_en_puts_opds_second(self) -> None:
        prev_lang = LOCALE.lang_code
        LOCALE.set_language("en")
        try:
            dlg = OnlineLibrarySourceDialog(
                None,
                source=None,
                existing_ids=set(),
                default_path_template=DEFAULT_PATH_TEMPLATE,
                credentials=self.creds,
            )
            try:
                providers = [dlg.provider_combo.itemData(i) for i in range(dlg.provider_combo.count())]
                self.assertEqual(
                    providers,
                    [
                        PROVIDER_LOCAL_FOLDER,
                        PROVIDER_OPDS,
                        PROVIDER_INPX,
                        PROVIDER_INPX_7Z,
                        PROVIDER_LITRES,
                        PROVIDER_AUTHOR_TODAY,
                    ],
                )
                self.assertEqual(dlg.provider_combo.currentData(), PROVIDER_LOCAL_FOLDER)
            finally:
                dlg.deleteLater()
        finally:
            LOCALE.set_language(prev_lang)

    def test_rail_orders_local_folders_inpx_litres_author_today_opds(self) -> None:
        win = _DummyLibraryWindow(self.base_dir, self.creds)
        try:
            sources = [
                LibrarySourceConfig(
                    source_id="opds_1",
                    provider_type=PROVIDER_OPDS,
                    name="OPDS 1",
                    url="https://opds.example.test/feed",
                    auth_type=AUTH_NONE,
                ),
                LibrarySourceConfig(
                    source_id="at_1",
                    provider_type=PROVIDER_AUTHOR_TODAY,
                    name="Author.Today 1",
                    url="https://author.today",
                    auth_type=AUTH_WEB_SESSION,
                ),
                LibrarySourceConfig(
                    source_id="litres_1",
                    provider_type=PROVIDER_LITRES,
                    name="LitRes 1",
                    url="https://api.litres.ru",
                    auth_type=AUTH_WEB_SESSION,
                ),
                LibrarySourceConfig(
                    source_id="inpx_7z_1",
                    provider_type=PROVIDER_INPX_7Z,
                    name="FLibrary 7z",
                    custom_dir=os.path.join(self.base_dir, "flibusta7z.inpx"),
                ),
                LibrarySourceConfig(
                    source_id="local_1",
                    provider_type=PROVIDER_LOCAL_FOLDER,
                    name="Комиксы",
                    custom_dir=self.base_dir,
                ),
                LibrarySourceConfig(
                    source_id="inpx_1",
                    provider_type=PROVIDER_INPX,
                    name="Флибуста ZIP",
                    custom_dir=os.path.join(self.base_dir, "flibusta.inpx"),
                ),
                LibrarySourceConfig(
                    source_id="litres_2",
                    provider_type=PROVIDER_LITRES,
                    name="LitRes 2",
                    url="https://api.litres.ru",
                    auth_type=AUTH_WEB_SESSION,
                ),
                LibrarySourceConfig(
                    source_id="local_2",
                    provider_type=PROVIDER_LOCAL_FOLDER,
                    name="Книги",
                    custom_dir=self.base_dir,
                ),
            ]
            win.app_settings["online_libraries"] = [s.to_dict() for s in sources]
            win._rebuild_library_source_rail()

            layout = win.lib_rail_sources_layout
            ordered_widgets = [
                layout.itemAt(i).widget()
                for i in range(layout.count())
                if layout.itemAt(i).widget() is not None
            ]
            btn_to_id = {btn: sid for sid, btn in win._online_rail_buttons.items()}
            actual_order = [btn_to_id[w] for w in ordered_widgets if w in btn_to_id]
            self.assertEqual(
                actual_order,
                ["local_1", "local_2", "inpx_1", "inpx_7z_1", "litres_1", "litres_2", "at_1", "opds_1"],
            )
        finally:
            win._close_online_catalog_index()
            win.deleteLater()

    def test_remembers_last_opened_library_source_and_falls_back_when_missing(self) -> None:
        src_inpx = LibrarySourceConfig(
            source_id="inpx_main",
            provider_type=PROVIDER_INPX,
            name="Флибуста",
            custom_dir=os.path.join(self.base_dir, "flibusta.inpx"),
        )
        src = LibrarySourceConfig(
            source_id="local_books",
            provider_type=PROVIDER_LOCAL_FOLDER,
            name="Мои книги",
            custom_dir=self.base_dir,
        )

        # Сессия 1: выбираем локальную папку-библиотеку — ID сохраняется в app_settings
        win1 = _DummyLibraryWindow(self.base_dir, self.creds)
        try:
            win1.app_settings["online_libraries"] = [src_inpx.to_dict(), src.to_dict()]
            win1._refresh_online_library_view_on_show()
            self.assertEqual(win1._active_library_source_id, "local_books")
            saves_before = win1.saved_count

            win1._select_library_source("inpx_main")
            self.assertEqual(win1._active_library_source_id, "inpx_main")
            self.assertEqual(win1.app_settings["online_libraries_active_source"], "inpx_main")
            self.assertEqual(win1.saved_count, saves_before + 1)

            # Повторный показ вкладки не делает лишнюю запись настроек
            win1._refresh_online_library_view_on_show()
            self.assertEqual(win1.saved_count, saves_before + 1)
            persisted_settings = dict(win1.app_settings)
        finally:
            win1._close_online_catalog_index()
            win1.deleteLater()

        # Сессия 2: новое окно с теми же настройками сразу открывает последнюю библиотеку
        win2 = _DummyLibraryWindow(self.base_dir, self.creds)
        try:
            win2.app_settings.update(persisted_settings)
            win2._refresh_online_library_view_on_show()
            self.assertEqual(win2._active_library_source_id, "inpx_main")
            self.assertEqual(win2.lib_source_stack.currentIndex(), LIB_SOURCE_VIEW_LOCAL)
            self.assertEqual(win2._online_rail_buttons["inpx_main"].property("active"), "true")
            self.assertEqual(win2._online_rail_buttons["local_books"].property("active"), "false")
            self.assertEqual(win2.saved_count, 0)
        finally:
            win2._close_online_catalog_index()
            win2.deleteLater()

        # Сессия 3: если источников нет — показывается пустой экран LIB_SOURCE_VIEW_EMPTY
        win3 = _DummyLibraryWindow(self.base_dir, self.creds)
        try:
            win3.app_settings["online_libraries"] = []
            win3.app_settings["online_libraries_active_source"] = "removed_source"
            win3._refresh_online_library_view_on_show()
            self.assertEqual(win3._active_library_source_id, "")
            self.assertEqual(win3.lib_source_stack.currentIndex(), LIB_SOURCE_VIEW_EMPTY)
            self.assertEqual(win3.app_settings["online_libraries_active_source"], "")
            self.assertGreaterEqual(win3.saved_count, 1)
        finally:
            win3._close_online_catalog_index()
            win3.deleteLater()

    def test_add_and_edit_library_auto_scans_contents(self) -> None:
        from unittest.mock import patch

        win = _DummyLibraryWindow(self.base_dir, self.creds)
        try:
            scan_dir = os.path.join(self.base_dir, "my_books")
            os.makedirs(scan_dir, exist_ok=True)
            new_local = LibrarySourceConfig(
                source_id="local_auto",
                provider_type=PROVIDER_LOCAL_FOLDER,
                name="Новые книги",
                custom_dir=scan_dir,
            )

            class _FakeAddDialog:
                class DialogCode:
                    Accepted = 1

                def __init__(self, *args, **kwargs):
                    self.result_source = new_local
                    self.result_secret = None
                    self.result_web_session = None

                def exec(self):
                    return self.DialogCode.Accepted

                def deleteLater(self):
                    pass

            synced_ids: list[str] = []
            win._sync_active_online_source = lambda: synced_ids.append(win._active_library_source_id)

            with patch("ui.controllers.online_library_controller.OnlineLibrarySourceDialog", _FakeAddDialog):
                win._add_online_library_source()

            self.assertEqual(win._active_library_source_id, "local_auto")
            self.assertEqual(synced_ids, ["local_auto"])

            # При редактировании пути локальной папки также запускается повторное сканирование
            scan_dir2 = os.path.join(self.base_dir, "my_books_v2")
            os.makedirs(scan_dir2, exist_ok=True)
            edited_local = LibrarySourceConfig(
                source_id="local_auto",
                provider_type=PROVIDER_LOCAL_FOLDER,
                name="Новые книги",
                custom_dir=scan_dir2,
            )

            class _FakeEditDialog(_FakeAddDialog):
                def __init__(self, *args, **kwargs):
                    super().__init__(*args, **kwargs)
                    self.result_source = edited_local

            with patch("ui.controllers.online_library_controller.OnlineLibrarySourceDialog", _FakeEditDialog):
                win._edit_active_online_source()

            self.assertEqual(synced_ids, ["local_auto", "local_auto"])
        finally:
            win._close_online_catalog_index()
            win.deleteLater()


if __name__ == "__main__":
    unittest.main()
