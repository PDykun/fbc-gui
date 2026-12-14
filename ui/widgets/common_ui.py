"""Общие компоненты UI: карточки секций, FormatComboBox, тосты, адаптивная метка и скруглённые попапы."""

from __future__ import annotations

from PyQt6.QtCore import QEvent, QObject, Qt, QTimer
from PyQt6.QtGui import QFontMetrics, QPainter, QPainterPath, QPalette, QPen
from PyQt6.QtWidgets import (
    QAbstractSpinBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QVBoxLayout,
)

from ui.svg_icons import SvgIconButton, SvgIconLabel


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

    _POPUP_MAX_WIDTH = 480

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("FormatCombo")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumWidth(118)

    def _compute_popup_width(self) -> int:
        view = self.view()
        fm_self = QFontMetrics(self.font())
        fm_view = QFontMetrics(view.font()) if view is not None else fm_self
        max_text_w = 0
        for idx in range(self.count()):
            text = self.itemText(idx)
            if text:
                max_text_w = max(
                    max_text_w,
                    fm_self.horizontalAdvance(text),
                    fm_view.horizontalAdvance(text),
                )
        # Учитываем внутренние отступы списка и элемента, рамку и запас под скроллбар
        extra = 42
        if self.count() > self.maxVisibleItems():
            extra += 16
        needed = max(self.width(), max_text_w + extra)
        return min(needed, self._POPUP_MAX_WIDTH)

    def showPopup(self):
        view = self.view()
        if view is not None:
            view.setTextElideMode(Qt.TextElideMode.ElideRight)
            view.setMinimumWidth(self._compute_popup_width())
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


_CONFIGURING_POPUP_IDS: set[int] = set()


def _configure_rounded_popup_widget(obj):
    """Настраивает прозрачный frameless-контейнер для скруглённого QMenu или QComboBoxPrivateContainer."""
    if obj is None:
        return
    obj_id = id(obj)
    if obj_id in _CONFIGURING_POPUP_IDS:
        return
    is_menu = isinstance(obj, QMenu)
    is_combo_popup = (
        not is_menu
        and isinstance(obj, QFrame)
        and obj.metaObject().className() == "QComboBoxPrivateContainer"
    )
    if not (is_menu or is_combo_popup):
        return
    _CONFIGURING_POPUP_IDS.add(obj_id)
    try:
        if not obj.isVisible():
            if not obj.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground):
                obj.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            if not obj.testAttribute(Qt.WidgetAttribute.WA_NoSystemBackground):
                obj.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
            cur_flags = obj.windowFlags()
            target_flags = (
                cur_flags
                | Qt.WindowType.FramelessWindowHint
                | Qt.WindowType.NoDropShadowWindowHint
            )
            if target_flags != cur_flags:
                obj.setWindowFlags(target_flags)
        if is_combo_popup:
            obj.setFrameShape(QFrame.Shape.NoFrame)
            obj.setLineWidth(0)
            obj.setContentsMargins(0, 0, 0, 0)
            obj.setAutoFillBackground(False)
            lay = obj.layout()
            if lay is not None:
                lay.setContentsMargins(0, 0, 0, 0)
    finally:
        _CONFIGURING_POPUP_IDS.discard(obj_id)


class RoundedPopupEventFilter(QObject):
    """Убирает прямоугольные углы системного окна у QComboBox/QMenu и не даёт колёсику/трэкпаду
    переключать значения в QComboBox/QAbstractSpinBox вместо прокрутки страницы."""

    def eventFilter(self, obj, event):
        if event is not None:
            etype = event.type()
            if etype in (QEvent.Type.Polish, QEvent.Type.PolishRequest):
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
