"""Миксин валидации, предпросмотра шаблона и проверки соединения для диалога источника."""

from __future__ import annotations

import os
import zipfile

from core.i18n import tr
from core.online_libraries import (
    AUTH_BASIC,
    AUTH_NONE,
    AUTH_WEB_SESSION,
    DEFAULT_AUTHOR_TODAY_URL,
    DEFAULT_FORMAT_PRIORITY,
    DEFAULT_LITRES_PAGE_SIZE,
    DEFAULT_LITRES_URL,
    DEFAULT_MAX_LITRES_PAGES,
    DEFAULT_PATH_TEMPLATE,
    FILENAME_MODE_TEMPLATE,
    FLIBRARY_EXTRA_ANNOTATIONS,
    FLIBRARY_EXTRA_COMPILATIONS,
    FLIBRARY_EXTRA_DIR_KEYS,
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
    LitresLibraryProvider,
    RemoteBook,
    build_format_priority,
    create_provider,
    extract_litres_sid,
    parse_cookie_header,
    render_book_relative_path,
    validate_path_template,
)
from core.workers import BackgroundTaskWorker
from ui.dialogs.online_library_dialog_widgets import _EphemeralCredentials, _generate_source_id


class OnlineLibraryDialogValidationMixin:
    """Сбор и валидация полей источника, предпросмотр шаблона и фоновый тест соединения."""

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

    def _validate_inpx_storage(
        self,
        custom_dir: str,
        *,
        is_inpx_7z: bool,
    ) -> tuple[str, dict[str, str], tuple[str, ...]] | None:
        if not custom_dir:
            self._set_status(tr("online_lib.err_empty_inpx_path"), "err")
            self.storage_dir_edit.setFocus()
            return None
        expanded_inpx = os.path.expanduser(custom_dir)
        if not os.path.isfile(expanded_inpx):
            self._set_status(tr("online_lib.err_inpx_not_found"), "err")
            self.storage_dir_edit.setFocus()
            return None
        if not expanded_inpx.lower().endswith(".inpx"):
            self._set_status(tr("online_lib.err_inpx_not_inpx"), "err")
            self.storage_dir_edit.setFocus()
            return None
        books_dir = self.books_dir_edit.text().strip()
        if books_dir and not os.path.isdir(os.path.expanduser(books_dir)):
            self._set_status(tr("online_lib.err_books_dir_not_found"), "err")
            self.books_dir_edit.setFocus()
            return None
        if not is_inpx_7z:
            return books_dir, {}, ()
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
                return None
        return books_dir, extra_sources_raw, extra_disabled_raw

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
            inpx_res = self._validate_inpx_storage(custom_dir, is_inpx_7z=is_inpx_7z)
            if inpx_res is None:
                return None, None
            books_dir, extra_sources_raw, extra_disabled_raw = inpx_res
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

    def _test_inpx_source(self, src: LibrarySourceConfig) -> tuple[bool, str]:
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

    def _test_flibrary_source(self, src: LibrarySourceConfig) -> tuple[bool, str]:
        info = self._check_flibrary_collection(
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
                return self._test_inpx_source(src)

            if src.provider_type == PROVIDER_INPX_7Z:
                return self._test_flibrary_source(src)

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
