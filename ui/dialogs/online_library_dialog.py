"""Диалог добавления и редактирования источника сетевой библиотеки (Литрес / OPDS)."""

from __future__ import annotations

import os
import urllib.parse

from PyQt6.QtWidgets import QCheckBox, QDialog, QFileDialog, QLineEdit

from core.flibrary_7z import check_flibrary_collection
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
    FILENAME_MODE_TEMPLATE,
    FLIBRARY_EXTRA_ANNOTATIONS,
    FLIBRARY_EXTRA_COMPILATIONS,
    FLIBRARY_EXTRA_COVERS_DIR,
    FLIBRARY_EXTRA_IMAGES_DIR,
    FLIBRARY_EXTRA_REVIEWS_DIR,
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
    LibrarySourceConfig,
    OnlineLibraryCredentials,
)
from core.workers import BackgroundTaskWorker, stop_qthread_safely
from ui.dialogs.author_today_login_dialog import AuthorTodayLoginDialog
from ui.dialogs.common import apply_themed_dialog_style
from ui.dialogs.litres_login_dialog import (
    LITRES_LOGIN_START_URL,
    LitresLoginDialog,
    is_embedded_browser_supported,
)
from ui.dialogs.online_library_dialog_flibrary import OnlineLibraryDialogFlibraryMixin
from ui.dialogs.online_library_dialog_ui import OnlineLibraryDialogUiMixin
from ui.dialogs.online_library_dialog_validation import OnlineLibraryDialogValidationMixin
from ui.dialogs.online_library_dialog_widgets import (
    _EphemeralCredentials,
    _generate_source_id,
    _WrappingHintLabel,
)

__all__ = [
    "OnlineLibrarySourceDialog",
    "_EphemeralCredentials",
    "_WrappingHintLabel",
    "_generate_source_id",
]


class OnlineLibrarySourceDialog(
    OnlineLibraryDialogUiMixin,
    OnlineLibraryDialogFlibraryMixin,
    OnlineLibraryDialogValidationMixin,
    QDialog,
):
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

    def _is_embedded_browser_supported(self) -> bool:
        return is_embedded_browser_supported()

    def _check_flibrary_collection(self, *args, **kwargs):
        return check_flibrary_collection(*args, **kwargs)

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
        is_custom = (
            is_file_based
            or str(self.storage_mode_combo.currentData() or STORAGE_MODE_APP) == STORAGE_MODE_CUSTOM
        )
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
