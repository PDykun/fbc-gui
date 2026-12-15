import copy
import json
import os
import re

from core.config import DEVICE_PROFILES, atomic_write_text
from core.css_styles import CUSTOM_CSS_MARKER, sanitize_custom_css, sanitize_preset_css
from core.device_sync import DEVICE_SYNC_MODES
from core.fs_utils import WIN_RESERVED_NAMES
from core.logger import get_logger
from core.vignettes import (
    VIGNETTE_PACK_CUSTOM,
    VIGNETTE_PACK_NONE,
    VIGNETTE_PACK_SLOTS,
    normalize_vignettes_map,
)

logger = get_logger("presets")

PRESET_SCHEMA_VERSION = 1
PRESET_FILE_EXT = ".fbcpreset.json"
MAX_PRESET_FILE_BYTES = 2 * 1024 * 1024  # 2 MB


# Только переносимые настройки конвертации и стилей (без SMTP, паролей, путей и UI-предпочтений)
PRESET_SETTING_KEYS = (
    "device_profile",
    "device_sync_mode",
    "output_format",
    "screen_width",
    "screen_height",
    "screen_dpi",
    "footnotes_mode",
    "insert_soft_hyphen",
    "file_name_transliterate",
    "meta_transliterate",
    "dropcaps_enable",
    "text_transform_speech",
    "text_transform_dashes",
    "text_transform_dialogue",
    "annotation_enable",
    "annotation_in_toc",
    "toc_type",
    "toc_page_placement",
    "toc_include_untitled",
    "page_map_enable",
    "page_map_size",
    "page_map_adobe_de",
    "fix_zip",
    "open_from_cover",
    "cover_generate",
    "no_cover",
    "filename_mode",
    "filename_tokens",
    "title_template_mode",
    "title_template_tokens",
    "azw3_compression",
    "kfx_compression",
    "azw3_apnx",
    "markdown_images",
    "raster_format",
    "rasterize_svg",
    "remove_transparency",
    "image_scale_factor",
    "optimize_images",
    "jpeg_quality_level",
    "baseline_jpeg",
    "fit_to_screen",
    "grayscale",
    "image_color_profile",
    "image_color_profile_custom",
    "cover_resize",
    "css_ui_state",
    "cover_studio_spec",
    "vignettes_enabled",
    "vignettes_pack",
    "vignettes_slots",
)


def slugify_preset_name(name):
    """Преобразует название пресета в безопасное имя файла для Windows и macOS."""
    raw = str(name or "").strip()
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", raw)
    cleaned = re.sub(r"\s+", "_", cleaned).strip("._ ")[:80]
    if cleaned.upper() in WIN_RESERVED_NAMES:
        cleaned = f"{cleaned}_"
    return cleaned or "preset"


def _sanitize_cover_studio_spec(val):
    """Валидирует и нормализует словарь настроек Cover Studio через CoverSpec."""
    if not isinstance(val, dict) or not val:
        return None
    from core.cover_studio import CoverSpec

    return CoverSpec.from_dict(val).to_dict()


def extract_preset_settings(app_settings):
    """Извлекает из app_settings только переносимые ключи пресета (без SMTP, путей и темы)."""
    result = {}
    if not isinstance(app_settings, dict):
        return result
    fn_mode = app_settings.get("filename_mode")
    title_mode = app_settings.get("title_template_mode")
    for key in PRESET_SETTING_KEYS:
        if key not in app_settings:
            continue
        if key == "filename_tokens" and fn_mode != "custom":
            continue
        if key == "title_template_tokens" and title_mode != "custom":
            continue
        val = app_settings[key]
        if key == "device_sync_mode":
            norm_mode = str(val or "").strip().lower()
            if norm_mode not in DEVICE_SYNC_MODES:
                continue
            result[key] = norm_mode
            continue
        if key == "css_ui_state" and not isinstance(val, dict):
            continue
        if key == "image_color_profile_custom":
            if not isinstance(val, dict) or not val:
                continue
        if key == "cover_studio_spec":
            sanitized = _sanitize_cover_studio_spec(val)
            if sanitized is None:
                continue
            result[key] = sanitized
            continue
        if key == "vignettes_enabled":
            is_on = val if isinstance(val, bool) else str(val or "").strip().lower() in ("true", "1", "yes")
            result[key] = "true" if is_on else "false"
            continue
        if key == "vignettes_pack":
            pack = str(val or "").strip().lower()
            valid_packs = set(VIGNETTE_PACK_SLOTS.keys()) | {VIGNETTE_PACK_CUSTOM}
            result[key] = pack if pack in valid_packs else VIGNETTE_PACK_NONE
            continue
        if key == "vignettes_slots":
            if not isinstance(val, dict):
                continue
            result[key] = normalize_vignettes_map(val)
            continue
        if key in ("filename_tokens", "title_template_tokens") and not isinstance(val, list):
            continue
        result[key] = copy.deepcopy(val)
    return result


def build_preset_payload(name, app_settings, css_content=""):
    clean_name = str(name or "").strip() or "Preset"
    return {
        "schema_version": PRESET_SCHEMA_VERSION,
        "name": clean_name,
        "settings": extract_preset_settings(app_settings),
        "css_content": sanitize_preset_css(css_content),
    }


def load_preset_file(filepath):
    """Загружает и валидирует файл пресета .fbcpreset.json."""
    if os.path.getsize(filepath) > MAX_PRESET_FILE_BYTES:
        raise ValueError(f"Preset file exceeds maximum allowed size ({MAX_PRESET_FILE_BYTES} bytes)")
    with open(filepath, encoding="utf-8-sig") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError("Preset file must contain a JSON object")
    settings = data.get("settings")
    if settings is not None and not isinstance(settings, dict):
        raise ValueError("Preset 'settings' field must be an object")
    if not settings and not data.get("css_content"):
        raise ValueError("Preset file contains neither settings nor CSS content")

    fallback_name = os.path.basename(filepath)
    if fallback_name.lower().endswith(PRESET_FILE_EXT):
        fallback_name = fallback_name[:-len(PRESET_FILE_EXT)]
    elif fallback_name.lower().endswith(".json"):
        fallback_name = fallback_name[:-5]

    clean_settings = extract_preset_settings(settings or {})
    clean_css = sanitize_preset_css(data.get("css_content") or "")
    if clean_css and CUSTOM_CSS_MARKER not in clean_css:
        css_ui_state = clean_settings.get("css_ui_state")
        if isinstance(css_ui_state, dict):
            fallback_custom = sanitize_custom_css(css_ui_state.get("custom_css", ""))
            if fallback_custom:
                clean_css = f"{clean_css.rstrip()}\n\n{CUSTOM_CSS_MARKER}\n{fallback_custom}\n"

    try:
        schema_ver = int(data.get("schema_version") or PRESET_SCHEMA_VERSION)
    except (TypeError, ValueError):
        schema_ver = PRESET_SCHEMA_VERSION
    return {
        "schema_version": schema_ver,
        "name": str(data.get("name") or fallback_name).strip() or "Preset",
        "settings": clean_settings,
        "css_content": clean_css,
    }


def list_presets(presets_dir):
    """Возвращает отсортированный список доступных пользовательских пресетов."""
    if not presets_dir or not os.path.isdir(presets_dir):
        return []
    items = []
    for fname in sorted(os.listdir(presets_dir)):
        if not fname.lower().endswith(PRESET_FILE_EXT):
            continue
        fp = os.path.join(presets_dir, fname)
        if not os.path.isfile(fp):
            continue
        try:
            payload = load_preset_file(fp)
            items.append({
                "name": payload["name"],
                "path": fp,
                "filename": fname,
            })
        except Exception as e:
            logger.debug("Пропущен некорректный файл пресета %s: %s", fname, e)
            continue
    items.sort(key=lambda x: x["name"].lower())
    return items


def save_preset(presets_dir, name, app_settings, css_content=""):
    """Атомарно сохраняет пресет в папку presets_dir и возвращает путь к файлу."""
    os.makedirs(presets_dir, exist_ok=True)
    payload = build_preset_payload(name, app_settings, css_content)
    filename = slugify_preset_name(payload["name"]) + PRESET_FILE_EXT
    target_path = os.path.join(presets_dir, filename)
    atomic_write_text(target_path, json.dumps(payload, ensure_ascii=False, indent=2))
    return target_path


def delete_preset(filepath):
    if filepath and os.path.isfile(filepath):
        os.remove(filepath)
        return True
    return False


def export_preset_to_file(filepath, name, app_settings, css_content=""):
    """Атомарно экспортирует пресет в произвольный файл .fbcpreset.json."""
    target = str(filepath)
    if not target.lower().endswith(".json"):
        target += PRESET_FILE_EXT
    parent = os.path.dirname(target)
    if parent:
        os.makedirs(parent, exist_ok=True)
    payload = build_preset_payload(name, app_settings, css_content)
    atomic_write_text(target, json.dumps(payload, ensure_ascii=False, indent=2))
    return target


def import_preset_from_file(src_path, presets_dir):
    """Валидирует внешний файл пресета и сохраняет его копию в presets_dir."""
    payload = load_preset_file(src_path)
    saved_path = save_preset(
        presets_dir,
        payload["name"],
        payload["settings"],
        payload["css_content"],
    )
    return payload["name"], saved_path, payload


def apply_preset_to_settings(app_settings, payload, *, reset_default_tokens=False):
    """Применяет переносимые настройки пресета к app_settings, не затрагивая приватные поля."""
    if not isinstance(app_settings, dict) or not isinstance(payload, dict):
        return
    raw_settings = payload.get("settings") or {}
    clean = extract_preset_settings(raw_settings)
    for key, val in clean.items():
        if key == "title_template_mode" and val not in ("filename", "custom"):
            val = "filename"
        app_settings[key] = copy.deepcopy(val)
    if "device_sync_mode" not in clean and "device_profile" in clean:
        prof_key = str(clean["device_profile"] or "").strip().lower()
        prof_sync_mode = (DEVICE_PROFILES.get(prof_key) or {}).get("device_sync_mode")
        if prof_sync_mode in DEVICE_SYNC_MODES:
            app_settings["device_sync_mode"] = prof_sync_mode
    if reset_default_tokens and isinstance(raw_settings, dict):
        for tok_key in ("filename_tokens", "title_template_tokens"):
            if isinstance(raw_settings.get(tok_key), list):
                app_settings[tok_key] = copy.deepcopy(raw_settings[tok_key])


def find_builtin_preset_path(bundled_dir, name=None, filename=None):
    """Ищет эталонный встроенный пресет по имени файла или названию пресета."""
    if not bundled_dir or not os.path.isdir(bundled_dir):
        return None
    if filename:
        candidate = os.path.join(bundled_dir, os.path.basename(filename))
        if os.path.isfile(candidate):
            return candidate
    if name:
        slug_candidate = os.path.join(bundled_dir, slugify_preset_name(name) + PRESET_FILE_EXT)
        if os.path.isfile(slug_candidate):
            return slug_candidate
        target = str(name).strip().lower()
        for fname in sorted(os.listdir(bundled_dir)):
            if not fname.lower().endswith(PRESET_FILE_EXT):
                continue
            fp = os.path.join(bundled_dir, fname)
            try:
                payload = load_preset_file(fp)
                if payload["name"].strip().lower() == target:
                    return fp
            except Exception as e:
                logger.debug("Пропущен некорректный встроенный пресет %s: %s", fname, e)
                continue
    return None


def restore_builtin_preset(presets_dir, bundled_dir, name=None, filename=None):
    """Восстанавливает встроенный пресет по умолчанию в presets_dir и возвращает (name, saved_path, payload)."""
    builtin_fp = find_builtin_preset_path(bundled_dir, name=name, filename=filename)
    if not builtin_fp:
        raise FileNotFoundError(f"Built-in preset not found: {name or filename}")
    payload = load_preset_file(builtin_fp)
    os.makedirs(presets_dir, exist_ok=True)
    target_name = os.path.basename(filename) if filename else os.path.basename(builtin_fp)
    target_path = os.path.join(presets_dir, target_name)
    with open(builtin_fp, encoding="utf-8") as sf:
        atomic_write_text(target_path, sf.read())
    return payload["name"], target_path, payload
