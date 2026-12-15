"""Общий потоковый ридер ZIP-записей с защитой от zip-бомб и поддельных заголовков."""

from __future__ import annotations

import posixpath
import urllib.parse
import zipfile
from collections.abc import Iterator

DEFAULT_ZIP_CHUNK_SIZE = 65536
DEFAULT_MAX_ZIP_ENTRIES = 10000
DEFAULT_MAX_ENTRY_BYTES = 50 * 1024 * 1024
DEFAULT_MAX_TOTAL_BYTES = 250 * 1024 * 1024
DEFAULT_MAX_COMPRESSION_RATIO = 200.0
DEFAULT_MIN_RATIO_CHECK_BYTES = 1024 * 1024


class ZipSecurityError(ValueError):
    """Нарушение лимитов безопасности при потоковом чтении ZIP-архива."""


def normalize_safe_zip_path(path: str) -> str:
    """Нормализует путь записи ZIP и возвращает '' для небезопасных путей (Zip Slip, абсолютные, пустые)."""
    raw = urllib.parse.unquote(str(path or "")).replace("\\", "/")
    if "\x00" in raw:
        return ""
    if raw.startswith("/") or (len(raw) >= 2 and raw[1] == ":" and raw[0].isalpha()):
        return ""
    norm = posixpath.normpath(raw.lstrip("/"))
    if norm in ("", ".") or norm.startswith("../") or norm == "..":
        return ""
    return norm


def validate_zip_entries_count(
    zf: zipfile.ZipFile,
    *,
    max_entries: int | None = None,
) -> list[zipfile.ZipInfo]:
    """Проверяет лимит числа записей в ZIP-архиве и возвращает список объектов ZipInfo."""
    infos = zf.infolist()
    limit = DEFAULT_MAX_ZIP_ENTRIES if max_entries is None else int(max_entries)
    if len(infos) > limit:
        raise ZipSecurityError(
            f"ZIP archive exceeds entry count limit ({limit} entries): {len(infos)}"
        )
    return infos


class ZipReadBudget:
    """Кумулятивный бюджет распаковки для одного ZIP-архива."""

    def __init__(
        self,
        *,
        max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
        max_entry_bytes: int = DEFAULT_MAX_ENTRY_BYTES,
        max_compression_ratio: float | None = DEFAULT_MAX_COMPRESSION_RATIO,
        min_ratio_check_bytes: int = DEFAULT_MIN_RATIO_CHECK_BYTES,
    ) -> None:
        self.max_total_bytes = int(max_total_bytes)
        self.max_entry_bytes = int(max_entry_bytes)
        self.max_compression_ratio = max_compression_ratio
        self.min_ratio_check_bytes = int(min_ratio_check_bytes)
        self.total_bytes_read = 0

    def check_compression_ratio(self, info: zipfile.ZipInfo, entry_bytes: int) -> None:
        _check_compression_ratio(
            info,
            entry_bytes,
            max_compression_ratio=self.max_compression_ratio,
            min_ratio_check_bytes=self.min_ratio_check_bytes,
        )

    def consume(self, chunk_len: int, entry_bytes: int, info: zipfile.ZipInfo, *, entry_limit: int) -> None:
        if entry_bytes > entry_limit:
            raise ZipSecurityError(
                f"ZIP entry exceeds decompressed size limit ({entry_limit} bytes): {info.filename}"
            )
        self.total_bytes_read += chunk_len
        if self.total_bytes_read > self.max_total_bytes:
            raise ZipSecurityError(
                f"ZIP archive exceeds cumulative decompressed size limit ({self.max_total_bytes} bytes)"
            )
        self.check_compression_ratio(info, entry_bytes)


def _check_compression_ratio(
    info: zipfile.ZipInfo,
    entry_bytes: int,
    *,
    max_compression_ratio: float | None,
    min_ratio_check_bytes: int,
) -> None:
    if max_compression_ratio is None or max_compression_ratio <= 0:
        return
    if entry_bytes < min_ratio_check_bytes:
        return
    if info.compress_type == zipfile.ZIP_STORED:
        return
    compressed = max(1, int(info.compress_size or 0))
    ratio = entry_bytes / compressed
    if ratio > max_compression_ratio:
        raise ZipSecurityError(
            f"ZIP entry compression ratio ({ratio:.1f}x) exceeds safety limit "
            f"({max_compression_ratio:.0f}x): {info.filename}"
        )


def read_zip_entry_streaming(
    zf: zipfile.ZipFile,
    member: str | zipfile.ZipInfo,
    *,
    max_bytes: int | None = None,
    budget: ZipReadBudget | None = None,
    max_compression_ratio: float | None = DEFAULT_MAX_COMPRESSION_RATIO,
    min_ratio_check_bytes: int = DEFAULT_MIN_RATIO_CHECK_BYTES,
    chunk_size: int = DEFAULT_ZIP_CHUNK_SIZE,
) -> bytes:
    """Потоково читает ZIP-запись чанками, контролируя фактические байты, бюджет архива и степень сжатия."""
    info = member if isinstance(member, zipfile.ZipInfo) else zf.getinfo(member)
    if max_bytes is not None:
        entry_limit = int(max_bytes)
    elif budget is not None:
        entry_limit = budget.max_entry_bytes
    else:
        entry_limit = DEFAULT_MAX_ENTRY_BYTES

    if info.file_size > entry_limit:
        raise ZipSecurityError(
            f"ZIP entry exceeds declared size limit ({entry_limit} bytes): {info.filename}"
        )

    eff_chunk = max(1024, int(chunk_size or DEFAULT_ZIP_CHUNK_SIZE))
    buf = bytearray()
    entry_bytes = 0
    with zf.open(info, "r") as fh:
        while True:
            remaining_entry = entry_limit - entry_bytes
            read_sz = min(eff_chunk, remaining_entry + 1)
            if budget is not None:
                remaining_total = budget.max_total_bytes - budget.total_bytes_read
                if remaining_total < 0:
                    raise ZipSecurityError(
                        f"ZIP archive exceeds cumulative decompressed size limit ({budget.max_total_bytes} bytes)"
                    )
                read_sz = min(read_sz, remaining_total + 1)
            chunk = fh.read(read_sz)
            if not chunk:
                break
            entry_bytes += len(chunk)
            if budget is not None:
                budget.consume(len(chunk), entry_bytes, info, entry_limit=entry_limit)
            else:
                if entry_bytes > entry_limit:
                    raise ZipSecurityError(
                        f"ZIP entry exceeds decompressed size limit ({entry_limit} bytes): {info.filename}"
                    )
                _check_compression_ratio(
                    info,
                    entry_bytes,
                    max_compression_ratio=max_compression_ratio,
                    min_ratio_check_bytes=min_ratio_check_bytes,
                )
            buf.extend(chunk)
    return bytes(buf)


def iter_zip_entry_lines_streaming(
    zf: zipfile.ZipFile,
    member: str | zipfile.ZipInfo,
    *,
    max_bytes: int | None = None,
    budget: ZipReadBudget | None = None,
    max_compression_ratio: float | None = DEFAULT_MAX_COMPRESSION_RATIO,
    min_ratio_check_bytes: int = DEFAULT_MIN_RATIO_CHECK_BYTES,
    chunk_size: int = DEFAULT_ZIP_CHUNK_SIZE,
    encoding: str = "utf-8",
    errors: str = "replace",
) -> Iterator[str]:
    """Потоково читает текстовые строки ZIP-записи чанками с контролем фактического размера и бюджета архива."""
    info = member if isinstance(member, zipfile.ZipInfo) else zf.getinfo(member)
    if max_bytes is not None:
        entry_limit = int(max_bytes)
    elif budget is not None:
        entry_limit = budget.max_entry_bytes
    else:
        entry_limit = DEFAULT_MAX_ENTRY_BYTES

    if info.file_size > entry_limit:
        raise ZipSecurityError(
            f"ZIP entry exceeds declared size limit ({entry_limit} bytes): {info.filename}"
        )

    eff_chunk = max(1024, int(chunk_size or DEFAULT_ZIP_CHUNK_SIZE))
    entry_bytes = 0
    pending = bytearray()
    with zf.open(info, "r") as fh:
        while True:
            remaining_entry = entry_limit - entry_bytes
            read_sz = min(eff_chunk, remaining_entry + 1)
            if budget is not None:
                remaining_total = budget.max_total_bytes - budget.total_bytes_read
                if remaining_total < 0:
                    raise ZipSecurityError(
                        f"ZIP archive exceeds cumulative decompressed size limit ({budget.max_total_bytes} bytes)"
                    )
                read_sz = min(read_sz, remaining_total + 1)
            chunk = fh.read(read_sz)
            if not chunk:
                break
            entry_bytes += len(chunk)
            if budget is not None:
                budget.consume(len(chunk), entry_bytes, info, entry_limit=entry_limit)
            else:
                if entry_bytes > entry_limit:
                    raise ZipSecurityError(
                        f"ZIP entry exceeds decompressed size limit ({entry_limit} bytes): {info.filename}"
                    )
                _check_compression_ratio(
                    info,
                    entry_bytes,
                    max_compression_ratio=max_compression_ratio,
                    min_ratio_check_bytes=min_ratio_check_bytes,
                )
            pending.extend(chunk)
            while True:
                nl_pos = pending.find(b"\n")
                if nl_pos == -1:
                    break
                raw_line = bytes(pending[:nl_pos])
                del pending[: nl_pos + 1]
                yield raw_line.decode(encoding, errors=errors).rstrip("\r")
    if pending:
        yield bytes(pending).decode(encoding, errors=errors).rstrip("\r\n")
