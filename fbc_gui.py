"""Точка входа FBC GUI — тонкий координатор MainWindow и запуск приложения."""

import os
import sys

from PyQt6.QtCore import QTimer, pyqtSignal
from PyQt6.QtGui import QUndoStack
from PyQt6.QtWidgets import QApplication, QMainWindow

from core.config import cleanup_stale_temp_dirs, get_default_app_settings
from core.fb2_processor import collect_startup_paths
from core.i18n import LOCALE, init_locale
from core.logger import get_logger, init_logging, set_debug_logging
from core.migration_meta import write_migration_meta
from core.notifier import set_windows_app_user_model_id
from core.version import (
    __app_name__,
    __author__,
    __build__,
    __email__,
    __url__,
    __version__,
)
from core.workers import SingleInstanceManager
from ui.app_runtime import (
    THIRD_PARTY_NAME,
    THIRD_PARTY_URL,
    THIRD_PARTY_VERSION,
    FbcApplication,
    _read_startup_debug_flag,
    get_user_guide_url,
)
from ui.app_runtime import (
    setup_app_environment as _setup_app_environment,
)
from ui.controllers import (
    ConversionController,
    LanServerController,
    LibraryController,
    PresetsController,
    PreviewController,
    QueueController,
    ReaderController,
    SettingsController,
    TrayWatchController,
    UpdatesController,
)
from ui.dialogs import show_themed_message as show_themed_message
from ui.theme import apply_base_app_font, init_themes, install_rounded_popup_filter
from ui.window_lifecycle_mixin import MainWindowLifecycleMixin
from ui.window_shell_mixin import MainWindowShellMixin

APP_NAME = __app_name__
BUILD_NUMBER = __build__
APP_VERSION = __version__
APP_AUTHOR = __author__
APP_EMAIL = __email__
APP_URL = __url__

logger = get_logger("app")
_RUNTIME_INITIALIZED = False
LAST_MIGRATION_REPORT = None
BASE_DIR = FBC_CMD = FBC_DETECTED_VERSION = FBC_CONFIG = CSS_PATH = BUNDLED_CSS_PATH = ""
FONTS_DIR = ICONS_DIR = SETTINGS_PATH = LOCALES_DIR = BUNDLED_LOCALES_DIR = ""
THEMES_DIR = BUNDLED_THEMES_DIR = PRESETS_DIR = BUNDLED_PRESETS_DIR = LOG_PATH = ""


def setup_app_environment():
    """Настраивает пути к ресурсам, рабочей папке пользователя и ищет локальный fb2cng."""
    global LAST_MIGRATION_REPORT
    env_paths, migration_report = _setup_app_environment(
        root_dir=os.path.dirname(os.path.abspath(__file__)),
        build_number=BUILD_NUMBER,
    )
    LAST_MIGRATION_REPORT = migration_report
    return env_paths


def init_app_runtime():
    """Инициализирует рабочую среду, логирование, локали и темы один раз при запуске приложения."""
    global _RUNTIME_INITIALIZED, BASE_DIR, FBC_CMD, FBC_DETECTED_VERSION, FBC_CONFIG
    global CSS_PATH, BUNDLED_CSS_PATH, FONTS_DIR, ICONS_DIR, SETTINGS_PATH, LOCALES_DIR, BUNDLED_LOCALES_DIR
    global THEMES_DIR, BUNDLED_THEMES_DIR, PRESETS_DIR, BUNDLED_PRESETS_DIR, LOG_PATH
    if _RUNTIME_INITIALIZED:
        return
    (
        BASE_DIR,
        FBC_CMD,
        FBC_DETECTED_VERSION,
        FBC_CONFIG,
        CSS_PATH,
        BUNDLED_CSS_PATH,
        FONTS_DIR,
        ICONS_DIR,
        SETTINGS_PATH,
        LOCALES_DIR,
        BUNDLED_LOCALES_DIR,
        THEMES_DIR,
        BUNDLED_THEMES_DIR,
        PRESETS_DIR,
        BUNDLED_PRESETS_DIR,
    ) = setup_app_environment()
    startup_debug = _read_startup_debug_flag(SETTINGS_PATH)
    LOG_PATH = init_logging(BASE_DIR, debug=startup_debug)
    if startup_debug:
        set_debug_logging(
            True,
            app_info={
                "App": f"{APP_NAME} v{APP_VERSION} (build {BUILD_NUMBER})",
                "fb2cng": FBC_DETECTED_VERSION or THIRD_PARTY_VERSION,
                "base_dir": BASE_DIR,
            },
        )
    logger.info("%s v%s (build %s) started; base_dir=%s", APP_NAME, APP_VERSION, BUILD_NUMBER, BASE_DIR)
    cleaned_tmp = cleanup_stale_temp_dirs()
    if cleaned_tmp:
        logger.debug("Очищено устаревших временных каталогов: %d", cleaned_tmp)
    init_locale(LOCALES_DIR, BUNDLED_LOCALES_DIR)
    init_themes(THEMES_DIR, BUNDLED_THEMES_DIR)
    _RUNTIME_INITIALIZED = True


class MainWindow(
    MainWindowShellMixin,
    MainWindowLifecycleMixin,
    SettingsController,
    PresetsController,
    PreviewController,
    QueueController,
    LibraryController,
    ReaderController,
    ConversionController,
    LanServerController,
    TrayWatchController,
    UpdatesController,
    QMainWindow,
):
    """Главное окно FBC GUI — тонкий координатор страниц, тем, жизненного цикла и контроллеров."""

    queue_changed = pyqtSignal(int)
    settings_changed = pyqtSignal(str, object)
    reader_connected = pyqtSignal(list)

    def __init__(self):
        init_app_runtime()
        super().__init__()
        install_rounded_popup_filter(QApplication.instance())
        self.setWindowTitle(f"{APP_NAME} v{APP_VERSION}")
        self.setMinimumSize(1020, 680)
        self.resize(1380, 880)

        # Рабочие пути и метаданные, используемые контроллерами без связи с глобальными переменными
        self.base_dir = BASE_DIR
        self.fbc_config_path = FBC_CONFIG
        self.css_path = CSS_PATH
        self.bundled_css_path = BUNDLED_CSS_PATH
        self.fonts_dir = FONTS_DIR
        self.icons_dir = ICONS_DIR
        self.settings_path = SETTINGS_PATH
        self.presets_dir = PRESETS_DIR
        self.bundled_presets_dir = BUNDLED_PRESETS_DIR
        self.log_path = LOG_PATH
        self.app_name = APP_NAME
        self.app_version = APP_VERSION
        self.build_number = BUILD_NUMBER
        self.third_party_version = THIRD_PARTY_VERSION

        self.files_data = {}
        self._next_item_id = 0
        self._last_emitted_queue_count = None
        self.font_map = {}
        self._loading_css = False
        self._applying_theme = False
        self._update_worker = None
        self._update_dl_worker = None
        self._update_dl_dlg = None
        self._fbc_worker = None
        self._import_worker = None
        self._inpx_index_worker = None
        self._inpx_progress_dlg = None
        self._test_email_worker = None
        self._ai_test_worker = None
        self._convert_worker = None
        self._device_sync_worker = None
        self._bg_task_worker = None
        self._lan_server = None
        self._toast_widget = None
        self._drop_overlay = None
        self._closing = False
        self._pending_settings_save = False
        self._pending_fbc_config_save = False
        self._settings_save_timer = QTimer(self)
        self._settings_save_timer.setSingleShot(True)
        self._settings_save_timer.setInterval(400)
        self._settings_save_timer.timeout.connect(self._flush_pending_settings)
        self._fbc_setup_dlg = None
        self._device_sync_dlg = None
        self._fbc_ready_callback = None
        self.fbc_cmd = FBC_CMD
        self.fbc_version = FBC_DETECTED_VERSION or THIRD_PARTY_VERSION
        self._table_status_filter = "all"
        self.undo_stack = QUndoStack(self)
        self.undo_stack.canUndoChanged.connect(self._update_undo_redo_ui)
        self.undo_stack.canRedoChanged.connect(self._update_undo_redo_ui)
        self.undo_stack.undoTextChanged.connect(self._update_undo_redo_ui)
        self.undo_stack.redoTextChanged.connect(self._update_undo_redo_ui)

        self.app_settings = get_default_app_settings()
        self.load_app_settings()
        LOCALE.set_language(self.app_settings.get("language", ""))
        self.sync_settings_from_fbc_config()
        write_migration_meta(
            base_dir=self.base_dir,
            app_version=self.app_version,
            app_settings=self.app_settings,
            fbc_config_path=self.fbc_config_path,
            css_path=self.css_path,
            fonts_dir=self.fonts_dir,
            settings_path=self.settings_path,
            presets_dir=self.presets_dir,
            fbc_cmd=self.fbc_cmd,
        )

        self.setup_menubar()
        self.register_all_fonts()
        self.create_widgets()
        self._update_undo_redo_ui()

        if os.path.exists(self.css_path):
            self.load_and_parse_css_to_gui()
        else:
            self.save_visual_css(show_alert=False)

        self.apply_theme(self.app_settings["theme"])
        self._restore_window_geometry()

        # Подписка на смену системной темы ОС (для режима "Авто")
        app_inst = QApplication.instance()
        if app_inst and hasattr(app_inst.styleHints(), "colorSchemeChanged"):
            try:
                app_inst.styleHints().colorSchemeChanged.connect(self._on_system_appearance_changed)
            except Exception as e:
                logger.debug("Не удалось подписаться на смену системной темы ОС: %s", e)

        self.setAcceptDrops(True)
        self._setup_shortcuts()
        self.refresh_preview()
        self.init_tray_and_watch()
        if hasattr(self, "init_lan_server_autostart"):
            self.init_lan_server_autostart()
        self.init_reader_monitor()
        self._startup_fbc_timer = QTimer(self)
        self._startup_fbc_timer.setSingleShot(True)
        self._startup_fbc_timer.setInterval(150)
        self._startup_fbc_timer.timeout.connect(self._ensure_fbc_on_startup)
        self._startup_fbc_timer.start()

        self._startup_update_timer = QTimer(self)
        self._startup_update_timer.setSingleShot(True)
        self._startup_update_timer.setInterval(2500)
        self._startup_update_timer.timeout.connect(self._schedule_startup_update_check)
        self._startup_update_timer.start()

        self._startup_migration_report = LAST_MIGRATION_REPORT
        self._startup_migration_timer = None
        if self._startup_migration_report is not None and self._startup_migration_report.has_user_visible_changes():
            self._startup_migration_timer = QTimer(self)
            self._startup_migration_timer.setSingleShot(True)
            self._startup_migration_timer.setInterval(650)
            self._startup_migration_timer.timeout.connect(self._show_startup_migration_toast)
            self._startup_migration_timer.start()


def main():
    if len(sys.argv) > 1 and sys.argv[1] in ("--version", "-V"):
        print(APP_VERSION)
        sys.exit(0)
    start_minimized = any(a in ("--minimized", "--background") for a in sys.argv[1:])
    set_windows_app_user_model_id()
    init_app_runtime()
    app = FbcApplication(sys.argv)
    startup_paths = collect_startup_paths(sys.argv)

    single_instance = SingleInstanceManager(parent=app)
    if single_instance.try_send_to_running(startup_paths):
        logger.info("Передано файлов в активный экземпляр FBC GUI: %d", len(startup_paths))
        sys.exit(0)
    single_instance.start_server()
    app.aboutToQuit.connect(single_instance.close)

    app.setStyle("Fusion")
    apply_base_app_font(app)
    window = MainWindow()
    app.files_opened.connect(window.activate_and_import)
    single_instance.activation_requested.connect(window.activate_and_import)
    if start_minimized and window.is_tray_active() and not startup_paths:
        window.hide_to_tray()
    else:
        window.show()
    if startup_paths:
        QTimer.singleShot(0, lambda p=startup_paths: window.enqueue_import_paths(p))
    if app._pending_open_files:
        QTimer.singleShot(150, app._flush_pending_files)
    sys.exit(app.exec())


__all__ = [
    "APP_AUTHOR",
    "APP_EMAIL",
    "APP_NAME",
    "APP_URL",
    "APP_VERSION",
    "BUILD_NUMBER",
    "THIRD_PARTY_NAME",
    "THIRD_PARTY_URL",
    "THIRD_PARTY_VERSION",
    "FbcApplication",
    "MainWindow",
    "get_user_guide_url",
    "init_app_runtime",
    "main",
    "setup_app_environment",
    "show_themed_message",
]


if __name__ == "__main__":
    main()
