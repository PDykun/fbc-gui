"""Чтение вынесенных обложек/иллюстраций FLibrary и сборка <binary> в FB2 XML."""

from __future__ import annotations

import base64
import os
import re
import zipfile

from core.flibrary.sevenzip import decode_jxl_if_needed
from core.flibrary.sources import _build_flibrary_search_roots, _is_within_dir
from core.fs_utils import prepare_windows_io_path
from core.logger import get_logger
from core.online_libraries.models import (
    FLIBRARY_EXTRA_COVERS_DIR,
    FLIBRARY_EXTRA_IMAGES_DIR,
)
from core.zip_security import (
    DEFAULT_MAX_ZIP_ENTRIES,
    ZipReadBudget,
    read_zip_entry_streaming,
    validate_zip_entries_count,
)

logger = get_logger("flibrary_7z")

MAX_SIDECAR_IMAGE_BYTES = 32 * 1024 * 1024  # 32 МБ на одно изображение
MAX_SIDECAR_TOTAL_BYTES = 256 * 1024 * 1024  # 256 МБ на все изображения одной книги

_HREF_LOCAL_RE = re.compile(
    rb"""(?:xlink:|l:)?href\s*=\s*["']#([^"'\s<>]+)["']""",
    re.IGNORECASE,
)
_EXISTING_BINARY_ID_RE = re.compile(
    rb"""<binary\b[^>]*\bid\s*=\s*["']([^"']+)["']""",
    re.IGNORECASE,
)
_CLOSING_FICTIONBOOK_RE = re.compile(rb"</\s*(?:[A-Za-z0-9_.-]+:)?FictionBook\s*>", re.IGNORECASE)


def _find_sidecar_zip(
    inpx_path: str,
    archive_path: str | None,
    subdir: str,
    archive_stem: str,
    *,
    books_dir: str = "",
    extra_sources: dict[str, str] | None = None,
    extra_sources_disabled: tuple[str, ...] | list[str] | set[str] | None = None,
) -> str | None:
    if not archive_stem:
        return None

    extra_key = (
        FLIBRARY_EXTRA_COVERS_DIR
        if subdir == "covers"
        else (FLIBRARY_EXTRA_IMAGES_DIR if subdir == "images" else "")
    )
    if extra_key:
        disabled_set = {str(k).strip() for k in (extra_sources_disabled or ()) if str(k or "").strip()}
        if extra_key in disabled_set:
            return None
        custom_map = extra_sources if isinstance(extra_sources, dict) else {}
        raw_custom = str(custom_map.get(extra_key) or "").strip()
        if raw_custom:
            custom_dir = os.path.abspath(os.path.expanduser(raw_custom))
            if not os.path.isdir(prepare_windows_io_path(custom_dir)):
                return None
            cand = os.path.join(custom_dir, f"{archive_stem}.zip")
            if os.path.isfile(prepare_windows_io_path(cand)) and _is_within_dir(os.path.realpath(custom_dir), cand):
                return os.path.abspath(cand)
            return None

    search_bases: list[tuple[str, str]] = []
    seen: set[str] = set()
    if archive_path:
        arch_dir = os.path.dirname(os.path.abspath(archive_path))
        if os.path.isdir(arch_dir):
            seen.add(os.path.normcase(arch_dir))
            search_bases.append((arch_dir, os.path.realpath(arch_dir)))
    for base_dir, root_real in _build_flibrary_search_roots(inpx_path, books_dir=books_dir):
        norm = os.path.normcase(base_dir)
        if norm not in seen:
            seen.add(norm)
            search_bases.append((base_dir, root_real))

    for base, root_real in search_bases:
        cand = os.path.join(base, subdir, f"{archive_stem}.zip")
        if os.path.isfile(prepare_windows_io_path(cand)) and _is_within_dir(root_real, cand):
            return os.path.abspath(cand)
    return None


def read_flibrary_cover(
    inpx_path: str,
    archive_stem: str,
    book_stem: str,
    *,
    archive_path: str | None = None,
    books_dir: str = "",
    extra_sources: dict[str, str] | None = None,
    extra_sources_disabled: tuple[str, ...] | list[str] | set[str] | None = None,
) -> tuple[bytes | None, str]:
    """Читает и при необходимости декодирует обложку книги из ``covers/<archive_stem>.zip``."""
    zip_path = _find_sidecar_zip(
        inpx_path,
        archive_path,
        "covers",
        archive_stem,
        books_dir=books_dir,
        extra_sources=extra_sources,
        extra_sources_disabled=extra_sources_disabled,
    )
    if not zip_path or not book_stem:
        return (None, "")
    try:
        with zipfile.ZipFile(prepare_windows_io_path(zip_path), "r") as zf:
            infos = validate_zip_entries_count(zf, max_entries=DEFAULT_MAX_ZIP_ENTRIES * 4)
            target_info = None
            stem_low = book_stem.lower()
            for info in infos:
                if info.is_dir():
                    continue
                name = info.filename.replace("\\", "/").lstrip("/")
                if name == book_stem or name.lower() == stem_low:
                    target_info = info
                    break
                base_name = os.path.basename(name)
                if base_name.lower() == stem_low or base_name.lower().startswith(stem_low + "."):
                    target_info = info
                    break
            if target_info is None:
                return (None, "")
            raw = read_zip_entry_streaming(zf, target_info, max_bytes=MAX_SIDECAR_IMAGE_BYTES)
        if not raw:
            return (None, "")
        decoded, mime = decode_jxl_if_needed(raw)
        if decoded:
            return (decoded, mime)
        return (None, "")
    except Exception as exc:
        logger.debug("Не удалось прочитать обложку %s из %s: %s", book_stem, zip_path, exc)
        return (None, "")


def read_flibrary_images(
    inpx_path: str,
    archive_stem: str,
    book_stem: str,
    needed_ids: set[str],
    *,
    archive_path: str | None = None,
    books_dir: str = "",
    extra_sources: dict[str, str] | None = None,
    extra_sources_disabled: tuple[str, ...] | list[str] | set[str] | None = None,
) -> dict[str, tuple[bytes, str]]:
    """Читает иллюстрации книги из ``images/<archive_stem>.zip`` (записи ``<book_stem>/<id>``)."""
    result: dict[str, tuple[bytes, str]] = {}
    if not needed_ids or not book_stem:
        return result
    zip_path = _find_sidecar_zip(
        inpx_path,
        archive_path,
        "images",
        archive_stem,
        books_dir=books_dir,
        extra_sources=extra_sources,
        extra_sources_disabled=extra_sources_disabled,
    )
    if not zip_path:
        return result

    prefix = f"{book_stem}/"
    prefix_low = prefix.lower()
    needed_low = {nid.lower(): nid for nid in needed_ids}
    budget = ZipReadBudget(
        max_total_bytes=MAX_SIDECAR_TOTAL_BYTES,
        max_entry_bytes=MAX_SIDECAR_IMAGE_BYTES,
    )

    try:
        with zipfile.ZipFile(prepare_windows_io_path(zip_path), "r") as zf:
            infos = validate_zip_entries_count(zf, max_entries=DEFAULT_MAX_ZIP_ENTRIES * 8)
            for info in infos:
                if info.is_dir():
                    continue
                norm = info.filename.replace("\\", "/").lstrip("/")
                if not norm.lower().startswith(prefix_low):
                    continue
                rel_id = norm[len(prefix) :]
                orig_id = needed_low.get(rel_id.lower())
                if orig_id is None:
                    continue
                raw = read_zip_entry_streaming(
                    zf,
                    info,
                    max_bytes=MAX_SIDECAR_IMAGE_BYTES,
                    budget=budget,
                )
                if not raw:
                    continue
                decoded, mime = decode_jxl_if_needed(raw)
                if decoded:
                    result[orig_id] = (decoded, mime or "application/octet-stream")
                if len(result) >= len(needed_ids):
                    break
    except Exception as exc:
        logger.debug("Не удалось прочитать изображения %s из %s: %s", book_stem, zip_path, exc)
    return result


def extract_referenced_binary_ids(xml_bytes: bytes) -> list[str]:
    """Возвращает упорядоченный список уникальных локальных ссылок ``#id`` из FB2 XML."""
    if not xml_bytes:
        return []
    seen: set[str] = set()
    ordered: list[str] = []
    for match in _HREF_LOCAL_RE.finditer(xml_bytes):
        try:
            ref_id = match.group(1).decode("utf-8", errors="ignore").strip()
        except Exception:
            continue
        if ref_id and ref_id not in seen:
            seen.add(ref_id)
            ordered.append(ref_id)
    return ordered


def _escape_xml_attr(val: str) -> str:
    return (
        str(val or "")
        .replace("&", "&amp;")
        .replace('"', "&quot;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def reconstruct_fb2_with_binaries(
    xml_bytes: bytes,
    *,
    cover_data: tuple[bytes, str] | None = None,
    images_map: dict[str, tuple[bytes, str]] | None = None,
) -> bytes:
    """Встраивает недостающие ``<binary>`` элементы (обложка и иллюстрации) перед ``</FictionBook>``."""
    if not xml_bytes:
        return xml_bytes

    existing_ids: set[str] = set()
    for m in _EXISTING_BINARY_ID_RE.finditer(xml_bytes):
        try:
            existing_ids.add(m.group(1).decode("utf-8", errors="ignore").strip().lower())
        except Exception:
            continue

    blocks: list[bytes] = []

    def _append_binary(bin_id: str, data: bytes, mime: str) -> None:
        if not bin_id or not data:
            return
        if bin_id.lower() in existing_ids:
            return
        existing_ids.add(bin_id.lower())
        b64_raw = base64.b64encode(data)
        lines = [b64_raw[i : i + 76] for i in range(0, len(b64_raw), 76)]
        b64_wrapped = b"\n".join(lines)
        safe_id = _escape_xml_attr(bin_id).encode("ascii", errors="ignore")
        safe_mime = _escape_xml_attr(mime or "image/jpeg").encode("ascii", errors="ignore")
        blocks.append(
            b'\n<binary id="' + safe_id + b'" content-type="' + safe_mime + b'">\n' + b64_wrapped + b"\n</binary>"
        )

    if cover_data is not None and cover_data[0]:
        _append_binary("cover", cover_data[0], cover_data[1] or "image/jpeg")

    for img_id, (img_bytes, img_mime) in (images_map or {}).items():
        if img_bytes:
            _append_binary(img_id, img_bytes, img_mime)

    if not blocks:
        return xml_bytes

    payload = b"".join(blocks) + b"\n"
    matches = list(_CLOSING_FICTIONBOOK_RE.finditer(xml_bytes))
    if matches:
        insert_pos = matches[-1].start()
        return xml_bytes[:insert_pos] + payload + xml_bytes[insert_pos:]
    return xml_bytes + payload
