"""Filesystem helpers with cross-platform atomic replacement and Windows MAX_PATH safeguards."""

from __future__ import annotations

import errno
import ntpath
import os
import re
import shutil
import sys
import tempfile
import time
import unicodedata
from collections.abc import Sequence
from os import PathLike
from pathlib import Path

_RETRYABLE_WINERRORS = frozenset({5, 32})

WIN_MAX_PATH = 260
# Оставляем запас в 12 символов под NUL-терминатор, суффиксы дубликатов « (2)» и sidecar-файлы
WIN_SAFE_PATH_LIMIT = 248

_WIN_DRIVE_RE = re.compile(r"^[A-Za-z]:[\\/]")
WIN_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)
_WIN_RESERVED_NAMES = WIN_RESERVED_NAMES
_COMPOUND_EBOOK_EXTS = (".fb2.zip", ".fb3.zip", ".kepub.epub", ".mobi.prc")


def _is_retryable_replace_error(exc: BaseException) -> bool:
    """Return True for transient Windows file-lock errors during os.replace()."""
    if isinstance(exc, PermissionError):
        return True
    if isinstance(exc, OSError) and getattr(exc, "winerror", None) in _RETRYABLE_WINERRORS:
        return True
    return False


def _cross_device_atomic_replace(
    src: str | PathLike[str],
    dst: str | PathLike[str],
    *,
    max_attempts: int = 6,
    base_delay: float = 0.05,
    max_delay: float = 0.5,
) -> None:
    abs_src = os.path.abspath(os.fspath(src))
    abs_dst = os.path.abspath(os.fspath(dst))
    dst_dir = os.path.dirname(abs_dst) or "."
    os.makedirs(dst_dir, exist_ok=True)
    fd, tmp_dst = tempfile.mkstemp(prefix=".fbc_xdev_", suffix=".tmp", dir=dst_dir)
    try:
        with os.fdopen(fd, "wb") as out_fh, open(abs_src, "rb") as in_fh:
            shutil.copyfileobj(in_fh, out_fh, length=1024 * 1024)
            out_fh.flush()
            os.fsync(out_fh.fileno())
        atomic_replace(
            tmp_dst,
            abs_dst,
            max_attempts=max_attempts,
            base_delay=base_delay,
            max_delay=max_delay,
            allow_cross_device=False,
        )
    except Exception:
        if os.path.exists(tmp_dst):
            try:
                os.remove(tmp_dst)
            except OSError:
                pass
        raise
    try:
        os.remove(abs_src)
    except OSError:
        pass


def atomic_replace(
    src: str | PathLike[str],
    dst: str | PathLike[str],
    *,
    max_attempts: int = 6,
    base_delay: float = 0.05,
    max_delay: float = 0.5,
    allow_cross_device: bool = False,
) -> None:
    """Atomically replace ``dst`` with ``src``, retrying transient Windows locks.

    On Windows, antivirus scanners, Windows Search indexing, or briefly lingering
    readers can raise ``PermissionError`` (WinError 5 / WinError 32) on
    ``os.replace()``. Retrying with a short exponential backoff resolves transient
    locks without masking real I/O errors. When ``allow_cross_device=True``,
    falls back to same-directory temp copy + fsync + ``os.replace()`` on ``EXDEV``.
    """
    attempts = max(1, int(max_attempts))
    for attempt in range(attempts):
        try:
            os.replace(src, dst)
            return
        except OSError as exc:
            if allow_cross_device and exc.errno == errno.EXDEV:
                _cross_device_atomic_replace(
                    src,
                    dst,
                    max_attempts=attempts,
                    base_delay=base_delay,
                    max_delay=max_delay,
                )
                return
            if not _is_retryable_replace_error(exc) or attempt >= attempts - 1:
                raise
            delay = min(max_delay, base_delay * (2**attempt))
            if delay > 0:
                time.sleep(delay)


def atomic_write_bytes(
    filepath: str | PathLike[str],
    data: bytes,
    *,
    prefix: str = ".fbc_tmp_",
) -> None:
    """Атомарно записывает байты в файл через временный файл в той же папке и atomic_replace()."""
    abs_path = os.path.abspath(os.fspath(filepath))
    parent = os.path.dirname(abs_path) or "."
    io_path = prepare_windows_io_path(abs_path)
    io_parent = prepare_windows_io_path(parent)
    os.makedirs(io_parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=prefix, suffix=".tmp", dir=io_parent)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        atomic_replace(tmp_path, io_path)
    except Exception:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        raise


def _strip_win_extended_prefix(path: Path) -> Path:
    """Снимает Windows extended-length префикс ``\\\\?\\`` / ``\\\\?\\UNC\\`` для корректного сравнения путей."""
    raw = str(path)
    if raw.startswith("\\\\?\\UNC\\") or raw.startswith("\\\\?\\unc\\"):
        return Path("\\\\" + raw[8:])
    if raw.startswith("\\\\?\\"):
        return Path(raw[4:])
    return path


def ensure_within_dir(
    root: str | PathLike[str],
    candidate: str | PathLike[str],
    *,
    error_cls: type[Exception] = ValueError,
    error_message: str = "Target path is outside root directory",
) -> Path:
    """Проверяет, что разрешённый путь ``candidate`` лежит внутри ``root``, иначе поднимает ``error_cls``."""
    root_real = _strip_win_extended_prefix(Path(root).resolve())
    cand_real = _strip_win_extended_prefix(Path(candidate).resolve())
    try:
        cand_real.relative_to(root_real)
    except ValueError as exc:
        raise error_cls(error_message) from exc
    return cand_real


def normalize_nfc(text: str) -> str:
    """Нормализует Unicode-строку (например, имя файла из macOS NFD) к форме NFC."""
    return unicodedata.normalize("NFC", str(text or ""))


def split_ebook_ext(filename: str) -> tuple[str, str]:
    """Разделяет имя файла на ``(stem, ext)``, сохраняя составные расширения книг."""
    filename = normalize_nfc(filename)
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
    norm = ntpath.normpath(raw.replace("/", "\\"))
    if not norm.startswith("\\\\") and not _WIN_DRIVE_RE.match(norm) and sys.platform.startswith("win"):
        norm = ntpath.abspath(norm)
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


_COMMON_RU_LOWER = frozenset("оеаинтсрвлкмдпуяыьгзбчйхжшюцщэфъё")
_TOP_RU_LOWER = frozenset("оеаинтсрвл")


def _detect_bomless_utf16(raw: bytes) -> str | None:
    """Определяет BOM-less UTF-16LE / UTF-16BE для текстовых файлов по распределению старших байтов."""
    if len(raw) < 4 or (len(raw) % 2) != 0:
        return None
    sample_len = min(len(raw), 4096) & ~1
    sample = raw[:sample_len]
    pairs = sample_len // 2
    if pairs < 2:
        return None
    even = sample[0::2]
    odd = sample[1::2]
    even_nulls = even.count(0)
    odd_nulls = odd.count(0)
    even_cyr = even.count(0x04)
    odd_cyr = odd.count(0x04)

    le_markers = (odd_nulls + odd_cyr) / pairs
    be_markers = (even_nulls + even_cyr) / pairs

    if le_markers >= 0.6 and (even_nulls / pairs) < 0.1 and (odd_nulls > 0 or (odd_cyr / pairs) >= 0.5):
        return "utf-16-le"
    if be_markers >= 0.6 and (odd_nulls / pairs) < 0.1 and (even_nulls > 0 or (even_cyr / pairs) >= 0.5):
        return "utf-16-be"
    return None


def _looks_like_damaged_utf8(raw: bytes) -> bool:
    """Возвращает True, если байты являются UTF-8 с небольшим числом повреждённых байтов."""
    sample = raw[:32768]
    decoded = sample.decode("utf-8", errors="replace")
    repl = decoded.count("\ufffd")
    if repl == 0:
        return True
    valid_non_ascii = sum(1 for ch in decoded if ord(ch) > 127 and ch != "\ufffd")
    if valid_non_ascii < 2:
        return False
    return valid_non_ascii >= repl * 3


def _score_cyrillic_decoding(text: str) -> float:
    """Частотная эвристика качества декодирования русского текста (различает windows-1251 и koi8-r)."""
    score = 0.0
    sample = text[:16384]
    for ch in sample:
        code = ord(ch)
        if code < 128:
            continue
        if ch in _COMMON_RU_LOWER:
            score += 3.5 if ch in _TOP_RU_LOWER else 2.0
        elif "А" <= ch <= "Я" or ch == "Ё":
            score += 0.2
        elif ch == "\ufffd" or (0x2500 <= code <= 0x257F) or (0x0080 <= code <= 0x00BF):
            score -= 3.0
        else:
            score -= 1.5
    return score


def decode_bytes_with_fallback(
    raw: bytes,
    *,
    declared_encoding: str | None = None,
    detect_bomless_utf16: bool = False,
) -> str:
    """Декодирует байты с поддержкой BOM, BOM-less UTF-16, битого UTF-8 и эвристикой cp1251/koi8-r."""
    if not raw:
        return ""
    if raw.startswith((b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")):
        return raw.decode("utf-32", errors="replace")
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16", errors="replace")
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw[3:].decode("utf-8", errors="replace")
    if raw.startswith((b"<\x00\x00\x00", b"\x00\x00\x00<")):
        enc = "utf-32-le" if raw.startswith(b"<\x00\x00\x00") else "utf-32-be"
        return raw.decode(enc, errors="replace")
    if raw.startswith((b"<\x00", b"\x00<")):
        enc = "utf-16-le" if raw.startswith(b"<\x00") else "utf-16-be"
        return raw.decode(enc, errors="replace")

    if detect_bomless_utf16:
        bomless = _detect_bomless_utf16(raw)
        if bomless is not None:
            return raw.decode(bomless, errors="replace")

    if declared_encoding:
        try:
            return raw.decode(declared_encoding)
        except (LookupError, UnicodeDecodeError):
            pass

    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        pass

    if _looks_like_damaged_utf8(raw):
        return raw.decode("utf-8", errors="replace")

    cp1251_text = raw.decode("windows-1251", errors="replace")
    koi8_text = raw.decode("koi8-r", errors="replace")
    if _score_cyrillic_decoding(koi8_text) > _score_cyrillic_decoding(cp1251_text):
        return koi8_text
    return cp1251_text
