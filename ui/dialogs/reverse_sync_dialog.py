"""Модальный диалог предпросмотра и подтверждения обратной синхронизации с ридера."""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.i18n import tr
from core.reader_sync.models import PlannedBookUpdate, ReverseSyncPlan
from ui.dialogs.common import apply_themed_dialog_style

_ROLE_EXT_ID = Qt.ItemDataRole.UserRole + 1


def _format_status_progress(status: str | None, progress_pct: int) -> str:
    if not status:
        return "—"
    lbl_key = f"library.status_{status}"
    label = tr(lbl_key)
    if label == lbl_key:
        label = status
    if status == "reading" and progress_pct > 0:
        return f"{label} ({progress_pct}%)"
    return label


def _format_match_tier(upd: PlannedBookUpdate) -> str:
    key_map = {
        "exact": "reader.sync_match_exact",
        "metadata": "reader.sync_match_metadata",
        "filename": "reader.sync_match_filename",
        "unlinked": "reader.sync_match_unlinked",
    }
    key = key_map.get(upd.match_tier, "reader.sync_match_unlinked")
    return tr(key)


class ReverseSyncDialog(QDialog):
    """Окно предпросмотра изменений прогресса чтения и новых цитат перед записью в трекер."""

    def __init__(self, plan: ReverseSyncPlan, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._plan = plan
        self.setWindowTitle(tr("reader.dlg_reverse_sync_title", device=plan.device_name))
        apply_themed_dialog_style(self, parent)
        self.setModal(True)
        self.setMinimumSize(760, 440)

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(12)

        total_new_hl = sum(u.new_highlights_count for u in plan.updates)
        summary_card = QFrame()
        summary_card.setObjectName("SectionCard")
        s_lay = QVBoxLayout(summary_card)
        s_lay.setContentsMargins(14, 10, 14, 10)
        s_lay.setSpacing(4)

        self.lbl_summary = QLabel(
            tr(
                "reader.dlg_reverse_sync_summary",
                device=plan.device_name,
                books=len(plan.updates),
                highlights=total_new_hl,
            )
        )
        self.lbl_summary.setObjectName("RowTitle")
        self.lbl_summary.setWordWrap(True)
        s_lay.addWidget(self.lbl_summary)

        unlinked_cnt = sum(1 for u in plan.updates if u.is_unlinked)
        if unlinked_cnt > 0:
            lbl_unlinked = QLabel(tr("reader.dlg_reverse_sync_unlinked_hint", count=unlinked_cnt))
            lbl_unlinked.setObjectName("RowDesc")
            lbl_unlinked.setWordWrap(True)
            s_lay.addWidget(lbl_unlinked)

        root.addWidget(summary_card)

        self.table = QTableWidget(len(plan.updates), 4)
        self.table.setAlternatingRowColors(False)
        self.table.setShowGrid(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(30)

        cols = tr("reader.reverse_sync_columns")
        if isinstance(cols, list) and len(cols) == 4:
            self.table.setHorizontalHeaderLabels(cols)
        else:
            self.table.setHorizontalHeaderLabels(["Book", "Match", "Progress", "Quotes"])

        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)

        for row, upd in enumerate(plan.updates):
            title_txt = f"{upd.title} — {upd.author}" if upd.author else upd.title
            it_book = QTableWidgetItem(title_txt)
            it_book.setFlags(it_book.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it_book.setCheckState(
                Qt.CheckState.Checked if upd.selected_by_default else Qt.CheckState.Unchecked
            )
            it_book.setData(_ROLE_EXT_ID, upd.external_id)
            self.table.setItem(row, 0, it_book)

            it_match = QTableWidgetItem(_format_match_tier(upd))
            self.table.setItem(row, 1, it_match)

            if upd.status_changed or upd.progress_changed:
                cur_str = _format_status_progress(upd.current_status, upd.current_progress)
                tgt_str = _format_status_progress(upd.target_status, upd.target_progress)
                prog_str = f"{cur_str} → {tgt_str}"
            else:
                prog_str = tr("reader.sync_no_progress_change")
            self.table.setItem(row, 2, QTableWidgetItem(prog_str))

            hl_str = f"+{upd.new_highlights_count}" if upd.new_highlights_count > 0 else "—"
            self.table.setItem(row, 3, QTableWidgetItem(hl_str))

        self.table.itemChanged.connect(lambda _it: self._update_apply_button())
        root.addWidget(self.table, 1)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)

        self.btn_select_all = QPushButton(tr("reader.btn_select_all"))
        self.btn_select_all.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_select_all.clicked.connect(lambda: self._set_all_checked(True))
        btn_row.addWidget(self.btn_select_all)

        self.btn_select_none = QPushButton(tr("reader.btn_select_none"))
        self.btn_select_none.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_select_none.clicked.connect(lambda: self._set_all_checked(False))
        btn_row.addWidget(self.btn_select_none)

        btn_row.addStretch()

        self.btn_cancel = QPushButton(tr("common.cancel"))
        self.btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_cancel.clicked.connect(self.reject)
        btn_row.addWidget(self.btn_cancel)

        self.btn_apply = QPushButton(tr("reader.btn_apply_reverse_sync"))
        self.btn_apply.setObjectName("AccentButton")
        self.btn_apply.setProperty("variant", "primary")
        self.btn_apply.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_apply.setDefault(True)
        self.btn_apply.clicked.connect(self.accept)
        btn_row.addWidget(self.btn_apply)

        root.addLayout(btn_row)
        self._update_apply_button()

    def _set_all_checked(self, checked: bool) -> None:
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        self.table.blockSignals(True)
        try:
            for row in range(self.table.rowCount()):
                it = self.table.item(row, 0)
                if it is not None:
                    it.setCheckState(state)
        finally:
            self.table.blockSignals(False)
        self._update_apply_button()

    def selected_external_ids(self) -> set[str]:
        out: set[str] = set()
        for row in range(self.table.rowCount()):
            it = self.table.item(row, 0)
            if it is not None and it.checkState() == Qt.CheckState.Checked:
                ext_id = str(it.data(_ROLE_EXT_ID) or "")
                if ext_id:
                    out.add(ext_id)
        return out

    def _update_apply_button(self) -> None:
        self.btn_apply.setEnabled(len(self.selected_external_ids()) > 0)

    @classmethod
    def open_modal(cls, plan: ReverseSyncPlan, parent: QWidget | None = None) -> set[str] | None:
        """Открывает диалог предпросмотра модально и возвращает выбранные external_id или None."""
        dlg = cls(plan, parent)
        try:
            if dlg.exec() == QDialog.DialogCode.Accepted:
                return dlg.selected_external_ids()
            return None
        finally:
            dlg.deleteLater()
