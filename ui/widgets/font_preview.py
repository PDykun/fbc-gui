"""Живое превью шрифтов в выпадающих списках: загрузка метаданных шрифта и FontPreviewDelegate."""

from __future__ import annotations

import os

from PyQt6.QtCore import QEvent, QRect, QSize, Qt
from PyQt6.QtGui import QColor, QFont, QFontDatabase, QFontMetrics, QPainter, QPalette, QRawFont
from PyQt6.QtWidgets import QApplication, QStyle, QStyledItemDelegate, QStyleOptionViewItem, QToolTip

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
