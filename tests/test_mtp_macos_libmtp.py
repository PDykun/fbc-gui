"""Unit-тесты macOS/Linux _LibMtpBackend.download_file (обработка отмены и очистка файла)."""

import os
import tempfile
import unittest

from core.mtp.macos_libmtp import _LibMtpBackend
from core.mtp.models import MtpCancelledError, MtpOperationError


class TestLibMtpDownloadCancel(unittest.TestCase):
    def test_download_cancel_raises_mtp_cancelled_error_and_cleans_partial_file(self):
        cb_return_codes: list[int] = []

        class _FakeLib:
            def LIBMTP_Get_File_To_File(self, _dev, _oid, dest_bytes, cb, _data):
                with open(dest_bytes.decode("utf-8"), "wb") as fh:
                    fh.write(b"PARTIAL")
                rc_cb = cb(7, 100, None)
                cb_return_codes.append(int(rc_cb))
                return -1  # libmtp возвращает ненулевой код при прерывании через callback

        be = _LibMtpBackend()
        be._lib = _FakeLib()
        be._dev_ptr = object()

        with tempfile.TemporaryDirectory() as td:
            dest = os.path.join(td, "book.kfx")
            with self.assertRaises(MtpCancelledError):
                be.download_file("101", dest, progress_cb=lambda _s, _t: False)
            self.assertEqual(cb_return_codes, [1])
            self.assertFalse(os.path.exists(dest))

    def test_download_error_without_cancel_raises_operation_error(self):
        class _FakeLib:
            def LIBMTP_Get_File_To_File(self, _dev, _oid, dest_bytes, _cb, _data):
                with open(dest_bytes.decode("utf-8"), "wb") as fh:
                    fh.write(b"BROKEN")
                return -1

        be = _LibMtpBackend()
        be._lib = _FakeLib()
        be._dev_ptr = object()

        with tempfile.TemporaryDirectory() as td:
            dest = os.path.join(td, "book.kfx")
            with self.assertRaises(MtpOperationError):
                be.download_file("101", dest, progress_cb=lambda _s, _t: True)
            self.assertFalse(os.path.exists(dest))


if __name__ == "__main__":
    unittest.main()
