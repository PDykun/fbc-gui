"""Offscreen smoke-тесты диалогов и helper-компонентов UI."""

import os
import tempfile
import unittest

from PyQt6.QtWidgets import QApplication

from ui.dialogs import (
    BatchEditDialog,
    BookInspectorDialog,
    OrganizeBooksDialog,
    WatchFolderRuleDialog,
)


class TestUiDialogsSmoke(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication([])

    def tearDown(self):
        from PyQt6.QtCore import QEvent

        self._app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self._app.processEvents()

    def test_batch_edit_dialog_collects_updates(self):
        dlg = BatchEditDialog(None, 3, {"last": "Толстой", "first": "Лев", "mid": "", "series": "Классика", "lang": "ru"})
        try:
            self.assertEqual(dlg.get_updates(), {})
            self.assertIsNone(dlg.get_genre_operation())
        finally:
            dlg.close()
            dlg.deleteLater()
            self._app.processEvents()

    def test_book_inspector_dialog_instantiates_with_report(self):
        report = {
            "xml_valid_strict": True,
            "xml_recovered": False,
            "encoding": "utf-8",
            "warnings": [],
            "chapter_count": 2,
            "paragraph_count": 10,
            "footnotes_count": 1,
            "toc": [{"title": "Глава 1", "children": []}],
            "images": [],
        }
        dlg = BookInspectorDialog(None, "sample.fb2", report)
        try:
            self.assertFalse(dlg.debug_requested)
            self.assertFalse(dlg.repair_requested)
        finally:
            dlg.close()
            dlg.deleteLater()
            self._app.processEvents()

    def test_organize_books_dialog_builds_plan(self):
        with tempfile.TemporaryDirectory() as td:
            src = os.path.join(td, "raw.fb2")
            with open(src, "wb") as fh:
                fh.write(b"<FictionBook/>")
            items = [{
                "item_id": "1",
                "path": src,
                "display_name": "raw.fb2",
                "meta": {"last": "Толстой", "first": "Лев", "series": "Классика", "num": "1", "title": "Война"},
            }]
            dlg = OrganizeBooksDialog(None, items, default_dest_dir=td)
            try:
                plan = dlg.get_plan()
                self.assertEqual(len(plan), 1)
                self.assertTrue(dlg.is_copy_mode())
            finally:
                dlg.close()
                dlg.deleteLater()
            self._app.processEvents()

    def test_watch_folder_rule_dialog_roundtrip(self):
        dlg = WatchFolderRuleDialog(None)
        try:
            rule = dlg.get_rule()
            self.assertIsInstance(rule, dict)
            self.assertIn("delivery_mode", rule)
        finally:
            dlg.close()
            dlg.deleteLater()
            self._app.processEvents()

    def test_opds_http_warning_and_plaintext_secret_tracking(self):
        from unittest.mock import patch

        from core.config import get_default_app_settings, get_last_plaintext_secret_fields, save_app_settings
        from core.metadata_lookup import OpdsProvider

        prov = OpdsProvider(opds_url="http://opds.local:8080/opds", username="u", password="p")
        with patch("core.metadata_lookup.logger.warning") as warn_mock:
            hdrs = prov._headers_for("http://opds.local:8080/opds/search")
        self.assertIn("Authorization", hdrs)
        warn_mock.assert_called_once()

        with tempfile.TemporaryDirectory() as td:
            sp = os.path.join(td, "settings.json")
            st = get_default_app_settings()
            st["smtp_password"] = "plain_fallback_test"
            with patch("core.config._save_secret_secure", return_value=False):
                save_app_settings(sp, st)
            self.assertIn("smtp_password", get_last_plaintext_secret_fields())
            with open(sp, encoding="utf-8") as fh:
                self.assertNotIn("plain_fallback_test", fh.read())
            if os.name != "nt":
                self.assertEqual(os.stat(sp).st_mode & 0o777, 0o600)

    def test_progress_dialogs_fit_multiline_filenames(self):
        from ui.dialogs import ConversionProgressDialog, ImportProgressDialog

        long_name = "Converting (1 of 1): Демина - (ХДК) - Хельмова дюжина красавиц (Omnibus) — очень длинное название тома.epub"
        dlg = ConversionProgressDialog(None, total_files=1)
        try:
            dlg.show()
            dlg.update_conversion(0, long_name)
            self.assertGreaterEqual(dlg.lbl_convert.minimumHeight(), 36)
            self.assertGreaterEqual(dlg.height(), dlg.sizeHint().height())
        finally:
            dlg.finish_and_close()
            dlg.deleteLater()
            self._app.processEvents()

        imp = ImportProgressDialog(None)
        try:
            imp.show()
            imp.update_progress(1, 5, long_name)
            self.assertGreaterEqual(imp.lbl_status.minimumHeight(), 36)
            self.assertGreaterEqual(imp.height(), imp.sizeHint().height())
        finally:
            imp.finish_and_close()
            imp.deleteLater()
            self._app.processEvents()

    def test_windows_webview2_falls_back_to_qtextedit_when_js_cannot_be_disabled(self):
        import sys
        import types
        from unittest.mock import patch

        from PyQt6.QtWidgets import QWidget

        from ui.native_webview import (
            FallbackTextPreviewWidget,
            WindowsWebView2Widget,
            create_preview_widget,
        )

        rendered_in_wv = []

        class _NoJsApiWebView(QWidget):
            def setHtml(self, text):
                rendered_in_wv.append(text)

        fake_mod = types.SimpleNamespace(QtWebView=_NoJsApiWebView)
        with patch.dict(sys.modules, {"qtwebview2": fake_mod}):
            with self.assertLogs("fbc_gui.native_webview", level="WARNING") as cm:
                wv = WindowsWebView2Widget(None)
            try:
                self.assertTrue(any("JavaScript" in line for line in cm.output))
                self.assertTrue(wv.using_fallback)
                self.assertIsNone(wv._wv)
                self.assertIsInstance(wv._fallback_view, FallbackTextPreviewWidget)

                wv.set_preview_html("<p>Safe fallback content</p>")
                self.assertEqual(rendered_in_wv, [])
                self.assertIn("Safe fallback content", wv._fallback_view.toPlainText())
            finally:
                wv.close()
                wv.deleteLater()
                self._app.processEvents()

            with patch("ui.native_webview.sys.platform", "win32"), self.assertLogs(
                "fbc_gui.native_webview", level="WARNING"
            ):
                widget, kind = create_preview_widget(None)
            try:
                self.assertEqual(kind, "fallback")
                self.assertIsInstance(widget, FallbackTextPreviewWidget)
            finally:
                widget.close()
                widget.deleteLater()
                self._app.processEvents()

    def test_cover_studio_preview_offloaded_discards_stale_gen_and_stops_cleanly(self):
        from core.cover_studio import CoverSpec
        from ui.dialogs.cover_studio import CoverStudioDialog

        dlg = CoverStudioDialog(
            None,
            book_data={"meta": {"title": "Дюна", "last": "Герберт", "first": "Фрэнк"}},
            books_count=1,
        )
        try:
            # Дожидаемся завершения начальных фоновых потоков превью и миниатюр
            for w in list(dlg._preview_workers):
                self.assertTrue(w.wait(5000))
            if dlg._thumb_worker is not None:
                self.assertTrue(dlg._thumb_worker.wait(5000))
            self._app.processEvents()

            self.assertTrue(bool(dlg._rendered_bytes))
            self.assertIsNotNone(dlg.preview_label.pixmap())
            self.assertFalse(dlg.preview_label.pixmap().isNull())

            # Устаревший результат с меньшим gen должен быть отброшен
            prev_bytes = dlg._rendered_bytes
            stale_gen = dlg._render_gen - 1
            dlg._on_preview_rendered(stale_gen, b"STALE_BYTES", b"STALE_BYTES", CoverSpec())
            self.assertEqual(dlg._rendered_bytes, prev_bytes)

            # Переключение режима E Ink запускает новый асинхронный рендер с увеличенным gen
            old_gen = dlg._render_gen
            dlg._on_eink_sim_changed("eink_bw")
            dlg._update_preview_now()
            self.assertGreater(dlg._render_gen, old_gen)
            for w in list(dlg._preview_workers):
                self.assertTrue(w.wait(5000))
            self._app.processEvents()
            self.assertTrue(bool(dlg._rendered_bytes))
        finally:
            dlg.close()
            self.assertTrue(dlg._closing)
            self.assertEqual(len(dlg._preview_workers), 0)
            self.assertIsNone(dlg._thumb_worker)
            dlg.deleteLater()
            self._app.processEvents()

    def test_rounded_row_delegate_paints_format_badges(self):
        from PyQt6.QtCore import QRect
        from PyQt6.QtGui import QPainter, QPixmap
        from PyQt6.QtWidgets import QStyle, QStyleOptionViewItem, QTableWidget, QTableWidgetItem

        from ui.widgets import BOOK_FORMAT_BADGE_ROLE, FORMAT_BADGE_STYLES, RoundedRowDelegate

        table = QTableWidget(len(FORMAT_BADGE_STYLES), 3)
        delegate = RoundedRowDelegate(table)
        table.setItemDelegate(delegate)
        try:
            for row, fmt in enumerate(FORMAT_BADGE_STYLES):
                item0 = QTableWidgetItem(f"book_{row}.{fmt.lower()}")
                item0.setData(BOOK_FORMAT_BADGE_ROLE, fmt)
                table.setItem(row, 0, item0)
                table.setItem(row, 1, QTableWidgetItem("Автор"))
                table.setItem(row, 2, QTableWidgetItem("Название"))
            table.resize(640, 420)
            table.show()
            self._app.processEvents()

            pix = QPixmap(640, 40)
            pix.fill()
            painter = QPainter(pix)
            try:
                for row in (0, 2):
                    opt = QStyleOptionViewItem()
                    opt.rect = QRect(0, 0, 220, 36)
                    if row == 2:
                        opt.state |= QStyle.StateFlag.State_Selected
                    idx = table.model().index(row, 0)
                    self.assertIn(idx.data(BOOK_FORMAT_BADGE_ROLE), FORMAT_BADGE_STYLES)
                    delegate.paint(painter, opt, idx)
            finally:
                painter.end()
            self.assertFalse(pix.isNull())
        finally:
            table.close()
            table.deleteLater()
            self._app.processEvents()

    def test_color_picker_and_reader_palette_dialog_switching(self):
        from core.image_optimizer import get_display_color_palette
        from ui.widgets import ColorPickerWidget, ReaderPaletteDialog

        picker = ColorPickerWidget(values=["#000000", "#112233"], default_color="#000000")
        try:
            picker.set_display_profile("eink_bw", grayscale=True)
            bw_items = [picker.combo.itemText(i) for i in range(picker.combo.count())]
            self.assertTrue(len(bw_items) >= 2)

            picker.set_display_profile("eink_kaleido3", grayscale=False)
            k3_items = [picker.combo.itemText(i) for i in range(picker.combo.count())]
            self.assertTrue(len(k3_items) >= 2)

            picker.set_display_profile("none", grayscale=False)
            self.assertEqual(picker._display_profile, "none")

            for prof_id, is_gray in (("eink_bw", True), ("eink_kaleido3", False)):
                pal = get_display_color_palette(prof_id, grayscale=is_gray)
                dlg = ReaderPaletteDialog("#334455", pal, None, grayscale=is_gray)
                try:
                    self.assertTrue(dlg.selected_hex().startswith("#"))
                    self.assertTrue(bool(dlg.lbl_contrast.text()))
                    if dlg._swatches:
                        target_sw = dlg._swatches[-1]
                        dlg._select_hex(target_sw)
                        self.assertEqual(dlg.selected_hex(), target_sw)
                    if dlg._slider is not None:
                        dlg._slider.setValue(0)
                        self.assertEqual(dlg.selected_hex(), dlg._swatches[0])
                finally:
                    dlg.close()
                    dlg.deleteLater()
                    self._app.processEvents()
        finally:
            picker.close()
            picker.deleteLater()
            self._app.processEvents()

    def test_converter_page_overlay_status_filter_esc_and_banner_policy(self):
        from unittest.mock import patch

        from PyQt6.QtCore import QEvent, Qt
        from PyQt6.QtGui import QKeyEvent
        from PyQt6.QtWidgets import QSizePolicy

        import fbc_gui

        with patch.object(fbc_gui.MainWindow, "init_tray_and_watch"), patch.object(
            fbc_gui.MainWindow, "init_reader_monitor"
        ), patch.object(fbc_gui.MainWindow, "_ensure_fbc_on_startup"), patch.object(
            fbc_gui.MainWindow, "_schedule_startup_update_check"
        ):
            win = fbc_gui.MainWindow()
        try:
            self.assertTrue(
                win.table_empty_overlay.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            )
            self.assertEqual(
                win.lbl_banner_profile_info.sizePolicy().horizontalPolicy(),
                QSizePolicy.Policy.Ignored,
            )

            # Переключаем фильтр статуса и вводим поиск, затем сбрасываем по Esc
            non_all_idx = next(
                (i for i in range(win.status_filter_combo.count()) if win.status_filter_combo.itemData(i) != "all"),
                -1,
            )
            self.assertGreaterEqual(non_all_idx, 0)
            win.status_filter_combo.setCurrentIndex(non_all_idx)
            self.assertNotEqual(win._table_status_filter, "all")

            win.search_edit.setText("дюна")
            esc_ev = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)
            handled = win.eventFilter(win.search_edit, esc_ev)
            self.assertTrue(handled)
            self.assertEqual(win.search_edit.text(), "")
            self.assertEqual(win._table_status_filter, "all")
            self.assertEqual(win.status_filter_combo.currentData(), "all")
        finally:
            win._force_quit = True
            win.close()
            win.deleteLater()
            self._app.processEvents()

    def test_font_preview_info_and_qfont_styles(self):
        from ui.widgets import build_preview_qfont, load_font_preview_info

        fonts_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "fonts")
        regular_info = load_font_preview_info(os.path.join(fonts_dir, "PT-Astra-Serif_Regular.ttf"))
        bold_it_info = load_font_preview_info(os.path.join(fonts_dir, "PT-Astra-Serif_Bold-Italic.ttf"))
        pomorsky_info = load_font_preview_info(os.path.join(fonts_dir, "PomorskyUnicode.otf"))

        self.assertIsNotNone(regular_info)
        self.assertIsNotNone(bold_it_info)
        self.assertIsNotNone(pomorsky_info)

        # Разные файлы одного семейства должны отличаться начертанием
        self.assertEqual(regular_info["family"], bold_it_info["family"])
        self.assertNotEqual(regular_info["style_name"], bold_it_info["style_name"])
        self.assertFalse(regular_info["italic"])
        self.assertTrue(bold_it_info["italic"])
        self.assertLess(regular_info["weight"], bold_it_info["weight"])

        q_regular = build_preview_qfont(regular_info, 13)
        q_bold_it = build_preview_qfont(bold_it_info, 13)
        self.assertIsNotNone(q_regular)
        self.assertIsNotNone(q_bold_it)
        self.assertTrue(q_bold_it.italic())
        self.assertFalse(q_regular.italic())

        # Кириллический образец для обычных и старославянских шрифтов
        self.assertEqual(regular_info["sample"], "Аа")
        self.assertTrue(bool(pomorsky_info["sample"]))

        # Несуществующий и пустой пути безопасно возвращают None
        self.assertIsNone(load_font_preview_info(""))
        self.assertIsNone(load_font_preview_info(os.path.join(fonts_dir, "no_such_font.ttf")))
        self.assertIsNone(build_preview_qfont(None))

    def test_font_preview_delegate_paints_and_caches(self):
        from PyQt6.QtCore import QRect
        from PyQt6.QtGui import QPainter, QPixmap
        from PyQt6.QtWidgets import QComboBox, QStyle, QStyleOptionViewItem

        from ui.widgets import FontPreviewDelegate, load_font_preview_info

        fonts_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "fonts")
        astra_info = load_font_preview_info(os.path.join(fonts_dir, "PT-Astra-Serif_Regular.ttf"))
        calls = []

        def _resolver(key, _text):
            calls.append(key)
            if key == "cyrillic_only.ttf":
                return {**astra_info, "supports_latin": False, "sample": "Аа"}
            if key == "PT-Astra-Serif_Regular.ttf":
                return astra_info
            return None

        cb = QComboBox()
        delegate = FontPreviewDelegate(_resolver, parent=cb)
        cb.setItemDelegate(delegate)
        cb.addItem("Нет (Стандартный)", "__none__")
        cb.addItem("PT-Astra-Serif_Regular.ttf", "PT-Astra-Serif_Regular.ttf")
        cb.addItem("cyrillic_only.ttf", "cyrillic_only.ttf")
        try:
            model = cb.model()
            none_idx = model.index(0, 0)
            astra_idx = model.index(1, 0)
            cyr_idx = model.index(2, 0)

            self.assertEqual(delegate._resolve_entry(none_idx, 13), (None, None))
            self.assertEqual(calls, [])

            qfont1, _ = delegate._resolve_entry(astra_idx, 13)
            qfont2, _ = delegate._resolve_entry(astra_idx, 13)
            self.assertIsNotNone(qfont1)
            self.assertIs(qfont1, qfont2)
            self.assertEqual(calls.count("PT-Astra-Serif_Regular.ttf"), 1)

            delegate.clear_cache()
            delegate._resolve_entry(astra_idx, 13)
            self.assertEqual(calls.count("PT-Astra-Serif_Regular.ttf"), 2)

            opt = QStyleOptionViewItem()
            opt.rect = QRect(0, 0, 280, 28)
            self.assertGreaterEqual(delegate.sizeHint(opt, astra_idx).height(), 28)

            pix = QPixmap(300, 90)
            pix.fill()
            painter = QPainter(pix)
            try:
                for row_i, idx in enumerate((none_idx, astra_idx, cyr_idx)):
                    row_opt = QStyleOptionViewItem()
                    row_opt.rect = QRect(0, row_i * 28, 280, 28)
                    if row_i == 1:
                        row_opt.state |= QStyle.StateFlag.State_Selected
                    delegate.paint(painter, row_opt, idx)
            finally:
                painter.end()
            self.assertFalse(pix.isNull())
        finally:
            cb.close()
            cb.deleteLater()
            self._app.processEvents()

    def test_font_preview_delegates_wired_in_css_and_cover_studio(self):
        from unittest.mock import patch

        import fbc_gui
        from ui.dialogs.cover_studio import CoverStudioDialog
        from ui.widgets import FontPreviewDelegate

        with patch.object(fbc_gui.MainWindow, "init_tray_and_watch"), patch.object(
            fbc_gui.MainWindow, "init_reader_monitor"
        ), patch.object(fbc_gui.MainWindow, "_ensure_fbc_on_startup"), patch.object(
            fbc_gui.MainWindow, "_schedule_startup_update_check"
        ):
            win = fbc_gui.MainWindow()
        try:
            for attr in ("font_para_cb", "font_drop_cb", "font_title_cb", "font_author_cb"):
                cb = getattr(win, attr)
                delegate = cb.itemDelegate()
                self.assertIsInstance(delegate, FontPreviewDelegate)
                self.assertGreaterEqual(cb.view().minimumWidth(), 290)

            info = win.resolve_font_preview_info("PT-Astra-Serif_Regular.ttf")
            self.assertIsNotNone(info)
            self.assertTrue(bool(info.get("family")))
            self.assertIsNone(win.resolve_font_preview_info("__none__"))

            # Сброс кэша делегатов при обновлении списка шрифтов
            win.font_para_cb.itemDelegate()._font_cache[("dummy.ttf", 13)] = (None, None)
            win._refresh_font_combos()
            self.assertEqual(win.font_para_cb.itemDelegate()._font_cache, {})
        finally:
            win._force_quit = True
            win.close()
            win.deleteLater()
            self._app.processEvents()

        dlg = CoverStudioDialog(
            None,
            book_data={"meta": {"title": "Дюна", "last": "Герберт", "first": "Фрэнк"}},
            books_count=1,
        )
        try:
            for w in list(dlg._preview_workers):
                self.assertTrue(w.wait(5000))
            if dlg._thumb_worker is not None:
                self.assertTrue(dlg._thumb_worker.wait(5000))
            self._app.processEvents()

            self.assertIsInstance(dlg.combo_font.itemDelegate(), FontPreviewDelegate)
            self.assertGreaterEqual(dlg.combo_font.view().minimumWidth(), 280)
            cover_info = dlg._resolve_cover_font_preview_info(dlg.combo_font.currentText())
            self.assertIsNotNone(cover_info)
            self.assertTrue(bool(cover_info.get("family")))
        finally:
            dlg.close()
            dlg.deleteLater()
            self._app.processEvents()

    def test_settings_page_categories_search_and_contextual_visibility(self):
        from unittest.mock import patch

        import fbc_gui
        from ui.pages.settings import SETTINGS_CATEGORIES

        with patch.object(fbc_gui.MainWindow, "init_tray_and_watch"), patch.object(
            fbc_gui.MainWindow, "init_reader_monitor"
        ), patch.object(fbc_gui.MainWindow, "_ensure_fbc_on_startup"), patch.object(
            fbc_gui.MainWindow, "_schedule_startup_update_check"
        ), patch.object(fbc_gui.MainWindow, "save_app_settings"), patch.object(
            fbc_gui.MainWindow, "update_fbc_config_file"
        ):
            win = fbc_gui.MainWindow()
            try:
                # 1. Все 7 категорий представлены в боковом меню
                expected_cats = [k for k, _ in SETTINGS_CATEGORIES]
                self.assertEqual(list(win.settings_cat_buttons.keys()), expected_cats)
                self.assertEqual(win._settings_active_category, "general")

                # В категории «Основные» видны только её карточки
                for c in win._settings_cards:
                    self.assertEqual(not c["card"].isHidden(), c["category"] == "general")

                # Меню дополнительных действий пресетов «⋯»
                menu_actions = set(win.preset_more_menu.actions())
                for act in (
                    win.btn_preset_delete,
                    win.btn_preset_restore,
                    win.btn_preset_export,
                    win.btn_preset_import,
                ):
                    self.assertIn(act, menu_actions)

                # Контекстное скрытие пути сохранения при save_mode == source/custom
                custom_dir_row = win.lbl_custom_dir.parentWidget().parentWidget()
                win.on_save_mode_changed("source")
                self.assertTrue(custom_dir_row.isHidden())
                win.on_save_mode_changed("custom")
                self.assertFalse(custom_dir_row.isHidden())

                # 2. Категория «Профиль и формат» и видимость опций по формату
                win.select_settings_category("format")
                azw3_row = win.azw3_comp_selector.parentWidget()
                apnx_row = win.azw3_apnx_selector.parentWidget()
                kfx_row = win.kfx_comp_selector.parentWidget()
                md_row = win.md_images_selector.parentWidget()

                win.on_format_changed("epub3")
                self.assertTrue(azw3_row.isHidden())
                self.assertTrue(apnx_row.isHidden())
                self.assertTrue(kfx_row.isHidden())
                self.assertTrue(md_row.isHidden())

                win.on_format_changed("azw3")
                self.assertFalse(azw3_row.isHidden())
                self.assertFalse(apnx_row.isHidden())
                self.assertTrue(kfx_row.isHidden())
                self.assertTrue(md_row.isHidden())

                win.on_format_changed("kfx")
                self.assertTrue(azw3_row.isHidden())
                self.assertFalse(kfx_row.isHidden())
                self.assertTrue(md_row.isHidden())

                win.on_format_changed("md")
                self.assertTrue(kfx_row.isHidden())
                self.assertFalse(md_row.isHidden())

                # 3. Категория «Текст и структура»: аннотация и карта страниц
                win.select_settings_category("text")
                anno_toc_row = win.annotation_in_toc_selector.parentWidget()
                win.on_fbc_bool_setting_changed("annotation_enable", "false")
                self.assertTrue(anno_toc_row.isHidden())
                win.on_fbc_bool_setting_changed("annotation_enable", "true")
                self.assertFalse(anno_toc_row.isHidden())

                win.on_fbc_bool_setting_changed("page_map_enable", "false")
                self.assertTrue(win.page_map_size_edit.isHidden())
                self.assertTrue(win.page_map_adobe_selector.isHidden())
                win.on_fbc_bool_setting_changed("page_map_enable", "true")
                self.assertFalse(win.page_map_size_edit.isHidden())
                self.assertFalse(win.page_map_adobe_selector.isHidden())

                # 4. Категория «Изображения»: качество JPEG
                win.select_settings_category("images")
                win.on_optimize_images_changed("false")
                self.assertTrue(win.jpeg_qual_cb.isHidden())
                win.on_optimize_images_changed("true")
                self.assertFalse(win.jpeg_qual_cb.isHidden())

                # 5. Категория «Автоконвертация и поиск»: трей и провайдеры
                win.select_settings_category("automation")
                tray_min_row = win.tray_minimize_selector.parentWidget()
                with patch.object(win, "_sync_tray_icon_state"):
                    win.on_tray_enabled_changed("false")
                    self.assertTrue(tray_min_row.isHidden())
                    win.on_tray_enabled_changed("true")
                    self.assertFalse(tray_min_row.isHidden())

                gb_row = win.google_books_key_edit.parentWidget()
                opds_url_row = win.opds_url_edit.parentWidget()
                win.on_metadata_provider_toggled("googlebooks", False)
                self.assertTrue(gb_row.isHidden())
                win.on_metadata_provider_toggled("googlebooks", True)
                self.assertFalse(gb_row.isHidden())

                win.on_metadata_provider_toggled("opds", False)
                self.assertTrue(opds_url_row.isHidden())
                win.on_metadata_provider_toggled("opds", True)
                self.assertFalse(opds_url_row.isHidden())

                # 6. Категория «Библиотека»: скрытие опций при выключенной библиотеке
                win.select_settings_category("library")
                lib_shelves_row = win.btn_manage_shelves.parentWidget()
                win.on_library_enabled_changed("false")
                self.assertTrue(lib_shelves_row.isHidden())
                win.on_library_enabled_changed("true")
                self.assertFalse(lib_shelves_row.isHidden())

                # 7. Живой поиск по всем категориям + пустое состояние + сброс
                win.settings_search_edit.setText("STARTTLS")
                visible_cats = {c["category"] for c in win._settings_cards if not c["card"].isHidden()}
                self.assertEqual(visible_cats, {"delivery"})
                self.assertTrue(win.lbl_settings_search_empty.isHidden())

                win.settings_search_edit.setText("zzz_nonexistent_setting_xyz")
                self.assertFalse(any(not c["card"].isHidden() for c in win._settings_cards))
                self.assertFalse(win.lbl_settings_search_empty.isHidden())

                win.settings_search_edit.clear()
                self.assertTrue(win.lbl_settings_search_empty.isHidden())
                visible_after_clear = {c["category"] for c in win._settings_cards if not c["card"].isHidden()}
                self.assertEqual(visible_after_clear, {"library"})
            finally:
                win._force_quit = True
                win.close()
                win.deleteLater()
                self._app.processEvents()

    def test_library_lang_combo_does_not_truncate_when_books_selected(self):
        from PyQt6.QtGui import QFontMetrics
        from PyQt6.QtWidgets import QComboBox, QSizePolicy, QStyle, QStyleOptionComboBox, QWidget

        from core.i18n import LOCALE, init_locale, tr
        from ui.pages.library_page import build_library_page
        from ui.theme import build_theme_qss

        root_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        locales_dir = os.path.join(root_dir, "locales")
        prev_lang = LOCALE.lang_code
        prev_qss = self._app.styleSheet()

        init_locale(locales_dir, locales_dir)
        qss = build_theme_qss("Modern", "Modern", "light")

        class _DummyWin:
            app_settings = {}

            def __getattr__(self, _name):
                return lambda *a, **kw: None

        try:
            self._app.setStyleSheet(qss)
            for lang in ("ru", "en"):
                LOCALE.set_language(lang)
                win = _DummyWin()
                page = QWidget()
                try:
                    build_library_page(win, page)
                    win.lbl_lib_results_info.setText(tr("library.results_count", total=29))
                    win.btn_lib_add_to_converter.set_badge_count(29)
                    win.btn_lib_send_to_reader.set_badge_count(29)
                    page.resize(960, 680)
                    page.show()
                    self._app.processEvents()

                    cb = win.lib_lang_combo
                    self.assertEqual(cb.sizeAdjustPolicy(), QComboBox.SizeAdjustPolicy.AdjustToContents)
                    self.assertEqual(cb.sizePolicy().horizontalPolicy(), QSizePolicy.Policy.Minimum)
                    self.assertGreaterEqual(cb.width(), cb.sizeHint().width())

                    for ctrl in (
                        win.btn_lib_add_to_converter,
                        win.btn_lib_send_to_reader,
                        win.btn_lib_lan_opds,
                        win.chk_lib_hide_deleted,
                        win.lib_status_filter_combo,
                    ):
                        self.assertGreaterEqual(
                            ctrl.width(),
                            ctrl.sizeHint().width(),
                            f"{lang}: control truncated at narrow width ({ctrl.width()} < {ctrl.sizeHint().width()})",
                        )

                    opt = QStyleOptionComboBox()
                    cb.initStyleOption(opt)
                    edit_rect = cb.style().subControlRect(
                        QStyle.ComplexControl.CC_ComboBox,
                        opt,
                        QStyle.SubControl.SC_ComboBoxEditField,
                        cb,
                    )
                    text_w = QFontMetrics(cb.font()).horizontalAdvance(cb.currentText())
                    self.assertGreaterEqual(edit_rect.width(), text_w)
                finally:
                    page.close()
                    page.deleteLater()
                    self._app.processEvents()
        finally:
            self._app.setStyleSheet(prev_qss)
            LOCALE.set_language(prev_lang)

    def test_stage1_shortcuts_about_icon_and_layout_state_persistence(self):
        from unittest.mock import patch

        from PyQt6.QtCore import QEvent, Qt
        from PyQt6.QtGui import QKeyEvent

        import fbc_gui
        from ui.pages import (
            PAGE_ABOUT_INDEX,
            PAGE_CONVERTER_INDEX,
            PAGE_LIBRARY_INDEX,
            PAGE_READER_INDEX,
            PAGE_SETTINGS_INDEX,
        )
        from ui.widgets import AboutIconButton

        with patch.object(fbc_gui.MainWindow, "init_tray_and_watch"), patch.object(
            fbc_gui.MainWindow, "init_reader_monitor"
        ), patch.object(fbc_gui.MainWindow, "_ensure_fbc_on_startup"), patch.object(
            fbc_gui.MainWindow, "_schedule_startup_update_check"
        ), patch.object(fbc_gui.MainWindow, "save_app_settings"), patch.object(
            fbc_gui.MainWindow, "update_fbc_config_file"
        ):
            win = fbc_gui.MainWindow()
            try:
                # 1. Кнопка «О программе» вынесена из NavContainer в компактный AboutIconButton
                self.assertIsInstance(win.btn_about_icon, AboutIconButton)
                self.assertIs(win.nav_buttons[PAGE_ABOUT_INDEX], win.btn_about_icon)
                self.assertNotEqual(win.btn_about_icon.parentWidget().objectName(), "NavContainer")
                self.assertTrue(bool(win.btn_about_icon.accessibleName()))

                # 2. Контекстный Ctrl+F маршрутизируется в поиск активной страницы + Esc очищает поле
                win.show()
                self._app.processEvents()

                win.switch_page(PAGE_SETTINGS_INDEX)
                win.focus_active_search()
                self.assertTrue(win.settings_search_edit.hasFocus())
                win.settings_search_edit.setText("SMTP")
                esc_ev = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)
                self.assertTrue(win.eventFilter(win.settings_search_edit, esc_ev))
                self.assertEqual(win.settings_search_edit.text(), "")

                win.switch_page(PAGE_READER_INDEX)
                win.focus_active_search()
                self.assertTrue(win.reader_search_edit.hasFocus())
                win.reader_search_edit.setText("book")
                self.assertTrue(win.eventFilter(win.reader_search_edit, esc_ev))
                self.assertEqual(win.reader_search_edit.text(), "")

                win.switch_page(PAGE_LIBRARY_INDEX)
                win.lib_left_stack.setCurrentIndex(0)
                win.focus_active_search()
                self.assertTrue(win.lib_left_filter_edit.hasFocus())
                win.lib_left_filter_edit.setText("Толстой")
                self.assertTrue(win.eventFilter(win.lib_left_filter_edit, esc_ev))
                self.assertEqual(win.lib_left_filter_edit.text(), "")

                win.lib_left_stack.setCurrentIndex(1)
                win.focus_active_search()
                self.assertTrue(win.lib_adv_title_edit.hasFocus())

                # На странице «О программе» Ctrl+F переключает на Конвертер и фокусирует поиск очереди
                win.switch_page(PAGE_ABOUT_INDEX)
                win.focus_active_search()
                self.assertEqual(win.pages.currentIndex(), PAGE_CONVERTER_INDEX)
                self.assertTrue(win.search_edit.hasFocus())

                # Шорткат настроек (Cmd+, / Ctrl+,) зарегистрирован
                self.assertIsNotNone(getattr(win, "_sc_preferences", None))
                self.assertFalse(win._sc_preferences.key().isEmpty())

                # 3. Сохранение и восстановление геометрии окна, сплиттеров и колонок (с учётом скрытых)
                win.resize(1180, 740)
                win.table.setColumnWidth(1, 175)
                win.set_converter_hidden_columns(["mid"], save=False)
                win.lib_main_splitter.setSizes([280, 760])
                win.lib_right_splitter.setSizes([320, 220])
                win._save_ui_layout_state()

                self.assertTrue(bool(win.app_settings["window_geometry"]))
                self.assertTrue(bool(win.app_settings["converter_header_state"]))
                self.assertTrue(bool(win.app_settings["library_main_splitter_state"]))
                self.assertTrue(bool(win.app_settings["library_right_splitter_state"]))

                win.table.setColumnWidth(1, 90)
                win._restore_widgets_layout_state()
                self.assertEqual(win.table.columnWidth(1), 175)
                self.assertTrue(win.table.isColumnHidden(3))

                # Защита от окна вне видимых экранов
                win.move(-50000, -50000)
                win._save_ui_layout_state()
                win._restore_window_geometry()
                self.assertGreater(win.x(), -40000)
            finally:
                win._force_quit = True
                win.close()
                win.deleteLater()
                self._app.processEvents()


    def test_stage2_selection_bar_toast_drop_overlay_and_nav_badges(self):
        from unittest.mock import patch

        from PyQt6.QtCore import QMimeData, QPoint, Qt, QUrl
        from PyQt6.QtGui import QDragEnterEvent, QDragLeaveEvent

        import fbc_gui
        from core.reader_monitor import ReaderConnectionInfo
        from ui.controllers.reader_controller import PAGE_READER_INDEX

        with patch.object(fbc_gui.MainWindow, "init_tray_and_watch"), patch.object(
            fbc_gui.MainWindow, "init_reader_monitor"
        ), patch.object(fbc_gui.MainWindow, "_ensure_fbc_on_startup"), patch.object(
            fbc_gui.MainWindow, "_schedule_startup_update_check"
        ), patch.object(fbc_gui.MainWindow, "save_app_settings"), patch.object(
            fbc_gui.MainWindow, "update_fbc_config_file"
        ):
            win = fbc_gui.MainWindow()
            try:
                win.show()
                self._app.processEvents()

                # 1. Изначально очередь пуста: панель выбора скрыта, чип-бейдж = 0
                self.assertTrue(win.selection_action_bar.isHidden())
                self.assertEqual(win.nav_buttons[0].badge_count, 0)
                self.assertNotIn("(", win.nav_buttons[0].text())
                base_conv_w = win.nav_buttons[0].sizeHint().width()

                # Добавляем 2 книги в очередь
                win.files_data = {
                    "1": {
                        "path": "/tmp/book1.fb2",
                        "display_name": "book1.fb2",
                        "source_key": "/tmp/book1.fb2",
                        "meta": {"last": "Толстой", "first": "Лев", "mid": "", "series": "Классика", "num": "1", "title": "Том 1"},
                    },
                    "2": {
                        "path": "/tmp/book2.fb2",
                        "display_name": "book2.fb2",
                        "source_key": "/tmp/book2.fb2",
                        "meta": {"last": "Толстой", "first": "Лев", "mid": "", "series": "Классика", "num": "2", "title": "Том 2"},
                    },
                }
                win._repopulate_table_from_files_data("1")
                self._app.processEvents()

                # Живой чип-бейдж на вкладке Конвертер показывает 2 без скобок в тексте
                self.assertEqual(win.nav_buttons[0].badge_count, 2)
                self.assertNotIn("(", win.nav_buttons[0].text())
                self.assertGreater(win.nav_buttons[0].sizeHint().width(), base_conv_w)
                self.assertFalse(win.nav_buttons[0].grab().isNull())

                # При выборе 1 книги: видна панель, кнопка AI видна, Omnibus скрыта
                self.assertFalse(win.selection_action_bar.isHidden())
                self.assertFalse(win.btn_sel_ai.isHidden())
                self.assertTrue(win.btn_sel_omnibus.isHidden())

                # При выборе 2 книг: AI скрыта, Omnibus видна, редактирование -> пакетное
                win.table.selectAll()
                self._app.processEvents()
                self.assertFalse(win.selection_action_bar.isHidden())
                self.assertTrue(win.btn_sel_ai.isHidden())
                self.assertFalse(win.btn_sel_omnibus.isHidden())

                # Снятие выделения скрывает панель
                win.table.clearSelection()
                self._app.processEvents()
                self.assertTrue(win.selection_action_bar.isHidden())

                # 2. Неблокирующее Toast-уведомление с кнопкой действия
                undone = []
                win.show_toast("Очистка применена", kind="success", timeout_ms=0, action_text="Отменить", action_callback=lambda: undone.append(True))
                self._app.processEvents()
                self.assertIsNotNone(win._toast_widget)
                self.assertTrue(win._toast_widget.isVisible())
                self.assertFalse(win._toast_widget._action_btn.isHidden())
                win._toast_widget._action_btn.click()
                self.assertEqual(undone, [True])
                self.assertFalse(win._toast_widget.isVisible())

                # 3. Drag-and-drop оверлей для книг и шрифтов
                with tempfile.TemporaryDirectory() as td:
                    fb2_path = os.path.join(td, "sample.fb2")
                    ttf_path = os.path.join(td, "sample.ttf")
                    with open(fb2_path, "wb") as fh:
                        fh.write(b"<FictionBook/>")
                    with open(ttf_path, "wb") as fh:
                        fh.write(b"TTF")

                    md_book = QMimeData()
                    md_book.setUrls([QUrl.fromLocalFile(fb2_path)])
                    ev_book = QDragEnterEvent(QPoint(10, 10), Qt.DropAction.CopyAction, md_book, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
                    win.dragEnterEvent(ev_book)
                    self.assertTrue(ev_book.isAccepted())
                    self.assertTrue(win._drop_overlay.isVisible())
                    book_title = win._drop_overlay_title.text()

                    md_font = QMimeData()
                    md_font.setUrls([QUrl.fromLocalFile(ttf_path)])
                    ev_font = QDragEnterEvent(QPoint(10, 10), Qt.DropAction.CopyAction, md_font, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
                    win.dragEnterEvent(ev_font)
                    self.assertTrue(ev_font.isAccepted())
                    self.assertNotEqual(win._drop_overlay_title.text(), book_title)

                    win.dragLeaveEvent(QDragLeaveEvent())
                    self.assertFalse(win._drop_overlay.isVisible())

                # 4. Живой индикатор подключения на вкладке Ридер и чип-бейдж отмеченных чекбоксами книг Библиотеки
                from ui.controllers.library_controller import PAGE_LIBRARY_INDEX
                win._populate_library_book_tree([
                    {"id": 1, "author": "Автор", "series": "", "title": "Книга 1", "file": "1", "ext": "fb2"},
                    {"id": 2, "author": "Автор", "series": "", "title": "Книга 2", "file": "2", "ext": "fb2"},
                ])
                # После загрузки дерева выделена 1-я книга, но чекбоксы не отмечены -> бейдж = 0
                self.assertEqual(win.nav_buttons[PAGE_LIBRARY_INDEX].badge_count, 0)
                author_node = win.lib_book_tree.topLevelItem(0)
                author_node.setCheckState(0, Qt.CheckState.Checked)
                self._app.processEvents()
                self.assertEqual(win.nav_buttons[PAGE_LIBRARY_INDEX].badge_count, 2)
                author_node.setCheckState(0, Qt.CheckState.Unchecked)
                self._app.processEvents()
                self.assertEqual(win.nav_buttons[PAGE_LIBRARY_INDEX].badge_count, 0)

                win._connected_readers = [ReaderConnectionInfo(kind="folder", name="Kindle", path="/tmp", device_id="")]
                win._update_reader_nav_visibility()
                self.assertIn("●", win.nav_buttons[PAGE_READER_INDEX].text())
                win._connected_readers = []
                win._update_reader_nav_visibility()
                self.assertNotIn("●", win.nav_buttons[PAGE_READER_INDEX].text())
            finally:
                win._force_quit = True
                win.close()
                win.deleteLater()
                self._app.processEvents()

    def test_adaptive_profile_info_label_one_line_two_lines_and_hide(self):
        from PyQt6.QtGui import QFontMetrics

        from ui.widgets import AdaptiveProfileInfoLabel

        lbl = AdaptiveProfileInfoLabel()
        line1 = "Пресет: Kindle Scribe (2022/2024)"
        line2 = "Устройство: Kindle Scribe (2022/2024)"
        single = f"{line1}  •  {line2}"
        lbl.set_profile_lines(single, line1, line2)
        try:
            lbl.show()
            self._app.processEvents()
            fm = QFontMetrics(lbl.font())
            w_single = fm.horizontalAdvance(single)
            w_two = max(fm.horizontalAdvance(line1), fm.horizontalAdvance(line2))

            # Широкий экран — одна строка
            lbl.resize(w_single + 20, 32)
            self._app.processEvents()
            self.assertEqual(lbl.text(), single)

            # Средний экран — две строки
            lbl.resize(w_two + 16, 36)
            self._app.processEvents()
            self.assertEqual(lbl.text(), f"{line1}\n{line2}")

            # Узкий экран — текст скрыт полностью (tooltip сохраняется)
            lbl.resize(max(20, w_two - 40), 36)
            self._app.processEvents()
            self.assertEqual(lbl.text(), "")
            self.assertEqual(lbl.toolTip(), single)
        finally:
            lbl.close()
            lbl.deleteLater()
            self._app.processEvents()

    def test_stage3_styles_preview_switcher_and_settings_search_badges(self):
        from unittest.mock import patch

        import fbc_gui
        from ui.widgets import NavTabButton

        with patch.object(fbc_gui.MainWindow, "init_tray_and_watch"), patch.object(
            fbc_gui.MainWindow, "init_reader_monitor"
        ), patch.object(fbc_gui.MainWindow, "_ensure_fbc_on_startup"), patch.object(
            fbc_gui.MainWindow, "_schedule_startup_update_check"
        ), patch.object(fbc_gui.MainWindow, "save_app_settings"), patch.object(
            fbc_gui.MainWindow, "update_fbc_config_file"
        ):
            win = fbc_gui.MainWindow()
            try:
                win.show()
                self._app.processEvents()

                # 1. Вкладка «Стили»: блок CSS свёрнут по умолчанию, раскрывается по клику, копируется с toast, кнопка «Превью →»
                self.assertTrue(win.css_preview_text.isHidden())
                self.assertFalse(win.btn_toggle_css_code.isChecked())
                self.assertTrue(win.btn_toggle_css_code.text().startswith("▸"))

                win.btn_toggle_css_code.click()
                self._app.processEvents()
                self.assertFalse(win.css_preview_text.isHidden())
                self.assertTrue(win.btn_toggle_css_code.text().startswith("▾"))

                win.btn_copy_css.click()
                self._app.processEvents()
                cb = QApplication.clipboard()
                if cb is not None:
                    self.assertEqual(cb.text(), win.css_preview_text.toPlainText())
                self.assertIsNotNone(win._toast_widget)
                self.assertTrue(win._toast_widget.isVisible())

                # Превью встроено в «Стили» (Split View), в стеке ровно 6 реальных страниц без заглушки
                from ui.pages import (
                    PAGE_ABOUT_INDEX,
                    PAGE_CONVERTER_INDEX,
                    PAGE_LIBRARY_INDEX,
                    PAGE_READER_INDEX,
                    PAGE_SETTINGS_INDEX,
                    PAGE_STYLES_INDEX,
                )
                self.assertEqual(win.pages.count(), 6)
                self.assertEqual(
                    set(win.nav_buttons.keys()),
                    {
                        PAGE_CONVERTER_INDEX,
                        PAGE_STYLES_INDEX,
                        PAGE_SETTINGS_INDEX,
                        PAGE_ABOUT_INDEX,
                        PAGE_LIBRARY_INDEX,
                        PAGE_READER_INDEX,
                    },
                )

                # 2. Вкладка «Превью»: переключатель книг очереди виден при 2+ книгах в режиме «Выбранная книга»
                win.preview_source_mode = "book"
                win.files_data = {}
                win._sync_preview_book_combo("book", None)
                self.assertTrue(win.preview_book_combo.isHidden())

                win.files_data = {
                    "1": {
                        "path": "/tmp/b1.fb2",
                        "display_name": "b1.fb2",
                        "source_key": "/tmp/b1.fb2",
                        "meta": {"last": "Толстой", "first": "Лев", "mid": "", "series": "", "num": "", "title": "Том 1"},
                    },
                    "2": {
                        "path": "/tmp/b2.fb2",
                        "display_name": "b2.fb2",
                        "source_key": "/tmp/b2.fb2",
                        "meta": {"last": "Булгаков", "first": "Михаил", "mid": "", "series": "", "num": "", "title": "Том 2"},
                    },
                }
                win._repopulate_table_from_files_data("1")
                win._sync_preview_book_combo("book", win.files_data["1"])
                self.assertFalse(win.preview_book_combo.isHidden())
                self.assertEqual(win.preview_book_combo.count(), 2)
                self.assertEqual(win.preview_book_combo.currentIndex(), 0)

                # Выбор 2-й книги в комбобоксе превью синхронизирует выделение в таблице Конвертера
                with patch.object(win, "refresh_preview"):
                    win.on_preview_book_selected(1)
                sel_rows = [idx.row() for idx in win.table.selectionModel().selectedRows()]
                self.assertEqual(sel_rows, [1])

                # В режиме «Образец стилей» переключатель скрывается
                win._sync_preview_book_combo("sample", None)
                self.assertTrue(win.preview_book_combo.isHidden())

                # 3. Вкладка «Настройки»: бейджи числа совпадений на категориях бокового меню при поиске
                for btn in win.settings_cat_buttons.values():
                    self.assertIsInstance(btn, NavTabButton)
                    self.assertEqual(btn.badge_count, 0)

                win.settings_search_edit.setText("STARTTLS")
                self._app.processEvents()
                self.assertGreater(win.settings_cat_buttons["delivery"].badge_count, 0)
                self.assertEqual(win.settings_cat_buttons["general"].badge_count, 0)

                win.settings_search_edit.clear()
                self._app.processEvents()
                for btn in win.settings_cat_buttons.values():
                    self.assertEqual(btn.badge_count, 0)
            finally:
                win._force_quit = True
                win.close()
                win.deleteLater()
                self._app.processEvents()

    def test_library_checkbox_selected_color_and_preserved_across_tab_switches(self):
        from unittest.mock import patch

        from PyQt6.QtCore import QRect, Qt
        from PyQt6.QtGui import QColor, QGuiApplication, QPainter, QPalette, QPixmap
        from PyQt6.QtWidgets import QStyle, QStyleOptionViewItem

        import fbc_gui
        from ui.controllers.library_controller import PAGE_LIBRARY_INDEX
        from ui.dialogs.common import ItemViewCheckboxProxyStyle

        # 1. Чекбокс на выделенной строке рисуется цветом акцента темы, а не фоном выделенной строки QSS
        prev_pal = QGuiApplication.palette()
        try:
            pal = QPalette(prev_pal)
            pal.setColor(QPalette.ColorRole.Base, QColor("#20242C"))
            pal.setColor(QPalette.ColorRole.Highlight, QColor("#5E9BFF"))
            pal.setColor(QPalette.ColorRole.HighlightedText, QColor("#0E1726"))
            QGuiApplication.setPalette(pal)

            proxy = ItemViewCheckboxProxyStyle()
            opt = QStyleOptionViewItem()
            opt.rect = QRect(0, 0, 20, 20)
            opt.state = QStyle.StateFlag.State_On | QStyle.StateFlag.State_Selected
            # Имитируем переопределение option.palette из QTreeWidget::item:selected
            row_pal = QPalette(pal)
            row_pal.setColor(QPalette.ColorRole.Highlight, QColor("#233047"))
            row_pal.setColor(QPalette.ColorRole.HighlightedText, QColor("#F2F5FA"))
            opt.palette = row_pal

            pm = QPixmap(20, 20)
            pm.fill(QColor("#233047"))
            painter = QPainter(pm)
            try:
                proxy.drawPrimitive(QStyle.PrimitiveElement.PE_IndicatorItemViewItemCheck, opt, painter, None)
            finally:
                painter.end()

            # Внутри рамки чекбокса (угол заливки) должен быть акцентный #5E9BFF, а не фон строки #233047
            px = pm.toImage().pixelColor(5, 5)
            self.assertEqual(px.name().lower(), "#5e9bff")
        finally:
            QGuiApplication.setPalette(prev_pal)

        # 2. Отмеченные чекбоксы и бейдж Библиотеки сохраняются при переключении на другую вкладку и обратно
        with tempfile.TemporaryDirectory() as td:
            fake_inpx = os.path.join(td, "lib.inpx")
            with open(fake_inpx, "wb") as fh:
                fh.write(b"PK")

            class _FakeIndex:
                def needs_reindex(self, _p):
                    return False

                def get_meta(self):
                    return {"collection_name": "TestLib", "total_books": 2, "version": "1"}

            with patch.object(fbc_gui.MainWindow, "init_tray_and_watch"), patch.object(
                fbc_gui.MainWindow, "init_reader_monitor"
            ), patch.object(fbc_gui.MainWindow, "_ensure_fbc_on_startup"), patch.object(
                fbc_gui.MainWindow, "_schedule_startup_update_check"
            ), patch.object(fbc_gui.MainWindow, "save_app_settings"), patch.object(
                fbc_gui.MainWindow, "update_fbc_config_file"
            ):
                win = fbc_gui.MainWindow()
                try:
                    win.app_settings["library_enabled"] = "true"
                    win.app_settings["library_inpx_path"] = fake_inpx
                    win._lib_loaded_inpx_path = os.path.abspath(fake_inpx)
                    win._populate_library_book_tree([
                        {"id": 10, "author": "Автор", "series": "", "title": "Книга 1", "file": "10", "ext": "fb2"},
                        {"id": 11, "author": "Автор", "series": "", "title": "Книга 2", "file": "11", "ext": "fb2"},
                    ])
                    author_node = win.lib_book_tree.topLevelItem(0)
                    author_node.setCheckState(0, Qt.CheckState.Checked)
                    self._app.processEvents()
                    self.assertEqual(len(win._collect_checked_books()), 2)
                    self.assertEqual(win.nav_buttons[PAGE_LIBRARY_INDEX].badge_count, 2)

                    with patch.object(win, "_get_library_index", return_value=_FakeIndex()), patch.object(
                        win, "_reload_library_left_list"
                    ) as mock_reload:
                        win.switch_page(0)
                        win.switch_page(PAGE_LIBRARY_INDEX)
                        self._app.processEvents()
                        mock_reload.assert_not_called()

                    self.assertEqual(len(win._collect_checked_books()), 2)
                    self.assertEqual(win.nav_buttons[PAGE_LIBRARY_INDEX].badge_count, 2)
                finally:
                    win._force_quit = True
                    win.close()
                    win.deleteLater()
                    self._app.processEvents()

    def test_stage4_library_clear_checks_reader_shortcuts_and_dialog_submit(self):
        from unittest.mock import patch

        from PyQt6.QtCore import QEvent, Qt
        from PyQt6.QtGui import QKeyEvent

        import fbc_gui
        from core.mtp.models import MtpBookItem, MtpEntry
        from core.reader_monitor import ReaderConnectionInfo
        from ui.controllers.library_controller import PAGE_LIBRARY_INDEX
        from ui.dialogs import BatchEditDialog, BookEditDialog, WatchFolderRuleDialog
        from ui.dialogs.common import ItemViewCheckboxProxyStyle

        # 1. Диалоги: Ctrl+Return/Enter и ItemViewCheckboxProxyStyle на дереве жанров
        sample_book = {
            "path": "/tmp/a.fb2",
            "display_name": "a.fb2",
            "meta": {"title": "T", "last": "A", "first": "B", "mid": "", "series": "", "num": ""},
        }
        dlg_edit = BookEditDialog(None, sample_book, "kfx")
        try:
            self.assertIsInstance(dlg_edit.genre_tree_style, ItemViewCheckboxProxyStyle)
            self.assertIs(dlg_edit.genre_tree_style.parent(), dlg_edit.genre_tree)
            self.assertGreaterEqual(len(getattr(dlg_edit, "_submit_shortcuts", [])), 2)
            accepted = []
            dlg_edit.accepted.connect(lambda: accepted.append(True))
            dlg_edit._submit_shortcuts[0].activated.emit()
            self.assertEqual(accepted, [True])
        finally:
            dlg_edit.close()
            dlg_edit.deleteLater()
            self._app.processEvents()

        dlg_batch = BatchEditDialog(None, 2, {})
        try:
            self.assertGreaterEqual(len(getattr(dlg_batch, "_submit_shortcuts", [])), 2)
            accepted = []
            dlg_batch.accepted.connect(lambda: accepted.append(True))
            dlg_batch._submit_shortcuts[0].activated.emit()
            self.assertEqual(accepted, [True])
        finally:
            dlg_batch.close()
            dlg_batch.deleteLater()
            self._app.processEvents()

        with tempfile.TemporaryDirectory() as td:
            dlg_watch = WatchFolderRuleDialog(None, rule={"folder": td})
            try:
                self.assertGreaterEqual(len(getattr(dlg_watch, "_submit_shortcuts", [])), 2)
                accepted = []
                dlg_watch.accepted.connect(lambda: accepted.append(True))
                dlg_watch._submit_shortcuts[0].activated.emit()
                self.assertEqual(accepted, [True])
            finally:
                dlg_watch.close()
                dlg_watch.deleteLater()
                self._app.processEvents()

        # 2. Библиотека и Ридер в MainWindow
        with patch.object(fbc_gui.MainWindow, "init_tray_and_watch"), patch.object(
            fbc_gui.MainWindow, "init_reader_monitor"
        ), patch.object(fbc_gui.MainWindow, "_ensure_fbc_on_startup"), patch.object(
            fbc_gui.MainWindow, "_schedule_startup_update_check"
        ), patch.object(fbc_gui.MainWindow, "save_app_settings"), patch.object(
            fbc_gui.MainWindow, "update_fbc_config_file"
        ):
            win = fbc_gui.MainWindow()
            try:
                win.show()
                self._app.processEvents()

                # Библиотека: кнопка «Снять (N)», сохранение чекбоксов при _from_filter=True и toast при добавлении в конвертер
                books = [
                    {"id": 101, "author": "Автор", "series": "", "title": "Книга 1", "file": "1", "ext": "fb2"},
                    {"id": 102, "author": "Автор", "series": "", "title": "Книга 2", "file": "2", "ext": "fb2"},
                ]
                win._populate_library_book_tree(books)
                self.assertTrue(win.btn_lib_clear_checks.isHidden())

                author_node = win.lib_book_tree.topLevelItem(0)
                author_node.child(0).setCheckState(0, Qt.CheckState.Checked)
                self._app.processEvents()
                self.assertFalse(win.btn_lib_clear_checks.isHidden())
                self.assertEqual(win.btn_lib_clear_checks.badge_count, 1)
                self.assertNotIn("(", win.btn_lib_clear_checks.text())
                self.assertEqual(win.btn_lib_add_to_converter.badge_count, 1)
                self.assertNotIn("(", win.btn_lib_add_to_converter.text())
                self.assertEqual(win.btn_lib_send_to_reader.badge_count, 1)
                self.assertNotIn("(", win.btn_lib_send_to_reader.text())
                self.assertFalse(win.btn_lib_add_to_converter.grab().isNull())
                self.assertEqual(win.nav_buttons[PAGE_LIBRARY_INDEX].badge_count, 1)

                # Повторная отрисовка с _from_filter=True сохраняет отмеченную книгу и PartiallyChecked родителя
                win._populate_library_book_tree(books, _from_filter=True)
                self._app.processEvents()
                checked = win._collect_checked_books()
                self.assertEqual([b["id"] for b in checked], [101])
                self.assertEqual(
                    win.lib_book_tree.topLevelItem(0).checkState(0),
                    Qt.CheckState.PartiallyChecked,
                )

                # Клик по «Снять (N)» очищает все чекбоксы и скрывает кнопку
                win.btn_lib_clear_checks.click()
                self._app.processEvents()
                self.assertEqual(win._collect_checked_books(), [])
                self.assertTrue(win.btn_lib_clear_checks.isHidden())
                self.assertEqual(win.nav_buttons[PAGE_LIBRARY_INDEX].badge_count, 0)

                # Добавление книг из Библиотеки в конвертер показывает неблокирующий toast
                with patch.object(win, "enqueue_library_entries"), patch.object(win, "show_toast") as mock_toast:
                    win._finish_send_library_books_to_converter([{"path": "/tmp/a.fb2"}], [])
                    mock_toast.assert_called_once()

                # Ридер: Delete / Backspace на reader_table запускает delete_selected_reader_books
                reader = ReaderConnectionInfo(kind="folder", name="Kindle", device_id="/tmp", path="/tmp")
                r_book = MtpBookItem(
                    entry=MtpEntry(
                        object_id="/tmp/book.kfx",
                        parent_id="/tmp",
                        storage_id="/tmp",
                        name="book.kfx",
                        path="book.kfx",
                        is_dir=False,
                        size=1024,
                        extension=".kfx",
                    ),
                    match_key="book",
                )
                win._connected_readers = [reader]
                win._reader_books = [r_book]
                win._populate_reader_table([r_book])
                win.reader_table.selectRow(0)
                self._app.processEvents()
                self.assertEqual(win.btn_reader_delete.badge_count, 1)
                self.assertNotIn("(", win.btn_reader_delete.text())

                # Конвертер: чип-бейджи на кнопке конвертации и панели выделения
                win.files_data = {
                    "1": {"path": "/tmp/b1.fb2", "display_name": "b1.fb2", "source_key": "/tmp/b1.fb2", "meta": {"last": "A", "first": "B", "mid": "", "series": "", "num": "", "title": "T1"}},
                    "2": {"path": "/tmp/b2.fb2", "display_name": "b2.fb2", "source_key": "/tmp/b2.fb2", "meta": {"last": "A", "first": "B", "mid": "", "series": "", "num": "", "title": "T2"}},
                }
                win._repopulate_table_from_files_data("1")
                self._app.processEvents()
                self.assertEqual(win.btn_convert.badge_count, 1)
                self.assertNotIn("(", win.btn_convert.text())
                win.table.selectAll()
                self._app.processEvents()
                self.assertEqual(win.btn_convert.badge_count, 2)
                self.assertEqual(win.btn_sel_edit.badge_count, 2)
                self.assertEqual(win.btn_sel_inspect.badge_count, 2)
                self.assertEqual(win.btn_sel_omnibus.badge_count, 2)
                for b in (win.btn_sel_edit, win.btn_sel_inspect, win.btn_sel_omnibus):
                    self.assertNotIn("(", b.text())

                del_ev = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Delete, Qt.KeyboardModifier.NoModifier)
                with patch.object(win, "delete_selected_reader_books") as mock_del:
                    self.assertTrue(win.eventFilter(win.reader_table, del_ev))
                    mock_del.assert_called_once()

                # Во время активной операции ридера Delete игнорируется
                with patch.object(win, "_is_reader_op_running", return_value=True), patch.object(
                    win, "delete_selected_reader_books"
                ) as mock_del_busy:
                    self.assertFalse(win.eventFilter(win.reader_table, del_ev))
                    mock_del_busy.assert_not_called()
            finally:
                win._force_quit = True
                win.close()
                win.deleteLater()
                self._app.processEvents()

    def test_rounded_popup_filter_removes_square_corners_on_combo_and_menu(self):
        from PyQt6.QtCore import Qt
        from PyQt6.QtWidgets import QComboBox, QFrame, QMenu

        from ui.theme import build_theme_qss, install_rounded_popup_filter

        prev_qss = self._app.styleSheet()
        install_rounded_popup_filter(self._app)
        try:
            self._app.setStyleSheet(build_theme_qss("Modern", "Modern", "dark"))

            cb = QComboBox()
            cb.addItems(["EPUB2", "EPUB3", "KFX", "PDF"])
            menu = QMenu()
            menu.addAction("Action One")
            menu.addAction("Action Two")
            try:
                cb.show()
                cb.showPopup()
                self._app.processEvents()
                popup = cb.view().window()
                self.assertEqual(popup.metaObject().className(), "QComboBoxPrivateContainer")
                self.assertTrue(popup.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground))
                self.assertEqual(popup.frameShape(), QFrame.Shape.NoFrame)
                p_img = popup.grab().toImage()
                self.assertEqual(p_img.pixelColor(0, 0).alpha(), 0)
                self.assertEqual(p_img.pixelColor(20, 20).alpha(), 255)

                menu.popup(cb.pos())
                self._app.processEvents()
                self.assertTrue(menu.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground))
                m_img = menu.grab().toImage()
                self.assertEqual(m_img.pixelColor(0, 0).alpha(), 0)
                self.assertEqual(m_img.pixelColor(20, 20).alpha(), 255)
            finally:
                menu.close()
                menu.deleteLater()
                cb.hidePopup()
                cb.close()
                cb.deleteLater()
                self._app.processEvents()

            # Проверка реальных комбобоксов MainWindow (FormatComboBox и QComboBox)
            from unittest.mock import patch

            from PyQt6.QtCore import QEvent

            import fbc_gui
            from ui.pages import PAGE_CONVERTER_INDEX, PAGE_STYLES_INDEX

            with patch.object(fbc_gui.MainWindow, "init_tray_and_watch"), patch.object(
                fbc_gui.MainWindow, "init_reader_monitor"
            ), patch.object(fbc_gui.MainWindow, "_ensure_fbc_on_startup"), patch.object(
                fbc_gui.MainWindow, "_schedule_startup_update_check"
            ), patch.object(fbc_gui.MainWindow, "save_app_settings"), patch.object(
                fbc_gui.MainWindow, "update_fbc_config_file"
            ):
                win = fbc_gui.MainWindow()
                try:
                    win.show()
                    self._app.processEvents()
                    for page_idx, combo in (
                        (PAGE_CONVERTER_INDEX, win.format_combo),
                        (PAGE_CONVERTER_INDEX, win.status_filter_combo),
                        (PAGE_STYLES_INDEX, win.font_para_cb),
                    ):
                        if win.pages.currentIndex() != page_idx:
                            win.switch_page(page_idx)
                            self._app.processEvents()
                        combo.showPopup()
                        self._app.processEvents()
                        w_popup = combo.view().window()
                        self.assertTrue(w_popup.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground))
                        w_img = w_popup.grab().toImage()
                        self.assertEqual(w_img.pixelColor(0, 0).alpha(), 0)
                        self.assertEqual(w_img.pixelColor(20, 20).alpha(), 255)
                        combo.hidePopup()
                        self._app.processEvents()
                finally:
                    win._force_quit = True
                    win.close()
                    win.deleteLater()
                    self._app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                    self._app.processEvents()
        finally:
            self._app.setStyleSheet(prev_qss)

    def test_monochrome_svg_icons_recoloring_and_base_font_weight(self):
        from unittest.mock import patch

        from PyQt6.QtGui import QColor, QFont, QPalette

        import fbc_gui
        from ui.dialogs import ConversionProgressDialog, ImportProgressDialog
        from ui.svg_icons import (
            EMOJI_TO_ICON_NAME,
            SVG_ICONS,
            SvgIconButton,
            SvgIconLabel,
            render_svg_pixmap,
            resolve_svg_icon_name,
        )

        # 1. Базовый вес шрифта приложения — Normal (400), в QSS-темах нет font-weight: 300
        from ui.theme import apply_base_app_font, build_theme_qss
        from ui.widgets import ColorPickerWidget, ToastNotification

        apply_base_app_font(self._app)
        self.assertEqual(self._app.font().weight(), QFont.Weight.Normal)
        for family, mode in (("Modern", "dark"), ("Modern", "light"), ("Golden", "dark"), ("Golden", "light")):
            self.assertNotIn("font-weight: 300", build_theme_qss(family, family, mode))

        # 2. Все зарегистрированные SVG-иконки рендерятся в HiDPI и перекрашиваются под цвет палитры
        def _has_colored_pixel(pix, target_hex):
            img = pix.toImage()
            tc = QColor(target_hex)
            for y in range(img.height()):
                for x in range(img.width()):
                    c = img.pixelColor(x, y)
                    if (
                        c.alpha() > 180
                        and abs(c.red() - tc.red()) <= 12
                        and abs(c.green() - tc.green()) <= 12
                        and abs(c.blue() - tc.blue()) <= 12
                    ):
                        return True
            return False

        for name in SVG_ICONS:
            pm_dark = render_svg_pixmap(name, "#E6E8EE", size=16, dpr=2.0)
            pm_light = render_svg_pixmap(name, "#1C1F26", size=16, dpr=2.0)
            self.assertFalse(pm_dark.isNull(), f"SVG '{name}' failed to render")
            self.assertEqual(pm_dark.width(), 32)
            self.assertEqual(pm_dark.devicePixelRatio(), 2.0)
            self.assertTrue(_has_colored_pixel(pm_dark, "#E6E8EE"), f"SVG '{name}' dark color mismatch")
            self.assertTrue(_has_colored_pixel(pm_light, "#1C1F26"), f"SVG '{name}' light color mismatch")

        # 2b. Полупрозрачные цвета (disabled-состояние кнопок) рендерятся видимо, а не пропадают из-за rgba() в SVG
        pm_semi = render_svg_pixmap("undo", QColor(122, 167, 255, 140), size=16, dpr=2.0)
        semi_img = pm_semi.toImage()
        self.assertTrue(
            any(
                semi_img.pixelColor(x, y).alpha() > 40
                for y in range(semi_img.height())
                for x in range(semi_img.width())
            ),
            "Semi-transparent SVG icon rendered completely invisible",
        )

        for emoji_ch, expected in EMOJI_TO_ICON_NAME.items():
            self.assertEqual(resolve_svg_icon_name(emoji_ch), expected)

        # 3. SvgIconButton и SvgIconLabel отрисовываются с QPalette.ButtonText / WindowText
        btn = SvgIconButton("undo", icon_size=16)
        lbl = SvgIconLabel("warning", icon_size=20)
        try:
            pal = QPalette(btn.palette())
            pal.setColor(QPalette.ColorRole.ButtonText, QColor("#E56B6F"))
            pal.setColor(QPalette.ColorRole.WindowText, QColor("#E5B567"))
            btn.setPalette(pal)
            lbl.setPalette(pal)
            btn.resize(32, 32)
            self.assertFalse(btn.grab().isNull())
            self.assertFalse(lbl.grab().isNull())
        finally:
            btn.close()
            btn.deleteLater()
            lbl.close()
            lbl.deleteLater()

        # 4. Ключевые виджеты и диалоги используют SVG вместо эмодзи
        picker = ColorPickerWidget(values=["#000000"], default_color="#000000")
        toast = ToastNotification()
        conv_dlg = ConversionProgressDialog(None, total_files=1)
        imp_dlg = ImportProgressDialog(None, icon="🎨")
        try:
            self.assertIsInstance(picker.btn_palette, SvgIconButton)
            self.assertEqual(picker.btn_palette.icon_name, "palette")
            self.assertEqual(picker.btn_palette.text(), "")

            toast.show_message("Test", kind="warning", timeout_ms=0)
            self.assertIsInstance(toast._icon_lbl, SvgIconLabel)
            self.assertEqual(toast._icon_lbl.icon_name, "warning")
            self.assertIsInstance(toast._close_btn, SvgIconButton)
            self.assertEqual(toast._close_btn.icon_name, "close")

            self.assertIsInstance(conv_dlg._icon_lbl, SvgIconLabel)
            self.assertEqual(conv_dlg._icon_lbl.icon_name, "bolt")
            self.assertIsInstance(imp_dlg._icon_lbl, SvgIconLabel)
            self.assertEqual(imp_dlg._icon_lbl.icon_name, "palette")
        finally:
            picker.close()
            picker.deleteLater()
            toast.close()
            toast.deleteLater()
            conv_dlg.finish_and_close()
            conv_dlg.deleteLater()
            imp_dlg.finish_and_close()
            imp_dlg.deleteLater()
            self._app.processEvents()

        with patch.object(fbc_gui.MainWindow, "init_tray_and_watch"), patch.object(
            fbc_gui.MainWindow, "init_reader_monitor"
        ), patch.object(fbc_gui.MainWindow, "_ensure_fbc_on_startup"), patch.object(
            fbc_gui.MainWindow, "_schedule_startup_update_check"
        ), patch.object(fbc_gui.MainWindow, "save_app_settings"), patch.object(
            fbc_gui.MainWindow, "update_fbc_config_file"
        ):
            win = fbc_gui.MainWindow()
            try:
                self.assertIsInstance(win.btn_undo, SvgIconButton)
                self.assertEqual(win.btn_undo.icon_name, "undo")
                self.assertEqual(win.btn_undo.text(), "")
                self.assertIsInstance(win.btn_redo, SvgIconButton)
                self.assertEqual(win.btn_redo.icon_name, "redo")
                self.assertEqual(win.btn_redo.text(), "")
                self.assertIsInstance(win.btn_sel_remove, SvgIconButton)
                self.assertEqual(win.btn_sel_remove.icon_name, "close")
                self.assertIsInstance(win.table_empty_icon, SvgIconLabel)
                self.assertEqual(win.table_empty_icon.icon_name, "bolt")
            finally:
                win._force_quit = True
                win.close()
                win.deleteLater()
                self._app.processEvents()


    def test_settings_package_signals_and_apply_language_state_snapshot(self):
        from unittest.mock import patch

        from PyQt6.QtCore import Qt

        import fbc_gui
        from core.i18n import LOCALE
        from core.reader_monitor import ReaderConnectionInfo
        from ui.pages import settings as settings_pkg

        # 1. Пакет ui.pages.settings предоставляет публичный API страницы настроек
        self.assertTrue(callable(settings_pkg.build_settings_page))
        self.assertTrue(callable(settings_pkg.apply_settings_filter_and_visibility))
        self.assertTrue(bool(settings_pkg.SETTINGS_CATEGORIES))

        prev_lang = LOCALE.lang_code
        with patch.object(fbc_gui.MainWindow, "init_tray_and_watch"), patch.object(
            fbc_gui.MainWindow, "init_reader_monitor"
        ), patch.object(fbc_gui.MainWindow, "_ensure_fbc_on_startup"), patch.object(
            fbc_gui.MainWindow, "_schedule_startup_update_check"
        ), patch.object(fbc_gui.MainWindow, "save_app_settings"), patch.object(
            fbc_gui.MainWindow, "update_fbc_config_file"
        ):
            win = fbc_gui.MainWindow()
            try:
                # 2. Явные Qt-сигналы queue_changed, settings_changed, reader_connected
                q_events, s_events, r_events = [], [], []
                win.queue_changed.connect(q_events.append)
                win.settings_changed.connect(lambda k, v: s_events.append((k, v)))
                win.reader_connected.connect(r_events.append)

                win.files_data["1"] = {
                    "path": "/tmp/a.fb2",
                    "display_name": "a.fb2",
                    "source_key": "/tmp/a.fb2",
                    "meta": {"last": "A", "first": "B", "mid": "", "series": "", "num": "", "title": "T"},
                }
                win._update_converter_nav_badge()
                self.assertIn(1, q_events)

                win.on_format_changed("kfx")
                win._set_setting("footnotes_mode", "inline", update_fbc=False)
                self.assertIn(("output_format", "kfx"), s_events)
                self.assertIn(("footnotes_mode", "inline"), s_events)

                reader = ReaderConnectionInfo(kind="folder", name="Kindle", device_id="/tmp", path="/tmp")
                win._on_connected_readers_changed([reader])
                self.assertEqual(len(r_events), 1)
                self.assertEqual(len(r_events[0]), 1)

                # 3. UiStateSnapshot сохраняет состояние UI вокруг apply_language()
                win.search_edit.setText("дюна")
                win.btn_toggle_css_code.setChecked(True)
                win.select_settings_category("delivery")
                win.settings_search_edit.setText("STARTTLS")
                win._populate_library_book_tree([
                    {"id": 42, "author": "Автор", "series": "", "title": "Книга", "file": "42", "ext": "fb2"},
                ])
                from ui.pages import PAGE_SETTINGS_INDEX

                win.lib_book_tree.topLevelItem(0).child(0).setCheckState(0, Qt.CheckState.Checked)
                win.switch_page(PAGE_SETTINGS_INDEX)
                self._app.processEvents()

                target_lang = "en" if LOCALE.lang_code != "en" else "ru"
                win.apply_language(target_lang, save=False)
                self._app.processEvents()

                self.assertEqual(win.pages.currentIndex(), PAGE_SETTINGS_INDEX)
                self.assertEqual(win._settings_active_category, "delivery")
                self.assertEqual(win.settings_search_edit.text(), "STARTTLS")
                self.assertTrue(win.btn_toggle_css_code.isChecked())
                self.assertEqual(win.search_edit.text(), "дюна")
                self.assertEqual([b["id"] for b in win._collect_checked_books()], [42])
            finally:
                LOCALE.set_language(prev_lang)
                win._force_quit = True
                win.close()
                win.deleteLater()
                self._app.processEvents()


    def test_styles_preview_split_view_fullscreen_debounce_and_persistence(self):
        from unittest.mock import patch

        from PyQt6.QtCore import QEvent, Qt
        from PyQt6.QtGui import QKeyEvent
        from PyQt6.QtWidgets import QSplitter

        import fbc_gui
        from core.i18n import LOCALE

        prev_lang = LOCALE.lang_code
        with patch.object(fbc_gui.MainWindow, "init_tray_and_watch"), patch.object(
            fbc_gui.MainWindow, "init_reader_monitor"
        ), patch.object(fbc_gui.MainWindow, "_ensure_fbc_on_startup"), patch.object(
            fbc_gui.MainWindow, "_schedule_startup_update_check"
        ), patch.object(fbc_gui.MainWindow, "save_app_settings"), patch.object(
            fbc_gui.MainWindow, "update_fbc_config_file"
        ):
            win = fbc_gui.MainWindow()
            try:
                win.show()
                self._app.processEvents()

                from ui.pages import PAGE_CONVERTER_INDEX, PAGE_STYLES_INDEX

                # 1. Навигация без отдельной вкладки «Превью» и без legacy-заглушки, Split View внутри «Стилей»
                self.assertEqual(win.pages.count(), 6)
                self.assertFalse(hasattr(win, "_page_preview_legacy_slot"))
                self.assertIsInstance(win.styles_preview_splitter, QSplitter)
                self.assertIs(win.styles_preview_splitter.widget(0), win.styles_editor_pane)
                self.assertIs(win.styles_preview_splitter.widget(1), win.page_preview)

                # 2. На другой вкладке refresh_preview() откладывается (_preview_dirty=True) и срабатывает при открытии «Стилей»
                win.switch_page(PAGE_CONVERTER_INDEX)
                win._preview_dirty = False
                win.refresh_preview()
                self.assertTrue(win._preview_dirty)

                win.switch_page(PAGE_STYLES_INDEX)
                self._app.processEvents()
                self.assertFalse(win._preview_dirty)

                # 3. Дебаунс 280 мс при изменении параметра стиля
                win.on_style_param_changed()
                self.assertIsNotNone(getattr(win, "_preview_refresh_timer", None))
                self.assertTrue(win._preview_refresh_timer.isActive())
                self.assertGreaterEqual(win._preview_refresh_timer.interval(), 250)

                # 4. Режим «На весь экран» скрывает редактор, Esc возвращает Split View
                self.assertFalse(win.styles_editor_pane.isHidden())
                win.btn_preview_fullscreen.click()
                self._app.processEvents()
                self.assertTrue(win._preview_fullscreen)
                self.assertTrue(win.styles_editor_pane.isHidden())

                esc_ev = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)
                win.keyPressEvent(esc_ev)
                self._app.processEvents()
                self.assertFalse(win._preview_fullscreen)
                self.assertFalse(win.styles_editor_pane.isHidden())

                # 5. Сохранение сплиттера в settings и сохранение fullscreen через apply_language()
                win.styles_preview_splitter.setSizes([580, 520])
                win._save_ui_layout_state()
                self.assertTrue(bool(win.app_settings["styles_preview_splitter_state"]))

                win.set_preview_fullscreen(True)
                target_lang = "en" if LOCALE.lang_code != "en" else "ru"
                win.apply_language(target_lang, save=False)
                self._app.processEvents()
                self.assertEqual(win.pages.currentIndex(), 1)
                self.assertTrue(win._preview_fullscreen)
                self.assertTrue(win.styles_editor_pane.isHidden())
            finally:
                LOCALE.set_language(prev_lang)
                win._force_quit = True
                win.close()
                win.deleteLater()
                self._app.processEvents()


    def test_wheel_over_closed_combo_and_spinbox_scrolls_page_not_value(self):
        from PyQt6.QtCore import QPoint, QPointF, Qt
        from PyQt6.QtGui import QWheelEvent
        from PyQt6.QtWidgets import QComboBox, QLabel, QScrollArea, QSpinBox, QVBoxLayout, QWidget

        from ui.widgets import install_rounded_popup_filter

        install_rounded_popup_filter(self._app)

        sa = QScrollArea()
        sa.resize(320, 200)
        inner = QWidget()
        lay = QVBoxLayout(inner)
        cb = QComboBox()
        cb.addItems([f"Item {i}" for i in range(40)])
        cb_edit = QComboBox()
        cb_edit.setEditable(True)
        cb_edit.addItems(["black", "navy", "dimgray"])
        sp = QSpinBox()
        sp.setRange(0, 100)
        sp.setValue(10)
        lay.addWidget(cb)
        lay.addWidget(cb_edit)
        lay.addWidget(sp)
        for i in range(30):
            lay.addWidget(QLabel(f"Row {i}"))
        sa.setWidget(inner)
        sa.setWidgetResizable(True)
        sa.show()
        self._app.processEvents()

        def _deliver_wheel(target, delta_y=-120):
            ev = QWheelEvent(
                QPointF(10, 10),
                QPointF(10, 10),
                QPoint(0, 0),
                QPoint(0, delta_y),
                Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.NoModifier,
                Qt.ScrollPhase.NoScrollPhase,
                False,
            )
            w = target
            while w is not None:
                ev.accept()
                QApplication.sendEvent(w, ev)
                if ev.isAccepted():
                    break
                w = w.parentWidget()

        try:
            self.assertEqual(sa.verticalScrollBar().value(), 0)
            _deliver_wheel(cb, -120)
            self.assertEqual(cb.currentIndex(), 0)
            self.assertGreater(sa.verticalScrollBar().value(), 0)

            prev_scroll = sa.verticalScrollBar().value()
            _deliver_wheel(cb_edit, -120)
            self.assertEqual(cb_edit.currentText(), "black")
            self.assertGreater(sa.verticalScrollBar().value(), prev_scroll)

            prev_scroll = sa.verticalScrollBar().value()
            _deliver_wheel(sp, -120)
            self.assertEqual(sp.value(), 10)
            self.assertGreater(sa.verticalScrollBar().value(), prev_scroll)

            cb.showPopup()
            self._app.processEvents()
            vp = cb.view().viewport()
            sb = cb.view().verticalScrollBar()
            if sb.maximum() > 0:
                _deliver_wheel(vp, -120)
                self.assertGreater(sb.value(), 0)
            cb.hidePopup()
        finally:
            sa.close()
            sa.deleteLater()
            self._app.processEvents()


    def test_converter_checkboxes_select_all_and_convert_badge(self):
        from unittest.mock import patch

        from PyQt6.QtCore import QEvent, Qt
        from PyQt6.QtGui import QKeyEvent

        import fbc_gui
        from core.i18n import LOCALE
        from ui.widgets import CheckableHeaderView

        prev_lang = LOCALE.lang_code
        with patch.object(fbc_gui.MainWindow, "init_tray_and_watch"), patch.object(
            fbc_gui.MainWindow, "init_reader_monitor"
        ), patch.object(fbc_gui.MainWindow, "_ensure_fbc_on_startup"), patch.object(
            fbc_gui.MainWindow, "_schedule_startup_update_check"
        ), patch.object(fbc_gui.MainWindow, "save_app_settings"), patch.object(
            fbc_gui.MainWindow, "update_fbc_config_file"
        ):
            win = fbc_gui.MainWindow()
            try:
                win.show()
                self._app.processEvents()

                self.assertIsInstance(win.table.horizontalHeader(), CheckableHeaderView)
                self.assertEqual(win.table_header.check_state(), Qt.CheckState.Unchecked)

                win.files_data = {
                    "1": {
                        "path": "/tmp/c1.fb2",
                        "display_name": "c1.fb2",
                        "source_key": "/tmp/c1.fb2",
                        "meta": {"last": "Кош", "first": "Алекс", "mid": "", "series": "Ремесло", "num": "1", "title": "Огненный Факультет"},
                    },
                    "2": {
                        "path": "/tmp/c2.fb2",
                        "display_name": "c2.fb2",
                        "source_key": "/tmp/c2.fb2",
                        "meta": {"last": "Кош", "first": "Алекс", "mid": "", "series": "Ремесло", "num": "2", "title": "Огненный Патруль"},
                    },
                    "3": {
                        "path": "/tmp/c3.fb2",
                        "display_name": "c3.fb2",
                        "source_key": "/tmp/c3.fb2",
                        "meta": {"last": "Толстой", "first": "Лев", "mid": "", "series": "", "num": "", "title": "Война и мир"},
                    },
                }
                win._repopulate_table_from_files_data("1")
                self._app.processEvents()

                # 1. Выделение строк: 1 из 3, все 3 из 3, снятие выделения
                self.assertEqual(win.btn_convert.badge_count, 1)
                win.table.selectAll()
                self._app.processEvents()
                self.assertEqual(win.btn_convert.badge_count, 3)
                win.table.clearSelection()
                self._app.processEvents()
                self.assertEqual(win.btn_convert.badge_count, 0)
                self.assertTrue(win.selection_action_bar.isHidden())

                # 2. Чекбоксы строк: частичный выбор -> PartiallyChecked, обновление бейджа, панели и convert_selected
                win.table.item(0, 0).setCheckState(Qt.CheckState.Checked)
                self._app.processEvents()
                self.assertEqual(win.table_header.check_state(), Qt.CheckState.PartiallyChecked)
                self.assertEqual(win.btn_convert.badge_count, 1)
                self.assertFalse(win.selection_action_bar.isHidden())
                self.assertEqual(win.btn_sel_edit.badge_count, 0)

                win.table.item(1, 0).setCheckState(Qt.CheckState.Checked)
                self._app.processEvents()
                self.assertEqual(win.table_header.check_state(), Qt.CheckState.PartiallyChecked)
                self.assertEqual(win.btn_convert.badge_count, 2)
                self.assertEqual(win.btn_sel_edit.badge_count, 2)
                self.assertFalse(win.btn_sel_omnibus.isHidden())
                self.assertEqual(win.btn_sel_omnibus.badge_count, 2)

                with patch.object(win, "_run_conversion") as mock_run:
                    win.convert_selected()
                    mock_run.assert_called_once()
                    self.assertEqual([it["item_id"] for it in mock_run.call_args.args[0]], ["1", "2"])

                # 3. Заголовок «Выбрать все»: отмечает все видимые, повторный клик снимает чекбоксы и выделение
                win.on_select_all_books_toggled(True)
                self._app.processEvents()
                self.assertEqual(win.table_header.check_state(), Qt.CheckState.Checked)
                self.assertEqual(win.btn_convert.badge_count, 3)
                for r in range(3):
                    self.assertEqual(win.table.item(r, 0).checkState(), Qt.CheckState.Checked)

                win.on_select_all_books_toggled(False)
                self._app.processEvents()
                self.assertEqual(win.table_header.check_state(), Qt.CheckState.Unchecked)
                self.assertEqual(win.btn_convert.badge_count, 0)
                self.assertEqual(win.table.selectionModel().selectedRows(), [])
                self.assertTrue(win.selection_action_bar.isHidden())

                # 4. Фильтрация + «Выбрать все»: отмечаются только видимые строки
                win.search_edit.setText("Кош")
                win.apply_table_filter()
                self._app.processEvents()
                win.on_select_all_books_toggled(True)
                self._app.processEvents()
                self.assertEqual(win.table_header.check_state(), Qt.CheckState.Checked)
                self.assertEqual(win.btn_convert.badge_count, 2)
                self.assertEqual(win.table.item(2, 0).checkState(), Qt.CheckState.Unchecked)

                win.search_edit.clear()
                win.apply_table_filter()
                self._app.processEvents()
                self.assertEqual(win.table_header.check_state(), Qt.CheckState.PartiallyChecked)
                self.assertEqual(win.btn_convert.badge_count, 2)

                # 5. Клавиша Space переключает чекбокс выделенной строки
                win.table.clearSelection()
                win.table.selectRow(2)
                space_ev = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Space, Qt.KeyboardModifier.NoModifier)
                self.assertTrue(win.eventFilter(win.table, space_ev))
                self._app.processEvents()
                self.assertEqual(win.table.item(2, 0).checkState(), Qt.CheckState.Checked)
                self.assertEqual(win.table_header.check_state(), Qt.CheckState.Checked)
                self.assertEqual(win.btn_convert.badge_count, 3)

                # 6. Смена языка сохраняет отмеченные чекбоксы через UiStateSnapshot
                win.table.item(1, 0).setCheckState(Qt.CheckState.Unchecked)
                self._app.processEvents()
                target_lang = "en" if LOCALE.lang_code != "en" else "ru"
                win.apply_language(target_lang, save=False)
                self._app.processEvents()
                checked_ids = {
                    win.table.item(r, 0).data(Qt.ItemDataRole.UserRole)
                    for r in range(win.table.rowCount())
                    if win.table.item(r, 0).checkState() == Qt.CheckState.Checked
                }
                self.assertEqual(checked_ids, {"1", "3"})
                self.assertEqual(win.table_header.check_state(), Qt.CheckState.PartiallyChecked)
                self.assertEqual(win.btn_convert.badge_count, 2)
            finally:
                LOCALE.set_language(prev_lang)
                win._force_quit = True
                win.close()
                win.deleteLater()
                self._app.processEvents()

    def test_styles_tab_vignettes_controls_and_reset(self):
        import tempfile
        from unittest.mock import patch

        import fbc_gui

        with (
            tempfile.TemporaryDirectory() as td,
            patch.object(fbc_gui.MainWindow, "init_tray_and_watch"),
            patch.object(fbc_gui.MainWindow, "init_reader_monitor"),
            patch.object(fbc_gui.MainWindow, "_ensure_fbc_on_startup"),
            patch.object(fbc_gui.MainWindow, "_schedule_startup_update_check"),
            patch.object(fbc_gui.MainWindow, "update_fbc_config_file", lambda self: None),
            patch.object(fbc_gui.MainWindow, "save_app_settings", lambda self: None),
        ):
            win = fbc_gui.MainWindow()
            win.css_path = os.path.join(td, "ebook_styles.css")
            try:
                self.assertTrue(hasattr(win, "vignettes_enabled_cb"))
                self.assertEqual(win.vignettes_enabled_cb.objectName(), "VignettesToggle")
                self.assertTrue(hasattr(win, "vignettes_pack_cb"))
                self.assertEqual(len(win.vignette_slot_combos), 8)
                self.assertFalse(win.vignettes_enabled_cb.grab().isNull())

                # 1. Включение виньеток активирует набор classic по умолчанию
                win.vignettes_enabled_cb.setChecked(True)
                self._app.processEvents()
                self.assertFalse(win.vignettes_enabled_cb.grab().isNull())
                self.assertEqual(win.app_settings.get("vignettes_enabled"), "true")
                self.assertTrue(win.vignettes_pack_cb.isEnabled())
                self.assertEqual(win.app_settings.get("vignettes_pack"), "classic")

                # 2. Переключение набора на vintage обновляет слоты
                v_idx = win.vignettes_pack_cb.findData("vintage")
                self.assertGreaterEqual(v_idx, 0)
                win.vignettes_pack_cb.setCurrentIndex(v_idx)
                self._app.processEvents()
                self.assertEqual(win.app_settings.get("vignettes_pack"), "vintage")
                self.assertEqual(
                    win.app_settings["vignettes_slots"].get("book.title_top"),
                    "vignettes/vintage_book_top.svg",
                )

                # 2b. Явный выбор «Пользовательский» не сбрасывается обратно и раскрывает настройку по слотам
                c_idx = win.vignettes_pack_cb.findData("custom")
                self.assertGreaterEqual(c_idx, 0)
                win.vignettes_pack_cb.setCurrentIndex(c_idx)
                self._app.processEvents()
                self.assertEqual(win.app_settings.get("vignettes_pack"), "custom")
                self.assertEqual(win.vignettes_pack_cb.currentData(), "custom")
                self.assertTrue(win.btn_toggle_vignette_slots.isChecked())
                self.assertFalse(win.vignette_slots_container.isHidden())

                # 3. Точечная правка слота переводит набор в custom
                ch_end_cb = win.vignette_slot_combos["chapter.end"]
                b_idx = ch_end_cb.findData("builtin")
                self.assertGreaterEqual(b_idx, 0)
                ch_end_cb.setCurrentIndex(b_idx)
                self._app.processEvents()
                self.assertEqual(win.app_settings.get("vignettes_pack"), "custom")
                self.assertEqual(win.app_settings["vignettes_slots"].get("chapter.end"), "builtin")

                # 4. Сброс стилей отключает виньетки
                win.reset_visual_css(show_alert=False)
                self._app.processEvents()
                self.assertEqual(win.app_settings.get("vignettes_enabled"), "false")
                self.assertFalse(win.vignettes_enabled_cb.isChecked())
            finally:
                win._force_quit = True
                win.close()
                win.deleteLater()
                self._app.processEvents()


if __name__ == "__main__":
    unittest.main()
