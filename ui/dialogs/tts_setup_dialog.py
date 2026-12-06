"""Тематический диалог установки голосов Piper ONNX и мастера развёртывания локальных TTS-серверов."""

from __future__ import annotations

import os
from pathlib import Path

from PyQt6.QtCore import Qt, QUrl
from PyQt6.QtGui import QDesktopServices, QGuiApplication
from PyQt6.QtWidgets import (
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QProgressBar,
    QPushButton,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from core.ai.http import AiCancelledError
from core.ai.tts_installer import (
    PIPER_VOICE_CATALOG,
    TTS_SERVER_PRESETS,
    InstalledPiperVoice,
    PiperVoiceSpec,
    TtsServerPreset,
    delete_piper_voice,
    detect_local_deploy_tools,
    download_piper_voice,
    generate_tts_server_bundle,
    list_installed_piper_voices,
)
from core.i18n import LOCALE, tr
from core.workers import ProgressTaskWorker, stop_qthread_safely
from ui.dialogs.common import apply_themed_dialog_style, show_themed_confirm, show_themed_message


class TtsSetupDialog(QDialog):
    """Менеджер голосов Piper ONNX и мастер генерации конфигов для локальных нейро-TTS серверов."""

    def __init__(self, parent, piper_voices_dir: str | Path, *, initial_tab: int = 0):
        super().__init__(parent)
        self._piper_dir = Path(piper_voices_dir)
        self._installed_map: dict[str, InstalledPiperVoice] = {}
        self._tools: dict[str, str] = detect_local_deploy_tools()
        self._applied_settings: dict[str, str] = {}
        self._last_generated_dir: Path | None = None
        self._closing = False
        self._download_worker: ProgressTaskWorker | None = None

        self.setWindowTitle(tr("tts_setup.title"))
        apply_themed_dialog_style(self, parent)
        self.setModal(True)
        self.resize(780, 560)
        self.setMinimumSize(660, 480)

        self._build_ui()
        self._reload_piper_list()
        self._on_preset_changed(0)
        if 0 <= initial_tab < self.tabs.count():
            self.tabs.setCurrentIndex(initial_tab)

    def _is_ru(self) -> bool:
        return str(getattr(LOCALE, "lang_code", "ru") or "ru").lower().startswith("ru")

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 16)
        root.setSpacing(12)

        hdr = QLabel(tr("tts_setup.header"))
        hdr.setObjectName("SectionHeader")
        root.addWidget(hdr)

        sub = QLabel(tr("tts_setup.subtitle"))
        sub.setObjectName("RowDesc")
        sub.setWordWrap(True)
        root.addWidget(sub)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_piper_tab(), tr("tts_setup.tab_piper"))
        self.tabs.addTab(self._build_server_tab(), tr("tts_setup.tab_server"))
        root.addWidget(self.tabs, 1)

        footer = QHBoxLayout()
        footer.addStretch(1)
        self.btn_close = QPushButton(tr("common.close"))
        self.btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_close.clicked.connect(self.reject)
        footer.addWidget(self.btn_close)
        root.addLayout(footer)

    # ------------------------------------------------------------------
    # Вкладка 1: Голоса Piper ONNX
    # ------------------------------------------------------------------
    def _build_piper_tab(self) -> QWidget:
        tab = QWidget()
        lay = QVBoxLayout(tab)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(10)

        piper_bin = self._tools.get("piper", "")
        piper_hint = (
            tr("tts_setup.piper_bin_found", path=piper_bin)
            if piper_bin
            else tr("tts_setup.piper_bin_missing")
        )
        lbl_piper_bin = QLabel(piper_hint)
        lbl_piper_bin.setObjectName("RowDesc")
        lbl_piper_bin.setWordWrap(True)
        lay.addWidget(lbl_piper_bin)

        body = QHBoxLayout()
        body.setSpacing(12)

        self.list_piper = QListWidget()
        self.list_piper.currentRowChanged.connect(self._on_piper_selection_changed)
        body.addWidget(self.list_piper, 1)

        right = QVBoxLayout()
        right.setSpacing(8)

        self.lbl_piper_name = QLabel("")
        self.lbl_piper_name.setObjectName("SectionHeader")
        self.lbl_piper_name.setWordWrap(True)
        right.addWidget(self.lbl_piper_name)

        self.lbl_piper_desc = QLabel("")
        self.lbl_piper_desc.setObjectName("RowDesc")
        self.lbl_piper_desc.setWordWrap(True)
        right.addWidget(self.lbl_piper_desc)

        self.lbl_piper_path = QLabel("")
        self.lbl_piper_path.setObjectName("RowDesc")
        self.lbl_piper_path.setWordWrap(True)
        right.addWidget(self.lbl_piper_path)

        self.piper_progress = QProgressBar()
        self.piper_progress.setRange(0, 100)
        self.piper_progress.setVisible(False)
        right.addWidget(self.piper_progress)

        self.lbl_piper_status = QLabel("")
        self.lbl_piper_status.setObjectName("RowDesc")
        self.lbl_piper_status.setWordWrap(True)
        right.addWidget(self.lbl_piper_status)

        right.addStretch(1)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)

        self.btn_piper_download = QPushButton(tr("tts_setup.btn_download"))
        self.btn_piper_download.setObjectName("AccentButton")
        self.btn_piper_download.setProperty("variant", "primary")
        self.btn_piper_download.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_piper_download.clicked.connect(self._on_piper_download_clicked)
        btn_row.addWidget(self.btn_piper_download)

        self.btn_piper_cancel = QPushButton(tr("common.cancel"))
        self.btn_piper_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_piper_cancel.setVisible(False)
        self.btn_piper_cancel.clicked.connect(self._on_piper_cancel_clicked)
        btn_row.addWidget(self.btn_piper_cancel)

        self.btn_piper_delete = QPushButton(tr("tts_setup.btn_delete"))
        self.btn_piper_delete.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_piper_delete.clicked.connect(self._on_piper_delete_clicked)
        btn_row.addWidget(self.btn_piper_delete)

        self.btn_piper_use = QPushButton(tr("tts_setup.btn_use_voice"))
        self.btn_piper_use.setObjectName("SecondaryButton")
        self.btn_piper_use.setProperty("variant", "secondary")
        self.btn_piper_use.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_piper_use.clicked.connect(self._on_piper_use_clicked)
        btn_row.addWidget(self.btn_piper_use)

        right.addLayout(btn_row)
        body.addLayout(right, 2)
        lay.addLayout(body, 1)
        return tab

    def _reload_piper_list(self, select_id: str = "") -> None:
        self._installed_map = {v.voice_id: v for v in list_installed_piper_voices(self._piper_dir)}
        self.list_piper.blockSignals(True)
        self.list_piper.clear()
        sel_row = 0
        for idx, spec in enumerate(PIPER_VOICE_CATALOG):
            installed = spec.voice_id in self._installed_map
            badge = tr("tts_setup.badge_installed") if installed else f"~{spec.size_mb} MB"
            item = QListWidgetItem(f"{spec.name}  [{badge}]")
            item.setData(Qt.ItemDataRole.UserRole, spec.voice_id)
            self.list_piper.addItem(item)
            if select_id and spec.voice_id == select_id:
                sel_row = idx
        self.list_piper.blockSignals(False)
        if self.list_piper.count() > 0:
            self.list_piper.setCurrentRow(sel_row)
            self._on_piper_selection_changed(sel_row)

    def _current_piper_spec(self) -> PiperVoiceSpec | None:
        row = self.list_piper.currentRow()
        if 0 <= row < len(PIPER_VOICE_CATALOG):
            return PIPER_VOICE_CATALOG[row]
        return None

    def _on_piper_selection_changed(self, _row: int) -> None:
        spec = self._current_piper_spec()
        busy = self._download_worker is not None and self._download_worker.isRunning()
        if spec is None:
            self.lbl_piper_name.setText("")
            self.lbl_piper_desc.setText("")
            self.lbl_piper_path.setText("")
            self.btn_piper_download.setEnabled(False)
            self.btn_piper_delete.setEnabled(False)
            self.btn_piper_use.setEnabled(False)
            return

        installed = self._installed_map.get(spec.voice_id)
        self.lbl_piper_name.setText(spec.name)
        desc = spec.description_ru if self._is_ru() else spec.description_en
        self.lbl_piper_desc.setText(desc)
        if installed is not None:
            mb = installed.size_bytes / (1024 * 1024)
            self.lbl_piper_path.setText(
                tr("tts_setup.piper_installed_at", size=f"{mb:.1f} MB", path=str(installed.onnx_path))
            )
        else:
            self.lbl_piper_path.setText(tr("tts_setup.piper_not_installed", size=spec.size_mb))

        self.btn_piper_download.setEnabled(not busy)
        self.btn_piper_download.setText(
            tr("tts_setup.btn_redownload") if installed is not None else tr("tts_setup.btn_download")
        )
        self.btn_piper_delete.setEnabled((installed is not None) and (not busy))
        self.btn_piper_use.setEnabled((installed is not None) and (not busy))

    def _on_piper_download_clicked(self) -> None:
        spec = self._current_piper_spec()
        if spec is None or self._closing:
            return
        if self._download_worker is not None and self._download_worker.isRunning():
            return

        self.piper_progress.setValue(0)
        self.piper_progress.setVisible(True)
        self.btn_piper_cancel.setVisible(True)
        self.btn_piper_download.setEnabled(False)
        self.btn_piper_delete.setEnabled(False)
        self.btn_piper_use.setEnabled(False)
        self.lbl_piper_status.setText(tr("tts_setup.status_downloading", name=spec.name))

        target_dir = self._piper_dir

        def _work(emit_progress, cancel_event):
            return download_piper_voice(
                spec,
                target_dir,
                progress_callback=emit_progress,
                cancel_event=cancel_event,
            )

        worker = ProgressTaskWorker(_work, parent=self)
        self._download_worker = worker

        def _on_progress(cur: int, total: int, _label: str) -> None:
            if self._closing:
                return
            pct = int(round((cur / max(1, total)) * 100)) if total > 0 else 0
            self.piper_progress.setValue(max(0, min(100, pct)))

        def _on_done(result, cancelled: bool, err, w=worker, vid=spec.voice_id) -> None:
            if self._download_worker is w:
                self._download_worker = None
            if self._closing:
                return
            self.piper_progress.setVisible(False)
            self.btn_piper_cancel.setVisible(False)
            if cancelled or isinstance(err, AiCancelledError):
                self.lbl_piper_status.setText(tr("tts_setup.status_cancelled"))
                self._reload_piper_list(select_id=vid)
                return
            if err is not None:
                self.lbl_piper_status.setText(tr("tts_setup.status_download_err", e=err))
                self._reload_piper_list(select_id=vid)
                return
            if isinstance(result, InstalledPiperVoice):
                self.lbl_piper_status.setText(tr("tts_setup.status_downloaded", name=vid))
            self._reload_piper_list(select_id=vid)

        worker.progress.connect(_on_progress)
        worker.finished_task.connect(_on_done)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def _on_piper_cancel_clicked(self) -> None:
        if self._download_worker is not None and self._download_worker.isRunning():
            self._download_worker.cancel()
            self.lbl_piper_status.setText(tr("tts_setup.status_cancelling"))

    def _on_piper_delete_clicked(self) -> None:
        spec = self._current_piper_spec()
        if spec is None or spec.voice_id not in self._installed_map:
            return
        if not show_themed_confirm(
            self,
            tr("tts_setup.title"),
            tr("tts_setup.confirm_delete_voice", name=spec.name),
            tr("tts_setup.btn_delete"),
            icon_type="warning",
        ):
            return
        delete_piper_voice(self._piper_dir, spec.voice_id)
        self.lbl_piper_status.setText(tr("tts_setup.status_deleted", name=spec.name))
        self._reload_piper_list(select_id=spec.voice_id)

    def _on_piper_use_clicked(self) -> None:
        spec = self._current_piper_spec()
        if spec is None:
            return
        installed = self._installed_map.get(spec.voice_id)
        if installed is None:
            return
        self._applied_settings = {
            "ai_tts_engine": "piper",
            "ai_tts_model": str(installed.onnx_path),
            "ai_tts_voice": spec.voice_id,
        }
        self.accept()

    # ------------------------------------------------------------------
    # Вкладка 2: Мастер локального TTS-сервера
    # ------------------------------------------------------------------
    def _build_server_tab(self) -> QWidget:
        tab = QWidget()
        lay = QVBoxLayout(tab)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(10)

        parts = []
        for tool in ("docker", "uv", "python3", "ffmpeg", "piper"):
            mark = "✓" if self._tools.get(tool) else "—"
            parts.append(f"{tool}: {mark}")
        lbl_tools = QLabel(tr("tts_setup.tools_status", tools="   ".join(parts)))
        lbl_tools.setObjectName("RowDesc")
        lbl_tools.setWordWrap(True)
        lay.addWidget(lbl_tools)

        preset_row = QHBoxLayout()
        preset_row.setSpacing(8)
        lbl_preset = QLabel(tr("tts_setup.lbl_preset"))
        lbl_preset.setObjectName("RowDesc")
        preset_row.addWidget(lbl_preset)
        self.preset_combo = QComboBox()
        for preset in TTS_SERVER_PRESETS:
            self.preset_combo.addItem(preset.title, preset.preset_id)
        self.preset_combo.currentIndexChanged.connect(self._on_preset_changed)
        preset_row.addWidget(self.preset_combo, 1)
        lay.addLayout(preset_row)

        self.lbl_preset_summary = QLabel("")
        self.lbl_preset_summary.setObjectName("RowDesc")
        self.lbl_preset_summary.setWordWrap(True)
        lay.addWidget(self.lbl_preset_summary)

        dir_row = QHBoxLayout()
        dir_row.setSpacing(8)
        lbl_dir = QLabel(tr("tts_setup.lbl_target_dir"))
        lbl_dir.setObjectName("RowDesc")
        dir_row.addWidget(lbl_dir)
        self.edit_target_dir = QLineEdit()
        dir_row.addWidget(self.edit_target_dir, 1)
        self.btn_browse_dir = QPushButton(tr("settings.btn_choose_dir"))
        self.btn_browse_dir.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_browse_dir.clicked.connect(self._on_browse_target_dir)
        dir_row.addWidget(self.btn_browse_dir)
        lay.addLayout(dir_row)

        self.edit_preview = QTextEdit()
        self.edit_preview.setReadOnly(True)
        lay.addWidget(self.edit_preview, 1)

        self.lbl_server_status = QLabel("")
        self.lbl_server_status.setObjectName("RowDesc")
        self.lbl_server_status.setWordWrap(True)
        lay.addWidget(self.lbl_server_status)

        act_row = QHBoxLayout()
        act_row.setSpacing(8)

        self.btn_copy_cmd = QPushButton(tr("tts_setup.btn_copy_cmd"))
        self.btn_copy_cmd.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_copy_cmd.clicked.connect(self._on_copy_cmd_clicked)
        act_row.addWidget(self.btn_copy_cmd)

        self.btn_open_folder = QPushButton(tr("tts_setup.btn_open_folder"))
        self.btn_open_folder.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_open_folder.setEnabled(False)
        self.btn_open_folder.clicked.connect(self._on_open_folder_clicked)
        act_row.addWidget(self.btn_open_folder)

        act_row.addStretch(1)

        self.btn_generate_apply = QPushButton(tr("tts_setup.btn_generate_apply"))
        self.btn_generate_apply.setObjectName("AccentButton")
        self.btn_generate_apply.setProperty("variant", "primary")
        self.btn_generate_apply.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_generate_apply.clicked.connect(self._on_generate_and_apply_clicked)
        act_row.addWidget(self.btn_generate_apply)

        lay.addLayout(act_row)
        return tab

    def _current_preset(self) -> TtsServerPreset | None:
        idx = self.preset_combo.currentIndex()
        if 0 <= idx < len(TTS_SERVER_PRESETS):
            return TTS_SERVER_PRESETS[idx]
        return None

    def _on_preset_changed(self, _idx: int) -> None:
        preset = self._current_preset()
        if preset is None:
            return
        summary = preset.summary_ru if self._is_ru() else preset.summary_en
        self.lbl_preset_summary.setText(f"{summary}\n{preset.platform_hint}  •  {preset.base_url}")
        default_dir = os.path.join(os.path.expanduser("~"), "fbc-tts-servers", preset.preset_id)
        self.edit_target_dir.setText(default_dir)

        preview_parts = []
        if preset.compose_yaml.strip():
            preview_parts.append("=== docker-compose.yml ===\n" + preset.compose_yaml.strip())
        if preset.instructions_md.strip():
            preview_parts.append("=== README_START.md ===\n" + preset.instructions_md.strip())
        self.edit_preview.setPlainText("\n\n".join(preview_parts))

    def _on_browse_target_dir(self) -> None:
        cur = self.edit_target_dir.text().strip() or os.path.expanduser("~")
        start = cur if os.path.isdir(cur) else os.path.expanduser("~")
        folder = QFileDialog.getExistingDirectory(self, tr("tts_setup.dlg_choose_dir"), start)
        if folder:
            self.edit_target_dir.setText(folder)

    def _on_copy_cmd_clicked(self) -> None:
        preset = self._current_preset()
        if preset is None:
            return
        cb = QGuiApplication.clipboard()
        if cb is not None:
            cb.setText(preset.start_command)
        self.lbl_server_status.setText(tr("tts_setup.status_cmd_copied", cmd=preset.start_command))

    def _on_open_folder_clicked(self) -> None:
        if self._last_generated_dir is not None and self._last_generated_dir.is_dir():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self._last_generated_dir)))

    def _on_generate_and_apply_clicked(self) -> None:
        preset = self._current_preset()
        if preset is None:
            return
        target = self.edit_target_dir.text().strip()
        if not target:
            show_themed_message(self, tr("common.warning"), tr("tts_setup.err_empty_dir"), "warning")
            return
        try:
            bundle = generate_tts_server_bundle(preset.preset_id, target)
            self._last_generated_dir = bundle.target_dir
            self.btn_open_folder.setEnabled(True)
            self._applied_settings = dict(bundle.settings_patch)
            files_str = ", ".join(p.name for p in bundle.created_files)
            show_themed_message(
                self,
                tr("common.success"),
                tr(
                    "tts_setup.msg_bundle_created",
                    path=str(bundle.target_dir),
                    files=files_str,
                    cmd=preset.start_command,
                ),
                "info",
            )
            self.accept()
        except Exception as e:
            show_themed_message(self, tr("common.error"), str(e), "error")

    def applied_settings(self) -> dict[str, str]:
        """Возвращает словарь настроек TTS для применения в SettingsController."""
        return dict(self._applied_settings)

    def _stop_download_worker(self) -> None:
        self._closing = True
        worker = self._download_worker
        self._download_worker = None
        if worker is not None:
            stopped = stop_qthread_safely(worker, timeout_ms=300, label="_PiperDownloadWorker")
            if stopped:
                try:
                    worker.setParent(None)
                    worker.deleteLater()
                except RuntimeError:
                    pass

    def done(self, result: int) -> None:
        self._stop_download_worker()
        super().done(result)

    def closeEvent(self, event) -> None:
        self._stop_download_worker()
        super().closeEvent(event)
