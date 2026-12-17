"""Миксин обратной синхронизации прогресса и цитат с подключённого ридера."""

from __future__ import annotations

import os
import threading

from core.i18n import tr
from core.logger import get_logger
from core.mtp import MtpSession
from core.online_libraries import OnlineLibraryCatalogIndex
from core.reader_sync import (
    apply_reverse_sync_plan,
    build_combined_reverse_sync_plan,
    build_reverse_sync_plan,
    read_folder_reading_state,
    read_kindle_clippings_from_mtp,
    read_remarkable_ssh_reading_state,
)
from core.workers import BackgroundTaskWorker
from ui.controllers.reader_tree_controller import _rc_attr
from ui.dialogs import show_themed_message
from ui.dialogs.book_highlights_dialog import BookHighlightsDialog
from ui.dialogs.reverse_sync_dialog import ReverseSyncDialog

logger = get_logger("app")


class ReaderReverseSyncMixin:
    """Чтение прогресса чтения и цитат с подключённого ридера и просмотр цитат книги."""

    def _get_online_catalog_for_sync(self):
        if hasattr(self, "_online_catalog_db_path"):
            try:
                db_path = os.path.abspath(self._online_catalog_db_path())
                if os.path.isfile(db_path):
                    return OnlineLibraryCatalogIndex(db_path)
            except Exception:
                return None
        return None

    def _get_inpx_index_for_sync(self):
        return getattr(self, "_lib_index", None)

    def pull_reader_reading_state(self) -> bool:
        """Забирает прогресс чтения и цитаты с активного ридера (Kobo, Kindle USB/MTP, KOReader, reMarkable SSH)."""
        if self._is_reader_op_running():
            return False
        reader = self._get_active_reader()
        caps = self._get_active_reader_capabilities()
        if reader is None or not caps.can_pull_reading_state:
            return False
        if not hasattr(self, "_get_user_state_store"):
            return False

        target_path = getattr(reader, "mount_path", "") or reader.path
        device_name = reader.name
        cfg_snap = dict(getattr(self, "app_settings", None) or {})
        conflict_policy = str(
            cfg_snap.get("reverse_sync_conflict_policy") or "newest"
        ).strip().lower()
        store = self._get_user_state_store()
        inpx_idx = self._get_inpx_index_for_sync()
        online_cat = self._get_online_catalog_for_sync()

        cancel_ev = threading.Event()
        self._reader_op_cancel = cancel_ev
        self._set_reader_busy(True)
        if hasattr(self, "lbl_reader_status"):
            self.lbl_reader_status.setText(tr("reader.status_pulling_sync", name=device_name))

        def _work():
            if reader.kind == "remarkable":
                snapshot = read_remarkable_ssh_reading_state(
                    settings=cfg_snap,
                    device_id=reader.device_id or "remarkable",
                    device_name=device_name,
                    cancel_event=cancel_ev,
                )
                return build_reverse_sync_plan(
                    snapshot,
                    store,
                    inpx_index=inpx_idx,
                    online_catalog=online_cat,
                    conflict_policy=conflict_policy,
                )
            if reader.kind == "mtp":
                with _rc_attr("MtpSession", MtpSession)(device_id=reader.device_id) as mtp:
                    snapshot = read_kindle_clippings_from_mtp(
                        mtp,
                        device_id=reader.device_id or "",
                        device_name=device_name,
                        cancel_event=cancel_ev,
                    )
                return build_reverse_sync_plan(
                    snapshot,
                    store,
                    inpx_index=inpx_idx,
                    online_catalog=online_cat,
                    conflict_policy=conflict_policy,
                )
            snapshots = read_folder_reading_state(
                target_path,
                device_name=device_name,
                cancel_event=cancel_ev,
            )
            return build_combined_reverse_sync_plan(
                snapshots,
                store,
                inpx_index=inpx_idx,
                online_catalog=online_cat,
                conflict_policy=conflict_policy,
            )

        worker = _rc_attr("BackgroundTaskWorker", BackgroundTaskWorker)(_work, parent=self)
        self._reader_op_worker = worker

        def _on_done(plan, err, w=worker):
            if getattr(self, "_reader_op_worker", None) is w:
                self._reader_op_worker = None
            if getattr(self, "_reader_op_cancel", None) is cancel_ev:
                self._reader_op_cancel = None
            if getattr(self, "_closing", False):
                return
            self._set_reader_busy(False)
            self.apply_reader_filter()
            if err is not None:
                if isinstance(err, FileNotFoundError):
                    _rc_attr("show_themed_message", show_themed_message)(
                        self,
                        tr("common.info"),
                        tr("reader.err_reverse_sync_unsupported", device=device_name),
                        "info",
                    )
                    return
                logger.warning("Ошибка обратной синхронизации с ридера (%s): %s", device_name, err)
                _rc_attr("show_themed_message", show_themed_message)(
                    self,
                    tr("common.error"),
                    tr("reader.err_reverse_sync", e=err),
                    "error",
                )
                return

            if not plan.updates:
                msg = tr("reader.msg_reverse_sync_up_to_date", device=device_name)
                if hasattr(self, "show_toast"):
                    self.show_toast(msg, kind="info")
                else:
                    _rc_attr("show_themed_message", show_themed_message)(self, tr("common.info"), msg, "info")
                return

            selected_ids = ReverseSyncDialog.open_modal(plan, parent=self)
            if not selected_ids:
                return

            res = apply_reverse_sync_plan(plan, store, selected_external_ids=selected_ids)
            if hasattr(self, "_refresh_library_reader_highlights"):
                self._refresh_library_reader_highlights()
            if hasattr(self, "_refresh_online_library_reader_highlights"):
                self._refresh_online_library_reader_highlights()
            msg = tr(
                "reader.msg_reverse_sync_done",
                books=res.books_updated,
                highlights=res.highlights_inserted,
            )
            if hasattr(self, "show_toast"):
                self.show_toast(msg, kind="success")
            else:
                _rc_attr("show_themed_message", show_themed_message)(self, tr("common.success"), msg, "info")

        worker.finished_task.connect(_on_done)
        worker.finished.connect(worker.deleteLater)
        worker.start()
        return True

    def open_book_highlights_dialog(self, book_key: str, *, title: str = "", author: str = "") -> None:
        """Открывает модальный просмотр цитат и заметок книги."""
        if not book_key or not hasattr(self, "_get_user_state_store"):
            return
        BookHighlightsDialog.open_modal(
            self._get_user_state_store(),
            book_key,
            title=title,
            author=author,
            parent=self,
        )
