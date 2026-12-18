"""Миксин построения UI для диалога источника сетевой библиотеки."""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
)

from core.i18n import LOCALE, tr
from core.online_libraries import (
    DEFAULT_LITRES_PAGE_SIZE,
    DEFAULT_MAX_LITRES_PAGES,
    DEFAULT_PATH_TEMPLATE,
    FILENAME_MODE_ORIGINAL,
    FILENAME_MODE_SETTINGS,
    FILENAME_MODE_TEMPLATE,
    MAX_LITRES_MAX_PAGES,
    MAX_LITRES_PAGE_SIZE,
    PROVIDER_AUTHOR_TODAY,
    PROVIDER_INPX,
    PROVIDER_INPX_7Z,
    PROVIDER_LITRES,
    PROVIDER_LOCAL_FOLDER,
    PROVIDER_OPDS,
    STORAGE_MODE_APP,
    STORAGE_MODE_CUSTOM,
)
from ui.dialogs.online_library_dialog_widgets import _WrappingHintLabel
from ui.svg_icons import SvgTextButton


class OnlineLibraryDialogUiMixin:
    """Построение карточек и элементов управления OnlineLibrarySourceDialog."""

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(12)

        root.addWidget(self._build_connection_card())
        root.addWidget(self._build_storage_card())

        # --- Строка статуса проверки / валидации ---
        self.status_lbl = _WrappingHintLabel("")
        self.status_lbl.setObjectName("RowDesc")
        root.addWidget(self.status_lbl)

        root.addLayout(self._build_footer_row())

    def _build_connection_card(self) -> QFrame:
        conn_card = QFrame()
        conn_card.setObjectName("SectionCard")
        conn_form = QFormLayout(conn_card)
        conn_form.setContentsMargins(14, 12, 14, 12)
        conn_form.setSpacing(10)
        conn_form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        conn_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        self.provider_combo = QComboBox()
        if str(getattr(LOCALE, "lang_code", "ru") or "ru").lower().startswith("en"):
            provider_items = (
                ("online_lib.provider_local_folder", PROVIDER_LOCAL_FOLDER),
                ("online_lib.provider_opds", PROVIDER_OPDS),
                ("online_lib.provider_inpx", PROVIDER_INPX),
                ("online_lib.provider_inpx_7z", PROVIDER_INPX_7Z),
                ("online_lib.provider_litres", PROVIDER_LITRES),
                ("online_lib.provider_author_today", PROVIDER_AUTHOR_TODAY),
            )
        else:
            provider_items = (
                ("online_lib.provider_local_folder", PROVIDER_LOCAL_FOLDER),
                ("online_lib.provider_inpx", PROVIDER_INPX),
                ("online_lib.provider_inpx_7z", PROVIDER_INPX_7Z),
                ("online_lib.provider_litres", PROVIDER_LITRES),
                ("online_lib.provider_author_today", PROVIDER_AUTHOR_TODAY),
                ("online_lib.provider_opds", PROVIDER_OPDS),
            )
        for label_key, provider_id in provider_items:
            self.provider_combo.addItem(tr(label_key), provider_id)
        self.provider_combo.setEnabled(not self._editing)
        self.provider_combo.currentIndexChanged.connect(self._on_provider_changed)
        conn_form.addRow(tr("online_lib.lbl_provider"), self.provider_combo)

        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText(tr("online_lib.ph_name"))
        conn_form.addRow(tr("online_lib.lbl_name"), self.name_edit)

        self.url_lbl = QLabel(tr("online_lib.lbl_url"))
        self.url_edit = QLineEdit()
        self.url_edit.setPlaceholderText(tr("online_lib.ph_opds_url"))
        conn_form.addRow(self.url_lbl, self.url_edit)

        self.auth_lbl = QLabel(tr("online_lib.lbl_auth_type"))
        self.auth_combo = QComboBox()
        self.auth_combo.currentIndexChanged.connect(self._on_auth_changed)
        conn_form.addRow(self.auth_lbl, self.auth_combo)

        self.user_lbl = QLabel(tr("online_lib.lbl_username"))
        self.user_edit = QLineEdit()
        self.user_edit.setPlaceholderText(tr("online_lib.ph_username"))
        conn_form.addRow(self.user_lbl, self.user_edit)

        self.secret_lbl = QLabel(tr("online_lib.lbl_secret"))
        self.secret_edit = QLineEdit()
        self.secret_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.secret_edit.textEdited.connect(self._on_secret_manually_edited)
        conn_form.addRow(self.secret_lbl, self.secret_edit)

        self.btn_litres_browser_login = SvgTextButton(
            "litres", tr("online_lib.btn_litres_browser_login"), icon_size=15
        )
        self.btn_litres_browser_login.setProperty("variant", "secondary")
        self.btn_litres_browser_login.clicked.connect(self._on_litres_browser_login)
        if not self._is_embedded_browser_supported():
            self.btn_litres_browser_login.setEnabled(False)
            self.btn_litres_browser_login.setToolTip(tr("online_lib.tip_litres_browser_unavailable"))
        conn_form.addRow("", self.btn_litres_browser_login)

        self.btn_author_today_login = SvgTextButton(
            "author_today", tr("online_lib.btn_at_login"), icon_size=15
        )
        self.btn_author_today_login.setProperty("variant", "secondary")
        self.btn_author_today_login.clicked.connect(self._on_author_today_login)
        conn_form.addRow("", self.btn_author_today_login)

        self.auth_hint_lbl = _WrappingHintLabel("")
        self.auth_hint_lbl.setObjectName("RowDesc")
        conn_form.addRow("", self.auth_hint_lbl)

        self.allow_private_chk = QCheckBox(tr("online_lib.chk_allow_private"))
        self.allow_private_chk.setToolTip(tr("online_lib.tip_allow_private"))
        conn_form.addRow("", self.allow_private_chk)

        self.auto_clean_fb2_chk = QCheckBox(tr("online_lib.chk_auto_clean_fb2"))
        self.auto_clean_fb2_chk.setToolTip(tr("online_lib.tip_auto_clean_fb2"))
        self.auto_clean_fb2_chk.setChecked(True)
        conn_form.addRow("", self.auto_clean_fb2_chk)

        self.include_books_chk = QCheckBox(tr("online_lib.chk_include_books"))
        self.include_books_chk.setToolTip(tr("online_lib.tip_include_books"))
        self.include_books_chk.setChecked(True)
        conn_form.addRow("", self.include_books_chk)

        self.include_comics_chk = QCheckBox(tr("online_lib.chk_include_comics"))
        self.include_comics_chk.setToolTip(tr("online_lib.tip_include_comics"))
        self.include_comics_chk.setChecked(False)
        conn_form.addRow("", self.include_comics_chk)

        self.litres_page_size_lbl = QLabel(tr("online_lib.lbl_litres_page_size"))
        self.litres_page_size_spin = QSpinBox()
        self.litres_page_size_spin.setRange(1, MAX_LITRES_PAGE_SIZE)
        self.litres_page_size_spin.setValue(DEFAULT_LITRES_PAGE_SIZE)
        conn_form.addRow(self.litres_page_size_lbl, self.litres_page_size_spin)

        self.litres_max_pages_lbl = QLabel(tr("online_lib.lbl_litres_max_pages"))
        self.litres_max_pages_spin = QSpinBox()
        self.litres_max_pages_spin.setRange(1, MAX_LITRES_MAX_PAGES)
        self.litres_max_pages_spin.setValue(DEFAULT_MAX_LITRES_PAGES)
        conn_form.addRow(self.litres_max_pages_lbl, self.litres_max_pages_spin)

        self.litres_pagination_hint_lbl = _WrappingHintLabel(tr("online_lib.hint_litres_pagination"))
        self.litres_pagination_hint_lbl.setObjectName("RowDesc")
        conn_form.addRow("", self.litres_pagination_hint_lbl)

        return conn_card

    def _build_storage_card(self) -> QFrame:
        storage_card = QFrame()
        storage_card.setObjectName("SectionCard")
        storage_form = QFormLayout(storage_card)
        storage_form.setContentsMargins(14, 12, 14, 12)
        storage_form.setSpacing(10)
        storage_form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        storage_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        self.format_priority_lbl = QLabel(tr("online_lib.lbl_preferred_format"))
        self.format_priority_combo = QComboBox()
        self.format_priority_combo.addItem(tr("online_lib.fmt_priority_auto"), "")
        for _label, _fmt_val in (
            ("FB2 / FB2.ZIP", "fb2"),
            ("FB3", "fb3"),
            ("EPUB", "epub"),
            ("AZW3", "azw3"),
            ("MOBI", "mobi"),
            ("PRC", "prc"),
            ("AZW", "azw"),
            ("DOCX", "docx"),
            ("TXT", "txt"),
            ("MD", "md"),
            ("CBZ", "cbz"),
            ("CBR", "cbr"),
        ):
            self.format_priority_combo.addItem(_label, _fmt_val)
        storage_form.addRow(self.format_priority_lbl, self.format_priority_combo)

        self.format_priority_hint_lbl = _WrappingHintLabel(tr("online_lib.hint_preferred_format"))
        self.format_priority_hint_lbl.setObjectName("RowDesc")
        storage_form.addRow("", self.format_priority_hint_lbl)

        self.storage_mode_lbl = QLabel(tr("online_lib.lbl_storage_mode"))
        self.storage_mode_combo = QComboBox()
        self.storage_mode_combo.addItem(tr("online_lib.storage_app"), STORAGE_MODE_APP)
        self.storage_mode_combo.addItem(tr("online_lib.storage_custom"), STORAGE_MODE_CUSTOM)
        self.storage_mode_combo.currentIndexChanged.connect(self._on_storage_mode_changed)
        storage_form.addRow(self.storage_mode_lbl, self.storage_mode_combo)

        self.storage_dir_lbl = QLabel(tr("online_lib.lbl_storage_dir"))
        self.storage_dir_row = QFrame()
        storage_dir_lay = QHBoxLayout(self.storage_dir_row)
        storage_dir_lay.setContentsMargins(0, 0, 0, 0)
        storage_dir_lay.setSpacing(8)
        self.storage_dir_edit = QLineEdit()
        self.storage_dir_edit.setPlaceholderText(tr("online_lib.ph_storage_dir"))
        self.storage_dir_edit.textChanged.connect(self._on_inpx_paths_changed)
        storage_dir_lay.addWidget(self.storage_dir_edit, 1)
        self.btn_choose_dir = QPushButton(tr("online_lib.btn_browse"))
        self.btn_choose_dir.clicked.connect(self._choose_storage_dir)
        storage_dir_lay.addWidget(self.btn_choose_dir)
        storage_form.addRow(self.storage_dir_lbl, self.storage_dir_row)

        self.books_dir_lbl = QLabel(tr("online_lib.lbl_inpx_books_dir"))
        self.books_dir_row = QFrame()
        books_dir_lay = QHBoxLayout(self.books_dir_row)
        books_dir_lay.setContentsMargins(0, 0, 0, 0)
        books_dir_lay.setSpacing(8)
        self.books_dir_edit = QLineEdit()
        self.books_dir_edit.setPlaceholderText(tr("online_lib.ph_inpx_books_dir"))
        self.books_dir_edit.textChanged.connect(self._on_inpx_paths_changed)
        books_dir_lay.addWidget(self.books_dir_edit, 1)
        self.btn_choose_books_dir = QPushButton(tr("online_lib.btn_browse"))
        self.btn_choose_books_dir.clicked.connect(self._choose_inpx_books_dir)
        books_dir_lay.addWidget(self.btn_choose_books_dir)
        storage_form.addRow(self.books_dir_lbl, self.books_dir_row)

        self.seven_zip_lbl = QLabel(tr("online_lib.lbl_7z_path"))
        self.seven_zip_row = QFrame()
        seven_zip_lay = QHBoxLayout(self.seven_zip_row)
        seven_zip_lay.setContentsMargins(0, 0, 0, 0)
        seven_zip_lay.setSpacing(8)
        self.seven_zip_edit = QLineEdit()
        self.seven_zip_edit.setPlaceholderText(tr("online_lib.ph_7z_path"))
        seven_zip_lay.addWidget(self.seven_zip_edit, 1)
        self.btn_choose_7z = QPushButton(tr("online_lib.btn_browse"))
        self.btn_choose_7z.clicked.connect(self._choose_7z_executable)
        seven_zip_lay.addWidget(self.btn_choose_7z)
        storage_form.addRow(self.seven_zip_lbl, self.seven_zip_row)

        self._build_flibrary_extra_section(storage_form)

        self.filename_mode_lbl = QLabel(tr("online_lib.lbl_filename_mode"))
        self.filename_mode_combo = QComboBox()
        self.filename_mode_combo.addItem(tr("online_lib.fn_mode_template"), FILENAME_MODE_TEMPLATE)
        self.filename_mode_combo.addItem(tr("online_lib.fn_mode_settings"), FILENAME_MODE_SETTINGS)
        self.filename_mode_combo.addItem(tr("online_lib.fn_mode_original"), FILENAME_MODE_ORIGINAL)
        self.filename_mode_combo.currentIndexChanged.connect(self._on_filename_mode_changed)
        storage_form.addRow(self.filename_mode_lbl, self.filename_mode_combo)

        self.template_lbl = QLabel(tr("online_lib.lbl_path_template"))
        self.template_edit = QLineEdit()
        self.template_edit.setPlaceholderText(DEFAULT_PATH_TEMPLATE)
        self.template_edit.textChanged.connect(self._update_template_preview)
        storage_form.addRow(self.template_lbl, self.template_edit)

        self.template_preview_lbl = _WrappingHintLabel("")
        self.template_preview_lbl.setObjectName("RowDesc")
        storage_form.addRow("", self.template_preview_lbl)

        return storage_card

    def _build_flibrary_extra_section(self, storage_form: QFormLayout) -> None:
        self.flibrary_extra_toggle_btn = QPushButton(f"▸ {tr('online_lib.flibrary_extra_toggle')}")
        self.flibrary_extra_toggle_btn.setCheckable(True)
        self.flibrary_extra_toggle_btn.setChecked(False)
        self.flibrary_extra_toggle_btn.setFlat(True)
        self.flibrary_extra_toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.flibrary_extra_toggle_btn.setStyleSheet(
            "QPushButton { text-align: left; font-weight: 600; padding: 4px 0px; border: none; background: transparent; }"
        )
        self.flibrary_extra_toggle_btn.toggled.connect(self._on_flibrary_extra_toggled)
        storage_form.addRow(self.flibrary_extra_toggle_btn)

        self.flibrary_extra_panel = QFrame()
        self.flibrary_extra_panel.setVisible(False)
        extra_lay = QVBoxLayout(self.flibrary_extra_panel)
        extra_lay.setContentsMargins(8, 4, 0, 4)
        extra_lay.setSpacing(6)

        self.flibrary_extra_hint_lbl = _WrappingHintLabel(tr("online_lib.flibrary_extra_hint"))
        self.flibrary_extra_hint_lbl.setObjectName("RowDesc")
        extra_lay.addWidget(self.flibrary_extra_hint_lbl)

        self._flibrary_extra_rows: dict[str, dict[str, object]] = {}
        for extra_key, lbl_key, ph_key in self._FLIBRARY_EXTRA_SPEC:
            row_widget = QFrame()
            row_lay = QHBoxLayout(row_widget)
            row_lay.setContentsMargins(0, 0, 0, 0)
            row_lay.setSpacing(6)

            chk = QCheckBox(tr(lbl_key))
            chk.setChecked(True)
            chk.setMinimumWidth(175)
            chk.toggled.connect(
                lambda checked, k=extra_key: self._on_extra_row_enabled_changed(k, checked)
            )
            row_lay.addWidget(chk)

            edit = QLineEdit()
            edit.setPlaceholderText(tr(ph_key))
            edit.textChanged.connect(self._refresh_flibrary_extra_status)
            row_lay.addWidget(edit, 1)

            btn_browse = QPushButton("...")
            btn_browse.setFixedWidth(34)
            btn_browse.setToolTip(tr("online_lib.btn_browse"))
            btn_browse.clicked.connect(
                lambda _=False, k=extra_key: self._choose_flibrary_extra_source(k)
            )
            row_lay.addWidget(btn_browse)

            btn_clear = QPushButton("×")
            btn_clear.setFixedWidth(28)
            btn_clear.setToolTip(tr("online_lib.btn_clear_extra"))
            btn_clear.clicked.connect(
                lambda _=False, k=extra_key: self._clear_flibrary_extra_source(k)
            )
            row_lay.addWidget(btn_clear)

            badge = QLabel("")
            badge.setObjectName("RowDesc")
            badge.setMinimumWidth(78)
            badge.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            row_lay.addWidget(badge)

            extra_lay.addWidget(row_widget)
            self._flibrary_extra_rows[extra_key] = {
                "lbl_key": lbl_key,
                "chk": chk,
                "edit": edit,
                "btn_browse": btn_browse,
                "btn_clear": btn_clear,
                "badge": badge,
            }

        extra_actions_row = QHBoxLayout()
        extra_actions_row.setContentsMargins(0, 2, 0, 0)
        extra_actions_row.setSpacing(8)
        self.btn_flibrary_auto_detect = QPushButton(tr("online_lib.btn_flibrary_auto_detect"))
        self.btn_flibrary_auto_detect.setProperty("variant", "secondary")
        self.btn_flibrary_auto_detect.clicked.connect(self._refresh_flibrary_extra_status)
        extra_actions_row.addWidget(self.btn_flibrary_auto_detect)
        extra_actions_row.addStretch(1)
        extra_lay.addLayout(extra_actions_row)

        storage_form.addRow(self.flibrary_extra_panel)

    def _build_footer_row(self) -> QHBoxLayout:
        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)

        self.btn_test = QPushButton(tr("online_lib.btn_test_conn"))
        self.btn_test.setProperty("variant", "secondary")
        self.btn_test.clicked.connect(self._on_test_connection)
        btn_row.addWidget(self.btn_test)

        btn_row.addStretch(1)

        self.btn_cancel = QPushButton(tr("common.cancel"))
        self.btn_cancel.clicked.connect(self.reject)
        btn_row.addWidget(self.btn_cancel)

        self.btn_save = QPushButton(tr("common.save"))
        self.btn_save.setObjectName("AccentButton")
        self.btn_save.setProperty("variant", "primary")
        self.btn_save.clicked.connect(self._on_save)
        btn_row.addWidget(self.btn_save)

        return btn_row
