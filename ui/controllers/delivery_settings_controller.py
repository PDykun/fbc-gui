"""Миксин контроллера настроек доставки: SMTP, синхронизация ридеров, Kobo DB, reMarkable, WebDAV/SFTP/KOReader, метаданные и OPDS."""

from __future__ import annotations

import os
import sys
from typing import Any

from PyQt6.QtCore import QObject, Qt, QUrl
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import QFileDialog, QWidget

from core.config import DEFAULT_OUTPUT_FORMAT
from core.device_sync import (
    DEVICE_SYNC_MODES,
    check_directory_access,
    check_sync_format_compatibility,
    detect_mounted_readers,
)
from core.email_sender import is_email_auto_send_ready as check_email_auto_ready
from core.email_sender import is_smtp_configured
from core.i18n import tr
from core.logger import get_logger
from core.metadata_lookup import DEFAULT_PROVIDER_ORDER, get_default_enabled_providers
from core.settings_services import (
    NETWORK_SYNC_MODES,
    build_sync_book_metadata_map,
    collect_existing_queue_output_files,
    collect_unconverted_queue_items,
    evaluate_connected_device_compatibility,
    is_delete_after_send_enabled,
    is_filename_transliterate_enabled,
    partition_items_for_reader_send,
    resolve_device_sync_source_dir,
)
from core.workers import BackgroundTaskWorker, DeviceSyncWorker, TestEmailWorker
from ui.dialogs import (
    ConversionProgressDialog,
    ask_themed_item,
    ask_themed_text,
    show_themed_confirm,
    show_themed_message,
)

logger = get_logger("app")

_DEFAULT_SYMBOLS: dict[str, Any] = {
    "BackgroundTaskWorker": BackgroundTaskWorker,
    "ConversionProgressDialog": ConversionProgressDialog,
    "DeviceSyncWorker": DeviceSyncWorker,
    "QFileDialog": QFileDialog,
    "ask_themed_item": ask_themed_item,
    "ask_themed_text": ask_themed_text,
    "TestEmailWorker": TestEmailWorker,
    "check_directory_access": check_directory_access,
    "check_sync_format_compatibility": check_sync_format_compatibility,
    "detect_mounted_readers": detect_mounted_readers,
    "show_themed_confirm": show_themed_confirm,
    "show_themed_message": show_themed_message,
}


def _resolve_symbol(name: str) -> Any:
    """Возвращает символ модуля, уважая monkey-patch как здесь, так и на ui.controllers.settings_controller."""
    default = _DEFAULT_SYMBOLS[name]
    local_val = globals().get(name, default)
    if local_val is not default:
        return local_val
    sc_mod = sys.modules.get("ui.controllers.settings_controller")
    if sc_mod is not None:
        sc_val = getattr(sc_mod, name, default)
        if sc_val is not default:
            return sc_val
    return local_val


class DeliverySettingsControllerMixin:
    """Управление SMTP-доставкой, режимами синхронизации ридеров, сетевой доставкой, метаданными и OPDS."""

    def _widget_parent(self) -> QWidget | None:
        return self if isinstance(self, QWidget) else None

    def _qobject_parent(self) -> QObject | None:
        return self if isinstance(self, QObject) else None

    # --- Email / SMTP ---

    def is_email_auto_send_ready(self) -> bool:
        return check_email_auto_ready(self.app_settings)

    def update_convert_button_text(self) -> None:
        if not hasattr(self, "btn_convert"):
            return
        _visible_count, selected_count = (
            self._get_visible_and_selected_counts()
            if hasattr(self, "_get_visible_and_selected_counts")
            else (0, 0)
        )
        email_ready = self.is_email_auto_send_ready()
        self.btn_convert.setText(tr("converter.btn_convert_send") if email_ready else tr("converter.btn_convert"))
        badge_count = selected_count if selected_count > 0 else 0
        if hasattr(self.btn_convert, "set_badge_count"):
            self.btn_convert.set_badge_count(badge_count)
        btn_sync = getattr(self, "btn_sync_device", None)
        if btn_sync is not None and hasattr(btn_sync, "set_badge_count"):
            btn_sync.set_badge_count(badge_count)
        if hasattr(self, "is_lan_server_running") and self.is_lan_server_running():
            self.sync_lan_server_queue_snapshot()

    def on_email_auto_changed(self, val: Any) -> None:
        self.app_settings["email_auto_send"] = val
        self.save_app_settings()
        self.update_convert_button_text()

    def on_email_field_changed(self, key: str, val: Any) -> None:
        self.app_settings[key] = val.strip() if key != "smtp_password" else val
        self.update_convert_button_text()
        self._schedule_settings_save(update_fbc_config=False)

    def send_test_email_clicked(self) -> None:
        if getattr(self, "_test_email_worker", None) is not None and self._test_email_worker.isRunning():
            return
        msg_fn = _resolve_symbol("show_themed_message")
        if not is_smtp_configured(self.app_settings):
            msg_fn(self._widget_parent(), tr("common.warning"), tr("settings.email_test_incomplete"), "warning")
            return
        if hasattr(self, "btn_test_email"):
            self.btn_test_email.setEnabled(False)
            self.btn_test_email.setText(tr("settings.btn_test_email_sending"))
        worker_cls = _resolve_symbol("TestEmailWorker")
        worker = worker_cls(
            dict(self.app_settings),
            app_name=self.app_name,
            app_version=self.app_version,
            parent=self._qobject_parent(),
        )
        self._test_email_worker = worker
        worker.finished_test.connect(self._on_test_email_finished)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def _on_test_email_finished(self, ok: bool, err_msg: str) -> None:
        self._test_email_worker = None
        if getattr(self, "_closing", False):
            return
        if hasattr(self, "btn_test_email"):
            try:
                self.btn_test_email.setEnabled(True)
                self.btn_test_email.setText(tr("settings.btn_test_email"))
            except RuntimeError:
                pass
        msg_fn = _resolve_symbol("show_themed_message")
        if ok:
            recipient = self.app_settings.get("email_to", "").strip()
            logger.info("Тестовое письмо SMTP успешно отправлено на %s", recipient)
            msg_fn(self._widget_parent(), tr("common.success"), tr("settings.email_test_ok", email=recipient), "info")
        else:
            logger.error("Ошибка отправки тестового письма SMTP: %s", err_msg)
            msg_fn(
                self._widget_parent(),
                tr("converter.err_email_title"),
                tr("settings.email_test_err", e=err_msg),
                "error",
            )

    # --- Настройки синхронизации ридеров, Kobo DB, reMarkable, WebDAV/SFTP/KOReader ---

    def on_device_sync_mode_changed(self, val: Any) -> None:
        mode = str(val or "mtp").strip().lower()
        if mode not in DEVICE_SYNC_MODES:
            mode = "mtp"
        self.app_settings["device_sync_mode"] = mode
        self.save_app_settings()
        if hasattr(self, "device_sync_mode_combo"):
            idx = self.device_sync_mode_combo.findData(mode)
            if idx >= 0 and self.device_sync_mode_combo.currentIndex() != idx:
                self.device_sync_mode_combo.blockSignals(True)
                self.device_sync_mode_combo.setCurrentIndex(idx)
                self.device_sync_mode_combo.blockSignals(False)
        if hasattr(self, "btn_choose_sync_target"):
            self.btn_choose_sync_target.setEnabled(mode == "folder")
            self.btn_choose_sync_target.setToolTip(
                tr("settings.dlg_choose_sync_dir") if mode == "folder" else tr("settings.tip_choose_sync_dir_mtp")
            )
        self.refresh_settings_visibility()
        if hasattr(self, "_update_device_mismatch_banners"):
            self._update_device_mismatch_banners()

    def on_device_sync_target_changed(self, val: Any) -> None:
        self.app_settings["device_sync_target"] = str(val or "").strip()
        self._schedule_settings_save(update_fbc_config=False)

    def on_device_sync_delete_after_changed(self, val: Any) -> None:
        self.app_settings["device_sync_delete_after_send"] = "true" if str(val).lower() == "true" else "false"
        self.save_app_settings()

    def on_kobo_db_field_changed(self, key: str, val: Any) -> None:
        if key not in ("kobo_db_sync_enabled", "kobo_shelf_mode", "kobo_write_series_first_plug"):
            return
        self.app_settings[key] = str(val or "").strip().lower()
        self.save_app_settings()
        if key == "kobo_db_sync_enabled":
            self.refresh_settings_visibility()

    def on_remarkable_field_changed(self, key: str, val: Any) -> None:
        if key not in (
            "remarkable_transport",
            "remarkable_host",
            "remarkable_ssh_port",
            "remarkable_ssh_user",
            "remarkable_ssh_key",
            "remarkable_auto_restart_xochitl",
            "remarkable_cloud_url",
            "remarkable_cloud_sync_url",
            "remarkable_cloud_token",
        ):
            return
        clean = str(val or "") if key == "remarkable_cloud_token" else str(val or "").strip()
        if key == "remarkable_auto_restart_xochitl":
            self.app_settings[key] = "true" if clean.lower() == "true" else "false"
            self.save_app_settings()
            return
        self.app_settings[key] = clean
        if key == "remarkable_transport":
            self.save_app_settings()
            self.refresh_settings_visibility()
            if hasattr(self, "_sync_reader_device_selector"):
                self._sync_reader_device_selector()
            if hasattr(self, "_reader_loaded_signature"):
                self._reader_loaded_signature = None
            from ui.pages import PAGE_READER_INDEX

            if (
                getattr(self, "pages", None) is not None
                and self.pages.currentIndex() == PAGE_READER_INDEX
                and hasattr(self, "refresh_reader_books")
            ):
                self.refresh_reader_books(force=True)
        else:
            self._schedule_settings_save(update_fbc_config=False)

    def _sync_remarkable_target_folder_settings_ui(self) -> None:
        target_path = str(self.app_settings.get("remarkable_target_folder_path") or "").strip()
        target_id = str(self.app_settings.get("remarkable_target_folder_id") or "").strip()
        edit = getattr(self, "remarkable_target_folder_edit", None)
        if edit is not None:
            try:
                edit.setText(target_path or "/")
            except RuntimeError:
                pass
        btn = getattr(self, "btn_rm_reset_target", None)
        if btn is not None:
            try:
                btn.setEnabled(bool(target_id))
            except RuntimeError:
                pass

    def reset_remarkable_target_folder_clicked(self) -> None:
        self.app_settings["remarkable_target_folder_id"] = ""
        self.app_settings["remarkable_target_folder_path"] = ""
        self._sync_remarkable_target_folder_settings_ui()
        self.save_app_settings()
        if hasattr(self, "_refresh_reader_folder_tree_icons"):
            self._refresh_reader_folder_tree_icons()

    def choose_remarkable_ssh_key_clicked(self) -> None:
        start = str(self.app_settings.get("remarkable_ssh_key") or os.path.join(os.path.expanduser("~"), ".ssh")).strip()
        if not os.path.exists(start):
            start = os.path.expanduser("~")
        file_dlg = _resolve_symbol("QFileDialog")
        fp, _ = file_dlg.getOpenFileName(self._widget_parent(), tr("settings.dlg_choose_ssh_key"), start)
        if fp:
            self.app_settings["remarkable_ssh_key"] = fp
            if hasattr(self, "remarkable_ssh_key_edit"):
                self.remarkable_ssh_key_edit.setText(fp)
            self.save_app_settings()

    def pair_remarkable_cloud_clicked(self) -> None:
        msg_fn = _resolve_symbol("show_themed_message")
        auth_url = str(self.app_settings.get("remarkable_cloud_url") or "").strip()
        if not auth_url:
            msg_fn(self._widget_parent(), tr("common.warning"), tr("settings.err_rm_cloud_url_missing"), "warning")
            return
        ask_text_fn = _resolve_symbol("ask_themed_text")
        code, ok = ask_text_fn(
            self._widget_parent(),
            tr("settings.dlg_rm_pair_title"),
            tr("settings.dlg_rm_pair_prompt"),
        )
        if not ok or not str(code or "").strip():
            return
        if getattr(self, "_closing", False):
            return
        if getattr(self, "_sync_test_worker", None) is not None and self._sync_test_worker.isRunning():
            return
        from core.remarkable_driver import register_remarkable_cloud_device

        def _work():
            return register_remarkable_cloud_device(str(code).strip(), auth_url=auth_url)

        worker_cls = _resolve_symbol("BackgroundTaskWorker")
        worker = worker_cls(_work, parent=self._qobject_parent())
        self._sync_test_worker = worker

        def _on_done(token: Any, err: Any, w: Any = worker) -> None:
            if getattr(self, "_sync_test_worker", None) is w:
                self._sync_test_worker = None
            if getattr(self, "_closing", False):
                return
            if err is not None:
                msg_fn(self._widget_parent(), tr("common.error"), tr("settings.err_rm_pair", e=err), "error")
                return
            self.app_settings["remarkable_cloud_token"] = str(token or "").strip()
            if hasattr(self, "remarkable_cloud_token_edit"):
                self.remarkable_cloud_token_edit.setText(self.app_settings["remarkable_cloud_token"])
            self.save_app_settings()
            msg_fn(self._widget_parent(), tr("common.success"), tr("settings.msg_rm_pair_ok"), "info")

        worker.finished_task.connect(_on_done)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def on_network_delivery_field_changed(self, key: str, val: Any) -> None:
        secret_keys = ("webdav_password", "koreader_password")
        allowed = (
            "webdav_url",
            "webdav_username",
            "webdav_password",
            "webdav_remote_dir",
            "sftp_host",
            "sftp_port",
            "sftp_username",
            "sftp_key_path",
            "sftp_remote_dir",
            "koreader_host",
            "koreader_port",
            "koreader_password",
            "koreader_remote_dir",
        )
        if key not in allowed:
            return
        self.app_settings[key] = str(val or "") if key in secret_keys else str(val or "").strip()
        self._schedule_settings_save(update_fbc_config=False)

    def choose_sftp_key_clicked(self) -> None:
        start = str(self.app_settings.get("sftp_key_path") or os.path.join(os.path.expanduser("~"), ".ssh")).strip()
        if not os.path.exists(start):
            start = os.path.expanduser("~")
        file_dlg = _resolve_symbol("QFileDialog")
        fp, _ = file_dlg.getOpenFileName(self._widget_parent(), tr("settings.dlg_choose_ssh_key"), start)
        if fp:
            self.app_settings["sftp_key_path"] = fp
            if hasattr(self, "sftp_key_edit"):
                self.sftp_key_edit.setText(fp)
            self.save_app_settings()

    def test_device_sync_connection_clicked(self) -> None:
        if getattr(self, "_sync_test_worker", None) is not None and self._sync_test_worker.isRunning():
            return
        mode = str(self.app_settings.get("device_sync_mode", "mtp")).strip().lower()
        cfg_snapshot = dict(self.app_settings)
        if hasattr(self, "btn_sync_test_conn"):
            self.btn_sync_test_conn.setEnabled(False)
            self.btn_sync_test_conn.setText(tr("settings.btn_sync_testing"))
        from core.network_delivery import test_network_delivery_connection

        worker_cls = _resolve_symbol("BackgroundTaskWorker")
        worker = worker_cls(lambda: test_network_delivery_connection(mode, cfg_snapshot), parent=self._qobject_parent())
        self._sync_test_worker = worker

        def _on_done(res: Any, err: Any, w: Any = worker) -> None:
            if getattr(self, "_sync_test_worker", None) is w:
                self._sync_test_worker = None
            if getattr(self, "_closing", False):
                return
            if hasattr(self, "btn_sync_test_conn"):
                try:
                    self.btn_sync_test_conn.setEnabled(True)
                    self.btn_sync_test_conn.setText(tr("settings.btn_sync_test_conn"))
                except RuntimeError:
                    pass
            msg_fn = _resolve_symbol("show_themed_message")
            if err is not None:
                msg_fn(self._widget_parent(), tr("settings.sync_title"), tr("settings.msg_sync_test_err", e=err), "error")
                return
            ok, details = res
            if ok:
                msg_fn(
                    self._widget_parent(),
                    tr("settings.sync_title"),
                    tr("settings.msg_sync_test_ok", details=details),
                    "info",
                )
            else:
                msg_fn(
                    self._widget_parent(),
                    tr("settings.sync_title"),
                    tr("settings.msg_sync_test_err", e=details),
                    "error",
                )

        worker.finished_task.connect(_on_done)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    # --- Метаданные и OPDS ---

    def on_metadata_provider_toggled(self, provider_id: str, checked: bool) -> None:
        raw = self.app_settings.get("metadata_providers")
        cur = (
            set(get_default_enabled_providers(self.app_settings.get("language")))
            if raw is None
            else set(raw)
        )
        if checked:
            cur.add(provider_id)
        else:
            cur.discard(provider_id)
        self.app_settings["metadata_providers"] = [p for p in DEFAULT_PROVIDER_ORDER if p in cur]
        self.save_app_settings()
        self.refresh_settings_visibility()

    def on_google_books_key_changed(self, val: Any) -> None:
        self.app_settings["google_books_api_key"] = str(val or "").strip()
        self._schedule_settings_save(update_fbc_config=False)

    def on_opds_field_changed(self, key: str, val: Any) -> None:
        if key not in ("opds_url", "opds_username", "opds_password"):
            return
        self.app_settings[key] = str(val or "").strip() if key != "opds_password" else str(val or "")
        self._schedule_settings_save(update_fbc_config=False)

    def on_comicvine_key_changed(self, val: Any) -> None:
        self.app_settings["comicvine_api_key"] = str(val or "").strip()
        self._schedule_settings_save(update_fbc_config=False)

    def on_metron_field_changed(self, key: str, val: Any) -> None:
        if key not in ("metron_username", "metron_password"):
            return
        self.app_settings[key] = str(val or "").strip() if key != "metron_password" else str(val or "")
        self._schedule_settings_save(update_fbc_config=False)

    def choose_device_sync_target_dir(self) -> None:
        cur = self.app_settings.get("device_sync_target", "")
        start_dir = cur if (cur and os.path.isdir(cur)) else os.path.expanduser("~")
        file_dlg = _resolve_symbol("QFileDialog")
        folder = file_dlg.getExistingDirectory(self._widget_parent(), tr("settings.dlg_choose_sync_dir"), start_dir)
        if folder:
            self.app_settings["device_sync_target"] = folder
            if hasattr(self, "device_sync_target_edit"):
                self.device_sync_target_edit.setText(folder)
            self.save_app_settings()

    def detect_device_sync_target_clicked(self) -> None:
        """Автоматически находит подключённые USB-ридеры (Kobo, Kindle, PocketBook, BOOX) и облачные папки Kobo."""
        detect_fn = _resolve_symbol("detect_mounted_readers")
        msg_fn = _resolve_symbol("show_themed_message")
        found = detect_fn()
        if not found:
            msg_fn(self._widget_parent(), tr("settings.sync_title"), tr("settings.msg_detect_reader_none"), "info")
            return
        if len(found) == 1:
            chosen = found[0]
        else:
            labels = [f"{d['name']} — {d['path']}" for d in found]
            ask_item_fn = _resolve_symbol("ask_themed_item")
            label, ok = ask_item_fn(
                self._widget_parent(),
                tr("settings.dlg_detect_reader_title"),
                tr("settings.dlg_detect_reader_prompt"),
                labels,
                current=0,
                editable=False,
            )
            if not ok or label not in labels:
                return
            chosen = found[labels.index(label)]

        self.on_device_sync_mode_changed("folder")
        self.app_settings["device_sync_target"] = chosen["path"]
        if hasattr(self, "device_sync_target_edit"):
            self.device_sync_target_edit.setText(chosen["path"])
        self.save_app_settings()
        msg_fn(
            self._widget_parent(),
            tr("settings.sync_title"),
            tr("settings.msg_detect_reader_ok", name=chosen["name"], path=chosen["path"]),
            "info",
        )

    # --- Планирование и запуск синхронизации ридера ---

    def _resolve_device_sync_source_dir(self) -> str:
        return resolve_device_sync_source_dir(self.app_settings, getattr(self, "files_data", None) or {})

    def _set_sync_buttons_enabled(self, enabled: bool) -> None:
        for attr in ("btn_sync_now", "btn_sync_dry_run", "btn_sync_device"):
            btn = getattr(self, attr, None)
            if btn is not None:
                try:
                    btn.setEnabled(enabled)
                except RuntimeError:
                    pass

    def _on_device_sync_cancel_requested(self) -> None:
        self._device_sync_cancelled = True
        worker = getattr(self, "_device_sync_worker", None)
        if worker is not None:
            try:
                worker.cancel()
            except RuntimeError:
                pass

    def _sync_mode_display_name(self, mode: str) -> str:
        m = str(mode or "mtp").strip().lower()
        key_map = {
            "mtp": "settings.opt_sync_mtp",
            "usb": "settings.opt_sync_usb",
            "folder": "settings.opt_sync_folder",
            "remarkable": "settings.opt_sync_remarkable",
            "webdav": "settings.opt_sync_webdav",
            "sftp": "settings.opt_sync_sftp",
            "koreader": "settings.opt_sync_koreader",
        }
        return tr(key_map.get(m, "settings.opt_sync_mtp"))

    def _build_sync_book_metadata_map(self) -> dict[str, dict[str, Any]]:
        return build_sync_book_metadata_map(self.app_settings, getattr(self, "files_data", None) or {})

    def _is_delete_after_send_enabled(self) -> bool:
        return is_delete_after_send_enabled(self.app_settings)

    def _is_filename_transliterate_enabled(self) -> bool:
        return is_filename_transliterate_enabled(self.app_settings)

    def _collect_unconverted_queue_items(self, target_format: str) -> list[dict[str, Any]]:
        """Возвращает книги из очереди, для которых ещё нет актуального сконвертированного файла."""
        return collect_unconverted_queue_items(self.app_settings, getattr(self, "files_data", None) or {}, target_format)

    def _collect_existing_queue_output_files(self, target_format: str) -> list[str]:
        """Возвращает пути уже существующих сконвертированных файлов для книг с диска из очереди."""
        return collect_existing_queue_output_files(
            self.app_settings, getattr(self, "files_data", None) or {}, target_format
        )

    def _collect_active_queue_items_for_reader_send(self) -> list[dict[str, Any]] | None:
        """Возвращает отмеченные чекбоксами или выделенные строки очереди (как convert_selected), либо None для всей очереди."""
        files_data = getattr(self, "files_data", None)
        table = getattr(self, "table", None)
        if not files_data or table is None or not hasattr(self, "_get_active_visible_rows"):
            return None
        active_rows = self._get_active_visible_rows()
        if not active_rows:
            return None
        items: list[dict[str, Any]] = []
        for r in active_rows:
            it0 = table.item(r, 0)
            if it0 is None:
                continue
            item_id = it0.data(Qt.ItemDataRole.UserRole)
            data = files_data.get(item_id)
            if isinstance(data, dict):
                data["item_id"] = item_id
                items.append(data)
        return items or None

    def send_to_reader_clicked(self, checked: bool = False, *, target_items: Any = None) -> None:
        """Умная отправка на ридер: проверка формата под устройство → конвертация при необходимости → отправка."""
        if getattr(self, "_device_sync_worker", None) is not None and self._device_sync_worker.isRunning():
            return
        if getattr(self, "_convert_worker", None) is not None and self._convert_worker.isRunning():
            return

        mode = str(self.app_settings.get("device_sync_mode", "mtp")).strip().lower()
        cur_fmt = str(self.app_settings.get("output_format", DEFAULT_OUTPUT_FORMAT)).strip().lower()
        profile = str(self.app_settings.get("device_profile", "custom")).strip().lower()

        compat_fn = _resolve_symbol("check_sync_format_compatibility")
        confirm_fn = _resolve_symbol("show_themed_confirm")
        access_fn = _resolve_symbol("check_directory_access")

        # Ранняя проверка несоответствия подключённого физического ридера и активного профиля
        connected_readers = getattr(self, "_connected_readers", None) or []
        rm_transport = str(self.app_settings.get("remarkable_transport", "usb_web")).strip().lower()
        is_local_send = mode not in NETWORK_SYNC_MODES and not (mode == "remarkable" and rm_transport != "usb_web")
        if connected_readers and is_local_send:
            presets = self._list_presets_with_profiles() if hasattr(self, "_list_presets_with_profiles") else []
            dev_report = evaluate_connected_device_compatibility(
                connected_readers,
                self.app_settings,
                available_presets=presets,
            )
            if dev_report.status == "mismatch":
                prof_lbl = (
                    self._get_device_profile_label(profile)
                    if hasattr(self, "_get_device_profile_label")
                    else profile
                )
                target_lbl = ""
                if dev_report.recommended_kind == "preset" and dev_report.recommended_label:
                    target_lbl = dev_report.recommended_label
                elif dev_report.recommended_kind == "profile" and dev_report.recommended_value:
                    target_lbl = (
                        self._get_device_profile_label(dev_report.recommended_value)
                        if hasattr(self, "_get_device_profile_label")
                        else dev_report.recommended_value
                    )
                if target_lbl and hasattr(self, "switch_profile_for_connected_device"):
                    confirmed = confirm_fn(
                        self._widget_parent(),
                        tr("settings.sync_device_mismatch_title"),
                        tr(
                            "settings.sync_device_mismatch_msg",
                            device=dev_report.connected_device_name,
                            profile=prof_lbl,
                            mode=self._sync_mode_display_name(mode),
                            target=target_lbl,
                        ),
                        tr("settings.sync_device_mismatch_switch_btn"),
                        icon_type="warning",
                    )
                    if not confirmed:
                        return
                    if not self.switch_profile_for_connected_device(source="converter", show_toast=False):
                        return
                    mode = str(self.app_settings.get("device_sync_mode", "mtp")).strip().lower()
                    cur_fmt = str(self.app_settings.get("output_format", DEFAULT_OUTPUT_FORMAT)).strip().lower()
                    profile = str(self.app_settings.get("device_profile", "custom")).strip().lower()
                else:
                    confirmed = confirm_fn(
                        self._widget_parent(),
                        tr("settings.sync_device_mismatch_title"),
                        tr(
                            "settings.sync_device_mismatch_msg_generic",
                            device=dev_report.connected_device_name,
                            profile=prof_lbl,
                            mode=self._sync_mode_display_name(mode),
                        ),
                        tr("settings.sync_device_mismatch_continue_btn"),
                        icon_type="warning",
                    )
                    if not confirmed:
                        return

        compat = compat_fn(mode, cur_fmt, device_profile=profile)
        if not compat["compatible"]:
            recommended = compat["recommended"]
            supported_str = ", ".join(f.upper() for f in compat["supported"])
            confirmed = confirm_fn(
                self._widget_parent(),
                tr("settings.sync_fmt_mismatch_title"),
                tr(
                    "settings.sync_fmt_mismatch_msg",
                    fmt=cur_fmt.upper(),
                    mode=self._sync_mode_display_name(mode),
                    supported=supported_str,
                    recommended=recommended.upper(),
                ),
                tr("settings.sync_fmt_switch_btn", recommended=recommended.upper()),
                icon_type="warning",
            )
            if not confirmed:
                return
            self.on_format_changed(recommended)
            cur_fmt = recommended

        target_dir = str(self.app_settings.get("device_sync_target", "documents/books")).strip()
        if mode == "folder":
            if not target_dir or not os.path.isdir(target_dir):
                self.choose_device_sync_target_dir()
                target_dir = str(self.app_settings.get("device_sync_target", "")).strip()
                if not target_dir or not os.path.isdir(target_dir):
                    return
            tgt_access = access_fn(target_dir)
            if tgt_access["protected"]:
                logger.error("Ранняя проверка доступа: папка ридера защищена ОС (%s)", target_dir)
                self._show_sync_permission_dialog(target_dir, dry_run=False)
                return

        delete_after = self._is_delete_after_send_enabled()
        selected_device_id = (
            self._get_selected_mtp_device_id()
            if mode == "mtp" and hasattr(self, "_get_selected_mtp_device_id")
            else None
        )

        effective_target_items = (
            target_items if target_items is not None else self._collect_active_queue_items_for_reader_send()
        )
        if effective_target_items is not None:
            plan = partition_items_for_reader_send(effective_target_items, self.app_settings, cur_fmt)
            if not plan.pending_items and not plan.existing_files and not plan.source_dir:
                return
            if plan.pending_items:
                self._run_conversion(
                    plan.pending_items,
                    debug=False,
                    device_sync_params={
                        "mode": mode,
                        "target_dir": target_dir,
                        "delete_after_send": delete_after,
                        "dry_run": False,
                        "existing_files": plan.existing_files,
                        "source_dir": plan.source_dir,
                        "device_id": selected_device_id,
                    },
                )
                return
            self.run_device_sync(
                dry_run=False,
                source_dir_override=plan.source_dir,
                explicit_files=plan.existing_files,
                device_id=selected_device_id,
            )
            return

        existing_files = self._collect_existing_queue_output_files(cur_fmt) if self.files_data else []
        if self.files_data:
            pending_items = self._collect_unconverted_queue_items(cur_fmt)
            if pending_items:
                self._run_conversion(
                    pending_items,
                    debug=False,
                    device_sync_params={
                        "mode": mode,
                        "target_dir": target_dir,
                        "delete_after_send": delete_after,
                        "dry_run": False,
                        "existing_files": existing_files,
                        "source_dir": self._resolve_device_sync_source_dir(),
                        "device_id": selected_device_id,
                    },
                )
                return

        self.run_device_sync(
            dry_run=False,
            explicit_files=existing_files,
            device_id=selected_device_id,
        )

    def _show_sync_permission_dialog(self, folder_path: str, dry_run: bool = False) -> None:
        title = tr("settings.sync_title_dry") if dry_run else tr("settings.sync_title")
        msg = tr("settings.sync_err_permission", source=os.path.abspath(folder_path))
        if sys.platform == "darwin":
            confirm_fn = _resolve_symbol("show_themed_confirm")
            if confirm_fn(
                self._widget_parent(),
                title,
                msg,
                tr("settings.btn_open_macos_privacy"),
                cancel_label=tr("common.ok"),
                icon_type="error",
            ):
                QDesktopServices.openUrl(
                    QUrl("x-apple.systempreferences:com.apple.preference.security?Privacy_FilesAndFolders")
                )
        else:
            msg_fn = _resolve_symbol("show_themed_message")
            msg_fn(self._widget_parent(), title, msg, "error")

    def run_device_sync(
        self,
        dry_run: bool = False,
        source_dir_override: str = "",
        explicit_files: list[str] | None = None,
        device_id: str | None = None,
    ) -> None:
        if getattr(self, "_device_sync_worker", None) is not None and self._device_sync_worker.isRunning():
            return
        msg_fn = _resolve_symbol("show_themed_message")
        access_fn = _resolve_symbol("check_directory_access")
        dlg_cls = _resolve_symbol("ConversionProgressDialog")
        worker_cls = _resolve_symbol("DeviceSyncWorker")

        source_dir = (
            source_dir_override
            if (source_dir_override and os.path.isdir(source_dir_override))
            else self._resolve_device_sync_source_dir()
        )
        if not source_dir:
            msg_fn(self._widget_parent(), tr("common.warning"), tr("settings.sync_err_no_source"), "warning")
            return
        if explicit_files is None and getattr(self, "files_data", None):
            cur_fmt = str(self.app_settings.get("output_format", DEFAULT_OUTPUT_FORMAT)).strip().lower()
            explicit_files = self._collect_existing_queue_output_files(cur_fmt)
        if not explicit_files:
            src_access = access_fn(source_dir)
            if src_access["protected"]:
                logger.error("Ранняя проверка доступа: папка защищена ОС (%s)", source_dir)
                self._show_sync_permission_dialog(source_dir, dry_run=dry_run)
                return
        mode = str(self.app_settings.get("device_sync_mode", "mtp")).strip().lower()
        target_dir = str(self.app_settings.get("device_sync_target", "documents/books")).strip()
        if mode == "folder":
            if not target_dir or not os.path.isdir(target_dir):
                self.choose_device_sync_target_dir()
                target_dir = str(self.app_settings.get("device_sync_target", "")).strip()
                if not target_dir or not os.path.isdir(target_dir):
                    return
            tgt_access = access_fn(target_dir)
            if tgt_access["protected"]:
                logger.error("Ранняя проверка доступа: папка ридера защищена ОС (%s)", target_dir)
                self._show_sync_permission_dialog(target_dir, dry_run=dry_run)
                return
        if device_id is None and mode == "mtp" and hasattr(self, "_get_selected_mtp_device_id"):
            device_id = self._get_selected_mtp_device_id()
        self._set_sync_buttons_enabled(False)
        self._device_sync_dlg = None
        self._device_sync_cancelled = False
        dlg_title = tr("settings.sync_title_dry") if dry_run else tr("settings.sync_title")
        sync_dlg = dlg_cls(
            self._widget_parent(),
            0,
            secondary_mode="sync",
            show_convert=False,
            custom_title=dlg_title,
        )
        self._device_sync_dlg = sync_dlg
        worker = worker_cls(
            mode=mode,
            source_dir=source_dir,
            target_dir=target_dir,
            dry_run=dry_run,
            explicit_files=explicit_files,
            device_id=device_id,
            app_settings=dict(self.app_settings),
            book_metadata_map=self._build_sync_book_metadata_map(),
            parent=self._qobject_parent(),
        )
        self._device_sync_worker = worker
        sync_dlg.cancel_requested.connect(self._on_device_sync_cancel_requested)
        worker.sync_progress.connect(sync_dlg.update_secondary)
        worker.finished_sync.connect(self._on_device_sync_finished)
        worker.finished.connect(worker.deleteLater)
        sync_dlg.open()
        worker.start()

    def _on_device_sync_finished(self, ok: bool, output: str, dry_run: bool) -> None:
        worker = getattr(self, "_device_sync_worker", None)
        self._device_sync_worker = None
        if getattr(self, "_closing", False):
            return
        dlg = getattr(self, "_device_sync_dlg", None)
        self._device_sync_dlg = None
        if dlg is not None:
            try:
                dlg.finish_and_close()
                dlg.deleteLater()
            except RuntimeError:
                pass
        self._set_sync_buttons_enabled(True)
        if getattr(self, "_device_sync_cancelled", False):
            self._device_sync_cancelled = False
            return
        title = tr("settings.sync_title_dry") if dry_run else tr("settings.sync_title")
        msg_fn = _resolve_symbol("show_themed_message")
        if ok:
            logger.info("Синхронизация с ридером завершена (dry_run=%s)", dry_run)
            msg_fn(self._widget_parent(), title, output, "info")
        else:
            logger.error("Ошибка синхронизации с ридером: %s", output)
            if worker is not None and getattr(worker, "last_error_code", "") == "permission":
                self._show_sync_permission_dialog(
                    getattr(worker, "last_error_path", "") or self._resolve_device_sync_source_dir(),
                    dry_run=dry_run,
                )
            else:
                msg_fn(self._widget_parent(), title, output, "error")
