"""Кнопки навигации, переключатель темы, кнопки с бейджами и PillSelector."""

from __future__ import annotations

import math

from PyQt6.QtCore import QPointF, QRectF, QSize, Qt
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QGuiApplication, QPainter, QPainterPath, QPalette, QPen
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QPushButton, QStyle, QStyleOptionButton, QWidget

from core.i18n import tr
from ui.theme import parse_qcolor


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
            is_act = key == self._mode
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
            is_sel = val == self._current_val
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

    def set_option_visible(self, val, visible: bool):
        btn = self._buttons.get(val)
        if btn is None:
            return
        btn.setVisible(bool(visible))
        if not visible and self._current_val == val:
            fallback = next((k for k, b in self._buttons.items() if k != val and not b.isHidden()), None)
            if fallback is not None:
                self.set(fallback)
