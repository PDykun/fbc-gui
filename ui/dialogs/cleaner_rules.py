"""Диалог управления встроенными и пользовательскими правилами Чистильщика книг."""

import os
import uuid

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from core.fb2.cleaner_rules import (
    export_user_cleaner_rules,
    import_user_cleaner_rules,
    is_safe_regex_pattern,
    load_cleaner_rules,
    save_user_cleaner_rules,
    test_cleaner_rule_pattern,
)
from core.i18n import LOCALE, tr
from ui.dialogs.common import (
    ItemViewCheckboxProxyStyle,
    apply_themed_dialog_style,
    show_themed_message,
)


class CleanerRulesDialog(QDialog):
    """Менеджер правил Чистильщика книг (встроенные переопределения + пользовательские regex-правила)."""

    def __init__(self, parent=None, *, bundled_rules_path=None, user_rules_path=None):
        super().__init__(parent)
        self._bundled_rules_path = bundled_rules_path
        self._user_rules_path = user_rules_path
        self._updating_ui = False
        self._entries = []
        self._builtin_defaults = {}
        self.rules_saved = False

        self.setWindowTitle(tr("cleaner_rules.title"))
        apply_themed_dialog_style(self, parent)
        self.setModal(True)
        self.setMinimumSize(860, 560)
        self.resize(940, 620)

        self._build_ui()
        self._reload_from_disk()

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(14)

        card = QFrame()
        card.setObjectName("SectionCard")
        c_lay = QVBoxLayout(card)
        c_lay.setContentsMargins(18, 16, 18, 16)
        c_lay.setSpacing(12)

        hdr = QLabel(tr("cleaner_rules.title").upper())
        hdr.setObjectName("SectionHeader")
        c_lay.addWidget(hdr)

        btn_min_policy = QSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)

        toolbar = QHBoxLayout()
        toolbar.setSpacing(8)

        self.btn_add = QPushButton(tr("cleaner_rules.btn_add"))
        self.btn_add.setSizePolicy(btn_min_policy)
        self.btn_add.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_add.clicked.connect(self._on_add_rule)
        toolbar.addWidget(self.btn_add)

        self.btn_delete = QPushButton(tr("cleaner_rules.btn_delete"))
        self.btn_delete.setSizePolicy(btn_min_policy)
        self.btn_delete.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_delete.clicked.connect(self._on_delete_rule)
        toolbar.addWidget(self.btn_delete)

        self.btn_reset_builtin = QPushButton(tr("cleaner_rules.btn_reset_builtin"))
        self.btn_reset_builtin.setSizePolicy(btn_min_policy)
        self.btn_reset_builtin.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_reset_builtin.clicked.connect(self._on_reset_builtin)
        toolbar.addWidget(self.btn_reset_builtin)

        toolbar.addStretch(1)

        self.btn_import = QPushButton(tr("cleaner_rules.btn_import"))
        self.btn_import.setSizePolicy(btn_min_policy)
        self.btn_import.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_import.clicked.connect(self._on_import_rules)
        toolbar.addWidget(self.btn_import)

        self.btn_export = QPushButton(tr("cleaner_rules.btn_export"))
        self.btn_export.setSizePolicy(btn_min_policy)
        self.btn_export.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_export.clicked.connect(self._on_export_rules)
        toolbar.addWidget(self.btn_export)

        c_lay.addLayout(toolbar)

        splitter = QSplitter(Qt.Orientation.Horizontal)

        self.rules_list = QListWidget()
        self._list_style = ItemViewCheckboxProxyStyle("Fusion")
        self._list_style.setParent(self.rules_list)
        self.rules_list.setStyle(self._list_style)
        self.rules_list.setSpacing(2)
        self.rules_list.setAlternatingRowColors(False)
        self.rules_list.itemChanged.connect(self._on_rule_item_checked)
        self.rules_list.currentRowChanged.connect(self._on_current_rule_changed)
        splitter.addWidget(self.rules_list)

        editor_pane = QWidget()
        ed_lay = QVBoxLayout(editor_pane)
        ed_lay.setContentsMargins(8, 0, 0, 0)
        ed_lay.setSpacing(10)

        self.lbl_rule_kind = QLabel("")
        self.lbl_rule_kind.setObjectName("RowDesc")
        ed_lay.addWidget(self.lbl_rule_kind)

        form = QFormLayout()
        form.setSpacing(8)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        self.edit_name = QLineEdit()
        self.edit_name.setPlaceholderText(tr("cleaner_rules.ph_name"))
        self.edit_name.textEdited.connect(self._on_editor_changed)
        form.addRow(tr("cleaner_rules.lbl_name"), self.edit_name)

        self.combo_scope = QComboBox()
        self.combo_scope.addItem(tr("inspector.cleaner_scope_paragraph"), "paragraph")
        self.combo_scope.addItem(tr("inspector.cleaner_scope_section"), "section")
        self.combo_scope.addItem(tr("inspector.cleaner_scope_chapter_tail"), "chapter_tail")
        self.combo_scope.addItem(tr("inspector.cleaner_scope_annotation"), "annotation")
        self.combo_scope.currentIndexChanged.connect(self._on_editor_changed)
        form.addRow(tr("cleaner_rules.lbl_scope"), self.combo_scope)

        self.combo_position = QComboBox()
        self.combo_position.addItem(tr("cleaner_rules.pos_any"), "any")
        self.combo_position.addItem(tr("inspector.cleaner_pos_head"), "head")
        self.combo_position.addItem(tr("inspector.cleaner_pos_tail"), "tail")
        self.combo_position.currentIndexChanged.connect(self._on_editor_changed)
        form.addRow(tr("cleaner_rules.lbl_position"), self.combo_position)

        self.combo_confidence = QComboBox()
        self.combo_confidence.addItem(tr("inspector.cleaner_conf_high"), "high")
        self.combo_confidence.addItem(tr("inspector.cleaner_conf_medium"), "medium")
        self.combo_confidence.currentIndexChanged.connect(self._on_editor_changed)
        form.addRow(tr("cleaner_rules.lbl_confidence"), self.combo_confidence)

        limits_row = QWidget()
        lim_lay = QHBoxLayout(limits_row)
        lim_lay.setContentsMargins(0, 0, 0, 0)
        lim_lay.setSpacing(8)
        self.spin_max_chars = QSpinBox()
        self.spin_max_chars.setRange(40, 20000)
        self.spin_max_chars.setSingleStep(100)
        self.spin_max_chars.valueChanged.connect(self._on_editor_changed)
        lim_lay.addWidget(self.spin_max_chars)
        lim_lay.addWidget(QLabel(tr("cleaner_rules.lbl_max_paras")))
        self.spin_max_paras = QSpinBox()
        self.spin_max_paras.setRange(1, 200)
        self.spin_max_paras.valueChanged.connect(self._on_editor_changed)
        lim_lay.addWidget(self.spin_max_paras)
        lim_lay.addStretch(1)
        form.addRow(tr("cleaner_rules.lbl_max_chars"), limits_row)

        self.edit_pattern = QLineEdit()
        self.edit_pattern.setPlaceholderText(tr("cleaner_rules.ph_pattern"))
        self.edit_pattern.textEdited.connect(self._on_editor_changed)
        form.addRow(tr("cleaner_rules.lbl_pattern"), self.edit_pattern)

        self.edit_start_pattern = QLineEdit()
        self.edit_start_pattern.setPlaceholderText(tr("cleaner_rules.ph_start_pattern"))
        self.edit_start_pattern.textEdited.connect(self._on_editor_changed)
        self.lbl_start_pattern = QLabel(tr("cleaner_rules.lbl_start_pattern"))
        form.addRow(self.lbl_start_pattern, self.edit_start_pattern)

        ed_lay.addLayout(form)

        test_hdr = QLabel(tr("cleaner_rules.sec_tester"))
        test_hdr.setObjectName("SectionHeader")
        ed_lay.addWidget(test_hdr)

        self.test_input = QPlainTextEdit()
        self.test_input.setPlaceholderText(tr("cleaner_rules.ph_test_sample"))
        self.test_input.setMinimumHeight(80)
        self.test_input.textChanged.connect(self._run_live_tester)
        ed_lay.addWidget(self.test_input, 1)

        self.lbl_test_status = QLabel("")
        self.lbl_test_status.setObjectName("RowDesc")
        self.lbl_test_status.setWordWrap(True)
        ed_lay.addWidget(self.lbl_test_status)

        splitter.addWidget(editor_pane)
        splitter.setStretchFactor(0, 10)
        splitter.setStretchFactor(1, 11)
        c_lay.addWidget(splitter, 1)

        root.addWidget(card, 1)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        btn_row.addStretch(1)

        self.btn_cancel = QPushButton(tr("common.cancel"))
        self.btn_cancel.setSizePolicy(btn_min_policy)
        self.btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_cancel.clicked.connect(self.reject)
        btn_row.addWidget(self.btn_cancel)

        self.btn_save = QPushButton(tr("common.save"))
        self.btn_save.setObjectName("AccentButton")
        self.btn_save.setProperty("variant", "primary")
        self.btn_save.setSizePolicy(btn_min_policy)
        self.btn_save.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_save.clicked.connect(self._on_save)
        btn_row.addWidget(self.btn_save)
        root.addLayout(btn_row)

    @staticmethod
    def _rule_to_dict(rule):
        return {
            "id": rule.id,
            "name_ru": rule.name_ru,
            "name_en": rule.name_en,
            "category": rule.category,
            "scope": rule.scope,
            "position": rule.position,
            "max_chars": rule.max_chars,
            "max_paragraphs": rule.max_paragraphs,
            "confidence": rule.confidence,
            "enabled": bool(rule.enabled),
            "pattern": rule.pattern,
            "start_pattern": rule.start_pattern,
            "is_builtin": bool(rule.is_builtin),
        }

    def _display_name(self, entry):
        lang = getattr(LOCALE, "lang_code", "ru") or "ru"
        if lang.startswith("ru"):
            return entry.get("name_ru") or entry.get("name_en") or entry.get("id") or ""
        return entry.get("name_en") or entry.get("name_ru") or entry.get("id") or ""

    def _format_list_label(self, entry):
        conf_badge = "●" if entry.get("confidence") == "high" else "○"
        kind_tag = tr("cleaner_rules.badge_builtin") if entry.get("is_builtin") else tr("cleaner_rules.badge_custom")
        return f"{conf_badge} {self._display_name(entry)}  [{kind_tag}]"

    def _reload_from_disk(self, select_id=""):
        defaults = load_cleaner_rules(bundled_path=self._bundled_rules_path, user_rules_path=None)
        self._builtin_defaults = {r.id: r for r in defaults}
        merged = load_cleaner_rules(
            bundled_path=self._bundled_rules_path,
            user_rules_path=self._user_rules_path,
        )
        self._entries = [self._rule_to_dict(r) for r in merged]
        self._populate_list(select_id=select_id)

    def _populate_list(self, select_id=""):
        self._updating_ui = True
        try:
            self.rules_list.clear()
            target_row = 0 if self._entries else -1
            for idx, entry in enumerate(self._entries):
                item = QListWidgetItem(self._format_list_label(entry))
                item.setData(Qt.ItemDataRole.UserRole, entry["id"])
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(
                    Qt.CheckState.Checked if entry.get("enabled", True) else Qt.CheckState.Unchecked
                )
                self.rules_list.addItem(item)
                if select_id and entry["id"] == select_id:
                    target_row = idx
            if target_row >= 0:
                self.rules_list.setCurrentRow(target_row)
        finally:
            self._updating_ui = False
        self._load_editor_for_row(self.rules_list.currentRow())

    def _current_entry(self):
        row = self.rules_list.currentRow()
        if 0 <= row < len(self._entries):
            return self._entries[row]
        return None

    def _on_rule_item_checked(self, item):
        if self._updating_ui or item is None:
            return
        row = self.rules_list.row(item)
        if 0 <= row < len(self._entries):
            self._entries[row]["enabled"] = item.checkState() == Qt.CheckState.Checked

    def _on_current_rule_changed(self, row):
        if self._updating_ui:
            return
        self._load_editor_for_row(row)

    def _load_editor_for_row(self, row):
        self._updating_ui = True
        try:
            entry = self._entries[row] if (0 <= row < len(self._entries)) else None
            has_entry = entry is not None
            is_custom = bool(entry and not entry.get("is_builtin", True))
            self.btn_delete.setEnabled(is_custom)

            for w in (
                self.edit_name,
                self.combo_scope,
                self.combo_position,
                self.spin_max_chars,
                self.spin_max_paras,
                self.edit_pattern,
                self.edit_start_pattern,
            ):
                w.setEnabled(is_custom)
            self.combo_confidence.setEnabled(has_entry)
            self.test_input.setEnabled(has_entry)

            if not entry:
                self.lbl_rule_kind.setText("")
                self.edit_name.setText("")
                self.edit_pattern.setText("")
                self.edit_start_pattern.setText("")
                self.lbl_test_status.setText("")
                return

            kind_desc = (
                tr("cleaner_rules.desc_builtin")
                if entry.get("is_builtin")
                else tr("cleaner_rules.desc_custom")
            )
            self.lbl_rule_kind.setText(kind_desc)
            self.edit_name.setText(self._display_name(entry))

            s_idx = self.combo_scope.findData(entry.get("scope", "paragraph"))
            if s_idx >= 0:
                self.combo_scope.setCurrentIndex(s_idx)
            p_idx = self.combo_position.findData(entry.get("position", "any"))
            if p_idx >= 0:
                self.combo_position.setCurrentIndex(p_idx)
            c_idx = self.combo_confidence.findData(entry.get("confidence", "medium"))
            if c_idx >= 0:
                self.combo_confidence.setCurrentIndex(c_idx)

            self.spin_max_chars.setValue(int(entry.get("max_chars", 600)))
            self.spin_max_paras.setValue(int(entry.get("max_paragraphs", 1)))
            self.edit_pattern.setText(entry.get("pattern", ""))
            self.edit_start_pattern.setText(entry.get("start_pattern", ""))

            is_ch_tail = entry.get("scope") == "chapter_tail"
            self.lbl_start_pattern.setVisible(is_ch_tail)
            self.edit_start_pattern.setVisible(is_ch_tail)
        finally:
            self._updating_ui = False
        self._run_live_tester()

    def _on_editor_changed(self, *_args):
        if self._updating_ui:
            return
        row = self.rules_list.currentRow()
        if not (0 <= row < len(self._entries)):
            return
        entry = self._entries[row]
        entry["confidence"] = self.combo_confidence.currentData() or "medium"

        if not entry.get("is_builtin", True):
            name_val = self.edit_name.text().strip()
            entry["name_ru"] = name_val or entry["id"]
            entry["name_en"] = name_val or entry["id"]
            entry["scope"] = self.combo_scope.currentData() or "paragraph"
            entry["position"] = self.combo_position.currentData() or "any"
            entry["max_chars"] = int(self.spin_max_chars.value())
            entry["max_paragraphs"] = int(self.spin_max_paras.value())
            entry["pattern"] = self.edit_pattern.text().strip()
            entry["start_pattern"] = (
                self.edit_start_pattern.text().strip()
                if entry["scope"] == "chapter_tail"
                else ""
            )
            is_ch_tail = entry["scope"] == "chapter_tail"
            self.lbl_start_pattern.setVisible(is_ch_tail)
            self.edit_start_pattern.setVisible(is_ch_tail)

        item = self.rules_list.item(row)
        if item is not None:
            self._updating_ui = True
            try:
                item.setText(self._format_list_label(entry))
            finally:
                self._updating_ui = False
        self._run_live_tester()

    def _run_live_tester(self):
        entry = self._current_entry()
        if entry is None:
            self.lbl_test_status.setText("")
            return
        pat = entry.get("pattern", "")
        start_pat = entry.get("start_pattern", "") if entry.get("scope") == "chapter_tail" else ""
        sample = self.test_input.toPlainText()
        res = test_cleaner_rule_pattern(pat, sample, start_pattern=start_pat)
        if not res["valid"]:
            self.lbl_test_status.setText(tr("cleaner_rules.test_invalid", error=res["error"]))
        elif not sample.strip():
            self.lbl_test_status.setText(tr("cleaner_rules.test_valid_empty"))
        elif res["matched"]:
            snippet = res["matches"][0] if res["matches"] else ""
            self.lbl_test_status.setText(
                tr("cleaner_rules.test_matched", count=len(res["matches"]), snippet=snippet)
            )
        else:
            self.lbl_test_status.setText(tr("cleaner_rules.test_no_match"))

    def _on_add_rule(self):
        new_id = f"custom_{uuid.uuid4().hex[:8]}"
        new_entry = {
            "id": new_id,
            "name_ru": tr("cleaner_rules.default_custom_name"),
            "name_en": tr("cleaner_rules.default_custom_name"),
            "category": "custom",
            "scope": "paragraph",
            "position": "any",
            "max_chars": 600,
            "max_paragraphs": 1,
            "confidence": "medium",
            "enabled": True,
            "pattern": "(?i)",
            "start_pattern": "",
            "is_builtin": False,
        }
        self._entries.append(new_entry)
        self._populate_list(select_id=new_id)
        self.edit_name.setFocus()
        self.edit_name.selectAll()

    def _on_delete_rule(self):
        row = self.rules_list.currentRow()
        if not (0 <= row < len(self._entries)):
            return
        if self._entries[row].get("is_builtin", True):
            return
        self._entries.pop(row)
        next_id = self._entries[min(row, len(self._entries) - 1)]["id"] if self._entries else ""
        self._populate_list(select_id=next_id)

    def _on_reset_builtin(self):
        cur = self._current_entry()
        cur_id = cur["id"] if cur else ""
        for entry in self._entries:
            if entry.get("is_builtin") and entry["id"] in self._builtin_defaults:
                default_r = self._builtin_defaults[entry["id"]]
                entry["enabled"] = bool(default_r.enabled)
                entry["confidence"] = default_r.confidence
        self._populate_list(select_id=cur_id)

    def _build_user_entries_to_save(self):
        out = []
        for idx, entry in enumerate(self._entries):
            if entry.get("is_builtin", True):
                default_r = self._builtin_defaults.get(entry["id"])
                if default_r is None:
                    continue
                if (
                    bool(entry.get("enabled", True)) != bool(default_r.enabled)
                    or entry.get("confidence", default_r.confidence) != default_r.confidence
                ):
                    out.append({
                        "id": entry["id"],
                        "enabled": bool(entry.get("enabled", True)),
                        "confidence": entry.get("confidence", default_r.confidence),
                    })
            else:
                pat = str(entry.get("pattern") or "").strip()
                ok, reason = is_safe_regex_pattern(pat)
                if not ok:
                    return None, (idx, reason)
                start_pat = str(entry.get("start_pattern") or "").strip() if entry.get("scope") == "chapter_tail" else ""
                if start_pat:
                    ok_s, reason_s = is_safe_regex_pattern(start_pat)
                    if not ok_s:
                        return None, (idx, reason_s)
                item = {
                    "id": entry["id"],
                    "name_ru": entry.get("name_ru") or entry["id"],
                    "name_en": entry.get("name_en") or entry.get("name_ru") or entry["id"],
                    "category": entry.get("category") or "custom",
                    "scope": entry.get("scope") or "paragraph",
                    "position": entry.get("position") or "any",
                    "max_chars": int(entry.get("max_chars", 600)),
                    "max_paragraphs": int(entry.get("max_paragraphs", 1)),
                    "confidence": entry.get("confidence") or "medium",
                    "enabled": bool(entry.get("enabled", True)),
                    "pattern": pat,
                }
                if start_pat:
                    item["start_pattern"] = start_pat
                out.append(item)
        return out, None

    def _on_save(self):
        if not self._user_rules_path:
            self.reject()
            return
        user_entries, err = self._build_user_entries_to_save()
        if err is not None:
            bad_idx, reason = err
            self.rules_list.setCurrentRow(bad_idx)
            self.edit_pattern.setFocus()
            show_themed_message(
                self,
                tr("common.warning"),
                tr("cleaner_rules.err_invalid_rule", name=self._display_name(self._entries[bad_idx]), error=reason),
                "warning",
            )
            return
        try:
            save_user_cleaner_rules(
                self._user_rules_path,
                user_entries,
                builtin_ids=set(self._builtin_defaults.keys()),
            )
        except Exception as e:
            show_themed_message(self, tr("common.error"), tr("cleaner_rules.err_save", e=e), "error")
            return
        self.rules_saved = True
        self.accept()

    def _on_import_rules(self):
        if not self._user_rules_path:
            return
        src_path, _ = QFileDialog.getOpenFileName(
            self,
            tr("cleaner_rules.dlg_import_title"),
            os.path.dirname(self._user_rules_path),
            "JSON (*.json)",
        )
        if not src_path:
            return
        try:
            imported, skipped = import_user_cleaner_rules(
                src_path,
                self._user_rules_path,
                bundled_path=self._bundled_rules_path,
            )
        except Exception as e:
            show_themed_message(self, tr("common.error"), tr("cleaner_rules.err_import", e=e), "error")
            return
        self._reload_from_disk()
        self.rules_saved = True
        show_themed_message(
            self,
            tr("common.success"),
            tr("cleaner_rules.msg_import_ok", imported=imported, skipped=skipped),
            "info",
        )

    def _on_export_rules(self):
        if not self._user_rules_path:
            return
        user_entries, err = self._build_user_entries_to_save()
        if err is not None:
            bad_idx, reason = err
            self.rules_list.setCurrentRow(bad_idx)
            show_themed_message(
                self,
                tr("common.warning"),
                tr("cleaner_rules.err_invalid_rule", name=self._display_name(self._entries[bad_idx]), error=reason),
                "warning",
            )
            return
        default_out = os.path.join(os.path.dirname(self._user_rules_path), "cleaner_user_rules.json")
        dest_path, _ = QFileDialog.getSaveFileName(
            self,
            tr("cleaner_rules.dlg_export_title"),
            default_out,
            "JSON (*.json)",
        )
        if not dest_path:
            return
        if not dest_path.lower().endswith(".json"):
            dest_path += ".json"
        try:
            save_user_cleaner_rules(
                self._user_rules_path,
                user_entries,
                builtin_ids=set(self._builtin_defaults.keys()),
            )
            export_user_cleaner_rules(self._user_rules_path, dest_path)
        except Exception as e:
            show_themed_message(self, tr("common.error"), tr("cleaner_rules.err_export", e=e), "error")
            return
        show_themed_message(
            self,
            tr("common.success"),
            tr("cleaner_rules.msg_export_ok", path=os.path.basename(dest_path)),
            "info",
        )
