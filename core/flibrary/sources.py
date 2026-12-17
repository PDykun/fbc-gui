"""Поиск архивов .7z и разрешение дополнительных источников коллекций FLibrary."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any

from core.fs_utils import prepare_windows_io_path
from core.online_libraries.models import (
    FLIBRARY_EXTRA_ANNOTATIONS,
    FLIBRARY_EXTRA_COMPILATIONS,
    FLIBRARY_EXTRA_COVERS_DIR,
    FLIBRARY_EXTRA_DIR_KEYS,
    FLIBRARY_EXTRA_IMAGES_DIR,
    FLIBRARY_EXTRA_REVIEWS_DIR,
    VALID_FLIBRARY_EXTRA_KEYS,
)


def _is_within_dir(root_real: str, candidate_path: str) -> bool:
    try:
        cand_real = os.path.realpath(candidate_path)
        return os.path.commonpath([root_real, cand_real]) == root_real
    except (ValueError, OSError):
        return False


def _extract_archive_stem(book_row: dict[str, Any]) -> str:
    folder = str(book_row.get("folder") or "").strip().replace("\\", "/").strip("/")
    inp_name = str(book_row.get("inp_name") or "").strip().replace("\\", "/").strip("/")
    raw = folder or inp_name
    if not raw:
        return ""
    low = raw.lower()
    for suffix in (".7z", ".zip"):
        if low.endswith(suffix):
            raw = raw[: -len(suffix)]
            break
    return raw


def _build_flibrary_search_roots(inpx_path: str, books_dir: str = "") -> list[tuple[str, str]]:
    roots: list[tuple[str, str]] = []
    seen: set[str] = set()
    raw_books = str(books_dir or "").strip()
    if raw_books:
        b_abs = os.path.abspath(os.path.expanduser(raw_books))
        if os.path.isdir(b_abs):
            seen.add(os.path.normcase(b_abs))
            roots.append((b_abs, os.path.realpath(b_abs)))
    if inpx_path:
        inpx_dir = os.path.dirname(os.path.abspath(inpx_path))
        if os.path.isdir(inpx_dir) and os.path.normcase(inpx_dir) not in seen:
            roots.append((inpx_dir, os.path.realpath(inpx_dir)))
    return roots


def resolve_flibrary_archive_path(
    inpx_path: str,
    book_row: dict[str, Any],
    *,
    books_dir: str = "",
) -> tuple[str | None, str]:
    """Находит путь к .7z архиву коллекции и возвращает ``(archive_path, archive_stem)``."""
    if not inpx_path or not isinstance(book_row, dict):
        return (None, "")
    search_roots = _build_flibrary_search_roots(inpx_path, books_dir=books_dir)
    if not search_roots:
        return (None, "")

    stem = _extract_archive_stem(book_row)
    if not stem:
        return (None, "")

    names = [f"{stem}.7z"]
    inp_name = str(book_row.get("inp_name") or "").strip().replace("\\", "/").strip("/")
    if inp_name and inp_name != stem:
        names.append(f"{inp_name}.7z")

    search_subdirs = ("", "fb2", "arch", "archives", "books")
    checked: set[str] = set()
    for base_dir, root_real in search_roots:
        for name in names:
            for sub in search_subdirs:
                cand = os.path.join(base_dir, sub, name) if sub else os.path.join(base_dir, name)
                norm = os.path.normcase(os.path.abspath(cand))
                if norm in checked:
                    continue
                checked.add(norm)
                if os.path.isfile(prepare_windows_io_path(cand)) and _is_within_dir(root_real, cand):
                    found_stem = os.path.splitext(os.path.basename(cand))[0]
                    return (os.path.abspath(cand), found_stem)
    return (None, stem)


@dataclass(frozen=True)
class FlibraryExtraSourceInfo:
    """Результат разрешения дополнительного источника информации FLibrary."""

    key: str
    path: str
    mode: str  # "manual" | "auto" | "disabled" | "missing" | "invalid"
    exists: bool
    is_dir: bool
    custom_path: str = ""


_EXTRA_DIR_SUBDIRS: dict[str, str] = {
    FLIBRARY_EXTRA_COVERS_DIR: "covers",
    FLIBRARY_EXTRA_IMAGES_DIR: "images",
    FLIBRARY_EXTRA_REVIEWS_DIR: "reviews",
}

_EXTRA_ARCHIVE_TOKENS: dict[str, str] = {
    FLIBRARY_EXTRA_ANNOTATIONS: "annotations",
    FLIBRARY_EXTRA_COMPILATIONS: "compilations",
}


def _auto_find_extra_dir(
    search_roots: list[tuple[str, str]],
    subdir: str,
) -> str:
    for base_dir, root_real in search_roots:
        cand = os.path.join(base_dir, subdir)
        if os.path.isdir(prepare_windows_io_path(cand)) and _is_within_dir(root_real, cand):
            return os.path.abspath(cand)
    return ""


def _auto_find_extra_archive(
    search_roots: list[tuple[str, str]],
    inpx_stem: str,
    token: str,
) -> str:
    exact_names: list[str] = [f"{token}.zip", f"{token}.7z"]
    if inpx_stem:
        exact_names.extend(
            [
                f"{inpx_stem}-{token}.zip",
                f"{inpx_stem}-{token}.7z",
                f"{inpx_stem}_{token}.zip",
                f"{inpx_stem}_{token}.7z",
            ]
        )
    suffixes = (f"-{token}.zip", f"-{token}.7z", f"_{token}.zip", f"_{token}.7z")

    for base_dir, root_real in search_roots:
        for name in exact_names:
            cand = os.path.join(base_dir, name)
            if os.path.isfile(prepare_windows_io_path(cand)) and _is_within_dir(root_real, cand):
                return os.path.abspath(cand)
        try:
            entries = sorted(os.listdir(base_dir))
        except OSError:
            continue
        for entry in entries:
            low = entry.lower()
            if low.endswith(suffixes):
                cand = os.path.join(base_dir, entry)
                if os.path.isfile(prepare_windows_io_path(cand)) and _is_within_dir(root_real, cand):
                    return os.path.abspath(cand)
    return ""


def resolve_flibrary_extra_sources(
    inpx_path: str,
    *,
    books_dir: str = "",
    extra_sources: dict[str, str] | None = None,
    extra_sources_disabled: tuple[str, ...] | list[str] | set[str] | None = None,
) -> dict[str, FlibraryExtraSourceInfo]:
    """Разрешает пути и статусы всех дополнительных источников FLibrary (ручной путь / автопоиск / отключён)."""
    custom_map = extra_sources if isinstance(extra_sources, dict) else {}
    disabled_set = {str(k).strip() for k in (extra_sources_disabled or ()) if str(k or "").strip()}
    search_roots = _build_flibrary_search_roots(inpx_path, books_dir=books_dir)
    inpx_stem = os.path.splitext(os.path.basename(inpx_path))[0].strip() if inpx_path else ""

    resolved: dict[str, FlibraryExtraSourceInfo] = {}
    for key in VALID_FLIBRARY_EXTRA_KEYS:
        is_dir = key in FLIBRARY_EXTRA_DIR_KEYS
        raw_custom = str(custom_map.get(key) or "").strip()

        if key in disabled_set:
            resolved[key] = FlibraryExtraSourceInfo(
                key=key,
                path="",
                mode="disabled",
                exists=False,
                is_dir=is_dir,
                custom_path=raw_custom,
            )
            continue

        if raw_custom:
            abs_custom = os.path.abspath(os.path.expanduser(raw_custom))
            io_path = prepare_windows_io_path(abs_custom)
            exists = os.path.isdir(io_path) if is_dir else os.path.isfile(io_path)
            resolved[key] = FlibraryExtraSourceInfo(
                key=key,
                path=abs_custom if exists else "",
                mode="manual" if exists else "invalid",
                exists=exists,
                is_dir=is_dir,
                custom_path=raw_custom,
            )
            continue

        if is_dir:
            found = _auto_find_extra_dir(search_roots, _EXTRA_DIR_SUBDIRS[key])
        else:
            found = _auto_find_extra_archive(search_roots, inpx_stem, _EXTRA_ARCHIVE_TOKENS[key])

        resolved[key] = FlibraryExtraSourceInfo(
            key=key,
            path=found,
            mode="auto" if found else "missing",
            exists=bool(found),
            is_dir=is_dir,
            custom_path="",
        )

    return resolved
