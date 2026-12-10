"""Переиспользуемые кастомные виджеты и делегаты интерфейса FBC GUI."""

import math
import os

from PyQt6.QtCore import QEvent, QMimeData, QObject, QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import (
    QColor,
    QDrag,
    QFont,
    QFontDatabase,
    QFontMetrics,
    QGuiApplication,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPalette,
    QPen,
    QPixmap,
    QRawFont,
)
from PyQt6.QtWidgets import (
    QAbstractSpinBox,
    QApplication,
    QColorDialog,
    QComboBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLayout,
    QLineEdit,
    QMenu,
    QPushButton,
    QSlider,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionButton,
    QStyleOptionViewItem,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from core.fb2_processor import (
    DEFAULT_FILENAME_TOKENS,
    DEFAULT_TITLE_TOKENS,
    FILENAME_TAG_IDS,
    TITLE_TAG_IDS,
    render_title_metadata_preview,
    simulate_fbc_target,
)
from core.i18n import tr
from ui.svg_icons import SvgIconButton, SvgIconLabel
from ui.theme import COLOR_HEX_MAP, DEFAULT_THEME_TOKENS, parse_qcolor

BOOK_FORMAT_BADGE_ROLE = Qt.ItemDataRole.UserRole + 21

# Цвета мини-бейджей формата в правом верхнем углу столбца «Исходный файл»: (bg_hex, fg_hex)
FORMAT_BADGE_STYLES = {
    "EPUB": ("#86B918", "#0F172A"),
    "EPUB3": ("#65A30D", "#FFFFFF"),
    "FB2": ("#2196F3", "#FFFFFF"),
    "FB2.ZIP": ("#1D6FD1", "#FFFFFF"),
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
            if etype in (
                QEvent.Type.MouseButtonPress,
                QEvent.Type.MouseButtonRelease,
                QEvent.Type.MouseButtonDblClick,
            ) and event.button() == Qt.MouseButton.LeftButton:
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
                last_vis = next((c for c in range(col_count - 1, -1, -1) if not self.table.isColumnHidden(c)), col_count - 1)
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
        last_vis = next((c for c in range(col_count - 1, -1, -1) if not self.table.isColumnHidden(c)), col_count - 1)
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


class ThemeModeButton(QPushButton):
    """Кнопка сегмента переключателя режима темы с векторной отрисовкой иконок (Авто / Светлая / Тёмная)."""

    def __init__(self, kind: str, parent=None):
        super().__init__("", parent)
        self.kind = kind
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def paintEvent(self, event):
        super().paintEvent(event)

        opt = QStyleOptionButton()
        self.initStyleOption(opt)
        col = opt.palette.color(QPalette.ColorRole.ButtonText)

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        cx = self.width() / 2.0
        cy = self.height() / 2.0

        if self.kind == "auto":
            # Комбинированная иконка «Авто»: круг день/ночь (левая половина заполнена, справа лучи солнца)
            scx = cx - 0.8
            r = 5.0
            rect = QRectF(scx - r, cy - r, r * 2.0, r * 2.0)

            pen = QPen(col, 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(rect)

            half_path = QPainterPath()
            half_path.moveTo(scx, cy - r)
            half_path.arcTo(rect, 90.0, 180.0)
            half_path.closeSubpath()
            painter.fillPath(half_path, col)

            r_in = r + 1.8
            r_out = r + 3.4
            for deg in (-48, 0, 48):
                rad = math.radians(deg)
                p1 = QPointF(scx + r_in * math.cos(rad), cy + r_in * math.sin(rad))
                p2 = QPointF(scx + r_out * math.cos(rad), cy + r_out * math.sin(rad))
                painter.drawLine(p1, p2)

        elif self.kind == "light":
            # Векторная иконка Солнца (центральный диск и 8 лучей)
            r_core = 3.2
            pen = QPen(col, 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            painter.setBrush(col)
            painter.drawEllipse(QPointF(cx, cy), r_core, r_core)

            r_in = 5.3
            r_out = 7.3
            for deg in range(0, 360, 45):
                rad = math.radians(deg)
                p1 = QPointF(cx + r_in * math.cos(rad), cy + r_in * math.sin(rad))
                p2 = QPointF(cx + r_out * math.cos(rad), cy + r_out * math.sin(rad))
                painter.drawLine(p1, p2)

        elif self.kind == "dark":
            # Векторная иконка Полумесяца
            r_outer = 5.8
            r_cut = 4.7
            outer_path = QPainterPath()
            outer_path.addEllipse(QPointF(cx + 0.5, cy), r_outer, r_outer)
            cut_path = QPainterPath()
            cut_path.addEllipse(QPointF(cx + 3.1, cy - 2.0), r_cut, r_cut)
            crescent = outer_path.subtracted(cut_path)

            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(col)
            painter.drawPath(crescent)

        painter.end()


class ThemeToggleWidget(QFrame):
    """Трёхпозиционный переключатель режима темы (Авто / Светлая / Тёмная) в верхней части главного окна."""

    def __init__(self, callback=None, parent=None):
        super().__init__(parent)
        self.setObjectName("ThemeTogglePill")
        self._callback = callback
        self._mode = "auto"

        layout = QHBoxLayout(self)
        layout.setContentsMargins(3, 3, 3, 3)
        layout.setSpacing(3)

        self.btn_auto = ThemeModeButton("auto", self)
        self.btn_auto.setObjectName("ThemeAutoBtn")

        self.btn_light = ThemeModeButton("light", self)
        self.btn_light.setObjectName("ThemeLightBtn")

        self.btn_dark = ThemeModeButton("dark", self)
        self.btn_dark.setObjectName("ThemeDarkBtn")

        self._buttons = {
            "auto": self.btn_auto,
            "light": self.btn_light,
            "dark": self.btn_dark,
        }

        layout.addWidget(self.btn_auto, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(self.btn_light, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(self.btn_dark, 0, Qt.AlignmentFlag.AlignVCenter)

        self.btn_auto.clicked.connect(lambda: self._on_clicked("auto"))
        self.btn_light.clicked.connect(lambda: self._on_clicked("light"))
        self.btn_dark.clicked.connect(lambda: self._on_clicked("dark"))
        self.update_tooltips()
        self.set_mode("auto")

    def update_tooltips(self):
        self.btn_auto.setToolTip(tr("settings.theme_auto_tooltip"))
        self.btn_light.setToolTip(tr("settings.theme_day_tooltip"))
        self.btn_dark.setToolTip(tr("settings.theme_night_tooltip"))

    def set_mode(self, mode):
        m = str(mode).lower()
        self._mode = m if m in ("auto", "light", "dark") else "auto"
        for key, btn in self._buttons.items():
            is_act = (key == self._mode)
            btn.setProperty("active", is_act)
            btn.style().unpolish(btn)
            btn.style().polish(btn)
            btn.update()

    def _on_clicked(self, mode):
        if mode != self._mode:
            self.set_mode(mode)
            if self._callback:
                self._callback(mode)
        else:
            self.set_mode(mode)


class AboutIconButton(QPushButton):
    """Компактная векторная кнопка «О программе» (i в кружке) для верхней панели."""

    def __init__(self, parent=None):
        super().__init__("", parent)
        self.setProperty("nav", True)
        self.setProperty("about_icon", True)
        self.setProperty("active", False)
        self.setObjectName("NavPill")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(28, 28)

    def paintEvent(self, event):
        super().paintEvent(event)
        opt = QStyleOptionButton()
        self.initStyleOption(opt)
        col = opt.palette.color(QPalette.ColorRole.ButtonText)

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        cx = self.width() / 2.0
        cy = self.height() / 2.0
        r = 6.5
        pen = QPen(col, 1.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(QRectF(cx - r, cy - r, r * 2.0, r * 2.0))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(col)
        painter.drawEllipse(QPointF(cx, cy - 3.1), 0.95, 0.95)
        painter.setPen(pen)
        painter.drawLine(QPointF(cx, cy - 0.6), QPointF(cx, cy + 3.4))
        painter.end()


class BadgeButton(QPushButton):
    """Кнопка с опциональным чип-бейджем счётчика справа (как в верхнем меню)."""

    _LEFT_PAD = 14
    _GAP = 7
    _RIGHT_PAD = 8
    _BADGE_H = 18
    _PIN_BADGE_RIGHT = False

    def __init__(self, text: str = "", parent=None):
        super().__init__(text, parent)
        self._badge_count = 0

    @property
    def badge_count(self) -> int:
        return self._badge_count

    def set_badge_count(self, count: int):
        new_val = max(0, int(count or 0))
        if new_val != self._badge_count:
            self._badge_count = new_val
            self.updateGeometry()
            self.update()

    def _badge_font(self) -> QFont:
        f = QFont(self.font())
        f.setPixelSize(11)
        f.setWeight(QFont.Weight.Medium)
        return f

    def _badge_width(self) -> int:
        if self._badge_count <= 0:
            return 0
        fm = QFontMetrics(self._badge_font())
        return max(20, fm.horizontalAdvance(str(self._badge_count)) + 10)

    def sizeHint(self) -> QSize:
        base = super().sizeHint()
        if self._badge_count <= 0:
            return base
        text_w = QFontMetrics(self.font()).horizontalAdvance(self.text())
        needed_w = self._LEFT_PAD + text_w + self._GAP + self._badge_width() + self._RIGHT_PAD + 2
        return QSize(max(base.width(), needed_w), base.height())

    def minimumSizeHint(self) -> QSize:
        base = super().minimumSizeHint()
        if self._badge_count <= 0:
            return base
        sh = self.sizeHint()
        return QSize(max(base.width(), sh.width()), max(base.height(), sh.height()))

    def paintEvent(self, event):
        if self._badge_count <= 0:
            super().paintEvent(event)
            return

        opt = QStyleOptionButton()
        self.initStyleOption(opt)
        text = opt.text
        opt.text = ""

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        self.style().drawControl(QStyle.ControlElement.CE_PushButtonBevel, opt, painter, self)

        badge_w = self._badge_width()
        badge_h = self._BADGE_H
        fm = QFontMetrics(self.font())
        avail_text_w = max(0.0, self.width() - self._LEFT_PAD - self._GAP - badge_w - self._RIGHT_PAD)
        elided = fm.elidedText(text, Qt.TextElideMode.ElideRight, max(10, int(avail_text_w)))
        drawn_text_w = min(avail_text_w, float(fm.horizontalAdvance(elided)))

        if self._PIN_BADGE_RIGHT:
            text_x = float(self._LEFT_PAD)
            text_w = avail_text_w
            bx = float(self.width() - self._RIGHT_PAD - badge_w)
        else:
            group_w = drawn_text_w + self._GAP + badge_w
            start_x = max(float(self._LEFT_PAD), (self.width() - group_w) / 2.0)
            text_x = start_x
            text_w = drawn_text_w + 2.0
            bx = start_x + drawn_text_w + self._GAP

        text_rect = QRectF(text_x, 0.0, max(0.0, text_w), float(self.height()))
        painter.setFont(self.font())
        painter.setPen(opt.palette.color(QPalette.ColorRole.ButtonText))
        painter.drawText(text_rect, int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), elided)

        by = (self.height() - badge_h) / 2.0
        badge_rect = QRectF(bx, by, float(badge_w), float(badge_h))

        app_pal = QGuiApplication.palette()
        win_col = app_pal.color(QPalette.ColorRole.Window)
        base_col = app_pal.color(QPalette.ColorRole.Base)
        txt_col = app_pal.color(QPalette.ColorRole.WindowText)
        is_dark = win_col.lightness() < 128

        if is_dark:
            bg_col = QColor(base_col)
        else:
            bg_col = QColor(win_col if bool(self.property("active")) else base_col)
        border_col = QColor(txt_col)
        border_col.setAlpha(38 if is_dark else 36)
        fg_col = QColor(txt_col)

        if not self.isEnabled():
            painter.setOpacity(0.55)

        path = QPainterPath()
        path.addRoundedRect(badge_rect.adjusted(0.5, 0.5, -0.5, -0.5), 5.0, 5.0)
        painter.fillPath(path, bg_col)
        painter.setPen(QPen(border_col, 1.0))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(path)

        painter.setFont(self._badge_font())
        painter.setPen(fg_col)
        painter.drawText(badge_rect, int(Qt.AlignmentFlag.AlignCenter), str(self._badge_count))
        painter.end()


class NavTabButton(BadgeButton):
    """Кнопка вкладки верхней навигации и бокового меню с чип-бейджем справа."""

    _LEFT_PAD = 12
    _RIGHT_PAD = 6
    _PIN_BADGE_RIGHT = True


class PillSelector(QWidget):
    """Горизонтальный переключатель-пилюля."""

    def __init__(self, options, default=None, callback=None, parent=None, segmented=False):
        super().__init__(parent)
        self._callbacks = [callback] if callback else []
        self._buttons = {}
        self._current_val = None

        outer_layout = QHBoxLayout(self)
        outer_layout.setContentsMargins(0, 0, 0, 0)
        outer_layout.setSpacing(0)

        if segmented:
            container = QFrame(self)
            container.setObjectName("SegmentedSwitch")
            layout = QHBoxLayout(container)
            layout.setContentsMargins(3, 3, 3, 3)
            layout.setSpacing(2)
            outer_layout.addWidget(container)
        else:
            layout = outer_layout
            layout.setSpacing(6)

        for opt in options:
            label, val = opt if isinstance(opt, tuple) else (str(opt), str(opt))
            btn = QPushButton(label)
            btn.setProperty("pill", True)
            if segmented:
                btn.setProperty("segmented", True)
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            self._buttons[val] = btn
            layout.addWidget(btn, 0, Qt.AlignmentFlag.AlignVCenter)
            btn.clicked.connect(lambda checked=False, v=val: self._on_clicked(v))

        initial = default if default in self._buttons else (next(iter(self._buttons)) if self._buttons else None)
        if initial is not None:
            self.set(initial)

    def _apply_button_styles(self):
        win = self.window()
        halos_active = bool(getattr(win, "_halos_active", False)) if win is not None else False
        c_pill = None
        if halos_active:
            from ui.theme import parse_theme_tokens_from_qss

            tokens = getattr(win, "_current_theme_tokens", None)
            if not isinstance(tokens, dict):
                tokens = parse_theme_tokens_from_qss(
                    getattr(win, "_current_qss", ""),
                    getattr(win, "_current_eff_mode", "dark"),
                )
            c_pill = parse_qcolor(tokens.get("halo_pill", "rgba(0, 0, 0, 0)"))
            if c_pill.alpha() == 0:
                c_pill = None

        for val, btn in self._buttons.items():
            is_sel = (val == self._current_val)
            btn.blockSignals(True)
            btn.setChecked(is_sel)
            btn.blockSignals(False)
            btn.setObjectName("OptionPillActive" if is_sel else "OptionPill")
            btn.style().unpolish(btn)
            btn.style().polish(btn)
            if c_pill is not None and is_sel:
                from ui.theme import _apply_halo_effect

                _apply_halo_effect(btn, c_pill, blur_radius=16)
            elif btn.graphicsEffect() is not None:
                btn.setGraphicsEffect(None)
            btn.update()

    def _on_clicked(self, val):
        if val != self._current_val:
            self.set(val)
            for cb in self._callbacks:
                cb(val)
        else:
            self._apply_button_styles()

    def get(self):
        return self._current_val or ""

    def set(self, val):
        if val in self._buttons:
            self._current_val = val
            self._apply_button_styles()


def _relative_luminance(hex_color):
    col = QColor(hex_color)
    if not col.isValid():
        return 0.0

    def _lin(ch):
        v = ch / 255.0
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4

    return 0.2126 * _lin(col.red()) + 0.7152 * _lin(col.green()) + 0.0722 * _lin(col.blue())


def _contrast_ratio(fg_hex, bg_hex):
    l1 = _relative_luminance(fg_hex)
    l2 = _relative_luminance(bg_hex)
    hi, lo = (l1, l2) if l1 >= l2 else (l2, l1)
    return (hi + 0.05) / (lo + 0.05)


class ReaderPaletteDialog(QDialog):
    """Тематизированный диалог выбора цвета, ограниченный палитрой выбранного экрана E Ink."""

    def __init__(self, initial_hex, palette_spec, parent=None, *, grayscale=False, custom_profile=None):
        super().__init__(parent)
        from core.image_optimizer import quantize_hex_for_display_profile, simulate_hex_for_display_profile

        self._quantize = lambda hx: quantize_hex_for_display_profile(
            hx, palette_spec["profile_id"], grayscale=grayscale, custom_profile=custom_profile
        )
        self._simulate = lambda hx: simulate_hex_for_display_profile(
            hx, palette_spec["profile_id"], grayscale=grayscale, custom_profile=custom_profile
        )
        self._palette = palette_spec
        self._mode = palette_spec["mode"]
        self._swatches = list(palette_spec["swatches"])
        self._paper_bg = palette_spec.get("paper_bg", "#ECEAE2")
        self._selected_hex = self._quantize(initial_hex)
        self._swatch_buttons = {}
        self._syncing = False

        if self._mode == "grayscale":
            title = tr("styles.palette_title_bw")
            desc = tr("styles.palette_desc_bw")
        elif palette_spec.get("profile_id") == "eink_gallery3":
            title = tr("styles.palette_title_gallery3")
            desc = tr("styles.palette_desc_color_eink")
        else:
            title = tr("styles.palette_title_kaleido3")
            desc = tr("styles.palette_desc_color_eink")

        self.setWindowTitle(title)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setAutoFillBackground(True)
        if parent is not None:
            self.setPalette(parent.palette())
            if parent.styleSheet():
                self.setStyleSheet(parent.styleSheet())
        self.setMinimumWidth(420)

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(12)

        lbl_desc = QLabel(desc)
        lbl_desc.setObjectName("RowDesc")
        lbl_desc.setWordWrap(True)
        root.addWidget(lbl_desc)

        grid_wrap = QFrame()
        grid_wrap.setObjectName("SectionCard")
        grid = QGridLayout(grid_wrap)
        grid.setContentsMargins(12, 12, 12, 12)
        grid.setSpacing(8)
        cols = 8
        for idx, hex_val in enumerate(self._swatches):
            btn = QPushButton()
            btn.setFixedSize(38, 30)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setToolTip(hex_val.upper())
            btn.clicked.connect(lambda checked=False, hx=hex_val: self._select_hex(hx))
            self._swatch_buttons[hex_val] = btn
            grid.addWidget(btn, idx // cols, idx % cols)
        root.addWidget(grid_wrap)

        self._slider = None
        if self._mode == "grayscale" and self._swatches:
            slider_row = QHBoxLayout()
            slider_row.setSpacing(10)
            slider_row.addWidget(QLabel(tr("styles.palette_lbl_shade")))
            self._slider = QSlider(Qt.Orientation.Horizontal)
            self._slider.setRange(0, len(self._swatches) - 1)
            self._slider.setTickPosition(QSlider.TickPosition.TicksBelow)
            self._slider.setTickInterval(1)
            self._slider.valueChanged.connect(self._on_slider_changed)
            slider_row.addWidget(self._slider, 1)
            root.addLayout(slider_row)

        hex_row = QHBoxLayout()
        hex_row.setSpacing(8)
        hex_row.addWidget(QLabel(tr("styles.palette_lbl_hex")))
        self.hex_edit = QLineEdit(self._selected_hex)
        self.hex_edit.setFixedWidth(100)
        self.hex_edit.editingFinished.connect(self._on_hex_edited)
        hex_row.addWidget(self.hex_edit)
        hex_row.addStretch()

        if palette_spec.get("allow_custom_dialog"):
            btn_custom = QPushButton(tr("styles.btn_custom_color"))
            btn_custom.setObjectName("SecondaryButton")
            btn_custom.setProperty("variant", "secondary")
            btn_custom.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_custom.clicked.connect(self._open_full_color_dialog)
            hex_row.addWidget(btn_custom)
        root.addLayout(hex_row)

        self.preview_box = QLabel(tr("styles.palette_preview_sample"))
        self.preview_box.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_box.setMinimumHeight(48)
        root.addWidget(self.preview_box)

        self.lbl_contrast = QLabel()
        self.lbl_contrast.setObjectName("RowDesc")
        self.lbl_contrast.setWordWrap(True)
        root.addWidget(self.lbl_contrast)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        btn_cancel = QPushButton(tr("common.cancel"))
        btn_cancel.setObjectName("SecondaryButton")
        btn_cancel.setProperty("variant", "secondary")
        btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_cancel.clicked.connect(self.reject)
        btn_row.addWidget(btn_cancel)

        btn_ok = QPushButton(tr("common.ok"))
        btn_ok.setObjectName("AccentButton")
        btn_ok.setProperty("variant", "primary")
        btn_ok.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_ok.clicked.connect(self.accept)
        btn_row.addWidget(btn_ok)
        root.addLayout(btn_row)

        self._select_hex(self._selected_hex)

    def selected_hex(self):
        return self._selected_hex

    def _on_slider_changed(self, idx):
        if self._syncing:
            return
        if 0 <= idx < len(self._swatches):
            self._select_hex(self._swatches[idx])

    def _on_hex_edited(self):
        if self._syncing:
            return
        raw = self.hex_edit.text().strip()
        col = QColor(raw)
        if col.isValid():
            self._select_hex(self._quantize(col.name()))
        else:
            self.hex_edit.setText(self._selected_hex)

    def _open_full_color_dialog(self):
        dlg = QColorDialog(QColor(self._selected_hex), self)
        dlg.setWindowTitle(tr("common.choose_color"))
        dlg.setOption(QColorDialog.ColorDialogOption.DontUseNativeDialog, True)
        dlg.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        dlg.setAutoFillBackground(True)
        dlg.setPalette(self.palette())
        if self.styleSheet():
            dlg.setStyleSheet(self.styleSheet())
        try:
            if dlg.exec() == QDialog.DialogCode.Accepted:
                col = dlg.currentColor()
                if col.isValid():
                    self._select_hex(self._quantize(col.name()))
        finally:
            dlg.deleteLater()

    def _select_hex(self, hex_val):
        self._syncing = True
        try:
            q_hex = self._quantize(hex_val)
            self._selected_hex = q_hex
            self.hex_edit.setText(q_hex)
            if self._slider is not None and q_hex in self._swatches:
                self._slider.setValue(self._swatches.index(q_hex))

            for sw_hex, btn in self._swatch_buttons.items():
                is_sel = (sw_hex == q_hex)
                border = "3px solid #38BDF8" if is_sel else "1px solid #777777"
                btn.setStyleSheet(
                    f"background-color: {sw_hex}; border: {border}; border-radius: 6px; padding: 0px;"
                )

            sim_fg = self._simulate(q_hex)
            self.preview_box.setStyleSheet(
                f"background-color: {self._paper_bg}; color: {sim_fg}; "
                f"border: 1px solid #B8B2A6; border-radius: 6px; padding: 8px 12px; "
                f"font-size: 16px; font-weight: bold;"
            )
            ratio = _contrast_ratio(sim_fg, self._paper_bg)
            if ratio < 3.0:
                self.lbl_contrast.setText(tr("styles.palette_contrast_low", ratio=f"{ratio:.1f}"))
            else:
                self.lbl_contrast.setText(tr("styles.palette_contrast_ok", ratio=f"{ratio:.1f}"))
        finally:
            self._syncing = False


class ColorPickerWidget(QWidget):
    def __init__(self, parent=None, values=None, default_color="black", width=105):
        super().__init__(parent)
        self._values = list(values or [])
        self._current_color = default_color
        self._callbacks = []
        self._display_profile = "none"
        self._grayscale = False
        self._custom_profile = None

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        self.swatch = QLabel()
        self.swatch.setFixedSize(22, 20)
        self.swatch.setCursor(Qt.CursorShape.PointingHandCursor)
        self._update_swatch(default_color)
        layout.addWidget(self.swatch)

        self.combo = QComboBox()
        self.combo.addItems(self._values)
        self.combo.setEditable(True)
        self.combo.setCurrentText(default_color)
        self.combo.setFixedWidth(width)
        self.combo.currentTextChanged.connect(self._on_combo_changed)
        layout.addWidget(self.combo)

        self.btn_palette = SvgIconButton("palette", icon_size=15)
        self.btn_palette.setFixedWidth(34)
        self.btn_palette.setStyleSheet("padding: 0px;")
        self.btn_palette.setToolTip(tr("styles.tooltip_palette_full"))
        self.btn_palette.clicked.connect(self._choose_custom_color)
        layout.addWidget(self.btn_palette)

    def set_display_profile(self, profile_id="none", grayscale=False, custom_profile=None):
        """Обновляет доступную палитру и список быстрых цветов под экран выбранного ридера."""
        from core.image_optimizer import get_display_color_palette

        self._display_profile = str(profile_id or "none")
        self._grayscale = bool(grayscale)
        self._custom_profile = custom_profile
        pal = get_display_color_palette(
            self._display_profile, grayscale=self._grayscale, custom_profile=self._custom_profile
        )
        cur_text = self.get()
        new_values = list(pal["quick_colors"])
        if cur_text and cur_text not in new_values:
            new_values.insert(0, cur_text)

        self._values = new_values
        self.combo.blockSignals(True)
        try:
            self.combo.clear()
            self.combo.addItems(self._values)
            if cur_text:
                self.combo.setCurrentText(cur_text)
        finally:
            self.combo.blockSignals(False)

        if pal["mode"] == "grayscale":
            self.btn_palette.setToolTip(tr("styles.tooltip_palette_bw"))
        elif pal["mode"] == "color_eink":
            self.btn_palette.setToolTip(tr("styles.tooltip_palette_color_eink"))
        else:
            self.btn_palette.setToolTip(tr("styles.tooltip_palette_full"))

    def _resolve_hex(self, color_name):
        c = (color_name or "").strip().lower()
        if c in COLOR_HEX_MAP:
            return COLOR_HEX_MAP[c]
        if c.startswith("#") and len(c) in (4, 7):
            return c
        col = QColor(c)
        return col.name() if col.isValid() else "#000000"

    def _update_swatch(self, color_name):
        hex_c = self._resolve_hex(color_name)
        self.swatch.setStyleSheet(
            f"background-color: {hex_c}; border: 1px solid #888888; border-radius: 5px;"
        )

    def _on_combo_changed(self, text):
        self._current_color = text
        self._update_swatch(text)
        for cb in self._callbacks:
            cb()

    def _choose_custom_color(self):
        from core.image_optimizer import get_display_color_palette

        pal = get_display_color_palette(
            self._display_profile, grayscale=self._grayscale, custom_profile=self._custom_profile
        )
        cur_hex = self._resolve_hex(self._current_color)
        win = self.window()
        if pal["mode"] in ("grayscale", "color_eink"):
            dlg = ReaderPaletteDialog(
                cur_hex,
                pal,
                win,
                grayscale=self._grayscale,
                custom_profile=self._custom_profile,
            )
            try:
                if dlg.exec() == QDialog.DialogCode.Accepted:
                    hex_c = dlg.selected_hex()
                    if hex_c not in self._values:
                        self._values.append(hex_c)
                        self.combo.addItem(hex_c)
                    self.combo.setCurrentText(hex_c)
            finally:
                dlg.deleteLater()
            return

        dlg = QColorDialog(QColor(cur_hex), win)
        dlg.setWindowTitle(tr("common.choose_color"))
        dlg.setOption(QColorDialog.ColorDialogOption.DontUseNativeDialog, True)
        dlg.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        dlg.setAutoFillBackground(True)
        if win is not None:
            dlg.setPalette(win.palette())
            if win.styleSheet():
                dlg.setStyleSheet(win.styleSheet())
        try:
            if dlg.exec() == QDialog.DialogCode.Accepted:
                col = dlg.currentColor()
                if col.isValid():
                    hex_c = col.name()
                    if hex_c not in self._values:
                        self._values.append(hex_c)
                        self.combo.addItem(hex_c)
                    self.combo.setCurrentText(hex_c)
        finally:
            dlg.deleteLater()

    def get(self):
        return self.combo.currentText().strip()

    def set(self, val):
        val = (val or "").strip()
        if val and val not in self._values:
            self._values.append(val)
            self.combo.addItem(val)
        self.combo.setCurrentText(val)

    def bind(self, event_type, callback):
        if event_type == "<<ComboboxSelected>>":
            self._callbacks.append(callback)


def create_section_card(title_text):
    card = QFrame()
    card.setObjectName("SectionCard")
    vbox = QVBoxLayout(card)
    vbox.setContentsMargins(20, 16, 20, 16)
    vbox.setSpacing(4)

    lbl = QLabel(title_text.upper())
    lbl.setObjectName("SectionHeader")
    vbox.addWidget(lbl)
    return card, vbox


def add_setting_row(parent_layout, title, subtitle, right_widget):
    row_widget = QFrame()
    row_widget.setObjectName("SettingRow")
    row = QHBoxLayout(row_widget)
    row.setContentsMargins(0, 8, 0, 4)
    row.setSpacing(12)

    left = QVBoxLayout()
    left.setSpacing(2)
    t_lbl = QLabel(title)
    t_lbl.setObjectName("RowTitle")
    left.addWidget(t_lbl)
    if subtitle:
        s_lbl = QLabel(subtitle)
        s_lbl.setObjectName("RowDesc")
        s_lbl.setWordWrap(True)
        left.addWidget(s_lbl)

    row.addLayout(left, 1)
    row.addWidget(right_widget, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    parent_layout.addWidget(row_widget)
    return row_widget


class FormatComboBox(QComboBox):
    """Стилизованный выпадающий список форматов с векторной стрелкой."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("FormatCombo")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumWidth(118)

    def showPopup(self):
        view = self.view()
        if view is not None:
            _configure_rounded_popup_widget(view.window())
        super().showPopup()

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        col = self.palette().color(QPalette.ColorRole.Text)
        pen = QPen(col, 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        cx = self.width() - 15.0
        cy = self.height() / 2.0
        path = QPainterPath()
        path.moveTo(cx - 4.0, cy - 1.8)
        path.lineTo(cx, cy + 2.2)
        path.lineTo(cx + 4.0, cy - 1.8)
        painter.drawPath(path)
        painter.end()


_FONT_PREVIEW_FILE_CACHE: dict[tuple[str, int, int], dict] = {}
_NONE_FONT_KEYS = frozenset({"", "__none__", "Нет", "None"})


def load_font_preview_info(font_path: str) -> dict | None:
    """Регистрирует файл шрифта в QFontDatabase и возвращает метаданные начертания для превью."""
    if not font_path:
        return None
    abs_path = os.path.abspath(str(font_path))
    try:
        st = os.stat(abs_path)
    except OSError:
        return None
    if not os.path.isfile(abs_path):
        return None

    cache_key = (abs_path, st.st_mtime_ns, st.st_size)
    cached = _FONT_PREVIEW_FILE_CACHE.get(cache_key)
    if cached is not None:
        return cached

    font_id = QFontDatabase.addApplicationFont(abs_path)
    qt_families = QFontDatabase.applicationFontFamilies(font_id) if font_id != -1 else []

    rf = QRawFont(abs_path, 13.0)
    rf_valid = rf.isValid()
    family = (qt_families[0] if qt_families else "") or (rf.familyName() if rf_valid else "")
    style_name = rf.styleName() if rf_valid else ""
    weight = int(rf.weight()) if rf_valid else 400
    italic = bool(rf_valid and rf.style() != QFont.Style.StyleNormal)

    if rf_valid:
        latin_probe = "AaEeNnTt"
        supports_latin = sum(1 for ch in latin_probe if rf.supportsCharacter(ch)) >= 6
        if rf.supportsCharacter("А") and rf.supportsCharacter("а"):
            sample = "Аа"
        elif rf.supportsCharacter("А") and rf.supportsCharacter("Б"):
            sample = "АБ"
        elif rf.supportsCharacter("A") and rf.supportsCharacter("a"):
            sample = "Aa"
        elif rf.supportsCharacter("A") and rf.supportsCharacter("B"):
            sample = "AB"
        else:
            sample = ""
    else:
        supports_latin = True
        sample = ""

    info = {
        "path": abs_path,
        "font_id": font_id,
        "family": family,
        "style_name": style_name,
        "weight": weight,
        "italic": italic,
        "supports_latin": supports_latin,
        "sample": sample,
    }
    _FONT_PREVIEW_FILE_CACHE[cache_key] = info
    return info


def build_preview_qfont(info: dict | None, point_size: int = 13) -> QFont | None:
    """Создаёт QFont с точным styleName/насыщенностью/курсивом для отрисовки пункта списка шрифтов."""
    if not isinstance(info, dict):
        return None
    family = str(info.get("family") or "").strip()
    if not family:
        return None
    pt = max(9, int(point_size or 13))
    style_name = str(info.get("style_name") or "").strip()
    if style_name:
        qfont = QFontDatabase.font(family, style_name, pt)
    else:
        qfont = QFont(family, pt)
        if info.get("italic"):
            qfont.setItalic(True)
        weight = info.get("weight")
        if isinstance(weight, int) and weight > 0:
            qfont.setWeight(QFont.Weight(weight))
    if qfont.pointSize() <= 0:
        qfont.setPointSize(pt)
    return qfont


class FontPreviewDelegate(QStyledItemDelegate):
    """Делегат выпадающего списка шрифтов: рисует название его собственным начертанием и образец «Аа» справа."""

    def __init__(self, resolver, parent=None, *, row_height: int = 28):
        super().__init__(parent)
        self._resolver = resolver
        self._row_height = max(24, int(row_height))
        self._font_cache: dict[tuple[str, int], tuple[QFont | None, dict | None]] = {}

    def clear_cache(self) -> None:
        self._font_cache.clear()

    def _resolve_entry(self, index, base_pt: int) -> tuple[QFont | None, dict | None]:
        if not index.isValid():
            return None, None
        data_val = index.data(Qt.ItemDataRole.UserRole)
        text = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
        key = str(data_val) if data_val not in (None, "") else text
        if key in _NONE_FONT_KEYS or not text:
            return None, None
        pt = max(9, int(base_pt or 13))
        cache_key = (key, pt)
        if cache_key in self._font_cache:
            return self._font_cache[cache_key]
        info = self._resolver(key, text) if callable(self._resolver) else None
        qfont = build_preview_qfont(info, pt) if isinstance(info, dict) else None
        entry = (qfont, info if isinstance(info, dict) else None)
        self._font_cache[cache_key] = entry
        return entry

    def sizeHint(self, option, index) -> QSize:
        base = super().sizeHint(option, index)
        base_pt = option.font.pointSize() if option.font.pointSize() > 0 else 13
        text = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
        qfont, info = self._resolve_entry(index, base_pt)
        label_font = qfont if (qfont is not None and (info or {}).get("supports_latin", True)) else option.font
        label_w = QFontMetrics(label_font).horizontalAdvance(text) if text else 0
        sample = str((info or {}).get("sample") or "") if qfont is not None else ""
        sample_w = 0
        if sample and qfont is not None:
            sf = QFont(qfont)
            sf.setPointSize(max(9, base_pt + 1))
            sample_w = QFontMetrics(sf).horizontalAdvance(sample) + 18
        needed_w = label_w + sample_w + 26
        return QSize(max(base.width(), needed_w), max(base.height(), self._row_height))

    def paint(self, painter: QPainter, option, index) -> None:
        if not index.isValid():
            super().paint(painter, option, index)
            return

        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        text = opt.text
        opt.text = ""

        style = opt.widget.style() if opt.widget is not None else QApplication.style()
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, opt.widget)

        if not text:
            return

        is_selected = bool(opt.state & QStyle.StateFlag.State_Selected)
        text_role = QPalette.ColorRole.HighlightedText if is_selected else QPalette.ColorRole.Text
        text_col = opt.palette.color(text_role)

        content_rect = style.subElementRect(QStyle.SubElement.SE_ItemViewItemText, opt, opt.widget)
        if not content_rect.isValid() or content_rect.width() <= 0:
            content_rect = opt.rect.adjusted(10, 0, -10, 0)
        else:
            content_rect = content_rect.adjusted(4, 0, -6, 0)

        base_pt = opt.font.pointSize() if opt.font.pointSize() > 0 else 13
        preview_font, info = self._resolve_entry(index, base_pt)

        painter.save()
        painter.setClipRect(opt.rect)

        label_rect = QRect(content_rect)
        if preview_font is not None:
            sample = str((info or {}).get("sample") or "")
            if sample and content_rect.width() >= 90:
                sample_font = QFont(preview_font)
                sample_font.setPointSize(max(9, base_pt + 1))
                sfm = QFontMetrics(sample_font)
                sample_w = min(sfm.horizontalAdvance(sample) + 4, int(content_rect.width() * 0.35))
                if sample_w > 0 and content_rect.width() - sample_w - 10 >= 40:
                    sample_rect = QRect(
                        content_rect.right() - sample_w + 1,
                        content_rect.top(),
                        sample_w,
                        content_rect.height(),
                    )
                    sample_col = QColor(text_col)
                    sample_col.setAlpha(220 if is_selected else 180)
                    painter.setPen(sample_col)
                    painter.setFont(sample_font)
                    painter.drawText(
                        sample_rect,
                        int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight),
                        sample,
                    )
                    label_rect.setRight(sample_rect.left() - 10)

            label_font = preview_font if (info or {}).get("supports_latin", True) else opt.font
        else:
            label_font = opt.font

        painter.setPen(text_col)
        painter.setFont(label_font)
        fm = QFontMetrics(label_font)
        elided = fm.elidedText(text, Qt.TextElideMode.ElideRight, max(10, label_rect.width()))
        painter.drawText(label_rect, int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), elided)
        painter.restore()

    def helpEvent(self, event, view, option, index) -> bool:
        if event is not None and event.type() == QEvent.Type.ToolTip and index.isValid():
            text = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
            if text:
                base_pt = option.font.pointSize() if option.font.pointSize() > 0 else 13
                _, info = self._resolve_entry(index, base_pt)
                if isinstance(info, dict) and info.get("family"):
                    fam = str(info.get("family") or "").strip()
                    st = str(info.get("style_name") or "").strip()
                    detail = f"{fam} · {st}" if st else fam
                    tip = f"{text}\n{detail}" if detail.lower() != text.lower() else text
                    QToolTip.showText(event.globalPos(), tip, view)
                    return True
        return super().helpEvent(event, view, option, index)


class FlowLayout(QLayout):
    """Переносящаяся по строкам компоновка для тегов-пилюль и разделителей."""

    def __init__(self, parent=None, margin=0, h_spacing=6, v_spacing=6):
        super().__init__(parent)
        self._items = []
        self._h_spacing = h_spacing
        self._v_spacing = v_spacing
        self.setContentsMargins(margin, margin, margin, margin)

    def addItem(self, item):
        self._items.append(item)

    def count(self):
        return len(self._items)

    def itemAt(self, index):
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index):
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def expandingDirections(self):
        return Qt.Orientation(0)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._do_layout(QRect(0, 0, width, 0), test_only=True)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._do_layout(rect, test_only=False)

    def sizeHint(self):
        pw = self.parentWidget()
        w = pw.width() if (pw is not None and pw.width() > 100) else 720
        h = self.heightForWidth(w)
        return QSize(w, max(h, self.minimumSize().height()))

    def minimumSize(self):
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        m = self.contentsMargins()
        size += QSize(m.left() + m.right(), m.top() + m.bottom())
        pw = self.parentWidget()
        if pw is not None and pw.width() > 100:
            size.setHeight(max(size.height(), self.heightForWidth(pw.width())))
        return size

    def _do_layout(self, rect, test_only):
        m = self.contentsMargins()
        effective = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        x = effective.x()
        y = effective.y()
        line_height = 0
        lines = []
        current_line = []

        for item in self._items:
            sz = item.sizeHint()
            next_x = x + sz.width() + self._h_spacing
            if next_x - self._h_spacing > effective.right() and line_height > 0:
                lines.append((y, line_height, current_line))
                x = effective.x()
                y = y + line_height + self._v_spacing
                next_x = x + sz.width() + self._h_spacing
                line_height = 0
                current_line = []
            current_line.append((item, x, sz))
            x = next_x
            line_height = max(line_height, sz.height())

        if current_line:
            lines.append((y, line_height, current_line))

        if not test_only:
            for line_y, lh, row_items in lines:
                for item, ix, sz in row_items:
                    iy = line_y + max(0, (lh - sz.height()) // 2)
                    item.setGeometry(QRect(QPoint(ix, iy), sz))

        return y + line_height - rect.y() + m.bottom()


class _PreviewBookFileIcon(QWidget):
    """Векторная иконка файла электронной книги (документ с загнутым уголком и раскрытой книгой)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(36, 44)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        app_pal = QGuiApplication.palette()
        fg = app_pal.color(QPalette.ColorRole.WindowText)
        bg = app_pal.color(QPalette.ColorRole.Window)
        if bg.alpha() == 0:
            bg = QColor("#152238")
        fg_main = QColor(fg)
        fg_main.setAlpha(235)

        # Контур документа со скошенным правым верхним углом
        w, h = 30.0, 38.0
        x0, y0 = 3.0, 3.0
        fold = 9.0
        r = 3.5
        doc_path = QPainterPath()
        doc_path.moveTo(x0 + r, y0)
        doc_path.lineTo(x0 + w - fold, y0)
        doc_path.lineTo(x0 + w, y0 + fold)
        doc_path.lineTo(x0 + w, y0 + h - r)
        doc_path.quadTo(x0 + w, y0 + h, x0 + w - r, y0 + h)
        doc_path.lineTo(x0 + r, y0 + h)
        doc_path.quadTo(x0, y0 + h, x0, y0 + h - r)
        doc_path.lineTo(x0, y0 + r)
        doc_path.quadTo(x0, y0, x0 + r, y0)
        doc_path.closeSubpath()

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(fg_main)
        painter.drawPath(doc_path)

        # Загнутый уголок (полупрозрачный вырез)
        fold_path = QPainterPath()
        fold_path.moveTo(x0 + w - fold, y0)
        fold_path.lineTo(x0 + w - fold, y0 + fold)
        fold_path.lineTo(x0 + w, y0 + fold)
        fold_path.closeSubpath()
        fold_col = QColor(bg)
        fold_col.setAlpha(155)
        painter.fillPath(fold_path, fold_col)

        # Раскрытая книга внутри документа
        cx = x0 + w / 2.0
        by_top = y0 + 17.5
        by_bot = y0 + 30.5
        bw = 9.0

        book_l = QPainterPath()
        book_l.moveTo(cx - 0.8, by_top + 1.5)
        book_l.quadTo(cx - bw * 0.5, by_top - 0.6, cx - bw, by_top + 1.2)
        book_l.lineTo(cx - bw, by_bot)
        book_l.quadTo(cx - bw * 0.5, by_bot - 1.5, cx - 0.8, by_bot + 0.8)
        book_l.closeSubpath()

        book_r = QPainterPath()
        book_r.moveTo(cx + 0.8, by_top + 1.5)
        book_r.quadTo(cx + bw * 0.5, by_top - 0.6, cx + bw, by_top + 1.2)
        book_r.lineTo(cx + bw, by_bot)
        book_r.quadTo(cx + bw * 0.5, by_bot - 1.5, cx + 0.8, by_bot + 0.8)
        book_r.closeSubpath()

        painter.fillPath(book_l, bg)
        painter.fillPath(book_r, bg)
        painter.end()


class _DragGripDots(QWidget):
    """Шеститочечный индикатор перетаскивания (⋮⋮) слева от тега."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(10, 14)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        col = QColor(self.palette().color(QPalette.ColorRole.WindowText))
        col.setAlpha(135)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(col)
        for row in range(3):
            for col_i in range(2):
                cx = 2.5 + col_i * 4.5
                cy = 2.5 + row * 4.2
                painter.drawEllipse(QPointF(cx, cy), 1.15, 1.15)
        painter.end()


class _ResetIconButton(QPushButton):
    """Кнопка сброса с векторной круговой стрелкой слева от текста."""

    def __init__(self, text, parent=None):
        super().__init__(text, parent)
        self.setObjectName("TokenResetBtn")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        fm = QFontMetrics(self.font())
        self.setMinimumWidth(fm.horizontalAdvance(text) + 38)

    def paintEvent(self, event):
        super().paintEvent(event)
        opt = QStyleOptionButton()
        self.initStyleOption(opt)
        col = opt.palette.color(QPalette.ColorRole.ButtonText)

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        pen = QPen(col, 1.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)

        cx = 16.0
        cy = self.height() / 2.0
        r = 5.0
        rect = QRectF(cx - r, cy - r, r * 2.0, r * 2.0)
        painter.drawArc(rect, 130 * 16, -290 * 16)
        # Стрелка на левом верхнем конце дуги
        ax, ay = cx - 3.6, cy - 3.5
        arrow = QPainterPath()
        arrow.moveTo(ax - 2.6, ay + 0.6)
        arrow.lineTo(ax, ay)
        arrow.lineTo(ax + 0.8, ay - 2.6)
        painter.drawPath(arrow)
        painter.end()


def _make_rounded_drag_pixmap(widget):
    """Снимает изображение плашки со скруглённой маской без прямоугольных углов."""
    raw = widget.grab()
    if raw.isNull():
        return raw
    dpr = raw.devicePixelRatio() or 1.0
    rounded = QPixmap(raw.size())
    rounded.setDevicePixelRatio(dpr)
    rounded.fill(Qt.GlobalColor.transparent)

    w = raw.width() / dpr
    h = raw.height() / dpr
    radius = min(h / 2.0, 15.0)

    painter = QPainter(rounded)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    clip_path = QPainterPath()
    clip_path.addRoundedRect(QRectF(0.0, 0.0, w, h), radius, radius)
    painter.setClipPath(clip_path)
    painter.setOpacity(0.92)
    painter.drawPixmap(0, 0, raw)
    painter.end()
    return rounded


def _make_closed_hand_cursor_pixmap():
    """Рисует аккуратный курсор сжатой руки для сохранения вида руки во время QDrag."""
    dpr = 2.0
    size = 24
    pix = QPixmap(int(size * dpr), int(size * dpr))
    pix.setDevicePixelRatio(dpr)
    pix.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    hand = QPainterPath()
    # Ладонь и четыре согнутых пальца + большой палец слева
    hand.moveTo(7.5, 11.0)
    hand.cubicTo(5.8, 10.6, 4.8, 11.8, 5.2, 13.4)
    hand.lineTo(6.8, 17.5)
    hand.cubicTo(7.6, 19.3, 9.2, 20.2, 11.6, 20.2)
    hand.lineTo(15.2, 20.2)
    hand.cubicTo(17.7, 20.2, 19.2, 18.6, 19.4, 16.0)
    hand.lineTo(19.6, 10.4)
    hand.cubicTo(19.6, 9.0, 17.7, 8.8, 17.4, 10.1)
    hand.lineTo(17.2, 8.7)
    hand.cubicTo(17.1, 7.3, 15.1, 7.2, 14.9, 8.6)
    hand.lineTo(14.7, 8.2)
    hand.cubicTo(14.5, 6.8, 12.5, 6.8, 12.3, 8.2)
    hand.lineTo(12.1, 8.6)
    hand.cubicTo(11.8, 7.3, 9.8, 7.5, 9.8, 9.0)
    hand.lineTo(9.8, 12.2)
    hand.lineTo(7.5, 11.0)
    hand.closeSubpath()

    painter.setPen(QPen(QColor("#111827"), 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    painter.setBrush(QColor("#FFFFFF"))
    painter.drawPath(hand)

    # Короткие линии разделения пальцев для читаемости
    painter.setPen(QPen(QColor("#111827"), 1.1, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    painter.drawLine(QPointF(12.2, 8.8), QPointF(12.2, 12.0))
    painter.drawLine(QPointF(14.8, 8.8), QPointF(14.8, 12.2))
    painter.drawLine(QPointF(17.3, 9.8), QPointF(17.3, 12.4))
    painter.end()
    return pix


def _start_chip_drag(widget, mime_format, payload_bytes, action):
    """Запускает QDrag с центрированной точкой захвата и курсором сжатой руки."""
    drag = QDrag(widget)
    mime = QMimeData()
    mime.setData(mime_format, payload_bytes)
    drag.setMimeData(mime)

    pix = _make_rounded_drag_pixmap(widget)
    if not pix.isNull():
        drag.setPixmap(pix)
        drag.setHotSpot(QPoint(widget.width() // 2, widget.height() // 2))

    hand_pix = _make_closed_hand_cursor_pixmap()
    if not hand_pix.isNull():
        drag.setDragCursor(hand_pix, Qt.DropAction.MoveAction)
        drag.setDragCursor(hand_pix, Qt.DropAction.CopyAction)

    QApplication.setOverrideCursor(Qt.CursorShape.ClosedHandCursor)
    try:
        return drag.exec(action)
    finally:
        QApplication.restoreOverrideCursor()


class _PaletteTagButton(QPushButton):
    """Кнопка тега в палитре: клик добавляет тег в конец, перетаскивание вставляет в нужную позицию."""

    def __init__(self, tag_id, label, parent=None):
        super().__init__(f"+ {label}", parent)
        self.tag_id = tag_id
        self._drag_start = None
        self.setObjectName("TokenPaletteChip")
        self.setCursor(Qt.CursorShape.OpenHandCursor)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_start = event.position().toPoint()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if (event.buttons() & Qt.MouseButton.LeftButton) and self._drag_start is not None:
            if (event.position().toPoint() - self._drag_start).manhattanLength() >= QApplication.startDragDistance():
                _start_chip_drag(
                    self,
                    "application/x-fbc-new-tag",
                    self.tag_id.encode("utf-8"),
                    Qt.DropAction.CopyAction,
                )
                self._drag_start = None
                return
        super().mouseMoveEvent(event)


class _ActiveTagChip(QFrame):
    """Перетаскиваемая пилюля тега в области конструктора с захватом и кнопкой удаления."""

    remove_requested = pyqtSignal(int)

    def __init__(self, index, tag_id, label, parent=None):
        super().__init__(parent)
        self.index = index
        self.tag_id = tag_id
        self._drag_start = None
        self.setObjectName("TokenTagChip")
        self.setFixedHeight(30)
        self.setCursor(Qt.CursorShape.OpenHandCursor)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 0, 8, 0)
        lay.setSpacing(6)

        lay.addWidget(_DragGripDots(self))

        lbl = QLabel(label)
        lbl.setObjectName("TokenTagLabel")
        lbl.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
        lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        lay.addWidget(lbl)

        btn_rm = SvgIconButton("close", icon_size=10)
        btn_rm.setObjectName("TokenRemoveBtn")
        btn_rm.setFixedSize(18, 18)
        btn_rm.clicked.connect(lambda: self.remove_requested.emit(self.index))
        lay.addWidget(btn_rm)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_start = event.position().toPoint()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if (event.buttons() & Qt.MouseButton.LeftButton) and self._drag_start is not None:
            if (event.position().toPoint() - self._drag_start).manhattanLength() >= QApplication.startDragDistance():
                _start_chip_drag(
                    self,
                    "application/x-fbc-move-token",
                    str(self.index).encode("utf-8"),
                    Qt.DropAction.MoveAction,
                )
                self._drag_start = None
                return
        super().mouseMoveEvent(event)


class _SeparatorChip(QFrame):
    """Перетаскиваемая плашка-разделитель в области конструктора без выделения текста внутри."""

    remove_requested = pyqtSignal(int)

    def __init__(self, index, value, parent=None):
        super().__init__(parent)
        self.index = index
        self.value = str(value or "")
        self._drag_start = None
        self.setObjectName("TokenSepChip")
        self.setFixedHeight(30)
        self.setCursor(Qt.CursorShape.OpenHandCursor)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 0, 8, 0)
        lay.setSpacing(6)

        lay.addWidget(_DragGripDots(self))

        display_text = self.value.strip() if self.value.strip() else tr("settings.fn_space")
        self.label = QLabel(display_text)
        self.label.setObjectName("TokenTagLabel")
        self.label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.label.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
        self.label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        lay.addWidget(self.label)

        btn_rm = SvgIconButton("close", icon_size=10)
        btn_rm.setObjectName("TokenRemoveBtn")
        btn_rm.setFixedSize(18, 18)
        btn_rm.clicked.connect(lambda: self.remove_requested.emit(self.index))
        lay.addWidget(btn_rm)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_start = event.position().toPoint()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if (event.buttons() & Qt.MouseButton.LeftButton) and self._drag_start is not None:
            if (event.position().toPoint() - self._drag_start).manhattanLength() >= QApplication.startDragDistance():
                _start_chip_drag(
                    self,
                    "application/x-fbc-move-token",
                    str(self.index).encode("utf-8"),
                    Qt.DropAction.MoveAction,
                )
                self._drag_start = None
                return
        super().mouseMoveEvent(event)


class _TokenDropArea(QFrame):
    """Область конструктора шаблона, принимающая перетаскивание тегов и изменение порядка."""

    token_dropped_new = pyqtSignal(str, int)
    token_moved = pyqtSignal(int, int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("TokenDropArea")
        self.setAcceptDrops(True)
        self.setMinimumHeight(56)
        self._drop_indicator_idx = None
        self.flow = FlowLayout(self, margin=12, h_spacing=6, v_spacing=8)

    def _token_widgets(self):
        token_widgets = []
        for i in range(self.flow.count()):
            w = self.flow.itemAt(i).widget()
            if w is not None and not w.property("is_arrow"):
                token_widgets.append(w)
        return token_widgets

    def _set_drop_indicator(self, idx):
        if self._drop_indicator_idx != idx:
            self._drop_indicator_idx = idx
            self.update()

    def _drop_indicator_rect(self):
        if self._drop_indicator_idx is None:
            return None
        token_widgets = self._token_widgets()
        bar_w = 3.0
        if not token_widgets:
            return QRectF(12.0, 12.0, bar_w, 30.0)
        idx = max(0, min(len(token_widgets), self._drop_indicator_idx))
        if idx == 0:
            g = token_widgets[0].geometry()
            x = max(6.0, g.left() - 5.0)
            return QRectF(x, g.top() - 2.0, bar_w, g.height() + 4.0)
        if idx >= len(token_widgets):
            g = token_widgets[-1].geometry()
            x = min(self.width() - 8.0, g.right() + 4.0)
            return QRectF(x, g.top() - 2.0, bar_w, g.height() + 4.0)

        prev_g = token_widgets[idx - 1].geometry()
        next_g = token_widgets[idx].geometry()
        if abs(prev_g.top() - next_g.top()) < 10:
            x = (prev_g.right() + next_g.left()) / 2.0 - bar_w / 2.0
            return QRectF(x, next_g.top() - 2.0, bar_w, next_g.height() + 4.0)
        x = max(6.0, next_g.left() - 5.0)
        return QRectF(x, next_g.top() - 2.0, bar_w, next_g.height() + 4.0)

    def paintEvent(self, event):
        super().paintEvent(event)
        rect = self._drop_indicator_rect()
        if rect is None:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        col = self.palette().color(QPalette.ColorRole.Highlight)
        if not col.isValid():
            col = QColor("#38BDF8")
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(col)
        painter.drawRoundedRect(rect, 1.5, 1.5)
        painter.end()

    def _drop_index_for_pos(self, pos):
        token_widgets = self._token_widgets()
        if not token_widgets:
            return 0
        for idx, w in enumerate(token_widgets):
            g = w.geometry()
            if pos.y() < g.top():
                return idx
            if g.top() <= pos.y() <= g.bottom() and pos.x() < g.center().x():
                return idx
        return len(token_widgets)

    def dragEnterEvent(self, event):
        md = event.mimeData()
        if md.hasFormat("application/x-fbc-new-tag") or md.hasFormat("application/x-fbc-move-token"):
            self._set_drop_indicator(self._drop_index_for_pos(event.position().toPoint()))
            event.acceptProposedAction()

    def dragMoveEvent(self, event):
        md = event.mimeData()
        if md.hasFormat("application/x-fbc-new-tag") or md.hasFormat("application/x-fbc-move-token"):
            self._set_drop_indicator(self._drop_index_for_pos(event.position().toPoint()))
            event.acceptProposedAction()

    def dragLeaveEvent(self, event):
        self._set_drop_indicator(None)
        super().dragLeaveEvent(event)

    def dropEvent(self, event):
        self._set_drop_indicator(None)
        md = event.mimeData()
        target_idx = self._drop_index_for_pos(event.position().toPoint())
        if md.hasFormat("application/x-fbc-new-tag"):
            tag_id = bytes(md.data("application/x-fbc-new-tag")).decode("utf-8")
            self.token_dropped_new.emit(tag_id, target_idx)
            event.acceptProposedAction()
        elif md.hasFormat("application/x-fbc-move-token"):
            src_idx = int(bytes(md.data("application/x-fbc-move-token")).decode("utf-8"))
            self.token_moved.emit(src_idx, target_idx)
            event.acceptProposedAction()


class FilenameTemplateBuilder(QWidget):
    """Визуальный линейный таймлайн-конструктор шаблона имени выходного файла или заголовка метаданных."""

    tokens_changed = pyqtSignal(list)

    def __init__(self, initial_tokens=None, output_format="epub3", sample_meta=None, parent=None, mode="filename"):
        super().__init__(parent)
        self._mode = "title" if mode == "title" else "filename"
        self._default_tokens = DEFAULT_TITLE_TOKENS if self._mode == "title" else DEFAULT_FILENAME_TOKENS
        self._tag_ids = TITLE_TAG_IDS if self._mode == "title" else FILENAME_TAG_IDS
        self._tokens = [dict(t) for t in (initial_tokens or self._default_tokens)]
        self._output_format = output_format
        self._sample_meta = sample_meta or {
            "last": "Толстой",
            "first": "Лев",
            "mid": "Николаевич",
            "series": "Война и мир",
            "num": "1",
            "title": "Том первый",
        }

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 8, 0, 2)
        root.setSpacing(14)

        # 1. Главный блок: приподнятая карточка превью
        preview_card = QFrame()
        preview_card.setObjectName("TokenPreviewCard")
        preview_card.setMinimumHeight(82)
        p_lay = QHBoxLayout(preview_card)
        p_lay.setContentsMargins(18, 14, 18, 14)
        p_lay.setSpacing(16)

        file_icon = _PreviewBookFileIcon(preview_card)
        p_lay.addWidget(file_icon, 0, Qt.AlignmentFlag.AlignVCenter)

        p_text_box = QVBoxLayout()
        p_text_box.setContentsMargins(0, 0, 0, 0)
        p_text_box.setSpacing(3)

        hdr_key = "settings.title_preview_hdr" if self._mode == "title" else "settings.fn_preview_hdr"
        p_hdr = QLabel(tr(hdr_key))
        p_hdr.setObjectName("TokenPreviewHdr")
        p_text_box.addWidget(p_hdr)

        self.lbl_preview_main = QLabel()
        self.lbl_preview_main.setObjectName("TokenPreviewTitle")
        self.lbl_preview_main.setWordWrap(True)
        self.lbl_preview_main.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        p_text_box.addWidget(self.lbl_preview_main)

        self.lbl_preview_sub = QLabel()
        self.lbl_preview_sub.setObjectName("TokenPreviewSub")
        self.lbl_preview_sub.setWordWrap(True)
        p_text_box.addWidget(self.lbl_preview_sub)

        p_lay.addLayout(p_text_box, 1)
        root.addWidget(preview_card)

        # 2. Средний блок: линейный таймлайн-конструктор со стрелками ->
        tl_key = "settings.title_timeline_lbl" if self._mode == "title" else "settings.fn_timeline_lbl"
        timeline_hdr = QLabel(tr(tl_key))
        timeline_hdr.setObjectName("TokenSectionLabel")
        root.addWidget(timeline_hdr)

        self.drop_area = _TokenDropArea()
        self.drop_area.token_dropped_new.connect(self._insert_tag_at)
        self.drop_area.token_moved.connect(self._move_token)
        root.addWidget(self.drop_area)

        # 3. Нижний блок: Доступные элементы (две организованные строки)
        palette_lbl = QLabel(tr("settings.fn_palette_lbl"))
        palette_lbl.setObjectName("TokenSectionLabel")
        root.addWidget(palette_lbl)

        tags_row = QHBoxLayout()
        tags_row.setContentsMargins(0, 0, 0, 0)
        tags_row.setSpacing(10)

        tags_lbl = QLabel(tr("settings.fn_tags_lbl"))
        tags_lbl.setObjectName("TokenSubLabel")
        tags_lbl.setContentsMargins(0, 5, 0, 0)
        tags_row.addWidget(tags_lbl, 0, Qt.AlignmentFlag.AlignTop)

        palette_wrap = QWidget()
        palette_flow = FlowLayout(palette_wrap, margin=0, h_spacing=6, v_spacing=6)
        for tag_id in self._tag_ids:
            btn = _PaletteTagButton(tag_id, tr(f"settings.fn_tag_{tag_id}"))
            btn.clicked.connect(lambda checked=False, tid=tag_id: self._append_tag(tid))
            palette_flow.addWidget(btn)
        tags_row.addWidget(palette_wrap, 1)
        root.addLayout(tags_row)

        tools_row = QHBoxLayout()
        tools_row.setContentsMargins(0, 0, 0, 0)
        tools_row.setSpacing(6)

        sep_lbl = QLabel(tr("settings.fn_sep_lbl"))
        sep_lbl.setObjectName("TokenSubLabel")
        tools_row.addWidget(sep_lbl)

        for label, val in [("-", " - "), ("—", " — "), ("_", "_"), (".", "."), ("(", "("), (")", ") ")]:
            b = QPushButton(label)
            b.setObjectName("TokenSepPillBtn")
            b.setFixedSize(28, 28)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda checked=False, v=val: self._append_text(v))
            tools_row.addWidget(b)

        b_space = QPushButton(tr("settings.fn_space"))
        b_space.setObjectName("TokenSepSpaceBtn")
        b_space.setCursor(Qt.CursorShape.PointingHandCursor)
        b_space.clicked.connect(lambda checked=False: self._append_text(" "))
        tools_row.addWidget(b_space)

        tools_row.addStretch()

        btn_reset = _ResetIconButton(tr("settings.fn_preset_reset"))
        btn_reset.clicked.connect(lambda: self._apply_preset(self._default_tokens))
        tools_row.addWidget(btn_reset)

        root.addLayout(tools_row)

        self._rebuild_chips()

    def set_context(self, output_format=None, sample_meta=None):
        if output_format:
            self._output_format = output_format
        if sample_meta:
            self._sample_meta = sample_meta
        self._update_preview()

    def _update_preview(self):
        no_series_meta = dict(self._sample_meta, series="", num="")
        if self._mode == "title":
            sample_full = render_title_metadata_preview(self._tokens, self._sample_meta)
            sample_no_ser = render_title_metadata_preview(self._tokens, no_series_meta)
        else:
            sample_full = simulate_fbc_target(self._sample_meta, self._output_format, "custom", self._tokens)
            sample_no_ser = simulate_fbc_target(no_series_meta, self._output_format, "custom", self._tokens)
        self.lbl_preview_main.setText(sample_full)
        self.lbl_preview_sub.setText(tr("settings.fn_preview_no_series", no_series=sample_no_ser))

    def _emit_changed(self):
        self._update_preview()
        self.tokens_changed.emit([dict(t) for t in self._tokens])

    def _rebuild_chips(self):
        while self.drop_area.flow.count():
            item = self.drop_area.flow.takeAt(0)
            if item and item.widget():
                item.widget().deleteLater()

        for idx, tok in enumerate(self._tokens):
            if idx > 0:
                arrow = QLabel("→")
                arrow.setObjectName("TokenArrowLabel")
                arrow.setProperty("is_arrow", True)
                arrow.setFixedHeight(30)
                arrow.setAlignment(Qt.AlignmentFlag.AlignCenter)
                arrow.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                self.drop_area.flow.addWidget(arrow)

            if tok.get("type") == "tag":
                tid = tok.get("id", "title")
                chip = _ActiveTagChip(idx, tid, tr(f"settings.fn_tag_{tid}"))
                chip.remove_requested.connect(self._remove_token)
                self.drop_area.flow.addWidget(chip)
            else:
                sep = _SeparatorChip(idx, tok.get("value", ""))
                sep.remove_requested.connect(self._remove_token)
                self.drop_area.flow.addWidget(sep)
        self._update_preview()

    def _append_tag(self, tag_id):
        if self._tokens and self._tokens[-1].get("type") == "tag":
            self._tokens.append({"type": "text", "value": " "})
        self._tokens.append({"type": "tag", "id": tag_id})
        self._rebuild_chips()
        self._emit_changed()

    def _append_text(self, text):
        self._tokens.append({"type": "text", "value": text})
        self._rebuild_chips()
        self._emit_changed()

    def _insert_tag_at(self, tag_id, target_idx):
        target_idx = max(0, min(len(self._tokens), target_idx))
        self._tokens.insert(target_idx, {"type": "tag", "id": tag_id})
        self._rebuild_chips()
        self._emit_changed()

    def _move_token(self, src_idx, target_idx):
        if not (0 <= src_idx < len(self._tokens)):
            return
        tok = self._tokens.pop(src_idx)
        if target_idx > src_idx:
            target_idx -= 1
        target_idx = max(0, min(len(self._tokens), target_idx))
        self._tokens.insert(target_idx, tok)
        self._rebuild_chips()
        self._emit_changed()

    def _remove_token(self, idx):
        if 0 <= idx < len(self._tokens):
            self._tokens.pop(idx)
            self._rebuild_chips()
            self._emit_changed()

    def _apply_preset(self, preset_tokens):
        self._tokens = [dict(t) for t in preset_tokens]
        self._rebuild_chips()
        self._emit_changed()


class ToastNotification(QFrame):
    """Неблокирующее всплывающее уведомление (toast) в правом нижнем углу окна."""

    _KIND_META = {
        "success": ("check", "ok"),
        "info": ("info", "info"),
        "warning": ("warning", "warn"),
        "error": ("error", "err"),
    }

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("ToastCard")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._action_callback = None

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.dismiss)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 9, 10, 9)
        lay.setSpacing(10)

        self._icon_lbl = SvgIconLabel("check", icon_size=15, parent=self)
        self._icon_lbl.setObjectName("ToastIcon")
        lay.addWidget(self._icon_lbl, 0, Qt.AlignmentFlag.AlignVCenter)

        self._text_lbl = QLabel("", self)
        self._text_lbl.setObjectName("ToastText")
        self._text_lbl.setWordWrap(True)
        self._text_lbl.setMaximumWidth(400)
        lay.addWidget(self._text_lbl, 1, Qt.AlignmentFlag.AlignVCenter)

        self._action_btn = QPushButton("", self)
        self._action_btn.setObjectName("ToastActionBtn")
        self._action_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._action_btn.setVisible(False)
        self._action_btn.clicked.connect(self._on_action_clicked)
        lay.addWidget(self._action_btn, 0, Qt.AlignmentFlag.AlignVCenter)

        self._close_btn = SvgIconButton("close", icon_size=11, parent=self)
        self._close_btn.setObjectName("ToastCloseBtn")
        self._close_btn.setFixedSize(22, 22)
        self._close_btn.clicked.connect(self.dismiss)
        lay.addWidget(self._close_btn, 0, Qt.AlignmentFlag.AlignVCenter)

        self.hide()

    def show_message(
        self,
        text: str,
        *,
        kind: str = "success",
        timeout_ms: int = 4500,
        action_text: str | None = None,
        action_callback=None,
    ):
        icon_name, status_val = self._KIND_META.get(kind, ("check", "ok"))
        self._icon_lbl.set_icon_name(icon_name)
        self._icon_lbl.setProperty("status", status_val)
        self._icon_lbl.style().unpolish(self._icon_lbl)
        self._icon_lbl.style().polish(self._icon_lbl)
        self._icon_lbl.update()

        self._text_lbl.setText(str(text or "").strip())

        if action_text and callable(action_callback):
            self._action_callback = action_callback
            self._action_btn.setText(str(action_text))
            self._action_btn.setVisible(True)
        else:
            self._action_callback = None
            self._action_btn.setVisible(False)

        self.adjustSize()
        self.reposition()
        self.show()
        self.raise_()

        if timeout_ms and timeout_ms > 0:
            self._timer.start(int(timeout_ms))
        else:
            self._timer.stop()

    def _on_action_clicked(self):
        cb = self._action_callback
        self.dismiss()
        if callable(cb):
            cb()

    def reposition(self):
        parent = self.parentWidget()
        if parent is None:
            return
        self.adjustSize()
        margin = 20
        max_w = max(220, parent.width() - margin * 2)
        w = min(self.sizeHint().width(), max_w)
        h = self.sizeHint().height()
        self.resize(w, h)
        x = max(margin, parent.width() - w - margin)
        y = max(margin, parent.height() - h - margin)
        self.move(x, y)

    def stop_timer(self):
        if self._timer.isActive():
            self._timer.stop()

    def dismiss(self):
        self.stop_timer()
        self._action_callback = None
        self.hide()


class AdaptiveProfileInfoLabel(QLabel):
    """Адаптивная метка профиля/устройства в баннере: 1 строка → 2 строки → скрытие при нехватке ширины."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._single_line = ""
        self._line1 = ""
        self._line2 = ""

    def set_profile_lines(self, single_line: str, line1: str = "", line2: str = ""):
        self._single_line = str(single_line or "").strip()
        self._line1 = str(line1 or "").strip()
        self._line2 = str(line2 or "").strip()
        self.setToolTip(self._single_line)
        self._update_display()

    def _update_display(self):
        if not self._single_line:
            super().setText("")
            return
        avail = self.width() - 4
        if avail <= 0:
            super().setText(self._single_line)
            return
        fm = QFontMetrics(self.font())
        if fm.horizontalAdvance(self._single_line) <= avail:
            super().setText(self._single_line)
            return
        if self._line1 and self._line2:
            if max(fm.horizontalAdvance(self._line1), fm.horizontalAdvance(self._line2)) <= avail:
                super().setText(f"{self._line1}\n{self._line2}")
                return
        super().setText("")

    def showEvent(self, event):
        super().showEvent(event)
        self._update_display()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._update_display()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange):
            self._update_display()


def _configure_rounded_popup_widget(obj):
    """Настраивает прозрачный frameless-контейнер для скруглённого QMenu или QComboBoxPrivateContainer."""
    if obj is None:
        return
    is_menu = isinstance(obj, QMenu)
    is_combo_popup = (
        not is_menu
        and isinstance(obj, QFrame)
        and obj.metaObject().className() == "QComboBoxPrivateContainer"
    )
    if not (is_menu or is_combo_popup):
        return
    if not obj.isVisible() and not obj.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground):
        obj.setWindowFlags(
            obj.windowFlags()
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.NoDropShadowWindowHint
        )
        obj.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        obj.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
    if is_combo_popup:
        obj.setFrameShape(QFrame.Shape.NoFrame)
        obj.setLineWidth(0)
        obj.setContentsMargins(0, 0, 0, 0)
        obj.setAutoFillBackground(False)
        lay = obj.layout()
        if lay is not None:
            lay.setContentsMargins(0, 0, 0, 0)


class RoundedPopupEventFilter(QObject):
    """Убирает прямоугольные углы системного окна у QComboBox/QMenu и не даёт колёсику/трэкпаду
    переключать значения в QComboBox/QAbstractSpinBox вместо прокрутки страницы."""

    def eventFilter(self, obj, event):
        if event is not None:
            etype = event.type()
            if etype in (QEvent.Type.Polish, QEvent.Type.PolishRequest, QEvent.Type.ShowToParent):
                _configure_rounded_popup_widget(obj)
            elif etype == QEvent.Type.MouseButtonPress and isinstance(obj, QComboBox):
                view = obj.view()
                if view is not None:
                    _configure_rounded_popup_widget(view.window())
            elif etype == QEvent.Type.Wheel and isinstance(obj, (QComboBox, QAbstractSpinBox)):
                event.ignore()
                return True
        return False


def install_rounded_popup_filter(app):
    """Однократно устанавливает RoundedPopupEventFilter на экземпляр QApplication."""
    if app is None:
        return None
    existing = getattr(app, "_rounded_popup_filter", None)
    if existing is not None:
        return existing
    flt = RoundedPopupEventFilter(app)
    app.installEventFilter(flt)
    app._rounded_popup_filter = flt
    for w in app.allWidgets():
        _configure_rounded_popup_widget(w)
    return flt
