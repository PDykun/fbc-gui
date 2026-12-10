"""Снимок состояния интерфейса (UiStateSnapshot) для сохранения контекста при смене языка."""

from __future__ import annotations

from dataclasses import dataclass, field

from PyQt6.QtCore import Qt


@dataclass
class UiStateSnapshot:
    """Хранит состояние всех ключевых вкладок вокруг пересоздания виджетов в apply_language()."""

    active_page: int = 0
    converter_search: str = ""
    converter_status_filter: str = "all"
    converter_selected_id: str | None = None
    converter_checked_ids: set[str] = field(default_factory=set)
    converter_scroll: int = 0
    settings_category: str = "general"
    settings_search: str = ""
    settings_scroll: int = 0
    css_code_expanded: bool = False
    preview_fullscreen: bool = False
    reader_scope: str | None = None
    reader_search: str = ""
    library_left_mode: str = "authors"
    library_left_filter: str = ""
    library_expanded_groups: list[str] = field(default_factory=list)
    library_checked_book_ids: set[int] = field(default_factory=set)
    library_scroll: int = 0
    library_active_source_id: str = "local"
    online_lib_search: str = ""
    online_lib_status_filter: str = "all"
    online_lib_checked_rids: set[str] = field(default_factory=set)


def capture_ui_state(win) -> UiStateSnapshot:
    """Снимает текущий контекст UI перед пересозданием виджетов."""
    snap = UiStateSnapshot()

    if hasattr(win, "pages"):
        snap.active_page = win.pages.currentIndex()

    if hasattr(win, "search_edit"):
        snap.converter_search = win.search_edit.text()
    snap.converter_status_filter = getattr(win, "_table_status_filter", "all") or "all"
    if hasattr(win, "table"):
        sel_rows = win.table.selectionModel().selectedRows()
        if sel_rows:
            it = win.table.item(sel_rows[0].row(), 0)
            if it is not None:
                snap.converter_selected_id = it.data(Qt.ItemDataRole.UserRole)
        checked_ids: set[str] = set()
        for r in range(win.table.rowCount()):
            it0 = win.table.item(r, 0)
            if it0 is not None and it0.checkState() == Qt.CheckState.Checked:
                iid = it0.data(Qt.ItemDataRole.UserRole)
                if iid is not None:
                    checked_ids.add(str(iid))
        snap.converter_checked_ids = checked_ids
        sb = win.table.verticalScrollBar()
        if sb is not None:
            snap.converter_scroll = sb.value()

    snap.settings_category = getattr(win, "_settings_active_category", "general") or "general"
    if hasattr(win, "settings_search_edit"):
        snap.settings_search = win.settings_search_edit.text()
    if hasattr(win, "settings_scroll"):
        sb = win.settings_scroll.verticalScrollBar()
        if sb is not None:
            snap.settings_scroll = sb.value()

    if hasattr(win, "btn_toggle_css_code"):
        snap.css_code_expanded = bool(win.btn_toggle_css_code.isChecked())
    snap.preview_fullscreen = bool(getattr(win, "_preview_fullscreen", False))

    if hasattr(win, "reader_scope_combo"):
        snap.reader_scope = win.reader_scope_combo.currentData()
    if hasattr(win, "reader_search_edit"):
        snap.reader_search = win.reader_search_edit.text()

    if hasattr(win, "lib_mode_selector"):
        snap.library_left_mode = win.lib_mode_selector.get() or "authors"
    if hasattr(win, "lib_left_filter_edit"):
        snap.library_left_filter = win.lib_left_filter_edit.text()
    if hasattr(win, "lib_book_tree"):
        tree = win.lib_book_tree
        expanded = []
        for i in range(tree.topLevelItemCount()):
            top = tree.topLevelItem(i)
            if top is not None and top.isExpanded():
                expanded.append(top.text(0))
        snap.library_expanded_groups = expanded
        if hasattr(win, "_collect_checked_books"):
            try:
                snap.library_checked_book_ids = {
                    int(b["id"]) for b in win._collect_checked_books() if b.get("id") is not None
                }
            except Exception:
                snap.library_checked_book_ids = set()
        sb = tree.verticalScrollBar()
        if sb is not None:
            snap.library_scroll = sb.value()
    snap.library_active_source_id = getattr(win, "_active_library_source_id", "local") or "local"
    if hasattr(win, "online_lib_search_edit"):
        snap.online_lib_search = win.online_lib_search_edit.text()
    if hasattr(win, "online_lib_status_filter"):
        snap.online_lib_status_filter = str(win.online_lib_status_filter.currentData() or "all")
    snap.online_lib_checked_rids = set(getattr(win, "_online_checked_rids", set()) or set())

    return snap


def restore_ui_state(win, snap: UiStateSnapshot) -> None:
    """Восстанавливает контекст UI после create_widgets() и перенаполнения данных."""
    if snap is None:
        return

    # 1. Конвертер
    if hasattr(win, "status_filter_combo"):
        win._table_status_filter = snap.converter_status_filter
        idx = win.status_filter_combo.findData(snap.converter_status_filter)
        if idx >= 0:
            win.status_filter_combo.blockSignals(True)
            win.status_filter_combo.setCurrentIndex(idx)
            win.status_filter_combo.blockSignals(False)
    if snap.converter_search and hasattr(win, "search_edit"):
        win.search_edit.blockSignals(True)
        win.search_edit.setText(snap.converter_search)
        win.search_edit.blockSignals(False)

    # 2. Ридер
    if snap.reader_scope is not None and hasattr(win, "reader_scope_combo"):
        win.reader_scope_combo.blockSignals(True)
        r_idx = win.reader_scope_combo.findData(snap.reader_scope)
        if r_idx >= 0:
            win.reader_scope_combo.setCurrentIndex(r_idx)
        win.reader_scope_combo.blockSignals(False)
    if snap.reader_search and hasattr(win, "reader_search_edit"):
        win.reader_search_edit.blockSignals(True)
        win.reader_search_edit.setText(snap.reader_search)
        win.reader_search_edit.blockSignals(False)
    if getattr(win, "_connected_readers", None) and hasattr(win, "_sync_reader_device_selector"):
        win._sync_reader_device_selector()
    if getattr(win, "_reader_books", None) and hasattr(win, "_populate_reader_table"):
        win._populate_reader_table(win._reader_books)

    # 3. Стили: состояние раскрытия блока CSS-кода и полноэкранного предпросмотра
    if snap.css_code_expanded and hasattr(win, "btn_toggle_css_code"):
        win.btn_toggle_css_code.setChecked(True)
    if snap.preview_fullscreen and hasattr(win, "set_preview_fullscreen"):
        win.set_preview_fullscreen(True)

    # 4. Настройки: активная категория, поиск и прокрутка
    win._settings_active_category = snap.settings_category
    if hasattr(win, "settings_search_edit"):
        win.settings_search_edit.blockSignals(True)
        win.settings_search_edit.setText(snap.settings_search)
        win.settings_search_edit.blockSignals(False)
    from ui.pages.settings import apply_settings_filter_and_visibility

    apply_settings_filter_and_visibility(win, reset_scroll=False)
    if hasattr(win, "settings_scroll") and snap.settings_scroll > 0:
        sb = win.settings_scroll.verticalScrollBar()
        if sb is not None:
            sb.setValue(snap.settings_scroll)

    # 5. Библиотека: режим, фильтр, раскрытые ветки, чекбоксы и скролл
    if hasattr(win, "lib_mode_selector") and snap.library_left_mode:
        win.lib_mode_selector.set(snap.library_left_mode)
    if snap.library_left_filter and hasattr(win, "lib_left_filter_edit"):
        win.lib_left_filter_edit.blockSignals(True)
        win.lib_left_filter_edit.setText(snap.library_left_filter)
        win.lib_left_filter_edit.blockSignals(False)
    raw_books = getattr(win, "_lib_current_raw_books", None)
    if raw_books and hasattr(win, "_populate_library_book_tree"):
        win._populate_library_book_tree(
            raw_books,
            total=getattr(win, "_lib_current_total", None),
            truncated=bool(getattr(win, "_lib_current_truncated", False)),
        )
        tree = getattr(win, "lib_book_tree", None)
        if tree is not None:
            from ui.controllers.library_controller import _ROLE_BOOK, _ROLE_KIND

            exp_set = set(snap.library_expanded_groups)
            checked_ids = set(snap.library_checked_book_ids)

            def _restore_checked(node):
                if node.data(0, _ROLE_KIND) == "book":
                    bdata = node.data(0, _ROLE_BOOK)
                    if isinstance(bdata, dict) and bdata.get("id") in checked_ids:
                        node.setCheckState(0, Qt.CheckState.Checked)
                    return
                for c_idx in range(node.childCount()):
                    _restore_checked(node.child(c_idx))

            for i in range(tree.topLevelItemCount()):
                top = tree.topLevelItem(i)
                if top is None:
                    continue
                if exp_set:
                    top.setExpanded(top.text(0) in exp_set)
                if checked_ids:
                    _restore_checked(top)
            if snap.library_scroll > 0:
                sb = tree.verticalScrollBar()
                if sb is not None:
                    sb.setValue(snap.library_scroll)
    win._active_library_source_id = snap.library_active_source_id or "local"
    if hasattr(win, "online_lib_search_edit"):
        win.online_lib_search_edit.blockSignals(True)
        win.online_lib_search_edit.setText(snap.online_lib_search)
        win.online_lib_search_edit.blockSignals(False)
    if hasattr(win, "online_lib_status_filter"):
        ol_idx = win.online_lib_status_filter.findData(snap.online_lib_status_filter)
        if ol_idx >= 0:
            win.online_lib_status_filter.blockSignals(True)
            win.online_lib_status_filter.setCurrentIndex(ol_idx)
            win.online_lib_status_filter.blockSignals(False)
    if hasattr(win, "_online_checked_rids"):
        win._online_checked_rids = set(snap.online_lib_checked_rids)
    if hasattr(win, "_refresh_online_library_view_on_show"):
        win._refresh_online_library_view_on_show(preserve_checks=True)


def restore_converter_scroll(win, snap: UiStateSnapshot) -> None:
    """Восстанавливает позицию скролла таблицы Конвертера после перенаполнения строк."""
    if snap is None or snap.converter_scroll <= 0 or not hasattr(win, "table"):
        return
    sb = win.table.verticalScrollBar()
    if sb is not None:
        sb.setValue(snap.converter_scroll)
