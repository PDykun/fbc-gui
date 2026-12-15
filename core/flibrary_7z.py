"""Изолированный модуль поддержки сжатых коллекций FLibrary (INPX + .7z + covers/images ZIP + JXL).

Не модифицирует классический INPX-модуль (core/inpx_parser.py, core/inpx_library.py) и конвейер
конвертера: для отправки в конвертер/ридер собирает валидный .fb2 с восстановленными <binary>
в управляемый локальный кэш и отдаёт обычный путь к файлу (archive_entry=None).

Для распаковки .7z использует системный CLI 7zz/7z/7za (без py7zr).
Для декодирования JPEG XL (.jxl) использует pillow-jxl-plugin.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
import zipfile
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any

from core.fb2_processor import extract_cover_from_fb2, parse_metadata
from core.fs_utils import atomic_replace, prepare_windows_io_path
from core.inpx_parser import build_inpx_library_meta, load_book_preview_details, resolve_book_source
from core.logger import get_logger
from core.online_libraries.models import (
    FLIBRARY_EXTRA_ANNOTATIONS,
    FLIBRARY_EXTRA_COMPILATIONS,
    FLIBRARY_EXTRA_COVERS_DIR,
    FLIBRARY_EXTRA_DIR_KEYS,
    FLIBRARY_EXTRA_IMAGES_DIR,
    FLIBRARY_EXTRA_REVIEWS_DIR,
    VALID_FLIBRARY_EXTRA_KEYS,
)
from core.zip_security import (
    DEFAULT_MAX_ZIP_ENTRIES,
    ZipReadBudget,
    read_zip_entry_streaming,
    validate_zip_entries_count,
)

logger = get_logger("flibrary_7z")

DEFAULT_7Z_TIMEOUT_SEC = 45.0
MAX_7Z_ENTRY_BYTES = 100 * 1024 * 1024  # 100 МБ на один .fb2
MAX_SIDECAR_IMAGE_BYTES = 32 * 1024 * 1024  # 32 МБ на одно изображение
MAX_SIDECAR_TOTAL_BYTES = 256 * 1024 * 1024  # 256 МБ на все изображения одной книги
MAX_ANNOTATIONS_XML_BYTES = 16 * 1024 * 1024  # 16 МБ на один XML-файл папки аннотаций
MAX_REVIEWS_ADDITIONAL_BYTES = 128 * 1024 * 1024  # 128 МБ на JSON-сводку отзывов
MAX_BOOK_REVIEWS_JSON_BYTES = 8 * 1024 * 1024  # 8 МБ на JSON-файл отзывов одной книги
MAX_COMPILATIONS_JSON_BYTES = 128 * 1024 * 1024  # 128 МБ на JSON сборников
MAX_JXL_IMAGE_PIXELS = 80_000_000
DEFAULT_CACHE_MAX_FILES = 100
DEFAULT_CACHE_MAX_BYTES = 512 * 1024 * 1024  # 512 МБ
_ANNOTATIONS_CACHE_MAX_FOLDERS = 8
_ANNOTATIONS_CACHE_LOCK = threading.Lock()
_ANNOTATIONS_FOLDER_CACHE: OrderedDict[tuple[str, float, str], dict[str, str]] = OrderedDict()
_REVIEWS_CACHE_MAX = 4
_REVIEWS_ENTRY_INDEX_MAX = 256
_REVIEWS_CACHE_LOCK = threading.Lock()
_REVIEWS_ADDITIONAL_CACHE: OrderedDict[tuple[str, float], dict[tuple[str, str], tuple[float, int]]] = OrderedDict()
_REVIEWS_ENTRY_INDEX_CACHE: OrderedDict[tuple[str, float], dict[tuple[str, str], str]] = OrderedDict()
_REVIEWS_ARCHIVE_RE = re.compile(r"^\d{6}\.(?:7z|zip)$", re.IGNORECASE)

_JXL_CODESTREAM_MAGIC = b"\xff\x0a"
_JXL_CONTAINER_MAGIC = b"\x00\x00\x00\x0cJXL \x0d\x0a\x87\x0a"

_HREF_LOCAL_RE = re.compile(
    rb"""(?:xlink:|l:)?href\s*=\s*["']#([^"'\s<>]+)["']""",
    re.IGNORECASE,
)
_EXISTING_BINARY_ID_RE = re.compile(
    rb"""<binary\b[^>]*\bid\s*=\s*["']([^"']+)["']""",
    re.IGNORECASE,
)
_CLOSING_FICTIONBOOK_RE = re.compile(rb"</\s*(?:[A-Za-z0-9_.-]+:)?FictionBook\s*>", re.IGNORECASE)
_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_SAFE_STEM_RE = re.compile(r"[^A-Za-z0-9_.-]+")


class SevenZipNotFoundError(RuntimeError):
    """В системе не найден исполняемый файл 7zz / 7z / 7za."""


class Flibrary7zError(RuntimeError):
    """Ошибка извлечения или сборки книги из сжатой коллекции FLibrary."""


def _subprocess_creationflags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform.startswith("win") else 0


def _is_executable_file(path: str) -> bool:
    if not path or not os.path.isfile(path):
        return False
    if sys.platform.startswith("win"):
        return True
    return os.access(path, os.X_OK)


def find_7z_executable(custom_path: str = "") -> str | None:
    """Ищет системный CLI 7zz / 7z / 7za (сначала пользовательский путь, затем PATH и стандартные каталоги)."""
    raw_custom = str(custom_path or "").strip()
    if raw_custom:
        expanded = os.path.abspath(os.path.expanduser(raw_custom))
        if _is_executable_file(expanded):
            return expanded
        return None

    for name in ("7zz", "7z", "7za"):
        found = shutil.which(name)
        if found and _is_executable_file(found):
            return found

    candidates: list[str] = []
    if sys.platform.startswith("win"):
        for env_key in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432"):
            base = os.environ.get(env_key, "")
            if base:
                candidates.append(os.path.join(base, "7-Zip", "7z.exe"))
        candidates.extend(
            [
                r"C:\Program Files\7-Zip\7z.exe",
                r"C:\Program Files (x86)\7-Zip\7z.exe",
            ]
        )
    elif sys.platform == "darwin":
        candidates.extend(
            [
                "/opt/homebrew/bin/7zz",
                "/usr/local/bin/7zz",
                "/opt/homebrew/bin/7z",
                "/usr/local/bin/7z",
                "/opt/local/bin/7z",
            ]
        )
    else:
        candidates.extend(["/usr/bin/7zz", "/usr/bin/7z", "/usr/local/bin/7zz", "/usr/local/bin/7z"])

    for cand in candidates:
        if _is_executable_file(cand):
            return cand
    return None


def is_jxl_decoder_available() -> bool:
    """Проверяет доступность декодера JPEG XL (pillow-jxl-plugin)."""
    try:
        import pillow_jxl  # noqa: F401

        return True
    except ImportError:
        return False


def detect_image_format(data: bytes) -> tuple[str, str]:
    """Определяет формат и MIME-тип изображения по magic bytes."""
    if not data:
        return ("", "")
    if data.startswith(_JXL_CODESTREAM_MAGIC) or data.startswith(_JXL_CONTAINER_MAGIC):
        return ("jxl", "image/jxl")
    if data.startswith(b"\xff\xd8\xff"):
        return ("jpg", "image/jpeg")
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ("png", "image/png")
    if data.startswith((b"GIF87a", b"GIF89a")):
        return ("gif", "image/gif")
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ("webp", "image/webp")
    if data.startswith(b"BM"):
        return ("bmp", "image/bmp")
    return ("bin", "application/octet-stream")


def decode_jxl_if_needed(data: bytes, *, jpeg_quality: int = 92) -> tuple[bytes, str]:
    """Если данные в формате JXL — декодирует в JPEG/PNG через pillow-jxl-plugin; иначе возвращает как есть."""
    if not data:
        return (b"", "")
    fmt, mime = detect_image_format(data)
    if fmt != "jxl":
        return (data, mime)

    try:
        import pillow_jxl  # noqa: F401
        from PIL import Image
    except ImportError:
        logger.warning("pillow-jxl-plugin не установлен: невозможно декодировать JXL-изображение.")
        return (b"", "")

    try:
        with Image.open(io.BytesIO(data)) as img:
            w, h = img.size
            if w <= 0 or h <= 0 or (w * h) > MAX_JXL_IMAGE_PIXELS:
                logger.warning("JXL-изображение превышает допустимый размер в пикселях: %dx%d", w, h)
                return (b"", "")
            has_alpha = img.mode in ("RGBA", "LA", "PA") or (
                img.mode == "P" and "transparency" in img.info
            )
            out = io.BytesIO()
            if has_alpha:
                img.convert("RGBA").save(out, format="PNG")
                return (out.getvalue(), "image/png")
            conv = img if img.mode in ("RGB", "L") else img.convert("RGB")
            conv.save(out, format="JPEG", quality=max(70, min(98, int(jpeg_quality))))
            return (out.getvalue(), "image/jpeg")
    except Exception as exc:
        logger.debug("Не удалось декодировать JXL-изображение: %s", exc)
        return (b"", "")


def _validate_7z_entry_name(entry_name: str) -> str:
    clean = str(entry_name or "").strip().replace("\\", "/")
    if not clean or "\x00" in clean:
        raise ValueError(f"Некорректное имя записи в 7z-архиве: {entry_name!r}")
    if clean.startswith("/") or _WINDOWS_DRIVE_RE.match(clean):
        raise ValueError(f"Запрещённый абсолютный путь записи 7z: {entry_name!r}")
    parts = [p for p in clean.split("/") if p]
    if any(p in (".", "..") for p in parts):
        raise ValueError(f"Обнаружен Path Slip в имени записи 7z: {entry_name!r}")
    return "/".join(parts)


def extract_entry_from_7z(
    archive_path: str,
    entry_name: str,
    *,
    seven_zip_path: str = "",
    max_bytes: int = MAX_7Z_ENTRY_BYTES,
    timeout_sec: float = DEFAULT_7Z_TIMEOUT_SEC,
    cancel_event=None,
) -> bytes:
    """Извлекает одну запись из .7z прямо в память через ``7z e -so`` с лимитом размера и таймаутом."""
    if cancel_event is not None and cancel_event.is_set():
        raise Flibrary7zError("Извлечение из .7z отменено.")
    if not archive_path or not os.path.isfile(prepare_windows_io_path(archive_path)):
        raise FileNotFoundError(f"Архив .7z не найден: {archive_path}")

    safe_entry = _validate_7z_entry_name(entry_name)
    exe = find_7z_executable(seven_zip_path)
    if not exe:
        raise SevenZipNotFoundError(
            "Системный архиватор 7z / 7zz не найден. Установите 7-Zip (Windows) или sevenzip (macOS) "
            "либо укажите путь к нему в настройках библиотеки."
        )

    cmd = [exe, "e", "-so", "-bd", "-y", "--", os.path.abspath(archive_path), safe_entry]
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=_subprocess_creationflags(),
    )

    out_chunks: list[bytes] = []
    err_chunks: list[bytes] = []
    out_state = {"total": 0, "overflow": False}

    def _drain_stdout() -> None:
        stream = proc.stdout
        if stream is None:
            return
        try:
            while True:
                chunk = stream.read(65536)
                if not chunk:
                    break
                out_state["total"] += len(chunk)
                if out_state["total"] > max_bytes:
                    out_state["overflow"] = True
                    try:
                        proc.kill()
                    except Exception:
                        pass
                    break
                out_chunks.append(chunk)
        except Exception:
            pass
        finally:
            try:
                stream.close()
            except Exception:
                pass

    def _drain_stderr() -> None:
        stream = proc.stderr
        if stream is None:
            return
        try:
            total_err = 0
            while True:
                chunk = stream.read(16384)
                if not chunk:
                    break
                if total_err < 65536:
                    err_chunks.append(chunk)
                    total_err += len(chunk)
        except Exception:
            pass
        finally:
            try:
                stream.close()
            except Exception:
                pass

    t_out = threading.Thread(target=_drain_stdout, daemon=True)
    t_err = threading.Thread(target=_drain_stderr, daemon=True)
    t_out.start()
    t_err.start()

    deadline = time.monotonic() + max(1.0, float(timeout_sec))
    try:
        while proc.poll() is None:
            if cancel_event is not None and cancel_event.is_set():
                try:
                    proc.terminate()
                    proc.wait(timeout=2.0)
                except Exception:
                    try:
                        proc.kill()
                        proc.wait(timeout=2.0)
                    except Exception:
                        pass
                raise Flibrary7zError("Извлечение из .7z отменено.")
            if time.monotonic() >= deadline:
                try:
                    proc.terminate()
                    proc.wait(timeout=2.0)
                except Exception:
                    try:
                        proc.kill()
                        proc.wait(timeout=2.0)
                    except Exception:
                        pass
                raise TimeoutError(f"Превышен таймаут извлечения из .7z ({timeout_sec:.0f} с).")
            time.sleep(0.02)
    finally:
        if proc.poll() is None:
            try:
                proc.kill()
                proc.wait(timeout=2.0)
            except Exception:
                pass
        t_out.join(timeout=2.0)
        t_err.join(timeout=2.0)

    if out_state["overflow"]:
        raise Flibrary7zError(f"Файл {safe_entry} превышает допустимый лимит размера ({max_bytes} байт).")

    if proc.returncode != 0:
        err_text = b"".join(err_chunks).decode("utf-8", errors="replace").strip()
        raise Flibrary7zError(
            f"Ошибка 7z (код {proc.returncode}) при чтении {safe_entry}: {err_text or 'нет подробностей'}"
        )

    return b"".join(out_chunks)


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


def clear_flibrary_annotations_cache() -> None:
    """Очищает LRU-кэш распакованных XML-папок аннотаций FLibrary."""
    with _ANNOTATIONS_CACHE_LOCK:
        _ANNOTATIONS_FOLDER_CACHE.clear()


def _local_xml_tag(tag: str) -> str:
    if "}" in tag:
        return tag.rsplit("}", 1)[-1].lower()
    return tag.lower()


def _parse_annotations_folder_xml(xml_bytes: bytes) -> dict[str, str]:
    """Парсит XML одной папки из ``annotations.7z`` / ``annotations.zip`` в словарь ``{name_low: annotation}``."""
    if not xml_bytes or b"<!entity" in xml_bytes.lower():
        return {}
    root = None
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError:
        try:
            text = xml_bytes.decode("utf-8", errors="replace")
            root = ET.fromstring(text)
        except ET.ParseError:
            return {}
    if root is None:
        return {}

    mapping: dict[str, str] = {}
    for elem in root.iter():
        if _local_xml_tag(elem.tag) != "file":
            continue
        raw_name = str(elem.attrib.get("name") or "").strip()
        if not raw_name:
            continue
        p_nodes = [ch for ch in list(elem) if _local_xml_tag(ch.tag) == "p"]
        if p_nodes:
            parts = []
            for p_el in p_nodes:
                txt = " ".join("".join(p_el.itertext()).split())
                if txt:
                    parts.append(txt)
            annotation = "\n\n".join(parts)
        else:
            raw_text = "".join(elem.itertext()).strip()
            lines = [" ".join(line.split()) for line in raw_text.splitlines()]
            annotation = "\n".join(line for line in lines if line)
        if not annotation:
            continue
        low_name = raw_name.lower()
        mapping[low_name] = annotation
        stem_low = os.path.splitext(low_name)[0]
        if stem_low and stem_low not in mapping:
            mapping[stem_low] = annotation
    return mapping


def _extract_annotations_folder_xml(
    ann_archive_path: str,
    archive_stem: str,
    *,
    seven_zip_path: str = "",
    cancel_event=None,
) -> bytes:
    if not ann_archive_path or not archive_stem:
        return b""
    io_path = prepare_windows_io_path(ann_archive_path)
    if not os.path.isfile(io_path):
        return b""

    candidates = (
        f"{archive_stem}.7z",
        f"{archive_stem}.zip",
        f"{archive_stem}.xml",
        archive_stem,
        f"{archive_stem}.7z.xml",
        f"{archive_stem}.zip.xml",
    )
    cand_low = {c.lower() for c in candidates}

    if zipfile.is_zipfile(io_path):
        try:
            with zipfile.ZipFile(io_path, "r") as zf:
                infos = validate_zip_entries_count(zf, max_entries=DEFAULT_MAX_ZIP_ENTRIES * 8)
                target_info = None
                for info in infos:
                    if info.is_dir():
                        continue
                    norm = info.filename.replace("\\", "/").lstrip("/")
                    base_low = os.path.basename(norm).lower()
                    if norm.lower() in cand_low or base_low in cand_low:
                        target_info = info
                        break
                if target_info is None:
                    return b""
                return read_zip_entry_streaming(zf, target_info, max_bytes=MAX_ANNOTATIONS_XML_BYTES)
        except Exception as exc:
            logger.debug("Не удалось прочитать папку аннотаций %s из %s: %s", archive_stem, ann_archive_path, exc)
            return b""

    # .7z архив аннотаций
    for entry_name in (f"{archive_stem}.7z", f"{archive_stem}.zip", f"{archive_stem}.xml", archive_stem):
        if cancel_event is not None and cancel_event.is_set():
            return b""
        try:
            data = extract_entry_from_7z(
                ann_archive_path,
                entry_name,
                seven_zip_path=seven_zip_path,
                max_bytes=MAX_ANNOTATIONS_XML_BYTES,
                cancel_event=cancel_event,
            )
            if data:
                return data
        except SevenZipNotFoundError:
            return b""
        except Exception:
            continue
    return b""


def read_flibrary_annotation(
    inpx_path: str,
    archive_stem: str,
    book_stem: str,
    *,
    ext: str = "fb2",
    books_dir: str = "",
    seven_zip_path: str = "",
    extra_sources: dict[str, str] | None = None,
    extra_sources_disabled: tuple[str, ...] | list[str] | set[str] | None = None,
    cancel_event=None,
) -> str:
    """Читает аннотацию книги из ``annotations.7z`` / ``annotations.zip`` (с LRU-кэшем по папке)."""
    if not archive_stem or not book_stem:
        return ""
    extras = resolve_flibrary_extra_sources(
        inpx_path,
        books_dir=books_dir,
        extra_sources=extra_sources,
        extra_sources_disabled=extra_sources_disabled,
    )
    ann_info = extras.get(FLIBRARY_EXTRA_ANNOTATIONS)
    if ann_info is None or not ann_info.exists or not ann_info.path:
        return ""

    ann_path = ann_info.path
    try:
        mtime = os.path.getmtime(prepare_windows_io_path(ann_path))
    except OSError:
        return ""

    cache_key = (os.path.normcase(os.path.abspath(ann_path)), mtime, archive_stem.lower())
    with _ANNOTATIONS_CACHE_LOCK:
        cached = _ANNOTATIONS_FOLDER_CACHE.get(cache_key)
        if cached is not None:
            _ANNOTATIONS_FOLDER_CACHE.move_to_end(cache_key)

    if cached is None:
        xml_bytes = _extract_annotations_folder_xml(
            ann_path,
            archive_stem,
            seven_zip_path=seven_zip_path,
            cancel_event=cancel_event,
        )
        cached = _parse_annotations_folder_xml(xml_bytes) if xml_bytes else {}
        with _ANNOTATIONS_CACHE_LOCK:
            _ANNOTATIONS_FOLDER_CACHE[cache_key] = cached
            _ANNOTATIONS_FOLDER_CACHE.move_to_end(cache_key)
            while len(_ANNOTATIONS_FOLDER_CACHE) > _ANNOTATIONS_CACHE_MAX_FOLDERS:
                _ANNOTATIONS_FOLDER_CACHE.popitem(last=False)

    if not cached:
        return ""
    clean_ext = str(ext or "fb2").strip().lstrip(".").lower() or "fb2"
    return cached.get(f"{book_stem}.{clean_ext}".lower()) or cached.get(book_stem.lower()) or ""


def clear_flibrary_reviews_cache() -> None:
    """Очищает LRU-кэши сводок и индексов помесячных архивов отзывов FLibrary."""
    with _REVIEWS_CACHE_LOCK:
        _REVIEWS_ADDITIONAL_CACHE.clear()
        _REVIEWS_ENTRY_INDEX_CACHE.clear()


def _parse_reviews_additional_json(json_bytes: bytes) -> dict[tuple[str, str], tuple[float, int]]:
    """Парсит ``reviews/additional.zip`` (books.json) в словарь ``{(folder_low, file_low): (sum, count)}``."""
    if not json_bytes:
        return {}
    try:
        payload = json.loads(json_bytes.decode("utf-8", errors="replace"))
    except (ValueError, TypeError):
        return {}
    if not isinstance(payload, list):
        return {}
    mapping: dict[tuple[str, str], tuple[float, int]] = {}
    for item in payload:
        if not isinstance(item, dict):
            continue
        folder = str(item.get("folder") or "").strip().replace("\\", "/").strip("/").lower()
        file_name = str(item.get("file") or "").strip().replace("\\", "/").lstrip("/").lower()
        if not folder or not file_name:
            continue
        try:
            cnt = int(item.get("count") or 0)
            total_sum = float(item.get("sum") or 0.0)
        except (TypeError, ValueError):
            continue
        if cnt <= 0:
            continue
        val = (total_sum, cnt)
        mapping[(folder, file_name)] = val
        for suffix in (".7z", ".zip"):
            if folder.endswith(suffix):
                stem_key = (folder[: -len(suffix)], file_name)
                if stem_key not in mapping:
                    mapping[stem_key] = val
                break
    return mapping


def _load_reviews_additional_map(reviews_dir: str) -> dict[tuple[str, str], tuple[float, int]]:
    if not reviews_dir:
        return {}
    dir_abs = os.path.abspath(reviews_dir)
    zip_path = os.path.join(dir_abs, "additional.zip")
    io_zip = prepare_windows_io_path(zip_path)
    if not os.path.isfile(io_zip) or not _is_within_dir(os.path.realpath(dir_abs), zip_path):
        return {}
    try:
        mtime = os.path.getmtime(io_zip)
    except OSError:
        return {}

    cache_key = (os.path.normcase(zip_path), mtime)
    with _REVIEWS_CACHE_LOCK:
        cached = _REVIEWS_ADDITIONAL_CACHE.get(cache_key)
        if cached is not None:
            _REVIEWS_ADDITIONAL_CACHE.move_to_end(cache_key)
            return cached

    raw_json = b""
    if zipfile.is_zipfile(io_zip):
        try:
            with zipfile.ZipFile(io_zip, "r") as zf:
                infos = validate_zip_entries_count(zf, max_entries=DEFAULT_MAX_ZIP_ENTRIES)
                target_info = None
                for info in infos:
                    if info.is_dir():
                        continue
                    base_low = os.path.basename(info.filename.replace("\\", "/")).lower()
                    if base_low == "books.json":
                        target_info = info
                        break
                    if target_info is None and base_low.endswith(".json"):
                        target_info = info
                if target_info is not None:
                    raw_json = read_zip_entry_streaming(zf, target_info, max_bytes=MAX_REVIEWS_ADDITIONAL_BYTES)
        except Exception as exc:
            logger.debug("Не удалось прочитать %s: %s", zip_path, exc)
            raw_json = b""

    parsed = _parse_reviews_additional_json(raw_json) if raw_json else {}
    with _REVIEWS_CACHE_LOCK:
        _REVIEWS_ADDITIONAL_CACHE[cache_key] = parsed
        _REVIEWS_ADDITIONAL_CACHE.move_to_end(cache_key)
        while len(_REVIEWS_ADDITIONAL_CACHE) > _REVIEWS_CACHE_MAX:
            _REVIEWS_ADDITIONAL_CACHE.popitem(last=False)
    return parsed


def read_flibrary_review_summary(
    inpx_path: str,
    archive_stem: str,
    book_stem: str,
    *,
    ext: str = "fb2",
    folder: str = "",
    books_dir: str = "",
    extra_sources: dict[str, str] | None = None,
    extra_sources_disabled: tuple[str, ...] | list[str] | set[str] | None = None,
) -> dict[str, Any] | None:
    """Возвращает сводку читательских оценок ``{sum, count, average}`` из ``reviews/additional.zip``."""
    if not book_stem:
        return None
    extras = resolve_flibrary_extra_sources(
        inpx_path,
        books_dir=books_dir,
        extra_sources=extra_sources,
        extra_sources_disabled=extra_sources_disabled,
    )
    rev_info = extras.get(FLIBRARY_EXTRA_REVIEWS_DIR)
    if rev_info is None or not rev_info.exists or not rev_info.path:
        return None

    mapping = _load_reviews_additional_map(rev_info.path)
    if not mapping:
        return None

    clean_ext = str(ext or "fb2").strip().lstrip(".").lower() or "fb2"
    file_candidates = [f"{book_stem}.{clean_ext}".lower(), book_stem.lower()]
    folder_candidates: list[str] = []
    raw_folder = str(folder or "").strip().replace("\\", "/").strip("/").lower()
    if raw_folder:
        folder_candidates.append(raw_folder)
    if archive_stem:
        stem_low = archive_stem.strip().lower()
        for cand in (f"{stem_low}.7z", f"{stem_low}.zip", stem_low):
            if cand not in folder_candidates:
                folder_candidates.append(cand)

    for f_key in folder_candidates:
        for name_key in file_candidates:
            hit = mapping.get((f_key, name_key))
            if hit is not None and hit[1] > 0:
                total_sum, cnt = hit
                return {
                    "sum": total_sum,
                    "count": cnt,
                    "average": round(total_sum / cnt, 2),
                }
    return None


def list_flibrary_review_archives(reviews_dir: str) -> list[str]:
    """Возвращает отсортированный по убыванию (новые первыми) список помесячных архивов ``YYYYMM.7z`` / ``.zip``."""
    if not reviews_dir:
        return []
    dir_abs = os.path.abspath(reviews_dir)
    io_dir = prepare_windows_io_path(dir_abs)
    if not os.path.isdir(io_dir):
        return []
    root_real = os.path.realpath(dir_abs)
    found: list[tuple[str, int, str]] = []
    try:
        names = os.listdir(io_dir)
    except OSError:
        return []
    for name in names:
        if not _REVIEWS_ARCHIVE_RE.match(name):
            continue
        cand = os.path.join(dir_abs, name)
        if os.path.isfile(prepare_windows_io_path(cand)) and _is_within_dir(root_real, cand):
            ext_prio = 0 if name.lower().endswith(".7z") else 1
            found.append((name[:6], ext_prio, os.path.abspath(cand)))
    found.sort(key=lambda item: (item[0], -item[1]), reverse=True)
    return [item[2] for item in found]


def _get_review_archive_entry_map(
    archive_path: str,
    *,
    seven_zip_path: str = "",
) -> dict[tuple[str, str], str]:
    """Возвращает кэшированную карту записей ``{(folder_low, file_low): entry_name}`` для архива ``YYYYMM.*``."""
    io_path = prepare_windows_io_path(archive_path)
    try:
        mtime = os.path.getmtime(io_path)
    except OSError:
        return {}

    cache_key = (os.path.normcase(os.path.abspath(archive_path)), mtime)
    with _REVIEWS_CACHE_LOCK:
        cached = _REVIEWS_ENTRY_INDEX_CACHE.get(cache_key)
        if cached is not None:
            _REVIEWS_ENTRY_INDEX_CACHE.move_to_end(cache_key)
            return cached

    raw_entries: list[str] = []
    is_zip = zipfile.is_zipfile(io_path)
    if is_zip:
        try:
            with zipfile.ZipFile(io_path, "r") as zf:
                infos = validate_zip_entries_count(zf, max_entries=DEFAULT_MAX_ZIP_ENTRIES * 16)
                raw_entries = [info.filename for info in infos if not info.is_dir()]
        except Exception as exc:
            logger.debug("Не удалось прочитать список отзывов из %s: %s", archive_path, exc)
            raw_entries = []
    else:
        raw_entries = list_7z_entries(archive_path, seven_zip_path=seven_zip_path)

    mapping: dict[tuple[str, str], str] = {}
    for raw_entry in raw_entries:
        norm = str(raw_entry or "").replace("\\", "/").lstrip("/")
        base = os.path.basename(norm)
        if "#" not in base:
            continue
        folder_part, file_part = base.split("#", 1)
        f_low = folder_part.strip().lower()
        n_low = file_part.strip().lower()
        if not f_low or not n_low:
            continue
        mapping[(f_low, n_low)] = raw_entry
        for suffix in (".7z", ".zip"):
            if f_low.endswith(suffix):
                stem_key = (f_low[: -len(suffix)], n_low)
                if stem_key not in mapping:
                    mapping[stem_key] = raw_entry
                break

    if is_zip or raw_entries or find_7z_executable(seven_zip_path):
        with _REVIEWS_CACHE_LOCK:
            _REVIEWS_ENTRY_INDEX_CACHE[cache_key] = mapping
            _REVIEWS_ENTRY_INDEX_CACHE.move_to_end(cache_key)
            while len(_REVIEWS_ENTRY_INDEX_CACHE) > _REVIEWS_ENTRY_INDEX_MAX:
                _REVIEWS_ENTRY_INDEX_CACHE.popitem(last=False)
    return mapping


def _parse_book_reviews_json(json_bytes: bytes) -> list[dict[str, str]]:
    """Парсит JSON-файл отзывов одной книги ``[{name, time, text}]``."""
    if not json_bytes:
        return []
    try:
        payload = json.loads(json_bytes.decode("utf-8", errors="replace"))
    except (ValueError, TypeError):
        return []
    if not isinstance(payload, list):
        return []
    reviews: list[dict[str, str]] = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        reviews.append(
            {
                "name": str(item.get("name") or "").strip(),
                "time": str(item.get("time") or "").strip(),
                "text": text,
            }
        )
    return reviews


def read_flibrary_book_reviews(
    inpx_path: str,
    archive_stem: str,
    book_stem: str,
    *,
    ext: str = "fb2",
    folder: str = "",
    books_dir: str = "",
    seven_zip_path: str = "",
    extra_sources: dict[str, str] | None = None,
    extra_sources_disabled: tuple[str, ...] | list[str] | set[str] | None = None,
    cancel_event=None,
) -> list[dict[str, str]]:
    """Читает полные тексты читательских отзывов из помесячных архивов ``reviews/YYYYMM.7z`` / ``.zip``."""
    if not book_stem:
        return []
    extras = resolve_flibrary_extra_sources(
        inpx_path,
        books_dir=books_dir,
        extra_sources=extra_sources,
        extra_sources_disabled=extra_sources_disabled,
    )
    rev_info = extras.get(FLIBRARY_EXTRA_REVIEWS_DIR)
    if rev_info is None or not rev_info.exists or not rev_info.path:
        return []

    archives = list_flibrary_review_archives(rev_info.path)
    if not archives:
        return []

    clean_ext = str(ext or "fb2").strip().lstrip(".").lower() or "fb2"
    file_candidates = [f"{book_stem}.{clean_ext}".lower(), book_stem.lower()]
    folder_candidates: list[str] = []
    raw_folder = str(folder or "").strip().replace("\\", "/").strip("/").lower()
    if raw_folder:
        folder_candidates.append(raw_folder)
    if archive_stem:
        stem_low = archive_stem.strip().lower()
        for cand in (f"{stem_low}.7z", f"{stem_low}.zip", stem_low):
            if cand not in folder_candidates:
                folder_candidates.append(cand)

    reviews: list[dict[str, str]] = []
    for archive_path in archives:
        if cancel_event is not None and cancel_event.is_set():
            break
        entry_map = _get_review_archive_entry_map(archive_path, seven_zip_path=seven_zip_path)
        if not entry_map:
            continue
        matched_entry = ""
        for f_key in folder_candidates:
            for name_key in file_candidates:
                hit = entry_map.get((f_key, name_key))
                if hit:
                    matched_entry = hit
                    break
            if matched_entry:
                break
        if not matched_entry:
            continue

        raw_json = b""
        io_arch = prepare_windows_io_path(archive_path)
        if zipfile.is_zipfile(io_arch):
            try:
                with zipfile.ZipFile(io_arch, "r") as zf:
                    info = zf.getinfo(matched_entry)
                    raw_json = read_zip_entry_streaming(zf, info, max_bytes=MAX_BOOK_REVIEWS_JSON_BYTES)
            except Exception as exc:
                logger.debug("Не удалось прочитать отзыв %s из %s: %s", matched_entry, archive_path, exc)
                raw_json = b""
        else:
            try:
                raw_json = extract_entry_from_7z(
                    archive_path,
                    matched_entry,
                    seven_zip_path=seven_zip_path,
                    max_bytes=MAX_BOOK_REVIEWS_JSON_BYTES,
                    cancel_event=cancel_event,
                )
            except SevenZipNotFoundError:
                break
            except Exception as exc:
                logger.debug("Не удалось извлечь отзыв %s из %s: %s", matched_entry, archive_path, exc)
                raw_json = b""
        if raw_json:
            reviews.extend(_parse_book_reviews_json(raw_json))
    return reviews


def list_7z_entries(
    archive_path: str,
    *,
    seven_zip_path: str = "",
    timeout_sec: float = DEFAULT_7Z_TIMEOUT_SEC,
) -> list[str]:
    """Возвращает список безопасных относительных путей файлов внутри .7z архива через ``7z l -slt``."""
    if not archive_path or not os.path.isfile(prepare_windows_io_path(archive_path)):
        return []
    exe = find_7z_executable(seven_zip_path)
    if not exe:
        return []
    cmd = [exe, "l", "-slt", "-ba", "--", os.path.abspath(archive_path)]
    try:
        proc = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=max(1.0, float(timeout_sec)),
            creationflags=_subprocess_creationflags(),
        )
    except Exception as exc:
        logger.debug("Не удалось получить список файлов .7z (%s): %s", archive_path, exc)
        return []
    if proc.returncode != 0:
        return []
    text = proc.stdout.decode("utf-8", errors="replace")
    entries: list[str] = []
    cur_path = ""
    cur_is_dir = False
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            if cur_path and not cur_is_dir:
                try:
                    entries.append(_validate_7z_entry_name(cur_path))
                except ValueError:
                    pass
            cur_path = ""
            cur_is_dir = False
            continue
        if stripped.startswith("Path = "):
            cur_path = stripped[7:].strip()
        elif stripped.startswith("Attributes = "):
            attrs = stripped[13:].strip()
            cur_is_dir = "D" in attrs.split()[0] if attrs else False
        elif stripped.startswith("Folder = +"):
            cur_is_dir = True
    if cur_path and not cur_is_dir:
        try:
            entries.append(_validate_7z_entry_name(cur_path))
        except ValueError:
            pass
    return entries


def read_flibrary_compilations(
    compilations_path: str,
    *,
    seven_zip_path: str = "",
    cancel_event=None,
) -> list[dict[str, Any]]:
    """Читает и валидирует список сборников FLibrary из ``compilations.zip`` или ``compilations.7z``."""
    if not compilations_path:
        return []
    abs_path = os.path.abspath(os.path.expanduser(str(compilations_path).strip()))
    io_path = prepare_windows_io_path(abs_path)
    if not os.path.isfile(io_path):
        return []

    raw_json = b""
    if zipfile.is_zipfile(io_path):
        try:
            with zipfile.ZipFile(io_path, "r") as zf:
                infos = validate_zip_entries_count(zf, max_entries=DEFAULT_MAX_ZIP_ENTRIES)
                target_info = None
                for info in infos:
                    if info.is_dir():
                        continue
                    base_low = os.path.basename(info.filename.replace("\\", "/")).lower()
                    if base_low == "compilations.json":
                        target_info = info
                        break
                    if target_info is None and base_low.endswith(".json"):
                        target_info = info
                if target_info is not None:
                    raw_json = read_zip_entry_streaming(zf, target_info, max_bytes=MAX_COMPILATIONS_JSON_BYTES)
        except Exception as exc:
            logger.debug("Не удалось прочитать ZIP сборников %s: %s", abs_path, exc)
            return []
    else:
        try:
            raw_json = extract_entry_from_7z(
                abs_path,
                "compilations.json",
                seven_zip_path=seven_zip_path,
                max_bytes=MAX_COMPILATIONS_JSON_BYTES,
                cancel_event=cancel_event,
            )
        except SevenZipNotFoundError:
            return []
        except Exception:
            raw_json = b""
        if not raw_json:
            entries = list_7z_entries(abs_path, seven_zip_path=seven_zip_path)
            json_entry = next((e for e in entries if e.lower().endswith(".json")), "")
            if json_entry:
                try:
                    raw_json = extract_entry_from_7z(
                        abs_path,
                        json_entry,
                        seven_zip_path=seven_zip_path,
                        max_bytes=MAX_COMPILATIONS_JSON_BYTES,
                        cancel_event=cancel_event,
                    )
                except Exception as exc:
                    logger.debug("Не удалось прочитать 7z сборников %s (%s): %s", abs_path, json_entry, exc)
                    return []

    if not raw_json:
        return []
    try:
        payload = json.loads(raw_json.decode("utf-8", errors="replace"))
    except (ValueError, TypeError):
        return []
    if not isinstance(payload, list):
        return []

    compilations: list[dict[str, Any]] = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        c_folder = str(item.get("folder") or "").strip().replace("\\", "/").strip("/")
        c_file = str(item.get("file") or "").strip().replace("\\", "/").lstrip("/")
        raw_parts = item.get("compilation")
        if not c_folder or not c_file or not isinstance(raw_parts, list):
            continue
        parts: list[dict[str, Any]] = []
        for idx, p in enumerate(raw_parts):
            if not isinstance(p, dict):
                continue
            p_folder = str(p.get("folder") or "").strip().replace("\\", "/").strip("/")
            p_file = str(p.get("file") or "").strip().replace("\\", "/").lstrip("/")
            if not p_folder or not p_file:
                continue
            try:
                part_no = int(p.get("part", idx))
            except (TypeError, ValueError):
                part_no = idx
            parts.append({"part": part_no, "folder": p_folder, "file": p_file})
        if not parts:
            continue
        parts.sort(key=lambda x: x["part"])
        compilations.append(
            {
                "folder": c_folder,
                "file": c_file,
                "covered": bool(item.get("covered", False)),
                "parts": parts,
            }
        )
    return compilations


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
        blocks.append(b'\n<binary id="' + safe_id + b'" content-type="' + safe_mime + b'">\n' + b64_wrapped + b"\n</binary>")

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


def load_flibrary_preview_details(
    inpx_path: str,
    book_row: dict[str, Any],
    *,
    seven_zip_path: str = "",
    books_dir: str = "",
    extra_sources: dict[str, str] | None = None,
    extra_sources_disabled: tuple[str, ...] | list[str] | set[str] | None = None,
    cancel_event=None,
) -> dict[str, Any]:
    """Извлекает обложку (из covers/*.zip) и аннотацию (из annotations.* или .7z) для панели превью."""
    result: dict[str, Any] = {
        "found": False,
        "path": "",
        "archive_entry": None,
        "archive_size": 0,
        "annotation": "",
        "cover_bytes": None,
        "cover_mime": None,
    }
    file_stem = str(book_row.get("file") or "").strip()
    ext = str(book_row.get("ext") or "fb2").strip().lstrip(".").lower() or "fb2"
    if not file_stem:
        return result

    archive_path, archive_stem = resolve_flibrary_archive_path(inpx_path, book_row, books_dir=books_dir)
    if not archive_path:
        # Фолбэк для коллекций, где книги упакованы в .zip (или лежат распакованными), а не в .7z
        zip_details = load_book_preview_details(inpx_path, book_row, books_dir=books_dir)
        if zip_details.get("found"):
            zip_stem = (
                os.path.splitext(os.path.basename(zip_details["path"]))[0]
                if zip_details.get("path")
                else archive_stem
            )
            eff_stem = zip_stem or archive_stem
            if not zip_details.get("cover_bytes"):
                cov_bytes, cov_mime = read_flibrary_cover(
                    inpx_path,
                    eff_stem,
                    file_stem,
                    archive_path=zip_details.get("path"),
                    books_dir=books_dir,
                    extra_sources=extra_sources,
                    extra_sources_disabled=extra_sources_disabled,
                )
                if cov_bytes:
                    zip_details["cover_bytes"] = cov_bytes
                    zip_details["cover_mime"] = cov_mime
            ann = read_flibrary_annotation(
                inpx_path,
                eff_stem,
                file_stem,
                ext=ext,
                books_dir=books_dir,
                seven_zip_path=seven_zip_path,
                extra_sources=extra_sources,
                extra_sources_disabled=extra_sources_disabled,
                cancel_event=cancel_event,
            )
            if ann:
                zip_details["annotation"] = ann
            rev = read_flibrary_review_summary(
                inpx_path,
                eff_stem,
                file_stem,
                ext=ext,
                folder=str(book_row.get("folder") or ""),
                books_dir=books_dir,
                extra_sources=extra_sources,
                extra_sources_disabled=extra_sources_disabled,
            )
            if rev is not None:
                zip_details["review_summary"] = rev
            book_reviews = read_flibrary_book_reviews(
                inpx_path,
                eff_stem,
                file_stem,
                ext=ext,
                folder=str(book_row.get("folder") or ""),
                books_dir=books_dir,
                seven_zip_path=seven_zip_path,
                extra_sources=extra_sources,
                extra_sources_disabled=extra_sources_disabled,
                cancel_event=cancel_event,
            )
            if book_reviews:
                zip_details["reviews"] = book_reviews
            return zip_details

        # Архив книги недоступен (оффлайн-режим): всё равно пробуем показать обложку и аннотацию из доп. источников
        if archive_stem:
            cov_bytes, cov_mime = read_flibrary_cover(
                inpx_path,
                archive_stem,
                file_stem,
                books_dir=books_dir,
                extra_sources=extra_sources,
                extra_sources_disabled=extra_sources_disabled,
            )
            if cov_bytes:
                result["cover_bytes"] = cov_bytes
                result["cover_mime"] = cov_mime
            ann = read_flibrary_annotation(
                inpx_path,
                archive_stem,
                file_stem,
                ext=ext,
                books_dir=books_dir,
                seven_zip_path=seven_zip_path,
                extra_sources=extra_sources,
                extra_sources_disabled=extra_sources_disabled,
                cancel_event=cancel_event,
            )
            if ann:
                result["annotation"] = ann
        rev = read_flibrary_review_summary(
            inpx_path,
            archive_stem,
            file_stem,
            ext=ext,
            folder=str(book_row.get("folder") or ""),
            books_dir=books_dir,
            extra_sources=extra_sources,
            extra_sources_disabled=extra_sources_disabled,
        )
        if rev is not None:
            result["review_summary"] = rev
        book_reviews = read_flibrary_book_reviews(
            inpx_path,
            archive_stem,
            file_stem,
            ext=ext,
            folder=str(book_row.get("folder") or ""),
            books_dir=books_dir,
            seven_zip_path=seven_zip_path,
            extra_sources=extra_sources,
            extra_sources_disabled=extra_sources_disabled,
            cancel_event=cancel_event,
        )
        if book_reviews:
            result["reviews"] = book_reviews
        return result

    entry_name = f"{file_stem}.{ext}"
    result["found"] = True
    result["path"] = archive_path
    result["archive_entry"] = entry_name
    try:
        result["archive_size"] = os.path.getsize(prepare_windows_io_path(archive_path))
    except OSError:
        result["archive_size"] = 0

    # 1. Быстрая обложка из covers/<archive_stem>.zip (без запуска 7z)
    cov_bytes, cov_mime = read_flibrary_cover(
        inpx_path,
        archive_stem,
        file_stem,
        archive_path=archive_path,
        books_dir=books_dir,
        extra_sources=extra_sources,
        extra_sources_disabled=extra_sources_disabled,
    )
    if cov_bytes:
        result["cover_bytes"] = cov_bytes
        result["cover_mime"] = cov_mime

    # 2. Быстрая аннотация из annotations.zip / annotations.7z (без распаковки архива книги)
    ann = read_flibrary_annotation(
        inpx_path,
        archive_stem,
        file_stem,
        ext=ext,
        books_dir=books_dir,
        seven_zip_path=seven_zip_path,
        extra_sources=extra_sources,
        extra_sources_disabled=extra_sources_disabled,
        cancel_event=cancel_event,
    )
    if ann:
        result["annotation"] = ann

    # 3. Аннотация и/или встроенная обложка из FB2 XML внутри .7z (только если чего-то не хватило)
    if ext == "fb2" and (not result["annotation"] or not result["cover_bytes"]):
        try:
            xml_bytes = extract_entry_from_7z(
                archive_path,
                entry_name,
                seven_zip_path=seven_zip_path,
                cancel_event=cancel_event,
            )
            if xml_bytes:
                if not result["annotation"]:
                    meta = parse_metadata(xml_bytes)
                    result["annotation"] = (meta.get("annotation") or "").strip()
                if not result["cover_bytes"]:
                    emb_bytes, emb_mime = extract_cover_from_fb2(xml_bytes)
                    if emb_bytes:
                        result["cover_bytes"] = emb_bytes
                        result["cover_mime"] = emb_mime
        except Exception as exc:
            logger.debug("Не удалось извлечь аннотацию для %s (%s): %s", entry_name, archive_path, exc)

    rev = read_flibrary_review_summary(
        inpx_path,
        archive_stem,
        file_stem,
        ext=ext,
        folder=str(book_row.get("folder") or ""),
        books_dir=books_dir,
        extra_sources=extra_sources,
        extra_sources_disabled=extra_sources_disabled,
    )
    if rev is not None:
        result["review_summary"] = rev
    book_reviews = read_flibrary_book_reviews(
        inpx_path,
        archive_stem,
        file_stem,
        ext=ext,
        folder=str(book_row.get("folder") or ""),
        books_dir=books_dir,
        seven_zip_path=seven_zip_path,
        extra_sources=extra_sources,
        extra_sources_disabled=extra_sources_disabled,
        cancel_event=cancel_event,
    )
    if book_reviews:
        result["reviews"] = book_reviews

    return result


def prune_flibrary_cache(
    cache_dir: str,
    *,
    max_files: int = DEFAULT_CACHE_MAX_FILES,
    max_bytes: int = DEFAULT_CACHE_MAX_BYTES,
) -> int:
    """Очищает устаревшие материализованные .fb2 из кэша по LRU (mtime), возвращая число удалённых."""
    if not cache_dir or not os.path.isdir(cache_dir):
        return 0
    entries: list[tuple[float, int, str]] = []
    total_size = 0
    try:
        for name in os.listdir(cache_dir):
            full = os.path.join(cache_dir, name)
            if not os.path.isfile(full) or not name.lower().endswith(".fb2"):
                continue
            try:
                st = os.stat(full)
                entries.append((st.st_mtime, st.st_size, full))
                total_size += st.st_size
            except OSError:
                continue
    except OSError:
        return 0

    if len(entries) <= max_files and total_size <= max_bytes:
        return 0

    entries.sort(key=lambda item: item[0])  # самые старые первыми
    removed = 0
    remaining_files = len(entries)
    for _mtime, fsize, fpath in entries:
        if remaining_files <= max_files and total_size <= max_bytes:
            break
        try:
            os.remove(fpath)
            removed += 1
            remaining_files -= 1
            total_size -= fsize
        except OSError:
            continue
    return removed


def materialize_flibrary_book(
    inpx_path: str,
    book_row: dict[str, Any],
    cache_dir: str,
    *,
    seven_zip_path: str = "",
    books_dir: str = "",
    extra_sources: dict[str, str] | None = None,
    extra_sources_disabled: tuple[str, ...] | list[str] | set[str] | None = None,
    cancel_event=None,
) -> dict[str, Any] | None:
    """Собирает полноценный .fb2 (XML + обложка + картинки с декодированием JXL) в кэш и возвращает запись импорта."""
    archive_path, archive_stem = resolve_flibrary_archive_path(inpx_path, book_row, books_dir=books_dir)
    if not archive_path:
        return None

    file_stem = str(book_row.get("file") or "").strip()
    ext = str(book_row.get("ext") or "fb2").strip().lstrip(".").lower() or "fb2"
    if not file_stem or ext != "fb2":
        return None

    entry_name = f"{file_stem}.{ext}"
    xml_bytes = extract_entry_from_7z(
        archive_path,
        entry_name,
        seven_zip_path=seven_zip_path,
        cancel_event=cancel_event,
    )
    if not xml_bytes:
        return None

    refs = extract_referenced_binary_ids(xml_bytes)
    cov_bytes, cov_mime = read_flibrary_cover(
        inpx_path,
        archive_stem,
        file_stem,
        archive_path=archive_path,
        books_dir=books_dir,
        extra_sources=extra_sources,
        extra_sources_disabled=extra_sources_disabled,
    )
    cover_tuple = (cov_bytes, cov_mime) if cov_bytes else None

    needed_images = {r for r in refs if r.lower() != "cover"}
    images_map = read_flibrary_images(
        inpx_path,
        archive_stem,
        file_stem,
        needed_images,
        archive_path=archive_path,
        books_dir=books_dir,
        extra_sources=extra_sources,
        extra_sources_disabled=extra_sources_disabled,
    )

    rebuilt_xml = reconstruct_fb2_with_binaries(
        xml_bytes,
        cover_data=cover_tuple,
        images_map=images_map,
    )

    os.makedirs(cache_dir, exist_ok=True)
    key_raw = f"{os.path.abspath(archive_path)}::{entry_name}".encode("utf-8", errors="replace")
    digest = hashlib.sha1(key_raw).hexdigest()[:16]
    safe_stem = _SAFE_STEM_RE.sub("_", file_stem).strip("_")[:48] or "book"
    target_path = os.path.abspath(os.path.join(cache_dir, f"{digest}_{safe_stem}.fb2"))

    fd, tmp_path = tempfile.mkstemp(prefix=".fbc_fl7z_", suffix=".fb2", dir=cache_dir)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(rebuilt_xml)
        atomic_replace(tmp_path, target_path)
    except Exception:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        raise

    prune_flibrary_cache(cache_dir)

    return {
        "path": target_path,
        "archive_entry": None,
        "display_name": f"{os.path.basename(archive_path)} / {entry_name}",
        "from_library": True,
        "library_meta": build_inpx_library_meta(book_row),
    }


def resolve_flibrary_book_sources(
    inpx_path: str,
    book_rows: list[dict[str, Any]],
    cache_dir: str,
    *,
    seven_zip_path: str = "",
    books_dir: str = "",
    extra_sources: dict[str, str] | None = None,
    extra_sources_disabled: tuple[str, ...] | list[str] | set[str] | None = None,
    cancel_event=None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Пакетно материализует выбранные книги сжатой коллекции в кэш для конвертера/ридера."""
    resolved: list[dict[str, Any]] = []
    missing: list[str] = []
    zip_cache: dict[str, Any] = {}
    for book in book_rows or []:
        if cancel_event is not None and cancel_event.is_set():
            break
        try:
            entry = materialize_flibrary_book(
                inpx_path,
                book,
                cache_dir,
                seven_zip_path=seven_zip_path,
                books_dir=books_dir,
                extra_sources=extra_sources,
                extra_sources_disabled=extra_sources_disabled,
                cancel_event=cancel_event,
            )
        except Exception as exc:
            logger.warning("Не удалось извлечь книгу из FLibrary 7z (%s): %s", book.get("file"), exc)
            entry = None
        if entry is None:
            entry = resolve_book_source(inpx_path, book, zip_cache=zip_cache, books_dir=books_dir)
        if entry is not None:
            resolved.append(entry)
        else:
            missing.append(
                (book.get("title") if isinstance(book, dict) else "")
                or (book.get("file") if isinstance(book, dict) else "")
                or "?"
            )
    return resolved, missing


@dataclass(frozen=True)
class FlibraryCollectionCheckResult:
    """Результат диагностики сжатой коллекции FLibrary (.inpx + .7z + covers/images + JXL + доп. источники)."""

    ok: bool
    inpx_exists: bool
    seven_zip_path: str | None
    archives_7z_count: int = 0
    covers_zip_count: int = 0
    images_zip_count: int = 0
    jxl_available: bool = False
    summary: str = ""
    extra_sources: dict[str, FlibraryExtraSourceInfo] = field(default_factory=dict)


def _count_files_with_ext(dir_path: str, ext: str) -> int:
    if not dir_path or not os.path.isdir(dir_path):
        return 0
    count = 0
    try:
        for name in os.listdir(dir_path):
            if name.lower().endswith(ext):
                count += 1
    except OSError:
        pass
    return count


def check_flibrary_collection(
    inpx_path: str,
    *,
    seven_zip_path: str = "",
    books_dir: str = "",
    extra_sources: dict[str, str] | None = None,
    extra_sources_disabled: tuple[str, ...] | list[str] | set[str] | None = None,
) -> FlibraryCollectionCheckResult:
    """Проверяет корректность сжатой коллекции FLibrary: файл .inpx, наличие 7z/7zz, .7z-архивов, JXL и доп. источников."""
    clean_inpx = str(inpx_path or "").strip()
    abs_inpx = os.path.abspath(os.path.expanduser(clean_inpx)) if clean_inpx else ""
    inpx_exists = bool(
        abs_inpx
        and os.path.isfile(prepare_windows_io_path(abs_inpx))
        and zipfile.is_zipfile(prepare_windows_io_path(abs_inpx))
    )
    exe = find_7z_executable(seven_zip_path)
    jxl_ok = is_jxl_decoder_available()
    resolved_extras = resolve_flibrary_extra_sources(
        abs_inpx,
        books_dir=books_dir,
        extra_sources=extra_sources,
        extra_sources_disabled=extra_sources_disabled,
    )

    if not inpx_exists or not exe:
        return FlibraryCollectionCheckResult(
            ok=False,
            inpx_exists=inpx_exists,
            seven_zip_path=exe,
            jxl_available=jxl_ok,
            summary="invalid" if not inpx_exists else "7z missing",
            extra_sources=resolved_extras,
        )

    raw_books = str(books_dir or "").strip()
    lib_dir = os.path.abspath(os.path.expanduser(raw_books)) if raw_books else os.path.dirname(abs_inpx)
    seven_z_count = _count_files_with_ext(lib_dir, ".7z")
    zip_count = _count_files_with_ext(lib_dir, ".zip") if seven_z_count == 0 else 0
    covers_info = resolved_extras.get(FLIBRARY_EXTRA_COVERS_DIR)
    images_info = resolved_extras.get(FLIBRARY_EXTRA_IMAGES_DIR)
    covers_count = (
        _count_files_with_ext(covers_info.path, ".zip") if (covers_info and covers_info.exists) else 0
    )
    images_count = (
        _count_files_with_ext(images_info.path, ".zip") if (images_info and images_info.exists) else 0
    )
    parts = [
        f"7z: {os.path.basename(exe)}",
        f".zip: {zip_count}" if (seven_z_count == 0 and zip_count > 0) else f".7z: {seven_z_count}",
        f"covers: {covers_count}",
        f"images: {images_count}",
        "JXL: OK" if jxl_ok else "JXL: N/A",
    ]
    for extra_key, label in (
        (FLIBRARY_EXTRA_ANNOTATIONS, "annotations"),
        (FLIBRARY_EXTRA_COMPILATIONS, "compilations"),
        (FLIBRARY_EXTRA_REVIEWS_DIR, "reviews"),
    ):
        ex_info = resolved_extras.get(extra_key)
        if ex_info and ex_info.exists:
            if extra_key == FLIBRARY_EXTRA_REVIEWS_DIR:
                rev_archives = list_flibrary_review_archives(ex_info.path)
                parts.append(f"reviews: OK ({len(rev_archives)})" if rev_archives else "reviews: OK")
            else:
                parts.append(f"{label}: OK")
    return FlibraryCollectionCheckResult(
        ok=True,
        inpx_exists=True,
        seven_zip_path=exe,
        archives_7z_count=seven_z_count,
        covers_zip_count=covers_count,
        images_zip_count=images_count,
        jxl_available=jxl_ok,
        summary=", ".join(parts),
        extra_sources=resolved_extras,
    )
