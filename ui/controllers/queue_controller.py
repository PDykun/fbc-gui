import os

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import QDialog, QFileDialog, QMenu, QTableWidgetItem

from core.config import DEFAULT_OUTPUT_FORMAT
from core.cover_studio import CoverSpec
from core.fb2_genres import normalize_genre_list
from core.fb2_processor import (
    COVER_PREVIEW_SIZE,
    DEFAULT_LIBRARY_METADATA_POLICY,
    apply_batch_spam_cleanup,
    apply_fb2_typography,
    apply_spam_cleanup,
    book_matches_filter,
    copy_meta_dict,
    detect_source_format,
    execute_organize_fb2_plan,
    export_cleaned_fb2,
    find_duplicate_item_ids,
    fit_image_to_cover_size,
    get_book_xml,
    inspect_fb2,
    load_cleaner_rules,
    merge_fb2_books_to_omnibus,
    merge_library_metadata,
    parse_metadata,
    refresh_book_warnings,
    repair_book_in_source,
    save_book_changes_to_source,
    save_cleaned_xml_to_source,
    scan_books_for_spam_batch,
    scan_fb2_for_spam,
    simulate_fbc_target,
    write_session_cleaned_fb2,
)
from core.i18n import LOCALE, tr
from core.logger import get_logger
from core.undo_commands import (
    RemoveBooksCommand,
    ReorderBooksCommand,
    UpdateBooksCommand,
    snapshot_book_state,
)
from core.workers import BackgroundTaskWorker, FileImportWorker, ProgressTaskWorker
from ui.dialogs import (
    AudiobookDialog,
    BatchCleanerDialog,
    BatchEditDialog,
    BookEditDialog,
    BookInspectorDialog,
    CoverStudioDialog,
    ImportProgressDialog,
    MetadataLookupDialog,
    OrganizeBooksDialog,
    XRayDialog,
    apply_cover_studio_to_books,
    show_themed_message,
)
from ui.pages import PAGE_CONVERTER_INDEX
from ui.widgets import BOOK_FORMAT_BADGE_ROLE

logger = get_logger("app")


class QueueController:
    """Контроллер таблицы книг, импорта, фильтрации, Undo/Redo, обложек и метаданных."""

    @staticmethod
    def _make_file_cell_item(item_id, data):
        display_name = data.get("display_name") or os.path.basename(data.get("path", ""))
        fmt_badge = data.get("source_format")
        if not fmt_badge and data.get("path"):
            fmt_badge = detect_source_format(data.get("path", ""), data.get("archive_entry"))
            data["source_format"] = fmt_badge
        it_file = QTableWidgetItem(display_name)
        it_file.setData(Qt.ItemDataRole.UserRole, item_id)
        if fmt_badge:
            it_file.setData(BOOK_FORMAT_BADGE_ROLE, fmt_badge)
        it_file.setFlags(it_file.flags() & ~Qt.ItemFlag.ItemIsEditable)
        return it_file

    def _repopulate_table_from_files_data(self, selected_id=None):
        if not hasattr(self, "table"):
            return
        self._updating_table_items = True
        was_sorting = self.table.isSortingEnabled()
        self.table.setSortingEnabled(False)
        try:
            self.table.setRowCount(0)
            sel_row = -1
            for item_id, data in self.files_data.items():
                data["item_id"] = item_id
                row = self.table.rowCount()
                self.table.insertRow(row)
                meta = data["meta"]
                it_file = self._make_file_cell_item(item_id, data)
                self.table.setItem(row, 0, it_file)
                self.table.setItem(row, 1, QTableWidgetItem(meta["last"]))
                self.table.setItem(row, 2, QTableWidgetItem(meta["first"]))
                self.table.setItem(row, 3, QTableWidgetItem(meta["mid"]))
                self.table.setItem(row, 4, QTableWidgetItem(meta["series"]))
                self.table.setItem(row, 5, QTableWidgetItem(meta["num"]))
                self.table.setItem(row, 6, QTableWidgetItem(meta["title"]))
                it_target = QTableWidgetItem(self.simulate_fbc_target(meta))
                it_target.setFlags(it_target.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.table.setItem(row, 7, it_target)
                self.table.setItem(row, 8, self._make_status_item(data.get("status", ""), data.get("status_error", ""), data.get("warnings")))
                if item_id == selected_id:
                    sel_row = row
            if sel_row >= 0:
                self.table.selectRow(sel_row)
            elif self.table.rowCount() > 0:
                self.table.selectRow(0)
        finally:
            self.table.setSortingEnabled(was_sorting)
            self._updating_table_items = False
        self._refresh_duplicates_state()
        self.apply_table_filter()
        self.update_header_status()

    def _rebuild_row_index(self):
        index = {}
        if hasattr(self, "table"):
            for r in range(self.table.rowCount()):
                it0 = self.table.item(r, 0)
                if it0 is not None:
                    index[it0.data(Qt.ItemDataRole.UserRole)] = r
        self._row_by_item_id = index
        return index

    def _find_table_row_by_item_id(self, item_id):
        if not hasattr(self, "table"):
            return None
        cache = getattr(self, "_row_by_item_id", None)
        if isinstance(cache, dict):
            r = cache.get(item_id)
            if r is not None and 0 <= r < self.table.rowCount():
                it0 = self.table.item(r, 0)
                if it0 is not None and it0.data(Qt.ItemDataRole.UserRole) == item_id:
                    return r
        return self._rebuild_row_index().get(item_id)

    def _refresh_all_target_filenames(self):
        if not hasattr(self, "table"):
            return
        self._updating_table_items = True
        row_index = {}
        try:
            for r in range(self.table.rowCount()):
                it = self.table.item(r, 0)
                if not it:
                    continue
                item_id = it.data(Qt.ItemDataRole.UserRole)
                row_index[item_id] = r
                data = self.files_data.get(item_id)
                if data:
                    it_target = QTableWidgetItem(self.simulate_fbc_target(data['meta']))
                    it_target.setFlags(it_target.flags() & ~Qt.ItemFlag.ItemIsEditable)
                    self.table.setItem(r, 7, it_target)
            self._row_by_item_id = row_index
        finally:
            self._updating_table_items = False

    def _refresh_filename_builder_preview(self):
        sample_meta = next(iter(self.files_data.values()))["meta"] if self.files_data else None
        out_fmt = self.app_settings.get("output_format", DEFAULT_OUTPUT_FORMAT)
        if hasattr(self, "filename_builder"):
            self.filename_builder.set_context(output_format=out_fmt, sample_meta=sample_meta)
        if hasattr(self, "title_template_builder"):
            self.title_template_builder.set_context(output_format=out_fmt, sample_meta=sample_meta)

    def render_cover_preview(self, img_bytes, is_modified=False):
        if not img_bytes:
            self.cover_preview_lbl.setText(tr("converter.cover_missing"))
            self.cover_preview_lbl.setPixmap(QPixmap())
            self.cover_info_label.setText(tr("converter.cover_size_empty"))
            return

        pixmap = QPixmap()
        pixmap.loadFromData(img_bytes)
        scaled = pixmap.scaled(
            COVER_PREVIEW_SIZE[0], COVER_PREVIEW_SIZE[1],
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation
        )
        self.cover_preview_lbl.setPixmap(scaled)
        status = tr("converter.cover_modified") if is_modified else ""
        self.cover_info_label.setText(tr("converter.cover_size", w=pixmap.width(), h=pixmap.height(), status=status))

    def _format_status_text(self, status_code):
        mapping = {
            "running": tr("converter.status_running"),
            "ok": tr("converter.status_ok"),
            "error": tr("converter.status_error"),
            "cancelled": tr("converter.status_cancelled"),
            "skipped": tr("converter.status_skipped"),
        }
        return mapping.get(status_code or "", "")

    def _make_status_item(
        self,
        status_code="",
        error_msg="",
        warnings=None,
        is_duplicate=False,
        on_reader=False,
        content_modified=False,
        clean_summary=None,
    ):
        txt = self._format_status_text(status_code)
        tooltip_parts = [str(error_msg)] if error_msg else []
        if not status_code:
            if warnings:
                txt = tr("converter.status_warnings", count=len(warnings))
                tooltip_parts.extend(f"⚠ {tr(f'inspector.warn_{code}', count=1)}" for code in warnings)
            elif content_modified:
                txt = tr("converter.status_cleaned")
            elif is_duplicate:
                txt = tr("converter.status_duplicate")
            elif on_reader:
                txt = tr("reader.badge_on_reader")
            if is_duplicate:
                tooltip_parts.append(f"≈ {tr('converter.tooltip_duplicate')}")
        if content_modified:
            removed_cnt = int((clean_summary or {}).get("total_removed", 0) or 0)
            tooltip_parts.append(f"✦ {tr('converter.tooltip_cleaned', count=removed_cnt)}")
        if on_reader:
            tooltip_parts.append(tr("reader.tooltip_on_reader"))
        it = QTableWidgetItem(txt)
        it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
        if (
            on_reader
            and not status_code
            and not warnings
            and not content_modified
            and not is_duplicate
            and hasattr(self, "_get_reader_highlight_color")
        ):
            it.setForeground(self._get_reader_highlight_color())
        if tooltip_parts:
            it.setToolTip("\n".join(tooltip_parts))
        return it

    def _refresh_converter_reader_highlights(self):
        if not hasattr(self, "table"):
            return
        self._updating_table_items = True
        try:
            for r in range(self.table.rowCount()):
                it0 = self.table.item(r, 0)
                if not it0:
                    continue
                iid = it0.data(Qt.ItemDataRole.UserRole)
                data = self.files_data.get(iid)
                if not data:
                    continue
                on_reader = hasattr(self, "is_converter_book_on_reader") and self.is_converter_book_on_reader(data)
                it_target = self.table.item(r, 7)
                if it_target is not None:
                    if on_reader and hasattr(self, "_get_reader_highlight_color"):
                        it_target.setForeground(self._get_reader_highlight_color())
                        it_target.setToolTip(tr("reader.tooltip_on_reader"))
                    else:
                        it_target.setData(Qt.ItemDataRole.ForegroundRole, None)
                        it_target.setToolTip("")
                if not data.get("status"):
                    self.table.setItem(
                        r,
                        8,
                        self._make_status_item(
                            "",
                            "",
                            data.get("warnings"),
                            data.get("is_duplicate", False),
                            on_reader=on_reader,
                            content_modified=bool(data.get("content_modified", False)),
                            clean_summary=data.get("clean_summary"),
                        ),
                    )
        finally:
            self._updating_table_items = False

    def _refresh_duplicates_state(self):
        dup_ids = find_duplicate_item_ids(self.files_data)
        for iid, data in self.files_data.items():
            data["is_duplicate"] = iid in dup_ids
        if hasattr(self, "btn_remove_duplicates"):
            cnt = len(dup_ids)
            self.btn_remove_duplicates.setText(tr("converter.btn_remove_duplicates"))
            if hasattr(self.btn_remove_duplicates, "set_badge_count"):
                self.btn_remove_duplicates.set_badge_count(cnt)
            self.btn_remove_duplicates.setVisible(cnt > 0)
        if hasattr(self, "table"):
            self._updating_table_items = True
            try:
                for r in range(self.table.rowCount()):
                    it0 = self.table.item(r, 0)
                    if not it0:
                        continue
                    iid = it0.data(Qt.ItemDataRole.UserRole)
                    data = self.files_data.get(iid)
                    if data and not data.get("status"):
                        on_r = hasattr(self, "is_converter_book_on_reader") and self.is_converter_book_on_reader(data)
                        self.table.setItem(r, 8, self._make_status_item("", "", data.get("warnings"), data.get("is_duplicate", False), on_reader=on_r))
            finally:
                self._updating_table_items = False
        self._refresh_converter_reader_highlights()
        return dup_ids

    def remove_duplicate_books(self):
        if not hasattr(self, "table"):
            return
        dup_ids = find_duplicate_item_ids(self.files_data)
        if not dup_ids:
            return
        removed_entries = []
        for r in range(self.table.rowCount()):
            it0 = self.table.item(r, 0)
            if not it0:
                continue
            iid = it0.data(Qt.ItemDataRole.UserRole)
            if iid in dup_ids and iid in self.files_data:
                removed_entries.append((r, iid, self.files_data[iid]))
        if removed_entries:
            self.undo_stack.push(
                RemoveBooksCommand(
                    self,
                    removed_entries,
                    tr("converter.undo_remove_duplicates", count=len(removed_entries)),
                )
            )

    def _set_item_outputs(self, item_id, paths):
        data = self.files_data.get(item_id)
        if data is not None:
            data["converted_outputs"] = [p for p in (paths or []) if p and os.path.isfile(p)]

    def _set_item_status(self, item_id, status_code, error_msg=""):
        data = self.files_data.get(item_id)
        warnings = None
        if data is not None:
            data["status"] = status_code
            data["status_error"] = error_msg
            warnings = data.get("warnings")
        if not hasattr(self, "table"):
            return
        r = self._find_table_row_by_item_id(item_id)
        if r is not None:
            self._updating_table_items = True
            try:
                self.table.setItem(r, 8, self._make_status_item(status_code, error_msg, warnings))
            finally:
                self._updating_table_items = False
        self.apply_table_filter()

    def focus_table_search(self):
        if hasattr(self, "pages") and self.pages.currentIndex() != PAGE_CONVERTER_INDEX:
            self.switch_page(PAGE_CONVERTER_INDEX)
        if hasattr(self, "search_edit"):
            self.search_edit.setFocus()
            self.search_edit.selectAll()

    def on_table_filter_changed(self, _text=None):
        self.apply_table_filter()

    def on_status_filter_changed(self, val):
        self._table_status_filter = val if val in ("all", "pending", "ok", "error", "warnings") else "all"
        self.apply_table_filter()

    def apply_table_filter(self):
        if not hasattr(self, "table"):
            return
        query = self.search_edit.text() if hasattr(self, "search_edit") else ""
        status_filter = getattr(self, "_table_status_filter", "all")
        total = self.table.rowCount()
        shown = 0
        for r in range(total):
            it0 = self.table.item(r, 0)
            if not it0:
                self.table.setRowHidden(r, False)
                shown += 1
                continue
            item_id = it0.data(Qt.ItemDataRole.UserRole)
            data = self.files_data.get(item_id)
            if data is None:
                self.table.setRowHidden(r, False)
                shown += 1
                continue
            it_target = self.table.item(r, 7)
            target_name = it_target.text() if it_target else ""
            visible = book_matches_filter(data, query=query, status_filter=status_filter, target_name=target_name)
            self.table.setRowHidden(r, not visible)
            if visible:
                shown += 1
        if hasattr(self, "table_empty_overlay"):
            self.table_empty_overlay.setVisible(total == 0)
        if hasattr(self, "lbl_filter_count"):
            self.lbl_filter_count.setText(tr("converter.filter_count", shown=shown, total=total))
        self._update_convert_selected_button()
        self._update_selection_action_bar(self._get_selected_visible_rows())

    def _update_undo_redo_ui(self, *_args):
        stack = getattr(self, "undo_stack", None)
        if stack is None:
            return
        if hasattr(self, "btn_undo"):
            self.btn_undo.setEnabled(stack.canUndo())
            utxt = stack.undoText()
            self.btn_undo.setToolTip(
                f"{tr('converter.btn_undo')}: {utxt}" if utxt else tr("converter.btn_undo")
            )
        if hasattr(self, "btn_redo"):
            self.btn_redo.setEnabled(stack.canRedo())
            rtxt = stack.redoText()
            self.btn_redo.setToolTip(
                f"{tr('converter.btn_redo')}: {rtxt}" if rtxt else tr("converter.btn_redo")
            )

    def undo_last_action(self):
        if hasattr(self, "undo_stack") and self.undo_stack.canUndo():
            self.undo_stack.undo()

    def redo_last_action(self):
        if hasattr(self, "undo_stack") and self.undo_stack.canRedo():
            self.undo_stack.redo()

    def _populate_table_row(self, row, item_id, data):
        meta = data["meta"]
        it_file = self._make_file_cell_item(item_id, data)
        self.table.setItem(row, 0, it_file)
        self.table.setItem(row, 1, QTableWidgetItem(meta.get("last", "")))
        self.table.setItem(row, 2, QTableWidgetItem(meta.get("first", "")))
        self.table.setItem(row, 3, QTableWidgetItem(meta.get("mid", "")))
        self.table.setItem(row, 4, QTableWidgetItem(meta.get("series", "")))
        self.table.setItem(row, 5, QTableWidgetItem(meta.get("num", "")))
        self.table.setItem(row, 6, QTableWidgetItem(meta.get("title", "")))
        it_target = QTableWidgetItem(self.simulate_fbc_target(meta))
        it_target.setFlags(it_target.flags() & ~Qt.ItemFlag.ItemIsEditable)
        self.table.setItem(row, 7, it_target)
        self.table.setItem(row, 8, self._make_status_item(data.get("status", ""), data.get("status_error", ""), data.get("warnings")))

    def _sync_lan_server_if_running(self):
        if (
            hasattr(self, "sync_lan_server_queue_snapshot")
            and hasattr(self, "is_lan_server_running")
            and self.is_lan_server_running()
        ):
            self.sync_lan_server_queue_snapshot()

    def _apply_book_snapshots(self, pairs):
        if not hasattr(self, "table"):
            return
        row_by_id = {}
        for r in range(self.table.rowCount()):
            it0 = self.table.item(r, 0)
            if it0:
                row_by_id[it0.data(Qt.ItemDataRole.UserRole)] = r

        col_keys = ["last", "first", "mid", "series", "num", "title"]
        self._updating_table_items = True
        try:
            for item_id, snap in pairs:
                data = self.files_data.get(item_id)
                if data is None:
                    continue
                new_meta = copy_meta_dict(snap["meta"])
                data["meta"] = new_meta
                if "meta_source" in snap:
                    data["meta_source"] = str(snap.get("meta_source") or "file")
                data["cover_bytes"] = snap.get("cover_bytes")
                data["cover_mime"] = snap.get("cover_mime")
                data["cover_modified"] = bool(snap.get("cover_modified", False))
                prev_cleaned = str(data.get("cleaned_xml_path") or "")
                prev_content_mod = bool(data.get("content_modified", False))
                if "cleaned_xml_path" in snap:
                    data["cleaned_xml_path"] = str(snap.get("cleaned_xml_path") or "")
                if "content_modified" in snap:
                    data["content_modified"] = bool(snap.get("content_modified", False))
                if "clean_summary" in snap:
                    csum = snap.get("clean_summary")
                    data["clean_summary"] = dict(csum) if isinstance(csum, dict) else None
                if (
                    str(data.get("cleaned_xml_path") or "") != prev_cleaned
                    or bool(data.get("content_modified", False)) != prev_content_mod
                ):
                    data["converted_outputs"] = []
                refresh_book_warnings(data)
                r = row_by_id.get(item_id)
                if r is not None:
                    for idx_c, key in enumerate(col_keys, start=1):
                        cell = self.table.item(r, idx_c)
                        if cell is not None:
                            cell.setText(new_meta.get(key, ""))
                        else:
                            self.table.setItem(r, idx_c, QTableWidgetItem(new_meta.get(key, "")))
                    it_target = QTableWidgetItem(self.simulate_fbc_target(new_meta))
                    it_target.setFlags(it_target.flags() & ~Qt.ItemFlag.ItemIsEditable)
                    self.table.setItem(r, 7, it_target)
                    if not data.get("status"):
                        self.table.setItem(
                            r,
                            8,
                            self._make_status_item(
                                "",
                                "",
                                data.get("warnings"),
                                content_modified=bool(data.get("content_modified", False)),
                                clean_summary=data.get("clean_summary"),
                            ),
                        )
        finally:
            self._updating_table_items = False
        self._refresh_duplicates_state()
        self.apply_table_filter()
        self.on_table_selection_changed()
        self._refresh_filename_builder_preview()
        self._sync_lan_server_if_running()

    def _remove_items_by_ids(self, item_ids):
        if not hasattr(self, "table"):
            return
        drop = set(item_ids)
        first_removed_row = None
        self._updating_table_items = True
        try:
            for r in range(self.table.rowCount() - 1, -1, -1):
                it0 = self.table.item(r, 0)
                if it0 and it0.data(Qt.ItemDataRole.UserRole) in drop:
                    first_removed_row = r
                    self.table.removeRow(r)
            for iid in drop:
                self.files_data.pop(iid, None)
            if self.table.rowCount() > 0 and first_removed_row is not None:
                self.table.selectRow(min(first_removed_row, self.table.rowCount() - 1))
        finally:
            self._updating_table_items = False
        self._refresh_duplicates_state()
        self.apply_table_filter()
        self.on_table_selection_changed()
        self.update_header_status()
        self._refresh_filename_builder_preview()
        self._sync_lan_server_if_running()

    def _restore_removed_items(self, removed_entries):
        if not hasattr(self, "table"):
            return
        self._updating_table_items = True
        was_sorting = self.table.isSortingEnabled()
        self.table.setSortingEnabled(False)
        try:
            restored_rows = []
            for row_idx, item_id, data in sorted(removed_entries, key=lambda x: x[0]):
                data["item_id"] = item_id
                self.files_data[item_id] = data
                pos = max(0, min(row_idx, self.table.rowCount()))
                self.table.insertRow(pos)
                self._populate_table_row(pos, item_id, data)
                restored_rows.append(pos)
            self.table.clearSelection()
            for r in restored_rows:
                self.table.selectRow(r)
        finally:
            self.table.setSortingEnabled(was_sorting)
            self._updating_table_items = False
        self._refresh_duplicates_state()
        self.apply_table_filter()
        self.on_table_selection_changed()
        self.update_header_status()
        self._refresh_filename_builder_preview()
        self._sync_lan_server_if_running()

    def _apply_table_order(self, ordered_ids, selected_ids=None):
        if not hasattr(self, "table"):
            return
        selected_set = set(selected_ids or [])
        existing_order = [iid for iid in ordered_ids if iid in self.files_data]
        remaining = [iid for iid in self.files_data.keys() if iid not in existing_order]
        final_order = existing_order + remaining

        new_files_data = {iid: self.files_data[iid] for iid in final_order}
        self.files_data = new_files_data

        self._updating_table_items = True
        was_sorting = self.table.isSortingEnabled()
        self.table.setSortingEnabled(False)
        self.table.horizontalHeader().setSortIndicator(-1, Qt.SortOrder.AscendingOrder)
        try:
            self.table.setRowCount(0)
            selected_rows = []
            for iid in final_order:
                row = self.table.rowCount()
                self.table.insertRow(row)
                self._populate_table_row(row, iid, self.files_data[iid])
                if iid in selected_set:
                    selected_rows.append(row)
            self.table.clearSelection()
            for r in selected_rows:
                self.table.selectRow(r)
        finally:
            if was_sorting:
                self.table.setSortingEnabled(True)
            self._updating_table_items = False
        self.apply_table_filter()
        self.on_table_selection_changed()

    def move_selected_rows(self, delta):
        """Перемещает выбранные видимые строки таблицы вверх (delta=-1) или вниз (delta=+1)."""
        if not hasattr(self, "table") or delta == 0:
            return
        row_count = self.table.rowCount()
        visible_rows = [r for r in range(row_count) if not self.table.isRowHidden(r)]
        selected_rows = sorted({
            idx.row() for idx in self.table.selectionModel().selectedRows()
            if not self.table.isRowHidden(idx.row())
        })
        if not selected_rows or len(visible_rows) < 2:
            return
        vis_pos = {r: i for i, r in enumerate(visible_rows)}
        sel_vis_indices = [vis_pos[r] for r in selected_rows if r in vis_pos]
        if not sel_vis_indices:
            return
        if delta < 0 and sel_vis_indices[0] <= 0:
            return
        if delta > 0 and sel_vis_indices[-1] >= len(visible_rows) - 1:
            return

        before_order = []
        for r in range(row_count):
            it0 = self.table.item(r, 0)
            if it0:
                before_order.append(it0.data(Qt.ItemDataRole.UserRole))
        if len(before_order) != row_count:
            return

        after_order = list(before_order)
        step = -1 if delta < 0 else 1
        ordered_vis = sel_vis_indices if step < 0 else list(reversed(sel_vis_indices))
        selected_ids = [before_order[r] for r in selected_rows]
        for vi in ordered_vis:
            src_row = visible_rows[vi]
            dst_row = visible_rows[vi + step]
            after_order[src_row], after_order[dst_row] = after_order[dst_row], after_order[src_row]

        if before_order != after_order:
            self.undo_stack.push(
                ReorderBooksCommand(
                    self,
                    before_order,
                    after_order,
                    selected_ids=selected_ids,
                    text=tr("converter.undo_move", count=len(selected_ids)),
                )
            )

    def _get_visible_and_selected_counts(self):
        if not hasattr(self, "table"):
            return 0, 0
        visible_count = sum(1 for r in range(self.table.rowCount()) if not self.table.isRowHidden(r))
        selected_count = sum(
            1 for idx in self.table.selectionModel().selectedRows()
            if not self.table.isRowHidden(idx.row())
        )
        return visible_count, selected_count

    def on_convert_button_clicked(self):
        visible_count, selected_count = self._get_visible_and_selected_counts()
        if 0 < selected_count < visible_count:
            self.convert_selected()
        else:
            self.convert_all()

    def _update_convert_selected_button(self, selected_count=None):
        if hasattr(self, "update_convert_button_text"):
            self.update_convert_button_text()

    def _notify_success(self, title, text, *, kind="success", action_text=None, action_callback=None):
        if hasattr(self, "show_toast"):
            self.show_toast(text, kind=kind, action_text=action_text, action_callback=action_callback)
        else:
            show_themed_message(self, title, text, "info")

    def _get_selected_visible_rows(self):
        if not hasattr(self, "table") or self.table.selectionModel() is None:
            return []
        return sorted({
            idx.row()
            for idx in self.table.selectionModel().selectedRows()
            if not self.table.isRowHidden(idx.row())
        })

    def _update_selection_action_bar(self, rows):
        bar = getattr(self, "selection_action_bar", None)
        if bar is None:
            return
        cnt = len(rows)
        bar.setVisible(cnt > 0)
        if cnt <= 0:
            return
        if hasattr(self, "lbl_sel_count"):
            self.lbl_sel_count.setText(tr("converter.sel_count", count=cnt))
        if hasattr(self, "btn_sel_edit"):
            self.btn_sel_edit.setText(tr("converter.sel_edit") if cnt == 1 else tr("converter.sel_batch_edit"))
            if hasattr(self.btn_sel_edit, "set_badge_count"):
                self.btn_sel_edit.set_badge_count(cnt if cnt > 1 else 0)
        if hasattr(self, "btn_sel_inspect"):
            self.btn_sel_inspect.setText(tr("converter.sel_inspect") if cnt == 1 else tr("converter.sel_clean"))
            if hasattr(self.btn_sel_inspect, "set_badge_count"):
                self.btn_sel_inspect.set_badge_count(cnt if cnt > 1 else 0)
        if hasattr(self, "btn_sel_ai"):
            self.btn_sel_ai.setVisible(cnt == 1)
        if hasattr(self, "btn_sel_omnibus"):
            self.btn_sel_omnibus.setVisible(cnt >= 2)
            if hasattr(self.btn_sel_omnibus, "set_badge_count"):
                self.btn_sel_omnibus.set_badge_count(cnt if cnt >= 2 else 0)

    def _on_sel_edit_clicked(self):
        rows = self._get_selected_visible_rows()
        if not rows:
            return
        if len(rows) == 1:
            it0 = self.table.item(rows[0], 0)
            if it0:
                self.edit_book_row(rows[0], it0.data(Qt.ItemDataRole.UserRole))
        else:
            self.batch_edit_rows(rows)

    def _on_sel_inspect_clicked(self):
        rows = self._get_selected_visible_rows()
        if not rows:
            return
        if len(rows) == 1:
            it0 = self.table.item(rows[0], 0)
            if it0:
                self.inspect_book_row(rows[0], it0.data(Qt.ItemDataRole.UserRole))
        else:
            self.clean_books_rows(rows, mode="review")

    def _configure_ai_menu_actions(self, menu, act_xray, act_audio):
        from core.ai.capabilities import get_llm_status, get_tts_status

        menu.setToolTipsVisible(True)
        lang = LOCALE.lang_code or "ru"
        llm_st = get_llm_status(self.app_settings, lang=lang)
        tts_st = get_tts_status(self.app_settings, lang=lang)

        # X-Ray остаётся активным для работы офлайн-эвристики, с подсказкой о статусе LLM
        if not llm_st.ready:
            act_xray.setToolTip(tr("converter.tip_xray_offline", reason=llm_st.message))
        else:
            act_xray.setToolTip("")

        if not tts_st.ready:
            act_audio.setEnabled(False)
            act_audio.setToolTip(tts_st.message)
        else:
            act_audio.setEnabled(True)
            act_audio.setToolTip("")

    def _on_sel_ai_menu(self):
        rows = self._get_selected_visible_rows()
        if len(rows) != 1:
            return
        it0 = self.table.item(rows[0], 0)
        if not it0:
            return
        item_id = it0.data(Qt.ItemDataRole.UserRole)
        menu = QMenu(self)
        act_xray = menu.addAction(tr("converter.ctx_xray_wordwise"))
        act_audio = menu.addAction(tr("converter.ctx_export_audiobook"))
        self._configure_ai_menu_actions(menu, act_xray, act_audio)
        btn = getattr(self, "btn_sel_ai", None)
        anchor = btn.mapToGlobal(btn.rect().topLeft()) if btn is not None else self.mapToGlobal(self.rect().center())
        chosen = menu.exec(anchor)
        if chosen == act_xray:
            self.open_xray_dialog_row(rows[0], item_id)
        elif chosen == act_audio:
            self.open_audiobook_dialog_row(rows[0], item_id)

    def _on_sel_omnibus_clicked(self):
        rows = self._get_selected_visible_rows()
        if len(rows) >= 2:
            self.merge_omnibus_rows(rows)

    def _on_sel_more_menu(self):
        rows = self._get_selected_visible_rows()
        if not rows:
            return
        cnt = len(rows)
        menu = QMenu(self)
        act_clean_review = act_clean_all = act_clean_high = None
        if cnt == 1:
            clean_menu = menu.addMenu(tr("converter.ctx_clean_menu"))
            act_clean_review = clean_menu.addAction(tr("converter.ctx_clean_review"))
            act_clean_all = clean_menu.addAction(tr("converter.ctx_clean_all"))
            act_clean_high = clean_menu.addAction(tr("converter.ctx_clean_high"))
            menu.addSeparator()
        act_reload_file_meta = None
        if self._rows_can_reload_meta_from_file(rows):
            act_reload_file_meta = menu.addAction(
                tr("converter.ctx_reload_meta_from_file")
                if cnt == 1
                else tr("converter.ctx_reload_meta_from_file_multi", count=cnt)
            )
        act_apply_lib_meta = None
        if self._rows_can_apply_library_meta(rows):
            act_apply_lib_meta = menu.addAction(
                tr("converter.ctx_apply_library_meta")
                if cnt == 1
                else tr("converter.ctx_apply_library_meta_multi", count=cnt)
            )
        if act_reload_file_meta is not None or act_apply_lib_meta is not None:
            menu.addSeparator()
        act_save_src = menu.addAction(
            tr("converter.ctx_save_source") if cnt == 1 else tr("converter.ctx_save_source_multi", count=cnt)
        )
        act_organize = menu.addAction(tr("converter.ctx_organize_fb2"))
        act_autonum = menu.addAction(tr("converter.ctx_autonumber_series", count=cnt))
        menu.addSeparator()
        act_debug = menu.addAction(tr("converter.ctx_debug_convert"))
        btn = getattr(self, "btn_sel_more", None)
        anchor = btn.mapToGlobal(btn.rect().topLeft()) if btn is not None else self.mapToGlobal(self.rect().center())
        chosen = menu.exec(anchor)
        if chosen is None:
            return
        if chosen == act_clean_review:
            self.clean_books_rows(rows, mode="review")
        elif chosen == act_clean_all:
            self.clean_books_rows(rows, mode="all")
        elif chosen == act_clean_high:
            self.clean_books_rows(rows, mode="high")
        elif act_reload_file_meta is not None and chosen == act_reload_file_meta:
            self.reload_metadata_from_file_rows(rows)
        elif act_apply_lib_meta is not None and chosen == act_apply_lib_meta:
            self.apply_library_metadata_rows(rows)
        elif chosen == act_save_src:
            self.save_rows_to_source(rows)
        elif chosen == act_organize:
            self.organize_fb2_rows(rows)
        elif chosen == act_autonum:
            self.autonumber_series_rows(rows)
        elif chosen == act_debug:
            self.convert_selected(debug=True)

    def _on_sel_remove_clicked(self):
        rows = self._get_selected_visible_rows()
        if rows:
            self.remove_book_rows(rows)

    def on_table_selection_changed(self):
        rows = [idx for idx in self.table.selectionModel().selectedRows() if not self.table.isRowHidden(idx.row())]
        self._update_convert_selected_button(len(rows))
        self._update_selection_action_bar(sorted({idx.row() for idx in rows}))
        if not rows:
            self.btn_replace_cover.setEnabled(False)
            self.btn_reset_cover.setEnabled(False)
            if hasattr(self, "btn_lookup_online"):
                self.btn_lookup_online.setEnabled(False)
            if hasattr(self, "btn_cover_studio"):
                self.btn_cover_studio.setEnabled(False)
            self.render_cover_preview(None)
            return
        item_id = self.table.item(rows[0].row(), 0).data(Qt.ItemDataRole.UserRole)
        data = self.files_data.get(item_id)
        if data:
            self.btn_replace_cover.setEnabled(True)
            self.btn_reset_cover.setEnabled(data.get('cover_modified', False))
            if hasattr(self, "btn_lookup_online"):
                self.btn_lookup_online.setEnabled(True)
            if hasattr(self, "btn_cover_studio"):
                self.btn_cover_studio.setEnabled(True)
            self.render_cover_preview(data.get('cover_bytes'), data.get('cover_modified', False))

    def replace_selected_cover(self):
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            return
        item_id = self.table.item(rows[0].row(), 0).data(Qt.ItemDataRole.UserRole)
        data = self.files_data.get(item_id)
        if not data:
            return

        img_path, _ = QFileDialog.getOpenFileName(
            self, tr("converter.dlg_select_cover"), "", tr("converter.filter_images")
        )
        if img_path:
            try:
                fitted_bytes, mime_type = fit_image_to_cover_size(img_path)
                before = snapshot_book_state(data)
                after = {
                    **before,
                    "cover_bytes": fitted_bytes,
                    "cover_mime": mime_type,
                    "cover_modified": True,
                }
                self.undo_stack.push(
                    UpdateBooksCommand(
                        self,
                        [{"item_id": item_id, "before": before, "after": after}],
                        tr("converter.undo_cover"),
                    )
                )
            except Exception as e:
                show_themed_message(self, tr("common.error"), tr("converter.err_update_cover", e=e), "error")

    def reset_selected_cover(self):
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            return
        item_id = self.table.item(rows[0].row(), 0).data(Qt.ItemDataRole.UserRole)
        data = self.files_data.get(item_id)
        if not data:
            return
        before = snapshot_book_state(data)
        after = {
            **before,
            "cover_bytes": data.get("orig_cover_bytes"),
            "cover_mime": data.get("orig_cover_mime"),
            "cover_modified": False,
        }
        if before != after:
            self.undo_stack.push(
                UpdateBooksCommand(
                    self,
                    [{"item_id": item_id, "before": before, "after": after}],
                    tr("converter.undo_cover"),
                )
            )

    def on_table_double_click(self, item):
        if item is None or item.column() in (0, 7, 8):
            return
        self.table.editItem(item)

    def on_table_item_changed(self, item):
        if getattr(self, "_updating_table_items", False) or item is None:
            return
        row, col = item.row(), item.column()
        if col in (0, 7, 8):
            return
        it0 = self.table.item(row, 0)
        if not it0:
            return
        item_id = it0.data(Qt.ItemDataRole.UserRole)
        data = self.files_data.get(item_id)
        if not data:
            return

        col_names = ["file", "last", "first", "mid", "series", "num", "title", "target", "status"]
        col_key = col_names[col]
        new_val = item.text().strip()
        old_val = data["meta"].get(col_key, "")

        if old_val == new_val:
            if item.text() != new_val:
                self._updating_table_items = True
                try:
                    item.setText(new_val)
                finally:
                    self._updating_table_items = False
            return

        before = snapshot_book_state(data)
        after_meta = dict(before["meta"])
        after_meta[col_key] = new_val
        after = {**before, "meta": after_meta}
        cols_labels = tr("converter.columns")
        col_label = cols_labels[col] if isinstance(cols_labels, list) and col < len(cols_labels) else col_key
        self.undo_stack.push(
            UpdateBooksCommand(
                self,
                [{"item_id": item_id, "before": before, "after": after}],
                tr("converter.undo_edit_cell", col=col_label),
            )
        )

    def set_converter_hidden_columns(self, hidden_keys, *, save=True):
        """Применяет список скрытых колонок к таблице Конвертера и сохраняет в settings.json."""
        from ui.pages.converter_page import CONVERTER_COLUMN_KEYS

        valid_keys = set(CONVERTER_COLUMN_KEYS)
        cleaned = [str(k) for k in (hidden_keys or []) if str(k) in valid_keys]
        # Минимум одна колонка всегда должна оставаться видимой
        if len(set(cleaned)) >= len(CONVERTER_COLUMN_KEYS):
            cleaned = []
        hidden_set = set(cleaned)
        ordered_hidden = [k for k in CONVERTER_COLUMN_KEYS if k in hidden_set]
        if hasattr(self, "table"):
            for idx, key in enumerate(CONVERTER_COLUMN_KEYS):
                self.table.setColumnHidden(idx, key in hidden_set)
            self.table.viewport().update()
        if hasattr(self, "app_settings") and isinstance(self.app_settings, dict):
            self.app_settings["converter_hidden_columns"] = ordered_hidden
            if save and hasattr(self, "save_app_settings"):
                self.save_app_settings()
        return ordered_hidden

    def on_table_header_context_menu(self, pos):
        """Контекстное меню на шапке таблицы Конвертера для скрытия и показа колонок."""
        if not hasattr(self, "table"):
            return
        from ui.pages.converter_page import CONVERTER_COLUMN_KEYS

        header = self.table.horizontalHeader()
        col_labels = tr("converter.columns")
        visible_count = sum(1 for idx in range(len(CONVERTER_COLUMN_KEYS)) if not self.table.isColumnHidden(idx))

        menu = QMenu(self)
        col_actions = {}
        for idx, key in enumerate(CONVERTER_COLUMN_KEYS):
            label = col_labels[idx] if isinstance(col_labels, list) and idx < len(col_labels) else key
            act = menu.addAction(label)
            act.setCheckable(True)
            is_visible = not self.table.isColumnHidden(idx)
            act.setChecked(is_visible)
            if is_visible and visible_count <= 1:
                act.setEnabled(False)
            col_actions[act] = key

        act_show_all = None
        if visible_count < len(CONVERTER_COLUMN_KEYS):
            menu.addSeparator()
            act_show_all = menu.addAction(tr("converter.ctx_show_all_columns"))

        chosen = menu.exec(header.mapToGlobal(pos))
        if chosen is None:
            return
        if act_show_all is not None and chosen == act_show_all:
            self.set_converter_hidden_columns([])
            return
        toggled_key = col_actions.get(chosen)
        if not toggled_key:
            return
        cur_hidden = {
            key for idx, key in enumerate(CONVERTER_COLUMN_KEYS)
            if self.table.isColumnHidden(idx)
        }
        if toggled_key in cur_hidden:
            cur_hidden.discard(toggled_key)
        elif visible_count > 1:
            cur_hidden.add(toggled_key)
        self.set_converter_hidden_columns(cur_hidden)

    def on_table_context_menu(self, pos):
        index = self.table.indexAt(pos)
        if not index.isValid():
            return
        row = index.row()
        selected_rows = sorted({idx.row() for idx in self.table.selectionModel().selectedRows()})
        if row not in selected_rows:
            self.table.selectRow(row)
            selected_rows = [row]

        menu = QMenu(self)
        if len(selected_rows) == 1:
            it0 = self.table.item(row, 0)
            if not it0:
                return
            item_id = it0.data(Qt.ItemDataRole.UserRole)
            act_convert_sel = menu.addAction(tr("converter.ctx_convert_selected"))
            act_debug = menu.addAction(tr("converter.ctx_debug_convert"))
            act_inspect = menu.addAction(tr("converter.ctx_inspect"))
            clean_menu = menu.addMenu(tr("converter.ctx_clean_menu"))
            act_clean_review = clean_menu.addAction(tr("converter.ctx_clean_review"))
            act_clean_all = clean_menu.addAction(tr("converter.ctx_clean_all"))
            act_clean_high = clean_menu.addAction(tr("converter.ctx_clean_high"))
            menu.addSeparator()
            act_edit = menu.addAction(tr("converter.ctx_edit"))
            act_lookup = menu.addAction(tr("converter.ctx_lookup_metadata"))
            act_reload_file_meta = (
                menu.addAction(tr("converter.ctx_reload_meta_from_file"))
                if self._rows_can_reload_meta_from_file([row])
                else None
            )
            act_apply_lib_meta = (
                menu.addAction(tr("converter.ctx_apply_library_meta"))
                if self._rows_can_apply_library_meta([row])
                else None
            )
            act_cover_studio = menu.addAction(tr("converter.ctx_cover_studio"))
            act_xray = menu.addAction(tr("converter.ctx_xray_wordwise"))
            act_audiobook = menu.addAction(tr("converter.ctx_export_audiobook"))
            self._configure_ai_menu_actions(menu, act_xray, act_audiobook)
            act_save_src = menu.addAction(tr("converter.ctx_save_source"))
            act_organize = menu.addAction(tr("converter.ctx_organize_fb2"))
            act_autonum = menu.addAction(tr("converter.ctx_autonumber_series", count=1))
            act_up = menu.addAction(tr("converter.ctx_move_up"))
            act_down = menu.addAction(tr("converter.ctx_move_down"))
            menu.addSeparator()
            act_delete = menu.addAction(tr("converter.ctx_delete"))
            chosen = menu.exec(self.table.viewport().mapToGlobal(pos))
            if chosen == act_convert_sel:
                self.convert_selected()
            elif chosen == act_debug:
                self.convert_selected(debug=True)
            elif chosen == act_inspect:
                self.inspect_book_row(row, item_id)
            elif chosen == act_clean_review:
                self.clean_books_rows([row], mode="review")
            elif chosen == act_clean_all:
                self.clean_books_rows([row], mode="all")
            elif chosen == act_clean_high:
                self.clean_books_rows([row], mode="high")
            elif chosen == act_edit:
                self.edit_book_row(row, item_id)
            elif chosen == act_lookup:
                self.lookup_book_metadata_row(row, item_id)
            elif act_reload_file_meta is not None and chosen == act_reload_file_meta:
                self.reload_metadata_from_file_rows([row])
            elif act_apply_lib_meta is not None and chosen == act_apply_lib_meta:
                self.apply_library_metadata_rows([row])
            elif chosen == act_cover_studio:
                self.open_cover_studio_rows([row])
            elif chosen == act_xray:
                self.open_xray_dialog_row(row, item_id)
            elif chosen == act_audiobook:
                self.open_audiobook_dialog_row(row, item_id)
            elif chosen == act_save_src:
                self.save_rows_to_source([row])
            elif chosen == act_organize:
                self.organize_fb2_rows([row])
            elif chosen == act_autonum:
                self.autonumber_series_rows([row])
            elif chosen == act_up:
                self.move_selected_rows(-1)
            elif chosen == act_down:
                self.move_selected_rows(1)
            elif chosen == act_delete:
                self.remove_book_rows([row])
        else:
            cnt = len(selected_rows)
            act_convert_sel = menu.addAction(tr("converter.ctx_convert_selected_multi", count=cnt))
            act_debug = menu.addAction(tr("converter.ctx_debug_convert"))
            clean_menu = menu.addMenu(tr("converter.ctx_clean_menu_multi", count=cnt))
            act_clean_review = clean_menu.addAction(tr("converter.ctx_clean_review"))
            act_clean_all = clean_menu.addAction(tr("converter.ctx_clean_all"))
            act_clean_high = clean_menu.addAction(tr("converter.ctx_clean_high"))
            menu.addSeparator()
            act_batch = menu.addAction(tr("converter.ctx_batch_edit", count=cnt))
            act_reload_file_meta = (
                menu.addAction(tr("converter.ctx_reload_meta_from_file_multi", count=cnt))
                if self._rows_can_reload_meta_from_file(selected_rows)
                else None
            )
            act_apply_lib_meta = (
                menu.addAction(tr("converter.ctx_apply_library_meta_multi", count=cnt))
                if self._rows_can_apply_library_meta(selected_rows)
                else None
            )
            act_cover_studio = menu.addAction(tr("converter.ctx_cover_studio_multi", count=cnt))
            act_save_src = menu.addAction(tr("converter.ctx_save_source_multi", count=cnt))
            act_organize = menu.addAction(tr("converter.ctx_organize_fb2"))
            act_omnibus = menu.addAction(tr("converter.ctx_merge_omnibus", count=cnt))
            act_autonum = menu.addAction(tr("converter.ctx_autonumber_series", count=cnt))
            act_up = menu.addAction(tr("converter.ctx_move_up"))
            act_down = menu.addAction(tr("converter.ctx_move_down"))
            menu.addSeparator()
            act_delete = menu.addAction(tr("converter.ctx_delete_selected", count=cnt))
            chosen = menu.exec(self.table.viewport().mapToGlobal(pos))
            if chosen == act_convert_sel:
                self.convert_selected()
            elif chosen == act_debug:
                self.convert_selected(debug=True)
            elif chosen == act_clean_review:
                self.clean_books_rows(selected_rows, mode="review")
            elif chosen == act_clean_all:
                self.clean_books_rows(selected_rows, mode="all")
            elif chosen == act_clean_high:
                self.clean_books_rows(selected_rows, mode="high")
            elif chosen == act_batch:
                self.batch_edit_rows(selected_rows)
            elif act_reload_file_meta is not None and chosen == act_reload_file_meta:
                self.reload_metadata_from_file_rows(selected_rows)
            elif act_apply_lib_meta is not None and chosen == act_apply_lib_meta:
                self.apply_library_metadata_rows(selected_rows)
            elif chosen == act_cover_studio:
                self.open_cover_studio_rows(selected_rows)
            elif chosen == act_save_src:
                self.save_rows_to_source(selected_rows)
            elif chosen == act_organize:
                self.organize_fb2_rows(selected_rows)
            elif chosen == act_omnibus:
                self.merge_omnibus_rows(selected_rows)
            elif chosen == act_autonum:
                self.autonumber_series_rows(selected_rows)
            elif chosen == act_up:
                self.move_selected_rows(-1)
            elif chosen == act_down:
                self.move_selected_rows(1)
            elif chosen == act_delete:
                self.remove_book_rows(selected_rows)

    def _rows_can_reload_meta_from_file(self, rows):
        if not rows or not hasattr(self, "table"):
            return False
        for r in rows:
            it0 = self.table.item(r, 0)
            if not it0:
                continue
            data = self.files_data.get(it0.data(Qt.ItemDataRole.UserRole))
            if not data:
                continue
            orig = data.get("orig_meta")
            if isinstance(orig, dict) and (data.get("meta") != orig or data.get("meta_source") == "library"):
                return True
        return False

    def _rows_can_apply_library_meta(self, rows):
        if not rows or not hasattr(self, "table"):
            return False
        for r in rows:
            it0 = self.table.item(r, 0)
            if not it0:
                continue
            data = self.files_data.get(it0.data(Qt.ItemDataRole.UserRole))
            if not data:
                continue
            lib_meta = data.get("library_meta")
            if not isinstance(lib_meta, dict) or not lib_meta:
                continue
            base_file_meta = data.get("orig_meta") or data.get("meta") or {}
            merged = merge_library_metadata(base_file_meta, lib_meta, policy="library_priority")
            if data.get("meta") != merged:
                return True
        return False

    def reload_metadata_from_file_rows(self, rows):
        """Восстанавливает метаданные выбранных книг из исходного файла (orig_meta / XML)."""
        if not rows or not hasattr(self, "table"):
            return
        changes = []
        for r in sorted(set(rows)):
            it0 = self.table.item(r, 0)
            if not it0:
                continue
            item_id = it0.data(Qt.ItemDataRole.UserRole)
            data = self.files_data.get(item_id)
            if not data:
                continue
            file_meta = data.get("orig_meta")
            if not isinstance(file_meta, dict) or not file_meta:
                try:
                    xml_bytes = get_book_xml(data)
                    file_meta = parse_metadata(xml_bytes) if xml_bytes else None
                except Exception as e:
                    logger.warning("Не удалось прочитать метаданные из файла (%s): %s", data.get("display_name"), e)
                    file_meta = None
            if not isinstance(file_meta, dict) or not file_meta:
                continue
            before = snapshot_book_state(data)
            after = {
                **before,
                "meta": copy_meta_dict(file_meta),
                "meta_source": "file",
            }
            if before != after:
                changes.append({"item_id": item_id, "before": before, "after": after})
        if changes:
            self.undo_stack.push(
                UpdateBooksCommand(
                    self,
                    changes,
                    tr("converter.undo_reload_meta_from_file", count=len(changes)),
                )
            )

    def apply_library_metadata_rows(self, rows):
        """Применяет метаданные из каталога библиотеки (library_priority) к выбранным книгам."""
        if not rows or not hasattr(self, "table"):
            return
        changes = []
        for r in sorted(set(rows)):
            it0 = self.table.item(r, 0)
            if not it0:
                continue
            item_id = it0.data(Qt.ItemDataRole.UserRole)
            data = self.files_data.get(item_id)
            if not data:
                continue
            lib_meta = data.get("library_meta")
            if not isinstance(lib_meta, dict) or not lib_meta:
                continue
            base_file_meta = data.get("orig_meta") or data.get("meta") or {}
            merged = merge_library_metadata(base_file_meta, lib_meta, policy="library_priority")
            before = snapshot_book_state(data)
            after = {
                **before,
                "meta": merged,
                "meta_source": "library" if merged != base_file_meta else "file",
            }
            if before != after:
                changes.append({"item_id": item_id, "before": before, "after": after})
        if changes:
            self.undo_stack.push(
                UpdateBooksCommand(
                    self,
                    changes,
                    tr("converter.undo_apply_library_meta", count=len(changes)),
                )
            )

    @staticmethod
    def _snapshot_book_for_bg_task(data):
        csum = data.get("clean_summary")
        snap = {
            "path": data.get("path", ""),
            "archive_entry": data.get("archive_entry"),
            "source_key": data.get("source_key", ""),
            "display_name": data.get("display_name", ""),
            "source_format": data.get("source_format", ""),
            "meta": copy_meta_dict(data.get("meta") or {}),
            "orig_meta": copy_meta_dict(data.get("orig_meta") or {}),
            "cover_bytes": data.get("cover_bytes"),
            "cover_mime": data.get("cover_mime"),
            "orig_cover_bytes": data.get("orig_cover_bytes"),
            "orig_cover_mime": data.get("orig_cover_mime"),
            "cover_modified": bool(data.get("cover_modified", False)),
            "warnings": list(data.get("warnings") or []),
            "cleaned_xml_path": str(data.get("cleaned_xml_path") or ""),
            "content_modified": bool(data.get("content_modified", False)),
            "clean_summary": dict(csum) if isinstance(csum, dict) else None,
        }
        if "xml" in data:
            snap["xml"] = data["xml"]
        return snap

    def _apply_bg_book_updates(self, item_id, updates):
        data = self.files_data.get(item_id)
        if data is None or not isinstance(updates, dict):
            return None
        for key in (
            "orig_meta",
            "orig_cover_bytes",
            "orig_cover_mime",
            "cover_modified",
            "warnings",
            "cleaned_xml_path",
            "content_modified",
            "clean_summary",
        ):
            if key in updates:
                val = updates[key]
                if key == "orig_meta" and isinstance(val, dict):
                    data[key] = copy_meta_dict(val)
                elif key == "warnings" and isinstance(val, list):
                    data[key] = list(val)
                elif key == "clean_summary" and isinstance(val, dict):
                    data[key] = dict(val)
                else:
                    data[key] = val
        if "xml" in updates and "xml" in data:
            data["xml"] = updates["xml"]
        return data

    def _run_queue_bg_task(self, fn, on_done):
        existing = getattr(self, "_bg_task_worker", None)
        if existing is not None:
            try:
                if existing.isRunning():
                    show_themed_message(self, tr("common.warning"), tr("common.busy_workers_warning"), "warning")
                    return False
            except RuntimeError:
                pass
        worker = BackgroundTaskWorker(fn, parent=self)
        self._bg_task_worker = worker

        def _handle_done(result, error, w=worker):
            if getattr(self, "_bg_task_worker", None) is w:
                self._bg_task_worker = None
            if getattr(self, "_closing", False):
                return
            on_done(result, error)

        worker.finished_task.connect(_handle_done)
        worker.finished.connect(worker.deleteLater)
        worker.start()
        return True

    def _run_queue_progress_task(self, fn, on_done, *, title, initial_status, icon="gear"):
        existing = getattr(self, "_bg_task_worker", None)
        if existing is not None:
            try:
                if existing.isRunning():
                    show_themed_message(self, tr("common.warning"), tr("common.busy_workers_warning"), "warning")
                    return None
            except RuntimeError:
                pass
        from PyQt6.QtWidgets import QWidget
        parent_w = self if isinstance(self, QWidget) else None
        worker = ProgressTaskWorker(fn, parent=parent_w)
        self._bg_task_worker = worker
        prog_dlg = None
        dlg_timer = None
        if parent_w is not None:
            prog_dlg = ImportProgressDialog(
                parent_w,
                title=title,
                initial_status=initial_status,
                cancelling_text=tr("converter.progress_stopping"),
                progress_key="converter.progress_item",
                icon=icon,
            )
            self._bg_progress_dlg = prog_dlg
            worker.progress.connect(prog_dlg.update_progress)
            prog_dlg.cancel_requested.connect(worker.cancel)
            dlg_timer = QTimer(parent_w)
            dlg_timer.setSingleShot(True)
            self._bg_progress_timer = dlg_timer

            def _show_dlg(w=worker, d=prog_dlg):
                try:
                    if w.isRunning() and not d.isVisible():
                        d.open()
                except RuntimeError:
                    pass

            dlg_timer.timeout.connect(_show_dlg)
            dlg_timer.start(180)

        def _handle_done(result, cancelled, error, w=worker, d=prog_dlg, tm=dlg_timer):
            if getattr(self, "_bg_task_worker", None) is w:
                self._bg_task_worker = None
            if tm is not None:
                try:
                    if tm.isActive():
                        tm.stop()
                except RuntimeError:
                    pass
            if d is not None:
                if getattr(self, "_bg_progress_dlg", None) is d:
                    self._bg_progress_dlg = None
                try:
                    d.finish_and_close()
                    d.deleteLater()
                except RuntimeError:
                    pass
            if getattr(self, "_closing", False):
                return
            on_done(result, bool(cancelled), error)

        worker.finished_task.connect(_handle_done)
        worker.finished.connect(worker.deleteLater)
        worker.start()
        return worker

    def merge_omnibus_rows(self, rows):
        """Объединяет выбранные книги (в порядке таблицы) в один том FB2 (Омнибус) и добавляет его в очередь."""
        if not rows or len(rows) < 2:
            return
        items = []
        for r in sorted(rows):
            it0 = self.table.item(r, 0)
            if not it0:
                continue
            item_id = it0.data(Qt.ItemDataRole.UserRole)
            data = self.files_data.get(item_id)
            if data:
                items.append(self._snapshot_book_for_bg_task(data))
        if len(items) < 2:
            return
        first_meta = items[0].get("meta") or {}
        base_dir = os.path.dirname(os.path.abspath(items[0]["path"]))
        default_stem = (first_meta.get("series") or first_meta.get("title") or "omnibus").strip()
        safe_stem = "".join(ch for ch in default_stem if ch not in '<>:"/\\|?*').strip() or "omnibus"
        omnibus_suffix = tr("converter.omnibus_suffix")
        default_path = os.path.join(base_dir, f"{safe_stem} ({omnibus_suffix}).fb2")
        out_path, _ = QFileDialog.getSaveFileName(
            self,
            tr("converter.dlg_merge_omnibus"),
            default_path,
            "FictionBook 2 (*.fb2)",
        )
        if not out_path:
            return
        if not out_path.lower().endswith(".fb2"):
            out_path += ".fb2"

        default_collection_title = tr("converter.omnibus_default_title")
        default_unknown_author = tr("converter.omnibus_unknown_author")
        default_book_prefix = tr("converter.omnibus_book_prefix")

        def _work():
            return merge_fb2_books_to_omnibus(
                items,
                out_path,
                default_omnibus_suffix=omnibus_suffix,
                default_collection_title=default_collection_title,
                default_unknown_author=default_unknown_author,
                default_book_prefix=default_book_prefix,
            )

        def _done(res, err):
            if err is not None:
                logger.error("Ошибка объединения книг в омнибус: %s", err)
                show_themed_message(self, tr("common.error"), tr("converter.err_merge_omnibus", e=err), "error")
                return
            self.process_files([res["path"]])
            self._notify_success(
                tr("common.success"),
                tr("converter.msg_merge_omnibus_ok", count=res["books_count"], path=os.path.basename(res["path"])),
            )

        self._run_queue_bg_task(_work, _done)

    def organize_fb2_rows(self, rows):
        """Копирует или перемещает исходные .fb2/.zip выбранных строк по папкам Автор/Серия в фоновом потоке."""
        if not rows:
            return
        items = []
        for r in sorted(rows):
            it0 = self.table.item(r, 0)
            if not it0:
                continue
            item_id = it0.data(Qt.ItemDataRole.UserRole)
            data = self.files_data.get(item_id)
            if data:
                data["item_id"] = item_id
                items.append(data)
        if not items:
            return
        default_dest = self.app_settings.get("custom_output_dir") or os.path.dirname(os.path.abspath(items[0]["path"]))
        dlg = OrganizeBooksDialog(
            self,
            items,
            default_dest_dir=default_dest,
            filename_mode=self.app_settings.get("filename_mode", "default"),
            filename_tokens=self.app_settings.get("filename_tokens"),
        )
        try:
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return
            plan = dlg.get_plan()
            copy_mode = dlg.is_copy_mode()
        finally:
            dlg.deleteLater()
        if not plan:
            return

        def _work(progress_cb, cancel_event):
            return execute_organize_fb2_plan(
                plan,
                copy_mode=copy_mode,
                progress_callback=progress_cb,
                cancel_event=cancel_event,
            )

        def _done(res, cancelled, err):
            if err is not None:
                logger.error("Ошибка организации FB2: %s", err)
                show_themed_message(self, tr("common.error"), tr("converter.organize_err", e=err), "error")
                return
            count, errors, path_map = res or (0, [], {})
            if not copy_mode and path_map:
                self._updating_table_items = True
                try:
                    for _item_id, data in self.files_data.items():
                        old_abs = os.path.abspath(data.get("path", ""))
                        if old_abs in path_map:
                            new_path = path_map[old_abs]
                            data["path"] = new_path
                            entry = data.get("archive_entry")
                            base = os.path.basename(new_path)
                            if entry:
                                data["source_key"] = f"{new_path}::{entry}"
                                if " / " in (data.get("display_name") or ""):
                                    entry_name = os.path.basename(entry.replace("\\", "/"))
                                    data["display_name"] = f"{base} / {entry_name}"
                                else:
                                    data["display_name"] = base
                            else:
                                data["source_key"] = new_path
                                data["display_name"] = base
                    for r in range(self.table.rowCount()):
                        it0 = self.table.item(r, 0)
                        if it0:
                            d = self.files_data.get(it0.data(Qt.ItemDataRole.UserRole))
                            if d:
                                it0.setText(d.get("display_name") or os.path.basename(d["path"]))
                finally:
                    self._updating_table_items = False
            if errors:
                err_txt = "\n".join(f"{name}: {msg}" for name, msg in errors)
                show_themed_message(self, tr("common.error"), tr("converter.organize_err", e=err_txt), "error")
            elif not cancelled and count > 0:
                self._notify_success(tr("common.success"), tr("converter.organize_msg_ok", count=count))

        self._run_queue_progress_task(
            _work,
            _done,
            title=tr("converter.organize_title"),
            initial_status=tr("converter.organize_progress_running"),
            icon="folder",
        )

    def save_rows_to_source(self, rows):
        """Сохраняет текущие метаданные и обложки выбранных строк обратно в исходные .fb2/.zip файлы."""
        if not rows:
            return
        targets = []
        for r in sorted(rows):
            it0 = self.table.item(r, 0)
            if not it0:
                continue
            item_id = it0.data(Qt.ItemDataRole.UserRole)
            data = self.files_data.get(item_id)
            if data:
                targets.append((item_id, self._snapshot_book_for_bg_task(data)))
        if not targets:
            return

        def _work():
            saved_updates = []
            errors = []
            for item_id, snap in targets:
                try:
                    _path, updates = save_book_changes_to_source(snap, mutate=False, return_updates=True)
                    saved_updates.append((item_id, updates))
                except Exception as e:
                    logger.error("Ошибка сохранения в исходный FB2 (%s): %s", snap.get("display_name") or snap.get("path"), e)
                    errors.append(f"{snap.get('display_name') or os.path.basename(snap['path'])}: {e}")
            return saved_updates, errors

        def _done(res, err):
            if err is not None:
                show_themed_message(self, tr("common.error"), tr("converter.err_save_source", e=err), "error")
                return
            saved_updates, errors = res
            if saved_updates:
                self._updating_table_items = True
                try:
                    for iid, updates in saved_updates:
                        live_data = self._apply_bg_book_updates(iid, updates)
                        if live_data is not None and hasattr(self, "table"):
                            cur_row = self._find_table_row_by_item_id(iid)
                            if cur_row is not None and not live_data.get("status"):
                                self.table.setItem(
                                    cur_row,
                                    8,
                                    self._make_status_item("", "", live_data.get("warnings"), live_data.get("is_duplicate", False)),
                                )
                finally:
                    self._updating_table_items = False
            self.apply_table_filter()
            self.on_table_selection_changed()
            if errors:
                show_themed_message(self, tr("common.error"), tr("converter.err_save_source", e="\n".join(errors)), "error")
            elif saved_updates:
                self._notify_success(tr("common.success"), tr("converter.msg_save_source_ok", count=len(saved_updates)))

        self._run_queue_bg_task(_work, _done)

    def _get_cleaner_rules_paths(self):
        base_dir = getattr(self, "base_dir", "") or ""
        if not base_dir:
            return None, None
        rules_dir = os.path.join(base_dir, "cleaner_rules")
        bundled_fp = os.path.join(rules_dir, "builtin_rules.json")
        user_fp = os.path.join(rules_dir, "user_rules.json")
        return (bundled_fp if os.path.isfile(bundled_fp) else None), user_fp

    def inspect_book_row(self, row, item_id):
        data = self.files_data.get(item_id)
        if not data:
            return
        snap = self._snapshot_book_for_bg_task(data)
        req_id = getattr(self, "_inspect_req_id", 0) + 1
        self._inspect_req_id = req_id
        workers_set = getattr(self, "_inspect_workers", None)
        if workers_set is None:
            workers_set = set()
            self._inspect_workers = workers_set
        bundled_rules_fp, user_rules_fp = self._get_cleaner_rules_paths()
        ui_lang = getattr(LOCALE, "lang_code", "ru") or "ru"

        def _load_report():
            xml_bytes = get_book_xml(snap)
            report = inspect_fb2(xml_bytes, meta=snap.get("meta"), cover_bytes=snap.get("cover_bytes"))
            src_fmt = snap.get("source_format") or detect_source_format(snap.get("path", ""), snap.get("archive_entry"))
            rules = load_cleaner_rules(bundled_path=bundled_rules_fp, user_rules_path=user_rules_fp)
            spam_matches = scan_fb2_for_spam(xml_bytes, rules=rules, lang=ui_lang)
            return report, src_fmt, spam_matches, xml_bytes, rules

        from PyQt6.QtWidgets import QWidget
        parent_w = self if isinstance(self, QWidget) else None
        worker = BackgroundTaskWorker(_load_report, parent=parent_w)
        workers_set.add(worker)

        def _on_report_ready(res, err, w=worker, rid=req_id, iid=item_id):
            workers_set.discard(w)
            if getattr(self, "_closing", False) or rid != getattr(self, "_inspect_req_id", 0):
                return
            live_data = self.files_data.get(iid)
            if live_data is None:
                return
            if err is not None:
                logger.error("Ошибка инспектора книги (%s): %s", snap.get("display_name") or snap.get("path"), err)
                show_themed_message(self, tr("common.error"), str(err), "error")
                return
            report, src_fmt, spam_matches, xml_bytes, rules = res
            if isinstance(report, dict):
                report = {**report, "spam_matches": spam_matches}
            self._open_book_inspector_dialog(
                iid,
                live_data,
                report,
                src_fmt,
                xml_bytes=xml_bytes,
                cleaner_rules=rules,
            )

        worker.finished_task.connect(_on_report_ready)
        worker.finished.connect(worker.deleteLater)
        worker.start()
        return worker

    def _open_book_inspector_dialog(
        self,
        item_id,
        data,
        report,
        src_fmt,
        *,
        spam_matches=None,
        xml_bytes=None,
        cleaner_rules=None,
    ):
        if spam_matches is None and isinstance(report, dict):
            spam_matches = report.get("spam_matches")
        bundled_rules_fp, user_rules_fp = self._get_cleaner_rules_paths()
        dlg = BookInspectorDialog(
            self,
            data.get("display_name") or os.path.basename(data.get("path", "")),
            report,
            source_format=src_fmt,
            spam_matches=spam_matches,
            content_modified=bool(data.get("content_modified", False)),
            xml_bytes=xml_bytes,
            cleaner_rules=cleaner_rules,
            bundled_rules_path=bundled_rules_fp,
            user_rules_path=user_rules_fp,
        )
        try:
            dlg.exec()
            debug_req = bool(dlg.debug_requested)
            repair_req = bool(dlg.repair_requested)
            clean_action = str(dlg.clean_action or "")
            selected_match_ids = list(dlg.selected_match_ids or [])
            remove_orphans = bool(dlg.remove_orphan_binaries)
            toc_modified = bool(dlg.toc_modified)
            edited_xml_bytes = dlg.edited_xml_bytes
            typography_options = dlg.typography_options
            final_spam_matches = (
                list(dlg._spam_matches)
                if (toc_modified or getattr(dlg, "rules_updated", False))
                else spam_matches
            )
        finally:
            dlg.deleteLater()
        if debug_req:
            self.convert_selected(debug=True)
        elif repair_req:
            live = self.files_data.get(item_id)
            if not live:
                return
            repair_snap = self._snapshot_book_for_bg_task(live)

            def _work():
                return repair_book_in_source(repair_snap, mutate=False)

            def _done(stats, err):
                if err is not None:
                    logger.error("Ошибка исправления FB2 (%s): %s", repair_snap.get("display_name") or repair_snap.get("path"), err)
                    show_themed_message(self, tr("common.error"), tr("inspector.err_repair", e=err), "error")
                    return
                live_data = self._apply_bg_book_updates(item_id, stats.get("updates") if isinstance(stats, dict) else None)
                cur_row = self._find_table_row_by_item_id(item_id)
                if live_data is not None and cur_row is not None and not live_data.get("status"):
                    self._updating_table_items = True
                    try:
                        self.table.setItem(
                            cur_row,
                            8,
                            self._make_status_item(
                                "",
                                "",
                                live_data.get("warnings"),
                                live_data.get("is_duplicate", False),
                                content_modified=bool(live_data.get("content_modified", False)),
                                clean_summary=live_data.get("clean_summary"),
                            ),
                        )
                    finally:
                        self._updating_table_items = False
                self.apply_table_filter()
                self.on_table_selection_changed()
                old_kb = f"{stats['old_size'] / 1024:.1f} KB"
                new_kb = f"{stats['new_size'] / 1024:.1f} KB"
                xml_flag = tr("settings.opt_on") if stats["xml_fixed"] else tr("settings.opt_off")
                self._notify_success(
                    tr("common.success"),
                    tr(
                        "inspector.msg_repair_ok",
                        xml_fixed=xml_flag,
                        removed=stats["removed_binaries"],
                        optimized=stats["optimized_images"],
                        old_size=old_kb,
                        new_size=new_kb,
                    ),
                )

            self._run_queue_bg_task(_work, _done)
        elif clean_action:
            self._execute_inspector_clean_action(
                item_id,
                clean_action,
                selected_match_ids,
                spam_matches=final_spam_matches,
                remove_orphan_binaries=remove_orphans,
                edited_xml_bytes=edited_xml_bytes,
                toc_modified=toc_modified,
                typography_options=typography_options,
            )

    def _execute_inspector_clean_action(
        self,
        item_id,
        clean_action,
        selected_match_ids,
        *,
        spam_matches=None,
        remove_orphan_binaries=True,
        edited_xml_bytes=None,
        toc_modified=False,
        typography_options=None,
    ):
        live = self.files_data.get(item_id)
        if not live:
            return
        if clean_action == "reset_clean":
            before = snapshot_book_state(live)
            after = {
                **before,
                "cleaned_xml_path": "",
                "content_modified": False,
                "clean_summary": None,
            }
            if before != after:
                self.undo_stack.push(
                    UpdateBooksCommand(
                        self,
                        [{"item_id": item_id, "before": before, "after": after}],
                        tr("converter.undo_reset_clean"),
                    )
                )
            return

        export_dest = ""
        if clean_action == "export_fb2":
            src_path = live.get("path") or ""
            base_dir = os.path.dirname(os.path.abspath(src_path)) if src_path else os.path.expanduser("~")
            raw_stem = os.path.splitext(os.path.basename(src_path or "book"))[0] or "book"
            default_out = os.path.join(base_dir, f"{raw_stem}_cleaned.fb2")
            export_dest, _ = QFileDialog.getSaveFileName(
                self,
                tr("inspector.dlg_export_clean_fb2"),
                default_out,
                "FictionBook 2 (*.fb2)",
            )
            if not export_dest:
                return
            if not export_dest.lower().endswith(".fb2"):
                export_dest += ".fb2"

        snap = self._snapshot_book_for_bg_task(live)
        rev_counter = int(live.get("_clean_rev", 0) or 0) + 1
        bundled_rules_fp, user_rules_fp = self._get_cleaner_rules_paths()
        ui_lang = getattr(LOCALE, "lang_code", "ru") or "ru"

        def _work():
            orig_xml_bytes = get_book_xml(snap)
            base_xml_bytes = edited_xml_bytes if edited_xml_bytes else orig_xml_bytes
            if not base_xml_bytes:
                raise RuntimeError("Не удалось прочитать исходный FB2")
            old_size_bytes = len(orig_xml_bytes or base_xml_bytes)
            if selected_match_ids:
                rules = load_cleaner_rules(bundled_path=bundled_rules_fp, user_rules_path=user_rules_fp)
                cleaned_bytes, stats = apply_spam_cleanup(
                    base_xml_bytes,
                    selected_match_ids,
                    rules=rules,
                    matches=spam_matches,
                    remove_orphan_binaries=remove_orphan_binaries,
                    lang=ui_lang,
                )
                stats["old_size"] = old_size_bytes
            else:
                cleaned_bytes = base_xml_bytes
                stats = {
                    "removed_sections": 0,
                    "removed_paragraphs": 0,
                    "removed_annotation_paragraphs": 0,
                    "removed_orphan_binaries": 0,
                    "total_removed": 0,
                    "old_size": old_size_bytes,
                    "new_size": len(cleaned_bytes),
                }

            if typography_options is not None and typography_options.any_enabled():
                typo_res = apply_fb2_typography(cleaned_bytes, options=typography_options, max_samples=0)
                cleaned_bytes = typo_res.xml_bytes
                stats["new_size"] = len(cleaned_bytes)
                stats["typography"] = typo_res.to_stats_dict()

            if clean_action == "apply_queue":
                ovl_path = write_session_cleaned_fb2(cleaned_bytes, item_id=item_id, revision=rev_counter)
                return {"action": "apply_queue", "overlay_path": ovl_path, "stats": stats, "rev": rev_counter}
            if clean_action == "save_source":
                updates = save_cleaned_xml_to_source(snap, cleaned_bytes, mutate=False)
                return {"action": "save_source", "updates": updates, "stats": stats}
            saved_path = export_cleaned_fb2(cleaned_bytes, export_dest)
            return {"action": "export_fb2", "export_path": saved_path, "stats": stats}

        def _done(res, err):
            if err is not None:
                logger.error("Ошибка чистильщика книг (%s): %s", snap.get("display_name") or snap.get("path"), err)
                show_themed_message(self, tr("common.error"), tr("inspector.err_clean", e=err), "error")
                return
            live_data = self.files_data.get(item_id)
            if live_data is None:
                return
            action = res.get("action")
            stats = res.get("stats") or {}
            typo_stats = stats.get("typography") if isinstance(stats.get("typography"), dict) else None
            old_kb = f"{stats.get('old_size', 0) / 1024:.1f} KB"
            new_kb = f"{stats.get('new_size', 0) / 1024:.1f} KB"
            only_structure = bool(toc_modified and not selected_match_ids and not typo_stats)
            only_typo = bool(typo_stats and not selected_match_ids and not toc_modified)
            if action == "apply_queue":
                live_data["_clean_rev"] = res.get("rev", rev_counter)
                prev_sum = live_data.get("clean_summary") or {}
                merged_sum = {
                    "total_removed": int(prev_sum.get("total_removed", 0) or 0) + int(stats.get("total_removed", 0) or 0),
                    "removed_orphan_binaries": int(prev_sum.get("removed_orphan_binaries", 0) or 0)
                    + int(stats.get("removed_orphan_binaries", 0) or 0),
                }
                before = snapshot_book_state(live_data)
                after = {
                    **before,
                    "cleaned_xml_path": res["overlay_path"],
                    "content_modified": True,
                    "clean_summary": merged_sum,
                }
                self.undo_stack.push(
                    UpdateBooksCommand(
                        self,
                        [{"item_id": item_id, "before": before, "after": after}],
                        tr("converter.undo_clean_content"),
                    )
                )
                if only_typo:
                    msg_txt = tr(
                        "inspector.msg_typo_queue_ok",
                        ocr=typo_stats.get("ocr_merged", 0),
                        dialogues=typo_stats.get("dialogues_normalized", 0),
                        punct=typo_stats.get("punctuation_fixed", 0),
                        yo=typo_stats.get("yoficated_words", 0),
                        old_size=old_kb,
                        new_size=new_kb,
                    )
                elif only_structure:
                    msg_txt = tr("inspector.msg_structure_queue_ok", old_size=old_kb, new_size=new_kb)
                else:
                    msg_txt = tr(
                        "inspector.msg_clean_queue_ok",
                        removed=stats.get("total_removed", 0),
                        orphans=stats.get("removed_orphan_binaries", 0),
                        old_size=old_kb,
                        new_size=new_kb,
                    )
                self._notify_success(
                    tr("common.success"),
                    msg_txt,
                    action_text=tr("common.toast_undo"),
                    action_callback=self.undo_last_action,
                )
            elif action == "save_source":
                updated = self._apply_bg_book_updates(item_id, res.get("updates"))
                if updated is not None:
                    updated["converted_outputs"] = []
                cur_row = self._find_table_row_by_item_id(item_id)
                if updated is not None and cur_row is not None and not updated.get("status"):
                    self._updating_table_items = True
                    try:
                        self.table.setItem(
                            cur_row,
                            8,
                            self._make_status_item(
                                "",
                                "",
                                updated.get("warnings"),
                                updated.get("is_duplicate", False),
                                content_modified=bool(updated.get("content_modified", False)),
                                clean_summary=updated.get("clean_summary"),
                            ),
                        )
                    finally:
                        self._updating_table_items = False
                self.apply_table_filter()
                self.on_table_selection_changed()
                self._sync_lan_server_if_running()
                if only_typo:
                    msg_txt = tr(
                        "inspector.msg_typo_source_ok",
                        ocr=typo_stats.get("ocr_merged", 0),
                        dialogues=typo_stats.get("dialogues_normalized", 0),
                        punct=typo_stats.get("punctuation_fixed", 0),
                        yo=typo_stats.get("yoficated_words", 0),
                        old_size=old_kb,
                        new_size=new_kb,
                    )
                elif only_structure:
                    msg_txt = tr("inspector.msg_structure_source_ok", old_size=old_kb, new_size=new_kb)
                else:
                    msg_txt = tr(
                        "inspector.msg_clean_source_ok",
                        removed=stats.get("total_removed", 0),
                        orphans=stats.get("removed_orphan_binaries", 0),
                        old_size=old_kb,
                        new_size=new_kb,
                    )
                self._notify_success(tr("common.success"), msg_txt)
            elif action == "export_fb2":
                self._notify_success(
                    tr("common.success"),
                    tr("inspector.msg_clean_export_ok", path=res.get("export_path", "")),
                )

        self._run_queue_bg_task(_work, _done)

    def clean_books_rows(self, rows, mode="review"):
        """Очистка 1 или N выбранных книг в режимах 'review' (окно с вкладками), 'all' или 'high'."""
        if not rows or not hasattr(self, "table"):
            return
        if mode not in ("review", "all", "high"):
            return
        targets = []
        for r in sorted(set(rows)):
            it0 = self.table.item(r, 0)
            if not it0:
                continue
            item_id = it0.data(Qt.ItemDataRole.UserRole)
            data = self.files_data.get(item_id)
            if data is not None:
                next_rev = int(data.get("_clean_rev", 0) or 0) + 1
                targets.append((item_id, self._snapshot_book_for_bg_task(data), next_rev))
        if not targets:
            return

        bundled_rules_fp, user_rules_fp = self._get_cleaner_rules_paths()
        ui_lang = getattr(LOCALE, "lang_code", "ru") or "ru"

        if mode == "review":
            def _scan_work(progress_cb, cancel_event):
                rules = load_cleaner_rules(bundled_path=bundled_rules_fp, user_rules_path=user_rules_fp)
                return scan_books_for_spam_batch(
                    targets,
                    rules=rules,
                    lang=ui_lang,
                    progress_callback=progress_cb,
                    cancel_event=cancel_event,
                )

            def _on_scan_done(scan_res, cancelled, err):
                if err is not None:
                    logger.error("Ошибка пакетного сканирования Чистильщика: %s", err)
                    show_themed_message(self, tr("common.error"), tr("inspector.err_clean", e=err), "error")
                    return
                if cancelled or not isinstance(scan_res, dict):
                    return
                scan_items = list(scan_res.get("items") or [])
                scan_errors = list(scan_res.get("errors") or [])
                if not scan_items:
                    return
                if int(scan_res.get("total_matches", 0) or 0) == 0 and not scan_errors:
                    self._notify_success(
                        tr("common.info"),
                        tr("inspector.batch_clean_msg_nothing_found", total=len(scan_items)),
                        kind="info",
                    )
                    return
                dlg = BatchCleanerDialog(self, scan_items)
                try:
                    if dlg.exec() != QDialog.DialogCode.Accepted:
                        return
                    clean_action = str(dlg.clean_action or "")
                    selected_map = dlg.get_selected_by_item_id()
                    matches_map = dlg.get_matches_by_item_id()
                    remove_orphans = bool(dlg.remove_orphan_binaries)
                finally:
                    dlg.deleteLater()
                if not clean_action or not selected_map:
                    return
                # Обновляем снимки и ревизии только для реально выбранных книг
                apply_targets = []
                for item_id in selected_map:
                    live = self.files_data.get(item_id)
                    if live is not None:
                        next_rev = int(live.get("_clean_rev", 0) or 0) + 1
                        apply_targets.append((item_id, self._snapshot_book_for_bg_task(live), next_rev))
                if not apply_targets:
                    return
                self._run_batch_clean_apply(
                    apply_targets,
                    mode="selected",
                    selected_by_item_id=selected_map,
                    matches_by_item_id=matches_map,
                    remove_orphan_binaries=remove_orphans,
                    save_to_source=(clean_action == "save_source"),
                )

            self._run_queue_progress_task(
                _scan_work,
                _on_scan_done,
                title=tr("inspector.batch_clean_title"),
                initial_status=tr("inspector.batch_clean_progress_scan"),
                icon="sparkles",
            )
            return

        self._run_batch_clean_apply(targets, mode=mode, remove_orphan_binaries=True, save_to_source=False)

    def _run_batch_clean_apply(
        self,
        targets,
        *,
        mode="high",
        selected_by_item_id=None,
        matches_by_item_id=None,
        remove_orphan_binaries=True,
        save_to_source=False,
    ):
        bundled_rules_fp, user_rules_fp = self._get_cleaner_rules_paths()
        ui_lang = getattr(LOCALE, "lang_code", "ru") or "ru"

        def _apply_work(progress_cb, cancel_event):
            rules = load_cleaner_rules(bundled_path=bundled_rules_fp, user_rules_path=user_rules_fp)
            return apply_batch_spam_cleanup(
                targets,
                mode=mode,
                selected_by_item_id=selected_by_item_id,
                matches_by_item_id=matches_by_item_id,
                rules=rules,
                remove_orphan_binaries=remove_orphan_binaries,
                save_to_source=save_to_source,
                lang=ui_lang,
                progress_callback=progress_cb,
                cancel_event=cancel_event,
            )

        def _on_apply_done(res, cancelled, err):
            if err is not None:
                logger.error("Ошибка пакетного Чистильщика: %s", err)
                show_themed_message(self, tr("common.error"), tr("inspector.err_clean", e=err), "error")
                return
            if isinstance(res, dict):
                self._apply_batch_clean_results(
                    res,
                    mode=mode,
                    total_targets=len(targets),
                    cancelled=cancelled,
                )

        return self._run_queue_progress_task(
            _apply_work,
            _on_apply_done,
            title=tr("inspector.batch_clean_title"),
            initial_status=tr("inspector.batch_clean_progress_apply"),
            icon="sparkles",
        )

    def _apply_batch_clean_results(self, res, *, mode="high", total_targets=0, cancelled=False):
        cleaned_items = list(res.get("cleaned_items") or [])
        skipped_clean = int(res.get("skipped_clean", 0) or 0)
        errors = list(res.get("errors") or [])
        total_removed = int(res.get("total_removed", 0) or 0)
        total_orphans = int(res.get("total_orphans", 0) or 0)
        save_to_source = bool(res.get("save_to_source", False))

        queue_changes = []
        source_updated_ids = []

        for entry in cleaned_items:
            iid = entry.get("item_id")
            live_data = self.files_data.get(iid)
            if live_data is None:
                continue
            stats = entry.get("stats") or {}
            if entry.get("action") == "apply_queue":
                live_data["_clean_rev"] = int(entry.get("rev", 1) or 1)
                prev_sum = live_data.get("clean_summary") or {}
                merged_sum = {
                    "total_removed": int(prev_sum.get("total_removed", 0) or 0)
                    + int(stats.get("total_removed", 0) or 0),
                    "removed_orphan_binaries": int(prev_sum.get("removed_orphan_binaries", 0) or 0)
                    + int(stats.get("removed_orphan_binaries", 0) or 0),
                }
                before = snapshot_book_state(live_data)
                after = {
                    **before,
                    "cleaned_xml_path": entry.get("overlay_path", ""),
                    "content_modified": True,
                    "clean_summary": merged_sum,
                }
                queue_changes.append({"item_id": iid, "before": before, "after": after})
            elif entry.get("action") == "save_source":
                updated = self._apply_bg_book_updates(iid, entry.get("updates"))
                if updated is not None:
                    updated["converted_outputs"] = []
                    source_updated_ids.append(iid)

        if queue_changes:
            undo_txt = (
                tr("converter.undo_clean_content")
                if len(queue_changes) == 1
                else tr("converter.undo_clean_batch", count=len(queue_changes))
            )
            self.undo_stack.push(UpdateBooksCommand(self, queue_changes, undo_txt))

        if source_updated_ids:
            if hasattr(self, "table"):
                self._updating_table_items = True
                try:
                    for iid in source_updated_ids:
                        live_data = self.files_data.get(iid)
                        cur_row = self._find_table_row_by_item_id(iid)
                        if live_data is not None and cur_row is not None and not live_data.get("status"):
                            self.table.setItem(
                                cur_row,
                                8,
                                self._make_status_item(
                                    "",
                                    "",
                                    live_data.get("warnings"),
                                    live_data.get("is_duplicate", False),
                                    content_modified=bool(live_data.get("content_modified", False)),
                                    clean_summary=live_data.get("clean_summary"),
                                ),
                            )
                finally:
                    self._updating_table_items = False
            self.apply_table_filter()
            self.on_table_selection_changed()
            self._sync_lan_server_if_running()

        if cancelled:
            return

        cleaned_count = len(queue_changes) + len(source_updated_ids)
        err_lines = "\n".join(f"• {name}: {msg}" for name, msg in errors[:10])
        if cleaned_count == 0 and not errors:
            msg_key = (
                "inspector.batch_clean_msg_nothing_high"
                if mode == "high"
                else "inspector.batch_clean_msg_nothing_found"
            )
            self._notify_success(
                tr("common.info"),
                tr(msg_key, total=total_targets or skipped_clean),
                kind="info",
            )
            return

        parts = []
        if cleaned_count > 0:
            msg_key = "inspector.batch_clean_msg_source_ok" if save_to_source else "inspector.batch_clean_msg_queue_ok"
            parts.append(
                tr(
                    msg_key,
                    cleaned=cleaned_count,
                    removed=total_removed,
                    orphans=total_orphans,
                    skipped=skipped_clean,
                )
            )
        if errors:
            parts.append(tr("inspector.batch_clean_msg_errors", count=len(errors), errors=err_lines))
            show_themed_message(self, tr("common.warning"), "\n\n".join(parts), "warning")
            return
        self._notify_success(
            tr("common.success"),
            "\n\n".join(parts),
            action_text=tr("common.toast_undo") if queue_changes else None,
            action_callback=self.undo_last_action if queue_changes else None,
        )

    def lookup_selected_book_metadata(self):
        if not hasattr(self, "table"):
            return
        rows = [idx for idx in self.table.selectionModel().selectedRows() if not self.table.isRowHidden(idx.row())]
        if not rows:
            return
        row = rows[0].row()
        it0 = self.table.item(row, 0)
        if not it0:
            return
        item_id = it0.data(Qt.ItemDataRole.UserRole)
        self.lookup_book_metadata_row(row, item_id)

    def open_cover_studio_for_selected(self):
        if not hasattr(self, "table"):
            return
        rows = sorted({
            idx.row()
            for idx in self.table.selectionModel().selectedRows()
            if not self.table.isRowHidden(idx.row())
        })
        if rows:
            self.open_cover_studio_rows(rows)

    def open_cover_studio_rows(self, rows):
        if not rows or not hasattr(self, "table"):
            return
        item_ids = []
        for r in sorted(rows):
            it0 = self.table.item(r, 0)
            if it0:
                iid = it0.data(Qt.ItemDataRole.UserRole)
                if iid in self.files_data:
                    item_ids.append(iid)
        if not item_ids:
            return

        first_data = self.files_data[item_ids[0]]
        initial_spec = CoverSpec.from_dict(self.app_settings.get("cover_studio_spec"))
        base_dir = getattr(self, "base_dir", None)
        dlg = CoverStudioDialog(
            self,
            book_data=first_data,
            books_count=len(item_ids),
            initial_spec=initial_spec,
            fonts_dir=self.fonts_dir,
            app_settings=self.app_settings,
            base_dir=base_dir,
        )
        try:
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return
            spec = dlg.get_spec()
            only_missing = dlg.get_apply_mode() == "missing_only"
        finally:
            dlg.deleteLater()

        self.app_settings["cover_studio_spec"] = spec.to_dict()
        if hasattr(self, "save_app_settings"):
            self.save_app_settings()

        from core.cover_ai import resolve_ai_cache_path

        ai_cache_path = resolve_ai_cache_path(base_dir) if base_dir else None
        apply_cover_studio_to_books(
            self,
            item_ids,
            spec,
            only_missing=only_missing,
            fonts_dir=self.fonts_dir,
            ai_cache_path=ai_cache_path,
            background=True,
            on_finished=lambda _cnt, _canc: self.on_table_selection_changed(),
        )

    def open_xray_dialog_row(self, row, item_id):
        """Открывает диалог генерации X-Ray (глоссарий без спойлеров) и Word Wise для выбранной книги."""
        data = self.files_data.get(item_id)
        if not data:
            return
        try:
            xml_bytes = get_book_xml(data)
        except Exception as e:
            logger.error("Ошибка чтения FB2 для X-Ray (%s): %s", data.get("display_name") or data.get("path"), e)
            show_themed_message(self, tr("common.error"), str(e), "error")
            return
        if not xml_bytes:
            show_themed_message(self, tr("common.error"), tr("xray.status_error", e="empty FB2"), "error")
            return

        book_label = (
            (data.get("meta") or {}).get("title")
            or data.get("display_name")
            or os.path.basename(data.get("path", ""))
        )
        dlg = XRayDialog(
            self,
            book_label,
            xml_bytes,
            app_settings=self.app_settings,
            base_dir=getattr(self, "base_dir", None),
        )
        try:
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return
            glossary, wordwise = dlg.get_results()
        finally:
            dlg.deleteLater()

        has_xray = glossary is not None and bool(glossary.entities)
        has_ww = wordwise is not None and bool(wordwise.hints)
        if not has_xray and not has_ww:
            return

        from core.ai.xray import inject_xray_and_wordwise_into_fb2

        ui_lang = getattr(LOCALE, "lang_code", "ru") or "ru"
        try:
            updated_xml = inject_xray_and_wordwise_into_fb2(
                xml_bytes,
                glossary=glossary if has_xray else None,
                wordwise=wordwise if has_ww else None,
                lang=ui_lang,
            )
            live_data = self.files_data.get(item_id)
            if live_data is None:
                return
            rev_counter = int(live_data.get("_clean_rev", 0) or 0) + 1
            ovl_path = write_session_cleaned_fb2(updated_xml, item_id=item_id, revision=rev_counter)
            live_data["_clean_rev"] = rev_counter
            before = snapshot_book_state(live_data)
            after = {
                **before,
                "cleaned_xml_path": ovl_path,
                "content_modified": True,
            }
            self.undo_stack.push(
                UpdateBooksCommand(
                    self,
                    [{"item_id": item_id, "before": before, "after": after}],
                    tr("converter.undo_xray_inject"),
                )
            )
            self._notify_success(
                tr("common.success"),
                tr(
                    "xray.msg_applied_queue",
                    xray=len(glossary.entities) if has_xray else 0,
                    ww=len(wordwise.hints) if has_ww else 0,
                ),
                action_text=tr("common.toast_undo"),
                action_callback=self.undo_last_action,
            )
        except Exception as e:
            logger.error("Ошибка встраивания X-Ray/Word Wise в FB2: %s", e)
            show_themed_message(self, tr("common.error"), tr("xray.status_error", e=e), "error")

    def open_audiobook_dialog_row(self, row, item_id):
        """Открывает диалог озвучки книги в аудиокнигу .m4b с главами и обложкой."""
        data = self.files_data.get(item_id)
        if not data:
            return
        try:
            xml_bytes = get_book_xml(data)
        except Exception as e:
            logger.error("Ошибка чтения FB2 для TTS (%s): %s", data.get("display_name") or data.get("path"), e)
            show_themed_message(self, tr("common.error"), str(e), "error")
            return
        if not xml_bytes:
            show_themed_message(self, tr("common.error"), tr("audiobook.status_error", e="empty FB2"), "error")
            return

        meta = data.get("meta") or {}
        book_label = meta.get("title") or data.get("display_name") or os.path.basename(data.get("path", ""))
        safe_stem = "".join(ch for ch in str(book_label) if ch not in '<>:"/\\|?*').strip() or "audiobook"
        src_path = data.get("path") or ""
        out_dir = (
            self.app_settings.get("custom_output_dir")
            if self.app_settings.get("save_mode") == "custom"
            else (os.path.dirname(os.path.abspath(src_path)) if src_path else os.path.expanduser("~"))
        )
        default_m4b = os.path.join(out_dir or os.path.expanduser("~"), f"{safe_stem}.m4b")
        dlg = AudiobookDialog(
            self,
            book_label,
            xml_bytes,
            default_output_path=default_m4b,
            cover_bytes=data.get("cover_bytes"),
            app_settings=self.app_settings,
            fonts_dir=getattr(self, "fonts_dir", None),
            base_dir=getattr(self, "base_dir", None),
        )
        try:
            dlg.exec()
        finally:
            dlg.deleteLater()

    def lookup_book_metadata_row(self, row, item_id):
        data = self.files_data.get(item_id)
        if not data:
            return
        dlg = MetadataLookupDialog(self, data.get("meta", {}), app_settings=self.app_settings)
        try:
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return
            updates = dlg.get_selected_meta_updates()
            cov = dlg.get_selected_cover()
        finally:
            dlg.deleteLater()
        if not updates and cov is None:
            return
        before = snapshot_book_state(data)
        after_meta = copy_meta_dict(before["meta"])
        after_meta.update(updates)
        if "annotation" in updates:
            after_meta["annotation_has_rich_xml"] = False
        after = {
            "meta": after_meta,
            "cover_bytes": cov[0] if cov is not None else before.get("cover_bytes"),
            "cover_mime": cov[1] if cov is not None else before.get("cover_mime"),
            "cover_modified": True if cov is not None else bool(before.get("cover_modified", False)),
        }
        if before != after:
            self.undo_stack.push(
                UpdateBooksCommand(
                    self,
                    [{"item_id": item_id, "before": before, "after": after}],
                    tr("converter.undo_lookup_metadata"),
                )
            )
        self.on_table_selection_changed()

    def edit_book_row(self, row, item_id):
        data = self.files_data.get(item_id)
        if not data:
            return
        output_format = self.app_settings.get("output_format", DEFAULT_OUTPUT_FORMAT)
        dlg = BookEditDialog(
            self,
            data,
            output_format,
            filename_mode=self.app_settings.get("filename_mode", "default"),
            filename_tokens=self.app_settings.get("filename_tokens"),
            app_settings=self.app_settings,
        )
        try:
            accepted = dlg.exec() == QDialog.DialogCode.Accepted
            if not accepted:
                return
            new_meta = dlg.get_meta()
            cover_bytes, cover_mime, cover_modified = dlg.get_cover_state()
            updated_cs_spec = dlg.get_cover_studio_spec()
            save_to_source = dlg.should_save_to_source()
        finally:
            dlg.deleteLater()
        if accepted:
            before = snapshot_book_state(data)
            after = {
                "meta": copy_meta_dict(new_meta),
                "cover_bytes": cover_bytes,
                "cover_mime": cover_mime,
                "cover_modified": bool(cover_modified),
            }
            if before != after:
                self.undo_stack.push(
                    UpdateBooksCommand(
                        self,
                        [{"item_id": item_id, "before": before, "after": after}],
                        tr("converter.undo_edit_book"),
                    )
                )

            if isinstance(updated_cs_spec, dict) and updated_cs_spec != self.app_settings.get("cover_studio_spec"):
                self.app_settings["cover_studio_spec"] = updated_cs_spec
                if hasattr(self, "save_app_settings"):
                    self.save_app_settings()

            if save_to_source:
                save_snap = self._snapshot_book_for_bg_task(data)

                def _save_work():
                    _path, updates = save_book_changes_to_source(save_snap, mutate=False, return_updates=True)
                    return updates

                def _save_done(updates, err):
                    if err is not None:
                        show_themed_message(self, tr("common.error"), tr("converter.err_save_source", e=err), "error")
                    else:
                        live_data = self._apply_bg_book_updates(item_id, updates)
                        cur_row = self._find_table_row_by_item_id(item_id)
                        if live_data is not None and cur_row is not None and not live_data.get("status"):
                            self._updating_table_items = True
                            try:
                                self.table.setItem(
                                    cur_row,
                                    8,
                                    self._make_status_item("", "", live_data.get("warnings"), live_data.get("is_duplicate", False)),
                                )
                            finally:
                                self._updating_table_items = False
                    self.on_table_selection_changed()

                self._run_queue_bg_task(_save_work, _save_done)
            self.on_table_selection_changed()

    def batch_edit_rows(self, rows):
        if not rows:
            return
        common_meta = {}
        for key in ("last", "first", "mid", "series", "lang"):
            vals = set()
            for r in rows:
                it0 = self.table.item(r, 0)
                data = self.files_data.get(it0.data(Qt.ItemDataRole.UserRole)) if it0 else None
                if data:
                    vals.add(data["meta"].get(key, ""))
            common_meta[key] = next(iter(vals)) if len(vals) == 1 else ""

        dlg = BatchEditDialog(self, len(rows), common_meta)
        try:
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return
            updates = dlg.get_updates()
            genre_op = dlg.get_genre_operation()
        finally:
            dlg.deleteLater()
        if not updates and not genre_op:
            return

        changes = []
        for r in rows:
            it0 = self.table.item(r, 0)
            if not it0:
                continue
            item_id = it0.data(Qt.ItemDataRole.UserRole)
            data = self.files_data.get(item_id)
            if not data:
                continue
            before = snapshot_book_state(data)
            after_meta = copy_meta_dict(before["meta"])
            after_meta.update(updates)
            if genre_op is not None:
                g_mode, g_codes = genre_op
                cur_genres = normalize_genre_list(after_meta.get("genres"))
                if g_mode == "replace":
                    after_meta["genres"] = list(g_codes)
                elif g_mode == "add":
                    after_meta["genres"] = normalize_genre_list(cur_genres + list(g_codes))
                elif g_mode == "remove":
                    drop = set(g_codes)
                    after_meta["genres"] = [g for g in cur_genres if g not in drop]
            after = {**before, "meta": after_meta}
            if before != after:
                changes.append({"item_id": item_id, "before": before, "after": after})

        if changes:
            self.undo_stack.push(
                UpdateBooksCommand(
                    self,
                    changes,
                    tr("converter.undo_batch_edit", count=len(changes)),
                )
            )

    def autonumber_series_rows(self, rows):
        if not rows:
            return
        changes = []
        for seq_num, r in enumerate(sorted(rows), start=1):
            it0 = self.table.item(r, 0)
            if not it0:
                continue
            item_id = it0.data(Qt.ItemDataRole.UserRole)
            data = self.files_data.get(item_id)
            if not data:
                continue
            before = snapshot_book_state(data)
            after_meta = dict(before["meta"])
            after_meta["num"] = str(seq_num)
            after = {**before, "meta": after_meta}
            if before != after:
                changes.append({"item_id": item_id, "before": before, "after": after})

        if changes:
            self.undo_stack.push(
                UpdateBooksCommand(
                    self,
                    changes,
                    tr("converter.undo_autonumber", count=len(changes)),
                )
            )

    def remove_book_rows(self, rows):
        if not rows:
            return
        removed_entries = []
        for r in sorted(set(rows)):
            it0 = self.table.item(r, 0)
            if not it0:
                continue
            item_id = it0.data(Qt.ItemDataRole.UserRole)
            data = self.files_data.get(item_id)
            if data is not None:
                removed_entries.append((r, item_id, data))
        if removed_entries:
            self.undo_stack.push(
                RemoveBooksCommand(
                    self,
                    removed_entries,
                    tr("converter.undo_remove", count=len(removed_entries)),
                )
            )

    def simulate_fbc_target(self, meta):
        return simulate_fbc_target(
            meta,
            self.app_settings.get("output_format", DEFAULT_OUTPUT_FORMAT),
            self.app_settings.get("filename_mode", "default"),
            self.app_settings.get("filename_tokens"),
        )

    def activate_and_import(self, filepaths):
        """Поднимает окно на передний план (в т.ч. из трея / Dock) и загружает переданные файлы."""
        if hasattr(self, "restore_from_tray"):
            self.restore_from_tray()
        else:
            if self.isMinimized():
                self.showNormal()
            self.raise_()
            self.activateWindow()
        if filepaths:
            self.enqueue_import_paths(filepaths)

    def enqueue_import_paths(self, filepaths):
        """Принимает файлы из ОС (QFileOpenEvent / sys.argv) и ставит их в очередь, если импорт уже идёт."""
        paths = [p for p in (filepaths or []) if p]
        if not paths:
            return
        if getattr(self, "_import_worker", None) is not None and self._import_worker.isRunning():
            queue = getattr(self, "_queued_import_paths", None)
            if queue is None:
                queue = []
                self._queued_import_paths = queue
            queue.extend(paths)
            return
        self.process_files(paths)

    def enqueue_library_entries(self, entries):
        """Импортирует выбранные книги (zip_path + archive_entry) из локальной библиотеки INPX в очередь конвертера."""
        items = [e for e in (entries or []) if isinstance(e, dict) and e.get("path")]
        if not items:
            return
        if getattr(self, "_import_worker", None) is not None and self._import_worker.isRunning():
            show_themed_message(self, tr("common.warning"), tr("common.busy_workers_warning"), "warning")
            return

        existing_keys = {
            d.get('source_key') or os.path.abspath(d['path'])
            for d in self.files_data.values()
        }
        self._import_had_rows = (self.table.rowCount() > 0)
        self._import_progress_dlg = ImportProgressDialog(self)
        worker = FileImportWorker(
            [],
            existing_keys,
            parent=self,
            explicit_entries=items,
            library_metadata_policy=self.app_settings.get(
                "library_metadata_policy", DEFAULT_LIBRARY_METADATA_POLICY
            ),
        )
        self._import_worker = worker
        worker.progress.connect(self._import_progress_dlg.update_progress)
        self._import_progress_dlg.cancel_requested.connect(self._cancel_import_worker)
        worker.finished_import.connect(self._on_import_finished)
        worker.finished.connect(worker.deleteLater)

        self._import_dlg_timer = QTimer(self)
        self._import_dlg_timer.setSingleShot(True)
        self._import_dlg_timer.timeout.connect(self._show_import_progress_dialog)
        self._import_dlg_timer.start(180)

        worker.start()

    def process_files(self, filepaths):
        if not filepaths:
            return
        if getattr(self, "_import_worker", None) is not None and self._import_worker.isRunning():
            self.enqueue_import_paths(filepaths)
            return

        existing_keys = {
            d.get('source_key') or os.path.abspath(d['path'])
            for d in self.files_data.values()
        }
        self._import_had_rows = (self.table.rowCount() > 0)
        self._import_progress_dlg = ImportProgressDialog(self)
        worker = FileImportWorker(list(filepaths), existing_keys, parent=self)
        self._import_worker = worker
        worker.progress.connect(self._import_progress_dlg.update_progress)
        self._import_progress_dlg.cancel_requested.connect(self._cancel_import_worker)
        worker.finished_import.connect(self._on_import_finished)
        worker.finished.connect(worker.deleteLater)

        self._import_dlg_timer = QTimer(self)
        self._import_dlg_timer.setSingleShot(True)
        self._import_dlg_timer.timeout.connect(self._show_import_progress_dialog)
        self._import_dlg_timer.start(180)

        worker.start()

    def _cancel_import_worker(self):
        worker = getattr(self, "_import_worker", None)
        if worker is not None:
            try:
                worker.requestInterruption()
            except RuntimeError:
                pass

    def _show_import_progress_dialog(self):
        worker = getattr(self, "_import_worker", None)
        dlg = getattr(self, "_import_progress_dlg", None)
        if worker is not None and worker.isRunning() and dlg is not None and not dlg.isVisible():
            dlg.open()

    def _on_import_finished(self, imported_items, cancelled, skipped_items=None):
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

        first_new_row = None
        if imported_items:
            existing_keys = {
                d.get('source_key') or os.path.abspath(d['path'])
                for d in self.files_data.values()
            }
            self._updating_table_items = True
            was_sorting = self.table.isSortingEnabled()
            self.table.setSortingEnabled(False)
            self.table.setUpdatesEnabled(False)
            try:
                for entry in imported_items:
                    source_key = entry['source_key']
                    if source_key in existing_keys:
                        continue
                    existing_keys.add(source_key)

                    meta = entry['meta']
                    self._next_item_id += 1
                    item_id = str(self._next_item_id)
                    entry['item_id'] = item_id
                    row = self.table.rowCount()
                    self.table.insertRow(row)

                    it_file = self._make_file_cell_item(item_id, entry)
                    self.table.setItem(row, 0, it_file)
                    self.table.setItem(row, 1, QTableWidgetItem(meta['last']))
                    self.table.setItem(row, 2, QTableWidgetItem(meta['first']))
                    self.table.setItem(row, 3, QTableWidgetItem(meta['mid']))
                    self.table.setItem(row, 4, QTableWidgetItem(meta['series']))
                    self.table.setItem(row, 5, QTableWidgetItem(meta['num']))
                    self.table.setItem(row, 6, QTableWidgetItem(meta['title']))
                    it_target = QTableWidgetItem(self.simulate_fbc_target(meta))
                    it_target.setFlags(it_target.flags() & ~Qt.ItemFlag.ItemIsEditable)
                    self.table.setItem(row, 7, it_target)
                    self.table.setItem(row, 8, self._make_status_item("", "", entry.get("warnings")))

                    self.files_data[item_id] = entry
                    if first_new_row is None:
                        first_new_row = row
            finally:
                self.table.setUpdatesEnabled(True)
                self.table.setSortingEnabled(was_sorting)
                self._updating_table_items = False

        if first_new_row is not None and not getattr(self, "_import_had_rows", False) and self.table.rowCount() > 0:
            self.table.selectRow(0)
        self._refresh_duplicates_state()
        self.apply_table_filter()
        self.update_header_status()
        self._refresh_filename_builder_preview()
        self._sync_lan_server_if_running()
        skipped = list(skipped_items or [])
        logger.info(
            "Импорт книг завершён: добавлено=%d, пропущено=%d, отменено=%s",
            len(imported_items),
            len(skipped),
            cancelled,
        )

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

        queued = getattr(self, "_queued_import_paths", None)
        if queued:
            next_batch = list(queued)
            queued.clear()
            QTimer.singleShot(0, lambda b=next_batch: self.process_files(b))

    def load_files(self):
        files, _ = QFileDialog.getOpenFileNames(self, tr("converter.dlg_select_books"), "", tr("converter.filter_books"))
        if files:
            self.process_files(files)

    def clear_list(self):
        if not self.files_data and self.table.rowCount() == 0:
            return
        removed_entries = []
        for r in range(self.table.rowCount()):
            it0 = self.table.item(r, 0)
            if not it0:
                continue
            item_id = it0.data(Qt.ItemDataRole.UserRole)
            data = self.files_data.get(item_id)
            if data is not None:
                removed_entries.append((r, item_id, data))
        if removed_entries:
            self.undo_stack.push(
                RemoveBooksCommand(self, removed_entries, tr("converter.undo_clear", count=len(removed_entries)))
            )
            return
        self.table.setRowCount(0)
        self.files_data.clear()
        self.btn_replace_cover.setEnabled(False)
        self.btn_reset_cover.setEnabled(False)
        if hasattr(self, "btn_lookup_online"):
            self.btn_lookup_online.setEnabled(False)
        if hasattr(self, "btn_cover_studio"):
            self.btn_cover_studio.setEnabled(False)
        self._update_convert_selected_button(0)
        self.render_cover_preview(None)
        self.apply_table_filter()
        self.update_header_status()
