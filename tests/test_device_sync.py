import os
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from PyQt6.QtWidgets import QApplication

from core.device_sync import (
    DevicePermissionError,
    check_directory_access,
    check_sync_format_compatibility,
    collect_sync_book_files,
    detect_mounted_readers,
    resolve_usb_reader_target,
    sync_books_to_mtp_device,
    sync_folder_to_mounted_device,
)
from core.mtp import MtpCancelledError, MtpSession, MtpUnavailableError
from core.workers import DeviceSyncWorker
from tests.test_mtp_browser import _FakeMtpBackend

_APP = QApplication.instance() or QApplication([])


class TestDeviceSync(unittest.TestCase):
    def test_sync_folder_to_mounted_device_dry_run_copy_skip_and_sidecar(self):
        with tempfile.TemporaryDirectory() as td:
            src = os.path.join(td, "out")
            dst = os.path.join(td, "kindle_mount")
            os.makedirs(src)
            os.makedirs(dst)
            ep = os.path.join(src, "book1.epub")
            azw = os.path.join(src, "book2.azw3")
            apnx = os.path.join(src, "book2.apnx")
            txt = os.path.join(src, "notes.txt")
            for p, content in ((ep, b"EPUBDATA"), (azw, b"AZW3DATA"), (apnx, b"APNX"), (txt, b"IGNORED")):
                with open(p, "wb") as fh:
                    fh.write(content)

            dry = sync_folder_to_mounted_device(src, dst, dry_run=True)
            self.assertEqual(dry["copied"], ["book1.epub", "book2.azw3"])
            self.assertEqual(dry["skipped"], [])
            self.assertFalse(os.path.exists(os.path.join(dst, "book1.epub")))

            real = sync_folder_to_mounted_device(src, dst, dry_run=False)
            self.assertEqual(real["copied"], ["book1.epub", "book2.azw3"])
            self.assertTrue(os.path.isfile(os.path.join(dst, "book1.epub")))
            self.assertTrue(os.path.isfile(os.path.join(dst, "book2.apnx")))
            self.assertFalse(os.path.exists(os.path.join(dst, "notes.txt")))

            again = sync_folder_to_mounted_device(src, dst, dry_run=False)
            self.assertEqual(again["copied"], [])
            self.assertEqual(again["skipped"], ["book1.epub", "book2.azw3"])

            now = time.time() + 10
            with open(ep, "wb") as fh:
                fh.write(b"UPDATED_EPUB")
            os.utime(ep, (now, now))
            updated = sync_folder_to_mounted_device(src, dst, dry_run=False)
            self.assertEqual(updated["copied"], ["book1.epub"])
            self.assertEqual(updated["skipped"], ["book2.azw3"])

    def test_sync_books_to_mtp_device_upload_skip_overwrite_sidecar_and_dry_run(self):
        with tempfile.TemporaryDirectory() as td:
            src = os.path.join(td, "src")
            os.makedirs(src)
            kfx = os.path.join(src, "NewNovel.kfx")
            azw = os.path.join(src, "Dune.azw3")
            apnx = os.path.join(src, "Dune.apnx")
            raw_fb2 = os.path.join(src, "ignored.fb2")
            with open(kfx, "wb") as fh:
                fh.write(b"KFX-NEW")
            with open(azw, "wb") as fh:
                # 900_000 байт — совпадает с Dune.azw3 в _FakeMtpBackend
                fh.write(b"A" * 900_000)
            with open(apnx, "wb") as fh:
                fh.write(b"APNX-DATA")
            with open(raw_fb2, "wb") as fh:
                fh.write(b"<FictionBook/>")

            be = _FakeMtpBackend()
            dry = sync_books_to_mtp_device(
                src,
                target_dir="documents/books",
                dry_run=True,
                session_factory=lambda: MtpSession(backend=be),
            )
            self.assertEqual(dry["copied"], ["NewNovel.kfx"])
            self.assertEqual(dry["skipped"], ["Dune.azw3"])
            self.assertFalse(dry["no_books"])

            real = sync_books_to_mtp_device(
                src,
                target_dir="documents/books",
                dry_run=False,
                session_factory=lambda: MtpSession(backend=be),
            )
            self.assertEqual(real["copied"], ["NewNovel.kfx"])
            self.assertEqual(real["skipped"], ["Dune.azw3"])

            # Меняем размер Dune.azw3 — должна перезаписаться вместе с Dune.apnx
            with open(azw, "wb") as fh:
                fh.write(b"A" * 1234)
            updated = sync_books_to_mtp_device(
                src,
                target_dir="documents/books",
                dry_run=False,
                session_factory=lambda: MtpSession(backend=be),
            )
            self.assertEqual(updated["copied"], ["Dune.azw3"])
            self.assertEqual(updated["skipped"], ["NewNovel.kfx"])
            self.assertIn(("1004", False, "st-1"), be.deleted_calls)
            with MtpSession(backend=be) as mtp:
                self.assertIsNotNone(mtp.find_entry_by_path("documents/books/Dune.apnx"))

            # Отмена до запуска
            cancel = threading.Event()
            cancel.set()
            with self.assertRaises(MtpCancelledError):
                sync_books_to_mtp_device(
                    src,
                    target_dir="documents/books",
                    cancel_event=cancel,
                    session_factory=lambda: MtpSession(backend=be),
                )

    def test_sync_books_to_mtp_device_empty_source_returns_no_books(self):
        with tempfile.TemporaryDirectory() as td:
            with open(os.path.join(td, "only.fb2"), "wb") as fh:
                fh.write(b"<FictionBook/>")
            res = sync_books_to_mtp_device(td, target_dir="documents/books", dry_run=True)
            self.assertTrue(res["no_books"])
            self.assertEqual(res["copied"], [])

    def test_device_sync_worker_folder_usb_mtp_and_errors(self):
        with tempfile.TemporaryDirectory() as td:
            src = os.path.join(td, "src")
            dst = os.path.join(td, "dst")
            os.makedirs(src)
            os.makedirs(dst)
            with open(os.path.join(src, "novel.kepub.epub"), "wb") as fh:
                fh.write(b"KEPUB")

            # 1. Режим folder
            worker = DeviceSyncWorker(
                mode="folder",
                source_dir=src,
                target_dir=dst,
                dry_run=False,
            )
            results = []
            worker.finished_sync.connect(lambda ok, out, dry: results.append((ok, out, dry)))
            worker.run()
            self.assertEqual(len(results), 1)
            self.assertTrue(results[0][0])
            self.assertIn("novel.kepub.epub", results[0][1])
            self.assertTrue(os.path.isfile(os.path.join(dst, "novel.kepub.epub")))

            # 2. Режим mtp при отсутствии libmtp на macOS выдаёт подсказку brew install libmtp
            kfx_src = os.path.join(td, "kfx_src")
            os.makedirs(kfx_src)
            with open(os.path.join(kfx_src, "book.kfx"), "wb") as fh:
                fh.write(b"KFX")
            mtp_worker = DeviceSyncWorker(
                mode="mtp",
                source_dir=kfx_src,
                target_dir="documents/books",
                dry_run=True,
            )
            mtp_res = []
            mtp_worker.finished_sync.connect(lambda ok, out, dry: mtp_res.append((ok, out, dry)))
            with (
                patch("core.device_sync.sync_books_to_mtp_device", side_effect=MtpUnavailableError("libmtp missing")),
                patch("sys.platform", "darwin"),
            ):
                mtp_worker.run()
            self.assertEqual(len(mtp_res), 1)
            self.assertFalse(mtp_res[0][0])
            self.assertIn("brew install libmtp", mtp_res[0][1])

            # 3. Режим mtp с папкой без сконвертированных книг даёт понятную ошибку
            only_fb2 = os.path.join(td, "only_fb2")
            os.makedirs(only_fb2)
            with open(os.path.join(only_fb2, "a.fb2"), "wb") as fh:
                fh.write(b"<FictionBook/>")
            empty_worker = DeviceSyncWorker(
                mode="mtp",
                source_dir=only_fb2,
                target_dir="documents/books",
                dry_run=True,
            )
            empty_res = []
            empty_worker.finished_sync.connect(lambda ok, out, dry: empty_res.append((ok, out, dry)))
            empty_worker.run()
            self.assertEqual(len(empty_res), 1)
            self.assertFalse(empty_res[0][0])
            self.assertIn(os.path.abspath(only_fb2), empty_res[0][1])

            # 4. Режим usb использует resolve_usb_reader_target + копирование
            usb_dst = os.path.join(td, "usb_kindle_docs")
            os.makedirs(usb_dst)
            usb_worker = DeviceSyncWorker(
                mode="usb",
                source_dir=kfx_src,
                target_dir="documents/books",
                dry_run=False,
            )
            usb_res = []
            usb_worker.finished_sync.connect(lambda ok, out, dry: usb_res.append((ok, out, dry)))
            with patch("core.device_sync.resolve_usb_reader_target", return_value=usb_dst):
                usb_worker.run()
            self.assertEqual(len(usb_res), 1)
            self.assertTrue(usb_res[0][0])
            self.assertTrue(os.path.isfile(os.path.join(usb_dst, "book.kfx")))

    def test_check_sync_format_compatibility(self):
        c_mtp_epub = check_sync_format_compatibility("mtp", "epub3", "kindle_scribe_2024")
        self.assertFalse(c_mtp_epub["compatible"])
        self.assertEqual(c_mtp_epub["recommended"], "kfx")

        c_mtp_kfx = check_sync_format_compatibility("mtp", "kfx", "kindle_scribe_2024")
        self.assertTrue(c_mtp_kfx["compatible"])

        c_usb_epub = check_sync_format_compatibility("usb", "epub3", "kindle")
        self.assertFalse(c_usb_epub["compatible"])
        self.assertEqual(c_usb_epub["recommended"], "azw3")

        c_folder_epub = check_sync_format_compatibility("folder", "epub3", "pocketbook")
        self.assertTrue(c_folder_epub["compatible"])

        c_folder_md = check_sync_format_compatibility("folder", "md", "kobo")
        self.assertFalse(c_folder_md["compatible"])
        self.assertEqual(c_folder_md["recommended"], "kepub")

    def test_collect_sync_book_files_bypasses_os_walk_with_explicit_files_and_raises_permission(self):
        with tempfile.TemporaryDirectory() as td:
            kfx_path = os.path.join(td, "book.kfx")
            with open(kfx_path, "wb") as fh:
                fh.write(b"KFX")

            with patch("core.device_sync.os.walk", side_effect=AssertionError("os.walk should not be called")):
                found = collect_sync_book_files(td, explicit_files=[kfx_path])
            self.assertEqual(found, [os.path.abspath(kfx_path)])

            def _fake_walk(root, onerror=None):
                if onerror:
                    onerror(PermissionError(1, "Operation not permitted", root))
                return iter([])

            with patch("core.device_sync.os.walk", side_effect=_fake_walk):
                with self.assertRaises(DevicePermissionError):
                    collect_sync_book_files(td)

    def test_check_directory_access_and_folder_sync_protection(self):
        with tempfile.TemporaryDirectory() as td:
            ok_access = check_directory_access(td)
            self.assertTrue(ok_access["exists"])
            self.assertTrue(ok_access["readable"])
            self.assertFalse(ok_access["protected"])

            missing = check_directory_access(os.path.join(td, "no_such_dir"))
            self.assertFalse(missing["exists"])
            self.assertFalse(missing["protected"])

            with patch("core.device_sync.os.scandir", side_effect=PermissionError(1, "Operation not permitted", td)):
                prot = check_directory_access(td)
            self.assertTrue(prot["exists"])
            self.assertFalse(prot["readable"])
            self.assertTrue(prot["protected"])

            src = os.path.join(td, "src")
            dst = os.path.join(td, "dst")
            os.makedirs(src)
            os.makedirs(dst)
            ep = os.path.join(src, "test.epub")
            with open(ep, "wb") as fh:
                fh.write(b"EPUB")

            res = sync_folder_to_mounted_device(src, dst, dry_run=False, explicit_files=[ep])
            self.assertEqual(res["copied"], ["test.epub"])

            orig_scandir = os.scandir

            def _block_src(path):
                if os.path.abspath(path) == os.path.abspath(src):
                    raise PermissionError(1, "Operation not permitted", path)
                return orig_scandir(path)

            with patch("core.device_sync.os.scandir", side_effect=_block_src):
                with self.assertRaises(DevicePermissionError):
                    sync_folder_to_mounted_device(src, dst, dry_run=True)

    def test_detect_mounted_readers_and_resolve_usb_reader_target(self):
        with tempfile.TemporaryDirectory() as td:
            vols = os.path.join(td, "Volumes")
            home = os.path.join(td, "Home")
            os.makedirs(os.path.join(vols, "KOBOeReader", ".kobo"))
            os.makedirs(os.path.join(vols, "Kindle", "documents"))
            os.makedirs(os.path.join(vols, "Kindle", "system"))
            os.makedirs(os.path.join(vols, "PB740", "system", "config"))
            os.makedirs(os.path.join(vols, "PB740", "books"))
            os.makedirs(os.path.join(home, "Dropbox", "Apps", "Rakuten Kobo"))

            detected = detect_mounted_readers(
                platform_name="darwin",
                volumes_roots=[vols],
                home_dir=home,
            )
            by_kind = {d["kind"]: d for d in detected}
            self.assertIn("kobo", by_kind)
            self.assertEqual(by_kind["kobo"]["recommended_format"], "kepub3")
            self.assertIn("kindle", by_kind)
            self.assertTrue(by_kind["kindle"]["path"].endswith("documents"))
            self.assertIn("pocketbook", by_kind)
            self.assertTrue(by_kind["pocketbook"]["path"].endswith("books"))
            self.assertIn("kobo_cloud", by_kind)
            self.assertTrue(by_kind["kobo_cloud"]["path"].endswith("Rakuten Kobo"))

            resolved = resolve_usb_reader_target(
                "documents/books",
                platform_name="darwin",
                volumes_roots=[vols],
                home_dir=home,
            )
            self.assertEqual(resolved, os.path.join(vols, "Kindle", "documents", "books"))
            self.assertTrue(os.path.isdir(resolved))

    def test_sync_folder_to_mounted_device_enforces_windows_max_path_with_sidecar(self):
        from core.fs_utils import WIN_SAFE_PATH_LIMIT

        with tempfile.TemporaryDirectory() as td:
            src = os.path.join(td, "src")
            # Создаём глубокую папку назначения (~170 символов), чтобы длинное имя книги превысило 248 символов
            dst = os.path.join(td, "reader_" + "r" * 45, "documents_" + "d" * 45, "books_" + "b" * 45)
            os.makedirs(src)
            os.makedirs(dst)

            long_stem = "ОченьДлинноеНазваниеКнигиДляKindle" * 4
            azw_path = os.path.join(src, f"{long_stem}.azw3")
            apnx_path = os.path.join(src, f"{long_stem}.apnx")
            with open(azw_path, "wb") as fh:
                fh.write(b"AZW3")
            with open(apnx_path, "wb") as fh:
                fh.write(b"APNX")

            with patch("core.fs_utils.sys.platform", "win32"):
                res = sync_folder_to_mounted_device(src, dst, dry_run=False)

            self.assertEqual(len(res["copied"]), 1)
            copied_name = res["copied"][0]
            self.assertTrue(copied_name.endswith(".azw3"), copied_name)
            dst_full = os.path.join(dst, copied_name)
            self.assertLessEqual(len(dst_full), WIN_SAFE_PATH_LIMIT)
            self.assertTrue(os.path.isfile(dst_full))
            # Сопутствующий .apnx должен получить то же усечённое базовое имя
            expected_apnx = os.path.join(dst, os.path.splitext(copied_name)[0] + ".apnx")
            self.assertTrue(os.path.isfile(expected_apnx))

    def test_sync_folder_to_mounted_device_applies_win_extended_prefix_or_raises_before_write(self):
        with tempfile.TemporaryDirectory() as td:
            src = os.path.join(td, "src")
            os.makedirs(src)
            book = os.path.join(src, "novel.kfx")
            with open(book, "wb") as fh:
                fh.write(b"KFX")

            # 1. Сверхдлинный путь без буквы диска/UNC (невозможно применить \\?\) -> ошибка до shutil.copy2
            ultra_dst = "/non_win_root/" + "/".join(["x" * 45] * 6)
            with (
                patch("core.fs_utils.sys.platform", "win32"),
                patch("core.device_sync.os.path.isdir", return_value=True),
                patch(
                    "core.device_sync.check_directory_access",
                    return_value={"exists": True, "readable": True, "protected": False, "error": ""},
                ),
                patch("core.device_sync.os.path.isfile", side_effect=lambda p: p == book),
                patch("core.device_sync.os.path.abspath", side_effect=lambda p: p),
                patch("core.device_sync.shutil.copy2") as mock_copy,
            ):
                with self.assertRaises(OSError) as ctx:
                    sync_folder_to_mounted_device(src, ultra_dst, dry_run=False, explicit_files=[book])
                self.assertIn("MAX_PATH", str(ctx.exception))
                mock_copy.assert_not_called()

            # 2. Сверхдлинный локальный путь Windows E:\... -> применяется \\?\E:\...
            win_target = "E:\\" + ("documents\\" * 26)
            copied_pairs = []
            with (
                patch("core.fs_utils.sys.platform", "win32"),
                patch("core.device_sync.os.path.isdir", return_value=True),
                patch(
                    "core.device_sync.check_directory_access",
                    return_value={"exists": True, "readable": True, "protected": False, "error": ""},
                ),
                patch("core.device_sync.os.path.isfile", side_effect=lambda p: p == book),
                patch("core.device_sync.os.path.abspath", side_effect=lambda p: p),
                patch("core.device_sync.shutil.copy2", side_effect=lambda s, d: copied_pairs.append((s, d))),
            ):
                res = sync_folder_to_mounted_device(src, win_target, dry_run=False, explicit_files=[book])
            self.assertEqual(len(res["copied"]), 1)
            self.assertEqual(len(copied_pairs), 1)
            self.assertTrue(copied_pairs[0][1].startswith("\\\\?\\E:\\"))


if __name__ == "__main__":
    unittest.main()
