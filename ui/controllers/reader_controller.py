"""Фасад контроллера динамической вкладки «Ридер» (MTP/USB/reMarkable), дерева папок и подсветки «На ридере»."""

from __future__ import annotations

import os

from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import QFileDialog as QFileDialog

from core.fb2_processor import DEFAULT_OUTPUT_FORMAT, simulate_fbc_target
from core.i18n import tr
from core.logger import get_logger
from core.mtp import MtpBookItem, MtpEntry
from core.mtp import MtpSession as MtpSession
from core.mtp import matches_reader_keys as _matches_reader_keys
from core.reader_catalog import (
    READER_FOLDER_ALL,
    READER_FOLDER_TRASH,
    ReaderCapabilities,
    ReaderFolderNode,
    resolve_reader_capabilities,
)
from core.reader_monitor import (
    ReaderConnectionInfo,
    ReaderDeviceMonitor,
    detect_connected_readers_passive,
)
from core.reader_monitor import (
    inspect_mounted_folder_catalog as inspect_mounted_folder_catalog,
)
from core.remarkable_driver import (
    REMARKABLE_DEFAULT_HOST,
)
from core.remarkable_driver import (
    create_remarkable_folder_ssh as create_remarkable_folder_ssh,
)
from core.remarkable_driver import (
    delete_remarkable_items_ssh as delete_remarkable_items_ssh,
)
from core.remarkable_driver import (
    download_remarkable_ssh_book as download_remarkable_ssh_book,
)
from core.remarkable_driver import (
    download_remarkable_usb_web_book as download_remarkable_usb_web_book,
)
from core.remarkable_driver import (
    inspect_remarkable_catalog as inspect_remarkable_catalog,
)
from core.remarkable_driver import (
    move_remarkable_items_ssh as move_remarkable_items_ssh,
)
from core.remarkable_driver import (
    rename_remarkable_item_ssh as rename_remarkable_item_ssh,
)
from core.remarkable_driver import (
    restart_remarkable_xochitl_ssh as restart_remarkable_xochitl_ssh,
)
from core.remarkable_driver import (
    restore_remarkable_items_ssh as restore_remarkable_items_ssh,
)
from core.remarkable_driver import (
    sync_to_remarkable_ssh as sync_to_remarkable_ssh,
)
from core.remarkable_driver import (
    sync_to_remarkable_usb_web as sync_to_remarkable_usb_web,
)
from core.settings_services import (
    evaluate_connected_device_compatibility,
    profile_to_device_family,
    record_device_preset_binding,
    resolve_device_family,
)
from core.workers import BackgroundTaskWorker as BackgroundTaskWorker
from ui.controllers.reader_remarkable_mixin import ReaderRemarkableMixin
from ui.controllers.reader_reverse_sync_mixin import ReaderReverseSyncMixin
from ui.controllers.reader_transfer_controller import (
    _ROLE_READER_BOOK as _ROLE_READER_BOOK,
)
from ui.controllers.reader_transfer_controller import (
    ReaderTransferControllerMixin,
    _format_ts,
    _NumericTableItem,
    _reader_proto_label,
)
from ui.controllers.reader_tree_controller import (
    _ROLE_FOLDER_KEY as _ROLE_FOLDER_KEY,
)
from ui.controllers.reader_tree_controller import (
    _ROLE_FOLDER_NODE as _ROLE_FOLDER_NODE,
)
from ui.controllers.reader_tree_controller import (
    ReaderTreeControllerMixin,
)
from ui.dialogs import ask_themed_item as ask_themed_item
from ui.dialogs import ask_themed_text as ask_themed_text
from ui.dialogs import show_themed_confirm as show_themed_confirm
from ui.dialogs import show_themed_message as show_themed_message
from ui.pages import PAGE_CONVERTER_INDEX, PAGE_READER_INDEX

logger = get_logger("app")

__all__ = [
    "PAGE_READER_INDEX",
    "ReaderController",
    "ReaderRemarkableMixin",
    "ReaderReverseSyncMixin",
    "ReaderTransferControllerMixin",
    "ReaderTreeControllerMixin",
    "_NumericTableItem",
    "_format_ts",
    "_matches_reader_keys",
    "_reader_proto_label",
]


class ReaderController(
    ReaderTreeControllerMixin,
    ReaderTransferControllerMixin,
    ReaderRemarkableMixin,
    ReaderReverseSyncMixin,
):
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
            target_name = self.simulate_fbc_target(meta, data)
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
            source_name=book_row.get("filename") or book_row.get("file"),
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
        local_path = str(getattr(book, "local_path", "") or "").strip()
        target_name = simulate_fbc_target(
            meta,
            self.app_settings.get("output_format", DEFAULT_OUTPUT_FORMAT),
            self.app_settings.get("filename_mode", "default"),
            self.app_settings.get("filename_tokens"),
            source_name=os.path.basename(local_path) if local_path else None,
        )
        if _matches_reader_keys(target_name, keys, transliterate=translit):
            return True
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
            if hasattr(self, "btn_reader_pull_sync"):
                self.btn_reader_pull_sync.setVisible(bool(caps.can_pull_reading_state))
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
