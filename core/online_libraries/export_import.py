"""Экспорт и импорт настроек подключённых библиотек (строго без секретов и паролей)."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from core.fb2_processor import normalize_library_metadata_policy
from core.fbc_yaml_config import atomic_write_text
from core.logger import get_logger
from core.online_libraries.models import (
    AUTH_NONE,
    FLIBRARY_EXTRA_DIR_KEYS,
    PROVIDER_INPX,
    PROVIDER_INPX_7Z,
    PROVIDER_LOCAL_FOLDER,
    LibrarySourceConfig,
    sanitize_source_id,
    strip_secret_fields,
)
from core.online_libraries.services import (
    load_online_library_sources,
    serialize_online_library_sources,
)
from core.online_libraries.storage import validate_path_template

logger = get_logger("online_libraries.export_import")

LIBRARIES_EXPORT_SCHEMA_VERSION = 1
MAX_LIBRARIES_IMPORT_BYTES = 2 * 1024 * 1024  # 2 МБ


@dataclass(frozen=True)
class LibraryImportPreview:
    """Результат разбора и валидации файла импорта настроек библиотек."""

    sources: tuple[LibrarySourceConfig, ...] = ()
    library_settings: dict[str, str] = field(default_factory=dict)
    skipped_invalid: int = 0
    missing_paths: tuple[tuple[str, str], ...] = ()  # (source_name, path)
    reauth_sources: tuple[str, ...] = ()  # source names requiring login after import


@dataclass(frozen=True)
class LibraryImportSummary:
    """Сводка применения импорта настроек библиотек."""

    added: int = 0
    updated: int = 0
    total: int = 0
    skipped_invalid: int = 0
    missing_paths: tuple[tuple[str, str], ...] = ()
    reauth_sources: tuple[str, ...] = ()


def build_libraries_export_payload(app_settings: Mapping[str, Any]) -> dict[str, Any]:
    """Собирает переносимый словарь настроек библиотек строго без секретов/токенов."""
    sources = load_online_library_sources(app_settings)
    sanitized_sources = [strip_secret_fields(src.to_dict()) for src in sources]

    lib_settings: dict[str, str] = {}
    if isinstance(app_settings, Mapping):
        out_dir = str(app_settings.get("library_output_dir") or "").strip()
        if out_dir:
            lib_settings["library_output_dir"] = out_dir
        meta_pol = str(app_settings.get("library_metadata_policy") or "").strip()
        if meta_pol:
            lib_settings["library_metadata_policy"] = normalize_library_metadata_policy(meta_pol)
        tpl = str(app_settings.get("online_libraries_path_template") or "").strip()
        if tpl:
            ok, _ = validate_path_template(tpl)
            if ok:
                lib_settings["online_libraries_path_template"] = tpl

    return {
        "schema_version": LIBRARIES_EXPORT_SCHEMA_VERSION,
        "exported_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "sources": sanitized_sources,
        "library_settings": lib_settings,
    }


def export_libraries_config(filepath: str, app_settings: Mapping[str, Any]) -> int:
    """Атомарно сохраняет настройки всех библиотек в JSON-файл без секретов. Возвращает число источников."""
    payload = build_libraries_export_payload(app_settings)
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    atomic_write_text(filepath, text)
    return len(payload["sources"])


def parse_libraries_import_file(filepath: str) -> LibraryImportPreview:
    """Читает, валидирует и классифицирует JSON-файл экспорта настроек библиотек."""
    if not filepath or not os.path.isfile(filepath):
        raise FileNotFoundError(f"Файл не найден: {filepath}")
    size = os.path.getsize(filepath)
    if size > MAX_LIBRARIES_IMPORT_BYTES:
        raise ValueError("Размер файла импорта превышает допустимый лимит (2 МБ).")

    with open(filepath, encoding="utf-8") as fh:
        raw = json.load(fh)

    if not isinstance(raw, dict):
        raise ValueError("Некорректный формат файла настроек библиотек.")

    version = raw.get("schema_version")
    if version is not None:
        try:
            ver_int = int(version)
        except (TypeError, ValueError) as exc:
            raise ValueError("Некорректная версия схемы файла импорта.") from exc
        if ver_int < 1 or ver_int > LIBRARIES_EXPORT_SCHEMA_VERSION:
            raise ValueError(f"Неподдерживаемая версия схемы импорта: {ver_int}.")

    raw_sources = raw.get("sources")
    if not isinstance(raw_sources, list):
        raise ValueError("В файле отсутствует список источников 'sources'.")

    parsed_sources: list[LibrarySourceConfig] = []
    skipped_invalid = 0
    missing_paths: list[tuple[str, str]] = []
    reauth_sources: list[str] = []

    for item in raw_sources:
        if not isinstance(item, dict):
            skipped_invalid += 1
            continue
        try:
            clean_item = strip_secret_fields(item)
            src = LibrarySourceConfig.from_dict(clean_item)
        except Exception as exc:
            logger.debug("Пропущен некорректный источник при импорте: %s", exc)
            skipped_invalid += 1
            continue

        parsed_sources.append(src)
        if src.auth_type != AUTH_NONE:
            reauth_sources.append(src.name)
        if src.provider_type == PROVIDER_LOCAL_FOLDER and src.custom_dir:
            if not os.path.isdir(os.path.expanduser(src.custom_dir)):
                missing_paths.append((src.name, src.custom_dir))
        elif src.provider_type in (PROVIDER_INPX, PROVIDER_INPX_7Z):
            if src.custom_dir and not os.path.isfile(os.path.expanduser(src.custom_dir)):
                missing_paths.append((src.name, src.custom_dir))
            if src.books_dir and not os.path.isdir(os.path.expanduser(src.books_dir)):
                missing_paths.append((src.name, src.books_dir))
            for extra_key, extra_path in (src.extra_sources or {}).items():
                if not extra_path:
                    continue
                expanded_extra = os.path.expanduser(extra_path)
                exists = (
                    os.path.isdir(expanded_extra)
                    if extra_key in FLIBRARY_EXTRA_DIR_KEYS
                    else os.path.isfile(expanded_extra)
                )
                if not exists:
                    missing_paths.append((src.name, extra_path))

    lib_settings: dict[str, str] = {}
    raw_settings = raw.get("library_settings")
    if isinstance(raw_settings, dict):
        out_dir = str(raw_settings.get("library_output_dir") or "").strip()
        if out_dir and os.path.isdir(os.path.expanduser(out_dir)):
            lib_settings["library_output_dir"] = out_dir
        meta_pol = str(raw_settings.get("library_metadata_policy") or "").strip()
        if meta_pol:
            lib_settings["library_metadata_policy"] = normalize_library_metadata_policy(meta_pol)
        tpl = str(raw_settings.get("online_libraries_path_template") or "").strip()
        if tpl:
            ok, _ = validate_path_template(tpl)
            if ok:
                lib_settings["online_libraries_path_template"] = tpl

    return LibraryImportPreview(
        sources=tuple(parsed_sources),
        library_settings=lib_settings,
        skipped_invalid=skipped_invalid,
        missing_paths=tuple(missing_paths),
        reauth_sources=tuple(reauth_sources),
    )


def _make_unique_source_id(base_id: str, taken_ids: set[str]) -> str:
    clean = sanitize_source_id(base_id)
    if clean not in taken_ids:
        return clean
    for idx in range(2, 1000):
        cand = sanitize_source_id(f"{clean}_{idx}")
        if cand not in taken_ids:
            return cand
    return sanitize_source_id(f"{clean}_imp")


def apply_libraries_import(
    app_settings: dict[str, Any],
    preview: LibraryImportPreview,
    *,
    mode: str = "merge",
) -> LibraryImportSummary:
    """Применяет импортированные настройки библиотек к app_settings (mode: 'merge' или 'replace')."""
    clean_mode = str(mode or "merge").strip().lower()
    if clean_mode not in ("merge", "replace"):
        raise ValueError(f"Unsupported import mode: {mode!r}")

    added = 0
    updated = 0

    if clean_mode == "replace":
        final_sources: list[LibrarySourceConfig] = []
        taken: set[str] = set()
        for src in preview.sources:
            sid = _make_unique_source_id(src.source_id, taken)
            taken.add(sid)
            data = src.to_dict()
            data["source_id"] = sid
            final_sources.append(LibrarySourceConfig.from_dict(data))
            added += 1
    else:
        existing = load_online_library_sources(app_settings)
        by_id = {s.source_id: idx for idx, s in enumerate(existing)}
        taken = set(by_id.keys())
        final_sources = list(existing)

        for src in preview.sources:
            if src.source_id in by_id:
                existing_idx = by_id[src.source_id]
                if final_sources[existing_idx].provider_type == src.provider_type:
                    final_sources[existing_idx] = src
                    updated += 1
                else:
                    new_sid = _make_unique_source_id(src.source_id, taken)
                    taken.add(new_sid)
                    data = src.to_dict()
                    data["source_id"] = new_sid
                    final_sources.append(LibrarySourceConfig.from_dict(data))
                    by_id[new_sid] = len(final_sources) - 1
                    added += 1
            else:
                taken.add(src.source_id)
                final_sources.append(src)
                by_id[src.source_id] = len(final_sources) - 1
                added += 1

    app_settings["online_libraries"] = serialize_online_library_sources(final_sources)
    app_settings["library_inpx_migrated"] = "true"
    for key, val in (preview.library_settings or {}).items():
        app_settings[key] = val

    active_id = str(app_settings.get("online_libraries_active_source") or "").strip()
    valid_ids = {s.source_id for s in final_sources}
    if active_id not in valid_ids:
        app_settings["online_libraries_active_source"] = final_sources[0].source_id if final_sources else ""

    return LibraryImportSummary(
        added=added,
        updated=updated,
        total=len(final_sources),
        skipped_invalid=preview.skipped_invalid,
        missing_paths=preview.missing_paths,
        reauth_sources=preview.reauth_sources,
    )
