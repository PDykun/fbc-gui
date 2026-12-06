"""Тематический диалог управления профилями эталонных голосов для клонирования TTS."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

from PyQt6.QtCore import Qt, QUrl
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
)

from core.ai.tts import find_ffmpeg_binary, synthesize_text_chunk
from core.ai.tts_voices import (
    SUPPORTED_VOICE_AUDIO_EXTS,
    VoiceProfile,
    delete_voice_profile,
    list_voice_profiles,
    save_voice_profile,
    update_voice_profile_meta,
)
from core.i18n import tr
from core.workers import BackgroundTaskWorker, stop_qthread_safely
from ui.dialogs.common import apply_themed_dialog_style, show_themed_confirm, show_themed_message


class VoiceProfilesDialog(QDialog):
    """Менеджер локальных эталонных голосов (WAV 24 кГц моно + точный текст ref_text)."""

    def __init__(
        self,
        parent,
        voices_dir: str | Path,
        *,
        app_settings: dict | None = None,
        selected_slug: str = "",
        engine_override: str = "",
    ):
        super().__init__(parent)
        self._voices_dir = Path(voices_dir)
        self._app_settings = dict(app_settings or {})
        self._engine_override = (engine_override or "").strip().lower()
        self._selected_slug = (selected_slug or "").strip()
        self._profiles: list[VoiceProfile] = []
        self._closing = False
        self._preview_worker: BackgroundTaskWorker | None = None
        self._preview_cancel = threading.Event()
        self._preview_tmp_dir: tempfile.TemporaryDirectory[str] | None = None

        self.setWindowTitle(tr("voice_profiles.title"))
        apply_themed_dialog_style(self, parent)
        self.setModal(True)
        self.resize(740, 520)
        self.setMinimumSize(620, 440)

        self._build_ui()
        self._reload_list(select_slug=self._selected_slug)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 16)
        root.setSpacing(12)

        hdr = QLabel(tr("voice_profiles.header"))
        hdr.setObjectName("SectionHeader")
        root.addWidget(hdr)

        sub = QLabel(tr("voice_profiles.subtitle"))
        sub.setObjectName("RowDesc")
        sub.setWordWrap(True)
        root.addWidget(sub)

        body = QHBoxLayout()
        body.setSpacing(14)

        # Левая колонка: список профилей + Добавить/Удалить
        left = QVBoxLayout()
        left.setSpacing(8)
        self.list_profiles = QListWidget()
        self.list_profiles.currentRowChanged.connect(self._on_selection_changed)
        left.addWidget(self.list_profiles, 1)

        left_btns = QHBoxLayout()
        left_btns.setSpacing(8)
        self.btn_add = QPushButton(tr("voice_profiles.btn_add"))
        self.btn_add.setObjectName("AccentButton")
        self.btn_add.setProperty("variant", "primary")
        self.btn_add.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_add.clicked.connect(self._on_add_clicked)
        left_btns.addWidget(self.btn_add)

        self.btn_delete = QPushButton(tr("voice_profiles.btn_delete"))
        self.btn_delete.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_delete.clicked.connect(self._on_delete_clicked)
        left_btns.addWidget(self.btn_delete)
        left.addLayout(left_btns)
        body.addLayout(left, 1)

        # Правая колонка: детали и транскрипт ref_text
        right = QVBoxLayout()
        right.setSpacing(8)

        lbl_name = QLabel(tr("voice_profiles.lbl_name"))
        lbl_name.setObjectName("RowDesc")
        self.edit_name = QLineEdit()
        self.edit_name.setPlaceholderText(tr("voice_profiles.ph_name"))
        right.addWidget(lbl_name)
        right.addWidget(self.edit_name)

        self.lbl_info = QLabel(tr("voice_profiles.info_none"))
        self.lbl_info.setObjectName("RowDesc")
        self.lbl_info.setWordWrap(True)
        right.addWidget(self.lbl_info)

        lbl_ref = QLabel(tr("voice_profiles.lbl_ref_text"))
        lbl_ref.setObjectName("RowDesc")
        self.edit_ref_text = QTextEdit()
        self.edit_ref_text.setPlaceholderText(tr("voice_profiles.ph_ref_text"))
        self.edit_ref_text.setMinimumHeight(110)
        right.addWidget(lbl_ref)
        right.addWidget(self.edit_ref_text, 1)

        act_row = QHBoxLayout()
        act_row.setSpacing(8)
        self.btn_save_meta = QPushButton(tr("voice_profiles.btn_save_meta"))
        self.btn_save_meta.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_save_meta.clicked.connect(self._on_save_meta_clicked)
        act_row.addWidget(self.btn_save_meta)

        self.btn_play_ref = QPushButton(tr("voice_profiles.btn_play_ref"))
        self.btn_play_ref.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_play_ref.clicked.connect(self._on_play_ref_clicked)
        act_row.addWidget(self.btn_play_ref)

        self.btn_preview_tts = QPushButton(tr("voice_profiles.btn_preview_tts"))
        self.btn_preview_tts.setObjectName("SecondaryButton")
        self.btn_preview_tts.setProperty("variant", "secondary")
        self.btn_preview_tts.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_preview_tts.clicked.connect(self._on_preview_tts_clicked)
        act_row.addWidget(self.btn_preview_tts)
        right.addLayout(act_row)

        self.lbl_status = QLabel("")
        self.lbl_status.setObjectName("RowDesc")
        self.lbl_status.setWordWrap(True)
        right.addWidget(self.lbl_status)

        body.addLayout(right, 2)
        root.addLayout(body, 1)

        # Нижняя панель
        footer = QHBoxLayout()
        footer.setSpacing(8)
        self.btn_clear_selection = QPushButton(tr("voice_profiles.btn_clear_selection"))
        self.btn_clear_selection.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_clear_selection.clicked.connect(self._on_clear_selection)
        footer.addWidget(self.btn_clear_selection)
        footer.addStretch(1)

        btn_cancel = QPushButton(tr("common.cancel"))
        btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_cancel.clicked.connect(self.reject)
        footer.addWidget(btn_cancel)

        self.btn_use = QPushButton(tr("voice_profiles.btn_use"))
        self.btn_use.setObjectName("AccentButton")
        self.btn_use.setProperty("variant", "primary")
        self.btn_use.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_use.clicked.connect(self._on_use_clicked)
        footer.addWidget(self.btn_use)
        root.addLayout(footer)

    def _reload_list(self, select_slug: str = "") -> None:
        self._profiles = list_voice_profiles(self._voices_dir)
        self.list_profiles.blockSignals(True)
        self.list_profiles.clear()
        sel_row = -1
        for i, p in enumerate(self._profiles):
            sec = p.duration_ms / 1000.0 if p.duration_ms else 0.0
            label = f"{p.name} ({sec:.1f}s)" if sec > 0 else p.name
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, p.slug)
            self.list_profiles.addItem(item)
            if select_slug and p.slug == select_slug:
                sel_row = i
        self.list_profiles.blockSignals(False)
        if sel_row >= 0:
            self.list_profiles.setCurrentRow(sel_row)
        elif self._profiles:
            self.list_profiles.setCurrentRow(0)
        else:
            self._on_selection_changed(-1)

    def _current_profile(self) -> VoiceProfile | None:
        row = self.list_profiles.currentRow()
        if 0 <= row < len(self._profiles):
            return self._profiles[row]
        return None

    def _on_selection_changed(self, _row: int) -> None:
        p = self._current_profile()
        has = p is not None
        self.edit_name.setEnabled(has)
        self.edit_ref_text.setEnabled(has)
        self.btn_delete.setEnabled(has)
        self.btn_save_meta.setEnabled(has)
        self.btn_play_ref.setEnabled(has)
        self.btn_preview_tts.setEnabled(has)
        self.btn_use.setEnabled(has)
        if p is None:
            self.edit_name.clear()
            self.edit_ref_text.clear()
            self.lbl_info.setText(tr("voice_profiles.info_none"))
            return
        self.edit_name.setText(p.name)
        self.edit_ref_text.setPlainText(p.ref_text)
        sec = p.duration_ms / 1000.0 if p.duration_ms else 0.0
        self.lbl_info.setText(tr("voice_profiles.info_item", sec=f"{sec:.1f}", path=str(p.wav_path)))

    def _on_add_clicked(self) -> None:
        exts = " ".join(f"*{e}" for e in SUPPORTED_VOICE_AUDIO_EXTS)
        fp, _ = QFileDialog.getOpenFileName(
            self,
            tr("voice_profiles.dlg_choose_audio"),
            os.path.expanduser("~"),
            f"Audio ({exts})",
        )
        if not fp:
            return
        stem = Path(fp).stem
        try:
            prof = save_voice_profile(
                self._voices_dir,
                stem,
                fp,
                ref_text="",
                lang="ru",
                ffmpeg_bin=find_ffmpeg_binary(),
            )
            self._reload_list(select_slug=prof.slug)
            self.lbl_status.setText(tr("voice_profiles.msg_added", name=prof.name))
        except Exception as e:
            show_themed_message(self, tr("common.error"), str(e), "error")

    def _on_save_meta_clicked(self) -> None:
        p = self._current_profile()
        if p is None:
            return
        try:
            updated = update_voice_profile_meta(
                self._voices_dir,
                p.slug,
                name=self.edit_name.text().strip() or p.name,
                ref_text=self.edit_ref_text.toPlainText().strip(),
            )
            self._reload_list(select_slug=updated.slug)
            self.lbl_status.setText(tr("voice_profiles.msg_saved", name=updated.name))
        except Exception as e:
            show_themed_message(self, tr("common.error"), str(e), "error")

    def _on_delete_clicked(self) -> None:
        p = self._current_profile()
        if p is None:
            return
        if not show_themed_confirm(
            self,
            tr("voice_profiles.title"),
            tr("voice_profiles.confirm_delete", name=p.name),
            tr("voice_profiles.btn_delete"),
            icon_type="warning",
        ):
            return
        delete_voice_profile(self._voices_dir, p.slug)
        if self._selected_slug == p.slug:
            self._selected_slug = ""
        self._reload_list()

    def _play_audio_file(self, audio_path: Path) -> None:
        if not audio_path.is_file():
            return
        if sys.platform == "darwin":
            try:
                subprocess.Popen(["afplay", str(audio_path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return
            except OSError:
                pass
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(audio_path.resolve())))

    def _on_play_ref_clicked(self) -> None:
        p = self._current_profile()
        if p is not None:
            self._play_audio_file(p.wav_path)

    def _on_preview_tts_clicked(self) -> None:
        p = self._current_profile()
        if p is None or self._closing:
            return
        if self._preview_worker is not None and self._preview_worker.isRunning():
            return
        self._preview_cancel.clear()
        self.btn_preview_tts.setEnabled(False)
        self.lbl_status.setText(tr("voice_profiles.status_previewing"))

        if self._preview_tmp_dir is None:
            self._preview_tmp_dir = tempfile.TemporaryDirectory(prefix="fbc_voice_prev_")
        out_dir = Path(self._preview_tmp_dir.name)
        eng = self._engine_override or str(self._app_settings.get("ai_tts_engine") or "qwen3_tts")
        sample = tr("voice_profiles.sample_sentence")
        cfg = dict(self._app_settings)

        def _work():
            return synthesize_text_chunk(
                sample,
                out_dir,
                f"preview_{p.slug}",
                engine=eng,
                app_settings=cfg,
                voice_profile=p,
                lang=p.lang or "ru",
                cancel_event=self._preview_cancel,
            )

        worker = BackgroundTaskWorker(_work, parent=self)
        self._preview_worker = worker

        def _on_done(res_path, err, w=worker):
            if self._preview_worker is w:
                self._preview_worker = None
            if self._closing:
                return
            self.btn_preview_tts.setEnabled(True)
            if err is not None:
                self.lbl_status.setText(tr("voice_profiles.status_preview_err", e=err))
                return
            if isinstance(res_path, Path) and res_path.is_file():
                self.lbl_status.setText(tr("voice_profiles.status_preview_ok"))
                self._play_audio_file(res_path)

        worker.finished_task.connect(_on_done)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def _on_clear_selection(self) -> None:
        self._selected_slug = ""
        self.accept()

    def _on_use_clicked(self) -> None:
        p = self._current_profile()
        if p is not None:
            self._on_save_meta_clicked()
            self._selected_slug = p.slug
        self.accept()

    def selected_profile_slug(self) -> str:
        """Возвращает slug выбранного профиля голоса (или пустую строку при сбросе)."""
        return self._selected_slug

    def _stop_worker(self) -> None:
        self._closing = True
        self._preview_cancel.set()
        worker = self._preview_worker
        self._preview_worker = None
        if worker is not None:
            stopped = stop_qthread_safely(worker, timeout_ms=250, label="_VoicePreviewWorker")
            if stopped:
                try:
                    worker.setParent(None)
                    worker.deleteLater()
                except RuntimeError:
                    pass
        if self._preview_tmp_dir is not None:
            try:
                self._preview_tmp_dir.cleanup()
            except OSError:
                pass
            self._preview_tmp_dir = None

    def done(self, result: int) -> None:
        self._stop_worker()
        super().done(result)

    def closeEvent(self, event) -> None:
        self._stop_worker()
        super().closeEvent(event)
