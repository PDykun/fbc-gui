"""Профили устройств, шаблоны путей и значения настроек приложения по умолчанию."""

import os

from core.fb2_processor import (
    DEFAULT_FILENAME_TOKENS,
    DEFAULT_LIBRARY_METADATA_POLICY,
    DEFAULT_OUTPUT_FORMAT,
    DEFAULT_TITLE_TOKENS,
    build_fbc_output_name_template,
)
from core.metadata_lookup import DEFAULT_ENABLED_PROVIDERS
from core.vignettes import VIGNETTE_PACK_NONE, get_pack_slot_mapping

LEGACY_DEFAULT_ONLINE_PATH_TEMPLATE = "{author}/{series}/{serno} - {title}"
DEFAULT_ONLINE_PATH_TEMPLATE = "{author_last} {author_first} {author_middle}/{series}/{serno} - {title}"

DEFAULT_OUTPUT_NAME_TEMPLATE = build_fbc_output_name_template(DEFAULT_FILENAME_TOKENS)

DEFAULT_TITLE_META_TEMPLATE = build_fbc_output_name_template(
    DEFAULT_FILENAME_TOKENS,
    for_metadata_title=True,
)

LEGACY_THEME_MAP = {
    "Tuck Midnight": "Golden",
    "Midnight": "Golden",
    "Light": "Golden",
    "macOS Light": "Golden",
    "macOS Dark": "Golden",
    "Nordic Slate": "Modern",
    "Авто": "Auto",
}

UI_MODE_BASIC = "basic"
UI_MODE_STUDIO = "studio"
UI_MODES = (UI_MODE_BASIC, UI_MODE_STUDIO)


def normalize_ui_mode(value, default: str = UI_MODE_STUDIO) -> str:
    raw = str(value or "").strip().lower()
    if raw in UI_MODES:
        return raw
    return default if default in UI_MODES else UI_MODE_STUDIO


def is_basic_ui_mode(app_settings) -> bool:
    if not isinstance(app_settings, dict):
        return False
    return normalize_ui_mode(app_settings.get("ui_mode"), default=UI_MODE_STUDIO) == UI_MODE_BASIC


DEVICE_PROFILES = {
    "kindle": {
        "output_format": "kfx",
        "device_sync_mode": "mtp",
        "screen_width": "1264",
        "screen_height": "1680",
        "screen_dpi": "300",
        "footnotes_mode": "float",
        "remove_transparency": "false",
        "rasterize_svg": "false",
        "kfx_compression": "none",
        "grayscale": "luma",
        "image_color_profile": "eink_bw",
    },
    "kindle_scribe_2024": {
        "output_format": "kfx",
        "device_sync_mode": "mtp",
        "screen_width": "1860",
        "screen_height": "2480",
        "screen_dpi": "300",
        "footnotes_mode": "float",
        "remove_transparency": "false",
        "rasterize_svg": "false",
        "kfx_compression": "none",
        "grayscale": "luma",
        "image_color_profile": "eink_bw",
        "fit_to_screen": "true",
        "cover_resize": "keepAR",
        "optimize_images": "true",
        "jpeg_quality_level": "95",
    },
    "kindle_scribe_2025": {
        "output_format": "kfx",
        "device_sync_mode": "mtp",
        "screen_width": "1980",
        "screen_height": "2640",
        "screen_dpi": "300",
        "footnotes_mode": "float",
        "remove_transparency": "false",
        "rasterize_svg": "false",
        "kfx_compression": "none",
        "grayscale": "luma",
        "image_color_profile": "eink_bw",
        "fit_to_screen": "true",
        "cover_resize": "keepAR",
        "optimize_images": "true",
        "jpeg_quality_level": "95",
    },
    "kindle_scribe_colorsoft": {
        "output_format": "kfx",
        "device_sync_mode": "mtp",
        "screen_width": "1980",
        "screen_height": "2640",
        "screen_dpi": "300",
        "footnotes_mode": "float",
        "remove_transparency": "false",
        "rasterize_svg": "false",
        "kfx_compression": "none",
        "grayscale": "none",
        "image_color_profile": "eink_kaleido3",
        "fit_to_screen": "true",
        "cover_resize": "keepAR",
        "optimize_images": "true",
        "jpeg_quality_level": "95",
    },
    "kobo": {
        "output_format": "kepub3",
        "device_sync_mode": "usb",
        "screen_width": "1264",
        "screen_height": "1680",
        "screen_dpi": "300",
        "footnotes_mode": "float",
        "grayscale": "none",
        "image_color_profile": "eink_kaleido3",
        "fit_to_screen": "true",
        "cover_resize": "keepAR",
        "optimize_images": "true",
        "jpeg_quality_level": "95",
    },
    "pocketbook": {
        "output_format": "epub3",
        "device_sync_mode": "usb",
        "screen_width": "1404",
        "screen_height": "1872",
        "screen_dpi": "300",
        "footnotes_mode": "float",
        "grayscale": "luma",
        "image_color_profile": "eink_bw",
        "fit_to_screen": "true",
        "cover_resize": "keepAR",
        "optimize_images": "true",
        "jpeg_quality_level": "95",
    },
    "onyx_boox": {
        "output_format": "epub3",
        "device_sync_mode": "mtp",
        "screen_width": "1860",
        "screen_height": "2480",
        "screen_dpi": "300",
        "footnotes_mode": "float",
        "grayscale": "luma",
        "image_color_profile": "eink_bw",
        "fit_to_screen": "true",
        "cover_resize": "keepAR",
        "optimize_images": "true",
        "jpeg_quality_level": "95",
    },
    "remarkable": {
        "output_format": "pdf",
        "device_sync_mode": "remarkable",
        "screen_width": "1620",
        "screen_height": "2160",
        "screen_dpi": "229",
        "footnotes_mode": "floatRenumbered",
        "grayscale": "none",
        "image_color_profile": "eink_gallery3",
        "rasterize_svg": "false",
        "fit_to_screen": "true",
        "cover_resize": "keepAR",
        "optimize_images": "true",
        "jpeg_quality_level": "95",
    },
    "pdf": {
        "output_format": "pdf",
        "device_sync_mode": "folder",
        "screen_width": "1748",
        "screen_height": "2480",
        "screen_dpi": "300",
        "footnotes_mode": "floatRenumbered",
        "grayscale": "none",
        "image_color_profile": "none",
    },
}


def get_default_library_output_dir():
    """Возвращает папку вывода по умолчанию для книг из Библиотеки (Загрузки или домашняя папка)."""
    downloads = os.path.join(os.path.expanduser("~"), "Downloads")
    if os.path.isdir(downloads):
        return downloads
    return os.path.expanduser("~")


def is_library_book_item(data, app_settings=None):
    """Определяет, относится ли книга к подключённой Библиотеке INPX/FLibrary (по флагу или пути)."""
    if not isinstance(data, dict):
        return False
    if data.get("from_library"):
        return True
    book_path = str(data.get("path") or "").strip()
    if not book_path or not isinstance(app_settings, dict):
        return False

    candidate_inpx_paths: list[str] = []
    legacy_inpx = str(app_settings.get("library_inpx_path", "")).strip()
    if legacy_inpx:
        candidate_inpx_paths.append(legacy_inpx)
    raw_sources = app_settings.get("online_libraries")
    if isinstance(raw_sources, list):
        for item in raw_sources:
            if isinstance(item, dict) and str(item.get("provider_type") or "").strip().lower() in ("inpx", "inpx_7z"):
                cdir = str(item.get("custom_dir") or "").strip()
                if cdir:
                    candidate_inpx_paths.append(cdir)

    if not candidate_inpx_paths:
        return False
    try:
        book_real = os.path.realpath(book_path)
    except OSError:
        return False
    for inpx_path in candidate_inpx_paths:
        lib_dir = os.path.dirname(os.path.abspath(inpx_path))
        if not lib_dir:
            continue
        try:
            lib_real = os.path.realpath(lib_dir)
            if os.path.commonpath([lib_real, book_real]) == lib_real:
                return True
        except (ValueError, OSError):
            continue
    return False


def resolve_book_output_dir(data, save_mode, custom_dir, app_settings=None, library_temp_dir="", temp_for_all=False):
    """
    Определяет папку сохранения готовой книги:
    - при temp_for_all=True и заданном library_temp_dir — временный каталог для всех книг (удаляется после отправки);
    - для книг из Библиотеки при отправке «На ридер» — временный каталог library_temp_dir (удаляется после отправки);
    - для книг из Библиотеки при обычной конвертации — library_output_dir (по умолчанию Загрузки), никогда не папка библиотеки;
    - для обычных книг с диска — custom_dir при save_mode=='custom' или папка исходного файла.
    """
    if temp_for_all and library_temp_dir:
        return library_temp_dir
    if is_library_book_item(data, app_settings):
        if library_temp_dir:
            return library_temp_dir
        lib_out = str((app_settings or {}).get("library_output_dir", "")).strip()
        return lib_out if lib_out else get_default_library_output_dir()
    if save_mode == "custom" and custom_dir and os.path.isdir(custom_dir):
        return custom_dir
    return os.path.dirname(os.path.abspath(data["path"]))


def get_default_app_settings():
    return {
        "theme": "Modern",
        "theme_family": "Modern",
        "theme_mode": "auto",
        "language": "",
        "ui_mode": UI_MODE_STUDIO,
        "onboarding_completed": "false",
        "active_user_preset": "",
        "device_preset_bindings": {},
        "device_profile": "custom",
        "output_format": DEFAULT_OUTPUT_FORMAT,
        "screen_width": "1264",
        "screen_height": "1680",
        "screen_dpi": "300",
        "footnotes_mode": "float",
        "insert_soft_hyphen": "false",
        "file_name_transliterate": "false",
        "meta_transliterate": "false",
        "dropcaps_enable": "true",
        "vignettes_enabled": "false",
        "vignettes_pack": VIGNETTE_PACK_NONE,
        "vignettes_slots": get_pack_slot_mapping(VIGNETTE_PACK_NONE),
        "text_transform_speech": "false",
        "text_transform_dashes": "false",
        "text_transform_dialogue": "false",
        "annotation_enable": "true",
        "annotation_in_toc": "false",
        "toc_type": "normal",
        "toc_page_placement": "after",
        "toc_include_untitled": "false",
        "page_map_enable": "true",
        "page_map_size": "2300",
        "page_map_adobe_de": "false",
        "fix_zip": "false",
        "open_from_cover": "true",
        "cover_generate": "false",
        "no_cover": "false",
        "skip_existing": "false",
        "converter_hidden_columns": [],
        "window_geometry": "",
        "converter_header_state": "",
        "library_main_splitter_state": "",
        "library_right_splitter_state": "",
        "styles_preview_splitter_state": "",
        "filename_mode": "default",
        "filename_tokens": [dict(t) for t in DEFAULT_FILENAME_TOKENS],
        "title_template_mode": "filename",
        "title_template_tokens": [dict(t) for t in DEFAULT_TITLE_TOKENS],
        "azw3_compression": "standard",
        "kfx_compression": "none",
        "azw3_apnx": "none",
        "markdown_images": "placeholder",
        "convert_workers": "auto",
        "save_mode": "source",
        "custom_output_dir": os.path.expanduser("~"),
        "raster_format": "auto",
        "rasterize_svg": "false",
        "remove_transparency": "false",
        "image_scale_factor": "1.0",
        "optimize_images": "true",
        "jpeg_quality_level": "95",
        "baseline_jpeg": "false",
        "fit_to_screen": "false",
        "grayscale": "none",
        "image_color_profile": "none",
        "comic_fit_screen": "true",
        "comic_crop_margins": "false",
        "comic_manga_rtl": "auto",
        "comic_spread_mode": "off",
        "comic_webtoon_mode": "off",
        "comic_kaleido_anti_moire": "auto",
        "pdf_import_mode": "auto",
        "preview_simulate_eink": "true",
        "cover_resize": "keepAR",
        "email_auto_send": "false",
        "smtp_host": "",
        "smtp_port": "465",
        "smtp_security": "ssl",
        "smtp_user": "",
        "smtp_password": "",
        "email_from": "",
        "email_to": "",
        "device_sync_mode": "mtp",
        "device_sync_target": "documents/books",
        "device_sync_delete_after_send": "false",
        "kobo_db_sync_enabled": "true",
        "kobo_shelf_mode": "series",
        "kobo_write_series_first_plug": "true",
        "remarkable_transport": "usb_web",
        "remarkable_host": "10.11.99.1",
        "remarkable_ssh_user": "root",
        "remarkable_ssh_port": "22",
        "remarkable_ssh_key": "",
        "remarkable_auto_restart_xochitl": "false",
        "remarkable_cloud_url": "",
        "remarkable_cloud_sync_url": "",
        "remarkable_cloud_token": "",
        "remarkable_target_folder_id": "",
        "remarkable_target_folder_path": "",
        "webdav_url": "",
        "webdav_username": "",
        "webdav_password": "",
        "webdav_remote_dir": "",
        "sftp_host": "",
        "sftp_port": "22",
        "sftp_username": "",
        "sftp_key_path": "",
        "sftp_remote_dir": "",
        "koreader_host": "",
        "koreader_port": "9090",
        "koreader_password": "",
        "koreader_remote_dir": "",
        "lan_server_port": "8787",
        "lan_server_auth_mode": "none",
        "lan_server_lan_only": "true",
        "lan_server_username": "fbc",
        "lan_server_password": "",
        "lan_server_opds_enabled": "true",
        "lan_server_background_mode": "false",
        "lan_server_autostart": "false",
        "reader_highlight_existing": "true",
        "metadata_providers": list(DEFAULT_ENABLED_PROVIDERS),
        "google_books_api_key": "",
        "opds_url": "",
        "opds_username": "",
        "opds_password": "",
        "comicvine_api_key": "",
        "metron_username": "",
        "metron_password": "",
        "tray_enabled": "false",
        "tray_minimize_on_close": "false",
        "tray_hide_dock_macos": "false",
        "autostart_enabled": "false",
        "watch_notifications_enabled": "true",
        "watch_folders": [],
        "library_enabled": "false",
        "library_inpx_path": "",
        "library_inpx_migrated": "false",
        "library_output_dir": get_default_library_output_dir(),
        "library_metadata_policy": DEFAULT_LIBRARY_METADATA_POLICY,
        "user_state_db_path": "",
        "highlights_export_dir": "",
        "online_libraries": [],
        "online_libraries_dir": "",
        "online_libraries_path_template": DEFAULT_ONLINE_PATH_TEMPLATE,
        "online_libraries_sidebar_collapsed": "false",
        "online_libraries_active_source": "",
        "ai_enabled": "false",
        "ai_allow_local_endpoints": "true",
        "ai_llm_enabled": "false",
        "ai_llm_provider": "ollama",
        "ai_llm_base_url": "http://localhost:11434",
        "ai_llm_model": "",
        "ai_llm_api_key": "",
        "ai_llm_timeout_sec": "60",
        "ai_llm_num_ctx": "auto",
        "ai_image_enabled": "false",
        "ai_image_provider": "comfyui",
        "ai_image_base_url": "http://localhost:8188",
        "ai_image_model": "",
        "ai_image_api_key": "",
        "ai_image_timeout_sec": "600",
        "ai_tts_enabled": "false",
        "ai_tts_engine": "kokoro",
        "ai_tts_base_url": "http://localhost:8880",
        "ai_tts_voice": "",
        "ai_tts_model": "",
        "ai_tts_speed": "1.0",
        "ai_tts_bitrate": "64k",
        "ai_tts_normalize_ru": "true",
        "ai_tts_ruaccent": "false",
        "ai_tts_loudnorm": "true",
        "ai_tts_voice_profile": "",
        "ai_tts_instruct": "",
        "ai_tts_exaggeration": "0.5",
        "ai_tts_cfg_weight": "0.5",
        "ai_tts_resume_enabled": "true",
        "ai_tts_mode": "standard",
        "ai_tts_role_male_voice": "",
        "ai_tts_role_female_voice": "",
        "ai_tts_role_male_profile": "",
        "ai_tts_role_female_profile": "",
        "debug_logging": "false",
        "last_update_check": 0,
    }
