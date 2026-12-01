"""Unit-тесты Windows WPD upload_file: цикл частичной записи и Cancel() при отмене/ошибке."""

import ctypes
import os
import tempfile
import unittest
from unittest.mock import patch

import core.mtp.windows_wpd as wpd_mod
from core.mtp.models import MtpCancelledError, MtpOperationError
from core.mtp.windows_wpd import _WpdBackend


class TestWpdUploadStream(unittest.TestCase):
    def _run_upload(self, payload: bytes, *, write_step: int = 3, fail_write_on_call: int | None = None, cancel_after_bytes: int | None = None):
        VALS_PTR = 100
        CONTENT_PTR = 200
        STREAM_PTR = 300
        DATA_STREAM_PTR = 400

        written_chunks: list[bytes] = []
        invoked: list[tuple[int, int]] = []
        write_call_idx = [0]
        oid_buf = ctypes.create_unicode_buffer("obj-new-42")

        class _FakeOle:
            def CoTaskMemFree(self, _ptr):
                return None

        def _fake_vtable_fn(com_ptr, slot, _restype, *_argtypes):
            ptr_val = int(com_ptr.value or 0)

            def _stub(*args):
                invoked.append((ptr_val, slot))
                if ptr_val == CONTENT_PTR and slot == 7:  # CreateObjectWithPropertiesAndData
                    out_stream = args[2]
                    out_buf_size = args[3]
                    out_stream._obj.value = STREAM_PTR
                    out_buf_size._obj.value = 65536
                    return 0
                if ptr_val == STREAM_PTR and slot == 4:  # ISequentialStream::Write
                    write_call_idx[0] += 1
                    if fail_write_on_call is not None and write_call_idx[0] == fail_write_on_call:
                        return -2147467259  # E_FAIL
                    c_buf = args[1]
                    req_len = int(args[2])
                    out_written = args[3]
                    take = min(req_len, write_step)
                    written_chunks.append(bytes(c_buf[:take]))
                    out_written._obj.value = take
                    return 0
                if ptr_val == STREAM_PTR and slot == 8:  # IStream::Commit
                    return 0
                if ptr_val == STREAM_PTR and slot == 0:  # IUnknown::QueryInterface -> IPortableDeviceDataStream
                    out_ds = args[2]
                    out_ds._obj.value = DATA_STREAM_PTR
                    return 0
                if ptr_val == DATA_STREAM_PTR and slot == 14:  # IPortableDeviceDataStream::GetObjectID
                    out_oid = args[1]
                    out_oid._obj.value = ctypes.addressof(oid_buf)
                    return 0
                if ptr_val == DATA_STREAM_PTR and slot == 15:  # IPortableDeviceDataStream::Cancel
                    return 0
                return 0

            return _stub

        be = _WpdBackend()
        be._ole32 = _FakeOle()
        be._content = ctypes.c_void_p(CONTENT_PTR)
        be._co_create = lambda _clsid, _iid: ctypes.c_void_p(VALS_PTR)

        def _progress(sent, _total):
            if cancel_after_bytes is not None and sent >= cancel_after_bytes:
                return False
            return True

        with tempfile.TemporaryDirectory() as td:
            fp = os.path.join(td, "sample.kfx")
            with open(fp, "wb") as fh:
                fh.write(payload)
            with patch.object(wpd_mod, "_com_vtable_fn", side_effect=_fake_vtable_fn):
                result = be.upload_file(
                    fp,
                    "sample.kfx",
                    parent_id="p1",
                    storage_id="s1",
                    progress_cb=_progress if cancel_after_bytes is not None else None,
                )
        return result, b"".join(written_chunks), invoked

    def test_partial_write_loop_writes_full_chunk_and_commits(self):
        payload = b"0123456789"
        oid, written, invoked = self._run_upload(payload, write_step=3)
        self.assertEqual(oid, "obj-new-42")
        self.assertEqual(written, payload)
        # 10 байт по 3 байта = 4 фактических вызова ISequentialStream::Write (slot 4)
        self.assertEqual(invoked.count((300, 4)), 4)
        self.assertIn((300, 8), invoked)      # Commit вызван
        self.assertNotIn((400, 15), invoked)  # Cancel не вызывался

    def test_cancel_during_upload_calls_wpd_cancel_instead_of_commit(self):
        invoked: list[tuple[int, int]] = []
        with self.assertRaises(MtpCancelledError):
            VALS_PTR, CONTENT_PTR, STREAM_PTR, DATA_STREAM_PTR = 100, 200, 300, 400

            class _FakeOle:
                def CoTaskMemFree(self, _ptr):
                    return None

            def _fake_vtable_fn(com_ptr, slot, _restype, *_argtypes):
                ptr_val = int(com_ptr.value or 0)

                def _stub(*args):
                    invoked.append((ptr_val, slot))
                    if ptr_val == CONTENT_PTR and slot == 7:
                        args[2]._obj.value = STREAM_PTR
                        args[3]._obj.value = 65536
                        return 0
                    if ptr_val == STREAM_PTR and slot == 4:
                        args[3]._obj.value = min(int(args[2]), 4)
                        return 0
                    if ptr_val == STREAM_PTR and slot == 0:
                        args[2]._obj.value = DATA_STREAM_PTR
                        return 0
                    return 0

                return _stub

            be = _WpdBackend()
            be._ole32 = _FakeOle()
            be._content = ctypes.c_void_p(CONTENT_PTR)
            be._co_create = lambda _clsid, _iid: ctypes.c_void_p(VALS_PTR)

            with tempfile.TemporaryDirectory() as td:
                fp = os.path.join(td, "cancel.kfx")
                with open(fp, "wb") as fh:
                    fh.write(b"ABCDEFGHIJ")
                with patch.object(wpd_mod, "_com_vtable_fn", side_effect=_fake_vtable_fn):
                    be.upload_file(fp, "cancel.kfx", "p1", "s1", progress_cb=lambda s, _t: False if s >= 4 else True)

        self.assertIn((400, 15), invoked)     # IPortableDeviceDataStream::Cancel (slot 15) вызван
        self.assertNotIn((300, 8), invoked)   # Commit НЕ вызван

    def test_write_error_calls_wpd_cancel_instead_of_commit(self):
        invoked: list[tuple[int, int]] = []
        with self.assertRaises(MtpOperationError):
            VALS_PTR, CONTENT_PTR, STREAM_PTR, DATA_STREAM_PTR = 100, 200, 300, 400

            class _FakeOle:
                def CoTaskMemFree(self, _ptr):
                    return None

            def _fake_vtable_fn(com_ptr, slot, _restype, *_argtypes):
                ptr_val = int(com_ptr.value or 0)

                def _stub(*args):
                    invoked.append((ptr_val, slot))
                    if ptr_val == CONTENT_PTR and slot == 7:
                        args[2]._obj.value = STREAM_PTR
                        args[3]._obj.value = 65536
                        return 0
                    if ptr_val == STREAM_PTR and slot == 4:
                        return -2147467259
                    if ptr_val == STREAM_PTR and slot == 0:
                        args[2]._obj.value = DATA_STREAM_PTR
                        return 0
                    return 0

                return _stub

            be = _WpdBackend()
            be._ole32 = _FakeOle()
            be._content = ctypes.c_void_p(CONTENT_PTR)
            be._co_create = lambda _clsid, _iid: ctypes.c_void_p(VALS_PTR)

            with tempfile.TemporaryDirectory() as td:
                fp = os.path.join(td, "fail.kfx")
                with open(fp, "wb") as fh:
                    fh.write(b"DATA")
                with patch.object(wpd_mod, "_com_vtable_fn", side_effect=_fake_vtable_fn):
                    be.upload_file(fp, "fail.kfx", "p1", "s1")

        self.assertIn((400, 15), invoked)
        self.assertNotIn((300, 8), invoked)


if __name__ == "__main__":
    unittest.main()
