"""Настройки приложения, защищённое хранение секретов и фасад совместимости core.config."""

import json
import os
import re
import subprocess
import sys
import time

try:
    import keyring

    HAS_KEYRING = True
except ImportError:
    keyring = None
    HAS_KEYRING = False

from core.app_identity import KEYRING_SERVICE as KEYRING_SERVICE
from core.app_identity import LEGACY_KEYRING_SERVICE as LEGACY_KEYRING_SERVICE
from core.config_defaults import (
    DEFAULT_ONLINE_PATH_TEMPLATE as DEFAULT_ONLINE_PATH_TEMPLATE,
)
from core.config_defaults import (
    DEFAULT_OUTPUT_NAME_TEMPLATE as DEFAULT_OUTPUT_NAME_TEMPLATE,
)
from core.config_defaults import (
    DEFAULT_TITLE_META_TEMPLATE as DEFAULT_TITLE_META_TEMPLATE,
)
from core.config_defaults import (
    DEVICE_PROFILES as DEVICE_PROFILES,
)
from core.config_defaults import (
    LEGACY_DEFAULT_ONLINE_PATH_TEMPLATE as LEGACY_DEFAULT_ONLINE_PATH_TEMPLATE,
)
from core.config_defaults import (
    LEGACY_THEME_MAP as LEGACY_THEME_MAP,
)
from core.config_defaults import (
    UI_MODE_BASIC as UI_MODE_BASIC,
)
from core.config_defaults import (
    UI_MODE_STUDIO as UI_MODE_STUDIO,
)
from core.config_defaults import (
    UI_MODES as UI_MODES,
)
from core.config_defaults import (
    get_default_app_settings as get_default_app_settings,
)
from core.config_defaults import (
    get_default_library_output_dir as get_default_library_output_dir,
)
from core.config_defaults import (
    is_basic_ui_mode as is_basic_ui_mode,
)
from core.config_defaults import (
    is_library_book_item as is_library_book_item,
)
from core.config_defaults import (
    normalize_ui_mode as normalize_ui_mode,
)
from core.config_defaults import (
    resolve_book_output_dir as resolve_book_output_dir,
)
from core.fb2_processor import (
    DEFAULT_FILENAME_TOKENS,
    DEFAULT_LIBRARY_METADATA_POLICY,
    LEGACY_DEFAULT_FILENAME_TOKENS,
    LIBRARY_METADATA_POLICIES,
)
from core.fb2_processor import (
    DEFAULT_OUTPUT_FORMAT as DEFAULT_OUTPUT_FORMAT,
)
from core.fb2_processor import (
    DEFAULT_TITLE_TOKENS as DEFAULT_TITLE_TOKENS,
)
from core.fb2_processor import (
    build_fbc_output_name_template as build_fbc_output_name_template,
)
from core.fbc_yaml_config import (
    _create_yaml as _create_yaml,
)
from core.fbc_yaml_config import (
    _ensure_subblock as _ensure_subblock,
)
from core.fbc_yaml_config import (
    _insert_key_after as _insert_key_after,
)
from core.fbc_yaml_config import (
    _normalize_stylesheet_path as _normalize_stylesheet_path,
)
from core.fbc_yaml_config import (
    _to_bool as _to_bool,
)
from core.fbc_yaml_config import (
    _to_int as _to_int,
)
from core.fbc_yaml_config import (
    _yaml_val_to_str as _yaml_val_to_str,
)
from core.fbc_yaml_config import (
    atomic_write_text as atomic_write_text,
)
from core.fbc_yaml_config import (
    cleanup_stale_temp_dirs as cleanup_stale_temp_dirs,
)
from core.fbc_yaml_config import (
    migrate_fbc_config_192 as migrate_fbc_config_192,
)
from core.fbc_yaml_config import (
    migrate_fbc_config_211 as migrate_fbc_config_211,
)
from core.fbc_yaml_config import (
    sync_settings_from_fbc_config as sync_settings_from_fbc_config,
)
from core.fbc_yaml_config import (
    update_fbc_config_file as update_fbc_config_file,
)
from core.fs_utils import atomic_replace as atomic_replace
from core.i18n import LOCALE, get_theme_choices
from core.logger import get_logger
from core.metadata_lookup import get_default_enabled_providers

KEYRING_SMTP_ACCOUNT = "smtp_password"
KEYRING_GOOGLE_BOOKS_ACCOUNT = "google_books_api_key"
KEYRING_OPDS_ACCOUNT = "opds_password"
KEYRING_COMICVINE_ACCOUNT = "comicvine_api_key"
KEYRING_METRON_ACCOUNT = "metron_password"
KEYRING_REMARKABLE_CLOUD_ACCOUNT = "remarkable_cloud_token"
KEYRING_WEBDAV_ACCOUNT = "webdav_password"
KEYRING_KOREADER_ACCOUNT = "koreader_password"
KEYRING_LAN_SERVER_ACCOUNT = "lan_server_password"
KEYRING_AI_LLM_ACCOUNT = "ai_llm_api_key"
KEYRING_AI_IMAGE_ACCOUNT = "ai_image_api_key"
ALL_STATIC_KEYRING_ACCOUNTS = (
    KEYRING_SMTP_ACCOUNT,
    KEYRING_GOOGLE_BOOKS_ACCOUNT,
    KEYRING_OPDS_ACCOUNT,
    KEYRING_COMICVINE_ACCOUNT,
    KEYRING_METRON_ACCOUNT,
    KEYRING_REMARKABLE_CLOUD_ACCOUNT,
    KEYRING_WEBDAV_ACCOUNT,
    KEYRING_KOREADER_ACCOUNT,
    KEYRING_LAN_SERVER_ACCOUNT,
    KEYRING_AI_LLM_ACCOUNT,
    KEYRING_AI_IMAGE_ACCOUNT,
)
_KEYCHAIN_ACCOUNT_RE = re.compile(r"^[a-z0-9_]+$")

logger = get_logger("config")


def _save_secret_secure(account, secret, *, service=None):
    """Сохраняет секрет в keyring или системной связке ключей macOS (без передачи значения в argv)."""
    if not isinstance(account, str) or not _KEYCHAIN_ACCOUNT_RE.fullmatch(account):
        logger.warning("Отклонён некорректный идентификатор аккаунта секрета: %r", account)
        return False
    target_service = str(service or KEYRING_SERVICE)
    if HAS_KEYRING:
        try:
            if secret:
                keyring.set_password(target_service, account, secret)
            else:
                try:
                    keyring.delete_password(target_service, account)
                except Exception as e:
                    logger.debug("Не удалось удалить пароль из keyring для %s: %s", account, e)
            return True
        except Exception as e:
            logger.warning("Ошибка сохранения секрета (%s) в keyring: %s", account, e)
            if sys.platform != "darwin":
                return False
    if sys.platform == "darwin":
        try:
            if secret:
                sec_hex = str(secret).encode("utf-8").hex()
                cmd_line = (
                    f'add-generic-password -U -a "{account}" '
                    f'-s "{target_service}" -X {sec_hex}\n'
                )
                res = subprocess.run(
                    ["security", "-i"],
                    input=cmd_line,
                    text=True,
                    capture_output=True,
                    check=True,
                    timeout=5,
                )
                stderr_txt = (res.stderr or "").strip()
                if stderr_txt and "error" in stderr_txt.lower():
                    logger.warning("security -i вернул ошибку при сохранении секрета (%s): %s", account, stderr_txt)
                    return False
            else:
                subprocess.run(
                    ["security", "delete-generic-password", "-a", account, "-s", target_service],
                    capture_output=True,
                    timeout=5,
                )
            return True
        except subprocess.TimeoutExpired:
            logger.warning("Таймаут сохранения секрета (%s) в Keychain macOS", account)
            return False
        except Exception as e:
            logger.warning("Ошибка сохранения секрета (%s) в Keychain macOS: %s", account, e)
            return False
    return False


def _load_secret_from_service(account, service_name):
    """Читает секрет из конкретного сервиса keyring / macOS Keychain."""
    if HAS_KEYRING:
        try:
            val = keyring.get_password(service_name, account)
            if val:
                return val
            if sys.platform != "darwin":
                return ""
        except Exception:
            if sys.platform != "darwin":
                return None
    if sys.platform == "darwin":
        try:
            res = subprocess.run(
                ["security", "find-generic-password", "-a", account, "-s", service_name, "-w"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            if res.returncode == 0:
                return res.stdout.rstrip("\r\n")
            return ""
        except subprocess.TimeoutExpired:
            logger.warning("Таймаут чтения секрета (%s) из Keychain macOS", account)
        except Exception as e:
            logger.debug("Ошибка чтения секрета из macOS Keychain для %s: %s", account, e)
    return None


def _load_secret_secure(account, *, service=None, allow_legacy_fallback=True):
    """Загружает секрет из keyring или Keychain macOS (с безопасным fallback-чтением из FBC_GUI)."""
    if not isinstance(account, str) or not _KEYCHAIN_ACCOUNT_RE.fullmatch(account):
        return None
    if service is not None:
        return _load_secret_from_service(account, str(service))
    val = _load_secret_from_service(account, KEYRING_SERVICE)
    if val:
        return val
    if allow_legacy_fallback and LEGACY_KEYRING_SERVICE and LEGACY_KEYRING_SERVICE != KEYRING_SERVICE:
        legacy_val = _load_secret_from_service(account, LEGACY_KEYRING_SERVICE)
        if legacy_val:
            return legacy_val
    return val


def _save_smtp_password_secure(password):
    """Сохраняет SMTP-пароль в keyring или системной связке ключей macOS (без передачи пароля в argv)."""
    return _save_secret_secure(KEYRING_SMTP_ACCOUNT, password)


def _load_smtp_password_secure():
    """Загружает SMTP-пароль из keyring или системной связке ключей macOS."""
    return _load_secret_secure(KEYRING_SMTP_ACCOUNT)


def _save_google_books_key_secure(api_key):
    """Сохраняет API-ключ Google Books в keyring или системной связке ключей macOS."""
    return _save_secret_secure(KEYRING_GOOGLE_BOOKS_ACCOUNT, api_key)


def _load_google_books_key_secure():
    """Загружает API-ключ Google Books из keyring или системной связке ключей macOS."""
    return _load_secret_secure(KEYRING_GOOGLE_BOOKS_ACCOUNT)


def _save_opds_password_secure(password):
    """Сохраняет пароль OPDS в keyring или системной связке ключей macOS."""
    return _save_secret_secure(KEYRING_OPDS_ACCOUNT, password)


def _load_opds_password_secure():
    """Загружает пароль OPDS из keyring или системной связке ключей macOS."""
    return _load_secret_secure(KEYRING_OPDS_ACCOUNT)


def is_secure_password_storage_available():
    """Проверяет, доступно ли системное защищённое хранилище для секретов (keyring или Keychain macOS)."""
    if HAS_KEYRING and keyring is not None:
        try:
            kr = keyring.get_keyring()
            kr_name = type(kr).__name__.lower()
            if "fail" not in kr_name and "null" not in kr_name:
                return True
        except Exception as e:
            logger.debug("Проверка доступности keyring завершилась ошибкой: %s", e)
    if sys.platform == "darwin":
        return True
    return False


_LAST_PLAINTEXT_SECRET_FIELDS = ()


def get_last_plaintext_secret_fields():
    """Возвращает кортеж имён секретных полей, которые не удалось сохранить в защищённое хранилище (оставлены только в памяти сессии)."""
    return _LAST_PLAINTEXT_SECRET_FIELDS


def get_ai_secret_value(app_settings, field_name, env_var=""):
    """Возвращает API-ключ AI из настроек (keyring) или переменной окружения (для Headless Linux/Docker)."""
    val = str((app_settings or {}).get(field_name) or "").strip()
    if val:
        return val
    if env_var:
        return str(os.environ.get(env_var) or "").strip()
    return ""


def save_app_settings(settings_path, app_settings):
    global _LAST_PLAINTEXT_SECRET_FIELDS
    data_to_save = dict(app_settings)
    unsaved_fields = []
    for field_name, saver_fn, label in (
        ("smtp_password", _save_smtp_password_secure, "SMTP-пароль"),
        ("google_books_api_key", _save_google_books_key_secure, "API-ключ Google Books"),
        ("opds_password", _save_opds_password_secure, "пароль OPDS"),
        ("comicvine_api_key", lambda s: _save_secret_secure(KEYRING_COMICVINE_ACCOUNT, s), "API-ключ ComicVine"),
        ("metron_password", lambda s: _save_secret_secure(KEYRING_METRON_ACCOUNT, s), "пароль Metron"),
        ("remarkable_cloud_token", lambda s: _save_secret_secure(KEYRING_REMARKABLE_CLOUD_ACCOUNT, s), "токен reMarkable Cloud"),
        ("webdav_password", lambda s: _save_secret_secure(KEYRING_WEBDAV_ACCOUNT, s), "пароль WebDAV"),
        ("koreader_password", lambda s: _save_secret_secure(KEYRING_KOREADER_ACCOUNT, s), "пароль KOReader"),
        ("lan_server_password", lambda s: _save_secret_secure(KEYRING_LAN_SERVER_ACCOUNT, s), "пароль LAN-сервера"),
        ("ai_llm_api_key", lambda s: _save_secret_secure(KEYRING_AI_LLM_ACCOUNT, s), "API-ключ LLM"),
        ("ai_image_api_key", lambda s: _save_secret_secure(KEYRING_AI_IMAGE_ACCOUNT, s), "API-ключ генератора изображений"),
    ):
        secret_val = data_to_save.get(field_name, "")
        saved_secure = saver_fn(secret_val)
        # Никогда не записываем секреты в открытом виде в settings.json
        data_to_save[field_name] = ""
        if not saved_secure and secret_val:
            unsaved_fields.append(field_name)
            logger.warning(
                "Защищённое хранилище секретов (keyring) недоступно; %s оставлен только в памяти сессии и не записан в settings.json",
                label,
            )
    raw_online = data_to_save.get("online_libraries")
    if isinstance(raw_online, list):
        from core.online_libraries.models import strip_secret_fields

        data_to_save["online_libraries"] = [
            strip_secret_fields(entry) for entry in raw_online if isinstance(entry, dict)
        ]
    _LAST_PLAINTEXT_SECRET_FIELDS = tuple(unsaved_fields)
    try:
        payload = json.dumps(data_to_save, ensure_ascii=False, indent=2)
        atomic_write_text(settings_path, payload)
        return True
    except Exception as e:
        logger.exception("Ошибка сохранения settings.json (%s): %s", settings_path, e)
        return False


_LEGACY_SECRET_BACKUP_RE = re.compile(
    r'("(?:smtp_password|google_books_api_key|opds_password|comicvine_api_key|metron_password|'
    r'remarkable_cloud_token|webdav_password|koreader_password|lan_server_password|'
    r'ai_llm_api_key|ai_image_api_key|password|api_key|token|access_token|refresh_token)"'
    r'\s*:\s*")([^"\\]*(?:\\.[^"\\]*)*)(")',
    re.IGNORECASE,
)


def _backup_corrupt_settings_file(settings_path: str) -> str:
    """Создаёт .corrupt.<ts>.bak с правами 0o600 (POSIX) и маскированием legacy-секретов."""
    ts = int(time.time())
    backup_path = f"{settings_path}.corrupt.{ts}.bak"
    counter = 1
    while os.path.exists(backup_path):
        backup_path = f"{settings_path}.corrupt.{ts}.{counter}.bak"
        counter += 1
    with open(settings_path, "rb") as src_fh:
        raw_bytes = src_fh.read()
    redacted_text = _LEGACY_SECRET_BACKUP_RE.sub(r"\1[REDACTED]\3", raw_bytes.decode("utf-8", errors="replace"))
    out_bytes = redacted_text.encode("utf-8")
    if os.name != "nt":
        fd = os.open(backup_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "wb") as dst_fh:
                dst_fh.write(out_bytes)
                dst_fh.flush()
                try:
                    os.fsync(dst_fh.fileno())
                except OSError:
                    pass
        except Exception:
            try:
                os.remove(backup_path)
            except OSError:
                pass
            raise
        try:
            os.chmod(backup_path, 0o600)
        except OSError:
            pass
    else:
        with open(backup_path, "wb") as dst_fh:
            dst_fh.write(out_bytes)
            dst_fh.flush()
    return backup_path


def load_app_settings(settings_path, app_settings):
    if os.path.exists(settings_path):
        try:
            with open(settings_path, encoding="utf-8-sig") as f:
                data = json.load(f)
            if isinstance(data, dict):
                app_settings.update(data)
            else:
                raise ValueError("settings.json root is not a JSON object")
        except Exception as e:
            logger.warning("Повреждённый settings.json (%s): %s; создаётся резервная копия", settings_path, e)
            try:
                _backup_corrupt_settings_file(settings_path)
            except Exception as bak_err:
                logger.warning("Не удалось создать резервную копию %s: %s", settings_path, bak_err)
        changed = False
        for field_name, saver_fn, loader_fn, label in (
            ("smtp_password", _save_smtp_password_secure, _load_smtp_password_secure, "SMTP-пароль"),
            ("google_books_api_key", _save_google_books_key_secure, _load_google_books_key_secure, "API-ключ Google Books"),
            ("opds_password", _save_opds_password_secure, _load_opds_password_secure, "пароль OPDS"),
            ("comicvine_api_key", lambda s: _save_secret_secure(KEYRING_COMICVINE_ACCOUNT, s), lambda: _load_secret_secure(KEYRING_COMICVINE_ACCOUNT), "API-ключ ComicVine"),
            ("metron_password", lambda s: _save_secret_secure(KEYRING_METRON_ACCOUNT, s), lambda: _load_secret_secure(KEYRING_METRON_ACCOUNT), "пароль Metron"),
            ("remarkable_cloud_token", lambda s: _save_secret_secure(KEYRING_REMARKABLE_CLOUD_ACCOUNT, s), lambda: _load_secret_secure(KEYRING_REMARKABLE_CLOUD_ACCOUNT), "токен reMarkable Cloud"),
            ("webdav_password", lambda s: _save_secret_secure(KEYRING_WEBDAV_ACCOUNT, s), lambda: _load_secret_secure(KEYRING_WEBDAV_ACCOUNT), "пароль WebDAV"),
            ("koreader_password", lambda s: _save_secret_secure(KEYRING_KOREADER_ACCOUNT, s), lambda: _load_secret_secure(KEYRING_KOREADER_ACCOUNT), "пароль KOReader"),
            ("lan_server_password", lambda s: _save_secret_secure(KEYRING_LAN_SERVER_ACCOUNT, s), lambda: _load_secret_secure(KEYRING_LAN_SERVER_ACCOUNT), "пароль LAN-сервера"),
            ("ai_llm_api_key", lambda s: _save_secret_secure(KEYRING_AI_LLM_ACCOUNT, s), lambda: _load_secret_secure(KEYRING_AI_LLM_ACCOUNT), "API-ключ LLM"),
            ("ai_image_api_key", lambda s: _save_secret_secure(KEYRING_AI_IMAGE_ACCOUNT, s), lambda: _load_secret_secure(KEYRING_AI_IMAGE_ACCOUNT), "API-ключ генератора изображений"),
        ):
            legacy_val = app_settings.get(field_name, "")
            if legacy_val:
                if saver_fn(legacy_val):
                    changed = True
                else:
                    logger.warning(
                        "Не удалось перенести legacy-секрет (%s) в защищённое хранилище; "
                        "значение удаляется из settings.json и остаётся только в памяти текущей сессии",
                        label,
                    )
                    # Перезаписываем settings.json, чтобы не оставлять plaintext-секрет молча на диске
                    changed = True
            else:
                sec_val = loader_fn()
                if sec_val:
                    app_settings[field_name] = sec_val
        raw_provs = app_settings.get("metadata_providers")
        if not isinstance(raw_provs, list):
            eff_lang = app_settings.get("language") or LOCALE.detect_system_language()
            app_settings["metadata_providers"] = list(get_default_enabled_providers(eff_lang))
            changed = True
        raw_watch = app_settings.get("watch_folders")
        if not isinstance(raw_watch, list):
            app_settings["watch_folders"] = []
            changed = True
        raw_online_libs = app_settings.get("online_libraries")
        if not isinstance(raw_online_libs, list):
            app_settings["online_libraries"] = []
            changed = True
        else:
            from core.online_libraries.models import strip_secret_fields

            cleaned_online = [strip_secret_fields(e) for e in raw_online_libs if isinstance(e, dict)]
            if cleaned_online != raw_online_libs:
                app_settings["online_libraries"] = cleaned_online
                changed = True
        if not isinstance(app_settings.get("online_libraries_dir"), str):
            app_settings["online_libraries_dir"] = ""
            changed = True
        raw_online_tpl = app_settings.get("online_libraries_path_template")
        if (
            not isinstance(raw_online_tpl, str)
            or not raw_online_tpl.strip()
            or raw_online_tpl.strip() == LEGACY_DEFAULT_ONLINE_PATH_TEMPLATE
        ):
            app_settings["online_libraries_path_template"] = DEFAULT_ONLINE_PATH_TEMPLATE
            changed = True
        if str(app_settings.get("online_libraries_sidebar_collapsed", "false")).strip().lower() not in ("true", "false"):
            app_settings["online_libraries_sidebar_collapsed"] = "false"
            changed = True
        raw_active_src = app_settings.get("online_libraries_active_source", "")
        if not isinstance(raw_active_src, str):
            app_settings["online_libraries_active_source"] = ""
            changed = True
        elif raw_active_src != raw_active_src.strip():
            app_settings["online_libraries_active_source"] = raw_active_src.strip()
            changed = True
        raw_lib_meta_policy = str(app_settings.get("library_metadata_policy", DEFAULT_LIBRARY_METADATA_POLICY)).strip().lower()
        if raw_lib_meta_policy not in LIBRARY_METADATA_POLICIES:
            app_settings["library_metadata_policy"] = DEFAULT_LIBRARY_METADATA_POLICY
            changed = True
        elif raw_lib_meta_policy != app_settings.get("library_metadata_policy"):
            app_settings["library_metadata_policy"] = raw_lib_meta_policy
            changed = True
        raw_hidden_cols = app_settings.get("converter_hidden_columns")
        if not isinstance(raw_hidden_cols, list):
            app_settings["converter_hidden_columns"] = []
            changed = True
        raw_bindings = app_settings.get("device_preset_bindings")
        if not isinstance(raw_bindings, dict):
            app_settings["device_preset_bindings"] = {}
            changed = True
        else:
            cleaned_bindings = {
                str(k).strip(): str(v).strip()
                for k, v in raw_bindings.items()
                if str(k or "").strip() and str(v or "").strip()
            }
            if cleaned_bindings != raw_bindings:
                app_settings["device_preset_bindings"] = cleaned_bindings
                changed = True
        for layout_key in (
            "window_geometry",
            "converter_header_state",
            "library_main_splitter_state",
            "library_right_splitter_state",
            "styles_preview_splitter_state",
        ):
            if not isinstance(app_settings.get(layout_key), str):
                app_settings[layout_key] = ""
                changed = True
        if (
            app_settings.get("filename_mode", "default") == "default"
            and app_settings.get("filename_tokens") == LEGACY_DEFAULT_FILENAME_TOKENS
        ):
            app_settings["filename_tokens"] = [dict(t) for t in DEFAULT_FILENAME_TOKENS]
            changed = True
        if app_settings.get("title_template_mode") not in ("filename", "custom"):
            app_settings["title_template_mode"] = "filename"
            changed = True
        valid_keys = {val for _, val in get_theme_choices()}
        raw_theme = app_settings.get("theme", "Modern")
        if raw_theme in ("Auto", "Авто"):
            if app_settings.get("theme_mode") not in ("auto", "light", "dark"):
                app_settings["theme_mode"] = "auto"
            fam = app_settings.get("theme_family", "Modern")
            app_settings["theme"] = fam if fam in valid_keys else "Modern"
            changed = True
        elif raw_theme in ("Midnight", "macOS Dark", "Tuck Midnight") and "theme_mode" not in app_settings:
            app_settings["theme_mode"] = "dark"
            app_settings["theme_family"] = "Golden"
            changed = True
        elif raw_theme in ("Light", "macOS Light") and "theme_mode" not in app_settings:
            app_settings["theme_mode"] = "light"
            app_settings["theme_family"] = "Golden"
            changed = True
        elif raw_theme == "Nordic Slate":
            app_settings["theme_family"] = "Modern"
            changed = True

        mapped_theme = LEGACY_THEME_MAP.get(app_settings.get("theme", "Modern"), app_settings.get("theme", "Modern"))
        if mapped_theme not in valid_keys:
            mapped_theme = app_settings.get("theme_family") if app_settings.get("theme_family") in valid_keys else "Modern"
        if mapped_theme != app_settings.get("theme"):
            app_settings["theme"] = mapped_theme
            changed = True

        if app_settings.get("theme_family") not in valid_keys:
            app_settings["theme_family"] = mapped_theme if mapped_theme in valid_keys else "Modern"
            changed = True
        if app_settings.get("theme_mode") not in ("auto", "light", "dark"):
            app_settings["theme_mode"] = "auto"
            changed = True

        norm_ui_mode = normalize_ui_mode(app_settings.get("ui_mode"), default=UI_MODE_STUDIO)
        if app_settings.get("ui_mode") != norm_ui_mode:
            app_settings["ui_mode"] = norm_ui_mode
            changed = True
        raw_onboard = str(app_settings.get("onboarding_completed", "false")).strip().lower()
        norm_onboard = "true" if raw_onboard in ("true", "1", "yes") else "false"
        if app_settings.get("onboarding_completed") != norm_onboard:
            app_settings["onboarding_completed"] = norm_onboard
            changed = True

        available_langs = {code for _, code in LOCALE.discover_locales()}
        lang = app_settings.get("language", "")
        if not lang or lang not in available_langs:
            app_settings["language"] = LOCALE.detect_system_language()
            changed = True

        if changed:
            save_app_settings(settings_path, app_settings)
    else:
        detected_lang = LOCALE.detect_system_language()
        app_settings["language"] = detected_lang
        app_settings["metadata_providers"] = list(get_default_enabled_providers(detected_lang))
        save_app_settings(settings_path, app_settings)
