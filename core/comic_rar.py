"""Безопасная поддержка архивов комиксов .cbr (RAR) без сторонних Python-зависимостей.

Использует системные распаковщики в порядке приоритета:
``bsdtar`` (встроен в macOS и Windows 10/11 как ``tar``) -> ``unar`` -> ``7z``/``7zz``/``7za`` -> ``unrar``.
Также прозрачно обрабатывает распространённые «псевдо-CBR» (ZIP-архивы, переименованные в ``.cbr``).

Реализованы защитные ограничения:
- проверка сигнатуры (magic bytes) RAR4 / RAR5 / ZIP;
- защита от Zip/Path Slip (запрет ``..``, абсолютных путей, букв дисков Windows и символических ссылок);
- лимит числа файлов, максимального размера одного файла и суммарного объёма распаковки;
- таймаут выполнения внешнего процесса и атомарная сборка ``.cbz`` с проверкой ``testzip()``.
"""

from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from functools import lru_cache

from core.fs_utils import atomic_replace
from core.logger import get_logger
from core.zip_security import DEFAULT_MAX_ZIP_ENTRIES, ZipReadBudget, validate_zip_entries_count

logger = get_logger("comic_rar")

RAR4_MAGIC = b"Rar!\x1a\x07\x00"
RAR5_MAGIC = b"Rar!\x1a\x07\x01\x00"

DEFAULT_EXTRACT_TIMEOUT_SEC = 180
MAX_CBR_ENTRIES = DEFAULT_MAX_ZIP_ENTRIES
MAX_CBR_ENTRY_BYTES = 128 * 1024 * 1024  # 128 МБ на один файл
MAX_CBR_TOTAL_BYTES = 1024 * 1024 * 1024  # 1 ГБ на распакованный комикс

_COMIC_IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp")
_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:")


class CbrExtractorNotFoundError(RuntimeError):
    """В системе не найден ни один поддерживаемый распаковщик RAR (bsdtar/unar/7z/unrar)."""


class CbrCancelledError(RuntimeError):
    """Операция распаковки/конвертации .cbr отменена пользователем."""


def _run_subprocess_cancellable(
    cmd: list[str],
    *,
    cancel_event=None,
    timeout: int = DEFAULT_EXTRACT_TIMEOUT_SEC,
) -> subprocess.CompletedProcess:
    """Запускает подпроцесс с поддержкой cancel_event, таймаута и параллельного слива stdout/stderr."""
    if cancel_event is not None and cancel_event.is_set():
        raise CbrCancelledError("Распаковка .cbr отменена.")
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=_subprocess_creationflags(),
    )
    out_chunks: list[bytes] = []
    err_chunks: list[bytes] = []

    def _drain(stream, sink: list[bytes]) -> None:
        if stream is None:
            return
        try:
            while True:
                chunk = stream.read(65536)
                if not chunk:
                    break
                sink.append(chunk)
        except Exception:
            pass
        finally:
            try:
                stream.close()
            except Exception:
                pass

    t_out = threading.Thread(target=_drain, args=(proc.stdout, out_chunks), daemon=True)
    t_err = threading.Thread(target=_drain, args=(proc.stderr, err_chunks), daemon=True)
    t_out.start()
    t_err.start()

    deadline = time.monotonic() + max(1, int(timeout))
    try:
        while True:
            rc = proc.poll()
            if rc is not None:
                break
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
                raise CbrCancelledError("Распаковка .cbr отменена.")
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
                raise subprocess.TimeoutExpired(cmd, timeout)
            time.sleep(0.05)
    finally:
        if proc.poll() is None:
            try:
                proc.kill()
                proc.wait(timeout=2.0)
            except Exception:
                pass
        t_out.join(timeout=2.0)
        t_err.join(timeout=2.0)

    stdout_text = b"".join(out_chunks).decode("utf-8", errors="replace")
    stderr_text = b"".join(err_chunks).decode("utf-8", errors="replace")
    return subprocess.CompletedProcess(cmd, proc.returncode, stdout_text, stderr_text)


class CbrSecurityError(ValueError):
    """Обнаружена небезопасная структура архива .cbr (Path Slip, symlink или превышение лимитов)."""


def is_rar_file(path: str) -> bool:
    """Проверяет, начинается ли файл с сигнатуры RAR4 или RAR5."""
    if not path or not os.path.isfile(path):
        return False
    try:
        with open(path, "rb") as fh:
            head = fh.read(8)
        return head.startswith(RAR4_MAGIC) or head.startswith(RAR5_MAGIC)
    except OSError:
        return False


def is_zip_renamed_as_cbr(path: str) -> bool:
    """Возвращает True, если файл является ZIP-архивом (часто встречается с расширением .cbr)."""
    if not path or not os.path.isfile(path):
        return False
    try:
        return bool(zipfile.is_zipfile(path))
    except OSError:
        return False


def is_valid_cbr_file(path: str) -> bool:
    """Проверяет, что файл является корректным RAR- или ZIP-архивом комикса."""
    return is_rar_file(path) or is_zip_renamed_as_cbr(path)


def _subprocess_creationflags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform.startswith("win") else 0


@lru_cache(maxsize=8)
def _is_bsdtar_executable(tar_exe: str) -> bool:
    """Проверяет, является ли системный ``tar`` реализацией ``bsdtar`` / ``libarchive``."""
    if not tar_exe:
        return False
    try:
        proc = subprocess.run(
            [tar_exe, "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            creationflags=_subprocess_creationflags(),
        )
        out = f"{proc.stdout or ''}\n{proc.stderr or ''}".lower()
        return "bsdtar" in out or "libarchive" in out
    except Exception:
        return False


def find_cbr_extractor() -> tuple[str, str] | None:
    """Ищет доступный системный распаковщик RAR. Возвращает ``(backend, exe_path)`` или ``None``."""
    bsdtar_exe = shutil.which("bsdtar")
    if bsdtar_exe:
        return ("bsdtar", bsdtar_exe)

    tar_exe = shutil.which("tar")
    if tar_exe and _is_bsdtar_executable(tar_exe):
        return ("bsdtar", tar_exe)

    unar_exe = shutil.which("unar")
    if unar_exe and shutil.which("lsar"):
        return ("unar", unar_exe)

    for seven_zip_name in ("7z", "7zz", "7za"):
        sz_exe = shutil.which(seven_zip_name)
        if sz_exe:
            return ("7z", sz_exe)

    unrar_exe = shutil.which("unrar")
    if unrar_exe:
        return ("unrar", unrar_exe)

    return None


def is_cbr_extractor_available() -> bool:
    """Возвращает True, если в системе доступен распаковщик для .cbr (RAR)."""
    return find_cbr_extractor() is not None


def _validate_archive_entry_name(raw_name: str) -> str:
    """Проверяет имя записи архива на Path Slip и возвращает нормализованный относительный путь."""
    text = str(raw_name or "").replace("\r", "").replace("\n", "").strip()
    if not text:
        return ""
    if "\x00" in text:
        raise CbrSecurityError("Недопустимый NUL-байт в имени файла архива .cbr.")

    norm = text.replace("\\", "/")
    if norm.startswith("/") or _WINDOWS_DRIVE_RE.match(norm):
        raise CbrSecurityError(f"Небезопасный абсолютный путь в архиве .cbr: {raw_name!r}")

    while norm.startswith("./"):
        norm = norm[2:]
    norm = norm.rstrip("/")
    if not norm or norm == ".":
        return ""

    parts = [p for p in norm.split("/") if p]
    for part in parts:
        if part in (".", ".."):
            raise CbrSecurityError(f"Обнаружен Path Slip в архиве .cbr: {raw_name!r}")
    return "/".join(parts)


def _is_junk_comic_entry(rel_posix: str) -> bool:
    low = str(rel_posix or "").replace("\\", "/").strip("/")
    if not low:
        return True
    parts = [p for p in low.split("/") if p]
    if any(p.lower() == "__macosx" or p.startswith("._") for p in parts):
        return True
    return parts[-1].lower() in ("thumbs.db", ".ds_store", "desktop.ini")


def _parse_7z_slt_entries(stdout_text: str) -> list[tuple[str, int, bool]]:
    """Разбирает вывод ``7z l -slt`` в список ``(path, size, is_symlink)``."""
    entries: list[tuple[str, int, bool]] = []
    cur_path = ""
    cur_size = 0
    cur_is_dir = False
    cur_is_symlink = False

    def _flush() -> None:
        nonlocal cur_path, cur_size, cur_is_dir, cur_is_symlink
        if cur_path and not cur_is_dir:
            entries.append((cur_path, cur_size, cur_is_symlink))
        cur_path = ""
        cur_size = 0
        cur_is_dir = False
        cur_is_symlink = False

    in_entries = False
    for line in (stdout_text or "").splitlines():
        stripped = line.strip()
        if stripped == "----------":
            in_entries = True
            continue
        if not in_entries:
            continue
        if not stripped:
            _flush()
            continue
        if "=" not in stripped:
            continue
        key, val = stripped.split("=", 1)
        k = key.strip().lower()
        v = val.strip()
        if k == "path":
            cur_path = v
        elif k == "size":
            try:
                cur_size = int(v)
            except ValueError:
                cur_size = 0
        elif k == "folder":
            cur_is_dir = v == "+"
        elif k == "attributes":
            if _SEVEN_ZIP_POSIX_LINK_RE.search(v) or _SEVEN_ZIP_DOS_LINK_RE.search(v):
                # Unix ('l...') или DOS/NTFS ('L' / 'AL') symlink-атрибут в 7z -slt
                cur_is_symlink = True
        elif k == "symbolic link" and v:
            cur_is_symlink = True
    _flush()
    return entries


_SEVEN_ZIP_POSIX_LINK_RE = re.compile(r"(?:^|\s)l[rwxstST\-]{9}")
_SEVEN_ZIP_DOS_LINK_RE = re.compile(r"(?:^|\s)[A-Z._\-]*L[A-Z._\-]*(?:\s|$)")
_BSDTAR_LS_RE = re.compile(
    r"^([dlcbps\-][rwxstST\-]{9}[+@.]?)\s+\S+\s+\S+\s+\S+\s+(\d+)\s+"
    r"(?:\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}|\S+\s+\S+\s+\S+)\s+(.+)$"
)


def _parse_bsdtar_tvf_entries(stdout_text: str) -> list[tuple[str, int, bool]]:
    """Разбирает вывод ``bsdtar -tvf`` в список ``(path, size, is_symlink)``."""
    entries: list[tuple[str, int, bool]] = []
    for raw_line in (stdout_text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        m = _BSDTAR_LS_RE.match(line)
        if not m:
            raise CbrSecurityError(f"Не удалось безопасно разобрать строку оглавления bsdtar: {line!r}")
        mode, size_str, name = m.group(1), m.group(2), m.group(3)
        kind = mode[:1]
        if kind == "d":
            continue
        is_sym = kind == "l"
        if is_sym and " -> " in name:
            name = name.split(" -> ", 1)[0]
        try:
            size_val = int(size_str)
        except ValueError:
            size_val = 0
        entries.append((name, max(0, size_val), is_sym))
    return entries


def _parse_unrar_lt_entries(stdout_text: str) -> list[tuple[str, int, bool]]:
    """Разбирает вывод ``unrar lt`` в список ``(path, size, is_symlink)``."""
    entries: list[tuple[str, int, bool]] = []
    cur_name = ""
    cur_size = 0
    cur_is_dir = False
    cur_is_sym = False

    def _flush() -> None:
        nonlocal cur_name, cur_size, cur_is_dir, cur_is_sym
        if cur_name and not cur_is_dir:
            entries.append((cur_name, max(0, cur_size), cur_is_sym))
        cur_name = ""
        cur_size = 0
        cur_is_dir = False
        cur_is_sym = False

    for raw_line in (stdout_text or "").splitlines():
        stripped = raw_line.strip()
        if not stripped:
            _flush()
            continue
        if ":" not in stripped:
            continue
        key, val = stripped.split(":", 1)
        k = key.strip().lower()
        v = val.strip()
        if k == "name":
            if cur_name:
                _flush()
            cur_name = v
        elif k == "type":
            low_v = v.lower()
            if "directory" in low_v:
                cur_is_dir = True
            elif "symlink" in low_v or "link" in low_v:
                cur_is_sym = True
        elif k == "size":
            try:
                cur_size = int(v)
            except ValueError:
                cur_size = 0
        elif k == "target" and v:
            cur_is_sym = True
    _flush()
    return entries


def _parse_lsar_json_entries(stdout_text: str) -> list[tuple[str, int, bool]]:
    """Разбирает JSON-вывод ``lsar -j`` в список ``(path, size, is_symlink)``."""
    import json

    data = json.loads(stdout_text or "{}")
    contents = data.get("lsarContents") if isinstance(data, dict) else None
    if not isinstance(contents, list):
        return []
    entries: list[tuple[str, int, bool]] = []
    for item in contents:
        if not isinstance(item, dict):
            continue
        if item.get("XADIsDirectory"):
            continue
        raw_name = str(item.get("XADFileName") or "")
        if not raw_name:
            continue
        try:
            size_val = int(item.get("XADFileSize") or 0)
        except (TypeError, ValueError):
            size_val = 0
        is_sym = bool(item.get("XADIsSymbolicLink") or item.get("XADIsLink"))
        entries.append((raw_name, max(0, size_val), is_sym))
    return entries


def _validate_parsed_rar_entries(
    entries: list[tuple[str, int, bool]],
    *,
    max_entries: int,
    max_entry_bytes: int,
    max_total_bytes: int,
) -> None:
    if len(entries) > max_entries:
        raise CbrSecurityError(f"В архиве .cbr слишком много файлов ({len(entries)} > {max_entries}).")
    total_size = 0
    for raw_name, size_val, is_sym in entries:
        if is_sym:
            raise CbrSecurityError(f"Архив .cbr содержит символическую ссылку: {raw_name!r}")
        _validate_archive_entry_name(raw_name)
        if size_val > max_entry_bytes:
            raise CbrSecurityError(
                f"Файл {raw_name!r} в архиве .cbr превышает лимит размера ({size_val} > {max_entry_bytes} байт)."
            )
        total_size += max(0, size_val)
        if total_size > max_total_bytes:
            raise CbrSecurityError(
                f"Суммарный размер архива .cbr превышает лимит ({total_size} > {max_total_bytes} байт)."
            )


def _prevalidate_rar_entries(
    cbr_path: str,
    backend: str,
    exe_path: str,
    *,
    max_entries: int,
    max_entry_bytes: int,
    max_total_bytes: int,
    timeout: int,
    cancel_event=None,
) -> None:
    """Предварительно проверяет оглавление RAR-архива до распаковки (имена, symlink, лимиты размера)."""
    abs_cbr = os.path.abspath(cbr_path)
    cmd: list[str] | None = None
    if backend == "bsdtar":
        cmd = [exe_path, "-tvf", abs_cbr]
    elif backend == "7z":
        cmd = [exe_path, "l", "-slt", abs_cbr]
    elif backend == "unrar":
        cmd = [exe_path, "lt", abs_cbr]
    elif backend == "unar":
        lsar_exe = shutil.which("lsar")
        if not lsar_exe:
            raise CbrSecurityError(
                "Для безопасной предварительной проверки архива .cbr через unar требуется утилита lsar."
            )
        cmd = [lsar_exe, "-j", abs_cbr]
    else:
        raise CbrSecurityError(f"Неподдерживаемый распаковщик для проверки .cbr: {backend}")

    proc = _run_subprocess_cancellable(
        cmd,
        cancel_event=cancel_event,
        timeout=min(60, max(10, int(timeout))),
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or f"exit code {proc.returncode}").strip()
        raise RuntimeError(f"Не удалось прочитать оглавление .cbr ({backend}): {err}")

    if backend == "7z":
        parsed = _parse_7z_slt_entries(proc.stdout)
    elif backend == "bsdtar":
        parsed = _parse_bsdtar_tvf_entries(proc.stdout)
    elif backend == "unrar":
        parsed = _parse_unrar_lt_entries(proc.stdout)
    elif backend == "unar":
        try:
            parsed = _parse_lsar_json_entries(proc.stdout)
        except ValueError as exc:
            raise RuntimeError(f"Не удалось разобрать оглавление .cbr ({backend}): {exc}") from exc
    else:
        parsed = []

    _validate_parsed_rar_entries(
        parsed,
        max_entries=max_entries,
        max_entry_bytes=max_entry_bytes,
        max_total_bytes=max_total_bytes,
    )


def _extract_zip_as_cbr(
    cbr_path: str,
    dest_dir: str,
    *,
    max_entries: int,
    max_entry_bytes: int,
    max_total_bytes: int,
) -> list[str]:
    """Безопасно распаковывает ZIP-архив с расширением .cbr в dest_dir."""
    os.makedirs(dest_dir, exist_ok=True)
    abs_dest = os.path.realpath(dest_dir)
    extracted: list[str] = []
    budget = ZipReadBudget(max_total_bytes=max_total_bytes, max_entry_bytes=max_entry_bytes)

    with zipfile.ZipFile(cbr_path, "r") as zf:
        infos = validate_zip_entries_count(zf, max_entries=max_entries)
        for info in infos:
            if info.is_dir():
                continue
            # Проверка на symlink в UNIX external_attr
            unix_mode = (info.external_attr >> 16) & 0o170000
            if unix_mode == stat.S_IFLNK:
                raise CbrSecurityError(f"Архив .cbr содержит символическую ссылку: {info.filename!r}")
            rel_posix = _validate_archive_entry_name(info.filename)
            if not rel_posix:
                continue
            target_path = os.path.realpath(os.path.join(abs_dest, *rel_posix.split("/")))
            if os.path.commonpath([abs_dest, target_path]) != abs_dest:
                raise CbrSecurityError(f"Обнаружен Path Slip в архиве .cbr: {info.filename!r}")

            os.makedirs(os.path.dirname(target_path), exist_ok=True)
            with zf.open(info, "r") as src, open(target_path, "wb") as dst:
                entry_read = 0
                while True:
                    chunk = src.read(65536)
                    if not chunk:
                        break
                    entry_read += len(chunk)
                    budget.consume(len(chunk), entry_read, info, entry_limit=max_entry_bytes)
                    dst.write(chunk)
            extracted.append(rel_posix)

    return extracted


def _scan_and_validate_extracted_tree(
    root_dir: str,
    *,
    max_entries: int,
    max_entry_bytes: int,
    max_total_bytes: int,
) -> list[str]:
    """Проверяет распакованное дерево на symlink, Path Slip и лимиты числа/размера файлов."""
    abs_root = os.path.realpath(root_dir)
    files: list[str] = []
    total_bytes = 0

    for cur_dir, dirnames, filenames in os.walk(abs_root, followlinks=False):
        for dname in dirnames:
            dfull = os.path.join(cur_dir, dname)
            if os.path.islink(dfull):
                raise CbrSecurityError(f"Распакованный архив .cbr содержит символическую ссылку: {dname!r}")
        for fname in filenames:
            ffull = os.path.join(cur_dir, fname)
            if os.path.islink(ffull):
                raise CbrSecurityError(f"Распакованный архив .cbr содержит символическую ссылку: {fname!r}")
            real_f = os.path.realpath(ffull)
            if os.path.commonpath([abs_root, real_f]) != abs_root:
                raise CbrSecurityError(f"Файл выходит за пределы каталога распаковки: {fname!r}")
            try:
                fsize = os.path.getsize(real_f)
            except OSError:
                fsize = 0
            if fsize > max_entry_bytes:
                raise CbrSecurityError(
                    f"Файл {fname!r} превышает лимит размера ({fsize} > {max_entry_bytes} байт)."
                )
            total_bytes += fsize
            if total_bytes > max_total_bytes:
                raise CbrSecurityError(
                    f"Суммарный размер распакованного .cbr превышает лимит ({total_bytes} > {max_total_bytes} байт)."
                )
            rel = os.path.relpath(real_f, abs_root).replace("\\", "/")
            _validate_archive_entry_name(rel)
            files.append(rel)
            if len(files) > max_entries:
                raise CbrSecurityError(f"Число файлов в архиве .cbr превышает лимит ({max_entries}).")

    return files


def extract_cbr_to_dir(
    cbr_path: str,
    dest_dir: str,
    *,
    max_entries: int = MAX_CBR_ENTRIES,
    max_entry_bytes: int = MAX_CBR_ENTRY_BYTES,
    max_total_bytes: int = MAX_CBR_TOTAL_BYTES,
    timeout: int = DEFAULT_EXTRACT_TIMEOUT_SEC,
    extractor: tuple[str, str] | None = None,
    cancel_event=None,
) -> list[str]:
    """Безопасно распаковывает файл ``.cbr`` в ``dest_dir`` и возвращает список относительных POSIX-путей."""
    if cancel_event is not None and cancel_event.is_set():
        raise CbrCancelledError("Распаковка .cbr отменена.")
    if not cbr_path or not os.path.isfile(cbr_path):
        raise FileNotFoundError(f"Файл комикса не найден: {cbr_path}")

    if is_zip_renamed_as_cbr(cbr_path):
        return _extract_zip_as_cbr(
            cbr_path,
            dest_dir,
            max_entries=max_entries,
            max_entry_bytes=max_entry_bytes,
            max_total_bytes=max_total_bytes,
        )

    if not is_rar_file(cbr_path):
        raise ValueError(f"Файл не является корректным RAR/CBR-архивом: {os.path.basename(cbr_path)}")

    chosen = extractor if extractor is not None else find_cbr_extractor()
    if chosen is None:
        raise CbrExtractorNotFoundError(
            "Для чтения архивов .cbr (RAR) требуется системный распаковщик "
            "(bsdtar, unar, 7z или unrar), не найденный в PATH."
        )

    backend, exe_path = chosen
    _prevalidate_rar_entries(
        cbr_path,
        backend,
        exe_path,
        max_entries=max_entries,
        max_entry_bytes=max_entry_bytes,
        max_total_bytes=max_total_bytes,
        timeout=timeout,
        cancel_event=cancel_event,
    )

    os.makedirs(dest_dir, exist_ok=True)
    abs_cbr = os.path.abspath(cbr_path)
    abs_dest = os.path.abspath(dest_dir)

    if backend == "bsdtar":
        cmd = [exe_path, "-xf", abs_cbr, "-C", abs_dest]
    elif backend == "unar":
        cmd = [exe_path, "-quiet", "-no-directory", "-force-overwrite", "-output-directory", abs_dest, abs_cbr]
    elif backend == "7z":
        cmd = [exe_path, "x", "-y", "-bd", f"-o{abs_dest}", abs_cbr]
    elif backend == "unrar":
        cmd = [exe_path, "x", "-y", "-o+", "-idq", abs_cbr, abs_dest + os.sep]
    else:
        raise ValueError(f"Неизвестный распаковщик CBR: {backend}")

    try:
        proc = _run_subprocess_cancellable(
            cmd,
            cancel_event=cancel_event,
            timeout=max(10, int(timeout)),
        )
    except subprocess.TimeoutExpired as exc:
        raise TimeoutError(f"Превышен таймаут распаковки .cbr ({timeout} с).") from exc

    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or f"exit code {proc.returncode}").strip()
        raise RuntimeError(f"Ошибка распаковки .cbr ({backend}): {err}")

    return _scan_and_validate_extracted_tree(
        abs_dest,
        max_entries=max_entries,
        max_entry_bytes=max_entry_bytes,
        max_total_bytes=max_total_bytes,
    )


def resolve_cbz_output_path(cbr_path: str, *, output_dir: str | None = None, overwrite: bool = False) -> str:
    """Подбирает путь выходного ``.cbz`` файла рядом с исходным ``.cbr`` (или в ``output_dir``)."""
    abs_src = os.path.abspath(cbr_path)
    parent = os.path.abspath(output_dir) if output_dir else (os.path.dirname(abs_src) or ".")
    stem, _ext = os.path.splitext(os.path.basename(abs_src))
    base_stem = stem or "comic"
    cand = os.path.join(parent, f"{base_stem}.cbz")
    if overwrite or not os.path.exists(cand):
        return cand
    for idx in range(1, 1000):
        numbered = os.path.join(parent, f"{base_stem} ({idx}).cbz")
        if not os.path.exists(numbered):
            return numbered
    raise RuntimeError(f"Не удалось подобрать свободное имя для {base_stem}.cbz")


def _natural_sort_key(text: str) -> list[object]:
    parts = re.split(r"(\d+)", str(text or "").lower())
    out: list[object] = []
    for p in parts:
        if p.isdigit():
            out.append((0, int(p)))
        else:
            out.append((1, p))
    return out


def convert_cbr_to_cbz(
    cbr_path: str,
    output_cbz_path: str | None = None,
    *,
    output_dir: str | None = None,
    overwrite: bool = False,
    max_entries: int = MAX_CBR_ENTRIES,
    max_entry_bytes: int = MAX_CBR_ENTRY_BYTES,
    max_total_bytes: int = MAX_CBR_TOTAL_BYTES,
    timeout: int = DEFAULT_EXTRACT_TIMEOUT_SEC,
    extractor: tuple[str, str] | None = None,
    cancel_event=None,
) -> str:
    """Атомарно перепаковывает ``.cbr`` в чистый ``.cbz`` (изображения + ``ComicInfo.xml``) с проверкой целостности."""
    target_cbz = (
        os.path.abspath(output_cbz_path)
        if output_cbz_path
        else resolve_cbz_output_path(cbr_path, output_dir=output_dir, overwrite=overwrite)
    )
    target_dir = os.path.dirname(target_cbz) or "."
    os.makedirs(target_dir, exist_ok=True)

    extract_tmp_dir = tempfile.mkdtemp(prefix="fbc_cbr_unpack_")
    fd, tmp_cbz = tempfile.mkstemp(prefix=".fbc_cbr2cbz_", suffix=".cbz", dir=target_dir)
    os.close(fd)
    try:
        rel_files = extract_cbr_to_dir(
            cbr_path,
            extract_tmp_dir,
            max_entries=max_entries,
            max_entry_bytes=max_entry_bytes,
            max_total_bytes=max_total_bytes,
            timeout=timeout,
            extractor=extractor,
            cancel_event=cancel_event,
        )

        image_files: list[str] = []
        comic_info_rel = ""
        for rel in rel_files:
            if _is_junk_comic_entry(rel):
                continue
            low = rel.lower()
            if os.path.basename(low) == "comicinfo.xml" and not comic_info_rel:
                comic_info_rel = rel
                continue
            if low.endswith(_COMIC_IMAGE_EXTS):
                image_files.append(rel)

        image_files.sort(key=_natural_sort_key)
        if not image_files:
            raise ValueError(f"В архиве {os.path.basename(cbr_path)} не найдено ни одной страницы-изображения.")

        with zipfile.ZipFile(tmp_cbz, "w") as zout:
            if comic_info_rel:
                ci_abs = os.path.join(extract_tmp_dir, *comic_info_rel.split("/"))
                zout.write(ci_abs, arcname="ComicInfo.xml", compress_type=zipfile.ZIP_DEFLATED)
            for rel in image_files:
                img_abs = os.path.join(extract_tmp_dir, *rel.split("/"))
                zout.write(img_abs, arcname=rel, compress_type=zipfile.ZIP_STORED)

        with zipfile.ZipFile(tmp_cbz, "r") as zchk:
            bad_member = zchk.testzip()
            if bad_member is not None:
                raise RuntimeError(f"Ошибка проверки целостности CBZ ({bad_member}).")

        atomic_replace(tmp_cbz, target_cbz)
        logger.info("Конвертация CBR -> CBZ завершена: %s -> %s (%d стр.)", cbr_path, target_cbz, len(image_files))
        return target_cbz
    except Exception:
        if os.path.exists(tmp_cbz):
            try:
                os.remove(tmp_cbz)
            except OSError:
                pass
        raise
    finally:
        shutil.rmtree(extract_tmp_dir, ignore_errors=True)
