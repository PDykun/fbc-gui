"""Вкладка интерактивного редактора оглавления и структуры глав для BookInspectorDialog."""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSplitter,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.i18n import tr
from ui.dialogs.common import ask_themed_text


class InspectorTocMixin:
    """Миксин вкладки «Оглавление» и интерактивного редактора структуры глав инспектора книги."""

    def _build_toc_tab(self, report, toc, btn_min_policy):
        tab_toc = QWidget()
        toc_l = QVBoxLayout(tab_toc)
        toc_l.setContentsMargins(4, 10, 4, 4)
        toc_l.setSpacing(8)

        self.toc_tree = QTreeWidget()
        self.toc_tree.setHeaderHidden(True)
        self.toc_tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)

        self.toc_blocks_list = QListWidget()
        self.toc_blocks_list.setSpacing(2)
        self.toc_blocks_list.setWordWrap(True)
        self.lbl_toc_blocks_hdr = QLabel("")
        self.lbl_toc_blocks_hdr.setObjectName("RowDesc")
        self.lbl_toc_blocks_hdr.setWordWrap(True)
        self.lbl_toc_status = QLabel("")
        self.lbl_toc_status.setObjectName("RowDesc")

        def _make_toc_btn(label_key, tip_key, slot):
            btn = QPushButton(tr(label_key))
            btn.setSizePolicy(btn_min_policy)
            btn.setToolTip(tr(tip_key))
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(slot)
            return btn

        self.btn_toc_rename = _make_toc_btn("inspector.toc_btn_rename", "inspector.toc_tip_rename", self._on_toc_rename)
        self.btn_toc_merge_prev = _make_toc_btn(
            "inspector.toc_btn_merge_prev", "inspector.toc_tip_merge_prev", self._on_toc_merge_prev
        )
        self.btn_toc_split = _make_toc_btn("inspector.toc_btn_split", "inspector.toc_tip_split", self._on_toc_split)
        self.btn_toc_promote = _make_toc_btn(
            "inspector.toc_btn_promote", "inspector.toc_tip_promote", self._on_toc_promote
        )
        self.btn_toc_demote = _make_toc_btn("inspector.toc_btn_demote", "inspector.toc_tip_demote", self._on_toc_demote)
        self.btn_toc_up = _make_toc_btn("inspector.toc_btn_up", "inspector.toc_tip_up", lambda: self._on_toc_move(-1))
        self.btn_toc_down = _make_toc_btn(
            "inspector.toc_btn_down", "inspector.toc_tip_down", lambda: self._on_toc_move(1)
        )
        self.btn_toc_delete = _make_toc_btn("inspector.toc_btn_delete", "inspector.toc_tip_delete", self._on_toc_delete)
        self.btn_toc_undo = _make_toc_btn("inspector.toc_btn_undo", "inspector.toc_tip_undo", self._on_toc_undo)

        if self._structure_session is not None and self._structure_session.get_section_count() > 0:
            toc_bar = QHBoxLayout()
            toc_bar.setSpacing(6)
            for b in (
                self.btn_toc_rename,
                self.btn_toc_merge_prev,
                self.btn_toc_split,
                self.btn_toc_promote,
                self.btn_toc_demote,
                self.btn_toc_up,
                self.btn_toc_down,
                self.btn_toc_delete,
                self.btn_toc_undo,
            ):
                toc_bar.addWidget(b)
            toc_bar.addStretch(1)
            toc_bar.addWidget(self.lbl_toc_status)
            toc_l.addLayout(toc_bar)

            right_pane = QWidget()
            rp_l = QVBoxLayout(right_pane)
            rp_l.setContentsMargins(0, 0, 0, 0)
            rp_l.setSpacing(6)
            rp_l.addWidget(self.lbl_toc_blocks_hdr)
            rp_l.addWidget(self.toc_blocks_list, 1)

            toc_splitter = QSplitter(Qt.Orientation.Horizontal)
            toc_splitter.addWidget(self.toc_tree)
            toc_splitter.addWidget(right_pane)
            toc_splitter.setStretchFactor(0, 10)
            toc_splitter.setStretchFactor(1, 11)
            toc_l.addWidget(toc_splitter, 1)

            self.toc_tree.currentItemChanged.connect(self._on_toc_current_changed)
            self.toc_tree.itemDoubleClicked.connect(lambda _it, _col: self._on_toc_rename())
            self.toc_blocks_list.currentItemChanged.connect(self._update_toc_buttons_state)
            self._populate_toc_editor_tree()
            toc_tab_count = self._structure_session.get_section_count()
        elif toc:
            def _add_toc_nodes(parent_item, nodes):
                for nd in nodes:
                    title = nd.get("title") or tr("inspector.untitled_section")
                    item = QTreeWidgetItem([title])
                    if parent_item is None:
                        self.toc_tree.addTopLevelItem(item)
                    else:
                        parent_item.addChild(item)
                    _add_toc_nodes(item, nd.get("children") or [])

            _add_toc_nodes(None, toc)
            self.toc_tree.expandAll()
            toc_l.addWidget(self.toc_tree, 1)
            toc_tab_count = report.get("chapter_count", 0)
        else:
            lbl_empty = QLabel(tr("inspector.toc_empty"))
            lbl_empty.setObjectName("RowDesc")
            lbl_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            toc_l.addWidget(lbl_empty, 1)
            toc_tab_count = report.get("chapter_count", 0)

        return tab_toc, toc_tab_count

    def _is_toc_modified(self):
        return bool(self._structure_session is not None and self._structure_session.is_modified)

    def _selected_toc_section_id(self):
        cur = self.toc_tree.currentItem()
        if cur is None:
            return ""
        return str(cur.data(0, Qt.ItemDataRole.UserRole) or "")

    def _populate_toc_editor_tree(self, select_id=""):
        if self._structure_session is None:
            return
        self._updating_toc_tree = True
        try:
            self.toc_tree.clear()
            self._toc_nodes_by_id.clear()
            target_item = None

            def _add_nodes(parent_item, nodes):
                nonlocal target_item
                for nd in nodes:
                    self._toc_nodes_by_id[nd.section_id] = nd
                    title = nd.title or tr("inspector.untitled_section")
                    if nd.paragraph_count > 0:
                        label = f"{title}  {tr('inspector.toc_para_suffix', count=nd.paragraph_count)}"
                    else:
                        label = title
                    item = QTreeWidgetItem([label])
                    item.setData(0, Qt.ItemDataRole.UserRole, nd.section_id)
                    if parent_item is None:
                        self.toc_tree.addTopLevelItem(item)
                    else:
                        parent_item.addChild(item)
                    if select_id and nd.section_id == select_id:
                        target_item = item
                    _add_nodes(item, nd.children)

            _add_nodes(None, self._structure_session.get_tree())
            self.toc_tree.expandAll()
            if target_item is not None:
                self.toc_tree.setCurrentItem(target_item)
            elif self.toc_tree.topLevelItemCount() > 0:
                self.toc_tree.setCurrentItem(self.toc_tree.topLevelItem(0))
        finally:
            self._updating_toc_tree = False

        self._refresh_toc_blocks_view()
        self._update_toc_buttons_state()
        if hasattr(self, "tabs") and self.tabs.count() > 1:
            self.tabs.setTabText(1, tr("inspector.tab_toc", count=self._structure_session.get_section_count()))
        self.lbl_toc_status.setText(tr("inspector.toc_modified_badge") if self._is_toc_modified() else "")

    def _on_toc_current_changed(self, _current=None, _previous=None):
        if self._updating_toc_tree:
            return
        self._refresh_toc_blocks_view()
        self._update_toc_buttons_state()

    def _refresh_toc_blocks_view(self):
        self.toc_blocks_list.clear()
        sid = self._selected_toc_section_id()
        nd = self._toc_nodes_by_id.get(sid)
        if nd is None:
            self.lbl_toc_blocks_hdr.setText("")
            return
        if nd.has_children:
            self.lbl_toc_blocks_hdr.setText(tr("inspector.toc_blocks_nested", count=len(nd.children)))
            return
        if not nd.blocks:
            self.lbl_toc_blocks_hdr.setText(tr("inspector.toc_blocks_empty"))
            return
        self.lbl_toc_blocks_hdr.setText(tr("inspector.toc_blocks_header", count=len(nd.blocks)))
        for idx, blk in enumerate(nd.blocks, start=1):
            it = QListWidgetItem(f"{idx}. {blk.preview}")
            it.setData(Qt.ItemDataRole.UserRole, (blk.child_index, blk.is_splittable))
            self.toc_blocks_list.addItem(it)

    def _update_toc_buttons_state(self, *_args):
        if self._structure_session is None:
            return
        sid = self._selected_toc_section_id()
        caps = self._structure_session.get_capabilities(sid)
        self.btn_toc_rename.setEnabled(caps["rename"])
        self.btn_toc_merge_prev.setEnabled(caps["merge_prev"])
        self.btn_toc_promote.setEnabled(caps["promote"])
        self.btn_toc_demote.setEnabled(caps["demote"])
        self.btn_toc_up.setEnabled(caps["move_up"])
        self.btn_toc_down.setEnabled(caps["move_down"])
        self.btn_toc_delete.setEnabled(caps["delete"])
        self.btn_toc_undo.setEnabled(self._structure_session.can_undo)

        can_split_now = False
        if caps["split"]:
            cur_blk = self.toc_blocks_list.currentItem()
            if cur_blk is not None:
                data = cur_blk.data(Qt.ItemDataRole.UserRole)
                if isinstance(data, tuple) and len(data) == 2 and bool(data[1]):
                    can_split_now = True
        self.btn_toc_split.setEnabled(can_split_now)

    def _after_toc_mutated(self, select_id=""):
        self._cleaner_dirty_after_toc = True
        self._typo_dirty = True
        self._populate_toc_editor_tree(select_id=select_id)
        if hasattr(self, "btn_apply_clean"):
            self._update_cleaner_actions_state()

    def _on_toc_rename(self):
        if self._structure_session is None:
            return
        sid = self._selected_toc_section_id()
        nd = self._toc_nodes_by_id.get(sid)
        if nd is None:
            return
        new_title, ok = ask_themed_text(
            self,
            tr("inspector.toc_dlg_rename_title"),
            tr("inspector.toc_dlg_rename_prompt"),
            initial_text=nd.title,
        )
        if not ok:
            return
        new_sid = self._structure_session.rename_section(sid, new_title)
        if new_sid:
            self._after_toc_mutated(select_id=new_sid)

    def _on_toc_merge_prev(self):
        if self._structure_session is None:
            return
        sid = self._selected_toc_section_id()
        new_sid = self._structure_session.merge_with_previous(sid)
        if new_sid:
            self._after_toc_mutated(select_id=new_sid)

    def _on_toc_split(self):
        if self._structure_session is None:
            return
        sid = self._selected_toc_section_id()
        cur_blk = self.toc_blocks_list.currentItem()
        if not sid or cur_blk is None:
            return
        data = cur_blk.data(Qt.ItemDataRole.UserRole)
        if not (isinstance(data, tuple) and len(data) == 2 and data[1]):
            return
        child_idx = int(data[0])
        default_title = tr("inspector.toc_default_split_title")
        new_title, ok = ask_themed_text(
            self,
            tr("inspector.toc_dlg_split_title"),
            tr("inspector.toc_dlg_split_prompt"),
            initial_text=default_title,
        )
        if not ok:
            return
        new_sid = self._structure_session.split_section(sid, child_idx, new_title=new_title)
        if new_sid:
            self._after_toc_mutated(select_id=new_sid)

    def _on_toc_promote(self):
        if self._structure_session is None:
            return
        sid = self._selected_toc_section_id()
        new_sid = self._structure_session.promote_section(sid)
        if new_sid:
            self._after_toc_mutated(select_id=new_sid)

    def _on_toc_demote(self):
        if self._structure_session is None:
            return
        sid = self._selected_toc_section_id()
        new_sid = self._structure_session.demote_section(sid)
        if new_sid:
            self._after_toc_mutated(select_id=new_sid)

    def _on_toc_move(self, delta):
        if self._structure_session is None:
            return
        sid = self._selected_toc_section_id()
        new_sid = self._structure_session.move_section(sid, delta)
        if new_sid:
            self._after_toc_mutated(select_id=new_sid)

    def _on_toc_delete(self):
        if self._structure_session is None:
            return
        sid = self._selected_toc_section_id()
        if self._structure_session.delete_section(sid, remove_orphan_binaries=True):
            self._after_toc_mutated(select_id="")

    def _on_toc_undo(self):
        if self._structure_session is None:
            return
        if self._structure_session.undo():
            self._after_toc_mutated(select_id="")
