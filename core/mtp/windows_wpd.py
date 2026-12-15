"""Windows MTP-бэкенд поверх Windows Portable Devices (WPD) COM API через ctypes."""

from __future__ import annotations

import ctypes
import os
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
    def from_str(cls, text: str) -> _GUID:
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
            _ = ctypes.oledll.ole32  # type: ignore[attr-defined]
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
        try:
            for i in range(count.value):
                if arr[i]:
                    result.append(ctypes.wstring_at(arr[i]))
        finally:
            for j in range(count.value):
                if arr[j]:
                    self._ole32.CoTaskMemFree(ctypes.c_void_p(arr[j]))
        return result

    def _build_client_info(self) -> ctypes.c_void_p:
        vals = self._co_create(_CLSID_PORTABLE_DEVICE_VALUES, _IID_IPORTABLE_DEVICE_VALUES)
        try:
            # PortableDeviceTypes.h: IPortableDeviceValues::SetStringValue (slot 7), SetUnsignedIntegerValue (slot 9)
            set_str = _com_vtable_fn(vals, 7, ctypes.c_long, ctypes.POINTER(_PROPERTYKEY), ctypes.c_wchar_p)
            set_u32 = _com_vtable_fn(vals, 9, ctypes.c_long, ctypes.POINTER(_PROPERTYKEY), ctypes.c_uint32)
            set_str(vals, ctypes.byref(_WPD_CLIENT_NAME), "FBC GUI")
            set_u32(vals, ctypes.byref(_WPD_CLIENT_MAJOR_VERSION), 2)
            set_u32(vals, ctypes.byref(_WPD_CLIENT_MINOR_VERSION), 14)
            set_u32(vals, ctypes.byref(_WPD_CLIENT_REVISION), 0)
            return vals
        except Exception:
            _com_release(vals)
            raise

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
                try:
                    for i in range(fetched.value):
                        if arr[i]:
                            ids.append(ctypes.wstring_at(arr[i]))
                finally:
                    for j in range(fetched.value):
                        if arr[j]:
                            self._ole32.CoTaskMemFree(ctypes.c_void_p(arr[j]))
                if fetched.value < batch_size:
                    break
        finally:
            _com_release(enum_ptr)
        return ids

    def list_devices(self) -> list[MtpDeviceInfo]:
        self._init_com()
        mgr = None
        try:
            mgr = self._co_create(_CLSID_PORTABLE_DEVICE_MANAGER, _IID_IPORTABLE_DEVICE_MANAGER)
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
            _com_release(client_info)
            client_info = None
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
        dest_dir = os.path.dirname(abs_dest) or "."
        os.makedirs(dest_dir, exist_ok=True)
        res_ptr = ctypes.c_void_p()
        stream_ptr = ctypes.c_void_p()
        tmp_path = ""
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
            fd, tmp_path = tempfile.mkstemp(prefix=".fbc_wpd_dl_", suffix=".tmp", dir=dest_dir)
            with os.fdopen(fd, "wb") as fh:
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
            atomic_replace(tmp_path, abs_dest)
            tmp_path = ""
            return abs_dest
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass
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

            def _ensure_data_stream() -> ctypes.c_void_p | None:
                if data_stream_ptr.value:
                    return data_stream_ptr
                if not stream_ptr.value:
                    return None
                # IUnknown::QueryInterface (slot 0) -> IPortableDeviceDataStream
                hr_qi = _com_vtable_fn(
                    stream_ptr, 0, ctypes.c_long, ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p)
                )(stream_ptr, ctypes.byref(_IID_IPORTABLE_DEVICE_DATA_STREAM), ctypes.byref(data_stream_ptr))
                if hr_qi >= 0 and data_stream_ptr.value:
                    return data_stream_ptr
                return None

            committed = False
            try:
                sent = 0
                with open(abs_src, "rb") as fh:
                    while True:
                        chunk = fh.read(chunk_len)
                        if not chunk:
                            break
                        chunk_mv = memoryview(chunk)
                        offset = 0
                        while offset < len(chunk):
                            remaining = len(chunk) - offset
                            c_buf = (ctypes.c_ubyte * remaining).from_buffer_copy(chunk_mv[offset:])
                            written = ctypes.c_uint32(0)
                            hr = write_fn(stream_ptr, c_buf, remaining, ctypes.byref(written))
                            if hr < 0:
                                raise MtpOperationError(
                                    f"Ошибка записи WPD-потока для '{filename}' (HRESULT=0x{hr & 0xFFFFFFFF:08X})"
                                )
                            step = int(written.value)
                            if step <= 0:
                                raise MtpOperationError(
                                    f"WPD-поток записал 0 байт для '{filename}' (осталось {remaining} байт)"
                                )
                            offset += step
                            sent += step
                            if progress_cb is not None and progress_cb(sent, file_size) is False:
                                raise MtpCancelledError("Отправка файла на MTP-устройство отменена.")

                hr = commit_fn(stream_ptr, 0)
                if hr < 0:
                    raise MtpOperationError(
                        f"Ошибка фиксации WPD-потока для '{filename}' (HRESULT=0x{hr & 0xFFFFFFFF:08X})"
                    )
                committed = True
            except Exception:
                if stream_ptr.value and not committed:
                    try:
                        ds = _ensure_data_stream()
                        if ds is not None:
                            # IPortableDeviceDataStream::Cancel (slot 15)
                            _com_vtable_fn(ds, 15, ctypes.c_long)(ds)
                    except Exception:
                        pass
                raise

            # IPortableDeviceDataStream::GetObjectID (slot 14)
            ds = _ensure_data_stream()
            if ds is not None:
                oid_ptr = ctypes.c_void_p()
                hr_id = _com_vtable_fn(
                    ds, 14, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p)
                )(ds, ctypes.byref(oid_ptr))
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


