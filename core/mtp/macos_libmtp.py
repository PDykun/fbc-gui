"""macOS/Linux MTP-бэкенд поверх libmtp через ctypes (ABI libmtp 1.1.x)."""

from __future__ import annotations

import ctypes
import ctypes.util
import os
import re
import sys
import tempfile
import threading
from collections.abc import Callable

from core.fs_utils import atomic_replace
from core.mtp.models import (
    MtpCancelledError,
    MtpDeviceBusyError,
    MtpDeviceInfo,
    MtpEntry,
    MtpNoDeviceError,
    MtpOperationError,
    MtpStorageInfo,
    MtpUnavailableError,
    _BaseMtpBackend,
    _entry_extension,
    logger,
)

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
_LIBMTP_PATCH_MIN_VERSION = (1, 1, 0)
_LIBMTP_PATCH_MAX_VERSION = (1, 1, 99)
_LIBMTP_VERSION_PATH_RE = re.compile(r"libmtp[/\\](\d+)\.(\d+)\.(\d+)")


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
        self._libmtp_version: tuple[int, int, int] | None = None
        self._has_get_children = False
        self._has_free_memory = False
        self._dev_ptr = None
        self._device_id = ""
        self._opened_raw_meta: tuple[int, int, int, int] | None = None

    @staticmethod
    def _detect_libmtp_version(lib_path: str | None) -> tuple[int, int, int] | None:
        if not lib_path:
            return None
        for candidate in (lib_path, os.path.realpath(lib_path)):
            m = _LIBMTP_VERSION_PATH_RE.search(str(candidate))
            if m:
                return (int(m.group(1)), int(m.group(2)), int(m.group(3)))
        return None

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
        self._libmtp_version = self._detect_libmtp_version(lib_path)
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

        def _probe_serial(idx: int) -> str:
            cand = raw_ptr[idx]
            c_vid = int(cand.device_entry.vendor_id)
            c_pid = int(cand.device_entry.product_id)
            c_bus = int(cand.bus_location)
            c_devnum = int(cand.devnum)
            cand.device_entry.device_flags &= ~_LIBMTP_DEVICE_FLAG_FORCE_RESET_ON_CLOSE
            probe_dev = lib.LIBMTP_Open_Raw_Device_Uncached(ctypes.byref(cand))
            if not probe_dev:
                return ""
            try:
                self._clear_force_reset_on_close(
                    probe_dev, c_vid, c_pid, c_bus, c_devnum, libmtp_version=self._libmtp_version
                )
                return self._take_c_string(lib.LIBMTP_Get_Serialnumber(probe_dev))
            except Exception:
                return ""
            finally:
                try:
                    self._clear_force_reset_on_close(
                        probe_dev, c_vid, c_pid, c_bus, c_devnum, libmtp_version=self._libmtp_version
                    )
                    lib.LIBMTP_Release_Device(probe_dev)
                except Exception:
                    pass

        target_idx = 0
        try:
            if device_id:
                found_idx = self._match_raw_device_index(
                    raw_ptr, count.value, device_id, serial_probe=_probe_serial
                )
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
                self._clear_force_reset_on_close(
                    dev_ptr, vid, pid, bus, devnum, libmtp_version=self._libmtp_version
                )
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
    def _match_raw_device_index(
        cls,
        raw_ptr,
        count: int,
        device_id: str,
        serial_probe: Callable[[int], str] | None = None,
    ) -> int | None:
        """Находит индекс устройства по точному libmtp-ID или по VID:PID[:serial] из macOS ioreg-ID."""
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
                candidates = [
                    idx
                    for idx in range(count)
                    if int(raw_ptr[idx].device_entry.vendor_id) == req_vid
                    and int(raw_ptr[idx].device_entry.product_id) == req_pid
                ]
                if not candidates:
                    return None
                if len(candidates) == 1:
                    return candidates[0]
                req_hint = ":".join(parts[3:]).strip()
                if req_hint and serial_probe is not None:
                    req_low = req_hint.lower()
                    for idx in candidates:
                        probed = str(serial_probe(idx) or "").strip()
                        if probed and probed.lower() == req_low:
                            return idx
                    logger.warning(
                        "Обнаружено %d устройств с VID:PID %04x:%04x, но ни одно не совпало по serial '%s'",
                        len(candidates),
                        req_vid,
                        req_pid,
                        req_hint,
                    )
                    return None
                return candidates[0]
        return None

    @staticmethod
    def _clear_force_reset_on_close(
        dev_ptr,
        vid: int,
        pid: int,
        bus: int,
        devnum: int,
        *,
        libmtp_version: tuple[int, int, int] | None = None,
    ) -> bool:
        """Снимает бит DEVICE_FLAG_FORCE_RESET_ON_CLOSE в PTP_USB.rawdevice, чтобы закрытие не делало USB reset."""
        if os.environ.get("FBC_DISABLE_LIBMTP_RESET_PATCH", "").strip().lower() in ("1", "true", "yes", "on"):
            logger.debug("Патч PTP_USB FORCE_RESET_ON_CLOSE отключён через FBC_DISABLE_LIBMTP_RESET_PATCH")
            return False
        if libmtp_version is None or not (
            _LIBMTP_PATCH_MIN_VERSION <= libmtp_version <= _LIBMTP_PATCH_MAX_VERSION
        ):
            ver_label = "unknown" if libmtp_version is None else ".".join(str(x) for x in libmtp_version)
            logger.warning(
                "Версия libmtp %s не определена или вне проверенного диапазона %s..%s; пропуск патча PTP_USB (0x58)",
                ver_label,
                ".".join(str(x) for x in _LIBMTP_PATCH_MIN_VERSION),
                ".".join(str(x) for x in _LIBMTP_PATCH_MAX_VERSION),
            )
            return False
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
                self._clear_force_reset_on_close(
                    self._dev_ptr, *self._opened_raw_meta, libmtp_version=self._libmtp_version
                )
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
        try:
            while node:
                cur = node
                node = cur.contents.next
                try:
                    entries.append(self._file_struct_to_entry(cur.contents))
                finally:
                    lib.LIBMTP_destroy_file_t(cur)
        finally:
            while node:
                cur = node
                node = cur.contents.next
                lib.LIBMTP_destroy_file_t(cur)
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
        parent_dir = os.path.dirname(abs_dest) or "."
        os.makedirs(parent_dir, exist_ok=True)
        cancelled = [False]
        c_cb = _LIBMTP_PROGRESS_CB(0)
        if progress_cb is not None:
            def _wrapped(sent, total, _data):
                if progress_cb(int(sent), int(total)) is False:
                    cancelled[0] = True
                    return 1
                return 0
            c_cb = _LIBMTP_PROGRESS_CB(_wrapped)
        fd, tmp_path = tempfile.mkstemp(prefix=".fbc_mtp_dl_", dir=parent_dir)
        os.close(fd)
        try:
            rc = lib.LIBMTP_Get_File_To_File(dev, int(object_id), tmp_path.encode("utf-8"), c_cb, None)
            if cancelled[0]:
                raise MtpCancelledError("Скачивание файла с MTP-устройства отменено.")
            if rc != 0:
                raise MtpOperationError(f"Не удалось скачать MTP-объект {object_id} (libmtp rc={rc})")
            atomic_replace(tmp_path, abs_dest)
            tmp_path = ""
            return abs_dest
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass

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


