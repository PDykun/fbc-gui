"""Тематический диалог предварительной загрузки модели в Ollama (POST /api/pull)."""

from __future__ import annotations

import threading
from typing import Any

from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtWidgets import (
    QComboBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
)

from core.ai.client import (
    OLLAMA_RECOMMENDED_LLM_MODELS,
    OLLAMA_RECOMMENDED_TTS_MODELS,
    pull_ollama_model,
)
from core.ai.http import AiCancelledError
from core.i18n import tr
from core.workers import stop_qthread_safely
from ui.dialogs.common import _format_bytes_human, apply_themed_dialog_style, show_themed_message


class _OllamaPullWorker(QThread):
    """Фоновый поток загрузки модели в Ollama через потоковый /api/pull."""

    progress = pyqtSignal(str, int, int)  # status, completed_bytes, total_bytes
    finished_pull = pyqtSignal(bool, bool, str)  # ok, cancelled, message

    def __init__(
        self,
        app_settings: dict[str, Any],
        model: str,
        *,
        base_url: str = "",
        parent=None,
    ):
        super().__init__(parent)
        self._app_settings = dict(app_settings or {})
        self._model = str(model or "").strip()
        self._base_url = str(base_url or "").strip()
        self._cancel_event = threading.Event()

    def cancel(self) -> None:
        self._cancel_event.set()
        self.requestInterruption()

    def run(self) -> None:
        try:
            status = pull_ollama_model(
                self._app_settings,
                self._model,
                base_url=self._base_url,
                progress_cb=lambda st, done, tot: self.progress.emit(st, int(done), int(tot)),
                cancel_event=self._cancel_event,
            )
            if not self._cancel_event.is_set() and not self.isInterruptionRequested():
                self.finished_pull.emit(True, False, status or "success")
        except AiCancelledError:
            self.finished_pull.emit(False, True, "")
        except Exception as e:
            if not self._cancel_event.is_set() and not self.isInterruptionRequested():
                self.finished_pull.emit(False, False, str(e))


class OllamaPullDialog(QDialog):
    """Диалог выбора и скачивания модели в локальный сервер Ollama."""

    def __init__(
        self,
        parent,
        app_settings: dict[str, Any] | None = None,
        *,
        mode: str = "llm",
        base_url: str = "",
        initial_model: str = "",
    ):
        super().__init__(parent)
        self._app_settings = dict(app_settings or {})
        self._mode = "tts" if str(mode or "").strip().lower() == "tts" else "llm"
        self._base_url = str(base_url or "").strip()
        self._closing = False
        self._worker: _OllamaPullWorker | None = None
        self._pulled_model = ""

        self.setWindowTitle(tr("settings.dlg_ollama_pull_title"))
        apply_themed_dialog_style(self, parent)
        self.setModal(True)
        self.resize(520, 240)
        self.setMinimumWidth(440)

        self._build_ui(initial_model)

    def pulled_model(self) -> str:
        return self._pulled_model

    def _build_ui(self, initial_model: str) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 16)
        root.setSpacing(12)

        hdr = QLabel(
            tr("settings.dlg_ollama_pull_hdr_tts")
            if self._mode == "tts"
            else tr("settings.dlg_ollama_pull_hdr_llm")
        )
        hdr.setObjectName("SectionHeader")
        root.addWidget(hdr)

        desc = QLabel(
            tr("settings.dlg_ollama_pull_desc_tts")
            if self._mode == "tts"
            else tr("settings.dlg_ollama_pull_desc_llm")
        )
        desc.setObjectName("RowDesc")
        desc.setWordWrap(True)
        root.addWidget(desc)

        row = QHBoxLayout()
        row.setSpacing(8)
        lbl_model = QLabel(tr("settings.dlg_ollama_pull_lbl_model"))
        lbl_model.setObjectName("RowDesc")
        self.model_combo = QComboBox()
        self.model_combo.setEditable(True)
        self.model_combo.setMinimumWidth(260)
        presets = (
            OLLAMA_RECOMMENDED_TTS_MODELS
            if self._mode == "tts"
            else OLLAMA_RECOMMENDED_LLM_MODELS
        )
        for m in presets:
            self.model_combo.addItem(m)
        clean_init = str(initial_model or "").strip()
        if clean_init:
            self.model_combo.setCurrentText(clean_init)
        elif presets:
            self.model_combo.setCurrentIndex(0)
        row.addWidget(lbl_model)
        row.addWidget(self.model_combo, 1)
        root.addLayout(row)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 1000)
        self.progress_bar.setValue(0)
        self.progress_bar.setVisible(False)
        root.addWidget(self.progress_bar)

        self.lbl_status = QLabel(tr("settings.dlg_ollama_pull_ready"))
        self.lbl_status.setObjectName("RowDesc")
        self.lbl_status.setWordWrap(True)
        root.addWidget(self.lbl_status)

        root.addStretch(1)

        footer = QHBoxLayout()
        footer.addStretch(1)
        self.btn_close = QPushButton(tr("common.cancel"))
        self.btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_close.clicked.connect(self.reject)
        footer.addWidget(self.btn_close)

        self.btn_pull = QPushButton(tr("settings.btn_ollama_pull_start"))
        self.btn_pull.setObjectName("AccentButton")
        self.btn_pull.setProperty("variant", "primary")
        self.btn_pull.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_pull.clicked.connect(self._on_toggle_pull)
        footer.addWidget(self.btn_pull)
        root.addLayout(footer)

    def _on_toggle_pull(self) -> None:
        if self._closing:
            return
        if self._worker is not None:
            self._worker.cancel()
            self.lbl_status.setText(tr("settings.dlg_ollama_pull_cancelling"))
            return

        model = self.model_combo.currentText().strip()
        if not model:
            show_themed_message(self, tr("common.warning"), tr("settings.err_ollama_model_empty"), "warning")
            return

        self.model_combo.setEnabled(False)
        self.progress_bar.setRange(0, 0)
        self.progress_bar.setVisible(True)
        self.btn_pull.setText(tr("settings.btn_ollama_pull_stop"))
        self.lbl_status.setText(tr("settings.dlg_ollama_pull_starting", model=model))

        worker = _OllamaPullWorker(
            self._app_settings,
            model,
            base_url=self._base_url,
            parent=self,
        )
        self._worker = worker
        worker.progress.connect(self._on_progress)
        worker.finished_pull.connect(lambda ok, cancelled, msg, m=model: self._on_done(ok, cancelled, msg, m))
        worker.finished.connect(self._on_worker_finished)
        worker.start()

    def _on_progress(self, status: str, completed: int, total: int) -> None:
        if self._closing:
            return
        if total > 0:
            self.progress_bar.setRange(0, 1000)
            pct = max(0, min(1000, int(round((completed / total) * 1000))))
            self.progress_bar.setValue(pct)
            self.lbl_status.setText(
                f"{status}: {_format_bytes_human(completed)} / {_format_bytes_human(total)}"
            )
        else:
            self.progress_bar.setRange(0, 0)
            if status:
                self.lbl_status.setText(status)

    def _on_done(self, ok: bool, cancelled: bool, message: str, model: str) -> None:
        if self._closing:
            return
        if cancelled:
            self.progress_bar.setVisible(False)
            self.lbl_status.setText(tr("settings.dlg_ollama_pull_cancelled"))
            return
        if not ok:
            self.progress_bar.setVisible(False)
            self.lbl_status.setText(tr("settings.dlg_ollama_pull_err", e=message or "unknown"))
            show_themed_message(
                self,
                tr("common.error"),
                tr("settings.dlg_ollama_pull_err", e=message or "unknown"),
                "error",
            )
            return
        self._pulled_model = model
        self.progress_bar.setRange(0, 1000)
        self.progress_bar.setValue(1000)
        self.lbl_status.setText(tr("settings.dlg_ollama_pull_ok", model=model))
        show_themed_message(
            self,
            tr("common.success"),
            tr("settings.dlg_ollama_pull_ok", model=model),
            "info",
        )
        self.accept()

    def _on_worker_finished(self) -> None:
        worker = self.sender()
        if self._worker is worker:
            self._worker = None
        if not self._closing:
            self.model_combo.setEnabled(True)
            self.btn_pull.setText(tr("settings.btn_ollama_pull_start"))
        if worker is not None:
            try:
                worker.deleteLater()
            except RuntimeError:
                pass

    def _stop_worker(self) -> None:
        self._closing = True
        worker = self._worker
        self._worker = None
        if worker is not None:
            stopped = stop_qthread_safely(worker, timeout_ms=250, label="_OllamaPullWorker")
            if stopped:
                try:
                    worker.setParent(None)
                    worker.deleteLater()
                except RuntimeError:
                    pass

    def done(self, result: int) -> None:
        self._stop_worker()
        super().done(result)

    def closeEvent(self, event) -> None:
        self._stop_worker()
        super().closeEvent(event)
