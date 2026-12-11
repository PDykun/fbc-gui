"""Модальные диалоги локальной библиотеки (режим импорта бэкапа и управление полками)."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from typing import Any

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QIcon, QPainter, QPixmap
from PyQt6.QtWidgets import (
    QColorDialog,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from core.i18n import tr
from core.library_ports import UserStatePort
from core.user_state import DEFAULT_SHELF_COLOR
from ui.dialogs.common import (
    apply_themed_dialog_style,
    ask_themed_text,
    show_themed_confirm,
    show_themed_message,
)


def make_color_dot_icon(color_hex: str, size: int = 12) -> QIcon:
    """Создаёт круглую цветную иконку-метку полки заданного размера."""
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(color_hex or DEFAULT_SHELF_COLOR))
    painter.drawEllipse(1, 1, size - 2, size - 2)
    painter.end()
    return QIcon(pm)


class BackupImportModeDialog(QDialog):
    """Тематический модальный диалог выбора режима импорта JSON-бэкапа (merge / overwrite)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.selected_mode: str | None = None
        self.setWindowTitle(tr("library.dlg_import_mode_title"))
        apply_themed_dialog_style(self, parent)
        self.setModal(True)
        self.setMinimumWidth(440)

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 20, 20, 18)
        root.setSpacing(14)

        card = QFrame()
        card.setObjectName("SectionCard")
        c_lay = QVBoxLayout(card)
        c_lay.setContentsMargins(16, 14, 16, 14)
        lbl = QLabel(tr("library.dlg_import_mode_text"))
        lbl.setObjectName("RowDesc")
        lbl.setWordWrap(True)
        c_lay.addWidget(lbl)
        root.addWidget(card)

        btn_row = QHBoxLayout()
        btn_row.addStretch()

        self.btn_cancel = QPushButton(tr("common.cancel"))
        self.btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_cancel.clicked.connect(self.reject)
        btn_row.addWidget(self.btn_cancel)

        self.btn_overwrite = QPushButton(tr("library.btn_import_overwrite"))
        self.btn_overwrite.setObjectName("SecondaryButton")
        self.btn_overwrite.setProperty("variant", "secondary")
        self.btn_overwrite.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_overwrite.clicked.connect(self._pick_overwrite)
        btn_row.addWidget(self.btn_overwrite)

        self.btn_merge = QPushButton(tr("library.btn_import_merge"))
        self.btn_merge.setObjectName("AccentButton")
        self.btn_merge.setProperty("variant", "primary")
        self.btn_merge.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_merge.setDefault(True)
        self.btn_merge.clicked.connect(self._pick_merge)
        btn_row.addWidget(self.btn_merge)

        root.addLayout(btn_row)

    def _pick_overwrite(self) -> None:
        self.selected_mode = "overwrite"
        self.accept()

    def _pick_merge(self) -> None:
        self.selected_mode = "merge"
        self.accept()

    @classmethod
    def ask(cls, parent: QWidget | None = None) -> str | None:
        """Открывает диалог модально, освобождает его через deleteLater() и возвращает выбранный режим."""
        dlg = cls(parent)
        try:
            dlg.exec()
            return dlg.selected_mode
        finally:
            dlg.deleteLater()


class ManageShelvesDialog(QDialog):
    """Модальный диалог CRUD-управления полками библиотеки через DI-порт UserStatePort."""

    def __init__(
        self,
        user_state: UserStatePort,
        parent: QWidget | None = None,
        *,
        on_shelves_changed: Callable[[], None] | None = None,
        on_state_mutated: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self._store = user_state
        self._on_shelves_changed = on_shelves_changed
        self._on_state_mutated = on_state_mutated

        self.setWindowTitle(tr("library.dlg_shelves_title"))
        apply_themed_dialog_style(self, parent)
        self.setModal(True)
        self.setMinimumSize(460, 340)

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(12)

        self.shelves_list = QListWidget()
        root.addWidget(self.shelves_list, 1)

        self.lbl_empty = QLabel(tr("library.shelves_empty"))
        self.lbl_empty.setObjectName("RowDesc")
        self.lbl_empty.setWordWrap(True)
        root.addWidget(self.lbl_empty)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)

        self.btn_add = QPushButton(tr("library.btn_shelf_add"))
        self.btn_add.setObjectName("AccentButton")
        self.btn_add.setProperty("variant", "primary")
        self.btn_add.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_row.addWidget(self.btn_add)

        self.btn_rename = QPushButton(tr("library.btn_shelf_rename"))
        self.btn_rename.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_row.addWidget(self.btn_rename)

        self.btn_color = QPushButton(tr("library.btn_shelf_color"))
        self.btn_color.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_row.addWidget(self.btn_color)

        self.btn_delete = QPushButton(tr("library.btn_shelf_delete"))
        self.btn_delete.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_row.addWidget(self.btn_delete)

        btn_row.addStretch()

        self.btn_close = QPushButton(tr("common.ok"))
        self.btn_close.setObjectName("SecondaryButton")
        self.btn_close.setProperty("variant", "secondary")
        self.btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_close.clicked.connect(self.accept)
        btn_row.addWidget(self.btn_close)
        root.addLayout(btn_row)

        self.shelves_list.currentItemChanged.connect(lambda _c, _p: self._update_buttons())
        self.btn_add.clicked.connect(self._on_add)
        self.btn_rename.clicked.connect(self._on_rename)
        self.btn_color.clicked.connect(self._on_color)
        self.btn_delete.clicked.connect(self._on_delete)
        self.reload_list()

    def reload_list(self, select_id: int | None = None) -> None:
        self.shelves_list.clear()
        shelves = self._store.list_shelves()
        self.lbl_empty.setVisible(len(shelves) == 0)
        sel_row = 0 if shelves else -1
        for idx, sh in enumerate(shelves):
            it = QListWidgetItem(make_color_dot_icon(sh.color_hex), sh.name)
            it.setData(Qt.ItemDataRole.UserRole, sh.id)
            self.shelves_list.addItem(it)
            if select_id is not None and sh.id == select_id:
                sel_row = idx
        if sel_row >= 0:
            self.shelves_list.setCurrentRow(sel_row)
        self._update_buttons()

    def _current_shelf(self) -> Any | None:
        it = self.shelves_list.currentItem()
        if it is None:
            return None
        return self._store.get_shelf(it.data(Qt.ItemDataRole.UserRole))

    def _update_buttons(self) -> None:
        has_sel = self._current_shelf() is not None
        self.btn_rename.setEnabled(has_sel)
        self.btn_color.setEnabled(has_sel)
        self.btn_delete.setEnabled(has_sel)

    def _notify_shelves_changed(self) -> None:
        if self._on_shelves_changed is not None:
            self._on_shelves_changed()

    def _notify_state_mutated(self) -> None:
        if self._on_state_mutated is not None:
            self._on_state_mutated()

    def _on_add(self) -> None:
        name, ok = ask_themed_text(
            self,
            tr("library.dlg_new_shelf_title"),
            tr("library.dlg_new_shelf_prompt"),
            "",
        )
        if not ok:
            return
        clean = (name or "").strip()
        if not clean:
            return
        try:
            shelf = self._store.create_shelf(clean)
        except sqlite3.IntegrityError:
            show_themed_message(self, tr("common.warning"), tr("library.err_shelf_exists", name=clean), "warning")
            return
        self._notify_shelves_changed()
        self.reload_list(select_id=shelf.id)

    def _on_rename(self) -> None:
        sh = self._current_shelf()
        if sh is None:
            return
        new_name, ok = ask_themed_text(
            self,
            tr("library.dlg_rename_shelf_title"),
            tr("library.dlg_rename_shelf_prompt"),
            sh.name,
        )
        if not ok:
            return
        clean = (new_name or "").strip()
        if not clean or clean == sh.name:
            return
        try:
            self._store.rename_shelf(sh.id, clean)
        except sqlite3.IntegrityError:
            show_themed_message(self, tr("common.warning"), tr("library.err_shelf_exists", name=clean), "warning")
            return
        self._notify_shelves_changed()
        self.reload_list(select_id=sh.id)

    def _on_color(self) -> None:
        sh = self._current_shelf()
        if sh is None:
            return
        col = QColorDialog.getColor(QColor(sh.color_hex), self, tr("common.choose_color"))
        if not col.isValid():
            return
        self._store.update_shelf_color(sh.id, col.name())
        self._notify_shelves_changed()
        self.reload_list(select_id=sh.id)

    def _on_delete(self) -> None:
        sh = self._current_shelf()
        if sh is None:
            return
        if not show_themed_confirm(self, tr("common.warning"), tr("library.confirm_delete_shelf", name=sh.name)):
            return
        self._store.delete_shelf(sh.id)
        self._notify_shelves_changed()
        self._notify_state_mutated()
        self.reload_list()

    @classmethod
    def open_modal(
        cls,
        user_state: UserStatePort,
        parent: QWidget | None = None,
        *,
        on_shelves_changed: Callable[[], None] | None = None,
        on_state_mutated: Callable[[], None] | None = None,
    ) -> None:
        """Открывает диалог управления полками модально и гарантированно освобождает через deleteLater()."""
        dlg = cls(
            user_state,
            parent,
            on_shelves_changed=on_shelves_changed,
            on_state_mutated=on_state_mutated,
        )
        try:
            dlg.exec()
        finally:
            dlg.deleteLater()
