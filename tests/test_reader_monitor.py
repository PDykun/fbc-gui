"""Unit-тесты ReaderDeviceMonitor: защита от RuntimeError при teardown во время фонового сканирования."""

import os
import threading
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication

from core.reader_monitor import ReaderDeviceMonitor


class TestReaderDeviceMonitorTeardown(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication([])

    def test_passive_scan_handles_runtime_error_after_delete_later(self):
        scan_started = threading.Event()
        release_scan = threading.Event()
        unhandled: list[BaseException] = []

        orig_excepthook = threading.excepthook

        def _capture_excepthook(args):
            unhandled.append(args.exc_value)

        threading.excepthook = _capture_excepthook
        try:
            def _slow_detector():
                scan_started.set()
                release_scan.wait(timeout=2.0)
                return []

            monitor = ReaderDeviceMonitor(detector=_slow_detector)
            monitor._start_background_scan()
            self.assertTrue(scan_started.wait(timeout=2.0))

            # Уничтожаем Qt-объект без stop(), имитируя гонку при закрытии приложения
            monitor.deleteLater()
            self._app.processEvents()
            self._app.processEvents()

            release_scan.set()
            # Ждём завершения фонового потока ReaderPassiveScan
            for th in threading.enumerate():
                if th.name == "ReaderPassiveScan":
                    th.join(timeout=2.0)

            self.assertEqual(unhandled, [])
        finally:
            threading.excepthook = orig_excepthook

    def test_passive_scan_swallows_runtime_error_from_emit(self):
        done = threading.Event()
        unhandled: list[BaseException] = []

        orig_excepthook = threading.excepthook

        def _capture_excepthook(args):
            unhandled.append(args.exc_value)

        threading.excepthook = _capture_excepthook
        try:
            class _DeletedSignal:
                def emit(self, _payload):
                    done.set()
                    raise RuntimeError("wrapped C/C++ object of type ReaderDeviceMonitor has been deleted")

            monitor = ReaderDeviceMonitor(detector=lambda: [])
            monitor._scan_completed = _DeletedSignal()
            monitor._start_background_scan()
            self.assertTrue(done.wait(timeout=2.0))
            for th in threading.enumerate():
                if th.name == "ReaderPassiveScan":
                    th.join(timeout=2.0)
            self.assertEqual(unhandled, [])
        finally:
            threading.excepthook = orig_excepthook


class TestReaderUsbDetection(unittest.TestCase):
    def test_remarkable_detected_as_remarkable_not_mtp(self):
        from unittest import mock

        from core.reader_monitor import (
            _detect_macos_usb_readers_via_ioreg,
            _is_reader_usb_device,
            _is_remarkable_usb_device,
        )

        self.assertTrue(_is_remarkable_usb_device("reMarkable", "Paper Pro"))
        self.assertTrue(_is_remarkable_usb_device("reMarkable AS", "reMarkable 2"))
        self.assertFalse(_is_reader_usb_device("reMarkable", "Paper Pro", 0x04B3))
        self.assertTrue(_is_reader_usb_device("Amazon", "Kindle Paperwhite", 0x1949))
        self.assertTrue(_is_reader_usb_device("Kobo", "Kobo Libra Colour", 0x2237))

        fake_ioreg = (
            "+-o Paper Pro@01100000  <class IOUSBHostDevice>\n"
            '  "USB Product Name" = "Paper Pro"\n'
            '  "USB Vendor Name" = "reMarkable"\n'
            '  "idVendor" = 1203\n'
            '  "idProduct" = 16385\n'
            '  "kUSBSerialNumberString" = "RM-12345"\n'
            "+-o Kindle Paperwhite@01200000  <class IOUSBHostDevice>\n"
            '  "USB Product Name" = "Kindle Paperwhite"\n'
            '  "USB Vendor Name" = "Amazon"\n'
            '  "idVendor" = 6473\n'
            '  "idProduct" = 4\n'
            '  "kUSBSerialNumberString" = "G000-KINDLE"\n'
        )
        fake_res = mock.Mock(returncode=0, stdout=fake_ioreg)
        with mock.patch("core.reader_monitor.subprocess.run", return_value=fake_res):
            found = _detect_macos_usb_readers_via_ioreg()

        by_name = {r.name: r for r in found}
        self.assertIn("Paper Pro", by_name)
        self.assertEqual(by_name["Paper Pro"].kind, "remarkable")
        self.assertIn("Kindle Paperwhite", by_name)
        self.assertEqual(by_name["Kindle Paperwhite"].kind, "mtp")


if __name__ == "__main__":
    unittest.main()
