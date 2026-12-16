"""Чистый headless-слой бизнес-логики настроек, профилей устройств, ИИ-параметров и планирования доставки."""

from __future__ import annotations

import os
from collections.abc import Mapping, MutableMapping, Sequence
from dataclasses import dataclass
from typing import Any

from core.comic_importer import is_comic_book_data
from core.config import DEFAULT_OUTPUT_FORMAT, DEVICE_PROFILES, is_library_book_item
from core.fb2_processor import (
    find_existing_conversion_output,
    should_skip_existing_conversion,
    simulate_fbc_target,
)
from core.fs_utils import normalize_nfc
from core.image_optimizer import resolve_image_display_profile

AI_SETTING_ALLOWED_KEYS: frozenset[str] = frozenset(
    {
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
        "ai_image_timeout_sec",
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
)

AI_SETTING_SECRET_KEYS: frozenset[str] = frozenset({"ai_llm_api_key", "ai_image_api_key"})

AI_SETTING_IMMEDIATE_SAVE_KEYS: frozenset[str] = frozenset(
    {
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
    }
)


@dataclass(frozen=True, slots=True)
class DeviceProfileApplyResult:
    """Результат применения профиля устройства к словарю настроек."""

    profile_key: str
    preset: dict[str, Any] | None


@dataclass(frozen=True, slots=True)
class AiSettingChangeResult:
    """Структурированный результат изменения настройки ИИ для обновления UI-виджетов."""

    changed: bool
    key: str
    value: str = ""
    save_immediately: bool = False
    refresh_visibility: bool = False
    refresh_ollama: bool = False
    updated_url_field: str | None = None
    updated_url: str | None = None
    updated_url_placeholder: str | None = None
    updated_model_placeholder: str | None = None


@dataclass(frozen=True, slots=True)
class ReaderSendPlan:
    """План отправки книг на ридер: что нужно сконвертировать, что уже готово и откуда забирать файлы."""

    pending_items: list[dict[str, Any]]
    existing_files: list[str]
    source_dir: str


@dataclass(frozen=True, slots=True)
class DeviceCompatibilityReport:
    """Результат проверки соответствия подключённого физического ридера активному профилю и режиму доставки."""

    status: str  # "match" | "mismatch" | "neutral"
    reason: str = ""  # "" | "profile_mismatch" | "sync_mode_mismatch"
    connected_device_name: str = ""
    connected_family: str = ""
    active_profile: str = "custom"
    active_sync_mode: str = "mtp"
    recommended_kind: str = ""  # "preset" | "profile" | ""
    recommended_value: str = ""
    recommended_label: str = ""


NETWORK_SYNC_MODES: frozenset[str] = frozenset({"webdav", "sftp", "koreader"})

_PROFILE_TO_FAMILY: dict[str, str] = {
    "kindle": "kindle",
    "kindle_scribe_2024": "kindle",
    "kindle_scribe_2025": "kindle",
    "kindle_scribe_colorsoft": "kindle",
    "kobo": "kobo",
    "pocketbook": "pocketbook",
    "onyx_boox": "onyx_boox",
    "remarkable": "remarkable",
}

_FAMILY_TO_DEFAULT_PROFILE: dict[str, str] = {
    "kindle": "kindle",
    "kobo": "kobo",
    "pocketbook": "pocketbook",
    "onyx_boox": "onyx_boox",
    "remarkable": "remarkable",
}

_FAMILY_TO_SYNC_MODES: dict[str, tuple[str, ...]] = {
    "kindle": ("mtp", "usb", "folder"),
    "remarkable": ("remarkable",),
    "kobo": ("usb", "folder"),
    "pocketbook": ("usb", "folder"),
    "onyx_boox": ("mtp", "usb", "folder"),
}


# --- Профили устройств и цветовые профили ---


def profile_to_device_family(profile_key: str | None) -> str:
    """Возвращает нормализованное семейство ридера для профиля устройства (или '' для custom/pdf)."""
    key = str(profile_key or "custom").strip().lower()
    return _PROFILE_TO_FAMILY.get(key, "")


def family_to_default_profile(family: str | None) -> str:
    """Возвращает профиль устройства по умолчанию для указанного семейства ридера."""
    fam = str(family or "").strip().lower()
    return _FAMILY_TO_DEFAULT_PROFILE.get(fam, "")


def family_to_sync_modes(family: str | None) -> tuple[str, ...]:
    """Возвращает совместимые способы локальной доставки для указанного семейства ридера."""
    fam = str(family or "").strip().lower()
    return _FAMILY_TO_SYNC_MODES.get(fam, ("mtp", "usb", "folder"))


def _extract_device_attr(device: Any, attr: str, default: str = "") -> str:
    if device is None:
        return default
    if isinstance(device, Mapping):
        return str(device.get(attr, default) or default).strip()
    return str(getattr(device, attr, default) or default).strip()


def resolve_device_family(device: Any) -> str:
    """Возвращает нормализованное семейство ридера из ReaderConnectionInfo или словаря."""
    fam = _extract_device_attr(device, "device_family").lower()
    if fam and fam != "unknown":
        return fam
    kind = _extract_device_attr(device, "kind").lower()
    name = _extract_device_attr(device, "name").lower()
    if kind == "remarkable" or "remarkable" in name:
        return "remarkable"
    if any(tok in name for tok in ("kindle", "scribe", "paperwhite", "amazon")):
        return "kindle"
    if "kobo" in name:
        return "kobo"
    if "pocketbook" in name:
        return "pocketbook"
    if "boox" in name or "onyx" in name:
        return "onyx_boox"
    if "tolino" in name:
        return "tolino"
    return ""


def resolve_device_binding_key(device: Any) -> str:
    """Возвращает устойчивый ключ для привязки «устройство → пресет»."""
    dev_id = _extract_device_attr(device, "device_id")
    if dev_id:
        return dev_id
    fam = resolve_device_family(device)
    return f"family:{fam}" if fam else ""


def record_device_preset_binding(
    app_settings: MutableMapping[str, Any],
    device: Any,
    preset_name: str,
) -> bool:
    """Сохраняет привязку подключённого ридера (и его семейства) к выбранному пользовательскому пресету."""
    clean_preset = str(preset_name or "").strip()
    if not clean_preset or device is None:
        return False
    bindings = app_settings.get("device_preset_bindings")
    if not isinstance(bindings, dict):
        bindings = {}
        app_settings["device_preset_bindings"] = bindings
    changed = False
    dev_key = resolve_device_binding_key(device)
    if dev_key and bindings.get(dev_key) != clean_preset:
        bindings[dev_key] = clean_preset
        changed = True
    fam = resolve_device_family(device)
    if fam:
        fam_key = f"family:{fam}"
        if bindings.get(fam_key) != clean_preset:
            bindings[fam_key] = clean_preset
            changed = True
    return changed


def find_recommended_switch_target(
    device: Any,
    app_settings: Mapping[str, Any],
    available_presets: Sequence[Mapping[str, Any]] | None = None,
) -> tuple[str, str, str]:
    """Подбирает лучший вариант переключения (пользовательский пресет или профиль) для подключённого ридера.

    Возвращает кортеж (target_kind, target_value, display_label), где target_kind ∈ {'preset', 'profile', ''}.
    """
    fam = resolve_device_family(device)
    presets = [p for p in (available_presets or ()) if isinstance(p, Mapping) and str(p.get("name") or "").strip()]
    presets_by_name = {str(p["name"]).strip(): p for p in presets}

    # 1. Приоритет — сохранённая привязка конкретного устройства или его семейства к пресету
    bindings = app_settings.get("device_preset_bindings")
    if isinstance(bindings, Mapping):
        for bkey in (resolve_device_binding_key(device), f"family:{fam}" if fam else ""):
            if not bkey:
                continue
            bound_name = str(bindings.get(bkey) or "").strip()
            if bound_name and bound_name in presets_by_name:
                return ("preset", bound_name, bound_name)

    # 2. Подходящий пользовательский/встроенный пресет по семейству устройства (с учётом модели в имени)
    if fam and presets:
        dev_name_low = _extract_device_attr(device, "name").lower()
        matching_presets: list[tuple[int, str]] = []
        for p in presets:
            pname = str(p.get("name") or "").strip()
            p_prof = str(p.get("device_profile") or "").strip().lower()
            p_fam = profile_to_device_family(p_prof)
            if not p_fam:
                # Фоллбэк по названию пресета, если device_profile не передан в метаданных списка
                low_pn = pname.lower()
                if fam == "kindle" and "kindle" in low_pn:
                    p_fam = "kindle"
                elif fam == "remarkable" and "remarkable" in low_pn:
                    p_fam = "remarkable"
                elif fam == "kobo" and "kobo" in low_pn:
                    p_fam = "kobo"
                elif fam == "pocketbook" and "pocketbook" in low_pn:
                    p_fam = "pocketbook"
                elif fam == "onyx_boox" and ("boox" in low_pn or "onyx" in low_pn):
                    p_fam = "onyx_boox"
            if p_fam != fam:
                continue
            score = 1
            low_pn = pname.lower()
            if "colorsoft" in dev_name_low and "colorsoft" in low_pn:
                score += 4
            elif "scribe" in dev_name_low and "scribe" in low_pn:
                score += 3
            elif "paperwhite" in dev_name_low and "paperwhite" in low_pn:
                score += 2
            elif "paper pro" in dev_name_low and "paper pro" in low_pn:
                score += 2
            matching_presets.append((score, pname))
        if matching_presets:
            matching_presets.sort(key=lambda pair: (-pair[0], pair[1].lower()))
            best_name = matching_presets[0][1]
            return ("preset", best_name, best_name)

    # 3. Фоллбэк — встроенный профиль устройства
    def_prof = family_to_default_profile(fam)
    if def_prof:
        dev_name_low = _extract_device_attr(device, "name").lower()
        if fam == "kindle" and "colorsoft" in dev_name_low:
            def_prof = "kindle_scribe_colorsoft"
        elif fam == "kindle" and "scribe" in dev_name_low:
            def_prof = "kindle_scribe_2025"
        return ("profile", def_prof, def_prof)
    return ("", "", "")


def _evaluate_single_device(
    device: Any,
    app_settings: Mapping[str, Any],
    available_presets: Sequence[Mapping[str, Any]] | None = None,
) -> DeviceCompatibilityReport:
    active_profile = str(app_settings.get("device_profile", "custom") or "custom").strip().lower()
    active_sync_mode = str(app_settings.get("device_sync_mode", "mtp") or "mtp").strip().lower()
    active_family = profile_to_device_family(active_profile)
    dev_name = _extract_device_attr(device, "name")
    dev_family = resolve_device_family(device)

    def _mismatch(reason: str) -> DeviceCompatibilityReport:
        rec_kind, rec_val, rec_label = find_recommended_switch_target(
            device, app_settings, available_presets=available_presets
        )
        return DeviceCompatibilityReport(
            status="mismatch",
            reason=reason,
            connected_device_name=dev_name,
            connected_family=dev_family,
            active_profile=active_profile,
            active_sync_mode=active_sync_mode,
            recommended_kind=rec_kind,
            recommended_value=rec_val,
            recommended_label=rec_label,
        )

    if not dev_family:
        return DeviceCompatibilityReport(
            status="neutral",
            connected_device_name=dev_name,
            connected_family="",
            active_profile=active_profile,
            active_sync_mode=active_sync_mode,
        )

    if active_family:
        if dev_family != active_family:
            return _mismatch("profile_mismatch")
        if active_sync_mode not in NETWORK_SYNC_MODES and active_sync_mode not in family_to_sync_modes(dev_family):
            return _mismatch("sync_mode_mismatch")
        return DeviceCompatibilityReport(
            status="match",
            connected_device_name=dev_name,
            connected_family=dev_family,
            active_profile=active_profile,
            active_sync_mode=active_sync_mode,
        )

    # Универсальные профили (custom / pdf): предупреждаем только при явном конфликте способа доставки
    if active_sync_mode not in NETWORK_SYNC_MODES:
        if dev_family == "remarkable" and active_sync_mode in ("mtp", "usb"):
            return _mismatch("sync_mode_mismatch")
        if dev_family != "remarkable" and active_sync_mode == "remarkable":
            return _mismatch("sync_mode_mismatch")

    return DeviceCompatibilityReport(
        status="neutral",
        connected_device_name=dev_name,
        connected_family=dev_family,
        active_profile=active_profile,
        active_sync_mode=active_sync_mode,
    )


def evaluate_connected_device_compatibility(
    connected_devices: Sequence[Any],
    app_settings: Mapping[str, Any],
    *,
    active_device: Any = None,
    available_presets: Sequence[Mapping[str, Any]] | None = None,
) -> DeviceCompatibilityReport:
    """Оценивает соответствие подключённых физических ридеров активному профилю и режиму доставки.

    - Если передан active_device (вкладка «Ридер»), проверка выполняется строго для него.
    - Иначе (вкладка «Конвертер»): если хотя бы одно подключённое устройство совместимо, возвращается match.
    """
    active_profile = str(app_settings.get("device_profile", "custom") or "custom").strip().lower()
    active_sync_mode = str(app_settings.get("device_sync_mode", "mtp") or "mtp").strip().lower()
    if active_device is not None:
        return _evaluate_single_device(active_device, app_settings, available_presets=available_presets)

    devices = [d for d in (connected_devices or ()) if d is not None]
    if not devices:
        return DeviceCompatibilityReport(
            status="neutral",
            active_profile=active_profile,
            active_sync_mode=active_sync_mode,
        )

    reports = [
        _evaluate_single_device(d, app_settings, available_presets=available_presets)
        for d in devices
    ]
    for rep in reports:
        if rep.status == "match":
            return rep
    for rep in reports:
        if rep.status == "mismatch":
            return rep
    return reports[0]


def should_reset_device_profile_on_format_change(app_settings: Mapping[str, Any], fmt_val: str) -> bool:
    """Возвращает True, если выбранный формат несовместим с текущим профилем устройства."""
    cur_prof = str(app_settings.get("device_profile", "custom") or "custom")
    preset = DEVICE_PROFILES.get(cur_prof)
    return bool(preset and preset.get("output_format") != fmt_val)


def apply_device_profile_to_settings(
    app_settings: MutableMapping[str, Any],
    profile_key: str | None,
) -> DeviceProfileApplyResult:
    """Применяет профиль устройства из DEVICE_PROFILES к словарю app_settings."""
    key = str(profile_key or "custom").strip().lower()
    app_settings["device_profile"] = key
    preset = DEVICE_PROFILES.get(key)
    if not preset:
        return DeviceProfileApplyResult(profile_key=key, preset=None)
    for k, v in preset.items():
        app_settings[k] = str(v)
    return DeviceProfileApplyResult(profile_key=key, preset=dict(preset))


def resolve_color_profile_grayscale_sync(profile_id: str | None, current_grayscale: str | None) -> str | None:
    """Вычисляет, нужно ли переключить grayscale при смене цветового профиля изображений."""
    prof_mode = resolve_image_display_profile(profile_id).get("mode", "original")
    cur_gray = str(current_grayscale or "none")
    if prof_mode == "grayscale" and cur_gray == "none":
        return "luma"
    if prof_mode == "color" and cur_gray != "none":
        return "none"
    return None


# --- Настройки ИИ / LLM / Image / TTS ---


def apply_ai_setting_change(
    app_settings: MutableMapping[str, Any],
    key: str,
    val: Any,
) -> AiSettingChangeResult:
    """Валидирует и применяет изменение настройки ИИ, возвращая директивы обновления UI."""
    if key not in AI_SETTING_ALLOWED_KEYS:
        return AiSettingChangeResult(changed=False, key=key)

    from core.ai import DEFAULT_IMAGE_URLS, DEFAULT_LLM_URLS, DEFAULT_TTS_MODELS, DEFAULT_TTS_URLS

    clean = str(val or "") if key in AI_SETTING_SECRET_KEYS else str(val or "").strip()

    if key == "ai_llm_provider":
        prev_url = str(app_settings.get("ai_llm_base_url") or "").strip()
        new_default = DEFAULT_LLM_URLS.get(clean, "")
        app_settings[key] = clean
        url_updated = not prev_url or prev_url in DEFAULT_LLM_URLS.values()
        if url_updated:
            app_settings["ai_llm_base_url"] = new_default
        return AiSettingChangeResult(
            changed=True,
            key=key,
            value=clean,
            save_immediately=True,
            refresh_visibility=True,
            refresh_ollama=True,
            updated_url_field="ai_llm_url_edit" if url_updated else None,
            updated_url=new_default if url_updated else None,
            updated_url_placeholder=(new_default or "https://...") if url_updated else None,
        )

    if key == "ai_image_provider":
        prev_url = str(app_settings.get("ai_image_base_url") or "").strip()
        new_default = DEFAULT_IMAGE_URLS.get(clean, "")
        app_settings[key] = clean
        url_updated = not prev_url or prev_url in DEFAULT_IMAGE_URLS.values()
        if url_updated:
            app_settings["ai_image_base_url"] = new_default
        return AiSettingChangeResult(
            changed=True,
            key=key,
            value=clean,
            save_immediately=True,
            refresh_visibility=True,
            refresh_ollama=True,
            updated_url_field="ai_image_url_edit" if url_updated else None,
            updated_url=new_default if url_updated else None,
            updated_url_placeholder=(new_default or "https://...") if url_updated else None,
        )

    if key == "ai_tts_engine":
        prev_url = str(app_settings.get("ai_tts_base_url") or "").strip()
        new_default = DEFAULT_TTS_URLS.get(clean, "")
        app_settings[key] = clean
        url_updated = bool(new_default) and (not prev_url or prev_url in DEFAULT_TTS_URLS.values())
        if url_updated:
            app_settings["ai_tts_base_url"] = new_default
        def_model = DEFAULT_TTS_MODELS.get(clean, "")
        return AiSettingChangeResult(
            changed=True,
            key=key,
            value=clean,
            save_immediately=True,
            refresh_visibility=True,
            refresh_ollama=True,
            updated_url_field="ai_tts_url_edit" if url_updated else None,
            updated_url=new_default if url_updated else None,
            updated_url_placeholder=new_default if url_updated else None,
            updated_model_placeholder=def_model,
        )

    app_settings[key] = clean
    immediate = key in AI_SETTING_IMMEDIATE_SAVE_KEYS
    return AiSettingChangeResult(
        changed=True,
        key=key,
        value=clean,
        save_immediately=immediate,
        refresh_visibility=immediate,
    )


# --- Планирование доставки и синхронизации ридера ---


def is_delete_after_send_enabled(app_settings: Mapping[str, Any]) -> bool:
    """Возвращает True, если включено удаление временных сконвертированных файлов после отправки."""
    return str(app_settings.get("device_sync_delete_after_send", "false")).lower() == "true"


def is_filename_transliterate_enabled(app_settings: Mapping[str, Any]) -> bool:
    """Возвращает True, если включена транслитерация имён выходных файлов."""
    return str(app_settings.get("file_name_transliterate", "false")).strip().lower() == "true"


def resolve_item_dest_dir(item_path: str, app_settings: Mapping[str, Any]) -> str:
    """Определяет выходную папку для книги согласно настройке save_mode / custom_output_dir."""
    save_mode = app_settings.get("save_mode", "source")
    custom_dir = str(app_settings.get("custom_output_dir") or "").strip()
    if save_mode == "custom" and custom_dir and os.path.isdir(custom_dir):
        return custom_dir
    return os.path.dirname(os.path.abspath(item_path))


def resolve_device_sync_source_dir(
    app_settings: Mapping[str, Any],
    files_data: Mapping[Any, Any],
    *,
    home_dir: str | None = None,
) -> str:
    """Определяет каталог-источник для синхронизации с ридером."""
    if app_settings.get("save_mode") == "custom":
        cdir = str(app_settings.get("custom_output_dir") or "").strip()
        if cdir and os.path.isdir(cdir):
            return cdir
    for data in (files_data or {}).values():
        if not isinstance(data, Mapping):
            continue
        p = data.get("path")
        if p:
            d = os.path.dirname(os.path.abspath(p))
            if os.path.isdir(d):
                return d
    cdir = str(app_settings.get("custom_output_dir") or "").strip()
    resolved_home = os.path.abspath(home_dir if home_dir is not None else os.path.expanduser("~"))
    if cdir and os.path.isdir(cdir) and os.path.abspath(cdir) != resolved_home:
        return cdir
    return ""


def build_sync_book_metadata_map(
    app_settings: Mapping[str, Any],
    files_data: Mapping[Any, Any],
) -> dict[str, dict[str, Any]]:
    """Строит словарь соответствия имён и полных путей выходных файлов метаданным книг (для Kobo DB / sync)."""
    meta_map: dict[str, dict[str, Any]] = {}
    cur_fmt = str(app_settings.get("output_format", DEFAULT_OUTPUT_FORMAT)).strip().lower()
    fn_mode = app_settings.get("filename_mode", "default")
    fn_tokens = app_settings.get("filename_tokens")
    for data in (files_data or {}).values():
        if not isinstance(data, Mapping) or not isinstance(data.get("meta"), Mapping):
            continue
        meta = dict(data["meta"])
        p = data.get("path")
        if is_comic_book_data(data) and p:
            abs_p = os.path.abspath(str(p))
            bname = os.path.basename(abs_p)
            bname_nfc = normalize_nfc(bname)
            abs_p_nfc = normalize_nfc(abs_p)
            meta_map[bname] = meta
            meta_map[bname.lower()] = meta
            meta_map[bname_nfc] = meta
            meta_map[bname_nfc.lower()] = meta
            meta_map[abs_p] = meta
            meta_map[os.path.normcase(abs_p)] = meta
            meta_map[abs_p_nfc] = meta
            meta_map[os.path.normcase(abs_p_nfc)] = meta
            continue
        target_name = simulate_fbc_target(meta, cur_fmt, fn_mode, fn_tokens)
        if not target_name:
            continue
        target_nfc = normalize_nfc(target_name)
        meta_map[target_name] = meta
        meta_map[target_name.lower()] = meta
        meta_map[target_nfc] = meta
        meta_map[target_nfc.lower()] = meta
        if p:
            dest_dir = resolve_item_dest_dir(p, app_settings)
            full_p = os.path.abspath(os.path.join(dest_dir, target_name))
            full_p_nfc = normalize_nfc(full_p)
            meta_map[full_p] = meta
            meta_map[os.path.normcase(full_p)] = meta
            meta_map[full_p_nfc] = meta
            meta_map[os.path.normcase(full_p_nfc)] = meta
    return meta_map


def collect_unconverted_queue_items(
    app_settings: Mapping[str, Any],
    files_data: Mapping[Any, Any],
    target_format: str,
) -> list[dict[str, Any]]:
    """Возвращает книги из очереди, для которых ещё нет актуального сконвертированного файла."""
    pending: list[dict[str, Any]] = []
    delete_after = is_delete_after_send_enabled(app_settings)
    fn_translit = is_filename_transliterate_enabled(app_settings)
    fn_mode = app_settings.get("filename_mode", "default")
    fn_tokens = app_settings.get("filename_tokens")
    for item_id, data in (files_data or {}).items():
        if not isinstance(data, dict) or not data.get("path"):
            continue
        if is_comic_book_data(data):
            continue
        if delete_after or is_library_book_item(data, app_settings):
            data["item_id"] = item_id
            pending.append(data)
            continue
        target_name = simulate_fbc_target(data.get("meta") or {}, target_format, fn_mode, fn_tokens)
        dest_dir = resolve_item_dest_dir(data["path"], app_settings)
        if not should_skip_existing_conversion(data, dest_dir, target_name, transliterate=fn_translit):
            data["item_id"] = item_id
            pending.append(data)
    return pending


def collect_existing_queue_output_files(
    app_settings: Mapping[str, Any],
    files_data: Mapping[Any, Any],
    target_format: str,
) -> list[str]:
    """Возвращает пути уже существующих сконвертированных файлов (и прямых CBZ) для книг с диска из очереди."""
    delete_after = is_delete_after_send_enabled(app_settings)
    found: list[str] = []
    seen: set[str] = set()
    fn_translit = is_filename_transliterate_enabled(app_settings)
    fn_mode = app_settings.get("filename_mode", "default")
    fn_tokens = app_settings.get("filename_tokens")
    for data in (files_data or {}).values():
        if not isinstance(data, Mapping) or not data.get("path"):
            continue
        if is_comic_book_data(data):
            cand = os.path.abspath(str(data["path"]))
            if os.path.isfile(cand):
                norm = os.path.normcase(cand)
                if norm not in seen:
                    seen.add(norm)
                    found.append(cand)
            continue
        if delete_after or is_library_book_item(data, app_settings):
            continue
        target_name = simulate_fbc_target(data.get("meta") or {}, target_format, fn_mode, fn_tokens)
        dest_dir = resolve_item_dest_dir(data["path"], app_settings)
        cand = find_existing_conversion_output(dest_dir, target_name, transliterate=fn_translit)
        if not cand:
            continue
        norm = os.path.normcase(os.path.abspath(cand))
        if norm not in seen:
            seen.add(norm)
            found.append(cand)
    return found


def partition_items_for_reader_send(
    target_items: Sequence[Any],
    app_settings: Mapping[str, Any],
    target_format: str,
) -> ReaderSendPlan:
    """Разделяет явный список книг (например, из Библиотеки) на требующие конвертации и уже готовые."""
    items = [d for d in (target_items or ()) if isinstance(d, dict) and d.get("path")]
    if not items:
        return ReaderSendPlan(pending_items=[], existing_files=[], source_dir="")

    delete_after = is_delete_after_send_enabled(app_settings)
    fn_translit = is_filename_transliterate_enabled(app_settings)
    fn_mode = app_settings.get("filename_mode", "default")
    fn_tokens = app_settings.get("filename_tokens")

    pending_items: list[dict[str, Any]] = []
    existing_files: list[str] = []
    seen: set[str] = set()

    for data in items:
        if is_comic_book_data(data):
            cand = os.path.abspath(str(data["path"]))
            if os.path.isfile(cand):
                norm = os.path.normcase(cand)
                if norm not in seen:
                    seen.add(norm)
                    existing_files.append(cand)
            continue
        if delete_after or is_library_book_item(data, app_settings):
            pending_items.append(data)
            continue
        target_name = simulate_fbc_target(data.get("meta") or {}, target_format, fn_mode, fn_tokens)
        dest_dir = resolve_item_dest_dir(data["path"], app_settings)
        if should_skip_existing_conversion(data, dest_dir, target_name, transliterate=fn_translit):
            cand = find_existing_conversion_output(dest_dir, target_name, transliterate=fn_translit)
            if cand:
                norm = os.path.normcase(os.path.abspath(cand))
                if norm not in seen:
                    seen.add(norm)
                    existing_files.append(cand)
        else:
            pending_items.append(data)

    src_dir = resolve_item_dest_dir(items[0]["path"], app_settings)
    return ReaderSendPlan(pending_items=pending_items, existing_files=existing_files, source_dir=src_dir)
