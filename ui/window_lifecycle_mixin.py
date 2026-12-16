"""Миксин жизненного цикла MainWindow: шорткаты, геометрия/сплиттеры, остановка воркеров и фильтры событий."""

from __future__ import annotations

from PyQt6.QtCore import QByteArray, QEvent, Qt
from PyQt6.QtGui import QGuiApplication, QKeySequence, QShortcut
from PyQt6.QtWidgets import QAbstractItemView

from core.fb2_processor import cleanup_session_cleaned_dir
from core.logger import get_logger
from ui.pages import (
    PAGE_CONVERTER_INDEX,
    PAGE_LIBRARY_INDEX,
    PAGE_READER_INDEX,
    PAGE_SETTINGS_INDEX,
    PAGE_STYLES_INDEX,
)
from ui.pages.library_page import LIB_SOURCE_VIEW_ONLINE

logger = get_logger("app")


class MainWindowLifecycleMixin:
    """Миксин жизненного цикла, шорткатов, состояния layout и фильтра событий MainWindow."""

    def _setup_shortcuts(self):
        self._sc_open = QShortcut(QKeySequence.StandardKey.Open, self)
        self._sc_open.activated.connect(self.load_files)
        self._sc_find = QShortcut(QKeySequence.StandardKey.Find, self)
        self._sc_find.activated.connect(self.focus_active_search)
        prefs_seq = QKeySequence(QKeySequence.StandardKey.Preferences)
        if prefs_seq.isEmpty():
            prefs_seq = QKeySequence("Ctrl+,")
        self._sc_preferences = QShortcut(prefs_seq, self)
        self._sc_preferences.activated.connect(lambda: self.switch_page(PAGE_SETTINGS_INDEX))
        self._sc_convert_all = QShortcut(QKeySequence("Ctrl+Return"), self)
        self._sc_convert_all.activated.connect(self.convert_all)
        self._sc_convert_sel = QShortcut(QKeySequence("Ctrl+Shift+Return"), self)
        self._sc_convert_sel.activated.connect(self.convert_selected)

    def focus_active_search(self):
        """Фокусирует поле поиска на текущей активной странице (или переключается на Конвертер)."""
        cur_idx = self.pages.currentIndex() if hasattr(self, "pages") else PAGE_CONVERTER_INDEX
        if cur_idx == PAGE_SETTINGS_INDEX and hasattr(self, "settings_search_edit"):
            self.settings_search_edit.setFocus()
            self.settings_search_edit.selectAll()
            return
        if cur_idx == PAGE_READER_INDEX and hasattr(self, "reader_search_edit"):
            self.reader_search_edit.setFocus()
            self.reader_search_edit.selectAll()
            return
        if cur_idx == PAGE_LIBRARY_INDEX:
            src_stack = getattr(self, "lib_source_stack", None)
            if (
                src_stack is not None
                and src_stack.currentIndex() == LIB_SOURCE_VIEW_ONLINE
                and hasattr(self, "online_lib_search_edit")
            ):
                self.online_lib_search_edit.setFocus()
                self.online_lib_search_edit.selectAll()
                return
            stack = getattr(self, "lib_left_stack", None)
            if stack is not None and stack.currentIndex() == 1 and hasattr(self, "lib_adv_title_edit"):
                self.lib_adv_title_edit.setFocus()
                self.lib_adv_title_edit.selectAll()
                return
            if hasattr(self, "lib_left_filter_edit"):
                self.lib_left_filter_edit.setFocus()
                self.lib_left_filter_edit.selectAll()
                return
        self.focus_table_search()

    @staticmethod
    def _encode_qt_state(raw_bytes) -> str:
        if not raw_bytes:
            return ""
        try:
            return bytes(raw_bytes.toBase64()).decode("ascii")
        except Exception:
            return ""

    @staticmethod
    def _decode_qt_state(encoded) -> QByteArray:
        if not isinstance(encoded, str) or not encoded.strip():
            return QByteArray()
        try:
            return QByteArray.fromBase64(encoded.strip().encode("ascii"))
        except Exception:
            return QByteArray()

    def _save_ui_layout_state(self):
        """Сохраняет геометрию главного окна, сплиттеры Библиотеки и ширины колонок Конвертера."""
        if not isinstance(getattr(self, "app_settings", None), dict):
            return
        try:
            self.app_settings["window_geometry"] = self._encode_qt_state(self.saveGeometry())
        except Exception as e:
            logger.debug("Не удалось сохранить геометрию окна: %s", e)
        table = getattr(self, "table", None)
        if table is not None:
            try:
                self.app_settings["converter_header_state"] = self._encode_qt_state(
                    table.horizontalHeader().saveState()
                )
            except Exception as e:
                logger.debug("Не удалось сохранить состояние колонок таблицы: %s", e)
        for attr, key in (
            ("lib_main_splitter", "library_main_splitter_state"),
            ("lib_right_splitter", "library_right_splitter_state"),
            ("online_lib_splitter", "online_library_splitter_state"),
            ("styles_preview_splitter", "styles_preview_splitter_state"),
            ("reader_splitter", "reader_splitter_state"),
        ):
            sp = getattr(self, attr, None)
            if sp is not None:
                try:
                    self.app_settings[key] = self._encode_qt_state(sp.saveState())
                except Exception as e:
                    logger.debug("Не удалось сохранить состояние сплиттера %s: %s", attr, e)

    def _restore_window_geometry(self):
        """Восстанавливает геометрию главного окна с защитой от отсоединённых мониторов."""
        raw = self._decode_qt_state(self.app_settings.get("window_geometry", ""))
        if raw.isEmpty():
            return
        try:
            if not self.restoreGeometry(raw):
                return
            screens = QGuiApplication.screens()
            if not screens:
                return
            frame = self.frameGeometry()
            if any(scr.availableGeometry().intersects(frame) for scr in screens):
                return
            primary = QGuiApplication.primaryScreen() or screens[0]
            avail = primary.availableGeometry()
            w = min(self.width(), max(self.minimumWidth(), avail.width()))
            h = min(self.height(), max(self.minimumHeight(), avail.height()))
            self.resize(w, h)
            self.move(
                avail.x() + max(0, (avail.width() - w) // 2),
                avail.y() + max(0, (avail.height() - h) // 2),
            )
        except Exception as e:
            logger.debug("Не удалось восстановить геометрию окна: %s", e)

    def _restore_widgets_layout_state(self):
        """Восстанавливает ширины колонок таблицы Конвертера и сплиттеры Библиотеки."""
        table = getattr(self, "table", None)
        if table is not None:
            raw_hdr = self._decode_qt_state(self.app_settings.get("converter_header_state", ""))
            if not raw_hdr.isEmpty():
                try:
                    table.horizontalHeader().restoreState(raw_hdr)
                    if hasattr(self, "set_converter_hidden_columns"):
                        self.set_converter_hidden_columns(
                            self.app_settings.get("converter_hidden_columns", []),
                            save=False,
                        )
                except Exception as e:
                    logger.debug("Не удалось восстановить состояние колонок таблицы: %s", e)
        for attr, key in (
            ("lib_main_splitter", "library_main_splitter_state"),
            ("lib_right_splitter", "library_right_splitter_state"),
            ("online_lib_splitter", "online_library_splitter_state"),
            ("styles_preview_splitter", "styles_preview_splitter_state"),
            ("reader_splitter", "reader_splitter_state"),
        ):
            sp = getattr(self, attr, None)
            if sp is not None:
                raw_sp = self._decode_qt_state(self.app_settings.get(key, ""))
                if not raw_sp.isEmpty():
                    try:
                        sp.restoreState(raw_sp)
                    except Exception as e:
                        logger.debug("Не удалось восстановить состояние сплиттера %s: %s", attr, e)

    def _get_active_workers(self, names=None):
        worker_names = names or (
            "_convert_worker",
            "_import_worker",
            "_inpx_index_worker",
            "_lib_preview_worker",
            "_online_lib_sync_worker",
            "_online_lib_dl_worker",
            "_online_lib_bg_worker",
            "_fbc_worker",
            "_update_worker",
            "_update_dl_worker",
            "_test_email_worker",
            "_sync_test_worker",
            "_ai_test_worker",
            "_ai_voices_worker",
            "_ai_ollama_models_worker",
            "_ai_image_models_worker",
            "_device_sync_worker",
            "_reader_scan_worker",
            "_reader_op_worker",
            "_bg_task_worker",
        )
        active = []
        for attr in worker_names:
            worker = getattr(self, attr, None)
            if worker is not None:
                try:
                    if worker.isRunning():
                        active.append((attr, worker))
                except RuntimeError:
                    pass
        return active

    def _has_blocking_workers(self):
        return bool(
            self._get_active_workers(
                (
                    "_convert_worker",
                    "_import_worker",
                    "_inpx_index_worker",
                    "_online_lib_sync_worker",
                    "_online_lib_dl_worker",
                    "_online_lib_bg_worker",
                    "_test_email_worker",
                    "_device_sync_worker",
                    "_reader_scan_worker",
                    "_reader_op_worker",
                    "_bg_task_worker",
                )
            )
        )

    def _detach_preview_native_view(self):
        browser = getattr(self, "preview_browser", None)
        if browser is not None and hasattr(browser, "_detach_native_view"):
            try:
                browser._detach_native_view()
            except Exception as e:
                logger.debug("Ошибка отключения нативного предпросмотра: %s", e)

    def _stop_background_workers(self, timeout_ms=3000):
        for timer_attr in (
            "_startup_fbc_timer",
            "_startup_update_timer",
            "_startup_migration_timer",
            "_settings_save_timer",
            "_preview_refresh_timer",
            "_custom_css_save_timer",
            "_import_dlg_timer",
            "_inpx_dlg_timer",
            "_bg_progress_timer",
            "_lib_search_timer",
            "_lib_preview_timer",
            "_lib_note_timer",
        ):
            timer = getattr(self, timer_attr, None)
            if timer is not None:
                try:
                    if timer.isActive():
                        timer.stop()
                except RuntimeError:
                    pass

        toast = getattr(self, "_toast_widget", None)
        if toast is not None:
            try:
                toast.stop_timer()
            except RuntimeError:
                pass

        for dlg_attr in (
            "_convert_progress_dlg",
            "_import_progress_dlg",
            "_inpx_progress_dlg",
            "_bg_progress_dlg",
            "_fbc_setup_dlg",
            "_device_sync_dlg",
            "_update_dl_dlg",
        ):
            dlg = getattr(self, dlg_attr, None)
            if dlg is not None:
                try:
                    if hasattr(dlg, "finish_and_close"):
                        dlg.finish_and_close()
                    else:
                        dlg.close()
                except RuntimeError:
                    pass
                setattr(self, dlg_attr, None)

        from core.workers import stop_qthread_safely

        active = self._get_active_workers()
        seen_workers = {w for _, w in active}
        for set_attr, label in (
            ("_lib_preview_workers", "_lib_preview_worker"),
            ("_online_lib_preview_workers", "_online_lib_preview_worker"),
            ("_lib_query_workers", "_lib_query_worker"),
            ("_inspect_workers", "_inspect_worker"),
            ("_book_preview_workers", "_book_preview_worker"),
        ):
            for pw in list(getattr(self, set_attr, ()) or ()):
                if pw not in seen_workers:
                    try:
                        if pw.isRunning():
                            active.append((label, pw))
                            seen_workers.add(pw)
                    except RuntimeError:
                        pass
        for _, worker in active:
            try:
                if hasattr(worker, "cancel"):
                    worker.cancel()
                worker.requestInterruption()
            except RuntimeError:
                pass

        for name, worker in active:
            stop_qthread_safely(worker, timeout_ms=timeout_ms, label=name)

    def closeEvent(self, event):
        if (
            not getattr(self, "_force_quit", False)
            and hasattr(self, "should_minimize_to_tray_on_close")
            and self.should_minimize_to_tray_on_close()
        ):
            event.ignore()
            self.hide_to_tray()
            return
        self._closing = True
        from ui.theme import stop_window_crossfade

        stop_window_crossfade(self)
        self._flush_pending_settings()
        if hasattr(self, "flush_pending_custom_css_save"):
            self.flush_pending_custom_css_save()
        watch_mgr = getattr(self, "watch_manager", None)
        if watch_mgr is not None:
            watch_mgr.stop()
        tray = getattr(self, "_tray_icon", None)
        if tray is not None:
            try:
                tray.hide()
            except RuntimeError:
                pass
        if hasattr(self, "stop_lan_server"):
            self.stop_lan_server()
        if hasattr(self, "stop_reader_monitor"):
            self.stop_reader_monitor()
        self._stop_background_workers()
        if hasattr(self, "flush_library_card_note_save"):
            self.flush_library_card_note_save()
        if hasattr(self, "_flush_online_card_note_save"):
            self._flush_online_card_note_save()
        if hasattr(self, "_close_library_index"):
            self._close_library_index()
        if hasattr(self, "_close_online_catalog_index"):
            self._close_online_catalog_index()
        if hasattr(self, "_close_user_state_store"):
            self._close_user_state_store()
        self._detach_preview_native_view()
        cleanup_session_cleaned_dir()
        self._save_ui_layout_state()
        self.save_app_settings()
        super().closeEvent(event)

    def keyPressEvent(self, event):
        if (
            event.key() == Qt.Key.Key_Escape
            and hasattr(self, "pages")
            and self.pages.currentIndex() == PAGE_STYLES_INDEX
            and getattr(self, "_preview_fullscreen", False)
        ):
            self.set_preview_fullscreen(False)
            event.accept()
            return
        super().keyPressEvent(event)

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape:
            if obj is getattr(self, "search_edit", None):
                self.search_edit.clear()
                if hasattr(self, "status_filter_combo"):
                    idx_all = self.status_filter_combo.findData("all")
                    if idx_all >= 0:
                        self.status_filter_combo.blockSignals(True)
                        self.status_filter_combo.setCurrentIndex(idx_all)
                        self.status_filter_combo.blockSignals(False)
                self.on_status_filter_changed("all")
                return True
            if obj in (
                getattr(self, "settings_search_edit", None),
                getattr(self, "reader_search_edit", None),
                getattr(self, "lib_left_filter_edit", None),
                getattr(self, "online_lib_search_edit", None),
            ):
                obj.clear()
                return True
        if obj is getattr(self, "table", None) and event.type() == QEvent.Type.KeyPress:
            if self.table.state() != QAbstractItemView.State.EditingState:
                if event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
                    active_rows = (
                        self._get_active_visible_rows()
                        if hasattr(self, "_get_active_visible_rows")
                        else sorted({idx.row() for idx in self.table.selectionModel().selectedRows()})
                    )
                    if active_rows:
                        self.remove_book_rows(active_rows)
                        return True
                if event.key() == Qt.Key.Key_Space:
                    sel_rows = (
                        self._get_selected_visible_rows()
                        if hasattr(self, "_get_selected_visible_rows")
                        else sorted({idx.row() for idx in self.table.selectionModel().selectedRows()})
                    )
                    if sel_rows and hasattr(self, "toggle_check_state_for_rows"):
                        self.toggle_check_state_for_rows(sel_rows)
                        return True
                if event.modifiers() & Qt.KeyboardModifier.AltModifier:
                    if event.key() == Qt.Key.Key_Up:
                        self.move_selected_rows(-1)
                        return True
                    if event.key() == Qt.Key.Key_Down:
                        self.move_selected_rows(1)
                        return True
        if obj is getattr(self, "reader_table", None) and event.type() == QEvent.Type.KeyPress:
            if event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
                if not self._is_reader_op_running() and self._get_selected_reader_books():
                    self.delete_selected_reader_books()
                    return True
        return super().eventFilter(obj, event)
