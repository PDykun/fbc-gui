"""Представление (боковая панель источников, дерево каталога, выбор и контекстное меню) сетевых библиотек."""

from __future__ import annotations

import os
import re
from dataclasses import replace as dataclass_replace

from PyQt6.QtCore import Qt, QUrl
from PyQt6.QtGui import QAction, QDesktopServices, QPixmap
from PyQt6.QtWidgets import QFileDialog, QMenu, QTreeWidgetItem

from core.fbc_yaml_config import atomic_write_text
from core.i18n import LOCALE, tr
from core.library_services import build_shelf_membership_list
from core.online_libraries import (
    MEDIA_TYPE_COMIC,
    MEDIA_TYPE_TEXT,
    PROVIDER_AUTHOR_TODAY,
    PROVIDER_INPX,
    PROVIDER_INPX_7Z,
    PROVIDER_LITRES,
    PROVIDER_LOCAL_FOLDER,
    OnlineLibraryCatalogIndex,
    RemoteBook,
    get_book_local_files,
    resolve_book_local_file,
)
from core.online_libraries.services import (
    build_book_format_badges,
    build_online_book_details_html,
    can_write_back_local_book,
    describe_book_formats_tooltip,
    describe_book_status,
    describe_book_status_tooltip,
    filter_undownloaded_books,
    format_book_formats,
    format_book_series,
    get_book_web_url,
    is_inpx_source,
    is_local_cbr_book,
    is_local_folder_source,
    make_online_book_key,
    make_online_book_tracker_row,
    render_undownloaded_books_html,
    sort_online_library_sources,
    summarize_selected_books,
)
from ui.controllers.library_tree_view import (
    apply_tracker_item_presentation,
    get_tracker_status_labels,
)
from ui.dialogs import show_themed_message
from ui.dialogs.library_dialogs import make_color_dot_icon
from ui.svg_icons import SvgTextButton
from ui.widgets import ONLINE_FORMAT_BADGES_ROLE

ONLINE_RAIL_WIDTH_EXPANDED = 192
ONLINE_RAIL_WIDTH_COLLAPSED = 52

_ROLE_REMOTE_ID = Qt.ItemDataRole.UserRole + 101
_ROLE_ONLINE_RAW_TITLE = Qt.ItemDataRole.UserRole + 102


class OnlineLibraryViewMixin:
    """Миксин UI-представления сетевых библиотек: левый rail, дерево книг, подсветка ридера и меню."""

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

        for btn in self._online_rail_buttons.values():
            btn.set_icon_only(is_col)

        add_btn = getattr(self, "lib_rail_add_btn", None)
        if add_btn is not None:
            add_btn.set_icon_only(is_col)
            add_btn.setToolTip(tr("online_lib.btn_add_source"))

        io_btn = getattr(self, "lib_rail_io_btn", None)
        if io_btn is not None:
            io_btn.set_icon_only(is_col)
            io_btn.setToolTip(tr("online_lib.btn_io_menu"))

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
        sorted_sources = sort_online_library_sources(self._get_online_library_sources())

        for src in sorted_sources:
            if src.provider_type == PROVIDER_LITRES:
                icon_name = "litres"
                ptype_label = "LitRes"
            elif src.provider_type == PROVIDER_AUTHOR_TODAY:
                icon_name = "author_today"
                ptype_label = "Author.Today"
            elif src.provider_type == PROVIDER_LOCAL_FOLDER:
                icon_name = "folder"
                ptype_label = tr("online_lib.provider_local_folder_short")
            elif src.provider_type == PROVIDER_INPX:
                icon_name = "books"
                ptype_label = tr("online_lib.provider_inpx_short")
            elif src.provider_type == PROVIDER_INPX_7Z:
                icon_name = "books"
                ptype_label = tr("online_lib.provider_inpx_7z_short")
            else:
                icon_name = "globe"
                ptype_label = src.provider_type.upper()
            btn = SvgTextButton(icon_name, src.name, icon_size=15, icon_only=collapsed)
            btn.setObjectName("SourceRailBtn")
            btn.setProperty("source_id", src.source_id)
            btn.setToolTip(f"{src.name} ({ptype_label})")
            sid = src.source_id
            btn.clicked.connect(lambda _checked=False, s=sid: self._select_library_source(s))
            lay.addWidget(btn)
            self._online_rail_buttons[sid] = btn

        if self._active_library_source_id not in self._online_rail_buttons:
            self._active_library_source_id = next(iter(self._online_rail_buttons), "")

        self._apply_library_rail_collapsed(collapsed, save=False)
        self._update_library_rail_active_styles()

    def _update_library_rail_active_styles(self) -> None:
        self._ensure_online_library_state()
        active_id = self._active_library_source_id or ""
        for sid, btn in self._online_rail_buttons.items():
            btn.setProperty("active", "true" if sid == active_id else "false")
            st = btn.style()
            if st is not None:
                st.unpolish(btn)
                st.polish(btn)

    def _set_online_busy_ui(self, busy: bool, status_text: str = "") -> None:
        for attr in (
            "online_lib_sync_btn",
            "online_lib_edit_btn",
            "online_lib_delete_btn",
            "online_lib_download_sel_btn",
            "online_lib_download_all_btn",
            "online_lib_send_reader_btn",
            "online_lib_delete_books_btn",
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

    def _on_online_dl_progress(self, done: int, total: int, _dl_b: int, _exp_b: int, title: str) -> None:
        prog = getattr(self, "online_lib_progress_bar", None)
        if prog is not None:
            prog.setRange(0, max(1, total))
            prog.setValue(min(done, max(1, total)))
        lbl = getattr(self, "online_lib_status_lbl", None)
        if lbl is not None:
            lbl.setText(tr("online_lib.status_downloading", cur=done, total=total, title=title))

    def _active_online_allow_comics(self, src=None) -> bool:
        if src is None:
            src = self._get_online_source_by_id(self._active_library_source_id)
        return bool(src is not None and MEDIA_TYPE_COMIC in tuple(src.include_media_types or ()))

    def _sync_online_toolbar_for_source(self, src) -> None:
        is_local = is_local_folder_source(src)
        for attr in (
            "online_lib_download_sel_btn",
            "online_lib_download_all_btn",
            "online_lib_select_undownloaded_btn",
            "online_lib_export_html_btn",
        ):
            w = getattr(self, attr, None)
            if w is not None:
                w.setVisible(not is_local)

        del_books_btn = getattr(self, "online_lib_delete_books_btn", None)
        if del_books_btn is not None:
            del_books_btn.setVisible(is_local)

        sync_btn = getattr(self, "online_lib_sync_btn", None)
        if sync_btn is not None:
            sync_btn.setText(tr("online_lib.btn_rescan") if is_local else tr("online_lib.btn_sync"))

        status_combo = getattr(self, "online_lib_status_filter", None)
        target_mode = "local" if is_local else "cloud"
        if status_combo is not None and getattr(self, "_online_filter_mode", None) != target_mode:
            self._online_filter_mode = target_mode
            status_combo.blockSignals(True)
            status_combo.clear()
            if is_local:
                status_combo.addItem(tr("online_lib.filter_all"), "all")
                status_combo.addItem(tr("online_lib.filter_books"), "text")
                status_combo.addItem(tr("online_lib.filter_comics"), "comic")
                status_combo.addItem(tr("online_lib.filter_on_reader"), "on_reader")
            else:
                status_combo.addItem(tr("online_lib.filter_all"), "all")
                status_combo.addItem(tr("online_lib.filter_downloaded"), "downloaded")
                status_combo.addItem(tr("online_lib.filter_cloud"), "cloud")
                status_combo.addItem(tr("online_lib.filter_drm"), "drm")
                status_combo.addItem(tr("online_lib.filter_on_reader"), "on_reader")
            status_combo.setCurrentIndex(0)
            status_combo.blockSignals(False)

    def _format_online_book_status(self, book: RemoteBook) -> str:
        src = self._get_online_source_by_id(self._active_library_source_id)
        key, params = describe_book_status(
            book,
            allow_comics=self._active_online_allow_comics(src),
            local_folder=is_local_folder_source(src),
        )
        return tr(key, **params)

    def _get_online_tracker_filters(self) -> tuple[str, int | None]:
        st_cb = getattr(self, "online_lib_reading_filter", None)
        sh_cb = getattr(self, "online_lib_shelf_filter", None)
        st = str(st_cb.currentData() or "all") if st_cb is not None else "all"
        sh_raw = sh_cb.currentData() if sh_cb is not None else None
        sh = int(sh_raw) if sh_raw else None
        return st, sh

    def _sync_online_card_tracker(self, book: RemoteBook | None) -> None:
        bar = getattr(self, "online_lib_tracker_bar", None)
        if bar is None:
            return
        self._online_syncing_card = True
        try:
            if book is None or not hasattr(self, "_get_user_state_store"):
                bar.setEnabled(False)
                st_cb = getattr(self, "online_lib_tracker_status_combo", None)
                if st_cb is not None:
                    st_cb.setCurrentIndex(0)
                rat = getattr(self, "online_lib_tracker_rating", None)
                if rat is not None:
                    rat.set_rating(None, emit=False)
                sh_btn = getattr(self, "online_lib_tracker_shelves_btn", None)
                if sh_btn is not None:
                    sh_btn.setText(tr("library.btn_shelves"))
                    if hasattr(sh_btn, "set_badge_count"):
                        sh_btn.set_badge_count(0)
                note_ed = getattr(self, "online_lib_tracker_note_edit", None)
                if note_ed is not None:
                    note_ed.clear()
                return

            bar.setEnabled(True)
            store = self._get_user_state_store()
            row = make_online_book_tracker_row(book)
            item = store.get_item(book_row=row)
            bk_key = item.book_key if item is not None else make_online_book_key(book)
            shelf_ids = store.get_book_shelf_ids(bk_key)

            st_cb = getattr(self, "online_lib_tracker_status_combo", None)
            if st_cb is not None:
                st_val = item.status if item is not None else ""
                idx = st_cb.findData(st_val)
                st_cb.setCurrentIndex(idx if idx >= 0 else 0)
            rat = getattr(self, "online_lib_tracker_rating", None)
            if rat is not None:
                rat.set_rating(item.rating if item is not None else None, emit=False)
            sh_btn = getattr(self, "online_lib_tracker_shelves_btn", None)
            if sh_btn is not None:
                sh_btn.setText(tr("library.btn_shelves"))
                if hasattr(sh_btn, "set_badge_count"):
                    sh_btn.set_badge_count(len(shelf_ids))
            note_ed = getattr(self, "online_lib_tracker_note_edit", None)
            if note_ed is not None:
                note_ed.setText(item.user_note if item is not None else "")
        finally:
            self._online_syncing_card = False

    def _clear_online_book_details(self) -> None:
        self._ensure_online_library_state()
        if hasattr(self, "_flush_online_card_note_save"):
            self._flush_online_card_note_save()
        self._online_preview_req_id = int(getattr(self, "_online_preview_req_id", 0)) + 1
        self._online_current_book = None
        self._sync_online_card_tracker(None)
        det = getattr(self, "online_lib_book_details", None)
        if det is not None:
            det.clear()
        cov = getattr(self, "online_lib_book_cover", None)
        if cov is not None:
            cov.setPixmap(QPixmap())
            cov.setText(tr("library.cover_placeholder"))

    def _render_online_book_details(self, book: RemoteBook, details: dict | None = None) -> None:
        src = self._get_online_source_by_id(self._active_library_source_id)
        det = getattr(self, "online_lib_book_details", None)
        if det is not None:
            html_txt = build_online_book_details_html(
                book,
                details,
                tr_fn=tr,
                is_local_folder=is_local_folder_source(src),
            )
            det.setHtml(html_txt)
        cov = getattr(self, "online_lib_book_cover", None)
        if cov is not None:
            if details is None:
                cov.setPixmap(QPixmap())
                cov.setText(tr("library.cover_loading"))
            else:
                cov_bytes = details.get("cover_bytes")
                if cov_bytes:
                    pix = QPixmap()
                    if pix.loadFromData(cov_bytes) and not pix.isNull():
                        scaled = pix.scaled(
                            190,
                            270,
                            Qt.AspectRatioMode.KeepAspectRatio,
                            Qt.TransformationMode.SmoothTransformation,
                        )
                        cov.setText("")
                        cov.setPixmap(scaled)
                    else:
                        cov.setPixmap(QPixmap())
                        cov.setText(tr("library.cover_missing"))
                else:
                    cov.setPixmap(QPixmap())
                    cov.setText(tr("library.cover_missing"))

    def _on_online_book_current_changed(self, current: QTreeWidgetItem | None, _previous=None) -> None:
        self._ensure_online_library_state()
        if hasattr(self, "_flush_online_card_note_save"):
            self._flush_online_card_note_save()
        if current is None:
            self._clear_online_book_details()
            return
        rid = str(current.data(0, _ROLE_REMOTE_ID) or "")
        book = self._online_books_by_rid.get(rid)
        if book is None:
            self._clear_online_book_details()
            return
        self._online_current_book = book
        self._sync_online_card_tracker(book)
        self._online_preview_req_id = int(getattr(self, "_online_preview_req_id", 0)) + 1
        req_id = self._online_preview_req_id
        src = self._get_online_source_by_id(self._active_library_source_id)
        resolved_path, resolved_fmt = resolve_book_local_file(
            book,
            preferred_formats=src.format_priority if src is not None else None,
            verify_exists=True,
        )
        if resolved_path:
            preview_book = (
                dataclass_replace(book, local_path=resolved_path, local_format=resolved_fmt)
                if resolved_path != book.local_path
                else book
            )
            self._render_online_book_details(book, details=None)
            self._get_online_library_task_runner().start_preview(
                req_id,
                preview_book,
                on_done=self._apply_online_book_preview,
            )
        else:
            self._render_online_book_details(book, details={})

    def _apply_online_book_preview(self, req_id: int, book: RemoteBook, details: dict) -> None:
        if getattr(self, "_closing", False):
            return
        if req_id != getattr(self, "_online_preview_req_id", 0):
            return
        self._render_online_book_details(book, details=details)

    def _refresh_online_books_view(self, *, select_remote_id: str | None = None) -> None:
        self._ensure_online_library_state()
        src = self._get_online_source_by_id(self._active_library_source_id)
        if src is None:
            self._clear_online_book_details()
            return

        is_local = is_local_folder_source(src)
        self._sync_online_toolbar_for_source(src)

        title_lbl = getattr(self, "online_lib_title_lbl", None)
        if title_lbl is not None:
            if src.provider_type == PROVIDER_AUTHOR_TODAY:
                ptype_label = "Author.Today"
            elif src.provider_type == PROVIDER_LITRES:
                ptype_label = "LitRes"
            elif is_local:
                ptype_label = tr("online_lib.provider_local_folder_short")
            else:
                ptype_label = src.provider_type.upper()
            title_lbl.setText(f"{src.name}  ({ptype_label})")

        media_types = tuple(src.include_media_types or (MEDIA_TYPE_TEXT,))
        allow_comics = MEDIA_TYPE_COMIC in media_types

        search_edit = getattr(self, "online_lib_search_edit", None)
        query = search_edit.text().strip() if search_edit is not None else ""

        status_combo = getattr(self, "online_lib_status_filter", None)
        status_filter = str(status_combo.currentData() or "all") if status_combo is not None else "all"
        query_media_types = media_types
        if is_local and status_filter == "text":
            query_media_types = (MEDIA_TYPE_TEXT,)
            query_status_filter = "all"
        elif is_local and status_filter == "comic":
            query_media_types = (MEDIA_TYPE_COMIC,)
            query_status_filter = "all"
        else:
            query_status_filter = "all" if status_filter == "on_reader" else status_filter

        db_path = os.path.abspath(self._online_catalog_db_path())
        source_id = src.source_id
        last_sync_ts = src.last_sync_ts

        def _run_query(
            p: str = db_path,
            sid: str = source_id,
            mtypes: tuple[str, ...] = media_types,
            local_flag: bool = is_local,
            q: str = query,
            qmtypes: tuple[str, ...] = query_media_types,
            qsf: str = query_status_filter,
        ) -> dict:
            index = OnlineLibraryCatalogIndex(p)
            counts = index.get_counts(sid, media_types=mtypes)
            media_counts = index.get_media_counts(sid, media_types=mtypes) if local_flag else None
            res = index.search(
                sid,
                q,
                media_types=qmtypes,
                status_filter=qsf,
                limit=500,
            )
            return {
                "counts": counts,
                "media_counts": media_counts,
                "search": res,
            }

        def _on_done(
            payload: dict,
            sid: str = source_id,
            local_flag: bool = is_local,
            sync_ts: float = last_sync_ts,
            comics_ok: bool = allow_comics,
            s_filter: str = status_filter,
            sel_rid: str | None = select_remote_id,
        ) -> None:
            self._apply_online_books_view_result(
                payload,
                source_id=sid,
                is_local=local_flag,
                last_sync_ts=sync_ts,
                allow_comics=comics_ok,
                status_filter=s_filter,
                select_remote_id=sel_rid,
            )

        def _on_err(_err: str) -> None:
            pass

        self._get_online_library_task_runner().start_query_task(
            _run_query,
            on_done=_on_done,
            on_error=_on_err,
        )

    def _apply_online_books_view_result(
        self,
        payload: dict,
        *,
        source_id: str,
        is_local: bool,
        last_sync_ts: float,
        allow_comics: bool,
        status_filter: str,
        select_remote_id: str | None = None,
    ) -> None:
        if getattr(self, "_closing", False):
            return
        if getattr(self, "_active_library_source_id", "") != source_id:
            return

        counts = payload.get("counts") or {"total": 0, "downloaded": 0, "cloud": 0, "drm": 0}
        media_counts = payload.get("media_counts")
        res = payload.get("search") or {}

        status_lbl = getattr(self, "online_lib_status_lbl", None)
        if status_lbl is not None and not self._is_online_library_busy():
            if counts["total"] == 0 and last_sync_ts <= 0:
                status_lbl.setText(
                    tr("online_lib.status_not_scanned") if is_local else tr("online_lib.status_not_synced")
                )
            elif is_local and media_counts is not None:
                status_lbl.setText(
                    tr(
                        "online_lib.status_summary_local",
                        total=media_counts["total"],
                        books=media_counts["books"],
                        comics=media_counts["comics"],
                    )
                )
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

        reading_flt, shelf_flt = self._get_online_tracker_filters()
        if (reading_flt != "all" or shelf_flt is not None) and hasattr(self, "_get_user_state_store"):
            try:
                store = self._get_user_state_store()
                items = [
                    b
                    for b in items
                    if store.matches_filter(
                        make_online_book_tracker_row(b),
                        status_filter=reading_flt,
                        shelf_id=shelf_flt,
                    )
                ]
                total = len(items)
                truncated = False
            except Exception:
                pass

        tree = getattr(self, "online_lib_tree", None)
        if tree is None:
            return

        prev_rid = select_remote_id
        if not prev_rid:
            cur_it = tree.currentItem()
            if cur_it is not None:
                prev_rid = str(cur_it.data(0, _ROLE_REMOTE_ID) or "") or None

        tree.blockSignals(True)
        tree.setUpdatesEnabled(False)
        try:
            tree.clear()
            self._online_books_by_rid.clear()
            target_item: QTreeWidgetItem | None = None

            for book in items:
                self._online_books_by_rid[book.remote_id] = book
                series_txt = format_book_series(book)
                fmts_txt = format_book_formats(book)
                status_txt = self._format_online_book_status(book)

                item = QTreeWidgetItem([book.title, book.author_display, series_txt, fmts_txt, status_txt])
                item.setData(0, _ROLE_REMOTE_ID, book.remote_id)
                item.setData(0, _ROLE_ONLINE_RAW_TITLE, book.title)
                item.setData(3, ONLINE_FORMAT_BADGES_ROLE, build_book_format_badges(book, max_items=5))
                fmt_tip = describe_book_formats_tooltip(book, tr_fn=tr)
                if fmt_tip:
                    item.setToolTip(3, fmt_tip)
                if book.is_text or (allow_comics and book.is_comic):
                    item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                    checked = book.remote_id in self._online_checked_rids
                    item.setCheckState(0, Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
                else:
                    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsUserCheckable)
                status_tip = describe_book_status_tooltip(book)
                if status_tip:
                    item.setToolTip(4, status_tip)
                tree.addTopLevelItem(item)
                if prev_rid and book.remote_id == prev_rid:
                    target_item = item

            if target_item is not None:
                tree.setCurrentItem(target_item)
        finally:
            tree.setUpdatesEnabled(True)
            tree.blockSignals(False)
        self._refresh_online_library_reader_highlights(_from_view=True)

        count_lbl = getattr(self, "online_lib_count_lbl", None)
        if count_lbl is not None:
            if truncated:
                count_lbl.setText(tr("library.results_truncated", shown=len(items), total=total))
            else:
                count_lbl.setText(tr("library.results_count", total=total))

        self._update_online_selection_buttons()
        if target_item is not None:
            self._on_online_book_current_changed(target_item)
        else:
            self._clear_online_book_details()

    def _refresh_online_library_reader_highlights(self, *, _from_view: bool = False) -> None:
        self._ensure_online_library_state()
        if not _from_view:
            status_combo = getattr(self, "online_lib_status_filter", None)
            active_src = self._get_online_source_by_id(self._active_library_source_id)
            if (
                active_src is not None
                and not is_inpx_source(active_src)
                and status_combo is not None
                and str(status_combo.currentData() or "all") == "on_reader"
            ):
                self._refresh_online_books_view()
                return

        tree = getattr(self, "online_lib_tree", None)
        if tree is None:
            return

        reader_color = self._get_reader_highlight_color() if hasattr(self, "_get_reader_highlight_color") else None
        reader_tip = (
            self.get_reader_highlight_tooltip()
            if hasattr(self, "get_reader_highlight_tooltip")
            else tr("reader.tooltip_on_reader")
        )
        status_colors = self._get_tracker_status_colors() if hasattr(self, "_get_tracker_status_colors") else {}
        store = None
        if hasattr(self, "_get_user_state_store"):
            try:
                store = self._get_user_state_store()
            except Exception:
                store = None
        status_labels = get_tracker_status_labels()
        col_count = tree.columnCount()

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
                tr_item = (
                    store.get_item(book_row=make_online_book_tracker_row(book))
                    if (store is not None and book is not None)
                    else None
                )
                apply_tracker_item_presentation(
                    item,
                    str(raw_title),
                    on_reader=on_r,
                    status=tr_item.status if tr_item is not None else None,
                    progress_pct=tr_item.progress_pct if tr_item is not None else 0,
                    col_count=col_count,
                    reader_color=reader_color,
                    reader_tip=reader_tip,
                    status_colors=status_colors,
                    status_labels=status_labels,
                )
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

    def _select_all_undownloaded_online_books(self) -> None:
        self._ensure_online_library_state()
        allow_comics = self._active_online_allow_comics()
        undownloaded_rids = {
            b.remote_id
            for b in filter_undownloaded_books(list(self._online_books_by_rid.values()), allow_comics=allow_comics)
        }
        if not undownloaded_rids:
            self._notify_online_toast(tr("online_lib.msg_no_undownloaded"), kind="info")
            return
        self._online_checked_rids = set(undownloaded_rids)
        tree = getattr(self, "online_lib_tree", None)
        if tree is not None:
            tree.blockSignals(True)
            for i in range(tree.topLevelItemCount()):
                it = tree.topLevelItem(i)
                if it is None or not (it.flags() & Qt.ItemFlag.ItemIsUserCheckable):
                    continue
                rid = str(it.data(0, _ROLE_REMOTE_ID) or "")
                it.setCheckState(
                    0,
                    Qt.CheckState.Checked if rid in undownloaded_rids else Qt.CheckState.Unchecked,
                )
            tree.blockSignals(False)
        self._update_online_selection_buttons()

    def _open_online_book_on_website(self, book: RemoteBook) -> None:
        src = self._get_online_source_by_id(self._active_library_source_id)
        url = get_book_web_url(book, src)
        if url:
            QDesktopServices.openUrl(QUrl(url))

    def _export_undownloaded_online_books_html(self, *, save_path: str | None = None) -> str:
        self._ensure_online_library_state()
        src = self._get_online_source_by_id(self._active_library_source_id)
        allow_comics = self._active_online_allow_comics(src)
        selected = self._get_selected_online_books()
        if selected:
            target_books = filter_undownloaded_books(selected, allow_comics=allow_comics)
        else:
            target_books = filter_undownloaded_books(
                list(self._online_books_by_rid.values()), allow_comics=allow_comics
            )
        if not target_books:
            self._notify_online_toast(tr("online_lib.msg_no_undownloaded"), kind="info")
            return ""

        chosen_path = save_path
        if not chosen_path:
            src_slug = re.sub(r"[^A-Za-z0-9_.-]+", "_", (src.name if src is not None else "books")).strip("_") or "books"
            default_file = os.path.join(os.path.expanduser("~"), f"{src_slug}_undownloaded.html")
            chosen_path, _flt = QFileDialog.getSaveFileName(
                self,
                tr("online_lib.dlg_export_html_title"),
                default_file,
                tr("online_lib.filter_html"),
            )
        if not chosen_path:
            return ""
        if not chosen_path.lower().endswith((".html", ".htm")):
            chosen_path += ".html"

        src_name = src.name if src is not None else ""
        html_doc = render_undownloaded_books_html(
            target_books,
            source=src,
            source_name=src_name,
            title=tr("online_lib.html_title", name=src_name) if src_name else "",
            lang=getattr(LOCALE, "lang", "ru"),
            status_resolver=self._format_online_book_status,
            col_labels=tr("online_lib.html_columns"),
            link_label=tr("online_lib.html_open_link"),
        )
        try:
            atomic_write_text(chosen_path, html_doc)
        except OSError as exc:
            show_themed_message(self, tr("common.error"), tr("online_lib.err_export_html", error=str(exc)), "error")
            return ""

        self._notify_online_toast(
            tr("online_lib.toast_html_exported", count=len(target_books), path=os.path.basename(chosen_path)),
            kind="success",
        )
        return chosen_path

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
        src = self._get_online_source_by_id(self._active_library_source_id)
        allow_comics = self._active_online_allow_comics(src)
        selected_books = self._get_selected_online_books()
        selection = summarize_selected_books(
            selected_books,
            allow_comics=allow_comics,
            preferred_formats=src.format_priority if src is not None else None,
        )
        to_dl = len(selection.downloadable)
        downloaded_sel = len(selection.downloaded)
        undownloaded_visible = filter_undownloaded_books(
            list(self._online_books_by_rid.values()), allow_comics=allow_comics
        )
        undownloaded_target = (
            filter_undownloaded_books(selected_books, allow_comics=allow_comics)
            if selected_books
            else undownloaded_visible
        )

        checked_cnt = len(self._online_checked_rids)
        clear_btn = getattr(self, "online_lib_clear_checks_btn", None)
        if clear_btn is not None:
            clear_btn.setVisible(checked_cnt > 0)
            clear_btn.setText(tr("library.btn_clear_checks"))
            if hasattr(clear_btn, "set_badge_count"):
                clear_btn.set_badge_count(checked_cnt)

        sel_undl_btn = getattr(self, "online_lib_select_undownloaded_btn", None)
        if sel_undl_btn is not None:
            sel_undl_btn.setEnabled(bool(undownloaded_visible))

        export_html_btn = getattr(self, "online_lib_export_html_btn", None)
        if export_html_btn is not None:
            export_html_btn.setEnabled(bool(undownloaded_target))

        dl_sel_btn = getattr(self, "online_lib_download_sel_btn", None)
        if dl_sel_btn is not None:
            dl_sel_btn.setEnabled((not busy) and to_dl > 0)
            dl_sel_btn.setText(tr("online_lib.btn_download_sel"))
            if hasattr(dl_sel_btn, "set_badge_count"):
                dl_sel_btn.set_badge_count(to_dl)

        add_btn = getattr(self, "online_lib_add_conv_btn", None)
        if add_btn is not None:
            add_btn.setEnabled(downloaded_sel > 0)
            add_btn.setText(tr("library.btn_add_to_converter_empty"))
            if hasattr(add_btn, "set_badge_count"):
                add_btn.set_badge_count(downloaded_sel)

        send_btn = getattr(self, "online_lib_send_reader_btn", None)
        if send_btn is not None:
            send_btn.setEnabled((not busy) and downloaded_sel > 0)
            send_btn.setText(tr("library.btn_send_to_reader_empty"))
            if hasattr(send_btn, "set_badge_count"):
                send_btn.set_badge_count(downloaded_sel)

        del_books_btn = getattr(self, "online_lib_delete_books_btn", None)
        if del_books_btn is not None:
            is_local = is_local_folder_source(src)
            local_sel = len(selected_books) if is_local else 0
            del_books_btn.setVisible(is_local)
            del_books_btn.setEnabled((not busy) and is_local and local_sel > 0)
            del_books_btn.setText(tr("online_lib.btn_delete_books"))
            if hasattr(del_books_btn, "set_badge_count"):
                del_books_btn.set_badge_count(local_sel)

    def _show_online_tree_context_menu(self, pos) -> None:
        tree = getattr(self, "online_lib_tree", None)
        if tree is None:
            return
        books = self._get_selected_online_books()
        if not books:
            return

        src = self._get_online_source_by_id(self._active_library_source_id)
        allow_comics = self._active_online_allow_comics(src)
        pref_formats = src.format_priority if src is not None else None
        menu = QMenu(self)
        selection = summarize_selected_books(
            books,
            allow_comics=allow_comics,
            preferred_formats=pref_formats,
        )
        to_dl = selection.downloadable
        downloaded = selection.downloaded
        undownloaded = filter_undownloaded_books(books, allow_comics=allow_comics)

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
                single_book = downloaded[0]
                local_copies = get_book_local_files(single_book, verify_exists=True)
                if len(local_copies) > 1:
                    add_fmt_menu = menu.addMenu(tr("online_lib.ctx_format_add_menu"))
                    reader_fmt_menu = menu.addMenu(tr("online_lib.ctx_format_reader_menu"))
                    reader_fmt_menu.setEnabled(not self._is_online_library_busy())
                    folder_fmt_menu = menu.addMenu(tr("online_lib.ctx_format_folder_menu"))
                    for fmt_key, meta in local_copies.items():
                        fmt_label = fmt_key.upper()
                        act_add_f = add_fmt_menu.addAction(fmt_label)
                        act_add_f.triggered.connect(
                            lambda _=False, f=fmt_key: self._add_online_books_to_converter(explicit_format=f)
                        )
                        act_rdr_f = reader_fmt_menu.addAction(fmt_label)
                        act_rdr_f.triggered.connect(
                            lambda _=False, f=fmt_key: self._send_online_books_to_reader(explicit_format=f)
                        )
                        copy_dir = os.path.dirname(str(meta.get("path") or ""))
                        act_dir_f = folder_fmt_menu.addAction(fmt_label)
                        act_dir_f.triggered.connect(
                            lambda _=False, d=copy_dir: QDesktopServices.openUrl(QUrl.fromLocalFile(d))
                        )

            if is_local_folder_source(src):
                act_organize = menu.addAction(
                    tr("online_lib.ctx_organize_one")
                    if len(downloaded) == 1
                    else tr("online_lib.ctx_organize_multi", count=len(downloaded))
                )
                act_organize.setEnabled(not self._is_online_library_busy())
                act_organize.triggered.connect(
                    lambda _=False, bks=list(downloaded): self._organize_online_local_books(bks)
                )

            if len(downloaded) == 1:
                single_book = downloaded[0]
                if can_write_back_local_book(single_book):
                    act_edit = menu.addAction(tr("online_lib.ctx_edit_metadata"))
                    act_edit.setEnabled(not self._is_online_library_busy())
                    act_edit.triggered.connect(lambda _=False, b=single_book: self._edit_online_local_book(b))
                if is_local_cbr_book(single_book):
                    act_cbr = menu.addAction(tr("online_lib.ctx_cbr_to_cbz"))
                    act_cbr.setEnabled(not self._is_online_library_busy())
                    act_cbr.triggered.connect(lambda _=False, b=single_book: self._convert_online_local_cbr(b))
                act_open = menu.addAction(tr("online_lib.ctx_show_in_folder"))
                resolved_path, _resolved_fmt = resolve_book_local_file(
                    single_book,
                    preferred_formats=pref_formats,
                    verify_exists=True,
                )
                target_path = resolved_path or single_book.local_path
                folder = os.path.dirname(target_path)
                act_open.triggered.connect(lambda _=False, d=folder: QDesktopServices.openUrl(QUrl.fromLocalFile(d)))

        if is_local_folder_source(src) and books:
            if not menu.isEmpty():
                menu.addSeparator()
            act_del_books = menu.addAction(
                tr("online_lib.ctx_delete_one")
                if len(books) == 1
                else tr("online_lib.ctx_delete_multi", count=len(books))
            )
            act_del_books.setEnabled(not self._is_online_library_busy())
            act_del_books.triggered.connect(
                lambda _=False, bks=list(books): self._delete_online_local_books(bks)
            )

        if hasattr(self, "_get_user_state_store"):
            if not menu.isEmpty():
                menu.addSeparator()
            store = self._get_user_state_store()
            tracker_rows = [make_online_book_tracker_row(b) for b in books]
            cur_status: str | None = None
            if len(books) == 1:
                cur_it = store.get_item(book_row=tracker_rows[0])
                cur_status = cur_it.status if cur_it is not None else ""

            st_menu = menu.addMenu(tr("library.ctx_status_menu"))
            for label_key, st_val in (
                ("library.status_want", "want"),
                ("library.status_reading", "reading"),
                ("library.status_read", "read"),
                ("library.status_dropped", "dropped"),
                ("library.status_none", ""),
            ):
                act_st = st_menu.addAction(tr(label_key))
                if cur_status is not None:
                    act_st.setCheckable(True)
                    act_st.setChecked(cur_status == st_val)
                act_st.triggered.connect(
                    lambda _=False, bks=books, st=st_val: self._apply_online_books_status(bks, st)
                )

            sh_menu = menu.addMenu(tr("library.ctx_shelves_menu"))
            memberships = build_shelf_membership_list(store, tracker_rows)
            for m in memberships:
                act_sh = QAction(make_color_dot_icon(m.color_hex), m.name, sh_menu)
                act_sh.setCheckable(True)
                act_sh.setChecked(m.checked)
                target_present = not m.checked
                act_sh.triggered.connect(
                    lambda _=False, bks=books, sid=m.shelf_id, p=target_present: self._apply_online_books_shelf(
                        bks, sid, p
                    )
                )
                sh_menu.addAction(act_sh)
            if memberships:
                sh_menu.addSeparator()
            act_new_sh = sh_menu.addAction(tr("library.menu_new_shelf"))
            act_new_sh.triggered.connect(
                lambda _=False, bks=books: self._create_shelf_and_assign_online_books(bks)
            )
            if len(books) == 1 and hasattr(self, "open_book_highlights_dialog"):
                single_b = books[0]
                bk_key = make_online_book_key(single_b)
                hl_count = store.count_highlights(bk_key) if hasattr(store, "count_highlights") else 0
                hl_label = (
                    tr("library.ctx_highlights_count", count=hl_count)
                    if hl_count > 0
                    else tr("library.ctx_highlights")
                )
                act_hl = menu.addAction(hl_label)
                act_hl.triggered.connect(
                    lambda _=False, k=bk_key, t=single_b.title, a=single_b.author_display: self.open_book_highlights_dialog(
                        k, title=t, author=a
                    )
                )

        if len(books) == 1:
            web_url = get_book_web_url(books[0], src)
            if web_url:
                if not menu.isEmpty():
                    menu.addSeparator()
                act_site = menu.addAction(tr("online_lib.ctx_open_website"))
                act_site.triggered.connect(lambda _=False, u=web_url: QDesktopServices.openUrl(QUrl(u)))

        if undownloaded:
            if not menu.isEmpty() and len(books) != 1:
                menu.addSeparator()
            act_export = menu.addAction(tr("online_lib.ctx_export_html", count=len(undownloaded)))
            act_export.triggered.connect(lambda _=False: self._export_undownloaded_online_books_html())

        try:
            if not menu.isEmpty():
                menu.exec(tree.viewport().mapToGlobal(pos))
        finally:
            menu.deleteLater()
