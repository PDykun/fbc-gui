"""Механизм версионированных миграций и 3-Way обогащения пресетов и настроек при обновлении FBC GUI."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import shutil
from dataclasses import dataclass, field

from core.config import (
    DEFAULT_ONLINE_PATH_TEMPLATE,
    DEVICE_PROFILES,
    LEGACY_DEFAULT_ONLINE_PATH_TEMPLATE,
    atomic_write_text,
    update_fbc_config_file,
)
from core.css_preview import get_default_css_ui_state, get_monochrome_css_ui_state
from core.fs_utils import normalize_nfc
from core.logger import get_logger
from core.presets import (
    PRESET_FILE_EXT,
    extract_preset_settings,
    sanitize_preset_css,
)
from core.version import __build__ as CURRENT_APP_BUILD

logger = get_logger("migrations")

MIGRATION_STATE_FILENAME = ".migration_state.json"
MIGRATION_STATE_SCHEMA = 1
MAX_BACKUP_BUILDS = 5

BW_IMAGE_PROFILES = frozenset({"eink_bw", "eink_bw_16_dither"})
BW_DEVICE_PROFILES = frozenset(
    k for k, v in DEVICE_PROFILES.items() if v.get("image_color_profile") in BW_IMAGE_PROFILES
)


def _sha256_text(text: str) -> str:
    return hashlib.sha256(str(text or "").encode("utf-8")).hexdigest()


@dataclass
class EnrichedFileEntry:
    """Описание изменений, применённых к одному пользовательскому файлу при обновлении."""

    path: str
    display_name: str
    category: str  # "builtin_preset" | "custom_preset" | "settings" | "config"
    added_keys: list[str] = field(default_factory=list)
    updated_keys: list[str] = field(default_factory=list)
    conflict_keys: list[str] = field(default_factory=list)
    migration_ids: list[str] = field(default_factory=list)

    @property
    def has_changes(self) -> bool:
        return bool(self.added_keys or self.updated_keys or self.migration_ids)


@dataclass
class MigrationReport:
    """Сводный отчёт о миграциях и обогащении файлов при запуске приложения."""

    from_build: int = 0
    to_build: int = 0
    backup_dir: str = ""
    copied_presets: list[str] = field(default_factory=list)
    enriched_files: list[EnrichedFileEntry] = field(default_factory=list)
    applied_migrations: list[str] = field(default_factory=list)
    failed_migrations: list[str] = field(default_factory=list)

    def get_or_create_entry(self, path: str, display_name: str, category: str) -> EnrichedFileEntry:
        norm = os.path.normcase(os.path.abspath(path))
        for entry in self.enriched_files:
            if os.path.normcase(os.path.abspath(entry.path)) == norm:
                return entry
        entry = EnrichedFileEntry(path=path, display_name=display_name, category=category)
        self.enriched_files.append(entry)
        return entry

    def active_entries(self) -> list[EnrichedFileEntry]:
        return [e for e in self.enriched_files if e.has_changes or e.conflict_keys]

    def has_user_visible_changes(self) -> bool:
        """Возвращает True, если хотя бы один существующий пользовательский файл был обогащён."""
        return any(e.has_changes for e in self.enriched_files)

    def format_summary(self, translator) -> str:
        changed = [e for e in self.enriched_files if e.has_changes]
        return translator("migration.toast_summary", count=len(changed))

    def format_details(self, translator) -> str:
        lines = [translator("migration.details_header")]
        for entry in self.active_entries():
            parts = []
            if entry.added_keys:
                keys_str = ", ".join(entry.added_keys[:6])
                if len(entry.added_keys) > 6:
                    keys_str += f" (+{len(entry.added_keys) - 6})"
                parts.append(translator("migration.item_added", keys=keys_str))
            if entry.updated_keys:
                keys_str = ", ".join(entry.updated_keys[:6])
                if len(entry.updated_keys) > 6:
                    keys_str += f" (+{len(entry.updated_keys) - 6})"
                parts.append(translator("migration.item_updated", keys=keys_str))
            if entry.conflict_keys:
                keys_str = ", ".join(entry.conflict_keys[:6])
                if len(entry.conflict_keys) > 6:
                    keys_str += f" (+{len(entry.conflict_keys) - 6})"
                parts.append(translator("migration.item_conflicts", keys=keys_str))
            if parts:
                lines.append(f"• {entry.display_name}: " + "; ".join(parts))
        if self.backup_dir and os.path.isdir(self.backup_dir):
            lines.append("")
            lines.append(translator("migration.details_backup", path=self.backup_dir))
        return "\n".join(lines)


def three_way_merge_dicts(
    base: dict | None,
    local: dict,
    target: dict,
    *,
    prefix: str = "",
) -> tuple[dict, list[str], list[str], list[str]]:
    """
    Рекурсивное трёхстороннее слияние (Base / Local / Target) для словарей настроек.

    Возвращает кортеж (merged, added_keys, updated_keys, conflict_keys):
    - новый ключ в target -> добавляется в local (added_keys);
    - эталон изменился (base != target), пользователь не трогал (local == base) -> обновляется до target (updated_keys);
    - эталон изменился (base != target), пользователь менял (local != base) -> сохраняется local (conflict_keys);
    - эталон не менялся (base == target) -> сохраняется local.
    """
    merged = copy.deepcopy(local) if isinstance(local, dict) else {}
    added: list[str] = []
    updated: list[str] = []
    conflicts: list[str] = []

    base_is_dict = isinstance(base, dict)

    for key, t_val in (target or {}).items():
        full_key = f"{prefix}.{key}" if prefix else str(key)
        in_local = key in merged
        in_base = base_is_dict and (key in base)

        if not in_local:
            # Если ключ был в прошлом эталоне, но пользователь явно удалил его — уважаем удаление.
            if in_base:
                continue
            merged[key] = copy.deepcopy(t_val)
            added.append(full_key)
            continue

        l_val = merged[key]
        if isinstance(l_val, dict) and isinstance(t_val, dict):
            sub_base = base.get(key) if (in_base and isinstance(base.get(key), dict)) else None
            sub_merged, sub_add, sub_upd, sub_conf = three_way_merge_dicts(
                sub_base,
                l_val,
                t_val,
                prefix=full_key,
            )
            merged[key] = sub_merged
            added.extend(sub_add)
            updated.extend(sub_upd)
            conflicts.extend(sub_conf)
            continue

        if l_val == t_val:
            continue

        if in_base:
            b_val = base[key]
            if b_val == t_val:
                # Эталон не менялся — сохраняем пользовательскую правку.
                continue
            if l_val == b_val:
                # Пользователь не трогал ключ, а эталон обновился — тихо обновляем.
                merged[key] = copy.deepcopy(t_val)
                updated.append(full_key)
            else:
                # И эталон, и пользователь изменили ключ — побеждает пользователь.
                conflicts.append(full_key)
        # Если base отсутствует (первый запуск с новой системой), существующее значение пользователя не трогаем.

    return merged, added, updated, conflicts


def load_migration_state(user_data_dir: str) -> dict:
    """Читает .migration_state.json из user_data_dir (или возвращает пустое состояние)."""
    default_state = {
        "schema_version": MIGRATION_STATE_SCHEMA,
        "last_migrated_build": 0,
        "applied_migrations": [],
        "builtin_preset_baselines": {},
    }
    if not user_data_dir:
        return default_state
    state_path = os.path.join(user_data_dir, MIGRATION_STATE_FILENAME)
    if not os.path.isfile(state_path):
        return default_state
    try:
        with open(state_path, encoding="utf-8") as fh:
            raw = json.load(fh)
        if not isinstance(raw, dict):
            return default_state
        out = dict(default_state)
        out["last_migrated_build"] = int(raw.get("last_migrated_build") or 0)
        applied = raw.get("applied_migrations")
        out["applied_migrations"] = [str(m) for m in applied if isinstance(m, str)] if isinstance(applied, list) else []
        baselines = raw.get("builtin_preset_baselines")
        out["builtin_preset_baselines"] = baselines if isinstance(baselines, dict) else {}
        return out
    except Exception as e:
        logger.warning("Не удалось прочитать %s: %s", state_path, e)
        return default_state


def save_migration_state(user_data_dir: str, state: dict) -> bool:
    if not user_data_dir:
        return False
    state_path = os.path.join(user_data_dir, MIGRATION_STATE_FILENAME)
    try:
        os.makedirs(user_data_dir, exist_ok=True)
        payload = json.dumps(state, ensure_ascii=False, indent=2) + "\n"
        atomic_write_text(state_path, payload)
        return True
    except Exception as e:
        logger.warning("Не удалось сохранить %s: %s", state_path, e)
        return False


def rotate_migration_backups(backups_root: str, max_keep: int = MAX_BACKUP_BUILDS) -> None:
    """Удаляет старые каталоги резервных копий миграций, оставляя последние max_keep сборок."""
    if not backups_root or not os.path.isdir(backups_root):
        return
    try:
        dirs = []
        for entry in os.scandir(backups_root):
            if entry.is_dir(follow_symlinks=False) and entry.name.startswith("build_"):
                dirs.append((entry.stat(follow_symlinks=False).st_mtime, entry.path))
        dirs.sort(key=lambda x: x[0], reverse=True)
        for _, old_path in dirs[max(1, int(max_keep)) :]:
            shutil.rmtree(old_path, ignore_errors=True)
    except OSError as e:
        logger.debug("Не удалось выполнить ротацию бэкапов миграций: %s", e)


class _BackupManager:
    """Лениво создаёт резервные копии изменяемых файлов перед миграцией (не более 1 раза на файл за запуск)."""

    def __init__(self, user_data_dir: str, from_build: int, to_build: int):
        self.user_data_dir = os.path.abspath(user_data_dir)
        tag = f"build_{from_build}_to_{to_build}" if from_build else f"build_pre_{to_build}"
        self.backups_root = os.path.join(self.user_data_dir, "backups")
        self.backup_dir = os.path.join(self.backups_root, tag)
        self._backed_up: set[str] = set()
        self.created_any = False

    def backup(self, filepath: str) -> str | None:
        if not filepath or not os.path.isfile(filepath):
            return None
        abs_fp = os.path.abspath(filepath)
        norm = os.path.normcase(abs_fp)
        if norm in self._backed_up:
            return None
        try:
            rel = os.path.relpath(abs_fp, self.user_data_dir)
            if rel.startswith(".."):
                rel = os.path.basename(abs_fp)
            dst = os.path.join(self.backup_dir, rel)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            if not os.path.exists(dst):
                shutil.copy2(abs_fp, dst)
            self._backed_up.add(norm)
            self.created_any = True
            return dst
        except Exception as e:
            logger.debug("Не удалось создать бэкап %s перед миграцией: %s", filepath, e)
            return None

    def finalize(self) -> str:
        if self.created_any:
            rotate_migration_backups(self.backups_root)
            return self.backup_dir
        return ""


@dataclass
class MigrationContext:
    user_data_dir: str
    presets_dir: str
    bundled_presets_dir: str
    settings_path: str
    fbc_config_path: str
    css_path: str
    from_build: int
    to_build: int
    report: MigrationReport
    _backup_mgr: _BackupManager

    def backup_file(self, filepath: str) -> str | None:
        return self._backup_mgr.backup(filepath)


_MIGRATION_REGISTRY: list[tuple[str, object]] = []


def register_migration(migration_id: str):
    """Регистрирует одноразовую версионированную миграцию в глобальном реестре."""

    def _decorator(fn):
        _MIGRATION_REGISTRY.append((str(migration_id), fn))
        return fn

    return _decorator


def _is_bw_settings(settings: dict) -> bool:
    if not isinstance(settings, dict):
        return False
    img_prof = str(settings.get("image_color_profile") or "").strip().lower()
    if img_prof in BW_IMAGE_PROFILES:
        return True
    dev_prof = str(settings.get("device_profile") or "").strip().lower()
    return dev_prof in BW_DEVICE_PROFILES and img_prof in ("", "none", "eink_bw", "eink_bw_16_dither")


@register_migration("284_bw_grayscale_luma")
def _migrate_bw_grayscale_luma(ctx: MigrationContext) -> None:
    """
    Включает grayscale='luma' для всех чёрно-белых E Ink пресетов (встроенных и личных),
    а также для settings.json / config.yaml, если активен ч/б E Ink профиль.
    """
    # 1. Все пресеты в presets_dir (включая личные пользовательские)
    if ctx.presets_dir and os.path.isdir(ctx.presets_dir):
        for fname in sorted(os.listdir(ctx.presets_dir)):
            if not fname.lower().endswith(PRESET_FILE_EXT):
                continue
            fp = os.path.join(ctx.presets_dir, fname)
            if not os.path.isfile(fp):
                continue
            try:
                with open(fp, encoding="utf-8") as fh:
                    data = json.load(fh)
            except (OSError, json.JSONDecodeError) as e:
                logger.debug("Пропущен пресет %s при миграции grayscale: %s", fname, e)
                continue
            if not isinstance(data, dict) or not isinstance(data.get("settings"), dict):
                continue
            st = data["settings"]
            if _is_bw_settings(st) and str(st.get("grayscale") or "none").strip().lower() == "none":
                ctx.backup_file(fp)
                st["grayscale"] = "luma"
                atomic_write_text(fp, json.dumps(data, ensure_ascii=False, indent=2))
                is_builtin = bool(
                    ctx.bundled_presets_dir
                    and os.path.isfile(os.path.join(ctx.bundled_presets_dir, fname))
                )
                entry = ctx.report.get_or_create_entry(
                    fp,
                    str(data.get("name") or fname),
                    "builtin_preset" if is_builtin else "custom_preset",
                )
                if "grayscale" not in entry.updated_keys:
                    entry.updated_keys.append("grayscale")
                if "284_bw_grayscale_luma" not in entry.migration_ids:
                    entry.migration_ids.append("284_bw_grayscale_luma")

    # 2. settings.json (+ синхронизация config.yaml)
    if ctx.settings_path and os.path.isfile(ctx.settings_path):
        try:
            with open(ctx.settings_path, encoding="utf-8-sig") as fh:
                st_data = json.load(fh)
        except json.JSONDecodeError as e:
            logger.warning("Повреждён settings.json при миграции grayscale (%s): %s", ctx.settings_path, e)
            st_data = None
        if isinstance(st_data, dict):
            if _is_bw_settings(st_data) and str(st_data.get("grayscale") or "none").strip().lower() == "none":
                ctx.backup_file(ctx.settings_path)
                st_data["grayscale"] = "luma"
                atomic_write_text(ctx.settings_path, json.dumps(st_data, ensure_ascii=False, indent=2))
                entry = ctx.report.get_or_create_entry(ctx.settings_path, "settings.json", "settings")
                if "grayscale" not in entry.updated_keys:
                    entry.updated_keys.append("grayscale")
                if "284_bw_grayscale_luma" not in entry.migration_ids:
                    entry.migration_ids.append("284_bw_grayscale_luma")
                if ctx.fbc_config_path and os.path.isfile(ctx.fbc_config_path):
                    ctx.backup_file(ctx.fbc_config_path)
                    update_fbc_config_file(ctx.fbc_config_path, ctx.css_path, st_data)


@register_migration("285_split_ai_service_toggles")
def _migrate_split_ai_service_toggles(ctx: MigrationContext) -> None:
    """
    Для пользователей, у которых ранее был включён общий флаг ai_enabled='true',
    автоматически включает раздельные выключатели только для тех AI-сервисов,
    которые были реально настроены (LLM / генерация обложек / TTS).
    """
    if not ctx.settings_path or not os.path.isfile(ctx.settings_path):
        return
    try:
        with open(ctx.settings_path, encoding="utf-8-sig") as fh:
            st_data = json.load(fh)
    except json.JSONDecodeError as e:
        logger.warning("Повреждён settings.json при миграции AI-переключателей (%s): %s", ctx.settings_path, e)
        return
    if not isinstance(st_data, dict):
        return

    if str(st_data.get("ai_enabled", "false")).strip().lower() != "true":
        return

    from core.ai.client import DEFAULT_IMAGE_URLS
    from core.ai.tts import DEFAULT_TTS_URLS

    changed_keys: list[str] = []

    if "ai_llm_enabled" not in st_data:
        has_llm = bool(str(st_data.get("ai_llm_model") or "").strip())
        st_data["ai_llm_enabled"] = "true" if has_llm else "false"
        changed_keys.append("ai_llm_enabled")

    if "ai_image_enabled" not in st_data:
        img_prov = str(st_data.get("ai_image_provider") or "comfyui").strip().lower()
        img_url = str(st_data.get("ai_image_base_url") or "").strip()
        has_img = bool(
            str(st_data.get("ai_image_model") or "").strip()
            or str(st_data.get("ai_image_api_key") or "").strip()
            or (img_url and img_url not in DEFAULT_IMAGE_URLS.values())
            or img_prov != "comfyui"
        )
        st_data["ai_image_enabled"] = "true" if has_img else "false"
        changed_keys.append("ai_image_enabled")

    if "ai_tts_enabled" not in st_data:
        tts_eng = str(st_data.get("ai_tts_engine") or "kokoro").strip().lower()
        tts_url = str(st_data.get("ai_tts_base_url") or "").strip()
        has_tts = bool(
            str(st_data.get("ai_tts_voice") or "").strip()
            or str(st_data.get("ai_tts_model") or "").strip()
            or str(st_data.get("ai_tts_voice_profile") or "").strip()
            or (tts_url and tts_url not in DEFAULT_TTS_URLS.values())
            or tts_eng != "kokoro"
        )
        st_data["ai_tts_enabled"] = "true" if has_tts else "false"
        changed_keys.append("ai_tts_enabled")

    if changed_keys:
        ctx.backup_file(ctx.settings_path)
        atomic_write_text(ctx.settings_path, json.dumps(st_data, ensure_ascii=False, indent=2))
        entry = ctx.report.get_or_create_entry(ctx.settings_path, "settings.json", "settings")
        for k in changed_keys:
            if k not in entry.added_keys:
                entry.added_keys.append(k)
        if "285_split_ai_service_toggles" not in entry.migration_ids:
            entry.migration_ids.append("285_split_ai_service_toggles")


@register_migration("383_online_libraries_default_path_template")
def _migrate_online_libraries_default_path_template(ctx: MigrationContext) -> None:
    """
    Однократно обновляет устаревший шаблон пути библиотек по умолчанию
    ({author}/{series}/{serno} - {title}) на новый ({author_last} {author_first} {author_middle}/...)
    в settings.json и у ранее добавленных библиотек, не затрагивая пользовательские шаблоны.
    """
    if not ctx.settings_path or not os.path.isfile(ctx.settings_path):
        return
    try:
        with open(ctx.settings_path, encoding="utf-8-sig") as fh:
            st_data = json.load(fh)
    except json.JSONDecodeError as e:
        logger.warning("Повреждён settings.json при миграции шаблона библиотек (%s): %s", ctx.settings_path, e)
        return
    if not isinstance(st_data, dict):
        return

    updated_keys: list[str] = []
    raw_global = st_data.get("online_libraries_path_template")
    if isinstance(raw_global, str) and raw_global.strip() == LEGACY_DEFAULT_ONLINE_PATH_TEMPLATE:
        st_data["online_libraries_path_template"] = DEFAULT_ONLINE_PATH_TEMPLATE
        updated_keys.append("online_libraries_path_template")

    raw_libs = st_data.get("online_libraries")
    if isinstance(raw_libs, list):
        lib_updated = False
        for item in raw_libs:
            if not isinstance(item, dict):
                continue
            raw_tpl = item.get("path_template")
            if isinstance(raw_tpl, str) and raw_tpl.strip() == LEGACY_DEFAULT_ONLINE_PATH_TEMPLATE:
                item["path_template"] = DEFAULT_ONLINE_PATH_TEMPLATE
                lib_updated = True
        if lib_updated:
            updated_keys.append("online_libraries.path_template")

    if updated_keys:
        ctx.backup_file(ctx.settings_path)
        atomic_write_text(ctx.settings_path, json.dumps(st_data, ensure_ascii=False, indent=2))
        entry = ctx.report.get_or_create_entry(ctx.settings_path, "settings.json", "settings")
        for k in updated_keys:
            if k not in entry.updated_keys:
                entry.updated_keys.append(k)
        if "383_online_libraries_default_path_template" not in entry.migration_ids:
            entry.migration_ids.append("383_online_libraries_default_path_template")


@register_migration("448_existing_user_skip_onboarding")
def _migrate_existing_user_skip_onboarding(ctx: MigrationContext) -> None:
    """
    Для существующих установок (где settings.json уже был на диске до обновления)
    проставляет onboarding_completed='true' и ui_mode='studio' без показа мастера.
    Для чистых установок файл settings.json ещё не создан, поэтому мастер запустится.
    """
    if not ctx.settings_path or not os.path.isfile(ctx.settings_path):
        return
    try:
        with open(ctx.settings_path, encoding="utf-8-sig") as fh:
            st_data = json.load(fh)
    except json.JSONDecodeError as e:
        logger.warning("Повреждён settings.json при миграции онбординга (%s): %s", ctx.settings_path, e)
        return
    if not isinstance(st_data, dict):
        return

    changed = False
    if "onboarding_completed" not in st_data:
        st_data["onboarding_completed"] = "true"
        changed = True
    if "ui_mode" not in st_data:
        st_data["ui_mode"] = "studio"
        changed = True
    if changed:
        atomic_write_text(ctx.settings_path, json.dumps(st_data, ensure_ascii=False, indent=2))


def _sync_builtin_presets_3way(
    bundled_dir: str,
    presets_dir: str,
    baselines: dict,
    backup_mgr: _BackupManager,
    report: MigrationReport,
) -> dict:
    """
    Синхронизирует встроенные пресеты из bundled_dir в presets_dir с 3-Way Deep Merge
    (включая вложенные словари css_ui_state и cover_studio_spec и умное обновление css_content).
    Возвращает обновлённый словарь baselines.
    """
    new_baselines = copy.deepcopy(baselines) if isinstance(baselines, dict) else {}
    if not bundled_dir or not presets_dir or not os.path.isdir(bundled_dir):
        return new_baselines
    os.makedirs(presets_dir, exist_ok=True)

    for fname in sorted(os.listdir(bundled_dir)):
        if not fname.lower().endswith(PRESET_FILE_EXT):
            continue
        src_fp = os.path.join(bundled_dir, fname)
        dst_fp = os.path.join(presets_dir, fname)
        if not os.path.isfile(src_fp):
            continue
        try:
            with open(src_fp, encoding="utf-8") as sf:
                src_raw = sf.read()
                src_data = json.loads(src_raw)
        except Exception as e:
            logger.debug("Пропущен некорректный эталонный пресет %s: %s", fname, e)
            continue
        if not isinstance(src_data, dict):
            continue

        target_settings = extract_preset_settings(src_data.get("settings") or {})
        target_css = sanitize_preset_css(src_data.get("css_content") or "")
        target_css_sha = _sha256_text(target_css)
        preset_name = str(src_data.get("name") or fname)

        # Новый встроенный пресет (или чистая установка) — просто копируем
        if not os.path.exists(dst_fp):
            atomic_write_text(dst_fp, src_raw)
            report.copied_presets.append(preset_name)
            new_baselines[fname] = {
                "settings": copy.deepcopy(target_settings),
                "css_sha256": target_css_sha,
            }
            continue

        # Существующий пресет пользователя — выполняем 3-Way Deep Merge
        try:
            with open(dst_fp, encoding="utf-8") as df:
                dst_data = json.load(df)
        except Exception as e:
            logger.debug("Пропущен повреждённый пользовательский пресет %s: %s", fname, e)
            continue
        if not isinstance(dst_data, dict) or not isinstance(dst_data.get("settings"), dict):
            continue

        base_entry = new_baselines.get(fname) if isinstance(new_baselines.get(fname), dict) else None
        base_settings = base_entry.get("settings") if isinstance(base_entry, dict) else None
        base_css_sha = base_entry.get("css_sha256") if isinstance(base_entry, dict) else None

        local_settings = dst_data["settings"]
        merged_settings, added, updated, conflicts = three_way_merge_dicts(
            base_settings,
            local_settings,
            target_settings,
        )

        local_css = str(dst_data.get("css_content") or "")
        local_css_sha = _sha256_text(local_css)
        css_changed = False
        if base_css_sha and target_css_sha != base_css_sha:
            if local_css_sha == base_css_sha:
                dst_data["css_content"] = target_css
                updated.append("css_content")
                css_changed = True
            elif local_css_sha != target_css_sha:
                conflicts.append("css_content")

        if added or updated or css_changed:
            backup_mgr.backup(dst_fp)
            dst_data["settings"] = merged_settings
            atomic_write_text(dst_fp, json.dumps(dst_data, ensure_ascii=False, indent=2))

        if added or updated or conflicts:
            entry = report.get_or_create_entry(dst_fp, str(dst_data.get("name") or preset_name), "builtin_preset")
            for k in added:
                if k not in entry.added_keys:
                    entry.added_keys.append(k)
            for k in updated:
                if k not in entry.updated_keys:
                    entry.updated_keys.append(k)
            for k in conflicts:
                if k not in entry.conflict_keys:
                    entry.conflict_keys.append(k)

        new_baselines[fname] = {
            "settings": copy.deepcopy(target_settings),
            "css_sha256": target_css_sha,
        }

    return new_baselines


def _enrich_custom_presets(
    bundled_dir: str,
    presets_dir: str,
    backup_mgr: _BackupManager,
    report: MigrationReport,
) -> None:
    """
    Обогащает личные (пользовательские) пресеты отсутствующими новыми ключами
    из соответствующего DEVICE_PROFILES[device_profile] и эталонного css_ui_state,
    никогда не перезаписывая существующие значения пользователя.
    """
    if not presets_dir or not os.path.isdir(presets_dir):
        return
    builtin_names = set()
    if bundled_dir and os.path.isdir(bundled_dir):
        builtin_names = {
            normalize_nfc(f).lower() for f in os.listdir(bundled_dir) if f.lower().endswith(PRESET_FILE_EXT)
        }

    for fname in sorted(os.listdir(presets_dir)):
        if not fname.lower().endswith(PRESET_FILE_EXT) or normalize_nfc(fname).lower() in builtin_names:
            continue
        fp = os.path.join(presets_dir, fname)
        if not os.path.isfile(fp):
            continue
        try:
            with open(fp, encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, json.JSONDecodeError) as e:
            logger.debug("Пропущен пользовательский пресет %s при обогащении: %s", fname, e)
            continue
        if not isinstance(data, dict) or not isinstance(data.get("settings"), dict):
            continue

        st = data["settings"]
        added: list[str] = []

        dev_prof = str(st.get("device_profile") or "").strip().lower()
        prof_defaults = DEVICE_PROFILES.get(dev_prof)
        if isinstance(prof_defaults, dict):
            for k, v in extract_preset_settings(prof_defaults).items():
                if k not in st:
                    st[k] = copy.deepcopy(v)
                    added.append(k)

        if isinstance(st.get("css_ui_state"), dict):
            base_css_state = (
                get_monochrome_css_ui_state()
                if _is_bw_settings(st)
                else get_default_css_ui_state()
            )
            for ck, cv in base_css_state.items():
                if ck not in st["css_ui_state"]:
                    st["css_ui_state"][ck] = copy.deepcopy(cv)
                    added.append(f"css_ui_state.{ck}")

        if added:
            backup_mgr.backup(fp)
            atomic_write_text(fp, json.dumps(data, ensure_ascii=False, indent=2))
            entry = report.get_or_create_entry(fp, str(data.get("name") or fname), "custom_preset")
            for k in added:
                if k not in entry.added_keys:
                    entry.added_keys.append(k)


def run_startup_migrations(
    user_data_dir: str,
    bundled_presets_dir: str,
    presets_dir: str,
    settings_path: str = "",
    fbc_config_path: str = "",
    css_path: str = "",
    *,
    current_build: int | None = None,
) -> MigrationReport:
    """
    Единая точка входа при запуске приложения:
    1. Синхронизирует и обогащает встроенные пресеты через 3-Way Deep Merge (Base / Local / Target).
    2. Обогащает личные пресеты отсутствующими новыми ключами профиля и css_ui_state.
    3. Выполняет все неприменённые версионированные миграции из реестра (один раз на сборку).
    4. Сохраняет резервные копии изменённых файлов и обновляет .migration_state.json.
    """
    to_build = int(current_build if current_build is not None else CURRENT_APP_BUILD)
    state = load_migration_state(user_data_dir)
    from_build = int(state.get("last_migrated_build") or 0)
    applied_set = set(state.get("applied_migrations") or [])
    baselines = state.get("builtin_preset_baselines") or {}

    report = MigrationReport(from_build=from_build, to_build=to_build)
    backup_mgr = _BackupManager(user_data_dir, from_build, to_build)

    # 1. Встроенные пресеты (3-Way Deep Merge)
    new_baselines = _sync_builtin_presets_3way(
        bundled_presets_dir,
        presets_dir,
        baselines,
        backup_mgr,
        report,
    )

    # 2. Личные пользовательские пресеты (безопасное добавление отсутствующих ключей)
    _enrich_custom_presets(
        bundled_presets_dir,
        presets_dir,
        backup_mgr,
        report,
    )

    # 3. Версионированные одноразовые миграции из реестра
    ctx = MigrationContext(
        user_data_dir=user_data_dir,
        presets_dir=presets_dir,
        bundled_presets_dir=bundled_presets_dir,
        settings_path=settings_path,
        fbc_config_path=fbc_config_path,
        css_path=css_path,
        from_build=from_build,
        to_build=to_build,
        report=report,
        _backup_mgr=backup_mgr,
    )
    for mig_id, mig_fn in _MIGRATION_REGISTRY:
        if mig_id in applied_set:
            continue
        try:
            mig_fn(ctx)
            applied_set.add(mig_id)
            report.applied_migrations.append(mig_id)
        except Exception as e:
            report.failed_migrations.append(mig_id)
            logger.exception("Ошибка выполнения миграции %s: %s", mig_id, e)

    report.backup_dir = backup_mgr.finalize()

    state["schema_version"] = MIGRATION_STATE_SCHEMA
    state["last_migrated_build"] = from_build if report.failed_migrations else max(from_build, to_build)
    state["applied_migrations"] = sorted(applied_set)
    state["builtin_preset_baselines"] = new_baselines
    save_migration_state(user_data_dir, state)

    if report.has_user_visible_changes():
        logger.info(
            "Выполнено обогащение после обновления (build %s -> %s): файлов=%d, миграций=%d",
            from_build,
            to_build,
            len([e for e in report.enriched_files if e.has_changes]),
            len(report.applied_migrations),
        )
    return report
