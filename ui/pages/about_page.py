import webbrowser

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QCheckBox, QGridLayout, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from core.app_identity import APP_FORMER_NAME
from core.i18n import tr
from ui.theme import add_setting_row, create_section_card


def build_about_page(
    win,
    parent,
    app_name,
    app_version,
    app_author,
    app_email,
    app_url,
    third_party_name,
    third_party_version,
    third_party_url,
    build_number=None,
    app_former_name=APP_FORMER_NAME,
):
    layout = QVBoxLayout(parent)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(14)

    grid = QGridLayout()
    grid.setContentsMargins(0, 0, 0, 0)
    grid.setSpacing(14)
    grid.setColumnStretch(0, 1)
    grid.setColumnStretch(1, 1)

    # 1. Карточка «Информация о программе» (левый верх: название, версия, обновления)
    card_app, l_app = create_section_card(tr("about.sec_about"))
    if app_former_name and str(app_former_name).strip() and str(app_former_name).strip() != str(app_name).strip():
        name_html = tr("about.name_with_former", app=app_name, former=app_former_name)
    else:
        name_html = f"<b>{app_name}</b>"
    add_setting_row(l_app, tr("about.lbl_name"), tr("about.desc_name"), QLabel(name_html))
    version_text = (
        tr("about.version_with_build", ver=app_version, build=build_number)
        if build_number is not None
        else str(app_version)
    )
    win.lbl_app_version = QLabel(f"<b>{version_text}</b>")
    win.lbl_app_version.setProperty("mono", True)
    add_setting_row(l_app, tr("about.lbl_version"), tr("about.desc_version"), win.lbl_app_version)

    win.btn_check_updates = QPushButton(tr("about.btn_check_updates"))
    win.btn_check_updates.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_check_updates.clicked.connect(lambda: win.check_for_updates(manual=True))
    add_setting_row(l_app, tr("about.lbl_updates"), tr("about.desc_updates"), win.btn_check_updates)
    l_app.addStretch()
    grid.addWidget(card_app, 0, 0)

    # 2. Карточка «Документация и журнал» (левый низ)
    card_docs, l_docs = create_section_card(tr("about.sec_docs_logs"))
    win.btn_open_docs = QPushButton(tr("about.btn_open_docs"))
    win.btn_open_docs.setObjectName("SecondaryButton")
    win.btn_open_docs.setProperty("variant", "secondary")
    win.btn_open_docs.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_open_docs.clicked.connect(win.open_user_guide)
    add_setting_row(l_docs, tr("about.lbl_docs"), tr("about.desc_docs"), win.btn_open_docs)

    log_widget = QWidget()
    log_layout = QHBoxLayout(log_widget)
    log_layout.setContentsMargins(0, 0, 0, 0)
    log_layout.setSpacing(12)

    win.chk_debug_log = QCheckBox(tr("about.chk_debug_log"))
    win.chk_debug_log.setChecked(win.is_debug_logging_enabled())
    win.chk_debug_log.setToolTip(tr("about.chk_debug_log_tip"))
    win.chk_debug_log.setCursor(Qt.CursorShape.PointingHandCursor)
    win.chk_debug_log.toggled.connect(win.on_debug_logging_toggled)
    log_layout.addWidget(win.chk_debug_log)

    win.btn_open_log = QPushButton(tr("about.btn_open_log"))
    win.btn_open_log.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_open_log.clicked.connect(win.open_log_file)
    log_layout.addWidget(win.btn_open_log)

    add_setting_row(l_docs, tr("about.lbl_log"), tr("about.desc_log"), log_widget)
    l_docs.addStretch()
    grid.addWidget(card_docs, 1, 0)

    # 3. Карточка «Автор и контакты» (правая колонка на всю высоту: автор, почта, сайт, сторонние решения)
    card_author, l_author = create_section_card(tr("about.sec_author"))
    add_setting_row(l_author, tr("about.lbl_author"), tr("about.desc_author"), QLabel(f"<b>{app_author}</b>"))

    btn_mail = QPushButton(app_email)
    btn_mail.setCursor(Qt.CursorShape.PointingHandCursor)
    btn_mail.clicked.connect(lambda: webbrowser.open(f"mailto:{app_email}"))
    add_setting_row(l_author, tr("about.lbl_email"), tr("about.desc_email"), btn_mail)

    btn_web = QPushButton(app_url)
    btn_web.setObjectName("AccentButton")
    btn_web.setProperty("variant", "primary")
    btn_web.setCursor(Qt.CursorShape.PointingHandCursor)
    btn_web.clicked.connect(lambda: webbrowser.open(f"https://{app_url}"))
    add_setting_row(l_author, tr("about.lbl_url"), tr("about.desc_url"), btn_web)

    tp_widget = QWidget()
    tp_layout = QHBoxLayout(tp_widget)
    tp_layout.setContentsMargins(0, 0, 0, 0)
    tp_layout.setSpacing(10)

    win.lbl_third_party_ver = QLabel(f"<b>{tr('about.third_party_ver', ver=third_party_version)}</b>")
    win.lbl_third_party_ver.setProperty("mono", True)
    tp_layout.addWidget(win.lbl_third_party_ver)

    tp_label = third_party_url.replace("https://", "").replace("http://", "")
    btn_tp_url = QPushButton(tp_label)
    btn_tp_url.setCursor(Qt.CursorShape.PointingHandCursor)
    btn_tp_url.clicked.connect(lambda: webbrowser.open(third_party_url))
    tp_layout.addWidget(btn_tp_url)

    add_setting_row(l_author, tr("about.lbl_third_party"), third_party_name, tp_widget)
    l_author.addStretch()
    grid.addWidget(card_author, 0, 1, 2, 1)

    layout.addLayout(grid)
    layout.addStretch()
