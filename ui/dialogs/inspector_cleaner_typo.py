"""Вкладки «Чистильщик» и «Типографика» для BookInspectorDialog."""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from core.fb2.cleaner import scan_fb2_for_spam
from core.fb2.cleaner_rules import load_cleaner_rules
from core.fb2.typography import TypographyOptions, preview_fb2_typography
from core.i18n import LOCALE, tr
from ui.dialogs.batch_cleaner import (
    _cleaner_confidence_label,
    _cleaner_position_label,
    _cleaner_scope_label,
    _format_cleaner_match_preview,
)
from ui.dialogs.cleaner_rules import CleanerRulesDialog
from ui.dialogs.common import ItemViewCheckboxProxyStyle


class InspectorCleanerTypoMixin:
    """Миксин вкладок «Чистильщик спама» и «Типографский корректор» инспектора книги."""

    def _build_cleaner_tab(self, btn_min_policy):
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

        return tab_cleaner

    def _build_typography_tab(self, btn_min_policy):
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

        return tab_typo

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
        return _cleaner_scope_label(scope)

    def _position_label(self, pos):
        return _cleaner_position_label(pos)

    def _confidence_label(self, conf):
        return _cleaner_confidence_label(conf)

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
        self.cleaner_preview.setPlainText(_format_cleaner_match_preview(match) if match is not None else "")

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
