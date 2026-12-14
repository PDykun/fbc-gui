import unittest

from ui.controllers import (
    ConversionController,
    PresetsController,
    PreviewController,
    QueueController,
    SettingsController,
    UpdatesController,
)


class _DummyCombo:
    def __init__(self, data):
        self._data = data

    def currentData(self):
        return self._data

    def currentText(self):
        return str(self._data or "")


class _FakeSettingsHost(SettingsController):
    def __init__(self):
        self.app_settings = {}
        self.saved = 0
        self.fbc_updated = 0
        self.preview_refreshed = 0
        self.scheduled = []
        self.grayscale_cb = _DummyCombo("luma")
        self.fit_to_screen_cb = _DummyCombo("true")
        self.cover_resize_cb = _DummyCombo("stretch")

    def save_app_settings(self):
        self.saved += 1

    def update_fbc_config_file(self):
        self.fbc_updated += 1

    def refresh_preview(self):
        self.preview_refreshed += 1

    def _schedule_settings_save(self, update_fbc_config=False):
        self.scheduled.append(update_fbc_config)

    def _get_combo_data(self, cb, default=""):
        data = cb.currentData()
        return data if data is not None else default


class TestControllers(unittest.TestCase):
    def test_settings_controller_consolidated_handlers(self):
        host = _FakeSettingsHost()

        host.on_footnotes_mode_changed("inline")
        self.assertEqual(host.app_settings["footnotes_mode"], "inline")
        self.assertEqual(host.saved, 1)
        self.assertEqual(host.fbc_updated, 1)

        host.on_toc_placement_changed("invalid_value")
        self.assertEqual(host.app_settings["toc_page_placement"], "after")

        host.on_toc_type_changed("flat")
        self.assertEqual(host.app_settings["toc_type"], "flat")

        host.on_skip_existing_toggled(True)
        self.assertEqual(host.app_settings["skip_existing"], "true")
        self.assertEqual(host.fbc_updated, 3)  # skip_existing не переписывает config.yaml

        host.on_raster_format_changed("png")
        self.assertEqual(host.app_settings["raster_format"], "png")
        self.assertEqual(host.preview_refreshed, 1)

        host.on_grayscale_changed()
        self.assertEqual(host.app_settings["grayscale"], "luma")
        self.assertEqual(host.preview_refreshed, 2)

        host.on_page_map_size_changed("abc")
        self.assertNotIn("page_map_size", host.app_settings)
        self.assertEqual(host.scheduled, [])

        host.on_page_map_size_changed("2500")
        self.assertEqual(host.app_settings["page_map_size"], "2500")
        self.assertEqual(host.scheduled, [True])

    def test_main_window_inherits_all_controllers_and_facades(self):
        import fbc_gui
        import ui.dialogs as dialogs
        from core import fb2_processor

        for ctrl in (
            SettingsController,
            PresetsController,
            PreviewController,
            QueueController,
            ConversionController,
            UpdatesController,
        ):
            self.assertTrue(issubclass(fbc_gui.MainWindow, ctrl))

        # Проверка ключевых реэкспортов фасадов после декомпозиции
        for sym in (
            "parse_metadata",
            "update_fb2_xml",
            "inspect_fb2",
            "repair_and_optimize_fb2",
            "convert_book_file",
            "plan_organize_fb2_files",
            "DEFAULT_FILENAME_TOKENS",
        ):
            self.assertTrue(hasattr(fb2_processor, sym), f"Missing fb2_processor.{sym}")

        for dlg_sym in (
            "show_themed_message",
            "ConversionProgressDialog",
            "BookEditDialog",
            "BatchEditDialog",
            "BookInspectorDialog",
            "OrganizeBooksDialog",
            "MetadataLookupDialog",
        ):
            self.assertTrue(hasattr(dialogs, dlg_sym), f"Missing ui.dialogs.{dlg_sym}")

    def test_main_window_instantiates_and_builds_all_pages(self):
        import os
        from unittest.mock import patch

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication

        import fbc_gui

        app = QApplication.instance() or QApplication([])
        with (
            patch.object(fbc_gui.MainWindow, "load_app_settings", lambda self: None),
            patch.object(fbc_gui.MainWindow, "_ensure_fbc_on_startup", lambda self, *a, **kw: None),
            patch.object(fbc_gui.MainWindow, "_schedule_startup_update_check", lambda self, *a, **kw: None),
        ):
            win = fbc_gui.MainWindow()
            try:
                from ui.pages import (
                    PAGE_ABOUT_INDEX,
                    PAGE_CONVERTER_INDEX,
                    PAGE_LIBRARY_INDEX,
                    PAGE_SETTINGS_INDEX,
                    PAGE_STYLES_INDEX,
                )
                self.assertEqual(win.pages.count(), 6)
                self.assertFalse(hasattr(win, "_page_preview_legacy_slot"))
                self.assertTrue(win.nav_buttons[PAGE_LIBRARY_INDEX].isHidden())
                self.assertIn(fbc_gui.APP_VERSION, win.lbl_app_version.text())
                self.assertIn(str(fbc_gui.BUILD_NUMBER), win.lbl_app_version.text())
                for idx in (PAGE_CONVERTER_INDEX, PAGE_STYLES_INDEX, PAGE_SETTINGS_INDEX, PAGE_ABOUT_INDEX):
                    win.switch_page(idx)
                    self.assertEqual(win.pages.currentIndex(), idx)
            finally:
                from PyQt6.QtCore import QEvent

                win._force_quit = True
                win.close()
                win.deleteLater()
                app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                app.processEvents()

    def test_xml_io_rejects_doctype_and_oversized_plain_fb2(self):
        import os
        import tempfile

        from core.fb2.xml_io import _parse_fb2_root, _read_plain_file_limited

        xxe = b'<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe "boom">]><FictionBook/>'
        self.assertIsNone(_parse_fb2_root(xxe))

        with tempfile.TemporaryDirectory() as td:
            fp = os.path.join(td, "big.fb2")
            with open(fp, "wb") as fh:
                fh.write(b"x" * 2048)
            with self.assertRaises(ValueError):
                _read_plain_file_limited(fp, max_bytes=1024)

    def test_converter_error_handler_preserves_called_process_error_when_log_unreadable(self):
        import os
        import subprocess
        import tempfile
        from unittest.mock import patch

        from core.fb2.converter import convert_book_file

        sample_fb2 = (
            b'<?xml version="1.0" encoding="utf-8"?>'
            b'<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">'
            b'<description><title-info><book-title>T</book-title></title-info></description>'
            b'<body><section><p>Hi</p></section></body></FictionBook>'
        )
        with tempfile.TemporaryDirectory() as td:
            src = os.path.join(td, "b.fb2")
            with open(src, "wb") as fh:
                fh.write(sample_fb2)
            data = {"path": src, "display_name": "b.fb2", "meta": {"title": "T"}, "xml": sample_fb2}
            real_open = open

            def _fail_proc(cmd, cwd, cancel_event=None):
                with real_open(os.path.join(cwd, "fbc.log"), "w", encoding="utf-8") as lf:
                    lf.write("error details")
                raise subprocess.CalledProcessError(2, cmd, output="", stderr="")

            def _guarded_open(path, *args, **kwargs):
                if str(path).endswith("fbc.log"):
                    raise OSError("locked")
                return real_open(path, *args, **kwargs)

            with patch("core.fb2_processor._run_cancellable_process", side_effect=_fail_proc), \
                 patch("builtins.open", side_effect=_guarded_open):
                with self.assertRaises(RuntimeError) as ctx:
                    convert_book_file("fbc", "config.yaml", td, data, td, "epub3", {})
                self.assertIn("fbc exit code 2", str(ctx.exception))


    def test_preset_none_option_default_and_resets_settings_and_css(self):
        import os
        import tempfile
        from unittest.mock import patch

        from PyQt6.QtWidgets import QApplication, QComboBox, QPushButton

        from core.config import get_default_app_settings
        from core.css_preview import get_default_css_ui_state
        from core.presets import save_preset

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        app = QApplication.instance() or QApplication([])
        self.assertIsNotNone(app)

        with tempfile.TemporaryDirectory() as td:
            presets_dir = os.path.join(td, "presets")
            css_path = os.path.join(td, "ebook_styles.css")
            save_preset(presets_dir, "My Kindle", {"output_format": "kfx", "device_profile": "kindle"}, "body {}")

            class _FakePresetHost(PresetsController):
                def __init__(self):
                    self.presets_dir = presets_dir
                    self.bundled_presets_dir = os.path.join(td, "bundled")
                    self.fonts_dir = ""
                    self.css_path = css_path
                    self.app_settings = get_default_app_settings()
                    self.app_settings["active_user_preset"] = ""
                    self.user_preset_combo = QComboBox()
                    self.btn_preset_apply = QPushButton()
                    self.btn_preset_delete = QPushButton()
                    self.btn_preset_restore = QPushButton()
                    self.saved = 0
                    self.fbc_updated = 0

                def _has_blocking_workers(self):
                    return False

                def save_app_settings(self):
                    self.saved += 1

                def update_fbc_config_file(self):
                    self.fbc_updated += 1

                def create_widgets(self):
                    pass

                def _update_undo_redo_ui(self):
                    pass

                def _repopulate_table_from_files_data(self, _sel):
                    pass

                def load_and_parse_css_to_gui(self):
                    pass

                def save_visual_css(self, show_alert=False):
                    pass

                def apply_theme(self, _theme, save=False):
                    pass

                def switch_page(self, _idx):
                    pass

                def refresh_preview(self):
                    pass

            host = _FakePresetHost()
            host.refresh_user_presets_combo()

            # 1. Пункт «Нет» первый и выбран по умолчанию; кнопки «Удалить» и «Сбросить» неактивны
            self.assertEqual(host.user_preset_combo.currentIndex(), 0)
            self.assertEqual(host.user_preset_combo.itemData(0), PresetsController._PRESET_NONE_DATA)
            self.assertEqual(host.user_preset_combo.count(), 2)
            self.assertTrue(host.btn_preset_apply.isEnabled())
            self.assertFalse(host.btn_preset_delete.isEnabled())
            self.assertFalse(host.btn_preset_restore.isEnabled())

            # 2. Имитируем применённый пресет и пользовательские правки, затем выбираем «Нет»
            host.app_settings["active_user_preset"] = "My Kindle"
            host.app_settings["output_format"] = "kfx"
            host.app_settings["device_profile"] = "kindle"
            host.app_settings["filename_mode"] = "custom"
            host.app_settings["css_ui_state"] = {"h1_cl": "black", "drop_color": "black"}
            host.app_settings["smtp_host"] = "smtp.keep.me"
            host.app_settings["custom_output_dir"] = "/keep/my/dir"
            host.user_preset_combo.setCurrentIndex(0)

            with patch("ui.controllers.presets_controller.show_themed_message") as mock_msg:
                host.on_user_preset_activated(0)
                mock_msg.assert_called_once()

            defaults = get_default_app_settings()
            self.assertEqual(host.app_settings["active_user_preset"], "")
            self.assertEqual(host.app_settings["output_format"], defaults["output_format"])
            self.assertEqual(host.app_settings["device_profile"], defaults["device_profile"])
            self.assertEqual(host.app_settings["filename_mode"], defaults["filename_mode"])
            self.assertEqual(host.app_settings["css_ui_state"], get_default_css_ui_state())
            self.assertEqual(host.app_settings["smtp_host"], "smtp.keep.me")
            self.assertEqual(host.app_settings["custom_output_dir"], "/keep/my/dir")
            self.assertTrue(os.path.isfile(css_path))
            self.assertEqual(host.user_preset_combo.currentIndex(), 0)


    def test_single_source_version_and_targeted_preset_ui_refresh(self):
        import os
        from unittest.mock import patch

        from PyQt6.QtWidgets import QApplication

        import core.fbc_manager as fbc_manager
        import core.metadata_lookup as metadata_lookup
        import core.version as version_mod
        import fbc_gui

        # 1. Единый источник версии core/version.py
        self.assertEqual(fbc_gui.__version__, version_mod.__version__)
        self.assertEqual(fbc_gui.__build__, version_mod.__build__)
        self.assertIn(version_mod.__version__, fbc_manager.FBC_HTTP_USER_AGENT)
        self.assertIn(version_mod.__version__, metadata_lookup.LOOKUP_USER_AGENT)

        # 2. При применении пресета не пересоздаются page_converter, table, search_edit и page_preview
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        app = QApplication.instance() or QApplication([])
        with (
            patch.object(fbc_gui.MainWindow, "_ensure_fbc_on_startup", lambda self, *a, **kw: None),
            patch.object(fbc_gui.MainWindow, "_schedule_startup_update_check", lambda self, *a, **kw: None),
        ):
            win = fbc_gui.MainWindow()
            try:
                from ui.pages import PAGE_SETTINGS_INDEX

                orig_converter_page = win.page_converter
                orig_table = win.table
                orig_search = win.search_edit
                orig_preview_page = win.page_preview
                orig_settings_page = win.page_settings
                win.search_edit.setText("Толстой")
                win.switch_page(PAGE_SETTINGS_INDEX)

                with (
                    patch.object(win, "save_app_settings", lambda: None),
                    patch.object(win, "update_fbc_config_file", lambda: None),
                    patch.object(win, "save_visual_css", lambda show_alert=False: True),
                ):
                    ok = win._apply_preset_payload(
                        {"name": "TestPreset", "settings": {"output_format": "kfx", "grayscale": "luma"}},
                        selected_name="TestPreset",
                    )

                self.assertTrue(ok)
                self.assertIs(win.page_converter, orig_converter_page)
                self.assertIs(win.table, orig_table)
                self.assertIs(win.search_edit, orig_search)
                self.assertIs(win.page_preview, orig_preview_page)
                self.assertIsNot(win.page_settings, orig_settings_page)
                self.assertEqual(win.search_edit.text(), "Толстой")
                self.assertEqual(win.format_combo.currentData(), "kfx")
                self.assertEqual(win.pages.currentIndex(), PAGE_SETTINGS_INDEX)
            finally:
                from PyQt6.QtCore import QEvent

                win._force_quit = True
                win.close()
                win.deleteLater()
                app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                app.processEvents()

    def test_updates_controller_schedules_quit_application_on_should_quit(self):
        from unittest.mock import patch

        class _FakeUpdateHost(UpdatesController):
            def __init__(self):
                self._update_dl_dlg = None
                self._update_dl_worker = None
                self.quit_called = 0

            def quit_application(self):
                self.quit_called += 1

        host = _FakeUpdateHost()
        with patch("ui.controllers.updates_controller.show_themed_message"), \
             patch("ui.controllers.updates_controller.QTimer.singleShot") as mock_single:
            host._on_update_dl_finished({"ok": True, "should_quit": True, "cancelled": False})

        mock_single.assert_called_once_with(150, host.quit_application)

    def test_segmented_tab_bar_qss_scoping_avoids_bare_qtabbar_properties(self):
        import os
        import re

        from PyQt6.QtWidgets import QApplication

        from ui.dialogs.common import SegmentedTabBar

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        _app = QApplication.instance() or QApplication([])
        bar = SegmentedTabBar()
        self.assertEqual(bar.objectName(), "SegmentedTabBar")

        themes_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "themes")
        for fname in sorted(os.listdir(themes_dir)):
            if not fname.endswith(".qss"):
                continue
            with open(os.path.join(themes_dir, fname), encoding="utf-8") as fh:
                qss = fh.read()
            bare_blocks = re.findall(r"(?m)^QTabBar\s*\{([^}]*)\}", qss)
            for blk in bare_blocks:
                self.assertNotIn("qproperty-trackColor", blk, f"{fname} leaks trackColor onto bare QTabBar")
                self.assertNotIn("qproperty-trackBorderColor", blk, f"{fname} leaks trackBorderColor onto bare QTabBar")
            self.assertIn("QTabBar#SegmentedTabBar", qss, f"{fname} missing QTabBar#SegmentedTabBar block")

    def test_book_edit_dialog_source_and_target_labels_expand_without_clipping(self):
        import os
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication

        from ui.dialogs.book_edit import BookEditDialog

        app = QApplication.instance() or QApplication([])
        data = {
            "display_name": "Kornev_Chertopoloh-Kornev-_1_Aspekt-belee-smerti.TbEqvA.805803.fb2.zip",
            "meta": {
                "last": "Корнев",
                "first": "Павел",
                "mid": "Николаевич",
                "series": "Чертополох [Корнев]",
                "num": "1",
                "title": "Аспект белее смерти",
            },
        }
        dlg = BookEditDialog(None, data, "kfx")
        try:
            dlg.show()
            app.processEvents()
            field_w = dlg.ed_last.width()
            self.assertGreaterEqual(dlg.lbl_src_val.width(), field_w)
            self.assertGreaterEqual(dlg.lbl_src_val.height(), dlg.lbl_src_val.heightForWidth(dlg.lbl_src_val.width()))
            self.assertEqual(dlg.lbl_src_val.toolTip(), data["display_name"])

            dlg.ed_title.setText("Очень длинное название книги для проверки автоматического переноса строк без обрезания")
            app.processEvents()
            self.assertGreaterEqual(dlg.lbl_target_val.width(), field_w)
            self.assertGreaterEqual(
                dlg.lbl_target_val.height(),
                dlg.lbl_target_val.heightForWidth(dlg.lbl_target_val.width()),
            )
            self.assertEqual(dlg.lbl_target_val.toolTip(), dlg.lbl_target_val.text())
        finally:
            dlg.close()
            app.processEvents()

    def test_preview_controller_caches_book_preview_and_debounces_style_change(self):
        import os
        from unittest.mock import patch

        from PyQt6.QtWidgets import QApplication

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        _app = QApplication.instance() or QApplication([])

        class _FakePreviewHost(PreviewController):
            def __init__(self):
                self._loading_css = False
                self.saved = 0
                self.refreshed = 0

            def save_visual_css(self, show_alert=False):
                self.saved += 1

            def refresh_preview(self):
                self.refreshed += 1

        host = _FakePreviewHost()
        book = {
            "source_key": "book_1",
            "path": "/nonexistent/book_1.fb2",
            "meta": {"title": "First", "last": "Author"},
            "cover_bytes": b"IMG1",
            "cover_mime": "image/jpeg",
        }
        with patch("ui.controllers.preview_controller.get_book_xml", return_value=b"<FictionBook/>") as mock_xml, \
             patch("ui.controllers.preview_controller.extract_book_preview_data", return_value={"title": "First"}) as mock_ext:
            p1 = host._get_cached_book_preview(book)
            p2 = host._get_cached_book_preview(book)
            self.assertEqual(p1, {"title": "First"})
            self.assertIs(p1, p2)
            self.assertEqual(mock_xml.call_count, 1)
            self.assertEqual(mock_ext.call_count, 1)

            book["meta"] = {"title": "Changed", "last": "Author"}
            host._get_cached_book_preview(book)
            self.assertEqual(mock_ext.call_count, 2)

        host.on_style_param_changed()
        self.assertEqual(host.saved, 1)
        self.assertEqual(host.refreshed, 0)
        self.assertTrue(host._preview_refresh_timer.isActive())
        host._preview_refresh_timer.stop()

    def test_updates_controller_warns_once_on_unverified_fbc(self):
        from unittest.mock import patch

        class _FakeFbcHost(UpdatesController):
            def __init__(self):
                self._fbc_worker = None
                self._fbc_setup_dlg = None
                self._fbc_ready_callback = None
                self.fbc_cmd = ""
                self.fbc_version = ""

            def update_header_status(self):
                pass

        host = _FakeFbcHost()
        res = {"ok": True, "path": "/usr/local/bin/fbc", "version": "2.1.1", "unverified": True, "reason": "offline"}
        with patch("ui.controllers.updates_controller.show_themed_message") as mock_msg:
            host._on_fbc_check_finished(res)
            host._on_fbc_check_finished(res)

        mock_msg.assert_called_once()
        self.assertEqual(mock_msg.call_args[0][3], "warning")

    def test_tray_controller_quit_application_closes_modals_and_schedules_quit(self):
        import os
        from unittest.mock import patch

        from PyQt6.QtWidgets import QApplication, QDialog

        from ui.controllers import TrayWatchController

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        app = QApplication.instance() or QApplication([])

        class _FakeTrayHost(TrayWatchController):
            def __init__(self):
                self._force_quit = False
                self.closed = False

            def close(self):
                self.closed = True

        host = _FakeTrayHost()
        modal = QDialog()
        modal.show()
        app.processEvents()
        try:
            with patch("ui.controllers.tray_controller.QTimer.singleShot") as mock_single:
                host.quit_application()
            self.assertTrue(host._force_quit)
            self.assertTrue(host.closed)
            self.assertFalse(modal.isVisible())
            mock_single.assert_called_once_with(0, app.quit)
        finally:
            modal.close()
            app.processEvents()

    def test_segmented_tabs_retain_python_bar_and_keyring_copy(self):
        import os

        from PyQt6.QtWidgets import QApplication

        from core.i18n import tr
        from ui.dialogs.common import SegmentedTabBar, create_segmented_tabs

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        _app = QApplication.instance() or QApplication([])
        tabs = create_segmented_tabs()
        self.assertIsInstance(tabs.tabBar(), SegmentedTabBar)
        self.assertIs(tabs._segmented_tab_bar, tabs.tabBar())
        self.assertGreaterEqual(tabs.tabBar().metaObject().indexOfProperty("trackColor"), 0)

        self.assertNotIn("settings.json", tr("settings.lookup_keyring_warning").lower())

    def test_send_test_email_rejects_crlf_in_app_name_subject(self):
        from core.email_sender import send_test_email

        cfg = {
            "smtp_host": "smtp.example.com",
            "smtp_port": "465",
            "smtp_security": "ssl",
            "smtp_user": "user@example.com",
            "smtp_password": "secret",
            "email_from": "user@example.com",
            "email_to": "reader@example.com",
        }
        with self.assertRaises(ValueError):
            send_test_email(cfg, "FBC\r\nBcc: evil@example.com", "2.12")

    def test_dark_theme_modal_dialogs_render_opaque_dark_background(self):
        import os

        from PyQt6.QtWidgets import QApplication

        from ui.dialogs.book_edit import BatchEditDialog, BookEditDialog
        from ui.dialogs.inspector import BookInspectorDialog
        from ui.dialogs.watch_folder import WatchFolderRuleDialog
        from ui.theme import build_qpalette_from_qss, build_theme_qss, init_themes

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        app = QApplication.instance() or QApplication([])
        themes_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "themes")
        init_themes(themes_dir, themes_dir)

        for fname in sorted(os.listdir(themes_dir)):
            if not fname.endswith(".qss"):
                continue
            with open(os.path.join(themes_dir, fname), encoding="utf-8") as fh:
                qss_src = fh.read()
            self.assertLess(
                qss_src.index("QWidget {"),
                qss_src.index("QMainWindow, QDialog"),
                f"{fname}: QWidget rule must precede QDialog rule",
            )

        sample_book = {
            "path": "/tmp/a.fb2",
            "display_name": "a.fb2",
            "meta": {"title": "T", "last": "A", "first": "B", "mid": "", "series": "", "num": ""},
        }
        sample_report = {
            "xml_valid_strict": True,
            "xml_recovered": False,
            "encoding": "utf-8",
            "size_bytes": 100,
            "chapter_count": 0,
            "paragraph_count": 1,
            "footnotes_count": 0,
            "images": [],
            "toc": [],
            "warnings": [],
        }

        for family in ("Modern", "Golden"):
            qss = build_theme_qss(family, family, "dark")
            pal = build_qpalette_from_qss(qss, "dark")
            app.setPalette(pal)
            app.setStyleSheet(qss)
            for dlg in (
                BookInspectorDialog(None, "a.fb2", sample_report),
                BookEditDialog(None, sample_book, "kfx"),
                BatchEditDialog(None, 2, {}),
                WatchFolderRuleDialog(None),
            ):
                try:
                    dlg.show()
                    app.processEvents()
                    px = dlg.grab().toImage().pixelColor(4, 4)
                    self.assertEqual(px.alpha(), 255, f"{family} {type(dlg).__name__} background must be opaque")
                    self.assertLess(px.lightness(), 60, f"{family} {type(dlg).__name__} background must be dark, got {px.name()}")
                finally:
                    dlg.close()
                    app.processEvents()

    def test_modal_dialogs_cancel_and_late_signals_are_crash_safe(self):
        import os

        from PyQt6.QtWidgets import QApplication

        from ui.dialogs import (
            ConversionProgressDialog,
            CoverStudioDialog,
            FbcSetupDialog,
            ImportProgressDialog,
            UpdateDownloadDialog,
        )

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        app = QApplication.instance() or QApplication([])

        # 1. CoverStudioDialog: отмена останавливает отложенный таймер перерисовки
        cs_dlg = CoverStudioDialog(None, book_data={"meta": {"title": "Дюна", "last": "Герберт"}})
        cs_dlg._schedule_preview()
        self.assertTrue(cs_dlg._debounce_timer.isActive())
        cs_dlg.reject()
        self.assertTrue(cs_dlg._closing)
        self.assertFalse(cs_dlg._debounce_timer.isActive())
        cs_dlg.deleteLater()
        app.processEvents()

        # 2. Progress/Setup/Update диалоги: повторная отмена и запоздалые update_* после finish_and_close безопасны
        for dlg in (
            ConversionProgressDialog(None, 3, show_email=True),
            ImportProgressDialog(None),
            FbcSetupDialog(None),
            UpdateDownloadDialog(None, version_str="2.12"),
        ):
            hits = []
            dlg.cancel_requested.connect(lambda h=hits: h.append(1))
            dlg.reject()
            dlg.reject()  # повторный клик/Esc не должен дублировать сигнал
            self.assertEqual(len(hits), 1)
            self.assertFalse(dlg.btn_cancel.isEnabled())
            dlg.finish_and_close()
            dlg.finish_and_close()  # идемпотентность
            if hasattr(dlg, "update_conversion"):
                dlg.update_conversion(1, "late")
                dlg.update_email(50, "late")
            if hasattr(dlg, "update_progress"):
                dlg.update_progress(1, 2, "late.fb2")
            if hasattr(dlg, "update_download_progress"):
                dlg.update_download_progress(10, 100, "asset")
                dlg.set_status_text("late")
            dlg.deleteLater()
            app.processEvents()

        # 3. UpdatesController: запоздалые сигналы FbcEnsureWorker после завершения не переоткрывают зомби-диалог
        class _FakeUpdateHost(UpdatesController):
            def __init__(self):
                self._closing = False
                self._fbc_worker = None
                self._fbc_setup_dlg = None
                self._update_dl_worker = None
                self._update_dl_dlg = None

        u_host = _FakeUpdateHost()
        u_host._on_fbc_status_changed("downloading:not_found")
        u_host._on_fbc_progress_changed(10, 100, "fbc.zip")
        self.assertIsNone(u_host._fbc_setup_dlg)
        u_host._cancel_fbc_worker()
        u_host._cancel_update_dl_worker()

        # 4. QueueController / SettingsController: безопасная отмена при удалённом C++ воркере
        class _DeletedWorker:
            def requestInterruption(self):
                raise RuntimeError("wrapped C/C++ object deleted")

            def cancel(self):
                raise RuntimeError("wrapped C/C++ object deleted")

        class _FakeQueueHost(QueueController):
            def __init__(self):
                self._import_worker = _DeletedWorker()

        class _FakeSyncHost(SettingsController):
            def __init__(self):
                self._device_sync_worker = _DeletedWorker()
                self._device_sync_cancelled = False

        _FakeQueueHost()._cancel_import_worker()
        sync_host = _FakeSyncHost()
        sync_host._on_device_sync_cancel_requested()
        self.assertTrue(sync_host._device_sync_cancelled)

    def test_send_to_reader_clicked_accepts_qt_bool_signal_and_target_items(self):
        import os
        import tempfile

        with tempfile.TemporaryDirectory() as td:
            lib_zip = os.path.join(td, "fb2-0001-0002.zip")
            folder_fb2 = os.path.join(td, "folder_book.fb2")
            with open(lib_zip, "wb") as fh:
                fh.write(b"PK")
            with open(folder_fb2, "wb") as fh:
                fh.write(b"<FictionBook/>")

            class _FakeSendHost(SettingsController):
                def __init__(self):
                    self.app_settings = {
                        "device_sync_mode": "mtp",
                        "output_format": "kfx",
                        "device_profile": "kindle",
                        "save_mode": "source",
                    }
                    self.files_data = {
                        "id_lib": {
                            "path": lib_zip,
                            "archive_entry": "12345.fb2",
                            "meta": {"title": "Из библиотеки", "last": "Автор"},
                        },
                        "id_folder": {
                            "path": folder_fb2,
                            "archive_entry": None,
                            "meta": {"title": "Из папки", "last": "Другой"},
                        },
                    }
                    self.converted_calls = []
                    self.sync_calls = []

                def _run_conversion(self, items, debug=False, show_summary_on_success=True, device_sync_params=None):
                    self.converted_calls.append((list(items), device_sync_params))

                def run_device_sync(self, dry_run=False, source_dir_override="", explicit_files=None):
                    self.sync_calls.append((dry_run, source_dir_override, explicit_files))

            host = _FakeSendHost()
            # 1. Имитация клика QPushButton.clicked(bool=False) на панели конвертера
            host.send_to_reader_clicked(False)
            self.assertEqual(len(host.converted_calls), 1)
            self.assertEqual(len(host.converted_calls[0][0]), 2)

            # 2. Явная передача target_items (отправка из Библиотеки)
            host.converted_calls.clear()
            host.send_to_reader_clicked(target_items=[host.files_data["id_lib"]])
            self.assertEqual(len(host.converted_calls), 1)
            self.assertEqual(len(host.converted_calls[0][0]), 1)
            self.assertEqual(host.converted_calls[0][0][0]["archive_entry"], "12345.fb2")

    def test_send_to_reader_respects_checkboxes_selection_and_updates_badge(self):
        import os
        import tempfile

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtCore import Qt
        from PyQt6.QtWidgets import QApplication, QTableWidget, QTableWidgetItem

        from ui.theme import BadgeButton

        _app = QApplication.instance() or QApplication([])

        with tempfile.TemporaryDirectory() as td:
            paths = []
            for idx in range(3):
                fp = os.path.join(td, f"book_{idx}.fb2")
                with open(fp, "wb") as fh:
                    fh.write(b"<FictionBook/>")
                paths.append(fp)

            class _FakeUnifiedSendHost(QueueController, SettingsController):
                def __init__(self):
                    self.app_settings = {
                        "device_sync_mode": "mtp",
                        "output_format": "kfx",
                        "device_profile": "kindle",
                        "save_mode": "source",
                    }
                    self.files_data = {
                        f"id_{i}": {
                            "path": paths[i],
                            "archive_entry": None,
                            "meta": {"title": f"Book {i}", "last": "Author"},
                        }
                        for i in range(3)
                    }
                    self.table = QTableWidget(3, 9)
                    self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
                    for i in range(3):
                        it = QTableWidgetItem(f"book_{i}.fb2")
                        it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                        it.setCheckState(Qt.CheckState.Unchecked)
                        it.setData(Qt.ItemDataRole.UserRole, f"id_{i}")
                        self.table.setItem(i, 0, it)
                    self.btn_convert = BadgeButton("Конвертировать")
                    self.btn_sync_device = BadgeButton("На ридер")
                    self.converted_calls = []
                    self.sync_calls = []

                def _run_conversion(self, items, debug=False, show_summary_on_success=True, device_sync_params=None):
                    self.converted_calls.append(([it.get("item_id") for it in items], device_sync_params))

                def run_device_sync(self, dry_run=False, source_dir_override="", explicit_files=None, device_id=None):
                    self.sync_calls.append((dry_run, source_dir_override, explicit_files))

            host = _FakeUnifiedSendHost()

            # 1. Ничего не отмечено и не выделено → бейдж 0, отправляются все 3 книги
            host.update_convert_button_text()
            self.assertEqual(host.btn_convert.badge_count, 0)
            self.assertEqual(host.btn_sync_device.badge_count, 0)
            host.send_to_reader_clicked()
            self.assertEqual(len(host.converted_calls), 1)
            self.assertEqual(set(host.converted_calls[0][0]), {"id_0", "id_1", "id_2"})

            # 2. Выделена одна строка (без чекбоксов) → бейдж 1, отправляется только она
            host.converted_calls.clear()
            host.table.selectRow(1)
            host.update_convert_button_text()
            self.assertEqual(host.btn_convert.badge_count, 1)
            self.assertEqual(host.btn_sync_device.badge_count, 1)
            host.send_to_reader_clicked()
            self.assertEqual(len(host.converted_calls), 1)
            self.assertEqual(host.converted_calls[0][0], ["id_1"])

            # 3. Отмечены чекбоксами 0 и 2 (при выделенной строке 1) → приоритет у чекбоксов, бейдж 2
            host.converted_calls.clear()
            host.table.item(0, 0).setCheckState(Qt.CheckState.Checked)
            host.table.item(2, 0).setCheckState(Qt.CheckState.Checked)
            host.update_convert_button_text()
            self.assertEqual(host.btn_convert.badge_count, 2)
            self.assertEqual(host.btn_sync_device.badge_count, 2)
            host.send_to_reader_clicked()
            self.assertEqual(len(host.converted_calls), 1)
            self.assertEqual(host.converted_calls[0][0], ["id_0", "id_2"])

            # 4. Явный target_items (например, из Библиотеки) по-прежнему имеет приоритет над выбором в таблице
            host.converted_calls.clear()
            host.send_to_reader_clicked(target_items=[host.files_data["id_1"]])
            self.assertEqual(len(host.converted_calls), 1)
            self.assertEqual(host.converted_calls[0][0], ["id_1"])

    def test_xml_prolog_security_and_single_pass_conversion_optimization(self):
        import os
        import tempfile
        from unittest.mock import patch

        from core.fb2.converter import convert_book_file
        from core.fb2.xml_io import _has_disallowed_xml_declarations

        # 1. Защита от DOCTYPE при смещении >64 КБ и в UTF-16 сохранена
        padded_doctype = (b"<!--" + b"a" * 70000 + b"-->\n<!DOCTYPE foo><FictionBook/>")
        self.assertTrue(_has_disallowed_xml_declarations(padded_doctype))
        utf16_doctype = '<?xml version="1.0" encoding="utf-16"?><!DOCTYPE foo><FictionBook/>'.encode("utf-16")
        self.assertTrue(_has_disallowed_xml_declarations(utf16_doctype))
        normal_fb2 = (
            b'<?xml version="1.0" encoding="utf-8"?>'
            b'<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">'
            b'<description><title-info><book-title>T</book-title></title-info></description>'
            b'<body><section><p>Hi</p></section></body></FictionBook>'
        )
        self.assertFalse(_has_disallowed_xml_declarations(normal_fb2))

        # 2. При неизменённых метаданных из ZIP-архива update_fb2_xml не вызывается
        with tempfile.TemporaryDirectory() as td:
            meta = {"title": "T", "last": "A"}
            data = {
                "path": os.path.join(td, "archive.zip"),
                "archive_entry": "book.fb2",
                "display_name": "book.fb2",
                "meta": dict(meta),
                "orig_meta": dict(meta),
                "cover_modified": False,
                "xml": normal_fb2,
            }

            def _fake_fbc(cmd, cwd, cancel_event=None):
                out_dir = cmd[-1]
                with open(os.path.join(out_dir, "out.kfx"), "wb") as fh:
                    fh.write(b"KFX")
                return "", ""

            with patch("core.fb2.converter.update_fb2_xml") as mock_upd, \
                 patch("core.fb2_processor._run_cancellable_process", side_effect=_fake_fbc):
                created = convert_book_file("fbc", "config.yaml", td, data, td, "kfx", {}, image_color_profile="none")
                self.assertEqual(len(created), 1)
                mock_upd.assert_not_called()

    def test_library_books_never_output_into_library_folder(self):
        import os
        import tempfile

        from core.config import is_library_book_item, resolve_book_output_dir

        with tempfile.TemporaryDirectory() as td:
            lib_dir = os.path.join(td, "inpx_lib")
            out_dir = os.path.join(td, "lib_out")
            disk_dir = os.path.join(td, "disk_books")
            tmp_dir = os.path.join(td, "temp_sync")
            for d in (lib_dir, out_dir, disk_dir, tmp_dir):
                os.makedirs(d, exist_ok=True)
            inpx_path = os.path.join(lib_dir, "flibusta.inpx")
            lib_zip = os.path.join(lib_dir, "fb2-0001.zip")
            disk_fb2 = os.path.join(disk_dir, "book.fb2")
            for fp in (inpx_path, lib_zip, disk_fb2):
                with open(fp, "wb") as fh:
                    fh.write(b"x")

            settings = {
                "library_inpx_path": inpx_path,
                "library_output_dir": out_dir,
            }
            lib_item_flag = {"path": lib_zip, "archive_entry": "1.fb2", "from_library": True}
            lib_item_path = {"path": lib_zip, "archive_entry": "2.fb2"}
            disk_item = {"path": disk_fb2, "archive_entry": None}

            self.assertTrue(is_library_book_item(lib_item_flag, settings))
            self.assertTrue(is_library_book_item(lib_item_path, settings))
            self.assertFalse(is_library_book_item(disk_item, settings))

            # Обычная конвертация: книги из Библиотеки -> library_output_dir, с диска -> исходная папка
            self.assertEqual(
                resolve_book_output_dir(lib_item_flag, "source", "", settings),
                out_dir,
            )
            self.assertEqual(
                resolve_book_output_dir(lib_item_path, "source", "", settings),
                out_dir,
            )
            self.assertEqual(
                resolve_book_output_dir(disk_item, "source", "", settings),
                os.path.abspath(disk_dir),
            )

            # Отправка «На ридер»: книги из Библиотеки -> временная папка, с диска -> исходная папка
            self.assertEqual(
                resolve_book_output_dir(lib_item_flag, "source", "", settings, library_temp_dir=tmp_dir),
                tmp_dir,
            )
            self.assertEqual(
                resolve_book_output_dir(disk_item, "source", "", settings, library_temp_dir=tmp_dir),
                os.path.abspath(disk_dir),
            )
            # При «Удалять сконвертированные файлы после отправки на ридер» (temp_for_all=True) -> все книги во временную папку
            self.assertEqual(
                resolve_book_output_dir(disk_item, "source", "", settings, library_temp_dir=tmp_dir, temp_for_all=True),
                tmp_dir,
            )


    def test_main_window_close_stops_startup_timers_and_blocks_late_workers(self):
        import gc
        import os
        import time
        from unittest.mock import patch

        from PyQt6.QtWidgets import QApplication

        import fbc_gui

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        app = QApplication.instance() or QApplication([])

        with patch.object(fbc_gui.MainWindow, "load_app_settings", lambda self: None):
            win = fbc_gui.MainWindow()
            win.app_settings["last_update_check"] = 0
            self.assertTrue(win._startup_fbc_timer.isActive())
            self.assertTrue(win._startup_update_timer.isActive())

            win._force_quit = True
            win.close()
            app.processEvents()

            self.assertTrue(win._closing)
            self.assertFalse(win._startup_fbc_timer.isActive())
            self.assertFalse(win._startup_update_timer.isActive())

            # Повторный или запоздалый вызов стартовых проверок после close() не должен запускать QThread
            win._ensure_fbc_on_startup()
            win._schedule_startup_update_check()
            win.check_for_updates(manual=False)
            self.assertIsNone(win._fbc_worker)
            self.assertIsNone(win._update_worker)

            # Ждём дольше интервала _startup_fbc_timer (150 мс), прогоняем события и GC
            time.sleep(0.2)
            app.processEvents()
            self.assertIsNone(win._fbc_worker)
            self.assertIsNone(win._update_worker)

            from PyQt6.QtCore import QEvent

            win.deleteLater()
            app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            app.processEvents()
            del win
            gc.collect()
            app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            app.processEvents()

    def test_mtp_exports_and_segmented_tab_bar_zero_warnings(self):
        import gc
        import os

        from PyQt6.QtCore import qInstallMessageHandler
        from PyQt6.QtWidgets import QApplication

        from core import mtp
        from ui.dialogs.watch_folder import WatchFolderRuleDialog
        from ui.theme import build_theme_qss, init_themes

        for sym in (
            "MtpSession",
            "MtpDeviceInfo",
            "MtpBookItem",
            "MtpError",
            "MtpCancelledError",
            "list_mtp_devices",
            "is_mtp_backend_available",
            "normalize_mtp_path",
            "find_libmtp_library",
            "_LibMtpBackend",
            "_WpdBackend",
        ):
            self.assertTrue(hasattr(mtp, sym), f"Missing core.mtp.{sym}")

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        app = QApplication.instance() or QApplication([])
        themes_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "themes")
        init_themes(themes_dir, themes_dir)
        app.setStyleSheet(build_theme_qss("Modern", "Modern", "dark"))

        qt_warns = []
        prev_handler = qInstallMessageHandler(
            lambda _mode, _ctx, msg: qt_warns.append(msg)
            if ("trackColor" in msg or "trackBorderColor" in msg)
            else None
        )
        try:
            dlg = WatchFolderRuleDialog(None, rule={"folder": "/tmp"})
            dlg.close()
            dlg.deleteLater()
            app.processEvents()
            del dlg
            gc.collect()
            app.processEvents()
        finally:
            qInstallMessageHandler(prev_handler)

        self.assertEqual(qt_warns, [])

    def test_save_and_repair_in_source_do_not_mutate_input_when_mutate_false(self):
        import os
        import tempfile

        from core.fb2.diagnostics import repair_book_in_source
        from core.fb2.metadata import parse_metadata, save_book_changes_to_source

        valid_fb2 = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0" '
            'xmlns:l="http://www.w3.org/1999/xlink">'
            "<description><title-info>"
            "<author><first-name>Лев</first-name><last-name>Толстой</last-name></author>"
            "<book-title>Война и мир</book-title>"
            "</title-info></description>"
            "<body><section><p>Текст.</p></section></body>"
            "</FictionBook>"
        ).encode()

        with tempfile.TemporaryDirectory() as td:
            fb2_path = os.path.join(td, "book.fb2")
            with open(fb2_path, "wb") as fh:
                fh.write(valid_fb2)

            orig_meta = parse_metadata(valid_fb2)
            new_meta = {**orig_meta, "title": "Обновлённое название"}
            new_cov = b"\xff\xd8\xff\xe0NEWCOV"
            data = {
                "path": fb2_path,
                "archive_entry": None,
                "display_name": "book.fb2",
                "meta": dict(new_meta),
                "orig_meta": dict(orig_meta),
                "cover_bytes": new_cov,
                "cover_mime": "image/jpeg",
                "cover_modified": True,
                "xml": valid_fb2,
                "warnings": ["missing_cover"],
            }

            saved_path, updates = save_book_changes_to_source(data, mutate=False, return_updates=True)
            self.assertEqual(saved_path, fb2_path)
            # Исходный словарь не должен мутироваться
            self.assertTrue(data["cover_modified"])
            self.assertEqual(data["orig_meta"]["title"], "Война и мир")
            self.assertEqual(data["xml"], valid_fb2)
            self.assertEqual(data["warnings"], ["missing_cover"])
            # Возвращённые обновления содержат новые поля
            self.assertFalse(updates["cover_modified"])
            self.assertEqual(updates["orig_meta"]["title"], "Обновлённое название")
            self.assertEqual(updates["orig_cover_bytes"], new_cov)
            self.assertEqual(updates["warnings"], [])
            self.assertIn("Обновлённое название".encode(), updates["xml"])

            # Проверка repair_book_in_source(..., mutate=False)
            broken_fb2 = valid_fb2.replace("Война и мир".encode(), "Война & мир".encode())
            broken_path = os.path.join(td, "broken.fb2")
            with open(broken_path, "wb") as fh:
                fh.write(broken_fb2)
            broken_data = {
                "path": broken_path,
                "archive_entry": None,
                "display_name": "broken.fb2",
                "meta": {"title": "Война & мир", "last": "Толстой", "first": "Лев"},
                "cover_bytes": new_cov,
                "xml": broken_fb2,
                "warnings": ["broken_xml"],
            }
            stats = repair_book_in_source(broken_data, mutate=False)
            self.assertTrue(stats["xml_fixed"])
            self.assertEqual(broken_data["warnings"], ["broken_xml"])
            self.assertEqual(broken_data["xml"], broken_fb2)
            self.assertEqual(stats["updates"]["warnings"], [])
            self.assertNotEqual(stats["updates"]["xml"], broken_fb2)

    def test_queue_controller_bg_tasks_use_snapshots_and_apply_updates_on_ui_thread(self):
        import os
        import tempfile
        from unittest.mock import patch

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtCore import Qt
        from PyQt6.QtWidgets import QApplication, QTableWidget, QTableWidgetItem

        from core.fb2.metadata import parse_metadata

        _app = QApplication.instance() or QApplication([])

        valid_fb2 = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">'
            "<description><title-info>"
            "<author><first-name>Лев</first-name><last-name>Толстой</last-name></author>"
            "<book-title>Старое название</book-title>"
            "</title-info></description>"
            "<body><section><p>Текст.</p></section></body>"
            "</FictionBook>"
        ).encode()

        class _FakeQueueHost(QueueController):
            def __init__(self, item_id, book_data):
                self.files_data = {item_id: book_data}
                self.table = QTableWidget(1, 9)
                it0 = QTableWidgetItem(book_data["display_name"])
                it0.setData(Qt.ItemDataRole.UserRole, item_id)
                self.table.setItem(0, 0, it0)
                self.captured_tasks = []

            def _run_queue_bg_task(self, fn, on_done):
                self.captured_tasks.append((fn, on_done))
                return True

            def apply_table_filter(self):
                pass

            def on_table_selection_changed(self):
                pass

        with tempfile.TemporaryDirectory() as td:
            fb2_path = os.path.join(td, "q.fb2")
            with open(fb2_path, "wb") as fh:
                fh.write(valid_fb2)
            orig_meta = parse_metadata(valid_fb2)
            live_data = {
                "path": fb2_path,
                "archive_entry": None,
                "display_name": "q.fb2",
                "meta": {**orig_meta, "title": "Снимок названия"},
                "orig_meta": dict(orig_meta),
                "cover_bytes": b"\xff\xd8\xff\xe0COV",
                "cover_mime": "image/jpeg",
                "cover_modified": True,
                "xml": valid_fb2,
                "warnings": ["missing_cover"],
            }
            host = _FakeQueueHost("1", live_data)

            with patch("ui.controllers.queue_controller.show_themed_message"):
                host.save_rows_to_source([0])
                self.assertEqual(len(host.captured_tasks), 1)
                work_fn, done_fn = host.captured_tasks[0]

                # Пока воркер ещё не завершился, живой словарь не мутирован
                res = work_fn()
                self.assertTrue(host.files_data["1"]["cover_modified"])
                self.assertEqual(host.files_data["1"]["orig_meta"]["title"], "Старое название")

                # Применение результата строго в UI-слоте _done
                done_fn(res, None)
                self.assertFalse(host.files_data["1"]["cover_modified"])
                self.assertEqual(host.files_data["1"]["orig_meta"]["title"], "Снимок названия")
                self.assertEqual(host.files_data["1"]["warnings"], [])

                # Если элемент удалён из очереди до завершения воркера, _done не падает
                host.files_data.pop("1")
                done_fn(res, None)


    def test_refresh_reader_books_skips_when_delete_or_download_op_running(self):
        from unittest.mock import patch

        from core.reader_monitor import ReaderConnectionInfo
        from ui.controllers.reader_controller import ReaderController

        class _RunningWorker:
            def isRunning(self):
                return True

        class _DummyReaderHost(ReaderController):
            def __init__(self):
                self.app_settings = {"device_sync_target": "documents/books"}
                self._connected_readers = [
                    ReaderConnectionInfo(kind="mtp", name="Kindle Scribe", device_id="wpd:kindle-1")
                ]
                self._reader_books = []
                self._reader_loaded_signature = None
                self._reader_scan_worker = None
                self._reader_op_worker = _RunningWorker()

        host = _DummyReaderHost()
        with patch("ui.controllers.reader_controller.BackgroundTaskWorker") as worker_cls:
            host.refresh_reader_books(force=True)
            worker_cls.assert_not_called()
        self.assertIsNone(host._reader_scan_worker)

    def test_queue_controller_on_import_finished_shows_skipped_summary(self):
        import os
        from unittest.mock import patch

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication, QTableWidget

        _app = QApplication.instance() or QApplication([])

        class _FakeImportHost(QueueController):
            def __init__(self):
                self.files_data = {}
                self._next_item_id = 0
                self._import_worker = None
                self._import_dlg_timer = None
                self._import_progress_dlg = None
                self._import_had_rows = False
                self._queued_import_paths = []
                self.table = QTableWidget(0, 9)

            def _refresh_duplicates_state(self):
                pass

            def apply_table_filter(self):
                pass

            def update_header_status(self):
                pass

            def _refresh_filename_builder_preview(self):
                pass

        host = _FakeImportHost()
        skipped = [
            {"name": "locked.epub", "reason": "drm", "detail": "DRM"},
            {"name": "corrupt.zip", "reason": "parse_error", "detail": "BadZipFile"},
        ]

        with patch("ui.controllers.queue_controller.show_themed_message") as mock_msg:
            host._on_import_finished([], False, skipped)
            mock_msg.assert_called_once()
            _parent, _title, text, kind = mock_msg.call_args[0]
            self.assertEqual(kind, "warning")
            self.assertIn("locked.epub", text)
            self.assertIn("corrupt.zip", text)

        # При отмене импорта сводка пропущенных файлов не показывается
        with patch("ui.controllers.queue_controller.show_themed_message") as mock_msg_cancel:
            host._on_import_finished([], True, skipped)
            mock_msg_cancel.assert_not_called()

    def test_organize_fb2_plan_supports_progress_and_cancel(self):
        import os
        import tempfile
        import threading

        from core.fb2.organizer import execute_organize_fb2_plan

        with tempfile.TemporaryDirectory() as td:
            src1 = os.path.join(td, "a.fb2")
            src2 = os.path.join(td, "b.fb2")
            dst1 = os.path.join(td, "out", "a.fb2")
            dst2 = os.path.join(td, "out", "b.fb2")
            for p in (src1, src2):
                with open(p, "wb") as fh:
                    fh.write(b"<FictionBook/>")
            plan = [
                {"src_path": src1, "dst_path": dst1, "dest_root": td, "display_name": "a.fb2"},
                {"src_path": src2, "dst_path": dst2, "dest_root": td, "display_name": "b.fb2"},
            ]
            cancel_ev = threading.Event()
            seen_prog = []

            def _on_prog(cur, total, name):
                seen_prog.append((cur, total, name))
                if cur == 1:
                    cancel_ev.set()

            count, errors, path_map = execute_organize_fb2_plan(
                plan, copy_mode=True, progress_callback=_on_prog, cancel_event=cancel_ev
            )
            self.assertEqual(count, 1)
            self.assertEqual(errors, [])
            self.assertEqual(seen_prog, [(1, 2, "a.fb2")])
            self.assertIn(src1, path_map)
            self.assertNotIn(src2, path_map)
            self.assertTrue(os.path.isfile(dst1))
            self.assertFalse(os.path.exists(dst2))

    def test_inspect_book_row_async_discards_stale_results(self):
        import os
        import threading
        from unittest.mock import patch

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication

        app = QApplication.instance() or QApplication([])

        class _FakeInspectHost(QueueController):
            def __init__(self):
                self.files_data = {
                    "1": {"path": "/tmp/b1.fb2", "display_name": "b1.fb2", "meta": {"title": "Book 1"}},
                    "2": {"path": "/tmp/b2.fb2", "display_name": "b2.fb2", "meta": {"title": "Book 2"}},
                }
                self.opened = []

            def _open_book_inspector_dialog(self, item_id, data, report, src_fmt, *_args, **_kwargs):
                self.opened.append((item_id, report.get("tag")))

        host = _FakeInspectHost()
        book1_started = threading.Event()
        allow_book1_finish = threading.Event()

        def _fake_inspect(_xml, meta=None, cover_bytes=None):
            title = (meta or {}).get("title")
            if title == "Book 1":
                book1_started.set()
                allow_book1_finish.wait(timeout=3.0)
                return {"tag": "report_1"}
            return {"tag": "report_2"}

        with (
            patch("ui.controllers.queue_controller.get_book_xml", return_value=b"<FictionBook/>"),
            patch("ui.controllers.queue_controller.inspect_fb2", side_effect=_fake_inspect),
        ):
            w1 = host.inspect_book_row(0, "1")
            self.assertTrue(book1_started.wait(timeout=3.0))
            w2 = host.inspect_book_row(1, "2")
            self.assertTrue(w2.wait(3000))
            app.processEvents()
            allow_book1_finish.set()
            self.assertTrue(w1.wait(3000))
            app.processEvents()

        # Должен открыться только актуальный отчёт Book 2; устаревший Book 1 отброшен
        self.assertEqual(host.opened, [("2", "report_2")])

    def test_preview_controller_async_cache_miss_discards_stale_results(self):
        import os
        import threading
        from unittest.mock import patch

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication

        app = QApplication.instance() or QApplication([])

        class _FakeAsyncPreviewHost(PreviewController):
            def __init__(self):
                self.refreshes = 0

            def refresh_preview(self):
                self.refreshes += 1

        host = _FakeAsyncPreviewHost()
        book1 = {"source_key": "k1", "path": "/nonexistent/b1.fb2", "meta": {"title": "First"}}
        book2 = {"source_key": "k2", "path": "/nonexistent/b2.fb2", "meta": {"title": "Second"}}

        b1_started = threading.Event()
        allow_b1_finish = threading.Event()

        def _fake_extract(_xml, meta=None, cover_bytes=None, cover_mime=None):
            title = (meta or {}).get("title")
            if title == "First":
                b1_started.set()
                allow_b1_finish.wait(timeout=3.0)
            return {"title": title}

        with (
            patch("ui.controllers.preview_controller.get_book_xml", return_value=b"<FictionBook/>"),
            patch("ui.controllers.preview_controller.extract_book_preview_data", side_effect=_fake_extract),
        ):
            self.assertIsNone(host._get_cached_book_preview(book1, allow_async=True))
            self.assertTrue(b1_started.wait(timeout=3.0))
            self.assertIsNone(host._get_cached_book_preview(book2, allow_async=True))

            # Ждём завершения воркера book2, затем отпускаем book1
            workers_snapshot = list(host._book_preview_workers)
            self.assertEqual(len(workers_snapshot), 2)
            # Завершаем book2 и убеждаемся, что кэш заполнен book2
            allow_b1_finish.set()
            for w in workers_snapshot:
                self.assertTrue(w.wait(3000))
            app.processEvents()

        self.assertEqual(host._book_preview_cache[1], {"title": "Second"})
        self.assertEqual(host.refreshes, 1)

    def test_custom_device_profile_and_screen_param_update_header_status(self):
        class _CustomProfileHost(SettingsController):
            def __init__(self):
                self.app_settings = {"device_profile": "kindle"}
                self.header_updates = 0
                self.saved = 0
                self.scheduled = []

            def save_app_settings(self):
                self.saved += 1

            def update_header_status(self):
                self.header_updates += 1

            def _schedule_settings_save(self, update_fbc_config=False):
                self.scheduled.append(update_fbc_config)

        host = _CustomProfileHost()
        host.on_device_profile_changed("custom")
        self.assertEqual(host.app_settings["device_profile"], "custom")
        self.assertEqual(host.header_updates, 1)

        host.app_settings["device_profile"] = "kindle"
        host.on_screen_param_changed("screen_width", "1200")
        self.assertEqual(host.app_settings["device_profile"], "custom")
        self.assertEqual(host.app_settings["screen_width"], "1200")
        self.assertEqual(host.header_updates, 2)

    def test_main_window_min_size_preview_timer_shutdown_and_segmented_tab_cleanup(self):
        import gc
        import os
        from unittest.mock import patch

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtCore import QCoreApplication, QEvent
        from PyQt6.QtWidgets import QApplication, QDialog

        import fbc_gui
        from ui.dialogs.common import SegmentedTabBar
        from ui.dialogs.inspector import BookInspectorDialog

        app = QApplication.instance() or QApplication([])
        with (
            patch.object(fbc_gui.MainWindow, "load_app_settings", lambda self: None),
            patch.object(fbc_gui.MainWindow, "_ensure_fbc_on_startup", lambda self, *a, **kw: None),
            patch.object(fbc_gui.MainWindow, "_schedule_startup_update_check", lambda self, *a, **kw: None),
        ):
            win = fbc_gui.MainWindow()
            try:
                # 1. Разумный минимальный размер главного окна
                self.assertGreaterEqual(win.minimumWidth(), 900)
                self.assertGreaterEqual(win.minimumHeight(), 600)

                # 2. _preview_refresh_timer останавливается при закрытии и refresh_preview() защищён _closing
                win._schedule_refresh_preview(500)
                self.assertTrue(win._preview_refresh_timer.isActive())

                # 3. Модальный диалог с SegmentedTabBar освобождается после exec() через deleteLater()
                before_bars = set(SegmentedTabBar._live_instances)
                sample_report = {
                    "xml_valid_strict": True,
                    "xml_recovered": False,
                    "encoding": "utf-8",
                    "file_size_bytes": 100,
                    "chapter_count": 0,
                    "paragraph_count": 1,
                    "footnotes_count": 0,
                    "images": [],
                    "toc": [],
                    "warnings": [],
                }
                with patch.object(BookInspectorDialog, "exec", return_value=QDialog.DialogCode.Accepted):
                    win._open_book_inspector_dialog(
                        "1",
                        {"path": "/tmp/a.fb2", "display_name": "a.fb2", "meta": {"title": "T"}},
                        sample_report,
                        "FB2",
                    )
                QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                app.processEvents()
                gc.collect()
                QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                self.assertEqual(set(SegmentedTabBar._live_instances) - before_bars, set())

                win._force_quit = True
                win.close()
                app.processEvents()
                self.assertTrue(win._closing)
                self.assertFalse(win._preview_refresh_timer.isActive())
                with patch.object(win, "_build_full_preview_html") as mock_build:
                    win.refresh_preview()
                    mock_build.assert_not_called()
            finally:
                win.deleteLater()
                QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                app.processEvents()

    def test_library_books_to_reader_handles_three_arg_finished_import_and_skipped(self):
        import os
        from unittest.mock import patch

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication, QWidget

        from core.workers import FileImportWorker
        from ui.controllers.library_controller import LibraryController

        app = QApplication.instance() or QApplication([])

        class _FakeLibraryReaderHost(QWidget, LibraryController):
            def __init__(self):
                super().__init__()
                self._closing = False
                self._import_worker = None
                self._import_progress_dlg = None
                self._import_dlg_timer = None
                self.sent_batches = []

            def _has_blocking_workers(self):
                return False

            def _cancel_import_worker(self):
                pass

            def _show_import_progress_dialog(self):
                pass

            def send_to_reader_clicked(self, target_items=None):
                self.sent_batches.append(list(target_items or []))

        host = _FakeLibraryReaderHost()
        resolved = [{"path": "/tmp/archive.zip", "archive_entry": "book.fb2", "display_name": "book.fb2"}]
        imported = [{"path": "/tmp/archive.zip", "archive_entry": "book.fb2", "meta": {"title": "Дюна"}}]
        skipped = [
            {"name": "locked.epub", "reason": "drm", "detail": "DRM"},
            {"name": "broken.fb2", "reason": "parse_error", "detail": "EOF"},
        ]

        try:
            # 1. Нормальное завершение с 3-аргументным сигналом finished_import(imported, False, skipped)
            with patch.object(FileImportWorker, "start", lambda self: None), \
                 patch("ui.controllers.library_controller.show_themed_message") as mock_msg:
                host._start_library_books_to_reader(resolved, [])
                worker = host._import_worker
                self.assertIsInstance(worker, FileImportWorker)
                self.assertIsNotNone(host._import_progress_dlg)

                worker.finished_import.emit(imported, False, skipped)
                app.processEvents()

                self.assertIsNone(host._import_worker)
                self.assertIsNone(host._import_progress_dlg)
                self.assertEqual(host.sent_batches, [imported])
                mock_msg.assert_called_once()
                _parent, _title, text, kind = mock_msg.call_args[0]
                self.assertEqual(kind, "warning")
                self.assertIn("locked.epub", text)
                self.assertIn("broken.fb2", text)
                worker.deleteLater()
                app.processEvents()

            # 2. При отмене (cancelled=True) предупреждение не показывается и отправка не запускается
            host.sent_batches.clear()
            with patch.object(FileImportWorker, "start", lambda self: None), \
                 patch("ui.controllers.library_controller.show_themed_message") as mock_msg_cancel:
                host._start_library_books_to_reader(resolved, [])
                worker2 = host._import_worker
                worker2.finished_import.emit(imported, True, skipped)
                app.processEvents()

                self.assertIsNone(host._import_worker)
                self.assertIsNone(host._import_progress_dlg)
                self.assertEqual(host.sent_batches, [])
                mock_msg_cancel.assert_not_called()
                worker2.deleteLater()
                app.processEvents()
        finally:
            host.close()
            host.deleteLater()
            app.processEvents()


    def test_settings_controller_skip_existing_and_send_to_reader_respect_transliteration(self):
        import os
        import tempfile
        import time

        with tempfile.TemporaryDirectory() as td:
            src_fb2 = os.path.join(td, "war.fb2")
            with open(src_fb2, "wb") as fh:
                fh.write(b"<FictionBook/>")
            out_dir = os.path.join(td, "out")
            os.makedirs(out_dir, exist_ok=True)
            translit_kfx = os.path.join(out_dir, "Tolstoy - Voyna i mir.kfx")
            with open(translit_kfx, "wb") as fh:
                fh.write(b"KFX")
            now = time.time()
            os.utime(src_fb2, (now - 60, now - 60))
            os.utime(translit_kfx, (now, now))

            meta = {"last": "Толстой", "first": "Лев", "mid": "", "series": "", "num": "", "title": "Война и мир"}
            book = {
                "path": src_fb2,
                "archive_entry": None,
                "meta": dict(meta),
                "orig_meta": dict(meta),
                "cover_modified": False,
            }

            class _FakeTranslitSendHost(SettingsController):
                def __init__(self):
                    self.app_settings = {
                        "device_sync_mode": "mtp",
                        "output_format": "kfx",
                        "device_profile": "kindle",
                        "save_mode": "custom",
                        "custom_output_dir": out_dir,
                        "file_name_transliterate": "true",
                    }
                    self.files_data = {"1": book}
                    self.converted_calls = []
                    self.sync_calls = []

                def _run_conversion(self, items, debug=False, show_summary_on_success=True, device_sync_params=None):
                    self.converted_calls.append((list(items), device_sync_params))

                def run_device_sync(self, dry_run=False, source_dir_override="", explicit_files=None, device_id=None):
                    self.sync_calls.append((dry_run, source_dir_override, list(explicit_files or [])))

            host = _FakeTranslitSendHost()
            self.assertEqual(host._collect_unconverted_queue_items("kfx"), [])
            self.assertEqual(host._collect_existing_queue_output_files("kfx"), [translit_kfx])

            # send_to_reader_clicked с target_items отправляет уже готовый транслитерированный файл без переконвертации
            host.send_to_reader_clicked(target_items=[book])
            self.assertEqual(host.converted_calls, [])
            self.assertEqual(len(host.sync_calls), 1)
            self.assertEqual(host.sync_calls[0][2], [translit_kfx])

            # При file_name_transliterate = "false" книга считается не сконвертированной
            host.app_settings["file_name_transliterate"] = "false"
            self.assertEqual(len(host._collect_unconverted_queue_items("kfx")), 1)
            self.assertEqual(host._collect_existing_queue_output_files("kfx"), [])


    def test_reader_modal_reentrancy_language_block_format_fallback_and_disk_usage(self):
        import os
        import tempfile
        from unittest.mock import patch

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication

        import fbc_gui
        from core.fb2_processor import DEFAULT_OUTPUT_FORMAT
        from core.mtp.models import MtpBookItem, MtpEntry
        from core.reader_monitor import ReaderConnectionInfo
        from ui.controllers.reader_controller import ReaderController

        app = QApplication.instance() or QApplication([])

        with tempfile.TemporaryDirectory() as td:
            book_fp = os.path.join(td, "sample.epub")
            with open(book_fp, "wb") as fh:
                fh.write(b"EPUB")

            reader = ReaderConnectionInfo(kind="folder", name="Kobo", device_id=td, path=td)
            book = MtpBookItem(
                entry=MtpEntry(
                    object_id=book_fp,
                    parent_id=td,
                    storage_id=td,
                    name="sample.epub",
                    path="sample.epub",
                    is_dir=False,
                    size=4,
                    extension=".epub",
                ),
                match_key="sample",
            )

            class _RunningStub:
                def isRunning(self):
                    return True

            class _FakeReaderHost(ReaderController):
                def __init__(self):
                    self.app_settings = {}
                    self._closing = False
                    self._connected_readers = [reader]
                    self._reader_books = [book]
                    self._reader_book_match_keys = {"sample"}
                    self._reader_scan_worker = None
                    self._reader_op_worker = None
                    self._reader_op_cancel = None

                def _get_selected_reader_books(self):
                    return [book]

                def _set_reader_busy(self, _busy):
                    pass

                def on_reader_selection_changed(self):
                    pass

            # 1. Фолбэк DEFAULT_OUTPUT_FORMAT в is_library_book_on_reader
            host = _FakeReaderHost()
            with patch("ui.controllers.reader_controller.simulate_fbc_target", return_value="sample.epub") as mock_sim:
                self.assertTrue(host.is_library_book_on_reader({"title": "Sample", "author": "Author"}))
                self.assertEqual(mock_sim.call_args[0][1], DEFAULT_OUTPUT_FORMAT)

            # 2. Реентрантность после модального диалога удаления: если ридер отключился во время confirm, воркер не стартует
            def _confirm_and_disconnect(*_a, **_kw):
                host._connected_readers = []
                return True

            with (
                patch("ui.controllers.reader_controller.show_themed_confirm", side_effect=_confirm_and_disconnect),
                patch("ui.controllers.reader_controller.BackgroundTaskWorker") as worker_cls,
            ):
                host.delete_selected_reader_books()
                worker_cls.assert_not_called()

            # 3. Реентрантность после QFileDialog при скачивании: если во время диалога запустился другой воркер
            host._connected_readers = [reader]

            def _save_and_spawn(*_a, **_kw):
                host._reader_scan_worker = _RunningStub()
                return (os.path.join(td, "out.epub"), "")

            with (
                patch("ui.controllers.reader_controller.QFileDialog.getSaveFileName", side_effect=_save_and_spawn),
                patch("ui.controllers.reader_controller.BackgroundTaskWorker") as worker_cls,
            ):
                host.download_selected_reader_books()
                worker_cls.assert_not_called()
            host._reader_scan_worker = None

            # 4. Удаление книги из смонтированной папки использует shutil.disk_usage вместо inspect_mounted_folder_reader
            captured_work = []

            class _ImmediateWorker:
                def __init__(self, fn, parent=None):
                    self._fn = fn
                    self.finished_task = type("_Sig", (), {"connect": lambda self, cb: None})()
                    self.finished = type("_Sig", (), {"connect": lambda self, cb: None})()

                def start(self):
                    captured_work.append(self._fn())

                def deleteLater(self):
                    pass

            with (
                patch("ui.controllers.reader_controller.show_themed_confirm", return_value=True),
                patch("ui.controllers.reader_controller.BackgroundTaskWorker", _ImmediateWorker),
                patch(
                    "ui.controllers.reader_controller.inspect_mounted_folder_catalog",
                    side_effect=AssertionError("inspect_mounted_folder_catalog must not be called after folder delete"),
                ),
            ):
                host.delete_selected_reader_books()

            self.assertEqual(len(captured_work), 1)
            deleted_ids, dev_info = captured_work[0]
            self.assertIn(book_fp, deleted_ids)
            self.assertIsNotNone(dev_info)
            self.assertGreater(dev_info.total_capacity, 0)

            # 5. MainWindow._has_blocking_workers включает _reader_scan_worker и _reader_op_worker и блокирует apply_language
            with (
                patch.object(fbc_gui.MainWindow, "load_app_settings", lambda self: None),
                patch.object(fbc_gui.MainWindow, "_ensure_fbc_on_startup", lambda self, *a, **kw: None),
                patch.object(fbc_gui.MainWindow, "_schedule_startup_update_check", lambda self, *a, **kw: None),
            ):
                win = fbc_gui.MainWindow()
                try:
                    win._reader_scan_worker = _RunningStub()
                    self.assertTrue(win._has_blocking_workers())
                    with patch("fbc_gui.show_themed_message") as mock_warn:
                        win.apply_language("en", save=False)
                        mock_warn.assert_called_once()
                    win._reader_scan_worker = None

                    win._reader_op_worker = _RunningStub()
                    self.assertTrue(win._has_blocking_workers())
                    win._reader_op_worker = None
                    self.assertFalse(win._has_blocking_workers())
                finally:
                    from PyQt6.QtCore import QEvent

                    win._force_quit = True
                    win.close()
                    win.deleteLater()
                    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                    app.processEvents()


    def test_converter_table_header_context_menu_and_persisted_columns(self):
        import os
        import tempfile
        from unittest.mock import patch

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtCore import QPoint
        from PyQt6.QtWidgets import QApplication, QMenu, QWidget

        from core.config import get_default_app_settings, load_app_settings, save_app_settings
        from ui.pages.converter_page import CONVERTER_COLUMN_KEYS, build_converter_page

        _app = QApplication.instance() or QApplication([])

        class _Host(QueueController, QWidget):
            def __init__(self, settings_path):
                super().__init__()
                self.settings_path = settings_path
                self.app_settings = get_default_app_settings()
                self._table_status_filter = "all"
                self.saved_calls = 0

            def save_app_settings(self):
                self.saved_calls += 1
                save_app_settings(self.settings_path, self.app_settings)

            def __getattr__(self, _name):
                return lambda *a, **kw: None

        with tempfile.TemporaryDirectory() as td:
            sp = os.path.join(td, "settings.json")
            host = _Host(sp)
            host.app_settings["converter_hidden_columns"] = ["mid", "series"]
            build_converter_page(host, host)

            # 1. При построении таблицы скрытые колонки из settings применяются сразу
            self.assertTrue(host.table.isColumnHidden(CONVERTER_COLUMN_KEYS.index("mid")))
            self.assertTrue(host.table.isColumnHidden(CONVERTER_COLUMN_KEYS.index("series")))
            self.assertFalse(host.table.isColumnHidden(CONVERTER_COLUMN_KEYS.index("file")))

            # 2. Нельзя скрыть все колонки сразу — защита сбрасывает к видимым
            res = host.set_converter_hidden_columns(list(CONVERTER_COLUMN_KEYS))
            self.assertEqual(res, [])
            self.assertFalse(host.table.isColumnHidden(0))

            # 3. Контекстное меню шапки: скрываем 'last', затем проверяем «Показать все колонки»
            captured_menus = []

            def _pick_last(menu_self, _global_pos):
                captured_menus.append([a.text() for a in menu_self.actions()])
                # Выбираем вторую колонку ('last')
                return menu_self.actions()[1]

            with patch.object(QMenu, "exec", _pick_last):
                host.on_table_header_context_menu(QPoint(5, 5))

            self.assertIn("last", host.app_settings["converter_hidden_columns"])
            self.assertTrue(host.table.isColumnHidden(CONVERTER_COLUMN_KEYS.index("last")))
            self.assertGreater(host.saved_calls, 0)

            # Перезагрузка settings.json сохраняет выбор
            reloaded = get_default_app_settings()
            load_app_settings(sp, reloaded)
            self.assertEqual(reloaded["converter_hidden_columns"], ["last"])

            # Выбор «Показать все колонки» (последний пункт меню после разделителя)
            with patch.object(QMenu, "exec", lambda menu_self, _gp: menu_self.actions()[-1]):
                host.on_table_header_context_menu(QPoint(5, 5))

            self.assertEqual(host.app_settings["converter_hidden_columns"], [])
            for idx in range(len(CONVERTER_COLUMN_KEYS)):
                self.assertFalse(host.table.isColumnHidden(idx))

            host.close()
            host.deleteLater()


if __name__ == "__main__":
    unittest.main()
