"""Единый набор монохромных SVG-иконок с HiDPI-рендерингом и динамической перекраской под палитру темы."""

from __future__ import annotations

from collections import OrderedDict

from PyQt6.QtCore import QByteArray, QRectF, QSize, Qt
from PyQt6.QtGui import QColor, QIcon, QPainter, QPalette, QPixmap
from PyQt6.QtSvg import QSvgRenderer
from PyQt6.QtWidgets import QLabel, QPushButton, QStyleOption, QStyleOptionButton

_SVG_HEADER = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" '
    'fill="none" stroke="currentColor" stroke-width="1.8" '
    'stroke-linecap="round" stroke-linejoin="round">'
)
_SVG_FOOTER = "</svg>"

# Единый монохромный набор векторных иконок (Lucide/Feather-геометрия, одинаковый вид на macOS и Windows)
SVG_ICONS: dict[str, str] = {
    "bolt": (
        '<path d="M13 2L4 14h7l-1 8 9-12h-7l1-8z"/>'
    ),
    "palette": (
        '<path d="M12 3a9 9 0 0 0 0 18h1.5a2.5 2.5 0 0 0 2.5-2.5'
        'c0-.6-.2-1.1-.6-1.5-.4-.4-.6-.9-.6-1.5A2.5 2.5 0 0 1 17.3 13H19'
        'a2 2 0 0 0 2-2 8 8 0 0 0-9-8z"/>'
        '<circle cx="7.8" cy="10.5" r="1.1" fill="currentColor" stroke="none"/>'
        '<circle cx="10.5" cy="7.5" r="1.1" fill="currentColor" stroke="none"/>'
        '<circle cx="14.5" cy="7.5" r="1.1" fill="currentColor" stroke="none"/>'
        '<circle cx="7.5" cy="14.2" r="1.1" fill="currentColor" stroke="none"/>'
    ),
    "sparkles": (
        '<path d="M12 3l1.9 5.1L19 10l-5.1 1.9L12 17l-1.9-5.1L5 10l5.1-1.9L12 3z"/>'
        '<path d="M19 16l.8 2.2L22 19l-2.2.8L19 22l-.8-2.2L16 19l2.2-.8L19 16z"/>'
    ),
    "warning": (
        '<path d="M10.3 3.9L1.8 18.5A2 2 0 0 0 3.5 21.5h17'
        'a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"/>'
        '<line x1="12" y1="9" x2="12" y2="14"/>'
        '<circle cx="12" cy="17.4" r="1.0" fill="currentColor" stroke="none"/>'
    ),
    "undo": (
        '<path d="M9 14L4 9l5-5"/>'
        '<path d="M4 9h10.5a5.5 5.5 0 0 1 0 11H11"/>'
    ),
    "redo": (
        '<path d="M15 14l5-5-5-5"/>'
        '<path d="M20 9H9.5a5.5 5.5 0 0 0 0 11H13"/>'
    ),
    "folder": (
        '<path d="M3 7a2 2 0 0 1 2-2h4.2l2 2.2H19a2 2 0 0 1 2 2v8.8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7z"/>'
    ),
    "gear": (
        '<circle cx="12" cy="12" r="3"/>'
        '<path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06'
        'a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09'
        'a1.65 1.65 0 0 0-1-1.51 1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06'
        'a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09'
        'a1.65 1.65 0 0 0 1.51-1 1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06'
        'a1.65 1.65 0 0 0 1.82.33h.01a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09'
        'a1.65 1.65 0 0 0 1 1.51h.01a1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06'
        'a1.65 1.65 0 0 0-.33 1.82v.01a1.65 1.65 0 0 0 1.51 1H21a2 2 0 1 1 0 4h-.09'
        'a1.65 1.65 0 0 0-1.51 1z"/>'
    ),
    "books": (
        '<path d="M2 5.5A2.5 2.5 0 0 1 4.5 3H10a2.5 2.5 0 0 1 2 2.5V20'
        'a2 2 0 0 0-2-2H4.5A2.5 2.5 0 0 1 2 15.5v-10z"/>'
        '<path d="M22 5.5A2.5 2.5 0 0 0 19.5 3H14a2.5 2.5 0 0 0-2 2.5V20'
        'a2 2 0 0 1 2-2h5.5A2.5 2.5 0 0 0 22 15.5v-10z"/>'
    ),
    "info": (
        '<circle cx="12" cy="12" r="9"/>'
        '<line x1="12" y1="11" x2="12" y2="16.5"/>'
        '<circle cx="12" cy="7.8" r="1.0" fill="currentColor" stroke="none"/>'
    ),
    "check": (
        '<path d="M5 13l4.5 4.5L19 7.5"/>'
    ),
    "close": (
        '<line x1="6" y1="6" x2="18" y2="18"/>'
        '<line x1="18" y1="6" x2="6" y2="18"/>'
    ),
    "error": (
        '<circle cx="12" cy="12" r="9"/>'
        '<line x1="9" y1="9" x2="15" y2="15"/>'
        '<line x1="15" y1="9" x2="9" y2="15"/>'
    ),
    "refresh": (
        '<path d="M21 12a9 9 0 1 1-2.64-6.36"/>'
        '<polyline points="21 3 21 9 15 9"/>'
    ),
    "globe": (
        '<circle cx="12" cy="12" r="9"/>'
        '<line x1="3" y1="12" x2="21" y2="12"/>'
        '<path d="M12 3a14 14 0 0 1 0 18"/>'
        '<path d="M12 3a14 14 0 0 0 0 18"/>'
    ),
    "cloud": (
        '<path d="M17.5 19H9a5 5 0 0 1-.5-9.97A6 6 0 0 1 20 11a4 4 0 0 1-2.5 8z"/>'
    ),
    "litres": (
        '<line x1="3.5" y1="6.5" x2="20.5" y2="6.5"/>'
        '<circle cx="9" cy="6.5" r="2.2" fill="currentColor" stroke="none"/>'
        '<line x1="3.5" y1="12" x2="20.5" y2="12"/>'
        '<circle cx="15.5" cy="12" r="2.2" fill="currentColor" stroke="none"/>'
        '<line x1="3.5" y1="17.5" x2="20.5" y2="17.5"/>'
        '<circle cx="10.5" cy="17.5" r="2.2" fill="currentColor" stroke="none"/>'
    ),
    "author_today": (
        '<path d="M20.24 12.24a6 6 0 0 0-8.49-8.49L5 10.5V19h8.5z"/>'
        '<line x1="16" y1="8" x2="2" y2="22"/>'
        '<line x1="17.5" y1="15" x2="9" y2="15"/>'
    ),
    "download": (
        '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/>'
        '<polyline points="7 10 12 15 17 10"/>'
        '<line x1="12" y1="15" x2="12" y2="3"/>'
    ),
    "plus": (
        '<line x1="12" y1="5" x2="12" y2="19"/>'
        '<line x1="5" y1="12" x2="19" y2="12"/>'
    ),
    "sidebar_collapse": (
        '<rect x="3" y="4" width="18" height="16" rx="2"/>'
        '<line x1="9" y1="4" x2="9" y2="20"/>'
        '<polyline points="15 9 12 12 15 15"/>'
    ),
    "sidebar_expand": (
        '<rect x="3" y="4" width="18" height="16" rx="2"/>'
        '<line x1="9" y1="4" x2="9" y2="20"/>'
        '<polyline points="13 9 16 12 13 15"/>'
    ),
    "trash": (
        '<polyline points="3 6 5 6 21 6"/>'
        '<path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/>'
        '<path d="M10 11v6"/>'
        '<path d="M14 11v6"/>'
        '<path d="M9 6V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2"/>'
    ),
}

# Обратная совместимость: сопоставление устаревших эмодзи/глифов с именами SVG-иконок
EMOJI_TO_ICON_NAME: dict[str, str] = {
    "⚡": "bolt",
    "🎨": "palette",
    "✦": "sparkles",
    "✨": "sparkles",
    "⚠": "warning",
    "↩": "undo",
    "↪": "redo",
    "📂": "folder",
    "⚙": "gear",
    "📚": "books",
    "ℹ": "info",
    "✓": "check",
    "✕": "close",
    "✖": "close",
}

_PIXMAP_CACHE: OrderedDict[tuple[str, int, int, float], QPixmap] = OrderedDict()
_PIXMAP_CACHE_MAX = 256


def resolve_svg_icon_name(name: str | None, default: str = "sparkles") -> str:
    """Преобразует имя иконки или устаревший эмодзи-символ в канонический ключ из SVG_ICONS."""
    raw = str(name or "").strip()
    if raw in SVG_ICONS:
        return raw
    if raw in EMOJI_TO_ICON_NAME:
        return EMOJI_TO_ICON_NAME[raw]
    return default if default in SVG_ICONS else "sparkles"


def build_svg_markup(name: str, color: QColor | str) -> bytes:
    """Собирает валидный SVG-документ с подставленным RGB-цветом (#RRGGBB) вместо currentColor.

    Qt QSvgRenderer поддерживает SVG Tiny 1.2 и игнорирует CSS3 rgba(...) в stroke/fill,
    поэтому альфа-канал применяется отдельно через QPainter.setOpacity() в render_svg_pixmap().
    """
    key = resolve_svg_icon_name(name)
    qcol = color if isinstance(color, QColor) else QColor(str(color))
    if not qcol.isValid():
        qcol = QColor("#E6E8EE")
    color_hex = qcol.name()  # строго #RRGGBB
    body = SVG_ICONS[key]
    svg = f"{_SVG_HEADER}{body}{_SVG_FOOTER}".replace("currentColor", color_hex)
    return svg.encode("utf-8")


def render_svg_pixmap(
    name: str,
    color: QColor | str,
    size: int = 16,
    dpr: float = 2.0,
) -> QPixmap:
    """Рендерит монохромную SVG-иконку в HiDPI QPixmap с кэшированием и поддержкой альфа-канала."""
    key = resolve_svg_icon_name(name)
    qcol = color if isinstance(color, QColor) else QColor(str(color))
    if not qcol.isValid():
        qcol = QColor("#E6E8EE")
    px_size = max(8, int(size or 16))
    eff_dpr = max(1.0, round(float(dpr or 1.0), 2))
    cache_key = (key, qcol.rgba(), px_size, eff_dpr)

    cached = _PIXMAP_CACHE.get(cache_key)
    if cached is not None:
        _PIXMAP_CACHE.move_to_end(cache_key)
        return cached

    phys = max(1, int(round(px_size * eff_dpr)))
    pix = QPixmap(phys, phys)
    pix.setDevicePixelRatio(eff_dpr)
    pix.fill(Qt.GlobalColor.transparent)

    renderer = QSvgRenderer(QByteArray(build_svg_markup(key, qcol)))
    if renderer.isValid():
        painter = QPainter(pix)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        if qcol.alpha() < 255:
            painter.setOpacity(max(0.0, min(1.0, qcol.alpha() / 255.0)))
        renderer.render(painter, QRectF(0.0, 0.0, float(px_size), float(px_size)))
        painter.end()

    _PIXMAP_CACHE[cache_key] = pix
    while len(_PIXMAP_CACHE) > _PIXMAP_CACHE_MAX:
        _PIXMAP_CACHE.popitem(last=False)
    return pix


def render_svg_icon(
    name: str,
    color: QColor | str,
    size: int = 16,
    dpr: float = 2.0,
) -> QIcon:
    """Возвращает QIcon, отрендеренный из монохромного SVG."""
    return QIcon(render_svg_pixmap(name, color, size=size, dpr=dpr))


class SvgIconButton(QPushButton):
    """Кнопка с монохромной SVG-иконкой, перекрашиваемой под QPalette.ButtonText (включая hover/disabled)."""

    def __init__(self, icon_name: str, *, icon_size: int = 16, parent=None):
        super().__init__("", parent)
        self._icon_name = resolve_svg_icon_name(icon_name)
        self._icon_size = max(8, int(icon_size or 16))
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    @property
    def icon_name(self) -> str:
        return self._icon_name

    def set_icon_name(self, icon_name: str) -> None:
        resolved = resolve_svg_icon_name(icon_name)
        if resolved != self._icon_name:
            self._icon_name = resolved
            self.update()

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        opt = QStyleOptionButton()
        self.initStyleOption(opt)
        col = QColor(opt.palette.color(QPalette.ColorRole.ButtonText))
        if not self.isEnabled():
            col.setAlpha(int(col.alpha() * 0.55))

        dpr = float(self.devicePixelRatioF() or 1.0)
        pix = render_svg_pixmap(self._icon_name, col, size=self._icon_size, dpr=dpr)
        if pix.isNull():
            return

        x = int(round((self.width() - self._icon_size) / 2.0))
        y = int(round((self.height() - self._icon_size) / 2.0))
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        painter.drawPixmap(x, y, pix)
        painter.end()


class SvgIconLabel(QLabel):
    """Метка с монохромной SVG-иконкой, перекрашиваемой под QPalette.WindowText / QSS status-токены."""

    def __init__(
        self,
        icon_name: str,
        *,
        icon_size: int = 20,
        color_role: QPalette.ColorRole = QPalette.ColorRole.WindowText,
        parent=None,
    ):
        super().__init__("", parent)
        self._icon_name = resolve_svg_icon_name(icon_name)
        self._icon_size = max(8, int(icon_size or 20))
        self._color_role = color_role
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setFixedSize(self._icon_size + 4, self._icon_size + 4)

    @property
    def icon_name(self) -> str:
        return self._icon_name

    def set_icon_name(self, icon_name: str) -> None:
        resolved = resolve_svg_icon_name(icon_name)
        if resolved != self._icon_name:
            self._icon_name = resolved
            self.update()

    def sizeHint(self) -> QSize:
        return QSize(self._icon_size + 4, self._icon_size + 4)

    def paintEvent(self, event) -> None:
        opt = QStyleOption()
        opt.initFrom(self)
        col = QColor(opt.palette.color(self._color_role))
        if not self.isEnabled():
            col.setAlpha(int(col.alpha() * 0.55))

        dpr = float(self.devicePixelRatioF() or 1.0)
        pix = render_svg_pixmap(self._icon_name, col, size=self._icon_size, dpr=dpr)
        if pix.isNull():
            return

        x = int(round((self.width() - self._icon_size) / 2.0))
        y = int(round((self.height() - self._icon_size) / 2.0))
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        painter.drawPixmap(x, y, pix)
        painter.end()


class SvgTextButton(QPushButton):
    """Кнопка с монохромной SVG-иконкой и опциональной подписью (поддерживает свёрнутый режим пиктограммы)."""

    def __init__(
        self,
        icon_name: str,
        text: str = "",
        *,
        icon_size: int = 16,
        icon_only: bool = False,
        parent=None,
    ):
        super().__init__("" if icon_only else text, parent)
        self._icon_name = resolve_svg_icon_name(icon_name)
        self._icon_size = max(8, int(icon_size or 16))
        self._full_text = str(text or "")
        self._icon_only = bool(icon_only)
        self.setProperty("collapsed", "true" if self._icon_only else "false")
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    @property
    def icon_name(self) -> str:
        return self._icon_name

    def set_icon_name(self, icon_name: str) -> None:
        resolved = resolve_svg_icon_name(icon_name)
        if resolved != self._icon_name:
            self._icon_name = resolved
            self.update()

    def set_label_text(self, text: str) -> None:
        self._full_text = str(text or "")
        if not self._icon_only:
            self.setText(self._full_text)
        self.update()

    def set_icon_only(self, icon_only: bool) -> None:
        self._icon_only = bool(icon_only)
        self.setText("" if self._icon_only else self._full_text)
        self.setProperty("collapsed", "true" if self._icon_only else "false")
        st = self.style()
        if st is not None:
            st.unpolish(self)
            st.polish(self)
        self.update()

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        opt = QStyleOptionButton()
        self.initStyleOption(opt)
        col = QColor(opt.palette.color(QPalette.ColorRole.ButtonText))
        if not self.isEnabled():
            col.setAlpha(int(col.alpha() * 0.55))

        dpr = float(self.devicePixelRatioF() or 1.0)
        pix = render_svg_pixmap(self._icon_name, col, size=self._icon_size, dpr=dpr)
        if pix.isNull():
            return

        if self._icon_only or not self.text():
            x = int(round((self.width() - self._icon_size) / 2.0))
        else:
            x = 10
        y = int(round((self.height() - self._icon_size) / 2.0))
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        painter.drawPixmap(x, y, pix)
        painter.end()
