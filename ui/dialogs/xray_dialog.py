"""Тематический диалог генерации X-Ray (глоссарий без спойлеров) и Word Wise."""

from __future__ import annotations

import os
import threading
from pathlib import Path

from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.ai.cache import DEFAULT_AI_CACHE_FILENAME
from core.ai.http import AiCancelledError
from core.ai.xray import (
    WordWiseResult,
    XRayGlossary,
    export_kindle_xray_sqlite,
    generate_wordwise_hints,
    generate_xray_glossary,
)
from core.i18n import LOCALE, tr
from ui.dialogs.common import apply_themed_dialog_style, create_segmented_tabs, show_themed_message
from ui.theme import FormatComboBox, RoundedRowDelegate


class _XRayWorker(QThread):
    """Фоновый поток построения глоссария X-Ray без спойлеров."""

    progress = pyqtSignal(int, int, str)
    finished_xray = pyqtSignal(object, bool, str)  # glossary, cancelled, error

    def __init__(
        self,
        xml_bytes: bytes,
        app_settings: dict,
        *,
        lang: str,
        use_llm: bool,
        cache_path: Path | None,
        parent=None,
    ):
        super().__init__(parent)
        self._xml_bytes = xml_bytes
        self._app_settings = dict(app_settings or {})
        self._lang = lang
        self._use_llm = bool(use_llm)
        self._cache_path = cache_path
        self._cancel_event = threading.Event()

    def cancel(self) -> None:
        self._cancel_event.set()
        self.requestInterruption()

    def run(self) -> None:
        try:
            res = generate_xray_glossary(
                self._xml_bytes,
                self._app_settings,
                lang=self._lang,
                use_llm=self._use_llm,
                cache_path=self._cache_path,
                progress_callback=lambda cur, tot, title: self.progress.emit(cur, tot, title),
                cancel_event=self._cancel_event,
            )
            if not self._cancel_event.is_set() and not self.isInterruptionRequested():
                self.finished_xray.emit(res, False, "")
        except AiCancelledError:
            self.finished_xray.emit(None, True, "")
        except Exception as e:
            if not self._cancel_event.is_set() and not self.isInterruptionRequested():
                self.finished_xray.emit(None, False, str(e))


class _WordWiseWorker(QThread):
    """Фоновый поток построения словаря редких слов Word Wise."""

    progress = pyqtSignal(int, int, str)
    finished_ww = pyqtSignal(object, bool, str)  # result, cancelled, error

    def __init__(
        self,
        xml_bytes: bytes,
        app_settings: dict,
        *,
        target_lang: str,
        difficulty: str,
        use_llm: bool,
        cache_path: Path | None,
        parent=None,
    ):
        super().__init__(parent)
        self._xml_bytes = xml_bytes
        self._app_settings = dict(app_settings or {})
        self._target_lang = target_lang
        self._difficulty = difficulty
        self._use_llm = bool(use_llm)
        self._cache_path = cache_path
        self._cancel_event = threading.Event()

    def cancel(self) -> None:
        self._cancel_event.set()
        self.requestInterruption()

    def run(self) -> None:
        try:
            res = generate_wordwise_hints(
                self._xml_bytes,
                self._app_settings,
                target_lang=self._target_lang,
                difficulty=self._difficulty,
                use_llm=self._use_llm,
                cache_path=self._cache_path,
                progress_callback=lambda cur, tot, word: self.progress.emit(cur, tot, word),
                cancel_event=self._cancel_event,
            )
            if not self._cancel_event.is_set() and not self.isInterruptionRequested():
                self.finished_ww.emit(res, False, "")
        except AiCancelledError:
            self.finished_ww.emit(None, True, "")
        except Exception as e:
            if not self._cancel_event.is_set() and not self.isInterruptionRequested():
                self.finished_ww.emit(None, False, str(e))


class XRayDialog(QDialog):
    """Диалог генерации и просмотра глоссария X-Ray (без спойлеров) и подсказок Word Wise."""

    def __init__(
        self,
        parent,
        book_label: str,
        xml_bytes: bytes,
        *,
        app_settings: dict | None = None,
        base_dir: str | Path | None = None,
    ):
        super().__init__(parent)
        self._lang = LOCALE.lang_code or "ru"
        self._book_label = book_label or ""
        self._xml_bytes = xml_bytes
        self._app_settings = dict(app_settings or {})
        self._cache_path = Path(base_dir) / DEFAULT_AI_CACHE_FILENAME if base_dir else None
        self._closing = False
        self._xray_worker: _XRayWorker | None = None
        self._ww_worker: _WordWiseWorker | None = None
        self._glossary: XRayGlossary | None = None
        self._wordwise: WordWiseResult | None = None

        self.setWindowTitle(tr("xray.title"))
        apply_themed_dialog_style(self, parent)
        self.setModal(True)
        self.resize(860, 620)
        self.setMinimumSize(740, 520)

        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 16)
        root.setSpacing(12)

        hdr = QLabel(f"{tr('xray.header')} — {self._book_label}")
        hdr.setObjectName("SectionHeader")
        root.addWidget(hdr)

        hint = QLabel(tr("xray.subtitle"))
        hint.setObjectName("RowDesc")
        hint.setWordWrap(True)
        root.addWidget(hint)

        self.tabs = create_segmented_tabs(self)
        self.tabs.addTab(self._build_xray_tab(), tr("xray.tab_xray"))
        self.tabs.addTab(self._build_wordwise_tab(), tr("xray.tab_wordwise"))
        root.addWidget(self.tabs, 1)

        footer = QHBoxLayout()
        footer.setSpacing(10)

        self.btn_export_kindle = QPushButton(tr("xray.btn_export_kindle"))
        self.btn_export_kindle.setObjectName("SecondaryButton")
        self.btn_export_kindle.setProperty("variant", "secondary")
        self.btn_export_kindle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_export_kindle.setEnabled(False)
        self.btn_export_kindle.clicked.connect(self._on_export_kindle)
        footer.addWidget(self.btn_export_kindle)

        footer.addStretch(1)

        btn_cancel = QPushButton(tr("common.cancel"))
        btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_cancel.clicked.connect(self.reject)
        footer.addWidget(btn_cancel)

        self.btn_apply = QPushButton(tr("xray.btn_apply_queue"))
        self.btn_apply.setObjectName("AccentButton")
        self.btn_apply.setProperty("variant", "primary")
        self.btn_apply.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_apply.setEnabled(False)
        self.btn_apply.clicked.connect(self.accept)
        footer.addWidget(self.btn_apply)

        root.addLayout(footer)

    def _build_xray_tab(self) -> QWidget:
        tab = QWidget()
        lay = QVBoxLayout(tab)
        lay.setContentsMargins(4, 10, 4, 4)
        lay.setSpacing(10)

        bar = QHBoxLayout()
        bar.setSpacing(10)
        self.chk_xray_llm = QCheckBox(tr("xray.chk_use_llm"))
        self.chk_xray_llm.setCursor(Qt.CursorShape.PointingHandCursor)
        self.chk_xray_llm.setChecked(str(self._app_settings.get("ai_enabled", "false")).lower() == "true")
        bar.addWidget(self.chk_xray_llm)
        bar.addStretch(1)

        self.btn_xray_remove = QPushButton(tr("xray.btn_remove_row"))
        self.btn_xray_remove.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_xray_remove.setEnabled(False)
        self.btn_xray_remove.clicked.connect(self._remove_selected_xray_rows)
        bar.addWidget(self.btn_xray_remove)

        self.btn_xray_run = QPushButton(tr("xray.btn_generate"))
        self.btn_xray_run.setObjectName("AccentButton")
        self.btn_xray_run.setProperty("variant", "primary")
        self.btn_xray_run.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_xray_run.clicked.connect(self._on_toggle_xray)
        bar.addWidget(self.btn_xray_run)
        lay.addLayout(bar)

        self.xray_table = QTableWidget(0, 4)
        self.xray_table.setAlternatingRowColors(False)
        self.xray_table.setShowGrid(False)
        self.xray_table.setHorizontalHeaderLabels(
            [
                tr("xray.col_name"),
                tr("xray.col_category"),
                tr("xray.col_chapter"),
                tr("xray.col_summary"),
            ]
        )
        self.xray_table.verticalHeader().setVisible(False)
        self.xray_table.verticalHeader().setDefaultSectionSize(34)
        self.xray_table.setItemDelegate(RoundedRowDelegate(self.xray_table))
        self.xray_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.xray_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.xray_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        hdr = self.xray_table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.xray_table.setColumnWidth(0, 170)
        self.xray_table.itemSelectionChanged.connect(
            lambda: self.btn_xray_remove.setEnabled(bool(self.xray_table.selectionModel().selectedRows()))
        )
        lay.addWidget(self.xray_table, 1)

        self.lbl_xray_status = QLabel(tr("xray.status_idle"))
        self.lbl_xray_status.setObjectName("RowDesc")
        lay.addWidget(self.lbl_xray_status)
        return tab

    def _build_wordwise_tab(self) -> QWidget:
        tab = QWidget()
        lay = QVBoxLayout(tab)
        lay.setContentsMargins(4, 10, 4, 4)
        lay.setSpacing(10)

        bar = QHBoxLayout()
        bar.setSpacing(10)
        lbl_lang = QLabel(tr("xray.lbl_target_lang"))
        lbl_lang.setObjectName("RowDesc")
        self.combo_ww_lang = FormatComboBox()
        self.combo_ww_lang.addItem("Русский (RU)", "ru")
        self.combo_ww_lang.addItem("English (EN)", "en")
        idx = self.combo_ww_lang.findData(self._lang if self._lang in ("ru", "en") else "ru")
        if idx >= 0:
            self.combo_ww_lang.setCurrentIndex(idx)

        lbl_diff = QLabel(tr("xray.lbl_difficulty"))
        lbl_diff.setObjectName("RowDesc")
        self.combo_ww_diff = FormatComboBox()
        self.combo_ww_diff.addItem(tr("xray.diff_medium"), "medium")
        self.combo_ww_diff.addItem(tr("xray.diff_advanced"), "advanced")

        bar.addWidget(lbl_lang)
        bar.addWidget(self.combo_ww_lang)
        bar.addWidget(lbl_diff)
        bar.addWidget(self.combo_ww_diff)
        bar.addStretch(1)

        self.btn_ww_remove = QPushButton(tr("xray.btn_remove_row"))
        self.btn_ww_remove.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_ww_remove.setEnabled(False)
        self.btn_ww_remove.clicked.connect(self._remove_selected_ww_rows)
        bar.addWidget(self.btn_ww_remove)

        self.btn_ww_run = QPushButton(tr("xray.btn_generate"))
        self.btn_ww_run.setObjectName("AccentButton")
        self.btn_ww_run.setProperty("variant", "primary")
        self.btn_ww_run.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_ww_run.clicked.connect(self._on_toggle_wordwise)
        bar.addWidget(self.btn_ww_run)
        lay.addLayout(bar)

        self.ww_table = QTableWidget(0, 3)
        self.ww_table.setAlternatingRowColors(False)
        self.ww_table.setShowGrid(False)
        self.ww_table.setHorizontalHeaderLabels(
            [
                tr("xray.col_word"),
                tr("xray.col_lemma"),
                tr("xray.col_hint"),
            ]
        )
        self.ww_table.verticalHeader().setVisible(False)
        self.ww_table.verticalHeader().setDefaultSectionSize(34)
        self.ww_table.setItemDelegate(RoundedRowDelegate(self.ww_table))
        self.ww_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.ww_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.ww_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        hdr = self.ww_table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.ww_table.setColumnWidth(0, 150)
        self.ww_table.setColumnWidth(1, 140)
        self.ww_table.itemSelectionChanged.connect(
            lambda: self.btn_ww_remove.setEnabled(bool(self.ww_table.selectionModel().selectedRows()))
        )
        lay.addWidget(self.ww_table, 1)

        self.lbl_ww_status = QLabel(tr("xray.status_ww_idle"))
        self.lbl_ww_status.setObjectName("RowDesc")
        lay.addWidget(self.lbl_ww_status)
        return tab

    def _category_label(self, cat: str) -> str:
        mapping = {
            "character": tr("xray.cat_character"),
            "location": tr("xray.cat_location"),
            "term": tr("xray.cat_term"),
        }
        return mapping.get(cat, tr("xray.cat_term"))

    def _refresh_action_buttons(self) -> None:
        has_xray = self._glossary is not None and bool(self._glossary.entities)
        has_ww = self._wordwise is not None and bool(self._wordwise.hints)
        self.btn_export_kindle.setEnabled(has_xray)
        self.btn_apply.setEnabled(has_xray or has_ww)

    def _on_toggle_xray(self) -> None:
        if self._closing:
            return
        if self._xray_worker is not None:
            self._xray_worker.cancel()
            self.lbl_xray_status.setText(tr("xray.status_cancelling"))
            return
        self.btn_xray_run.setText(tr("xray.btn_cancel"))
        self.lbl_xray_status.setText(tr("xray.status_running"))
        worker = _XRayWorker(
            self._xml_bytes,
            self._app_settings,
            lang=self._lang,
            use_llm=self.chk_xray_llm.isChecked(),
            cache_path=self._cache_path,
            parent=self,
        )
        self._xray_worker = worker
        worker.progress.connect(
            lambda cur, tot, title: self.lbl_xray_status.setText(
                tr("xray.status_progress", cur=cur, total=tot, name=title)
            )
        )
        worker.finished_xray.connect(self._on_xray_ready)
        worker.finished.connect(self._on_xray_finished)
        worker.start()

    def _on_xray_ready(self, glossary: XRayGlossary | None, cancelled: bool, error: str) -> None:
        if self._closing:
            return
        if cancelled:
            self.lbl_xray_status.setText(tr("xray.status_cancelled"))
            return
        if error or glossary is None:
            self.lbl_xray_status.setText(tr("xray.status_error", e=error or "unknown"))
            return
        self._glossary = glossary
        self._populate_xray_table()
        mode_lbl = "LLM" if glossary.used_llm else tr("xray.mode_offline")
        self.lbl_xray_status.setText(
            tr("xray.status_done", count=len(glossary.entities), chapters=glossary.chapters_analyzed, mode=mode_lbl)
        )
        self._refresh_action_buttons()

    def _on_xray_finished(self) -> None:
        worker = self.sender()
        if self._xray_worker is worker:
            self._xray_worker = None
        if hasattr(self, "btn_xray_run"):
            self.btn_xray_run.setText(tr("xray.btn_generate"))
        if worker is not None:
            try:
                worker.deleteLater()
            except RuntimeError:
                pass

    def _populate_xray_table(self) -> None:
        self.xray_table.setRowCount(0)
        if self._glossary is None:
            return
        for ent in self._glossary.entities:
            r = self.xray_table.rowCount()
            self.xray_table.insertRow(r)
            self.xray_table.setItem(r, 0, QTableWidgetItem(ent.name))
            self.xray_table.setItem(r, 1, QTableWidgetItem(self._category_label(ent.category)))
            self.xray_table.setItem(r, 2, QTableWidgetItem(str(ent.first_chapter)))
            it_sum = QTableWidgetItem(ent.summary)
            it_sum.setToolTip(ent.summary)
            self.xray_table.setItem(r, 3, it_sum)

    def _remove_selected_xray_rows(self) -> None:
        if self._glossary is None:
            return
        rows = sorted({idx.row() for idx in self.xray_table.selectionModel().selectedRows()}, reverse=True)
        if not rows:
            return
        entities = list(self._glossary.entities)
        for r in rows:
            if 0 <= r < len(entities):
                entities.pop(r)
        self._glossary = XRayGlossary(
            book_title=self._glossary.book_title,
            language=self._glossary.language,
            entities=entities,
            chapters_analyzed=self._glossary.chapters_analyzed,
            used_llm=self._glossary.used_llm,
        )
        self._populate_xray_table()
        self._refresh_action_buttons()

    def _on_toggle_wordwise(self) -> None:
        if self._closing:
            return
        if self._ww_worker is not None:
            self._ww_worker.cancel()
            self.lbl_ww_status.setText(tr("xray.status_cancelling"))
            return
        target_lang = str(self.combo_ww_lang.currentData() or "ru")
        diff = str(self.combo_ww_diff.currentData() or "medium")
        self.btn_ww_run.setText(tr("xray.btn_cancel"))
        self.lbl_ww_status.setText(tr("xray.status_running"))
        worker = _WordWiseWorker(
            self._xml_bytes,
            self._app_settings,
            target_lang=target_lang,
            difficulty=diff,
            use_llm=self.chk_xray_llm.isChecked(),
            cache_path=self._cache_path,
            parent=self,
        )
        self._ww_worker = worker
        worker.progress.connect(
            lambda cur, tot, word: self.lbl_ww_status.setText(
                tr("xray.status_progress", cur=cur, total=tot, name=word)
            )
        )
        worker.finished_ww.connect(self._on_ww_ready)
        worker.finished.connect(self._on_ww_finished)
        worker.start()

    def _on_ww_ready(self, res: WordWiseResult | None, cancelled: bool, error: str) -> None:
        if self._closing:
            return
        if cancelled:
            self.lbl_ww_status.setText(tr("xray.status_cancelled"))
            return
        if error or res is None:
            self.lbl_ww_status.setText(tr("xray.status_error", e=error or "unknown"))
            return
        self._wordwise = res
        self._populate_ww_table()
        mode_lbl = "LLM" if res.used_llm else tr("xray.mode_offline")
        self.lbl_ww_status.setText(
            tr("xray.status_ww_done", count=len(res.hints), src=res.source_lang.upper(), mode=mode_lbl)
        )
        self._refresh_action_buttons()

    def _on_ww_finished(self) -> None:
        worker = self.sender()
        if self._ww_worker is worker:
            self._ww_worker = None
        if hasattr(self, "btn_ww_run"):
            self.btn_ww_run.setText(tr("xray.btn_generate"))
        if worker is not None:
            try:
                worker.deleteLater()
            except RuntimeError:
                pass

    def _populate_ww_table(self) -> None:
        self.ww_table.setRowCount(0)
        if self._wordwise is None:
            return
        for h in self._wordwise.hints:
            r = self.ww_table.rowCount()
            self.ww_table.insertRow(r)
            self.ww_table.setItem(r, 0, QTableWidgetItem(h.word))
            self.ww_table.setItem(r, 1, QTableWidgetItem(h.lemma))
            it_hint = QTableWidgetItem(h.hint)
            it_hint.setToolTip(h.example or h.hint)
            self.ww_table.setItem(r, 2, it_hint)

    def _remove_selected_ww_rows(self) -> None:
        if self._wordwise is None:
            return
        rows = sorted({idx.row() for idx in self.ww_table.selectionModel().selectedRows()}, reverse=True)
        if not rows:
            return
        hints = list(self._wordwise.hints)
        for r in rows:
            if 0 <= r < len(hints):
                hints.pop(r)
        self._wordwise = WordWiseResult(
            book_title=self._wordwise.book_title,
            source_lang=self._wordwise.source_lang,
            target_lang=self._wordwise.target_lang,
            hints=hints,
            used_llm=self._wordwise.used_llm,
        )
        self._populate_ww_table()
        self._refresh_action_buttons()

    def _on_export_kindle(self) -> None:
        if self._glossary is None or not self._glossary.entities:
            return
        default_name = "XRAY.entities.FBCXRAY001.asc"
        dest, _ = QFileDialog.getSaveFileName(
            self,
            tr("xray.dlg_export_kindle"),
            os.path.join(os.path.expanduser("~"), default_name),
            "Kindle X-Ray (*.asc);;All Files (*)",
        )
        if not dest:
            return
        try:
            saved = export_kindle_xray_sqlite(self._glossary, dest)
            show_themed_message(self, tr("common.success"), tr("xray.msg_export_ok", path=str(saved)), "info")
        except Exception as e:
            show_themed_message(self, tr("common.error"), tr("xray.status_error", e=e), "error")

    def _stop_workers(self) -> None:
        from core.workers import stop_qthread_safely

        self._closing = True
        for attr in ("_xray_worker", "_ww_worker"):
            worker = getattr(self, attr, None)
            setattr(self, attr, None)
            if worker is None:
                continue
            stopped = stop_qthread_safely(worker, timeout_ms=250, label=attr)
            if stopped:
                try:
                    worker.setParent(None)
                    worker.deleteLater()
                except RuntimeError:
                    pass

    def done(self, result: int) -> None:
        self._stop_workers()
        super().done(result)

    def closeEvent(self, event) -> None:
        self._stop_workers()
        super().closeEvent(event)

    def get_results(self) -> tuple[XRayGlossary | None, WordWiseResult | None]:
        """Возвращает сгенерированные ``(glossary, wordwise)``."""
        return self._glossary, self._wordwise
