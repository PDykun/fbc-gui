"""Тематический диалог озвучки книги в аудиокнигу .m4b с главами и обложкой."""

from __future__ import annotations

import os
import threading

from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
)

from core.ai.http import AiCancelledError
from core.ai.tts import (
    TTS_BITRATES,
    AudiobookResult,
    export_book_to_m4b,
    find_ffmpeg_binary,
)
from core.ai.xray import ChapterChunk, extract_fb2_chapters
from core.i18n import tr
from ui.dialogs.common import apply_themed_dialog_style, show_themed_message
from ui.theme import FormatComboBox


class _AudiobookWorker(QThread):
    """Фоновый поток озвучки книги и сборки .m4b."""

    progress = pyqtSignal(int, int, str)
    finished_m4b = pyqtSignal(object, bool, str)  # AudiobookResult | None, cancelled, error

    def __init__(
        self,
        xml_bytes: bytes,
        output_path: str,
        app_settings: dict,
        *,
        engine: str,
        voice: str,
        speed: float,
        bitrate: str,
        chapter_indices: list[int],
        cover_bytes: bytes | None,
        use_cover_studio: bool,
        fonts_dir: str | None,
        parent=None,
    ):
        super().__init__(parent)
        self._xml_bytes = xml_bytes
        self._output_path = output_path
        self._app_settings = dict(app_settings or {})
        self._engine = engine
        self._voice = voice
        self._speed = speed
        self._bitrate = bitrate
        self._chapter_indices = list(chapter_indices)
        self._cover_bytes = cover_bytes
        self._use_cover_studio = bool(use_cover_studio)
        self._fonts_dir = fonts_dir
        self._cancel_event = threading.Event()

    def cancel(self) -> None:
        self._cancel_event.set()
        self.requestInterruption()

    def run(self) -> None:
        try:
            res = export_book_to_m4b(
                self._xml_bytes,
                self._output_path,
                self._app_settings,
                engine=self._engine,
                voice=self._voice,
                speed=self._speed,
                bitrate=self._bitrate,
                chapter_indices=self._chapter_indices,
                cover_bytes=self._cover_bytes,
                use_cover_studio_if_missing=self._use_cover_studio,
                fonts_dir=self._fonts_dir,
                progress_callback=lambda cur, tot, title: self.progress.emit(cur, tot, title),
                cancel_event=self._cancel_event,
            )
            if not self._cancel_event.is_set() and not self.isInterruptionRequested():
                self.finished_m4b.emit(res, False, "")
        except AiCancelledError:
            self.finished_m4b.emit(None, True, "")
        except Exception as e:
            if not self._cancel_event.is_set() and not self.isInterruptionRequested():
                self.finished_m4b.emit(None, False, str(e))


class AudiobookDialog(QDialog):
    """Диалог настройки и экспорта книги в аудиокнигу .m4b с главами и обложкой."""

    def __init__(
        self,
        parent,
        book_label: str,
        xml_bytes: bytes,
        *,
        default_output_path: str = "",
        cover_bytes: bytes | None = None,
        app_settings: dict | None = None,
        fonts_dir: str | None = None,
    ):
        super().__init__(parent)
        self._book_label = book_label or ""
        self._xml_bytes = xml_bytes
        self._cover_bytes = cover_bytes
        self._app_settings = dict(app_settings or {})
        self._fonts_dir = fonts_dir
        self._closing = False
        self._worker: _AudiobookWorker | None = None
        self._result: AudiobookResult | None = None

        try:
            _title, _lang, self._chapters = extract_fb2_chapters(xml_bytes)
        except Exception:
            self._chapters: list[ChapterChunk] = []

        self.setWindowTitle(tr("audiobook.title"))
        apply_themed_dialog_style(self, parent)
        self.setModal(True)
        self.resize(760, 580)
        self.setMinimumSize(640, 480)

        self._build_ui(default_output_path)

    def _build_ui(self, default_output_path: str) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 16)
        root.setSpacing(12)

        hdr = QLabel(f"{tr('audiobook.header')} — {self._book_label}")
        hdr.setObjectName("SectionHeader")
        root.addWidget(hdr)

        sub = QLabel(tr("audiobook.subtitle"))
        sub.setObjectName("RowDesc")
        sub.setWordWrap(True)
        root.addWidget(sub)

        # Строка 1: Движок + Голос
        row1 = QHBoxLayout()
        row1.setSpacing(10)
        lbl_eng = QLabel(tr("audiobook.lbl_engine"))
        lbl_eng.setObjectName("RowDesc")
        self.combo_engine = FormatComboBox()
        for lbl_k, val in (
            ("settings.opt_ai_tts_kokoro", "kokoro"),
            ("settings.opt_ai_tts_piper", "piper"),
            ("settings.opt_ai_tts_silero", "silero"),
            ("settings.opt_ai_tts_edge", "edge_tts"),
            ("settings.opt_ai_tts_system", "system"),
        ):
            self.combo_engine.addItem(tr(lbl_k), val)
        cur_eng = str(self._app_settings.get("ai_tts_engine") or "kokoro").strip().lower()
        idx = self.combo_engine.findData(cur_eng)
        if idx >= 0:
            self.combo_engine.setCurrentIndex(idx)

        lbl_voice = QLabel(tr("audiobook.lbl_voice"))
        lbl_voice.setObjectName("RowDesc")
        self.edit_voice = QLineEdit(str(self._app_settings.get("ai_tts_voice") or ""))
        self.edit_voice.setPlaceholderText(tr("settings.ph_ai_tts_voice"))

        row1.addWidget(lbl_eng)
        row1.addWidget(self.combo_engine, 1)
        row1.addWidget(lbl_voice)
        row1.addWidget(self.edit_voice, 1)
        root.addLayout(row1)

        # Строка 2: Скорость + Битрейт + Cover Studio
        row2 = QHBoxLayout()
        row2.setSpacing(10)
        lbl_speed = QLabel(tr("audiobook.lbl_speed"))
        lbl_speed.setObjectName("RowDesc")
        self.combo_speed = FormatComboBox()
        for sp in ("0.8", "0.9", "1.0", "1.1", "1.25", "1.5"):
            self.combo_speed.addItem(f"{sp}×", sp)
        cur_sp = str(self._app_settings.get("ai_tts_speed") or "1.0")
        sp_idx = self.combo_speed.findData(cur_sp)
        self.combo_speed.setCurrentIndex(sp_idx if sp_idx >= 0 else 2)

        lbl_br = QLabel(tr("audiobook.lbl_bitrate"))
        lbl_br.setObjectName("RowDesc")
        self.combo_bitrate = FormatComboBox()
        for br in TTS_BITRATES:
            self.combo_bitrate.addItem(br, br)
        cur_br = str(self._app_settings.get("ai_tts_bitrate") or "64k")
        br_idx = self.combo_bitrate.findData(cur_br)
        self.combo_bitrate.setCurrentIndex(br_idx if br_idx >= 0 else 1)

        self.chk_cover_studio = QCheckBox(tr("audiobook.chk_cover_studio"))
        self.chk_cover_studio.setCursor(Qt.CursorShape.PointingHandCursor)
        self.chk_cover_studio.setChecked(True)

        row2.addWidget(lbl_speed)
        row2.addWidget(self.combo_speed)
        row2.addWidget(lbl_br)
        row2.addWidget(self.combo_bitrate)
        row2.addSpacing(8)
        row2.addWidget(self.chk_cover_studio, 1)
        root.addLayout(row2)

        # Строка 3: Файл вывода .m4b
        row3 = QHBoxLayout()
        row3.setSpacing(8)
        lbl_out = QLabel(tr("audiobook.lbl_output"))
        lbl_out.setObjectName("RowDesc")
        self.edit_output = QLineEdit(default_output_path)
        btn_browse = QPushButton(tr("audiobook.btn_browse"))
        btn_browse.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_browse.clicked.connect(self._on_browse_output)
        row3.addWidget(lbl_out)
        row3.addWidget(self.edit_output, 1)
        row3.addWidget(btn_browse)
        root.addLayout(row3)

        # Список глав с чекбоксами
        ch_hdr = QHBoxLayout()
        lbl_ch = QLabel(tr("audiobook.lbl_chapters", count=len(self._chapters)))
        lbl_ch.setObjectName("SectionHeader")
        btn_all = QPushButton(tr("audiobook.btn_select_all"))
        btn_all.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_all.clicked.connect(lambda: self._set_all_chapters_checked(True))
        btn_none = QPushButton(tr("audiobook.btn_select_none"))
        btn_none.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_none.clicked.connect(lambda: self._set_all_chapters_checked(False))
        ch_hdr.addWidget(lbl_ch)
        ch_hdr.addStretch(1)
        ch_hdr.addWidget(btn_all)
        ch_hdr.addWidget(btn_none)
        root.addLayout(ch_hdr)

        self.chapters_list = QListWidget()
        for ch in self._chapters:
            chars = len(ch.text)
            item = QListWidgetItem(f"{ch.index}. {ch.title} ({chars} симв.)")
            item.setData(Qt.ItemDataRole.UserRole, ch.index)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked)
            self.chapters_list.addItem(item)
        root.addWidget(self.chapters_list, 1)

        # Прогресс и статус
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, max(1, len(self._chapters)))
        self.progress_bar.setValue(0)
        self.progress_bar.setVisible(False)
        root.addWidget(self.progress_bar)

        ffmpeg_path = find_ffmpeg_binary()
        status_init = (
            tr("audiobook.status_ready", ffmpeg=ffmpeg_path)
            if ffmpeg_path
            else tr("audiobook.status_no_ffmpeg")
        )
        self.lbl_status = QLabel(status_init)
        self.lbl_status.setObjectName("RowDesc")
        self.lbl_status.setWordWrap(True)
        root.addWidget(self.lbl_status)

        footer = QHBoxLayout()
        footer.addStretch(1)
        self.btn_close = QPushButton(tr("common.cancel"))
        self.btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_close.clicked.connect(self.reject)
        footer.addWidget(self.btn_close)

        self.btn_start = QPushButton(tr("audiobook.btn_export"))
        self.btn_start.setObjectName("AccentButton")
        self.btn_start.setProperty("variant", "primary")
        self.btn_start.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_start.setEnabled(bool(ffmpeg_path) and bool(self._chapters))
        self.btn_start.clicked.connect(self._on_toggle_export)
        footer.addWidget(self.btn_start)
        root.addLayout(footer)

    def _set_all_chapters_checked(self, checked: bool) -> None:
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        for i in range(self.chapters_list.count()):
            it = self.chapters_list.item(i)
            if it is not None:
                it.setCheckState(state)

    def _selected_chapter_indices(self) -> list[int]:
        out: list[int] = []
        for i in range(self.chapters_list.count()):
            it = self.chapters_list.item(i)
            if it is not None and it.checkState() == Qt.CheckState.Checked:
                out.append(int(it.data(Qt.ItemDataRole.UserRole)))
        return out

    def _on_browse_output(self) -> None:
        cur = self.edit_output.text().strip() or os.path.join(os.path.expanduser("~"), "audiobook.m4b")
        dest, _ = QFileDialog.getSaveFileName(
            self,
            tr("audiobook.dlg_save_m4b"),
            cur,
            "M4B Audiobook (*.m4b)",
        )
        if dest:
            if not dest.lower().endswith(".m4b"):
                dest += ".m4b"
            self.edit_output.setText(dest)

    def _on_toggle_export(self) -> None:
        if self._closing:
            return
        if self._worker is not None:
            self._worker.cancel()
            self.lbl_status.setText(tr("audiobook.status_cancelling"))
            return

        indices = self._selected_chapter_indices()
        if not indices:
            show_themed_message(self, tr("common.warning"), tr("audiobook.err_no_chapters"), "warning")
            return
        out_path = self.edit_output.text().strip()
        if not out_path:
            self._on_browse_output()
            out_path = self.edit_output.text().strip()
            if not out_path:
                return

        self.progress_bar.setRange(0, len(indices))
        self.progress_bar.setValue(0)
        self.progress_bar.setVisible(True)
        self.btn_start.setText(tr("audiobook.btn_stop"))
        self.lbl_status.setText(tr("audiobook.status_running"))

        worker = _AudiobookWorker(
            self._xml_bytes,
            out_path,
            self._app_settings,
            engine=str(self.combo_engine.currentData() or "kokoro"),
            voice=self.edit_voice.text().strip(),
            speed=float(self.combo_speed.currentData() or "1.0"),
            bitrate=str(self.combo_bitrate.currentData() or "64k"),
            chapter_indices=indices,
            cover_bytes=self._cover_bytes,
            use_cover_studio=self.chk_cover_studio.isChecked(),
            fonts_dir=self._fonts_dir,
            parent=self,
        )
        self._worker = worker
        worker.progress.connect(self._on_progress)
        worker.finished_m4b.connect(self._on_ready)
        worker.finished.connect(self._on_worker_finished)
        worker.start()

    def _on_progress(self, cur: int, total: int, title: str) -> None:
        if self._closing:
            return
        self.progress_bar.setRange(0, max(1, total))
        self.progress_bar.setValue(max(0, min(cur, total)))
        self.lbl_status.setText(tr("audiobook.status_progress", cur=cur, total=total, name=title))

    def _on_ready(self, res: AudiobookResult | None, cancelled: bool, error: str) -> None:
        if self._closing:
            return
        if cancelled:
            self.lbl_status.setText(tr("audiobook.status_cancelled"))
            return
        if error or res is None:
            self.lbl_status.setText(tr("audiobook.status_error", e=error or "unknown"))
            show_themed_message(self, tr("common.error"), tr("audiobook.status_error", e=error or "unknown"), "error")
            return
        self._result = res
        self.progress_bar.setValue(self.progress_bar.maximum())
        mins = max(1, int(round(res.total_duration_ms / 60000)))
        msg = tr(
            "audiobook.msg_done",
            path=str(res.output_path),
            chapters=len(res.chapters),
            mins=mins,
        )
        self.lbl_status.setText(msg)
        show_themed_message(self, tr("common.success"), msg, "info")
        self.accept()

    def _on_worker_finished(self) -> None:
        worker = self.sender()
        if self._worker is worker:
            self._worker = None
        if hasattr(self, "btn_start"):
            self.btn_start.setText(tr("audiobook.btn_export"))
        if worker is not None:
            try:
                worker.deleteLater()
            except RuntimeError:
                pass

    def _stop_worker(self) -> None:
        from core.workers import stop_qthread_safely

        self._closing = True
        worker = self._worker
        self._worker = None
        if worker is not None:
            stopped = stop_qthread_safely(worker, timeout_ms=250, label="_AudiobookWorker")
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

    def get_result(self) -> AudiobookResult | None:
        """Возвращает результат экспорта ``AudiobookResult`` (если завершён успешно)."""
        return self._result
