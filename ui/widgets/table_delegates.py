"""Таблица очереди: векторные чекбоксы, CheckableHeaderView и делегат скруглённых строк RoundedRowDelegate."""

from __future__ import annotations

from PyQt6.QtCore import QEvent, QPointF, QRect, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QGuiApplication,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPalette,
    QPen,
)
from PyQt6.QtWidgets import QHeaderView, QLineEdit, QStyle, QStyledItemDelegate, QToolTip

from ui.theme import DEFAULT_THEME_TOKENS, parse_qcolor

BOOK_FORMAT_BADGE_ROLE = Qt.ItemDataRole.UserRole + 21

# Цвета мини-бейджей формата в правом верхнем углу столбца «Исходный файл»: (bg_hex, fg_hex)
FORMAT_BADGE_STYLES = {
    "EPUB": ("#86B918", "#0F172A"),
    "EPUB3": ("#65A30D", "#FFFFFF"),
    "FB2": ("#2196F3", "#FFFFFF"),
    "FB2.ZIP": ("#1D6FD1", "#FFFFFF"),
    "FB3": ("#0284C7", "#FFFFFF"),
    "DOCX": ("#2B579A", "#FFFFFF"),
    "PDF": ("#DC2626", "#FFFFFF"),
    "AZW3": ("#D97706", "#FFFFFF"),
    "KFX": ("#D97706", "#FFFFFF"),
    "MOBI": ("#D97706", "#FFFFFF"),
    "TXT": ("#64748B", "#FFFFFF"),
    "MD": ("#64748B", "#FFFFFF"),
}


def draw_vector_checkbox(
    painter: QPainter,
    rect: QRectF,
    check_state: Qt.CheckState,
    *,
    palette: QPalette | None = None,
    hovered: bool = False,
) -> None:
    """Отрисовывает контрастный векторный чекбокс (Checked / PartiallyChecked / Unchecked) в стиле темы."""
    side = min(rect.width(), rect.height(), 16.0)
    box = QRectF(
        rect.center().x() - side / 2.0,
        rect.center().y() - side / 2.0,
        side,
        side,
    ).adjusted(0.75, 0.75, -0.75, -0.75)

    app_pal = QGuiApplication.palette()
    base_col = app_pal.base().color()
    accent = app_pal.highlight().color()
    mark_col = app_pal.highlightedText().color()
    is_checked = check_state == Qt.CheckState.Checked
    is_partial = check_state == Qt.CheckState.PartiallyChecked

    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    if is_checked or is_partial:
        painter.setPen(QPen(accent, 1.5))
        painter.setBrush(accent)
        painter.drawRoundedRect(box, 3.5, 3.5)
        pen_mark = QPen(
            mark_col,
            2.0,
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
            Qt.PenJoinStyle.RoundJoin,
        )
        painter.setPen(pen_mark)
        if is_checked:
            p1 = QPointF(box.left() + box.width() * 0.22, box.top() + box.height() * 0.52)
            p2 = QPointF(box.left() + box.width() * 0.43, box.top() + box.height() * 0.73)
            p3 = QPointF(box.left() + box.width() * 0.78, box.top() + box.height() * 0.29)
            painter.drawLine(p1, p2)
            painter.drawLine(p2, p3)
        else:
            y = box.center().y()
            painter.drawLine(
                QPointF(box.left() + box.width() * 0.24, y),
                QPointF(box.right() - box.width() * 0.24, y),
            )
    else:
        src_pal = palette if palette is not None else app_pal
        border_col = QColor(src_pal.windowText().color())
        border_col.setAlpha(120)
        border = accent if hovered else border_col
        painter.setPen(QPen(border, 1.5))
        painter.setBrush(base_col)
        painter.drawRoundedRect(box, 3.5, 3.5)

    painter.restore()


class CheckableHeaderView(QHeaderView):
    """Горизонтальный заголовок таблицы с трёхсостоянийным чекбоксом «Выбрать все» в первой колонке."""

    check_all_toggled = pyqtSignal(bool)

    def __init__(self, parent=None, *, section: int = 0):
        super().__init__(Qt.Orientation.Horizontal, parent)
        self._checkbox_section = int(section)
        self._check_state = Qt.CheckState.Unchecked
        self._checkbox_hovered = False
        self._checkbox_tooltip = ""
        self.setMouseTracking(True)
        if self.viewport() is not None:
            self.viewport().setMouseTracking(True)

    def check_state(self) -> Qt.CheckState:
        return self._check_state

    def set_check_state(self, state: Qt.CheckState) -> None:
        if state != self._check_state:
            self._check_state = state
            if self.viewport() is not None:
                self.viewport().update()

    def set_checkbox_tooltip(self, tip: str) -> None:
        self._checkbox_tooltip = str(tip or "")

    @staticmethod
    def _checkbox_rect_for_section(rect: QRect) -> QRect:
        side = 16
        return QRect(rect.left() + 10, rect.top() + (rect.height() - side) // 2, side, side)

    def _section_checkbox_rect(self) -> QRect:
        sec = self._checkbox_section
        if sec < 0 or sec >= self.count() or self.isSectionHidden(sec):
            return QRect()
        sec_w = self.sectionSize(sec)
        if sec_w < 28:
            return QRect()
        sec_x = self.sectionViewportPosition(sec)
        return self._checkbox_rect_for_section(QRect(sec_x, 0, sec_w, self.height()))

    def paintSection(self, painter: QPainter, rect: QRect, logicalIndex: int) -> None:
        super().paintSection(painter, rect, logicalIndex)
        if logicalIndex == self._checkbox_section and not self.isSectionHidden(logicalIndex) and rect.width() >= 28:
            cb_rect = self._checkbox_rect_for_section(rect)
            draw_vector_checkbox(
                painter,
                QRectF(cb_rect),
                self._check_state,
                palette=self.palette(),
                hovered=self._checkbox_hovered,
            )

    def mousePressEvent(self, event) -> None:
        if event is not None and event.button() == Qt.MouseButton.LeftButton:
            pos = event.position().toPoint() if hasattr(event, "position") else event.pos()
            cb_rect = self._section_checkbox_rect()
            if not cb_rect.isNull() and cb_rect.adjusted(-4, -4, 4, 4).contains(pos):
                new_checked = self._check_state != Qt.CheckState.Checked
                self.set_check_state(Qt.CheckState.Checked if new_checked else Qt.CheckState.Unchecked)
                self.check_all_toggled.emit(new_checked)
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if event is not None:
            pos = event.position().toPoint() if hasattr(event, "position") else event.pos()
            cb_rect = self._section_checkbox_rect()
            hovered = not cb_rect.isNull() and cb_rect.adjusted(-4, -4, 4, 4).contains(pos)
            if hovered != self._checkbox_hovered:
                self._checkbox_hovered = hovered
                if self.viewport() is not None:
                    self.viewport().update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:
        if self._checkbox_hovered:
            self._checkbox_hovered = False
            if self.viewport() is not None:
                self.viewport().update()
        super().leaveEvent(event)

    def event(self, ev) -> bool:
        if ev is not None and ev.type() == QEvent.Type.ToolTip and self._checkbox_tooltip:
            cb_rect = self._section_checkbox_rect()
            if not cb_rect.isNull() and cb_rect.adjusted(-4, -4, 4, 4).contains(ev.pos()):
                QToolTip.showText(ev.globalPos(), self._checkbox_tooltip, self)
                return True
        return super().event(ev)


class RoundedRowDelegate(QStyledItemDelegate):
    """Отрисовывает строки таблицы книг в виде единой скруглённой капсулы с градиентом и мягким гало."""

    _CHECKBOX_LEFT = 10
    _CHECKBOX_SIZE = 16
    _CHECKBOX_TEXT_LEFT_PAD = 34

    def __init__(self, table, parent=None):
        super().__init__(parent or table)
        self.table = table
        self.tokens = dict(DEFAULT_THEME_TOKENS["dark"])

    def set_tokens(self, tokens):
        if isinstance(tokens, dict):
            self.tokens.update(tokens)

    @classmethod
    def _checkbox_rect(cls, cell_rect: QRect) -> QRect:
        side = cls._CHECKBOX_SIZE
        return QRect(
            cell_rect.left() + cls._CHECKBOX_LEFT,
            cell_rect.top() + (cell_rect.height() - side) // 2,
            side,
            side,
        )

    @staticmethod
    def _is_checkable_index(index) -> bool:
        return (
            index.isValid()
            and index.column() == 0
            and bool(index.flags() & Qt.ItemFlag.ItemIsUserCheckable)
            and index.data(Qt.ItemDataRole.CheckStateRole) is not None
        )

    def createEditor(self, parent, option, index):
        if not index.isValid() or index.column() in (0, 7, 8):
            return None
        editor = QLineEdit(parent)
        bg = self.tokens.get("row_sel_mid", "#4D4334")
        fg = self.tokens.get("row_sel_text", "#F8FAFC")
        brd = self.tokens.get("row_sel_border", "#9E8456")
        editor.setStyleSheet(
            f"QLineEdit {{ background-color: {bg}; color: {fg}; "
            f"border: 1px solid {brd}; border-radius: 6px; padding: 0px 8px; margin: 0px; }}"
        )
        return editor

    def updateEditorGeometry(self, editor, option, index):
        if editor is not None:
            editor.setGeometry(option.rect.adjusted(3, 5, -3, -5))

    def editorEvent(self, event, model, option, index):
        if event is not None and self._is_checkable_index(index):
            etype = event.type()
            if (
                etype
                in (
                    QEvent.Type.MouseButtonPress,
                    QEvent.Type.MouseButtonRelease,
                    QEvent.Type.MouseButtonDblClick,
                )
                and event.button() == Qt.MouseButton.LeftButton
            ):
                pos = event.position().toPoint() if hasattr(event, "position") else event.pos()
                hit_rect = self._checkbox_rect(option.rect).adjusted(-4, -4, 4, 4)
                if hit_rect.contains(pos):
                    if etype in (QEvent.Type.MouseButtonRelease, QEvent.Type.MouseButtonDblClick):
                        raw_state = index.data(Qt.ItemDataRole.CheckStateRole)
                        cur_state = Qt.CheckState(raw_state) if raw_state is not None else Qt.CheckState.Unchecked
                        new_state = (
                            Qt.CheckState.Unchecked
                            if cur_state == Qt.CheckState.Checked
                            else Qt.CheckState.Checked
                        )
                        model.setData(index, new_state, Qt.ItemDataRole.CheckStateRole)
                    return True
        return super().editorEvent(event, model, option, index)

    def helpEvent(self, event, view, option, index):
        if event is not None and event.type() == QEvent.Type.ToolTip and index.isValid():
            explicit_tip = index.data(Qt.ItemDataRole.ToolTipRole)
            if explicit_tip:
                QToolTip.showText(event.globalPos(), str(explicit_tip), view)
                return True
            text = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
            if text and self.table is not None:
                col = index.column()
                col_count = self.table.columnCount()
                first_vis = next((c for c in range(col_count) if not self.table.isColumnHidden(c)), 0)
                last_vis = next(
                    (c for c in range(col_count - 1, -1, -1) if not self.table.isColumnHidden(c)),
                    col_count - 1,
                )
                has_cb = self._is_checkable_index(index)
                left_pad = self._CHECKBOX_TEXT_LEFT_PAD if has_cb else (14 if col == first_vis else 10)
                right_pad = 14 if col == last_vis else 10
                avail_w = max(10, option.rect.width() - left_pad - right_pad)
                if QFontMetrics(option.font).horizontalAdvance(text) > avail_w:
                    QToolTip.showText(event.globalPos(), text, view)
                    return True
            QToolTip.hideText()
            return True
        return super().helpEvent(event, view, option, index)

    def paint(self, painter: QPainter, option, index):
        if not index.isValid() or self.table is None:
            super().paint(painter, option, index)
            return

        row = index.row()
        col = index.column()
        col_count = self.table.columnCount()
        model = self.table.model()

        first_vis = next((c for c in range(col_count) if not self.table.isColumnHidden(c)), 0)
        last_vis = next(
            (c for c in range(col_count - 1, -1, -1) if not self.table.isColumnHidden(c)),
            col_count - 1,
        )
        first_rect = self.table.visualRect(model.index(row, first_vis))
        last_rect = self.table.visualRect(model.index(row, last_vis))
        cell_rect = option.rect

        row_left = first_rect.left() + 3
        row_right = last_rect.right() - 3
        row_top = cell_rect.top() + 1
        row_bottom = cell_rect.bottom() - 1
        row_rect = QRectF(row_left, row_top, max(10, row_right - row_left), max(10, row_bottom - row_top))

        is_selected = bool(option.state & QStyle.StateFlag.State_Selected) or (
            self.table.selectionModel() and self.table.selectionModel().isRowSelected(row, index.parent())
        )

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setClipRect(cell_rect)

        radius = 6.0

        if is_selected:
            grad = QLinearGradient(row_rect.topLeft(), row_rect.topRight())
            grad.setColorAt(0.0, parse_qcolor(self.tokens.get("row_sel_start", "#233047")))
            grad.setColorAt(0.5, parse_qcolor(self.tokens.get("row_sel_mid", "#25344E")))
            grad.setColorAt(1.0, parse_qcolor(self.tokens.get("row_sel_end", "#212E44")))
            border_col = parse_qcolor(self.tokens.get("row_sel_border", "#5E9BFF"))
            text_col = parse_qcolor(self.tokens.get("row_sel_text", "#F2F5FA"))

            capsule_path = QPainterPath()
            capsule_path.addRoundedRect(row_rect, radius, radius)
            painter.fillPath(capsule_path, grad)
            painter.setPen(QPen(border_col, 1.0))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(capsule_path)
        else:
            grad = QLinearGradient(row_rect.topLeft(), row_rect.topRight())
            grad.setColorAt(0.0, parse_qcolor(self.tokens.get("row_bg_start", "#1E222A")))
            grad.setColorAt(1.0, parse_qcolor(self.tokens.get("row_bg_end", "#20242C")))
            text_col = parse_qcolor(self.tokens.get("row_text", "#E6E8EE"))

            capsule_path = QPainterPath()
            capsule_path.addRoundedRect(row_rect, radius, radius)
            painter.fillPath(capsule_path, grad)

            # Тонкий нижний разделитель строки без тяжёлой рамки вокруг всей строки
            sep_col = parse_qcolor(self.tokens.get("row_sep", "rgba(255, 255, 255, 22)"))
            painter.setPen(QPen(sep_col, 1.0))
            painter.drawLine(int(cell_rect.left()), int(row_bottom), int(cell_rect.right()), int(row_bottom))

        # Деликатный вертикальный разделитель ячеек
        if col < last_vis and is_selected:
            sep_col = parse_qcolor(self.tokens.get("row_sep", "rgba(255, 255, 255, 22)"))
            painter.setPen(QPen(sep_col, 1.0))
            x_sep = cell_rect.right()
            painter.drawLine(int(x_sep), int(row_top + 4), int(x_sep), int(row_bottom - 4))

        has_checkbox = self._is_checkable_index(index)
        if has_checkbox:
            raw_state = index.data(Qt.ItemDataRole.CheckStateRole)
            chk_state = Qt.CheckState(raw_state) if raw_state is not None else Qt.CheckState.Unchecked
            cb_rect = self._checkbox_rect(cell_rect)
            draw_vector_checkbox(painter, QRectF(cb_rect), chk_state, palette=option.palette)

        badge_txt = str(index.data(BOOK_FORMAT_BADGE_ROLE) or "").strip().upper() if col == 0 else ""

        badge_w = 0.0
        badge_h = 0.0
        if badge_txt:
            badge_font = QFont(option.font)
            pt = badge_font.pointSizeF()
            badge_font.setPointSizeF(max(6.5, min(8.0, pt * 0.65 if pt > 0 else 7.5)))
            badge_font.setBold(True)
            bfm = QFontMetrics(badge_font)
            badge_w = float(bfm.horizontalAdvance(badge_txt) + 10)
            badge_h = float(max(15, bfm.height() + 3))

        # Отрисовка текста ячейки
        text = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
        if text:
            painter.setPen(text_col)
            font = option.font
            painter.setFont(font)
            left_pad = self._CHECKBOX_TEXT_LEFT_PAD if has_checkbox else (12 if col == first_vis else 10)
            right_pad = int(badge_w + 14) if (badge_txt and badge_w > 0) else (12 if col == last_vis else 10)
            text_rect = cell_rect.adjusted(left_pad, 0, -right_pad, 0)
            fm = QFontMetrics(font)
            elided = fm.elidedText(text, Qt.TextElideMode.ElideRight, max(10, text_rect.width()))
            painter.drawText(text_rect, int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), elided)

        # Мини-бейдж формата файла справа по вертикальному центру ячейки «Исходный файл»
        if badge_txt and badge_w > 0:
            bg_hex, fg_hex = FORMAT_BADGE_STYLES.get(badge_txt, ("#64748B", "#FFFFFF"))
            bx = float(cell_rect.right() - badge_w - 6)
            by = float(row_top + (row_rect.height() - badge_h) / 2.0)
            min_bx = cell_rect.left() + (self._CHECKBOX_TEXT_LEFT_PAD + 2 if has_checkbox else 8)
            if bx >= min_bx:
                badge_rect = QRectF(bx, by, badge_w, badge_h)
                badge_path = QPainterPath()
                badge_path.addRoundedRect(badge_rect, 4.0, 4.0)
                painter.fillPath(badge_path, QColor(bg_hex))
                painter.setFont(badge_font)
                painter.setPen(QColor(fg_hex))
                painter.drawText(badge_rect, int(Qt.AlignmentFlag.AlignCenter), badge_txt)

        painter.restore()
