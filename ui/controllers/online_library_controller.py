"""Контроллер и фоновые воркеры сетевых библиотек (Литрес, OPDS) во вкладке «Библиотека»."""

from __future__ import annotations

import os
import threading
import time

from PyQt6.QtCore import Qt, QThread, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import QMenu, QTreeWidgetItem

from core.i18n import tr
from core.logger import get_logger
from core.online_libraries import (
    AUTH_NONE,
    AUTH_WEB_SESSION,
    DEFAULT_PATH_TEMPLATE,
    MEDIA_TYPE_AUDIO,
    MEDIA_TYPE_COMIC,
    MEDIA_TYPE_TEXT,
    PROVIDER_LITRES,
    LibrarySourceConfig,
    LitresLibraryProvider,
    OnlineLibraryCatalogIndex,
    OnlineLibraryCredentials,
    OnlineLibraryDownloadManager,
    RemoteBook,
    create_provider,
    resolve_source_storage_dir,
)
from core.workers import FileImportWorker
from ui.dialogs import (
    ImportProgressDialog,
    OnlineLibrarySourceDialog,
    show_themed_confirm,
    show_themed_message,
)
from ui.pages.library_page import (
    LIB_SOURCE_VIEW_LOCAL,
    LIB_SOURCE_VIEW_ONLINE,
)
from ui.svg_icons import SvgTextButton

logger = get_logger("online_library_controller")

ONLINE_CATALOG_DB_FILENAME = "online_libraries_cache.sqlite"
ONLINE_RAIL_WIDTH_EXPANDED = 192
ONLINE_RAIL_WIDTH_COLLAPSED = 52

_ROLE_REMOTE_ID = Qt.ItemDataRole.UserRole + 101
_ROLE_ONLINE_RAW_TITLE = Qt.ItemDataRole.UserRole + 102


class OnlineLibrarySyncWorker(QThread):
    """Фоновая синхронизация каталога сетевой библиотеки с поддержкой отмены."""

    progress = pyqtSignal(int, int, str)
    finished_ok = pyqtSignal(object, object)
    finished_error = pyqtSignal(str)

    def __init__(
        self,
        source: LibrarySourceConfig,
        credentials: OnlineLibraryCredentials,
        parent=None,
    ):
        super().__init__(parent)
        self.source = source
        self.credentials = credentials
        self._cancel_event = threading.Event()

    def cancel(self) -> None:
        self._cancel_event.set()

    def is_cancelled(self) -> bool:
        return self._cancel_event.is_set()

    def run(self) -> None:
        try:
            provider = create_provider(self.source, credentials=self.credentials)
            books, sync_result = provider.sync_catalog(
                progress_callback=lambda cur, tot, msg: self.progress.emit(int(cur), int(tot), str(msg or "")),
                cancel_event=self._cancel_event,
            )
            self.finished_ok.emit(books, sync_result)
        except Exception as exc:
            self.finished_error.emit(str(exc))


class OnlineLibraryDownloadWorker(QThread):
    """Фоновое скачивание выбранных книг сетевой библиотеки с поддержкой отмены."""

    progress = pyqtSignal(int, int, int, int, str)
    finished_ok = pyqtSignal(object)
    finished_error = pyqtSignal(str)

    def __init__(
        self,
        source: LibrarySourceConfig,
        credentials: OnlineLibraryCredentials,
        db_path: str,
        storage_root: str,
        books: list[RemoteBook],
        *,
        filename_tokens: list[dict] | None = None,
        parent=None,
    ):
        super().__init__(parent)
        self.source = source
        self.credentials = credentials
        self.db_path = db_path
        self.storage_root = storage_root
        self.books = list(books)
        self.filename_tokens = list(filename_tokens) if filename_tokens else None
        self._cancel_event = threading.Event()

    def cancel(self) -> None:
        self._cancel_event.set()

    def is_cancelled(self) -> bool:
        return self._cancel_event.is_set()

    def run(self) -> None:
        try:
            provider = create_provider(self.source, credentials=self.credentials)
            index = OnlineLibraryCatalogIndex(self.db_path)
            manager = OnlineLibraryDownloadManager(
                provider=provider,
                catalog_index=index,
                storage_root=self.storage_root,
                path_template=self.source.path_template,
                filename_mode=self.source.filename_mode,
                filename_tokens=self.filename_tokens,
                preferred_formats=self.source.format_priority,
            )
            summary = manager.download_books(
                self.books,
                progress_callback=lambda done, tot, dl_b, exp_b, title: self.progress.emit(
                    int(done), int(tot), int(dl_b), int(exp_b), str(title or "")
                ),
                cancel_event=self._cancel_event,
            )
            self.finished_ok.emit(summary)
        except Exception as exc:
            self.finished_error.emit(str(exc))


class OnlineLibraryControllerMixin:
    """Миксин контроллера вкладки «Библиотека» для управления сетевыми источниками."""

    def _ensure_online_library_state(self) -> None:
        if not hasattr(self, "_online_catalog_index"):
            self._online_catalog_index: OnlineLibraryCatalogIndex | None = None
        if not hasattr(self, "_online_credentials"):
            self._online_credentials = OnlineLibraryCredentials()
        if not hasattr(self, "_active_library_source_id"):
            self._active_library_source_id: str = "local"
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

    def _online_catalog_db_path(self) -> str:
        return os.path.join(getattr(self, "base_dir", "."), ONLINE_CATALOG_DB_FILENAME)

    def _get_online_catalog_index(self) -> OnlineLibraryCatalogIndex:
        self._ensure_online_library_state()
        db_path = os.path.abspath(self._online_catalog_db_path())
        if self._online_catalog_index is None or self._online_catalog_index.db_path != db_path:
            self._online_catalog_index = OnlineLibraryCatalogIndex(db_path)
        return self._online_catalog_index

    def _close_online_catalog_index(self) -> None:
        self._online_catalog_index = None

    def _get_online_library_sources(self) -> list[LibrarySourceConfig]:
        raw = self.app_settings.get("online_libraries")
        if not isinstance(raw, list):
            return []
        result: list[LibrarySourceConfig] = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            try:
                result.append(LibrarySourceConfig.from_dict(item))
            except Exception as exc:
                logger.warning("Пропущен некорректный источник сетевой библиотеки: %s", exc)
        return result

    def _save_online_library_sources(self, sources: list[LibrarySourceConfig]) -> None:
        self.app_settings["online_libraries"] = [s.to_dict() for s in sources]
        self.save_app_settings()

    def _get_online_source_by_id(self, source_id: str) -> LibrarySourceConfig | None:
        for src in self._get_online_library_sources():
            if src.source_id == source_id:
                return src
        return None

    def _is_online_library_busy(self) -> bool:
        sw = getattr(self, "_online_lib_sync_worker", None)
        dw = getattr(self, "_online_lib_dl_worker", None)
        try:
            sw_run = bool(sw is not None and sw.isRunning())
        except RuntimeError:
            sw_run = False
        try:
            dw_run = bool(dw is not None and dw.isRunning())
        except RuntimeError:
            dw_run = False
        return sw_run or dw_run

    def _is_library_rail_collapsed(self) -> bool:
        return str(self.app_settings.get("online_libraries_sidebar_collapsed", "false")).strip().lower() == "true"

    def _toggle_library_source_rail(self) -> None:
        self._apply_library_rail_collapsed(not self._is_library_rail_collapsed(), save=True)

    def _apply_library_rail_collapsed(self, collapsed: bool, *, save: bool = False) -> None:
        self._ensure_online_library_state()
        is_col = bool(collapsed)
        if save:
            self.app_settings["online_libraries_sidebar_collapsed"] = "true" if is_col else "false"
            self.save_app_settings()

        rail = getattr(self, "lib_source_rail", None)
        if rail is None:
            return
        rail.setFixedWidth(ONLINE_RAIL_WIDTH_COLLAPSED if is_col else ONLINE_RAIL_WIDTH_EXPANDED)
        rail.setProperty("collapsed", "true" if is_col else "false")
        st = rail.style()
        if st is not None:
            st.unpolish(rail)
            st.polish(rail)

        title_lbl = getattr(self, "lib_rail_title_lbl", None)
        if title_lbl is not None:
            title_lbl.setVisible(not is_col)

        toggle_btn = getattr(self, "lib_rail_toggle_btn", None)
        if toggle_btn is not None:
            toggle_btn.set_icon_name("sidebar_expand" if is_col else "sidebar_collapse")
            toggle_btn.setToolTip(
                tr("online_lib.tip_expand_rail") if is_col else tr("online_lib.tip_collapse_rail")
            )

        local_btn = getattr(self, "lib_rail_local_btn", None)
        if local_btn is not None:
            local_btn.set_icon_only(is_col)
            local_btn.setToolTip(tr("online_lib.source_local"))

        for btn in self._online_rail_buttons.values():
            btn.set_icon_only(is_col)

        add_btn = getattr(self, "lib_rail_add_btn", None)
        if add_btn is not None:
            add_btn.set_icon_only(is_col)
            add_btn.setToolTip(tr("online_lib.btn_add_source"))

    def _rebuild_library_source_rail(self) -> None:
        self._ensure_online_library_state()
        lay = getattr(self, "lib_rail_sources_layout", None)
        if lay is None:
            return

        for btn in list(self._online_rail_buttons.values()):
            lay.removeWidget(btn)
            btn.deleteLater()
        self._online_rail_buttons.clear()

        collapsed = self._is_library_rail_collapsed()
        sources = self._get_online_library_sources()
        for src in sources:
            icon_name = "litres" if src.provider_type == PROVIDER_LITRES else "globe"
            btn = SvgTextButton(icon_name, src.name, icon_size=15, icon_only=collapsed)
            btn.setObjectName("SourceRailBtn")
            btn.setProperty("source_id", src.source_id)
            btn.setToolTip(f"{src.name} ({src.provider_type.upper()})")
            sid = src.source_id
            btn.clicked.connect(lambda _checked=False, s=sid: self._select_library_source(s))
            lay.addWidget(btn)
            self._online_rail_buttons[sid] = btn

        if self._active_library_source_id != "local" and self._active_library_source_id not in self._online_rail_buttons:
            self._active_library_source_id = "local"

        self._apply_library_rail_collapsed(collapsed, save=False)
        self._update_library_rail_active_styles()

    def _update_library_rail_active_styles(self) -> None:
        self._ensure_online_library_state()
        active_id = self._active_library_source_id or "local"
        local_btn = getattr(self, "lib_rail_local_btn", None)
        if local_btn is not None:
            local_btn.setProperty("active", "true" if active_id == "local" else "false")
            st = local_btn.style()
            if st is not None:
                st.unpolish(local_btn)
                st.polish(local_btn)

        for sid, btn in self._online_rail_buttons.items():
            btn.setProperty("active", "true" if sid == active_id else "false")
            st = btn.style()
            if st is not None:
                st.unpolish(btn)
                st.polish(btn)

    def _select_library_source(self, source_id: str, *, preserve_checks: bool = False) -> None:
        self._ensure_online_library_state()
        sid = str(source_id or "local").strip() or "local"
        if sid != "local" and self._get_online_source_by_id(sid) is None:
            sid = "local"

        self._active_library_source_id = sid
        if not preserve_checks:
            self._online_checked_rids.clear()
        self._update_library_rail_active_styles()

        stack = getattr(self, "lib_source_stack", None)
        if stack is None:
            return

        if sid == "local":
            stack.setCurrentIndex(LIB_SOURCE_VIEW_LOCAL)
        else:
            stack.setCurrentIndex(LIB_SOURCE_VIEW_ONLINE)
            try:
                self._get_online_catalog_index().verify_local_files(sid)
            except Exception as exc:
                logger.debug("Не удалось сверить локальные файлы источника %s: %s", sid, exc)
            self._refresh_online_books_view()

    def _refresh_online_library_view_on_show(self, *, preserve_checks: bool = False) -> None:
        self._ensure_online_library_state()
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
        if source.auth_type == AUTH_NONE:
            self._online_credentials.clear_source_credentials(source.source_id)
            return True
        has_ws = isinstance(web_session, dict) and bool(str(web_session.get("sid") or "").strip())
        if not has_ws and (secret is None or not secret):
            return True
        persisted = True
        if source.provider_type == PROVIDER_LITRES and source.auth_type == AUTH_WEB_SESSION:
            provider = create_provider(source, credentials=self._online_credentials)
            if isinstance(provider, LitresLibraryProvider):
                if has_ws and isinstance(web_session, dict):
                    persisted = bool(
                        provider.save_web_session(
                            web_session.get("cookies")
                            if isinstance(web_session.get("cookies"), dict)
                            else None,
                            sid=str(web_session.get("sid") or ""),
                            user_name=str(web_session.get("user_name") or ""),
                            extra_headers=(
                                web_session.get("extra_headers")
                                if isinstance(web_session.get("extra_headers"), dict)
                                else None
                            ),
                            catalog_endpoint=str(web_session.get("catalog_endpoint") or ""),
                        )
                    )
                elif secret:
                    persisted = bool(provider.import_cookie_header(secret))
        else:
            persisted = bool(self._online_credentials.save_secret(source.source_id, secret or "", kind="secret"))
        if not persisted:
            self._notify_online_toast(tr("online_lib.warn_keyring_session_only"), kind="warning")
        return persisted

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
                sources.append(new_src)
                self._save_online_library_sources(sources)
                self._rebuild_library_source_rail()
                self._select_library_source(new_src.source_id)
                self._notify_online_toast(tr("online_lib.toast_source_added", name=new_src.name), kind="success")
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
                self._apply_source_secret(
                    updated,
                    dlg.result_secret,
                    web_session=getattr(dlg, "result_web_session", None),
                )
                new_list = [updated if s.source_id == updated.source_id else s for s in sources]
                self._save_online_library_sources(new_list)
                self._rebuild_library_source_rail()
                self._select_library_source(updated.source_id)
                self._notify_online_toast(tr("online_lib.toast_source_saved", name=updated.name), kind="success")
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

        sources = [s for s in self._get_online_library_sources() if s.source_id != src.source_id]
        self._save_online_library_sources(sources)
        self._online_credentials.clear_source_credentials(src.source_id)
        try:
            self._get_online_catalog_index().delete_source(src.source_id)
        except Exception as exc:
            logger.warning("Не удалось очистить кэш удалённого источника: %s", exc)

        self._active_library_source_id = "local"
        self._rebuild_library_source_rail()
        self._select_library_source("local")
        self._notify_online_toast(tr("online_lib.toast_source_deleted", name=src.name), kind="info")

    def _open_active_online_folder(self) -> None:
        self._ensure_online_library_state()
        src = self._get_online_source_by_id(self._active_library_source_id)
        if src is None:
            return
        folder = resolve_source_storage_dir(src, getattr(self, "base_dir", "."))
        os.makedirs(folder, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(folder))

    def _set_online_busy_ui(self, busy: bool, status_text: str = "") -> None:
        for attr in (
            "online_lib_sync_btn",
            "online_lib_edit_btn",
            "online_lib_delete_btn",
            "online_lib_download_sel_btn",
            "online_lib_download_all_btn",
            "online_lib_send_reader_btn",
        ):
            w = getattr(self, attr, None)
            if w is not None:
                w.setEnabled(not busy)

        prog = getattr(self, "online_lib_progress_bar", None)
        if prog is not None:
            prog.setVisible(busy)
            if not busy:
                prog.setRange(0, 100)
                prog.setValue(0)
        cancel_btn = getattr(self, "online_lib_cancel_btn", None)
        if cancel_btn is not None:
            cancel_btn.setVisible(busy)
            cancel_btn.setEnabled(busy)

        if status_text:
            lbl = getattr(self, "online_lib_status_lbl", None)
            if lbl is not None:
                lbl.setText(status_text)

        if not busy:
            self._update_online_selection_buttons()

    def _sync_active_online_source(self) -> None:
        self._ensure_online_library_state()
        if self._is_online_library_busy():
            return
        src = self._get_online_source_by_id(self._active_library_source_id)
        if src is None:
            return

        self._set_online_busy_ui(True, tr("online_lib.status_syncing", name=src.name))
        prog = getattr(self, "online_lib_progress_bar", None)
        if prog is not None:
            prog.setRange(0, 0)

        worker = OnlineLibrarySyncWorker(src, self._online_credentials, parent=self)
        self._online_lib_sync_worker = worker
        worker.progress.connect(self._on_online_sync_progress)
        worker.finished_ok.connect(lambda books, res, sid=src.source_id: self._on_online_sync_done(sid, books, res))
        worker.finished_error.connect(self._on_online_sync_error)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def _on_online_sync_progress(self, cur: int, total: int, msg: str) -> None:
        prog = getattr(self, "online_lib_progress_bar", None)
        if prog is not None:
            if total > 0:
                prog.setRange(0, total)
                prog.setValue(min(cur, total))
            else:
                prog.setRange(0, 0)
        lbl = getattr(self, "online_lib_status_lbl", None)
        if lbl is not None:
            lbl.setText(tr("online_lib.status_sync_progress", count=cur, detail=msg))

    def _on_online_sync_done(self, source_id: str, books: list[RemoteBook], sync_result) -> None:
        worker = self._online_lib_sync_worker
        was_cancelled = bool(worker is not None and worker.is_cancelled())
        self._online_lib_sync_worker = None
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

        sources = self._get_online_library_sources()
        for s in sources:
            if s.source_id == source_id:
                s.last_sync_ts = time.time()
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
        self._online_lib_sync_worker = None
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
        books = self._get_selected_online_books()
        downloadable = [b for b in books if not b.is_drm_only and not b.is_downloaded and b.is_text]
        if not downloadable:
            self._notify_online_toast(tr("online_lib.msg_nothing_to_download"), kind="info")
            return
        self._start_online_download(src, downloadable)

    def _download_all_online_books(self) -> None:
        self._ensure_online_library_state()
        src = self._get_online_source_by_id(self._active_library_source_id)
        if src is None:
            return
        index = self._get_online_catalog_index()
        res = index.search(
            src.source_id,
            "",
            media_types=(MEDIA_TYPE_TEXT,),
            status_filter="cloud",
            limit=500,
        )
        books = list(res.get("items") or [])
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

        self._set_online_busy_ui(True, tr("online_lib.status_downloading", cur=0, total=len(books), title=""))
        prog = getattr(self, "online_lib_progress_bar", None)
        if prog is not None:
            prog.setRange(0, len(books))
            prog.setValue(0)

        worker = OnlineLibraryDownloadWorker(
            source=source,
            credentials=self._online_credentials,
            db_path=self._online_catalog_db_path(),
            storage_root=storage_root,
            books=books,
            filename_tokens=filename_tokens,
            parent=self,
        )
        self._online_lib_dl_worker = worker
        worker.progress.connect(self._on_online_dl_progress)
        worker.finished_ok.connect(self._on_online_dl_done)
        worker.finished_error.connect(self._on_online_dl_error)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def _on_online_dl_progress(self, done: int, total: int, _dl_b: int, _exp_b: int, title: str) -> None:
        prog = getattr(self, "online_lib_progress_bar", None)
        if prog is not None:
            prog.setRange(0, max(1, total))
            prog.setValue(min(done, max(1, total)))
        lbl = getattr(self, "online_lib_status_lbl", None)
        if lbl is not None:
            lbl.setText(tr("online_lib.status_downloading", cur=done, total=total, title=title))

    def _on_online_dl_done(self, summary) -> None:
        self._online_lib_dl_worker = None
        if getattr(self, "_closing", False):
            return
        self._set_online_busy_ui(False)
        self._refresh_online_books_view()
        if summary.cancelled > 0:
            self._notify_online_toast(
                tr("online_lib.toast_dl_cancelled", downloaded=summary.downloaded, cancelled=summary.cancelled),
                kind="info",
            )
        elif summary.failed > 0:
            first_err = next((t.error for t in (summary.tasks or ()) if t.status == "failed" and t.error), "")
            msg = tr("online_lib.toast_dl_partial", downloaded=summary.downloaded, failed=summary.failed)
            if first_err:
                msg = f"{msg} ({first_err})"
            self._notify_online_toast(msg, kind="warning")
        else:
            self._notify_online_toast(
                tr("online_lib.toast_dl_done", downloaded=summary.downloaded, skipped=summary.skipped),
                kind="success",
            )

    def _on_online_dl_error(self, err: str) -> None:
        self._online_lib_dl_worker = None
        if getattr(self, "_closing", False):
            return
        self._set_online_busy_ui(False)
        self._refresh_online_books_view()
        show_themed_message(self, tr("common.error"), tr("online_lib.err_download", error=err), "error")

    def _cancel_online_library_task(self) -> None:
        sw = getattr(self, "_online_lib_sync_worker", None)
        if sw is not None:
            try:
                if sw.isRunning():
                    sw.cancel()
            except RuntimeError:
                pass
        dw = getattr(self, "_online_lib_dl_worker", None)
        if dw is not None:
            try:
                if dw.isRunning():
                    dw.cancel()
            except RuntimeError:
                pass
        cancel_btn = getattr(self, "online_lib_cancel_btn", None)
        if cancel_btn is not None:
            cancel_btn.setEnabled(False)
        lbl = getattr(self, "online_lib_status_lbl", None)
        if lbl is not None:
            lbl.setText(tr("online_lib.status_cancelling"))

    def _format_online_book_status(self, book: RemoteBook) -> str:
        if book.media_type == MEDIA_TYPE_AUDIO:
            return tr("online_lib.status_audio_skipped")
        if book.media_type == MEDIA_TYPE_COMIC:
            return tr("online_lib.status_comic_skipped")
        if book.is_downloaded and os.path.isfile(book.local_path):
            fmt = (book.local_format or "").upper()
            return tr("online_lib.status_downloaded_fmt", fmt=fmt) if fmt else tr("online_lib.status_downloaded")
        if book.is_drm_only:
            return tr("online_lib.status_drm")
        return tr("online_lib.status_cloud")

    def _refresh_online_books_view(self) -> None:
        self._ensure_online_library_state()
        src = self._get_online_source_by_id(self._active_library_source_id)
        if src is None:
            return

        title_lbl = getattr(self, "online_lib_title_lbl", None)
        if title_lbl is not None:
            title_lbl.setText(f"{src.name}  ({src.provider_type.upper()})")

        index = self._get_online_catalog_index()
        counts = index.get_counts(src.source_id, media_types=(MEDIA_TYPE_TEXT,))

        status_lbl = getattr(self, "online_lib_status_lbl", None)
        if status_lbl is not None and not self._is_online_library_busy():
            if counts["total"] == 0 and src.last_sync_ts <= 0:
                status_lbl.setText(tr("online_lib.status_not_synced"))
            else:
                status_lbl.setText(
                    tr(
                        "online_lib.status_summary",
                        total=counts["total"],
                        downloaded=counts["downloaded"],
                        cloud=counts["cloud"],
                        drm=counts["drm"],
                    )
                )

        search_edit = getattr(self, "online_lib_search_edit", None)
        query = search_edit.text().strip() if search_edit is not None else ""

        status_combo = getattr(self, "online_lib_status_filter", None)
        status_filter = str(status_combo.currentData() or "all") if status_combo is not None else "all"
        query_status_filter = "all" if status_filter == "on_reader" else status_filter

        res = index.search(
            src.source_id,
            query,
            media_types=(MEDIA_TYPE_TEXT,),
            status_filter=query_status_filter,
            limit=500,
        )
        items: list[RemoteBook] = list(res.get("items") or [])
        total = int(res.get("total") or 0)
        truncated = bool(res.get("truncated"))

        if status_filter == "on_reader":
            items = [
                b
                for b in items
                if hasattr(self, "is_online_book_on_reader") and self.is_online_book_on_reader(b)
            ]
            total = len(items)
            truncated = False

        tree = getattr(self, "online_lib_tree", None)
        if tree is None:
            return

        tree.blockSignals(True)
        tree.clear()
        self._online_books_by_rid.clear()

        for book in items:
            self._online_books_by_rid[book.remote_id] = book
            series_txt = book.series
            if series_txt and book.series_index:
                series_txt = f"{series_txt} #{book.series_index}"
            elif not series_txt and book.series_index:
                series_txt = f"#{book.series_index}"
            fmts_txt = ", ".join(f.upper() for f in book.available_formats[:4])
            status_txt = self._format_online_book_status(book)

            item = QTreeWidgetItem([book.title, book.author_display, series_txt, fmts_txt, status_txt])
            item.setData(0, _ROLE_REMOTE_ID, book.remote_id)
            item.setData(0, _ROLE_ONLINE_RAW_TITLE, book.title)
            if not book.is_drm_only and book.is_text:
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                checked = book.remote_id in self._online_checked_rids
                item.setCheckState(0, Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
            else:
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsUserCheckable)
            if book.local_path:
                item.setToolTip(4, book.local_path)
            tree.addTopLevelItem(item)

        tree.blockSignals(False)
        self._refresh_online_library_reader_highlights(_from_view=True)

        count_lbl = getattr(self, "online_lib_count_lbl", None)
        if count_lbl is not None:
            if truncated:
                count_lbl.setText(tr("library.results_truncated", shown=len(items), total=total))
            else:
                count_lbl.setText(tr("library.results_count", total=total))

        self._update_online_selection_buttons()

    def _refresh_online_library_reader_highlights(self, *, _from_view: bool = False) -> None:
        self._ensure_online_library_state()
        if not _from_view:
            status_combo = getattr(self, "online_lib_status_filter", None)
            if (
                self._active_library_source_id != "local"
                and status_combo is not None
                and str(status_combo.currentData() or "all") == "on_reader"
            ):
                self._refresh_online_books_view()
                return

        tree = getattr(self, "online_lib_tree", None)
        if tree is None:
            return

        reader_color = self._get_reader_highlight_color() if hasattr(self, "_get_reader_highlight_color") else None
        reader_tip = tr("reader.tooltip_on_reader")

        tree.blockSignals(True)
        try:
            for i in range(tree.topLevelItemCount()):
                item = tree.topLevelItem(i)
                if item is None:
                    continue
                rid = str(item.data(0, _ROLE_REMOTE_ID) or "")
                book = self._online_books_by_rid.get(rid)
                raw_title = item.data(0, _ROLE_ONLINE_RAW_TITLE)
                if raw_title is None:
                    raw_title = book.title if book is not None else item.text(0)
                    item.setData(0, _ROLE_ONLINE_RAW_TITLE, raw_title)
                on_r = bool(
                    book is not None
                    and hasattr(self, "is_online_book_on_reader")
                    and self.is_online_book_on_reader(book)
                )
                if on_r:
                    item.setText(0, f"✓ {raw_title}")
                    item.setToolTip(0, reader_tip)
                    if reader_color is not None:
                        item.setForeground(0, reader_color)
                else:
                    item.setText(0, str(raw_title))
                    item.setToolTip(0, "")
                    item.setData(0, Qt.ItemDataRole.ForegroundRole, None)
        finally:
            tree.blockSignals(False)

    def _on_online_book_item_changed(self, item: QTreeWidgetItem, column: int) -> None:
        self._ensure_online_library_state()
        if column != 0 or item is None:
            return
        rid = item.data(0, _ROLE_REMOTE_ID)
        if not rid:
            return
        if item.checkState(0) == Qt.CheckState.Checked:
            self._online_checked_rids.add(str(rid))
        else:
            self._online_checked_rids.discard(str(rid))
        self._update_online_selection_buttons()

    def _clear_online_checked_books(self) -> None:
        self._ensure_online_library_state()
        self._online_checked_rids.clear()
        tree = getattr(self, "online_lib_tree", None)
        if tree is not None:
            tree.blockSignals(True)
            for i in range(tree.topLevelItemCount()):
                it = tree.topLevelItem(i)
                if it is not None and (it.flags() & Qt.ItemFlag.ItemIsUserCheckable):
                    it.setCheckState(0, Qt.CheckState.Unchecked)
            tree.blockSignals(False)
        self._update_online_selection_buttons()

    def _get_selected_online_books(self) -> list[RemoteBook]:
        self._ensure_online_library_state()
        if self._online_checked_rids:
            return [
                self._online_books_by_rid[rid]
                for rid in self._online_checked_rids
                if rid in self._online_books_by_rid
            ]
        tree = getattr(self, "online_lib_tree", None)
        if tree is None:
            return []
        selected: list[RemoteBook] = []
        for it in tree.selectedItems():
            rid = it.data(0, _ROLE_REMOTE_ID)
            if rid and str(rid) in self._online_books_by_rid:
                selected.append(self._online_books_by_rid[str(rid)])
        return selected

    def _update_online_selection_buttons(self) -> None:
        self._ensure_online_library_state()
        busy = self._is_online_library_busy()
        selected = self._get_selected_online_books()
        to_dl = sum(1 for b in selected if not b.is_drm_only and not b.is_downloaded and b.is_text)
        downloaded_sel = sum(1 for b in selected if b.is_downloaded and os.path.isfile(b.local_path))

        clear_btn = getattr(self, "online_lib_clear_checks_btn", None)
        if clear_btn is not None:
            clear_btn.setVisible(bool(self._online_checked_rids))

        dl_sel_btn = getattr(self, "online_lib_download_sel_btn", None)
        if dl_sel_btn is not None:
            dl_sel_btn.setEnabled((not busy) and to_dl > 0)
            dl_sel_btn.setText(
                tr("online_lib.btn_download_sel_count", count=to_dl)
                if to_dl > 0
                else tr("online_lib.btn_download_sel")
            )

        add_btn = getattr(self, "online_lib_add_conv_btn", None)
        if add_btn is not None:
            add_btn.setEnabled(downloaded_sel > 0)
            add_btn.setText(
                tr("library.btn_add_to_converter", count=downloaded_sel)
                if downloaded_sel > 0
                else tr("library.btn_add_to_converter_empty")
            )

        send_btn = getattr(self, "online_lib_send_reader_btn", None)
        if send_btn is not None:
            send_btn.setEnabled((not busy) and downloaded_sel > 0)
            send_btn.setText(
                tr("library.btn_send_to_reader", count=downloaded_sel)
                if downloaded_sel > 0
                else tr("library.btn_send_to_reader_empty")
            )

    @staticmethod
    def _build_online_import_entry(book: RemoteBook) -> dict:
        series = str(book.series or "").strip()
        serno = str(book.series_index or "").strip() if series else ""
        return {
            "path": book.local_path,
            "archive_entry": None,
            "display_name": os.path.basename(book.local_path),
            "from_library": True,
            "library_meta": {
                "title": str(book.title or "").strip(),
                "authors": list(book.authors or ()),
                "series": series,
                "num": serno,
                "genres": list(book.genres or ()),
                "lang": str(book.lang or "").strip().lower(),
                "annotation": str(book.annotation or "").strip(),
                "author_order": "first_last",
            },
        }

    def _add_online_books_to_converter(self) -> None:
        books = self._get_selected_online_books()
        entries = [
            self._build_online_import_entry(b)
            for b in books
            if b.is_downloaded and os.path.isfile(b.local_path)
        ]
        if not entries:
            self._notify_online_toast(tr("online_lib.msg_no_downloaded_selected"), kind="info")
            return
        self.enqueue_library_entries(entries)
        self._notify_online_toast(tr("library.msg_added_to_converter", count=len(entries)), kind="success")

    def _send_online_books_to_reader(self) -> None:
        self._ensure_online_library_state()
        if hasattr(self, "_has_blocking_workers") and self._has_blocking_workers():
            show_themed_message(self, tr("common.warning"), tr("common.busy_workers_warning"), "warning")
            return
        if self._is_online_library_busy():
            show_themed_message(self, tr("common.info"), tr("online_lib.warn_busy"), "info")
            return
        books = self._get_selected_online_books()
        entries = [
            self._build_online_import_entry(b)
            for b in books
            if b.is_downloaded and os.path.isfile(b.local_path)
        ]
        if not entries:
            self._notify_online_toast(tr("online_lib.msg_no_downloaded_selected"), kind="info")
            return

        self._import_progress_dlg = ImportProgressDialog(self)
        policy = self.app_settings.get("library_metadata_policy", "library_priority")
        worker = FileImportWorker([], set(), parent=self, explicit_entries=entries, library_metadata_policy=policy)
        self._import_worker = worker
        worker.progress.connect(self._import_progress_dlg.update_progress)
        if hasattr(self, "_cancel_import_worker"):
            self._import_progress_dlg.cancel_requested.connect(self._cancel_import_worker)
        else:
            self._import_progress_dlg.cancel_requested.connect(worker.requestInterruption)

        def _on_loaded(imported_items, cancelled, skipped_items=None):
            self._import_worker = None
            if getattr(self, "_closing", False):
                return
            timer = getattr(self, "_import_dlg_timer", None)
            if timer is not None and timer.isActive():
                timer.stop()
            dlg = getattr(self, "_import_progress_dlg", None)
            if dlg is not None:
                self._import_progress_dlg = None
                try:
                    dlg.finish_and_close()
                    dlg.deleteLater()
                except RuntimeError:
                    pass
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

        worker.finished_import.connect(_on_loaded)
        worker.finished.connect(worker.deleteLater)

        self._import_dlg_timer = QTimer(self)
        self._import_dlg_timer.setSingleShot(True)
        if hasattr(self, "_show_import_progress_dialog"):
            self._import_dlg_timer.timeout.connect(self._show_import_progress_dialog)
        self._import_dlg_timer.start(180)
        worker.start()

    def _show_online_tree_context_menu(self, pos) -> None:
        tree = getattr(self, "online_lib_tree", None)
        if tree is None:
            return
        books = self._get_selected_online_books()
        if not books:
            return

        menu = QMenu(self)
        to_dl = [b for b in books if not b.is_drm_only and not b.is_downloaded and b.is_text]
        downloaded = [b for b in books if b.is_downloaded and os.path.isfile(b.local_path)]

        if to_dl and not self._is_online_library_busy():
            act_dl = menu.addAction(tr("online_lib.ctx_download", count=len(to_dl)))
            act_dl.triggered.connect(self._download_selected_online_books)

        if downloaded:
            act_add = menu.addAction(
                tr("library.ctx_add_one")
                if len(downloaded) == 1
                else tr("library.ctx_add_multi", count=len(downloaded))
            )
            act_add.triggered.connect(self._add_online_books_to_converter)

            act_reader = menu.addAction(
                tr("library.ctx_send_to_reader_one")
                if len(downloaded) == 1
                else tr("library.ctx_send_to_reader_multi", count=len(downloaded))
            )
            act_reader.setEnabled(not self._is_online_library_busy())
            act_reader.triggered.connect(self._send_online_books_to_reader)

            if len(downloaded) == 1:
                act_open = menu.addAction(tr("online_lib.ctx_show_in_folder"))
                folder = os.path.dirname(downloaded[0].local_path)
                act_open.triggered.connect(lambda _=False, d=folder: QDesktopServices.openUrl(QUrl.fromLocalFile(d)))

        if not menu.isEmpty():
            menu.exec(tree.viewport().mapToGlobal(pos))
