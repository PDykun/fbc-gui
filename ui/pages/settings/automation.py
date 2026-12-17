"""Категория «Автоконвертация и поиск»: трей, Watch Folders и поиск метаданных."""

import sys

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QWidget,
)

from core.autostart import is_autostart_supported
from core.config import is_secure_password_storage_available
from core.i18n import tr
from core.metadata_lookup import DEFAULT_PROVIDER_ORDER, PROVIDER_LABELS
from ui.pages.settings.common import (
    _active_metadata_providers,
    _is_true,
    _register_card,
    _register_row,
)
from ui.theme import PillSelector, RoundedRowDelegate, create_section_card


def _build_watch_folder_section(win, s_layout):
    title = tr("watch.sec_watch_tray")
    card_watch, l_watch = create_section_card(title)
    _register_card(win, card_watch, "automation", title, studio_only=True)

    win.tray_enabled_selector = PillSelector(
        [(tr("settings.opt_off"), "false"), (tr("settings.opt_on"), "true")],
        default=str(win.app_settings.get("tray_enabled", "false")),
        callback=win.on_tray_enabled_changed,
    )
    _register_row(
        win, card_watch, "automation", l_watch,
        tr("watch.lbl_tray_enabled"),
        tr("watch.desc_tray_enabled"),
        win.tray_enabled_selector,
    )

    tray_cond = lambda: _is_true(win, "tray_enabled", "false")  # noqa: E731

    win.tray_minimize_selector = PillSelector(
        [(tr("settings.opt_off"), "false"), (tr("settings.opt_on"), "true")],
        default=str(win.app_settings.get("tray_minimize_on_close", "false")),
        callback=win.on_tray_minimize_on_close_changed,
    )
    _register_row(
        win, card_watch, "automation", l_watch,
        tr("watch.lbl_tray_minimize"),
        tr("watch.desc_tray_minimize"),
        win.tray_minimize_selector,
        cond=tray_cond,
    )

    if sys.platform == "darwin":
        win.tray_hide_dock_selector = PillSelector(
            [(tr("settings.opt_off"), "false"), (tr("settings.opt_on"), "true")],
            default=str(win.app_settings.get("tray_hide_dock_macos", "false")),
            callback=win.on_tray_hide_dock_changed,
        )
        _register_row(
            win, card_watch, "automation", l_watch,
            tr("watch.lbl_hide_dock"),
            tr("watch.desc_hide_dock"),
            win.tray_hide_dock_selector,
            cond=tray_cond,
        )

    if is_autostart_supported():
        win.autostart_selector = PillSelector(
            [(tr("settings.opt_off"), "false"), (tr("settings.opt_on"), "true")],
            default=str(win.app_settings.get("autostart_enabled", "false")),
            callback=win.on_autostart_changed,
        )
        _register_row(
            win, card_watch, "automation", l_watch,
            tr("watch.lbl_autostart"),
            tr("watch.desc_autostart"),
            win.autostart_selector,
            cond=tray_cond,
        )

    win.watch_notify_selector = PillSelector(
        [(tr("settings.opt_off"), "false"), (tr("settings.opt_on"), "true")],
        default=str(win.app_settings.get("watch_notifications_enabled", "true")),
        callback=win.on_watch_notifications_changed,
    )
    _register_row(
        win, card_watch, "automation", l_watch,
        tr("watch.lbl_notifications"),
        tr("watch.desc_notifications"),
        win.watch_notify_selector,
    )

    watch_btn_row = QWidget()
    watch_btn_lay = QHBoxLayout(watch_btn_row)
    watch_btn_lay.setContentsMargins(0, 0, 0, 0)
    watch_btn_lay.setSpacing(8)

    win.btn_watch_add = QPushButton(tr("watch.btn_add"))
    win.btn_watch_add.setObjectName("AccentButton")
    win.btn_watch_add.setProperty("variant", "primary")
    win.btn_watch_add.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_watch_add.clicked.connect(win.add_watch_folder_clicked)
    watch_btn_lay.addWidget(win.btn_watch_add)

    win.btn_watch_edit = QPushButton(tr("watch.btn_edit"))
    win.btn_watch_edit.setObjectName("SecondaryButton")
    win.btn_watch_edit.setProperty("variant", "secondary")
    win.btn_watch_edit.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_watch_edit.clicked.connect(win.edit_watch_folder_clicked)
    watch_btn_lay.addWidget(win.btn_watch_edit)

    win.btn_watch_delete = QPushButton(tr("watch.btn_delete"))
    win.btn_watch_delete.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_watch_delete.clicked.connect(win.delete_watch_folder_clicked)
    watch_btn_lay.addWidget(win.btn_watch_delete)

    win.watch_table = QTableWidget(0, 6)
    win.watch_table.setAlternatingRowColors(False)
    win.watch_table.setShowGrid(False)
    win.watch_table.setHorizontalHeaderLabels([
        tr("watch.col_enabled"),
        tr("watch.col_name"),
        tr("watch.col_folder"),
        tr("watch.col_preset"),
        tr("watch.col_delivery"),
        tr("watch.col_status"),
    ])
    win.watch_table.verticalHeader().setVisible(False)
    win.watch_table.verticalHeader().setDefaultSectionSize(32)
    win.watch_table_row_delegate = RoundedRowDelegate(win.watch_table)
    win.watch_table.setItemDelegate(win.watch_table_row_delegate)
    win.watch_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    win.watch_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    win.watch_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    win.watch_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
    win.watch_table.customContextMenuRequested.connect(win.on_watch_table_context_menu)
    win.watch_table.setMinimumHeight(130)
    win.watch_table.setMaximumHeight(220)
    win.watch_table.doubleClicked.connect(lambda _idx: win.edit_watch_folder_clicked())

    _register_row(
        win, card_watch, "automation", l_watch,
        tr("watch.lbl_folders_list"),
        tr("watch.desc_folders_list"),
        watch_btn_row,
        extra_widgets=[(win.watch_table, lambda: True)],
    )
    l_watch.addWidget(win.watch_table)

    s_layout.addWidget(card_watch)
    if hasattr(win, "refresh_watch_folders_table"):
        win.refresh_watch_folders_table()

def _build_metadata_lookup_section(win, s_layout):
    title = tr("settings.sec_metadata_lookup")
    card_lookup, l_lookup = create_section_card(title)
    _register_card(win, card_lookup, "automation", title)

    prov_widget = QWidget()
    prov_layout = QGridLayout(prov_widget)
    prov_layout.setContentsMargins(0, 0, 0, 0)
    prov_layout.setHorizontalSpacing(14)
    prov_layout.setVerticalSpacing(4)
    active_provs = _active_metadata_providers(win)
    win.lookup_provider_checks = {}
    cols_per_row = 5
    for idx, pid in enumerate(DEFAULT_PROVIDER_ORDER):
        label = PROVIDER_LABELS.get(pid, pid)
        chk = QCheckBox(label)
        chk.setChecked(pid in active_provs)
        chk.setCursor(Qt.CursorShape.PointingHandCursor)
        chk.toggled.connect(lambda checked, p=pid: win.on_metadata_provider_toggled(p, checked))
        prov_layout.addWidget(chk, idx // cols_per_row, idx % cols_per_row)
        win.lookup_provider_checks[pid] = chk

    _register_row(
        win, card_lookup, "automation", l_lookup,
        tr("settings.lbl_lookup_providers"),
        tr("settings.desc_lookup_providers"),
        prov_widget,
    )

    win.google_books_key_edit = QLineEdit(str(win.app_settings.get("google_books_api_key", "")))
    win.google_books_key_edit.setPlaceholderText(tr("settings.ph_google_books_key"))
    win.google_books_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
    win.google_books_key_edit.setMinimumWidth(260)
    win.google_books_key_edit.textChanged.connect(win.on_google_books_key_changed)
    _register_row(
        win, card_lookup, "automation", l_lookup,
        tr("settings.lbl_google_books_key"),
        tr("settings.desc_google_books_key"),
        win.google_books_key_edit,
        cond=lambda: "googlebooks" in _active_metadata_providers(win),
    )

    opds_cond = lambda: "opds" in _active_metadata_providers(win)  # noqa: E731

    win.opds_url_edit = QLineEdit(str(win.app_settings.get("opds_url", "")))
    win.opds_url_edit.setPlaceholderText(tr("settings.ph_opds_url"))
    win.opds_url_edit.setMinimumWidth(280)
    win.opds_url_edit.textChanged.connect(lambda v: win.on_opds_field_changed("opds_url", v))
    _register_row(
        win, card_lookup, "automation", l_lookup,
        tr("settings.lbl_opds_url"),
        tr("settings.desc_opds_url"),
        win.opds_url_edit,
        cond=opds_cond,
    )

    opds_auth_widget = QWidget()
    opds_auth_layout = QHBoxLayout(opds_auth_widget)
    opds_auth_layout.setContentsMargins(0, 0, 0, 0)
    opds_auth_layout.setSpacing(8)

    win.opds_user_edit = QLineEdit(str(win.app_settings.get("opds_username", "")))
    win.opds_user_edit.setPlaceholderText(tr("settings.ph_opds_user"))
    win.opds_user_edit.setFixedWidth(160)
    win.opds_user_edit.textChanged.connect(lambda v: win.on_opds_field_changed("opds_username", v))
    opds_auth_layout.addWidget(win.opds_user_edit)

    win.opds_pass_edit = QLineEdit(str(win.app_settings.get("opds_password", "")))
    win.opds_pass_edit.setPlaceholderText(tr("settings.ph_opds_pass"))
    win.opds_pass_edit.setEchoMode(QLineEdit.EchoMode.Password)
    win.opds_pass_edit.setFixedWidth(160)
    win.opds_pass_edit.textChanged.connect(lambda v: win.on_opds_field_changed("opds_password", v))
    opds_auth_layout.addWidget(win.opds_pass_edit)

    _register_row(
        win, card_lookup, "automation", l_lookup,
        tr("settings.lbl_opds_auth"),
        tr("settings.desc_opds_auth"),
        opds_auth_widget,
        cond=opds_cond,
    )

    win.comicvine_key_edit = QLineEdit(str(win.app_settings.get("comicvine_api_key", "")))
    win.comicvine_key_edit.setPlaceholderText(tr("settings.ph_comicvine_key"))
    win.comicvine_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
    win.comicvine_key_edit.setMinimumWidth(260)
    win.comicvine_key_edit.textChanged.connect(win.on_comicvine_key_changed)
    _register_row(
        win, card_lookup, "automation", l_lookup,
        tr("settings.lbl_comicvine_key"),
        tr("settings.desc_comicvine_key"),
        win.comicvine_key_edit,
        cond=lambda: "comicvine" in _active_metadata_providers(win),
    )

    metron_auth_widget = QWidget()
    metron_auth_layout = QHBoxLayout(metron_auth_widget)
    metron_auth_layout.setContentsMargins(0, 0, 0, 0)
    metron_auth_layout.setSpacing(8)

    win.metron_user_edit = QLineEdit(str(win.app_settings.get("metron_username", "")))
    win.metron_user_edit.setPlaceholderText(tr("settings.ph_metron_user"))
    win.metron_user_edit.setFixedWidth(160)
    win.metron_user_edit.textChanged.connect(lambda v: win.on_metron_field_changed("metron_username", v))
    metron_auth_layout.addWidget(win.metron_user_edit)

    win.metron_pass_edit = QLineEdit(str(win.app_settings.get("metron_password", "")))
    win.metron_pass_edit.setPlaceholderText(tr("settings.ph_metron_pass"))
    win.metron_pass_edit.setEchoMode(QLineEdit.EchoMode.Password)
    win.metron_pass_edit.setFixedWidth(160)
    win.metron_pass_edit.textChanged.connect(lambda v: win.on_metron_field_changed("metron_password", v))
    metron_auth_layout.addWidget(win.metron_pass_edit)

    _register_row(
        win, card_lookup, "automation", l_lookup,
        tr("settings.lbl_metron_auth"),
        tr("settings.desc_metron_auth"),
        metron_auth_widget,
        cond=lambda: "metron" in _active_metadata_providers(win),
    )

    if not is_secure_password_storage_available():
        lbl_lookup_kr_warn = QLabel(tr("settings.lookup_keyring_warning"))
        lbl_lookup_kr_warn.setObjectName("RowDesc")
        lbl_lookup_kr_warn.setWordWrap(True)
        lbl_lookup_kr_warn.setProperty("status", "warn")
        l_lookup.addWidget(lbl_lookup_kr_warn)

    s_layout.addWidget(card_lookup)
