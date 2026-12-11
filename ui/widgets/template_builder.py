"""FlowLayout и визуальный конструктор шаблонов имени файла/заголовка FilenameTemplateBuilder."""

from __future__ import annotations

from PyQt6.QtCore import QMimeData, QPoint, QPointF, QRect, QRectF, QSize, Qt, pyqtSignal
from PyQt6.QtGui import (
    QColor,
    QDrag,
    QFontMetrics,
    QGuiApplication,
    QPainter,
    QPainterPath,
    QPalette,
    QPen,
    QPixmap,
)
from PyQt6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QPushButton,
    QStyleOptionButton,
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
from ui.svg_icons import SvgIconButton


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

    painter.setPen(
        QPen(QColor("#111827"), 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    )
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
