"""Инициализация рабочей среды FBC GUI, URL документации и класс FbcApplication."""

from __future__ import annotations

import json
import os
import shutil
import sys

from PyQt6.QtCore import QEvent, QTimer, pyqtSignal
from PyQt6.QtWidgets import QApplication

from core.app_identity import USER_DATA_DIR_NAME
from core.config import migrate_fbc_config_211
from core.fb2_processor import sync_bundled_cleaner_rules
from core.fbc_manager import resolve_local_fbc
from core.legacy_rebrand_migration import migrate_from_legacy_fbc_gui
from core.migrations import run_startup_migrations
from core.updater import DEFAULT_RELEASES_URL
from core.version import __build__

THIRD_PARTY_NAME = "fbc2ng"
THIRD_PARTY_VERSION = "2.1.1"
THIRD_PARTY_URL = "https://github.com/rupor-github/fb2cng"


def setup_app_environment(root_dir: str | None = None, *, build_number: int = __build__):
    """Настраивает пути к ресурсам, рабочей папке пользователя и ищет локальный fb2cng.

    Возвращает кортеж ``(env_paths_tuple, migration_report)``.
    """
    if getattr(sys, "frozen", False):
        bundle_dir = getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
        if sys.platform == "darwin":
            user_data_dir = os.path.expanduser(f"~/Library/Application Support/{USER_DATA_DIR_NAME}")
        elif os.name == "nt":
            user_data_dir = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), USER_DATA_DIR_NAME)
        else:
            user_data_dir = os.path.expanduser(f"~/.config/{USER_DATA_DIR_NAME}")
    else:
        bundle_dir = root_dir or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        user_data_dir = bundle_dir

    if getattr(sys, "frozen", False) and bundle_dir != user_data_dir:
        migrate_from_legacy_fbc_gui(user_data_dir)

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

        for sub_dir in ("fonts", "locales", "themes", "icons", "vignettes"):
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
    migration_report = run_startup_migrations(
        user_data_dir,
        bundled_presets_dir,
        presets_dir,
        settings_path=settings_path,
        fbc_config_path=cfg_path,
        css_path=css_path,
        current_build=build_number,
    )

    env_paths = (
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
    return env_paths, migration_report


def _read_startup_debug_flag(settings_path: str) -> bool:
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


def get_user_guide_url(lang_code=None) -> str:
    """Возвращает HTTPS-ссылку на пользовательскую документацию на GitHub под текущий язык интерфейса."""
    repo_base = DEFAULT_RELEASES_URL.rsplit("/releases", 1)[0]
    code = str(lang_code or "").strip().lower()
    fname = "USER_GUIDE_RU.md" if code.startswith("ru") else "USER_GUIDE_EN.md"
    return f"{repo_base}/blob/main/docs/{fname}"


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
