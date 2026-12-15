"""Тематический диалог озвучки книги в аудиокнигу .m4b с главами и обложкой."""

from __future__ import annotations

import os
import threading
import time

from PyQt6.QtCore import Qt, QThread, QTimer, pyqtSignal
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

from core.ai.cache import DEFAULT_AI_CACHE_FILENAME
from core.ai.capabilities import get_llm_status
from core.ai.http import AiCancelledError
from core.ai.tts import (
    DEFAULT_TTS_URLS,
    TTS_BITRATES,
    AudiobookProgress,
    AudiobookResult,
    export_book_to_m4b,
    fetch_tts_voices,
    find_ffmpeg_binary,
)
from core.ai.tts_voices import get_voice_profiles_dir
from core.ai.xray import ChapterChunk, extract_fb2_chapters
from core.i18n import tr
from core.workers import BackgroundTaskWorker, stop_qthread_safely
from ui.dialogs.common import (
    apply_themed_dialog_style,
    ask_themed_item,
    format_duration,
    show_themed_confirm,
    show_themed_message,
)
from ui.theme import FormatComboBox


class _AudiobookWorker(QThread):
    """Фоновый поток озвучки книги и сборки .m4b."""

    progress = pyqtSignal(int, int, str)
    detail_progress = pyqtSignal(object)  # AudiobookProgress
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
        voices_dir: str | None = None,
        mode: str = "standard",
        role_voices: dict | None = None,
        role_profiles: dict | None = None,
        directed_scripts: dict | None = None,
        cache_path: str | None = None,
        resume_dir: str | None = None,
        resume: bool = True,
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
        self._voices_dir = voices_dir
        self._mode = str(mode or "standard").strip().lower()
        self._role_voices = dict(role_voices or {})
        self._role_profiles = dict(role_profiles or {})
        self._directed_scripts = dict(directed_scripts or {})
        self._cache_path = cache_path
        self._resume_dir = resume_dir
        self._resume = bool(resume)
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
                voices_dir=self._voices_dir,
                mode=self._mode,
                role_voices=self._role_voices,
                role_profiles=self._role_profiles,
                directed_scripts=self._directed_scripts,
                cache_path=self._cache_path,
                resume_dir=self._resume_dir,
                resume=self._resume,
                progress_callback=lambda cur, tot, title: self.progress.emit(cur, tot, title),
                detail_progress_callback=lambda p: self.detail_progress.emit(p),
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
        base_dir: str | None = None,
    ):
        super().__init__(parent)
        self._book_label = book_label or ""
        self._xml_bytes = xml_bytes
        self._cover_bytes = cover_bytes
        self._app_settings = dict(app_settings or {})
        self._fonts_dir = fonts_dir
        self._base_dir = base_dir or ""
        self._closing = False
        self._worker: _AudiobookWorker | None = None
        self._voices_worker: BackgroundTaskWorker | None = None
        self._result: AudiobookResult | None = None
        self._export_started_at: float = 0.0
        self._last_eta_sec: float | None = None
        self._last_eta_at: float = 0.0
        self._last_stage: str = ""
        self._elapsed_timer = QTimer(self)
        self._elapsed_timer.setInterval(1000)
        self._elapsed_timer.timeout.connect(self._refresh_elapsed_label)

        self._edited_scripts: dict = {}
        self._role_voices: dict[str, str] = {
            "male": str(self._app_settings.get("ai_tts_role_male_voice") or "").strip(),
            "female": str(self._app_settings.get("ai_tts_role_female_voice") or "").strip(),
        }
        self._role_profiles: dict[str, str] = {
            "male": str(self._app_settings.get("ai_tts_role_male_profile") or "").strip(),
            "female": str(self._app_settings.get("ai_tts_role_female_profile") or "").strip(),
        }
        try:
            _title, book_lang, self._chapters = extract_fb2_chapters(xml_bytes)
            self._book_lang = book_lang or "ru"
        except Exception:
            self._chapters: list[ChapterChunk] = []
            self._book_lang = "ru"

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

        # Строка 1: Движок + Голос + загрузка голосов
        row1 = QHBoxLayout()
        row1.setSpacing(10)
        lbl_eng = QLabel(tr("audiobook.lbl_engine"))
        lbl_eng.setObjectName("RowDesc")
        self.combo_engine = FormatComboBox()
        for lbl_k, val in (
            ("settings.opt_ai_tts_kokoro", "kokoro"),
            ("settings.opt_ai_tts_qwen3", "qwen3_tts"),
            ("settings.opt_ai_tts_f5", "f5_tts"),
            ("settings.opt_ai_tts_chatterbox", "chatterbox"),
            ("settings.opt_ai_tts_xtts_v2", "xtts_v2"),
            ("settings.opt_ai_tts_ollama", "ollama_tts"),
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
        self.combo_engine.currentIndexChanged.connect(self._on_engine_changed)

        lbl_voice = QLabel(tr("audiobook.lbl_voice"))
        lbl_voice.setObjectName("RowDesc")
        self.edit_voice = QLineEdit(str(self._app_settings.get("ai_tts_voice") or ""))
        self.edit_voice.setPlaceholderText(tr("settings.ph_ai_tts_voice"))
        self.btn_fetch_voices = QPushButton(tr("audiobook.btn_fetch_voices"))
        self.btn_fetch_voices.setToolTip(tr("audiobook.tip_fetch_voices"))
        self.btn_fetch_voices.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_fetch_voices.clicked.connect(self._on_fetch_voices)

        self.btn_voice_profiles = QPushButton(tr("audiobook.btn_voice_profiles"))
        self.btn_voice_profiles.setToolTip(tr("audiobook.tip_voice_profiles"))
        self.btn_voice_profiles.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_voice_profiles.clicked.connect(self._on_manage_voice_profiles)

        row1.addWidget(lbl_eng)
        row1.addWidget(self.combo_engine, 1)
        row1.addWidget(lbl_voice)
        row1.addWidget(self.edit_voice, 1)
        row1.addWidget(self.btn_fetch_voices)
        row1.addWidget(self.btn_voice_profiles)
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

        row_opts = QHBoxLayout()
        row_opts.setSpacing(12)
        self.chk_pro_mode = QCheckBox(tr("audiobook.chk_pro_mode"))
        self.chk_pro_mode.setCursor(Qt.CursorShape.PointingHandCursor)
        from core.i18n import LOCALE

        llm_st = get_llm_status(self._app_settings, lang=LOCALE.lang_code or "ru")
        if llm_st.ready:
            self.chk_pro_mode.setEnabled(True)
            self.chk_pro_mode.setChecked(
                str(self._app_settings.get("ai_tts_mode", "standard") or "standard").strip().lower() == "professional"
            )
            self.chk_pro_mode.setToolTip(tr("audiobook.tip_pro_mode"))
        else:
            self.chk_pro_mode.setEnabled(False)
            self.chk_pro_mode.setChecked(False)
            self.chk_pro_mode.setToolTip(tr("audiobook.tip_pro_mode_no_llm", reason=llm_st.message))
        row_opts.addWidget(self.chk_pro_mode)
        self.btn_edit_script = QPushButton(tr("audiobook.btn_edit_script"))
        self.btn_edit_script.setToolTip(tr("audiobook.tip_edit_script"))
        self.btn_edit_script.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_edit_script.setEnabled(self.chk_pro_mode.isEnabled() and self.chk_pro_mode.isChecked() and bool(self._chapters))
        self.btn_edit_script.clicked.connect(self._on_edit_script)
        self.chk_pro_mode.toggled.connect(lambda on: self.btn_edit_script.setEnabled(bool(on) and bool(self._chapters)))
        row_opts.addWidget(self.btn_edit_script)
        self.chk_resume = QCheckBox(tr("audiobook.chk_resume"))
        self.chk_resume.setCursor(Qt.CursorShape.PointingHandCursor)
        self.chk_resume.setChecked(str(self._app_settings.get("ai_tts_resume_enabled", "true")).strip().lower() == "true")
        row_opts.addWidget(self.chk_resume)
        self.lbl_clone_badge = QLabel("")
        self.lbl_clone_badge.setObjectName("RowDesc")
        row_opts.addStretch(1)
        row_opts.addWidget(self.lbl_clone_badge)
        root.addLayout(row_opts)
        self._update_clone_badge()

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
        self.progress_bar.setRange(0, 1000)
        self.progress_bar.setValue(0)
        self.progress_bar.setFormat("%p%")
        self.progress_bar.setVisible(False)
        root.addWidget(self.progress_bar)

        status_row = QHBoxLayout()
        status_row.setSpacing(12)
        ffmpeg_path = find_ffmpeg_binary()
        status_init = (
            tr("audiobook.status_ready", ffmpeg=ffmpeg_path)
            if ffmpeg_path
            else tr("audiobook.status_no_ffmpeg")
        )
        self.lbl_status = QLabel(status_init)
        self.lbl_status.setObjectName("RowDesc")
        self.lbl_status.setWordWrap(True)
        self.lbl_time = QLabel("")
        self.lbl_time.setObjectName("RowDesc")
        self.lbl_time.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        status_row.addWidget(self.lbl_status, 1)
        status_row.addWidget(self.lbl_time)
        root.addLayout(status_row)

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

    def _update_clone_badge(self) -> None:
        eng = str(self.combo_engine.currentData() or "kokoro").strip().lower()
        slug = str(self._app_settings.get("ai_tts_voice_profile") or "").strip()
        if slug:
            self.lbl_clone_badge.setText(tr("audiobook.profile_active", slug=slug))
        elif eng == "f5_tts":
            self.lbl_clone_badge.setText(tr("audiobook.f5_clone_required_badge"))
        else:
            self.lbl_clone_badge.setText("")

    def _on_engine_changed(self, _idx: int) -> None:
        eng = str(self.combo_engine.currentData() or "kokoro").strip().lower()
        prev_url = str(self._app_settings.get("ai_tts_base_url") or "").strip()
        new_def = DEFAULT_TTS_URLS.get(eng, "")
        if new_def and (not prev_url or prev_url in DEFAULT_TTS_URLS.values()):
            self._app_settings["ai_tts_base_url"] = new_def
        self._update_clone_badge()

    def _on_fetch_voices(self) -> None:
        if self._closing:
            return
        if self._voices_worker is not None and self._voices_worker.isRunning():
            return
        eng = str(self.combo_engine.currentData() or "kokoro").strip().lower()
        cfg = dict(self._app_settings)
        self.btn_fetch_voices.setEnabled(False)
        self.btn_fetch_voices.setText(tr("settings.btn_ai_tts_fetching"))
        worker = BackgroundTaskWorker(lambda: fetch_tts_voices(cfg, engine=eng), parent=self)
        self._voices_worker = worker

        def _on_done(res, err, w=worker):
            if self._voices_worker is w:
                self._voices_worker = None
            if self._closing:
                return
            self.btn_fetch_voices.setEnabled(True)
            self.btn_fetch_voices.setText(tr("audiobook.btn_fetch_voices"))
            if err is not None:
                show_themed_message(
                    self,
                    tr("settings.dlg_ai_tts_voices_title"),
                    tr("settings.msg_ai_tts_voices_empty", note=str(err)),
                    "warning",
                )
                return
            voices, note = res
            if not voices:
                show_themed_message(
                    self,
                    tr("settings.dlg_ai_tts_voices_title"),
                    tr("settings.msg_ai_tts_voices_empty", note=note),
                    "info",
                )
                return
            cur_v = self.edit_voice.text().strip()
            cur_i = voices.index(cur_v) if cur_v in voices else 0
            chosen, ok = ask_themed_item(
                self,
                tr("settings.dlg_ai_tts_voices_title"),
                tr("settings.dlg_ai_tts_voices_prompt", note=note),
                voices,
                current=cur_i,
                editable=False,
            )
            if ok and chosen:
                self.edit_voice.setText(chosen)

        worker.finished_task.connect(_on_done)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def _get_scripts_dir(self):
        from core.ai.tts_director import get_book_scripts_dir

        out_path = self.edit_output.text().strip()
        if not out_path or not self.chk_resume.isChecked():
            return None
        resume_dir = os.path.join(os.path.dirname(os.path.abspath(out_path)), ".fbc_tts_cache")
        return get_book_scripts_dir(resume_dir, self._xml_bytes)

    def _preload_persisted_scripts(self) -> None:
        from core.ai.tts_director import load_directed_script

        scripts_dir = self._get_scripts_dir()
        if scripts_dir is None or not scripts_dir.is_dir():
            return
        for ch in self._chapters:
            if ch.index not in self._edited_scripts:
                loaded = load_directed_script(scripts_dir / f"chapter_{ch.index:04d}_script.json")
                if loaded:
                    self._edited_scripts[ch.index] = loaded

    def _persist_edited_scripts(self) -> None:
        from core.ai.tts_director import save_directed_script

        scripts_dir = self._get_scripts_dir()
        if scripts_dir is None:
            return
        for ch_idx, segs in self._edited_scripts.items():
            if segs:
                try:
                    save_directed_script(scripts_dir / f"chapter_{int(ch_idx):04d}_script.json", segs)
                except Exception:
                    pass

    def _persist_role_settings(self) -> None:
        parent = self.parent()
        if parent is None:
            return
        parent_cfg = getattr(parent, "app_settings", None)
        if isinstance(parent_cfg, dict):
            for k in (
                "ai_tts_role_male_voice",
                "ai_tts_role_female_voice",
                "ai_tts_role_male_profile",
                "ai_tts_role_female_profile",
            ):
                parent_cfg[k] = self._app_settings.get(k, "")
            saver = getattr(parent, "save_app_settings", None)
            if callable(saver):
                saver()

    def _on_edit_script(self) -> None:
        if self._closing or not self._chapters:
            return
        from ui.dialogs.tts_script_dialog import TtsScriptDialog

        self._preload_persisted_scripts()
        indices = set(self._selected_chapter_indices())
        chapters_to_edit = [c for c in self._chapters if c.index in indices] or list(self._chapters)
        eng = str(self.combo_engine.currentData() or "kokoro").strip().lower()
        voices_dir = str(get_voice_profiles_dir(self._base_dir or ".")) if self._base_dir else None
        cache_path = os.path.join(self._base_dir, DEFAULT_AI_CACHE_FILENAME) if self._base_dir else None
        dlg = TtsScriptDialog(
            self,
            self._xml_bytes,
            chapters_to_edit,
            engine=eng,
            lang=self._book_lang,
            app_settings=self._app_settings,
            voices_dir=voices_dir,
            cache_path=cache_path,
            existing_scripts=self._edited_scripts,
            role_voices=self._role_voices,
            role_profiles=self._role_profiles,
        )
        try:
            if dlg.exec() == QDialog.DialogCode.Accepted:
                self._edited_scripts.update(dlg.edited_scripts())
                self._role_voices, self._role_profiles = dlg.role_assignments()
                self._app_settings["ai_tts_role_male_voice"] = self._role_voices.get("male", "")
                self._app_settings["ai_tts_role_female_voice"] = self._role_voices.get("female", "")
                self._app_settings["ai_tts_role_male_profile"] = self._role_profiles.get("male", "")
                self._app_settings["ai_tts_role_female_profile"] = self._role_profiles.get("female", "")
                self._persist_role_settings()
                self._persist_edited_scripts()
        finally:
            dlg.deleteLater()

    def _on_manage_voice_profiles(self) -> None:
        from ui.dialogs.voice_profiles_dialog import VoiceProfilesDialog

        voices_dir = get_voice_profiles_dir(self._base_dir or ".")
        cur_slug = str(self._app_settings.get("ai_tts_voice_profile") or "").strip()
        eng = str(self.combo_engine.currentData() or "kokoro").strip().lower()
        dlg = VoiceProfilesDialog(
            self,
            voices_dir,
            app_settings=self._app_settings,
            selected_slug=cur_slug,
            engine_override=eng,
        )
        try:
            if dlg.exec() == QDialog.DialogCode.Accepted:
                slug = dlg.selected_profile_slug()
                self._app_settings["ai_tts_voice_profile"] = slug
                self._update_clone_badge()
        finally:
            dlg.deleteLater()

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

        eng = str(self.combo_engine.currentData() or "kokoro").strip().lower()
        if eng == "f5_tts" and not str(self._app_settings.get("ai_tts_voice_profile") or "").strip():
            if show_themed_confirm(
                self,
                tr("common.warning"),
                tr("audiobook.err_f5_requires_clone"),
                tr("audiobook.btn_open_clones"),
                icon_type="warning",
            ):
                self._on_manage_voice_profiles()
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

        self._export_started_at = time.monotonic()
        self._last_eta_sec = None
        self._last_eta_at = self._export_started_at
        self._last_stage = "synthesizing"
        self.progress_bar.setRange(0, 1000)
        self.progress_bar.setValue(0)
        self.progress_bar.setVisible(True)
        self.btn_start.setText(tr("audiobook.btn_stop"))
        self.lbl_status.setText(tr("audiobook.status_running"))
        self.lbl_time.setText(tr("audiobook.time_elapsed_estimating", elapsed="00:00"))
        self._elapsed_timer.start()

        voices_dir = str(get_voice_profiles_dir(self._base_dir or ".")) if self._base_dir else None
        cache_path = os.path.join(self._base_dir, DEFAULT_AI_CACHE_FILENAME) if self._base_dir else None
        resume_dir = os.path.join(os.path.dirname(os.path.abspath(out_path)), ".fbc_tts_cache") if self.chk_resume.isChecked() else None
        pro_mode = "professional" if (self.chk_pro_mode.isEnabled() and self.chk_pro_mode.isChecked()) else "standard"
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
            voices_dir=voices_dir,
            mode=pro_mode,
            role_voices=self._role_voices,
            role_profiles=self._role_profiles,
            directed_scripts=self._edited_scripts,
            cache_path=cache_path,
            resume_dir=resume_dir,
            resume=self.chk_resume.isChecked(),
            parent=self,
        )
        self._worker = worker
        worker.detail_progress.connect(self._on_detail_progress)
        worker.finished_m4b.connect(self._on_ready)
        worker.finished.connect(self._on_worker_finished)
        worker.start()

    def _refresh_elapsed_label(self) -> None:
        if self._closing or self._export_started_at <= 0:
            return
        now = time.monotonic()
        elapsed_str = format_duration(now - self._export_started_at)
        if self._last_stage in ("muxing", "done"):
            self.lbl_time.setText(tr("audiobook.time_elapsed_only", elapsed=elapsed_str))
        elif self._last_eta_sec is not None:
            rem = max(0.0, self._last_eta_sec - (now - self._last_eta_at))
            self.lbl_time.setText(tr("audiobook.time_elapsed_eta", elapsed=elapsed_str, eta=format_duration(rem)))
        else:
            self.lbl_time.setText(tr("audiobook.time_elapsed_estimating", elapsed=elapsed_str))

    def _on_detail_progress(self, prog: AudiobookProgress) -> None:
        if self._closing:
            return
        self._last_stage = prog.stage
        self._last_eta_sec = prog.eta_sec
        self._last_eta_at = time.monotonic()
        self.progress_bar.setRange(0, 1000)
        self.progress_bar.setValue(max(0, min(1000, int(round(prog.percent * 10.0)))))
        if prog.stage == "analyzing":
            self.lbl_status.setText(
                tr(
                    "audiobook.status_analyzing",
                    cur=prog.chapter_index,
                    total=prog.chapters_total,
                    name=prog.chapter_title,
                )
            )
        elif prog.stage == "muxing":
            self.lbl_status.setText(tr("audiobook.status_muxing"))
        elif prog.chunks_total > 0:
            self.lbl_status.setText(
                tr(
                    "audiobook.status_chunk_progress",
                    ch=prog.chapter_index,
                    ch_total=prog.chapters_total,
                    name=prog.chapter_title,
                    done=prog.chunks_done,
                    total=prog.chunks_total,
                )
            )
        else:
            self.lbl_status.setText(
                tr(
                    "audiobook.status_progress",
                    cur=prog.chapter_index,
                    total=prog.chapters_total,
                    name=prog.chapter_title,
                )
            )
        self._refresh_elapsed_label()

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
        self._elapsed_timer.stop()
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
        self._closing = True
        self._elapsed_timer.stop()
        for attr, lbl in (("_worker", "_AudiobookWorker"), ("_voices_worker", "_AudiobookVoicesWorker")):
            worker = getattr(self, attr, None)
            setattr(self, attr, None)
            if worker is not None:
                stopped = stop_qthread_safely(worker, timeout_ms=250, label=lbl)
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


