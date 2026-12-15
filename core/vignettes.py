"""Хранилище, кураторские наборы, валидация и SVG-санитизация виньеток для fb2cng и превью."""

from __future__ import annotations

import io
import os
import re
import shutil
import tempfile
import xml.etree.ElementTree as ET
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from core.fs_utils import atomic_replace, ensure_within_dir

VIGNETTES_DIR_NAME = "vignettes"
VIGNETTE_VALUE_NONE = ""
VIGNETTE_VALUE_BUILTIN = "builtin"

ALLOWED_VIGNETTE_EXTENSIONS = frozenset({".svg", ".png", ".jpg", ".jpeg", ".webp"})
MAX_VIGNETTE_FILE_BYTES = 2 * 1024 * 1024  # 2 MiB
MAX_VIGNETTE_PIXELS = 4_000_000  # 4 MP

# 8 нативных слотов document.vignettes в fb2cng
VIGNETTE_SLOTS: tuple[str, ...] = (
    "book.title_top",
    "book.title_bottom",
    "chapter.title_top",
    "chapter.title_bottom",
    "chapter.end",
    "section.title_top",
    "section.title_bottom",
    "section.end",
)

VIGNETTE_PACK_NONE = "none"
VIGNETTE_PACK_BUILTIN = "builtin"
VIGNETTE_PACK_CLASSIC = "classic"
VIGNETTE_PACK_MINIMAL = "minimal"
VIGNETTE_PACK_VINTAGE = "vintage"
VIGNETTE_PACK_GEOMETRIC = "geometric"
VIGNETTE_PACK_CUSTOM = "custom"

VIGNETTE_PACK_ORDER: tuple[str, ...] = (
    VIGNETTE_PACK_BUILTIN,
    VIGNETTE_PACK_CLASSIC,
    VIGNETTE_PACK_MINIMAL,
    VIGNETTE_PACK_VINTAGE,
    VIGNETTE_PACK_GEOMETRIC,
    VIGNETTE_PACK_CUSTOM,
)

VIGNETTE_PACK_SLOTS: dict[str, dict[str, str]] = {
    VIGNETTE_PACK_NONE: {slot: VIGNETTE_VALUE_NONE for slot in VIGNETTE_SLOTS},
    VIGNETTE_PACK_BUILTIN: {slot: VIGNETTE_VALUE_BUILTIN for slot in VIGNETTE_SLOTS},
    VIGNETTE_PACK_CLASSIC: {
        "book.title_top": "vignettes/classic_book_top.svg",
        "book.title_bottom": "vignettes/classic_book_bottom.svg",
        "chapter.title_top": "vignettes/classic_chapter_top.svg",
        "chapter.title_bottom": "vignettes/classic_chapter_bottom.svg",
        "chapter.end": "vignettes/classic_end.svg",
        "section.title_top": VIGNETTE_VALUE_NONE,
        "section.title_bottom": "vignettes/classic_chapter_bottom.svg",
        "section.end": VIGNETTE_VALUE_NONE,
    },
    VIGNETTE_PACK_MINIMAL: {
        "book.title_top": "vignettes/minimal_line_top.svg",
        "book.title_bottom": "vignettes/minimal_line_bottom.svg",
        "chapter.title_top": "vignettes/minimal_chapter_top.svg",
        "chapter.title_bottom": "vignettes/minimal_chapter_bottom.svg",
        "chapter.end": "vignettes/minimal_asterism.svg",
        "section.title_top": VIGNETTE_VALUE_NONE,
        "section.title_bottom": "vignettes/minimal_line_bottom.svg",
        "section.end": VIGNETTE_VALUE_NONE,
    },
    VIGNETTE_PACK_VINTAGE: {
        "book.title_top": "vignettes/vintage_book_top.svg",
        "book.title_bottom": "vignettes/vintage_book_bottom.svg",
        "chapter.title_top": "vignettes/vintage_chapter_top.svg",
        "chapter.title_bottom": "vignettes/vintage_chapter_bottom.svg",
        "chapter.end": "vignettes/vintage_end.svg",
        "section.title_top": VIGNETTE_VALUE_NONE,
        "section.title_bottom": "vignettes/vintage_chapter_bottom.svg",
        "section.end": VIGNETTE_VALUE_NONE,
    },
    VIGNETTE_PACK_GEOMETRIC: {
        "book.title_top": "vignettes/geo_book_top.svg",
        "book.title_bottom": "vignettes/geo_book_bottom.svg",
        "chapter.title_top": "vignettes/geo_chapter_top.svg",
        "chapter.title_bottom": "vignettes/geo_chapter_bottom.svg",
        "chapter.end": "vignettes/geo_end.svg",
        "section.title_top": VIGNETTE_VALUE_NONE,
        "section.title_bottom": "vignettes/geo_chapter_bottom.svg",
        "section.end": VIGNETTE_VALUE_NONE,
    },
}

BUILTIN_VIGNETTE_FILENAMES: frozenset[str] = frozenset(
    os.path.basename(val)
    for pack_id, mapping in VIGNETTE_PACK_SLOTS.items()
    if pack_id not in (VIGNETTE_PACK_NONE, VIGNETTE_PACK_BUILTIN)
    for val in mapping.values()
    if val and val != VIGNETTE_VALUE_BUILTIN
)

_SVG_NS = "http://www.w3.org/2000/svg"
ET.register_namespace("", _SVG_NS)

_SAFE_BASENAME_RE = re.compile(r"^[A-Za-z0-9._ -]+$")
_XXE_DECL_RE = re.compile(rb"<!\s*(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)
_DISALLOWED_SVG_TAGS = frozenset(
    {
        "script",
        "foreignobject",
        "iframe",
        "object",
        "embed",
        "applet",
        "audio",
        "video",
        "handler",
        "animate",
        "animatemotion",
        "animatetransform",
        "set",
        "image",
    }
)
_UNSAFE_CSS_RE = re.compile(
    r"(?:@import|expression\s*\(|javascript:|vbscript:|behavior\s*:|url\s*\(\s*['\"]?\s*(?!#))",
    re.IGNORECASE,
)
_UNSAFE_HREF_RE = re.compile(
    r"^\s*(?:https?:|ftp:|file:|javascript:|vbscript:|data:|//)",
    re.IGNORECASE,
)


class VignetteSecurityError(ValueError):
    """Ошибка безопасности или формата файла виньетки."""


@dataclass(frozen=True)
class VignetteAsset:
    """Описание доступной виньетки в каталоге vignettes/."""

    filename: str
    rel_value: str  # "vignettes/<filename>"
    abs_path: str
    is_builtin: bool
    ext: str


def _local_tag(tag: str) -> str:
    if "}" in tag:
        return tag.rsplit("}", 1)[1].lower()
    return tag.lower()


def sanitize_vignette_filename(name: str) -> str:
    """Возвращает безопасное имя файла виньетки (только basename) или '' если имя недопустимо."""
    raw = str(name or "").strip()
    if not raw or "\x00" in raw:
        return ""
    if "/" in raw or "\\" in raw:
        return ""
    if raw in (".", "..") or raw.startswith("."):
        return ""
    ext = os.path.splitext(raw)[1].lower()
    if ext not in ALLOWED_VIGNETTE_EXTENSIONS:
        return ""
    # Запрещаем управляющие символы и опасные символы в имени файла
    if any(ord(ch) < 32 or ch in '<>:"|?*' for ch in raw):
        return ""
    return raw


def normalize_vignette_slot_value(value: Any) -> str:
    """Нормализует значение одного слота виньетки: '', 'builtin' или 'vignettes/<safe_basename>'."""
    raw = str(value or "").strip()
    if not raw:
        return VIGNETTE_VALUE_NONE
    if raw.lower() == VIGNETTE_VALUE_BUILTIN:
        return VIGNETTE_VALUE_BUILTIN
    norm = raw.replace("\\", "/")
    if norm.startswith("./"):
        norm = norm[2:]
    prefix = f"{VIGNETTES_DIR_NAME}/"
    candidate = norm[len(prefix) :] if norm.startswith(prefix) else norm
    safe_name = sanitize_vignette_filename(candidate)
    if not safe_name:
        return VIGNETTE_VALUE_NONE
    return f"{VIGNETTES_DIR_NAME}/{safe_name}"


def normalize_vignettes_map(raw: Mapping[str, Any] | None) -> dict[str, str]:
    """Возвращает нормализованный словарь для всех 8 слотов fb2cng."""
    result = {slot: VIGNETTE_VALUE_NONE for slot in VIGNETTE_SLOTS}
    if not isinstance(raw, Mapping):
        return result
    for slot in VIGNETTE_SLOTS:
        if slot in raw:
            result[slot] = normalize_vignette_slot_value(raw.get(slot))
    return result


def get_pack_slot_mapping(pack_id: str) -> dict[str, str]:
    """Возвращает копию карты слотов для выбранного набора виньеток."""
    key = str(pack_id or "").strip().lower()
    tpl = VIGNETTE_PACK_SLOTS.get(key)
    if tpl is None:
        return {slot: VIGNETTE_VALUE_NONE for slot in VIGNETTE_SLOTS}
    return dict(tpl)


def detect_pack_from_slots(slots: Mapping[str, Any] | None) -> str:
    """Определяет ID набора виньеток по карте слотов (или 'custom')."""
    norm = normalize_vignettes_map(slots)
    for pack_id, expected in VIGNETTE_PACK_SLOTS.items():
        if norm == expected:
            return pack_id
    return VIGNETTE_PACK_CUSTOM


def resolve_vignette_file_path(value: str, base_dir: str) -> str:
    """Разрешает значение слота 'vignettes/<name>' в абсолютный путь строго внутри <base_dir>/vignettes."""
    norm = normalize_vignette_slot_value(value)
    if not norm or norm == VIGNETTE_VALUE_BUILTIN or not base_dir:
        return ""
    vignettes_dir = os.path.abspath(os.path.join(base_dir, VIGNETTES_DIR_NAME))
    fname = norm.split("/", 1)[1]
    candidate = os.path.abspath(os.path.join(vignettes_dir, fname))
    try:
        ensure_within_dir(vignettes_dir, candidate)
    except ValueError:
        return ""
    return candidate if os.path.isfile(candidate) else ""


def sanitize_svg_bytes(raw: bytes, *, max_bytes: int = MAX_VIGNETTE_FILE_BYTES) -> bytes:
    """Проверяет и санитизирует SVG-виньетку, удаляя скрипты, XXE, foreignObject и внешние ссылки."""
    if not isinstance(raw, (bytes, bytearray)) or not raw:
        raise VignetteSecurityError("empty_svg")
    if len(raw) > max_bytes:
        raise VignetteSecurityError("vignette_too_large")
    if _XXE_DECL_RE.search(raw):
        raise VignetteSecurityError("svg_xxe_forbidden")

    try:
        root = ET.fromstring(bytes(raw))
    except ET.ParseError as exc:
        raise VignetteSecurityError("invalid_svg_xml") from exc

    if _local_tag(root.tag) != "svg":
        raise VignetteSecurityError("not_svg_root")

    def _clean_elem(elem: ET.Element) -> None:
        # Удаляем опасные дочерние элементы
        for child in list(elem):
            ltag = _local_tag(child.tag)
            if ltag in _DISALLOWED_SVG_TAGS:
                elem.remove(child)
                continue
            if ltag == "style":
                css_text = "".join(child.itertext())
                if _UNSAFE_CSS_RE.search(css_text):
                    elem.remove(child)
                    continue
            _clean_elem(child)

        # Очищаем опасные атрибуты
        for attr_name in list(elem.attrib.keys()):
            lattr = _local_tag(attr_name)
            val = str(elem.attrib.get(attr_name, "") or "")
            if lattr.startswith("on"):
                del elem.attrib[attr_name]
                continue
            if lattr in ("href", "src"):
                if _UNSAFE_HREF_RE.match(val):
                    del elem.attrib[attr_name]
                    continue
            if lattr == "style" and _UNSAFE_CSS_RE.search(val):
                del elem.attrib[attr_name]
                continue

    _clean_elem(root)
    out = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    if len(out) > max_bytes:
        raise VignetteSecurityError("vignette_too_large")
    return out


def _has_valid_raster_magic(head: bytes, ext: str) -> bool:
    if ext == ".png":
        return head.startswith(b"\x89PNG\r\n\x1a\n")
    if ext in (".jpg", ".jpeg"):
        return head.startswith(b"\xff\xd8\xff")
    if ext == ".webp":
        return len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP"
    return False


def _validate_raster_bytes(raw: bytes, ext: str) -> None:
    if not _has_valid_raster_magic(raw[:16], ext):
        raise VignetteSecurityError("invalid_image_magic")
    try:
        from PIL import Image

        with Image.open(io.BytesIO(raw)) as img:
            width, height = img.size
            if width <= 0 or height <= 0 or (width * height) > MAX_VIGNETTE_PIXELS:
                raise VignetteSecurityError("vignette_dimensions_invalid")
            img.verify()
    except VignetteSecurityError:
        raise
    except Exception as exc:
        raise VignetteSecurityError("invalid_image_data") from exc


def is_valid_vignette_file(filepath: str, *, max_bytes: int = MAX_VIGNETTE_FILE_BYTES) -> bool:
    """Проверяет, является ли файл валидной и безопасной виньеткой (SVG или растр)."""
    if not filepath or not os.path.isfile(filepath):
        return False
    ext = os.path.splitext(filepath)[1].lower()
    if ext not in ALLOWED_VIGNETTE_EXTENSIONS:
        return False
    try:
        size = os.path.getsize(filepath)
        if size <= 0 or size > max_bytes:
            return False
        with open(filepath, "rb") as fh:
            raw = fh.read(max_bytes + 1)
        if len(raw) > max_bytes:
            return False
        if ext == ".svg":
            sanitize_svg_bytes(raw, max_bytes=max_bytes)
            return True
        _validate_raster_bytes(raw, ext)
        return True
    except (OSError, VignetteSecurityError):
        return False


def list_available_vignettes(vignettes_dir: str) -> list[VignetteAsset]:
    """Возвращает список валидных виньеток из vignettes_dir (встроенные первыми, затем пользовательские)."""
    if not vignettes_dir or not os.path.isdir(vignettes_dir):
        return []
    abs_dir = os.path.abspath(vignettes_dir)
    assets: list[VignetteAsset] = []
    try:
        entries = sorted(os.listdir(abs_dir), key=lambda s: s.lower())
    except OSError:
        return []

    for name in entries:
        safe = sanitize_vignette_filename(name)
        if not safe:
            continue
        full = os.path.join(abs_dir, safe)
        if not os.path.isfile(full):
            continue
        ext = os.path.splitext(safe)[1].lower()
        assets.append(
            VignetteAsset(
                filename=safe,
                rel_value=f"{VIGNETTES_DIR_NAME}/{safe}",
                abs_path=full,
                is_builtin=safe in BUILTIN_VIGNETTE_FILENAMES,
                ext=ext,
            )
        )

    assets.sort(key=lambda a: (not a.is_builtin, a.filename.lower()))
    return assets


def install_user_vignettes(
    filepaths: Sequence[str],
    dst_dir: str,
    *,
    max_bytes: int = MAX_VIGNETTE_FILE_BYTES,
) -> tuple[list[str], list[tuple[str, str]]]:
    """Валидирует, санитизирует (для SVG) и атомарно устанавливает пользовательские виньетки в dst_dir."""
    installed: list[str] = []
    errors: list[tuple[str, str]] = []
    if not filepaths:
        return installed, errors

    abs_dst = os.path.abspath(dst_dir)
    os.makedirs(abs_dst, exist_ok=True)

    for src in filepaths:
        orig_name = os.path.basename(str(src or "").strip()) or str(src or "")
        ext = os.path.splitext(orig_name)[1].lower()
        if ext not in ALLOWED_VIGNETTE_EXTENSIONS:
            errors.append((orig_name, "unsupported_format"))
            continue
        safe_name = sanitize_vignette_filename(orig_name)
        if not safe_name:
            # Нормализуем имя, если в исходном имени были нежелательные символы
            stem = re.sub(r"[^A-Za-z0-9._ -]+", "_", os.path.splitext(orig_name)[0]).strip(" ._")
            safe_name = f"{stem or 'vignette'}{ext}"
        if not os.path.isfile(src):
            errors.append((orig_name, "file_not_found"))
            continue
        try:
            size = os.path.getsize(src)
        except OSError:
            errors.append((orig_name, "read_error"))
            continue
        if size <= 0:
            errors.append((orig_name, "empty_file"))
            continue
        if size > max_bytes:
            errors.append((orig_name, "vignette_too_large"))
            continue

        try:
            with open(src, "rb") as fh:
                raw = fh.read(max_bytes + 1)
            if len(raw) > max_bytes:
                errors.append((orig_name, "vignette_too_large"))
                continue
            if ext == ".svg":
                payload = sanitize_svg_bytes(raw, max_bytes=max_bytes)
            else:
                _validate_raster_bytes(raw, ext)
                payload = raw
        except VignetteSecurityError as exc:
            errors.append((orig_name, str(exc)))
            continue
        except OSError:
            errors.append((orig_name, "read_error"))
            continue

        dst_path = os.path.abspath(os.path.join(abs_dst, safe_name))
        try:
            ensure_within_dir(abs_dst, dst_path)
        except ValueError:
            errors.append((orig_name, "invalid_path"))
            continue

        tmp_path = ""
        try:
            fd, tmp_path = tempfile.mkstemp(prefix=".fbc_vig_", suffix=ext, dir=abs_dst)
            try:
                with os.fdopen(fd, "wb") as out_fh:
                    out_fh.write(payload)
            except Exception:
                try:
                    os.close(fd)
                except OSError:
                    pass
                raise
            atomic_replace(tmp_path, dst_path)
            tmp_path = ""
            installed.append(safe_name)
        except OSError:
            errors.append((orig_name, "write_error"))
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass

    return installed, errors


def copy_vignettes_dir_for_work(src_dir: str, dst_dir: str) -> str | None:
    """Копирует валидные файлы виньеток в рабочую директорию без симлинков (безопасно для Windows/macOS)."""
    if not src_dir or not os.path.isdir(src_dir):
        return None
    assets = list_available_vignettes(src_dir)
    if not assets:
        return None
    copied = 0
    for asset in assets:
        if not is_valid_vignette_file(asset.abs_path):
            continue
        if copied == 0:
            os.makedirs(dst_dir, exist_ok=True)
        dst_file = os.path.join(dst_dir, asset.filename)
        try:
            shutil.copy2(asset.abs_path, dst_file)
            copied += 1
        except OSError:
            continue
    return dst_dir if copied > 0 else None
