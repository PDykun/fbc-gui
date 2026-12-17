"""Категория «Доставка»: синхронизация с ридером, LAN/OPDS-сервер и отправка по Email."""

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QLineEdit, QPushButton, QWidget

from core.config import is_secure_password_storage_available
from core.i18n import tr
from ui.pages.settings.common import _is_true, _register_card, _register_row, _register_sub_cond
from ui.theme import FormatComboBox, PillSelector, create_section_card


def _build_device_sync_section(win, s_layout):
    title = tr("settings.sec_device_sync")
    card_sync, l_sync = create_section_card(title)
    _register_card(win, card_sync, "delivery", title)

    def _cur_sync_mode():
        return str(win.app_settings.get("device_sync_mode", "mtp")).strip().lower()

    def _cur_rm_transport():
        return str(win.app_settings.get("remarkable_transport", "usb_web")).strip().lower()

    sync_mode = _cur_sync_mode()
    win.device_sync_mode_combo = FormatComboBox()
    win.device_sync_mode_combo.setMinimumWidth(240)
    for label, val in (
        (tr("settings.opt_sync_mtp"), "mtp"),
        (tr("settings.opt_sync_usb"), "usb"),
        (tr("settings.opt_sync_folder"), "folder"),
        (tr("settings.opt_sync_remarkable"), "remarkable"),
        (tr("settings.opt_sync_webdav"), "webdav"),
        (tr("settings.opt_sync_sftp"), "sftp"),
        (tr("settings.opt_sync_koreader"), "koreader"),
    ):
        win.device_sync_mode_combo.addItem(label, val)
    sm_idx = win.device_sync_mode_combo.findData(sync_mode)
    win.device_sync_mode_combo.setCurrentIndex(sm_idx if sm_idx >= 0 else 0)
    win.device_sync_mode_combo.currentIndexChanged.connect(
        lambda idx: win.on_device_sync_mode_changed(win.device_sync_mode_combo.itemData(idx))
        if idx >= 0 and win.device_sync_mode_combo.itemData(idx)
        else None
    )
    _register_row(
        win, card_sync, "delivery", l_sync,
        tr("settings.lbl_sync_mode"),
        tr("settings.desc_sync_mode"),
        win.device_sync_mode_combo,
    )

    # --- Путь назначения для MTP / USB / Folder ---
    sync_tgt_widget = QWidget()
    sync_tgt_layout = QHBoxLayout(sync_tgt_widget)
    sync_tgt_layout.setContentsMargins(0, 0, 0, 0)
    sync_tgt_layout.setSpacing(8)
    win.device_sync_target_edit = QLineEdit(str(win.app_settings.get("device_sync_target", "documents/books")))
    win.device_sync_target_edit.setProperty("mono", True)
    win.device_sync_target_edit.setMinimumWidth(220)
    win.device_sync_target_edit.textChanged.connect(win.on_device_sync_target_changed)
    sync_tgt_layout.addWidget(win.device_sync_target_edit)

    win.btn_choose_sync_target = QPushButton(tr("settings.btn_choose_dir"))
    win.btn_choose_sync_target.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_choose_sync_target.setAttribute(Qt.WidgetAttribute.WA_AlwaysShowToolTips, True)
    win.btn_choose_sync_target.setEnabled(sync_mode == "folder")
    win.btn_choose_sync_target.setToolTip(
        tr("settings.dlg_choose_sync_dir") if sync_mode == "folder" else tr("settings.tip_choose_sync_dir_mtp")
    )
    win.btn_choose_sync_target.clicked.connect(win.choose_device_sync_target_dir)
    sync_tgt_layout.addWidget(win.btn_choose_sync_target)

    win.btn_detect_sync_target = QPushButton(tr("settings.btn_detect_reader"))
    win.btn_detect_sync_target.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_detect_sync_target.clicked.connect(win.detect_device_sync_target_clicked)
    sync_tgt_layout.addWidget(win.btn_detect_sync_target)

    _register_row(
        win, card_sync, "delivery", l_sync,
        tr("settings.lbl_sync_target"),
        tr("settings.desc_sync_target"),
        sync_tgt_widget,
        cond=lambda: _cur_sync_mode() in ("mtp", "usb", "folder"),
    )

    # --- Kobo DB (KoboReader.sqlite): автополки и запись серии с первого подключения ---
    kobo_mode_cond = lambda: _cur_sync_mode() in ("usb", "folder")  # noqa: E731
    kobo_on_cond = lambda: kobo_mode_cond() and _is_true(win, "kobo_db_sync_enabled", "true")  # noqa: E731

    win.kobo_db_enabled_selector = PillSelector(
        [(tr("settings.opt_on"), "true"), (tr("settings.opt_off"), "false")],
        default=str(win.app_settings.get("kobo_db_sync_enabled", "true")),
        callback=lambda v: win.on_kobo_db_field_changed("kobo_db_sync_enabled", v),
    )
    _register_row(
        win, card_sync, "delivery", l_sync,
        tr("settings.lbl_kobo_db_enable"),
        tr("settings.desc_kobo_db_enable"),
        win.kobo_db_enabled_selector,
        cond=kobo_mode_cond,
    )

    win.kobo_shelf_mode_selector = PillSelector(
        [
            (tr("settings.opt_kobo_shelf_off"), "off"),
            (tr("settings.opt_kobo_shelf_series"), "series"),
            (tr("settings.opt_kobo_shelf_genre"), "genre"),
            (tr("settings.opt_kobo_shelf_both"), "series_and_genre"),
        ],
        default=str(win.app_settings.get("kobo_shelf_mode", "series")),
        callback=lambda v: win.on_kobo_db_field_changed("kobo_shelf_mode", v),
    )
    _register_row(
        win, card_sync, "delivery", l_sync,
        tr("settings.lbl_kobo_shelf_mode"),
        tr("settings.desc_kobo_shelf_mode"),
        win.kobo_shelf_mode_selector,
        cond=kobo_on_cond,
    )

    win.kobo_first_plug_selector = PillSelector(
        [(tr("settings.opt_on"), "true"), (tr("settings.opt_off"), "false")],
        default=str(win.app_settings.get("kobo_write_series_first_plug", "true")),
        callback=lambda v: win.on_kobo_db_field_changed("kobo_write_series_first_plug", v),
    )
    _register_row(
        win, card_sync, "delivery", l_sync,
        tr("settings.lbl_kobo_first_plug"),
        tr("settings.desc_kobo_first_plug"),
        win.kobo_first_plug_selector,
        cond=kobo_on_cond,
    )

    # --- reMarkable (USB Web / SSH / Cloud API) ---
    rm_cond = lambda: _cur_sync_mode() == "remarkable"  # noqa: E731
    win.remarkable_transport_selector = PillSelector(
        [
            (tr("settings.opt_rm_usb_web"), "usb_web"),
            (tr("settings.opt_rm_ssh"), "ssh"),
            (tr("settings.opt_rm_cloud"), "cloud"),
        ],
        default=_cur_rm_transport(),
        callback=lambda v: win.on_remarkable_field_changed("remarkable_transport", v),
    )
    _register_row(
        win, card_sync, "delivery", l_sync,
        tr("settings.lbl_rm_transport"),
        tr("settings.desc_rm_transport"),
        win.remarkable_transport_selector,
        cond=rm_cond,
    )

    rm_host_widget = QWidget()
    rm_host_layout = QHBoxLayout(rm_host_widget)
    rm_host_layout.setContentsMargins(0, 0, 0, 0)
    rm_host_layout.setSpacing(8)
    win.remarkable_host_edit = QLineEdit(str(win.app_settings.get("remarkable_host", "10.11.99.1")))
    win.remarkable_host_edit.setPlaceholderText("10.11.99.1")
    win.remarkable_host_edit.setMinimumWidth(200)
    win.remarkable_host_edit.textChanged.connect(lambda v: win.on_remarkable_field_changed("remarkable_host", v))
    rm_host_layout.addWidget(win.remarkable_host_edit)
    lbl_rm_ssh_port = QLabel(tr("settings.lbl_port"))
    rm_host_layout.addWidget(lbl_rm_ssh_port)
    win.remarkable_ssh_port_edit = QLineEdit(str(win.app_settings.get("remarkable_ssh_port", "22")))
    win.remarkable_ssh_port_edit.setProperty("mono", True)
    win.remarkable_ssh_port_edit.setPlaceholderText("22")
    win.remarkable_ssh_port_edit.setFixedWidth(64)
    win.remarkable_ssh_port_edit.textChanged.connect(lambda v: win.on_remarkable_field_changed("remarkable_ssh_port", v))
    rm_host_layout.addWidget(win.remarkable_ssh_port_edit)
    rm_ssh_port_cond = lambda: rm_cond() and _cur_rm_transport() == "ssh"  # noqa: E731
    _register_sub_cond(win, lbl_rm_ssh_port, rm_ssh_port_cond)
    _register_sub_cond(win, win.remarkable_ssh_port_edit, rm_ssh_port_cond)
    _register_row(
        win, card_sync, "delivery", l_sync,
        tr("settings.lbl_rm_host"),
        tr("settings.desc_rm_host"),
        rm_host_widget,
        cond=lambda: rm_cond() and _cur_rm_transport() in ("usb_web", "ssh"),
    )

    rm_ssh_widget = QWidget()
    rm_ssh_layout = QHBoxLayout(rm_ssh_widget)
    rm_ssh_layout.setContentsMargins(0, 0, 0, 0)
    rm_ssh_layout.setSpacing(8)
    win.remarkable_ssh_user_edit = QLineEdit(str(win.app_settings.get("remarkable_ssh_user", "root")))
    win.remarkable_ssh_user_edit.setPlaceholderText("root")
    win.remarkable_ssh_user_edit.setFixedWidth(96)
    win.remarkable_ssh_user_edit.textChanged.connect(lambda v: win.on_remarkable_field_changed("remarkable_ssh_user", v))
    rm_ssh_layout.addWidget(win.remarkable_ssh_user_edit)
    win.remarkable_ssh_key_edit = QLineEdit(str(win.app_settings.get("remarkable_ssh_key", "")))
    win.remarkable_ssh_key_edit.setPlaceholderText(tr("settings.ph_ssh_key"))
    win.remarkable_ssh_key_edit.setMinimumWidth(180)
    win.remarkable_ssh_key_edit.textChanged.connect(lambda v: win.on_remarkable_field_changed("remarkable_ssh_key", v))
    rm_ssh_layout.addWidget(win.remarkable_ssh_key_edit)
    btn_rm_key = QPushButton(tr("settings.btn_choose_dir"))
    btn_rm_key.setCursor(Qt.CursorShape.PointingHandCursor)
    btn_rm_key.clicked.connect(win.choose_remarkable_ssh_key_clicked)
    rm_ssh_layout.addWidget(btn_rm_key)
    _register_row(
        win, card_sync, "delivery", l_sync,
        tr("settings.lbl_rm_ssh_auth"),
        tr("settings.desc_rm_ssh_auth"),
        rm_ssh_widget,
        cond=lambda: rm_cond() and _cur_rm_transport() == "ssh",
    )

    rm_target_widget = QWidget()
    rm_target_layout = QHBoxLayout(rm_target_widget)
    rm_target_layout.setContentsMargins(0, 0, 0, 0)
    rm_target_layout.setSpacing(8)
    _rm_target_path = str(win.app_settings.get("remarkable_target_folder_path") or "").strip()
    _rm_target_id = str(win.app_settings.get("remarkable_target_folder_id") or "").strip()
    win.remarkable_target_folder_edit = QLineEdit(_rm_target_path or "/")
    win.remarkable_target_folder_edit.setReadOnly(True)
    win.remarkable_target_folder_edit.setProperty("mono", True)
    win.remarkable_target_folder_edit.setMinimumWidth(200)
    rm_target_layout.addWidget(win.remarkable_target_folder_edit)
    win.btn_rm_reset_target = QPushButton(tr("settings.btn_rm_reset_target"))
    win.btn_rm_reset_target.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_rm_reset_target.setEnabled(bool(_rm_target_id))
    win.btn_rm_reset_target.clicked.connect(win.reset_remarkable_target_folder_clicked)
    rm_target_layout.addWidget(win.btn_rm_reset_target)
    _register_row(
        win, card_sync, "delivery", l_sync,
        tr("settings.lbl_rm_target_folder"),
        tr("settings.desc_rm_target_folder"),
        rm_target_widget,
        cond=lambda: rm_cond() and _cur_rm_transport() == "ssh",
    )

    win.remarkable_auto_restart_selector = PillSelector(
        [(tr("settings.opt_off"), "false"), (tr("settings.opt_on"), "true")],
        default=str(win.app_settings.get("remarkable_auto_restart_xochitl", "false")),
        callback=lambda v: win.on_remarkable_field_changed("remarkable_auto_restart_xochitl", v),
    )
    _register_row(
        win, card_sync, "delivery", l_sync,
        tr("settings.lbl_rm_auto_restart"),
        tr("settings.desc_rm_auto_restart"),
        win.remarkable_auto_restart_selector,
        cond=lambda: rm_cond() and _cur_rm_transport() == "ssh",
    )

    win.remarkable_cloud_url_edit = QLineEdit(str(win.app_settings.get("remarkable_cloud_url", "")))
    win.remarkable_cloud_url_edit.setPlaceholderText("https://...")
    win.remarkable_cloud_url_edit.setMinimumWidth(260)
    win.remarkable_cloud_url_edit.textChanged.connect(lambda v: win.on_remarkable_field_changed("remarkable_cloud_url", v))
    _register_row(
        win, card_sync, "delivery", l_sync,
        tr("settings.lbl_rm_cloud_url"),
        tr("settings.desc_rm_cloud_url"),
        win.remarkable_cloud_url_edit,
        cond=lambda: rm_cond() and _cur_rm_transport() == "cloud",
    )

    rm_cloud_tok_widget = QWidget()
    rm_cloud_tok_lay = QHBoxLayout(rm_cloud_tok_widget)
    rm_cloud_tok_lay.setContentsMargins(0, 0, 0, 0)
    rm_cloud_tok_lay.setSpacing(8)
    win.remarkable_cloud_token_edit = QLineEdit(str(win.app_settings.get("remarkable_cloud_token", "")))
    win.remarkable_cloud_token_edit.setPlaceholderText(tr("settings.ph_rm_cloud_token"))
    win.remarkable_cloud_token_edit.setEchoMode(QLineEdit.EchoMode.Password)
    win.remarkable_cloud_token_edit.setMinimumWidth(200)
    win.remarkable_cloud_token_edit.textChanged.connect(
        lambda v: win.on_remarkable_field_changed("remarkable_cloud_token", v)
    )
    rm_cloud_tok_lay.addWidget(win.remarkable_cloud_token_edit)
    win.btn_rm_pair_cloud = QPushButton(tr("settings.btn_rm_pair"))
    win.btn_rm_pair_cloud.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_rm_pair_cloud.clicked.connect(win.pair_remarkable_cloud_clicked)
    rm_cloud_tok_lay.addWidget(win.btn_rm_pair_cloud)
    _register_row(
        win, card_sync, "delivery", l_sync,
        tr("settings.lbl_rm_cloud_token"),
        tr("settings.desc_rm_cloud_token"),
        rm_cloud_tok_widget,
        cond=lambda: rm_cond() and _cur_rm_transport() == "cloud",
    )

    # --- WebDAV (Nextcloud / Synology / NAS) ---
    wd_cond = lambda: _cur_sync_mode() == "webdav"  # noqa: E731
    win.webdav_url_edit = QLineEdit(str(win.app_settings.get("webdav_url", "")))
    win.webdav_url_edit.setPlaceholderText("https://nas.local:5006/Books")
    win.webdav_url_edit.setMinimumWidth(280)
    win.webdav_url_edit.textChanged.connect(lambda v: win.on_network_delivery_field_changed("webdav_url", v))
    _register_row(
        win, card_sync, "delivery", l_sync,
        tr("settings.lbl_webdav_url"),
        tr("settings.desc_webdav_url"),
        win.webdav_url_edit,
        cond=wd_cond,
    )

    wd_auth_widget = QWidget()
    wd_auth_lay = QHBoxLayout(wd_auth_widget)
    wd_auth_lay.setContentsMargins(0, 0, 0, 0)
    wd_auth_lay.setSpacing(8)
    win.webdav_user_edit = QLineEdit(str(win.app_settings.get("webdav_username", "")))
    win.webdav_user_edit.setPlaceholderText(tr("settings.ph_opds_user"))
    win.webdav_user_edit.setFixedWidth(160)
    win.webdav_user_edit.textChanged.connect(lambda v: win.on_network_delivery_field_changed("webdav_username", v))
    wd_auth_lay.addWidget(win.webdav_user_edit)
    win.webdav_pass_edit = QLineEdit(str(win.app_settings.get("webdav_password", "")))
    win.webdav_pass_edit.setPlaceholderText(tr("settings.ph_password"))
    win.webdav_pass_edit.setEchoMode(QLineEdit.EchoMode.Password)
    win.webdav_pass_edit.setFixedWidth(160)
    win.webdav_pass_edit.textChanged.connect(lambda v: win.on_network_delivery_field_changed("webdav_password", v))
    wd_auth_lay.addWidget(win.webdav_pass_edit)
    _register_row(
        win, card_sync, "delivery", l_sync,
        tr("settings.lbl_webdav_auth"),
        tr("settings.desc_webdav_auth"),
        wd_auth_widget,
        cond=wd_cond,
    )

    win.webdav_remote_dir_edit = QLineEdit(str(win.app_settings.get("webdav_remote_dir", "")))
    win.webdav_remote_dir_edit.setPlaceholderText("Books/Inbox")
    win.webdav_remote_dir_edit.setMinimumWidth(220)
    win.webdav_remote_dir_edit.textChanged.connect(lambda v: win.on_network_delivery_field_changed("webdav_remote_dir", v))
    _register_row(
        win, card_sync, "delivery", l_sync,
        tr("settings.lbl_remote_dir"),
        tr("settings.desc_remote_dir"),
        win.webdav_remote_dir_edit,
        cond=wd_cond,
    )

    # --- SFTP (SSH / NAS) ---
    sftp_cond = lambda: _cur_sync_mode() == "sftp"  # noqa: E731
    sftp_srv_widget = QWidget()
    sftp_srv_lay = QHBoxLayout(sftp_srv_widget)
    sftp_srv_lay.setContentsMargins(0, 0, 0, 0)
    sftp_srv_lay.setSpacing(8)
    win.sftp_host_edit = QLineEdit(str(win.app_settings.get("sftp_host", "")))
    win.sftp_host_edit.setPlaceholderText("nas.local")
    win.sftp_host_edit.setFixedWidth(200)
    win.sftp_host_edit.textChanged.connect(lambda v: win.on_network_delivery_field_changed("sftp_host", v))
    sftp_srv_lay.addWidget(win.sftp_host_edit)
    sftp_srv_lay.addWidget(QLabel(tr("settings.lbl_port")))
    win.sftp_port_edit = QLineEdit(str(win.app_settings.get("sftp_port", "22")))
    win.sftp_port_edit.setProperty("mono", True)
    win.sftp_port_edit.setPlaceholderText("22")
    win.sftp_port_edit.setFixedWidth(64)
    win.sftp_port_edit.textChanged.connect(lambda v: win.on_network_delivery_field_changed("sftp_port", v))
    sftp_srv_lay.addWidget(win.sftp_port_edit)
    _register_row(
        win, card_sync, "delivery", l_sync,
        tr("settings.lbl_sftp_server"),
        tr("settings.desc_sftp_server"),
        sftp_srv_widget,
        cond=sftp_cond,
    )

    sftp_auth_widget = QWidget()
    sftp_auth_lay = QHBoxLayout(sftp_auth_widget)
    sftp_auth_lay.setContentsMargins(0, 0, 0, 0)
    sftp_auth_lay.setSpacing(8)
    win.sftp_user_edit = QLineEdit(str(win.app_settings.get("sftp_username", "")))
    win.sftp_user_edit.setPlaceholderText(tr("settings.ph_opds_user"))
    win.sftp_user_edit.setFixedWidth(120)
    win.sftp_user_edit.textChanged.connect(lambda v: win.on_network_delivery_field_changed("sftp_username", v))
    sftp_auth_lay.addWidget(win.sftp_user_edit)
    win.sftp_key_edit = QLineEdit(str(win.app_settings.get("sftp_key_path", "")))
    win.sftp_key_edit.setPlaceholderText(tr("settings.ph_ssh_key"))
    win.sftp_key_edit.setMinimumWidth(160)
    win.sftp_key_edit.textChanged.connect(lambda v: win.on_network_delivery_field_changed("sftp_key_path", v))
    sftp_auth_lay.addWidget(win.sftp_key_edit)
    btn_sftp_key = QPushButton(tr("settings.btn_choose_dir"))
    btn_sftp_key.setCursor(Qt.CursorShape.PointingHandCursor)
    btn_sftp_key.clicked.connect(win.choose_sftp_key_clicked)
    sftp_auth_lay.addWidget(btn_sftp_key)
    _register_row(
        win, card_sync, "delivery", l_sync,
        tr("settings.lbl_sftp_auth"),
        tr("settings.desc_sftp_auth"),
        sftp_auth_widget,
        cond=sftp_cond,
    )

    win.sftp_remote_dir_edit = QLineEdit(str(win.app_settings.get("sftp_remote_dir", "")))
    win.sftp_remote_dir_edit.setPlaceholderText("/volume1/Books")
    win.sftp_remote_dir_edit.setMinimumWidth(220)
    win.sftp_remote_dir_edit.textChanged.connect(lambda v: win.on_network_delivery_field_changed("sftp_remote_dir", v))
    _register_row(
        win, card_sync, "delivery", l_sync,
        tr("settings.lbl_remote_dir"),
        tr("settings.desc_remote_dir"),
        win.sftp_remote_dir_edit,
        cond=sftp_cond,
    )

    # --- KOReader Wireless Push ---
    kr_cond = lambda: _cur_sync_mode() == "koreader"  # noqa: E731
    kr_srv_widget = QWidget()
    kr_srv_lay = QHBoxLayout(kr_srv_widget)
    kr_srv_lay.setContentsMargins(0, 0, 0, 0)
    kr_srv_lay.setSpacing(8)
    win.koreader_host_edit = QLineEdit(str(win.app_settings.get("koreader_host", "")))
    win.koreader_host_edit.setPlaceholderText(tr("settings.ph_koreader_host"))
    win.koreader_host_edit.setMinimumWidth(200)
    win.koreader_host_edit.textChanged.connect(lambda v: win.on_network_delivery_field_changed("koreader_host", v))
    kr_srv_lay.addWidget(win.koreader_host_edit)
    kr_srv_lay.addWidget(QLabel(tr("settings.lbl_port")))
    win.koreader_port_edit = QLineEdit(str(win.app_settings.get("koreader_port", "9090")))
    win.koreader_port_edit.setProperty("mono", True)
    win.koreader_port_edit.setPlaceholderText("9090")
    win.koreader_port_edit.setFixedWidth(68)
    win.koreader_port_edit.textChanged.connect(lambda v: win.on_network_delivery_field_changed("koreader_port", v))
    kr_srv_lay.addWidget(win.koreader_port_edit)
    _register_row(
        win, card_sync, "delivery", l_sync,
        tr("settings.lbl_koreader_server"),
        tr("settings.desc_koreader_server"),
        kr_srv_widget,
        cond=kr_cond,
    )

    kr_opt_widget = QWidget()
    kr_opt_lay = QHBoxLayout(kr_opt_widget)
    kr_opt_lay.setContentsMargins(0, 0, 0, 0)
    kr_opt_lay.setSpacing(8)
    win.koreader_pass_edit = QLineEdit(str(win.app_settings.get("koreader_password", "")))
    win.koreader_pass_edit.setPlaceholderText(tr("settings.ph_password"))
    win.koreader_pass_edit.setEchoMode(QLineEdit.EchoMode.Password)
    win.koreader_pass_edit.setFixedWidth(150)
    win.koreader_pass_edit.textChanged.connect(lambda v: win.on_network_delivery_field_changed("koreader_password", v))
    kr_opt_lay.addWidget(win.koreader_pass_edit)
    win.koreader_remote_dir_edit = QLineEdit(str(win.app_settings.get("koreader_remote_dir", "")))
    win.koreader_remote_dir_edit.setPlaceholderText(tr("settings.ph_koreader_dir"))
    win.koreader_remote_dir_edit.setFixedWidth(160)
    win.koreader_remote_dir_edit.textChanged.connect(
        lambda v: win.on_network_delivery_field_changed("koreader_remote_dir", v)
    )
    kr_opt_lay.addWidget(win.koreader_remote_dir_edit)
    _register_row(
        win, card_sync, "delivery", l_sync,
        tr("settings.lbl_koreader_opts"),
        tr("settings.desc_koreader_opts"),
        kr_opt_widget,
        cond=kr_cond,
    )

    win.device_sync_delete_after_selector = PillSelector(
        [(tr("settings.opt_off"), "false"), (tr("settings.opt_on"), "true")],
        default=str(win.app_settings.get("device_sync_delete_after_send", "false")),
        callback=win.on_device_sync_delete_after_changed,
    )
    _register_row(
        win, card_sync, "delivery", l_sync,
        tr("settings.lbl_sync_delete_after"),
        tr("settings.desc_sync_delete_after"),
        win.device_sync_delete_after_selector,
    )

    sync_act_widget = QWidget()
    sync_act_layout = QHBoxLayout(sync_act_widget)
    sync_act_layout.setContentsMargins(0, 0, 0, 0)
    sync_act_layout.setSpacing(8)

    win.btn_sync_test_conn = QPushButton(tr("settings.btn_sync_test_conn"))
    win.btn_sync_test_conn.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_sync_test_conn.clicked.connect(win.test_device_sync_connection_clicked)
    sync_act_layout.addWidget(win.btn_sync_test_conn)
    _register_sub_cond(
        win,
        win.btn_sync_test_conn,
        lambda: _cur_sync_mode() in ("remarkable", "webdav", "sftp", "koreader"),
    )

    win.btn_sync_dry_run = QPushButton(tr("settings.btn_sync_dry_run"))
    win.btn_sync_dry_run.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_sync_dry_run.clicked.connect(lambda: win.run_device_sync(dry_run=True))
    sync_act_layout.addWidget(win.btn_sync_dry_run)

    win.btn_sync_now = QPushButton(tr("settings.btn_sync_now"))
    win.btn_sync_now.setObjectName("SecondaryButton")
    win.btn_sync_now.setProperty("variant", "secondary")
    win.btn_sync_now.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_sync_now.clicked.connect(lambda: win.run_device_sync(dry_run=False))
    sync_act_layout.addWidget(win.btn_sync_now)

    _register_row(
        win, card_sync, "delivery", l_sync,
        tr("settings.lbl_sync_action"),
        tr("settings.desc_sync_action"),
        sync_act_widget,
    )
    s_layout.addWidget(card_sync)

def _build_lan_server_section(win, s_layout):
    title = tr("settings.sec_lan_server")
    card_lan, l_lan = create_section_card(title)
    _register_card(win, card_lan, "delivery", title, studio_only=True)

    def _cur_lan_auth():
        return str(win.app_settings.get("lan_server_auth_mode", "none") or "none").strip().lower()

    ctrl_widget = QWidget()
    ctrl_lay = QHBoxLayout(ctrl_widget)
    ctrl_lay.setContentsMargins(0, 0, 0, 0)
    ctrl_lay.setSpacing(8)

    win.lbl_lan_settings_status = QLabel(tr("settings.lan_status_stopped"))
    win.lbl_lan_settings_status.setObjectName("RowDesc")
    ctrl_lay.addWidget(win.lbl_lan_settings_status)

    win.btn_lan_settings_toggle = QPushButton(tr("settings.btn_lan_start"))
    win.btn_lan_settings_toggle.setObjectName("AccentButton")
    win.btn_lan_settings_toggle.setProperty("variant", "primary")
    win.btn_lan_settings_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_lan_settings_toggle.clicked.connect(win.toggle_lan_server_background)
    ctrl_lay.addWidget(win.btn_lan_settings_toggle)

    win.btn_lan_settings_qr = QPushButton(tr("settings.btn_lan_show_qr"))
    win.btn_lan_settings_qr.setObjectName("SecondaryButton")
    win.btn_lan_settings_qr.setProperty("variant", "secondary")
    win.btn_lan_settings_qr.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_lan_settings_qr.clicked.connect(lambda: win.open_lan_server_dialog(initial_mode="web"))
    ctrl_lay.addWidget(win.btn_lan_settings_qr)

    _register_row(
        win, card_lan, "delivery", l_lan,
        tr("settings.lbl_lan_status"),
        tr("settings.desc_lan_status"),
        ctrl_widget,
    )

    win.lan_port_edit = QLineEdit(str(win.app_settings.get("lan_server_port", "8787")))
    win.lan_port_edit.setProperty("mono", True)
    win.lan_port_edit.setPlaceholderText("8787")
    win.lan_port_edit.setFixedWidth(96)
    win.lan_port_edit.setAlignment(Qt.AlignmentFlag.AlignCenter)
    win.lan_port_edit.textEdited.connect(
        lambda v: win.on_lan_server_setting_changed("lan_server_port", v.strip())
        if v.strip().isdigit()
        else None
    )
    _register_row(
        win, card_lan, "delivery", l_lan,
        tr("settings.lbl_lan_port"),
        tr("settings.desc_lan_port"),
        win.lan_port_edit,
    )

    win.lan_opds_enabled_selector = PillSelector(
        [(tr("settings.opt_on"), "true"), (tr("settings.opt_off"), "false")],
        default=str(win.app_settings.get("lan_server_opds_enabled", "true")),
        callback=lambda v: win.on_lan_server_setting_changed("lan_server_opds_enabled", v),
    )
    _register_row(
        win, card_lan, "delivery", l_lan,
        tr("settings.lbl_lan_opds_enable"),
        tr("settings.desc_lan_opds_enable"),
        win.lan_opds_enabled_selector,
    )

    win.lan_bg_mode_selector = PillSelector(
        [(tr("settings.opt_off"), "false"), (tr("settings.opt_on"), "true")],
        default=str(win.app_settings.get("lan_server_background_mode", "false")),
        callback=lambda v: win.on_lan_server_setting_changed("lan_server_background_mode", v),
    )
    _register_row(
        win, card_lan, "delivery", l_lan,
        tr("settings.lbl_lan_bg_mode"),
        tr("settings.desc_lan_bg_mode"),
        win.lan_bg_mode_selector,
    )

    win.lan_autostart_selector = PillSelector(
        [(tr("settings.opt_off"), "false"), (tr("settings.opt_on"), "true")],
        default=str(win.app_settings.get("lan_server_autostart", "false")),
        callback=lambda v: win.on_lan_server_setting_changed("lan_server_autostart", v),
    )
    _register_row(
        win, card_lan, "delivery", l_lan,
        tr("settings.lbl_lan_autostart"),
        tr("settings.desc_lan_autostart"),
        win.lan_autostart_selector,
    )

    win.lan_auth_mode_combo = FormatComboBox()
    win.lan_auth_mode_combo.setMinimumWidth(220)
    for lbl_k, val in (
        ("lan_server.auth_none", "none"),
        ("lan_server.auth_token", "token"),
        ("lan_server.auth_basic", "basic"),
    ):
        win.lan_auth_mode_combo.addItem(tr(lbl_k), val)
    a_idx = win.lan_auth_mode_combo.findData(_cur_lan_auth())
    win.lan_auth_mode_combo.setCurrentIndex(a_idx if a_idx >= 0 else 0)
    win.lan_auth_mode_combo.currentIndexChanged.connect(
        lambda idx: win.on_lan_server_setting_changed("lan_server_auth_mode", win.lan_auth_mode_combo.itemData(idx))
        if idx >= 0 and win.lan_auth_mode_combo.itemData(idx)
        else None
    )
    _register_row(
        win, card_lan, "delivery", l_lan,
        tr("settings.lbl_lan_auth_mode"),
        tr("settings.desc_lan_auth_mode"),
        win.lan_auth_mode_combo,
    )

    lan_creds_widget = QWidget()
    lan_creds_lay = QHBoxLayout(lan_creds_widget)
    lan_creds_lay.setContentsMargins(0, 0, 0, 0)
    lan_creds_lay.setSpacing(8)
    win.lan_user_edit = QLineEdit(str(win.app_settings.get("lan_server_username", "fbc")))
    win.lan_user_edit.setPlaceholderText(tr("lan_server.ph_username"))
    win.lan_user_edit.setFixedWidth(150)
    win.lan_user_edit.textChanged.connect(
        lambda v: win.on_lan_server_setting_changed("lan_server_username", v.strip() or "fbc")
    )
    lan_creds_lay.addWidget(win.lan_user_edit)
    win.lan_pass_edit = QLineEdit(str(win.app_settings.get("lan_server_password", "")))
    win.lan_pass_edit.setPlaceholderText(tr("lan_server.ph_password"))
    win.lan_pass_edit.setEchoMode(QLineEdit.EchoMode.Password)
    win.lan_pass_edit.setFixedWidth(160)
    win.lan_pass_edit.textChanged.connect(
        lambda v: win.on_lan_server_setting_changed("lan_server_password", v)
    )
    lan_creds_lay.addWidget(win.lan_pass_edit)
    _register_row(
        win, card_lan, "delivery", l_lan,
        tr("settings.lbl_lan_creds"),
        tr("settings.desc_lan_creds"),
        lan_creds_widget,
        cond=lambda: _cur_lan_auth() == "basic",
    )

    win.lan_only_selector = PillSelector(
        [(tr("settings.opt_on"), "true"), (tr("settings.opt_off"), "false")],
        default=str(win.app_settings.get("lan_server_lan_only", "true")),
        callback=lambda v: win.on_lan_server_setting_changed("lan_server_lan_only", v),
    )
    _register_row(
        win, card_lan, "delivery", l_lan,
        tr("settings.lbl_lan_only"),
        tr("settings.desc_lan_only"),
        win.lan_only_selector,
    )

    s_layout.addWidget(card_lan)
    if hasattr(win, "refresh_lan_server_ui_state"):
        win.refresh_lan_server_ui_state()

def _build_email_section(win, s_layout):
    title = tr("settings.sec_email")
    card_email, l_email = create_section_card(title)
    _register_card(win, card_email, "delivery", title)

    win.email_auto_selector = PillSelector(
        [(tr("settings.opt_off"), "false"), (tr("settings.opt_on"), "true")],
        default=str(win.app_settings.get("email_auto_send", "false")),
        callback=win.on_email_auto_changed,
    )
    _register_row(
        win, card_email, "delivery", l_email,
        tr("settings.lbl_email_auto"),
        tr("settings.desc_email_auto"),
        win.email_auto_selector,
    )

    smtp_srv_widget = QWidget()
    smtp_srv_layout = QHBoxLayout(smtp_srv_widget)
    smtp_srv_layout.setContentsMargins(0, 0, 0, 0)
    smtp_srv_layout.setSpacing(8)

    win.smtp_host_edit = QLineEdit(win.app_settings.get("smtp_host", ""))
    win.smtp_host_edit.setPlaceholderText("smtp.example.com")
    win.smtp_host_edit.setFixedWidth(200)
    win.smtp_host_edit.textChanged.connect(lambda v: win.on_email_field_changed("smtp_host", v))
    smtp_srv_layout.addWidget(win.smtp_host_edit)

    smtp_srv_layout.addWidget(QLabel(tr("settings.lbl_port")))
    win.smtp_port_edit = QLineEdit(str(win.app_settings.get("smtp_port", "465")))
    win.smtp_port_edit.setProperty("mono", True)
    win.smtp_port_edit.setPlaceholderText("465")
    win.smtp_port_edit.setFixedWidth(68)
    win.smtp_port_edit.textChanged.connect(lambda v: win.on_email_field_changed("smtp_port", v))
    smtp_srv_layout.addWidget(win.smtp_port_edit)

    win.smtp_sec_selector = PillSelector(
        [("SSL", "ssl"), ("STARTTLS", "starttls"), (tr("settings.opt_none"), "none")],
        default=win.app_settings.get("smtp_security", "ssl"),
        callback=lambda v: win.on_email_field_changed("smtp_security", v),
    )
    smtp_srv_layout.addWidget(win.smtp_sec_selector)

    _register_row(
        win, card_email, "delivery", l_email,
        tr("settings.lbl_smtp"),
        tr("settings.desc_smtp"),
        smtp_srv_widget,
    )

    smtp_auth_widget = QWidget()
    smtp_auth_layout = QHBoxLayout(smtp_auth_widget)
    smtp_auth_layout.setContentsMargins(0, 0, 0, 0)
    smtp_auth_layout.setSpacing(8)

    win.smtp_user_edit = QLineEdit(win.app_settings.get("smtp_user", ""))
    win.smtp_user_edit.setPlaceholderText("user@example.com")
    win.smtp_user_edit.setFixedWidth(185)
    win.smtp_user_edit.textChanged.connect(lambda v: win.on_email_field_changed("smtp_user", v))
    smtp_auth_layout.addWidget(win.smtp_user_edit)

    win.smtp_pass_edit = QLineEdit(win.app_settings.get("smtp_password", ""))
    win.smtp_pass_edit.setPlaceholderText(tr("settings.ph_password"))
    win.smtp_pass_edit.setEchoMode(QLineEdit.EchoMode.Password)
    win.smtp_pass_edit.setFixedWidth(185)
    win.smtp_pass_edit.textChanged.connect(lambda v: win.on_email_field_changed("smtp_password", v))
    smtp_auth_layout.addWidget(win.smtp_pass_edit)

    _register_row(
        win, card_email, "delivery", l_email,
        tr("settings.lbl_creds"),
        tr("settings.desc_creds"),
        smtp_auth_widget,
    )

    if not is_secure_password_storage_available():
        lbl_kr_warn = QLabel(tr("settings.email_keyring_warning"))
        lbl_kr_warn.setObjectName("RowDesc")
        lbl_kr_warn.setWordWrap(True)
        lbl_kr_warn.setProperty("status", "warn")
        l_email.addWidget(lbl_kr_warn)

    email_addr_widget = QWidget()
    email_addr_layout = QHBoxLayout(email_addr_widget)
    email_addr_layout.setContentsMargins(0, 0, 0, 0)
    email_addr_layout.setSpacing(8)

    win.email_from_edit = QLineEdit(win.app_settings.get("email_from", ""))
    win.email_from_edit.setPlaceholderText(tr("settings.ph_sender"))
    win.email_from_edit.setFixedWidth(185)
    win.email_from_edit.textChanged.connect(lambda v: win.on_email_field_changed("email_from", v))
    email_addr_layout.addWidget(win.email_from_edit)

    email_addr_layout.addWidget(QLabel(tr("settings.lbl_to")))
    win.email_to_edit = QLineEdit(win.app_settings.get("email_to", ""))
    win.email_to_edit.setPlaceholderText("reader@kindle.com")
    win.email_to_edit.setFixedWidth(185)
    win.email_to_edit.textChanged.connect(lambda v: win.on_email_field_changed("email_to", v))
    email_addr_layout.addWidget(win.email_to_edit)

    _register_row(
        win, card_email, "delivery", l_email,
        tr("settings.lbl_addrs"),
        tr("settings.desc_addrs"),
        email_addr_widget,
    )

    win.btn_test_email = QPushButton(tr("settings.btn_test_email"))
    win.btn_test_email.setObjectName("SecondaryButton")
    win.btn_test_email.setProperty("variant", "secondary")
    win.btn_test_email.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_test_email.clicked.connect(win.send_test_email_clicked)
    _register_row(
        win, card_email, "delivery", l_email,
        tr("settings.lbl_email_test"),
        tr("settings.desc_email_test"),
        win.btn_test_email,
    )
    s_layout.addWidget(card_email)
