import os
import sys

from PyQt6.QtCore import QUrl
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import QFileDialog, QInputDialog

from core.config import (
    DEFAULT_OUTPUT_FORMAT,
    DEVICE_PROFILES,
    get_default_library_output_dir,
    is_library_book_item,
)
from core.config import (
    load_app_settings as load_settings_file,
)
from core.config import (
    save_app_settings as save_settings_file,
)
from core.config import (
    sync_settings_from_fbc_config as sync_fbc_config,
)
from core.config import (
    update_fbc_config_file as write_fbc_config,
)
from core.device_sync import (
    DEVICE_SYNC_MODES,
    check_directory_access,
    check_sync_format_compatibility,
    detect_mounted_readers,
)
from core.email_sender import (
    is_email_auto_send_ready as check_email_auto_ready,
)
from core.email_sender import (
    is_smtp_configured,
)
from core.fb2_processor import find_existing_conversion_output, should_skip_existing_conversion, simulate_fbc_target
from core.i18n import tr
from core.logger import get_log_file_path, get_logger, set_debug_logging
from core.metadata_lookup import DEFAULT_ENABLED_PROVIDERS, DEFAULT_PROVIDER_ORDER
from core.workers import BackgroundTaskWorker, DeviceSyncWorker, TestEmailWorker
from ui.dialogs import ConversionProgressDialog, show_themed_confirm, show_themed_message

logger = get_logger("app")


class SettingsController:
    """Контроллер настроек приложения, профилей устройств, SMTP и синхронизации ридера."""

    def refresh_settings_visibility(self):
        from ui.pages.settings import apply_settings_filter_and_visibility

        apply_settings_filter_and_visibility(self, reset_scroll=False)

    def select_settings_category(self, category_key):
        from ui.pages.settings import apply_settings_filter_and_visibility

        self._settings_active_category = str(category_key or "general")
        search_edit = getattr(self, "settings_search_edit", None)
        if search_edit is not None and search_edit.text():
            search_edit.blockSignals(True)
            search_edit.clear()
            search_edit.blockSignals(False)
        apply_settings_filter_and_visibility(self, reset_scroll=True)

    def on_settings_search_changed(self, _text=None):
        from ui.pages.settings import apply_settings_filter_and_visibility

        apply_settings_filter_and_visibility(self, reset_scroll=True)

    def _set_setting(self, key, value, *, update_fbc=True, refresh_preview=False, debounce=False):
        """Унифицированное обновление параметра настроек с сохранением и синхронизацией config.yaml."""
        self.app_settings[key] = value
        if debounce:
            self._schedule_settings_save(update_fbc_config=update_fbc)
        else:
            self.save_app_settings()
            if update_fbc:
                self.update_fbc_config_file()
        if hasattr(self, "settings_changed"):
            self.settings_changed.emit(str(key), value)
        if refresh_preview:
            self.refresh_preview()

    def on_footnotes_mode_changed(self, val):
        self._set_setting("footnotes_mode", str(val or "float"))

    def on_soft_hyphen_changed(self, val):
        self._set_setting("insert_soft_hyphen", str(val or "false"))

    def on_dropcaps_enable_changed(self, val):
        self._set_setting("dropcaps_enable", str(val or "true"))

    def on_fn_translit_changed(self, val):
        self._set_setting("file_name_transliterate", str(val or "false"))

    def on_meta_translit_changed(self, val):
        self._set_setting("meta_transliterate", str(val or "false"))

    def on_fbc_bool_setting_changed(self, key, val):
        self._set_setting(key, str(val or "false"))
        if key in ("annotation_enable", "page_map_enable"):
            self.refresh_settings_visibility()

    def on_toc_placement_changed(self, val):
        v = str(val or "after")
        self._set_setting("toc_page_placement", v if v in ("none", "before", "after") else "after")

    def on_toc_type_changed(self, val):
        v = str(val or "normal")
        self._set_setting("toc_type", v if v in ("normal", "old_kindle", "flat") else "normal")

    def on_page_map_size_changed(self, val):
        digits = str(val or "").strip()
        if digits.isdigit():
            self._set_setting("page_map_size", digits, debounce=True)

    def on_image_scale_changed(self, val):
        if val:
            self._set_setting("image_scale_factor", str(val).strip())

    def on_skip_existing_toggled(self, checked):
        self._set_setting("skip_existing", "true" if checked else "false", update_fbc=False)

    def on_raster_format_changed(self, val):
        self._set_setting("raster_format", val, refresh_preview=True)

    def on_rasterize_svg_changed(self, val):
        self._set_setting("rasterize_svg", val, refresh_preview=True)

    def on_remove_transparency_changed(self, val):
        self._set_setting("remove_transparency", val)

    def on_optimize_images_changed(self, val):
        self._set_setting("optimize_images", val)
        self.refresh_settings_visibility()

    def on_jpeg_quality_changed(self, val):
        if val:
            self._set_setting("jpeg_quality_level", val)

    def on_azw3_compression_changed(self, val):
        self._set_setting("azw3_compression", val)

    def on_kfx_compression_changed(self, val):
        self._set_setting("kfx_compression", val)

    def on_azw3_apnx_changed(self, val):
        self._set_setting("azw3_apnx", val)

    def on_markdown_images_changed(self, val):
        self._set_setting("markdown_images", val)

    def on_convert_workers_changed(self, val):
        self._set_setting("convert_workers", str(val or "auto"), update_fbc=False)

    def on_baseline_jpeg_changed(self, val):
        self._set_setting("baseline_jpeg", val)

    def on_grayscale_changed(self, idx=None):
        self._set_setting("grayscale", self._get_combo_data(self.grayscale_cb, "none"), refresh_preview=True)
        if hasattr(self, "sync_style_color_palettes"):
            self.sync_style_color_palettes()

    def on_image_color_profile_changed(self, idx=None):
        from core.image_optimizer import resolve_image_display_profile

        self.app_settings.pop("image_color_profile_custom", None)
        profile_id = self._get_combo_data(self.image_color_profile_cb, "none")
        prof_mode = resolve_image_display_profile(profile_id).get("mode", "original")
        cur_gray = str(self.app_settings.get("grayscale", "none") or "none")
        new_gray = None
        if prof_mode == "grayscale" and cur_gray == "none":
            new_gray = "luma"
        elif prof_mode == "color" and cur_gray != "none":
            new_gray = "none"

        if new_gray is not None:
            self.app_settings["grayscale"] = new_gray
            if hasattr(self, "grayscale_cb"):
                self.grayscale_cb.blockSignals(True)
                self._set_combo_by_data(self.grayscale_cb, new_gray)
                self.grayscale_cb.blockSignals(False)

        self._set_setting(
            "image_color_profile",
            profile_id,
            update_fbc=(new_gray is not None),
            refresh_preview=True,
        )
        if hasattr(self, "sync_style_color_palettes"):
            self.sync_style_color_palettes()

    def on_fit_to_screen_changed(self, idx=None):
        self._set_setting("fit_to_screen", self._get_combo_data(self.fit_to_screen_cb, "false"))

    def on_cover_resize_changed(self, idx=None):
        self._set_setting("cover_resize", self._get_combo_data(self.cover_resize_cb, "keepAR"))

    def _schedule_settings_save(self, update_fbc_config=False):
        self._pending_settings_save = True
        if update_fbc_config:
            self._pending_fbc_config_save = True
        self._settings_save_timer.start()

    def _flush_pending_settings(self):
        if self._settings_save_timer.isActive():
            self._settings_save_timer.stop()
        need_settings = self._pending_settings_save
        need_fbc = self._pending_fbc_config_save
        self._pending_settings_save = False
        self._pending_fbc_config_save = False
        if need_settings:
            self.save_app_settings()
        if need_fbc:
            self.update_fbc_config_file()

    def load_app_settings(self):
        load_settings_file(self.settings_path, self.app_settings)

    def save_app_settings(self):
        from core.config import get_last_plaintext_secret_fields

        save_settings_file(self.settings_path, self.app_settings)
        plaintext_fields = get_last_plaintext_secret_fields()
        if (
            plaintext_fields
            and not getattr(self, "_warned_plaintext_secrets", False)
            and not getattr(self, "_closing", False)
            and hasattr(self, "isVisible")
            and self.isVisible()
        ):
            self._warned_plaintext_secrets = True
            show_themed_message(self, tr("common.warning"), tr("settings.email_keyring_warning"), "warning")

    def sync_settings_from_fbc_config(self):
        sync_fbc_config(self.fbc_config_path, self.app_settings)

    def update_fbc_config_file(self):
        write_fbc_config(self.fbc_config_path, self.css_path, self.app_settings)

    def _set_device_profile_combo(self, profile_key):
        if hasattr(self, "device_profile_combo"):
            idx = self.device_profile_combo.findData(profile_key)
            if idx >= 0 and self.device_profile_combo.currentIndex() != idx:
                self.device_profile_combo.blockSignals(True)
                self.device_profile_combo.setCurrentIndex(idx)
                self.device_profile_combo.blockSignals(False)

    def on_format_changed(self, fmt_val):
        if not fmt_val:
            return
        self.app_settings["output_format"] = fmt_val
        if not getattr(self, "_applying_device_profile", False):
            cur_prof = self.app_settings.get("device_profile", "custom")
            preset = DEVICE_PROFILES.get(cur_prof)
            if preset and preset.get("output_format") != fmt_val:
                self.app_settings["device_profile"] = "custom"
                self._set_device_profile_combo("custom")
        self.save_app_settings()
        if hasattr(self, "settings_changed"):
            self.settings_changed.emit("output_format", fmt_val)
        self.update_header_status()
        if hasattr(self, "format_selector") and self.format_selector.get() != fmt_val:
            self.format_selector.set(fmt_val)
        if hasattr(self, "format_combo"):
            idx = self.format_combo.findData(fmt_val)
            if idx >= 0 and self.format_combo.currentIndex() != idx:
                self.format_combo.blockSignals(True)
                self.format_combo.setCurrentIndex(idx)
                self.format_combo.blockSignals(False)
        self._refresh_all_target_filenames()
        self._refresh_filename_builder_preview()
        self.refresh_settings_visibility()

    def on_device_profile_changed(self, profile_key):
        key = str(profile_key or "custom").strip().lower()
        self.app_settings["device_profile"] = key
        self._set_device_profile_combo(key)
        preset = DEVICE_PROFILES.get(key)
        if not preset:
            self.save_app_settings()
            self.update_header_status()
            return

        self._applying_device_profile = True
        try:
            for k, v in preset.items():
                self.app_settings[k] = str(v)

            fmt_val = preset.get("output_format")
            if fmt_val:
                if hasattr(self, "format_selector"):
                    self.format_selector.set(fmt_val)
                if hasattr(self, "format_combo"):
                    idx = self.format_combo.findData(fmt_val)
                    if idx >= 0:
                        self.format_combo.blockSignals(True)
                        self.format_combo.setCurrentIndex(idx)
                        self.format_combo.blockSignals(False)

            for attr, skey in (
                ("screen_w_edit", "screen_width"),
                ("screen_h_edit", "screen_height"),
                ("screen_dpi_edit", "screen_dpi"),
            ):
                if skey in preset and hasattr(self, attr):
                    ed = getattr(self, attr)
                    ed.blockSignals(True)
                    ed.setText(str(preset[skey]))
                    ed.blockSignals(False)

            selector_sync = [
                ("footnotes_mode_selector", "footnotes_mode"),
                ("rem_trans_selector", "remove_transparency"),
                ("rasterize_svg_selector", "rasterize_svg"),
                ("kfx_comp_selector", "kfx_compression"),
                ("optimize_img_selector", "optimize_images"),
            ]
            for attr, skey in selector_sync:
                if skey in preset and hasattr(self, attr):
                    getattr(self, attr).set(str(preset[skey]))

            for attr, skey in (
                ("grayscale_cb", "grayscale"),
                ("image_color_profile_cb", "image_color_profile"),
                ("fit_to_screen_cb", "fit_to_screen"),
                ("cover_resize_cb", "cover_resize"),
            ):
                if skey in preset and hasattr(self, attr):
                    cb = getattr(self, attr)
                    cb.blockSignals(True)
                    self._set_combo_by_data(cb, str(preset[skey]))
                    cb.blockSignals(False)

            if "jpeg_quality_level" in preset and hasattr(self, "jpeg_qual_cb"):
                self.jpeg_qual_cb.blockSignals(True)
                self.jpeg_qual_cb.setCurrentText(str(preset["jpeg_quality_level"]))
                self.jpeg_qual_cb.blockSignals(False)

            self.save_app_settings()
            self.update_fbc_config_file()
            self.update_header_status()
            self._refresh_all_target_filenames()
            self._refresh_filename_builder_preview()
            if hasattr(self, "sync_style_color_palettes"):
                self.sync_style_color_palettes()
            self.refresh_settings_visibility()
            self.refresh_preview()
            logger.info("Применён профиль устройства: %s", key)
        finally:
            self._applying_device_profile = False

    def on_screen_param_changed(self, key, val):
        digits = val.strip()
        if not digits.isdigit():
            return
        self.app_settings[key] = digits
        if not getattr(self, "_applying_device_profile", False):
            self.app_settings["device_profile"] = "custom"
            self._set_device_profile_combo("custom")
            self.update_header_status()
        self._schedule_settings_save(update_fbc_config=True)

    def on_filename_mode_changed(self, mode_val):
        mode = "custom" if mode_val == "custom" else "default"
        self.app_settings["filename_mode"] = mode
        self.save_app_settings()
        self.update_fbc_config_file()
        if hasattr(self, "filename_builder"):
            self.filename_builder.setVisible(mode == "custom")
        self._refresh_all_target_filenames()

    def on_filename_tokens_changed(self, tokens):
        self.app_settings["filename_tokens"] = tokens
        self.save_app_settings()
        self.update_fbc_config_file()
        self._refresh_all_target_filenames()

    def on_title_template_mode_changed(self, mode_val):
        mode = "custom" if mode_val == "custom" else "filename"
        self.app_settings["title_template_mode"] = mode
        self.save_app_settings()
        self.update_fbc_config_file()
        if hasattr(self, "title_template_builder"):
            self.title_template_builder.setVisible(mode == "custom")

    def on_title_template_tokens_changed(self, tokens):
        self.app_settings["title_template_tokens"] = tokens
        self.save_app_settings()
        self.update_fbc_config_file()

    def on_save_mode_changed(self, mode_val):
        self.app_settings["save_mode"] = mode_val
        self.save_app_settings()
        self.btn_choose_dir.setEnabled(mode_val == "custom")
        self.refresh_settings_visibility()
        self.update_header_status()

    def choose_custom_output_dir(self):
        folder = QFileDialog.getExistingDirectory(
            self,
            tr("settings.dlg_choose_dir"),
            self.app_settings.get("custom_output_dir", os.path.expanduser("~"))
        )
        if folder:
            self.app_settings["custom_output_dir"] = folder
            self.lbl_custom_dir.setText(folder)
            self.save_app_settings()

    def choose_library_output_dir(self):
        cur = str(self.app_settings.get("library_output_dir") or "").strip()
        start_dir = cur if (cur and os.path.isdir(cur)) else get_default_library_output_dir()
        folder = QFileDialog.getExistingDirectory(
            self,
            tr("library.dlg_choose_output_dir"),
            start_dir,
        )
        if folder:
            self.app_settings["library_output_dir"] = folder
            if hasattr(self, "lbl_library_output_dir"):
                self.lbl_library_output_dir.setText(folder)
            self.save_app_settings()

    def is_email_auto_send_ready(self):
        return check_email_auto_ready(self.app_settings)

    def update_convert_button_text(self):
        if not hasattr(self, "btn_convert"):
            return
        visible_count, selected_count = (
            self._get_visible_and_selected_counts()
            if hasattr(self, "_get_visible_and_selected_counts")
            else (0, 0)
        )
        email_ready = self.is_email_auto_send_ready()
        self.btn_convert.setText(tr("converter.btn_convert_send") if email_ready else tr("converter.btn_convert"))
        if hasattr(self.btn_convert, "set_badge_count"):
            self.btn_convert.set_badge_count(selected_count if 0 < selected_count < visible_count else 0)
        if hasattr(self, "is_lan_server_running") and self.is_lan_server_running():
            self.sync_lan_server_queue_snapshot()

    def on_email_auto_changed(self, val):
        self.app_settings["email_auto_send"] = val
        self.save_app_settings()
        self.update_convert_button_text()

    def on_email_field_changed(self, key, val):
        self.app_settings[key] = val.strip() if key != "smtp_password" else val
        self.update_convert_button_text()
        self._schedule_settings_save(update_fbc_config=False)

    def send_test_email_clicked(self):
        if getattr(self, "_test_email_worker", None) is not None and self._test_email_worker.isRunning():
            return
        if not is_smtp_configured(self.app_settings):
            show_themed_message(self, tr("common.warning"), tr("settings.email_test_incomplete"), "warning")
            return
        if hasattr(self, "btn_test_email"):
            self.btn_test_email.setEnabled(False)
            self.btn_test_email.setText(tr("settings.btn_test_email_sending"))
        worker = TestEmailWorker(
            dict(self.app_settings),
            app_name=self.app_name,
            app_version=self.app_version,
            parent=self,
        )
        self._test_email_worker = worker
        worker.finished_test.connect(self._on_test_email_finished)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def _on_test_email_finished(self, ok, err_msg):
        self._test_email_worker = None
        if getattr(self, "_closing", False):
            return
        if hasattr(self, "btn_test_email"):
            try:
                self.btn_test_email.setEnabled(True)
                self.btn_test_email.setText(tr("settings.btn_test_email"))
            except RuntimeError:
                pass
        if ok:
            recipient = self.app_settings.get("email_to", "").strip()
            logger.info("Тестовое письмо SMTP успешно отправлено на %s", recipient)
            show_themed_message(self, tr("common.success"), tr("settings.email_test_ok", email=recipient), "info")
        else:
            logger.error("Ошибка отправки тестового письма SMTP: %s", err_msg)
            show_themed_message(self, tr("converter.err_email_title"), tr("settings.email_test_err", e=err_msg), "error")

    def on_device_sync_mode_changed(self, val):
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

    def on_device_sync_target_changed(self, val):
        self.app_settings["device_sync_target"] = str(val or "").strip()
        self._schedule_settings_save(update_fbc_config=False)

    def on_device_sync_delete_after_changed(self, val):
        self.app_settings["device_sync_delete_after_send"] = "true" if str(val).lower() == "true" else "false"
        self.save_app_settings()

    def on_kobo_db_field_changed(self, key, val):
        if key not in ("kobo_db_sync_enabled", "kobo_shelf_mode", "kobo_write_series_first_plug"):
            return
        self.app_settings[key] = str(val or "").strip().lower()
        self.save_app_settings()
        if key == "kobo_db_sync_enabled":
            self.refresh_settings_visibility()

    def on_remarkable_field_changed(self, key, val):
        if key not in (
            "remarkable_transport",
            "remarkable_host",
            "remarkable_ssh_user",
            "remarkable_ssh_key",
            "remarkable_cloud_url",
            "remarkable_cloud_sync_url",
            "remarkable_cloud_token",
        ):
            return
        clean = str(val or "") if key == "remarkable_cloud_token" else str(val or "").strip()
        self.app_settings[key] = clean
        if key == "remarkable_transport":
            self.save_app_settings()
            self.refresh_settings_visibility()
        else:
            self._schedule_settings_save(update_fbc_config=False)

    def choose_remarkable_ssh_key_clicked(self):
        start = str(self.app_settings.get("remarkable_ssh_key") or os.path.join(os.path.expanduser("~"), ".ssh")).strip()
        if not os.path.exists(start):
            start = os.path.expanduser("~")
        fp, _ = QFileDialog.getOpenFileName(self, tr("settings.dlg_choose_ssh_key"), start)
        if fp:
            self.app_settings["remarkable_ssh_key"] = fp
            if hasattr(self, "remarkable_ssh_key_edit"):
                self.remarkable_ssh_key_edit.setText(fp)
            self.save_app_settings()

    def pair_remarkable_cloud_clicked(self):
        auth_url = str(self.app_settings.get("remarkable_cloud_url") or "").strip()
        if not auth_url:
            show_themed_message(self, tr("common.warning"), tr("settings.err_rm_cloud_url_missing"), "warning")
            return
        code, ok = QInputDialog.getText(
            self,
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

        worker = BackgroundTaskWorker(_work, parent=self)
        self._sync_test_worker = worker

        def _on_done(token, err, w=worker):
            if getattr(self, "_sync_test_worker", None) is w:
                self._sync_test_worker = None
            if getattr(self, "_closing", False):
                return
            if err is not None:
                show_themed_message(self, tr("common.error"), tr("settings.err_rm_pair", e=err), "error")
                return
            self.app_settings["remarkable_cloud_token"] = str(token or "").strip()
            if hasattr(self, "remarkable_cloud_token_edit"):
                self.remarkable_cloud_token_edit.setText(self.app_settings["remarkable_cloud_token"])
            self.save_app_settings()
            show_themed_message(self, tr("common.success"), tr("settings.msg_rm_pair_ok"), "info")

        worker.finished_task.connect(_on_done)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def on_network_delivery_field_changed(self, key, val):
        secret_keys = ("webdav_password", "koreader_password")
        allowed = (
            "webdav_url", "webdav_username", "webdav_password", "webdav_remote_dir",
            "sftp_host", "sftp_port", "sftp_username", "sftp_key_path", "sftp_remote_dir",
            "koreader_host", "koreader_port", "koreader_password", "koreader_remote_dir",
        )
        if key not in allowed:
            return
        self.app_settings[key] = str(val or "") if key in secret_keys else str(val or "").strip()
        self._schedule_settings_save(update_fbc_config=False)

    def choose_sftp_key_clicked(self):
        start = str(self.app_settings.get("sftp_key_path") or os.path.join(os.path.expanduser("~"), ".ssh")).strip()
        if not os.path.exists(start):
            start = os.path.expanduser("~")
        fp, _ = QFileDialog.getOpenFileName(self, tr("settings.dlg_choose_ssh_key"), start)
        if fp:
            self.app_settings["sftp_key_path"] = fp
            if hasattr(self, "sftp_key_edit"):
                self.sftp_key_edit.setText(fp)
            self.save_app_settings()

    def test_device_sync_connection_clicked(self):
        if getattr(self, "_sync_test_worker", None) is not None and self._sync_test_worker.isRunning():
            return
        mode = str(self.app_settings.get("device_sync_mode", "mtp")).strip().lower()
        cfg_snapshot = dict(self.app_settings)
        if hasattr(self, "btn_sync_test_conn"):
            self.btn_sync_test_conn.setEnabled(False)
            self.btn_sync_test_conn.setText(tr("settings.btn_sync_testing"))
        from core.network_delivery import test_network_delivery_connection

        worker = BackgroundTaskWorker(lambda: test_network_delivery_connection(mode, cfg_snapshot), parent=self)
        self._sync_test_worker = worker

        def _on_done(res, err, w=worker):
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
            if err is not None:
                show_themed_message(self, tr("settings.sync_title"), tr("settings.msg_sync_test_err", e=err), "error")
                return
            ok, details = res
            if ok:
                show_themed_message(self, tr("settings.sync_title"), tr("settings.msg_sync_test_ok", details=details), "info")
            else:
                show_themed_message(self, tr("settings.sync_title"), tr("settings.msg_sync_test_err", e=details), "error")

        worker.finished_task.connect(_on_done)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def on_metadata_provider_toggled(self, provider_id, checked):
        raw = self.app_settings.get("metadata_providers")
        cur = set(DEFAULT_ENABLED_PROVIDERS) if raw is None else set(raw)
        if checked:
            cur.add(provider_id)
        else:
            cur.discard(provider_id)
        self.app_settings["metadata_providers"] = [p for p in DEFAULT_PROVIDER_ORDER if p in cur]
        self.save_app_settings()
        self.refresh_settings_visibility()

    def on_google_books_key_changed(self, val):
        self.app_settings["google_books_api_key"] = str(val or "").strip()
        self._schedule_settings_save(update_fbc_config=False)

    def on_opds_field_changed(self, key, val):
        if key not in ("opds_url", "opds_username", "opds_password"):
            return
        self.app_settings[key] = str(val or "").strip() if key != "opds_password" else str(val or "")
        self._schedule_settings_save(update_fbc_config=False)

    def choose_device_sync_target_dir(self):
        cur = self.app_settings.get("device_sync_target", "")
        start_dir = cur if (cur and os.path.isdir(cur)) else os.path.expanduser("~")
        folder = QFileDialog.getExistingDirectory(self, tr("settings.dlg_choose_sync_dir"), start_dir)
        if folder:
            self.app_settings["device_sync_target"] = folder
            if hasattr(self, "device_sync_target_edit"):
                self.device_sync_target_edit.setText(folder)
            self.save_app_settings()

    def detect_device_sync_target_clicked(self):
        """Автоматически находит подключённые USB-ридеры (Kobo, Kindle, PocketBook, BOOX) и облачные папки Kobo."""
        found = detect_mounted_readers()
        if not found:
            show_themed_message(self, tr("settings.sync_title"), tr("settings.msg_detect_reader_none"), "info")
            return
        if len(found) == 1:
            chosen = found[0]
        else:
            labels = [f"{d['name']} — {d['path']}" for d in found]
            label, ok = QInputDialog.getItem(
                self,
                tr("settings.dlg_detect_reader_title"),
                tr("settings.dlg_detect_reader_prompt"),
                labels,
                0,
                False,
            )
            if not ok or label not in labels:
                return
            chosen = found[labels.index(label)]

        self.on_device_sync_mode_changed("folder")
        self.app_settings["device_sync_target"] = chosen["path"]
        if hasattr(self, "device_sync_target_edit"):
            self.device_sync_target_edit.setText(chosen["path"])
        self.save_app_settings()
        show_themed_message(
            self,
            tr("settings.sync_title"),
            tr("settings.msg_detect_reader_ok", name=chosen["name"], path=chosen["path"]),
            "info",
        )

    def _resolve_device_sync_source_dir(self):
        if self.app_settings.get("save_mode") == "custom":
            cdir = (self.app_settings.get("custom_output_dir") or "").strip()
            if cdir and os.path.isdir(cdir):
                return cdir
        for data in self.files_data.values():
            p = data.get("path")
            if p:
                d = os.path.dirname(os.path.abspath(p))
                if os.path.isdir(d):
                    return d
        cdir = (self.app_settings.get("custom_output_dir") or "").strip()
        home_dir = os.path.abspath(os.path.expanduser("~"))
        if cdir and os.path.isdir(cdir) and os.path.abspath(cdir) != home_dir:
            return cdir
        return ""

    def _set_sync_buttons_enabled(self, enabled):
        for attr in ("btn_sync_now", "btn_sync_dry_run", "btn_sync_device"):
            btn = getattr(self, attr, None)
            if btn is not None:
                try:
                    btn.setEnabled(enabled)
                except RuntimeError:
                    pass

    def _on_device_sync_cancel_requested(self):
        self._device_sync_cancelled = True
        worker = getattr(self, "_device_sync_worker", None)
        if worker is not None:
            try:
                worker.cancel()
            except RuntimeError:
                pass

    def _sync_mode_display_name(self, mode):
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

    def _build_sync_book_metadata_map(self):
        meta_map = {}
        cur_fmt = str(self.app_settings.get("output_format", DEFAULT_OUTPUT_FORMAT)).strip().lower()
        fn_mode = self.app_settings.get("filename_mode", "default")
        fn_tokens = self.app_settings.get("filename_tokens")
        save_mode = self.app_settings.get("save_mode", "source")
        custom_dir = (self.app_settings.get("custom_output_dir") or "").strip()
        for data in (getattr(self, "files_data", None) or {}).values():
            if not isinstance(data, dict) or not isinstance(data.get("meta"), dict):
                continue
            meta = dict(data["meta"])
            target_name = simulate_fbc_target(meta, cur_fmt, fn_mode, fn_tokens)
            if target_name:
                meta_map[target_name] = meta
                meta_map[target_name.lower()] = meta
                p = data.get("path")
                if p:
                    dest_dir = custom_dir if (save_mode == "custom" and custom_dir and os.path.isdir(custom_dir)) else os.path.dirname(os.path.abspath(p))
                    full_p = os.path.abspath(os.path.join(dest_dir, target_name))
                    meta_map[full_p] = meta
                    meta_map[os.path.normcase(full_p)] = meta
        return meta_map

    def _is_delete_after_send_enabled(self):
        return str(self.app_settings.get("device_sync_delete_after_send", "false")).lower() == "true"

    def _is_filename_transliterate_enabled(self):
        return str(self.app_settings.get("file_name_transliterate", "false")).strip().lower() == "true"

    def _collect_unconverted_queue_items(self, target_format):
        """Возвращает книги из очереди, для которых ещё нет актуального сконвертированного файла."""
        pending = []
        delete_after = self._is_delete_after_send_enabled()
        fn_translit = self._is_filename_transliterate_enabled()
        save_mode = self.app_settings.get("save_mode", "source")
        custom_dir = (self.app_settings.get("custom_output_dir") or "").strip()
        fn_mode = self.app_settings.get("filename_mode", "default")
        fn_tokens = self.app_settings.get("filename_tokens")
        for item_id, data in self.files_data.items():
            if not isinstance(data, dict) or not data.get("path"):
                continue
            if delete_after or is_library_book_item(data, self.app_settings):
                data["item_id"] = item_id
                pending.append(data)
                continue
            target_name = simulate_fbc_target(data.get("meta") or {}, target_format, fn_mode, fn_tokens)
            if save_mode == "custom" and custom_dir and os.path.isdir(custom_dir):
                dest_dir = custom_dir
            else:
                dest_dir = os.path.dirname(os.path.abspath(data["path"]))
            if not should_skip_existing_conversion(data, dest_dir, target_name, transliterate=fn_translit):
                data["item_id"] = item_id
                pending.append(data)
        return pending

    def _collect_existing_queue_output_files(self, target_format):
        """Возвращает пути уже существующих сконвертированных файлов для книг с диска из очереди."""
        if self._is_delete_after_send_enabled():
            return []
        found = []
        seen = set()
        fn_translit = self._is_filename_transliterate_enabled()
        save_mode = self.app_settings.get("save_mode", "source")
        custom_dir = (self.app_settings.get("custom_output_dir") or "").strip()
        fn_mode = self.app_settings.get("filename_mode", "default")
        fn_tokens = self.app_settings.get("filename_tokens")
        for data in self.files_data.values():
            if not isinstance(data, dict) or not data.get("path"):
                continue
            if is_library_book_item(data, self.app_settings):
                continue
            target_name = simulate_fbc_target(data.get("meta") or {}, target_format, fn_mode, fn_tokens)
            if save_mode == "custom" and custom_dir and os.path.isdir(custom_dir):
                dest_dir = custom_dir
            else:
                dest_dir = os.path.dirname(os.path.abspath(data["path"]))
            cand = find_existing_conversion_output(dest_dir, target_name, transliterate=fn_translit)
            if not cand:
                continue
            norm = os.path.normcase(os.path.abspath(cand))
            if norm not in seen:
                seen.add(norm)
                found.append(cand)
        return found

    def send_to_reader_clicked(self, checked=False, *, target_items=None):
        """Умная отправка на ридер: проверка формата под устройство → конвертация при необходимости → отправка."""
        if getattr(self, "_device_sync_worker", None) is not None and self._device_sync_worker.isRunning():
            return
        if getattr(self, "_convert_worker", None) is not None and self._convert_worker.isRunning():
            return

        mode = str(self.app_settings.get("device_sync_mode", "mtp")).strip().lower()
        cur_fmt = str(self.app_settings.get("output_format", DEFAULT_OUTPUT_FORMAT)).strip().lower()
        profile = str(self.app_settings.get("device_profile", "custom")).strip().lower()

        compat = check_sync_format_compatibility(mode, cur_fmt, device_profile=profile)
        if not compat["compatible"]:
            recommended = compat["recommended"]
            supported_str = ", ".join(f.upper() for f in compat["supported"])
            confirmed = show_themed_confirm(
                self,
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
            tgt_access = check_directory_access(target_dir)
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

        if target_items is not None:
            items = [d for d in target_items if isinstance(d, dict) and d.get("path")]
            if not items:
                return
            fn_translit = self._is_filename_transliterate_enabled()
            save_mode = self.app_settings.get("save_mode", "source")
            custom_dir = (self.app_settings.get("custom_output_dir") or "").strip()
            fn_mode = self.app_settings.get("filename_mode", "default")
            fn_tokens = self.app_settings.get("filename_tokens")
            pending_items = []
            existing_files = []
            seen = set()
            for data in items:
                if delete_after or is_library_book_item(data, self.app_settings):
                    pending_items.append(data)
                    continue
                target_name = simulate_fbc_target(data.get("meta") or {}, cur_fmt, fn_mode, fn_tokens)
                if save_mode == "custom" and custom_dir and os.path.isdir(custom_dir):
                    dest_dir = custom_dir
                else:
                    dest_dir = os.path.dirname(os.path.abspath(data["path"]))
                if should_skip_existing_conversion(data, dest_dir, target_name, transliterate=fn_translit):
                    cand = find_existing_conversion_output(dest_dir, target_name, transliterate=fn_translit)
                    if cand:
                        norm = os.path.normcase(os.path.abspath(cand))
                        if norm not in seen:
                            seen.add(norm)
                            existing_files.append(cand)
                else:
                    pending_items.append(data)

            src_dir = (
                custom_dir
                if (save_mode == "custom" and custom_dir and os.path.isdir(custom_dir))
                else os.path.dirname(os.path.abspath(items[0]["path"]))
            )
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
                        "source_dir": src_dir,
                        "device_id": selected_device_id,
                    },
                )
                return
            self.run_device_sync(
                dry_run=False,
                source_dir_override=src_dir,
                explicit_files=existing_files,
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

    def _show_sync_permission_dialog(self, folder_path, dry_run=False):
        title = tr("settings.sync_title_dry") if dry_run else tr("settings.sync_title")
        msg = tr("settings.sync_err_permission", source=os.path.abspath(folder_path))
        if sys.platform == "darwin":
            if show_themed_confirm(
                self,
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
            show_themed_message(self, title, msg, "error")

    def run_device_sync(self, dry_run=False, source_dir_override="", explicit_files=None, device_id=None):
        if getattr(self, "_device_sync_worker", None) is not None and self._device_sync_worker.isRunning():
            return
        source_dir = (
            source_dir_override
            if (source_dir_override and os.path.isdir(source_dir_override))
            else self._resolve_device_sync_source_dir()
        )
        if not source_dir:
            show_themed_message(self, tr("common.warning"), tr("settings.sync_err_no_source"), "warning")
            return
        if explicit_files is None and self.files_data:
            cur_fmt = str(self.app_settings.get("output_format", DEFAULT_OUTPUT_FORMAT)).strip().lower()
            explicit_files = self._collect_existing_queue_output_files(cur_fmt)
        if not explicit_files:
            src_access = check_directory_access(source_dir)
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
            tgt_access = check_directory_access(target_dir)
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
        sync_dlg = ConversionProgressDialog(
            self,
            0,
            secondary_mode="sync",
            show_convert=False,
            custom_title=dlg_title,
        )
        self._device_sync_dlg = sync_dlg
        worker = DeviceSyncWorker(
            mode=mode,
            source_dir=source_dir,
            target_dir=target_dir,
            dry_run=dry_run,
            explicit_files=explicit_files,
            device_id=device_id,
            app_settings=dict(self.app_settings),
            book_metadata_map=self._build_sync_book_metadata_map(),
            parent=self,
        )
        self._device_sync_worker = worker
        sync_dlg.cancel_requested.connect(self._on_device_sync_cancel_requested)
        worker.sync_progress.connect(sync_dlg.update_secondary)
        worker.finished_sync.connect(self._on_device_sync_finished)
        worker.finished.connect(worker.deleteLater)
        sync_dlg.open()
        worker.start()

    def _on_device_sync_finished(self, ok, output, dry_run):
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
        if ok:
            logger.info("Синхронизация с ридером завершена (dry_run=%s)", dry_run)
            show_themed_message(self, title, output, "info")
        else:
            logger.error("Ошибка синхронизации с ридером: %s", output)
            if worker is not None and getattr(worker, "last_error_code", "") == "permission":
                self._show_sync_permission_dialog(
                    getattr(worker, "last_error_path", "") or self._resolve_device_sync_source_dir(),
                    dry_run=dry_run,
                )
            else:
                show_themed_message(self, title, output, "error")

    def is_debug_logging_enabled(self):
        return str(self.app_settings.get("debug_logging", "false")).strip().lower() == "true"

    def on_debug_logging_toggled(self, checked):
        enabled = bool(checked)
        self.app_settings["debug_logging"] = "true" if enabled else "false"
        self.save_app_settings()
        app_info = None
        if enabled:
            app_info = {
                "App": f"{getattr(self, 'app_name', 'FBC GUI')} v{getattr(self, 'app_version', '')} (build {getattr(self, 'build_number', '')})",
                "fb2cng": getattr(self, "fbc_version", ""),
                "Format": self.app_settings.get("output_format", ""),
                "Device profile": self.app_settings.get("device_profile", ""),
                "Theme": f"{self.app_settings.get('theme', '')} ({self.app_settings.get('theme_mode', '')})",
                "Language": self.app_settings.get("language", ""),
                "Library enabled": self.app_settings.get("library_enabled", "false"),
                "base_dir": getattr(self, "base_dir", ""),
            }
        set_debug_logging(enabled, app_info=app_info)

    def open_log_file(self):
        log_path = get_log_file_path() or self.log_path
        if log_path and os.path.isfile(log_path):
            QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.abspath(log_path)))
        else:
            show_themed_message(self, tr("common.info"), tr("about.err_no_log", path=log_path), "info")

    def _get_ai_cache_path(self):
        from core.ai import DEFAULT_AI_CACHE_FILENAME

        return os.path.join(getattr(self, "base_dir", "."), DEFAULT_AI_CACHE_FILENAME)

    def refresh_ai_cache_stats_label(self):
        lbl = getattr(self, "lbl_ai_cache_stats", None)
        if lbl is None:
            return
        cache_path = self._get_ai_cache_path()
        count = 0
        total_bytes = 0
        if os.path.isfile(cache_path):
            from core.ai import AiCache

            try:
                with AiCache(cache_path) as cache:
                    st = cache.stats()
                count = int(st.get("count", 0))
                total_bytes = int(st.get("total_bytes", 0))
            except Exception as e:
                logger.debug("Не удалось прочитать статистику AI-кэша: %s", e)
        from core.fs_utils import format_bytes_human

        try:
            lbl.setText(tr("settings.ai_cache_stats", count=count, size=format_bytes_human(total_bytes)))
        except RuntimeError:
            pass

    def refresh_ai_status_badges(self):
        from core.ai import get_all_ai_statuses
        from core.i18n import LOCALE

        statuses = get_all_ai_statuses(self.app_settings, lang=LOCALE.lang_code or "ru")
        mapping = (
            ("lbl_ai_llm_status", "llm"),
            ("lbl_ai_image_status", "image"),
            ("lbl_ai_tts_status", "tts"),
        )
        for attr, svc in mapping:
            lbl = getattr(self, attr, None)
            if lbl is None:
                continue
            st = statuses[svc]
            if st.ready:
                text = tr("settings.ai_badge_ready")
            elif not st.enabled:
                text = tr("settings.ai_badge_off")
            else:
                text = tr("settings.ai_badge_not_configured")
            try:
                lbl.setText(text)
                lbl.setToolTip(st.message)
            except RuntimeError:
                pass

    def on_ai_setting_changed(self, key, val):
        from core.ai import DEFAULT_IMAGE_URLS, DEFAULT_LLM_URLS, DEFAULT_TTS_MODELS, DEFAULT_TTS_URLS

        allowed = {
            "ai_enabled",
            "ai_allow_local_endpoints",
            "ai_llm_enabled",
            "ai_llm_provider",
            "ai_llm_base_url",
            "ai_llm_model",
            "ai_llm_api_key",
            "ai_llm_timeout_sec",
            "ai_llm_num_ctx",
            "ai_image_enabled",
            "ai_image_provider",
            "ai_image_base_url",
            "ai_image_model",
            "ai_image_api_key",
            "ai_tts_enabled",
            "ai_tts_engine",
            "ai_tts_base_url",
            "ai_tts_voice",
            "ai_tts_model",
            "ai_tts_speed",
            "ai_tts_bitrate",
            "ai_tts_normalize_ru",
            "ai_tts_ruaccent",
            "ai_tts_loudnorm",
            "ai_tts_voice_profile",
            "ai_tts_instruct",
            "ai_tts_exaggeration",
            "ai_tts_cfg_weight",
            "ai_tts_resume_enabled",
            "ai_tts_mode",
            "ai_tts_role_male_voice",
            "ai_tts_role_female_voice",
            "ai_tts_role_male_profile",
            "ai_tts_role_female_profile",
        }
        if key not in allowed:
            return

        secret_keys = ("ai_llm_api_key", "ai_image_api_key")
        clean = str(val or "") if key in secret_keys else str(val or "").strip()

        if key == "ai_llm_provider":
            prev_url = str(self.app_settings.get("ai_llm_base_url") or "").strip()
            new_default = DEFAULT_LLM_URLS.get(clean, "")
            self.app_settings[key] = clean
            if not prev_url or prev_url in DEFAULT_LLM_URLS.values():
                self.app_settings["ai_llm_base_url"] = new_default
                if hasattr(self, "ai_llm_url_edit"):
                    self.ai_llm_url_edit.blockSignals(True)
                    self.ai_llm_url_edit.setText(new_default)
                    self.ai_llm_url_edit.setPlaceholderText(new_default or "https://...")
                    self.ai_llm_url_edit.blockSignals(False)
            self.save_app_settings()
            self.refresh_settings_visibility()
            self.refresh_ai_ollama_controls()
            self.refresh_ai_status_badges()
            return

        if key == "ai_image_provider":
            prev_url = str(self.app_settings.get("ai_image_base_url") or "").strip()
            new_default = DEFAULT_IMAGE_URLS.get(clean, "")
            self.app_settings[key] = clean
            if not prev_url or prev_url in DEFAULT_IMAGE_URLS.values():
                self.app_settings["ai_image_base_url"] = new_default
                if hasattr(self, "ai_image_url_edit"):
                    self.ai_image_url_edit.blockSignals(True)
                    self.ai_image_url_edit.setText(new_default)
                    self.ai_image_url_edit.setPlaceholderText(new_default or "https://...")
                    self.ai_image_url_edit.blockSignals(False)
            self.save_app_settings()
            self.refresh_settings_visibility()
            self.refresh_ai_status_badges()
            return

        if key == "ai_tts_engine":
            prev_url = str(self.app_settings.get("ai_tts_base_url") or "").strip()
            new_default = DEFAULT_TTS_URLS.get(clean, "")
            self.app_settings[key] = clean
            if new_default and (not prev_url or prev_url in DEFAULT_TTS_URLS.values()):
                self.app_settings["ai_tts_base_url"] = new_default
                if hasattr(self, "ai_tts_url_edit"):
                    self.ai_tts_url_edit.blockSignals(True)
                    self.ai_tts_url_edit.setText(new_default)
                    self.ai_tts_url_edit.setPlaceholderText(new_default)
                    self.ai_tts_url_edit.blockSignals(False)
            if hasattr(self, "ai_tts_model_edit"):
                def_model = DEFAULT_TTS_MODELS.get(clean, "")
                self.ai_tts_model_edit.setPlaceholderText(def_model or tr("settings.ph_ai_tts_model"))
            self.save_app_settings()
            self.refresh_settings_visibility()
            self.refresh_ai_ollama_controls()
            self.refresh_ai_status_badges()
            return

        self.app_settings[key] = clean
        if key in (
            "ai_enabled",
            "ai_allow_local_endpoints",
            "ai_llm_enabled",
            "ai_image_enabled",
            "ai_tts_enabled",
            "ai_llm_num_ctx",
            "ai_tts_normalize_ru",
            "ai_tts_ruaccent",
            "ai_tts_loudnorm",
            "ai_tts_resume_enabled",
            "ai_tts_mode",
        ):
            self.save_app_settings()
            self.refresh_settings_visibility()
        else:
            self._schedule_settings_save(update_fbc_config=False)
        self.refresh_ai_status_badges()

    def open_ai_tts_setup_clicked(self):
        from PyQt6.QtWidgets import QDialog

        from core.ai.tts_installer import get_piper_voices_dir
        from ui.dialogs import TtsSetupDialog

        piper_dir = get_piper_voices_dir(getattr(self, "base_dir", "."))
        cur_eng = str(self.app_settings.get("ai_tts_engine") or "kokoro").strip().lower()
        initial_tab = 0 if cur_eng == "piper" else 1
        dlg = TtsSetupDialog(self, piper_dir, initial_tab=initial_tab)
        try:
            if dlg.exec() == QDialog.DialogCode.Accepted:
                patch = dlg.applied_settings()
                if not patch:
                    return
                for key, val in patch.items():
                    self.app_settings[key] = str(val or "").strip()
                eng = self.app_settings.get("ai_tts_engine", "kokoro")
                if hasattr(self, "ai_tts_engine_combo"):
                    idx = self.ai_tts_engine_combo.findData(eng)
                    if idx >= 0:
                        self.ai_tts_engine_combo.blockSignals(True)
                        self.ai_tts_engine_combo.setCurrentIndex(idx)
                        self.ai_tts_engine_combo.blockSignals(False)
                for attr, key in (
                    ("ai_tts_url_edit", "ai_tts_base_url"),
                    ("ai_tts_model_edit", "ai_tts_model"),
                    ("ai_tts_voice_edit", "ai_tts_voice"),
                ):
                    if key in patch and hasattr(self, attr):
                        ed = getattr(self, attr)
                        ed.blockSignals(True)
                        ed.setText(str(self.app_settings.get(key) or ""))
                        ed.blockSignals(False)
                self.save_app_settings()
                self.refresh_settings_visibility()
                self.refresh_ai_status_badges()
        finally:
            dlg.deleteLater()

    def manage_ai_tts_voice_profiles_clicked(self):
        from PyQt6.QtWidgets import QDialog

        from core.ai.tts_voices import get_voice_profiles_dir
        from ui.dialogs import VoiceProfilesDialog

        voices_dir = get_voice_profiles_dir(getattr(self, "base_dir", "."))
        cur_slug = str(self.app_settings.get("ai_tts_voice_profile") or "").strip()
        dlg = VoiceProfilesDialog(
            self,
            voices_dir,
            app_settings=self.app_settings,
            selected_slug=cur_slug,
        )
        try:
            if dlg.exec() == QDialog.DialogCode.Accepted:
                slug = dlg.selected_profile_slug()
                self.app_settings["ai_tts_voice_profile"] = slug
                if hasattr(self, "lbl_ai_tts_voice_profile"):
                    self.lbl_ai_tts_voice_profile.setText(
                        tr("settings.ai_tts_profile_active", slug=slug)
                        if slug
                        else tr("settings.ai_tts_profile_none")
                    )
                self.save_app_settings()
        finally:
            dlg.deleteLater()

    def fetch_ai_tts_voices_clicked(self):
        if getattr(self, "_ai_voices_worker", None) is not None and self._ai_voices_worker.isRunning():
            return
        from core.ai import fetch_tts_voices

        cfg_snapshot = dict(self.app_settings)
        btn = getattr(self, "btn_ai_tts_fetch_voices", None)
        if btn is not None:
            btn.setEnabled(False)
            btn.setText(tr("settings.btn_ai_tts_fetching"))

        worker = BackgroundTaskWorker(lambda: fetch_tts_voices(cfg_snapshot), parent=self)
        self._ai_voices_worker = worker

        def _on_done(res, err, w=worker, b=btn):
            if getattr(self, "_ai_voices_worker", None) is w:
                self._ai_voices_worker = None
            if getattr(self, "_closing", False):
                return
            if b is not None:
                try:
                    b.setEnabled(True)
                    b.setText(tr("settings.btn_ai_tts_fetch_voices"))
                except RuntimeError:
                    pass
            if err is not None:
                show_themed_message(
                    self,
                    tr("settings.dlg_ai_tts_voices_title"),
                    tr("settings.msg_ai_tts_voices_empty", note=str(err)),
                    "warning",
                )
                return
            voices, note = res
            if not voices:
                show_themed_message(
                    self,
                    tr("settings.dlg_ai_tts_voices_title"),
                    tr("settings.msg_ai_tts_voices_empty", note=note),
                    "info",
                )
                return
            cur_voice = str(self.app_settings.get("ai_tts_voice") or "").strip()
            cur_idx = voices.index(cur_voice) if cur_voice in voices else 0
            chosen, ok = QInputDialog.getItem(
                self,
                tr("settings.dlg_ai_tts_voices_title"),
                tr("settings.dlg_ai_tts_voices_prompt", note=note),
                voices,
                cur_idx,
                False,
            )
            if ok and chosen:
                self.app_settings["ai_tts_voice"] = chosen
                if hasattr(self, "ai_tts_voice_edit"):
                    self.ai_tts_voice_edit.blockSignals(True)
                    self.ai_tts_voice_edit.setText(chosen)
                    self.ai_tts_voice_edit.blockSignals(False)
                self.save_app_settings()

        worker.finished_task.connect(_on_done)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def _run_ai_connection_test(self, fn, btn_attr):
        if getattr(self, "_ai_test_worker", None) is not None and self._ai_test_worker.isRunning():
            return
        cfg_snapshot = dict(self.app_settings)
        btn = getattr(self, btn_attr, None)
        if btn is not None:
            btn.setEnabled(False)
            btn.setText(tr("settings.btn_ai_testing"))

        worker = BackgroundTaskWorker(lambda: fn(cfg_snapshot), parent=self)
        self._ai_test_worker = worker

        def _on_done(res, err, w=worker, b=btn):
            if getattr(self, "_ai_test_worker", None) is w:
                self._ai_test_worker = None
            if getattr(self, "_closing", False):
                return
            if b is not None:
                try:
                    b.setEnabled(True)
                    b.setText(tr("settings.btn_ai_test"))
                except RuntimeError:
                    pass
            if err is not None:
                show_themed_message(self, tr("settings.ai_test_title"), tr("settings.msg_ai_test_err", e=err), "error")
                return
            ok, details = res
            if ok:
                show_themed_message(
                    self, tr("settings.ai_test_title"), tr("settings.msg_ai_test_ok", details=details), "info"
                )
            else:
                show_themed_message(
                    self, tr("settings.ai_test_title"), tr("settings.msg_ai_test_err", e=details), "error"
                )

        worker.finished_task.connect(_on_done)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def test_ai_llm_connection_clicked(self):
        from core.ai import test_llm_connection

        self._run_ai_connection_test(test_llm_connection, "btn_ai_test_llm")

    def test_ai_image_connection_clicked(self):
        from core.ai import test_image_connection

        self._run_ai_connection_test(test_image_connection, "btn_ai_test_image")

    def refresh_ai_ollama_controls(self):
        llm_is_ollama = str(self.app_settings.get("ai_llm_provider", "ollama") or "ollama").strip().lower() == "ollama"
        tts_is_ollama = str(self.app_settings.get("ai_tts_engine", "kokoro") or "kokoro").strip().lower() == "ollama_tts"
        for attr, visible in (
            ("btn_ai_llm_fetch_models", llm_is_ollama),
            ("btn_ai_llm_pull_model", llm_is_ollama),
            ("btn_ai_tts_fetch_models", tts_is_ollama),
            ("btn_ai_tts_pull_model", tts_is_ollama),
        ):
            w = getattr(self, attr, None)
            if w is not None:
                try:
                    w.setVisible(visible)
                except RuntimeError:
                    pass

    def _fetch_ollama_models_into(self, *, mode: str):
        if getattr(self, "_ai_ollama_models_worker", None) is not None and self._ai_ollama_models_worker.isRunning():
            return
        from core.ai import DEFAULT_LLM_URLS, DEFAULT_TTS_URLS, fetch_ollama_models

        is_tts = mode == "tts"
        cfg_snapshot = dict(self.app_settings)
        base_url = (
            str(cfg_snapshot.get("ai_tts_base_url") or DEFAULT_TTS_URLS["ollama_tts"]).strip()
            if is_tts
            else str(cfg_snapshot.get("ai_llm_base_url") or DEFAULT_LLM_URLS["ollama"]).strip()
        )
        btn_attr = "btn_ai_tts_fetch_models" if is_tts else "btn_ai_llm_fetch_models"
        edit_attr = "ai_tts_model_edit" if is_tts else "ai_llm_model_edit"
        setting_key = "ai_tts_model" if is_tts else "ai_llm_model"
        btn = getattr(self, btn_attr, None)
        if btn is not None:
            btn.setEnabled(False)
            btn.setText(tr("settings.btn_ai_tts_fetching"))

        worker = BackgroundTaskWorker(
            lambda: fetch_ollama_models(cfg_snapshot, base_url=base_url, speech_only=is_tts),
            parent=self,
        )
        self._ai_ollama_models_worker = worker

        def _on_done(res, err, w=worker, b=btn):
            if getattr(self, "_ai_ollama_models_worker", None) is w:
                self._ai_ollama_models_worker = None
            if getattr(self, "_closing", False):
                return
            if b is not None:
                try:
                    b.setEnabled(True)
                    b.setText(tr("settings.btn_ollama_models"))
                except RuntimeError:
                    pass
            if err is not None:
                show_themed_message(
                    self,
                    tr("settings.dlg_ollama_models_title"),
                    tr("settings.msg_ollama_models_err", e=str(err)),
                    "warning",
                )
                return
            models, note = res
            if not models:
                msg_key = "settings.msg_ollama_models_empty_tts" if is_tts else "settings.msg_ollama_models_empty_llm"
                show_themed_message(
                    self,
                    tr("settings.dlg_ollama_models_title"),
                    tr(msg_key, note=note),
                    "info",
                )
                return
            cur_model = str(self.app_settings.get(setting_key) or "").strip()
            cur_idx = models.index(cur_model) if cur_model in models else 0
            chosen, ok = QInputDialog.getItem(
                self,
                tr("settings.dlg_ollama_models_title"),
                tr("settings.dlg_ollama_models_prompt", note=note),
                models,
                cur_idx,
                False,
            )
            if ok and chosen:
                self.app_settings[setting_key] = chosen
                ed = getattr(self, edit_attr, None)
                if ed is not None:
                    ed.blockSignals(True)
                    ed.setText(chosen)
                    ed.blockSignals(False)
                self.save_app_settings()
                self.refresh_ai_status_badges()

        worker.finished_task.connect(_on_done)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def _pull_ollama_model_into(self, *, mode: str):
        from PyQt6.QtWidgets import QDialog

        from core.ai import DEFAULT_LLM_URLS, DEFAULT_TTS_URLS
        from ui.dialogs import OllamaPullDialog

        is_tts = mode == "tts"
        base_url = (
            str(self.app_settings.get("ai_tts_base_url") or DEFAULT_TTS_URLS["ollama_tts"]).strip()
            if is_tts
            else str(self.app_settings.get("ai_llm_base_url") or DEFAULT_LLM_URLS["ollama"]).strip()
        )
        setting_key = "ai_tts_model" if is_tts else "ai_llm_model"
        edit_attr = "ai_tts_model_edit" if is_tts else "ai_llm_model_edit"
        initial_model = str(self.app_settings.get(setting_key) or "").strip()
        dlg = OllamaPullDialog(
            self,
            self.app_settings,
            mode=mode,
            base_url=base_url,
            initial_model=initial_model,
        )
        try:
            if dlg.exec() == QDialog.DialogCode.Accepted:
                pulled = dlg.pulled_model()
                if pulled:
                    self.app_settings[setting_key] = pulled
                    ed = getattr(self, edit_attr, None)
                    if ed is not None:
                        ed.blockSignals(True)
                        ed.setText(pulled)
                        ed.blockSignals(False)
                    self.save_app_settings()
                    self.refresh_ai_status_badges()
        finally:
            dlg.deleteLater()

    def fetch_ai_llm_ollama_models_clicked(self):
        self._fetch_ollama_models_into(mode="llm")

    def pull_ai_llm_ollama_model_clicked(self):
        self._pull_ollama_model_into(mode="llm")

    def fetch_ai_tts_ollama_models_clicked(self):
        self._fetch_ollama_models_into(mode="tts")

    def pull_ai_tts_ollama_model_clicked(self):
        self._pull_ollama_model_into(mode="tts")

    def test_ai_tts_connection_clicked(self):
        from core.ai import test_tts_connection

        self._run_ai_connection_test(test_tts_connection, "btn_ai_test_tts")

    def clear_ai_cache_clicked(self):
        cache_path = self._get_ai_cache_path()
        removed = 0
        if os.path.isfile(cache_path):
            from core.ai import AiCache

            try:
                with AiCache(cache_path) as cache:
                    removed = cache.clear()
            except Exception as e:
                logger.warning("Ошибка очистки AI-кэша: %s", e)
        self.refresh_ai_cache_stats_label()
        show_themed_message(self, tr("common.info"), tr("settings.msg_ai_cache_cleared", count=removed), "info")
