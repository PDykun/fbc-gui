"""Кроссплатформенный модуль просмотра, загрузки и управления файлами на MTP-ридерах.

Реализует единый фасад ``MtpSession`` поверх:
- macOS: ``libmtp.dylib`` через ``ctypes`` (без внешних Python-зависимостей);
- Windows: Windows Portable Devices (WPD) COM API через чистый ``ctypes`` (x64 и ARM64).

Модуль не зависит от PyQt6, использует общий мьютекс ``DEVICE_SYNC_EXEC_LOCK`` из
``core.device_sync`` и поддерживает отмену операций через ``threading.Event``.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections import deque
from dataclasses import dataclass
import ctypes
import ctypes.util
import os
import sys
import threading
import unicodedata
from typing import Callable, Iterable

from core.device_sync import (
    BOOK_SIDECAR_EXTENSIONS,
    DEVICE_SYNC_EXEC_LOCK,
    EBOOK_SYNC_EXTENSIONS,
)
from core.logger import get_logger

logger = get_logger("mtp_browser")

# Расширения служебных папок/файлов, связанных с книгами на ридерах (Kindle .sdr, .apnx)
MTP_SIDECAR_DIR_EXTENSIONS = (".sdr",)
MTP_SIDECAR_FILE_EXTENSIONS = tuple(BOOK_SIDECAR_EXTENSIONS) + (".mbp", ".tan", ".pdr", ".ea", ".han")
MTP_DEFAULT_BOOK_EXTENSIONS = tuple(EBOOK_SYNC_EXTENSIONS)


# =============================================================================
# Исключения
# =============================================================================

class MtpError(RuntimeError):
    """Базовая ошибка операций MTP."""


class MtpUnavailableError(MtpError):
    """Бэкенд MTP недоступен в текущей ОС (например, не установлен libmtp на macOS)."""


class MtpNoDeviceError(MtpError):
    """К компьютеру не подключено ни одного MTP-устройства."""


class MtpDeviceBusyError(MtpError):
    """MTP-устройство занято другим процессом или активной синхронизацией."""


class MtpPathNotFoundError(MtpError):
    """Указанный путь или объект не найден на MTP-устройстве."""


class MtpCancelledError(MtpError):
    """Операция MTP была отменена пользователем."""


class MtpOperationError(MtpError):
    """Ошибка чтения, создания, скачивания или удаления объекта на MTP-устройстве."""


# =============================================================================
# Модели данных
# =============================================================================

@dataclass(frozen=True)
class MtpStorageInfo:
    """Информация о накопителе (storage) на MTP-устройстве."""

    storage_id: str
    description: str
    max_capacity: int = 0
    free_space: int = 0

    @property
    def used_space(self) -> int:
        if self.max_capacity <= 0:
            return 0
        return max(0, self.max_capacity - max(0, self.free_space))


@dataclass(frozen=True)
class MtpDeviceInfo:
    """Сведения о подключённом MTP-устройстве."""

    device_id: str
    manufacturer: str = ""
    model: str = ""
    serial: str = ""
    friendly_name: str = ""
    storages: tuple[MtpStorageInfo, ...] = ()

    @property
    def display_name(self) -> str:
        if self.friendly_name:
            return self.friendly_name
        parts = [p for p in (self.manufacturer, self.model) if p]
        return " ".join(parts) if parts else self.device_id

    @property
    def total_capacity(self) -> int:
        return sum(max(0, s.max_capacity) for s in self.storages)

    @property
    def total_free_space(self) -> int:
        return sum(max(0, s.free_space) for s in self.storages)


@dataclass(frozen=True)
class MtpEntry:
    """Файл или каталог на MTP-устройстве."""

    object_id: str
    parent_id: str
    storage_id: str
    name: str
    path: str
    is_dir: bool
    size: int = 0
    modified_ts: int | None = None
    extension: str = ""


@dataclass(frozen=True)
class MtpBookItem:
    """Книга на MTP-устройстве вместе со связанными служебными файлами/папками (.apnx, .sdr)."""

    entry: MtpEntry
    sidecars: tuple[MtpEntry, ...] = ()
    match_key: str = ""

    @property
    def total_size(self) -> int:
        return max(0, self.entry.size) + sum(max(0, s.size) for s in self.sidecars)


# =============================================================================
# Вспомогательные функции нормализации
# =============================================================================

def normalize_mtp_path(path: str) -> str:
    """Нормализует относительный путь на MTP-устройстве к POSIX-виду без ведущих/хвостовых слешей."""
    raw = str(path or "").replace("\\", "/").strip()
    parts = [p for p in raw.split("/") if p and p != "."]
    return "/".join(parts)


def normalize_book_match_key(filename: str) -> str:
    """Нормализует имя файла книги для сопоставления между macOS (NFD) и ридером (NFC)."""
    base = os.path.basename(str(filename or "").replace("\\", "/")).strip()
    nfc = unicodedata.normalize("NFC", base)
    low = nfc.lower()
    if low.endswith(".kepub.epub"):
        stem = low[: -len(".kepub.epub")]
    elif low.endswith(".fb2.zip"):
        stem = low[: -len(".fb2.zip")]
    else:
        stem, _ = os.path.splitext(low)
    return " ".join(stem.split())


def _normalize_extensions(extensions: Iterable[str] | None) -> tuple[str, ...] | None:
    if extensions is None:
        return None
    norm = []
    for ext in extensions:
        s = str(ext or "").strip().lower()
        if not s:
            continue
        if not s.startswith("."):
            s = "." + s
        norm.append(s)
    return tuple(dict.fromkeys(norm))


def _entry_extension(name: str, is_dir: bool) -> str:
    low = str(name or "").lower()
    if is_dir:
        for ext in MTP_SIDECAR_DIR_EXTENSIONS:
            if low.endswith(ext):
                return ext
        return ""
    if low.endswith(".kepub.epub"):
        return ".kepub.epub"
    _, ext = os.path.splitext(low)
    return ext


def _entry_stem_key(entry: MtpEntry) -> str:
    nfc = unicodedata.normalize("NFC", entry.name).lower()
    if entry.extension and nfc.endswith(entry.extension):
        return nfc[: -len(entry.extension)]
    return os.path.splitext(nfc)[0]


def _check_cancel(cancel_event: threading.Event | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise MtpCancelledError("Операция MTP отменена.")


# =============================================================================
# Абстрактный бэкенд
# =============================================================================

class _BaseMtpBackend(ABC):
    """Абстрактный интерфейс платформенного MTP-бэкенда."""

    backend_name: str = "base"

    @abstractmethod
    def is_available(self) -> tuple[bool, str]:
        """Возвращает (доступен_ли_бэкенд, диагностическая_строка)."""

    @abstractmethod
    def list_devices(self) -> list[MtpDeviceInfo]:
        """Возвращает список подключённых MTP-устройств (без полного чтения дерева файлов)."""

    @abstractmethod
    def open(self, device_id: str | None = None) -> MtpDeviceInfo:
        """Открывает сессию с MTP-устройством и возвращает его метаданные."""

    @abstractmethod
    def close(self) -> None:
        """Закрывает открытую MTP-сессию и освобождает нативные ресурсы."""

    @abstractmethod
    def get_device_info(self) -> MtpDeviceInfo:
        """Возвращает актуальные сведения об открытом устройстве и его накопителях."""

    @abstractmethod
    def iter_children(self, storage_id: str, parent_id: str | None) -> list[MtpEntry]:
        """Возвращает прямых потомков папки (``parent_id=None`` означает корень накопителя)."""

    @abstractmethod
    def delete_object(self, object_id: str, recursive: bool = False, storage_id: str | None = None) -> None:
        """Удаляет объект (файл или папку) на устройстве."""

    @abstractmethod
    def download_file(
        self,
        object_id: str,
        dest_path: str,
        progress_cb: Callable[[int, int], bool | None] | None = None,
    ) -> str:
        """Скачивает файл с MTP-устройства в ``dest_path``."""

    @abstractmethod
    def create_folder(self, name: str, parent_id: str | None, storage_id: str) -> str:
        """Создаёт папку на устройстве и возвращает её ``object_id``."""

    @abstractmethod
    def upload_file(
        self,
        local_path: str,
        filename: str,
        parent_id: str | None,
        storage_id: str,
        progress_cb: Callable[[int, int], bool | None] | None = None,
    ) -> str:
        """Загружает локальный файл в указанную папку MTP-устройства и возвращает его ``object_id``."""


class _UnsupportedMtpBackend(_BaseMtpBackend):
    backend_name = "unsupported"

    def is_available(self) -> tuple[bool, str]:
        return False, f"MTP-бэкенд не поддерживается на платформе {sys.platform}"

    def list_devices(self) -> list[MtpDeviceInfo]:
        raise MtpUnavailableError(self.is_available()[1])

    def open(self, device_id: str | None = None) -> MtpDeviceInfo:
        raise MtpUnavailableError(self.is_available()[1])

    def close(self) -> None:
        return None

    def get_device_info(self) -> MtpDeviceInfo:
        raise MtpUnavailableError(self.is_available()[1])

    def iter_children(self, storage_id: str, parent_id: str | None) -> list[MtpEntry]:
        raise MtpUnavailableError(self.is_available()[1])

    def delete_object(self, object_id: str, recursive: bool = False, storage_id: str | None = None) -> None:
        raise MtpUnavailableError(self.is_available()[1])

    def download_file(self, object_id: str, dest_path: str, progress_cb=None) -> str:
        raise MtpUnavailableError(self.is_available()[1])

    def create_folder(self, name: str, parent_id: str | None, storage_id: str) -> str:
        raise MtpUnavailableError(self.is_available()[1])

    def upload_file(self, local_path: str, filename: str, parent_id: str | None, storage_id: str, progress_cb=None) -> str:
        raise MtpUnavailableError(self.is_available()[1])


# =============================================================================
# macOS бэкенд: libmtp через ctypes (ABI libmtp 1.1.x)
# =============================================================================

_LIBMTP_FILETYPE_FOLDER = 0
_LIBMTP_FILETYPE_UNKNOWN = 44
_LIBMTP_FILES_AND_FOLDERS_ROOT = 0xFFFFFFFF
_LIBMTP_STORAGE_SORTBY_NOTSORTED = 0
_LIBMTP_ERROR_NONE = 0
_LIBMTP_ERROR_NO_DEVICE_ATTACHED = 5
# Флаг libmtp DEVICE_FLAG_FORCE_RESET_ON_CLOSE (входит в DEVICE_FLAGS_ANDROID_BUGS):
# вызывает libusb_reset_device() при LIBMTP_Release_Device(), что принудительно сбрасывает
# USB-порт и выводит Kindle Scribe / новые Kindle из режима MTP.
_LIBMTP_DEVICE_FLAG_FORCE_RESET_ON_CLOSE = 0x10000000


class _LibMtpDeviceEntry(ctypes.Structure):
    _fields_ = [
        ("vendor", ctypes.c_char_p),
        ("vendor_id", ctypes.c_uint16),
        ("product", ctypes.c_char_p),
        ("product_id", ctypes.c_uint16),
        ("device_flags", ctypes.c_uint32),
    ]


class _LibMtpRawDevice(ctypes.Structure):
    _fields_ = [
        ("device_entry", _LibMtpDeviceEntry),
        ("bus_location", ctypes.c_uint32),
        ("devnum", ctypes.c_uint8),
    ]


class _LibMtpDeviceStorage(ctypes.Structure):
    pass


_LibMtpDeviceStorage._fields_ = [
    ("id", ctypes.c_uint32),
    ("StorageType", ctypes.c_uint16),
    ("FilesystemType", ctypes.c_uint16),
    ("AccessCapability", ctypes.c_uint16),
    ("MaxCapacity", ctypes.c_uint64),
    ("FreeSpaceInBytes", ctypes.c_uint64),
    ("FreeSpaceInObjects", ctypes.c_uint64),
    ("StorageDescription", ctypes.c_char_p),
    ("VolumeIdentifier", ctypes.c_char_p),
    ("next", ctypes.POINTER(_LibMtpDeviceStorage)),
    ("prev", ctypes.POINTER(_LibMtpDeviceStorage)),
]


class _LibMtpDevice(ctypes.Structure):
    pass


_LibMtpDevice._fields_ = [
    ("object_bitsize", ctypes.c_uint8),
    ("params", ctypes.c_void_p),
    ("usbinfo", ctypes.c_void_p),
    ("storage", ctypes.POINTER(_LibMtpDeviceStorage)),
    ("errorstack", ctypes.c_void_p),
    ("maximum_battery_level", ctypes.c_uint8),
    ("default_music_folder", ctypes.c_uint32),
    ("default_playlist_folder", ctypes.c_uint32),
    ("default_picture_folder", ctypes.c_uint32),
    ("default_video_folder", ctypes.c_uint32),
    ("default_organizer_folder", ctypes.c_uint32),
    ("default_zencast_folder", ctypes.c_uint32),
    ("default_album_folder", ctypes.c_uint32),
    ("default_text_folder", ctypes.c_uint32),
    ("cd", ctypes.c_void_p),
    ("extensions", ctypes.c_void_p),
    ("cached", ctypes.c_int),
    ("next", ctypes.POINTER(_LibMtpDevice)),
]


class _LibMtpError(ctypes.Structure):
    pass


_LibMtpError._fields_ = [
    ("errornumber", ctypes.c_int),
    ("error_text", ctypes.c_char_p),
    ("next", ctypes.POINTER(_LibMtpError)),
]


class _LibMtpFile(ctypes.Structure):
    pass


_LibMtpFile._fields_ = [
    ("item_id", ctypes.c_uint32),
    ("parent_id", ctypes.c_uint32),
    ("storage_id", ctypes.c_uint32),
    ("filename", ctypes.c_char_p),
    ("filesize", ctypes.c_uint64),
    ("modificationdate", ctypes.c_long),  # time_t на 64-bit macOS / Linux
    ("filetype", ctypes.c_int),
    ("next", ctypes.POINTER(_LibMtpFile)),
]

_LIBMTP_PROGRESS_CB = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_uint64, ctypes.c_uint64, ctypes.c_void_p)


def find_libmtp_library() -> str | None:
    """Ищет системную динамическую библиотеку libmtp на macOS/Linux."""
    candidates = []
    if sys.platform == "darwin":
        candidates.extend([
            "/opt/homebrew/lib/libmtp.dylib",
            "/opt/homebrew/lib/libmtp.9.dylib",
            "/usr/local/lib/libmtp.dylib",
            "/usr/local/lib/libmtp.9.dylib",
        ])
    else:
        candidates.extend([
            "/usr/lib/libmtp.so.9",
            "/usr/lib/libmtp.so",
            "/usr/local/lib/libmtp.so",
        ])
    for path in candidates:
        if os.path.isfile(path):
            return path
    found = ctypes.util.find_library("mtp")
    if found:
        return found
    return None


class _LibMtpBackend(_BaseMtpBackend):
    """Нативный MTP-бэкенд для macOS/Linux поверх libmtp через ctypes."""

    backend_name = "libmtp"
    _init_done = False
    _init_lock = threading.Lock()

    def __init__(self, lib_path: str | None = None):
        self._lib_path = lib_path
        self._lib = None
        self._libc = None
        self._has_get_children = False
        self._has_free_memory = False
        self._dev_ptr = None
        self._device_id = ""
        self._opened_raw_meta: tuple[int, int, int, int] | None = None

    def _ensure_loaded(self):
        if self._lib is not None:
            return self._lib
        lib_path = self._lib_path or find_libmtp_library()
        if not lib_path:
            raise MtpUnavailableError(
                "Библиотека libmtp не найдена. Установите её через Homebrew: brew install libmtp"
            )
        try:
            lib = ctypes.CDLL(lib_path)
            libc = ctypes.CDLL(None)
        except OSError as e:
            raise MtpUnavailableError(f"Не удалось загрузить libmtp ({lib_path}): {e}") from e

        libc.free.argtypes = [ctypes.c_void_p]
        libc.free.restype = None

        lib.LIBMTP_Init.argtypes = []
        lib.LIBMTP_Init.restype = None

        lib.LIBMTP_Detect_Raw_Devices.argtypes = [
            ctypes.POINTER(ctypes.POINTER(_LibMtpRawDevice)),
            ctypes.POINTER(ctypes.c_int),
        ]
        lib.LIBMTP_Detect_Raw_Devices.restype = ctypes.c_int

        lib.LIBMTP_Open_Raw_Device_Uncached.argtypes = [ctypes.POINTER(_LibMtpRawDevice)]
        lib.LIBMTP_Open_Raw_Device_Uncached.restype = ctypes.POINTER(_LibMtpDevice)

        lib.LIBMTP_Release_Device.argtypes = [ctypes.POINTER(_LibMtpDevice)]
        lib.LIBMTP_Release_Device.restype = None

        lib.LIBMTP_Get_Storage.argtypes = [ctypes.POINTER(_LibMtpDevice), ctypes.c_int]
        lib.LIBMTP_Get_Storage.restype = ctypes.c_int

        lib.LIBMTP_Get_Errorstack.argtypes = [ctypes.POINTER(_LibMtpDevice)]
        lib.LIBMTP_Get_Errorstack.restype = ctypes.POINTER(_LibMtpError)

        lib.LIBMTP_Clear_Errorstack.argtypes = [ctypes.POINTER(_LibMtpDevice)]
        lib.LIBMTP_Clear_Errorstack.restype = None

        for fn_name in (
            "LIBMTP_Get_Manufacturername",
            "LIBMTP_Get_Modelname",
            "LIBMTP_Get_Serialnumber",
            "LIBMTP_Get_Friendlyname",
        ):
            fn = getattr(lib, fn_name)
            fn.argtypes = [ctypes.POINTER(_LibMtpDevice)]
            fn.restype = ctypes.c_void_p

        lib.LIBMTP_Get_Files_And_Folders.argtypes = [
            ctypes.POINTER(_LibMtpDevice),
            ctypes.c_uint32,
            ctypes.c_uint32,
        ]
        lib.LIBMTP_Get_Files_And_Folders.restype = ctypes.POINTER(_LibMtpFile)

        if hasattr(lib, "LIBMTP_Get_Children") and hasattr(lib, "LIBMTP_Get_Filemetadata"):
            lib.LIBMTP_Get_Children.argtypes = [
                ctypes.POINTER(_LibMtpDevice),
                ctypes.c_uint32,
                ctypes.c_uint32,
                ctypes.POINTER(ctypes.POINTER(ctypes.c_uint32)),
            ]
            lib.LIBMTP_Get_Children.restype = ctypes.c_int

            lib.LIBMTP_Get_Filemetadata.argtypes = [
                ctypes.POINTER(_LibMtpDevice),
                ctypes.c_uint32,
            ]
            lib.LIBMTP_Get_Filemetadata.restype = ctypes.POINTER(_LibMtpFile)
            self._has_get_children = True

        if hasattr(lib, "LIBMTP_FreeMemory"):
            lib.LIBMTP_FreeMemory.argtypes = [ctypes.c_void_p]
            lib.LIBMTP_FreeMemory.restype = None
            self._has_free_memory = True

        lib.LIBMTP_destroy_file_t.argtypes = [ctypes.POINTER(_LibMtpFile)]
        lib.LIBMTP_destroy_file_t.restype = None

        lib.LIBMTP_Delete_Object.argtypes = [ctypes.POINTER(_LibMtpDevice), ctypes.c_uint32]
        lib.LIBMTP_Delete_Object.restype = ctypes.c_int

        lib.LIBMTP_Get_File_To_File.argtypes = [
            ctypes.POINTER(_LibMtpDevice),
            ctypes.c_uint32,
            ctypes.c_char_p,
            _LIBMTP_PROGRESS_CB,
            ctypes.c_void_p,
        ]
        lib.LIBMTP_Get_File_To_File.restype = ctypes.c_int

        lib.LIBMTP_Create_Folder.argtypes = [
            ctypes.POINTER(_LibMtpDevice),
            ctypes.c_char_p,
            ctypes.c_uint32,
            ctypes.c_uint32,
        ]
        lib.LIBMTP_Create_Folder.restype = ctypes.c_uint32

        lib.LIBMTP_new_file_t.argtypes = []
        lib.LIBMTP_new_file_t.restype = ctypes.POINTER(_LibMtpFile)

        lib.LIBMTP_Send_File_From_File.argtypes = [
            ctypes.POINTER(_LibMtpDevice),
            ctypes.c_char_p,
            ctypes.POINTER(_LibMtpFile),
            _LIBMTP_PROGRESS_CB,
            ctypes.c_void_p,
        ]
        lib.LIBMTP_Send_File_From_File.restype = ctypes.c_int

        with _LibMtpBackend._init_lock:
            if not _LibMtpBackend._init_done:
                lib.LIBMTP_Init()
                _LibMtpBackend._init_done = True

        self._lib = lib
        self._libc = libc
        self._lib_path = lib_path
        return lib

    def _free_mem(self, ptr) -> None:
        if not ptr:
            return
        if self._has_free_memory and self._lib is not None:
            self._lib.LIBMTP_FreeMemory(ptr)
        elif self._libc is not None:
            self._libc.free(ptr)

    def _consume_errorstack(self, dev) -> list[str]:
        if not dev or self._lib is None:
            return []
        msgs: list[str] = []
        err_ptr = self._lib.LIBMTP_Get_Errorstack(dev)
        while err_ptr:
            e = err_ptr.contents
            txt = (e.error_text or b"").decode("utf-8", errors="replace").strip()
            msgs.append(f"[{int(e.errornumber)}] {txt}" if txt else f"[{int(e.errornumber)}]")
            err_ptr = e.next
        if msgs:
            self._lib.LIBMTP_Clear_Errorstack(dev)
        return msgs

    def _take_c_string(self, ptr) -> str:
        if not ptr:
            return ""
        try:
            raw = ctypes.string_at(ptr)
            return raw.decode("utf-8", errors="replace").strip()
        finally:
            self._free_mem(ptr)

    @staticmethod
    def _raw_device_id(raw_dev: _LibMtpRawDevice) -> str:
        vid = int(raw_dev.device_entry.vendor_id)
        pid = int(raw_dev.device_entry.product_id)
        bus = int(raw_dev.bus_location)
        devnum = int(raw_dev.devnum)
        return f"libmtp:{vid:04x}:{pid:04x}:{bus}:{devnum}"

    def is_available(self) -> tuple[bool, str]:
        path = self._lib_path or find_libmtp_library()
        if not path:
            return False, "libmtp не найден (brew install libmtp)"
        return True, f"libmtp ({path})"

    def list_devices(self) -> list[MtpDeviceInfo]:
        lib = self._ensure_loaded()
        raw_ptr = ctypes.POINTER(_LibMtpRawDevice)()
        count = ctypes.c_int(0)
        err = lib.LIBMTP_Detect_Raw_Devices(ctypes.byref(raw_ptr), ctypes.byref(count))
        if err == _LIBMTP_ERROR_NO_DEVICE_ATTACHED or count.value <= 0:
            if raw_ptr:
                self._free_mem(raw_ptr)
            return []
        if err != _LIBMTP_ERROR_NONE:
            if raw_ptr:
                self._free_mem(raw_ptr)
            raise MtpOperationError(f"Ошибка обнаружения MTP-устройств (libmtp code={err})")

        devices = []
        try:
            for idx in range(count.value):
                rd = raw_ptr[idx]
                vendor = (rd.device_entry.vendor or b"").decode("utf-8", errors="replace").strip()
                product = (rd.device_entry.product or b"").decode("utf-8", errors="replace").strip()
                devices.append(
                    MtpDeviceInfo(
                        device_id=self._raw_device_id(rd),
                        manufacturer=vendor,
                        model=product,
                        friendly_name=" ".join(p for p in (vendor, product) if p),
                    )
                )
        finally:
            if raw_ptr:
                self._free_mem(raw_ptr)
        return devices

    def open(self, device_id: str | None = None) -> MtpDeviceInfo:
        self.close()
        lib = self._ensure_loaded()
        raw_ptr = ctypes.POINTER(_LibMtpRawDevice)()
        count = ctypes.c_int(0)
        err = lib.LIBMTP_Detect_Raw_Devices(ctypes.byref(raw_ptr), ctypes.byref(count))
        if err == _LIBMTP_ERROR_NO_DEVICE_ATTACHED or count.value <= 0:
            if raw_ptr:
                self._free_mem(raw_ptr)
            raise MtpNoDeviceError("Подключённый MTP-ридер не найден.")
        if err != _LIBMTP_ERROR_NONE:
            if raw_ptr:
                self._free_mem(raw_ptr)
            raise MtpOperationError(f"Ошибка обнаружения MTP-устройств (libmtp code={err})")

        target_idx = 0
        try:
            if device_id:
                found_idx = self._match_raw_device_index(raw_ptr, count.value, device_id)
                if found_idx is None:
                    raise MtpNoDeviceError(f"MTP-устройство {device_id} не найдено.")
                target_idx = found_idx

            selected = raw_ptr[target_idx]
            vid = int(selected.device_entry.vendor_id)
            pid = int(selected.device_entry.product_id)
            bus = int(selected.bus_location)
            devnum = int(selected.devnum)
            sel_id = self._raw_device_id(selected)
            # Снимаем FORCE_RESET_ON_CLOSE до открытия, чтобы закрытие сессии не сбрасывало USB-порт
            selected.device_entry.device_flags &= ~_LIBMTP_DEVICE_FLAG_FORCE_RESET_ON_CLOSE
            dev_ptr = lib.LIBMTP_Open_Raw_Device_Uncached(ctypes.byref(selected))
            if not dev_ptr:
                raise MtpDeviceBusyError(
                    "Не удалось открыть MTP-устройство. Закройте другие программы (OpenMTP, Calibre, Send to Kindle) и повторите попытку."
                )
            self._dev_ptr = dev_ptr
            self._device_id = sel_id
            self._opened_raw_meta = (vid, pid, bus, devnum)
            try:
                # LIBMTP_Open_Raw_Device_Uncached может повторно выставить DEVICE_FLAGS_ANDROID_BUGS
                # (включая FORCE_RESET_ON_CLOSE) при обнаружении расширения android.com — снимаем его в PTP_USB.
                self._clear_force_reset_on_close(dev_ptr, vid, pid, bus, devnum)
                lib.LIBMTP_Clear_Errorstack(self._dev_ptr)
                info = self.get_device_info()
                logger.info("MTP-сессия открыта: %s (%s)", sel_id, info.display_name)
                return info
            except Exception:
                self.close()
                raise
        finally:
            if raw_ptr:
                self._free_mem(raw_ptr)

    @classmethod
    def _match_raw_device_index(cls, raw_ptr, count: int, device_id: str) -> int | None:
        """Находит индекс устройства по точному libmtp-ID или по VID:PID из macOS ioreg-ID (usb:<vid>:<pid>:...)."""
        for idx in range(count):
            if cls._raw_device_id(raw_ptr[idx]) == device_id:
                return idx
        if isinstance(device_id, str) and device_id.startswith("usb:"):
            parts = device_id.split(":")
            if len(parts) >= 3:
                try:
                    req_vid = int(parts[1], 16)
                    req_pid = int(parts[2], 16)
                except ValueError:
                    return None
                for idx in range(count):
                    de = raw_ptr[idx].device_entry
                    if int(de.vendor_id) == req_vid and int(de.product_id) == req_pid:
                        return idx
        return None

    @staticmethod
    def _clear_force_reset_on_close(dev_ptr, vid: int, pid: int, bus: int, devnum: int) -> bool:
        """Снимает бит DEVICE_FLAG_FORCE_RESET_ON_CLOSE в PTP_USB.rawdevice, чтобы закрытие не делало USB reset."""
        if not dev_ptr or ctypes.sizeof(ctypes.c_void_p) != 8 or vid <= 0 or pid <= 0:
            return False
        try:
            usbinfo_addr = int(dev_ptr.contents.usbinfo or 0)
        except Exception:
            return False
        if usbinfo_addr <= 0x10000:
            return False
        # На 64-bit libmtp 1.1.x поле rawdevice находится в PTP_USB строго по смещению 0x58.
        # Не сканируем произвольные смещения, чтобы исключить чтение за пределами структуры.
        off = 0x58
        try:
            cand = _LibMtpRawDevice.from_address(usbinfo_addr + off)
            if (
                int(cand.device_entry.vendor_id) == vid
                and int(cand.device_entry.product_id) == pid
                and int(cand.bus_location) == bus
                and int(cand.devnum) == devnum
            ):
                old_flags = int(cand.device_entry.device_flags)
                if old_flags & _LIBMTP_DEVICE_FLAG_FORCE_RESET_ON_CLOSE:
                    new_flags = old_flags & ~_LIBMTP_DEVICE_FLAG_FORCE_RESET_ON_CLOSE
                    cand.device_entry.device_flags = new_flags
                    logger.debug(
                        "Снят флаг DEVICE_FLAG_FORCE_RESET_ON_CLOSE в PTP_USB (offset=0x%x, flags 0x%08x -> 0x%08x)",
                        off,
                        old_flags,
                        new_flags,
                    )
                    return True
                return False
            logger.warning(
                "Смещение PTP_USB (0x%x) не совпало с открытым устройством %04x:%04x; пропуск снятия FORCE_RESET_ON_CLOSE",
                off,
                vid,
                pid,
            )
        except Exception:
            return False
        return False

    def close(self) -> None:
        dev_id = self._device_id
        if self._dev_ptr and self._lib is not None:
            if self._opened_raw_meta is not None:
                self._clear_force_reset_on_close(self._dev_ptr, *self._opened_raw_meta)
            try:
                self._lib.LIBMTP_Release_Device(self._dev_ptr)
                if dev_id:
                    logger.info("MTP-сессия закрыта: %s", dev_id)
            except Exception as e:
                logger.debug("Ошибка освобождения libmtp-устройства: %s", e)
        self._dev_ptr = None
        self._device_id = ""
        self._opened_raw_meta = None

    def _require_open(self):
        if not self._dev_ptr or self._lib is None:
            raise MtpOperationError("MTP-сессия не открыта.")
        return self._lib, self._dev_ptr

    def get_device_info(self) -> MtpDeviceInfo:
        lib, dev = self._require_open()
        manufacturer = self._take_c_string(lib.LIBMTP_Get_Manufacturername(dev))
        model = self._take_c_string(lib.LIBMTP_Get_Modelname(dev))
        serial = self._take_c_string(lib.LIBMTP_Get_Serialnumber(dev))
        friendly = self._take_c_string(lib.LIBMTP_Get_Friendlyname(dev))

        if not dev.contents.storage:
            lib.LIBMTP_Get_Storage(dev, _LIBMTP_STORAGE_SORTBY_NOTSORTED)
        storages = []
        st_ptr = dev.contents.storage
        while st_ptr:
            st = st_ptr.contents
            desc = (st.StorageDescription or b"").decode("utf-8", errors="replace").strip() or "Internal Storage"
            storages.append(
                MtpStorageInfo(
                    storage_id=str(int(st.id)),
                    description=desc,
                    max_capacity=int(st.MaxCapacity),
                    free_space=int(st.FreeSpaceInBytes),
                )
            )
            st_ptr = st.next
        lib.LIBMTP_Clear_Errorstack(dev)

        return MtpDeviceInfo(
            device_id=self._device_id,
            manufacturer=manufacturer,
            model=model,
            serial=serial,
            friendly_name=friendly,
            storages=tuple(storages),
        )

    @staticmethod
    def _file_struct_to_entry(f: _LibMtpFile) -> MtpEntry:
        name = (f.filename or b"").decode("utf-8", errors="replace")
        is_dir = int(f.filetype) == _LIBMTP_FILETYPE_FOLDER
        mod_ts = int(f.modificationdate) if f.modificationdate and int(f.modificationdate) > 0 else None
        return MtpEntry(
            object_id=str(int(f.item_id)),
            parent_id="" if int(f.parent_id) in (0, _LIBMTP_FILES_AND_FOLDERS_ROOT) else str(int(f.parent_id)),
            storage_id=str(int(f.storage_id)),
            name=name,
            path=name,
            is_dir=is_dir,
            size=0 if is_dir else int(f.filesize),
            modified_ts=mod_ts,
            extension=_entry_extension(name, is_dir),
        )

    def iter_children(self, storage_id: str, parent_id: str | None) -> list[MtpEntry]:
        lib, dev = self._require_open()
        st_int = int(storage_id)
        par_int = _LIBMTP_FILES_AND_FOLDERS_ROOT if not parent_id else int(parent_id)
        lib.LIBMTP_Clear_Errorstack(dev)

        # Предпочитаем LIBMTP_Get_Children + LIBMTP_Get_Filemetadata (стандартные PTP GetObjectHandles/GetObjectInfo):
        # на Kindle Scribe массовый GetObjectPropList в LIBMTP_Get_Files_And_Folders может вызывать таймаут и сброс MTP.
        if self._has_get_children:
            children_ptr = ctypes.POINTER(ctypes.c_uint32)()
            count = lib.LIBMTP_Get_Children(dev, st_int, par_int, ctypes.byref(children_ptr))
            if count < 0:
                errs = self._consume_errorstack(dev)
                detail = "; ".join(errs) if errs else f"rc={count}"
                raise MtpOperationError(f"Ошибка чтения каталога MTP (parent={parent_id or 'root'}): {detail}")
            entries: list[MtpEntry] = []
            try:
                for idx in range(count):
                    oid = int(children_ptr[idx])
                    meta_ptr = lib.LIBMTP_Get_Filemetadata(dev, oid)
                    if not meta_ptr:
                        self._consume_errorstack(dev)
                        continue
                    try:
                        entries.append(self._file_struct_to_entry(meta_ptr.contents))
                    finally:
                        lib.LIBMTP_destroy_file_t(meta_ptr)
            finally:
                if children_ptr:
                    self._free_mem(children_ptr)
            return entries

        node = lib.LIBMTP_Get_Files_And_Folders(dev, st_int, par_int)
        if not node:
            errs = self._consume_errorstack(dev)
            if errs:
                raise MtpOperationError(f"Ошибка чтения каталога MTP (parent={parent_id or 'root'}): {'; '.join(errs)}")
            return []
        entries = []
        while node:
            cur = node
            nxt = cur.contents.next
            try:
                entries.append(self._file_struct_to_entry(cur.contents))
            finally:
                lib.LIBMTP_destroy_file_t(cur)
            node = nxt
        return entries

    _MAX_DELETE_DEPTH = 16

    def delete_object(
        self,
        object_id: str,
        recursive: bool = False,
        storage_id: str | None = None,
        *,
        _visited: set[str] | None = None,
        _depth: int = 0,
    ) -> None:
        lib, dev = self._require_open()
        if recursive and storage_id:
            if _depth >= self._MAX_DELETE_DEPTH:
                raise MtpOperationError(f"Превышена максимальная глубина рекурсивного удаления MTP ({self._MAX_DELETE_DEPTH})")
            visited = _visited if _visited is not None else set()
            if object_id in visited:
                return
            visited.add(object_id)
            # libmtp удаляет только пустые папки, поэтому сначала очищаем дочерние элементы в post-order
            children = self.iter_children(storage_id, object_id)
            for child in children:
                self.delete_object(
                    child.object_id,
                    recursive=child.is_dir,
                    storage_id=storage_id,
                    _visited=visited,
                    _depth=_depth + 1,
                )
        rc = lib.LIBMTP_Delete_Object(dev, int(object_id))
        if rc != 0:
            raise MtpOperationError(f"Не удалось удалить MTP-объект {object_id} (libmtp rc={rc})")

    def download_file(
        self,
        object_id: str,
        dest_path: str,
        progress_cb: Callable[[int, int], bool | None] | None = None,
    ) -> str:
        lib, dev = self._require_open()
        abs_dest = os.path.abspath(dest_path)
        os.makedirs(os.path.dirname(abs_dest), exist_ok=True)
        c_cb = _LIBMTP_PROGRESS_CB(0)
        if progress_cb is not None:
            def _wrapped(sent, total, _data):
                res = progress_cb(int(sent), int(total))
                return 1 if res is False else 0
            c_cb = _LIBMTP_PROGRESS_CB(_wrapped)
        rc = lib.LIBMTP_Get_File_To_File(dev, int(object_id), abs_dest.encode("utf-8"), c_cb, None)
        if rc != 0:
            if os.path.isfile(abs_dest):
                try:
                    os.remove(abs_dest)
                except OSError:
                    pass
            raise MtpOperationError(f"Не удалось скачать MTP-объект {object_id} (libmtp rc={rc})")
        return abs_dest

    def create_folder(self, name: str, parent_id: str | None, storage_id: str) -> str:
        lib, dev = self._require_open()
        par_int = 0 if not parent_id else int(parent_id)
        folder_id = lib.LIBMTP_Create_Folder(dev, name.encode("utf-8"), par_int, int(storage_id))
        if not folder_id:
            raise MtpOperationError(f"Не удалось создать папку '{name}' на MTP-устройстве.")
        return str(int(folder_id))

    def upload_file(
        self,
        local_path: str,
        filename: str,
        parent_id: str | None,
        storage_id: str,
        progress_cb: Callable[[int, int], bool | None] | None = None,
    ) -> str:
        lib, dev = self._require_open()
        abs_src = os.path.abspath(local_path)
        if not os.path.isfile(abs_src):
            raise FileNotFoundError(f"Файл для отправки не найден: {abs_src}")
        file_size = os.path.getsize(abs_src)
        file_meta = lib.LIBMTP_new_file_t()
        if not file_meta:
            raise MtpOperationError("Не удалось выделить структуру LIBMTP_file_t для отправки файла.")
        name_buf = ctypes.create_string_buffer(filename.encode("utf-8"))
        cancelled = [False]
        c_cb = _LIBMTP_PROGRESS_CB(0)
        if progress_cb is not None:
            def _wrapped(sent, total, _data):
                if progress_cb(int(sent), int(total)) is False:
                    cancelled[0] = True
                    return 1
                return 0
            c_cb = _LIBMTP_PROGRESS_CB(_wrapped)
        try:
            fm = file_meta.contents
            fm.filename = ctypes.cast(name_buf, ctypes.c_char_p)
            fm.filesize = int(file_size)
            fm.parent_id = 0 if not parent_id else int(parent_id)
            fm.storage_id = int(storage_id)
            fm.filetype = _LIBMTP_FILETYPE_UNKNOWN
            lib.LIBMTP_Clear_Errorstack(dev)
            rc = lib.LIBMTP_Send_File_From_File(dev, abs_src.encode("utf-8"), file_meta, c_cb, None)
            if cancelled[0]:
                raise MtpCancelledError("Отправка файла на MTP-устройство отменена.")
            if rc != 0:
                errs = self._consume_errorstack(dev)
                detail = "; ".join(errs) if errs else f"libmtp rc={rc}"
                raise MtpOperationError(f"Не удалось отправить файл '{filename}' на MTP-устройство: {detail}")
            return str(int(fm.item_id))
        finally:
            # Обнуляем указатель на Python-буфер до LIBMTP_destroy_file_t(), чтобы избежать free() на чужой памяти
            file_meta.contents.filename = None
            lib.LIBMTP_destroy_file_t(file_meta)


# =============================================================================
# Windows бэкенд: WPD (Windows Portable Devices) через чистый ctypes COM
# =============================================================================

class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_uint32),
        ("Data2", ctypes.c_uint16),
        ("Data3", ctypes.c_uint16),
        ("Data4", ctypes.c_ubyte * 8),
    ]

    @classmethod
    def from_str(cls, text: str) -> "_GUID":
        clean = text.strip().strip("{}")
        parts = clean.split("-")
        d1 = int(parts[0], 16)
        d2 = int(parts[1], 16)
        d3 = int(parts[2], 16)
        tail = bytes.fromhex(parts[3] + parts[4])
        arr = (ctypes.c_ubyte * 8)(*tail)
        return cls(d1, d2, d3, arr)

    def to_str(self) -> str:
        tail = bytes(self.Data4)
        return (
            f"{self.Data1:08x}-{self.Data2:04x}-{self.Data3:04x}-"
            f"{tail[:2].hex()}-{tail[2:].hex()}"
        )


class _PROPERTYKEY(ctypes.Structure):
    _fields_ = [("fmtid", _GUID), ("pid", ctypes.c_uint32)]


# На 64-bit Windows (x64/ARM64) union в Win32 PROPVARIANT занимает 16 байт (BLOB/CALPWSTR/DECIMAL),
# поэтому полный sizeof(PROPVARIANT) равен 24 байтам (8 байт заголовка + 16 байт union).
_PROPVARIANT_UNION_PAD_BYTES = 16 if ctypes.sizeof(ctypes.c_void_p) == 8 else 8


class _PROPVARIANT_UNION(ctypes.Union):
    _fields_ = [
        ("bVal", ctypes.c_ubyte),
        ("iVal", ctypes.c_int16),
        ("uiVal", ctypes.c_uint16),
        ("lVal", ctypes.c_int32),
        ("ulVal", ctypes.c_uint32),
        ("hVal", ctypes.c_int64),
        ("uhVal", ctypes.c_uint64),
        ("dblVal", ctypes.c_double),
        ("pwszVal", ctypes.c_wchar_p),
        ("puuid", ctypes.POINTER(_GUID)),
        ("punkVal", ctypes.c_void_p),
        ("_pad", ctypes.c_ubyte * _PROPVARIANT_UNION_PAD_BYTES),
    ]


class _PROPVARIANT(ctypes.Structure):
    _fields_ = [
        ("vt", ctypes.c_uint16),
        ("wReserved1", ctypes.c_uint16),
        ("wReserved2", ctypes.c_uint16),
        ("wReserved3", ctypes.c_uint16),
        ("val", _PROPVARIANT_UNION),
    ]


_VT_EMPTY = 0
_VT_UI4 = 19
_VT_I8 = 20
_VT_UI8 = 21
_VT_DATE = 7
_VT_LPWSTR = 31
_VT_CLSID = 72
_COINIT_MULTITHREADED = 0x0
_CLSCTX_INPROC_SERVER = 0x1
_WPD_DEVICE_OBJECT_ID = "DEVICE"
_PORTABLE_DEVICE_DELETE_NO_RECURSION = 0
_PORTABLE_DEVICE_DELETE_WITH_RECURSION = 1
_STGM_READ = 0x00000000

_CLSID_PORTABLE_DEVICE_MANAGER = _GUID.from_str("0af10cec-2ecd-4b92-9581-34f6ae0637f3")
_IID_IPORTABLE_DEVICE_MANAGER = _GUID.from_str("a1567595-4c2f-4574-a6fa-ecef917b9a40")
_CLSID_PORTABLE_DEVICE_FTM = _GUID.from_str("f7c0039a-4762-488a-b4b3-760ef9a1ba9b")
_IID_IPORTABLE_DEVICE = _GUID.from_str("625e2df8-6392-4cf0-9ad1-3cfa5f17775c")
_CLSID_PORTABLE_DEVICE_VALUES = _GUID.from_str("0c15d503-d017-47ce-9016-7b3f978721cc")
_IID_IPORTABLE_DEVICE_VALUES = _GUID.from_str("6848f6f2-3155-4f86-b6f5-263eeeab3143")
_CLSID_PORTABLE_DEVICE_KEY_COLLECTION = _GUID.from_str("de2d022d-2480-43be-97f0-d1fa2cf98f4f")
_IID_IPORTABLE_DEVICE_KEY_COLLECTION = _GUID.from_str("dada2357-e0ad-492e-98db-dd61c53ba353")
_CLSID_PORTABLE_DEVICE_PROPVARIANT_COLLECTION = _GUID.from_str("08a99e2f-6d6d-4b80-af5a-baf2bcbe4cb9")
_IID_IPORTABLE_DEVICE_PROPVARIANT_COLLECTION = _GUID.from_str("89b2e422-4f1b-4316-bcef-a44afea83eb3")
_IID_IPORTABLE_DEVICE_DATA_STREAM = _GUID.from_str("88e04db3-1012-4d64-9996-f703a950d3f4")

_WPD_CONTENT_TYPE_FUNCTIONAL_OBJECT = "99ed0160-17ff-4c44-9d98-1d7a6f941921"
_WPD_CONTENT_TYPE_FOLDER = "27e2e392-a111-48e0-ab0c-e17705a05f85"
_WPD_CONTENT_TYPE_GENERIC_FILE = "0085e0a6-8d34-45d7-bc5c-447e59c73d48"
_WPD_FUNCTIONAL_CATEGORY_STORAGE = "23f05bbc-15de-4c2a-a55b-a9af5ce412ef"

_FMTID_OBJECT_PROPS = _GUID.from_str("ef6b490d-5cd8-437a-affc-da8b60ee4a3c")
_FMTID_STORAGE_PROPS = _GUID.from_str("01a3057a-74d6-4e80-bea7-dc4c212ce50a")
_FMTID_CLIENT_INFO = _GUID.from_str("204d9f0c-2292-4080-9f42-40664e70f859")
_FMTID_DEVICE_PROPS = _GUID.from_str("26d4979a-e643-4626-9e2b-736dc0c92fdc")
_FMTID_FUNCTIONAL_PROPS = _GUID.from_str("8f052d93-abca-4fc5-a5ac-b01df4dbe598")
_FMTID_RESOURCE_PROPS = _GUID.from_str("e81e79be-34f0-41bf-b53f-f1a06ae87842")

_WPD_OBJECT_PARENT_ID = _PROPERTYKEY(_FMTID_OBJECT_PROPS, 3)
_WPD_OBJECT_NAME = _PROPERTYKEY(_FMTID_OBJECT_PROPS, 4)
_WPD_OBJECT_CONTENT_TYPE = _PROPERTYKEY(_FMTID_OBJECT_PROPS, 7)
_WPD_OBJECT_SIZE = _PROPERTYKEY(_FMTID_OBJECT_PROPS, 11)
_WPD_OBJECT_ORIGINAL_FILE_NAME = _PROPERTYKEY(_FMTID_OBJECT_PROPS, 12)
_WPD_OBJECT_DATE_MODIFIED = _PROPERTYKEY(_FMTID_OBJECT_PROPS, 19)
_WPD_STORAGE_CAPACITY = _PROPERTYKEY(_FMTID_STORAGE_PROPS, 4)
_WPD_STORAGE_FREE_SPACE_IN_BYTES = _PROPERTYKEY(_FMTID_STORAGE_PROPS, 5)
_WPD_STORAGE_DESCRIPTION = _PROPERTYKEY(_FMTID_STORAGE_PROPS, 10)
_WPD_FUNCTIONAL_OBJECT_CATEGORY = _PROPERTYKEY(_FMTID_FUNCTIONAL_PROPS, 2)
_WPD_DEVICE_SERIAL_NUMBER = _PROPERTYKEY(_FMTID_DEVICE_PROPS, 9)
_WPD_CLIENT_NAME = _PROPERTYKEY(_FMTID_CLIENT_INFO, 2)
_WPD_CLIENT_MAJOR_VERSION = _PROPERTYKEY(_FMTID_CLIENT_INFO, 3)
_WPD_CLIENT_MINOR_VERSION = _PROPERTYKEY(_FMTID_CLIENT_INFO, 4)
_WPD_CLIENT_REVISION = _PROPERTYKEY(_FMTID_CLIENT_INFO, 5)
_WPD_RESOURCE_DEFAULT = _PROPERTYKEY(_FMTID_RESOURCE_PROPS, 0)


def _com_vtable_fn(com_ptr: ctypes.c_void_p, slot: int, restype, *argtypes):
    vtable_ptr = ctypes.cast(com_ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    fn_addr = vtable_ptr[slot]
    proto = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)
    return proto(fn_addr)


def _com_release(com_ptr: ctypes.c_void_p | None) -> None:
    if com_ptr and com_ptr.value:
        try:
            _com_vtable_fn(com_ptr, 2, ctypes.c_ulong)(com_ptr)
        except Exception:
            pass
        com_ptr.value = None


def _ole_date_to_unix_ts(ole_days: float) -> int | None:
    """Конвертирует COM VT_DATE (дни от 1899-12-30) в Unix timestamp."""
    if not ole_days or ole_days <= 0:
        return None
    # 1899-12-30T00:00:00Z -> -2209161600
    return int(round((ole_days - 25569.0) * 86400.0))


class _WpdBackend(_BaseMtpBackend):
    """Нативный Windows Portable Devices (WPD) бэкенд через чистый ctypes COM."""

    backend_name = "wpd"

    def __init__(self):
        self._ole32 = None
        self._com_inited = False
        self._com_tid: int | None = None
        self._mgr = None
        self._device = None
        self._content = None
        self._properties = None
        self._device_id = ""

    def is_available(self) -> tuple[bool, str]:
        if sys.platform != "win32":
            return False, "WPD доступен только на Windows"
        try:
            ctypes.oledll.ole32  # type: ignore[attr-defined]
            return True, "Windows Portable Devices (WPD COM)"
        except Exception as e:
            return False, f"WPD недоступен: {e}"

    @staticmethod
    def _configure_ole32(ole32) -> None:
        """Явно задаёт argtypes/restype для COM-функций ole32 на 64-битной Windows."""
        specs = (
            ("CoInitializeEx", [ctypes.c_void_p, ctypes.c_uint32], ctypes.c_long),
            ("CoUninitialize", [], None),
            (
                "CoCreateInstance",
                [
                    ctypes.POINTER(_GUID),
                    ctypes.c_void_p,
                    ctypes.c_uint32,
                    ctypes.POINTER(_GUID),
                    ctypes.POINTER(ctypes.c_void_p),
                ],
                ctypes.c_long,
            ),
            ("CoTaskMemFree", [ctypes.c_void_p], None),
            ("PropVariantClear", [ctypes.POINTER(_PROPVARIANT)], ctypes.c_long),
        )
        for fn_name, argtypes, restype in specs:
            fn = getattr(ole32, fn_name, None)
            if fn is not None and hasattr(fn, "argtypes"):
                try:
                    fn.argtypes = argtypes
                    fn.restype = restype
                except (AttributeError, TypeError):
                    pass

    def _init_com(self) -> None:
        if self._ole32 is None:
            self._ole32 = ctypes.windll.ole32  # type: ignore[attr-defined]
            self._configure_ole32(self._ole32)
        if not self._com_inited:
            hr = self._ole32.CoInitializeEx(None, _COINIT_MULTITHREADED)
            # S_OK (0) или S_FALSE (1) требуют парного CoUninitialize в том же потоке; RPC_E_CHANGED_MODE — нет
            if hr in (0, 1):
                self._com_inited = True
                self._com_tid = threading.get_ident()

    def _uninit_com(self) -> None:
        if self._com_inited and self._ole32 is not None:
            if self._com_tid is None or self._com_tid == threading.get_ident():
                try:
                    self._ole32.CoUninitialize()
                except Exception:
                    pass
            else:
                logger.debug(
                    "Пропущен CoUninitialize в чужом потоке (init_tid=%s, cur_tid=%s)",
                    self._com_tid,
                    threading.get_ident(),
                )
            self._com_inited = False
            self._com_tid = None

    def _co_create(self, clsid: _GUID, iid: _GUID) -> ctypes.c_void_p:
        out = ctypes.c_void_p()
        hr = self._ole32.CoCreateInstance(
            ctypes.byref(clsid),
            None,
            _CLSCTX_INPROC_SERVER,
            ctypes.byref(iid),
            ctypes.byref(out),
        )
        if hr < 0 or not out.value:
            raise MtpUnavailableError(f"Не удалось создать COM-объект WPD (HRESULT=0x{hr & 0xFFFFFFFF:08X})")
        return out

    def _mgr_get_string(self, mgr: ctypes.c_void_p, slot: int, dev_id: str) -> str:
        cch = ctypes.c_uint32(0)
        fn = _com_vtable_fn(mgr, slot, ctypes.c_long, ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_uint32))
        hr = fn(mgr, dev_id, None, ctypes.byref(cch))
        if hr < 0 or cch.value <= 1:
            return ""
        buf = ctypes.create_unicode_buffer(cch.value)
        hr = fn(mgr, dev_id, buf, ctypes.byref(cch))
        return buf.value.strip() if hr >= 0 else ""

    def _list_device_ids(self, mgr: ctypes.c_void_p) -> list[str]:
        # IPortableDeviceManager::GetDevices (slot 3)
        count = ctypes.c_uint32(0)
        get_devs = _com_vtable_fn(
            mgr, 3, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_uint32)
        )
        hr = get_devs(mgr, None, ctypes.byref(count))
        if hr < 0 or count.value == 0:
            return []
        arr = (ctypes.c_void_p * count.value)()
        hr = get_devs(mgr, arr, ctypes.byref(count))
        if hr < 0:
            return []
        result = []
        for i in range(count.value):
            if arr[i]:
                try:
                    result.append(ctypes.wstring_at(arr[i]))
                finally:
                    self._ole32.CoTaskMemFree(ctypes.c_void_p(arr[i]))
        return result

    def _build_client_info(self) -> ctypes.c_void_p:
        vals = self._co_create(_CLSID_PORTABLE_DEVICE_VALUES, _IID_IPORTABLE_DEVICE_VALUES)
        # PortableDeviceTypes.h: IPortableDeviceValues::SetStringValue (slot 7), SetUnsignedIntegerValue (slot 9)
        set_str = _com_vtable_fn(vals, 7, ctypes.c_long, ctypes.POINTER(_PROPERTYKEY), ctypes.c_wchar_p)
        set_u32 = _com_vtable_fn(vals, 9, ctypes.c_long, ctypes.POINTER(_PROPERTYKEY), ctypes.c_uint32)
        set_str(vals, ctypes.byref(_WPD_CLIENT_NAME), "FBC GUI")
        set_u32(vals, ctypes.byref(_WPD_CLIENT_MAJOR_VERSION), 2)
        set_u32(vals, ctypes.byref(_WPD_CLIENT_MINOR_VERSION), 14)
        set_u32(vals, ctypes.byref(_WPD_CLIENT_REVISION), 0)
        return vals

    def _get_values(self, obj_id: str, keys: list[_PROPERTYKEY]) -> dict[int, object]:
        key_col = self._co_create(_CLSID_PORTABLE_DEVICE_KEY_COLLECTION, _IID_IPORTABLE_DEVICE_KEY_COLLECTION)
        vals = ctypes.c_void_p()
        try:
            # IPortableDeviceKeyCollection::Add (slot 5)
            add_key = _com_vtable_fn(key_col, 5, ctypes.c_long, ctypes.POINTER(_PROPERTYKEY))
            for k in keys:
                add_key(key_col, ctypes.byref(k))
            # IPortableDeviceProperties::GetValues (slot 5)
            get_vals = _com_vtable_fn(
                self._properties,
                5,
                ctypes.c_long,
                ctypes.c_wchar_p,
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_void_p),
            )
            hr = get_vals(self._properties, obj_id, key_col, ctypes.byref(vals))
            if hr < 0 or not vals.value:
                return {}
            # IPortableDeviceValues::GetValue (slot 6)
            get_val = _com_vtable_fn(
                vals, 6, ctypes.c_long, ctypes.POINTER(_PROPERTYKEY), ctypes.POINTER(_PROPVARIANT)
            )
            out: dict[int, object] = {}
            for idx, k in enumerate(keys):
                pv = _PROPVARIANT()
                if get_val(vals, ctypes.byref(k), ctypes.byref(pv)) >= 0:
                    try:
                        if pv.vt == _VT_LPWSTR and pv.val.pwszVal:
                            out[idx] = pv.val.pwszVal
                        elif pv.vt == _VT_UI8:
                            out[idx] = int(pv.val.uhVal)
                        elif pv.vt == _VT_I8:
                            out[idx] = int(pv.val.hVal)
                        elif pv.vt == _VT_UI4:
                            out[idx] = int(pv.val.ulVal)
                        elif pv.vt == _VT_DATE:
                            out[idx] = _ole_date_to_unix_ts(float(pv.val.dblVal))
                        elif pv.vt == _VT_CLSID and pv.val.puuid:
                            out[idx] = pv.val.puuid.contents.to_str().lower()
                    finally:
                        self._ole32.PropVariantClear(ctypes.byref(pv))
            return out
        finally:
            _com_release(vals)
            _com_release(key_col)

    def _enum_object_ids(self, parent_id: str) -> list[str]:
        enum_ptr = ctypes.c_void_p()
        # IPortableDeviceContent::EnumObjects (slot 3)
        enum_fn = _com_vtable_fn(
            self._content,
            3,
            ctypes.c_long,
            ctypes.c_uint32,
            ctypes.c_wchar_p,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
        )
        hr = enum_fn(self._content, 0, parent_id, None, ctypes.byref(enum_ptr))
        if hr < 0 or not enum_ptr.value:
            return []
        ids: list[str] = []
        try:
            # IEnumPortableDeviceObjectIDs::Next (slot 3)
            next_fn = _com_vtable_fn(
                enum_ptr,
                3,
                ctypes.c_long,
                ctypes.c_uint32,
                ctypes.POINTER(ctypes.c_void_p),
                ctypes.POINTER(ctypes.c_uint32),
            )
            batch_size = 64
            while True:
                arr = (ctypes.c_void_p * batch_size)()
                fetched = ctypes.c_uint32(0)
                hr = next_fn(enum_ptr, batch_size, arr, ctypes.byref(fetched))
                if hr < 0 or fetched.value == 0:
                    break
                for i in range(fetched.value):
                    if arr[i]:
                        try:
                            ids.append(ctypes.wstring_at(arr[i]))
                        finally:
                            self._ole32.CoTaskMemFree(ctypes.c_void_p(arr[i]))
                if fetched.value < batch_size:
                    break
        finally:
            _com_release(enum_ptr)
        return ids

    def list_devices(self) -> list[MtpDeviceInfo]:
        self._init_com()
        mgr = self._co_create(_CLSID_PORTABLE_DEVICE_MANAGER, _IID_IPORTABLE_DEVICE_MANAGER)
        try:
            devices = []
            for dev_id in self._list_device_ids(mgr):
                # slots: 5=GetDeviceFriendlyName, 6=GetDeviceDescription, 7=GetDeviceManufacturer
                friendly = self._mgr_get_string(mgr, 5, dev_id)
                desc = self._mgr_get_string(mgr, 6, dev_id)
                mfr = self._mgr_get_string(mgr, 7, dev_id)
                devices.append(
                    MtpDeviceInfo(
                        device_id=dev_id,
                        manufacturer=mfr,
                        model=desc,
                        friendly_name=friendly or desc,
                    )
                )
            return devices
        finally:
            _com_release(mgr)
            if not self._device:
                self._uninit_com()

    def open(self, device_id: str | None = None) -> MtpDeviceInfo:
        self.close()
        self._init_com()
        client_info = None
        try:
            self._mgr = self._co_create(_CLSID_PORTABLE_DEVICE_MANAGER, _IID_IPORTABLE_DEVICE_MANAGER)
            dev_ids = self._list_device_ids(self._mgr)
            if not dev_ids:
                raise MtpNoDeviceError("Подключённый MTP-ридер не найден.")
            target_id = device_id if (device_id and device_id in dev_ids) else (dev_ids[0] if not device_id else "")
            if not target_id:
                raise MtpNoDeviceError(f"MTP-устройство {device_id} не найдено.")

            client_info = self._build_client_info()
            self._device = self._co_create(_CLSID_PORTABLE_DEVICE_FTM, _IID_IPORTABLE_DEVICE)
            # IPortableDevice::Open (slot 3)
            open_fn = _com_vtable_fn(self._device, 3, ctypes.c_long, ctypes.c_wchar_p, ctypes.c_void_p)
            hr = open_fn(self._device, target_id, client_info)
            if hr < 0:
                raise MtpDeviceBusyError(
                    f"Не удалось открыть WPD-устройство (HRESULT=0x{hr & 0xFFFFFFFF:08X})."
                )
            self._device_id = target_id
            # IPortableDevice::Content (slot 5)
            content_ptr = ctypes.c_void_p()
            hr = _com_vtable_fn(self._device, 5, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(
                self._device, ctypes.byref(content_ptr)
            )
            if hr < 0 or not content_ptr.value:
                raise MtpOperationError("Не удалось получить IPortableDeviceContent.")
            self._content = content_ptr
            # IPortableDeviceContent::Properties (slot 4)
            props_ptr = ctypes.c_void_p()
            hr = _com_vtable_fn(self._content, 4, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(
                self._content, ctypes.byref(props_ptr)
            )
            if hr < 0 or not props_ptr.value:
                raise MtpOperationError("Не удалось получить IPortableDeviceProperties.")
            self._properties = props_ptr
            return self.get_device_info()
        except Exception:
            self.close()
            raise
        finally:
            _com_release(client_info)

    def close(self) -> None:
        if self._device and self._device.value:
            try:
                # PortableDeviceApi.h: IPortableDevice::Close (slot 8; slot 9 is Advise)
                _com_vtable_fn(self._device, 8, ctypes.c_long)(self._device)
            except Exception:
                pass
        _com_release(self._properties)
        _com_release(self._content)
        _com_release(self._device)
        _com_release(self._mgr)
        self._properties = None
        self._content = None
        self._device = None
        self._mgr = None
        self._device_id = ""
        self._uninit_com()

    def get_device_info(self) -> MtpDeviceInfo:
        if not self._device or not self._content or not self._properties:
            raise MtpOperationError("WPD-сессия не открыта.")
        friendly = self._mgr_get_string(self._mgr, 5, self._device_id) if self._mgr else ""
        model = self._mgr_get_string(self._mgr, 6, self._device_id) if self._mgr else ""
        mfr = self._mgr_get_string(self._mgr, 7, self._device_id) if self._mgr else ""
        dev_props = self._get_values(_WPD_DEVICE_OBJECT_ID, [_WPD_DEVICE_SERIAL_NUMBER])
        serial = str(dev_props.get(0) or "")

        storages = []
        for oid in self._enum_object_ids(_WPD_DEVICE_OBJECT_ID):
            meta = self._get_values(
                oid,
                [
                    _WPD_OBJECT_CONTENT_TYPE,
                    _WPD_FUNCTIONAL_OBJECT_CATEGORY,
                    _WPD_OBJECT_NAME,
                    _WPD_STORAGE_DESCRIPTION,
                    _WPD_STORAGE_CAPACITY,
                    _WPD_STORAGE_FREE_SPACE_IN_BYTES,
                ],
            )
            ctype = str(meta.get(0) or "")
            cat = str(meta.get(1) or "")
            if ctype == _WPD_CONTENT_TYPE_FUNCTIONAL_OBJECT and (not cat or cat == _WPD_FUNCTIONAL_CATEGORY_STORAGE):
                desc = str(meta.get(3) or meta.get(2) or "Internal Storage")
                storages.append(
                    MtpStorageInfo(
                        storage_id=oid,
                        description=desc,
                        max_capacity=int(meta.get(4) or 0),
                        free_space=int(meta.get(5) or 0),
                    )
                )

        return MtpDeviceInfo(
            device_id=self._device_id,
            manufacturer=mfr,
            model=model,
            serial=serial,
            friendly_name=friendly or model,
            storages=tuple(storages),
        )

    def iter_children(self, storage_id: str, parent_id: str | None) -> list[MtpEntry]:
        if not self._content or not self._properties:
            raise MtpOperationError("WPD-сессия не открыта.")
        container_id = parent_id or storage_id
        entries: list[MtpEntry] = []
        for oid in self._enum_object_ids(container_id):
            meta = self._get_values(
                oid,
                [
                    _WPD_OBJECT_ORIGINAL_FILE_NAME,
                    _WPD_OBJECT_NAME,
                    _WPD_OBJECT_CONTENT_TYPE,
                    _WPD_OBJECT_SIZE,
                    _WPD_OBJECT_DATE_MODIFIED,
                ],
            )
            name = str(meta.get(0) or meta.get(1) or oid)
            ctype = str(meta.get(2) or "")
            is_dir = ctype in (_WPD_CONTENT_TYPE_FOLDER, _WPD_CONTENT_TYPE_FUNCTIONAL_OBJECT)
            size = 0 if is_dir else int(meta.get(3) or 0)
            mod_ts = meta.get(4) if isinstance(meta.get(4), int) else None
            entries.append(
                MtpEntry(
                    object_id=oid,
                    parent_id="" if container_id == storage_id else container_id,
                    storage_id=storage_id,
                    name=name,
                    path=name,
                    is_dir=is_dir,
                    size=size,
                    modified_ts=mod_ts,
                    extension=_entry_extension(name, is_dir),
                )
            )
        return entries

    def delete_object(self, object_id: str, recursive: bool = False, storage_id: str | None = None) -> None:
        if not self._content:
            raise MtpOperationError("WPD-сессия не открыта.")
        col = self._co_create(
            _CLSID_PORTABLE_DEVICE_PROPVARIANT_COLLECTION, _IID_IPORTABLE_DEVICE_PROPVARIANT_COLLECTION
        )
        try:
            pv = _PROPVARIANT()
            pv.vt = _VT_LPWSTR
            pv.val.pwszVal = object_id
            # IPortableDevicePropVariantCollection::Add (slot 5)
            _com_vtable_fn(col, 5, ctypes.c_long, ctypes.POINTER(_PROPVARIANT))(col, ctypes.byref(pv))
            # IPortableDeviceContent::Delete (slot 8)
            options = _PORTABLE_DEVICE_DELETE_WITH_RECURSION if recursive else _PORTABLE_DEVICE_DELETE_NO_RECURSION
            hr = _com_vtable_fn(
                self._content, 8, ctypes.c_long, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_void_p
            )(self._content, options, col, None)
            if hr < 0:
                raise MtpOperationError(
                    f"Не удалось удалить WPD-объект {object_id} (HRESULT=0x{hr & 0xFFFFFFFF:08X})"
                )
        finally:
            _com_release(col)

    def download_file(
        self,
        object_id: str,
        dest_path: str,
        progress_cb: Callable[[int, int], bool | None] | None = None,
    ) -> str:
        if not self._content:
            raise MtpOperationError("WPD-сессия не открыта.")
        abs_dest = os.path.abspath(dest_path)
        os.makedirs(os.path.dirname(abs_dest), exist_ok=True)
        res_ptr = ctypes.c_void_p()
        stream_ptr = ctypes.c_void_p()
        try:
            # IPortableDeviceContent::Transfer (slot 5)
            hr = _com_vtable_fn(self._content, 5, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(
                self._content, ctypes.byref(res_ptr)
            )
            if hr < 0 or not res_ptr.value:
                raise MtpOperationError("Не удалось получить IPortableDeviceResources.")
            # PortableDeviceApi.h: IPortableDeviceResources::GetStream (slot 5; slot 4 is GetResourceAttributes)
            buf_size = ctypes.c_uint32(0)
            hr = _com_vtable_fn(
                res_ptr,
                5,
                ctypes.c_long,
                ctypes.c_wchar_p,
                ctypes.POINTER(_PROPERTYKEY),
                ctypes.c_uint32,
                ctypes.POINTER(ctypes.c_uint32),
                ctypes.POINTER(ctypes.c_void_p),
            )(res_ptr, object_id, ctypes.byref(_WPD_RESOURCE_DEFAULT), _STGM_READ, ctypes.byref(buf_size), ctypes.byref(stream_ptr))
            if hr < 0 or not stream_ptr.value:
                raise MtpOperationError(f"Не удалось открыть поток чтения WPD для {object_id}.")

            meta = self._get_values(object_id, [_WPD_OBJECT_SIZE])
            total = int(meta.get(0) or 0)
            chunk_len = max(65536, int(buf_size.value or 65536))
            buf = (ctypes.c_ubyte * chunk_len)()
            # ISequentialStream::Read (slot 3)
            read_fn = _com_vtable_fn(
                stream_ptr, 3, ctypes.c_long, ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32)
            )
            written = 0
            with open(abs_dest, "wb") as fh:
                while True:
                    nread = ctypes.c_uint32(0)
                    hr = read_fn(stream_ptr, buf, chunk_len, ctypes.byref(nread))
                    if hr < 0:
                        raise MtpOperationError(f"Ошибка чтения WPD-потока (HRESULT=0x{hr & 0xFFFFFFFF:08X})")
                    if nread.value == 0:
                        break
                    fh.write(bytes(buf[: nread.value]))
                    written += nread.value
                    if progress_cb is not None and progress_cb(written, total) is False:
                        raise MtpCancelledError("Скачивание файла с MTP-устройства отменено.")
            return abs_dest
        except Exception:
            if os.path.isfile(abs_dest):
                try:
                    os.remove(abs_dest)
                except OSError:
                    pass
            raise
        finally:
            _com_release(stream_ptr)
            _com_release(res_ptr)

    def create_folder(self, name: str, parent_id: str | None, storage_id: str) -> str:
        if not self._content:
            raise MtpOperationError("WPD-сессия не открыта.")
        vals = self._co_create(_CLSID_PORTABLE_DEVICE_VALUES, _IID_IPORTABLE_DEVICE_VALUES)
        created_id = ctypes.c_void_p()
        try:
            # PortableDeviceTypes.h: SetValue (slot 5), SetStringValue (slot 7)
            set_val = _com_vtable_fn(vals, 5, ctypes.c_long, ctypes.POINTER(_PROPERTYKEY), ctypes.POINTER(_PROPVARIANT))
            set_str = _com_vtable_fn(vals, 7, ctypes.c_long, ctypes.POINTER(_PROPERTYKEY), ctypes.c_wchar_p)
            folder_guid = _GUID.from_str(_WPD_CONTENT_TYPE_FOLDER)
            set_str(vals, ctypes.byref(_WPD_OBJECT_PARENT_ID), parent_id or storage_id)
            set_str(vals, ctypes.byref(_WPD_OBJECT_NAME), name)
            set_str(vals, ctypes.byref(_WPD_OBJECT_ORIGINAL_FILE_NAME), name)
            pv_guid = _PROPVARIANT()
            pv_guid.vt = _VT_CLSID
            pv_guid.val.puuid = ctypes.pointer(folder_guid)
            set_val(vals, ctypes.byref(_WPD_OBJECT_CONTENT_TYPE), ctypes.byref(pv_guid))
            # IPortableDeviceContent::CreateObjectWithPropertiesOnly (slot 6)
            hr = _com_vtable_fn(
                self._content, 6, ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)
            )(self._content, vals, ctypes.byref(created_id))
            if hr < 0 or not created_id.value:
                raise MtpOperationError(
                    f"Не удалось создать папку '{name}' на WPD-устройстве (HRESULT=0x{hr & 0xFFFFFFFF:08X})"
                )
            try:
                return ctypes.wstring_at(created_id.value)
            finally:
                self._ole32.CoTaskMemFree(created_id)
        finally:
            _com_release(vals)

    def upload_file(
        self,
        local_path: str,
        filename: str,
        parent_id: str | None,
        storage_id: str,
        progress_cb: Callable[[int, int], bool | None] | None = None,
    ) -> str:
        if not self._content:
            raise MtpOperationError("WPD-сессия не открыта.")
        abs_src = os.path.abspath(local_path)
        if not os.path.isfile(abs_src):
            raise FileNotFoundError(f"Файл для отправки не найден: {abs_src}")
        file_size = os.path.getsize(abs_src)

        vals = self._co_create(_CLSID_PORTABLE_DEVICE_VALUES, _IID_IPORTABLE_DEVICE_VALUES)
        stream_ptr = ctypes.c_void_p()
        data_stream_ptr = ctypes.c_void_p()
        try:
            # PortableDeviceTypes.h: SetValue (slot 5), SetStringValue (slot 7), SetUnsignedLargeIntegerValue (slot 13)
            set_val = _com_vtable_fn(vals, 5, ctypes.c_long, ctypes.POINTER(_PROPERTYKEY), ctypes.POINTER(_PROPVARIANT))
            set_str = _com_vtable_fn(vals, 7, ctypes.c_long, ctypes.POINTER(_PROPERTYKEY), ctypes.c_wchar_p)
            set_u64 = _com_vtable_fn(vals, 13, ctypes.c_long, ctypes.POINTER(_PROPERTYKEY), ctypes.c_uint64)

            set_str(vals, ctypes.byref(_WPD_OBJECT_PARENT_ID), parent_id or storage_id)
            set_str(vals, ctypes.byref(_WPD_OBJECT_NAME), filename)
            set_str(vals, ctypes.byref(_WPD_OBJECT_ORIGINAL_FILE_NAME), filename)
            set_u64(vals, ctypes.byref(_WPD_OBJECT_SIZE), int(file_size))

            file_guid = _GUID.from_str(_WPD_CONTENT_TYPE_GENERIC_FILE)
            pv_guid = _PROPVARIANT()
            pv_guid.vt = _VT_CLSID
            pv_guid.val.puuid = ctypes.pointer(file_guid)
            set_val(vals, ctypes.byref(_WPD_OBJECT_CONTENT_TYPE), ctypes.byref(pv_guid))

            # PortableDeviceApi.h: IPortableDeviceContent::CreateObjectWithPropertiesAndData (slot 7)
            opt_buf_size = ctypes.c_uint32(0)
            hr = _com_vtable_fn(
                self._content,
                7,
                ctypes.c_long,
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_void_p),
                ctypes.POINTER(ctypes.c_uint32),
                ctypes.POINTER(ctypes.c_void_p),
            )(self._content, vals, ctypes.byref(stream_ptr), ctypes.byref(opt_buf_size), None)
            if hr < 0 or not stream_ptr.value:
                raise MtpOperationError(
                    f"Не удалось начать отправку файла '{filename}' на WPD-устройство (HRESULT=0x{hr & 0xFFFFFFFF:08X})"
                )

            chunk_len = max(65536, int(opt_buf_size.value or 65536))
            # ISequentialStream::Write (slot 4), IStream::Commit (slot 8)
            write_fn = _com_vtable_fn(
                stream_ptr, 4, ctypes.c_long, ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32)
            )
            commit_fn = _com_vtable_fn(stream_ptr, 8, ctypes.c_long, ctypes.c_uint32)

            sent = 0
            with open(abs_src, "rb") as fh:
                while True:
                    chunk = fh.read(chunk_len)
                    if not chunk:
                        break
                    c_buf = (ctypes.c_ubyte * len(chunk)).from_buffer_copy(chunk)
                    written = ctypes.c_uint32(0)
                    hr = write_fn(stream_ptr, c_buf, len(chunk), ctypes.byref(written))
                    if hr < 0:
                        raise MtpOperationError(
                            f"Ошибка записи WPD-потока для '{filename}' (HRESULT=0x{hr & 0xFFFFFFFF:08X})"
                        )
                    sent += int(written.value or len(chunk))
                    if progress_cb is not None and progress_cb(sent, file_size) is False:
                        raise MtpCancelledError("Отправка файла на MTP-устройство отменена.")

            hr = commit_fn(stream_ptr, 0)
            if hr < 0:
                raise MtpOperationError(
                    f"Ошибка фиксации WPD-потока для '{filename}' (HRESULT=0x{hr & 0xFFFFFFFF:08X})"
                )

            # IUnknown::QueryInterface (slot 0) -> IPortableDeviceDataStream::GetObjectID (slot 14)
            hr = _com_vtable_fn(
                stream_ptr, 0, ctypes.c_long, ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p)
            )(stream_ptr, ctypes.byref(_IID_IPORTABLE_DEVICE_DATA_STREAM), ctypes.byref(data_stream_ptr))
            if hr >= 0 and data_stream_ptr.value:
                oid_ptr = ctypes.c_void_p()
                hr_id = _com_vtable_fn(
                    data_stream_ptr, 14, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p)
                )(data_stream_ptr, ctypes.byref(oid_ptr))
                if hr_id >= 0 and oid_ptr.value:
                    try:
                        return ctypes.wstring_at(oid_ptr.value)
                    finally:
                        self._ole32.CoTaskMemFree(oid_ptr)
            return ""
        finally:
            _com_release(data_stream_ptr)
            _com_release(stream_ptr)
            _com_release(vals)


# =============================================================================
# Выбор бэкенда и высокоуровневый фасад MtpSession
# =============================================================================

def _create_default_backend() -> _BaseMtpBackend:
    if sys.platform == "darwin" or sys.platform.startswith("linux"):
        return _LibMtpBackend()
    if sys.platform == "win32":
        return _WpdBackend()
    return _UnsupportedMtpBackend()


def is_mtp_backend_available(backend: _BaseMtpBackend | None = None) -> tuple[bool, str]:
    """Проверяет доступность платформенного MTP-бэкенда без захвата устройства."""
    be = backend or _create_default_backend()
    return be.is_available()


def list_mtp_devices(
    backend: _BaseMtpBackend | None = None,
    lock_timeout: float = 5.0,
) -> list[MtpDeviceInfo]:
    """Возвращает список подключённых MTP-устройств под общей блокировкой ``DEVICE_SYNC_EXEC_LOCK``."""
    acquired = DEVICE_SYNC_EXEC_LOCK.acquire(timeout=max(0.0, float(lock_timeout)))
    if not acquired:
        raise MtpDeviceBusyError("MTP-устройство сейчас занято другой операцией синхронизации.")
    try:
        be = backend or _create_default_backend()
        return be.list_devices()
    finally:
        DEVICE_SYNC_EXEC_LOCK.release()


class MtpSession:
    """Контекстный менеджер для безопасной работы с MTP-ридером.

    Захватывает ``DEVICE_SYNC_EXEC_LOCK`` на время сессии и гарантированно
    освобождает USB-устройство и блокировку при выходе.
    """

    def __init__(
        self,
        device_id: str | None = None,
        lock_timeout: float = 5.0,
        backend: _BaseMtpBackend | None = None,
    ):
        self._requested_device_id = device_id
        self._lock_timeout = max(0.0, float(lock_timeout))
        self._backend = backend or _create_default_backend()
        self._lock_acquired = False
        self._is_open = False
        self._device_info: MtpDeviceInfo | None = None

    def __enter__(self) -> "MtpSession":
        self.open()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()

    def open(self) -> MtpDeviceInfo:
        if self._is_open and self._device_info is not None:
            return self._device_info
        if not DEVICE_SYNC_EXEC_LOCK.acquire(timeout=self._lock_timeout):
            raise MtpDeviceBusyError("MTP-устройство сейчас занято другой операцией синхронизации.")
        self._lock_acquired = True
        try:
            self._device_info = self._backend.open(device_id=self._requested_device_id)
            self._is_open = True
            return self._device_info
        except Exception:
            self.close()
            raise

    def close(self) -> None:
        try:
            self._backend.close()
        finally:
            self._is_open = False
            self._device_info = None
            if self._lock_acquired:
                self._lock_acquired = False
                DEVICE_SYNC_EXEC_LOCK.release()

    def _require_open(self) -> None:
        if not self._is_open:
            raise MtpOperationError("MTP-сессия не открыта. Используйте 'with MtpSession() as mtp:'.")

    def get_device_info(self, refresh: bool = False) -> MtpDeviceInfo:
        self._require_open()
        if refresh or self._device_info is None:
            self._device_info = self._backend.get_device_info()
        return self._device_info

    def _resolve_storage_id(self, storage_id: str | None = None) -> str:
        info = self.get_device_info()
        if not info.storages:
            raise MtpOperationError("На MTP-устройстве не найдено доступных накопителей (storage).")
        if storage_id:
            for st in info.storages:
                if st.storage_id == storage_id:
                    return st.storage_id
            raise MtpPathNotFoundError(f"Накопитель MTP '{storage_id}' не найден.")
        return info.storages[0].storage_id

    def find_entry_by_path(
        self,
        path: str,
        storage_id: str | None = None,
        cancel_event: threading.Event | None = None,
    ) -> MtpEntry | None:
        """Находит файл или папку по относительному пути (например, ``documents/books``)."""
        self._require_open()
        st_id = self._resolve_storage_id(storage_id)
        norm = normalize_mtp_path(path)
        if not norm:
            return None
        parts = norm.split("/")
        parent_id: str | None = None
        current_path = ""
        found: MtpEntry | None = None

        for idx, segment in enumerate(parts):
            _check_cancel(cancel_event)
            seg_key = unicodedata.normalize("NFC", segment).lower()
            children = self._backend.iter_children(st_id, parent_id)
            match = None
            for child in children:
                if unicodedata.normalize("NFC", child.name).lower() == seg_key:
                    match = child
                    break
            if match is None:
                return None
            current_path = f"{current_path}/{match.name}" if current_path else match.name
            found = MtpEntry(
                object_id=match.object_id,
                parent_id=match.parent_id,
                storage_id=st_id,
                name=match.name,
                path=current_path,
                is_dir=match.is_dir,
                size=match.size,
                modified_ts=match.modified_ts,
                extension=match.extension,
            )
            if idx < len(parts) - 1:
                if not match.is_dir:
                    return None
                parent_id = match.object_id
        return found

    def list_entries(
        self,
        root_path: str = "documents",
        recursive: bool = True,
        extensions: Iterable[str] | None = None,
        include_dirs: bool = True,
        storage_id: str | None = None,
        cancel_event: threading.Event | None = None,
    ) -> list[MtpEntry]:
        """Возвращает список файлов и папок внутри ``root_path`` на MTP-устройстве."""
        self._require_open()
        st_id = self._resolve_storage_id(storage_id)
        norm_root = normalize_mtp_path(root_path)
        norm_exts = _normalize_extensions(extensions)

        start_parent_id: str | None = None
        base_prefix = ""
        if norm_root:
            root_entry = self.find_entry_by_path(norm_root, storage_id=st_id, cancel_event=cancel_event)
            if root_entry is None:
                raise MtpPathNotFoundError(f"Папка '{norm_root}' не найдена на MTP-устройстве.")
            if not root_entry.is_dir:
                return [root_entry]
            start_parent_id = root_entry.object_id
            base_prefix = root_entry.path

        results: list[MtpEntry] = []
        queue: deque[tuple[str | None, str]] = deque([(start_parent_id, base_prefix)])

        while queue:
            _check_cancel(cancel_event)
            cur_parent, cur_prefix = queue.popleft()
            children = self._backend.iter_children(st_id, cur_parent)
            for child in children:
                _check_cancel(cancel_event)
                full_path = f"{cur_prefix}/{child.name}" if cur_prefix else child.name
                entry = MtpEntry(
                    object_id=child.object_id,
                    parent_id=child.parent_id,
                    storage_id=st_id,
                    name=child.name,
                    path=full_path,
                    is_dir=child.is_dir,
                    size=child.size,
                    modified_ts=child.modified_ts,
                    extension=child.extension,
                )
                if entry.is_dir:
                    if include_dirs:
                        results.append(entry)
                    # Не заходим внутрь служебных папок Kindle *.sdr при обходе дерева книг
                    if recursive and entry.extension not in MTP_SIDECAR_DIR_EXTENSIONS:
                        queue.append((entry.object_id, entry.path))
                else:
                    if norm_exts is None or entry.extension in norm_exts:
                        results.append(entry)

        results.sort(key=lambda e: (e.path.lower(), not e.is_dir))
        return results

    def list_books(
        self,
        root_path: str = "documents",
        recursive: bool = True,
        extensions: Iterable[str] = MTP_DEFAULT_BOOK_EXTENSIONS,
        storage_id: str | None = None,
        cancel_event: threading.Event | None = None,
    ) -> list[MtpBookItem]:
        """Возвращает книги на устройстве с привязкой соседних ``.apnx`` и папок ``.sdr``."""
        book_exts = _normalize_extensions(extensions) or MTP_DEFAULT_BOOK_EXTENSIONS
        all_entries = self.list_entries(
            root_path=root_path,
            recursive=recursive,
            extensions=None,
            include_dirs=True,
            storage_id=storage_id,
            cancel_event=cancel_event,
        )

        # Группируем по родительскому каталогу для точной привязки sidecar-файлов/папок
        sidecars_by_dir_stem: dict[tuple[str, str], list[MtpEntry]] = {}
        book_entries: list[MtpEntry] = []
        book_counts_by_dir_stem: dict[tuple[str, str], int] = {}

        for entry in all_entries:
            parent_dir = os.path.dirname(entry.path).lower()
            key = (parent_dir, _entry_stem_key(entry))
            if entry.is_dir:
                if entry.extension in MTP_SIDECAR_DIR_EXTENSIONS:
                    sidecars_by_dir_stem.setdefault(key, []).append(entry)
            elif entry.extension in book_exts:
                book_entries.append(entry)
                book_counts_by_dir_stem[key] = book_counts_by_dir_stem.get(key, 0) + 1
            elif entry.extension in MTP_SIDECAR_FILE_EXTENSIONS:
                sidecars_by_dir_stem.setdefault(key, []).append(entry)

        books: list[MtpBookItem] = []
        for entry in book_entries:
            key = (os.path.dirname(entry.path).lower(), _entry_stem_key(entry))
            # Не привязываем общий sidecar (.sdr/.apnx), если в папке несколько форматов с тем же именем
            sidecars = tuple(sidecars_by_dir_stem.get(key, ())) if book_counts_by_dir_stem.get(key, 0) == 1 else ()
            books.append(
                MtpBookItem(
                    entry=entry,
                    sidecars=sidecars,
                    match_key=normalize_book_match_key(entry.name),
                )
            )
        books.sort(key=lambda b: b.entry.path.lower())
        return books

    def delete_object(
        self,
        object_id: str,
        recursive: bool = False,
        storage_id: str | None = None,
    ) -> None:
        """Удаляет файл или папку по ``object_id``."""
        self._require_open()
        st_id = self._resolve_storage_id(storage_id)
        self._backend.delete_object(object_id, recursive=recursive, storage_id=st_id)

    def delete_book(self, book: MtpBookItem, include_sidecars: bool = True) -> list[str]:
        """Удаляет книгу и (опционально) её sidecar-файлы/папки (``.apnx``, ``.sdr``).

        Возвращает список ``object_id`` успешно удалённых объектов.
        """
        self._require_open()
        deleted: list[str] = []
        self._backend.delete_object(
            book.entry.object_id, recursive=False, storage_id=book.entry.storage_id
        )
        deleted.append(book.entry.object_id)

        if include_sidecars:
            for sc in book.sidecars:
                try:
                    self._backend.delete_object(
                        sc.object_id, recursive=sc.is_dir, storage_id=sc.storage_id
                    )
                    deleted.append(sc.object_id)
                except MtpError as e:
                    logger.warning("Не удалось удалить sidecar '%s': %s", sc.path, e)
        return deleted

    def download_file(
        self,
        object_id: str,
        dest_path: str,
        progress_cb: Callable[[int, int], bool | None] | None = None,
    ) -> str:
        """Скачивает файл с MTP-устройства на локальный диск."""
        self._require_open()
        return self._backend.download_file(object_id, dest_path, progress_cb=progress_cb)

    def create_folder(
        self,
        name: str,
        parent_path: str = "",
        storage_id: str | None = None,
    ) -> str:
        """Создаёт папку внутри ``parent_path`` (или в корне накопителя) и возвращает её ``object_id``."""
        self._require_open()
        clean_name = str(name or "").strip().strip("/\\")
        if not clean_name:
            raise ValueError("Имя создаваемой папки не может быть пустым.")
        st_id = self._resolve_storage_id(storage_id)
        parent_id: str | None = None
        norm_parent = normalize_mtp_path(parent_path)
        if norm_parent:
            parent_entry = self.find_entry_by_path(norm_parent, storage_id=st_id)
            if parent_entry is None or not parent_entry.is_dir:
                raise MtpPathNotFoundError(f"Родительская папка '{norm_parent}' не найдена на MTP-устройстве.")
            parent_id = parent_entry.object_id
        return self._backend.create_folder(clean_name, parent_id=parent_id, storage_id=st_id)

    def ensure_folder_path(
        self,
        path: str,
        storage_id: str | None = None,
        cancel_event: threading.Event | None = None,
    ) -> MtpEntry | None:
        """Гарантирует существование вложенного пути папок (например ``documents/books``) на MTP-устройстве."""
        self._require_open()
        st_id = self._resolve_storage_id(storage_id)
        norm = normalize_mtp_path(path)
        if not norm:
            return None
        parts = norm.split("/")
        parent_id: str | None = None
        current_path = ""
        last_entry: MtpEntry | None = None

        for segment in parts:
            _check_cancel(cancel_event)
            seg_key = unicodedata.normalize("NFC", segment).lower()
            children = self._backend.iter_children(st_id, parent_id)
            match = None
            for child in children:
                if unicodedata.normalize("NFC", child.name).lower() == seg_key:
                    match = child
                    break
            if match is None:
                new_id = self._backend.create_folder(segment, parent_id=parent_id, storage_id=st_id)
                current_path = f"{current_path}/{segment}" if current_path else segment
                last_entry = MtpEntry(
                    object_id=new_id,
                    parent_id=parent_id or "",
                    storage_id=st_id,
                    name=segment,
                    path=current_path,
                    is_dir=True,
                )
                parent_id = new_id
            else:
                if not match.is_dir:
                    raise MtpOperationError(f"Путь '{current_path}/{match.name}' на MTP-устройстве является файлом, а не папкой.")
                current_path = f"{current_path}/{match.name}" if current_path else match.name
                last_entry = MtpEntry(
                    object_id=match.object_id,
                    parent_id=match.parent_id,
                    storage_id=st_id,
                    name=match.name,
                    path=current_path,
                    is_dir=True,
                    size=0,
                    modified_ts=match.modified_ts,
                    extension=match.extension,
                )
                parent_id = match.object_id
        return last_entry

    def upload_file(
        self,
        local_path: str,
        target_folder_path: str = "documents/books",
        filename: str | None = None,
        overwrite: bool = True,
        storage_id: str | None = None,
        progress_cb: Callable[[int, int], bool | None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> str:
        """Загружает локальный файл в папку ``target_folder_path`` на MTP-устройстве."""
        self._require_open()
        _check_cancel(cancel_event)
        abs_src = os.path.abspath(local_path)
        if not os.path.isfile(abs_src):
            raise FileNotFoundError(f"Файл для отправки не найден: {abs_src}")
        target_name = str(filename or os.path.basename(abs_src)).strip()
        if not target_name:
            raise ValueError("Имя загружаемого файла не может быть пустым.")

        st_id = self._resolve_storage_id(storage_id)
        norm_folder = normalize_mtp_path(target_folder_path)
        parent_id: str | None = None
        if norm_folder:
            folder_entry = self.ensure_folder_path(norm_folder, storage_id=st_id, cancel_event=cancel_event)
            parent_id = folder_entry.object_id if folder_entry is not None else None

        if overwrite:
            name_key = unicodedata.normalize("NFC", target_name).lower()
            for child in self._backend.iter_children(st_id, parent_id):
                if not child.is_dir and unicodedata.normalize("NFC", child.name).lower() == name_key:
                    self._backend.delete_object(child.object_id, recursive=False, storage_id=st_id)
                    break

        def _wrapped_prog(sent: int, total: int) -> bool | None:
            if cancel_event is not None and cancel_event.is_set():
                return False
            if progress_cb is not None:
                return progress_cb(sent, total)
            return None

        return self._backend.upload_file(
            abs_src,
            target_name,
            parent_id=parent_id,
            storage_id=st_id,
            progress_cb=_wrapped_prog if (progress_cb is not None or cancel_event is not None) else None,
        )
