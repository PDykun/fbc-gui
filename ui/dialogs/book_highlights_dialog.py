"""Модальный диалог просмотра, фильтрации и копирования цитат и заметок книги."""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QApplication,
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from core.i18n import tr
from core.library_ports import UserStatePort
from ui.dialogs.common import apply_themed_dialog_style, show_themed_confirm

_ROLE_HL_ID = Qt.ItemDataRole.UserRole + 1


def format_highlights_as_markdown(highlights, *, title: str = "", author: str = "") -> str:
    """Форматирует список цитат и заметок книги в аккуратный Markdown."""
    lines: list[str] = []
    heading = f"{title} — {author}" if (title and author) else (title or tr("library.highlights_untitled"))
    lines.append(f"# {heading}")
    lines.append("")
    for hl in highlights:
        meta_parts: list[str] = []
        if hl.chapter:
            meta_parts.append(hl.chapter)
        if hl.progress_pct is not None:
            meta_parts.append(f"{hl.progress_pct}%")
        if hl.created_at:
            meta_parts.append(hl.created_at[:10])
        if meta_parts:
            lines.append(f"### {' · '.join(meta_parts)}")
        if hl.quote_text:
            for qline in hl.quote_text.splitlines():
                lines.append(f"> {qline}")
        if hl.note_text:
            if hl.quote_text:
                lines.append("")
            lines.append(hl.note_text)
        lines.append("")
    return "\n".join(lines).strip() + "\n"


class BookHighlightsDialog(QDialog):
    """Окно просмотра цитат, заметок и закладок одной книги из user_state.db."""

    def __init__(
        self,
        user_state: UserStatePort,
        book_key: str,
        *,
        title: str = "",
        author: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._store = user_state
        self._book_key = str(book_key or "").strip()
        self._title = str(title or "").strip()
        self._author = str(author or "").strip()
        self._all_highlights = []
        self._visible_highlights = []

        header_title = f"{self._title} — {self._author}" if (self._title and self._author) else (self._title or self._book_key)
        self.setWindowTitle(tr("library.dlg_highlights_title", title=header_title))
        apply_themed_dialog_style(self, parent)
        self.setModal(True)
        self.setMinimumSize(680, 460)

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(10)

        top_row = QHBoxLayout()
        top_row.setSpacing(8)
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText(tr("library.highlights_search_placeholder"))
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self._apply_filter)
        top_row.addWidget(self.search_edit, 1)

        self.lbl_count = QLabel("")
        self.lbl_count.setObjectName("RowDesc")
        top_row.addWidget(self.lbl_count)
        root.addLayout(top_row)

        self.list_widget = QListWidget()
        self.list_widget.currentRowChanged.connect(self._on_row_changed)
        root.addWidget(self.list_widget, 2)

        self.detail_view = QTextEdit()
        self.detail_view.setReadOnly(True)
        self.detail_view.setMinimumHeight(110)
        root.addWidget(self.detail_view, 1)

        self.lbl_empty = QLabel(tr("library.highlights_empty"))
        self.lbl_empty.setObjectName("RowDesc")
        self.lbl_empty.setWordWrap(True)
        root.addWidget(self.lbl_empty)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)

        self.btn_copy_md = QPushButton(tr("library.btn_highlights_copy_md"))
        self.btn_copy_md.setObjectName("SecondaryButton")
        self.btn_copy_md.setProperty("variant", "secondary")
        self.btn_copy_md.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_copy_md.clicked.connect(self._copy_markdown)
        btn_row.addWidget(self.btn_copy_md)

        self.btn_delete = QPushButton(tr("library.btn_highlights_delete"))
        self.btn_delete.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_delete.clicked.connect(self._delete_selected)
        btn_row.addWidget(self.btn_delete)

        btn_row.addStretch()

        self.btn_close = QPushButton(tr("common.ok"))
        self.btn_close.setObjectName("AccentButton")
        self.btn_close.setProperty("variant", "primary")
        self.btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_close.clicked.connect(self.accept)
        btn_row.addWidget(self.btn_close)

        root.addLayout(btn_row)
        self.reload_highlights()

    def reload_highlights(self) -> None:
        self._all_highlights = list(self._store.get_highlights(self._book_key))
        self._apply_filter()

    def _apply_filter(self) -> None:
        q = self.search_edit.text().strip().lower()
        if q:
            self._visible_highlights = [
                h
                for h in self._all_highlights
                if q in (h.quote_text or "").lower()
                or q in (h.note_text or "").lower()
                or q in (h.chapter or "").lower()
            ]
        else:
            self._visible_highlights = list(self._all_highlights)

        self.list_widget.clear()
        for hl in self._visible_highlights:
            snippet = (hl.quote_text or hl.note_text or hl.location or "").replace("\n", " ").strip()
            if len(snippet) > 110:
                snippet = snippet[:107] + "..."
            prefix_parts: list[str] = []
            if hl.progress_pct is not None:
                prefix_parts.append(f"{hl.progress_pct}%")
            if hl.note_text and hl.quote_text:
                prefix_parts.append(tr("library.highlight_kind_note"))
            prefix = f"[{' · '.join(prefix_parts)}] " if prefix_parts else ""
            it = QListWidgetItem(f"{prefix}{snippet}")
            it.setData(_ROLE_HL_ID, hl.id)
            self.list_widget.addItem(it)

        has_any = len(self._visible_highlights) > 0
        self.lbl_empty.setVisible(len(self._all_highlights) == 0)
        self.lbl_count.setText(tr("library.highlights_count", count=len(self._visible_highlights)))
        self.btn_copy_md.setEnabled(has_any)
        if has_any:
            self.list_widget.setCurrentRow(0)
        else:
            self.detail_view.clear()
            self.btn_delete.setEnabled(False)

    def _on_row_changed(self, row: int) -> None:
        if row < 0 or row >= len(self._visible_highlights):
            self.detail_view.clear()
            self.btn_delete.setEnabled(False)
            return
        hl = self._visible_highlights[row]
        parts: list[str] = []
        meta: list[str] = []
        if hl.chapter:
            meta.append(hl.chapter)
        if hl.progress_pct is not None:
            meta.append(f"{hl.progress_pct}%")
        if hl.created_at:
            meta.append(hl.created_at[:10])
        if meta:
            parts.append(" · ".join(meta))
        if hl.quote_text:
            parts.append(hl.quote_text)
        if hl.note_text:
            parts.append(f"{tr('library.highlight_note_prefix')}: {hl.note_text}")
        self.detail_view.setPlainText("\n\n".join(parts))
        self.btn_delete.setEnabled(True)

    def _copy_markdown(self) -> None:
        if not self._visible_highlights:
            return
        md = format_highlights_as_markdown(
            self._visible_highlights,
            title=self._title,
            author=self._author,
        )
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(md)
        parent = self.parent()
        if parent is not None and hasattr(parent, "show_toast"):
            parent.show_toast(tr("library.msg_highlights_copied"), kind="success")

    def _delete_selected(self) -> None:
        it = self.list_widget.currentItem()
        if it is None:
            return
        hl_id = it.data(_ROLE_HL_ID)
        if not hl_id:
            return
        if not show_themed_confirm(self, tr("common.warning"), tr("library.confirm_delete_highlight")):
            return
        self._store.delete_highlight(int(hl_id))
        self.reload_highlights()

    @classmethod
    def open_modal(
        cls,
        user_state: UserStatePort,
        book_key: str,
        *,
        title: str = "",
        author: str = "",
        parent: QWidget | None = None,
    ) -> None:
        """Открывает диалог просмотра цитат модально и гарантированно освобождает через deleteLater()."""
        dlg = cls(user_state, book_key, title=title, author=author, parent=parent)
        try:
            dlg.exec()
        finally:
            dlg.deleteLater()
