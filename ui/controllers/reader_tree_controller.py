"""Миксин дерева папок и CRUD операций с папками для вкладки «Ридер»."""

from __future__ import annotations

import os
import sys

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QIcon
from PyQt6.QtWidgets import QMenu, QTreeWidgetItem

from core.i18n import tr
from core.mtp import MtpBookItem, MtpEntry, MtpSession
from core.reader_catalog import (
    READER_FOLDER_ALL,
    ReaderFolderNode,
    build_reader_folder_tree,
    find_folder_node,
    normalize_reader_rel_path,
)
from core.reader_monitor import (
    create_mounted_folder,
    delete_mounted_folder,
    move_mounted_folder,
    rename_mounted_folder,
)
from core.remarkable_driver import (
    create_remarkable_folder_ssh,
    delete_remarkable_items_ssh,
    move_remarkable_items_ssh,
    rename_remarkable_item_ssh,
)
from core.workers import BackgroundTaskWorker
from ui.dialogs import ask_themed_item, ask_themed_text, show_themed_confirm, show_themed_message
from ui.svg_icons import render_svg_icon

_ROLE_FOLDER_KEY = Qt.ItemDataRole.UserRole + 20
_ROLE_FOLDER_NODE = Qt.ItemDataRole.UserRole + 21


def _rc_attr(name: str, default):
    """Разрешает символы через фасад ui.controllers.reader_controller для совместимости с патчами."""
    mod = sys.modules.get("ui.controllers.reader_controller")
    return getattr(mod, name, default) if mod is not None else default


class ReaderTreeControllerMixin:
    """Управление деревом папок, целевой папкой загрузки и CRUD папок на ридере."""

    def _get_reader_tree_icon_color(self) -> QColor:
        tokens = getattr(self, "_current_theme_tokens", None) or {}
        mode = getattr(self, "_current_eff_mode", "dark")
        fallback = "#A6B0C0" if mode == "dark" else "#525C6E"
        return QColor(tokens.get("text_secondary") or fallback)

    def _get_reader_tree_accent_color(self) -> QColor:
        tokens = getattr(self, "_current_theme_tokens", None) or {}
        mode = getattr(self, "_current_eff_mode", "dark")
        fallback = "#5B9BFF" if mode == "dark" else "#2563EB"
        return QColor(tokens.get("accent") or fallback)

    def _get_reader_tree_icon(self, kind: str, *, is_target: bool = False) -> QIcon:
        icon_name = "books" if kind == "all" else ("trash" if kind == "trash" else "folder")
        color = self._get_reader_tree_accent_color() if is_target else self._get_reader_tree_icon_color()
        return render_svg_icon(icon_name, color, size=15)

    def _is_folder_node_upload_target(self, node: ReaderFolderNode | None) -> bool:
        if node is None or node.kind not in ("root", "folder"):
            return False
        reader = self._get_active_reader()
        if reader is None:
            return False
        settings = getattr(self, "app_settings", None) or {}
        if reader.kind == "remarkable":
            target_id = str(settings.get("remarkable_target_folder_id") or "").strip()
            if node.kind == "root":
                return target_id == ""
            return bool(target_id) and target_id == str(node.object_id or "").strip()
        if reader.kind == "mtp":
            target_rel = normalize_reader_rel_path(str(settings.get("device_sync_target") or ""))
            if not target_rel:
                return False
            node_rel = (
                normalize_reader_rel_path(self._get_reader_scan_root())
                if node.kind == "root"
                else normalize_reader_rel_path(node.path)
            )
            return bool(node_rel) and target_rel.lower() == node_rel.lower()
        # folder (USB-том)
        target_raw = str(settings.get("device_sync_target") or "").strip()
        if not target_raw or not reader.path:
            return False
        if node.kind == "root":
            node_abs = reader.path
        elif node.object_id and os.path.isabs(node.object_id):
            node_abs = node.object_id
        else:
            node_abs = os.path.join(reader.path, node.path)
        try:
            return os.path.normcase(os.path.abspath(target_raw)) == os.path.normcase(os.path.abspath(node_abs))
        except OSError:
            return False

    def _apply_folder_item_style(
        self,
        item: QTreeWidgetItem,
        node: ReaderFolderNode | None,
        icon_all: QIcon,
        icon_folder: QIcon,
        icon_folder_target: QIcon,
        icon_trash: QIcon,
    ) -> None:
        kind = getattr(node, "kind", "folder")
        is_target = self._is_folder_node_upload_target(node)
        if kind == "all":
            item.setIcon(0, icon_all)
        elif kind == "trash":
            item.setIcon(0, icon_trash)
        else:
            item.setIcon(0, icon_folder_target if is_target else icon_folder)
        font = item.font(0)
        font.setBold(is_target)
        item.setFont(0, font)
        item.setFont(1, font)
        tip_parts: list[str] = []
        if isinstance(node, ReaderFolderNode) and node.kind == "folder" and node.path:
            tip_parts.append(node.path)
        if is_target:
            tip_parts.append(tr("reader.tip_target_folder"))
        item.setToolTip(0, " — ".join(tip_parts))

    def _is_reader_subfolders_included(self) -> bool:
        chk = getattr(self, "chk_reader_subfolders", None)
        return chk.isChecked() if chk is not None else True

    def _get_selected_reader_folder(self) -> ReaderFolderNode | None:
        key = getattr(self, "_reader_selected_folder_key", READER_FOLDER_ALL)
        nodes = getattr(self, "_reader_folder_tree_nodes", ())
        return find_folder_node(nodes, key)

    def _node_display_label(self, node: ReaderFolderNode) -> str:
        if node.kind == "all":
            return tr("reader.folder_all")
        if node.kind == "root":
            return tr("reader.folder_root")
        if node.kind == "trash":
            return tr("reader.folder_trash")
        return node.name

    def _node_display_count(self, node: ReaderFolderNode, include_subfolders: bool) -> int:
        if node.kind in ("all", "trash"):
            return node.total_book_count
        if node.kind == "root":
            return node.direct_book_count
        return node.total_book_count if include_subfolders else node.direct_book_count

    def _populate_reader_folder_tree(
        self,
        books: list[MtpBookItem],
        folders: list[MtpEntry] | None = None,
    ):
        tree = getattr(self, "reader_folder_tree", None)
        include_trash = bool(self._get_active_reader_capabilities().has_trash)
        nodes = build_reader_folder_tree(books, folders or (), include_trash=include_trash)
        self._reader_folder_tree_nodes = nodes

        cur_key = getattr(self, "_reader_selected_folder_key", READER_FOLDER_ALL)
        if find_folder_node(nodes, cur_key) is None:
            cur_key = READER_FOLDER_ALL
            self._reader_selected_folder_key = cur_key

        if tree is None:
            return

        expanded_keys: set[str] = set()
        had_items = tree.topLevelItemCount() > 0

        def _collect_expanded(item: QTreeWidgetItem):
            if item.isExpanded():
                k = item.data(0, _ROLE_FOLDER_KEY)
                if k:
                    expanded_keys.add(str(k))
            for i in range(item.childCount()):
                _collect_expanded(item.child(i))

        for idx in range(tree.topLevelItemCount()):
            _collect_expanded(tree.topLevelItem(idx))

        include_sub = self._is_reader_subfolders_included()
        icon_all = self._get_reader_tree_icon("all")
        icon_folder = self._get_reader_tree_icon("folder")
        icon_folder_target = self._get_reader_tree_icon("folder", is_target=True)
        icon_trash = self._get_reader_tree_icon("trash")

        selected_item: QTreeWidgetItem | None = None

        def _add_node(node: ReaderFolderNode, parent_item: QTreeWidgetItem | None) -> QTreeWidgetItem:
            nonlocal selected_item
            cnt = self._node_display_count(node, include_sub)
            label = self._node_display_label(node)
            it = QTreeWidgetItem([label, str(cnt)])
            it.setData(0, _ROLE_FOLDER_KEY, node.key)
            it.setData(0, _ROLE_FOLDER_NODE, node)
            it.setTextAlignment(1, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self._apply_folder_item_style(
                it, node, icon_all, icon_folder, icon_folder_target, icon_trash
            )
            if parent_item is None:
                tree.addTopLevelItem(it)
            else:
                parent_item.addChild(it)
            if node.key == cur_key:
                selected_item = it
            for child in node.children:
                _add_node(child, it)
            if not had_items:
                if node.kind == "root":
                    it.setExpanded(True)
            elif node.key in expanded_keys:
                it.setExpanded(True)
            return it

        tree.blockSignals(True)
        try:
            tree.clear()
            for top_node in nodes:
                _add_node(top_node, None)
            if selected_item is not None:
                tree.setCurrentItem(selected_item)
                # Раскрываем родителей выбранного узла, чтобы он оставался видимым
                par = selected_item.parent()
                while par is not None:
                    par.setExpanded(True)
                    par = par.parent()
            elif tree.topLevelItemCount() > 0:
                tree.setCurrentItem(tree.topLevelItem(0))
        finally:
            tree.blockSignals(False)

    def _refresh_reader_folder_tree_icons(self):
        tree = getattr(self, "reader_folder_tree", None)
        if tree is None or tree.topLevelItemCount() == 0:
            return
        icon_all = self._get_reader_tree_icon("all")
        icon_folder = self._get_reader_tree_icon("folder")
        icon_folder_target = self._get_reader_tree_icon("folder", is_target=True)
        icon_trash = self._get_reader_tree_icon("trash")

        def _walk(item: QTreeWidgetItem):
            node = item.data(0, _ROLE_FOLDER_NODE)
            self._apply_folder_item_style(
                item, node, icon_all, icon_folder, icon_folder_target, icon_trash
            )
            for i in range(item.childCount()):
                _walk(item.child(i))

        for idx in range(tree.topLevelItemCount()):
            _walk(tree.topLevelItem(idx))

    def _update_reader_folder_tree_counts(self):
        tree = getattr(self, "reader_folder_tree", None)
        if tree is None or tree.topLevelItemCount() == 0:
            return
        include_sub = self._is_reader_subfolders_included()

        def _walk(item: QTreeWidgetItem):
            node = item.data(0, _ROLE_FOLDER_NODE)
            if isinstance(node, ReaderFolderNode):
                item.setText(1, str(self._node_display_count(node, include_sub)))
            for i in range(item.childCount()):
                _walk(item.child(i))

        for idx in range(tree.topLevelItemCount()):
            _walk(tree.topLevelItem(idx))

    def _select_reader_folder_by_key(self, folder_key: str) -> bool:
        tree = getattr(self, "reader_folder_tree", None)
        if tree is None:
            self._reader_selected_folder_key = folder_key
            self.apply_reader_filter()
            return True

        def _find(item: QTreeWidgetItem) -> QTreeWidgetItem | None:
            if item.data(0, _ROLE_FOLDER_KEY) == folder_key:
                return item
            for i in range(item.childCount()):
                res = _find(item.child(i))
                if res is not None:
                    return res
            return None

        for idx in range(tree.topLevelItemCount()):
            target = _find(tree.topLevelItem(idx))
            if target is not None:
                tree.setCurrentItem(target)
                return True
        return False

    def on_reader_folder_selected(self, current, _previous=None):
        if current is None:
            self._reader_selected_folder_key = READER_FOLDER_ALL
        else:
            key = current.data(0, _ROLE_FOLDER_KEY)
            self._reader_selected_folder_key = str(key) if key else READER_FOLDER_ALL
        self.apply_reader_filter()
        self.on_reader_selection_changed()

    def on_reader_subfolders_toggled(self, _checked: bool):
        self._update_reader_folder_tree_counts()
        self.apply_reader_filter()
        self.on_reader_selection_changed()

    def set_reader_target_folder(self, node: ReaderFolderNode | None) -> bool:
        """Назначает выбранную папку дерева целевой папкой для загрузки книг на активный ридер."""
        if node is None or node.kind not in ("root", "folder"):
            return False
        reader = self._get_active_reader()
        if reader is None:
            return False

        toast_kind = "success"
        if reader.kind == "remarkable":
            if node.kind == "root":
                target_id = ""
                target_path = ""
                disp_path = "/"
            else:
                target_id = str(node.object_id or "").strip()
                target_path = normalize_reader_rel_path(node.path)
                disp_path = target_path or node.name
            self.app_settings["remarkable_target_folder_id"] = target_id
            self.app_settings["remarkable_target_folder_path"] = target_path
            rm_transport = str(self.app_settings.get("remarkable_transport") or "usb_web").strip().lower()
            if rm_transport == "usb_web":
                msg = tr("reader.msg_target_folder_set_rm_web", path=disp_path)
                toast_kind = "info"
            else:
                msg = tr("reader.msg_target_folder_set", path=disp_path)
        elif reader.kind == "mtp":
            target_rel = (
                normalize_reader_rel_path(self._get_reader_scan_root())
                if node.kind == "root"
                else normalize_reader_rel_path(node.path)
            )
            if not target_rel:
                return False
            self.app_settings["device_sync_target"] = target_rel
            if hasattr(self, "device_sync_target_edit"):
                self.device_sync_target_edit.blockSignals(True)
                self.device_sync_target_edit.setText(target_rel)
                self.device_sync_target_edit.blockSignals(False)
            msg = tr("reader.msg_target_folder_set", path=target_rel)
        else:
            if not reader.path:
                return False
            if node.kind == "root":
                target_abs = os.path.abspath(reader.path)
                disp_path = "/"
            elif node.object_id and os.path.isabs(node.object_id):
                target_abs = os.path.abspath(node.object_id)
                disp_path = node.path or target_abs
            else:
                target_abs = os.path.abspath(os.path.join(reader.path, node.path))
                disp_path = node.path or target_abs
            self.app_settings["device_sync_target"] = target_abs
            if hasattr(self, "device_sync_target_edit"):
                self.device_sync_target_edit.blockSignals(True)
                self.device_sync_target_edit.setText(target_abs)
                self.device_sync_target_edit.blockSignals(False)
            msg = tr("reader.msg_target_folder_set", path=disp_path)

        if hasattr(self, "save_app_settings"):
            self.save_app_settings()
        if reader.kind == "remarkable" and hasattr(self, "_sync_remarkable_target_folder_settings_ui"):
            self._sync_remarkable_target_folder_settings_ui()
        self._refresh_reader_folder_tree_icons()
        if hasattr(self, "show_toast"):
            self.show_toast(msg, kind=toast_kind)
        return True

    def on_reader_folder_context_menu(self, pos):
        tree = getattr(self, "reader_folder_tree", None)
        if tree is None or tree.topLevelItemCount() == 0:
            return
        item = tree.itemAt(pos)
        node = None
        if item is not None:
            tree.setCurrentItem(item)
            raw_node = item.data(0, _ROLE_FOLDER_NODE)
            if isinstance(raw_node, ReaderFolderNode):
                node = raw_node
        reader = self._get_active_reader()
        caps = self._get_active_reader_capabilities()
        can_manage = bool(caps.can_manage_folders) and reader is not None
        can_rename = can_manage and reader.kind in ("folder", "remarkable")

        menu = QMenu(self)
        act_set_target = None
        act_upload_here = None
        if node is not None and node.kind in ("root", "folder"):
            act_set_target = menu.addAction(tr("reader.ctx_set_target_folder"))
            act_set_target.setCheckable(True)
            act_set_target.setChecked(self._is_folder_node_upload_target(node))
            if caps.can_upload_books:
                act_upload_here = menu.addAction(tr("reader.ctx_upload_here"))
            menu.addSeparator()

        act_empty_trash = None
        if node is not None and node.kind == "trash" and caps.has_trash:
            act_empty_trash = menu.addAction(tr("reader.ctx_empty_trash"))
            act_empty_trash.setEnabled(bool(self._collect_reader_trash_item_ids()))
            menu.addSeparator()

        act_new_folder = None
        act_new_sub = None
        act_rename = None
        act_move_folder = None
        act_del_folder = None
        if can_manage:
            if node is None or node.kind in ("all", "root"):
                act_new_folder = menu.addAction(tr("reader.ctx_new_folder"))
            elif node.kind == "folder":
                act_new_sub = menu.addAction(tr("reader.ctx_new_subfolder"))
                if can_rename:
                    act_rename = menu.addAction(tr("reader.ctx_rename_folder"))
                    act_move_folder = menu.addAction(tr("reader.ctx_move_folder"))
                act_del_folder = menu.addAction(tr("reader.ctx_delete_folder"))
            if (
                act_new_folder is not None
                or act_new_sub is not None
                or act_rename is not None
                or act_move_folder is not None
                or act_del_folder is not None
            ):
                menu.addSeparator()

        act_expand = menu.addAction(tr("reader.ctx_expand_all"))
        act_collapse = menu.addAction(tr("reader.ctx_collapse_all"))
        act_all = None
        if getattr(self, "_reader_selected_folder_key", READER_FOLDER_ALL) != READER_FOLDER_ALL:
            menu.addSeparator()
            act_all = menu.addAction(tr("reader.ctx_show_all_books"))
        try:
            chosen = menu.exec(tree.viewport().mapToGlobal(pos))
            if act_set_target is not None and chosen == act_set_target:
                self.set_reader_target_folder(node)
            elif act_upload_here is not None and chosen == act_upload_here:
                self.upload_books_to_reader_folder(target_node=node)
            elif act_empty_trash is not None and chosen == act_empty_trash:
                self.empty_reader_trash()
            elif act_new_folder is not None and chosen == act_new_folder:
                self.create_reader_folder(parent_node=None)
            elif act_new_sub is not None and chosen == act_new_sub:
                self.create_reader_folder(parent_node=node)
            elif act_rename is not None and chosen == act_rename:
                self.rename_reader_folder(node)
            elif act_move_folder is not None and chosen == act_move_folder:
                self.move_reader_folder(node)
            elif act_del_folder is not None and chosen == act_del_folder:
                self.delete_reader_folder(node)
            elif chosen == act_expand:
                tree.expandAll()
            elif chosen == act_collapse:
                tree.collapseAll()
            elif act_all is not None and chosen == act_all:
                self._select_reader_folder_by_key(READER_FOLDER_ALL)
        finally:
            menu.deleteLater()

    def create_reader_folder(self, parent_node: ReaderFolderNode | None = None) -> bool:
        """Создаёт папку (или подпапку) на активном ридере."""
        if self._is_reader_op_running():
            return False
        reader = self._get_active_reader()
        caps = self._get_active_reader_capabilities()
        if reader is None or not caps.can_manage_folders:
            return False

        if parent_node is None:
            sel = self._get_selected_reader_folder()
            if sel is not None and sel.kind == "folder":
                parent_node = sel

        name, ok = _rc_attr("ask_themed_text", ask_themed_text)(
            self,
            tr("reader.dlg_new_folder_title"),
            tr("reader.dlg_new_folder_prompt"),
        )
        if not ok:
            return False
        clean_name = str(name or "").strip()
        if not clean_name:
            return False

        cfg_snap = dict(getattr(self, "app_settings", None) or {})
        parent_rel = parent_node.path if (parent_node is not None and parent_node.kind == "folder") else ""
        parent_id = str(parent_node.object_id or "").strip() if (parent_node is not None and parent_node.kind == "folder") else ""
        scan_root = self._get_reader_scan_root() if reader.kind == "mtp" else ""

        self._set_reader_busy(True)

        def _work():
            if reader.kind == "folder":
                create_mounted_folder(reader, parent_rel, clean_name)
                return clean_name
            if reader.kind == "remarkable":
                _rc_attr("create_remarkable_folder_ssh", create_remarkable_folder_ssh)(clean_name, parent_id=parent_id, settings=cfg_snap)
                return clean_name
            mtp_parent = f"{scan_root}/{parent_rel}" if parent_rel else scan_root
            with _rc_attr("MtpSession", MtpSession)(device_id=reader.device_id) as mtp:
                mtp.create_folder(clean_name, parent_path=mtp_parent)
            return clean_name

        worker = _rc_attr("BackgroundTaskWorker", BackgroundTaskWorker)(_work, parent=self)
        self._reader_op_worker = worker

        def _on_done(res, err, w=worker):
            if getattr(self, "_reader_op_worker", None) is w:
                self._reader_op_worker = None
            if getattr(self, "_closing", False):
                return
            self._set_reader_busy(False)
            if err is not None:
                _rc_attr("show_themed_message", show_themed_message)(self, tr("common.error"), tr("reader.err_folder_op", e=err), "error")
                return
            if hasattr(self, "show_toast"):
                self.show_toast(tr("reader.msg_folder_created", name=res), kind="success")
            self.refresh_reader_books(force=True)

        worker.finished_task.connect(_on_done)
        worker.finished.connect(worker.deleteLater)
        worker.start()
        return True

    def rename_reader_folder(self, node: ReaderFolderNode | None = None) -> bool:
        """Переименовывает выбранную папку на ридере (USB-том / reMarkable SSH)."""
        if self._is_reader_op_running():
            return False
        reader = self._get_active_reader()
        caps = self._get_active_reader_capabilities()
        if reader is None or not caps.can_manage_folders or reader.kind not in ("folder", "remarkable"):
            return False
        if node is None:
            node = self._get_selected_reader_folder()
        if node is None or node.kind != "folder":
            return False

        new_name, ok = _rc_attr("ask_themed_text", ask_themed_text)(
            self,
            tr("reader.dlg_rename_folder_title"),
            tr("reader.dlg_rename_folder_prompt"),
            initial_text=node.name,
        )
        if not ok:
            return False
        clean_name = str(new_name or "").strip()
        if not clean_name or clean_name == node.name:
            return False

        cfg_snap = dict(getattr(self, "app_settings", None) or {})
        was_target = self._is_folder_node_upload_target(node)
        was_selected = getattr(self, "_reader_selected_folder_key", "") == node.key
        old_path = node.path

        self._set_reader_busy(True)

        def _work():
            parent_rel = old_path.rsplit("/", 1)[0] if "/" in old_path else ""
            new_rel = f"{parent_rel}/{clean_name}" if parent_rel else clean_name
            if reader.kind == "folder":
                new_abs = rename_mounted_folder(reader, old_path, clean_name)
                return new_abs, new_rel
            _rc_attr("rename_remarkable_item_ssh", rename_remarkable_item_ssh)(node.object_id, clean_name, settings=cfg_snap)
            return "", new_rel

        worker = _rc_attr("BackgroundTaskWorker", BackgroundTaskWorker)(_work, parent=self)
        self._reader_op_worker = worker

        def _on_done(res, err, w=worker):
            if getattr(self, "_reader_op_worker", None) is w:
                self._reader_op_worker = None
            if getattr(self, "_closing", False):
                return
            self._set_reader_busy(False)
            if err is not None:
                _rc_attr("show_themed_message", show_themed_message)(self, tr("common.error"), tr("reader.err_folder_op", e=err), "error")
                return
            new_abs, new_rel = res
            if was_selected:
                self._reader_selected_folder_key = new_rel
            if was_target:
                if reader.kind == "remarkable":
                    self.app_settings["remarkable_target_folder_path"] = new_rel
                    if hasattr(self, "_sync_remarkable_target_folder_settings_ui"):
                        self._sync_remarkable_target_folder_settings_ui()
                elif reader.kind == "folder" and new_abs:
                    self.app_settings["device_sync_target"] = new_abs
                if hasattr(self, "save_app_settings"):
                    self.save_app_settings()
            if hasattr(self, "show_toast"):
                self.show_toast(tr("reader.msg_folder_renamed", name=clean_name), kind="success")
            self.refresh_reader_books(force=True)

        worker.finished_task.connect(_on_done)
        worker.finished.connect(worker.deleteLater)
        worker.start()
        return True

    def move_reader_folder(self, node: ReaderFolderNode | None = None) -> bool:
        """Перемещает выбранную папку в другую папку или корень ридера (USB-том / reMarkable SSH)."""
        if self._is_reader_op_running():
            return False
        reader = self._get_active_reader()
        caps = self._get_active_reader_capabilities()
        if reader is None or not caps.can_manage_folders or reader.kind not in ("folder", "remarkable"):
            return False
        if node is None:
            node = self._get_selected_reader_folder()
        if node is None or node.kind != "folder":
            return False

        targets = self._collect_reader_move_targets(exclude_prefix=node.path)
        labels = [t[0] for t in targets]
        chosen_label, ok = _rc_attr("ask_themed_item", ask_themed_item)(
            self,
            tr("reader.dlg_move_folder_title"),
            tr("reader.dlg_move_folder_prompt", name=node.name),
            labels,
            current=0,
            editable=False,
        )
        if not ok or chosen_label not in labels:
            return False
        target_label, target_rel, target_id = targets[labels.index(chosen_label)]
        if getattr(self, "_closing", False) or self._is_reader_op_running():
            return False

        cfg_snap = dict(getattr(self, "app_settings", None) or {})
        old_path = node.path
        new_rel = f"{target_rel}/{node.name}" if target_rel else node.name
        if new_rel == old_path:
            return False
        was_target = self._is_folder_node_upload_target(node)
        sel_key = getattr(self, "_reader_selected_folder_key", "")

        self._set_reader_busy(True)

        def _work():
            if reader.kind == "folder":
                new_abs = move_mounted_folder(reader, old_path, target_rel)
                return new_abs, new_rel
            _rc_attr("move_remarkable_items_ssh", move_remarkable_items_ssh)([node.object_id], parent_id=target_id, settings=cfg_snap)
            return "", new_rel

        worker = _rc_attr("BackgroundTaskWorker", BackgroundTaskWorker)(_work, parent=self)
        self._reader_op_worker = worker

        def _on_done(res, err, w=worker):
            if getattr(self, "_reader_op_worker", None) is w:
                self._reader_op_worker = None
            if getattr(self, "_closing", False):
                return
            self._set_reader_busy(False)
            if err is not None:
                _rc_attr("show_themed_message", show_themed_message)(self, tr("common.error"), tr("reader.err_folder_op", e=err), "error")
                return
            new_abs, moved_rel = res
            if sel_key == old_path:
                self._reader_selected_folder_key = moved_rel
            elif sel_key.startswith(old_path + "/"):
                self._reader_selected_folder_key = moved_rel + sel_key[len(old_path):]
            if was_target:
                if reader.kind == "remarkable":
                    self.app_settings["remarkable_target_folder_path"] = moved_rel
                    if hasattr(self, "_sync_remarkable_target_folder_settings_ui"):
                        self._sync_remarkable_target_folder_settings_ui()
                elif reader.kind == "folder" and new_abs:
                    self.app_settings["device_sync_target"] = new_abs
                if hasattr(self, "save_app_settings"):
                    self.save_app_settings()
            if hasattr(self, "show_toast"):
                self.show_toast(tr("reader.msg_folder_moved", name=node.name, target=target_label), kind="success")
            self.refresh_reader_books(force=True)

        worker.finished_task.connect(_on_done)
        worker.finished.connect(worker.deleteLater)
        worker.start()
        return True

    def delete_reader_folder(self, node: ReaderFolderNode | None = None) -> bool:
        """Удаляет папку на ридере (или перемещает её в Корзину для reMarkable SSH)."""
        if self._is_reader_op_running():
            return False
        reader = self._get_active_reader()
        caps = self._get_active_reader_capabilities()
        if reader is None or not caps.can_manage_folders:
            return False
        if node is None:
            node = self._get_selected_reader_folder()
        if node is None or node.kind != "folder":
            return False

        is_nonempty = node.total_book_count > 0 or len(node.children) > 0
        if reader.kind == "remarkable":
            confirm_txt = tr("reader.confirm_delete_folder_trash_rm", name=node.name)
        elif is_nonempty:
            confirm_txt = tr("reader.confirm_delete_folder_nonempty", name=node.name, count=node.total_book_count)
        else:
            confirm_txt = tr("reader.confirm_delete_folder_empty", name=node.name)

        if not _rc_attr("show_themed_confirm", show_themed_confirm)(self, tr("common.warning"), confirm_txt):
            return False
        if getattr(self, "_closing", False) or self._is_reader_op_running():
            return False

        cfg_snap = dict(getattr(self, "app_settings", None) or {})
        was_target = self._is_folder_node_upload_target(node)
        deleted_key = node.key

        self._set_reader_busy(True)

        def _work():
            if reader.kind == "folder":
                delete_mounted_folder(reader, node.path, recursive=True)
                return False
            if reader.kind == "remarkable":
                _rc_attr("delete_remarkable_items_ssh", delete_remarkable_items_ssh)([node.object_id], permanent=False, settings=cfg_snap)
                return True
            if not node.object_id:
                raise RuntimeError(tr("reader.err_folder_op", e="missing MTP folder object_id"))
            with _rc_attr("MtpSession", MtpSession)(device_id=reader.device_id) as mtp:
                mtp.delete_object(node.object_id, recursive=True)
            return False

        worker = _rc_attr("BackgroundTaskWorker", BackgroundTaskWorker)(_work, parent=self)
        self._reader_op_worker = worker

        def _on_done(trashed, err, w=worker):
            if getattr(self, "_reader_op_worker", None) is w:
                self._reader_op_worker = None
            if getattr(self, "_closing", False):
                return
            self._set_reader_busy(False)
            if err is not None:
                _rc_attr("show_themed_message", show_themed_message)(self, tr("common.error"), tr("reader.err_folder_op", e=err), "error")
                return
            sel_key = getattr(self, "_reader_selected_folder_key", READER_FOLDER_ALL)
            if sel_key == deleted_key or sel_key.startswith(deleted_key + "/"):
                self._reader_selected_folder_key = READER_FOLDER_ALL
            if was_target:
                if reader.kind == "remarkable":
                    self.app_settings["remarkable_target_folder_id"] = ""
                    self.app_settings["remarkable_target_folder_path"] = ""
                    if hasattr(self, "_sync_remarkable_target_folder_settings_ui"):
                        self._sync_remarkable_target_folder_settings_ui()
                else:
                    self.app_settings["device_sync_target"] = ""
                if hasattr(self, "save_app_settings"):
                    self.save_app_settings()
            if hasattr(self, "show_toast"):
                msg_key = "reader.msg_folder_trashed" if trashed else "reader.msg_folder_deleted"
                self.show_toast(tr(msg_key, name=node.name), kind="success")
            self.refresh_reader_books(force=True)

        worker.finished_task.connect(_on_done)
        worker.finished.connect(worker.deleteLater)
        worker.start()
        return True
