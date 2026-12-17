"""Миксин выделения строк, панели действий, видимости колонок и контекстных меню таблицы очереди."""

from __future__ import annotations

import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QMenu, QWidget

from core.comic_converter import is_comic_convertible_format
from core.comic_importer import is_comic_book_data
from core.config import DEFAULT_OUTPUT_FORMAT, is_basic_ui_mode
from core.i18n import LOCALE, tr


def _resolve_qmenu():
    """Возвращает QMenu через фасад queue_table_view для совместимости с monkeypatch в тестах."""
    facade = sys.modules.get("ui.controllers.queue_table_view")
    if facade is not None and hasattr(facade, "QMenu"):
        return facade.QMenu
    return QMenu


@dataclass(frozen=True, slots=True)
class ContextMenuActionSpec:
    """Декларативное описание пункта контекстного меню таблицы очереди."""

    label: str = ""
    handler: Callable[[], None] | None = None
    submenu: tuple[ContextMenuActionSpec, ...] = ()
    separator: bool = False
    ai_role: str = ""


class QueueTableMenusMixin:
    """Выбор строк, чекбоксы, панель действий, колонки и контекстные меню таблицы очереди."""

    def _get_checked_visible_rows(self):
        if not hasattr(self, "table"):
            return []
        rows = []
        for r in range(self.table.rowCount()):
            if self.table.isRowHidden(r):
                continue
            it0 = self.table.item(r, 0)
            if it0 is not None and it0.checkState() == Qt.CheckState.Checked:
                rows.append(r)
        return rows

    def _get_active_visible_rows(self):
        checked = self._get_checked_visible_rows()
        if checked:
            return checked
        return self._get_selected_visible_rows()

    def _sync_select_all_header_state(self):
        if not hasattr(self, "table"):
            return
        header = self.table.horizontalHeader()
        if not hasattr(header, "set_check_state"):
            return
        visible_rows = [r for r in range(self.table.rowCount()) if not self.table.isRowHidden(r)]
        if not visible_rows:
            header.set_check_state(Qt.CheckState.Unchecked)
            return
        checked_cnt = sum(
            1
            for r in visible_rows
            if (it0 := self.table.item(r, 0)) is not None and it0.checkState() == Qt.CheckState.Checked
        )
        if checked_cnt <= 0:
            header.set_check_state(Qt.CheckState.Unchecked)
        elif checked_cnt >= len(visible_rows):
            header.set_check_state(Qt.CheckState.Checked)
        else:
            header.set_check_state(Qt.CheckState.PartiallyChecked)

    def _sync_selection_ui_after_check_change(self):
        self._sync_select_all_header_state()
        active_rows = self._get_active_visible_rows()
        self._update_convert_selected_button(len(active_rows))
        self._update_selection_action_bar(active_rows)
        self._update_cover_preview_for_rows(self._get_selected_visible_rows() or active_rows)

    def on_select_all_books_toggled(self, checked: bool):
        if not hasattr(self, "table"):
            return
        target_state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        self._updating_table_items = True
        try:
            for r in range(self.table.rowCount()):
                if self.table.isRowHidden(r):
                    continue
                it0 = self.table.item(r, 0)
                if it0 is not None:
                    it0.setCheckState(target_state)
        finally:
            self._updating_table_items = False
        if not checked:
            self.table.clearSelection()
        self._sync_selection_ui_after_check_change()

    def toggle_check_state_for_rows(self, rows):
        if not hasattr(self, "table") or not rows:
            return
        valid_rows = [r for r in sorted(set(rows)) if 0 <= r < self.table.rowCount() and not self.table.isRowHidden(r)]
        if not valid_rows:
            return
        any_unchecked = any(
            (it0 := self.table.item(r, 0)) is not None and it0.checkState() != Qt.CheckState.Checked
            for r in valid_rows
        )
        target_state = Qt.CheckState.Checked if any_unchecked else Qt.CheckState.Unchecked
        self._updating_table_items = True
        try:
            for r in valid_rows:
                it0 = self.table.item(r, 0)
                if it0 is not None:
                    it0.setCheckState(target_state)
        finally:
            self._updating_table_items = False
        self._sync_selection_ui_after_check_change()

    def _get_visible_and_selected_counts(self):
        if not hasattr(self, "table"):
            return 0, 0
        visible_count = sum(1 for r in range(self.table.rowCount()) if not self.table.isRowHidden(r))
        selected_count = len(self._get_active_visible_rows())
        return visible_count, selected_count

    def _update_convert_selected_button(self, selected_count=None):
        if hasattr(self, "update_convert_button_text"):
            self.update_convert_button_text()

    def _get_selected_visible_rows(self):
        if not hasattr(self, "table") or self.table.selectionModel() is None:
            return []
        return sorted(
            {idx.row() for idx in self.table.selectionModel().selectedRows() if not self.table.isRowHidden(idx.row())}
        )

    def _selection_has_comic(self, rows) -> bool:
        if not rows or not hasattr(self, "table") or not hasattr(self, "files_data"):
            return False
        for r in rows:
            it0 = self.table.item(r, 0)
            if not it0:
                continue
            item_id = it0.data(Qt.ItemDataRole.UserRole)
            data = self.files_data.get(item_id)
            if data and is_comic_book_data(data):
                return True
        return False

    def _selection_all_comics(self, rows) -> bool:
        if not rows or not hasattr(self, "table") or not hasattr(self, "files_data"):
            return False
        found = 0
        for r in rows:
            it0 = self.table.item(r, 0)
            if not it0:
                continue
            item_id = it0.data(Qt.ItemDataRole.UserRole)
            data = self.files_data.get(item_id)
            if not data or not is_comic_book_data(data):
                return False
            found += 1
        return found > 0

    def _selection_cbr_rows(self, rows) -> list[int]:
        if not rows or not hasattr(self, "table") or not hasattr(self, "files_data"):
            return []
        cbr_rows: list[int] = []
        for r in rows:
            it0 = self.table.item(r, 0)
            if not it0:
                continue
            item_id = it0.data(Qt.ItemDataRole.UserRole)
            data = self.files_data.get(item_id)
            if data and str(data.get("path") or "").lower().endswith(".cbr"):
                cbr_rows.append(r)
        return cbr_rows

    def _selection_readonly_comic_rows(self, rows) -> list[int]:
        if not rows or not hasattr(self, "table") or not hasattr(self, "files_data"):
            return []
        ro_rows: list[int] = []
        for r in rows:
            it0 = self.table.item(r, 0)
            if not it0:
                continue
            item_id = it0.data(Qt.ItemDataRole.UserRole)
            data = self.files_data.get(item_id)
            if data and str(data.get("path") or "").lower().endswith((".cbr", ".pdf")):
                ro_rows.append(r)
        return ro_rows

    def _selection_pdf_rows_by_mode(self, rows) -> tuple[list[int], list[int]]:
        if not rows or not hasattr(self, "table") or not hasattr(self, "files_data"):
            return [], []
        comic_pdf_rows: list[int] = []
        text_pdf_rows: list[int] = []
        for r in rows:
            it0 = self.table.item(r, 0)
            if not it0:
                continue
            item_id = it0.data(Qt.ItemDataRole.UserRole)
            data = self.files_data.get(item_id)
            if not data or not str(data.get("path") or "").lower().endswith(".pdf"):
                continue
            if is_comic_book_data(data):
                comic_pdf_rows.append(r)
            else:
                text_pdf_rows.append(r)
        return comic_pdf_rows, text_pdf_rows

    def _update_selection_action_bar(self, rows):
        bar = getattr(self, "selection_action_bar", None)
        if bar is None:
            return
        cnt = len(rows)
        bar.setVisible(cnt > 0)
        if cnt <= 0:
            return
        has_comic = self._selection_has_comic(rows)
        all_comics = self._selection_all_comics(rows)
        if hasattr(self, "lbl_sel_count"):
            self.lbl_sel_count.setText(tr("converter.sel_count", count=cnt))
        if hasattr(self, "btn_sel_edit"):
            self.btn_sel_edit.setText(tr("converter.sel_edit") if cnt == 1 else tr("converter.sel_batch_edit"))
            if hasattr(self.btn_sel_edit, "set_badge_count"):
                self.btn_sel_edit.set_badge_count(cnt if cnt > 1 else 0)
        if hasattr(self, "btn_sel_inspect"):
            is_single_comic = cnt == 1 and has_comic
            self.btn_sel_inspect.setVisible((not has_comic) or is_single_comic)
            if is_single_comic:
                self.btn_sel_inspect.setText(tr("converter.sel_comic_preview"))
            else:
                self.btn_sel_inspect.setText(tr("converter.sel_inspect") if cnt == 1 else tr("converter.sel_clean"))
            if hasattr(self.btn_sel_inspect, "set_badge_count"):
                self.btn_sel_inspect.set_badge_count(cnt if cnt > 1 else 0)
        if hasattr(self, "btn_sel_ai"):
            self.btn_sel_ai.setVisible(
                cnt == 1 and not has_comic and not is_basic_ui_mode(getattr(self, "app_settings", None))
            )
        if hasattr(self, "btn_sel_omnibus"):
            self.btn_sel_omnibus.setVisible(cnt >= 2 and (not has_comic or all_comics))
            if hasattr(self.btn_sel_omnibus, "set_badge_count"):
                self.btn_sel_omnibus.set_badge_count(cnt if cnt >= 2 else 0)

    def _on_sel_edit_clicked(self):
        rows = self._get_active_visible_rows()
        if not rows:
            return
        if len(rows) == 1:
            it0 = self.table.item(rows[0], 0)
            if it0:
                self.edit_book_row(rows[0], it0.data(Qt.ItemDataRole.UserRole))
        else:
            self.batch_edit_rows(rows)

    def _on_sel_inspect_clicked(self):
        rows = self._get_active_visible_rows()
        if not rows:
            return
        if len(rows) == 1:
            it0 = self.table.item(rows[0], 0)
            if it0:
                item_id = it0.data(Qt.ItemDataRole.UserRole)
                data = self.files_data.get(item_id) if hasattr(self, "files_data") else None
                if data and is_comic_book_data(data):
                    self.open_comic_preview_row(rows[0], item_id)
                else:
                    self.inspect_book_row(rows[0], item_id)
        else:
            self.clean_books_rows(rows, mode="review")

    def _configure_ai_menu_actions(self, menu, act_xray, act_audio):
        from core.ai.capabilities import get_llm_status, get_tts_status

        menu.setToolTipsVisible(True)
        lang = LOCALE.lang_code or "ru"
        llm_st = get_llm_status(self.app_settings, lang=lang)
        tts_st = get_tts_status(self.app_settings, lang=lang)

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
        rows = self._get_active_visible_rows()
        if len(rows) != 1:
            return
        it0 = self.table.item(rows[0], 0)
        if not it0:
            return
        item_id = it0.data(Qt.ItemDataRole.UserRole)
        specs = (
            ContextMenuActionSpec(
                tr("converter.ctx_xray_wordwise"),
                lambda r=rows[0], iid=item_id: self.open_xray_dialog_row(r, iid),
                ai_role="xray",
            ),
            ContextMenuActionSpec(
                tr("converter.ctx_export_audiobook"),
                lambda r=rows[0], iid=item_id: self.open_audiobook_dialog_row(r, iid),
                ai_role="audiobook",
            ),
        )
        btn = getattr(self, "btn_sel_ai", None)
        anchor = btn.mapToGlobal(btn.rect().topLeft()) if btn is not None else self.mapToGlobal(self.rect().center())
        self._exec_declarative_menu(specs, anchor)

    def _on_sel_omnibus_clicked(self):
        rows = self._get_active_visible_rows()
        if len(rows) >= 2:
            self.merge_omnibus_rows(rows)

    def _on_sel_more_menu(self):
        rows = self._get_active_visible_rows()
        if not rows:
            return
        cnt = len(rows)
        has_comic = self._selection_has_comic(rows)
        specs: list[ContextMenuActionSpec] = []
        if cnt == 1 and not has_comic:
            specs.append(
                ContextMenuActionSpec(
                    tr("converter.ctx_clean_menu"),
                    submenu=(
                        ContextMenuActionSpec(
                            tr("converter.ctx_clean_review"),
                            lambda r=rows: self.clean_books_rows(r, mode="review"),
                        ),
                        ContextMenuActionSpec(
                            tr("converter.ctx_clean_all"),
                            lambda r=rows: self.clean_books_rows(r, mode="all"),
                        ),
                        ContextMenuActionSpec(
                            tr("converter.ctx_clean_high"),
                            lambda r=rows: self.clean_books_rows(r, mode="high"),
                        ),
                    ),
                )
            )
            specs.append(ContextMenuActionSpec(separator=True))

        added_meta_ops = False
        if self._rows_can_reload_meta_from_file(rows):
            specs.append(
                ContextMenuActionSpec(
                    tr("converter.ctx_reload_meta_from_file")
                    if cnt == 1
                    else tr("converter.ctx_reload_meta_from_file_multi", count=cnt),
                    lambda r=rows: self.reload_metadata_from_file_rows(r),
                )
            )
            added_meta_ops = True
        if self._rows_can_apply_library_meta(rows):
            specs.append(
                ContextMenuActionSpec(
                    tr("converter.ctx_apply_library_meta")
                    if cnt == 1
                    else tr("converter.ctx_apply_library_meta_multi", count=cnt),
                    lambda r=rows: self.apply_library_metadata_rows(r),
                )
            )
            added_meta_ops = True
        if added_meta_ops:
            specs.append(ContextMenuActionSpec(separator=True))

        cbr_rows = self._selection_cbr_rows(rows)
        ro_comic_rows = self._selection_readonly_comic_rows(rows)
        if len(ro_comic_rows) < cnt:
            specs.append(
                ContextMenuActionSpec(
                    tr("converter.ctx_save_source")
                    if cnt == 1
                    else tr("converter.ctx_save_source_multi", count=cnt),
                    lambda r=rows: self.save_rows_to_source(r),
                )
            )
        if cbr_rows:
            specs.append(
                ContextMenuActionSpec(
                    tr("converter.ctx_cbr_to_cbz")
                    if len(cbr_rows) == 1
                    else tr("converter.ctx_cbr_to_cbz_multi", count=len(cbr_rows)),
                    lambda r=cbr_rows: self.convert_cbr_rows_to_cbz(r),
                )
            )
        comic_pdf_rows, text_pdf_rows = self._selection_pdf_rows_by_mode(rows)
        if comic_pdf_rows:
            specs.append(
                ContextMenuActionSpec(
                    tr("converter.ctx_pdf_reimport_as_text")
                    if len(comic_pdf_rows) == 1
                    else tr("converter.ctx_pdf_reimport_as_text_multi", count=len(comic_pdf_rows)),
                    lambda r=comic_pdf_rows: self.reimport_pdf_rows_as_mode(r, "text"),
                )
            )
        if text_pdf_rows:
            specs.append(
                ContextMenuActionSpec(
                    tr("converter.ctx_pdf_reimport_as_comic")
                    if len(text_pdf_rows) == 1
                    else tr("converter.ctx_pdf_reimport_as_comic_multi", count=len(text_pdf_rows)),
                    lambda r=text_pdf_rows: self.reimport_pdf_rows_as_mode(r, "comic"),
                )
            )
        if not has_comic:
            specs.append(ContextMenuActionSpec(tr("converter.ctx_organize_fb2"), lambda r=rows: self.organize_fb2_rows(r)))
        specs.append(
            ContextMenuActionSpec(
                tr("converter.ctx_autonumber_series", count=cnt),
                lambda r=rows: self.autonumber_series_rows(r),
            )
        )
        if not has_comic and not is_basic_ui_mode(getattr(self, "app_settings", None)):
            specs.extend(
                (
                    ContextMenuActionSpec(separator=True),
                    ContextMenuActionSpec(tr("converter.ctx_debug_convert"), lambda: self.convert_selected(debug=True)),
                )
            )
        btn = getattr(self, "btn_sel_more", None)
        anchor = btn.mapToGlobal(btn.rect().topLeft()) if btn is not None else self.mapToGlobal(self.rect().center())
        self._exec_declarative_menu(specs, anchor)

    def _on_sel_remove_clicked(self):
        rows = self._get_active_visible_rows()
        if rows:
            self.remove_book_rows(rows)

    def _update_cover_preview_for_rows(self, rows):
        if not rows:
            self.btn_replace_cover.setEnabled(False)
            self.btn_reset_cover.setEnabled(False)
            if hasattr(self, "btn_lookup_online"):
                self.btn_lookup_online.setEnabled(False)
            if hasattr(self, "btn_cover_studio"):
                self.btn_cover_studio.setEnabled(False)
            self.render_cover_preview(None)
            return
        it0 = self.table.item(rows[0], 0)
        if not it0:
            return
        item_id = it0.data(Qt.ItemDataRole.UserRole)
        data = self.files_data.get(item_id)
        if data:
            self.btn_replace_cover.setEnabled(True)
            self.btn_reset_cover.setEnabled(data.get("cover_modified", False))
            if hasattr(self, "btn_lookup_online"):
                self.btn_lookup_online.setEnabled(True)
            if hasattr(self, "btn_cover_studio"):
                self.btn_cover_studio.setEnabled(True)
            self.render_cover_preview(data.get("cover_bytes"), data.get("cover_modified", False))

    def on_table_selection_changed(self):
        selected_rows = self._get_selected_visible_rows()
        active_rows = self._get_active_visible_rows()
        self._update_convert_selected_button(len(active_rows))
        self._update_selection_action_bar(active_rows)
        self._update_cover_preview_for_rows(selected_rows or active_rows)

    def set_converter_hidden_columns(self, hidden_keys, *, save=True):
        """Применяет список скрытых колонок к таблице Конвертера и сохраняет в settings.json."""
        from ui.pages.converter_page import CONVERTER_COLUMN_KEYS

        valid_keys = set(CONVERTER_COLUMN_KEYS)
        cleaned = [str(k) for k in (hidden_keys or []) if str(k) in valid_keys]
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

        menu_cls = _resolve_qmenu()
        menu = menu_cls(self)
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

        try:
            chosen = menu.exec(header.mapToGlobal(pos))
        finally:
            if hasattr(menu, "deleteLater"):
                try:
                    menu.deleteLater()
                except RuntimeError:
                    pass
        if chosen is None:
            return
        if act_show_all is not None and chosen == act_show_all:
            self.set_converter_hidden_columns([])
            return
        toggled_key = col_actions.get(chosen)
        if not toggled_key:
            return
        cur_hidden = {key for idx, key in enumerate(CONVERTER_COLUMN_KEYS) if self.table.isColumnHidden(idx)}
        if toggled_key in cur_hidden:
            cur_hidden.discard(toggled_key)
        elif visible_count > 1:
            cur_hidden.add(toggled_key)
        self.set_converter_hidden_columns(cur_hidden)

    def _build_table_context_menu_spec(
        self,
        rows: list[int],
        primary_row: int,
        primary_id: str | None,
    ) -> list[ContextMenuActionSpec]:
        """Строит единую декларативную спецификацию контекстного меню для 1 и N строк."""
        cnt = len(rows)
        is_single = cnt == 1
        target_rows = [primary_row] if is_single else list(rows)
        has_comic = self._selection_has_comic(target_rows)
        basic_mode = is_basic_ui_mode(getattr(self, "app_settings", None))
        out_fmt = (getattr(self, "app_settings", None) or {}).get("output_format", DEFAULT_OUTPUT_FORMAT)
        can_convert = (not has_comic) or is_comic_convertible_format(out_fmt)
        specs: list[ContextMenuActionSpec] = []
        if can_convert:
            specs.append(
                ContextMenuActionSpec(
                    tr("converter.ctx_convert_selected")
                    if is_single
                    else tr("converter.ctx_convert_selected_multi", count=cnt),
                    self.convert_selected,
                )
            )
        cbr_rows = self._selection_cbr_rows(target_rows)
        if cbr_rows:
            specs.append(
                ContextMenuActionSpec(
                    tr("converter.ctx_cbr_to_cbz")
                    if len(cbr_rows) == 1
                    else tr("converter.ctx_cbr_to_cbz_multi", count=len(cbr_rows)),
                    lambda r=cbr_rows: self.convert_cbr_rows_to_cbz(r),
                )
            )
        comic_pdf_rows, text_pdf_rows = self._selection_pdf_rows_by_mode(target_rows)
        if comic_pdf_rows:
            specs.append(
                ContextMenuActionSpec(
                    tr("converter.ctx_pdf_reimport_as_text")
                    if len(comic_pdf_rows) == 1
                    else tr("converter.ctx_pdf_reimport_as_text_multi", count=len(comic_pdf_rows)),
                    lambda r=comic_pdf_rows: self.reimport_pdf_rows_as_mode(r, "text"),
                )
            )
        if text_pdf_rows:
            specs.append(
                ContextMenuActionSpec(
                    tr("converter.ctx_pdf_reimport_as_comic")
                    if len(text_pdf_rows) == 1
                    else tr("converter.ctx_pdf_reimport_as_comic_multi", count=len(text_pdf_rows)),
                    lambda r=text_pdf_rows: self.reimport_pdf_rows_as_mode(r, "comic"),
                )
            )
        if is_single and has_comic and primary_id is not None:
            specs.append(
                ContextMenuActionSpec(
                    tr("converter.ctx_comic_preview"),
                    lambda r=primary_row, iid=primary_id: self.open_comic_preview_row(r, iid),
                )
            )
        if not has_comic:
            if not basic_mode:
                specs.append(
                    ContextMenuActionSpec(tr("converter.ctx_debug_convert"), lambda: self.convert_selected(debug=True))
                )
            if is_single and primary_id is not None:
                specs.append(
                    ContextMenuActionSpec(
                        tr("converter.ctx_inspect"),
                        lambda r=primary_row, iid=primary_id: self.inspect_book_row(r, iid),
                    )
                )
            specs.extend(
                (
                    ContextMenuActionSpec(
                        tr("converter.ctx_clean_menu")
                        if is_single
                        else tr("converter.ctx_clean_menu_multi", count=cnt),
                        submenu=(
                            ContextMenuActionSpec(
                                tr("converter.ctx_clean_review"),
                                lambda r=target_rows: self.clean_books_rows(r, mode="review"),
                            ),
                            ContextMenuActionSpec(
                                tr("converter.ctx_clean_all"),
                                lambda r=target_rows: self.clean_books_rows(r, mode="all"),
                            ),
                            ContextMenuActionSpec(
                                tr("converter.ctx_clean_high"),
                                lambda r=target_rows: self.clean_books_rows(r, mode="high"),
                            ),
                        ),
                    ),
                    ContextMenuActionSpec(separator=True),
                )
            )
        specs.append(
            ContextMenuActionSpec(
                tr("converter.ctx_edit") if is_single else tr("converter.ctx_batch_edit", count=cnt),
                (lambda r=primary_row, iid=primary_id: self.edit_book_row(r, iid))
                if is_single
                else (lambda r=target_rows: self.batch_edit_rows(r)),
            )
        )
        if is_single and primary_id is not None:
            specs.append(
                ContextMenuActionSpec(
                    tr("converter.ctx_lookup_metadata"),
                    lambda r=primary_row, iid=primary_id: self.lookup_book_metadata_row(r, iid),
                )
            )
        if self._rows_can_reload_meta_from_file(target_rows):
            specs.append(
                ContextMenuActionSpec(
                    tr("converter.ctx_reload_meta_from_file")
                    if is_single
                    else tr("converter.ctx_reload_meta_from_file_multi", count=cnt),
                    lambda r=target_rows: self.reload_metadata_from_file_rows(r),
                )
            )
        if self._rows_can_apply_library_meta(target_rows):
            specs.append(
                ContextMenuActionSpec(
                    tr("converter.ctx_apply_library_meta")
                    if is_single
                    else tr("converter.ctx_apply_library_meta_multi", count=cnt),
                    lambda r=target_rows: self.apply_library_metadata_rows(r),
                )
            )
        specs.append(
            ContextMenuActionSpec(
                tr("converter.ctx_cover_studio")
                if is_single
                else tr("converter.ctx_cover_studio_multi", count=cnt),
                lambda r=target_rows: self.open_cover_studio_rows(r),
            )
        )
        if is_single and primary_id is not None and not has_comic and not basic_mode:
            specs.extend(
                (
                    ContextMenuActionSpec(
                        tr("converter.ctx_xray_wordwise"),
                        lambda r=primary_row, iid=primary_id: self.open_xray_dialog_row(r, iid),
                        ai_role="xray",
                    ),
                    ContextMenuActionSpec(
                        tr("converter.ctx_export_audiobook"),
                        lambda r=primary_row, iid=primary_id: self.open_audiobook_dialog_row(r, iid),
                        ai_role="audiobook",
                    ),
                )
            )
        ro_comic_rows = self._selection_readonly_comic_rows(target_rows)
        if len(ro_comic_rows) < cnt:
            specs.append(
                ContextMenuActionSpec(
                    tr("converter.ctx_save_source")
                    if is_single
                    else tr("converter.ctx_save_source_multi", count=cnt),
                    lambda r=target_rows: self.save_rows_to_source(r),
                )
            )
        if not has_comic:
            specs.append(
                ContextMenuActionSpec(
                    tr("converter.ctx_organize_fb2"),
                    lambda r=target_rows: self.organize_fb2_rows(r),
                )
            )
        if not is_single and (not has_comic or self._selection_all_comics(target_rows)):
            specs.append(
                ContextMenuActionSpec(
                    tr("converter.ctx_merge_omnibus", count=cnt),
                    lambda r=target_rows: self.merge_omnibus_rows(r),
                )
            )
        specs.extend(
            (
                ContextMenuActionSpec(
                    tr("converter.ctx_autonumber_series", count=cnt),
                    lambda r=target_rows: self.autonumber_series_rows(r),
                ),
                ContextMenuActionSpec(tr("converter.ctx_move_up"), lambda: self.move_selected_rows(-1)),
                ContextMenuActionSpec(tr("converter.ctx_move_down"), lambda: self.move_selected_rows(1)),
                ContextMenuActionSpec(separator=True),
                ContextMenuActionSpec(
                    tr("converter.ctx_delete")
                    if is_single
                    else tr("converter.ctx_delete_selected", count=cnt),
                    lambda r=target_rows: self.remove_book_rows(r),
                ),
            )
        )
        return specs

    def _exec_declarative_menu(self, specs: Sequence[ContextMenuActionSpec], global_pos):
        parent = self if isinstance(self, QWidget) else None
        menu_cls = _resolve_qmenu()
        menu = menu_cls(parent)
        handlers: dict[object, Callable[[], None]] = {}
        ai_actions: dict[str, object] = {}

        def _populate(target_menu: QMenu, items: Sequence[ContextMenuActionSpec]) -> None:
            for spec in items:
                if spec.separator:
                    target_menu.addSeparator()
                elif spec.submenu:
                    sub = target_menu.addMenu(spec.label)
                    _populate(sub, spec.submenu)
                else:
                    act = target_menu.addAction(spec.label)
                    if spec.handler is not None:
                        handlers[act] = spec.handler
                    if spec.ai_role:
                        ai_actions[spec.ai_role] = act

        _populate(menu, specs)
        if "xray" in ai_actions and "audiobook" in ai_actions:
            self._configure_ai_menu_actions(menu, ai_actions["xray"], ai_actions["audiobook"])

        try:
            chosen = menu.exec(global_pos)
        finally:
            if hasattr(menu, "deleteLater"):
                try:
                    menu.deleteLater()
                except RuntimeError:
                    pass
        if chosen is not None and chosen in handlers:
            handlers[chosen]()
        return chosen

    def on_table_context_menu(self, pos):
        index = self.table.indexAt(pos)
        if not index.isValid():
            return
        row = index.row()
        selected_rows = self._get_active_visible_rows()
        if row not in selected_rows:
            self.table.selectRow(row)
            selected_rows = [row]

        primary_id = None
        if len(selected_rows) == 1:
            it0 = self.table.item(row, 0)
            if not it0:
                return
            primary_id = it0.data(Qt.ItemDataRole.UserRole)

        specs = self._build_table_context_menu_spec(selected_rows, row, primary_id)
        self._exec_declarative_menu(specs, self.table.viewport().mapToGlobal(pos))
