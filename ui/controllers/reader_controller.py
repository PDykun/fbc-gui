"""Контроллер динамической вкладки «Ридер» (MTP/USB/reMarkable), дерева папок и подсветки «На ридере»."""

import os
import shutil
import threading
from dataclasses import replace as _dc_replace
from datetime import datetime

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QIcon
from PyQt6.QtWidgets import QFileDialog, QInputDialog, QMenu, QTableWidgetItem, QTreeWidgetItem

from core.fb2_processor import DEFAULT_OUTPUT_FORMAT, simulate_fbc_target
from core.fs_utils import format_bytes_human as _format_bytes_human
from core.i18n import tr
from core.logger import get_logger
from core.mtp import (
    MtpBookItem,
    MtpCancelledError,
    MtpDeviceInfo,
    MtpEntry,
    MtpPathNotFoundError,
    MtpSession,
    MtpStorageInfo,
)
from core.mtp import (
    matches_reader_keys as _matches_reader_keys,
)
from core.reader_catalog import (
    READER_FOLDER_ALL,
    READER_FOLDER_TRASH,
    ReaderCapabilities,
    ReaderFolderNode,
    book_matches_folder,
    build_reader_folder_tree,
    find_folder_node,
    normalize_reader_rel_path,
    resolve_reader_capabilities,
)
from core.reader_monitor import (
    ReaderConnectionInfo,
    ReaderDeviceMonitor,
    create_mounted_folder,
    delete_mounted_folder,
    delete_mounted_folder_book,
    detect_connected_readers_passive,
    inspect_mounted_folder_catalog,
    move_mounted_folder,
    move_mounted_folder_book,
    rename_mounted_folder,
    rename_mounted_folder_book,
    upload_mounted_folder_books,
)
from core.remarkable_driver import (
    REMARKABLE_DEFAULT_HOST,
    _parse_ssh_port,
    create_remarkable_folder_ssh,
    delete_remarkable_items_ssh,
    download_remarkable_ssh_book,
    download_remarkable_usb_web_book,
    inspect_remarkable_catalog,
    move_remarkable_items_ssh,
    rename_remarkable_item_ssh,
    restart_remarkable_xochitl_ssh,
    restore_remarkable_items_ssh,
    sync_to_remarkable_ssh,
    sync_to_remarkable_usb_web,
)
from core.settings_services import (
    evaluate_connected_device_compatibility,
    profile_to_device_family,
    record_device_preset_binding,
    resolve_device_family,
)
from core.workers import BackgroundTaskWorker
from ui.dialogs import show_themed_confirm, show_themed_message
from ui.pages import PAGE_CONVERTER_INDEX, PAGE_READER_INDEX
from ui.svg_icons import render_svg_icon

logger = get_logger("app")

_ROLE_READER_BOOK = Qt.ItemDataRole.UserRole + 10
_ROLE_FOLDER_KEY = Qt.ItemDataRole.UserRole + 20
_ROLE_FOLDER_NODE = Qt.ItemDataRole.UserRole + 21


def _format_ts(ts: int | None) -> str:
    if not ts:
        return "—"
    try:
        return datetime.fromtimestamp(int(ts)).strftime("%Y-%m-%d %H:%M")
    except (OSError, OverflowError, ValueError):
        return "—"


def _reader_proto_label(reader: ReaderConnectionInfo | None) -> str:
    if reader is None:
        return "USB"
    if reader.kind == "mtp":
        return "MTP"
    if reader.kind == "remarkable":
        return "reMarkable"
    return "USB"


class _NumericTableItem(QTableWidgetItem):
    """Ячейка таблицы с числовой сортировкой по UserRole."""

    def __lt__(self, other):
        a = self.data(Qt.ItemDataRole.UserRole)
        b = other.data(Qt.ItemDataRole.UserRole) if other is not None else None
        if isinstance(a, (int, float)) and isinstance(b, (int, float)):
            return a < b
        return super().__lt__(other)


class ReaderController:
    """Контроллер вкладки «Ридер», событийного монитора подключения и подсветки книг «На ридере»."""

    def _detect_readers_passive(self, cancel_event=None):
        rm_host = str(
            (getattr(self, "app_settings", None) or {}).get("remarkable_host") or REMARKABLE_DEFAULT_HOST
        ).strip()
        return detect_connected_readers_passive(cancel_event=cancel_event, remarkable_host=rm_host)

    def init_reader_monitor(self, start_watcher: bool = True):
        """Запускает пассивный событийный монитор подключения ридеров (0% CPU в простое)."""
        self._connected_readers: list[ReaderConnectionInfo] = []
        self._reader_books: list[MtpBookItem] = []
        self._reader_folders: list[MtpEntry] = []
        self._reader_folder_tree_nodes: tuple[ReaderFolderNode, ...] = ()
        self._reader_selected_folder_key: str = READER_FOLDER_ALL
        self._reader_capabilities: ReaderCapabilities = ReaderCapabilities()
        self._reader_book_match_keys: set[str] = set()
        self._reader_loaded_signature: tuple | None = None
        self._reader_scan_worker = None
        self._reader_scan_cancel = None
        self._reader_op_worker = None
        self._reader_op_cancel = None
        self._last_converter_compat_report = None
        self._last_reader_compat_report = None

        monitor = getattr(self, "_reader_monitor", None)
        if monitor is None:
            monitor = ReaderDeviceMonitor(parent=self, detector=self._detect_readers_passive)
            monitor.readers_changed.connect(self._on_connected_readers_changed)
            self._reader_monitor = monitor
        if start_watcher:
            monitor.start(initial_scan=True)
        self._update_reader_nav_visibility()
        self._update_device_mismatch_banners()

    def stop_reader_monitor(self):
        self.cancel_reader_scan()
        monitor = getattr(self, "_reader_monitor", None)
        if monitor is not None:
            monitor.stop()

    def is_reader_highlight_enabled(self) -> bool:
        return str(self.app_settings.get("reader_highlight_existing", "true")).strip().lower() == "true"

    def on_reader_highlight_toggled(self, checked: bool):
        self.app_settings["reader_highlight_existing"] = "true" if checked else "false"
        self.save_app_settings()
        self._refresh_reader_highlights_everywhere()

    def _is_transliterate_enabled(self) -> bool:
        return str(self.app_settings.get("file_name_transliterate", "false")).strip().lower() == "true"

    def is_converter_book_on_reader(self, data: dict) -> bool:
        """Возвращает True, если книга из очереди Конвертера уже присутствует на ридере."""
        keys = getattr(self, "_reader_book_match_keys", None)
        if not keys or not self.is_reader_highlight_enabled() or not isinstance(data, dict):
            return False
        translit = self._is_transliterate_enabled()
        meta = data.get("meta")
        if isinstance(meta, dict):
            target_name = self.simulate_fbc_target(meta)
            if _matches_reader_keys(target_name, keys, transliterate=translit):
                return True
        disp = data.get("display_name") or os.path.basename(str(data.get("path") or ""))
        if _matches_reader_keys(disp, keys, transliterate=translit):
            return True
        return False

    def is_library_book_on_reader(self, book_row: dict) -> bool:
        """Возвращает True, если книга из Библиотеки INPX совпадает с книгой на ридере."""
        keys = getattr(self, "_reader_book_match_keys", None)
        if not keys or not self.is_reader_highlight_enabled() or not isinstance(book_row, dict):
            return False
        translit = self._is_transliterate_enabled()
        author_raw = str(book_row.get("author") or "").split(",")[0].strip()
        parts = author_raw.split()
        meta = {
            "last": parts[0] if len(parts) >= 1 else "",
            "first": parts[1] if len(parts) >= 2 else "",
            "mid": parts[2] if len(parts) >= 3 else "",
            "series": str(book_row.get("series") or "").strip(),
            "num": str(book_row.get("serno") or "").strip(),
            "title": str(book_row.get("title") or "").strip(),
        }
        target_name = simulate_fbc_target(
            meta,
            self.app_settings.get("output_format", DEFAULT_OUTPUT_FORMAT),
            self.app_settings.get("filename_mode", "default"),
            self.app_settings.get("filename_tokens"),
        )
        if _matches_reader_keys(target_name, keys, transliterate=translit):
            return True
        title = meta["title"]
        if _matches_reader_keys(title, keys, transliterate=translit):
            return True
        return False

    def is_online_book_on_reader(self, book) -> bool:
        """Возвращает True, если книга из сетевой библиотеки совпадает с книгой на ридере."""
        keys = getattr(self, "_reader_book_match_keys", None)
        if not keys or not self.is_reader_highlight_enabled() or book is None:
            return False
        translit = self._is_transliterate_enabled()
        authors = getattr(book, "authors", None) or []
        author_raw = str(authors[0] if authors else getattr(book, "author_display", "") or "").split(",")[0].strip()
        parts = author_raw.split()
        meta = {
            "last": parts[0] if len(parts) >= 1 else "",
            "first": parts[1] if len(parts) >= 2 else "",
            "mid": parts[2] if len(parts) >= 3 else "",
            "series": str(getattr(book, "series", "") or "").strip(),
            "num": str(getattr(book, "series_index", "") or "").strip(),
            "title": str(getattr(book, "title", "") or "").strip(),
        }
        target_name = simulate_fbc_target(
            meta,
            self.app_settings.get("output_format", DEFAULT_OUTPUT_FORMAT),
            self.app_settings.get("filename_mode", "default"),
            self.app_settings.get("filename_tokens"),
        )
        if _matches_reader_keys(target_name, keys, transliterate=translit):
            return True
        local_path = str(getattr(book, "local_path", "") or "").strip()
        if local_path and _matches_reader_keys(os.path.basename(local_path), keys, transliterate=translit):
            return True
        title = meta["title"]
        if title and _matches_reader_keys(title, keys, transliterate=translit):
            return True
        return False

    def _get_reader_highlight_color(self) -> QColor:
        tokens = getattr(self, "_current_theme_tokens", None) or {}
        mode = getattr(self, "_current_eff_mode", "dark")
        fallback = "#4CC38A" if mode == "dark" else "#1F8A56"
        return QColor(tokens.get("status_ok") or fallback)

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

    def _get_device_profile_label(self, profile_key: str) -> str:
        prof_key = str(profile_key or "custom").strip().lower()
        prof_i18n_key = f"settings.opt_profile_{prof_key}"
        label = tr(prof_i18n_key)
        return tr("settings.opt_profile_custom") if label == prof_i18n_key else label

    def _get_sync_mode_label(self, mode: str) -> str:
        mode_key = str(mode or "mtp").strip().lower()
        i18n_key = f"settings.opt_sync_{mode_key}"
        label = tr(i18n_key)
        return mode_key if label == i18n_key else label

    def _record_active_device_preset_binding(self, preset_name: str) -> bool:
        clean_name = str(preset_name or "").strip()
        if not clean_name:
            return False
        readers = getattr(self, "_connected_readers", None) or []
        if not readers:
            return False
        active_fam = profile_to_device_family(self.app_settings.get("device_profile", "custom"))
        if not active_fam:
            return False
        candidates = []
        active = self._get_active_reader()
        if active is not None:
            candidates.append(active)
        for r in readers:
            if r not in candidates:
                candidates.append(r)
        for dev in candidates:
            if resolve_device_family(dev) == active_fam:
                return record_device_preset_binding(self.app_settings, dev, clean_name)
        return False

    def _format_mismatch_report(self, report, *, page_prefix: str) -> tuple[str, str]:
        preset_name = (
            (self.app_settings.get("active_user_preset") or "").strip()
            or tr("settings.preset_option_none")
        )
        if report.reason == "sync_mode_mismatch":
            msg = tr(
                f"{page_prefix}.mismatch_sync_mode",
                device=report.connected_device_name,
                mode=self._get_sync_mode_label(report.active_sync_mode),
            )
        else:
            msg = tr(
                f"{page_prefix}.mismatch_profile",
                device=report.connected_device_name,
                profile=self._get_device_profile_label(report.active_profile),
                preset=preset_name,
            )
        btn_txt = ""
        if report.recommended_kind == "preset" and report.recommended_label:
            btn_txt = tr(f"{page_prefix}.btn_switch_target", target=report.recommended_label)
        elif report.recommended_kind == "profile" and report.recommended_value:
            btn_txt = tr(
                f"{page_prefix}.btn_switch_target",
                target=self._get_device_profile_label(report.recommended_value),
            )
        return msg, btn_txt

    def _update_device_mismatch_banners(self):
        settings = getattr(self, "app_settings", None) or {}
        preset_name = (settings.get("active_user_preset") or "").strip() or tr("settings.preset_option_none")
        device_label = self._get_device_profile_label(settings.get("device_profile", "custom"))
        if hasattr(self, "lbl_reader_profile_info"):
            self.lbl_reader_profile_info.setText(
                tr("reader.profile_info", preset=preset_name, device=device_label)
            )

        readers = getattr(self, "_connected_readers", None) or []
        presets = self._list_presets_with_profiles() if hasattr(self, "_list_presets_with_profiles") else []

        conv_report = evaluate_connected_device_compatibility(
            readers,
            settings,
            available_presets=presets,
        )
        self._last_converter_compat_report = conv_report
        if hasattr(self, "converter_mismatch_bar"):
            if conv_report.status == "mismatch":
                msg, btn_txt = self._format_mismatch_report(conv_report, page_prefix="converter")
                if hasattr(self, "lbl_converter_mismatch"):
                    self.lbl_converter_mismatch.setText(msg)
                if hasattr(self, "btn_converter_mismatch_switch"):
                    self.btn_converter_mismatch_switch.setText(btn_txt)
                    self.btn_converter_mismatch_switch.setVisible(bool(btn_txt))
                self.converter_mismatch_bar.setVisible(True)
            else:
                self.converter_mismatch_bar.setVisible(False)

        active = self._get_active_reader()
        if active is not None:
            reader_report = evaluate_connected_device_compatibility(
                readers,
                settings,
                active_device=active,
                available_presets=presets,
            )
        else:
            reader_report = evaluate_connected_device_compatibility([], settings)
        prev_reader_status = getattr(getattr(self, "_last_reader_compat_report", None), "status", None)
        self._last_reader_compat_report = reader_report
        if hasattr(self, "reader_mismatch_bar"):
            if reader_report.status == "mismatch":
                msg, btn_txt = self._format_mismatch_report(reader_report, page_prefix="reader")
                if hasattr(self, "lbl_reader_mismatch"):
                    self.lbl_reader_mismatch.setText(msg)
                if hasattr(self, "btn_reader_mismatch_switch"):
                    self.btn_reader_mismatch_switch.setText(btn_txt)
                    self.btn_reader_mismatch_switch.setVisible(bool(btn_txt))
                self.reader_mismatch_bar.setVisible(True)
            else:
                self.reader_mismatch_bar.setVisible(False)

        if prev_reader_status != reader_report.status and getattr(self, "_reader_book_match_keys", None):
            self._refresh_reader_highlights_everywhere()

    def switch_profile_for_connected_device(self, source: str = "converter", *, show_toast: bool = True) -> bool:
        readers = getattr(self, "_connected_readers", None) or []
        presets = self._list_presets_with_profiles() if hasattr(self, "_list_presets_with_profiles") else []
        active = self._get_active_reader() if source == "reader" else None
        report = evaluate_connected_device_compatibility(
            readers,
            self.app_settings,
            active_device=active,
            available_presets=presets,
        )
        if report.recommended_kind == "preset" and report.recommended_value:
            if hasattr(self, "apply_preset_by_name"):
                return bool(self.apply_preset_by_name(report.recommended_value, show_alert=show_toast))
            return False
        if report.recommended_kind == "profile" and report.recommended_value:
            if hasattr(self, "on_device_profile_changed"):
                self.on_device_profile_changed(report.recommended_value)
                if show_toast:
                    target_lbl = self._get_device_profile_label(report.recommended_value)
                    msg = tr("reader.msg_profile_switched", target=target_lbl)
                    if hasattr(self, "show_toast"):
                        self.show_toast(msg, kind="success")
                    else:
                        show_themed_message(self, tr("common.success"), msg, "info")
                return True
        return False

    def get_reader_highlight_tooltip(self) -> str:
        active = self._get_active_reader()
        if active is None:
            return tr("reader.tooltip_on_reader")
        rep = getattr(self, "_last_reader_compat_report", None)
        if rep is not None and rep.status == "mismatch":
            return tr(
                "reader.tooltip_on_reader_mismatch",
                device=active.name,
                profile=self._get_device_profile_label(rep.active_profile),
            )
        return tr("reader.tooltip_on_reader_device", device=active.name)

    def _refresh_reader_highlights_everywhere(self):
        if hasattr(self, "_refresh_converter_reader_highlights"):
            self._refresh_converter_reader_highlights()
        if hasattr(self, "_refresh_library_reader_highlights"):
            self._refresh_library_reader_highlights()
        if hasattr(self, "_refresh_online_library_reader_highlights"):
            self._refresh_online_library_reader_highlights()

    # --- Видимость вкладки и реакция на подключение / отключение ---

    def _update_reader_nav_visibility(self):
        readers = getattr(self, "_connected_readers", None) or []
        visible = len(readers) > 0
        btn = getattr(self, "nav_buttons", {}).get(PAGE_READER_INDEX)
        if btn is not None:
            btn.setVisible(visible)
            if visible:
                btn.setText(f"{tr('nav.reader')} ●")
                btn.setToolTip(", ".join(r.name for r in readers))
            else:
                btn.setText(tr("nav.reader"))
                btn.setToolTip("")
        if not visible and hasattr(self, "pages") and self.pages.currentIndex() == PAGE_READER_INDEX:
            self.switch_page(PAGE_CONVERTER_INDEX)

    def _on_connected_readers_changed(self, readers: list):
        self._connected_readers = list(readers or [])
        if hasattr(self, "reader_connected"):
            self.reader_connected.emit(list(self._connected_readers))
        self._update_reader_nav_visibility()
        self._sync_reader_device_selector()
        self._update_device_mismatch_banners()

        if not self._connected_readers:
            self.cancel_reader_scan(cancel_ops=False)
            self._reader_books = []
            self._reader_folders = []
            self._reader_folder_tree_nodes = ()
            self._reader_selected_folder_key = READER_FOLDER_ALL
            self._reader_capabilities = ReaderCapabilities()
            self._reader_book_match_keys = set()
            self._reader_loaded_signature = None
            self._populate_reader_folder_tree([], [])
            self._populate_reader_table([])
            if hasattr(self, "lbl_reader_title"):
                self.lbl_reader_title.setText(tr("reader.title_empty"))
            if hasattr(self, "lbl_reader_storage"):
                self.lbl_reader_storage.setText(tr("reader.storage_unknown"))
            if hasattr(self, "reader_storage_bar"):
                self.reader_storage_bar.setVisible(False)
            if hasattr(self, "lbl_reader_status"):
                self.lbl_reader_status.setText(tr("reader.status_disconnected"))
            self._refresh_reader_highlights_everywhere()
            return

        # Если вкладка «Ридер» уже открыта пользователем — подгружаем новое устройство автоматически
        if hasattr(self, "pages") and self.pages.currentIndex() == PAGE_READER_INDEX:
            self.refresh_reader_books(force=False)

    def _sync_reader_device_selector(self):
        readers = getattr(self, "_connected_readers", None) or []
        if not hasattr(self, "reader_device_combo"):
            return
        cur_id = self.reader_device_combo.currentData()
        self.reader_device_combo.blockSignals(True)
        try:
            self.reader_device_combo.clear()
            for r in readers:
                proto = _reader_proto_label(r)
                self.reader_device_combo.addItem(f"{r.name} ({proto})", r.identity_key)
            if cur_id is not None:
                idx = self.reader_device_combo.findData(cur_id)
                if idx >= 0:
                    self.reader_device_combo.setCurrentIndex(idx)
            self.reader_device_combo.setVisible(len(readers) > 1)
        finally:
            self.reader_device_combo.blockSignals(False)

        active = self._get_active_reader()
        if active is not None:
            proto = _reader_proto_label(active)
            if hasattr(self, "lbl_reader_title"):
                self.lbl_reader_title.setText(f"{active.name} ({proto})")
            caps = resolve_reader_capabilities(
                active.kind,
                getattr(self, "app_settings", None),
            )
            self._reader_capabilities = caps
            is_mtp = active.kind == "mtp"
            can_delete = bool(caps.can_delete_books)
            show_sidecars = can_delete and active.kind != "remarkable"
            if hasattr(self, "lbl_reader_scope"):
                self.lbl_reader_scope.setVisible(is_mtp)
            if hasattr(self, "reader_scope_combo"):
                self.reader_scope_combo.setVisible(is_mtp)
            if hasattr(self, "chk_reader_delete_sidecars"):
                self.chk_reader_delete_sidecars.setVisible(show_sidecars)
            if hasattr(self, "btn_reader_delete"):
                self.btn_reader_delete.setVisible(can_delete)
            in_trash = getattr(self, "_reader_selected_folder_key", "") == READER_FOLDER_TRASH
            if hasattr(self, "btn_reader_upload"):
                self.btn_reader_upload.setVisible(bool(caps.can_upload_books))
            if hasattr(self, "btn_reader_download"):
                self.btn_reader_download.setVisible(bool(caps.can_download_books))
            if hasattr(self, "btn_reader_new_folder"):
                self.btn_reader_new_folder.setVisible(bool(caps.can_manage_folders))
            if hasattr(self, "btn_reader_reload_ui"):
                self.btn_reader_reload_ui.setVisible(bool(caps.requires_ui_reload))
            if hasattr(self, "btn_reader_restore"):
                self.btn_reader_restore.setVisible(bool(caps.has_trash and in_trash))
            if hasattr(self, "reader_table"):
                self.reader_table.setDragEnabled(bool(caps.can_move_books) and not (caps.has_trash and in_trash))

    def _get_active_reader(self) -> ReaderConnectionInfo | None:
        readers = getattr(self, "_connected_readers", None) or []
        if not readers:
            return None
        if hasattr(self, "reader_device_combo") and self.reader_device_combo.count() > 0:
            key = self.reader_device_combo.currentData()
            for r in readers:
                if r.identity_key == key:
                    return r
        return readers[0]

    def _get_active_reader_capabilities(self) -> ReaderCapabilities:
        active = self._get_active_reader()
        if active is not None:
            return resolve_reader_capabilities(active.kind, getattr(self, "app_settings", None))
        return getattr(self, "_reader_capabilities", None) or ReaderCapabilities()

    def _get_selected_mtp_device_id(self) -> str | None:
        active = self._get_active_reader()
        if active is not None and active.kind == "mtp" and active.device_id:
            return active.device_id
        return None

    def _get_reader_scan_root(self) -> str:
        scope = self.reader_scope_combo.currentData() if hasattr(self, "reader_scope_combo") else "target"
        if scope == "documents":
            return "documents"
        target = str(self.app_settings.get("device_sync_target", "documents/books") or "").strip().strip("/\\")
        return target or "documents/books"

    def on_reader_page_opened(self):
        self._sync_reader_device_selector()
        if hasattr(self, "_sync_quick_preset_combos"):
            self._sync_quick_preset_combos(selected_name=self.app_settings.get("active_user_preset", ""))
        self._update_device_mismatch_banners()
        if hasattr(self, "chk_reader_highlight"):
            self.chk_reader_highlight.blockSignals(True)
            self.chk_reader_highlight.setChecked(self.is_reader_highlight_enabled())
            self.chk_reader_highlight.blockSignals(False)
        if self._get_active_reader() is not None:
            self.refresh_reader_books(force=False)

    def on_reader_device_selected(self, _index: int):
        self._sync_reader_device_selector()
        self._update_device_mismatch_banners()
        self.refresh_reader_books(force=True)

    def on_reader_scope_changed(self, _index: int):
        if hasattr(self, "pages") and self.pages.currentIndex() == PAGE_READER_INDEX:
            self.refresh_reader_books(force=True)

    # --- Дерево папок и навигация по папкам ридера ---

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

        name, ok = QInputDialog.getText(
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
                create_remarkable_folder_ssh(clean_name, parent_id=parent_id, settings=cfg_snap)
                return clean_name
            mtp_parent = f"{scan_root}/{parent_rel}" if parent_rel else scan_root
            with MtpSession(device_id=reader.device_id) as mtp:
                mtp.create_folder(clean_name, parent_path=mtp_parent)
            return clean_name

        worker = BackgroundTaskWorker(_work, parent=self)
        self._reader_op_worker = worker

        def _on_done(res, err, w=worker):
            if getattr(self, "_reader_op_worker", None) is w:
                self._reader_op_worker = None
            if getattr(self, "_closing", False):
                return
            self._set_reader_busy(False)
            if err is not None:
                show_themed_message(self, tr("common.error"), tr("reader.err_folder_op", e=err), "error")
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

        new_name, ok = QInputDialog.getText(
            self,
            tr("reader.dlg_rename_folder_title"),
            tr("reader.dlg_rename_folder_prompt"),
            text=node.name,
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
            rename_remarkable_item_ssh(node.object_id, clean_name, settings=cfg_snap)
            return "", new_rel

        worker = BackgroundTaskWorker(_work, parent=self)
        self._reader_op_worker = worker

        def _on_done(res, err, w=worker):
            if getattr(self, "_reader_op_worker", None) is w:
                self._reader_op_worker = None
            if getattr(self, "_closing", False):
                return
            self._set_reader_busy(False)
            if err is not None:
                show_themed_message(self, tr("common.error"), tr("reader.err_folder_op", e=err), "error")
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
        chosen_label, ok = QInputDialog.getItem(
            self,
            tr("reader.dlg_move_folder_title"),
            tr("reader.dlg_move_folder_prompt", name=node.name),
            labels,
            0,
            False,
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
            move_remarkable_items_ssh([node.object_id], parent_id=target_id, settings=cfg_snap)
            return "", new_rel

        worker = BackgroundTaskWorker(_work, parent=self)
        self._reader_op_worker = worker

        def _on_done(res, err, w=worker):
            if getattr(self, "_reader_op_worker", None) is w:
                self._reader_op_worker = None
            if getattr(self, "_closing", False):
                return
            self._set_reader_busy(False)
            if err is not None:
                show_themed_message(self, tr("common.error"), tr("reader.err_folder_op", e=err), "error")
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

        if not show_themed_confirm(self, tr("common.warning"), confirm_txt):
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
                delete_remarkable_items_ssh([node.object_id], permanent=False, settings=cfg_snap)
                return True
            if not node.object_id:
                raise RuntimeError(tr("reader.err_folder_op", e="missing MTP folder object_id"))
            with MtpSession(device_id=reader.device_id) as mtp:
                mtp.delete_object(node.object_id, recursive=True)
            return False

        worker = BackgroundTaskWorker(_work, parent=self)
        self._reader_op_worker = worker

        def _on_done(trashed, err, w=worker):
            if getattr(self, "_reader_op_worker", None) is w:
                self._reader_op_worker = None
            if getattr(self, "_closing", False):
                return
            self._set_reader_busy(False)
            if err is not None:
                show_themed_message(self, tr("common.error"), tr("reader.err_folder_op", e=err), "error")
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

    def restart_remarkable_ui(self) -> bool:
        """Перезапускает интерфейс xochitl на reMarkable по SSH."""
        if self._is_reader_op_running():
            return False
        reader = self._get_active_reader()
        caps = self._get_active_reader_capabilities()
        if reader is None or not caps.requires_ui_reload:
            return False
        if not show_themed_confirm(self, tr("common.warning"), tr("reader.confirm_reload_ui")):
            return False
        if getattr(self, "_closing", False) or self._is_reader_op_running():
            return False

        cfg_snap = dict(getattr(self, "app_settings", None) or {})
        self._set_reader_busy(True)
        if hasattr(self, "lbl_reader_status"):
            self.lbl_reader_status.setText(tr("reader.status_reloading_ui"))

        worker = BackgroundTaskWorker(
            lambda: restart_remarkable_xochitl_ssh(settings=cfg_snap),
            parent=self,
        )
        self._reader_op_worker = worker

        def _on_done(_res, err, w=worker):
            if getattr(self, "_reader_op_worker", None) is w:
                self._reader_op_worker = None
            if getattr(self, "_closing", False):
                return
            self._set_reader_busy(False)
            self.apply_reader_filter()
            if err is not None:
                show_themed_message(self, tr("common.error"), tr("reader.err_reload_ui", e=err), "error")
                return
            if hasattr(self, "show_toast"):
                self.show_toast(tr("reader.msg_reload_ui_ok"), kind="success")

        worker.finished_task.connect(_on_done)
        worker.finished.connect(worker.deleteLater)
        worker.start()
        return True

    # --- Фоновая загрузка списка книг и папок с ридера ---

    def cancel_reader_scan(self, _checked=False, *, cancel_ops: bool = True):
        attrs = ("_reader_scan_cancel", "_reader_op_cancel") if cancel_ops else ("_reader_scan_cancel",)
        for attr in attrs:
            ev = getattr(self, attr, None)
            if ev is not None:
                ev.set()

    def _is_reader_op_running(self) -> bool:
        for attr in ("_reader_scan_worker", "_reader_op_worker"):
            w = getattr(self, attr, None)
            if w is not None:
                try:
                    if w.isRunning():
                        return True
                except RuntimeError:
                    pass
        return False

    def _set_reader_busy(self, busy: bool):
        if hasattr(self, "btn_reader_refresh"):
            self.btn_reader_refresh.setEnabled(not busy)
        if hasattr(self, "btn_reader_cancel"):
            self.btn_reader_cancel.setVisible(busy)
        if hasattr(self, "reader_scope_combo"):
            self.reader_scope_combo.setEnabled(not busy)
        if hasattr(self, "reader_device_combo"):
            self.reader_device_combo.setEnabled(not busy)
        if hasattr(self, "btn_reader_new_folder"):
            self.btn_reader_new_folder.setEnabled(not busy)
        if hasattr(self, "btn_reader_reload_ui"):
            self.btn_reader_reload_ui.setEnabled(not busy)
        if hasattr(self, "btn_reader_upload"):
            self.btn_reader_upload.setEnabled(not busy)
        if busy:
            if hasattr(self, "btn_reader_delete"):
                self.btn_reader_delete.setEnabled(False)
            if hasattr(self, "btn_reader_download"):
                self.btn_reader_download.setEnabled(False)
            if hasattr(self, "btn_reader_restore"):
                self.btn_reader_restore.setEnabled(False)
        else:
            self.on_reader_selection_changed()

    def refresh_reader_books(self, force: bool = True):
        reader = self._get_active_reader()
        if reader is None:
            return
        cfg_snap = dict(getattr(self, "app_settings", None) or {})
        if reader.kind == "mtp":
            scan_root = self._get_reader_scan_root()
        elif reader.kind == "remarkable":
            rm_transport = str(cfg_snap.get("remarkable_transport") or "usb_web").strip().lower()
            rm_host = str(cfg_snap.get("remarkable_host") or REMARKABLE_DEFAULT_HOST).strip()
            scan_root = f"remarkable:{rm_transport}:{rm_host}"
        else:
            scan_root = reader.path
        sig = (reader.identity_key, scan_root)
        if not force and getattr(self, "_reader_loaded_signature", None) == sig and self._reader_books is not None:
            return

        if self._is_reader_op_running():
            return

        cancel_ev = threading.Event()
        self._reader_scan_cancel = cancel_ev
        self._set_reader_busy(True)
        if hasattr(self, "lbl_reader_status"):
            self.lbl_reader_status.setText(tr("reader.status_loading", name=reader.name))

        def _work():
            if reader.kind == "folder":
                dev_info, books, folders = inspect_mounted_folder_catalog(reader, cancel_event=cancel_ev)
                return {"dev_info": dev_info, "books": books, "folders": folders, "sig": sig}
            if reader.kind == "remarkable":
                dev_info, books, folders = inspect_remarkable_catalog(
                    reader.name,
                    reader.device_id,
                    settings=cfg_snap,
                    cancel_event=cancel_ev,
                )
                return {"dev_info": dev_info, "books": books, "folders": folders, "sig": sig}
            with MtpSession(device_id=reader.device_id) as mtp:
                dev_info = mtp.get_device_info()
                try:
                    books, folders = mtp.list_books_and_folders(scan_root, recursive=True, cancel_event=cancel_ev)
                except MtpPathNotFoundError:
                    # Если целевая подпапка (например documents/books) ещё не создана — пробуем documents
                    if scan_root != "documents":
                        books, folders = mtp.list_books_and_folders("documents", recursive=True, cancel_event=cancel_ev)
                    else:
                        books, folders = [], []
                return {"dev_info": dev_info, "books": books, "folders": folders, "sig": sig}

        worker = BackgroundTaskWorker(_work, parent=self)
        self._reader_scan_worker = worker

        def _on_done(res, err, w=worker):
            if getattr(self, "_reader_scan_worker", None) is w:
                self._reader_scan_worker = None
            if getattr(self, "_closing", False):
                return
            self._set_reader_busy(False)
            if err is not None:
                if isinstance(err, MtpCancelledError):
                    self._reader_loaded_signature = None
                    if hasattr(self, "lbl_reader_status"):
                        self.lbl_reader_status.setText(tr("reader.status_cancelled"))
                    return
                logger.warning("Ошибка чтения книг с ридера (%s): %s", reader.name, err)
                if hasattr(self, "lbl_reader_status"):
                    self.lbl_reader_status.setText(tr("reader.status_error", e=err))
                return

            dev_info = res["dev_info"]
            books = res["books"]
            folders = res.get("folders") or []
            logger.info(
                "Ридер '%s': загружено книг=%d, папок=%d (корень='%s')",
                dev_info.display_name if dev_info else reader.name,
                len(books),
                len(folders),
                scan_root,
            )
            prev_sig = getattr(self, "_reader_loaded_signature", None)
            self._reader_loaded_signature = res["sig"]
            if prev_sig != res["sig"]:
                self._reader_selected_folder_key = READER_FOLDER_ALL
            self._reader_books = list(books)
            self._reader_folders = list(folders)
            self._reader_book_match_keys = {b.match_key for b in books if b.match_key}
            self._update_reader_storage_ui(dev_info)
            self._populate_reader_folder_tree(self._reader_books, self._reader_folders)
            self._populate_reader_table(books)
            self._refresh_reader_highlights_everywhere()

        worker.finished_task.connect(_on_done)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def _update_reader_storage_ui(self, dev_info):
        if dev_info is None:
            return
        if hasattr(self, "lbl_reader_title") and dev_info.display_name:
            active = self._get_active_reader()
            proto = _reader_proto_label(active)
            self.lbl_reader_title.setText(f"{dev_info.display_name} ({proto})")
        total = dev_info.total_capacity
        free = dev_info.total_free_space
        if total > 0:
            used = max(0, total - free)
            pct = int(round((used / total) * 100))
            if hasattr(self, "lbl_reader_storage"):
                self.lbl_reader_storage.setText(
                    tr("reader.storage_info", free=_format_bytes_human(free), total=_format_bytes_human(total))
                )
            if hasattr(self, "reader_storage_bar"):
                self.reader_storage_bar.setValue(max(0, min(100, pct)))
                self.reader_storage_bar.setVisible(True)
        else:
            if hasattr(self, "lbl_reader_storage"):
                self.lbl_reader_storage.setText(tr("reader.storage_unknown"))
            if hasattr(self, "reader_storage_bar"):
                self.reader_storage_bar.setVisible(False)

    def _populate_reader_table(self, books: list[MtpBookItem]):
        if not hasattr(self, "reader_table"):
            return
        was_sorting = self.reader_table.isSortingEnabled()
        self.reader_table.setSortingEnabled(False)
        try:
            self.reader_table.setRowCount(0)
            for book in books:
                row = self.reader_table.rowCount()
                self.reader_table.insertRow(row)
                e = book.entry
                folder_rel = os.path.dirname(e.path) or "/"
                fmt_label = e.extension.lstrip(".").upper() if e.extension else "—"
                if book.sidecars:
                    fmt_label += " +"

                it_name = QTableWidgetItem(e.name)
                it_name.setData(_ROLE_READER_BOOK, book)
                if book.sidecars:
                    sc_names = ", ".join(s.name for s in book.sidecars)
                    it_name.setToolTip(tr("reader.tooltip_sidecars", files=sc_names))
                self.reader_table.setItem(row, 0, it_name)
                self.reader_table.setItem(row, 1, QTableWidgetItem(folder_rel))
                self.reader_table.setItem(row, 2, QTableWidgetItem(fmt_label))

                size_label = "—" if (e.storage_id == "remarkable" and not e.size) else _format_bytes_human(e.size)
                it_size = _NumericTableItem(size_label)
                it_size.setData(Qt.ItemDataRole.UserRole, int(e.size or 0))
                self.reader_table.setItem(row, 3, it_size)

                it_date = _NumericTableItem(_format_ts(e.modified_ts))
                it_date.setData(Qt.ItemDataRole.UserRole, int(e.modified_ts or 0))
                self.reader_table.setItem(row, 4, it_date)
        finally:
            self.reader_table.setSortingEnabled(was_sorting)
        self.apply_reader_filter()
        self.on_reader_selection_changed()

    def apply_reader_filter(self, _text=None):
        if not hasattr(self, "reader_table"):
            return
        query = (self.reader_search_edit.text() if hasattr(self, "reader_search_edit") else "").strip().lower()
        tokens = [t for t in query.split() if t]
        folder_key = getattr(self, "_reader_selected_folder_key", READER_FOLDER_ALL) or READER_FOLDER_ALL
        include_sub = self._is_reader_subfolders_included()
        folder_filtered = folder_key != READER_FOLDER_ALL

        total = self.reader_table.rowCount()
        shown = 0
        shown_bytes = 0
        for r in range(total):
            it_name = self.reader_table.item(r, 0)
            it_dir = self.reader_table.item(r, 1)
            bk = it_name.data(_ROLE_READER_BOOK) if it_name is not None else None
            visible = True
            if isinstance(bk, MtpBookItem):
                visible = book_matches_folder(bk, folder_key, include_subfolders=include_sub)
            if visible and tokens:
                hay = f"{it_name.text() if it_name else ''} {it_dir.text() if it_dir else ''}".lower()
                visible = all(tok in hay for tok in tokens)
            self.reader_table.setRowHidden(r, not visible)
            if visible:
                shown += 1
                if isinstance(bk, MtpBookItem):
                    shown_bytes += int(bk.entry.size or 0)

        if hasattr(self, "lbl_reader_status"):
            active = self._get_active_reader()
            is_filtered = bool(tokens) or folder_filtered
            size_str = "—" if (active and active.kind == "remarkable" and shown_bytes == 0) else _format_bytes_human(shown_bytes)
            if is_filtered:
                self.lbl_reader_status.setText(
                    tr("reader.status_filtered", shown=shown, total=total, size=size_str)
                )
            else:
                self.lbl_reader_status.setText(
                    tr("reader.status_ready", count=shown, size=size_str)
                )

    def _get_selected_reader_books(self) -> list[MtpBookItem]:
        if not hasattr(self, "reader_table"):
            return []
        books: list[MtpBookItem] = []
        for idx in self.reader_table.selectionModel().selectedRows():
            r = idx.row()
            if self.reader_table.isRowHidden(r):
                continue
            it = self.reader_table.item(r, 0)
            bk = it.data(_ROLE_READER_BOOK) if it is not None else None
            if isinstance(bk, MtpBookItem):
                books.append(bk)
        return books

    def on_reader_selection_changed(self):
        cnt = len(self._get_selected_reader_books())
        caps = self._get_active_reader_capabilities()
        can_delete = bool(caps.can_delete_books)
        can_download = bool(caps.can_download_books)
        is_in_trash = (
            getattr(self, "_reader_selected_folder_key", "") == READER_FOLDER_TRASH
            and bool(caps.has_trash)
        )
        if hasattr(self, "btn_reader_download"):
            self.btn_reader_download.setVisible(can_download)
            self.btn_reader_download.setEnabled(cnt > 0 and can_download)
        if hasattr(self, "btn_reader_restore"):
            self.btn_reader_restore.setVisible(is_in_trash)
            self.btn_reader_restore.setEnabled(cnt > 0 and is_in_trash)
        if hasattr(self, "btn_reader_delete"):
            self.btn_reader_delete.setVisible(can_delete)
            self.btn_reader_delete.setEnabled(cnt > 0 and can_delete)
            self.btn_reader_delete.setText(tr("reader.btn_delete_empty"))
            if hasattr(self.btn_reader_delete, "set_badge_count"):
                self.btn_reader_delete.set_badge_count(cnt if can_delete else 0)
        if hasattr(self, "reader_table"):
            self.reader_table.setDragEnabled(bool(caps.can_move_books) and not is_in_trash)

    def on_reader_context_menu(self, pos):
        if not hasattr(self, "reader_table"):
            return
        idx = self.reader_table.indexAt(pos)
        if not idx.isValid():
            return
        books = self._get_selected_reader_books()
        if not books:
            return
        caps = self._get_active_reader_capabilities()
        can_delete = bool(caps.can_delete_books)
        can_download = bool(caps.can_download_books)
        is_in_trash = (
            getattr(self, "_reader_selected_folder_key", "") == READER_FOLDER_TRASH
            and bool(caps.has_trash)
        )
        menu = QMenu(self)
        act_dl = menu.addAction(tr("reader.btn_download")) if can_download else None
        act_move = (
            menu.addAction(tr("reader.ctx_move_books", count=len(books)))
            if (not is_in_trash and caps.can_move_books)
            else None
        )
        act_rename = (
            menu.addAction(tr("reader.ctx_rename_book"))
            if (not is_in_trash and caps.can_rename_books and len(books) == 1)
            else None
        )
        act_restore = menu.addAction(tr("reader.ctx_restore_books", count=len(books))) if is_in_trash else None
        act_del = None
        if can_delete:
            if is_in_trash:
                act_del = menu.addAction(tr("reader.ctx_delete_permanent", count=len(books)))
            else:
                act_del = menu.addAction(tr("reader.btn_delete", count=len(books)))
        try:
            if act_dl is None and act_move is None and act_rename is None and act_restore is None and act_del is None:
                return
            chosen = menu.exec(self.reader_table.viewport().mapToGlobal(pos))
            if act_dl is not None and chosen == act_dl:
                self.download_selected_reader_books()
            elif act_move is not None and chosen == act_move:
                self.move_selected_reader_books()
            elif act_rename is not None and chosen == act_rename:
                self.rename_selected_reader_book()
            elif act_restore is not None and chosen == act_restore:
                self.restore_selected_reader_books()
            elif act_del is not None and chosen == act_del:
                self.delete_selected_reader_books()
        finally:
            menu.deleteLater()

    def _collect_reader_move_targets(self, exclude_prefix: str = "") -> list[tuple[str, str, str]]:
        """Возвращает доступные папки назначения: (подпись, rel_path, object_id)."""
        excl = normalize_reader_rel_path(exclude_prefix)
        targets: list[tuple[str, str, str]] = [(tr("reader.folder_root"), "", "")]
        folders: list[tuple[str, str, str]] = []

        def _walk(nodes):
            for n in nodes:
                if n.kind == "folder":
                    if excl and (n.path == excl or n.path.startswith(excl + "/")):
                        continue
                    folders.append((n.path, n.path, str(n.object_id or "")))
                if n.children:
                    _walk(n.children)

        _walk(getattr(self, "_reader_folder_tree_nodes", ()))
        folders.sort(key=lambda item: item[0].lower())
        targets.extend(folders)
        return targets

    def _collect_reader_trash_item_ids(self) -> list[str]:
        """Возвращает уникальные object_id всех книг и папок в Корзине."""
        seen: set[str] = set()
        result: list[str] = []
        for bk in getattr(self, "_reader_books", ()) or ():
            pid = str(getattr(bk.entry, "parent_id", "") or "").strip().lower()
            oid = str(getattr(bk.entry, "object_id", "") or "").strip()
            if pid == "trash" and oid and oid not in seen:
                seen.add(oid)
                result.append(oid)
        for fld in getattr(self, "_reader_folders", ()) or ():
            pid = str(getattr(fld, "parent_id", "") or "").strip().lower()
            oid = str(getattr(fld, "object_id", "") or "").strip()
            if pid == "trash" and oid and oid not in seen:
                seen.add(oid)
                result.append(oid)
        return result

    def _execute_move_reader_books(
        self,
        books: list[MtpBookItem],
        target_label: str,
        target_rel: str,
        target_id: str,
    ) -> bool:
        reader = self._get_active_reader()
        caps = self._get_active_reader_capabilities()
        if reader is None or not books or not caps.can_move_books:
            return False
        if getattr(self, "_closing", False) or self._is_reader_op_running():
            return False

        cfg_snap = dict(getattr(self, "app_settings", None) or {})
        cancel_ev = threading.Event()
        self._reader_op_cancel = cancel_ev
        self._set_reader_busy(True)
        if hasattr(self, "lbl_reader_status"):
            self.lbl_reader_status.setText(tr("reader.status_moving_books", count=len(books)))

        def _work():
            if reader.kind == "folder":
                moved = 0
                for bk in books:
                    if cancel_ev.is_set():
                        raise MtpCancelledError("Операция перемещения отменена.")
                    move_mounted_folder_book(reader, bk, target_rel)
                    moved += 1
                return moved
            if reader.kind == "remarkable":
                ids = [bk.entry.object_id for bk in books]
                done = move_remarkable_items_ssh(
                    ids,
                    parent_id=target_id,
                    settings=cfg_snap,
                    cancel_event=cancel_ev,
                )
                return len(done)
            return 0

        worker = BackgroundTaskWorker(_work, parent=self)
        self._reader_op_worker = worker

        def _on_done(res, err, w=worker):
            if getattr(self, "_reader_op_worker", None) is w:
                self._reader_op_worker = None
            if getattr(self, "_reader_op_cancel", None) is cancel_ev:
                self._reader_op_cancel = None
            if getattr(self, "_closing", False):
                return
            self._set_reader_busy(False)
            if err is not None:
                if isinstance(err, MtpCancelledError):
                    if hasattr(self, "lbl_reader_status"):
                        self.lbl_reader_status.setText(tr("reader.status_cancelled"))
                    return
                show_themed_message(self, tr("common.error"), tr("reader.err_move_books", e=err), "error")
                return
            if hasattr(self, "show_toast"):
                self.show_toast(tr("reader.msg_move_books_ok", count=int(res or 0), target=target_label), kind="success")
            self.refresh_reader_books(force=True)

        worker.finished_task.connect(_on_done)
        worker.finished.connect(worker.deleteLater)
        worker.start()
        return True

    def move_selected_reader_books(self) -> bool:
        """Перемещает выбранные книги в указанную папку на ридере (USB-том / reMarkable SSH)."""
        if self._is_reader_op_running():
            return False
        reader = self._get_active_reader()
        books = self._get_selected_reader_books()
        caps = self._get_active_reader_capabilities()
        if reader is None or not books or not caps.can_move_books:
            return False
        if getattr(self, "_reader_selected_folder_key", "") == READER_FOLDER_TRASH:
            return False

        targets = self._collect_reader_move_targets()
        labels = [t[0] for t in targets]
        chosen_label, ok = QInputDialog.getItem(
            self,
            tr("reader.dlg_move_books_title"),
            tr("reader.dlg_move_books_prompt", count=len(books)),
            labels,
            0,
            False,
        )
        if not ok or chosen_label not in labels:
            return False
        target_label, target_rel, target_id = targets[labels.index(chosen_label)]
        return self._execute_move_reader_books(books, target_label, target_rel, target_id)

    def on_reader_books_dropped_on_folder(self, book_ids: list[str], folder_key: str) -> bool:
        """Обрабатывает перетаскивание книг из таблицы на узел папки в дереве."""
        if self._is_reader_op_running() or not book_ids:
            return False
        caps = self._get_active_reader_capabilities()
        if not caps.can_move_books:
            return False
        if getattr(self, "_reader_selected_folder_key", "") == READER_FOLDER_TRASH:
            return False
        target_node = find_folder_node(getattr(self, "_reader_folder_tree_nodes", ()), folder_key)
        if target_node is None or target_node.kind not in ("root", "folder"):
            return False
        id_set = {str(x) for x in book_ids if x}
        books = [
            b for b in (getattr(self, "_reader_books", ()) or ())
            if b.entry.object_id in id_set and str(b.entry.parent_id or "").strip().lower() != "trash"
        ]
        if not books:
            return False
        target_label = tr("reader.folder_root") if target_node.kind == "root" else target_node.path
        target_rel = "" if target_node.kind == "root" else target_node.path
        target_id = "" if target_node.kind == "root" else str(target_node.object_id or "")
        return self._execute_move_reader_books(books, target_label, target_rel, target_id)

    def upload_books_to_reader_folder(
        self,
        target_node: ReaderFolderNode | None = None,
        files: list[str] | None = None,
    ) -> bool:
        """Загружает выбранные локальные книги напрямую в указанную папку на ридере."""
        if self._is_reader_op_running():
            return False
        reader = self._get_active_reader()
        caps = self._get_active_reader_capabilities()
        if reader is None or not caps.can_upload_books:
            return False

        if target_node is None:
            sel = self._get_selected_reader_folder()
            if sel is not None and sel.kind in ("root", "folder"):
                target_node = sel

        if files is None:
            start_dir = self.app_settings.get("custom_output_dir") or os.path.expanduser("~")
            file_filter = (
                tr("reader.dlg_upload_filter_rm")
                if reader.kind == "remarkable"
                else tr("reader.dlg_upload_filter_all")
            )
            picked, _ = QFileDialog.getOpenFileNames(
                self,
                tr("reader.dlg_upload_books_title"),
                start_dir,
                file_filter,
            )
            if not picked:
                return False
            files = list(picked)
        else:
            files = [str(f) for f in files if f]
            if not files:
                return False

        if getattr(self, "_closing", False) or self._is_reader_op_running():
            return False

        cfg_snap = dict(getattr(self, "app_settings", None) or {})
        rm_transport = str(cfg_snap.get("remarkable_transport") or "usb_web").strip().lower()
        is_folder = target_node is not None and target_node.kind == "folder"
        target_rel = target_node.path if is_folder else ""
        target_id = str(target_node.object_id or "").strip() if is_folder else ""
        if reader.kind == "remarkable" and rm_transport == "usb_web":
            target_label = tr("reader.folder_root")
        else:
            target_label = target_rel or tr("reader.folder_root")
        scan_root = self._get_reader_scan_root() if reader.kind == "mtp" else ""

        cancel_ev = threading.Event()
        self._reader_op_cancel = cancel_ev
        self._set_reader_busy(True)
        if hasattr(self, "lbl_reader_status"):
            self.lbl_reader_status.setText(tr("reader.status_uploading_books", count=len(files)))

        def _work():
            if reader.kind == "folder":
                copied = upload_mounted_folder_books(reader, files, target_rel, cancel_event=cancel_ev)
                return len(copied)
            if reader.kind == "remarkable":
                rm_host = str(cfg_snap.get("remarkable_host") or REMARKABLE_DEFAULT_HOST).strip()
                if rm_transport == "ssh":
                    auto_restart = (
                        str(cfg_snap.get("remarkable_auto_restart_xochitl") or "false").strip().lower() == "true"
                    )
                    res = sync_to_remarkable_ssh(
                        files,
                        host=rm_host,
                        port=_parse_ssh_port(cfg_snap),
                        user=str(cfg_snap.get("remarkable_ssh_user") or "root"),
                        key_path=str(cfg_snap.get("remarkable_ssh_key") or ""),
                        parent_id=target_id,
                        auto_restart_xochitl=auto_restart,
                        dry_run=False,
                        cancel_event=cancel_ev,
                    )
                    return len(res.get("copied") or ())
                res = sync_to_remarkable_usb_web(
                    files,
                    host=rm_host,
                    dry_run=False,
                    cancel_event=cancel_ev,
                )
                return len(res.get("copied") or ())
            mtp_folder = target_rel or scan_root or "documents/books"
            uploaded = 0
            with MtpSession(device_id=reader.device_id) as mtp:
                for fp in files:
                    if cancel_ev.is_set():
                        raise MtpCancelledError("Операция загрузки отменена.")
                    mtp.upload_file(fp, target_folder_path=mtp_folder, overwrite=True, cancel_event=cancel_ev)
                    uploaded += 1
            return uploaded

        worker = BackgroundTaskWorker(_work, parent=self)
        self._reader_op_worker = worker

        def _on_done(res, err, w=worker):
            if getattr(self, "_reader_op_worker", None) is w:
                self._reader_op_worker = None
            if getattr(self, "_reader_op_cancel", None) is cancel_ev:
                self._reader_op_cancel = None
            if getattr(self, "_closing", False):
                return
            self._set_reader_busy(False)
            if err is not None:
                if isinstance(err, MtpCancelledError):
                    if hasattr(self, "lbl_reader_status"):
                        self.lbl_reader_status.setText(tr("reader.status_cancelled"))
                    return
                show_themed_message(self, tr("common.error"), tr("reader.err_upload_books", e=err), "error")
                return
            if hasattr(self, "show_toast"):
                self.show_toast(
                    tr("reader.msg_upload_books_ok", count=int(res or 0), target=target_label),
                    kind="success",
                )
            self.refresh_reader_books(force=True)

        worker.finished_task.connect(_on_done)
        worker.finished.connect(worker.deleteLater)
        worker.start()
        return True

    def rename_selected_reader_book(self) -> bool:
        """Переименовывает выбранную книгу на ридере (USB-том / reMarkable SSH)."""
        if self._is_reader_op_running():
            return False
        reader = self._get_active_reader()
        books = self._get_selected_reader_books()
        caps = self._get_active_reader_capabilities()
        if reader is None or len(books) != 1 or not caps.can_rename_books:
            return False
        if getattr(self, "_reader_selected_folder_key", "") == READER_FOLDER_TRASH:
            return False

        book = books[0]
        new_name, ok = QInputDialog.getText(
            self,
            tr("reader.dlg_rename_book_title"),
            tr("reader.dlg_rename_book_prompt"),
            text=book.entry.name,
        )
        if not ok:
            return False
        clean_name = str(new_name or "").strip()
        if not clean_name or clean_name == book.entry.name:
            return False
        if getattr(self, "_closing", False) or self._is_reader_op_running():
            return False

        cfg_snap = dict(getattr(self, "app_settings", None) or {})
        self._set_reader_busy(True)

        def _work():
            if reader.kind == "folder":
                new_abs = rename_mounted_folder_book(reader, book, clean_name)
                return os.path.basename(new_abs)
            rename_remarkable_item_ssh(book.entry.object_id, clean_name, settings=cfg_snap)
            return clean_name

        worker = BackgroundTaskWorker(_work, parent=self)
        self._reader_op_worker = worker

        def _on_done(res, err, w=worker):
            if getattr(self, "_reader_op_worker", None) is w:
                self._reader_op_worker = None
            if getattr(self, "_closing", False):
                return
            self._set_reader_busy(False)
            if err is not None:
                show_themed_message(self, tr("common.error"), tr("reader.err_rename_book", e=err), "error")
                return
            if hasattr(self, "show_toast"):
                self.show_toast(tr("reader.msg_book_renamed", name=str(res or clean_name)), kind="success")
            self.refresh_reader_books(force=True)

        worker.finished_task.connect(_on_done)
        worker.finished.connect(worker.deleteLater)
        worker.start()
        return True

    def empty_reader_trash(self) -> bool:
        """Очищает Корзину reMarkable (безвозвратное удаление всех книг и папок в Корзине)."""
        if self._is_reader_op_running():
            return False
        reader = self._get_active_reader()
        caps = self._get_active_reader_capabilities()
        if reader is None or reader.kind != "remarkable" or not caps.has_trash or not caps.can_delete_books:
            return False
        trash_ids = self._collect_reader_trash_item_ids()
        if not trash_ids:
            return False
        if not show_themed_confirm(
            self,
            tr("common.warning"),
            tr("reader.confirm_empty_trash", count=len(trash_ids)),
        ):
            return False
        if getattr(self, "_closing", False) or self._is_reader_op_running():
            return False

        cfg_snap = dict(getattr(self, "app_settings", None) or {})
        cancel_ev = threading.Event()
        self._reader_op_cancel = cancel_ev
        self._set_reader_busy(True)
        if hasattr(self, "lbl_reader_status"):
            self.lbl_reader_status.setText(tr("reader.status_emptying_trash"))

        worker = BackgroundTaskWorker(
            lambda: delete_remarkable_items_ssh(
                trash_ids,
                permanent=True,
                settings=cfg_snap,
                cancel_event=cancel_ev,
            ),
            parent=self,
        )
        self._reader_op_worker = worker

        def _on_done(res, err, w=worker):
            if getattr(self, "_reader_op_worker", None) is w:
                self._reader_op_worker = None
            if getattr(self, "_reader_op_cancel", None) is cancel_ev:
                self._reader_op_cancel = None
            if getattr(self, "_closing", False):
                return
            self._set_reader_busy(False)
            if err is not None:
                if isinstance(err, MtpCancelledError):
                    if hasattr(self, "lbl_reader_status"):
                        self.lbl_reader_status.setText(tr("reader.status_cancelled"))
                    return
                show_themed_message(self, tr("common.error"), tr("reader.err_empty_trash", e=err), "error")
                return
            done_count = len(res or ())
            if hasattr(self, "show_toast"):
                self.show_toast(tr("reader.msg_trash_emptied", count=done_count), kind="success")
            self.refresh_reader_books(force=True)

        worker.finished_task.connect(_on_done)
        worker.finished.connect(worker.deleteLater)
        worker.start()
        return True

    # --- Удаление, восстановление и выгрузка книг с ридера ---

    def delete_selected_reader_books(self):
        if self._is_reader_op_running():
            return
        reader = self._get_active_reader()
        books = self._get_selected_reader_books()
        caps = self._get_active_reader_capabilities()
        if reader is None or not books or not caps.can_delete_books:
            return
        is_in_trash = (
            getattr(self, "_reader_selected_folder_key", "") == READER_FOLDER_TRASH
            and bool(caps.has_trash)
        )
        include_sidecars = (
            self.chk_reader_delete_sidecars.isChecked()
            if hasattr(self, "chk_reader_delete_sidecars")
            else True
        )
        if reader.kind == "remarkable":
            msg = tr(
                "reader.confirm_delete_permanent_rm" if is_in_trash else "reader.confirm_delete_trash_rm",
                count=len(books),
            )
        else:
            msg = tr("reader.confirm_delete", count=len(books))
        if not show_themed_confirm(self, tr("common.warning"), msg):
            return
        if getattr(self, "_closing", False) or self._is_reader_op_running():
            return
        active_after = self._get_active_reader()
        if active_after is None or active_after.identity_key != reader.identity_key:
            return

        cfg_snap = dict(getattr(self, "app_settings", None) or {})
        cancel_ev = threading.Event()
        self._reader_op_cancel = cancel_ev
        self._set_reader_busy(True)
        if hasattr(self, "lbl_reader_status"):
            self.lbl_reader_status.setText(tr("reader.status_deleting", count=len(books)))

        deleted_ids: set[str] = set()

        def _work():
            if reader.kind == "folder":
                for bk in books:
                    if cancel_ev.is_set():
                        raise MtpCancelledError("Операция удаления отменена.")
                    delete_mounted_folder_book(bk, include_sidecars=include_sidecars)
                    deleted_ids.add(bk.entry.object_id)
                dev_info = None
                usage_path = getattr(reader, "mount_path", "") or reader.path
                if usage_path and os.path.exists(usage_path):
                    try:
                        du = shutil.disk_usage(usage_path)
                        dev_info = MtpDeviceInfo(
                            device_id=reader.device_id or usage_path,
                            friendly_name=reader.name,
                            storages=(
                                MtpStorageInfo(
                                    storage_id=usage_path,
                                    description=os.path.basename(usage_path) or usage_path,
                                    max_capacity=int(du.total),
                                    free_space=int(du.free),
                                ),
                            ),
                        )
                    except OSError:
                        dev_info = None
                return deleted_ids, dev_info
            if reader.kind == "remarkable":
                ids = [bk.entry.object_id for bk in books]
                done = delete_remarkable_items_ssh(
                    ids,
                    permanent=is_in_trash,
                    settings=cfg_snap,
                    cancel_event=cancel_ev,
                )
                deleted_ids.update(done)
                return deleted_ids, None
            with MtpSession(device_id=reader.device_id) as mtp:
                for bk in books:
                    if cancel_ev.is_set():
                        raise MtpCancelledError("Операция удаления отменена.")
                    mtp.delete_book(bk, include_sidecars=include_sidecars)
                    deleted_ids.add(bk.entry.object_id)
                dev_info = mtp.get_device_info(refresh=True)
                return deleted_ids, dev_info

        worker = BackgroundTaskWorker(_work, parent=self)
        self._reader_op_worker = worker

        def _apply_deleted(ids: set[str], dev_info=None):
            if ids:
                if reader.kind == "remarkable" and not is_in_trash:
                    updated_books: list[MtpBookItem] = []
                    for b in self._reader_books:
                        if b.entry.object_id in ids:
                            new_entry = _dc_replace(b.entry, parent_id="trash")
                            updated_books.append(_dc_replace(b, entry=new_entry))
                        else:
                            updated_books.append(b)
                    self._reader_books = updated_books
                else:
                    self._reader_books = [b for b in self._reader_books if b.entry.object_id not in ids]
                self._reader_book_match_keys = {b.match_key for b in self._reader_books if b.match_key}
            if dev_info is not None:
                self._update_reader_storage_ui(dev_info)
            if ids or dev_info is not None:
                self._populate_reader_folder_tree(self._reader_books, getattr(self, "_reader_folders", []))
                self._populate_reader_table(self._reader_books)
                self._refresh_reader_highlights_everywhere()

        def _on_done(res, err, w=worker):
            if getattr(self, "_reader_op_worker", None) is w:
                self._reader_op_worker = None
            if getattr(self, "_reader_op_cancel", None) is cancel_ev:
                self._reader_op_cancel = None
            if getattr(self, "_closing", False):
                return
            self._set_reader_busy(False)
            if err is not None:
                if deleted_ids:
                    _apply_deleted(deleted_ids)
                if isinstance(err, MtpCancelledError):
                    if hasattr(self, "lbl_reader_status"):
                        self.lbl_reader_status.setText(tr("reader.status_cancelled"))
                    return
                show_themed_message(self, tr("common.error"), tr("reader.err_delete", e=err), "error")
                return
            done_ids, dev_info = res
            _apply_deleted(done_ids, dev_info)
            if done_ids and hasattr(self, "show_toast"):
                msg_key = (
                    "reader.msg_trashed_ok"
                    if (reader.kind == "remarkable" and not is_in_trash)
                    else "reader.msg_delete_ok"
                )
                self.show_toast(tr(msg_key, count=len(done_ids)), kind="success")

        worker.finished_task.connect(_on_done)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def restore_selected_reader_books(self):
        """Восстанавливает выбранные книги из Корзины reMarkable в корень библиотеки."""
        if self._is_reader_op_running():
            return
        reader = self._get_active_reader()
        books = self._get_selected_reader_books()
        caps = self._get_active_reader_capabilities()
        if reader is None or not books or not caps.has_trash:
            return
        if getattr(self, "_reader_selected_folder_key", "") != READER_FOLDER_TRASH:
            return

        cfg_snap = dict(getattr(self, "app_settings", None) or {})
        cancel_ev = threading.Event()
        self._reader_op_cancel = cancel_ev
        self._set_reader_busy(True)
        if hasattr(self, "lbl_reader_status"):
            self.lbl_reader_status.setText(tr("reader.status_restoring", count=len(books)))

        ids = [bk.entry.object_id for bk in books]
        worker = BackgroundTaskWorker(
            lambda: restore_remarkable_items_ssh(ids, parent_id="", settings=cfg_snap, cancel_event=cancel_ev),
            parent=self,
        )
        self._reader_op_worker = worker

        def _on_done(res, err, w=worker):
            if getattr(self, "_reader_op_worker", None) is w:
                self._reader_op_worker = None
            if getattr(self, "_reader_op_cancel", None) is cancel_ev:
                self._reader_op_cancel = None
            if getattr(self, "_closing", False):
                return
            self._set_reader_busy(False)
            if err is not None:
                if isinstance(err, MtpCancelledError):
                    if hasattr(self, "lbl_reader_status"):
                        self.lbl_reader_status.setText(tr("reader.status_cancelled"))
                    return
                show_themed_message(self, tr("common.error"), tr("reader.err_restore", e=err), "error")
                return
            restored_ids = set(res or ())
            if restored_ids:
                updated_books: list[MtpBookItem] = []
                for b in self._reader_books:
                    if b.entry.object_id in restored_ids:
                        new_entry = _dc_replace(b.entry, parent_id="", path=b.entry.name)
                        updated_books.append(_dc_replace(b, entry=new_entry))
                    else:
                        updated_books.append(b)
                self._reader_books = updated_books
                self._reader_book_match_keys = {b.match_key for b in self._reader_books if b.match_key}
                self._populate_reader_folder_tree(self._reader_books, getattr(self, "_reader_folders", []))
                self._populate_reader_table(self._reader_books)
                self._refresh_reader_highlights_everywhere()
                if hasattr(self, "show_toast"):
                    self.show_toast(tr("reader.msg_restore_ok", count=len(restored_ids)), kind="success")

        worker.finished_task.connect(_on_done)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def download_selected_reader_books(self):
        if self._is_reader_op_running():
            return
        reader = self._get_active_reader()
        books = self._get_selected_reader_books()
        if reader is None or not books:
            return

        rm_tr = str((getattr(self, "app_settings", None) or {}).get("remarkable_transport") or "usb_web").strip().lower()

        def _default_dl_name(bk: MtpBookItem) -> str:
            nm = bk.entry.name
            if reader.kind == "remarkable" and not nm.lower().endswith((".pdf", ".epub")):
                ext = (bk.entry.extension or ".pdf") if rm_tr == "ssh" else ".pdf"
                return nm + ext
            return nm

        start_dir = self.app_settings.get("custom_output_dir") or os.path.expanduser("~")
        if len(books) == 1:
            default_fp = os.path.join(start_dir, _default_dl_name(books[0]))
            dest_path, _ = QFileDialog.getSaveFileName(self, tr("reader.dlg_save_book"), default_fp)
            if not dest_path:
                return
            targets = [(books[0], dest_path)]
        else:
            dest_dir = QFileDialog.getExistingDirectory(self, tr("reader.dlg_save_folder"), start_dir)
            if not dest_dir:
                return
            targets = [(bk, os.path.join(dest_dir, _default_dl_name(bk))) for bk in books]

        if getattr(self, "_closing", False) or self._is_reader_op_running():
            return
        active_after = self._get_active_reader()
        if active_after is None or active_after.identity_key != reader.identity_key:
            return

        cfg_snap = dict(getattr(self, "app_settings", None) or {})
        rm_transport = str(cfg_snap.get("remarkable_transport") or "usb_web").strip().lower()
        rm_host = str(cfg_snap.get("remarkable_host") or REMARKABLE_DEFAULT_HOST).strip()
        cancel_ev = threading.Event()
        self._reader_op_cancel = cancel_ev
        self._set_reader_busy(True)
        if hasattr(self, "lbl_reader_status"):
            self.lbl_reader_status.setText(tr("reader.status_downloading", count=len(targets)))

        def _work():
            saved = []
            if reader.kind == "folder":
                for bk, dst in targets:
                    if cancel_ev.is_set():
                        raise MtpCancelledError("Операция скачивания отменена.")
                    os.makedirs(os.path.dirname(os.path.abspath(dst)), exist_ok=True)
                    shutil.copy2(bk.entry.object_id, dst)
                    saved.append(dst)
                return saved
            if reader.kind == "remarkable":
                for bk, dst in targets:
                    if cancel_ev.is_set():
                        raise MtpCancelledError("Операция скачивания отменена.")
                    if rm_transport == "ssh":
                        download_remarkable_ssh_book(
                            bk.entry.object_id,
                            dst,
                            settings=cfg_snap,
                            cancel_event=cancel_ev,
                        )
                    else:
                        download_remarkable_usb_web_book(
                            bk.entry.object_id,
                            dst,
                            host=rm_host,
                            cancel_event=cancel_ev,
                        )
                    saved.append(dst)
                return saved
            with MtpSession(device_id=reader.device_id) as mtp:
                for bk, dst in targets:
                    if cancel_ev.is_set():
                        raise MtpCancelledError("Операция скачивания отменена.")
                    mtp.download_file(
                        bk.entry.object_id,
                        dst,
                        progress_cb=lambda _sent, _tot: not cancel_ev.is_set(),
                    )
                    saved.append(dst)
                return saved

        worker = BackgroundTaskWorker(_work, parent=self)
        self._reader_op_worker = worker

        def _on_done(res, err, w=worker):
            if getattr(self, "_reader_op_worker", None) is w:
                self._reader_op_worker = None
            if getattr(self, "_reader_op_cancel", None) is cancel_ev:
                self._reader_op_cancel = None
            if getattr(self, "_closing", False):
                return
            self._set_reader_busy(False)
            self.apply_reader_filter()
            if err is not None:
                if isinstance(err, MtpCancelledError):
                    if hasattr(self, "lbl_reader_status"):
                        self.lbl_reader_status.setText(tr("reader.status_cancelled"))
                    return
                show_themed_message(self, tr("common.error"), tr("reader.err_download", e=err), "error")
                return
            msg_txt = tr("reader.msg_download_ok", count=len(res))
            if hasattr(self, "show_toast"):
                self.show_toast(msg_txt, kind="success")
            else:
                show_themed_message(self, tr("common.success"), msg_txt, "info")

        worker.finished_task.connect(_on_done)
        worker.finished.connect(worker.deleteLater)
        worker.start()
