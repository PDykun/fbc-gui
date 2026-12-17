"""Категория «Основные»: внешний вид, язык, пресеты и сохранение файлов."""

import os

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QMenu, QPushButton, QWidget

from core.config import UI_MODE_BASIC, UI_MODE_STUDIO, normalize_ui_mode
from core.i18n import LOCALE, get_theme_choices, tr
from ui.pages.settings.common import _register_card, _register_row
from ui.theme import FormatComboBox, PillSelector, create_section_card


def _build_appearance_section(win, s_layout):
    title = tr("settings.sec_appearance")
    card_theme, l_theme = create_section_card(title)
    _register_card(win, card_theme, "general", title)

    win.ui_mode_selector = PillSelector(
        [
            (tr("settings.opt_ui_mode_basic"), UI_MODE_BASIC),
            (tr("settings.opt_ui_mode_studio"), UI_MODE_STUDIO),
        ],
        default=normalize_ui_mode(win.app_settings.get("ui_mode"), default=UI_MODE_STUDIO),
        callback=lambda val: win.apply_ui_mode(val, save=True, notify_watch=True),
    )
    _register_row(
        win, card_theme, "general", l_theme,
        tr("settings.lbl_ui_mode"),
        tr("settings.desc_ui_mode"),
        win.ui_mode_selector,
    )

    win.theme_selector = PillSelector(
        get_theme_choices(),
        default=win.app_settings.get("theme", "Modern"),
        callback=win.apply_theme,
    )
    _register_row(
        win, card_theme, "general", l_theme,
        tr("settings.lbl_theme"),
        tr("settings.desc_theme"),
        win.theme_selector,
    )

    win.lang_selector = PillSelector(
        LOCALE.discover_locales(),
        default=win.app_settings.get("language", LOCALE.lang_code),
        callback=win.apply_language,
    )
    _register_row(
        win, card_theme, "general", l_theme,
        tr("settings.lbl_language"),
        tr("settings.desc_language"),
        win.lang_selector,
    )

    win.btn_run_setup_wizard = QPushButton(tr("settings.btn_run_wizard"))
    win.btn_run_setup_wizard.setObjectName("SecondaryButton")
    win.btn_run_setup_wizard.setProperty("variant", "secondary")
    win.btn_run_setup_wizard.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_run_setup_wizard.clicked.connect(lambda: win.open_first_run_wizard(is_first_run=False))
    _register_row(
        win, card_theme, "general", l_theme,
        tr("settings.lbl_setup_wizard"),
        tr("settings.desc_setup_wizard"),
        win.btn_run_setup_wizard,
    )
    s_layout.addWidget(card_theme)

def _build_presets_section(win, s_layout):
    title = tr("settings.sec_presets")
    card_presets, l_presets = create_section_card(title)
    _register_card(win, card_presets, "general", title)

    preset_ctrl = QWidget()
    preset_ctrl_layout = QHBoxLayout(preset_ctrl)
    preset_ctrl_layout.setContentsMargins(0, 0, 0, 0)
    preset_ctrl_layout.setSpacing(8)

    win.user_preset_combo = FormatComboBox()
    win.user_preset_combo.setMinimumWidth(220)
    preset_ctrl_layout.addWidget(win.user_preset_combo)

    win.btn_preset_apply = QPushButton(tr("settings.btn_preset_apply"))
    win.btn_preset_apply.setObjectName("AccentButton")
    win.btn_preset_apply.setProperty("variant", "primary")
    win.btn_preset_apply.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_preset_apply.clicked.connect(win.apply_user_preset_clicked)
    preset_ctrl_layout.addWidget(win.btn_preset_apply)

    win.btn_preset_save = QPushButton(tr("settings.btn_preset_save"))
    win.btn_preset_save.setObjectName("SecondaryButton")
    win.btn_preset_save.setProperty("variant", "secondary")
    win.btn_preset_save.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_preset_save.clicked.connect(win.save_user_preset_clicked)
    preset_ctrl_layout.addWidget(win.btn_preset_save)

    win.preset_more_menu = QMenu(preset_ctrl)
    win.btn_preset_delete = win.preset_more_menu.addAction(tr("settings.btn_preset_delete"))
    win.btn_preset_delete.triggered.connect(win.delete_user_preset_clicked)

    win.btn_preset_restore = win.preset_more_menu.addAction(tr("settings.btn_preset_restore"))
    win.btn_preset_restore.triggered.connect(win.restore_user_preset_clicked)

    win.preset_more_menu.addSeparator()

    win.btn_preset_export = win.preset_more_menu.addAction(tr("settings.btn_preset_export"))
    win.btn_preset_export.triggered.connect(win.export_user_preset_clicked)

    win.btn_preset_import = win.preset_more_menu.addAction(tr("settings.btn_preset_import"))
    win.btn_preset_import.triggered.connect(win.import_user_preset_clicked)

    win.btn_preset_more = QPushButton("⋯")
    win.btn_preset_more.setFixedWidth(36)
    win.btn_preset_more.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_preset_more.setToolTip(tr("settings.btn_preset_more_tip"))
    win.btn_preset_more.clicked.connect(
        lambda: win.preset_more_menu.exec(
            win.btn_preset_more.mapToGlobal(win.btn_preset_more.rect().bottomLeft())
        )
    )
    preset_ctrl_layout.addWidget(win.btn_preset_more)

    _register_row(
        win, card_presets, "general", l_presets,
        tr("settings.lbl_user_preset"),
        tr("settings.desc_user_preset"),
        preset_ctrl,
    )
    s_layout.addWidget(card_presets)
    if hasattr(win, "_update_preset_buttons_state"):
        win.user_preset_combo.currentIndexChanged.connect(lambda _idx: win._update_preset_buttons_state())
    if hasattr(win, "on_user_preset_activated"):
        win.user_preset_combo.activated.connect(win.on_user_preset_activated)
    if hasattr(win, "refresh_user_presets_combo"):
        win.refresh_user_presets_combo()

def _build_save_section(win, s_layout):
    title = tr("settings.sec_save")
    card_save, l_save = create_section_card(title)
    _register_card(win, card_save, "general", title)

    save_options = [
        (tr("settings.opt_save_source"), "source"),
        (tr("settings.opt_save_custom"), "custom"),
    ]
    win.save_mode_selector = PillSelector(
        save_options,
        default=win.app_settings.get("save_mode", "source"),
        callback=win.on_save_mode_changed,
    )
    _register_row(
        win, card_save, "general", l_save,
        tr("settings.lbl_save_mode"),
        tr("settings.desc_save_mode"),
        win.save_mode_selector,
    )

    dir_widget = QWidget()
    dir_layout = QHBoxLayout(dir_widget)
    dir_layout.setContentsMargins(0, 0, 0, 0)
    dir_layout.setSpacing(8)

    win.lbl_custom_dir = QLabel(win.app_settings.get("custom_output_dir", os.path.expanduser("~")))
    win.lbl_custom_dir.setObjectName("RowDesc")
    win.lbl_custom_dir.setProperty("mono", True)
    dir_layout.addWidget(win.lbl_custom_dir)

    win.btn_choose_dir = QPushButton(tr("settings.btn_choose_dir"))
    win.btn_choose_dir.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_choose_dir.clicked.connect(win.choose_custom_output_dir)
    win.btn_choose_dir.setEnabled(win.app_settings.get("save_mode") == "custom")
    dir_layout.addWidget(win.btn_choose_dir)

    _register_row(
        win, card_save, "general", l_save,
        tr("settings.lbl_custom_dir"),
        tr("settings.desc_custom_dir"),
        dir_widget,
        cond=lambda: win.app_settings.get("save_mode", "source") == "custom",
    )
    s_layout.addWidget(card_save)
