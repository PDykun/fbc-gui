"""Контроллер вкладки локальной библиотеки INPX в стиле freeLib."""

import html
import os
import shutil
import sqlite3
from collections import OrderedDict
from urllib.parse import unquote

from PyQt6.QtCore import QObject, Qt, QTimer
from PyQt6.QtGui import QAction, QColor, QFont, QIcon, QPainter, QPixmap
from PyQt6.QtWidgets import (
    QColorDialog,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QTreeWidgetItem,
    QVBoxLayout,
)

from core.fb2_genres import get_genre_label
from core.fb2_processor import DEFAULT_LIBRARY_METADATA_POLICY, normalize_library_metadata_policy
from core.i18n import tr
from core.inpx_library import InpxLibraryIndex, load_book_preview_details, resolve_book_sources
from core.logger import get_logger
from core.user_state import (
    DEFAULT_SHELF_COLOR,
    UserStateStore,
    make_book_key,
)
from core.workers import BackgroundTaskWorker, FileImportWorker, InpxIndexWorker
from ui.controllers.online_library_controller import OnlineLibraryControllerMixin
from ui.dialogs import (
    ImportProgressDialog,
    ask_themed_text,
    show_themed_confirm,
    show_themed_message,
)
from ui.dialogs.common import apply_themed_dialog_style
from ui.pages import PAGE_CONVERTER_INDEX, PAGE_LIBRARY_INDEX

logger = get_logger("app")

_ROLE_KIND = Qt.ItemDataRole.UserRole + 1
_ROLE_BOOK = Qt.ItemDataRole.UserRole + 2
_ROLE_ENTITY = Qt.ItemDataRole.UserRole + 3
_ROLE_RAW_TITLE = Qt.ItemDataRole.UserRole + 4
_ROLE_RAW_SERIES = Qt.ItemDataRole.UserRole + 5
_ROLE_SERIES_BOOKS = Qt.ItemDataRole.UserRole + 6


def _make_color_dot_icon(color_hex: str, size: int = 12) -> QIcon:
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(color_hex or DEFAULT_SHELF_COLOR))
    painter.drawEllipse(1, 1, size - 2, size - 2)
    painter.end()
    return QIcon(pm)


def _format_book_size(size_bytes):
    try:
        b = int(size_bytes or 0)
    except (TypeError, ValueError):
        b = 0
    if b <= 0:
        return "—"
    if b < 1024:
        return f"{b} B"
    if b < 1024 * 1024:
        return f"{b / 1024:.0f} KB"
    if b < 1024 * 1024 * 1024:
        return f"{b / (1024 * 1024):.1f} MB"
    return f"{b / (1024 * 1024 * 1024):.2f} GB"


def _format_rating_stars(rate):
    try:
        r = max(0, min(5, int(rate or 0)))
    except (TypeError, ValueError):
        r = 0
    if r <= 0:
        return "☆☆☆☆☆"
    return "★" * r + "☆" * (5 - r)


def _format_genres_display(raw_genres):
    if not raw_genres:
        return ""
    parts = [p.strip() for p in str(raw_genres).split(",") if p.strip()]
    return ", ".join(get_genre_label(c, tr) for c in parts)


class LibraryController(OnlineLibraryControllerMixin):
    """Контроллер экрана «Библиотека»: INPX-индекс, навигация freeLib, дерево книг и сетевые библиотеки."""

    def is_library_enabled(self):
        return str(self.app_settings.get("library_enabled", "false")).lower() == "true"

    def _get_library_db_path(self):
        return os.path.join(self.base_dir, "library_cache.sqlite")

    def _get_library_index(self):
        db_path = os.path.abspath(self._get_library_db_path())
        idx = getattr(self, "_lib_index", None)
        if idx is None or idx.db_path != db_path:
            if idx is not None:
                idx.close()
            idx = InpxLibraryIndex(db_path)
            self._lib_index = idx
        return idx

    def _close_library_index(self):
        idx = getattr(self, "_lib_index", None)
        if idx is not None:
            idx.close()
            self._lib_index = None

    # --- Независимое хранилище user_state.db ---

    def _get_default_user_state_db_path(self):
        return os.path.join(getattr(self, "base_dir", "."), "user_state.db")

    def _get_user_state_db_path(self):
        custom = str(getattr(self, "app_settings", {}).get("user_state_db_path", "") or "").strip()
        return os.path.abspath(custom) if custom else os.path.abspath(self._get_default_user_state_db_path())

    def _get_user_state_store(self):
        db_path = self._get_user_state_db_path()
        store = getattr(self, "_user_state_store", None)
        if store is None or store.db_path != db_path:
            if store is not None:
                store.close()
            store = UserStateStore(db_path)
            self._user_state_store = store
        return store

    def _close_user_state_store(self):
        store = getattr(self, "_user_state_store", None)
        if store is not None:
            store.close()
            self._user_state_store = None

    def _get_tracker_status_colors(self):
        tokens = getattr(self, "_current_theme_tokens", None) or {}
        is_dark = getattr(self, "_current_eff_mode", "dark") == "dark"
        text_sec = QColor(tokens.get("text_secondary") or ("#9AA2B1" if is_dark else "#5B6270"))
        dropped = QColor(text_sec)
        dropped.setAlpha(175)
        return {
            "read": text_sec,
            "reading": QColor(tokens.get("accent") or ("#5E9BFF" if is_dark else "#2B6BE6")),
            "want": QColor(tokens.get("status_warn") or ("#E5B567" if is_dark else "#B27316")),
            "dropped": dropped,
        }

    def _update_library_nav_visibility(self):
        enabled = self.is_library_enabled()
        btn = getattr(self, "nav_buttons", {}).get(PAGE_LIBRARY_INDEX)
        if btn is not None:
            btn.setVisible(enabled)
        if not enabled and hasattr(self, "pages") and self.pages.currentIndex() == PAGE_LIBRARY_INDEX:
            self.switch_page(PAGE_CONVERTER_INDEX)

    def on_library_enabled_changed(self, val):
        enabled = str(val or "false").lower() == "true"
        self.app_settings["library_enabled"] = "true" if enabled else "false"
        self.save_app_settings()
        self._update_library_nav_visibility()
        if hasattr(self, "refresh_settings_visibility"):
            self.refresh_settings_visibility()

    def on_library_metadata_policy_changed(self, val):
        self.app_settings["library_metadata_policy"] = normalize_library_metadata_policy(val)
        self.save_app_settings()

    def on_library_page_opened(self):
        self._refresh_online_library_view_on_show()
        self._refresh_library_shelves_filter()
        inpx_path = str(self.app_settings.get("library_inpx_path", "")).strip()
        if hasattr(self, "lib_inpx_path_edit"):
            self.lib_inpx_path_edit.setText(inpx_path)
        if not inpx_path:
            self._set_library_status(tr("library.status_not_configured"))
            self._clear_library_views()
            return
        if not os.path.isfile(inpx_path):
            self._set_library_status(tr("library.status_file_missing", path=inpx_path))
            self._clear_library_views()
            return

        abs_inpx = os.path.abspath(inpx_path)
        index = self._get_library_index()
        if index.needs_reindex(inpx_path):
            self._lib_loaded_inpx_path = None
            self._start_library_indexing(inpx_path)
        else:
            self._refresh_library_status_from_meta(index.get_meta())
            already_loaded = (
                getattr(self, "_lib_loaded_inpx_path", None) == abs_inpx
                and (
                    (hasattr(self, "lib_entity_list") and self.lib_entity_list.count() > 0)
                    or (hasattr(self, "lib_book_tree") and self.lib_book_tree.topLevelItemCount() > 0)
                    or self._get_library_mode() == "search"
                )
            )
            if already_loaded:
                self._refresh_library_reader_highlights()
                self.on_library_selection_changed()
            else:
                self._lib_loaded_inpx_path = abs_inpx
                self._refresh_library_languages()
                self._reload_library_left_list()

    def _set_library_status(self, text):
        if hasattr(self, "lbl_lib_status"):
            self.lbl_lib_status.setText(text)

    def _refresh_library_status_from_meta(self, meta):
        if not meta:
            self._set_library_status(tr("library.status_not_configured"))
            return
        col_name = meta.get("collection_name") or os.path.basename(meta.get("inpx_path", ""))
        total = int(meta.get("total_books") or 0)
        ver = meta.get("version") or ""
        if ver:
            self._set_library_status(tr("library.status_ready_ver", name=col_name, count=total, ver=ver))
        else:
            self._set_library_status(tr("library.status_ready", name=col_name, count=total))

    def _refresh_library_languages(self):
        if not hasattr(self, "lib_lang_combo"):
            return
        cur_data = self.lib_lang_combo.currentData() or "all"
        hide_del = self.chk_lib_hide_deleted.isChecked() if hasattr(self, "chk_lib_hide_deleted") else True
        langs = [c for c in self._get_library_index().list_languages(hide_deleted=hide_del)[:100] if c and len(c) <= 12]
        self.lib_lang_combo.blockSignals(True)
        try:
            self.lib_lang_combo.clear()
            self.lib_lang_combo.addItem(tr("library.lang_all"), "all")
            for code in langs:
                self.lib_lang_combo.addItem(code.upper(), code)
            idx = self.lib_lang_combo.findData(cur_data)
            self.lib_lang_combo.setCurrentIndex(idx if idx >= 0 else 0)
        finally:
            self.lib_lang_combo.blockSignals(False)

    def choose_library_inpx_clicked(self):
        cur_path = str(self.app_settings.get("library_inpx_path", "")).strip()
        start_dir = os.path.dirname(cur_path) if (cur_path and os.path.isdir(os.path.dirname(cur_path))) else os.path.expanduser("~")
        path, _ = QFileDialog.getOpenFileName(
            self,
            tr("library.dlg_select_inpx"),
            start_dir,
            tr("library.filter_inpx"),
        )
        if not path:
            return
        self.app_settings["library_inpx_path"] = path
        self.save_app_settings()
        if hasattr(self, "lib_inpx_path_edit"):
            self.lib_inpx_path_edit.setText(path)
        self._start_library_indexing(path)

    def reindex_library_clicked(self):
        inpx_path = str(self.app_settings.get("library_inpx_path", "")).strip()
        if not inpx_path or not os.path.isfile(inpx_path):
            show_themed_message(self, tr("common.warning"), tr("library.warn_no_inpx"), "warning")
            return
        self._start_library_indexing(inpx_path)

    def _is_library_indexing_running(self):
        worker = getattr(self, "_inpx_index_worker", None)
        if worker is None:
            return False
        try:
            return bool(worker.isRunning())
        except RuntimeError:
            return False

    def _wait_for_library_query_workers(self, timeout_ms=2500):
        """Инвалидирует и дожидается завершения активных фоновых SQLite-запросов перед переиндексацией."""
        for attr in ("_lib_left_req_id", "_lib_books_req_id", "_lib_adv_req_id", "_lib_resolve_req_id"):
            setattr(self, attr, getattr(self, attr, 0) + 1)
        workers = list(getattr(self, "_lib_query_workers", None) or ())
        for worker in workers:
            try:
                if worker.isRunning():
                    worker.wait(int(timeout_ms))
            except RuntimeError:
                pass

    def _start_library_indexing(self, inpx_path):
        if self._is_library_indexing_running():
            return

        # Дожидаемся завершения активных SQLite-запросов и освобождаем кэшированное соединение перед пересборкой
        self._wait_for_library_query_workers()
        self._close_library_index()
        self._set_library_status(tr("library.status_indexing", name=os.path.basename(inpx_path)))
        dlg = ImportProgressDialog(self)
        dlg.setWindowTitle(tr("library.index_progress_title"))
        dlg.lbl_status.setText(tr("library.status_indexing", name=os.path.basename(inpx_path)))
        self._inpx_progress_dlg = dlg

        worker = InpxIndexWorker(self._get_library_db_path(), inpx_path, parent=self)
        self._inpx_index_worker = worker
        worker.progress.connect(dlg.update_progress)
        dlg.cancel_requested.connect(self._cancel_inpx_index_worker)
        worker.finished_index.connect(self._on_inpx_index_finished)
        worker.finished.connect(worker.deleteLater)

        self._inpx_dlg_timer = QTimer(self)
        self._inpx_dlg_timer.setSingleShot(True)
        self._inpx_dlg_timer.timeout.connect(self._show_inpx_progress_dialog)
        self._inpx_dlg_timer.start(220)
        worker.start()

    def _cancel_inpx_index_worker(self):
        worker = getattr(self, "_inpx_index_worker", None)
        if worker is not None:
            try:
                worker.cancel()
            except RuntimeError:
                pass

    def _show_inpx_progress_dialog(self):
        worker = getattr(self, "_inpx_index_worker", None)
        dlg = getattr(self, "_inpx_progress_dlg", None)
        if worker is not None and worker.isRunning() and dlg is not None and not dlg.isVisible():
            dlg.open()

    def _on_inpx_index_finished(self, ok, payload, cancelled):
        self._inpx_index_worker = None
        if getattr(self, "_closing", False):
            return
        timer = getattr(self, "_inpx_dlg_timer", None)
        if timer is not None and timer.isActive():
            timer.stop()
        dlg = getattr(self, "_inpx_progress_dlg", None)
        if dlg is not None:
            self._inpx_progress_dlg = None
            try:
                dlg.finish_and_close()
                dlg.deleteLater()
            except RuntimeError:
                pass

        if cancelled:
            self._set_library_status(tr("library.status_cancelled"))
            return
        if not ok:
            self._set_library_status(tr("library.status_error", e=payload))
            show_themed_message(self, tr("common.error"), tr("library.err_index", e=payload), "error")
            return

        inpx_path = str(self.app_settings.get("library_inpx_path", "")).strip()
        self._lib_loaded_inpx_path = os.path.abspath(inpx_path) if inpx_path else None
        self._refresh_library_status_from_meta(self._get_library_index().get_meta())
        self._refresh_library_languages()
        self._reload_library_left_list()

    # --- Режимы навигации (Авторы / Серии / Жанры / Поиск) и алфавит ---

    def _get_library_mode(self):
        if hasattr(self, "lib_mode_selector"):
            return self.lib_mode_selector.get() or "authors"
        return "authors"

    def _get_library_lang_and_del(self):
        lang = self.lib_lang_combo.currentData() if hasattr(self, "lib_lang_combo") else "all"
        hide_del = self.chk_lib_hide_deleted.isChecked() if hasattr(self, "chk_lib_hide_deleted") else True
        return (lang or "all"), hide_del

    def on_library_mode_changed(self, mode):
        if hasattr(self, "lib_left_stack"):
            self.lib_left_stack.setCurrentIndex(1 if mode == "search" else 0)
        if hasattr(self, "lib_alpha_container"):
            self.lib_alpha_container.setVisible(mode in ("authors", "series"))

        if mode == "search":
            # В режиме «Поиск» правое дерево пустое, пока пользователь не выполнит поиск
            self._clear_library_book_tree()
            self._clear_library_details()
            if hasattr(self, "lbl_lib_results_info"):
                self.lbl_lib_results_info.setText("")
        else:
            self._reload_library_left_list()

    def on_library_alpha_clicked(self, letter):
        self._lib_alpha_prefix = letter
        for ch, btn in getattr(self, "lib_alpha_buttons", {}).items():
            btn.blockSignals(True)
            btn.setChecked(ch == letter)
            btn.blockSignals(False)
        if self._get_library_mode() not in ("authors", "series") and hasattr(self, "lib_mode_selector"):
            self.lib_mode_selector.set("authors")
            self.on_library_mode_changed("authors")
            return
        self._reload_library_left_list()

    def on_library_left_filter_changed(self, _text=None):
        timer = getattr(self, "_lib_search_timer", None)
        if timer is None:
            parent = self if isinstance(self, QObject) else None
            timer = QTimer(parent)
            timer.setSingleShot(True)
            timer.timeout.connect(self._reload_library_left_list)
            self._lib_search_timer = timer
        timer.start(200)

    def on_library_lang_or_del_changed(self):
        if self._get_library_mode() == "search":
            self.run_library_advanced_search()
        else:
            self._reload_library_left_list()

    def _clear_library_views(self):
        self._lib_loaded_inpx_path = None
        if hasattr(self, "lib_entity_list"):
            self.lib_entity_list.clear()
        self._clear_library_book_tree()
        self._clear_library_details()
        if hasattr(self, "lbl_lib_results_info"):
            self.lbl_lib_results_info.setText("")

    def _clear_library_book_tree(self):
        self._lib_updating_tree = True
        try:
            if hasattr(self, "lib_book_tree"):
                self.lib_book_tree.clear()
        finally:
            self._lib_updating_tree = False
        self.on_library_selection_changed()

    def _clear_library_details(self):
        self.flush_library_card_note_save()
        self._lib_current_book = None
        self._lib_preview_req_id = getattr(self, "_lib_preview_req_id", 0) + 1
        self._sync_library_card_tracker(None)
        if hasattr(self, "lib_book_details"):
            self.lib_book_details.clear()
        if hasattr(self, "lib_book_cover"):
            self.lib_book_cover.setPixmap(QPixmap())
            self.lib_book_cover.setText(tr("library.cover_placeholder"))

    def _get_library_tracker_filters(self):
        st = self.lib_status_filter_combo.currentData() if hasattr(self, "lib_status_filter_combo") else "all"
        sh = self.lib_shelf_filter_combo.currentData() if hasattr(self, "lib_shelf_filter_combo") else None
        return (st or "all"), sh

    def _refresh_library_shelves_filter(self):
        if not hasattr(self, "lib_shelf_filter_combo"):
            return
        try:
            shelves = self._get_user_state_store().list_shelves()
        except Exception as e:
            logger.warning("Не удалось загрузить список полок: %s", e)
            shelves = []
        cur_id = self.lib_shelf_filter_combo.currentData()
        self.lib_shelf_filter_combo.blockSignals(True)
        try:
            self.lib_shelf_filter_combo.clear()
            self.lib_shelf_filter_combo.addItem(tr("library.filter_shelf_all"), None)
            for sh in shelves:
                self.lib_shelf_filter_combo.addItem(_make_color_dot_icon(sh.color_hex), sh.name, sh.id)
            idx = self.lib_shelf_filter_combo.findData(cur_id)
            self.lib_shelf_filter_combo.setCurrentIndex(idx if idx >= 0 else 0)
            has_shelves = len(shelves) > 0
            self.lib_shelf_filter_combo.setVisible(has_shelves)
            if hasattr(self, "lbl_lib_shelf_filter"):
                self.lbl_lib_shelf_filter.setVisible(has_shelves)
        finally:
            self.lib_shelf_filter_combo.blockSignals(False)

    def on_library_tracker_filter_changed(self):
        raw_books = getattr(self, "_lib_current_raw_books", None)
        if raw_books is None:
            return
        self._populate_library_book_tree(
            raw_books,
            total=getattr(self, "_lib_current_total", len(raw_books)),
            truncated=getattr(self, "_lib_current_truncated", False),
            _from_filter=True,
        )

    def _run_library_bg_query(self, req_attr, task_fn, on_done):
        """Выполняет потенциально тяжёлый SQLite-запрос в BackgroundTaskWorker с защитой от устаревших ответов."""
        if self._is_library_indexing_running():
            return
        req_id = getattr(self, req_attr, 0) + 1
        setattr(self, req_attr, req_id)
        workers = getattr(self, "_lib_query_workers", None)
        if workers is None:
            workers = set()
            self._lib_query_workers = workers

        parent = self if isinstance(self, QObject) else None
        worker = BackgroundTaskWorker(task_fn, parent=parent)
        workers.add(worker)

        def _handle(res, err, rid=req_id):
            if getattr(self, "_closing", False) or rid != getattr(self, req_attr, 0):
                return
            on_done(res, err)

        def _cleanup(w=worker):
            workers_set = getattr(self, "_lib_query_workers", None)
            if workers_set is not None:
                workers_set.discard(w)
            try:
                w.deleteLater()
            except RuntimeError:
                pass

        worker.finished_task.connect(_handle)
        worker.finished.connect(_cleanup)
        worker.start()

    def _apply_library_left_rows(self, mode, rows, filter_txt):
        if not hasattr(self, "lib_entity_list"):
            return
        self.lib_entity_list.blockSignals(True)
        try:
            self.lib_entity_list.clear()
            if mode == "authors":
                for row in rows:
                    it = QListWidgetItem(f"{row['name']} ({row['count']})")
                    it.setData(_ROLE_ENTITY, ("author", row["id"], row["name"]))
                    self.lib_entity_list.addItem(it)
            elif mode == "series":
                for row in rows:
                    it = QListWidgetItem(f"{row['name']} ({row['count']})")
                    it.setData(_ROLE_ENTITY, ("series", row["name"], row["name"]))
                    self.lib_entity_list.addItem(it)
            elif mode == "genres":
                flt_low = filter_txt.lower()
                items_named = []
                for row in rows:
                    label = get_genre_label(row["code"], tr)
                    if flt_low and flt_low not in label.lower() and flt_low not in row["code"].lower():
                        continue
                    items_named.append((label, row["code"], row["count"]))
                items_named.sort(key=lambda x: x[0].lower())
                for label, code, cnt in items_named:
                    it = QListWidgetItem(f"{label} ({cnt})")
                    it.setData(_ROLE_ENTITY, ("genre", code, label))
                    self.lib_entity_list.addItem(it)
        finally:
            self.lib_entity_list.blockSignals(False)

        if self.lib_entity_list.count() > 0:
            self.lib_entity_list.setCurrentRow(0)
        else:
            self._clear_library_book_tree()
            self._clear_library_details()
            if hasattr(self, "lbl_lib_results_info"):
                self.lbl_lib_results_info.setText(tr("library.results_count", total=0))

    def _reload_library_left_list(self):
        if not hasattr(self, "lib_entity_list"):
            return
        inpx_path = str(self.app_settings.get("library_inpx_path", "")).strip()
        if not inpx_path or not os.path.isfile(self._get_library_db_path()):
            self._clear_library_views()
            return

        mode = self._get_library_mode()
        if mode == "search":
            return

        lang, hide_del = self._get_library_lang_and_del()
        filter_txt = self.lib_left_filter_edit.text().strip() if hasattr(self, "lib_left_filter_edit") else ""
        prefix = getattr(self, "_lib_alpha_prefix", "*")
        prefix_eff = "*" if filter_txt else prefix
        index = self._get_library_index()

        def _fetch():
            if mode == "authors":
                return index.list_authors(prefix=prefix_eff, filter_text=filter_txt, lang=lang, hide_deleted=hide_del)
            if mode == "series":
                return index.list_series(prefix=prefix_eff, filter_text=filter_txt, lang=lang, hide_deleted=hide_del)
            if mode == "genres":
                return index.list_genres(lang=lang, hide_deleted=hide_del)
            return []

        # Быстрый путь (lang == "all"): чтение предвычисленных сводных таблиц (< 2 мс)
        if not lang or lang == "all":
            self._lib_left_req_id = getattr(self, "_lib_left_req_id", 0) + 1
            self._apply_library_left_rows(mode, _fetch(), filter_txt)
            return

        # Путь с фильтром по языку: выполняем JOIN в фоне, чтобы не блокировать UI
        if hasattr(self, "lbl_lib_results_info"):
            self.lbl_lib_results_info.setText(tr("library.details_loading"))

        def _on_done(rows, err):
            if err is not None:
                logger.error("Ошибка загрузки списка библиотеки: %s", err)
                return
            self._apply_library_left_rows(mode, rows or [], filter_txt)

        self._run_library_bg_query("_lib_left_req_id", _fetch, _on_done)

    def on_library_entity_selected(self, current, _previous=None):
        if current is None:
            self._clear_library_book_tree()
            self._clear_library_details()
            return
        payload = current.data(_ROLE_ENTITY)
        if not payload:
            return
        kind, key, _label = payload
        lang, hide_del = self._get_library_lang_and_del()
        index = self._get_library_index()

        if kind == "author":
            books = index.get_books_by_author(key, lang=lang, hide_deleted=hide_del)
            self._populate_library_book_tree(books, total=len(books), truncated=False)
        elif kind == "series":
            books = index.get_books_by_series(key, lang=lang, hide_deleted=hide_del)
            self._populate_library_book_tree(books, total=len(books), truncated=False)
        elif kind == "genre":
            if hasattr(self, "lbl_lib_results_info"):
                self.lbl_lib_results_info.setText(tr("library.details_loading"))

            def _on_done(res, err):
                if err is not None:
                    logger.error("Ошибка загрузки книг жанра: %s", err)
                    return
                res = res or {"items": [], "total": 0, "truncated": False}
                self._populate_library_book_tree(res["items"], total=res["total"], truncated=res["truncated"])

            self._run_library_bg_query(
                "_lib_books_req_id",
                lambda: index.get_books_by_genre(key, lang=lang, hide_deleted=hide_del),
                _on_done,
            )

    def run_library_advanced_search(self):
        if not os.path.isfile(self._get_library_db_path()):
            self._clear_library_book_tree()
            return
        title = self.lib_adv_title_edit.text().strip() if hasattr(self, "lib_adv_title_edit") else ""
        author = self.lib_adv_author_edit.text().strip() if hasattr(self, "lib_adv_author_edit") else ""
        series = self.lib_adv_series_edit.text().strip() if hasattr(self, "lib_adv_series_edit") else ""
        genre = self.lib_adv_genre_edit.text().strip() if hasattr(self, "lib_adv_genre_edit") else ""
        if not (title or author or series or genre):
            self._lib_adv_req_id = getattr(self, "_lib_adv_req_id", 0) + 1
            self._clear_library_book_tree()
            self._clear_library_details()
            if hasattr(self, "lbl_lib_results_info"):
                self.lbl_lib_results_info.setText("")
            return

        lang, hide_del = self._get_library_lang_and_del()
        index = self._get_library_index()
        if hasattr(self, "lbl_lib_results_info"):
            self.lbl_lib_results_info.setText(tr("library.details_loading"))

        def _on_done(res, err):
            if err is not None:
                logger.error("Ошибка расширенного поиска библиотеки: %s", err)
                return
            res = res or {"items": [], "total": 0, "truncated": False}
            self._populate_library_book_tree(res["items"], total=res["total"], truncated=res["truncated"])

        self._run_library_bg_query(
            "_lib_adv_req_id",
            lambda: index.search_advanced(
                title=title,
                author=author,
                series=series,
                genre=genre,
                lang=lang,
                hide_deleted=hide_del,
            ),
            _on_done,
        )

    def clear_library_advanced_search(self):
        for attr in ("lib_adv_title_edit", "lib_adv_author_edit", "lib_adv_series_edit", "lib_adv_genre_edit"):
            ed = getattr(self, attr, None)
            if ed is not None:
                ed.clear()
        self._clear_library_book_tree()
        self._clear_library_details()
        if hasattr(self, "lbl_lib_results_info"):
            self.lbl_lib_results_info.setText("")

    # --- Дерево книг (Автор -> Серия -> Книги) ---

    def _populate_library_book_tree(self, books, *, total=None, truncated=False, _from_filter=False):
        if not hasattr(self, "lib_book_tree"):
            return
        if not _from_filter:
            self._lib_current_raw_books = list(books or [])
            self._lib_current_total = len(self._lib_current_raw_books) if total is None else int(total)
            self._lib_current_truncated = bool(truncated)

        status_flt, shelf_flt = self._get_library_tracker_filters()
        has_tracker_filter = (status_flt != "all") or (shelf_flt is not None)
        store = self._get_user_state_store() if hasattr(self, "_get_user_state_store") else None

        prev_checked_ids = (
            {bk.get("id") for bk in self._collect_checked_books() if bk.get("id") is not None}
            if _from_filter
            else set()
        )
        self._lib_updating_tree = True
        first_book_item = None
        checked_book_items = []
        shown_count = 0
        try:
            self.lib_book_tree.clear()
            bold_font = QFont()
            bold_font.setBold(True)

            # Группировка: Автор -> Серия (или '') -> список всех книг серии (для точного прогресса [read / total])
            by_author = OrderedDict()
            for book in (books or []):
                a_name = (book.get("author") or "").strip() or tr("converter.omnibus_unknown_author")
                s_name = (book.get("series") or "").strip()
                by_author.setdefault(a_name, OrderedDict()).setdefault(s_name, []).append(book)

            for a_name, series_map in by_author.items():
                filtered_series = []
                for s_name, all_s_books in series_map.items():
                    if has_tracker_filter and store is not None:
                        vis_books = [
                            bk for bk in all_s_books
                            if store.matches_filter(bk, status_filter=status_flt, shelf_id=shelf_flt)
                        ]
                    else:
                        vis_books = all_s_books
                    if vis_books:
                        filtered_series.append((s_name, vis_books, all_s_books))
                if not filtered_series:
                    continue

                a_item = QTreeWidgetItem(self.lib_book_tree)
                a_item.setText(0, a_name)
                a_item.setFont(0, bold_font)
                a_item.setFlags(a_item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                a_item.setCheckState(0, Qt.CheckState.Unchecked)
                a_item.setData(0, _ROLE_KIND, "author")

                for s_name, vis_books, all_s_books in filtered_series:
                    parent_node = a_item
                    if s_name:
                        s_item = QTreeWidgetItem(a_item)
                        s_item.setText(0, s_name)
                        s_item.setFont(0, bold_font)
                        s_item.setFlags(s_item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                        s_item.setCheckState(0, Qt.CheckState.Unchecked)
                        s_item.setData(0, _ROLE_KIND, "series")
                        s_item.setData(0, _ROLE_BOOK, all_s_books[0])
                        s_item.setData(0, _ROLE_RAW_SERIES, s_name)
                        s_item.setData(0, _ROLE_SERIES_BOOKS, all_s_books)
                        parent_node = s_item

                    for book in vis_books:
                        b_item = QTreeWidgetItem(parent_node)
                        raw_title = book.get("title") or book.get("file") or ""
                        b_item.setData(0, _ROLE_RAW_TITLE, raw_title)
                        b_item.setText(0, raw_title)
                        b_item.setText(1, book.get("serno") or "")
                        b_item.setText(2, _format_book_size(book.get("size")))
                        b_item.setText(3, _format_rating_stars(book.get("librate")))
                        b_item.setText(4, book.get("date") or "")
                        b_item.setText(5, _format_genres_display(book.get("genres")))
                        b_item.setFlags(b_item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                        is_checked = bool(prev_checked_ids) and (book.get("id") in prev_checked_ids)
                        b_item.setCheckState(
                            0,
                            Qt.CheckState.Checked if is_checked else Qt.CheckState.Unchecked,
                        )
                        b_item.setData(0, _ROLE_KIND, "book")
                        b_item.setData(0, _ROLE_BOOK, book)
                        if is_checked:
                            checked_book_items.append(b_item)
                        shown_count += 1
                        if first_book_item is None:
                            first_book_item = b_item

            for it in checked_book_items:
                self._update_parent_check_state(it)
            self.lib_book_tree.expandAll()
        finally:
            self._lib_updating_tree = False
        self._refresh_library_reader_highlights()

        if hasattr(self, "lbl_lib_results_info"):
            tot_val = shown_count if (has_tracker_filter or total is None) else int(total)
            if truncated and not has_tracker_filter:
                self.lbl_lib_results_info.setText(
                    tr("library.results_truncated", shown=shown_count, total=tot_val)
                )
            else:
                self.lbl_lib_results_info.setText(tr("library.results_count", total=tot_val))

        if first_book_item is not None:
            self.lib_book_tree.setCurrentItem(first_book_item)
        else:
            self._clear_library_details()
        self.on_library_selection_changed()

    def _refresh_library_reader_highlights(self):
        if not hasattr(self, "lib_book_tree"):
            return
        self._lib_updating_tree = True
        try:
            reader_color = self._get_reader_highlight_color() if hasattr(self, "_get_reader_highlight_color") else None
            reader_tip = tr("reader.tooltip_on_reader")
            status_colors = self._get_tracker_status_colors()
            try:
                store = self._get_user_state_store()
            except Exception as e:
                logger.debug("Не удалось открыть user_state_store для подсветки: %s", e)
                store = None

            status_glyphs = {
                "read": "✔",
                "reading": "◉",
                "want": "★",
                "dropped": "⊘",
            }
            status_labels = {
                "read": tr("library.status_read"),
                "reading": tr("library.status_reading"),
                "want": tr("library.status_want"),
                "dropped": tr("library.status_dropped"),
            }

            def _walk(node):
                kind = node.data(0, _ROLE_KIND)
                if kind == "series":
                    raw_series = node.data(0, _ROLE_RAW_SERIES)
                    if raw_series is None:
                        raw_series = node.text(0)
                        node.setData(0, _ROLE_RAW_SERIES, raw_series)
                    s_books = node.data(0, _ROLE_SERIES_BOOKS) or []
                    if store is not None and s_books:
                        read_cnt, marked_cnt, total_cnt = store.compute_series_progress(s_books)
                        if marked_cnt > 0:
                            node.setText(0, f"{raw_series}  [{read_cnt} / {total_cnt}]")
                            node.setToolTip(0, tr("library.tooltip_series_progress", read=read_cnt, total=total_cnt))
                        else:
                            node.setText(0, raw_series)
                            node.setToolTip(0, "")
                    else:
                        node.setText(0, raw_series)
                        node.setToolTip(0, "")
                elif kind == "book":
                    bk = node.data(0, _ROLE_BOOK)
                    raw_title = node.data(0, _ROLE_RAW_TITLE)
                    if raw_title is None:
                        raw_title = node.text(0)
                        node.setData(0, _ROLE_RAW_TITLE, raw_title)
                    on_r = bool(bk) and hasattr(self, "is_library_book_on_reader") and self.is_library_book_on_reader(bk)
                    item = store.get_item(book_row=bk) if (store is not None and bk) else None

                    prefixes = []
                    tips = []
                    if on_r:
                        prefixes.append("✓")
                        tips.append(reader_tip)
                    if item is not None:
                        glyph = status_glyphs.get(item.status, "")
                        if item.status == "reading" and item.progress_pct > 0:
                            prefixes.append(f"{glyph} {item.progress_pct}%")
                            tips.append(f"{status_labels.get(item.status, item.status)} ({item.progress_pct}%)")
                        elif glyph:
                            prefixes.append(glyph)
                            tips.append(status_labels.get(item.status, item.status))

                    display_title = f"{' '.join(prefixes)} {raw_title}" if prefixes else raw_title
                    node.setText(0, display_title)
                    node.setToolTip(0, "  •  ".join(tips))

                    # Цвет строки: приоритет у изумрудной подсветки «На ридере», если статус не задан;
                    # при статусе read приглушаем всю строку для контраста с непрочитанными.
                    if on_r and item is None:
                        if reader_color is not None:
                            node.setForeground(0, reader_color)
                        for col in range(1, self.lib_book_tree.columnCount()):
                            node.setData(col, Qt.ItemDataRole.ForegroundRole, None)
                    elif item is not None:
                        st_col = status_colors.get(item.status)
                        if on_r and reader_color is not None and item.status != "read":
                            node.setForeground(0, reader_color)
                        elif st_col is not None:
                            node.setForeground(0, st_col)
                        else:
                            node.setData(0, Qt.ItemDataRole.ForegroundRole, None)
                        if item.status == "read" and st_col is not None:
                            for col in range(1, self.lib_book_tree.columnCount()):
                                node.setForeground(col, st_col)
                        else:
                            for col in range(1, self.lib_book_tree.columnCount()):
                                node.setData(col, Qt.ItemDataRole.ForegroundRole, None)
                    else:
                        for col in range(self.lib_book_tree.columnCount()):
                            node.setData(col, Qt.ItemDataRole.ForegroundRole, None)
                for i in range(node.childCount()):
                    _walk(node.child(i))

            root = self.lib_book_tree.invisibleRootItem()
            for i in range(root.childCount()):
                _walk(root.child(i))
        finally:
            self._lib_updating_tree = False

    def _set_subtree_check_state(self, item, state):
        for i in range(item.childCount()):
            child = item.child(i)
            child.setCheckState(0, state)
            self._set_subtree_check_state(child, state)

    def _update_parent_check_state(self, item):
        parent = item.parent()
        if parent is None:
            return
        checked = 0
        unchecked = 0
        for i in range(parent.childCount()):
            st = parent.child(i).checkState(0)
            if st == Qt.CheckState.Checked:
                checked += 1
            elif st == Qt.CheckState.Unchecked:
                unchecked += 1
        if checked == parent.childCount():
            parent.setCheckState(0, Qt.CheckState.Checked)
        elif unchecked == parent.childCount():
            parent.setCheckState(0, Qt.CheckState.Unchecked)
        else:
            parent.setCheckState(0, Qt.CheckState.PartiallyChecked)
        self._update_parent_check_state(parent)

    def on_library_tree_item_changed(self, item, column):
        if getattr(self, "_lib_updating_tree", False) or column != 0 or item is None:
            return
        self._lib_updating_tree = True
        try:
            state = item.checkState(0)
            if state != Qt.CheckState.PartiallyChecked and item.childCount() > 0:
                self._set_subtree_check_state(item, state)
            self._update_parent_check_state(item)
        finally:
            self._lib_updating_tree = False
        self.on_library_selection_changed()

    def _collect_checked_books(self):
        if not hasattr(self, "lib_book_tree"):
            return []
        books = []
        seen_ids = set()

        def _walk(node):
            if node.data(0, _ROLE_KIND) == "book" and node.checkState(0) == Qt.CheckState.Checked:
                bk = node.data(0, _ROLE_BOOK)
                if bk and bk.get("id") not in seen_ids:
                    seen_ids.add(bk.get("id"))
                    books.append(bk)
            for i in range(node.childCount()):
                _walk(node.child(i))

        root = self.lib_book_tree.invisibleRootItem()
        for i in range(root.childCount()):
            _walk(root.child(i))
        return books

    def _collect_books_from_item(self, item):
        books = []
        seen_ids = set()

        def _walk(node):
            if node.data(0, _ROLE_KIND) == "book":
                bk = node.data(0, _ROLE_BOOK)
                if bk and bk.get("id") not in seen_ids:
                    seen_ids.add(bk.get("id"))
                    books.append(bk)
            for i in range(node.childCount()):
                _walk(node.child(i))

        if item is not None:
            _walk(item)
        return books

    def _get_target_library_books(self):
        """Возвращает отмеченные чекбоксами книги; если ничего не отмечено — выделенные строки дерева."""
        checked = self._collect_checked_books()
        if checked:
            return checked
        if not hasattr(self, "lib_book_tree"):
            return []
        books = []
        seen_ids = set()
        for item in self.lib_book_tree.selectedItems():
            for bk in self._collect_books_from_item(item):
                if bk.get("id") not in seen_ids:
                    seen_ids.add(bk.get("id"))
                    books.append(bk)
        return books

    def _update_library_nav_badge(self, count=None):
        btn = getattr(self, "nav_buttons", {}).get(PAGE_LIBRARY_INDEX)
        if btn is None or not hasattr(btn, "set_badge_count"):
            return
        cnt = len(self._collect_checked_books()) if count is None else max(0, int(count or 0))
        btn.set_badge_count(cnt)

    def clear_library_checked_books(self):
        """Снимает все чекбоксы в дереве книг Библиотеки и обновляет счётчики."""
        if not hasattr(self, "lib_book_tree"):
            return
        self._lib_updating_tree = True
        try:
            root = self.lib_book_tree.invisibleRootItem()
            for i in range(root.childCount()):
                node = root.child(i)
                node.setCheckState(0, Qt.CheckState.Unchecked)
                self._set_subtree_check_state(node, Qt.CheckState.Unchecked)
        finally:
            self._lib_updating_tree = False
        self.on_library_selection_changed()

    def on_library_selection_changed(self):
        checked_cnt = len(self._collect_checked_books())
        self._update_library_nav_badge(checked_cnt)
        if hasattr(self, "btn_lib_clear_checks"):
            self.btn_lib_clear_checks.setVisible(checked_cnt > 0)
            self.btn_lib_clear_checks.setText(tr("library.btn_clear_checks"))
            if hasattr(self.btn_lib_clear_checks, "set_badge_count"):
                self.btn_lib_clear_checks.set_badge_count(checked_cnt)
        has_add = hasattr(self, "btn_lib_add_to_converter")
        has_send = hasattr(self, "btn_lib_send_to_reader")
        if not has_add and not has_send:
            return
        cnt = len(self._get_target_library_books())
        if has_add:
            self.btn_lib_add_to_converter.setEnabled(cnt > 0)
            self.btn_lib_add_to_converter.setText(tr("library.btn_add_to_converter_empty"))
            if hasattr(self.btn_lib_add_to_converter, "set_badge_count"):
                self.btn_lib_add_to_converter.set_badge_count(cnt)
        if has_send:
            self.btn_lib_send_to_reader.setEnabled(cnt > 0)
            self.btn_lib_send_to_reader.setText(tr("library.btn_send_to_reader_empty"))
            if hasattr(self.btn_lib_send_to_reader, "set_badge_count"):
                self.btn_lib_send_to_reader.set_badge_count(cnt)

    # --- Нижняя карточка описания книги и обложки ---

    def on_library_tree_current_changed(self, current, _previous=None):
        self.flush_library_card_note_save()
        if current is None or current.data(0, _ROLE_KIND) != "book":
            self._lib_current_book = None
            self._sync_library_card_tracker(None)
            return
        book = current.data(0, _ROLE_BOOK)
        if not book:
            self._lib_current_book = None
            self._sync_library_card_tracker(None)
            return
        self._lib_current_book = book
        self._sync_library_card_tracker(book)
        try:
            self._render_book_details_html(book, details=None)
            self._schedule_book_details_load(book)
        except Exception as e:
            logger.error("Ошибка отображения карточки книги: %s", e)

    def _sync_library_card_tracker(self, book):
        if not hasattr(self, "lib_tracker_bar"):
            return
        self._lib_syncing_card = True
        try:
            if not book:
                self.lib_tracker_bar.setEnabled(False)
                if hasattr(self, "lib_tracker_status_combo"):
                    self.lib_tracker_status_combo.setCurrentIndex(0)
                if hasattr(self, "lib_tracker_rating"):
                    self.lib_tracker_rating.set_rating(None, emit=False)
                if hasattr(self, "btn_lib_tracker_shelves"):
                    self.btn_lib_tracker_shelves.setText(tr("library.btn_shelves"))
                    if hasattr(self.btn_lib_tracker_shelves, "set_badge_count"):
                        self.btn_lib_tracker_shelves.set_badge_count(0)
                if hasattr(self, "lib_tracker_note_edit"):
                    self.lib_tracker_note_edit.clear()
                return

            self.lib_tracker_bar.setEnabled(True)
            store = self._get_user_state_store()
            item = store.get_item(book_row=book)
            bk_key = item.book_key if item is not None else make_book_key(book)
            shelf_ids = store.get_book_shelf_ids(bk_key)

            if hasattr(self, "lib_tracker_status_combo"):
                st_val = item.status if item is not None else ""
                idx = self.lib_tracker_status_combo.findData(st_val)
                self.lib_tracker_status_combo.setCurrentIndex(idx if idx >= 0 else 0)
            if hasattr(self, "lib_tracker_rating"):
                self.lib_tracker_rating.set_rating(item.rating if item is not None else None, emit=False)
            if hasattr(self, "btn_lib_tracker_shelves"):
                self.btn_lib_tracker_shelves.setText(tr("library.btn_shelves"))
                if hasattr(self.btn_lib_tracker_shelves, "set_badge_count"):
                    self.btn_lib_tracker_shelves.set_badge_count(len(shelf_ids))
            if hasattr(self, "lib_tracker_note_edit"):
                self.lib_tracker_note_edit.setText(item.user_note if item is not None else "")
        finally:
            self._lib_syncing_card = False

    def _after_library_state_mutated(self, *, recheck_filter=True):
        st_flt, sh_flt = self._get_library_tracker_filters()
        if recheck_filter and (st_flt != "all" or sh_flt is not None):
            self.on_library_tracker_filter_changed()
        else:
            self._refresh_library_reader_highlights()
        cur_book = getattr(self, "_lib_current_book", None)
        if cur_book is not None:
            self._sync_library_card_tracker(cur_book)

    def on_library_card_status_changed(self):
        if getattr(self, "_lib_syncing_card", False):
            return
        book = getattr(self, "_lib_current_book", None)
        if not book or not hasattr(self, "lib_tracker_status_combo"):
            return
        val = self.lib_tracker_status_combo.currentData() or ""
        store = self._get_user_state_store()
        if val:
            store.set_status(book, val)
        else:
            store.clear_status(book)
        self._after_library_state_mutated(recheck_filter=True)

    def on_library_card_rating_changed(self, rating):
        if getattr(self, "_lib_syncing_card", False):
            return
        book = getattr(self, "_lib_current_book", None)
        if not book:
            return
        self._get_user_state_store().set_rating(book, rating)
        self._after_library_state_mutated(recheck_filter=True)

    def on_library_card_note_edited(self, _text=None):
        if getattr(self, "_lib_syncing_card", False):
            return
        book = getattr(self, "_lib_current_book", None)
        if not book:
            return
        self._lib_dirty_note_book = dict(book)
        timer = getattr(self, "_lib_note_timer", None)
        if timer is None:
            parent = self if isinstance(self, QObject) else None
            timer = QTimer(parent)
            timer.setSingleShot(True)
            timer.timeout.connect(self.flush_library_card_note_save)
            self._lib_note_timer = timer
        timer.start(450)

    def flush_library_card_note_save(self):
        timer = getattr(self, "_lib_note_timer", None)
        if timer is not None and timer.isActive():
            timer.stop()
        book = getattr(self, "_lib_dirty_note_book", None)
        if not book or not hasattr(self, "lib_tracker_note_edit"):
            return
        self._lib_dirty_note_book = None
        note_text = self.lib_tracker_note_edit.text()
        self._get_user_state_store().set_note(book, note_text)
        self._after_library_state_mutated(recheck_filter=False)

    def _prompt_create_new_shelf(self):
        name, ok = ask_themed_text(self, tr("library.dlg_new_shelf_title"), tr("library.dlg_new_shelf_prompt"), "")
        if not ok:
            return None
        clean = (name or "").strip()
        if not clean:
            return None
        try:
            shelf = self._get_user_state_store().create_shelf(clean)
        except sqlite3.IntegrityError:
            show_themed_message(self, tr("common.warning"), tr("library.err_shelf_exists", name=clean), "warning")
            return None
        self._refresh_library_shelves_filter()
        return shelf

    def on_library_card_shelves_clicked(self):
        book = getattr(self, "_lib_current_book", None)
        if not book or not hasattr(self, "btn_lib_tracker_shelves"):
            return
        store = self._get_user_state_store()
        shelves = store.list_shelves()
        bk_key = make_book_key(book)
        cur_ids = store.get_book_shelf_ids(bk_key)

        menu = QMenu(self)
        shelf_actions = {}
        for sh in shelves:
            act = QAction(_make_color_dot_icon(sh.color_hex), sh.name, menu)
            act.setCheckable(True)
            act.setChecked(sh.id in cur_ids)
            menu.addAction(act)
            shelf_actions[act] = sh
        if shelves:
            menu.addSeparator()
        act_new = menu.addAction(tr("library.menu_new_shelf"))

        chosen = menu.exec(self.btn_lib_tracker_shelves.mapToGlobal(self.btn_lib_tracker_shelves.rect().bottomLeft()))
        if chosen is None:
            return
        if chosen == act_new:
            new_sh = self._prompt_create_new_shelf()
            if new_sh is not None:
                store.set_book_shelf(bk_key, new_sh.id, True)
                self._after_library_state_mutated(recheck_filter=True)
        elif chosen in shelf_actions:
            sh = shelf_actions[chosen]
            store.set_book_shelf(bk_key, sh.id, chosen.isChecked())
            self._after_library_state_mutated(recheck_filter=True)

    def _render_book_details_html(self, book, details=None):
        if not hasattr(self, "lib_book_details"):
            return
        self._lib_current_book_details = details
        tokens = getattr(self, "_current_theme_tokens", None) or {}
        is_dark = getattr(self, "_current_eff_mode", "dark") == "dark"
        link_color = html.escape(tokens.get("accent") or ("#5E9BFF" if is_dark else "#2B6BE6"), quote=True)
        title = html.escape(book.get("title") or book.get("file") or "")
        authors_raw = [a.strip() for a in str(book.get("author") or "").split(",") if a.strip()]
        authors_html = "; ".join(
            f'<a href="author:{html.escape(a, quote=True)}" style="color:{link_color};text-decoration:none;">{html.escape(a)}</a>'
            for a in authors_raw
        ) or "—"

        genres_raw = [g.strip() for g in str(book.get("genres") or "").split(",") if g.strip()]
        genres_html = "; ".join(
            f'<a href="genre:{html.escape(g, quote=True)}" style="color:{link_color};text-decoration:none;">{html.escape(get_genre_label(g, tr))}</a>'
            for g in genres_raw
        ) or "—"

        ser = (book.get("series") or "").strip()
        serno = (book.get("serno") or "").strip()
        if ser:
            ser_label = f"{ser} #{serno}" if serno else ser
            series_html = f'<a href="series:{html.escape(ser, quote=True)}" style="color:{link_color};text-decoration:none;">{html.escape(ser_label)}</a>'
        else:
            series_html = "—"

        if details is None:
            anno_html = f'<p style="opacity:0.65;">{html.escape(tr("library.details_loading"))}</p>'
        elif details.get("annotation"):
            paras = [html.escape(p.strip()) for p in details["annotation"].splitlines() if p.strip()]
            anno_html = "".join(f"<p style='margin:6px 0;line-height:1.45;'>{p}</p>" for p in paras)
        else:
            anno_html = f'<p style="opacity:0.6;">{html.escape(tr("library.details_no_annotation"))}</p>'

        file_path_str = ""
        archive_size_str = ""
        if details and details.get("found"):
            file_path_str = details.get("path") or ""
            if details.get("archive_size"):
                archive_size_str = _format_book_size(details["archive_size"])
        else:
            file_path_str = book.get("folder") or (f"{book.get('inp_name')}.zip" if book.get("inp_name") else "")

        fname = f"{book.get('file') or ''}.{book.get('ext') or 'fb2'}"
        date_str = book.get("date") or "—"
        size_str = _format_book_size(book.get("size"))

        footer_lines = [
            f"<b>{html.escape(tr('library.detail_path'))}</b> {html.escape(file_path_str or '—')}",
            f"<b>{html.escape(tr('library.detail_filename'))}</b> {html.escape(fname)} ({html.escape(size_str)})",
        ]
        if archive_size_str:
            footer_lines.append(f"<b>{html.escape(tr('library.detail_archive_size'))}</b> {html.escape(archive_size_str)}")
        footer_lines.append(f"<b>{html.escape(tr('library.detail_date'))}</b> {html.escape(date_str)}")

        doc_html = (
            f"<h2 style='margin:0 0 8px 0;font-size:18px;'>{title}</h2>"
            f"<div style='margin-bottom:8px;line-height:1.45;'>"
            f"<b>{html.escape(tr('library.detail_author'))}</b> {authors_html}<br>"
            f"<b>{html.escape(tr('library.detail_genre'))}</b> {genres_html}<br>"
            f"<b>{html.escape(tr('library.detail_series'))}</b> {series_html}"
            f"</div>"
            f"{anno_html}"
            f"<div style='margin-top:10px;padding:8px 10px;border-radius:6px;"
            f"background:rgba(127,127,127,0.14);font-size:12px;line-height:1.45;'>"
            f"{'<br>'.join(footer_lines)}"
            f"</div>"
        )
        self.lib_book_details.setHtml(doc_html)

    def _schedule_book_details_load(self, book):
        self._lib_pending_preview_book = dict(book)
        if hasattr(self, "lib_book_cover"):
            self.lib_book_cover.setPixmap(QPixmap())
            self.lib_book_cover.setText(tr("library.cover_loading"))
        timer = getattr(self, "_lib_preview_timer", None)
        if timer is None:
            parent = self if isinstance(self, QObject) else None
            timer = QTimer(parent)
            timer.setSingleShot(True)
            timer.timeout.connect(self._flush_book_details_load)
            self._lib_preview_timer = timer
        timer.start(120)

    def _flush_book_details_load(self):
        book = getattr(self, "_lib_pending_preview_book", None)
        if book and not getattr(self, "_closing", False):
            self._load_book_details_async(book)

    def _load_book_details_async(self, book):
        inpx_path = str(self.app_settings.get("library_inpx_path", "")).strip()
        req_id = getattr(self, "_lib_preview_req_id", 0) + 1
        self._lib_preview_req_id = req_id

        if not inpx_path or not os.path.isfile(inpx_path):
            self._apply_book_preview_result(req_id, book, {"found": False})
            return

        workers = getattr(self, "_lib_preview_workers", None)
        if workers is None:
            workers = set()
            self._lib_preview_workers = workers

        worker = BackgroundTaskWorker(lambda p=inpx_path, b=dict(book): load_book_preview_details(p, b), parent=self)
        workers.add(worker)
        self._lib_preview_worker = worker
        worker.finished_task.connect(
            lambda res, err, rid=req_id, bk=book: self._apply_book_preview_result(rid, bk, res if err is None else {"found": False})
        )
        def _cleanup_worker(w=worker):
            workers_set = getattr(self, "_lib_preview_workers", None)
            if workers_set is not None:
                workers_set.discard(w)
            if getattr(self, "_lib_preview_worker", None) is w:
                self._lib_preview_worker = None
            try:
                w.deleteLater()
            except RuntimeError:
                pass
        worker.finished.connect(_cleanup_worker)
        worker.start()

    def _apply_book_preview_result(self, req_id, book, details):
        if getattr(self, "_closing", False) or req_id != getattr(self, "_lib_preview_req_id", 0):
            return
        try:
            self._render_book_details_html(book, details=details or {"found": False})
            if not hasattr(self, "lib_book_cover"):
                return
            cover_bytes = (details or {}).get("cover_bytes")
            if cover_bytes:
                pm = QPixmap()
                if pm.loadFromData(cover_bytes):
                    target_w = max(140, self.lib_book_cover.width() - 8)
                    target_h = max(180, self.lib_book_cover.height() - 8)
                    self.lib_book_cover.setPixmap(
                        pm.scaled(target_w, target_h, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
                    )
                    self.lib_book_cover.setText("")
                    return
            self.lib_book_cover.setPixmap(QPixmap())
            self.lib_book_cover.setText(tr("library.cover_missing"))
        except Exception as e:
            logger.error("Ошибка обновления карточки предпросмотра книги: %s", e)

    def on_library_detail_link_clicked(self, url):
        scheme = url.scheme()
        val = unquote(url.path() or "")
        if not val:
            return
        if scheme == "author":
            self._jump_to_library_entity("authors", val)
        elif scheme == "series":
            self._jump_to_library_entity("series", val)
        elif scheme == "genre":
            self._jump_to_library_entity("genres", get_genre_label(val, tr))

    def _jump_to_library_entity(self, mode, filter_value):
        if hasattr(self, "lib_mode_selector"):
            self.lib_mode_selector.set(mode)
        if hasattr(self, "lib_left_stack"):
            self.lib_left_stack.setCurrentIndex(0)
        if hasattr(self, "lib_alpha_container"):
            self.lib_alpha_container.setVisible(mode in ("authors", "series"))
        if hasattr(self, "lib_left_filter_edit"):
            self.lib_left_filter_edit.blockSignals(True)
            self.lib_left_filter_edit.setText(filter_value)
            self.lib_left_filter_edit.blockSignals(False)
        self._reload_library_left_list()

    # --- Контекстное меню и передача книг в конвертер ---

    def on_library_tree_double_clicked(self, item, _column):
        if item is not None and item.data(0, _ROLE_KIND) == "book":
            book = item.data(0, _ROLE_BOOK)
            if book:
                self._send_library_books_to_converter([book])

    def on_library_tree_context_menu(self, pos):
        item = self.lib_book_tree.itemAt(pos)
        if item is None:
            return
        item_kind = item.data(0, _ROLE_KIND)
        clicked_books = self._collect_books_from_item(item)
        target_books = self._get_target_library_books()
        books_to_add = target_books if len(target_books) > len(clicked_books) else clicked_books
        if not books_to_add:
            return

        ref_book = item.data(0, _ROLE_BOOK) if item_kind in ("book", "series") else books_to_add[0]
        series_name = ((ref_book or {}).get("series") or "").strip()
        store = self._get_user_state_store()

        menu = QMenu(self)
        if len(books_to_add) == 1:
            act_add = menu.addAction(tr("library.ctx_add_one"))
            act_reader = menu.addAction(tr("library.ctx_send_to_reader_one"))
        else:
            act_add = menu.addAction(tr("library.ctx_add_multi", count=len(books_to_add)))
            act_reader = menu.addAction(tr("library.ctx_send_to_reader_multi", count=len(books_to_add)))

        menu.addSeparator()

        # Подменю «Статус чтения»
        status_menu = menu.addMenu(tr("library.ctx_status_menu"))
        status_actions = {}
        cur_status = None
        if len(books_to_add) == 1:
            cur_it = store.get_item(book_row=books_to_add[0])
            cur_status = cur_it.status if cur_it is not None else ""
        for label_key, st_val in (
            ("library.status_want", "want"),
            ("library.status_reading", "reading"),
            ("library.status_read", "read"),
            ("library.status_dropped", "dropped"),
            ("library.status_none", ""),
        ):
            act = status_menu.addAction(tr(label_key))
            if cur_status is not None:
                act.setCheckable(True)
                act.setChecked(cur_status == st_val)
            status_actions[act] = st_val

        # Подменю «Полки»
        shelves_menu = menu.addMenu(tr("library.ctx_shelves_menu"))
        shelf_actions = {}
        shelves = store.list_shelves()
        single_shelf_ids = store.get_book_shelf_ids(book_row=books_to_add[0]) if len(books_to_add) == 1 else set()
        for sh in shelves:
            act = QAction(_make_color_dot_icon(sh.color_hex), sh.name, shelves_menu)
            act.setCheckable(True)
            if len(books_to_add) == 1:
                act.setChecked(sh.id in single_shelf_ids)
            else:
                all_have = all(sh.id in store.get_book_shelf_ids(book_row=bk) for bk in books_to_add)
                act.setChecked(all_have)
            shelves_menu.addAction(act)
            shelf_actions[act] = sh
        if shelves:
            shelves_menu.addSeparator()
        act_new_shelf = shelves_menu.addAction(tr("library.menu_new_shelf"))

        act_series = None
        act_series_unread = None
        act_series_mark_read = None
        act_series_clear = None
        if series_name:
            menu.addSeparator()
            act_series = menu.addAction(tr("library.ctx_add_series", series=series_name))
            act_series_unread = menu.addAction(tr("library.ctx_series_add_unread"))
            act_series_mark_read = menu.addAction(tr("library.ctx_series_mark_read"))
            act_series_clear = menu.addAction(tr("library.ctx_series_clear_status"))

        chosen = menu.exec(self.lib_book_tree.viewport().mapToGlobal(pos))
        if chosen is None:
            return
        if chosen == act_add:
            self._send_library_books_to_converter(books_to_add)
        elif chosen == act_reader:
            self._send_library_books_to_reader(books_to_add)
        elif chosen in status_actions:
            new_st = status_actions[chosen]
            store.set_status_bulk(books_to_add, new_st or None)
            self._after_library_state_mutated(recheck_filter=True)
        elif chosen == act_new_shelf:
            new_sh = self._prompt_create_new_shelf()
            if new_sh is not None:
                for bk in books_to_add:
                    store.set_book_shelf(bk, new_sh.id, True)
                self._after_library_state_mutated(recheck_filter=True)
        elif chosen in shelf_actions:
            sh = shelf_actions[chosen]
            present = chosen.isChecked()
            for bk in books_to_add:
                store.set_book_shelf(bk, sh.id, present)
            self._after_library_state_mutated(recheck_filter=True)
        elif act_series is not None and chosen == act_series:
            self.add_library_series_to_converter(ref_book)
        elif act_series_unread is not None and chosen == act_series_unread:
            self.add_unread_library_series_to_converter(ref_book)
        elif act_series_mark_read is not None and chosen == act_series_mark_read:
            self.mark_library_series_status(ref_book, "read")
        elif act_series_clear is not None and chosen == act_series_clear:
            self.mark_library_series_status(ref_book, None)

    def _get_series_books_for_row(self, book_row):
        series_name = str((book_row or {}).get("series") or "").strip()
        if not series_name:
            return []
        hide_del = self.chk_lib_hide_deleted.isChecked() if hasattr(self, "chk_lib_hide_deleted") else True
        return self._get_library_index().get_series_books(
            series_name,
            author_hint=book_row.get("author") or "",
            hide_deleted=hide_del,
        )

    def add_unread_library_series_to_converter(self, book_row):
        series_name = str((book_row or {}).get("series") or "").strip()
        series_books = self._get_series_books_for_row(book_row)
        if not series_books:
            return
        unread = self._get_user_state_store().filter_unread_books(series_books)
        if not unread:
            show_themed_message(self, tr("common.info"), tr("library.msg_series_no_unread", series=series_name), "info")
            return
        self._send_library_books_to_converter(unread)

    def mark_library_series_status(self, book_row, status):
        series_name = str((book_row or {}).get("series") or "").strip()
        series_books = self._get_series_books_for_row(book_row)
        if not series_books:
            return
        if status == "read" and len(series_books) > 20:
            if not show_themed_confirm(
                self,
                tr("common.warning"),
                tr("library.confirm_series_mark_read", series=series_name, count=len(series_books)),
            ):
                return
        self._get_user_state_store().set_status_bulk(series_books, status)
        self._after_library_state_mutated(recheck_filter=True)

    def _send_library_books_to_reader(self, book_rows):
        """Загружает метаданные выбранных книг из INPX, конвертирует и отправляет на ридер выбранным в настройках способом."""
        if self._has_blocking_workers():
            show_themed_message(self, tr("common.warning"), tr("common.busy_workers_warning"), "warning")
            return
        inpx_path = str(self.app_settings.get("library_inpx_path", "")).strip()
        if not inpx_path or not os.path.isfile(inpx_path):
            show_themed_message(self, tr("common.warning"), tr("library.warn_no_inpx"), "warning")
            return
        rows = list(book_rows or [])
        if len(rows) > 1:
            if hasattr(self, "lbl_lib_results_info"):
                self.lbl_lib_results_info.setText(tr("library.details_loading"))
            self._run_library_bg_query(
                "_lib_resolve_req_id",
                lambda p=inpx_path, b=rows: resolve_book_sources(p, b),
                lambda res, err: self._start_library_books_to_reader(*(res or ([], []))) if err is None else logger.error("Ошибка поиска файлов библиотеки: %s", err),
            )
            return
        resolved, missing = resolve_book_sources(inpx_path, rows)
        self._start_library_books_to_reader(resolved, missing)

    def _start_library_books_to_reader(self, resolved, missing):
        if self._has_blocking_workers():
            show_themed_message(self, tr("common.warning"), tr("common.busy_workers_warning"), "warning")
            return
        if not resolved:
            show_themed_message(
                self,
                tr("common.warning"),
                tr("library.err_files_not_found", count=len(missing)),
                "warning",
            )
            return

        self._import_progress_dlg = ImportProgressDialog(self)
        worker = FileImportWorker(
            [],
            set(),
            parent=self,
            explicit_entries=resolved,
            library_metadata_policy=getattr(self, "app_settings", {}).get(
                "library_metadata_policy", DEFAULT_LIBRARY_METADATA_POLICY
            ),
        )
        self._import_worker = worker
        worker.progress.connect(self._import_progress_dlg.update_progress)
        self._import_progress_dlg.cancel_requested.connect(self._cancel_import_worker)

        def _on_loaded(imported_items, cancelled, skipped_items=None):
            self._import_worker = None
            if getattr(self, "_closing", False):
                return
            timer = getattr(self, "_import_dlg_timer", None)
            if timer is not None and timer.isActive():
                timer.stop()
            dlg = getattr(self, "_import_progress_dlg", None)
            if dlg is not None:
                self._import_progress_dlg = None
                try:
                    dlg.finish_and_close()
                    dlg.deleteLater()
                except RuntimeError:
                    pass
            skipped = list(skipped_items or [])
            if skipped and not cancelled:
                max_shown = 10
                lines = [tr("converter.msg_import_skipped_header", count=len(skipped)), ""]
                for item in skipped[:max_shown]:
                    name = (item.get("name") if isinstance(item, dict) else str(item)) or "?"
                    reason_code = item.get("reason") if isinstance(item, dict) else "parse_error"
                    reason_label = (
                        tr("converter.import_reason_drm")
                        if reason_code == "drm"
                        else tr("converter.import_reason_error")
                    )
                    lines.append(f"• {name} — {reason_label}")
                if len(skipped) > max_shown:
                    lines.append(tr("converter.msg_import_skipped_more", count=len(skipped) - max_shown))
                show_themed_message(self, tr("common.warning"), "\n".join(lines), "warning")
            if cancelled or not imported_items:
                return
            self.send_to_reader_clicked(target_items=imported_items)

        worker.finished_import.connect(_on_loaded)
        worker.finished.connect(worker.deleteLater)

        self._import_dlg_timer = QTimer(self)
        self._import_dlg_timer.setSingleShot(True)
        self._import_dlg_timer.timeout.connect(self._show_import_progress_dialog)
        self._import_dlg_timer.start(180)
        worker.start()

    def add_selected_library_books_to_converter(self):
        books = self._get_target_library_books()
        if books:
            self._send_library_books_to_converter(books)

    def send_selected_library_books_to_reader(self):
        books = self._get_target_library_books()
        if books:
            self._send_library_books_to_reader(books)

    def add_library_series_to_converter(self, book_row):
        series_name = str((book_row or {}).get("series") or "").strip()
        if not series_name:
            return
        hide_del = self.chk_lib_hide_deleted.isChecked() if hasattr(self, "chk_lib_hide_deleted") else True
        series_books = self._get_library_index().get_series_books(
            series_name,
            author_hint=book_row.get("author") or "",
            hide_deleted=hide_del,
        )
        if series_books:
            self._send_library_books_to_converter(series_books)

    def _send_library_books_to_converter(self, book_rows):
        inpx_path = str(self.app_settings.get("library_inpx_path", "")).strip()
        if not inpx_path or not os.path.isfile(inpx_path):
            show_themed_message(self, tr("common.warning"), tr("library.warn_no_inpx"), "warning")
            return
        rows = list(book_rows or [])
        if len(rows) > 1:
            if hasattr(self, "lbl_lib_results_info"):
                self.lbl_lib_results_info.setText(tr("library.details_loading"))
            self._run_library_bg_query(
                "_lib_resolve_req_id",
                lambda p=inpx_path, b=rows: resolve_book_sources(p, b),
                lambda res, err: self._finish_send_library_books_to_converter(*(res or ([], []))) if err is None else logger.error("Ошибка поиска файлов библиотеки: %s", err),
            )
            return
        resolved, missing = resolve_book_sources(inpx_path, rows)
        self._finish_send_library_books_to_converter(resolved, missing)

    def _notify_library_info(self, title, text):
        """Показывает неблокирующий toast при наличии show_toast, иначе тематический диалог."""
        if hasattr(self, "show_toast"):
            self.show_toast(text, kind="success")
        else:
            show_themed_message(self, title, text, "info")

    def _finish_send_library_books_to_converter(self, resolved, missing):
        if not resolved:
            show_themed_message(
                self,
                tr("common.warning"),
                tr("library.err_files_not_found", count=len(missing)),
                "warning",
            )
            return

        # Передаём выбранные книги в очередь конвертера и остаёмся на вкладке «Библиотека»
        self.enqueue_library_entries(resolved)
        added_msg = tr("library.msg_added_to_converter", count=len(resolved))
        if hasattr(self, "lbl_lib_results_info"):
            msg = added_msg
            if missing:
                msg += "  •  " + tr("library.msg_missing_suffix", missing=len(missing))
            self.lbl_lib_results_info.setText(msg)
        if missing:
            show_themed_message(
                self,
                tr("common.warning"),
                tr("library.warn_partial_missing", added=len(resolved), missing=len(missing)),
                "warning",
            )
        elif hasattr(self, "show_toast"):
            self.show_toast(added_msg, kind="success")

    # --- Настройки user_state.db, бэкап JSON/CSV и управление полками ---

    def _switch_user_state_db_path(self, new_path: str, *, save_empty: bool = False):
        self.flush_library_card_note_save()
        old_path = self._get_user_state_db_path()
        target = os.path.abspath(new_path)
        if os.path.normcase(old_path) == os.path.normcase(target) and not save_empty:
            return
        self._close_user_state_store()
        try:
            if os.path.isfile(old_path) and not os.path.exists(target):
                parent = os.path.dirname(target)
                if parent:
                    os.makedirs(parent, exist_ok=True)
                shutil.copy2(old_path, target)
            self.app_settings["user_state_db_path"] = "" if save_empty else target
            self.save_app_settings()
            self._get_user_state_store()
            if hasattr(self, "lbl_user_state_db_path"):
                self.lbl_user_state_db_path.setText(self._get_user_state_db_path())
            self._refresh_library_shelves_filter()
            self._after_library_state_mutated(recheck_filter=True)
            self._notify_library_info(
                tr("common.success"),
                tr("library.msg_user_state_db_switched", path=self._get_user_state_db_path()),
            )
        except Exception as e:
            logger.error("Ошибка переключения user_state.db на %s: %s", target, e)
            show_themed_message(self, tr("common.error"), tr("library.err_user_state_db", e=e), "error")

    def choose_user_state_db_clicked(self):
        cur = self._get_user_state_db_path()
        path, _ = QFileDialog.getSaveFileName(
            self,
            tr("library.dlg_choose_user_state_db"),
            cur,
            tr("library.filter_sqlite_db"),
            options=QFileDialog.Option.DontConfirmOverwrite,
        )
        if not path:
            return
        self._switch_user_state_db_path(path, save_empty=False)

    def reset_user_state_db_default_clicked(self):
        self._switch_user_state_db_path(self._get_default_user_state_db_path(), save_empty=True)

    def export_user_state_json_clicked(self):
        default_fp = os.path.join(os.path.expanduser("~"), "fbc_reading_backup.json")
        path, _ = QFileDialog.getSaveFileName(
            self,
            tr("library.dlg_export_json"),
            default_fp,
            tr("library.filter_json"),
        )
        if not path:
            return
        try:
            stats = self._get_user_state_store().export_json(path)
            self._notify_library_info(
                tr("common.success"),
                tr("library.msg_export_json_ok", items=stats["items"], shelves=stats["shelves"]),
            )
        except Exception as e:
            logger.error("Ошибка экспорта JSON бэкапа: %s", e)
            show_themed_message(self, tr("common.error"), tr("library.err_backup_io", e=e), "error")

    def _ask_backup_import_mode(self):
        dlg = QDialog(self)
        dlg.setWindowTitle(tr("library.dlg_import_mode_title"))
        apply_themed_dialog_style(dlg, self)
        dlg.setModal(True)
        dlg.setMinimumWidth(440)
        chosen = {"mode": None}

        root = QVBoxLayout(dlg)
        root.setContentsMargins(20, 20, 20, 18)
        root.setSpacing(14)

        card = QFrame()
        card.setObjectName("SectionCard")
        c_lay = QVBoxLayout(card)
        c_lay.setContentsMargins(16, 14, 16, 14)
        lbl = QLabel(tr("library.dlg_import_mode_text"))
        lbl.setObjectName("RowDesc")
        lbl.setWordWrap(True)
        c_lay.addWidget(lbl)
        root.addWidget(card)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        btn_cancel = QPushButton(tr("common.cancel"))
        btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_cancel.clicked.connect(dlg.reject)
        btn_row.addWidget(btn_cancel)

        btn_over = QPushButton(tr("library.btn_import_overwrite"))
        btn_over.setObjectName("SecondaryButton")
        btn_over.setProperty("variant", "secondary")
        btn_over.setCursor(Qt.CursorShape.PointingHandCursor)

        def _pick_over():
            chosen["mode"] = "overwrite"
            dlg.accept()

        btn_over.clicked.connect(_pick_over)
        btn_row.addWidget(btn_over)

        btn_merge = QPushButton(tr("library.btn_import_merge"))
        btn_merge.setObjectName("AccentButton")
        btn_merge.setProperty("variant", "primary")
        btn_merge.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_merge.setDefault(True)

        def _pick_merge():
            chosen["mode"] = "merge"
            dlg.accept()

        btn_merge.clicked.connect(_pick_merge)
        btn_row.addWidget(btn_merge)
        root.addLayout(btn_row)

        try:
            dlg.exec()
        finally:
            dlg.deleteLater()
        return chosen["mode"]

    def import_user_state_json_clicked(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            tr("library.dlg_import_json"),
            os.path.expanduser("~"),
            tr("library.filter_json"),
        )
        if not path:
            return
        mode = self._ask_backup_import_mode()
        if not mode:
            return
        try:
            stats = self._get_user_state_store().import_json(path, mode=mode)
            self._refresh_library_shelves_filter()
            self._after_library_state_mutated(recheck_filter=True)
            self._notify_library_info(
                tr("common.success"),
                tr("library.msg_import_json_ok", items=stats["items"], shelves=stats["shelves"]),
            )
        except Exception as e:
            logger.error("Ошибка импорта JSON бэкапа: %s", e)
            show_themed_message(self, tr("common.error"), tr("library.err_backup_io", e=e), "error")

    def export_user_state_csv_clicked(self):
        default_fp = os.path.join(os.path.expanduser("~"), "fbc_reading_list.csv")
        path, _ = QFileDialog.getSaveFileName(
            self,
            tr("library.dlg_export_csv"),
            default_fp,
            tr("library.filter_csv"),
        )
        if not path:
            return

        def _resolve_meta(book_keys):
            libids = [k[5:] for k in book_keys if k.startswith("inpx:")]
            if not libids:
                return {}
            by_lid = self._get_library_index().get_books_by_libids(libids)
            return {f"inpx:{lid}": row for lid, row in by_lid.items()}

        try:
            count = self._get_user_state_store().export_csv(path, metadata_resolver=_resolve_meta)
            self._notify_library_info(tr("common.success"), tr("library.msg_export_csv_ok", count=count))
        except Exception as e:
            logger.error("Ошибка экспорта CSV: %s", e)
            show_themed_message(self, tr("common.error"), tr("library.err_backup_io", e=e), "error")

    def manage_shelves_clicked(self):
        store = self._get_user_state_store()
        dlg = QDialog(self)
        dlg.setWindowTitle(tr("library.dlg_shelves_title"))
        apply_themed_dialog_style(dlg, self)
        dlg.setModal(True)
        dlg.setMinimumSize(460, 340)

        root = QVBoxLayout(dlg)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(12)

        lst = QListWidget()
        root.addWidget(lst, 1)

        lbl_empty = QLabel(tr("library.shelves_empty"))
        lbl_empty.setObjectName("RowDesc")
        lbl_empty.setWordWrap(True)
        root.addWidget(lbl_empty)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)

        btn_add = QPushButton(tr("library.btn_shelf_add"))
        btn_add.setObjectName("AccentButton")
        btn_add.setProperty("variant", "primary")
        btn_add.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_row.addWidget(btn_add)

        btn_rename = QPushButton(tr("library.btn_shelf_rename"))
        btn_rename.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_row.addWidget(btn_rename)

        btn_color = QPushButton(tr("library.btn_shelf_color"))
        btn_color.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_row.addWidget(btn_color)

        btn_delete = QPushButton(tr("library.btn_shelf_delete"))
        btn_delete.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_row.addWidget(btn_delete)

        btn_row.addStretch()
        btn_close = QPushButton(tr("common.ok"))
        btn_close.setObjectName("SecondaryButton")
        btn_close.setProperty("variant", "secondary")
        btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_close.clicked.connect(dlg.accept)
        btn_row.addWidget(btn_close)
        root.addLayout(btn_row)

        def _reload_list(select_id=None):
            lst.clear()
            shelves = store.list_shelves()
            lbl_empty.setVisible(len(shelves) == 0)
            sel_row = 0 if shelves else -1
            for idx, sh in enumerate(shelves):
                it = QListWidgetItem(_make_color_dot_icon(sh.color_hex), sh.name)
                it.setData(Qt.ItemDataRole.UserRole, sh.id)
                lst.addItem(it)
                if select_id is not None and sh.id == select_id:
                    sel_row = idx
            if sel_row >= 0:
                lst.setCurrentRow(sel_row)
            _update_btns()

        def _current_shelf():
            it = lst.currentItem()
            if it is None:
                return None
            return store.get_shelf(it.data(Qt.ItemDataRole.UserRole))

        def _update_btns():
            has_sel = _current_shelf() is not None
            btn_rename.setEnabled(has_sel)
            btn_color.setEnabled(has_sel)
            btn_delete.setEnabled(has_sel)

        def _on_add():
            sh = self._prompt_create_new_shelf()
            if sh is not None:
                _reload_list(select_id=sh.id)

        def _on_rename():
            sh = _current_shelf()
            if sh is None:
                return
            new_name, ok = ask_themed_text(
                dlg,
                tr("library.dlg_rename_shelf_title"),
                tr("library.dlg_rename_shelf_prompt"),
                sh.name,
            )
            if not ok:
                return
            clean = (new_name or "").strip()
            if not clean or clean == sh.name:
                return
            try:
                store.rename_shelf(sh.id, clean)
            except sqlite3.IntegrityError:
                show_themed_message(dlg, tr("common.warning"), tr("library.err_shelf_exists", name=clean), "warning")
                return
            self._refresh_library_shelves_filter()
            _reload_list(select_id=sh.id)

        def _on_color():
            sh = _current_shelf()
            if sh is None:
                return
            col = QColorDialog.getColor(QColor(sh.color_hex), dlg, tr("common.choose_color"))
            if not col.isValid():
                return
            store.update_shelf_color(sh.id, col.name())
            self._refresh_library_shelves_filter()
            _reload_list(select_id=sh.id)

        def _on_delete():
            sh = _current_shelf()
            if sh is None:
                return
            if not show_themed_confirm(dlg, tr("common.warning"), tr("library.confirm_delete_shelf", name=sh.name)):
                return
            store.delete_shelf(sh.id)
            self._refresh_library_shelves_filter()
            self._after_library_state_mutated(recheck_filter=True)
            _reload_list()

        lst.currentItemChanged.connect(lambda _c, _p: _update_btns())
        btn_add.clicked.connect(_on_add)
        btn_rename.clicked.connect(_on_rename)
        btn_color.clicked.connect(_on_color)
        btn_delete.clicked.connect(_on_delete)
        _reload_list()

        try:
            dlg.exec()
        finally:
            dlg.deleteLater()
