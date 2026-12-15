"""Миксин представления таблицы очереди QTableWidget, фильтрации, выбора и контекстных меню."""

from __future__ import annotations

import os
from collections.abc import Sequence

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import QMenu, QTableWidgetItem

from core.comic_converter import is_comic_convertible_format
from core.comic_importer import is_comic_book_data
from core.config import DEFAULT_OUTPUT_FORMAT
from core.fb2_processor import (
    COVER_PREVIEW_SIZE,
    book_matches_filter,
    copy_meta_dict,
    detect_source_format,
    find_duplicate_item_ids,
    refresh_book_warnings,
)
from core.i18n import tr
from core.queue_store import compute_reorder, refresh_duplicates
from core.undo_commands import (
    RemoveBooksCommand,
    ReorderBooksCommand,
    UpdateBooksCommand,
    snapshot_book_state,
)
from ui.controllers.queue_table_menus import ContextMenuActionSpec, QueueTableMenusMixin
from ui.pages import PAGE_CONVERTER_INDEX
from ui.widgets import BOOK_FORMAT_BADGE_ROLE

_META_COLUMN_KEYS = ("last", "first", "mid", "series", "num", "title")
_ALL_COLUMN_KEYS = ("file", "last", "first", "mid", "series", "num", "title", "target", "status")


class QueueTableViewMixin(QueueTableMenusMixin):
    """Работа с QTableWidget очереди: строки, статусы, фильтры, чекбоксы, колонки и меню."""

    @staticmethod
    def _make_file_cell_item(item_id, data, *, checked=False):
        display_name = data.get("display_name") or os.path.basename(data.get("path", ""))
        fmt_badge = data.get("source_format")
        if not fmt_badge and data.get("path"):
            fmt_badge = detect_source_format(data.get("path", ""), data.get("archive_entry"))
            data["source_format"] = fmt_badge
        it_file = QTableWidgetItem(display_name)
        it_file.setData(Qt.ItemDataRole.UserRole, item_id)
        if fmt_badge:
            it_file.setData(BOOK_FORMAT_BADGE_ROLE, fmt_badge)
        it_file.setFlags((it_file.flags() & ~Qt.ItemFlag.ItemIsEditable) | Qt.ItemFlag.ItemIsUserCheckable)
        it_file.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
        return it_file

    def _format_target_cell_text(self, data):
        if is_comic_book_data(data):
            out_fmt = self.app_settings.get("output_format", DEFAULT_OUTPUT_FORMAT)
            if is_comic_convertible_format(out_fmt):
                return self.simulate_fbc_target(data["meta"])
            path = str(data.get("path") or "")
            return os.path.basename(path) if path else str(data.get("display_name") or "")
        return self.simulate_fbc_target(data["meta"])

    def _populate_table_row(self, row, item_id, data, *, checked=False):
        meta = data["meta"]
        it_file = self._make_file_cell_item(item_id, data, checked=checked)
        self.table.setItem(row, 0, it_file)
        for col_idx, key in enumerate(_META_COLUMN_KEYS, start=1):
            self.table.setItem(row, col_idx, QTableWidgetItem(meta.get(key, "")))
        it_target = QTableWidgetItem(self._format_target_cell_text(data))
        it_target.setFlags(it_target.flags() & ~Qt.ItemFlag.ItemIsEditable)
        self.table.setItem(row, 7, it_target)
        self.table.setItem(
            row,
            8,
            self._make_status_item(data.get("status", ""), data.get("status_error", ""), data.get("warnings")),
        )

    def _repopulate_table_from_files_data(self, selected_id=None, checked_ids=None):
        if not hasattr(self, "table"):
            return
        checked_set = {str(iid) for iid in (checked_ids or ())} if checked_ids else set()
        self._updating_table_items = True
        was_sorting = self.table.isSortingEnabled()
        self.table.setSortingEnabled(False)
        self.table.setUpdatesEnabled(False)
        try:
            self.table.setRowCount(len(self.files_data))
            sel_row = -1
            for row, (item_id, data) in enumerate(self.files_data.items()):
                data["item_id"] = item_id
                self._populate_table_row(row, item_id, data, checked=(str(item_id) in checked_set))
                if item_id == selected_id:
                    sel_row = row
            if sel_row >= 0:
                self.table.selectRow(sel_row)
            elif self.table.rowCount() > 0:
                self.table.selectRow(0)
        finally:
            self.table.setUpdatesEnabled(True)
            self.table.setSortingEnabled(was_sorting)
            self._updating_table_items = False
        self._refresh_duplicates_state()
        self.apply_table_filter()
        self.update_header_status()

    def _append_imported_entries_to_table(self, prepared):
        first_new_row = None
        self._updating_table_items = True
        was_sorting = self.table.isSortingEnabled()
        self.table.setSortingEnabled(False)
        self.table.setUpdatesEnabled(False)
        try:
            for item_id, entry in prepared:
                row = self.table.rowCount()
                self.table.insertRow(row)
                self._populate_table_row(row, item_id, entry)
                self.files_data[item_id] = entry
                if first_new_row is None:
                    first_new_row = row
        finally:
            self.table.setUpdatesEnabled(True)
            self.table.setSortingEnabled(was_sorting)
            self._updating_table_items = False
        return first_new_row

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

    def _row_item_ids(self, rows, *, sort_rows=True, deduplicate=True):
        if not rows or not hasattr(self, "table"):
            return []
        ordered_rows = (
            sorted(set(rows))
            if (sort_rows and deduplicate)
            else (sorted(rows) if sort_rows else (list(dict.fromkeys(rows)) if deduplicate else list(rows)))
        )
        item_ids = []
        for r in ordered_rows:
            it0 = self.table.item(r, 0)
            if not it0:
                continue
            item_id = it0.data(Qt.ItemDataRole.UserRole)
            if item_id is not None:
                item_ids.append(item_id)
        return item_ids

    def _refresh_row_status_cells(self, item_ids: Sequence[str]) -> None:
        if not item_ids or not hasattr(self, "table"):
            return
        self._updating_table_items = True
        try:
            for iid in item_ids:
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
                    it_target = QTableWidgetItem(self._format_target_cell_text(data))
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
            COVER_PREVIEW_SIZE[0],
            COVER_PREVIEW_SIZE[1],
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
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
            reader_tip = (
                self.get_reader_highlight_tooltip()
                if hasattr(self, "get_reader_highlight_tooltip")
                else tr("reader.tooltip_on_reader")
            )
            tooltip_parts.append(reader_tip)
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
                        reader_tip = (
                            self.get_reader_highlight_tooltip()
                            if hasattr(self, "get_reader_highlight_tooltip")
                            else tr("reader.tooltip_on_reader")
                        )
                        it_target.setToolTip(reader_tip)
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
        dup_ids = refresh_duplicates(self.files_data)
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
                        self.table.setItem(
                            r,
                            8,
                            self._make_status_item(
                                "", "", data.get("warnings"), data.get("is_duplicate", False), on_reader=on_r
                            ),
                        )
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
        self._sync_select_all_header_state()
        self._update_convert_selected_button()
        self._update_selection_action_bar(self._get_active_visible_rows())

    def _update_undo_redo_ui(self, *_args):
        stack = getattr(self, "undo_stack", None)
        if stack is None:
            return
        if hasattr(self, "btn_undo"):
            self.btn_undo.setEnabled(stack.canUndo())
            utxt = stack.undoText()
            self.btn_undo.setToolTip(f"{tr('converter.btn_undo')}: {utxt}" if utxt else tr("converter.btn_undo"))
        if hasattr(self, "btn_redo"):
            self.btn_redo.setEnabled(stack.canRedo())
            rtxt = stack.redoText()
            self.btn_redo.setToolTip(f"{tr('converter.btn_redo')}: {rtxt}" if rtxt else tr("converter.btn_redo"))

    def undo_last_action(self):
        if hasattr(self, "undo_stack") and self.undo_stack.canUndo():
            self.undo_stack.undo()

    def redo_last_action(self):
        if hasattr(self, "undo_stack") and self.undo_stack.canRedo():
            self.undo_stack.redo()

    def _apply_book_snapshots(self, pairs):
        if not hasattr(self, "table"):
            return
        row_by_id = self._rebuild_row_index()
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
                    for idx_c, key in enumerate(_META_COLUMN_KEYS, start=1):
                        cell = self.table.item(r, idx_c)
                        if cell is not None:
                            cell.setText(new_meta.get(key, ""))
                        else:
                            self.table.setItem(r, idx_c, QTableWidgetItem(new_meta.get(key, "")))
                    it_target = QTableWidgetItem(self._format_target_cell_text(data))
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
        checked_ids = set()
        for r in range(self.table.rowCount()):
            it0 = self.table.item(r, 0)
            if it0 is not None and it0.checkState() == Qt.CheckState.Checked:
                checked_ids.add(it0.data(Qt.ItemDataRole.UserRole))
        selected_set = set(selected_ids or [])
        existing_order = [iid for iid in ordered_ids if iid in self.files_data]
        remaining = [iid for iid in self.files_data.keys() if iid not in existing_order]
        final_order = existing_order + remaining

        self.files_data = {iid: self.files_data[iid] for iid in final_order}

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
                self._populate_table_row(row, iid, self.files_data[iid], checked=(iid in checked_ids))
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
        selected_rows = sorted(
            {idx.row() for idx in self.table.selectionModel().selectedRows() if not self.table.isRowHidden(idx.row())}
        )
        before_order = []
        for r in range(row_count):
            it0 = self.table.item(r, 0)
            if it0:
                before_order.append(it0.data(Qt.ItemDataRole.UserRole))
        if len(before_order) != row_count:
            return

        reordered = compute_reorder(before_order, visible_rows, selected_rows, delta)
        if reordered is None:
            return
        after_order, selected_ids = reordered
        self.undo_stack.push(
            ReorderBooksCommand(
                self,
                before_order,
                after_order,
                selected_ids=selected_ids,
                text=tr("converter.undo_move", count=len(selected_ids)),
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

    def on_table_double_click(self, item):
        if item is None or item.column() in (0, 7, 8):
            return
        self.table.editItem(item)

    def on_table_item_changed(self, item):
        if getattr(self, "_updating_table_items", False) or item is None:
            return
        row, col = item.row(), item.column()
        if col == 0:
            self._sync_selection_ui_after_check_change()
            return
        if col in (7, 8):
            return
        it0 = self.table.item(row, 0)
        if not it0:
            return
        item_id = it0.data(Qt.ItemDataRole.UserRole)
        data = self.files_data.get(item_id)
        if not data:
            return

        col_key = _ALL_COLUMN_KEYS[col]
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


__all__ = [
    "ContextMenuActionSpec",
    "QMenu",
    "QueueTableMenusMixin",
    "QueueTableViewMixin",
]
