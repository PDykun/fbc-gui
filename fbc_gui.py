import json
import os
import shutil
import sys
import webbrowser

from PyQt6.QtCore import QByteArray, QEvent, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QDragEnterEvent, QDropEvent, QGuiApplication, QKeySequence, QShortcut, QUndoStack
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

# --- Метаинформация и версия программы ---
from core.version import (
    __app_name__,
    __author__,
    __build__,
    __email__,
    __url__,
    __version__,
)

APP_NAME = __app_name__
BUILD_NUMBER = __build__
APP_VERSION = __version__
APP_AUTHOR = __author__
APP_EMAIL = __email__
APP_URL = __url__
THIRD_PARTY_NAME = "fbc2ng"
THIRD_PARTY_VERSION = "2.1.1"
THIRD_PARTY_URL = "https://github.com/rupor-github/fb2cng"

from core.config import (
    cleanup_stale_temp_dirs,
    get_default_app_settings,
    migrate_fbc_config_211,
)
from core.css_preview import VALID_FONT_EXTENSIONS
from core.fb2.xml_io import SUPPORTED_BOOK_EXTENSIONS
from core.fb2_processor import (
    cleanup_session_cleaned_dir,
    collect_startup_paths,
    sync_bundled_cleaner_rules,
)
from core.fbc_manager import resolve_local_fbc
from core.i18n import LOCALE, get_theme_choices, init_locale, tr
from core.logger import get_logger, init_logging, set_debug_logging
from core.migrations import run_startup_migrations
from core.notifier import set_windows_app_user_model_id
from core.updater import DEFAULT_RELEASES_URL, is_safe_http_url
from core.workers import SingleInstanceManager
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
from ui.dialogs import show_themed_message
from ui.pages import (
    PAGE_ABOUT_INDEX,
    PAGE_CONVERTER_INDEX,
    PAGE_LIBRARY_INDEX,
    PAGE_READER_INDEX,
    PAGE_SETTINGS_INDEX,
    PAGE_STYLES_INDEX,
)
from ui.pages.about_page import build_about_page
from ui.pages.converter_page import build_converter_page
from ui.pages.css_page import build_visual_css_page
from ui.pages.library_page import LIB_SOURCE_VIEW_ONLINE, build_library_page
from ui.pages.reader_page import build_reader_page
from ui.pages.settings import build_settings_page
from ui.state_snapshot import capture_ui_state, restore_converter_scroll, restore_ui_state
from ui.theme import (
    LEGACY_THEME_MAP,
    AboutIconButton,
    NavTabButton,
    ThemeToggleWidget,
    ToastNotification,
    apply_base_app_font,
    build_qpalette_from_qss,
    build_theme_qss,
    init_themes,
    install_rounded_popup_filter,
    parse_theme_tokens_from_qss,
    refresh_widget_halos,
    resolve_theme_family_and_mode,
    start_window_crossfade,
)

logger = get_logger("app")
_RUNTIME_INITIALIZED = False
LAST_MIGRATION_REPORT = None
BASE_DIR = FBC_CMD = FBC_DETECTED_VERSION = FBC_CONFIG = CSS_PATH = BUNDLED_CSS_PATH = ""
FONTS_DIR = ICONS_DIR = SETTINGS_PATH = LOCALES_DIR = BUNDLED_LOCALES_DIR = ""
THEMES_DIR = BUNDLED_THEMES_DIR = PRESETS_DIR = BUNDLED_PRESETS_DIR = LOG_PATH = ""


def setup_app_environment():
    """Настраивает пути к ресурсам, рабочей папке пользователя и ищет локальный fb2cng."""
    if getattr(sys, 'frozen', False):
        bundle_dir = getattr(sys, '_MEIPASS', os.path.dirname(sys.executable))
        if sys.platform == "darwin":
            user_data_dir = os.path.expanduser("~/Library/Application Support/FBC_GUI")
        elif os.name == "nt":
            user_data_dir = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "FBC_GUI")
        else:
            user_data_dir = os.path.expanduser("~/.config/FBC_GUI")
    else:
        bundle_dir = os.path.dirname(os.path.abspath(__file__))
        user_data_dir = bundle_dir

    global LAST_MIGRATION_REPORT
    os.makedirs(user_data_dir, exist_ok=True)
    presets_dir = os.path.join(user_data_dir, "presets")
    bundled_presets_dir = os.path.join(bundle_dir, "presets_defaults")
    os.makedirs(presets_dir, exist_ok=True)
    cleaner_rules_dir = os.path.join(user_data_dir, "cleaner_rules")
    bundled_cleaner_dir = os.path.join(bundle_dir, "cleaner_rules_defaults")
    sync_bundled_cleaner_rules(bundled_cleaner_dir, cleaner_rules_dir)

    if bundle_dir != user_data_dir:
        for fname in ("config.yaml", "ebook_styles.css"):
            src_f = os.path.join(bundle_dir, fname)
            dst_f = os.path.join(user_data_dir, fname)
            if os.path.exists(src_f) and not os.path.exists(dst_f):
                shutil.copy2(src_f, dst_f)

        for sub_dir in ("fonts", "locales", "themes", "icons"):
            src_sub = os.path.join(bundle_dir, sub_dir)
            dst_sub = os.path.join(user_data_dir, sub_dir)
            if os.path.exists(src_sub):
                os.makedirs(dst_sub, exist_ok=True)
                for f in os.listdir(src_sub):
                    s_fp = os.path.join(src_sub, f)
                    d_fp = os.path.join(dst_sub, f)
                    if os.path.isfile(s_fp) and (not os.path.exists(d_fp) or sub_dir in ("themes", "locales", "icons")):
                        shutil.copy2(s_fp, d_fp)
                if sub_dir == "themes" and os.path.isfile(os.path.join(dst_sub, "base.qss")):
                    for legacy_qss in (
                        "modern_light.qss",
                        "modern_dark.qss",
                        "golden_light.qss",
                        "golden_dark.qss",
                        "light.qss",
                        "dark.qss",
                    ):
                        legacy_fp = os.path.join(dst_sub, legacy_qss)
                        if os.path.isfile(legacy_fp):
                            try:
                                os.remove(legacy_fp)
                            except OSError:
                                pass

    # Дистрибутив не включает сторонний бинарник fbc: ищем локально только криптографически подтверждённый бинарник
    local_fbc = resolve_local_fbc(user_data_dir=user_data_dir)
    fbc_cmd = local_fbc["path"] if local_fbc else ""
    fbc_ver = local_fbc["version"] if local_fbc else ""

    cfg_path = os.path.join(user_data_dir, "config.yaml")
    css_path = os.path.join(user_data_dir, "ebook_styles.css")
    bundled_css_path = os.path.join(bundle_dir, "ebook_styles.css")
    settings_path = os.path.join(user_data_dir, "settings.json")
    migrate_fbc_config_211(cfg_path, css_path)
    LAST_MIGRATION_REPORT = run_startup_migrations(
        user_data_dir,
        bundled_presets_dir,
        presets_dir,
        settings_path=settings_path,
        fbc_config_path=cfg_path,
        css_path=css_path,
        current_build=BUILD_NUMBER,
    )

    return (
        user_data_dir,
        fbc_cmd,
        fbc_ver,
        cfg_path,
        css_path,
        bundled_css_path,
        os.path.join(user_data_dir, "fonts"),
        os.path.join(user_data_dir, "icons"),
        os.path.join(user_data_dir, "settings.json"),
        os.path.join(user_data_dir, "locales"),
        os.path.join(bundle_dir, "locales"),
        os.path.join(user_data_dir, "themes"),
        os.path.join(bundle_dir, "themes"),
        presets_dir,
        bundled_presets_dir,
    )


def _read_startup_debug_flag(settings_path):
    if not settings_path or not os.path.isfile(settings_path):
        return False
    try:
        with open(settings_path, encoding="utf-8-sig") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return str(data.get("debug_logging", "false")).strip().lower() == "true"
    except (OSError, ValueError, TypeError):
        pass
    return False


def init_app_runtime():
    """Инициализирует рабочую среду, логирование, локали и темы один раз при запуске приложения."""
    global _RUNTIME_INITIALIZED, BASE_DIR, FBC_CMD, FBC_DETECTED_VERSION, FBC_CONFIG
    global CSS_PATH, BUNDLED_CSS_PATH, FONTS_DIR, ICONS_DIR, SETTINGS_PATH, LOCALES_DIR, BUNDLED_LOCALES_DIR
    global THEMES_DIR, BUNDLED_THEMES_DIR, PRESETS_DIR, BUNDLED_PRESETS_DIR, LOG_PATH
    if _RUNTIME_INITIALIZED:
        return
    (
        BASE_DIR, FBC_CMD, FBC_DETECTED_VERSION, FBC_CONFIG, CSS_PATH, BUNDLED_CSS_PATH, FONTS_DIR, ICONS_DIR,
        SETTINGS_PATH, LOCALES_DIR, BUNDLED_LOCALES_DIR,
        THEMES_DIR, BUNDLED_THEMES_DIR, PRESETS_DIR, BUNDLED_PRESETS_DIR,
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


def get_user_guide_url(lang_code=None):
    """Возвращает HTTPS-ссылку на пользовательскую документацию на GitHub под текущий язык интерфейса."""
    repo_base = DEFAULT_RELEASES_URL.rsplit("/releases", 1)[0]
    code = str(lang_code or "").strip().lower()
    fname = "USER_GUIDE_RU.md" if code.startswith("ru") else "USER_GUIDE_EN.md"
    return f"{repo_base}/blob/main/docs/{fname}"


class MainWindow(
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

    def _setup_shortcuts(self):
        self._sc_open = QShortcut(QKeySequence.StandardKey.Open, self)
        self._sc_open.activated.connect(self.load_files)
        self._sc_find = QShortcut(QKeySequence.StandardKey.Find, self)
        self._sc_find.activated.connect(self.focus_active_search)
        prefs_seq = QKeySequence(QKeySequence.StandardKey.Preferences)
        if prefs_seq.isEmpty():
            prefs_seq = QKeySequence("Ctrl+,")
        self._sc_preferences = QShortcut(prefs_seq, self)
        self._sc_preferences.activated.connect(lambda: self.switch_page(PAGE_SETTINGS_INDEX))
        self._sc_convert_all = QShortcut(QKeySequence("Ctrl+Return"), self)
        self._sc_convert_all.activated.connect(self.convert_all)
        self._sc_convert_sel = QShortcut(QKeySequence("Ctrl+Shift+Return"), self)
        self._sc_convert_sel.activated.connect(self.convert_selected)

    def focus_active_search(self):
        """Фокусирует поле поиска на текущей активной странице (или переключается на Конвертер)."""
        cur_idx = self.pages.currentIndex() if hasattr(self, "pages") else PAGE_CONVERTER_INDEX
        if cur_idx == PAGE_SETTINGS_INDEX and hasattr(self, "settings_search_edit"):
            self.settings_search_edit.setFocus()
            self.settings_search_edit.selectAll()
            return
        if cur_idx == PAGE_READER_INDEX and hasattr(self, "reader_search_edit"):
            self.reader_search_edit.setFocus()
            self.reader_search_edit.selectAll()
            return
        if cur_idx == PAGE_LIBRARY_INDEX:
            src_stack = getattr(self, "lib_source_stack", None)
            if (
                src_stack is not None
                and src_stack.currentIndex() == LIB_SOURCE_VIEW_ONLINE
                and hasattr(self, "online_lib_search_edit")
            ):
                self.online_lib_search_edit.setFocus()
                self.online_lib_search_edit.selectAll()
                return
            stack = getattr(self, "lib_left_stack", None)
            if stack is not None and stack.currentIndex() == 1 and hasattr(self, "lib_adv_title_edit"):
                self.lib_adv_title_edit.setFocus()
                self.lib_adv_title_edit.selectAll()
                return
            if hasattr(self, "lib_left_filter_edit"):
                self.lib_left_filter_edit.setFocus()
                self.lib_left_filter_edit.selectAll()
                return
        self.focus_table_search()

    @staticmethod
    def _encode_qt_state(raw_bytes) -> str:
        if not raw_bytes:
            return ""
        try:
            return bytes(raw_bytes.toBase64()).decode("ascii")
        except Exception:
            return ""

    @staticmethod
    def _decode_qt_state(encoded) -> QByteArray:
        if not isinstance(encoded, str) or not encoded.strip():
            return QByteArray()
        try:
            return QByteArray.fromBase64(encoded.strip().encode("ascii"))
        except Exception:
            return QByteArray()

    def _save_ui_layout_state(self):
        """Сохраняет геометрию главного окна, сплиттеры Библиотеки и ширины колонок Конвертера."""
        if not isinstance(getattr(self, "app_settings", None), dict):
            return
        try:
            self.app_settings["window_geometry"] = self._encode_qt_state(self.saveGeometry())
        except Exception as e:
            logger.debug("Не удалось сохранить геометрию окна: %s", e)
        table = getattr(self, "table", None)
        if table is not None:
            try:
                self.app_settings["converter_header_state"] = self._encode_qt_state(table.horizontalHeader().saveState())
            except Exception as e:
                logger.debug("Не удалось сохранить состояние колонок таблицы: %s", e)
        for attr, key in (
            ("lib_main_splitter", "library_main_splitter_state"),
            ("lib_right_splitter", "library_right_splitter_state"),
            ("styles_preview_splitter", "styles_preview_splitter_state"),
        ):
            sp = getattr(self, attr, None)
            if sp is not None:
                try:
                    self.app_settings[key] = self._encode_qt_state(sp.saveState())
                except Exception as e:
                    logger.debug("Не удалось сохранить состояние сплиттера %s: %s", attr, e)

    def _restore_window_geometry(self):
        """Восстанавливает геометрию главного окна с защитой от отсоединённых мониторов."""
        raw = self._decode_qt_state(self.app_settings.get("window_geometry", ""))
        if raw.isEmpty():
            return
        try:
            if not self.restoreGeometry(raw):
                return
            screens = QGuiApplication.screens()
            if not screens:
                return
            frame = self.frameGeometry()
            if any(scr.availableGeometry().intersects(frame) for scr in screens):
                return
            primary = QGuiApplication.primaryScreen() or screens[0]
            avail = primary.availableGeometry()
            w = min(self.width(), max(self.minimumWidth(), avail.width()))
            h = min(self.height(), max(self.minimumHeight(), avail.height()))
            self.resize(w, h)
            self.move(avail.x() + max(0, (avail.width() - w) // 2), avail.y() + max(0, (avail.height() - h) // 2))
        except Exception as e:
            logger.debug("Не удалось восстановить геометрию окна: %s", e)

    def _restore_widgets_layout_state(self):
        """Восстанавливает ширины колонок таблицы Конвертера и сплиттеры Библиотеки."""
        table = getattr(self, "table", None)
        if table is not None:
            raw_hdr = self._decode_qt_state(self.app_settings.get("converter_header_state", ""))
            if not raw_hdr.isEmpty():
                try:
                    table.horizontalHeader().restoreState(raw_hdr)
                    if hasattr(self, "set_converter_hidden_columns"):
                        self.set_converter_hidden_columns(
                            self.app_settings.get("converter_hidden_columns", []),
                            save=False,
                        )
                except Exception as e:
                    logger.debug("Не удалось восстановить состояние колонок таблицы: %s", e)
        for attr, key in (
            ("lib_main_splitter", "library_main_splitter_state"),
            ("lib_right_splitter", "library_right_splitter_state"),
            ("styles_preview_splitter", "styles_preview_splitter_state"),
        ):
            sp = getattr(self, attr, None)
            if sp is not None:
                raw_sp = self._decode_qt_state(self.app_settings.get(key, ""))
                if not raw_sp.isEmpty():
                    try:
                        sp.restoreState(raw_sp)
                    except Exception as e:
                        logger.debug("Не удалось восстановить состояние сплиттера %s: %s", attr, e)

    def _get_active_workers(self, names=None):
        worker_names = names or (
            "_convert_worker",
            "_import_worker",
            "_inpx_index_worker",
            "_lib_preview_worker",
            "_online_lib_sync_worker",
            "_online_lib_dl_worker",
            "_fbc_worker",
            "_update_worker",
            "_update_dl_worker",
            "_test_email_worker",
            "_sync_test_worker",
            "_ai_test_worker",
            "_ai_voices_worker",
            "_ai_ollama_models_worker",
            "_device_sync_worker",
            "_reader_scan_worker",
            "_reader_op_worker",
            "_bg_task_worker",
        )
        active = []
        for attr in worker_names:
            worker = getattr(self, attr, None)
            if worker is not None:
                try:
                    if worker.isRunning():
                        active.append((attr, worker))
                except RuntimeError:
                    pass
        return active

    def _has_blocking_workers(self):
        return bool(self._get_active_workers((
            "_convert_worker",
            "_import_worker",
            "_inpx_index_worker",
            "_online_lib_sync_worker",
            "_online_lib_dl_worker",
            "_test_email_worker",
            "_device_sync_worker",
            "_reader_scan_worker",
            "_reader_op_worker",
            "_bg_task_worker",
        )))

    def _detach_preview_native_view(self):
        browser = getattr(self, "preview_browser", None)
        if browser is not None and hasattr(browser, "_detach_native_view"):
            try:
                browser._detach_native_view()
            except Exception as e:
                logger.debug("Ошибка отключения нативного предпросмотра: %s", e)

    def _stop_background_workers(self, timeout_ms=3000):
        for timer_attr in (
            "_startup_fbc_timer",
            "_startup_update_timer",
            "_startup_migration_timer",
            "_settings_save_timer",
            "_preview_refresh_timer",
            "_import_dlg_timer",
            "_inpx_dlg_timer",
            "_bg_progress_timer",
            "_lib_search_timer",
            "_lib_preview_timer",
            "_lib_note_timer",
        ):
            timer = getattr(self, timer_attr, None)
            if timer is not None:
                try:
                    if timer.isActive():
                        timer.stop()
                except RuntimeError:
                    pass

        toast = getattr(self, "_toast_widget", None)
        if toast is not None:
            try:
                toast.stop_timer()
            except RuntimeError:
                pass

        for dlg_attr in ("_convert_progress_dlg", "_import_progress_dlg", "_inpx_progress_dlg", "_bg_progress_dlg", "_fbc_setup_dlg", "_device_sync_dlg", "_update_dl_dlg"):
            dlg = getattr(self, dlg_attr, None)
            if dlg is not None:
                try:
                    if hasattr(dlg, "finish_and_close"):
                        dlg.finish_and_close()
                    else:
                        dlg.close()
                except RuntimeError:
                    pass
                setattr(self, dlg_attr, None)

        from core.workers import stop_qthread_safely

        active = self._get_active_workers()
        seen_workers = {w for _, w in active}
        for set_attr, label in (
            ("_lib_preview_workers", "_lib_preview_worker"),
            ("_lib_query_workers", "_lib_query_worker"),
            ("_inspect_workers", "_inspect_worker"),
            ("_book_preview_workers", "_book_preview_worker"),
        ):
            for pw in list(getattr(self, set_attr, ()) or ()):
                if pw not in seen_workers:
                    try:
                        if pw.isRunning():
                            active.append((label, pw))
                            seen_workers.add(pw)
                    except RuntimeError:
                        pass
        for _, worker in active:
            try:
                if hasattr(worker, "cancel"):
                    worker.cancel()
                worker.requestInterruption()
            except RuntimeError:
                pass

        for name, worker in active:
            stop_qthread_safely(worker, timeout_ms=timeout_ms, label=name)

    def closeEvent(self, event):
        if (
            not getattr(self, "_force_quit", False)
            and hasattr(self, "should_minimize_to_tray_on_close")
            and self.should_minimize_to_tray_on_close()
        ):
            event.ignore()
            self.hide_to_tray()
            return
        self._closing = True
        self._flush_pending_settings()
        watch_mgr = getattr(self, "watch_manager", None)
        if watch_mgr is not None:
            watch_mgr.stop()
        tray = getattr(self, "_tray_icon", None)
        if tray is not None:
            try:
                tray.hide()
            except RuntimeError:
                pass
        if hasattr(self, "stop_lan_server"):
            self.stop_lan_server()
        if hasattr(self, "stop_reader_monitor"):
            self.stop_reader_monitor()
        self._stop_background_workers()
        if hasattr(self, "flush_library_card_note_save"):
            self.flush_library_card_note_save()
        if hasattr(self, "_close_library_index"):
            self._close_library_index()
        if hasattr(self, "_close_online_catalog_index"):
            self._close_online_catalog_index()
        if hasattr(self, "_close_user_state_store"):
            self._close_user_state_store()
        self._detach_preview_native_view()
        cleanup_session_cleaned_dir()
        self._save_ui_layout_state()
        self.save_app_settings()
        super().closeEvent(event)

    def _on_system_appearance_changed(self, *args):
        if getattr(self, "_applying_theme", False):
            return
        self.apply_theme(self.app_settings.get("theme", "Modern"), save=False)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() in (QEvent.Type.PaletteChange, QEvent.Type.ApplicationPaletteChange):
            if not getattr(self, "_applying_theme", False):
                self.apply_theme(self.app_settings.get("theme", "Modern"), save=False)

    def on_header_day_night_toggled(self, mode):
        """Переключение режима оформления (auto / light / dark) из верхнего переключателя."""
        m = str(mode).lower()
        self.app_settings["theme_mode"] = m if m in ("auto", "light", "dark") else "auto"
        valid_families = {val for _, val in get_theme_choices()}
        family = self.app_settings.get("theme_family", "Modern")
        if family not in valid_families:
            family = "Modern"
        self.app_settings["theme_family"] = family
        self.app_settings["theme"] = family
        self.apply_theme(family, save=True, animate=True)

    def apply_theme(self, theme_choice, save=True, animate=False):
        if getattr(self, "_applying_theme", False):
            return
        self._applying_theme = True
        try:
            mapped_choice = LEGACY_THEME_MAP.get(theme_choice, theme_choice)
            if mapped_choice in ("Auto", "Авто"):
                self.app_settings["theme_mode"] = "auto"
                mapped_choice = self.app_settings.get("theme_family", "Modern")

            valid_keys = {val for _, val in get_theme_choices()}
            if mapped_choice not in valid_keys:
                mapped_choice = "Modern"

            self.app_settings["theme"] = mapped_choice
            self.app_settings["theme_family"] = mapped_choice
            family = mapped_choice

            mode_setting = str(self.app_settings.get("theme_mode", "auto")).lower()
            if mode_setting not in ("auto", "light", "dark"):
                mode_setting = "auto"
                self.app_settings["theme_mode"] = "auto"

            if save:
                self.save_app_settings()

            if hasattr(self, "theme_selector") and self.theme_selector.get() != mapped_choice:
                self.theme_selector.set(mapped_choice)

            eff_family, eff_mode = resolve_theme_family_and_mode(
                mapped_choice,
                family,
                mode_setting,
            )

            if hasattr(self, "theme_toggle"):
                self.theme_toggle.set_mode(mode_setting)

            qss = build_theme_qss(mapped_choice, eff_family, mode_setting)
            qss_unchanged = (
                qss == getattr(self, "_current_qss", None)
                and eff_mode == getattr(self, "_current_eff_mode", None)
            )
            if not qss_unchanged:
                pal = build_qpalette_from_qss(qss, eff_mode)

                if animate and self.isVisible():
                    start_window_crossfade(self)

                app_inst = QApplication.instance()
                if app_inst:
                    app_inst.setPalette(pal)
                    app_inst.setStyleSheet(qss)
                self.setPalette(pal)
                self.setStyleSheet(qss)
                self._current_qss = qss
                self._current_eff_mode = eff_mode
                self._current_theme_tokens = parse_theme_tokens_from_qss(qss, eff_mode)
                refresh_widget_halos(self, qss, eff_mode)
                if hasattr(self, "_refresh_reader_highlights_everywhere"):
                    self._refresh_reader_highlights_everywhere()
                cur_lib_book = getattr(self, "_lib_current_book", None)
                if cur_lib_book is not None and hasattr(self, "_render_book_details_html"):
                    self._render_book_details_html(cur_lib_book, details=getattr(self, "_lib_current_book_details", None))
        finally:
            self._applying_theme = False

    def _refresh_halos(self):
        refresh_widget_halos(
            self,
            getattr(self, "_current_qss", ""),
            getattr(self, "_current_eff_mode", "dark"),
        )

    def setup_menubar(self):
        menubar = self.menuBar()
        menubar.clear()
        edit_menu = menubar.addMenu(tr("menu.edit"))
        if hasattr(self, "undo_stack"):
            act_undo = self.undo_stack.createUndoAction(self, tr("menu.undo"))
            act_undo.setShortcuts(QKeySequence.StandardKey.Undo)
            edit_menu.addAction(act_undo)
            act_redo = self.undo_stack.createRedoAction(self, tr("menu.redo"))
            act_redo.setShortcuts(QKeySequence.StandardKey.Redo)
            edit_menu.addAction(act_redo)
        help_menu = menubar.addMenu(tr("menu.help"))
        act_docs = help_menu.addAction(tr("menu.user_guide"))
        act_docs.setShortcut(QKeySequence.StandardKey.HelpContents)
        act_docs.triggered.connect(self.open_user_guide)
        help_menu.addSeparator()
        act_check_updates = help_menu.addAction(tr("menu.check_updates"))
        act_check_updates.triggered.connect(lambda: self.check_for_updates(manual=True))
        help_menu.addSeparator()
        act_about = help_menu.addAction(tr("menu.about", app=APP_NAME))
        act_about.triggered.connect(lambda: self.switch_page(PAGE_ABOUT_INDEX))

    def open_user_guide(self):
        url = get_user_guide_url(LOCALE.lang_code)
        if is_safe_http_url(url, allow_relative=False, require_https=True):
            webbrowser.open(url)

    def apply_language(self, lang_code, save=True):
        if getattr(self, "_applying_language", False):
            return
        if self._has_blocking_workers():
            logger.warning("Смена языка отклонена: активны фоновые задачи")
            if hasattr(self, "lang_selector"):
                try:
                    self.lang_selector.set(LOCALE.lang_code)
                except RuntimeError:
                    pass
            show_themed_message(self, tr("common.warning"), tr("common.busy_workers_warning"), "warning")
            return
        self._applying_language = True
        try:
            LOCALE.set_language(lang_code)
            self.app_settings["language"] = LOCALE.lang_code
            if save:
                self.save_app_settings()

            snap = capture_ui_state(self)
            self._save_ui_layout_state()
            self.setWindowTitle(f"{APP_NAME} v{APP_VERSION}")
            self.setup_menubar()
            self.create_widgets()
            self._update_undo_redo_ui()
            restore_ui_state(self, snap)
            self._repopulate_table_from_files_data(
                snap.converter_selected_id,
                checked_ids=snap.converter_checked_ids,
            )
            restore_converter_scroll(self, snap)
            self.load_and_parse_css_to_gui()
            self.apply_theme(self.app_settings.get("theme", "Modern"), save=False)
            self.switch_page(snap.active_page)
            self.refresh_preview()
            if hasattr(self, "refresh_tray_menu"):
                self.refresh_tray_menu()
        finally:
            self._applying_language = False

    def _show_startup_migration_toast(self):
        report = getattr(self, "_startup_migration_report", None)
        if getattr(self, "_closing", False) or report is None or not report.has_user_visible_changes():
            return
        self.show_toast(
            report.format_summary(tr),
            kind="info",
            timeout_ms=9000,
            action_text=tr("migration.btn_details"),
            action_callback=self._show_migration_report_dialog,
        )

    def _show_migration_report_dialog(self):
        report = getattr(self, "_startup_migration_report", None)
        if report is None:
            return
        show_themed_message(self, tr("migration.details_title"), report.format_details(tr), "info")

    def show_toast(self, text, kind="success", timeout_ms=4500, action_text=None, action_callback=None):
        """Показывает неблокирующее уведомление в правом нижнем углу окна."""
        if getattr(self, "_closing", False):
            return
        parent = self.centralWidget() or self
        toast = getattr(self, "_toast_widget", None)
        if toast is None or toast.parentWidget() is not parent:
            toast = ToastNotification(parent)
            self._toast_widget = toast
        toast.show_message(
            text,
            kind=kind,
            timeout_ms=timeout_ms,
            action_text=action_text,
            action_callback=action_callback,
        )

    def _build_drop_overlay(self, central):
        overlay = QFrame(central)
        overlay.setObjectName("DropOverlay")
        overlay.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        overlay.setVisible(False)
        ov_lay = QVBoxLayout(overlay)
        ov_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)

        card = QFrame(overlay)
        card.setObjectName("DropOverlayCard")
        card_lay = QVBoxLayout(card)
        card_lay.setContentsMargins(28, 22, 28, 22)
        card_lay.setSpacing(6)
        card_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self._drop_overlay_title = QLabel(tr("converter.drop_books_title"), card)
        self._drop_overlay_title.setObjectName("DropOverlayTitle")
        self._drop_overlay_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        card_lay.addWidget(self._drop_overlay_title)

        self._drop_overlay_desc = QLabel(tr("converter.drop_books_desc"), card)
        self._drop_overlay_desc.setObjectName("DropOverlayDesc")
        self._drop_overlay_desc.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._drop_overlay_desc.setWordWrap(True)
        card_lay.addWidget(self._drop_overlay_desc)

        ov_lay.addWidget(card)
        self._drop_overlay = overlay
        return overlay

    def _show_drop_overlay(self, has_books: bool, has_fonts: bool):
        overlay = getattr(self, "_drop_overlay", None)
        central = self.centralWidget()
        if overlay is None or central is None:
            return
        if has_fonts and has_books:
            title_key, desc_key = "converter.drop_mixed_title", "converter.drop_mixed_desc"
        elif has_fonts:
            title_key, desc_key = "converter.drop_fonts_title", "converter.drop_fonts_desc"
        else:
            title_key, desc_key = "converter.drop_books_title", "converter.drop_books_desc"
        self._drop_overlay_title.setText(tr(title_key))
        self._drop_overlay_desc.setText(tr(desc_key))
        overlay.setGeometry(central.rect())
        overlay.show()
        overlay.raise_()

    def _hide_drop_overlay(self):
        overlay = getattr(self, "_drop_overlay", None)
        if overlay is not None:
            overlay.hide()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        central = self.centralWidget()
        overlay = getattr(self, "_drop_overlay", None)
        if overlay is not None and central is not None:
            overlay.setGeometry(central.rect())
        toast = getattr(self, "_toast_widget", None)
        if toast is not None and toast.isVisible():
            toast.reposition()

    def dragEnterEvent(self, event: QDragEnterEvent):
        if event.mimeData().hasUrls():
            has_books = False
            has_fonts = False
            for url in event.mimeData().urls():
                p = url.toLocalFile()
                if not p:
                    continue
                low = p.lower()
                if os.path.isfile(p) and low.endswith(VALID_FONT_EXTENSIONS):
                    has_fonts = True
                elif os.path.isdir(p) or low.endswith(SUPPORTED_BOOK_EXTENSIONS):
                    has_books = True
            if has_books or has_fonts:
                self._show_drop_overlay(has_books, has_fonts)
                event.acceptProposedAction()
                return

    def dragLeaveEvent(self, event):
        self._hide_drop_overlay()
        super().dragLeaveEvent(event)

    def dropEvent(self, event: QDropEvent):
        self._hide_drop_overlay()
        paths = [u.toLocalFile() for u in event.mimeData().urls() if u.toLocalFile()]
        font_paths = [p for p in paths if os.path.isfile(p) and p.lower().endswith(VALID_FONT_EXTENSIONS)]
        book_paths = [p for p in paths if p not in font_paths]
        if font_paths:
            self._install_font_files(font_paths)
        if book_paths:
            self.process_files(book_paths)

    def create_widgets(self):
        self._detach_preview_native_view()
        self._toast_widget = None
        self._drop_overlay = None
        central = QWidget()
        central.setObjectName("MainContainer")
        central.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setCentralWidget(central)
        root_layout = QVBoxLayout(central)
        root_layout.setContentsMargins(28, 22, 28, 22)
        root_layout.setSpacing(18)

        header_layout = QHBoxLayout()
        header_layout.setContentsMargins(0, 0, 0, 0)
        header_layout.setSpacing(12)

        self.lbl_app_title = QLabel(APP_NAME)
        self.lbl_app_title.setObjectName("AppTitle")
        header_layout.addWidget(self.lbl_app_title, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

        header_layout.addStretch(1)

        self.theme_toggle = ThemeToggleWidget(callback=self.on_header_day_night_toggled)
        header_layout.addWidget(self.theme_toggle, 0, Qt.AlignmentFlag.AlignCenter | Qt.AlignmentFlag.AlignVCenter)

        header_layout.addStretch(1)

        nav_frame = QFrame()
        nav_frame.setObjectName("NavContainer")
        nav_layout = QHBoxLayout(nav_frame)
        nav_layout.setContentsMargins(3, 3, 3, 3)
        nav_layout.setSpacing(2)

        nav_items = [
            (tr("nav.library"), PAGE_LIBRARY_INDEX),
            (tr("nav.reader"), PAGE_READER_INDEX),
            (tr("nav.converter"), PAGE_CONVERTER_INDEX),
            (tr("nav.styles"), PAGE_STYLES_INDEX),
            (tr("nav.settings"), PAGE_SETTINGS_INDEX),
        ]
        self.nav_buttons = {}
        for text, idx in nav_items:
            btn = NavTabButton(text)
            btn.setProperty("nav", True)
            btn.setProperty("active", idx == PAGE_CONVERTER_INDEX)
            btn.setObjectName("NavPillActive" if idx == PAGE_CONVERTER_INDEX else "NavPill")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            nav_layout.addWidget(btn, 0, Qt.AlignmentFlag.AlignVCenter)
            self.nav_buttons[idx] = btn
            btn.clicked.connect(lambda checked=False, i=idx: self.switch_page(i))

        header_layout.addWidget(nav_frame, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        self.btn_about_icon = AboutIconButton()
        self.btn_about_icon.setToolTip(tr("nav.about"))
        self.btn_about_icon.setAccessibleName(tr("nav.about"))
        self.btn_about_icon.clicked.connect(lambda checked=False: self.switch_page(PAGE_ABOUT_INDEX))
        self.nav_buttons[PAGE_ABOUT_INDEX] = self.btn_about_icon
        header_layout.addWidget(self.btn_about_icon, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        root_layout.addLayout(header_layout)

        self.pages = QStackedWidget()
        root_layout.addWidget(self.pages, 1)

        self.page_converter = QWidget()
        build_converter_page(self, self.page_converter)
        self.pages.addWidget(self.page_converter)

        self.page_css = QWidget()
        build_visual_css_page(self, self.page_css)
        self.pages.addWidget(self.page_css)

        self.page_settings = QWidget()
        build_settings_page(self, self.page_settings)
        self.pages.addWidget(self.page_settings)

        self.page_about = QWidget()
        build_about_page(
            self,
            self.page_about,
            APP_NAME, APP_VERSION, APP_AUTHOR, APP_EMAIL, APP_URL,
            THIRD_PARTY_NAME, getattr(self, "fbc_version", THIRD_PARTY_VERSION) or THIRD_PARTY_VERSION, THIRD_PARTY_URL,
            build_number=BUILD_NUMBER,
        )
        self.pages.addWidget(self.page_about)

        self.page_library = QWidget()
        build_library_page(self, self.page_library)
        self.pages.addWidget(self.page_library)

        self.page_reader = QWidget()
        build_reader_page(self, self.page_reader)
        self.pages.addWidget(self.page_reader)

        self._build_drop_overlay(central)
        self._update_library_nav_visibility()
        self._update_reader_nav_visibility()
        self.update_convert_button_text()
        self.update_header_status()
        self._restore_widgets_layout_state()

    def _update_converter_nav_badge(self):
        cnt = len(getattr(self, "files_data", None) or {})
        btn = getattr(self, "nav_buttons", {}).get(PAGE_CONVERTER_INDEX)
        if btn is not None:
            btn.setText(tr("nav.converter"))
            if hasattr(btn, "set_badge_count"):
                btn.set_badge_count(cnt)
        if cnt != getattr(self, "_last_emitted_queue_count", None):
            self._last_emitted_queue_count = cnt
            self.queue_changed.emit(cnt)

    def update_header_status(self):
        self._update_converter_nav_badge()
        lbl = getattr(self, "lbl_banner_profile_info", None)
        if lbl is None:
            return
        preset_name = (self.app_settings.get("active_user_preset") or "").strip() or tr("settings.preset_option_none")
        prof_key = str(self.app_settings.get("device_profile", "custom") or "custom").strip().lower()
        prof_i18n_key = f"settings.opt_profile_{prof_key}"
        device_label = tr(prof_i18n_key)
        if device_label == prof_i18n_key:
            device_label = tr("settings.opt_profile_custom")
        info_txt = tr("converter.banner_profile_info", preset=preset_name, device=device_label)
        if hasattr(lbl, "set_profile_lines"):
            if "•" in info_txt:
                p1, p2 = (part.strip() for part in info_txt.split("•", 1))
            else:
                p1, p2 = info_txt, ""
            lbl.set_profile_lines(info_txt, p1, p2)
        else:
            lbl.setText(info_txt)
            lbl.setToolTip(info_txt)

    def switch_page(self, idx):
        for i, btn in self.nav_buttons.items():
            is_active = (i == idx)
            btn.setProperty("active", is_active)
            btn.setObjectName("NavPillActive" if is_active else "NavPill")
            btn.style().unpolish(btn)
            btn.style().polish(btn)
            btn.update()
        self.pages.setCurrentIndex(idx)
        if idx == PAGE_STYLES_INDEX:
            if getattr(self, "_preview_dirty", False):
                self.refresh_preview(force=True)
        elif idx == PAGE_LIBRARY_INDEX:
            self.on_library_page_opened()
        elif idx == PAGE_READER_INDEX:
            self.on_reader_page_opened()

    def keyPressEvent(self, event):
        if (
            event.key() == Qt.Key.Key_Escape
            and hasattr(self, "pages")
            and self.pages.currentIndex() == PAGE_STYLES_INDEX
            and getattr(self, "_preview_fullscreen", False)
        ):
            self.set_preview_fullscreen(False)
            event.accept()
            return
        super().keyPressEvent(event)

    def _populate_data_combo(self, cb, options, default_val=None):
        cb.clear()
        for label, val in options:
            cb.addItem(label, val)
        if default_val is not None:
            idx = cb.findData(default_val)
            if idx >= 0:
                cb.setCurrentIndex(idx)

    def _set_combo_by_data(self, cb, val, legacy_map=None):
        if not val:
            return
        s_val = str(val).strip()
        if legacy_map and s_val in legacy_map:
            s_val = legacy_map[s_val]
        idx = cb.findData(s_val)
        if idx >= 0:
            cb.setCurrentIndex(idx)
        else:
            cb.setCurrentText(s_val)

    def _get_combo_data(self, cb, default=""):
        data = cb.currentData()
        return data if data is not None else (cb.currentText() or default)

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape:
            if obj is getattr(self, "search_edit", None):
                self.search_edit.clear()
                if hasattr(self, "status_filter_combo"):
                    idx_all = self.status_filter_combo.findData("all")
                    if idx_all >= 0:
                        self.status_filter_combo.blockSignals(True)
                        self.status_filter_combo.setCurrentIndex(idx_all)
                        self.status_filter_combo.blockSignals(False)
                self.on_status_filter_changed("all")
                return True
            if obj in (
                getattr(self, "settings_search_edit", None),
                getattr(self, "reader_search_edit", None),
                getattr(self, "lib_left_filter_edit", None),
                getattr(self, "online_lib_search_edit", None),
            ):
                obj.clear()
                return True
        if obj is getattr(self, "table", None) and event.type() == QEvent.Type.KeyPress:
            if self.table.state() != QAbstractItemView.State.EditingState:
                if event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
                    active_rows = (
                        self._get_active_visible_rows()
                        if hasattr(self, "_get_active_visible_rows")
                        else sorted({idx.row() for idx in self.table.selectionModel().selectedRows()})
                    )
                    if active_rows:
                        self.remove_book_rows(active_rows)
                        return True
                if event.key() == Qt.Key.Key_Space:
                    sel_rows = (
                        self._get_selected_visible_rows()
                        if hasattr(self, "_get_selected_visible_rows")
                        else sorted({idx.row() for idx in self.table.selectionModel().selectedRows()})
                    )
                    if sel_rows and hasattr(self, "toggle_check_state_for_rows"):
                        self.toggle_check_state_for_rows(sel_rows)
                        return True
                if event.modifiers() & Qt.KeyboardModifier.AltModifier:
                    if event.key() == Qt.Key.Key_Up:
                        self.move_selected_rows(-1)
                        return True
                    if event.key() == Qt.Key.Key_Down:
                        self.move_selected_rows(1)
                        return True
        if obj is getattr(self, "reader_table", None) and event.type() == QEvent.Type.KeyPress:
            if event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
                if not self._is_reader_op_running() and self._get_selected_reader_books():
                    self.delete_selected_reader_books()
                    return True
        return super().eventFilter(obj, event)


class FbcApplication(QApplication):
    """Подкласс QApplication с перехватом QFileOpenEvent (macOS «Открыть с помощью» / перетаскивание на иконку)."""

    files_opened = pyqtSignal(list)

    def __init__(self, argv):
        super().__init__(argv)
        self._pending_open_files = []
        self._flush_timer = QTimer(self)
        self._flush_timer.setSingleShot(True)
        self._flush_timer.timeout.connect(self._flush_pending_files)

    def event(self, ev):
        if ev.type() == QEvent.Type.FileOpen:
            fp = ""
            if hasattr(ev, "file"):
                fp = ev.file() or ""
            if not fp and hasattr(ev, "url"):
                fp = ev.url().toLocalFile() or ""
            if fp and os.path.exists(fp):
                self._pending_open_files.append(fp)
                self._flush_timer.start(120)
                ev.accept()
                return True
        return super().event(ev)

    def _flush_pending_files(self):
        if not self._pending_open_files:
            return
        batch = list(self._pending_open_files)
        self._pending_open_files.clear()
        self.files_opened.emit(batch)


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


if __name__ == "__main__":
    main()
