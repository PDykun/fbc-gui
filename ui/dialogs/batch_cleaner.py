"""Пакетный чистильщик книг и переиспользуемая панель просмотра найденных спам-фрагментов."""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from core.i18n import tr
from ui.dialogs.common import (
    ItemViewCheckboxProxyStyle,
    apply_themed_dialog_style,
    create_segmented_tabs,
)


def _cleaner_scope_label(scope: str) -> str:
    mapping = {
        "section": tr("inspector.cleaner_scope_section"),
        "chapter_tail": tr("inspector.cleaner_scope_chapter_tail"),
        "paragraph": tr("inspector.cleaner_scope_paragraph"),
        "annotation": tr("inspector.cleaner_scope_annotation"),
    }
    return mapping.get(scope, scope)


def _cleaner_position_label(pos: str) -> str:
    mapping = {
        "head": tr("inspector.cleaner_pos_head"),
        "tail": tr("inspector.cleaner_pos_tail"),
        "body": tr("inspector.cleaner_pos_body"),
    }
    return mapping.get(pos, pos)


def _cleaner_confidence_label(conf: str) -> str:
    return tr("inspector.cleaner_conf_high") if conf == "high" else tr("inspector.cleaner_conf_medium")


def _format_cleaner_match_preview(match) -> str:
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
