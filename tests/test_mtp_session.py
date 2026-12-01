"""Unit-тесты безопасной перезаписи файлов в MtpSession.upload_file."""

import os
import tempfile
import unittest

from core.mtp.models import (
    MtpCancelledError,
    MtpDeviceInfo,
    MtpEntry,
    MtpOperationError,
    MtpStorageInfo,
    _BaseMtpBackend,
    _entry_extension,
)
from core.mtp.session import MtpSession


class _MockMtpBackend(_BaseMtpBackend):
    backend_name = "mock"

    def __init__(self, *, max_capacity: int = 10_000, free_space: int = 5_000, fail_upload: Exception | None = None):
        self.fail_upload = fail_upload
        self.deleted_ids: list[str] = []
        self.uploaded_names: list[str] = []
        self._next_id = 500
        self._storage = MtpStorageInfo(
            storage_id="st-1",
            description="Internal",
            max_capacity=max_capacity,
            free_space=free_space,
        )
        self._info = MtpDeviceInfo(device_id="mock:1", friendly_name="Mock Reader", storages=(self._storage,))
        self.tree: dict[str | None, list[MtpEntry]] = {
            None: [MtpEntry("10", "", "st-1", "documents", "documents", True)],
            "10": [
                MtpEntry("101", "10", "st-1", "Book.kfx", "Book.kfx", False, 1000, 1700000000, ".kfx"),
            ],
        }
        self.payloads: dict[str, bytes] = {"101": b"OLD-BOOK-DATA"}

    def is_available(self):
        return True, "mock"

    def list_devices(self):
        return [self._info]

    def open(self, device_id=None):
        return self._info

    def close(self):
        return None

    def get_device_info(self):
        return self._info

    def iter_children(self, storage_id, parent_id):
        return list(self.tree.get(parent_id, []))

    def delete_object(self, object_id, recursive=False, storage_id=None):
        self.deleted_ids.append(object_id)
        for pid, items in list(self.tree.items()):
            self.tree[pid] = [e for e in items if e.object_id != object_id]
        self.payloads.pop(object_id, None)

    def download_file(self, object_id, dest_path, progress_cb=None):
        raise NotImplementedError

    def create_folder(self, name, parent_id, storage_id):
        self._next_id += 1
        oid = str(self._next_id)
        self.tree.setdefault(parent_id, []).append(MtpEntry(oid, parent_id or "", storage_id, name, name, True))
        return oid

    def upload_file(self, local_path, filename, parent_id, storage_id, progress_cb=None):
        self.uploaded_names.append(filename)
        if self.fail_upload is not None:
            raise self.fail_upload
        with open(local_path, "rb") as fh:
            data = fh.read()
        self._next_id += 1
        oid = str(self._next_id)
        ext = _entry_extension(filename, False)
        self.tree.setdefault(parent_id, []).append(
            MtpEntry(oid, parent_id or "", storage_id, filename, filename, False, len(data), 1700000100, ext)
        )
        self.payloads[oid] = data
        return oid


class _RenameCapableMtpBackend(_MockMtpBackend):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.renamed_calls: list[tuple[str, str]] = []

    def rename_object(self, object_id: str, new_name: str, storage_id: str | None = None) -> None:
        self.renamed_calls.append((object_id, new_name))
        for _pid, items in self.tree.items():
            for idx, entry in enumerate(items):
                if entry.object_id == object_id:
                    items[idx] = MtpEntry(
                        object_id=entry.object_id,
                        parent_id=entry.parent_id,
                        storage_id=entry.storage_id,
                        name=new_name,
                        path=new_name,
                        is_dir=entry.is_dir,
                        size=entry.size,
                        modified_ts=entry.modified_ts,
                        extension=_entry_extension(new_name, entry.is_dir),
                    )
                    return


class TestMtpSessionOverwriteSafety(unittest.TestCase):
    def test_rename_capable_backend_preserves_existing_file_on_failed_or_cancelled_upload(self):
        with tempfile.TemporaryDirectory() as td:
            src = os.path.join(td, "Book.kfx")
            with open(src, "wb") as fh:
                fh.write(b"NEW-BOOK-PAYLOAD")

            for exc in (MtpOperationError("usb drop"), MtpCancelledError("cancelled")):
                be = _RenameCapableMtpBackend(fail_upload=exc)
                with MtpSession(backend=be) as mtp:
                    with self.assertRaises(type(exc)):
                        mtp.upload_file(src, target_folder_path="documents", overwrite=True)
                # Старый файл на устройстве не удалён
                self.assertEqual(be.deleted_ids, [])
                self.assertIn("101", be.payloads)
                self.assertEqual(be.payloads["101"], b"OLD-BOOK-DATA")
                self.assertTrue(be.uploaded_names[0].startswith(".fbc_tmp_"))

    def test_rename_capable_backend_uploads_temp_deletes_old_and_renames(self):
        with tempfile.TemporaryDirectory() as td:
            src = os.path.join(td, "Book.kfx")
            with open(src, "wb") as fh:
                fh.write(b"UPDATED-KFX-DATA")

            be = _RenameCapableMtpBackend()
            with MtpSession(backend=be) as mtp:
                new_id = mtp.upload_file(src, target_folder_path="documents", overwrite=True)
                found = mtp.find_entry_by_path("documents/Book.kfx")
                self.assertIsNotNone(found)
                self.assertEqual(found.object_id, new_id)

            self.assertTrue(be.uploaded_names[0].startswith(".fbc_tmp_"))
            self.assertEqual(be.deleted_ids, ["101"])
            self.assertEqual(be.renamed_calls, [(new_id, "Book.kfx")])
            self.assertEqual(be.payloads[new_id], b"UPDATED-KFX-DATA")

    def test_non_rename_backend_checks_free_space_before_deleting_existing_file(self):
        with tempfile.TemporaryDirectory() as td:
            src = os.path.join(td, "Book.kfx")
            with open(src, "wb") as fh:
                fh.write(b"X" * 3000)

            # free_space (500) + existing size (1000) = 1500 < 3000 -> ошибка ДО удаления
            be = _MockMtpBackend(max_capacity=10_000, free_space=500)
            with MtpSession(backend=be) as mtp:
                with self.assertRaises(MtpOperationError):
                    mtp.upload_file(src, target_folder_path="documents", overwrite=True)
            self.assertEqual(be.deleted_ids, [])
            self.assertIn("101", be.payloads)
            self.assertEqual(be.uploaded_names, [])


if __name__ == "__main__":
    unittest.main()
