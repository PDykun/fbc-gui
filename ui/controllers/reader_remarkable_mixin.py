"""Миксин специфичных операций reMarkable (Корзина и перезапуск UI xochitl) для вкладки «Ридер»."""

from __future__ import annotations

import threading
from dataclasses import replace as _dc_replace

from core.i18n import tr
from core.mtp import MtpBookItem, MtpCancelledError
from core.reader_catalog import READER_FOLDER_TRASH
from core.remarkable_driver import (
    delete_remarkable_items_ssh,
    restart_remarkable_xochitl_ssh,
    restore_remarkable_items_ssh,
)
from core.workers import BackgroundTaskWorker
from ui.controllers.reader_tree_controller import _rc_attr
from ui.dialogs import show_themed_confirm, show_themed_message


class ReaderRemarkableMixin:
    """Операции Корзины и перезапуска UI для устройств reMarkable."""

    def restart_remarkable_ui(self) -> bool:
        """Перезапускает интерфейс xochitl на reMarkable по SSH."""
        if self._is_reader_op_running():
            return False
        reader = self._get_active_reader()
        caps = self._get_active_reader_capabilities()
        if reader is None or not caps.requires_ui_reload:
            return False
        if not _rc_attr("show_themed_confirm", show_themed_confirm)(self, tr("common.warning"), tr("reader.confirm_reload_ui")):
            return False
        if getattr(self, "_closing", False) or self._is_reader_op_running():
            return False

        cfg_snap = dict(getattr(self, "app_settings", None) or {})
        self._set_reader_busy(True)
        if hasattr(self, "lbl_reader_status"):
            self.lbl_reader_status.setText(tr("reader.status_reloading_ui"))

        worker = _rc_attr("BackgroundTaskWorker", BackgroundTaskWorker)(
            lambda: _rc_attr("restart_remarkable_xochitl_ssh", restart_remarkable_xochitl_ssh)(settings=cfg_snap),
            parent=self,
        )
        self._reader_op_worker = worker

        def _on_done(_res, err, w=worker):
            if getattr(self, "_reader_op_worker", None) is w:
                self._reader_op_worker = None
            if getattr(self, "_closing", False):
                return
            self._set_reader_busy(False)
            self.apply_reader_filter()
            if err is not None:
                _rc_attr("show_themed_message", show_themed_message)(self, tr("common.error"), tr("reader.err_reload_ui", e=err), "error")
                return
            if hasattr(self, "show_toast"):
                self.show_toast(tr("reader.msg_reload_ui_ok"), kind="success")

        worker.finished_task.connect(_on_done)
        worker.finished.connect(worker.deleteLater)
        worker.start()
        return True

    def _collect_reader_trash_item_ids(self) -> list[str]:
        """Возвращает уникальные object_id всех книг и папок в Корзине."""
        seen: set[str] = set()
        result: list[str] = []
        for bk in getattr(self, "_reader_books", ()) or ():
            pid = str(getattr(bk.entry, "parent_id", "") or "").strip().lower()
            oid = str(getattr(bk.entry, "object_id", "") or "").strip()
            if pid == "trash" and oid and oid not in seen:
                seen.add(oid)
                result.append(oid)
        for fld in getattr(self, "_reader_folders", ()) or ():
            pid = str(getattr(fld, "parent_id", "") or "").strip().lower()
            oid = str(getattr(fld, "object_id", "") or "").strip()
            if pid == "trash" and oid and oid not in seen:
                seen.add(oid)
                result.append(oid)
        return result

    def empty_reader_trash(self) -> bool:
        """Очищает Корзину reMarkable (безвозвратное удаление всех книг и папок в Корзине)."""
        if self._is_reader_op_running():
            return False
        reader = self._get_active_reader()
        caps = self._get_active_reader_capabilities()
        if reader is None or reader.kind != "remarkable" or not caps.has_trash or not caps.can_delete_books:
            return False
        trash_ids = self._collect_reader_trash_item_ids()
        if not trash_ids:
            return False
        if not _rc_attr("show_themed_confirm", show_themed_confirm)(
            self,
            tr("common.warning"),
            tr("reader.confirm_empty_trash", count=len(trash_ids)),
        ):
            return False
        if getattr(self, "_closing", False) or self._is_reader_op_running():
            return False

        cfg_snap = dict(getattr(self, "app_settings", None) or {})
        cancel_ev = threading.Event()
        self._reader_op_cancel = cancel_ev
        self._set_reader_busy(True)
        if hasattr(self, "lbl_reader_status"):
            self.lbl_reader_status.setText(tr("reader.status_emptying_trash"))

        worker = _rc_attr("BackgroundTaskWorker", BackgroundTaskWorker)(
            lambda: _rc_attr("delete_remarkable_items_ssh", delete_remarkable_items_ssh)(
                trash_ids,
                permanent=True,
                settings=cfg_snap,
                cancel_event=cancel_ev,
            ),
            parent=self,
        )
        self._reader_op_worker = worker

        def _on_done(res, err, w=worker):
            if getattr(self, "_reader_op_worker", None) is w:
                self._reader_op_worker = None
            if getattr(self, "_reader_op_cancel", None) is cancel_ev:
                self._reader_op_cancel = None
            if getattr(self, "_closing", False):
                return
            self._set_reader_busy(False)
            if err is not None:
                if isinstance(err, MtpCancelledError):
                    if hasattr(self, "lbl_reader_status"):
                        self.lbl_reader_status.setText(tr("reader.status_cancelled"))
                    return
                _rc_attr("show_themed_message", show_themed_message)(self, tr("common.error"), tr("reader.err_empty_trash", e=err), "error")
                return
            done_count = len(res or ())
            if hasattr(self, "show_toast"):
                self.show_toast(tr("reader.msg_trash_emptied", count=done_count), kind="success")
            self.refresh_reader_books(force=True)

        worker.finished_task.connect(_on_done)
        worker.finished.connect(worker.deleteLater)
        worker.start()
        return True

    def restore_selected_reader_books(self):
        """Восстанавливает выбранные книги из Корзины reMarkable в корень библиотеки."""
        if self._is_reader_op_running():
            return
        reader = self._get_active_reader()
        books = self._get_selected_reader_books()
        caps = self._get_active_reader_capabilities()
        if reader is None or not books or not caps.has_trash:
            return
        if getattr(self, "_reader_selected_folder_key", "") != READER_FOLDER_TRASH:
            return

        cfg_snap = dict(getattr(self, "app_settings", None) or {})
        cancel_ev = threading.Event()
        self._reader_op_cancel = cancel_ev
        self._set_reader_busy(True)
        if hasattr(self, "lbl_reader_status"):
            self.lbl_reader_status.setText(tr("reader.status_restoring", count=len(books)))

        ids = [bk.entry.object_id for bk in books]
        worker = _rc_attr("BackgroundTaskWorker", BackgroundTaskWorker)(
            lambda: _rc_attr("restore_remarkable_items_ssh", restore_remarkable_items_ssh)(ids, parent_id="", settings=cfg_snap, cancel_event=cancel_ev),
            parent=self,
        )
        self._reader_op_worker = worker

        def _on_done(res, err, w=worker):
            if getattr(self, "_reader_op_worker", None) is w:
                self._reader_op_worker = None
            if getattr(self, "_reader_op_cancel", None) is cancel_ev:
                self._reader_op_cancel = None
            if getattr(self, "_closing", False):
                return
            self._set_reader_busy(False)
            if err is not None:
                if isinstance(err, MtpCancelledError):
                    if hasattr(self, "lbl_reader_status"):
                        self.lbl_reader_status.setText(tr("reader.status_cancelled"))
                    return
                _rc_attr("show_themed_message", show_themed_message)(self, tr("common.error"), tr("reader.err_restore", e=err), "error")
                return
            restored_ids = set(res or ())
            if restored_ids:
                updated_books: list[MtpBookItem] = []
                for b in self._reader_books:
                    if b.entry.object_id in restored_ids:
                        new_entry = _dc_replace(b.entry, parent_id="", path=b.entry.name)
                        updated_books.append(_dc_replace(b, entry=new_entry))
                    else:
                        updated_books.append(b)
                self._reader_books = updated_books
                self._reader_book_match_keys = {b.match_key for b in self._reader_books if b.match_key}
                self._populate_reader_folder_tree(self._reader_books, getattr(self, "_reader_folders", []))
                self._populate_reader_table(self._reader_books)
                self._refresh_reader_highlights_everywhere()
                if hasattr(self, "show_toast"):
                    self.show_toast(tr("reader.msg_restore_ok", count=len(restored_ids)), kind="success")

        worker.finished_task.connect(_on_done)
        worker.finished.connect(worker.deleteLater)
        worker.start()
