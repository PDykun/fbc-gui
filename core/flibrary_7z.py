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
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from dataclasses import dataclass
from typing import Any

from core.fb2_processor import extract_cover_from_fb2, parse_metadata
from core.fs_utils import atomic_replace, prepare_windows_io_path
from core.inpx_parser import build_inpx_library_meta, load_book_preview_details, resolve_book_source
from core.logger import get_logger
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
MAX_JXL_IMAGE_PIXELS = 80_000_000
DEFAULT_CACHE_MAX_FILES = 100
DEFAULT_CACHE_MAX_BYTES = 512 * 1024 * 1024  # 512 МБ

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


def _find_sidecar_zip(
    inpx_path: str,
    archive_path: str | None,
    subdir: str,
    archive_stem: str,
    *,
    books_dir: str = "",
) -> str | None:
    if not archive_stem:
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
) -> tuple[bytes | None, str]:
    """Читает и при необходимости декодирует обложку книги из ``covers/<archive_stem>.zip``."""
    zip_path = _find_sidecar_zip(inpx_path, archive_path, "covers", archive_stem, books_dir=books_dir)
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
) -> dict[str, tuple[bytes, str]]:
    """Читает иллюстрации книги из ``images/<archive_stem>.zip`` (записи ``<book_stem>/<id>``)."""
    result: dict[str, tuple[bytes, str]] = {}
    if not needed_ids or not book_stem:
        return result
    zip_path = _find_sidecar_zip(inpx_path, archive_path, "images", archive_stem, books_dir=books_dir)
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
    cancel_event=None,
) -> dict[str, Any]:
    """Извлекает обложку (из covers/*.zip) и аннотацию (из .7z через 7z e -so) для панели превью."""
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
            if not zip_details.get("cover_bytes"):
                zip_stem = (
                    os.path.splitext(os.path.basename(zip_details["path"]))[0]
                    if zip_details.get("path")
                    else archive_stem
                )
                cov_bytes, cov_mime = read_flibrary_cover(
                    inpx_path,
                    zip_stem or archive_stem,
                    file_stem,
                    archive_path=zip_details.get("path"),
                    books_dir=books_dir,
                )
                if cov_bytes:
                    zip_details["cover_bytes"] = cov_bytes
                    zip_details["cover_mime"] = cov_mime
            return zip_details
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
    )
    if cov_bytes:
        result["cover_bytes"] = cov_bytes
        result["cover_mime"] = cov_mime

    # 2. Аннотация (и встроенная обложка при отсутствии sidecar) из FB2 XML внутри .7z
    if ext == "fb2":
        try:
            xml_bytes = extract_entry_from_7z(
                archive_path,
                entry_name,
                seven_zip_path=seven_zip_path,
                cancel_event=cancel_event,
            )
            if xml_bytes:
                meta = parse_metadata(xml_bytes)
                result["annotation"] = (meta.get("annotation") or "").strip()
                if not result["cover_bytes"]:
                    emb_bytes, emb_mime = extract_cover_from_fb2(xml_bytes)
                    if emb_bytes:
                        result["cover_bytes"] = emb_bytes
                        result["cover_mime"] = emb_mime
        except Exception as exc:
            logger.debug("Не удалось извлечь аннотацию для %s (%s): %s", entry_name, archive_path, exc)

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
    """Результат диагностики сжатой коллекции FLibrary (.inpx + .7z + covers/images + JXL)."""

    ok: bool
    inpx_exists: bool
    seven_zip_path: str | None
    archives_7z_count: int = 0
    covers_zip_count: int = 0
    images_zip_count: int = 0
    jxl_available: bool = False
    summary: str = ""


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
) -> FlibraryCollectionCheckResult:
    """Проверяет корректность сжатой коллекции FLibrary: файл .inpx, наличие 7z/7zz, .7z-архивов и JXL."""
    clean_inpx = str(inpx_path or "").strip()
    abs_inpx = os.path.abspath(os.path.expanduser(clean_inpx)) if clean_inpx else ""
    inpx_exists = bool(
        abs_inpx
        and os.path.isfile(prepare_windows_io_path(abs_inpx))
        and zipfile.is_zipfile(prepare_windows_io_path(abs_inpx))
    )
    exe = find_7z_executable(seven_zip_path)
    jxl_ok = is_jxl_decoder_available()

    if not inpx_exists or not exe:
        return FlibraryCollectionCheckResult(
            ok=False,
            inpx_exists=inpx_exists,
            seven_zip_path=exe,
            jxl_available=jxl_ok,
            summary="invalid" if not inpx_exists else "7z missing",
        )

    raw_books = str(books_dir or "").strip()
    lib_dir = os.path.abspath(os.path.expanduser(raw_books)) if raw_books else os.path.dirname(abs_inpx)
    seven_z_count = _count_files_with_ext(lib_dir, ".7z")
    zip_count = _count_files_with_ext(lib_dir, ".zip") if seven_z_count == 0 else 0
    covers_count = _count_files_with_ext(os.path.join(lib_dir, "covers"), ".zip")
    images_count = _count_files_with_ext(os.path.join(lib_dir, "images"), ".zip")
    parts = [
        f"7z: {os.path.basename(exe)}",
        f".zip: {zip_count}" if (seven_z_count == 0 and zip_count > 0) else f".7z: {seven_z_count}",
        f"covers: {covers_count}",
        f"images: {images_count}",
        "JXL: OK" if jxl_ok else "JXL: N/A",
    ]
    return FlibraryCollectionCheckResult(
        ok=True,
        inpx_exists=True,
        seven_zip_path=exe,
        archives_7z_count=seven_z_count,
        covers_zip_count=covers_count,
        images_zip_count=images_count,
        jxl_available=jxl_ok,
        summary=", ".join(parts),
    )
