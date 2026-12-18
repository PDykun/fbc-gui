"""Запись служебного файла migration_meta.json для детерминированной автомиграции в Versto v3.0.

Модуль не зависит от PyQt6, использует атомарную запись (временный файл + os.replace)
и никогда не прерывает запуск или сохранение настроек при ошибках ввода-вывода.
"""

from __future__ import annotations

import json
import os
import sys
from datetime import UTC, datetime

from core.app_identity import APP_NAME, APP_SLUG, KEYRING_SERVICE, ORG_NAME
from core.fbc_yaml_config import atomic_write_text
from core.logger import get_logger
from core.version import __build__, __version__

logger = get_logger("migration_meta")

MIGRATION_META_FILENAME = "migration_meta.json"
MIGRATION_META_SCHEMA_VERSION = 1


def _utc_iso_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _abs_path(path: str) -> str:
    raw = str(path or "").strip()
    if not raw:
        return ""
    return os.path.abspath(os.path.expanduser(raw))


def build_migration_meta(
    base_dir: str = "",
    *,
    user_data_dir: str = "",
    app_name: str = APP_NAME,
    app_version: str = __version__,
    app_build: int = __build__,
    app_settings: dict | None = None,
    fbc_config_path: str = "",
    css_path: str = "",
    fonts_dir: str = "",
    settings_path: str = "",
    presets_dir: str = "",
    fbc_cmd: str = "",
    qsettings_info: dict | None = None,
    sys_platform: str | None = None,
) -> dict:
    """Формирует словарь метаданных окружения текущей установки FBC GUI."""
    base = _abs_path(base_dir or user_data_dir)
    settings = app_settings if isinstance(app_settings, dict) else {}

    custom_user_state = str(settings.get("user_state_db_path") or "").strip()
    user_state_db = _abs_path(custom_user_state) if custom_user_state else os.path.join(base, "user_state.db")

    custom_online_dir = str(settings.get("online_libraries_dir") or "").strip()
    online_libraries_dir = (
        _abs_path(custom_online_dir) if custom_online_dir else os.path.join(base, "online_libraries")
    )

    qsettings_block = {
        "used": False,
        "organization": ORG_NAME,
        "application": str(app_name or APP_NAME),
        "file_name": "",
    }
    if isinstance(qsettings_info, dict):
        for key in ("used", "organization", "application", "file_name"):
            if key in qsettings_info:
                qsettings_block[key] = qsettings_info[key]

    paths = {
        "base_dir": base,
        "settings": _abs_path(settings_path) if settings_path else os.path.join(base, "settings.json"),
        "config": _abs_path(fbc_config_path) if fbc_config_path else os.path.join(base, "config.yaml"),
        "css": _abs_path(css_path) if css_path else os.path.join(base, "ebook_styles.css"),
        "presets_dir": _abs_path(presets_dir) if presets_dir else os.path.join(base, "presets"),
        "fonts_dir": _abs_path(fonts_dir) if fonts_dir else os.path.join(base, "fonts"),
        "cleaner_rules_dir": os.path.join(base, "cleaner_rules"),
        "vignettes_dir": os.path.join(base, "vignettes"),
        "user_state_db": user_state_db,
        "library_cache_db": os.path.join(base, "library_cache.sqlite"),
        "ai_cache_db": os.path.join(base, "ai_cache.sqlite"),
        "online_libraries_dir": online_libraries_dir,
        "backups_dir": os.path.join(base, "backups"),
        "fbc_cmd": _abs_path(fbc_cmd) if fbc_cmd else "",
    }

    return {
        "schema_version": MIGRATION_META_SCHEMA_VERSION,
        "app_name": str(app_name or APP_NAME),
        "app_slug": APP_SLUG,
        "app_version": str(app_version or __version__),
        "app_build": int(app_build) if app_build is not None else 0,
        "updated_at": _utc_iso_now(),
        "platform": str(sys_platform or sys.platform),
        "qsettings": qsettings_block,
        "keyring": {
            "service": KEYRING_SERVICE,
        },
        "paths": paths,
    }


def write_migration_meta(
    base_dir: str = "",
    *,
    user_data_dir: str = "",
    app_name: str = APP_NAME,
    app_version: str = __version__,
    app_build: int = __build__,
    app_settings: dict | None = None,
    fbc_config_path: str = "",
    css_path: str = "",
    fonts_dir: str = "",
    settings_path: str = "",
    presets_dir: str = "",
    fbc_cmd: str = "",
    qsettings_info: dict | None = None,
    sys_platform: str | None = None,
) -> str | None:
    """Атомарно записывает migration_meta.json в основную директорию данных приложения.

    Возвращает путь к файлу при успешной записи и None при любой ошибке (никогда не бросает исключений).
    """
    try:
        base = _abs_path(base_dir or user_data_dir)
        if not base:
            return None
        payload = build_migration_meta(
            base,
            app_name=app_name,
            app_version=app_version,
            app_build=app_build,
            app_settings=app_settings,
            fbc_config_path=fbc_config_path,
            css_path=css_path,
            fonts_dir=fonts_dir,
            settings_path=settings_path,
            presets_dir=presets_dir,
            fbc_cmd=fbc_cmd,
            qsettings_info=qsettings_info,
            sys_platform=sys_platform,
        )
        target_path = os.path.join(base, MIGRATION_META_FILENAME)
        content = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
        atomic_write_text(target_path, content)
        return target_path
    except Exception as exc:
        logger.debug("Не удалось записать %s: %s", MIGRATION_META_FILENAME, exc)
        return None
