"""Юнит-тесты общих хелперов хромировки Библиотеки (ui/widgets/library_chrome.py)."""

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QTextBrowser,
    QWidget,
)

from ui.widgets import (
    create_book_details_card,
    create_library_action_bar,
    create_source_header_card,
)


def _ensure_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _layout_widgets(layout) -> list[QWidget]:
    widgets: list[QWidget] = []
    for idx in range(layout.count()):
        item = layout.itemAt(idx)
        w = item.widget() if item is not None else None
        if w is not None:
            widgets.append(w)
    return widgets


class TestLibraryChrome(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = _ensure_qapp()

    def tearDown(self):
        self._app.processEvents()

    def test_source_header_card_two_rows_and_optional_extra_rows(self):
        title = QLabel("LitRes")
        sync_btn = QPushButton("Sync")
        opds_btn = QPushButton("OPDS")
        edit_btn = QPushButton("Edit")
        status = QLabel("Synced")
        progress = QProgressBar()
        cancel_btn = QPushButton("Cancel")
        extra_lbl = QLabel("Path: /books/lib.inpx")
        extra_layout = QHBoxLayout()
        extra_layout.addWidget(extra_lbl)

        card, card_lay = create_source_header_card(
            title,
            status,
            right_widgets=[sync_btn, None, opds_btn, edit_btn],
            progress_widget=progress,
            status_trailing_widgets=[cancel_btn, None],
            extra_rows=[extra_layout, None],
        )
        try:
            self.assertEqual(card.objectName(), "SectionCard")
            self.assertEqual(card_lay.count(), 3)
            m = card_lay.contentsMargins()
            self.assertEqual((m.left(), m.top(), m.right(), m.bottom()), (12, 8, 12, 8))
            self.assertEqual(card_lay.spacing(), 4)

            top_row = card_lay.itemAt(0).layout()
            self.assertEqual(_layout_widgets(top_row), [title, sync_btn, opds_btn, edit_btn])

            mid_row = card_lay.itemAt(1).layout()
            self.assertIs(mid_row, extra_layout)

            status_row = card_lay.itemAt(2).layout()
            self.assertEqual(_layout_widgets(status_row), [status, progress, cancel_btn])
        finally:
            card.deleteLater()
            self._app.processEvents()

    def test_library_action_bar_slot_order_and_visibility_invariance(self):
        btn_reader = QPushButton("To Reader")
        btn_conv = QPushButton("To Converter")
        btn_download = QPushButton("Download")
        btn_clear = QPushButton("Clear")
        info_lbl = QLabel("42 books")
        pill_filter = QPushButton("On Reader")

        bar, lay = create_library_action_bar(
            primary_widgets=[btn_reader, btn_conv, btn_download],
            secondary_widgets=[btn_clear, None],
            info_widget=info_lbl,
            trailing_widgets=[pill_filter],
        )
        try:
            self.assertEqual(bar.objectName(), "LibraryActionBar")
            # 3 primary + 1 secondary + 1 stretch + 1 info + 1 trailing = 7 layout items
            self.assertEqual(lay.count(), 7)
            self.assertIs(lay.itemAt(0).widget(), btn_reader)
            self.assertIs(lay.itemAt(1).widget(), btn_conv)
            self.assertIs(lay.itemAt(2).widget(), btn_download)
            self.assertIs(lay.itemAt(3).widget(), btn_clear)
            self.assertIsNotNone(lay.itemAt(4).spacerItem())
            self.assertIs(lay.itemAt(5).widget(), info_lbl)
            self.assertIs(lay.itemAt(6).widget(), pill_filter)

            # Скрытие опциональных кнопок не нарушает порядок оставшихся слотов
            btn_download.setVisible(False)
            btn_clear.setVisible(False)
            bar.resize(900, 36)
            bar.show()
            self._app.processEvents()

            self.assertLess(btn_reader.x(), btn_conv.x())
            self.assertLess(btn_conv.x(), info_lbl.x())
            self.assertLess(info_lbl.x(), pill_filter.x())
        finally:
            bar.close()
            bar.deleteLater()
            self._app.processEvents()

    def test_book_details_card_structure(self):
        tracker = QWidget()
        details = QTextBrowser()
        cover = QLabel("Cover")

        card, card_lay = create_book_details_card(
            details,
            tracker_bar=tracker,
            cover_widget=cover,
        )
        try:
            self.assertEqual(card.objectName(), "SectionCard")
            self.assertEqual(card_lay.count(), 2)
            m = card_lay.contentsMargins()
            self.assertEqual((m.left(), m.top(), m.right(), m.bottom()), (12, 10, 12, 10))
            self.assertEqual(card_lay.spacing(), 12)

            left_col = card_lay.itemAt(0).layout()
            self.assertEqual(_layout_widgets(left_col), [tracker, details])
            self.assertIs(card_lay.itemAt(1).widget(), cover)
        finally:
            card.deleteLater()
            self._app.processEvents()

    def test_book_details_card_without_optional_widgets(self):
        details = QTextBrowser()
        card, card_lay = create_book_details_card(details)
        try:
            self.assertEqual(card.objectName(), "SectionCard")
            self.assertEqual(card_lay.count(), 1)
            left_col = card_lay.itemAt(0).layout()
            self.assertEqual(_layout_widgets(left_col), [details])
        finally:
            card.deleteLater()
            self._app.processEvents()

    def test_inpx_page_uses_unified_header_and_above_table_action_bar(self):
        from ui.pages.library_page import LIB_SOURCE_VIEW_LOCAL, build_library_page

        class _DummyWin:
            app_settings = {}

            def __getattr__(self, _name):
                return lambda *a, **kw: None

        win = _DummyWin()
        page = QWidget()
        try:
            build_library_page(win, page)
            win.lib_source_stack.setCurrentIndex(LIB_SOURCE_VIEW_LOCAL)
            page.resize(1100, 720)
            page.show()
            self._app.processEvents()

            # Шапка INPX: 2-строчная SectionCard с единым порядком кнопок справа
            hdr_card = win.lbl_lib_source_title.parentWidget()
            self.assertEqual(hdr_card.objectName(), "SectionCard")
            self.assertEqual(hdr_card.layout().count(), 2)
            top_row = hdr_card.layout().itemAt(0).layout()
            self.assertEqual(
                _layout_widgets(top_row),
                [
                    win.lbl_lib_source_title,
                    win.btn_lib_reindex,
                    win.btn_lib_choose_inpx,
                    win.btn_lib_lan_opds,
                    win.btn_lib_edit_inpx,
                    win.btn_lib_delete_inpx,
                ],
            )
            self.assertEqual(win.btn_lib_reindex.objectName(), "AccentButton")
            self.assertEqual(win.btn_lib_choose_inpx.objectName(), "SecondaryButton")
            self.assertTrue(win.lib_inpx_path_edit.isHidden())

            # Панель действий над таблицей: На ридер (Accent) -> В конвертер -> Снять выбор | stretch | счётчик
            self.assertEqual(win.lib_action_bar.objectName(), "LibraryActionBar")
            act_lay = win.lib_action_bar.layout()
            self.assertEqual(
                _layout_widgets(act_lay),
                [
                    win.btn_lib_send_to_reader,
                    win.btn_lib_add_to_converter,
                    win.btn_lib_clear_checks,
                    win.lbl_lib_results_info,
                ],
            )
            self.assertEqual(win.btn_lib_send_to_reader.objectName(), "AccentButton")
            self.assertEqual(win.btn_lib_add_to_converter.objectName(), "SecondaryButton")
            # Панель действий расположена строго выше таблицы книг
            self.assertLess(win.lib_action_bar.y(), win.lib_right_splitter.y())
        finally:
            page.close()
            page.deleteLater()
            self._app.processEvents()

    def test_online_and_local_folder_view_matches_inpx_header_and_above_table_action_bar(self):
        from ui.pages.library_page import LIB_SOURCE_VIEW_ONLINE, build_library_page

        class _DummyWin:
            app_settings = {}

            def __getattr__(self, _name):
                return lambda *a, **kw: None

        win = _DummyWin()
        page = QWidget()
        try:
            build_library_page(win, page)
            win.lib_source_stack.setCurrentIndex(LIB_SOURCE_VIEW_ONLINE)
            page.resize(1100, 720)
            page.show()
            self._app.processEvents()

            # Шапка онлайн/локальной папки: 2-строчная SectionCard с тем же порядком кнопок справа
            hdr_card = win.online_lib_title_lbl.parentWidget()
            self.assertEqual(hdr_card.objectName(), "SectionCard")
            self.assertEqual(hdr_card.layout().count(), 2)
            top_row = hdr_card.layout().itemAt(0).layout()
            self.assertEqual(
                _layout_widgets(top_row),
                [
                    win.online_lib_title_lbl,
                    win.online_lib_sync_btn,
                    win.online_lib_folder_btn,
                    win.online_lib_lan_opds_btn,
                    win.online_lib_edit_btn,
                    win.online_lib_delete_btn,
                ],
            )
            self.assertEqual(win.online_lib_sync_btn.objectName(), "AccentButton")

            # Панель действий над таблицей: На ридер (Accent) -> В конвертер -> Скачать -> ... | счётчик
            self.assertEqual(win.online_lib_action_bar.objectName(), "LibraryActionBar")
            act_lay = win.online_lib_action_bar.layout()
            self.assertEqual(
                _layout_widgets(act_lay),
                [
                    win.online_lib_send_reader_btn,
                    win.online_lib_add_conv_btn,
                    win.online_lib_download_sel_btn,
                    win.online_lib_download_all_btn,
                    win.online_lib_select_undownloaded_btn,
                    win.online_lib_export_html_btn,
                    win.online_lib_clear_checks_btn,
                    win.online_lib_count_lbl,
                ],
            )
            self.assertEqual(win.online_lib_send_reader_btn.objectName(), "AccentButton")
            self.assertEqual(win.online_lib_add_conv_btn.objectName(), "SecondaryButton")
            # Панель действий расположена строго выше таблицы книг
            self.assertLess(win.online_lib_action_bar.y(), win.online_lib_splitter.y())
        finally:
            page.close()
            page.deleteLater()
            self._app.processEvents()

    def test_converter_page_aligns_selection_bar_above_table_and_secondary_buttons(self):
        from PyQt6.QtCore import QObject

        from ui.pages.converter_page import build_converter_page

        class _DummyWin(QObject):
            app_settings = {}

            def __getattr__(self, _name):
                return lambda *a, **kw: None

        win = _DummyWin()
        page = QWidget()
        try:
            build_converter_page(win, page)
            win.selection_action_bar.setVisible(True)
            page.resize(1100, 720)
            page.show()
            self._app.processEvents()

            self.assertEqual(win.btn_convert.objectName(), "AccentButton")
            self.assertEqual(win.btn_sync_device.objectName(), "SecondaryButton")
            self.assertEqual(win.btn_lan_server.objectName(), "SecondaryButton")
            # Контекстная панель действий над выделенными книгами находится строго выше таблицы очереди
            self.assertLess(win.selection_action_bar.y(), win.table.y())
        finally:
            page.close()
            page.deleteLater()
            win.deleteLater()
            self._app.processEvents()


if __name__ == "__main__":
    unittest.main()
