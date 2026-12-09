"""Offscreen PyQt6 tests for Stage 4 Online Libraries UI (collapsible rail, dialog, controller)."""

from __future__ import annotations

import os
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication, QMainWindow, QWidget

from core.i18n import LOCALE, init_locale
from core.online_libraries import (
    AUTH_BASIC,
    AUTH_NONE,
    AUTH_WEB_SESSION,
    DEFAULT_PATH_TEMPLATE,
    FILENAME_MODE_TEMPLATE,
    MEDIA_TYPE_TEXT,
    PROVIDER_LITRES,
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
from ui.dialogs.online_library_dialog import OnlineLibrarySourceDialog
from ui.pages.library_page import (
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


class _DummyLibraryWindow(OnlineLibraryControllerMixin, QMainWindow):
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
        }
        self._online_credentials = credentials
        self.saved_count = 0
        self.enqueued_paths: list[str] = []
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

    def show_toast(self, text: str, kind: str = "info", **_kwargs) -> None:
        self.toasts.append((kind, text))

    def __getattr__(self, name: str):
        # No-op stubs for local INPX slots connected by build_library_page
        if any(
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

    def tearDown(self) -> None:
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
            src = LibrarySourceConfig(
                source_id="opds_home",
                provider_type=PROVIDER_OPDS,
                name="Synthetic OPDS",
                url="https://books.example.test/opds",
                auth_type=AUTH_NONE,
            )
            win.app_settings["online_libraries"] = [src.to_dict()]
            win._refresh_online_library_view_on_show()

            # Expanded by default
            self.assertEqual(win.lib_source_rail.width(), ONLINE_RAIL_WIDTH_EXPANDED)
            self.assertTrue(win.lib_rail_title_lbl.isVisibleTo(win.lib_source_rail))
            self.assertEqual(win.lib_source_stack.currentIndex(), LIB_SOURCE_VIEW_LOCAL)
            self.assertIn("opds_home", win._online_rail_buttons)

            # Toggle collapse
            win._toggle_library_source_rail()
            self.assertEqual(win.lib_source_rail.width(), ONLINE_RAIL_WIDTH_COLLAPSED)
            self.assertEqual(win.app_settings["online_libraries_sidebar_collapsed"], "true")
            self.assertEqual(win.lib_rail_local_btn.text(), "")
            self.assertEqual(win._online_rail_buttons["opds_home"].text(), "")
            self.assertEqual(win.lib_rail_add_btn.text(), "")
            self.assertGreaterEqual(win.saved_count, 1)

            # Switch to online source
            win._select_library_source("opds_home")
            self.assertEqual(win.lib_source_stack.currentIndex(), LIB_SOURCE_VIEW_ONLINE)
            self.assertEqual(win._active_library_source_id, "opds_home")

            # UiStateSnapshot preserves active source across language switch
            snap = capture_ui_state(win)
            self.assertEqual(snap.library_active_source_id, "opds_home")
            win._select_library_source("local")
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

            self.assertEqual(win.online_lib_tree.topLevelItemCount(), 3)

            # Check DRM item is not user-checkable while text non-DRM items are
            items_by_title = {
                win.online_lib_tree.topLevelItem(i).text(0): win.online_lib_tree.topLevelItem(i)
                for i in range(win.online_lib_tree.topLevelItemCount())
            }
            self.assertTrue(bool(items_by_title["Alpha Synthetic Chronicle"].flags() & Qt.ItemFlag.ItemIsUserCheckable))
            self.assertFalse(bool(items_by_title["Gamma Protected Edition"].flags() & Qt.ItemFlag.ItemIsUserCheckable))

            # Filter by status = downloaded
            idx_dl = win.online_lib_status_filter.findData("downloaded")
            win.online_lib_status_filter.setCurrentIndex(idx_dl)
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
            self.assertEqual(win.online_lib_tree.topLevelItemCount(), 1)
            self.assertEqual(win.online_lib_tree.topLevelItem(0).text(0), "Beta Cloud Novel")
        finally:
            win._close_online_catalog_index()
            win.deleteLater()


if __name__ == "__main__":
    unittest.main()
