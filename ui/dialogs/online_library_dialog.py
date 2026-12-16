"""Диалог добавления и редактирования источника сетевой библиотеки (Литрес / OPDS)."""

from __future__ import annotations

import os
import re
import urllib.parse
import uuid
import zipfile

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QVBoxLayout,
)

from core.flibrary_7z import check_flibrary_collection, resolve_flibrary_extra_sources
from core.i18n import tr
from core.online_libraries import (
    AUTH_BASIC,
    AUTH_BEARER,
    AUTH_NONE,
    AUTH_WEB_SESSION,
    DEFAULT_AUTHOR_TODAY_URL,
    DEFAULT_FORMAT_PRIORITY,
    DEFAULT_LITRES_PAGE_SIZE,
    DEFAULT_LITRES_URL,
    DEFAULT_MAX_LITRES_PAGES,
    DEFAULT_PATH_TEMPLATE,
    FILENAME_MODE_ORIGINAL,
    FILENAME_MODE_SETTINGS,
    FILENAME_MODE_TEMPLATE,
    FLIBRARY_EXTRA_ANNOTATIONS,
    FLIBRARY_EXTRA_COMPILATIONS,
    FLIBRARY_EXTRA_COVERS_DIR,
    FLIBRARY_EXTRA_DIR_KEYS,
    FLIBRARY_EXTRA_IMAGES_DIR,
    FLIBRARY_EXTRA_REVIEWS_DIR,
    MAX_LITRES_MAX_PAGES,
    MAX_LITRES_PAGE_SIZE,
    MEDIA_TYPE_COMIC,
    MEDIA_TYPE_TEXT,
    PROVIDER_AUTHOR_TODAY,
    PROVIDER_INPX,
    PROVIDER_INPX_7Z,
    PROVIDER_LITRES,
    PROVIDER_LOCAL_FOLDER,
    PROVIDER_OPDS,
    STORAGE_MODE_APP,
    STORAGE_MODE_CUSTOM,
    VALID_FLIBRARY_EXTRA_KEYS,
    LibrarySourceConfig,
    LitresLibraryProvider,
    OnlineLibraryCredentials,
    RemoteBook,
    build_format_priority,
    create_provider,
    extract_litres_sid,
    parse_cookie_header,
    render_book_relative_path,
    sanitize_source_id,
    validate_path_template,
)
from core.workers import BackgroundTaskWorker, stop_qthread_safely
from ui.dialogs.author_today_login_dialog import AuthorTodayLoginDialog
from ui.dialogs.common import apply_themed_dialog_style
from ui.dialogs.litres_login_dialog import (
    LITRES_LOGIN_START_URL,
    LitresLoginDialog,
    is_embedded_browser_supported,
)
from ui.svg_icons import SvgTextButton


class _EphemeralCredentials(OnlineLibraryCredentials):
    """Временное хранилище секретов в памяти для кнопки «Проверить соединение»."""

    def __init__(
        self,
        source_id: str,
        secret: str | None,
        fallback: OnlineLibraryCredentials | None = None,
    ):
        self._mem: dict[tuple[str, str], str] = {}
        self._source_id = sanitize_source_id(source_id)
        self._fallback = fallback
        super().__init__(
            saver_fn=self._save_mem,
            loader_fn=self._load_mem,
            availability_fn=lambda: True,
        )
        if secret is not None:
            self._mem[(self._source_id, "secret")] = secret

    def _save_mem(self, account: str, secret: str) -> bool:
        self._mem[(account, "raw")] = secret
        return True

    def _load_mem(self, account: str) -> str:
        if (account, "raw") in self._mem:
            return self._mem[(account, "raw")]
        if self._fallback is not None:
            val = self._fallback._load_fn(account)
            return str(val) if val else ""
        return ""

    def load_secret(self, source_id: str, kind: str = "secret") -> str:
        sid = sanitize_source_id(source_id)
        if (sid, kind) in self._mem:
            return self._mem[(sid, kind)]
        if self._fallback is not None:
            return self._fallback.load_secret(sid, kind=kind)
        return ""

    def save_secret(self, source_id: str, secret: str, kind: str = "secret") -> bool:
        sid = sanitize_source_id(source_id)
        self._mem[(sid, kind)] = str(secret or "")
        return True


def _generate_source_id(provider_type: str, name: str, existing_ids: set[str]) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "_", str(name or "").strip().lower()).strip("_")[:20]
    base = sanitize_source_id(f"{provider_type}_{slug}" if slug else provider_type)
    if base not in existing_ids:
        return base
    for idx in range(2, 100):
        cand = sanitize_source_id(f"{base}_{idx}")
        if cand not in existing_ids:
            return cand
    return sanitize_source_id(f"{provider_type}_{uuid.uuid4().hex[:8]}")


class _WrappingHintLabel(QLabel):
    """Многострочная подпись с пересчётом минимальной высоты внутри QFormLayout."""

    def __init__(self, text: str = "", parent=None):
        super().__init__(text, parent)
        sp = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        sp.setHeightForWidth(True)
        self.setSizePolicy(sp)
        self.setWordWrap(True)
        self._sync_min_height()

    def _sync_min_height(self) -> None:
        if not self.text():
            if self.minimumHeight() != 0:
                self.setMinimumHeight(0)
            return
        w = self.width()
        if w <= 0:
            parent = self.parentWidget()
            if parent is not None and parent.width() > 200:
                w = max(240, parent.width() - 200)
            else:
                w = 340
        h = self.heightForWidth(w)
        if h > 0 and self.minimumHeight() != h:
            self.setMinimumHeight(h)
            self.updateGeometry()

    def setText(self, text: str | None) -> None:
        super().setText(text or "")
        self._sync_min_height()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._sync_min_height()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._sync_min_height()


class OnlineLibrarySourceDialog(QDialog):
    """Модальное окно настройки источника сетевой библиотеки (Литрес или OPDS)."""

    _FLIBRARY_EXTRA_SPEC: tuple[tuple[str, str, str], ...] = (
        (FLIBRARY_EXTRA_COVERS_DIR, "online_lib.extra_covers_dir", "online_lib.ph_extra_covers_dir"),
        (FLIBRARY_EXTRA_IMAGES_DIR, "online_lib.extra_images_dir", "online_lib.ph_extra_images_dir"),
        (FLIBRARY_EXTRA_ANNOTATIONS, "online_lib.extra_annotations", "online_lib.ph_extra_annotations"),
        (FLIBRARY_EXTRA_COMPILATIONS, "online_lib.extra_compilations", "online_lib.ph_extra_compilations"),
        (FLIBRARY_EXTRA_REVIEWS_DIR, "online_lib.extra_reviews_dir", "online_lib.ph_extra_reviews_dir"),
    )

    def __init__(
        self,
        parent=None,
        *,
        source: LibrarySourceConfig | None = None,
        existing_ids: set[str] | None = None,
        default_path_template: str = DEFAULT_PATH_TEMPLATE,
        credentials: OnlineLibraryCredentials | None = None,
    ):
        super().__init__(parent)
        self._editing = source is not None
        self._initial_source = source
        self._existing_ids = set(existing_ids or set())
        self._default_path_template = (
            str(default_path_template or DEFAULT_PATH_TEMPLATE).strip() or DEFAULT_PATH_TEMPLATE
        )
        self._credentials = credentials or OnlineLibraryCredentials()
        self._test_worker: BackgroundTaskWorker | None = None
        self._captured_web_session: dict | None = None

        self.result_source: LibrarySourceConfig | None = None
        self.result_secret: str | None = None
        self.result_web_session: dict | None = None

        self.setWindowTitle(
            tr("online_lib.dlg_edit_title") if self._editing else tr("online_lib.dlg_add_title")
        )
        self.setMinimumWidth(560)
        self.setModal(True)

        self._build_ui()
        self._populate_initial()
        apply_themed_dialog_style(self, parent)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(12)

        # --- Карточка основных параметров и авторизации ---
        conn_card = QFrame()
        conn_card.setObjectName("SectionCard")
        conn_form = QFormLayout(conn_card)
        conn_form.setContentsMargins(14, 12, 14, 12)
        conn_form.setSpacing(10)
        conn_form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        conn_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        self.provider_combo = QComboBox()
        self.provider_combo.addItem(tr("online_lib.provider_local_folder"), PROVIDER_LOCAL_FOLDER)
        self.provider_combo.addItem(tr("online_lib.provider_inpx"), PROVIDER_INPX)
        self.provider_combo.addItem(tr("online_lib.provider_inpx_7z"), PROVIDER_INPX_7Z)
        self.provider_combo.addItem(tr("online_lib.provider_litres"), PROVIDER_LITRES)
        self.provider_combo.addItem(tr("online_lib.provider_author_today"), PROVIDER_AUTHOR_TODAY)
        self.provider_combo.addItem(tr("online_lib.provider_opds"), PROVIDER_OPDS)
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
        if not is_embedded_browser_supported():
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

        root.addWidget(conn_card)

        # --- Карточка хранения и структуры папок ---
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

        # --- Сворачиваемая секция дополнительных источников FLibrary ---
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
            chk.toggled.connect(lambda checked, k=extra_key: self._on_extra_row_enabled_changed(k, checked))
            row_lay.addWidget(chk)

            edit = QLineEdit()
            edit.setPlaceholderText(tr(ph_key))
            edit.textChanged.connect(self._refresh_flibrary_extra_status)
            row_lay.addWidget(edit, 1)

            btn_browse = QPushButton("...")
            btn_browse.setFixedWidth(34)
            btn_browse.setToolTip(tr("online_lib.btn_browse"))
            btn_browse.clicked.connect(lambda _=False, k=extra_key: self._choose_flibrary_extra_source(k))
            row_lay.addWidget(btn_browse)

            btn_clear = QPushButton("×")
            btn_clear.setFixedWidth(28)
            btn_clear.setToolTip(tr("online_lib.btn_clear_extra"))
            btn_clear.clicked.connect(lambda _=False, k=extra_key: self._clear_flibrary_extra_source(k))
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

        root.addWidget(storage_card)

        # --- Строка статуса проверки / валидации ---
        self.status_lbl = _WrappingHintLabel("")
        self.status_lbl.setObjectName("RowDesc")
        root.addWidget(self.status_lbl)

        # --- Кнопки действий ---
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

        root.addLayout(btn_row)

    def _populate_initial(self) -> None:
        src = self._initial_source
        if src is not None:
            idx = self.provider_combo.findData(src.provider_type)
            if idx >= 0:
                self.provider_combo.setCurrentIndex(idx)
            self._rebuild_auth_options(src.provider_type)
            self.name_edit.setText(src.name)
            self.url_edit.setText(src.url)
            a_idx = self.auth_combo.findData(src.auth_type)
            if a_idx >= 0:
                self.auth_combo.setCurrentIndex(a_idx)
            self.user_edit.setText(src.username)
            self.allow_private_chk.setChecked(bool(src.allow_private_ips))
            self.auto_clean_fb2_chk.setChecked(bool(src.auto_clean_fb2))
            self.include_books_chk.setChecked(MEDIA_TYPE_TEXT in (src.include_media_types or (MEDIA_TYPE_TEXT,)))
            self.include_comics_chk.setChecked(MEDIA_TYPE_COMIC in (src.include_media_types or ()))
            self.litres_page_size_spin.setValue(int(getattr(src, "litres_page_size", DEFAULT_LITRES_PAGE_SIZE)))
            self.litres_max_pages_spin.setValue(int(getattr(src, "litres_max_pages", DEFAULT_MAX_LITRES_PAGES)))
            self._select_format_priority_combo(src.format_priority)

            s_idx = self.storage_mode_combo.findData(src.storage_mode)
            if s_idx >= 0:
                self.storage_mode_combo.setCurrentIndex(s_idx)
            self.storage_dir_edit.setText(src.custom_dir)
            self.books_dir_edit.setText(getattr(src, "books_dir", "") or "")
            self.seven_zip_edit.setText(getattr(src, "seven_zip_path", "") or "")
            extra_map = getattr(src, "extra_sources", {}) or {}
            disabled_set = set(getattr(src, "extra_sources_disabled", ()) or ())
            for extra_key, row in self._flibrary_extra_rows.items():
                chk: QCheckBox = row["chk"]  # type: ignore[assignment]
                edit: QLineEdit = row["edit"]  # type: ignore[assignment]
                is_enabled = extra_key not in disabled_set
                chk.blockSignals(True)
                edit.blockSignals(True)
                chk.setChecked(is_enabled)
                edit.setText(str(extra_map.get(extra_key) or ""))
                chk.blockSignals(False)
                edit.blockSignals(False)
                self._apply_extra_row_enabled_state(extra_key, is_enabled)

            f_idx = self.filename_mode_combo.findData(src.filename_mode)
            if f_idx >= 0:
                self.filename_mode_combo.setCurrentIndex(f_idx)
            self.template_edit.setText(src.path_template or self._default_path_template)
        else:
            self._rebuild_auth_options(PROVIDER_LOCAL_FOLDER)
            self.name_edit.setText(tr("online_lib.default_name_local_folder"))
            self.url_edit.clear()
            self.books_dir_edit.clear()
            self.seven_zip_edit.clear()
            for extra_key, row in self._flibrary_extra_rows.items():
                chk = row["chk"]  # type: ignore[assignment]
                edit = row["edit"]  # type: ignore[assignment]
                chk.blockSignals(True)
                edit.blockSignals(True)
                chk.setChecked(True)
                edit.clear()
                chk.blockSignals(False)
                edit.blockSignals(False)
                self._apply_extra_row_enabled_state(extra_key, True)
            self.include_books_chk.setChecked(True)
            self.include_comics_chk.setChecked(True)
            self.litres_page_size_spin.setValue(DEFAULT_LITRES_PAGE_SIZE)
            self.litres_max_pages_spin.setValue(DEFAULT_MAX_LITRES_PAGES)
            self.template_edit.setText(self._default_path_template)

        self._on_auth_changed()
        self._on_storage_mode_changed()
        self._on_filename_mode_changed()
        self._update_template_preview()
        self._refresh_flibrary_extra_status()

    def _select_format_priority_combo(self, format_priority: tuple[str, ...] | None) -> None:
        self._preserve_custom_format_priority = False
        fmts = tuple(str(f).strip().lower().lstrip(".") for f in (format_priority or ()) if str(f or "").strip())
        if not fmts or fmts == DEFAULT_FORMAT_PRIORITY:
            self.format_priority_combo.setCurrentIndex(0)
            return
        first = "fb2" if fmts[0] == "fb2.zip" else fmts[0]
        idx = self.format_priority_combo.findData(first)
        if idx >= 0:
            self.format_priority_combo.setCurrentIndex(idx)
        else:
            self._preserve_custom_format_priority = True
            self.format_priority_combo.setCurrentIndex(0)

    def _current_provider_type(self) -> str:
        return str(self.provider_combo.currentData() or PROVIDER_LITRES)

    def _rebuild_auth_options(self, provider_type: str) -> None:
        self.auth_combo.blockSignals(True)
        self.auth_combo.clear()
        if provider_type == PROVIDER_LITRES:
            self.auth_combo.addItem(tr("online_lib.auth_web_session"), AUTH_WEB_SESSION)
        elif provider_type == PROVIDER_AUTHOR_TODAY:
            self.auth_combo.addItem(tr("online_lib.auth_bearer"), AUTH_BEARER)
        elif provider_type in (PROVIDER_LOCAL_FOLDER, PROVIDER_INPX, PROVIDER_INPX_7Z):
            self.auth_combo.addItem(tr("online_lib.auth_none"), AUTH_NONE)
        else:
            self.auth_combo.addItem(tr("online_lib.auth_none"), AUTH_NONE)
            self.auth_combo.addItem(tr("online_lib.auth_basic"), AUTH_BASIC)
            self.auth_combo.addItem(tr("online_lib.auth_bearer"), AUTH_BEARER)
        self.auth_combo.setEnabled(self.auth_combo.count() > 1)
        self.auth_combo.blockSignals(False)

        is_opds = provider_type == PROVIDER_OPDS
        is_at = provider_type == PROVIDER_AUTHOR_TODAY
        is_litres = provider_type == PROVIDER_LITRES
        is_local = provider_type == PROVIDER_LOCAL_FOLDER
        is_inpx = provider_type in (PROVIDER_INPX, PROVIDER_INPX_7Z)
        is_inpx_7z = provider_type == PROVIDER_INPX_7Z
        is_file_based = is_local or is_inpx

        self.url_lbl.setVisible(not is_file_based)
        self.url_edit.setVisible(not is_file_based)
        self.auth_lbl.setVisible(not is_file_based)
        self.auth_combo.setVisible(not is_file_based)
        self.allow_private_chk.setVisible(is_opds)
        self.auto_clean_fb2_chk.setVisible(is_at)
        self.include_books_chk.setVisible(is_local)
        self.include_comics_chk.setVisible(is_opds or is_litres or is_local)
        self.litres_page_size_lbl.setVisible(is_litres)
        self.litres_page_size_spin.setVisible(is_litres)
        self.litres_max_pages_lbl.setVisible(is_litres)
        self.litres_max_pages_spin.setVisible(is_litres)
        self.litres_pagination_hint_lbl.setVisible(is_litres)
        show_fmt_pref = is_litres or is_opds
        self.format_priority_lbl.setVisible(show_fmt_pref)
        self.format_priority_combo.setVisible(show_fmt_pref)
        self.format_priority_hint_lbl.setVisible(show_fmt_pref)
        self.storage_mode_lbl.setVisible(not is_file_based)
        self.storage_mode_combo.setVisible(not is_file_based)
        self.books_dir_lbl.setVisible(is_inpx)
        self.books_dir_row.setVisible(is_inpx)
        self.seven_zip_lbl.setVisible(is_inpx_7z)
        self.seven_zip_row.setVisible(is_inpx_7z)
        self.flibrary_extra_toggle_btn.setVisible(is_inpx_7z)
        self.flibrary_extra_panel.setVisible(is_inpx_7z and self.flibrary_extra_toggle_btn.isChecked())
        self.filename_mode_lbl.setVisible(not is_inpx)
        self.filename_mode_combo.setVisible(not is_inpx)
        if is_inpx_7z:
            self._refresh_flibrary_extra_status()
        if is_inpx:
            self.storage_dir_lbl.setText(tr("online_lib.lbl_inpx_path"))
            self.storage_dir_edit.setPlaceholderText(tr("online_lib.ph_inpx_path"))
            self.btn_test.setText(tr("online_lib.btn_check_inpx"))
        elif is_local:
            self.storage_dir_lbl.setText(tr("online_lib.lbl_local_folder_dir"))
            self.storage_dir_edit.setPlaceholderText(tr("online_lib.ph_storage_dir"))
            self.btn_test.setText(tr("online_lib.btn_check_folder"))
        else:
            self.storage_dir_lbl.setText(tr("online_lib.lbl_storage_dir"))
            self.storage_dir_edit.setPlaceholderText(tr("online_lib.ph_storage_dir"))
            self.btn_test.setText(tr("online_lib.btn_test_conn"))
        if is_opds:
            self.url_lbl.setText(tr("online_lib.lbl_opds_url"))
            self.url_edit.setPlaceholderText(tr("online_lib.ph_opds_url"))
        elif is_at:
            self.url_lbl.setText(tr("online_lib.lbl_at_url"))
            self.url_edit.setPlaceholderText(DEFAULT_AUTHOR_TODAY_URL)
        elif is_litres:
            self.url_lbl.setText(tr("online_lib.lbl_litres_url"))
            self.url_edit.setPlaceholderText(DEFAULT_LITRES_URL)

    def _on_provider_changed(self) -> None:
        ptype = self._current_provider_type()
        self._rebuild_auth_options(ptype)
        if not self._editing:
            cur_name = self.name_edit.text().strip()
            default_names = {
                "",
                tr("online_lib.default_name_litres"),
                tr("online_lib.default_name_at"),
                tr("online_lib.default_name_opds"),
                tr("online_lib.default_name_local_folder"),
                tr("online_lib.default_name_inpx"),
                tr("online_lib.default_name_inpx_7z"),
            }
            if ptype == PROVIDER_LITRES:
                if cur_name in default_names:
                    self.name_edit.setText(tr("online_lib.default_name_litres"))
                self.url_edit.setText(DEFAULT_LITRES_URL)
            elif ptype == PROVIDER_AUTHOR_TODAY:
                if cur_name in default_names:
                    self.name_edit.setText(tr("online_lib.default_name_at"))
                self.url_edit.setText(DEFAULT_AUTHOR_TODAY_URL)
            elif ptype == PROVIDER_LOCAL_FOLDER:
                if cur_name in default_names:
                    self.name_edit.setText(tr("online_lib.default_name_local_folder"))
                self.url_edit.clear()
                self.include_books_chk.setChecked(True)
                self.include_comics_chk.setChecked(True)
            elif ptype == PROVIDER_INPX:
                if cur_name in default_names:
                    self.name_edit.setText(tr("online_lib.default_name_inpx"))
                self.url_edit.clear()
            elif ptype == PROVIDER_INPX_7Z:
                if cur_name in default_names:
                    self.name_edit.setText(tr("online_lib.default_name_inpx_7z"))
                self.url_edit.clear()
            else:
                if cur_name in default_names:
                    self.name_edit.setText(tr("online_lib.default_name_opds"))
                if self.url_edit.text().strip() in (DEFAULT_LITRES_URL, DEFAULT_AUTHOR_TODAY_URL):
                    self.url_edit.clear()
        self._on_auth_changed()
        self._on_storage_mode_changed()
        self._on_filename_mode_changed()

    def _on_auth_changed(self) -> None:
        ptype = self._current_provider_type()
        is_local = ptype == PROVIDER_LOCAL_FOLDER
        is_inpx = ptype in (PROVIDER_INPX, PROVIDER_INPX_7Z)
        is_file_based = is_local or is_inpx
        auth_type = AUTH_NONE if is_file_based else str(self.auth_combo.currentData() or AUTH_NONE)
        show_user = (not is_file_based) and auth_type == AUTH_BASIC
        show_secret = (not is_file_based) and auth_type != AUTH_NONE
        show_browser_login = ptype == PROVIDER_LITRES and auth_type == AUTH_WEB_SESSION
        show_at_login = ptype == PROVIDER_AUTHOR_TODAY and auth_type == AUTH_BEARER

        self.user_lbl.setVisible(show_user)
        self.user_edit.setVisible(show_user)
        self.secret_lbl.setVisible(show_secret)
        self.secret_edit.setVisible(show_secret)
        self.btn_litres_browser_login.setVisible(show_browser_login)
        self.btn_author_today_login.setVisible(show_at_login)

        if is_local:
            self.auth_hint_lbl.setText(tr("online_lib.hint_local_folder"))
            self.auth_hint_lbl.setVisible(True)
        elif ptype == PROVIDER_INPX:
            self.auth_hint_lbl.setText(tr("online_lib.hint_inpx"))
            self.auth_hint_lbl.setVisible(True)
        elif ptype == PROVIDER_INPX_7Z:
            self.auth_hint_lbl.setText(tr("online_lib.hint_inpx_7z"))
            self.auth_hint_lbl.setVisible(True)
        elif auth_type == AUTH_WEB_SESSION:
            self.secret_lbl.setText(tr("online_lib.lbl_sid_cookie"))
            self.secret_edit.setPlaceholderText(
                tr("online_lib.ph_secret_keep") if self._editing else tr("online_lib.ph_sid_cookie")
            )
            self.auth_hint_lbl.setText(tr("online_lib.hint_litres_session"))
            self.auth_hint_lbl.setVisible(True)
        elif auth_type == AUTH_BEARER:
            self.secret_lbl.setText(tr("online_lib.lbl_token"))
            self.secret_edit.setPlaceholderText(
                tr("online_lib.ph_secret_keep") if self._editing else tr("online_lib.ph_token")
            )
            self.auth_hint_lbl.setText(
                tr("online_lib.hint_at_session") if ptype == PROVIDER_AUTHOR_TODAY else tr("online_lib.hint_keyring")
            )
            self.auth_hint_lbl.setVisible(True)
        elif auth_type == AUTH_BASIC:
            self.secret_lbl.setText(tr("online_lib.lbl_password"))
            self.secret_edit.setPlaceholderText(
                tr("online_lib.ph_secret_keep") if self._editing else tr("online_lib.ph_password")
            )
            self.auth_hint_lbl.setText(tr("online_lib.hint_keyring"))
            self.auth_hint_lbl.setVisible(True)
        else:
            self.auth_hint_lbl.setText("")
            self.auth_hint_lbl.setVisible(False)

    def _on_storage_mode_changed(self) -> None:
        is_file_based = self._current_provider_type() in (
            PROVIDER_LOCAL_FOLDER,
            PROVIDER_INPX,
            PROVIDER_INPX_7Z,
        )
        is_custom = is_file_based or str(self.storage_mode_combo.currentData() or STORAGE_MODE_APP) == STORAGE_MODE_CUSTOM
        self.storage_dir_lbl.setVisible(is_custom)
        self.storage_dir_row.setVisible(is_custom)

    def _on_filename_mode_changed(self) -> None:
        if self._current_provider_type() in (PROVIDER_INPX, PROVIDER_INPX_7Z):
            self.template_lbl.setVisible(False)
            self.template_edit.setVisible(False)
            self.template_preview_lbl.setVisible(False)
            return
        mode = str(self.filename_mode_combo.currentData() or FILENAME_MODE_TEMPLATE)
        is_template = mode == FILENAME_MODE_TEMPLATE
        is_original = mode == FILENAME_MODE_ORIGINAL
        self.template_lbl.setVisible(is_template)
        self.template_edit.setVisible(is_template)
        self.template_preview_lbl.setVisible(is_template or is_original)
        if is_template:
            self._update_template_preview()
        elif is_original:
            self.template_preview_lbl.setProperty("status", "")
            self.template_preview_lbl.setText(tr("online_lib.preview_original_path"))
            st = self.template_preview_lbl.style()
            if st is not None:
                st.unpolish(self.template_preview_lbl)
                st.polish(self.template_preview_lbl)

    def _on_secret_manually_edited(self, _text: str) -> None:
        self._captured_web_session = None

    def _on_litres_browser_login(self) -> None:
        if not is_embedded_browser_supported():
            self._set_status(tr("online_lib.tip_litres_browser_unavailable"), "err")
            return
        raw_url = self.url_edit.text().strip()
        parsed = urllib.parse.urlsplit(raw_url) if raw_url else None
        if parsed and parsed.scheme == "https" and parsed.path not in ("", "/"):
            start_url = raw_url
        else:
            start_url = LITRES_LOGIN_START_URL
        dlg = LitresLoginDialog(self, start_url=start_url)
        try:
            if dlg.exec() == dlg.DialogCode.Accepted and dlg.result_session_payload:
                self._captured_web_session = dict(dlg.result_session_payload)
                self.secret_edit.setText(dlg.result_sid)
                self._set_status(
                    tr("online_lib.litres_login_ok", user=dlg.result_user_name or "OK"),
                    "ok",
                )
        finally:
            dlg.deleteLater()

    def _on_author_today_login(self) -> None:
        base_url = self.url_edit.text().strip() or DEFAULT_AUTHOR_TODAY_URL
        dlg = AuthorTodayLoginDialog(self, base_url=base_url)
        try:
            if dlg.exec() == dlg.DialogCode.Accepted and dlg.result_token:
                self.secret_edit.setText(dlg.result_token)
                self._set_status(tr("online_lib.at_login_ok"), "ok")
        finally:
            dlg.deleteLater()

    def _choose_storage_dir(self) -> None:
        ptype = self._current_provider_type()
        cur = self.storage_dir_edit.text().strip()
        if ptype in (PROVIDER_INPX, PROVIDER_INPX_7Z):
            start = os.path.dirname(cur) if cur else os.path.expanduser("~")
            chosen, _flt = QFileDialog.getOpenFileName(
                self,
                tr("online_lib.dlg_choose_inpx"),
                start,
                tr("online_lib.filter_inpx"),
            )
            if chosen:
                self.storage_dir_edit.setText(chosen)
            return
        start = cur or os.path.expanduser("~")
        chosen = QFileDialog.getExistingDirectory(self, tr("online_lib.dlg_choose_dir"), start)
        if chosen:
            self.storage_dir_edit.setText(chosen)

    def _choose_inpx_books_dir(self) -> None:
        cur = self.books_dir_edit.text().strip()
        inpx_cur = self.storage_dir_edit.text().strip()
        start = cur or (os.path.dirname(inpx_cur) if inpx_cur else os.path.expanduser("~"))
        chosen = QFileDialog.getExistingDirectory(
            self,
            tr("online_lib.dlg_choose_inpx_books_dir"),
            start,
        )
        if chosen:
            self.books_dir_edit.setText(chosen)

    def _choose_7z_executable(self) -> None:
        cur = self.seven_zip_edit.text().strip()
        start = os.path.dirname(cur) if cur else os.path.expanduser("~")
        chosen, _flt = QFileDialog.getOpenFileName(
            self,
            tr("online_lib.dlg_choose_7z"),
            start,
        )
        if chosen:
            self.seven_zip_edit.setText(chosen)

    def _on_flibrary_extra_toggled(self, checked: bool) -> None:
        is_inpx_7z = self._current_provider_type() == PROVIDER_INPX_7Z
        self.flibrary_extra_panel.setVisible(bool(checked) and is_inpx_7z)
        self._refresh_flibrary_extra_status()

    def _on_inpx_paths_changed(self) -> None:
        if self._current_provider_type() == PROVIDER_INPX_7Z:
            self._refresh_flibrary_extra_status()

    def _apply_extra_row_enabled_state(self, key: str, checked: bool) -> None:
        row = self._flibrary_extra_rows.get(key)
        if not row:
            return
        row["edit"].setEnabled(bool(checked))  # type: ignore[union-attr]
        row["btn_browse"].setEnabled(bool(checked))  # type: ignore[union-attr]
        row["btn_clear"].setEnabled(bool(checked))  # type: ignore[union-attr]

    def _on_extra_row_enabled_changed(self, key: str, checked: bool) -> None:
        self._apply_extra_row_enabled_state(key, checked)
        self._refresh_flibrary_extra_status()

    def _choose_flibrary_extra_source(self, key: str) -> None:
        row = self._flibrary_extra_rows.get(key)
        if not row:
            return
        edit: QLineEdit = row["edit"]  # type: ignore[assignment]
        name = tr(str(row["lbl_key"]))
        cur = edit.text().strip()
        books_cur = self.books_dir_edit.text().strip()
        inpx_cur = self.storage_dir_edit.text().strip()
        fallback_dir = books_cur or (os.path.dirname(inpx_cur) if inpx_cur else os.path.expanduser("~"))
        if key in FLIBRARY_EXTRA_DIR_KEYS:
            start = cur or fallback_dir
            chosen = QFileDialog.getExistingDirectory(
                self,
                tr("online_lib.dlg_choose_extra_dir", name=name),
                start,
            )
        else:
            start = os.path.dirname(cur) if cur else fallback_dir
            chosen, _flt = QFileDialog.getOpenFileName(
                self,
                tr("online_lib.dlg_choose_extra_file", name=name),
                start,
                tr("online_lib.filter_extra_archives"),
            )
        if chosen:
            edit.setText(chosen)

    def _clear_flibrary_extra_source(self, key: str) -> None:
        row = self._flibrary_extra_rows.get(key)
        if row:
            row["edit"].clear()  # type: ignore[union-attr]

    def _collect_flibrary_extra_raw(self) -> tuple[dict[str, str], tuple[str, ...]]:
        extra_sources: dict[str, str] = {}
        disabled: list[str] = []
        for key in VALID_FLIBRARY_EXTRA_KEYS:
            row = self._flibrary_extra_rows.get(key)
            if not row:
                continue
            chk: QCheckBox = row["chk"]  # type: ignore[assignment]
            edit: QLineEdit = row["edit"]  # type: ignore[assignment]
            if not chk.isChecked():
                disabled.append(key)
            raw_val = edit.text().strip()
            if raw_val:
                extra_sources[key] = raw_val
        return extra_sources, tuple(disabled)

    def _refresh_flibrary_extra_status(self) -> None:
        if not hasattr(self, "_flibrary_extra_rows"):
            return
        inpx_path = self.storage_dir_edit.text().strip()
        books_dir = self.books_dir_edit.text().strip()
        extra_sources, disabled = self._collect_flibrary_extra_raw()
        resolved = resolve_flibrary_extra_sources(
            os.path.expanduser(inpx_path) if inpx_path else "",
            books_dir=os.path.expanduser(books_dir) if books_dir else "",
            extra_sources=extra_sources,
            extra_sources_disabled=disabled,
        )
        status_map = {
            "auto": (tr("online_lib.extra_status_auto"), "ok"),
            "manual": (tr("online_lib.extra_status_manual"), "ok"),
            "disabled": (tr("online_lib.extra_status_disabled"), ""),
            "missing": (tr("online_lib.extra_status_missing"), ""),
            "invalid": (tr("online_lib.extra_status_invalid"), "err"),
        }
        found_count = 0
        for key, row in self._flibrary_extra_rows.items():
            info = resolved.get(key)
            mode = info.mode if info is not None else "missing"
            if info is not None and info.exists:
                found_count += 1
            text, prop = status_map.get(mode, (tr("online_lib.extra_status_missing"), ""))
            badge: QLabel = row["badge"]  # type: ignore[assignment]
            badge.setText(text)
            badge.setToolTip(info.path if (info is not None and info.path) else "")
            badge.setProperty("status", prop)
            st = badge.style()
            if st is not None:
                st.unpolish(badge)
                st.polish(badge)
        arrow = "▾" if self.flibrary_extra_toggle_btn.isChecked() else "▸"
        if inpx_path or extra_sources:
            title = tr(
                "online_lib.flibrary_extra_toggle_summary",
                found=found_count,
                total=len(VALID_FLIBRARY_EXTRA_KEYS),
            )
        else:
            title = tr("online_lib.flibrary_extra_toggle")
        self.flibrary_extra_toggle_btn.setText(f"{arrow} {title}")

    def _update_template_preview(self) -> None:
        tpl = self.template_edit.text().strip() or DEFAULT_PATH_TEMPLATE
        ok, err = validate_path_template(tpl)
        if not ok:
            self.template_preview_lbl.setProperty("status", "err")
            self.template_preview_lbl.setText(tr("online_lib.err_template", error=err))
        else:
            sample = RemoteBook(
                source_id="preview",
                remote_id="1",
                title=tr("online_lib.sample_title"),
                authors=(tr("online_lib.sample_author"),),
                series=tr("online_lib.sample_series"),
                series_index="1",
            )
            sub_parts, stem, ext = render_book_relative_path(
                sample,
                ext_or_format="fb2",
                path_template=tpl,
            )
            rel = "/".join(list(sub_parts) + [f"{stem}{ext}"])
            self.template_preview_lbl.setProperty("status", "")
            self.template_preview_lbl.setText(tr("online_lib.preview_path", path=rel))
        st = self.template_preview_lbl.style()
        if st is not None:
            st.unpolish(self.template_preview_lbl)
            st.polish(self.template_preview_lbl)

    def _set_status(self, text: str, status: str = "") -> None:
        self.status_lbl.setText(text)
        self.status_lbl.setProperty("status", status)
        st = self.status_lbl.style()
        if st is not None:
            st.unpolish(self.status_lbl)
            st.polish(self.status_lbl)

    def _collect_and_validate(self) -> tuple[LibrarySourceConfig | None, str | None]:
        ptype = self._current_provider_type()
        is_local = ptype == PROVIDER_LOCAL_FOLDER
        is_inpx = ptype in (PROVIDER_INPX, PROVIDER_INPX_7Z)
        is_inpx_7z = ptype == PROVIDER_INPX_7Z
        is_file_based = is_local or is_inpx
        name = self.name_edit.text().strip()
        if not name:
            self._set_status(tr("online_lib.err_empty_name"), "err")
            self.name_edit.setFocus()
            return None, None

        url = "" if is_file_based else self.url_edit.text().strip()
        if ptype == PROVIDER_LITRES and not url:
            url = DEFAULT_LITRES_URL
        elif ptype == PROVIDER_AUTHOR_TODAY and not url:
            url = DEFAULT_AUTHOR_TODAY_URL
        if not is_file_based and not url:
            self._set_status(tr("online_lib.err_empty_url"), "err")
            self.url_edit.setFocus()
            return None, None

        auth_type = AUTH_NONE if is_file_based else str(self.auth_combo.currentData() or AUTH_NONE)
        username = self.user_edit.text().strip() if auth_type == AUTH_BASIC else ""
        raw_secret = "" if is_file_based else self.secret_edit.text().strip()

        if auth_type == AUTH_WEB_SESSION and raw_secret:
            cookies = parse_cookie_header(raw_secret)
            if not extract_litres_sid(cookies) and not cookies:
                self._set_status(tr("online_lib.err_invalid_sid"), "err")
                self.secret_edit.setFocus()
                return None, None

        storage_mode = (
            STORAGE_MODE_CUSTOM
            if is_file_based
            else str(self.storage_mode_combo.currentData() or STORAGE_MODE_APP)
        )
        custom_dir = self.storage_dir_edit.text().strip()
        if is_inpx:
            if not custom_dir:
                self._set_status(tr("online_lib.err_empty_inpx_path"), "err")
                self.storage_dir_edit.setFocus()
                return None, None
            expanded_inpx = os.path.expanduser(custom_dir)
            if not os.path.isfile(expanded_inpx):
                self._set_status(tr("online_lib.err_inpx_not_found"), "err")
                self.storage_dir_edit.setFocus()
                return None, None
            if not expanded_inpx.lower().endswith(".inpx"):
                self._set_status(tr("online_lib.err_inpx_not_inpx"), "err")
                self.storage_dir_edit.setFocus()
                return None, None
            books_dir = self.books_dir_edit.text().strip()
            if books_dir and not os.path.isdir(os.path.expanduser(books_dir)):
                self._set_status(tr("online_lib.err_books_dir_not_found"), "err")
                self.books_dir_edit.setFocus()
                return None, None
            if is_inpx_7z:
                extra_sources_raw, extra_disabled_raw = self._collect_flibrary_extra_raw()
                disabled_set = set(extra_disabled_raw)
                for extra_key, raw_path in extra_sources_raw.items():
                    if extra_key in disabled_set:
                        continue
                    expanded = os.path.expanduser(raw_path)
                    ok_exists = (
                        os.path.isdir(expanded)
                        if extra_key in FLIBRARY_EXTRA_DIR_KEYS
                        else os.path.isfile(expanded)
                    )
                    if not ok_exists:
                        row = self._flibrary_extra_rows.get(extra_key)
                        lbl_name = tr(str(row["lbl_key"])) if row else extra_key
                        self.flibrary_extra_toggle_btn.setChecked(True)
                        self._set_status(tr("online_lib.err_extra_source_not_found", name=lbl_name), "err")
                        if row:
                            row["edit"].setFocus()  # type: ignore[union-attr]
                        return None, None
            else:
                extra_sources_raw, extra_disabled_raw = {}, ()
        else:
            books_dir = ""
            extra_sources_raw, extra_disabled_raw = {}, ()
            if storage_mode == STORAGE_MODE_CUSTOM and not custom_dir:
                self._set_status(tr("online_lib.err_empty_storage_dir"), "err")
                self.storage_dir_edit.setFocus()
                return None, None
            if is_local and not os.path.isdir(os.path.expanduser(custom_dir)):
                self._set_status(tr("online_lib.err_folder_not_found"), "err")
                self.storage_dir_edit.setFocus()
                return None, None

        local_media_types: list[str] = []
        if is_local:
            if self.include_books_chk.isChecked():
                local_media_types.append(MEDIA_TYPE_TEXT)
            if self.include_comics_chk.isChecked():
                local_media_types.append(MEDIA_TYPE_COMIC)
            if not local_media_types:
                self._set_status(tr("online_lib.err_empty_media_types"), "err")
                return None, None

        filename_mode = (
            FILENAME_MODE_TEMPLATE
            if is_inpx
            else str(self.filename_mode_combo.currentData() or FILENAME_MODE_TEMPLATE)
        )
        path_template = (
            self._default_path_template
            if is_inpx
            else (self.template_edit.text().strip() or DEFAULT_PATH_TEMPLATE)
        )
        if not is_inpx and filename_mode == FILENAME_MODE_TEMPLATE:
            ok_tpl, tpl_err = validate_path_template(path_template)
            if not ok_tpl:
                self._set_status(tr("online_lib.err_template", error=tpl_err), "err")
                self.template_edit.setFocus()
                return None, None

        if self._editing and self._initial_source is not None:
            source_id = self._initial_source.source_id
            last_sync_ts = self._initial_source.last_sync_ts
            base_format_priority = self._initial_source.format_priority
            enabled = self._initial_source.enabled
        else:
            source_id = _generate_source_id(ptype, name, self._existing_ids)
            last_sync_ts = 0.0
            base_format_priority = DEFAULT_FORMAT_PRIORITY
            enabled = True

        if ptype in (PROVIDER_LITRES, PROVIDER_OPDS):
            selected_fmt = str(self.format_priority_combo.currentData() or "").strip().lower()
            if selected_fmt:
                format_priority = build_format_priority(selected_fmt)
            elif (
                self._editing
                and self._initial_source is not None
                and getattr(self, "_preserve_custom_format_priority", False)
            ):
                format_priority = base_format_priority
            else:
                format_priority = DEFAULT_FORMAT_PRIORITY
        else:
            format_priority = base_format_priority

        if is_local:
            inc_media = tuple(local_media_types)
        elif ptype in (PROVIDER_OPDS, PROVIDER_LITRES) and self.include_comics_chk.isChecked():
            inc_media = (MEDIA_TYPE_TEXT, MEDIA_TYPE_COMIC)
        else:
            inc_media = (MEDIA_TYPE_TEXT,)

        seven_zip_path = self.seven_zip_edit.text().strip() if is_inpx_7z else ""

        src = LibrarySourceConfig(
            source_id=source_id,
            provider_type=ptype,
            name=name,
            enabled=enabled,
            url=url,
            auth_type=auth_type,
            username=username,
            storage_mode=storage_mode,
            custom_dir=custom_dir if storage_mode == STORAGE_MODE_CUSTOM else "",
            path_template=path_template,
            filename_mode=filename_mode,
            format_priority=format_priority,
            allow_private_ips=bool(self.allow_private_chk.isChecked()) if ptype == PROVIDER_OPDS else False,
            auto_clean_fb2=(bool(self.auto_clean_fb2_chk.isChecked()) if ptype == PROVIDER_AUTHOR_TODAY else True),
            include_media_types=inc_media,
            litres_page_size=(
                int(self.litres_page_size_spin.value())
                if ptype == PROVIDER_LITRES
                else (
                    int(self._initial_source.litres_page_size)
                    if self._editing and self._initial_source is not None
                    else DEFAULT_LITRES_PAGE_SIZE
                )
            ),
            litres_max_pages=(
                int(self.litres_max_pages_spin.value())
                if ptype == PROVIDER_LITRES
                else (
                    int(self._initial_source.litres_max_pages)
                    if self._editing and self._initial_source is not None
                    else DEFAULT_MAX_LITRES_PAGES
                )
            ),
            seven_zip_path=seven_zip_path,
            books_dir=books_dir if is_inpx else "",
            extra_sources=extra_sources_raw if is_inpx_7z else {},
            extra_sources_disabled=extra_disabled_raw if is_inpx_7z else (),
            last_sync_ts=last_sync_ts,
        )

        if auth_type == AUTH_NONE:
            secret_to_save: str | None = ""
        elif raw_secret:
            secret_to_save = raw_secret
        elif self._editing:
            secret_to_save = None
        else:
            secret_to_save = ""

        return src, secret_to_save

    def _on_test_connection(self) -> None:
        if self._test_worker is not None and self._test_worker.isRunning():
            return
        src, secret = self._collect_and_validate()
        if src is None:
            return

        self.btn_test.setEnabled(False)
        self.btn_save.setEnabled(False)
        self._set_status(tr("online_lib.status_testing"), "info")

        creds = _EphemeralCredentials(
            src.source_id,
            secret,
            fallback=self._credentials if self._editing else None,
        )
        captured_ws = (
            dict(self._captured_web_session)
            if (
                src.provider_type == PROVIDER_LITRES
                and src.auth_type == AUTH_WEB_SESSION
                and isinstance(self._captured_web_session, dict)
            )
            else None
        )

        def _run():
            if src.provider_type == PROVIDER_INPX:
                inpx_path = os.path.expanduser(src.custom_dir)
                try:
                    with zipfile.ZipFile(inpx_path, "r") as zf:
                        inp_files = [n for n in zf.namelist() if n.lower().endswith(".inp")]
                except zipfile.BadZipFile:
                    return False, tr("online_lib.test_inpx_invalid")
                except OSError as exc:
                    return False, str(exc)
                if not inp_files:
                    return False, tr("online_lib.test_inpx_empty")
                return True, tr("online_lib.test_inpx_ok", count=len(inp_files))

            if src.provider_type == PROVIDER_INPX_7Z:
                info = check_flibrary_collection(
                    os.path.expanduser(src.custom_dir),
                    seven_zip_path=src.seven_zip_path,
                    books_dir=os.path.expanduser(src.books_dir) if src.books_dir else "",
                    extra_sources=src.extra_sources,
                    extra_sources_disabled=src.extra_sources_disabled,
                )
                if not info.ok:
                    parts: list[str] = []
                    if not info.inpx_exists:
                        parts.append(tr("online_lib.err_inpx_not_found"))
                    if not info.seven_zip_path:
                        parts.append(tr("online_lib.test_7z_missing"))
                    return False, "; ".join(parts) or tr("common.error")
                details = tr(
                    "online_lib.test_inpx_7z_ok",
                    archives=info.archives_7z_count,
                    covers=info.covers_zip_count,
                    images=info.images_zip_count,
                    jxl=tr("common.yes") if info.jxl_available else tr("common.no"),
                )
                extra_names: list[str] = []
                for ex_key, short_key in (
                    (FLIBRARY_EXTRA_ANNOTATIONS, "online_lib.extra_short_annotations"),
                    (FLIBRARY_EXTRA_COMPILATIONS, "online_lib.extra_short_compilations"),
                    (FLIBRARY_EXTRA_REVIEWS_DIR, "online_lib.extra_short_reviews"),
                ):
                    ex_info = info.extra_sources.get(ex_key)
                    if ex_info is not None and ex_info.exists:
                        extra_names.append(tr(short_key))
                if extra_names:
                    details += tr("online_lib.test_inpx_7z_extra_suffix", extras=", ".join(extra_names))
                return True, details

            provider = create_provider(src, credentials=creds)
            if isinstance(provider, LitresLibraryProvider):
                if src.auth_type == AUTH_WEB_SESSION:
                    if captured_ws and str(captured_ws.get("sid") or "").strip():
                        provider.save_web_session(
                            captured_ws.get("cookies")
                            if isinstance(captured_ws.get("cookies"), dict)
                            else None,
                            sid=str(captured_ws.get("sid") or ""),
                            user_name=str(captured_ws.get("user_name") or ""),
                            extra_headers=(
                                captured_ws.get("extra_headers")
                                if isinstance(captured_ws.get("extra_headers"), dict)
                                else None
                            ),
                            catalog_endpoint=str(captured_ws.get("catalog_endpoint") or ""),
                        )
                    elif secret:
                        provider.import_cookie_header(secret)
            return provider.check_session()

        worker = BackgroundTaskWorker(_run, parent=self)
        self._test_worker = worker
        worker.finished_task.connect(self._on_test_finished)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def _on_test_finished(self, res, err) -> None:
        self._test_worker = None
        self.btn_test.setEnabled(True)
        self.btn_save.setEnabled(True)
        if err is not None:
            self._set_status(tr("online_lib.test_fail", error=str(err)), "err")
            return
        ok, msg = res if isinstance(res, tuple) and len(res) == 2 else (bool(res), "")
        if ok:
            self._set_status(tr("online_lib.test_ok", details=msg or "OK"), "ok")
        else:
            self._set_status(tr("online_lib.test_fail", error=msg or tr("common.error")), "err")

    def _on_save(self) -> None:
        src, secret = self._collect_and_validate()
        if src is None:
            return
        self.result_source = src
        self.result_secret = secret
        self.result_web_session = (
            dict(self._captured_web_session)
            if (
                src.provider_type == PROVIDER_LITRES
                and src.auth_type == AUTH_WEB_SESSION
                and isinstance(self._captured_web_session, dict)
            )
            else None
        )
        self.accept()

    def closeEvent(self, event) -> None:
        if self._test_worker is not None:
            stop_qthread_safely(self._test_worker, timeout_ms=1500)
            self._test_worker = None
        super().closeEvent(event)

    def reject(self) -> None:
        if self._test_worker is not None:
            stop_qthread_safely(self._test_worker, timeout_ms=1500)
            self._test_worker = None
        super().reject()
