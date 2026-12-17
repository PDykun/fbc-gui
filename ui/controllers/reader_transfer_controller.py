"""Миксин сканирования, таблицы книг и файловых операций (загрузка/выгрузка/удаление/перемещение) вкладки «Ридер»."""

from __future__ import annotations

import os
import shutil
import threading
from dataclasses import replace as _dc_replace
from datetime import datetime

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QFileDialog, QMenu, QTableWidgetItem

from core.fs_utils import format_bytes_human as _format_bytes_human
from core.i18n import tr
from core.logger import get_logger
from core.mtp import (
    MtpBookItem,
    MtpCancelledError,
    MtpDeviceInfo,
    MtpPathNotFoundError,
    MtpSession,
    MtpStorageInfo,
)
from core.reader_catalog import (
    READER_FOLDER_ALL,
    READER_FOLDER_TRASH,
    ReaderFolderNode,
    book_matches_folder,
    find_folder_node,
    normalize_reader_rel_path,
)
from core.reader_monitor import (
    ReaderConnectionInfo,
    delete_mounted_folder_book,
    inspect_mounted_folder_catalog,
    move_mounted_folder_book,
    rename_mounted_folder_book,
    upload_mounted_folder_books,
)
from core.remarkable_driver import (
    REMARKABLE_DEFAULT_HOST,
    _parse_ssh_port,
    delete_remarkable_items_ssh,
    download_remarkable_ssh_book,
    download_remarkable_usb_web_book,
    inspect_remarkable_catalog,
    move_remarkable_items_ssh,
    rename_remarkable_item_ssh,
    sync_to_remarkable_ssh,
    sync_to_remarkable_usb_web,
)
from core.workers import BackgroundTaskWorker
from ui.controllers.reader_tree_controller import _rc_attr
from ui.dialogs import ask_themed_item, ask_themed_text, show_themed_confirm, show_themed_message

logger = get_logger("app")

_ROLE_READER_BOOK = Qt.ItemDataRole.UserRole + 10


def _format_ts(ts: int | None) -> str:
    if not ts:
        return "—"
    try:
        return datetime.fromtimestamp(int(ts)).strftime("%Y-%m-%d %H:%M")
    except (OSError, OverflowError, ValueError):
        return "—"


def _reader_proto_label(reader: ReaderConnectionInfo | None) -> str:
    if reader is None:
        return "USB"
    if reader.kind == "mtp":
        return "MTP"
    if reader.kind == "remarkable":
        return "reMarkable"
    return "USB"


class _NumericTableItem(QTableWidgetItem):
    """Ячейка таблицы с числовой сортировкой по UserRole."""

    def __lt__(self, other):
        a = self.data(Qt.ItemDataRole.UserRole)
        b = other.data(Qt.ItemDataRole.UserRole) if other is not None else None
        if isinstance(a, (int, float)) and isinstance(b, (int, float)):
            return a < b
        return super().__lt__(other)


class ReaderTransferControllerMixin:
    """Сканирование каталога ридера, таблица книг, фильтрация и перенос/удаление файлов."""

    def cancel_reader_scan(self, _checked=False, *, cancel_ops: bool = True):
        attrs = ("_reader_scan_cancel", "_reader_op_cancel") if cancel_ops else ("_reader_scan_cancel",)
        for attr in attrs:
            ev = getattr(self, attr, None)
            if ev is not None:
                ev.set()

    def _is_reader_op_running(self) -> bool:
        for attr in ("_reader_scan_worker", "_reader_op_worker"):
            w = getattr(self, attr, None)
            if w is not None:
                try:
                    if w.isRunning():
                        return True
                except RuntimeError:
                    pass
        return False

    def _set_reader_busy(self, busy: bool):
        if hasattr(self, "btn_reader_refresh"):
            self.btn_reader_refresh.setEnabled(not busy)
        if hasattr(self, "btn_reader_pull_sync"):
            self.btn_reader_pull_sync.setEnabled(not busy)
        if hasattr(self, "btn_reader_cancel"):
            self.btn_reader_cancel.setVisible(busy)
        if hasattr(self, "reader_scope_combo"):
            self.reader_scope_combo.setEnabled(not busy)
        if hasattr(self, "reader_device_combo"):
            self.reader_device_combo.setEnabled(not busy)
        if hasattr(self, "btn_reader_new_folder"):
            self.btn_reader_new_folder.setEnabled(not busy)
        if hasattr(self, "btn_reader_reload_ui"):
            self.btn_reader_reload_ui.setEnabled(not busy)
        if hasattr(self, "btn_reader_upload"):
            self.btn_reader_upload.setEnabled(not busy)
        if busy:
            if hasattr(self, "btn_reader_delete"):
                self.btn_reader_delete.setEnabled(False)
            if hasattr(self, "btn_reader_download"):
                self.btn_reader_download.setEnabled(False)
            if hasattr(self, "btn_reader_restore"):
                self.btn_reader_restore.setEnabled(False)
        else:
            self.on_reader_selection_changed()

    def refresh_reader_books(self, force: bool = True):
        reader = self._get_active_reader()
        if reader is None:
            return
        cfg_snap = dict(getattr(self, "app_settings", None) or {})
        if reader.kind == "mtp":
            scan_root = self._get_reader_scan_root()
        elif reader.kind == "remarkable":
            rm_transport = str(cfg_snap.get("remarkable_transport") or "usb_web").strip().lower()
            rm_host = str(cfg_snap.get("remarkable_host") or REMARKABLE_DEFAULT_HOST).strip()
            scan_root = f"remarkable:{rm_transport}:{rm_host}"
        else:
            scan_root = reader.path
        sig = (reader.identity_key, scan_root)
        if not force and getattr(self, "_reader_loaded_signature", None) == sig and self._reader_books is not None:
            return

        if self._is_reader_op_running():
            return

        cancel_ev = threading.Event()
        self._reader_scan_cancel = cancel_ev
        self._set_reader_busy(True)
        if hasattr(self, "lbl_reader_status"):
            self.lbl_reader_status.setText(tr("reader.status_loading", name=reader.name))

        def _work():
            if reader.kind == "folder":
                dev_info, books, folders = _rc_attr("inspect_mounted_folder_catalog", inspect_mounted_folder_catalog)(reader, cancel_event=cancel_ev)
                return {"dev_info": dev_info, "books": books, "folders": folders, "sig": sig}
            if reader.kind == "remarkable":
                dev_info, books, folders = _rc_attr("inspect_remarkable_catalog", inspect_remarkable_catalog)(
                    reader.name,
                    reader.device_id,
                    settings=cfg_snap,
                    cancel_event=cancel_ev,
                )
                return {"dev_info": dev_info, "books": books, "folders": folders, "sig": sig}
            with _rc_attr("MtpSession", MtpSession)(device_id=reader.device_id) as mtp:
                dev_info = mtp.get_device_info()
                try:
                    books, folders = mtp.list_books_and_folders(scan_root, recursive=True, cancel_event=cancel_ev)
                except MtpPathNotFoundError:
                    # Если целевая подпапка (например documents/books) ещё не создана — пробуем documents
                    if scan_root != "documents":
                        books, folders = mtp.list_books_and_folders("documents", recursive=True, cancel_event=cancel_ev)
                    else:
                        books, folders = [], []
                return {"dev_info": dev_info, "books": books, "folders": folders, "sig": sig}

        worker = _rc_attr("BackgroundTaskWorker", BackgroundTaskWorker)(_work, parent=self)
        self._reader_scan_worker = worker

        def _on_done(res, err, w=worker):
            if getattr(self, "_reader_scan_worker", None) is w:
                self._reader_scan_worker = None
            if getattr(self, "_closing", False):
                return
            self._set_reader_busy(False)
            if err is not None:
                if isinstance(err, MtpCancelledError):
                    self._reader_loaded_signature = None
                    if hasattr(self, "lbl_reader_status"):
                        self.lbl_reader_status.setText(tr("reader.status_cancelled"))
                    return
                logger.warning("Ошибка чтения книг с ридера (%s): %s", reader.name, err)
                if hasattr(self, "lbl_reader_status"):
                    self.lbl_reader_status.setText(tr("reader.status_error", e=err))
                return

            dev_info = res["dev_info"]
            books = res["books"]
            folders = res.get("folders") or []
            logger.info(
                "Ридер '%s': загружено книг=%d, папок=%d (корень='%s')",
                dev_info.display_name if dev_info else reader.name,
                len(books),
                len(folders),
                scan_root,
            )
            prev_sig = getattr(self, "_reader_loaded_signature", None)
            self._reader_loaded_signature = res["sig"]
            if prev_sig != res["sig"]:
                self._reader_selected_folder_key = READER_FOLDER_ALL
            self._reader_books = list(books)
            self._reader_folders = list(folders)
            self._reader_book_match_keys = {b.match_key for b in books if b.match_key}
            self._update_reader_storage_ui(dev_info)
            self._populate_reader_folder_tree(self._reader_books, self._reader_folders)
            self._populate_reader_table(books)
            self._refresh_reader_highlights_everywhere()

        worker.finished_task.connect(_on_done)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def _update_reader_storage_ui(self, dev_info):
        if dev_info is None:
            return
        if hasattr(self, "lbl_reader_title") and dev_info.display_name:
            active = self._get_active_reader()
            proto = _reader_proto_label(active)
            self.lbl_reader_title.setText(f"{dev_info.display_name} ({proto})")
        total = dev_info.total_capacity
        free = dev_info.total_free_space
        if total > 0:
            used = max(0, total - free)
            pct = int(round((used / total) * 100))
            if hasattr(self, "lbl_reader_storage"):
                self.lbl_reader_storage.setText(
                    tr("reader.storage_info", free=_format_bytes_human(free), total=_format_bytes_human(total))
                )
            if hasattr(self, "reader_storage_bar"):
                self.reader_storage_bar.setValue(max(0, min(100, pct)))
                self.reader_storage_bar.setVisible(True)
        else:
            if hasattr(self, "lbl_reader_storage"):
                self.lbl_reader_storage.setText(tr("reader.storage_unknown"))
            if hasattr(self, "reader_storage_bar"):
                self.reader_storage_bar.setVisible(False)

    def _populate_reader_table(self, books: list[MtpBookItem]):
        if not hasattr(self, "reader_table"):
            return
        was_sorting = self.reader_table.isSortingEnabled()
        self.reader_table.setSortingEnabled(False)
        self.reader_table.setUpdatesEnabled(False)
        try:
            self.reader_table.setRowCount(len(books))
            for row, book in enumerate(books):
                e = book.entry
                folder_rel = os.path.dirname(e.path) or "/"
                fmt_label = e.extension.lstrip(".").upper() if e.extension else "—"
                if book.sidecars:
                    fmt_label += " +"

                it_name = QTableWidgetItem(e.name)
                it_name.setData(_ROLE_READER_BOOK, book)
                if book.sidecars:
                    sc_names = ", ".join(s.name for s in book.sidecars)
                    it_name.setToolTip(tr("reader.tooltip_sidecars", files=sc_names))
                self.reader_table.setItem(row, 0, it_name)
                self.reader_table.setItem(row, 1, QTableWidgetItem(folder_rel))
                self.reader_table.setItem(row, 2, QTableWidgetItem(fmt_label))

                size_label = "—" if (e.storage_id == "remarkable" and not e.size) else _format_bytes_human(e.size)
                it_size = _NumericTableItem(size_label)
                it_size.setData(Qt.ItemDataRole.UserRole, int(e.size or 0))
                self.reader_table.setItem(row, 3, it_size)

                it_date = _NumericTableItem(_format_ts(e.modified_ts))
                it_date.setData(Qt.ItemDataRole.UserRole, int(e.modified_ts or 0))
                self.reader_table.setItem(row, 4, it_date)
        finally:
            self.reader_table.setUpdatesEnabled(True)
            self.reader_table.setSortingEnabled(was_sorting)
        self.apply_reader_filter()
        self.on_reader_selection_changed()

    def apply_reader_filter(self, _text=None):
        if not hasattr(self, "reader_table"):
            return
        query = (self.reader_search_edit.text() if hasattr(self, "reader_search_edit") else "").strip().lower()
        tokens = [t for t in query.split() if t]
        folder_key = getattr(self, "_reader_selected_folder_key", READER_FOLDER_ALL) or READER_FOLDER_ALL
        include_sub = self._is_reader_subfolders_included()
        folder_filtered = folder_key != READER_FOLDER_ALL

        total = self.reader_table.rowCount()
        shown = 0
        shown_bytes = 0
        for r in range(total):
            it_name = self.reader_table.item(r, 0)
            it_dir = self.reader_table.item(r, 1)
            bk = it_name.data(_ROLE_READER_BOOK) if it_name is not None else None
            visible = True
            if isinstance(bk, MtpBookItem):
                visible = book_matches_folder(bk, folder_key, include_subfolders=include_sub)
            if visible and tokens:
                hay = f"{it_name.text() if it_name else ''} {it_dir.text() if it_dir else ''}".lower()
                visible = all(tok in hay for tok in tokens)
            self.reader_table.setRowHidden(r, not visible)
            if visible:
                shown += 1
                if isinstance(bk, MtpBookItem):
                    shown_bytes += int(bk.entry.size or 0)

        if hasattr(self, "lbl_reader_status"):
            active = self._get_active_reader()
            is_filtered = bool(tokens) or folder_filtered
            size_str = "—" if (active and active.kind == "remarkable" and shown_bytes == 0) else _format_bytes_human(shown_bytes)
            if is_filtered:
                self.lbl_reader_status.setText(
                    tr("reader.status_filtered", shown=shown, total=total, size=size_str)
                )
            else:
                self.lbl_reader_status.setText(
                    tr("reader.status_ready", count=shown, size=size_str)
                )

    def _get_selected_reader_books(self) -> list[MtpBookItem]:
        if not hasattr(self, "reader_table"):
            return []
        books: list[MtpBookItem] = []
        for idx in self.reader_table.selectionModel().selectedRows():
            r = idx.row()
            if self.reader_table.isRowHidden(r):
                continue
            it = self.reader_table.item(r, 0)
            bk = it.data(_ROLE_READER_BOOK) if it is not None else None
            if isinstance(bk, MtpBookItem):
                books.append(bk)
        return books

    def on_reader_selection_changed(self):
        cnt = len(self._get_selected_reader_books())
        caps = self._get_active_reader_capabilities()
        can_delete = bool(caps.can_delete_books)
        can_download = bool(caps.can_download_books)
        is_in_trash = (
            getattr(self, "_reader_selected_folder_key", "") == READER_FOLDER_TRASH
            and bool(caps.has_trash)
        )
        if hasattr(self, "btn_reader_download"):
            self.btn_reader_download.setVisible(can_download)
            self.btn_reader_download.setEnabled(cnt > 0 and can_download)
        if hasattr(self, "btn_reader_restore"):
            self.btn_reader_restore.setVisible(is_in_trash)
            self.btn_reader_restore.setEnabled(cnt > 0 and is_in_trash)
        if hasattr(self, "btn_reader_delete"):
            self.btn_reader_delete.setVisible(can_delete)
            self.btn_reader_delete.setEnabled(cnt > 0 and can_delete)
            self.btn_reader_delete.setText(tr("reader.btn_delete_empty"))
            if hasattr(self.btn_reader_delete, "set_badge_count"):
                self.btn_reader_delete.set_badge_count(cnt if can_delete else 0)
        if hasattr(self, "reader_table"):
            self.reader_table.setDragEnabled(bool(caps.can_move_books) and not is_in_trash)

    def on_reader_context_menu(self, pos):
        if not hasattr(self, "reader_table"):
            return
        idx = self.reader_table.indexAt(pos)
        if not idx.isValid():
            return
        books = self._get_selected_reader_books()
        if not books:
            return
        caps = self._get_active_reader_capabilities()
        can_delete = bool(caps.can_delete_books)
        can_download = bool(caps.can_download_books)
        is_in_trash = (
            getattr(self, "_reader_selected_folder_key", "") == READER_FOLDER_TRASH
            and bool(caps.has_trash)
        )
        menu = QMenu(self)
        act_dl = menu.addAction(tr("reader.btn_download")) if can_download else None
        act_move = (
            menu.addAction(tr("reader.ctx_move_books", count=len(books)))
            if (not is_in_trash and caps.can_move_books)
            else None
        )
        act_rename = (
            menu.addAction(tr("reader.ctx_rename_book"))
            if (not is_in_trash and caps.can_rename_books and len(books) == 1)
            else None
        )
        act_restore = menu.addAction(tr("reader.ctx_restore_books", count=len(books))) if is_in_trash else None
        act_del = None
        if can_delete:
            if is_in_trash:
                act_del = menu.addAction(tr("reader.ctx_delete_permanent", count=len(books)))
            else:
                act_del = menu.addAction(tr("reader.btn_delete", count=len(books)))
        try:
            if act_dl is None and act_move is None and act_rename is None and act_restore is None and act_del is None:
                return
            chosen = menu.exec(self.reader_table.viewport().mapToGlobal(pos))
            if act_dl is not None and chosen == act_dl:
                self.download_selected_reader_books()
            elif act_move is not None and chosen == act_move:
                self.move_selected_reader_books()
            elif act_rename is not None and chosen == act_rename:
                self.rename_selected_reader_book()
            elif act_restore is not None and chosen == act_restore:
                self.restore_selected_reader_books()
            elif act_del is not None and chosen == act_del:
                self.delete_selected_reader_books()
        finally:
            menu.deleteLater()

    def _collect_reader_move_targets(self, exclude_prefix: str = "") -> list[tuple[str, str, str]]:
        """Возвращает доступные папки назначения: (подпись, rel_path, object_id)."""
        excl = normalize_reader_rel_path(exclude_prefix)
        targets: list[tuple[str, str, str]] = [(tr("reader.folder_root"), "", "")]
        folders: list[tuple[str, str, str]] = []

        def _walk(nodes):
            for n in nodes:
                if n.kind == "folder":
                    if excl and (n.path == excl or n.path.startswith(excl + "/")):
                        continue
                    folders.append((n.path, n.path, str(n.object_id or "")))
                if n.children:
                    _walk(n.children)

        _walk(getattr(self, "_reader_folder_tree_nodes", ()))
        folders.sort(key=lambda item: item[0].lower())
        targets.extend(folders)
        return targets

    def _execute_move_reader_books(
        self,
        books: list[MtpBookItem],
        target_label: str,
        target_rel: str,
        target_id: str,
    ) -> bool:
        reader = self._get_active_reader()
        caps = self._get_active_reader_capabilities()
        if reader is None or not books or not caps.can_move_books:
            return False
        if getattr(self, "_closing", False) or self._is_reader_op_running():
            return False

        cfg_snap = dict(getattr(self, "app_settings", None) or {})
        cancel_ev = threading.Event()
        self._reader_op_cancel = cancel_ev
        self._set_reader_busy(True)
        if hasattr(self, "lbl_reader_status"):
            self.lbl_reader_status.setText(tr("reader.status_moving_books", count=len(books)))

        def _work():
            if reader.kind == "folder":
                moved = 0
                for bk in books:
                    if cancel_ev.is_set():
                        raise MtpCancelledError("Операция перемещения отменена.")
                    move_mounted_folder_book(reader, bk, target_rel)
                    moved += 1
                return moved
            if reader.kind == "remarkable":
                ids = [bk.entry.object_id for bk in books]
                done = _rc_attr("move_remarkable_items_ssh", move_remarkable_items_ssh)(
                    ids,
                    parent_id=target_id,
                    settings=cfg_snap,
                    cancel_event=cancel_ev,
                )
                return len(done)
            return 0

        worker = _rc_attr("BackgroundTaskWorker", BackgroundTaskWorker)(_work, parent=self)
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
                _rc_attr("show_themed_message", show_themed_message)(self, tr("common.error"), tr("reader.err_move_books", e=err), "error")
                return
            if hasattr(self, "show_toast"):
                self.show_toast(tr("reader.msg_move_books_ok", count=int(res or 0), target=target_label), kind="success")
            self.refresh_reader_books(force=True)

        worker.finished_task.connect(_on_done)
        worker.finished.connect(worker.deleteLater)
        worker.start()
        return True

    def move_selected_reader_books(self) -> bool:
        """Перемещает выбранные книги в указанную папку на ридере (USB-том / reMarkable SSH)."""
        if self._is_reader_op_running():
            return False
        reader = self._get_active_reader()
        books = self._get_selected_reader_books()
        caps = self._get_active_reader_capabilities()
        if reader is None or not books or not caps.can_move_books:
            return False
        if getattr(self, "_reader_selected_folder_key", "") == READER_FOLDER_TRASH:
            return False

        targets = self._collect_reader_move_targets()
        labels = [t[0] for t in targets]
        chosen_label, ok = _rc_attr("ask_themed_item", ask_themed_item)(
            self,
            tr("reader.dlg_move_books_title"),
            tr("reader.dlg_move_books_prompt", count=len(books)),
            labels,
            current=0,
            editable=False,
        )
        if not ok or chosen_label not in labels:
            return False
        target_label, target_rel, target_id = targets[labels.index(chosen_label)]
        return self._execute_move_reader_books(books, target_label, target_rel, target_id)

    def on_reader_books_dropped_on_folder(self, book_ids: list[str], folder_key: str) -> bool:
        """Обрабатывает перетаскивание книг из таблицы на узел папки в дереве."""
        if self._is_reader_op_running() or not book_ids:
            return False
        caps = self._get_active_reader_capabilities()
        if not caps.can_move_books:
            return False
        if getattr(self, "_reader_selected_folder_key", "") == READER_FOLDER_TRASH:
            return False
        target_node = find_folder_node(getattr(self, "_reader_folder_tree_nodes", ()), folder_key)
        if target_node is None or target_node.kind not in ("root", "folder"):
            return False
        id_set = {str(x) for x in book_ids if x}
        books = [
            b for b in (getattr(self, "_reader_books", ()) or ())
            if b.entry.object_id in id_set and str(b.entry.parent_id or "").strip().lower() != "trash"
        ]
        if not books:
            return False
        target_label = tr("reader.folder_root") if target_node.kind == "root" else target_node.path
        target_rel = "" if target_node.kind == "root" else target_node.path
        target_id = "" if target_node.kind == "root" else str(target_node.object_id or "")
        return self._execute_move_reader_books(books, target_label, target_rel, target_id)

    def upload_books_to_reader_folder(
        self,
        target_node: ReaderFolderNode | None = None,
        files: list[str] | None = None,
    ) -> bool:
        """Загружает выбранные локальные книги напрямую в указанную папку на ридере."""
        if self._is_reader_op_running():
            return False
        reader = self._get_active_reader()
        caps = self._get_active_reader_capabilities()
        if reader is None or not caps.can_upload_books:
            return False

        if target_node is None:
            sel = self._get_selected_reader_folder()
            if sel is not None and sel.kind in ("root", "folder"):
                target_node = sel

        if files is None:
            start_dir = self.app_settings.get("custom_output_dir") or os.path.expanduser("~")
            file_filter = (
                tr("reader.dlg_upload_filter_rm")
                if reader.kind == "remarkable"
                else tr("reader.dlg_upload_filter_all")
            )
            picked, _ = _rc_attr("QFileDialog", QFileDialog).getOpenFileNames(
                self,
                tr("reader.dlg_upload_books_title"),
                start_dir,
                file_filter,
            )
            if not picked:
                return False
            files = list(picked)
        else:
            files = [str(f) for f in files if f]
            if not files:
                return False

        if getattr(self, "_closing", False) or self._is_reader_op_running():
            return False

        cfg_snap = dict(getattr(self, "app_settings", None) or {})
        rm_transport = str(cfg_snap.get("remarkable_transport") or "usb_web").strip().lower()
        is_folder = target_node is not None and target_node.kind == "folder"
        target_rel = target_node.path if is_folder else ""
        target_id = str(target_node.object_id or "").strip() if is_folder else ""
        if reader.kind == "remarkable" and rm_transport == "usb_web":
            target_label = tr("reader.folder_root")
        else:
            target_label = target_rel or tr("reader.folder_root")
        scan_root = self._get_reader_scan_root() if reader.kind == "mtp" else ""

        cancel_ev = threading.Event()
        self._reader_op_cancel = cancel_ev
        self._set_reader_busy(True)
        if hasattr(self, "lbl_reader_status"):
            self.lbl_reader_status.setText(tr("reader.status_uploading_books", count=len(files)))

        def _work():
            if reader.kind == "folder":
                copied = upload_mounted_folder_books(reader, files, target_rel, cancel_event=cancel_ev)
                return len(copied)
            if reader.kind == "remarkable":
                rm_host = str(cfg_snap.get("remarkable_host") or REMARKABLE_DEFAULT_HOST).strip()
                if rm_transport == "ssh":
                    auto_restart = (
                        str(cfg_snap.get("remarkable_auto_restart_xochitl") or "false").strip().lower() == "true"
                    )
                    res = _rc_attr("sync_to_remarkable_ssh", sync_to_remarkable_ssh)(
                        files,
                        host=rm_host,
                        port=_parse_ssh_port(cfg_snap),
                        user=str(cfg_snap.get("remarkable_ssh_user") or "root"),
                        key_path=str(cfg_snap.get("remarkable_ssh_key") or ""),
                        parent_id=target_id,
                        auto_restart_xochitl=auto_restart,
                        dry_run=False,
                        cancel_event=cancel_ev,
                    )
                    return len(res.get("copied") or ())
                res = _rc_attr("sync_to_remarkable_usb_web", sync_to_remarkable_usb_web)(
                    files,
                    host=rm_host,
                    dry_run=False,
                    cancel_event=cancel_ev,
                )
                return len(res.get("copied") or ())
            mtp_folder = target_rel or scan_root or "documents/books"
            uploaded = 0
            with _rc_attr("MtpSession", MtpSession)(device_id=reader.device_id) as mtp:
                for fp in files:
                    if cancel_ev.is_set():
                        raise MtpCancelledError("Операция загрузки отменена.")
                    mtp.upload_file(fp, target_folder_path=mtp_folder, overwrite=True, cancel_event=cancel_ev)
                    uploaded += 1
            return uploaded

        worker = _rc_attr("BackgroundTaskWorker", BackgroundTaskWorker)(_work, parent=self)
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
                _rc_attr("show_themed_message", show_themed_message)(self, tr("common.error"), tr("reader.err_upload_books", e=err), "error")
                return
            if hasattr(self, "show_toast"):
                self.show_toast(
                    tr("reader.msg_upload_books_ok", count=int(res or 0), target=target_label),
                    kind="success",
                )
            self.refresh_reader_books(force=True)

        worker.finished_task.connect(_on_done)
        worker.finished.connect(worker.deleteLater)
        worker.start()
        return True

    def rename_selected_reader_book(self) -> bool:
        """Переименовывает выбранную книгу на ридере (USB-том / reMarkable SSH)."""
        if self._is_reader_op_running():
            return False
        reader = self._get_active_reader()
        books = self._get_selected_reader_books()
        caps = self._get_active_reader_capabilities()
        if reader is None or len(books) != 1 or not caps.can_rename_books:
            return False
        if getattr(self, "_reader_selected_folder_key", "") == READER_FOLDER_TRASH:
            return False

        book = books[0]
        new_name, ok = _rc_attr("ask_themed_text", ask_themed_text)(
            self,
            tr("reader.dlg_rename_book_title"),
            tr("reader.dlg_rename_book_prompt"),
            initial_text=book.entry.name,
        )
        if not ok:
            return False
        clean_name = str(new_name or "").strip()
        if not clean_name or clean_name == book.entry.name:
            return False
        if getattr(self, "_closing", False) or self._is_reader_op_running():
            return False

        cfg_snap = dict(getattr(self, "app_settings", None) or {})
        self._set_reader_busy(True)

        def _work():
            if reader.kind == "folder":
                new_abs = rename_mounted_folder_book(reader, book, clean_name)
                return os.path.basename(new_abs)
            _rc_attr("rename_remarkable_item_ssh", rename_remarkable_item_ssh)(book.entry.object_id, clean_name, settings=cfg_snap)
            return clean_name

        worker = _rc_attr("BackgroundTaskWorker", BackgroundTaskWorker)(_work, parent=self)
        self._reader_op_worker = worker

        def _on_done(res, err, w=worker):
            if getattr(self, "_reader_op_worker", None) is w:
                self._reader_op_worker = None
            if getattr(self, "_closing", False):
                return
            self._set_reader_busy(False)
            if err is not None:
                _rc_attr("show_themed_message", show_themed_message)(self, tr("common.error"), tr("reader.err_rename_book", e=err), "error")
                return
            if hasattr(self, "show_toast"):
                self.show_toast(tr("reader.msg_book_renamed", name=str(res or clean_name)), kind="success")
            self.refresh_reader_books(force=True)

        worker.finished_task.connect(_on_done)
        worker.finished.connect(worker.deleteLater)
        worker.start()
        return True

    def delete_selected_reader_books(self):
        if self._is_reader_op_running():
            return
        reader = self._get_active_reader()
        books = self._get_selected_reader_books()
        caps = self._get_active_reader_capabilities()
        if reader is None or not books or not caps.can_delete_books:
            return
        is_in_trash = (
            getattr(self, "_reader_selected_folder_key", "") == READER_FOLDER_TRASH
            and bool(caps.has_trash)
        )
        include_sidecars = (
            self.chk_reader_delete_sidecars.isChecked()
            if hasattr(self, "chk_reader_delete_sidecars")
            else True
        )
        if reader.kind == "remarkable":
            msg = tr(
                "reader.confirm_delete_permanent_rm" if is_in_trash else "reader.confirm_delete_trash_rm",
                count=len(books),
            )
        else:
            msg = tr("reader.confirm_delete", count=len(books))
        if not _rc_attr("show_themed_confirm", show_themed_confirm)(self, tr("common.warning"), msg):
            return
        if getattr(self, "_closing", False) or self._is_reader_op_running():
            return
        active_after = self._get_active_reader()
        if active_after is None or active_after.identity_key != reader.identity_key:
            return

        cfg_snap = dict(getattr(self, "app_settings", None) or {})
        cancel_ev = threading.Event()
        self._reader_op_cancel = cancel_ev
        self._set_reader_busy(True)
        if hasattr(self, "lbl_reader_status"):
            self.lbl_reader_status.setText(tr("reader.status_deleting", count=len(books)))

        deleted_ids: set[str] = set()

        def _work():
            if reader.kind == "folder":
                for bk in books:
                    if cancel_ev.is_set():
                        raise MtpCancelledError("Операция удаления отменена.")
                    delete_mounted_folder_book(bk, include_sidecars=include_sidecars)
                    deleted_ids.add(bk.entry.object_id)
                dev_info = None
                usage_path = getattr(reader, "mount_path", "") or reader.path
                if usage_path and os.path.exists(usage_path):
                    try:
                        du = shutil.disk_usage(usage_path)
                        dev_info = MtpDeviceInfo(
                            device_id=reader.device_id or usage_path,
                            friendly_name=reader.name,
                            storages=(
                                MtpStorageInfo(
                                    storage_id=usage_path,
                                    description=os.path.basename(usage_path) or usage_path,
                                    max_capacity=int(du.total),
                                    free_space=int(du.free),
                                ),
                            ),
                        )
                    except OSError:
                        dev_info = None
                return deleted_ids, dev_info
            if reader.kind == "remarkable":
                ids = [bk.entry.object_id for bk in books]
                done = _rc_attr("delete_remarkable_items_ssh", delete_remarkable_items_ssh)(
                    ids,
                    permanent=is_in_trash,
                    settings=cfg_snap,
                    cancel_event=cancel_ev,
                )
                deleted_ids.update(done)
                return deleted_ids, None
            with _rc_attr("MtpSession", MtpSession)(device_id=reader.device_id) as mtp:
                for bk in books:
                    if cancel_ev.is_set():
                        raise MtpCancelledError("Операция удаления отменена.")
                    mtp.delete_book(bk, include_sidecars=include_sidecars)
                    deleted_ids.add(bk.entry.object_id)
                dev_info = mtp.get_device_info(refresh=True)
                return deleted_ids, dev_info

        worker = _rc_attr("BackgroundTaskWorker", BackgroundTaskWorker)(_work, parent=self)
        self._reader_op_worker = worker

        def _apply_deleted(ids: set[str], dev_info=None):
            if ids:
                if reader.kind == "remarkable" and not is_in_trash:
                    updated_books: list[MtpBookItem] = []
                    for b in self._reader_books:
                        if b.entry.object_id in ids:
                            new_entry = _dc_replace(b.entry, parent_id="trash")
                            updated_books.append(_dc_replace(b, entry=new_entry))
                        else:
                            updated_books.append(b)
                    self._reader_books = updated_books
                else:
                    self._reader_books = [b for b in self._reader_books if b.entry.object_id not in ids]
                self._reader_book_match_keys = {b.match_key for b in self._reader_books if b.match_key}
            if dev_info is not None:
                self._update_reader_storage_ui(dev_info)
            if ids or dev_info is not None:
                self._populate_reader_folder_tree(self._reader_books, getattr(self, "_reader_folders", []))
                self._populate_reader_table(self._reader_books)
                self._refresh_reader_highlights_everywhere()

        def _on_done(res, err, w=worker):
            if getattr(self, "_reader_op_worker", None) is w:
                self._reader_op_worker = None
            if getattr(self, "_reader_op_cancel", None) is cancel_ev:
                self._reader_op_cancel = None
            if getattr(self, "_closing", False):
                return
            self._set_reader_busy(False)
            if err is not None:
                if deleted_ids:
                    _apply_deleted(deleted_ids)
                if isinstance(err, MtpCancelledError):
                    if hasattr(self, "lbl_reader_status"):
                        self.lbl_reader_status.setText(tr("reader.status_cancelled"))
                    return
                _rc_attr("show_themed_message", show_themed_message)(self, tr("common.error"), tr("reader.err_delete", e=err), "error")
                return
            done_ids, dev_info = res
            _apply_deleted(done_ids, dev_info)
            if done_ids and hasattr(self, "show_toast"):
                msg_key = (
                    "reader.msg_trashed_ok"
                    if (reader.kind == "remarkable" and not is_in_trash)
                    else "reader.msg_delete_ok"
                )
                self.show_toast(tr(msg_key, count=len(done_ids)), kind="success")

        worker.finished_task.connect(_on_done)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def download_selected_reader_books(self):
        if self._is_reader_op_running():
            return
        reader = self._get_active_reader()
        books = self._get_selected_reader_books()
        if reader is None or not books:
            return

        rm_tr = str((getattr(self, "app_settings", None) or {}).get("remarkable_transport") or "usb_web").strip().lower()

        def _default_dl_name(bk: MtpBookItem) -> str:
            nm = bk.entry.name
            if reader.kind == "remarkable" and not nm.lower().endswith((".pdf", ".epub")):
                ext = (bk.entry.extension or ".pdf") if rm_tr == "ssh" else ".pdf"
                return nm + ext
            return nm

        start_dir = self.app_settings.get("custom_output_dir") or os.path.expanduser("~")
        if len(books) == 1:
            default_fp = os.path.join(start_dir, _default_dl_name(books[0]))
            dest_path, _ = _rc_attr("QFileDialog", QFileDialog).getSaveFileName(self, tr("reader.dlg_save_book"), default_fp)
            if not dest_path:
                return
            targets = [(books[0], dest_path)]
        else:
            dest_dir = _rc_attr("QFileDialog", QFileDialog).getExistingDirectory(self, tr("reader.dlg_save_folder"), start_dir)
            if not dest_dir:
                return
            targets = [(bk, os.path.join(dest_dir, _default_dl_name(bk))) for bk in books]

        if getattr(self, "_closing", False) or self._is_reader_op_running():
            return
        active_after = self._get_active_reader()
        if active_after is None or active_after.identity_key != reader.identity_key:
            return

        cfg_snap = dict(getattr(self, "app_settings", None) or {})
        rm_transport = str(cfg_snap.get("remarkable_transport") or "usb_web").strip().lower()
        rm_host = str(cfg_snap.get("remarkable_host") or REMARKABLE_DEFAULT_HOST).strip()
        cancel_ev = threading.Event()
        self._reader_op_cancel = cancel_ev
        self._set_reader_busy(True)
        if hasattr(self, "lbl_reader_status"):
            self.lbl_reader_status.setText(tr("reader.status_downloading", count=len(targets)))

        def _work():
            saved = []
            if reader.kind == "folder":
                for bk, dst in targets:
                    if cancel_ev.is_set():
                        raise MtpCancelledError("Операция скачивания отменена.")
                    os.makedirs(os.path.dirname(os.path.abspath(dst)), exist_ok=True)
                    shutil.copy2(bk.entry.object_id, dst)
                    saved.append(dst)
                return saved
            if reader.kind == "remarkable":
                for bk, dst in targets:
                    if cancel_ev.is_set():
                        raise MtpCancelledError("Операция скачивания отменена.")
                    if rm_transport == "ssh":
                        _rc_attr("download_remarkable_ssh_book", download_remarkable_ssh_book)(
                            bk.entry.object_id,
                            dst,
                            settings=cfg_snap,
                            cancel_event=cancel_ev,
                        )
                    else:
                        _rc_attr("download_remarkable_usb_web_book", download_remarkable_usb_web_book)(
                            bk.entry.object_id,
                            dst,
                            host=rm_host,
                            cancel_event=cancel_ev,
                        )
                    saved.append(dst)
                return saved
            with _rc_attr("MtpSession", MtpSession)(device_id=reader.device_id) as mtp:
                for bk, dst in targets:
                    if cancel_ev.is_set():
                        raise MtpCancelledError("Операция скачивания отменена.")
                    mtp.download_file(
                        bk.entry.object_id,
                        dst,
                        progress_cb=lambda _sent, _tot: not cancel_ev.is_set(),
                    )
                    saved.append(dst)
                return saved

        worker = _rc_attr("BackgroundTaskWorker", BackgroundTaskWorker)(_work, parent=self)
        self._reader_op_worker = worker

        def _on_done(res, err, w=worker):
            if getattr(self, "_reader_op_worker", None) is w:
                self._reader_op_worker = None
            if getattr(self, "_reader_op_cancel", None) is cancel_ev:
                self._reader_op_cancel = None
            if getattr(self, "_closing", False):
                return
            self._set_reader_busy(False)
            self.apply_reader_filter()
            if err is not None:
                if isinstance(err, MtpCancelledError):
                    if hasattr(self, "lbl_reader_status"):
                        self.lbl_reader_status.setText(tr("reader.status_cancelled"))
                    return
                _rc_attr("show_themed_message", show_themed_message)(self, tr("common.error"), tr("reader.err_download", e=err), "error")
                return
            msg_txt = tr("reader.msg_download_ok", count=len(res))
            if hasattr(self, "show_toast"):
                self.show_toast(msg_txt, kind="success")
            else:
                _rc_attr("show_themed_message", show_themed_message)(self, tr("common.success"), msg_txt, "info")

        worker.finished_task.connect(_on_done)
        worker.finished.connect(worker.deleteLater)
        worker.start()
