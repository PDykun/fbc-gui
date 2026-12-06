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
    QInputDialog,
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

from core.fb2.cleaner import scan_fb2_for_spam
from core.fb2.cleaner_rules import load_cleaner_rules
from core.fb2.structure_editor import StructureEditorSession
from core.fb2.typography import TypographyOptions, preview_fb2_typography
from core.i18n import LOCALE, tr
from ui.dialogs.cleaner_rules import CleanerRulesDialog
from ui.dialogs.common import (
    ItemViewCheckboxProxyStyle,
    _format_bytes_human,
    apply_themed_dialog_style,
    create_segmented_tabs,
)


class BookInspectorDialog(QDialog):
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

        # --- Вкладка 2: Оглавление и интерактивный редактор структуры глав ---
        tab_toc = QWidget()
        toc_l = QVBoxLayout(tab_toc)
        toc_l.setContentsMargins(4, 10, 4, 4)
        toc_l.setSpacing(8)

        self.toc_tree = QTreeWidget()
        self.toc_tree.setHeaderHidden(True)
        self.toc_tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)

        self.toc_blocks_list = QListWidget()
        self.toc_blocks_list.setSpacing(2)
        self.toc_blocks_list.setWordWrap(True)
        self.lbl_toc_blocks_hdr = QLabel("")
        self.lbl_toc_blocks_hdr.setObjectName("RowDesc")
        self.lbl_toc_blocks_hdr.setWordWrap(True)
        self.lbl_toc_status = QLabel("")
        self.lbl_toc_status.setObjectName("RowDesc")

        def _make_toc_btn(label_key, tip_key, slot):
            btn = QPushButton(tr(label_key))
            btn.setSizePolicy(btn_min_policy)
            btn.setToolTip(tr(tip_key))
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(slot)
            return btn

        self.btn_toc_rename = _make_toc_btn("inspector.toc_btn_rename", "inspector.toc_tip_rename", self._on_toc_rename)
        self.btn_toc_merge_prev = _make_toc_btn(
            "inspector.toc_btn_merge_prev", "inspector.toc_tip_merge_prev", self._on_toc_merge_prev
        )
        self.btn_toc_split = _make_toc_btn("inspector.toc_btn_split", "inspector.toc_tip_split", self._on_toc_split)
        self.btn_toc_promote = _make_toc_btn("inspector.toc_btn_promote", "inspector.toc_tip_promote", self._on_toc_promote)
        self.btn_toc_demote = _make_toc_btn("inspector.toc_btn_demote", "inspector.toc_tip_demote", self._on_toc_demote)
        self.btn_toc_up = _make_toc_btn("inspector.toc_btn_up", "inspector.toc_tip_up", lambda: self._on_toc_move(-1))
        self.btn_toc_down = _make_toc_btn("inspector.toc_btn_down", "inspector.toc_tip_down", lambda: self._on_toc_move(1))
        self.btn_toc_delete = _make_toc_btn("inspector.toc_btn_delete", "inspector.toc_tip_delete", self._on_toc_delete)
        self.btn_toc_undo = _make_toc_btn("inspector.toc_btn_undo", "inspector.toc_tip_undo", self._on_toc_undo)

        if self._structure_session is not None and self._structure_session.get_section_count() > 0:
            toc_bar = QHBoxLayout()
            toc_bar.setSpacing(6)
            for b in (
                self.btn_toc_rename,
                self.btn_toc_merge_prev,
                self.btn_toc_split,
                self.btn_toc_promote,
                self.btn_toc_demote,
                self.btn_toc_up,
                self.btn_toc_down,
                self.btn_toc_delete,
                self.btn_toc_undo,
            ):
                toc_bar.addWidget(b)
            toc_bar.addStretch(1)
            toc_bar.addWidget(self.lbl_toc_status)
            toc_l.addLayout(toc_bar)

            right_pane = QWidget()
            rp_l = QVBoxLayout(right_pane)
            rp_l.setContentsMargins(0, 0, 0, 0)
            rp_l.setSpacing(6)
            rp_l.addWidget(self.lbl_toc_blocks_hdr)
            rp_l.addWidget(self.toc_blocks_list, 1)

            toc_splitter = QSplitter(Qt.Orientation.Horizontal)
            toc_splitter.addWidget(self.toc_tree)
            toc_splitter.addWidget(right_pane)
            toc_splitter.setStretchFactor(0, 10)
            toc_splitter.setStretchFactor(1, 11)
            toc_l.addWidget(toc_splitter, 1)

            self.toc_tree.currentItemChanged.connect(self._on_toc_current_changed)
            self.toc_tree.itemDoubleClicked.connect(lambda _it, _col: self._on_toc_rename())
            self.toc_blocks_list.currentItemChanged.connect(self._update_toc_buttons_state)
            self._populate_toc_editor_tree()
            toc_tab_count = self._structure_session.get_section_count()
        elif toc:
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
            toc_tab_count = report.get("chapter_count", 0)
        else:
            lbl_empty = QLabel(tr("inspector.toc_empty"))
            lbl_empty.setObjectName("RowDesc")
            lbl_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            toc_l.addWidget(lbl_empty, 1)
            toc_tab_count = report.get("chapter_count", 0)
        self.tabs.addTab(tab_toc, tr("inspector.tab_toc", count=toc_tab_count))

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

        self.btn_cleaner_rules = QPushButton(tr("inspector.cleaner_btn_rules"))
        self.btn_cleaner_rules.setSizePolicy(btn_min_policy)
        self.btn_cleaner_rules.setToolTip(tr("inspector.cleaner_tip_rules"))
        self.btn_cleaner_rules.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_cleaner_rules.setVisible(bool(self._user_rules_path))
        self.btn_cleaner_rules.clicked.connect(self._on_open_cleaner_rules)

        self.lbl_cleaner_selected = QLabel("")
        self.lbl_cleaner_selected.setObjectName("RowDesc")

        top_bar = QHBoxLayout()
        top_bar.setSpacing(8)
        top_bar.addWidget(QLabel(tr("inspector.cleaner_lbl_filter")))
        top_bar.addWidget(self.cleaner_filter_combo)
        top_bar.addWidget(self.btn_clean_select_all)
        top_bar.addWidget(self.btn_clean_select_high)
        top_bar.addWidget(self.btn_clean_unselect_all)
        top_bar.addWidget(self.btn_cleaner_rules)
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

        self._cleaner_splitter = QSplitter(Qt.Orientation.Horizontal)
        self._cleaner_splitter.addWidget(self.cleaner_list)
        self._cleaner_splitter.addWidget(self.cleaner_preview)
        self._cleaner_splitter.setStretchFactor(0, 11)
        self._cleaner_splitter.setStretchFactor(1, 10)
        clean_l.addWidget(self._cleaner_splitter, 1)

        self._lbl_no_spam = QLabel(tr("inspector.cleaner_empty"))
        self._lbl_no_spam.setObjectName("RowDesc")
        self._lbl_no_spam.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._lbl_no_spam.setWordWrap(True)
        clean_l.addWidget(self._lbl_no_spam, 1)

        has_spam = bool(self._spam_matches)
        self._cleaner_splitter.setVisible(has_spam)
        self._lbl_no_spam.setVisible(not has_spam)
        self.cleaner_filter_combo.setEnabled(has_spam)

        self.chk_remove_orphan_binaries = QCheckBox(tr("inspector.cleaner_chk_remove_orphans"))
        self.chk_remove_orphan_binaries.setChecked(True)
        self.chk_remove_orphan_binaries.setEnabled(has_spam)
        clean_l.addWidget(self.chk_remove_orphan_binaries)

        self.tabs.addTab(tab_cleaner, tr("inspector.tab_cleaner", count=len(self._spam_matches)))

        # --- Вкладка 5: Типографский корректор текста ---
        tab_typo = QWidget()
        typo_l = QVBoxLayout(tab_typo)
        typo_l.setContentsMargins(4, 10, 4, 4)
        typo_l.setSpacing(10)

        opts_row1 = QHBoxLayout()
        opts_row1.setSpacing(16)
        self.chk_typo_ocr = QCheckBox(tr("inspector.typo_chk_ocr"))
        self.chk_typo_ocr.setChecked(True)
        self.chk_typo_ocr.setToolTip(tr("inspector.typo_tip_ocr"))
        self.chk_typo_ocr.toggled.connect(self._on_typo_option_toggled)
        opts_row1.addWidget(self.chk_typo_ocr)

        self.chk_typo_dialogues = QCheckBox(tr("inspector.typo_chk_dialogues"))
        self.chk_typo_dialogues.setChecked(True)
        self.chk_typo_dialogues.setToolTip(tr("inspector.typo_tip_dialogues"))
        self.chk_typo_dialogues.toggled.connect(self._on_typo_option_toggled)
        opts_row1.addWidget(self.chk_typo_dialogues)
        opts_row1.addStretch(1)
        typo_l.addLayout(opts_row1)

        opts_row2 = QHBoxLayout()
        opts_row2.setSpacing(16)
        self.chk_typo_punct = QCheckBox(tr("inspector.typo_chk_punct"))
        self.chk_typo_punct.setChecked(True)
        self.chk_typo_punct.setToolTip(tr("inspector.typo_tip_punct"))
        self.chk_typo_punct.toggled.connect(self._on_typo_option_toggled)
        opts_row2.addWidget(self.chk_typo_punct)

        self.chk_typo_yo = QCheckBox(tr("inspector.typo_chk_yo"))
        self.chk_typo_yo.setChecked(False)
        self.chk_typo_yo.setToolTip(tr("inspector.typo_tip_yo"))
        self.chk_typo_yo.toggled.connect(self._on_typo_option_toggled)
        opts_row2.addWidget(self.chk_typo_yo)
        opts_row2.addStretch(1)
        typo_l.addLayout(opts_row2)

        typo_ctrl = QHBoxLayout()
        typo_ctrl.setSpacing(10)
        self.btn_typo_preview = QPushButton(tr("inspector.typo_btn_preview"))
        self.btn_typo_preview.setObjectName("SecondaryButton")
        self.btn_typo_preview.setProperty("variant", "secondary")
        self.btn_typo_preview.setSizePolicy(btn_min_policy)
        self.btn_typo_preview.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_typo_preview.clicked.connect(self._run_typography_preview)
        typo_ctrl.addWidget(self.btn_typo_preview)

        self.chk_typo_apply = QCheckBox(tr("inspector.typo_chk_apply"))
        self.chk_typo_apply.setChecked(False)
        self.chk_typo_apply.setToolTip(tr("inspector.typo_tip_apply"))
        self.chk_typo_apply.toggled.connect(lambda _chk: self._update_cleaner_actions_state())
        typo_ctrl.addWidget(self.chk_typo_apply)
        typo_ctrl.addStretch(1)
        typo_l.addLayout(typo_ctrl)

        self.lbl_typo_summary = QLabel(tr("inspector.typo_summary_idle"))
        self.lbl_typo_summary.setObjectName("RowDesc")
        self.lbl_typo_summary.setWordWrap(True)
        typo_l.addWidget(self.lbl_typo_summary)

        self.typo_samples_list = QListWidget()
        self.typo_samples_list.setSpacing(2)
        self.typo_samples_list.setAlternatingRowColors(False)
        self.typo_samples_list.currentRowChanged.connect(self._on_typo_sample_selected)

        self.typo_diff_preview = QPlainTextEdit()
        self.typo_diff_preview.setReadOnly(True)

        self._typo_splitter = QSplitter(Qt.Orientation.Horizontal)
        self._typo_splitter.addWidget(self.typo_samples_list)
        self._typo_splitter.addWidget(self.typo_diff_preview)
        self._typo_splitter.setStretchFactor(0, 10)
        self._typo_splitter.setStretchFactor(1, 11)
        typo_l.addWidget(self._typo_splitter, 1)

        self._lbl_typo_empty = QLabel(tr("inspector.typo_empty"))
        self._lbl_typo_empty.setObjectName("RowDesc")
        self._lbl_typo_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._lbl_typo_empty.setWordWrap(True)
        self._lbl_typo_empty.setVisible(False)
        typo_l.addWidget(self._lbl_typo_empty, 1)

        has_xml = bool(self._base_xml_bytes)
        for w in (
            self.chk_typo_ocr,
            self.chk_typo_dialogues,
            self.chk_typo_punct,
            self.chk_typo_yo,
            self.btn_typo_preview,
            self.chk_typo_apply,
        ):
            w.setEnabled(has_xml)
        if not has_xml:
            self._typo_splitter.setVisible(False)
            self._lbl_typo_empty.setText(tr("inspector.typo_no_xml"))
            self._lbl_typo_empty.setVisible(True)

        self.tabs.addTab(tab_typo, tr("inspector.tab_typography"))
        self.tabs.currentChanged.connect(self._on_tab_changed)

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

    # --- Редактор структуры глав (Вкладка 2) ---

    def _is_toc_modified(self):
        return bool(self._structure_session is not None and self._structure_session.is_modified)

    def _selected_toc_section_id(self):
        cur = self.toc_tree.currentItem()
        if cur is None:
            return ""
        return str(cur.data(0, Qt.ItemDataRole.UserRole) or "")

    def _populate_toc_editor_tree(self, select_id=""):
        if self._structure_session is None:
            return
        self._updating_toc_tree = True
        try:
            self.toc_tree.clear()
            self._toc_nodes_by_id.clear()
            target_item = None

            def _add_nodes(parent_item, nodes):
                nonlocal target_item
                for nd in nodes:
                    self._toc_nodes_by_id[nd.section_id] = nd
                    title = nd.title or tr("inspector.untitled_section")
                    if nd.paragraph_count > 0:
                        label = f"{title}  {tr('inspector.toc_para_suffix', count=nd.paragraph_count)}"
                    else:
                        label = title
                    item = QTreeWidgetItem([label])
                    item.setData(0, Qt.ItemDataRole.UserRole, nd.section_id)
                    if parent_item is None:
                        self.toc_tree.addTopLevelItem(item)
                    else:
                        parent_item.addChild(item)
                    if select_id and nd.section_id == select_id:
                        target_item = item
                    _add_nodes(item, nd.children)

            _add_nodes(None, self._structure_session.get_tree())
            self.toc_tree.expandAll()
            if target_item is not None:
                self.toc_tree.setCurrentItem(target_item)
            elif self.toc_tree.topLevelItemCount() > 0:
                self.toc_tree.setCurrentItem(self.toc_tree.topLevelItem(0))
        finally:
            self._updating_toc_tree = False

        self._refresh_toc_blocks_view()
        self._update_toc_buttons_state()
        if hasattr(self, "tabs") and self.tabs.count() > 1:
            self.tabs.setTabText(1, tr("inspector.tab_toc", count=self._structure_session.get_section_count()))
        self.lbl_toc_status.setText(tr("inspector.toc_modified_badge") if self._is_toc_modified() else "")

    def _on_toc_current_changed(self, _current=None, _previous=None):
        if self._updating_toc_tree:
            return
        self._refresh_toc_blocks_view()
        self._update_toc_buttons_state()

    def _refresh_toc_blocks_view(self):
        self.toc_blocks_list.clear()
        sid = self._selected_toc_section_id()
        nd = self._toc_nodes_by_id.get(sid)
        if nd is None:
            self.lbl_toc_blocks_hdr.setText("")
            return
        if nd.has_children:
            self.lbl_toc_blocks_hdr.setText(tr("inspector.toc_blocks_nested", count=len(nd.children)))
            return
        if not nd.blocks:
            self.lbl_toc_blocks_hdr.setText(tr("inspector.toc_blocks_empty"))
            return
        self.lbl_toc_blocks_hdr.setText(tr("inspector.toc_blocks_header", count=len(nd.blocks)))
        for idx, blk in enumerate(nd.blocks, start=1):
            it = QListWidgetItem(f"{idx}. {blk.preview}")
            it.setData(Qt.ItemDataRole.UserRole, (blk.child_index, blk.is_splittable))
            self.toc_blocks_list.addItem(it)

    def _update_toc_buttons_state(self, *_args):
        if self._structure_session is None:
            return
        sid = self._selected_toc_section_id()
        caps = self._structure_session.get_capabilities(sid)
        self.btn_toc_rename.setEnabled(caps["rename"])
        self.btn_toc_merge_prev.setEnabled(caps["merge_prev"])
        self.btn_toc_promote.setEnabled(caps["promote"])
        self.btn_toc_demote.setEnabled(caps["demote"])
        self.btn_toc_up.setEnabled(caps["move_up"])
        self.btn_toc_down.setEnabled(caps["move_down"])
        self.btn_toc_delete.setEnabled(caps["delete"])
        self.btn_toc_undo.setEnabled(self._structure_session.can_undo)

        can_split_now = False
        if caps["split"]:
            cur_blk = self.toc_blocks_list.currentItem()
            if cur_blk is not None:
                data = cur_blk.data(Qt.ItemDataRole.UserRole)
                if isinstance(data, tuple) and len(data) == 2 and bool(data[1]):
                    can_split_now = True
        self.btn_toc_split.setEnabled(can_split_now)

    def _after_toc_mutated(self, select_id=""):
        self._cleaner_dirty_after_toc = True
        self._typo_dirty = True
        self._populate_toc_editor_tree(select_id=select_id)
        if hasattr(self, "btn_apply_clean"):
            self._update_cleaner_actions_state()

    def _on_toc_rename(self):
        if self._structure_session is None:
            return
        sid = self._selected_toc_section_id()
        nd = self._toc_nodes_by_id.get(sid)
        if nd is None:
            return
        new_title, ok = QInputDialog.getText(
            self,
            tr("inspector.toc_dlg_rename_title"),
            tr("inspector.toc_dlg_rename_prompt"),
            text=nd.title,
        )
        if not ok:
            return
        new_sid = self._structure_session.rename_section(sid, new_title)
        if new_sid:
            self._after_toc_mutated(select_id=new_sid)

    def _on_toc_merge_prev(self):
        if self._structure_session is None:
            return
        sid = self._selected_toc_section_id()
        new_sid = self._structure_session.merge_with_previous(sid)
        if new_sid:
            self._after_toc_mutated(select_id=new_sid)

    def _on_toc_split(self):
        if self._structure_session is None:
            return
        sid = self._selected_toc_section_id()
        cur_blk = self.toc_blocks_list.currentItem()
        if not sid or cur_blk is None:
            return
        data = cur_blk.data(Qt.ItemDataRole.UserRole)
        if not (isinstance(data, tuple) and len(data) == 2 and data[1]):
            return
        child_idx = int(data[0])
        default_title = tr("inspector.toc_default_split_title")
        new_title, ok = QInputDialog.getText(
            self,
            tr("inspector.toc_dlg_split_title"),
            tr("inspector.toc_dlg_split_prompt"),
            text=default_title,
        )
        if not ok:
            return
        new_sid = self._structure_session.split_section(sid, child_idx, new_title=new_title)
        if new_sid:
            self._after_toc_mutated(select_id=new_sid)

    def _on_toc_promote(self):
        if self._structure_session is None:
            return
        sid = self._selected_toc_section_id()
        new_sid = self._structure_session.promote_section(sid)
        if new_sid:
            self._after_toc_mutated(select_id=new_sid)

    def _on_toc_demote(self):
        if self._structure_session is None:
            return
        sid = self._selected_toc_section_id()
        new_sid = self._structure_session.demote_section(sid)
        if new_sid:
            self._after_toc_mutated(select_id=new_sid)

    def _on_toc_move(self, delta):
        if self._structure_session is None:
            return
        sid = self._selected_toc_section_id()
        new_sid = self._structure_session.move_section(sid, delta)
        if new_sid:
            self._after_toc_mutated(select_id=new_sid)

    def _on_toc_delete(self):
        if self._structure_session is None:
            return
        sid = self._selected_toc_section_id()
        if self._structure_session.delete_section(sid, remove_orphan_binaries=True):
            self._after_toc_mutated(select_id="")

    def _on_toc_undo(self):
        if self._structure_session is None:
            return
        if self._structure_session.undo():
            self._after_toc_mutated(select_id="")

    def _on_tab_changed(self, idx):
        if idx == 3:
            self._cleaner_visited = True
            if self._cleaner_dirty_after_toc and self._structure_session is not None:
                self._rescan_cleaner_from_toc()
        elif idx == 4 and self._typo_dirty and self._base_xml_bytes:
            self._run_typography_preview()

    def _rescan_cleaner_from_toc(self):
        src_xml = (
            self._structure_session.to_xml_bytes()
            if self._structure_session is not None
            else self._base_xml_bytes
        )
        if not src_xml:
            return
        ui_lang = getattr(LOCALE, "lang_code", "ru") or "ru"
        self._spam_matches = list(scan_fb2_for_spam(src_xml, rules=self._cleaner_rules, lang=ui_lang))
        self._match_by_id = {m.match_id: m for m in self._spam_matches}
        self._checked_match_ids = {m.match_id for m in self._spam_matches if m.confidence == "high"}
        self._cleaner_dirty_after_toc = False

        has_spam = bool(self._spam_matches)
        self._cleaner_splitter.setVisible(has_spam)
        self._lbl_no_spam.setVisible(not has_spam)
        self.cleaner_filter_combo.setEnabled(has_spam)
        self.chk_remove_orphan_binaries.setEnabled(has_spam)
        self.tabs.setTabText(3, tr("inspector.tab_cleaner", count=len(self._spam_matches)))
        self._populate_cleaner_list()

    def _on_open_cleaner_rules(self):
        if not self._user_rules_path:
            return
        dlg = CleanerRulesDialog(
            self,
            bundled_rules_path=self._bundled_rules_path,
            user_rules_path=self._user_rules_path,
        )
        try:
            dlg.exec()
            changed = bool(dlg.rules_saved)
        finally:
            dlg.deleteLater()
        if changed:
            self.rules_updated = True
            self._cleaner_visited = True
            self._cleaner_rules = load_cleaner_rules(
                bundled_path=self._bundled_rules_path,
                user_rules_path=self._user_rules_path,
            )
            self._rescan_cleaner_from_toc()

    # --- Вкладка 4: Чистильщик спама ---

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
        self._cleaner_visited = True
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
        self._cleaner_visited = True
        new_state = (
            Qt.CheckState.Unchecked
            if item.checkState() == Qt.CheckState.Checked
            else Qt.CheckState.Checked
        )
        item.setCheckState(new_state)

    def _select_all_matches(self):
        self._cleaner_visited = True
        mode = self.cleaner_filter_combo.currentData() or "all"
        for m in self._spam_matches:
            if mode == "high" and m.confidence != "high":
                continue
            self._checked_match_ids.add(m.match_id)
        self._populate_cleaner_list()

    def _select_high_confidence_matches(self):
        self._cleaner_visited = True
        self._checked_match_ids = {m.match_id for m in self._spam_matches if m.confidence == "high"}
        self._populate_cleaner_list()

    def _clear_selected_matches(self):
        self._cleaner_visited = True
        self._checked_match_ids.clear()
        self._populate_cleaner_list()

    # --- Вкладка 5: Типографский корректор текста ---

    def _get_typography_options(self):
        return TypographyOptions(
            merge_ocr_paragraphs=bool(self.chk_typo_ocr.isChecked()),
            normalize_dialogues=bool(self.chk_typo_dialogues.isChecked()),
            fix_punctuation_and_spaces=bool(self.chk_typo_punct.isChecked()),
            yoficate=bool(self.chk_typo_yo.isChecked()),
        )

    def _has_typography_pending(self):
        return bool(
            self._base_xml_bytes
            and self.chk_typo_apply.isChecked()
            and self._get_typography_options().any_enabled()
        )

    def _typo_category_label(self, category):
        mapping = {
            "ocr_merge": tr("inspector.typo_cat_ocr"),
            "dialogue": tr("inspector.typo_cat_dialogue"),
            "punctuation": tr("inspector.typo_cat_punct"),
            "yoficate": tr("inspector.typo_cat_yo"),
        }
        return mapping.get(category, category)

    def _on_typo_option_toggled(self, _checked=False):
        self._typo_dirty = True
        if self.tabs.currentIndex() == 4 and self._base_xml_bytes:
            self._run_typography_preview()
        else:
            self._update_cleaner_actions_state()

    def _run_typography_preview(self):
        if not self._base_xml_bytes:
            return
        opts = self._get_typography_options()
        if not opts.any_enabled():
            self._typo_preview_result = None
            self._typo_dirty = False
            self.typo_samples_list.clear()
            self.typo_diff_preview.setPlainText("")
            self.lbl_typo_summary.setText(tr("inspector.typo_summary_none_selected"))
            self._typo_splitter.setVisible(False)
            self._lbl_typo_empty.setText(tr("inspector.typo_summary_none_selected"))
            self._lbl_typo_empty.setVisible(True)
            self._update_cleaner_actions_state()
            return

        src_xml = (
            self._structure_session.to_xml_bytes()
            if (self._structure_session is not None and self._structure_session.is_modified)
            else self._base_xml_bytes
        )
        res = preview_fb2_typography(src_xml, options=opts, max_samples=60)
        self._typo_preview_result = res
        self._typo_dirty = False

        self.typo_samples_list.clear()
        self.typo_diff_preview.setPlainText("")
        if res.total_changes > 0:
            self.lbl_typo_summary.setText(
                tr(
                    "inspector.typo_summary_found",
                    ocr=res.ocr_merged,
                    dialogues=res.dialogues_normalized,
                    punct=res.punctuation_fixed,
                    yo=res.yoficated_words,
                )
            )
            for idx, ch in enumerate(res.samples, start=1):
                cat_lbl = self._typo_category_label(ch.category)
                loc = f" • {ch.chapter_title}" if ch.chapter_title else ""
                snippet = ch.after.replace("\n", " ")[:72]
                it = QListWidgetItem(f"{idx}. [{cat_lbl}{loc}] {snippet}")
                self.typo_samples_list.addItem(it)
            self._typo_splitter.setVisible(True)
            self._lbl_typo_empty.setVisible(False)
            if self.typo_samples_list.count() > 0:
                self.typo_samples_list.setCurrentRow(0)
        else:
            self.lbl_typo_summary.setText(tr("inspector.typo_summary_clean"))
            self._typo_splitter.setVisible(False)
            self._lbl_typo_empty.setText(tr("inspector.typo_empty"))
            self._lbl_typo_empty.setVisible(True)
        self._update_cleaner_actions_state()

    def _on_typo_sample_selected(self, row):
        res = self._typo_preview_result
        if res is None or row < 0 or row >= len(res.samples):
            self.typo_diff_preview.setPlainText("")
            return
        ch = res.samples[row]
        header = f"[{self._typo_category_label(ch.category)}]"
        if ch.chapter_title:
            header = f"{header}  {ch.chapter_title}"
        parts = [
            header,
            "",
            tr("inspector.typo_preview_before"),
            ch.before,
            "",
            tr("inspector.typo_preview_after"),
            ch.after,
        ]
        self.typo_diff_preview.setPlainText("\n".join(parts))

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


def _cleaner_scope_label(scope):
    mapping = {
        "section": tr("inspector.cleaner_scope_section"),
        "chapter_tail": tr("inspector.cleaner_scope_chapter_tail"),
        "paragraph": tr("inspector.cleaner_scope_paragraph"),
        "annotation": tr("inspector.cleaner_scope_annotation"),
    }
    return mapping.get(scope, scope)


def _cleaner_position_label(pos):
    mapping = {
        "head": tr("inspector.cleaner_pos_head"),
        "tail": tr("inspector.cleaner_pos_tail"),
        "body": tr("inspector.cleaner_pos_body"),
    }
    return mapping.get(pos, pos)


def _cleaner_confidence_label(conf):
    return tr("inspector.cleaner_conf_high") if conf == "high" else tr("inspector.cleaner_conf_medium")


def _format_cleaner_match_preview(match):
    parts = [
        f"{tr('inspector.cleaner_preview_rule')} {match.rule_name}",
        tr(
            "inspector.cleaner_preview_meta",
            scope=_cleaner_scope_label(match.scope),
            pos=_cleaner_position_label(match.position),
            conf=_cleaner_confidence_label(match.confidence),
            chars=match.char_count,
            paras=match.paragraph_count,
        ),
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
    return "\n".join(parts)


class CleanerMatchesPanel(QWidget):
    """Переиспользуемая панель просмотра и выбора найденных спам-фрагментов одной книги."""

    def __init__(self, matches, *, error_text="", on_selection_changed=None, parent=None):
        super().__init__(parent)
        self._matches = list(matches or [])
        self._match_by_id = {m.match_id: m for m in self._matches}
        self._checked_ids = {m.match_id for m in self._matches if m.confidence == "high"}
        self._updating = False
        self._on_selection_changed = on_selection_changed

        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 10, 4, 4)
        layout.setSpacing(10)

        btn_min_policy = QSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)

        self.filter_combo = QComboBox()
        self.filter_combo.addItem(tr("inspector.cleaner_filter_all"), "all")
        self.filter_combo.addItem(tr("inspector.cleaner_filter_high"), "high")
        self.filter_combo.currentIndexChanged.connect(self._populate_list)

        self.btn_select_all = QPushButton(tr("inspector.cleaner_btn_select_all"))
        self.btn_select_all.setSizePolicy(btn_min_policy)
        self.btn_select_all.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_select_all.clicked.connect(self.select_all)

        self.btn_select_high = QPushButton(tr("inspector.cleaner_btn_select_high"))
        self.btn_select_high.setSizePolicy(btn_min_policy)
        self.btn_select_high.setToolTip(tr("inspector.cleaner_tip_select_high"))
        self.btn_select_high.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_select_high.clicked.connect(self.select_high_confidence)

        self.btn_unselect_all = QPushButton(tr("inspector.cleaner_btn_unselect_all"))
        self.btn_unselect_all.setSizePolicy(btn_min_policy)
        self.btn_unselect_all.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_unselect_all.clicked.connect(self.clear_selection)

        self.lbl_selected = QLabel("")
        self.lbl_selected.setObjectName("RowDesc")

        top_bar = QHBoxLayout()
        top_bar.setSpacing(8)
        top_bar.addWidget(QLabel(tr("inspector.cleaner_lbl_filter")))
        top_bar.addWidget(self.filter_combo)
        top_bar.addWidget(self.btn_select_all)
        top_bar.addWidget(self.btn_select_high)
        top_bar.addWidget(self.btn_unselect_all)
        top_bar.addStretch(1)
        top_bar.addWidget(self.lbl_selected)
        layout.addLayout(top_bar)

        self.match_list = QListWidget()
        self._list_style = ItemViewCheckboxProxyStyle("Fusion")
        self._list_style.setParent(self.match_list)
        self.match_list.setStyle(self._list_style)
        self.match_list.setSpacing(2)
        self.match_list.setAlternatingRowColors(False)
        self.match_list.itemChanged.connect(self._on_item_changed)
        self.match_list.itemDoubleClicked.connect(self._toggle_item)
        self.match_list.currentItemChanged.connect(self._on_current_changed)

        self.preview_box = QPlainTextEdit()
        self.preview_box.setReadOnly(True)

        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.addWidget(self.match_list)
        self.splitter.addWidget(self.preview_box)
        self.splitter.setStretchFactor(0, 11)
        self.splitter.setStretchFactor(1, 10)
        layout.addWidget(self.splitter, 1)

        empty_text = (
            tr("inspector.batch_clean_book_error", error=error_text)
            if error_text
            else tr("inspector.cleaner_empty")
        )
        self.lbl_empty = QLabel(empty_text)
        self.lbl_empty.setObjectName("RowDesc")
        self.lbl_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_empty.setWordWrap(True)
        layout.addWidget(self.lbl_empty, 1)

        has_matches = bool(self._matches)
        self.splitter.setVisible(has_matches)
        self.lbl_empty.setVisible(not has_matches)
        self.filter_combo.setEnabled(has_matches)
        self._populate_list(notify=False)

    def _populate_list(self, _idx=None, *, notify=True):
        self._updating = True
        try:
            self.match_list.clear()
            mode = self.filter_combo.currentData() or "all"
            for m in self._matches:
                if mode == "high" and m.confidence != "high":
                    continue
                conf_badge = "●" if m.confidence == "high" else "○"
                loc_detail = m.chapter_title if m.chapter_title else _cleaner_position_label(m.position)
                label = f"{conf_badge} [{_cleaner_scope_label(m.scope)} • {loc_detail}] {m.rule_name}"
                item = QListWidgetItem(label)
                item.setData(Qt.ItemDataRole.UserRole, m.match_id)
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                state = (
                    Qt.CheckState.Checked
                    if m.match_id in self._checked_ids
                    else Qt.CheckState.Unchecked
                )
                item.setCheckState(state)
                self.match_list.addItem(item)
            if self.match_list.count() > 0:
                self.match_list.setCurrentRow(0)
            else:
                self.preview_box.setPlainText("")
        finally:
            self._updating = False
        self._update_controls(notify=notify)

    def _on_item_changed(self, item):
        if self._updating or item is None:
            return
        mid = item.data(Qt.ItemDataRole.UserRole)
        if not mid:
            return
        if item.checkState() == Qt.CheckState.Checked:
            self._checked_ids.add(mid)
        else:
            self._checked_ids.discard(mid)
        self._update_controls(notify=True)

    def _toggle_item(self, item):
        if item is None:
            return
        new_state = (
            Qt.CheckState.Unchecked
            if item.checkState() == Qt.CheckState.Checked
            else Qt.CheckState.Checked
        )
        item.setCheckState(new_state)

    def _on_current_changed(self, current, _previous=None):
        if current is None:
            self.preview_box.setPlainText("")
            return
        mid = current.data(Qt.ItemDataRole.UserRole)
        match = self._match_by_id.get(mid)
        self.preview_box.setPlainText(_format_cleaner_match_preview(match) if match is not None else "")

    def _update_controls(self, *, notify=True):
        sel_cnt = len(self._checked_ids)
        total_cnt = len(self._matches)
        has_visible = self.match_list.count() > 0
        has_high = any(m.confidence == "high" for m in self._matches)
        if total_cnt > 0:
            self.lbl_selected.setText(tr("inspector.cleaner_selected_count", selected=sel_cnt, total=total_cnt))
        else:
            self.lbl_selected.setText("")
        self.btn_select_all.setEnabled(has_visible)
        self.btn_select_high.setEnabled(has_high)
        self.btn_unselect_all.setEnabled(sel_cnt > 0)
        if notify and callable(self._on_selection_changed):
            self._on_selection_changed()

    def select_all(self, *, respecting_filter=True, notify=True):
        mode = (self.filter_combo.currentData() or "all") if respecting_filter else "all"
        for m in self._matches:
            if mode == "high" and m.confidence != "high":
                continue
            self._checked_ids.add(m.match_id)
        self._populate_list(notify=notify)

    def select_high_confidence(self, *, notify=True):
        self._checked_ids = {m.match_id for m in self._matches if m.confidence == "high"}
        self._populate_list(notify=notify)

    def clear_selection(self, *, notify=True):
        self._checked_ids.clear()
        self._populate_list(notify=notify)

    def get_selected_match_ids(self):
        return [m.match_id for m in self._matches if m.match_id in self._checked_ids]

    def get_counts(self):
        return len(self._checked_ids), len(self._matches)


class BatchCleanerDialog(QDialog):
    """Окно просмотра и пакетного выбора удалений Чистильщика (каждая книга — отдельная вкладка)."""

    def __init__(self, parent, scan_items):
        super().__init__(parent)
        self.setWindowTitle(tr("inspector.batch_clean_title"))
        apply_themed_dialog_style(self, parent)
        self.setModal(True)
        self.setMinimumSize(900, 600)
        self.resize(1000, 660)

        self.clean_action = ""
        self.remove_orphan_binaries = True
        self._scan_items = list(scan_items or [])
        self._panels = []  # list[tuple[dict, CleanerMatchesPanel]]

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 20, 20, 18)
        root.setSpacing(14)

        card = QFrame()
        card.setObjectName("SectionCard")
        c_layout = QVBoxLayout(card)
        c_layout.setContentsMargins(18, 16, 18, 16)
        c_layout.setSpacing(12)

        hdr = QLabel(tr("inspector.batch_clean_title").upper())
        hdr.setObjectName("SectionHeader")
        c_layout.addWidget(hdr)

        btn_min_policy = QSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)

        summary_row = QHBoxLayout()
        summary_row.setSpacing(8)
        self.lbl_summary = QLabel("")
        self.lbl_summary.setObjectName("RowDesc")
        self.lbl_summary.setWordWrap(True)
        summary_row.addWidget(self.lbl_summary, 1)

        self.btn_all_books_select_all = QPushButton(tr("inspector.batch_clean_btn_all_books"))
        self.btn_all_books_select_all.setSizePolicy(btn_min_policy)
        self.btn_all_books_select_all.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_all_books_select_all.clicked.connect(self._select_all_across_books)

        self.btn_all_books_select_high = QPushButton(tr("inspector.batch_clean_btn_high_books"))
        self.btn_all_books_select_high.setSizePolicy(btn_min_policy)
        self.btn_all_books_select_high.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_all_books_select_high.clicked.connect(self._select_high_across_books)

        self.btn_all_books_clear = QPushButton(tr("inspector.batch_clean_btn_clear_books"))
        self.btn_all_books_clear.setSizePolicy(btn_min_policy)
        self.btn_all_books_clear.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_all_books_clear.clicked.connect(self._clear_all_across_books)

        if len(self._scan_items) > 1:
            summary_row.addWidget(self.btn_all_books_select_all)
            summary_row.addWidget(self.btn_all_books_select_high)
            summary_row.addWidget(self.btn_all_books_clear)
        else:
            self.btn_all_books_select_all.setVisible(False)
            self.btn_all_books_select_high.setVisible(False)
            self.btn_all_books_clear.setVisible(False)
        c_layout.addLayout(summary_row)

        self.tabs = create_segmented_tabs(self)
        self.tabs.setUsesScrollButtons(True)
        self.tabs.tabBar().setUsesScrollButtons(True)
        self.tabs.setElideMode(Qt.TextElideMode.ElideNone)

        first_with_matches = -1
        for idx, item in enumerate(self._scan_items):
            matches = list(item.get("matches") or [])
            err_txt = str(item.get("error") or "")
            panel = CleanerMatchesPanel(
                matches,
                error_text=err_txt,
                on_selection_changed=self._refresh_summary_and_tabs,
                parent=self.tabs,
            )
            self._panels.append((item, panel))
            tab_idx = self.tabs.addTab(panel, self._format_tab_label(item, panel))
            full_tip = item.get("display_name") or item.get("title") or str(item.get("item_id") or "")
            self.tabs.setTabToolTip(tab_idx, full_tip)
            if first_with_matches < 0 and matches:
                first_with_matches = idx
        if first_with_matches >= 0:
            self.tabs.setCurrentIndex(first_with_matches)
        c_layout.addWidget(self.tabs, 1)

        self.chk_remove_orphan_binaries = QCheckBox(tr("inspector.cleaner_chk_remove_orphans"))
        self.chk_remove_orphan_binaries.setChecked(True)
        c_layout.addWidget(self.chk_remove_orphan_binaries)

        root.addWidget(card, 1)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        btn_row.addStretch(1)

        self.btn_save_source = QPushButton(tr("inspector.btn_save_clean_source"))
        self.btn_save_source.setObjectName("SecondaryButton")
        self.btn_save_source.setProperty("variant", "secondary")
        self.btn_save_source.setSizePolicy(btn_min_policy)
        self.btn_save_source.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_save_source.clicked.connect(self._on_save_source_clicked)
        btn_row.addWidget(self.btn_save_source)

        self.btn_apply = QPushButton(tr("inspector.btn_apply_clean_queue"))
        self.btn_apply.setObjectName("AccentButton")
        self.btn_apply.setProperty("variant", "primary")
        self.btn_apply.setSizePolicy(btn_min_policy)
        self.btn_apply.setToolTip(tr("inspector.tip_apply_clean_queue"))
        self.btn_apply.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_apply.clicked.connect(self._on_apply_clicked)
        btn_row.addWidget(self.btn_apply)

        self.btn_close = QPushButton(tr("inspector.btn_close"))
        self.btn_close.setSizePolicy(btn_min_policy)
        self.btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_close.setDefault(True)
        self.btn_close.clicked.connect(self.reject)
        btn_row.addWidget(self.btn_close)
        root.addLayout(btn_row)

        self._refresh_summary_and_tabs()

    @staticmethod
    def _short_book_label(item, max_len=26):
        raw = str(item.get("title") or item.get("display_name") or item.get("item_id") or "").strip()
        if len(raw) <= max_len:
            return raw
        return raw[: max_len - 1].rstrip() + "…"

    def _format_tab_label(self, item, panel):
        base = self._short_book_label(item)
        if item.get("error"):
            return f"{base} (!)"
        sel, total = panel.get_counts()
        if total == 0:
            return f"{base} (0)"
        return f"{base} ({sel}/{total})"

    def _refresh_summary_and_tabs(self):
        total_books = len(self._panels)
        books_with_matches = 0
        total_matches = 0
        total_selected = 0
        has_any_high = False
        all_selected_fb2 = True
        any_selected_book = False

        for idx, (item, panel) in enumerate(self._panels):
            sel, total = panel.get_counts()
            if total > 0:
                books_with_matches += 1
                total_matches += total
                if any(m.confidence == "high" for m in (item.get("matches") or [])):
                    has_any_high = True
            if sel > 0:
                any_selected_book = True
                total_selected += sel
                fmt_upper = str(item.get("source_format") or "").strip().upper()
                if fmt_upper and not fmt_upper.startswith("FB2"):
                    all_selected_fb2 = False
            self.tabs.setTabText(idx, self._format_tab_label(item, panel))

        self.lbl_summary.setText(
            tr(
                "inspector.batch_clean_summary",
                with_matches=books_with_matches,
                total_books=total_books,
                total_matches=total_matches,
                selected=total_selected,
            )
        )
        self.btn_all_books_select_all.setEnabled(total_matches > 0)
        self.btn_all_books_select_high.setEnabled(has_any_high)
        self.btn_all_books_clear.setEnabled(total_selected > 0)
        self.chk_remove_orphan_binaries.setEnabled(total_matches > 0)
        self.btn_apply.setEnabled(total_selected > 0)
        can_save_source = any_selected_book and all_selected_fb2
        self.btn_save_source.setEnabled(can_save_source)
        self.btn_save_source.setToolTip(
            tr("inspector.batch_clean_tip_save_source")
            if (all_selected_fb2 or not any_selected_book)
            else tr("inspector.batch_clean_tip_save_source_disabled")
        )

    def _select_all_across_books(self):
        for _item, panel in self._panels:
            panel.select_all(respecting_filter=False, notify=False)
        self._refresh_summary_and_tabs()

    def _select_high_across_books(self):
        for _item, panel in self._panels:
            panel.select_high_confidence(notify=False)
        self._refresh_summary_and_tabs()

    def _clear_all_across_books(self):
        for _item, panel in self._panels:
            panel.clear_selection(notify=False)
        self._refresh_summary_and_tabs()

    def get_selected_by_item_id(self):
        out = {}
        for item, panel in self._panels:
            sel = panel.get_selected_match_ids()
            if sel:
                out[item["item_id"]] = sel
        return out

    def get_matches_by_item_id(self):
        return {item["item_id"]: list(item.get("matches") or []) for item, _panel in self._panels}

    def _on_apply_clicked(self):
        if not self.get_selected_by_item_id():
            return
        self.remove_orphan_binaries = bool(self.chk_remove_orphan_binaries.isChecked())
        self.clean_action = "apply_queue"
        self.accept()

    def _on_save_source_clicked(self):
        if not self.get_selected_by_item_id():
            return
        self.remove_orphan_binaries = bool(self.chk_remove_orphan_binaries.isChecked())
        self.clean_action = "save_source"
        self.accept()
