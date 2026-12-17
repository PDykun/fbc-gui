"""Единый оркестратор фоновых QThread-воркеров очереди конвертера с защитой reentrancy и _closing."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QWidget

from core.i18n import tr
from core.workers import BackgroundTaskWorker, FileImportWorker, ProgressTaskWorker
from ui.dialogs import ImportProgressDialog, show_themed_message


class QueueTaskRunner:
    """Координирует запуск и жизненный цикл фоновых задач очереди (bg, progress, latest-wins, import)."""

    def __init__(self, host: Any) -> None:
        self._host = host
        self._channel_req_ids: dict[str, int] = {}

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

    def is_bg_running(self) -> bool:
        return self._is_worker_running(getattr(self._host, "_bg_task_worker", None))

    def is_import_running(self) -> bool:
        return self._is_worker_running(getattr(self._host, "_import_worker", None))

    def _warn_busy(self) -> None:
        show_themed_message(
            self._parent_widget(),
            tr("common.warning"),
            tr("common.busy_workers_warning"),
            "warning",
        )

    def run_bg(
        self,
        work: Callable[[], Any],
        on_done: Callable[[Any, Exception | None], None],
    ) -> bool:
        """Запускает одиночную фоновую задачу очереди с защитой от повторного входа и закрытия окна."""
        if self.is_closing():
            return False
        if self.is_bg_running():
            self._warn_busy()
            return False

        parent_w = self._parent_widget()
        worker = BackgroundTaskWorker(work, parent=parent_w)
        self._host._bg_task_worker = worker

        def _handle_done(result: Any, error: Exception | None, w: BackgroundTaskWorker = worker) -> None:
            if getattr(self._host, "_bg_task_worker", None) is w:
                self._host._bg_task_worker = None
            if self.is_closing():
                return
            on_done(result, error)

        worker.finished_task.connect(_handle_done)
        worker.finished.connect(worker.deleteLater)
        worker.start()
        return True

    def run_progress(
        self,
        work: Callable[[Callable[..., None], Any], Any],
        on_done: Callable[[Any, bool, Exception | None], None],
        *,
        title: str,
        initial_status: str,
        icon: str = "gear",
    ) -> ProgressTaskWorker | None:
        """Запускает отменяемую фоновую задачу с отложенным модальным индикатором прогресса."""
        if self.is_closing():
            return None
        if self.is_bg_running():
            self._warn_busy()
            return None

        parent_w = self._parent_widget()
        worker = ProgressTaskWorker(work, parent=parent_w)
        self._host._bg_task_worker = worker
        prog_dlg: ImportProgressDialog | None = None
        dlg_timer: QTimer | None = None

        if parent_w is not None:
            prog_dlg = ImportProgressDialog(
                parent_w,
                title=title,
                initial_status=initial_status,
                cancelling_text=tr("converter.progress_stopping"),
                progress_key="converter.progress_item",
                icon=icon,
            )
            self._host._bg_progress_dlg = prog_dlg
            worker.progress.connect(prog_dlg.update_progress)
            prog_dlg.cancel_requested.connect(worker.cancel)
            dlg_timer = QTimer(parent_w)
            dlg_timer.setSingleShot(True)
            self._host._bg_progress_timer = dlg_timer

            def _show_dlg(w: ProgressTaskWorker = worker, d: ImportProgressDialog = prog_dlg) -> None:
                try:
                    if not self.is_closing() and w.isRunning() and not d.isVisible():
                        d.open()
                except RuntimeError:
                    pass

            dlg_timer.timeout.connect(_show_dlg)
            dlg_timer.start(180)

        def _handle_done(
            result: Any,
            cancelled: bool,
            error: Exception | None,
            w: ProgressTaskWorker = worker,
            d: ImportProgressDialog | None = prog_dlg,
            tm: QTimer | None = dlg_timer,
        ) -> None:
            if getattr(self._host, "_bg_task_worker", None) is w:
                self._host._bg_task_worker = None
            if tm is not None:
                try:
                    if tm.isActive():
                        tm.stop()
                except RuntimeError:
                    pass
            if d is not None:
                if getattr(self._host, "_bg_progress_dlg", None) is d:
                    self._host._bg_progress_dlg = None
                try:
                    d.finish_and_close()
                    d.deleteLater()
                except RuntimeError:
                    pass
            if self.is_closing():
                return
            on_done(result, bool(cancelled), error)

        worker.finished_task.connect(_handle_done)
        worker.finished.connect(worker.deleteLater)
        worker.start()
        return worker

    def run_latest_bg(
        self,
        channel: str,
        work: Callable[[], Any],
        on_done: Callable[[Any, Exception | None], None],
    ) -> BackgroundTaskWorker | None:
        """Запускает неблокирующую задачу по схеме latest-wins: устаревшие результаты отбрасываются."""
        if self.is_closing():
            return None

        req_id = self._channel_req_ids.get(channel, 0) + 1
        self._channel_req_ids[channel] = req_id
        if channel == "inspect":
            self._host._inspect_req_id = req_id

        workers_set = getattr(self._host, "_inspect_workers", None)
        if workers_set is None:
            workers_set = set()
            self._host._inspect_workers = workers_set

        worker = BackgroundTaskWorker(work, parent=self._parent_widget())
        workers_set.add(worker)

        def _handle_done(
            result: Any,
            error: Exception | None,
            w: BackgroundTaskWorker = worker,
            rid: int = req_id,
            ch: str = channel,
        ) -> None:
            workers_set.discard(w)
            if self.is_closing() or rid != self._channel_req_ids.get(ch, 0):
                return
            on_done(result, error)

        worker.finished_task.connect(_handle_done)
        worker.finished.connect(worker.deleteLater)
        worker.start()
        return worker

    def run_import(
        self,
        filepaths: list[str],
        existing_keys: set[str],
        on_finished: Callable[[list[dict[str, Any]], bool, list[Any]], None],
        *,
        explicit_entries: list[dict[str, Any]] | None = None,
        library_metadata_policy: str | None = None,
    ) -> bool:
        """Запускает FileImportWorker с отложенным диалогом прогресса и защитой reentrancy."""
        if self.is_closing() or self.is_import_running():
            return False

        parent_w = self._parent_widget()
        dlg = ImportProgressDialog(parent_w)
        self._host._import_progress_dlg = dlg

        worker_kwargs: dict[str, Any] = {
            "parent": parent_w,
            "pdf_import_mode": str((getattr(self._host, "app_settings", None) or {}).get("pdf_import_mode", "auto")),
        }
        if explicit_entries is not None:
            worker_kwargs["explicit_entries"] = explicit_entries
        if library_metadata_policy is not None:
            worker_kwargs["library_metadata_policy"] = library_metadata_policy
        worker = FileImportWorker(list(filepaths), existing_keys, **worker_kwargs)
        self._host._import_worker = worker

        worker.progress.connect(dlg.update_progress)
        dlg.cancel_requested.connect(self.cancel_import)
        worker.finished_import.connect(on_finished)
        worker.finished.connect(worker.deleteLater)

        timer = QTimer(parent_w)
        timer.setSingleShot(True)
        timer.timeout.connect(self.show_import_progress_dialog)
        self._host._import_dlg_timer = timer
        timer.start(180)

        worker.start()
        return True

    def cancel_import(self) -> None:
        """Безопасно запрашивает прерывание активного FileImportWorker."""
        worker = getattr(self._host, "_import_worker", None)
        if worker is not None:
            try:
                worker.requestInterruption()
            except RuntimeError:
                pass

    def show_import_progress_dialog(self) -> None:
        """Открывает диалог прогресса импорта, если воркер ещё активен и окно не закрывается."""
        if self.is_closing():
            return
        dlg = getattr(self._host, "_import_progress_dlg", None)
        if self.is_import_running() and dlg is not None:
            try:
                if not dlg.isVisible():
                    dlg.open()
            except RuntimeError:
                pass
