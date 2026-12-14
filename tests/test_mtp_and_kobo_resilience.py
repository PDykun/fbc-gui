"""Регрессионные тесты устойчивости Kobo WAL, MTP, Windows WPD, ReaderMonitor, reMarkable SSH и fbc_github."""

from __future__ import annotations

import ctypes
import os
import sqlite3
import sys
import tempfile
import threading
import unittest
import zipfile
from unittest.mock import MagicMock, patch

from core import fbc_github, kobo_db, remarkable_driver
from core.mtp.macos_libmtp import _LibMtpBackend
from core.mtp.models import MtpCancelledError, MtpOperationError
from core.mtp.windows_wpd import _WpdBackend


class TestKoboWalBackupAndCheckpoint(unittest.TestCase):
    """F-25: онлайн-бэкап через sqlite3.Connection.backup() и PRAGMA wal_checkpoint(TRUNCATE)."""

    def test_online_backup_captures_wal_and_truncates_wal_on_close(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            kobo_dir = os.path.join(tmp, ".kobo")
            os.makedirs(kobo_dir, exist_ok=True)
            db_path = os.path.join(kobo_dir, "KoboReader.sqlite")

            conn = sqlite3.connect(db_path)
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute(
                "CREATE TABLE content ("
                "ContentID TEXT PRIMARY KEY, ContentType TEXT, MimeType TEXT, "
                "BookTitle TEXT, Title TEXT, Attribution TEXT, Series TEXT, "
                "SeriesNumber TEXT, SeriesID TEXT, DateCreated TEXT, DateModified TEXT, "
                "ReadStatus INTEGER, ___SyncTime TEXT, ___UserID TEXT)"
            )
            conn.execute(
                "CREATE TABLE Shelf ("
                "CreationDate TEXT, Id TEXT PRIMARY KEY, InternalName TEXT, "
                "LastModified TEXT, Name TEXT, Type TEXT, _IsDeleted TEXT, "
                "_IsVisible TEXT, _IsSynced TEXT, _SyncTime TEXT, LastAccessed TEXT)"
            )
            conn.execute(
                "CREATE TABLE ShelfContent ("
                "ShelfName TEXT, ContentId TEXT, DateModified TEXT, _IsDeleted TEXT, _IsSynced TEXT)"
            )
            conn.execute(
                "INSERT INTO content (ContentID, ContentType, Title) VALUES (?, '6', 'PreWalBook')",
                ("file:///mnt/onboard/existing.epub",),
            )
            conn.commit()
            conn.close()

            book_path = os.path.join(tmp, "test.epub")
            with open(book_path, "wb") as fh:
                fh.write(b"not-a-zip")

            res = kobo_db.sync_kobo_database(
                tmp,
                [book_path],
                shelf_mode="series",
                book_metadata_map={
                    os.path.abspath(book_path): {
                        "title": "New Book",
                        "author": "Author",
                        "series": "Dune",
                        "series_index": "1",
                        "genres": [],
                    }
                },
            )
            self.assertTrue(res["applied"])

            bak_path = db_path + ".fbc.bak"
            self.assertTrue(os.path.isfile(bak_path))
            bconn = sqlite3.connect(bak_path)
            try:
                row = bconn.execute("SELECT Title FROM content WHERE ContentID = ?", ("file:///mnt/onboard/existing.epub",)).fetchone()
                self.assertEqual(row, ("PreWalBook",))
            finally:
                bconn.close()

            wal_path = db_path + "-wal"
            if os.path.exists(wal_path):
                self.assertEqual(os.path.getsize(wal_path), 0)


class TestMacOsLibMtpResilience(unittest.TestCase):
    """F-31: fail-closed при libmtp_version=None и атомарный download_file."""

    def test_clear_force_reset_skips_when_version_is_none(self) -> None:
        with self.assertLogs("fbc_gui.mtp", level="WARNING") as cm:
            ok = _LibMtpBackend._clear_force_reset_on_close(
                object(), 0x1949, 0x9981, 1, 2, libmtp_version=None
            )
        self.assertFalse(ok)
        self.assertTrue(any("unknown" in msg for msg in cm.output))

    def test_download_file_preserves_existing_dest_on_error_and_cancel(self) -> None:
        backend = _LibMtpBackend()
        fake_lib = MagicMock()

        with tempfile.TemporaryDirectory() as tmp:
            dest_path = os.path.join(tmp, "existing.epub")
            with open(dest_path, "wb") as fh:
                fh.write(b"ORIGINAL_DATA")

            def fail_download(_dev, _obj_id, c_path, _cb, _data):
                with open(c_path.decode("utf-8"), "wb") as f:
                    f.write(b"PARTIAL_CORRUPT")
                return 1

            fake_lib.LIBMTP_Get_File_To_File.side_effect = fail_download
            with patch.object(backend, "_require_open", return_value=(fake_lib, object())):
                with self.assertRaises(MtpOperationError):
                    backend.download_file("123", dest_path)

            with open(dest_path, "rb") as fh:
                self.assertEqual(fh.read(), b"ORIGINAL_DATA")
            leftovers = [n for n in os.listdir(tmp) if n.startswith(".fbc_mtp_dl_")]
            self.assertEqual(leftovers, [])


class TestWindowsWpdComMemoryCleanup(unittest.TestCase):
    """F-41: освобождение всех оставшихся CoTaskMemFree указателей при исключении в цикле."""

    def test_list_device_ids_frees_all_pointers_on_exception(self) -> None:
        backend = _WpdBackend()
        freed: list[int] = []
        fake_ole32 = MagicMock()
        fake_ole32.CoTaskMemFree.side_effect = lambda ptr: freed.append(int(ptr.value))
        backend._ole32 = fake_ole32

        def fake_get_devs(_mgr, arr, count_ref):
            count_ptr = count_ref._obj
            if arr is None:
                count_ptr.value = 3
                return 0
            arr[0] = 0x1001
            arr[1] = 0x1002
            arr[2] = 0x1003
            count_ptr.value = 3
            return 0

        def boom_wstring(addr):
            if addr == 0x1002:
                raise RuntimeError("corrupt pointer")
            return f"dev-{addr}"

        with (
            patch("core.mtp.windows_wpd._com_vtable_fn", return_value=fake_get_devs),
            patch.object(ctypes, "wstring_at", side_effect=boom_wstring),
        ):
            with self.assertRaises(RuntimeError):
                backend._list_device_ids(ctypes.c_void_p(0x1))

        self.assertEqual(freed, [0x1001, 0x1002, 0x1003])


class TestReaderMonitorStopReset(unittest.TestCase):
    """F-42: сброс _scan_in_progress и _rescan_requested при stop()."""

    def test_stop_resets_scan_flags(self) -> None:
        from types import SimpleNamespace

        from core.reader_monitor import ReaderDeviceMonitor

        mon = SimpleNamespace(
            _stopped=False,
            _scan_cancel_event=threading.Event(),
            _debounce_timer=MagicMock(),
            _win_poll_timer=None,
            _mac_usb_watcher=None,
            _vol_watcher=None,
            _scan_thread=None,
            _scan_in_progress=True,
            _rescan_requested=True,
        )
        mon._debounce_timer.isActive.return_value = False

        ReaderDeviceMonitor.stop(mon)
        self.assertFalse(mon._scan_in_progress)
        self.assertFalse(mon._rescan_requested)


class TestRemarkableAndFbcGithubSecurity(unittest.TestCase):
    """F-23 и F-38: отмена подпроцесса SSH по cancel_event и запрет ZIP symlink в fbc_github."""

    def test_remarkable_subprocess_cancels_via_cancel_event(self) -> None:
        cancel_ev = threading.Event()
        timer = threading.Timer(0.15, cancel_ev.set)
        timer.start()
        try:
            with self.assertRaises(MtpCancelledError):
                remarkable_driver._run_subprocess_cancellable(
                    [sys.executable, "-c", "import time; time.sleep(10)"],
                    cancel_event=cancel_ev,
                    timeout=10,
                )
        finally:
            timer.cancel()

    def test_fbc_github_rejects_zip_symlink(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            zpath = os.path.join(tmp, "fbc.zip")
            dest = os.path.join(tmp, "fbc")
            with zipfile.ZipFile(zpath, "w") as zf:
                zi = zipfile.ZipInfo("fbc")
                zi.create_system = 3
                zi.external_attr = (0o120777 << 16)
                zf.writestr(zi, "/etc/passwd")
            with self.assertRaises(RuntimeError):
                fbc_github._extract_fbc_from_archive(zpath, dest, "fbc")


if __name__ == "__main__":
    unittest.main()
