from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.i18n import tr
from ui.dialogs.common import (
    ItemViewCheckboxProxyStyle,
    _format_bytes_human,
    apply_themed_dialog_style,
    create_segmented_tabs,
)


class BookInspectorDialog(QDialog):
    """Тематический диалог диагностики структуры и очистки книги (сводка, оглавление, иллюстрации, чистильщик)."""

    def __init__(
        self,
        parent,
        display_name,
        report,
        *,
        source_format="",
        spam_matches=None,
        content_modified=False,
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

        report = report or {}
        warnings = list(report.get("warnings") or [])
        toc = list(report.get("toc") or [])
        images = list(report.get("images") or [])
        self._spam_matches = list(spam_matches or [])
        self._match_by_id = {m.match_id: m for m in self._spam_matches}
        self._checked_match_ids = {m.match_id for m in self._spam_matches if m.confidence == "high"}
        self._content_modified = bool(content_modified)
        self._updating_cleaner_list = False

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

        # --- Вкладка 1: Сводка и предупреждения ---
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
            lines = []
            for w in warnings:
                code = w.get("code", "")
                sev = "✕" if w.get("severity") == "error" else "⚠"
                cnt = w.get("count", 1)
                lines.append(f"{sev} {tr(f'inspector.warn_{code}', count=cnt)}")
            self.warnings_box.setPlainText("\n".join(lines))
        sum_l.addWidget(self.warnings_box, 1)
        self.tabs.addTab(tab_summary, tr("inspector.tab_summary"))

        # --- Вкладка 2: Оглавление (TOC) ---
        tab_toc = QWidget()
        toc_l = QVBoxLayout(tab_toc)
        toc_l.setContentsMargins(4, 10, 4, 4)
        toc_l.setSpacing(8)

        self.toc_tree = QTreeWidget()
        self.toc_tree.setHeaderHidden(True)
        if toc:
            def _add_toc_nodes(parent_item, nodes):
                for nd in nodes:
                    title = nd.get("title") or tr("inspector.untitled_section")
                    item = QTreeWidgetItem([title])
                    if parent_item is None:
                        self.toc_tree.addTopLevelItem(item)
                    else:
                        parent_item.addChild(item)
                    _add_toc_nodes(item, nd.get("children") or [])
            _add_toc_nodes(None, toc)
            self.toc_tree.expandAll()
            toc_l.addWidget(self.toc_tree, 1)
        else:
            lbl_empty = QLabel(tr("inspector.toc_empty"))
            lbl_empty.setObjectName("RowDesc")
            lbl_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            toc_l.addWidget(lbl_empty, 1)
        self.tabs.addTab(tab_toc, tr("inspector.tab_toc", count=report.get("chapter_count", 0)))

        # --- Вкладка 3: Иллюстрации и сноски ---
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

        lbl_media_sum = QLabel(tr(
            "inspector.media_summary",
            img_count=len(images),
            total_size=_format_bytes_human(report.get("total_images_bytes", 0)),
            fn_count=report.get("footnotes_count", 0),
        ))
        lbl_media_sum.setObjectName("RowDesc")
        media_l.addWidget(lbl_media_sum)
        self.tabs.addTab(tab_media, tr("inspector.tab_media", count=len(images)))

        # --- Вкладка 4: Чистильщик спама ---
        tab_cleaner = QWidget()
        clean_l = QVBoxLayout(tab_cleaner)
        clean_l.setContentsMargins(4, 10, 4, 4)
        clean_l.setSpacing(10)

        btn_min_policy = QSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)

        self.cleaner_filter_combo = QComboBox()
        self.cleaner_filter_combo.addItem(tr("inspector.cleaner_filter_all"), "all")
        self.cleaner_filter_combo.addItem(tr("inspector.cleaner_filter_high"), "high")
        self.cleaner_filter_combo.currentIndexChanged.connect(self._populate_cleaner_list)

        self.btn_clean_select_all = QPushButton(tr("inspector.cleaner_btn_select_all"))
        self.btn_clean_select_all.setSizePolicy(btn_min_policy)
        self.btn_clean_select_all.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_clean_select_all.clicked.connect(self._select_all_matches)

        self.btn_clean_select_high = QPushButton(tr("inspector.cleaner_btn_select_high"))
        self.btn_clean_select_high.setSizePolicy(btn_min_policy)
        self.btn_clean_select_high.setToolTip(tr("inspector.cleaner_tip_select_high"))
        self.btn_clean_select_high.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_clean_select_high.clicked.connect(self._select_high_confidence_matches)

        self.btn_clean_unselect_all = QPushButton(tr("inspector.cleaner_btn_unselect_all"))
        self.btn_clean_unselect_all.setSizePolicy(btn_min_policy)
        self.btn_clean_unselect_all.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_clean_unselect_all.clicked.connect(self._clear_selected_matches)

        self.lbl_cleaner_selected = QLabel("")
        self.lbl_cleaner_selected.setObjectName("RowDesc")

        top_bar = QHBoxLayout()
        top_bar.setSpacing(8)
        top_bar.addWidget(QLabel(tr("inspector.cleaner_lbl_filter")))
        top_bar.addWidget(self.cleaner_filter_combo)
        top_bar.addWidget(self.btn_clean_select_all)
        top_bar.addWidget(self.btn_clean_select_high)
        top_bar.addWidget(self.btn_clean_unselect_all)
        top_bar.addStretch(1)
        top_bar.addWidget(self.lbl_cleaner_selected)
        clean_l.addLayout(top_bar)

        self.cleaner_list = QListWidget()
        self._cleaner_list_style = ItemViewCheckboxProxyStyle("Fusion")
        self._cleaner_list_style.setParent(self.cleaner_list)
        self.cleaner_list.setStyle(self._cleaner_list_style)
        self.cleaner_list.setSpacing(2)
        self.cleaner_list.setAlternatingRowColors(False)
        self.cleaner_list.itemChanged.connect(self._on_cleaner_item_changed)
        self.cleaner_list.itemDoubleClicked.connect(self._toggle_cleaner_item)
        self.cleaner_list.currentItemChanged.connect(self._on_cleaner_current_changed)

        self.cleaner_preview = QPlainTextEdit()
        self.cleaner_preview.setReadOnly(True)

        if self._spam_matches:
            splitter = QSplitter(Qt.Orientation.Horizontal)
            splitter.addWidget(self.cleaner_list)
            splitter.addWidget(self.cleaner_preview)
            splitter.setStretchFactor(0, 11)
            splitter.setStretchFactor(1, 10)
            clean_l.addWidget(splitter, 1)
        else:
            lbl_no_spam = QLabel(tr("inspector.cleaner_empty"))
            lbl_no_spam.setObjectName("RowDesc")
            lbl_no_spam.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lbl_no_spam.setWordWrap(True)
            clean_l.addWidget(lbl_no_spam, 1)
            self.cleaner_filter_combo.setEnabled(False)
            self.btn_clean_select_all.setEnabled(False)
            self.btn_clean_select_high.setEnabled(False)
            self.btn_clean_unselect_all.setEnabled(False)

        self.chk_remove_orphan_binaries = QCheckBox(tr("inspector.cleaner_chk_remove_orphans"))
        self.chk_remove_orphan_binaries.setChecked(True)
        self.chk_remove_orphan_binaries.setEnabled(bool(self._spam_matches))
        clean_l.addWidget(self.chk_remove_orphan_binaries)

        self.tabs.addTab(tab_cleaner, tr("inspector.tab_cleaner", count=len(self._spam_matches)))

        c_layout.addWidget(self.tabs, 1)
        root.addWidget(card, 1)

        fmt_upper = str(source_format or "").strip().upper()
        self._is_fb2_source = (not fmt_upper) or fmt_upper.startswith("FB2")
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
        root.addLayout(btn_row)

        self._populate_cleaner_list()
        self._update_cleaner_actions_state()

    def _scope_label(self, scope):
        mapping = {
            "section": tr("inspector.cleaner_scope_section"),
            "chapter_tail": tr("inspector.cleaner_scope_chapter_tail"),
            "paragraph": tr("inspector.cleaner_scope_paragraph"),
            "annotation": tr("inspector.cleaner_scope_annotation"),
        }
        return mapping.get(scope, scope)

    def _position_label(self, pos):
        mapping = {
            "head": tr("inspector.cleaner_pos_head"),
            "tail": tr("inspector.cleaner_pos_tail"),
            "body": tr("inspector.cleaner_pos_body"),
        }
        return mapping.get(pos, pos)

    def _confidence_label(self, conf):
        if conf == "high":
            return tr("inspector.cleaner_conf_high")
        return tr("inspector.cleaner_conf_medium")

    def _populate_cleaner_list(self):
        self._updating_cleaner_list = True
        try:
            self.cleaner_list.clear()
            mode = self.cleaner_filter_combo.currentData() or "all"
            for m in self._spam_matches:
                if mode == "high" and m.confidence != "high":
                    continue
                conf_badge = "●" if m.confidence == "high" else "○"
                loc_detail = m.chapter_title if m.chapter_title else self._position_label(m.position)
                label = (
                    f"{conf_badge} [{self._scope_label(m.scope)} • {loc_detail}] "
                    f"{m.rule_name}"
                )
                item = QListWidgetItem(label)
                item.setData(Qt.ItemDataRole.UserRole, m.match_id)
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                state = (
                    Qt.CheckState.Checked
                    if m.match_id in self._checked_match_ids
                    else Qt.CheckState.Unchecked
                )
                item.setCheckState(state)
                self.cleaner_list.addItem(item)
            if self.cleaner_list.count() > 0:
                self.cleaner_list.setCurrentRow(0)
            else:
                self.cleaner_preview.setPlainText("")
        finally:
            self._updating_cleaner_list = False
        self._update_cleaner_actions_state()

    def _on_cleaner_item_changed(self, item):
        if self._updating_cleaner_list or item is None:
            return
        mid = item.data(Qt.ItemDataRole.UserRole)
        if not mid:
            return
        if item.checkState() == Qt.CheckState.Checked:
            self._checked_match_ids.add(mid)
        else:
            self._checked_match_ids.discard(mid)
        self._update_cleaner_actions_state()

    def _on_cleaner_current_changed(self, current, _previous=None):
        if current is None:
            self.cleaner_preview.setPlainText("")
            return
        mid = current.data(Qt.ItemDataRole.UserRole)
        match = self._match_by_id.get(mid)
        if match is None:
            self.cleaner_preview.setPlainText("")
            return
        parts = [
            f"{tr('inspector.cleaner_preview_rule')} {match.rule_name}",
            f"{tr('inspector.cleaner_preview_meta', scope=self._scope_label(match.scope), pos=self._position_label(match.position), conf=self._confidence_label(match.confidence), chars=match.char_count, paras=match.paragraph_count)}",
            "",
        ]
        if match.context_before:
            parts.append(tr("inspector.cleaner_preview_before"))
            parts.append(match.context_before)
            parts.append("")
        parts.append(tr("inspector.cleaner_preview_fragment"))
        parts.append(match.preview_text)
        if match.context_after:
            parts.append("")
            parts.append(tr("inspector.cleaner_preview_after"))
            parts.append(match.context_after)
        self.cleaner_preview.setPlainText("\n".join(parts))

    def _toggle_cleaner_item(self, item):
        if item is None:
            return
        new_state = (
            Qt.CheckState.Unchecked
            if item.checkState() == Qt.CheckState.Checked
            else Qt.CheckState.Checked
        )
        item.setCheckState(new_state)

    def _select_all_matches(self):
        mode = self.cleaner_filter_combo.currentData() or "all"
        for m in self._spam_matches:
            if mode == "high" and m.confidence != "high":
                continue
            self._checked_match_ids.add(m.match_id)
        self._populate_cleaner_list()

    def _select_high_confidence_matches(self):
        self._checked_match_ids = {m.match_id for m in self._spam_matches if m.confidence == "high"}
        self._populate_cleaner_list()

    def _clear_selected_matches(self):
        self._checked_match_ids.clear()
        self._populate_cleaner_list()

    def _update_cleaner_actions_state(self):
        sel_count = len(self._checked_match_ids)
        total_count = len(self._spam_matches)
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
        self.btn_apply_clean.setEnabled(sel_count > 0)
        self.btn_apply_clean.setVisible(total_count > 0)
        self.btn_save_clean.setEnabled(sel_count > 0 or self._content_modified)
        self.btn_save_clean.setVisible(total_count > 0 or self._content_modified)

    def _collect_cleaner_selection(self):
        self.selected_match_ids = [m.match_id for m in self._spam_matches if m.match_id in self._checked_match_ids]
        self.remove_orphan_binaries = bool(self.chk_remove_orphan_binaries.isChecked())

    def _on_apply_clean_clicked(self):
        self._collect_cleaner_selection()
        if not self.selected_match_ids:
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
