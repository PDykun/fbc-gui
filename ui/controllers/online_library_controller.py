"""Тонкий фасад контроллера сетевых библиотек (Литрес, OPDS) во вкладке «Библиотека»."""

from __future__ import annotations

import os

from PyQt6.QtCore import QObject, QTimer, QUrl
from PyQt6.QtGui import QAction, QDesktopServices
from PyQt6.QtWidgets import QFileDialog, QMenu, QWidget

from core.i18n import tr
from core.library_services import build_shelf_membership_list
from core.logger import get_logger
from core.online_libraries import (
    AUTH_NONE,
    DEFAULT_PATH_TEMPLATE,
    MEDIA_TYPE_COMIC,
    MEDIA_TYPE_TEXT,
    PROVIDER_OPDS,
    LibrarySourceConfig,
    LocalDeleteSummary,
    LocalOrganizeSummary,
    OnlineLibraryCatalogIndex,
    OnlineLibraryCredentials,
    RemoteBook,
    apply_local_book_edit_and_sync,
    convert_local_cbr_to_cbz_and_sync,
    delete_local_folder_books,
    is_strict_format_priority,
    load_local_book_for_edit,
    organize_local_folder_books,
    resolve_source_storage_dir,
)
from core.online_libraries.export_import import (
    apply_libraries_import,
    export_libraries_config,
    parse_libraries_import_file,
)
from core.online_libraries.services import (
    apply_source_credentials,
    build_online_import_entry,
    can_write_back_local_book,
    describe_download_summary,
    find_online_source_by_id,
    is_book_downloadable,
    is_inpx_source,
    is_local_cbr_book,
    is_local_folder_source,
    load_online_library_sources,
    make_online_book_tracker_row,
    mark_source_synced,
    migrate_legacy_inpx_setting,
    remove_online_source_from_settings,
    serialize_online_library_sources,
    sort_online_library_sources,
    summarize_selected_books,
    upsert_online_source,
)
from ui.controllers.library_subcontrollers import OnlineLibraryController
from ui.controllers.online_library_task_runner import (
    OnlineLibraryDownloadWorker as OnlineLibraryDownloadWorker,
)
from ui.controllers.online_library_task_runner import (
    OnlineLibrarySyncWorker as OnlineLibrarySyncWorker,
)
from ui.controllers.online_library_task_runner import (
    OnlineLibraryTaskRunner,
)
from ui.controllers.online_library_view import (
    _ROLE_ONLINE_RAW_TITLE as _ROLE_ONLINE_RAW_TITLE,
)
from ui.controllers.online_library_view import (
    _ROLE_REMOTE_ID as _ROLE_REMOTE_ID,
)
from ui.controllers.online_library_view import (
    ONLINE_RAIL_WIDTH_COLLAPSED as ONLINE_RAIL_WIDTH_COLLAPSED,
)
from ui.controllers.online_library_view import (
    ONLINE_RAIL_WIDTH_EXPANDED as ONLINE_RAIL_WIDTH_EXPANDED,
)
from ui.controllers.online_library_view import (
    OnlineLibraryViewMixin,
)
from ui.dialogs import (
    BookEditDialog,
    OnlineLibrarySourceDialog,
    show_themed_confirm,
    show_themed_message,
)
from ui.dialogs.library_dialogs import BackupImportModeDialog, make_color_dot_icon
from ui.pages.library_page import (
    LIB_SOURCE_VIEW_EMPTY,
    LIB_SOURCE_VIEW_LOCAL,
    LIB_SOURCE_VIEW_ONLINE,
)
from ui.svg_icons import SvgTextButton

logger = get_logger("online_library_controller")

ONLINE_CATALOG_DB_FILENAME = "online_libraries_cache.sqlite"


class OnlineLibraryControllerMixin(OnlineLibraryViewMixin):
    """Тонкий координатор вкладки «Библиотека» для управления сетевыми и локальными источниками."""

    def _ensure_online_library_state(self) -> None:
        if not hasattr(self, "_online_catalog_index"):
            self._online_catalog_index: OnlineLibraryCatalogIndex | None = None
        if not hasattr(self, "_online_credentials"):
            self._online_credentials = OnlineLibraryCredentials()
        if not hasattr(self, "_active_library_source_id"):
            saved_src = str(
                (getattr(self, "app_settings", None) or {}).get("online_libraries_active_source") or ""
            ).strip()
            self._active_library_source_id: str = saved_src
        if not hasattr(self, "_online_rail_buttons"):
            self._online_rail_buttons: dict[str, SvgTextButton] = {}
        if not hasattr(self, "_online_books_by_rid"):
            self._online_books_by_rid: dict[str, RemoteBook] = {}
        if not hasattr(self, "_online_checked_rids"):
            self._online_checked_rids: set[str] = set()
        if not hasattr(self, "_online_lib_sync_worker"):
            self._online_lib_sync_worker: OnlineLibrarySyncWorker | None = None
        if not hasattr(self, "_online_lib_dl_worker"):
            self._online_lib_dl_worker: OnlineLibraryDownloadWorker | None = None
        if not hasattr(self, "_online_lib_bg_worker"):
            self._online_lib_bg_worker = None
        if not hasattr(self, "_online_lib_preview_workers"):
            self._online_lib_preview_workers = set()
        if not hasattr(self, "_online_preview_req_id"):
            self._online_preview_req_id = 0
        if not hasattr(self, "_online_current_book"):
            self._online_current_book: RemoteBook | None = None

    def _get_online_controller(self) -> OnlineLibraryController:
        ctrl = getattr(self, "_online_subcontroller", None)
        if ctrl is None:
            ctrl = OnlineLibraryController(self)
            self._online_subcontroller = ctrl
        return ctrl

    def _get_online_library_task_runner(self) -> OnlineLibraryTaskRunner:
        return self._get_online_controller().get_task_runner()

    def _online_catalog_db_path(self) -> str:
        return os.path.join(getattr(self, "base_dir", "."), ONLINE_CATALOG_DB_FILENAME)

    def _get_online_catalog_index(self) -> OnlineLibraryCatalogIndex:
        return self._get_online_controller().get_catalog_index()

    def _close_online_catalog_index(self) -> None:
        self._get_online_controller().close_catalog_index()

    def _get_online_library_sources(self) -> list[LibrarySourceConfig]:
        return load_online_library_sources(self.app_settings)

    def _save_online_library_sources(self, sources: list[LibrarySourceConfig]) -> None:
        self.app_settings["online_libraries"] = serialize_online_library_sources(sources)
        self.save_app_settings()

    def _get_online_source_by_id(self, source_id: str) -> LibrarySourceConfig | None:
        return find_online_source_by_id(self._get_online_library_sources(), source_id)

    def _is_online_library_busy(self) -> bool:
        return self._get_online_library_task_runner().is_busy()

    def _select_library_source(self, source_id: str, *, preserve_checks: bool = False) -> None:
        self._ensure_online_library_state()
        self._flush_online_card_note_save()
        sid = str(source_id or "").strip()
        src = self._get_online_source_by_id(sid) if sid else None
        if src is None:
            sorted_all = sort_online_library_sources(self._get_online_library_sources())
            if sorted_all:
                src = sorted_all[0]
                sid = src.source_id
            else:
                sid = ""

        self._active_library_source_id = sid
        app_settings = getattr(self, "app_settings", None)
        if isinstance(app_settings, dict):
            prev_saved = str(app_settings.get("online_libraries_active_source") or "").strip()
            if prev_saved != sid:
                app_settings["online_libraries_active_source"] = sid
                if hasattr(self, "save_app_settings"):
                    self.save_app_settings()
        if not preserve_checks:
            self._online_checked_rids.clear()
        self._update_library_rail_active_styles()

        stack = getattr(self, "lib_source_stack", None)
        if stack is None:
            return

        if src is None:
            stack.setCurrentIndex(LIB_SOURCE_VIEW_EMPTY)
        elif is_inpx_source(src):
            stack.setCurrentIndex(LIB_SOURCE_VIEW_LOCAL)
            if hasattr(self, "_on_inpx_source_selected"):
                self._on_inpx_source_selected(src)
        else:
            stack.setCurrentIndex(LIB_SOURCE_VIEW_ONLINE)
            self._refresh_online_books_view()
            db_path = self._online_catalog_db_path()
            if os.path.isfile(db_path):
                def _verify_files(s_id=sid, path=db_path) -> dict[str, int]:
                    return OnlineLibraryCatalogIndex(path).verify_local_files(s_id)

                def _on_verified(stats: dict[str, int], s_id=sid) -> None:
                    if getattr(self, "_closing", False):
                        return
                    cleared = int(stats.get("cleared", 0)) if isinstance(stats, dict) else 0
                    if cleared > 0 and getattr(self, "_active_library_source_id", "") == s_id:
                        self._refresh_online_books_view()

                self._get_online_library_task_runner().start_verify_task(
                    _verify_files,
                    on_done=_on_verified,
                    on_error=lambda err, s_id=sid: logger.debug(
                        "Не удалось сверить локальные файлы источника %s: %s", s_id, err
                    ),
                )

    def _refresh_online_library_view_on_show(self, *, preserve_checks: bool = False) -> None:
        self._ensure_online_library_state()
        app_settings = getattr(self, "app_settings", None)
        if isinstance(app_settings, dict):
            migrated = migrate_legacy_inpx_setting(
                app_settings,
                default_name=tr("online_lib.default_name_inpx"),
            )
            if migrated and hasattr(self, "save_app_settings"):
                self.save_app_settings()
            saved_sid = str(app_settings.get("online_libraries_active_source") or "").strip()
            if not self._active_library_source_id or self._active_library_source_id == "local":
                self._active_library_source_id = saved_sid
        self._rebuild_library_source_rail()
        self._select_library_source(self._active_library_source_id, preserve_checks=preserve_checks)

    def _notify_online_toast(self, text: str, kind: str = "info") -> None:
        if hasattr(self, "show_toast"):
            self.show_toast(text, kind=kind)

    def _apply_source_secret(
        self,
        source: LibrarySourceConfig,
        secret: str | None,
        *,
        web_session: dict | None = None,
    ) -> bool:
        self._ensure_online_library_state()
        persisted = apply_source_credentials(
            source,
            self._online_credentials,
            secret,
            web_session=web_session,
        )
        if not persisted:
            self._notify_online_toast(tr("online_lib.warn_keyring_session_only"), kind="warning")
        return persisted

    def _can_auto_sync_source(self, source: LibrarySourceConfig | None) -> bool:
        """Возвращает True, если источник готов к автоматическому сканированию/синхронизации."""
        if source is None or is_inpx_source(source):
            return False
        if is_local_folder_source(source):
            folder = str(source.custom_dir or "").strip()
            return bool(folder and os.path.isdir(folder))
        if source.provider_type == PROVIDER_OPDS:
            return bool(str(source.url or "").strip())
        if source.auth_type == AUTH_NONE:
            return True
        creds = getattr(self, "_online_credentials", None)
        if creds is None:
            return False
        return bool(
            creds.has_credentials(source.source_id)
            or creds.load_session_json(source.source_id)
        )

    def _add_online_library_source(self) -> None:
        self._ensure_online_library_state()
        if self._is_online_library_busy():
            show_themed_message(self, tr("common.info"), tr("online_lib.warn_busy"), "info")
            return
        sources = self._get_online_library_sources()
        existing_ids = {s.source_id for s in sources}
        default_tpl = str(
            self.app_settings.get("online_libraries_path_template", DEFAULT_PATH_TEMPLATE) or DEFAULT_PATH_TEMPLATE
        )
        dlg = OnlineLibrarySourceDialog(
            self,
            source=None,
            existing_ids=existing_ids,
            default_path_template=default_tpl,
            credentials=self._online_credentials,
        )
        try:
            if dlg.exec() == dlg.DialogCode.Accepted and dlg.result_source is not None:
                new_src = dlg.result_source
                self._apply_source_secret(
                    new_src,
                    dlg.result_secret,
                    web_session=getattr(dlg, "result_web_session", None),
                )
                self._save_online_library_sources(upsert_online_source(sources, new_src))
                self._rebuild_library_source_rail()
                self._select_library_source(new_src.source_id)
                self._notify_online_toast(tr("online_lib.toast_source_added", name=new_src.name), kind="success")
                if self._can_auto_sync_source(new_src) and not self._is_online_library_busy():
                    self._sync_active_online_source()
        finally:
            dlg.deleteLater()

    def _edit_active_online_source(self) -> None:
        self._ensure_online_library_state()
        if self._is_online_library_busy():
            show_themed_message(self, tr("common.info"), tr("online_lib.warn_busy"), "info")
            return
        src = self._get_online_source_by_id(self._active_library_source_id)
        if src is None:
            return
        sources = self._get_online_library_sources()
        existing_ids = {s.source_id for s in sources}
        default_tpl = str(
            self.app_settings.get("online_libraries_path_template", DEFAULT_PATH_TEMPLATE) or DEFAULT_PATH_TEMPLATE
        )
        dlg = OnlineLibrarySourceDialog(
            self,
            source=src,
            existing_ids=existing_ids,
            default_path_template=default_tpl,
            credentials=self._online_credentials,
        )
        try:
            if dlg.exec() == dlg.DialogCode.Accepted and dlg.result_source is not None:
                updated = dlg.result_source
                local_scan_needed = is_local_folder_source(updated) and (
                    str(updated.custom_dir or "").strip() != str(src.custom_dir or "").strip()
                    or tuple(updated.include_media_types or ()) != tuple(src.include_media_types or ())
                )
                self._apply_source_secret(
                    updated,
                    dlg.result_secret,
                    web_session=getattr(dlg, "result_web_session", None),
                )
                self._save_online_library_sources(upsert_online_source(sources, updated))
                self._rebuild_library_source_rail()
                self._select_library_source(updated.source_id)
                self._notify_online_toast(tr("online_lib.toast_source_saved", name=updated.name), kind="success")
                if local_scan_needed and self._can_auto_sync_source(updated) and not self._is_online_library_busy():
                    self._sync_active_online_source()
        finally:
            dlg.deleteLater()

    def _delete_active_online_source(self) -> None:
        self._ensure_online_library_state()
        if self._is_online_library_busy():
            show_themed_message(self, tr("common.info"), tr("online_lib.warn_busy"), "info")
            return
        src = self._get_online_source_by_id(self._active_library_source_id)
        if src is None:
            return
        if not show_themed_confirm(
            self,
            tr("online_lib.confirm_delete_title"),
            tr("online_lib.confirm_delete_msg", name=src.name),
        ):
            return

        remove_online_source_from_settings(self.app_settings, src.source_id)
        self.save_app_settings()
        self._online_credentials.clear_source_credentials(src.source_id)
        try:
            self._get_online_catalog_index().delete_source(src.source_id)
        except Exception as exc:
            logger.warning("Не удалось очистить кэш удалённого источника: %s", exc)

        self._online_books_by_rid.clear()
        self._online_checked_rids.clear()
        cur_book = getattr(self, "_online_current_book", None)
        if cur_book is not None and cur_book.source_id == src.source_id:
            self._online_current_book = None
        dirty_book = getattr(self, "_online_dirty_note_book", None)
        if dirty_book is not None and dirty_book.source_id == src.source_id:
            self._online_dirty_note_book = None

        next_sid = str(self.app_settings.get("online_libraries_active_source") or "").strip()
        self._active_library_source_id = next_sid
        self._rebuild_library_source_rail()
        self._select_library_source(next_sid)
        self._notify_online_toast(tr("online_lib.toast_source_deleted", name=src.name), kind="info")

    def _open_active_online_folder(self) -> None:
        self._ensure_online_library_state()
        src = self._get_online_source_by_id(self._active_library_source_id)
        if src is None:
            return
        folder = resolve_source_storage_dir(src, getattr(self, "base_dir", "."))
        os.makedirs(folder, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(folder))

    def _sync_active_online_source(self) -> None:
        self._ensure_online_library_state()
        if self._is_online_library_busy():
            return
        src = self._get_online_source_by_id(self._active_library_source_id)
        if src is None:
            return

        status_key = "online_lib.status_scanning" if is_local_folder_source(src) else "online_lib.status_syncing"
        self._set_online_busy_ui(True, tr(status_key, name=src.name))
        prog = getattr(self, "online_lib_progress_bar", None)
        if prog is not None:
            prog.setRange(0, 0)

        self._get_online_library_task_runner().start_sync(
            src,
            self._online_credentials,
            db_path=self._online_catalog_db_path() if is_local_folder_source(src) else "",
            on_progress=self._on_online_sync_progress,
            on_done=self._on_online_sync_done,
            on_error=self._on_online_sync_error,
        )

    def _on_online_sync_done(
        self,
        source_id: str,
        books: list[RemoteBook],
        sync_result,
        was_cancelled: bool = False,
    ) -> None:
        if getattr(self, "_closing", False):
            return
        self._set_online_busy_ui(False)

        if was_cancelled:
            self._notify_online_toast(tr("online_lib.status_cancelled"), kind="info")
            self._refresh_online_books_view()
            return

        index = self._get_online_catalog_index()
        stats = index.upsert_books(source_id, books, prune_missing=True)
        index.verify_local_files(source_id)
        synced_src = self._get_online_source_by_id(source_id)
        if synced_src is not None and not is_local_folder_source(synced_src) and not is_inpx_source(synced_src):
            try:
                storage_root = resolve_source_storage_dir(synced_src, getattr(self, "base_dir", "."))
                raw_tokens = self.app_settings.get("filename_tokens")
                fn_tokens = raw_tokens if isinstance(raw_tokens, list) else None
                fn_mode = str(self.app_settings.get("filename_mode", "default") or "default")
                index.reconcile_existing_files(
                    synced_src,
                    storage_root,
                    filename_tokens=fn_tokens,
                    app_filename_mode=fn_mode,
                )
            except Exception as exc:
                logger.debug("Не удалось сопоставить локальные файлы источника %s: %s", source_id, exc)

        sources = mark_source_synced(self._get_online_library_sources(), source_id)
        self._save_online_library_sources(sources)

        self._refresh_online_books_view()
        self._notify_online_toast(
            tr(
                "online_lib.toast_sync_done",
                total=len(books),
                added=stats.get("added", 0),
                updated=stats.get("updated", 0),
            ),
            kind="success",
        )

    def _on_online_sync_error(self, err: str) -> None:
        if getattr(self, "_closing", False):
            return
        self._set_online_busy_ui(False)
        self._refresh_online_books_view()
        show_themed_message(self, tr("common.error"), tr("online_lib.err_sync", error=err), "error")

    def _download_selected_online_books(self) -> None:
        self._ensure_online_library_state()
        src = self._get_online_source_by_id(self._active_library_source_id)
        if src is None:
            return
        allow_comics = MEDIA_TYPE_COMIC in (src.include_media_types or ())
        selection = summarize_selected_books(
            self._get_selected_online_books(),
            allow_comics=allow_comics,
            preferred_formats=src.format_priority,
        )
        if not selection.downloadable:
            self._notify_online_toast(tr("online_lib.msg_nothing_to_download"), kind="info")
            return
        self._start_online_download(src, selection.downloadable)

    def _download_all_online_books(self) -> None:
        self._ensure_online_library_state()
        src = self._get_online_source_by_id(self._active_library_source_id)
        if src is None:
            return
        media_types = tuple(src.include_media_types or (MEDIA_TYPE_TEXT,))
        allow_comics = MEDIA_TYPE_COMIC in media_types
        strict_fmt = is_strict_format_priority(src.format_priority)
        index = self._get_online_catalog_index()
        res = index.search(
            src.source_id,
            "",
            media_types=media_types,
            status_filter="all" if strict_fmt else "cloud",
            limit=5000 if strict_fmt else 500,
        )
        raw_books = list(res.get("items") or [])
        books = [
            b
            for b in raw_books
            if is_book_downloadable(
                b,
                allow_comics=allow_comics,
                preferred_formats=src.format_priority,
            )
        ]
        if not books:
            self._notify_online_toast(tr("online_lib.msg_nothing_to_download"), kind="info")
            return
        if len(books) > 25:
            if not show_themed_confirm(
                self,
                tr("online_lib.confirm_dl_all_title"),
                tr("online_lib.confirm_dl_all_msg", count=len(books), name=src.name),
            ):
                return
        self._start_online_download(src, books)

    def _start_online_download(self, source: LibrarySourceConfig, books: list[RemoteBook]) -> None:
        if self._is_online_library_busy() or not books:
            return
        storage_root = resolve_source_storage_dir(source, getattr(self, "base_dir", "."))
        raw_tokens = self.app_settings.get("filename_tokens")
        filename_tokens = raw_tokens if isinstance(raw_tokens, list) else None
        fn_mode = str(self.app_settings.get("filename_mode", "default") or "default")

        self._set_online_busy_ui(True, tr("online_lib.status_downloading", cur=0, total=len(books), title=""))
        prog = getattr(self, "online_lib_progress_bar", None)
        if prog is not None:
            prog.setRange(0, len(books))
            prog.setValue(0)

        self._get_online_library_task_runner().start_download(
            source,
            self._online_credentials,
            db_path=self._online_catalog_db_path(),
            storage_root=storage_root,
            books=books,
            filename_tokens=filename_tokens,
            app_filename_mode=fn_mode,
            on_progress=self._on_online_dl_progress,
            on_done=self._on_online_dl_done,
            on_error=self._on_online_dl_error,
        )

    def _on_online_dl_done(self, summary) -> None:
        if getattr(self, "_closing", False):
            return
        self._set_online_busy_ui(False)
        self._refresh_online_books_view()
        toast = describe_download_summary(summary)
        msg = tr(toast.i18n_key, **toast.params) + toast.suffix
        self._notify_online_toast(msg, kind=toast.kind)

    def _on_online_dl_error(self, err: str) -> None:
        if getattr(self, "_closing", False):
            return
        self._set_online_busy_ui(False)
        self._refresh_online_books_view()
        show_themed_message(self, tr("common.error"), tr("online_lib.err_download", error=err), "error")

    def _cancel_online_library_task(self) -> None:
        self._get_online_library_task_runner().cancel_active()
        cancel_btn = getattr(self, "online_lib_cancel_btn", None)
        if cancel_btn is not None:
            cancel_btn.setEnabled(False)
        lbl = getattr(self, "online_lib_status_lbl", None)
        if lbl is not None:
            lbl.setText(tr("online_lib.status_cancelling"))

    @staticmethod
    def _build_online_import_entry(book: RemoteBook) -> dict:
        return build_online_import_entry(book)

    def _resolve_online_import_entries(self, *, explicit_format: str = "") -> list[dict]:
        src = self._get_online_source_by_id(self._active_library_source_id)
        pref = src.format_priority if src is not None else None
        selected = self._get_selected_online_books()
        if explicit_format:
            entries: list[dict] = []
            for book in selected:
                entry = build_online_import_entry(
                    book,
                    preferred_formats=pref,
                    explicit_format=explicit_format,
                )
                if entry.get("path"):
                    entries.append(entry)
            return entries
        return summarize_selected_books(selected, preferred_formats=pref).import_entries

    def _add_online_books_to_converter(self, _checked: bool = False, *, explicit_format: str = "") -> None:
        entries = self._resolve_online_import_entries(explicit_format=explicit_format)
        if not entries:
            self._notify_online_toast(tr("online_lib.msg_no_downloaded_selected"), kind="info")
            return
        self.enqueue_library_entries(entries)
        self._notify_online_toast(tr("library.msg_added_to_converter", count=len(entries)), kind="success")

    def _send_online_books_to_reader(self, _checked: bool = False, *, explicit_format: str = "") -> None:
        self._ensure_online_library_state()
        if hasattr(self, "_has_blocking_workers") and self._has_blocking_workers():
            show_themed_message(self, tr("common.warning"), tr("common.busy_workers_warning"), "warning")
            return
        if self._is_online_library_busy():
            show_themed_message(self, tr("common.info"), tr("online_lib.warn_busy"), "info")
            return
        entries = self._resolve_online_import_entries(explicit_format=explicit_format)
        if not entries:
            self._notify_online_toast(tr("online_lib.msg_no_downloaded_selected"), kind="info")
            return

        policy = self.app_settings.get("library_metadata_policy", "library_priority")

        def _on_loaded(imported_items, cancelled, skipped_items=None):
            skipped = list(skipped_items or [])
            if skipped and not cancelled:
                max_shown = 10
                lines = [tr("converter.msg_import_skipped_header", count=len(skipped)), ""]
                for item in skipped[:max_shown]:
                    name = (item.get("name") if isinstance(item, dict) else str(item)) or "?"
                    reason_code = item.get("reason") if isinstance(item, dict) else "parse_error"
                    reason_label = (
                        tr("converter.import_reason_drm")
                        if reason_code == "drm"
                        else tr("converter.import_reason_error")
                    )
                    lines.append(f"• {name} — {reason_label}")
                if len(skipped) > max_shown:
                    lines.append(tr("converter.msg_import_skipped_more", count=len(skipped) - max_shown))
                show_themed_message(self, tr("common.warning"), "\n".join(lines), "warning")
            if cancelled or not imported_items:
                return
            self.send_to_reader_clicked(target_items=imported_items)

        self._get_online_library_task_runner().start_import_for_reader(
            entries,
            library_metadata_policy=policy,
            on_loaded=_on_loaded,
        )

    def _edit_online_local_book(self, book: RemoteBook) -> None:
        """Открывает редактор метаданных/обложки для локальной книги или комикса и сразу обновляет кэш."""
        self._ensure_online_library_state()
        if self._is_online_library_busy():
            show_themed_message(self, tr("common.info"), tr("online_lib.warn_busy"), "info")
            return
        if not can_write_back_local_book(book):
            return

        src = self._get_online_source_by_id(book.source_id)
        root_dir = str(src.custom_dir or "") if is_local_folder_source(src) else ""
        db_path = self._online_catalog_db_path()

        def _on_loaded(data: dict) -> None:
            if getattr(self, "_closing", False):
                return
            self._set_online_busy_ui(False)
            out_fmt = str(self.app_settings.get("format", "epub") or "epub")
            fn_mode = str(self.app_settings.get("filename_mode", "default") or "default")
            fn_tokens = self.app_settings.get("filename_tokens")
            dlg = BookEditDialog(
                self,
                data,
                out_fmt,
                filename_mode=fn_mode,
                filename_tokens=fn_tokens if isinstance(fn_tokens, list) else None,
                app_settings=self.app_settings,
            )
            dlg.chk_save_source.setChecked(True)
            dlg.chk_save_source.setEnabled(False)
            try:
                if dlg.exec() != dlg.DialogCode.Accepted:
                    return
                data["meta"] = dlg.get_meta()
                cov_bytes, cov_mime, cov_mod = dlg.get_cover_state()
                if cov_mod:
                    data["cover_bytes"] = cov_bytes
                    data["cover_mime"] = cov_mime
                    data["cover_modified"] = True
                cs_spec = dlg.get_cover_studio_spec()
                if cs_spec and cs_spec != self.app_settings.get("cover_studio_spec"):
                    self.app_settings["cover_studio_spec"] = cs_spec
                    self.save_app_settings()
            finally:
                dlg.deleteLater()

            def _save_fn() -> RemoteBook:
                idx = OnlineLibraryCatalogIndex(db_path)
                return apply_local_book_edit_and_sync(
                    data,
                    book,
                    catalog_index=idx,
                    root_dir=root_dir,
                )

            def _on_saved(updated: RemoteBook) -> None:
                if getattr(self, "_closing", False):
                    return
                self._set_online_busy_ui(False)
                self._refresh_online_books_view(select_remote_id=updated.remote_id)
                self._notify_online_toast(tr("online_lib.toast_meta_saved", title=updated.title), kind="success")

            def _on_save_err(err: str) -> None:
                if getattr(self, "_closing", False):
                    return
                self._set_online_busy_ui(False)
                self._refresh_online_books_view()
                show_themed_message(self, tr("common.error"), tr("online_lib.err_edit_meta", error=err), "error")

            self._set_online_busy_ui(True)
            self._get_online_library_task_runner().start_bg_task(
                _save_fn,
                on_done=_on_saved,
                on_error=_on_save_err,
            )

        def _on_load_err(err: str) -> None:
            if getattr(self, "_closing", False):
                return
            self._set_online_busy_ui(False)
            show_themed_message(self, tr("common.error"), tr("online_lib.err_edit_meta", error=err), "error")

        self._set_online_busy_ui(True)
        self._get_online_library_task_runner().start_bg_task(
            lambda: load_local_book_for_edit(book),
            on_done=_on_loaded,
            on_error=_on_load_err,
        )

    def _convert_online_local_cbr(self, book: RemoteBook) -> None:
        """Конвертирует локальный .cbr в .cbz рядом с исходником и сразу регистрирует его в каталоге."""
        self._ensure_online_library_state()
        if self._is_online_library_busy():
            show_themed_message(self, tr("common.info"), tr("online_lib.warn_busy"), "info")
            return
        if not is_local_cbr_book(book):
            return

        src = self._get_online_source_by_id(book.source_id)
        root_dir = str(src.custom_dir or "") if is_local_folder_source(src) else ""
        db_path = self._online_catalog_db_path()

        def _conv_fn() -> RemoteBook:
            idx = OnlineLibraryCatalogIndex(db_path)
            return convert_local_cbr_to_cbz_and_sync(
                book,
                catalog_index=idx,
                root_dir=root_dir,
            )

        def _on_done(new_book: RemoteBook) -> None:
            if getattr(self, "_closing", False):
                return
            self._set_online_busy_ui(False)
            self._refresh_online_books_view(select_remote_id=new_book.remote_id)
            self._notify_online_toast(
                tr("online_lib.toast_cbr_converted", name=os.path.basename(new_book.local_path)),
                kind="success",
            )

        def _on_err(err: str) -> None:
            if getattr(self, "_closing", False):
                return
            self._set_online_busy_ui(False)
            self._refresh_online_books_view()
            show_themed_message(self, tr("common.error"), tr("online_lib.err_cbr_to_cbz", error=err), "error")

        self._set_online_busy_ui(True)
        self._get_online_library_task_runner().start_bg_task(
            _conv_fn,
            on_done=_on_done,
            on_error=_on_err,
        )

    def _organize_online_local_books(self, books: list[RemoteBook]) -> None:
        """Перемещает выбранные файлы локальной папки-библиотеки по шаблону пути и обновляет индекс."""
        self._ensure_online_library_state()
        if self._is_online_library_busy():
            show_themed_message(self, tr("common.info"), tr("online_lib.warn_busy"), "info")
            return
        src = self._get_online_source_by_id(self._active_library_source_id)
        if not is_local_folder_source(src) or not books:
            return

        db_path = self._online_catalog_db_path()
        raw_tokens = self.app_settings.get("filename_tokens")
        filename_tokens = raw_tokens if isinstance(raw_tokens, list) else None
        app_fn_mode = str(self.app_settings.get("filename_mode", "default") or "default")
        target_books = list(books)

        def _run() -> LocalOrganizeSummary:
            idx = OnlineLibraryCatalogIndex(db_path)
            return organize_local_folder_books(
                src,
                target_books,
                catalog_index=idx,
                user_state=None,
                filename_tokens=filename_tokens,
                app_filename_mode=app_fn_mode,
            )

        def _on_done(summary: LocalOrganizeSummary) -> None:
            if getattr(self, "_closing", False):
                return
            self._set_online_busy_ui(False)
            user_state = self._get_user_state_store() if hasattr(self, "_get_user_state_store") else None
            for item in summary.items:
                if item.status == "moved":
                    if (
                        user_state is not None
                        and item.new_remote_id
                        and item.new_remote_id != item.old_remote_id
                    ):
                        try:
                            user_state.migrate_book_key(
                                f"lib:{src.source_id}:{item.old_remote_id}",
                                f"lib:{src.source_id}:{item.new_remote_id}",
                            )
                        except Exception as exc:
                            logger.warning(
                                "Не удалось перенести ключ трекера %s -> %s: %s",
                                item.old_remote_id,
                                item.new_remote_id,
                                exc,
                            )
                    if item.old_remote_id in self._online_checked_rids:
                        self._online_checked_rids.discard(item.old_remote_id)
                        if item.new_remote_id:
                            self._online_checked_rids.add(item.new_remote_id)
            select_rid = None
            if len(target_books) == 1 and summary.items and summary.items[0].new_remote_id:
                select_rid = summary.items[0].new_remote_id
            self._refresh_online_books_view(select_remote_id=select_rid)
            if summary.failed > 0:
                self._notify_online_toast(
                    tr(
                        "online_lib.toast_organize_partial",
                        moved=summary.moved,
                        in_place=summary.already_in_place,
                        failed=summary.failed,
                    ),
                    kind="warning",
                )
            elif summary.moved == 0 and summary.already_in_place > 0:
                self._notify_online_toast(
                    tr("online_lib.toast_organize_all_in_place", count=summary.already_in_place),
                    kind="info",
                )
            else:
                self._notify_online_toast(
                    tr(
                        "online_lib.toast_organize_done",
                        moved=summary.moved,
                        in_place=summary.already_in_place,
                    ),
                    kind="success",
                )

        def _on_err(err: str) -> None:
            if getattr(self, "_closing", False):
                return
            self._set_online_busy_ui(False)
            self._refresh_online_books_view()
            show_themed_message(self, tr("common.error"), tr("online_lib.err_organize", error=err), "error")

        self._set_online_busy_ui(True, tr("online_lib.status_organizing", count=len(target_books)))
        self._get_online_library_task_runner().start_bg_task(
            _run,
            on_done=_on_done,
            on_error=_on_err,
        )

    def _delete_selected_online_local_books(self) -> None:
        """Удаляет выбранные книги/статьи активной локальной папки-библиотеки из БД и с диска."""
        self._ensure_online_library_state()
        src = self._get_online_source_by_id(self._active_library_source_id)
        if not is_local_folder_source(src):
            return
        books = self._get_selected_online_books()
        if books:
            self._delete_online_local_books(books)

    def _delete_online_local_books(self, books: list[RemoteBook]) -> None:
        """Подтверждает и удаляет выбранные книги/статьи локальной папки из базы каталога и с диска."""
        self._ensure_online_library_state()
        if self._is_online_library_busy():
            show_themed_message(self, tr("common.info"), tr("online_lib.warn_busy"), "info")
            return
        src = self._get_online_source_by_id(self._active_library_source_id)
        if not is_local_folder_source(src) or not books:
            return

        target_books = list(books)
        if len(target_books) == 1:
            confirm_msg = tr("online_lib.confirm_delete_book_one_msg", title=target_books[0].title)
        else:
            confirm_msg = tr("online_lib.confirm_delete_books_multi_msg", count=len(target_books))

        if not show_themed_confirm(self, tr("online_lib.confirm_delete_books_title"), confirm_msg):
            return

        db_path = self._online_catalog_db_path()

        def _run() -> LocalDeleteSummary:
            idx = OnlineLibraryCatalogIndex(db_path)
            return delete_local_folder_books(
                src,
                target_books,
                catalog_index=idx,
            )

        def _on_done(summary: LocalDeleteSummary) -> None:
            if getattr(self, "_closing", False):
                return
            self._set_online_busy_ui(False)
            deleted_rids = {item.remote_id for item in summary.items if item.status == "deleted"}
            if deleted_rids:
                self._online_checked_rids.difference_update(deleted_rids)
                cur_book = getattr(self, "_online_current_book", None)
                if cur_book is not None and cur_book.source_id == src.source_id and cur_book.remote_id in deleted_rids:
                    self._online_current_book = None
                dirty_book = getattr(self, "_online_dirty_note_book", None)
                if (
                    dirty_book is not None
                    and dirty_book.source_id == src.source_id
                    and dirty_book.remote_id in deleted_rids
                ):
                    timer = getattr(self, "_online_note_timer", None)
                    if timer is not None and timer.isActive():
                        timer.stop()
                    self._online_dirty_note_book = None
            self._refresh_online_books_view()
            if summary.failed > 0:
                self._notify_online_toast(
                    tr(
                        "online_lib.toast_delete_books_partial",
                        deleted=summary.deleted,
                        failed=summary.failed,
                    ),
                    kind="warning",
                )
            else:
                self._notify_online_toast(
                    tr("online_lib.toast_delete_books_done", deleted=summary.deleted),
                    kind="success",
                )

        def _on_err(err: str) -> None:
            if getattr(self, "_closing", False):
                return
            self._set_online_busy_ui(False)
            self._refresh_online_books_view()
            show_themed_message(self, tr("common.error"), tr("online_lib.err_delete_books", error=err), "error")

        self._set_online_busy_ui(True, tr("online_lib.status_deleting_books", count=len(target_books)))
        self._get_online_library_task_runner().start_bg_task(
            _run,
            on_done=_on_done,
            on_error=_on_err,
        )

    # --- Трекер чтения и пользовательские полки для сетевых библиотек и локальных папок ---

    def _after_online_tracker_mutated(self, *, recheck_filter: bool = True) -> None:
        st_flt, sh_flt = self._get_online_tracker_filters()
        if recheck_filter and (st_flt != "all" or sh_flt is not None):
            self._refresh_online_books_view()
        else:
            self._refresh_online_library_reader_highlights()
        cur_book = getattr(self, "_online_current_book", None)
        if cur_book is not None:
            self._sync_online_card_tracker(cur_book)

    def _on_online_card_status_changed(self) -> None:
        if getattr(self, "_online_syncing_card", False):
            return
        book = getattr(self, "_online_current_book", None)
        st_cb = getattr(self, "online_lib_tracker_status_combo", None)
        if book is None or st_cb is None or not hasattr(self, "_get_user_state_store"):
            return
        val = str(st_cb.currentData() or "")
        row = make_online_book_tracker_row(book)
        store = self._get_user_state_store()
        if val:
            store.set_status(row, val)
        else:
            store.clear_status(row)
        self._after_online_tracker_mutated(recheck_filter=True)

    def _on_online_card_rating_changed(self, rating) -> None:
        if getattr(self, "_online_syncing_card", False):
            return
        book = getattr(self, "_online_current_book", None)
        if book is None or not hasattr(self, "_get_user_state_store"):
            return
        self._get_user_state_store().set_rating(make_online_book_tracker_row(book), rating)
        self._after_online_tracker_mutated(recheck_filter=True)

    def _on_online_card_note_edited(self, _text=None) -> None:
        if getattr(self, "_online_syncing_card", False):
            return
        book = getattr(self, "_online_current_book", None)
        if book is None:
            return
        self._online_dirty_note_book = book
        timer = getattr(self, "_online_note_timer", None)
        if timer is None:
            parent = self if isinstance(self, QObject) else None
            timer = QTimer(parent)
            timer.setSingleShot(True)
            timer.timeout.connect(self._flush_online_card_note_save)
            self._online_note_timer = timer
        timer.start(450)

    def _flush_online_card_note_save(self) -> None:
        timer = getattr(self, "_online_note_timer", None)
        if timer is not None and timer.isActive():
            timer.stop()
        book = getattr(self, "_online_dirty_note_book", None)
        note_ed = getattr(self, "online_lib_tracker_note_edit", None)
        if book is None or note_ed is None or not hasattr(self, "_get_user_state_store"):
            return
        self._online_dirty_note_book = None
        self._get_user_state_store().set_note(make_online_book_tracker_row(book), note_ed.text())
        self._after_online_tracker_mutated(recheck_filter=False)

    def _apply_online_books_status(self, books: list[RemoteBook], status: str) -> None:
        if not books or not hasattr(self, "_get_user_state_store"):
            return
        rows = [make_online_book_tracker_row(b) for b in books]
        self._get_user_state_store().set_status_bulk(rows, status or None)
        self._after_online_tracker_mutated(recheck_filter=True)

    def _apply_online_books_shelf(self, books: list[RemoteBook], shelf_id: int, present: bool) -> None:
        if not books or not hasattr(self, "_get_user_state_store"):
            return
        store = self._get_user_state_store()
        for bk in books:
            store.set_book_shelf(make_online_book_tracker_row(bk), shelf_id, present)
        self._after_online_tracker_mutated(recheck_filter=True)

    def _create_shelf_and_assign_online_books(self, books: list[RemoteBook]) -> None:
        if not hasattr(self, "_prompt_create_new_shelf"):
            return
        new_sh = self._prompt_create_new_shelf()
        if new_sh is not None:
            self._apply_online_books_shelf(books, new_sh.id, True)

    def _on_online_card_shelves_clicked(self) -> None:
        book = getattr(self, "_online_current_book", None)
        btn = getattr(self, "online_lib_tracker_shelves_btn", None)
        if book is None or btn is None or not hasattr(self, "_get_user_state_store"):
            return
        store = self._get_user_state_store()
        rows = [make_online_book_tracker_row(book)]
        parent = self if isinstance(self, QWidget) else None
        menu = QMenu(parent)
        try:
            memberships = build_shelf_membership_list(store, rows)
            for m in memberships:
                act = QAction(make_color_dot_icon(m.color_hex), m.name, menu)
                act.setCheckable(True)
                act.setChecked(m.checked)
                target_present = not m.checked
                act.triggered.connect(
                    lambda _=False, sid=m.shelf_id, p=target_present, b=book: self._apply_online_books_shelf(
                        [b], sid, p
                    )
                )
                menu.addAction(act)
            if memberships:
                menu.addSeparator()
            act_new = menu.addAction(tr("library.menu_new_shelf"))
            act_new.triggered.connect(lambda _=False, b=book: self._create_shelf_and_assign_online_books([b]))
            anchor = btn.mapToGlobal(btn.rect().bottomLeft())
            menu.exec(anchor)
        finally:
            menu.deleteLater()

    # --- Экспорт и импорт настроек библиотек ---

    def _show_library_rail_io_menu(self) -> None:
        self._ensure_online_library_state()
        btn = getattr(self, "lib_rail_io_btn", None)
        parent = self if isinstance(self, QWidget) else None
        menu = QMenu(parent)
        try:
            act_exp = menu.addAction(tr("online_lib.menu_export_libs"))
            act_exp.triggered.connect(self._export_libraries_config_clicked)
            act_imp = menu.addAction(tr("online_lib.menu_import_libs"))
            act_imp.triggered.connect(self._import_libraries_config_clicked)
            if hasattr(self, "export_highlights_markdown_clicked"):
                menu.addSeparator()
                act_hl_md = menu.addAction(tr("library.menu_export_highlights_md"))
                act_hl_md.triggered.connect(self.export_highlights_markdown_clicked)
            if btn is not None:
                menu.exec(btn.mapToGlobal(btn.rect().topRight()))
            else:
                menu.exec()
        finally:
            menu.deleteLater()

    def _export_libraries_config_clicked(self) -> None:
        self._ensure_online_library_state()
        default_fp = os.path.join(os.path.expanduser("~"), "fbc_libraries_config.json")
        path, _ = QFileDialog.getSaveFileName(
            self,
            tr("online_lib.dlg_export_libs_title"),
            default_fp,
            tr("library.filter_json"),
        )
        if not path:
            return
        if not path.lower().endswith(".json"):
            path += ".json"
        try:
            count = export_libraries_config(path, self.app_settings)
        except OSError as exc:
            show_themed_message(self, tr("common.error"), tr("online_lib.err_export_libs", error=str(exc)), "error")
            return
        self._notify_online_toast(
            tr("online_lib.toast_libs_exported", count=count, path=os.path.basename(path)),
            kind="success",
        )

    def _import_libraries_config_clicked(self) -> None:
        self._ensure_online_library_state()
        if self._is_online_library_busy():
            show_themed_message(self, tr("common.info"), tr("online_lib.warn_busy"), "info")
            return
        path, _ = QFileDialog.getOpenFileName(
            self,
            tr("online_lib.dlg_import_libs_title"),
            os.path.expanduser("~"),
            tr("library.filter_json"),
        )
        if not path:
            return
        try:
            preview = parse_libraries_import_file(path)
        except (OSError, ValueError) as exc:
            show_themed_message(self, tr("common.error"), tr("online_lib.err_import_libs", error=str(exc)), "error")
            return

        if not preview.sources:
            show_themed_message(self, tr("common.info"), tr("online_lib.msg_import_libs_empty"), "info")
            return

        existing_sources = self._get_online_library_sources()
        if existing_sources:
            mode = BackupImportModeDialog.ask(self)
            if not mode:
                return
        else:
            mode = "merge"

        summary = apply_libraries_import(self.app_settings, preview, mode=mode)
        self.save_app_settings()
        self._active_library_source_id = str(self.app_settings.get("online_libraries_active_source") or "").strip()
        self._rebuild_library_source_rail()
        self._select_library_source(self._active_library_source_id)
        active_src = self._get_online_source_by_id(self._active_library_source_id)
        if (
            active_src is not None
            and is_local_folder_source(active_src)
            and not active_src.last_sync_ts
            and self._can_auto_sync_source(active_src)
            and not self._is_online_library_busy()
        ):
            self._sync_active_online_source()

        notes: list[str] = [
            tr(
                "online_lib.msg_import_libs_summary",
                added=summary.added,
                updated=summary.updated,
                total=summary.total_after,
            )
        ]
        if summary.missing_local_paths:
            shown = summary.missing_local_paths[:5]
            notes.append(tr("online_lib.msg_import_libs_missing_paths", items="\n• ".join(shown)))
        if summary.reauth_required:
            notes.append(tr("online_lib.msg_import_libs_reauth", names=", ".join(summary.reauth_required)))

        if summary.missing_local_paths or summary.reauth_required:
            show_themed_message(self, tr("common.info"), "\n\n".join(notes), "info")
        else:
            self._notify_online_toast(notes[0], kind="success")
