"""Тонкий координатор диалога диагностики, редактора глав, чистильщика и типографики книги."""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.fb2.structure_editor import StructureEditorSession
from core.i18n import tr
from ui.dialogs.batch_cleaner import (
    BatchCleanerDialog as BatchCleanerDialog,
)
from ui.dialogs.batch_cleaner import (
    CleanerMatchesPanel as CleanerMatchesPanel,
)
from ui.dialogs.batch_cleaner import (
    _cleaner_confidence_label as _cleaner_confidence_label,
)
from ui.dialogs.batch_cleaner import (
    _cleaner_position_label as _cleaner_position_label,
)
from ui.dialogs.batch_cleaner import (
    _cleaner_scope_label as _cleaner_scope_label,
)
from ui.dialogs.batch_cleaner import (
    _format_cleaner_match_preview as _format_cleaner_match_preview,
)
from ui.dialogs.common import (
    _format_bytes_human,
    apply_themed_dialog_style,
    create_segmented_tabs,
)
from ui.dialogs.inspector_cleaner_typo import InspectorCleanerTypoMixin
from ui.dialogs.inspector_toc import InspectorTocMixin


class BookInspectorDialog(InspectorTocMixin, InspectorCleanerTypoMixin, QDialog):
    """Тематический диалог диагностики структуры, редактора глав и очистки книги."""

    def __init__(
        self,
        parent,
        display_name,
        report,
        *,
        source_format="",
        spam_matches=None,
        content_modified=False,
        xml_bytes=None,
        cleaner_rules=None,
        bundled_rules_path=None,
        user_rules_path=None,
    ):
        super().__init__(parent)
        self.setWindowTitle(tr("inspector.title"))
        apply_themed_dialog_style(self, parent)
        self.setModal(True)
        self.setMinimumSize(860, 580)
        self.resize(960, 640)
        self.debug_requested = False
        self.repair_requested = False
        self.clean_action = ""
        self.selected_match_ids = []
        self.remove_orphan_binaries = True
        self.toc_modified = False
        self.edited_xml_bytes = None
        self.typography_options = None
        self.rules_updated = False

        report = report or {}
        warnings = list(report.get("warnings") or [])
        toc = list(report.get("toc") or [])
        images = list(report.get("images") or [])
        self._spam_matches = list(spam_matches or [])
        self._match_by_id = {m.match_id: m for m in self._spam_matches}
        self._checked_match_ids = {m.match_id for m in self._spam_matches if m.confidence == "high"}
        self._content_modified = bool(content_modified)
        self._updating_cleaner_list = False
        self._cleaner_rules = cleaner_rules
        self._bundled_rules_path = bundled_rules_path
        self._user_rules_path = user_rules_path
        self._cleaner_dirty_after_toc = False
        self._cleaner_visited = False
        self._base_xml_bytes = bytes(xml_bytes) if xml_bytes else None
        self._typo_preview_result = None
        self._typo_dirty = True

        self._structure_session = None
        if xml_bytes:
            try:
                self._structure_session = StructureEditorSession(xml_bytes)
            except Exception:
                self._structure_session = None
        self._toc_nodes_by_id = {}
        self._updating_toc_tree = False

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 20, 20, 18)
        root.setSpacing(14)

        card = QFrame()
        card.setObjectName("SectionCard")
        c_layout = QVBoxLayout(card)
        c_layout.setContentsMargins(18, 16, 18, 16)
        c_layout.setSpacing(12)

        hdr = QLabel(tr("inspector.title").upper())
        hdr.setObjectName("SectionHeader")
        c_layout.addWidget(hdr)

        self.tabs = create_segmented_tabs(self)
        btn_min_policy = QSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)

        tab_summary = self._build_summary_tab(display_name, source_format, report, warnings, images)
        self.tabs.addTab(tab_summary, tr("inspector.tab_summary"))

        tab_toc, toc_tab_count = self._build_toc_tab(report, toc, btn_min_policy)
        self.tabs.addTab(tab_toc, tr("inspector.tab_toc", count=toc_tab_count))

        tab_media = self._build_media_tab(report, images)
        self.tabs.addTab(tab_media, tr("inspector.tab_media", count=len(images)))

        tab_cleaner = self._build_cleaner_tab(btn_min_policy)
        self.tabs.addTab(tab_cleaner, tr("inspector.tab_cleaner", count=len(self._spam_matches)))

        tab_typo = self._build_typography_tab(btn_min_policy)
        self.tabs.addTab(tab_typo, tr("inspector.tab_typography"))
        self.tabs.currentChanged.connect(self._on_tab_changed)

        c_layout.addWidget(self.tabs, 1)
        root.addWidget(card, 1)

        fmt_upper = str(source_format or "").strip().upper()
        self._is_fb2_source = (not fmt_upper) or fmt_upper.startswith("FB2")
        root.addLayout(self._build_action_buttons(warnings, btn_min_policy))

        self._populate_cleaner_list()
        self._update_cleaner_actions_state()

    def _build_summary_tab(self, display_name, source_format, report, warnings, images):
        tab_summary = QWidget()
        sum_l = QVBoxLayout(tab_summary)
        sum_l.setContentsMargins(4, 10, 4, 4)
        sum_l.setSpacing(12)

        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        form.setHorizontalSpacing(16)
        form.setVerticalSpacing(6)

        if report.get("xml_valid_strict"):
            xml_status_txt = tr("inspector.xml_ok")
        elif report.get("xml_recovered"):
            xml_status_txt = tr("inspector.xml_recovered")
        else:
            xml_status_txt = tr("inspector.xml_error")

        def _val_lbl(txt):
            lbl = QLabel(str(txt))
            lbl.setObjectName("RowDesc")
            lbl.setWordWrap(True)
            lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            return lbl

        file_label = f"{display_name}  [{source_format}]" if (display_name and source_format) else (display_name or "—")
        form.addRow(QLabel(tr("inspector.lbl_file")), _val_lbl(file_label))
        form.addRow(QLabel(tr("inspector.lbl_size")), _val_lbl(_format_bytes_human(report.get("file_size_bytes", 0))))
        form.addRow(QLabel(tr("inspector.lbl_encoding")), _val_lbl((report.get("encoding") or "utf-8").upper()))
        form.addRow(QLabel(tr("inspector.lbl_xml_status")), _val_lbl(xml_status_txt))
        form.addRow(QLabel(tr("inspector.lbl_chapters")), _val_lbl(report.get("chapter_count", 0)))
        form.addRow(QLabel(tr("inspector.lbl_paragraphs")), _val_lbl(report.get("paragraph_count", 0)))
        form.addRow(QLabel(tr("inspector.lbl_footnotes")), _val_lbl(report.get("footnotes_count", 0)))
        img_summary = f"{len(images)} ({_format_bytes_human(report.get('total_images_bytes', 0))})"
        form.addRow(QLabel(tr("inspector.lbl_images")), _val_lbl(img_summary))

        high_cnt = sum(1 for m in self._spam_matches if m.confidence == "high")
        if self._spam_matches:
            spam_txt = tr("inspector.cleaner_summary_found", total=len(self._spam_matches), high=high_cnt)
        else:
            spam_txt = tr("inspector.cleaner_summary_clean")
        if self._content_modified:
            spam_txt = f"{spam_txt}  •  {tr('inspector.cleaner_summary_modified')}"
        form.addRow(QLabel(tr("inspector.lbl_cleaner_status")), _val_lbl(spam_txt))
        sum_l.addLayout(form)

        w_hdr = QLabel(tr("inspector.sec_warnings"))
        w_hdr.setObjectName("SectionHeader")
        sum_l.addWidget(w_hdr)

        self.warnings_box = QPlainTextEdit()
        self.warnings_box.setReadOnly(True)
        self.warnings_box.setMinimumHeight(110)
        if not warnings:
            self.warnings_box.setPlainText(tr("inspector.no_warnings"))
        else:
            xml_errors = list(report.get("xml_errors") or [])
            lines = []
            for w in warnings:
                code = w.get("code", "")
                sev = "✕" if w.get("severity") == "error" else "⚠"
                cnt = w.get("count", 1)
                lines.append(f"{sev} {tr(f'inspector.warn_{code}', count=cnt)}")
                if code == "broken_xml" and xml_errors:
                    for err in xml_errors:
                        lines.append(
                            "   • "
                            + tr(
                                "inspector.xml_error_line",
                                line=err.get("line", 0),
                                column=err.get("column", 0),
                                message=err.get("message", ""),
                            )
                        )
            self.warnings_box.setPlainText("\n".join(lines))
        sum_l.addWidget(self.warnings_box, 1)
        return tab_summary

    def _build_media_tab(self, report, images):
        tab_media = QWidget()
        media_l = QVBoxLayout(tab_media)
        media_l.setContentsMargins(4, 10, 4, 4)
        media_l.setSpacing(8)

        self.media_table = QTableWidget(len(images), 5)
        media_cols = tr("inspector.media_cols")
        if not isinstance(media_cols, list) or len(media_cols) != 5:
            media_cols = ["ID", "Type", "Dimensions", "Size", "Status"]
        self.media_table.setHorizontalHeaderLabels(media_cols)
        self.media_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.media_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.media_table.verticalHeader().setVisible(False)
        self.media_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for c in (1, 2, 3, 4):
            self.media_table.horizontalHeader().setSectionResizeMode(c, QHeaderView.ResizeMode.ResizeToContents)

        for r, img in enumerate(images):
            id_txt = tr("inspector.media_cover_badge", id=img["id"]) if img.get("is_cover") else img["id"]
            dims_txt = f"{img['width']}×{img['height']}" if (img.get("width") and img.get("height")) else "—"
            size_txt = _format_bytes_human(img.get("size_bytes", 0))
            if not img.get("valid"):
                st_txt = tr("inspector.media_broken")
            elif img.get("oversized"):
                st_txt = tr("inspector.media_oversized")
            else:
                st_txt = tr("inspector.media_ok")
            for col, val in enumerate((id_txt, img.get("content_type", ""), dims_txt, size_txt, st_txt)):
                self.media_table.setItem(r, col, QTableWidgetItem(str(val)))
        media_l.addWidget(self.media_table, 1)

        lbl_media_sum = QLabel(
            tr(
                "inspector.media_summary",
                img_count=len(images),
                total_size=_format_bytes_human(report.get("total_images_bytes", 0)),
                fn_count=report.get("footnotes_count", 0),
            )
        )
        lbl_media_sum.setObjectName("RowDesc")
        media_l.addWidget(lbl_media_sum)
        return tab_media

    def _build_action_buttons(self, warnings, btn_min_policy):
        repairable_codes = {"broken_xml", "invalid_binary", "oversized_image"}
        can_repair = self._is_fb2_source and any(w.get("code") in repairable_codes for w in warnings)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        self.btn_repair = QPushButton(tr("inspector.btn_repair_fb2"))
        self.btn_repair.setObjectName("SecondaryButton")
        self.btn_repair.setProperty("variant", "secondary")
        self.btn_repair.setSizePolicy(btn_min_policy)
        self.btn_repair.setToolTip(tr("inspector.tip_repair_fb2"))
        self.btn_repair.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_repair.setEnabled(can_repair)
        if not self._is_fb2_source:
            self.btn_repair.setVisible(False)
        self.btn_repair.clicked.connect(self._on_repair_clicked)
        btn_row.addWidget(self.btn_repair)

        self.btn_debug = QPushButton(tr("inspector.btn_debug_convert"))
        self.btn_debug.setSizePolicy(btn_min_policy)
        self.btn_debug.setToolTip(tr("inspector.tip_debug_convert"))
        self.btn_debug.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_debug.clicked.connect(self._on_debug_clicked)
        btn_row.addWidget(self.btn_debug)

        self.btn_reset_clean = QPushButton(tr("inspector.btn_reset_clean"))
        self.btn_reset_clean.setSizePolicy(btn_min_policy)
        self.btn_reset_clean.setToolTip(tr("inspector.tip_reset_clean"))
        self.btn_reset_clean.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_reset_clean.setVisible(self._content_modified)
        self.btn_reset_clean.clicked.connect(self._on_reset_clean_clicked)
        btn_row.addWidget(self.btn_reset_clean)

        btn_row.addStretch()

        save_btn_label = (
            tr("inspector.btn_save_clean_source")
            if self._is_fb2_source
            else tr("inspector.btn_export_clean_fb2")
        )
        save_btn_tip = (
            tr("inspector.tip_save_clean_source")
            if self._is_fb2_source
            else tr("inspector.tip_export_clean_fb2")
        )
        self.btn_save_clean = QPushButton(save_btn_label)
        self.btn_save_clean.setObjectName("SecondaryButton")
        self.btn_save_clean.setProperty("variant", "secondary")
        self.btn_save_clean.setSizePolicy(btn_min_policy)
        self.btn_save_clean.setToolTip(save_btn_tip)
        self.btn_save_clean.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_save_clean.clicked.connect(self._on_save_or_export_clean_clicked)
        btn_row.addWidget(self.btn_save_clean)

        self.btn_apply_clean = QPushButton(tr("inspector.btn_apply_clean_queue"))
        self.btn_apply_clean.setObjectName("AccentButton")
        self.btn_apply_clean.setProperty("variant", "primary")
        self.btn_apply_clean.setSizePolicy(btn_min_policy)
        self.btn_apply_clean.setToolTip(tr("inspector.tip_apply_clean_queue"))
        self.btn_apply_clean.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_apply_clean.clicked.connect(self._on_apply_clean_clicked)
        btn_row.addWidget(self.btn_apply_clean)

        self.btn_close = QPushButton(tr("inspector.btn_close"))
        self.btn_close.setSizePolicy(btn_min_policy)
        self.btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_close.setDefault(True)
        self.btn_close.clicked.connect(self.accept)
        btn_row.addWidget(self.btn_close)
        return btn_row

    def _on_tab_changed(self, idx):
        if idx == 3:
            self._cleaner_visited = True
            if self._cleaner_dirty_after_toc and self._structure_session is not None:
                self._rescan_cleaner_from_toc()
        elif idx == 4 and self._typo_dirty and self._base_xml_bytes:
            self._run_typography_preview()

    def _update_cleaner_actions_state(self):
        sel_count = len(self._checked_match_ids)
        total_count = len(self._spam_matches)
        toc_mod = self._is_toc_modified()
        typo_mod = self._has_typography_pending()
        has_visible = self.cleaner_list.count() > 0
        has_high = any(m.confidence == "high" for m in self._spam_matches)
        if total_count > 0:
            self.lbl_cleaner_selected.setText(
                tr("inspector.cleaner_selected_count", selected=sel_count, total=total_count)
            )
        else:
            self.lbl_cleaner_selected.setText("")
        self.btn_clean_select_all.setEnabled(has_visible)
        self.btn_clean_select_high.setEnabled(has_high)
        self.btn_clean_unselect_all.setEnabled(sel_count > 0)
        self.btn_apply_clean.setEnabled(sel_count > 0 or toc_mod or typo_mod)
        self.btn_apply_clean.setVisible(total_count > 0 or toc_mod or typo_mod)
        self.btn_save_clean.setEnabled(sel_count > 0 or toc_mod or typo_mod or self._content_modified)
        self.btn_save_clean.setVisible(total_count > 0 or toc_mod or typo_mod or self._content_modified)

    def _collect_cleaner_selection(self):
        self.toc_modified = self._is_toc_modified()
        self.edited_xml_bytes = self._structure_session.to_xml_bytes() if self.toc_modified else None
        self.typography_options = self._get_typography_options() if self._has_typography_pending() else None
        # Если пользователь правил оглавление или типографику и не заходил в Чистильщик, не удаляем спам без его просмотра
        if (self.toc_modified or self.typography_options is not None) and (
            self._cleaner_dirty_after_toc or not self._cleaner_visited
        ):
            self.selected_match_ids = []
        else:
            self.selected_match_ids = [m.match_id for m in self._spam_matches if m.match_id in self._checked_match_ids]
        self.remove_orphan_binaries = bool(self.chk_remove_orphan_binaries.isChecked())

    def _on_apply_clean_clicked(self):
        self._collect_cleaner_selection()
        if not self.selected_match_ids and not self.toc_modified and self.typography_options is None:
            return
        self.clean_action = "apply_queue"
        self.accept()

    def _on_save_or_export_clean_clicked(self):
        self._collect_cleaner_selection()
        self.clean_action = "save_source" if self._is_fb2_source else "export_fb2"
        self.accept()

    def _on_reset_clean_clicked(self):
        self.clean_action = "reset_clean"
        self.accept()

    def _on_repair_clicked(self):
        self.repair_requested = True
        self.accept()

    def _on_debug_clicked(self):
        self.debug_requested = True
        self.accept()
