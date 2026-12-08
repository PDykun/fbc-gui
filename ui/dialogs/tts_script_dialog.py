"""Интерактивный редактор режиссёрского сценария главы и распределения ролей (Фаза 2)."""

from __future__ import annotations

import threading
from typing import Any

from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from core.ai.http import AiCancelledError
from core.ai.tts_director import (
    DIRECTED_EMOTIONS,
    DIRECTED_PACES,
    DIRECTED_ROLES,
    DirectedSegment,
    extract_fb2_chapter_blocks,
    extract_text_blocks_from_chapter,
    load_cached_xray_characters,
    prepare_directed_chapter_segments,
    recompute_segment_prosody,
)
from core.ai.tts_voices import list_voice_profiles
from core.ai.xray import ChapterChunk
from core.fb2_processor import parse_metadata
from core.i18n import tr
from core.workers import stop_qthread_safely
from ui.dialogs.common import apply_themed_dialog_style, show_themed_message
from ui.theme import FormatComboBox

_PROFILE_PREFIX = "profile:"


class _ScriptAnalyzeWorker(QThread):
    """Фоновый поток LLM-анализа выбранной главы для предпросмотра сценария."""

    finished_script = pyqtSignal(int, object, bool, str)  # chapter_index, list[DirectedSegment] | None, cancelled, err

    def __init__(
        self,
        chapter_index: int,
        blocks: list,
        *,
        engine: str,
        app_settings: dict[str, Any],
        lang: str,
        role_voices: dict[str, str],
        role_profiles: dict[str, str],
        known_characters: list[str] | None = None,
        cache_path: str | None = None,
        parent=None,
    ):
        super().__init__(parent)
        self._chapter_index = int(chapter_index)
        self._blocks = blocks
        self._engine = engine
        self._app_settings = dict(app_settings or {})
        self._lang = lang
        self._role_voices = dict(role_voices or {})
        self._role_profiles = dict(role_profiles or {})
        self._known_characters = list(known_characters or [])
        self._cache_path = cache_path
        self._cancel_event = threading.Event()

    def cancel(self) -> None:
        self._cancel_event.set()
        self.requestInterruption()

    def run(self) -> None:
        try:
            segs = prepare_directed_chapter_segments(
                self._blocks,
                engine=self._engine,
                app_settings=self._app_settings,
                lang=self._lang,
                normalize_ru=str(self._app_settings.get("ai_tts_normalize_ru", "true")).strip().lower() == "true",
                use_ruaccent=str(self._app_settings.get("ai_tts_ruaccent", "false")).strip().lower() == "true",
                use_llm=True,
                base_instruct=str(self._app_settings.get("ai_tts_instruct") or "").strip(),
                role_voices=self._role_voices,
                role_profiles=self._role_profiles,
                known_characters=self._known_characters,
                cache_path=self._cache_path,
                cancel_event=self._cancel_event,
            )
            if not self._cancel_event.is_set() and not self.isInterruptionRequested():
                self.finished_script.emit(self._chapter_index, segs, False, "")
        except AiCancelledError:
            self.finished_script.emit(self._chapter_index, None, True, "")
        except Exception as e:
            if not self._cancel_event.is_set() and not self.isInterruptionRequested():
                self.finished_script.emit(self._chapter_index, None, False, str(e))


class TtsScriptDialog(QDialog):
    """Окно предпросмотра/правки режиссёрского сценария глав и голосов ролей диалогов."""

    def __init__(
        self,
        parent,
        xml_bytes: bytes,
        chapters: list[ChapterChunk],
        *,
        engine: str,
        lang: str = "ru",
        app_settings: dict[str, Any] | None = None,
        voices_dir: str | None = None,
        cache_path: str | None = None,
        existing_scripts: dict[int, list[DirectedSegment]] | None = None,
        role_voices: dict[str, str] | None = None,
        role_profiles: dict[str, str] | None = None,
    ):
        super().__init__(parent)
        self._xml_bytes = xml_bytes
        self._chapters = list(chapters)
        self._chapter_by_index = {c.index: c for c in self._chapters}
        self._fb2_blocks = extract_fb2_chapter_blocks(xml_bytes)
        self._engine = (engine or "kokoro").strip().lower()
        self._lang = (lang or "ru").strip().lower()
        self._is_ru = self._lang.startswith("ru")
        self._app_settings = dict(app_settings or {})
        self._voices_dir = voices_dir
        self._cache_path = cache_path
        book_title = str((parse_metadata(xml_bytes) or {}).get("title") or "").strip()
        self._known_characters = load_cached_xray_characters(
            cache_path,
            xml_bytes=xml_bytes,
            book_title=book_title,
        )
        self._scripts: dict[int, list[DirectedSegment]] = {
            int(k): list(v) for k, v in (existing_scripts or {}).items()
        }
        self._role_voices: dict[str, str] = {
            "male": str((role_voices or {}).get("male") or self._app_settings.get("ai_tts_role_male_voice") or "").strip(),
            "female": str((role_voices or {}).get("female") or self._app_settings.get("ai_tts_role_female_voice") or "").strip(),
        }
        self._role_profiles: dict[str, str] = {
            "male": str((role_profiles or {}).get("male") or self._app_settings.get("ai_tts_role_male_profile") or "").strip(),
            "female": str((role_profiles or {}).get("female") or self._app_settings.get("ai_tts_role_female_profile") or "").strip(),
        }
        self._current_chapter_idx: int = self._chapters[0].index if self._chapters else 0
        self._worker: _ScriptAnalyzeWorker | None = None
        self._closing = False

        self.setWindowTitle(tr("tts_script.title"))
        apply_themed_dialog_style(self, parent)
        self.setModal(True)
        self.resize(960, 620)
        self.setMinimumSize(780, 480)

        self._build_ui()
        if self._current_chapter_idx in self._scripts:
            self._populate_table(self._scripts[self._current_chapter_idx])

    def edited_scripts(self) -> dict[int, list[DirectedSegment]]:
        return {k: list(v) for k, v in self._scripts.items() if v}

    def role_assignments(self) -> tuple[dict[str, str], dict[str, str]]:
        return dict(self._role_voices), dict(self._role_profiles)

    def _populate_role_combo(self, combo: QComboBox, role: str) -> None:
        combo.setEditable(True)
        combo.addItem(tr("tts_script.role_default"), "")
        if self._voices_dir:
            for prof in list_voice_profiles(self._voices_dir):
                combo.addItem(f"{tr('tts_script.clone_prefix')}: {prof.name} ({prof.slug})", f"{_PROFILE_PREFIX}{prof.slug}")
        prof_val = self._role_profiles.get(role, "")
        voice_val = self._role_voices.get(role, "")
        if prof_val:
            token = f"{_PROFILE_PREFIX}{prof_val}"
            idx = combo.findData(token)
            if idx >= 0:
                combo.setCurrentIndex(idx)
            else:
                combo.setCurrentText(token)
        elif voice_val:
            combo.setCurrentText(voice_val)
        else:
            combo.setCurrentIndex(0)

    def _read_role_combo(self, combo: QComboBox) -> tuple[str, str]:
        """Return ``(voice_name, profile_slug)`` from a role selector combo."""
        cur_idx = combo.currentIndex()
        cur_txt = combo.currentText().strip()
        if cur_idx >= 0 and combo.itemText(cur_idx) == cur_txt:
            data = str(combo.itemData(cur_idx) or "").strip()
            if not data:
                return "", ""
            if data.startswith(_PROFILE_PREFIX):
                return "", data[len(_PROFILE_PREFIX) :].strip()
            return data, ""
        if not cur_txt or cur_txt == tr("tts_script.role_default"):
            return "", ""
        if cur_txt.startswith(_PROFILE_PREFIX):
            return "", cur_txt[len(_PROFILE_PREFIX) :].strip()
        return cur_txt, ""

    def _sync_roles_from_ui(self) -> None:
        m_voice, m_prof = self._read_role_combo(self.combo_role_male)
        f_voice, f_prof = self._read_role_combo(self.combo_role_female)
        self._role_voices = {"male": m_voice, "female": f_voice}
        self._role_profiles = {"male": m_prof, "female": f_prof}

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 16)
        root.setSpacing(12)

        hdr = QLabel(tr("tts_script.header"))
        hdr.setObjectName("SectionHeader")
        root.addWidget(hdr)

        sub = QLabel(tr("tts_script.subtitle"))
        sub.setObjectName("RowDesc")
        sub.setWordWrap(True)
        root.addWidget(sub)

        # Строка 1: Голоса / клоны для ролей диалогов
        roles_row = QHBoxLayout()
        roles_row.setSpacing(10)
        lbl_male = QLabel(tr("tts_script.lbl_role_male"))
        lbl_male.setObjectName("RowDesc")
        self.combo_role_male = QComboBox()
        self.combo_role_male.setMinimumWidth(210)
        self._populate_role_combo(self.combo_role_male, "male")

        lbl_female = QLabel(tr("tts_script.lbl_role_female"))
        lbl_female.setObjectName("RowDesc")
        self.combo_role_female = QComboBox()
        self.combo_role_female.setMinimumWidth(210)
        self._populate_role_combo(self.combo_role_female, "female")

        roles_row.addWidget(lbl_male)
        roles_row.addWidget(self.combo_role_male, 1)
        roles_row.addSpacing(10)
        roles_row.addWidget(lbl_female)
        roles_row.addWidget(self.combo_role_female, 1)
        root.addLayout(roles_row)

        # Строка 2: Выбор главы + Анализ LLM + Удалить строку
        ch_row = QHBoxLayout()
        ch_row.setSpacing(8)
        lbl_ch = QLabel(tr("tts_script.lbl_chapter"))
        lbl_ch.setObjectName("RowDesc")
        self.combo_chapter = FormatComboBox()
        for ch in self._chapters:
            self.combo_chapter.addItem(f"{ch.index}. {ch.title}", ch.index)
        self.combo_chapter.currentIndexChanged.connect(self._on_chapter_changed)

        self.btn_analyze = QPushButton(tr("tts_script.btn_analyze"))
        self.btn_analyze.setObjectName("SecondaryButton")
        self.btn_analyze.setProperty("variant", "secondary")
        self.btn_analyze.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_analyze.clicked.connect(self._on_toggle_analyze)

        self.btn_delete_row = QPushButton(tr("tts_script.btn_delete_row"))
        self.btn_delete_row.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_delete_row.clicked.connect(self._on_delete_selected_row)

        ch_row.addWidget(lbl_ch)
        ch_row.addWidget(self.combo_chapter, 1)
        ch_row.addWidget(self.btn_analyze)
        ch_row.addWidget(self.btn_delete_row)
        root.addLayout(ch_row)

        # Таблица сегментов сценария
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(
            [
                "#",
                tr("tts_script.col_role"),
                tr("tts_script.col_emotion"),
                tr("tts_script.col_pace"),
                tr("tts_script.col_pause"),
                tr("tts_script.col_text"),
            ]
        )
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        hdr_v = self.table.horizontalHeader()
        hdr_v.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hdr_v.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hdr_v.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hdr_v.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        hdr_v.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        hdr_v.setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        root.addWidget(self.table, 1)

        self.lbl_status = QLabel(tr("tts_script.status_idle"))
        self.lbl_status.setObjectName("RowDesc")
        self.lbl_status.setWordWrap(True)
        root.addWidget(self.lbl_status)

        footer = QHBoxLayout()
        footer.addStretch(1)
        btn_cancel = QPushButton(tr("common.cancel"))
        btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_cancel.clicked.connect(self.reject)
        footer.addWidget(btn_cancel)

        btn_apply = QPushButton(tr("tts_script.btn_apply"))
        btn_apply.setObjectName("AccentButton")
        btn_apply.setProperty("variant", "primary")
        btn_apply.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_apply.clicked.connect(self._on_apply)
        footer.addWidget(btn_apply)
        root.addLayout(footer)

    def _role_label(self, role: str) -> str:
        return tr(f"tts_script.role_{role}")

    def _populate_table(self, segments: list[DirectedSegment]) -> None:
        self.table.setRowCount(0)
        for row_idx, seg in enumerate(segments):
            self.table.insertRow(row_idx)
            self.table.setRowHeight(row_idx, 34)

            it_num = QTableWidgetItem(str(row_idx + 1))
            it_num.setFlags(it_num.flags() & ~Qt.ItemFlag.ItemIsEditable)
            it_num.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            it_num.setData(Qt.ItemDataRole.UserRole, seg.kind)
            self.table.setItem(row_idx, 0, it_num)

            cb_role = FormatComboBox()
            for r in DIRECTED_ROLES:
                cb_role.addItem(self._role_label(r), r)
            ri = cb_role.findData(seg.role)
            cb_role.setCurrentIndex(ri if ri >= 0 else 0)
            self.table.setCellWidget(row_idx, 1, cb_role)

            cb_emo = FormatComboBox()
            for e in DIRECTED_EMOTIONS:
                cb_emo.addItem(e, e)
            ei = cb_emo.findData(seg.emotion)
            cb_emo.setCurrentIndex(ei if ei >= 0 else 0)
            self.table.setCellWidget(row_idx, 2, cb_emo)

            cb_pace = FormatComboBox()
            for p in DIRECTED_PACES:
                cb_pace.addItem(p, p)
            pi = cb_pace.findData(seg.pace)
            cb_pace.setCurrentIndex(pi if pi >= 0 else 1)
            self.table.setCellWidget(row_idx, 3, cb_pace)

            it_pause = QTableWidgetItem(str(int(seg.pause_after_ms)))
            it_pause.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.table.setItem(row_idx, 4, it_pause)

            it_txt = QTableWidgetItem(seg.text)
            self.table.setItem(row_idx, 5, it_txt)

        self.lbl_status.setText(tr("tts_script.status_loaded", count=len(segments)))

    def _collect_table_segments(self) -> list[DirectedSegment]:
        self._sync_roles_from_ui()
        base_instruct = str(self._app_settings.get("ai_tts_instruct") or "").strip()
        segs: list[DirectedSegment] = []
        for row_idx in range(self.table.rowCount()):
            it_txt = self.table.item(row_idx, 5)
            txt = (it_txt.text() if it_txt else "").strip()
            if not txt:
                continue
            it_num = self.table.item(row_idx, 0)
            kind = str(it_num.data(Qt.ItemDataRole.UserRole) or "narration") if it_num else "narration"
            cb_role = self.table.cellWidget(row_idx, 1)
            cb_emo = self.table.cellWidget(row_idx, 2)
            cb_pace = self.table.cellWidget(row_idx, 3)
            it_pause = self.table.item(row_idx, 4)

            role = str(cb_role.currentData() or "narrator") if isinstance(cb_role, QComboBox) else "narrator"
            emo = str(cb_emo.currentData() or "neutral") if isinstance(cb_emo, QComboBox) else "neutral"
            pace = str(cb_pace.currentData() or "normal") if isinstance(cb_pace, QComboBox) else "normal"
            try:
                pause_ms = max(0, min(3000, int((it_pause.text() if it_pause else "350").strip())))
            except ValueError:
                pause_ms = 350

            segs.append(
                recompute_segment_prosody(
                    DirectedSegment(
                        text=txt,
                        kind=kind,
                        role=role,
                        emotion=emo,
                        pace=pace,
                        pause_after_ms=pause_ms,
                    ),
                    engine=self._engine,
                    is_ru=self._is_ru,
                    base_instruct=base_instruct,
                    role_voices=self._role_voices,
                    role_profiles=self._role_profiles,
                )
            )
        return segs

    def _save_current_table_if_loaded(self) -> None:
        if self._current_chapter_idx > 0 and self.table.rowCount() > 0:
            self._scripts[self._current_chapter_idx] = self._collect_table_segments()

    def _on_chapter_changed(self, _idx: int) -> None:
        self._save_current_table_if_loaded()
        ch_idx = int(self.combo_chapter.currentData() or 0)
        self._current_chapter_idx = ch_idx
        if ch_idx in self._scripts:
            self._populate_table(self._scripts[ch_idx])
        else:
            self.table.setRowCount(0)
            self.lbl_status.setText(tr("tts_script.status_idle"))

    def _on_delete_selected_row(self) -> None:
        row = self.table.currentRow()
        if row >= 0:
            self.table.removeRow(row)
            for i in range(self.table.rowCount()):
                it = self.table.item(i, 0)
                if it is not None:
                    it.setText(str(i + 1))

    def _on_toggle_analyze(self) -> None:
        if self._closing:
            return
        if self._worker is not None:
            self._worker.cancel()
            self.lbl_status.setText(tr("tts_script.status_cancelling"))
            return
        ch_idx = int(self.combo_chapter.currentData() or 0)
        ch = self._chapter_by_index.get(ch_idx)
        if ch is None:
            return
        self._sync_roles_from_ui()
        blocks = self._fb2_blocks.get(ch.index) or extract_text_blocks_from_chapter(ch.title, ch.text)
        self.btn_analyze.setText(tr("audiobook.btn_stop"))
        self.combo_chapter.setEnabled(False)
        self.lbl_status.setText(tr("tts_script.status_analyzing", name=ch.title))

        worker = _ScriptAnalyzeWorker(
            ch.index,
            blocks,
            engine=self._engine,
            app_settings=self._app_settings,
            lang=self._lang,
            role_voices=self._role_voices,
            role_profiles=self._role_profiles,
            known_characters=self._known_characters,
            cache_path=self._cache_path,
            parent=self,
        )
        self._worker = worker
        worker.finished_script.connect(self._on_analyze_ready)
        worker.finished.connect(self._on_worker_finished)
        worker.start()

    def _on_analyze_ready(self, ch_idx: int, segs: list[DirectedSegment] | None, cancelled: bool, error: str) -> None:
        if self._closing:
            return
        if cancelled:
            self.lbl_status.setText(tr("tts_script.status_cancelled"))
            return
        if error or segs is None:
            self.lbl_status.setText(tr("tts_script.status_error", e=error or "unknown"))
            show_themed_message(self, tr("common.error"), tr("tts_script.status_error", e=error or "unknown"), "error")
            return
        self._scripts[ch_idx] = list(segs)
        if ch_idx == self._current_chapter_idx:
            self._populate_table(segs)

    def _on_worker_finished(self) -> None:
        worker = self.sender()
        if self._worker is worker:
            self._worker = None
        if not self._closing:
            self.btn_analyze.setText(tr("tts_script.btn_analyze"))
            self.combo_chapter.setEnabled(True)
        if worker is not None:
            try:
                worker.deleteLater()
            except RuntimeError:
                pass

    def _on_apply(self) -> None:
        self._save_current_table_if_loaded()
        self._sync_roles_from_ui()
        # Recompute role overrides across all stored chapter scripts
        base_instruct = str(self._app_settings.get("ai_tts_instruct") or "").strip()
        for ch_idx, segs in list(self._scripts.items()):
            self._scripts[ch_idx] = [
                recompute_segment_prosody(
                    s,
                    engine=self._engine,
                    is_ru=self._is_ru,
                    base_instruct=base_instruct,
                    role_voices=self._role_voices,
                    role_profiles=self._role_profiles,
                )
                for s in segs
            ]
        self.accept()

    def _stop_worker(self) -> None:
        self._closing = True
        worker = self._worker
        self._worker = None
        if worker is not None:
            stopped = stop_qthread_safely(worker, timeout_ms=250, label="_ScriptAnalyzeWorker")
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
