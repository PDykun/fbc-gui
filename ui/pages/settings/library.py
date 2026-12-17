"""Категория «Библиотека»: локальная библиотека INPX, user_state.db и полки."""

import os

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QWidget

from core.config import get_default_library_output_dir
from core.i18n import tr
from ui.pages.settings.common import _is_true, _register_card, _register_row
from ui.theme import PillSelector, create_section_card


def _build_library_toggle_section(win, s_layout):
    title = tr("library.sec_settings")
    card_lib, l_lib = create_section_card(title)
    _register_card(win, card_lib, "library", title)

    win.library_enabled_selector = PillSelector(
        [(tr("settings.opt_off"), "false"), (tr("settings.opt_on"), "true")],
        default=str(win.app_settings.get("library_enabled", "false")),
        callback=win.on_library_enabled_changed,
    )
    _register_row(
        win, card_lib, "library", l_lib,
        tr("library.lbl_enable"),
        tr("library.desc_enable"),
        win.library_enabled_selector,
    )

    lib_cond = lambda: _is_true(win, "library_enabled", "false")  # noqa: E731

    lib_out_widget = QWidget()
    lib_out_layout = QHBoxLayout(lib_out_widget)
    lib_out_layout.setContentsMargins(0, 0, 0, 0)
    lib_out_layout.setSpacing(8)

    lib_out_path = str(win.app_settings.get("library_output_dir") or "").strip() or get_default_library_output_dir()
    win.lbl_library_output_dir = QLabel(lib_out_path)
    win.lbl_library_output_dir.setObjectName("RowDesc")
    win.lbl_library_output_dir.setProperty("mono", True)
    lib_out_layout.addWidget(win.lbl_library_output_dir)

    win.btn_choose_library_output_dir = QPushButton(tr("settings.btn_choose_dir"))
    win.btn_choose_library_output_dir.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_choose_library_output_dir.clicked.connect(win.choose_library_output_dir)
    lib_out_layout.addWidget(win.btn_choose_library_output_dir)

    _register_row(
        win, card_lib, "library", l_lib,
        tr("library.lbl_output_dir"),
        tr("library.desc_output_dir"),
        lib_out_widget,
        cond=lib_cond,
    )

    win.library_metadata_policy_selector = PillSelector(
        [
            (tr("library.meta_policy_library"), "library_priority"),
            (tr("library.meta_policy_fill_missing"), "fill_missing"),
            (tr("library.meta_policy_file"), "file_priority"),
        ],
        default=str(win.app_settings.get("library_metadata_policy", "library_priority")),
        callback=win.on_library_metadata_policy_changed,
    )
    _register_row(
        win, card_lib, "library", l_lib,
        tr("library.lbl_metadata_policy"),
        tr("library.desc_metadata_policy"),
        win.library_metadata_policy_selector,
        cond=lib_cond,
    )

    ustate_widget = QWidget()
    ustate_layout = QHBoxLayout(ustate_widget)
    ustate_layout.setContentsMargins(0, 0, 0, 0)
    ustate_layout.setSpacing(8)

    default_ustate = os.path.join(getattr(win, "base_dir", "."), "user_state.db")
    cur_ustate = str(win.app_settings.get("user_state_db_path") or "").strip() or default_ustate
    win.lbl_user_state_db_path = QLabel(cur_ustate)
    win.lbl_user_state_db_path.setObjectName("RowDesc")
    win.lbl_user_state_db_path.setProperty("mono", True)
    ustate_layout.addWidget(win.lbl_user_state_db_path)

    win.btn_choose_user_state_db = QPushButton(tr("library.btn_choose_db"))
    win.btn_choose_user_state_db.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_choose_user_state_db.clicked.connect(win.choose_user_state_db_clicked)
    ustate_layout.addWidget(win.btn_choose_user_state_db)

    win.btn_default_user_state_db = QPushButton(tr("library.btn_default_db"))
    win.btn_default_user_state_db.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_default_user_state_db.clicked.connect(win.reset_user_state_db_default_clicked)
    ustate_layout.addWidget(win.btn_default_user_state_db)

    _register_row(
        win, card_lib, "library", l_lib,
        tr("library.lbl_user_state_db"),
        tr("library.desc_user_state_db"),
        ustate_widget,
        cond=lib_cond,
    )

    backup_widget = QWidget()
    backup_layout = QHBoxLayout(backup_widget)
    backup_layout.setContentsMargins(0, 0, 0, 0)
    backup_layout.setSpacing(8)

    win.btn_user_state_export_json = QPushButton(tr("library.btn_export_json"))
    win.btn_user_state_export_json.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_user_state_export_json.clicked.connect(win.export_user_state_json_clicked)
    backup_layout.addWidget(win.btn_user_state_export_json)

    win.btn_user_state_import_json = QPushButton(tr("library.btn_import_json"))
    win.btn_user_state_import_json.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_user_state_import_json.clicked.connect(win.import_user_state_json_clicked)
    backup_layout.addWidget(win.btn_user_state_import_json)

    win.btn_user_state_export_csv = QPushButton(tr("library.btn_export_csv"))
    win.btn_user_state_export_csv.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_user_state_export_csv.clicked.connect(win.export_user_state_csv_clicked)
    backup_layout.addWidget(win.btn_user_state_export_csv)

    win.btn_user_state_export_md = QPushButton(tr("library.btn_export_highlights_md"))
    win.btn_user_state_export_md.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_user_state_export_md.clicked.connect(win.export_highlights_markdown_clicked)
    backup_layout.addWidget(win.btn_user_state_export_md)

    _register_row(
        win, card_lib, "library", l_lib,
        tr("library.lbl_user_state_backup"),
        tr("library.desc_user_state_backup"),
        backup_widget,
        cond=lib_cond,
    )

    win.btn_manage_shelves = QPushButton(tr("library.btn_manage_shelves"))
    win.btn_manage_shelves.setObjectName("SecondaryButton")
    win.btn_manage_shelves.setProperty("variant", "secondary")
    win.btn_manage_shelves.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_manage_shelves.clicked.connect(win.manage_shelves_clicked)
    _register_row(
        win, card_lib, "library", l_lib,
        tr("library.lbl_shelves_manage"),
        tr("library.desc_shelves_manage"),
        win.btn_manage_shelves,
        cond=lib_cond,
    )
    s_layout.addWidget(card_lib)
