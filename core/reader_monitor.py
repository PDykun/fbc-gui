"""Пассивный событийный мониторинг подключения ридеров (MTP и USB) и единое чтение USB-папок.

- macOS: подписка на события USB ядра через IOKit (``IOServiceAddMatchingNotification`` + ``CFRunLoop``)
  и ``QFileSystemWatcher`` на ``/Volumes`` — ~0% CPU в простое, не захватывает MTP-интерфейс.
- Windows: периодический пассивный опрос ``IPortableDeviceManager`` и смонтированных томов.
"""

from __future__ import annotations

import ctypes
import inspect
import ipaddress
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass

try:
    from PyQt6.QtCore import QFileSystemWatcher, QObject, QTimer, pyqtSignal
    _HAS_PYQT6 = True
except ImportError:
    _HAS_PYQT6 = False
    QFileSystemWatcher = None  # type: ignore[assignment]
    QTimer = None  # type: ignore[assignment]

    class QObject:  # type: ignore[no-redef]
        def __init__(self, *args, **kwargs):
            pass

    def pyqtSignal(*_args, **_kwargs):  # type: ignore[no-redef]
        return None

from core.device_sync import detect_mounted_readers
from core.logger import get_logger
from core.mtp import (
    MTP_DEFAULT_BOOK_EXTENSIONS,
    MTP_SIDECAR_DIR_EXTENSIONS,
    MTP_SIDECAR_FILE_EXTENSIONS,
    MtpBookItem,
    MtpCancelledError,
    MtpDeviceBusyError,
    MtpDeviceInfo,
    MtpEntry,
    MtpStorageInfo,
    _entry_extension,
    _entry_stem_key,
    list_mtp_devices,
    normalize_book_match_key,
)

logger = get_logger("reader_monitor")

# Известные USB Vendor ID производителей электронных ридеров (MTP / USB Mass Storage / reMarkable)
_AMAZON_VID = 0x1949
_READER_NAME_TOKENS = ("kindle", "kobo", "pocketbook", "boox", "onyx", "tolino")


def classify_reader_family(
    name: str,
    kind: str = "",
    vendor_name: str = "",
    vendor_id: int = 0,
) -> str:
    """Определяет нормализованное семейство ридера (kindle/remarkable/kobo/pocketbook/onyx_boox/tolino/unknown)."""
    k = str(kind or "").strip().lower()
    combined = f"{vendor_name} {name}".lower()
    if k == "remarkable" or "remarkable" in combined:
        return "remarkable"
    if (
        any(tok in combined for tok in ("kindle", "scribe", "paperwhite"))
        or vendor_id == _AMAZON_VID
        or "amazon" in str(vendor_name or "").lower()
    ):
        return "kindle"
    if "kobo" in combined:
        return "kobo"
    if "pocketbook" in combined:
        return "pocketbook"
    if "boox" in combined or "onyx" in combined:
        return "onyx_boox"
    if "tolino" in combined:
        return "tolino"
    return "unknown"


@dataclass(frozen=True)
class ReaderConnectionInfo:
    """Описание подключённого физического ридера (MTP, смонтированный USB-том или reMarkable)."""

    kind: str  # "mtp" | "folder" | "remarkable"
    name: str
    device_id: str
    path: str = ""
    vendor_id: int = 0
    product_id: int = 0
    device_family: str = ""

    def __post_init__(self) -> None:
        if not self.device_family:
            fam = classify_reader_family(self.name, kind=self.kind, vendor_id=self.vendor_id)
            object.__setattr__(self, "device_family", fam)

    @property
    def identity_key(self) -> tuple[str, str]:
        return (self.kind, self.device_id or self.path)


def _is_remarkable_usb_device(vendor_name: str, product_name: str) -> bool:
    combined = f"{vendor_name} {product_name}".lower()
    return "remarkable" in combined


def _is_reader_usb_device(vendor_name: str, product_name: str, vendor_id: int) -> bool:
    combined = f"{vendor_name} {product_name}".lower()
    # reMarkable использует USB-сеть (10.11.99.1 USB Web / SSH), а не MTP или USB-флешку
    if "remarkable" in combined:
        return False
    if any(tok in combined for tok in _READER_NAME_TOKENS):
        return True
    if vendor_id == _AMAZON_VID and product_name:
        return "kindle" in combined or "scribe" in combined or "paperwhite" in combined
    return False


def _detect_macos_usb_readers_via_ioreg() -> list[ReaderConnectionInfo]:
    """Пассивно читает USB-реестр macOS через ioreg (не открывает USB-интерфейс и не мешает MTP)."""
    try:
        res = subprocess.run(
            ["/usr/sbin/ioreg", "-p", "IOUSB", "-l", "-w", "0"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=3,
        )
        if res.returncode != 0 or not res.stdout:
            return []
    except Exception as e:
        logger.debug("ioreg недоступен для пассивного поиска USB-ридеров: %s", e)
        return []

    found: list[ReaderConnectionInfo] = []
    seen = set()
    # Разбиваем вывод на блоки узлов IOUSBHostDevice / IOUSBDevice
    blocks = re.split(r"\n(?=\s*[|+ ]*\+-o\s+)", res.stdout)
    for block in blocks:
        if "IOUSBHostDevice" not in block and "IOUSBDevice" not in block:
            continue
        m_prod = re.search(r'"USB Product Name"\s*=\s*"([^"]+)"', block)
        m_vend = re.search(r'"USB Vendor Name"\s*=\s*"([^"]+)"', block)
        m_vid = re.search(r'"idVendor"\s*=\s*(\d+)', block)
        m_pid = re.search(r'"idProduct"\s*=\s*(\d+)', block)
        m_ser = re.search(r'"kUSBSerialNumberString"\s*=\s*"([^"]+)"', block)

        prod = m_prod.group(1).strip() if m_prod else ""
        vend = m_vend.group(1).strip() if m_vend else ""
        vid = int(m_vid.group(1)) if m_vid else 0
        pid = int(m_pid.group(1)) if m_pid else 0
        ser = m_ser.group(1).strip() if m_ser else ""

        if _is_remarkable_usb_device(vend, prod):
            kind = "remarkable"
        elif _is_reader_usb_device(vend, prod, vid):
            kind = "mtp"
        else:
            continue
        dev_id = f"usb:{vid:04x}:{pid:04x}:{ser or prod}"
        if dev_id in seen:
            continue
        seen.add(dev_id)
        name = prod or f"{vend} Reader".strip() or "E-Reader"
        found.append(
            ReaderConnectionInfo(
                kind=kind,
                name=name,
                device_id=dev_id,
                vendor_id=vid,
                product_id=pid,
                device_family=classify_reader_family(name, kind=kind, vendor_name=vend, vendor_id=vid),
            )
        )
    return found


def _is_private_ipv4_host(host: str) -> bool:
    clean = str(host or "").strip()
    if not clean:
        return False
    try:
        addr = ipaddress.ip_address(clean)
    except ValueError:
        return False
    return addr.version == 4 and (addr.is_private or addr.is_link_local)


def _detect_windows_remarkable_usb(
    host: str = "10.11.99.1",
    timeout: float = 0.35,
) -> ReaderConnectionInfo | None:
    """Пассивно проверяет доступность USB-веб-интерфейса reMarkable (по умолчанию 10.11.99.1:80) на Windows."""
    clean_host = str(host or "10.11.99.1").strip() or "10.11.99.1"
    if not _is_private_ipv4_host(clean_host):
        return None
    try:
        with socket.create_connection((clean_host, 80), timeout=timeout):
            pass
    except OSError:
        return None
    return ReaderConnectionInfo(
        kind="remarkable",
        name=f"reMarkable ({clean_host})",
        device_id=f"remarkable:{clean_host}",
        path=clean_host,
        device_family="remarkable",
    )


def detect_connected_readers_passive(
    platform_name: str | None = None,
    cancel_event: threading.Event | None = None,
    remarkable_host: str = "10.11.99.1",
) -> list[ReaderConnectionInfo]:
    """Пассивно определяет подключённые физические ридеры (USB-тома, MTP и reMarkable) без захвата MTP-сессии."""
    if cancel_event is not None and cancel_event.is_set():
        return []
    plat = (platform_name or sys.platform).lower()
    results: list[ReaderConnectionInfo] = []

    # 1. Смонтированные физические USB-ридеры (исключая облачные папки Dropbox/Google Drive)
    mounted = detect_mounted_readers(platform_name=plat)
    mounted_kinds = set()
    for item in mounted:
        kind = str(item.get("kind") or "")
        if kind == "kobo_cloud":
            continue
        mounted_kinds.add(kind)
        path = str(item.get("path") or "")
        if path and os.path.isdir(path):
            item_name = str(item.get("name") or os.path.basename(path))
            fam = kind if kind in ("kindle", "kobo", "pocketbook", "onyx_boox", "tolino", "remarkable") else classify_reader_family(item_name)
            results.append(
                ReaderConnectionInfo(
                    kind="folder",
                    name=item_name,
                    device_id=path,
                    path=path,
                    device_family=fam,
                )
            )

    if cancel_event is not None and cancel_event.is_set():
        return []

    # 2. MTP-ридеры (без открытия сессии) и reMarkable USB
    if plat == "darwin":
        for usb_dev in _detect_macos_usb_readers_via_ioreg():
            # Если устройство уже смонтировано как USB-флешка (старый Kindle / Kobo / PocketBook),
            # не дублируем его как MTP.
            low_name = usb_dev.name.lower()
            if "kindle" in low_name and "kindle" in mounted_kinds:
                continue
            if "kobo" in low_name and "kobo" in mounted_kinds:
                continue
            if "pocketbook" in low_name and "pocketbook" in mounted_kinds:
                continue
            if ("boox" in low_name or "onyx" in low_name) and "onyx_boox" in mounted_kinds:
                continue
            results.append(usb_dev)
    elif plat.startswith("win"):
        try:
            for mtp_dev in list_mtp_devices(lock_timeout=0.5):
                low_name = mtp_dev.display_name.lower()
                low_mfr = mtp_dev.manufacturer.lower()
                if "remarkable" in low_name or "remarkable" in low_mfr:
                    continue
                if any(tok in low_name for tok in _READER_NAME_TOKENS) or "amazon" in low_mfr:
                    results.append(
                        ReaderConnectionInfo(
                            kind="mtp",
                            name=mtp_dev.display_name,
                            device_id=mtp_dev.device_id,
                            device_family=classify_reader_family(
                                mtp_dev.display_name,
                                kind="mtp",
                                vendor_name=mtp_dev.manufacturer,
                            ),
                        )
                    )
        except MtpDeviceBusyError:
            raise
        except Exception as e:
            logger.debug("Пассивная проверка WPD-устройств пропущена: %s", e)
        if cancel_event is None or not cancel_event.is_set():
            rm_dev = _detect_windows_remarkable_usb(remarkable_host)
            if rm_dev is not None:
                results.append(rm_dev)

    return results


# =============================================================================
# Унифицированное чтение/удаление книг для смонтированных USB-ридеров
# =============================================================================

def inspect_mounted_folder_catalog(
    reader: ReaderConnectionInfo,
    extensions: Iterable[str] = MTP_DEFAULT_BOOK_EXTENSIONS,
    cancel_event: threading.Event | None = None,
) -> tuple[MtpDeviceInfo, list[MtpBookItem], list[MtpEntry]]:
    """Читает объём памяти, список книг и список папок (включая пустые) смонтированного USB-ридера."""
    root_dir = os.path.abspath(reader.path)
    total_cap = free_sp = 0
    try:
        usage = shutil.disk_usage(root_dir)
        total_cap = int(usage.total)
        free_sp = int(usage.free)
    except OSError:
        pass

    dev_info = MtpDeviceInfo(
        device_id=reader.device_id,
        friendly_name=reader.name,
        storages=(
            MtpStorageInfo(
                storage_id=root_dir,
                description=os.path.basename(root_dir) or root_dir,
                max_capacity=total_cap,
                free_space=free_sp,
            ),
        ),
    )

    book_exts = tuple(
        (e if e.startswith(".") else "." + e).lower()
        for e in (extensions or MTP_DEFAULT_BOOK_EXTENSIONS)
        if e
    )
    all_entries: list[MtpEntry] = []
    folder_entries: list[MtpEntry] = []

    if cancel_event is not None and cancel_event.is_set():
        raise MtpCancelledError("Операция сканирования отменена.")

    for cur_root, dirs, files in os.walk(root_dir):
        if cancel_event is not None and cancel_event.is_set():
            raise MtpCancelledError("Операция сканирования отменена.")
        rel_dir = os.path.relpath(cur_root, root_dir)
        rel_prefix = "" if rel_dir == "." else rel_dir.replace("\\", "/")

        kept_dirs = []
        for dname in sorted(dirs):
            if dname.startswith("."):
                continue
            ext = _entry_extension(dname, True)
            full_p = os.path.join(cur_root, dname)
            rel_p = f"{rel_prefix}/{dname}" if rel_prefix else dname
            if ext in MTP_SIDECAR_DIR_EXTENSIONS:
                all_entries.append(
                    MtpEntry(
                        object_id=full_p,
                        parent_id=cur_root,
                        storage_id=root_dir,
                        name=dname,
                        path=rel_p,
                        is_dir=True,
                        size=0,
                        modified_ts=None,
                        extension=ext,
                    )
                )
            else:
                kept_dirs.append(dname)
                try:
                    dmtime = int(os.stat(full_p).st_mtime)
                except OSError:
                    dmtime = None
                folder_entries.append(
                    MtpEntry(
                        object_id=full_p,
                        parent_id=cur_root,
                        storage_id=root_dir,
                        name=dname,
                        path=rel_p,
                        is_dir=True,
                        size=0,
                        modified_ts=dmtime,
                        extension="",
                    )
                )
        dirs[:] = kept_dirs

        for fname in sorted(files):
            if fname.startswith("."):
                continue
            ext = _entry_extension(fname, False)
            if ext not in book_exts and ext not in MTP_SIDECAR_FILE_EXTENSIONS:
                continue
            full_p = os.path.join(cur_root, fname)
            rel_p = f"{rel_prefix}/{fname}" if rel_prefix else fname
            try:
                st = os.stat(full_p)
                fsize = int(st.st_size)
                mtime = int(st.st_mtime)
            except OSError:
                fsize = 0
                mtime = None
            all_entries.append(
                MtpEntry(
                    object_id=full_p,
                    parent_id=cur_root,
                    storage_id=root_dir,
                    name=fname,
                    path=rel_p,
                    is_dir=False,
                    size=fsize,
                    modified_ts=mtime,
                    extension=ext,
                )
            )

    sidecars_by_dir_stem: dict[tuple[str, str], list[MtpEntry]] = {}
    book_entries: list[MtpEntry] = []
    book_counts_by_dir_stem: dict[tuple[str, str], int] = {}
    for entry in all_entries:
        parent_dir = os.path.dirname(entry.path).lower()
        key = (parent_dir, _entry_stem_key(entry))
        if entry.is_dir:
            sidecars_by_dir_stem.setdefault(key, []).append(entry)
        elif entry.extension in book_exts:
            book_entries.append(entry)
            book_counts_by_dir_stem[key] = book_counts_by_dir_stem.get(key, 0) + 1
        elif entry.extension in MTP_SIDECAR_FILE_EXTENSIONS:
            sidecars_by_dir_stem.setdefault(key, []).append(entry)

    books = []
    for e in book_entries:
        key = (os.path.dirname(e.path).lower(), _entry_stem_key(e))
        # Не привязываем общий sidecar (.sdr/.apnx), если в папке несколько форматов с тем же именем
        sidecars = tuple(sidecars_by_dir_stem.get(key, ())) if book_counts_by_dir_stem.get(key, 0) == 1 else ()
        books.append(
            MtpBookItem(
                entry=e,
                sidecars=sidecars,
                match_key=normalize_book_match_key(e.name),
            )
        )
    books.sort(key=lambda b: b.entry.path.lower())
    folder_entries.sort(key=lambda f: f.path.lower())
    return dev_info, books, folder_entries


def inspect_mounted_folder_reader(
    reader: ReaderConnectionInfo,
    extensions: Iterable[str] = MTP_DEFAULT_BOOK_EXTENSIONS,
    cancel_event: threading.Event | None = None,
) -> tuple[MtpDeviceInfo, list[MtpBookItem]]:
    """Читает объём памяти и список книг из смонтированной папки USB-ридера в формате MtpBookItem."""
    dev_info, books, _ = inspect_mounted_folder_catalog(
        reader,
        extensions=extensions,
        cancel_event=cancel_event,
    )
    return dev_info, books


def delete_mounted_folder_book(book: MtpBookItem, include_sidecars: bool = True) -> list[str]:
    """Удаляет книгу и (опционально) связанные sidecar-файлы/папки со смонтированного USB-ридера."""
    deleted: list[str] = []
    if os.path.isfile(book.entry.object_id):
        os.remove(book.entry.object_id)
        deleted.append(book.entry.object_id)
    if include_sidecars:
        for sc in book.sidecars:
            try:
                if sc.is_dir and os.path.isdir(sc.object_id):
                    shutil.rmtree(sc.object_id)
                    deleted.append(sc.object_id)
                elif not sc.is_dir and os.path.isfile(sc.object_id):
                    os.remove(sc.object_id)
                    deleted.append(sc.object_id)
            except OSError as e:
                logger.warning("Не удалось удалить sidecar '%s': %s", sc.path, e)
    return deleted


def _validate_folder_segment(name: str) -> str:
    clean = str(name or "").strip()
    if not clean or clean in (".", "..") or "/" in clean or "\\" in clean:
        raise ValueError(f"Некорректное имя папки: {name!r}")
    return clean


def _resolve_mounted_subpath(reader: ReaderConnectionInfo, rel_path: str) -> tuple[str, str]:
    root_abs = os.path.abspath(str(reader.path or ""))
    if not root_abs or not os.path.isdir(root_abs):
        raise FileNotFoundError(f"Папка ридера недоступна: {reader.path!r}")
    norm_rel = str(rel_path or "").replace("\\", "/").strip("/")
    parts = [p for p in norm_rel.split("/") if p and p != "."]
    if any(p == ".." for p in parts):
        raise ValueError(f"Недопустимый относительный путь: {rel_path!r}")
    target_abs = os.path.abspath(os.path.join(root_abs, *parts)) if parts else root_abs
    if os.path.commonpath([root_abs, target_abs]) != root_abs:
        raise ValueError(f"Путь выходит за пределы каталога ридера: {rel_path!r}")
    return root_abs, target_abs


def create_mounted_folder(reader: ReaderConnectionInfo, parent_rel_path: str, name: str) -> str:
    """Создаёт папку внутри смонтированного USB-ридера и возвращает её абсолютный путь."""
    clean_name = _validate_folder_segment(name)
    _, parent_abs = _resolve_mounted_subpath(reader, parent_rel_path)
    if not os.path.isdir(parent_abs):
        raise FileNotFoundError(f"Родительская папка не найдена: {parent_rel_path or '/'}")
    new_abs = os.path.join(parent_abs, clean_name)
    if os.path.exists(new_abs):
        raise FileExistsError(f"Папка или файл «{clean_name}» уже существует.")
    os.makedirs(new_abs, exist_ok=False)
    return new_abs


def rename_mounted_folder(reader: ReaderConnectionInfo, folder_rel_path: str, new_name: str) -> str:
    """Переименовывает папку на смонтированном USB-ридере и возвращает новый абсолютный путь."""
    clean_name = _validate_folder_segment(new_name)
    root_abs, folder_abs = _resolve_mounted_subpath(reader, folder_rel_path)
    if folder_abs == root_abs or not os.path.isdir(folder_abs):
        raise ValueError("Невозможно переименовать корневую или отсутствующую папку.")
    new_abs = os.path.join(os.path.dirname(folder_abs), clean_name)
    if os.path.abspath(new_abs) == os.path.abspath(folder_abs):
        return folder_abs
    if os.path.exists(new_abs):
        raise FileExistsError(f"Папка или файл «{clean_name}» уже существует.")
    os.rename(folder_abs, new_abs)
    return new_abs


def delete_mounted_folder(reader: ReaderConnectionInfo, folder_rel_path: str, *, recursive: bool = False) -> None:
    """Удаляет папку на смонтированном USB-ридере (пустую или рекурсивно)."""
    root_abs, folder_abs = _resolve_mounted_subpath(reader, folder_rel_path)
    if folder_abs == root_abs or not os.path.isdir(folder_abs):
        raise ValueError("Невозможно удалить корневую или отсутствующую папку.")
    if recursive:
        shutil.rmtree(folder_abs)
    else:
        os.rmdir(folder_abs)


def move_mounted_folder(
    reader: ReaderConnectionInfo,
    src_rel_path: str,
    dst_parent_rel_path: str,
) -> str:
    """Перемещает папку в другую папку (или корень) смонтированного USB-ридера."""
    root_abs, src_abs = _resolve_mounted_subpath(reader, src_rel_path)
    if src_abs == root_abs or not os.path.isdir(src_abs):
        raise ValueError("Невозможно переместить корневую или отсутствующую папку.")
    _, dst_parent_abs = _resolve_mounted_subpath(reader, dst_parent_rel_path)
    if not os.path.isdir(dst_parent_abs):
        raise FileNotFoundError(f"Целевая папка не найдена: {dst_parent_rel_path or '/'}")
    if dst_parent_abs == src_abs or os.path.commonpath([src_abs, dst_parent_abs]) == src_abs:
        raise ValueError("Невозможно переместить папку внутрь самой себя или её подпапки.")
    dst_abs = os.path.abspath(os.path.join(dst_parent_abs, os.path.basename(src_abs)))
    if dst_abs == src_abs:
        return src_abs
    if os.path.exists(dst_abs):
        raise FileExistsError(f"Папка или файл «{os.path.basename(src_abs)}» уже существует в целевой папке.")
    shutil.move(src_abs, dst_abs)
    return dst_abs


def upload_mounted_folder_books(
    reader: ReaderConnectionInfo,
    files: Iterable[str],
    target_rel_path: str = "",
    *,
    cancel_event: threading.Event | None = None,
) -> list[str]:
    """Копирует локальные файлы книг в указанную папку смонтированного USB-ридера."""
    _, dest_dir = _resolve_mounted_subpath(reader, target_rel_path)
    if not os.path.isdir(dest_dir):
        raise FileNotFoundError(f"Целевая папка не найдена: {target_rel_path or '/'}")
    copied: list[str] = []
    for raw_fp in files:
        if cancel_event is not None and cancel_event.is_set():
            raise MtpCancelledError("Операция загрузки отменена.")
        src_abs = os.path.abspath(str(raw_fp or ""))
        if not src_abs or not os.path.isfile(src_abs):
            raise FileNotFoundError(f"Файл не найден: {raw_fp}")
        dst_abs = os.path.abspath(os.path.join(dest_dir, os.path.basename(src_abs)))
        shutil.copy2(src_abs, dst_abs)
        copied.append(dst_abs)
    return copied


def move_mounted_folder_book(
    reader: ReaderConnectionInfo,
    book: MtpBookItem,
    target_rel_path: str,
) -> str:
    """Перемещает книгу и её sidecar-файлы/папки в указанную папку смонтированного USB-ридера."""
    root_abs, dest_dir = _resolve_mounted_subpath(reader, target_rel_path)
    if not os.path.isdir(dest_dir):
        raise FileNotFoundError(f"Целевая папка не найдена: {target_rel_path or '/'}")
    src_abs = os.path.abspath(str(book.entry.object_id or ""))
    if not src_abs or not os.path.isfile(src_abs):
        raise FileNotFoundError(f"Файл книги не найден: {book.entry.name}")
    if os.path.commonpath([root_abs, src_abs]) != root_abs:
        raise ValueError("Файл книги находится за пределами каталога ридера.")

    dst_abs = os.path.abspath(os.path.join(dest_dir, os.path.basename(src_abs)))
    if dst_abs == src_abs:
        return src_abs
    if os.path.exists(dst_abs):
        raise FileExistsError(f"Файл «{os.path.basename(src_abs)}» уже существует в целевой папке.")

    shutil.move(src_abs, dst_abs)
    for sc in book.sidecars:
        sc_src = os.path.abspath(str(sc.object_id or ""))
        if not sc_src or not os.path.exists(sc_src):
            continue
        if os.path.commonpath([root_abs, sc_src]) != root_abs:
            continue
        sc_dst = os.path.abspath(os.path.join(dest_dir, os.path.basename(sc_src)))
        if sc_dst == sc_src or os.path.exists(sc_dst):
            continue
        try:
            shutil.move(sc_src, sc_dst)
        except OSError as e:
            logger.warning("Не удалось переместить sidecar '%s': %s", sc.path, e)
    return dst_abs


def rename_mounted_folder_book(
    reader: ReaderConnectionInfo,
    book: MtpBookItem,
    new_name: str,
) -> str:
    """Переименовывает книгу (с сохранением расширения и обновлением sidecar-файлов) на USB-ридере."""
    clean_name = _validate_folder_segment(new_name)
    root_abs, _ = _resolve_mounted_subpath(reader, "")
    src_abs = os.path.abspath(str(book.entry.object_id or ""))
    if not src_abs or not os.path.isfile(src_abs):
        raise FileNotFoundError(f"Файл книги не найден: {book.entry.name}")
    if os.path.commonpath([root_abs, src_abs]) != root_abs:
        raise ValueError("Файл книги находится за пределами каталога ридера.")

    old_basename = os.path.basename(src_abs)
    old_ext = book.entry.extension or os.path.splitext(old_basename)[1]
    if old_ext and not clean_name.lower().endswith(old_ext.lower()):
        clean_name = f"{clean_name}{old_ext}"

    dst_abs = os.path.abspath(os.path.join(os.path.dirname(src_abs), clean_name))
    if dst_abs == src_abs:
        return src_abs
    if os.path.exists(dst_abs):
        raise FileExistsError(f"Файл «{clean_name}» уже существует.")

    old_stem = old_basename[: -len(old_ext)] if old_ext and old_basename.lower().endswith(old_ext.lower()) else os.path.splitext(old_basename)[0]
    new_stem = clean_name[: -len(old_ext)] if old_ext and clean_name.lower().endswith(old_ext.lower()) else os.path.splitext(clean_name)[0]

    os.rename(src_abs, dst_abs)
    for sc in book.sidecars:
        sc_src = os.path.abspath(str(sc.object_id or ""))
        if not sc_src or not os.path.exists(sc_src):
            continue
        if os.path.commonpath([root_abs, sc_src]) != root_abs:
            continue
        sc_base = os.path.basename(sc_src)
        sc_ext = sc.extension or os.path.splitext(sc_base)[1]
        if sc_ext and sc_base.lower() == f"{old_stem}{sc_ext}".lower():
            sc_dst = os.path.abspath(os.path.join(os.path.dirname(sc_src), f"{new_stem}{sc_ext}"))
            if sc_dst != sc_src and not os.path.exists(sc_dst):
                try:
                    os.rename(sc_src, sc_dst)
                except OSError as e:
                    logger.warning("Не удалось переименовать sidecar '%s': %s", sc.path, e)
    return dst_abs


# =============================================================================
# macOS IOKit USB-уведомления (0% CPU в простое)
# =============================================================================

class _MacOsUsbWatcher:
    """Фоновый поток с CFRunLoop + IOKit IOServiceAddMatchingNotification для событий USB на macOS."""

    def __init__(self, on_usb_change: Callable[[], None]):
        self._on_usb_change = on_usb_change
        self._thread: threading.Thread | None = None
        self._runloop_lock = threading.Lock()
        self._runloop_ref = None
        self._stop_event = threading.Event()
        self._cf = None
        self._cb_refs = []

    def start(self) -> bool:
        if sys.platform != "darwin":
            return False
        if self._thread is not None and self._thread.is_alive():
            return True
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run, name="MacOsUsbWatcher", daemon=True)
        self._thread.start()
        return True

    def stop(self) -> None:
        self._stop_event.set()
        cf = None
        rl = None
        with self._runloop_lock:
            if self._cf is not None and self._runloop_ref is not None:
                cf = self._cf
                rl = self._runloop_ref
                try:
                    cf.CFRetain(rl)
                except Exception:
                    rl = None
        if cf is not None and rl is not None:
            try:
                cf.CFRunLoopStop(rl)
            except Exception:
                pass
            finally:
                try:
                    cf.CFRelease(rl)
                except Exception:
                    pass
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.5)
        self._thread = None

    def _run(self) -> None:
        try:
            iokit = ctypes.CDLL("/System/Library/Frameworks/IOKit.framework/IOKit")
            cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        except OSError as e:
            logger.debug("IOKit/CoreFoundation недоступны для USB-мониторинга: %s", e)
            return

        cf.CFRunLoopGetCurrent.restype = ctypes.c_void_p
        cf.CFRunLoopAddSource.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
        cf.CFRunLoopRunInMode.argtypes = [ctypes.c_void_p, ctypes.c_double, ctypes.c_bool]
        cf.CFRunLoopRunInMode.restype = ctypes.c_int32
        cf.CFRunLoopStop.argtypes = [ctypes.c_void_p]
        cf.CFRetain.argtypes = [ctypes.c_void_p]
        cf.CFRetain.restype = ctypes.c_void_p
        cf.CFRelease.argtypes = [ctypes.c_void_p]

        iokit.IONotificationPortCreate.argtypes = [ctypes.c_uint32]
        iokit.IONotificationPortCreate.restype = ctypes.c_void_p
        iokit.IONotificationPortGetRunLoopSource.argtypes = [ctypes.c_void_p]
        iokit.IONotificationPortGetRunLoopSource.restype = ctypes.c_void_p
        iokit.IONotificationPortDestroy.argtypes = [ctypes.c_void_p]
        iokit.IOServiceMatching.argtypes = [ctypes.c_char_p]
        iokit.IOServiceMatching.restype = ctypes.c_void_p
        iokit.IOIteratorNext.argtypes = [ctypes.c_uint32]
        iokit.IOIteratorNext.restype = ctypes.c_uint32
        iokit.IOObjectRelease.argtypes = [ctypes.c_uint32]

        cb_type = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_uint32)
        iokit.IOServiceAddMatchingNotification.argtypes = [
            ctypes.c_void_p,
            ctypes.c_char_p,
            ctypes.c_void_p,
            cb_type,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_uint32),
        ]
        iokit.IOServiceAddMatchingNotification.restype = ctypes.c_int

        runloop = cf.CFRunLoopGetCurrent()
        with self._runloop_lock:
            if self._stop_event.is_set() or not runloop:
                return
            cf.CFRetain(runloop)
            self._cf = cf
            self._runloop_ref = runloop

        notify_port = None
        iterators: list[int] = []
        try:
            notify_port = iokit.IONotificationPortCreate(0)
            if not notify_port:
                return

            source = iokit.IONotificationPortGetRunLoopSource(notify_port)
            mode_sym = ctypes.c_void_p.in_dll(cf, "kCFRunLoopDefaultMode")
            cf.CFRunLoopAddSource(runloop, source, mode_sym)

            def _drain(iterator_val: int) -> int:
                cnt = 0
                while True:
                    obj = iokit.IOIteratorNext(iterator_val)
                    if not obj:
                        break
                    cnt += 1
                    iokit.IOObjectRelease(obj)
                return cnt

            def _on_event(_refcon, iterator_val):
                _drain(iterator_val)
                if not self._stop_event.is_set():
                    try:
                        self._on_usb_change()
                    except Exception:
                        pass

            c_cb = cb_type(_on_event)
            self._cb_refs = [c_cb]

            for notif_type in (b"IOServiceFirstMatch", b"IOServiceTerminate"):
                matching = iokit.IOServiceMatching(b"IOUSBHostDevice")
                if not matching:
                    continue
                it_out = ctypes.c_uint32(0)
                kr = iokit.IOServiceAddMatchingNotification(
                    notify_port, notif_type, matching, c_cb, None, ctypes.byref(it_out)
                )
                if kr == 0 and it_out.value:
                    _drain(it_out.value)
                    iterators.append(it_out.value)

            # Используем CFRunLoopRunInMode с коротким таймаутом (0% CPU в простое), чтобы исключить гонку CFRunLoopStop до входа в цикл
            while not self._stop_event.is_set():
                cf.CFRunLoopRunInMode(mode_sym, 0.5, False)
        finally:
            for it_v in iterators:
                try:
                    iokit.IOObjectRelease(it_v)
                except Exception:
                    pass
            if notify_port:
                try:
                    iokit.IONotificationPortDestroy(notify_port)
                except Exception:
                    pass
            with self._runloop_lock:
                rl_to_release = self._runloop_ref
                self._runloop_ref = None
            if rl_to_release is not None:
                try:
                    cf.CFRelease(rl_to_release)
                except Exception:
                    pass


# =============================================================================
# Qt-монитор подключения ридеров
# =============================================================================

class ReaderDeviceMonitor(QObject):
    """Событийный монитор подключённых ридеров для MainWindow (0% CPU в простое)."""

    readers_changed = pyqtSignal(list)
    _scan_completed = pyqtSignal(object)
    _trigger_debounce = pyqtSignal()

    def __init__(
        self,
        parent: QObject | None = None,
        detector: Callable[[], list[ReaderConnectionInfo]] | None = None,
    ):
        if not _HAS_PYQT6:
            raise ImportError("ReaderDeviceMonitor требует установленный PyQt6.")
        super().__init__(parent)
        self._detector = detector or detect_connected_readers_passive
        self._current: list[ReaderConnectionInfo] = []
        self._scan_in_progress = False
        self._rescan_requested = False
        self._stopped = False
        self._scan_thread: threading.Thread | None = None
        self._scan_cancel_event = threading.Event()
        self._mac_usb_watcher: _MacOsUsbWatcher | None = None
        self._vol_watcher: QFileSystemWatcher | None = None
        self._win_poll_timer: QTimer | None = None

        self._debounce_timer = QTimer(self)
        self._debounce_timer.setSingleShot(True)
        self._debounce_timer.setInterval(350)
        self._debounce_timer.timeout.connect(self._start_background_scan)

        self._trigger_debounce.connect(self._schedule_debounced_scan)
        self._scan_completed.connect(self._on_scan_completed)

    @property
    def current_readers(self) -> list[ReaderConnectionInfo]:
        return list(self._current)

    def start(self, initial_scan: bool = True) -> None:
        self._stopped = False
        self._scan_cancel_event.clear()
        if sys.platform == "darwin":
            if os.path.isdir("/Volumes") and self._vol_watcher is None:
                self._vol_watcher = QFileSystemWatcher(["/Volumes"], self)
                self._vol_watcher.directoryChanged.connect(lambda _p: self._schedule_debounced_scan())
            if self._mac_usb_watcher is None:
                self._mac_usb_watcher = _MacOsUsbWatcher(self._on_external_usb_event)
                self._mac_usb_watcher.start()
        elif sys.platform == "win32":
            if self._win_poll_timer is None:
                self._win_poll_timer = QTimer(self)
                self._win_poll_timer.setInterval(5000)
                self._win_poll_timer.timeout.connect(self.refresh_now)
            if not self._win_poll_timer.isActive():
                self._win_poll_timer.start()
        if initial_scan:
            self.refresh_now()

    def stop(self) -> None:
        self._stopped = True
        self._scan_cancel_event.set()
        if self._debounce_timer.isActive():
            self._debounce_timer.stop()
        if self._win_poll_timer is not None and self._win_poll_timer.isActive():
            self._win_poll_timer.stop()
        if self._mac_usb_watcher is not None:
            self._mac_usb_watcher.stop()
            self._mac_usb_watcher = None
        if self._vol_watcher is not None:
            try:
                self._vol_watcher.deleteLater()
            except RuntimeError:
                pass
            self._vol_watcher = None
        scan_th = self._scan_thread
        if scan_th is not None and scan_th.is_alive() and scan_th is not threading.current_thread():
            scan_th.join(timeout=1.5)
        self._scan_thread = None
        self._scan_in_progress = False
        self._rescan_requested = False

    def _on_external_usb_event(self) -> None:
        if not self._stopped:
            logger.debug("Получено событие USB IOKit: запланировано пересканирование ридеров")
            self._trigger_debounce.emit()

    def _schedule_debounced_scan(self) -> None:
        if not self._stopped:
            self._debounce_timer.start()

    def refresh_now(self) -> None:
        if not self._stopped:
            self._start_background_scan()

    def _invoke_detector(self, cancel_ev: threading.Event):
        try:
            params = inspect.signature(self._detector).parameters
            if "cancel_event" in params or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
            ):
                return self._detector(cancel_event=cancel_ev)
        except (TypeError, ValueError):
            pass
        return self._detector()

    def _start_background_scan(self) -> None:
        if self._stopped:
            return
        if self._scan_in_progress:
            self._rescan_requested = True
            return
        self._scan_in_progress = True
        self._rescan_requested = False
        cancel_ev = self._scan_cancel_event
        cancel_ev.clear()

        def _worker():
            if self._stopped or cancel_ev.is_set():
                return
            try:
                found = list(self._invoke_detector(cancel_ev) or [])
            except MtpDeviceBusyError as e:
                logger.debug("Пассивное сканирование ридеров отложено: MTP занят (%s)", e)
                found = None
            except Exception as e:
                logger.debug("Ошибка фонового сканирования ридеров: %s", e)
                found = []
            if not self._stopped and not cancel_ev.is_set():
                try:
                    self._scan_completed.emit(found)
                except RuntimeError:
                    # Qt-объект ReaderDeviceMonitor уже уничтожен при выходе из приложения
                    pass

        th = threading.Thread(target=_worker, name="ReaderPassiveScan", daemon=True)
        self._scan_thread = th
        th.start()

    def _on_scan_completed(self, found: list | None) -> None:
        self._scan_in_progress = False
        if self._stopped:
            return
        if found is None:
            if self._rescan_requested:
                self._rescan_requested = False
                self._debounce_timer.start()
            return
        old_keys = [r.identity_key for r in self._current]
        new_keys = [r.identity_key for r in found]
        if old_keys != new_keys:
            self._current = list(found)
            logger.info(
                "Изменился список подключённых ридеров: %s",
                ", ".join(f"{r.name} [{r.kind}]" for r in self._current) if self._current else "нет",
            )
            self.readers_changed.emit(list(self._current))
        if self._rescan_requested:
            self._rescan_requested = False
            self._debounce_timer.start()
