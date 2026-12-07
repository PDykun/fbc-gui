"""Модульная страница настроек FBC GUI (разбита по категориям)."""

from PyQt6.QtCore import QObject, Qt
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from core.i18n import tr
from ui.pages.settings.ai import _build_ai_section
from ui.pages.settings.automation import (
    _build_metadata_lookup_section,
    _build_watch_folder_section,
)
from ui.pages.settings.common import (
    SETTINGS_CATEGORIES,
    apply_settings_filter_and_visibility,
)
from ui.pages.settings.delivery import (
    _build_device_sync_section,
    _build_email_section,
    _build_lan_server_section,
)
from ui.pages.settings.format_text import (
    _build_adv_convert_section,
    _build_format_section,
    _build_title_pagemap_section,
    _build_toc_structure_section,
    _build_typography_section,
)
from ui.pages.settings.general import (
    _build_appearance_section,
    _build_presets_section,
    _build_save_section,
)
from ui.pages.settings.images import _build_images_section
from ui.pages.settings.library import _build_library_toggle_section
from ui.theme import NavTabButton

__all__ = [
    "SETTINGS_CATEGORIES",
    "apply_settings_filter_and_visibility",
    "build_settings_page",
]

def build_settings_page(win, parent):
    win._settings_cards = []
    win._settings_rows = []
    win._settings_sub_conditions = []
    if not getattr(win, "_settings_active_category", None):
        win._settings_active_category = "general"

    root_layout = QHBoxLayout(parent)
    root_layout.setContentsMargins(0, 0, 0, 0)
    root_layout.setSpacing(16)

    # Левая боковая панель категорий + живой поиск
    sidebar = QFrame()
    sidebar.setObjectName("SectionCard")
    sidebar.setFixedWidth(232)
    sb_layout = QVBoxLayout(sidebar)
    sb_layout.setContentsMargins(12, 14, 12, 14)
    sb_layout.setSpacing(6)

    win.settings_search_edit = QLineEdit()
    win.settings_search_edit.setPlaceholderText(tr("settings.ph_search"))
    win.settings_search_edit.setClearButtonEnabled(True)
    if isinstance(win, QObject):
        win.settings_search_edit.installEventFilter(win)
    win.settings_search_edit.textChanged.connect(
        lambda text: win.on_settings_search_changed(text)
        if hasattr(win, "on_settings_search_changed")
        else apply_settings_filter_and_visibility(win, reset_scroll=True)
    )
    sb_layout.addWidget(win.settings_search_edit)
    sb_layout.addSpacing(6)

    win.settings_cat_buttons = {}
    for cat_key, i18n_key in SETTINGS_CATEGORIES:
        btn = NavTabButton(tr(i18n_key))
        btn.setProperty("nav", True)
        btn.setProperty("sidebar", True)
        btn.setProperty("active", cat_key == win._settings_active_category)
        btn.setObjectName("NavPillActive" if cat_key == win._settings_active_category else "NavPill")
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.clicked.connect(
            lambda checked=False, k=cat_key: win.select_settings_category(k)
            if hasattr(win, "select_settings_category")
            else _fallback_select_category(win, k)
        )
        sb_layout.addWidget(btn)
        win.settings_cat_buttons[cat_key] = btn

    sb_layout.addStretch(1)
    root_layout.addWidget(sidebar, 0)

    # Правая область содержимого
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    win.settings_scroll = scroll

    scroll_content = QWidget()
    scroll_content.setObjectName("ScrollContent")
    scroll_content.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
    s_layout = QVBoxLayout(scroll_content)
    s_layout.setContentsMargins(0, 0, 8, 0)
    s_layout.setSpacing(16)

    win.lbl_settings_search_empty = QLabel(tr("settings.search_empty"))
    win.lbl_settings_search_empty.setObjectName("RowDesc")
    win.lbl_settings_search_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
    win.lbl_settings_search_empty.setContentsMargins(16, 40, 16, 40)
    win.lbl_settings_search_empty.setVisible(False)
    s_layout.addWidget(win.lbl_settings_search_empty)

    # Основные
    _build_appearance_section(win, s_layout)
    _build_presets_section(win, s_layout)
    _build_save_section(win, s_layout)

    # Профиль и формат
    _build_format_section(win, s_layout)
    _build_adv_convert_section(win, s_layout)

    # Текст и структура
    _build_typography_section(win, s_layout)
    _build_toc_structure_section(win, s_layout)
    _build_title_pagemap_section(win, s_layout)

    # Изображения и обложки
    _build_images_section(win, s_layout)

    # Доставка
    _build_device_sync_section(win, s_layout)
    _build_lan_server_section(win, s_layout)
    _build_email_section(win, s_layout)

    # Автоконвертация и поиск
    _build_watch_folder_section(win, s_layout)
    _build_metadata_lookup_section(win, s_layout)

    # Библиотека
    _build_library_toggle_section(win, s_layout)

    # AI и плагины
    _build_ai_section(win, s_layout)

    s_layout.addStretch()
    scroll.setWidget(scroll_content)
    root_layout.addWidget(scroll, 1)

    apply_settings_filter_and_visibility(win, reset_scroll=False)

def _fallback_select_category(win, cat_key):
    win._settings_active_category = cat_key
    if hasattr(win, "settings_search_edit") and win.settings_search_edit.text():
        win.settings_search_edit.blockSignals(True)
        win.settings_search_edit.clear()
        win.settings_search_edit.blockSignals(False)
    apply_settings_filter_and_visibility(win, reset_scroll=True)
