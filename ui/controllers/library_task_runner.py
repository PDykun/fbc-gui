"""Единый оркестратор фоновых QThread-воркеров локальной библиотеки с защитой _closing и reentrancy."""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any

from PyQt6.QtCore import QObject, QTimer
from PyQt6.QtWidgets import QWidget

from core.i18n import tr
from core.workers import BackgroundTaskWorker, FileImportWorker, InpxIndexWorker, stop_qthread_safely
from ui.dialogs import ImportProgressDialog

_CHANNEL_REQ_ATTRS: dict[str, str] = {
    "left": "_lib_left_req_id",
    "books": "_lib_books_req_id",
    "adv": "_lib_adv_req_id",
    "resolve": "_lib_resolve_req_id",
    "preview": "_lib_preview_req_id",
    "backup": "_lib_backup_req_id",
    "switch_db": "_lib_switch_db_req_id",
}

_PREVIEW_CHANNELS = frozenset({"preview", "_lib_preview_req_id"})


class LibraryTaskRunner:
    """Координирует жизненный цикл фоновых задач библиотеки (запросы, превью, I/O, индексация, импорт)."""

    def __init__(
        self,
        host: Any,
        *,
        bg_worker_factory: Callable[[], type[Any]] | None = None,
    ) -> None:
        self._host = host
        self._bg_worker_factory = bg_worker_factory or (lambda: BackgroundTaskWorker)
        self._channel_cancel_events: dict[str, threading.Event] = {}

    def _parent_qobject(self) -> QObject | None:
        return self._host if isinstance(self._host, QObject) else None

    def _parent_widget(self) -> QWidget | None:
        return self._host if isinstance(self._host, QWidget) else None

    def is_closing(self) -> bool:
        return bool(getattr(self._host, "_closing", False))

    @staticmethod
    def _is_worker_running(worker: Any) -> bool:
        if worker is None:
            return False
        try:
            return bool(worker.isRunning())
        except RuntimeError:
            return False

    def is_indexing_running(self) -> bool:
        return self._is_worker_running(getattr(self._host, "_inpx_index_worker", None))

    def is_import_running(self) -> bool:
        return self._is_worker_running(getattr(self._host, "_import_worker", None))

    @staticmethod
    def _req_attr_for_channel(channel: str) -> str:
        if channel in _CHANNEL_REQ_ATTRS:
            return _CHANNEL_REQ_ATTRS[channel]
        if channel.startswith("_"):
            return channel
        return f"_lib_{channel}_req_id"

    def invalidate_channel(self, channel: str) -> int:
        """Инкрементирует счётчик запросов канала и сигнализирует отмену предыдущей задаче канала."""
        attr = self._req_attr_for_channel(channel)
        prev_ev = self._channel_cancel_events.pop(attr, None)
        if prev_ev is not None:
            prev_ev.set()
        req_id = int(getattr(self._host, attr, 0) or 0) + 1
        setattr(self._host, attr, req_id)
        return req_id

    def _get_worker_registry(self, is_preview: bool) -> set[Any]:
        attr = "_lib_preview_workers" if is_preview else "_lib_query_workers"
        registry = getattr(self._host, attr, None)
        if registry is None:
            registry = set()
            setattr(self._host, attr, registry)
        return registry

    def run_latest_query(
        self,
        channel: str,
        work: Callable[[], Any],
        on_done: Callable[[Any, Exception | None], None],
        *,
        allow_during_indexing: bool = False,
        cancel_event: threading.Event | None = None,
    ) -> bool:
        """Запускает фоновую задачу по схеме latest-wins с защитой от _closing и reentrancy."""
        if self.is_closing():
            return False
        if not allow_during_indexing and self.is_indexing_running():
            return False

        attr = self._req_attr_for_channel(channel)
        req_id = self.invalidate_channel(channel)
        if cancel_event is not None:
            self._channel_cancel_events[attr] = cancel_event
        is_preview = channel in _PREVIEW_CHANNELS
        registry = self._get_worker_registry(is_preview)

        worker_cls = self._bg_worker_factory()
        worker = worker_cls(work, parent=self._parent_qobject())
        registry.add(worker)
        if is_preview:
            self._host._lib_preview_worker = worker

        def _handle(res: Any, err: Exception | None, rid: int = req_id, req_attr: str = attr) -> None:
            if self.is_closing() or rid != getattr(self._host, req_attr, 0):
                return
            on_done(res, err)

        def _cleanup(
            w: Any = worker,
            preview_flag: bool = is_preview,
            req_attr: str = attr,
            ev: threading.Event | None = cancel_event,
        ) -> None:
            if ev is not None and self._channel_cancel_events.get(req_attr) is ev:
                self._channel_cancel_events.pop(req_attr, None)
            reg_attr = "_lib_preview_workers" if preview_flag else "_lib_query_workers"
            reg = getattr(self._host, reg_attr, None)
            if reg is not None:
                reg.discard(w)
            if preview_flag and getattr(self._host, "_lib_preview_worker", None) is w:
                self._host._lib_preview_worker = None
            try:
                w.deleteLater()
            except RuntimeError:
                pass

        worker.finished_task.connect(_handle)
        worker.finished.connect(_cleanup)
        worker.start()
        return True

    def drain_all_workers(self, timeout_ms: int = 2500) -> None:
        """Инвалидирует все каналы и дожидается завершения всех активных воркеров (запросы + превью)."""
        preview_timer = getattr(self._host, "_lib_preview_timer", None)
        if preview_timer is not None:
            try:
                if preview_timer.isActive():
                    preview_timer.stop()
            except RuntimeError:
                pass

        for channel in _CHANNEL_REQ_ATTRS:
            self.invalidate_channel(channel)
        for ev in list(self._channel_cancel_events.values()):
            ev.set()
        self._channel_cancel_events.clear()

        workers: list[Any] = []
        seen: set[int] = set()
        for attr in ("_lib_query_workers", "_lib_preview_workers"):
            for worker in list(getattr(self._host, attr, None) or ()):
                if id(worker) not in seen:
                    seen.add(id(worker))
                    workers.append(worker)
        single_preview = getattr(self._host, "_lib_preview_worker", None)
        if single_preview is not None and id(single_preview) not in seen:
            workers.append(single_preview)

        for worker in workers:
            stop_qthread_safely(worker, timeout_ms=int(timeout_ms), label="library_worker")

    def start_indexing(
        self,
        db_path: str,
        inpx_path: str,
        on_finished: Callable[[bool, Any, bool], None],
        *,
        status_text: str = "",
        before_start: Callable[[], None] | None = None,
        compilations_path: str = "",
        seven_zip_path: str = "",
    ) -> bool:
        """Запускает InpxIndexWorker с дренажем всех воркеров, защитой reentrancy и диалогом прогресса."""
        if self.is_closing() or self.is_indexing_running():
            return False

        self.drain_all_workers()
        if before_start is not None:
            before_start()

        parent_w = self._parent_widget()
        dlg: ImportProgressDialog | None = None
        dlg_timer: QTimer | None = None
        if parent_w is not None:
            dlg = ImportProgressDialog(parent_w)
            dlg.setWindowTitle(tr("library.index_progress_title"))
            if status_text:
                dlg.lbl_status.setText(status_text)
            self._host._inpx_progress_dlg = dlg

        worker = InpxIndexWorker(
            db_path,
            inpx_path,
            parent=self._parent_qobject(),
            compilations_path=compilations_path,
            seven_zip_path=seven_zip_path,
        )
        self._host._inpx_index_worker = worker

        if dlg is not None:
            worker.progress.connect(dlg.update_progress)
            dlg.cancel_requested.connect(self.cancel_indexing)
            dlg_timer = QTimer(parent_w)
            dlg_timer.setSingleShot(True)

            def _show_dlg(w: InpxIndexWorker = worker, d: ImportProgressDialog = dlg) -> None:
                try:
                    if not self.is_closing() and w.isRunning() and not d.isVisible():
                        d.open()
                except RuntimeError:
                    pass

            dlg_timer.timeout.connect(_show_dlg)
            self._host._inpx_dlg_timer = dlg_timer
            dlg_timer.start(220)

        def _handle_finished(
            ok: bool,
            payload: Any,
            cancelled: bool,
            w: InpxIndexWorker = worker,
            d: ImportProgressDialog | None = dlg,
            tm: QTimer | None = dlg_timer,
        ) -> None:
            if getattr(self._host, "_inpx_index_worker", None) is w:
                self._host._inpx_index_worker = None
            if tm is not None:
                try:
                    if tm.isActive():
                        tm.stop()
                except RuntimeError:
                    pass
            if d is not None:
                if getattr(self._host, "_inpx_progress_dlg", None) is d:
                    self._host._inpx_progress_dlg = None
                try:
                    d.finish_and_close()
                    d.deleteLater()
                except RuntimeError:
                    pass
            if self.is_closing():
                return
            on_finished(ok, payload, cancelled)

        worker.finished_index.connect(_handle_finished)
        worker.finished.connect(worker.deleteLater)
        worker.start()
        return True

    def cancel_indexing(self) -> None:
        """Безопасно отменяет активный InpxIndexWorker."""
        worker = getattr(self._host, "_inpx_index_worker", None)
        if worker is not None:
            try:
                worker.cancel()
            except RuntimeError:
                pass

    def start_import_for_reader(
        self,
        explicit_entries: list[dict[str, Any]],
        *,
        library_metadata_policy: str,
        on_loaded: Callable[[list[dict[str, Any]], bool, list[Any]], None],
    ) -> bool:
        """Запускает FileImportWorker для отправки книг из библиотеки на ридер с защитой reentrancy."""
        if self.is_closing() or self.is_import_running():
            return False

        parent_w = self._parent_widget()
        dlg: ImportProgressDialog | None = None
        dlg_timer: QTimer | None = None
        if parent_w is not None:
            dlg = ImportProgressDialog(parent_w)
            self._host._import_progress_dlg = dlg

        worker = FileImportWorker(
            [],
            set(),
            parent=self._parent_qobject(),
            explicit_entries=explicit_entries,
            library_metadata_policy=library_metadata_policy,
            pdf_import_mode=str((getattr(self._host, "app_settings", None) or {}).get("pdf_import_mode", "auto")),
        )
        self._host._import_worker = worker

        if dlg is not None:
            worker.progress.connect(dlg.update_progress)
            dlg.cancel_requested.connect(self.cancel_import)
            dlg_timer = QTimer(parent_w)
            dlg_timer.setSingleShot(True)

            def _show_dlg(w: FileImportWorker = worker, d: ImportProgressDialog = dlg) -> None:
                try:
                    if not self.is_closing() and w.isRunning() and not d.isVisible():
                        d.open()
                except RuntimeError:
                    pass

            dlg_timer.timeout.connect(_show_dlg)
            self._host._import_dlg_timer = dlg_timer
            dlg_timer.start(180)

        def _handle_loaded(
            imported_items: list[dict[str, Any]],
            cancelled: bool,
            skipped_items: list[Any] | None = None,
            w: FileImportWorker = worker,
            d: ImportProgressDialog | None = dlg,
            tm: QTimer | None = dlg_timer,
        ) -> None:
            if getattr(self._host, "_import_worker", None) is w:
                self._host._import_worker = None
            if tm is not None:
                try:
                    if tm.isActive():
                        tm.stop()
                except RuntimeError:
                    pass
            if d is not None:
                if getattr(self._host, "_import_progress_dlg", None) is d:
                    self._host._import_progress_dlg = None
                try:
                    d.finish_and_close()
                    d.deleteLater()
                except RuntimeError:
                    pass
            if self.is_closing():
                return
            on_loaded(imported_items, bool(cancelled), list(skipped_items or []))

        worker.finished_import.connect(_handle_loaded)
        worker.finished.connect(worker.deleteLater)
        worker.start()
        return True

    def cancel_import(self) -> None:
        """Безопасно прерывает активный FileImportWorker."""
        worker = getattr(self._host, "_import_worker", None)
        if worker is not None:
            try:
                worker.requestInterruption()
            except RuntimeError:
                pass
