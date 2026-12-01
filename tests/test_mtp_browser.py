import os
import sys
import tempfile
import threading
import unicodedata
import unittest

from core.device_sync import DEVICE_SYNC_EXEC_LOCK
from core.mtp_browser import (
    MtpCancelledError,
    MtpDeviceBusyError,
    MtpDeviceInfo,
    MtpEntry,
    MtpPathNotFoundError,
    MtpSession,
    MtpStorageInfo,
    _BaseMtpBackend,
    _entry_extension,
    _ole_date_to_unix_ts,
    is_mtp_backend_available,
    list_mtp_devices,
    normalize_book_match_key,
    normalize_mtp_path,
)


class _FakeMtpBackend(_BaseMtpBackend):
    """Автономный in-memory MTP-бэкенд для тестирования MtpSession без физического ридера."""

    backend_name = "fake"

    def __init__(self, tree=None, payloads=None):
        self.opened = False
        self.closed = False
        self.deleted_calls = []
        self.created_folders = []
        self._next_id = 9000
        self._storage = MtpStorageInfo(
            storage_id="st-1",
            description="Internal Storage",
            max_capacity=16 * 1024**3,
            free_space=10 * 1024**3,
        )
        self._device_info = MtpDeviceInfo(
            device_id="fake:kindle-pw12",
            manufacturer="Amazon",
            model="Kindle Paperwhite",
            serial="G000TEST1234",
            friendly_name="Kindle Paperwhite 12",
            storages=(self._storage,),
        )
        # parent_id (None для корня) -> list[MtpEntry]
        self.tree = tree if tree is not None else self._default_tree()
        self.payloads = dict(payloads or {})

    def _default_tree(self):
        return {
            None: [
                MtpEntry("10", "", "st-1", "documents", "documents", True),
                MtpEntry("20", "", "st-1", "system", "system", True),
            ],
            "10": [
                MtpEntry("100", "10", "st-1", "books", "books", True),
                MtpEntry("101", "10", "st-1", "Manual.pdf", "Manual.pdf", False, 500_000, 1700000000, ".pdf"),
            ],
            "100": [
                MtpEntry("1001", "100", "st-1", "Сухов - (Т-01) - Тьма.kfx", "Сухов - (Т-01) - Тьма.kfx", False, 1_200_000, 1700000100, ".kfx"),
                MtpEntry("1002", "100", "st-1", "Сухов - (Т-01) - Тьма.apnx", "Сухов - (Т-01) - Тьма.apnx", False, 4_096, 1700000101, ".apnx"),
                MtpEntry("1003", "100", "st-1", "Сухов - (Т-01) - Тьма.sdr", "Сухов - (Т-01) - Тьма.sdr", True, 0, 1700000102, ".sdr"),
                MtpEntry("1004", "100", "st-1", "Dune.azw3", "Dune.azw3", False, 900_000, 1700000200, ".azw3"),
                MtpEntry("1005", "100", "st-1", "notes.txt", "notes.txt", False, 128, 1700000300, ".txt"),
            ],
            "1003": [
                MtpEntry("10031", "1003", "st-1", "progress.yjr", "progress.yjr", False, 2048, 1700000105, ".yjr"),
            ],
            "20": [
                MtpEntry("200", "20", "st-1", "thumbnails", "thumbnails", True),
            ],
        }

    def is_available(self):
        return True, "fake-mtp"

    def list_devices(self):
        return [self._device_info]

    def open(self, device_id=None):
        self.opened = True
        self.closed = False
        return self._device_info

    def close(self):
        self.opened = False
        self.closed = True

    def get_device_info(self):
        return self._device_info

    def iter_children(self, storage_id, parent_id):
        return list(self.tree.get(parent_id, []))

    def delete_object(self, object_id, recursive=False, storage_id=None):
        self.deleted_calls.append((object_id, recursive, storage_id))
        for pid, items in list(self.tree.items()):
            self.tree[pid] = [e for e in items if e.object_id != object_id]
        if recursive:
            self.tree.pop(object_id, None)

    def download_file(self, object_id, dest_path, progress_cb=None):
        data = self.payloads.get(object_id, b"FAKE-BOOK-DATA")
        os.makedirs(os.path.dirname(os.path.abspath(dest_path)), exist_ok=True)
        with open(dest_path, "wb") as fh:
            fh.write(data)
        if progress_cb is not None:
            progress_cb(len(data), len(data))
        return os.path.abspath(dest_path)

    def create_folder(self, name, parent_id, storage_id):
        self._next_id += 1
        oid = str(self._next_id)
        entry = MtpEntry(oid, parent_id or "", storage_id, name, name, True)
        self.tree.setdefault(parent_id, []).append(entry)
        self.created_folders.append((name, parent_id, storage_id, oid))
        return oid

    def upload_file(self, local_path, filename, parent_id, storage_id, progress_cb=None):
        with open(local_path, "rb") as fh:
            data = fh.read()
        self._next_id += 1
        oid = str(self._next_id)
        ext = _entry_extension(filename, False)
        entry = MtpEntry(oid, parent_id or "", storage_id, filename, filename, False, len(data), 1700001000, ext)
        self.tree.setdefault(parent_id, []).append(entry)
        self.payloads[oid] = data
        if progress_cb is not None:
            progress_cb(len(data), len(data))
        return oid


class TestMtpBrowser(unittest.TestCase):
    def test_normalization_helpers_handle_nfd_and_double_extensions(self):
        self.assertEqual(normalize_mtp_path("/documents\\books/"), "documents/books")
        nfd = unicodedata.normalize("NFD", "Йошкар-Ола — Книга.kepub.epub")
        nfc = unicodedata.normalize("NFC", "Йошкар-Ола — Книга.kfx")
        self.assertEqual(normalize_book_match_key(nfd), normalize_book_match_key(nfc))
        self.assertEqual(_entry_extension("Book.kepub.epub", False), ".kepub.epub")
        self.assertEqual(_entry_extension("Book.sdr", True), ".sdr")
        self.assertEqual(_ole_date_to_unix_ts(25569.0), 0)

    def test_list_entries_and_books_groups_sidecars_and_skips_sdr_traversal(self):
        be = _FakeMtpBackend()
        with MtpSession(backend=be) as mtp:
            info = mtp.get_device_info()
            self.assertEqual(info.display_name, "Kindle Paperwhite 12")
            self.assertEqual(info.total_free_space, 10 * 1024**3)

            entries = mtp.list_entries("documents", recursive=True)
            paths = [e.path for e in entries]
            self.assertIn("documents/books/Сухов - (Т-01) - Тьма.kfx", paths)
            # Не должны заходить внутрь служебной папки .sdr
            self.assertNotIn("documents/books/Сухов - (Т-01) - Тьма.sdr/progress.yjr", paths)

            books = mtp.list_books("documents", recursive=True)
            self.assertEqual(len(books), 3)
            by_name = {b.entry.name: b for b in books}
            tma = by_name["Сухов - (Т-01) - Тьма.kfx"]
            self.assertEqual(len(tma.sidecars), 2)
            self.assertEqual({s.extension for s in tma.sidecars}, {".apnx", ".sdr"})
            self.assertEqual(tma.total_size, 1_200_000 + 4_096)
            self.assertEqual(tma.match_key, normalize_book_match_key("Сухов - (Т-01) - Тьма.fb2.zip"))

        self.assertTrue(be.closed)

    def test_delete_book_removes_main_file_and_sidecars_recursively(self):
        be = _FakeMtpBackend()
        with MtpSession(backend=be) as mtp:
            books = mtp.list_books("documents/books", recursive=False)
            tma = next(b for b in books if b.entry.name.endswith(".kfx"))
            deleted = mtp.delete_book(tma, include_sidecars=True)
            self.assertEqual(set(deleted), {"1001", "1002", "1003"})
            # Проверяем, что для .sdr-папки передан recursive=True
            sdr_call = next(c for c in be.deleted_calls if c[0] == "1003")
            self.assertTrue(sdr_call[1])

    def test_download_file_and_create_folder(self):
        be = _FakeMtpBackend(payloads={"1004": b"AZW3-BINARY-PAYLOAD"})
        progress = []
        with tempfile.TemporaryDirectory() as td:
            dest = os.path.join(td, "sub", "Dune.azw3")
            with MtpSession(backend=be) as mtp:
                saved = mtp.download_file("1004", dest, progress_cb=lambda s, t: progress.append((s, t)))
                self.assertTrue(os.path.isfile(saved))
                with open(saved, "rb") as fh:
                    self.assertEqual(fh.read(), b"AZW3-BINARY-PAYLOAD")
                new_id = mtp.create_folder("SciFi", parent_path="documents/books")
                found = mtp.find_entry_by_path("documents/books/SciFi")
                self.assertIsNotNone(found)
                self.assertEqual(found.object_id, new_id)
        self.assertEqual(progress, [(19, 19)])

    def test_missing_path_and_cancellation(self):
        be = _FakeMtpBackend()
        cancel = threading.Event()
        cancel.set()
        with MtpSession(backend=be) as mtp:
            with self.assertRaises(MtpPathNotFoundError):
                mtp.list_entries("nonexistent/folder")
            with self.assertRaises(MtpCancelledError):
                mtp.list_entries("documents", cancel_event=cancel)

    def test_session_respects_shared_device_sync_lock_and_releases_on_error(self):
        be = _FakeMtpBackend()
        self.assertTrue(DEVICE_SYNC_EXEC_LOCK.acquire(blocking=False))
        try:
            with self.assertRaises(MtpDeviceBusyError):
                with MtpSession(backend=be, lock_timeout=0.02):
                    pass
            with self.assertRaises(MtpDeviceBusyError):
                list_mtp_devices(backend=be, lock_timeout=0.02)
        finally:
            DEVICE_SYNC_EXEC_LOCK.release()

        # После исключения внутри контекста блокировка и сессия должны быть освобождены
        with self.assertRaises(RuntimeError):
            with MtpSession(backend=be):
                raise RuntimeError("boom")
        self.assertTrue(be.closed)
        self.assertTrue(DEVICE_SYNC_EXEC_LOCK.acquire(blocking=False))
        DEVICE_SYNC_EXEC_LOCK.release()

    def test_backend_availability_probe_runs_safely_on_host_os(self):
        ok, desc = is_mtp_backend_available()
        self.assertIsInstance(ok, bool)
        self.assertIsInstance(desc, str)
        self.assertTrue(len(desc) > 0)
        if sys.platform == "darwin" and os.path.isfile("/opt/homebrew/lib/libmtp.dylib"):
            self.assertTrue(ok)
            self.assertIn("libmtp", desc)

    def test_mounted_folder_reader_inspect_and_delete_with_sidecars(self):
        from core.reader_monitor import (
            ReaderConnectionInfo,
            delete_mounted_folder_book,
            inspect_mounted_folder_reader,
        )

        with tempfile.TemporaryDirectory() as td:
            books_dir = os.path.join(td, "books")
            os.makedirs(books_dir, exist_ok=True)
            kfx = os.path.join(books_dir, "Сухов - (Т-01) - Тьма.kfx")
            apnx = os.path.join(books_dir, "Сухов - (Т-01) - Тьма.apnx")
            sdr_dir = os.path.join(books_dir, "Сухов - (Т-01) - Тьма.sdr")
            os.makedirs(sdr_dir, exist_ok=True)
            with open(kfx, "wb") as fh:
                fh.write(b"KFXDATA")
            with open(apnx, "wb") as fh:
                fh.write(b"APNX")
            with open(os.path.join(sdr_dir, "meta.yjr"), "wb") as fh:
                fh.write(b"YJR")

            reader = ReaderConnectionInfo(kind="folder", name="Kindle USB", device_id=td, path=td)
            dev_info, books = inspect_mounted_folder_reader(reader)
            self.assertGreater(dev_info.total_capacity, 0)
            self.assertEqual(len(books), 1)
            self.assertEqual({s.extension for s in books[0].sidecars}, {".apnx", ".sdr"})

            deleted = delete_mounted_folder_book(books[0], include_sidecars=True)
            self.assertEqual(len(deleted), 3)
            self.assertFalse(os.path.exists(kfx))
            self.assertFalse(os.path.exists(apnx))
            self.assertFalse(os.path.exists(sdr_dir))

    def test_reader_tab_visibility_and_converter_library_highlights(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication

        import fbc_gui
        from core.reader_monitor import ReaderConnectionInfo
        from ui.controllers.reader_controller import PAGE_READER_INDEX

        app = QApplication.instance() or QApplication([])
        win = fbc_gui.MainWindow()
        try:
            # По умолчанию без подключённого ридера вкладка «Ридер» скрыта
            win._on_connected_readers_changed([])
            btn_reader = win.nav_buttons[PAGE_READER_INDEX]
            self.assertTrue(btn_reader.isHidden())

            # При подключении ридера вкладка появляется между Библиотекой и Конвертером
            kindle = ReaderConnectionInfo(kind="mtp", name="Kindle Scribe", device_id="usb:1949:9981:TEST")
            win._on_connected_readers_changed([kindle])
            self.assertFalse(btn_reader.isHidden())
            self.assertIn("Kindle Scribe", btn_reader.toolTip())

            # Имитируем загруженные книги с ридера и проверяем подсветку в Конвертере и Библиотеке
            win._reader_book_match_keys = {normalize_book_match_key("Сухов - (Т-01) - Тьма.kfx")}
            win.app_settings["reader_highlight_existing"] = "true"
            win.app_settings["output_format"] = "kfx"

            conv_item = {
                "path": "/tmp/tma.fb2",
                "display_name": "tma.fb2",
                "meta": {"last": "Сухов", "first": "Алексей", "mid": "", "series": "Тьма", "num": "1", "title": "Тьма"},
            }
            self.assertTrue(win.is_converter_book_on_reader(conv_item))

            lib_book = {"author": "Сухов Алексей", "series": "Тьма", "serno": "1", "title": "Тьма"}
            self.assertTrue(win.is_library_book_on_reader(lib_book))

            # Выключение опции подсветки убирает совпадение
            win.on_reader_highlight_toggled(False)
            self.assertFalse(win.is_converter_book_on_reader(conv_item))
            self.assertFalse(win.is_library_book_on_reader(lib_book))

            # При открытой вкладке «Ридер» отключение кабеля возвращает пользователя в Конвертер и скрывает вкладку
            win.refresh_reader_books = lambda force=False: None
            win.switch_page(PAGE_READER_INDEX)
            self.assertEqual(win.pages.currentIndex(), PAGE_READER_INDEX)
            win._on_connected_readers_changed([])
            self.assertTrue(btn_reader.isHidden())
            self.assertEqual(win.pages.currentIndex(), 0)
            self.assertEqual(win._reader_book_match_keys, set())
        finally:
            win._force_quit = True
            win.close()
            app.processEvents()

    def test_libmtp_clear_force_reset_on_close_clears_only_matching_device(self):
        import ctypes

        from core.mtp_browser import (
            _LIBMTP_DEVICE_FLAG_FORCE_RESET_ON_CLOSE,
            _LibMtpBackend,
            _LibMtpDevice,
            _LibMtpRawDevice,
        )

        # Имитируем буфер PTP_USB с полем rawdevice по смещению 0x58 (Kindle Scribe: 0x1949:0x9981)
        buf = (ctypes.c_ubyte * 0x100)()
        base_addr = ctypes.addressof(buf)
        raw = _LibMtpRawDevice.from_address(base_addr + 0x58)
        raw.device_entry.vendor_id = 0x1949
        raw.device_entry.product_id = 0x9981
        raw.device_entry.device_flags = 0x18008106  # DEVICE_FLAGS_ANDROID_BUGS (бит 28 установлен)
        raw.bus_location = 2
        raw.devnum = 7

        dev = _LibMtpDevice()
        dev.usbinfo = base_addr
        dev_ptr = ctypes.pointer(dev)

        # Чужой VID/PID не должен менять память
        self.assertFalse(_LibMtpBackend._clear_force_reset_on_close(dev_ptr, 0x1111, 0x2222, 2, 7))
        self.assertEqual(raw.device_entry.device_flags, 0x18008106)

        # Точное совпадение снимает только бит DEVICE_FLAG_FORCE_RESET_ON_CLOSE
        self.assertTrue(_LibMtpBackend._clear_force_reset_on_close(dev_ptr, 0x1949, 0x9981, 2, 7))
        self.assertEqual(raw.device_entry.device_flags, 0x18008106 & ~_LIBMTP_DEVICE_FLAG_FORCE_RESET_ON_CLOSE)
        # Повторный вызов возвращает False (бит уже снят)
        self.assertFalse(_LibMtpBackend._clear_force_reset_on_close(dev_ptr, 0x1949, 0x9981, 2, 7))

    def test_wpd_com_vtable_slots_match_windows_sdk_headers(self):
        import ctypes
        from unittest.mock import patch

        import core.mtp.windows_wpd as wpd_mod
        import core.mtp_browser as mb

        calls = []

        def _fake_vtable_fn(com_ptr, slot, restype, *argtypes):
            calls.append((int(com_ptr.value or 0), slot))

            def _stub(*_args):
                return 0

            return _stub

        be = mb._WpdBackend()
        be._ole32 = type("_FakeOle", (), {"CoUninitialize": lambda self: None, "CoTaskMemFree": lambda self, _p: None})()
        be._co_create = lambda _clsid, _iid: ctypes.c_void_p(100)

        with patch.object(wpd_mod, "_com_vtable_fn", side_effect=_fake_vtable_fn):
            be._build_client_info()
            self.assertIn((100, 7), calls)   # IPortableDeviceValues::SetStringValue
            self.assertIn((100, 9), calls)   # IPortableDeviceValues::SetUnsignedIntegerValue
            self.assertNotIn((100, 10), calls)
            self.assertNotIn((100, 12), calls)

            calls.clear()
            be._device = ctypes.c_void_p(200)
            be.close()
            self.assertIn((200, 8), calls)   # IPortableDevice::Close (slot 8, not Advise slot 9)
            self.assertNotIn((200, 9), calls)


    def test_windows_native_event_triggers_debounced_scan_on_device_change(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        import ctypes
        from unittest.mock import patch

        from PyQt6.QtWidgets import QApplication

        import core.reader_monitor as rm

        app = QApplication.instance() or QApplication([])
        monitor = rm.ReaderDeviceMonitor(detector=lambda: [])
        triggered = []
        monitor._schedule_debounced_scan = lambda: triggered.append(True)

        class _MSG(ctypes.Structure):
            _fields_ = [
                ("hwnd", ctypes.c_void_p),
                ("message", ctypes.c_uint),
                ("wParam", ctypes.c_size_t),
                ("lParam", ctypes.c_ssize_t),
            ]

        with patch.object(rm.sys, "platform", "win32"):
            for wp in (rm.DBT_DEVICEARRIVAL, rm.DBT_DEVICEREMOVECOMPLETE, rm.DBT_DEVNODES_CHANGED):
                msg = _MSG(None, rm.WM_DEVICECHANGE, wp, 0)
                self.assertFalse(monitor.handle_windows_native_event(b"windows_generic_MSG", ctypes.addressof(msg)))
            self.assertEqual(len(triggered), 3)

            # Посторонние сообщения, wParam и event_type должны игнорироваться
            msg_other_wp = _MSG(None, rm.WM_DEVICECHANGE, 0x0018, 0)
            monitor.handle_windows_native_event(b"windows_generic_MSG", ctypes.addressof(msg_other_wp))
            msg_other_id = _MSG(None, 0x0001, rm.DBT_DEVICEARRIVAL, 0)
            monitor.handle_windows_native_event(b"windows_generic_MSG", ctypes.addressof(msg_other_id))
            monitor.handle_windows_native_event(b"xcb_generic_event_t", ctypes.addressof(msg))
            self.assertEqual(len(triggered), 3)
            self.assertFalse(monitor.handle_windows_native_event(b"windows_generic_MSG", 0))
            monitor.start(initial_scan=False)
            self.assertIsNotNone(monitor._win_poll_timer)
            self.assertTrue(monitor._win_poll_timer.isActive())
        monitor.stop()
        self.assertFalse(monitor._win_poll_timer.isActive())

        import fbc_gui

        # MainWindow не должен переопределять QMainWindow.nativeEvent (избегает 0xC000041D в QtCore.pyd на Windows ARM64)
        self.assertNotIn("nativeEvent", fbc_gui.MainWindow.__dict__)
        app.processEvents()

    def test_reader_highlight_matches_transliterated_filenames_when_enabled(self):
        from ui.controllers.reader_controller import _matches_reader_keys

        keys = {normalize_book_match_key("Sukhov - (T-01) - Tma.kfx")}
        cyrillic_target = "Сухов - (Т-01) - Тьма.kfx"
        self.assertFalse(_matches_reader_keys(cyrillic_target, keys, transliterate=False))
        self.assertTrue(_matches_reader_keys(cyrillic_target, keys, transliterate=True))

    def test_propvariant_struct_size_matches_platform_abi(self):
        import ctypes

        from core.mtp_browser import _PROPVARIANT

        expected = 24 if ctypes.sizeof(ctypes.c_void_p) == 8 else 16
        self.assertEqual(ctypes.sizeof(_PROPVARIANT), expected)

    def test_mtp_session_closes_backend_when_open_fails_partially(self):
        class _FailingOpenBackend(_FakeMtpBackend):
            def open(self, device_id=None):
                self.opened = True
                self.closed = False
                raise RuntimeError("get_device_info failed after handle open")

        be = _FailingOpenBackend()
        with self.assertRaises(RuntimeError):
            with MtpSession(backend=be):
                pass
        self.assertTrue(be.closed)
        self.assertTrue(DEVICE_SYNC_EXEC_LOCK.acquire(blocking=False))
        DEVICE_SYNC_EXEC_LOCK.release()

    def test_libmtp_matches_usb_vid_pid_device_id_and_rejects_mismatch(self):
        from core.mtp_browser import _LibMtpBackend, _LibMtpRawDevice

        arr = (_LibMtpRawDevice * 2)()
        arr[0].device_entry.vendor_id = 0x1949
        arr[0].device_entry.product_id = 0x9981
        arr[0].bus_location = 1
        arr[0].devnum = 3
        arr[1].device_entry.vendor_id = 0x2237
        arr[1].device_entry.product_id = 0x4235
        arr[1].bus_location = 2
        arr[1].devnum = 5

        self.assertEqual(_LibMtpBackend._match_raw_device_index(arr, 2, "libmtp:2237:4235:2:5"), 1)
        self.assertEqual(_LibMtpBackend._match_raw_device_index(arr, 2, "usb:2237:4235:SERIAL"), 1)
        self.assertIsNone(_LibMtpBackend._match_raw_device_index(arr, 2, "usb:dead:beef:NOPE"))

    def test_shared_sidecars_not_attached_when_multiple_formats_share_stem(self):
        from core.reader_monitor import ReaderConnectionInfo, inspect_mounted_folder_reader

        tree = {
            None: [MtpEntry("10", "", "st-1", "documents", "documents", True)],
            "10": [
                MtpEntry("1", "10", "st-1", "Dune.kfx", "Dune.kfx", False, 1000, 1700000000, ".kfx"),
                MtpEntry("2", "10", "st-1", "Dune.azw3", "Dune.azw3", False, 900, 1700000000, ".azw3"),
                MtpEntry("3", "10", "st-1", "Dune.sdr", "Dune.sdr", True, 0, 1700000000, ".sdr"),
                MtpEntry("4", "10", "st-1", "Solo.kfx", "Solo.kfx", False, 800, 1700000000, ".kfx"),
                MtpEntry("5", "10", "st-1", "Solo.sdr", "Solo.sdr", True, 0, 1700000000, ".sdr"),
            ],
        }
        with MtpSession(backend=_FakeMtpBackend(tree=tree)) as mtp:
            books = {b.entry.name: b for b in mtp.list_books("documents")}
            self.assertEqual(books["Dune.kfx"].sidecars, ())
            self.assertEqual(books["Dune.azw3"].sidecars, ())
            self.assertEqual(len(books["Solo.kfx"].sidecars), 1)

        with tempfile.TemporaryDirectory() as td:
            for fn in ("Dune.kfx", "Dune.azw3", "Solo.kfx"):
                with open(os.path.join(td, fn), "wb") as fh:
                    fh.write(b"DATA")
            os.makedirs(os.path.join(td, "Dune.sdr"), exist_ok=True)
            os.makedirs(os.path.join(td, "Solo.sdr"), exist_ok=True)
            reader = ReaderConnectionInfo(kind="folder", name="Kindle USB", device_id=td, path=td)
            _, folder_books = inspect_mounted_folder_reader(reader)
            by_name = {b.entry.name: b for b in folder_books}
            self.assertEqual(by_name["Dune.kfx"].sidecars, ())
            self.assertEqual(by_name["Dune.azw3"].sidecars, ())
            self.assertEqual(len(by_name["Solo.kfx"].sidecars), 1)

    def test_libmtp_delete_object_guards_against_cycles_and_excessive_depth(self):
        from core.mtp_browser import MtpOperationError, _LibMtpBackend

        deleted = []

        class _FakeLib:
            def LIBMTP_Delete_Object(self, _dev, oid):
                deleted.append(int(oid))
                return 0

        be = _LibMtpBackend()
        be._lib = _FakeLib()
        be._dev_ptr = object()
        # Цикл 10 -> 20 -> 10 не должен вызывать RecursionError
        children_map = {
            "10": [MtpEntry("20", "10", "1", "sub", "sub", True)],
            "20": [MtpEntry("10", "20", "1", "loop", "loop", True)],
        }
        be.iter_children = lambda _st, pid: list(children_map.get(pid, []))
        be.delete_object("10", recursive=True, storage_id="1")
        self.assertEqual(deleted, [20, 10])

        # Превышение глубины должно отклоняться контролируемым MtpOperationError
        with self.assertRaises(MtpOperationError):
            be.delete_object("10", recursive=True, storage_id="1", _depth=be._MAX_DELETE_DEPTH)

    def test_wpd_uninit_com_skips_wrong_thread(self):
        from core.mtp_browser import _WpdBackend

        uninit_calls = []
        be = _WpdBackend()
        be._ole32 = type("_FakeOle", (), {"CoUninitialize": lambda self: uninit_calls.append(threading.get_ident())})()
        be._com_inited = True
        be._com_tid = -1  # Имитируем другой поток
        be._uninit_com()
        self.assertEqual(uninit_calls, [])
        self.assertFalse(be._com_inited)

    def test_wpd_open_releases_client_info_strictly_before_co_uninitialize_on_error(self):
        import ctypes
        from unittest.mock import patch

        import core.mtp.windows_wpd as wpd_mod
        from core.mtp_browser import MtpOperationError, _WpdBackend

        MGR_PTR = 101
        CLIENT_INFO_PTR = 202
        DEVICE_PTR = 303

        def _run_case(fail_stage: str) -> None:
            events = []

            class _FakeOle:
                def CoInitializeEx(self, _reserved, _coinit):
                    events.append(("CoInitializeEx",))
                    return 0

                def CoUninitialize(self):
                    events.append(("CoUninitialize",))

            def _fake_co_create(clsid, _iid):
                if clsid is wpd_mod._CLSID_PORTABLE_DEVICE_MANAGER:
                    return ctypes.c_void_p(MGR_PTR)
                if clsid is wpd_mod._CLSID_PORTABLE_DEVICE_VALUES:
                    return ctypes.c_void_p(CLIENT_INFO_PTR)
                if clsid is wpd_mod._CLSID_PORTABLE_DEVICE_FTM:
                    return ctypes.c_void_p(DEVICE_PTR)
                raise AssertionError(f"Unexpected CLSID: {clsid}")

            def _fake_vtable_fn(com_ptr, slot, _restype, *_argtypes):
                ptr_val = int(com_ptr.value or 0)

                def _stub(*_args):
                    if slot == 2:
                        events.append(("Release", ptr_val))
                        return 0
                    if ptr_val == DEVICE_PTR and slot == 3:  # IPortableDevice::Open
                        return -2147024891 if fail_stage == "open" else 0
                    if ptr_val == DEVICE_PTR and slot == 5:  # IPortableDevice::Content
                        return -2147467259 if fail_stage == "content" else 0
                    return 0

                return _stub

            be = _WpdBackend()
            be._ole32 = _FakeOle()
            be._co_create = _fake_co_create
            be._list_device_ids = lambda _mgr: ["dev-1"]

            expected_exc = MtpDeviceBusyError if fail_stage == "open" else MtpOperationError
            with patch.object(wpd_mod, "_com_vtable_fn", side_effect=_fake_vtable_fn):
                with self.assertRaises(expected_exc):
                    be.open("dev-1")

            self.assertIn(("Release", CLIENT_INFO_PTR), events)
            self.assertIn(("CoUninitialize",), events)
            self.assertEqual(events.count(("Release", CLIENT_INFO_PTR)), 1)
            self.assertEqual(events.count(("CoUninitialize",)), 1)

            rel_idx = events.index(("Release", CLIENT_INFO_PTR))
            uninit_idx = events.index(("CoUninitialize",))
            self.assertLess(rel_idx, uninit_idx)
            # После CoUninitialize не должно быть ни одного Release
            releases_after_uninit = [ev for ev in events[uninit_idx + 1 :] if ev[0] == "Release"]
            self.assertEqual(releases_after_uninit, [])

        for stage in ("open", "content"):
            with self.subTest(fail_stage=stage):
                _run_case(stage)

    def test_ensure_folder_path_and_upload_file_with_overwrite_and_cancel(self):
        be = _FakeMtpBackend()
        progress = []
        with tempfile.TemporaryDirectory() as td:
            book_fp = os.path.join(td, "NewBook.kfx")
            with open(book_fp, "wb") as fh:
                fh.write(b"KFX-V1")
            with MtpSession(backend=be) as mtp:
                folder = mtp.ensure_folder_path("documents/books/SciFi/2026")
                self.assertEqual(folder.storage_id, "st-1")
                self.assertIsNotNone(mtp.find_entry_by_path("documents/books/SciFi/2026"))
                self.assertEqual(mtp.find_entry_by_path("documents/books/SciFi/2026").object_id, folder.object_id)

                oid1 = mtp.upload_file(
                    book_fp,
                    target_folder_path="documents/books/SciFi/2026",
                    progress_cb=lambda s, t: progress.append((s, t)),
                )
                self.assertEqual(be.payloads[oid1], b"KFX-V1")

                with open(book_fp, "wb") as fh:
                    fh.write(b"KFX-V2-UPDATED")
                oid2 = mtp.upload_file(
                    book_fp,
                    target_folder_path="documents/books/SciFi/2026",
                    overwrite=True,
                )
                self.assertNotEqual(oid1, oid2)
                self.assertIn((oid1, False, "st-1"), be.deleted_calls)
                self.assertEqual(be.payloads[oid2], b"KFX-V2-UPDATED")

                cancel = threading.Event()
                cancel.set()
                with self.assertRaises(MtpCancelledError):
                    mtp.upload_file(book_fp, target_folder_path="documents/books/SciFi/2026", cancel_event=cancel)
        self.assertEqual(progress, [(6, 6)])

    def test_windows_passive_poll_busy_preserves_readers_and_does_not_abort_active_op(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from unittest.mock import patch

        from PyQt6.QtWidgets import QApplication

        import core.reader_monitor as rm
        from ui.controllers.reader_controller import ReaderController

        app = QApplication.instance() or QApplication([])

        # 1. detect_connected_readers_passive на Windows пробрасывает MtpDeviceBusyError
        with (
            patch.object(rm, "detect_mounted_readers", return_value=[]),
            patch.object(rm, "list_mtp_devices", side_effect=MtpDeviceBusyError("busy")),
        ):
            with self.assertRaises(MtpDeviceBusyError):
                rm.detect_connected_readers_passive(platform_name="win32")

        # 2. ReaderDeviceMonitor при MtpDeviceBusyError сохраняет текущий список ридеров и не эмитит []
        kindle = rm.ReaderConnectionInfo(kind="mtp", name="Kindle Scribe", device_id="wpd:kindle-1")
        state = {"busy": False}

        def _detector():
            if state["busy"]:
                raise MtpDeviceBusyError("active MTP transfer")
            return [kindle]

        monitor = rm.ReaderDeviceMonitor(detector=_detector)
        emitted = []
        monitor.readers_changed.connect(lambda lst: emitted.append(list(lst)))

        monitor._on_scan_completed([kindle])
        self.assertEqual(monitor.current_readers, [kindle])
        self.assertEqual(len(emitted), 1)

        # Имитируем 5-секундный опрос во время занятого MTP
        state["busy"] = True
        monitor._on_scan_completed(None)
        self.assertEqual(monitor.current_readers, [kindle])
        self.assertEqual(len(emitted), 1)

        # Полный прогон фонового потока _start_background_scan при MtpDeviceBusyError
        done_ev = threading.Event()
        orig_on_done = monitor._on_scan_completed

        def _wrapped_on_done(found):
            orig_on_done(found)
            done_ev.set()

        monitor._scan_completed.disconnect()
        monitor._scan_completed.connect(_wrapped_on_done)
        monitor.refresh_now()
        for _ in range(50):
            app.processEvents()
            if done_ev.is_set():
                break
            threading.Event().wait(0.01)
        self.assertTrue(done_ev.is_set())
        self.assertEqual(monitor.current_readers, [kindle])
        self.assertEqual(len(emitted), 1)
        monitor.stop()

        # 3. ReaderController._on_connected_readers_changed([]) не сбрасывает _reader_op_cancel
        class _DummyReaderHost(ReaderController):
            def _update_reader_nav_visibility(self):
                pass

            def _sync_reader_device_selector(self):
                pass

            def _populate_reader_table(self, _books):
                pass

            def _refresh_reader_highlights_everywhere(self):
                pass

        host = _DummyReaderHost()
        host._connected_readers = [kindle]
        host._reader_scan_cancel = threading.Event()
        host._reader_op_cancel = threading.Event()

        host._on_connected_readers_changed([])
        self.assertTrue(host._reader_scan_cancel.is_set())
        self.assertFalse(host._reader_op_cancel.is_set())

        # Явный cancel_reader_scan() по-прежнему отменяет и операции
        host.cancel_reader_scan()
        self.assertTrue(host._reader_op_cancel.is_set())

    def test_controllers_pass_selected_mtp_device_id_to_device_sync_worker(self):
        from unittest.mock import MagicMock, patch

        import ui.controllers.conversion_controller as cc_mod
        import ui.controllers.settings_controller as sc_mod
        from core.reader_monitor import ReaderConnectionInfo
        from ui.controllers.conversion_controller import ConversionController
        from ui.controllers.reader_controller import ReaderController
        from ui.controllers.settings_controller import SettingsController

        kindle2 = ReaderConnectionInfo(kind="mtp", name="Kindle Paperwhite", device_id="wpd:kindle-2")

        class _DummyHost(ConversionController, SettingsController, ReaderController):
            def __init__(self, tmp_dir):
                self.base_dir = tmp_dir
                self.files_data = {}
                self.app_settings = {
                    "device_sync_mode": "mtp",
                    "device_sync_target": "documents/books",
                    "device_sync_ignore_removals": "true",
                    "save_mode": "custom",
                    "custom_output_dir": tmp_dir,
                }
                self._connected_readers = [kindle2]

            def _set_sync_buttons_enabled(self, _enabled):
                pass

        with tempfile.TemporaryDirectory() as td:
            host = _DummyHost(td)
            self.assertEqual(host._get_selected_mtp_device_id(), "wpd:kindle-2")

            fake_worker = MagicMock()
            fake_worker.isRunning.return_value = False
            fake_dlg = MagicMock()
            with patch.object(cc_mod, "DeviceSyncWorker", return_value=fake_worker) as conv_cls:
                host._start_device_sync_after_conversion(
                    {"mode": "mtp", "target_dir": "documents/books"},
                    "custom",
                    td,
                    [],
                    fake_dlg,
                    lambda *_a: None,
                )
                self.assertEqual(conv_cls.call_args.kwargs.get("device_id"), "wpd:kindle-2")

            host._device_sync_worker = None
            with (
                patch.object(sc_mod, "DeviceSyncWorker", return_value=fake_worker) as set_cls,
                patch.object(sc_mod, "ConversionProgressDialog", return_value=fake_dlg),
                patch.object(sc_mod, "check_directory_access", return_value={"protected": False}),
            ):
                host.run_device_sync(dry_run=True, source_dir_override=td, explicit_files=[])
                self.assertEqual(set_cls.call_args.kwargs.get("device_id"), "wpd:kindle-2")

    def test_folder_and_usb_delivery_do_not_block_on_mtp_exec_lock_and_support_cancel(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication

        from core.watch_folder import WatchJobWorker
        from core.workers import DeviceSyncWorker

        QApplication.instance() or QApplication([])

        with tempfile.TemporaryDirectory() as src_dir, tempfile.TemporaryDirectory() as dst_dir:
            book_fp = os.path.join(src_dir, "TestBook.epub")
            with open(book_fp, "wb") as fh:
                fh.write(b"EPUB-CONTENT")

            # Удерживаем DEVICE_SYNC_EXEC_LOCK, имитируя активную длинную MTP-операцию
            self.assertTrue(DEVICE_SYNC_EXEC_LOCK.acquire(blocking=False))
            try:
                # 1. DeviceSyncWorker в режиме folder не должен блокироваться на DEVICE_SYNC_EXEC_LOCK
                results = []
                worker = DeviceSyncWorker(
                    mode="folder",
                    source_dir=src_dir,
                    target_dir=dst_dir,
                    user_data_dir=src_dir,
                    dry_run=False,
                    explicit_files=[book_fp],
                )
                worker.finished_sync.connect(lambda ok, out, dry: results.append((ok, out, dry)))
                worker.run()
                self.assertEqual(len(results), 1)
                self.assertTrue(results[0][0], results[0][1])
                self.assertTrue(os.path.isfile(os.path.join(dst_dir, "TestBook.epub")))

                # 2. Отмена DeviceSyncWorker (folder) работает немедленно даже при занятом MTP-локе
                cancel_results = []
                cancelled_worker = DeviceSyncWorker(
                    mode="folder",
                    source_dir=src_dir,
                    target_dir=dst_dir,
                    user_data_dir=src_dir,
                    dry_run=False,
                    explicit_files=[book_fp],
                )
                cancelled_worker.finished_sync.connect(lambda ok, out, dry: cancel_results.append((ok, out, dry)))
                cancelled_worker.cancel()
                cancelled_worker.run()
                self.assertEqual(len(cancel_results), 1)
                self.assertFalse(cancel_results[0][0])

                # 3. WatchJobWorker._deliver_via_device_sync (folder) не блокируется на DEVICE_SYNC_EXEC_LOCK
                dst_watch = os.path.join(dst_dir, "watch_out")
                os.makedirs(dst_watch, exist_ok=True)
                wf_worker = WatchJobWorker(
                    rule={
                        "id": "r1",
                        "folder": src_dir,
                        "delivery_mode": "device_sync",
                        "device_sync_mode": "folder",
                        "device_sync_target": dst_watch,
                    },
                    filepaths=[book_fp],
                    fbc_cmd="",
                    base_config_path="",
                    base_css_path="",
                    fonts_dir="",
                    presets_dir="",
                    base_dir=src_dir,
                    base_app_settings={},
                )
                wf_worker._deliver_via_device_sync([book_fp], src_dir)
                self.assertTrue(os.path.isfile(os.path.join(dst_watch, "TestBook.epub")))
            finally:
                DEVICE_SYNC_EXEC_LOCK.release()


if __name__ == "__main__":
    unittest.main()
