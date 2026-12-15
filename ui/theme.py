"""Реестр тем оформления, парсинг QSS-токенов/палитр и эффекты подсветки главного окна."""

import json
import os
import re
import subprocess
import sys

from PyQt6.QtCore import QEasingCurve, QPropertyAnimation, Qt
from PyQt6.QtGui import QColor, QFont, QGuiApplication, QPalette, QPixmap
from PyQt6.QtWidgets import (
    QFrame,
    QGraphicsDropShadowEffect,
    QGraphicsOpacityEffect,
    QLabel,
    QPushButton,
)

from core.config import LEGACY_THEME_MAP
from core.i18n import register_theme_families_provider
from core.logger import get_logger

COLOR_HEX_MAP = {
    "red": "#ff3b30", "blue": "#007aff", "purple": "#af52de", "green": "#28cd41",
    "magenta": "#ff2d55", "fuchsia": "#ff2d55", "black": "#000000", "navy": "#000080",
    "darkred": "#8b0000", "dimgray": "#696969"
}

DEFAULT_PALETTES = {
    "dark": {
        "window": "#14161A",
        "text": "#E6E8EE",
        "base": "#20242C",
        "alt_base": "#1A1D23",
        "button": "#272C36",
        "highlight": "#5E9BFF",
        "highlight_text": "#0E1726",
    },
    "light": {
        "window": "#F4F3EF",
        "text": "#1C1F26",
        "base": "#FAF9F6",
        "alt_base": "#ECEAE4",
        "button": "#F2F1EC",
        "highlight": "#2B6BE6",
        "highlight_text": "#FAF9F6",
    },
}

DEFAULT_THEME_TOKENS = {
    "dark": {
        "halo_primary": "rgba(0, 0, 0, 0)",
        "halo_secondary": "rgba(0, 0, 0, 0)",
        "halo_nav": "rgba(0, 0, 0, 0)",
        "halo_pill": "rgba(0, 0, 0, 0)",
        "text_secondary": "#9AA2B1",
        "accent": "#5E9BFF",
        "status_ok": "#4CC38A",
        "status_warn": "#E5B567",
        "status_err": "#E56B6F",
        "row_sel_start": "#233047",
        "row_sel_mid": "#25344E",
        "row_sel_end": "#212E44",
        "row_sel_border": "#5E9BFF",
        "row_sel_halo": "rgba(94, 155, 255, 0)",
        "row_sel_text": "#F2F5FA",
        "row_bg_start": "#1E222A",
        "row_bg_end": "#20242C",
        "row_border": "#2D323E",
        "row_text": "#E6E8EE",
        "row_sep": "rgba(255, 255, 255, 22)",
    },
    "light": {
        "halo_primary": "rgba(0, 0, 0, 0)",
        "halo_secondary": "rgba(0, 0, 0, 0)",
        "halo_nav": "rgba(0, 0, 0, 0)",
        "halo_pill": "rgba(0, 0, 0, 0)",
        "text_secondary": "#5B6270",
        "accent": "#2B6BE6",
        "status_ok": "#1F8A56",
        "status_warn": "#B27316",
        "status_err": "#C93B42",
        "row_sel_start": "#E6EFFD",
        "row_sel_mid": "#EBF2FE",
        "row_sel_end": "#E3ECFC",
        "row_sel_border": "#2B6BE6",
        "row_sel_halo": "rgba(43, 107, 230, 0)",
        "row_sel_text": "#1C1F26",
        "row_bg_start": "#FAF9F6",
        "row_bg_end": "#F5F4F0",
        "row_border": "#DEDCD6",
        "row_text": "#1C1F26",
        "row_sep": "rgba(24, 28, 36, 26)",
    },
}


def parse_qcolor(val_str, fallback="#5E9BFF"):
    if not val_str:
        return QColor(fallback)
    s = val_str.strip()
    m = re.match(r"rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)(?:\s*,\s*([0-9.]+))?\s*\)", s, re.I)
    if m:
        r, g, b = int(m.group(1)), int(m.group(2)), int(m.group(3))
        a_raw = m.group(4)
        if a_raw is None:
            a = 255
        else:
            af = float(a_raw)
            a = int(af * 255) if af <= 1.0 else int(af)
        return QColor(max(0, min(255, r)), max(0, min(255, g)), max(0, min(255, b)), max(0, min(255, a)))
    col = QColor(s)
    return col if col.isValid() else QColor(fallback)


_TEMPLATE_VAR_RE = re.compile(r"\{\{([a-zA-Z0-9_]+)\}\}")


def render_qss_template(template_text: str, tokens: dict) -> str:
    """Подставляет цветовые токены {{key}} в единый шаблон base.qss за один проход."""
    if not template_text or not isinstance(tokens, dict):
        return template_text or ""
    return _TEMPLATE_VAR_RE.sub(lambda m: str(tokens.get(m.group(1), m.group(0))), template_text)


class ExternalThemeRegistry:
    """Управляет загрузкой тем из themes/base.qss + <family>_<mode>.json (с поддержкой кастомных .qss)."""

    def __init__(self, themes_dir="", bundled_dir=""):
        self.themes_dir = themes_dir
        self.bundled_dir = bundled_dir

    def _search_dirs(self):
        dirs = []
        for d in (self.themes_dir, self.bundled_dir):
            if d and os.path.isdir(d) and d not in dirs:
                dirs.append(d)
        fallback_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "themes")
        if os.path.isdir(fallback_dir) and fallback_dir not in dirs:
            dirs.append(fallback_dir)
        return dirs

    def discover_families(self):
        """Находит доступные семейства тем по файлам <family>_{light,dark}.{json,qss}."""
        found = {}
        for d in self._search_dirs():
            try:
                for fname in sorted(os.listdir(d)):
                    low = fname.lower()
                    if low == "base.qss" or not (low.endswith(".json") or low.endswith(".qss")):
                        continue
                    stem = os.path.splitext(low)[0]
                    if stem.endswith("_light"):
                        fam_key = stem[:-6]
                    elif stem.endswith("_dark"):
                        fam_key = stem[:-5]
                    elif stem in ("light", "dark"):
                        fam_key = "modern"
                    else:
                        fam_key = stem
                    if fam_key:
                        found[fam_key] = fam_key.capitalize()
            except Exception as e:
                get_logger("theme").debug("Ошибка сканирования каталога тем %s: %s", d, e)
        ordered = []
        for std in ("golden", "modern"):
            if std in found:
                ordered.append(found.pop(std))
            else:
                ordered.append(std.capitalize())
        for k in sorted(found.keys()):
            ordered.append(found[k])
        return ordered

    def _resolve_base_qss_path(self):
        for d in self._search_dirs():
            p = os.path.join(d, "base.qss")
            if os.path.isfile(p):
                return p
        return ""

    def resolve_token_json_path(self, family, mode):
        """Возвращает путь к JSON-файлу токенов темы (<family>_<mode>.json)."""
        fam_slug = (family or "Modern").strip().lower()
        mode_slug = "light" if (mode or "").strip().lower() == "light" else "dark"
        candidates = [f"{fam_slug}_{mode_slug}.json", f"{fam_slug}.json"]
        for d in self._search_dirs():
            for cand in candidates:
                p = os.path.join(d, cand)
                if os.path.isfile(p):
                    return p
        return ""

    def load_qss(self, family, mode):
        fam_slug = (family or "Modern").strip().lower()
        mode_slug = "light" if (mode or "").strip().lower() == "light" else "dark"
        json_candidates = (f"{fam_slug}_{mode_slug}.json", f"{fam_slug}.json")
        qss_candidates = [f"{fam_slug}_{mode_slug}.qss", f"{fam_slug}.qss"]
        if fam_slug == "modern":
            qss_candidates.append(f"{mode_slug}.qss")

        # В каждом каталоге приоритет у шаблона base.qss + <family>_<mode>.json,
        # чтобы оставшиеся от старых версий modern_light.qss и т.п. не перекрывали обновлённые темы.
        # Пользовательские кастомные .qss (без соответствующего .json) продолжают работать.
        for d in self._search_dirs():
            base_path = os.path.join(d, "base.qss")
            if os.path.isfile(base_path):
                for cand in json_candidates:
                    json_path = os.path.join(d, cand)
                    if os.path.isfile(json_path):
                        try:
                            with open(json_path, encoding="utf-8") as f_tok:
                                tokens = json.load(f_tok)
                            with open(base_path, encoding="utf-8") as f_base:
                                template = f_base.read()
                            return render_qss_template(template, tokens)
                        except Exception as e:
                            get_logger("theme").warning("Ошибка сборки темы %s (%s): %s", json_path, base_path, e)
                            return ""

            for cand in qss_candidates:
                qss_path = os.path.join(d, cand)
                if os.path.isfile(qss_path):
                    try:
                        with open(qss_path, encoding="utf-8") as f:
                            return f.read()
                    except Exception as e:
                        get_logger("theme").warning("Ошибка чтения файла темы %s: %s", qss_path, e)
                        return ""

        # Резервный вариант: .json в одном каталоге (например, пользовательском), base.qss — в другом (bundled)
        json_path = self.resolve_token_json_path(family, mode)
        base_path = self._resolve_base_qss_path()
        if json_path and base_path:
            try:
                with open(json_path, encoding="utf-8") as f_tok:
                    tokens = json.load(f_tok)
                with open(base_path, encoding="utf-8") as f_base:
                    template = f_base.read()
                return render_qss_template(template, tokens)
            except Exception as e:
                get_logger("theme").warning("Ошибка сборки темы %s (%s): %s", json_path, base_path, e)
        return ""


THEME_REGISTRY = ExternalThemeRegistry()
register_theme_families_provider(lambda: THEME_REGISTRY.discover_families())


def init_themes(themes_dir, bundled_dir=""):
    THEME_REGISTRY.themes_dir = themes_dir
    THEME_REGISTRY.bundled_dir = bundled_dir


def apply_base_app_font(app):
    """Устанавливает единый системный шрифт (13px, Regular 400) для чёткой читаемости на всех экранах."""
    if app is None:
        return
    try:
        if sys.platform == "darwin":
            font = QFont(".AppleSystemUIFont")
        else:
            font = QFont(app.font())
            if sys.platform == "win32":
                font.setFamily("Segoe UI")
        font.setPixelSize(13)
        font.setWeight(QFont.Weight.Normal)
        app.setFont(font)
    except Exception as e:
        get_logger("theme").debug("Не удалось применить базовый шрифт приложения: %s", e)


def detect_system_dark_mode():
    """Определяет, включена ли в ОС темная тема оформления."""
    if sys.platform == "darwin":
        try:
            res = subprocess.run(
                ["defaults", "read", "-g", "AppleInterfaceStyle"],
                capture_output=True, text=True, timeout=1
            )
            return res.returncode == 0 and "dark" in res.stdout.strip().lower()
        except Exception as e:
            get_logger("theme").debug("Не удалось определить AppleInterfaceStyle: %s", e)
    try:
        hints = QGuiApplication.styleHints()
        if hints and hasattr(hints, "colorScheme"):
            scheme = hints.colorScheme()
            if scheme == Qt.ColorScheme.Dark:
                return True
            if scheme == Qt.ColorScheme.Light:
                return False
    except Exception as e:
        get_logger("theme").debug("Не удалось определить системную схему Qt: %s", e)
    return True


def resolve_theme_family_and_mode(theme_setting, theme_family="Modern", theme_mode="auto"):
    """
    Возвращает кортеж (family, effective_mode):
    - family: 'Modern' или 'Golden' (либо пользовательская тема из папки themes)
    - effective_mode: 'dark' или 'light'
    """
    mapped = LEGACY_THEME_MAP.get(theme_setting, theme_setting)
    families = THEME_REGISTRY.discover_families()
    fam_lookup = {f.lower(): f for f in families}

    if mapped and mapped.lower() in fam_lookup:
        family = fam_lookup[mapped.lower()]
    elif theme_family and theme_family.lower() in fam_lookup:
        family = fam_lookup[theme_family.lower()]
    else:
        family = "Modern"

    if mapped == "Auto" or (theme_mode or "auto").lower() == "auto":
        eff_mode = "dark" if detect_system_dark_mode() else "light"
    else:
        eff_mode = "light" if str(theme_mode).lower() == "light" else "dark"

    return family, eff_mode


def parse_palette_from_qss(qss_text, mode="dark"):
    """Извлекает базовые цвета палитры Qt из метаданных внешнего QSS-файла."""
    colors = dict(DEFAULT_PALETTES.get(mode, DEFAULT_PALETTES["dark"]))
    if not qss_text:
        return colors

    meta_map = {
        "palette-window": "window",
        "palette-text": "text",
        "palette-base": "base",
        "palette-alt-base": "alt_base",
        "palette-button": "button",
        "palette-highlight": "highlight",
        "palette-highlight-text": "highlight_text",
    }
    for tag, key in meta_map.items():
        m = re.search(rf"@{re.escape(tag)}\s*:\s*(#[0-9a-fA-F]{{3,8}})", qss_text)
        if m:
            colors[key] = m.group(1)

    return colors


def parse_theme_tokens_from_qss(qss_text, mode="dark"):
    """Извлекает токены гало-подсветки и скруглённых строк таблицы из метаданных QSS."""
    tokens = dict(DEFAULT_THEME_TOKENS.get(mode, DEFAULT_THEME_TOKENS["dark"]))
    if not qss_text:
        return tokens

    tag_map = {
        "halo-primary": "halo_primary",
        "halo-secondary": "halo_secondary",
        "halo-nav": "halo_nav",
        "halo-pill": "halo_pill",
        "text-secondary": "text_secondary",
        "accent": "accent",
        "status-ok": "status_ok",
        "status-warn": "status_warn",
        "status-err": "status_err",
        "row-sel-start": "row_sel_start",
        "row-sel-mid": "row_sel_mid",
        "row-sel-end": "row_sel_end",
        "row-sel-border": "row_sel_border",
        "row-sel-halo": "row_sel_halo",
        "row-sel-text": "row_sel_text",
        "row-bg-start": "row_bg_start",
        "row-bg-end": "row_bg_end",
        "row-border": "row_border",
        "row-text": "row_text",
        "row-sep": "row_sep",
    }
    for tag, key in tag_map.items():
        m = re.search(rf"@{re.escape(tag)}\s*:\s*([^\n\*]+)", qss_text)
        if m:
            tokens[key] = m.group(1).strip()
    return tokens


def build_qpalette_from_qss(qss_text, mode="dark"):
    c = parse_palette_from_qss(qss_text, mode)
    pal = QPalette()
    pal.setColor(QPalette.ColorRole.Window, QColor(c["window"]))
    pal.setColor(QPalette.ColorRole.WindowText, QColor(c["text"]))
    pal.setColor(QPalette.ColorRole.Base, QColor(c["base"]))
    pal.setColor(QPalette.ColorRole.AlternateBase, QColor(c["alt_base"]))
    pal.setColor(QPalette.ColorRole.ToolTipBase, QColor(c["alt_base"]))
    pal.setColor(QPalette.ColorRole.ToolTipText, QColor(c["text"]))
    pal.setColor(QPalette.ColorRole.Text, QColor(c["text"]))
    pal.setColor(QPalette.ColorRole.Button, QColor(c["button"]))
    pal.setColor(QPalette.ColorRole.ButtonText, QColor(c["text"]))
    pal.setColor(QPalette.ColorRole.Highlight, QColor(c["highlight"]))
    pal.setColor(QPalette.ColorRole.HighlightedText, QColor(c["highlight_text"]))
    return pal


def build_theme_qss(theme_setting, theme_family="Modern", theme_mode="auto"):
    """Загружает QSS-стили из внешнего файла темы в папке themes/."""
    family, eff_mode = resolve_theme_family_and_mode(theme_setting, theme_family, theme_mode)
    return THEME_REGISTRY.load_qss(family, eff_mode)


def _apply_halo_effect(widget, qcolor, blur_radius=20):
    if widget is None:
        return
    if qcolor is None or not qcolor.isValid() or qcolor.alpha() == 0:
        widget.setGraphicsEffect(None)
        return
    eff = QGraphicsDropShadowEffect(widget)
    eff.setOffset(0, 0)
    eff.setBlurRadius(blur_radius)
    eff.setColor(qcolor)
    widget.setGraphicsEffect(eff)


def _has_visible_halo(*colors):
    return any(c is not None and c.isValid() and c.alpha() > 0 for c in colors)


def refresh_widget_halos(window, qss_text="", mode="dark", *, force_clear=False):
    """Обновляет гало-подсветку (свечение) вокруг кнопок и переключателей главного окна."""
    if window is None:
        return
    tokens = parse_theme_tokens_from_qss(qss_text, mode)
    c_primary = parse_qcolor(tokens["halo_primary"])
    c_secondary = parse_qcolor(tokens["halo_secondary"])
    c_nav = parse_qcolor(tokens["halo_nav"])
    c_pill = parse_qcolor(tokens["halo_pill"])

    for delegate_attr, table_attr in (
        ("table_row_delegate", "table"),
        ("watch_table_row_delegate", "watch_table"),
        ("reader_table_row_delegate", "reader_table"),
    ):
        delegate = getattr(window, delegate_attr, None)
        if delegate is not None:
            delegate.set_tokens(tokens)
            tbl = getattr(window, table_attr, None)
            if tbl is not None:
                tbl.viewport().update()

    has_halo = _has_visible_halo(c_primary, c_secondary, c_nav, c_pill)
    was_active = bool(getattr(window, "_halos_active", False))
    if not has_halo and not was_active and not force_clear:
        window._halos_active = False
        return

    for btn in window.findChildren(QPushButton):
        obj_name = btn.objectName()
        variant = btn.property("variant")
        is_nav = bool(btn.property("nav"))
        is_pill = bool(btn.property("pill"))

        if obj_name == "NavPillActive" or (is_nav and bool(btn.property("active"))):
            _apply_halo_effect(btn, c_nav, blur_radius=20)
        elif obj_name == "NavPill" or is_nav:
            btn.setGraphicsEffect(None)
        elif obj_name == "AccentButton" or variant == "primary":
            _apply_halo_effect(btn, c_primary, blur_radius=24)
        elif obj_name == "SecondaryButton" or variant == "secondary":
            _apply_halo_effect(btn, c_secondary, blur_radius=22)
        elif obj_name == "OptionPillActive" or (is_pill and btn.isChecked()):
            _apply_halo_effect(btn, c_pill, blur_radius=16)
        elif obj_name == "OptionPill" or is_pill:
            btn.setGraphicsEffect(None)
        elif obj_name in ("ThemeAutoBtn", "ThemeLightBtn", "ThemeDarkBtn"):
            if bool(btn.property("active")):
                _apply_halo_effect(btn, c_pill, blur_radius=14)
            else:
                btn.setGraphicsEffect(None)

    for frame in window.findChildren(QFrame):
        fname = frame.objectName()
        if fname == "TokenPreviewCard":
            _apply_halo_effect(frame, c_pill, blur_radius=18)
        elif fname == "TokenTagChip":
            _apply_halo_effect(frame, c_pill, blur_radius=10)

    window._halos_active = has_halo


def stop_window_crossfade(window):
    """Останавливает и безопасно освобождает текущую анимацию кроссфейда окна."""
    if window is None:
        return
    anim = getattr(window, "_fade_anim", None)
    if anim is not None:
        window._fade_anim = None
        try:
            anim.stop()
        except RuntimeError:
            pass
        try:
            anim.deleteLater()
        except RuntimeError:
            pass
    overlay = getattr(window, "_fade_overlay", None)
    if overlay is not None:
        window._fade_overlay = None
        try:
            overlay.setGraphicsEffect(None)
        except RuntimeError:
            pass
        try:
            overlay.hide()
            overlay.setParent(None)
            overlay.deleteLater()
        except RuntimeError:
            pass


def start_window_crossfade(window):
    """Плавно растворяет снимок предыдущей темы поверх нового оформления."""
    if window is None or not window.isVisible():
        return
    if QGuiApplication.platformName() == "offscreen":
        stop_window_crossfade(window)
        return
    stop_window_crossfade(window)
    try:
        pixmap: QPixmap = window.grab()
        overlay = QLabel(window)
        overlay.setPixmap(pixmap)
        overlay.setGeometry(0, 0, window.width(), window.height())
        overlay.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

        effect = QGraphicsOpacityEffect(overlay)
        effect.setOpacity(1.0)
        overlay.setGraphicsEffect(effect)
        overlay.show()
        overlay.raise_()

        anim = QPropertyAnimation(effect, b"opacity", overlay)
        anim.setDuration(200)
        anim.setStartValue(1.0)
        anim.setEndValue(0.0)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.finished.connect(lambda w=window: stop_window_crossfade(w))
        anim.start()

        window._fade_overlay = overlay
        window._fade_anim = anim
    except Exception as e:
        stop_window_crossfade(window)
        get_logger("theme").debug("Анимация смены темы пропущена: %s", e)


# Реэкспорт SVG-иконок и переиспользуемых виджетов для обратной совместимости импортов из ui.theme
from ui.svg_icons import (  # noqa: E402, F401
    EMOJI_TO_ICON_NAME,
    SVG_ICONS,
    SvgIconButton,
    SvgIconLabel,
    render_svg_icon,
    render_svg_pixmap,
    resolve_svg_icon_name,
)
from ui.widgets import (  # noqa: E402, F401
    AboutIconButton,
    AdaptiveProfileInfoLabel,
    BadgeButton,
    ColorPickerWidget,
    FilenameTemplateBuilder,
    FlowLayout,
    FontPreviewDelegate,
    FormatComboBox,
    NavTabButton,
    PillSelector,
    RoundedPopupEventFilter,
    RoundedRowDelegate,
    ThemeModeButton,
    ThemeToggleWidget,
    ToastNotification,
    _ActiveTagChip,
    _DragGripDots,
    _make_closed_hand_cursor_pixmap,
    _make_rounded_drag_pixmap,
    _PaletteTagButton,
    _PreviewBookFileIcon,
    _ResetIconButton,
    _SeparatorChip,
    _start_chip_drag,
    _TokenDropArea,
    add_setting_row,
    build_preview_qfont,
    create_section_card,
    install_rounded_popup_filter,
    load_font_preview_info,
)
