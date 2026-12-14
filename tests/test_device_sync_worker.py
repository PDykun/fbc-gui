"""Модульные тесты для core/workers/device_sync_worker.py (DeviceSyncWorker)."""

import os
import tempfile
import unittest
from unittest import mock

from core.device_sync import DevicePermissionError
from core.fb2_processor import ConversionCancelledError
from core.mtp import MtpUnavailableError
from core.workers.device_sync_worker import DeviceSyncWorker


class TestDeviceSyncWorker(unittest.TestCase):
    def _run_worker(self, worker):
        statuses = []
        progress = []
        finished = []
        worker.status_changed.connect(statuses.append)
        worker.sync_progress.connect(lambda pct, msg: progress.append((pct, msg)))
        worker.finished_sync.connect(lambda ok, msg, dry: finished.append((ok, msg, dry)))
        worker.run()
        return statuses, progress, finished

    def test_mtp_mode_success_and_no_books(self):
        with tempfile.TemporaryDirectory() as td:
            worker = DeviceSyncWorker("mtp", td, "documents/books", dry_run=False)
            with mock.patch(
                "core.device_sync.sync_books_to_mtp_device",
                return_value={"copied": ["a.epub", "b.epub"], "skipped": ["c.epub"], "no_books": False},
            ):
                statuses, progress, finished = self._run_worker(worker)

            self.assertEqual(statuses, ["syncing"])
            self.assertEqual(worker.sent_count, 2)
            self.assertEqual(worker.skipped_count, 1)
            self.assertEqual(len(finished), 1)
            self.assertTrue(finished[0][0])
            self.assertFalse(finished[0][2])
            self.assertTrue(any(p[0] == 100 for p in progress))

            worker_empty = DeviceSyncWorker("mtp", td, "documents/books", dry_run=True)
            with mock.patch(
                "core.device_sync.sync_books_to_mtp_device",
                return_value={"copied": [], "skipped": [], "no_books": True},
            ):
                _, _, fin_empty = self._run_worker(worker_empty)
            self.assertFalse(fin_empty[0][0])
            self.assertTrue(fin_empty[0][2])

    def test_usb_mode_with_kobo_db_summary(self):
        with tempfile.TemporaryDirectory() as td:
            target = os.path.join(td, "kobo_vol")
            os.makedirs(target)
            worker = DeviceSyncWorker(
                "usb",
                td,
                target,
                dry_run=False,
                app_settings={"kobo_db_sync_enabled": "true", "kobo_shelf_mode": "series"},
                book_metadata_map={"book.kepub.epub": {"series": "Cycle"}},
            )
            fake_res = {
                "copied": ["book.kepub.epub"],
                "skipped": ["old.epub"],
                "kobo_db": {
                    "applied": True,
                    "shelves_created": ["Cycle"],
                    "shelf_links": 1,
                    "updated_books": 1,
                    "inserted_stubs": 0,
                },
            }
            with (
                mock.patch("core.device_sync.resolve_usb_reader_target", return_value=target) as res_mock,
                mock.patch("core.device_sync.sync_folder_to_mounted_device", return_value=fake_res) as sync_mock,
            ):
                _, _, finished = self._run_worker(worker)

            res_mock.assert_called_once_with(target)
            sync_mock.assert_called_once()
            self.assertEqual(worker.sent_count, 1)
            self.assertEqual(worker.skipped_count, 1)
            self.assertTrue(finished[0][0])
            self.assertIn("book.kepub.epub", finished[0][1])

    def test_network_and_remarkable_modes(self):
        with tempfile.TemporaryDirectory() as td:
            cases = [
                (
                    "remarkable",
                    "core.remarkable_driver.sync_books_to_remarkable",
                    {"remarkable_mode": "usb_web"},
                ),
                (
                    "webdav",
                    "core.network_delivery.sync_books_to_webdav",
                    {"webdav_url": "https://dav.example/books", "webdav_remote_dir": "/books"},
                ),
                (
                    "sftp",
                    "core.network_delivery.sync_books_to_sftp",
                    {"sftp_host": "nas.local", "sftp_port": "2222", "sftp_username": "reader"},
                ),
                (
                    "koreader",
                    "core.network_delivery.sync_books_to_koreader",
                    {"koreader_host": "192.168.1.50", "koreader_port": "9090"},
                ),
            ]
            for mode, patch_target, cfg in cases:
                with self.subTest(mode=mode):
                    worker = DeviceSyncWorker(mode, td, "documents/books", app_settings=cfg)
                    with mock.patch(patch_target, return_value={"copied": ["x.epub"], "skipped": []}) as fn_mock:
                        _, _, finished = self._run_worker(worker)
                    fn_mock.assert_called_once()
                    self.assertTrue(finished[0][0])
                    self.assertEqual(worker.sent_count, 1)

    def test_error_handling_cancel_mtp_unavailable_and_permission_error(self):
        with tempfile.TemporaryDirectory() as td:
            # Pre-cancelled non-MTP mode
            w_cancel = DeviceSyncWorker("folder", td, td)
            w_cancel.cancel()
            _, _, fin_cancel = self._run_worker(w_cancel)
            self.assertFalse(fin_cancel[0][0])

            # MtpUnavailableError
            w_mtp = DeviceSyncWorker("mtp", td, "documents/books")
            with mock.patch(
                "core.device_sync.sync_books_to_mtp_device",
                side_effect=MtpUnavailableError("libmtp missing"),
            ):
                _, _, fin_mtp = self._run_worker(w_mtp)
            self.assertFalse(fin_mtp[0][0])

            # DevicePermissionError
            w_perm = DeviceSyncWorker("folder", td, td)
            with mock.patch(
                "core.device_sync.sync_folder_to_mounted_device",
                side_effect=DevicePermissionError(td),
            ):
                _, _, fin_perm = self._run_worker(w_perm)
            self.assertFalse(fin_perm[0][0])
            self.assertEqual(w_perm.last_error_code, "permission")
            self.assertEqual(w_perm.last_error_path, td)

            # ConversionCancelledError during sync
            w_conv_cancel = DeviceSyncWorker("folder", td, td)
            with mock.patch(
                "core.device_sync.sync_folder_to_mounted_device",
                side_effect=ConversionCancelledError("cancelled"),
            ):
                _, _, fin_cc = self._run_worker(w_conv_cancel)
            self.assertFalse(fin_cc[0][0])


if __name__ == "__main__":
    unittest.main()
