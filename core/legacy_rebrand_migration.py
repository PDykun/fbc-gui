"""Автоматическая неразрушающая миграция пользовательских данных FBC GUI v2.x → Versto v3.0.

Модуль не зависит от PyQt6, работает исключительно в режиме копирования (исходная папка FBC_GUI
и записи связки ключей FBC_GUI остаются нетронутыми) и никогда не прерывает запуск приложения
при ошибках ввода-вывода.
"""

from __future__ import annotations

import json
import os
import plistlib
import shutil
import sys
from datetime import UTC, datetime

from core.app_identity import (
    KEYRING_SERVICE,
    LEGACY_KEYRING_SERVICE,
    LEGACY_MACOS_AGENT_LABEL,
    LEGACY_USER_DATA_DIR_NAME,
    LEGACY_WINDOWS_RUN_VALUE_NAME,
    MACOS_AGENT_LABEL,
)
from core.autostart import WINDOWS_RUN_KEY_PATH, set_autostart_enabled
from core.config import (
    ALL_STATIC_KEYRING_ACCOUNTS,
    _load_secret_secure,
    _save_secret_secure,
)
from core.fbc_yaml_config import atomic_write_text
from core.logger import get_logger
from core.migration_meta import MIGRATION_META_FILENAME

logger = get_logger("rebrand_migration")

REBRAND_MIGRATION_MARKER = ".migrated_from_fbc_gui.json"
REBRAND_MIGRATION_SCHEMA_VERSION = 1

_STANDARD_FILES = (
    "settings.json",
    "config.yaml",
    "ebook_styles.css",
    "user_state.db",
    "user_state.db-wal",
    "user_state.db-shm",
    "library_cache.sqlite",
    "library_cache.sqlite-wal",
    "library_cache.sqlite-shm",
    "ai_cache.sqlite",
    "ai_cache.sqlite-wal",
    "ai_cache.sqlite-shm",
    "fbc_verified.json",
    ".migration_state.json",
    "fbc",
    "fbc.exe",
)

_STANDARD_DIRS = (
    "presets",
    "fonts",
    "cleaner_rules",
    "vignettes",
    "online_libraries",
    "backups",
)


def _utc_iso_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def resolve_legacy_user_data_dir(
    *,
    sys_platform: str | None = None,
    home_dir: str | None = None,
    appdata: str | None = None,
) -> str:
    """Возвращает стандартный путь каталога пользовательских данных FBC GUI v2.x для текущей ОС."""
    plat = (sys_platform or sys.platform).lower()
    home = os.path.abspath(os.path.expanduser(home_dir or "~"))
    if plat == "darwin":
        return os.path.join(home, "Library", "Application Support", LEGACY_USER_DATA_DIR_NAME)
    if plat.startswith("win") or (sys_platform is None and os.name == "nt"):
        base = appdata if appdata is not None else os.environ.get("APPDATA", home)
        return os.path.join(os.path.abspath(base or home), LEGACY_USER_DATA_DIR_NAME)
    return os.path.join(home, ".config", LEGACY_USER_DATA_DIR_NAME)


def _norm_compare(path: str) -> str:
    return os.path.normcase(os.path.abspath(path))


def _is_within_dir(path: str, base_dir: str) -> bool:
    if not path or not base_dir:
        return False
    try:
        common = os.path.commonpath([os.path.abspath(path), os.path.abspath(base_dir)])
        return _norm_compare(common) == _norm_compare(base_dir)
    except ValueError:
        return False


def _rewrite_path_string(value: str, legacy_dir: str, target_dir: str) -> tuple[str, bool]:
    """Переписывает строковый путь, если он указывает внутрь legacy_dir, не трогая внешние пути."""
    if not isinstance(value, str) or not value:
        return value, False
    legacy_abs = os.path.abspath(legacy_dir)
    target_abs = os.path.abspath(target_dir)

    # Проверяем оба варианта разделителей (POSIX '/' и Windows '\')
    candidates = [
        (legacy_abs, target_abs),
        (legacy_abs.replace("\\", "/"), target_abs.replace("\\", "/")),
        (legacy_abs.replace("/", "\\"), target_abs.replace("/", "\\")),
    ]
    seen: set[tuple[str, str]] = set()
    for old_pref, new_pref in candidates:
        if not old_pref or (old_pref, new_pref) in seen:
            continue
        seen.add((old_pref, new_pref))
        old_clean = old_pref.rstrip("/\\")
        new_clean = new_pref.rstrip("/\\")
        if value == old_clean:
            return new_clean, True
        for sep in ("/", "\\"):
            prefix = old_clean + sep
            if os.name == "nt":
                if value.lower().startswith(prefix.lower()):
                    return new_clean + sep + value[len(prefix) :], True
            elif value.startswith(prefix):
                return new_clean + sep + value[len(prefix) :], True
    return value, False


def _rewrite_json_paths(obj, legacy_dir: str, target_dir: str) -> tuple[object, int]:
    """Рекурсивно переписывает внутренние пути legacy_dir в структуре JSON."""
    if isinstance(obj, str):
        new_val, changed = _rewrite_path_string(obj, legacy_dir, target_dir)
        return new_val, (1 if changed else 0)
    if isinstance(obj, list):
        total = 0
        out = []
        for item in obj:
            new_item, cnt = _rewrite_json_paths(item, legacy_dir, target_dir)
            out.append(new_item)
            total += cnt
        return out, total
    if isinstance(obj, dict):
        total = 0
        out = {}
        for k, v in obj.items():
            new_v, cnt = _rewrite_json_paths(v, legacy_dir, target_dir)
            out[k] = new_v
            total += cnt
        return out, total
    return obj, 0


def _rewrite_copied_config_files(target_dir: str, legacy_dir: str) -> int:
    """Обновляет внутренние абсолютные пути (внутри legacy_dir) в скопированных settings.json, fbc_verified.json и config.yaml."""
    rewritten_total = 0

    for json_name in ("settings.json", "fbc_verified.json"):
        fp = os.path.join(target_dir, json_name)
        if not os.path.isfile(fp):
            continue
        try:
            with open(fp, encoding="utf-8-sig") as fh:
                data = json.load(fh)
            updated, cnt = _rewrite_json_paths(data, legacy_dir, target_dir)
            if cnt > 0:
                atomic_write_text(fp, json.dumps(updated, ensure_ascii=False, indent=2) + "\n")
                rewritten_total += cnt
        except Exception as exc:
            logger.debug("Не удалось обновить пути в %s при миграции: %s", json_name, exc)

    cfg_fp = os.path.join(target_dir, "config.yaml")
    if os.path.isfile(cfg_fp):
        try:
            with open(cfg_fp, encoding="utf-8") as fh:
                raw_yaml = fh.read()
            updated_yaml = raw_yaml
            legacy_abs = os.path.abspath(legacy_dir).rstrip("/\\")
            target_abs = os.path.abspath(target_dir).rstrip("/\\")
            for old_pref, new_pref in (
                (legacy_abs, target_abs),
                (legacy_abs.replace("\\", "/"), target_abs.replace("\\", "/")),
            ):
                if old_pref and old_pref in updated_yaml:
                    rewritten_total += updated_yaml.count(old_pref)
                    updated_yaml = updated_yaml.replace(old_pref, new_pref)
            if updated_yaml != raw_yaml:
                atomic_write_text(cfg_fp, updated_yaml)
        except Exception as exc:
            logger.debug("Не удалось обновить пути в config.yaml при миграции: %s", exc)

    return rewritten_total


def _read_legacy_meta(legacy_dir: str) -> dict:
    meta_path = os.path.join(legacy_dir, MIGRATION_META_FILENAME)
    if not os.path.isfile(meta_path):
        return {}
    try:
        with open(meta_path, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except Exception as exc:
        logger.debug("Не удалось прочитать %s: %s", meta_path, exc)
        return {}


def _copy_if_missing(src: str, dst: str) -> bool:
    """Копирует файл или директорию из src в dst, только если src существует и dst ещё отсутствует."""
    if not src or not os.path.exists(src) or os.path.exists(dst):
        return False
    if os.path.isdir(src):
        shutil.copytree(src, dst, dirs_exist_ok=False)
        return True
    if os.path.isfile(src):
        os.makedirs(os.path.dirname(os.path.abspath(dst)), exist_ok=True)
        shutil.copy2(src, dst)
        return True
    return False


def _migrate_keyring_secrets(legacy_service: str = LEGACY_KEYRING_SERVICE) -> int:
    """Копирует сохранённые секреты из сервиса FBC_GUI в Versto (не удаляя старые записи)."""
    if not legacy_service or legacy_service == KEYRING_SERVICE:
        return 0
    migrated = 0
    for account in ALL_STATIC_KEYRING_ACCOUNTS:
        try:
            existing_new = _load_secret_secure(account, service=KEYRING_SERVICE)
            if existing_new:
                continue
            legacy_val = _load_secret_secure(account, service=legacy_service)
            if legacy_val:
                if _save_secret_secure(account, legacy_val, service=KEYRING_SERVICE):
                    migrated += 1
        except Exception as exc:
            logger.debug("Пропущена миграция секрета %s: %s", account, exc)
    return migrated


def _migrate_os_autostart(
    *,
    sys_platform: str | None = None,
    home_dir: str | None = None,
    winreg_module=None,
    program_args: list[str] | None = None,
) -> bool:
    """Переносит активный автозапуск FBC GUI на Versto и отключает старую запись, чтобы не стартовали оба приложения."""
    plat = (sys_platform or sys.platform).lower()

    if plat == "darwin":
        base_home = os.path.abspath(os.path.expanduser(home_dir or "~"))
        agents_dir = os.path.join(base_home, "Library", "LaunchAgents")
        old_plist = os.path.join(agents_dir, f"{LEGACY_MACOS_AGENT_LABEL}.plist")
        new_plist = os.path.join(agents_dir, f"{MACOS_AGENT_LABEL}.plist")
        if not os.path.isfile(old_plist):
            return False
        try:
            with open(old_plist, "rb") as fh:
                payload = plistlib.load(fh)
            if not isinstance(payload, dict) or not payload.get("ProgramArguments"):
                return False
        except Exception:
            return False

        ok, _ = set_autostart_enabled(
            True,
            platform="darwin",
            macos_plist_path=new_plist,
            program_args=program_args,
        )
        if not ok:
            return False
        try:
            os.remove(old_plist)
        except OSError as exc:
            logger.debug("Не удалось удалить старый LaunchAgent %s: %s", old_plist, exc)
        return True

    if plat.startswith("win"):
        try:
            wr = winreg_module
            if wr is None:
                import winreg as wr
            with wr.OpenKey(wr.HKEY_CURRENT_USER, WINDOWS_RUN_KEY_PATH, 0, wr.KEY_READ) as key:
                old_val, _ = wr.QueryValueEx(key, LEGACY_WINDOWS_RUN_VALUE_NAME)
                if not str(old_val or "").strip():
                    return False
        except (FileNotFoundError, OSError):
            return False

        ok, _ = set_autostart_enabled(
            True,
            platform="win32",
            winreg_module=winreg_module,
            program_args=program_args,
        )
        if not ok:
            return False
        try:
            wr = winreg_module
            if wr is None:
                import winreg as wr
            with wr.OpenKey(wr.HKEY_CURRENT_USER, WINDOWS_RUN_KEY_PATH, 0, wr.KEY_SET_VALUE) as key:
                wr.DeleteValue(key, LEGACY_WINDOWS_RUN_VALUE_NAME)
        except (FileNotFoundError, OSError) as exc:
            logger.debug("Не удалось удалить старую запись Run\\%s: %s", LEGACY_WINDOWS_RUN_VALUE_NAME, exc)
        return True

    return False


def migrate_from_legacy_fbc_gui(
    target_user_data_dir: str,
    *,
    legacy_dir: str | None = None,
    sys_platform: str | None = None,
    home_dir: str | None = None,
    appdata: str | None = None,
    migrate_keyring: bool = True,
    migrate_autostart: bool = True,
    winreg_module=None,
    current_autostart_args: list[str] | None = None,
) -> dict:
    """Выполняет однократную неразрушающую миграцию данных из FBC_GUI в Versto.

    Возвращает словарь-отчёт с ключами:
    ``migrated``, ``reason``, ``source_dir``, ``source_version``, ``copied_items``,
    ``rewritten_paths_count``, ``migrated_secrets_count``, ``autostart_migrated``.
    """
    result = {
        "migrated": False,
        "reason": "",
        "source_dir": "",
        "source_version": "",
        "copied_items": [],
        "rewritten_paths_count": 0,
        "migrated_secrets_count": 0,
        "autostart_migrated": False,
    }

    if not target_user_data_dir:
        result["reason"] = "empty_target"
        return result

    target_abs = os.path.abspath(target_user_data_dir)
    marker_path = os.path.join(target_abs, REBRAND_MIGRATION_MARKER)
    target_settings = os.path.join(target_abs, "settings.json")

    if os.path.isfile(marker_path) or os.path.isfile(target_settings):
        result["reason"] = "already_initialized"
        return result

    src_dir = (
        os.path.abspath(legacy_dir)
        if legacy_dir
        else resolve_legacy_user_data_dir(sys_platform=sys_platform, home_dir=home_dir, appdata=appdata)
    )
    if not os.path.isdir(src_dir) or _norm_compare(src_dir) == _norm_compare(target_abs):
        result["reason"] = "no_legacy_dir"
        return result

    result["source_dir"] = src_dir

    try:
        meta = _read_legacy_meta(src_dir)
        result["source_version"] = str(meta.get("app_version") or "")
        meta_paths = meta.get("paths") if isinstance(meta.get("paths"), dict) else {}

        os.makedirs(target_abs, exist_ok=True)
        copied_items: list[str] = []

        # 1. Копируем файлы, перечисленные в migration_meta.json (только если они внутри src_dir)
        meta_file_targets = (
            ("settings", "settings.json"),
            ("config", "config.yaml"),
            ("css", "ebook_styles.css"),
            ("user_state_db", "user_state.db"),
            ("library_cache_db", "library_cache.sqlite"),
            ("ai_cache_db", "ai_cache.sqlite"),
        )
        for meta_key, dst_name in meta_file_targets:
            raw_src = str(meta_paths.get(meta_key) or "").strip()
            if raw_src and _is_within_dir(raw_src, src_dir) and os.path.isfile(raw_src):
                if _copy_if_missing(raw_src, os.path.join(target_abs, dst_name)):
                    copied_items.append(dst_name)

        meta_dir_targets = (
            ("presets_dir", "presets"),
            ("fonts_dir", "fonts"),
            ("cleaner_rules_dir", "cleaner_rules"),
            ("vignettes_dir", "vignettes"),
            ("online_libraries_dir", "online_libraries"),
            ("backups_dir", "backups"),
        )
        for meta_key, dst_name in meta_dir_targets:
            raw_src = str(meta_paths.get(meta_key) or "").strip()
            if raw_src and _is_within_dir(raw_src, src_dir) and os.path.isdir(raw_src):
                if _copy_if_missing(raw_src, os.path.join(target_abs, dst_name)):
                    copied_items.append(dst_name)

        raw_fbc_cmd = str(meta_paths.get("fbc_cmd") or "").strip()
        if raw_fbc_cmd and _is_within_dir(raw_fbc_cmd, src_dir) and os.path.isfile(raw_fbc_cmd):
            rel_fbc = os.path.relpath(raw_fbc_cmd, src_dir)
            if _copy_if_missing(raw_fbc_cmd, os.path.join(target_abs, rel_fbc)):
                copied_items.append(rel_fbc)

        # 2. Fallback / добор стандартных файлов и папок из src_dir (для v2.x < 2.21 или не перечисленных в meta)
        for fname in _STANDARD_FILES:
            if _copy_if_missing(os.path.join(src_dir, fname), os.path.join(target_abs, fname)):
                copied_items.append(fname)

        for dname in _STANDARD_DIRS:
            if _copy_if_missing(os.path.join(src_dir, dname), os.path.join(target_abs, dname)):
                copied_items.append(dname)

        if not copied_items:
            result["reason"] = "empty_legacy_dir"
            return result

        # 3. Переписываем внутренние абсолютные пути, ведущие внутрь FBC_GUI, на Versto
        rewritten = _rewrite_copied_config_files(target_abs, src_dir)

        # 4. Переносим секреты keyring (FBC_GUI → Versto, без удаления старых записей)
        migrated_secrets = 0
        if migrate_keyring:
            meta_kr = meta.get("keyring") if isinstance(meta.get("keyring"), dict) else {}
            legacy_kr_service = str(meta_kr.get("service") or LEGACY_KEYRING_SERVICE).strip()
            migrated_secrets = _migrate_keyring_secrets(legacy_kr_service)

        # 5. Переносим автозапуск ОС (если был включён для FBC GUI)
        autostart_migrated = False
        if migrate_autostart:
            autostart_migrated = _migrate_os_autostart(
                sys_platform=sys_platform,
                home_dir=home_dir,
                winreg_module=winreg_module,
                program_args=current_autostart_args,
            )

        result.update(
            {
                "migrated": True,
                "reason": "ok",
                "copied_items": copied_items,
                "rewritten_paths_count": rewritten,
                "migrated_secrets_count": migrated_secrets,
                "autostart_migrated": autostart_migrated,
            }
        )

        marker_payload = {
            "schema_version": REBRAND_MIGRATION_SCHEMA_VERSION,
            "migrated_at": _utc_iso_now(),
            "source_dir": src_dir,
            "source_version": result["source_version"],
            "copied_items": copied_items,
            "rewritten_paths_count": rewritten,
            "migrated_secrets_count": migrated_secrets,
            "autostart_migrated": autostart_migrated,
        }
        atomic_write_text(marker_path, json.dumps(marker_payload, ensure_ascii=False, indent=2) + "\n")
        logger.info(
            "Выполнена автомиграция данных FBC GUI → Versto: элементов=%d, путей=%d, секретов=%d, автозапуск=%s",
            len(copied_items),
            rewritten,
            migrated_secrets,
            autostart_migrated,
        )
    except Exception as exc:
        logger.warning("Ошибка автомиграции FBC GUI → Versto (%s): %s", src_dir, exc)
        result["reason"] = f"error: {exc}"

    return result
