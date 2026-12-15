"""Тонкий фасад контроллера вкладки локальной библиотеки INPX в стиле freeLib."""

from __future__ import annotations

import os
import shutil
import sqlite3
import threading
from urllib.parse import unquote

from PyQt6.QtCore import QObject, QTimer
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import QFileDialog

from core.fb2_genres import get_genre_label
from core.fb2_processor import DEFAULT_LIBRARY_METADATA_POLICY, normalize_library_metadata_policy
from core.flibrary_7z import (
    load_flibrary_preview_details,
    resolve_flibrary_book_sources,
    resolve_flibrary_extra_sources,
)
from core.i18n import tr
from core.inpx_library import InpxLibraryIndex, load_book_preview_details, resolve_book_sources
from core.library_services import LibraryBackupService, atomic_copy_sqlite_file
from core.logger import get_logger
from core.online_libraries import DEFAULT_PATH_TEMPLATE
from core.online_libraries.models import FLIBRARY_EXTRA_COMPILATIONS
from core.online_libraries.services import (
    is_inpx_7z_source,
    is_inpx_source,
    remove_online_source_from_settings,
    upsert_online_source,
)
from core.user_state import UserStateStore
from core.workers import BackgroundTaskWorker
from ui.controllers.library_task_runner import LibraryTaskRunner
from ui.controllers.library_tree_view import (
    _ROLE_BOOK as _ROLE_BOOK,
)
from ui.controllers.library_tree_view import (
    _ROLE_ENTITY as _ROLE_ENTITY,
)
from ui.controllers.library_tree_view import (
    _ROLE_KIND as _ROLE_KIND,
)
from ui.controllers.library_tree_view import (
    _ROLE_RAW_SERIES as _ROLE_RAW_SERIES,
)
from ui.controllers.library_tree_view import (
    _ROLE_RAW_TITLE as _ROLE_RAW_TITLE,
)
from ui.controllers.library_tree_view import (
    _ROLE_SERIES_BOOKS as _ROLE_SERIES_BOOKS,
)
from ui.controllers.library_tree_view import (
    LibraryTreeViewMixin,
)
from ui.controllers.online_library_controller import OnlineLibraryControllerMixin
from ui.dialogs import (
    OnlineLibrarySourceDialog,
    ask_themed_text,
    show_themed_confirm,
    show_themed_message,
)
from ui.dialogs.library_dialogs import (
    BackupImportModeDialog,
    ManageShelvesDialog,
)
from ui.pages import PAGE_CONVERTER_INDEX, PAGE_LIBRARY_INDEX

logger = get_logger("app")


class LibraryController(LibraryTreeViewMixin, OnlineLibraryControllerMixin):
    """Фасад экрана «Библиотека»: связывает INPX-индекс, user_state, дерево книг, воркеры и сетевые библиотеки."""

    def is_library_enabled(self):
        return str(self.app_settings.get("library_enabled", "false")).lower() == "true"

    def _get_active_inpx_source(self):
        sid = getattr(self, "_active_library_source_id", "") or ""
        if not sid:
            return None
        src = self._get_online_source_by_id(sid)
        return src if is_inpx_source(src) else None

    def _get_active_inpx_path(self) -> str:
        src = self._get_active_inpx_source()
        if src is not None:
            return os.path.expanduser(str(src.custom_dir or "").strip())
        return str(self.app_settings.get("library_inpx_path", "") or "").strip()

    def _get_active_inpx_books_dir(self) -> str:
        src = self._get_active_inpx_source()
        if src is not None:
            raw = str(getattr(src, "books_dir", "") or "").strip()
            return os.path.expanduser(raw) if raw else ""
        return ""

    def _get_active_compilations_path(self) -> str:
        active_src = self._get_active_inpx_source()
        if not is_inpx_7z_source(active_src):
            return ""
        inpx_path = self._get_active_inpx_path()
        if not inpx_path:
            return ""
        extras = resolve_flibrary_extra_sources(
            inpx_path,
            books_dir=self._get_active_inpx_books_dir(),
            extra_sources=dict(getattr(active_src, "extra_sources", {}) or {}),
            extra_sources_disabled=tuple(getattr(active_src, "extra_sources_disabled", ()) or ()),
        )
        comp_info = extras.get(FLIBRARY_EXTRA_COMPILATIONS)
        if comp_info is not None and comp_info.exists and comp_info.path:
            return comp_info.path
        return ""

    def _refresh_compilations_tab_visibility(self) -> None:
        if not hasattr(self, "lib_mode_selector"):
            return
        inpx_path = self._get_active_inpx_path()
        has_comp = False
        if inpx_path and os.path.isfile(self._get_library_db_path()):
            try:
                has_comp = bool(self._get_library_index().has_compilations())
            except Exception:
                has_comp = False
        self.lib_mode_selector.set_option_visible("compilations", has_comp)

    def _get_library_db_path(self, source_id: str | None = None):
        sid = source_id
        if sid is None:
            src = self._get_active_inpx_source()
            sid = src.source_id if src is not None else ""
        if not sid or sid in ("inpx_default", "local"):
            return os.path.join(self.base_dir, "library_cache.sqlite")
        return os.path.join(self.base_dir, f"library_cache_{sid}.sqlite")

    def _get_flibrary_cache_dir(self, source_id: str | None = None) -> str:
        sid = source_id
        if sid is None:
            src = self._get_active_inpx_source()
            sid = src.source_id if src is not None else "default"
        return os.path.join(self.base_dir, "flibrary_cache", sid or "default")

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

    # --- Независимое хранилище user_state.db и сервисы ---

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

    def _get_library_task_runner(self) -> LibraryTaskRunner:
        runner = getattr(self, "_lib_task_runner", None)
        if runner is None:
            runner = LibraryTaskRunner(self, bg_worker_factory=lambda: BackgroundTaskWorker)
            self._lib_task_runner = runner
        return runner

    def _get_library_backup_service(self) -> LibraryBackupService:
        svc = getattr(self, "_lib_backup_service", None)
        if svc is None:
            svc = LibraryBackupService(
                self._get_user_state_store,
                self._get_library_index,
                get_online_catalog_index=getattr(self, "_get_online_catalog_index", None),
            )
            self._lib_backup_service = svc
        return svc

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
        if (
            self._get_active_inpx_source() is None
            and not self._get_online_library_sources()
            and str(self.app_settings.get("library_inpx_path", "") or "").strip()
        ):
            self._load_active_inpx_view()

    def _on_inpx_source_selected(self, src):
        title_lbl = getattr(self, "lbl_lib_source_title", None)
        if title_lbl is not None:
            badge = (
                tr("online_lib.provider_inpx_7z_short")
                if is_inpx_7z_source(src)
                else tr("online_lib.provider_inpx_short")
            )
            title_lbl.setText(f"{src.name}  ({badge})")
        self._load_active_inpx_view()

    def _load_active_inpx_view(self):
        inpx_path = self._get_active_inpx_path()
        if hasattr(self, "lib_inpx_path_edit"):
            self.lib_inpx_path_edit.setText(inpx_path)
        if hasattr(self, "lbl_lib_status"):
            self.lbl_lib_status.setToolTip(inpx_path)
        if not inpx_path:
            self._set_library_status(tr("library.status_not_configured"))
            self._clear_library_views()
            self._refresh_compilations_tab_visibility()
            return
        if not os.path.isfile(inpx_path):
            self._set_library_status(tr("library.status_file_missing", path=inpx_path))
            self._clear_library_views()
            self._refresh_compilations_tab_visibility()
            return

        abs_inpx = os.path.abspath(inpx_path)
        abs_db = os.path.abspath(self._get_library_db_path())
        loaded_key = (abs_inpx, abs_db)
        index = self._get_library_index()
        compilations_path = self._get_active_compilations_path()
        if is_inpx_7z_source(self._get_active_inpx_source()):
            need_reindex = index.needs_reindex(inpx_path, compilations_path=compilations_path)
        else:
            need_reindex = index.needs_reindex(inpx_path)
        if need_reindex:
            self._lib_loaded_inpx_path = None
            self._lib_loaded_inpx_key = None
            self._start_library_indexing(inpx_path)
        else:
            self._refresh_library_status_from_meta(index.get_meta())
            self._refresh_compilations_tab_visibility()
            prev_key = getattr(self, "_lib_loaded_inpx_key", None)
            same_loaded = prev_key == loaded_key or (
                prev_key is None and getattr(self, "_lib_loaded_inpx_path", None) == abs_inpx
            )
            already_loaded = same_loaded and (
                (hasattr(self, "lib_entity_list") and self.lib_entity_list.count() > 0)
                or (hasattr(self, "lib_book_tree") and self.lib_book_tree.topLevelItemCount() > 0)
                or self._get_library_mode() == "search"
            )
            if already_loaded:
                self._lib_loaded_inpx_key = loaded_key
                self._refresh_library_reader_highlights()
                self.on_library_selection_changed()
            else:
                self._lib_loaded_inpx_path = abs_inpx
                self._lib_loaded_inpx_key = loaded_key
                self._clear_library_views()
                self._refresh_library_languages()
                self._reload_library_left_list()

    def _edit_active_inpx_source(self):
        if self._is_library_indexing_running():
            show_themed_message(self, tr("common.info"), tr("online_lib.warn_busy"), "info")
            return
        src = self._get_active_inpx_source()
        if src is None:
            return
        sources = self._get_online_library_sources()
        existing_ids = {s.source_id for s in sources}
        default_tpl = str(
            self.app_settings.get("online_libraries_path_template", DEFAULT_PATH_TEMPLATE) or DEFAULT_PATH_TEMPLATE
        )
        dlg = OnlineLibrarySourceDialog(
            self,
            source=src,
            existing_ids=existing_ids,
            default_path_template=default_tpl,
            credentials=self._online_credentials,
        )
        try:
            if dlg.exec() == dlg.DialogCode.Accepted and dlg.result_source is not None:
                updated = dlg.result_source
                self._save_online_library_sources(upsert_online_source(sources, updated))
                if updated.source_id == "inpx_default":
                    self.app_settings["library_inpx_path"] = updated.custom_dir
                    self.save_app_settings()
                self._lib_loaded_inpx_key = None
                self._rebuild_library_source_rail()
                self._select_library_source(updated.source_id)
                self._notify_online_toast(tr("online_lib.toast_source_saved", name=updated.name), kind="success")
        finally:
            dlg.deleteLater()

    def _delete_active_inpx_source(self):
        if self._is_library_indexing_running():
            show_themed_message(self, tr("common.info"), tr("online_lib.warn_busy"), "info")
            return
        src = self._get_active_inpx_source()
        if src is None:
            return
        if not show_themed_confirm(
            self,
            tr("online_lib.confirm_delete_title"),
            tr("online_lib.confirm_delete_msg", name=src.name),
        ):
            return

        db_path = self._get_library_db_path(src.source_id)
        cache_dir = self._get_flibrary_cache_dir(src.source_id)
        self._wait_for_library_query_workers()
        self._close_library_index()
        self._clear_library_views()
        self._lib_loaded_inpx_path = None
        self._lib_loaded_inpx_key = None

        remove_online_source_from_settings(self.app_settings, src.source_id)
        if src.source_id == "inpx_default":
            self.app_settings["library_inpx_path"] = ""
        self.save_app_settings()

        for fp in (db_path, f"{db_path}-wal", f"{db_path}-shm"):
            try:
                if os.path.isfile(fp):
                    os.remove(fp)
            except OSError:
                pass
        if os.path.isdir(cache_dir):
            shutil.rmtree(cache_dir, ignore_errors=True)

        next_sid = str(self.app_settings.get("online_libraries_active_source") or "").strip()
        self._active_library_source_id = next_sid
        self._rebuild_library_source_rail()
        self._select_library_source(next_sid)
        self._notify_online_toast(tr("online_lib.toast_source_deleted", name=src.name), kind="info")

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
        cur_path = self._get_active_inpx_path()
        start_dir = os.path.dirname(cur_path) if (cur_path and os.path.isdir(os.path.dirname(cur_path))) else os.path.expanduser("~")
        path, _ = QFileDialog.getOpenFileName(
            self,
            tr("library.dlg_select_inpx"),
            start_dir,
            tr("library.filter_inpx"),
        )
        if not path:
            return
        active_src = self._get_active_inpx_source()
        if active_src is not None:
            from dataclasses import replace as _dc_replace

            updated = _dc_replace(active_src, custom_dir=path)
            self._save_online_library_sources(upsert_online_source(self._get_online_library_sources(), updated))
            if active_src.source_id == "inpx_default":
                self.app_settings["library_inpx_path"] = path
                self.save_app_settings()
        else:
            self.app_settings["library_inpx_path"] = path
            self.save_app_settings()
        if hasattr(self, "lib_inpx_path_edit"):
            self.lib_inpx_path_edit.setText(path)
        if hasattr(self, "lbl_lib_status"):
            self.lbl_lib_status.setToolTip(path)
        self._start_library_indexing(path)

    def reindex_library_clicked(self):
        inpx_path = self._get_active_inpx_path()
        if not inpx_path or not os.path.isfile(inpx_path):
            show_themed_message(self, tr("common.warning"), tr("library.warn_no_inpx"), "warning")
            return
        self._start_library_indexing(inpx_path)

    def _is_library_indexing_running(self):
        return self._get_library_task_runner().is_indexing_running()

    def _wait_for_library_query_workers(self, timeout_ms=2500):
        """Инвалидирует и дожидается завершения всех активных фоновых воркеров (запросы + превью)."""
        self._get_library_task_runner().drain_all_workers(timeout_ms=timeout_ms)

    def _start_library_indexing(self, inpx_path):
        status_text = tr("library.status_indexing", name=os.path.basename(inpx_path))
        active_src = self._get_active_inpx_source()
        seven_zip_path = str(active_src.seven_zip_path or "") if active_src is not None else ""
        compilations_path = self._get_active_compilations_path()

        def _before_start():
            self._close_library_index()
            self._set_library_status(status_text)

        self._get_library_task_runner().start_indexing(
            self._get_library_db_path(),
            inpx_path,
            self._on_inpx_index_finished,
            status_text=status_text,
            before_start=_before_start,
            compilations_path=compilations_path,
            seven_zip_path=seven_zip_path,
        )

    def _cancel_inpx_index_worker(self):
        self._get_library_task_runner().cancel_indexing()

    def _on_inpx_index_finished(self, ok, payload, cancelled):
        if getattr(self, "_closing", False):
            return
        if cancelled:
            self._set_library_status(tr("library.status_cancelled"))
            return
        if not ok:
            self._set_library_status(tr("library.status_error", e=payload))
            show_themed_message(self, tr("common.error"), tr("library.err_index", e=payload), "error")
            return

        inpx_path = self._get_active_inpx_path()
        self._lib_loaded_inpx_path = os.path.abspath(inpx_path) if inpx_path else None
        self._lib_loaded_inpx_key = (
            (os.path.abspath(inpx_path), os.path.abspath(self._get_library_db_path())) if inpx_path else None
        )
        self._refresh_library_status_from_meta(self._get_library_index().get_meta())
        self._refresh_compilations_tab_visibility()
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

    def _run_library_bg_query(self, req_attr, task_fn, on_done, *, cancel_event=None):
        """Выполняет потенциально тяжёлый SQLite-запрос через LibraryTaskRunner с защитой от устаревших ответов."""
        return self._get_library_task_runner().run_latest_query(
            req_attr, task_fn, on_done, cancel_event=cancel_event
        )

    def _reload_library_left_list(self):
        if not hasattr(self, "lib_entity_list"):
            return
        inpx_path = self._get_active_inpx_path()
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
            if mode == "compilations":
                return index.list_compilations(filter_text=filter_txt, lang=lang, hide_deleted=hide_del)
            return []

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
            if hasattr(self, "lbl_lib_results_info"):
                self.lbl_lib_results_info.setText(tr("library.details_loading"))

            def _on_author_done(books, err):
                if err is not None:
                    logger.error("Ошибка загрузки книг автора: %s", err)
                    return
                books = books or []
                self._populate_library_book_tree(books, total=len(books), truncated=False)

            self._run_library_bg_query(
                "_lib_books_req_id",
                lambda: index.get_books_by_author(key, lang=lang, hide_deleted=hide_del),
                _on_author_done,
            )
        elif kind == "series":
            if hasattr(self, "lbl_lib_results_info"):
                self.lbl_lib_results_info.setText(tr("library.details_loading"))

            def _on_series_done(books, err):
                if err is not None:
                    logger.error("Ошибка загрузки книг серии: %s", err)
                    return
                books = books or []
                self._populate_library_book_tree(books, total=len(books), truncated=False)

            self._run_library_bg_query(
                "_lib_books_req_id",
                lambda: index.get_books_by_series(key, lang=lang, hide_deleted=hide_del),
                _on_series_done,
            )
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
        elif kind == "compilation":
            if hasattr(self, "lbl_lib_results_info"):
                self.lbl_lib_results_info.setText(tr("library.details_loading"))

            def _on_comp_done(books, err):
                if err is not None:
                    logger.error("Ошибка загрузки книг сборника: %s", err)
                    return
                books = books or []
                self._populate_library_book_tree(books, total=len(books), truncated=False)

            self._run_library_bg_query(
                "_lib_books_req_id",
                lambda: index.get_books_by_compilation(key, lang=lang, hide_deleted=hide_del),
                _on_comp_done,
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

    # --- Нижняя карточка описания книги, трекер и предпросмотр обложки ---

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

    def _after_library_state_mutated(self, *, recheck_filter=True):
        st_flt, sh_flt = self._get_library_tracker_filters()
        if recheck_filter and (st_flt != "all" or sh_flt is not None):
            self.on_library_tracker_filter_changed()
        else:
            self._refresh_library_reader_highlights()
        cur_book = getattr(self, "_lib_current_book", None)
        if cur_book is not None:
            self._sync_library_card_tracker(cur_book)
        active_src = self._get_online_source_by_id(getattr(self, "_active_library_source_id", ""))
        if (
            active_src is not None
            and not is_inpx_source(active_src)
            and hasattr(self, "_after_online_tracker_mutated")
        ):
            self._after_online_tracker_mutated(recheck_filter=recheck_filter)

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
        inpx_path = self._get_active_inpx_path()
        runner = self._get_library_task_runner()
        if not inpx_path or not os.path.isfile(inpx_path):
            req_id = runner.invalidate_channel("preview")
            self._apply_book_preview_result(req_id, book, {"found": False})
            return

        active_src = self._get_active_inpx_source()
        is_7z = is_inpx_7z_source(active_src)
        seven_zip_path = str(active_src.seven_zip_path or "") if active_src is not None else ""
        books_dir = self._get_active_inpx_books_dir()
        extra_sources = dict(getattr(active_src, "extra_sources", {}) or {}) if active_src is not None else {}
        extra_disabled = tuple(getattr(active_src, "extra_sources_disabled", ()) or ()) if active_src is not None else ()

        def _on_done(res, err, bk=book):
            cur_rid = getattr(self, "_lib_preview_req_id", 0)
            self._apply_book_preview_result(cur_rid, bk, res if err is None else {"found": False})

        index = self._get_library_index()
        book_id = book.get("id")
        book_copy = dict(book)
        cancel_ev = threading.Event() if is_7z else None

        def _load_details(
            p=inpx_path,
            b=book_copy,
            sz=seven_zip_path,
            bd=books_dir,
            es=extra_sources,
            ed=extra_disabled,
            ce=cancel_ev,
            flag_7z=is_7z,
            idx=index,
            bid=book_id,
        ):
            if flag_7z:
                res = load_flibrary_preview_details(
                    p,
                    b,
                    seven_zip_path=sz,
                    books_dir=bd,
                    extra_sources=es,
                    extra_sources_disabled=ed,
                    cancel_event=ce,
                )
            else:
                res = load_book_preview_details(p, b, books_dir=bd)
            if isinstance(res, dict) and bid is not None:
                try:
                    comp_info = idx.get_book_compilation_info(bid)
                    if comp_info is not None:
                        res["compilation_info"] = comp_info
                except Exception as exc:
                    logger.debug("Не удалось загрузить информацию о сборнике: %s", exc)
            return res

        runner.run_latest_query("preview", _load_details, _on_done, cancel_event=cancel_ev)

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
        elif scheme == "compilation":
            self._jump_to_library_entity("compilations", val)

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

    # --- Передача книг в конвертер, на ридер и пакетные действия с сериями ---

    def on_library_tree_double_clicked(self, item, _column):
        if item is not None and item.data(0, _ROLE_KIND) == "book":
            book = item.data(0, _ROLE_BOOK)
            if book:
                self._send_library_books_to_converter([book])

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

    def _resolve_active_library_books(self, inpx_path, rows, *, cancel_event=None):
        active_src = self._get_active_inpx_source()
        books_dir = self._get_active_inpx_books_dir()
        if is_inpx_7z_source(active_src):
            return resolve_flibrary_book_sources(
                inpx_path,
                rows,
                cache_dir=self._get_flibrary_cache_dir(active_src.source_id),
                seven_zip_path=str(active_src.seven_zip_path or ""),
                books_dir=books_dir,
                extra_sources=dict(getattr(active_src, "extra_sources", {}) or {}),
                extra_sources_disabled=tuple(getattr(active_src, "extra_sources_disabled", ()) or ()),
                cancel_event=cancel_event,
            )
        return resolve_book_sources(inpx_path, rows, books_dir=books_dir)

    def _send_library_books_to_reader(self, book_rows):
        """Загружает метаданные выбранных книг из INPX, конвертирует и отправляет на ридер выбранным в настройках способом."""
        if self._has_blocking_workers():
            show_themed_message(self, tr("common.warning"), tr("common.busy_workers_warning"), "warning")
            return
        inpx_path = self._get_active_inpx_path()
        if not inpx_path or not os.path.isfile(inpx_path):
            show_themed_message(self, tr("common.warning"), tr("library.warn_no_inpx"), "warning")
            return
        rows = list(book_rows or [])
        is_7z = is_inpx_7z_source(self._get_active_inpx_source())
        if len(rows) > 1 or is_7z:
            if hasattr(self, "lbl_lib_results_info"):
                self.lbl_lib_results_info.setText(tr("library.details_loading"))
            cancel_ev = threading.Event() if is_7z else None
            self._run_library_bg_query(
                "_lib_resolve_req_id",
                lambda p=inpx_path, b=rows, ce=cancel_ev: self._resolve_active_library_books(p, b, cancel_event=ce),
                lambda res, err: (
                    self._start_library_books_to_reader(*(res or ([], [])))
                    if err is None
                    else logger.error("Ошибка поиска файлов библиотеки: %s", err)
                ),
                cancel_event=cancel_ev,
            )
            return
        resolved, missing = self._resolve_active_library_books(inpx_path, rows)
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

        def _on_loaded(imported_items, cancelled, skipped_items=None):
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

        self._get_library_task_runner().start_import_for_reader(
            resolved,
            library_metadata_policy=getattr(self, "app_settings", {}).get(
                "library_metadata_policy", DEFAULT_LIBRARY_METADATA_POLICY
            ),
            on_loaded=_on_loaded,
        )

    def add_selected_library_books_to_converter(self):
        books = self._get_target_library_books()
        if books:
            self._send_library_books_to_converter(books)

    def send_selected_library_books_to_reader(self):
        books = self._get_target_library_books()
        if books:
            self._send_library_books_to_reader(books)

    def add_library_series_to_converter(self, book_row):
        series_books = self._get_series_books_for_row(book_row)
        if series_books:
            self._send_library_books_to_converter(series_books)

    def _send_library_books_to_converter(self, book_rows):
        inpx_path = self._get_active_inpx_path()
        if not inpx_path or not os.path.isfile(inpx_path):
            show_themed_message(self, tr("common.warning"), tr("library.warn_no_inpx"), "warning")
            return
        rows = list(book_rows or [])
        is_7z = is_inpx_7z_source(self._get_active_inpx_source())
        if len(rows) > 1 or is_7z:
            if hasattr(self, "lbl_lib_results_info"):
                self.lbl_lib_results_info.setText(tr("library.details_loading"))
            cancel_ev = threading.Event() if is_7z else None
            self._run_library_bg_query(
                "_lib_resolve_req_id",
                lambda p=inpx_path, b=rows, ce=cancel_ev: self._resolve_active_library_books(p, b, cancel_event=ce),
                lambda res, err: (
                    self._finish_send_library_books_to_converter(*(res or ([], [])))
                    if err is None
                    else logger.error("Ошибка поиска файлов библиотеки: %s", err)
                ),
                cancel_event=cancel_ev,
            )
            return
        resolved, missing = self._resolve_active_library_books(inpx_path, rows)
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

        def _on_done(_copied, err):
            if err is not None:
                logger.error("Ошибка переключения user_state.db на %s: %s", target, err)
                show_themed_message(self, tr("common.error"), tr("library.err_user_state_db", e=err), "error")
                return
            try:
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

        self._get_library_task_runner().run_latest_query(
            "switch_db",
            lambda src=old_path, dst=target: atomic_copy_sqlite_file(src, dst),
            _on_done,
            allow_during_indexing=True,
        )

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
        self._get_user_state_store()
        svc = self._get_library_backup_service()

        def _on_done(stats, err):
            if err is not None:
                logger.error("Ошибка экспорта JSON бэкапа: %s", err)
                show_themed_message(self, tr("common.error"), tr("library.err_backup_io", e=err), "error")
                return
            self._notify_library_info(
                tr("common.success"),
                tr("library.msg_export_json_ok", items=stats.items, shelves=stats.shelves),
            )

        self._get_library_task_runner().run_latest_query(
            "backup",
            lambda p=path: svc.export_json(p),
            _on_done,
            allow_during_indexing=True,
        )

    def _ask_backup_import_mode(self):
        return BackupImportModeDialog.ask(self)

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
        self._get_user_state_store()
        svc = self._get_library_backup_service()

        def _on_done(stats, err):
            if err is not None:
                logger.error("Ошибка импорта JSON бэкапа: %s", err)
                show_themed_message(self, tr("common.error"), tr("library.err_backup_io", e=err), "error")
                return
            self._refresh_library_shelves_filter()
            self._after_library_state_mutated(recheck_filter=True)
            self._notify_library_info(
                tr("common.success"),
                tr("library.msg_import_json_ok", items=stats.items, shelves=stats.shelves),
            )

        self._get_library_task_runner().run_latest_query(
            "backup",
            lambda p=path, m=mode: svc.import_json(p, mode=m),
            _on_done,
            allow_during_indexing=True,
        )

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
        self._get_user_state_store()
        self._get_library_index()
        svc = self._get_library_backup_service()

        def _on_done(count, err):
            if err is not None:
                logger.error("Ошибка экспорта CSV: %s", err)
                show_themed_message(self, tr("common.error"), tr("library.err_backup_io", e=err), "error")
                return
            self._notify_library_info(tr("common.success"), tr("library.msg_export_csv_ok", count=count))

        self._get_library_task_runner().run_latest_query(
            "backup",
            lambda p=path: svc.export_csv(p),
            _on_done,
            allow_during_indexing=False,
        )

    def manage_shelves_clicked(self):
        ManageShelvesDialog.open_modal(
            self._get_user_state_store(),
            self,
            on_shelves_changed=self._refresh_library_shelves_filter,
            on_state_mutated=lambda: self._after_library_state_mutated(recheck_filter=True),
        )
