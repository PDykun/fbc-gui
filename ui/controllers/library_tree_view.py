"""Миксин представления дерева книг, левого списка, карточки трекера и контекстного меню библиотеки."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QAction, QColor, QFont, QPixmap
from PyQt6.QtWidgets import QListWidgetItem, QMenu, QTreeWidgetItem, QWidget

from core.i18n import tr
from core.library_models import TrackerFilter
from core.library_services import (
    build_book_details_html,
    build_book_tree_model,
    build_shelf_membership_list,
    filter_and_sort_genres,
)
from core.logger import get_logger
from core.user_state import make_book_key
from ui.dialogs.library_dialogs import make_color_dot_icon
from ui.pages import PAGE_LIBRARY_INDEX

logger = get_logger("app")

_ROLE_KIND = Qt.ItemDataRole.UserRole + 1
_ROLE_BOOK = Qt.ItemDataRole.UserRole + 2
_ROLE_ENTITY = Qt.ItemDataRole.UserRole + 3
_ROLE_RAW_TITLE = Qt.ItemDataRole.UserRole + 4
_ROLE_RAW_SERIES = Qt.ItemDataRole.UserRole + 5
_ROLE_SERIES_BOOKS = Qt.ItemDataRole.UserRole + 6


@dataclass(frozen=True, slots=True)
class LibraryMenuActionSpec:
    """Декларативное описание пункта контекстного меню дерева книг и полок."""

    label: str = ""
    handler: Callable[[], None] | None = None
    submenu: tuple[LibraryMenuActionSpec, ...] = ()
    separator: bool = False
    checkable: bool = False
    checked: bool = False
    icon_color: str = ""


class LibraryTreeViewMixin:
    """Рендеринг QTreeWidget, левого списка, чекбоксов, подсветки, карточки трекера и меню библиотеки."""

    def _get_tracker_status_colors(self) -> dict[str, QColor]:
        tokens = getattr(self, "_current_theme_tokens", None) or {}
        is_dark = getattr(self, "_current_eff_mode", "dark") == "dark"
        text_sec = QColor(tokens.get("text_secondary") or ("#9AA2B1" if is_dark else "#5B6270"))
        dropped = QColor(text_sec)
        dropped.setAlpha(175)
        return {
            "read": text_sec,
            "reading": QColor(tokens.get("accent") or ("#5E9BFF" if is_dark else "#2B6BE6")),
            "want": QColor(tokens.get("status_warn") or ("#E5B567" if is_dark else "#B27316")),
            "dropped": dropped,
        }

    def _clear_library_views(self) -> None:
        self._lib_loaded_inpx_path = None
        if hasattr(self, "lib_entity_list"):
            self.lib_entity_list.clear()
        self._clear_library_book_tree()
        self._clear_library_details()
        if hasattr(self, "lbl_lib_results_info"):
            self.lbl_lib_results_info.setText("")

    def _clear_library_book_tree(self) -> None:
        self._lib_updating_tree = True
        try:
            if hasattr(self, "lib_book_tree"):
                self.lib_book_tree.clear()
        finally:
            self._lib_updating_tree = False
        self.on_library_selection_changed()

    def _clear_library_details(self) -> None:
        if hasattr(self, "flush_library_card_note_save"):
            self.flush_library_card_note_save()
        self._lib_current_book = None
        self._lib_preview_req_id = getattr(self, "_lib_preview_req_id", 0) + 1
        self._sync_library_card_tracker(None)
        if hasattr(self, "lib_book_details"):
            self.lib_book_details.clear()
        if hasattr(self, "lib_book_cover"):
            self.lib_book_cover.setPixmap(QPixmap())
            self.lib_book_cover.setText(tr("library.cover_placeholder"))

    def _get_library_tracker_filters(self) -> tuple[str, int | None]:
        st = self.lib_status_filter_combo.currentData() if hasattr(self, "lib_status_filter_combo") else "all"
        sh = self.lib_shelf_filter_combo.currentData() if hasattr(self, "lib_shelf_filter_combo") else None
        return (st or "all"), sh

    def _refresh_library_shelves_filter(self) -> None:
        has_local_combo = hasattr(self, "lib_shelf_filter_combo")
        online_combo = getattr(self, "online_lib_shelf_filter", None)
        if not has_local_combo and online_combo is None:
            return
        try:
            shelves = self._get_user_state_store().list_shelves()
        except Exception as e:
            logger.warning("Не удалось загрузить список полок: %s", e)
            shelves = []
        has_shelves = len(shelves) > 0
        if has_local_combo:
            cur_id = self.lib_shelf_filter_combo.currentData()
            self.lib_shelf_filter_combo.blockSignals(True)
            try:
                self.lib_shelf_filter_combo.clear()
                self.lib_shelf_filter_combo.addItem(tr("library.filter_shelf_all"), None)
                for sh in shelves:
                    self.lib_shelf_filter_combo.addItem(make_color_dot_icon(sh.color_hex), sh.name, sh.id)
                idx = self.lib_shelf_filter_combo.findData(cur_id)
                self.lib_shelf_filter_combo.setCurrentIndex(idx if idx >= 0 else 0)
                self.lib_shelf_filter_combo.setVisible(has_shelves)
                if hasattr(self, "lbl_lib_shelf_filter"):
                    self.lbl_lib_shelf_filter.setVisible(has_shelves)
            finally:
                self.lib_shelf_filter_combo.blockSignals(False)
        if online_combo is not None:
            cur_oid = online_combo.currentData()
            online_combo.blockSignals(True)
            try:
                online_combo.clear()
                online_combo.addItem(tr("library.filter_shelf_all"), None)
                for sh in shelves:
                    online_combo.addItem(make_color_dot_icon(sh.color_hex), sh.name, sh.id)
                oidx = online_combo.findData(cur_oid)
                online_combo.setCurrentIndex(oidx if oidx >= 0 else 0)
                online_combo.setVisible(has_shelves)
            finally:
                online_combo.blockSignals(False)

    def _apply_library_left_rows(self, mode: str, rows: Sequence[Mapping[str, Any]], filter_txt: str) -> None:
        if not hasattr(self, "lib_entity_list"):
            return
        self.lib_entity_list.blockSignals(True)
        try:
            self.lib_entity_list.clear()
            if mode == "authors":
                for row in rows:
                    it = QListWidgetItem(f"{row['name']} ({row['count']})")
                    it.setData(_ROLE_ENTITY, ("author", row["id"], row["name"]))
                    self.lib_entity_list.addItem(it)
            elif mode == "series":
                for row in rows:
                    it = QListWidgetItem(f"{row['name']} ({row['count']})")
                    it.setData(_ROLE_ENTITY, ("series", row["name"], row["name"]))
                    self.lib_entity_list.addItem(it)
            elif mode == "genres":
                for label, code, cnt in filter_and_sort_genres(rows, filter_txt, tr):
                    it = QListWidgetItem(f"{label} ({cnt})")
                    it.setData(_ROLE_ENTITY, ("genre", code, label))
                    self.lib_entity_list.addItem(it)
            elif mode == "compilations":
                for row in rows:
                    it = QListWidgetItem(f"{row['title']} ({row['count']})")
                    it.setData(_ROLE_ENTITY, ("compilation", row["id"], row["title"]))
                    self.lib_entity_list.addItem(it)
        finally:
            self.lib_entity_list.blockSignals(False)

        if self.lib_entity_list.count() > 0:
            self.lib_entity_list.setCurrentRow(0)
        else:
            self._clear_library_book_tree()
            self._clear_library_details()
            if hasattr(self, "lbl_lib_results_info"):
                self.lbl_lib_results_info.setText(tr("library.results_count", total=0))

    # --- Дерево книг (Автор -> Серия -> Книги) ---

    def _populate_library_book_tree(
        self,
        books: Sequence[Mapping[str, Any]],
        *,
        total: int | None = None,
        truncated: bool = False,
        _from_filter: bool = False,
    ) -> None:
        if not hasattr(self, "lib_book_tree"):
            return
        if not _from_filter:
            self._lib_current_raw_books = list(books or [])
            self._lib_current_total = len(self._lib_current_raw_books) if total is None else int(total)
            self._lib_current_truncated = bool(truncated)

        status_flt, shelf_flt = self._get_library_tracker_filters()
        tracker_filter = TrackerFilter(status=status_flt, shelf_id=shelf_flt)
        store = self._get_user_state_store() if hasattr(self, "_get_user_state_store") else None

        vm = build_book_tree_model(
            books or [],
            user_state=store,
            tracker_filter=tracker_filter,
            tr_fn=tr,
            total=total,
            truncated=truncated,
        )

        prev_checked_ids = (
            {bk.get("id") for bk in self._collect_checked_books() if bk.get("id") is not None}
            if _from_filter
            else set()
        )
        reader_color = (
            self._get_reader_highlight_color() if hasattr(self, "_get_reader_highlight_color") else None
        )
        reader_tip = (
            self.get_reader_highlight_tooltip()
            if hasattr(self, "get_reader_highlight_tooltip")
            else tr("reader.tooltip_on_reader")
        )
        status_colors = self._get_tracker_status_colors()
        status_glyphs = {
            "read": "✔",
            "reading": "◉",
            "want": "★",
            "dropped": "⊘",
        }
        status_labels = {
            "read": tr("library.status_read"),
            "reading": tr("library.status_reading"),
            "want": tr("library.status_want"),
            "dropped": tr("library.status_dropped"),
        }
        has_on_reader_check = hasattr(self, "is_library_book_on_reader")
        col_count = self.lib_book_tree.columnCount()

        self._lib_updating_tree = True
        first_book_item: QTreeWidgetItem | None = None
        checked_book_items: list[QTreeWidgetItem] = []
        self.lib_book_tree.setUpdatesEnabled(False)
        try:
            self.lib_book_tree.clear()
            bold_font = QFont()
            bold_font.setBold(True)

            for author_node in vm.authors:
                a_item = QTreeWidgetItem(self.lib_book_tree)
                a_item.setText(0, author_node.name)
                a_item.setFont(0, bold_font)
                a_item.setFlags(a_item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                a_item.setCheckState(0, Qt.CheckState.Unchecked)
                a_item.setData(0, _ROLE_KIND, "author")

                for series_node in author_node.series:
                    parent_node = a_item
                    if series_node.name:
                        s_item = QTreeWidgetItem(a_item)
                        prog = series_node.progress
                        if prog.marked_count > 0:
                            s_item.setText(0, f"{series_node.name}  [{prog.read_count} / {prog.total_count}]")
                            s_item.setToolTip(
                                0,
                                tr("library.tooltip_series_progress", read=prog.read_count, total=prog.total_count),
                            )
                        else:
                            s_item.setText(0, series_node.name)
                        s_item.setFont(0, bold_font)
                        s_item.setFlags(s_item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                        s_item.setCheckState(0, Qt.CheckState.Unchecked)
                        s_item.setData(0, _ROLE_KIND, "series")
                        if series_node.all_series_books:
                            s_item.setData(0, _ROLE_BOOK, series_node.all_series_books[0])
                        s_item.setData(0, _ROLE_RAW_SERIES, series_node.name)
                        s_item.setData(0, _ROLE_SERIES_BOOKS, list(series_node.all_series_books))
                        parent_node = s_item

                    for b_node in series_node.books:
                        b_item = QTreeWidgetItem(parent_node)
                        b_item.setData(0, _ROLE_RAW_TITLE, b_node.raw_title)
                        on_r = bool(b_node.book) and has_on_reader_check and self.is_library_book_on_reader(b_node.book)
                        prefixes: list[str] = []
                        tips: list[str] = []
                        if on_r:
                            prefixes.append("✓")
                            tips.append(reader_tip)
                        if b_node.status:
                            glyph = status_glyphs.get(b_node.status, "")
                            if b_node.status == "reading" and b_node.progress_pct > 0:
                                prefixes.append(f"{glyph} {b_node.progress_pct}%")
                                tips.append(
                                    f"{status_labels.get(b_node.status, b_node.status)} ({b_node.progress_pct}%)"
                                )
                            elif glyph:
                                prefixes.append(glyph)
                                tips.append(status_labels.get(b_node.status, b_node.status))

                        display_title = f"{' '.join(prefixes)} {b_node.raw_title}" if prefixes else b_node.raw_title
                        b_item.setText(0, display_title)
                        if tips:
                            b_item.setToolTip(0, "  •  ".join(tips))
                        b_item.setText(1, b_node.serno)
                        b_item.setText(2, b_node.size_label)
                        b_item.setText(3, b_node.rating_stars)
                        b_item.setText(4, b_node.date_str)
                        b_item.setText(5, b_node.genres_label)
                        b_item.setFlags(b_item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                        is_checked = bool(prev_checked_ids) and (b_node.book.get("id") in prev_checked_ids)
                        b_item.setCheckState(
                            0,
                            Qt.CheckState.Checked if is_checked else Qt.CheckState.Unchecked,
                        )
                        b_item.setData(0, _ROLE_KIND, "book")
                        b_item.setData(0, _ROLE_BOOK, b_node.book)

                        if on_r and not b_node.status:
                            if reader_color is not None:
                                b_item.setForeground(0, reader_color)
                        elif b_node.status:
                            st_col = status_colors.get(b_node.status)
                            if on_r and reader_color is not None and b_node.status != "read":
                                b_item.setForeground(0, reader_color)
                            elif st_col is not None:
                                b_item.setForeground(0, st_col)
                            if b_node.status == "read" and st_col is not None:
                                for col in range(1, col_count):
                                    b_item.setForeground(col, st_col)

                        if is_checked:
                            checked_book_items.append(b_item)
                        if first_book_item is None:
                            first_book_item = b_item

            for it in checked_book_items:
                self._update_parent_check_state(it)
            self.lib_book_tree.expandAll()
        finally:
            self.lib_book_tree.setUpdatesEnabled(True)
            self._lib_updating_tree = False

        if hasattr(self, "lbl_lib_results_info"):
            if vm.truncated:
                self.lbl_lib_results_info.setText(
                    tr("library.results_truncated", shown=vm.shown_count, total=vm.total_count)
                )
            else:
                self.lbl_lib_results_info.setText(tr("library.results_count", total=vm.total_count))

        if first_book_item is not None:
            self.lib_book_tree.setCurrentItem(first_book_item)
        else:
            self._clear_library_details()
        self.on_library_selection_changed()

    def _refresh_library_reader_highlights(self) -> None:
        if not hasattr(self, "lib_book_tree"):
            return
        self._lib_updating_tree = True
        try:
            reader_color = (
                self._get_reader_highlight_color() if hasattr(self, "_get_reader_highlight_color") else None
            )
            reader_tip = (
                self.get_reader_highlight_tooltip()
                if hasattr(self, "get_reader_highlight_tooltip")
                else tr("reader.tooltip_on_reader")
            )
            status_colors = self._get_tracker_status_colors()
            try:
                store = self._get_user_state_store() if hasattr(self, "_get_user_state_store") else None
            except Exception as e:
                logger.debug("Не удалось открыть user_state_store для подсветки: %s", e)
                store = None

            status_glyphs = {
                "read": "✔",
                "reading": "◉",
                "want": "★",
                "dropped": "⊘",
            }
            status_labels = {
                "read": tr("library.status_read"),
                "reading": tr("library.status_reading"),
                "want": tr("library.status_want"),
                "dropped": tr("library.status_dropped"),
            }

            def _walk(node: QTreeWidgetItem) -> None:
                kind = node.data(0, _ROLE_KIND)
                if kind == "series":
                    raw_series = node.data(0, _ROLE_RAW_SERIES)
                    if raw_series is None:
                        raw_series = node.text(0)
                        node.setData(0, _ROLE_RAW_SERIES, raw_series)
                    s_books = node.data(0, _ROLE_SERIES_BOOKS) or []
                    if store is not None and s_books:
                        read_cnt, marked_cnt, total_cnt = store.compute_series_progress(s_books)
                        if marked_cnt > 0:
                            node.setText(0, f"{raw_series}  [{read_cnt} / {total_cnt}]")
                            node.setToolTip(
                                0, tr("library.tooltip_series_progress", read=read_cnt, total=total_cnt)
                            )
                        else:
                            node.setText(0, raw_series)
                            node.setToolTip(0, "")
                    else:
                        node.setText(0, raw_series)
                        node.setToolTip(0, "")
                elif kind == "book":
                    bk = node.data(0, _ROLE_BOOK)
                    raw_title = node.data(0, _ROLE_RAW_TITLE)
                    if raw_title is None:
                        raw_title = node.text(0)
                        node.setData(0, _ROLE_RAW_TITLE, raw_title)
                    on_r = (
                        bool(bk)
                        and hasattr(self, "is_library_book_on_reader")
                        and self.is_library_book_on_reader(bk)
                    )
                    item = store.get_item(book_row=bk) if (store is not None and bk) else None

                    prefixes: list[str] = []
                    tips: list[str] = []
                    if on_r:
                        prefixes.append("✓")
                        tips.append(reader_tip)
                    if item is not None:
                        glyph = status_glyphs.get(item.status, "")
                        if item.status == "reading" and item.progress_pct > 0:
                            prefixes.append(f"{glyph} {item.progress_pct}%")
                            tips.append(f"{status_labels.get(item.status, item.status)} ({item.progress_pct}%)")
                        elif glyph:
                            prefixes.append(glyph)
                            tips.append(status_labels.get(item.status, item.status))

                    display_title = f"{' '.join(prefixes)} {raw_title}" if prefixes else raw_title
                    node.setText(0, display_title)
                    node.setToolTip(0, "  •  ".join(tips))

                    if on_r and item is None:
                        if reader_color is not None:
                            node.setForeground(0, reader_color)
                        for col in range(1, self.lib_book_tree.columnCount()):
                            node.setData(col, Qt.ItemDataRole.ForegroundRole, None)
                    elif item is not None:
                        st_col = status_colors.get(item.status)
                        if on_r and reader_color is not None and item.status != "read":
                            node.setForeground(0, reader_color)
                        elif st_col is not None:
                            node.setForeground(0, st_col)
                        else:
                            node.setData(0, Qt.ItemDataRole.ForegroundRole, None)
                        if item.status == "read" and st_col is not None:
                            for col in range(1, self.lib_book_tree.columnCount()):
                                node.setForeground(col, st_col)
                        else:
                            for col in range(1, self.lib_book_tree.columnCount()):
                                node.setData(col, Qt.ItemDataRole.ForegroundRole, None)
                    else:
                        for col in range(self.lib_book_tree.columnCount()):
                            node.setData(col, Qt.ItemDataRole.ForegroundRole, None)
                for i in range(node.childCount()):
                    _walk(node.child(i))

            root = self.lib_book_tree.invisibleRootItem()
            for i in range(root.childCount()):
                _walk(root.child(i))
        finally:
            self._lib_updating_tree = False

    def _set_subtree_check_state(self, item: QTreeWidgetItem, state: Qt.CheckState) -> None:
        for i in range(item.childCount()):
            child = item.child(i)
            child.setCheckState(0, state)
            self._set_subtree_check_state(child, state)

    def _update_parent_check_state(self, item: QTreeWidgetItem) -> None:
        parent = item.parent()
        if parent is None:
            return
        checked = 0
        unchecked = 0
        for i in range(parent.childCount()):
            st = parent.child(i).checkState(0)
            if st == Qt.CheckState.Checked:
                checked += 1
            elif st == Qt.CheckState.Unchecked:
                unchecked += 1
        if checked == parent.childCount():
            parent.setCheckState(0, Qt.CheckState.Checked)
        elif unchecked == parent.childCount():
            parent.setCheckState(0, Qt.CheckState.Unchecked)
        else:
            parent.setCheckState(0, Qt.CheckState.PartiallyChecked)
        self._update_parent_check_state(parent)

    def on_library_tree_item_changed(self, item: QTreeWidgetItem | None, column: int) -> None:
        if getattr(self, "_lib_updating_tree", False) or column != 0 or item is None:
            return
        self._lib_updating_tree = True
        try:
            state = item.checkState(0)
            if state != Qt.CheckState.PartiallyChecked and item.childCount() > 0:
                self._set_subtree_check_state(item, state)
            self._update_parent_check_state(item)
        finally:
            self._lib_updating_tree = False
        self.on_library_selection_changed()

    def _collect_checked_books(self) -> list[dict[str, Any]]:
        if not hasattr(self, "lib_book_tree"):
            return []
        books: list[dict[str, Any]] = []
        seen_ids: set[Any] = set()

        def _walk(node: QTreeWidgetItem) -> None:
            if node.data(0, _ROLE_KIND) == "book" and node.checkState(0) == Qt.CheckState.Checked:
                bk = node.data(0, _ROLE_BOOK)
                if bk and bk.get("id") not in seen_ids:
                    seen_ids.add(bk.get("id"))
                    books.append(bk)
            for i in range(node.childCount()):
                _walk(node.child(i))

        root = self.lib_book_tree.invisibleRootItem()
        for i in range(root.childCount()):
            _walk(root.child(i))
        return books

    def _collect_books_from_item(self, item: QTreeWidgetItem | None) -> list[dict[str, Any]]:
        books: list[dict[str, Any]] = []
        seen_ids: set[Any] = set()

        def _walk(node: QTreeWidgetItem) -> None:
            if node.data(0, _ROLE_KIND) == "book":
                bk = node.data(0, _ROLE_BOOK)
                if bk and bk.get("id") not in seen_ids:
                    seen_ids.add(bk.get("id"))
                    books.append(bk)
            for i in range(node.childCount()):
                _walk(node.child(i))

        if item is not None:
            _walk(item)
        return books

    def _get_target_library_books(self) -> list[dict[str, Any]]:
        """Возвращает отмеченные чекбоксами книги; если ничего не отмечено — выделенные строки дерева."""
        checked = self._collect_checked_books()
        if checked:
            return checked
        if not hasattr(self, "lib_book_tree"):
            return []
        books: list[dict[str, Any]] = []
        seen_ids: set[Any] = set()
        for item in self.lib_book_tree.selectedItems():
            for bk in self._collect_books_from_item(item):
                if bk.get("id") not in seen_ids:
                    seen_ids.add(bk.get("id"))
                    books.append(bk)
        return books

    def _update_library_nav_badge(self, count: int | None = None) -> None:
        btn = getattr(self, "nav_buttons", {}).get(PAGE_LIBRARY_INDEX)
        if btn is None or not hasattr(btn, "set_badge_count"):
            return
        cnt = len(self._collect_checked_books()) if count is None else max(0, int(count or 0))
        btn.set_badge_count(cnt)

    def clear_library_checked_books(self) -> None:
        """Снимает все чекбоксы в дереве книг Библиотеки и обновляет счётчики."""
        if not hasattr(self, "lib_book_tree"):
            return
        self._lib_updating_tree = True
        try:
            root = self.lib_book_tree.invisibleRootItem()
            for i in range(root.childCount()):
                node = root.child(i)
                node.setCheckState(0, Qt.CheckState.Unchecked)
                self._set_subtree_check_state(node, Qt.CheckState.Unchecked)
        finally:
            self._lib_updating_tree = False
        self.on_library_selection_changed()

    def on_library_selection_changed(self) -> None:
        checked_cnt = len(self._collect_checked_books())
        self._update_library_nav_badge(checked_cnt)
        if hasattr(self, "btn_lib_clear_checks"):
            self.btn_lib_clear_checks.setVisible(checked_cnt > 0)
            self.btn_lib_clear_checks.setText(tr("library.btn_clear_checks"))
            if hasattr(self.btn_lib_clear_checks, "set_badge_count"):
                self.btn_lib_clear_checks.set_badge_count(checked_cnt)
        has_add = hasattr(self, "btn_lib_add_to_converter")
        has_send = hasattr(self, "btn_lib_send_to_reader")
        if not has_add and not has_send:
            return
        cnt = len(self._get_target_library_books())
        if has_add:
            self.btn_lib_add_to_converter.setEnabled(cnt > 0)
            self.btn_lib_add_to_converter.setText(tr("library.btn_add_to_converter_empty"))
            if hasattr(self.btn_lib_add_to_converter, "set_badge_count"):
                self.btn_lib_add_to_converter.set_badge_count(cnt)
        if has_send:
            self.btn_lib_send_to_reader.setEnabled(cnt > 0)
            self.btn_lib_send_to_reader.setText(tr("library.btn_send_to_reader_empty"))
            if hasattr(self.btn_lib_send_to_reader, "set_badge_count"):
                self.btn_lib_send_to_reader.set_badge_count(cnt)

    # --- Карточка трекера, HTML описания и превью обложки ---

    def _sync_library_card_tracker(self, book: Mapping[str, Any] | None) -> None:
        if not hasattr(self, "lib_tracker_bar"):
            return
        self._lib_syncing_card = True
        try:
            if not book:
                self.lib_tracker_bar.setEnabled(False)
                if hasattr(self, "lib_tracker_status_combo"):
                    self.lib_tracker_status_combo.setCurrentIndex(0)
                if hasattr(self, "lib_tracker_rating"):
                    self.lib_tracker_rating.set_rating(None, emit=False)
                if hasattr(self, "btn_lib_tracker_shelves"):
                    self.btn_lib_tracker_shelves.setText(tr("library.btn_shelves"))
                    if hasattr(self.btn_lib_tracker_shelves, "set_badge_count"):
                        self.btn_lib_tracker_shelves.set_badge_count(0)
                if hasattr(self, "lib_tracker_note_edit"):
                    self.lib_tracker_note_edit.clear()
                return

            self.lib_tracker_bar.setEnabled(True)
            store = self._get_user_state_store()
            item = store.get_item(book_row=book)
            bk_key = item.book_key if item is not None else make_book_key(book)
            shelf_ids = store.get_book_shelf_ids(bk_key)

            if hasattr(self, "lib_tracker_status_combo"):
                st_val = item.status if item is not None else ""
                idx = self.lib_tracker_status_combo.findData(st_val)
                self.lib_tracker_status_combo.setCurrentIndex(idx if idx >= 0 else 0)
            if hasattr(self, "lib_tracker_rating"):
                self.lib_tracker_rating.set_rating(item.rating if item is not None else None, emit=False)
            if hasattr(self, "btn_lib_tracker_shelves"):
                self.btn_lib_tracker_shelves.setText(tr("library.btn_shelves"))
                if hasattr(self.btn_lib_tracker_shelves, "set_badge_count"):
                    self.btn_lib_tracker_shelves.set_badge_count(len(shelf_ids))
            if hasattr(self, "lib_tracker_note_edit"):
                self.lib_tracker_note_edit.setText(item.user_note if item is not None else "")
        finally:
            self._lib_syncing_card = False

    def _render_book_details_html(
        self,
        book: Mapping[str, Any],
        details: Mapping[str, Any] | None = None,
    ) -> None:
        if not hasattr(self, "lib_book_details"):
            return
        self._lib_current_book_details = details
        tokens = getattr(self, "_current_theme_tokens", None) or {}
        is_dark = getattr(self, "_current_eff_mode", "dark") == "dark"
        link_color = tokens.get("accent") or ("#5E9BFF" if is_dark else "#2B6BE6")
        doc_html = build_book_details_html(book, details, link_color=link_color, tr_fn=tr)
        self.lib_book_details.setHtml(doc_html)

    def _apply_book_preview_result(
        self,
        req_id: int,
        book: Mapping[str, Any],
        details: Mapping[str, Any] | None,
    ) -> None:
        if getattr(self, "_closing", False) or req_id != getattr(self, "_lib_preview_req_id", 0):
            return
        try:
            self._render_book_details_html(book, details=details or {"found": False})
            if not hasattr(self, "lib_book_cover"):
                return
            cover_bytes = (details or {}).get("cover_bytes")
            if cover_bytes:
                pm = QPixmap()
                if pm.loadFromData(cover_bytes):
                    target_w = max(140, self.lib_book_cover.width() - 8)
                    target_h = max(180, self.lib_book_cover.height() - 8)
                    self.lib_book_cover.setPixmap(
                        pm.scaled(
                            target_w,
                            target_h,
                            Qt.AspectRatioMode.KeepAspectRatio,
                            Qt.TransformationMode.SmoothTransformation,
                        )
                    )
                    self.lib_book_cover.setText("")
                    return
            self.lib_book_cover.setPixmap(QPixmap())
            self.lib_book_cover.setText(tr("library.cover_missing"))
        except Exception as e:
            logger.error("Ошибка обновления карточки предпросмотра книги: %s", e)

    # --- Декларативное контекстное меню и меню полок карточки ---

    def _apply_books_status(self, books: Sequence[Mapping[str, Any]], status: str) -> None:
        self._get_user_state_store().set_status_bulk(books, status or None)
        self._after_library_state_mutated(recheck_filter=True)

    def _apply_books_shelf(self, books: Sequence[Mapping[str, Any]], shelf_id: int, present: bool) -> None:
        store = self._get_user_state_store()
        for bk in books:
            store.set_book_shelf(bk, shelf_id, present)
        self._after_library_state_mutated(recheck_filter=True)

    def _create_shelf_and_assign_books(self, books: Sequence[Mapping[str, Any]]) -> None:
        new_sh = self._prompt_create_new_shelf()
        if new_sh is not None:
            self._apply_books_shelf(books, new_sh.id, True)

    def _build_shelves_menu_specs(
        self,
        books: Sequence[Mapping[str, Any]],
    ) -> tuple[LibraryMenuActionSpec, ...]:
        memberships = build_shelf_membership_list(self._get_user_state_store(), books)
        specs: list[LibraryMenuActionSpec] = []
        for m in memberships:
            target_present = not m.checked
            specs.append(
                LibraryMenuActionSpec(
                    label=m.name,
                    handler=lambda sid=m.shelf_id, p=target_present, bks=books: self._apply_books_shelf(bks, sid, p),
                    checkable=True,
                    checked=m.checked,
                    icon_color=m.color_hex,
                )
            )
        if memberships:
            specs.append(LibraryMenuActionSpec(separator=True))
        specs.append(
            LibraryMenuActionSpec(
                label=tr("library.menu_new_shelf"),
                handler=lambda bks=books: self._create_shelf_and_assign_books(bks),
            )
        )
        return tuple(specs)

    def _build_tree_context_menu_spec(
        self,
        books_to_add: Sequence[Mapping[str, Any]],
        *,
        ref_book: Mapping[str, Any] | None = None,
    ) -> list[LibraryMenuActionSpec]:
        """Строит единую декларативную спецификацию контекстного меню для 1 и N книг (и серий)."""
        books = list(books_to_add)
        is_single = len(books) == 1
        store = self._get_user_state_store()
        ref = ref_book if ref_book is not None else (books[0] if books else {})
        series_name = str((ref or {}).get("series") or "").strip()

        specs: list[LibraryMenuActionSpec] = [
            LibraryMenuActionSpec(
                label=tr("library.ctx_add_one") if is_single else tr("library.ctx_add_multi", count=len(books)),
                handler=lambda bks=books: self._send_library_books_to_converter(bks),
            ),
            LibraryMenuActionSpec(
                label=(
                    tr("library.ctx_send_to_reader_one")
                    if is_single
                    else tr("library.ctx_send_to_reader_multi", count=len(books))
                ),
                handler=lambda bks=books: self._send_library_books_to_reader(bks),
            ),
            LibraryMenuActionSpec(separator=True),
        ]

        cur_status: str | None = None
        if is_single:
            cur_it = store.get_item(book_row=books[0])
            cur_status = cur_it.status if cur_it is not None else ""

        status_sub = tuple(
            LibraryMenuActionSpec(
                label=tr(label_key),
                handler=lambda st=st_val, bks=books: self._apply_books_status(bks, st),
                checkable=(cur_status is not None),
                checked=(cur_status == st_val) if cur_status is not None else False,
            )
            for label_key, st_val in (
                ("library.status_want", "want"),
                ("library.status_reading", "reading"),
                ("library.status_read", "read"),
                ("library.status_dropped", "dropped"),
                ("library.status_none", ""),
            )
        )
        specs.append(LibraryMenuActionSpec(label=tr("library.ctx_status_menu"), submenu=status_sub))
        specs.append(
            LibraryMenuActionSpec(
                label=tr("library.ctx_shelves_menu"),
                submenu=self._build_shelves_menu_specs(books),
            )
        )

        if series_name:
            specs.extend(
                (
                    LibraryMenuActionSpec(separator=True),
                    LibraryMenuActionSpec(
                        label=tr("library.ctx_add_series", series=series_name),
                        handler=lambda rb=ref: self.add_library_series_to_converter(rb),
                    ),
                    LibraryMenuActionSpec(
                        label=tr("library.ctx_series_add_unread"),
                        handler=lambda rb=ref: self.add_unread_library_series_to_converter(rb),
                    ),
                    LibraryMenuActionSpec(
                        label=tr("library.ctx_series_mark_read"),
                        handler=lambda rb=ref: self.mark_library_series_status(rb, "read"),
                    ),
                    LibraryMenuActionSpec(
                        label=tr("library.ctx_series_clear_status"),
                        handler=lambda rb=ref: self.mark_library_series_status(rb, None),
                    ),
                )
            )
        return specs

    def _exec_library_menu(self, specs: Sequence[LibraryMenuActionSpec], global_pos: Any) -> Any:
        parent = self if isinstance(self, QWidget) else None
        menu = QMenu(parent)
        handlers: dict[Any, Callable[[], None]] = {}

        def _populate(target_menu: QMenu, items: Sequence[LibraryMenuActionSpec]) -> None:
            for spec in items:
                if spec.separator:
                    target_menu.addSeparator()
                elif spec.submenu:
                    sub = target_menu.addMenu(spec.label)
                    _populate(sub, spec.submenu)
                else:
                    if spec.icon_color:
                        act = QAction(make_color_dot_icon(spec.icon_color), spec.label, target_menu)
                        target_menu.addAction(act)
                    else:
                        act = target_menu.addAction(spec.label)
                    if spec.checkable:
                        act.setCheckable(True)
                        act.setChecked(spec.checked)
                    if spec.handler is not None:
                        handlers[act] = spec.handler

        try:
            _populate(menu, specs)
            chosen = menu.exec(global_pos)
            if chosen is not None and chosen in handlers:
                handlers[chosen]()
            return chosen
        finally:
            menu.deleteLater()

    def on_library_card_shelves_clicked(self) -> None:
        book = getattr(self, "_lib_current_book", None)
        if not book or not hasattr(self, "btn_lib_tracker_shelves"):
            return
        specs = self._build_shelves_menu_specs([book])
        anchor = self.btn_lib_tracker_shelves.mapToGlobal(self.btn_lib_tracker_shelves.rect().bottomLeft())
        self._exec_library_menu(specs, anchor)

    def on_library_tree_context_menu(self, pos: Any) -> None:
        item = self.lib_book_tree.itemAt(pos)
        if item is None:
            return
        item_kind = item.data(0, _ROLE_KIND)
        clicked_books = self._collect_books_from_item(item)
        target_books = self._get_target_library_books()
        books_to_add = target_books if len(target_books) > len(clicked_books) else clicked_books
        if not books_to_add:
            return
        ref_book = item.data(0, _ROLE_BOOK) if item_kind in ("book", "series") else books_to_add[0]
        specs = self._build_tree_context_menu_spec(books_to_add, ref_book=ref_book)
        self._exec_library_menu(specs, self.lib_book_tree.viewport().mapToGlobal(pos))
