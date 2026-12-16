import os
import tempfile
import unittest
from unittest import mock

from ui.theme import (
    ExternalThemeRegistry,
    parse_palette_from_qss,
    parse_theme_tokens_from_qss,
)


class TestThemeRegistry(unittest.TestCase):
    def test_load_qss_logs_warning_on_read_error(self):
        with tempfile.TemporaryDirectory() as td:
            qss_path = os.path.join(td, "modern_dark.qss")
            with open(qss_path, "w", encoding="utf-8") as f:
                f.write("/* test */")

            reg = ExternalThemeRegistry(themes_dir=td, bundled_dir=td)
            with mock.patch("builtins.open", side_effect=OSError("permission denied")):
                with self.assertLogs("fbc_gui.theme", level="WARNING") as cm:
                    out = reg.load_qss("Modern", "dark")

            self.assertEqual(out, "")
            self.assertTrue(any("modern_dark.qss" in line for line in cm.output))

    def test_parse_palette_and_tokens_from_qss(self):
        qss = """
        /*
         * @palette-window: #112233
         * @palette-highlight: #445566
         * @halo-primary: rgba(10, 20, 30, 128)
         * @row-sel-border: #AABBCC
         */
        QWidget { color: white; }
        """
        pal = parse_palette_from_qss(qss, mode="dark")
        self.assertEqual(pal["window"], "#112233")
        self.assertEqual(pal["highlight"], "#445566")

        tokens = parse_theme_tokens_from_qss(qss, mode="dark")
        self.assertEqual(tokens["halo_primary"], "rgba(10, 20, 30, 128)")
        self.assertEqual(tokens["row_sel_border"], "#AABBCC")

    def test_book_edit_dialog_updates_target_preview_on_metadata_changes(self):
        from PyQt6.QtWidgets import QApplication

        from core.fb2_processor import DEFAULT_FILENAME_TOKENS
        from ui.dialogs import BookEditDialog

        app = QApplication.instance() or QApplication([])
        self.assertIsNotNone(app)
        data = {
            "path": "/tmp/sample.fb2",
            "display_name": "sample.fb2",
            "meta": {
                "last": "Толстой",
                "first": "Лев",
                "mid": "Николаевич",
                "series": "Классика",
                "num": "1",
                "title": "Война и мир",
            },
        }
        dlg = BookEditDialog(
            None,
            data,
            output_format="epub3",
            filename_mode="custom",
            filename_tokens=DEFAULT_FILENAME_TOKENS,
        )
        try:
            self.assertIn("Толстой", dlg.lbl_target_val.text())
            dlg.ed_last.setText("Чехов")
            self.assertIn("Чехов", dlg.lbl_target_val.text())
            dlg.ed_series.setText("Собрание Сочинений")
            dlg.ed_num.setText("3")
            dlg.ed_title.setText("Чайка")
            self.assertEqual(dlg.lbl_target_val.text(), "Чехов - (СС-03) - Чайка.epub")
        finally:
            dlg.deleteLater()

    def test_book_inspector_dialog_renders_tabs_and_debug_action(self):
        from PyQt6.QtWidgets import QApplication

        from ui.dialogs import BookInspectorDialog

        app = QApplication.instance() or QApplication([])
        self.assertIsNotNone(app)
        report = {
            "encoding": "utf-8",
            "file_size_bytes": 4096,
            "xml_valid_strict": False,
            "xml_recovered": True,
            "warnings": [{"code": "broken_xml", "severity": "warning", "count": 1}],
            "toc": [{"title": "Глава 1", "children": [{"title": "Сцена 1.1", "children": []}]}],
            "chapter_count": 2,
            "paragraph_count": 12,
            "footnotes_count": 3,
            "images": [
                {"id": "cover.jpg", "content_type": "image/jpeg", "size_bytes": 2048, "width": 600, "height": 900, "valid": True, "oversized": False, "is_cover": True},
            ],
            "total_images_bytes": 2048,
        }
        dlg = BookInspectorDialog(None, "sample.fb2", report)
        try:
            self.assertEqual(dlg.tabs.count(), 5)
            self.assertEqual(dlg.toc_tree.topLevelItemCount(), 1)
            self.assertEqual(dlg.media_table.rowCount(), 1)
            self.assertFalse(dlg.debug_requested)
            dlg._on_debug_clicked()
            self.assertTrue(dlg.debug_requested)
        finally:
            dlg.deleteLater()

    def test_template_builder_separator_chips_are_non_selectable_draggable_labels(self):
        from PyQt6.QtCore import Qt
        from PyQt6.QtWidgets import QApplication, QLabel, QLineEdit

        from ui.theme import FilenameTemplateBuilder, _SeparatorChip

        app = QApplication.instance() or QApplication([])
        self.assertIsNotNone(app)
        for mode in ("filename", "title"):
            builder = FilenameTemplateBuilder(mode=mode)
            try:
                builder._append_text("(")
                builder._append_text(")")
                sep_chips = builder.drop_area.findChildren(_SeparatorChip)
                self.assertGreaterEqual(len(sep_chips), 2)
                for chip in sep_chips:
                    self.assertEqual(chip.findChildren(QLineEdit), [])
                    labels = chip.findChildren(QLabel)
                    self.assertEqual(len(labels), 1)
                    self.assertEqual(labels[0].textInteractionFlags(), Qt.TextInteractionFlag.NoTextInteraction)
                    self.assertTrue(labels[0].testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents))
                builder.drop_area._set_drop_indicator(1)
                self.assertIsNotNone(builder.drop_area._drop_indicator_rect())
                builder.drop_area._set_drop_indicator(None)
                self.assertIsNone(builder.drop_area._drop_indicator_rect())
            finally:
                builder.deleteLater()

        from ui.theme import _make_closed_hand_cursor_pixmap
        hand_pix = _make_closed_hand_cursor_pixmap()
        self.assertFalse(hand_pix.isNull())

    def test_golden_dark_separator_chip_label_has_light_contrast_rule(self):
        from ui.theme import build_theme_qss

        qss = build_theme_qss("Golden", "Golden", "dark")
        self.assertIn("QFrame#TokenSepChip QLabel#TokenTagLabel", qss)
        block = qss.split("QFrame#TokenSepChip QLabel#TokenTagLabel", 1)[1].split("}", 1)[0]
        self.assertIn("#f2f3f8", block.lower())

    def test_all_four_qss_themes_consistency_and_scoped_tab_bar(self):
        import re

        from ui.theme import build_theme_qss

        repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self.assertTrue(os.path.isfile(os.path.join(repo_root, "themes", "base.qss")))
        theme_specs = (
            ("Golden", "dark", "golden_dark.json"),
            ("Golden", "light", "golden_light.json"),
            ("Modern", "dark", "modern_dark.json"),
            ("Modern", "light", "modern_light.json"),
        )
        for family, mode, fname in theme_specs:
            with self.subTest(theme=fname):
                path = os.path.join(repo_root, "themes", fname)
                self.assertTrue(os.path.isfile(path), f"Missing theme token file: {fname}")
                qss = build_theme_qss(family, family, mode)
                self.assertNotIn("{{", qss, f"{fname} left unresolved template placeholder")
                for required in (
                    "QDialog",
                    "QPlainTextEdit",
                    "QTreeWidget",
                    "QTabBar#SegmentedTabBar",
                    "QTabBar#SegmentedTabBar::tab",
                    "QTabBar#SegmentedTabBar::tab:selected",
                    "combobox-popup: 0",
                    '*[mono="true"]',
                    "border-top:",
                    "QScrollBar:horizontal",
                    "QSplitter::handle",
                    "QPushButton#AlphaBtn",
                    "QFrame#SettingRow",
                    'QLabel[status="ok"]',
                    'QLabel[status="warn"]',
                    'QLabel[status="err"]',
                    "QPushButton#StarRatingBtn",
                    "QFrame#CoverChoiceCard",
                    'QPushButton[about_icon="true"]',
                    "QFrame#SelectionBar",
                    "QFrame#ToastCard",
                    "QPushButton#ToastActionBtn",
                    "QPushButton#ToastCloseBtn",
                    "QFrame#DropOverlay",
                    "QLabel#DropOverlayTitle",
                    "QLabel#DropOverlayDesc",
                ):
                    self.assertIn(required, qss, f"{fname} missing {required}")
                self.assertIsNone(
                    re.search(r"(?m)^\s*QTabBar::tab\b", qss),
                    f"{fname} contains global unscoped QTabBar::tab selector",
                )
                self.assertNotIn("font-weight: 300", qss, f"{fname} still uses Light font-weight: 300")
                self.assertNotIn("QLineEdit#TokenSepEdit", qss)
                self.assertNotIn("QLabel#AppSubtitle", qss)

    def test_all_four_qss_themes_match_target_color_table(self):
        from ui.theme import build_theme_qss

        expected = {
            ("Modern", "dark"): {
                "mode": "dark",
                "window": "#14161A",
                "alt_base": "#1A1D23",
                "base": "#20242C",
                "button": "#272C36",
                "text": "#E6E8EE",
                "text_secondary": "#9AA2B1",
                "accent": "#5E9BFF",
                "status_ok": "#4CC38A",
                "status_warn": "#E5B567",
                "status_err": "#E56B6F",
                "border": "rgba(255, 255, 255, 0.08)",
                "border_top": "rgba(255, 255, 255, 0.13)",
                "border_focus": "rgba(255, 255, 255, 0.16)",
            },
            ("Modern", "light"): {
                "mode": "light",
                "window": "#F4F3EF",
                "alt_base": "#ECEAE4",
                "base": "#FAF9F6",
                "button": "#F2F1EC",
                "text": "#1C1F26",
                "text_secondary": "#5B6270",
                "accent": "#2B6BE6",
                "status_ok": "#1F8A56",
                "status_warn": "#B27316",
                "status_err": "#C93B42",
                "border": "rgba(24, 28, 36, 0.10)",
                "border_top": "rgba(24, 28, 36, 0.10)",
                "border_focus": "rgba(24, 28, 36, 0.20)",
            },
            ("Golden", "dark"): {
                "mode": "dark",
                "window": "#181614",
                "alt_base": "#1F1C19",
                "base": "#26231F",
                "button": "#2F2B26",
                "text": "#EDE8DF",
                "text_secondary": "#A69E92",
                "accent": "#D9A441",
                "status_ok": "#56BD87",
                "status_warn": "#E0A84B",
                "status_err": "#E06C65",
                "border": "rgba(245, 232, 210, 0.09)",
                "border_top": "rgba(255, 240, 214, 0.14)",
                "border_focus": "rgba(245, 232, 210, 0.18)",
            },
            ("Golden", "light"): {
                "mode": "light",
                "window": "#F5F1E8",
                "alt_base": "#ECE6D9",
                "base": "#FBF9F4",
                "button": "#F2EDE2",
                "text": "#262019",
                "text_secondary": "#665B4D",
                "accent": "#A6721A",
                "status_ok": "#287D52",
                "status_warn": "#A86A14",
                "status_err": "#BA3B37",
                "border": "rgba(58, 46, 30, 0.11)",
                "border_top": "rgba(58, 46, 30, 0.11)",
                "border_focus": "rgba(58, 46, 30, 0.22)",
            },
        }
        for (family, mode), exp in expected.items():
            label = f"{family}_{mode}"
            with self.subTest(theme=label):
                qss = build_theme_qss(family, family, mode)
                pal = parse_palette_from_qss(qss, mode=exp["mode"])
                tokens = parse_theme_tokens_from_qss(qss, mode=exp["mode"])
                for key in ("window", "alt_base", "base", "button", "text"):
                    self.assertEqual(pal[key].upper(), exp[key].upper(), f"{label} palette.{key}")
                self.assertEqual(pal["highlight"].upper(), exp["accent"].upper(), f"{label} palette.highlight")
                for key in ("text_secondary", "accent", "status_ok", "status_warn", "status_err"):
                    self.assertEqual(tokens[key].upper(), exp[key].upper(), f"{label} token.{key}")
                for key in ("border", "border_top", "border_focus"):
                    self.assertIn(exp[key], qss, f"{label} missing {key}={exp[key]}")

    def test_format_combobox_popup_shows_all_items_without_scrolling(self):
        from PyQt6.QtCore import QEvent
        from PyQt6.QtWidgets import QApplication, QDialog, QVBoxLayout

        from ui.theme import FormatComboBox, build_theme_qss

        app = QApplication.instance() or QApplication([])
        dlg = QDialog()
        dlg.setStyleSheet(build_theme_qss("Modern", "Modern", "dark"))

        lay = QVBoxLayout(dlg)
        cb = FormatComboBox(dlg)
        for item in ("8192", "4096", "2048"):
            cb.addItem(item)
        lay.addWidget(cb)
        try:
            dlg.show()
            app.processEvents()
            cb.showPopup()
            app.processEvents()
            view = cb.view()
            self.assertEqual(view.verticalScrollBar().maximum(), 0)
            row_h = max(1, view.sizeHintForRow(0))
            self.assertGreaterEqual(view.viewport().height(), row_h * 3)
            cb.hidePopup()
            app.processEvents()
        finally:
            dlg.close()
            dlg.setStyleSheet("")
            dlg.deleteLater()
            app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            app.processEvents()

    def test_format_combobox_popup_expands_for_long_preset_names(self):
        from PyQt6.QtCore import QEvent, Qt
        from PyQt6.QtGui import QFontMetrics
        from PyQt6.QtWidgets import QApplication, QDialog, QVBoxLayout

        from ui.theme import FormatComboBox, build_theme_qss

        app = QApplication.instance() or QApplication([])
        dlg = QDialog()
        dlg.setStyleSheet(build_theme_qss("Modern", "Modern", "light"))

        lay = QVBoxLayout(dlg)
        cb = FormatComboBox(dlg)
        cb.setMinimumWidth(110)
        cb.setMaximumWidth(160)
        items = (
            "Нет",
            "Kindle Scribe (2022/2024)",
            "Kindle Scribe Colorsoft (2025)",
            "reMarkable Paper Pro (2024)",
        )
        for item in items:
            cb.addItem(item)
        lay.addWidget(cb)
        try:
            dlg.show()
            app.processEvents()
            cb.showPopup()
            app.processEvents()
            view = cb.view()
            fm = QFontMetrics(cb.font())
            longest_w = max(fm.horizontalAdvance(t) for t in items)
            self.assertGreater(view.width(), cb.width())
            self.assertGreaterEqual(view.width(), longest_w)
            self.assertEqual(view.textElideMode(), Qt.TextElideMode.ElideRight)
            cb.hidePopup()
            app.processEvents()
        finally:
            dlg.close()
            dlg.setStyleSheet("")
            dlg.deleteLater()
            app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            app.processEvents()


    def test_apply_base_app_font_uses_normal_weight_and_halo_early_exit(self):
        from PyQt6.QtGui import QFont
        from PyQt6.QtWidgets import QApplication, QMainWindow

        from ui.theme import apply_base_app_font, refresh_widget_halos

        app = QApplication.instance() or QApplication([])
        apply_base_app_font(app)
        self.assertEqual(app.font().weight(), QFont.Weight.Normal)
        self.assertEqual(app.font().pixelSize(), 13)

        win = QMainWindow()
        try:
            qss_no_halo = (
                "/*\n"
                " * @halo-primary: rgba(0, 0, 0, 0)\n"
                " * @halo-secondary: rgba(0, 0, 0, 0)\n"
                " * @halo-nav: rgba(0, 0, 0, 0)\n"
                " * @halo-pill: rgba(0, 0, 0, 0)\n"
                " */\n"
            )
            refresh_widget_halos(win, qss_no_halo, mode="dark")
            self.assertFalse(win._halos_active)
            with mock.patch.object(win, "findChildren", side_effect=AssertionError("findChildren should be skipped")):
                refresh_widget_halos(win, qss_no_halo, mode="dark")
        finally:
            from PyQt6.QtCore import QEvent

            win.close()
            win.deleteLater()
            app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            app.processEvents()


    def test_pill_selector_local_halo_avoids_window_traversal(self):
        from PyQt6.QtWidgets import QApplication, QGraphicsDropShadowEffect, QMainWindow

        from ui.widgets import PillSelector

        app = QApplication.instance() or QApplication([])
        win = QMainWindow()
        sel = PillSelector([("A", "a"), ("B", "b")], default="a", parent=win)
        win.setCentralWidget(sel)
        win._refresh_halos = mock.MagicMock(side_effect=AssertionError("_refresh_halos must not be called"))
        try:
            # 1. Тема без гало (alpha = 0): эффекты не создаются, обхода окна нет
            win._halos_active = False
            win._current_qss = "/*\n * @halo-pill: rgba(0, 0, 0, 0)\n */"
            win._current_eff_mode = "dark"
            with mock.patch.object(win, "findChildren", side_effect=AssertionError("findChildren must not be called")):
                sel.set("b")
            self.assertIsNone(sel._buttons["a"].graphicsEffect())
            self.assertIsNone(sel._buttons["b"].graphicsEffect())

            # 2. Тема с гало (alpha > 0): эффект ставится локально только на активную кнопку
            win._halos_active = True
            win._current_qss = "/*\n * @halo-pill: rgba(217, 164, 65, 110)\n */"
            with mock.patch.object(win, "findChildren", side_effect=AssertionError("findChildren must not be called")):
                sel.set("a")
            self.assertIsInstance(sel._buttons["a"].graphicsEffect(), QGraphicsDropShadowEffect)
            self.assertIsNone(sel._buttons["b"].graphicsEffect())

            with mock.patch.object(win, "findChildren", side_effect=AssertionError("findChildren must not be called")):
                sel.set("b")
            self.assertIsNone(sel._buttons["a"].graphicsEffect())
            self.assertIsInstance(sel._buttons["b"].graphicsEffect(), QGraphicsDropShadowEffect)
        finally:
            from PyQt6.QtCore import QEvent

            for btn in sel._buttons.values():
                btn.setGraphicsEffect(None)
            win.close()
            win.deleteLater()
            app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            app.processEvents()


    def test_light_themes_have_uniform_borders_and_centered_header_pills(self):
        from unittest.mock import patch

        from PyQt6.QtCore import QEvent
        from PyQt6.QtWidgets import QApplication, QFrame

        from fbc_gui import MainWindow
        from ui.theme import build_theme_qss

        for family in ("Modern", "Golden"):
            qss = build_theme_qss(family, family, "light")
            self.assertNotIn("border-top: 1px solid rgba(255,", qss, f"{family} light still uses white border-top")

        app = QApplication.instance() or QApplication([])
        with (
            patch.object(MainWindow, "init_tray_and_watch"),
            patch.object(MainWindow, "init_reader_monitor"),
            patch.object(MainWindow, "_ensure_fbc_on_startup"),
            patch.object(MainWindow, "_schedule_startup_update_check"),
            patch.object(MainWindow, "save_app_settings"),
            patch.object(MainWindow, "update_fbc_config_file"),
        ):
            win = MainWindow()
            try:
                win.app_settings["theme_mode"] = "light"
                win.apply_theme("Modern", save=False)
                win.switch_page(1)
                win.show()
                app.processEvents()

                # AboutIconButton не должен раздуваться от padding #NavPill
                self.assertLessEqual(win.btn_about_icon.width(), 32)

                # Симметричные отступы сверху и снизу в NavContainer, ThemeTogglePill и SegmentedSwitch
                nf = win.nav_buttons[0].parentWidget()
                active_nav = win.nav_buttons[1]
                self.assertEqual(active_nav.geometry().top(), nf.height() - active_nav.geometry().bottom() - 1)

                tt = win.theme_toggle
                self.assertEqual(tt.btn_light.geometry().top(), tt.height() - tt.btn_light.geometry().bottom() - 1)

                seg = win.preview_mode_selector.findChild(QFrame, "SegmentedSwitch")
                b0 = win.preview_mode_selector._buttons["book"]
                self.assertEqual(b0.geometry().top(), seg.height() - b0.geometry().bottom() - 1)
            finally:
                win._force_quit = True
                win.close()
                win.deleteLater()
                app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                app.processEvents()

    def test_base_qss_and_json_take_precedence_over_stale_builtin_qss(self):
        with tempfile.TemporaryDirectory() as td:
            with open(os.path.join(td, "base.qss"), "w", encoding="utf-8") as f:
                f.write("QPushButton { border: 1px solid {{border_control}}; }")
            with open(os.path.join(td, "modern_light.json"), "w", encoding="utf-8") as f:
                f.write('{"border_control": "rgba(24, 28, 36, 0.12)"}')
            with open(os.path.join(td, "modern_light.qss"), "w", encoding="utf-8") as f:
                f.write("QPushButton { border-top: 1px solid rgba(255, 255, 255, 0.72); }")
            with open(os.path.join(td, "custom_light.qss"), "w", encoding="utf-8") as f:
                f.write("QPushButton { color: #123456; }")

            reg = ExternalThemeRegistry(themes_dir=td, bundled_dir=td)
            modern_qss = reg.load_qss("Modern", "light")
            self.assertIn("rgba(24, 28, 36, 0.12)", modern_qss)
            self.assertNotIn("rgba(255, 255, 255, 0.72)", modern_qss)

            custom_qss = reg.load_qss("Custom", "light")
            self.assertIn("#123456", custom_qss)


    def test_library_tree_header_does_not_shift_on_theme_mode_toggle(self):
        from unittest.mock import patch

        from PyQt6.QtWidgets import QApplication

        import fbc_gui
        from ui.pages import PAGE_LIBRARY_INDEX

        app = QApplication.instance() or QApplication([])
        with patch.object(fbc_gui.MainWindow, "init_tray_and_watch"), patch.object(
            fbc_gui.MainWindow, "init_reader_monitor"
        ), patch.object(fbc_gui.MainWindow, "_ensure_fbc_on_startup"), patch.object(
            fbc_gui.MainWindow, "_schedule_startup_update_check"
        ), patch.object(fbc_gui.MainWindow, "save_app_settings"), patch.object(
            fbc_gui.MainWindow, "update_fbc_config_file"
        ), patch("ui.theme.detect_system_dark_mode", return_value=False):
            win = fbc_gui.MainWindow()
            try:
                win.app_settings["library_enabled"] = "true"
                win.app_settings["theme_mode"] = "auto"
                win.apply_theme("Modern", save=False)
                win.show()
                app.processEvents()
                win.switch_page(PAGE_LIBRARY_INDEX)
                app.processEvents()

                initial_hdr = win.lib_book_tree.header().geometry()
                initial_cm = win.lib_book_tree.contentsMargins()
                self.assertEqual(initial_cm.top(), 1)
                self.assertEqual(initial_hdr.top(), 1)

                for mode in ("light", "dark", "light", "auto"):
                    win.on_header_day_night_toggled(mode)
                    app.processEvents()
                    self.assertEqual(win.lib_book_tree.contentsMargins().top(), 1)
                    self.assertEqual(win.lib_book_tree.contentsMargins().left(), 1)
                    self.assertEqual(win.lib_book_tree.header().geometry().top(), initial_hdr.top())
                    self.assertEqual(win.lib_book_tree.header().geometry().left(), initial_hdr.left())
                    for tbl in (win.table, win.reader_table, win.watch_table):
                        cm = tbl.contentsMargins()
                        self.assertEqual((cm.left(), cm.top(), cm.right()), (1, 1, 1))
            finally:
                from PyQt6.QtCore import QEvent

                win._force_quit = True
                win.close()
                win.deleteLater()
                app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                app.processEvents()

    def test_css_percentage_size_combos_fit_200_percent_without_clipping(self):
        from unittest.mock import patch

        from PyQt6.QtCore import QEvent
        from PyQt6.QtGui import QFontMetrics
        from PyQt6.QtWidgets import QApplication, QStyle, QStyleOptionComboBox

        import fbc_gui

        app = QApplication.instance() or QApplication([])
        with patch.object(fbc_gui.MainWindow, "init_tray_and_watch"), patch.object(
            fbc_gui.MainWindow, "init_reader_monitor"
        ), patch.object(fbc_gui.MainWindow, "_ensure_fbc_on_startup"), patch.object(
            fbc_gui.MainWindow, "_schedule_startup_update_check"
        ), patch.object(fbc_gui.MainWindow, "save_app_settings"), patch.object(
            fbc_gui.MainWindow, "update_fbc_config_file"
        ):
            win = fbc_gui.MainWindow()
            try:
                win.app_settings["theme_mode"] = "light"
                win.apply_theme("Modern", save=False)
                win.show()
                app.processEvents()

                size_combos = [
                    win.h1_sz_cb,
                    win.auth_sz_cb,
                    win.header_vars["h2"]["size"],
                    win.header_vars["h3"]["size"],
                    win.header_vars["h4"]["size"],
                    win.header_vars["h5"]["size"],
                    win.anno_size_cb,
                    win.epi_size_cb,
                    win.poem_size_cb,
                    win.note_size_cb,
                    win.img_cap_sz_cb,
                ]
                for cb in size_combos:
                    self.assertEqual(cb.objectName(), "CssSizeCombo")
                    opt = QStyleOptionComboBox()
                    cb.initStyleOption(opt)
                    edit_rect = cb.style().subControlRect(
                        QStyle.ComplexControl.CC_ComboBox,
                        opt,
                        QStyle.SubControl.SC_ComboBoxEditField,
                        cb,
                    )
                    fm = QFontMetrics(cb.font())
                    self.assertGreaterEqual(
                        edit_rect.width(),
                        fm.horizontalAdvance("200%") + 4,
                        f"Percentage combo too narrow: edit_rect={edit_rect.width()} vs 200%={fm.horizontalAdvance('200%')}",
                    )
            finally:
                win._force_quit = True
                win.close()
                win.deleteLater()
                app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                app.processEvents()


if __name__ == "__main__":
    unittest.main()
