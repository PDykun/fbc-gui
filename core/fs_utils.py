"""Filesystem helpers with cross-platform atomic replacement and Windows MAX_PATH safeguards."""

from __future__ import annotations

import errno
import os
import re
import sys
import time
from collections.abc import Sequence
from os import PathLike

_RETRYABLE_WINERRORS = frozenset({5, 32})

WIN_MAX_PATH = 260
# Оставляем запас в 12 символов под NUL-терминатор, суффиксы дубликатов « (2)» и sidecar-файлы
WIN_SAFE_PATH_LIMIT = 248

_WIN_DRIVE_RE = re.compile(r"^[A-Za-z]:[\\/]")
_WIN_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)
_COMPOUND_EBOOK_EXTS = (".fb2.zip", ".kepub.epub", ".mobi.prc")


def _is_retryable_replace_error(exc: BaseException) -> bool:
    """Return True for transient Windows file-lock errors during os.replace()."""
    if isinstance(exc, PermissionError):
        return True
    if isinstance(exc, OSError) and getattr(exc, "winerror", None) in _RETRYABLE_WINERRORS:
        return True
    return False


def atomic_replace(
    src: str | PathLike[str],
    dst: str | PathLike[str],
    *,
    max_attempts: int = 6,
    base_delay: float = 0.05,
    max_delay: float = 0.5,
) -> None:
    """Atomically replace ``dst`` with ``src``, retrying transient Windows locks.

    On Windows, antivirus scanners, Windows Search indexing, or briefly lingering
    readers can raise ``PermissionError`` (WinError 5 / WinError 32) on
    ``os.replace()``. Retrying with a short exponential backoff resolves transient
    locks without masking real I/O errors.
    """
    attempts = max(1, int(max_attempts))
    for attempt in range(attempts):
        try:
            os.replace(src, dst)
            return
        except OSError as exc:
            if not _is_retryable_replace_error(exc) or attempt >= attempts - 1:
                raise
            delay = min(max_delay, base_delay * (2**attempt))
            if delay > 0:
                time.sleep(delay)


def split_ebook_ext(filename: str) -> tuple[str, str]:
    """Разделяет имя файла на ``(stem, ext)``, сохраняя составные расширения книг."""
    low = filename.lower()
    for compound in _COMPOUND_EBOOK_EXTS:
        if low.endswith(compound) and len(filename) > len(compound):
            return filename[: -len(compound)], filename[-len(compound) :]
    return os.path.splitext(filename)


def _trim_win_component(name: str, limit: int, fallback: str = "book") -> str:
    """Безопасно усекает компонент пути Windows до ``limit`` символов."""
    cap = max(1, int(limit))
    trimmed = name[:cap].rstrip(" .")
    if not trimmed:
        trimmed = fallback[:cap].rstrip(" .") or "_"
    if trimmed.upper() in _WIN_RESERVED_NAMES:
        if len(trimmed) < cap:
            trimmed = f"{trimmed}_"
        elif cap > 1:
            trimmed = f"{trimmed[: cap - 1]}_"
        else:
            trimmed = "_"
    return trimmed


def _joined_path_length(root_dir: str, sub_parts: Sequence[str], filename: str) -> int:
    root = root_dir.rstrip("\\/")
    total = len(root)
    for part in sub_parts:
        total += 1 + len(part)
    total += 1 + len(filename)
    return total


def fit_windows_path(
    root_dir: str,
    sub_parts: Sequence[str],
    stem: str,
    ext: str,
    *,
    max_path: int = WIN_SAFE_PATH_LIMIT,
    min_stem_len: int = 8,
    min_part_len: int = 8,
    platform_name: str | None = None,
) -> tuple[list[str], str, bool]:
    """Укладывает путь ``root_dir / *sub_parts / (stem + ext)`` в лимит Windows MAX_PATH.

    На не-Windows платформах возвращает аргументы без изменений.
    На Windows последовательно усекает имя файла (сохраняя расширение ``ext``),
    а затем самые длинные подпапки до ``min_part_len``.
    Возвращает ``(fitted_sub_parts, fitted_stem, exceeds_limit)``.
    """
    plat = (platform_name or sys.platform).lower()
    parts = list(sub_parts)
    cur_stem = stem
    if not plat.startswith("win"):
        return parts, cur_stem, False

    def _cur_len() -> int:
        return _joined_path_length(root_dir, parts, f"{cur_stem}{ext}")

    if _cur_len() <= max_path:
        return parts, cur_stem, False

    # Шаг 1: усекаем stem, сохраняя min_stem_len
    excess = _cur_len() - max_path
    if len(cur_stem) > min_stem_len:
        target_stem = max(min_stem_len, len(cur_stem) - excess)
        cur_stem = _trim_win_component(cur_stem, target_stem, fallback="book")

    # Шаг 2: если всё ещё превышает лимит — усекаем самые длинные подпапки
    while _cur_len() > max_path and parts:
        excess = _cur_len() - max_path
        longest_idx = max(range(len(parts)), key=lambda i: len(parts[i]))
        longest_len = len(parts[longest_idx])
        if longest_len <= min_part_len:
            break
        target_part = max(min_part_len, longest_len - excess)
        parts[longest_idx] = _trim_win_component(parts[longest_idx], target_part, fallback="dir")

    # Шаг 3: крайний резерв — дополнительно сокращаем stem до 4 символов, если это помогает уложиться
    if _cur_len() > max_path and len(cur_stem) > 4:
        excess = _cur_len() - max_path
        target_stem = max(4, len(cur_stem) - excess)
        cur_stem = _trim_win_component(cur_stem, target_stem, fallback="book")

    return parts, cur_stem, _cur_len() > max_path


def to_win_extended_path(path: str, *, platform_name: str | None = None) -> str:
    """Добавляет extended-length префикс ``\\\\?\\`` для локальных и UNC-путей на Windows."""
    plat = (platform_name or sys.platform).lower()
    raw = str(path)
    if not plat.startswith("win"):
        return raw
    if raw.startswith(("\\\\?\\", "\\\\.\\")):
        return raw
    norm = raw.replace("/", "\\")
    if norm.startswith("\\\\"):
        return "\\\\?\\UNC\\" + norm.lstrip("\\")
    if _WIN_DRIVE_RE.match(norm):
        return "\\\\?\\" + norm
    return raw


def prepare_windows_io_path(
    path: str,
    *,
    max_path: int = WIN_SAFE_PATH_LIMIT,
    platform_name: str | None = None,
) -> str:
    """Подготавливает путь к записи/чтению на Windows с учётом MAX_PATH.

    Если на Windows длина пути превышает ``max_path``:
    - для локальных (``C:\\...``) и UNC-путей применяет extended-length префикс ``\\\\?\\``;
    - если применить ``\\\\?\\`` невозможно, поднимает ``OSError(ENAMETOOLONG)`` до записи.
    """
    plat = (platform_name or sys.platform).lower()
    raw = str(path)
    if not plat.startswith("win") or len(raw) <= max_path:
        return raw
    extended = to_win_extended_path(raw, platform_name=plat)
    if extended.startswith("\\\\?\\"):
        return extended
    raise OSError(
        errno.ENAMETOOLONG,
        f"Путь превышает лимит Windows MAX_PATH ({WIN_MAX_PATH} симв.) и не поддерживает префикс \\\\?\\: {raw}",
    )


def format_bytes_human(num_bytes: int | float | None) -> str:
    """Форматирует размер в байтах в человекочитаемый вид (B / KB / MB / GB)."""
    try:
        b = max(0, int(num_bytes or 0))
    except (TypeError, ValueError):
        b = 0
    if b < 1024:
        return f"{b} B"
    if b < 1024 * 1024:
        return f"{b / 1024:.1f} KB"
    if b < 1024**3:
        return f"{b / (1024 * 1024):.2f} MB"
    return f"{b / (1024**3):.2f} GB"
