"""Миксин управления user_state.db, резервного копирования JSON/CSV и полок библиотеки."""

from __future__ import annotations

import os

from PyQt6.QtWidgets import QFileDialog

from core.i18n import tr
from core.library_services import LibraryBackupService, atomic_copy_sqlite_file
from core.logger import get_logger
from core.user_state import UserStateStore
from ui.dialogs import show_themed_message
from ui.dialogs.library_dialogs import BackupImportModeDialog, ManageShelvesDialog

logger = get_logger("app")


class LibraryBackupMixin:
    """Управление файлом user_state.db, экспортом/импортом JSON/CSV и диалогом полок."""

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
