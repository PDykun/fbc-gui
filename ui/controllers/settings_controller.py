"""Фасад контроллера настроек приложения, профилей устройств, доставки и ИИ."""

from __future__ import annotations

import os

from PyQt6.QtCore import QUrl
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import QFileDialog, QInputDialog  # noqa: F401 — точки патчинга тестов

from core.app_identity import APP_NAME
from core.config import get_default_library_output_dir
from core.config import load_app_settings as load_settings_file
from core.config import save_app_settings as save_settings_file
from core.config import sync_settings_from_fbc_config as sync_fbc_config
from core.config import update_fbc_config_file as write_fbc_config
from core.device_sync import check_directory_access  # noqa: F401 — точка патчинга tests/test_mtp_browser.py
from core.i18n import tr
from core.logger import get_log_file_path, get_logger, set_debug_logging
from core.migration_meta import write_migration_meta
from core.settings_services import (
    apply_device_profile_to_settings,
    resolve_color_profile_grayscale_sync,
    should_reset_device_profile_on_format_change,
)
from core.workers import (  # noqa: F401 — точки патчинга тестов
    BackgroundTaskWorker,
    DeviceSyncWorker,
    TestEmailWorker,
)
from ui.controllers.ai_settings_controller import AiSettingsControllerMixin
from ui.controllers.delivery_settings_controller import DeliverySettingsControllerMixin
from ui.dialogs import (  # noqa: F401 — точки патчинга тестов
    ConversionProgressDialog,
    show_themed_confirm,
    show_themed_message,
)

logger = get_logger("app")


class SettingsController(DeliverySettingsControllerMixin, AiSettingsControllerMixin):
    """Тонкий фасад настроек приложения, профилей устройств, доставки (SMTP/ридеры/OPDS) и ИИ."""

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

    def on_comic_setting_changed(self, key, val):
        if key not in (
            "comic_fit_screen",
            "comic_crop_margins",
            "comic_manga_rtl",
            "comic_spread_mode",
            "comic_webtoon_mode",
            "comic_kaleido_anti_moire",
            "pdf_import_mode",
        ):
            return
        self._set_setting(key, str(val or ""), update_fbc=False)

    def on_grayscale_changed(self, idx=None):
        self._set_setting("grayscale", self._get_combo_data(self.grayscale_cb, "none"), refresh_preview=True)
        if hasattr(self, "sync_style_color_palettes"):
            self.sync_style_color_palettes()

    def on_image_color_profile_changed(self, idx=None):
        self.app_settings.pop("image_color_profile_custom", None)
        profile_id = self._get_combo_data(self.image_color_profile_cb, "none")
        new_gray = resolve_color_profile_grayscale_sync(
            profile_id,
            self.app_settings.get("grayscale", "none"),
        )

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
        if getattr(self, "base_dir", ""):
            write_migration_meta(
                base_dir=self.base_dir,
                app_version=getattr(self, "app_version", ""),
                app_settings=self.app_settings,
                fbc_config_path=getattr(self, "fbc_config_path", ""),
                css_path=getattr(self, "css_path", ""),
                fonts_dir=getattr(self, "fonts_dir", ""),
                settings_path=getattr(self, "settings_path", ""),
                presets_dir=getattr(self, "presets_dir", ""),
                fbc_cmd=getattr(self, "fbc_cmd", ""),
            )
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
        if not getattr(self, "_applying_device_profile", False) and should_reset_device_profile_on_format_change(
            self.app_settings, fmt_val
        ):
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
        applied = apply_device_profile_to_settings(self.app_settings, profile_key)
        self._set_device_profile_combo(applied.profile_key)
        preset = applied.preset
        if not preset:
            self.save_app_settings()
            self.update_header_status()
            return

        self._applying_device_profile = True
        try:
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

            sync_mode = preset.get("device_sync_mode")
            if sync_mode:
                if hasattr(self, "device_sync_mode_combo"):
                    idx = self.device_sync_mode_combo.findData(sync_mode)
                    if idx >= 0:
                        self.device_sync_mode_combo.blockSignals(True)
                        self.device_sync_mode_combo.setCurrentIndex(idx)
                        self.device_sync_mode_combo.blockSignals(False)
                if hasattr(self, "btn_choose_sync_target"):
                    self.btn_choose_sync_target.setEnabled(sync_mode == "folder")
                    self.btn_choose_sync_target.setToolTip(
                        tr("settings.dlg_choose_sync_dir")
                        if sync_mode == "folder"
                        else tr("settings.tip_choose_sync_dir_mtp")
                    )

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
            logger.info("Применён профиль устройства: %s", applied.profile_key)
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
        mode = mode_val if mode_val in ("default", "custom", "keep") else "default"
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
            self.app_settings.get("custom_output_dir", os.path.expanduser("~")),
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

    def is_debug_logging_enabled(self):
        return str(self.app_settings.get("debug_logging", "false")).strip().lower() == "true"

    def on_debug_logging_toggled(self, checked):
        enabled = bool(checked)
        self.app_settings["debug_logging"] = "true" if enabled else "false"
        self.save_app_settings()
        app_info = None
        if enabled:
            app_info = {
                "App": f"{getattr(self, 'app_name', APP_NAME)} v{getattr(self, 'app_version', '')} (build {getattr(self, 'build_number', '')})",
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
